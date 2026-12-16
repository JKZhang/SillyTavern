"""Offline archive and orphan snapshot maintenance for one SillyTavern profile."""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import unicodedata
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from memory import scope

JOURNAL = "semantica-story-memory.sqlite3"
MANIFEST = "manifest.json"
SNAPSHOT_KEY = "semantica-story-memory-snapshot"
FORMAT = "semantica-story-memory-profile"
DIRECTORIES = {
    "chats": (3, {".jsonl"}),
    "group chats": (2, {".jsonl"}),
    "groups": (2, {".json"}),
    "characters": (2, {".png", ".webp", ".json"}),
    "worlds": (2, {".json"}),
}
DRAFT_TABLES = ("story_draft", "story_draft_start")
MAX_FILES = 100_000
MAX_MEMBER = 2 * 1024**3
MAX_TOTAL = 8 * 1024**3
MAX_MANIFEST = 32 * 1024**2
MAX_CHAT_HEADER = 8 * 1024**2
BUFFER = 1024**2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def exists(path):
    return os.path.lexists(path)


def regular(path, expected):
    require(not path.is_symlink(), f"Refusing to follow a symlink: {path.name}")
    require(expected(path.stat(follow_symlinks=False).st_mode),
            f"Unexpected file type: {path.name}")
    return path


def profile_dir(path):
    regular(path, stat.S_ISDIR)
    path = path.resolve(strict=True)
    require(any((path / name).is_dir() for name in DIRECTORIES),
            "Choose one SillyTavern user profile directory, not the data root.")
    return path


def safe_path(name):
    parts = name.split("/")
    for part in parts:
        require(part and part not in {".", ".."} and len(part.encode("utf-8")) <= 255
                and not part.endswith((" ", "."))
                and not re.search(r'[<>:"\\|?*\x00-\x1f\x7f]', part)
                and not re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", part.split(".")[0]),
                "Invalid archive path.")
    if name != JOURNAL:
        count, suffixes = DIRECTORIES.get(parts[0], (0, set()))
        require(len(parts) == count and PurePosixPath(parts[-1]).suffix.lower() in suffixes,
                "Path is not a supported profile file.")
    return parts


def validate_names(names):
    """Reject case/Unicode collisions, including collisions between parent directories."""
    unique = set()
    normalized = {}
    for name in names:
        require(name not in unique, "Duplicate archive member.")
        unique.add(name)
        parts = safe_path(name)
        for count in range(1, len(parts) + 1):
            prefix = "/".join(parts[:count])
            key = unicodedata.normalize("NFC", prefix).casefold()
            require(normalized.setdefault(key, prefix) == prefix, "Archive paths would collide.")


def chat_logs(root, directory):
    location = root / directory
    if not exists(location):
        return
    regular(location, stat.S_ISDIR)
    parents = [location] if directory == "group chats" else sorted(location.iterdir())
    for parent in parents:
        if parent == location or parent.is_dir() or parent.is_symlink():
            regular(parent, stat.S_ISDIR)
            for path in sorted(parent.iterdir()):
                if path.suffix.lower() == ".jsonl" and path.name.endswith(".jsonl"):
                    yield regular(path, stat.S_ISREG)


def profile_entries(root):
    for directory, (_, suffixes) in DIRECTORIES.items():
        if directory in ("chats", "group chats"):
            yield from chat_logs(root, directory)
            continue
        location = root / directory
        if exists(location):
            regular(location, stat.S_ISDIR)
            for path in sorted(location.iterdir()):
                if path.suffix.lower() in suffixes:
                    yield regular(path, stat.S_ISREG)


