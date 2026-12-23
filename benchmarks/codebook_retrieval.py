"""Offline shortlist experiment on a synthetic, regularly numbered survey.

Measure how many gold pairs survive selection, before any model decides a
match. All calls to the existing prompt builder are intercepted locally.
"""

from __future__ import annotations

import argparse
import time
from itertools import product
from pathlib import Path
from unittest.mock import patch

import numpy as np
import onnxruntime as ort
import pandas as pd
from tokenizers import Tokenizer

from metacheck.modules import _codebook as cb
from metacheck.utils import local_options

# Independent stems, each with two waves of ten items. This exercise assumes
# aligned numbering, and no wording or label available on the data side.
ALIASES = {
    "angry": "anger",
    "anxious": "anxiety",
    "belonging": "social_connection",
    "confidence": "self_assurance",
    "exhaustion": "fatigue",
    "happy": "happiness",
    "income": "earnings",
    "lonely": "loneliness",
    "memory": "recall",
    "motivation": "drive",
    "pain": "discomfort",
    "sadness": "sorrow",
    "sleep": "rest",
    "stress": "tension",
    "worry": "concern",
}


def lexical(stems: list[str]) -> np.ndarray:
    grams = []
    for stem in stems:
        s = f" {stem} "
        grams.append({s[i : i + 3] for i in range(len(s) - 2)})
    return np.array([[len(a & b) / np.sqrt(len(a) * len(b)) for b in grams] for a in grams])


def embeddings(stems: list[str], model: Path, tokenizer: Path) -> np.ndarray:
    encoder = Tokenizer.from_file(str(tokenizer))
    encoder.enable_padding()
    tokens = encoder.encode_batch(stems)
    ids = np.array([t.ids for t in tokens], dtype=np.int64)
    mask = np.array([t.attention_mask for t in tokens], dtype=np.int64)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
    states = session.run(
        None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
    )[0]
    vectors = (states * mask[:, :, None]).sum(axis=1)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors @ vectors.T


def cost(cols: list[str], variables: list[str], tokenizer: Tokenizer) -> tuple[int, int]:
    """Count the real matcher prompts for a single paper with no exact matches."""
    labels = pd.DataFrame(
        {
            "paper_id": "p",
            "column_name": cols,
            "label_status": "unlabelled",
            "codebook_variable": None,
        }
    )
    book = pd.DataFrame({"paper_id": "p", "codebook_variable": variables, "label": "Item"})
    prompts = []

    def capture(*, text, system_prompt, text_col, **kwargs):
        prompts.append((system_prompt, text[text_col][0]))

    with patch.object(cb, "_llm", capture), local_options({"metacheck.llm.workers": 1}):
        result = cb.codebook_match_llm(labels, None, book)
    if result["gates"] or not prompts:
        raise RuntimeError("The matcher skipped a batch")
    return len(prompts), sum(
        len(tokenizer.encode(s, add_special_tokens=False).ids) for pair in prompts for s in pair
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qwen_tokenizer", type=Path)
    parser.add_argument("minilm_model", type=Path)
    parser.add_argument("minilm_tokenizer", type=Path)
    args = parser.parse_args()
    qwen = Tokenizer.from_file(str(args.qwen_tokenizer))
    qwen.no_truncation()
    qwen.no_padding()
    queries = sorted(ALIASES)
    targets = sorted(ALIASES.values())
    stems = [x.replace("_", " ") for x in queries + targets]
    blocks = [f"_w{w}_{i:02}" for w, i in product((1, 2), range(1, 11))]
    full = cost(
        [q + b for b in blocks for q in queries], [t + b for b in blocks for t in targets], qwen
    )
    print("Cartesian requests, tokens:", *full)
    start = time.perf_counter()
    char = lexical(stems)
    mid = time.perf_counter()
    dense = embeddings(stems, args.minilm_model, args.minilm_tokenizer)
    print(
        "Scoring ms (trigrams, encoder including load):",
        round((mid - start) * 1000, 1),
        round((time.perf_counter() - mid) * 1000, 1),
    )
    print("method k retained_stems requests tokens")
    n = len(queries)
    for name, scores, sizes in [
        ("number", char, [n]),
        ("trigram", char, [3, 5, 10]),
        ("hybrid", (char + dense) / 2, [3, 5, 10]),
    ]:
        order = np.argsort(-scores[:n, n:], axis=1, kind="stable")
        for k in sizes:
            # Pool candidates for one wave and item. Only a pair on that
            # column's own shortlist counts, even if another retrieves it.
            choices = [[targets[i] for i in row[:k]] for row in order]
            kept = sum(ALIASES[q] in hits for q, hits in zip(queries, choices, strict=True))
            pool = sorted({t for hits in choices for t in hits})
            batches = [cost([q + b for q in queries], [t + b for t in pool], qwen) for b in blocks]
            print(name, k, kept, sum(x[0] for x in batches), sum(x[1] for x in batches))


if __name__ == "__main__":
    main()
