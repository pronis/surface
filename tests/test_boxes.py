"""Plug-and-play for the owner's inference box: discovery, boxes.json and the key.

tiiny: the `ip` output and the device.json answers below are what third-party client source
says a unit does, not a unit's own.
"""

import asyncio
import json
import stat
import subprocess

import httpx
import pytest

from pronis_surface import boxes

REAL_PEERS = boxes._peers  # conftest swaps the module's own for an empty list
KEY = "0b0c5e4a-1234-4abc-8def-0123456789ab"


def ip_output(*addrs):
    return json.dumps([{"ifname": "x", "addr_info": [
        {"family": "inet", "local": a, "prefixlen": p} for a, p in addrs]}])


def fake_ip(monkeypatch, out):
    monkeypatch.setattr(boxes.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=out))


def network(asked, answers):
    def handle(request):
        asked.append(request.url.host)
        body = answers.get(request.url.host)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)
    return httpx.MockTransport(handle)


def discover(monkeypatch, out, answers):
    monkeypatch.setattr(boxes, "_peers", REAL_PEERS)
    fake_ip(monkeypatch, out)
    asked = []
    real = httpx.AsyncClient
    monkeypatch.setattr(boxes.httpx, "AsyncClient",
                        lambda **kw: real(**{**kw, "transport": network(asked, answers)}))
    return asyncio.run(boxes.discover()), asked


def test_a_slash_30_in_range_is_asked_for_its_other_host(monkeypatch):
    found, asked = discover(monkeypatch, ip_output(("172.16.5.1", 30)),
                            {"172.16.5.2": {"serial_number": "TP-1"}})
    assert found == [{"ip": "172.16.5.2", "serial": "TP-1"}]
    assert asked == ["172.16.5.2"]


def test_other_prefixes_and_ranges_are_never_asked(monkeypatch):
    out = ip_output(("172.16.5.1", 24), ("192.168.1.1", 30), ("10.0.0.1", 30),
                    ("172.32.0.1", 30))
    found, asked = discover(monkeypatch, out, {})
    assert found == [] and asked == []


def test_a_peer_with_no_serial_is_ignored(monkeypatch):
    out = ip_output(("172.16.5.1", 30), ("172.18.0.5", 30))
    found, asked = discover(monkeypatch, out, {
        "172.16.5.2": {"usb": {}}, "172.18.0.6": {"serial_number": ""}})
    assert found == [] and sorted(asked) == ["172.16.5.2", "172.18.0.6"]


def test_a_missing_ip_or_junk_output_finds_nothing(monkeypatch):
    monkeypatch.setattr(boxes, "_peers", REAL_PEERS)

    def gone(*a, **k):
        raise FileNotFoundError("ip")

    monkeypatch.setattr(boxes.subprocess, "run", gone)
    assert boxes._peers() == []
    fake_ip(monkeypatch, "not json")
    assert boxes._peers() == []


def test_the_guard_refuses_an_address_out_of_range():
    import ipaddress
    with pytest.raises(ValueError, match="outside"):
        asyncio.run(boxes._ask(None, ipaddress.ip_address("192.168.1.2")))


def listed():
    return json.loads(boxes.path().read_text())


def refresh_with(monkeypatch, found):
    async def fake():
        return found
    monkeypatch.setattr(boxes, "discover", fake)
    asyncio.run(boxes.refresh())


def test_refresh_names_a_new_serial_tiiny_then_tiiny_2(monkeypatch):
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    assert listed() == {"boxes": {"tiiny": {"url": "http://172.16.5.2", "serial": "A",
                                            **boxes.REST}}}  # fmt: skip
    refresh_with(monkeypatch, [{"ip": "172.16.9.2", "serial": "B"}])
    assert listed()["boxes"]["tiiny-2"] == {"url": "http://172.16.9.2", "serial": "B",
                                            **boxes.REST}  # fmt: skip


def test_refresh_rewrites_a_known_serial_and_keeps_everything_else(monkeypatch):
    boxes.path().write_text(json.dumps({"extra": 1, "boxes": {
        "desk": {"url": "http://172.17.0.2", "serial": "A", "host": "h", "pause_s": 30},
        "gone": {"url": "http://172.20.0.2", "serial": "Z"}}}))
    refresh_with(monkeypatch, [{"ip": "172.19.3.2", "serial": "A"}])
    # A box found again gets the rest it lacked; one the owner set is his; one not found is
    # left as it is.
    assert listed() == {"extra": 1, "boxes": {
        "desk": {"url": "http://172.19.3.2", "serial": "A", "host": "h", "pause_s": 30,
                 "rest_ratio": 1.0},
        "gone": {"url": "http://172.20.0.2", "serial": "Z"}}}


