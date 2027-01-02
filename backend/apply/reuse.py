"""Recognise a question the user already answered under different wording.

Only the user's own saved answer is ever reused. Anything that could change the meaning, such as a number,
a negative, another country, another skill or a qualifier, keeps two questions apart.
"""
import re

from .answers import normalize_question
from .easy_apply import choose_option
from .questions import agreement, named_by_options, personal_choice

_FILLER = set("""a an the is are am be been do does did you your yours i my we our us it this that these those of to for in on at by with and or
as if so what which who how many much please can could will would shall may have has had currently current status select choose enter provide
indicate describe tell state following below option one any best describes identify most yourself question answer required optional work
professional total overall hands using use level expected""".split())
_NEGATIVE = re.compile(r"\b(?:not|no|never|without|unless|except|cannot|unable|ineligible|other than)\b|n't\b")
_QUALIFIER = re.compile(r"\b(any employer|current employer|c2c|corp|citizens?|green card|permanent resident|clearance|hourly|hour|weekly|weeks?"
                        r"|days?|months?|monthly|annual|bonus|total compensation|current|previous|last|minimum|maximum)\b")
_COUNTRIES = {"us": r"united states(?: of america)?|\bu\.?s\.?a?\b\.?", "canada": r"\bcanada\b", "uk": r"united kingdom|\bu\.?k\.?\b",
              "india": r"\bindia\b", "australia": r"\baustralia\b", "germany": r"\bgermany\b", "ireland": r"\bireland\b", "eu": r"european union|\beu\b"}
_COUNTRIES_US = re.compile(r"(?:the )?(?:united states(?: of america)?|u\.?s\.?a?\.?)", re.I)
# True for one employer or office only, so an old answer may be wrong here.
_EMPLOYER = re.compile(
    r"\b(?:hear(?:d)? about|why (?:are|do|would)|cover letter|previously (?:been )?(?:employed|worked)|ever (?:been )?(?:employed|worked)"
    r"|(?:worked|employed) (?:in|by|at|for)|relatives?|family member|referred|this (?:role|job|position)|hybrid|in[- ]office|on[- ]?site|hq"
    r"|headquarters|located|based in|signature|top choice)\b")
_DECLINE = re.compile(r"\b(?:decline|prefer not|(?:do not|don't) (?:wish|want)|choose not|rather not)\b")
_SAME = {"male": "man", "man": "male", "female": "woman", "woman": "female"}


def same_word(one, other):
    return _SAME.get(str(one).strip().lower()) == str(other).strip().lower()


def _text(question):
    return normalize_question(question).replace("’", "'")


def topic(question):
    text = _text(question)
    if re.search(r"\bsponsor", text):
        return "sponsorship"
    if re.search(r"\b(?:authori[sz]ed|eligible|legally (?:able|allowed)|right|permitted) to work\b", text):
        return "authorized"
    if re.search(r"\bwork authori[sz]ation\b", text):
        return "authorization status"
    if re.search(r"\b(?:date|signature|name)\b", text) and not official_form(question):
        return ""
    if re.search(r"\btransgender|sexual orientation|pronouns?\b", text):
        return "other identity"
    if re.search(r"\bveteran|military service\b", text):
        return "veteran"
    if re.search(r"\bdisabilit(?:y|ies)\b|\bdisabled\b", text):
        return "accommodation" if "accommodat" in text else "disability"
    if re.search(r"\b(?:are|do) you\b.*\b(?:hispanic|latin[ox@])", text) or re.fullmatch(r"\W*hispanic\W*(?:(?:or|and)\W*)?(?:latin[oaxe@/]+)?(?: (?:ethnicity|origin|status))?\W*", text):
        return "hispanic"
    if re.search(r"\b(?:race|racial|ethnicity|ethnic)\b", text):
        return "race"
    if re.search(r"\b(?:gender|sex)\b", text):
        return "gender"
    if re.search(r"\b(?:salary|compensation|pay) (?:expectations?|requirements?|range)|(?:expected|desired) (?:base |annual )?(?:salary|compensation|pay)\b", text):
        return "salary"
    if re.search(r"\bnotice period\b", text):
        return "notice"
    if re.search(r"\byears?\b.*\bexperience\b|\bexperience\b.*\byears?\b", text):
        return "experience"
    return ""


