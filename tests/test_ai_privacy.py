"""Nothing personal may appear in the bytes sent to an AI provider."""
import json
import re

import pytest

from backend.ai import adapter, payload as prompts, privacy
from backend.ai.adapter import AIAdapter, AIError, PasteRequired
from backend.apply.easy_apply import apply_field_format

PROFILE = {
    "full_name": "Jordan Quillfeather", "email": "jq.private@mail.test", "phone": "(602) 555-0147",
    "linkedin_url": "https://www.linkedin.com/in/jquillfeather", "website": "https://quillfeather.test",
    "location": "Tucson, Colorado", "work_authorization": "H1B holder", "requires_sponsorship": True,
    "salary_expectation": "187500", "address": "4821 Ocotillo Bend Road", "postal": "85701",
}
SECRETS = ["jordan", "quillfeather", "jq.private", "555-0147", "6025550147", "tucson", "h1b holder", "187500", "ocotillo",
           "85701", "zebracorp", "northfield", "two or more races"]


@pytest.fixture
def sent(monkeypatch):
    """Capture what would go over the network, with a chosen reply."""
    vault_source = type("Resume", (), {
        "contact_text": "Tucson, CO | jq.private@mail.test", "full_text": "Northfield University",
        "paragraphs": [{"kind": "other", "text": "Zebracorp Holdings | Cloud Engineer Jan 2020 - Present"}], "slots": []})()
    monkeypatch.setattr(privacy, "load_profile", lambda: dict(PROFILE))
    monkeypatch.setattr(privacy, "load_answers", lambda: {"zip code": "85799", "city": "Marana", "state": "CO"})
    monkeypatch.setattr(privacy, "resume_path", lambda: "resume.docx")
    monkeypatch.setattr(privacy, "contact_from_resume", lambda path: {})
    monkeypatch.setattr(privacy, "parse_resume", lambda path: vault_source)
    box = {"bodies": [], "reply": "{}"}

    def post(self, url, headers=None, json=None):
        import json as js
        box["bodies"].append(js.dumps(json))
        text = box["reply"]
        return adapter.httpx.Response(200, json={"choices": [{"message": {"content": text}}], "content": [{"type": "text", "text": text}]})

    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "XAI_API_KEY"):
        monkeypatch.setenv(key, "test")
    monkeypatch.setattr(adapter.httpx.Client, "post", post)
    return box


def ask(provider, rules, data):
    return AIAdapter(provider).complete_json(rules + "\n\nINPUT:\n" + json.dumps(data))


def clean(body):
    return [secret for secret in SECRETS if secret in body.casefold()]


LEAKY = "Hello Jordan Quillfeather, jq.private@mail.test (602) 555-0147, Tucson, 4821 Ocotillo Bend Road 85701"
PRIVATE = {"profile": PROFILE, "saved_answers": {"race": "Two or More Races", "salary": "187500"},
           privacy.CURRENT: {"visa": "H1B holder"}}
PAGE = {
    "goal": "Fill the form", "url": "https://jobs.test/apply/123456789?email=jq.private@mail.test",
    "page": LEAKY, "page_state": ["wants_resume", LEAKY],
    "page_map": [{"kind": "heading", "text": "Work Details"}, {"kind": "heading", "text": LEAKY}, {"kind": "error", "text": "Visa: H1B holder is wrong"},
                 {"kind": "button", "id": "b0", "text": "Two or More Races"}, {"kind": "text", "text": "Northfield"}, {"kind": "progress", "text": "187500 of 2"},
                 {"kind": "question", "id": "f0", "text": "Race", "control": "Two or More Races", "filled": "187500", "place": "Tucson", "value": "187500"}, "Tucson"],
    "controls": ["Next", "Two or More Races", "Signed in as Jordan"], "fields": ["Race"], "jd": "Cloud role",
    "field_details": [{"label": "Race", "kind": "select", "value": "Two or More Races", "options": ["White", "Asian"], "required": True,
                       "app_has_answer": True, "surprise": "187500"}], **PRIVATE,
}
SLOTS = {"summary": "Engineer at Zebracorp Holdings", "bullets": [{"id": "bullet_1", "text": "Led AWS moves at Zebracorp in Tucson."}], "skills": []}
REQUESTS = [
    {"task": "decide_apply_page", **PAGE}, {"task": "decide_apply_action", **PAGE},
    {"task": "decide_apply_error", "problem": "Bad email jq.private@mail.test", **PAGE},
    {"task": "answer_application_questions", "questions": [{"question": "Describe your AWS work", "options": []}],
     "resume": "Led AWS at Zebracorp. " + LEAKY, "jd": "Cloud", **PRIVATE},
    {"task": "match_saved_questions", "questions": ["Visa?"], "saved_questions": ["is jordan ok"], **PRIVATE},
    {"task": "choose_portal_option", "question": "Race", "options": ["White"], "answer": "Two or More Races"},
    {"task": "repair_field_format", "field": {"label": "Phone", "value": "(602) 555-0147"}, "attempted_value": "(602) 555-0147",
     "value_shape": "(602) 555-0147", "error": "(602) 555-0147 is wrong"},
    {"task": "identify_contact_fields", "labels": ["City"], "fields": [{"index": 0, "box": {}, "hint": "Tucson"}],
     "visible_text": [{"text": LEAKY, "box": {}}]},
    {"task": "tailor_resume", "slots": SLOTS, "jd": "Cloud", **PRIVATE},
    {"task": "revise_resume", "slots": SLOTS, "current": SLOTS, "instruction": "Mention Zebracorp", "jd": "Cloud"},
    {"task": "suggest_resume_changes", "slots": SLOTS, "original": SLOTS, "ats_gaps": {"near": ["Zebracorp"]}, "jd": "Cloud"},
    {"task": "application_chat", "request": "my salary is 187500 and race is Two or More Races, I live in Tucson", "status": "review",
     "missing": [], "navigation": LEAKY, "fields": [{"index": 0, "label": "Salary", "options": []}]},
    {"task": "assist_step", "goal": "Get on with it", "request": "my race is Two or More Races and I live in Tucson, click upload", **PAGE,
     "history": ["click “Tucson”: worked", "fill_saved f0: worked"], "buttons": [{"id": "b0", "text": "Two or More Races"}, {"id": "b1", "text": "Upload resume"}],
     "fields": [{"id": "f0", "label": "Race", "kind": "select", "filled": True, "value": "Two or More Races", "options": ["White", "Two or More Races"]}]},
]


