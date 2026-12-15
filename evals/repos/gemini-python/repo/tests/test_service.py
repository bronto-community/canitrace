import unittest
from types import SimpleNamespace

from plants.service import PROMPT, Gardener


class FakeModels:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def generate_content(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            text=" Water less. ",
            model_version="test-model-1",
            usage_metadata=SimpleNamespace(prompt_token_count=12, candidates_token_count=4),
        )


class GardenerTest(unittest.TestCase):
    def test_tip_asks_once_and_trims_the_reply(self) -> None:
        models = FakeModels()
        client = SimpleNamespace(models=models)
        tip = Gardener(client, "test-model", 32).tip()
        self.assertEqual(tip.text, "Water less.")
        self.assertEqual((tip.input_tokens, tip.output_tokens), (12, 4))
        self.assertEqual(len(models.calls), 1)
        self.assertEqual(models.calls[0]["model"], "test-model")
        self.assertEqual(models.calls[0]["contents"], PROMPT)
        self.assertEqual(models.calls[0]["config"].max_output_tokens, 32)


if __name__ == "__main__":
    unittest.main()
