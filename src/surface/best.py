"""Talk's "best" pick (pronis D.200, plan `docs/plans/2026-12-11-best-model-routing.md` chunk 5).

Each turn asks context's `/v1/route` once which model takes it, with the turn's words, and
gets a model and a reason line back; the gateway sends the turn there. context sorts the
turn and picks among the models reachable now; this module only turns its answer into a pick
`sources.chat_frames` routes on, and falls back to the loaded model when there is no answer.
"""

from __future__ import annotations

import httpx

from surface import ceiling, sources
from surface.config import Config
from surface.models import CLOUD_PREFIX

#: context's names for the model on this computer's card (its `modeltier.CARD_ALIASES`).
CARD = frozenset({"own-local", "hai-local", "local"})
#: Why a talk that read the owner's notes asks for a local model (the composition's D.129).
NOTES_READ = "this talk read your private data"
#: Why a turn under the Talk limit asks for one of the owner's own computers (pronis D.207):
#: `local` and `subscription` both rule out a model paid per token, which is all `route`'s cloud
#: offers, and a friend's model is the owner's to pick by name, never `best`'s.
LIMITED = "the Talk limit keeps Talk off models paid per token"
OLD_CONTEXT = "this computer's context does not know best yet, so the loaded model answers"
LOADED = "the loaded model"


def asked(message: dict) -> tuple[str, bool]:
    """A turn's words and whether it carries a picture: its content is text or OpenAI parts."""
    content = message.get("content")
    if isinstance(content, list):
        parts = [p for p in content if isinstance(p, dict)]
        words = " ".join(str(p.get("text") or "") for p in parts if p.get("type") == "text")
        return words, any(p.get("type") in ("image_url", "input_image") for p in parts)
    return str(content or ""), False


async def resolve(config: Config, message: dict, *, secret: bool, last: dict | None,
                  limit: str = ceiling.NONE) -> tuple[str, dict, dict | None]:  # fmt: skip
    """`(pick, routed, memo)` for one turn. `pick` is the model name the turn is sent under, ""
    for the loaded model; `routed` is `{model, text}`, shown under the answer; `memo` is the
    answer the talk's next turn names as `last`, None when nothing should stick (a cloud
    answer, a fallback)."""
    words, image = asked(message)
    body: dict = {"text": words, "image": image}
    if secret:
        body["local_only"] = NOTES_READ
    elif limit in (ceiling.LOCAL, ceiling.SUBSCRIPTION):
        body["local_only"] = LIMITED
    if last:
        body["last"] = last
    try:
        answer = await sources.route_turn(config, body)
        if answer is None:
            return "", {"model": LOADED, "text": OLD_CONTEXT}, None
        model, reason = answer.get("model"), str(answer.get("reason") or "best")
        if not isinstance(model, str) or not model:
            return "", {"model": LOADED, "text": f"{reason}; the loaded model answers"}, None
        name = model.rsplit("/", 1)[-1]
        if answer.get("cloud") is True:
            routes = (await sources.cloud_options(config)).get("routes") or []
            purpose = next((str(r["purpose"]) for r in routes if r.get("model") == model), "")
            if not purpose:
                # Not `reason`: it says the cloud answers, and nothing here sends it there.
                return "", {"model": LOADED, "text": f"{name} is not offered here: no cloud route"
                                                     " here takes it, so the loaded model"
                                                     " answers"}, None
            return CLOUD_PREFIX + purpose, {"model": name, "text": reason}, None
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        # AttributeError: an answer that is no JSON object.
        return "", {"model": LOADED, "text": f"best could not ask context which model fits "
                                             f"({type(exc).__name__}), so the loaded model "
                                             f"answers"}, None
    memo = {"model": model, "kind": answer.get("kind"), "weight": answer.get("weight")}
    if model in CARD:
        return "", {"model": LOADED, "text": reason}, memo
    return model, {"model": name, "text": reason}, memo


__all__ = ["CARD", "LIMITED", "LOADED", "NOTES_READ", "OLD_CONTEXT", "asked", "resolve"]
