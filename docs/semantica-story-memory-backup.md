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

## Upgrade rehearsal and rollback

Before upgrading from v0.7, stop the old server, note its exact checkout
revision and Python environment, and run its backup command. Keep the
pre-upgrade archive immutable and separate from newer backups. Rehearse by
restoring into a fresh data root with the current backup CLI, then run the
current server on loopback and verify the same chat, exact branch, character
avatar, and selected swipe. Compare the displayed facts and evidence sources,
not a language model's wording.

For a **binary rollback**:

1. Stop the newer server. If you need to preserve newer confirmed events,
   create a **separate** backup with the newer CLI. Do not overwrite the
   pre-upgrade archive. Keep the newer profile offline for later recovery.
2. Start from the exact older checkout, install its pinned dependencies, and
   use its CLI to restore the **pre-upgrade** archive into a **fresh** data
   root. Launch the old server against that root with graph mode local and
   optional decision service disabled. Do not pass a newer profile, SQLite
   journal or newer archive to the older release. Confirmed changes made
   after the pre-upgrade backup do not appear in the rollback.
3. Reopen the same branch and selected swipe and compare a knowing and an
   unknowing character to the pre-upgrade baseline. If a chat was renamed,
   use the original name; the scope also includes the group/solo owner and
   any branch UUID.

Pending AI-generated suggestions and draft-job state are **not** backup
data. Backups drop those temporary tables from the copied database and
compact the copy before packaging it. Confirmed events remain in the backup.
Never copy the active SQLite file directly over a different release.

A repeatable rehearsal uses synthetic fixtures and the actual current HTTP
plugin, with local Semantica only. Use the published v0.7 commit below, or set
`STORY_MEMORY_V07_REF` to an equivalent v0.7 revision in your clone. Set
`SEMANTICA_STORY_PYTHON` as in the setup guide:

```sh
git fetch --no-tags https://github.com/JKZhang/SillyTavern.git e807cea5fe29aabc77fab9ca8e91a2fc7632a9bc
python tests/semantica-story-memory/migration_smoke.py
```

## Incident playbook

| Symptom | First check | Recovery |
| --- | --- | --- |
| Plugin route missing | Server config used at startup (the launch command's `--configPath`, if set) has `enableServerPlugins: true`; check the server log for the plugin being loaded. | Keep `enableServerPluginsAutoUpdate: false`, check the checkout contains the plugin, and restart. |
| Worker unavailable or HTTP 503 | Verify the server process has an **absolute** `SEMANTICA_STORY_PYTHON` path and the same interpreter can import Semantica. Check the server log locally; don't share private history or credentials. | Use the interpreter from the installation instructions, set `STORY_MEMORY_WORKER=oneshot` as a temporary pool bypass, unset optional graph/decision settings for a local-only run, and restart. Capture recall/preview from the same chat and role before making edits. |
| Local works, optional graph misbehaves | Check the extension's graph diagnostic for the current branch; check the server's graph namespace, space and service account. Compare local vs optional mode with the same profile, exact branch, role and selected swipe. | Switch back to local first; SQLite is the source of truth. Follow the [graph rebuild guide](semantica-story-memory-nebula.md#rebuild-or-clean-one-branch) for the affected scope only. Retest matching facts and evidence after the rebuild. Do not delete or rewrite the journal to fix a remote index. |
| Index recovery doesn't match the previous output | Verify chat name, branch UUID, profile, role and selected message digest. A different swipe or an edit changes eligibility. | If the issue persists in local mode, stop before pruning or changing data. Save an incident backup and compare the same chat against the pre-upgrade snapshot in a separate data root. |
