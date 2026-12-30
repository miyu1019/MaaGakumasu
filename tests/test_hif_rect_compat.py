"""全仓纯 Python 视觉与战斗引擎 maa.define.Rect 兼容性回归测试（严格无 __len__ / 无 __bool__ 桩）。"""
from __future__ import annotations

import itertools
import pathlib
import sys
import unittest
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import extensions.hif.battle_vision as bv  # noqa: E402
import extensions.hif.drink_vision as dv  # noqa: E402
import extensions.hif.hud_vision as hv  # noqa: E402
import extensions.hif.run_history as rh  # noqa: E402
import extensions.hif.ui_vision as uv  # noqa: E402
import extensions.hif.battle_engine.gallery as be_gallery  # noqa: E402
import extensions.hif.battle_engine.perception as be_perception  # noqa: E402
import extensions.hif.battle_engine.settle as be_settle  # noqa: E402
import extensions.hif.battle_engine.state_machine as be_sm  # noqa: E402
import extensions.hif.battle_engine.transport as be_transport  # noqa: E402


class FakeMaaRect:
    """严格对齐 maafw 5.16.1 Rect：@dataclass 风格字段 + __iter__/__getitem__，无 __len__、无 __bool__、非 list/tuple。"""

    def __init__(self, x: int, y: int, w: int, h: int) -> None:
        self.x = x
        self.y = y
        self.w = w
        self.h = h

    def __iter__(self):
        return iter((self.x, self.y, self.w, self.h))

    def __getitem__(self, idx: int) -> int:
        if isinstance(idx, slice):
            raise TypeError("Rect does not support slicing")
        return (self.x, self.y, self.w, self.h)[idx]


class FakeIterOnlyRect:
    """仅实现 __iter__ 的无 __len__ 桩（覆盖回退迭代路径）。"""

    def __init__(self, *vals) -> None:
        self._vals = vals

    def __iter__(self):
        return iter(self._vals)


@dataclass
class FakeAttrOnlyRect:
    """仅暴露 .x/.y/.w/.h 的不可迭代桩。"""

    x: int
    y: int
    w: int
    h: int


def _blank_720p(fill: int | tuple[int, int, int] = 45) -> np.ndarray:
    return np.full((1280, 720, 3), fill, dtype=np.uint8)


def _paint_hand_card(
    frame: np.ndarray,
    box: tuple[int, int, int, int],
    *,
    body_bgr: tuple[int, int, int] = (110, 130, 150),
    name_bg: tuple[int, int, int] = (244, 244, 244),
    ink_bgr: tuple[int, int, int] = (32, 32, 32),
) -> None:
    bx, by, bw, bh = box
    frame[by : by + bh, bx : bx + bw] = body_bgr
    bot = min(frame.shape[0], by + bh, 1134)
    ny0, ny1 = max(0, by, bot - 28), max(0, bot - 4)
    frame[ny0:ny1, bx + 4 : min(frame.shape[1], bx + bw - 4)] = name_bg
    ix0, ix1 = bx + 16, min(frame.shape[1], bx + min(bw - 12, 112))
    for col in range(ix0, ix1, 6):
        frame[ny0 + 5 : ny1 - 5, col : min(col + 2, ix1)] = ink_bgr


