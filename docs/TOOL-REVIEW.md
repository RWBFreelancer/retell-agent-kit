# Tool review and proposed cleanup

Status: saved for reference. No removal is approved. No tools were removed.

User decision, 2026-10-26: keep n8n, Make, and Modal integration support.
Keep MCP support. Keep tools that create diagrams.
The user needs these functions for future agents.
The groups below are earlier review proposals. They are not a removal plan.
Any later removal or consolidation needs a separate approval.
The user asked to run both repositories' sync.bat files after saving this list.

## Keep for the core agent work

| Item | What it does |
|---|---|
| `kit/retellkit.py` | Retell API reads and guarded draft operations; resolves clients and agents |
| `kit/accounts.py`, `tools/accounts.py`, `tools/envcheck.py` | Select the right account and check key presence without printing values |
| `kit/promptlint.py`, `kit/sp.py` | Build, lint, pull, test, and edit single-prompt agents |
| `kit/flowkit.py` | Load, lint, pull, test, and edit conversation flows |
| `tools/agentcreate.py`, `tools/agentpull.py`, `kit/agentkit.py` | Create agents, snapshot settings, and read agent and call state |
| `tools/flowpull.py`, `flowshow.py`, `flowdiff.py` | Read exact versions, whole nodes and edges, and changes |
| `tools/flowlint.py`, `flowaudit.py` | Check flow structure and grade the agent standard |
| `tools/flowapply.py`, `_combo.py` | Apply reversible edits; compose local changes before a draft write |
| `tools/agenttiming.py`, `agentsilence.py` | Make guarded changes to turn-taking and silence settings |
| `tools/callreview.py`, `askcheck.py` | Read recorded behavior and check required questions |
| `tools/localtest.py`, `local_tester/` | Run local flow logic with OpenRouter or the ChatGPT file bridge |
| `kit/testmodels.py` | Force and verify the selected sandbox model in all model fields |
| `tools/tracerun.py`, `retell_chat.py`, `sandbox/run.py` | Run approved representative Retell checks and show route evidence |
| `tools/simtest.py` | Run Retell's own simulations after a separate cost approval |
| `tools/deliverycheck.py`, `kit/publishkit.py` | Preserve release and delivery guards; neither is removed by this update |
| Build, audit, test, edit, setup and safety skills | Keep the build order, approval gates, reversals, and evidence rules |
| Tests, fixtures, standards and agent templates | Define expected behavior and keep the kit checkable |

The file names in grouped rows are separate entry points. They are not treated
as duplicates merely because they use a shared API client.
The `.agents` and `.claude` skill copies serve different assistant hosts.
Keep both while both hosts are supported.

## A. External-service tools — proposed removal from an agent-only kit

| Item | What it does | Effect if removed |
|---|---|---|
| `kit/n8nkit.py` | Read, compare, lint, and edit n8n workflows and executions | Removes n8n management from this kit |
| `kit/makekit.py` | Read and edit Make scenarios; inspect logs and webhooks | Removes Make management |
| `kit/modalkit.py` | Inspect and deploy Modal apps using the selected account | Removes Modal app management |
| `kit/integrationkit.py` | Shared file, account, snapshot and push guards for service tools | Remove only with its dependent service tools |
| `tools/webhookreplay.py` | Send a recorded call again to a downstream webhook | Removes real downstream replay actions; local mock tests remain |
| `tools/examples/n8n_apply_example.py` | Template for a one-off n8n code-node edit | Removes the n8n edit example |
| `templates/integrations/modal/retell_app.py` | Example hosted Retell webhook receiver | Removes the Modal webhook starter |
| `integration-setup` skill in both hosts | Set up a downstream receiver and connect agent delivery | Removes service setup procedures |
| `check-integration` skill in both hosts | Inspect downstream workflows and delivery evidence | Removes service inspection procedures |
| `edit-integration` skill in both hosts | Safely change downstream code and payloads | Removes service edit procedures |
| `docs/reference/integrations.md` | Select and configure downstream platforms | Remove with the external-service package |
| `docs/reference/n8n-production-checklist.md` | Review an n8n workflow before use | Remove with n8n tooling |

If group A is approved, update the route guides, skills, examples, account-key
examples and tests together. Do not delete a shared module while a retained tool
still imports it. Agent webhook settings and delivery checks can remain without
the tools that manage external platforms.

## B. Optional utilities — separate approval

| Item | What it does | Recommendation |
|---|---|---|
| `tools/mcpgen.py` and `mcp/` | Generate account-specific assistant connector settings and describe supported connectors | Optional; keep if MCP access is used |
| `backup` skill in both hosts | Call a backup script in the separate clients repo | Optional; not needed to build or test an agent |
| `tools/flowdiagram.py` | Draw a PDF flow diagram | Optional; useful for visual audits |

Removing the PDF tool also permits removing its PDF-only dependency from
`requirements.txt`. Do not remove shared requirements without checking imports.

## C. Overlap that needs consolidation, not blind deletion

| Items | Why they overlap | Safe next action after approval |
|---|---|---|
| `kit/flowkit.py chat` and `tools/retell_chat.py` | Both create flow chat sandboxes | Consolidate their sandbox driver before removing an entry point |
| `sandbox/run.py` and `tools/tracerun.py` | The first is a cost-gated wrapper around the second | Keep one documented command and preserve the cost gate |

Both flow drivers now share the same model guard. Single-prompt support and
existing imports must survive any later consolidation.

## Protected existing work

The kit had an existing `sync.bat` change and an existing untracked `.agents/`
folder. This update does not alter `sync.bat`. It changes only the named skill
files needed to expose local testing. No commit, push, publish, or live edit ran.
