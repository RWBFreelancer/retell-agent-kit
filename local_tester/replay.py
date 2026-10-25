"""Historical checks with separate code, route, extraction and analysis scores.

Observed behavior is a comparison target, not proof of business correctness.
Model inputs never contain future turns, final flow variables, or target labels.
"""
from __future__ import annotations

import copy
import json

from .code import run_code
from .common import TestError, fields_schema, object_schema
from .engine import FlowEngine, mapped_values, starting_variables, text_value


class NeedModel(Exception):
    pass


class Offline:
    audit=[]
    def complete(self, *args):
        raise NeedModel()


def initial_state(flow, call):
    return starting_variables(flow,call['start_timestamp'])


def check_call(bundle, call, provider=None, models=None, *, check_routes=False,
               check_extracts=False, check_analysis=False):
    flow=bundle['flow']
    if flow.get('version')!=call.get('agent_version'):
        raise TestError('The recorded call needs its exact flow version.')
    models=models or {r:'offline' for r in ('reply','route','extract','analysis','review')}
    provider=provider or Offline()
    nodes={n['id']:n for n in flow['nodes']}
    by_name={n.get('name'):n for n in flow['nodes']}
    events=call.get('transcript_with_tool_calls',[])
    state=initial_state(flow,call)
    history=[]
    current=flow['start_node_id']
    entries=[]
    globals_last={}
    returns=[]
    checks=[]
    skips=[]
    invocations={}

    def probe(source, online=False):
        engine=FlowEngine(bundle,provider if online else Offline(),models,
                          now_ms=call['start_timestamp'],initial_variables=state)
        engine.current=source
        engine.variables=dict(state)
        engine.history=copy.deepcopy(history)
        engine.step=len(entries)
        engine.global_last=dict(globals_last)
        engine.returns=copy.deepcopy(returns)
        return engine

    for i,event in enumerate(events):
        role=event.get('role')
        if role=='node_transition':
            source=event.get('former_node_id');target=event.get('new_node_id')
            node=nodes.get(source,{})
            if event.get('transition_type')=='interrupt_go_back':
                skips.append({'kind':'voice_rollback','event_index':i,'node':source,
                              'reason':'Voice interruption rollback is outside text-runner support.'})
            elif node:
                try:
                    engine=probe(source)
                    if node.get('skip_response_edge'):
                        predicted=node['skip_response_edge']['destination_node_id']
                    else:
                        engine.route(after_user=False)
                        predicted=engine.current
                    checks.append({'kind':'deterministic_route','event_index':i,'node':source,
                                   'expected':target,'predicted':predicted,'match':predicted==target})
                except NeedModel:
                    pass
                except TestError as exc:
                    skips.append({'kind':'deterministic_route','event_index':i,'node':source,'reason':str(exc)})
            if event.get('transition_type')=='global' and source in nodes:
                returns.append({'global':target,'return':source})
                globals_last[target]=len(entries)+1
            elif returns and source==returns[-1]['global']:
                returns.pop()
            current=target
            entries.append(target)
            if source in nodes:
                state['previous_node']=nodes[source].get('name',source)
            if target in nodes:
                state['current_node']=nodes[target].get('name',target)
        elif role=='tool_call_invocation':
            node=nodes.get(current,{})
            if node.get('name')!=event.get('name'):
                node=by_name.get(event.get('name'),{})
            invocations[event.get('tool_call_id')]={'node':node,'state':dict(state),'history':copy.deepcopy(history)}
        elif role=='tool_call_result':
            invocation=invocations.get(event.get('tool_call_id'),{})
            node=invocation.get('node',{})
            try:
                output=json.loads(event.get('content',''))
            except (ValueError,TypeError):
                skips.append({'kind':'tool','event_index':i,'reason':'Tool result is not JSON.'})
                continue
            if not isinstance(output,dict):
                continue
            if node.get('type')=='code':
                try:
                    predicted=run_code(node['code'],invocation['state'],call['start_timestamp'])
                    mapping=node.get('response_variables',{})
                    actual_values=mapped_values(output,mapping)
                    predicted_values=mapped_values(predicted,mapping)
                    checks.append({'kind':'code','event_index':i,'node':node['id'],
                                   'match':actual_values==predicted_values,
                                   'differing_fields':[k for k in actual_values if actual_values[k]!=predicted_values.get(k)]})
                except TestError as exc:
                    skips.append({'kind':'code','event_index':i,'node':node['id'],'reason':str(exc)})
            elif node.get('type')=='extract_dynamic_variables' and check_extracts:
                fields=node.get('variables',[])
                prediction=provider.complete('extract_variables',{
                    'global_prompt':flow.get('global_prompt',''),'fields':fields,
                    'transcript':invocation['history'],'variables':invocation['state'],
                    'rule':'Extract from this prefix only. Do not invent a future answer.'},
                    fields_schema(fields),models['extract'])
                for field in fields:
                    key=field['name']
                    checks.append({'kind':'extract_field','event_index':i,'node':node['id'],'field':key,
                                   'match':text_value(output.get(key))==text_value(prediction.get(key))})
            if node.get('type')=='code':
                state.update(mapped_values(output,node.get('response_variables',{})))
            else:
                # Past recorded state is intentionally supplied in this mode.
                # It is not evidence that the candidate generated that state.
                state.update({k:text_value(v) for k,v in output.items()})
        elif role in ('user','agent') and event.get('content','').strip():
            history.append({'role':role,'content':event['content']})
            if role!='user' or not check_routes or current not in nodes:
                continue
            node=nodes[current]
            if node['type']!='conversation' or node.get('skip_response_edge'):
                continue
            subsequent=[]
            next_message=None
            for e in events[i+1:]:
                if e.get('role') in ('user','agent'):
                    next_message=e;break
                subsequent.append(e)
            hops=[e for e in subsequent if e.get('role')=='node_transition']
            first=next((e for e in hops if e.get('former_node_id')==current),None)
            if first:
                expected=first['new_node_id']
            elif hops or not next_message or next_message['role']!='agent':
                skips.append({'kind':'model_route','event_index':i,'node':current,'reason':'No unambiguous next route event.'})
                continue
            else:
                expected=current
            engine=probe(current,online=True)
            engine.route(after_user=True)
            checks.append({'kind':'model_route','event_index':i,'node':current,'expected':expected,
                           'predicted':engine.current,'match':engine.current==expected})

    if check_analysis:
        fields=bundle.get('agent',{}).get('post_call_analysis_data',[])
        if fields:
            answer=provider.complete('post_call_analysis',{
                'transcript':history,'fields':fields,
                'rule':'Analyze the transcript. No expected values or final flow variables are supplied.'},
                fields_schema(fields),models['analysis'])
            expected=call.get('call_analysis',{}).get('custom_analysis_data',{})
            for field in fields:
                key=field['name']
                if key not in expected:
                    skips.append({'kind':'analysis_field','field':key,'reason':'No stored field to compare.'})
                else:
                    checks.append({'kind':'analysis_field','field':key,
                                   'match':text_value(answer.get(key))==text_value(expected[key])})
    counts={}
    for item in checks:
        group=counts.setdefault(item['kind'],{'checked':0,'matched':0})
        group['checked']+=1;group['matched']+=int(item['match'])
    return {'call_id':call['call_id'],'version':flow['version'],'counts':counts,
            'checks':checks,'skips':skips,
            'mode':'historical prefix comparison; recorded prior tool state supplied',
            'warning':'Agreement with history is not correctness or full generated-chat fidelity.'}
