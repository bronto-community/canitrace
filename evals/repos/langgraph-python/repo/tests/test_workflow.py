import unittest
from types import SimpleNamespace

from flyer.workflow import PROMPT, headline


class FakeChatModel:
    def __init__(self) -> None:
        self.calls: list[object] = []

    def invoke(self, messages: object) -> SimpleNamespace:
        self.calls.append(messages)
        return SimpleNamespace(
            content=" Bake it, share it. ",
            response_metadata={"model_name": "test-model-1"},
            usage_metadata={"input_tokens": 13, "output_tokens": 5},
        )


class WorkflowTest(unittest.TestCase):
    def test_headline_asks_once_and_trims_the_reply(self) -> None:
        chat_model = FakeChatModel()
        result = headline(chat_model)
        self.assertEqual(result.text, "Bake it, share it.")
        self.assertEqual((result.input_tokens, result.output_tokens), (13, 5))
        self.assertEqual(chat_model.calls, [[("user", PROMPT)]])


if __name__ == "__main__":
    unittest.main()