def test_refresh_writes_nothing_when_nothing_changed(monkeypatch):
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    before = boxes.path().stat().st_mtime_ns
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    assert boxes.path().stat().st_mtime_ns == before


def test_refresh_leaves_a_corrupt_file_untouched(monkeypatch):
    boxes.path().write_text("{half")
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    assert boxes.path().read_text() == "{half"


def test_save_key_is_private_from_creation(monkeypatch):
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    boxes.save_key("tiiny", f"  {KEY}\n")
    target = boxes.key_path("tiiny")
    assert target.read_text() == KEY
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_save_key_refuses_an_unknown_name_and_a_junk_key(monkeypatch):
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    with pytest.raises(ValueError, match="No box"):
        boxes.save_key("other", KEY)
    for junk in ("", "short", "has space in it 12345", "x" * 129, "key;rm -rf /"):
        with pytest.raises(ValueError, match="API key"):
            boxes.save_key("tiiny", junk)
    assert not boxes.key_path("tiiny").exists()


def test_save_key_refuses_a_listed_name_that_is_a_path():
    boxes.path().write_text(json.dumps({"boxes": {"../evil": {"url": "http://172.17.0.2"}}}))
    with pytest.raises(ValueError):
        boxes.save_key("../evil", KEY)


def test_state_reports_keyed_and_never_the_key(monkeypatch):
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    assert boxes.state() == [{"name": "tiiny", "url": "http://172.16.5.2", "keyed": False}]
    boxes.save_key("tiiny", KEY)
    got = boxes.state()
    assert got == [{"name": "tiiny", "url": "http://172.16.5.2", "keyed": True}]
    assert KEY not in json.dumps(got)


def test_the_card_handler_answers_with_the_boxes_and_a_refusal_beside_them(monkeypatch):
    from pronis_surface import setup
    from pronis_surface.handlers import setup as card

    async def check(argv=None):
        return {"steps": []}

    monkeypatch.setattr(setup, "read", check)
    refresh_with(monkeypatch, [{"ip": "172.16.5.2", "serial": "A"}])
    refused = asyncio.run(card.save_box_key("tiiny", "no"))
    assert refused["box_error"].startswith("That does not look like an API key")
    assert refused["boxes"] == [{"name": "tiiny", "url": "http://172.16.5.2", "keyed": False}]
    saved = asyncio.run(card.save_box_key("tiiny", KEY))
    assert saved["box_saved"] == "tiiny" and saved["boxes"][0]["keyed"] is True
    assert KEY not in json.dumps(saved)


def _box_env(monkeypatch, tmp_path, names=("tiiny",)):
    f = tmp_path / "boxes.json"
    f.write_text(json.dumps({"boxes": {n: {"url": "http://x"} for n in names}}))
    monkeypatch.setenv("HAI_BOXES_FILE", str(f))


def _m(model, **hai_box):
    return {"id": f"box/tiiny/{model}" if model else "box/tiiny", "hai_box": {"box": "tiiny", **hai_box}}


def test_summary_names_the_running_model(monkeypatch, tmp_path):
    _box_env(monkeypatch, tmp_path)
    rows = boxes.summary([_m("Qwen3.6-35B-A3B", available=True, loaded=True),
                          _m("other", available=True, loaded=False)])
    assert rows == [{"name": "tiiny", "state": "running", "text": "tiiny: Qwen3.6-35B-A3B loaded",
                     "models": ["Qwen3.6-35B-A3B"]}]


def test_summary_idle_when_nothing_runs(monkeypatch, tmp_path):
    _box_env(monkeypatch, tmp_path)
    rows = boxes.summary([_m("a", available=True, loaded=False)])
    assert rows == [{"name": "tiiny", "state": "idle", "text": "tiiny: no model running"}]


def test_summary_down_carries_the_reason_or_silence(monkeypatch, tmp_path):
    _box_env(monkeypatch, tmp_path)
    down = boxes.summary([_m("", available=False, reason="not answering; is it plugged in?")])
    assert down == [{"name": "tiiny", "state": "down",
                     "text": "tiiny: not answering; is it plugged in?"}]
    assert boxes.summary(None)[0]["text"] == "tiiny: not answering"


def test_summary_is_empty_without_a_box(monkeypatch, tmp_path):
    monkeypatch.setenv("HAI_BOXES_FILE", str(tmp_path / "none.json"))
    assert boxes.summary([_m("a", available=True, loaded=True)]) == []


def _plugged(monkeypatch, tmp_path, entries, peers):
    (tmp_path / "boxes.json").write_text(json.dumps({"boxes": entries}))
    monkeypatch.setenv("HAI_BOXES_FILE", str(tmp_path / "boxes.json"))
    monkeypatch.setenv("HAI_BOX_KEY_DIR", str(tmp_path))
    monkeypatch.setattr(boxes, "_peers", lambda: [boxes.ipaddress.ip_address(p) for p in peers])
    monkeypatch.setattr(boxes, "DOWN_POLL_S", 0.01)


