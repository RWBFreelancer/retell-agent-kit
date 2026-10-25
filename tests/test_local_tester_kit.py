"""Client-neutral adapter and sandbox guard checks. Synthetic data, no network."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
(ROOT/'results').mkdir(exist_ok=True)
sys.path.insert(0,str(ROOT/'tools'));sys.path.insert(0,str(ROOT/'kit'))
import retellkit
import testmodels
import flowkit
import sp
import retell_chat
from local_tester import source
from local_tester.common import TestError,report_path

MODEL='gpt-6-luna'

class AdapterTests(unittest.TestCase):
    def test_fetch_refuses_existing_dataset_without_changing_files(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'results') as folder:
            root=Path(folder);save_path=root/'manifest.json';save_path.write_text('{"old":true}')
            with patch.object(source,'private_path',return_value=root),self.assertRaisesRegex(TestError,'already exists'):
                source.fetch_calls('agent_synthetic',root,api=object())
            self.assertEqual(save_path.read_text(),'{"old":true}')
    def test_slug_needs_client_and_explicit_id_does_not(self):
        with self.assertRaises(TestError):source.resolve_agent('intake')
        self.assertEqual(source.resolve_agent('agent_synthetic'),'agent_synthetic')
        with patch.object(retellkit,'agent_config',return_value={'agent_id':'agent_synthetic'}) as resolve:
            self.assertEqual(source.resolve_agent('intake',{},'sample'),'agent_synthetic')
            resolve.assert_called_once_with('sample','intake')

    def test_client_selects_its_own_env_scope(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'results') as d:
            base=Path(d);client=base/'sample';client.mkdir();(client/'CLIENT.md').write_text('# Synthetic client')
            with patch.object(retellkit,'clients_root',return_value=base),patch.object(retellkit,'load_env',return_value={'OPENROUTER_ACCOUNT':'sample'}) as env:
                self.assertEqual(source.settings_env('sample')['OPENROUTER_ACCOUNT'],'sample')
                env.assert_called_once_with(client)
                with self.assertRaises(TestError):source.settings_env('../escape')

    def test_read_only_adapter_lists_current_endpoint_and_filters_agent(self):
        class Raw:
            def __init__(self):self.calls=[]
            def _request(self,method,path,body=None):
                self.calls.append((method,path,body))
                if path=='/v3/list-calls':return {'items':[{'call_id':'call_synthetic'}],'has_more':False}
                return {'call_id':'call_synthetic'}
        raw=Raw()
        with patch.object(retellkit,'RetellClient',return_value=raw):
            api=source.ReadOnlyRetell({})
            self.assertEqual(len(api.list_calls('agent_synthetic')),1)
            api.get_call('call_synthetic')
            self.assertEqual(raw.calls[0][2]['filter_criteria'],{'agent':[{'agent_id':'agent_synthetic'}]})
            self.assertEqual(raw.calls[1][0],'GET')
            self.assertFalse(hasattr(api,'update_agent'))

    def test_reports_cannot_put_client_ids_in_shared_kit(self):
        with self.assertRaises(TestError):report_path(ROOT/'results'/'client-report.json')

class ModelGuardTests(unittest.TestCase):
    def test_single_prompt_forces_and_verifies_fallbacks_in_all_states(self):
        cfg={'primary':{'model':'gpt-4.1'},'fallbacks':[{'model':'gpt-4.1','tier':'priority'}]}
        obj={'model_config':cfg,'states':[{'model_config':copy.deepcopy(cfg)}]}
        after=testmodels.force_llm(obj,MODEL);testmodels.verify_llm(after,MODEL)
        for location in (after,*after['states']):
            self.assertEqual(location['model_config']['fallbacks'][0]['model'],MODEL)
            location['model_config']['fallbacks'][0]['model']='gpt-4.1'
            with self.assertRaises(retellkit.RetellError):testmodels.verify_llm(after,MODEL)
            location['model_config']['fallbacks'][0]['model']=MODEL
    def flow(self):
        return {'nodes':[{'id':'step','model_config':{'primary':{'model':'gpt-4.1'},'backup':{'model':'gpt-4.1'}},
                          'instruction':{'text':'Keep this exact source sentence.'}}],
                'model_choice':{'model':'gpt-4.1'},'model_config':{'primary':{'model':'gpt-4.1'}},
                'tools':[{'parameters':{'properties':{'model_config':{'type':'string'}}}}]}

    def test_flow_forces_both_fields_nodes_and_backups_without_source_edit(self):
        before=self.flow();original=copy.deepcopy(before);after,count=testmodels.force_flow(before,MODEL)
        self.assertGreater(count,2);testmodels.verify_flow(after,MODEL)
        self.assertEqual(before,original)
        self.assertEqual(after['nodes'][0]['model_config']['backup']['model'],MODEL)
        self.assertEqual(after['tools'],before['tools'])

    def test_nullable_legacy_settings_are_supported(self):
        obj={'nodes':[],'model_choice':None,'model_config':None}
        after,_=testmodels.force_flow(obj,MODEL);testmodels.verify_flow(after,MODEL)

    def test_legacy_field_cannot_hide_wrong_or_missing_current_field(self):
        for cfg in ({'primary':{'model':'gpt-4.1'}},{'temperature':0}):
            with self.assertRaises(retellkit.RetellError):
                testmodels.verify_flow({'nodes':[],'model_choice':{'model':MODEL},'model_config':cfg},MODEL)

    def test_single_prompt_current_legacy_and_backup_are_forced(self):
        before={'model':'gpt-4.1','model_config':{'primary':{'model':'gpt-4.1'},'backup':{'model':'gpt-4.1'}},'general_prompt':'Synthetic prompt.'}
        after=testmodels.force_llm(before,MODEL);testmodels.verify_llm(after,MODEL)
        self.assertEqual(after['model_config']['backup']['model'],MODEL)
        self.assertIn('model_config',sp.clean_llm(after))
        self.assertEqual(before['model'],'gpt-4.1')

    def test_unconfigured_or_retired_model_fails_before_create(self):
        for model in ('gpt-4.1','gpt-4.1-nano','not-a-model'):
            with self.assertRaises(retellkit.RetellError):testmodels.force_flow(self.flow(),model)

class FakeClient:
    def __init__(self):self.chat_creates=0;self.deleted=[]
    def create_flow(self,obj):return {'conversation_flow_id':'conversation_flow_synthetic'}
    def create_llm(self,obj):return {'llm_id':'llm_synthetic'}
    def get_flow(self,ident):return {'nodes':[],'model_config':{'primary':{'model':'gpt-4.1'}},'model_choice':{'model':MODEL}}
    def get_llm(self,ident):return {'model':MODEL,'model_config':{'primary':{'model':'gpt-4.1'}}}
    def create_chat_agent(self,*args,**kwargs):self.chat_creates+=1;return {'agent_id':'agent_synthetic'}
    def delete_chat_agent(self,ident):self.deleted.append(('agent',ident))
    def delete_flow(self,ident):self.deleted.append(('flow',ident))
    def delete_llm(self,ident):self.deleted.append(('llm',ident))
    def _request(self,method,path,body=None):
        if path=='/create-conversation-flow':return self.create_flow(body)
        if path=='/create-chat-agent':return self.create_chat_agent(body)
        if method=='DELETE':self.deleted.append(('flow',path));return {}
        raise AssertionError('Unexpected request')

class StoredVerificationTests(unittest.TestCase):
    def test_both_legacy_drivers_stop_and_cleanup_before_chat(self):
        for driver,obj in ((flowkit.FlowSandbox,{'nodes':[]}),(sp.Sandbox,{'general_prompt':'Synthetic'})):
            fake=FakeClient()
            with patch.object(sp,'record'),patch.object(sp,'forget'),self.assertRaises(retellkit.RetellError):
                driver(fake,obj,model=MODEL)
            self.assertEqual(fake.chat_creates,0);self.assertEqual(len(fake.deleted),1)

    def test_trace_sandbox_verifies_stored_flow_and_cleans_on_mismatch(self):
        fake=FakeClient()
        with self.assertRaises(retellkit.RetellError):
            with retell_chat.Sandbox(fake,{'nodes':[]},model=MODEL):pass
        self.assertEqual(fake.chat_creates,0);self.assertEqual(len(fake.deleted),1)

if __name__=='__main__':unittest.main()
