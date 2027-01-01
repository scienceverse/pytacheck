"""RegCheck API client (port of ``R/db-regcheck.R``).

RegCheck (https://github.com/JamieCummins/regcheck) compares a study
registration with the corresponding published paper using an LLM, one
comparison per "dimension" (e.g. sample size, hypotheses, exclusion
criteria). Its code is bundled with a small server that uses Ollama (see
:mod:`metacheck.db.regcheck_local`), so comparisons can run without any data
leaving your machine. The bundled server has the same addresses as the public
one: ``/api/v1/compare``, ``/status`` and ``/reports``.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from metacheck._values import field
from metacheck.db._utils import message, paste_unlist

if TYPE_CHECKING:
    import httpx
    import pandas as pd

__all__ = ["RegCheckError", "regcheck_base_url", "regcheck_compare", "regcheck_tidy"]

# default server locations per client
_REGCHECK_HOSTED_URL = "https://preregpt-8584b32c9141.herokuapp.com"
_REGCHECK_LOCAL_URL = "http://localhost:8000"
_REGCHECK_DEFAULT_TOKEN = "metacheck-local"  # noqa: S105 - public token of the local server
_CLIENTS = ("ollama", "openai", "claude", "deepseek", "qwen")
_BOOK = "http://www.scienceverse.org/metacheck_book/"

_TIDY_COLUMNS = (
    ("dimension", "dimension"),
    ("deviation_judgement", "deviation_judgement"),
    ("paper_summary", "paper_content_summary"),
    ("prereg_summary", "registration_content_summary"),
    ("deviation_information", "deviation_information"),
    ("paper_quotes", "paper_content_quotes"),
    ("prereg_quotes", "registration_content_quotes"),
)


class RegCheckError(RuntimeError):
    """An error talking to a RegCheck server (R's ``stop()`` in the client)."""


def regcheck_base_url(client: str = "ollama", base_url: str | None = None) -> str:
    """RegCheck server URL for a client (port of ``regcheck_base_url()``).

    An explicit *base_url* wins, then the ``REGCHECK_BASE_URL`` environment
    variable, then a client default: the local server
    (``http://localhost:8000``) for ``"ollama"`` and the public RegCheck server
    for the other clients. Trailing slashes are removed.
    """
    url = base_url or ""
    if not url:
        url = os.environ.get("REGCHECK_BASE_URL", "")
    if not url:
        url = _REGCHECK_LOCAL_URL if client == "ollama" else _REGCHECK_HOSTED_URL
    return url.rstrip("/")


def _match_client(client: str | Sequence[str] | None) -> str:
    """``match.arg(client)`` with metacheck's friendly error (``NULL`` is the first client)."""
    if client is None:
        return _CLIENTS[0]
    shown = client
    if not isinstance(client, str):
        values = list(client)
        if values == list(_CLIENTS):
            return _CLIENTS[0]
        # stop() pastes every element of the vector into the message
        shown = "".join(str(v) for v in values)
        client = values[0] if len(values) == 1 else ""
    if client in _CLIENTS:
        return client
    hits = [c for c in _CLIENTS if client and c.startswith(client)]
    if len(hits) == 1:
        return hits[0]
    renamed = (
        'RegCheck no longer offers "groq"; its open model is now "qwen".\n'
        if client == "groq"
        else ""
    )
    raise ValueError(
        f"Unknown RegCheck client '{shown}'. "
        'Use one of: "ollama" (your own computer), "openai", "claude", "deepseek", or "qwen".\n'
        f"{renamed}"
        f"See {_BOOK} for setup instructions."
    )


def _regcheck_token(client: str, api_token: str | None = None) -> str:
    """The token to send (port of ``.regcheck_token()``).

    ``REGCHECK_API_TOKEN`` usually holds the key of the public server
    (``rc_live_...``), which must not go to a local server: that has a fixed token of
    its own, and refused the key.
    """
    if api_token:
        return api_token
    api_token = os.environ.get("REGCHECK_API_TOKEN", "")
    if client == "ollama":
        if not api_token or api_token.startswith("rc_live_"):
            return _REGCHECK_DEFAULT_TOKEN
        return api_token
    if not api_token:
        raise RegCheckError(
            f"RegCheck requires an API token for the '{client}' client.\n"
            "Set REGCHECK_API_TOKEN in your .Renviron:\n"
            '  usethis::edit_r_environ()  # add: REGCHECK_API_TOKEN="your_token"\n'
            f"See {_BOOK} for details."
        )
    return api_token


def _regcheck_error_body(resp: httpx.Response) -> str | None:
    """RegCheck's explanation of a refused request (port of ``.regcheck_error_body()``)."""
    from metacheck.db._utils import resp_body_json

    try:
        detail = field(resp_body_json(resp), "detail")
    except ValueError:
        return None
    if detail is None or isinstance(detail, str):
        return detail
    return json.dumps(detail, ensure_ascii=False, separators=(",", ":"))


def _http_error(resp: httpx.Response) -> RegCheckError:
    reason = resp.reason_phrase or ""
    text = f"HTTP {resp.status_code} {reason}.".replace(" .", ".")
    detail = _regcheck_error_body(resp)
    return RegCheckError(f"{text}\nℹ {detail}" if detail else text)


def _regcheck_submit(
    url: str,
    api_token: str,
    paper_text: str,
    prereg_text: str | None = None,
    registration_id: str | None = None,
    client: str = "ollama",
    dimensions: pd.DataFrame | None = None,
    dimension_set: str = "psychology",
    reasoning_effort: str = "medium",
) -> Any:
    """Submit a RegCheck comparison (port of ``.regcheck_submit()``).

    Sends the texts as .txt files to ``POST /api/v1/compare``, the address of the
    public RegCheck server and of the server bundled in metacheck. Returns the parsed
    creation response (``task_id``, ``status_url``, ...).
    """
    from metacheck import http
    from metacheck.db._utils import resp_body_json

    def txt_file(text: str, name: str) -> tuple[str, bytes, str]:
        return name, (text + "\n").encode("utf-8"), "text/plain"

    files = {"paper": txt_file(paper_text, "paper.txt")}
    data: dict[str, str] = {
        "client": client,
        "reasoning_effort": reasoning_effort,
        "append_previous_output": "yes",
        "multiple_experiments": "no",
        "visibility": "private",
    }
    if prereg_text is not None:
        files["preregistration"] = txt_file(prereg_text, "preregistration.txt")
    if registration_id is not None:
        data["clinical_registration"] = "yes"
        data["registration_id"] = registration_id
    # RegCheck takes a set of its own or a list of dimensions, not both
    if dimensions is None:
        data["dimension_set"] = dimension_set
    else:
        data["dimensions_data"] = json.dumps(
            [
                {"dimension": d, "definition": f}
                for d, f in zip(dimensions["dimension"], dimensions["definition"], strict=True)
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )

    resp = http.request(
        "POST",
        f"{url}/api/v1/compare",
        headers={"Authorization": f"Bearer {api_token}"},
        data=data,
        files=files,
        # the public server accepts 10 comparisons per minute; a refused request (429, or
        # 503 when it is busy) has not started one
        max_tries=4,
        retry_statuses=(429, 503),
        retry_on_failure=False,
        backoff=lambda _attempt: 20,
    )
    if resp is None:
        if client == "ollama":
            raise RegCheckError(
                f"Could not connect to the local RegCheck server at {url}.\n"
                "Start it first with regcheck_start_local(), then try again.\n"
                f"See {_BOOK} for setup instructions."
            )
        raise RegCheckError(f"Failed to perform HTTP request to {url}.")
    if resp.status_code == 401:
        if client == "ollama":
            raise RegCheckError(
                "The local RegCheck server rejected the API token.\n"
                "This should not happen with regcheck_start_local() -- "
                "try stopping and restarting the server with regcheck_start_local()."
            )
        raise RegCheckError(
            "The RegCheck server rejected your API token (401 Unauthorized).\n"
            "Check that REGCHECK_API_TOKEN in your .Renviron is a current key "
            "(rc_live_...) from your RegCheck profile page.\n"
            f"See {_BOOK} for details."
        )
    if resp.status_code == 404:
        advice = (
            "Stop it and start the current version with regcheck_start_local()."
            if client == "ollama"
            else "RegCheck may have changed; look for a newer version of metacheck."
        )
        raise RegCheckError(
            f"The server at {url} does not have the address /api/v1/compare. {advice}"
        )
    if resp.status_code >= 400:
        raise _http_error(resp)
    return resp_body_json(resp)


def _regcheck_poll(
    url: str, api_token: str, task_id: str, poll_interval: float = 5, timeout: float = 3600
) -> Any:
    """Poll a RegCheck task until it completes (port of ``.regcheck_poll()``).

    Returns the task result (a dict with an ``items`` list).
    """
    from metacheck import http
    from metacheck.db._utils import resp_body_json

    def get_json(what: str) -> Any:
        address = f"{url}/api/v1/{what}/{task_id}"
        resp = http.request(
            "GET",
            address,
            headers={"Authorization": f"Bearer {api_token}"},
            max_tries=4,
            retry_statuses=(429, 503),
            retry_on_failure=False,
            cache=False,
        )
        if resp is None:
            raise RegCheckError(f"Failed to perform HTTP request to {address}.")
        if resp.status_code >= 400:
            raise _http_error(resp)
        return resp_body_json(resp)

    deadline = time.monotonic() + timeout
    while True:
        http.sleep(poll_interval)
        status = get_json("status")
        state = str(_or_default(field(status, "state"), "unknown")).lower()
        if state == "success":
            message("RegCheck comparison complete.")
            return field(get_json("reports"), "result")
        if state == "failure":
            msg = _or_default(field(status, "status"), "unknown error")
            raise RegCheckError(f"RegCheck comparison failed: {msg}")
        if time.monotonic() > deadline:
            raise RegCheckError(f"Timed out waiting for RegCheck task {task_id}")
        done = _or_default(field(status, "processed_dimensions"), 0)
        total = _or_default(field(status, "total_dimensions"), 0)
        message(f"RegCheck running ({done}/{total} dimensions)")


def _or_default(value: Any, default: Any) -> Any:
    """R's ``value %||% default`` (only ``NULL`` is replaced)."""
    return default if value is None else value


def regcheck_tidy(result: Any) -> pd.DataFrame:
    """Tidy a raw RegCheck result into a data frame (port of ``regcheck_tidy()``).

    One row per compared dimension with columns ``dimension``,
    ``deviation_judgement``, ``paper_summary``, ``prereg_summary``,
    ``deviation_information``, ``paper_quotes`` and ``prereg_quotes``;
    missing fields are ``NA``.
    """
    import pandas as pd

    items = field(result, "items") or []
    if isinstance(items, dict):
        items = list(items.values())
    data: dict[str, list[Any]] = {col: [] for col, _ in _TIDY_COLUMNS}
    for item in items:
        for col, key in _TIDY_COLUMNS:
            value = field(item, key)
            if isinstance(value, list | dict):
                value = paste_unlist(value, collapse="; ")
            data[col].append(value)
    return pd.DataFrame(
        {col: pd.array(values, dtype="string") for col, values in data.items()},
        index=pd.RangeIndex(len(items)),
    )


def regcheck_compare(
    paper_text: Any,
    prereg_text: str | None = None,
    registration_id: str | None = None,
    client: str | Sequence[str] | None = _CLIENTS,
    base_url: str | None = None,
    api_token: str | None = None,
    dimensions: pd.DataFrame | None = None,
    dimension_set: str | None = None,
    reasoning_effort: str = "medium",
    poll_interval: float = 5,
    timeout: float = 3600,
) -> pd.DataFrame:
    """Compare a preregistration with a paper via RegCheck (port of ``regcheck_compare()``).

    Sends the paper text and the registration text (or a clinical trial
    registration ID) to a RegCheck server, which compares them dimension by
    dimension with an LLM, polls until the comparison completes and returns
    :func:`regcheck_tidy` of the result (the raw result is in
    ``frame.attrs["regcheck_result"]``). Headings on a line of their own in
    *paper_text* help RegCheck to find the right passages.

    By default this uses the RegCheck server on your own computer with Ollama
    (``client="ollama"``, ``http://localhost:8000``, started with
    ``regcheck_start_local()``), so the text only goes to the Ollama server you
    use, and no key is needed. ``"openai"``, ``"claude"``, ``"deepseek"`` or
    ``"qwen"`` use the public RegCheck server instead, which gets the full texts,
    as do the provider of the model and always also OpenAI, whose embedding model
    finds the passages. The report is then kept in your RegCheck account, visible
    only to you; the message at the start gives its address. That server needs
    the key of your RegCheck profile page (``rc_live_...``) in
    ``REGCHECK_API_TOKEN``.

    *dimensions* (columns ``dimension`` and ``definition``) is used instead of
    *dimension_set*, RegCheck's set of dimensions: ``"psychology"``,
    ``"clinical"``, ``"economics"``, ``"preclinical"`` or ``"political_science"``
    (default: ``"clinical"`` with a *registration_id*, else ``"psychology"``). A
    judgement is "yes", "no" or "missing"; another value or an empty one means
    that the model gave no usable judgement.
    """
    from metacheck._r.base import trimws

    client = _match_client(client)
    api_token = _regcheck_token(client, api_token)

    # trimws() strips only [ \t\r\n]
    if not isinstance(paper_text, str) or not trimws(paper_text):
        raise ValueError("paper_text must be a single non-empty string")
    has_prereg = prereg_text is not None and bool(trimws(str(prereg_text)))
    has_reg_id = registration_id is not None and bool(trimws(str(registration_id)))
    if has_prereg == has_reg_id:
        raise ValueError("Provide exactly one of prereg_text or registration_id")
    if dimensions is not None and not {"dimension", "definition"} <= set(dimensions.columns):
        raise ValueError("dimensions must have the columns dimension and definition")

    url = regcheck_base_url(client, base_url)
    created = _regcheck_submit(
        url,
        api_token,
        paper_text=paper_text,
        prereg_text=prereg_text if has_prereg else None,
        registration_id=registration_id if has_reg_id else None,
        client=client,
        dimensions=dimensions,
        dimension_set=dimension_set or ("clinical" if has_reg_id else "psychology"),
        reasoning_effort=reasoning_effort,
    )
    task_id = field(created, "task_id")
    view_url = field(created, "view_url")
    report = f"\nReport: {view_url}" if view_url is not None else ""
    message(f"RegCheck task {task_id} queued on {url}{report}")

    result = _regcheck_poll(
        url, api_token, str(task_id), poll_interval=poll_interval, timeout=timeout
    )
    tidy = regcheck_tidy(result)
    tidy.attrs["regcheck_result"] = result
    return tidy
