"""Optional NebulaGraph KNOWS traversal; never the source of story facts or access grants.

SQLite owns all events/revisions. The graph is an append-only hashed index of
committed knowledge grants. A ready marker is published only after all grant
edges for a journal digest have been written. A remote result is never allowed
to broaden the active audience defined by the exact SQLite replay.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, sleep

NODE = "sm_v1_grant_node"
KNOWS = "sm_v1_knows"
READY = "sm_v1_ready"
SAFE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
HEX = re.compile(r"[a-f0-9]{64}")
BATCH = 64


class GraphUnavailable(RuntimeError):
    """No result from the optional graph can safely be used."""


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def literal(value):
    # Nebula 3.8 native VID syntax does not accept bound parameters. Only
    # internally generated lowercase hex is interpolated in VID positions.
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise GraphUnavailable("Invalid hashed graph identity")
    return f'"{value}"'


def chunks(items):
    for index in range(0, len(items), BATCH):
        yield items[index:index + BATCH]


@dataclass(frozen=True)
class NebulaConfig:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    space: str
    deployment: str
    timeout_ms: int

    @classmethod
    def from_env(cls):
        prefix = "STORY_MEMORY_NEBULA_"
        space = os.getenv(prefix + "SPACE", "story_memory")
        deployment = os.getenv(prefix + "NAMESPACE")
        user = os.getenv(prefix + "USER")
        password = os.getenv(prefix + "PASSWORD")
        try:
            port = int(os.getenv(prefix + "PORT", "9669"))
            timeout = int(os.getenv(prefix + "TIMEOUT_MS", "500"))
        except ValueError as exc:
            raise GraphUnavailable("Invalid Nebula port or timeout") from exc
        if (not SAFE_NAME.fullmatch(space) or not deployment or len(deployment) > 200
                or not user or password is None or not 1 <= port <= 65535
                or not 100 <= timeout <= 1000):
            raise GraphUnavailable("Invalid or incomplete Nebula graph configuration")
        return cls(os.getenv(prefix + "HOST", "127.0.0.1"), port, user, password,
                   space, deployment, timeout)


class NebulaIndex:
    def __init__(self, config, db_path):
        self.config = config
        self.profile = digest("profile", config.deployment, str(Path(db_path).resolve()))

    @contextmanager
    def connect(self, *, budget=2.5, use_space=True):
        from nebula3.Config import Config
        from nebula3.gclient.net import ConnectionPool

        cfg = Config()
        cfg.min_connection_pool_size = cfg.max_connection_pool_size = 1
        cfg.timeout = self.config.timeout_ms
        pool = ConnectionPool()
        deadline = monotonic() + budget
        try:
            if not pool.init([(self.config.host, self.config.port)], cfg):
                raise GraphUnavailable("Could not connect to NebulaGraph")
            with pool.session_context(self.config.user, self.config.password) as session:
                def query(statement):
                    for attempt in range(5):
                        if monotonic() >= deadline:
                            raise GraphUnavailable("Nebula graph budget elapsed")
                        response = session.execute(statement)
                        if response.is_succeeded():
                            return response.as_primitive()
                        detail = response.error_msg()
                        # Schema creation / replica election can briefly leave a
                        # partition without an active leader. All statements
                        # used here are reads or idempotent writes to hashed IDs.
                        delay = 0.15 * (2 ** attempt)
                        if attempt == 4 or "not the leader" not in detail.lower() or monotonic() + delay >= deadline:
                            raise GraphUnavailable(detail)
                        sleep(delay)
                if use_space:
                    query(f"USE `{self.config.space}`")
                yield query
        finally:
            pool.close()

    def identity(self, scope, kind, value=""):
        return digest("story-graph-v1", self.profile, scope, kind, value)

    def vertices_edges(self, scope, events):
        actors, grants, edges = set(), set(), set()
        for event in events:
            if event["kind"] not in ("establish", "share"):
                continue
            target = self.identity(scope, "grant", event["id"])
            grants.add(target)
            for actor in event["knowers"]:
                source = self.identity(scope, "actor", actor)
                actors.add(source)
                edges.add((source, target))
        return sorted(actors), sorted(grants), sorted(edges)

    def materialize(self, query, scope, events, *, force=False):
        marker = self.identity(scope, "marker")
        fingerprint = digest("journal-v1", events)
        if not force:
            current = query(f"FETCH PROP ON {READY} {literal(marker)} "
                            f"YIELD properties(vertex).digest AS stamp")
            if current == [{"stamp": fingerprint}]:
                return False
        # The graph vertices and edges are idempotent and immutable. Do not
        # remove the previous complete marker while building the next one.
        actors, grants, edges = self.vertices_edges(scope, events)
        nodes = [(vid, "actor") for vid in actors] + [(vid, "grant") for vid in grants]
        for batch in chunks(nodes):
            query(f"INSERT VERTEX {NODE}(kind) VALUES " +
                  ",".join(f'{literal(vid)}:("{kind}")' for vid, kind in batch))
        for batch in chunks(edges):
            query(f"INSERT EDGE {KNOWS}(present) VALUES " +
                  ",".join(f"{literal(src)}->{literal(dst)}:(true)" for src, dst in batch))
        # Last write is one vertex. An interrupted reconstruction cannot make
        # its digest visible early, even though raw nGQL can inspect staging edges.
        query(f"INSERT VERTEX {READY}(digest) VALUES {literal(marker)}:({literal(fingerprint)})")
        return True

    def active_facts(self, scope, events, facts, viewer):
        # The complete list is derived from the exact journal snapshot and the
        # currently selected anchors. Graph rows are hashed IDs, never prompt text.
        expected = {self.identity(scope, "grant", members[viewer]["id"]): fid
                    for fid, (_, members, _) in facts.items() if viewer in members}
        if not expected:
            return set()
        with self.connect() as query:
            self.materialize(query, scope, events)
            actor = self.identity(scope, "actor", viewer)
            rows = query(f"GO FROM {literal(actor)} OVER {KNOWS} WHERE properties(edge).present "
                         "YIELD dst(edge) AS grant_vid")
        obtained = {row["grant_vid"] for row in rows}
        if not set(expected).issubset(obtained):
            raise GraphUnavailable("Incomplete Nebula knowledge traversal")
        return {expected[vid] for vid in obtained if vid in expected}

    def clear(self, query, scope, events):
        # Maintenance only, with SillyTavern stopped. Remove the marker first;
        # no unrelated group, fork or profile is deleted.
        marker = self.identity(scope, "marker")
        query(f"DELETE VERTEX {literal(marker)} WITH EDGE")
        actors, grants, _ = self.vertices_edges(scope, events)
        for batch in chunks(actors + grants):
            query("DELETE VERTEX " + ",".join(literal(vid) for vid in batch) + " WITH EDGE")


def optional_facts(db_path, scope, events, facts, viewer):
    if os.getenv("STORY_MEMORY_GRAPH_BACKEND", "local") != "nebula":
        return None
    try:
        return NebulaIndex(NebulaConfig.from_env(), db_path).active_facts(scope, events, facts, viewer)
    except Exception:  # Optional remote system; never return partially trusted rows.
        return None


def init_schema(index):
    space = index.config.space
    with index.connect(budget=40, use_space=False) as query:
        query(f"CREATE SPACE IF NOT EXISTS `{space}` (partition_num=3, replica_factor=1, vid_type=FIXED_STRING(64))")
        deadline = monotonic() + 30
        while True:
            try:
                query(f"USE `{space}`")
                break
            except GraphUnavailable:
                if monotonic() >= deadline:
                    raise
                sleep(0.3)
        info = query(f"DESCRIBE SPACE `{space}`")
        vid = re.fullmatch(r"FIXED_STRING\((\d+)\)", info[0].get("Vid Type", "")) if info else None
        if not vid or int(vid[1]) < 64:
            raise GraphUnavailable("Story Memory requires FIXED_STRING(64) or larger VIDs")
        query(f"CREATE TAG IF NOT EXISTS {NODE}(kind string)")
        query(f"CREATE TAG IF NOT EXISTS {READY}(digest string)")
        query(f"CREATE EDGE IF NOT EXISTS {KNOWS}(present bool)")
        deadline = monotonic() + 30
        while True:
            try:
                probe = literal(digest("schema-probe"))
                query(f"FETCH PROP ON {READY} {probe} YIELD properties(vertex).digest AS stamp")
                query(f"GO FROM {probe} OVER {KNOWS} YIELD dst(edge) AS grant_vid")
                return
            except GraphUnavailable:
                if monotonic() >= deadline:
                    raise
                sleep(0.3)


def cli():
    parser = argparse.ArgumentParser(description="Administer the optional Story Memory Nebula graph index")
    parser.add_argument("action", choices=["init", "rebuild", "clear"])
    parser.add_argument("--db", type=Path, help="Story Memory SQLite journal file")
    parser.add_argument("--scope", help='Exact branch JSON, e.g. ["group","group-id","main"]')
    parser.add_argument("--offline", action="store_true", help="Confirm SillyTavern is stopped for maintenance")
    parser.add_argument("--apply", action="store_true", help="Confirm deletion of this scope from the graph")
    args = parser.parse_args()
    if args.action != "init" and (not args.offline or not args.db or not args.db.is_file() or not args.scope):
        parser.error("rebuild/clear require --offline, --db (existing file), and --scope")
    if args.action == "clear" and not args.apply:
        parser.error("clear requires --apply; SQLite is never deleted")
    try:
        index = NebulaIndex(NebulaConfig.from_env(), args.db or ".")
        if args.action == "init":
            init_schema(index)
            print("Nebula Story Memory schema ready.")
            return
        from memory import scope
        branch = scope(json.loads(args.scope))
        with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT event FROM journal WHERE branch=? ORDER BY seq", (branch,))]
        # Rebuild uses the accumulated journal; individual query visibility is
        # still checked against the accepted transcript anchor set.
        with index.connect(budget=60) as query:
            if args.action == "rebuild":
                index.materialize(query, branch, events, force=True)
            else:
                index.clear(query, branch, events)
        print(f"Graph {args.action} completed for one branch ({len(events)} journal events).")
    except (GraphUnavailable, ImportError, ValueError, sqlite3.Error) as exc:
        print("Story Memory graph administration failed: " + str(exc), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    cli()
