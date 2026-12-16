"""One bounded SQLite journal per SillyTavern user; graph projection per read."""
import json
import re
import sqlite3
import sys
from contextlib import closing

ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
DIGEST = re.compile(r"[a-f0-9]{64}")
SNAPSHOT = re.compile(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}")
MAX_EVENTS = 256


def require(ok, message):
    if not ok:
        raise ValueError(message)


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value), "Invalid event or fact ID.")
    return value


def text(value, size):
    require(isinstance(value, str) and bool(value.strip()) and len(value) <= size,
            "Missing or oversized text.")
    return value


def scope(value):
    require(isinstance(value, list) and len(value) in (3, 4) and value[0] in ("group", "solo"),
            "Select a SillyTavern chat first.")
    parts = [value[0], text(value[1], 256), text(value[2], 256)]
    if len(value) == 4:
        require(isinstance(value[3], str) and SNAPSHOT.fullmatch(value[3]), "Invalid story branch ID.")
        parts.append(value[3])
    return json.dumps(parts, ensure_ascii=False)


def normalize(entry):
    require(isinstance(entry, dict), "Each event must be an object.")
    kind = entry.get("kind")
    require(kind in ("establish", "share", "retract"), "Unknown event kind.")
    event = {"id": identifier(entry.get("id")), "fact": identifier(entry.get("fact")), "kind": kind}
    anchor = entry.get("anchor")
    if anchor is not None:
        require(isinstance(anchor, str) and DIGEST.fullmatch(anchor), "Invalid source message digest.")
    event["anchor"] = anchor
    event["source"] = text(entry.get("source", "manual"), 160)
    if kind != "establish":
        event["revision"] = identifier(entry.get("revision"))
    if kind == "establish":
        event["text"] = text(entry.get("text"), 320)
    if kind != "retract":
        knows = entry.get("knowers")
        require(isinstance(knows, list) and 1 <= len(knows) <= 16, "Provide 1–16 character avatar IDs.")
        event["knowers"] = sorted({text(x, 256) for x in knows})
    return event


def projection(events, anchors):
    facts, used, by_fact = {}, set(), {}
    for event in events:
        if event["anchor"] and event["anchor"] not in anchors:
            continue
        fact = event["fact"]
        if event["kind"] == "establish":
            facts[fact] = (event["text"], {c: event for c in event["knowers"]}, event)
            by_fact[fact] = [event]
        elif fact in facts and facts[fact][2]["id"] == event["revision"]:
            by_fact[fact].append(event)
            if event["kind"] == "share":
                facts[fact][1].update({c: event for c in event["knowers"]})
            else:
                del facts[fact]
        else:
            continue
        used.add(event["id"])
    return facts, used, by_fact


def recall(events, viewer, anchors, *, evidence=False):
    from semantica.context import ContextGraph

    facts, _, by_fact = projection(events, anchors)
    graph = ContextGraph()
    graph.add_node("character:" + viewer, "Character", viewer)
    for fid, (value, knowers, origin) in facts.items():
        node = "fact:" + fid
        graph.add_node(node, "Fact", value, source=origin["source"])
        for actor, event in knowers.items():
            character = "character:" + actor
            if character != "character:" + viewer:
                graph.add_node(character, "Character", actor)
            graph.add_edge(character, node, "KNOWS", evidence=event["id"])
        for event in by_fact[fid]:
            eid = "event:" + event["id"]
            graph.add_node(eid, "StoryEvent", event["kind"], source=event["source"])
            graph.add_edge(eid, node, event["kind"].upper())
    visible = graph.get_neighbors("character:" + viewer, hops=1, relationship_types=["KNOWS"])
    ids = {node["id"].removeprefix("fact:") for node in visible}
    return [
        {"id": fid, "text": value, "source": origin["source"], "known_via": knowers[viewer]["source"],
         **({"established_by": origin["id"], "learned_by": knowers[viewer]["id"]} if evidence else {})}
        for fid, (value, knowers, origin) in reversed(list(facts.items())) if fid in ids
    ][:8]


