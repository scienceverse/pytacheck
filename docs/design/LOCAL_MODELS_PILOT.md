# Running checks on a local model

20 December 2026 · [Proposal](LOCAL_MODELS.md) · [Reviews and issue history](LOCAL_MODELS_REVIEW.md) · [Measurements by passage](power_local.csv)

**Use the local configuration and stop repeating truncated requests.**
Keep both production power schemas unchanged for now. Of the four configurations
tested, Qwen3.5-4B with nullable fields merits a larger evaluation. Even that
configuration misread two of five positive examples. The evidence for training
a power classifier or a Qwen adapter is still too sparse.

## Changes in the two workspaces

* Both APIs accept an explicit `METACHECK_LLM_MODEL` under `ollama/`,
  `lmstudio/` or `vllm/` without a cloud key. See the [server settings](../ENVIRONMENT.md#self-hosted-models).
  The R help and both READMEs show local use. An endpoint alone does not
  turn on generation. A failed local request stays with the chosen provider.
  Both APIs ran the demo power check with cloud keys removed against a local
  test server emulating each of the three providers.
* Python now treats a local structured reply with `finish_reason=length`
  as an output limit, as R's ellmer did in a loopback test. A malformed
  reply with an ordinary stop can still be retried. Free-text handling and
  the power module's fallback policy are unchanged.
* R still groups codebook columns by prefix. It now fetches manuscript
  evidence for this step only when it can send a request. Python already
  checks this condition first.

## What the model actually cost

The [driver](../../benchmarks/power_local.py) ran the Python power extractor on
21 passages from eight files in the [accuracy matrix](../../parity/accuracy/matrix.toml).
Some files are alternate exports of one study. A local HTTP test using both
APIs and a canned model reply confirmed the exact schemas. Python's Ollama
schema requires only `power_type`. R's OpenAI-compatible schema requires all
eight keys and accepts nulls for the other seven. The experiment switched only
the schema in the Python client, keeping prompts and postprocessing fixed.
These timings therefore measure inference through one client.

Each row covers the same 21 passages. Tokens include chat formatting, retries
and fallback. Times are seconds, with p95 taken at the nearest rank. Each
passage ran alone so one failed structured extraction triggered fallback.
When a batch has partial success, the module instead counts unchecked
passages. The 512-token cap deliberately exercises failures.

| Qwen3.5 and schema | Requests | Retries | Fallbacks | Input | Output | Median | p95 | Total | Analyses / marked complete |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2B optional, before | 56 | 28 | 7 | 21,490 | 20,620 | 1.33 | 35.88 | 278.18 | 21 / 6 |
| 2B optional, after | 28 | 0 | 7 | 14,806 | 6,284 | 1.26 | 10.42 | 85.23 | 21 / 6 |
| 2B nullable, before | 21 | 0 | 0 | 5,771 | 2,316 | 1.75 | 2.09 | 37.29 | 21 / 14 |
| 2B nullable, after | 21 | 0 | 0 | 5,771 | 2,316 | 1.77 | 1.91 | 36.68 | 21 / 14 |
| 4B optional, before | 21 | 0 | 0 | 5,771 | 1,040 | 2.19 | 10.27 | 72.84 | 19 / 0 |
| 4B nullable, before | 21 | 0 | 0 | 5,771 | 1,732 | 3.22 | 10.84 | 100.59 | 19 / 1 |

**Seven 2B passages hit the cap five times apiece** with optional fields.
The new client accepted the stop signal the first time on all seven,
saving 21,020 tokens overall. Row counts, completeness counts and fallback
decisions matched per passage. Neither 4B run hit the cap, so only 2B was
rerun after the change. These are single runs on a shared laptop. Initial
GPU compilation and concurrent work can affect wall times.

One repeat at the library's **4,096-token default** used the first
`published.pdf.tei.xml` passage with 2B. Optional fields still exhausted the
limit, then fallback succeeded in a total of 50.99 s. Nullable fields took
one request, 130 generated tokens and 2.02 s. This single case cannot estimate
how often the default limit is reached.

### Accuracy on known answers

Eight hand-written probes cover three negatives and five positives with
six analyses. Each was sent directly to the extractor. The scorer pairs
analyses within a passage by minimum field differences after canonicalisation.
A missing value was reported in the passage but omitted by the model. An
unsupported value fills a field the passage left unspecified. A wrong value
disagrees with a supplied value. Missing rows contribute missing fields.

| Model and schema | Exact passages | Missing fields | Unsupported fields | Wrong fields | Missed analyses |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2B optional | 3/8 | 8 | 6 | 1 | 0 |
| 2B nullable | 3/8 | 0 | 11 | 2 | 0 |
| 4B optional | 3/8 | 11 | 2 | 1 | 1 |
| 4B nullable | 6/8 | 0 | 1 | 3 | 0 |

**Scoring convention.** The per-group probe credits a derived total of
128 for 64 participants in each of two groups. A literal 64 scores as an
error. The schema has no field for the basis of N. Agree how to preserve
and score the printed count, its basis and any derived total before using
these results to select a model. The [review](LOCAL_MODELS_REVIEW.md#model-settings-reach-several-checks)
also describes how a response limit can affect later calls.

All four got the three negatives right. With nullable fields, 2B marked
the sensitivity example complete by filling in three unspecified fields.
The 4B model still made errors on planned versus recruited sample size
and the per-group example. A filled row can therefore be misleading.
The 21 manuscript passages have no adjudicated answers.

**Power classification.** Rules labelled 18 of 21 manuscript passages
`unknown`. Lowercasing and retaining only word characters collapses the
sample to 16 distinct strings, including 14 unknowns. Even those include
closely related versions. The current type rules recognise four of the
five positive probes when given the passages directly. The implicit sample
size calculation remains unknown. Include that pattern in a wider rules
baseline. Label whole papers, including missed passages and hard negatives,
split by study, then compare rules, character n-grams and a BERT encoder.
Keep classification separate from the decision that reporting is complete.

## Where a pre-filter can help

**Codebook matching.** Across ten local repository fixtures, both projects
produced 88 column rows. Summing distinct unlabelled names per repository
gave 57. All ten codebook definitions were already used. No repository had
both unresolved columns and unused labelled definitions. Replaying the
matcher therefore produced zero requests. The separate
[fuzzy fixture](../../tests/mod_codebook/fixtures/repos/fuzzy) left four
names on each side and triggered one request. These counts come from
`codebook_check` on local copies with the demo paper, models off, local-only
mode and scale extraction enabled, followed by intercepting the matcher's
model calls. Python used `METACHECK_CONCEPTS=rules`.

The [synthetic survey](../../benchmarks/codebook_retrieval.py) has 15
hand-picked synonym pairs, repeated for ten items in two waves. Both sides
use aligned wave and item numbers. Grouping by those numbers first leaves
15 × 15 possible pairs per group. Trigram similarity uses binary cosine.
The hybrid averages that with cosine similarity of mean-pooled MiniLM
embeddings. For each column, count its own matching stem among the first
*k* candidates. To measure prompts, send the union of the group's shortlists
to the existing prompt builder and intercept the call.

| Selection | Retained stems out of 15 | Requests | Prompt tokens |
| --- | ---: | ---: | ---: |
| Full 300 × 300 | 15 | 36 | 38,124 |
| Aligned wave and item | 15 | 20 | 7,040 |
| Trigrams, k = 3 / 5 / 10 | 5 / 7 / 11 | 20 each | 6,640 / 6,840 / 7,040 |
| Hybrid, k = 3 / 5 / 10 | 14 / 14 / 15 | 20 each | 7,040 each |

Grouping saved 82% of input tokens on this constructed example. Embeddings
ranked synonyms better, but pooling brought all 15 targets back into every
prompt. Scoring the 30 stems took 0.9 ms for trigrams and 137.6 ms for the
encoder including load on CPU. There are only 15 independent pairs. This
tests candidate survival, with no evidence about final match accuracy.
Avoid discarding candidates on unverified numbering, arbitrary IDs or
renumbered scales. Collect real unmatched examples before deployment.

**Scale naming.** Using one synthetic six-column group per paper with no
item wording or answer ranges, final naming alone took 21 prompts and
27,000 input tokens in each project. The largest prompt had 3,899 tokens.
R development made zero discovery requests. Python still built 18 text
and 21 prefix requests in the isolated prompt test. To evaluate evidence
retrieval next, annotate which sentences justify each name and compare
shortlists against the current context. These offline counts omit chat
formatting and responses.

## Relevance to Lakens's timeout

[Metacheck #908](https://github.com/scienceverse/metacheck/issues/908)
occurred with models **off**. Token savings cannot explain that timeout.
In the R prefix helper, 41 synthetic previews of six numbered columns
(`Survey1` through `Survey6`, each holding 1 through 10) and the demo paper
produced 41 groups both ways. Moving prompt construction inside the gate
reduced real `text_search` calls from 82 to zero. Median elapsed time over
five alternating warm runs fell from 358 to 104 ms. Outputs were identical,
including attributes. This isolates a small saving. The original deposit
was not timed here. The [issue investigation](LOCAL_MODELS_REVIEW.md#what-would-help-with-908)
separates the earlier script-processing improvements and remaining wide-file
reports from this change.

## Reproduction

The initial comparison used Python `f09bbc1ba`, R fixtures `8b124fd6`, R
development `163b0a4f`, R 4.5.3 and ellmer 0.5.0. Use the Python lockfile
with the `llm`, `concepts` and `data` extras. The scripts take local files
and do not install or upload models.

* Use the Q4_K_M GGUF files for [2B](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/tree/f6d5376be1edb4d416d56da11e5397a961aca8ae)
  and [4B](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/tree/e87f176479d0855a907a41277aca2f8ee7a09523).
  They occupied 1.28 and 2.74 GB on disk. On an RTX A1000 6 GB laptop
  GPU with llama.cpp b13541 Vulkan, sampled device memory peaked at 1,454
  and 3,060 MiB, respectively. Server peak resident memory was about
  2,270 and 3,550 MiB. Device totals include other GPU use.
* Use the [Qwen tokenizer](LOCAL_MODELS.md#reproduce-the-measurements)
  and [MiniLM files](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41)
  `tokenizer.json` and `onnx/model_quint8_avx2.onnx`. Set `R_MAIN`, `R_DEV`
  and `MINILM` to the corresponding source or model directories.

Start one server at a time, substituting `4` for `2` for the larger model.
Run the client from the Python project in another terminal. Each run warms
up once, alternates schema order, requests temperature zero and seed
8675309, and disables response caching.

```sh
llama-server -m Qwen3.5-2B-Q4_K_M.gguf --offline -ngl all -t 4 -c 8192 -np 1 \
    --alias qwen3.5:2b --host 127.0.0.1 --port 18302 --no-cache-prompt --reasoning off
```

```sh
uv sync --frozen --extra llm --extra concepts --extra data
.venv/bin/python benchmarks/power_local.py "$R_MAIN" qwen3.5:2b --port 18302
.venv/bin/python benchmarks/power_local.py "$R_MAIN" qwen3.5:2b --port 18302 --legacy-retries
.venv/bin/python benchmarks/power_local.py "$R_MAIN" qwen3.5:2b --port 18302 \
    --max-tokens 4096 --case 'tests/testthat/fixtures/formats/published.pdf.tei.xml#0'
.venv/bin/python benchmarks/codebook_retrieval.py /tmp/qwen35-tokenizer.json \
    "$MINILM/onnx/model_quint8_avx2.onnx" "$MINILM/tokenizer.json"
.venv/bin/python benchmarks/llm_prompts.py "$R_DEV" /tmp/qwen35-tokenizer.json --r-no-discovery
```

In the CSV, `ollama` means optional and `openai` means nullable. Both used
the same loopback server. `legacy_retries=True` marks the runs on the original
client. The replay flag hides length stops from the new parser while retaining
them in the measurements. Error counts are blank for unlabelled passages.
