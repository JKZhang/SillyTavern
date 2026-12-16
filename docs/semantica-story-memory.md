# Semantica Story Memory (v0.1.2)

SillyTavern owns the conversation and generation; Semantica supplies confirmed
fictional facts for the active character. This is an opt-in, local prototype.
It requires no external model or embedding service to build or query memory.

## Start locally

From the repository root, with Node 20+ and Python 3.11.5–3.13:

```sh
npm ci
python3 -m venv .story-venv
.story-venv/bin/python -m pip install 'semantica @ git+https://github.com/JKZhang/semantica.git@0d58c805f11a679108edbe52ce32da87aff66baa'
export SEMANTICA_STORY_PYTHON="$PWD/.story-venv/bin/python"
```

On Windows, point `SEMANTICA_STORY_PYTHON` at the absolute path of
`.story-venv\Scripts\python.exe`. In your SillyTavern `config.yaml`, set
`enableServerPlugins: true`, `enableServerPluginsAutoUpdate: false`, and keep
`listen: false`. If the file is absent, start SillyTavern once to create it.
Do not expose this prototype on a shared network. Restart with `node server.js`.

## Three-character example

Open a group chat with a detective, a medic and a chief. Under Extensions →
**Semantica Story Memory**, enable the current chat and read the displayed
avatar IDs (not the display names). Substitute these IDs in the example:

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
automatic extraction, model decisions or graph database deployment. Back up or remove the separate
`semantica-story-memory.sqlite3` file in the ST user data directory when needed.
Deleting/readjusting a chat is not physical deletion of its journal.

## Automated verification

From a disposable ST profile with the server plugin enabled:

```sh
ST_TEST_ORIGIN=http://127.0.0.1:8000 node --experimental-vm-modules --test tests/semantica-story-memory/story-memory.test.mjs
```

The tests load the actual addon code in a test harness with minimal host
bindings and call a running SillyTavern server, which executes the real
Semantica worker. They verify the injected fragment, not a live model response.
The tests write temporary fictional scopes to the profile; use disposable data.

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
input, not how a real model would answer.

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
