"""Shared data checks and private local storage."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]


class TestError(RuntimeError):
    """A test cannot continue with the supplied settings or response."""


class Pending(TestError):
    def __init__(self, path):
        self.path = Path(path)
        super().__init__(f'Model response needed: {self.path}')


@contextmanager
def file_lock(path):
    """Nonblocking OS lock. The OS releases it if the process exits."""
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    handle=path.open('a+b')
    locked=False
    try:
        if handle.seek(0,2)==0:
            handle.write(b'0');handle.flush()
        handle.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            locked=True
        except OSError:
            raise TestError('This session is busy in another process. Wait for it to finish.') from None
        yield
    finally:
        if locked:
            if os.name=='nt':
                import msvcrt
                handle.seek(0);msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_UN)
        handle.close()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def forbidden_model(name):
    name=name.lower()
    leaf=name.split('/')[-1]
    return 'astra' in name or (leaf.startswith('gpt-4.1') and not leaf.startswith('gpt-4.1-mini'))


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save(path, value):
    """Atomic JSON save. The caller decides whether data needs a private path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.localtest-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write('\n')
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def private_path(path):
    """Real transcripts and generated caller fields must stay outside this repo."""
    path = Path(path).resolve()
    if path == ROOT or ROOT in path.parents:
        raise TestError('Use a folder outside this repository for caller data.')
    for parent in [path,*path.parents]:
        if (parent/'.git').exists():
            raise TestError('Keep caller data outside every Git repository.')
    return path


def report_path(path):
    path=Path(path).resolve()
    if path==ROOT or ROOT in path.parents:
        raise TestError('Save client reports outside the shared kit, in client results or a private folder.')
    return path


def default_home():
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'RetellLocalTester'


def validate(value, schema, path='$'):
    """Validate the JSON Schema subset used by our structured requests."""
    import math
    kind = schema.get('type')
    if isinstance(kind, list):
        for option in kind:
            try:
                validate(value, {**schema, 'type': option}, path)
                return
            except TestError:
                pass
        raise TestError(f'{path}: incorrect value type.')
    good = {
        'object': lambda v: isinstance(v, dict),
        'array': lambda v: isinstance(v, list),
        'string': lambda v: isinstance(v, str),
        'boolean': lambda v: isinstance(v, bool),
        'number': lambda v: type(v) in (int, float) and math.isfinite(v),
        'integer': lambda v: type(v) is int,
        'null': lambda v: v is None,
    }
    if kind and (kind not in good or not good[kind](value)):
        raise TestError(f'{path}: expected {kind}.')
    if 'enum' in schema and value not in schema['enum']:
        raise TestError(f'{path}: value is outside the allowed choices.')
    if isinstance(value, dict):
        props = schema.get('properties', {})
        if any(k not in value for k in schema.get('required', [])):
            raise TestError(f'{path}: required field missing.')
        if schema.get('additionalProperties') is False and any(k not in props for k in value):
            raise TestError(f'{path}: extra field is not allowed.')
        for k, v in value.items():
            if k in props:
                validate(v, props[k], f'{path}.{k}')
    if isinstance(value, list):
        for i, v in enumerate(value):
            validate(v, schema.get('items', {}), f'{path}[{i}]')


def object_schema(properties):
    return {'type': 'object', 'properties': properties,
            'required': list(properties), 'additionalProperties': False}


def fields_schema(fields):
    props = {}
    for f in fields:
        kind = {'enum': 'string', 'selector': 'string', 'text': 'string'}.get(f['type'], f['type'])
        if kind not in ('string', 'boolean', 'number', 'integer'):
            raise TestError(f"Unsupported field type: {f['type']}")
        item = {'type': kind, 'description': f.get('description', '')}
        if f.get('choices'):
            item['enum'] = f['choices']
        props[f['name']] = item
    return object_schema(props)
