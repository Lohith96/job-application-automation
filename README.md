# Job Search Studio

Local web application for a one-page `.docx` resume workflow:

1. Fetch LinkedIn Page 1 jobs for a keyword search.
2. Pre-filter and score each posting against the uploaded resume.
3. Review the JD beside the resume, tailor bullets/skills in place, and keep the file to one page.
4. Save `Lohith_resume_{company}_{role}.docx` and optionally apply with Playwright.

The uploaded `.docx` is the only resume source of truth. There is no separate master experience bank.

## Requirements

- Python 3.11 or newer, including 3.14. The start script installs packages that ship prebuilt wheels for those versions.
- Node.js 18+
- LibreOffice (`soffice`) or, on a Mac, Microsoft Word, for PDF conversion and the 1-page check
- Playwright Chromium (installed by the start script)

### macOS

```bash
brew install python node
./start.sh
```

The 1-page check uses Microsoft Word when it is installed at `/Applications/Microsoft Word.app`. Studio copies each resume into Word's private folder before converting, so Word can open the file without a Grant File Access prompt. The first conversion may still ask macOS to allow control of Word; approve that prompt. LibreOffice also works:

```bash
brew install libreoffice
```

If LibreOffice is installed as an app bundle, the backend also looks for:

`/Applications/LibreOffice.app/Contents/MacOS/soffice`

### Linux

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip nodejs npm libreoffice poppler-utils
./start.sh
```

### Windows

1. Install [Python 3](https://www.python.org/downloads/), [Node.js](https://nodejs.org/), and [LibreOffice](https://www.libreoffice.org/).
2. Add LibreOffice to PATH, or set `LIBREOFFICE_PATH` to `C:\Program Files\LibreOffice\program\soffice.exe`.
3. In PowerShell or Command Prompt:

```bat
start.bat
```

## One-command launch

macOS / Linux:

```bash
./start.sh
```

Windows:

```bat
start.bat
```

The launcher creates a virtualenv, installs Python and Node dependencies, builds the React UI, and starts FastAPI at [http://127.0.0.1:8787](http://127.0.0.1:8787).

Manual start:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
cd frontend && npm install && npm run build && cd ..
python -m backend
```

## First-run setup

1. Fill contact info, work authorization, salary expectations, and relocation preferences in Settings. `profile.example.json` is only a sample. `start.sh` / `start.bat` create an empty `profile.json` if it is missing, and Apply does not fill the sample contact values.
2. Optionally copy `.env.example` to `.env` and add API keys.
3. Open the UI and upload your existing 1-page `.docx` resume. Do not commit a personal resume; `*.docx` is gitignored except `fixtures/sample_resume.docx`.

## Using the app

### Fetch

- Default search: `"Senior Cloud Engineer"`, full-time, United States, past 24 hours (`f_TPR=r86400`). The signed-in results page uses LinkedIn's current full-time filter, and the app lists that page in LinkedIn's order.
- Toggle **Past week** for `f_TPR=r604800`.
- Keywords and location are editable.
- Jobs are pulled from your signed-in LinkedIn search in a persistent Playwright browser. The app opens a login window when needed; complete sign-in, 2FA, or CAPTCHA there, then click **Resume after login**.
- The public guest endpoint is used only to download a job description after a signed-in search result is chosen. If that download fails, the signed-in LinkedIn window is used as a fallback.
- Click a job role to open it. **Back** and **Forward** move between the screens you already used, including the job list and a job's review page.
- Opening a job downloads the full description when Studio only has the title, company, and location. **Download description** retries that download.
- SQLite deduplicates by LinkedIn `job_id`, so reviewed or reposted roles do not reappear. A later fetch still fills in a missing job description.
- Each posting is scored against the resume. Staffing agencies, clearance/citizenship-only roles, and configurable dealbreakers are flagged.

### Review and tailor

