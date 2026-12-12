import unittest

from tests.helpers import *  # noqa: F401,F403
from repomemguard.records import MemoryRecord, RecordError
from repomemguard.scoring import Bm25, decayed_confidence, estimate_tokens, tokenize


class ScoringTests(unittest.TestCase):
    def test_tokenize_synonyms_and_camel(self):
        self.assertEqual(tokenize("Bump timeout"), ["increase", "timeout"])
        self.assertIn("retry", tokenize("rerun it"))
        self.assertEqual(tokenize("checkoutService"), ["checkout", "service"])

    def test_tokenize_drops_numbers_and_stopwords(self):
        self.assertEqual(tokenize("the 60 and 120"), [])

    def test_bm25_ranks_relevant_first(self):
        idx = Bm25([tokenize("timezone utc invoice"), tokenize("vat rounding decimal")])
        q = tokenize("utc invoice bug")
        self.assertGreater(idx.score(q, 0), idx.score(q, 1))

    def test_coverage_bounds(self):
        idx = Bm25([tokenize("alpha beta"), tokenize("gamma")])
        self.assertAlmostEqual(idx.weighted_coverage(tokenize("alpha beta"), 0), 1.0)
        self.assertEqual(idx.weighted_coverage([], 0), 0.0)

    def test_decay_half_life(self):
        self.assertAlmostEqual(decayed_confidence(1.0, "handoff", 14), 0.5)
        self.assertGreater(decayed_confidence(1.0, "standard", 14), 0.98)
        self.assertEqual(decayed_confidence(0.8, "fix", -5), 0.8)

    def test_estimate_tokens(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd" * 10), 10)


class RecordTests(unittest.TestCase):
    def test_validate_rejects_bad_kind(self):
        with self.assertRaises(RecordError):
            MemoryRecord(kind="rumor", title="x", body="").validate()

    def test_validate_rejects_empty_title_and_bad_conf(self):
        with self.assertRaises(RecordError):
            MemoryRecord(kind="fix", title="  ", body="").validate()
        with self.assertRaises(RecordError):
            MemoryRecord(kind="fix", title="t", body="", confidence=1.5).validate()

    def test_validate_normalizes_tags(self):
        r = MemoryRecord(kind="fix", title="t", body="", tags=["B", "a", "b", " "]).validate()
        self.assertEqual(r.tags, ["a", "b"])

    def test_meko_roundtrip_with_metadata(self):
        r = MemoryRecord(kind="deadend", title="No retries", body="It hides bugs", tags=["flake"],
                         files=["a.py"], agent_id="cursor", session_id="s9").validate()
        back = MemoryRecord.from_meko(r.to_meko_text(), r.to_metadata())
        self.assertEqual((back.kind, back.title, back.id, back.agent_id, back.files),
                         ("deadend", "No retries", r.id, "cursor", ["a.py"]))

    def test_meko_roundtrip_from_text_only(self):
        r = MemoryRecord(kind="decision", title="ADR-1 use UTC", body="Body", tags=["adr"], files=["x.py"])
        back = MemoryRecord.from_meko(r.to_meko_text(), None, agent_id="claude", memory_id="m1")
        self.assertEqual((back.kind, back.title, back.body, back.tags, back.files, back.id),
                         ("decision", "ADR-1 use UTC", "Body", ["adr"], ["x.py"], "m1"))

    def test_foreign_memory_ignored(self):
        self.assertIsNone(MemoryRecord.from_meko("User likes beaches", {}))


if __name__ == "__main__":
    unittest.main()
