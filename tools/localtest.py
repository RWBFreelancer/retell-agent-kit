#!/usr/bin/env python3
"""Local Retell flow tester. Run with --help, or without arguments for setup.

Two model methods: OpenRouter API and a file bridge answered in this chat.
Imports and recorded-call fetches are read-only. No Retell sandbox, publish,
webhook, n8n, phone call, SMS, email, or live tool action is available.
Caller data and model request/response files must stay outside this repository.
Python 3.10+; Node.js 26+ is required for pure code-node execution.
"""
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from local_tester.cli import entrypoint

if __name__=='__main__':
    raise SystemExit(entrypoint())
