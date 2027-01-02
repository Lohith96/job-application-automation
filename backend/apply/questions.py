"""Reading questions whose markup does not connect the wording to its control, and deciding what only the user can answer."""
import json
import re

# Expects clean, optionOnly, genericPrompt and root in scope.
TITLE_JS = r"""
const controlsIn = (node) => [...node.querySelectorAll('input:not([type=hidden]):not([type=file]), textarea, select')];
// The smallest box holding every choice of one question, for choices without a fieldset.
const choiceHost = (el) => {
  if (!el.matches('input[type=radio], input[type=checkbox]')) return null;
  let node = el.parentElement;
  for (let depth = 0; depth < 4 && node && node !== root && node !== document.body; depth += 1, node = node.parentElement) {
    const inside = controlsIn(node);
    if (inside.length > 1) return inside.every((item) => item.type === el.type && item.name === el.name) ? node : null;
  }
  return null;
};
const titleNode = (start, own, climb) => {
  let node = start;
  for (let depth = 0; depth < climb && node && node !== root && node !== document.body; depth += 1, node = node.parentElement) {
    // Beyond this box the wording may belong to another question.
    if (depth && controlsIn(node).some((item) => !own.includes(item))) return null;
    const found = [];
    for (let near = node.previousElementSibling; near; near = near.previousElementSibling) {
      if (near.matches('input, textarea, select') || controlsIn(near).length) break;
      if (near.matches('button, a, svg, img, script, style') || !near.getClientRects().length) continue;
      const text = clean(near.innerText);
      if (text.length > 2 && !optionOnly(text) && !genericPrompt(text) && !/^(back|next|review)$/i.test(text)) found.push(near);
    }
    const help = (item) => /subtext|subtitle|sub-?label|help|hint|descri|tooltip|error/i.test(String(item.className || ''));
    let picks = found.filter((item) => !help(item));
    if (!picks.length) picks = found;
    const plain = picks.filter((item) => !item.matches('h1, h2'));
    if (plain.length || depth) picks = plain;
    if (picks.length) return picks.find((item) => /[?*]\s*$/.test(item.innerText)) || picks[0];
  }
  return null;
};
const questionNode = (el) => {
  const host = choiceHost(el);
  if (host) {
    // The wording can sit in the same box, just above the first choice.
    const inside = [];
    for (const item of host.children) {
      if (item.matches('input') || controlsIn(item).length) break;
      const text = clean(item.innerText);
      if (item.matches('p,span,div,h3,h4,h5,h6,strong,b,label') && !(item.htmlFor) && item.getClientRects().length && text.length > 2 && !optionOnly(text) && !genericPrompt(text)) inside.push(item);
    }
    if (inside.length && !el.closest('[data-automation-id^="formField-"]')) return inside.find((item) => /[?*:]\s*$|\((?:required|optional)\)$/i.test(clean(item.innerText))) || inside[0];
    // A fieldset names its own question. Workday groups have their own handling.
    const own = el.closest('[data-automation-id^="formField-"]') ? null : [...host.children].find((item) => item.tagName === 'LEGEND');
    if (own && own.getClientRects().length && clean(own.innerText).length > 2 && !optionOnly(own.innerText)) return own;
    return titleNode(host, controlsIn(host), 4);
  }
  if (el.matches('input[type=radio], input[type=checkbox]')) return null;
  return titleNode(el, [el], 4);
};
const genericSlider = (text) => /^(?:percent(?:age)?|slider|range|value)?(?: value)?$/i.test(clean(text));
"""

AGREEMENT = re.compile(
    r"\b(?:i(?:'m|’m| am) (?:\w+ )?(?:agreeing|consenting|certifying|acknowledging|attesting|authorizing|confirming|accepting)|i (?:hereby |also )?(?:agree|certify|consent|acknowledge|attest|authorize|confirm|understand|accept|have read)"
    r"|you (?:confirm|agree|consent|certify|acknowledge)|(?:do|can|may|would) (?:you|we) (?:agree|consent|certify|acknowledge)"
    r"|(?:indicate|give|provide|confirm) your (?:agreement|consent)|(?:complete|true) and accurate)\b", re.I)
_PERSONAL = re.compile(r"\brelocat|\btravel|\bown expense\b|\bpermission to (?:text|call|contact|message|e-?mail)|\b(?:receive|get) (?:sms|text)|\bsms\b", re.I)


# Words on the control itself, or an internal code. Neither says what is being asked.
UNNAMED = re.compile(r"[\W_]*|(?:please )?(?:select|choose|pick)(?: (?:an?|one|the|your))?(?: (?:item|option|answer|value|choice|one|response))?(?: from (?:the )?(?:list|below))?\W*"
                     r"|open (?:the )?(?:dropdown|menu|list)|[a-z]*(?:question|answer|field|input|select|dropdown)[a-z]*[-_ ]?\d[\w-]*|[\w-]*\d{5,}[\w-]*", re.I)


