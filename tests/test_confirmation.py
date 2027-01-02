"""An application counts as sent only when the site says so after Submit."""
import pytest

from test_assistant import bot  # noqa: F401

FORM = "<p>Thank you for your interest. Once your application has been submitted we reply.</p><form><input aria-label=Name value=A><button type=button id=s>Submit application</button></form>"


@pytest.mark.parametrize("after,sent", [
    ("<h1>Application Sent!</h1>We will review your application", True), ("You have successfully applied to Senior DevOps Engineer", True),
    ("<h1>Thank you</h1>We will be in touch", True), ("We have received your application", True), (FORM, False),
    (FORM + "<p>Your form needs corrections</p><p>Missing entry for required field: Location</p>", False), (FORM + "<p>Resume: Success!</p>", False),
    ("<h1>Something went wrong</h1>", False), (FORM + "<div role=alert>Thank you, please check the boxes</div>", False)])
def test_sent_or_not(bot, after, sent):
    engine, page = bot[0], bot[1]
    page.set_content(FORM)
    engine._text_before_submit = engine._page_body(page).lower()
    page.set_content(after)
    assert engine._application_succeeded(page) is sent
