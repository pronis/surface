"""An in-memory CalDAV collection behind httpx.MockTransport.

It refuses what GMX refuses (an XML body without the XML content type: 400), honours
If-Match / If-None-Match, and raises AssertionError on any PUT whose body carries an
ATTENDEE or ORGANIZER line: a scheduling server would email those people.
"""

from __future__ import annotations

import re

import httpx

MULTI = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" '
         'xmlns:c="urn:ietf:params:xml:ns:caldav">{}</d:multistatus>')


class FakeCalDAV:
    def __init__(self, collection: str = "/cal/"):
        self.collection = collection
        self.resources: dict[str, tuple[str, str]] = {}  # path -> (etag, body)
        self.log: list[tuple[str, str]] = []
        self.bodies: list[str] = []  # every PUT body
        self._n = 0
        self.transport = httpx.MockTransport(self.handle)

    def seed(self, name: str, body: str = "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n") -> str:
        return self._store(self.collection + name, body)

    def _store(self, path: str, body: str) -> str:
        self._n += 1
        self.resources[path] = (f'"{self._n}"', body)
        return self.resources[path][0]

    def touch(self, name: str) -> None:
        """Change a resource behind the client's back: its ETag moves."""
        self._store(self.collection + name, self.resources[self.collection + name][1])

    def calls(self, method: str) -> list[str]:
        return [p for m, p in self.log if m == method]

    def handle(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        body = request.content.decode("utf-8")
        self.log.append((method, path))
        if body and "application/xml" not in request.headers.get("content-type", "") \
                and method != "PUT":
            return httpx.Response(400)
        if method == "PUT":
            if re.search(r"^(ATTENDEE|ORGANIZER)[;:]", body, re.M | re.I):
                raise AssertionError("a PUT body carries ATTENDEE or ORGANIZER")
            self.bodies.append(body)
            have = self.resources.get(path)
            if request.headers.get("if-none-match") == "*" and have:
                return httpx.Response(412)
            wanted = request.headers.get("if-match")
            if wanted and (not have or have[0] != wanted):
                return httpx.Response(412)
            return httpx.Response(204 if have else 201, headers={"ETag": self._store(path, body)})
        if method == "DELETE":
            have = self.resources.get(path)
            if not have:
                return httpx.Response(404)
            if request.headers.get("if-match") != have[0]:
                return httpx.Response(412)
            del self.resources[path]
            return httpx.Response(204)
        if method == "PROPFIND":
            have = self.resources.get(path)
            if not have:
                return httpx.Response(404)
            tag = (f"<d:response><d:href>{path}</d:href><d:propstat><d:prop><d:getetag>{have[0]}"
                   "</d:getetag></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
                   "</d:response>")
            return httpx.Response(207, text=MULTI.format(tag))
        if method == "REPORT":
            rows = "".join(
                f"<d:response><d:href>{p}</d:href><d:propstat><d:prop><d:getetag>{e}</d:getetag>"
                f"<c:calendar-data>{b}</c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK"
                "</d:status></d:propstat></d:response>" for p, (e, b) in self.resources.items())
            return httpx.Response(207, text=MULTI.format(rows))
        return httpx.Response(405)
