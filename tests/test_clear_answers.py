"""Two saved answers that mean the same: the plain one is used, so the box is ticked and the question isn't asked again."""
import pytest

from backend.apply import reuse
from backend.apply.engine import ENGINE

PLAIN = "No, I do not have a disability"
UNCLEAR = "I have no disability or would not like to say"
SAVED = {"voluntary self-identification of disability": PLAIN, "disability status": UNCLEAR}


@pytest.mark.parametrize("question", ["Do you have a disability?", "Self-identification of disability"])
def test_the_plain_answer_wins(question):
    assert reuse.saved_match(question, SAVED)[1] == PLAIN


@pytest.mark.parametrize("options, pick", [
    (["Yes", "No", "I don't wish to answer"], "No"),
    (["Yes, I have a disability, or have had one in the past", "No, I do not have a disability and have not had one in the past", "I do not want to answer"],
     "No, I do not have a disability and have not had one in the past"),
    (["I have a disability", UNCLEAR], UNCLEAR),
])
def test_an_unclear_answer_still_ticks_the_right_option(options, pick, monkeypatch):
    monkeypatch.setattr(ENGINE, "_answers", dict(SAVED))
    monkeypatch.setattr("backend.apply.engine.load_answers", lambda: {})
    field = {"label": "Disability Status", "kind": "select", "options": options}
    assert ENGINE._option_for(field, UNCLEAR) == pick
    assert reuse.clearer("Disability Status", UNCLEAR, {"disability status": UNCLEAR}) == ""


def test_other_answers_are_left_alone():
    assert reuse.clearer("Disability Status", "I do not want to answer", SAVED) == ""
    assert reuse.clearer("Are you willing to relocate?", "Yes", SAVED) == ""
