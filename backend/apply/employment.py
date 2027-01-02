"""Employer-scoped Workday experience entries from the application résumé."""
import calendar
import re
from dataclasses import dataclass
from datetime import date

from playwright.sync_api import Error as BrowserError

_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}"
_HEADER = re.compile(
    rf"^([^|]+)\|([^|]+?)({_MONTH})\s*(?:[-–—]|to)\s*({_MONTH}|present|current)$", re.I
)


@dataclass
class Job:
    company: str
    title: str
    start: str
    end: str
    description: str = ""


def _date(text):
    if text.lower() in {"present", "current"}:
        return ""
    return f"{list(calendar.month_abbr).index(text[:3].title()):02d}/{text[-4:]}"


def jobs_from_resume(text: str) -> list[Job]:
    jobs = []
    active = False
    for raw in text.splitlines():
        line = raw.strip()
        if not active:
            active = bool(re.fullmatch(r"(?:(?:professional|work|employment) )?(?:experience|history):?", line, re.I))
            continue
        if re.fullmatch(r"(?:education.*|(?:technical )?skills|certifications.*|projects|references):?", line, re.I):
            break
        if not line or re.match(r"^client\b(?:\s*\d+)?\s*[:|–-]", line, re.I):
            continue
        match = _HEADER.fullmatch(line)
        if match:
            company, title, start, end = (part.strip() for part in match.groups())
            if not company or not title:
                return []
            jobs.append(Job(company, title, _date(start), _date(end)))
        elif "|" in line or re.search(rf"{_MONTH}\s*[-–—]", line, re.I):
            return []  # Never merge an unrecognized employer into the previous one.
        elif jobs:
            jobs[-1].description = (jobs[-1].description + "\n" + line).strip()
    return jobs


def latest_title(parsed) -> str:
    """The newest job title, however the job's heading is laid out. Empty when no line clearly holds one."""
    jobs = jobs_from_resume(parsed.full_text)
    newest = next((job for job in jobs if not job.end), jobs[0] if jobs else None)
    if newest:
        return newest.title
    from ..ai.privacy import JOB_TITLE
    from ..resume_docx import section_of

    section, seen = "", 0
    for item in parsed.paragraphs:
        text = str(item.get("text") or "").strip()
        if item.get("kind") == "heading":
            section = section_of(text)
            continue
        if section != "experience" or not text:
            continue
        seen += 1
        if item.get("kind") == "bullet" or seen > 3:
            break
        text = re.sub(r"\(?(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s*|\d{1,2}/)?(?:19|20)\d{2}\b.*$", "", text)
        for part in re.split(r"\s*[|,•·–—]\s*|\s+-\s+|\s{2,}|\s+at\s+", text):
            if 1 <= len(part.split()) <= 6 and JOB_TITLE.search(part.strip()):
                return part.strip()
    return ""


_SECTION = ':is([data-automation-id="workExperienceSection"], [data-agent-job-section]):visible'
_ROW = '[data-agent-employment]:visible'


def _rows(page):
    # Find the smallest container holding this job's title and company.
    page.evaluate(r"""() => {
        for (const heading of document.querySelectorAll('h2,h3,h4,[role=heading]')) {
            if (heading.innerText.trim() !== 'Work Experience') continue;
            for (let el=heading.parentElement; el && !el.matches('[data-automation-id=applyFlowMyExpPage],body'); el=el.parentElement) {
                if (el.querySelectorAll('[data-automation-id=add-button]').length === 1) {
                    el.setAttribute('data-agent-job-section','true');
                    break;
                }
            }
        }
        const names = {'job title':'jobTitle', 'company':'company', 'role description':'roleDescription',
                       'i currently work here':'currentlyWorkHere'};
        for (const label of document.querySelectorAll('label')) {
            const key = names[label.innerText.replace(/\*/g,'').trim().toLowerCase()];
            if (key && label.control) label.control.setAttribute('data-agent-job-field', key);
        }
        document.querySelectorAll('[data-agent-employment]').forEach(e=>e.removeAttribute('data-agent-employment'));
        const titles = '[data-agent-job-field="jobTitle"], input[data-automation-id="jobTitle"], [data-automation-id="formField-jobTitle"] input';
        const companies = '[data-agent-job-field="company"], input[data-automation-id="company"], [data-automation-id="formField-company"] input';
        for (const title of document.querySelectorAll(titles)) {
            if (!title.getClientRects().length) continue;
            for (let el=title.parentElement; el && el!==document.body; el=el.parentElement) {
                if (el.querySelectorAll(titles).length !== 1) break;
                if (el.querySelectorAll(companies).length !== 1) continue;
                if (el.matches('[data-automation-id^="workExperience-"], [data-automation-id="workExperience"]')
                    || el.querySelector('textarea, [data-automation-id="dateInputWrapper"]')) {
                    const parent = el.parentElement;
                    if (parent.querySelectorAll(titles).length === 1 && [...parent.querySelectorAll('button')].some(b => b.innerText.trim() === 'Delete'))
                        el = parent;
                    el.setAttribute('data-agent-employment','true');
                    break;
                }
            }
        }
    }""")
    return page.locator(_ROW)


