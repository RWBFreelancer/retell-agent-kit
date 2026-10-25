---
name: local-test
description: Test a conversation flow locally with OpenRouter or the current ChatGPT chat. No Retell sandbox or live tool action.
---

# Local flow tests

Use this before a large paid Retell test round. A local result is an approximation.
It does not prove voice, interruption, silence, or the hidden Retell route model.

1. Select the client and source agent version. Use `--client` for an agent slug.
2. Import read-only with `tools/localtest.py import` into a private data folder.
3. Select OpenRouter or the ChatGPT file bridge. Select each task's model.
4. Run the cost gate. OpenRouter costs money. ChatGPT uses account allowance.
5. Use a fixed call time. Run synthetic cases before recorded-call comparisons.
6. Keep caller data outside every Git repository. Save client summaries outside
   this shared kit. Never copy IDs, callers, or keys into committed kit files.
7. Review outputs. Keep fixed-route checks, historical model comparisons, and
   source-rule reviews separate. Retain skipped checks and mismatches.
8. Log counts and limits in the client's test log. Use a small Retell test for
   the platform behavior that the local runner cannot settle.

Guide: `docs/reference/local-testing.md`. Account driver: `local_tester/CHATGPT_RUNNER.md`.
No new client questions are needed for maintenance of the kit itself.