class TransportRectCompatTests(unittest.TestCase):
    def test_try_handle_network_dialog_with_fake_maa_rect_and_zero_rect(self):
        # 1) 合法 FakeMaaRect：不抛 TypeError，精准点击按钮中心
        orange_frame = _blank_720p(40)
        orange_frame[945:1000, 40:660] = (50, 150, 240)
        clicks: list[tuple[int, int]] = []
        sleeps: list[float] = []

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=lambda node, _img: SimpleNamespace(
                hit=(node == "ProduceHIF__ProduceNetworkRetry"),
                box=FakeMaaRect(300, 950, 120, 50),
            ),
        )
        ctrl = SimpleNamespace(
            post_click=lambda x, y: clicks.append((x, y)) or SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=True)),
        )
        tr = be_transport.MaaBattleTransport(ctx, ctrl, sleeper=sleeps.append, retry_sleep_seconds=1.5)
        self.assertTrue(tr._try_handle_network_dialog(orange_frame))
        self.assertEqual(clicks, [(360, 975)])
        self.assertEqual(sleeps, [1.5])

        # 2) FakeMaaRect(0, 0, 0, 0)：真值陷阱被拦截，不点击 (0, 0) 并返回 False
        clicks.clear()
        sleeps.clear()
        ctx_zero = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=lambda _node, _img: SimpleNamespace(hit=True, box=FakeMaaRect(0, 0, 0, 0)),
        )
        tr_zero = be_transport.MaaBattleTransport(ctx_zero, ctrl, sleeper=sleeps.append)
        self.assertFalse(tr_zero._try_handle_network_dialog(orange_frame))
        self.assertEqual(clicks, [])
        self.assertEqual(sleeps, [])

    def test_run_ocr_fallback_accepts_fake_maa_rect_and_zero_full_frame_roi(self):
        seen_rois: list[list[int]] = []
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=lambda node, _img, pipeline_override=None: seen_rois.append(
                pipeline_override[node]["roi"]
            ) or SimpleNamespace(hit=True),
        )
        tr = be_transport.MaaBattleTransport(ctx)
        img = _blank_720p(40)
        self.assertIsNotNone(tr.run_ocr_fallback(img, FakeMaaRect(10, 20, 100, 40)))
        self.assertIsNotNone(tr.run_ocr_fallback(img, FakeMaaRect(0, 0, 0, 0)))
        self.assertIsNone(tr.run_ocr_fallback(img, itertools.count()))
        self.assertEqual(seen_rois, [[10, 20, 100, 40], [0, 0, 0, 0]])


