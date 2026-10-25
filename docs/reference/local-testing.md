# Local flow testing

Run `python tools/localtest.py` for setup. The tool asks for a client, an agent,
a version, a test method, and the models. It does not write to Retell or n8n.

## Account and agent selection

Use the kit's normal `KEY__ACCOUNT` keys and client `.env.local` selectors.
`RETELL_ACCOUNT` selects the read-only import account. `OPENROUTER_ACCOUNT`
selects the billed model account. A stored session refuses a changed OpenRouter
account. A plain key still works when no named account is selected.
An agent slug is resolved from that client's `AGENT.md`. No client registry or
production ID is built into this tool.

Put `--client` before the command:

Run from the kit folder with `RETELL_CLIENTS_DIR` set to the clients repository.
Or run from a client folder with the full path to the kit's `tools/localtest.py`.

```powershell
python tools/localtest.py --client <client> import --agent <agent-slug> --version <version> --out <private-folder>/bundle.json
python tools/localtest.py --client <client> models --filter gpt-6
```

Use an explicit `agent_...` ID when no client folder is needed. It is read from
the command, never stored in a shared kit file.

## Two methods

- OpenRouter sends model requests through its public API. Select the exact
  catalog IDs for reply, route, extract, analysis, and review. A cost limit is
  required. The default is $0.25 per session. Responses and usage are saved.
- The ChatGPT bridge saves each request as a file. This chat or a selected
  account agent answers it, then resumes the runner. It does not read login
  tokens or call a private subscription endpoint. A name in a file does not
  select a real account model. Use the actual account model tools.

Reply writes agent messages. Route selects a prompt edge. Extract fills in-call
variables. Analysis fills post-call fields. Review checks the generated run.
The selected test models override source models only in local memory.

`start --bundle` accepts an imported bundle, a raw flow JSON file, or a dashboard
export with `conversationFlow`. A raw flow needs no Retell import or API call.
Post-call fields need analysis definitions in the bundle or dashboard export.
No definitions means no post-call field test.

```powershell
python tools/localtest.py start --bundle <private-folder>/bundle.json --session <private-folder>/run --provider chatgpt --reply-model gpt-6-sol --review
python tools/localtest.py say --session <private-folder>/run --text "A synthetic caller message"
python tools/localtest.py end --session <private-folder>/run
```

The ChatGPT responder follows `local_tester/CHATGPT_RUNNER.md`. Each response
must match the request ID, content hash, selected model, and output schema.
Schema means the required fields and value types. Account-selection metadata
is stronger model evidence than the response author's model-name claim.

OpenRouter supports the same commands with `--provider openrouter` and exact
catalog model IDs. Use `--route-model`, `--extract-model`, `--analysis-model`,
and `--review-model` for different task models. It refuses unknown model IDs
and unexpected returned models. Reservations and saved replies survive resume.
Session and cost locks prevent concurrent runs from sharing an unused budget.
An uncertain billed request is not sent again automatically.

## Data and recorded calls

Private data defaults to `RetellLocalTester` in the local app data folder.
No caller data may be stored inside a Git repository or inside this kit.
Recorded-call reports with IDs belong in the client's results folder or a
private folder outside the shared kit. No client evidence is installed here.

```powershell
python tools/localtest.py --client <client> fetch-calls --agent <agent-slug> --limit 50 --out <private-folder>/calls
python tools/localtest.py check --dataset <private-folder>/calls --out <client-results>/structure.json
python tools/localtest.py check --dataset <private-folder>/calls --limit 5 --routes --provider chatgpt --reply-model gpt-6-sol --session <private-folder>/check --out <client-results>/routes.json
```

`--extracts` and `--analysis` add field comparisons. Each call uses its exact
source version and schema. Model inputs contain past transcript and tool state,
never future answers or expected labels. Reports count skipped checks separately.

Sending recorded caller text to OpenRouter needs specific approval for the data,
destination, selected models, and cost. The command requires
`--allow-caller-data-to-openrouter`. Use `--input-class synthetic` only for
wholly synthetic messages. Never use it to bypass a blocked caller-data action.
The approval guard covers source text, variables, fixtures, and later messages.
The saved session keeps this choice for resume and `say`. The setup wizard
accepts synthetic data only. Use `start` for approved caller-data tests.
Each `fetch-calls` run needs a new folder. Existing datasets are not overwritten.

## Supported execution

The first version supports rigid conversation flows: one active step at a time.
It supports conversation, code, branch, extract, and end nodes. Other actions
need explicit local fixture results. A fixture is a saved result, not an HTTP
request. Code runs under Node.js 26+ permissions without network or file writes.
Python 3.10+ is required. No additional Python packages are needed.

Static text is fixed on entry. Later replies in the same step use the model.
Flex mode, components, memory skipping, and async nodes stop with a clear limit.
Single-prompt agents still use the existing single-prompt build and test tools.
The new local flow runner does not pretend to support single-prompt agents.

Global returns and cooldown counts are approximations. Voice-interruption
returns are skipped. Audio, interruption timing, silence, and Retell latency
still need representative platform tests.

Keep three results separate: structure, agreement with history, and compliance
with source rules. A historical call can violate an instruction. A local match
can repeat that violation. AI review can also produce a false finding.

## Sandbox model guard

`kit/testmodels.py` is shared by the legacy flow and single-prompt sandboxes.
It forces current and legacy model fields, node overrides, and backups on a
copy. It reads the stored engine back before creating the chat agent. A mismatch
stops and cleans up the temporary engine. No chat inference starts on a mismatch.
The retired `gpt-4.1-nano` entry is blocked. Its old config entry is retained as
history. A configured model is not cost approval; use the client's cost gate.

References: [Retell model config](https://docs.retellai.com/api-references/get-conversation-flow),
[single-prompt model config](https://docs.retellai.com/api-references/create-retell-llm),
[OpenRouter structured output](https://openrouter.ai/docs/guides/features/structured-outputs).
