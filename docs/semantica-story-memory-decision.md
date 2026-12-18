# Optional decision-model advice (v1.0.1)

Story Memory can request a second opinion on an uncertain candidate without
passing the job to the role-playing model. It is **off by default** and only
runs when the operator explicitly requests an advisory. An advisory never
publishes, changes an audience, writes to the graph, or answers as a character.
Continue using manual review if the provider is unavailable or abstains.

## Setup

Continue using the pinned Semantica fork installer from the
[Story Memory guide](semantica-story-memory.md#start-locally). In a local YAML
file set one provider:

```yaml
decision_model:
  provider: jev  # or aixdecision
  timeout_seconds: 5
  jev:
    api_key_env: TYPESAFE_API_KEY
    model: jev-1.16.0  # optional; omit to keep jev-1.14.0
  aixdecision:
    endpoint: http://127.0.0.1:8090/v1/decisions
```

Set `SEMANTICA_STORY_DECISION_CONFIG` to the **absolute** path to that file
in the SillyTavern server environment and restart. Unset it and restart to
disable the endpoint. Jev 1.14.0 and 1.16.0 use the native TypeSafe System One endpoint;
the Jev profile accepts only those exact model IDs, not aliases. Existing installations
should rerun `python tools/setup-story-memory.py --install` before opting into 1.16.
Jev needs `TYPESAFE_API_KEY` in the server environment, never in YAML or the
browser. aiXdecision-4B (aiXdecision-261115) requires an existing self-hosted
service; check its `/health` endpoint before configuring Semantica. The
integration does not start the model or load weights. Keep the YAML under
operator control; this local prototype is not intended for untrusted shared
deployments. Model configuration is independent of the graph backend.

## Evidence and results

Only the selected quote (up to 600 characters), the candidate (up to 320),
and an optional manually selected existing fact (up to 320) can be sent to
the configured provider. The request never contains the chat transcript,
viewer list, graph scope, account identifiers, or journal contents beyond
those explicit selections. Do not select confidential information to send to
a hosted provider. Standard SillyTavern authentication and CSRF middleware still
apply. Malformed responses and transport failures yield unavailable; there is
no provider failover. The provider timeout is configurable from above zero
through six seconds, with a 10-second hard worker deadline. Low-confidence
or uncertain results are treated as abstentions; the 0.65 minimum for both
returned confidence and the winning option probability is a heuristic, not
a calibrated accuracy claim.

Evidence is classified as confirmed, character claim, speculation, or uncertain.
If comparing a selected established fact, the result can say conflict, no
conflict, or uncertain. A classification is never authorization to publish;
the existing human review remains mandatory. The adviser works even when the
graph backend is local and never automatically queries which facts conflict.

## Verification

```sh
"$SEMANTICA_STORY_PYTHON" tests/semantica-story-memory/test_decision.py -v
```

The tests cover bounded evidence and default-off operation, the native Jev
contract through a simulated HTTPS boundary, the native aiXdecision contract
through a real loopback HTTP service returning synthetic answers, plus
abstention and failure handling. The two Jev versions and the aiXdecision adapter receive the same six Chinese
labeled cases (objective narration, a lie, speculation, ambiguous evidence,
a contradiction and a compatible statement). The responses are synthetic;
these tests verify transport and mapping, **not** either model's accuracy,
abstention rate or inference latency. Those comparisons require a configured
Jev account and a running aiXdecision service; no paid or live model endpoint
is used by the tests.

### Measure configured real providers (optional)

After the operator has approved real calls (including any TypeSafe charges),
run with either config or both. Repeat `--jev-config` to compare distinct Jev
versions using separate files. Each file needs the matching provider:

```sh
"$SEMANTICA_STORY_PYTHON" tests/semantica-story-memory/decision_benchmark.py \
  --jev-config /absolute/path/to/jev.yaml \
  --aix-config /absolute/path/to/aix.yaml \
  --run-live > decision-benchmark.json
```

This performs six requests per provider/model on the exact same labeled Chinese
fixture. Requested and confirmed model IDs are reported; mismatched versions
are counted as unavailable. It reports answered and misclassified classifications, false
confirmations, conflicts and conflict errors, abstentions, hard subprocess
timeouts and unavailable results (including upstream timeout/transport
failures), and P50 wall time for completed requests. Timing includes worker
startup and transport, not just inference. Unavailable fixtures are not counted
as correct or as abstentions. The report contains fixture IDs and short labels,
not API keys, config contents, endpoints, or raw provider bodies. A nonzero
exit indicates at least one request could not complete. The six-case fixture
is intended for smoke evaluation, not a comparative accuracy claim.