class BattleVisionRectCompatTests(unittest.TestCase):
    def test_battle_vision_box_and_nested_rect_conf_compat(self):
        box = (18, 884, 188, 250)
        rect = FakeMaaRect(*box)
        zero = FakeMaaRect(0, 0, 0, 0)
        right_rect = FakeMaaRect(147, 884, 188, 250)

        frame = _blank_720p(50)
        _paint_hand_card(frame, box)
        _paint_hand_card(frame, (147, 884, 188, 250), body_bgr=(80, 80, 80), name_bg=(78, 78, 78), ink_bgr=(240, 240, 240))

        # _crop_bgr / crop_hash / enlarge_roi_crop
        self.assertIsNotNone(bv._crop_bgr(frame, rect))
        self.assertIsNone(bv._crop_bgr(frame, zero))
        self.assertIsNotNone(bv.crop_hash(frame, rect))
        self.assertIsNone(bv.crop_hash(frame, zero))
        self.assertIsNotNone(bv.enlarge_roi_crop(frame, FakeMaaRect(34, 68, 56, 44)))
        self.assertIsNone(bv.enlarge_roi_crop(frame, zero))

        # extra_turn_badge_state / extra_turn_blue_tight_roi / extra_turn_badge
        ex_img = _blank_720p(0)
        rx, ry, rw, rh = bv.EXTRA_TURN_ROI
        ex_img[ry : ry + rh, rx : rx + rw] = 255
        ex_img[ry + 8 : ry + 16, rx + 10 : rx + 22] = (240, 170, 40)
        ex_rect = FakeMaaRect(*bv.EXTRA_TURN_ROI)
        self.assertEqual(bv.extra_turn_badge_state(ex_img, roi=ex_rect), "present")
        self.assertIsNone(bv.extra_turn_badge_state(ex_img, roi=zero))
        self.assertIsNotNone(bv.extra_turn_blue_tight_roi(ex_img, roi=ex_rect))
        self.assertIsNone(bv.extra_turn_blue_tight_roi(ex_img, roi=zero))
        self.assertEqual(bv.extra_turn_badge(ex_img, lambda _im, r: "+2" if r == list(bv.EXTRA_TURN_ROI) else None, roi=ex_rect), 2)

        # trim_overwide_hand_box / is_detail_panel_false_card / detect_select_badge_orange / is_raised_hand_box
        self.assertEqual(bv.trim_overwide_hand_box(FakeMaaRect(18, 884, 230, 250), 0.95), [18, 884, 188, 250])
        self.assertFalse(bv.is_detail_panel_false_card(frame, rect))
        self.assertFalse(bv.is_detail_panel_false_card(frame, zero))

        raised_rect = FakeMaaRect(260, 860, 188, 248)
        sel_frame = _blank_720p(40)
        sel_frame[1116:1148, 318:390] = (40, 145, 245)
        sel_frame[1126:1138, 330:378:3] = (248, 248, 248)
        self.assertTrue(bv.detect_select_badge_orange(sel_frame, raised_rect))
        self.assertFalse(bv.detect_select_badge_orange(sel_frame, zero))
        self.assertTrue(bv.is_raised_hand_box(sel_frame, raised_rect, 884))
        self.assertFalse(bv.is_raised_hand_box(sel_frame, zero, 884))

        # same_title_panel
        tp = _blank_720p(248)
        tp[416:432, 160:250:2] = (30, 30, 30)
        self.assertTrue(bv.same_title_panel(tp, tp.copy(), roi=FakeMaaRect(120, 400, 480, 48)))
        self.assertFalse(bv.same_title_panel(tp, tp.copy(), roi=zero))

        # is_card_flashing / is_hand_flash_frame（含 (FakeMaaRect, conf) 嵌套）
        flash_img = _blank_720p(248)
        self.assertTrue(bv.is_card_flashing(flash_img, rect))
        self.assertFalse(bv.is_card_flashing(flash_img, zero))
        self.assertTrue(bv.is_hand_flash_frame(flash_img, [rect]))
        self.assertTrue(bv.is_hand_flash_frame(flash_img, [(rect, 0.95)]))
        self.assertFalse(bv.is_hand_flash_frame(flash_img, [zero, (zero, 0.95)]))

        # is_bright_playable_hand_card（含 (FakeMaaRect, conf) 嵌套邻牌框）
        self.assertTrue(
            bv.is_bright_playable_hand_card(frame, rect, neighbor_boxes=[(rect, 0.92), (right_rect, 0.95), zero])
        )
        self.assertFalse(bv.is_bright_playable_hand_card(frame, zero, neighbor_boxes=[(right_rect, 0.95)]))

        # title_strip_roi / title_inner_roi / title_glyph_unchanged / title_ncc_aligned / hand_titles_unchanged
        strip = bv.title_strip_roi(rect)
        self.assertIsNotNone(strip)
        self.assertIsNone(bv.title_strip_roi(zero))
        strip_rect = FakeMaaRect(*strip)
        self.assertIsNotNone(bv.title_inner_roi(strip_rect))
        self.assertIsNone(bv.title_inner_roi(zero))
        self.assertTrue(bv.title_glyph_unchanged(frame, frame.copy(), strip_rect))
        self.assertIsNotNone(bv.title_ncc_aligned(frame, frame.copy(), strip_rect, use_inner=False))
        self.assertTrue(bv.hand_titles_unchanged(frame, frame.copy(), [strip_rect]))
        self.assertFalse(bv.hand_titles_unchanged(frame, frame.copy(), [strip_rect, zero]))

        # detect_orange_plus_badge / detect_custom_badge / detect_temp_support_blue_plus / detect_extra_play_diamond
        self.assertIs(bv.detect_orange_plus_badge(frame, rect), False)
        self.assertIsNone(bv.detect_orange_plus_badge(frame, zero))
        self.assertEqual(bv.detect_custom_badge(frame, rect), (False, 0))
        self.assertEqual(bv.detect_custom_badge(frame, zero), (None, None))
        self.assertIs(bv.detect_temp_support_blue_plus(frame, rect), False)
        self.assertIsNone(bv.detect_temp_support_blue_plus(frame, zero))
        self.assertIs(bv.detect_extra_play_diamond(frame, rect), False)
        self.assertIsNone(bv.detect_extra_play_diamond(frame, zero))

        # _extract_hand_box / dedup_hand_boxes / infer_hand_card_count（含 (FakeMaaRect, conf) 与零框）
        self.assertEqual(bv._extract_hand_box(rect), box)
        self.assertEqual(bv._extract_hand_box((rect, 0.95)), box)
        self.assertEqual(bv._extract_hand_box(FakeIterOnlyRect(*box)), box)
        self.assertEqual(bv._extract_hand_box(FakeAttrOnlyRect(*box)), box)
        self.assertEqual(bv._extract_hand_box({"box": rect}), box)
        self.assertEqual(bv._extract_hand_box(SimpleNamespace(box=rect)), box)
        self.assertIsNone(bv._extract_hand_box(zero))
        self.assertIsNone(bv._extract_hand_box((zero, 0.95)))

        c1 = FakeMaaRect(158, 884, 188, 250)  # cx=252
        c2 = FakeMaaRect(374, 884, 188, 250)  # cx=468
        self.assertEqual(bv.dedup_hand_boxes([(c1, 0.95), zero], [c2, (zero, 0.9)]), [(158, 884, 188, 250), (374, 884, 188, 250)])
        self.assertEqual(bv.infer_hand_card_count([(c1, 0.95)], [(c2, 0.90), zero]), 2)
        self.assertEqual(bv.measure_hand_card_top_mad(frame, frame.copy(), [(rect, 0.95), zero]), 0.0)


