
import json
import unittest
from pathlib import Path
import tempfile

from assistant_core import triage as T


class ClassifyTests(unittest.TestCase):
    def free(self, q, **kw):
        self.assertEqual(T.classify(q, **kw)[0], "free", q)

    def remy(self, q, **kw):
        self.assertEqual(T.classify(q, **kw)[0], "remy", q)

    def test_simple(self):
        self.free("What is the difference between a metaphor and a simile?")
        self.free("Why is the sky blue?")
        self.free("Define perseverance")
        self.free("Explain grace briefly")

    def test_escalations(self):
        self.remy("Ask Remy to check my Obsidian vault and summarize my James commentary notes")
        self.remy("Please add milk to my shopping list")
        self.remy("Research the history of the printing press in depth")
        self.remy("What does the Greek word agape mean?")
        self.remy("Explain James 1:19")
        self.remy("What is in my notes about gardening?")
        self.remy("Email Cristin the schedule")
        self.remy("hello there friend")
        self.remy("What is grace?", edit=True)
        self.remy("What is grace?", vault_qa=True)
        self.remy("why " * 120)

    def test_greek(self):
        self.remy("What does \u03b1\u03b3\u03b1\u03c0\u03b7 mean?")

    def test_followups(self):
        self.free("And what about a simile?", has_history=True)
        self.free("Can you explain that more simply?", has_history=True)
        self.free("Tell me more", has_history=True)
        self.remy("And can you add that to my note?", has_history=True)
        self.remy("Can you research that more deeply?", has_history=True)
        self.remy("Ask Remy about that", has_history=True)


class FakeTransport:
    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    def __call__(self, provider, payload):
        self.calls.append(provider)
        r = self.replies.get(provider)
        if isinstance(r, Exception):
            raise r
        return r


class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.counter = T.Counter(Path(self.tmp.name) / "c.json")
        self._lock = T.LOCK_FILE
        T.LOCK_FILE = Path(self.tmp.name) / "l.lock"

    def tearDown(self):
        T.LOCK_FILE = self._lock
        self.tmp.cleanup()

    def keys(self):
        return {"groq": "k", "nvidia": "k", "gemini": "k"}

    def test_groq_first(self):
        tr = FakeTransport({"groq": "A metaphor says X is Y."})
        reply, prov, _ = T.answer_with_free_ai("q", private=False, keys=self.keys(), counter=self.counter, transport=tr)
        self.assertEqual(prov, "groq")
        self.assertEqual(self.counter.snapshot()["groq"]["count"], 1)

    def test_private_never_falls_to_nvidia_or_gemini(self):
        tr = FakeTransport({"groq": T.ProviderError("http", 500), "nvidia": "n", "gemini": "g"})
        reply, prov, detail = T.answer_with_free_ai("q", private=True, keys=self.keys(), counter=self.counter, transport=tr)
        self.assertIsNone(reply)
        self.assertEqual(tr.calls, ["groq"])

    def test_nonprivate_fallback_order(self):
        tr = FakeTransport({"groq": T.ProviderError("http", 500), "nvidia": T.ProviderError("http", 500), "gemini": "g"})
        reply, prov, _ = T.answer_with_free_ai("q", private=False, keys=self.keys(), counter=self.counter, transport=tr)
        self.assertEqual((reply, prov), ("g", "gemini"))
        self.assertEqual(tr.calls, ["groq", "nvidia", "gemini"])

    def test_429_retries_once_then_falls_through(self):
        tr = FakeTransport({"groq": T.ProviderError("http", 429, 0.01), "nvidia": "n"})
        slept = []
        reply, prov, _ = T.answer_with_free_ai("q", private=False, keys=self.keys(), counter=self.counter,
                                               transport=tr, sleep=slept.append)
        self.assertEqual(prov, "nvidia")
        self.assertEqual(tr.calls, ["groq", "groq", "nvidia"])
        self.assertEqual(len(slept), 1)

    def test_escalate_reply(self):
        tr = FakeTransport({"groq": "ESCALATE"})
        reply, prov, detail = T.answer_with_free_ai("q", private=False, keys=self.keys(), counter=self.counter, transport=tr)
        self.assertIsNone(reply)
        self.assertIn("escalate", detail)

    def test_daily_budget(self):
        self.counter._save({"date": T._today(), "providers": {"groq": {
            "count": T.PROVIDERS["groq"]["rpd"], "events": [], "cooldown_until": 0}}})
        ok, why = self.counter.reserve("groq", 10)
        self.assertFalse(ok)
        self.assertIn("daily", why)

    def test_rpm_budget(self):
        for _ in range(T.PROVIDERS["groq"]["rpm"]):
            self.assertTrue(self.counter.reserve("groq", 10)[0])
        self.assertFalse(self.counter.reserve("groq", 10)[0])


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.counter = T.Counter(Path(self.tmp.name) / "c.json")
        self._lock = T.LOCK_FILE
        T.LOCK_FILE = Path(self.tmp.name) / "l.lock"

    def tearDown(self):
        T.LOCK_FILE = self._lock
        self.tmp.cleanup()

    def test_free(self):
        tr = FakeTransport({"groq": "Short answer."})
        r = T.triage("What is a simile?", counter=self.counter, transport=tr)
        self.assertEqual(r["route"], "free")
        self.assertEqual(r["provider"], "groq")

    def test_remy(self):
        r = T.triage("Ask Remy to fix my vault", counter=self.counter, transport=FakeTransport({}))
        self.assertEqual(r["route"], "remy")

    def test_followup_history_passed(self):
        seen = {}
        def tr(provider, payload):
            seen["msgs"] = payload["messages"]
            return "An example: ..."
        hist = [{"role": "user", "content": "What is a metaphor?"}, {"role": "assistant", "content": "A metaphor..."}]
        r = T.triage("Can you give an example?", history=hist, counter=self.counter, transport=tr)
        self.assertEqual(r["route"], "free")
        self.assertTrue(any(m["content"] == "What is a metaphor?" for m in seen["msgs"]))

    def test_privacy(self):
        self.assertTrue(T.is_private_request(True))
        self.assertTrue(T.is_private_request(False, "08 - Work/Plan.md"))
        self.assertTrue(T.is_private_request(False, "00 - Private/x.md"))
        self.assertTrue(T.is_private_request(False, "Notes/a.md", ["00 - Private/b.md"]))
        self.assertFalse(T.is_private_request(False, "Notes/a.md"))
        self.assertTrue(T.is_private_request(False, "Notes/a.md", note_private_fn=lambda p: True))

    def test_disabled(self):
        import os
        os.environ["LOREMASTER_TRIAGE"] = "0"
        try:
            self.assertEqual(T.triage("What is a simile?")["route"], "remy")
        finally:
            del os.environ["LOREMASTER_TRIAGE"]


if __name__ == "__main__":
    unittest.main()

