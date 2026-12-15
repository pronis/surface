"""A small CalDAV client over httpx: the verbs the calendar mirror and Home's read need.

CalDAV servers differ in details a library would hide and a probe showed (GMX, 2026-11-02):
an XML body without `Content-Type: application/xml; charset=utf-8` is answered 400, and
`MKCALENDAR` works although `Allow` does not list it. Its calendar-query with a time range
returned 16 of 32 resources, where `PROPFIND` at depth 1 lists them all. So this module sends what the server
needs and nothing more, with no dependency beyond httpx.

An address here carries a login (the path of GMX's calendar home holds the account), so an
error names the method and the status or the exception class and never the URL, the user or
the password: httpx puts the request's address in its own messages, which are not used.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import urljoin
from xml.sax.saxutils import escape

import httpx

DAV = "{DAV:}"
CALDAV = "{urn:ietf:params:xml:ns:caldav}"
XML = "application/xml; charset=utf-8"
ICS = "text/calendar; charset=utf-8"
TIMEOUT_S = 30.0

_NS = 'xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"'


class CalDAVError(Exception):
    """A refusal whose text is safe to log: method and status, nothing else."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Client:
    def __init__(self, user: str, password: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(auth=(user, password), transport=transport,
                                  timeout=TIMEOUT_S, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    def request(self, method: str, url: str, body: str | None = None, *,
                content_type: str = XML, headers: dict[str, str] | None = None,
                follow_redirects: bool = False) -> httpx.Response:
        sent = dict(headers or {})
        if body is not None:
            sent["Content-Type"] = content_type
        try:
            r = self._http.request(method, url, content=body.encode("utf-8") if body is not None
                                   else None, headers=sent,
                                   follow_redirects=follow_redirects)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise CalDAVError(f"{method} failed ({exc.__class__.__name__})") from None
        if not 200 <= r.status_code < 300:
            raise CalDAVError(f"{method} answered {r.status_code}", r.status_code)
        return r

    # -- discovery ---------------------------------------------------------------------

    def _propfind(self, url: str, props: str, depth: int,
                  ) -> list[tuple[str, dict[str, ET.Element]]]:
        r = self.request("PROPFIND", url, _propfind_body(props), headers={"Depth": str(depth)})
        return multistatus(r.text)

    def discover(self, server: str) -> str:
        """The calendar home for a server address as typed into a phone (RFC 6764): the
        `.well-known/caldav` redirect is followed for that one request, then the account's
        home is asked of wherever it led. A server without the well-known path is asked directly."""
        if not server.lower().startswith("https://"):
            raise CalDAVError("the CalDAV server address is not https")
        try:
            r = self.request("PROPFIND", server.rstrip("/") + "/.well-known/caldav",
                             _propfind_body("<d:current-user-principal/>"),
                             headers={"Depth": "0"}, follow_redirects=True)
        except CalDAVError:
            return self.principal_home(server)
        if r.url.scheme != "https":
            raise CalDAVError("the CalDAV server redirected away from https")
        return self.principal_home(str(r.url))

    def principal_home(self, url: str) -> str:
        """The calendar home of the account `url` names, or `url` itself when the server
        names none (a server given the collection directly)."""
        found = self._propfind(url, "<d:current-user-principal/><c:calendar-home-set/>", 0)
        for _, props in found:
            if href := _href(props.get(f"{CALDAV}calendar-home-set")):
                return urljoin(url, href)
        for _, props in found:
            if principal := _href(props.get(f"{DAV}current-user-principal")):
                again = self._propfind(urljoin(url, principal), "<c:calendar-home-set/>", 0)
                for _, p in again:
                    if href := _href(p.get(f"{CALDAV}calendar-home-set")):
                        return urljoin(url, href)
        return url

    def list_calendars(self, home: str) -> list[dict]:
        """`{href, name, is_calendar}` for each child of `home`, `home` itself left out."""
        out = []
        for href, props in self._propfind(home, "<d:displayname/><d:resourcetype/>", 1):
            kind = props.get(f"{DAV}resourcetype")
            name = props.get(f"{DAV}displayname")
            is_cal = kind is not None and kind.find(f"{CALDAV}calendar") is not None
            out.append({"href": href, "name": (name.text or "") if name is not None else "",
                        "is_calendar": is_cal})
        return [c for c in out if urljoin(home, c["href"]).rstrip("/") != home.rstrip("/")]

    def mkcalendar(self, url: str, name: str) -> None:
        body = (f'<?xml version="1.0" encoding="utf-8"?><c:mkcalendar {_NS}><d:set><d:prop>'
                f"<d:displayname>{escape(name)}</d:displayname></d:prop></d:set></c:mkcalendar>")
        self.request("MKCALENDAR", url, body)

    # -- resources ---------------------------------------------------------------------

    def etag(self, url: str) -> str | None:
        """The resource's current ETag, or None when it does not exist."""
        try:
            found = self._propfind(url, "<d:getetag/>", 0)
        except CalDAVError as exc:
            if exc.status == 404:
                return None
            raise
        for _, props in found:
            if (tag := props.get(f"{DAV}getetag")) is not None and tag.text:
                return tag.text
        return None

    def put(self, url: str, ics: str, etag: str | None = None) -> str | None:
        """Create (`etag` None: fails when the resource exists) or replace it (`If-Match`).
        Returns the new ETag when the server sends one."""
        guard = {"If-Match": etag} if etag else {"If-None-Match": "*"}
        return self.request("PUT", url, ics, content_type=ICS, headers=guard).headers.get("ETag")

    def delete(self, url: str, etag: str) -> None:
        self.request("DELETE", url, headers={"If-Match": etag})

    def report(self, calendar: str, start: datetime, end: datetime) -> list[tuple[str, str, str]]:
        """`(href, etag, ics text)` of the events overlapping [start, end) (UTC-aware datetimes)."""
        stamp = "%Y%m%dT%H%M%SZ"
        body = (f'<?xml version="1.0" encoding="utf-8"?><c:calendar-query {_NS}>'
                "<d:prop><d:getetag/><c:calendar-data/></d:prop><c:filter>"
                '<c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
                f'<c:time-range start="{start.strftime(stamp)}" end="{end.strftime(stamp)}"/>'
                "</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>")
        r = self.request("REPORT", calendar, body, headers={"Depth": "1"})
        out = []
        for href, props in multistatus(r.text):
            tag, data = props.get(f"{DAV}getetag"), props.get(f"{CALDAV}calendar-data")
            if data is not None and data.text:
                out.append((href, (tag.text or "") if tag is not None else "", data.text))
        return out


def _propfind_body(props: str) -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?><d:propfind {_NS}>'
            f"<d:prop>{props}</d:prop></d:propfind>")


def _href(parent: ET.Element | None) -> str:
    node = parent.find(f"{DAV}href") if parent is not None else None
    return (node.text or "").strip() if node is not None else ""


def multistatus(text: str) -> list[tuple[str, dict[str, ET.Element]]]:
    """`(href, {qualified property name: element})` per response, properties answered 2xx only."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise CalDAVError("the server's XML did not parse") from None
    out = []
    for resp in root.iter(f"{DAV}response"):
        props: dict[str, ET.Element] = {}
        for stat in resp.findall(f"{DAV}propstat"):
            code = (stat.findtext(f"{DAV}status") or "200").split()
            if len(code) > 1 and not code[1].startswith("2"):
                continue
            for prop in stat.findall(f"{DAV}prop"):
                props.update({child.tag: child for child in prop})
        out.append(((resp.findtext(f"{DAV}href") or "").strip(), props))
    return out
