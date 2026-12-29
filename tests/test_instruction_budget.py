"""Инструкции ведущего не должны снова разрастись и разойтись."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rpg_engine import hot  # noqa: E402

SKILL = ROOT / "skills/dark-literary-gm"
from rpg_engine.limits import RULES as BUDGET  # noqa: E402  — пределы в одном месте


class InstructionBudgetTest(unittest.TestCase):
    def test_instruction_files_stay_within_budget(self):
        for name, limit in BUDGET.items():
            size = len((ROOT / name).read_text(encoding="utf-8"))
            self.assertLessEqual(size, limit, f"{name}: {size} знаков, предел {limit}. Замени правило, не добавляй.")

    def test_architecture_budgets_and_boot_match_live_contract(self):
        from rpg_engine import limits
        arch = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
        boot = (ROOT / "campaigns/shiki/BOOT.md").read_text(encoding="utf-8")
        for role in ("GPT", "DeepSeek", "E5", "NPR"):
            self.assertIn(role, arch)
        self.assertIn("Никакого Nemotron в игровом цикле", arch)
        self.assertIn("Единая личность мастера", arch)
        self.assertIn("Никаких дополнительных моделей", arch)
        self.assertIn("не входит в NEXT, TURN", arch)
        for action in ("prepare", "revise", "finish", "saved"):
            self.assertIn(action, boot)
        self.assertIn("не игровой ход", boot)

    def test_router_has_no_priority_patches(self):
        for name in ("AGENTS.md", "campaigns/shiki/GM_CORE.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?m)^#+ .*\bP0\b", f"{name}: разделы-заплатки «P0» запрещены")

    def test_source_priority_persists_in_live_rules(self):
        router = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        core = (ROOT / "campaigns/shiki/GM_CORE.md").read_text(encoding="utf-8")
        memory = (ROOT / "docs/GENERAL_MEMORY.md").read_text(encoding="utf-8")
        for term in ("последний меняющий ход", "Сводка — навигатор", "прямая поправка игрока"):
            self.assertIn(term.lower(), router.lower())
        for term in ("последнее действительное изменение", "Источник сильнее сводки"):
            self.assertIn(term, core)
        for term in ("Ранний первоисточник", "поздняя прямая поправка"):
            self.assertIn(term, memory)

    def test_nextpack_carries_source_priority_and_conflict_gate(self):
        from rpg_engine import nextpack
        self.assertIn("последний меняющий ход", nextpack.SOURCE_PRIORITY)
        source = (ROOT / "rpg_engine/nextpack.py").read_text(encoding="utf-8")
        self.assertIn('pack["source_priority"] = SOURCE_PRIORITY', source)
        self.assertIn('pack["source_review"] = {', source)
        self.assertIn('"contradiction"', source)

    def test_router_points_to_existing_files(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for path in ("campaigns/shiki/GM_CORE.md", "campaigns/shiki/BOOT.md",
                     "docs/ARCHITECTURE.md", "docs/SCENE_PIPELINE.md"):
            self.assertIn(path, text)
            self.assertTrue((ROOT / path).is_file(), path)
    def test_dark_reset_retires_only_live_editorial_layer(self):
        from rpg_engine.authorial import reset_pack, DARK_FORM
        packet = {"next_id": "s48.text.030", "directives": {"standing": ["old style"]},
                  "form": "old", "scene_review": {"cue": "old"}, "echo": {"from": "s12.text.001"},
                  "dice": {"x": 1}, "scene_context": {"shiki": {"body": "injured"}},
                  "canon": {"items": ["fact"]}}
        result = reset_pack(packet)
        self.assertNotIn("directives", result)
        self.assertNotIn("scene_review", result)
        self.assertEqual(result["form"], DARK_FORM)
        self.assertEqual(result["echo"]["from"], "s12.text.001")
        self.assertEqual(result["dice"], {"x": 1})
        self.assertEqual(result["scene_context"]["shiki"]["body"], "injured")
        self.assertEqual(result["canon"], {"items": ["fact"]})
        self.assertEqual(reset_pack({"next_id": "s48.text.029", "form": "old"})["form"], "old")

    def test_rules_document_the_turn_schema(self):
        text = (ROOT / "campaigns/shiki/RULES.md").read_text(encoding="utf-8")
        self.assertIn(hot.TURN_SCHEMA, text)
        for kind in hot.PACT_EVENT_POINTS:
            self.assertIn(f"`{kind}`", text)
        example = re.search(r"```json\n(.*?)\n```", text, re.S).group(1)
        import json
        turn = json.loads(example)
        hot.validate_turn(turn)
        state = {"session": 4, "cursor": {"id": "s04.text.044", "seq": 44, "at": "0006-10-01T07:10:00"},
                 "cast": {"nori": {"knows": []}, "sayu": {}}, "threads": {"tetsu": {"state": "x"}},
                 "offscreen": {"clocks": {"gate": {"what": "x"}}}, "pact": {"bound_at": "0006-09-27T06:30:19"}}
        self.assertTrue(hot.apply_turn(state, turn))
        self.assertNotIn("sayu", state["cast"])
        self.assertIn("new_clock", state["offscreen"]["clocks"])

    def test_core_and_skill_do_not_fail_their_own_rules(self):
        for name in ("campaigns/shiki/GM_CORE.md", "campaigns/shiki/ref/MEDICINE.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            for banned in ("обучени", "понятным русским названием", "границы согласия"):
                self.assertNotIn(banned, text, f"{name}: вернулось отменённое правило «{banned}»")


if __name__ == "__main__":
    unittest.main()
