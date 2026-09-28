from hai_surface.tailnet import fold

ME, OTHER = 1, 2
STATUS = {
    "Self": {"HostName": "box", "UserID": ME, "Online": True},
    "Peer": {
        "a": {"HostName": "hai", "UserID": ME, "Online": True},
        "b": {"HostName": "phone", "UserID": ME, "Online": True},
        "c": {"HostName": "friend", "UserID": OTHER, "Online": True},
        "d": {"HostName": "lap", "UserID": OTHER, "Online": False},
    },
    "User": {"2": {"LoginName": "friend@github"}},
}


def test_server_online_and_only_other_logins_count():
    assert fold(STATUS, "HAI") == {
        "server": {"name": "HAI", "known": True, "online": True},
        "others": ["friend · friend"],
    }


def test_offline_or_unknown_server():
    status = {**STATUS, "Peer": {"d": STATUS["Peer"]["d"]}}
    assert fold(status, "hai")["server"] == {"name": "hai", "known": False, "online": False}
    assert fold(status, "hai")["others"] == []


def test_server_can_be_this_box():
    assert fold(STATUS, "box")["server"]["online"] is True
