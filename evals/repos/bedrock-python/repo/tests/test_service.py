import unittest

from captions.service import PROMPT, Captioner


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def converse(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(kwargs)
        return {
            "output": {"message": {"role": "assistant", "content": [{"text": " First light. "}]}},
            "usage": {"inputTokens": 12, "outputTokens": 4},
        }


class CaptionerTest(unittest.TestCase):
    def test_caption_asks_once_and_trims_the_reply(self) -> None:
        client = FakeClient()
        caption = Captioner(client, "test-model", 32).caption()
        self.assertEqual(caption.text, "First light.")
        self.assertEqual((caption.input_tokens, caption.output_tokens), (12, 4))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["modelId"], "test-model")
        self.assertEqual(client.calls[0]["inferenceConfig"], {"maxTokens": 32})
        self.assertEqual(
            client.calls[0]["messages"], [{"role": "user", "content": [{"text": PROMPT}]}]
        )


if __name__ == "__main__":
    unittest.main()
