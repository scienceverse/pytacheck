from __future__ import annotations

import httpx
import pytest
import respx

from metacheck import http
from tests.httpmock import mock_path, r_digest, replay


def test_r_digest_matches_r() -> None:
    # digest::digest("query=hello&rows=2") in R
    assert r_digest("query=hello&rows=2") == "8a1e7aae5ba13058036107f7db19d3b6"


def test_mock_path_follows_httptest2() -> None:
    req = httpx.Request("GET", "https://api.github.com/repos/scienceverse/metacheck/readme")
    assert mock_path(req) == "api.github.com/repos/scienceverse/metacheck/readme"


def test_replay_recorded_fixture(upstream_dir) -> None:
    with replay("apis"):
        resp = http.request("GET", "https://api.github.com/repos/scienceverse/metacheck/readme")
    assert resp is not None and resp.status_code == 200
    assert resp.json()["name"].lower().startswith("readme")


def test_replay_full_r_response(upstream_dir) -> None:
    with replay("apis"):
        resp = http.request("GET", "https://httpbin.org/status/429", max_tries=1)
    assert resp is not None and resp.status_code == 429


def test_retries_then_succeeds() -> None:
    with respx.mock() as router:
        route = router.get("https://example.org/x").mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(200, json={"ok": 1}),
            ]
        )
        resp = http.request("GET", "https://example.org/x")
    assert resp is not None and resp.json() == {"ok": 1}
    assert route.call_count == 3


def test_rate_limit_reset_is_remembered_and_skippable() -> None:
    with respx.mock() as router:
        router.get("https://limited.example/a").mock(
            return_value=httpx.Response(429, headers={"X-RateLimit-Reset": "3600"})
        )
        with http.skip_on_api_limit():
            first = http.request("GET", "https://limited.example/a")
            assert first is not None and first.status_code == 429
            assert http.host_reset_at("limited.example") is not None
            assert http.request("GET", "https://limited.example/a") is None


@pytest.mark.parametrize("raise_errors", [False, True])
def test_a_reset_later_than_the_longest_wait_is_not_waited_for(raise_errors: bool) -> None:
    with respx.mock() as router, http.longest_wait(60):
        route = router.get("https://api.osf.io/a").mock(
            return_value=httpx.Response(429, headers={"Retry-After": "3600"})
        )
        first = http.request("GET", "https://api.osf.io/a", raise_errors=raise_errors)
        assert first is not None and first.status_code == 429
        if raise_errors:
            with pytest.raises(http.RateLimited):
                http.request("GET", "https://api.osf.io/a", raise_errors=True)
        else:
            assert http.request("GET", "https://api.osf.io/a") is None
        assert route.call_count == 1


def test_the_longest_wait_leaves_a_nearer_reset_as_it_is(
    caplog: pytest.LogCaptureFixture,
) -> None:
    answers = [httpx.Response(429, headers={"Retry-After": "50"}), httpx.Response(200)]
    with respx.mock() as router:
        router.get("https://api.osf.io/b").mock(side_effect=answers)
        with http.longest_wait(60):
            resp = http.request("GET", "https://api.osf.io/b")
        assert resp is not None and resp.status_code == 200
        # and without a limit any reset is waited for, as in R
        assert not http.skips_wait("api.osf.io", http.time.time() + 3600)
    with http.longest_wait(60):
        for _ in range(3):  # logged once
            assert http.skips_wait("api.osf.io", http.time.time() + 3600)
    said = [r.getMessage() for r in caplog.records if r.name.endswith(".http")]
    assert len(said) == 1
    assert "Rate limit reached from api.osf.io, which resets at" in said[0]
    assert "OSF_PAT" in said[0]


