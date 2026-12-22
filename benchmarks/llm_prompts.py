"""Count prompts built by the Python and R helpers without making model calls.

See docs/design/LOCAL_MODELS.md for the fixtures, tokenizer and interpretation.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tomllib
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from tokenizers import Tokenizer

import metacheck as mc
from metacheck.datacheck import scale_names
from metacheck.modules import _codebook as cb
from metacheck.modules._power import _power_llm_extract
from metacheck.utils import local_options

ROOT = Path(__file__).resolve().parents[1]
SIZES = (50, 200, 300, 301)


def python_prompts(root: Path, inputs: list[str]) -> dict:
    calls = []

    def capture(*, text, system_prompt, text_col, type=None, **kwargs):
        stage = "fallback" if type is None else task
        calls.extend(
            [stage, source, system_prompt, user] for user in text[text_col].dropna().unique()
        )
        # Measure the additional fallback prompt separately from the first attempt.
        if type is None:
            return text.assign(answer='[{"power_type":"none"}]')
        return None

    unknown = 0
    preview = pd.DataFrame({f"Survey{i}": range(1, 11) for i in range(1, 7)})
    with (
        local_options({"metacheck.llm.use": False, "metacheck.llm.workers": 1}),
        patch("metacheck.llm.llm", capture),
        patch.object(cb, "_llm", capture),
        patch.object(cb, "_llm_use", return_value=True),
        patch.object(scale_names, "_llm", capture),
        patch.object(scale_names, "_llm_use", return_value=True),
    ):
        for source in inputs:
            paper = mc.read(root / source)
            candidates = mc.module_run(paper, "power").table
            if len(candidates):
                unknown += int((candidates["power_type"] == "unknown").sum())
                task = "power"
                _power_llm_extract(candidates, 8675309)
            task = "scales"
            cb._identify_scales_text_llm(paper)
            task = "prefix"
            groups = cb._identify_scales_prefix_llm({"survey.csv": preview}, None, paper)
            task = "naming"
            scale_names._scale_names_llm(groups, None, None, paper)

        for n in SIZES:
            task = source = f"match-{n}"
            columns = pd.DataFrame(
                {
                    "paper_id": "p",
                    "column_name": [f"mood_{i:03d}" for i in range(1, n + 1)],
                    "label_status": "unlabelled",
                    "codebook_variable": None,
                }
            )
            variables = pd.DataFrame(
                {
                    "paper_id": "p",
                    "codebook_variable": [f"affect{i:03d}" for i in range(1, n + 1)],
                    "label": "Affect",
                }
            )
            result = cb.codebook_match_llm(columns, None, variables)
            assert bool(result["gates"]) == (n == 301)
    return {"unknown": unknown, "calls": calls}


def report(data: dict, tokenizer: Tokenizer, n_inputs: int, *, discovery: bool = True) -> None:
    def count(text: str) -> int:
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    calls = data["calls"]
    counts = Counter(row[0] for row in calls)
    # These helpers can catch exceptions and return an empty result. Detect
    # lost interception or a changed gate instead of reporting spurious zeros.
    assert counts["power"] == counts["fallback"] > 0
    if discovery:
        assert counts["scales"] > 0 and counts["prefix"] == n_inputs
    else:
        assert counts["scales"] == counts["prefix"] == 0
    assert counts["naming"] == n_inputs
    assert [counts[f"match-{n}"] for n in SIZES] == [1, 16, 36, 0]
    print("Regex power candidates of unknown type:", data["unknown"])
    print("stage     inputs  prompts    system     user    total  largest")
    for task in ("power", "fallback", "scales", "prefix", "naming", *(f"match-{n}" for n in SIZES)):
        rows = [r for r in calls if r[0] == task]
        sources = {r[1] for r in rows}
        system = [count(r[2]) for r in rows]
        user = [count(r[3]) for r in rows]
        total = [a + b for a, b in zip(system, user, strict=True)]
        print(
            f"{task:9} {len(sources):6} {len(rows):8} {sum(system):9} {sum(user):8}"
            f" {sum(total):8} {max(total, default=0):8}"
        )
    prefixes = {source: text for stage, source, _, text in calls if stage == "prefix"}
    repeated = [
        text for stage, source, _, text in calls if stage == "scales" and text in prefixes[source]
    ]
    print("Scale lists repeated in the same input's prefix prompt:", len(repeated))
    print("Tokens in those lists encoded separately:", sum(map(count, repeated)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metacheck", type=Path, help="R source tree including test fixtures")
    parser.add_argument("tokenizer", type=Path, help="local Qwen tokenizer.json")
    parser.add_argument("--rscript", default="Rscript", help="Rscript or a wrapper")
    parser.add_argument(
        "--r-no-discovery", action="store_true", help="Expect R's scale discovery switch to be off"
    )
    args = parser.parse_args()
    root = args.metacheck.resolve()
    tokenizer = Tokenizer.from_file(str(args.tokenizer))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    matrix = tomllib.loads((ROOT / "parity/accuracy/matrix.toml").read_text(encoding="utf-8"))
    inputs = [p.removeprefix("upstream/metacheck/") for p in matrix["papers"]["inputs"]]
    py = python_prompts(root, inputs)
    print(f"Python, {len(inputs)} inputs")
    report(py, tokenizer, len(inputs), discovery=cb._scale_llm_find())
    script = Path(__file__).resolve().with_suffix(".R")
    r = json.loads(subprocess.check_output([args.rscript, "--vanilla", script, root, *inputs]))
    print(f"R, {len(inputs)} inputs")
    report(r, tokenizer, len(inputs), discovery=not args.r_no_discovery)
    # Compare exact inputs without printing manuscript text.
    for language, a, b in (("Python", py, r), ("R", r, py)):
        diff = Counter(map(tuple, a["calls"])) - Counter(map(tuple, b["calls"]))
        print(f"Unpaired {language} prompts by stage and input:")
        print(dict(Counter(row[:2] for row in diff.elements())))


if __name__ == "__main__":
    main()
