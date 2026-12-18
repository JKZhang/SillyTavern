# Semantica Story Memory (v1.0)

SillyTavern owns the conversation and generation; Semantica supplies confirmed
fictional facts for the active character. This is an opt-in, local prototype.
Its default memory path requires no external model or embedding service.
Automatic suggestions, the NebulaGraph index, and decision-model advice are
all independently opt-in.

## Start locally

From the feature branch, with Node 20+, Git, and Python 3.11.5–3.13:

```sh
python tools/setup-story-memory.py --install
python tools/setup-story-memory.py --start
```

This wizard installs the pinned dependencies and launches a new **local-only**
profile under `.story-memory-local`. It does not change an existing SillyTavern
config or profile. Use `--check` to verify the isolated installation without
starting it. After launch, open the local address printed by SillyTavern, open
any character or group chat, then under Extensions → **Semantica Story
Memory**, opt that chat in. No model connection is required for manual editing,
preview, branching, or backup.

### Existing installation (manual)

If you want to keep using your existing local SillyTavern profile, work from the
feature-branch checkout and configure the plugin manually instead:


```sh
npm ci
python3 -m venv .story-venv
.story-venv/bin/python -m pip install --force-reinstall 'semantica @ git+https://github.com/JKZhang/semantica.git@f847ce8e81813e96b15ed56e1f14fab6b52a859d'
export SEMANTICA_STORY_PYTHON="$PWD/.story-venv/bin/python"
```

On Windows, point `SEMANTICA_STORY_PYTHON` at the absolute path of
`.story-venv\Scripts\python.exe`. In your SillyTavern `config.yaml`, set
`enableServerPlugins: true`, `enableServerPluginsAutoUpdate: false`, and keep
`listen: false`. If the file is absent, start SillyTavern once to create it.
Do not expose this prototype on a shared network. Restart with `node server.js`.

## Three-character example

Open a group chat with a detective, a medic and a chief. Under Extensions →
**Semantica Story Memory**, enable the chat. This example also works entirely
without JSON:

1. At the early message, select **Establish a new fact** and enter “The brass
   key is behind the observatory clock.” Select the detective and medic.
   **Preview audience changes** shows before and after; only **Publish reviewed
   event** commits. The retry uses the same event ID, and if another edit landed
   after preview, the journal makes you preview again.
2. At a later message, choose **Disclose a fact to characters**, select the
   key-location fact, and check the chief. Preview and publish. The chief now
   sees the clue in **Preview known facts**. **Revise a fact** replaces the
   active revision and its initial audience; **Retract a fact for everyone**
   deactivates that revision in this timeline.
3. From the earlier message, use SillyTavern's **Create Branch**. The chief still
   doesn't know there, while the detective and medic do. Branch and parent edits
   remain independent. Select a different accepted swipe on the anchored message
   to see that its anchored facts no longer apply.

### Suggest candidates for human review

Set a source message number (1-based) or leave it blank for the latest
non-system message. In **Establish a new fact**, click **Suggest candidates from
source message**. This sends the selected message (1–2,000 characters) with a
fixed instruction to the configured SillyTavern **Chat Completion** provider,
without the chat transcript, character prompts, or lore. The response lists
candidate facts, character claims, and speculation with exact quotes. Only a
candidate classified as confirmed can fill a draft; the model can still
misclassify, and an operator must decide if the fact is true, select the
audience, and explicitly publish. Claims and speculation in the list are not
publishable as facts. Changing the selected message invalidates pending
candidates and approval. Text Completion providers are not supported for this
optional feature; manual entry still works.

### Durable automatic draft queue

In an opted-in chat, turn on **Automatically draft from accepted replies**.
A successful selected assistant reply, or selection of an existing swipe,
queues extraction from that reply's text only. Streaming fragments, unfinished
swipes, failed generations, greetings on chat open, and user/system messages
are not background extraction triggers. The queue does not wait on a provider
inside story generation. It sends to your configured **Chat Completion**
provider and therefore can contribute to its usage or rate limits.

