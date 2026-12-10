from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from PIL import Image

from lib.gamedata_source import GameData
from tools import ag_skill_index, battle_parser
from tools.ag_trigger_engine import build_hypothesis


class BattleActionGaugeTest(TestCase):
    def test_lucia_extra_turn_triggers_one_neko_pull(self):
        lucia = ag_skill_index._parse_skill({
            "name": "强行复写",
            "type": "Active",
            "cd": "4",
            "des": "攻击敌人并附加沉睡。攻击后，生成额外回合。",
            "des2": "攻击敌人并附加沉睡。",
        }, "归还者璐茜娅", 1)
        neko = ag_skill_index._parse_skill({
            "name": "疯猫的混沌",
            "type": "Passive",
            "cd": "2",
            "des": "当敌人生成额外回合时，解除自身所有负面效果，随后自身行动值提升[25–40%]。",
        }, "猫祭", 1)
        base_pull = {
            "direction": "pull", "target": "self", "trigger": "conditional",
            "magnitude": {"kind": "fixed", "value": 25.0, "raw": "25%"},
        }
        with patch.object(ag_skill_index, "_gamedata_ag_effects", return_value=[base_pull]):
            ag_skill_index._merge_gamedata_effects([neko], "猫祭")
        self.assertFalse(neko.generates_extra_turn)

        team = [{"name": "归还者璐茜娅", "side": "enemy"}, {"name": "猫祭", "side": "ally"}]
        index = {"归还者璐茜娅": {"skills": [lucia]}, "猫祭": {"skills": [neko]}}
        observed = {
            "fresh": {("归还者璐茜娅", "enemy"): [1], ("猫祭", "ally"): [1]},
            "seen": {("归还者璐茜娅", "enemy"): True, ("猫祭", "ally"): True},
        }
        for cooldowns in (None, observed):
            with self.subTest(observed=bool(cooldowns)):
                result = build_hypothesis(team, "归还者璐茜娅", index, 1, cooldowns)
                self.assertTrue(result["first_skill_can_grant_extra_turn"])
                self.assertEqual(len(result["chain"]), 1)
                pull = result["chain"][0]
                self.assertEqual(pull["trigger"], "on_enemy_extra_turn")
                self.assertEqual(pull["magnitude"], "25%~40%")
                self.assertEqual(bool(pull.get("confirmed")), bool(cooldowns))

    def test_soul_burn_does_not_imply_an_extra_turn(self):
        skill = ag_skill_index._parse_skill({
            "des": "攻击敌人。",
            "burst": "施展后产生追加回合。",
        }, "米德", 2)
        self.assertFalse(skill.generates_extra_turn)

    def test_distinct_effects_with_same_base_value_are_preserved(self):
        skill = ag_skill_index.Skill(slot=1, ag_effects=[{
            "direction": "pull", "target": "self", "trigger": "on_enemy_extra_turn",
            "magnitude": {"kind": "range", "min": 25.0, "max": 40.0},
        }])
        base_pull = {
            "direction": "pull", "target": "self", "trigger": "conditional",
            "magnitude": {"kind": "fixed", "value": 25.0, "raw": "25%"},
        }
        distinct_pull = {**base_pull, "target": "all"}
        with patch.object(ag_skill_index, "_gamedata_ag_effects",
                          return_value=[base_pull, distinct_pull]):
            ag_skill_index._merge_gamedata_effects([skill], "示例角色")
        self.assertEqual([effect["target"] for effect in skill.ag_effects], ["self", "all"])

    def test_initial_zero_cannot_identify_first_actor(self):
        rows = [
            {"name": "米德", "side": "ally", "action_value": 0, "acting": False},
            {"name": "归还者璐茜娅", "side": "enemy", "action_value": 3, "acting": False},
        ]
        with Image.new("RGB", (1, 1)) as image:
            characters = battle_parser._post_process(rows, image)
        self.assertFalse(any(row["acting"] for row in characters))
        self.assertEqual(
            battle_parser._find_first_actor([{"phase": "pre", "characters": characters}]),
            (None, None),
        )

    def test_post_run_preserves_overflow_and_uses_unique_acting_row(self):
        rows = [
            {"name": "归还者璐茜娅", "side": "enemy", "action_value": 0, "acting": False},
            {"name": "米德", "side": "ally", "action_value": 87, "acting": False},
            {"name": "猫祭", "side": "ally", "action_value": 111, "acting": False},
        ]
        with Image.new("RGB", (1, 1)) as image:
            characters = battle_parser._post_process(rows, image)
        post = {"phase": "post", "characters": characters}
        self.assertEqual(battle_parser._find_first_actor([post]), ("归还者璐茜娅", "enemy"))
        self.assertEqual(next(row["action_value"] for row in characters if row["name"] == "猫祭"), 111)
        next(row for row in characters if row["name"] == "米德")["acting"] = True
        self.assertEqual(battle_parser._find_first_actor([post]), (None, None))


