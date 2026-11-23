import json

import pytest

from hai_surface.tailnet import fold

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


def test_people_names_only_an_unambiguous_forgejo_account():
    from hai_surface import tailnet
    tailnet._PEOPLE.clear()
    answers = {"friend": [{"login": "Friend"}, {"login": "friend-login"}], "eve": [{"login": "eve-k"}],
               "many": [{"login": "a"}, {"login": "b"}], "none": []}
    asked = []

    def fetch(path):
        asked.append(path)
        return {"data": answers[path.split("q=")[1].split("&")[0]]}
    assert tailnet.people(fetch, "B", ["friend", "eve", "many", "none"]) == {
        "friend": "Friend", "eve": "eve-k"}
    tailnet.people(fetch, "B", ["friend"])
    assert len(asked) == 4  # a found account is never asked again


def test_offline_or_unknown_server():
    status = {**STATUS, "Peer": {"d": STATUS["Peer"]["d"]}}
    assert fold(status, "hai")["server"] == {"name": "hai", "known": False, "online": False,
                                             "last_seen": None}
    assert fold(status, "lap")["server"]["last_seen"] == "2026-09-27T21:49:38.1Z"


def test_server_can_be_this_box():
    assert fold(STATUS, "box")["server"]["online"] is True


def test_commits_keep_each_other_authors_newest_and_drop_the_owner_and_bots():
    from hai_surface.tailnet import fold_commits
    logs = {
        "hai-memoryfield": "2026-09-29T00:00:00+00:00\tHurleveur\tme@x\tSHA\tpage\n",
        "hai-os": "2026-09-21T21:15:12+02:00\tDan\td@x\tSHA\tnewer by instant\n"
                  "2026-09-28T09:00:00+05:00\tHurleveur\tme@x\tSHA\tmine, earlier by instant\n"
                  "2026-09-28T08:00:00+02:00\tAlexandre\t1+hurleveur@users\tSHA\talso mine\n",
        "hai-surface": "2026-09-21T22:00:00+05:00\tDan\td@x\tSHA\tolder by instant\n"
                       "2026-09-27T00:00:00+00:00\tbot[bot]\tb@x\tSHA\tbump\n"
                       "2026-09-01T00:00:00+00:00\tEve\te@x\tSHA\told\n",
    }
    others, mine = fold_commits(logs, "Hurleveur")
    assert mine == {"who": "the owner", "repo": "hai-os", "at": "2026-09-28T08:00:00+02:00",
                    "sha": "SHA", "subject": "also mine"}
    assert others == [
        {"who": "a friend", "repo": "hai-os", "at": "2026-09-21T21:15:12+02:00",
         "sha": "SHA", "subject": "newer by instant"},
        {"who": "Eve", "repo": "hai-surface", "at": "2026-09-01T00:00:00+00:00",
         "sha": "SHA", "subject": "old"},
    ]



def test_forgejo_base_is_the_web_root_of_the_remote():
    from hai_surface.tailnet import forgejo_base
    assert forgejo_base("https://git.example/hai/hai-os.git\n") == "https://git.example"
    assert forgejo_base("http://box:3000/forge/hai/hai-os") == "http://box:3000/forge"
    assert forgejo_base("git@git.example:hai/hai-os.git") is None
    assert forgejo_base("") is None


def test_remote_slug_is_owner_and_repo():
    from hai_surface.tailnet import remote_slug
    assert remote_slug("https://git.example/hai/hai-os.git\n") == "hai/hai-os"
    assert remote_slug("http://box:3000/forge/hai/hai-surface") == "hai/hai-surface"
    assert remote_slug("git@git.example:hai/hai-os.git") is None
    assert remote_slug("") is None


