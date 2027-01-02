# Job Search Studio architecture

Job Search Studio is a local app. The React UI talks to FastAPI. FastAPI fetches LinkedIn jobs, scores and tailors a one-page resume, and runs Apply in a visible Playwright browser.

```
  +------------------+         +---------------------------+
  | frontend         |  HTTP   | FastAPI  backend/main.py  |
  | App.jsx api.js   +-------->+                           |
  | styles.css       |         |  LinkedIn fetch           |
  +------------------+         |  linkedin_signed.py       |
                               |  linkedin_client.py       |
                               |                           |
                               |  Resume and tailoring     |
                               |  resume_docx.py tailor.py |
                               |  pdf_pages.py             |
                               |                           |
                               |  Apply engine             |
                               |  apply/engine.py          |
                               |    easy_apply.py          |
                               |    workday.py             |
                               |    answers.py             |
                               |         |                 |
                               |         v                 |
                               |  SQLite  db.py            |
                               |  AI adapter  ai/adapter.py|
                               +---------------------------+
```

## Backend modules

| Module | Role |
| --- | --- |
| `backend/main.py` | FastAPI routes for jobs, resume, tailor, settings, tracker, and Apply. Serves the built UI. |
| `backend/__main__.py` | Starts uvicorn on `127.0.0.1:8787` unless `HOST` / `PORT` are set. |
| `backend/db.py` | SQLite jobs table, apply event log, daily apply count. |
| `backend/paths.py` | Data, config, profile, and browser-profile paths. |
| `backend/settings_store.py` | Reads and writes `config.json` and `profile.json`. Default AI provider is paste. Default OpenAI model is `gpt-6-luna`. |
| `backend/linkedin_signed.py` | Persistent signed-in LinkedIn Chromium session used for search and Apply. |
| `backend/linkedin_client.py` | Guest job-description download, with the signed-in window as fallback. |
| `backend/scoring.py` | Resume-to-JD fit score and dealbreaker flags. |
| `backend/resume_docx.py` | Parse and edit the uploaded `.docx`. The uploaded file is the resume source of truth. |
| `backend/tailor.py` | Apply model slot edits and keep the resume to one page. |
| `backend/pdf_pages.py` | Convert `.docx` to PDF with Word or LibreOffice and count pages. Tests mock this conversion. |
| `backend/suggestions.py` | Resume suggestion helpers used by the review page. |
| `backend/ats_gaps.py` | JD keyword gaps versus the resume. |
| `backend/filenames.py` | Output names such as `{FirstName}_resume_{company}_{role}.docx`. |
| `backend/profile_contact.py` | Contact fields taken from the resume for Apply, without sample profile values. |
| `backend/mock_ats.py` | Local mock application pages used by tests. |
| `backend/ai/payload.py` | Prompt text, payload builders, and JSON extraction. |
| `backend/ai/adapter.py` | Provider switch: paste, mock, API keys, CLIs, and consumer web sessions. |
| `backend/apply/engine.py` | Apply session: open the posting, fill, verify, review, and submit only after approval. |
| `backend/apply/easy_apply.py` | Easy Apply URL check, profile field mapping, choice matching, and date parsing. |
| `backend/apply/workday.py` | Workday URL/page detection, widget read/fill, step title, errors, and Next. |
| `backend/apply/answers.py` | Saved screening answers in `data/apply_answers.json`. |

## AI layer

Providers in `backend/ai/adapter.py`:

- `paste` — copy the prompt and paste JSON back. Apply makes no AI calls in this mode.
- `mock` — deterministic offline answers used by tests.
- `openai_api`, `anthropic_api`, `xai_api` — API keys from the environment or Settings.
- `codex_cli`, `claude_cli` — local CLIs.
- `chatgpt_web`, `claude_web`, `grok_web` — persistent browser sessions.

Models come from config, then environment, then these defaults:

| Provider | Config key | Default |
| --- | --- | --- |
| OpenAI | `openai_model` | `gpt-6-luna` |
| Anthropic | `anthropic_model` | `claude-haiku-5-5` |
| xAI | `xai_model` | `grok-4.3` |

The mock provider routes on the payload `task` field. `_system_prompt` picks the matching prompt when that task name appears in the prompt.

Prompts in `backend/ai/payload.py`:

| Prompt | Task |
| --- | --- |
| `SYSTEM_PROMPT` | Tailor resume slots. |
| `SUGGEST_PROMPT` | Suggest full JD-based resume bullets. |
| `APPLY_QUESTIONS_PROMPT` | Answer screening questions from profile, resume, and saved answers. |
| `APPLY_ERROR_PROMPT` | Decide the next step after a form error. Submit is refused. |
| `APPLY_ACTION_PROMPT` | Choose a click or wait to open the form. |
| `APPLY_PAGE_PROMPT` | Per-page Apply decision. |
| `APPLY_VERIFY_PROMPT` | Verify each filled field. |
| `APPLY_REPAIR_PROMPT` | Reformat the same answer so the control accepts it. Never invent facts. |

## Apply engine run flow

