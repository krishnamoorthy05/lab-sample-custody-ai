"""A stand-in for FileMaker Server that answers over real HTTP on this computer.

It copies the parts of the Data API that the client uses, as the Claris pages
describe them. It is not FileMaker, so passing against it proves less than a run
against a real server would.
"""

from __future__ import annotations

import json
import re
from base64 import b64decode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

ACCOUNT = ("lab", "pass:wörd")  # a colon and an accent, which often break a login


class FakeFileMaker(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.records: dict[str, list[dict[str, Any]]] = {"Entries": [], "Lab/Samples": []}
        self.unique: set[str] = {"number"}
        self.tokens: set[str] = set()
        self.logins = 0
        self.calls: list[tuple[str, str]] = []
        self.break_next: str | None = None
        """Makes the next call fail: "html", "odd json" or "hang up". The next record that
        is added, and no other call, fails with "save, hang up" or "hang up, don't save"."""
        self.lock = Lock()

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a connection that was dropped on purpose


class _Handler(BaseHTTPRequestHandler):
    server: FakeFileMaker

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._answer("GET")

    def do_POST(self) -> None:
        self._answer("POST")

    def do_DELETE(self) -> None:
        self._answer("DELETE")

    def _answer(self, method: str) -> None:
        fake = self.server
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        fake.calls.append((method, self.path))
        adding = method == "POST" and self.path.endswith("/records")
        broken = None
        if adding or "save" not in (fake.break_next or ""):
            broken, fake.break_next = fake.break_next, None
        if broken == "html":
            return self._write(503, b"<html>Service Unavailable</html>")
        if broken == "odd json":
            return self._write(200, b'{"messages": []}')
        if broken in ("hang up", "hang up, don't save"):
            return self.connection.close()

        database, *rest = (
            urlsplit(self.path).path.removeprefix("/fmi/data/vLatest/databases/").split("/")
        )
        if unquote(database) != "Lab Custody":
            return self._error(500, "802", "Unable to open file")
        if rest[0] == "sessions":
            return self._session(method, rest)
        if self.headers.get("Authorization", "").removeprefix("Bearer ") not in fake.tokens:
            return self._error(401, "952", "Invalid FileMaker Data API token (*)")
        layout = unquote(rest[1])
        if layout not in fake.records:
            return self._error(500, "105", "Layout is missing")
        if rest[2] == "_find":
            return self._find(fake.records[layout], body)
        if method == "GET":
            return self._range(fake.records[layout])
        with fake.lock:
            if body["fieldData"].keys() & fake.unique and any(
                row[name] == body["fieldData"].get(name)
                for row in fake.records[layout]
                for name in fake.unique & row.keys()
            ):
                return self._error(500, "504", "Value in field is not unique, as required")
            fake.records[layout].append(body["fieldData"])
        if broken == "save, hang up":
            return self.connection.close()
        return self._ok({"recordId": str(len(fake.records[layout])), "modId": "0"})

    def _session(self, method: str, rest: list[str]) -> None:
        if method == "DELETE":
            self.server.tokens.discard(rest[1])
            return self._ok({})
        kind, _, secret = self.headers.get("Authorization", "").partition(" ")
        account, _, password = b64decode(secret).decode().partition(":")
        if kind != "Basic" or (account, password) != ACCOUNT:
            return self._error(401, "212", "Invalid user account and/or password")
        self.server.logins += 1
        token = f"token-{self.server.logins}"
        self.server.tokens.add(token)
        return self._ok({"token": token})

    def _range(self, rows: list[dict[str, Any]]) -> None:
        wanted = {name: values[0] for name, values in parse_qs(urlsplit(self.path).query).items()}
        (order,) = json.loads(wanted["_sort"])
        assert order["sortOrder"] == "ascend"
        numbered = [
            {"recordId": str(n), "modId": "0", "fieldData": row, "portalData": {}}
            for n, row in enumerate(rows, start=1)
        ]
        numbered.sort(key=lambda record: str(record["fieldData"][order["fieldName"]]).zfill(9))
        start, size = int(wanted["_offset"]) - 1, int(wanted["_limit"])
        if not numbered[start:]:
            code = "101" if numbered else "401"
            return self._error(500, code, "Record is missing")
        return self._ok({"data": numbered[start : start + size]})

    def _find(self, rows: list[dict[str, Any]], body: dict[str, Any]) -> None:
        wanted = {name: self._plain(text) for name, text in body["query"][0].items()}
        numbered = [
            {"recordId": str(n), "modId": "0", "fieldData": row, "portalData": {}}
            for n, row in enumerate(rows, start=1)
            # Case is ignored, as FileMaker does it.
            if all(str(row[name]).lower() == text.lower() for name, text in wanted.items())
        ]
        start, size = int(body["offset"]) - 1, int(body["limit"])
        if not numbered[start:]:
            return self._error(500, "401", "No records match the request")
        return self._ok({"data": numbered[start : start + size]})

    @staticmethod
    def _plain(text: str) -> str:
        assert text.startswith("=="), "only exact finds are supported here"
        bare = re.sub(r"\\(.)", "", text[2:])
        assert not re.search(r'[\\@*#?!=<>"~]', bare), f"an operator got through: {text}"
        return re.sub(r"\\(.)", r"\1", text[2:])

    def _ok(self, response: dict[str, Any]) -> None:
        body = {"response": response, "messages": [{"code": "0", "message": "OK"}]}
        self._write(200, json.dumps(body).encode())

    def _error(self, status: int, code: str, message: str) -> None:
        body = {"messages": [{"code": code, "message": message}], "response": {}}
        self._write(status, json.dumps(body).encode())

    def _write(self, status: int, content: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)
