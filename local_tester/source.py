"""Read-only Retell import. Store real-call data outside the repository."""
from __future__ import annotations

import sys
from pathlib import Path

from .common import ROOT, TestError, digest, load, private_path, save
sys.path.insert(0,str(ROOT/'kit'))


def load_bundle(path):
    obj=load(path)
    if not isinstance(obj,dict):raise TestError('Flow export must be an object.')
    if isinstance(obj.get('flow'),dict):return obj
    flow=obj.get('conversationFlow') or obj.get('conversation_flow')
    if flow is None and isinstance(obj.get('nodes'),list):flow=obj
    if not isinstance(flow,dict) or not isinstance(flow.get('nodes'),list):
        raise TestError('No conversation flow found. Single-prompt agents need the single-prompt tools.')
    agent=dict(obj.get('agent') or {})
    fields=obj.get('post_call_analysis_data',obj.get('postCallAnalysisData'))
    if fields is not None:agent['post_call_analysis_data']=fields
    return {'format':'retell-local-agent-v1','flow':flow,'agent':safe_agent(agent)}


def context_path(client_name=None):
    from retellkit import clients_root
    if not client_name:
        return Path.cwd()
    base=clients_root().resolve()
    folder=(base/client_name).resolve()
    if base not in folder.parents or not (folder/'CLIENT.md').is_file():
        raise TestError('Choose an existing client folder with CLIENT.md.')
    return folder


def settings_env(client_name=None):
    from retellkit import load_env
    return load_env(context_path(client_name))


class ReadOnlyRetell:
    """Only read methods. POST is used only for the documented call-list read."""
    def __init__(self, env):
        from retellkit import RetellClient
        self.env=env
        self._api=RetellClient(env)
    def get_agent(self, ident, version=None):return self._api.get_agent(ident,version)
    def get_flow(self, ident, version=None):return self._api.get_flow(ident,version)
    def get_call(self, ident):return self._api._request('GET','/v2/get-call/'+ident)
    def list_calls(self, agent_id, limit=100):
        rows=[];key=None
        while len(rows)<limit:
            body={'limit':min(limit-len(rows),1000),'sort_order':'descending',
                  'filter_criteria':{'agent':[{'agent_id':agent_id}]}}
            if key:body['pagination_key']=key
            page=self._api._request('POST','/v3/list-calls',body=body)
            rows.extend(page.get('items') or [])
            next_key=page.get('pagination_key')
            if not page.get('has_more'):break
            if not next_key or next_key==key:raise TestError('Call list has no advancing page key.')
            key=next_key
        return rows[:limit]


def client(client_name=None):
    return ReadOnlyRetell(settings_env(client_name))


def resolve_agent(key, env=None, client_name=None):
    if key.startswith('agent_'):
        return key
    if not client_name:
        raise TestError('An agent slug needs --client. Or give an explicit agent ID.')
    from retellkit import agent_config
    cfg=agent_config(client_name,key)
    if not cfg.get('agent_id'):raise TestError('The selected AGENT.md has no agent_id.')
    return cfg['agent_id']


def safe_agent(agent):
    # Webhook URLs, headers, tool credentials, recordings and custom metadata
    # are not needed for the clone. Do not put them in the local bundle.
    fields = ('agent_id','agent_name','version','is_published','post_call_analysis_data',
              'post_call_analysis_model','post_call_analysis_setting','language',
              'voice_id','voice_model','stt_mode','denoising_mode','responsiveness',
              'interruption_sensitivity','reminder_trigger_ms','reminder_max_count',
              'end_call_after_silence_ms','max_call_duration_ms','response_engine')
    return {k:agent[k] for k in fields if k in agent}


def scrub_config(value, secrets=()):
    if isinstance(value, dict):
        return {k:('[OMITTED]' if k.lower() in ('headers','api_key','token','authorization','credentials')
                   else scrub_config(v,secrets)) for k,v in value.items()}
    if isinstance(value, list):
        return [scrub_config(v,secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            if len(secret) >= 12:
                value = value.replace(secret,'[OMITTED]')
    return value


def import_agent(agent_key, version=None, api=None, client_name=None):
    api = api or client(client_name)
    agent_id = resolve_agent(agent_key, api.env, client_name)
    agent = api.get_agent(agent_id, version)
    engine = agent.get('response_engine', {})
    flow_id = engine.get('conversation_flow_id')
    if not flow_id:
        raise TestError('This tool needs a Retell conversation-flow agent.')
    actual_version = agent['version']
    flow = api.get_flow(flow_id, actual_version)
    if flow.get('version') != actual_version:
        raise TestError('Agent and flow versions differ. Import refused.')
    secrets = [v for k,v in api.env.items() if any(w in k.lower() for w in ('key','secret','token'))]
    bundle = {'format':'retell-local-agent-v1', 'agent':safe_agent(agent), 'flow':flow}
    bundle = scrub_config(bundle,secrets)
    bundle['source_schema_hash'] = digest(bundle['agent'].get('post_call_analysis_data', []))
    return bundle


def fetch_calls(agent_key, directory, limit=50, call_ids=None, api=None, client_name=None):
    api = api or client(client_name)
    directory = private_path(directory)
    # Never replace part of an existing dataset. Failed downloads stay isolated.
    try:directory.mkdir(parents=True,exist_ok=False)
    except FileExistsError:raise TestError('Dataset folder already exists. Choose a new folder.')
    agent_id = resolve_agent(agent_key, api.env, client_name)
    rows = ([{'call_id': x} for x in call_ids] if call_ids else
            api.list_calls(agent_id, limit=max(limit*4,100)))
    selected=[]
    versions={}
    examined=0
    for row in rows:
        call = api.get_call(row['call_id'])
        examined+=1
        if call.get('agent_id') != agent_id:
            raise TestError('Recorded call belongs to a different agent.')
        if not any(t.get('role')=='user' and t.get('content','').strip()
                   for t in call.get('transcript_object',[])):
            continue
        if not call.get('transcript_with_tool_calls'):
            continue
        version=call['agent_version']
        if version not in versions:
            bundle=import_agent(agent_id,version,api,client_name)
            save(directory/f'bundle-v{version}.json',bundle)
            versions[version]=bundle['source_schema_hash']
        filename=f'call-{len(selected)+1:03d}.json'
        # Store only data needed for the test. Exclude public log URLs, audio,
        # headers, webhook URLs, and unrelated custom metadata.
        keys=('call_id','agent_id','agent_version','start_timestamp','end_timestamp',
              'call_type','disconnection_reason','transcript_object','transcript_with_tool_calls',
              'call_analysis','collected_dynamic_variables')
        save(directory/filename,{k:call[k] for k in keys if k in call})
        selected.append({'file':filename,'call_id':call['call_id'],'version':version,
                         'start_timestamp':call.get('start_timestamp')})
        if len(selected)>=limit:
            break
    manifest={'agent_id':agent_id,'selected':len(selected),'examined':examined,
              'schema_hashes':versions,'calls':selected,
              'selection':'newest recorded speaking calls with tool/node events; not a random sample'}
    save(directory/'manifest.json',manifest)
    return manifest