@pytest.mark.parametrize("provider", ["openai_api", "anthropic_api", "xai_api"])
@pytest.mark.parametrize("data", REQUESTS, ids=lambda data: data["task"])
def test_no_personal_data_reaches_a_provider(sent, provider, data):
    ask(provider, "Rules.", data)
    assert len(sent["bodies"]) == 1
    assert clean(sent["bodies"][0]) == []


def test_short_and_saved_address_answers_are_removed(sent):
    data = {"task": "decide_apply_page", "page_map": [{"kind": "heading", "text": t} for t in
            ("Review", "State: CO", "Years 12", "Middle name Lee", "Suffix: iv", "Lives in Marana 85799", "Work in teams")],
            "saved_answers": {"state": "CO", "years": "12", "x": "Lee", "suffix": "iv"}}
    ask("openai_api", "Rules.", data)
    page = json.loads(json.loads(sent["bodies"][0])["messages"][1]["content"].split("\nINPUT:\n")[1])["page_map"]
    page = "\n".join(page)
    assert not re.search(r"CO|12|Marana|85799|Lee|iv\b", page) and "Work in teams" in page


def test_every_task_the_app_sends_is_covered():
    root = privacy.Path(privacy.__file__).parent.parent
    used = {name for path in root.rglob("*.py") if path.name != "adapter.py"
            for name in re.findall(r'"task": "(\w+)"', path.read_text(encoding="utf-8"))}
    assert used <= set(privacy.REQUESTS)
    assert {data["task"] for data in REQUESTS} == set(privacy.REQUESTS)


@pytest.mark.parametrize("prompt", ["Hello Jordan", 'Rules\n\nINPUT:\n{"task":"new_thing","x":"Jordan"}', "Rules\n\nINPUT:\nnot json"])
def test_unrecognised_request_is_stopped(sent, prompt):
    with pytest.raises(AIError):
        AIAdapter("openai_api").complete(prompt)
    assert sent["bodies"] == []


def test_failure_to_read_personal_data_stops_the_request(sent, monkeypatch):
    monkeypatch.setattr(privacy, "load_profile", lambda: 1 / 0)
    with pytest.raises(AIError):
        ask("openai_api", "Rules.", REQUESTS[0])
    assert sent["bodies"] == []


def test_paste_prompt_is_clean_and_reply_is_restored(sent):
    with pytest.raises(PasteRequired) as stop:
        AIAdapter("paste").complete("Rules.\n\nINPUT:\n" + json.dumps(REQUESTS[8]))
    assert clean(stop.value.prompt) == []
    token = re.search(r"\[EMPLOYER_\d+\]", stop.value.prompt).group()
    reply = json.loads(privacy.restore(json.dumps({"summary": f"Engineer at {token}"})))
    assert "Zebracorp" in reply["summary"]


def test_tokens_return_and_damaged_suggestions_are_dropped(sent):
    sent["reply"] = json.dumps({"bullets": [{"id": "bullet_1", "text": "Ran AWS at [employer_1]."}, {"id": "b2", "text": "Ran EMPLOYER_99 things"}]})
    assert ask("openai_api", "Rules.", REQUESTS[8])["bullets"] == [{"id": "bullet_1", "text": "Ran AWS at Zebracorp Holdings."}]