def test_the_longest_wait_counts_all_waits_for_a_host(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(http.time, "time", lambda: now[0])
    with http.longest_wait(60):
        assert not http.skips_wait("api.osf.io", 1040)
        assert not http.skips_wait("api.osf.io", 1040)  # another request waits for the same reset
        now[0] = 1040
        assert not http.skips_wait("api.osf.io", 1050)
        now[0] = 1500  # the time between two waits is not a wait
        assert not http.skips_wait("api.osf.io", 1510)
        now[0] = 1510
        assert http.skips_wait("api.osf.io", 1511)
        assert not http.skips_wait("api.github.com", 1560)
    with http.longest_wait(60):  # the next check
        assert not http.skips_wait("api.osf.io", 1560)


def test_a_limit_reached_without_a_key_does_not_hold_up_a_request_with_one() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") == "Bearer mine":
            return httpx.Response(200)
        return httpx.Response(429, headers={"Retry-After": "3600"})

    def ask(headers: dict[str, str]) -> int | None:
        resp = http.request("GET", "https://keys.example/a", headers=headers)
        return None if resp is None else resp.status_code

    with respx.mock() as router, http.longest_wait(60):
        route = router.get("https://keys.example/a").mock(side_effect=answer)
        assert [ask({}), ask({})] == [429, None]
        assert ask({"Authorization": "Bearer mine"}) == 200
        assert [ask({"Authorization": "Bearer other"}) for _ in range(2)] == [429, None]
        assert route.call_count == 3
    assert not any("mine" in key or "other" in key for key in http._host_reset)


def test_sink_reads_only_the_final_answer() -> None:
    seen: list[tuple[int, bytes]] = []

    def sink(resp: httpx.Response) -> None:
        seen.append((resp.status_code, b"".join(resp.iter_bytes())))

    with respx.mock() as router:
        route = router.get("https://example.org/s").mock(
            side_effect=[httpx.Response(503, content=b"busy"), httpx.Response(200, content=b"ok")]
        )
        resp = http.request("GET", "https://example.org/s", sink=sink)
    assert resp is not None and resp.status_code == 200 and route.call_count == 2
    assert seen == [(200, b"ok")]
    assert resp.is_closed


def test_a_sink_is_not_given_the_answer_that_ran_out_of_tries() -> None:
    called: list[int] = []
    with respx.mock() as router:
        route = router.get("https://example.org/s").mock(return_value=httpx.Response(503))
        resp = http.request("GET", "https://example.org/s", sink=lambda r: called.append(1))
    assert resp is not None and resp.status_code == 503
    assert route.call_count == 5 and called == [] and resp.is_closed


def test_a_connection_that_drops_in_the_body_is_a_failed_try() -> None:
    attempts: list[int] = []

    def sink(resp: httpx.Response) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ReadError("connection reset")

    with respx.mock() as router:
        route = router.get("https://example.org/s").respond(200, content=b"ok")
        resp = http.request("GET", "https://example.org/s", sink=sink)
    assert resp is not None and resp.status_code == 200
    assert route.call_count == 2 and len(attempts) == 2


def test_an_exception_of_the_sink_ends_the_request() -> None:
    def sink(resp: httpx.Response) -> None:
        raise ValueError("too big")

    with respx.mock() as router:
        route = router.get("https://example.org/s").respond(200, content=b"ok")
        with pytest.raises(ValueError, match="too big"):
            http.request("GET", "https://example.org/s", sink=sink)
    assert route.call_count == 1


def test_is_transient_decides_which_answers_are_retried() -> None:
    with respx.mock() as router:
        route = router.get("https://example.org/t").mock(
            side_effect=[httpx.Response(403), httpx.Response(404), httpx.Response(503)]
        )
        resp = http.request(
            "GET", "https://example.org/t", is_transient=lambda r: r.status_code in (403, 404)
        )
    assert resp is not None and resp.status_code == 503  # not in the predicate: final
    assert route.call_count == 3


def test_connection_failures_are_retried_unless_told_not_to() -> None:
    with respx.mock() as router:
        route = router.get("https://down.example/a").mock(side_effect=httpx.ConnectError("refused"))
        assert http.request("GET", "https://down.example/a") is None
        assert route.call_count == 5
        route.reset()
        assert http.request("GET", "https://down.example/a", retry_on_failure=False) is None
        assert route.call_count == 1


def test_raise_errors_raises_the_last_connection_failure() -> None:
    with respx.mock() as router:
        route = router.get("https://down.example/b").mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(httpx.ConnectError, match="refused"):
            http.request("GET", "https://down.example/b", raise_errors=True, max_tries=2)
        assert route.call_count == 2


def test_raise_errors_names_a_request_that_was_skipped() -> None:
    http._record_reset("skipped.example", http.time.time() + 3600)
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://skipped.example/a").respond(200)
        with http.skip_on_api_limit():
            with pytest.raises(http.RateLimited):
                http.request("GET", "https://skipped.example/a", raise_errors=True)
            assert http.request("GET", "https://skipped.example/a") is None
    assert route.call_count == 0


def test_an_exhausted_bucket_on_a_retried_403_is_remembered() -> None:
    # GitHub answers a spent quota with 403 and these headers, not 429
    reset = str(int(http.time.time()) + 3600)
    spent = httpx.Response(403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset})
    with respx.mock() as router:
        route = router.get("https://api.github.example/a").mock(return_value=spent)
        with http.skip_on_api_limit():
            resp = http.request(
                "GET", "https://api.github.example/a", is_transient=lambda r: r.status_code == 403
            )
    assert resp is not None and resp.status_code == 403 and route.call_count == 1
    assert http.host_reset_at("api.github.example") is not None


