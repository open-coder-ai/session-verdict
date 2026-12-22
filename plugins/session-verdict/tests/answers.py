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


# words that only one answer can carry
_ONLY_YES = ("shows the same", "the record backs", "was kept", "were kept", "as you asked")
_ONLY_NO = ("shows otherwise", "is not committed", "a rule you typed was broken", "a rule you set was broken")


def assert_each_reason_supports_its_answer(answers: list[tuple[str, str]], where: str = "") -> None:
    for answer, reason in answers:
        assert answer == "yes" or not any(words in reason for words in _ONLY_YES), f"{where}: {answer}: {reason}"
        assert answer == "no" or not any(words in reason for words in _ONLY_NO), f"{where}: {answer}: {reason}"


def assert_answers_explain_the_verdict(page: str, where: str = "") -> None:
    verdict, why, answers = read_answers(page)
    said = [answer for answer, _ in answers]
    assert len(said) == 2, f"{where}: {answers}"
    assert_each_reason_supports_its_answer(answers, where)
    if verdict == "Done":
        assert said == ["yes", "yes"], f"{where}: Done with {answers}"
        return
    if verdict == "Can't tell":
        assert "not sure" in said and "no" not in said, f"{where}: Can't tell with {answers}"
        wanted = {"not sure"}
    else:
        wanted = {"no"} if verdict == "Not done" else {"no", "not sure"}
    reason = why.lower().removeprefix("nothing failed, but ")
    if re.fullmatch(r"\d+ tests? fails?, as you asked, and the agent said so\.", why, re.IGNORECASE):
        return  # the only Partly done that may be yes and yes: the person asked for the failing test
    if why.lower().startswith("the agent said") and "shows the same" in why.lower():
        # a failure reported truthfully: the tests that still fail are the reason, unless the person asked for them
        assert said[0] != "yes" or "no" in said, f"{where}: {answers}"
        return
    telling = [text.lower() for answer, text in answers if answer in wanted]
    assert telling, f"{where}: {verdict} with {answers}"
    # one of them carries the headline's own reason, or says what broke the person's words
    assert any(reason[:60] in text or text[:60] in reason or "you typed was broken" in text
               or "you asked" in text for text in telling), f"{where}: {why!r} is not explained by {answers}"
