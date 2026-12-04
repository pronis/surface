"""caldav.py: the verbs, the content type GMX demands, and errors that name no secret."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from pronis_surface import caldav
from tests.support.fake_caldav import FakeCalDAV

PASSWORD = "hunter2-SECRET"
HOME_XML = """<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:response><d:href>/dav/uuid/</d:href><d:propstat><d:prop><d:displayname>root</d:displayname>
<d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status>
</d:propstat></d:response>
<d:response><d:href>/dav/uuid/calendar/</d:href><d:propstat><d:prop>
<d:displayname>My Calendar</d:displayname>
<d:resourcetype><d:collection/><c:calendar/></d:resourcetype></d:prop>
<d:status>HTTP/1.1 200 OK</d:status>
</d:propstat></d:response>
<d:response><d:href>/dav/uuid/Inbox/</d:href><d:propstat><d:prop><d:displayname>Inbox</d:displayname>
<d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status>
</d:propstat></d:response></d:multistatus>"""


def client(handler) -> caldav.Client:
    return caldav.Client("me@example.com", PASSWORD, httpx.MockTransport(handler))


def test_principal_home_follows_the_principal_then_lists_calendars():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers["content-type"]))
        if request.url.path == "/dav/me@example.com/":
            return httpx.Response(207, text='<d:multistatus xmlns:d="DAV:"><d:response>'
                '<d:href>/dav/me@example.com/</d:href><d:propstat><d:prop><d:current-user-principal>'
                "<d:href>/dav/uuid/</d:href></d:current-user-principal></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>")
        if request.method == "PROPFIND" and request.headers["depth"] == "0":
            return httpx.Response(207, text='<d:multistatus xmlns:d="DAV:" xmlns:c='
                '"urn:ietf:params:xml:ns:caldav"><d:response><d:href>/dav/uuid/</d:href><d:propstat>'
                "<d:prop><c:calendar-home-set><d:href>/dav/uuid/</d:href></c:calendar-home-set>"
                "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                "</d:multistatus>")
        return httpx.Response(207, text=HOME_XML)

    c = client(handler)
    home = c.principal_home("https://caldav.example/dav/me@example.com/")
    assert home == "https://caldav.example/dav/uuid/"
    found = c.list_calendars(home)
    assert found, "the listing came back empty"
    assert {x["name"]: x["is_calendar"] for x in found} == {"My Calendar": True, "Inbox": False}
    assert seen and all(ct == caldav.XML for _, _, ct in seen)


def test_principal_home_falls_back_to_the_given_url():
    c = client(lambda r: httpx.Response(207, text='<d:multistatus xmlns:d="DAV:"/>'))
    assert c.principal_home("https://caldav.example/cal/") == "https://caldav.example/cal/"


def test_mkcalendar_sends_name_and_content_type():
    sent = []
    client(lambda r: sent.append(r) or httpx.Response(201)).mkcalendar(
        "https://caldav.example/dav/uuid/hai/", "Work & Co")
    assert sent and sent[0].method == "MKCALENDAR"
    assert sent[0].headers["content-type"] == caldav.XML
    assert "Work &amp; Co" in sent[0].content.decode()


def test_put_guards_create_and_update_and_delete_needs_the_etag():
    fake = FakeCalDAV()
    c = caldav.Client("u", "p", fake.transport)
    url = "https://caldav.example/cal/a.ics"
    etag = c.put(url, "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n")
    assert etag
    with pytest.raises(caldav.CalDAVError) as exc:
        c.put(url, "x")  # create over an existing resource
    assert exc.value.status == 412
    new = c.put(url, "y", etag)
    assert new and new != etag
    with pytest.raises(caldav.CalDAVError):
        c.delete(url, etag)  # stale
    c.delete(url, new)
    assert fake.resources == {}
    assert c.etag(url) is None


def test_report_returns_href_etag_and_ics():
    fake = FakeCalDAV()
    fake.seed("a.ics", "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n")
    c = caldav.Client("u", "p", fake.transport)
    got = c.report("https://caldav.example/cal/", datetime(2026, 11, 1, tzinfo=UTC),
                   datetime(2026, 12, 1, tzinfo=UTC))
    assert got, "the report listed nothing"
    assert got[0][0] == "/cal/a.ics" and got[0][1] == '"1"' and "BEGIN:VCALENDAR" in got[0][2]


def test_errors_name_the_method_and_status_only():
    url = f"https://me%40example.com:{PASSWORD}@caldav.example/dav/me@example.com/"
    with pytest.raises(caldav.CalDAVError) as exc:
        client(lambda r: httpx.Response(401)).principal_home(url)
    assert str(exc.value) == "PROPFIND answered 401"

    def boom(request):
        raise httpx.ConnectError(f"cannot reach {request.url} with {PASSWORD}")

    with pytest.raises(caldav.CalDAVError) as exc:
        client(boom).principal_home(url)
    assert str(exc.value) == "PROPFIND failed (ConnectError)"
    for text in (str(exc.value), repr(exc.value)):
        assert PASSWORD not in text and "example.com" not in text


def test_the_fake_refuses_attendees_so_the_mirror_test_means_something():
    fake = FakeCalDAV()
    c = caldav.Client("u", "p", fake.transport)
    with pytest.raises(AssertionError):
        c.put("https://caldav.example/cal/a.ics",
              "BEGIN:VEVENT\r\nATTENDEE:mailto:a@example.com\r\n")
    with pytest.raises(caldav.CalDAVError) as exc:  # and refuses an XML body sent as text
        c.request("PROPFIND", "https://caldav.example/cal/", "<x/>", content_type="text/plain")
    assert exc.value.status == 400


def test_discover_follows_the_well_known_redirect():
    fake = FakeCalDAV()
    c = caldav.Client("me@example.com", PASSWORD, fake.transport)
    assert c.discover("https://caldav.example/") == "https://caldav.example/home/"
    # the redirect target is logged once for the followed request, once for the home ask
    assert fake.calls("PROPFIND") == ["/.well-known/caldav", "/principals/me/", "/principals/me/"]


def test_discover_falls_back_to_the_server_itself_without_a_well_known_path():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/.well-known/caldav":
            return httpx.Response(404)
        return httpx.Response(207, text='<d:multistatus xmlns:d="DAV:"/>')

    assert client(handler).discover("https://caldav.example") == "https://caldav.example"
    assert seen == ["/.well-known/caldav", "/"]


def test_discover_refuses_http_and_a_redirect_off_https():
    c = client(lambda r: httpx.Response(500))
    with pytest.raises(caldav.CalDAVError, match="not https"):
        c.discover("http://caldav.example")

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(301, headers={"Location": "http://caldav.example/p/"})
        return httpx.Response(207, text='<d:multistatus xmlns:d="DAV:"/>')

    with pytest.raises(caldav.CalDAVError, match="away from https"):
        client(handler).discover("https://caldav.example")
