from __future__ import annotations

from backend.apply.answers import answers_path, load_answers, normalize_question, remember_answers, remembered_answer


def test_remembered_answers_normalize_and_persist():
    path = answers_path()
    if path.exists():
        path.unlink()
    assert normalize_question("  Why are you a fit for this cloud role? ") == "why are you a fit for this cloud role"
    remember_answers({"Why are you a fit for this cloud role?": "I have led AWS platforms."})
    assert remembered_answer("why are you a fit for this cloud role") == "I have led AWS platforms."
    assert load_answers()["why are you a fit for this cloud role"] == "I have led AWS platforms."
