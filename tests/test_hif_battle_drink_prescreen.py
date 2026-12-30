"""HIF 本战用饮零点击 4 槽预筛、weak 槽瓶身补强、青汁 OCR 兜底与 _drink_absent_names 安全红线回归测试。"""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np

from test_hif_behavior import COMMON, PRODUCE, hif_patch


class _FakeCv2:
    INTER_CUBIC = 2

    @staticmethod
    def resize(image, dsize, interpolation=None):
        w, h = dsize
        return np.zeros((h, w, 3), dtype=np.uint8)


def _make_bar_image(slot_colors: dict[int, tuple[int, int, int]]) -> np.ndarray:
    """生成带各槽颜色编码的 720×1280 饮料栏 BGR 截图，用于区分传入预筛函数的槽裁片。"""
    image = np.zeros((1280, 720, 3), dtype=np.uint8)
    for slot_x, bgr in slot_colors.items():
        image[1165:1235, slot_x : slot_x + 70] = bgr
    return image


def _build_battle_drink_harness(slot_rings, cups, bar_image, *, aojiru_ocr=None):
    action = PRODUCE.ProduceHIF__ProduceCardsAuto()
    action._drink_catalog_by_key = {
        COMMON._hif_drink_name_key(name): name
        for name in ("烏龍茶", "ほうじ茶", "ほっと緑茶", "初星スーパーソーダ", "初星スペシャル青汁", "ジンジャーエール")
    }
    action._drink_imported_names = list(action._drink_catalog_by_key.values())
    action._drink_disabled_names = set()
    action._drinks_unavailable = False
    action._drink_first_battle_policy = {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1}
    action.hif_battle_number = 2
    action._wait_for_drink_list_stable = lambda *_a, **_k: True
    action._wait_for_battle_drink_return = lambda _c: True

    state = {"image": bar_image, "rings": slot_rings, "cups": cups}

    def recognize(node, image, pipeline_override=None):
        if node == "ProduceHIF__ProduceCheckDrinkButton":
            rings = [NS(box=[x, 1165, 70, 70], score=s) for x, s in state["rings"]]
            hits = [r for r in rings if r.score >= 0.8]
            return NS(hit=bool(hits), all_results=rings, filtered_results=hits)
        if node == "ProduceHIF__ProduceDrinkEmptySlot":
            cup_hits = [NS(box=[x + 19, 1178, 33, 43], score=0.75) for x in state["cups"]]
            return NS(hit=bool(cup_hits), all_results=cup_hits, filtered_results=cup_hits)
        if node == "ProduceHIF__ProduceRecognitionScore" and aojiru_ocr is not None:
            return aojiru_ocr(image, pipeline_override)
        return NS(hit=False, filtered_results=[], all_results=[])

    controller = NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: state["image"])))
    context = NS(tasker=NS(controller=controller, stopping=False), run_recognition=recognize)
    return action, context, state


