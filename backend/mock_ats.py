from __future__ import annotations

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

SESSION_COOKIE = "mock_ats_session"

LOGIN_HTML = """
<!doctype html>
<html><head><title>Sign in</title></head>
<body>
  <h1>Sign in to apply</h1>
  <p>Please log in to continue.</p>
  <form method="post" action="/login">
    <label>Email <input type="email" name="email" /></label>
    <label>Password <input type="password" name="password" /></label>
    <button type="submit">Sign in</button>
  </form>
  <p><a href="/signup">Create account / Sign up</a></p>
</body></html>
"""

SIGNUP_HTML = """
<!doctype html>
<html><head><title>Sign up</title></head>
<body>
  <h1>Create account</h1>
  <form method="post" action="/signup">
    <label>Email <input type="email" name="email" /></label>
    <label>Password <input type="password" name="password" /></label>
    <button type="submit">Sign up</button>
  </form>
</body></html>
"""

HIDDEN_RECAPTCHA = """
  <script>window.recaptchaSiteKey = "recaptcha-test-key";</script>
  <iframe src="/recaptcha/anchor" title="reCAPTCHA" hidden></iframe>
  <iframe src="/recaptcha/challenge" title="recaptcha challenge expires in two minutes" hidden></iframe>
"""

CAPTCHA_HTML = """
<!doctype html>
<html><head><title>CAPTCHA</title></head>
<body>
  <h1>Please complete the CAPTCHA to verify you are human</h1>
  <iframe src="/recaptcha/challenge" title="recaptcha challenge" width="400" height="480"></iframe>
</body></html>
"""

CAPTCHA_FORM_HTML = """
<!doctype html>
<html><head><title>Apply</title></head>
<body>
  <h1>Apply for Senior Cloud Engineer</h1>
  <form id="apply-form" method="post" action="/apply" enctype="multipart/form-data">
    <label>Full name <input name="full_name" id="full_name" /></label>
    <label>Email <input name="email" id="email" type="email" /></label>
    <label>Phone <input name="phone" id="phone" /></label>
    <label>Resume <input name="resume" id="resume" type="file" /></label>
    <p>Human Check</p>
    <p>I'm not a robot</p>
    <iframe src="/recaptcha/anchor" title="reCAPTCHA" width="304" height="78"></iframe>
    <textarea name="g-recaptcha-response" id="g-recaptcha-response" style="display:none"></textarea>
    <button type="submit">Submit Application</button>
  </form>
</body></html>
"""

APPLY_HTML = """
<!doctype html>
<html><head><title>Apply</title></head>
<body>
  <h1>Apply for Senior Cloud Engineer</h1>
""" + HIDDEN_RECAPTCHA + """
  <form id="apply-form" method="post" action="/apply" enctype="multipart/form-data">
    <label>Full name <input name="full_name" id="full_name" /></label>
    <label>Email <input name="email" id="email" type="email" /></label>
    <label>Phone <input name="phone" id="phone" /></label>
    <label>LinkedIn <input name="linkedin" id="linkedin" /></label>
    <label>Work authorization <input name="work_authorization" id="work_authorization" /></label>
    <label>Salary expectation <input name="salary" id="salary" /></label>
    <label>Resume <input name="resume" id="resume" type="file" /></label>
    <label>Why are you a fit for this cloud role?
      <textarea name="why_fit" id="why_fit"></textarea>
    </label>
    <button type="submit">Submit application</button>
  </form>
</body></html>
"""

SIMILAR_JOBS_OFFSITE_HTML = """
<!doctype html>
<html><head><title>LinkedIn job</title></head>
<body>
  <h1>Senior / Staff Platform Engineer</h1>
  <p>Responses managed off LinkedIn.</p>
  <section aria-label="Similar jobs">
    <a href="/jobs/search-results/?currentJobId=4504165439&origin=JOB_DETAILS_SIMILAR_JOBS_CARD&originToLandingJobPostings=4504165439">
      Senior Cloud Platform Engineer
      Lantern
      Dallas, TX (Remote)
      Easy Apply
    </a>
  </section>
  <button id="apply" type="button">Apply</button>
  <div id="share-modal" hidden role="dialog" aria-label="Share your profile?">
    <h2>Share your profile?</h2>
    <p>Share your full profile with the job poster when you click apply.</p>
    <button id="continue" type="button">Continue</button>
  </div>
  <script>
    document.getElementById('apply').onclick = () => {
      document.getElementById('share-modal').hidden = false;
    };
    document.getElementById('continue').onclick = () => {
      fetch('/offsite-continue', { method: 'POST' });
      window.open('/company-posting', '_blank');
    };
  </script>
</body></html>
"""

