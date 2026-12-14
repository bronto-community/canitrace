import unittest
from types import SimpleNamespace

from tips.service import PROMPT, Gardener


class FakeAgent:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def run_sync(self, prompt: str) -> SimpleNamespace:
        self.prompts.append(prompt)
        return SimpleNamespace(
            output=" Keep it away from cold windows. ",
            response=SimpleNamespace(
                model_name="test-model-1",
                usage=SimpleNamespace(input_tokens=12, output_tokens=4),
            ),
        )


class GardenerTest(unittest.TestCase):
    def test_tip_asks_once_and_trims_the_reply(self) -> None:
        agent = FakeAgent()
        tip = Gardener(agent).tip()
        self.assertEqual(tip.text, "Keep it away from cold windows.")
        self.assertEqual((tip.input_tokens, tip.output_tokens), (12, 4))
        self.assertEqual(agent.prompts, [PROMPT])


if __name__ == "__main__":
    unittest.main()
