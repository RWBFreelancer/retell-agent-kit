"""One offline flow engine for both model providers.

Pure structure runs in code. Language decisions use the selected provider.
The engine has no HTTP client and cannot call Retell, n8n, or tool URLs.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import math
import re

from .code import run_code
from .common import TestError, digest, fields_schema, forbidden_model, object_schema

SUPPORTED = {'conversation', 'code', 'branch', 'extract_dynamic_variables', 'end'}
ROLES = ('reply', 'route', 'extract', 'analysis', 'review')


def clock_variables(now_ms):
    """Fixed Pacific clock, including US DST rules in force since 2007."""
    now=dt.datetime.fromtimestamp(int(now_ms)/1000,dt.timezone.utc)
    if now.year<2007:
        raise TestError('Pacific clock tests require a date in 2007 or later.')
    def nth_sunday(month,n):
        first=dt.datetime(now.year,month,1,tzinfo=dt.timezone.utc)
        return 1+(6-first.weekday())%7+7*(n-1)
    begin=dt.datetime(now.year,3,nth_sunday(3,2),10,tzinfo=dt.timezone.utc)
    end=dt.datetime(now.year,11,nth_sunday(11,1),9,tzinfo=dt.timezone.utc)
    pacific=now-dt.timedelta(hours=7 if begin<=now<end else 8)
    day=('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')[pacific.weekday()]
    month=('January','February','March','April','May','June','July','August','September','October','November','December')[pacific.month-1]
    text=f'{day}, {month} {pacific.day}, {pacific.year} {pacific.hour%12 or 12}:{pacific.minute:02d}:{pacific.second:02d} {"AM" if pacific.hour<12 else "PM"}'
    return {'current_time_ms':str(int(now_ms)),'current_time_America/Los_Angeles':text}


def text_value(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return str(value)


def starting_variables(flow, now_ms, supplied=None):
    variables={k:text_value(v) for k,v in flow.get('default_dynamic_variables',{}).items()}
    variables.update({k:text_value(v) for k,v in (supplied or {}).items()})
    for key in [k for k in variables if k.startswith('current_time_')]:
        del variables[key]
    variables.update(clock_variables(now_ms))
    first=next(n for n in flow['nodes'] if n['id']==flow['start_node_id'])
    variables['current_node']=first.get('name',first['id'])
    variables['previous_node']=''
    return variables


def render(text, variables):
    return re.sub(r'\{\{([^{}]+)\}\}', lambda m: text_value(variables.get(m[1].strip(), '')), text or '')


def operand(value, variables):
    match = re.fullmatch(r'\{\{([^{}]+)\}\}', str(value))
    if match:
        key = match[1].strip()
        return key in variables, text_value(variables.get(key, ''))
    return True, render(text_value(value), variables)


def equation(condition, variables):
    """Retell equation subset. String equality is case-insensitive, not numeric."""
    outcomes = []
    for eq in condition.get('equations', []):
        present, left = operand(eq.get('left', ''), variables)
        _, right = operand(eq.get('right', ''), variables)
        op = eq.get('operator', '').lower().replace('_', ' ').strip()
        if op in ('exists', 'does not exist'):
            result = present if op == 'exists' else not present
        elif op in ('==', '!='):
            result = left.casefold() == right.casefold()
            if op == '!=':
                result = not result
        elif op in ('contains', 'not contains'):
            result = right.casefold() in left.casefold()
            if op == 'not contains':
                result = not result
        elif op in ('>', '>=', '<', '<='):
            try:
                a, b = float(left), float(right)
                result = bool(left.strip() and right.strip() and math.isfinite(a) and math.isfinite(b))
                if result:
                    result = {'>': lambda: a > b, '>=': lambda: a >= b,
                              '<': lambda: a < b, '<=': lambda: a <= b}[op]()
            except (TypeError, ValueError):
                result = False
        else:
            raise TestError(f'Unsupported equation operator: {op}')
        outcomes.append(result)
    join = condition.get('operator', '&&')
    if join not in ('&&', '||'):
        raise TestError('Unsupported equation join. Use && or ||.')
    return bool(outcomes) and (all(outcomes) if join == '&&' else any(outcomes))


def mapped_values(output, mapping):
    values = {}
    for name, path in (mapping or {}).items():
        if not isinstance(path, str):
            raise TestError('Unsupported response-variable mapping.')
        path = re.sub(r'\[(\d+)\]', r'.\1', path.removeprefix('$.'))
        value = output
        for part in path.split('.'):
            if part in ('', '$'):
                continue
            if isinstance(value, dict) and part in value:
                value = value[part]
            elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                raise TestError(f'Response mapping did not find field: {name}')
        values[name] = text_value(value)
    return values


def validate_flow(flow, fixtures=None):
    if flow.get('flex_mode') or flow.get('components'):
        raise TestError('Flex mode and components are not supported. Use a rigid flow without components.')
    nodes = flow.get('nodes', [])
    index = {n['id']: n for n in nodes}
    if len(index) != len(nodes) or flow.get('start_node_id') not in index:
        raise TestError('Flow has duplicate node IDs or an invalid start node.')
    fixtures = fixtures or {}
    for n in nodes:
        if n['type'] not in SUPPORTED and n['id'] not in fixtures:
            raise TestError(f"Node {n['id']} needs an explicit local fixture for type {n['type']}.")
        if n.get('wait_for_result') is False or n.get('skippable'):
            raise TestError(f"Node {n['id']} uses async execution or memory skipping. Not supported.")
        for e in list(n.get('edges', [])) + [n.get(k) for k in ('always_edge','else_edge','skip_response_edge') if n.get(k)]:
            if e.get('destination_node_id') not in index:
                raise TestError(f"Node {n['id']} has an invalid destination.")
    return index


class FlowEngine:
    def __init__(self, bundle, provider, models, *, now_ms, initial_variables=None,
                 fixtures=None, max_auto_steps=100, history_window=15):
        self.bundle = copy.deepcopy(bundle)
        self.flow = self.bundle.get('flow', self.bundle)
        self.agent = self.bundle.get('agent', {})
        self.fixtures = fixtures or {}
        self.nodes = validate_flow(self.flow, self.fixtures)
        if any(not models.get(role) for role in ROLES):
            raise TestError('Select reply, route, extract, analysis, and review models.')
        if any(forbidden_model(value) for value in models.values()):
            raise TestError('Astra and gpt-4.1 are excluded from this test tool.')
        self.models = dict(models)
        self.provider = provider
        self.now_ms = int(now_ms)
        self.variables = starting_variables(self.flow,self.now_ms,initial_variables)
        self.history = []
        self.events = []
        self.current = None
        self.returns = []
        self.global_last = {}
        self.step = 0
        self.ended = False
        self.analysis = None
        self.review = None
        self.max_auto_steps = max_auto_steps
        self.history_window = history_window
        self.entry_spoken = False

    def context(self, node=None, full_history=False):
        return {'global_prompt': render(self.flow.get('global_prompt', ''), self.variables),
                'node': node or self.nodes[self.current], 'variables': dict(self.variables),
                'fixed_time_utc': dt.datetime.fromtimestamp(self.now_ms/1000, dt.timezone.utc).isoformat(),
                'transcript': copy.deepcopy(self.history if full_history else self.history[-self.history_window:])}

    def model(self, role, task, payload, schema):
        output = self.provider.complete(task, payload, schema, self.models[role])
        self.events.append({'event': 'model', 'role': role, 'model': self.models[role], 'task': task})
        return output

    def move(self, destination, cause, global_entry=False, returning=False):
        if destination not in self.nodes:
            raise TestError('Model selected a node outside the flow.')
        old = self.current
        if global_entry:
            self.returns.append({'global': destination, 'return': old})
            self.global_last[destination] = self.step + 1
        elif returning:
            self.returns.pop()
        elif self.returns and old == self.returns[-1]['global']:
            # A normal edge exits that handler. A stale return must not survive.
            self.returns.pop()
        self.current = destination
        self.entry_spoken = False
        self.step += 1
        if self.step > 2000:
            raise TestError('Session exceeded 2000 node entries. Check for a loop.')
        self.variables['previous_node'] = self.nodes[old].get('name', old) if old else ''
        self.variables['current_node'] = self.nodes[destination].get('name', destination)
        self.events.append({'event': 'transition', 'from': old, 'to': destination,
                            'cause': cause, 'step': self.step})

    def candidates(self, after_user):
        node = self.nodes[self.current]
        choices = []
        if self.returns and self.returns[-1]['global'] == self.current:
            for i, e in enumerate(node.get('global_node_setting', {}).get('go_back_conditions', [])):
                choices.append({'id': f'RETURN:{i}', 'destination': self.returns[-1]['return'],
                                'kind': 'return', 'condition': e['transition_condition']})
        for i, e in enumerate(node.get('edges', [])):
            choices.append({'id': f'EDGE:{i}', 'destination': e['destination_node_id'],
                            'kind': 'local', 'condition': e['transition_condition']})
        if after_user:
            for n in self.nodes.values():
                g = n.get('global_node_setting')
                if not g or n['id'] == self.current:
                    continue
                last = self.global_last.get(n['id'])
                if last is not None and self.step - last < g.get('cool_down', 3):
                    continue
                choices.append({'id': 'GLOBAL:' + n['id'], 'destination': n['id'], 'kind': 'global',
                                'condition': {'type': 'prompt', 'prompt': g['condition']},
                                'positive_examples': g.get('positive_finetune_examples', []),
                                'negative_examples': g.get('negative_finetune_examples', [])})
        return choices

    def route(self, after_user=False):
        node = self.nodes[self.current]
        if node.get('always_edge'):
            self.move(node['always_edge']['destination_node_id'], 'always')
            return True
        candidates = self.candidates(after_user)
        # Return conditions can override local exits on a global handler.
        # This is a declared approximation of Retell's undocumented tie rules.
        for item in candidates:
            if item['condition']['type'] == 'equation' and equation(item['condition'], self.variables):
                self.move(item['destination'], item['id'], returning=item['kind']=='return')
                return True
        prompts = [x for x in candidates if x['condition']['type']=='prompt']
        if prompts:
            payload = self.context({k:node[k] for k in ('id','name','instruction','finetune_transition_examples') if k in node})
            payload.update(candidates=prompts,
                           rule='Pick the best satisfied prompt condition. A satisfied return condition has priority over local exits. Otherwise pick STAY. Do not choose an edge just because it exists.')
            schema = object_schema({'choice': {'type': 'string', 'enum': ['STAY'] + [x['id'] for x in prompts]}})
            choice = self.model('route', 'select_route', payload, schema)['choice']
            if choice != 'STAY':
                item = next(x for x in prompts if x['id'] == choice)
                self.move(item['destination'], choice, global_entry=item['kind']=='global',
                          returning=item['kind']=='return')
                return True
        if node.get('else_edge'):
            self.move(node['else_edge']['destination_node_id'], 'else')
            return True
        self.events.append({'event': 'stay', 'node': self.current})
        return False

    def speak(self, node):
        instruction = node.get('instruction', {})
        if instruction.get('type') == 'static_text' and not self.entry_spoken:
            text = render(instruction.get('text', ''), self.variables)
        else:
            payload = self.context({k:node[k] for k in ('id','name','instruction','finetune_conversation_examples') if k in node}, full_history=True)
            payload['rule'] = 'Write only the next caller-facing reply for this node. Do not select a route. Use NO_RESPONSE_NEEDED if the agent must stay silent.'
            if instruction.get('type')=='static_text':
                payload['rule']+=' The static sentence was already spoken on entry. Continue dynamically from the caller response; do not automatically repeat that sentence.'
            text = self.model('reply', 'generate_reply', payload,
                              object_schema({'text': {'type': 'string'}}))['text']
        if text.strip() and text.strip() != 'NO_RESPONSE_NEEDED':
            self.history.append({'role': 'agent', 'content': text})
            self.events.append({'event': 'speech', 'node': self.current, 'text': text})
        else:
            self.events.append({'event': 'silent', 'node': self.current})
        self.entry_spoken = True

    def pump(self, suppress_initial_speech=False):
        for _ in range(self.max_auto_steps):
            node = self.nodes[self.current]
            kind = node['type']
            if kind == 'end':
                self.ended = True
                self.events.append({'event': 'end', 'node': self.current})
                return
            if kind == 'conversation':
                if suppress_initial_speech:
                    return
                self.speak(node)
                if node.get('skip_response_edge'):
                    self.move(node['skip_response_edge']['destination_node_id'], 'skip_response')
                    continue
                return
            if self.current in self.fixtures:
                output=self.fixtures[self.current].get('output',{})
                if kind=='extract_dynamic_variables':
                    from .common import validate
                    validate(output,fields_schema(node.get('variables',[])))
                    values={k:text_value(v) for k,v in output.items()}
                else:
                    values=mapped_values(output,node.get('response_variables',{}))
                self.variables.update(values)
                self.events.append({'event':'mock','node':self.current,'type':kind,'variables':values})
            elif kind == 'code':
                if node.get('speak_during_execution'):
                    self.speak(node)
                output = run_code(node.get('code', ''), self.variables, self.now_ms)
                values = mapped_values(output, node.get('response_variables', {}))
                self.variables.update(values)
                self.events.append({'event': 'code', 'node': self.current, 'output': output, 'variables': values})
            elif kind == 'extract_dynamic_variables':
                fields = node.get('variables', [])
                output = self.model('extract', 'extract_variables',
                                    {**self.context({'id': node['id']}, full_history=True), 'fields': fields,
                                     'rule': 'Extract only from the transcript so far. Follow each field description. Do not infer a future caller answer.'}, fields_schema(fields))
                values = {k:text_value(v) for k,v in output.items()}
                self.variables.update(values)
                self.events.append({'event': 'extract', 'node': self.current, 'variables': values})
            elif kind == 'branch':
                pass
            else:
                raise TestError(f'Unsupported node type: {kind}')
            if not self.route(after_user=False):
                raise TestError(f'Non-conversation node has no matching exit: {self.current}')
        raise TestError('Automatic step limit reached. No extra model calls were made.')

    def start(self):
        if self.current is not None:
            raise TestError('Session has already started.')
        self.move(self.flow['start_node_id'], 'start')
        if self.flow.get('start_speaker') == 'user' and self.nodes[self.current]['type']=='conversation':
            return
        self.pump(suppress_initial_speech=self.flow.get('start_speaker')=='user')

    def user_turn(self, text):
        if self.ended:
            raise TestError('Call has ended.')
        if not isinstance(text, str) or not text.strip():
            raise TestError('A text turn must contain words. Silence needs a voice test.')
        self.history.append({'role': 'user', 'content': text})
        self.route(after_user=True)
        self.pump()

    def finish(self, reason='user_hangup'):
        self.ended = True
        fields = self.agent.get('post_call_analysis_data', [])
        if fields and self.analysis is None:
            self.analysis = self.model('analysis', 'post_call_analysis', {
                'transcript': self.history, 'fields': fields,
                'end_reason': reason,
                'rule': 'Analyze this finished transcript. Use the original field descriptions and choices. Return every defined field. No flow variables or expected labels are supplied.'}, fields_schema(fields))
        elif self.analysis is None:
            self.analysis = {}
        return self.analysis

    def run_review(self):
        cited_event_limit=len(self.events)
        self.review = self.model('review', 'review_flow_run', {
            'flow': self.flow, 'transcript': self.history, 'events': self.events,
            'post_call_fields': self.analysis,
            'post_call_field_definitions': self.agent.get('post_call_analysis_data',[]),
            'rule': 'Check spoken lines, route conditions, question limits and field descriptions. Quote supporting event indices. Flag uncertainty. A valid edge alone does not prove compliance.'},
            object_schema({'passed': {'type': 'boolean'}, 'findings': {
                'type': 'array', 'items': object_schema({'event_index': {'type':'integer'},
                    'issue': {'type':'string'}, 'evidence': {'type':'string'}})}}))
        for finding in self.review['findings']:
            if not 0<=finding['event_index']<cited_event_limit:
                raise TestError('Review cited an event outside this run.')
        if self.review['passed'] and self.review['findings']:
            raise TestError('Review cannot pass while it lists failures.')
        return self.review

    def report(self):
        return {'source_hash': digest(self.bundle), 'models': self.models,
                'flow_version': self.flow.get('version'), 'fixed_time_ms': self.now_ms,
                'current_node': self.current, 'ended': self.ended,
                'transcript': self.history, 'events': self.events,
                'flow_variables': self.variables, 'post_call_fields': self.analysis,
                'review': self.review, 'model_audit': self.provider.audit,
                'limits': ['Local approximation; not Retell runtime', 'No voice or speech timing test',
                           'Global return ties and cooldown counting are approximations',
                           'Selected test models override source model settings; source settings remain in bundle']}