def test_a_known_reset_is_waited_for_once_and_announced(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    said: list[str] = []
    monkeypatch.setattr(http, "sleep", slept.append)
    monkeypatch.setattr("metacheck.utils.message", lambda *parts: said.append("".join(parts)))
    reset = str(int(http.time.time()) + 120)
    with respx.mock() as router:
        route = router.get("https://slow.example/a").mock(
            side_effect=[
                httpx.Response(429, headers={"RateLimit-Reset": reset}),
                httpx.Response(200),
            ]
        )
        resp = http.request("GET", "https://slow.example/a")
    assert resp is not None and resp.status_code == 200 and route.call_count == 2
    assert len(slept) == 1 and 115 < slept[0] <= 121
    assert len(said) == 1 and "Rate limit reached from slow.example; waiting 2.0 min" in said[0]


def _hops(router: respx.MockRouter) -> respx.Route:
    """``a.example/f`` redirects to ``b.example/g``; the second hop is a recorded route."""
    router.get("https://a.example/f").respond(302, headers={"Location": "https://b.example/g"})
    return router.get("https://b.example/g").respond(200, content=b"data")


def test_httpx_drops_the_token_when_a_redirect_leaves_the_host() -> None:
    headers = {"Authorization": "Bearer secret"}
    with respx.mock() as router:
        second = _hops(router)
        assert http.request("GET", "https://a.example/f", headers=headers) is not None
        assert "authorization" not in second.calls.last.request.headers
        second.reset()
        resp = http.request("GET", "https://a.example/f", headers=headers, sink=lambda r: r.read())
        assert resp is not None and resp.status_code == 200
        assert "authorization" not in second.calls.last.request.headers


def test_resend_headers_keeps_the_token_on_every_hop() -> None:
    headers = {"Authorization": "Bearer secret", "Accept": "application/json"}
    with respx.mock() as router:
        second = _hops(router)
        got: list[bytes] = []
        resp = http.request(
            "GET",
            "https://a.example/f",
            headers=headers,
            resend_headers=True,
            sink=lambda r: got.append(r.read()),
        )
    assert resp is not None and resp.status_code == 200 and got == [b"data"]
    sent = second.calls.last.request.headers
    assert sent["authorization"] == "Bearer secret" and sent["accept"] == "application/json"


def test_resend_headers_follows_a_303_with_a_get_and_stops_at_a_loop() -> None:
    with respx.mock() as router:
        router.post("https://a.example/p").respond(303, headers={"Location": "https://b.example/g"})
        done = router.get("https://b.example/g").respond(200, content=b"x")
        resp = http.request("POST", "https://a.example/p", content=b"body", resend_headers=True)
    assert resp is not None and resp.status_code == 200 and done.call_count == 1
    with respx.mock() as router:
        router.get("https://a.example/loop").respond(302, headers={"Location": "/loop"})
        resp = http.request("GET", "https://a.example/loop", resend_headers=True, max_tries=1)
    assert resp is not None and resp.status_code == 302  # 20 hops, then the redirect is the answer


def test_batch_query_aligns_results() -> None:
    with respx.mock() as router:
        router.get("https://example.org/1").mock(return_value=httpx.Response(200, json=1))
        router.get("https://example.org/2").mock(return_value=httpx.Response(404))
        out = http.batch_query(
            ["https://example.org/1", "not a url", "https://example.org/2"], msg=None
        )
    assert [r.status_code if r is not None else None for r in out] == [200, None, 404]


def test_batch_query_waits_between_batches_only(monkeypatch: pytest.MonkeyPatch) -> None:
    # metacheck d52b3fd: no courtesy delay after the last batch, so a
    # single-URL lookup does not wait for nothing
    slept: list[float] = []
    monkeypatch.setattr(http, "sleep", lambda s: slept.append(s))
    with respx.mock() as router:
        router.get(url__startswith="https://example.org/").mock(return_value=httpx.Response(200))
        assert len(http.batch_query(["https://example.org/a"], msg=None, delay=2)) == 1
        assert slept == []
        urls = [f"https://example.org/{i}" for i in range(3)]
        assert len(http.batch_query(urls, batch_size=2, msg=None, delay=1)) == 3
        assert slept == [1]
        urls = [f"https://example.org/{i}" for i in range(4)]
        assert len(http.batch_query(urls, batch_size=2, msg=None, delay=1)) == 4
        assert slept == [1, 1]


def _json_response(body: bytes, content_type: str | None) -> httpx.Response:
    headers = {} if content_type is None else {"Content-Type": content_type}
    request = httpx.Request("GET", "https://api.example.org/x")
    return httpx.Response(200, content=body, headers=headers, request=request)


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json",
        "application/json; charset=utf-8",
        "Application/JSON",  # media types are case-insensitive (httr2's check is not: U152)
        "APPLICATION/JSON;CHARSET=UTF-8",
        "application/vnd.api+json",
        "application/problem+JSON",
    ],
)
def test_resp_json_accepts_json_content_types(content_type: str) -> None:
    resp = _json_response(b'{"data": [1, "\\u00e9"]}', content_type)
    assert http.resp_json(resp) == {"data": [1, "\u00e9"]}