def open_db(path, mode):
    regular(path, stat.S_ISREG)
    for suffix in ("-shm", "-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if exists(sidecar):
            regular(sidecar, stat.S_ISREG)
    db = sqlite3.connect(path.resolve().as_uri() + f"?mode={mode}", uri=True, timeout=5)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def check_db(db):
    require(db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",),
            "SQLite integrity check failed.")
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    require("journal" in tables, "Missing the story memory journal table.")
    expected = {
        "journal": {"seq", "branch", "id", "event"},
        "publication": {"branch", "id", "prefix"},
        "fork_receipt": {"branch", "parent", "tip", "copied", "skipped"},
    }
    for name in tables & expected.keys():
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{name}")')}
        require(expected[name] <= columns, f"Unsupported story memory schema: {name}.")
    return tables


def checksum_copy(source, destination, size):
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = source.read(min(remaining, BUFFER))
        require(chunk, "File ended before its expected size.")
        destination.write(chunk)
        digest.update(chunk)
        remaining -= len(chunk)
    require(not source.read(1), "File size changed or did not match the archive.")
    return digest.hexdigest()


def backup(profile, archive):
    root = profile_dir(profile)
    archive = archive.parent.resolve(strict=True) / archive.name
    require(not archive.is_relative_to(root), "Put the backup outside the profile directory.")
    require(not exists(archive), "Backup destination already exists.")
    files = {path.relative_to(root).as_posix(): path for path in profile_entries(root)}
    with tempfile.TemporaryDirectory(prefix=".story-backup-", dir=archive.parent) as folder:
        tmp = Path(folder)
        source_db = root / JOURNAL
        if exists(source_db):
            target_db = tmp / JOURNAL
            with closing(open_db(source_db, "ro")) as source, closing(sqlite3.connect(target_db)) as copy:
                check_db(source)
                source.backup(copy)
                copy.execute("PRAGMA journal_mode=DELETE")
                for name in DRAFT_TABLES:
                    copy.execute(f'DROP TABLE IF EXISTS "{name}"')
                copy.commit()
                # Draft text may be present in freed SQLite pages, not just table rows.
                copy.execute("VACUUM")
                check_db(copy)
            files[JOURNAL] = target_db
        validate_names(files)
        sizes = {name: path.stat().st_size for name, path in files.items()}
        require(len(files) <= MAX_FILES and sum(sizes.values()) <= MAX_TOTAL
                and all(n <= MAX_MEMBER for n in sizes.values()), "Profile exceeds the archive size limit.")
        payload = tmp / "backup.zip"
        with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as output:
            entries = {}
            for name, path in sorted(files.items()):
                with path.open("rb") as source, output.open(name, "w", force_zip64=True) as member:
                    entries[name] = {"size": sizes[name], "sha256": checksum_copy(source, member, sizes[name])}
            manifest = json.dumps({"format": FORMAT, "version": 1, "files": entries}, ensure_ascii=False)
            require(len(manifest.encode("utf-8")) <= MAX_MANIFEST, "Backup manifest exceeds the limit.")
            output.writestr(MANIFEST, manifest)
        payload.chmod(0o600)
        # Publish a complete archive without overwriting an existing file, even in a race.
        os.link(payload, archive)
    return {"files": len(files), "bytes": sum(sizes.values()), "contains_journal": JOURNAL in files}


def archive_members(source):
    infos = source.infolist()
    require(1 <= len(infos) <= MAX_FILES + 1, "Unexpected archive member count.")
    require(all(item.orig_filename == item.filename and not item.is_dir() and
                (stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)) and not item.flag_bits & 1
                for item in infos), "Archive contains unsupported file types or encryption.")
    members = {item.filename: item for item in infos}
    require(len(members) == len(infos) and MANIFEST in members, "Missing manifest or duplicate member.")
    info = members.pop(MANIFEST)
    require(info.file_size <= MAX_MANIFEST, "Archive manifest exceeds the limit.")
    validate_names(members)
    require(sum(item.file_size for item in members.values()) <= MAX_TOTAL and
            all(item.file_size <= MAX_MEMBER for item in members.values()), "Archive exceeds the limit.")
    manifest = json.loads(source.read(info))
    require(isinstance(manifest, dict) and manifest.get("format") == FORMAT and
            manifest.get("version") == 1 and isinstance(manifest.get("files"), dict)
            and manifest["files"].keys() == members.keys(), "Invalid backup manifest.")
    expected = manifest["files"]
    for name, details in expected.items():
        require(isinstance(details, dict) and type(details.get("size")) is int
                and details["size"] == members[name].file_size and isinstance(details.get("sha256"), str)
                and re.fullmatch(r"[a-f0-9]{64}", details["sha256"]), "Invalid file metadata.")
    return members, expected


def restore(archive, profile):
    regular(archive, stat.S_ISREG)
    root = profile.parent.resolve(strict=True) / profile.name
    require(not exists(root), "Restore requires a fresh, nonexistent directory.")
    with zipfile.ZipFile(archive, "r") as source:
        members, expected = archive_members(source)
        # Reserve the destination exclusively. No files from an existing profile are overwritten.
        root.mkdir(mode=0o700)
        try:
            for directory in DIRECTORIES:
                (root / directory).mkdir(mode=0o700)
            for name, item in members.items():
                path = root.joinpath(*safe_path(name))
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with source.open(item) as member, os.fdopen(
                    os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
                ) as output:
                    digest = checksum_copy(member, output, item.file_size)
                require(digest == expected[name]["sha256"], "Archive checksum mismatch.")
            if JOURNAL in members:
                with closing(open_db(root / JOURNAL, "ro")) as db:
                    check_db(db)
        except BaseException:
            shutil.rmtree(root)
            raise
    return {"files": len(members), "contains_journal": JOURNAL in members}


