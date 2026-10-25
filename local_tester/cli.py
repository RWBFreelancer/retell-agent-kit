"""CLI for a local chatbot, recorded-call checks, and both model transports."""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
import time

from .common import Pending, TestError, default_home, digest, file_lock, forbidden_model, load, private_path, report_path, save
from .engine import FlowEngine, ROLES, validate_flow
from .providers import FileProvider, OpenRouterProvider, catalog, model_record, submit
from .replay import check_call
from .source import fetch_calls, import_agent, load_bundle, settings_env


def check_data_approval(config):
    if (config['provider']=='openrouter' and config.get('input_class','caller')!='synthetic'
            and not config.get('allow_caller_data_to_openrouter')):
        raise TestError('Caller data needs --allow-caller-data-to-openrouter. Review all inputs first.')


def add_models(parser):
    parser.add_argument('--provider',choices=('chatgpt','openrouter'),default='chatgpt')
    for role in ROLES:
        parser.add_argument('--'+role+'-model')
    parser.add_argument('--budget-usd',type=float,default=0.25)
    parser.add_argument('--max-output-tokens',type=int,default=2048)


def selections(args):
    fallback=args.reply_model or ('gpt-6-sol' if args.provider=='chatgpt' else None)
    if not fallback:
        raise TestError('Select an OpenRouter reply model with --reply-model. Use the models command for exact IDs.')
    choices={r:getattr(args,r+'_model') or fallback for r in ROLES}
    if any(forbidden_model(v) for v in choices.values()):
        raise TestError('Astra and gpt-4.1 are excluded from local tests.')
    return choices


def provider_for(config, folder):
    check_data_approval(config)
    if config['provider']=='chatgpt':
        return FileProvider(folder/'bridge')
    env=settings_env(config.get('client'))
    selected=env.get('OPENROUTER_ACCOUNT') or '(plain key)'
    if config.get('openrouter_account') and config['openrouter_account']!=selected:
        raise TestError('OpenRouter account changed. Start a new session.')
    print('OpenRouter account:',selected)
    models=catalog(env.get('OPENROUTER_API_KEY'))
    for name in config['models'].values():
        model_record(name,models)
    return OpenRouterProvider(env.get('OPENROUTER_API_KEY'),models,
                              config['budget_usd'],config['max_output_tokens'],
                              folder/'usage.json',folder/'cache')


def make_config(args, kind):
    return {'kind':kind,'provider':args.provider,'models':selections(args),
            'budget_usd':args.budget_usd,'max_output_tokens':args.max_output_tokens,'client':args.client}


def new_job(folder, config):
    check_data_approval(config)
    folder=private_path(folder)
    if (folder/'job.json').exists():
        raise TestError('Session already exists. Resume it or choose another folder.')
    if config['provider']=='openrouter':
        env=settings_env(config.get('client'))
        config['openrouter_account']=env.get('OPENROUTER_ACCOUNT') or '(plain key)'
    config['job_hash']=digest(config)
    save(folder/'job.json',config)
    return folder


def print_preflight(config):
    print('Provider:',config['provider'])
    print('Test models:',json.dumps(config['models']))
    if config['provider']=='openrouter':
        print('Budget ceiling USD:',config['budget_usd'])
        print('Each request reserves a conservative input/output cost before sending.')
    else:
        print('No direct API charge. This chat or an account subagent must answer each request.')
    print('Retell tests: none. External tool actions: local fixtures only.')


def advance(folder):
    folder=private_path(folder)
    with file_lock(folder/'session.lock'):
        return _advance_unlocked(folder)


def update_input(folder, *, text=None, reason=None):
    folder=private_path(folder)
    with file_lock(folder/'session.lock'):
        if load(folder/'job.json')['kind']!='chat':
            raise TestError('Caller input needs a chat session.')
        if text is not None and not text.strip():
            raise TestError('A text turn must contain words. Silence needs a voice test.')
        report=_advance_unlocked(folder)
        if report is None:
            raise TestError('Answer the pending model request before adding caller input.')
        inputs=load(folder/'inputs.json')
        if inputs.get('finish') or report['ended']:
            raise TestError('This session has ended.')
        if text is not None:
            inputs['turns'].append(text)
        else:
            inputs.update(finish=True,reason=reason or 'user_hangup')
        save(folder/'inputs.json',inputs)
        return _advance_unlocked(folder)


