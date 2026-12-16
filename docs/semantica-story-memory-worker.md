# Persistent Story Memory worker (v0.8)

The SillyTavern server plugin now keeps one lazy Python worker for memory
operations. It reuses imported libraries, not facts or a previous response.
Every operation dispatches anew against the authenticated SillyTavern user's
SQLite file. SQLite and the existing graph-consistency checks remain
authoritative; worker lifetime does not change visibility, role isolation, or
branch semantics. The separate decision-model route retains its independent
concurrency cap and is not part of this benchmark.

The transport admits up to four operations (one active, three waiting).
An admitted operation has one eight-second deadline including queue time.
A timed-out active operation or a malformed worker response retires the worker.
The server waits for process exit before dispatching to a replacement and does
not automatically replay an operation. If a write timed out, check its
durable status or retry with its original idempotency ID: the SQLite commit may
have happened before the response was lost. Responses and queues are bounded;
the drafts list has a separate, larger bounded response allowance.

To roll back the transport, set `STORY_MEMORY_WORKER=oneshot` before restarting
SillyTavern. This uses the same data and operation contract but starts a
fresh Python process per request. No data migration is required.

The graph routes expose `Server-Timing`:
- `story_worker`: elapsed worker request time at Node, including queueing and
  transport (includes Python startup for a new subprocess).
- `story_queue`: admission to dispatch.
- `story_dispatch`: Python JSON parsing and operation time, including any
  lazy first-call import inside the operation. It excludes Python process
  startup and response encoding.
The one-shot fallback only reports `story_worker`.

## HTTP acceptance

From the repository root, with Node dependencies installed and
`SEMANTICA_STORY_PYTHON` set to the Semantica virtual environment:

```sh
python tests/semantica-story-memory/worker_http_profile.py
node --test tests/semantica-story-memory/worker-pool.test.mjs
```

The profile starts two disposable real SillyTavern servers with the same
synthetic 128-event workload, fixed local SQLite/ContextGraph mode and CSRF.
It checks both known and unknown roles and tests child-only disclosure without
changing the parent. It reports the first recall separately from 30 sequential
warm recalls and 12 recalls issued in bursts of four. P95 uses nearest rank.
Acceptance is warm **HTTP** P95 ≤200 ms on this measured workload. This is not a
browser-to-model latency target, NebulaGraph benchmark, public load limit, or
production SLA. The transport regression induces hangs, malformed replies,
and oversized replies with a local synthetic Python process.

### Observed run on the CPU runner

| Transport | First recall | Warm sequential HTTP P50 / P95 | Four-request burst HTTP P50 / P95 |
| --- | ---: | ---: | ---: |
| One-shot rollback | 2,066.32 ms | 1,726.03 / 2,062.38 ms | 1,836.49 / 1,915.73 ms |
| Persistent | 1,032.19 ms | 8.87 / 12.96 ms | 22.17 / 38.82 ms |

For the persistent mode, sequential P95 was **0.07 ms** queue and **9.56 ms**
Python dispatch. Four-at-a-time P95 was **26.42 ms** queue and **11.11 ms**
Python dispatch. These are separate distributions: their P95s need not add.
The sequential maximum HTTP time was 91.55 ms, and cold first recall still
took about a second. Nine existing HTTP regressions also passed in
persistent mode, including role scope, fork isolation, stale swipe exclusion,
preview/write behavior and CSRF. See the
[isolated recall profile](semantica-story-memory-recall-profile.md) for the
separate startup/import/graph breakdown.