def saved_snapshot_ids(root):
    identifiers = set()
    for directory in ("group chats", "chats"):
        for path in chat_logs(root, directory):
            with path.open("rb") as stream:
                raw = stream.readline(MAX_CHAT_HEADER + 1)
            if not raw:
                continue  # A zero-byte chat has no header or attached snapshot.
            require(len(raw) <= MAX_CHAT_HEADER, f"Chat header is too large: {path.name}")
            try:
                header = json.loads(raw.decode("utf-8-sig"))
            except (ValueError, UnicodeError) as exc:
                raise ValueError(f"Invalid chat header; cleanup stopped: {path.name}") from exc
            require(isinstance(header, dict), f"Invalid chat header; cleanup stopped: {path.name}")
            metadata = header.get("chat_metadata", {})
            require(isinstance(metadata, dict), f"Invalid chat metadata; cleanup stopped: {path.name}")
            if isinstance(metadata.get(SNAPSHOT_KEY), str):
                identifiers.add(metadata[SNAPSHOT_KEY])
    return identifiers


def plan_orphans(root, db, tables):
    if "fork_receipt" not in tables:
        return []
    in_use = saved_snapshot_ids(root)
    parents = {parent for (parent,) in db.execute("SELECT DISTINCT parent FROM fork_receipt")}
    plan = []
    for branch, parent, tip in db.execute("SELECT branch,parent,tip FROM fork_receipt ORDER BY branch"):
        try:
            parts = json.loads(branch)
            if len(parts) != 4 or scope(parts) != branch:
                continue
        except (TypeError, ValueError):
            continue
        if parts[3] not in in_use and branch not in parents:
            count, sequence = db.execute("SELECT COUNT(*),MAX(seq) FROM journal WHERE branch=?", (branch,)).fetchone()
            plan.append({"scope": parts, "events": count, "last_sequence": sequence, "parent": parent, "tip": tip})
    return plan


def cleanup(profile, apply=False, confirm=None):
    root = profile_dir(profile)
    journal = root / JOURNAL
    empty_fingerprint = hashlib.sha256(b"[]").hexdigest()
    if not exists(journal):
        require(not apply or confirm == empty_fingerprint, "Cleanup plan changed; run a new dry run.")
        return {"applied": apply, "snapshots": 0, "confirm": empty_fingerprint, "orphan_scopes": []}
    with closing(open_db(journal, "rw" if apply else "ro")) as db, db:
        if apply:
            db.execute("BEGIN IMMEDIATE")
        tables = check_db(db)
        plan = plan_orphans(root, db, tables)
        fingerprint = hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if apply:
            require(confirm == fingerprint, "Cleanup plan changed or was not confirmed; run a new dry run.")
            unknown = tables - {"journal", "fork_receipt", "publication", "sqlite_sequence", *DRAFT_TABLES}
            require(not unknown, "Unknown journal tables; leave the profile unchanged.")
            for orphan in plan:
                branch = scope(orphan["scope"])
                if "publication" in tables:
                    db.execute("DELETE FROM publication WHERE branch=?", (branch,))
                db.execute("DELETE FROM journal WHERE branch=?", (branch,))
                db.execute("DELETE FROM fork_receipt WHERE branch=?", (branch,))
    return {"applied": apply, "snapshots": len(plan), "confirm": fingerprint,
            "orphan_scopes": [record["scope"] for record in plan]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backup", "restore", "cleanup"):
        command = commands.add_parser(name)
        command.add_argument("--profile", required=True, type=Path, help="Single SillyTavern user data directory")
        command.add_argument("--offline", required=True, action="store_true",
                             help="Confirm SillyTavern is stopped and no process is writing this profile")
        if name != "cleanup":
            command.add_argument("--archive", required=True, type=Path)
        else:
            command.add_argument("--apply", action="store_true")
            command.add_argument("--confirm", help="Fingerprint printed by a fresh dry run")
    args = parser.parse_args()
    try:
        if args.command == "backup":
            result = backup(args.profile, args.archive)
        elif args.command == "restore":
            result = restore(args.archive, args.profile)
        else:
            result = cleanup(args.profile, args.apply, args.confirm)
    except (ValueError, OSError, sqlite3.Error, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        print(f"Story memory maintenance failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
