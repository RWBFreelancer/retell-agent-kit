"""One sandbox model guard for flow and single-prompt drivers. No network."""
import copy
import json
from pathlib import Path
from retellkit import RetellError

CONFIG=Path(__file__).resolve().parents[1]/'sandbox'/'config.json'

def test_models():
    try:values=json.loads(CONFIG.read_text(encoding='utf-8'))['test_models']
    except (OSError,ValueError,KeyError):values=['gpt-4.1-mini']
    active=tuple(x for x in values if isinstance(x,str) and x!='gpt-4.1-nano')
    if not active:raise RetellError('No active sandbox model is configured.')
    return active

TEST_MODELS=test_models()
DEFAULT_TEST_MODEL=TEST_MODELS[0]

def allowed(model):
    if model not in TEST_MODELS:
        raise RetellError('Sandbox model is not approved in sandbox/config.json: '+model)

def locations(obj):
    yield obj
    for node in obj.get('nodes',[]):yield node
    for component in obj.get('components',[]):
        if isinstance(component,dict):yield from locations(component)

def force_flow(obj,model=DEFAULT_TEST_MODEL):
    allowed(model);flow=copy.deepcopy(obj);count=0
    for index,location in enumerate(locations(flow)):
        if index and not location.get('model_choice') and not location.get('model_config'):continue
        cfg=location.get('model_config') or {}
        if not isinstance(cfg,dict):raise RetellError('Invalid model_config.')
        location['model_config']=cfg
        if cfg.get('type','cascading')!='cascading':raise RetellError('Text sandbox requires cascading model settings.')
        cfg['type']='cascading';cfg['primary']=dict(cfg.get('primary') or {});cfg['primary'].update(model=model,tier='standard');count+=1
        if isinstance(cfg.get('backup'),dict):cfg['backup'].update(model=model,tier='standard');count+=1
        for fallback in cfg.get('fallbacks') or []:
            if not isinstance(fallback,dict):raise RetellError('Unsupported fallback model shape.')
            fallback.update(model=model,tier='standard');count+=1
        mc=location.get('model_choice') or {}
        if not isinstance(mc,dict):raise RetellError('Invalid model_choice.')
        location['model_choice']=mc
        mc.update(type='cascading',model=model,high_priority=False,ultrafast=False);count+=1
    verify_flow(flow,model)
    return flow,count

def verify_flow(obj,model):
    allowed(model);seen=[]
    for location in locations(obj):
        mc=location.get('model_choice')
        if isinstance(mc,dict) and mc.get('model') is not None:seen.append(mc['model'])
        cfg=location.get('model_config')
        if isinstance(cfg,dict):
            if cfg.get('type','cascading')!='cascading':raise RetellError('Stored sandbox changed engine type.')
            for key in ('primary','backup'):
                if isinstance(cfg.get(key),dict):seen.append(cfg[key].get('model'))
            for fallback in cfg.get('fallbacks') or []:
                if not isinstance(fallback,dict):raise RetellError('Unsupported fallback model shape.')
                seen.append(fallback.get('model'))
    root=((obj.get('model_config') or {}).get('primary') or {}) if isinstance(obj.get('model_config'),dict) else (obj.get('model_choice') or {})
    if root.get('model')!=model or not seen or any(v!=model for v in seen):
        raise RetellError('Stored sandbox model differs from the selected test model. No chat started.')

def force_llm(obj,model=DEFAULT_TEST_MODEL):
    allowed(model);obj=copy.deepcopy(obj)
    cfg=obj.get('model_config') or {}
    if not isinstance(cfg,dict):raise RetellError('Invalid model_config.')
    obj['model_config']=cfg
    if cfg.get('type','cascading')!='cascading':raise RetellError('Text sandbox requires cascading settings.')
    cfg['type']='cascading';cfg['primary']=dict(cfg.get('primary') or {});cfg['primary'].update(model=model,tier='standard')
    if isinstance(cfg.get('backup'),dict):cfg['backup'].update(model=model,tier='standard')
    for fallback in cfg.get('fallbacks') or []:
        if not isinstance(fallback,dict):raise RetellError('Unsupported fallback model shape.')
        fallback.update(model=model,tier='standard')
    obj.update(model=model,model_high_priority=False)
    for state in obj.get('states',[]):
        if 'model' in state:state['model']=model
        if state.get('model_config'):
            state['model_config'].setdefault('primary',{}).update(model=model,tier='standard')
            if isinstance(state['model_config'].get('backup'),dict):state['model_config']['backup'].update(model=model,tier='standard')
            for fallback in state['model_config'].get('fallbacks') or []:
                if not isinstance(fallback,dict):raise RetellError('Unsupported fallback model shape.')
                fallback.update(model=model,tier='standard')
    verify_llm(obj,model)
    return obj

def verify_llm(obj,model):
    allowed(model);seen=[((obj.get('model_config') or {}).get('primary') or {}).get('model')] if isinstance(obj.get('model_config'),dict) else [obj.get('model')]
    if obj.get('model') is not None:seen.append(obj['model'])
    backup=(obj.get('model_config') or {}).get('backup')
    if isinstance(backup,dict):seen.append(backup.get('model'))
    configs=[obj.get('model_config') or {}]
    for state in obj.get('states',[]):
        if state.get('model') is not None:seen.append(state['model'])
        if state.get('model_config'):
            configs.append(state['model_config'])
            seen.append(state['model_config'].get('primary',{}).get('model'))
            if isinstance(state['model_config'].get('backup'),dict):seen.append(state['model_config']['backup'].get('model'))
    for cfg in configs:
        if cfg.get('type','cascading')!='cascading':raise RetellError('Stored sandbox changed engine type.')
        for fallback in cfg.get('fallbacks') or []:
            if not isinstance(fallback,dict):raise RetellError('Unsupported fallback model shape.')
            seen.append(fallback.get('model'))
    if any(x!=model for x in seen):raise RetellError('Stored LLM sandbox differs from the selected model. No chat started.')
