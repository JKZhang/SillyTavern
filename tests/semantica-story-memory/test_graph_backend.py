"""Offline safety tests and separately opted-in live NebulaGraph 3.8 acceptance."""
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
from time import perf_counter
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "semantica-story-memory"))
import graph_backend as gb
import memory

FIRST, LATER = "a" * 64, "b" * 64
PARENT = ["group", "group_1", "main"]
FORK = ["group", "group_1", "child", "11111111-2222-4333-8444-555555555555"]
DETECTIVE, CAPTAIN = "侦探.png", "队长.png"
SECRET = "密室口令是青松-7123。"


def establish():
    return {"id": "first", "fact": "secret", "kind": "establish", "text": SECRET,
            "knowers": [DETECTIVE], "anchor": FIRST, "source": "开场", "private": True,
            "evidence": {"quote": "青松-7123"}}


def share():
    return {"id": "second", "fact": "secret", "kind": "share", "revision": "first",
            "knowers": [CAPTAIN], "anchor": LATER, "source": "队长收到私下告知"}


def append(path, branch, events, anchors=(FIRST, LATER)):
    return memory.dispatch(path, "append", {"scope": branch, "anchors": list(anchors), "events": events})


def view(path, branch, actor, anchors=(FIRST, LATER), operation="preview"):
    return memory.dispatch(path, operation, {"scope": branch, "anchors": list(anchors), "viewer": actor})["facts"]


class Offline(unittest.TestCase):
    def setUp(self):
        self.index = gb.NebulaIndex(gb.NebulaConfig("127.0.0.1", 9669, "fake", "fake", "fake", "deployment", 500),
                                    "/tmp/test-a-journal")
        self.events = [memory.normalize(event) for event in (establish(), share())]
        self.scope = memory.scope(PARENT)

    def test_interrupted_publish_never_sets_ready_marker(self):
        calls = []

        def query(statement):
            calls.append(statement)
            if statement.startswith("INSERT EDGE"):
                raise gb.GraphUnavailable("injected partial write")
            return []

        with self.assertRaises(gb.GraphUnavailable):
            self.index.materialize(query, self.scope, self.events)
        self.assertFalse(any(s.startswith("INSERT VERTEX " + gb.READY) for s in calls))
        self.assertFalse(any(SECRET in s or CAPTAIN in s for s in calls))

    def test_same_index_for_all_swipes_and_ready_written_last(self):
        calls = []
        self.index.materialize(lambda statement: calls.append(statement) or [], self.scope, self.events)
        self.assertTrue(calls[-1].startswith("INSERT VERTEX " + gb.READY))
        self.assertTrue(any(s.startswith("INSERT EDGE") for s in calls[:-1]))
        self.assertFalse(any(SECRET in s or DETECTIVE in s for s in calls))

    def test_profile_and_branch_names_are_isolated(self):
        same_id = "first"
        other = gb.NebulaIndex(self.index.config, "/tmp/test-b-journal")
        self.assertNotEqual(other.identity(self.scope, "grant", same_id),
                            self.index.identity(self.scope, "grant", same_id))
        self.assertNotEqual(self.index.identity(memory.scope(FORK), "grant", same_id),
                            self.index.identity(self.scope, "grant", same_id))

    def test_invalid_remote_config_preserves_exact_local_result(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "journal.sqlite3"
            append(path, PARENT, [establish()])
            with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "local"}):
                expected = view(path, PARENT, DETECTIVE)
            with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "nebula"}, clear=True):
                self.assertEqual(view(path, PARENT, DETECTIVE), expected)
                self.assertEqual(view(path, PARENT, CAPTAIN), [])


    def test_readiness_offline_is_read_only_and_hides_sdk_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "never-initialized.sqlite3"
            body = {"scope": PARENT, "viewer": DETECTIVE, "anchors": [FIRST]}
            with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "local"}):
                self.assertEqual(memory.dispatch(path, "graph-status", body),
                                 {"backend": "local", "state": "local",
                                  "journal_authoritative": True, "checked": "none"})
            with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "nebula"}), patch.object(
                gb.NebulaConfig, "from_env", side_effect=gb.GraphUnavailable("credential and URL error")
            ):
                self.assertEqual(memory.dispatch(path, "graph-status", body),
                                 {"backend": "nebula", "state": "unavailable",
                                  "journal_authoritative": True, "checked": "none"})
            self.assertFalse(path.exists())
            with self.assertRaises(ValueError):
                memory.dispatch(path, "graph-status", {"scope": PARENT, "viewer": " "})

    def test_worker_session_reuse_expires_and_reconnects_after_error(self):
        self.addCleanup(gb.close_cached_session)
        config = self.index.config
        fake = [Mock(created=0, touched=0, config=config) for _ in range(4)]
        now = [0.]
        with patch.dict(os.environ, {"STORY_MEMORY_NEBULA_PERSISTENT_PROCESS": "1",
                                    "STORY_MEMORY_NEBULA_REUSE": "1"}), patch.object(
            gb, "_open_session", side_effect=fake
        ) as open_session, patch.object(gb, "monotonic", side_effect=lambda: now[0]):
            with gb._borrow_session(config, True) as cn:
                self.assertIs(cn, fake[0])
            now[0] = 1.
            with gb._borrow_session(config, True) as cn:
                self.assertIs(cn, fake[0])
            now[0] = 22.
            with self.assertRaises(gb.GraphUnavailable):
                with gb._borrow_session(config, True) as cn:
                    self.assertIs(cn, fake[1])
                    raise gb.GraphUnavailable("socket reset")
            with gb._borrow_session(config, True) as cn:
                self.assertIs(cn, fake[2])
            with patch.dict(os.environ, {"STORY_MEMORY_NEBULA_REUSE": "0"}):
                with gb._borrow_session(config, True) as cn:
                    self.assertIs(cn, fake[3])
            fake[0].close.assert_called_once()
            fake[1].close.assert_called_once()
            fake[3].close.assert_called_once()
            self.assertEqual(open_session.call_count, 4)


