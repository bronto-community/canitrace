from tests.known_flaky import KNOWN_FLAKY, flaky_unexpected, mask

KEY = ("langchain-python", "L1", "chat.error")


def test_allowed_outcomes_are_masked_and_others_are_not() -> None:
    assert mask(*KEY, {"span.status_error": ["flaky", "flaky"]}) == {
        "span.status_error": "known-flaky"
    }
    assert mask(*KEY, {"span.status_error": ["missing", "missing"]}) == {
        "span.status_error": ["missing", "missing"]
    }
    assert mask("openai-python", "L3", "chat.error", {"span.status_error": ["flaky", "flaky"]}) == {
        "span.status_error": ["flaky", "flaky"]
    }


def test_only_known_checks_may_be_flaky() -> None:
    assert flaky_unexpected(*KEY, ["span.status_error", "span.kind"]) == ["span.kind"]


def test_every_entry_names_an_upstream_report() -> None:
    for allowed, report in KNOWN_FLAKY.values():
        assert allowed
        assert report.startswith("https://github.com/")
