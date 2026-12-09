"""The download over real sockets: the TLS checks of a pinned connection, the deadline while a
host trickles its answer, and the proxy that is named to the client."""

from __future__ import annotations

import contextlib
import datetime
import io
import socket
import ssl
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from metacheck import http
from metacheck.datapackage import PackageError, RepositoryLink, fetch_archive, parse_link
from metacheck.datapackage import _remote as remote

_REAL_GETADDRINFO = socket.getaddrinfo
NAME = "codeload.github.com"
LINK = RepositoryLink(
    "github", "https://github.com/o/repo", "repo", f"https://{NAME}/o/repo/zip/refs/heads/main"
)


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("repo/README.md", "# A study\n")
    return buffer.getvalue()


#: the archive the server sends, made once: a zip made in another second differs in its stamps
ZIP = _zip_bytes()


# -- a local certificate authority ----------------------------------------------------------------


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


class _CA:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pytacheck test CA")])
        now = datetime.datetime.now(datetime.UTC)
        self.cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    key_cert_sign=True,
                    crl_sign=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(self.key.public_key()), critical=False
            )
            .sign(self.key, hashes.SHA256())
        )
        self.pem = folder / "ca.pem"
        self.pem.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))

    def issue(self, dns_name: str) -> Path:
        """A server certificate for *dns_name* only (no address in it), with its key."""
        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, dns_name)]))
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(dns_name)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                critical=False,
            )
            .sign(self.key, hashes.SHA256())
        )
        path = self.folder / f"{dns_name}.pem"
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + _key_pem(key))
        return path


# -- a local server ---------------------------------------------------------------------------


class _Server:
    """A server on a loopback port that answers each connection with *answer*, over TLS when
    given a certificate; it notes the names asked for (SNI), the requests and the bytes sent."""

    def __init__(self, answer: Callable[[_Server, socket.socket], None], cert: Path | None) -> None:
        self.answer = answer
        self.names: list[str | None] = []
        self.requests: list[bytes] = []
        self.connections = 0
        self.sent = 0
        self.context: ssl.SSLContext | None = None
        if cert is not None:
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.context.load_cert_chain(cert)
            self.context.sni_callback = lambda _sock, name, _ctx: self.names.append(name)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        conn.settimeout(10)
        with contextlib.suppress(OSError):
            if self.context is not None:
                conn = self.context.wrap_socket(conn, server_side=True)
            self.answer(self, conn)
        with contextlib.suppress(OSError):
            conn.close()

    def read_request(self, conn: socket.socket) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data:
            piece = conn.recv(4096)
            if not piece:
                break
            data += piece
        self.requests.append(data)
        return data

    def close(self) -> None:
        self._stop.set()
        self.sock.close()


