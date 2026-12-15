import unittest
from types import SimpleNamespace

from tagline.service import PROMPT, Writer


class FakeChatModel:
    def __init__(self) -> None:
        self.calls: list[object] = []

    def invoke(self, messages: object) -> SimpleNamespace:
        self.calls.append(messages)
        return SimpleNamespace(
            content=" Grow together. ",
            response_metadata={"model_name": "test-model-1"},
            usage_metadata={"input_tokens": 12, "output_tokens": 4},
        )


class WriterTest(unittest.TestCase):
    def test_tagline_asks_once_and_trims_the_reply(self) -> None:
        chat_model = FakeChatModel()
        tagline = Writer(chat_model).tagline()
        self.assertEqual(tagline.text, "Grow together.")
        self.assertEqual((tagline.input_tokens, tagline.output_tokens), (12, 4))
        self.assertEqual(chat_model.calls, [[("user", PROMPT)]])


if __name__ == "__main__":
    unittest.main()
