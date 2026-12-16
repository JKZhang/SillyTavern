# Recall profiling: Python startup, SQLite and ContextGraph

This synthetic profile uses the actual Story Memory Python worker and an
isolated temporary SQLite file. Every timed recall returns and verifies the
same visible facts. No real accounts, chats, model, or graph service are used.

Run from the repository root with the Semantica-enabled Python in the
[installation guide](semantica-story-memory.md):

```sh
PYTHONDONTWRITEBYTECODE=1 "$SEMANTICA_STORY_PYTHON" tests/semantica-story-memory/recall_profile.py --events 2 --samples 7
PYTHONDONTWRITEBYTECODE=1 "$SEMANTICA_STORY_PYTHON" tests/semantica-story-memory/recall_profile.py --events 128 --samples 7
```

- **Empty Python:** start and exit a new interpreter.
- **Import:** a fresh interpreter imports the same Semantica ContextGraph
  module used by recall and exits.
- **Worker recall:** invoke the real Python CLI as the Node plugin does, with
  JSON over pipes; includes startup, imports, SQLite, graph and serialization.
- **Warm dispatch:** call the same dispatch function after imports, reopening
  SQLite each time; this is a diagnostic, not a deployed persistent worker.
- **Warm graph:** pass pre-normalized in-memory events directly to recall,
  including projection and a ContextGraph lookup, but excluding SQLite.

Medians are independently measured; they do not add up to total time. Warm
dispatch minus warm graph can indicate the scale of SQLite/decoding overhead,
but is not a direct SQLite-only sample. The subprocess is cold per invocation;
the OS filesystem cache is not flushed.

## Baseline measured on the CPU runner

Python 3.12.16, commit `066ba20` local worker, seven samples for each journal.
Milliseconds, p50:

| Events | Empty Python | Import ContextGraph | Worker recall | Warm dispatch | Warm graph |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2 | 11.828 | 1,370.281 | 1,407.532 | 1.060 | 0.257 |
| 128 | 12.457 | 1,312.440 | 1,383.055 | 7.124 | 5.782 |

The earlier [browser benchmark](semantica-story-memory-benchmark.md#observed-cpu-run)
measured about 2.52 s for the overall SillyTavern-to-mock path with Semantica.
That was a different run and workload, so do not subtract the medians to
estimate browser overhead. On this isolated test, Python imports dominate the
local worker's latency. The warm path suggests a useful next experiment
(reuse an initialized worker), not a measured speedup of the plugin. Compare
the same actual HTTP and browser paths after changing worker lifetime.

This sets `STORY_MEMORY_GRAPH_BACKEND=local` explicitly. It does not measure
NebulaGraph network, storage, or consistency costs, nor any change in
real-model latency.
