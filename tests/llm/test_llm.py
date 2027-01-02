"""Port of metacheck's tests/testthat/test-llm.R (plus pytacheck-specific checks)."""

from __future__ import annotations

import warnings
from pathlib import Path

import pandas as pd
import pytest

import metacheck.llm as L
from metacheck.llm import _backend, core
from metacheck.llm._backend import LLMError
from metacheck.llm.types import limit_strings
from metacheck.utils import get_option, local_options, options
from tests.httpmock import replay
from tests.llm.support import MOCKS, Asked, FakeChat

# ---------------------------------------------------------------------------
# argument checking (no network)
# ---------------------------------------------------------------------------


def test_llm_argument_errors(llm_on: Path) -> None:
    assert callable(L.llm)
    with pytest.raises(TypeError):
        L.llm()  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        L.llm("hi")  # type: ignore[call-arg]
    L.llm_use(False)
    with pytest.raises(RuntimeError, match=r"llm_use\(TRUE\)"):
        L.llm("hi", "repeat this", model="groq")


def test_llm_fails_fast_when_model_unset_or_params_malformed(llm_on: Path) -> None:
    with local_options({"metacheck.llm.model": None}):
        with pytest.raises(ValueError, match="No LLM model set"):
            L.llm("hi", "repeat this")
    with pytest.raises(ValueError, match="params must be a named list"):
        L.llm("hi", "repeat this", model="groq/llama-3.1-8b-instant", params=1)  # type: ignore[arg-type]


def test_max_calls(llm_on: Path, restore_llm_options: None) -> None:
    n = L.llm_max_calls()
    assert isinstance(n, int)
    assert n > 0
    assert n == get_option("metacheck.llm_max_calls")
    with pytest.raises(ValueError, match="n must be a number"):
        L.llm_max_calls("a")
    assert get_option("metacheck.llm_max_calls") == n
    with pytest.warns(UserWarning, match="n must be greater than 0"):
        L.llm_max_calls(0)
    assert get_option("metacheck.llm_max_calls") == n
    L.llm_max_calls(8)
    assert get_option("metacheck.llm_max_calls") == 8
    text = pd.DataFrame({"text": range(1, 21), "id": range(1, 21)})
    with pytest.raises(ValueError, match="This would make 20 calls to the LLM"):
        L.llm(text, "summarise", model="groq/llama-3.1-8b-instant")
    L.llm_max_calls(n)
    assert L.llm_max_calls() == n


def test_no_calls(llm_on: Path) -> None:
    # metacheck 0.5.2 stops only when there are no rows; texts that are all
    # missing get missing answers (C-2)
    with pytest.raises(ValueError, match="No calls to the LLM"):
        L.llm(pd.DataFrame({"text": pd.Series([], dtype="string")}), "s", model="groq/x")
    out = L.llm(pd.DataFrame({"text": [None, None]}), "s", model="groq/x")
    assert out["answer"].isna().all()
    # with a type, no answer column is added
    out = L.llm(
        [None, None], "Say something", type=L.type_object(a=L.type_string()), model="groq/x"
    )
    assert len(out) == 2
    assert "answer" not in out.columns


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def test_llm_json_retryable() -> None:
    assert core._llm_json_retryable(LLMError("Failed to generate JSON"))
    assert core._llm_json_retryable(
        LLMError('lexical error: invalid char in json text. ```json { "studies": [] }')
    )
    assert core._llm_json_retryable(LLMError("Failed to parse JSON: Expecting value"))
    assert not core._llm_json_retryable(LLMError("HTTP 401 Unauthorized"))


def test_llm_is_systemic_error() -> None:
    assert core._llm_is_systemic_error(LLMError("x", status=401))
    assert core._llm_is_systemic_error(LLMError("x", status=503))
    assert not core._llm_is_systemic_error(LLMError("x", status=400))
    assert core._llm_is_systemic_error(LLMError("Could not resolve host: api.groq.com"))
    assert not core._llm_is_systemic_error(LLMError("Operation timed out", timeout=True))
    assert not core._llm_is_systemic_error(LLMError("parse error: premature EOF"))
    assert not core._llm_is_systemic_error(LLMError("boom"))


