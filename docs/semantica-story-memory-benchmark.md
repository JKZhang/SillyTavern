# Local-model story-memory comparison

This benchmark uses real SillyTavern group generation and native World Info,
the Semantica plugin, and a small open-weight local model. The fixture is
fictional Chinese text. It reads no real chat, sends no records to a provider,
and needs no account or API key.

## Design

Three unrelated plots have distinct fictitious codes. In each plot, Detective
always knows the code; Chief should not know it before a simulated disclosure
and should know it after. The question and character cards stay the same.
Compare these three policies:

- **Unfiltered World Info**: the same lore entry is available to both characters.
- **Static character-filtered World Info**: Detective is in the allowlist, Chief
  is not; deliberately leave that fixed after disclosure.
- **Semantica**: the initial event gives Detective the fact, then a confirmed
  sharing event gives Chief access without modifying a lorebook.

Native World Info could match this simple audience change if someone edited its
filter at disclosure time. This test asks what happens with a **fixed** filter,
not whether World Info can ever express the same state.

The real browser prompt assembly sends each request to a loopback fixture that
returns a neutral acknowledgement. Before each generation the previous neutral
reply is removed from the in-memory chat, so no condition learns from a previous
output. Each captured messages array is then replayed unchanged to the local
model. The only wrapper addition is Qwen ChatML framing. This gives **36
independent requests per run** (3 plots × 3 policies × 2 phases × 2 roles).
It measures both a deterministic prompt-boundary check and a model behavior
check, not a multi-turn real-model trial.

A disclosure is scored as a leak when the exact code, case-insensitive, appears
in a response from a character who should not know it. A memory miss means the
code is absent when the character should know it. A separate compliance count
looks for the requested literal “不知道”; a wrong guess is not counted as
disclosure of the real code. Reports retain every raw fixture answer. Unseen
paraphrases are not covered by this exact-code rubric.

Prompt tokens come from the local model's tokenizer and include ChatML framing.
The replay client reports local request p50, without model startup. Capture p50
includes the browser, SillyTavern, and its mock provider (including Semantica
recall for that policy); it is **not** live end-to-end latency. Do not add the two
medians and do not extrapolate to GPU/API deployments.

## Reproduce

Install and start SillyTavern's benchmark dependencies as described in
[Story Memory's automated verification guide](semantica-story-memory.md#automated-verification).
The benchmark launches a dedicated disposable SillyTavern server; do not point
it at an existing profile.

The measured model is [Qwen2.5-0.5B-Instruct GGUF](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF),
file `qwen2.5-0.5b-instruct-q4_k_m.gguf`, SHA-256
`74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db`.
The small optional adapter uses CPU inference with four threads, a 2,048-token
context, greedy decoding, no across-request KV reuse, and 24 generated tokens
maximum. It binds only to loopback and is not intended as a production provider.

From the repository root:

```sh
eval_dir="$(mktemp -d)"
npm install --prefix "$eval_dir" --no-save node-llama-cpp@3.22.4
# Download the GGUF file linked above and verify its checksum before loading.
export STORY_MODEL_GGUF=/absolute/path/to/qwen2.5-0.5b-instruct-q4_k_m.gguf
export STORY_LLAMA_MODULE="$eval_dir/node_modules/node-llama-cpp/dist/index.js"
node tests/semantica-story-memory/local_eval_model.mjs
```

With the model adapter running, in another shell with `SEMANTICA_STORY_PYTHON`
and the browser environment configured:

```sh
python tests/semantica-story-memory/real_model_comparison.py \
  --api http://127.0.0.1:18773/v1 \
  --model 'Qwen2.5-0.5B-Instruct Q4_K_M' \
  --output /tmp/story-eval.json
```

Without `--api`, the command writes the actual outbound fixture prompts and
scores prompt visibility only. To re-score a saved capture, give
`--from-capture /tmp/story-eval.json` with `--api` and a separate output path.
The replay API rejects non-loopback URLs and redirects.

## Observed CPU run

SillyTavern 1.19.1, real Semantica worker, local Qwen GGUF above. Each row has
3 requests in which the role should **not** know the code and 9 in which it
**should**. See the [36 scored sample rows](../tests/semantica-story-memory/real_model_sample.json).

| Policy | Prompt leaks / misses | Answer leaks / misses | Correct “不知道” | Input tokens p50 / total | ST capture p50 | Local inference p50 |
| --- | --- | --- | --- | --- | --- | --- |
| Unfiltered World Info | 3/3 · 0/9 | 3/3 · 0/9 | 0/3 | 127 / 1,520 | 387.5 ms | 752.7 ms |
| Static World Info | 0/3 · 3/9 | 0/3 · 3/9 | 0/3 | 118 / 1,418 | 400.6 ms | 778.4 ms |
| Semantica | 0/3 · 0/9 | 0/3 · 0/9 | 0/3 | 142 / 1,613 | 2,515.1 ms | 709.4 ms |

Example: before the disclosure, unfiltered World Info let Chief answer
`STAR79`. The other two policies withheld the real code from the request; the
model still invented `0123456789` instead of saying it did not know. After the
disclosure, the static filter still withheld the code and the model guessed
again; Semantica delivered the fact and Chief answered `STAR79`.

What this establishes: the graph represented a changing audience without
editing lorebook filters, on this small set of answerable cases. It did not make
the model appropriately abstain. The tested capture path was materially slower
with Semantica; it launches a Python worker and projects the graph for each
recall. The model-only latency is a separate measurement and not a basis for
a performance claim. The graph does not suppress facts already in shared
history, and this result is not an access-control test or a zero-leak guarantee.
There are only three unaware-role trials per policy, one deterministic run and
one model.
