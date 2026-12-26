"""One list of what may answer, for every picker in the cockpit.

The header, the Coder's two menus, the Background panel's per-job menu and the Morning
page's all list models, built here by the same code (docs/plans/model-picker.md, the owner's
ask of 2026-10-21): the owner's GGUFs, each cloud model once, the subscription's models last.
A model a picker cannot run is left out, never greyed. How a model runs, one completion or
an agent, is not part of the option: the chat holds it as a switch beside the compose box,
the Coder always runs an agent, and a job keeps the mode of the tier it already has.

An option's `id` says what picking it does. In the header a GGUF's id (`local:<path>`) loads
it, `tier:<name>` answers on that tier, and `none` / `on-demand` are the power choices.
Elsewhere every id is `tier:<name>`: the tier of background/tiers.toml with that model and
the picker's mode, so the coding lane and the jobs file keep naming tiers. `kind` is what the
option IS: `local`, `cloud` or `subscription` (the owner's Claude subscription, the one path
not metered by the cloud caps). A header option carries `modes`, the ways it can chat now; a
jobs option carries its tier's `mode`.
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from surface import models, statefile

TIER = "tier:"
#: A model a friend's box lends: `shared/<remote>/<model>`, context's own id for it.
SHARED = "shared/"
#: A model on the owner's own box, plugged in by USB: `box/<box>/<model>` (context boxes.py).
BOX = "box/"
#: The header's "best": each Talk turn goes to the model context's `/v1/route` names for it
#: (pronis D.200, surface best.py).
BEST = "best"
#: The header's switch for lending this box's model, beside "load when needed".
SHARING = "sharing"
#: The header's switch for transcribing the microphone on the owner's own box (`voice.stt`).
STT = "stt"
#: The local model through context, one completion: Morning's default, and the chat's
#: turn on the loaded GGUF when the switch says "one completion".
LOCAL = "local"
CONSUMERS = ("header", "planner", "coder", "jobs", "morning")
KINDS = ("subscription", "local", "cloud")
AGENT, COMPLETION = "agent", "completion"
#: `own-local` is the plain name of the card's alias (plan F4b); `hai-local` stays until R7.
_LOCAL_MODEL = re.compile(r"^(hai/)?(own-|hai-)?local$")
#: context's "whichever local model is loaded": the owner's box's when one runs there
#: (boxes.ANY_LOCAL), else the loaded GGUF. Local too, but not the GGUF a label can name.
_ANY_LOCAL = re.compile(r"^(hai/)?any-local$")
#: An embedding GGUF sits beside the chat models (pronis-llama-embed serves it) and cannot chat.
# shortcut: matched by name, until models.local_models can tell an embedder by its metadata.
_EMBEDDER = re.compile(r"embed", re.I)


def is_embedder(name: str) -> bool:
    return bool(_EMBEDDER.search(name))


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
    model = str(tier.get("model") or "")
    return "local" if _LOCAL_MODEL.match(model) or _ANY_LOCAL.match(model) else "cloud"


def on_llama(tier: dict) -> bool:
    """Is this tier the GGUF llama-server holds, which a one-completion caller asks directly?"""
    return bool(_LOCAL_MODEL.match(str(tier.get("model") or "")))


def tier_mode(tier: dict) -> str:
    """A ctx tier answers in one completion; omp and claude run an agent."""
    return COMPLETION if tier.get("runner") == "ctx" else AGENT


def chat_modes(pick: str) -> tuple[str, ...]:
    """How the header's pick can chat. No pick is the loaded GGUF, and a friend's model or one
    on the owner's own box is the engine's own agent with only its model calls sent there: the
    engine chat (an agent, tools and memory) or one context completion. A cloud or
    subscription pick answers in one completion until its agent path is built
    (docs/plans/model-picker.md, chunk 4)."""
    agent = pick in ("", BEST) or pick.startswith((SHARED, BOX))
    return (AGENT, COMPLETION) if agent else (COMPLETION,)


def local_tier(tiers: list[dict]) -> str:
    """The id of the one-completion tier on the loaded GGUF, or "": the Morning page's
    default, the request the brief always sent."""
    found = next((t for t in tiers if isinstance(t, dict) and t.get("runner") == "ctx"
                  and on_llama(t)), None)
    return TIER + str(found["name"]) if found else ""


def route_for(tier: dict, cloud: dict) -> str:
    """The context purpose whose route is this tier's model, or "". Only the gateway may
    drive a cloud model, so a cloud tier answers chat by escalating on that purpose, which
    keeps the escalation lane's provenance filter in front of it."""
    model = str(tier.get("model") or "").removeprefix("hai/")
    return next((str(r["purpose"]) for r in cloud.get("routes") or []
                 if r.get("model") == model), "")