1. Launch or attach the visible browser and open the apply URL.
2. Pause for sign-in, sign-up, 2FA, or CAPTCHA when those walls appear.
3. Open the application: LinkedIn Easy Apply, company site, or Workday.
4. Fill known profile fields, upload the tailored resume, and complete remaining questions.
5. Ask the model to verify filled fields when a provider other than paste is selected.
6. Pause on Review. Submit happens only after **Approve and submit**.
7. Keep the browser open on the confirmation page.

`_run` chooses the path in this order: Workday page that is not Easy Apply, then Easy Apply, then the generic company form. Review, approval, and submit stay shared.

### Per-page decision loop

When the provider is not paste, `_consult_page` sends `APPLY_PAGE_PROMPT` with the page text, controls, and field details. Allowed actions: `click`, `fill`, `upload`, `ask_user`, `verify`, `wait`, `review`, `stop`.

`_perform_page_decision` refuses a click whose label contains `submit`, `send application`, `finish`, `confirm and apply`, `complete application`, `back to jobs`, `back to job`, `share job`, or `share`. The application is never submitted from this loop.

Paste mode skips these model calls. Known profile values and saved answers still fill.

### Verification and format repair

`_verify_filled_fields` asks the model to check each field. A known expected value is filled when it is safe. If the model flags a field, no expected value can be filled, the field already has a value, and `_locally_invalid_field` is false, the engine logs `verify_doubt_ignored` and does not pause. Each normalized label can be asked at most twice.

`_locally_invalid_field` is true when a first or last name box holds the full name, a location part holds a country such as United States, or a saved answer or choice is missing or different.

After a fill, `_fill_easy_apply_field` checks the control for error text. Repair runs only when there is error text, the field kind is date, or the field has a pattern. Radio and checkbox fills skip repair. Paste mode skips repair. `_repair_field_format` sends `APPLY_REPAIR_PROMPT` at most twice per label. The repaired value must keep the same meaning: empty values, unchanged values, and values outside the allowed options are discarded. The mock repair path reformats dates with `format_date_value` and keeps the last 10 digits of a phone, mobile, or tel value.

### Loop limits

- Fill loops in `_complete_easy_apply_step` and `_complete_application_fields_inner` stop after 6 rounds and log `fill_round_limit`.
- Easy Apply advances at most 12 steps.
- Workday runs at most 24 step iterations. After 3 stuck iterations it pauses with wall `manual`.
- Verify can ask about the same label twice.
- Format repair tries each label twice.
- `_follow_model_actions` tries at most 4 opening actions.

## Workday

`backend/apply/workday.py` recognizes `myworkdayjobs`, `myworkdaysite`, `wdN.myworkday`, and `workday.com`, or a page that already shows `pageFooterNextButton` or `adventureButton`.

It reads three widget types that the generic input reader skips:

- listbox dropdown buttons
- `multiSelectContainer` chips
- `dateInputWrapper` month/day/year inputs (`MM/DD/YYYY`, or `MM/YYYY` when there is no day input)

Each read clears old `data-wd-key` tags and assigns fresh `wd0`, `wd1`, … keys. Dropdown options are opened, read, and closed. `click_next` clicks Save and Continue / Next and never clicks a button whose text contains Submit.

The engine opens Apply, prefers Autofill with Resume, falls back to Apply Manually, fills each step, repairs fields that show errors, and stops on the review step so the shared approval flow can submit.

## Frontend

| File | Role |
| --- | --- |
| `frontend/src/main.jsx` | Mounts the React app. |
| `frontend/src/App.jsx` | Fetch, review, tracker, settings, and Apply status. `APPLY_STEPS` and `applyStage` drive the Open / Fill / Review / Submit stepper. |
| `frontend/src/api.js` | `fetch` helpers for `/api/...`. |
| `frontend/src/styles.css` | Layout, cards, and the Visual refresh section, including the stepper, status pills, and dark theme. |

When Apply is paused with wall `manual`, the button reads **Resume**. Other pauses still read **Resume after sign-in**.

## Data and privacy

These stay local and are gitignored: `data/`, `.env`, `config.json`, `profile.json`, uploaded resumes, SQLite databases, and browser profiles. Only `fixtures/sample_resume.docx` is the committed resume fixture. Apply uses facts from the profile, resume, and saved answers. It does not invent location, work authorization, hybrid willingness, or demographic answers.

## Tests

```bash
source .venv/bin/activate
python -m pytest -q tests --deselect tests/test_linkedin.py::test_live_linkedin_page1_24h_and_7d
```

Pytest sets `JOBSEARCH_DATA_DIR` to `data/pytest` and mocks PDF conversion, so tests do not open Microsoft Word. `tests/test_pdf_pages.py::test_pytest_refuses_real_word_conversion` depends on the machine. The live LinkedIn page-1 test is deselected unless you run it on purpose.

Apply engine tests:

```bash
python -m pytest -q tests/test_apply_engine.py
```

## How to extend

- **New ATS:** add a module next to `workday.py` that can detect the page, read fields, fill widgets, and advance without clicking Submit. Wire detection in `_run` and `_has_application_form`, and keep review and approval shared.
- **New provider:** add it to `PROVIDERS` and `available_providers` in `backend/ai/adapter.py`, then implement `complete`. Keep paste working with no AI calls.
- **New AI task:** add a prompt in `backend/ai/payload.py`, a mock branch in `_mock_complete`, a `_system_prompt` match, and an engine caller that still refuses invented facts and automatic Submit.
