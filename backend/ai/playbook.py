"""What was learned on real applications, taught to every AI step that decides something.

The rules are general. They never hold an answer, a name or anything else about the candidate.
Each lesson names the steps that need it, so no request carries text it cannot use.
"""
from __future__ import annotations

OPEN, FORM, ANSWER, MATCH, STUCK = "open", "form", "answer", "match", "stuck"

LESSONS: tuple[tuple[str, frozenset[str]], ...] = tuple((text, frozenset(where)) for text, where in (
    # Opening the form
    ("A job posting is not the form. An email box for job alerts, a search box or a newsletter box on it is not the application. Press Apply.", (OPEN, FORM, STUCK)),
    ("A Log in link in the menu does not mean sign-in is needed. Sign-in is needed only when the page shows a password box or says so and offers no other way on.", (OPEN, FORM, STUCK)),
    ("After Apply is pressed, a slow site can take up to 30 seconds to show its form. If Apply was just pressed and nothing changed, wait once before pressing it again.", (OPEN, FORM, STUCK)),
    ("If LinkedIn asks whether you finished applying and the application was not sent, the answer is No.", (OPEN, FORM, STUCK)),
    ("A job page with no Apply button, or one that says it no longer accepts applications, is closed. Use stop and say that the job is closed.", (OPEN, STUCK)),
    # Working through the form
    ("A form can sit in a frame inside the company's page. Its fields, its resume upload and its thank-you message belong to this application.", (FORM, STUCK)),
    ("A box that looks filled can still be refused. If an error names a filled field, that field is the problem: name it, and do not press the same button again first.", (FORM, STUCK)),
    ("City and place boxes usually count only after a suggestion is picked from their list. Typed text alone is often cleared.", (FORM, STUCK)),
    ("A dropdown that stays shut may open when its box is clicked or typed in. An empty list is not proof that the answer is missing.", (FORM, STUCK)),
    ("Before review, check that the resume is attached. A resume box is not a cover letter box.", (FORM, STUCK)),
    ("Agreements, legal signatures, privacy consents and statements about using AI are the user's to give. Use ask_user, even if the box is the only thing left.", (FORM, STUCK)),
    ("A greyed-out send button means something is still unanswered, often a consent or text-message choice near the bottom. Look for it and name it.", (FORM, STUCK)),
    ("A menu left open covers the boxes below it, and its choices can be read as theirs. Close it before going on.", (FORM, STUCK)),
    ("A message that the application was received means it was sent. Never go back and send it again.", (FORM, STUCK)),
    # Answering
    ("Total years of experience answer only a question about the total. Years with one tool, or years leading people, need their own dates in the resume. If the resume does not show them, set unknown to true.", (ANSWER,)),
    ("“Anything else we should know?” and boxes like it ask nothing. Set unknown to true and leave them to the user.", (ANSWER,)),
    ("If a question has several parts, answer every part or set unknown to true. Say yes only if the resume supports all of them.", (ANSWER,)),
    ("If the form asks the candidate not to use AI for its answers, set unknown to true for every written answer so the user can write it.", (ANSWER,)),
    ("Living in a country is not citizenship of it. Being authorized to work now is not the same as permanent authorization or needing no sponsorship.", (ANSWER, MATCH)),
    ("Base pay, total pay, bonus and equity are four different questions. Never reuse one for another.", (ANSWER, MATCH)),
    ("For a pay range, the right option is the one whose two ends contain the amount. Being close to it, or above it, is not a match.", (ANSWER, MATCH)),
    ("An open question may be worded with its own explanation after it. Match the question itself, not the examples in brackets.", (MATCH,)),
    ("A phone extension is not the phone number, a preferred name is not a yes or no, and a country phone code is not a country of citizenship.", (ANSWER, MATCH)),
    ("A master's degree in another subject is not an MBA. Choose the option with the same level, whatever its spelling.", (ANSWER, MATCH)),
    ("Having worked for this company is a question about this employer only. Look for its name in the work history.", (ANSWER, MATCH)),
))


def taught(*where: str) -> str:
    """The lessons for these steps, as lines to add to a prompt."""
    wanted = set(where)
    return "Learned on real applications:\n" + "\n".join(f"- {text}" for text, steps in LESSONS if steps & wanted)


def shown() -> list[str]:
    return [text for text, _ in LESSONS]