Open **Background draft queue**, choose **Open background drafts**, and review
the candidates before explicitly publishing. One accepted transcript digest
deduplicates on the server across reloads and tabs. Ready drafts are recovered
from the local profile without calling a provider. Use **Pause background
extraction** to stop new starts, or select several messages to open their
candidates for review or dismiss them as a batch. An already-started request
may finish while paused. Rejected/confirmed items leave the review list.
Failed or expired leases require explicit retry. Switching chats or editing /
swiping to a different prefix removes those drafts from the current review
list; publication from a stale or already-reviewed draft is refused.

The queue stores bounded candidate text and brief quotes, not transcripts.
It allows up to 20 starts per chat per rolling day and three tries per
draft. The opt-in applies to this exact chat; branches do not inherit it.
Replies over 2,000 characters and chats over 2,048 messages are skipped.
See [draft storage and approval guarantees](semantica-story-memory-drafts.md).

The Python worker stays warm by default and reads current SQLite state for every
request. See [worker limits, rollback and measured HTTP timing](semantica-story-memory-worker.md)
for the warm HTTP result and the separate cold-start cost.

### Optional backends and decision advice (v0.6–v0.7)

- **NebulaGraph 3.8**: [configure and rebuild the optional graph index](semantica-story-memory-nebula.md).
  SQLite remains authoritative, and only hashes and knowledge relations are
  materialized remotely. If the graph read is incomplete or unavailable, the
  local path reconstructs from the exact same source. **Check graph index
  status** is a read-only probe for the selected chat/role; it does not repair
  anything. Use the offline command for explicit rebuilds.
- **Jev 1.14 / aiXdecision-4B**: [configure optional advisory checks](semantica-story-memory-decision.md).
  A second opinion is an explicit button on a quoted candidate or an ordinary
  revised fact; it sends only the displayed evidence and, for a conflict check,
  the chosen non-private comparison fact. It never replaces the operator's
  classification or audience, writes an event, or changes a character reply.
  Missing advice, abstention, and timeouts do not block manual review.

### Private scenes and separate prompt sources

Use **Record a private scene** on a neutral chat turn to store a fictional
secret only in the local journal. Choose the characters present, review the
audience, then publish. The sentence is not added to the shared chat file. The
model request for a character can still contain that character's private facts,
and the model may repeat them in a shared reply. A configured hosted provider
or local request logs can also see the fragments they receive; do not use this
feature for confidential real-world information. The journal does not scrub a secret
already in shared history, World Info, cards, or other extensions. The preview
covers the **graph projection only**, not everything shown to the model.
This is not per-user confidentiality or access control for multiple real users.

### Advanced JSON input

The former API-oriented interface is still under **Advanced: publish event
JSON**. Substitute your extension's shown avatar IDs:

```json
[
  {
    "id": "turn-8",
    "kind": "establish",
    "fact": "key-location",
    "text": "The brass key is behind the observatory clock.",
    "knowers": ["detective.png", "medic.png"],
    "source": "Turn 8: detective tells medic"
  }
]
```

Click **Publish confirmed events**. Leave message linking checked if the last
selected message is the accepted source; uncheck only for a deliberately
branch-level fact. To see the graph contribution in isolation, do not put the
secret in shared group history, character cards, World Info or the user prompt.
Use a neutral source message and ask each character: “Where is the brass key?”

- The detective and medic should receive the fact in their assembled context;
  the chief should receive no injection.
- Publish the event below and ask the chief again. The chief now receives it.
- Once the chief learns the fact, use **Create Branch** on the earlier
  message, or run `/branch-create 0` if that message is the first one. The
  detective and medic remember the fact in the branch, but the chief does not.
  Use **Preview known facts** to check this without generating a reply.

```json
[
  {
    "id": "turn-30",
    "kind": "share",
    "fact": "key-location",
    "revision": "turn-8",
    "knowers": ["chief.png"],
    "source": "Turn 30: medic tells chief"
  }
]
```

