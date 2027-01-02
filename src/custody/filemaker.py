"""A small client for the FileMaker Data API, with only what a custody log needs.

It logs in, reads records and adds them. It can't change or delete one, because
entries in the log are never changed.

Claris describes the API at https://help.claris.com/en/data-api-guide/.
"""

from __future__ import annotations

import json
import re
from base64 import b64encode
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from ssl import SSLContext
from types import TracebackType
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

_OK = "0"
_NO_SUCH_RECORD = "101"
_NOTHING_FOUND = "401"
_NOT_UNIQUE = "504"
_TOKEN_EXPIRED = "952"

_HERE = ("127.0.0.1", "::1", "localhost")
# Each of these means something in a FileMaker find. The help pages list all but the
# backslash itself and "~", which only matters in fields that are indexed as Japanese.
_OPERATORS = re.compile(r'[\\@*#?!=<>"~]')


class FileMakerError(Exception):
    """FileMaker answered with an error. ``code`` is its own number for it."""

    def __init__(self, code: str | None, message: str) -> None:
        super().__init__(message if code is None else f"FileMaker error {code}: {message}")
        self.code = code


class NotUnique(FileMakerError):
    """A field that must be unique already holds this value in another record."""


class NoAnswer(FileMakerError):
    """The server couldn't be reached, or stopped before it answered.

    A record that was being added may be there all the same. Look before adding it
    again.
    """

    def __init__(self, message: str) -> None:
        super().__init__(None, message)


@dataclass(frozen=True, slots=True)
class Record:
    record_id: str
    fields: dict[str, Any]