def test_systemic_notice_once(capsys: pytest.CaptureFixture[str]) -> None:
    notice = core._SystemicNotice()
    notice.trip("first")
    notice.trip("second")
    err = capsys.readouterr().err
    assert "first" in err
    assert "second" not in err
    notice.reset()
    notice.trip("third")
    assert "third" in capsys.readouterr().err


def test_sanitise_text() -> None:
    out = core._llm_sanitise_text(["a\x01b", "tab\tnew\nline\r", None, 12.5])
    assert out == ["ab", "tab\tnew\nline\r", None, "12.5"]
    # invalid UTF-8 is reinterpreted as Latin-1
    assert core._llm_sanitise_text([b"caf\xe9"]) == ["café"]
    assert core._llm_sanitise_text(None) is None
    assert core._llm_sanitise_text([]) == []


def test_apply_reasoning_defaults_to_low(restore_llm_options: None) -> None:
    options({"metacheck.llm_reasoning": None})
    out = core._llm_apply_reasoning({}, "groq/openai/gpt-oss-20b")
    assert out == {"params_list": {}, "api_args": {"reasoning_effort": "low"}}
    L.llm_reasoning("none")
    assert core._llm_apply_reasoning({}, "groq/openai/gpt-oss-20b")["api_args"] == {
        "reasoning_effort": "low"
    }
    assert core._llm_apply_reasoning({}, "groq/qwen/qwen3-32b")["api_args"] == {
        "reasoning_effort": "none"
    }
    assert core._llm_apply_reasoning({}, "ollama/qwen3:8b")["params_list"] == {"think": False}
    assert core._llm_apply_reasoning({}, "groq/llama") == {"params_list": {}, "api_args": {}}


def test_apply_reasoning_switches_qwen3_off_on_ollama_v1_too(restore_llm_options: None) -> None:
    # #494: the structured path uses Ollama's /v1 endpoint, which ignores `think`
    # but honours reasoning_effort = "none"
    options({"metacheck.llm_reasoning": "low"})
    out = core._llm_apply_reasoning({}, "ollama/qwen3.5:4b")
    assert out["params_list"] == {"think": False}
    assert out["api_args"] == {"reasoning_effort": "none"}
    # an explicit reasoning_effort wins
    out = core._llm_apply_reasoning({}, "ollama/qwen3.5:4b", {"reasoning_effort": "low"})
    assert out["api_args"] == {"reasoning_effort": "low"}
    # high reasoning leaves the model alone
    L.llm_reasoning("high")
    out = core._llm_apply_reasoning({}, "ollama/qwen3.5:4b")
    assert out == {"params_list": {}, "api_args": {}}


# ---------------------------------------------------------------------------
# vllm
# ---------------------------------------------------------------------------


