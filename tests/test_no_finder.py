"""Attaching the resume must never leave the computer's file window open."""
from test_assistant import bot  # noqa: F401

COUNT = "<script>window.opened=0; document.querySelectorAll('input[type=file]').forEach(f => f.addEventListener('click', () => window.opened++))</script>"


def resume(engine, tmp_path):
    path = tmp_path / "resume.docx"
    path.write_bytes(b"x")
    engine._resume_path = str(path)
    return str(path)


def test_a_hidden_upload_box_is_filled_without_pressing_its_button(bot, tmp_path):
    engine, page = bot[0], bot[1]
    page.set_content("<form id=apply-form><label>Resume<input type=file name=resume id=r style='display:none'></label><button type=button onclick='r.click()'>Upload resume</button></form>" + COUNT)
    engine._upload_resume(page, resume(engine, tmp_path))
    assert page.evaluate("[r.files.length, opened]") == [1, 0]


def test_a_box_made_by_the_button_still_gets_the_resume(bot, tmp_path):
    engine, page = bot[0], bot[1]
    page.set_content("""<form id=apply-form><p>Resume</p><button type=button id=b>Upload resume</button><p id=out></p></form><script>
      b.onclick = () => { const f = document.createElement('input'); f.type = 'file'; f.onchange = () => out.textContent = f.files[0].name; b.parentElement.append(f); f.style.display = 'none'; f.click(); }</script>""")
    engine._upload_resume(page, resume(engine, tmp_path))
    assert page.locator("#out").inner_text() == "resume.docx"


def test_a_file_prompt_for_something_else_is_closed_and_left_empty(bot, tmp_path):
    engine, page = bot[0], bot[1]
    resume(engine, tmp_path)
    page.set_content("<div>Cover letter<input type=file id=c style='display:none'><button type=button onclick='c.click()'>Attach</button></div>")
    assert not engine._click_without_finder(page, page.get_by_role("button"))
    assert page.evaluate("c.files.length") == 0
