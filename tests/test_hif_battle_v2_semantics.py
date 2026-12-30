"""Battle v2 semantics core & card_fallback exhaustive matrix tests (490 cards x 111 customizations)."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import card_fallback, card_semantics  # noqa: E402

CATALOG_DIR = ROOT / "extensions/hif/catalog"


class BattleV2SemanticsMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        card_semantics.clear_card_semantics_cache()
        cls.reg = card_semantics.load_card_semantics()
        cls.cards = cls.reg._cards
        cls.customs = cls.reg._customizations
        cls.target_cards = json.loads((CATALOG_DIR / "hif_target_card_catalog.json").read_text(encoding="utf-8"))
        cls.meta = card_fallback.load_card_metadata()

    def test_constants_and_zero_maa_purity(self) -> None:
        self.assertEqual(card_semantics.HAZARD_CUSTOM_OPTION_IDS, frozenset({37, 42, 43, 89, 93, 94}))
        self.assertEqual(card_semantics.RESOURCE_COST_REDUCTION_OPTION_IDS, frozenset({31, 32, 33, 34, 35, 104}))
        self.assertEqual(len(self.cards), 490)
        self.assertEqual(len(self.customs), 111)

        script = """
import importlib, pathlib, sys
sys.path.insert(0, str(pathlib.Path.cwd()))
class _BlockForbidden:
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in ('maa', 'cv2', 'numpy')):
            raise ImportError(f'blocked {fullname}')
        return None
