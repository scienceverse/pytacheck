"""Files the replies to the LLM requests of parity cases under the names R looks for.

httptest2 names a recorded reply after a hash of R's request body, so the R side of each case is
run (``record_replies.R``) and sends its requests to a local server, which answers them with
*reply* and writes the reply file and the entry of ``index.json`` (see :mod:`tests.llmreplies`).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from parity.__main__ import _rscript
from tests import llmreplies

ROOT = Path(__file__).resolve().parents[2]

#: the body of a request -> the HTTP status and the JSON of the answer
Reply = Callable[[dict[str, Any]], tuple[int, Any]]


def record(cases: Path, mock_dir: str, reply: Reply, error_file: Callable[[int, Any], str]) -> None:
    """Write the replies of the cases in *cases* that replay *mock_dir*.

    *mock_dir* (relative to the repository) is emptied first. An answer with another status than
    200 is written with *error_file* as a ``.R`` file.
    """
    root = ROOT / mock_dir
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    entries: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            status, answer = reply(json.loads(body))
            text = json.dumps(answer, indent=2, ensure_ascii=False) + "\n"
            name = self.headers["x-mock-path"] + (".json" if status == 200 else ".R")
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text if status == 200 else error_file(status, answer), encoding="utf-8")
            asked = llmreplies.llm_request("POST", self.headers["x-url"], body)
            assert asked is not None
            entries.append({"key": llmreplies.llm_key(asked), "file": name, "request": asked})
            self.send_response(status)
            self.send_header("content-length", str(len(text.encode())))
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        script = ROOT / "tests" / "llm" / "record_replies.R"
        subprocess.run(
            [_rscript(None), str(script), str(cases), mock_dir, str(server.server_port)],
            cwd=ROOT,
            check=True,
        )
        server.shutdown()
    llmreplies.write_index(root, entries)