def core(question):
    """The question itself, when a sponsorship or work permit question is followed by its own explanation."""
    asked = question = str(question or "")
    if topic(question) in {"sponsorship", "authorized"}:  # “(for example, H-1B)” is not part of what is asked.
        question = re.sub(r"\s*\((?:e\.?g\.?|i\.?e\.?|such as|for example|including)\b[^)?]*\)", "", question, flags=re.I)
    head, mark, tail = question.partition("?")
    if not mark or not tail.strip() or topic(head) not in {"sponsorship", "authorized"}:
        return question
    if re.search(r"\b(?:answer|select|choose|check|enter|mark)\W{1,3}(?:yes|no)\b|\bunless\b|\bexcept\b|\?", tail.lower()):
        return asked  # The explanation says how to answer, or asks something more.
    return head.strip() + "?"


def _words(question):
    text = re.sub(r"\([^)]*\)", " ", _text(question))
    words = re.findall(r"[a-z0-9+#.]*[a-z0-9+#]", text)
    return {word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word for word in words if word not in _FILLER}


def _countries(text):
    return {name for name, pattern in _COUNTRIES.items() if re.search(pattern, text)} or {"us"}


def official_form(question):
    """The government's self-identification page. Its pages of “not” and “or” around the question change nothing."""
    return len(str(question)) > 200 and bool(re.search(r"substantially limits|protected veterans?\b|paperwork reduction act|self-identif", _text(question)))


def _place_of_work(text):
    """“In the country associated with the location(s) listed on this job posting” says no more than “in the country of this job”."""
    return re.sub(r"\b(?:in|for) the country (?:(?:where|in which|associated with|of)\b[^?.,;]*\b(?:this|the) (?:role|job|position)(?:'s)?(?: posting)?(?: (?:is|will be))?(?: (?:based|located|listed))?)", "in the country of hire", text)


def reusable(question):
    """False when an answer only holds for the exact question it was given to."""
    text = _place_of_work(_text(question)) if topic(question) in {"sponsorship", "authorized"} else _text(question)
    return bool(text) and not agreement(question) and not _EMPLOYER.search(text)


def compatible(new, old, answer=""):
    """No detail in either question that would let the same answer mean something else."""
    a, b = _text(new), _text(old)
    if topic(new) == topic(old) in {"veteran", "disability"} and official_form(new):
        return True
    if not reusable(new) or not reusable(old) or topic(new) != topic(old):
        return False
    if bool(_NEGATIVE.search(a)) != bool(_NEGATIVE.search(b)) or _countries(a) != _countries(b):
        return False
    if set(re.findall(r"\d+", a)) != set(re.findall(r"\d+", b)) or set(_QUALIFIER.findall(a)) != set(_QUALIFIER.findall(b)):
        return False
    if topic(new) == "sponsorship" and ("future" in a) != ("future" in b):
        # "No, now or in the future" also answers "now". Nothing else carries over.
        return "future" in b and str(answer).strip().lower().startswith("no")
    if topic(new) == "experience" or personal_choice(new) or personal_choice(old):
        return _words(new) == _words(old)
    return True


def same_question(new, old, answer=""):
    """Certain without asking the AI: a known topic, or the same meaningful words."""
    if not compatible(new, old, answer):
        return False
    words = _words(new)
    return topic(new) not in {"", "other identity", "accommodation"} or (bool(words) and words == _words(old))


def stance(answer):
    """yes, no or declined, for a veteran or disability answer however it is phrased."""
    if re.match(r"\s*i (?:do|did) not (?:fall|belong|fit) (?:in|into|to|within|under)\b", str(answer or ""), re.I):
        return "no"
    text = str(answer or "").strip().lower().replace("’", "'")
    if _DECLINE.search(text) or re.search(r"\bnot to (?:answer|disclose|say|identify|self)|(?:do not|don't) (?:wish|want|care)", text):
        return "declined"
    if re.match(r"no\b", text) or re.search(r"\b(?:i am|i'm|am) not\b|\bnot an? (?:\w+ )?veteran|(?:do not|don't) have|\bnon-?veteran|no (?:military|disability)|never served", text):
        return "no"
    if re.match(r"yes\b", text) or re.search(r"\bi (?:am|have|identify)\b|^(?:protected |disabled )?veteran\b", text):
        return "yes"
    return ""


def same_answer(topic_name, first, second):
    if first.strip().casefold() == second.strip().casefold() or fit(first, [second]) or fit(second, [first]):
        return True
    return topic_name in {"veteran", "disability"} and bool(stance(first)) and stance(first) == stance(second)


