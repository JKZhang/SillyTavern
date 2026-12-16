"""One bounded SQLite journal per SillyTavern user; graph projection per read."""
import json
import re
import sqlite3
import sys
from contextlib import closing

ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
DIGEST = re.compile(r"[a-f0-9]{64}")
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
    require(isinstance(value, list) and len(value) == 3 and value[0] in ("group", "solo"),
            "Select a SillyTavern chat first.")
    return json.dumps([value[0], text(value[1], 256), text(value[2], 256)], ensure_ascii=False)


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


def recall(events, viewer, anchors):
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
        {"id": fid, "text": value, "source": origin["source"], "known_via": knowers[viewer]["source"]}
        for fid, (value, knowers, origin) in reversed(list(facts.items())) if fid in ids
    ][:8]


def dispatch(db_file, operation, body):
    require(isinstance(body, dict), "Expected an object.")
    branch = scope(body.get("scope"))
    anchors = body.get("anchors", [])
    require(isinstance(anchors, list) and len(anchors) <= 2048 and
            all(isinstance(a, str) and DIGEST.fullmatch(a) for a in anchors), "Invalid message digests.")
    anchors = set(anchors)
    with closing(sqlite3.connect(db_file, timeout=3)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS journal
                   (seq INTEGER PRIMARY KEY, branch TEXT NOT NULL, id TEXT NOT NULL,
                    event TEXT NOT NULL, UNIQUE(branch, id))""")
        if operation == "append":
            db.execute("BEGIN IMMEDIATE")
        records = db.execute("SELECT id,event FROM journal WHERE branch = ? ORDER BY seq", (branch,)).fetchall()
        events = [json.loads(event) for _, event in records]
        if operation == "recall":
            viewer = text(body.get("viewer"), 256)
            return {"facts": recall(events, viewer, anchors)}
        require(operation == "append", "Unknown operation.")
        entries = body.get("events")
        require(isinstance(entries, list) and 1 <= len(entries) <= 16, "Provide 1–16 events.")
        index = dict(records)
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
