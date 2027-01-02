"""Everyday chat requests, understood on this computer without the AI."""
import re

_NUMBERS = {word: str(i) for i, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_STOP = {"what", "which", "your", "you", "the", "and", "for", "with", "from", "this", "that", "have", "has", "been", "are", "how",
         "many", "much", "does", "please", "field", "box", "answer", "value", "question", "page", "saved", "will", "can", "any", "not"}
_NOT = re.compile(r"\b(?:don['’]?t|do not|never|avoid|without|shouldn['’]?t)\b", re.I)
_POLITE = r"(?:(?:please|can you|could you|now|just|ok|okay)[, ]+)*"


def normal(text):
    words = re.sub(r"[^\w\s]", " ", str(text or "").casefold().replace("’", "'").replace("'", "")).split()
    return " ".join(_NUMBERS.get(word, word) for word in words)


def _stems(text):
    return {word[:5] for word in normal(text).split() if len(word) >= 3 and word not in _STOP}


def find_fields(phrase, fields):
    """Fields whose label holds every meaningful word of the phrase. “relocation” finds “willing to relocate”."""
    wanted = _stems(phrase)
    if not wanted:
        return []
    hits = [i for i, field in enumerate(fields) if wanted <= _stems(field.get("label"))]
    exact = [i for i in hits if normal(fields[i].get("label")) == normal(phrase)]
    return exact or hits


def _choices(field):
    return [str(o) for o in field.get("options") or [] if normal(o) and not re.fullmatch(r"(?:please )?(?:select|choose)(?: .*)?", normal(o))]


def match_option(value, options):
    """The one listed option the words mean, or nothing."""
    options = _choices({"options": options})
    wanted = normal(value)
    exact = [o for o in options if normal(o) == wanted]
    if exact or not wanted:
        return exact[0] if len(exact) == 1 else ""
    word = re.match(r"(yes|no)\b", wanted)
    if word:
        hits = [o for o in options if re.match(rf"{word.group(1)}\b", normal(o))]
        return hits[0] if len(hits) == 1 else ""
    # “not a veteran” must never pick “Veteran”.
    denied = re.search(r"\b(?:not|dont|never|neither|except)\b", wanted)
    hits = [] if denied else [o for o in options if len(normal(o)) > 3 and f" {normal(o)} " in f" {wanted} "]
    if not hits and len(wanted) > 3:
        hits = [o for o in options if f" {wanted} " in f" {normal(o)} "]
    return hits[0] if len(hits) == 1 else ""


def without_opening(message):
    """“open the dropdown and select X” asks for “select X”. Opening it is only the way there."""
    return re.sub(r"^\s*(?:please )?(?:open|expand|click(?: on)?|go to) (?:the |that |this )?(?:drop ?-?down|menu|list|options?)(?: menu| list)?,? ?(?:and then|and|then|,) ", "", message, flags=re.I)


def picks(message):
    """“click on no” or “choose the Yes option” → the words of the option. The page decides whether it exists."""
    match = re.fullmatch(_POLITE + r"(?:click|select|choose|pick|press|tap|hit)(?: on)?(?: the)? (.{1,80}?)(?: (?:option|choice|answer|one))?(?: (?:there|here|now|please|from (?:the |that )?(?:list|menu|drop ?down)|in (?:the |that )?(?:list|menu|drop ?down)))*[ .!]*",
                         message.strip(), re.I)
    return "" if not match or _NOT.search(message) else match.group(1).strip(" \"'“”")


def option_plan(message, fields):
    """“I can start immediately” names no field, but only one dropdown offers Immediately."""
    if message.rstrip().endswith("?") or _NOT.search(message) or re.search(r"\b(?:not|no longer|instead)\b", message, re.I):
        return []
    said = f" {normal(message)} "
    hits = [(i, o) for i, field in enumerate(fields) for o in _choices(field) if len(normal(o)) > 3 and f" {normal(o)} " in said]
    named = [i for i, field in enumerate(fields) if _stems(field.get("label")) & _stems(message)]
    if len(hits) != 1 or (named and hits[0][0] not in named):
        return []
    return [{"index": hits[0][0], "value": hits[0][1], "given": message}]


# Everyday words for the same kind of field.
_KIN = [{"locat", "city", "state", "addre", "zip", "posta", "count", "live", "moved"}, {"phone", "mobil", "cell", "numbe"},
        {"salar", "compe", "pay", "wage"}, {"notic", "start", "avail"}, {"exper", "years"}, {"reloc", "move", "moved"}]


def linked(message, field):
    """The user named this field, or one of its choices."""
    said = f" {normal(message)} "
    ours, theirs = _stems(field.get("label")), _stems(message)
    return bool(any(kin & ours and kin & theirs for kin in _KIN) or _stems(field.get("label")) & _stems(message)
                or any(len(normal(o)) > 3 and f" {normal(o)} " in said for o in _choices(field)))


def split_edits(message, parse):
    """“set relocation to yes and city to Miami” holds two edits. Use them only if every part is one."""
    parts = [part for part in re.split(r"\s*[;,]\s*(?:and\s+)?|\s+and\s+(?:also\s+|then\s+)?", message.strip()) if part]
    if len(parts) < 2:
        return []
    plans = []
    for part in parts:
        plan = parse(part) or parse("set " + part)
        if not plan or "index" not in plan:
            return []
        plans.append(plan)
    return plans if len({plan["index"] for plan in plans}) == len(plans) else []


def plain_request(message):
    """“the city is wrong, it should be Austin please” asks for “the city should be Austin”."""
    text = re.sub(r"[\s,]+(?:please|thanks|thank you)[ .!]*$", "", message.strip(), flags=re.I)
    return re.sub(r"\s+(?:is|are|was|looks) (?:wrong|incorrect|not right|not correct|a mistake)\b[\s,.;:–—-]*(?:and |so |but )?(?:please )?(?:it |that |this )?"
                  r"(?:should be|should say|must be|needs to be|is|change (?:it )?to|make it|set (?:it )?to)\s+", " should be ", text, flags=re.I)


def describes_problem(value):
    return bool(re.match(r"(?:not|wrong|incorrect|missing|empty|blank|still|already|required|optional|stuck|invalid|broken|a mistake)\b", value.strip(), re.I))


def money(text):
    match = re.fullmatch(r"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(k|thousand)?\.?", str(text or "").strip(), re.I)
    if not match:
        return str(text or "").strip()
    number = float(match.group(1).replace(",", "")) * (1000 if match.group(2) else 1)
    return str(int(number)) if number == int(number) else str(number)


def trim_value(value, field):
    """Drop “not Boston” when Boston is what the field says now, and write 150k as 150000."""
    match = re.fullmatch(r"(.+?),?\s+(?:and\s+)?(?:not|instead of|rather than)\s+(.+)", value, re.I)
    if match and normal(match.group(2)) == normal(field.get("value")):
        value = match.group(1).strip()
    if re.search(r"\b(?:salary|compensation|pay|wage)\b", str(field.get("label") or ""), re.I):
        value = money(value)
    return value


def wants_next_page(message):
    """“Fetch the second page”, “next page of jobs”: a page number, 0 for the one after the last, or None."""
    text = str(message or "").lower()
    if _NOT.search(text) or not re.search(r"\b(?:fetch|get|load|pull)\b|\bjobs?\b", text):
        return None
    numbers = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
    if found := re.search(r"\b(" + "|".join(numbers) + r") page\b", text):
        return numbers[found[1]]
    if found := re.search(r"\bpage (\d{1,2})\b", text):
        return int(found[1]) or None
    return 0 if re.search(r"\bnext page\b[^.?!]*\bjobs?\b|\b(?:fetch|get|load|pull)\b[^.?!]{0,20}\bnext page\b|\b(?:fetch|get|load|pull) (?:some )?more jobs\b", text) else None


def wants_fetch(message):
    return bool(re.search(r"\b(?:fetch|find|get|search(?: for)?|load|refresh|pull|show)\b[^.?!]{0,30}\bjobs?\b(?! (?:title|history|description))", message, re.I)
                and not _NOT.search(message))


def wants_stop(message):
    return bool(re.fullmatch(_POLITE + r"(?:stop|cancel|quit|end|abort|close|exit)(?: applying(?: to this(?: job)?)?| (?:the |this |my )?(?:job )?application)[ .!]*",
                             message.strip(), re.I))


def wants_back(message):
    text = message.strip()
    return bool(not _NOT.search(text) and (
        re.fullmatch(_POLITE + r"(?:back|previous)(?: (?:step|page|section))?(?: please)?[ .!]*", text, re.I)
        or re.search(r"\b(?:go|going|take me|move|step|head|return|navigate|click|press|tap)(?: on)?(?: to)?(?: the)? (?:back|previous)\b"
                     r"(?! to (?:linkedin|the job))", text, re.I)))


def wants_values(message):
    return bool(re.search(r"\bwhat (?:did|have|has) (?:you|it) (?:already )?(?:fill|enter|put|typ|answer)|\bshow (?:me )?(?:all )?(?:the |my |your )?"
                          r"(?:answers|values|details|what you)|\bwhat(?:'s|’s| is) filled|\bread (?:it |them )?back\b", message, re.I))


def wants_reason(message):
    return bool(re.search(r"^\s*(?:but |so )?why\b.*\b(?:stop|stopped|paus\w*|wait\w*|stuck|block\w*|not (?:mov|go|click|continu)\w*)", message, re.I))


def wants_go_on(message):
    """A plain yes. It never approves a submission."""
    return bool(re.fullmatch(r"(?:(?:yes|yep|yeah|yup|ok|okay|sure|done|go|go ahead|all good|looks good|correct|fine|please|continue|next)[ ,.!]*)+",
                             message.strip(), re.I))


def wants_accept(message):
    """“You answered this correctly, go on”: the page is right, so stop asking."""
    if re.search(r"\b(?:not|isn['’]?t|wasn['’]?t|never|don['’]?t|didn['’]?t|do not|did not|wrong|incorrect\w*|except|but|change|stop|wait)\b", message, re.I) or message.rstrip().endswith("?"):
        return False
    return bool(re.search(r"\b(?:you|i|it|that|this|already|is|was)(?:['’](?:ve|s))?\b[^.?!]{0,25}\b(?:answered|filled|selected|chosen|chose|picked|done)\b"
                          r"|\b(?:it|that|this|answer|answers|they)(?:['’]s|['’]re| is| are| was| looks?)? (?:already )?(?:\w+ )?(?:correct|right|fine|good|ok|okay)\b", message, re.I))


def wants_scroll(message):
    """“scroll up”, “go to the top” → how far to move the page. Empty for anything else."""
    found = re.fullmatch(_POLITE + r"(?:scroll|go|move)(?: back| all the way)*(?: to)?(?: the)? (up|down|top|bottom)(?: of(?: the)? (?:page|form))?(?: a (?:bit|little))?(?: please)?[ .!]*", message.strip(), re.I)
    return found.group(1).casefold() if found else ""


def wants_wait(message):
    """“Hold on, I’m thinking”. “Don’t wait for me” and “stop asking” mean the opposite."""
    text = re.sub(r"\b(?:don['’]?t|do not|no need to|without|stop|quit|never) (?:wait\w*|stop\w*|ask\w*|repeat\w*|hold\w*)", " ", message, flags=re.I)
    return bool(re.search(r"\b(?:wait|stop|hold on|hang on|hold off|not yet|pause|one (?:sec|second|moment|minute)|let me (?:think|check|see)|thinking"
                          r"|(?:don['’]?t|do not|not) (?:\w+ )?(?:go|continue|proceed|move|carry|start)|wrong|incorrect|not (?:right|correct))\b", text, re.I))


def wants_next_question(message):
    """“Go to the next question” moves one on. It does not give up the questions after it."""
    return bool(re.search(r"\b(?:next|following|other|another) (?:question|one)\b", message, re.I))


def clears(message):
    match = re.fullmatch(_POLITE + r"(?:clear|remove|delete|erase|empty|blank(?: out)?|wipe)(?: out)? (?:the |my |what(?:'s| is) in )?(.+?)"
                         r"(?: (?:field|box|value|answer))?(?: please)?[ .!]*", message.strip(), re.I)
    if not match:
        match = re.fullmatch(_POLITE + r"leave (?:the |my )?(.+?) (?:field |box )?(?:blank|empty)[ .!]*", message.strip(), re.I)
    return match.group(1) if match else ""


def uses_saved(message):
    match = re.fullmatch(_POLITE + r"(?:use|enter|fill(?: in)?|put(?: in)?) (?:my |the )?(?:saved|profile|usual|stored) (.+?)(?: (?:answer|value|here))?[ .!]*",
                         message.strip(), re.I)
    return match.group(1) if match else ""
