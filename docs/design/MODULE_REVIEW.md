# Which checks can change when table reading changes?

**22 December 2026 · Development review.** Hold the table changes for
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

These counts predate the corrections of 22 December described below. On that
day the same comparison ran on 897 other articles, mostly from psychology
journals, read by Bibr `8b811350`:

| 897 articles | Without the changes | First version | Corrected |
|---|---:|---:|---:|
| p-values read from tables | 6,848 | 6,859 | 6,859 |
| Tests built from tables | 26,380 | 26,380 | 26,380 |
| Articles in which anything changes | | 2 | 3 |

All 11 new p-values are in one article. In the other two the values stay the
same and get the names of the later panel they stand in. The changes are
rare in these articles, so they need a sample chosen for such tables.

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
values, malformed cells and panel order. A second review found five
mistakes, corrected on 22 December. Each has a test:

- Spanners such as `0.5s` above a later panel were read as p-values.
- A later panel was missed when its headings used other spaces or hyphens,
  when it combined intervals and p-values, or when a column had no spanner
  or one of its own.
- A hyphen before the slash, as in `Pre- / Adj.p`, hid the p heading.
- Of three group columns under one p heading, two with the same name could be
  read differently. Groups numbered 10 or higher were missed, and so were
  adjusted and translated headings above groups.
- Intervals with whole-number bounds, an en dash as minus sign, `≤` or a
  p-value such as `1.2e-4` were not split.

These additional observations come from review probes. They describe current
failures and limits.

- For the duplicate example above, a single output statistic gives
  `n_matched=2`. For group A with F 2.718 and adjusted p .432 and group B
  with F 1.789 and adjusted p .237, one output site with F 2.718 and p .237
  gives a partial match. Require evidence for the same analysis.
- A later panel can exchange p and F when all labels repeat. Change F to
  t in that panel and both checkers can report t values in the old slots.
  A nonbreaking space after `Adj.p` can make R report F values where Python
  correctly switches. Python does not switch for a panel with one spanner over
  the whole table, or with none. Check ambiguous layouts explicitly.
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

## Before an accuracy claim

Agree the unit and eligible comparisons,
enumerate findings from complete unseen papers, retain failures and
uncertainty, and compare paired changes by study family. Preserve the
source of each label, the exact executable versions and per-paper
differences. Human methodological review is still pending.

The [review of local models](LOCAL_MODELS_REVIEW.md#model-settings-reach-several-checks)
covers the checks that use a model.
