"""未配置卡排序方案 1 全量回归单测：7 处底座修复、6 职业确定性分层、严格字面偏好与 1 行中文因果日志。"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(ROOT), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from extensions.hif import card_semantics as cs  # noqa: E402
from extensions.hif.followups import Followups  # noqa: E402
from test_hif_behavior import PRODUCE, hif_patch  # noqa: E402

_CAUSAL_LINE_RE = re.compile(
    r"^HIF未配置卡决策: (?:剩余\d+回合|剩余回合未知)"
    r"\((?:前期|收尾|全力爆发|阶段未知)·(?:自动分层|优先精神卡|优先行动卡)\)，"
    r"选择「.+」\((?:行动卡|精神卡|烦恼卡|未知类型)\) — "
    r"原因：.+，优先于「.+」\((?:行动卡|精神卡|烦恼卡|未知类型)\)$"
)
_FORBIDDEN_LOG_RE = re.compile(
    r"\b(?:True|False|None|U[1-4]|L[0-4]|phase_key|growth_tier|u_tier|score_tier)\b|[\[\]{}]"
)
_ALL_SIX_PROFESSIONS = ("集中", "好调", "好印象", "元気", "全力", "強気")


def _make_card(
    key: str | None,
    idx: int = 0,
    *,
    conf: float = 0.90,
    upgraded: bool | None = True,
    customized: bool | None = False,
    custom_count: int | None = None,
    card_id: int | None = None,
) -> dict:
    item = {
        "key": key,
        "box": [80 + idx * 150, 884, 150, 240],
        "conf": conf,
        "upgraded": upgraded,
        "customized": customized,
    }
    if custom_count is not None:
        item["custom_count"] = custom_count
    if card_id is not None:
        item["card_id"] = card_id
    return item


def _make_action(
    profession: str = "集中",
    *,
    turn: int | None = 8,
    mode: str = "none",
    pointer_state: str | None = None,
    final_turn: bool = False,
    remaining_card_uses: int = 1,
    double_active: bool = False,
    prefer_upgraded: bool = False,
    remaining_turns_lte: int = 3,
):
    act = PRODUCE.ProduceHIF__ProduceCardsAuto()
    act._load_config(profession)
    act.priority_index = {}
    act.conditional_priority_rules = {}
    act.use_conditions = {}
    act._followups = Followups({})
    act._last_turn_count = turn
    act._active_pointer_state = pointer_state
    act._extra_turn_read_confirmed = True
    act._pending_extra_turns = 0 if final_turn else (1 if turn == 1 else 0)
    act._double_effect_pending_count = 1 if double_active else 0
    act._hud_snapshot = {"remaining_turns": turn, "remaining_card_uses": remaining_card_uses}
    act.unconfigured_card_preference = {
        "mode": mode,
        "remaining_turns_lte": remaining_turns_lte,
        "prefer_upgraded": prefer_upgraded,
    }
    return act


class UnconfiguredBaseSemanticsFixesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cs.clear_card_semantics_cache()
        cls.reg = cs.load_card_semantics()

    def test_01_extract_stance_separates_immediate_and_delayed_at_blocks(self) -> None:
        # 9 张仅在 at: 块下回合切指针卡：immediate_stance_change 必为 None，delayed_stance_change 非 None
        delayed_only = (415, 435, 467, 505, 513, 541, 545, 727, 834)
        for cid in delayed_only:
            tr = self.reg.resolve_effective_traits(cid, upgraded=True)
            self.assertIsNone(tr["immediate_stance_change"], f"#{cid} should not have immediate_stance_change")
            self.assertIsNotNone(tr["delayed_stance_change"], f"#{cid} should have delayed_stance_change")

        # 全力爆发回合（ptr=全力）：#415/#435/#467/#513 必须保留在 U1 爆发，绝不踢入 U2b
        for cid in (415, 435, 467, 513):
            rank, meta = self.reg.evaluate_unconfigured_card(
                cid, upgraded=True, profession="全力", pointer_state="全力", remaining_turns=8
            )
            self.assertEqual((rank[3], rank[4]), (0, 1), f"#{cid} leaked out of U1 in 全力 burst: {meta}")
            self.assertEqual(meta["score_tier"], 0, f"#{cid} should score immediately in 全力 burst")

        # 立即切指针卡在全力态必须严锁 U2b 防破全力
        for cid in (401, 419, 433, 583, 595, 683, 908):
            rank, meta = self.reg.evaluate_unconfigured_card(
                cid, upgraded=True, profession="全力", pointer_state="全力", remaining_turns=8
            )
            self.assertEqual((rank[3], rank[4]), (1, 1), f"#{cid} should be locked in U2b during 全力")
            self.assertEqual(meta["u_reason_kind"], "strong_disruptor_fp_stance")

        # #541/#543/#545/#834 含 leisure 切指针：全职业回落 U2a 且不判持续引擎
        for cid in (541, 543, 545, 834):
            self.assertFalse(self.reg.resolve_effective_traits(cid, upgraded=True)["is_persistent_engine"], cid)
            for prof in _ALL_SIX_PROFESSIONS:
                rank, _ = self.reg.evaluate_unconfigured_card(
                    cid, upgraded=True, profession=prof, pointer_state="温存", remaining_turns=8
                )
                self.assertGreaterEqual(rank[3], 1, f"Leisure card #{cid} leaked to U1 in {prof}")

        # #505 おてつき注意！+：全力局回落 U2a，強気局为 U1 持续引擎
        r_505_fp, m_505_fp = self.reg.evaluate_unconfigured_card(
            505, upgraded=True, profession="全力", pointer_state="温存", remaining_turns=8
        )
        r_505_st, m_505_st = self.reg.evaluate_unconfigured_card(
            505, upgraded=True, profession="強気", pointer_state="強気", remaining_turns=8
        )
        self.assertEqual((r_505_fp[3], r_505_fp[4]), (1, 0))
        self.assertFalse(m_505_fp["is_profession_engine"])
        self.assertEqual((r_505_st[3], r_505_st[4]), (0, 1))
        self.assertTrue(m_505_st["is_profession_engine"])

    def test_02_same_stance_continuation_exempt_and_hold_this_card_vs_modal(self) -> None:
        # 強気态下续打強気卡（含 #401/#409/#433/#439/#511/#515/#549/#804/#908）全保 U1，压过基本卡 #2/#14
        r_appeal_st = self.reg.unconfigured_card_rank(2, upgraded=True, profession="強気", pointer_state="強気", remaining_turns=8)
        r_expr_st = self.reg.unconfigured_card_rank(14, upgraded=True, profession="強気", pointer_state="強気", remaining_turns=8)
        for cid in (401, 409, 433, 439, 511, 515, 549, 746, 804, 908):
            r = self.reg.unconfigured_card_rank(cid, upgraded=True, profession="強気", pointer_state="強気", remaining_turns=8)
            self.assertEqual(r[3], 0, f"Strong card #{cid} fell out of U1 in 強気态")
            self.assertLess(r, r_expr_st, f"Strong card #{cid} lost to 表現の基本+ in 強気态")
            self.assertLess(r, r_appeal_st, f"Strong card #{cid} lost to アピールの基本+ in 強気态")

        # 全力早中期温存态下续打温存卡保 U1，但全力值卡 #389 压过纯温存白板 #419/#393/#683
        r_389 = self.reg.unconfigured_card_rank(389, upgraded=True, profession="全力", pointer_state="温存", remaining_turns=8)
        r_419 = self.reg.unconfigured_card_rank(419, upgraded=True, profession="全力", pointer_state="温存", remaining_turns=8)
        r_683 = self.reg.unconfigured_card_rank(683, upgraded=True, profession="全力", pointer_state="温存", remaining_turns=8)
        r_2_fp = self.reg.unconfigured_card_rank(2, upgraded=True, profession="全力", pointer_state="温存", remaining_turns=8)
        self.assertEqual(r_389[3], 0)
        self.assertEqual(r_419[3], 0)
        self.assertEqual(r_683[3], 0)
        self.assertLess(r_389, r_419)
        self.assertLess(r_419, r_683)
        self.assertLess(r_683, r_2_fp)

        # holdThisCard（无弹窗自保留 #373/#389）不进 strong_disruptor；holdSelected（弹窗 #417/#493/#727/#754）严锁 U2b
        for cid in (373, 389):
            tr = self.reg.resolve_effective_traits(cid, upgraded=True)
            self.assertTrue(tr["retain_hold"])
            self.assertFalse(tr["has_hold_selected"])
            r_fp = self.reg.unconfigured_card_rank(cid, upgraded=True, profession="全力", pointer_state="全力", remaining_turns=8)
            self.assertEqual(r_fp[3], 0)
        for cid in (417, 493, 689, 727, 754):
            tr = self.reg.resolve_effective_traits(cid, upgraded=True)
            self.assertTrue(tr["has_hold_selected"])
            r_u2b = self.reg.unconfigured_card_rank(cid, upgraded=True, profession="全力", pointer_state="温存", remaining_turns=8)
            self.assertEqual((r_u2b[3], r_u2b[4]), (1, 1))

    def test_03_buff_gain_regex_captures_mul_enthusiasm_team_growth_and_effects(self) -> None:
        # *= 乘算词条、setEnthusiasm*、全队成长 g.score+= 与 effects 均应识别 has_buff_gain=True
        for cid in (489, 521, 535, 565, 730, 539, 577, 591, 788, 804, 850, 912, 443, 515, 549, 559, 782):
            with self.subTest(card_id=cid):
                tr = self.reg.resolve_effective_traits(cid, upgraded=True)
                self.assertTrue(tr["has_buff_gain"], f"#{cid} ({self.reg.card_name(cid)}) missed has_buff_gain")

    def test_04_immediate_score_split_fixes_53_zero_immediate_score_cards(self) -> None:
        old_re = re.compile(r"\bscore\+=")
        fixed_cards = [
            cid
            for cid, c in sorted(self.reg._cards.items())
            if old_re.search(str(c["dsl"].get("actions") or ""))
            and not self.reg.resolve_effective_traits(cid, upgraded=True)["has_immediate_score"]
        ]
        self.assertEqual(len(fixed_cards), 53)
        for cid in (145, 147, 443, 559, 585, 772):
            self.assertIn(cid, fixed_cards)

        # rem=1 末回合：即时出分基本卡 #2 胜过仅次T分 #145/#147 与零即时分 #443；rem=2 时 #145 次T可兑现分胜过 0 分卡
        r_2_rem1 = self.reg.unconfigured_card_rank(
            2, upgraded=True, profession="集中", remaining_turns=1, is_confirmed_final_turn=True, is_late_phase=True
        )
        r_145_rem1, m_145_rem1 = self.reg.evaluate_unconfigured_card(
            145, upgraded=True, profession="集中", remaining_turns=1, is_confirmed_final_turn=True, is_late_phase=True
        )
        r_147_rem1, m_147_rem1 = self.reg.evaluate_unconfigured_card(
            147, upgraded=True, profession="集中", remaining_turns=1, is_confirmed_final_turn=True, is_late_phase=True
        )
        self.assertEqual(m_145_rem1["score_tier"], 2)
        self.assertEqual(m_147_rem1["score_tier"], 2)
        self.assertLess(r_2_rem1, r_145_rem1)
        self.assertLess(r_2_rem1, r_147_rem1)

        r_145_rem2, m_145_rem2 = self.reg.evaluate_unconfigured_card(
            145, upgraded=True, profession="集中", remaining_turns=2, is_late_phase=True
        )
        r_tv_rem2, m_tv_rem2 = self.reg.evaluate_unconfigured_card(
            "テレビ出演+", upgraded=True, profession="集中", remaining_turns=2, is_late_phase=True
        )
        self.assertEqual(m_145_rem2["score_tier"], 1)
        self.assertEqual(m_tv_rem2["score_tier"], 2)
        self.assertLess(r_145_rem2, r_tv_rem2)

    def test_05_persistent_engine_tightening_and_profession_isolation(self) -> None:
        # #772/#744 (delay:3)、#107 (纯 fixedGenki)、#836 (纯减费) 与 leisure 均不判持续引擎
        for cid in (772, 744, 107, 836, 541, 543, 545, 834):
            self.assertFalse(self.reg.resolve_effective_traits(cid, upgraded=True)["is_persistent_engine"], cid)
        r_772 = self.reg.unconfigured_card_rank(772, upgraded=True, profession="元気", remaining_turns=8)
        self.assertEqual((r_772[3], r_772[4]), (1, 0))

        # 跨流派引擎隔离：好印象引擎在元気不置顶，元気引擎在好印象不置顶
        self.assertTrue(self.reg.is_profession_engine_card(181, profession="好印象"))
        self.assertFalse(self.reg.is_profession_engine_card(181, profession="元気"))
        self.assertTrue(self.reg.is_profession_engine_card(345, profession="好印象"))
        self.assertFalse(self.reg.is_profession_engine_card(345, profession="元気"))
        self.assertTrue(self.reg.is_profession_engine_card(569, profession="元気"))
        self.assertFalse(self.reg.is_profession_engine_card(569, profession="好印象"))
        self.assertTrue(self.reg.is_profession_engine_card(129, profession="元気"))
        self.assertFalse(self.reg.is_profession_engine_card(129, profession="好印象"))
        self.assertTrue(self.reg.is_profession_engine_card(786, profession="集中"))
        self.assertTrue(self.reg.is_profession_engine_card(585, profession="集中"))
        self.assertTrue(self.reg.is_profession_engine_card(585, profession="強気"))

    def test_06_all_47_resource_buff_cost_cards_stay_u2_and_93_symmetric_unlock(self) -> None:
        res_cards = [
            cid
            for cid in sorted(self.reg._cards)
            if self.reg.resolve_effective_traits(cid, upgraded=True)["resource_buff_cost"]
        ]
        self.assertEqual(len(res_cards), 47)
        for prof in _ALL_SIX_PROFESSIONS:
            for cid in res_cards:
                rank = self.reg.unconfigured_card_rank(cid, upgraded=True, profession=prof, remaining_turns=8)
                self.assertGreaterEqual(rank[3], 1, f"res_cost card #{cid} leaked into U1 for {prof}")

        # 确证减耗归 0（如 #117[31]）后正常解锁进入 U1
        r_117_zero = self.reg.unconfigured_card_rank(
            117, upgraded=True, profession="集中", remaining_turns=8, customized=True, confirmed_custom_options=[31]
        )
        self.assertEqual(r_117_zero[3], 0)

        # #93 ハートの合図+ 与 U4 同条件末回合末动解禁、rem_uses>=2 仍严锁防半血
        r_93_mid = self.reg.unconfigured_card_rank(93, upgraded=True, profession="元気", remaining_turns=2, is_late_phase=True)
        r_93_f2 = self.reg.unconfigured_card_rank(
            93, upgraded=True, profession="元気", remaining_turns=1, is_confirmed_final_turn=True,
            remaining_card_uses=2, has_other_playable=True, is_late_phase=True,
        )
        r_93_f1 = self.reg.unconfigured_card_rank(
            93, upgraded=True, profession="元気", remaining_turns=1, is_confirmed_final_turn=True,
            remaining_card_uses=1, has_other_playable=True, is_late_phase=True,
        )
        r_93_sole = self.reg.unconfigured_card_rank(
            93, upgraded=True, profession="元気", remaining_turns=1, is_confirmed_final_turn=True,
            remaining_card_uses=2, has_other_playable=False, is_late_phase=True,
        )
        r_153_f1 = self.reg.unconfigured_card_rank(
            153, upgraded=True, profession="元気", remaining_turns=1, is_confirmed_final_turn=True,
            remaining_card_uses=1, has_other_playable=True, is_late_phase=True,
        )
        r_91_f1 = self.reg.unconfigured_card_rank(
            91, upgraded=True, profession="元気", remaining_turns=1, is_confirmed_final_turn=True,
            remaining_card_uses=1, has_other_playable=True, is_late_phase=True,
        )
        self.assertEqual((r_93_mid[3], r_93_mid[4]), (1, 1))
        self.assertEqual((r_93_f2[3], r_93_f2[4]), (1, 1))
        self.assertEqual((r_93_f1[3], r_93_f1[4]), (0, 0))
        self.assertEqual((r_93_sole[3], r_93_sole[4]), (0, 0))
        self.assertLess(r_153_f1, r_93_f1)
        self.assertLess(r_93_f1, r_91_f1)

    def test_07_six_profession_growth_tier_and_free_mental_isolation(self) -> None:
        # 22 张 free M 绝不进集中/好调/好印象/全力/強気的 L0/L1 核心层
        free_m_ids = [cid for cid, c in sorted(self.reg._cards.items()) if c["plan"] == "free" and c["type"] == "mental"]
        self.assertEqual(len(free_m_ids), 22)
        for prof in ("集中", "好调", "好印象", "全力", "強気"):
            for cid in free_m_ids:
                self.assertGreaterEqual(self.reg.growth_tier_for_card(cid, profession=prof), 2, (prof, cid))

        # 6 职业代表卡 growth_tier 精确断言
        self.assertEqual(self.reg.growth_tier_for_card(896, profession="集中"), 0)  # 衝動+ (concentration)
        self.assertEqual(self.reg.growth_tier_for_card(145, profession="集中"), 1)  # 成就+ (goodCondition)
        self.assertEqual(self.reg.growth_tier_for_card(145, profession="好调"), 0)
        self.assertEqual(self.reg.growth_tier_for_card(896, profession="好调"), 1)
        self.assertEqual(self.reg.growth_tier_for_card(149, profession="好印象"), 0)  # 200%スマイル+
        self.assertEqual(self.reg.growth_tier_for_card(287, profession="好印象"), 2)  # 昼下がりのそよ風+ (纯やる気)
        self.assertEqual(self.reg.growth_tier_for_card(287, profession="元気"), 0)
        self.assertEqual(self.reg.growth_tier_for_card(233, profession="元気"), 1)  # 本気の趣味+ (元气)
        self.assertEqual(self.reg.growth_tier_for_card(149, profession="元気"), 2)  # 200%スマイル+ (纯好印象)
        self.assertEqual(self.reg.growth_tier_for_card(435, profession="全力", pointer_state="温存"), 0)
        self.assertEqual(self.reg.growth_tier_for_card(419, profession="全力", pointer_state="温存"), 2)  # 温存态纯温存白板
        self.assertEqual(self.reg.growth_tier_for_card(419, profession="全力", pointer_state=None), 1)  # 中性态进温存
        self.assertEqual(self.reg.growth_tier_for_card(804, profession="強気"), 0)  # 热意
        self.assertEqual(self.reg.growth_tier_for_card(403, profession="強気"), 1)  # 全力值


class UnconfiguredSixProfessionRankingMatrixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reg = cs.load_card_semantics()

    def _assert_monotone_chain(self, names: list[str], *, profession: str, **kwargs) -> None:
        ranks = [
            (name, self.reg.unconfigured_card_rank(name, upgraded=True, profession=profession, **kwargs))
            for name in names
        ]
        for idx in range(len(ranks) - 1):
            a_name, a_rank = ranks[idx]
            b_name, b_rank = ranks[idx + 1]
            self.assertLessEqual(
                a_rank,
                b_rank,
                f"[{profession}] expected {a_name} ({a_rank}) <= {b_name} ({b_rank})",
            )

    def test_all_six_professions_early_and_late_and_burst_chains(self) -> None:
        # 1) 集中：前期 & rem=1 收尾
        self._assert_monotone_chain(
            ["天下無双", "夏夜に咲く思い出+", "狂い咲け！+", "それぞれの道+", "成就+", "情熱ターン+", "エキサイト+",
             "表情の基本+", "テレビ出演+", "バズワード+", "決めポーズ+", "表現の基本+", "アピールの基本+"],
            profession="集中", remaining_turns=8, is_late_phase=False,
        )
        self._assert_monotone_chain(
            ["狂い咲け！+", "はじける水しぶき+", "情熱ターン+", "アピールの基本+", "成就+", "テレビ出演+", "表現の基本+"],
            profession="集中", remaining_turns=1, is_confirmed_final_turn=True, is_late_phase=True,
        )

        # 2) 好调：前期镜像对称（同品质好调/绝好调优先于集中）
        self._assert_monotone_chain(
            ["完全無欠", "おすそわけですっ！+", "成就+", "それぞれの道+", "アドリブ+", "エキサイト+",
             "振る舞いの基本+", "テレビ出演+", "表現の基本+"],
            profession="好调", remaining_turns=8, is_late_phase=False,
        )
        self.assertLess(
            self.reg.unconfigured_card_rank("成就+", upgraded=True, profession="好调", remaining_turns=8),
            self.reg.unconfigured_card_rank("それぞれの道+", upgraded=True, profession="好调", remaining_turns=8),
        )
        self.assertLess(
            self.reg.unconfigured_card_rank("それぞれの道+", upgraded=True, profession="集中", remaining_turns=8),
            self.reg.unconfigured_card_rank("成就+", upgraded=True, profession="集中", remaining_turns=8),
        )

        # 3) 好印象：前期（好印象压过纯元气/纯やる気 SSR） & 收尾
        self._assert_monotone_chain(
            ["虹色ドリーマー+", "200%スマイル+", "ラブリーウインク+", "今日もおはよう+", "目線の基本+",
             "本気の趣味+", "昼下がりのそよ風+", "リズミカル+", "表現の基本+", "アピールの基本+"],
            profession="好印象", remaining_turns=8, is_late_phase=False,
        )
        self._assert_monotone_chain(
            ["200%スマイル+", "ラブリーウインク+", "今日もおはよう+", "アピールの基本+", "虹色ドリーマー+", "本気の趣味+"],
            profession="好印象", remaining_turns=2, is_late_phase=True,
        )

        # 4) 元気：前期（引擎 > やる気 > 元気 > 基本 > 跨流派好印象 > 纯吃元气打分 > #772 U2a > #93 U2b > #153 U4）
        self._assert_monotone_chain(
            ["憧れのアイドル+", "ワクワクが止まらない+", "昼下がりのそよ風+", "あふれる思い出+", "本気の趣味+",
             "ありがとうの言葉+", "リズミカル+", "意識の基本+", "表現の基本+", "200%スマイル+",
             "元気な挨拶+", "せのびの魔法+", "ハートの合図+", "届いて！+"],
            profession="元気", remaining_turns=8, is_late_phase=False,
        )
        self._assert_monotone_chain(
            ["届いて！+", "ハートの合図+", "ありがとうの言葉+", "元気な挨拶+", "表現の基本+"],
            profession="元気", remaining_turns=1, is_confirmed_final_turn=True, remaining_card_uses=1, is_late_phase=True,
        )
        self._assert_monotone_chain(
            ["ありがとうの言葉+", "元気な挨拶+", "ハートの合図+", "届いて！+"],
            profession="元気", remaining_turns=1, is_confirmed_final_turn=True, remaining_card_uses=2, is_late_phase=True,
        )

        # 5) 全力：温存态前期 & 全力态爆发窗
        self._assert_monotone_chain(
            ["頂点へ+", "待ち望んだ瞬間+", "輝け！+", "アッチェレランド+", "積み重ね+", "カウントダウン+",
             "ハッピー♪+", "立ち回りの基本+", "アピールの基本+", "心・技・体+", "おてつき注意！+", "休み休み、前へ+"],
            profession="全力", pointer_state="温存", remaining_turns=8, is_late_phase=False,
        )
        self._assert_monotone_chain(
            ["輝け！+", "踏切の先に+", "アッチェレランド+", "汗と成長+", "積み重ね+", "スパート+",
             "アピールの基本+", "心・技・体+", "待ち望んだ瞬間+", "カウントダウン+"],
            profession="全力", pointer_state="全力", remaining_turns=8, is_late_phase=False,
        )

        # 6) 強気：強気态前期（引擎 > 全身全霊再动 > SSR/SR/R強気核心 > 基本 > 温存白板 U2a）
        self._assert_monotone_chain(
            ["トップクオリティ", "頂点へ+", "きらきらプリズム+", "第一印象+", "全身全霊+", "頬張る3色+",
             "教えてあげる+", "心・技・体+", "オープニングアクト+", "ブースト+", "ハッスル+",
             "表現の基本+", "アピールの基本+", "立ち回りの基本+"],
            profession="強気", pointer_state="強気", remaining_turns=8, is_late_phase=False,
        )

    def test_preferred_type_mental_and_active_keep_100_percent_strict_literal_semantics(self) -> None:
        # 任何职业下，选 preferred_type="mental" 时 U1 精神卡严格胜 U1 行动卡；选 "active" 时严格反之
        pairs = (
            ("集中", None, "表現の基本+", "天下無双"),
            ("好调", None, "振る舞いの基本+", "成就+"),
            ("好印象", None, "目線の基本+", "200%スマイル+"),
            ("元気", None, "表現の基本+", "憧れのアイドル+"),
            ("全力", "温存", "立ち回りの基本+", "輝け！+"),
            ("強気", "強気", "表現の基本+", "全身全霊+"),
        )
        for prof, ptr, mental_name, active_name in pairs:
            with self.subTest(profession=prof, mental=mental_name, active=active_name):
                rm_m = self.reg.unconfigured_card_rank(
                    mental_name, upgraded=True, profession=prof, pointer_state=ptr,
                    remaining_turns=8, preferred_type="mental",
                )
                rm_a = self.reg.unconfigured_card_rank(
                    active_name, upgraded=True, profession=prof, pointer_state=ptr,
                    remaining_turns=8, preferred_type="mental",
                )
                self.assertEqual(rm_m[3], 0)
                self.assertEqual(rm_a[3], 0)
                self.assertLess(rm_m, rm_a)

                ra_m = self.reg.unconfigured_card_rank(
                    mental_name, upgraded=True, profession=prof, pointer_state=ptr,
                    remaining_turns=8, preferred_type="active",
                )
                ra_a = self.reg.unconfigured_card_rank(
                    active_name, upgraded=True, profession=prof, pointer_state=ptr,
                    remaining_turns=8, preferred_type="active",
                )
                self.assertLess(ra_a, ra_m)


class UnconfiguredCausalLoggingAndFallbackTest(unittest.TestCase):
    def _decide_and_capture(self, act, hand):
        infos, debugs = [], []
        with hif_patch("logger", NS(info=infos.append, debug=debugs.append, warning=lambda *_: None)):
            dec = act._decide(None, hand)
        unconf_infos = [m for m in infos if m.startswith("HIF未配置卡决策:")]
        unconf_debugs = [m for m in debugs if m.startswith("HIF未配置卡决策详情:")]
        return dec, unconf_infos, unconf_debugs

    def test_causal_log_covers_all_key_divergences_with_zero_blackbox_or_jargon(self) -> None:
        scenarios = [
            (
                "集中核心增益A胜纯防御M",
                _make_action("集中", turn=8, mode="none"),
                [_make_card("エキサイト+", 0), _make_card("表現の基本+", 1)],
                "エキサイト+",
                "剩余8回合(前期·自动分层)",
                "优先本职业核心增益(绝好调)",
            ),
            (
                "集中持续引擎胜普通卡",
                _make_action("集中", turn=8, mode="none"),
                [_make_card("天下無双", 0, upgraded=False), _make_card("深呼吸+", 1)],
                "天下無双",
                "剩余8回合(前期·自动分层)",
                "前期优先持续效果卡",
            ),
            (
                "严格精神卡偏好",
                _make_action("集中", turn=8, mode="mental"),
                [_make_card("深呼吸+", 0), _make_card("エキサイト+", 1)],
                "深呼吸+",
                "剩余8回合(前期·优先精神卡)",
                "按偏好优先精神卡",
            ),
            (
                "U2耗资源卡避让附加入卡表提示",
                _make_action("集中", turn=8, mode="none"),
                [_make_card("情熱ターン+", 0), _make_card("最高傑作", 1, upgraded=False)],
                "情熱ターン+",
                "剩余8回合(前期·自动分层)",
                "避开消耗核心资源的卡（如需优先请加入卡表）",
            ),
            (
                "收尾末回合即时分胜次T分",
                _make_action("集中", turn=1, mode="none", final_turn=True),
                [_make_card("アピールの基本+", 0), _make_card("成就+", 1)],
                "アピールの基本+",
                "剩余1回合(收尾·自动分层)",
                "收尾优先即时出分卡",
            ),
            (
                "元気前期干劲高于元气",
                _make_action("元気", turn=8, mode="none"),
                [_make_card("あふれる思い出+", 0), _make_card("本気の趣味+", 1)],
                "あふれる思い出+",
                "剩余8回合(前期·自动分层)",
                "前期优先干劲成长高于元气",
            ),
            (
                "元気前期跨流派L2胜纯打分L3不误报核心增益",
                _make_action("元気", turn=8, mode="none"),
                [_make_card("200%スマイル+", 0), _make_card("元気な挨拶+", 1)],
                "200%スマイル+",
                "剩余8回合(前期·自动分层)",
                "优先带增益效果卡",
            ),
            (
                "元気末回合末动解禁#153",
                _make_action("元気", turn=1, mode="none", final_turn=True, remaining_card_uses=1),
                [_make_card("届いて！+", 0), _make_card("元気な挨拶+", 1)],
                "届いて！+",
                "剩余1回合(收尾·自动分层)",
                "末回合解禁终结爆发卡",
            ),
            (
                "元気末回合多动拦#93",
                _make_action("元気", turn=1, mode="none", final_turn=True, remaining_card_uses=2),
                [_make_card("ハートの合図+", 0), _make_card("ありがとうの言葉+", 1)],
                "ありがとうの言葉+",
                "剩余1回合(收尾·自动分层)",
                "非末回合最后一动避开减半元气终结卡",
            ),
            (
                "全力爆发窗禁立即切指针",
                _make_action("全力", turn=8, mode="none", pointer_state="全力"),
                [_make_card("輝け！+", 0), _make_card("心・技・体+", 1)],
                "輝け！+",
                "剩余8回合(全力爆发·自动分层)",
                "全力爆发期间避开切换指针卡",
            ),
            (
                "全力爆发窗优先即时出分",
                _make_action("全力", turn=8, mode="none", pointer_state="全力"),
                [_make_card("輝け！+", 0), _make_card("表現の基本+", 1)],
                "輝け！+",
                "剩余8回合(全力爆发·自动分层)",
                "全力爆发回合优先即时出分卡",
            ),
            (
                "強気安全再动优先",
                _make_action("強気", turn=8, mode="none", pointer_state="強気"),
                [_make_card("全身全霊+", 0), _make_card("オープニングアクト+", 1)],
                "全身全霊+",
                "剩余8回合(前期·自动分层)",
                "优先安全再动（使用数+1）卡",
            ),
            (
                "追加发动期间避开L卡",
                _make_action("集中", turn=8, mode="none", double_active=True),
                [_make_card("完全無欠", 0, upgraded=False), _make_card("衝動+", 1)],
                "衝動+",
                "剩余8回合(前期·自动分层)",
                "追加发动期间避开L卡",
            ),
            (
                "剩余回合未知不泄漏None",
                _make_action("集中", turn=None, mode="none"),
                [_make_card("エキサイト+", 0), _make_card("表現の基本+", 1)],
                "エキサイト+",
                "剩余回合未知(阶段未知·自动分层)",
                "优先本职业核心增益(绝好调)",
            ),
            (
                "同卡强化版优先",
                _make_action("集中", turn=5, mode="mental", prefer_upgraded=True),
                [_make_card("思考の基本+", 0, upgraded=False), _make_card("思考の基本+", 1, upgraded=True)],
                "思考の基本+",
                "剩余5回合(前期·优先精神卡)",
                "优先强化版",
            ),
        ]

        for label, act, hand, expect_key, expect_head, expect_reason in scenarios:
            with self.subTest(case=label):
                dec, infos, debugs = self._decide_and_capture(act, hand)
                self.assertEqual(dec["key"], expect_key)
                self.assertEqual(len(infos), 1, f"{label}: infos={infos}")
                self.assertEqual(len(debugs), 1, f"{label}: debugs={debugs}")
                msg = infos[0]
                self.assertRegex(msg, _CAUSAL_LINE_RE)
                self.assertIsNone(_FORBIDDEN_LOG_RE.search(msg), f"Forbidden token in info: {msg}")
                self.assertIsNone(_FORBIDDEN_LOG_RE.search(debugs[0]), f"Forbidden token in debug: {debugs[0]}")
                self.assertNotIn("核心增益(泛用增益)", msg)
                self.assertIn(expect_head, msg)
                self.assertIn(expect_reason, msg)

        # 单张未配置卡无竞争时必须省略决策日志
        act_single = _make_action("集中", turn=8, mode="none")
        dec_s, infos_s, debugs_s = self._decide_and_capture(act_single, [_make_card("エキサイト+", 0)])
        self.assertEqual(dec_s["key"], "エキサイト+")
        self.assertEqual(infos_s, [])
        self.assertEqual(debugs_s, [])

    def test_local_fallback_matches_6_tuple_shape_for_virtual_and_mixed_hands(self) -> None:
        # 1) 虚拟测试卡与真实卡混排零 TypeError，且严格遵守 preferred_type
        act = _make_action("集中", turn=8, mode="mental")
        act._hif_card_types["仮想精神"] = "mental"
        act._hif_card_types["仮想行動"] = "active"
        hand_mixed = [
            _make_card("アピールの基本+", 0, conf=0.95),
            _make_card("仮想精神", 1, conf=0.60),
            _make_card("仮想行動", 2, conf=0.99),
        ]
        dec, infos, _ = self._decide_and_capture(act, hand_mixed)
        self.assertEqual(dec["key"], "仮想精神")
        self.assertEqual(len(infos), 1)
        self.assertIn("按偏好优先精神卡", infos[0])

        # 2) 当外部 card_semantics 排名函数不可用时，本地兜底仍保 10 元组 + 6 维 phase_key 及核心护栏
        act_fb = _make_action("全力", turn=8, mode="none", pointer_state="全力")
        sem = act_fb._get_card_semantics()
        stub_sem = NS(
            get_card=sem.get_card,
            get_customization=sem.get_customization,
            resolve_effective_traits=sem.resolve_effective_traits,
            resolve_conservative_traits=sem.resolve_conservative_traits,
            _cards=sem._cards,
        )
        with patch.object(act_fb, "_get_card_semantics", return_value=stub_sem), \
                patch.object(act_fb, "_card_semantics_module", return_value=None):
            r_435, m_435 = act_fb._unconfigured_card_rank_with_meta(
                _make_card("輝け！+", 0, card_id=435),
                remaining_turns=8,
                is_confirmed_final_turn=False,
                remaining_card_uses=1,
                has_other_playable=True,
                preferred_type="none",
                prefer_upgraded=False,
                is_late_phase=False,
            )
            r_433, m_433 = act_fb._unconfigured_card_rank_with_meta(
                _make_card("心・技・体+", 1, card_id=433),
                remaining_turns=8,
                is_confirmed_final_turn=False,
                remaining_card_uses=1,
                has_other_playable=True,
                preferred_type="none",
                prefer_upgraded=False,
                is_late_phase=False,
            )
            self.assertEqual(len(r_435), 10)
            self.assertEqual(len(r_435[6]), 6)
            self.assertEqual((r_435[3], r_435[4]), (0, 1))
            self.assertEqual((r_433[3], r_433[4]), (1, 1))
            self.assertEqual(m_433["u_reason_kind"], "strong_disruptor_fp_stance")
            self.assertLess(r_435, r_433)


if __name__ == "__main__":
    unittest.main()
