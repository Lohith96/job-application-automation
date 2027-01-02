"""The bot does what the user says with any choice on the page, however the site draws it."""
import pytest

from test_assistant import bot  # noqa: F401


def bare(caption, options, name):
    """A menu made of plain boxes, with nothing in the markup that says it is one."""
    items = "".join(f'<div style="cursor:pointer" onclick="this.parentElement.previousElementSibling.innerText=this.innerText;this.parentElement.hidden=true">{o}</div>' for o in options)
    return f'<div><p>{caption}</p><div id={name} style="cursor:pointer;width:200px" onclick="const l=this.nextElementSibling;l.hidden=!l.hidden"><span>Select...</span></div><div hidden>{items}</div></div>'


CAR, LIFT = bare("Do you own a car?", ["Yes", "No"], "car"), bare("Can you lift boxes?", ["Yes", "No"], "lift")
DEGREE = bare("Highest degree", ["High school", "Bachelor degree", "Master degree"], "degree")
SWITCH = '<div><span>Open to weekend shifts</span><button type=button id=sw role=switch aria-checked=false onclick="this.setAttribute(\'aria-checked\',this.getAttribute(\'aria-checked\')!==\'true\')"></button></div>'
CHIPS = "<div><p>Employment type</p>" + "".join(
    f'<div class=chip style="cursor:pointer;display:inline-block" onclick="document.querySelectorAll(\'.chip\').forEach(c=>c.classList.remove(\'on\'));this.classList.add(\'on\')">{t}</div>'
    for t in ("Full time", "Part time", "Contract")) + "</div>"
STEPS = '<div><p>Years with Kubernetes</p><button type=button aria-label=Decrease onclick="n.innerText=Math.max(0,+n.innerText-1)">-</button><span id=n>0</span><button type=button aria-label=Increase onclick="n.innerText=Math.min(9,+n.innerText+1)">+</button></div>'
CLOUDS = "<fieldset><legend>Which clouds do you use?</legend>" + "".join(f"<label><input type=checkbox name=c value={x}>{x}</label>" for x in ("AWS", "Azure", "GCP")) + "</fieldset>"
VISA = "<fieldset><legend>Do you need a visa sponsor?</legend><label><input type=radio name=v value=Yes>Yes</label><label><input type=radio name=v value=No>No</label></fieldset>"
UPDATES = "<label><input type=checkbox id=up %s>Send me updates about similar jobs</label>"
TERMS = "<label><input type=checkbox id=terms>I agree to the terms and conditions</label>"
TEXT = "document.getElementById('%s').innerText"
CHOSEN = "document.querySelector('.chip.on')?.innerText"
TICKED = "[...document.querySelectorAll('[name=c]:checked')].map(x => x.value).join()"


def ask(bot, html, *messages):
    engine, page, play, seen = bot
    play()
    page.set_content("<h2>Details</h2><label>City <input id=city value=Boston></label><label>Team <input id=team></label>" + html
                     + '<button type=button onclick="window.moved=1">Next</button><button type=button onclick="window.sent=1">Submit application</button>')
    replies = []
    for message in messages:
        engine._set(status="paused", wall="wizard", job_id="bot", message="Check this step")
        engine._resume_event.clear()
        replies.append(engine.chat.ask(engine.state.session_id, message)["reply"])
    assert page.evaluate("city.value === 'Boston' && !team.value && !window.moved && !window.sent"), replies
    return page, replies[-1], seen


@pytest.mark.parametrize("html,message,look,expected", [
    (CAR, "select no for owning a car", TEXT % "car", "No"),
    (CAR, "click on no", TEXT % "car", "No"),
    (DEGREE, "my highest degree is master", TEXT % "degree", "Master degree"),
    (CAR + LIFT, "say yes to lifting boxes", TEXT % "lift", "Yes"),
    (SWITCH, "turn on weekend shifts", "sw.getAttribute('aria-checked')", "true"),
    (CHIPS, "pick contract", CHOSEN, "Contract"),
    (CHIPS, "I want full time employment", CHOSEN, "Full time"),
    (STEPS, "set kubernetes years to 3", "n.innerText", "3"),
    (UPDATES % "", "tick the box for similar job updates", "up.checked", True),
    (UPDATES % "checked", "uncheck the updates about similar jobs", "up.checked", False),
    (CLOUDS, "tick AWS and GCP", TICKED, "AWS,GCP"),
    (VISA, "no visa sponsor needed", "document.querySelector('[name=v]:checked')?.value", "No"),
])
def test_it_does_what_was_asked_without_the_ai(bot, html, message, look, expected):
    page, reply, seen = ask(bot, html, message)
    assert page.evaluate(look) == expected, reply
    assert not seen, "the user's choice must not reach the AI"
    assert reply.startswith(("Chose", "Ticked", "Unticked", "Set"))


def test_two_questions_offering_no_are_asked_about(bot):
    page, reply, _ = ask(bot, CAR + LIFT, "click on no")
    assert "Which one?" in reply and "own a car" in reply and "lift boxes" in reply
    assert page.evaluate(TEXT % "car") == page.evaluate(TEXT % "lift") == "Select..."


def test_an_agreement_is_left_to_the_user(bot):
    page, reply, _ = ask(bot, TERMS, "tick the box about conditions")
    assert not page.evaluate("terms.checked") and "yourself" in reply


@pytest.mark.parametrize("message", ["don't select contract", "is contract selected?"])
def test_a_ban_or_a_question_changes_nothing(bot, message):
    page, _, _ = ask(bot, CHIPS, message)
    assert page.evaluate(CHOSEN) is None


def test_a_limit_is_reported(bot):
    engine, page, play, _ = bot
    with pytest.raises(ValueError, match="stops at 9"):
        ask(bot, STEPS, "set kubernetes years to 12")


def test_a_press_the_page_ignores_is_not_called_done(bot):
    _, reply, _ = ask(bot, CHIPS.replace("this.classList.add(\'on\')", "").replace("c.classList.remove(\'on\')", "0"), "pick contract")
    assert "no sign that it was selected" in reply


def test_the_choice_is_not_undone_by_a_saved_answer(bot):
    engine, page, _, _ = bot
    engine._answers["Do you need a visa sponsor?"] = "Yes"
    ask(bot, VISA, "no visa sponsor needed")
    engine._fill_saved_answers(page)
    assert page.evaluate("document.querySelector('[name=v]:checked').value") == "No"


@pytest.mark.parametrize("words", ["March 5 2027", "5th of March 2027", "Mar 5, 2027", "03/05/2027"])
def test_dates_in_plain_words(bot, words):
    page, reply, _ = ask(bot, "<label>Available from <input id=d type=date></label>", f"set available from to {words}")
    assert page.evaluate("d.value") == "2027-03-05", reply
