"""GitHub Actions transport for the NPR game cycle."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import player_gate, scene_host as gitio
from .agent_api import Models, PeerQuestion, ProviderUnavailable, dumps, object_response, require, sha_text
from .agent_network import Network
from .isolated import Context
from .turn_agents import ROLES, DraftAvailable, NeedsArbitration, ReviewDraft, Turn

REQUEST = "NPR_REQUEST.json"
RESULT = "NPR_RESULT.json"
PUBLIC = "NPR_PUBLIC.json"
PINS = "NPR_PINS.json"
SCHEMA = "npr-chat/1"  # legacy administrative transport
PLAIN_SCHEMA = "npr-chat/2"
PREPARED = "NPR_PREPARED.json"
RECOVERY = "NPR_RECOVERY.json"
LIMIT = 5 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{40}")


class SoloModels(Models):
    """Live-game transport is deterministic; GPT supplies authored prose."""
    def call(self, role, stage, prompt, data, **kwargs):
        raise ProviderUnavailable(role, "Remote models disabled in live GPT-only game")


def _b64(value):
    return base64.urlsafe_b64encode(value).decode()


def _un64(value):
    return base64.b64decode(value, altchars=b"-_", validate=True)


def _derive(key, label):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"NPR chat bridge v1",
                info=label.encode()).derive(key)


def _encrypt(key, value, purpose):
    body = dumps(value).encode("utf-8")
    require(len(body) <= LIMIT, "Exchange message too large")
    nonce = os.urandom(12)
    return _b64(nonce + AESGCM(key).encrypt(nonce, zlib.compress(body, level=5), purpose.encode()))


def _decrypt(key, value, purpose):
    require(isinstance(value, str) and len(value) <= (LIMIT + 40) * 4 // 3 + 4,
            "Exchange message too large")
    data = _un64(value)
    packed = AESGCM(key).decrypt(data[:12], data[12:], purpose.encode())
    inflater = zlib.decompressobj()
    raw = inflater.decompress(packed, LIMIT + 1)
    require(inflater.eof and len(raw) <= LIMIT, "Exchange message too large")
    return object_response(raw)


def _shared(private, public):
    return _derive(private.exchange(X25519PublicKey.from_public_bytes(_un64(public))), "transport")


def _server_key():
    seed = os.getenv("NPR_BRIDGE_KEY") or os.getenv("DEEPSEEK_API_KEY")
    require(seed, "Missing chat bridge key")
    secret = seed.encode()
    return (X25519PrivateKey.from_private_bytes(_derive(secret, "server transport")), _derive(secret, "server capsule"))


def _read(path):
    return object_response(path.read_text(encoding="utf-8"))


def _write(path, value):
    path.write_text(dumps(value) + "\n", encoding="utf-8")


def _safe_key(path):
    try:
        # Keep the client private key away from the separate Git request checkout.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raw = path.read_bytes()
        return X25519PrivateKey.from_private_bytes(raw)
    private = X25519PrivateKey.generate()
    with os.fdopen(fd, "wb") as stream:
        stream.write(private.private_bytes_raw())
    return private


def make_request(op, payload, public, client):
    message = {"schema": SCHEMA, "op": op, "nonce": _b64(os.urandom(16)),
               "client": _b64(client.public_key().public_bytes_raw())}
    message["payload"] = _encrypt(_shared(client, public), payload, dumps(message))
    return message


def get_reply(envelope, request, public, client):
    require(envelope.get("nonce") == request["nonce"], "Response belongs to another request")
    return _decrypt(_shared(client, public), envelope["payload"], "result:" + request["nonce"])


def _pin_files(directory, pins):
    require(isinstance(pins, dict) and len(pins) <= 8, "Invalid pinned sources")
    from .overlay import blob_sha
    for oid, contents in pins.items():
        require(HEX.fullmatch(oid) and isinstance(contents, str) and len(contents) <= 360000
                and blob_sha(contents.encode("utf-8")) == oid, "Bad chapter pin")
        (directory / oid).write_bytes(contents.encode("utf-8"))


def _context(state, directory, pins, *, local_only=False):
    _pin_files(directory, pins)
    return Context(state, pins=directory,
                   receipts=lambda *args: gitio._chain(state, "HEAD", *args), local_only=local_only)


def _state_fingerprint(state):
    # Exclude projections that the normal fold can update while the author writes.
    paths = ["recovery/NARRATIVE.json", "recovery/GATE_POLICY.json", "campaigns/shiki/plans",
             "memory/_curated", "recovery/ENTITY_SEED_GM_ONLY.json", "recovery/RETRACTED_TURNS.json"]
    index = gitio.git(state, "ls-tree", "HEAD", "--", *paths)
    # untracked fixture edits must not be used by production.
    return hashlib.sha256(index).hexdigest()


def _player_input(player):
    require(isinstance(player, str) and player.strip() and
            not re.fullmatch(r"(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9]+", player.strip()), "Not an in-game action")
    source = player_gate._game_source(player).lstrip()
    # A direct instruction to advance the scene is a valid silent play turn.
    addressed = re.fullmatch(r"(?:мастеру?|ooc|вне игры|режиссура)\s*:\s*(.+)", source, re.I | re.S)
    require(not player_gate.META.match(source) or
            (addressed is not None and player_gate.PACING.fullmatch(addressed.group(1).strip()) is not None),
            "Not an in-game action")


def _apply_rehearsal(state, signed, seal, emit):
    """Advance a disposable checkout only, with the same fold as the playing branch."""
    from time import monotonic
    from . import hot, overlay
    start = monotonic()
    prior = _decrypt(seal, signed, "rehearsal history")
    confirmed = (state / gitio.TURN).read_bytes()
    require(overlay.blob_sha(confirmed) == prior["base"], "Wrong rehearsal snapshot")
    require(1 <= len(prior["turns"]) <= 3, "Rehearsal is limited to three turns")
    for turn in prior["turns"]:
        _write(state / gitio.TURN, turn)
        output = hot.fold(state)
        require(not output.get("errors") and output["cursor"] == turn["id"], "Rehearsal fold failed")
    emit({"stage": "rehearsal_fold", "turns": len(prior["turns"]),
          "seconds": round(monotonic() - start, 3)})
    return prior


def _capsule(flow, pins, fingerprint, rehearsal, replay=None):
    # Sources already include the selected primaries. Keep only the horizon
    # and source IDs, not another copy of the archive, instructions and plans.
    data = {"source_ids": list(flow.data.get("sources", {}))}
    if "planned_until" in flow.data:
        data["planned_until"] = flow.data["planned_until"]
    return {"roles": ROLES, "player": flow.player, "new_chat": flow.new_chat, "prepared": flow.outcome,
            "local_only": True, "data": data, "sources": flow.sources, "memory": flow.memory, "locked": flow.locked,
            "revised": flow.revised, "basis": flow.ctx.nxt["turn_file"], "fingerprint": fingerprint,
            "pins": pins, "rehearsal": rehearsal, "replay": replay}


def _restore(state, pins_dir, capsule, models, emit):
    ctx = _context(state, pins_dir, capsule["pins"], local_only=capsule.get("local_only", False))
    require(ctx.nxt["turn_file"] == capsule["basis"] and
            _state_fingerprint(state) == capsule["fingerprint"], "The game snapshot has moved")
    flow = Turn(ctx, models, capsule["player"], new_chat=capsule["new_chat"], emit=emit)
    for name in ("data", "sources", "memory", "locked", "revised"):
        setattr(flow, name, capsule[name])
    if "source_ids" in flow.data:
        flow.data = {**flow.data, "sources": {i: flow.sources[i] for i in flow.data["source_ids"]}}
    flow.outcome = capsule["prepared"]
    return flow


def execute(op, payload, state, pins_dir, capsule_key, *, live, emit, models=None):
    """Test uses the identical flow with the final Git CAS confined to the fixture."""
    models = models or (SoloModels(emit, game_only=True) if live else Models(emit, game_only=True))
    rehearsal = not live
    if op == "prepare":
        require(set(payload) <= {"player", "new_chat", "pins", "pin_cache", "replay", "until", "recall"}, "Invalid prepare request")
        player = payload["player"]
        _player_input(player)
        pins = payload.get("pins", {})
        if payload.get("pin_cache"):
            pins = {**_decrypt(capsule_key, payload["pin_cache"], "chapter cache"), **pins}
        if replay := payload.get("replay"):
            require(rehearsal, "Isolated replay is not a live action")
            _apply_rehearsal(state, replay, capsule_key, emit)
        from time import monotonic
        tick = monotonic()
        ctx = _context(state, pins_dir, pins, local_only=True)
        emit({"stage": "prepare_context", "seconds": round(monotonic() - tick, 3)})
        flow = Turn(ctx, models, player, new_chat=payload.get("new_chat", False), emit=emit)
        packet = flow.prepare(until=payload.get("until"), recall=payload.get("recall", "local"))
        prepared = _capsule(flow, pins, _state_fingerprint(state), rehearsal, replay)
        return {"status": "prepared", "packet": packet,
                "capsule": _encrypt(capsule_key, prepared, "prepared turn"),
                "pin_cache": _encrypt(capsule_key, pins, "chapter cache") if pins else ""}
    require(op in ("revise", "finish"), "Unknown operation")
    capsule = _decrypt(capsule_key, payload["capsule"], "prepared turn")
    require(capsule["rehearsal"] is rehearsal, "Turn from another environment")
    require(capsule.get("roles") == ROLES, "Prepare the turn with the current role binding")
    if op == "finish":
        require(set(payload) <= {"capsule", "arbitration", "peer_answer", "repair_prose", "repair_projection", "gm", "projection"}, "Finish expects GPT's arbitration and authored prose")
        submission = sha_text(dumps(payload))
        prior = json.loads(gitio._turn(state, "HEAD"))
        if (prior.get("review") or {}).get("submission") == submission:
            return {"status": "saved", "id": prior["id"], "gm": prior["gm"],
                    "content_sha": gitio.git(state, "rev-parse", "HEAD:" + gitio.TURN).decode().strip()}
    prior_rehearsal = None
    if capsule.get("replay"):
        require(rehearsal, "Isolated replay is not a live action")
        prior_rehearsal = _apply_rehearsal(state, capsule["replay"], capsule_key, emit)
    from time import monotonic
    tick = monotonic()
    flow = _restore(state, pins_dir, capsule, models, emit)
    emit({"stage": "restore_context", "seconds": round(monotonic() - tick, 3)})
    if op == "revise":
        require(set(payload) == {"capsule", "correction"}, "Revise expects GPT's corrected arbitration")
        packet = flow.revise(payload["correction"])
        prepared = _capsule(flow, capsule["pins"], capsule["fingerprint"], rehearsal, capsule.get("replay"))
        return {"status": "prepared", "packet": {**packet, "roles": ROLES},
                "capsule": _encrypt(capsule_key, prepared, "prepared turn")}
    arbiter = payload.get("arbitration", flow.outcome)
    tick = monotonic()
    visible = flow.arbitrate(arbiter)
    emit({"stage": "arbitration", "seconds": round(monotonic() - tick, 3)})
    try:
        if "repair_prose" in payload:
            require(live and isinstance(payload.get("repair_projection"), dict), "Explicit draft repair requires a projection")
            accepted = flow.write(visible, existing_scene=payload["repair_prose"],
                                  existing_projection=payload["repair_projection"])
        elif "gm" in payload:
            require(isinstance(payload.get("projection"), dict), "GPT must supply authored projection")
            accepted = flow._finish_projection(payload["gm"], payload["projection"])
        else:
            if isinstance(models, SoloModels):
                raise ProviderUnavailable("writer", "GPT must supply gm and projection; remote writer disabled")
            accepted = flow.write(visible, peer_answer=payload.get("peer_answer", ""))
    except ReviewDraft as draft:
        draft.capsule = _capsule(flow, capsule["pins"], capsule["fingerprint"], rehearsal, capsule.get("replay"))
        draft.submission = submission
        raise
    accepted["review"]["submission"] = submission
    if rehearsal:
        prior = prior_rehearsal or {"base": capsule["basis"], "turns": []}
        prior["turns"].append(accepted)
        return {"status": "verified", "id": accepted["id"], "accepted": accepted,
                "replay": _encrypt(capsule_key, prior, "rehearsal history")}
    # Include any primary sources retrieved by the writer during this finish.
    capsule = _capsule(flow, capsule["pins"], capsule["fingerprint"], False)
    return _publish_or_keep_draft(state, pins_dir, capsule, accepted, models, emit)


class PublicationDraft(DraftAvailable):
    """An admitted turn whose publication failed; never regenerate its prose."""

    def __init__(self, capsule, accepted):
        super().__init__(accepted["gm"], "publication")
        self.capsule = capsule
        self.accepted = accepted


def _resume_review(state, pins_dir, checkpoint, models, emit):
    capsule, review = checkpoint["capsule"], checkpoint["review"]
    require(capsule["roles"] == ROLES and not capsule["rehearsal"], "Wrong review snapshot")
    flow = _restore(state, pins_dir, capsule, models, emit)
    try:
        if ("decision" not in flow.outcome
                and review["projection"] is not None
                and not review["writer_input"].get("fact_review")):
            # A legacy routine draft never requested independent review.
            # Resume on the current ordinary path, preserving its original
            # authored text and full mechanical/state admission.
            try:
                accepted = flow._finish_projection(review["gm"], review["projection"])
            except DraftAvailable as error:
                raise ReviewDraft(review["gm"], review["projection"],
                                  review["writer_input"]) from error
        else:
            accepted = flow.review_and_finish(review["gm"], review["projection"], review["writer_input"])
    except ReviewDraft as draft:
        draft.capsule = _capsule(flow, capsule["pins"], capsule["fingerprint"], False)
        draft.submission = review["submission"]
        raise
    accepted["review"]["submission"] = review["submission"]
    return _publish_or_keep_draft(state, pins_dir,
        _capsule(flow, capsule["pins"], capsule["fingerprint"], False), accepted, models, emit)


def _resume_publication(state, pins_dir, checkpoint, models, emit):
    from . import hot, overlay
    capsule, accepted = checkpoint["capsule"], checkpoint["accepted"]
    require(capsule["roles"] == ROLES and capsule["rehearsal"] is False,
            "Recovery belongs to another role binding or environment")
    raw = gitio._turn(state, "HEAD")
    decision = overlay.cas_decision(capsule["basis"], raw, accepted)
    if decision["status"] == "already_written":
        return {"status": "saved", "id": accepted["id"], "gm": accepted["gm"],
                "content_sha": decision["sha"]}
    if decision["status"] != "retry_same_sha":
        raise gitio.Conflict("Recovery predecessor changed")
    hot.validate_turn(accepted)
    current = _restore(state, pins_dir, capsule, models, emit)
    current._check_transition(accepted)
    return _publish_or_keep_draft(state, pins_dir, capsule, accepted, models, emit)


def _publish_or_keep_draft(state, pins_dir, capsule, accepted, models, emit):
    try:
        result = _save_live(state, pins_dir, capsule, accepted, models, emit)
        if accepted.get("review", {}).get("memory_pending"):
            result["memory_pending"] = True
        return result
    except (gitio.Conflict, ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as error:
        # A conflict does not authorize applying a scene to a different basis.
        # Return the actual prose, explicitly uncommitted, rather than losing it.
        raise PublicationDraft(capsule, accepted) from error


def _save_live(state, pins_dir, capsule, accepted, models, emit):
    from time import monotonic
    start = monotonic()
    head = gitio.git(state, "rev-parse", "HEAD").decode().strip()
    mode = "optimistic"
    # The exact branch lease already checks the remote head atomically.
    # A moved fold requires the old full re-admission, not a new writer call.
    try:
        saved = gitio.publish(state, head, capsule["basis"], accepted, allow_fold_advance=True)
    except gitio.FoldAdvanced as moved:
        mode = "fold_retry"
        with gitio.snapshot(state, moved.head) as fresh:
            current = _restore(fresh, pins_dir, capsule, models, emit)
            current._check_transition(accepted)
            saved = gitio.publish(fresh, moved.head, capsule["basis"], accepted)
    emit({"stage": "cas", "mode": mode, "seconds": round(monotonic() - start, 3)})
    return {"status": "saved", "id": saved["id"], "content_sha": saved["content_sha"], "gm": saved["gm"]}


def execute_dialogue(body, state, pins_dir, pins, emit, models=None, *, live=True):
    """GPT supplies prose and projection; local engine admits without a model."""
    if body.get("model") == "nemotron-3-ultra":
        require(live, "Ultra live mode requires the live transport")
        from .nemotron_live import play
        return play(body, state, pins_dir, pins, emit, models=models)
    from time import monotonic
    from .overlay import blob_sha
    start = monotonic()
    require(set(body) <= {"basis", "player", "new_chat", "at", "outcome", "context", "peer_answer", "place", "scene", "chakra_spend", "shiki_body", "inventory_changes", "fact_review", "editorial_repair", "writer_effort", "literary_focus", "gm", "projection"},
            "Play expects time, visible outcome and authored prose from GPT")
    require(type(body.get("fact_review", False)) is bool, "Invalid factual review selection")
    from . import authorial
    require(body.get("writer_effort", "auto") in ("auto", "deep"), "Invalid writer effort")
    require(body.get("literary_focus") is None or body["literary_focus"] in authorial.LITERARY_FOCI,
            "Invalid literary focus")
    player = body["player"]
    _player_input(player)
    basis = body["basis"]
    require(isinstance(basis, str) and HEX.fullmatch(basis), "Invalid basis")
    outcome = body.get("outcome", "Продолжение текущего взаимодействия")
    from .episode import public_text
    outcome = public_text(outcome)
    author_context = body.get("context", "")
    if author_context:
        author_context = public_text(author_context)
    submission = sha_text(dumps({"roles": ROLES, "basis": basis, "player": player,
                                 "new_chat": body.get("new_chat", False), "at": body["at"], "outcome": outcome,
                                 "context": author_context, "peer_answer": body.get("peer_answer", ""),
                                 **{k: body[k] for k in ("place", "scene", "chakra_spend", "shiki_body", "inventory_changes", "fact_review", "editorial_repair", "writer_effort", "literary_focus", "gm", "projection") if k in body}}))
    raw = gitio._turn(state, "HEAD")
    prior = json.loads(raw)
    if (prior.get("review") or {}).get("submission") == submission:
        return {"status": "saved", "id": prior["id"], "gm": prior["gm"],
                "content_sha": blob_sha(raw)}
    if blob_sha(raw) != basis:
        raise gitio.Conflict("The player turn moved before publication")
    ctx = _context(state, pins_dir, pins, local_only=True)
    emit({"stage": "play_context", "seconds": round(monotonic() - start, 3)})
    start = monotonic()
    models = models or (SoloModels(emit, game_only=True) if live else Models(emit, game_only=True))
    flow = Turn(ctx, models, player, new_chat=body.get("new_chat", False), emit=emit)
    flow.prepare_dialogue(body["at"], place=body.get("place"), scene=body.get("scene"),
                          chakra_spend=body.get("chakra_spend"), shiki_body=body.get("shiki_body"),
                          inventory_changes=body.get("inventory_changes"))
    emit({"stage": "play_arbitration", "seconds": round(monotonic() - start, 3)})
    repair = body.get("editorial_repair")
    if repair is not None:
        # Editorial restoration of an already authored, withdrawn version.
        # This is not a second writer or a bypass of state admission.
        from . import history_access, player_gate
        require(isinstance(repair, dict) and set(repair) == {"source_commit", "gm", "projection"},
                "Invalid editorial repair")
        require(isinstance(repair["source_commit"], str) and HEX.fullmatch(repair["source_commit"]),
                "Missing exact rejected revision")
        old = json.loads(gitio.git(state, "show", repair["source_commit"] + ":recovery/TURN.json"))
        require(old["id"] == ctx.nxt["next_id"] and old["player"] == player
                and old["review"]["predecessor"] == prior["id"]
                and old["at"] == body["at"] and old["place"] == body.get("place")
                and history_access.is_retracted(old, history_access.retracted_versions(state)),
                "Editorial repair requires the matching retracted authored scene")
        declared = player_gate.units(player)
        require(len(declared) == 1 and declared[0]["type"] == "speech"
                and not flow.outcome.get("interruption_card"), "Only uninterrupted single-reply restoration")
        gm = repair["gm"]
        require(isinstance(gm, str) and any(
            player_gate.words(re.sub(r"\*{1,3}[^*\n]+\*{1,3}", "", line[2:])) == player_gate.words(declared[0]["source"])
            for line in gm.splitlines() if line.startswith("— ")),
            "The exact player reply must appear as its own complete dialogue paragraph")
        require(isinstance(repair["projection"], dict), "Missing editorial projection")
    try:
        if "gm" in body:
            require(repair is None and isinstance(body.get("projection"), dict),
                    "GPT must supply authored projection")
            accepted = flow._finish_projection(body["gm"], body["projection"])
        else:
            if isinstance(models, SoloModels) and repair is None:
                raise ProviderUnavailable("writer", "GPT must supply gm and projection; remote writer disabled")
            accepted = flow.write(outcome=outcome, author_context=author_context,
                                  peer_answer=body.get("peer_answer", ""),
                                  fact_review=body.get("fact_review", False),
                                  writer_effort=body.get("writer_effort", "auto"),
                                  literary_focus=body.get("literary_focus"),
                                  existing_scene=repair["gm"] if repair else None,
                                  existing_projection=repair["projection"] if repair else None)
    except ReviewDraft as draft:
        draft.capsule = _capsule(flow, pins, _state_fingerprint(state), not live)
        draft.submission = submission
        raise
    accepted["review"]["submission"] = submission
    if not live:
        return {"status": "verified", "id": accepted["id"], "accepted": accepted}
    start = monotonic()
    capsule = _capsule(flow, pins, _state_fingerprint(state), False)
    emit({"stage": "play_capsule", "seconds": round(monotonic() - start, 3)})
    return _publish_or_keep_draft(state, pins_dir, capsule, accepted, flow.models, emit)


def _send(chat, ref, expected, files):
    # A resident worker already holds the exact authenticated request checkout.
    # An optimistic lease is just as strict as a prior fetch: the result commit
    # must be a child of the unchanged request head, never overwrite a new one.
    fast = ((os.getenv("NPR_RESIDENT_FAST_SEND") == "1" or os.getenv("GITHUB_ACTIONS") == "true")
            and ref == "refs/heads/npr/chat" and expected is not None
            and gitio.git(chat, "show", "HEAD:" + REQUEST) == expected)
    if fast:
        head = gitio.git(chat, "rev-parse", "HEAD").decode().strip()
    else:
        gitio.git(chat, "fetch", "--no-tags", "origin", ref)
        head = gitio.git(chat, "rev-parse", "FETCH_HEAD").decode().strip()
    if expected is not None and gitio.git(chat, "show", head + ":" + REQUEST) != expected:
        raise gitio.Conflict("Another chat command took precedence")
    if not fast:
        gitio.git(chat, "reset", "--hard", head)
    for name, value in files.items():
        _write(chat / name, value)
    gitio.git(chat, "add", "--", *files)
    if gitio.git(chat, "diff", "--cached", "--name-only"):
        gitio.git(chat, "commit", "-m", "NPR chat result")
        commit = gitio.git(chat, "rev-parse", "HEAD").decode().strip()
        require(gitio.git(chat, "rev-parse", commit + "^").decode().strip() == head,
                "Invalid result parent")
        try:
            gitio.git(chat, "push", "--force-with-lease=" + ref + ":" + head, "origin", commit + ":" + ref)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            if not fast:
                raise
            # A dropped acknowledgement is not proof of failure. Verify the
            # remote result; only retry the same commit against the same base.
            remote = gitio._fetch(chat, ref)
            if remote == commit:
                return
            if remote == head:
                gitio.git(chat, "push", "--force-with-lease=" + ref + ":" + head,
                          "origin", commit + ":" + ref)
                return
            if (gitio.git(chat, "show", remote + ":" + REQUEST) == expected
                    and all(gitio.git(chat, "show", remote + ":" + name)
                            == (chat / name).read_bytes() for name in files)):
                return
            raise gitio.Conflict("Result publication conflicted; request or result moved") from error


def _fold_output(saved):
    output = os.getenv("GITHUB_OUTPUT")
    if output and saved:
        with Path(output).open("a", encoding="utf-8") as file:
            file.write("saved=true\n")



def _question_basis(op, body):
    return sha_text(json.dumps({"op": op, "body": body}, sort_keys=True,
                               ensure_ascii=False, separators=(",", ":")))


def _peer_reply(op, body, prior):
    if "peer_answer" not in body:
        return body
    from .episode import public_text
    reply = body["peer_answer"]
    original = {k: v for k, v in body.items() if k != "peer_answer"}
    require(op in ("play", "finish") and prior.get("status") == "consultation"
            and prior.get("question_basis") == _question_basis(op, original)
            and isinstance(reply, dict) and reply.get("reply_to") == prior.get("nonce"),
            "The consultation belongs to another request")
    return {**original, "peer_answer": public_text(reply["answer"])}


def execute_consultation(body, state, pins_dir, pins, emit, models=None):
    """GPT may consult either remote peer without writing a game turn."""
    from .overlay import blob_sha
    require(set(body) == {"basis", "target", "query", "turns", "actors"}, "Invalid consultation")
    if body["basis"] != blob_sha(gitio._turn(state, "HEAD")):
        raise gitio.Conflict("Consultation basis changed")
    if body["target"] == "nemotron_probe":
        require(body["query"] == "NPR_ULTRA_OK" and not body["turns"] and not body["actors"], "Invalid Ultra probe")
        from .nemotron_live import UltraModels
        return UltraModels(emit).probe()
    ctx = _context(state, pins_dir, pins, local_only=True)
    request = {key: body[key] for key in ("target", "query", "turns", "actors")}
    if request["target"] == "memory":
        from .writer_memory import WriterMemory
        memory = WriterMemory(ctx, {}).lookup({k: request[k] for k in ("query", "turns", "actors")})
        memory["cards"] = {actor: {k: v for k, v in card.items()
                                   if k not in ("author_only_character", "relationship_to_shiki")}
                           for actor, card in memory["cards"].items()}
        return {"status": "advice", "basis": body["basis"], "advice": {
            "status": "answered", "from": "memory", **memory}}
    if models is None:
        raise ProviderUnavailable("writer", "Only local memory consultation is available in live GPT-only game")
    network = Network(ctx, models, {})
    advice = network.ask("gpt", request)
    advice.pop("memory", None)  # Do not publish an unnecessary copy of the memory packet.
    return {"status": "advice", "basis": body["basis"], "advice": advice}


def _plain_worker(chat, state, ref, raw, request, seal):
    """Readable commands and responses; the protected snapshot never leaves the worker.

    Only game-visible material is sent to the public transport branch. Private
    chapter pins and the intermediate mechanical capsule remain sealed at rest.
    """
    require(ref == "refs/heads/npr/chat", "Ordinary transport is live-only")
    require(set(request) == {"schema", "op", "nonce", "payload"}
            and request["schema"] == PLAIN_SCHEMA
            and isinstance(request["nonce"], str)
            and re.fullmatch(r"[A-Za-z0-9._-]{8,100}", request["nonce"])
            and isinstance(request["payload"], dict)
            and len(raw) <= LIMIT, "Invalid plain command")
    from time import monotonic
    total_start = monotonic()
    nonce, op = request["nonce"], request["op"]
    prior = _read(chat / RESULT) if (chat / RESULT).is_file() else {}
    digest = sha_text(json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    if prior.get("nonce") == nonce and "status" in prior:
        require(prior.get("request_sha256", digest) == digest, "Nonce reused for a different request")
        _fold_output(prior["status"] == "saved")
        return prior
    body = dict(request["payload"])
    saved_files = {}
    emit = lambda event: print(dumps({"nonce": nonce, "op": op, **event}), flush=True)
    pending = prior.get("status") == "draft" and prior.get("recoverable") is True
    # Keep a recoverable draft available even if a different request is sent
    # accidentally. It may be explicitly rejected, but never silently erased.
    if pending and (op not in ("resume", "discard_draft") or body != {"reply_to": prior["nonce"]}):
        blocked = {**prior, "nonce": nonce, "request_sha256": digest, "blocked_by": prior["nonce"]}
        recovery = _read(chat / RECOVERY)
        require(recovery["nonce"] == prior.get("recovery_nonce", prior["nonce"]), "Missing recovery record")
        if "gm" in blocked:
            blocked["scene_sha256"] = sha_text(blocked.pop("gm"))
        blocked["recovery_nonce"] = recovery["nonce"]
        _send(chat, ref, raw, {RESULT: blocked})
        return blocked
    try:
        require(op in ("play", "prepare", "revise", "finish", "consult", "resume", "discard_draft"),
                "Unknown plain operation")
        body = _peer_reply(op, body, prior)
        with tempfile.TemporaryDirectory(prefix="npr-pins-") as folder:
            pins_dir = Path(folder)
            available = {}
            if op in ("resume", "discard_draft"):
                require(pending and body == {"reply_to": prior["nonce"]}, "No matching recoverable draft")
                recovery = _read(chat / RECOVERY)
                original = prior.get("recovery_nonce", prior["nonce"])
                require(recovery["nonce"] == original, "Recovery request mismatch")
                checkpoint = _decrypt(seal, recovery["sealed"], "publication draft:" + original)
                is_review = "review" in checkpoint
                prose = checkpoint["review"]["gm"] if is_review else checkpoint["accepted"]["gm"]
                require((sha_text(prose) == prior["scene_sha256"] if "scene_sha256" in prior
                         else prose == prior.get("gm")), "Recovery scene mismatch")
                if op == "discard_draft" and is_review:
                    from .overlay import blob_sha
                    if blob_sha(gitio._turn(state, "HEAD")) != checkpoint["capsule"]["basis"]:
                        draft = ReviewDraft(prose, checkpoint["review"]["projection"], checkpoint["review"]["writer_input"])
                        draft.capsule, draft.submission = checkpoint["capsule"], checkpoint["review"]["submission"]
                        raise draft
                    result = {"status": "discarded", "reply_to": original}
                elif op == "discard_draft":
                    # Never label a confirmed turn as discarded. A lost
                    # acknowledgement may have left a draft response.
                    from . import overlay
                    observed = overlay.cas_decision(checkpoint["capsule"]["basis"],
                                                    gitio._turn(state, "HEAD"), checkpoint["accepted"])
                    if observed["status"] == "already_written":
                        result = {"status": "saved", "id": checkpoint["accepted"]["id"],
                                  "gm": checkpoint["accepted"]["gm"], "content_sha": observed["sha"]}
                    elif observed["status"] == "retry_same_sha":
                        result = {"status": "discarded", "reply_to": original}
                    else:
                        # Preserve the sealed draft until a developer can resolve
                        # the changed predecessor; do not silently clear it.
                        raise PublicationDraft(checkpoint["capsule"], checkpoint["accepted"])
                elif is_review:
                    try:
                        result = _resume_review(state, pins_dir, checkpoint, SoloModels(emit, game_only=True), emit)
                    except (gitio.Conflict, ValueError, KeyError, TypeError, AttributeError,
                            OSError, subprocess.SubprocessError) as error:
                        draft = ReviewDraft(prose, checkpoint["review"]["projection"], checkpoint["review"]["writer_input"])
                        draft.capsule, draft.submission = checkpoint["capsule"], checkpoint["review"]["submission"]
                        raise draft from error
                else:
                    try:
                        result = _resume_publication(state, pins_dir, checkpoint, SoloModels(emit, game_only=True), emit)
                    except (gitio.Conflict, ValueError, KeyError, TypeError, AttributeError,
                            OSError, subprocess.SubprocessError) as error:
                        raise PublicationDraft(checkpoint["capsule"], checkpoint["accepted"]) from error
                saved_files[RECOVERY] = {"nonce": nonce, "cleared": True}
            elif (chat / PINS).is_file():
                available = _decrypt(seal, _read(chat / PINS)["sealed"], "chapter cache")
            if op in ("resume", "discard_draft"):
                pass
            elif op == "consult":
                result = execute_consultation(body, state, pins_dir, available, emit)
            elif op == "play":
                result = execute_dialogue(body, state, pins_dir, available, emit)
            else:
                if op == "prepare":
                    from .overlay import blob_sha
                    require(set(body) <= {"player", "new_chat", "basis", "until", "recall"}, "Invalid prepare request")
                    if body.pop("basis", None) != blob_sha(gitio._turn(state, "HEAD")):
                        raise gitio.Conflict("Stale prepare request")
                    body["pins"] = available
                else:
                    permitted = {"prepared", "arbitration", "peer_answer", "repair_draft", "repair_projection", "gm", "projection"} if op == "finish" else {"prepared", "correction"}
                    require(set(body) <= permitted, "Invalid phase request")
                    cached = _read(chat / PREPARED)
                    if body.pop("prepared", None) != cached["id"]:
                        raise gitio.Conflict("Prepared turn changed")
                    body["capsule"] = cached["sealed"]
                    if "repair_draft" in body:
                        original = body.pop("repair_draft")
                        require(op == "finish" and prior.get("status") == "draft"
                                and prior.get("recoverable") is False
                                and prior.get("reason") == "state_transition"
                                and prior.get("recovery_nonce", prior.get("nonce")) == original, "No matching unadmitted draft")
                        recovery = _read(chat / RECOVERY)
                        require(recovery["nonce"] == original, "Recovery request mismatch")
                        prose = _decrypt(seal, recovery["sealed"], "unadmitted draft:" + original)["gm"]
                        require(sha_text(prose) == prior["scene_sha256"], "Recovery scene mismatch")
                        body["repair_prose"] = prose
                    else:
                        require("repair_projection" not in body, "Repair projection requires matching draft")
                result = execute(op, body, state, pins_dir, seal, live=True, emit=emit)
                if "repair_prose" in body and result.get("status") == "saved":
                    saved_files[RECOVERY] = {"nonce": nonce, "cleared": True}
                if result.get("status") == "prepared":
                    saved_files[PREPARED] = {"id": nonce, "sealed": result.pop("capsule")}
                    result.pop("pin_cache", None)
                    result["prepared"] = nonce
    except PeerQuestion as question:
        result = {"status": "consultation", "from": question.sender, "to": "gpt",
                  "question": question.question, "question_basis": _question_basis(op, request["payload"])}
    except ReviewDraft as draft:
        saved_files[RECOVERY] = {"nonce": nonce, "sealed": _encrypt(seal, {
            "capsule": draft.capsule, "review": {"gm": draft.gm,
            "projection": draft.projection, "writer_input": draft.writer_input,
            "submission": draft.submission}}, "publication draft:" + nonce)}
        result = {"status": "draft", "scene_sha256": sha_text(draft.gm), "saved": False,
                  "reason": draft.phase, "recoverable": True}
    except PublicationDraft as draft:
        # Seal the admitted delta and exact source snapshot, never expose
        # author-only material on the public transport branch. This is not a
        # game-state write. A subsequent resume performs CAS only.
        result = {"status": "draft", "scene_sha256": sha_text(draft.gm), "saved": False,
                  "reason": draft.phase, "recoverable": True}
        try:
            saved_files[RECOVERY] = {"nonce": nonce, "sealed": _encrypt(
                seal, {"capsule": draft.capsule, "accepted": draft.accepted},
                "publication draft:" + nonce)}
        except (ValueError, TypeError, OSError):
            saved_files[RECOVERY] = {"nonce": nonce, "sealed": _encrypt(
                seal, {"gm": draft.gm}, "unadmitted draft:" + nonce)}
            result["recoverable"] = False
        emit({"stage": "publication_draft", "recoverable": result["recoverable"]})
    except DraftAvailable as draft:
        # No confirmed transition exists. Preserve prose for diagnosis only.
        saved_files[RECOVERY] = {"nonce": nonce, "sealed": _encrypt(
            seal, {"gm": draft.gm}, "unadmitted draft:" + nonce)}
        result = {"status": "draft", "scene_sha256": sha_text(draft.gm), "saved": False,
                  "recoverable": False, "reason": draft.phase}
    except NeedsArbitration as required:
        result = {"status": "needs_prepare", "reason": "The scene requires the normal mechanical preparation."}
        if required.dispatch is not None:
            result["event_window"] = required.dispatch
    except ProviderUnavailable as error:
        result = {"status": "unavailable", "role": error.role, "reason": error.reason}
    except gitio.Conflict:
        result = {"status": "conflict"}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as error:
        # The transport branch is public. Do not copy arbitrary hidden validation
        # data or private model output into a readable error response.
        result = {"status": "error", "reason": type(error).__name__,
                  "detail": "Technical state or projection validation failed."}
        if "repair_prose" in body and prior.get("status") == "draft":
            # Never lose the sealed original on a failed editorial repair.
            result = {k: v for k, v in prior.items() if k not in ("nonce", "request_sha256", "roles")}
            result["recovery_nonce"] = prior.get("recovery_nonce", prior["nonce"])
            message = str(error)
            # Classify failure without publishing hidden facts or prose.
            categories = ("Narrative Engine", "PLAYER_GATE", "stale review", "time jump crossed",
                          "Missing player-agency review", "Invalid", "World did not accept",
                          "predecessor", "sequence gap", "No actual scene evidence", "Unknown actor",
                          "The game snapshot has moved", "contradiction", "entity transition", "worn")
            result["repair_failure"] = next((s for s in categories if s.casefold() in message.casefold()), type(error).__name__)
            import traceback
            result["repair_trace"] = [f"{Path(frame.filename).name}:{frame.name}:{frame.lineno}"
                                      for frame in traceback.extract_tb(error.__traceback__)[-8:]]
    _fold_output(result.get("status") == "saved")
    roles = ROLES
    if body.get("model") == "nemotron-3-ultra" or body.get("target") == "nemotron_probe":
        from .nemotron_live import ROLES as roles
    elif op in ("resume", "discard_draft"):
        roles = prior.get("roles", ROLES)
    envelope = {"nonce": nonce, "roles": roles, **result, "request_sha256": digest}
    saved_files[RESULT] = envelope
    started = monotonic()
    _send(chat, ref, raw, saved_files)
    emit({"stage": "publish_result", "seconds": round(monotonic() - started, 3)})
    emit({"stage": "execution_total", "status": result["status"],
          "seconds": round(monotonic() - total_start, 3)})
    return envelope


def worker(chat, state):
    ref = os.environ["NPR_CHAT_REF"]
    require(ref in {"refs/heads/npr/chat", "refs/heads/architecture/literary-orchestration"},
            "Invalid chat ref")
    server, seal = _server_key()
    raw = (chat / REQUEST).read_bytes() if (chat / REQUEST).is_file() else None
    request = object_response(raw) if raw else {"op": "bootstrap"}
    if request.get("schema") == PLAIN_SCHEMA:
        return _plain_worker(chat, state, ref, raw, request, seal)
    if request["op"] == "bootstrap":
        _send(chat, ref, raw, {PUBLIC: {"server": _b64(server.public_key().public_bytes_raw())}})
        return
    require(set(request) == {"schema", "op", "nonce", "client", "payload"} and request["schema"] == SCHEMA,
            "Invalid command envelope")
    key = _shared(server, request["client"])
    prior = _read(chat / RESULT) if (chat / RESULT).is_file() else {}
    if prior.get("nonce") == request["nonce"]:
        previous = _decrypt(key, prior["payload"], "result:" + request["nonce"])
        _fold_output(previous.get("status") == "saved")
        return
    metadata = {k: v for k, v in request.items() if k != "payload"}
    body = _decrypt(key, request["payload"], dumps(metadata))
    live = ref == "refs/heads/npr/chat"
    saved_files = {}
    try:
        with tempfile.TemporaryDirectory(prefix="npr-pins-") as folder:
            pins_dir = Path(folder)
            available = {}
            if (chat / PINS).is_file():
                available = _decrypt(seal, _read(chat / PINS)["sealed"], "chapter cache")
            if request["op"] == "configure":
                pins = {**available, **body["pins"]}
                context = _context(state, pins_dir, pins)
                saved_files[PINS] = {"sealed": _encrypt(seal, pins, "chapter cache")}
                result = {"status": "ready", "id": context.nxt["cursor"], "roles": ROLES}
            elif request["op"] == "play":
                require(not live, "Use the plain live command for play")
                pins = {**available, **body.pop("pins", {})}
                result = execute_dialogue(body, state, pins_dir, pins, lambda event: print(dumps(event), flush=True),
                                          live=False)
            else:
                if request["op"] == "prepare":
                    body["pins"] = {**available, **body.get("pins", {})}
                result = execute(request["op"], body, state, pins_dir, seal, live=live,
                                 emit=lambda event: print(dumps(event), flush=True))
    except ProviderUnavailable as error:
        result = {"status": "unavailable", "role": error.role, "reason": error.reason}
    except gitio.Conflict:
        result = {"status": "conflict"}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as error:
        result = {"status": "error", "reason": type(error).__name__, "detail": str(error)[:650]}
    _fold_output(result.get("status") == "saved")
    saved_files[RESULT] = {"nonce": request["nonce"],
                           "payload": _encrypt(key, result, "result:" + request["nonce"])}
    _send(chat, ref, raw, saved_files)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    job = sub.add_parser("worker")
    job.add_argument("--chat", type=Path, required=True)
    job.add_argument("--state", type=Path, required=True)
    for name in ("request", "reply"):
        parser = sub.add_parser(name)
        parser.add_argument("--key", type=Path, required=True)
        parser.add_argument("--public", type=Path, required=True)
        if name == "request":
            parser.add_argument("op", choices=("configure", "prepare", "revise", "finish"))
            parser.add_argument("--prepared", type=Path)
            parser.add_argument("--pins", type=Path)
            parser.add_argument("--replay", type=Path)
            parser.add_argument("--new-chat", action="store_true")
        else:
            parser.add_argument("--request", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.command == "worker":
        worker(args.chat, args.state)
        return
    client, public = _safe_key(args.key), _read(args.public)["server"]
    if args.command == "reply":
        print(dumps(get_reply(object_response(sys.stdin.buffer.read()), _read(args.request), public, client)))
        return
    value = sys.stdin.buffer.read().decode("utf-8")
    previous = _read(args.prepared) if args.prepared else {}
    if args.op in ("configure", "prepare"):
        payload = {} if args.op == "configure" else {"player": value, "new_chat": args.new_chat}
        if args.pins:
            payload["pins"] = {p.name: p.read_text(encoding="utf-8") for p in args.pins.iterdir()
                               if p.is_file() and HEX.fullmatch(p.name)}
        if previous.get("pin_cache"):
            payload["pin_cache"] = previous["pin_cache"]
        if args.replay:
            payload["replay"] = _read(args.replay)["replay"]
    else:
        payload = {"capsule": previous["capsule"]}
        if value.strip():
            payload["correction" if args.op == "revise" else "arbitration"] = object_response(value)
    print(dumps(make_request(args.op, payload, public, client)))


if __name__ == "__main__":
    main()