def test_llm_reports_clear_error_when_vllm_base_url_missing(llm_on: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        out = L.llm("hello", "Answer TRUE", model="vllm/GLM-5.2-NVFP4")
    assert bool(out["error"].iloc[0]) is True
    assert "metacheck.llm.vllm.base_url" in out["error_msg"].iloc[0]


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------


def test_llm_use(restore_llm_options: None) -> None:
    with pytest.raises(ValueError, match="TRUE or FALSE"):
        L.llm_use("no")
    assert L.llm_use(True) is True
    assert L.llm_use() is True
    assert L.llm_use(False) is False
    assert L.llm_use() is False


def test_llm_model(restore_llm_options: None) -> None:
    orig = L.llm_model()
    with pytest.raises(ValueError, match="set llm_model with the name of a model"):
        L.llm_model(True)
    assert L.llm_model() == orig
    L.llm_model("groq/llama-3.1-8b-instant")
    assert L.llm_model() == "groq/llama-3.1-8b-instant"
    L.llm_model(None)
    assert L.llm_model() is None
    L.llm_model(orig)
    assert L.llm_model() == orig


def test_llm_max_tokens_timeout_reasoning(restore_llm_options: None) -> None:
    options({"metacheck.llm_max_tokens": None, "metacheck.llm_timeout": None})
    assert L.llm_max_tokens() is None
    assert L.llm_max_tokens(8192) == 8192
    assert L.llm_timeout() == 180
    assert L.llm_timeout(60) == 60
    with pytest.raises(ValueError, match="single positive number"):
        L.llm_timeout(0)
    assert L.llm_reasoning("hi") == "high"
    with pytest.raises(ValueError, match="should be one of"):
        L.llm_reasoning("max")


def test_default_model_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for _, env in core._API_KEY_ENV:
        monkeypatch.delenv(env, raising=False)
    assert core._default_model_from_env() is None
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert core._default_model_from_env() == "google_gemini"
    monkeypatch.setenv("GROQ_API_KEY", "x")
    assert core._default_model_from_env() == "groq"


# ---------------------------------------------------------------------------
# llm() with a stand-in back end (R: local_mocked_bindings(chat = ...))
# ---------------------------------------------------------------------------


def _use(monkeypatch: pytest.MonkeyPatch, chat: FakeChat | Asked) -> None:
    monkeypatch.setattr(_backend, "complete", chat.complete if isinstance(chat, FakeChat) else chat)


def test_llm_reports_an_unknown_provider(llm_on: Path) -> None:
    with pytest.warns(UserWarning, match="Unknown LLM provider `not a model`"):
        out = L.llm("hi", "repeat this", model="not a model")
    assert out["error"].tolist() == [True]


def test_llm_sends_the_documented_defaults(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = Asked("TRUE")
    _use(monkeypatch, asked)
    L.llm("hello", ["Is this a number?", "Answer TRUE or FALSE"], model="groq/openai/gpt-oss-20b")
    (call,) = asked.asked
    assert call["model"] == "groq/openai/gpt-oss-20b"
    assert call["system"] == "Is this a number?\n\nAnswer TRUE or FALSE"
    assert call["user"] == "hello"
    assert call["params"] == {"temperature": 0.0, "max_tokens": 4096}
    assert call["api_args"] == {"reasoning_effort": "low"}  # the default for gpt-oss


def test_llm_passes_params_and_options_through(
    llm_on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = Asked("x")
    _use(monkeypatch, asked)
    with local_options({"metacheck.llm_max_tokens": 1000}):
        L.llm("t", "s", model="groq/llama", params={"top_p": 0.5, "seed": 7})
    assert asked.asked[0]["params"] == {
        "top_p": 0.5, "seed": 7, "temperature": 0.0, "max_tokens": 1000,
    }  # fmt: skip


def test_llm_use_true_with_mocked_chat(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def is_num(text: str) -> str:
        try:
            float(text)
        except ValueError:
            return "FALSE"
        return "TRUE"

    _use(monkeypatch, FakeChat(chat=is_num))
    text = ["hello", "number", "ten", "12"]
    out = L.llm(text, "Is this a number? Answer only 'TRUE' or 'FALSE'", model="groq/x")
    assert out["text"].tolist() == text
    assert out["answer"].iloc[0] == "FALSE"
    assert out["answer"].iloc[3] == "TRUE"

    # duplicates generate one call per unique text
    calls = []

    def letter(text: str) -> str:
        calls.append(text)
        return "TRUE" if text.isalpha() and len(text) == 1 else "FALSE"

    _use(monkeypatch, FakeChat(chat=letter))
    text = ["A", "A", "1", "1"]
    out = L.llm(text, "Is this a letter A-Z? Answer only 'TRUE' or 'FALSE'", model="groq/x")
    assert out["text"].tolist() == text
    assert out["answer"].iloc[0] == out["answer"].iloc[1]
    assert out["answer"].iloc[2] == out["answer"].iloc[3]
    assert len(calls) == 2


def test_gemini_with_mocked_chat(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, FakeChat(chat=lambda t: "TRUE" if t in "AEIOU" else "FALSE"))
    out = L.llm(
        ["A", "B"], "Is this a vowel? Answer only 'TRUE' or 'FALSE'.", model="google_gemini"
    )
    assert out["answer"].tolist() == ["TRUE", "FALSE"]


def test_llm_handles_an_empty_structured_result(
    llm_on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ts = L.type_object(
        variables=L.type_array(L.type_object(variable_name=L.type_string(), label=L.type_string()))
    )
    _use(monkeypatch, FakeChat(chat_structured=lambda text, type: {"variables": []}))
    res = L.llm(pd.DataFrame({"text": ["a", "b"]}), "x", type=ts, text_col="text", model="groq/x")
    assert len(res) == 2
    assert "variable_name" not in res.columns or res["variable_name"].isna().all()

    n = {"calls": 0}

    def mixed(text: str, type: object) -> dict[str, list[dict[str, str]]]:
        n["calls"] += 1
        if n["calls"] == 1:
            return {"variables": [{"variable_name": "dv", "label": "outcome"}]}
        return {"variables": []}

    _use(monkeypatch, FakeChat(chat_structured=mixed))
    res2 = L.llm(
        pd.DataFrame({"text": ["has", "empty"]}), "x", type=ts, text_col="text", model="groq/x"
    )
    assert res2["variables.variable_name"].tolist()[0] == "dv"
    assert pd.isna(res2["variables.variable_name"].tolist()[1])


def test_structured_retries_malformed_json(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = []

    def flaky(text: str, type: object) -> dict[str, str]:
        attempts.append(text)
        if len(attempts) < 3:
            raise LLMError("Failed to parse JSON: Expecting value: line 1 column 1 (char 0)")
        return {"a": "ok"}

    _use(monkeypatch, FakeChat(chat_structured=flaky))
    out = L.llm("t", "s", type=L.type_object(a=L.type_string()), model="groq/x")
    assert len(attempts) == 3
    assert out["a"].tolist() == ["ok"]


def test_structured_gives_up_after_five_attempts(
    llm_on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = Asked(*[LLMError("Failed to parse JSON: bad")] * 9)
    _use(monkeypatch, asked)
    with pytest.warns(UserWarning, match="1 of 1 LLM extraction failed"):
        out = L.llm("t", "s", type=L.type_object(a=L.type_string()), model="groq/x")
    assert len(asked.calls) == 5
    assert out[".error"].tolist() == [True]
    assert "Failed to parse JSON" in out[".error_msg"].iloc[0]


def test_other_errors_are_not_retried(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = Asked(LLMError("HTTP 400 Bad Request.", status=400), {"a": "never"})
    _use(monkeypatch, asked)
    with pytest.warns(UserWarning):
        out = L.llm("t", "s", type=L.type_object(a=L.type_string()), model="groq/x")
    assert len(asked.calls) == 1
    assert out[".error"].tolist() == [True]


def test_llm_result_attributes(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, FakeChat(chat=lambda t: " x "))
    out = L.llm("t", "the prompt", model="groq/x")
    assert out["answer"].tolist() == ["x"]
    assert out.attrs["llm"] == {"system_prompt": "the prompt", "model": "groq/x", "type": None}
    assert out.attrs["class"] == ["metacheck_llm", "data.frame"]


def test_llm_parallel_workers_keep_order(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, FakeChat(chat=lambda t: t.upper()))
    texts = [f"t{i}" for i in range(12)]
    with local_options({"pytacheck.llm.workers": 4}):
        out = L.llm(texts, "s", model="groq/x")
    assert out["answer"].tolist() == [t.upper() for t in texts]


# ---------------------------------------------------------------------------
# recorded responses (R's replies, found by what was asked)
# ---------------------------------------------------------------------------


def test_unnest_result() -> None:
    df = core._unnest_result({"n_letters": 5, "is_number": False})
    assert df.columns.tolist() == ["n_letters", "is_number"]
    assert df["n_letters"].tolist() == [5]
    assert df["is_number"].tolist() == [False]

    # Port of test-llm.R: a field holding a list of values stays one row, as a
    # list column, also when the list is empty or has several values
    df = core._unnest_result({"is_scale": True, "remove": [], "reason": "r"})
    assert len(df) == 1
    assert bool(df["is_scale"].iloc[0]) is True
    assert len(df["remove"].iloc[0]) == 0
    assert df["reason"].iloc[0] == "r"

    df = core._unnest_result({"is_scale": False, "remove": ["a", "b"], "reason": None})
    assert len(df) == 1
    assert bool(df["is_scale"].iloc[0]) is False
    assert df["remove"].iloc[0] == ["a", "b"]
    assert pd.isna(df["reason"].iloc[0])

    # Arrays of objects still unnest into rows
    df_arr = core._unnest_result({"items": [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]})
    assert len(df_arr) == 2
    assert df_arr["a"].tolist() == [1, 2]
    assert df_arr["b"].tolist() == ["x", "y"]


def test_llm_structured_list_field_end_to_end(
    llm_on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end llm() call with a structured object holding a string-array field."""
    ts = L.type_object(
        is_scale=L.type_boolean(),
        remove=L.type_array(L.type_string()),
        reason=L.type_string(required=False),
    )
    replies = {
        "empty": {"is_scale": True, "remove": [], "reason": "ok"},
        "two": {"is_scale": False, "remove": ["a", "b"], "reason": None},
    }
    _use(monkeypatch, FakeChat(chat_structured=lambda text, type: replies[text]))
    out = L.llm(["empty", "two"], "Judge scale", type=ts, model="groq/x")
    assert len(out) == 2
    assert out["is_scale"].tolist() == [True, False]
    assert out["remove"].iloc[0] == []
    assert out["remove"].iloc[1] == ["a", "b"]
    assert out["reason"].iloc[0] == "ok"
    assert pd.isna(out["reason"].iloc[1])


def test_llm_groq_recorded(llm_on: Path) -> None:
    """Hand-recorded Groq replies (the fixtures the parity cases use)."""
    with replay(MOCKS):
        out = L.llm(
            ["hello", "12", "hello"],
            "Is this a number? Answer TRUE or FALSE",
            model="groq/test-model",
        )
    assert out["answer"].tolist() == ["FALSE", "TRUE", "FALSE"]


def test_llm_error_row_and_systemic_notice(
    llm_on: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    core._llm_systemic_notice.reset()
    with (
        replay(MOCKS),
        pytest.warns(UserWarning, match="There were errors in the following rows: 1"),
    ):
        out = L.llm("unauthorized", "Sys", model="groq/test-model")
    assert out["error_msg"].iloc[0] == (
        "HTTP 401 Unauthorized.\nℹ Invalid API Key\n  Provider says: Invalid API Key"
    )
    assert "LLM appears unavailable this run" in capsys.readouterr().err


def test_llm_mixed_success_and_error_keeps_the_answers(llm_on: Path) -> None:
    """U19: R's bind_rows() cannot combine an ellmer_output answer with a failed
    row, so one failed text lost every answer."""
    with (
        replay(MOCKS),
        pytest.warns(UserWarning, match=r"errors in the following rows: 2 \n"),
    ):
        out = L.llm(["hello", "unauthorized", "hello"], "Sys", model="groq/test-model")
    assert out["answer"].tolist()[0] == out["answer"].tolist()[2]
    assert isinstance(out["answer"].iloc[0], str) and out["answer"].iloc[0]
    assert pd.isna(out["answer"].iloc[1])
    assert out["error"].fillna(False).tolist() == [False, True, False]


def test_llm_rows_whose_text_is_sanitised_or_missing(llm_on: Path) -> None:
    """U19: answers were joined back on the sanitised text (NA for a text with a
    control character), numeric text failed the join, NA was sent as "NA"."""
    with replay(MOCKS):
        out = L.llm(["hel\x01lo", "hello", None], "Is this a number? Answer TRUE or FALSE",
                    model="groq/test-model")  # fmt: skip
        num = L.llm([12, 12.0], "Is this a number? Answer TRUE or FALSE",
                    model="groq/test-model")  # fmt: skip
    assert out["answer"].tolist()[:2] == ["FALSE", "FALSE"]
    assert pd.isna(out["answer"].iloc[2])
    assert "error" not in out.columns
    assert num["answer"].tolist() == ["TRUE", "TRUE"]


def test_llm_structured_recorded(llm_on: Path) -> None:
    ts = L.type_object(
        variables=L.type_array(
            L.type_object(
                variable_name=L.type_string("Exact variable name/code in the data file"),
                label=L.type_string("Verbatim description text from the codebook", required=False),
                kind=L.type_enum(["a", "b", None], "Kind", required=False),
            )
        )
    )
    with replay(MOCKS), pytest.warns(UserWarning, match="1 of 6 LLM extractions failed"):
        out = L.llm(
            ["two vars", "none", "bad schema", "two vars"],
            "Extract variables",
            type=ts,
            model="groq/openai/gpt-oss-20b",
        )
    assert out.columns.tolist() == [
        "text",
        "variables.variable_name",
        "variables.label",
        "variables.kind",
        ".error",
        ".error_msg",
    ]
    assert out["variables.variable_name"].tolist()[:2] == ["dv", "iv"]
    assert isinstance(out["variables.kind"].dtype, pd.CategoricalDtype)
    assert bool(out[".error"].iloc[3]) is True


def test_llm_workers_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("METACHECK_LLM_WORKERS", "auto")
    assert core._llm_workers("vllm/qwen3-8b") == 16
    assert core._llm_workers("ollama/qwen3:8b") == 4
    assert core._llm_workers("lmstudio/local") == 4
    assert core._llm_workers("google_gemini/gemini-2.5-flash") == 8
    assert core._llm_workers("openai/gpt-4o-mini") == 8


def test_llm_systemic_circuit_breaker(llm_on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.llm import _backend as backend

    calls = 0

    def fail_always(*args: object, **kwargs: object) -> str:
        nonlocal calls
        calls += 1
        raise LLMError("HTTP 503 Service Unavailable", status=503)

    monkeypatch.setattr(backend, "complete", fail_always)
    core._llm_systemic_notice.reset()
    with pytest.warns(UserWarning, match="There were errors in the following rows"):
        out = L.llm(["p1", "p2", "p3", "p4", "p5", "p6"], "Sys", model="groq/test-model")
    assert calls == 3
    assert out["error"].tolist() == [True] * 6
    assert all("503" in str(m) for m in out["error_msg"].tolist())


def test_a_providers_reset_later_than_the_longest_wait_is_not_waited_for() -> None:
    from metacheck import http

    provider = _backend._PROVIDERS["groq"]
    calls = 0

    def limited() -> str:
        nonlocal calls
        calls += 1
        if calls == 3:
            return "answered"
        raise LLMError("HTTP 429", status=429, headers={"Retry-After": "3600"})

    with http.longest_wait(60):
        for _ in range(2):  # the second time the provider is not asked
            with pytest.raises(LLMError, match="429"):
                _backend._send(provider, limited)
    assert calls == 1
    # without a limit it is asked again after the wait, as before
    assert _backend._send(provider, limited) == "answered"
    assert calls == 3


def test_distinct_api_keys_do_not_share_llm_rate_limit_resets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck import http

    http._host_reset.clear()
    provider = _backend._PROVIDERS["groq"]
    calls_a = 0
    calls_b = 0

    def limited_a() -> str:
        nonlocal calls_a
        calls_a += 1
        raise LLMError("HTTP 429", status=429, headers={"Retry-After": "3600"})

    def ok_b() -> str:
        nonlocal calls_b
        calls_b += 1
        return "answered_b"

    with http.longest_wait(60):
        # Key A hits a 1-hour rate limit and is skipped on its second attempt.
        for _ in range(2):
            with pytest.raises(LLMError, match="429"):
                _backend._send(provider, limited_a, api_key="gsk_secret_alpha")
        assert calls_a == 1
        # Key B on the same host (api.groq.com) is NOT blocked by Key A's reset.
        assert _backend._send(provider, ok_b, api_key="gsk_secret_beta") == "answered_b"
        assert calls_b == 1

    # Also verify env-var key scoping when api_key is not passed explicitly.
    calls_env = 0

    def env_call() -> str:
        nonlocal calls_env
        calls_env += 1
        return "ok_env"

    with http.longest_wait(60):
        monkeypatch.setenv("GROQ_API_KEY", "gsk_secret_alpha")
        with pytest.raises(LLMError, match="429"):
            _backend._send(provider, env_call)
        assert calls_env == 0
        monkeypatch.setenv("GROQ_API_KEY", "gsk_secret_gamma")
        assert _backend._send(provider, env_call) == "ok_env"
        assert calls_env == 1

    # Raw API keys must never be stored in the reset dictionary keys.
    assert not any("gsk_secret" in k for k in http._host_reset)
    http._host_reset.clear()


# ---------------------------------------------------------------------------
# answers that repeat themselves (metacheck #956)
# ---------------------------------------------------------------------------


def _repeat_error() -> LLMError:
    return LLMError(
        'HTTP 500 Internal Server Error. {"error":{"message":"prediction aborted, token repeat '
        'limit reached"}}',
        status=500,
    )


def test_an_answer_that_repeats_itself_is_one_failed_answer() -> None:
    assert core._llm_json_retryable(_repeat_error())
    # not a server that does not work
    assert not core._llm_is_systemic_error(_repeat_error())
    # another HTTP 500 still is, and is not asked again
    other = LLMError("HTTP 500 Internal Server Error. out of memory", status=500)
    assert core._llm_is_systemic_error(other)
    assert not core._llm_json_retryable(other)


def test_an_answer_that_repeats_itself_is_asked_again(
    llm_on: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    type_ = L.type_object(a=L.type_string())
    asked = Asked(_repeat_error(), _repeat_error(), {"a": "answer"})
    _use(monkeypatch, asked)
    out = L.llm("text", "system", type=type_, model="groq/x")
    assert len(asked.calls) == 3
    assert out["a"].tolist() == ["answer"]

    # at most five attempts, and no message that the model is unavailable
    asked = Asked(*[_repeat_error()] * 9)
    _use(monkeypatch, asked)
    with pytest.warns(UserWarning):
        out = L.llm("text", "system", type=type_, model="groq/x")
    assert len(asked.calls) == 5
    assert out[".error"].tolist() == [True]
    assert "token repeat limit reached" in out[".error_msg"].iloc[0]
    assert "LLM appears unavailable" not in capsys.readouterr().err


def test_max_chars_limits_the_text_fields_of_an_ollama_answer(
    llm_on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = L.type_object(
        name=L.type_string("a name", required=False),
        n=L.type_number(),
        kind=L.type_enum(["a", "b"]),
    )
    type_ = L.type_object(found=L.type_array(found), note=L.type_string())
    limited = limit_strings(type_, 100)["properties"]
    assert limited["note"]["maxLength"] == 100
    fields = limited["found"]["items"]["properties"]
    assert [name for name, field in fields.items() if "maxLength" in field] == ["name"]
    # the type given is not changed
    assert "maxLength" not in type_["properties"]["note"]

    for bad in ("a", 0):
        with pytest.raises(ValueError, match="max_chars"):
            L.llm("text", "system", type=type_, model="groq/x", max_chars=bad)  # type: ignore[arg-type]

    # what is sent: a limit for Ollama, none for another provider or without max_chars
    def sent(model: str, max_chars: int | None) -> bool:
        asked = Asked({"found": [{"name": "q", "n": 1, "kind": "a"}], "note": "x"})
        _use(monkeypatch, asked)
        L.llm("text", "system", type=type_, model=model, max_chars=max_chars)
        return "maxLength" in asked.calls[0][1]["properties"]["note"]

    assert sent("ollama/gpt-oss:120b", 100)
    assert not sent("ollama/gpt-oss:120b", None)
    assert not sent("groq/gpt-oss-120b", 100)
