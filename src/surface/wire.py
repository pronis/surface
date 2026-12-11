"""Fields another door sends, read under the new `pronis_*` names as well as the older `hai_*`.

hai-context (and a friend's box) may name a model row's `hai_box`, `hai_load`, `hai_shared` and
`hai_own` with either prefix; every reader inside this package keeps asking for the `hai_*` name,
so the rows are folded onto it once, where they arrive (`sources.shared_models`). The new name
wins when both are present. Senders write the new spelling; the old one is read until the shim release ends (plan 8.7).
"""

FIELDS = ("box", "load", "shared", "own")


def with_old_names(rows: list[dict]) -> list[dict]:
    for row in rows:
        for name in FIELDS:
            if (new := row.get(f"pronis_{name}")) is not None:
                row[f"hai_{name}"] = new
    return rows