def _advance_unlocked(folder):
    config=load(folder/'job.json')
    immutable={k:v for k,v in config.items() if k!='job_hash'}
    if digest(immutable)!=config['job_hash']:
        raise TestError('Session settings changed. Create a new session.')
    provider=provider_for(config,folder)
    try:
        if config['kind']=='check':
            dataset=Path(config['dataset'])
            reports=[]
            if 'entries' not in config:
                raise TestError('Session has no saved call selection. Create a new session.')
            for entry in config['entries']:
                bundle=load(dataset/f"bundle-v{entry['version']}.json")
                if digest(bundle)!=config['bundle_hashes'][str(entry['version'])]:
                    raise TestError('Dataset source bundle changed.')
                call=load(dataset/entry['file'])
                if digest(call)!=config['call_hashes'][entry['file']]:
                    raise TestError('Dataset call changed.')
                reports.append(check_call(bundle,call,provider,config['models'],
                    check_routes=config['routes'],check_extracts=config['extracts'],check_analysis=config['analysis']))
            report=summarize(reports)
            report['model_audit']=provider.audit
            report['models']=config['models']
            save(config['out'],report)
            (folder/'pending.json').unlink(missing_ok=True)
            print(json.dumps({'calls':len(reports),'counts':report['counts'],'report':config['out']}))
            return report
        bundle=load_bundle(config['bundle'])
        if digest(bundle)!=config['bundle_hash']:
            raise TestError('Source bundle changed. Create a new session.')
        inputs=load(folder/'inputs.json')
        engine=FlowEngine(bundle,provider,config['models'],now_ms=config['now_ms'],
                          initial_variables=config['initial_variables'],fixtures=config['fixtures'])
        engine.start()
        for index,turn in enumerate(inputs['turns']):
            if engine.ended:
                raise TestError(f'Call ended before scripted turn {index+1}. Review the route difference.')
            engine.user_turn(turn)
        if engine.ended or inputs.get('finish'):
            engine.finish(inputs.get('reason','user_hangup'))
            if config['review']:
                engine.run_review()
        report=engine.report()
        save(folder/'report.json',report)
        (folder/'pending.json').unlink(missing_ok=True)
        print(json.dumps({'ended':engine.ended,'current_node':engine.current,
                          'turns':len(inputs['turns']),'report':str(folder/'report.json')}))
        if engine.history and engine.history[-1]['role']=='agent':
            print('Agent:',engine.history[-1]['content'])
        if engine.analysis is not None:
            print('Post-call fields:',json.dumps(engine.analysis,ensure_ascii=False))
        return report
    except Pending as pending:
        save(folder/'pending.json',{'request':str(pending.path)})
        print('WAITING_FOR_CHATGPT',pending.path)
        return None


def summarize(reports):
    counts={}
    skips=collections.Counter()
    for report in reports:
        for kind,value in report['counts'].items():
            group=counts.setdefault(kind,{'checked':0,'matched':0})
            for key in group:
                group[key]+=value[key]
        skips.update(x['kind'] for x in report['skips'])
    return {'calls':len(reports),'counts':counts,'skipped_checks':dict(skips),'reports':reports,
            'warning':'Recorded state is supplied. This is not an end-to-end simulation or proof of correctness.'}