def disagreeing(question, answer, saved):
    """Older saved answers about the same personal fact that say something else."""
    name = topic(question)
    if name not in {"veteran", "disability", "race", "gender", "hispanic"}:
        return []
    return [old for old, value in saved.items() if topic(old) == name and compatible(question, old) and not same_answer(name, str(value), str(answer))]


_UNCLEAR = re.compile(r"\bor\b.*\b(?:not (?:like|wish|want)|prefer not|rather not|decline)\b", re.I)


def clearer(question, answer, saved):
    """The user's plain answer to the same question, when the one at hand also says “or I would rather not say”."""
    if not _UNCLEAR.search(str(answer)) or topic(question) not in {"veteran", "disability"}:
        return ""
    match = saved_match(question, saved)
    return match[1] if match and not _UNCLEAR.search(match[1]) and same_answer(topic(question), match[1], answer) else ""


def saved_match(question, saved):
    """The answer to an equivalent saved question. Nothing when saved answers disagree."""
    question = core(question)
    found = [(old, answer.strip()) for old, answer in saved.items() if re.search(r"\w", answer) and same_question(question, old, answer)]  # A lone “-” is not an answer.
    # A clear answer comes before “no, or I would rather not say”. Then, “Veteran status” is a plainer source than a page of survey text.
    found.sort(key=lambda pair: (bool(_UNCLEAR.search(pair[1])), len(pair[0])))
    agree = all(same_answer(topic(question), answer, found[0][1]) for _, answer in found)
    return found[0] if found and agree else None


_OTHER_COMPANY = re.compile(r"\b(?:(?:contractor|contingent|vendor|client|customer|subsidiar|affiliat|relative|famil|spouse|friend|refer|competitor|clearance)\w*)\b")


