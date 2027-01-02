"""Record a job the user handled outside the app, from a link and plain words.

Only the public job page is read, from this computer. Nothing here goes to the AI.
"""
import hashlib
import html
import ipaddress
import json
import re
import socket
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup

from .db import get_job, list_jobs, log_apply_event, update_job, upsert_job, utcnow
from .paths import DATA_DIR

LINK = re.compile(r"https?://[^\s<>\"'“”]+", re.I)
NEGATED = re.compile(r"\b(?:don['’]?t|do not|did not|didn['’]?t|have not|haven['’]?t|not|never|yet to)\b", re.I)
APPLIED = re.compile(r"\b(?:i|i['’]?ve|we|already|have|just)\b[^.?!]{0,30}\b(?:applied|submitted|sent (?:my |the |an )?(?:application|resume|cv))\b|\bapplied\b[^.?!]{0,40}\b(?:manually|myself|already|by hand|directly)\b"
                     r"|\bmark\b[^.?!]{0,30}\b(?:applied|submitted)\b", re.I)
TRACKS = re.compile(r"\b(?:add|track|save|put|update|log|record|include|keep)\b", re.I)
# Without a link the words must clearly be about the open job, not about an answer or a change.
OPEN_JOB = re.compile(
    r"\b(?:applied|submitted)\b (?:already |manually |myself )*(?:to |for )?(?:this|that|it)(?: (?:job|role|position|one|application|posting))?(?: (?:already|manually|myself|by hand|directly|on (?:their|the) (?:site|website)|aswell|as well|too|before|today|yesterday))*[ .!,]*(?:$|and\b|so\b|but\b|please\b|update\b|mark\b)"
    r"|\bapplied (?:already|manually|myself|by hand|directly)\b|\balready applied[ .!]*$|\bmark (?:this|it|that)(?: \w+)? as (?:applied|submitted)\b", re.I)
TRACKING = re.compile(r"^(?:utm_|gh_src|gclid|fbclid|source$|src$|ref$|refid$|trk|trackingid|lever-)", re.I)


def wants_tracking(message):
    """A link with words such as “I applied to this” or “add this to my list”. Questions are left alone."""
    words = LINK.sub(" ", message)
    if NEGATED.search(words) and not re.search(r"\b(?:don['’]?t|do not) (?:apply|forget)\b", words, re.I) or words.rstrip().endswith("?"):
        return ""
    if APPLIED.search(words):
        return "applied" if LINK.search(message) or OPEN_JOB.search(words) else ""
    return "new" if LINK.search(message) and TRACKS.search(words) else ""


def clean_link(url):
    parts = urlsplit(url.strip().rstrip(".,;:!?)]}"))
    linkedin = re.search(r"linkedin\.com/jobs/.*?(\d{8,})", url)
    if linkedin:
        return f"https://www.linkedin.com/jobs/view/{linkedin[1]}"
    query = urlencode([(key, value) for key, value in parse_qsl(parts.query) if not TRACKING.search(key)])
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}" + (f"?{query}" if query else "")


def same_job(url):
    """A job already on the list with this link or the employer's own job number."""
    wanted, number = clean_link(url), re.search(r"_((?:JR|R|REQ)-?\d{3,}[\w-]*)$", urlsplit(clean_link(url)).path, re.I)
    for job in list_jobs():
        links = [clean_link(link) for link in (job["job_url"], job["url"], job["linkedin_url"]) if link]
        if wanted in links:
            return job
        if number and any(urlsplit(link).netloc == urlsplit(wanted).netloc and link.casefold().endswith("_" + number[1].casefold()) for link in links):
            return job
    return None


def _public_only(request):
    """Only web pages anyone can open. Never something on this computer or the home network."""
    for entry in socket.getaddrinfo(request.url.host, None):
        if not ipaddress.ip_address(entry[4][0].split("%")[0]).is_global:
            raise httpx.RequestError("not a public page", request=request)


def _get(url, **headers):
    with httpx.Client(timeout=12, follow_redirects=True, event_hooks={"request": [_public_only]}, headers={"User-Agent": "Mozilla/5.0", **headers}) as client:
        reply = client.get(url)
        reply.raise_for_status()
        return reply


def _plain(text):
    return re.sub(r"\s+", " ", html.unescape(html.unescape(str(text or "")))).strip()


def _workday(url):
    parts = urlsplit(url)
    path = re.fullmatch(r"(?:/[a-z]{2}-[A-Z]{2})?/([^/]+)/(?:details|job)/(.+)", parts.path)
    if not path or "myworkday" not in parts.netloc:
        return {}
    data = _get(f"https://{parts.netloc}/wday/cxs/{parts.netloc.split('.')[0]}/{path[1]}/job/{path[2]}", Accept="application/json").json()
    job = data.get("jobPostingInfo") or {}
    return {"role": _plain(job.get("title")), "company": _plain((data.get("hiringOrganization") or {}).get("name")) or path[1].replace("-", " "),
            "location": _plain(job.get("location")), "jd_snapshot": BeautifulSoup(job.get("jobDescription") or "", "html.parser").get_text("\n", strip=True)}


