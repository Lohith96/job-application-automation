"""Lever’s location box only counts when one of its suggestions is clicked."""
import pytest

from test_assistant import bot  # noqa: F401

PAGE = """<form><label>Current location<div><input name=location required oninput="later(this.value)" onblur="setTimeout(()=>{if(!hid.value)this.value=''},250)"><input type=hidden name=selectedLocation id=hid>
<div class=dropdown-container><div class=dropdown-results></div><div>Loading</div></div></div></label><button type=button>Submit application</button></form>
<script>const offers=%s;let t;function later(v){hid.value='';clearTimeout(t);t=setTimeout(()=>{const r=document.querySelector('.dropdown-results');r.innerHTML='';
for(const o of offers){const d=document.createElement('div');d.textContent=o;d.onmousedown=()=>{hid.value=JSON.stringify({name:o});document.querySelector('[name=location]').value=o};r.append(d)}},500)}</script>"""


@pytest.mark.parametrize("offers,value,picked", [
    (["Reno, TX, USA", "Reno, NV, USA"], "Reno, NV", "Reno, NV, USA"), (["Reno, TX, USA"], "Reno, NV", ""), ([], "Reno, NV", ""), (["United States"], "United States", "United States")])
def test_the_matching_place_is_clicked(bot, offers, value, picked):
    engine, page = bot[0], bot[1]
    page.set_content(PAGE % offers)
    (field,) = [f for f in engine._read_easy_apply_fields(page) if "location" in f["label"].lower()]
    assert engine._fill_easy_apply_field(page, field, value) is bool(picked)
    assert picked in page.locator("#hid").input_value() and bool(page.locator("#hid").input_value()) is bool(picked)
