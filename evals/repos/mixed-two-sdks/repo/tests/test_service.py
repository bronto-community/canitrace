import unittest
from types import SimpleNamespace

from notes.service import PROMPT, AnthropicNotes, OpenAINotes


class FakeCompletions:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            model="test-model-1",
            choices=[SimpleNamespace(message=SimpleNamespace(content=" Good morning! "))],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4),
        )


class FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            model="test-model-2",
            content=[SimpleNamespace(type="text", text=" Good morning! ")],
            usage=SimpleNamespace(input_tokens=10, output_tokens=3),
        )


class NotesTest(unittest.TestCase):
    def test_openai_asks_once_and_trims_the_reply(self) -> None:
        completions = FakeCompletions()
        client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        note = OpenAINotes(client, "test-model").note()
        self.assertEqual(note.text, "Good morning!")
        self.assertEqual((note.input_tokens, note.output_tokens), (12, 4))
        self.assertEqual(len(completions.calls), 1)
        self.assertEqual(completions.calls[0]["messages"], [{"role": "user", "content": PROMPT}])

    def test_anthropic_asks_once_and_trims_the_reply(self) -> None:
        messages = FakeMessages()
        note = AnthropicNotes(SimpleNamespace(messages=messages), "test-model", 64).note()
        self.assertEqual(note.text, "Good morning!")
        self.assertEqual((note.input_tokens, note.output_tokens), (10, 3))
        self.assertEqual(len(messages.calls), 1)
        self.assertEqual(messages.calls[0]["max_tokens"], 64)


if __name__ == "__main__":
    unittest.main()
