"""Durable local extraction drafts, independent of the published story journal."""
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing

LEASE_SECONDS = 90
MAX_ATTEMPTS = 3
DAILY_LIMIT = 20
MAX_DRAFTS = 64
MAX_HISTORY = 4096


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_candidates(items, draft_id):
    require(isinstance(items, list) and len(items) <= 5, "Invalid draft candidates.")
    candidates = []
    for i, item in enumerate(items):
        require(isinstance(item, dict) and set(item) == {"classification", "text", "quote"} and
                item["classification"] in ("confirmed", "claim", "speculation") and
                isinstance(item["text"], str) and bool(item["text"].strip()) and len(item["text"]) <= 320 and
                not re.search(r"[\x00-\x1f\x7f]", item["text"]) and
                isinstance(item["quote"], str) and bool(item["quote"].strip()) and len(item["quote"]) <= 600 and
                not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", item["quote"]),
                "Invalid draft candidate or evidence.")
        candidates.append({**item, "event_id": f"draft-{draft_id}-{i}"})
    return candidates


def dispatch(db_file, body):
    # Import lazily; the worker's __main__ entry passes the shared protocol functions below.
    from memory import DIGEST, scope

    require(isinstance(body, dict), "Expected a draft request.")
    branch = scope(body.get("scope"))
    anchors = body.get("anchors")
    require(isinstance(anchors, list) and len(anchors) <= 2048 and
            all(isinstance(a, str) and DIGEST.fullmatch(a) for a in anchors), "Invalid message digests.")
    action = body.get("action")
    require(action in ("list", "reserve", "complete", "fail", "retry", "dismiss", "consume", "reject"), "Unknown draft action.")
    now = int(time.time())
    with closing(sqlite3.connect(db_file, timeout=3)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS story_draft (
            id TEXT PRIMARY KEY, branch TEXT NOT NULL, anchor TEXT NOT NULL, pos INTEGER NOT NULL,
            state TEXT NOT NULL, lease TEXT, expires INTEGER, attempt INTEGER NOT NULL DEFAULT 0,
            candidates TEXT NOT NULL DEFAULT '[]', consumed TEXT NOT NULL DEFAULT '[]', rejected TEXT NOT NULL DEFAULT '[]',
            UNIQUE(branch, anchor))""")
        db.execute("""CREATE TABLE IF NOT EXISTS story_draft_start (
            branch TEXT NOT NULL, started INTEGER NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS story_draft_start_time ON story_draft_start(started,branch)")
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE story_draft SET state='failed',lease=NULL,expires=NULL WHERE branch=? AND state='running' AND expires<=?",
                   (branch, now))

        def get(did):
            row = db.execute("SELECT * FROM story_draft WHERE id=? AND branch=?", (did, branch)).fetchone()
            require(row and row["pos"] < len(anchors) and anchors[row["pos"]] == row["anchor"], "Draft does not match the selected story.")
            return row

        def public(row, acquired=False):
            result = {k: row[k] for k in ("id", "anchor", "state", "attempt", "expires")}
            result["index"] = row["pos"]
            result["consumed"] = json.loads(row["consumed"])
            result["rejected"] = json.loads(row["rejected"])
            result["candidates"] = json.loads(row["candidates"])
            if acquired:
                result["lease"] = row["lease"]
            return result

        def acquire(row):
            require(row["state"] in ("queued", "failed") and row["attempt"] < MAX_ATTEMPTS,
                    "This draft cannot be retried.")
            db.execute("DELETE FROM story_draft_start WHERE started<=?", (now - 86400,))
            count = db.execute("SELECT COUNT(*) FROM story_draft_start WHERE branch=? AND started>?",
                               (branch, now - 86400)).fetchone()[0]
            require(count < DAILY_LIMIT, "The story's daily extraction limit has been reached.")
            db.execute("INSERT INTO story_draft_start VALUES (?,?)", (branch, now))
            db.execute("UPDATE story_draft SET state='running',lease=?,expires=?,attempt=attempt+1 WHERE id=?",
                       (uuid.uuid4().hex, now + LEASE_SECONDS, row["id"]))
            return {"draft": public(get(row["id"]), True), "acquired": True}

        if action == "list":
            rows = db.execute("SELECT * FROM story_draft WHERE branch=? AND state NOT IN ('dismissed','completed') ORDER BY rowid",
                              (branch,))
            return {"drafts": [public(row) for row in rows if row["pos"] < len(anchors) and anchors[row["pos"]] == row["anchor"]]}
        if action == "reserve":
            anchor, pos = body.get("anchor"), body.get("index")
            require(type(pos) is int and 0 <= pos < len(anchors) and anchors[pos] == anchor, "Invalid source message position.")
            row = db.execute("SELECT * FROM story_draft WHERE branch=? AND anchor=?", (branch, anchor)).fetchone()
            if row:
                return {"draft": public(row), "acquired": False}
            count = db.execute(
                "SELECT COUNT(*) FROM story_draft WHERE branch=? AND state NOT IN ('dismissed','completed')",
                (branch,)).fetchone()[0]
            require(count < MAX_DRAFTS, "The story's active draft limit has been reached.")
            total = db.execute("SELECT COUNT(*) FROM story_draft WHERE branch=?", (branch,)).fetchone()[0]
            require(total < MAX_HISTORY, "The story's draft history limit has been reached.")
            did = uuid.uuid4().hex
            db.execute("INSERT INTO story_draft (id,branch,anchor,pos,state) VALUES (?,?,?,?,'queued')",
                       (did, branch, anchor, pos))
            return acquire(get(did))
        if action == "dismiss":
            ids = body.get("ids")
            require(isinstance(ids, list) and 0 < len(ids) <= MAX_DRAFTS and
                    all(isinstance(did, str) for did in ids), "Invalid batch dismissal.")
            for did in ids:
                row = get(did)
                if row["state"] != "completed":
                    db.execute("UPDATE story_draft SET state='dismissed',lease=NULL,expires=NULL,candidates='[]' WHERE id=?", (did,))
            return {"dismissed": len(set(ids))}

        did = body.get("id")
        require(isinstance(did, str), "Invalid draft ID.")
        row = get(did)
        if action == "retry":
            return acquire(row)
        if action in ("complete", "fail"):
            lease = body.get("lease")
            require(isinstance(lease, str) and row["state"] == "running" and row["lease"] == lease,
                    "Draft lease is no longer active.")
            candidates = validate_candidates(body.get("candidates"), did) if action == "complete" else []
            state = ("ready" if candidates else "completed") if action == "complete" else "failed"
            db.execute("UPDATE story_draft SET state=?,lease=NULL,expires=NULL,candidates=? WHERE id=?",
                       (state, json.dumps(candidates, ensure_ascii=False), did))
            return {"draft": public(get(did))}
        candidates = json.loads(row["candidates"])
        consumed = set(json.loads(row["consumed"]))
        rejected = set(json.loads(row["rejected"]))
        index = body.get("candidate_index")
        require(row["state"] in ("ready", "completed") and type(index) is int and 0 <= index < len(candidates),
                "Draft candidate is unavailable.")
        if action == "reject":
            require(index not in consumed, "This candidate is already published.")
            rejected.add(index)
        else:
            require(index not in rejected, "This candidate was rejected.")
            if index not in consumed:
                has_journal = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='journal'").fetchone()
                present = has_journal and db.execute("SELECT 1 FROM journal WHERE branch=? AND id=?",
                                                     (branch, candidates[index]["event_id"])).fetchone()
                require(present, "Publish the confirmed candidate before consuming it.")
                consumed.add(index)
        update_review(db, did, candidates, consumed, rejected)
        return {"draft": public(get(did))}


def update_review(db, did, candidates, consumed, rejected):
    db.execute("UPDATE story_draft SET state=?,consumed=?,rejected=? WHERE id=?",
               ("completed" if len(consumed | rejected) == len(candidates) else "ready",
                json.dumps(sorted(consumed)), json.dumps(sorted(rejected)), did))


def approve(db, review, branch, anchors, event):
    """Guard and mark candidate reviewed in the same transaction as the journal append."""
    require(isinstance(review, dict) and isinstance(review.get("id"), str) and
            type(review.get("candidate_index")) is int, "Invalid draft review.")
    did, index = review["id"], review["candidate_index"]
    require(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='story_draft'").fetchone(),
            "Draft candidate is unavailable.")
    row = db.execute("SELECT state,anchor,candidates,consumed,rejected FROM story_draft WHERE id=? AND branch=?",
                     (did, branch)).fetchone()
    require(row and row[0] == "ready" and row[1] in anchors and row[1] == event["anchor"],
            "Draft is stale or no longer available.")
    candidates = json.loads(row[2])
    consumed, rejected = set(json.loads(row[3])), set(json.loads(row[4]))
    require(0 <= index < len(candidates) and index not in (consumed | rejected) and
            candidates[index]["event_id"] == event["id"], "Draft candidate is unavailable or has already been reviewed.")
    selected = candidates[index]
    require(event["kind"] == "establish" and selected["classification"] == "confirmed"
            and event.get("evidence") == selected["quote"],
            "Only a confirmed candidate with its original evidence can be published from the draft queue.")
    consumed.add(index)
    update_review(db, did, candidates, consumed, rejected)
