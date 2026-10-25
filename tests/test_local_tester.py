"""Boundary and integration checks for the offline test runner. Synthetic data only."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
import threading
from unittest.mock import patch

from local_tester.code import run_code
from local_tester.common import Pending, TestError, digest, forbidden_model, load, object_schema, private_path, save
from local_tester.engine import FlowEngine, equation, mapped_values, ROLES
from local_tester.providers import FileProvider, OpenRouterProvider, submit
from local_tester.replay import check_call
from local_tester.source import scrub_config

MODELS={role:'test-model' for role in ROLES}
(Path(__file__).resolve().parents[1]/'results').mkdir(exist_ok=True)


def edge(target,condition=None):
    return {'destination_node_id':target,'transition_condition':condition or {'type':'prompt','prompt':'caller answered'}}


def bundle(nodes,start='start',fields=None):
    return {'flow':{'version':7,'start_node_id':start,'nodes':nodes,'global_prompt':'Test flow.',
                    'default_dynamic_variables':{},'start_speaker':'agent'},
            'agent':{'version':7,'post_call_analysis_data':fields or []}}


def say_node(name,text='A test question?',**extra):
    return {'id':name,'name':name,'type':'conversation',
            'instruction':{'type':'static_text','text':text},'edges':[],**extra}


END={'id':'end','type':'end','name':'end','edges':[]}


class FakeProvider:
    def __init__(self,answers=()):
        self.answers=list(answers);self.audit=[]
    def complete(self,task,payload,schema,model):
        self.audit.append({'task':task,'payload':copy.deepcopy(payload),'model':model})
        if not self.answers:
            raise AssertionError('Unexpected model request: '+task)
        result=self.answers.pop(0)
        from local_tester.common import validate
        validate(result,schema)
        return result


class EquationTests(unittest.TestCase):
    def eq(self,left,op,right='',**state):
        return equation({'equations':[{'left':left,'operator':op,'right':right}]},state)
    def test_string_equality_is_case_insensitive_not_numeric(self):
        self.assertTrue(self.eq('{{x}}','==','YES',x='yes'))
        self.assertFalse(self.eq('{{x}}','==','18.0',x='18'))
    def test_missing_and_blank_are_different_for_exists(self):
        self.assertFalse(self.eq('{{x}}','exists'))
        self.assertTrue(self.eq('{{x}}','exists',x=''))
    def test_bad_numeric_values_are_false(self):
        for value in ('','unknown','nan','inf'):
            self.assertFalse(self.eq('{{x}}','>','1',x=value))
    def test_contains_and_multi_equation_order(self):
        self.assertTrue(self.eq('{{x}}','Contains','y',x='YES'))
        self.assertTrue(equation({'operator':'||','equations':[
            {'left':'0','operator':'>','right':'1'},
            {'left':'2','operator':'>','right':'1'}]},{}))
        with self.assertRaises(TestError):self.eq('x','python eval','x')


class EngineTests(unittest.TestCase):
    def test_static_sentence_is_only_fixed_on_node_entry(self):
        p=FakeProvider([{'text':'A dynamic follow-up.'}])
        e=FlowEngine(bundle([say_node('start',text='A fixed opening.')]),p,MODELS,now_ms=1792800000000)
        e.start();e.user_turn('A test answer.')
        self.assertEqual([x['content'] for x in e.history if x['role']=='agent'],['A fixed opening.','A dynamic follow-up.'])
    def test_user_speaks_first_after_automatic_start_nodes(self):
        source=bundle([{'id':'start','type':'code','code':'return {x:"yes"};',
                       'response_variables':{'x':'x'},'edges':[],'else_edge':edge('question')},say_node('question')])
        source['flow']['start_speaker']='user'
        e=FlowEngine(source,FakeProvider(),MODELS,now_ms=1792800000000)
        e.start();self.assertEqual(e.current,'question');self.assertEqual(e.history,[])
    def test_equation_beats_prompt_and_keeps_model_offline(self):
        nodes=[say_node('start',edges=[edge('bad'),edge('end',{'type':'equation','equations':[
            {'left':'{{x}}','operator':'==','right':'yes'}]})]),say_node('bad'),END]
        p=FakeProvider();e=FlowEngine(bundle(nodes),p,MODELS,now_ms=1792800000000,initial_variables={'x':'YES'})
        e.start();e.user_turn('test')
        self.assertTrue(e.ended);self.assertEqual(p.audit,[])
    def test_always_beats_equation_and_prompt(self):
        nodes=[say_node('start',always_edge=edge('end'),edges=[edge('bad')]),say_node('bad'),END]
        e=FlowEngine(bundle(nodes),FakeProvider(),MODELS,now_ms=1792800000000)
        e.start();e.user_turn('test');self.assertTrue(e.ended)
    def test_skip_response_moves_without_caller(self):
        e=FlowEngine(bundle([say_node('start',skip_response_edge=edge('end')),END]),FakeProvider(),MODELS,now_ms=1792800000000)
        e.start();self.assertTrue(e.ended);self.assertEqual(len(e.history),1)
    def test_full_chat_extract_code_branch_and_postcall_are_separate(self):
        fields=[{'name':'qualified','type':'boolean','description':'Is this qualified?'}]
        nodes=[say_node('start',edges=[edge('extract')]),
               {'id':'extract','type':'extract_dynamic_variables','variables':[
                   {'name':'answer','type':'boolean','description':'Did the caller agree?'}],
                'edges':[],'else_edge':edge('code')},
               {'id':'code','type':'code','code':'return {counter:"1"};',
                'response_variables':{'counter':'counter'},'edges':[],'else_edge':edge('branch')},
               {'id':'branch','type':'branch','edges':[edge('end',{'type':'equation','equations':[
                   {'left':'{{counter}}','operator':'>','right':'0'}]})]},END]
        p=FakeProvider([{'choice':'EDGE:0'},{'answer':True},{'qualified':True}])
        e=FlowEngine(bundle(nodes,fields=fields),p,MODELS,now_ms=1792800000000)
        e.start();e.user_turn('yes');e.finish()
        self.assertTrue(e.ended);self.assertEqual(e.variables['answer'],'true')
        self.assertEqual(e.analysis,{'qualified':True});self.assertNotIn('qualified',e.variables)
        self.assertNotIn('variables',p.audit[-1]['payload'])
    def test_global_entry_return_and_cooldown(self):
        nodes=[say_node('start'),say_node('handler',global_node_setting={
            'condition':'caller asks a side question','cool_down':3,'go_back_conditions':[
                {'transition_condition':{'type':'equation','equations':[
                    {'left':'yes','operator':'==','right':'yes'}]}}]}),END]
        p=FakeProvider([{'choice':'GLOBAL:handler'}]);e=FlowEngine(bundle(nodes),p,MODELS,now_ms=1792800000000)
        e.start();e.user_turn('side question');self.assertEqual(e.current,'handler')
        e.user_turn('continue');self.assertEqual(e.current,'start')
        self.assertFalse(any(x['id']=='GLOBAL:handler' for x in e.candidates(True)))
    def test_external_node_requires_fixture_and_never_contacts_url(self):
        source=bundle([{'id':'start','type':'function','url':'https://example.invalid/write',
                        'edges':[],'else_edge':edge('end'),'response_variables':{'ok':'ok'}},END])
        with self.assertRaises(TestError):FlowEngine(source,FakeProvider(),MODELS,now_ms=1792800000000)
        e=FlowEngine(source,FakeProvider(),MODELS,now_ms=1792800000000,fixtures={'start':{'output':{'ok':True}}})
        e.start();self.assertTrue(e.ended);self.assertEqual(e.variables['ok'],'true')
    def test_flex_mode_is_not_silently_approximated(self):
        source=bundle([say_node('start')]);source['flow']['flex_mode']=True
        with self.assertRaises(TestError):FlowEngine(source,FakeProvider(),MODELS,now_ms=1792800000000)
    def test_external_code_can_use_a_fixture_without_execution(self):
        source=bundle([{'id':'start','type':'code','code':'return {x:fetch("https://example.invalid")};',
                       'response_variables':{'x':'x'},'edges':[],'else_edge':edge('end')},END])
        e=FlowEngine(source,FakeProvider(),MODELS,now_ms=1792800000000,fixtures={'start':{'output':{'x':'mocked'}}})
        e.start();self.assertTrue(e.ended);self.assertEqual(e.variables['x'],'mocked')
        self.assertEqual(e.events[1]['event'],'mock')
    def test_silent_turn_and_end_are_explicit(self):
        e=FlowEngine(bundle([say_node('start')]),FakeProvider(),MODELS,now_ms=1792800000000);e.start()
        with self.assertRaises(TestError):e.user_turn('')
        self.assertEqual(e.finish(),{});self.assertTrue(e.ended)
    def test_nested_response_mapping(self):
        self.assertEqual(mapped_values({'a':[{'ok':False}]},{'flag':'$.a[0].ok'}),{'flag':'false'})
        with self.assertRaises(TestError):mapped_values({}, {'x':'not_here'})


class CodeTests(unittest.TestCase):
    def test_fixed_clock_and_counter(self):
        self.assertEqual(run_code('return {n:String(Number(dv.n)+1),now:Date.now()};',{'n':'2'},1234),{'n':'3','now':1234})
    def test_network_process_and_host_escape_are_blocked(self):
        for code in ('return {x:fetch("https://example.invalid")};',
                     'return {x:process.env};',
                     'return {x:require("node:fs")};',
                     'return {x:dv.constructor.constructor("return process")()};'):
            with self.subTest(code=code),self.assertRaises(TestError):run_code(code,{},0)
    def test_infinite_loop_stops(self):
        with self.assertRaises(TestError):run_code('while(true) {}',{},0)


class BridgeTests(unittest.TestCase):
    def test_disallowed_model_aliases_cannot_bypass_selection_policy(self):
        for name in ('gpt-6-astra','openai/gpt-4.1','openai/gpt-4.1-2025-04-14','openai/gpt-4.1:free'):
            self.assertTrue(forbidden_model(name))
        for name in ('gpt-6-sol','gpt-6.1-sol','gpt-6-luna','openai/gpt-4.1-mini'):
            self.assertFalse(forbidden_model(name))
    def test_pending_answer_resume_and_stale_response_rejection(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'results') as d:
            provider=FileProvider(d);schema=object_schema({'choice':{'type':'string','enum':['STAY']}})
            with self.assertRaises(Pending) as caught:provider.complete('route',{'x':1},schema,'gpt-6-sol')
            request=caught.exception.path
            with self.assertRaises(TestError):submit(request,{'choice':'STAY'},'gpt-6-luna')
            with self.assertRaises(TestError):submit(request,{'choice':'other'},'gpt-6-sol')
            destination=submit(request,{'choice':'STAY'},'gpt-6-sol')
            self.assertEqual(FileProvider(d).complete('route',{'x':1},schema,'gpt-6-sol'),{'choice':'STAY'})
            response=load(destination);response['fingerprint']='wrong';save(destination,response)
            with self.assertRaises(TestError):FileProvider(d).complete('route',{'x':1},schema,'gpt-6-sol')
    def test_caller_data_cannot_be_saved_in_repo(self):
        with self.assertRaises(TestError):private_path(Path(__file__).resolve().parents[1]/'results'/'caller.json')
    def test_credentials_are_removed_from_imported_settings(self):
        self.assertEqual(scrub_config({'headers':{'x':'secret'},'text':'abc secret-value-1234'},['secret-value-1234']),
                         {'headers':'[OMITTED]','text':'abc [OMITTED]'})


class RouterProviderTests(unittest.TestCase):
    def record(self):
        return {'id':'vendor/test','context_length':100000,'pricing':{'prompt':'0.000001','completion':'0.000002'},
                'supported_parameters':['response_format']}
    def test_budget_stops_before_request(self):
        p=OpenRouterProvider('synthetic-key',[self.record()],budget_usd=0.000001)
        with patch('local_tester.providers.http_json') as http,self.assertRaises(TestError):
            p.complete('route',{},object_schema({}),'vendor/test')
        http.assert_not_called()
    def test_wrong_model_and_invalid_schema_fail(self):
        for response in ({'model':'vendor/other','choices':[]},
                         {'model':'vendor/test','choices':[{'finish_reason':'stop','message':{'content':'{"choice":123}'}}]}):
            p=OpenRouterProvider('synthetic-key',[self.record()],budget_usd=1)
            with patch('local_tester.providers.http_json',return_value=response),self.assertRaises(TestError):
                p.complete('route',{},object_schema({'choice':{'type':'string'}}),'vendor/test')
    def test_success_is_cached_and_cost_ledger_survives_resume(self):
        response={'model':'vendor/test','usage':{'cost':0.001},'choices':[
            {'finish_reason':'stop','message':{'content':'{"choice":"STAY"}'}}]}
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'results') as d:
            kwargs={'ledger':Path(d)/'usage.json','cache':Path(d)/'cache'}
            schema=object_schema({'choice':{'type':'string'}})
            with patch('local_tester.providers.http_json',return_value=response) as http:
                p=OpenRouterProvider('synthetic-key',[self.record()],budget_usd=1,**kwargs)
                p.complete('route',{},schema,'vendor/test')
                q=OpenRouterProvider('synthetic-key',[self.record()],budget_usd=1,**kwargs)
                self.assertEqual(q.complete('route',{},schema,'vendor/test'),{'choice':'STAY'})
                self.assertEqual(http.call_count,1)
                self.assertEqual(len(q.audit),1)

    def test_concurrent_requests_cannot_share_the_same_unused_budget(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'results') as d:
            kwargs={'ledger':Path(d)/'usage.json','cache':Path(d)/'cache'}
            first=OpenRouterProvider('synthetic-key',[self.record()],budget_usd=.008,**kwargs)
            second=OpenRouterProvider('synthetic-key',[self.record()],budget_usd=.008,**kwargs)
            started=threading.Event();release=threading.Event();failures=[]
            def http(*args):
                started.set();release.wait(3)
                return {'model':'vendor/test','choices':[{'finish_reason':'stop','message':{'content':'{}'}}]}
            def work():
                try:first.complete('x',{},object_schema({}),'vendor/test')
                except Exception as e:failures.append(e)
            with patch('local_tester.providers.http_json',side_effect=http) as remote:
                thread=threading.Thread(target=work);thread.start()
                self.assertTrue(started.wait(3))
                try:
                    with self.assertRaises(TestError):second.complete('y',{},object_schema({}),'vendor/test')
                finally:release.set();thread.join(3)
                self.assertFalse(failures);self.assertEqual(remote.call_count,1)
            rows=load(Path(d)/'usage.json')
            self.assertEqual(len(rows),1);self.assertLessEqual(rows[0]['reserved_usd'],.008)

    def test_uncertain_billed_request_is_not_automatically_repeated(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'results') as d:
            kwargs={'ledger':Path(d)/'usage.json','cache':Path(d)/'cache'}
            with patch('local_tester.providers.http_json',side_effect=TestError('timeout')) as remote:
                for _ in range(2):
                    p=OpenRouterProvider('synthetic-key',[self.record()],budget_usd=1,**kwargs)
                    with self.assertRaises(TestError):p.complete('x',{},object_schema({}),'vendor/test')
                self.assertEqual(remote.call_count,1)


class HistoricalTests(unittest.TestCase):
    def test_initial_code_sees_start_node_name(self):
        source=bundle([{'id':'start','name':'First code','type':'code','code':'return {name:dv.current_node};',
                       'response_variables':{'name':'name'},'edges':[],'else_edge':edge('end')},END])
        call={'call_id':'call_synthetic','agent_version':7,'start_timestamp':1792800000000,
              'transcript_with_tool_calls':[
                  {'role':'tool_call_invocation','name':'First code','tool_call_id':'x'},
                  {'role':'tool_call_result','tool_call_id':'x','content':'{"name":"First code"}'}]}
        self.assertEqual(check_call(source,call)['counts']['code'],{'checked':1,'matched':1})
    def test_recorded_code_mismatch_is_a_failure_not_a_pass(self):
        source=bundle([{'id':'start','name':'Counter','type':'code','code':'return {n:"1"};',
                        'response_variables':{'n':'n'},'edges':[],'else_edge':edge('end')},END])
        call={'call_id':'call_synthetic','agent_version':7,'start_timestamp':1792800000000,
              'transcript_with_tool_calls':[
                  {'role':'tool_call_invocation','name':'Counter','tool_call_id':'x'},
                  {'role':'tool_call_result','tool_call_id':'x','content':'{"n":"2"}'},
                  {'role':'node_transition','former_node_id':'start','new_node_id':'end'}]}
        report=check_call(source,call)
        self.assertEqual(report['counts']['code'],{'checked':1,'matched':0})
        self.assertEqual(report['counts']['deterministic_route'],{'checked':1,'matched':1})
    def test_future_answers_and_labels_do_not_enter_route_payload(self):
        source=bundle([say_node('start',edges=[edge('end')]),END])
        call={'call_id':'call_synthetic','agent_version':7,'start_timestamp':1792800000000,
              'transcript_with_tool_calls':[
                  {'role':'user','content':'first'},
                  {'role':'node_transition','former_node_id':'start','new_node_id':'end'},
                  {'role':'agent','content':'FUTURE_TEXT'}]}
        p=FakeProvider([{'choice':'EDGE:0'}]);report=check_call(source,call,p,MODELS,check_routes=True)
        encoded=json.dumps(p.audit)
        self.assertNotIn('FUTURE_TEXT',encoded);self.assertNotIn('expected',encoded)
        self.assertEqual(report['counts']['model_route'],{'checked':1,'matched':1})


if __name__=='__main__':unittest.main()
