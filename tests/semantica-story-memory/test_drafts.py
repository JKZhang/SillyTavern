"""Exercises durable queue and real transactional journal append without any model call."""
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "semantica-story-memory"))
import drafts
import memory


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "drafts.sqlite"
        self.scope = ["group", "cast", "branch"]
        self.anchor = "a" * 64
        self.candidate = {"classification": "claim", "text": "角色声称门已关。", "quote": "门已关"}

    def call(self, action, **options):
        return memory.dispatch(self.database, "drafts", {"scope": self.scope, "anchors": [self.anchor],
                                                          "action": action, **options})

    def reserve(self):
        return self.call("reserve", anchor=self.anchor, index=0)

    def draft_ready(self):
        draft = self.reserve()["draft"]
        return self.call("complete", id=draft["id"], lease=draft["lease"],
                         candidates=[{**self.candidate, "classification": "confirmed"}, self.candidate])["draft"]

    def test_lease_exclusion_retry_and_scope(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            outputs = list(executor.map(lambda _: self.reserve(), range(2)))
        self.assertEqual(sum(x["acquired"] for x in outputs), 1)
        owned, = [x["draft"] for x in outputs if x["acquired"]]
        duplicate, = [x["draft"] for x in outputs if not x["acquired"]]
        self.assertNotIn("lease", duplicate)
        self.assertNotIn("lease", self.call("list")["drafts"][0])
        self.assertEqual(self.call("list", anchors=["b" * 64])["drafts"], [])
        self.assertEqual(self.call("list", scope=["group", "cast", "other"])["drafts"], [])
        with patch.object(drafts.time, "time", return_value=owned["expires"] + 1):
            newer = self.call("retry", id=owned["id"])["draft"]
            self.assertNotEqual(newer["lease"], owned["lease"])
            with self.assertRaisesRegex(ValueError, "lease"):
                self.call("complete", id=owned["id"], lease=owned["lease"], candidates=[self.candidate])
            self.call("fail", id=newer["id"], lease=newer["lease"])
        last = self.call("retry", id=owned["id"])["draft"]
        self.call("fail", id=last["id"], lease=last["lease"])
        with self.assertRaisesRegex(ValueError, "cannot be retried"):
            self.call("retry", id=owned["id"])

    def test_reject_approve_and_idempotency(self):
        draft = self.draft_ready()
        candidate = draft["candidates"][0]
        event = {"id": candidate["event_id"], "kind": "establish", "fact": candidate["event_id"],
                 "knowers": ["a.png"], "text": "Confirmed by human.", "anchor": self.anchor,
                 "evidence": {"quote": candidate["quote"]}}
        body = {"scope": self.scope, "anchors": [self.anchor], "events": [event],
                "draft_review": {"id": draft["id"], "candidate_index": 0}}
        with self.assertRaisesRegex(ValueError, "Publish"):
            self.call("consume", id=draft["id"], candidate_index=0)
        claim = draft["candidates"][1]
        with self.assertRaisesRegex(ValueError, "Only a confirmed candidate"):
            memory.dispatch(self.database, "append", {**body, "events": [{**event, "id": claim["event_id"]}],
                            "draft_review": {"id": draft["id"], "candidate_index": 1}})
        self.call("reject", id=draft["id"], candidate_index=1)
        with self.assertRaisesRegex(ValueError, "original evidence"):
            memory.dispatch(self.database, "append", {**body, "events": [{**event, "evidence": {"quote": "Other evidence"}}]})
        self.assertEqual(memory.dispatch(self.database, "append", body), {"added": 1})
        self.assertEqual(memory.dispatch(self.database, "append", body), {"added": 0})
        self.assertEqual(self.call("list")["drafts"], [])
        final = self.call("consume", id=draft["id"], candidate_index=0)["draft"]
        self.assertEqual(final["state"], "completed")
        self.assertEqual(final["consumed"], [0])
        self.assertEqual(final["rejected"], [1])

    def test_dismiss_prevents_publication_and_clears_generated_content(self):
        draft = self.draft_ready()
        self.assertEqual(self.call("dismiss", ids=[draft["id"]]), {"dismissed": 1})
        discarded = self.reserve()["draft"]
        self.assertEqual(discarded["candidates"], [])
        self.assertEqual(discarded["state"], "dismissed")
        event = {"id": draft["candidates"][0]["event_id"], "kind": "establish", "fact": "fs",
                 "knowers": ["a.png"], "text": "Stale.", "anchor": self.anchor}
        with self.assertRaisesRegex(ValueError, "no longer"):
            memory.dispatch(self.database, "append", {"scope": self.scope, "anchors": [self.anchor], "events": [event],
                            "draft_review": {"id": draft["id"], "candidate_index": 0}})

    def test_dismissed_draft_keeps_deduplication_but_frees_active_capacity(self):
        with patch.object(drafts, "MAX_DRAFTS", 1):
            first = self.reserve()["draft"]
            next_anchor = "b" * 64
            with self.assertRaisesRegex(ValueError, "active draft limit"):
                self.call("reserve", anchors=[next_anchor], anchor=next_anchor, index=0)
            self.call("dismiss", ids=[first["id"]])
            second = self.call("reserve", anchors=[next_anchor], anchor=next_anchor, index=0)
            self.assertTrue(second["acquired"])
            self.assertFalse(self.reserve()["acquired"])

    def test_daily_limit(self):
        with patch.object(drafts, "DAILY_LIMIT", 1):
            self.reserve()
            with self.assertRaisesRegex(ValueError, "daily extraction"):
                self.call("reserve", anchors=["b" * 64], anchor="b" * 64, index=0)


if __name__ == "__main__":
    unittest.main()