sys.meta_path.insert(0, _BlockForbidden())
sem = importlib.import_module('extensions.hif.card_semantics')
fb = importlib.import_module('extensions.hif.card_fallback')
assert sem.is_safe_extra_play_card(99, upgraded=True, customized=False) is True
assert sem.is_safe_extra_play_card(117, upgraded=True, customized=True, confirmed_custom_options=[31]) is True
assert sem.is_safe_compression_card(247, upgraded=True, customized=False) is False
assert fb.rank_removal_candidate('表現の基本+', upgrade_preference='prefer_upgraded')[0] == 205
"""
        proc = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")

    def test_full_490_by_111_matrix_resolves_cleanly(self) -> None:
        for cid, card in sorted(self.cards.items()):
            for upg in (True, False, None):
                cons = self.reg.resolve_conservative_traits(cid, upgraded=upg)
                self.assertEqual(cons["card_id"], cid)
                self.assertIn(cons["effective_tier"], card_semantics.VALID_COMPRESSION_TIERS)
                self.assertGreaterEqual(cons["immediate_draw_count"], 0)
            for oid in card["availableCustomizations"]:
                self.assertIn(oid, self.customs)
                eff = self.reg.resolve_effective_traits(cid, confirmed_custom_options=[oid], upgraded=True)
                self.assertIn(oid, eff["applied_custom_option_ids"])
                self.assertIn(eff["compression_tier"], card_semantics.VALID_COMPRESSION_TIERS)
                self.assertEqual(eff["resource_buff_cost"], bool(eff["fixed_resource_costs"]))

    def test_resource_cost_reduction_options_recompute_traits(self) -> None:
        # Fully zeroed repeatable extra-play: #117[31] and #139[33] become safe 0-cost extra-play.
        for cid, oid in ((117, 31), (139, 33)):
            with self.subTest(zeroed_repeatable=(cid, oid)):
                base = self.reg.resolve_effective_traits(cid, upgraded=True)
                self.assertTrue(base["resource_buff_cost"])
                self.assertTrue(base["compression_timing_sensitive"])
                self.assertFalse(self.reg.is_safe_extra_play_card(cid, upgraded=True, customized=False))

                eff = self.reg.resolve_effective_traits(cid, confirmed_custom_options=[oid], upgraded=True)
                self.assertEqual(eff["fixed_resource_costs"], {})
                self.assertFalse(eff["resource_buff_cost"])
                self.assertFalse(eff["compression_timing_sensitive"])
                self.assertTrue(
                    self.reg.is_safe_extra_play_card(
                        cid, upgraded=True, customized=True, confirmed_custom_options=[oid]
                    )
                )
                # Unupgraded cannot hold customization, so still blocked.
                self.assertFalse(
                    self.reg.is_safe_extra_play_card(
                        cid, upgraded=False, customized=True, confirmed_custom_options=[oid]
                    )
                )

        # Fully zeroed limit-1 non-extra-play: #119[31], #177[33], #748[34] become safe_normal.
        for cid, oid in ((119, 31), (177, 33), (748, 34)):
            with self.subTest(zeroed_limit1=(cid, oid)):
                eff = self.reg.resolve_effective_traits(cid, confirmed_custom_options=[oid], upgraded=True)
                self.assertEqual(eff["fixed_resource_costs"], {})
                self.assertFalse(eff["resource_buff_cost"])
                self.assertFalse(eff["compression_timing_sensitive"])
                self.assertEqual(eff["compression_tier"], "safe_normal")
                self.assertTrue(
                    self.reg.is_safe_compression_card(
                        cid, upgraded=True, customized=True, confirmed_custom_options=[oid]
                    )
                )

        # Zeroed cost but still timing-sensitive due to other traits: #171[33] (extra_turn), #591[35] (stance), #776[104] (burst).
        for cid, oid in ((171, 33), (591, 35), (776, 104)):
            with self.subTest(zeroed_but_sensitive=(cid, oid)):
                eff = self.reg.resolve_effective_traits(cid, confirmed_custom_options=[oid], upgraded=True)
                self.assertEqual(eff["fixed_resource_costs"], {})
                self.assertFalse(eff["resource_buff_cost"])
                self.assertTrue(eff["compression_timing_sensitive"])
                self.assertEqual(eff["compression_tier"], "timing_sensitive")
                self.assertFalse(
                    self.reg.is_safe_extra_play_card(
                        cid, upgraded=True, customized=True, confirmed_custom_options=[oid]
                    )
                )
                self.assertFalse(
                    self.reg.is_safe_compression_card(
                        cid, upgraded=True, customized=True, confirmed_custom_options=[oid]
                    )
                )

        # Partially reduced (still > 0 cost): MUST remain blocked.
        for cid, oid in ((87, 32), (165, 32), (762, 31), (97, 34), (299, 34), (305, 34), (441, 35), (551, 35), (732, 34)):
            with self.subTest(partially_reduced=(cid, oid)):
                eff = self.reg.resolve_effective_traits(cid, confirmed_custom_options=[oid], upgraded=True)
                self.assertTrue(eff["fixed_resource_costs"])
                self.assertTrue(eff["resource_buff_cost"])
                self.assertTrue(eff["compression_timing_sensitive"])
                self.assertFalse(
                    self.reg.is_safe_extra_play_card(
                        cid, upgraded=True, customized=True, confirmed_custom_options=[oid]
                    )
                )

        # Multi-layer counts in confirmed_custom_options / custom_option_ids stay consistent with fixed_resource_costs
        # and do not double-count when both positional and keyword args specify the same option.
        for opts in ({32: 2}, [32, 32]):
            eff_87_2x = self.reg.resolve_effective_traits(87, upgraded=True, confirmed_custom_options=opts)
            self.assertEqual(eff_87_2x["applied_custom_option_ids"], [32])
            self.assertEqual(eff_87_2x["fixed_resource_costs"], {})
            self.assertFalse(eff_87_2x["resource_buff_cost"])
            self.assertFalse(eff_87_2x["compression_timing_sensitive"])
            self.assertEqual(eff_87_2x["cost_delta"], -2)
        eff_87_no_dup = self.reg.resolve_effective_traits(87, [32], upgraded=True, confirmed_custom_options={32: 1})
        self.assertEqual(eff_87_no_dup["fixed_resource_costs"], {"buff:concentration": 1})
        self.assertEqual(eff_87_no_dup["cost_delta"], -1)
        eff_585_2x = self.reg.resolve_effective_traits(585, upgraded=True, confirmed_custom_options={29: 2})
        self.assertEqual(eff_585_2x["cost_delta"], -4)
        self.assertEqual(eff_585_2x["effective_base_cost"], 0)
        eff_816_2x = self.reg.resolve_effective_traits(816, upgraded=True, confirmed_custom_options=[30, 30])
        self.assertEqual(eff_816_2x["cost_delta"], -2)
        self.assertEqual(eff_816_2x["effective_direct_stamina_cost"], 1)

    def test_exact_safe_extra_play_40_plus_5_and_zero_traps_leak(self) -> None:
        safe_ep_limit1 = [
            cid
            for cid in sorted(self.cards)
            if self.cards[cid]["limit"]
            and self.reg.is_safe_extra_play_card(cid, upgraded=True, customized=False)
        ]
        safe_ep_rep_native = [
            cid
            for cid in sorted(self.cards)
            if not self.cards[cid]["limit"]
            and self.reg.is_safe_extra_play_card(cid, upgraded=True, customized=False)
        ]
        safe_ep_rep_reduced = [
            (cid, oid)
            for cid in sorted(self.cards)
            if not self.cards[cid]["limit"] and cid not in safe_ep_rep_native
            for oid in self.cards[cid]["availableCustomizations"]
            if oid in card_semantics.RESOURCE_COST_REDUCTION_OPTION_IDS
            and self.reg.is_safe_extra_play_card(
                cid, upgraded=True, customized=True, confirmed_custom_options=[oid]
            )
        ]
        self.assertEqual(len(safe_ep_limit1), 40)
        self.assertEqual(safe_ep_rep_native, [479, 764, 822])
        self.assertEqual(safe_ep_rep_reduced, [(117, 31), (139, 33)])

        # 0/490 traps: verify every known trap class is strictly rejected.
        traps = (
            # 11 conditional / delayed extra-play traps
            349, 413, 509, 525, 551, 581, 599, 627, 720, 818, 884,
            # #247 random hand card, #830/#875 modal/random play, #831/#756 adds_deck_cards
            247, 830, 875, 831, 756,
            # exchangeHand
            161, 475, 806, 824,
            # double_next_card
            163, 309, 790, 792, 794,
            # extra_turn
            171, 728, 955,
            # resource wipes
            153, 619, 787,
            # 9 heavy debuffs
            83, 85, 95, 101, 133, 293, 615, 723, 808,
            # 10 drowsy cards
            703, 705, 707, 709, 711, 713, 715, 717, 719, 884,
            # timing-sensitive extra-play cards
            833, 910, 941, 730,
            # trouble
            23,
        )
        for cid in traps:
            with self.subTest(trap_cid=cid):
                self.assertFalse(
                    self.reg.is_safe_extra_play_card(cid, upgraded=True, customized=False, extra_play_icon=True),
                    msg=f"Trap card #{cid} leaked into is_safe_extra_play_card",
                )

        # Confirmed opt#38 handling: safe cards allowed, timing-sensitive/hazard-combo blocked.
        self.assertTrue(
            self.reg.is_safe_extra_play_card(155, upgraded=True, customized=True, confirmed_custom_options=[38])
        )
        self.assertTrue(
            self.reg.is_safe_extra_play_card(219, upgraded=True, customized=True, confirmed_custom_options=[38])
        )
        self.assertTrue(
            self.reg.is_safe_extra_play_card(155, upgraded=True, customized=True, extra_play_icon=True)
        )
        # #219 has opt#94 (hazard), so visual icon without confirmed options MUST stay blocked
        # even when customized=None or upgraded=None or custom_count exceeds confirmed options!
        for upg_state in (True, None):
            for cust_state in (True, None):
                self.assertFalse(
                    self.reg.is_safe_extra_play_card(
                        219, upgraded=upg_state, customized=cust_state, extra_play_icon=True
                    ),
                    msg=(upg_state, cust_state),
                )
        self.assertFalse(
            self.reg.is_safe_extra_play_card(
                {"card_id": 219, "custom_count": 2},
                upgraded=True,
                customized=None,
                confirmed_custom_options=[38],
                extra_play_icon=True,
            )
        )
        self.assertTrue(
            self.reg.is_safe_extra_play_card(
                {"card_id": 219, "custom_count": 1},
                upgraded=True,
                customized=None,
                confirmed_custom_options=[38],
                extra_play_icon=True,
            )
        )
        self.assertFalse(
            self.reg.is_safe_extra_play_card(219, upgraded=True, customized=True, confirmed_custom_options=[38, 94])
        )
        for blocked_38 in (309, 317, 451, 229, 321, 273):
            self.assertFalse(
                self.reg.is_safe_extra_play_card(
                    blocked_38, upgraded=True, customized=True, confirmed_custom_options=[38]
                ),
                msg=f"Blocked opt#38 card #{blocked_38} leaked",
            )

    def test_exact_safe_compression_212_and_special_card_classifications(self) -> None:
        safe_comp = [
            cid
            for cid in sorted(self.cards)
            if self.reg.is_safe_compression_card(cid, upgraded=True, customized=False)
        ]
        self.assertEqual(len(safe_comp), 212)

        # 9 heavy debuffs
        heavy = [cid for cid in sorted(self.cards) if self.reg.resolve_effective_traits(cid)["has_heavy_debuff"]]
        self.assertEqual(heavy, [83, 85, 95, 101, 133, 293, 615, 723, 808])

        # 10 drowsy-adding cards
        drowsy = [cid for cid in sorted(self.cards) if self.reg.resolve_effective_traits(cid)["adds_trouble_cards"]]
        self.assertEqual(drowsy, [703, 705, 707, 709, 711, 713, 715, 717, 719, 884])

        # exchangeHand cards
        exch = [cid for cid in sorted(self.cards) if self.reg.resolve_effective_traits(cid)["exchange_hand"]]
        self.assertEqual(exch, [161, 475, 806, 824])

        # #831 adds 5x 832 -> adds_deck_cards=True, adds_trouble_cards=False, banned from compression.
        t831 = self.reg.resolve_effective_traits(831)
        self.assertTrue(t831["adds_deck_cards"])
        self.assertFalse(t831["adds_trouble_cards"])
        self.assertFalse(self.reg.is_safe_compression_card(831, upgraded=True, customized=False))

        # #247 / #830 / #875 banned from compression.
        for cid in (247, 830, 875):
            self.assertFalse(self.reg.is_safe_compression_card(cid, upgraded=True, customized=False))
        self.assertTrue(self.reg.resolve_effective_traits(247)["adds_random_hand_card"])
        self.assertTrue(self.reg.resolve_effective_traits(830)["opens_card_modal_immediate"])
        self.assertTrue(self.reg.resolve_effective_traits(875)["opens_card_modal_immediate"])

        # 11 high-multiplier / nested-brace burst cards marked timing_sensitive and banned from compression.
        burst_11 = (213, 273, 313, 469, 489, 523, 535, 579, 631, 826, 844)
        for cid in burst_11:
            with self.subTest(burst_cid=cid):
                tr = self.reg.resolve_effective_traits(cid, upgraded=True)
                self.assertTrue(tr["compression_timing_sensitive"])
                self.assertEqual(tr["compression_tier"], "timing_sensitive")
                self.assertFalse(self.reg.is_safe_compression_card(cid, upgraded=True, customized=False))

        # 4 late-turn mine cards stay safe_normal and allowed for early compression!
        for cid in (471, 473, 483, 641):
            with self.subTest(mine_cid=cid):
                tr = self.reg.resolve_effective_traits(cid, upgraded=True)
                self.assertFalse(tr["compression_timing_sensitive"])
                self.assertEqual(tr["compression_tier"], "safe_normal")
                self.assertTrue(self.reg.is_safe_compression_card(cid, upgraded=True, customized=False))

    def test_all_43_asymmetric_cards_conservative_intersection_when_upgraded_none(self) -> None:
        asymmetric_ids: list[int] = []
        strictness = card_semantics._COMPRESSION_TIER_STRICTNESS
        for cid, card in sorted(self.cards.items()):
            if not card.get("unupgraded_dsl"):
                continue
            tu = self.reg.resolve_effective_traits(cid, upgraded=True)
            tp = self.reg.resolve_effective_traits(cid, upgraded=False)
            changed = [
                k
                for k in (
                    "has_limit", "immediate_extra_play", "extra_play", "stance_change", "has_play_condition",
                    "direct_stamina_cost", "resource_buff_cost", "retain_hold", "double_next_card", "extra_turn",
                    "consumes_all_resource", "adds_deck_cards", "adds_to_hand_immediate", "opens_card_modal_immediate",
                    "compression_timing_sensitive", "compression_tier", "fixed_resource_costs", "immediate_draw_count",
                    "has_heavy_debuff", "adds_trouble_cards", "exchange_hand",
                )
                if tu.get(k) != tp.get(k)
            ]
            if not changed:
                continue
            asymmetric_ids.append(cid)
            cons = self.reg.resolve_conservative_traits(cid, upgraded=None)
            ct = cons["traits"]
            self.assertEqual(ct["immediate_extra_play"], bool(tu["immediate_extra_play"] and tp["immediate_extra_play"]), cid)
            self.assertEqual(ct["has_limit"], bool(tu["has_limit"] and tp["has_limit"]), cid)
            self.assertEqual(
                ct["compression_timing_sensitive"],
                bool(tu["compression_timing_sensitive"] or tp["compression_timing_sensitive"]),
                cid,
            )
            self.assertEqual(
                ct["adds_to_hand_immediate"],
                bool(tu["adds_to_hand_immediate"] or tp["adds_to_hand_immediate"]),
                cid,
            )
            self.assertEqual(
                ct["opens_card_modal_immediate"],
                bool(tu["opens_card_modal_immediate"] or tp["opens_card_modal_immediate"]),
                cid,
            )
            self.assertEqual(cons["immediate_draw_count"], max(tu["immediate_draw_count"], tp["immediate_draw_count"]), cid)
            expected_worst = (
                tp["compression_tier"]
                if strictness[tp["compression_tier"]] >= strictness[tu["compression_tier"]]
                else tu["compression_tier"]
            )
            self.assertEqual(cons["effective_tier"], expected_worst, cid)

        self.assertEqual(len(asymmetric_ids), 43)

        # Headline asymmetric cards explicitly guarded against upgraded=None leakage.
        for cid in (505, 840, 477, 363, 151, 317, 331, 147, 816, 12, 47, 323, 335, 537, 567):
            self.assertFalse(self.reg.is_safe_extra_play_card(cid, upgraded=None), cid)
            self.assertFalse(self.reg.is_safe_compression_card(cid, upgraded=None), cid)
        # #505 unupgraded has no extra play -> make_hand_room at rem_uses=1 MUST reject when upgraded=None.
        self.assertFalse(self.reg.is_safe_hand_room_card(505, upgraded=None, remaining_card_uses=1))
        # #253 upgraded draws a card -> make_hand_room MUST reject when upgraded=None.
        self.assertFalse(self.reg.is_safe_hand_room_card(253, upgraded=None, remaining_card_uses=2))
        self.assertEqual(self.reg.immediate_draw_count(253, upgraded=None), 1)
        self.assertEqual(self.reg.immediate_draw_count(453, upgraded=None), 2)
        self.assertEqual(self.reg.immediate_draw_count(453, upgraded=False), 1)
        self.assertEqual(self.reg.immediate_draw_count(99, upgraded=None), 2)
        self.assertEqual(self.reg.immediate_draw_count(439, upgraded=True), 3)
        self.assertEqual(self.reg.immediate_draw_count(245, upgraded=None), 0)

    def test_all_11_hazard_custom_ambiguity_cards_blocked(self) -> None:
        expected_11 = {79, 219, 233, 267, 405, 407, 547, 553, 555, 557, 880}
        found = set()
        for cid in sorted(self.cards):
            if (
                self.reg.is_safe_compression_card(cid, upgraded=True, customized=False)
                or self.reg.is_safe_extra_play_card(cid, upgraded=True, customized=False)
            ):
                cons_unconfirmed = self.reg.resolve_conservative_traits(cid, upgraded=True, customized=True)
                if cons_unconfirmed["hazard_custom_uncertain"]:
                    found.add(cid)
                    self.assertFalse(self.reg.is_safe_compression_card(cid, upgraded=True, customized=True), cid)
                    self.assertFalse(self.reg.is_safe_extra_play_card(cid, upgraded=True, customized=True), cid)
                    self.assertFalse(
                        self.reg.is_safe_hand_room_card(cid, upgraded=True, customized=True, remaining_card_uses=2),
                        cid,
                    )
                    # customized=None with planned hazard option also blocked (list, set, and scoped dict).
                    haz_opt = cons_unconfirmed["hazard_custom_options"][0]
                    for planned in ([haz_opt], {haz_opt}, {cid: {haz_opt}}):
                        self.assertFalse(
                            self.reg.is_safe_compression_card(
                                cid, upgraded=True, customized=None, planned_custom_options=planned
                            ),
                            (cid, planned),
                        )
                        self.assertFalse(
                            self.reg.is_safe_hand_room_card(
                                cid,
                                upgraded=True,
                                customized=None,
                                planned_custom_options=planned,
                                remaining_card_uses=2,
                            ),
                            (cid, planned),
                        )
        self.assertEqual(found, expected_11)

        # Confirmed non-hazard option unlocks safely (e.g. #880[29], #79[14], #553[57], #219[38]).
        self.assertTrue(
            self.reg.is_safe_compression_card(880, upgraded=True, customized=True, confirmed_custom_options=[29])
        )
        self.assertTrue(
            self.reg.is_safe_compression_card(79, upgraded=True, customized=True, confirmed_custom_options=[14])
        )
        self.assertTrue(
            self.reg.is_safe_compression_card(219, upgraded=True, customized=True, confirmed_custom_options=[38])
        )
        # Confirmed hazard option stays blocked.
        self.assertFalse(
            self.reg.is_safe_compression_card(880, upgraded=True, customized=True, confirmed_custom_options=[43])
        )
        self.assertFalse(
            self.reg.is_safe_compression_card(79, upgraded=True, customized=True, confirmed_custom_options=[37])
        )
        self.assertFalse(
            self.reg.is_safe_extra_play_card(557, upgraded=True, customized=True, confirmed_custom_options=[93])
        )

    def test_unconfigured_card_rank_all_six_professions_and_invariants(self) -> None:
        rank = self.reg.unconfigured_card_rank

        # 1) 集中: SR buff card beats N pure-score; N buff basic beats N pure-score; mental preference respected.
        r_shoudou = rank(
            896, upgraded=False, profession="集中", pointer_state=None, remaining_turns=8,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="mental", prefer_upgraded=True, is_late_phase=False,
        )
        r_react = rank(
            649, upgraded=False, profession="集中", pointer_state=None, remaining_turns=8,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="mental", prefer_upgraded=True, is_late_phase=False,
        )
        r_perf = rank(
            647, upgraded=False, profession="集中", pointer_state=None, remaining_turns=8,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="mental", prefer_upgraded=True, is_late_phase=False,
        )
        r_think = rank(
            667, upgraded=False, profession="集中", pointer_state=None, remaining_turns=8,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="mental", prefer_upgraded=True, is_late_phase=False,
        )
        self.assertLess(r_think, r_shoudou)
        self.assertLess(r_shoudou, r_perf)
        self.assertLess(r_perf, r_react)

        # Cross-card upgraded=None MUST NOT beat visible upgraded=False (only upgraded=True gets boost).
        r_perf_none = rank(
            647, upgraded=None, profession="集中", pointer_state=None, remaining_turns=8,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=True, is_late_phase=False,
        )
        r_perf_false = rank(
            647, upgraded=False, profession="集中", pointer_state=None, remaining_turns=8,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=True, is_late_phase=False,
        )
        r_perf_true = rank(
            647, upgraded=True, profession="集中", pointer_state=None, remaining_turns=8,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=True, is_late_phase=False,
        )
        self.assertLess(r_perf_true, r_perf_none)
        self.assertEqual(r_perf_none, r_perf_false)

        # 2) 好调: unupgraded SSR (#147) still beats N basic (#647), and #619 stays U4 until final turn.
        r_147_unup = rank(
            147, upgraded=False, profession="好调", pointer_state=None, remaining_turns=6,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        r_647 = rank(
            647, upgraded=False, profession="好调", pointer_state=None, remaining_turns=6,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        r_619_mid = rank(
            619, upgraded=True, profession="好调", pointer_state=None, remaining_turns=3,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=True,
        )
        self.assertLess(r_147_unup, r_647)
        self.assertLess(r_647, r_619_mid)

        # 3) 好印象: persistent engines (#181 虹色ドリーマー+, #521 夢色リップ+) beat N basic mental (#18 目線の基本+).
        for engine_cid in (181, 521):
            r_eng = rank(
                engine_cid, upgraded=True, profession="好印象", pointer_state=None, remaining_turns=8,
                is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
                preferred_type="mental", prefer_upgraded=False, is_late_phase=False,
            )
            r_basic = rank(
                18, upgraded=True, profession="好印象", pointer_state=None, remaining_turns=8,
                is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
                preferred_type="mental", prefer_upgraded=False, is_late_phase=False,
            )
            self.assertLess(r_eng, r_basic, engine_cid)

        # 4) 元気: U4 resource wipe (#153 届いて！+) final-turn guard (anti-suicide when rem_uses>=2 & has_other_playable).
        r_153_non_final = rank(
            153, upgraded=True, profession="元気", pointer_state=None, remaining_turns=2,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="active", prefer_upgraded=False, is_late_phase=True,
        )
        r_153_final_multi = rank(
            153, upgraded=True, profession="元気", pointer_state=None, remaining_turns=1,
            is_confirmed_final_turn=True, remaining_card_uses=2, has_other_playable=True,
            preferred_type="active", prefer_upgraded=False, is_late_phase=True,
        )
        r_153_final_last_use = rank(
            153, upgraded=True, profession="元気", pointer_state=None, remaining_turns=1,
            is_confirmed_final_turn=True, remaining_card_uses=1, has_other_playable=True,
            preferred_type="active", prefer_upgraded=False, is_late_phase=True,
        )
        r_153_final_only_card = rank(
            153, upgraded=True, profession="元気", pointer_state=None, remaining_turns=1,
            is_confirmed_final_turn=True, remaining_card_uses=2, has_other_playable=False,
            preferred_type="active", prefer_upgraded=False, is_late_phase=True,
        )
        r_basic_late = rank(
            655, upgraded=True, profession="元気", pointer_state=None, remaining_turns=1,
            is_confirmed_final_turn=True, remaining_card_uses=2, has_other_playable=True,
            preferred_type="active", prefer_upgraded=False, is_late_phase=True,
        )
        self.assertGreater(r_153_non_final, r_basic_late)
        self.assertGreater(r_153_final_multi, r_basic_late)
        self.assertLess(r_153_final_last_use, r_basic_late)
        self.assertLess(r_153_final_only_card, r_basic_late)

        # 5) 全力: preservation cards (#595 達成感+, #683 立ち回りの基本+) are U1 when neutral early, U2b in Full Power;
        # in 集中, #685 自己管理の基本+ (preservation) is NOT exempt and loses to #2 アピールの基本+.
        r_595_neutral = rank(
            595, upgraded=True, profession="全力", pointer_state=None, remaining_turns=7,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        r_683_neutral = rank(
            683, upgraded=True, profession="全力", pointer_state=None, remaining_turns=7,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        r_595_fp = rank(
            595, upgraded=True, profession="全力", pointer_state="全力", remaining_turns=7,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        r_appeal = rank(
            2, upgraded=True, profession="全力", pointer_state="全力", remaining_turns=7,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        self.assertEqual(r_683_neutral[3], 0)
        self.assertLess(r_595_neutral, r_appeal)
        self.assertGreater(r_595_fp, r_appeal)
        r_685_conc = rank(685, upgraded=True, profession="集中", pointer_state=None, remaining_turns=7)
        r_appeal_conc = rank(2, upgraded=True, profession="集中", pointer_state=None, remaining_turns=7)
        self.assertLess(r_appeal_conc, r_685_conc)

        # 6) 強気: strong-stance card (#908) exempt when neutral/温存, penalized when 全力.
        r_908_pres = rank(
            908, upgraded=True, profession="強気", pointer_state="温存", remaining_turns=6,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        r_908_fp = rank(
            908, upgraded=True, profession="強気", pointer_state="全力", remaining_turns=6,
            is_confirmed_final_turn=False, remaining_card_uses=1, has_other_playable=True,
            preferred_type="none", prefer_upgraded=False, is_late_phase=False,
        )
        self.assertEqual(r_908_pres[3], 0)
        self.assertEqual((r_908_fp[3], r_908_fp[4]), (1, 1))

        # 7) All 19 negative cards (10 drowsy + 9 heavy debuffs) land in U3 at rem=6; drowsy relaxes at rem=2.
        for cid in (703, 705, 707, 709, 711, 713, 715, 717, 719, 884):
            r_early = rank(cid, upgraded=True, profession="集中", remaining_turns=6)
            r_rem2 = rank(cid, upgraded=True, profession="集中", remaining_turns=2, is_late_phase=True)
            self.assertEqual(r_early[3], 2, f"Drowsy card #{cid} should be U3 early")
            self.assertEqual(r_rem2[3], 1, f"Drowsy card #{cid} should relax to U2 at rem<=2")
        for cid in (83, 85, 95, 101, 133, 293, 615, 723, 808):
            r_early = rank(cid, upgraded=True, profession="集中", remaining_turns=6)
            r_rem2 = rank(cid, upgraded=True, profession="集中", remaining_turns=2, is_late_phase=True)
            self.assertEqual(r_early[3], 2, f"Heavy debuff #{cid} should be U3 early")
            self.assertEqual(r_rem2[3], 2, f"Heavy debuff #{cid} should stay U3 late")

        # 8) Double window avoids L cards; trouble 眠気 always strictly last.
        r_l_double = rank(722, upgraded=True, profession="集中", remaining_turns=6, double_window_active=True)
        r_n_double = rank(647, upgraded=True, profession="集中", remaining_turns=6, double_window_active=True)
        self.assertLess(r_n_double, r_l_double)
        r_trouble = rank(23, upgraded=False, profession="集中", remaining_turns=6)
        self.assertGreater(r_trouble, r_153_non_final)

    def test_card_fallback_acquisition_demotes_negatives_and_respects_plus(self) -> None:
        # 1) Clean sense card beats adds_deck_cards (#705) and doubleCostTurns (#83) and heavy debuffs (#101/#723).
        clean_r = self.reg.card_name(25)  # 軽い足取り+ (sense/R)
        for bad_cid in (705, 709, 831, 83, 85, 101, 293, 615, 723, 153, 619, 787):
            bad_name = self.reg.card_name(bad_cid)
            with self.subTest(bad_cid=bad_cid, bad_name=bad_name):
                pick = card_fallback.choose_acquisition_candidate(
                    [bad_name, clean_r, "眠気"], profession="集中", metadata=self.meta
                )
                self.assertEqual(pick["index"], 1)

        # 2) Zero black box: if user explicitly placed a negative card in priority_card_names, honor it!
        pick_prio = card_fallback.choose_acquisition_candidate(
            [self.reg.card_name(705), clean_r],
            profession="集中",
            priority_card_names=[self.reg.card_name(705)],
            metadata=self.meta,
        )
        self.assertEqual(pick_prio["index"], 0)
        self.assertEqual(pick_prio["reason"], "priority_profile_card")

        # 3) Preserving '+' enables upgraded_score: upgraded card beats unupgraded peer.
        pick_plus = card_fallback.choose_acquisition_candidate(
            ["軽い足取り", "軽い足取り+"], profession="集中", metadata=self.meta
        )
        self.assertEqual(pick_plus["index"], 1)
        pick_plus_fullwidth = card_fallback.choose_acquisition_candidate(
            ["軽い足取り", "軽い足取り＋"], profession="集中", metadata=self.meta
        )
        self.assertEqual(pick_plus_fullwidth["index"], 1)

    def test_card_fallback_removal_upgrade_preference_never_crosses_protection_lines(self) -> None:
        # 1) Basic card ±5 flip without crossing trouble(300) or normal(<=145).
        s_plain_def, _ = card_fallback.rank_removal_candidate("表現の基本", metadata=self.meta)
        s_plus_def, _ = card_fallback.rank_removal_candidate("表現の基本+", metadata=self.meta)
        self.assertEqual((s_plain_def, s_plus_def), (205, 200))

        s_plain_upg, _ = card_fallback.rank_removal_candidate(
            "表現の基本", metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        s_plus_upg, _ = card_fallback.rank_removal_candidate(
            "表現の基本+", metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        self.assertEqual((s_plain_upg, s_plus_upg), (200, 205))

        # 2) Normal card ±2 flip within rarity tier without crossing R > SR > SSR.
        r_card = next(c["name"] for c in self.target_cards if c["sourceType"] == "produce" and c["rarity"] == "R" and c["plan"] == "sense")
        sr_card = next(c["name"] for c in self.target_cards if c["sourceType"] == "produce" and c["rarity"] == "SR" and c["plan"] == "sense")
        ssr_card = next(c["name"] for c in self.target_cards if c["sourceType"] == "produce" and c["rarity"] == "SSR" and c["plan"] == "sense")

        s_r_plain, _ = card_fallback.rank_removal_candidate(
            r_card.rstrip("+"), profession="集中", metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        s_r_plus, _ = card_fallback.rank_removal_candidate(
            r_card, profession="集中", metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        s_sr_plus, _ = card_fallback.rank_removal_candidate(
            sr_card, profession="集中", metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        s_ssr_plus, _ = card_fallback.rank_removal_candidate(
            ssr_card, profession="集中", metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        self.assertEqual(s_r_plus - s_r_plain, 2)
        self.assertGreater(s_r_plain, s_sr_plus)
        self.assertGreater(s_sr_plus, s_ssr_plus)

        # 3) Exhaustive check across all 489 target cards: protected cards ALWAYS stay negative under prefer_upgraded.
        for card in self.target_cards:
            name_upg = card["name"]
            name_plain = name_upg.rstrip("+＋")
            if card["sourceType"] == "pIdol":
                for nm in (name_upg, name_plain):
                    score, reason = card_fallback.rank_removal_candidate(
                        nm, metadata=self.meta, upgrade_preference="prefer_upgraded"
                    )
                    self.assertEqual((score, reason), (-300, "pidol_unique_protected"), nm)
            elif card["sourceType"] != "default":
                score_c, reason_c = card_fallback.rank_removal_candidate(
                    name_upg, custom_card_names=[name_upg], metadata=self.meta, upgrade_preference="prefer_upgraded"
                )
                self.assertEqual((score_c, reason_c), (-200, "custom_target_protected"), name_upg)
                score_p, reason_p = card_fallback.rank_removal_candidate(
                    name_upg, priority_card_names=[name_upg], metadata=self.meta, upgrade_preference="prefer_upgraded"
                )
                self.assertEqual((score_p, reason_p), (-150, "priority_card_protected"), name_upg)

        # 4) choose_removal_candidate & choose_removal_candidate_v2 forward upgrade_preference cleanly.
        pick_def = card_fallback.choose_removal_candidate(["表現の基本+", "表現の基本"], metadata=self.meta)
        pick_upg = card_fallback.choose_removal_candidate(
            ["表現の基本+", "表現の基本"], metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        self.assertEqual(pick_def["index"], 1)
        self.assertEqual(pick_upg["index"], 0)
        pick_v2 = card_fallback.choose_removal_candidate_v2(
            ["表現の基本+", "表現の基本"], metadata=self.meta, upgrade_preference="prefer_upgraded"
        )
        self.assertEqual(pick_v2["index"], 0)


if __name__ == "__main__":
    unittest.main()