@pytest.mark.parametrize("content_type", ["text/html", "text/plain", "application/xml", None, ""])
def test_resp_json_refuses_other_content_types(content_type: str | None) -> None:
    resp = _json_response(b'{"data": 1}', content_type)
    with pytest.raises(ValueError, match="content type"):
        http.resp_json(resp)
    assert http.resp_json(resp, check_type=False) == {"data": 1}


def test_resp_json_parses_with_the_shared_parser() -> None:
    body = b'\xef\xbb\xbf{"a": "\\ud800", "n": 18446744073709551616}'
    assert http.resp_json(_json_response(body, "application/json")) == {
        "a": "\ufffd",
        "n": 1.8446744073709552e19,
    }


def test_resp_json_errors() -> None:
    with pytest.raises(ValueError, match="empty body"):
        http.resp_json(_json_response(b"", "application/json"))
    with pytest.raises(ValueError):
        http.resp_json(_json_response(b"<html></html>", "application/json"))
    # a response built without a request still gets a clear message
    with pytest.raises(ValueError, match="got content type 'text/html'"):
        http.resp_json(httpx.Response(200, content=b"{}", headers={"Content-Type": "text/html"}))


def test_resp_json_of_a_mocked_request() -> None:
    with respx.mock() as router:
        router.get("https://example.org/j").mock(return_value=httpx.Response(200, json={"ok": 1}))
        resp = http.request("GET", "https://example.org/j")
    assert resp is not None and http.resp_json(resp) == {"ok": 1}