OFFSITE_JOB_HTML = """
<!doctype html>
<html><head><title>LinkedIn job</title></head>
<body>
  <h1>Senior Cloud Engineer</h1>
  <p>This posting applies on the company website.</p>
  <button id="apply" type="button">Apply</button>
  <div id="share-modal" hidden role="dialog" aria-label="Share your profile?">
    <h2>Share your profile?</h2>
    <p>Share your full profile with the job poster when you click apply.</p>
    <button id="continue" type="button">Continue</button>
  </div>
  <script>
    document.getElementById('apply').onclick = () => {
      document.getElementById('share-modal').hidden = false;
    };
    document.getElementById('continue').onclick = () => {
      fetch('/offsite-continue', { method: 'POST' });
      window.open('/company-posting', '_blank');
    };
  </script>
</body></html>
"""

COMPANY_POSTING_HTML = """
<!doctype html>
<html><head><title>Company posting</title></head>
<body>
  <h1>Senior Cloud Engineer</h1>
  <p>Apply on this company site.</p>
  <nav>
    <a role="tab" href="/company-posting">Overview</a>
    <a role="tab" href="/company-apply">Application</a>
  </nav>
  <a href="/company-apply">Apply for this Job</a>
  <button type="button" onclick="location.href='/company-apply'">Apply for this Job</button>
</body></html>
"""

YESNO_SCRIPT = """
  <style>
    .ashby-application-form-question-title._required::after { content: "*"; }
    .ashby-application-form-input-yesno input[type="checkbox"] { display: none; }
  </style>
  <script>
    document.querySelectorAll('.ashby-application-form-input-yesno').forEach((group) => {
      group.querySelectorAll('button').forEach((btn) => {
        btn.addEventListener('click', () => {
          group.querySelectorAll('button').forEach((other) => {
            other.setAttribute('aria-pressed', other === btn ? 'true' : 'false');
          });
          const box = group.querySelector('input[type="checkbox"]');
          if (box) box.checked = btn.getAttribute('data-option') === 'yes';
        });
      });
    });
  </script>
"""

COMPANY_APPLY_HTML = """
<!doctype html>
<html><head><title>Company apply</title></head>
<body>
  <h1>Apply for Senior Cloud Engineer</h1>
""" + HIDDEN_RECAPTCHA + """
  <form id="apply-form" method="post" action="/company-apply" enctype="multipart/form-data">
    <label>Full name <input name="full_name" id="full_name" /></label>
    <label>Email <input name="email" id="email" type="email" /></label>
    <label>Phone <input name="phone" id="phone" /></label>
    <label>LinkedIn <input name="linkedin" id="linkedin" /></label>
    <label>Work authorization <input name="work_authorization" id="work_authorization" /></label>
    <label>Salary expectation <input name="salary" id="salary" /></label>
    <label>Resume <input name="resume" id="resume" type="file" /></label>
    <div class="ashby-application-form-field-entry">
      <label class="ashby-application-form-question-title _required">Are you able to work from the New York HQ 4x a week (Mon-Thurs)?</label>
      <div role="group" class="ashby-application-form-input-yesno">
        <button type="button" aria-pressed="false" data-option="yes">Yes</button>
        <button type="button" aria-pressed="false" data-option="no">No</button>
        <input type="checkbox" tabindex="-1" name="hq_attendance" />
      </div>
    </div>
    <div class="ashby-application-form-field-entry">
      <label class="ashby-application-form-question-title _required">Are you authorized to work in the United States for any employer?</label>
      <div role="group" class="ashby-application-form-input-yesno">
        <button type="button" aria-pressed="false" data-option="yes">Yes</button>
        <button type="button" aria-pressed="false" data-option="no">No</button>
        <input type="checkbox" tabindex="-1" name="authorized" />
      </div>
    </div>
    <div class="ashby-application-form-field-entry">
      <label class="ashby-application-form-question-title _required">Will you now or in the future require visa sponsorship?</label>
      <div role="group" class="ashby-application-form-input-yesno">
        <button type="button" aria-pressed="false" data-option="yes">Yes</button>
        <button type="button" aria-pressed="false" data-option="no">No</button>
        <input type="checkbox" tabindex="-1" name="sponsorship" />
      </div>
    </div>
    <label>Why are you a fit for this cloud role?
      <textarea name="why_fit" id="why_fit"></textarea>
    </label>
    <button type="submit">Submit application</button>
  </form>
""" + YESNO_SCRIPT + """
</body></html>
"""