def _control(row, name):
    return row.locator(f'[data-agent-job-field="{name}"], input[data-automation-id="{name}"], textarea[data-automation-id="{name}"], '
                       f'[data-automation-id="formField-{name}"] :is(input,textarea)')


def _sync(row, job, write):
    def set_text(control, value):
        if ' '.join(control.input_value().split()).casefold() != ' '.join(value.split()).casefold():
            if not write:
                raise ValueError
            control.fill(value, timeout=2000)
            control.blur(timeout=2000)

    for name, value in [('company', job.company), ('jobTitle', job.title), ('roleDescription', job.description)]:
        control = _control(row, name)
        if name == 'roleDescription' and not control.count():
            control = row.locator('textarea')
            if not control.count():
                continue
        if control.count() != 1 or not value:
            raise ValueError
        set_text(control, value)
    current = row.locator('[data-agent-job-field="currentlyWorkHere"], input[type=checkbox][data-automation-id="currentlyWorkHere"], '
                          '[data-automation-id="formField-currentlyWorkHere"] input[type=checkbox]')
    if current.count() and current.is_checked() != (not job.end):
        if not write:
            raise ValueError
        current.set_checked(not job.end, timeout=2000)
    dates = row.locator('[data-automation-id="dateInputWrapper"]:visible')
    if dates.count():
        if not job.end and not current.count() and dates.count() > 1:
            raise ValueError
        for index, date in enumerate([job.start, job.end]):
            if date:
                if index >= dates.count():
                    raise ValueError
                for part, value in zip(('Month', 'Year'), date.split('/')):
                    control = dates.nth(index).locator(f'[data-automation-id="dateSection{part}-input"]')
                    if part == "Month" and control.input_value(timeout=1500).strip().zfill(2) == value:
                        continue
                    set_text(control, value)


def _remove_duplicate(page, rows, jobs):
    """Remove only identical copies of a unique résumé job in the draft."""
    count = rows.count()
    seen = set()
    for index in range(count):
        row = rows.nth(index)
        company = _control(row, "company").input_value(timeout=1500).strip().casefold()
        if not company or sum(job.company.casefold() == company for job in jobs) != 1:
            continue
        values = row.evaluate("""el => JSON.stringify([...el.querySelectorAll(
            'input:not([type=hidden]),textarea,select,[contenteditable=true],button[aria-haspopup=listbox]'
        )].map(e => [e.type, e.value ?? e.innerText, e.checked]))""")
        if values not in seen:
            seen.add(values)
            continue
        delete = row.get_by_role("button", name=re.compile(r"^Delete(?: Work Experience(?: \d+)?)?$", re.I))
        if delete.count() != 1 or delete.get_attribute("type") == "submit":
            return False
        delete.click(timeout=2000)
        for _ in range(20):
            page.wait_for_timeout(100)
            if rows.count() != count:
                return _rows(page).count() == count - 1
        return False
    return False


def reconcile(page, jobs: list[Job]) -> str:
    """Return a review reason if Workday cannot represent this history reliably."""
    try:
        rows = _rows(page)
        section = page.locator(_SECTION)
        if not rows.count() and not section.count():
            if page.get_by_text(re.compile(r"^Work Experience(?: \d+)?$", re.I)).count() and page.locator('[data-agent-job-field="jobTitle"]:visible').count():
                return "Check Work Experience. I couldn't separate the employer rows."
            return ""
        if not jobs:
            return "Check Work Experience. I couldn't identify dated employer headings in the résumé."
        while rows.count() > len(jobs):
            if not _remove_duplicate(page, rows, jobs):
                return "Workday has extra work entries with distinct or unverifiable details. Check them before continuing."
            rows = _rows(page)
        while rows.count() < len(jobs):
            count = rows.count()
            add = section.get_by_role('button', name=re.compile(r'^Add(?: Another| Work Experience)?$', re.I))
            if add.count() != 1:
                return "Check Work Experience. Workday has fewer rows than résumé employers."
            add.click(timeout=2000)
            for _ in range(80):
                page.wait_for_timeout(100)
                rows = _rows(page)
                if rows.count() != count:
                    break
            if rows.count() != count + 1:
                return "Check Work Experience. Workday did not add one employer row."
        # Preserve the portal's order when known employers already occupy rows.
        remaining = list(jobs)
        assigned = {}
        for i in range(rows.count()):
            company = _control(rows.nth(i), 'company').input_value(timeout=2000).strip().casefold()
            matches = [job for job in remaining if job.company.casefold() == company]
            if company and not matches and not re.match(r"^client(?:\s*\d+)?(?:$|[ |:-])", company):
                return "Check Work Experience. A saved employer doesn't match the résumé."
            if len(matches) == 1:
                assigned[i] = matches[0]
                remaining.remove(matches[0])
        ordered = [assigned[i] if i in assigned else remaining.pop(0) for i in range(len(jobs))]
        for write in (True, False):
            rows = _rows(page)
            if rows.count() != len(ordered):
                raise ValueError
            for i, job in enumerate(ordered):
                _sync(rows.nth(i), job, write)
            if write:
                page.wait_for_timeout(250)
        return ""
    except (BrowserError, ValueError):
        return "Check Work Experience. Workday didn't retain the résumé employer, title, description or dates."


