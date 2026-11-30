"""Pre-publication entity-claim review; not a general-purpose NLP truth engine.

Explicit world assertions are checked against the sourced ledger. Narrow
high-confidence prose patterns catch obvious narrator contradictions, while
NPC speech, testimony and guesses remain separate epistemic claims.
"""
from __future__ import annotations

from datetime import datetime
import re

from . import entity_memory

ADULT = re.compile(r"\b(?:взросл(?:ый|ая|ое|ого|ому|ым|ым|ого|ой)|совершеннолетн(?:ий|яя|его|им)|adult)\b", re.I)
YOUNG = re.compile(r"\b(?:мальчик|девочка|подрост(?:ок|ка)|ребенок|ребёнок|teenager)\b", re.I)
MAN = re.compile(r"\b(?:мужчин(?:а|ой|у|ы)|man)\b", re.I)
WOMAN = re.compile(r"\b(?:женщин(?:а|ой|у|ы)|woman)\b", re.I)
NON_ASSERTION = re.compile(
    r"\b(?:сказал|сказала|утверждал|называл|обозвал|решил|казалось|"
    r"предположил|считала|ошибочн|якобы|по\s+словам|слухам|"
    r"не\s+был|не\s+являлся|not|thought|claimed|mistaken)\b", re.I)
AGE_NUMBER = re.compile(r"\b(\d{1,3})\s*(?:лет|года|год|years?\s+old)\b", re.I)
AGE_SEED = re.compile(r"\b(\d{1,3})\b")
RUSSIAN_AGE = {"деся": 10, "одиннадц": 11, "двенадц": 12, "тринадц": 13,
               "четырнадц": 14, "пятнадц": 15, "шестнадц": 16,
               "семнадц": 17, "восемнадц": 18, "девятнадц": 19}


def _clean(s):
    return " ".join(str(s or "").casefold().replace("ё", "е").split())


def _now_and_observed_close(fact, now):
    """An age-at-observation claim only constrains nearby game time."""
    observed = fact.get("observed_at") or fact.get("recorded_at")
    if not observed or not now:
        return False
    try:
        days = (datetime.fromisoformat(now) - datetime.fromisoformat(observed)).days
    except (ValueError, TypeError):
        return False
    return 0 <= days <= 365


def _active(card, name, at=None):
    return [fact for fact in card.get("facts", [])
            if fact.get("field") == name and entity_memory.active_at(fact, at)]


def assertions_errors(ledger, turn):
    """Validate voluntarily supplied typed assertions (review.entity_claims).

    A narrator must cite an existing fact or a matching proposed delta; NPC
    testimony is not treated as canonical truth.
    """
    claims = (turn.get("review") or {}).get("entity_claims") or []
    if not isinstance(claims, list):
        return ["review.entity_claims must be a list"]
    failures = []
    for n, claim in enumerate(claims):
        if not isinstance(claim, dict):
            failures.append(f"entity_claims[{n}] must be an object")
            continue
        entity, field, value = claim.get("entity"), claim.get("field"), claim.get("value")
        channel = claim.get("channel", "narrator")
        source = claim.get("source")
        if not isinstance(entity, str) or not field or value is None or not source:
            failures.append(f"entity_claims[{n}] requires entity, field, value, source")
            continue
        if channel != "narrator":
            if channel not in ("witness", "reported", "document", "inference"):
                failures.append(f"entity_claims[{n}] unknown epistemic channel")
            elif not claim.get("actor"):
                failures.append(f"entity_claims[{n}] non-narrator claim needs actor")
            continue
        card = ledger.get("entities", {}).get(entity)
        existing = _active(card or {}, field, turn.get("at"))
        new = (((turn.get("d") or {}).get("entity_facts") or {}).get(entity) or {}).get("facts+", [])
        matched_old = any(f.get("value") == value and f.get("source") == source
                          for f in existing)
        matched_new = any(f.get("field") == field and f.get("value") == value and
                          f.get("source") == source for f in new)
        if not (matched_old or matched_new):
            failures.append(f"entity_claims[{n}]: unverified narrator fact {entity}.{field}")
    return failures