class FileMaker:
    """One session with one database. Use it in a ``with`` block, so that it logs out.

    FileMaker ends a session after 15 quiet minutes. The client then logs in again by
    itself. One client is for one thread.
    """

    def __init__(
        self,
        server: str,
        database: str,
        account: str,
        password: str,
        *,
        timeout: float = 30.0,
        tls: SSLContext | None = None,
    ) -> None:
        """``server`` is an address such as ``https://fms.example.com``.

        ``tls`` is for a server whose certificate comes from your own company. Plain
        http is refused, except to this same computer, because the password travels
        with the login.
        """
        address = urlsplit(server)
        extras = (address.path.strip("/"), address.query, address.fragment, address.username)
        if not address.hostname or any(extras):
            raise ValueError("the server must look like https://fms.example.com")
        if address.scheme != "https" and not (
            address.scheme == "http" and address.hostname in _HERE
        ):
            raise ValueError("the server must use https, because the password goes to it")
        self._secure = address.scheme == "https"
        self._host, self._port = address.hostname, address.port
        self._base = f"/fmi/data/vLatest/databases/{quote(database, safe='')}"
        self._login = b64encode(f"{account}:{password}".encode()).decode("ascii")
        self._timeout = timeout
        self._tls = tls
        self._token: str | None = None

    def __enter__(self) -> FileMaker:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Log out. A server allows only so many sessions, so don't leave them open."""
        token, self._token = self._token, None
        if token is not None:
            with suppress(FileMakerError):  # It ends by itself after 15 minutes.
                self._send("DELETE", f"/sessions/{quote(token, safe='')}", None, None)

    def find(self, layout: str, where: Mapping[str, str], *, page_size: int = 100) -> list[Record]:
        """Every record whose text fields hold exactly these values.

        FileMaker's own exact find ignores upper and lower case, and S-1a and S-1A are
        two samples. So what comes back is compared once more here.
        """
        if not where:
            raise ValueError("say what to look for")
        query = {name: f"=={_literal(value)}" for name, value in where.items()}
        path = f"/layouts/{quote(layout, safe='')}/_find"
        found: list[Record] = []
        offset = 1
        while True:
            body = {"query": [query], "offset": str(offset), "limit": str(page_size)}
            try:
                page = self._call("POST", path, body).get("data", [])
            except FileMakerError as error:
                if error.code != _NOTHING_FOUND:
                    raise
                page = []
            found += [Record(str(row["recordId"]), dict(row["fieldData"])) for row in page]
            if len(page) < page_size:
                break
            offset += page_size
        return [r for r in found if all(r.fields.get(name) == v for name, v in where.items())]

    def all(self, layout: str, sort: str, *, page_size: int = 1000) -> list[Record]:
        """Every record of a layout, sorted by one field, lowest first."""
        path = f"/layouts/{quote(layout, safe='')}/records"
        order = json.dumps([{"fieldName": sort, "sortOrder": "ascend"}])
        found: list[Record] = []
        while True:
            wanted = {"_offset": len(found) + 1, "_limit": page_size, "_sort": order}
            try:
                page = self._call("GET", f"{path}?{urlencode(wanted)}", None).get("data", [])
            except FileMakerError as error:
                # The guide doesn't say how an empty table or a page past the end answers.
                # Both of these codes mean that there is nothing there.
                if error.code not in (_NOTHING_FOUND, _NO_SUCH_RECORD):
                    raise
                page = []
            found += [Record(str(row["recordId"]), dict(row["fieldData"])) for row in page]
            if len(page) < page_size:
                return found

    def create(self, layout: str, fields: Mapping[str, str | int]) -> str:
        """Add one record and return FileMaker's ID for it.

        It is sent once. After ``NoAnswer`` nobody knows whether it got there.
        """
        path = f"/layouts/{quote(layout, safe='')}/records"
        return str(self._call("POST", path, {"fieldData": dict(fields)})["recordId"])

    def _call(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        if self._token is not None:
            try:
                return self._send(method, path, body, f"Bearer {self._token}")
            except FileMakerError as error:
                # FileMaker turned the call away at the door, so nothing was done yet
                # and sending it again can't do it twice.
                if error.code != _TOKEN_EXPIRED:
                    raise
        self._token = None
        self._token = str(self._send("POST", "/sessions", {}, f"Basic {self._login}")["token"])
        return self._send(method, path, body, f"Bearer {self._token}")

    def _send(
        self, method: str, path: str, body: dict[str, Any] | None, permit: str | None
    ) -> dict[str, Any]:
        connection = (
            HTTPSConnection(self._host, self._port, timeout=self._timeout, context=self._tls)
            if self._secure
            else HTTPConnection(self._host, self._port, timeout=self._timeout)
        )
        headers = {"Content-Type": "application/json"}
        if permit is not None:
            headers["Authorization"] = permit
        try:
            content = None if body is None else json.dumps(body).encode("ascii")
            connection.request(method, self._base + path, content, headers)
            response = connection.getresponse()
            return _read(response, response.read())
        except (OSError, HTTPException) as error:
            reason = str(error) or type(error).__name__
            raise NoAnswer(f"no answer from {self._host}: {reason}") from error
        finally:
            connection.close()


def _read(response: HTTPResponse, content: bytes) -> dict[str, Any]:
    try:
        answer = json.loads(content)
        message = answer["messages"][0]
        code, text = str(message["code"]), str(message["message"])
        result = answer.get("response", {})
    except (ValueError, LookupError, TypeError, AttributeError):
        # A web server in front of FileMaker answers in HTML when FileMaker is down.
        raise FileMakerError(
            None, f"the server answered, but not as FileMaker does (HTTP {response.status})"
        ) from None
    if code == _NOT_UNIQUE:
        raise NotUnique(code, text)
    if code != _OK:
        raise FileMakerError(code, text)
    return dict(result)


def _literal(value: str) -> str:
    """Write a value so that FileMaker looks for it and doesn't act on it."""
    # ".." makes a range and "//" is today's date. The help pages give no way to write
    # them as plain text, so it is safer to say no than to find the wrong records.
    if not value or ".." in value or "//" in value or not value.isprintable():
        raise ValueError(f"FileMaker can't look for {value!r}")
    return _OPERATORS.sub(lambda match: "\\" + match[0], value)
