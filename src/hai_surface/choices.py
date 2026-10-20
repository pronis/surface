"""One list of what may answer, for every picker in the cockpit.

The header, the Coder's two menus, the Background panel's per-job menu and the Morning
page's each used to build their own list from their own source. They are one question
asked of three sources (the GGUFs on disk, hai-context's cloud routes, the coding lane's
tiers) with a different slice wanted, so the slice is the only thing that differs here.

An option's `id` says what picking it does: `local:<path>` loads a GGUF, `cloud:<purpose>`
escalates through hai-context, `tier:<name>` runs a tier of background/tiers.toml, and the
header's two power choices are `none` and `on-demand`. `kind` is what the option IS:
`local`, `cloud` or `subscription` (a tier on the owner's Claude subscription, which is the
one path that is not metered by the cloud caps).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from hai_surface import models

TIER = "tier:"
#: Morning's own default: the local model through hai-context, as it always ran.
LOCAL = "local"
CONSUMERS = ("header", "planner", "coder", "jobs", "morning")
KINDS = ("subscription", "local", "cloud")
_LOCAL_MODEL = re.compile(r"^(hai/)?(hai-)?local$")


class ChoiceError(ValueError):
    """A pick that is not one of the options, or a state file that cannot be read."""


def short_model(file: str) -> str:
    """A GGUF filename as the model's name: no extension, quant, build tag or all-caps
    publisher prefix ("NVIDIA-Nemotron-3-Nano-4B-UD-Q4_K_XL.gguf" reads "Nemotron 3 Nano 4B")."""
    name = re.sub(r"\.gguf$", "", file, flags=re.I)
    name = re.sub(r"[-.](?:I?Q\d|F16|BF16|F32)\w*$", "", name, flags=re.I)
    name = re.sub(r"-UD$", "", name, flags=re.I)
    name = re.sub(r"^[A-Z]{4,}-(?=.)", "", name)
    return re.sub(r"[-_]", " ", name)


def tier_kind(tier: dict) -> str:
    """Where a tier's answer is computed: the subscription, the loaded GGUF, or a cloud route."""
    if tier.get("runner") == "claude":
        return "subscription"
    return "local" if _LOCAL_MODEL.match(str(tier.get("model") or "")) else "cloud"


def tier_label(tier: dict) -> str:
    kind = tier_kind(tier)
    if kind == "subscription":
        return str(tier.get("model") or tier.get("name"))
    name = "local" if kind == "local" else str(tier.get("model") or "").split("/")[-1]
    return f"{name} · {'one completion' if tier.get('runner') == 'ctx' else 'agent'}"


def _tier_option(tier: dict) -> dict:
    return {"id": TIER + str(tier["name"]), "label": tier_label(tier), "kind": tier_kind(tier),
            "hint": str(tier.get("use_for") or "")}


def model_options(consumer: str, *, local: list[dict], cloud: dict, tiers: list[dict],
                  on_demand: bool = False) -> list[dict]:
    """The options one picker offers, in the order it shows them.

    The header offers everything (it is the chat's model); the Coder's planner only the
    tiers that may plan (an omp agent cannot promise not to write); the Coder's coder and
    the Background panel's jobs every tier; Morning the local model and the tiers that can
    answer with no tools. Morning offers no cloud route: hai-context lets only the gateway
    escalate for any purpose, and the page's brief runs as the surface.
    """
    if consumer not in CONSUMERS:
        raise ChoiceError(f"no picker named {consumer!r}")
    tiers = [t for t in tiers if isinstance(t, dict) and t.get("name")]
    if consumer == "header":
        options = [
            {"id": models.NONE, "label": "no model", "kind": "power", "hint": ""},
            {"id": models.ON_DEMAND, "kind": "power",
             "label": ("✓ " if on_demand else "") + "load when needed",
             "hint": "Unload the local models after a few idle minutes; the next request "
                     "loads them again"},
        ]
        for m in local:
            options.append({"id": m["id"], "kind": "local", "hint": m["name"],
                            "label": ("✓ " if on_demand and m.get("active") else "")
                            + short_model(m["name"])})
        routes = cloud.get("routes") or []
        if routes and not cloud.get("configured"):
            options.append({"id": "", "kind": "cloud", "disabled": True, "hint": "",
                            "label": "cloud · off (privacy mode)" if cloud.get("local_only")
                            else "cloud · off (no key)"})
        elif routes:
            options += [{"id": r["id"], "kind": "cloud", "hint": "",
                         "label": f"{r['purpose']} · {r['model']}"} for r in routes]
        # Only the subscription: a header turn answers with no tools, and the other tiers
        # are agents or already listed above as the model and the cloud routes.
        options += [_tier_option(t) for t in tiers if tier_kind(t) == "subscription"]
    elif consumer == "morning":
        options = [{"id": LOCAL, "label": "local model", "kind": "local",
                    "hint": "hai-local through hai-context, as the page always ran"}]
        options += [_tier_option(t) for t in tiers
                    if t.get("runner") in ("claude", "ctx") and tier_kind(t) != "local"]
    else:
        options = [_tier_option(t) for t in tiers if consumer != "planner" or t.get("plans")]
    for option in options:
        option["group"] = option["kind"] if option["kind"] in KINDS else "power"
    return options


# -- the pick, kept ----------------------------------------------------------

def state_file(consumer: str) -> Path:
    """Where one picker's choice lives. Read at call time: a test aims `XDG_STATE_HOME`."""
    base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "hai"
    return base / ("brief/settings.json" if consumer == "morning" else "surface/model.json")


def read_pick(consumer: str) -> str:
    """The saved pick, or "" when none was ever made. A file that is there and cannot be
    read raises: an unreadable pick quietly read as none would route the next chat turn
    somewhere the owner did not choose."""
    try:
        text = state_file(consumer).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise ChoiceError(f"cannot read {state_file(consumer)}: {exc}") from exc
    try:
        pick = json.loads(text).get("model", "")
    except (ValueError, AttributeError) as exc:
        raise ChoiceError(f"{state_file(consumer)} is not a settings object") from exc
    return pick if isinstance(pick, str) else ""


def write_pick(consumer: str, pick: str) -> None:
    """Keep the pick atomically (a half-written file is the unreadable case above)."""
    path = state_file(consumer)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        kept = kept if isinstance(kept, dict) else {}
    except (OSError, ValueError):
        kept = {}
    kept["model"] = pick
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(kept), encoding="utf-8")
    tmp.replace(path)
