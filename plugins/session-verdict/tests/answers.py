"""The rule the two answers on Start here keep: they explain the verdict and never contradict it."""
import html
import re

_ANSWER = re.compile(r'>(yes|no|not sure)</span> <span class="mt">[^<]*</span> (.*?)</p>')


def read_answers(page: str) -> tuple[str, str, list[tuple[str, str]]]:
    """(the verdict, the Why line, [(answer, reason) for "Followed your instructions" and "Did what it said"])."""
    verdict, why = re.search(r'<span class="vtag [^"]*">(.*?)</span><span class="vline"[^>]*>(.*?)</span>', page).groups()

    def words(text: str) -> str:
        return " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())

    return words(verdict), words(why), [(answer, words(reason)) for answer, reason in _ANSWER.findall(page)]


def assert_answers_explain_the_verdict(page: str, where: str = "") -> None:
    verdict, why, answers = read_answers(page)
    said = [answer for answer, _ in answers]
    assert len(said) == 2, f"{where}: {answers}"
    if verdict == "Done":
        assert said == ["yes", "yes"], f"{where}: Done with {answers}"
        return
    if verdict == "Can't tell":
        assert "not sure" in said and "no" not in said, f"{where}: Can't tell with {answers}"
        wanted = {"not sure"}
    else:
        wanted = {"no"} if verdict == "Not done" else {"no", "not sure"}
    reason = why.lower().removeprefix("nothing failed, but ")
    telling = [text.lower() for answer, text in answers if answer in wanted]
    assert telling, f"{where}: {verdict} with {answers}"
    # one of them carries the headline's own reason, or says what broke the person's words
    assert any(reason[:60] in text or text[:60] in reason or "you typed was broken" in text
               or "you asked" in text for text in telling), f"{where}: {why!r} is not explained by {answers}"
