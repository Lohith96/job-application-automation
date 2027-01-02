"""Menus a site draws itself: the app reads them, and the bot chooses from them when told to."""
import pytest

from backend.apply import engine as engine_module
from backend.apply.assistant import Assistant, report
from backend.apply.commands import picks
from test_assistant import bot, click  # noqa: F401

SMS = "We may use SMS during the hiring process. Do you give us permission to text you? (required)"
# Copied from a live Paylocity form. The caption is not linked to the menu.
MENU = """<div class="form-group"><label>%s<span><em> (required)</em></span></label><div style="width:120px">
<div id="m%d" role=combobox aria-owns="m%d_list" aria-expanded=false aria-haspopup=true tabindex=0 style="cursor:pointer" onclick="toggle(this,event)">
<span title="open dropdown" aria-label="open dropdown"><span aria-hidden=true>v</span></span><div class=shown>--</div></div></div></div>"""
SCRIPT = """<script>
window.opens=0;
function toggle(box,event){
  const item=event.target.closest('[role=option]');
  if(item){box.querySelector('.shown').innerText=item.innerText;box.querySelector('ul').remove();box.setAttribute('aria-expanded','false');return}
  const open=box.querySelector('ul');
  if(open){open.remove();box.setAttribute('aria-expanded','false');return}
  window.opens++;box.setAttribute('aria-expanded','true');
  box.insertAdjacentHTML('beforeend','<ul role=listbox id="'+box.id+'_list">'+['--','Yes*','No'].map(t=>'<li role=option>'+t+'</li>').join('')+'</ul>');
}
</script>"""


def menu(caption, number=1):
    return MENU % (caption, number, number)


def show(page, *captions, tag="form"):
    page.set_content(SCRIPT + f"<{tag}><label>City <input value=Boston></label><label>Team <input value=Kestrel></label>" + "".join(menu(c, i) for i, c in enumerate(captions, 1)) + "<button type=button>Next Step</button>" + f"</{tag}>")


SMS_CAPTION = SMS.replace(" (required)", "")


@pytest.mark.parametrize("tag", ["form", "section"])
def test_the_menu_is_a_required_question(bot, tag):
    engine, page, _, _ = bot
    show(page, SMS_CAPTION, tag=tag)
    field = next(f for f in engine._read_easy_apply_fields(page) if "SMS" in f["label"])
    assert field["label"] == SMS and field["required"] and field["value"] == ""
    assert engine._read_page_choice_options(page, field) == ["Yes*", "No"]
    assert SMS in [f["label"] for f in engine._unanswered_required_fields(page)]


@pytest.mark.parametrize("open_first", [False, True])
@pytest.mark.parametrize("message,chosen", [("select no for SMS permission", "No"), ("click on no", "No"), ("click on NO", "No"), ("choose yes", "Yes*"),
                                            ("pick the No option", "No")])
def test_chat_chooses_without_the_ai(bot, message, chosen, open_first):
    engine, page, play, seen = bot
    play()
    show(page, SMS_CAPTION)
    if open_first:
        page.click("#m1")
    reply = engine.chat.ask(engine.state.session_id, message)["reply"]
    assert page.locator("#m1 .shown").inner_text() == chosen, reply
    assert "Chose" in reply or "verified" in reply
    assert not seen and engine._answers[SMS] == chosen


def test_two_menus_offering_no_are_not_guessed(bot):
    engine, page, play, _ = bot
    play()
    show(page, SMS_CAPTION, "Have you worked here before?")
    reply = engine.chat.ask(engine.state.session_id, "click on no")["reply"]
    assert "Which one?" in reply and page.locator(".shown").all_inner_texts() == ["--", "--"]
    page.click("#m2")
    engine.chat.ask(engine.state.session_id, "click on no")
    assert page.locator(".shown").all_inner_texts() == ["--", "No"]


def test_a_button_is_still_a_button(bot):
    engine, page, play, _ = bot
    play()
    page.set_content("<form><label>City <input></label><button type=button onclick=\"window.k=1;this.after('ok')\">Add position</button></form>")
    engine.chat.ask(engine.state.session_id, "click on add position")
    assert page.evaluate("window.k") == 1


def test_the_assistant_chooses_and_checks(bot):
    engine, page, play, seen = bot
    show(page, SMS_CAPTION)
    play({"action": "choose", "id": SMS.strip(), "value": "no", "reason": "asked"}, {"action": "done", "reason": "set"})
    result = Assistant(engine).run(page, "Do what the user asks.", "for the SMS thing I would rather say no")
    assert page.locator(".shown").inner_text() == "No" and "Chose “No”" in report(result)
    assert not any("Yes" in button["text"] for data in seen for button in data["buttons"]), "options stay hidden from the AI"


def test_the_assistant_never_invents_a_choice(bot):
    engine, page, play, _ = bot
    show(page, SMS_CAPTION)
    play({"action": "choose", "id": SMS, "value": "Yes", "reason": "looks needed"})
    Assistant(engine).run(page, "Get past this step.", "")
    assert page.locator(".shown").inner_text() == "--"


def test_opening_and_closing_is_not_progress(bot):
    engine, page, play, seen = bot
    page.set_content("""<button onclick="const d=document.getElementById('d');d.hidden=!d.hidden">Details</button><p id=d hidden>More</p>""")
    play(*[click("Details")] * 6)
    result = Assistant(engine).run(page, "Do what the user asks.", "sort out the details")
    assert not result["did"] and "Clicked" not in report(result)
    assert any("put the page back" in line for line in seen[-1]["history"])


@pytest.mark.parametrize("message,option", [("click on no", "no"), ("please select Yes", "Yes"), ("choose the second shift option from the list", "second shift"),
                                            ("don't click on no", ""), ("why did you click no", "")])
def test_what_counts_as_picking(message, option):
    assert picks(message) == option


def test_permission_to_text_is_never_the_ais_answer():
    assert engine_module.questions.personal_choice(SMS)


def test_a_site_menu_outside_the_form_is_not_a_question(bot):
    engine, page, _, _ = bot
    page.set_content(SCRIPT + "<header>" + menu("Language of this site") + "</header><section><label>City <input></label><label>Team <input></label></section>")
    assert not [f for f in engine._read_easy_apply_fields(page) if "Language" in f["label"]]
