"""Regression tests for HIF pipeline anti-livelock guards, transitions, assets, and Wave A closure."""
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
for extra_path in (str(ROOT), str(ROOT / "tests"), str(ROOT / "tools")):
    if extra_path not in sys.path:
        sys.path.insert(0, extra_path)

from extensions.hif import run_history as _run_history  # noqa: F401, E402
from validate import FORBIDDEN_INTERFACE_KEYS  # noqa: E402
from test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch  # noqa: E402

ENTRY = MODULES["entry_recovery"]
SCHEDULE = MODULES["schedule"]
SHOP = MODULES["shop"]
DECK = MODULES["deck"]


def _read_content_json(rel_path: str) -> dict:
    return json.loads((CONTENT_ROOT / rel_path).read_text(encoding="utf-8"))


def _is_direct_hit(node: dict) -> bool:
    rec = node.get("recognition")
    return rec == "DirectHit" or (isinstance(rec, dict) and rec.get("type") == "DirectHit")


def _load_reco_module():
    package = "hif_reco_livelock_test"
    action = types.ModuleType(f"{package}.action.produce")
    cards_cls = NS(
        TURN_COUNT_ROI=[34, 68, 56, 44],
        TURN_COUNT_WIDE_ROI=[14, 64, 88, 64],
        TURN_COUNT_EXPECTED=r"\d{1,2}",
    )
    setattr(action, "ProduceHIF__ProduceCardsAuto", cards_cls)
    for name in (
        "ProduceHIF__ProduceHIFConsultAuto",
        "ProduceHIF__ProduceHIFLessonAuto",
        "ProduceHIF__ProduceHIFOptionAuto",
        "ProduceHIF__ProduceHIFRestAuto",
        "ProduceHIF__ProduceHIFTrainAuto",
    ):
        setattr(action, name, MagicMock(name=name))
    recognition = type(
        "CustomRecognition",
        (),
        {
            "AnalyzeArg": object,
            "AnalyzeResult": staticmethod(lambda box=None, detail=None: NS(box=box, detail=detail)),
        },
    )
    server = type("AgentServer", (), {"custom_recognition": staticmethod(lambda _name: lambda cls: cls)})
    recovery_state = NS(date_requested=False, bind=lambda _argv: NS(deadline=None, now=lambda: 0.0))
    stubs = {
        "utils": NS(logger=MagicMock()),
        "maa": types.ModuleType("maa"),
        "maa.define": NS(RectType=list),
        "maa.context": NS(Context=object),
        "maa.agent": types.ModuleType("maa.agent"),
        "maa.agent.agent_server": NS(AgentServer=server),
        "maa.custom_recognition": NS(CustomRecognition=recognition),
        "extensions.hif.recovery": NS(state=recovery_state),
        package: types.ModuleType(package),
        f"{package}.action": types.ModuleType(f"{package}.action"),
        f"{package}.action.produce": action,
        f"{package}.reco": types.ModuleType(f"{package}.reco"),
    }
    reco_path = ROOT / "extensions/hif/agent/hif/reco/produce.py"
    spec = importlib.util.spec_from_file_location(f"{package}.reco.produce", reco_path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


class TestHifPipelineLivelockAndAssets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = _read_content_json("resource/base/pipeline/HIF.json")
        cls.hif_text = (CONTENT_ROOT / "resource/base/pipeline/HIF.json").read_text(encoding="utf-8")
        cls.interface = _read_content_json("interface.json")
        cls.produce_hif = _read_content_json("tasks/produce_hif.json")
        cls.reco_mod = _load_reco_module()

    def test_star_bonus_nodes_fully_removed_and_entry_hub_clean(self):
        for removed in (
            "ProduceHIF__ProduceHIFStarBonusTap",
            "ProduceHIF__ProduceHIFFinalBonus",
            "ProduceHIF__ProduceHIFFailedBonus",
        ):
            self.assertNotIn(removed, self.hif)
            self.assertNotIn(removed, self.hif_text)
        self.assertNotIn("スター性獲得", self.hif_text)

        entry_next = self.hif["ProduceHIF__ProduceEntryHIF"]["next"]
        bare_next = [item.split("]", 1)[-1] for item in entry_next]

        self.assertEqual(entry_next[-1], "[JumpBack]ProduceHIF__Click_1")
        self.assertEqual(bare_next.count("ProduceHIF__Click_1"), 1)
        click_1_idx = len(entry_next) - 1
        for must_precede in (
            "ProduceHIF__ProduceHIFCardsFlag",
            "ProduceHIF__ProduceHIFFinalRatingFlag",
            "ProduceHIF__ProduceHIFMidOverlayTap",
            "ProduceHIF__ProduceHIFButton",
            "ProduceHIF__ProduceSkipChatFlag",
            "ProduceHIF__ProduceSkip",
            "ProduceHIF__ProduceContinue",
            "ProduceHIF__ProduceHIFMainScreenRecord",
            "ProduceHIF__ProduceHIFMainScreenFlag",
        ):
            self.assertLess(bare_next.index(must_precede), click_1_idx, must_precede)
        self.assertNotIn("ProduceHIF__ProduceHIFRetryPrompt", bare_next)
        self.assertIn("ProduceHIF__ProduceHIFFinalVictory", entry_next)
        self.assertIn("ProduceHIF__ProduceHIFFinalDefeat", entry_next)
        self.assertIn("ProduceHIF__ProduceHIFReChallengeFlag", entry_next)
        self.assertIn("ProduceHIF__ProduceHIFNextFlag", entry_next)
        self.assertLess(
            entry_next.index("ProduceHIF__ProduceHIFFinalVictory"),
            entry_next.index("ProduceHIF__ProduceHIFNextFlag"),
        )
        self.assertLess(
            entry_next.index("ProduceHIF__ProduceHIFFinalDefeat"),
            entry_next.index("ProduceHIF__ProduceHIFNextFlag"),
        )
        self.assertIn("ProduceHIF__ProduceHIFRetryPrompt", self.hif["ProduceHIF__ProduceHIFFinalDefeat"]["next"])

    def test_round1_and_final_victory_controlled_transitions_closed_and_non_escaping(self):
        self.assertEqual(
            self.hif["ProduceHIF__ProduceHIFReChallengeFlag"]["next"],
            ["ProduceHIF__ProduceHIFRound1Transition"],
        )
        self.assertEqual(
            self.hif["ProduceHIF__ProduceHIFNextFlag"]["next"],
            ["ProduceHIF__ProduceHIFRound1Transition"],
        )

        r1_next = self.hif["ProduceHIF__ProduceHIFRound1Transition"]["next"]
        r1_bare = [item.split("]", 1)[-1] for item in r1_next]
        self.assertNotIn("ProduceHIF__ProduceEntryHIF", r1_bare)
        self.assertNotIn("ProduceHIF__ProduceHIFCardsFlag", r1_bare)
        for required in (
            "[JumpBack]ProduceHIF__ProduceNetworkRetry",
            "ProduceHIF__DateRecover",
            "[JumpBack]ProduceHIF__ProduceHIFRecoveryExpired",
            "[JumpBack]ProduceHIF__ProduceHideNotice",
            "[JumpBack]ProduceHIF__ProduceGuideHide",
            "[JumpBack]ProduceHIF__ProduceHIFRankingPtPopup",
            "ProduceHIF__ProduceExit",
            "ProduceHIF__ProduceHIFFinalVictory",
            "ProduceHIF__ProduceHIFFinalDefeat",
            "ProduceHIF__ProduceHIFFailedFlag",
            "[JumpBack]ProduceHIF__ProduceHIFShow",
            "[JumpBack]ProduceHIF__ProduceHIFRetryConfirm",
            "ProduceHIF__ProduceHIFRetryBattleReady",
            "[JumpBack]ProduceHIF__ProduceHIFStaminaFullPopup",
            "[JumpBack]ProduceHIF__ProduceHIFSupportOKFlag",
            "ProduceHIF__ProduceHIFCardCustomFlag",
            "ProduceHIF__ProduceHIFEndFlag",
            "ProduceHIF__ProduceHIFReChallengeFlag",
            "ProduceHIF__ProduceHIFNextFlag",
            "[JumpBack]ProduceHIF__ProduceHIFEndFinalRatingFlag",
            "ProduceHIF__ProduceHIFFinishedFlag",
            "[JumpBack]ProduceHIF__ProduceHIFMidOverlayTap",
            "[JumpBack]ProduceHIF__ProduceHIFButton",
            "[JumpBack]ProduceHIF__ProduceSkipChatFlag",
            "[JumpBack]ProduceHIF__ProduceSkip",
        ):
            self.assertIn(required, r1_next)
        for removed_day1_to_6 in (
            "ProduceHIF__ProduceHIFLessonFlag",
            "ProduceHIF__ProduceHIFTrainFlag",
            "ProduceHIF__ProduceHIFOptionFlag",
            "ProduceHIF__ProduceHIFGenericOptionsFlag",
            "ProduceHIF__ProduceHIFSupplyCardFlag",
            "ProduceHIF__ProduceHIFCardSwapFlag",
            "ProduceHIF__ProduceHIFExchangeFlag",
            "ProduceHIF__ProduceHIFConsultShopFlag",
            "ProduceHIF__ProduceHIFRestFlag",
            "ProduceHIF__ProduceHIFDrinkFlag",
        ):
            self.assertNotIn(removed_day1_to_6, r1_bare)
        self.assertEqual(r1_next[-1], "[JumpBack]ProduceHIF__Click_1")

        # 本战 2 优胜过渡子图 + 演出入口模板
        show_node = self.hif["ProduceHIF__ProduceHIFShow"]
        self.assertEqual(show_node["recognition"]["param"]["template"], "produce/HIF/show.png")
        self.assertNotIn("next", show_node)

        vic = self.hif["ProduceHIF__ProduceHIFFinalVictory"]
        self.assertEqual(vic["recognition"]["param"]["custom_recognition"], "ProduceHIF__ProduceHIFFinalVictoryAuto")
        self.assertEqual(vic["action"]["param"]["custom_action"], "ProduceHIF__ProduceHIFRecordHistoryAuto")
        vic_next = vic["next"]
        for required in (
            "ProduceHIF__ProduceExit",
            "[JumpBack]ProduceHIF__ProduceHIFShow",
            "[JumpBack]ProduceHIF__ProduceHIFEndFinalRatingFlag",
            "ProduceHIF__ProduceGeneration",
            "[JumpBack]ProduceHIF__ProduceHIFButton",
            "[JumpBack]ProduceHIF__ProduceSkip",
        ):
            self.assertIn(required, vic_next)
        self.assertEqual(vic_next[-1], "[JumpBack]ProduceHIF__Click_1")

        # ProduceEnd / ProduceGeneration 补齐稳健 ProduceEndNext 与无逃逸最终评价预采
        end_rating = self.hif["ProduceHIF__ProduceHIFEndFinalRatingFlag"]
        self.assertNotIn("next", end_rating)
        self.assertNotIn("Defeat", "ProduceHIF__ProduceHIFEndFinalRatingFlag")
        self.assertIn("ProduceHIF__ProduceHIFEndFinalRatingFlag", ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto._PRECAPTURE_RATING_NODES)

        end_next_node = self.hif["ProduceHIF__ProduceEndNext"]
        self.assertEqual(end_next_node["recognition"]["param"]["threshold"], 0.85)
        self.assertIsInstance(end_next_node["pre_wait_freezes"], dict)
        self.assertEqual(end_next_node["action"]["param"]["custom_action"], "ProduceHIF__ProduceHIFClickRecoBoxAuto")
        self.assertIn("ProduceHIF__ProduceEndNext", SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto.SETTLEMENT_REVERIFY_NODES)

        self.assertIn("[JumpBack]ProduceHIF__ProduceHIFEndFinalRatingFlag", self.hif["ProduceHIF__ProduceEnd"]["next"])
        self.assertIn("[JumpBack]ProduceHIF__ProduceEndNext", self.hif["ProduceHIF__ProduceEnd"]["next"])
        self.assertIn("[JumpBack]ProduceHIF__ProduceEndNext", self.hif["ProduceHIF__ProduceGeneration"]["next"])

        # 本战 1 失败保持回主页续局；本战 2 败退提示降级终点对齐 ProduceHIFFinalDefeatHome；全部 [JumpBack] 无逃逸
        self.assertIn("ProduceHIF__ProduceHIFDefeatStop", self.hif["ProduceHIF__ProduceHIFRetryPrompt"]["next"])
        self.assertIn("ProduceHIF__ProduceHIFFinalDefeatHome", self.hif["ProduceHIF__ProduceHIFDefeatStop"]["next"])
        self.assertIn("ProduceHIF__ProduceBackHome", self.hif["ProduceHIF__ProduceHIFFailedEnd"]["next"])
        self.assertIn("ProduceHIF__ProduceBackHome", self.hif["ProduceHIF__ProduceHIFFailedStop"]["next"])

        for parent in (
            "ProduceHIF__ProduceHIFFinalVictory",
            "ProduceHIF__ProduceEnd",
            "ProduceHIF__ProduceHIFFailedEnd",
            "ProduceHIF__ProduceHIFFailedStop",
            "ProduceHIF__ProduceHIFFinalDefeat",
            "ProduceHIF__ProduceHIFDefeatEnd",
            "ProduceHIF__ProduceHIFDefeatStop",
        ):
            for edge in self.hif[parent]["next"]:
                if isinstance(edge, str) and edge.startswith("[JumpBack]"):
                    target_name = edge[len("[JumpBack]"):]
                    target_next = self.hif[target_name].get("next") or []
                    self.assertNotIn("ProduceHIF__ProduceEntryHIF", target_next, f"{parent} -> {edge}")

    def test_p0_2_retry_battle_ready_health_mask_copy_exchange_and_hud_assets(self):
        ready = self.hif["ProduceHIF__ProduceHIFRetryBattleReady"]
        self.assertEqual(ready["recognition"]["type"], "Custom")
        self.assertEqual(ready["recognition"]["param"]["custom_recognition"], "ProduceHIF__ProduceHIFCardsFlagAuto")

        health_flag = self.hif["ProduceHIF__ProduceRecognitionHealthFlag"]
        self.assertEqual(health_flag["recognition"]["param"]["roi"], [512, 125, 168, 130])
        health_path = CONTENT_ROOT / "resource/base/image/produce/health.png"
        self.assertTrue(health_path.is_file())
        health_img = cv2.imdecode(np.frombuffer(health_path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
        self.assertEqual(health_img.shape[:2], (31, 36))
        green_pixels = int(((health_img[:, :, 0] == 0) & (health_img[:, :, 1] == 255) & (health_img[:, :, 2] == 0)).sum())
        self.assertGreater(green_pixels, 0)

        move_tpls = self.hif["ProduceHIF__ProduceMoveCards"]["recognition"]["param"]["template"]
        self.assertIn("produce/copy.png", move_tpls)
        for rel in (
            "resource/base/image/produce/copy.png",
            "resource/base/image/produce/exchange_icon.png",
            "resource/base/image/produce/HIF/show.png",
        ):
            self.assertTrue((CONTENT_ROOT / rel).is_file(), f"Missing asset: {rel}")
        self.assertFalse((CONTENT_ROOT / "resource/base/image/produce/skip_round_plain.png").exists())

        ex_rec = self.hif["ProduceHIF__ProduceHIFExchangeFlag"]["recognition"]
        self.assertEqual(ex_rec["type"], "And")
        self.assertEqual(ex_rec["param"]["all_of"][0]["template"], "produce/exchange_icon.png")
        self.assertEqual(ex_rec["param"]["all_of"][0]["roi"], [0, 28, 182, 58])

        hud_dir = CONTENT_ROOT / "resource/base/image/hif/hud_buffs"
        for name in (
            "stance_neutral.png",
            "stance_strength.png",
            "stance_preservation.png",
            "stance_full_power.png",
            "additional_card_uses.png",
            "double_card_effect_inactive.png",
        ):
            tpl_path = hud_dir / name
            self.assertTrue(tpl_path.is_file(), f"Missing HUD buff template: {name}")
            img = cv2.imdecode(np.frombuffer(tpl_path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertEqual(img.shape[:2], (56, 56), name)
            greens = int(((img[:, :, 0] == 0) & (img[:, :, 1] == 255) & (img[:, :, 2] == 0)).sum())
            self.assertGreater(greens, 0, name)
        readme = (hud_dir / "README.md").read_text(encoding="utf-8")
        self.assertIn("f23ef94465370294e12396abdffaab99e7788744", readme)
        self.assertIn("720×1280", readme)
        self.assertIn("fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d", readme)

    def test_produce_show_start_is_pure_readonly_and_cards_flag_turn_wide_fallback(self):
        show_start = self.reco_mod.ProduceHIF__ProduceShowStart()
        actions = []
        ctx = NS(run_action=lambda *args, **kwargs: actions.append(args))
        portrait = np.zeros((1280, 720, 3), dtype=np.uint8)
        landscape = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertIsNone(show_start.analyze(ctx, NS(image=portrait)).box)
        self.assertEqual(show_start.analyze(ctx, NS(image=landscape)).box, [0, 0, 1, 1])
        self.assertEqual(actions, [])

        # detail 规范为 dict
        self.assertIsInstance(self.reco_mod.ProduceHIF__DateRequestedAuto().analyze(ctx, NS()).detail, dict)
        self.assertIsInstance(self.reco_mod.ProduceHIF__ProduceHIFRecoveryExpiredAuto().analyze(ctx, NS()).detail, dict)

        # ProduceHIFCardsFlagAuto 先走 only_rec=True，再兜底宽框 [14,64,88,64]
        cards_flag = self.reco_mod.ProduceHIF__ProduceHIFCardsFlagAuto()
        seen_turn_params = []

        def run_rec(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionSkipRound":
                return NS(hit=True)
            param = (pipeline_override or {}).get(node, {})
            roi = param.get("roi")
            if roi == cards_flag.TURN_TITLE_ROI:
                return NS(hit=True, filtered_results=[NS(text="残りターン")])
            seen_turn_params.append(param)
            if roi == [14, 64, 88, 64]:
                return NS(hit=True, filtered_results=[NS(text="4")])
            return NS(hit=False, filtered_results=[])

        res = cards_flag.analyze(NS(run_recognition=run_rec), NS(image=np.full((1280, 720, 3), 128, dtype=np.uint8)))
        self.assertEqual(res.box, [0, 0, 1, 1])
        self.assertTrue(seen_turn_params[0].get("only_rec"))
        self.assertEqual(seen_turn_params[-1]["roi"], [14, 64, 88, 64])

    def test_prebattle_stamina_max_sampling_and_loop_reset_clearing(self):
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        ocr_calls = []
        recorded = []

        def make_ctx(text="35/42", score=0.92):
            def run_rec(node, _img, pipeline_override=None):
                ocr_calls.append(pipeline_override[node])
                return NS(hit=True, filtered_results=[NS(text=text, score=score)])

            return NS(tasker=NS(stopping=False), run_recognition=run_rec, get_node_data=lambda _n: {})

        # 未引用 stamina_max/stamina_pct 时 0 开销（不触发 OCR）
        with patch.object(COMMON, "_safe_profession_view", return_value={"battle": {"required_hud_metrics": {"remaining_turns"}}}):
            self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx(), frame, SHOP.STAMINA_DAY_ROI))
        self.assertEqual(ocr_calls, [])

        # 引用 stamina_pct 时采样 1 次并写入 record_task_stamina_max
        with patch.object(COMMON, "_safe_profession_view", return_value={"battle": {"required_hud_metrics": {"stamina_pct"}}}), \
                patch.object(COMMON, "record_task_stamina_max", side_effect=recorded.append, create=True):
            self.assertEqual(SHOP.maybe_sample_stamina_max(make_ctx("35 / 42", 0.91), frame, SHOP.STAMINA_INTERVAL_SHOP_ROI), 42)
            self.assertEqual(ocr_calls[-1]["roi"], [328, 48, 122, 42])
            # 拒绝低置信度 / cur > max / max == 0 / 四位数子串
            self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx("35/42", 0.75), frame, SHOP.STAMINA_DAY_ROI))
            self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx("50/42", 0.95), frame, SHOP.STAMINA_DAY_ROI))
            self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx("0/0", 0.95), frame, SHOP.STAMINA_DAY_ROI))
            self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx("1234/56", 0.95), frame, SHOP.STAMINA_DAY_ROI))
            self.assertIsNone(SHOP.maybe_sample_stamina_max(make_ctx("35/4200", 0.95), frame, SHOP.STAMINA_DAY_ROI))
        self.assertEqual(recorded, [42])

        # ProduceLoopResetAuto 新局按 task_id 清理 stamina_max 与 battle_session
        cleared_stamina, cleared_session = [], []
        reset_ctx = NS(
            tasker=NS(stopping=False),
            get_node_data=lambda _n: {},
            clear_hit_count=lambda _n: None,
        )
        with patch.object(COMMON, "clear_task_stamina_max", side_effect=lambda **kw: cleared_stamina.append(kw), create=True), \
                patch.object(COMMON, "clear_task_battle_session", side_effect=lambda **kw: cleared_session.append(kw), create=True):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                reset_ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=4201))
            )
        self.assertEqual(cleared_stamina, [{"task_id": 4201}])
        self.assertEqual(cleared_session, [{"task_id": 4201}])

    def test_exam1_score_rechallenge_victory_battle2_skip_and_exchange_icon_guard(self):
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        frame = np.full((1280, 720, 3), 240, dtype=np.uint8)
        clicks, overrides = [], []

        def run_rec(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentityMatch":
                tpl = pipeline_override[node]["template"]
                if tpl == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.NEXT_TPL:
                    return NS(hit=True, filtered_results=[NS(box=[260, 1080, 200, 60])])
                return NS(hit=False, filtered_results=[])
            if node == "ProduceHIF__ProduceRecognitionScore":
                roi = pipeline_override[node]["roi"]
                if roi == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.ROUND1_ROI:
                    return NS(hit=True, filtered_results=[NS(text="ラウンド1結果", box=[20, 80, 260, 42], score=0.98)])
                if roi == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.SCORE_ROI:
                    return NS(
                        hit=True,
                        filtered_results=[
                            NS(text="780,000", box=[360, 480, 140, 36], score=0.98),
                            NS(text="ログ", box=[610, 480, 60, 36], score=0.99),
                        ],
                    )
            return NS(hit=False, filtered_results=[])

        ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda name: {"enabled": True} if name == "ProduceHIF__ProduceHIFBattle2Skip" else {},
            run_recognition=run_rec,
            clear_hit_count=lambda _n: None,
            override_next=lambda node, nxt: overrides.append((node, nxt)),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            # 1) 非再挑战普通结果页 ProduceHIFNextFlag 自动记录 exam1_score 并点次へ
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=4301)))
            ENTRY.ProduceHIF__ProduceHIFRecordHistoryAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFNextFlag", task_detail=NS(task_id=4301), box=[260, 1080, 200, 60])
            )
            self.assertEqual(ENTRY.get_active_run().exam1_score, 780000)
            self.assertEqual(clicks[-1], (360, 1110))

            # 2) ReChallengeAuto 达标走模板次へ中心 (360, 1110)
            clicks.clear()
            SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFReChallengeFlag", task_detail=NS(task_id=4301))
            )
            self.assertEqual(clicks, [(360, 1110)])

            # 3) SKIP本战2 开启时，ProduceHIFRetryRecordAuto 直接改写走 ProduceHIFDefeatEnd/DefeatStop，不点再挑战
            clicks.clear()
            overrides.clear()
            ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                ctx, NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=4301), box=[400, 1120, 140, 50])
            )
            self.assertEqual(clicks, [])
            self.assertEqual(ENTRY.get_active_run().exam2_retries, 0)
            self.assertEqual(ENTRY.get_active_run().outcome, "exam2_fail")
            self.assertIn("ProduceHIF__ProduceHIFDefeatEnd", overrides[0][1])
            self.assertIn("ProduceHIF__ProduceHIFDefeatStop", overrides[0][1])

            # 4) 本战2优胜交叉校验：place==1 + 優勝 命中，place==2 拒绝
            vic_reco = ENTRY.ProduceHIF__ProduceHIFFinalVictoryAuto()
            def vic_rec_ctx(log_y: int):
                def rec(node, _img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceHIFNextFlag":
                        return NS(hit=True, box=[240, 1100, 240, 70])
                    if node == "ProduceHIF__ProduceRecognitionScore":
                        roi = pipeline_override[node]["roi"]
                        if roi == ENTRY._DEFEAT_HEADING_ROI:
                            return NS(hit=True, filtered_results=[
                                NS(text="現在順位", box=[20, 40, 120, 32], score=0.96),
                                NS(text="優勝", box=[20, 110, 90, 44], score=0.98),
                            ])
                        if roi == ENTRY._DEFEAT_SCORE_ROI:
                            return NS(hit=True, filtered_results=[NS(text="ログ", box=[560, log_y, 60, 36], score=0.98)])
                    return NS(hit=False, filtered_results=[])

                return NS(tasker=NS(stopping=False), run_recognition=rec)

            self.assertEqual(vic_reco.analyze(vic_rec_ctx(295), NS(image=frame)).box, [240, 1100, 240, 70])
            self.assertIsNone(vic_reco.analyze(vic_rec_ctx(480), NS(image=frame)).box)

            # 5) ExchangeAuto 在真实 720x1280 画面缺顶部 exchange_icon.png 时跳过不点卡
            ex_clicks = []
            ex_ctx = NS(
                tasker=NS(
                    stopping=False,
                    controller=NS(
                        post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
                        post_click=lambda x, y: ex_clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                    ),
                ),
                run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
                get_node_data=lambda _n: {},
            )
            self.assertTrue(DECK.ProduceHIF__ProduceHIFExchangeAuto().run(ex_ctx, None))
            self.assertEqual(ex_clicks, [])

            # 6) ProduceSkipShowAuto 已挂 @_hif_date_interrupt，跨日异常安全展开
            skip_action = SCHEDULE.ProduceHIF__ProduceSkipShowAuto()
            with hif_patch("_hif_retry_network", side_effect=PRODUCE._HifDateChanged):
                self.assertFalse(skip_action.run(ex_ctx, NS(node_name="ProduceHIF__ProduceSkipShow")))
            self.assertTrue(PRODUCE._hif_recovery.date_requested)
            PRODUCE._hif_recovery.reset(None)
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)

    def test_override_next_restores_round1_transition_and_defeat_retry_wait_chain(self):
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)
        bright_frame = np.full((1280, 720, 3), 40, dtype=np.uint8)
        bright_frame[1120:1170, 400:540] = 245

        # 1) 本战1：同任务先触发再挑战覆写 RetryBattleReady → 重打达标点「次へ」必须显式还原 ProduceHIFRound1Transition
        r1_score = ["520,000"]
        r1_overrides, r1_clicks = [], []

        def r1_rec(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentityMatch":
                if pipeline_override[node]["template"] == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.NEXT_TPL:
                    return NS(hit=True, filtered_results=[NS(box=[260, 1080, 200, 60])])
                return NS(hit=False, filtered_results=[])
            if node == "ProduceHIF__ProduceRecognitionScore":
                roi = pipeline_override[node]["roi"]
                if roi == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.ROUND1_ROI:
                    return NS(hit=True, filtered_results=[NS(text="ラウンド1結果", box=[20, 80, 260, 42], score=0.98)])
                if roi == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.SCORE_ROI:
                    return NS(
                        hit=True,
                        filtered_results=[
                            NS(text=r1_score[0], box=[360, 480, 140, 36], score=0.98),
                            NS(text="ログ", box=[610, 480, 60, 36], score=0.99),
                        ],
                    )
                if roi == SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto.RECHALLENGE_COUNT_ROI:
                    return NS(hit=True, filtered_results=[NS(text="あと1回", box=[50, 1060, 80, 30], score=0.95)])
            return NS(hit=False, filtered_results=[])

        r1_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bright_frame)),
                    post_click=lambda x, y: r1_clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda name: {"max_hit": 700000} if name == "ProduceHIF__ProduceHIFReChallengeFlag" else {},
            run_recognition=r1_rec,
            clear_hit_count=lambda _n: None,
            override_next=lambda node, nxt: r1_overrides.append((node, nxt)),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                r1_ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=4401))
            )
            # 第1次：52万 < 70万 → 点再挑戦并覆写为 RetryConfirm + RetryBattleReady
            SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto().run(
                r1_ctx, NS(node_name="ProduceHIF__ProduceHIFReChallengeFlag", task_detail=NS(task_id=4401))
            )
            self.assertEqual(r1_overrides[-1][0], "ProduceHIF__ProduceHIFReChallengeFlag")
            self.assertIn("ProduceHIF__ProduceHIFRetryBattleReady", r1_overrides[-1][1])
            self.assertEqual(ENTRY.get_active_run().exam1_retries, 1)

            # 第2次：重打达标 82万 >= 70万 → 点次へ且显式还原 ProduceHIFRound1Transition
            r1_score[0] = "820,000"
            SCHEDULE.ProduceHIF__ProduceHIFReChallengeAuto().run(
                r1_ctx, NS(node_name="ProduceHIF__ProduceHIFReChallengeFlag", task_detail=NS(task_id=4401))
            )
            self.assertEqual(
                r1_overrides[-1],
                ("ProduceHIF__ProduceHIFReChallengeFlag", ["ProduceHIF__ProduceHIFRound1Transition"]),
            )
            self.assertEqual(ENTRY.get_active_run().exam1_score, 820000)

        # 2) 本战2多局同任务：第1局 exam1_fail 污染 DefeatRetry.next → 第2局正常再挑战必须显式还原默认重战等待链
        r2_overrides, r2_clicks = [], []

        def r2_rec(node, _img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionScore" and pipeline_override[node]["roi"] == ENTRY._RETRY_COUNT_ROI:
                return NS(hit=True, filtered_results=[NS(text="あと1回", box=[350, 1055, 90, 30], score=0.95)])
            return NS(hit=False, filtered_results=[])

        r2_ctx = NS(
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bright_frame)),
                    post_click=lambda x, y: r2_clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
            get_node_data=lambda _n: {},
            run_recognition=r2_rec,
            clear_hit_count=lambda _n: None,
            override_next=lambda node, nxt: r2_overrides.append((node, nxt)),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            # 第1局：exam1_fail 触发隔离覆写 DefeatRetry.next -> FailedEnd/FailedStop
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                r2_ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=4402))
            )
            ENTRY.ProduceHIF__ProduceHIFFailedMarkAuto().run(
                r2_ctx, NS(node_name="ProduceHIF__ProduceHIFFailedFlag", task_detail=NS(task_id=4402))
            )
            ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                r2_ctx, NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=4402), box=[400, 1120, 140, 50])
            )
            self.assertIn("ProduceHIF__ProduceHIFFailedEnd", r2_overrides[-1][1])

            # 第2局（同一 task_id=4402）：本战2败退正常再挑战 → 显式还原默认 RetryConfirm + RetryBattleReady 链
            ENTRY.ProduceHIF__ProduceLoopResetAuto().run(
                r2_ctx, NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=4402))
            )
            ENTRY.get_active_run().set_outcome("exam2_fail")
            ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto().run(
                r2_ctx, NS(node_name="ProduceHIF__ProduceHIFDefeatRetry", task_detail=NS(task_id=4402), box=[400, 1120, 140, 50])
            )
            self.assertEqual(
                r2_overrides[-1],
                (
                    "ProduceHIF__ProduceHIFDefeatRetry",
                    list(ENTRY.ProduceHIF__ProduceHIFRetryRecordAuto._DEFAULT_RETRY_NEXT),
                ),
            )
            self.assertEqual(ENTRY.get_active_run().exam2_retries, 1)
            self.assertEqual(r2_clicks, [(470, 1145)])
        ENTRY.reset_history_session(reset_recall=True, reset_progress=True)

    def test_jumpback_direct_hit_nodes_have_bounded_max_hit_and_throttle(self):
        click_1 = self.hif["ProduceHIF__Click_1"]
        self.assertIsInstance(click_1.get("max_hit"), int)
        self.assertGreater(click_1["max_hit"], 0)
        self.assertIsInstance(click_1.get("post_delay"), int)
        self.assertGreater(click_1["post_delay"], 0)

        skip_show = self.hif["ProduceHIF__ProduceSkipShow"]
        self.assertIsInstance(skip_show.get("max_hit"), int)
        self.assertGreater(skip_show["max_hit"], 0)

        # Every [JumpBack] DirectHit target across HIF.json must define a finite max_hit
        # so it cannot silently reset its parent node's timeout forever.
        for parent_name, parent in self.hif.items():
            if not isinstance(parent, dict):
                continue
            for edge in parent.get("next") or []:
                if not isinstance(edge, str) or not edge.startswith("[JumpBack]"):
                    continue
                target_name = edge[len("[JumpBack]"):]
                target = self.hif.get(target_name)
                if isinstance(target, dict) and _is_direct_hit(target):
                    max_hit = target.get("max_hit")
                    self.assertIsInstance(
                        max_hit,
                        int,
                        f"{parent_name} -> {edge} is DirectHit without finite max_hit",
                    )
                    self.assertGreater(
                        max_hit,
                        0,
                        f"{parent_name} -> {edge} must have positive max_hit",
                    )

    def test_strategy_snapshot_placeholder_node_contract(self):
        node = self.hif["ProduceHIF__StrategySnapshotFlag"]
        self.assertIs(node.get("enabled"), False)
        self.assertEqual(node["recognition"], {"type": "DirectHit", "param": {}})
        self.assertEqual(node["action"], {"type": "DoNothing", "param": {}})

    def test_interface_metadata_and_controllers_clean(self):
        for forbidden in FORBIDDEN_INTERFACE_KEYS:
            self.assertNotIn(forbidden, self.interface)

        desc = self.interface.get("description", "")
        self.assertTrue(desc)
        self.assertNotIn("仅手动更新", desc)

        controller_names = [item.get("name") for item in self.interface.get("controller", [])]
        controller_types = [item.get("type") for item in self.interface.get("controller", [])]
        self.assertNotIn("PlayCover", controller_names)
        self.assertNotIn("PlayCover", controller_types)
        for res in self.interface.get("resource", []):
            self.assertNotIn("PlayCover", res.get("controller", []))

    def test_produce_hif_option_copy_and_i18n_fixes(self):
        options = self.produce_hif["option"]
        rechallenge_desc = options["HIF.本战1再挑战"]["description"]
        self.assertNotIn("顺位非第一", rechallenge_desc)
        self.assertIn("分数", rechallenge_desc)
        self.assertIn("本战1再挑战分数线", rechallenge_desc)

        self.assertNotIn("HIF.手动输入培育次数", options)
        count_opt = options["HIF.培育次数"]
        self.assertEqual(count_opt["type"], "input")
        self.assertEqual(count_opt["label"], "$培育次数")
        self.assertEqual(count_opt["description"], "$培育次数说明")
        self.assertEqual(count_opt["pipeline_override"], {})
        self.assertEqual(len(count_opt["inputs"]), 1)
        self.assertEqual(count_opt["inputs"][0]["name"], "produce_times")
        self.assertEqual(count_opt["inputs"][0]["pipeline_type"], "string")

    def test_dead_nodes_and_legacy_orphan_assets_removed(self):
        shopping = _read_content_json("resource/base/pipeline/Shopping.json")
        work = _read_content_json("resource/base/pipeline/Work.json")
        self.assertNotIn("ShoppingBack", shopping)
        self.assertNotIn("WorkTimeAutoShowFlag", work)
        self.assertNotIn("WorkTimeAutoLiveFlag", work)

        removed_root_files = [
            "assets/resource/mfa_layout.json",
            "extensions/hif/namespace.json",
            "agent/main.py",
        ]
        for rel in removed_root_files:
            self.assertFalse((ROOT / rel).exists(), f"Dead/orphan file should be removed: {rel}")

        removed_content_images = [
            "resource/base/image/challenge_skip.png",
            "resource/base/image/challenge_star.png",
            "resource/base/image/date_change.png",
            "resource/base/image/decide_refused.png",
            "resource/base/image/downloading.png",
            "resource/base/image/gift.png",
            "resource/base/image/homeflag.png",
            "resource/base/image/idol.png",
            "resource/base/image/shopping_shortcoming.png",
        ]
        for rel in removed_content_images:
            self.assertFalse((CONTENT_ROOT / rel).exists(), f"Orphan image should be removed: {rel}")

        vscode_settings = ROOT / ".vscode/settings.json"
        if vscode_settings.is_file():
            vscode = vscode_settings.read_text(encoding="utf-8")
            self.assertNotIn("/assets/resource/mfa_layout.json", vscode)
            self.assertIn("/extensions/hif/first-run/resource/mfa_layout.json", vscode)

    def test_mid_events_pipeline_invariants_safe_scenes_and_new_templates(self):
        entry_next = self.hif["ProduceHIF__ProduceEntryHIF"]["next"]
        r1_next = self.hif["ProduceHIF__ProduceHIFRound1Transition"]["next"]
        entry_bare = [edge.split("]", 1)[-1] for edge in entry_next]
        r1_bare = [edge.split("]", 1)[-1] for edge in r1_next]

        # 1) 新增/收紧的 [JumpBack] 节点在入口均带 [JumpBack] 且为无 next 纯叶子；本战1过渡链保留中场/过场可达项
        new_jumpback_nodes = (
            "ProduceHIF__ProduceHIFStaminaFullPopup",
            "ProduceHIF__ProduceHIFSupportOKFlag",
            "ProduceHIF__ProduceHIFRevertConfirmFlag",
            "ProduceHIF__ProduceHIFMidOverlayTap",
        )
        r1_jumpback_nodes = (
            "ProduceHIF__ProduceHIFStaminaFullPopup",
            "ProduceHIF__ProduceHIFSupportOKFlag",
            "ProduceHIF__ProduceHIFMidOverlayTap",
        )
        for node_name in new_jumpback_nodes:
            self.assertIn(f"[JumpBack]{node_name}", entry_next, node_name)
            self.assertNotIn("next", self.hif[node_name], f"[JumpBack] 节点不得含 next: {node_name}")
        for node_name in r1_jumpback_nodes:
            self.assertIn(f"[JumpBack]{node_name}", r1_next, node_name)

        # 2) MidOverlayTap 必须排在所有交互节点与 RevertConfirmFlag 之后、ProduceHIFButton 之前
        interactive_before_overlay = (
            "ProduceHIF__ProduceHIFCardsFlag",
            "ProduceHIF__ProduceHIFStaminaFullPopup",
            "ProduceHIF__ProduceHIFSupportOKFlag",
            "ProduceHIF__ProduceHIFCardDeleteFlag",
            "ProduceHIF__ProduceHIFCardCopyFlag",
            "ProduceHIF__ProduceHIFCardStrengthenFlag",
            "ProduceHIF__ProduceHIFCardCustomFlag",
            "ProduceHIF__ProduceHIFConsultShopFlag",
            "ProduceHIF__ProduceHIFRevertConfirmFlag",
            "ProduceHIF__ProduceHIFCardSwapFlag",
            "ProduceHIF__ProduceHIFDrinkFlag",
            "ProduceHIF__ProduceHIFSupplyCardFlag",
            "ProduceHIF__ProduceHIFCardGetFlag",
            "ProduceHIF__ProduceHIFExchangeFlag",
            "ProduceHIF__ProduceHIFOptionFlag",
            "ProduceHIF__ProduceHIFGenericOptionsFlag",
            "ProduceHIF__ProduceHIFLessonFlag",
            "ProduceHIF__ProduceHIFTrainFlag",
            "ProduceHIF__ProduceHIFSPRewardFlag",
            "ProduceHIF__ProduceHIFRestFlag",
            "ProduceHIF__ProduceHIFConsultFlag",
            "ProduceHIF__ProduceHIFEndFlag",
            "ProduceHIF__ProduceHIFFinalRatingFlag",
            "ProduceHIF__ProduceHIFEndFinalRatingFlag",
        )
        for chain_name, bare in (("ProduceEntryHIF", entry_bare), ("ProduceHIFRound1Transition", r1_bare)):
            overlay_idx = bare.index("ProduceHIF__ProduceHIFMidOverlayTap")
            button_idx = bare.index("ProduceHIF__ProduceHIFButton")
            self.assertLess(overlay_idx, button_idx, chain_name)
            for node_name in interactive_before_overlay:
                if node_name in bare:
                    self.assertLess(bare.index(node_name), overlay_idx, f"{chain_name}: {node_name} 须在 MidOverlayTap 之前")

            # CardGetFlag 在 DrinkFlag 与 SupplyCardFlag 之后；GenericOptionsFlag 在 OptionFlag 之后（入口全链）
            if "ProduceHIF__ProduceHIFCardGetFlag" in bare:
                self.assertLess(
                    bare.index("ProduceHIF__ProduceHIFDrinkFlag"),
                    bare.index("ProduceHIF__ProduceHIFCardGetFlag"),
                    chain_name,
                )
                self.assertLess(
                    bare.index("ProduceHIF__ProduceHIFSupplyCardFlag"),
                    bare.index("ProduceHIF__ProduceHIFCardGetFlag"),
                    chain_name,
                )
            if "ProduceHIF__ProduceHIFGenericOptionsFlag" in bare:
                self.assertLess(
                    bare.index("ProduceHIF__ProduceHIFOptionFlag"),
                    bare.index("ProduceHIF__ProduceHIFGenericOptionsFlag"),
                    chain_name,
                )

            # EndFlag 位于所有保留的商店节点（CardCustomFlag / ConsultShopFlag / ConsultFlag）之后
            end_idx = bare.index("ProduceHIF__ProduceHIFEndFlag")
            for shop_node in (
                "ProduceHIF__ProduceHIFCardCustomFlag",
                "ProduceHIF__ProduceHIFConsultShopFlag",
                "ProduceHIF__ProduceHIFConsultFlag",
            ):
                if shop_node in bare:
                    self.assertLess(bare.index(shop_node), end_idx, f"{chain_name}: {shop_node} 须在 EndFlag 之前")

        # 3) CardSwapFlag 与 EndFlag 均具备 And 双条件锚点
        swap_rec = self.hif["ProduceHIF__ProduceHIFCardSwapFlag"]["recognition"]
        self.assertEqual(swap_rec["type"], "And")
        self.assertEqual(len(swap_rec["param"]["all_of"]), 2)
        self.assertEqual(swap_rec["param"]["box_index"], 0)
        self.assertEqual(swap_rec["param"]["all_of"][0]["expected"], "次[へヘ入]")
        swap_anchors = {item["expected"] for item in swap_rec["param"]["all_of"][1]["any_of"]}
        self.assertEqual(swap_anchors, {"再抽選", "カード除去"})

        end_rec = self.hif["ProduceHIF__ProduceHIFEndFlag"]["recognition"]
        self.assertEqual(end_rec["type"], "And")
        self.assertEqual(len(end_rec["param"]["all_of"]), 2)
        self.assertEqual(end_rec["param"]["box_index"], 0)
        self.assertEqual(end_rec["param"]["all_of"][0]["expected"], "終了|X終")
        end_anchors = {item["expected"] for item in end_rec["param"]["all_of"][1]["any_of"]}
        self.assertEqual(end_anchors, {"インターバル|相談", "P[ポボ]イントで利用"})

        # 4) _HIF_SAFE_SCENES 全量对应 HIF.json 有效节点，且绝不含 ProduceHIFButton / Click_1
        safe_scenes = COMMON._HIF_SAFE_SCENES
        self.assertGreaterEqual(len(safe_scenes), 33)
        for suffix in safe_scenes:
            full_name = suffix if suffix.startswith("ProduceHIF__") else f"ProduceHIF__{suffix}"
            self.assertIn(full_name, self.hif, f"_HIF_SAFE_SCENES 包含不存在节点: {full_name}")
        for forbidden in ("ProduceHIFButton", "ProduceHIF__ProduceHIFButton", "Click_1", "ProduceHIF__Click_1"):
            self.assertNotIn(forbidden, safe_scenes)
        for added_safe in (
            "ProduceHIFSupportOKFlag",
            "ProduceHIFStaminaFullPopup",
            "ProduceHIFRevertConfirmFlag",
            "ProduceHIFCardStrengthenFlag",
            "ProduceHIFCardGetFlag",
            "ProduceHIFGenericOptionsFlag",
            "ProduceHIFMidOverlayTap",
            "ProduceHIFCloseCardDetail",
        ):
            self.assertIn(added_safe, safe_scenes)

        # 5) 11 张新模板文件全部存在且可正常解码
        new_templates = (
            "resource/base/image/produce/strengthen_icon.png",
            "resource/base/image/produce/strengthen.png",
            "resource/base/image/produce/strengthen_paid_confirm.png",
            "resource/base/image/produce/cards_get.png",
            "resource/base/image/produce/delete.png",
            "resource/base/image/produce/choose_null.png",
            "resource/base/image/produce/choose_Vo.png",
            "resource/base/image/produce/choose_Da.png",
            "resource/base/image/produce/choose_Vi.png",
            "resource/base/image/produce/choose.png",
            "resource/base/image/produce/NIA/go_out.png",
        )
        self.assertEqual(len(new_templates), 11)
        for rel in new_templates:
            tpl_path = CONTENT_ROOT / rel
            self.assertTrue(tpl_path.is_file(), f"缺少新增模板文件: {rel}")
            decoded = cv2.imdecode(np.frombuffer(tpl_path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertIsNotNone(decoded, f"模板图像损坏无法解码: {rel}")
            self.assertGreater(decoded.shape[0], 0, rel)
            self.assertGreater(decoded.shape[1], 0, rel)

    def test_final_rating_nodes_sharing_next_with_click_1_require_stable_n_1(self):
        """凡与 Click_1 处于同一 next 列表的最终评价节点必须显式配置 stable_n == 1，杜绝首帧被抢点。"""
        rating_nodes = set()
        for node_name, node in self.hif.items():
            if not isinstance(node, dict):
                continue
            rec = node.get("recognition")
            rec_name = rec.get("param", {}).get("custom_recognition") if isinstance(rec, dict) else node.get("custom_recognition")
            if rec_name == "ProduceHIF__ProduceHIFFinalRatingFlagAuto":
                rating_nodes.add(node_name)

        self.assertGreaterEqual(
            rating_nodes,
            {
                "ProduceHIF__ProduceHIFFinalRatingFlag",
                "ProduceHIF__ProduceHIFEndFinalRatingFlag",
                "ProduceHIF__ProduceHIFDefeatFinalRatingFlag",
            },
        )

        checked_parents = set()
        for parent_name, parent in self.hif.items():
            if not isinstance(parent, dict):
                continue
            bare_next = [edge.split("]", 1)[-1] for edge in (parent.get("next") or []) if isinstance(edge, str)]
            if "ProduceHIF__Click_1" not in bare_next:
                continue
            for target_name in bare_next:
                if target_name not in rating_nodes:
                    continue
                checked_parents.add(parent_name)
                target = self.hif[target_name]
                rec = target.get("recognition")
                raw_param = (
                    (rec.get("param") or {}).get("custom_recognition_param")
                    if isinstance(rec, dict)
                    else target.get("custom_recognition_param")
                )
                if isinstance(raw_param, str):
                    raw_param = json.loads(raw_param)
                self.assertIsInstance(raw_param, dict, f"{parent_name} -> {target_name} 缺少 custom_recognition_param")
                stable_n = raw_param.get("stable_n")
                self.assertIs(type(stable_n), int, f"{parent_name} -> {target_name} stable_n 必须为整数")
                self.assertEqual(stable_n, 1, f"{parent_name} -> {target_name} 与 Click_1 同层，必须显式 stable_n == 1")
                freezes = target.get("pre_wait_freezes")
                self.assertIsInstance(freezes, dict, f"{target_name} 必须配置 pre_wait_freezes 防动画未定帧")
                self.assertGreaterEqual(freezes.get("time", 0), 400, target_name)

        self.assertGreaterEqual(
            checked_parents,
            {
                "ProduceHIF__ProduceEntryHIF",
                "ProduceHIF__ProduceHIFFinalVictory",
                "ProduceHIF__ProduceEnd",
                "ProduceHIF__ProduceHIFDefeatEnd",
                "ProduceHIF__ProduceHIFDefeatStop",
                "ProduceHIF__ProduceHIFFinalDefeat",
                "ProduceHIF__ProduceHIFFailedEnd",
                "ProduceHIF__ProduceHIFFailedStop",
                "ProduceHIF__ProduceHIFRound1Transition",
            },
        )
        # ProduceEntryHIF 末尾补回 Click_1 后，ProduceHIFFinalRatingFlag 必须显式 stable_n == 1 + pre_wait_freezes >= 400
        entry_rating = self.hif["ProduceHIF__ProduceHIFFinalRatingFlag"]
        self.assertEqual(entry_rating["recognition"]["param"]["custom_recognition_param"], {"stable_n": 1})
        self.assertIsInstance(entry_rating.get("pre_wait_freezes"), dict)
        self.assertGreaterEqual(entry_rating["pre_wait_freezes"].get("time", 0), 400)


if __name__ == "__main__":
    unittest.main()