def test_forgejo_names_the_accounts_and_an_unanswered_one_falls_back_to_search(monkeypatch):
    from hai_surface import tailnet
    monkeypatch.setattr(tailnet, "_OWNERS", {})
    monkeypatch.setattr(tailnet, "_AUTHORS", {})
    asked = []

    def fetch(path):
        asked.append(path)
        if path == "/api/v1/user":
            return {"login": "owner"}
        if path.startswith("/api/v1/repos/hai/hai-os/git/commits/aaa?"):
            return {"author": {"login": "sam"}}
        return None  # Forgejo matched no account to that commit's email

    rows = [{"who": "Sam", "repo": "hai-os", "sha": "aaa"},
            {"who": "Eve", "repo": "hai-os", "sha": "bbb"},
            {"who": "Ann", "repo": "elsewhere", "sha": "ccc"}]
    slugs = {"hai-os": "hai/hai-os", "elsewhere": None}
    owner, found = tailnet.accounts(fetch, "https://git.example", rows, slugs)
    assert (owner, found) == ("owner", {"Sam": "sam"})
    base = "https://git.example"
    assert tailnet.profile(base, found.get("Sam"), "Sam") == base + "/sam?tab=activity"
    assert tailnet.profile(base, found.get("Eve"), "Eve D") == base + "/explore/users?q=Eve%20D"
    assert tailnet.profile(None, "sam", "Sam") is None
    # Answers are kept; a commit Forgejo did not place is asked again next read.
    asked.clear()
    assert tailnet.accounts(fetch, base, rows, slugs) == ("owner", {"Sam": "sam"})
    assert asked == ["/api/v1/repos/hai/hai-os/git/commits/bbb"
                     "?stat=false&verification=false&files=false"]


def test_no_credential_is_sent_over_plain_http():
    from hai_surface.tailnet import forgejo_fetch
    assert forgejo_fetch("http://git.example") is None


def test_people_json_names_accounts_by_login_in_every_spelling(tmp_path, monkeypatch):
    from hai_surface import tailnet
    f = tmp_path / "people.json"
    monkeypatch.setenv("HAI_PEOPLE_FILE", str(f))
    assert tailnet.named_people() == {}  # absent: nobody named
    f.write_text(json.dumps({"people": {
        "Friend@GitHub": {"forgejo": "friend", "matrix": "@friend:friend.tail-x.ts.net"},
        "eve": {"forgejo": "", "matrix": 3, "other": "x"},
        "bad": "not a mapping"}}))
    assert tailnet.named_people() == {
        "friend": {"forgejo": "friend", "matrix": "@friend:friend.tail-x.ts.net"}, "eve": {}}
    f.write_text("{oops")
    with pytest.raises(ValueError, match="people.json is not valid JSON"):
        tailnet.named_people()


async def test_read_puts_named_accounts_over_the_search(tmp_path, monkeypatch):
    from hai_surface import tailnet
    status = tmp_path / "status.json"
    status.write_text(json.dumps(STATUS))
    (tmp_path / "people.json").write_text(json.dumps({"people": {
        "friend@github": {"forgejo": "friend-real", "matrix": "@friend:friend.tail-x.ts.net"}}}))
    monkeypatch.setenv("HAI_PEOPLE_FILE", str(tmp_path / "people.json"))
    monkeypatch.setattr(tailnet, "_PEOPLE", {})

    async def no_commits(root, me):
        return [], None, {}
    asked = []

    def fetch(path):
        asked.append(path)
        return {"data": [{"login": "eve-k"}]} if "q=eve" in path else None
    monkeypatch.setattr(tailnet, "commits", no_commits)
    monkeypatch.setattr(tailnet, "forgejo_base", lambda remote: "https://git.example")
    monkeypatch.setattr(tailnet, "forgejo_fetch", lambda base: fetch)
    rows = {r["who"]: r for r in (await tailnet.read(["cat", str(status)]))["others"]}
    assert rows["friend"]["forgejo"] == "https://git.example/friend-real?tab=activity"
    assert rows["friend"]["matrix"] == "@friend:friend.tail-x.ts.net"
    assert rows["eve"]["forgejo"] == "https://git.example/eve-k?tab=activity"
    assert "matrix" not in rows["eve"]
    assert not [p for p in asked if "q=friend" in p]  # a named login is never searched