def wizard(client_name=None):
    print('Local agent tester. No Retell or n8n writes.')
    client_name=client_name or input('Client folder [blank for explicit agent ID]: ').strip() or None
    agent=input('Agent slug or explicit agent ID: ').strip()
    if not agent:raise TestError('Choose an agent.')
    version_text=input('Agent version [latest]: ').strip()
    home=default_home()
    run=home/('session-'+time.strftime('%Y%m%d-%H%M%S'))
    bundle=import_agent(agent,int(version_text) if version_text else None,client_name=client_name)
    source=run.parent/(run.name+'-bundle.json')
    save(source,bundle)
    provider=input('Model method [chatgpt/openrouter; default chatgpt]: ').strip() or 'chatgpt'
    if provider not in ('chatgpt','openrouter'):
        raise TestError('Choose chatgpt or openrouter.')
    default='gpt-6-sol' if provider=='chatgpt' else ''
    if provider=='openrouter':
        print('Use exact OpenRouter IDs. Run: python tools/localtest.py models --filter openai')
    selected={}
    for role in ROLES:
        selected[role]=input(f'{role} model [{default}]: ').strip() or default
        if not selected[role]:
            raise TestError('Every role needs a model.')
    budget=float(input('Maximum API budget USD [0.25]: ').strip() or '0.25') if provider=='openrouter' else 0.25
    config={'kind':'chat','provider':provider,'models':selected,'client':client_name,'budget_usd':budget,
            'max_output_tokens':2048,'bundle':str(source.resolve()),'bundle_hash':digest(bundle),
            'now_ms':int(time.time()*1000),'initial_variables':{},'fixtures':{},'review':True,
            'input_class':'synthetic','allow_caller_data_to_openrouter':False}
    print('This setup accepts synthetic test data only. For caller data, use start with explicit approval.')
    validate_flow(bundle['flow'])
    print_preflight(config)
    folder=new_job(run,config)
    save(folder/'inputs.json',{'turns':[],'finish':False})
    print('Session:',folder)
    advance(folder)
    if provider=='openrouter':
        while True:
            view=load(folder/'report.json')
            if view['ended']:
                break
            text=input('You [/end to finish]: ')
            if text=='/end':
                update_input(folder,reason='user_hangup')
            else:
                update_input(folder,text=text)


