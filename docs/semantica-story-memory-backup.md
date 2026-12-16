# Back up and restore SillyTavern story memory

Story Memory is kept outside the chat JSONL files. SillyTavern's native chat
export alone does **not** save facts, disclosures or branch snapshots. The
optional offline CLI below keeps one profile's chats and memory together.

## Backup and restore

1. Stop SillyTavern and any other process writing to the profile. Point the
   CLI at **one user's subdirectory** under SillyTavern's data root, not at
   the data root itself. In local single-user mode this is usually
   `data/default-user`. `--offline` confirms that you have stopped the server;
   it cannot detect every running process.
2. From the repository root, run the backup. Python 3.11+ is enough for this
   maintenance tool; no Python package, API key or model is required.

   ```sh
   python plugins/semantica-story-memory/backup.py backup --offline \
     --profile data/default-user --archive story-memory.zip
   ```

3. Restore to a new profile path. The parent directory must already exist, and
   the profile path must **not** exist. There is no merge or overwrite mode.

   ```sh
   mkdir restored-data
   python plugins/semantica-story-memory/backup.py restore --offline \
     --archive story-memory.zip --profile restored-data/default-user
   ```

4. For a local single-user restore, configure Story Memory as in the
   [installation guide](semantica-story-memory.md#existing-installation-manual) and start
   SillyTavern with the isolated data root:

   ```sh
   node server.js --dataRoot "$PWD/restored-data"
   ```

   Open the restored chats and verify recall in the extension's preview for
   both the main story and a fork. In a multi-user instance, restore only to
   a fresh profile for the intended account and set up that account using
   SillyTavern's own management tools.

The archive includes solo and group JSONL chats, saved group metadata, character
cards, World Info, and a consistent SQLite copy of the journal (including
publication digests and fork receipts when present). An older journal without
these extra tables is preserved, not rewritten. Source files and headers are
copied without transformation; chat names and branch IDs stay intact. Backups
do **not** copy application accounts, settings, API key files, extensions,
generated portraits or chat attachment assets. Add those back separately if
needed. In particular, an attached image in a chat may still point to a file
outside the backup.

The backup is a **plain, unencrypted ZIP**. Its paths and contents are checked
on restore but it is not signed. Use backups you created yourself and protect
the archive like the original chat files, including private fictional notes.
The temporary archive is created alongside the destination and published only
once complete, without overwrite. The destination filesystem must support
hard links. Restore reserves a new directory and removes it on a handled
restore error. After an interrupted restore or power loss, verify or remove
any incomplete new directory before retrying. Do not start SillyTavern on this
directory before restore finishes.

## Optional: remove orphan snapshots

A failed save can leave a fork's separate journal without a corresponding chat.
The CLI checks the snapshot IDs in solo and group chat headers. It will propose
deleting only receipt-backed fork snapshots whose IDs are absent from those
headers and that are not referenced as parents by another receipt. A snapshot
ID found under a renamed chat is kept; old non-fork journal records are not
pruned. This cannot determine whether a detached chat kept elsewhere might be
re-imported later. Keep a backup before applying.

Stop SillyTavern, run a dry run, and inspect the listed scopes:

```sh
python plugins/semantica-story-memory/backup.py cleanup --offline \
  --profile data/default-user
```

Apply only if the plan is correct. Replace the placeholder with the dry run's
`confirm` string; if the plan has changed, nothing is deleted.

```sh
python plugins/semantica-story-memory/backup.py cleanup --offline \
  --profile data/default-user --apply --confirm '<confirm from the dry run>'
```

Cleanup is a single SQLite transaction and does not remove chat files. It is
not secure erasure; old SQLite pages and prior backups may still contain the
data. Cleanup stops rather than guessing if a chat header is unreadable.

## Verify locally

```sh
python tests/semantica-story-memory/test_backup.py -v
```

Tests use temporary profiles, with Chinese filenames and story data, and cover
main/child disclosure isolation after restore, legacy upgrade compatibility,
bounds on what can be restored, and cleanup that preserves live and referenced
branches.
