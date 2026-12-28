"""零外部库卡牌智能兜底引擎（card_fallback）与 deck.py 集成单元测试。"""
import importlib
import json
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from test_hif_behavior import COMMON, PRODUCE, ROOT, _Context
from extensions.hif import card_fallback


class CardFallbackEngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = card_fallback.load_card_metadata()
        cls.target_cards = json.loads(
            (ROOT / "extensions/hif/catalog/hif_target_card_catalog.json").read_text(encoding="utf-8")
        )

    def test_card_fallback_imports_without_maa(self):
        blocked = {k: None for k in ("maa", "maa.context", "maa.custom_action", "maa.agent.agent_server")}
        with patch.dict(sys.modules, blocked):
            mod = importlib.import_module("extensions.hif.card_fallback")
            self.assertIsNotNone(mod)

    def test_all_pidol_cards_are_protected_both_upgraded_and_unupgraded(self):
        pidol_cards = [c for c in self.target_cards if c.get("sourceType") == "pIdol"]
        self.assertGreaterEqual(len(pidol_cards), 180)
        for card in pidol_cards:
            upgraded_name = card["name"]
            plain_name = upgraded_name.rstrip("+＋")
            s_up, r_up = card_fallback.rank_removal_candidate(upgraded_name, metadata=self.meta)
            s_pl, r_pl = card_fallback.rank_removal_candidate(plain_name, metadata=self.meta)
            self.assertEqual(r_up, "pidol_unique_protected", upgraded_name)
            self.assertEqual(r_pl, "pidol_unique_protected", plain_name)
            self.assertLess(s_up, 0)
            self.assertLess(s_pl, 0)

    def test_removal_hierarchy_and_unknown_card_protection(self):
        pidol_card = next(c["name"] for c in self.target_cards if c.get("sourceType") == "pIdol")
        normal_r = next(c["name"] for c in self.target_cards if c.get("sourceType") == "produce" and c.get("rarity") == "R")
        normal_ssr = next(c["name"] for c in self.target_cards if c.get("sourceType") == "produce" and c.get("rarity") == "SSR")

        s_trouble, r_trouble = card_fallback.rank_removal_candidate("眠気", metadata=self.meta)
        s_basic_plain, _ = card_fallback.rank_removal_candidate("表現の基本", metadata=self.meta)
        s_basic_plus, _ = card_fallback.rank_removal_candidate("表現の基本+", metadata=self.meta)
        s_r, _ = card_fallback.rank_removal_candidate(normal_r, metadata=self.meta)
        s_ssr, _ = card_fallback.rank_removal_candidate(normal_ssr, metadata=self.meta)
        s_unknown, r_unknown = card_fallback.rank_removal_candidate("未収録の新カードX", metadata=self.meta)
        s_prio, r_prio = card_fallback.rank_removal_candidate(normal_r, priority_card_names=[normal_r], metadata=self.meta)
        s_custom, r_custom = card_fallback.rank_removal_candidate(normal_r, custom_card_names=[normal_r], metadata=self.meta)
        s_pidol, _ = card_fallback.rank_removal_candidate(pidol_card.rstrip("+"), metadata=self.meta)

        self.assertEqual(r_trouble, "trouble_card")
        self.assertEqual(r_unknown, "unknown_card_protected")
        self.assertEqual(r_prio, "priority_card_protected")
        self.assertEqual(r_custom, "custom_target_protected")
        self.assertGreater(s_trouble, s_basic_plain)
        self.assertGreater(s_basic_plain, s_basic_plus)
        self.assertGreater(s_basic_plus, s_r)
        self.assertGreater(s_r, s_ssr)
        self.assertGreater(s_ssr, 0)
        self.assertLess(s_prio, 0)
        self.assertGreater(s_prio, s_custom)
        self.assertGreater(s_custom, s_unknown)
        self.assertGreater(s_unknown, s_pidol)

    def test_acquisition_and_copy_fallbacks(self):
        normal_r = next(c["name"] for c in self.target_cards if c.get("sourceType") == "produce" and c.get("rarity") == "R")
        sense_ssr = next(
            c["name"] for c in self.target_cards
            if c.get("sourceType") == "produce" and c.get("rarity") == "SSR" and c.get("plan") == "sense"
        )
        # 1) 游戏推荐位最高优先
        pick_rec = card_fallback.choose_acquisition_candidate(
            [sense_ssr, normal_r, "表現の基本"], profession="集中", recommended_index=1, metadata=self.meta,
        )
        self.assertEqual(pick_rec, {"index": 1, "reason": "game_recommended"})

        # 2) 无推荐位时：同流派 SSR 胜过基本卡与低稀有度卡
        pick_meta = card_fallback.choose_acquisition_candidate(
            ["眠気", normal_r, sense_ssr], profession="集中", metadata=self.meta,
        )
        self.assertEqual(pick_meta["index"], 2)

        # 3) 复制兜底：高优出牌卡 > 高稀有度非基本卡 > 基本卡
        pick_copy = card_fallback.choose_copy_candidate(
            ["表現の基本+", normal_r, sense_ssr], profession="集中", priority_card_names=[normal_r], metadata=self.meta,
        )
        self.assertEqual(pick_copy["index"], 1)
        self.assertEqual(pick_copy["reason"], "priority_profile_card")

        pick_copy_rarity = card_fallback.choose_copy_candidate(
            ["表現の基本+", normal_r, sense_ssr], profession="集中", metadata=self.meta,
        )
        self.assertEqual(pick_copy_rarity["index"], 2)

    def test_exchange_auto_protects_pidol_at_slot0_and_removes_trouble_or_normal(self):
        pidol_plain = next(c["name"].rstrip("+") for c in self.target_cards if c.get("sourceType") == "pIdol")
        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
        action.CARD_GRID = [(10, 10), (20, 20)]
        action._replacement_targets = lambda _c: ["不存在的名单卡", action.TARGET]
        clicks = []
        tasker = NS(stopping=False, controller=NS(
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        ))
        context = _Context({})
        context.tasker = tasker
        names = {(10, 10): pidol_plain, (20, 20): "眠気"}
        action._swap_out_options = lambda _c: {}
        action._customized_card = lambda _img: False
        action._wait_stable_name = lambda _c: (object(), names[clicks[-1]])
        action._confirm_exchange = lambda _c, _img: True
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto, "_delete_card_exchange_count", 0), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(context, None))
        # 第 1 格为未强化固有卡，必须受到保护，最终换出第 2 格 眠気
        self.assertEqual(clicks[-1], (20, 20))

    def test_card_swap_fallback_uses_metadata_instead_of_blind_slot0(self):
        sense_ssr = next(
            c["name"] for c in self.target_cards
            if c.get("sourceType") == "produce" and c.get("rarity") == "SSR" and c.get("plan") == "sense"
        )
        action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
        action.reset_redraw_state()
        action.reset_delete_card_state()
        slots = action.CARD_SLOTS
        scanned_names = {slots[0]: "表現の基本", slots[1]: sense_ssr, slots[2]: "眠気"}
        clicks = []
        context = _Context({
            PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2},
            action.LESSON_REDRAW_NODE: {"enabled": False},
        })
        context.tasker = NS(stopping=False, controller=NS(
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        ))
        action._load_swap_want = lambda _c: [{"name": "不存在的想要卡"}]
        action._read_candidate_card = lambda _c, pos: scanned_names[pos]
        action._click_next = lambda _c: clicks.append("next")
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(context, None))
        self.assertEqual(clicks[-2:], [slots[1], "next"])


if __name__ == "__main__":
    unittest.main()