class BattleDrinkPrescreenTest(unittest.TestCase):
    def test_prescreen_skips_non_target_and_opens_target_for_detail_verification(self):
        # 3 瓶：[烏龍茶(slot0), 初星スーパーソーダ(slot1), ほうじ茶(slot2)]
        bar_before = _make_bar_image({27: (10, 20, 30), 111: (40, 50, 60), 197: (70, 80, 90)})
        bar_after = _make_bar_image({27: (10, 20, 30), 111: (70, 80, 90)})
        action, context, state = _build_battle_drink_harness(
            [(27, 0.92), (111, 0.94), (197, 0.91)], (282,), bar_before,
        )

        def classify(crop, *, target_names, templates=None, rarity_hint=None):
            marker = int(crop[0, 0, 0])
            if marker == 10:
                return {"matched_name": "烏龍茶", "score": 0.95, "margin": 0.28, "can_skip": True,
                        "is_aojiru_candidate": False, "reason": "non_target_high_conf"}
            if marker == 40:
                return {"matched_name": "初星スーパーソーダ", "score": 0.93, "margin": 0.25, "can_skip": False,
                        "is_aojiru_candidate": False, "reason": "target_match"}
            return {"matched_name": "ほうじ茶", "score": 0.91, "margin": 0.22, "can_skip": True,
                    "is_aojiru_candidate": False, "reason": "non_target_high_conf"}

        action._drink_vision = NS(load_drink_templates=lambda *_a: {"ok": True}, classify_battle_slot_drink=classify)
        opened, used = [], []
        action._open_drink_detail = lambda _c, pos, _l: opened.append(pos) or True
        action._read_battle_drink_identity = lambda _c: ("初星スーパーソーダ", "初星スーパーソーダ")
        action._close_drink_detail = lambda _c: True

        def use_drink(_c):
            used.append("初星スーパーソーダ")
            state["rings"] = [(27, 0.92), (111, 0.91)]
            state["cups"] = (197, 282)
            state["image"] = bar_after
            return True

        action._use_drink = use_drink
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertTrue(action._consume_battle_drinks(context, ["初星スーパーソーダ"], "test", max_uses=1))
        # 仅打开了第 2 瓶（slot1），第 1 瓶与第 3 瓶零点击跳过
        self.assertEqual(opened, [(146, 1200)])
        self.assertEqual(used, ["初星スーパーソーダ"])

    def test_defense_in_depth_never_skips_when_matched_name_in_wanted(self):
        bar = _make_bar_image({27: (10, 20, 30)})
        action, context, _ = _build_battle_drink_harness([(27, 0.92)], (111, 197, 282), bar)
        # 即使 classify 误标 can_skip=True 但 matched_name 在目标集合内，仍必须打开详情核验
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {},
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "ほっと緑茶", "score": 0.90, "margin": 0.05, "can_skip": True,
                "is_aojiru_candidate": False, "reason": "buggy_skip",
            },
        )
        with hif_patch("cv2", _FakeCv2):
            verdict = action._prescreen_battle_drink_slot(context, bar, [27, 1165, 70, 70], {"ほっと緑茶"})
        self.assertFalse(verdict["can_skip"])

    def test_hard_safety_redline_visual_skip_forbids_drink_absent_names_write(self):
        # 场景 A：任一槽被视觉预筛跳过 -> 严禁写入 _drink_absent_names！
        bar = _make_bar_image({27: (10, 20, 30), 111: (40, 50, 60)})
        action, context, _ = _build_battle_drink_harness([(27, 0.92), (111, 0.91)], (197, 282), bar)

        def classify(crop, *, target_names, templates=None, rarity_hint=None):
            if int(crop[0, 0, 0]) == 10:
                return {"matched_name": "ほうじ茶", "score": 0.91, "margin": 0.12, "can_skip": True,
                        "is_aojiru_candidate": False, "reason": "non_target"}
            return {"matched_name": None, "score": 0.55, "margin": 0.02, "can_skip": False,
                    "is_aojiru_candidate": False, "reason": "uncertain"}

        action._drink_vision = NS(load_drink_templates=lambda *_a: {}, classify_battle_slot_drink=classify)
        opened = []
        action._open_drink_detail = lambda _c, pos, _l: opened.append(pos) or True
        action._read_battle_drink_identity = lambda _c: ("烏龍茶", "烏龍茶")
        action._close_drink_detail = lambda _c: True
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertFalse(
                action._consume_battle_drinks(context, ["ほっと緑茶"], "combo", max_uses=1, remember_absent=True)
            )
        self.assertEqual(opened, [(146, 1200)])
        self.assertEqual(action._drink_absent_names, set())

        # 场景 B 对照：没有任何槽位被视觉跳过，全栏经详情 OCR 确认缺失 -> 允许写入 _drink_absent_names
        action2, context2, _ = _build_battle_drink_harness([(27, 0.92), (111, 0.91)], (197, 282), bar)
        action2._drink_vision = NS(
            load_drink_templates=lambda *_a: {},
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": None, "score": 0.60, "margin": 0.01, "can_skip": False,
                "is_aojiru_candidate": False, "reason": "collision_pair",
            },
        )
        opened2 = []
        action2._open_drink_detail = lambda _c, pos, _l: opened2.append(pos) or True
        action2._read_battle_drink_identity = lambda _c: ("ほうじ茶", "ほうじ茶")
        action2._close_drink_detail = lambda _c: True
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertFalse(
                action2._consume_battle_drinks(context2, ["ほっと緑茶"], "combo", max_uses=1, remember_absent=True)
            )
        self.assertEqual(opened2, [(62, 1200), (146, 1200)])
        self.assertEqual(action2._drink_absent_names, {"ほっと緑茶"})

    def test_weak_slot_body_confirmation_upgrades_pale_ring_and_rejects_low_score(self):
        # 浅色圆环 slot0 分数 0.72（weak 区间且无空杯），slot1 分数 0.92，slot2/3 空杯
        bar = _make_bar_image({27: (15, 25, 35), 111: (45, 55, 65)})
        action, context, _ = _build_battle_drink_harness([(27, 0.72), (111, 0.92)], (197, 282), bar)

        # 1) 高置信瓶身命中 -> weak 槽升级为 drink，返回 2 瓶框
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {},
            _slot_crop_has_drink=lambda *_a, **_k: True,
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "ジンジャーエール", "score": 0.88, "margin": 0.20, "can_skip": True,
                "is_aojiru_candidate": False, "reason": "bottle_match",
            },
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            boxes = action._battle_drink_boxes(context, bar)
        self.assertEqual([b[0] for b in boxes], [27, 111])

        # 2) 低分弱猜测 -> 保持 weak（不误升格为 drink）
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {},
            _slot_crop_has_drink=lambda *_a, **_k: True,
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "ジンジャーエール", "score": 0.40, "margin": 0.01, "can_skip": False,
                "is_aojiru_candidate": False, "reason": "low_score",
            },
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertIsNone(action._battle_drink_boxes(context, bar))

        # 2b) P0 #8：已移除死常量 0.65，低分 (<0.80) 或低分差 (<0.05) 均拒绝升格
        self.assertFalse(hasattr(PRODUCE.ProduceHIF__ProduceCardsAuto, "DRINK_SLOT_WEAK_BODY_SCORE"))
        for score, margin in ((0.78, 0.25), (0.85, 0.02), (0.80, 0.049)):
            action._drink_vision = NS(
                load_drink_templates=lambda *_a: {},
                _slot_crop_has_drink=lambda *_a, **_k: True,
                classify_battle_slot_drink=lambda *_a, s=score, m=margin, **_k: {
                    "matched_name": "ジンジャーエール", "score": s, "margin": m, "can_skip": False,
                    "is_aojiru_candidate": False, "reason": "weak_border",
                },
            )
            with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
                self.assertIsNone(action._battle_drink_boxes(context, bar), (score, margin))

        # 2c) 达到边界 score=0.80 且 margin=0.05 时允许升格
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {},
            _slot_crop_has_drink=lambda *_a, **_k: True,
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "ジンジャーエール", "score": 0.80, "margin": 0.05, "can_skip": False,
                "is_aojiru_candidate": False, "reason": "boundary_ok",
            },
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            boxes_ok = action._battle_drink_boxes(context, bar)
        self.assertEqual([b[0] for b in boxes_ok], [27, 111])

        # 3) cv2 is None 时保持 weak 优雅降级
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", None):
            self.assertIsNone(action._battle_drink_boxes(context, bar))

    def test_aojiru_local_ocr_fallback_skips_when_unwanted_and_opens_when_wanted(self):
        bar = _make_bar_image({27: (5, 10, 5)})
        ocr_calls = []

        def fake_aojiru_ocr(tile, pipeline_override):
            ocr_calls.append((tile.shape, pipeline_override["ProduceHIF__ProduceRecognitionScore"]["roi"]))
            return NS(hit=True, filtered_results=[NS(text="青汁", score=0.96)])

        action, context, _ = _build_battle_drink_harness(
            [(27, 0.72)], (111, 197, 282), bar, aojiru_ocr=fake_aojiru_ocr,
        )
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {},
            _slot_crop_has_drink=lambda *_a, **_k: True,
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": None, "score": 0.45, "margin": 0.0, "can_skip": False,
                "is_aojiru_candidate": True, "reason": "dark_can",
            },
        )
        # weak 槽通过青汁局部 OCR 确认升格为 drink
        with hif_patch("cv2", _FakeCv2):
            boxes = action._battle_drink_boxes(context, bar)
        self.assertEqual([b[0] for b in boxes], [27])
        self.assertEqual(ocr_calls[-1], ((126, 126, 3), [38, 43, 49, 47]))

        # 青汁非目标 -> can_skip=True（且 remember_absent 不写入）
        with hif_patch("cv2", _FakeCv2):
            verdict_skip = action._prescreen_battle_drink_slot(context, bar, [27, 1165, 70, 70], {"烏龍茶"})
            verdict_open = action._prescreen_battle_drink_slot(context, bar, [27, 1165, 70, 70], {"初星スペシャル青汁"})
        self.assertEqual(verdict_skip["matched_name"], "初星スペシャル青汁")
        self.assertTrue(verdict_skip["can_skip"])
        self.assertFalse(verdict_open["can_skip"])

        # 即使 classify 返回低置信 top-1 matched_name 且 can_skip=False、is_aojiru_candidate=True，仍应触发青汁 OCR 兜底
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {"ok": True},
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "烏龍茶", "score": 0.45, "margin": 0.0, "can_skip": False,
                "is_aojiru_candidate": True, "reason": "dark_can_low_top1",
            },
        )
        with hif_patch("cv2", _FakeCv2):
            verdict_top1_aojiru = action._prescreen_battle_drink_slot(context, bar, [27, 1165, 70, 70], {"烏龍茶"})
        self.assertEqual(verdict_top1_aojiru["matched_name"], "初星スペシャル青汁")
        self.assertTrue(verdict_top1_aojiru["can_skip"])

        # 低分 (< 0.9) 不采信青汁 OCR
        low_action, low_ctx, _ = _build_battle_drink_harness(
            [(27, 0.92)], (111, 197, 282), bar,
            aojiru_ocr=lambda _t, _p: NS(hit=True, filtered_results=[NS(text="青汁", score=0.82)]),
        )
        low_action._drink_vision = action._drink_vision
        with hif_patch("cv2", _FakeCv2):
            verdict_low = low_action._prescreen_battle_drink_slot(low_ctx, bar, [27, 1165, 70, 70], {"烏龍茶"})
        self.assertFalse(verdict_low["can_skip"])

    def test_cv2_none_fallback_and_stopping_during_pre_delay(self):
        bar = _make_bar_image({27: (10, 20, 30)})
        action, context, _ = _build_battle_drink_harness([(27, 0.92)], (111, 197, 282), bar)
        opened = []
        action._open_drink_detail = lambda _c, pos, _l: opened.append(pos) or True
        action._read_battle_drink_identity = lambda _c: ("烏龍茶", "烏龍茶")
        action._close_drink_detail = lambda _c: True

        # cv2=None 时纯详情 OCR 降级路径正常走完并允许记入 _drink_absent_names
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", None):
            self.assertFalse(
                action._consume_battle_drinks(context, ["初星スーパーソーダ"], "combo", max_uses=1, remember_absent=True)
            )
        self.assertEqual(opened, [(62, 1200)])
        self.assertEqual(action._drink_absent_names, {"初星スーパーソーダ"})

        # 在 DRINK_ACTION_PRE_DELAY 睡眠期间收到 stopping 信号应立即中止且不点开任何瓶子
        action2, context2, _ = _build_battle_drink_harness([(27, 0.92)], (111, 197, 282), bar)
        action2._open_drink_detail = lambda *_a: self.fail("stopping 后不应点开饮料")
        ticks = {"n": 0}

        def stop_on_second_sleep(_sec):
            ticks["n"] += 1
            if ticks["n"] >= 2:
                context2.tasker.stopping = True

        with patch.object(COMMON.time, "sleep", side_effect=stop_on_second_sleep):
            self.assertFalse(action2._consume_battle_drinks(context2, ["烏龍茶"], "test"))
        self.assertLessEqual(ticks["n"], 3)

    def test_load_templates_prefers_no_arg_call_and_prescreen_handles_none_scores(self):
        bar = _make_bar_image({27: (10, 20, 30)})
        action, context, _ = _build_battle_drink_harness([(27, 0.92)], (111, 197, 282), bar)
        load_calls = []

        def load_default_ok(*args):
            load_calls.append(args)
            return {"烏龍茶": {"ok": True}}

        action._drink_vision = NS(
            load_drink_templates=load_default_ok,
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "烏龍茶", "score": None, "margin": None, "can_skip": True,
                "is_aojiru_candidate": False, "reason": "none_scores",
            },
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertFalse(action._consume_battle_drinks(context, ["初星スーパーソーダ"], "test", max_uses=1))
        # 优先无参调用 load_drink_templates()，不主动拼末级图标目录
        self.assertEqual(load_calls, [()])

        # 无参返回空时才回退传入 _drink_icon_root()
        action2, _, _ = _build_battle_drink_harness([(27, 0.92)], (111, 197, 282), bar)
        fallback_calls = []

        def load_fallback(*args):
            fallback_calls.append(args)
            return {} if not args else {"烏龍茶": {"ok": True}}

        action2._drink_vision = NS(load_drink_templates=load_fallback)
        action2._drink_icon_root = staticmethod(lambda: "fallback_icons")
        self.assertEqual(action2._get_drink_vision_templates(), {"烏龍茶": {"ok": True}})
        self.assertEqual(fallback_calls, [(), ("fallback_icons",)])

    def test_real_drink_vision_and_common_primitives_integration(self):
        """端到端联调真实 extensions.hif.drink_vision（28 瓶真图库）与真实 common.wait_running/click_running。"""
        import cv2 as real_cv2
        from extensions.hif import drink_vision as real_dv

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        templates = action._get_drink_vision_templates()
        self.assertIsNotNone(templates)
        self.assertEqual(len(templates), 28)

        # 用真图构造 720x1280 战斗饮料栏：slot 0 放 ほうじ茶（碰撞对样本）、slot 1 放 ジンジャーエール
        bar = np.zeros((1280, 720, 3), dtype=np.uint8)
        for slot_x, name in ((27, "ほうじ茶"), (111, "ジンジャーエール")):
            icon = real_cv2.imread(templates[name]["path"])
            self.assertIsNotNone(icon)
            inner = real_cv2.resize(icon, (96, 96))[12:84, 12:84]
            bar[1168:1232, slot_x + 3:slot_x + 67] = real_cv2.resize(inner, (64, 64))

        context = NS(tasker=NS(stopping=False, controller=NS()))
        with hif_patch("cv2", real_cv2):
            # 1) 目标为碰撞对另一半 ほっと緑茶：ほうじ茶 严禁跳过详情
            v_collision = action._prescreen_battle_drink_slot(context, bar, [27, 1165, 70, 70], {"ほっと緑茶"})
            self.assertEqual(v_collision["matched_name"], "ほうじ茶")
            self.assertFalse(v_collision["can_skip"])
            self.assertEqual(v_collision["reason"], "collision_pair_with_target:ほっと緑茶")

            # 2) 目标为目录内无关高区分饮料：ジンジャーエール 可高置信跳过详情
            v_skip = action._prescreen_battle_drink_slot(context, bar, [111, 1165, 70, 70], {"センブリソーダ"})
            self.assertEqual(v_skip["matched_name"], "ジンジャーエール")
            self.assertTrue(v_skip["can_skip"])

            # 2b) 目标不在图库模板中：安全拒绝跳过
            v_unknown = action._prescreen_battle_drink_slot(context, bar, [111, 1165, 70, 70], {"未知の目標ドリンク"})
            self.assertFalse(v_unknown["can_skip"])
            self.assertTrue(v_unknown["reason"].startswith("unknown_target_template"))

            # 3) 目标就是自己：永不跳过
            v_target = action._prescreen_battle_drink_slot(context, bar, [111, 1165, 70, 70], {"ジンジャーエール"})
            self.assertFalse(v_target["can_skip"])

        # 4) 验证 battle_recognition 直接委托真实 common.click_running / wait_running（含坐标缩放与停止拦截）
        clicks = []
        ctrl = NS(post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)))
        ctx = NS(tasker=NS(stopping=False, controller=ctrl))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._click_running(ctx, 100, 200, delay=0.2, source_size=(1080, 1920)))
            self.assertEqual(clicks, [(150, 300)])
            ctx.tasker.stopping = True
            self.assertFalse(action._click_running(ctx, 100, 200, delay=0.2))
            self.assertEqual(len(clicks), 1)
        self.assertIs(action._drink_vision_module(), real_dv)

    def test_ring_rarity_wiring_separates_cross_rarity_pair_and_preserves_absent_redline(self):
        """P1：接通 detect_battle_ring_rarity -> rarity_hint 释放跨稀有度免点跳过，且严守 _drink_absent_names 红线。"""
        import cv2 as real_cv2

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        templates = action._get_drink_vision_templates()
        bar = np.zeros((1280, 720, 3), dtype=np.uint8)
        icon = real_cv2.imread(templates["ほうじ茶"]["path"])  # R 级
        self.assertIsNotNone(icon)
        inner = real_cv2.resize(icon, (96, 96))[12:84, 12:84]
        bar[1168:1232, 30:94] = real_cv2.resize(inner, (64, 64))

        def recognize(node, image, pipeline_override=None):
            if node == "ProduceHIF__ProduceCheckDrinkButton":
                hit = NS(box=[27, 1165, 70, 70], score=0.92)
                return NS(hit=True, all_results=[hit], filtered_results=[hit])
            if node == "ProduceHIF__ProduceDrinkEmptySlot":
                cups = [NS(box=[x + 19, 1178, 33, 43], score=0.75) for x in (111, 197, 282)]
                return NS(hit=True, all_results=cups, filtered_results=cups)
            if node == "ProduceHIF__ProduceIdentityMatch":
                tpl = (pipeline_override or {}).get(node, {}).get("template")
                score_map = {
                    "produce/drink_1.png": 0.92,  # R
                    "produce/drink_2.png": 0.72,  # SR
                    "produce/drink_3.png": 0.65,  # SSR
                }
                score = score_map.get(tpl, 0.0)
                hit = NS(box=[27, 1165, 70, 70], score=score)
                return NS(hit=score >= 0.5, all_results=[hit], filtered_results=[hit])
            return NS(hit=False, all_results=[], filtered_results=[])

        action._drink_catalog_by_key = {COMMON._hif_drink_name_key(n): n for n in ("ほうじ茶", "ほっと緑茶")}
        action._drink_imported_names = ["ほうじ茶", "ほっと緑茶"]
        action._drink_disabled_names = set()
        action._drinks_unavailable = False
        action._drink_first_battle_policy = {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1}
        action.hif_battle_number = 2
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._open_drink_detail = lambda *_a: self.fail("R级圆环分桶应零点击跳过非R目标 ほっと緑茶(SR)")

        controller = NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bar)))
        ctx = NS(tasker=NS(controller=controller, stopping=False), run_recognition=recognize)
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", real_cv2):
            # 目标为 SR 级 ほっと緑茶（与 ほうじ茶 属跨稀有度碰撞对）：通过 R 圆环分桶零点击跳过
            self.assertFalse(
                action._consume_battle_drinks(ctx, ["ほっと緑茶"], "rarity_test", max_uses=1, remember_absent=True)
            )
        # 绝对红线：经视觉预筛跳过后，严禁写入 _drink_absent_names！
        self.assertEqual(action._drink_absent_names, set())

    def test_read_juice_label_delegates_to_drink_vision_and_validates_actions(self):
        """P1：battle_drink._read_juice_label 统一复用 drink_vision.read_juice_label_crop 并校验 actions。"""
        import cv2 as real_cv2
        from extensions.hif import drink_vision as real_dv

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        crop = np.full((64, 64, 3), 30, dtype=np.uint8)
        ctx = NS(run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[NS(text="青汁", score=0.96)]))
        bad_catalog = [{"id": 19, "name": "初星スペシャル青汁", "actions": "otherAction"}]
        with hif_patch("cv2", real_cv2), patch.object(real_dv, "_load_catalog_drinks", return_value=bad_catalog):
            self.assertIsNone(action._read_juice_label(ctx, crop))

    def test_empty_drink_bar_skips_ring_rarity_detection_and_still_records_absent(self):
        bar = _make_bar_image({})
        action, context, _ = _build_battle_drink_harness([], (27, 111, 197, 282), bar)
        action._drink_vision = NS(load_drink_templates=lambda *_a: {"ok": True}, classify_battle_slot_drink=lambda *_a, **_k: {})
        identity_calls = []
        orig_rec = context.run_recognition

        def wrapped_rec(node, image, pipeline_override=None):
            if node == "ProduceHIF__ProduceIdentityMatch":
                identity_calls.append(pipeline_override)
            return orig_rec(node, image, pipeline_override)

        context.run_recognition = wrapped_rec
        action._detect_battle_ring_rarities = lambda *_a, **_k: self.fail("0 瓶时不应检测圆环稀有度")

        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertFalse(
                action._consume_battle_drinks(context, ["初星黒酢"], "empty_bar", max_uses=1, remember_absent=True)
            )
        self.assertEqual(identity_calls, [])
        self.assertEqual(action._drink_absent_names, {"初星黒酢"})

    def test_drink_detail_close_timeout_relaxed_for_long_draw_animations(self):
        self.assertEqual(PRODUCE.ProduceHIF__ProduceCardsAuto.DRINK_DETAIL_CLOSE_TIMEOUT, 4.0)

    def test_low_ring_score_without_empty_cup_confirms_body_before_marking_low(self):
        # BT-P0-4：圆环分 < 0.6 直接标 low（不误放空槽进瓶身直查），仅 >= 0.6 的 weak 槽才过占位门禁+瓶身直查核验
        bar = _make_bar_image({27: (15, 25, 35)})
        action_low, ctx_low, _ = _build_battle_drink_harness([(27, 0.45)], (111, 197, 282), bar)
        action_low._drink_vision = NS(
            load_drink_templates=lambda *_a: {"ok": True},
            _slot_crop_has_drink=lambda *_a, **_k: True,
            classify_battle_slot_drink=lambda *_a, **_k: self.fail("score<0.6 应直接判 low，不应调用瓶身直查"),
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertEqual(action_low._battle_drink_boxes(ctx_low, bar), [])

        action, context, _ = _build_battle_drink_harness([(27, 0.65)], (111, 197, 282), bar)
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {"ok": True},
            _slot_crop_has_drink=lambda *_a, **_k: True,
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "ジンジャーエール", "score": 0.88, "margin": 0.20, "can_skip": False,
                "is_aojiru_candidate": False, "reason": "bottle_match",
            },
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            boxes = action._battle_drink_boxes(context, bar)
        self.assertEqual([b[0] for b in boxes], [27])

        # 瓶身直查未通过高分+分差时保持 weak（返回 None，不误判空槽）
        action._drink_vision = NS(
            load_drink_templates=lambda *_a: {"ok": True},
            _slot_crop_has_drink=lambda *_a, **_k: True,
            classify_battle_slot_drink=lambda *_a, **_k: {
                "matched_name": "ジンジャーエール", "score": 0.40, "margin": 0.01, "can_skip": False,
                "is_aojiru_candidate": False, "reason": "low_score",
            },
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("cv2", _FakeCv2):
            self.assertIsNone(action._battle_drink_boxes(context, bar))


if __name__ == "__main__":
    unittest.main()