def unnamed(label):
    return bool(UNNAMED.fullmatch(str(label or "").strip(" *:")))


def named_by_options(options):
    """What a list of choices is about, when the page does not say."""
    text = " | ".join(str(option) for option in options or []).casefold()
    groups = (r"\basian\b", r"\bwhite\b|caucasian", r"\bblack\b|african", r"hispanic|latin[oax]", r"native|indigenous|american indian", r"two or more")
    if sum(bool(re.search(pattern, text)) for pattern in groups) >= 3:
        return "Race/Ethnicity"
    if "veteran" in text:
        return "Veteran status"
    if "disabilit" in text:
        return "Disability status"
    if re.search(r"(?:^|\| )(?:male|man)\b", text) and re.search(r"\b(?:female|woman)\b", text):
        return "Gender"
    return ""


def agreement(label):
    return bool(AGREEMENT.search(str(label or "")) or re.search(r"\btype (?:in )?your (?:full |legal |full legal )*name\b", str(label or ""), re.I))


def personal_choice(label):
    """A preference the AI must not guess from a resume."""
    return bool(_PERSONAL.search(str(label or "")))


def worth_asking(label):
    """An unticked box that asks something, unlike a site preference such as following a company."""
    text = str(label or "").strip()
    return "?" in text or agreement(text) or bool(re.match(r"(?:i|i'm|i’m|my)\b", text, re.I))


# The country menu inside a phone number box only picks the dialling code.
PHONE_CODE = "Country phone code"


def is_phone_code(label):
    """Sites name the dialling code in many ways: “Phone country code”, “Country calling code”."""
    return bool(re.fullmatch(r"(?:mobile |cell |home |primary )?(?:country phone|phone(?: number)? country|country (?:calling|dial(?:l?ing)?)|phone|(?:international )?(?:calling|dial(?:l?ing)?)) code", str(label or "").strip(" *:").lower()))


PHONE_CODE_JS = r"""((el) => {
    if (el.closest('[data-testid="phone_number-code"]')) return true;
    if (!el.matches('select,[role=combobox],[aria-autocomplete]')) return false;
    for (let box = el.parentElement, depth = 0; box && depth < 12; box = box.parentElement, depth++) {
        const typed = [...box.querySelectorAll('input:not([type=hidden]):not([type=search]),select,textarea')].filter((other) => other !== el);
        if (!typed.length) continue;
        const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
        const name = (ids.map((id) => el.ownerDocument.getElementById(id)?.textContent || '').join(' ') || el.getAttribute('aria-label')
            || el.labels?.[0]?.innerText || '').replace(/[*\s]+/g, ' ').trim();
        return typed.length === 1 && typed[0].type === 'tel' && /^country(?: code)?$/i.test(name);
    }
    return false;
})"""
# What a search menu shows as chosen: one value, or chips with a cross.
CHOSEN_JS = r"""((el) => {
    const box = el.closest('[class*=value-container i],[class*=valuecontainer i]');
    if (!box) return '';
    return [...box.querySelectorAll('[class*=single-value i],[class*=singlevalue i],[class*=multi-value__label i]')]
        .map((node) => (node.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean).join('; ');
})"""


def selector(field, kinds="input, textarea, select"):
    key = json.dumps(str(field.get("node_key") or ""), ensure_ascii=False)
    return ", ".join(f"{kind.strip()}[data-studio-key={key}]" for kind in kinds.split(","))


def amount(text):
    """150000 for $150,000, 150000 or $150K."""
    match = re.search(r"(\d+(?:\.\d+)?)\s*(k\b)?", str(text or "").replace(",", ""), re.I)
    return float(match[1]) * (1000 if match[2] else 1) if match else None


def amount_option(text, options):
    wanted = amount(text)
    matches = [option for option in options if amount(option) == wanted] if wanted is not None else []
    return matches[0] if len(matches) == 1 else ""


def slider_number(text, allowed):
    """The single number in an answer when the slider can hold it, else ''."""
    numbers = re.findall(r"-?\d+(?:\.\d+)?", str(text or "").replace(",", ""))
    limits = re.fullmatch(r"(-?[\d.]+) to (-?[\d.]+)", str(allowed or ""))
    if len(numbers) != 1 or not limits or not float(limits[1]) <= float(numbers[0]) <= float(limits[2]):
        return ""
    return f"{float(numbers[0]):g}"