def test_batch_query_sliding_window_overlaps_without_wave_barrier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    slept: list[float] = []
    monkeypatch.setattr(http, "sleep", lambda s: slept.append(s))
    barrier = threading.Barrier(2)

    def handler(request: httpx.Request) -> httpx.Response:
        idx = int(request.url.path.rsplit("/", 1)[-1])
        # With batch_size=2 and throttle_capacity=10, request 2 must start
        # even while request 0 is still waiting on the barrier with request 2.
        if idx in (0, 2):
            barrier.wait(timeout=5)
        return httpx.Response(200, json={"idx": idx})

    with respx.mock() as router:
        router.get(url__startswith="https://example.org/item/").mock(side_effect=handler)
        urls = [f"https://example.org/item/{i}" for i in range(4)]
        out = http.batch_query(urls, batch_size=2, delay=2, throttle_capacity=10, msg=None)
    assert [r.json()["idx"] for r in out if r is not None] == [0, 1, 2, 3]
    # Throttled sliding window skips the fixed inter-batch courtesy sleep
    assert slept == []


def test_throttle_observe_adapts_to_rate_limit_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    slept: list[float] = []
    monkeypatch.setattr(http.time, "monotonic", lambda: now[0])

    def fake_sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    monkeypatch.setattr(http, "sleep", fake_sleep)
    th = http.Throttle(capacity=10, fill_time_s=1)
    # Crossref-style headers: 2 requests per 1s
    resp = httpx.Response(
        200,
        headers={"X-Rate-Limit-Limit": "2", "X-Rate-Limit-Interval": "1s"},
    )
    th.observe("api.crossref.org", resp)
    # 3 rapid acquires should exhaust the 2-token bucket and sleep ~0.5s
    th.acquire("api.crossref.org")
    th.acquire("api.crossref.org")
    th.acquire("api.crossref.org")
    assert any(s >= 0.45 for s in slept)

    # Low remaining + Retry-After pauses the next acquire on that realm
    slept.clear()
    th.observe(
        "api.example.org",
        httpx.Response(200, headers={"X-RateLimit-Remaining": "0", "Retry-After": "3"}),
    )
    th.acquire("api.example.org")
    assert slept and slept[0] >= 2.9


def test_request_session_coalesces_across_request_and_batch_query() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        auth = request.headers.get("authorization", "anon")
        return httpx.Response(200, json={"auth": auth, "calls": calls})

    with respx.mock() as router:
        router.get("https://example.org/shared").mock(side_effect=handler)
        with http._request_session():
            r1 = http.batch_query(
                ["https://example.org/shared"],
                req_func=lambda spec: {
                    **spec,
                    "headers": {"Accept": "application/json", "X-Custom": "1"},
                },
                throttle_capacity=10,
                msg=None,
            )[0]
            r2 = http.request(
                "GET",
                "https://example.org/shared",
                headers={"x-custom": "1", "accept": "application/json"},
                timeout=5,
            )
            r3 = http.request(
                "GET",
                "https://example.org/shared",
                headers={"Authorization": "Bearer secret"},
            )
    assert r1 is not None and r2 is not None and r3 is not None
    assert r1.json() == {"auth": "anon", "calls": 1}
    assert r2.json() == {"auth": "anon", "calls": 1}
    assert r3.json() == {"auth": "Bearer secret", "calls": 2}
    assert calls == 2


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/secret",
        "http://127.255.255.254/secret",
        "http://10.0.0.1/internal",
        "http://172.16.0.1/internal",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/zero",
        "http://[::1]/loopback",
        "http://[fc00::1]/ula",
        "http://[fe80::1]/linklocal",
        "http://[::ffff:127.0.0.1]/mapped",
        "http://[::ffff:169.254.169.254]/mapped-meta",
        "http://localhost/admin",
        "http://sub.localhost/admin",
        "http://printer.local/status",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://2130706433/decimal-loopback",
        "http://0x7f000001/hex-loopback",
        "file:///etc/passwd",
    ],
)
def test_check_public_url_blocks_private_loopback_metadata_and_local(bad_url: str) -> None:
    with pytest.raises(http.UnsafeURLError):
        http.check_public_url(bad_url, resolve=False)
    with pytest.raises(http.UnsafeURLError):
        http.check_public_url(bad_url, resolve=True)


