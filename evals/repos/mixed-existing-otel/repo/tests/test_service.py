import unittest
from types import SimpleNamespace

from welcome.service import PROMPT, Welcomer


class FakeCompletions:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            model="test-model-1",
            choices=[SimpleNamespace(message=SimpleNamespace(content=" Welcome aboard! "))],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4),
        )


class WelcomerTest(unittest.TestCase):
    def test_welcome_asks_once_and_trims_the_reply(self) -> None:
        completions = FakeCompletions()
        client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        welcome = Welcomer(client, "test-model").welcome()
        self.assertEqual(welcome.text, "Welcome aboard!")
        self.assertEqual((welcome.input_tokens, welcome.output_tokens), (12, 4))
        self.assertEqual(len(completions.calls), 1)
        self.assertEqual(completions.calls[0]["model"], "test-model")
        self.assertEqual(completions.calls[0]["messages"], [{"role": "user", "content": PROMPT}])


if __name__ == "__main__":
    unittest.main()
