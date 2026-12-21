# Local models for Pytacheck and Metacheck

**Proposal · December 2026** · [Reproduce the measurements](#reproduce-the-measurements)

See the [independent reviews](LOCAL_MODELS_REVIEW.md) and
[pilot results](LOCAL_MODELS_PILOT.md) for the updated priorities and local setup.

**Use embeddings to shortlist codebook matches and scale evidence. Use a
BERT classifier to find and type power analyses. Reserve Qwen3.5 for tasks
that need extraction or judgement.** A user who only wants to classify power
analyses should be able to stop before generation. A user checking
completeness still needs the actual reported values, even for an obvious
a priori analysis.

The first release can make local setup easier independently of any training.
Both libraries already accept a local model. The two HTTP APIs have a separate
configuration obstacle, and the libraries currently ask Ollama for different
JSON schemas. [Local setup](#local-setup-to-document-now) covers both issues.

## What goes into the prompts today

I ran the Python and R prompt builders on the same 21 files from the
[accuracy matrix](../../parity/accuracy/matrix.toml). The files include demos,
short probes and multiple exports of the same work. This measures a repeatable
workload. It cannot estimate prevalence, accuracy or typical production usage.

The numbers count system and user strings separately with the
[Qwen3.5-2B tokenizer](https://huggingface.co/Qwen/Qwen3.5-2B/blob/15852e8c16360a2fea060d615a32b45270f8a8fc/tokenizer.json).
Each row is a separate scenario. A prompt is one distinct nonmissing input
within a call to `llm()`, before cache hits, retries or provider formatting.
The totals exclude the chat template, separately supplied structured schema,
reasoning and generated output. The fallback includes the schema because the
helper writes it into the system message.

| Scenario | Files with prompts | Prompts | System tokens | User tokens, Python / R | Total, Python / R | Largest prompt |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Power, structured attempt | 8 | 21 | 2,310 | 3,104 / 3,100 | 5,414 / 5,410 | 495 |
| Power, additional fallback if every structured attempt fails | 8 | 21 | 24,402 | 3,104 / 3,100 | 27,506 / 27,502 | 1,547 |
| Identify instruments in the paper | 18 | 18 | 5,382 | 9,452 / 9,452 | 14,834 / 14,834 | 1,716 |
| Match one synthetic column group per file to the paper | 21 | 21 | 7,812 | 18,189 / 18,189 | 26,001 / 26,001 | 3,796 |

* **Power already has a narrow filter.** Both implementations require a power
  word, a supporting cue and a number that passes the year exclusion. The
  rules left **18 of the 21 paragraphs** with type `unknown`. That count says
  nothing about how many true analyses are present. The only text difference
  was in `problems/0956797617737129.xml`. One Python paragraph retained
  “Supplemental Material” and a comma that R omitted, adding four tokens
  on both paths.
* **A failed schema can cost more than the paper text.** On the forced
  fallback the system message alone grows from 110 to 1,162 tokens per
  paragraph. The benchmark deliberately exercises that path. Its frequency
  on a real model remains unmeasured.
* **Scale evidence gets repeated.** With `extract_scales` enabled, the
  manuscript pass takes up to 30 signal sentences. The prefix pass pools
  abbreviation hits and descriptions, capped at 60 sentences per data file.
  With a six-column `Survey1`–`Survey6` preview, all 18 manuscript lists
  appeared verbatim again in their respective prefix prompts. That's 9,452
  tokens of overlapping evidence when encoded separately. The two questions
  differ, so a response cache cannot eliminate that overlap. Actual savings
  depend on what the second question still needs.

### How a large codebook reaches the call limit

A separate synthetic test isolates the fuzzy matching step after the rules.
Both implementations pair every block of 50 unlabelled columns with every
block of 50 unmatched variables that have labels. For one paper the request
count is `ceil(columns / 50) × ceil(variables / 50)`. With several papers the
gate uses the sum of their individual counts.

| Columns × variables | Requests needed | Prompts built | System + user tokens in each implementation |
| --- | ---: | ---: | ---: |
| 50 × 50 | 1 | 1 | 899 |
| 200 × 200 | 16 | 16 | 14,384 |
| 300 × 300 | 36 | 36 | 32,364 |
| 301 × 301 | 49 | 0 | 0, whole step skipped |

The names are `mood_001` and `affect001` through the given size. The last row
hits the default `codebook_max_calls = 40`. It illustrates why an evaluation
must count the columns checked alongside tokens. The per-call `llm_max_calls`
limit is separate.

## Where the models fit

| Task | Python | R | Proposed change |
| --- | --- | --- | --- |
| Find evidence and match variables | [\_codebook.py](../../src/metacheck/modules/_codebook.py) | [mod-codebook_check.R](https://github.com/scienceverse/metacheck/blob/8b124fd6/R/mod-codebook_check.R) | Rank the candidates before building prompts and applying the call gate. |
| Detect and type power analyses | [power.py](../../src/metacheck/modules/power.py) | [power.R](https://github.com/scienceverse/metacheck/blob/8b124fd6/inst/modules/power.R) | Add an optional local classifier alongside the rules. |
| Extract reported values | [\_power.py](../../src/metacheck/modules/_power.py) | [mod-power.R](https://github.com/scienceverse/metacheck/blob/8b124fd6/R/mod-power.R) | Use the same versioned structured task in each language. Keep canonicalisation and completeness in code. |

Keep selection inside each module. Generic `llm()` cannot tell whether dropping a
sentence is safe. For instance, parsing a codebook must cover every definition
in the requested blocks. Study grouping needs the relationships among files.
Neither should inherit a global top-k filter.

### 1. Rank evidence locally

First compare three ways of selecting evidence under the **same token budget**.
Use current input order as the control, then lexical matching with character
n-grams and exact abbreviations, then lexical matching combined with a small
sentence encoder. Start with
[all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)
as an English baseline. Test other languages separately before enabling it
there. Embed each distinct piece of text once per paper or repository. A
matrix of cosine similarities is sufficient at these sizes. Bypass ranking
when the evidence already fits the budget. Charge the encoder's runtime to
the comparison.

* **Scales.** Build a list of instruments and their source sentence IDs once
  per paper. For each column group, query with the prefix, available item
  wording and item count. Keep exact acronym definitions and count evidence.
  Add the best remaining sentences per group, deduplicate and restore document
  order. Search before the current sentence caps so late mentions can compete.
  Include lowercase names, unnamed measures and cited-only instruments in
  evaluation. Compare with reusing the list alone to isolate what embeddings add.
* **Variables.** Keep exact matches. For each unresolved column, retrieve a
  short list from eligible variables in the same paper and study using names,
  labels and question wording where available. Preserve item numbers,
  occasions and suffixes. Treat opaque IDs such as `Q14` without wording as
  uncertain. Group columns with overlapping shortlists into token-bounded
  prompts, and validate every returned pair against that column's own list.
  A distinct prompt per column could cost more than today's 36 calls.
  Recompute the gate on the actual batches and keep its existing skip notice.

In the first evaluation, record which evidence would have been dropped while
still running the current selection. Measure retained gold evidence and misses
per group. If retrieval fails or cannot distinguish the alternatives, use the
existing selection and limits. Never convert a budget skip into a negative
finding.

### 2. Train a BERT classifier for power

Start with the cases the existing rules call `unknown`. For example, one
fixture describes needing 67 participants for 90% power, then gives a second
calculation for a correlation. There is no explicit “a priori” label. The
direction of the calculation matters, and a single paragraph can describe
multiple analyses.

Fine-tune a paragraph encoder with one head for **presence** and a second
for **types**. Train the first on all reviewed paragraphs and the second on
positives, allowing several types per paragraph. Keep the annotated analyses
separate for extraction, even when two have the same type.
Compare [mmBERT-small](https://huggingface.co/jhu-clsp/mmBERT-small)
with a character n-gram classifier and the current rules. Include the section
heading and mark the target paragraph separately from optional neighbouring
sentences. Keep the source IDs. Split long paragraphs into overlapping windows
and merge evidence before deciding.

| Decision | User-visible outcome |
| --- | --- |
| Analysis present, one confident type | Classify as `apriori`, `sensitivity`, `posthoc` or `compromise`. Preserve the explicit rule for rare compromise analyses. |
| Present but unclear, multiple analyses or disagreement | Keep the evidence for review. Use `unknown` when a single type cannot be justified. Send to extraction if requested. |
| Confidently irrelevant | Initially log the proposed exclusion. Permit automatic exclusion only after checking recall on independently labelled papers. |
| Model unavailable or confidence too low | Keep the original rule result. Distinguish an abstention from a negative. |

In classification-only mode, keep `complete` missing and the existing yellow
review state for candidates. For completeness checks, send **all retained
positives and uncertain candidates** to the extractor. A confident type cannot
supply a missing sample size. Keep failed extractions in `power_unchecked`
and preserve the existing failure and partial-result messages.

A classifier behind today's regex can improve typing but cannot recover a
single missed paragraph. Evaluate a second, wider search on whole papers,
including sample-size calculations without the word “power”. Measure its
incremental recall and false positives before changing the candidate set.
Include negations, referrals to other sections, other studies, observed power,
electrical power and multiple analyses as explicit annotation cases.

### 3. Make local Qwen3.5 extraction reliable

**First align the requests.** In a separate smoke test, both libraries sent
a synthetic power paragraph to a loopback Ollama-compatible stub without
provider keys. Both sent `reasoning_effort="none"` and processed an incomplete
canned result as yellow. The requests differed on missing fields.

| Ollama structured request | Required keys per analysis | Type of `sample_size` |
| --- | --- | --- |
| Python [backend](../../src/metacheck/llm/_backend.py) and [schema builder](../../src/metacheck/llm/types.py) | Only `power_type` | Number if supplied |
| R [llm.R](https://github.com/scienceverse/metacheck/blob/8b124fd6/R/llm.R) via `chat_vllm` | All eight | Number or null |

For this task, adopt R's required keys with explicit nulls for missing values.
Use an object containing a `power_analyses` array with zero, one or several
entries. Keep free-text names for unfamiliar tests, metrics and software. Both
packages already canonicalise them. Add `compromise` to the new task and
both canonicalisers together. Today only the rules label it explicitly.
Test actual outgoing schemas and identical recorded replies in both languages.

For example, consider the synthetic passage “To achieve 80% power at α = .05
we needed 120 participants. We recruited 137.” It gives a positive detection
and an a priori type for the classifier. The extraction target keeps the
planned sample and leaves the unreported fields empty.

```json
{
  "power_analyses": [{
    "power_type": "apriori",
    "statistical_test": null,
    "sample_size": 120,
    "alpha_level": 0.05,
    "power": 0.8,
    "effect_size": null,
    "effect_size_metric": null,
    "software": null
  }]
}
```

Use [Qwen3.5-2B](https://huggingface.co/Qwen/Qwen3.5-2B) as the first target
and [4B](https://huggingface.co/Qwen/Qwen3.5-4B) as a quality comparison.
Measure each unmodified model first. Try a short task instruction with a
constrained JSON response. If reviewed errors persist, fine-tune the 2B model
with supervised LoRA on the exact text-only requests and reviewed answers.
Keep the tokenizer, template, inference settings and schema version together.
Use separate task identifiers when adding scale naming and variable matching.
Compare the merged model with the intended 4-bit local build before release.

Train on empty arrays, partial records, several analyses in one paragraph
and difficult number assignments. Label which evidence supports each value.
Test total versus per-group sample sizes, planned versus achieved power,
percentages, alpha and effect-size metrics separately. Keep derived arithmetic
and `complete` in the host code. Track unsupported values even when the JSON
is valid. Test a short fallback only after measuring the structured failure
rate. An unavailable server should produce a visible failure without resending
a longer prompt.

## One set of models for Python and R

* **Encoders.** Export both encoders to ONNX with a tokenizer, preprocessing
  version, labels or pooling method, calibrated thresholds and file hashes.
  Reuse [the Python concept classifier's](../../src/metacheck/datacheck/concepts.py)
  optional dependency and batched inference pattern. Let R start the same
  optional runner through `processx` over standard input and output, once per
  session. A published executable would let R users avoid managing a Python
  environment. Send batches keyed by paper and candidate ID. Return scores
  or ranked IDs. Each host owns the final reports.
* **Generation.** Keep the existing Ollama and vLLM adapters. Use the same
  model digest and task revision for comparable runs. Version the cache and
  module memoisation keys when weights, selection settings or prompts change.
  Keep embeddings in memory for the run by default. Log counts and timings
  without manuscript text or raw data values.
* **Consent and fallback.** Keep the current defaults. A local classifier
  must work with LLM calls disabled. Require an explicit model install and
  local endpoint selection. A local failure must never select a cloud provider
  from an environment key. Preserve existing source IDs, ordering, paper
  boundaries, cap notices and report semantics. Run the existing parity suite
  with models off and shared fixtures for the opt-in behaviour.

### Local setup to document now

The following library configuration targets the stock
[Ollama model](https://ollama.com/library/qwen3.5:2b). Start Ollama locally,
run `ollama pull qwen3.5:2b` once and use its default loopback address.
Python needs the `metacheck[llm]` extra and R needs `ellmer`. The examples
assume a paper already loaded as `paper`. The smoke test validated request
routing and response handling only. Model quality still needs evaluation.

```python
import metacheck as mc

mc.llm_model("ollama/qwen3.5:2b")
mc.llm_reasoning("none")
mc.llm_use(True)
result = mc.module_run(paper, "power")
```

```r
library(metacheck)
llm_model("ollama/qwen3.5:2b")
llm_reasoning("none")
llm_use(TRUE)
result <- module_run(paper, "power")
```

Replace the Groq requirement in R's `llm()` help and regenerate its manual.
List cloud credentials only in the relevant provider sections. For the APIs,
[Python startup](../../src/metacheck/api/app.py) currently checks for a Gemini
or Google key and [R Plumber](https://github.com/scienceverse/metacheck/blob/8b124fd6/inst/plumber/api.R)
checks for a Gemini key before enabling LLMs. Teach both to honour an explicitly
configured local `METACHECK_LLM_MODEL` without these keys. Test with no cloud
credentials and with an unreachable local endpoint. Keep server configuration
under operator control.

## Evaluation and rollout

1. **Freeze the test set first.** Group versions and exports by study, DOI
   and repository. Separate training, calibration and held-out evaluation.
   Include whole papers without rule hits, unmatchable columns and similar
   item names from different scales. Have two reviewers label a shared
   subset and adjudicate disagreements. Use permitted training material and
   track its provenance. Record one adjudicated row per paragraph with its
   paper ID, source spans and list of analyses. Derive the classifier labels
   and Qwen targets from the same rows. The [historical power
   validation](../../src/metacheck/resources/status/validation.json) gives
   aggregate detection counts for 128 papers. Look for the original
   annotations to reserve as an external test set. The repository's mocked
   replies are useful regression tests and should stay out of training.
2. **Measure retrieval and classification independently.** Compare shortlists
   of 3, 5 and 10 candidates per query against the full eligible set. Track
   evidence recall, correct final matches, false matches and coverage against
   prompt tokens and calls. Report power detection
   precision and recall, type macro-F1, per-type confusion, abstentions and
   false post-hoc warnings. Calibrate on held-out development data. Report
   paired confidence intervals by paper or repository. Keep exclusions off if
   the sample cannot rule out a meaningful recall loss.
3. **Evaluate extraction end to end.** On identical candidates compare stock
   2B and 4B, tuned 2B and its quantised build. Then repeat with retrieval
   enabled. Score analysis counts, field accuracy including missing values,
   unsupported values, false green reports, failures and unchecked paragraphs.
   [Run](../../scripts/llm_power_before_after.py) and
   [compare](../../scripts/llm_power_compare.py) repeated runs to check
   stability. Score multi-analysis paragraphs by matching records within
   each paragraph, since those scripts pair rows by order.
4. **Decide on deployment.** Measure cold start, warm median and p95 latency,
   peak RAM/VRAM, download size and actual input/output tokens including retries
   on a CPU laptop and a modest GPU. Prefer the smallest configuration that
   preserves coverage and quality. Keep the lexical baseline if embeddings
   add no benefit, and ship stock weights if tuning adds no benefit.

## Reproduce the measurements

I used Python source `f09bbc1ba`, R source `8b124fd6` (0.6.0.19), R 4.5.3,
ellmer 0.5.0 and tokenizers 0.23.3. The R source is newer than Pytacheck's
[parity pin](../../parity/UPSTREAM.toml). This comparison leaves the pin and
goldens untouched.

Run from the Pytacheck root with an R source tree at the revision above and
`Rscript` with `pkgload`, `jsonlite`, `ellmer` and Metacheck's dependencies.
The first command downloads only the tokenizer. The benchmark can then run
offline with dependencies installed.

```sh
curl -fsSL https://huggingface.co/Qwen/Qwen3.5-2B/resolve/15852e8c16360a2fea060d615a32b45270f8a8fc/tokenizer.json -o /tmp/qwen35-tokenizer.json
uv run --frozen --no-dev --with tokenizers==0.23.3 python benchmarks/llm_prompts.py \
    ~/dev/metacheck /tmp/qwen35-tokenizer.json
```

The [Python driver](../../benchmarks/llm_prompts.py) and
[R helper](../../benchmarks/llm_prompts.R) intercept the module prompts before
any model call. Use `--rscript` to specify a wrapper that sees the same paths.
The driver prints aggregate counts and identifies unmatched prompts by input.
The benchmark does not run inference or measure time saved.