def set_slider(control, number):
    return control.evaluate("""(el, value) => {
        const write = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        const send = (next) => {
            write.call(el, next);
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
        };
        // Choosing the value it already shows must still count as an answer.
        if (el.value === value) {
            el.stepUp();
            if (el.value === value) el.stepDown();
            send(el.value);
        }
        send(value);
        return Number(el.value) === Number(value);
    }""", number)


def chosen_options(text, options):
    """Several choices written as 'A; B' or 'A, B'. Empty unless every part is a listed choice."""
    from .easy_apply import choose_option
    text = str(text or "").strip()
    if whole := choose_option(text, options):
        return [whole]
    for separator in (";", ","):
        picked = [choose_option(part, options) for part in text.split(separator) if part.strip()]
        if picked and all(picked):
            return list(dict.fromkeys(picked))
    return []


def is_ticked(handle):
    """Whether this exact choice is selected, also when the page rebuilt it after the click."""
    return bool(handle.evaluate("""e => {
        if (!e.isConnected) e = [...document.querySelectorAll('input')].find(o => o.type === e.type && o.name === e.name && o.value === e.value) || e;
        return e.isConnected && !!(e.checked || e.getAttribute('aria-checked') === 'true' || e.closest('[aria-checked="true"],[aria-selected="true"]'));
    }"""))


def tick_options(boxes, wanted):
    """Tick exactly the wanted boxes and report whether the page kept them."""
    text = "e => (e.labels?.[0]?.innerText || e.getAttribute('aria-label') || e.value || '').replace(/\\s+/g, ' ').trim()"
    # Hold each box itself. A position in the list can point at another box once the page rebuilds one.
    items = [(box, box.evaluate(text) in wanted) for box in boxes.element_handles()]
    for box, on in items:
        if is_ticked(box) != on:
            box.click(timeout=3000, force=True)
    return bool(items) and sum(on for _, on in items) == len(wanted) and all(is_ticked(box) == on for box, on in items)


def named_question(fields, target):
    """The one field an AI decision names, allowing shortened wording."""
    from .answers import normalize_question
    wanted = normalize_question(target)
    names = [(field, normalize_question(str(field.get("label") or ""))) for field in fields]
    exact = [field for field, name in names if name == wanted]
    if exact or len(wanted) < 12:
        return exact
    close = [field for field, name in names if len(name) >= 12 and (wanted in name or name in wanted)]
    return close if len(close) == 1 else []


# A step that names no field but wants everything answered.
ALL_NEEDED = re.compile(r"(?:complete|answer|fill (?:in|out)) all (?:of )?(?:the )?(?:required |mandatory )?(?:questions|fields)", re.I)


_NO_AI = re.compile(
    r"\bno (?:ai|chatgpt|llm)(?:[- ](?:generated|written))? (?:text|answers?|responses?|content|writing)\b|"
    r"(?:do not|don't|not to|without|refrain from|avoid|never|prohibit\w*|not (?:allowed|permitted))\b[^.?!]{0,60}\b(?:ai|a\.i\.|chatgpt|llms?|artificial intelligence|generative)\b"
    r"[^.?!]{0,60}\b(?:application|answers?|respon\w+|questions?|writ\w+)\b"
    r"|\b(?:reject|disqualif\w+|discard)\b[^.?!]{0,40}\b(?:chatgpt|ai)\b|\b(?:chatgpt|ai)(?:-| )(?:generated|written)\b[^.?!]{0,60}\b(?:reject|disqualif|not (?:be )?(?:accept|consider))\w*"
    r"|\b(?:write|answer) (?:this|these)(?: \w+)? (?:your|in your own)", re.I)


def asks_for_no_ai(text):
    """The employer wants the candidate's own words. The saved details may still be filled in, but the AI writes nothing."""
    return bool(_NO_AI.search(re.sub(r"\s+", " ", str(text or "").replace("’", "'"))))


# One education entry on Ashby: every box has a title, but the lists are not tied to theirs.
SCHOOL_PART_JS = """e => {
  const entry = e.closest('.ashby-application-form-input-education-entry');
  if (!entry || e.matches('button')) return '';
  let title = e.closest('label');
  for (let box = e.parentElement; !title && box && box !== entry; box = box.parentElement) title = [...box.children].find(c => c.matches('label'));
  const text = String(title?.textContent || '').replace(/\\s+/g, ' ').replace(/\\*+$/, '').trim();
  const date = /^(start|end) date$/i.exec(text);
  if (!date || !e.matches('select')) return text;
  return date[1][0].toUpperCase() + date[1].slice(1).toLowerCase() + ' date ' + (/^month/i.test(e.options[0]?.text || '') ? 'month' : 'year');
}"""