def main(argv=None):
    p=argparse.ArgumentParser(description='Local voice-agent flow tests. No Retell or n8n writes.')
    p.add_argument('--client',help='Client folder. Required for agent slugs and scoped account keys.')
    sub=p.add_subparsers(dest='command')
    cmd=sub.add_parser('models');cmd.add_argument('--filter',default='')
    cmd=sub.add_parser('import');cmd.add_argument('--agent',required=True);cmd.add_argument('--version',type=int);cmd.add_argument('--out',required=True)
    cmd=sub.add_parser('fetch-calls');cmd.add_argument('--agent',required=True);cmd.add_argument('--limit',type=int,default=50);cmd.add_argument('--call-id',action='append');cmd.add_argument('--out',required=True)
    cmd=sub.add_parser('start');cmd.add_argument('--bundle',required=True);cmd.add_argument('--session',required=True);add_models(cmd)
    cmd.add_argument('--turns');cmd.add_argument('--finish',action='store_true');cmd.add_argument('--review',action='store_true');cmd.add_argument('--now-ms',type=int)
    cmd.add_argument('--variables');cmd.add_argument('--fixtures')
    cmd.add_argument('--input-class',choices=('caller','synthetic'),default='caller')
    cmd.add_argument('--allow-caller-data-to-openrouter',action='store_true')
    cmd=sub.add_parser('resume');cmd.add_argument('--session',required=True)
    cmd=sub.add_parser('say');cmd.add_argument('--session',required=True);cmd.add_argument('--text',required=True)
    cmd=sub.add_parser('end');cmd.add_argument('--session',required=True);cmd.add_argument('--reason',default='user_hangup')
    cmd=sub.add_parser('answer');cmd.add_argument('--request',required=True);cmd.add_argument('--response',required=True);cmd.add_argument('--model',required=True)
    cmd=sub.add_parser('check');cmd.add_argument('--dataset',required=True);cmd.add_argument('--out',required=True);cmd.add_argument('--limit',type=int,default=50)
    cmd.add_argument('--routes',action='store_true');cmd.add_argument('--extracts',action='store_true');cmd.add_argument('--analysis',action='store_true')
    cmd.add_argument('--session');add_models(cmd)
    cmd.add_argument('--allow-caller-data-to-openrouter',action='store_true')
    args=p.parse_args(argv)
    if args.command is None:
        wizard(args.client);return
    if args.command=='models':
        env=settings_env(args.client)
        for model in catalog(env.get('OPENROUTER_API_KEY')):
            if args.filter.lower() in model['id'].lower() and 'astra' not in model['id'].lower():
                print(json.dumps({k:model.get(k) for k in ('id','pricing','supported_parameters')}))
    elif args.command=='import':
        out=private_path(args.out);bundle=import_agent(args.agent,args.version,client_name=args.client);save(out,bundle)
        print(json.dumps({'version':bundle['flow']['version'],'nodes':len(bundle['flow']['nodes']),'saved':str(out)}))
    elif args.command=='fetch-calls':
        if args.limit<1:
            raise TestError('Call limit must be positive.')
        result=fetch_calls(args.agent,args.out,args.limit,args.call_id,client_name=args.client)
        print(json.dumps({'selected':result['selected'],'examined':result['examined'],'folder':str(private_path(args.out))}))
    elif args.command=='start':
        bundle_path=Path(args.bundle).resolve();bundle=load_bundle(bundle_path)
        config=make_config(args,'chat')
        config.update(input_class=args.input_class,allow_caller_data_to_openrouter=args.allow_caller_data_to_openrouter)
        check_data_approval(config)
        config.update(bundle=str(bundle_path),bundle_hash=digest(bundle),now_ms=args.now_ms or int(time.time()*1000),
                      initial_variables=load(args.variables) if args.variables else {},
                      fixtures=load(args.fixtures) if args.fixtures else {},review=args.review)
        validate_flow(bundle['flow'],config['fixtures'])
        turns=load(args.turns) if args.turns else []
        if not isinstance(turns,list) or any(not isinstance(v,str) for v in turns):
            raise TestError('Turn file must be a JSON array of caller messages.')
        print_preflight(config)
        folder=new_job(args.session,config)
        save(folder/'inputs.json',{'turns':turns,'finish':args.finish})
        advance(folder)
    elif args.command in ('resume','say','end'):
        folder=private_path(args.session)
        if args.command=='resume':
            advance(folder)
        elif args.command=='say':
            update_input(folder,text=args.text)
        else:
            update_input(folder,reason=args.reason)
    elif args.command=='answer':
        print('Saved response:',submit(private_path(args.request),load(args.response),args.model))
    elif args.command=='check':
        if args.limit<1:
            raise TestError('Call limit must be positive.')
        if args.provider=='openrouter' and (args.routes or args.extracts or args.analysis) and not args.allow_caller_data_to_openrouter:
            raise TestError('Recorded caller text needs --allow-caller-data-to-openrouter. Review the exact dataset first.')
        args.out=str(report_path(args.out))
        dataset=private_path(args.dataset)
        manifest=load(dataset/'manifest.json')
        entries=manifest['calls'][:args.limit]
        if not entries:
            raise TestError('Dataset has no calls.')
        if not (args.routes or args.extracts or args.analysis):
            reports=[check_call(load(dataset/f"bundle-v{entry['version']}.json"),load(dataset/entry['file'])) for entry in entries]
            report=summarize(reports);save(args.out,report)
            print(json.dumps({'calls':len(entries),'counts':report['counts'],'report':args.out}))
        else:
            if not args.session:
                raise TestError('Model checks need --session for cached requests and cost tracking.')
            config=make_config(args,'check')
            config['allow_caller_data_to_openrouter']=args.allow_caller_data_to_openrouter
            versions={str(x['version']) for x in entries}
            config.update(dataset=str(dataset),out=str(Path(args.out).resolve()),limit=args.limit,entries=entries,
                          routes=args.routes,extracts=args.extracts,analysis=args.analysis,
                          bundle_hashes={v:digest(load(dataset/f'bundle-v{v}.json')) for v in versions},
                          call_hashes={x['file']:digest(load(dataset/x['file'])) for x in entries})
            print_preflight(config)
            advance(new_job(args.session,config))


def entrypoint(argv=None):
    try:
        main(argv)
    except TestError as exc:
        print('STOP:',str(exc))
        return 2
    except (OSError, ValueError, KeyError) as exc:
        print('STOP: Local file or data error:',type(exc).__name__)
        return 2
    return 0
