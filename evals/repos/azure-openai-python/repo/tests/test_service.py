import unittest
from types import SimpleNamespace

from digest.config import Settings
from digest.service import PROMPT, Digester


class FakeCompletions:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            model="test-model-1",
            choices=[SimpleNamespace(message=SimpleNamespace(content=" Two rows were skipped. "))],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4),
        )


class DigesterTest(unittest.TestCase):
    def test_digest_asks_once_and_trims_the_reply(self) -> None:
        completions = FakeCompletions()
        client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        result = Digester(client, "my-deployment").digest()
        self.assertEqual(result.text, "Two rows were skipped.")
        self.assertEqual((result.input_tokens, result.output_tokens), (12, 4))
        self.assertEqual(len(completions.calls), 1)
        self.assertEqual(completions.calls[0]["model"], "my-deployment")
        self.assertEqual(completions.calls[0]["messages"], [{"role": "user", "content": PROMPT}])


class SettingsTest(unittest.TestCase):
    def test_base_url_is_the_resource_endpoint_plus_v1(self) -> None:
        settings = Settings("https://res.example.com", "key", "dep", 0, 30.0)
        self.assertEqual(settings.base_url, "https://res.example.com/openai/v1/")


if __name__ == "__main__":
    unittest.main()
