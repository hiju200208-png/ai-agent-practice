"""Offline tests for the shared OpenAI response boundary."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from main import OpenAIClient, _openai_output_limit


class LiveResponseTests(unittest.TestCase):
    def setUp(self):
        self.client = OpenAIClient.__new__(OpenAIClient)
        self.client.model = "test-model"
        self.client.client = Mock()
        self.create = self.client.client.responses.create
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def response(self, text="plan", status="completed", reason=None):
        self.create.return_value = SimpleNamespace(
            output_text=text, status=status, model="test-model",
            incomplete_details=SimpleNamespace(reason=reason) if reason else None,
            usage=SimpleNamespace(input_tokens=92, output_tokens=128,
                                  input_tokens_details=SimpleNamespace(cached_tokens=0)),
        )

    def test_complete(self):
        self.response()
        reply = self.client.ask("question")
        self.assertEqual(reply.text, "plan")
        self.assertEqual(reply.input_tokens, 92)
        self.assertEqual(reply.output_tokens, 128)
        self.create.assert_called_once_with(model="test-model", input="question",
                                            max_output_tokens=1024)

    def test_empty(self):
        self.response(text=" ")
        with self.assertRaises(ValueError):
            self.client.ask("question")

    def test_truncated(self):
        self.response(text="partial", status="incomplete", reason="max_output_tokens")
        with self.assertRaisesRegex(ValueError, "토큰"):
            self.client.ask("question")
        self.create.assert_called_once()

    def test_failed(self):
        self.response(status="failed")
        with self.assertRaises(ValueError):
            self.client.ask("question")

    def test_custom_limit(self):
        os.environ["OPENAI_MAX_OUTPUT_TOKENS"] = "2048"
        self.response()
        self.client.ask("question")
        self.assertEqual(self.create.call_args.kwargs["max_output_tokens"], 2048)

    def test_existing_shared_limit_is_preserved(self):
        os.environ["MAX_OUTPUT_TOKENS"] = "256"
        self.response()
        self.client.ask("question")
        self.assertEqual(self.create.call_args.kwargs["max_output_tokens"], 256)

    def test_openai_limit_takes_priority_over_shared_limit(self):
        os.environ["MAX_OUTPUT_TOKENS"] = "256"
        os.environ["OPENAI_MAX_OUTPUT_TOKENS"] = "2048"
        self.response()
        self.client.ask("question")
        self.assertEqual(self.create.call_args.kwargs["max_output_tokens"], 2048)

    def test_invalid_limit(self):
        for value in ("0", "8193", "bad"):
            with self.subTest(value=value):
                os.environ["OPENAI_MAX_OUTPUT_TOKENS"] = value
                with self.assertRaises(ValueError):
                    self.client.ask("question")
        self.create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