def runs(consumer: str, tier: dict, cloud: dict) -> bool:
    """Can this picker run this tier? The chat and Morning take one completion and no
    tools; the Coder runs an agent; the planner takes any tier the lane lists as `plans`; a job
    runs any tier."""
    kind = tier_kind(tier)
    if consumer == "planner":
        return bool(tier.get("plans"))
    if consumer == "coder":
        return tier_mode(tier) == AGENT
    if consumer == "jobs":
        return True
    if tier.get("runner") == "omp" or kind == "local":
        # The loaded GGUF is the header's own GGUF rows, and Morning's one local option.
        # Morning also takes "any loaded" (`ctx-any-local`), which is no GGUF row.
        return consumer == "morning" and tier.get("runner") == "ctx" and not on_llama(tier)
    if cloud.get("local_only"):
        return False
    if kind == "cloud":
        # The brief may not escalate: context lets only the chat drive a cloud model.
        return consumer == "header" and bool(cloud.get("configured")) and bool(
            route_for(tier, cloud))
    return True


def _model(tier: dict) -> str:
    return LOCAL if on_llama(tier) else str(tier.get("model") or "").removeprefix("hai/")


def _label(tier: dict, loaded: str) -> str:
    if _ANY_LOCAL.match(str(tier.get("model") or "")):
        return "any loaded, box first"
    if tier_kind(tier) == "local":
        return loaded or "local model"
    return str(tier.get("model") or tier.get("name")).split("/")[-1]


def _remote(entry: dict) -> str:
    return str((entry.get("pronis_shared") or {}).get("remote") or entry.get("owned_by") or "?")


def _lent(entry: dict) -> dict:
    """The friend's or the owner's own box's word on this entry (context models)."""
    found = entry.get("pronis_shared") or entry.get("pronis_box")
    return found if isinstance(found, dict) else {}


def shared_options(listed: list[dict]) -> list[dict]:
    """The friends' models and the owner's own boxes' a header can pick
    (sources.shared_models). A box offering nothing right now is left out, as anything a
    picker cannot run is (D.90); the Sharing panel says why (`shared_status`). An own box is a
    group of its own, every installed chat model in it: picking one loads it there."""
    out = []
    for entry in listed:
        if not _lent(entry).get("available"):
            continue
        remote, ident = _remote(entry), str(entry.get("id") or "")
        if _lent(entry).get("any"):  # context's "any shared" and where it would go now
            target = str(_lent(entry).get("label") or "")
            now = f"{remote}: {target or 'a model'}"
            # The model it would use has its own row below; naming it here widened the menu. Its
            # dot is that row's, so the two never disagree about whether it is loaded.
            goes = next((e for e in listed if _remote(e) == remote and target
                         and str(e.get("id") or "").endswith("/" + target)), {})
            out.insert(0, {"id": ident, "label": "any shared", "meta": f"now {remote}", "kind": "shared",
                           "group": "shared", "modes": list(chat_modes(ident)),
                           **{k: v for k, v in _friend_state(goes.get("pronis_load"))[0].items()
                              if k == "state"},
                           "hint": "one of your boxes when it is free, else the first friend's"
                                   " that is, else whoever lends; picked again for every"
                                   f" request, now {now}"})
            continue
        if _lent(entry).get("own"):
            out.append(_own_option(entry, remote, ident, listed))
            continue
        if "pronis_box" in entry:
            running = bool(entry["pronis_box"].get("loaded"))
            out.append({"id": ident, "label": ident.rsplit("/", 1)[-1],
                        "kind": "box", "group": remote, **_run_state(running),
                        "hint": f"loaded on your {remote}: it answers right away" if running
                        else f"installed on your {remote}, not loaded; picking it loads it there"
                             " and unloads the model loaded now",
                        "modes": list(chat_modes(ident))})
            continue
        # The friend is the row's grey word, not a prefix: one name per row keeps the menu narrow.
        label = ident.removeprefix(SHARED + remote + "/")
        shown, said = _friend_state(entry.get("pronis_load"))
        meta = f"{remote} · {shown['meta']}" if shown else remote
        out.append({"id": ident, "label": label, "kind": "shared", "group": "shared",
                    **shown, "meta": meta, "hint": f"answers on {remote}'s box{said}",
                    "modes": list(chat_modes(ident))})
    return out


