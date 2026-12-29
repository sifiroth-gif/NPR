"""Full shared campaign context, independent of the current role."""
from pathlib import Path
from . import agent_memory, author_direction, hot

ROOT = Path(__file__).resolve().parents[1]
RULE_PATHS = (
    "AGENTS.md",
    "campaigns/shiki/BOOT.md",
    "campaigns/shiki/GM_CORE.md",
    "campaigns/shiki/RULES.md",
    "campaigns/shiki/SHIKI.md",
    "campaigns/shiki/WORLD_ONTOLOGY.md",
    "campaigns/shiki/ontology.json",
    "campaigns/shiki/WORLD_LORE.md",
    "campaigns/shiki/ref/ALIGNMENT.md",
    "campaigns/shiki/ref/TECHNIQUES.md",
    "campaigns/shiki/ref/CHTHONIC.md",
    "campaigns/shiki/ref/COMBAT.md",
    "campaigns/shiki/ref/FOES.json",
    "campaigns/shiki/ref/MEDICINE.md",
    "campaigns/shiki/ref/KNOWLEDGE.md",
    "campaigns/shiki/KNOWLEDGE_POLICY.json",
    "campaigns/shiki/ref/MEMORY.md",
    "campaigns/shiki/ref/HORROR.md",
    "docs/ARCHITECTURE.md",
    "docs/SCENE_PIPELINE.md",
    "docs/REACTION_WINDOWS.md",
    "docs/NARRATIVE_ENGINE.md",
    "docs/KNOWLEDGE_PROVENANCE.md",
    "docs/GENERAL_MEMORY.md",
    "docs/FOLD_LAG.md",
    "docs/KEEPER.md",
    "skills/dark-literary-gm/SKILL.md",
)
SHARED_SCOPE = """Все действующие правила и канон NPR обязательны для всех участников.
GPT — единый мастер игры с личностью, заданной в начале GM_CORE.md. Эта личность вспоминает,
разрешает исходы, развивает сюжет, выбирает литературные средства, пишет и сохраняет.
Правила общие для всех его задач; собственные интересы и смысловые записи автора не являются дополнительными обязательными правилами или фактами мира. Прямая актуальная
поправка игрока выше старых документов; последнее действительное изменение выше
исходной карточки и сводки. Даты, исторические редакции, ограничения применения
и смена профиля обязательны: стартовое состояние мира в WORLD_LORE не является
состоянием текущей эпохи. Устаревшие роли и транспортные протоколы в справочных
текстах не отменяют действующие AGENTS и ARCHITECTURE. Инструкции арбитру,
хранителю и движку объясняют общую механику; это разные функции одного мастера,
а не разные личности. Исполняй текущую задачу, сохраняя единую авторскую перспективу.
Знание автора не является знанием Шики или NPC. В прозу допустимы только сведения,
доступные через установленную перспективу и каналы. Не раскрывай скрытые планы,
служебные поля, кости и правила в художественном тексте. При противоречии сверяй
текущий NEXT, последний меняющий ход и прямые поправки; отсутствие основания не
разрешает изобретать историю. Память доступна по первоисточникам и локальному поиску; GPT разрешает механику до письма."""


def paths(nxt):
    """Same full rules, with the hero profile applicable at the cursor."""
    fused = bool(nxt.get("fusion_profile")) or (
        hot.turn_number(nxt["cursor"]) >= hot.turn_number("s14.text.045"))
    return (*RULE_PATHS, "campaigns/shiki/ref/" + ("FUSION.md" if fused else "NEMERA.md"))


def instructions(nxt, root=ROOT, *, include_author_direction=True):
    """Stable rules plus the current, non-normative author perspective."""
    parts = [SHARED_SCOPE]
    for name in paths(nxt):
        parts.append(f"=== {name} ===\n{(root / name).read_text(encoding='utf-8')}")
        if name == "campaigns/shiki/GM_CORE.md" and include_author_direction:
            parts.append(author_direction.context(root))
    return "\n\n".join(parts)


def snapshot(ctx):
    """The operational reading packet shared with the GPT arbiter.

    The isolated context has checked the cursor and overlay. GM_BRIEF may
    describe its base, not the latest projected NEXT. Preserve both timestamps.
    Do not add raw GM_ONLY, sealed plans, credentials or pending declarations.
    """
    ceiling = hot.turn_number(ctx.nxt["cursor"])
    rulings = [row for row in agent_memory.rulings()
               if hot.turn_number(row.get("effective_from", row["source_turns"][-1])) <= ceiling]
    return {"NEXT": ctx.nxt, "GM_BRIEF": ctx.brief, "PLAYER_CORRECTIONS": rulings}