EASY_APPLY_JOB_HTML = """
<!doctype html>
<html><head><title>Easy Apply job</title></head>
<body>
  <header>
    <input aria-label="Search" placeholder="Search" />
  </header>
  <h1>Senior Cloud Engineer</h1>
  <p>This posting uses Easy Apply.</p>
  <button id="easy-apply" type="button">Easy Apply</button>
  <div id="easy-modal" hidden role="dialog" aria-label="Apply to Mock Company">
    <h2>Apply to Mock Company</h2>
    <p id="progress">1/4 pages</p>
    <div id="step-contact">
      <h3>Contact info</h3>
      <label>Email address
        <select id="email" name="email">
          <option value="">Select an email</option>
          <option>casey.applicant@apply.test</option>
          <option>alex.example@email.com</option>
        </select>
      </label>
      <label>Phone country code
        <select id="country" name="country">
          <option value="">Select country code</option>
          <option>United States (+1)</option>
        </select>
      </label>
      <label>Mobile phone number
        <input id="phone" name="phone" />
      </label>
      <button id="next-contact" type="button">Next</button>
    </div>
    <div id="step-resume" hidden>
      <h3>Resume</h3>
      <p>Select or upload a resume in DOC, DOCX, or PDF format that is less than 2MB</p>
      <label><input type="radio" name="resume_choice" value="Lohith Resume.docx" checked /> Lohith Resume.docx</label>
      <label>Upload resume <input id="resume" name="resume" type="file" hidden /></label>
      <p id="uploaded-resume" hidden></p>
      <button id="next-resume" type="button">Next</button>
    </div>
    <div id="step-questions" hidden>
      <h3>Additional questions</h3>
      <label>What are your salary expectations?
        <input id="salary" name="salary" required />
      </label>
      <fieldset>
        <legend>Are you authorized to work in the United States?</legend>
        <label><input type="radio" name="authorized" value="Yes" required /> Yes</label>
        <label><input type="radio" name="authorized" value="No" /> No</label>
      </fieldset>
      <fieldset>
        <legend>Do you have at least 6+ years of experience in software development, DevOps, cloud operations, systems administration, or a related technical role?</legend>
        <label><input type="radio" name="years_role" value="Yes" required /> Yes</label>
        <label><input type="radio" name="years_role" value="No" /> No</label>
        <p id="years-error" hidden>This field is required</p>
      </fieldset>
      <fieldset>
        <legend>This role is not open for C2C or Visa Transfer. Are you a U.S. Citizen or Green Card Holder?</legend>
        <label><input type="radio" name="citizen" value="Yes" required /> Yes</label>
        <label><input type="radio" name="citizen" value="No" /> No</label>
      </fieldset>
      <label>Why are you a fit for this cloud role?
        <textarea id="why_fit" name="why_fit" required></textarea>
      </label>
      <label>Describe a production incident you led that is not listed on your resume.
        <input id="unknown_skill" name="unknown_skill" required />
      </label>
      <div class="fb-dash-form-element">
        <p>Mark this job as a top choice (Optional)</p>
        <label><input id="top-choice" name="top_choice" type="checkbox" /> Mark job as a top choice</label>
      </div>
      <button id="next-questions" type="button">Review</button>
    </div>
    <div id="step-review" hidden>
      <h3>Review your application</h3>
      <p id="review-summary"></p>
      <button id="submit-application" type="button">Submit application</button>
    </div>
  </div>
  <script>
    const modal = document.getElementById('easy-modal');
    const show = (id, page) => {
      for (const step of ['step-contact', 'step-resume', 'step-questions', 'step-review']) {
        document.getElementById(step).hidden = step !== id;
      }
      document.getElementById('progress').textContent = page + '/4 pages';
    };
    document.getElementById('easy-apply').onclick = () => {
      modal.hidden = false;
      fetch('/easy-apply-opened', { method: 'POST' });
    };
    document.getElementById('next-contact').onclick = () => {
      fetch('/easy-apply-step', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ step: 'contact' }) });
      show('step-resume', 2);
    };
    document.getElementById('resume').onchange = () => {
      const file = document.getElementById('resume').files[0];
      const uploaded = document.getElementById('uploaded-resume');
      if (!file) return;
      uploaded.hidden = false;
      uploaded.textContent = file.name;
      const choice = document.querySelector('input[name="resume_choice"]');
      choice.checked = false;
      choice.value = file.name;
      choice.parentElement.lastChild.textContent = ' ' + file.name;
    };
    document.getElementById('next-resume').onclick = () => {
      const file = document.getElementById('resume').files[0];
      const data = new FormData();
      if (file) data.append('resume', file);
      data.append('selected', file ? file.name : 'Lohith Resume.docx');
      fetch('/easy-apply-resume', { method: 'POST', body: data });
      show('step-questions', 3);
    };
    document.getElementById('next-questions').onclick = () => {
      const authorized = (document.querySelector('input[name="authorized"]:checked') || {}).value || '';
      const yearsRole = (document.querySelector('input[name="years_role"]:checked') || {}).value || '';
      const citizen = (document.querySelector('input[name="citizen"]:checked') || {}).value || '';
      const salary = document.getElementById('salary').value;
      const whyFit = document.getElementById('why_fit').value;
      const unknown = document.getElementById('unknown_skill').value;
      const yearsError = document.getElementById('years-error');
      if (!yearsRole) {
        yearsError.hidden = false;
        return;
      }
      yearsError.hidden = true;
      if (!authorized || !citizen || !salary || !whyFit || !unknown) {
        return;
      }
      fetch('/easy-apply-step', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          step: 'questions',
          authorized,
          years_role: yearsRole,
          citizen,
          salary,
          why_fit: whyFit,
          unknown_skill: unknown,
        }),
      });
      document.getElementById('review-summary').textContent =
        'Email ' + document.getElementById('email').value +
        ' Phone ' + document.getElementById('phone').value +
        ' Authorized ' + authorized;
      show('step-review', 4);
    };
    document.getElementById('submit-application').onclick = () => {
      fetch('/easy-apply-submit', { method: 'POST' }).then(() => {
        document.body.innerHTML = '<h1>Application submitted</h1><p>Thank you. Your Easy Apply application was received.</p>';
      });
    };
  </script>
</body></html>
"""