def _friend_state(raw: object) -> tuple[dict, str]:
    """A friend's model row's dot and grey word from its door's `pronis_load`, and what its hover
    hint adds: busy while their box answers someone, loaded, or not loaded (the first answer
    waits while it loads). Nothing from a door that sends no `pronis_load`: no dot is a guess."""
    word = _load_word(raw)
    if word.get("waiting"):
        return ({"state": "busy", "meta": "busy"},
                f"; busy: {word['waiting']} request(s) ahead of yours, the one answering now included")
    if word.get("loaded"):
        return {"state": "running", "meta": "loaded"}, "; loaded there, so it answers right away"
    if "loaded" in word:
        return ({"state": "idle", "meta": "not loaded"},
                "; not loaded there now, so the first answer waits while their box loads it")
    return {}, ""


def _own_option(entry: dict, remote: str, ident: str, listed: list[dict]) -> dict:
    """A row for another of the owner's own boxes on the tailnet (context own.py): the box
    itself (its door's `local`, whichever model it answers with, so the pick outlives a model
    change), or one model on a box plugged into it, its `state` running when it runs there. The box's row
    says it is in use or busy until, summed over every model it holds; a model's row says only
    `busy` when its box is (owner, 2026-11-26), its hover hint says it whole. Both say it in
    `state` and `meta`, never in the label."""
    lent = _lent(entry)
    rest = ident.removeprefix(f"{SHARED}{remote}/")
    if rest.startswith(BOX):
        box = rest[len(BOX):].split("/", 1)[0]
        running = bool(lent.get("loaded"))
        label = ident.rsplit("/", 1)[-1]
        hint = (f"loaded on the {box} plugged into your {remote}" if running
                else f"installed on the {box} plugged into your {remote}; picking it loads it")
        doing, said = _doing(entry.get("pronis_load"), box)
        # owner, 2026-11-26: a bare name read as free
        shown = {"state": "busy", "meta": "busy"} if doing else _run_state(running)
    else:
        now = str(lent.get("label") or "")
        label = f"{remote} · now {now}" if now else remote
        hint = (f"whichever model your {remote} answers with, so this pick holds when it"
                f" changes" + (f"; now {now}" if now else ""))
        word: dict = {}
        for other in listed:
            if _lent(other).get("own") and _remote(other) == remote:
                _busiest(word, _load_word(other.get("pronis_load")))
        doing, said = _doing(word, remote)
        shown = {"state": "busy", "meta": doing.removeprefix(" · ")} if doing else {}
    return {"id": ident, "label": label, "kind": "box", "group": remote, **shown,
            "hint": hint + said, "modes": list(chat_modes(ident))}


def _run_state(running: bool) -> dict:
    """A model row's dot and grey word: loaded (it answers right away), else idle, picking loads it.
    The word is "loaded", never "running": the owner read "running" as working on something."""
    return ({"state": "running", "meta": "loaded"} if running
            else {"state": "idle", "meta": "loads on pick"})


def _local_state(m: dict) -> dict:
    """A GGUF row in the header: loaded only while llama-server runs (`resident`); the pick
    with the server stopped for idle says so (owner, 2026-12-09: "loaded" read as on the GPU)."""
    if m.get("resident"):
        return {**_run_state(True), "hint": "loaded on this computer: it answers right away"}
    if m.get("active"):
        return {"state": "idle", "meta": "selected · loads on use",
                "hint": "selected, not loaded now: the next request loads it on this computer"}
    return {**_run_state(False), "hint": "not loaded; picking it loads it on this computer"}


def _busiest(into: dict, word: dict) -> None:
    """Fold one model's load word into its box's: the most waiting, the latest busy-until."""
    if "waiting" in word:
        into["waiting"] = max(into.get("waiting", 0), word["waiting"])
    if "busy_until" in word:  # shortcut: string max, one door writes one format
        into["busy_until"] = max(into.get("busy_until", ""), word["busy_until"])


