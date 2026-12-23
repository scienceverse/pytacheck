"""Run the power extractor against one local llama-server, alternating both schemas.

Print one JSON line per passage and schema. No paper text or generated text is
logged. See docs/design/LOCAL_MODELS_PILOT.md for the server and model settings.
"""

from __future__ import annotations

import argparse
import json
import time
import tomllib
import warnings
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
import openai
import pandas as pd
from scipy.optimize import linear_sum_assignment

import metacheck as mc
from metacheck.llm import _backend
from metacheck.modules._power import LLM_COLS, _power_llm_extract
from metacheck.utils import local_options

# Hand-written checks of the extraction contract. Missing fields are intentionally
# absent. These are smoke tests, not annotations for the manuscript sample.
PROBES = {
    "planned": (
        "To achieve 80% power at α = .05 we needed 120 participants. We recruited 137.",
        [{"power_type": "apriori", "sample_size": 120, "alpha_level": 0.05, "power": 0.8}],
    ),
    "negation": ("We recruited 32 volunteers. No power analysis was run.", []),
    "referral": ("The power analysis for Study 2 is reported in the appendix.", []),
    "per-group": (
        "Our a priori power analysis in G*Power for an independent samples t-test "
        "required 64 people in each of two groups for 80% power to detect "
        "Cohen's d = 0.50 at alpha = .05.",
        [
            {
                "power_type": "apriori",
                "statistical_test": "unpaired t-test",
                "sample_size": 128,
                "alpha_level": 0.05,
                "power": 0.8,
                "effect_size": 0.5,
                "effect_size_metric": "Cohen's d",
                "software": "G*Power",
            }
        ],
    ),
    "sensitivity": (
        "A sensitivity power analysis with N = 200 indicated 90% power to detect Cohen's d = 0.42.",
        [
            {
                "power_type": "sensitivity",
                "sample_size": 200,
                "power": 0.9,
                "effect_size": 0.42,
                "effect_size_metric": "Cohen's d",
            }
        ],
    ),
    "observed": (
        "Post hoc power calculated from the observed Cohen's d = 0.31 was 43%.",
        [
            {
                "power_type": "posthoc",
                "power": 0.43,
                "effect_size": 0.31,
                "effect_size_metric": "Cohen's d",
            }
        ],
    ),
    "two": (
        "Our a priori power analysis required 70 people for 80% power in Study 1. "
        "For Study 2, a separate a priori power analysis required 150 people for 95% power.",
        [
            {"power_type": "apriori", "sample_size": 70, "power": 0.8},
            {"power_type": "apriori", "sample_size": 150, "power": 0.95},
        ],
    ),
    "unrelated": ("The power supply provided 90% of the energy.", []),
}


def score(expected: list[dict], actual: list[dict]) -> dict:
    """Match analyses within a paragraph, ignoring order and padding missing rows."""
    size = max(len(expected), len(actual))
    left = expected + [{}] * (size - len(expected))
    right = actual + [{}] * (size - len(actual))
    counts = {
        "missing": 0,
        "unsupported": 0,
        "wrong": 0,
        "extra": max(0, len(actual) - len(expected)),
        "missed": max(0, len(expected) - len(actual)),
    }
    if size:
        costs = [[sum(a.get(k) != b.get(k) for k in LLM_COLS) for b in right] for a in left]
        for i, j in zip(*linear_sum_assignment(costs), strict=True):
            for key in LLM_COLS:
                want, got = left[i].get(key), right[j].get(key)
                if want != got:
                    counts[
                        "missing" if got is None else "unsupported" if want is None else "wrong"
                    ] += 1
    return counts


def passages(root: Path) -> dict[str, str]:
    matrix = Path(__file__).resolve().parents[1] / "parity/accuracy/matrix.toml"
    inputs = tomllib.loads(matrix.read_text())["papers"]["inputs"]
    cases = {}
    with local_options({"metacheck.llm.use": False}):
        for path in inputs:
            name = path.removeprefix("upstream/metacheck/")
            table = mc.module_run(mc.read(root / name), "power").table
            if len(table):
                for i, text in enumerate(table.text.dropna().unique()):
                    cases[f"{name}#{i}"] = text
    if len(cases) != 21:
        raise ValueError(f"Expected 21 manuscript passages, found {len(cases)}")
    return cases | {key: pair[0] for key, pair in PROBES.items()}


