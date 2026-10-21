"""One list of what may answer, for every picker in the cockpit.

The header, the Coder's two menus, the Background panel's per-job menu and the Morning
page's all list the same thing: the tiers of background/tiers.toml, in the same order with
the same names (the owner asked for one list everywhere, 2026-10-21). What differs per
picker is only which tiers it can run; the others show greyed with the reason.

An option's `id` says what picking it does: `tier:<name>` runs that tier, and the header's
two power choices are `none` and `on-demand`. Which GGUF llama-server loads is not a model
choice but the box's power state, so it has its own small menu beside the header's.
`kind` is what the option IS: `local`, `cloud` or `subscription` (a tier on the owner's
Claude subscription, the one path not metered by the cloud caps).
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


def _tier_option(tier: dict, unfit: str = "") -> dict:
    option = {"id": TIER + str(tier["name"]), "label": tier_label(tier), "kind": tier_kind(tier),
              "hint": unfit or str(tier.get("use_for") or "")}
    if unfit:
        option["disabled"] = True
    return option


def local_tier(tiers: list[dict]) -> str:
    """The id of the one-completion tier on the loaded GGUF, or "": in the header it is the
    engine chat itself, and on the Morning page the request the brief always sent."""
    found = next((t for t in tiers if isinstance(t, dict) and t.get("runner") == "ctx"
                  and tier_kind(t) == "local"), None)
    return TIER + str(found["name"]) if found else ""


def route_for(tier: dict, cloud: dict) -> str:
    """The hai-context purpose whose route is this tier's model, or "". Only the gateway may
    drive a cloud model, so a cloud tier answers chat by escalating on that purpose, which
    keeps the escalation lane's provenance filter in front of it."""
    model = str(tier.get("model") or "").removeprefix("hai/")
    return next((str(r["purpose"]) for r in cloud.get("routes") or []
                 if r.get("model") == model), "")


def unfit(consumer: str, tier: dict, cloud: dict) -> str:
    """Why this picker cannot run this tier, or "" when it can. Every picker lists every
    tier (the owner wants one list everywhere); a tier that cannot serve shows greyed."""
    if consumer == "planner" and not tier.get("plans"):
        return "cannot plan: an agent that cannot promise not to write"
    if consumer not in ("header", "morning"):
        return ""
    kind = tier_kind(tier)
    if tier.get("runner") == "omp":
        return "an agent: it cannot answer without tools"
    if kind != "local" and cloud.get("local_only"):
        return "off in privacy mode: the turn would leave this box"
    if kind == "cloud" and consumer == "morning":
        return "the brief may not escalate: hai-context lets only the chat drive a cloud model"
    if kind == "cloud" and not cloud.get("configured"):
        return "the cloud lane is off (no key)"
    if kind == "cloud" and not route_for(tier, cloud):
        return "no hai-context route serves this model"
    return ""


def model_options(consumer: str, *, local: list[dict], cloud: dict, tiers: list[dict],
                  on_demand: bool = False) -> list[dict]:
    """The options one picker offers, in the order it shows them: the tiers of
    background/tiers.toml, the same list in every picker (D.90), each greyed with the reason
    where that picker cannot run it. The header adds its two power choices; which GGUF is
    loaded is the header's own small menu (the `local` list of the gateway's answer), not a
    model here. `local` is accepted so every caller passes the same three sources.
    """
    if consumer not in CONSUMERS:
        raise ChoiceError(f"no picker named {consumer!r}")
    tiers = [t for t in tiers if isinstance(t, dict) and t.get("name")]
    options = []
    if consumer == "header":
        options = [
            {"id": models.NONE, "label": "no model", "kind": "power", "hint": ""},
            {"id": models.ON_DEMAND, "kind": "power",
             "label": ("✓ " if on_demand else "") + "load when needed",
             "hint": "Unload the local models after a few idle minutes; the next request "
                     "loads them again"},
        ]
    options += [_tier_option(t, unfit(consumer, t, cloud)) for t in tiers]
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
