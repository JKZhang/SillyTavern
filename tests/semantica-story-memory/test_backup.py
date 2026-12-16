"""Local v0.4 profile maintenance regressions. Only uses disposable profiles."""
import hashlib
import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "semantica-story-memory"))
from backup import FORMAT, JOURNAL, MANIFEST, SNAPSHOT_KEY, backup, cleanup, restore
from memory import dispatch, projection, scope


PREFIX = "a" * 64
NEXT = "b" * 64


class ProfileMaintenance(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.profile = self.root / "profile"
        self.profile.mkdir()
        for dirname in ("chats", "group chats", "groups", "characters", "worlds"):
            (self.profile / dirname).mkdir()
        self.archive = self.root / "story.zip"
        self.db = self.profile / JOURNAL
        self.parent = ["group", "42", "主线"]
        self.event = {"id": "key-1", "kind": "establish", "fact": "key",
                      "text": "钥匙藏在钟里。", "knowers": ["侦探.png"],
                      "source": "现场记录", "anchor": PREFIX}
        dispatch(self.db, "append", {"scope": self.parent, "anchors": [PREFIX], "events": [self.event]})

    def write(self, name, content):
        path = self.profile / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def chat(self, name, snapshot=None):
        metadata = {"semantica-story-memory": True}
        if snapshot is not None:
            metadata[SNAPSHOT_KEY] = snapshot
        rows = ({"chat_metadata": metadata}, {"name": "旁白", "mes": "第一幕。"})
        return self.write(name, "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n")

    def fork(self, name, parent=None):
        source = parent or self.parent
        target = [*source[:2], name, str(uuid4())]
        result = dispatch(self.db, "fork", {"scope": source, "target": target, "anchors": [PREFIX]})
        self.assertEqual(result["copied"], 1)
        return target

    def sql(self, sql, params=(), file=None):
        with closing(sqlite3.connect(file or self.db)) as connection:
            return connection.execute(sql, params).fetchall()

    def test_round_trip_chat_card_world_and_sqlite_branch_isolation(self):
        child = self.fork("分支")
        self.chat("group chats/主线.jsonl")
        self.chat("group chats/分支.jsonl", child[3])
        self.chat("chats/侦探/独白.jsonl")
        self.write("groups/42.json", '{"id":"42","chats":["主线","分支"],"chat_id":"主线"}')
        self.write("worlds/story.json", '{"entries":{}}')
        self.write("characters/侦探.png", "synthetic card")
        self.write("secrets.json", '{"api_key":"must-stay-out"}')
        self.write("settings.json", '{"config":"must-stay-out"}')
        self.write("extensions/example/unrelated.json", "{}")
        self.write("characters/subdir/unrelated.json", "{}")

        disclosure = {"id": "disclosure", "kind": "share", "fact": "key", "revision": self.event["id"],
                      "knowers": ["队长.png"], "source": "仅分支", "anchor": NEXT}
        dispatch(self.db, "append", {"scope": child, "anchors": [PREFIX, NEXT], "events": [disclosure]})
        result = backup(self.profile, self.archive)
        self.assertTrue(result["contains_journal"])
        with zipfile.ZipFile(self.archive) as stored:
            self.assertEqual(set(stored.namelist()), {
                MANIFEST, JOURNAL, "group chats/主线.jsonl", "group chats/分支.jsonl", "chats/侦探/独白.jsonl",
                "groups/42.json", "characters/侦探.png", "worlds/story.json",
            })
        fetched = self.root / "restored"
        self.assertEqual(restore(self.archive, fetched), {"files": 7, "contains_journal": True})
        self.assertEqual((fetched / "group chats/分支.jsonl").read_bytes(),
                         (self.profile / "group chats/分支.jsonl").read_bytes())
        restored_db = fetched / JOURNAL
        for table in ("journal", "fork_receipt", "publication"):
            self.assertEqual(self.sql(f"SELECT * FROM {table}"), self.sql(f"SELECT * FROM {table}", file=restored_db))
        for branch, expected_knowers in ((self.parent, {"侦探.png"}), (child, {"侦探.png", "队长.png"})):
            records = self.sql("SELECT event FROM journal WHERE branch=? ORDER BY seq", (scope(branch),), restored_db)
            facts, _, _ = projection([json.loads(row[0]) for row in records], {PREFIX, NEXT})
            self.assertEqual(set(facts["key"][1]), expected_knowers)

    def test_archive_and_profile_destinations_are_never_overwritten(self):
        backup(self.profile, self.archive)
        original = self.archive.read_bytes()
        with self.assertRaisesRegex(ValueError, "already exists"):
            backup(self.profile, self.archive)
        self.assertEqual(self.archive.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "nonexistent"):
            restore(self.archive, self.profile)
        self.assertTrue(self.db.exists())

    def tampered(self, name, *, payload=b"not the declared contents", mode=0o600):
        archive = self.root / "tampered.zip"
        manifest = {"format": FORMAT, "version": 1,
                    "files": {name: {"size": len(payload), "sha256": hashlib.sha256(b"different").hexdigest()}}}
        entry = zipfile.ZipInfo(name)
        entry.create_system = 3
        entry.external_attr = mode << 16
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr(entry, payload)
            output.writestr(MANIFEST, json.dumps(manifest))
        return archive

    def test_restore_rejects_unsupported_entries_and_cleans_partial_restore(self):
        for filename, mode in (
            ("../secrets.json", 0o600),
            ("chats/../bad.jsonl", 0o600),
            ("secrets.json", 0o600),
            ("characters/NUL.png", 0o600),
            ("characters/linked.png", stat.S_IFLNK | 0o600),
            ("group chats/valid-path.jsonl", 0o600),  # Valid path with an invalid checksum.
        ):
            with self.subTest(filename=filename):
                archive = self.tampered(filename, mode=mode)
                new_profile = self.root / "fresh"
                with self.assertRaises(ValueError):
                    restore(archive, new_profile)
                self.assertFalse(new_profile.exists())

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlink support")
    def test_backup_rejects_a_symlink_to_data_outside_profile(self):
        external = self.root / "outside"
        external.write_text("Do not include.", encoding="utf-8")
        (self.profile / "characters" / "linked.json").symlink_to(external)
        with self.assertRaisesRegex(ValueError, "symlink"):
            backup(self.profile, self.archive)
        self.assertFalse(self.archive.exists())

    def test_cleanup_dry_run_only_removes_receipt_backed_unreferenced_ids_after_confirmation(self):
        live = self.fork("分支")
        orphan = self.fork("failed-save")
        intermediate = self.fork("missing-parent-but-child-still-exists")
        nested = self.fork("active-descendant", parent=intermediate)
        # Rename the live chat without rewriting the journal; the UUID still protects its records.
        self.chat("group chats/主线.jsonl")
        self.chat("group chats/已重命名分支.jsonl", live[3])
        self.chat("group chats/active-descendant.jsonl", nested[3])
        self.assertEqual(len(self.sql("SELECT * FROM journal")), 5)
        result = cleanup(self.profile)
        self.assertEqual(result["orphan_scopes"], [orphan])
        self.assertFalse(result["applied"])
        self.assertEqual(len(self.sql("SELECT * FROM journal")), 5)
        with self.assertRaisesRegex(ValueError, "confirmed"):
            cleanup(self.profile, apply=True)
        self.chat("group chats/found-original.jsonl", orphan[3])
        with self.assertRaisesRegex(ValueError, "changed"):
            cleanup(self.profile, apply=True, confirm=result["confirm"])
        (self.profile / "group chats" / "found-original.jsonl").unlink()
        self.assertTrue(cleanup(self.profile, apply=True, confirm=result["confirm"])["applied"])
        self.assertEqual(len(self.sql("SELECT * FROM journal")), 4)
        for table in ("journal", "publication", "fork_receipt"):
            self.assertFalse(self.sql(f"SELECT 1 FROM {table} WHERE branch=?", (scope(orphan),)))
        self.assertEqual(cleanup(self.profile)["snapshots"], 0)

    def test_cleanup_stops_when_a_legacy_header_is_unreadable(self):
        self.fork("unlinked")
        self.write("group chats/damaged.jsonl", "not a JSON header")
        with self.assertRaisesRegex(ValueError, "cleanup stopped"):
            cleanup(self.profile)
        self.assertEqual(len(self.sql("SELECT * FROM journal")), 2)

    def test_legacy_journal_without_fork_tables_is_backed_up_and_left_unchanged(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DROP TABLE fork_receipt")
            db.execute("DROP TABLE publication")
        self.assertEqual(cleanup(self.profile)["snapshots"], 0)
        backup(self.profile, self.archive)
        new_profile = self.root / "legacy"
        restore(self.archive, new_profile)
        self.assertEqual(self.sql("SELECT * FROM journal"), self.sql("SELECT * FROM journal", file=new_profile / JOURNAL))

    def test_archive_omits_transient_draft_tables_and_unallocated_draft_text(self):
        sentinel = "DRAFT-ONLY-MARKER-0392"
        with closing(sqlite3.connect(self.db)) as db, db:
            for table in ("story_draft", "story_draft_start"):
                db.execute(f"CREATE TABLE {table} (value TEXT)")
                db.execute(f"INSERT INTO {table} VALUES (?)", (sentinel,))
        backup(self.profile, self.archive)
        self.assertEqual(self.sql("SELECT value FROM story_draft"), [(sentinel,)])
        with zipfile.ZipFile(self.archive) as archive:
            self.assertNotIn(sentinel.encode(), archive.read(JOURNAL))
        fresh = self.root / "fresh"
        restore(self.archive, fresh)
        tables = self.sql("SELECT name FROM sqlite_master WHERE type='table'", file=fresh / JOURNAL)
        self.assertNotIn(("story_draft",), tables)
        self.assertNotIn(("story_draft_start",), tables)
        self.assertEqual(self.sql("SELECT * FROM journal"), self.sql("SELECT * FROM journal", file=fresh / JOURNAL))

    def test_empty_profile_is_portable_without_creating_a_journal(self):
        self.db.unlink()
        self.assertEqual(cleanup(self.profile)["snapshots"], 0)
        self.assertFalse(self.db.exists())
        self.assertFalse(backup(self.profile, self.archive)["contains_journal"])
        new_profile = self.root / "empty"
        self.assertFalse(restore(self.archive, new_profile)["contains_journal"])
        self.assertTrue((new_profile / "group chats").is_dir())
        self.assertFalse((new_profile / JOURNAL).exists())


if __name__ == "__main__":
    unittest.main()
