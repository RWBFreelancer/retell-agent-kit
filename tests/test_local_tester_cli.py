"""CLI regression checks. All call data and model answers are synthetic."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from local_tester import cli
from local_tester.common import Pending, TestError, digest, file_lock, load, save
from local_tester.providers import FileProvider, submit


def edge(target):
    return {'destination_node_id':target,
            'transition_condition':{'type':'prompt','prompt':'Synthetic choice.'}}


def source(next_node='end', analysis=False):
    nodes=[{'id':'start','name':'start','type':'conversation',
            'instruction':{'type':'static_text','text':'Synthetic question?'},
            'edges':[edge(next_node)]},
           {'id':'end','name':'end','type':'end','edges':[]}]
    if next_node=='extract':
        nodes.append({'id':'extract','name':'extract','type':'extract_dynamic_variables',
                      'variables':[{'name':'flag','type':'boolean','description':'Synthetic flag.'}],
                      'edges':[],'else_edge':edge('end')})
    fields=[{'name':'flag','type':'boolean','description':'Synthetic flag.'}] if analysis else []
    return {'flow':{'version':1,'start_node_id':'start','nodes':nodes,
                    'global_prompt':'Synthetic test.','start_speaker':'agent',
                    'default_dynamic_variables':{}},
            'agent':{'version':1,'post_call_analysis_data':fields}}


class CliTests(unittest.TestCase):
    def setUp(self):
        (Path(cli.__file__).resolve().parents[1]/'results').mkdir(exist_ok=True)
        temporary=tempfile.TemporaryDirectory(dir=Path(cli.__file__).resolve().parents[1]/'results')
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.session=self.root/'session'
        self.bundle=self.root/'bundle.json'
        self.output=io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))
        # Only synthetic fixtures may use repository-local temporary storage.
        self.enterContext(patch.object(cli,'private_path',side_effect=lambda path:Path(path).resolve()))
        self.enterContext(patch.object(cli,'report_path',side_effect=lambda path:Path(path).resolve()))
        # Fail if any test tries credentials, network, or a source service.
        for name in ('settings_env','catalog','import_agent','fetch_calls'):
            self.enterContext(patch.object(cli,name,side_effect=AssertionError(name)))
        self.enterContext(patch('local_tester.providers.http_json',
                                side_effect=AssertionError('Network is forbidden.')))

    def run_cli(self, *args):
        return cli.main([str(arg) for arg in args])

    def start(self, bundle=None, *extra):
        save(self.bundle,bundle or source())
        self.run_cli('start','--bundle',self.bundle,'--session',self.session,*extra)

    def say(self, text='Synthetic answer.'):
        self.run_cli('say','--session',self.session,'--text',text)

    def test_raw_flow_starts_and_resumes_without_retell(self):
        self.start(source()['flow'])
        self.say()
        self.answer({'choice':'EDGE:0'})
        self.run_cli('resume','--session',self.session)
        self.assertTrue(load(self.session/'report.json')['ended'])

    def test_dashboard_export_keeps_analysis_fields(self):
        obj=source(analysis=True)
        self.start({'conversationFlow':obj['flow'],'postCallAnalysisData':obj['agent']['post_call_analysis_data']})
        self.say()
        self.answer({'choice':'EDGE:0'})
        self.run_cli('resume','--session',self.session)
        self.answer({'flag':True})
        self.run_cli('resume','--session',self.session)
        self.assertEqual(load(self.session/'report.json')['post_call_fields'],{'flag':True})

    def test_openrouter_all_caller_inputs_need_approval_before_env_or_network(self):
        for option in ('--variables','--fixtures','--turns',None):
            args=['--provider','openrouter','--reply-model','openai/gpt-6-luna']
            if option:
                path=self.root/'input.json';save(path,[] if option=='--turns' else {})
                args.extend([option,path])
            with self.subTest(option=option),self.assertRaisesRegex(TestError,'Caller data needs'):
                self.start(None,*args)
            self.assertFalse((self.session/'job.json').exists())

    def test_saved_approval_is_checked_on_resume_and_say(self):
        self.start()
        config=load(self.session/'job.json')
        config['provider']='openrouter'
        config['job_hash']=digest({k:v for k,v in config.items() if k!='job_hash'})
        save(self.session/'job.json',config)
        before=load(self.session/'inputs.json')
        for command in ('resume','say'):
            args=['--text','Synthetic answer.'] if command=='say' else []
            with self.assertRaisesRegex(TestError,'Caller data needs'):
                self.run_cli(command,'--session',self.session,*args)
        self.assertEqual(load(self.session/'inputs.json'),before)

    def answer(self, output):
        request=Path(load(self.session/'pending.json')['request'])
        submit(request,output,load(request)['model'])
        return request

    def test_pending_answer_ends_call_before_say_or_end(self):
        for command in ('say','end'):
            with self.subTest(command=command):
                self.session=self.root/command
                self.start()
                self.say()
                before=load(self.session/'inputs.json')
                self.assertFalse(load(self.session/'report.json')['ended'])
                self.answer({'choice':'EDGE:0'})
                args=['--text','Must not be added.'] if command=='say' else []
                with self.assertRaisesRegex(TestError,'has ended'):
                    self.run_cli(command,'--session',self.session,*args)
                self.assertEqual(load(self.session/'inputs.json'),before)
                self.assertTrue(load(self.session/'report.json')['ended'])
                self.assertFalse((self.session/'pending.json').exists())
                self.run_cli('resume','--session',self.session)

    def test_new_pending_request_does_not_accept_say_or_end(self):
        for command in ('say','end'):
            with self.subTest(command=command):
                self.session=self.root/command
                self.start(source('extract'))
                self.say()
                before=load(self.session/'inputs.json')
                old=self.answer({'choice':'EDGE:0'})
                args=['--text','Must not be added.'] if command=='say' else []
                with self.assertRaisesRegex(TestError,'pending model request'):
                    self.run_cli(command,'--session',self.session,*args)
                self.assertEqual(load(self.session/'inputs.json'),before)
                self.assertNotEqual(load(self.session/'pending.json')['request'],str(old))

    def test_unanswered_request_keeps_inputs_unchanged(self):
        self.start()
        self.say()
        before=load(self.session/'inputs.json')
        with self.assertRaisesRegex(TestError,'pending model request'):
            self.say('Must not be added.')
        self.assertEqual(load(self.session/'inputs.json'),before)

    def test_pending_answer_can_return_to_waiting_then_accept_input(self):
        self.start()
        self.say()
        self.answer({'choice':'STAY'})
        self.run_cli('resume','--session',self.session)
        self.answer({'text':'Synthetic follow-up?'})
        self.say('Second synthetic answer.')
        self.assertEqual(load(self.session/'inputs.json')['turns'],
                         ['Synthetic answer.','Second synthetic answer.'])
        self.assertTrue((self.session/'pending.json').exists())

    def test_end_completes_pending_work_before_setting_finish(self):
        self.start()
        self.say()
        self.answer({'choice':'STAY'})
        self.run_cli('resume','--session',self.session)
        self.answer({'text':'Synthetic follow-up?'})
        self.run_cli('end','--session',self.session,'--reason','synthetic_end')
        self.assertEqual(load(self.session/'inputs.json'),
                         {'turns':['Synthetic answer.'],'finish':True,'reason':'synthetic_end'})
        self.assertTrue(load(self.session/'report.json')['ended'])
        self.assertFalse((self.session/'pending.json').exists())

    def test_no_report_and_pending_post_call_analysis_block_input(self):
        self.start(source(analysis=True),'--turns',self.write_turns(['Synthetic answer.']))
        self.assertFalse((self.session/'report.json').exists())
        before=load(self.session/'inputs.json')
        self.answer({'choice':'EDGE:0'})
        with self.assertRaisesRegex(TestError,'pending model request'):
            self.say()
        self.assertEqual(load(self.session/'inputs.json'),before)
        self.answer({'flag':True})
        with self.assertRaisesRegex(TestError,'has ended'):
            self.say()
        self.assertEqual(load(self.session/'inputs.json'),before)

    def write_turns(self, value):
        path=self.root/'turns.json'
        save(path,value)
        return str(path)

    def test_invalid_turn_selection_writes_no_job(self):
        for turns in ({'wrong':[]},['ok',3]):
            with self.subTest(turns=turns),self.assertRaises(TestError):
                self.start(None,'--turns',self.write_turns(turns))
            self.assertFalse((self.session/'job.json').exists())

    def test_empty_say_writes_no_input(self):
        self.start()
        before=load(self.session/'inputs.json')
        with self.assertRaises(TestError):
            self.say('  ')
        self.assertEqual(load(self.session/'inputs.json'),before)

    def test_check_resume_uses_pinned_entries_after_manifest_change(self):
        dataset=self.root/'dataset'
        entries=[{'version':1,'file':f'call-{i}.json'} for i in range(3)]
        save(dataset/'manifest.json',{'calls':entries})
        save(dataset/'bundle-v1.json',source())
        for i,entry in enumerate(entries):
            save(dataset/entry['file'],{'call_id':f'synthetic-{i}'})
        report={'counts':{},'skips':[]}
        provider=FileProvider(self.session/'bridge')
        with patch.object(cli,'provider_for',return_value=provider), \
                patch.object(cli,'check_call',side_effect=Pending(self.root/'request.json')):
            self.run_cli('check','--dataset',dataset,'--out',self.root/'check.json',
                         '--session',self.session,'--routes','--limit','2')
        config=load(self.session/'job.json')
        self.assertEqual(config['entries'],entries[:2])
        self.assertEqual(digest({k:v for k,v in config.items() if k!='job_hash'}),config['job_hash'])
        save(dataset/'manifest.json',{'calls':[entries[2]]})
        with patch.object(cli,'provider_for',return_value=provider), \
                patch.object(cli,'check_call',return_value=report) as check:
            self.run_cli('resume','--session',self.session)
        self.assertEqual([c.args[1]['call_id'] for c in check.call_args_list],
                         ['synthetic-0','synthetic-1'])
        self.assertEqual(load(self.root/'check.json')['calls'],2)
        self.assertFalse((self.session/'pending.json').exists())
        dataset.joinpath('manifest.json').unlink()
        with patch.object(cli,'provider_for',return_value=provider), \
                patch.object(cli,'check_call',return_value=report):
            self.run_cli('resume','--session',self.session)
        # Selection and call content must both remain protected.
        config['entries'].pop()
        save(self.session/'job.json',config)
        with self.assertRaisesRegex(TestError,'settings changed'):
            self.run_cli('resume','--session',self.session)
        config['entries']=entries[:2]
        save(self.session/'job.json',config)
        save(dataset/'call-0.json',{'call_id':'changed-synthetic'})
        with patch.object(cli,'provider_for',return_value=provider), \
                self.assertRaisesRegex(TestError,'Dataset call changed'):
            self.run_cli('resume','--session',self.session)

    def test_invalid_check_limit_writes_nothing(self):
        for limit in ('0','-1'):
            with self.subTest(limit=limit),self.assertRaises(TestError):
                self.run_cli('check','--dataset',self.root/'missing','--out',self.root/'out.json',
                             '--session',self.session,'--routes','--limit',limit)
            self.assertFalse(self.session.exists())

    def test_busy_session_blocks_resume_say_and_end_in_other_process(self):
        self.start()
        before=load(self.session/'inputs.json')
        script=('from local_tester import cli; from pathlib import Path; import sys; '
                'cli.private_path=lambda path:Path(path).resolve(); '
                'sys.exit(cli.entrypoint(sys.argv[1:]))')
        with file_lock(self.session/'session.lock'):
            for command in ('resume','say','end'):
                args=['--text','Must not be added.'] if command=='say' else []
                result=subprocess.run([sys.executable,'-c',script,command,
                                       '--session',str(self.session),*args],
                                      cwd=Path(cli.__file__).resolve().parents[1],
                                      capture_output=True,text=True,timeout=15)
                self.assertEqual(result.returncode,2,result.stdout+result.stderr)
                self.assertIn('busy',result.stdout)
        self.assertEqual(load(self.session/'inputs.json'),before)
        self.run_cli('resume','--session',self.session)

    def test_one_lock_covers_rebuild_input_save_and_advance(self):
        self.start()
        real_save=cli.save
        state={'held':False,'acquisitions':0}

        @contextlib.contextmanager
        def tracked_lock(path):
            self.assertEqual(path,self.session/'session.lock')
            self.assertFalse(state['held'],'Nested session lock')
            with file_lock(path):
                state['held']=True
                state['acquisitions']+=1
                try:
                    yield
                finally:
                    state['held']=False

        def guarded_save(path,value):
            self.assertTrue(state['held'])
            return real_save(path,value)

        def guarded_provider(config,folder):
            self.assertTrue(state['held'])
            return FileProvider(folder/'bridge')

        with patch.object(cli,'file_lock',tracked_lock), \
                patch.object(cli,'save',guarded_save), \
                patch.object(cli,'provider_for',guarded_provider):
            self.say()
        self.assertEqual(state['acquisitions'],1)

    def test_openrouter_caller_opt_in_synthetic_and_cost_settings_remain(self):
        save(self.bundle,source())
        turns=self.write_turns(['Synthetic answer.'])
        args=['start','--bundle',self.bundle,'--session',self.session,
              '--provider','openrouter','--reply-model','vendor/test','--turns',turns,
              '--budget-usd','0.07','--max-output-tokens','123']
        with self.assertRaisesRegex(TestError,'allow-caller-data-to-openrouter'):
            self.run_cli(*args)
        self.assertFalse(self.session.exists())
        for flag in (['--input-class','synthetic'],['--allow-caller-data-to-openrouter']):
            with self.subTest(flag=flag):
                self.session=self.root/flag[0][2:]
                args[args.index('--session')+1]=self.session
                with patch.object(cli,'settings_env',return_value={'OPENROUTER_ACCOUNT':'sample'}), patch.object(cli,'provider_for',
                                  side_effect=lambda config,folder:FileProvider(folder/'bridge')):
                    self.run_cli(*args,*flag)
                config=load(self.session/'job.json')
                self.assertEqual(config['budget_usd'],0.07)
                self.assertEqual(config['max_output_tokens'],123)
                self.assertEqual(set(config['models'].values()),{'vendor/test'})


if __name__=='__main__':
    unittest.main()
