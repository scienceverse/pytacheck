# Review of local models for Pytacheck and Metacheck

20 December 2026 · [Proposal](LOCAL_MODELS.md) · [Runtime investigation](#what-would-help-with-908) · [Pilot results](LOCAL_MODELS_PILOT.md)

**Proceed with local setup and a live comparison of the two power schemas.**
Test retrieval first on unresolved codebook matches. Treat BERT as a way to
improve classification with generation off. Defer training and packaging
decisions until the comparisons show where a model helps.

## Independent reviews

Two models from different vendors each received the same proposal, both
benchmark scripts and a summary of the recent issues. They worked independently
from those materials. The findings below summarise their responses. The source
checks and experiments that follow are separate.

### First review

* **Challenge the order of work.** Measure which checks consume time on real
  deposits before committing to three models and a shared runtime. Separate
  classification quality from token savings. A power classifier
  still passes likely positives to the extractor for completeness checks.
* **Make the simple alternatives compete.** Group related variable names by
  stem, preserving item numbers, waves and suffixes. Compare that with lexical
  retrieval and then embeddings. A shared suffix alone cannot establish
  equivalence. Track true matches lost from shortlists and allow abstention on
  opaque IDs.
* **Limit what the benchmark claims.** The forced fallback measures the
  cost of a failure. The synthetic survey gives one prefix and no item
  wording. Neither estimates production frequency. Include real output tokens,
  retries, wall time and memory. Confirm that enough independent labels exist
  before training a model to reject paragraphs.

### Second review

* **Measure how often the cap matters.** Record the number of unlabelled
  columns and eligible variables left after rules, skipped papers and
  recovered matches. Test multiple papers, files and prefixes together.
  Check expected differences per input instead of relying on aggregate totals.
* **Define who decides the power type.** Rules, a classifier and an
  extractor can disagree. Measure each against adjudicated answers, starting
  with the unknown rate on distinct papers. Compare a wider rules search
  and a character n-gram classifier before fine-tuning BERT.
* **Run a two-by-two comparison.** Try both current schemas on stock
  Qwen3.5-2B and 4B with the same paragraphs. Requiring all fields can
  increase generated tokens. Measure missing and invented values, structured
  failures, fallback rate, tokens and latency. Decide on LoRA only after
  examining the remaining errors.

## What changed since the benchmark

The original numbers describe [Python `f09bbc1ba`](https://github.com/scienceverse/pytacheck/commit/f09bbc1ba34b5222a7502218d44e112ab0780bb3)
and [R main `8b124fd6`](https://github.com/scienceverse/metacheck/commit/8b124fd698123b001c180058d145b63adde6f173).
The relevant changes below are in R development, verified at both the
[issue retest](https://github.com/scienceverse/metacheck/tree/181d9b0d2b729fc27392ac9602cded69040b7525)
and [`163b0a4f`](https://github.com/scienceverse/metacheck/tree/163b0a4f886864dcbd4b9a28c25042f08bc6fa8e).

* [#893](https://github.com/scienceverse/metacheck/issues/893) really was
  a model bottleneck. One paper triggered 134 study-group requests in
  each of two modules. Both reviewers recommended using rules here.
  [Lakens requested this change](https://github.com/scienceverse/metacheck/issues/893#issuecomment-7845681326)
  and [R development already disables](https://github.com/scienceverse/metacheck/blob/181d9b0d/R/data-study-grouping.R#L324-L343)
  model-based study grouping, file typing and column concepts.
  [#895](https://github.com/scienceverse/metacheck/pull/895) also introduced
  per-module LLM control. Check Python compatibility before importing this
  behaviour, including its separate offline concept classifier.
* **The 9,452-token overlap is historical for R development.** Its
  [scale discovery switch](https://github.com/scienceverse/metacheck/blob/181d9b0d/R/mod-codebook_check.R#L1600-L1621)
  disables both measured passes even when an LLM is enabled. The original
  [benchmark assertions](../../benchmarks/llm_prompts.py) expect those passes
  to run. Use the specified R revision to reproduce the table. A new baseline
  should assert zero discovery calls on development and measure
  [naming the scales found by rules](https://github.com/scienceverse/metacheck/blob/181d9b0d/R/scale-names.R#L618-L637),
  which can still send up to 80 sentences per file. The original benchmark
  did not measure this step.
* **The synthetic 301 × 301 skip still matters for LLM-enabled matching.**
  R development retains the [batch product and gate](https://github.com/scienceverse/metacheck/blob/181d9b0d/R/mod-codebook_check.R#L3077-L3099).
  This is a useful stress test. It gives no estimate of how many real
  deposits hit the gate. Bound working memory by scoring candidates in
  blocks. A hypothetical 49,000 × 49,000 float32 matrix alone takes 9.6 GB.
  The reported wide tables give no evidence of an equally wide codebook.

## What would help with #908

**The proposed models would not address the reported timeout.**
[Lakens's report](https://github.com/scienceverse/metacheck/issues/908)
covers a 1,843-article run with `llm_use(FALSE)`. Seven of the eleven
listed timeouts stopped in `codebook_check`. [The settings](https://github.com/scienceverse/metacheck/blob/181d9b0d/inst/modules/codebook_check.R#L129-L147)
kept scale extraction on. Hiding the scale report still leaves the work of
finding and scoring groups.

On the clearest deposit, Lakens [reported about nine minutes](https://github.com/scienceverse/metacheck/issues/908#issuecomment-7882891673)
in `codebook_check` on 0.6.1.1, down from more than 95 minutes. The entire
retest took 25 minutes. [Commit `ddf0acb1`](https://github.com/scienceverse/metacheck/commit/ddf0acb13411523aa47cd162a2973af2c3577001)
combined script deduplication, reuse of parsed statements, a code-name index
and changes to file budgets. The retest cannot apportion the improvement
among them. Python still [searches code text for each candidate column](../../src/metacheck/datacheck/scale_candidates.py#L845-L855).
Profile that loop and repeated script parsing on a representative deposit
before porting the optimisations.

Index construction has a cost. In an isolated R 4.5.0 test of
`.scale_candidate_properties()`, the old and new helpers took 78 and 254 ms
for one table, then 767 and 746 ms for ten tables sharing the new index.
These are medians of five warm runs using 50 groups of ten columns per table,
half the names present at the end of 32,000 repeated lines of synthetic code,
with no data preview. The full deposit also involves parsing and duplicate
files, which this test excludes.

### A smaller opportunity when the model is off

R [searches the paper and builds a prompt](https://github.com/scienceverse/metacheck/blob/181d9b0d/R/mod-codebook_check.R#L1823-L1885)
for every file with prefix groups before testing whether it may send the
prompt. Python [checks first](../../src/metacheck/modules/_codebook.py#L2150-L2164).
Keep group construction unconditional and move only the prompt preparation
inside R's existing check.

| Isolated prefix helper, model off | Groups returned | Manuscript searches | Model requests |
| --- | ---: | ---: | ---: |
| R `dfa4a29`, original issue revision | 41 | 82 | 0 |
| R `181d9b0d`, retest revision | 41 | 82 | 0 |
| R retest with prompt preparation moved inside the check, temporary experiment | 41 | 0 | 0 |
| Python `f09bbc1ba` | 41 | 0 | 0 |

This counted calls on 41 synthetic previews with one `Survey1`–`Survey6`
group each. The isolated R test supplied the groups and dictionary, omitted
the unused schema construction and counted calls to a stand-in for
`text_search`. The two R retest outputs were identical including attributes.
The Python test used the real grouping helper. These are counts of avoidable
work. I did not profile the original deposit, so the time saved there is
unknown.

### Remaining timeouts

Lakens's follow-ups concern `data_check` on [large files in OSF add-on storage](https://github.com/scienceverse/metacheck/issues/908#issuecomment-7884613655)
and [two tables with about 49,000 columns each](https://github.com/scienceverse/metacheck/issues/908#issuecomment-7885365514).
R checks its [read budget between files](https://github.com/scienceverse/metacheck/blob/181d9b0d/inst/modules/data_check.R#L1174-L1190).
A single expensive file can overrun it. Trace listed and transferred bytes,
format detection, reading and column processing separately. Test a bounded
preview for very wide inputs and mark incomplete results explicitly.
The precise causes remain unconfirmed.

## Recommended sequence

1. **Separate the two workloads.** Run the same cached deposits with models
   off and with selected checks enabled. Record time, file and column counts,
   skipped work, actual requests, retries and token usage by stage.
2. **Make local use straightforward.** Remove the Groq prerequisite from the
   R help, support explicit local endpoints in both APIs without cloud keys
   and test unreachable endpoints. Run the schema comparison above.
3. **Try the least expensive approach first.** Compare deterministic and
   lexical matches with bounded embedding retrieval at equal coverage. Measure
   naming separately from discovery. For power, keep the classifier advisory
   during evaluation. In extraction mode preserve each extracted analysis and
   flag disagreements for review. In classification-only mode keep completeness
   unknown. Ship a classifier or tune Qwen only for demonstrated quality or
   runtime gains.