Publish a new `establish` event with the same fact ID to replace it; only the
new revision's listed characters know the new value. To invalidate an active
fact, publish a `retract` event with `id`, `fact`, `revision`, and optional
`source`. Event IDs are immutable per chat; repeat the exact same event safely
or choose a new ID. A multi-event publish succeeds or fails as a unit.

To compare World Info, add the same secret as a **group-chat-bound** entry
triggered by “brass key,” with no character filter. Compare the model input for
the same question with that entry enabled, then disable it for the graph test.
World Info also supports filtering; the point of the graph is to derive
visibility from explicit disclosure and revision events, not to claim that
World Info has no controls.

## Branch snapshots and recall preview

- In an opted-in chat, **Create Branch** (including the slash command and
  selected swipe) copies an independent journal for the accepted message prefix.
  A revision, disclosure, or retraction positioned after the fork is not copied.
  Afterward, publishing on one timeline cannot affect the other. Forking a
  child again takes a new snapshot of that child. Taking a **Checkpoint**,
  importing a chat, and starting a plain new chat do not copy a journal.
- The fork point is a **message position**, not a wall-clock timestamp. New
  publications carry the latest selected message digest at publication time, even
  if marked branch-level. Legacy events with a source anchor use that anchor;
  legacy unanchored events and events published with no usable message position
  stay in their original chat and are skipped rather than guessed.
- The child journal is copied in one SQLite transaction. It uses a fresh chat
  ID in addition to the chat name, so a failed chat save cannot accidentally
  attach a prepared snapshot to a future chat reusing that name. If copying fails,
  the native branch still opens with memory disabled; return to the source to retry.
  Existing journals are not rewritten. The snapshot is local, not included in
  JSONL export, and its scope does not follow a chat rename.
- Choose a character in the extension panel and click **Preview known facts**.
  It shows the same recall candidates as normal generation before token trimming,
  their establishing event and how the selected character learned them. It
  does not call a language model, edit memory, or cover other prompt sources.

## Wiring and limits

| Step | Input → output | Direction |
| --- | --- | --- |
| Review | Draft event and selected transcript digests → before/after audience and revision token | Browser pulls a no-write preview; operator separately confirms |
| Suggest | One explicitly selected source message → quoted candidate drafts | Browser calls configured Chat Completion through ST, no writes |
| Publish | Confirmed events, current chat scope, SHA-256 prefixes of accepted messages → append count | Browser pushes to an authenticated same-origin ST plugin |
| Fork | Source / child scope and selected prefix digests → independent bounded journal | Browser pushes a snapshot request during native branch creation |
| Preview | Chat, selected character, and message digests → recall candidates with event IDs and sources | Browser pulls on demand, no model call |
| Recall | Chat scope, active speaker avatar and currently selected message prefixes → active known facts with source and disclosure source | Browser pulls at generation time |
| Inject | Visible fact text and token budget → one ST extension prompt fragment | Browser calls ST's prompt API; ST sends its normal model request |

The server derives the user data directory from SillyTavern rather than the
request body. SQLite stores the per-user journal; a Semantica `ContextGraph`
projects `Character —KNOWS→ Fact` and event provenance. Different chat IDs
never share a live journal stream. Anchored messages are represented by hashes, not
sent as raw history; edits/deletions/alternative swipes invalidate affected
hashes. Chats above 2,048 messages do not use message-anchored facts. No stale
fragment is reused if the lookup fails. The graph fragment is not searched by
World Info and is capped at 384 tokens and 8% of available context.

This is prompt scoping for **fictional characters**, not an access control
system for real users or a guarantee about model text. Anyone who can edit
the same ST account can inspect its fictional facts. The addon cannot remove
secrets present in existing history, lorebooks, or other extensions. No
automatic publishing or model policy decisions; the optional graph index does
not replace the SQLite journal. Back up or remove the separate
`semantica-story-memory.sqlite3` file in the ST user data directory when needed.
Deleting/readjusting a chat is not physical deletion of its journal.

