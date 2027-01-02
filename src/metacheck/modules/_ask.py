"""Ask a language model the same questions about many pieces of text (used by several modules)."""

from __future__ import annotations

from typing import Any, NamedTuple

import pandas as pd

from metacheck._values import is_true

__all__ = ["Answers", "ask_fields"]


class Answers(NamedTuple):
    """The answers of the model: one row per question, with a column for every field."""

    table: pd.DataFrame
    model: str
    #: whether the provider gave structured output, and not JSON in the text of the answer
    structured: bool


def _all_failed(result: pd.DataFrame | None, n: int) -> bool:
    """Whether no question got an answer: a failed call is marked ``.error`` or ``error``."""
    if result is None or len(result) != n:
        return True
    return any(
        col in result and all(is_true(v) for v in result[col].tolist())
        for col in (".error", "error")
    )


def ask_fields(
    questions: pd.DataFrame,
    system_prompt: str,
    type: Any,
    seed: Any,
    phase: str | None = None,
) -> Answers | None:
    """Ask the model for the fields of *type* about each text in ``questions["input"]``.

    Structured output first, and JSON that the prompt asks for when the provider rejects it. A
    field that no answer gives is a column of missing values. ``None`` when no question got an
    answer.
    """
    from metacheck.llm import llm, llm_model
    from metacheck.text.json_expand import json_expand

    fields = list(type["properties"])

    def ask(prompt: str, type: Any = None) -> pd.DataFrame | None:
        try:
            result: pd.DataFrame = llm(
                text=questions,
                system_prompt=prompt,
                type=type,
                text_col="input",
                model=llm_model(),
                params={"seed": seed},
                phase=phase,
            )
        except Exception:
            return None
        return result

    result = ask(system_prompt, type)
    structured = not _all_failed(result, len(questions))
    if not structured:
        keys = ", ".join(f'"{field}"' for field in fields)
        result = ask(
            f"{system_prompt}\n\nReturn a JSON object with the keys {keys}, bracketed by ```json "
            "and ```."
        )
        if _all_failed(result, len(questions)):
            return None
    assert result is not None
    model = (result.attrs.get("llm") or {}).get("model") or llm_model()
    if not structured:
        result = json_expand(result)
        if len(result) != len(questions):
            return None
    result = result.copy()
    for field in fields:
        if field not in result:
            result[field] = pd.NA
    return Answers(result, model, structured)