def dispatch(db_file, operation, body):
    require(isinstance(body, dict), "Expected an object.")
    raw_scope = body.get("scope")
    branch = scope(raw_scope)
    anchors = body.get("anchors", [])
    require(isinstance(anchors, list) and len(anchors) <= 2048 and
            all(isinstance(a, str) and DIGEST.fullmatch(a) for a in anchors), "Invalid message digests.")
    tip = anchors[-1] if anchors else None
    anchors = set(anchors)
    with closing(sqlite3.connect(db_file, timeout=3)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS journal
                   (seq INTEGER PRIMARY KEY, branch TEXT NOT NULL, id TEXT NOT NULL,
                    event TEXT NOT NULL, UNIQUE(branch, id))""")
        # Separate tables keep v0.1 journals readable without changing their rows or digest format.
        db.execute("""CREATE TABLE IF NOT EXISTS publication
                   (branch TEXT NOT NULL, id TEXT NOT NULL, prefix TEXT NOT NULL, PRIMARY KEY(branch,id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS fork_receipt
                   (branch TEXT PRIMARY KEY, parent TEXT NOT NULL, tip TEXT NOT NULL,
                    copied INTEGER NOT NULL, skipped INTEGER NOT NULL)""")
        if operation in ("append", "fork"):
            db.execute("BEGIN IMMEDIATE")
        records = db.execute("""SELECT j.id, j.event, p.prefix FROM journal j
                                LEFT JOIN publication p ON j.branch = p.branch AND j.id = p.id
                                WHERE j.branch = ? ORDER BY j.seq""", (branch,)).fetchall()
        events = [json.loads(event) for _, event, _ in records]
        if operation in ("recall", "preview"):
            viewer = text(body.get("viewer"), 256)
            return {"facts": recall(events, viewer, anchors, evidence=operation == "preview")}
        if operation == "fork":
            target_scope = body.get("target")
            target = scope(target_scope)
            require(len(target_scope) == 4 and target_scope[:2] == raw_scope[:2] and
                    target_scope[2] != raw_scope[2] and tip, "Fork requires a fresh chat of the same character or group.")
            prior = db.execute("SELECT parent,tip,copied,skipped FROM fork_receipt WHERE branch=?", (target,)).fetchone()
            if prior:
                require(prior[:2] == (branch, tip), "This target already has a different fork snapshot.")
                return {"copied": prior[2], "skipped_unpositioned": prior[3]}
            require(not db.execute("SELECT 1 FROM journal WHERE branch=? LIMIT 1", (target,)).fetchone(),
                    "This target already contains story memory.")
            eligible = [event for event, (_, _, prefix) in zip(events, records)
                        if (prefix or event["anchor"]) in anchors]
            _, used, _ = projection(eligible, anchors)
            copied = 0
            for key, encoded, prefix in records:
                if key not in used:
                    continue
                db.execute("INSERT INTO journal(branch,id,event) VALUES (?,?,?)", (target, key, encoded))
                if prefix:
                    db.execute("INSERT INTO publication(branch,id,prefix) VALUES (?,?,?)", (target, key, prefix))
                copied += 1
            skipped = sum(not (prefix or event["anchor"]) for event, (_, _, prefix) in zip(events, records))
            db.execute("INSERT INTO fork_receipt VALUES (?,?,?,?,?)", (target, branch, tip, copied, skipped))
            return {"copied": copied, "skipped_unpositioned": skipped}
        require(operation == "append", "Unknown operation.")
        entries = body.get("events")
        require(isinstance(entries, list) and 1 <= len(entries) <= 16, "Provide 1–16 events.")
        index = {key: encoded for key, encoded, _ in records}
        added = 0
        for entry in entries:
            normalized = normalize(entry)
            key = normalized["id"]
            encoded = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
            if key in index:
                require(index[key] == encoded, f"Event ID already exists with different content: {key}.")
                continue
            require(len(index) < MAX_EVENTS, "This demo chat has reached its event limit.")
            _, used, _ = projection(events + [normalized], anchors)
            require(key in used, "Source message is absent or event has no active fact in this branch.")
            db.execute("INSERT INTO journal(branch,id,event) VALUES (?,?,?)", (branch, key, encoded))
            if tip:
                db.execute("INSERT INTO publication(branch,id,prefix) VALUES (?,?,?)", (branch, key, tip))
            index[key] = encoded
            events.append(normalized)
            added += 1
        return {"added": added}


if __name__ == "__main__":
    try:
        result = dispatch(sys.argv[1], sys.argv[2], json.load(sys.stdin))
    except ValueError as exc:
        result = {"error": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