def prose_errors(ledger, turn):
    """Detect only obvious age/sex assertions tied closely to a known alias.

    Silence here is not a proof of consistency. Quoted speech and attribution
    are deliberately excluded to avoid rewriting NPC deception into world truth.
    """
    raw = turn.get("gm") or ""
    if not raw:
        return []
    errors = []
    # New paragraphs and sentence endings bound identity attribution.
    sentences = re.split(r"(?<=[.!?])\s+|\n+", raw)
    for sentence in sentences:
        stripped = sentence.strip()
        if not stripped or stripped.startswith(("—", "-", "«", '"', ">")):
            continue
        if NON_ASSERTION.search(stripped):
            continue
        for entity, card in ledger.get("entities", {}).items():
            forms = [card.get("label", ""), entity] + list(card.get("aliases", []))
            short = []
            for alias in forms:
                if alias and len(_clean(alias)) >= 5:
                    short.append(re.escape(_clean(alias)))
            if not short:
                continue
            expression = "(?<!\\w)(?:" + "|".join(short[:20]) + ")(?!\\w)"
            clean = _clean(stripped)
            match = re.search(expression, clean)
            if match is None:
                continue
            # Descriptors sufficiently near a named referent; exclude other
            # people introduced with place/relative prepositions.
            tail = clean[match.end():match.end() + 70]
            if re.search(r"\b(?:рядом|возле|перед|около|у\s+кровати|врач|сестра)\b", tail[:25]):
                continue
            # Only appositions or direct subject predicates describe this
            # entity. "Beside recipient6 stood an adult man" describes another.
            if not re.match(r"^\s*(?:[,\-—:]|(?:был|была|стал|стала|оказался|оказалась|являлся|это)\b)", tail):
                continue
            if re.search(r"\bне\s+(?:взросл|мужчин|женщин)", tail[:70]):
                continue
            sex = _active(card, "sex", turn.get("at"))
            if sex:
                value = _clean(sex[-1]["value"])
                male = any(t in value for t in ("мальчик", "мужск", "male", "man"))
                female = any(t in value for t in ("девоч", "женск", "female", "woman"))
                if male and WOMAN.search(tail[:55]):
                    errors.append(f"{entity}.sex: narrator used female description; source {sex[-1]['source']}")
                if female and MAN.search(tail[:55]):
                    errors.append(f"{entity}.sex: narrator used male description; source {sex[-1]['source']}")
            age = _active(card, "age_at_discovery", turn.get("at"))
            if age and _now_and_observed_close(age[-1], turn.get("at")):
                old = AGE_SEED.search(str(age[-1]["value"]))
                base = int(old.group(1)) if old else None
                if base is None:
                    for stem, value in RUSSIAN_AGE.items():
                        if stem in _clean(age[-1]["value"]):
                            base = value
                            break
                if base is not None and base < 18:
                    if ADULT.search(tail[:65]):
                        errors.append(f"{entity}.age: 'adult' contradicts recent source {age[-1]['source']}")
                    said = AGE_NUMBER.search(tail[:65])
                    if said and abs(int(said.group(1)) - base) > 2:
                        errors.append(f"{entity}.age: incompatible recent age; source {age[-1]['source']}")
    return sorted(set(errors))


def transition_errors(ledger, turn):
    """Literal, source-scoped guards for previously invalidated world facts.

    A guard is authored with an explicit fact, never inferred from a search hit.
    Only exact forbidden assertions in narrator paragraphs are errors. Other
    mentions are review cues; dialogue and recollections are not world claims.
    """
    if turn.get("kind") in ("ooc", "technical", "void"):
        return []
    # Apply explicitly declared new transitions first; a legitimate acquisition
    # or other state change can supersede an earlier restriction.
    import copy
    current = copy.deepcopy(ledger)
    entity_memory._update(current, turn)
    scoped = set(((turn.get("d") or {}).get("scene") or {}).get("present") or [])
    errors = []
    at = turn.get("at")
    for entity, card in current.get("entities", {}).items():
        names = [entity, card.get("label", "")] + list(card.get("aliases", []))
        for fact in card.get("facts", []):
            guard = fact.get("narration_guard")
            if not isinstance(guard, dict) or fact.get("superseded_by"):
                continue
            if at and ((fact.get("valid_from") and fact["valid_from"] > at)
                       or (fact.get("valid_until") and fact["valid_until"] <= at)):
                continue
            # A source-confirmed forbidden assertion must be tied to the
            # relevant entity, not an unrelated object/person in the scene.
            phrases = guard.get("forbidden") or []
            if not isinstance(phrases, list):
                continue
            for block in re.split(r"\n\s*\n", turn.get("gm") or ""):
                if block.lstrip().startswith(("**", "—", "–", "«", ">", "#", "<")):
                    continue
                text = _clean(block)
                if entity not in scoped and not any(
                        entity_memory._match(text, n) for n in names if n):
                    continue
                if any(isinstance(phrase, str) and _clean(phrase) and _clean(phrase) in text
                       for phrase in phrases):
                    errors.append(f"{entity}.{fact['field']}: восстановлен отменённый факт; "
                                  f"источник {fact['source']}; актуально {fact['value']!r}")
    return sorted(set(errors))


