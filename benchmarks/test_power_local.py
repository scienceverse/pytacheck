"""Offline checks for the local extraction benchmark."""

import httpx
import pytest

from metacheck.utils import local_options

openai = pytest.importorskip("openai")

from benchmarks.power_local import PROBES, run, score  # noqa: E402 (optional OpenAI SDK)


def test_score_pairs_analyses_by_content_and_counts_extra_and_missing_fields() -> None:
    _, pair = PROBES["two"]
    assert not any(score(pair, list(reversed(pair))).values())
    assert score(pair, [pair[1]]) == {
        "missing": 3,
        "unsupported": 0,
        "wrong": 0,
        "extra": 0,
        "missed": 1,
    }
    assert score([], pair)["extra"] == 2
    assert score([], pair)["unsupported"] == 6
    assert score(pair, [pair[0], dict(pair[1], power=0.8)])["wrong"] == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_benchmark_counts_truncation_even_when_replaying_old_retries(legacy: bool) -> None:
    replies = iter([("length", '{"power_analyses":['), ("stop", '{"power_analyses":[]}')])

    def handle(request: httpx.Request) -> httpx.Response:
        reason, content = next(replies)
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": reason, "message": {"content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    with (
        local_options(
            {
                "metacheck.llm.use": True,
                "metacheck.llm.model": "ollama/qwen3.5:2b",
                "metacheck.llm.cache": False,
            }
        ),
        openai.OpenAI(
            api_key="none",
            base_url="http://localhost/v1",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(handle)),
        ) as client,
    ):
        row = run(client, "negation", PROBES["negation"][0], "ollama", legacy_retries=legacy)
    assert row["truncated"] == 1
    assert row["calls"] == 2
    assert row["input"] == 20 and row["output"] == 10
    assert row["retries"] == int(legacy)
    assert row["fallback"] != legacy