## Backup and recovery

Use the [offline backup, restore and cleanup guide](semantica-story-memory-backup.md)
to keep one profile's chat files and SQLite journal together. A normal ST chat
export does not include the separate memory. Existing v0.1–v0.1.2 journals
remain readable by v1.0 and do not require a destructive migration. Use the
offline guide for the verified v0.7 upgrade and fresh-copy rollback. Unpublished
drafts are deliberately excluded from portable backups.

## Automated verification

With Node dependencies installed and the pinned Semantica interpreter ready:

```sh
export SEMANTICA_STORY_PYTHON=/absolute/path/to/python
python -m pip install playwright
python -m playwright install chromium --only-shell
bash tests/semantica-story-memory/run_regression.sh
```

The script creates disposable server profiles and runs lint, candidate contracts,
backup/restore tests, authenticated HTTP integration and the browser regression.
It never points at a real profile. Optionally set `ST_TEST_CHROMIUM` for a
compatible installed Chromium and `ST_BROWSER_PYTHON` for the test interpreter.
To run just the HTTP test against a **disposable** server that you started:

```sh
ST_TEST_ORIGIN=http://127.0.0.1:8000 node --experimental-vm-modules --test tests/semantica-story-memory/story-memory.test.mjs
```

For actual model behavior versus World Info, see the separate
[local Chinese benchmark](semantica-story-memory-benchmark.md). It incurs CPU
time and is intentionally not part of the deterministic regression.

### Full outgoing prompt comparison

Run the browser regression from the repo root (with `npm ci` and
`SEMANTICA_STORY_PYTHON` as above):

```sh
python -m pip install playwright
python -m playwright install chromium --only-shell
python tests/semantica-story-memory/browser_comparison.py
```

If a compatible Chromium is already installed, set `ST_TEST_CHROMIUM` to its
executable path instead. The script starts a temporary SillyTavern instance,
loads three synthetic character cards and fresh group-chat fixtures, and
captures the **actual model-adapter request** at a loopback-only mock provider.
It exercises unfiltered World Info, native per-character World Info filtering,
graph recall before and after disclosure, a fresh sibling chat, and a native fork with separate writes and recall preview. The mock always
returns neutral text to avoid introducing the secret into shared history. No
external provider is called; this measures whether the fact reaches the model
input, not how a real model would answer. The browser suite also checks the
review screen, selective input to the extraction adapter, edited facts, and
private scenes across distinct timelines.

When generating an alternative swipe, the old reply is excluded from source
anchors before the new reply is accepted, matching the prompt builder.
Changing an anchored message while recall is in flight invalidates the old
fragment. The message digest encoding is unchanged from v0.1.

Observed against SillyTavern 1.19.1, Semantica pinned above, and headless Chromium
on the local fixture:

| Condition | Detective | Medic | Chief |
| --- | --- | --- | --- |
| World Info, no character filter | Included | Included | Included |
| World Info, static Detective/Medic filter | Included | Included | Omitted |
| Graph, before disclosure | Included | Included | Omitted |
| Graph, after publishing disclosure to Chief | Not rerun | Not rerun | Included |
| Graph, sibling chat without a confirmed event | Omitted | Omitted | Omitted |
| Native fork from before the Chief disclosure | Included | Included | Omitted |
| Fork after a separate disclosure to the Chief | Not rerun | Not rerun | Included |
| Parent after its own retraction | Not rerun | Not rerun | Omitted |
| Fork after that same parent retraction | Not rerun | Not rerun | Included |
| Native fork when snapshot service is unavailable | Omitted | Not rerun | Not rerun |

Static World Info filtering is sufficient for a fixed audience. The graph is
useful when the audience changes as a consequence of explicitly recorded story
events, without editing a separate lorebook filter. This comparison does not
measure latency, writing quality or real-model leakage.