def run(
    client: openai.OpenAI, name: str, text: str, dialect: str, *, legacy_retries: bool = False
) -> dict:
    # Change only the schema. Keep the module's actual retry, fallback,
    # canonicalisation and completeness logic on both paths.
    spec = replace(_backend._PROVIDERS["ollama"], schema=dialect)
    calls = []
    original = client.chat.completions.create

    def measured(**kwargs):
        calls.append(None)
        reply = original(**kwargs)
        calls[-1] = reply
        # Older Python clients ignored an explicit length stop and tried to
        # parse the partial JSON. Keep the actual reply for token accounting.
        if (
            legacy_retries
            and kwargs.get("response_format")
            and reply.choices[0].finish_reason == "length"
        ):
            choice = reply.choices[0].model_copy(update={"finish_reason": "stop"})
            return reply.model_copy(update={"choices": [choice]})
        return reply

    with (
        warnings.catch_warnings(),
        patch.dict(_backend._PROVIDERS, ollama=spec),
        patch.object(_backend, "_openai_client", return_value=client),
        patch.object(client.chat.completions, "create", measured),
    ):
        # Module warnings can include excerpts of malformed generations.
        warnings.simplefilter("ignore", UserWarning)
        start = time.perf_counter()
        out = _power_llm_extract(pd.DataFrame({"text": [text], "paper_id": [name]}), 8675309)
        elapsed = time.perf_counter() - start
    if not calls or any(c is None or c.usage is None for c in calls):
        raise RuntimeError(f"No token usage returned for {name}")
    table = out["table"]
    result = {
        "model": mc.llm_model(),
        "max_tokens": mc.llm_max_tokens(),
        "legacy_retries": legacy_retries,
        "case": name,
        "schema": dialect,
        "calls": len(calls),
        "retries": len(calls) - 1 - int(not out["structured"]),
        "truncated": sum(c.choices[0].finish_reason == "length" for c in calls),
        "first_input": calls[0].usage.prompt_tokens,
        "first_output": calls[0].usage.completion_tokens,
        "fallback": not out["structured"],
        "failed": out["failed"],
        "input": sum(c.usage.prompt_tokens for c in calls),
        "output": sum(c.usage.completion_tokens for c in calls),
        "seconds": round(elapsed, 3),
        "analyses": len(table),
        "complete": int(table.complete.sum()),
    }
    if name in PROBES and not out["failed"]:
        actual = json.loads(table[list(LLM_COLS)].to_json(orient="records"))
        result["errors"] = score(PROBES[name][1], actual)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metacheck", type=Path)
    parser.add_argument("model", choices=["qwen3.5:2b", "qwen3.5:4b"])
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--max-tokens", type=int, default=512, help="Output cap per request")
    parser.add_argument("--case", help="Run a single case ID from a previous run")
    parser.add_argument(
        "--legacy-retries", action="store_true", help="Ignore structured length stops"
    )
    args = parser.parse_args()
    cases = passages(args.metacheck)
    if args.case and args.case not in cases:
        parser.error("Unknown case ID")
    opts = {
        "metacheck.llm.use": True,
        "metacheck.llm.model": "ollama/" + args.model,
        "metacheck.llm.cache": False,
        "metacheck.llm_reasoning": "none",
        "metacheck.llm.workers": 1,
        "metacheck.llm_max_tokens": args.max_tokens,
    }
    with (
        local_options(opts),
        openai.OpenAI(
            base_url=f"http://127.0.0.1:{args.port}/v1",
            api_key="none",
            max_retries=0,
            http_client=httpx.Client(trust_env=False, follow_redirects=False),
        ) as client,
    ):
        if args.model not in {m.id for m in client.models.list()}:
            raise ValueError("Check the server's model alias")
        run(client, "warmup", "No power analysis was conducted.", "ollama")
        schemas = ("ollama", "openai")
        for i, (name, text) in enumerate(cases.items()):
            if args.case and args.case != name:
                continue
            for dialect in schemas[::-1] if i % 2 else schemas:
                result = run(client, name, text, dialect, legacy_retries=args.legacy_retries)
                print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