@dataclass
class School:
    name: str
    start: str
    end: str
    gpa: str = ""
    degree: str = ""
    field: str = ""
    start_month: str = ""
    end_month: str = ""


_MONTHS = {name[:3]: name for name in ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")}


def school_answers(labels, schools: list[School]) -> dict[str, str]:
    """Answers for one plain School / Degree / Discipline block, from the newest school on the resume."""
    wanted = {"School", "Degree", "Discipline", "Field of Study", "Start date month", "Start date year", "End date month", "End date year"}
    present = [label for label in labels if label in wanted]
    if not schools or not {"School", "Degree"} <= set(present) or len(present) != len(set(present)):
        return {}
    newest = max(schools, key=lambda school: school.end)
    values = {"School": newest.name, "Degree": newest.degree, "Discipline": newest.field, "Field of Study": newest.field, "Start date month": newest.start_month,
              "Start date year": newest.start, "End date month": newest.end_month, "End date year": newest.end}
    return {label: values[label] for label in present if values[label]}


def finished(schools: list[School]) -> bool:
    """Every school on the resume ended in an earlier year."""
    return bool(schools) and all(re.fullmatch(r"\d{4}", school.end) and int(school.end) < date.today().year for school in schools)


def degree_option(degree: str, options) -> str:
    """The listed level a degree belongs to: “B.Tech” is “Bachelors”, never “Executive Masters”."""
    text = str(degree or "").strip().lower()
    for level, pattern in (("doctor|ph\\.?d", r"ph\.?\s?d|doctor"), ("master", r"master|m\.?\s?(?:s|sc|tech|eng|e|a)\b"),
                           ("bachelor", r"bachelor|b\.?\s?(?:s|sc|tech|eng|e|a)\b"), ("associate", r"associate")):
        if re.match(pattern, text):
            hits = [o for o in options if re.match(rf"(?:{level})", str(o).strip().lower())]
            return hits[0] if len(hits) == 1 else ""
    return ""


def shown_school(name: str, schools: list[School]) -> School | None:
    """The school on the resume that a page already names."""
    words = lambda text: set(re.findall(r"[a-z]{3,}", str(text).lower())) - {"the", "and", "university", "college", "institute", "school", "engineering", "state", "technology"}
    hits = [school for school in schools if words(name) and words(name) & words(school.name)]
    return hits[0] if len(hits) == 1 else None


def schools_from_resume(text: str) -> list[School]:
    """“Master’s in X, Some University, Tempe (GPA 4.0/4) Aug 2021 – May 2023” → school, years and grade."""
    found, active = [], False
    for raw in text.splitlines():
        line = raw.strip()
        if re.fullmatch(r"education(?: .*)?:?", line, re.I):
            active = True
            continue
        if active and re.fullmatch(r"(?:(?:technical )?skills|certifications.*|projects|references|(?:work |professional )?experience):?", line, re.I):
            break
        years = re.findall(r"\b(?:19|20)\d\d\b", line)
        if not active or not years:
            continue
        name = next((part.strip() for part in re.split(r"[,|]|\(", line) if re.search(r"universi|college|institut|school|academy", part, re.I)), "")
        name = re.split(rf"\s*{_MONTH}", name, flags=re.I)[0].strip()
        gpa = re.search(r"GPA:?\s*(\d(?:\.\d+)?)", line, re.I)
        if name:
            studied = re.match(r"\s*([^,|]+?)\s+in\s+([^,|(]+)", line)
            months = [_MONTHS[part[:3].title()] for part in re.findall(_MONTH, line, re.I)]
            found.append(School(name, years[0] if len(years) > 1 else "", years[-1], gpa[1] if gpa else "",
                                studied[1] if studied else "", studied[2].strip() if studied else "",
                                months[0] if len(months) > 1 else "", months[-1] if months else ""))
    return found


def fill_school(page, schools: list[School]) -> None:
    """Complete the first education row with the newest school. What is already there stays."""
    section = page.locator('[role=group][aria-labelledby="Education-section"]:visible')
    if section.count() != 1 or not schools:
        return
    newest = max(schools, key=lambda school: school.end)
    def put(box, value):
        if value and box.count() == 1 and not box.input_value(timeout=1500).strip():
            box.fill(value, timeout=2000)
            box.blur(timeout=2000)
    try:
        names = section.locator('[data-automation-id="formField-schoolName"] input[type=text], input[name=schoolName]')
        if names.count() != 1 or names.input_value(timeout=1500).strip():
            return  # Several schools, a school list, or already answered.
        put(names, newest.name)
        put(section.locator('[data-automation-id="formField-gradeAverage"] input, input[name=gradeAverage]').first, newest.gpa)
        years = section.locator('[data-automation-id="dateSectionYear-input"]')
        if years.count() == 2:
            put(years.nth(0), newest.start)
            put(years.nth(1), newest.end)
    except BrowserError:
        return