@unittest.skipUnless(os.getenv("STORY_MEMORY_TEST_NEBULA") == "1", "live NebulaGraph fixture not requested")
class LiveNebula(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = gb.NebulaConfig.from_env()
        if cls.config.host != "127.0.0.1" or not cls.config.space.startswith("story_v7_"):
            raise unittest.SkipTest("live tests require disposable loopback and story_v7_* space")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "profile-a.sqlite3"
        self.index = gb.NebulaIndex(self.config, self.db)

    def test_real_graph_role_fork_anchor_and_profile_parity(self):
        append(self.db, PARENT, [establish()], (FIRST,))
        self.assertEqual(memory.dispatch(self.db, "fork", {"scope": PARENT, "target": FORK,
                                                           "anchors": [FIRST]})["copied"], 1)
        append(self.db, PARENT, [share()])
        db2 = Path(self.temp.name) / "profile-b.sqlite3"
        other = establish() | {"text": "第二个账号的不同剧情。", "knowers": [CAPTAIN]}
        append(db2, PARENT, [other])
        cases = [(self.db, b, v, a, op)
                 for b in (PARENT, FORK) for v in (DETECTIVE, CAPTAIN)
                 for a in ((FIRST, LATER), (FIRST,), ()) for op in ("recall", "preview")]
        cases += [(db2, PARENT, v, (FIRST,), "preview") for v in (DETECTIVE, CAPTAIN)]
        with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "local"}):
            expected = [view(*case) for case in cases]
        with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "nebula"}), patch.object(
                memory, "local_facts", side_effect=AssertionError("unexpected local fallback")):
            actual = [view(*case) for case in cases]
        self.assertEqual(actual, expected)
        self.assertTrue(any(rows and rows[0]["text"] == SECRET for rows in actual))
        self.assertTrue(any(not rows for rows in actual))
        print("live 3.8 parity:", len(actual), "role/branch/anchor/profile/recall cases", flush=True)

    def test_real_index_incomplete_write_old_marker_and_recovery(self):
        scope = memory.scope(PARENT)
        original = [memory.normalize(establish())]
        current = [*original, memory.normalize(share())]
        marker = self.index.identity(scope, "marker")
        with self.index.connect(budget=5) as query:
            self.index.materialize(query, scope, original)
            read_marker = f"FETCH PROP ON {gb.READY} {gb.literal(marker)} YIELD properties(vertex).digest AS stamp"
            before = query(read_marker)

            def broken(statement):
                if statement.startswith(f"INSERT VERTEX {gb.READY}"):
                    raise gb.GraphUnavailable("injected before publish")
                return query(statement)

            with self.assertRaises(gb.GraphUnavailable):
                self.index.materialize(broken, scope, current)
            self.assertEqual(query(read_marker), before, "old marker stays published")
            self.index.materialize(query, scope, current)
            self.assertNotEqual(query(read_marker), before)
            self.index.clear(query, scope, current)
            self.assertEqual(query(read_marker), [])
        facts, _, _ = memory.projection(current, {FIRST, LATER})
        self.assertEqual(self.index.active_facts(scope, current, facts, CAPTAIN), {"secret"})

    def test_missing_graph_edge_recovers_correct_audience_via_local_fallback(self):
        scope = memory.scope(PARENT)
        original = [memory.normalize(establish())]
        append(self.db, PARENT, [establish()])
        with self.index.connect(budget=5) as query:
            self.index.materialize(query, scope, original)
            actor = self.index.identity(scope, "actor", DETECTIVE)
            event = self.index.identity(scope, "grant", "first")
            query(f"DELETE EDGE {gb.KNOWS} {gb.literal(actor)}->{gb.literal(event)}")
        facts, _, _ = memory.projection(original, {FIRST})
        with self.assertRaises(gb.GraphUnavailable):
            self.index.active_facts(scope, original, facts, DETECTIVE)
        with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "nebula"}):
            self.assertEqual(view(self.db, PARENT, DETECTIVE)[0]["text"], SECRET)
            self.assertEqual(view(self.db, PARENT, CAPTAIN), [])

    def test_readiness_reports_marker_edge_and_partial_without_writing(self):
        append(self.db, PARENT, [establish()])
        scope = memory.scope(PARENT)
        body = {"scope": PARENT, "anchors": [FIRST], "viewer": DETECTIVE}
        modal = {"STORY_MEMORY_GRAPH_BACKEND": "nebula", "STORY_MEMORY_NEBULA_PERSISTENT_PROCESS": "1"}
        self.addCleanup(gb.close_cached_session)
        with patch.dict(os.environ, modal):
            result = memory.dispatch(self.db, "graph-status", body)
            self.assertEqual((result["state"], result["checked"]), ("stale", "marker"))
            # A second check remains stale: health probe cannot construct the index.
            self.assertEqual(memory.dispatch(self.db, "graph-status", body), result)
            self.assertEqual(view(self.db, PARENT, DETECTIVE)[0]["text"], SECRET)
            ready = memory.dispatch(self.db, "graph-status", body)
            self.assertEqual((ready["state"], ready["checked"]), ("ready", "selected-role-edges"))
            self.assertEqual(ready, memory.dispatch(self.db, "graph-status", body))
            marker_only = memory.dispatch(self.db, "graph-status", body | {"viewer": CAPTAIN})
            self.assertEqual((marker_only["state"], marker_only["checked"]), ("ready", "marker"))
            actor = self.index.identity(scope, "actor", DETECTIVE)
            event = self.index.identity(scope, "grant", "first")
            with self.index.connect() as query:
                query(f"DELETE EDGE {gb.KNOWS} {gb.literal(actor)}->{gb.literal(event)}")
            partial = memory.dispatch(self.db, "graph-status", body)
            self.assertEqual((partial["state"], partial["checked"]), ("stale", "selected-role-edges"))
            self.assertEqual(view(self.db, PARENT, DETECTIVE)[0]["text"], SECRET)
            self.assertEqual(view(self.db, PARENT, CAPTAIN), [])
            self.assertEqual(memory.dispatch(self.db, "graph-status", body), partial)

    def test_rebuild_and_clear_cli_preserve_sqlite(self):
        branch = memory.scope(PARENT)
        append(self.db, PARENT, [establish()])
        absolute = str(Path(gb.__file__).resolve())
        opts = ["--offline", "--db", str(self.db), "--scope", branch]
        env = {**os.environ, "STORY_MEMORY_GRAPH_BACKEND": "local"}
        subprocess.run([sys.executable, absolute, "rebuild", *opts],
                       env=env, check=True, capture_output=True)
        marker = self.index.identity(branch, "marker")
        read_marker = f"FETCH PROP ON {gb.READY} {gb.literal(marker)} YIELD properties(vertex).digest AS stamp"
        with self.index.connect() as query:
            self.assertEqual(len(query(read_marker)), 1)
        refused = subprocess.run([sys.executable, absolute, "clear", *opts],
                                 env=env, check=False, capture_output=True)
        self.assertNotEqual(refused.returncode, 0)
        subprocess.run([sys.executable, absolute, "clear", "--apply", *opts],
                       env=env, check=True, capture_output=True)
        with self.index.connect() as query:
            self.assertEqual(query(read_marker), [])
        with patch.dict(os.environ, env):
            self.assertEqual(view(self.db, PARENT, DETECTIVE)[0]["text"], SECRET)

    def test_maximum_256_events_and_4096_grants_small_load_smoke(self):
        fixture = [{"id": f"event-{i}", "fact": f"fact-{i}", "kind": "establish",
                    "text": f"设定 #{i}", "knowers": [DETECTIVE, *(f"角色-{i}-{j}" for j in range(15))],
                    "anchor": FIRST} for i in range(256)]
        for i in range(0, len(fixture), 16):
            append(self.db, PARENT, fixture[i:i + 16])
        normalized = [memory.normalize(row) for row in fixture]
        branch = memory.scope(PARENT)
        actors, grants, edges = self.index.vertices_edges(branch, normalized)
        self.assertEqual((len(actors), len(grants), len(edges)), (3841, 256, 4096))
        start = perf_counter()
        with self.index.connect(budget=60) as query:
            self.index.materialize(query, branch, normalized, force=True)
        rebuild_ms = (perf_counter() - start) * 1000
        def request():
            start = perf_counter()
            res = view(self.db, PARENT, DETECTIVE, (FIRST,), "recall")
            return res, (perf_counter() - start) * 1000
        report = {}
        with patch.object(memory, "local_facts", wraps=memory.local_facts) as local:
            for mode in ("local", "nebula"):
                with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": mode}):
                    # Warm Python import and graph readiness before measuring.
                    expect, _ = request()
                    self.assertEqual([f["id"] for f in expect], [f"fact-{i}" for i in range(255, 247, -1)])
                    local.reset_mock()
                    serial = [request() for _ in range(8)]
                    with ThreadPoolExecutor(max_workers=4) as workers:
                        parallel = list(workers.map(lambda _: request(), range(16)))
                    if mode == "nebula":
                        self.assertEqual(local.call_count, 0, "must actually use graph")
                    self.assertTrue(all(row[0] == expect for row in serial + parallel))
                    report[mode] = [round(statistics.median(x[1] for x in rows), 2) for rows in (serial, parallel)]
        print(f"3.8 synthetic ceiling: 256 events/4096 KNOWS, rebuild={rebuild_ms:.1f} ms, "
              f"in-process median ms (8 serial, 16 @ 4 workers)={report}", flush=True)


    @unittest.skipUnless(os.getenv("STORY_MEMORY_TEST_NEBULA_CAPACITY") == "1",
                         "multi-branch capacity test not requested")
    def test_sixteen_full_forks_65536_grants(self):
        branches = []
        edge_count = 0
        build_start = perf_counter()
        with self.index.connect(budget=90) as query:
            for i in range(16):
                fork = ["group", "capacity", f"branch-{i}", f"{i:08x}-0000-4000-8000-0123456789ab"]
                branches.append(fork)
                fixture = [{"id": f"event-{j}", "fact": f"fact-{j}", "kind": "establish",
                            "text": f"分支 {i} 的设定 #{j}", "knowers": [DETECTIVE, *(f"角色-{j}-{k}" for k in range(15))],
                            "anchor": FIRST} for j in range(256)]
                for j in range(0, len(fixture), 16):
                    append(self.db, fork, fixture[j:j + 16])
                normalized = [memory.normalize(row) for row in fixture]
                scope = memory.scope(fork)
                self.index.materialize(query, scope, normalized, force=True)
                edge_count += len(self.index.vertices_edges(scope, normalized)[2])
        self.assertEqual(edge_count, 65536)
        build_seconds = perf_counter() - build_start

        def request(i):
            start = perf_counter()
            res = view(self.db, branches[i], DETECTIVE, (FIRST,), "recall")
            return res, (perf_counter() - start) * 1000

        scheduled = list(range(len(branches))) * 4
        with patch.dict(os.environ, {"STORY_MEMORY_GRAPH_BACKEND": "nebula"}), patch.object(
                memory, "local_facts", side_effect=AssertionError("capacity test graph fallback")):
            with ThreadPoolExecutor(max_workers=4) as workers:
                received = list(workers.map(request, scheduled))
            for i, (results, _) in zip(scheduled, received):
                self.assertEqual(len(results), 8)
                self.assertTrue(all(r["text"].startswith(f"分支 {i} 的设定") for r in results))
            for branch in branches:
                self.assertEqual(view(self.db, branch, CAPTAIN, (FIRST,), "recall"), [])
        p50 = statistics.median(times for _, times in received)
        print(f"3.8 multi-branch capacity: 16 x 256 events, {edge_count} KNOWS edges, "
              f"seed+rebuild={build_seconds:.2f}s; 64 reads at four workers, "
              f"warm in-process P50={p50:.2f}ms; 16 additional unauthorized role reads empty", flush=True)


if __name__ == "__main__":
    unittest.main()
