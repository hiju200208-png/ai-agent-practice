import asyncio
import unittest
from pydantic import ValidationError
from lesson17_lab import PROMPT, CHAIN, STREAM, QUESTIONS, Answer, direct, structured, async_run

class Lesson17Tests(unittest.TestCase):
    def test_roles(self):
        self.assertEqual([m.type for m in PROMPT.invoke({"question":QUESTIONS[0]}).to_messages()], ["system","human"])
    def test_direct_equivalence(self):
        for q in QUESTIONS:
            self.assertEqual(CHAIN.invoke({"question":q}), direct(q))
    def test_structure(self):
        self.assertEqual(structured(QUESTIONS[0]).sources, ["FALL-01"])
        self.assertTrue(structured("날씨").abstained)
    def test_invalid(self):
        with self.assertRaises(ValidationError):
            Answer.model_validate({"answer":"8개","abstained":"false"})
    def test_no_sources(self):
        with self.assertRaises(ValidationError):
            Answer(answer="8개", sources=[], abstained=False)
    def test_batch(self):
        self.assertEqual(CHAIN.batch([{"question":q} for q in QUESTIONS]), [direct(q) for q in QUESTIONS])
    def test_async(self):
        self.assertEqual(asyncio.run(async_run()), [direct(q) for q in QUESTIONS])
    def test_stream(self):
        parts=list(STREAM.stream({"question":QUESTIONS[0]}))
        self.assertGreater(len(parts),1)
        self.assertEqual("".join(parts),"8개")
