# Job Search Studio

Local web application for a one-page `.docx` resume workflow:

1. Fetch LinkedIn Page 1 jobs for a keyword search.
2. Pre-filter and score each posting against the uploaded resume.
3. Review the JD beside the resume, tailor bullets/skills in place, and keep the file to one page.
4. Save `{FirstName}_resume_{company}_{role}.docx` and optionally apply with Playwright.

The uploaded `.docx` is the only resume source of truth. There is no separate master experience bank.

## Get the app

```bash
git clone https://github.com/Lohith96/job-application-automation.git
cd job-application-automation
```

Each person runs their own copy on their own computer, with their own LinkedIn sign-in, AI key and resume. Nothing is shared between copies. File names, the first search and contact details come from the resume you upload and your Settings.

## Requirements

- Python 3.11, 3.12, 3.13 or 3.14. Python 3.15 does not work yet, because some packages are not built for it. The start script picks a version that works, so you can keep a newer one installed too.
- Node.js 18+
- LibreOffice (`soffice`) or, on a Mac, Microsoft Word, for PDF conversion and the 1-page check
- Playwright Chromium (installed by the start script)

### macOS

```bash
brew install python@3.13 node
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

1. Install [Python 3.13](https://www.python.org/downloads/), [Node.js](https://nodejs.org/), and [LibreOffice](https://www.libreoffice.org/).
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
python3.13 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
cd frontend && npm install && npm run build && cd ..
python -m backend
```

## First-run setup

1. Fill contact info, work authorization, salary expectations, and relocation preferences in Settings. `profile.example.json` is only a sample. `start.sh` / `start.bat` create an empty `profile.json` if it is missing, and Apply does not fill the sample contact values.
2. Optionally copy `.env.example` to `.env` and add API keys.
   Without an AI key the app still fetches jobs and fills saved answers, but it can't tailor resumes or answer new questions by itself.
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
- **Approve Resume and save PDF** writes `~/Documents/jobs/{FirstName}_resume_{company}_{role}.docx` and the matching PDF to the local output folder.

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
- Some sites, such as Ladders, open on a resume drop zone with no form. Apply uploads the approved resume, waits for the next step and continues. If the site says uploading accepts its terms, the activity log shows that text. An agreement that is not already ticked pauses Apply so you can decide.
- Apply uploads the resume before filling anything. If the site fills the form from it, Apply waits for that to finish, then compares each contact field with your profile. Correct values stay as they are, even when formatted differently. Wrong ones are corrected and listed in the activity log. Filled work history, education and reference fields are not treated as your contact details.
- After you answer, the reply is remembered for later applications. Untick **Remember these answers for future applications** to keep them out. Studio also reuses an answer when an employer words the same question differently. It asks again when a detail differs, such as the skill, country, number of years or a negative, and when your saved answers disagree. A required choice is treated as unanswered until the page actually accepts it.
- If a screening question is not already answered by the profile or a saved reply, the app pauses and asks you. Saved answers are reused on later applications.
- Every application then pauses on a review of the filled fields, answers, resume file, and a screenshot. You can edit a value, then click **Approve and submit**. The application is submitted only after that approval.
- After submit, the browser stays open on the confirmation page until you click **Close apply browser**.
- Human-like delays and a daily apply cap are configurable in Settings.

### Application assistant

During **Apply with AI**, open **Ask application assistant** in the bottom right. Sending a request pauses active automation at the next browser checkpoint. You can also use the assistant while answering questions or reviewing the application.

- The app advances through completed steps automatically. When it stops for a blocker, **Next application step** retries one visible Next button. You can also type “Can you click on Next?” in chat. A separate approval is required on the final screen.
- If a site names its button differently, say so: “click Save & Go to Next Section”. When no Next button is recognised, Apply asks the AI to choose from the visible buttons, and the assistant lists the ones it can use. Submit, agreement, payment, upload and Back buttons are never clicked this way.
- Type **Upload my resume** to attach the approved resume to the current page. If Apply can't find a form, it pauses instead of ending; open the form in the browser and type **continue**. After an error, **Try again** reopens the application and keeps your answers.
- **Show fields** lists editable controls. **What is missing?** checks for empty required fields.
- Try **Set first name to Casey** or **Select No for sponsorship**. Use the exact field label if several fields match.
- The assistant applies explicit edits directly and reads the form again to verify them. Choose **Resume automation** when ready. Final submission still requires **Approve and submit**.
- Studio asks every question it cannot answer from your saved information, including optional ones. Choose **Skip** to leave an optional question unanswered, or **Undo skip** before continuing to answer it instead. Agreements, relocation and travel are never answered by the AI. If the site refuses a step because a question was blank, Studio asks it again as required. Studio clicks Next itself and retries a slow step. It stops for a question it cannot answer, a sign-in or CAPTCHA, a page it cannot get past after retrying, and the final review. Skips apply to matching question labels in this application only. Skipping does not erase existing values or saved answers. If the employer requires an answer, Studio asks for it.

Direct commands work offline. For free-form requests, configure an API provider in Settings. The assistant sends your message, status, missing field labels, available labels and options to that provider. Keep credentials and sensitive identifiers out of chat. Handle sign-in, verification and agreements in the visible browser.

### Automatic application recovery

