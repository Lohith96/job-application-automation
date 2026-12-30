"""Recognise a question the user already answered under different wording.

Only the user's own saved answer is ever reused. Anything that could change the meaning, such as a number,
a negative, another country, another skill or a qualifier, keeps two questions apart.
"""
import re

from .answers import normalize_question
from .easy_apply import choose_option
from .questions import agreement, personal_choice

_FILLER = set("""a an the is are am be been do does did you your yours i my we our us it this that these those of to for in on at by with and or
as if so what which who how many much please can could will would shall may have has had currently current status select choose enter provide
indicate describe tell state following below option one any best describes identify most yourself question answer required optional work
professional total overall hands using use level expected""".split())
_NEGATIVE = re.compile(r"\b(?:not|no|never|without|unless|except|cannot|unable|ineligible|other than)\b|n't\b")
_QUALIFIER = re.compile(r"\b(any employer|current employer|c2c|corp|citizens?|green card|permanent resident|clearance|hourly|hour|weekly|weeks?"
                        r"|days?|months?|monthly|annual|bonus|total compensation|current|previous|last|minimum|maximum)\b")
_COUNTRIES = {"us": r"united states(?: of america)?|\bu\.?s\.?a?\b\.?", "canada": r"\bcanada\b", "uk": r"united kingdom|\bu\.?k\.?\b",
              "india": r"\bindia\b", "australia": r"\baustralia\b", "germany": r"\bgermany\b", "ireland": r"\bireland\b", "eu": r"european union|\beu\b"}
# True for one employer or office only, so an old answer may be wrong here.
_EMPLOYER = re.compile(
    r"\b(?:hear(?:d)? about|why (?:are|do|would)|cover letter|previously (?:been )?(?:employed|worked)|ever (?:been )?(?:employed|worked)"
    r"|(?:worked|employed) (?:in|by|at|for)|relatives?|family member|referred|this (?:role|job|position)|hybrid|in[- ]office|on[- ]?site|hq"
    r"|headquarters|located|based in|signature|top choice)\b")
_DECLINE = re.compile(r"\b(?:decline|prefer not|(?:do not|don't) (?:wish|want)|choose not|rather not)\b")
_SAME = {"male": "man", "man": "male", "female": "woman", "woman": "female"}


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
    if re.search(r"\b(?:date|signature|name)\b", text):
        return ""
    if re.search(r"\btransgender|sexual orientation|pronouns?\b", text):
        return "other identity"
    if re.search(r"\bveteran|military service\b", text):
        return "veteran"
    if re.search(r"\bdisabilit(?:y|ies)\b|\bdisabled\b", text):
        return "accommodation" if "accommodat" in text else "disability"
    if re.search(r"\b(?:are|do) you\b.*\b(?:hispanic|latin[ox@])", text):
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


def _words(question):
    text = re.sub(r"\([^)]*\)", " ", _text(question))
    words = re.findall(r"[a-z0-9+#.]*[a-z0-9+#]", text)
    return {word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word for word in words if word not in _FILLER}


def _countries(text):
    return {name for name, pattern in _COUNTRIES.items() if re.search(pattern, text)} or {"us"}


def reusable(question):
    """False when an answer only holds for the exact question it was given to."""
    text = _text(question)
    return bool(text) and not agreement(question) and not _EMPLOYER.search(text)


def compatible(new, old, answer=""):
    """No detail in either question that would let the same answer mean something else."""
    a, b = _text(new), _text(old)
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


def saved_match(question, saved):
    """The answer to an equivalent saved question. Nothing when saved answers disagree."""
    found = [(old, answer.strip()) for old, answer in saved.items() if answer.strip() and same_question(question, old, answer)]
    agree = all(answer.casefold() == found[0][1].casefold() or fit(answer, [found[0][1]]) or fit(found[0][1], [answer]) for _, answer in found)
    return found[0] if found and agree else None


def fit(answer, options):
    """The listed option meaning the same as a saved answer, or ''."""
    options = [str(option).strip() for option in options if str(option).strip()]
    if not options or (chosen := choose_option(answer, options)):
        return chosen if options else answer
    text = str(answer).strip().lower().replace("’", "'")
    if _DECLINE.search(text):
        picks = [option for option in options if _DECLINE.search(option.lower().replace("’", "'"))]
    elif lead := re.match(r"(yes|no)\b", text):
        picks = [option for option in options if re.match(lead[1] + r"\b", option.lower())]
    elif text in _SAME:
        picks = [option for option in options if option.lower() == _SAME[text]]
    elif re.search(r"\bnot a (?:protected )?veteran|no military", text):
        picks = [option for option in options if re.search(r"\bnot a (?:protected )?veteran|no military", option.lower())]
    else:
        picks = []
    return picks[0] if len(picks) == 1 else ""