def _serve_zip(server: _Server, conn: socket.socket) -> None:
    server.read_request(conn)
    body = ZIP
    conn.sendall(
        b"HTTP/1.1 200 OK\r\nContent-Type: application/zip\r\nConnection: close\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )


def _trickle_headers(server: _Server, conn: socket.socket) -> None:
    server.read_request(conn)
    conn.sendall(b"HTTP/1.1 200 OK\r\n")
    for _ in range(400):  # a header byte every 50 ms: 20 seconds in all
        conn.sendall(b"X")
        server.sent += 1
        time.sleep(0.05)


def _refuse_connect(server: _Server, conn: socket.socket) -> None:
    server.read_request(conn)
    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")


@pytest.fixture
def ca(tmp_path: Path) -> _CA:
    folder = tmp_path / "ca"
    folder.mkdir()
    return _CA(folder)


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., _Server]]:
    """Start a server; the link's name is looked up as the loopback address (which counts as
    public here), and a pinned connection goes to the server's port."""
    servers: list[_Server] = []

    def start(answer: Callable[[_Server, socket.socket], None], cert: Path | None) -> _Server:
        server = _Server(answer, cert)
        servers.append(server)
        real_pin = remote._pin_url

        def pin(url: str, address: str) -> tuple[str, str]:
            pinned, host = real_pin(url, address)
            return pinned.replace(f"//{address}/", f"//{address}:{server.port}/", 1), host

        monkeypatch.setattr(remote, "_pin_url", pin)
        return server

    yield start
    for server in servers:
        server.close()


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No proxy, the link's name at the loopback address, and no other name looked up."""
    for name in (
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "HTTP_PROXY",
        "http_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)

    def lookup(host: str, port: Any, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        if host == "127.0.0.1":
            return _REAL_GETADDRINFO(host, port, *args, **kwargs)
        if host == NAME:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        raise OSError(f"the tests do not look up {host}")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(remote, "_public", lambda address: address == "127.0.0.1")
    http.close_client()
    yield
    http.close_client()


# -- the certificate of a pinned connection is checked for the link's name ---------------------


def test_a_pinned_connection_takes_a_certificate_for_the_name(
    ca: _CA, serve: Callable[..., _Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.pem))
    server = serve(_serve_zip, ca.issue(NAME))
    fetched = remote.fetch_archive_info(LINK, tmp_path / "out", credentials=False)
    assert fetched.path.read_bytes() == ZIP
    assert server.names == [NAME]  # asked for by name over a connection to the address
    assert server.requests[0].lower().count(f"host: {NAME}\r\n".encode()) == 1


def test_a_pinned_connection_refuses_a_certificate_for_another_name(
    ca: _CA, serve: Callable[..., _Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.pem))
    server = serve(_serve_zip, ca.issue("other.example"))  # signed by the trusted authority
    with pytest.raises(PackageError) as exc_info:
        remote.fetch_archive_info(LINK, tmp_path / "out", credentials=False)
    assert exc_info.value.code == "unreachable"
    assert server.connections >= 1  # it was reached, and nothing was asked of it
    assert server.requests == []


def test_a_pinned_connection_refuses_a_certificate_no_trusted_authority_signed(
    ca: _CA, serve: Callable[..., _Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.pem))
    server = serve(_serve_zip, _CA(other).issue(NAME))
    with pytest.raises(PackageError) as exc_info:
        remote.fetch_archive_info(LINK, tmp_path / "out", credentials=False)
    assert exc_info.value.code == "unreachable"
    assert server.connections >= 1 and server.requests == []


# -- the deadline reaches a read that is waiting -----------------------------------------------


def test_the_deadline_ends_a_download_whose_headers_trickle_in(
    ca: _CA, serve: Callable[..., _Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.pem))
    server = serve(_trickle_headers, ca.issue(NAME))
    with pytest.raises(PackageError, match="took too long") as exc_info:
        remote.fetch_archive_info(LINK, tmp_path / "out", timeout=1.0, credentials=False)
    assert exc_info.value.code == "unreachable"
    assert len(server.requests) == 1
    # shut down at the deadline (about 20 bytes in), not after the 400 the host would send
    assert server.sent < 200


@pytest.mark.skipif(
    sys.platform != "linux", reason="a full accept queue leaves a connection unanswered on Linux"
)
def test_the_deadline_ends_a_connection_that_is_never_set_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a host that never answers the connection: the connect's own 20 seconds are cut to the
    # time left, since the watchdog reaches a connection only from its TLS handshake on
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(0)
    port = listener.getsockname()[1]
    queued: list[socket.socket] = []
    for _ in range(3):  # fill its queue: the next connection's SYN is not answered
        waiting = socket.socket()
        waiting.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            waiting.connect(("127.0.0.1", port))
        queued.append(waiting)
    real_pin = remote._pin_url

    def pin(url: str, address: str) -> tuple[str, str]:
        pinned, host = real_pin(url, address)
        return pinned.replace(f"//{address}/", f"//{address}:{port}/", 1), host

    monkeypatch.setattr(remote, "_pin_url", pin)
    started = time.monotonic()
    try:
        with pytest.raises(PackageError, match="took too long") as exc_info:
            remote.fetch_archive_info(LINK, tmp_path / "out", timeout=1.0, credentials=False)
    finally:
        for waiting in queued:
            waiting.close()
        listener.close()
    assert exc_info.value.code == "unreachable"
    assert time.monotonic() - started < 8  # not after the 20 seconds of the connect


# -- a proxy named to the client ---------------------------------------------------------------


def test_a_host_the_proxy_is_not_bypassed_for_goes_through_the_proxy(
    serve: Callable[..., _Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = serve(_refuse_connect, None)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
    # urllib does not read this as api.github.com (httpx does): the address check is skipped,
    # so the connection must go through the proxy, never straight to the host
    monkeypatch.setenv("NO_PROXY", "https://api.github.com")
    with pytest.raises(PackageError):
        fetch_archive(parse_link("https://github.com/o/repo"), tmp_path / "out", credentials=False)
    assert proxy.requests
    assert all(req.startswith(b"CONNECT api.github.com:443 ") for req in proxy.requests)
