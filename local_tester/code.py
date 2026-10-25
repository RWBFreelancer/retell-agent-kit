"""Run synchronous pure JavaScript with Node 26 network and file permissions."""
import json
import os
from pathlib import Path
import shutil
import subprocess

from .common import TestError


def run_code(code, variables, now_ms, metadata=None):
    node = shutil.which('node')
    if not node:
        raise TestError('Node.js 26 or later is needed for local code nodes.')
    version = subprocess.run([node, '--version'], capture_output=True, text=True, timeout=5,
                             env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','PATH','SYSTEMDRIVE','TEMP','TMP')})
    if version.returncode or int(version.stdout.strip().lstrip('v').split('.')[0]) < 26:
        raise TestError('Node.js 26 or later is required to block code-node network access.')
    worker = Path(__file__).with_name('code_worker.cjs').resolve()
    clean_env = {k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','PATH','SYSTEMDRIVE','TEMP','TMP')}
    try:
        result = subprocess.run([node, '--permission', '--allow-fs-read=' + str(worker),
                                 '--max-old-space-size=64', str(worker)],
                                input=json.dumps({'code': code, 'dv': variables,
                                                  'now': now_ms, 'metadata': metadata or {}}),
                                capture_output=True, text=True, timeout=4, env=clean_env)
        data = json.loads(result.stdout)
    except (ValueError, subprocess.TimeoutExpired):
        raise TestError('Code node failed or exceeded the local time limit.') from None
    if result.returncode or 'error' in data:
        raise TestError(data.get('error', 'Code node failed.'))
    return data['output']
