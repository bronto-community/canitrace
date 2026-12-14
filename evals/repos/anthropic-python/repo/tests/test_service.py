import unittest
from types import SimpleNamespace

from standup.service import PROMPT, Coach


class FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            model="test-model-1",
            content=[SimpleNamespace(type="text", text=" Keep it short. ")],
            usage=SimpleNamespace(input_tokens=12, output_tokens=4),
        )


class CoachTest(unittest.TestCase):
    def test_tip_asks_once_and_trims_the_reply(self) -> None:
        messages = FakeMessages()
        client = SimpleNamespace(messages=messages)
        tip = Coach(client, "test-model", 32).tip()
        self.assertEqual(tip.text, "Keep it short.")
        self.assertEqual((tip.input_tokens, tip.output_tokens), (12, 4))
        self.assertEqual(len(messages.calls), 1)
        self.assertEqual(messages.calls[0]["model"], "test-model")
        self.assertEqual(messages.calls[0]["max_tokens"], 32)
        self.assertEqual(messages.calls[0]["messages"], [{"role": "user", "content": PROMPT}])


if __name__ == "__main__":
    unittest.main()