def _doing(raw: object, where: str, now: datetime | None = None) -> tuple[str, str]:
    """What another of the owner's boxes says this model is doing, for its menu row: the
    label gains only what calls for attention (the box in use, or a declared busy-until still
    ahead, in this box's local time); the hover hint says it whole. `where` names what answers
    one request at a time: a box such as the Tiiny serves all its models through one gate, so
    one request in flight shows on every one of its rows. Nothing when the box sent no
    `pronis_load` (an older door)."""
    word = _load_word(raw)
    if "waiting" not in word:
        return "", ""
    waiting = word["waiting"]  # everyone at the box's gate, the request answering now included
    label = f" · {where} in use" if waiting else ""
    said = (f"; the {where} answers one request at a time for all its models:"
            f" {waiting} ahead of yours, the one answering now included" if waiting
            else f"; nothing ahead of yours on the {where}")
    if "busy_until" in word:
        end = datetime.fromisoformat(word["busy_until"].replace("Z", "+00:00"))
        if end > (now or datetime.now(UTC)):
            clock = end.astimezone().strftime("%H:%M")
            label = f" · busy until {clock}"
            said += (f"; a long job is using it until about {clock}. You can still pick it:"
                     " your request is queued with the job's calls, so expect it to take"
                     " longer than usual")
    return label, said


def shared_status(listed: list[dict]) -> dict[str, str]:
    """Per friend's box, and per box of the owner's own: "" when it offers a model now, else
    the reason it does not."""
    out: dict[str, str] = {}
    for entry in listed:
        lent = _lent(entry)
        if lent.get("any"):
            continue
        out[_remote(entry)] = "" if lent.get("available") else str(
            lent.get("reason") or "shares nothing right now")
    return out


def _load_word(raw: object) -> dict:
    """One friend model's `pronis_load`, each field kept only when well-formed (it crossed a door
    and a second hop): `loaded` a real bool, `waiting` a whole number from 0, `busy_until` an
    ISO timestamp. A malformed field is dropped, never shown as a guess."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    if isinstance(raw.get("loaded"), bool):
        out["loaded"] = raw["loaded"]
    waiting = raw.get("waiting")
    if isinstance(waiting, int) and not isinstance(waiting, bool) and waiting >= 0:
        out["waiting"] = waiting
    until = raw.get("busy_until")
    if isinstance(until, str):
        try:
            datetime.fromisoformat(until.replace("Z", "+00:00"))
            out["busy_until"] = until
        except ValueError:
            pass
    return out


def box_rest(options: list[dict], queue: dict, now: float) -> list[dict]:
    """The rows of a USB box (`box/<name>/…`) with what context's queue route says of its
    pace: `rest_until` (epoch seconds) while the box rests, `waiting` while requests wait it out;
    and `held_until` while a bench cell holds it, `gap_waiting` the friends waiting for the gap
    between cells. The menu shows them on the box's group. A field that is not a number is left out."""
    gates = (queue or {}).get("boxes") or {}
    out = []
    for row in options:
        ident = str(row.get("id", ""))
        gate = gates.get(ident[len(BOX):].split("/", 1)[0]) if ident.startswith(BOX) else None
        gate = gate if isinstance(gate, dict) else {}
        pace = gate.get("pace")
        extra = {}
        # A bench cell holds the box (`held_until`), and friends who picked another model
        # wait for the gap after it (`gap_waiting`).
        held, gap = gate.get("held_until"), gate.get("gap_waiting")
        if isinstance(held, (int, float)) and not isinstance(held, bool) and held > now:
            extra["held_until"] = held
        if isinstance(gap, int) and not isinstance(gap, bool) and gap > 0:
            extra["gap_waiting"] = gap
        if isinstance(pace, dict):
            rest, waiting = pace.get("rest_s"), pace.get("waiting")
            if isinstance(rest, (int, float)) and not isinstance(rest, bool) and rest > 0:
                extra["rest_until"] = now + rest
            if isinstance(waiting, int) and not isinstance(waiting, bool) and waiting > 0:
                extra["waiting"] = waiting
        out.append({**row, **extra})
    return out


