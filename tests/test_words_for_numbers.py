"""“Negotiable” is an answer. It used to be dropped, and the question came back without end."""
import pytest

from backend.apply.engine import ENGINE

PAY = "What are your salary expectations?"


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setattr("backend.apply.engine.remembered_answer", lambda question: "")
    monkeypatch.setattr(ENGINE, "_given", {"what are your salary expectations", "notice period in weeks"})
    return ENGINE


def test_the_users_words_are_kept(engine):
    from backend.apply.answers import normalize_question
    engine._given = {normalize_question(PAY), normalize_question("Notice period (in weeks)")}
    assert engine._typed_answer({"label": PAY, "kind": "text", "input_type": "text"}, "Negotiable") == "Negotiable"
    assert engine._typed_answer({"label": "Notice period (in weeks)", "kind": "text"}, "Immediately") == "Immediately"
    assert engine._typed_answer({"label": PAY, "kind": "text"}, "$120,000 a year") == "120000"
    assert engine._typed_answer({"label": PAY, "kind": "text", "input_type": "number"}, "Negotiable") == ""


def test_words_the_user_never_gave_are_not_typed(engine):
    engine._given = set()
    assert engine._typed_answer({"label": PAY, "kind": "text"}, "Negotiable") == ""


def test_a_number_box_says_what_it_needs(engine, monkeypatch):
    for name, value in {"status": "questions", "question_id": "q1", "questions": [PAY],
                        "question_fields": [{"question": PAY, "kind": "text", "input_type": "number"}]}.items():
        monkeypatch.setattr(engine.state, name, value)
    with pytest.raises(RuntimeError, match="only takes a number"):
        engine.submit_answers({PAY: "Negotiable"}, question_id="q1", remember=False)
    assert engine.state.status == "questions"