def test_power_off_asks_only_the_plugged_in_box_with_its_key_then_waits_until_it_is_down(
        monkeypatch, tmp_path):
    _plugged(monkeypatch, tmp_path, {"tiiny": {"url": "http://172.16.242.13", "serial": "S1"},
                                     "tiiny-2": {"url": "http://172.18.0.2", "serial": "S2"}},
             peers=["172.16.242.13"])
    (tmp_path / "box-tiiny").write_text(KEY + "\n")
    (tmp_path / "box-tiiny-2").write_text(KEY)
    seen, polls = [], []

    def handle(request):
        if request.url.port == boxes.DISCOVERY_PORT:
            polls.append(request.url.host)
            # answers once more after accepting, then is down
            return httpx.Response(200, json={"serial_number": "S1"}) if len(polls) < 2 \
                else httpx.Response(502)
        seen.append((request.method, request.url.host, request.url.path,
                     request.headers["host"], request.headers["authorization"]))
        return httpx.Response(200, json={})

    off = asyncio.run(boxes.power_off_attached(transport=httpx.MockTransport(handle)))
    assert off == ["tiiny"]
    assert seen == [("POST", "172.16.242.13", "/api/v1/sys/shutdown/", "p8800.api.tiiny",
                     f"Bearer {KEY}")]
    assert polls == ["172.16.242.13", "172.16.242.13"]


def test_power_off_skips_a_box_without_a_key_and_one_that_refuses(monkeypatch, tmp_path):
    _plugged(monkeypatch, tmp_path, {"tiiny": {"url": "http://172.16.242.13"},
                                     "tiiny-2": {"url": "http://172.18.0.2"}},
             peers=["172.16.242.13", "172.18.0.2"])
    (tmp_path / "box-tiiny-2").write_text(KEY)

    def handle(request):
        return httpx.Response(401)

    assert asyncio.run(boxes.power_off_attached(transport=httpx.MockTransport(handle))) == []


def test_power_off_with_nothing_plugged_in_asks_nothing(monkeypatch, tmp_path):
    _plugged(monkeypatch, tmp_path, {"tiiny": {"url": "http://172.16.242.13"}}, peers=[])

    def handle(request):
        raise AssertionError(f"asked {request.url}")

    assert asyncio.run(boxes.power_off_attached(transport=httpx.MockTransport(handle))) == []


def _running(*counts):
    return {"object": "list", "instances": {"running": [
        {"model_id": f"m{i}", "status": "running", "active_request_count": c}
        for i, c in enumerate(counts)]}}


def test_working_names_a_plugged_in_box_serving_a_request_with_its_key(monkeypatch, tmp_path):
    _plugged(monkeypatch, tmp_path, {"tiiny": {"url": "http://172.16.242.13"},
                                     "tiiny-2": {"url": "http://172.18.0.2"}},
             peers=["172.16.242.13"])
    (tmp_path / "box-tiiny").write_text(KEY + "\n")
    seen = []

    def handle(request):
        seen.append((request.url.host, request.url.path, request.headers["authorization"]))
        return httpx.Response(200, json=_running(0, 1))

    assert asyncio.run(boxes.working(transport=httpx.MockTransport(handle))) == {"tiiny"}
    assert seen == [("172.16.242.13", "/api/v1/models/running", f"Bearer {KEY}")]


@pytest.mark.parametrize("answer", [
    httpx.Response(200, json=_running(0, 0)),  # models loaded, nothing in flight
    httpx.Response(200, json={"instances": {"running": []}}),
    httpx.Response(502, text="locked"),
    httpx.Response(200, text="not json"),
    httpx.Response(200, json=[]),
])
def test_working_reads_a_quiet_or_odd_box_as_not_working(monkeypatch, tmp_path, answer):
    _plugged(monkeypatch, tmp_path, {"tiiny": {"url": "http://172.16.242.13"}},
             peers=["172.16.242.13"])
    (tmp_path / "box-tiiny").write_text(KEY)
    got = asyncio.run(boxes.working(transport=httpx.MockTransport(lambda r: answer)))
    assert got == set()


def test_working_skips_a_box_with_no_key_or_not_answering(monkeypatch, tmp_path):
    _plugged(monkeypatch, tmp_path, {"tiiny": {"url": "http://172.16.242.13"}},
             peers=["172.16.242.13"])

    def handle(request):
        raise httpx.ConnectError("refused", request=request)

    assert asyncio.run(boxes.working(transport=httpx.MockTransport(handle))) == set()
    (tmp_path / "box-tiiny").write_text(KEY)
    assert asyncio.run(boxes.working(transport=httpx.MockTransport(handle))) == set()
