import unittest
from types import SimpleNamespace

from slogan.service import PROMPT, Coiner


class FakeChatModel:
    def __init__(self) -> None:
        self.calls: list[object] = []

    def invoke(self, messages: object) -> SimpleNamespace:
        self.calls.append(messages)
        return SimpleNamespace(
            content=" Borrow, mend, share. ",
            response_metadata={"model_name": "test-model-1"},
            usage_metadata={"input_tokens": 12, "output_tokens": 4},
        )


class CoinerTest(unittest.TestCase):
    def test_slogan_asks_once_and_trims_the_reply(self) -> None:
        chat_model = FakeChatModel()
        slogan = Coiner(chat_model).slogan()
        self.assertEqual(slogan.text, "Borrow, mend, share.")
        self.assertEqual((slogan.input_tokens, slogan.output_tokens), (12, 4))
        self.assertEqual(chat_model.calls, [[("user", PROMPT)]])


if __name__ == "__main__":
    unittest.main()
