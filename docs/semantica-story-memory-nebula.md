# Optional NebulaGraph 3.8 backend

Story Memory defaults to the local Semantica `ContextGraph`. To opt into
NebulaGraph, configure the **SillyTavern server process**, not a browser or an
individual chat. SQLite remains authoritative for story text, confirmed events,
publication position, branch lineage and retractions. The optional graph
stores only namespace-scoped hashes and `KNOWS` links to evidence events.

## Configure

Use the same Python interpreter as `SEMANTICA_STORY_PYTHON`:

```sh
"$SEMANTICA_STORY_PYTHON" -m pip install 'nebula3-python==3.8.3'
export STORY_MEMORY_GRAPH_BACKEND=nebula
export STORY_MEMORY_NEBULA_HOST=127.0.0.1
export STORY_MEMORY_NEBULA_PORT=9669
export STORY_MEMORY_NEBULA_SPACE=story_memory
export STORY_MEMORY_NEBULA_NAMESPACE=replace-with-a-unique-deployment-name
export STORY_MEMORY_NEBULA_USER=replace-with-service-user
# Inject STORY_MEMORY_NEBULA_PASSWORD from your server-side secret store.
```

Do not commit credentials or copy these settings into browser metadata.
Use a dedicated Nebula space and a trusted network boundary; the example
expects an already running NebulaGraph 3.8 cluster and configured storage
hosts. Do not expose Nebula publicly for this feature. Use a separate
deployment namespace for each SillyTavern instance sharing a graph space.
Use a service account limited to reading/writing this dedicated space, not
the administrative cluster credentials.

Initialize the graph with a schema-capable account once, then use the
runtime service account:

```sh
"$SEMANTICA_STORY_PYTHON" plugins/semantica-story-memory/graph_backend.py init
```

For production, create the dedicated space with your chosen replication and
partitioning first; it must use `FIXED_STRING(64)` or larger. If absent, the
initializer creates a three-partition, **single-replica** test/default space.
The only schema added is `sm_v1_grant_node`, `sm_v1_knows`, and `sm_v1_ready`.
Set `STORY_MEMORY_GRAPH_BACKEND=local` (or unset it) and restart to switch back.
No conversion or data migration is necessary. SDK per-call timeout defaults
to 500 ms; `STORY_MEMORY_NEBULA_TIMEOUT_MS` accepts 100–1000 ms.

## Query, visibility and fallback

1. Every recall replays **committed** SQLite events against the exact selected
   transcript anchors. Knowledge of a retracted or replaced fact, a sibling
   plot, or an alternate swipe is ineligible even if an old edge exists in
   NebulaGraph.
2. When the first eligible recall encounters an unseen journal revision, the
   worker writes its deterministic hashed vertices and edges idempotently.
   The journal-digest ready marker is one final vertex write, issued **after**
   all required edge writes. A failed write cannot publish a complete marker
   prematurely. The index is derived state, not a write-through journal.
3. On a ready matching revision, run an actual nGQL `GO … OVER sm_v1_knows`
   traversal for the role and intersect the returned hashed evidence IDs with
   the active SQLite grants. Only the SQLite projection can supply fact
   text, evidence quotes, provenance and final ordering. Extra remote edges
   cannot reveal additional facts; missing expected edges trigger fallback.
4. If Nebula is unreachable, incomplete, misconfigured or exceeds the request
   budget, Story Memory falls back to the existing local ContextGraph result
   for **the same** role, profile, branch and anchors. Ordinary roleplay and
   local event writes do not require Nebula to be available. A role without
   any eligible grant returns no facts without a graph round trip.

This is **logical publication for Story Memory**, not a native multi-statement
Nebula transaction. Raw administrative nGQL can see staging/obsolete hashed
edges. The index has one ready marker per branch, not one copy per swipe or
request. Given the existing 256-event/16-recipients-per-event caps, one
retained event journal can produce at most 4,096 KNOWS edges; note that data
for retired profiles or branches remains on the graph unless cleaned.
No raw scene text or quotes go to Nebula, but hashed relationship topology
is still metadata requiring appropriate access control.

## Rebuild or clean one branch

Stop SillyTavern while performing graph maintenance. Use the **same SQLite
path and namespace** that the server uses, and quote the exact serialized
scope. A native child also has a fourth element: its snapshot UUID in
chat metadata. Rebuild reads SQLite and never writes to it.

```sh
"$SEMANTICA_STORY_PYTHON" plugins/semantica-story-memory/graph_backend.py rebuild \
  --offline --db '/path/to/profile/semantica-story-memory.sqlite3' \
  --scope '["group","group-id","chat-name"]'
```

Before removing a branch from the SQLite backup/cleanup inventory, optionally
clear its remote projection while the journal still exists. Use the same
command with `clear --apply` in place of `rebuild`. This clears only the
selected scope's ready marker and known hashed vertices/edges and does not
delete SQLite history. Reopening that branch can rebuild it. If journals are
already gone or the whole deployment retires, remove or recreate the
**dedicated** graph space using your Nebula administrative tooling (never do
this on a space shared with unrelated workloads). A different absolute
SQLite path after restore intentionally creates a new profile graph identity;
the original remains independently isolated and can be retired separately.

