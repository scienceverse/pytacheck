"""Port of metacheck tests/testthat/test-db-regcheck.R (RegCheck API client)."""

from __future__ import annotations

import json
from email.parser import BytesParser
from email.policy import HTTP

import httpx
import pandas as pd
import pytest
import respx

from metacheck.db.regcheck import (
    RegCheckError,
    _regcheck_error_body,
    _regcheck_token,
    regcheck_base_url,
    regcheck_compare,
    regcheck_tidy,
)
from metacheck.utils import local_options

CANNED = {
    "items": [
        {
            "dimension": "Sample size",
            "deviation_judgement": "yes",
            "paper_content_summary": "The paper reports 120 participants [PAPER_0001].",
            "registration_content_summary": "The registration plans 100 participants [REG_0001].",
            "deviation_information": "The paper sample (120) exceeds the preregistered sample (100).",
            "paper_content_quotes": "[PAPER_0001] We recruited 120 participants.",
            "registration_content_quotes": "[REG_0001] We will collect 100 participants.",
        },
        {
            "dimension": "Hypotheses",
            "deviation_judgement": "no",
            "paper_content_summary": "H1: condition A > B.",
            "registration_content_summary": "H1: condition A > B.",
            "deviation_information": "The hypotheses are consistent.",
            "paper_content_quotes": "[PAPER_0002] We predicted A > B.",
            "registration_content_quotes": "[REG_0002] We predict A > B.",
        },
        {
            "dimension": "Exclusion criteria",
            "deviation_judgement": "missing",
            "paper_content_summary": "Not described.",
            "registration_content_summary": "Exclude RTs under 200 ms.",
            "deviation_information": "The paper does not report exclusions, so this cannot be assessed.",
            "paper_content_quotes": "",
            "registration_content_quotes": "[REG_0003] We will exclude RTs under 200 ms.",
        },
    ]
}
COLUMNS = [
    "dimension",
    "deviation_judgement",
    "paper_summary",
    "prereg_summary",
    "deviation_information",
    "paper_quotes",
    "prereg_quotes",
]


def test_regcheck_base_url_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGCHECK_BASE_URL", "")
    assert regcheck_base_url("ollama") == "http://localhost:8000"
    assert regcheck_base_url("claude").startswith("https://")
    assert regcheck_base_url("openai").startswith("https://")
    assert regcheck_base_url("ollama", "https://my.server/") == "https://my.server"
    assert regcheck_base_url("claude", "http://localhost:9999//") == "http://localhost:9999"

    monkeypatch.setenv("REGCHECK_BASE_URL", "https://env.server/")
    assert regcheck_base_url("ollama") == "https://env.server"
    assert regcheck_base_url("ollama", "https://arg.server") == "https://arg.server"


def test_regcheck_compare_input_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RegCheckError, match="REGCHECK_API_TOKEN"):
        regcheck_compare("paper text", "prereg text", client="openai")

    monkeypatch.setenv("REGCHECK_API_TOKEN", "test-token")
    with pytest.raises(ValueError, match="exactly one"):
        regcheck_compare("paper text")
    with pytest.raises(ValueError, match="exactly one"):
        regcheck_compare("paper text", "prereg text", registration_id="NCT01234567")
    with pytest.raises(ValueError, match="paper_text"):
        regcheck_compare("", "prereg text")
    with pytest.raises(ValueError, match="paper_text"):
        regcheck_compare(["a", "b"], "prereg text")


def test_unknown_client_friendly_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGCHECK_API_TOKEN", "tok")
    with pytest.raises(ValueError, match=r"openai.*claude.*deepseek.*qwen") as err:
        regcheck_compare("paper text", "prereg text", client="gpt5")
    assert "regcheck" in str(err.value).lower()


def test_groq_is_refused_with_the_name_of_its_replacement() -> None:
    with pytest.raises(ValueError, match=r'no longer offers "groq".*qwen'):
        regcheck_compare("paper text", "prereg text", client="groq")


def test_client_partial_matching(monkeypatch: pytest.MonkeyPatch) -> None:
    # match.arg() accepts unique abbreviations
    monkeypatch.setenv("REGCHECK_API_TOKEN", "")
    with pytest.raises(RegCheckError, match="'claude' client"):
        regcheck_compare("paper text", "prereg text", client="cl")