class DrinkRunHistoryHudRectCompatTests(unittest.TestCase):
    def test_drink_vision_rect_compat(self):
        box = (157, 820, 128, 128)
        rect = FakeMaaRect(*box)
        zero = FakeMaaRect(0, 0, 0, 0)
        self.assertEqual(dv._normalize_box(rect), box)
        self.assertIsNone(dv._normalize_box(zero))

        frame = _blank_720p(245)
        slots = dv.identify_supply_drink_slots(frame, boxes=(rect, zero))
        self.assertEqual(slots[0]["reason"], "empty_slot")
        self.assertEqual(slots[1]["reason"], "invalid_box")

        btn_frame = _blank_720p(50)
        btn_frame[1145:1215, 405:605] = (56, 141, 255)
        self.assertTrue(dv.is_drink_use_button_active(btn_frame, FakeMaaRect(405, 1145, 200, 70)))
        self.assertFalse(dv.is_drink_use_button_active(btn_frame, zero))

    def test_run_history_extract_ocr_item_fields_and_combine_rank_with_rect(self):
        zero = FakeMaaRect(0, 0, 0, 0)
        text, box, conf = rh._extract_ocr_item_fields(SimpleNamespace(text="SS", box=FakeMaaRect(250, 420, 120, 140), score=0.95))
        self.assertEqual((text, box, conf), ("SS", [250.0, 420.0, 120.0, 140.0], 0.95))
        _, zero_box, _ = rh._extract_ocr_item_fields(SimpleNamespace(text="SS", box=zero, score=0.95))
        self.assertIsNone(zero_box)

        self.assertEqual(
            rh.combine_rank([
                SimpleNamespace(text="S4", box=FakeMaaRect(250, 420, 120, 140), score=0.95),
                SimpleNamespace(text="+", box=FakeMaaRect(375, 405, 50, 55), score=0.92),
            ]),
            "S4+",
        )
        self.assertIsNone(
            rh.combine_rank([
                SimpleNamespace(text="S4", box=zero, score=0.95),
                SimpleNamespace(text="+", box=zero, score=0.92),
            ])
        )

    def test_hud_vision_all_box_functions_with_rect_and_zero_rect(self):
        r1 = FakeMaaRect(16, 235, 56, 56)
        r2 = FakeMaaRect(14, 233, 56, 56)
        zero = FakeMaaRect(0, 0, 0, 0)

        # 1) compute_offset_roi
        self.assertEqual(hv.compute_offset_roi(r1, FakeMaaRect(36, 29, 100, 42)), [52, 264, 100, 42])
        self.assertIsNone(hv.compute_offset_roi(zero, (36, 29, 100, 42)))

        # 2) normalize_ocr_tokens & parse_stamina_tokens
        tokens = hv.normalize_ocr_tokens([
            SimpleNamespace(text="28", score=0.95, box=FakeMaaRect(10, 10, 20, 20)),
            SimpleNamespace(text="/35", score=0.95, box=FakeMaaRect(32, 10, 30, 20)),
        ])
        self.assertEqual(tokens[0]["box"], [10, 10, 20, 20])
        self.assertEqual(hv.parse_stamina_tokens(tokens), (28, 35))
        zero_tokens = hv.normalize_ocr_tokens([SimpleNamespace(text="28", score=0.95, box=zero)])
        self.assertIsNone(zero_tokens[0]["box"])

        # 3) box_iou / box_overlap_ratio
        self.assertAlmostEqual(hv.box_iou(r1, r1), 1.0)
        self.assertGreater(hv.box_overlap_ratio(r1, r2), 0.8)
        self.assertEqual(hv.box_iou(r1, zero), 0.0)

        # 4) resolve_pointer_candidates (candidates & buff_hits)
        ptr = hv.resolve_pointer_candidates(
            [{"definition": hv.POINTER_TEMPLATES[0], "box": r1, "score": 0.97}],
            buff_hits=[SimpleNamespace(box=r2, score=0.95)],
        )
        self.assertTrue(ptr["ambiguous"])
        self.assertEqual(ptr["reason"], "conflicts_with_buff_icon")
        ptr_zero = hv.resolve_pointer_candidates([{"definition": hv.POINTER_TEMPLATES[0], "box": zero, "score": 0.99}])
        self.assertIsNone(ptr_zero["state"])

        # 5) resolve_buff_template_groups
        conc_def = next(d for d in hv.HUD_BUFF_TEMPLATES if d["id"] == "concentration")
        accepted, amb = hv.resolve_buff_template_groups([
            {"definition": conc_def, "box": r1, "score": 0.97},
            {"definition": conc_def, "box": zero, "score": 0.99},
        ])
        self.assertFalse(amb)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["box"], [16, 235, 56, 56])

        # 6) detect_buff_sidebar_truncated / is_buff_sidebar_complete
        clean = _blank_720p(130)
        self.assertFalse(hv.detect_buff_sidebar_truncated(clean, [r1, zero], ignored_boxes=[FakeMaaRect(*hv.POINTER_SLOT_ROI)]))
        self.assertTrue(hv.is_buff_sidebar_complete(clean, [r1], ignored_boxes=[FakeMaaRect(*hv.POINTER_SLOT_ROI)]))

        # 7) read_additional_card_uses_digit
        self.assertEqual(
            hv.read_additional_card_uses_digit(clean, FakeMaaRect(16, 752, 56, 56), ocr_reader=lambda _im, _roi: "2"),
            2,
        )
        self.assertIsNone(
            hv.read_additional_card_uses_digit(clean, zero, ocr_reader=lambda _im, _roi: "2"),
        )