## Validation

Default v1.0 regression runs six offline invariant/fallback tests with no graph
server. For a disposable loopback 3.8 fixture named `story_v7_*` only, initialize
the schema as above and run:

```sh
STORY_MEMORY_TEST_NEBULA=1 "$SEMANTICA_STORY_PYTHON" \
  tests/semantica-story-memory/test_graph_backend.py -v
```

The v0.7 run against NebulaGraph 3.8.0 and SDK 3.8.3 on a single host: nine tests
passed (four offline plus five live). Live tests include **26** exact
role/fork/anchor/profile/recall comparisons with fallback prohibited; a real
remote write interrupted before the ready marker; a removed remote edge
which produced the correct local result instead of an incomplete graph result;
and actual rebuild/clear CLI round trips preserving the SQLite journal.

A small synthetic test at the **current per-chat ceiling** used 256 committed
events and 4,096 grant edges. Forced rebuild took **438.3 ms**. Warm
in-process SQLite/graph dispatch medians [local vs. Nebula] were
**104.57 vs. 21.31 ms** (8 serial requests) and **649.93 vs. 56.45 ms**
(16 requests at four concurrent client workers). Remote mode was verified
without fallback. These values include local event replay and Nebula protocol
round trips but not browser, Node/Python process startup, or model inference.
The local path in this comparison rebuilt its in-process ContextGraph on
each dispatch; the remote graph was already materialized. This is not a
multi-host benchmark or evidence of a general Nebula performance advantage.

The separate capacity smoke test uses `STORY_MEMORY_TEST_NEBULA_CAPACITY=1`
together with the live fixture flag. It seeded **16 independent branch
scopes**, each with 256 journal events and 4,096 KNOWS edges (**65,536 edges
total**), in a dedicated loopback space. Seeding and forced rebuild took
**6.58 s**. In 64 authorized reads with four concurrent client workers, every
result came from the correct branch with no local fallback (warm in-process
P50 **44.67 ms** in that run); 16 additional uninformed-role reads were empty.
This is a capped synthetic workload on one machine, not a production cluster
capacity or latency claim. A separate real SillyTavern HTTP/CSRF smoke also
verified authorized and unauthorized recall, removed-anchor exclusion, and
the presence of the graph ready marker and KNOWS edge independently; local
ContextGraph fallback was disallowed for that smoke.

## v1.0 readiness and recovery

Use **Check graph status** in the story-memory panel (or the authenticated
same-origin `POST /api/plugins/semantica-story-memory/graph-status` endpoint).
It checks the selected branch, with optional viewer and accepted anchors,
without initializing the SQLite journal, rebuilding Nebula, contacting a
model, or changing any story event. It reports only:

| Field | Meaning |
| --- | --- |
| `backend` | `local` (default) or configured `nebula`. |
| `state` | `local`, `ready`, `stale` (no matching ready marker or a missing expected grant), or `unavailable` (connection, driver, configuration or query failure). |
| `checked` | `none`, `marker`, or `selected-role-edges`. A ready marker alone is not verification of all graph edges. The stronger edge check runs only when the selected viewer has committed grants for the accepted anchors. |
| `journal_authoritative` | Always true; graph availability never changes the story authority. |

The result does not expose story text, hashes, credentials, network addresses,
or provider error messages. If the panel reports `stale`, a subsequent
eligible recall can rebuild a missing/outdated marker; if the marker already
matches but an expected edge is missing, use the offline rebuild command
above. During an outage, the authoritative local recall remains available and
the next request can reconnect. Non-enumeration of raw facts does not make
graph status a replacement for authentication; it uses SillyTavern's normal
plugin authentication and CSRF protection.

The persistent story worker can reuse **one** SDK session per process for the
same server/configuration. It does not cache a profile, branch, journal, edge
reader result or role grant in memory. Next use replaces a session after 20
seconds of idle or two minutes of age; worker exit cleans it up. A network or
query error discards the session rather than silently replaying failed
statements on a new connection. Set `STORY_MEMORY_NEBULA_REUSE=0` to use
fresh sessions instead. Pooling is internal to the persistent worker, not
required for one-shot or maintenance commands.

The v1.0 disposable loopback run passed **13 graph tests** (six offline and
seven live, including the opt-in capacity case). An actual SillyTavern HTTP
smoke using the persistent worker rejected a missing CSRF token with 403,
reported stale without creating a journal, returned the exact fact only to
the intended role, and reported readiness with selected-role edges. In a
separate live fault injection, graphd alone was stopped and started again:
the same persistent worker moved from ready to unavailable to ready, and
its SQLite fallback returned the same authorized result (and no result to
the uninformed role) throughout the outage. This does not simulate multiple
storage hosts, replica failover, or production network conditions.