def test_missing_token_for_hosted_client() -> None:
    with pytest.raises(RegCheckError, match="REGCHECK_API_TOKEN") as err:
        regcheck_compare("paper text", "prereg text", client="openai")
    assert "edit_r_environ" in str(err.value)


def test_401_for_ollama_points_to_regcheck_start_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGCHECK_API_TOKEN", "bad-token")
    with respx.mock() as router:
        router.route().mock(return_value=httpx.Response(401))
        with pytest.raises(RegCheckError, match="local RegCheck server rejected"):
            regcheck_compare("paper text", "prereg text", client="ollama")


def test_401_for_hosted_client_points_to_renviron(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGCHECK_API_TOKEN", "bad-token")
    with respx.mock() as router:
        router.route().mock(return_value=httpx.Response(401))
        with pytest.raises(RegCheckError, match="REGCHECK_API_TOKEN"):
            regcheck_compare("paper text", "prereg text", client="openai")


def test_connection_refused_for_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGCHECK_API_TOKEN", "tok")
    with respx.mock() as router:
        router.route().mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(RegCheckError, match="regcheck_start_local"):
            regcheck_compare("paper text", "prereg text", client="ollama")


def test_regcheck_tidy() -> None:
    tidy = regcheck_tidy(CANNED)
    assert isinstance(tidy, pd.DataFrame)
    assert len(tidy) == 3
    assert list(tidy.columns) == COLUMNS
    assert tidy["dimension"].tolist() == ["Sample size", "Hypotheses", "Exclusion criteria"]
    assert tidy["deviation_judgement"].tolist() == ["yes", "no", "missing"]

    partial = regcheck_tidy({"items": [{"dimension": "Sample size"}]})
    assert len(partial) == 1
    assert pd.isna(partial["deviation_judgement"].iat[0])

    empty = regcheck_tidy({"items": []})
    assert len(empty) == 0
    assert list(empty.columns) == COLUMNS
    assert len(regcheck_tidy({})) == 0


def test_the_public_key_is_never_sent_to_a_local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGCHECK_API_TOKEN", "rc_live_secret")
    assert _regcheck_token("ollama") == "metacheck-local"
    assert _regcheck_token("openai") == "rc_live_secret"
    assert _regcheck_token("ollama", "mine") == "mine"


class Server:
    """Plays the RegCheck server: keeps the uploads, and answers as /status and /reports do."""

    def __init__(self, router: respx.MockRouter, final: str = "SUCCESS", busy: int = 0) -> None:
        self.final, self.busy, self.polls = final, busy, 0
        self.fields: dict[str, str] = {}
        self.texts: dict[str, str] = {}
        self.tokens: set[str] = set()
        router.route(path="/api/v1/compare", method="POST").mock(side_effect=self.submit)
        router.route(path="/api/v1/status/t1", method="GET").mock(side_effect=self.status)
        router.route(path="/api/v1/reports/t1", method="GET").mock(side_effect=self.reports)

    def submit(self, request: httpx.Request) -> httpx.Response:
        self.tokens.add(request.headers["Authorization"])
        if self.busy > 0:
            self.busy -= 1
            return httpx.Response(429)
        form = BytesParser(policy=HTTP).parsebytes(
            b"Content-Type: "
            + request.headers["Content-Type"].encode()
            + b"\r\n\r\n"
            + request.content
        )
        self.fields, self.texts = {}, {}
        for part in form.iter_parts():
            name = part.get_param("name", header="content-disposition")
            text = part.get_payload(decode=True).decode("utf-8")
            (self.texts if part.get_filename() else self.fields)[name] = text
        answer = {"task_id": "t1", "state": "PENDING", "view_url": "https://r/t1"}
        return httpx.Response(202, json=answer)

    def status(self, _request: httpx.Request) -> httpx.Response:
        self.polls += 1
        state = "IN_PROGRESS" if self.polls < 2 else self.final
        return httpx.Response(200, json={"state": state, "status": "the reason"})

    def reports(self, _request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"state": self.final, "result": CANNED})