- Click the job role, then **Approve JD** or **Skip**. Use **Back** to return to the job list.
- With an API provider selected, **Approve JD** tailors the resume automatically and shows the formatted one-page PDF.
- Tailoring sends only parsed bullet/skill slots and cleaned JD text to the selected AI provider.
- The JD stays on the left and the updated resume preview on the right. Toggle **Diff view** to highlight changes.
- After tailoring, **Suggested resume points** lists full job-description resume bullets, not short skill-line rewrites. Duplicate points are dropped. A separate group, **Additional JD-specific points — include if you have hands-on experience**, holds JD tools that are not already on the resume. Those tools are not added unless you select or drag one. Edit a point if you want to change the wording, then select it or drag it onto the resume preview to add or replace a line. Each card says where the point goes, the preview highlights that line, and selecting a point keeps the page on the suggestions. Click **Edit** on a preview line, including Professional Experience bullets, to change that text. Saving updates the tailored Word file and the formatted preview, keeps the existing formatting, and rechecks the one-page limit. Drag a bullet off the resume to remove it. The formatted preview updates after every drop. If the preview goes over one page, Studio says so on that preview so you can drag points off until it fits.
- Use **Suggest a change** when you want to describe a correction yourself.
- After every tailor, revision, or keep/replace pass, Word or LibreOffice renders a PDF and the app enforces a strict 1-page result, shortening the longest modified bullets if needed. The review page shows that formatted page as an image, and **Open formatted PDF** opens the PDF itself. The app edits the `.docx` itself; Word is used only for that page check and optional PDF export.
- **Approve Resume and save PDF** writes `~/Documents/jobs/Lohith_resume_{company}_{role}.docx` and the matching PDF to the local output folder.

### AI providers

Switch providers in **Settings**:

| Mode | How it authenticates |
| --- | --- |
| Copy prompt / paste JSON | No keys or CLIs. Copy the prompt, run it in any chat UI, paste JSON back. |
| OpenAI API / Anthropic API / xAI API | Keys and model names in Settings. Saving a key switches paste mode to that API so Approve JD can tailor automatically. A ChatGPT Plus plan does not include API access. The recommended cheap model is `gpt-6-luna`. The matching cheap defaults are `claude-haiku-5-5` and `grok-4.3`. |
| Codex CLI | ChatGPT Plus OAuth via the `codex` CLI |
| ChatGPT web | Persistent Playwright session on `chatgpt.com` |
| Claude Code CLI | Claude Pro/Max OAuth via the `claude` CLI |
| Claude web | Persistent Playwright session on `claude.ai` |
| Grok web | SuperGrok persistent Playwright session on `grok.com` |
| Local mock | Offline deterministic tailor for tests |

If a consumer web UI changes, use Copy/Paste JSON mode.

### Apply with AI

After **Approve Resume**, **Apply with AI** uses the same visible LinkedIn window that fetched the jobs:

- Apply with AI reuses that signed-in LinkedIn browser and session. It does not open a second unsigned Join LinkedIn window.
- If the job applies on the company website, Apply with AI clicks that job's Apply button, then Continue on Share your profile, and follows the posting to that site. Similar-job cards on the LinkedIn page are ignored.
- The LinkedIn window stays on screen, and Review & tailor shows a live view of that same window while fields are filled.
- If that shared session is actually signed out, sign-in, sign-up, 2FA, and CAPTCHA still pause the workflow. Complete them in the visible LinkedIn window, then click **Resume after sign-in**.
- For LinkedIn Easy Apply, the engine reads each step, including Contact info, fills known profile fields, uploads the tailored resume, and clicks Next or Review when the step is complete.
- Saved answers in `data/apply_answers.json` are reused when they match. A new question that is not already answered from the profile or those saved answers pauses and asks you. The app does not invent an answer.
- After you answer, the reply is remembered for later applications. A required choice is treated as unanswered until the page actually accepts it.
- If a screening question is not already answered by the profile or a saved reply, the app pauses and asks you. Saved answers are reused on later applications.
- Every application then pauses on a review of the filled fields, answers, resume file, and a screenshot. You can edit a value, then click **Approve and submit**. The application is submitted only after that approval.
- After submit, the browser stays open on the confirmation page until you click **Close apply browser**.
- Human-like delays and a daily apply cap are configurable in Settings.

### Tracker

The tracker stores job id, company, role, URL, full JD snapshot, fit score, filter flags, saved resume path, diff JSON, status, confirmation notes, and timestamps. Export CSV from the Tracker view.

## Tests

```bash
source .venv/bin/activate
pytest -q
```

Pytest uses `data/pytest` and mocks PDF conversion, so it does not open Microsoft Word or LibreOffice. Do not set `JOBSEARCH_LIVE_WORD` unless you intend a live Word conversion on this Mac.

To include a private resume in local verification without committing it:

```bash
REAL_RESUME_PATH=/path/to/your_resume.docx pytest -q
```

## Privacy

- Personal resumes, `profile.json`, `.env`, SQLite databases, and browser profiles stay local and are gitignored.
- The committed fixture is an anonymized sample (`fixtures/sample_resume.docx`).