class PreRunValidityTest(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.source = GameData(directory)
        self.source.roles = {"H183": {}, "H165": {}}
        self.source.status = {
            "Stealth": {"has_row_icon": True},
            "Knowledge": {"has_row_icon": True},
        }
        self.enterContext(patch.object(battle_parser, "_gamedata", return_value=self.source))
        self.enterContext(patch.object(battle_parser, "_rule1_mode", return_value="on"))
        self.enterContext(patch.object(battle_parser, "_log_rule1_shadow"))

    def validate(self, role, detected=(), source="gamedata"):
        return battle_parser._validate_pre_screenshot({
            "characters": [{"name": role, "action_value": 1}],
            "row_buffs": [dict.fromkeys(detected, 1)],
            "buff_source": source,
        }, None)

    def test_mead_absence_is_valid_even_in_strict_mode(self):
        self.source.role_grants["H183"] = {
            "pre_grants": ["Stealth"],
            "grants": [{
                "id": "Stealth", "entry": True, "phase": "pre",
                "advisory": False, "rate": 0.7,
            }],
        }
        self.assertEqual(self.validate("H183"), (True, []))

    def test_guaranteed_start_status_still_checked_in_strict_mode(self):
        for rate in (None, 1.0):
            with self.subTest(rate=rate):
                self.source.role_grants["H165"] = {
                    "pre_grants": ["Knowledge"],
                    "grants": [{
                        "id": "Knowledge", "entry": True, "phase": "pre",
                        "advisory": False, "rate": rate,
                    }],
                }
                valid, warnings = self.validate("H165")
                self.assertFalse(valid)
                self.assertIn("Knowledge", warnings[0])
                self.assertEqual(self.validate("H165", ("Knowledge",)), (True, []))

    def test_legacy_text_fallback_cannot_reject_screenshot(self):
        with patch.object(battle_parser, "get_character_skill_info",
                          return_value={"has_entry_buff": True}):
            self.assertEqual(self.validate("H183", source="manual"), (True, []))


def speed_report():
    return {
        "mode": "pair", "analysis_mode": "full", "screenshot_phases": ["pre", "post"],
        "pre_valid": True,
        "characters": [
            {"name": "米德", "side": "ally", "aliases": ["Mead"],
             "init_action_value": 1, "current_action_value": 87},
            {"name": "猫祭", "side": "ally", "init_action_value": 4, "current_action_value": 111},
            {"name": "归还者璐茜娅", "side": "enemy", "init_action_value": 3,
             "current_action_value": 0, "acting": True, "effective_current_action_value": 100},
            {"name": "紫烟", "side": "enemy", "init_action_value": 3, "current_action_value": 53},
        ],
        "warnings": ["[shadow] 观察提示"],
        "ag_trigger_hypothesis": {
            "first_actor": "归还者璐茜娅", "first_actor_skill": "S2 强行复写",
            "first_skill_observed": True,
            "chain": [{"char": "猫祭", "side": "ally", "skill": "S2", "direction": "pull",
                       "magnitude": "25%~40%", "target": "self", "confirmed": True}],
            "not_triggered": [{"char": "米德", "skill": "S3"}],
        },
        "allies": [{"name": "米德"}, {"name": "猫祭"}],
        "raw_format": "duplicate",
    }


class SpeedBriefTest(TestCase):
    def test_reference_ignores_effect_on_other_ally(self):
        from tools.speed_check import estimate_battle
        summary, clarification = estimate_battle(speed_report(), {"Mead": 228})
        self.assertFalse(clarification)
        self.assertIn("归还者璐茜娅约 257.16", summary)
        self.assertIn("紫烟约 132.56", summary)
        self.assertIn("米德 228 速", summary)
        self.assertNotIn("猫祭", summary)

    def test_relevant_fixed_effect_applied_and_range_prompts(self):
        from tools.speed_check import estimate_battle

        report = speed_report()
        report["ag_trigger_hypothesis"]["chain"].append({
            "char": "米德", "side": "ally", "skill": "S2", "direction": "pull",
            "magnitude": "10%", "target": "self", "confirmed": True,
        })
        summary, clarification = estimate_battle(report, {"米德": 228})
        self.assertFalse(clarification)
        self.assertIn("归还者璐茜娅约 291", summary)
        self.assertIn("米德 +10%", summary)
        summary, clarification = estimate_battle(report, {"猫祭": 228})
        self.assertFalse(summary)
        self.assertIn("猫祭 S2", clarification)
        self.assertIn("多少行动值", clarification)

    def test_uncertain_ocr_row_blocks_direct_estimate(self):
        from tools.speed_check import estimate_battle

        report = speed_report()
        report["characters"][0]["name_status"] = "uncertain"
        summary, clarification = estimate_battle(report, {"米德": 228})
        self.assertFalse(summary)
        self.assertIn("核对「米德」的角色名", clarification)

    def test_compact_payload_retains_blockers_and_drops_duplicates(self):
        from tools.speed_check import compact_battle

        report = speed_report()
        report.update(pre_valid=False, pre_valid_reasons=["截图需核对"])
        report["warnings"].append("截图需核对")
        compact = compact_battle(report)
        self.assertNotIn("allies", compact)
        self.assertNotIn("raw_format", compact)
        self.assertNotIn("warnings", compact)
        self.assertNotIn("not_triggered", compact["ag_trigger_hypothesis"])
        self.assertEqual(compact["pre_valid_reasons"], ["截图需核对"])
        self.assertEqual(len(compact["characters"]), 4)


class SpeedFollowupTest(IsolatedAsyncioTestCase):
    async def test_can_add_reference_or_ask_details_without_repeating_ocr(self):
        import json
        from agent.cognitive_state import current_generation, current_scope
        from agent.context import _current_user_id
        from tools import speed_check

        self.addCleanup(speed_check._recent.clear)
        current_generation.set(2)
        current_scope.set("test-conversation")
        _current_user_id.set("first-user")
        ocr = AsyncMock(return_value=json.dumps(speed_report()))
        with patch.object(speed_check, "parse_battle_screenshots", ocr):
            first = json.loads(await speed_check.battle_screenshot_tool(["a.jpg", "b.jpg"]))
            self.assertNotIn("summary", first)
            self.assertTrue(first["details_available"])
            brief = json.loads(await speed_check.battle_screenshot_tool(reference_speeds={"米德": 228}))
            self.assertIn("257.16", brief["summary"])
            details = await speed_check.battle_screenshot_tool(detail=True)
            self.assertIn("猫祭 4% → 111%", details)
            self.assertIn("25%~40%", details)
            self.assertIn("冷却已确认", details)
            for user, scope, generation in (
                ("second-user", "test-conversation", 2),
                ("first-user", "other-conversation", 2),
                ("first-user", "test-conversation", 3),
            ):
                _current_user_id.set(user)
                current_scope.set(scope)
                current_generation.set(generation)
                self.assertIn("error", json.loads(await speed_check.battle_screenshot_tool(detail=True)))
            ocr.assert_awaited_once()


class BoundBattlePathTest(IsolatedAsyncioTestCase):
    async def test_missing_bound_path_never_enters_fuzzy_lookup(self):
        with (
            patch.object(battle_parser, "_resolve_screenshot_path") as repair,
            patch.object(battle_parser.os.path, "isfile", return_value=False),
        ):
            result = await battle_parser.parse_battle_screenshots(["gone.png"], repair_paths=False)
        self.assertIn("图片已失效", result)
        repair.assert_not_called()
