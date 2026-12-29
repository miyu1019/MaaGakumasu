"""零外部库卡牌智能兜底引擎（card_fallback）与 deck.py 集成单元测试。"""
import importlib
import json
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from test_hif_behavior import COMMON, MODULES, PRODUCE, ROOT, _Context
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

    def test_detect_recommended_slot_uses_below_card_template_first_then_ocr_fallback(self):
        deck = MODULES["deck"]

        self.assertEqual(deck.RECOMMEND_BADGE_ROI, [60, 947, 600, 92])
        self.assertEqual(deck.RECOMMEND_BADGE_TEMPLATE, "hif/produce/recommend.png")
        resource_root = ROOT / "assets/resource" if (ROOT / "assets/resource").is_dir() else ROOT / "resource"
        tpl_file = resource_root / "base/image" / deck.RECOMMEND_BADGE_TEMPLATE
        self.assertTrue(tpl_file.is_file(), f"缺少推荐徽标模板: {tpl_file}")

        slots = deck.ProduceHIF__ProduceHIFCardSwapAuto.CARD_SLOTS  # [(224,902), (346,902), (506,902)]

        # 1) 模板匹配命中第 3 槽下方（y=965），不再触发 OCR 回退
        tpl_calls = []

        def run_tpl(_node, _img, pipeline_override=None):
            cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            tpl_calls.append(cfg)
            if cfg.get("recognition") == "TemplateMatch":
                return NS(hit=True, filtered_results=[NS(box=[448, 965, 115, 36], score=0.91)])
            self.fail("模板命中推荐徽标时不应再调用 OCR")

        ctx_tpl = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())))),
            run_recognition=run_tpl,
        )
        self.assertEqual(deck._detect_recommended_slot(ctx_tpl, slots), 2)
        self.assertEqual(len(tpl_calls), 1)
        self.assertEqual(tpl_calls[0]["recognition"], "TemplateMatch")
        self.assertEqual(tpl_calls[0]["template"], "hif/produce/recommend.png")
        self.assertEqual(tpl_calls[0]["roi"], [60, 947, 600, 92])

        # 2) 模板未命中时回退同 ROI [60, 947, 600, 92] OCR「おすすめ」，命中第 2 槽
        ocr_calls = []

        def run_fallback(_node, _img, pipeline_override=None):
            cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            ocr_calls.append(cfg)
            if cfg.get("recognition") == "TemplateMatch":
                return NS(hit=False, filtered_results=[])
            return NS(hit=True, filtered_results=[NS(text="おすすめ", box=[300, 970, 92, 30], score=0.93)])

        ctx_ocr = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())))),
            run_recognition=run_fallback,
        )
        self.assertEqual(deck._detect_recommended_slot(ctx_ocr, slots), 1)
        self.assertEqual([c["recognition"] for c in ocr_calls], ["TemplateMatch", "OCR"])
        self.assertEqual(ocr_calls[1]["roi"], [60, 947, 600, 92])
        self.assertEqual(ocr_calls[1]["expected"], "おすすめ")

        # 3) 支给三选一（y=885）同样映射，超出 95px 距离拒绝
        supply_slots = deck.ProduceHIF__ProduceHIFSupplyCardAuto.SUPPLY_CARD_SLOTS
        ctx_supply = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())))),
            run_recognition=lambda _n, _i, pipeline_override=None: NS(hit=True, box=[162, 958, 115, 36]),
        )
        self.assertEqual(deck._detect_recommended_slot(ctx_supply, supply_slots), 0)

        ctx_far = NS(
            tasker=NS(stopping=False, controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())))),
            run_recognition=lambda _n, _i, pipeline_override=None: NS(hit=True, box=[650, 960, 60, 30]),
        )
        self.assertIsNone(deck._detect_recommended_slot(ctx_far, slots))

        # 4) 端到端：CardSwapAuto 兜底优先采用卡下方模板命中的推荐位（而非盲选或仅按稀有度）
        swap = deck.ProduceHIF__ProduceHIFCardSwapAuto()
        swap._last_scanned_candidates = [
            (slots[0], "表現の基本"),
            (slots[1], "表現の基本+"),
            (slots[2], "アピール基本"),
        ]
        with patch.object(deck, "_load_card_fallback_context", return_value=("集中", [], [])):
            self.assertEqual(swap._choose_fallback_slot(ctx_tpl), slots[2])


if __name__ == "__main__":
    unittest.main()