def plain_fact(question, saved, company="", resume_text="", source=""):
    """A new question whose answer follows from facts already on file. Empty when it does not follow for certain."""
    text = _text(question)
    if topic(question) == "hispanic":
        groups = {bool(re.search(r"\bnot hispanic|\bnon-?hispanic", str(value).lower())) for key, value in saved.items()
                  if re.search(r"hispanic|latin[ox]", str(value).lower())}
        return "No" if groups == {True} else ""
    if re.fullmatch(r"(?:your )?(?:current |home )?location,? \(?city(?:,? (?:and |& )?state)?\)?|your (?:current |home )?location\W*", text):
        parts = [str(saved.get(key) or "").strip() for key in ("city", "state", "country")]
        return ", ".join(parts) if all(parts) else ""
    if (re.search(r"\b(?:country|countries)\b.*\b(?:citizen|citizenship|nationality)\b|^(?:your )?(?:citizenship|nationality)$|\b(?:citizenship|nationality)\b.*\bcountry\b", text)
            and not re.search(r"\bother than|any other|additional|dual|second|\bvalid passport|authori[sz]ed|\byes\b", text)):
        return str(saved.get("country of citizenship") or "")
    if source and re.search(r"\b(?:how|where) (?:did you (?:first )?(?:hear|learn|find out)|you (?:first )?(?:heard|learned|found out)) (?:about|of)\b", text):
        return source
    city, state, country = (str(saved.get(key) or "").strip() for key in ("city", "state", "country"))
    if city and state and country and re.match(r"(?:where (?:are you|do you) (?:currently |presently |physically )*(?:located|live|living|reside|residing|based)"
                                               r"|(?:your )?(?:current|present|physical) location)\b(?:\?|\W*$|\W*\(?\W*city\b)", text):
        return f"{city}, {state}, {country}"
    listed = re.match(r"(?:do|are) you (?:currently |presently |permanently )*(?:reside|live|living|located|residing|based) in (?:one|any) of (?:the following|these) states\b[^:]*:(.+)$", text)
    if listed and state and not re.search(r"\bexcept|other than|\bnot\b|\bwilling|\bable", listed[1]):
        from .prefill import _STATES

        code = lambda name: _STATES.get(name, name)
        names = {code(name) for part in re.split(r"[,;/]", listed[1]) if (name := re.sub(r"^(?:or|and) ", "", part.strip(" ?."))) }
        if names <= set(_STATES.values()) and code(state.lower()) in _STATES.values():
            return "Yes" if code(state.lower()) in names else "No"
    if resume_text and re.fullmatch(r"(?:your |name of )?(?:current|present) (?:company|employer)(?: name)?\??", text):
        from .employment import jobs_from_resume

        now = [job for job in jobs_from_resume(resume_text) if not job.end]
        return now[0].company if len(now) == 1 else ""
    given = {_text(key): str(value).strip().lower() for key, value in saved.items()}
    if re.search(r"^(?:do|are) you\b.*\b(?:member|part) of the (?:lesbian|lgb)\b", text) and not re.search(r"trans|queer|lgbt|\+|\bally\b|\bnot\b", text):
        said = {value for key, value in given.items() if re.fullmatch(r"(?:what is your )?sexual orientation\W*", key)}
        return "No" if said and said <= {"straight", "heterosexual", "heterosexual / straight", "straight / heterosexual", "heterosexual/straight"} else ""
    if re.fullmatch(r"are you (?:currently |presently |physically )*(?:located|living|residing|based) in the (?:united states|u\.?s\.?a?\.?)\W*", text) and country:
        return "Yes" if _COUNTRIES_US.fullmatch(country.strip()) else "No"
    if re.fullmatch(r"(?:will|do) you (?:need|require) relocation (?:assistance|support)(?: (?:to|for) [^?]*\b(?:role|job|position|location)\b[^?]*)?\W*", text):
        said = {re.match(r"yes|no|$", value)[0] if re.match(r"yes|no", value) else "" for key, value in given.items() if re.search(r"\b(?:need|require) relocation (?:assistance|support)", key)}
        return said.pop().capitalize() if len(said) == 1 else ""
    if re.fullmatch(r"(?:are you|would you be) (?:open|willing|able) to (?:relocation|relocating|relocate)(?: (?:if (?:the (?:role|job|position) )?(?:requires it|required|needed|necessary)|for (?:this|the) (?:role|job|position)))?\W*", text):
        known = {value for key, value in given.items() if re.fullmatch(r"are you (?:open|willing|able) to (?:relocation|relocating|relocate)\W*", key)}
        return known.pop().capitalize() if len(known) == 1 and known <= {"yes", "no"} else ""
    if re.fullmatch(r"(?:do you (?:currently )?(?:have|hold) an? (?:active |current )?(?:u\.?s\.? )?(?:government )?security clearance|(?:what|which) (?:level|type) of security clearance do you (?:currently )?(?:hold|have))\W*", text):
        # “No” to “have, or able to obtain” also says there is none now.
        none = [value for key, value in given.items() if "clearance" in key and re.match(r"do you (?:currently )?have\b", key)]
        return ("No security clearance" if re.match(r"what|which", text) else "No") if none and set(none) == {"no"} else ""
    if re.fullmatch(r"(?:(?:what is |what's )?(?:your |the )?(?:desired|earliest|preferred|available|possible|earliest (?:available|possible)|desired) start(?:ing)? date|when (?:can|could|are) you (?:able to |available to )?start(?: work(?:ing)?)?|earliest date you can start)\W*", text):
        dates = {str(value).strip() for key, value in saved.items() if re.match(r"what is (?:the|your) earliest (?:date you|(?:available |possible )?start)", _text(key))}
        return dates.pop() if len(dates) == 1 else ""
    if re.fullmatch(r"what (?:are|is) your (?:current )?(?:base )?salary (?:requirements?|expectations?)\W*", text):
        return next((str(value) for key, value in saved.items() if _text(key) in {"salary expectations", "salary expectation"}), "")
    place = re.fullmatch(r"are you (?:currently |presently )?(?:located|based|living|residing) in (?:the )?(?:greater )?([a-z .,/-]+?)(?: (?:metro )?area)?\??", text)
    home = [str(saved.get(key) or "").strip().lower() for key in ("city", "state", "country")]
    if place and all(home) and not any(part in place[1] for part in home) and not re.search(
            r"\b(?:or|and|us|u\.s\.?|usa|america|country|region|zone|time|[a-z]st|[a-z]t|coast|west|southwest|az)\b", place[1]):
        return "No"
    name = (re.findall(r"[a-z0-9]{3,}", str(company).lower()) or [""])[0]
    # “…or a subsidiary, including A, B and C”: the names are listed, so the resume can rule each of them out.
    named = re.search(r"\b(?:subsidiar|affiliat)\w*\b[^?]*?\b(?:including|such as)\b([^?]+)", text)
    listed_names = [part.strip(" .,") for part in re.split(r",|;|\band\b|\bor\b|\betc\b", named[1])] if named else []
    ruled_out = bool(named) and not any(len(part) > 2 and part in resume_text.lower() for part in listed_names)
    own = re.sub(r"\b(?:subsidiar|affiliat)\w*\b", " ", text) if ruled_out else text
    text = re.sub(r"\bfor (?:this|our) (?:organi[sz]ation|company|employer|firm)\b", f"for {name}", text) if name else text
    own = re.sub(r"\bfor (?:this|our) (?:organi[sz]ation|company|employer|firm)\b", f"for {name}", own) if name else own
    if (name and resume_text and re.search(rf"\b{re.escape(name)}", text) and not re.search(rf"\b{re.escape(name)}", resume_text.lower())
            and not _OTHER_COMPANY.search(own) and re.match(r"(?:are|have|were|do) you\b", text)
            and re.search(r"\b(?:current|former|previous|existing)(?:ly)? (?:\w+ ){0,2}(?:employee|employed|team member)|\bcurrently (?:work|employed)|\bever (?:been )?(?:worked|employed)|\bpreviously (?:been )?(?:worked|employed)", text)):
        return "No"
    return ""