CONFIRM_HTML = """
<!doctype html>
<html><head><title>Application submitted</title></head>
<body>
  <h1>Application submitted</h1>
  <p id="confirmation">Thank you. Your application for Senior Cloud Engineer was received.</p>
  <p>Uploaded file: {filename}</p>
  <p>Applicant: {name} / {email}</p>
</body></html>
"""


def create_mock_ats() -> FastAPI:
    app = FastAPI(title="Mock ATS")
    state = {
        "last_upload": "",
        "last_fields": {},
        "continue_clicked": False,
        "company_opened": False,
        "easy_apply_opened": False,
        "easy_apply_submitted": False,
        "easy_apply_steps": [],
        "similar_job_opened": False,
    }

    def signed_in(request: Request) -> bool:
        return request.cookies.get(SESSION_COOKIE) == "ok"

    @app.get("/login", response_class=HTMLResponse)
    def login_page():
        return LOGIN_HTML

    @app.post("/login")
    def login(email: str = Form(""), password: str = Form("")):
        response = RedirectResponse("/apply", status_code=303)
        if email and password:
            response.set_cookie(SESSION_COOKIE, "ok")
        return response

    @app.get("/signup", response_class=HTMLResponse)
    def signup_page():
        return SIGNUP_HTML

    @app.post("/signup")
    def signup(email: str = Form(""), password: str = Form("")):
        response = RedirectResponse("/apply", status_code=303)
        if email and password:
            response.set_cookie(SESSION_COOKIE, "ok")
        return response

    @app.get("/easy-apply-job", response_class=HTMLResponse)
    def easy_apply_job():
        return EASY_APPLY_JOB_HTML

    @app.post("/easy-apply-opened")
    def easy_apply_opened():
        state["easy_apply_opened"] = True
        return {"ok": True}

    @app.post("/easy-apply-step")
    async def easy_apply_step(request: Request):
        payload = await request.json()
        state["easy_apply_steps"].append(payload)
        state["last_fields"] = payload
        return {"ok": True}

    @app.post("/easy-apply-resume")
    async def easy_apply_resume(request: Request):
        form = await request.form()
        resume = form.get("resume")
        if resume is not None and hasattr(resume, "read"):
            content = await resume.read()
            state["last_upload"] = getattr(resume, "filename", "") or ""
            state["last_fields"] = {**state.get("last_fields", {}), "bytes": len(content)}
        state["selected_resume"] = str(form.get("selected") or "")
        state["easy_apply_steps"].append({"step": "resume"})
        return {"ok": True}

    @app.post("/easy-apply-submit")
    def easy_apply_submit():
        state["easy_apply_submitted"] = True
        return {"ok": True}

    @app.get("/offsite-job", response_class=HTMLResponse)
    def offsite_job():
        return OFFSITE_JOB_HTML

    @app.get("/offsite-similar-job", response_class=HTMLResponse)
    def offsite_similar_job():
        return SIMILAR_JOBS_OFFSITE_HTML

    @app.get("/jobs/search-results/", response_class=HTMLResponse)
    def similar_job_search():
        state["similar_job_opened"] = True
        return "<html><body><h1>Similar job</h1><button>Easy Apply</button></body></html>"

    @app.post("/offsite-continue")
    def offsite_continue():
        state["continue_clicked"] = True
        return {"ok": True}

    @app.get("/company-posting", response_class=HTMLResponse)
    def company_posting():
        state["company_opened"] = True
        return COMPANY_POSTING_HTML

    @app.get("/company-apply", response_class=HTMLResponse)
    def company_apply():
        state["company_opened"] = True
        return COMPANY_APPLY_HTML

    @app.post("/company-apply", response_class=HTMLResponse)
    async def company_apply_submit(
        full_name: str = Form(""),
        email: str = Form(""),
        phone: str = Form(""),
        resume: UploadFile = File(...),
    ):
        content = await resume.read()
        state["last_upload"] = resume.filename or ""
        state["last_fields"] = {
            "full_name": full_name,
            "email": email,
            "phone": phone,
            "bytes": len(content),
        }
        return CONFIRM_HTML.format(
            filename=resume.filename or "resume.docx",
            name=full_name,
            email=email,
        )

    @app.get("/captcha", response_class=HTMLResponse)
    def captcha_page():
        return CAPTCHA_HTML

    @app.get("/captcha-form", response_class=HTMLResponse)
    def captcha_form_page():
        return CAPTCHA_FORM_HTML

    @app.get("/recaptcha/{name}", response_class=HTMLResponse)
    def recaptcha_frame(name: str):
        return "<html><body>recaptcha</body></html>"

    @app.get("/apply", response_class=HTMLResponse)
    def apply_page(request: Request):
        if not signed_in(request):
            return RedirectResponse("/login", status_code=303)
        return APPLY_HTML

    @app.post("/apply", response_class=HTMLResponse)
    async def apply_submit(
        request: Request,
        full_name: str = Form(""),
        email: str = Form(""),
        phone: str = Form(""),
        resume: UploadFile = File(...),
    ):
        if not signed_in(request):
            return RedirectResponse("/login", status_code=303)
        content = await resume.read()
        state["last_upload"] = resume.filename or ""
        state["last_fields"] = {
            "full_name": full_name,
            "email": email,
            "phone": phone,
            "bytes": len(content),
        }
        return CONFIRM_HTML.format(
            filename=resume.filename or "resume.docx",
            name=full_name,
            email=email,
        )

    @app.get("/state")
    def get_state():
        return state

    @app.get("/health")
    def health():
        return {"ok": True}

    return app
