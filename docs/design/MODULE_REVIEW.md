# Which checks can change when a table or model changes?

**21 December 2026 · Development review.** Hold the table changes for
correction and a new evaluation. The most consequential counterexample
takes just two cells. When a paper reports both `p = .237` and
`Adj.p = .237`, one output value labelled only `p` can satisfy both.
The matcher reports a full match. An agreement between Python and R on
this example would repeat the error.

## What reaches the user

| Path | Consequence of the pending changes | What to check |
|---|---|---|
| [Table p-values](../../src/metacheck/text/extract.py) → [all_p_values](../../src/metacheck/modules/all_p_values.py) | A new header can turn a bare number into a reported p-value. `place=table_cell` and the caption's `text_id` identify its context. The generated text can lose the adjustment and the exact cell address. | Count each printed cell once. Preserve distinct cells with identical numbers. Check spans, continuations and the printed adjustment. |
| [stat_p_exact](../../src/metacheck/modules/stat_p_exact.py) | A name supplied only in the heading can disappear from `p_name`. A named correction in prose can therefore take a different path from the same correction in a table. | Compare imprecise, zero and impossible flags separately. Include negative values, inequalities, keys and notes. |
| [stat_p_nonsig](../../src/metacheck/modules/stat_p_nonsig.py) | A single extra row can cause a yellow result. The screen retains some inconclusive bounds, including `p < .10` and `p > .01`. | Distinguish the fixed .05 screen from the authors’ decision rule. A caption alone cannot demonstrate misinterpretation. |
| [Table typing](../../src/metacheck/statout/match_table.py) → [reported-output matching](../../src/metacheck/statout/match_reported.py) → [reproducibility_check](../../src/metacheck/modules/_reproducibility.py) | The matcher keeps the printed p heading in `name`, assigns family `p` and usually pools a row as one test. Combined cells can add two confidence limits and one p-value. | Check adjustment, analysis and group identity before credit. Test partial and full matches with one-to-one evidence. |
| [Data source](../../src/metacheck/modules/_data_source.py) → [ethics_check](../../src/metacheck/modules/ethics_check.py) | The presence of p-values from a previous `stat_p_exact` run, or direct extraction, helps classify the data source. | Compare the classification, whether approval is expected and the final indicator, alone and after `stat_p_exact`. |
| [power](../../src/metacheck/modules/_power.py) | Its rules and schemas are unchanged. Server configuration and failed structured calls can change which paragraphs get answers, fallback or no assessment. | Separate identification, analysis type, field accuracy, invented values, unchecked passages and completeness. |

## Development replay

The diagnostic held Bibr dev `68a1c9e9` fixed, disabled generation and
used separate Python packages built from `a7af212e`. Only the two table
files were patched. A separate run on this workspace’s
base `f09bbc1ba` and its pending Python source reproduced the corresponding
base and current measurement files byte for byte, including the 26
synthetic cases. This comparison covers only the measured outputs. The 51 papers comprise 20 pilot, 12 further,
16 stratified and three deliberately targeted papers. Both inputs
describe the same papers. The sums below measure software behavior and
carry no population weights or independently adjudicated labels.

| Python output over 51 papers | Bibr base → first patch → current | Publisher XML base → first patch → current |
|---|---:|---:|
| Table rows in each of `all_p_values` and `stat_p_exact` | 492 → 556 → 616 | 523 → 612 → 672 |
| Table rows retained by `stat_p_nonsig` | 216 → 248 → 302 | 214 → 251 → 305 |
| Papers with a yellow `stat_p_nonsig` result, all locations | 28 → 29 → 29 | 29 → 30 → 30 |
| Candidate tests built from tables for matching | 970 → 988 → 998 | 880 → 898 → 908 |

The first patch recognised shared p headings, `valor p` and variants of
`p-value`. The current patch added adjusted headings, combined interval
cells and repeated panels. All 60 extra p rows in the second step came
from one previously inspected paper. Of these, 54 passed the
nonsignificance screen. The 19 later papers added no such rows in that step.
No Python precision, zero or impossible flag changed. The measured
ethics outcomes were stable in both run orders. The matching counts
describe candidate tests. We did not reproduce the papers’ analyses.

**Why count every p-value?** In one of the 16 stratified papers an
assistant counted 15 printed p entries in one table. Its XML has 15
p cells spanning two rows each. Both checkers emitted 30 entries from XML
and 20 from Bibr. Every value was below .05. A study limited to
`stat_p_nonsig` would miss this overcount. Deduplicating on the number
would lose genuine repeated values elsewhere.

## Run the two-cell example

Use the installed package in a fresh Python process.