def _page(url):
    soup = BeautifulSoup(_get(url).text, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            found = json.loads(script.string or "")
        except ValueError:
            continue
        rows = found if isinstance(found, list) else found.get("@graph", [found]) if isinstance(found, dict) else []
        for row in rows:
            if isinstance(row, dict) and row.get("@type") == "JobPosting":
                firm, place = row.get("hiringOrganization"), row.get("jobLocation")
                place = place[0] if isinstance(place, list) and place else place
                address = place.get("address") if isinstance(place, dict) else {}
                address = address if isinstance(address, dict) else {}
                return {"role": _plain(row.get("title")), "company": _plain(firm.get("name") if isinstance(firm, dict) else firm),
                        "location": ", ".join(_plain(address[key]) for key in ("addressLocality", "addressRegion") if isinstance(address.get(key), str) and address[key]),
                        "jd_snapshot": BeautifulSoup(_plain(row.get("description")), "html.parser").get_text("\n", strip=True)}
    title = soup.find("meta", property="og:title")
    firm = soup.find("meta", property="og:site_name")
    return {"role": _plain(title.get("content")) if title else "", "company": _plain(firm.get("content")) if firm else ""}


def _from_link(url):
    """What the link itself says, for pages that can't be read."""
    parts = urlsplit(url)
    words = [unquote(part) for part in parts.path.split("/") if part]
    slug = next((part for part in reversed(words) if len(re.findall(r"[A-Za-z]{3,}", part)) >= 2), "")
    role = re.sub(r"[-_ ]+", " ", re.sub(r"_(?:JR|R|REQ)?-?\d.*$", "", slug, flags=re.I)).strip()
    host = parts.netloc.split(":")[0].removeprefix("www.").split(".")
    shared = re.search(r"greenhouse|lever\.co|ashbyhq|smartrecruiters|workable", parts.netloc) and words
    return {"role": role.title() if role.islower() else role, "company": (words[0] if shared else host[0] if "myworkday" in parts.netloc or len(host) < 3 else host[-2]).replace("-", " ").title()}


def describe(url):
    """Role, company and description from the public page, or else from the link. Second value: was the page read?"""
    guess = _from_link(url)
    for read in (_workday, _page):
        try:
            found = {key: value for key, value in read(url).items() if value}
        except (httpx.HTTPError, ValueError, OSError, AttributeError, KeyError):
            continue
        if found.get("role"):
            return {**guess, **found}, True
    return guess, False


def default_resume():
    chosen = DATA_DIR / "current_resume.txt"
    return chosen.read_text(encoding="utf-8").strip() if chosen.exists() else ""


def track(message, status, current=""):
    """Add or update the job on the list. Returns a plain sentence."""
    words, link = LINK.sub(" ", message), LINK.search(message)
    job = same_job(link[0]) if link else get_job(current) if current else None
    if not link and job is None:
        return "Paste the job's link and I will add it to your Tracker as applied."
    read = True
    if job is None:
        url = clean_link(link[0])
        about, read = describe(url)
        linkedin = url.rsplit("/", 1)[1] if "linkedin.com/jobs/view/" in url else ""
        job = upsert_job({**about, "job_id": linkedin or "own-" + hashlib.sha256(url.encode()).hexdigest()[:12], "url": url, "job_url": url, "status": "new"})
        added = True
    else:
        added = False
    name = " at ".join(part for part in (job["role"] or "this job", job["company"]) if part)
    guessed = "" if read else " I couldn't read the job page, so the title and company come from the link. Please check them."
    if status == "new":
        return (f"Added {name} to your list.{guessed}" if added else f"{name} is already on your list ({job['status'].replace('_', ' ')}).")
    if job["status"] == "applied":
        return f"{name} is already marked as applied."
    notes = ["Applied by you outside the app"]
    if re.search(r"\b(?:recruiter|recuriter|recruter|recruitor|headhunter|agency)\b", words, re.I):
        notes.append("came from a recruiter")
    elif re.search(r"\b(?:referral|referred|refered)\b", words, re.I):
        notes.append("came from a referral")
    fields = {"status": "applied", "confirmation_notes": " · ".join(notes) + f" · {utcnow()[:10]}"}
    resume = ""
    if re.search(r"\b(?:default|defaul\w?|base|original|main|normal|usual|same)\b[^.?!]{0,15}\b(?:resume|résumé|cv)\b", words, re.I) and (resume := default_resume()):
        fields["saved_resume_path"] = resume
    update_job(job["job_id"], **fields)
    log_apply_event(job["job_id"], "applied_by_user", "")
    extra = (", with your default resume" if resume else "") + (", from a recruiter" if "recruiter" in " ".join(notes) else ", from a referral" if "referral" in " ".join(notes) else "")
    return f"{'Added' if added else 'Updated'} {name}: marked as applied{extra}.{guessed}"