#: A reason a box is not answering as context writes it (boxes.py `gone`, remotes.py `_ask`): only
#: these mean the box cannot be reached. Anything else it says is shown as written, not as a fault
#: of the link.
_UNREACHABLE = ("not answering", "offline", "did not answer in time")
#: A friend who chose not to lend, or privacy mode on this side: neither is a fault.
_QUIET = ("blocked by privacy mode", "shares no model right now")


def box_now(listed: list[dict]) -> dict[str, dict]:
    """What is loaded right now on each box of the owner's and each friend's box that said, for
    the picker to set beside the pick: `{name: {"state", "text", "loaded"}}`. `state` is `ok`
    (something loaded; `loaded` the qualified ids of the loaded entries, as the picker's rows
    name them), `none` (up, nothing loaded), `down` (not answering), `off` (privacy mode, or a
    friend sharing nothing) or `fault` (up but not usable: a key missing or refused, no chat
    model, an answer that is no list). `text` is context's own reason for the last three. A name
    absent from the map is a friend whose door sends no `pronis_load`, which says nothing."""
    seen: dict[str, dict] = {}
    for entry in listed:
        lent, remote = _lent(entry), _remote(entry)
        if lent.get("any"):
            continue
        ident = str(entry.get("id") or "")
        box = seen.setdefault(remote, {"up": False, "ids": [], "names": [], "why": "", "known": False})
        if not lent.get("available"):
            box["why"] = str(lent.get("reason") or "shares nothing right now")
            continue
        box["up"] = True
        own = "pronis_shared" in entry and lent.get("own")
        if own or "pronis_box" in entry:
            box["known"] = True
            if not lent.get("loaded"):
                continue
            box["ids"].append(ident)
            if ident.endswith("/local"):  # the computer's own answer, named by its label
                box["names"].append(str(lent.get("label") or "this computer"))
                continue
            box["names"].append(ident.rsplit("/", 1)[-1])
        else:  # a friend's model: only their door's `pronis_load` says whether it is the loaded one
            word = _load_word(entry.get("pronis_load"))
            if "loaded" in word:
                box["known"] = True
                if word["loaded"]:
                    box["ids"].append(ident)
                    box["names"].append(ident.removeprefix(SHARED + remote + "/"))
    out: dict[str, dict] = {}
    for remote, box in seen.items():
        if box["ids"]:
            names = ", ".join(dict.fromkeys(box["names"]))
            out[remote] = {"state": "ok", "text": f"loaded now: {names}",
                           "loaded": box["ids"], "names": box["names"]}
        elif box["up"] and box["known"]:
            out[remote] = {"state": "none", "text": "nothing loaded now", "loaded": []}
        elif not box["up"]:
            why = box["why"]
            state = ("down" if why.startswith(_UNREACHABLE) else "off" if why in _QUIET else "fault")
            out[remote] = {"state": state, "text": why, "loaded": []}
    return out


def shared_load(listed: list[dict]) -> dict[str, dict]:
    """What each friend's box says it is doing, for the Sharing panel's friend rows: its
    models (`loaded` marking the one running now), how many wait on the box and, only when the
    box declared one, when it is busy until. A friend whose door sends no `pronis_load` (an older
    door) has no entry at all, so the panel shows nothing extra; the owner's own boxes are
    left out."""
    out: dict[str, dict] = {}
    for entry in listed:
        lent, word = _lent(entry), _load_word(entry.get("pronis_load"))
        if "pronis_shared" not in entry or lent.get("own") or not word:
            continue
        remote, ident = _remote(entry), str(entry.get("id") or "")
        box = out.setdefault(remote, {"models": []})
        box["models"].append({"id": ident.removeprefix(SHARED + remote + "/"),
                              "loaded": word.get("loaded", False)})
        _busiest(box, word)
    return out


