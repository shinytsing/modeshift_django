---
name: qa-ai-case-execution
description: Execute structured AI-generated API and UI test cases in this repository, using pytest for API contracts and Midscene with Playwright for visual UI actions and assertions.
---

# AI case execution

Use this skill when a requirement, code change, or product document should become executable API/UI tests.

## Source of truth

- Read the change manifest under `qa/generated/changes/`.
- Read the generated case file under `qa/generated/cases/`.
- Treat code routes, visible UI elements, and the product document as separate inputs.
- Do not invent an endpoint, selector, response field, or product rule that is absent from those inputs.

## Required execution order

1. Validate the generated file before running anything.

   ```bash
   .venv311/bin/python qa/scripts/validate_generated_cases.py \
     qa/generated/cases/<case-file>.yaml
   ```

2. Run API cases through the existing pytest/requests boundary. Assert the exact method, path, status, JSON fields, and error path.
3. Run UI cases in a real browser. Use Playwright for login, data preparation, stable IDs, and deterministic assertions.
4. Use Midscene only for visual recognition, natural-language actions, and user-visible assertions. Keep the Midscene prompt derived from the YAML steps and assertions.
5. Preserve the Midscene HTML report and the API/UI Allure artifacts.
6. Report the actual command, exit code, case ID, observed result, and artifact path. Do not report a generated case as passed until its executor has returned success.

## Midscene boundary

Midscene requires `@midscene/web`, Playwright, a visual model, and these environment values:

```text
MIDSCENE_MODEL_API_KEY
MIDSCENE_MODEL_NAME
MIDSCENE_MODEL_BASE_URL
MIDSCENE_MODEL_FAMILY
```

Keep secrets in environment variables. Use an existing Playwright browser channel when the bundled Chromium is unavailable. Wait for the real page content and the primary action to be visible before the first AI assertion. A visible element alone does not prove that the page finished loading.

The repository Midscene runner is `qa/midscene/run_generated_case.mjs`. For a local run, prepare the disposable account and execute:

```bash
.venv311/bin/python manage.py shell -c \
  'from qa.midscene.setup_local_user import main; main()'
npm --prefix qa/midscene run typecheck
npm --prefix qa/midscene run smoke
```

The smoke command reads `qa/generated/cases/lunch-recommendation.yaml` by default. Set `AI_CASE_FILE` to run another generated case file. The CI workflow `.github/workflows/midscene-ai-ui.yml` uses the same runner after creating the local account.

Use one or two Midscene calls per UI case where possible. Keep login and fixed field operations deterministic in Playwright. Treat model timeouts, rate limits, and network failures as environment failures and report them separately from product failures.

## Verified example

`qa/generated/cases/lunch-recommendation.yaml` contains `LUNCH-API-001` and `LUNCH-UI-001`. The UI case was executed against the local lunch randomizer with login, five preference selections, recommendation launch, and result validation. A successful run returned `RC=0` and a non-empty food name.

## Completion rule

When the user asks to execute a generated case, continue until the case has either produced a successful execution artifact or a concrete, reproducible blocker. State what was executed and what remains unverified. Do not stop after writing YAML or describing a possible command.