def yes_or_no(question, answer, options):
    """“I am not a veteran” is “No” to “Are you a veteran?”. Only for a plain question with Yes and No to choose from."""
    picks = {str(option).strip().lower(): option for option in options}
    if topic(question) not in {"veteran", "disability"} or not {"yes", "no"} <= set(picks) or _NEGATIVE.search(_text(question)):
        return ""
    if not re.match(r"(?:do|are|have) you\b", _text(question)) or re.search(r"\b(?:protected|spouse|family|disabled veteran)\b", _text(question)):
        return ""
    said = stance(answer)
    return picks[said] if said in {"yes", "no"} else ""


def _amount_range(answer, options):
    """“160000” belongs in “150,000 to 170,000”. A number on the edge of two ranges is left to the user."""
    amount = re.fullmatch(r"\$?\s*([\d,]{5,})(?:\.0+)?(?:\s*(?:usd|dollars))?", str(answer).strip().lower())
    if not amount:
        return ""
    value, picks = int(amount[1].replace(",", "")), []
    for option in options:
        ends = [int(n.replace(",", "")) * (1000 if k else 1) for n, k in re.findall(r"(\d[\d,]*)\s*(k\b)?", option, re.I)]
        ends = [n for n in ends if n >= 1000]  # “8 - $200,000+” starts with the number of the choice.
        if len(ends) == 2 and re.search(r"\dk?\s*(?:to|-|–|—)\s*\$?\d", option, re.I) and ends[0] <= value <= ends[1]:
            picks.append(option)
        elif len(ends) == 1 and re.search(r"\band up\b|\+|or more|and above", option.lower()) and value >= ends[0]:
            picks.append(option)
    return picks[0] if len(picks) == 1 else ""


def fit(answer, options):
    """The listed option meaning the same as a saved answer, or ''."""
    options = [str(option).strip() for option in options if str(option).strip()]
    if options and (ranged := _amount_range(answer, options)):
        return ranged
    if options and re.fullmatch(r"\$?\s*\d[\d,]{4,}(?:\.\d+)?", str(answer).strip()) and str(answer).strip() not in options:
        return ""  # An amount that fits no single range is for the user, never for a near match.
    if not options or (chosen := choose_option(answer, options)):
        return chosen if options else answer
    if named_by_options(options) == "Race/Ethnicity":
        # “Asian (Not Hispanic or Latino)” and “Asian (United States of America)” are the same group.
        bare = lambda text: re.sub(r"\s*\([^)]*\)\s*$", "", str(text)).strip().lower()
        same = [option for option in options if bare(option) == bare(answer)]
        if len(same) == 1:
            return same[0]
    text = str(answer).strip().lower().replace("’", "'")
    if _DECLINE.search(text):
        picks = [option for option in options if _DECLINE.search(option.lower().replace("’", "'"))]
    elif named_by_options(options) in {"Veteran status", "Disability status"} and stance(text):
        picks = [option for option in options if stance(option) == stance(text)]
    elif text == "linkedin":
        picks = [option for option in options if "linkedin" in option.lower()] or [option for option in options if re.search(r"\b(?:online )?job (?:boards?|sites?)\b", option, re.I)]
    elif lead := re.match(r"(yes|no)\b", text):
        picks = [option for option in options if re.match(lead[1] + r"\b", option.lower())]
    elif text in _SAME:
        picks = [option for option in options if option.lower() == _SAME[text]]
    elif re.search(r"\bnot a (?:protected )?veteran|no military", text):
        picks = [option for option in options if re.search(r"\bnot a (?:protected )?veteran|no military", option.lower())]
    else:
        picks = []
    return picks[0] if len(picks) == 1 else ""