def test_a_comparison_goes_to_the_addresses_of_regcheck(capsys: pytest.CaptureFixture) -> None:
    with respx.mock() as router, local_options({"metacheck.verbose": True}):
        server = Server(router, busy=2)
        tidy = regcheck_compare(
            "We tested 150 students, α = .05.",
            "We will test 100 students.",
            client="openai",
            api_token="rc_live_x",
        )
    assert tidy["deviation_judgement"].tolist() == ["yes", "no", "missing"]
    assert tidy.attrs["regcheck_result"] == CANNED
    assert server.polls == 2
    assert server.tokens == {"Bearer rc_live_x"}
    # the words of the paper reach the server unchanged
    assert server.texts == {
        "paper": "We tested 150 students, α = .05.\n",
        "preregistration": "We will test 100 students.\n",
    }
    assert server.fields == {
        "client": "openai",
        "reasoning_effort": "medium",
        "append_previous_output": "yes",
        "multiple_experiments": "no",
        "visibility": "private",
        "dimension_set": "psychology",
    }
    assert "Report: https://r/t1" in capsys.readouterr().err


def test_own_dimensions_replace_the_set_and_a_trial_gets_the_clinical_set() -> None:
    own = pd.DataFrame({"dimension": ["Sample size"], "definition": ["The number of people"]})
    with respx.mock() as router:
        server = Server(router)
        regcheck_compare("paper", "prereg", dimensions=own)
        assert "dimension_set" not in server.fields
        assert json.loads(server.fields["dimensions_data"]) == own.to_dict("records")
        assert server.tokens == {"Bearer metacheck-local"}

        regcheck_compare("paper", registration_id="NCT01234567")
        assert server.fields["dimension_set"] == "clinical"
        assert server.fields["clinical_registration"] == "yes"
        assert server.fields["registration_id"] == "NCT01234567"
        assert "preregistration" not in server.texts

        regcheck_compare("paper", "prereg", dimension_set="economics")
        assert server.fields["dimension_set"] == "economics"
    with pytest.raises(ValueError, match="dimension and definition"):
        regcheck_compare("paper", "prereg", dimensions=pd.DataFrame({"x": [1]}))


def test_poll_failure_and_timeout() -> None:
    with respx.mock(assert_all_called=False) as router:
        Server(router, final="FAILURE")
        with pytest.raises(RegCheckError, match="RegCheck comparison failed: the reason"):
            regcheck_compare("paper", "prereg")
    with respx.mock(assert_all_called=False) as router:
        Server(router)
        with pytest.raises(RegCheckError, match="Timed out waiting for RegCheck task t1"):
            regcheck_compare("paper", "prereg", timeout=-1)


def test_a_server_without_the_address_gives_a_friendly_error() -> None:
    with respx.mock() as router:
        router.route().mock(return_value=httpx.Response(404))
        with pytest.raises(RegCheckError, match="newer version of metacheck"):
            regcheck_compare("paper", "prereg", client="openai", api_token="x")
        with pytest.raises(RegCheckError, match="regcheck_start_local"):
            regcheck_compare("paper", "prereg")


def test_error_body_gives_regchecks_explanation() -> None:
    refused = httpx.Response(400, json={"detail": "Paper upload is required"})
    assert _regcheck_error_body(refused) == "Paper upload is required"
    assert _regcheck_error_body(httpx.Response(422, json={"detail": [{"msg": "x"}]})) == (
        '[{"msg":"x"}]'
    )
    assert _regcheck_error_body(httpx.Response(500)) is None
    with respx.mock() as router:
        router.route().mock(return_value=refused)
        with pytest.raises(RegCheckError, match=r"HTTP 400 Bad Request\.\nℹ Paper upload is"):
            regcheck_compare("paper", "prereg")


def test_null_client_is_the_first_client() -> None:
    """R: match.arg(NULL, choices) is choices[1] ("ollama")."""
    from metacheck.db.regcheck import _match_client

    assert _match_client(None) == "ollama"
    with pytest.raises(ValueError, match="exactly one of prereg_text"):
        regcheck_compare("paper text", client=None)