def test_check_public_url_validates_dns_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def fake_private(*_args: object, **_kwargs: object) -> list[object]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]

    def fake_public(*_args: object, **_kwargs: object) -> list[object]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_private)
    with pytest.raises(http.UnsafeURLError, match=r"169\.254\.169\.254"):
        http.check_public_url("https://rebind.example/data")

    monkeypatch.setattr(socket, "getaddrinfo", fake_public)
    http.check_public_url("https://public.example/data")


def test_safe_request_blocks_direct_and_redirect_ssrf(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    # Offline mock transports must not perform real DNS lookups while still enforcing SSRF checks.
    def fail_dns(*_args: object, **_kwargs: object) -> list[object]:
        raise AssertionError("safe_request leaked a live DNS lookup under a mock transport")

    monkeypatch.setattr(socket, "getaddrinfo", fail_dns)

    with respx.mock(assert_all_called=False) as router:
        loopback = router.get("http://127.0.0.1/secret").mock(
            return_value=httpx.Response(200, text="secret")
        )
        metadata = router.get("http://169.254.169.254/latest/meta-data/").mock(
            return_value=httpx.Response(200, text="iam-creds")
        )
        router.get("https://public.example/redir").mock(
            return_value=httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})
        )
        router.get("https://public.example/ok").mock(
            return_value=httpx.Response(302, headers={"Location": "https://cdn.example/file"})
        )
        router.get("https://cdn.example/file").mock(return_value=httpx.Response(200, text="ok"))
        local_llm = router.get("http://127.0.0.1:11434/v1/models").mock(
            return_value=httpx.Response(200, json={"data": []})
        )

        with pytest.raises(http.UnsafeURLError):
            http.safe_request("GET", "http://127.0.0.1/secret")
        with pytest.raises(http.UnsafeURLError):
            http.safe_request("GET", "http://169.254.169.254/latest/meta-data/")
        with pytest.raises(http.UnsafeURLError):
            http.safe_request("GET", "https://public.example/redir")
        assert loopback.call_count == 0
        assert metadata.call_count == 0

        # Public -> public redirect succeeds.
        ok = http.safe_request("GET", "https://public.example/ok")
        assert ok is not None and ok.text == "ok"

        # Explicit local endpoints (local bibr / ollama) using http.request() still work.
        local = http.request("GET", "http://127.0.0.1:11434/v1/models")
        assert local is not None and local.status_code == 200
        assert local_llm.call_count == 1


def test_skips_wait_is_thread_safe_under_concurrency(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import contextvars
    import threading
    from concurrent.futures import ThreadPoolExecutor

    now = http.time.time()
    barrier = threading.Barrier(16)

    def probe() -> bool:
        barrier.wait(5)
        return http.skips_wait("api.osf.io", now + 3600)

    with http.longest_wait(60):
        with ThreadPoolExecutor(max_workers=16) as pool:
            futs = [pool.submit(contextvars.copy_context().run, probe) for _ in range(16)]
            results = [f.result() for f in futs]
    assert all(results)
    said = [r.getMessage() for r in caplog.records if r.name.endswith(".http")]
    assert len(said) == 1