def model_options(consumer: str, *, local: list[dict], cloud: dict, tiers: list[dict],
                  on_demand: bool = False, sharing: bool = False, stt_box: str = "",
                  stt: bool = False, runner_notes: dict[str, str] | None = None) -> list[dict]:
    """The options one picker offers, in the order it shows them: each model once, with
    what this picker cannot run left out. `local` is the GGUFs on disk (models.local_models,
    each with its `label`); the header lists them all, the other pickers run on the loaded
    one and name it.
    """
    if consumer not in CONSUMERS:
        raise ChoiceError(f"no picker named {consumer!r}")
    tiers = [t for t in tiers if isinstance(t, dict) and t.get("name")]
    loaded = next((m.get("label") or short_model(m["name"]) for m in local if m.get("active")),
                  "")
    options = []
    if consumer == "header":
        options = [
            {"id": models.NONE, "label": "no model", "kind": "power", "hint": ""},
            {"id": models.ON_DEMAND, "kind": "power",
             "label": "load when needed", "on": on_demand,
             "hint": "Unload the local models after a few idle minutes; the next request "
                     "loads them again"},
            {"id": SHARING, "kind": "power",
             "label": "share with friends", "on": sharing,
             "hint": "Let the friends on your guest list use the loaded model; the Sharing "
                     "panel sets who and how much"},
        ]
        if stt_box:  # only an owner with a keyed box is offered the switch
            options.append({
                "id": STT, "kind": "power", "label": "transcribe on " + stt_box, "on": stt,
                "hint": "Your words go to your own box for their transcript; the laptop "
                        "transcribes when the box is away"})
        options.append({
            "id": BEST, "label": "best", "kind": "best", "group": "best",
            "modes": list(chat_modes(BEST)),
            "hint": "Each turn goes to the model that fits it: what the turn asks (code, a "
                    "search, a sum, a talk, your notes) and how much work it is decide, "
                    "among the models running now. The reason shows under each answer."})
        options += [{"id": m["id"], "label": m.get("label") or short_model(m["name"]),
                     "kind": "local", "modes": list(chat_modes("")),
                     **_local_state(m)}
                    for m in local if not is_embedder(m["name"])]
    elif consumer == "morning":
        options.append({"id": local_tier(tiers) or LOCAL, "label": loaded or "local model",
                        "kind": "local", "hint": "the model loaded in the header"})
    seen = set()
    for tier in tiers:
        key = (_model(tier), tier_mode(tier) if consumer == "jobs" else "")
        if key in seen or not runs(consumer, tier, cloud):
            continue
        seen.add(key)
        option = {"id": TIER + str(tier["name"]), "label": _label(tier, loaded),
                  "kind": tier_kind(tier), "hint": str(tier.get("use_for") or "")}
        if consumer in ("planner", "coder") and runner_notes:
            note = runner_notes.get(str(tier.get("runner")))
            if note:
                option["meta"] = note
        if consumer == "header":
            option["modes"] = list(chat_modes(option["id"]))
        if consumer == "jobs":
            option["mode"] = tier_mode(tier)
        options.append(option)
    for option in options:
        option.setdefault("group", option["kind"] if option["kind"] in KINDS else "power")
    return options


# -- the pick, kept ----------------------------------------------------------

def state_file(consumer: str) -> Path:
    """Where one picker's choice lives. Read at call time: a test aims `XDG_STATE_HOME`."""
    base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "pronis"
    return base / ("brief/settings.json" if consumer == "morning" else "surface/model.json")


def read_pick(consumer: str, key: str = "model", default: str = "") -> str:
    """The saved pick, or `default` when none was ever made or it is not text. A file that is there and cannot be
    read raises: an unreadable pick quietly read as none would route the next chat turn
    somewhere the owner did not choose."""
    try:
        text = state_file(consumer).read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except OSError as exc:
        raise ChoiceError(f"cannot read {state_file(consumer)}: {exc}") from exc
    try:
        pick = json.loads(text).get(key, default)
    except (ValueError, AttributeError) as exc:
        raise ChoiceError(f"{state_file(consumer)} is not a settings object") from exc
    return pick if isinstance(pick, str) else default


def write_pick(consumer: str, pick: str, key: str = "model") -> None:
    """Keep the pick atomically. A settings file that is there and unreadable raises, as
    `read_pick` does: writing over it would erase the owner's other settings with it."""
    path = state_file(consumer)
    with statefile.locked(path):
        try:
            kept = statefile.read_json(path, {})
        except ValueError as exc:
            raise ChoiceError(f"{path} is not a settings object") from exc
        if not isinstance(kept, dict):
            raise ChoiceError(f"{path} is not a settings object")
        kept[key] = pick
        statefile.write_json(path, kept)