**Apply with AI** starts the agent for the selected job. It checks required answers, retries delayed controls, refreshes dropdown choices, and checks that the form advanced. After you complete sign-in or verification, it continues when the application form is visible on two consecutive checks. Use **Resume** if the site does not expose a recognizable form.

- **Unlabelled contact fields**: with an API provider, the app can ask the AI to name a field from the text around it. It sends that text only, never a screenshot, and your details are removed first. The app fills the value from your profile. Limited to eight attempts per application. Turn it off in Settings.
- **Portal memory** stores hashed site and field identifiers, verified contact field types and dropdown methods in `data/portal_strategies.json`. This file contains no answer values or screenshots. To reset it, close Studio and remove that file. A new application uses the current profile and answers.
- **When the agent pauses**, check the named field or verification request. A missing answer, an ambiguous control, or a page that still fails validation may require your input. The final submit action requires **Approve and submit**.

### How Apply uses the AI (decisions, verification, format repair)

When Settings is not in Copy prompt / paste JSON mode, Apply asks the selected provider after each page:

- **Decisions.** The model sees the page text, visible controls, and field details, then chooses click, fill, upload, ask_user, verify, wait, review, or stop. Submit, Send application, Finish, Confirm and apply, Complete application, Back, and Share are refused.
- **Verification.** After fields are filled, the model checks each value against the profile, resume, and saved answers. A known correction is filled when it is safe. A doubtful flag on a field that already looks valid is ignored instead of pausing you. The same question is asked at most twice.
- **Format repair.** If a control shows an error, is a date, or has a pattern, Apply can ask the model to reformat the **same** answer so the control accepts it. The model may not change the meaning or invent facts. Repair runs at most twice per field. Paste mode skips these AI calls and still fills known answers.

The fill loop stops after 6 rounds on one page so a stuck form cannot spin forever.

### What the bot learns, and what is shared

- Each person's copy learns from their own applications: which way of filling a box worked, which button got past a step, and which answers they corrected. This stays on their computer in `data/`, like their answers, resumes and job history. Git ignores that folder.
- `backend/apply/shared_lessons.json` comes with the app, so a new user starts with what already worked. Each entry only names the form system, the kind of box and the way that worked. It holds no question, answer, employer, date or personal detail.
- What a copy learned itself always comes before a shared lesson.
- To share new lessons, run `python -m backend.share_lessons`, check the file, then commit it.

### Workday

If the company posting is a Workday page (`myworkdayjobs`, `myworkdaysite`, `wdN.myworkday`, or `workday.com`), Apply opens the Workday application, prefers **Autofill with Resume**, and falls back to **Apply Manually**. It reads Workday dropdowns, multi-select chips, and split date inputs, fills each step, and clicks **Save and Continue** / Next. It never clicks Submit on its own. After the review step, the same approval screen is used as every other application. If Workday stays stuck, Apply pauses and the button reads **Resume**.

### Quick start

1. Run `./start.sh` (Windows: `start.bat`) and open [http://127.0.0.1:8787](http://127.0.0.1:8787).
2. Upload your one-page `.docx` resume and fill Settings, including contact details you want Apply to use.
3. Fetch jobs, open a role, approve the JD, and approve the tailored resume.
4. Click **Apply with AI**. Complete any sign-in wall in the visible browser, then resume.
5. Review every filled field, then click **Approve and submit**. Apply never submits before that approval.

### Troubleshooting

| Problem | What to try |
| --- | --- |
| Apply pauses for sign-in, 2FA, or CAPTCHA | Finish that step in the visible browser, then click **Resume after sign-in**. |
| Workday stays on the same step | Read the pause message, fix the field in the browser, then click **Resume**. |
| A screening question pauses Apply | Answer the question or choose **Skip** if optional. Studio remembers saved answers for later applications. |
| Paste mode does not tailor or decide Apply steps | Copy the prompt, run it in a chat UI, and paste the JSON back. Or switch to an API, CLI, or web provider in Settings. |
| PDF conversion or the 1-page check fails | Install LibreOffice, or on a Mac allow Word when prompted. Tests mock conversion and do not open Word. |
| The UI looks unstyled after a code change | From `frontend/`, run `npm ci && npm run build`, then restart the app. |

Architecture notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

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

Every AI request passes through one guard ([`backend/ai/privacy.py`](backend/ai/privacy.py)), including the copy/paste prompts. It sends only listed fields and stops a request it does not recognise.

| Never sent to the AI | Sent to the AI |
| --- | --- |
| Name, email, phone, address, LinkedIn and website | Job description and your work summary, bullets and skills, with names of employers and schools replaced by tokens |
| Work authorization, sponsorship, salary, relocation and other profile values | Application questions, their options and button captions |
| Your saved answers and what is typed in a form | Whether each field is filled or empty |
| Resume file, header, employer names, dates and schools | Wording of questions you answered before, without the answers |
| Screenshots | Your chat message, with everything except common words and field names replaced by tokens |

The app puts tokens such as `[EMPLOYER_1]` back on your computer. Your work bullets are needed to tailor a resume, so avoid writing private facts in them.


- Personal resumes, `profile.json`, `.env`, SQLite databases, and browser profiles stay local and are gitignored.
- The committed fixture is an anonymized sample (`fixtures/sample_resume.docx`).
