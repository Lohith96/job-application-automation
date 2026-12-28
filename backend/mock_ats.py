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

APPLY_HTML = """
<!doctype html>
<html><head><title>Apply</title></head>
<body>
  <h1>Apply for Senior Cloud Engineer</h1>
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
  <a href="/company-apply">Apply now</a>
</body></html>
"""

COMPANY_APPLY_HTML = """
<!doctype html>
<html><head><title>Company apply</title></head>
<body>
  <h1>Apply for Senior Cloud Engineer</h1>
  <form id="apply-form" method="post" action="/company-apply" enctype="multipart/form-data">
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
    state = {"last_upload": "", "last_fields": {}, "continue_clicked": False, "company_opened": False}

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

    @app.get("/offsite-job", response_class=HTMLResponse)
    def offsite_job():
        return OFFSITE_JOB_HTML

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
