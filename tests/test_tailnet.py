import json

import pytest

from surface.tailnet import fold

ME, OTHER, THIRD = 1, 2, 3
STATUS = {
    "Self": {"HostName": "box", "UserID": ME, "Online": True},
    "Peer": {
        "a": {"HostName": "hai", "UserID": ME, "Online": True},
        "b": {"HostName": "phone", "UserID": ME, "Online": True},
        "f": {"HostName": "far", "UserID": THIRD, "Online": False,
              "LastSeen": "2026-09-20T08:00:00Z", "DNSName": "far.tail-x.ts.net."},
        "c": {"HostName": "friend", "UserID": OTHER, "Online": True,
              "LastSeen": "0001-01-01T00:00:00Z", "DNSName": "friend.tail-x.ts.net."},
        "d": {"HostName": "lap", "UserID": OTHER, "Online": False,
              "LastSeen": "2026-09-27T21:49:38.1Z", "DNSName": "lap.tail-x.ts.net."},
        "e": {"HostName": "old", "UserID": OTHER, "Online": False,
              "LastSeen": "2026-09-01T08:00:00Z", "DNSName": "Old.tail-x.ts.net."},
    },
    "User": {"2": {"LoginName": "friend@github"}, "3": {"LoginName": "eve@example.org"}},
}


def test_server_online_and_each_other_login_once_by_its_most_recent_machine():
    assert fold(STATUS, "HAI") == {
        "server": {"name": "HAI", "known": True, "online": True, "last_seen": None},
        "others": [
            {"who": "friend", "host": "friend", "online": True, "last_seen": None,
             "servers": ["friend.tail-x.ts.net", "lap.tail-x.ts.net", "old.tail-x.ts.net"]},
            {"who": "eve", "host": "far", "online": False,
             "last_seen": "2026-09-20T08:00:00Z", "servers": ["far.tail-x.ts.net"]},
        ],
    }


def test_an_offline_login_is_named_by_its_latest_seen_machine_whatever_the_order():
    peers = {"x": {**STATUS["Peer"]["e"]}, "y": {**STATUS["Peer"]["d"]}}
    row = fold({**STATUS, "Peer": peers}, "hai")["others"][0]
    assert (row["host"], row["online"]) == ("lap", False)
    assert row["servers"] == ["old.tail-x.ts.net", "lap.tail-x.ts.net"]


def test_offline_or_unknown_server():
    status = {**STATUS, "Peer": {"d": STATUS["Peer"]["d"]}}
    assert fold(status, "hai")["server"] == {"name": "hai", "known": False, "online": False,
                                             "last_seen": None}
    assert fold(status, "lap")["server"]["last_seen"] == "2026-09-27T21:49:38.1Z"


def test_server_can_be_this_box():
    assert fold(STATUS, "box")["server"]["online"] is True


def test_commits_keep_each_other_authors_newest_and_drop_the_owner_and_bots():
    from surface.tailnet import fold_commits
    logs = {
        "memoryfield": "2026-09-29T00:00:00+00:00\tHurleveur\tme@x\tSHA\tpage\n",
        "pronis": "2026-09-21T21:15:12+02:00\tAda\td@x\tSHA\tnewer by instant\n"
                  "2026-09-28T09:00:00+05:00\tHurleveur\tme@x\tSHA\tmine, earlier by instant\n"
                  "2026-09-28T08:00:00+02:00\tOwen\t1+hurleveur@users\tSHA\talso mine\n",
        "hai-surface": "2026-09-21T22:00:00+05:00\tAda\td@x\tSHA\tolder by instant\n"
                       "2026-09-27T00:00:00+00:00\tbot[bot]\tb@x\tSHA\tbump\n"
                       "2026-09-01T00:00:00+00:00\tEve\te@x\tSHA\told\n",
    }
    others, mine = fold_commits(logs, "Hurleveur")
    assert mine == {"who": "Owen", "repo": "pronis", "at": "2026-09-28T08:00:00+02:00",
                    "sha": "SHA", "subject": "also mine"}
    assert others == [
        {"who": "Ada", "repo": "pronis", "at": "2026-09-21T21:15:12+02:00",
         "sha": "SHA", "subject": "newer by instant"},
        {"who": "Eve", "repo": "hai-surface", "at": "2026-09-01T00:00:00+00:00",
         "sha": "SHA", "subject": "old"},
    ]



def test_people_json_names_accounts_by_login_in_every_spelling(tmp_path, monkeypatch):
    from surface import tailnet
    f = tmp_path / "people.json"
    monkeypatch.setenv("PRONIS_PEOPLE_FILE", str(f))
    assert tailnet.named_people() == {}  # absent: nobody named
    f.write_text(json.dumps({"people": {
        "Friend@GitHub": {"matrix": "@friend:friend.tail-x.ts.net"},
        "eve": {"matrix": 3, "other": "x"},
        "bad": "not a mapping"}}))
    assert tailnet.named_people() == {
        "friend": {"matrix": "@friend:friend.tail-x.ts.net"}, "eve": {}}
    f.write_text("{oops")
    with pytest.raises(ValueError, match="people.json is not valid JSON"):
        tailnet.named_people()


async def test_read_adds_a_named_matrix_address(tmp_path, monkeypatch):
    from surface import tailnet
    status = tmp_path / "status.json"
    status.write_text(json.dumps(STATUS))
    (tmp_path / "people.json").write_text(json.dumps({"people": {
        "friend@github": {"matrix": "@friend:friend.tail-x.ts.net"}}}))
    monkeypatch.setenv("PRONIS_PEOPLE_FILE", str(tmp_path / "people.json"))

    async def no_commits(root, me):
        return [], None
    monkeypatch.setattr(tailnet, "commits", no_commits)
    rows = {r["who"]: r for r in (await tailnet.read(["cat", str(status)]))["others"]}
    assert rows["friend"]["matrix"] == "@friend:friend.tail-x.ts.net"
    assert "matrix" not in rows["eve"]


def test_the_engine_and_an_older_setups_links_are_not_read_for_people(tmp_path):
    # The engine is a fork: its other authors are upstream, nobody the owner works with.
    from surface.tailnet import _repos
    for name in ("surface", "engine", "memoryfield"):
        (tmp_path / name / ".git").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "hai-memoryfield").symlink_to("memoryfield")
    assert _repos(tmp_path) == [tmp_path, tmp_path / "memoryfield", tmp_path / "surface"]