class BattleEngineRectCompatTests(unittest.TestCase):
    def test_gallery_perception_settle_state_machine_with_fake_maa_rect(self):
        box = (18, 884, 188, 250)
        rect = FakeMaaRect(*box)
        zero = FakeMaaRect(0, 0, 0, 0)

        # 构造带空间纹理的卡面图，保证 extract_safe_art_feature 与 _has_art_spatial_texture 通过
        frame = _blank_720p(50)
        rng = np.random.default_rng(7)
        frame[884:1134, 18:206] = rng.integers(30, 220, size=(250, 188, 3), dtype=np.uint8)
        _paint_hand_card(frame, box, body_bgr=(110, 130, 150))
        frame[920:1060, 45:165] = rng.integers(20, 230, size=(140, 120, 3), dtype=np.uint8)

        # 1) gallery.extract_safe_art_feature
        self.assertIsNotNone(be_gallery.extract_safe_art_feature(frame, rect))
        self.assertIsNone(be_gallery.extract_safe_art_feature(frame, zero))

        # 2) perception helpers & engine methods
        self.assertEqual(be_perception.compute_local_card_band_mad(frame, frame.copy(), [(rect, 0.95), zero]), 0.0)
        self.assertIsNone(be_perception.compute_local_card_band_mad(frame, frame.copy(), [zero, (zero, 0.95)]))
        self.assertTrue(be_perception._has_art_spatial_texture(frame, rect))
        self.assertFalse(be_perception._has_art_spatial_texture(frame, zero))
        self.assertAlmostEqual(be_perception._box_iou(rect, rect), 1.0)
        self.assertEqual(be_perception._box_iou(rect, zero), 0.0)
        self.assertTrue(be_perception._duplicate_box(rect, rect))
        self.assertFalse(be_perception._duplicate_box(rect, zero))
        self.assertTrue(be_perception._valid_hand_detection({"box": rect, "score": 0.92}))
        self.assertFalse(be_perception._valid_hand_detection({"box": zero, "score": 0.92}))
        self.assertIs(be_perception._detect_temp_support_blue_plus_unified(frame, rect, 18 + 188), False)
        self.assertIsNone(be_perception._detect_temp_support_blue_plus_unified(frame, zero, 188))

        eng = be_perception.BattlePerceptionEngine(
            yolo_detector=SimpleNamespace(detect=lambda _f: []),
            rec_decoder=SimpleNamespace(decode_batch=lambda crops: [("", 0.0, 0.0) for _ in crops]),
            hud_reader=SimpleNamespace(read_hud=lambda *_a, **_k: None),
            gallery=be_gallery.LiveDeckArtGallery(load_static=False),
        )
        art_hit = eng.match_card_art(frame, rect)
        self.assertIsNotNone(art_hit["feature"])
        self.assertEqual(eng.match_card_art(frame, zero)["reason"], "invalid_frame")
        kept, flights, useless = eng._partition_yolo_detections(
            frame,
            [
                {"label": "cards", "box": rect, "score": 0.95},
                {"label": "cards", "box": zero, "score": 0.99},
            ],
            card_detail_open=False,
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["box"], list(box))
        self.assertEqual(flights, [])
        self.assertEqual(useless, [])

        # 3) settle._extract_card_box_and_label & check_canonical_rest_geometry
        self.assertEqual(be_settle._extract_card_box_and_label({"box": rect, "yolo_label": "cards"}), (box, "cards"))
        self.assertEqual(be_settle._extract_card_box_and_label({"box": zero, "yolo_label": "cards"}), (None, "cards"))
        self.assertTrue(be_settle.check_canonical_rest_geometry([{"box": rect, "yolo_label": "cards"}]).ok)
        self.assertFalse(
            be_settle.check_canonical_rest_geometry(
                [{"box": rect, "yolo_label": "cards"}],
                extra_detections=[{"box": FakeMaaRect(260, 420, 180, 240), "label": "cards"}],
            ).ok
        )

        # 4) state_machine._extract_box_and_label / compute_card_interior_mad / default_probe_selection
        self.assertEqual(be_sm._extract_box_and_label((rect, 0.95)), (list(box), ""))
        self.assertEqual(be_sm._extract_box_and_label(rect), (list(box), ""))
        self.assertEqual(be_sm._extract_box_and_label({"box": rect, "label": "cards"}), (list(box), "cards"))
        self.assertEqual(be_sm._extract_box_and_label(SimpleNamespace(box=rect, yolo_label="suggestions")), (list(box), "suggestions"))
        self.assertEqual(be_sm._extract_box_and_label(zero), (None, ""))
        self.assertEqual(be_sm._extract_box_and_label((zero, 0.95)), (None, ""))
        self.assertEqual(be_sm.compute_card_interior_mad(frame, frame.copy(), [(rect, 0.95), zero]), 0.0)

        sel_frame = _blank_720p(40)
        sel_frame[1116:1148, 318:390] = (40, 145, 245)
        sel_frame[1126:1138, 330:378:3] = (248, 248, 248)
        snap = be_sm.default_probe_selection(
            sel_frame,
            target_box=FakeMaaRect(260, 860, 188, 248),
            card_boxes=[(FakeMaaRect(260, 860, 188, 248), 0.95), zero],
        )
        self.assertTrue(snap.target_orange_badge)
        self.assertTrue(snap.any_orange_badge)
        snap_zero = be_sm.default_probe_selection(sel_frame, target_box=zero, card_boxes=[zero])
        self.assertFalse(snap_zero.target_orange_badge)

    def test_battle_action_helpers_delegate_and_reject_inf_set_zero_rect(self):
        import types
        try:
            from test_hif_behavior import MODULES
        except ModuleNotFoundError:
            from tests.test_hif_behavior import MODULES

        @dataclass
        class FakePoint:
            x: int
            y: int

        br = MODULES["battle_recognition"]
        bd = MODULES["battle_decision"]
        bdr = MODULES["battle_drink"]
        cards_cls = MODULES["battle"].ProduceHIF__ProduceCardsAuto

        # 1) battle_recognition._coerce_*_local 委托 ui_vision，统一拒绝 inf / set / memoryview 并支持 FakePoint
        for bad in (
            (float("inf"), 20, 30, 40),
            (float("-inf"), 20, 30, 40),
            {1, 2, 3, 4},
            frozenset({1, 2, 3, 4}),
            memoryview(b"1234"),
            types.MappingProxyType({0: 1, 1: 2, 2: 3, 3: 4}),
            FakeMaaRect(0, 0, 0, 0),
        ):
            self.assertIsNone(br._coerce_box4_local(bad), repr(bad))
        self.assertEqual(br._coerce_box4_local(FakeMaaRect(10, 20, 30, 40)), (10, 20, 30, 40))
        self.assertEqual(br._coerce_coords_local(FakePoint(10, 20)), (10, 20))
        self.assertIsNone(br._coerce_coords_local({1, 2, 3, 4}))
        self.assertIsNone(br._coerce_coords_local(memoryview(b"1234")))
        self.assertIsNone(br._coerce_coords_local((float("inf"), 20)))

        # 2) battle_decision._card_label 委托 common.format_card_log_label，_get_card_info 兼容 FakeMaaRect 且拒零框
        act = cards_cls()
        self.assertEqual(act._card_label("精神統一＋", upgraded=None), "精神統一")
        self.assertEqual(act._card_label("+", upgraded=None), "+")
        self.assertEqual(act._card_label("精神統一+", upgraded=True, customized=True, custom_count=2), "精神統一+[定制2]")
        sug_cnt, useless_cnt, cards_cnt, _sug_box, best_box = bd.BattleDecisionMixin._get_card_info(
            [
                SimpleNamespace(label="cards", box=FakeMaaRect(0, 0, 0, 0), score=0.99),
                SimpleNamespace(label="cards", box=FakeMaaRect(120, 900, 180, 240), score=0.92),
            ],
            y_min=820,
            y_max=980,
        )
        self.assertEqual((sug_cnt, useless_cnt, cards_cnt), (0, 0, 1))
        self.assertEqual(best_box, [120, 900, 180, 240])

        # 3) battle_drink._find_drink_detail_actions 过滤零框且兼容 FakeMaaRect；_confirm_drink_use_button 兼容 FakeMaaRect
        ctx_detail = SimpleNamespace(
            run_recognition=lambda *_a, **_k: SimpleNamespace(
                hit=True,
                filtered_results=[
                    SimpleNamespace(text="使う", box=FakeMaaRect(0, 0, 0, 0)),
                    SimpleNamespace(text="キャンセル", box=FakeMaaRect(140, 1150, 160, 50)),
                ],
            )
        )
        actions = bdr.BattleDrinkMixin._find_drink_detail_actions(act, ctx_detail, _blank_720p(40))
        self.assertNotIn("use", actions)
        self.assertEqual(actions.get("cancel"), [140, 1150, 160, 50])

        use_box = FakeMaaRect(405, 1145, 200, 70)
        act._drink_screencap = lambda _c: _blank_720p(40)
        act._find_drink_detail_actions = lambda _c, _img: {"use": use_box}
        act._is_drink_use_button_active = lambda _img, _b: True
        act._wait_running = lambda _c, _d: True
        confirm_ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        box_out, state = act._confirm_drink_use_button(confirm_ctx)
        self.assertEqual((box_out, state), ([405, 1145, 200, 70], "ready"))

        act._find_drink_detail_actions = lambda _c, _img: {"use": FakeMaaRect(0, 0, 0, 0)}
        self.assertEqual(act._confirm_drink_use_button(confirm_ctx), (None, "missing"))


if __name__ == "__main__":
    unittest.main()