def test_chat_values_return_exactly_as_typed(sent):
    sent["reply"] = '{"index":0,"value":"[VALUE_1]"}'
    data = {"task": "application_chat", "request": "please put Kestrel Ridge-9 in the team field", "fields": [{"index": 0, "label": "Team"}]}
    assert ask("openai_api", "Application correction assistant.", data) == {"index": 0, "value": "Kestrel Ridge-9"}
    assert "Kestrel" not in sent["bodies"][0]


def test_page_keeps_what_the_ai_needs(sent):
    ask("openai_api", "Rules.", REQUESTS[0])
    text = json.loads(sent["bodies"][0])["messages"][1]["content"]
    data = json.loads(text.split("\nINPUT:\n")[1])
    assert "page" not in data and data["page_state"] == ["wants_resume"]
    assert "Heading: Work Details" in data["page_map"] and "[f0] Question: Race · choice · filled" in data["page_map"] and data["controls"][0] == "Next"
    assert data["field_details"][0]["value"] == "(filled)" and data["field_details"][0]["app_has_answer"] is True
    assert "surprise" not in data["field_details"][0]
    assert "White" not in " ".join(data["page_map"]), "a missing choice would reveal the answer"


def test_cli_agent_runs_in_an_empty_folder(sent, monkeypatch):
    seen = {}

    def run(cmd, **kwargs):
        seen.update(cwd=kwargs["cwd"], files=list(privacy.Path(kwargs["cwd"]).iterdir()), cmd=" ".join(cmd))
        return type("Done", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()

    monkeypatch.setattr(adapter, "_cli_exists", lambda name: True)
    monkeypatch.setattr(adapter.subprocess, "run", run)
    ask("claude_cli", "Rules.", REQUESTS[0])
    assert seen["files"] == [] and clean(seen["cmd"]) == []


@pytest.mark.parametrize("value,fmt,expected", [
    ("6025550147", "(###) ###-####", "(602) 555-0147"), ("+1 602 555 0147", "##########", "6025550147"),
    ("$187,500", "digits", "187500"), ("2027-03-15", "MM/DD/YYYY", "03/15/2027"), ("12", "###", ""), ("12", "1##", ""), ("12", "", ""),
])
def test_formats_are_applied_on_this_computer(value, fmt, expected):
    assert apply_field_format(value, fmt) == expected


def chat_words(text, **extra):
    prompt, vault = privacy.guard("Rules\nINPUT:\n" + json.dumps({"task": "application_chat", "request": text, "status": "questions", **extra}))
    return json.loads(prompt.split("\nINPUT:\n")[1]), vault


@pytest.mark.parametrize("text", ["you answered this question correct, proceed further", "this one is fine already, lets move to the following one",
                                  "thats selected already, carry on please", "why are you repeatedly asking the same thing"])
def test_everyday_wording_reaches_the_ai(sent, text):
    assert chat_words(text)[0]["request"] == text


def test_a_typo_is_sent_as_the_everyday_word_only(sent):
    assert chat_words("you anwsered it, procced furthur")[0]["request"] == "you answered it, proceed further".replace("it,", "it,")
    request, vault = chat_words("my manager is Furthur")
    assert "urth" not in request["request"] and "Furthur" in vault.values.values()


@pytest.mark.parametrize("text,secret", [("I am married and hispanic", "married hispanic"), ("i am disabled", "disabled"), ("no I was fired", "fired"), ("my notice is fourteen days", "fourteen"),
                                         ("yes i need sponsorship", "sponsorship"), ("put kestrel there", "kestrel"), ("i can start immediately", "immediately"), ("i live in marana", "marana"),
                                         ("my pay was 187500", "187500"), ("i am pregnant", "pregnant"), ("i moved from peru", "peru"), ("they call me zelda", "zelda")])
def test_answers_in_a_message_stay_hidden(sent, text, secret):
    request = chat_words(text)[0]["request"].split()
    assert not set(secret.split()) & set(request)


def test_an_everyday_word_that_is_the_users_own_stays_hidden(sent, monkeypatch):
    monkeypatch.setattr(privacy, "load_answers", lambda: {"Preferred name": "Skipper", "How are you?": "Great", "Manager name": "Further", "Gender": "Other"})
    request = chat_words("great, further skipper other")[0]["request"]
    assert not {"great", "further", "skipper", "other"} & set(request.replace(",", "").split())


def test_the_chat_sends_filled_as_a_plain_yes_or_no(sent):
    data = chat_words("go on", waiting_for=["Race"], fields=[{"index": 0, "label": "Race", "filled": "Two or More Races", "value": "Two or More Races"}, {"index": 1, "label": "Team", "filled": True}])[0]
    assert [f["filled"] for f in data["fields"]] == [False, True] and "More" not in json.dumps(data) and data["waiting_for"] == ["Race"]
