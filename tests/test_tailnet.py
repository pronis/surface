from hai_surface.tailnet import fold

ME, OTHER = 1, 2
STATUS = {
    "Self": {"HostName": "box", "UserID": ME, "Online": True},
    "Peer": {
        "a": {"HostName": "hai", "UserID": ME, "Online": True},
        "b": {"HostName": "phone", "UserID": ME, "Online": True},
        "c": {"HostName": "friend", "UserID": OTHER, "Online": True,
              "LastSeen": "0001-01-01T00:00:00Z"},
        "d": {"HostName": "lap", "UserID": OTHER, "Online": False,
              "LastSeen": "2026-09-27T21:49:38.1Z"},
        "e": {"HostName": "old", "UserID": OTHER, "Online": False,
              "LastSeen": "2026-09-01T08:00:00Z"},
    },
    "User": {"2": {"LoginName": "friend@github"}},
}


def test_server_online_and_only_other_logins_listed_online_then_latest_seen():
    assert fold(STATUS, "HAI") == {
        "server": {"name": "HAI", "known": True, "online": True, "last_seen": None},
        "others": [
            {"who": "friend", "host": "friend", "online": True, "last_seen": None},
            {"who": "friend", "host": "lap", "online": False,
             "last_seen": "2026-09-27T21:49:38.1Z"},
            {"who": "friend", "host": "old", "online": False,
             "last_seen": "2026-09-01T08:00:00Z"},
        ],
    }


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
        "hai-memoryfield": "2026-09-29T00:00:00+00:00\tHurleveur\tme@x\tpage\n",
        "hai-os": "2026-09-21T21:15:12+02:00\tDan\td@x\tnewer by instant\n"
                  "2026-09-28T09:00:00+05:00\tHurleveur\tme@x\tmine, earlier by instant\n"
                  "2026-09-28T08:00:00+02:00\tAlexandre\t1+hurleveur@users\talso mine\n",
        "hai-surface": "2026-09-21T22:00:00+05:00\tDan\td@x\tolder by instant\n"
                       "2026-09-27T00:00:00+00:00\tbot[bot]\tb@x\tbump\n"
                       "2026-09-01T00:00:00+00:00\tEve\te@x\told\n",
    }
    others, mine = fold_commits(logs, "Hurleveur")
    assert mine == {"who": "the owner", "repo": "hai-os", "at": "2026-09-28T08:00:00+02:00",
                    "subject": "also mine"}
    assert others == [
        {"who": "a friend", "repo": "hai-os", "at": "2026-09-21T21:15:12+02:00",
         "subject": "newer by instant"},
        {"who": "Eve", "repo": "hai-surface", "at": "2026-09-01T00:00:00+00:00",
         "subject": "old"},
    ]



def test_forgejo_base_is_the_web_root_of_the_remote():
    from hai_surface.tailnet import forgejo_base
    assert forgejo_base("https://git.example/hai/hai-os.git\n") == "https://git.example"
    assert forgejo_base("http://box:3000/forge/hai/hai-os") == "http://box:3000/forge"
    assert forgejo_base("git@git.example:hai/hai-os.git") is None
    assert forgejo_base("") is None


def test_a_mapped_person_opens_their_activity_and_anyone_else_the_user_search():
    from hai_surface.tailnet import parse_people, profile
    people = parse_people(" a friend = friend ,friend-login=friend,broken,=x,y=")
    assert people == {"friend": "friend", "friend-login": "friend"}
    base = "https://git.example"
    assert profile(base, "PEER", people) == "https://git.example/friend?tab=activity"
    assert profile(base, "friend-login", people) == "https://git.example/friend?tab=activity"
    assert profile(base, "Eve Doe", people) == "https://git.example/explore/users?q=Eve%20Doe"
    assert profile(None, "a friend", people) is None
    assert profile(base, "", people) is None