```python
import metacheck as mc
import pandas as pd
from metacheck.statout.match_reported import match_reported_output
from metacheck.utils import local_options

p = mc.test_paper(["Results.", "Table 2. Comparisons."])
p.info["schema_version"] = "13.0"
grid = [["Outcome", "p", "Adj.p"], ["Result", ".237", ".237"]]
p.table = pd.DataFrame(dict(table_id=[2], section_id=[1], text_id=[2],
                            header_rows=[1], html=[None], caption=["Comparisons"],
                            contents=[grid]))
out = pd.DataFrame([["a", "p", "0.237"]],
                   columns=["test_id", "statistic", "value"], dtype="string")
with local_options({"metacheck.llm.use": False}):
    m = match_reported_output(p, out, include_tables=True)
print(m[["reported", "n_matched", "confidence"]])
```

The base reports one component. The proposed version reports two, with
`confidence="full"` in both versions. One generic output cannot establish
both the raw and adjusted result.

## Cases to settle before release

The [current tests](../../tests/bibr12/test_table_p_headers.py) exercise
raw and folded headings, translated and adjusted labels, duplicate
values, malformed cells and panel order. These additional observations
come from review probes. They describe current failures and limits.

- For the duplicate example above, a single output statistic gives
  `n_matched=2`. For group A with F 2.718 and adjusted p .432 and group B
  with F 1.789 and adjusted p .237, one output site with F 2.718 and p .237
  gives a partial match. Require evidence for the same analysis.
- A later panel can exchange p and F when all labels repeat. Change F to
  t in that panel and both checkers can report t values in the old slots.
  A nonbreaking space after `Adj.p` can make R report F values where Python
  correctly switches. Reordered pairs of combined CI and p columns can be
  missed. Check ambiguous layouts explicitly.
- In a raw grid with two header rows and one data row, an HTML footer
  absent from the grid can make both readers infer one header row. Both
  then miss the p column. This behavior predates the Python patch.
- In a synthetic paper with just a results heading and table caption,
  adding a detectable `Adj.p` cell moved the ethics indicator from
  `na` to yellow. Look for such transitions in a broader evaluation.

Two further examples predate the proposed changes. Both engines can read
`η² p = .06` in a table cell as a p-value. That string could be a damaged
rendering of partial eta squared. With two blank numeric headings and a
caption naming correlations, R builds a test with two correlations and
Python builds none. Include these controls when assessing broader changes.

## What changed in report comparisons

Python's report tests use text captured from a pinned R release.
That release still described tables as out of scope. The 12 affected
reports compare the new descriptions with those older paragraphs via the
existing [U275 prose substitutions](../../parity/divergences/prose.yaml)
and [combined report](../../parity/divergences/report.yaml). The comparison
replaces only the specified wording, including the module-specific caveat.
The original reference files, numerical expectations, comparison logic,
case list and classifications of known differences are unchanged.
A pass establishes that the report differs as documented. It cannot
establish the validity of the p-value screen.

## Model settings reach several checks

[API configuration](../ENVIRONMENT.md#self-hosted-models) affects all
model-enabled checks. Trace calls from power, file and concept
classification, repository and study grouping, codebook matching and
scale naming, Psych-DS metadata and reproducibility workflows under the
chosen options. A module can call a shared helper or consume a previous
module's answer. Test each enabled path separately.

- [The backend](../../src/metacheck/llm/_backend.py) rejects a local
  structured response ending in `length`, even when the JSON parses.
  Ordinary malformed JSON with a normal stop can retry. Free text can
  return a partial answer. The [transport tests](../../tests/llm/test_backend.py)
  cover the three local providers.
- A single request at this layer does not bound the module's requests.
  In a mock [batch classification](../../src/metacheck/datacheck/files.py)
  an implicit cap of 4,096 led to a second request at 16,384. An explicit
  cap of 512 left the one item unanswered. The helper detects
  `max_tokens` in the error message. Also test split batches and power
  fallback when changing this message.
- Treat the [local pilot](LOCAL_MODELS_PILOT.md) as an engineering
  comparison. Reconcile refusals, truncation, incomplete batches, retries
  and fallbacks with the actual requests. Separate cache directories by
  endpoint and build. A provider and model name can identify different
  weights over time.
- The [architecture](LOCAL_MODELS.md) proposes retrieval, an encoder and
  Qwen tuning. All remain experimental. The [timeout investigation](LOCAL_MODELS_REVIEW.md#what-would-help-with-908)
  covers a model-off run. Only R changed its prefix prompt preparation.
  No measured speedup on that deposit follows from these changes.

Before an accuracy claim, agree the unit and eligible comparisons,
enumerate findings from complete unseen papers, retain failures and
uncertainty, and compare paired changes by study family. Preserve the
source of each label, the exact executable versions and per-paper
differences. Human methodological review is still pending.