def guarded_fact_cues(ledger, turn, *, participants=()):
    """A wider mention-based source review, without treating words as facts."""
    if turn.get("kind") in ("ooc", "technical", "void"):
        return []
    scoped = set(participants) | set(((turn.get("d") or {}).get("scene") or {}).get("present") or [])
    notes = []
    for entity, card in ledger.get("entities", {}).items():
        names = [entity, card.get("label", "")] + list(card.get("aliases", []))
        for fact in card.get("facts", []):
            guard = fact.get("narration_guard") or {}
            if not isinstance(guard, dict) or not entity_memory.active_at(fact, turn.get("at")):
                continue
            terms = guard.get("terms") or []
            if not isinstance(terms, list):
                continue
            for block in re.split(r"\n\s*\n", turn.get("gm") or ""):
                if block.lstrip().startswith(("**", "—", "–", "«", ">", "#", "<")):
                    continue
                text = _clean(block)
                if entity not in scoped and not any(entity_memory._match(text, n) for n in names if n):
                    continue
                if any(isinstance(term, str) and _clean(term) and _clean(term) in text for term in terms):
                    notes.append(f"{entity}.{fact['field']}: актуальный факт {fact['value']!r}, "
                                 f"источник {fact['source']}. Не возвращать старое без нового перехода.")
                    break
    return sorted(set(notes))


# These conservative cues catch omission of structured changes. They are
# review prompts, NOT assertions or automatic updates from free prose.
CHANGE_CUES = (
    (re.compile(r"\b(?:оставил[аи]?|выбросил[аи]?|сж[её]г|уничтожил[аи]?|передал[аи]?|потерял[аи]?)\b", re.I),
     re.compile(r"\b(?:плащ\w*|кольц\w*|оружи\w*|меч\w*|свит\w*|метк\w*|ключ\w*|документ\w*|деньг\w*|предмет\w*|экипиров\w*)\b", re.I),
     ("things", "entity_facts"), "передача/утрата предмета"),
    (re.compile(r"\b(?:покинул[аи]?|вышел|вышла|вступил[аи]?|исключ[её]н[аы]?|отр[её]кся|отреклась)\b", re.I),
     re.compile(r"\b(?:организаци\w*|клан\w*|акацуки|отряд\w*|союз\w*|служб\w*)\b", re.I),
     ("cast", "entity_facts"), "изменение принадлежности"),
    (re.compile(r"\b(?:умер(?:ла|ли)?|погиб(?:ла|ли)?|убит(?:а|ы)?|казн[её]н(?:а|ы)?)\b", re.I),
     None, ("body_status", "fight", "cast", "entity_facts"), "смерть/гибель"),
    (re.compile(r"\b(?:сгорел[аио]?|разрушен[аоы]?|уничтожен[аоы]?)\b", re.I),
     re.compile(r"\b(?:убежищ\w*|дом\w*|здани\w*|святилищ\w*|лаборатори\w*|деревн\w*|пещер\w*)\b", re.I),
     ("things", "entity_facts", "scene"), "изменение места"),
)


def transition_cues(turn):
    if turn.get("kind") in ("ooc", "technical", "void"):
        return []
    d = turn.get("d") or {}
    text = "\n".join(p for p in re.split(r"\n\s*\n", turn.get("gm") or "")
                     if not p.lstrip().startswith(("**", "—", "–", "«", ">", "#", "<")))
    notes = []
    for verb, subject, fields, label in CHANGE_CUES:
        for paragraph in text.splitlines():
            if verb.search(paragraph) and (subject is None or subject.search(paragraph)):
                if not any(d.get(field) for field in fields):
                    notes.append(f"Переход состояния ({label}): проверь, что изменённый факт, "
                                 "его источник и отсутствие прежнего состояния внесены в структурную дельту.")
                break
    return notes


def review(ledger, turn):
    errors = entity_memory.claim_errors(ledger, turn)
    errors.extend(assertions_errors(ledger, turn))
    errors.extend(prose_errors(ledger, turn))
    errors.extend(transition_errors(ledger, turn))
    return {"ok": not errors, "errors": sorted(set(errors)),
            "review": guarded_fact_cues(ledger, turn),
            "scope": "typed world assertions and limited literal narration only",
            "rule": "No result can certify every sentence of free prose."}
