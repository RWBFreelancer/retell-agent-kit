# Local tester changes

## 0.1.0 kit edition — 2026-10-26

Added the shared local flow runner with OpenRouter and ChatGPT file methods.
Adapted imports to client slugs and the kit's selected accounts. No client IDs,
data, results, account values, or keys are included. Data stays outside Git.
Added stored-model verification to all three Retell sandbox entry points.
No existing tool was removed. Removal candidates require separate approval.

Validation: 61 new offline checks and 13 existing offline checks pass.
The final review fixed caller-data approval for all inputs, single-prompt
fallback selection, and protection of existing call datasets. A second review
found no remaining issue in these fixes. No paid platform tests ran in this kit.
Raw flow JSON and dashboard exports can be tested before any Retell import.
