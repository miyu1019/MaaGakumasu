"""HIF 进程内战斗视觉感知引擎单元测试。"""
from __future__ import annotations

import ast
import importlib
import json
import pathlib
import re
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from extensions.hif import drink_vision
from extensions.hif.battle_engine import (
    ART_COLLISION_GROUPS,
    BattleFrameState,
    BattlePerceptionEngine,
    CardNameRecDecoder,
    CardsYoloDetector,
    FastFrameMetrics,
    FastHudReader,
    HandCardState,
    HudState,
    LiveDeckArtGallery,
    clear_task_live_gallery,
    compute_dynamic_rec_pad_width,
    compute_safe_art_feature_from_crop,
    decode_ctc_sequence,
    decode_yolo_output,
    detect_sidebar_overflow_dots,
    ensure_probabilities,
    extract_safe_art_feature,
    get_task_live_gallery,
    read_stamina_bar_ratio,
    resolve_resource_root,
)
from extensions.hif.battle_engine.hud_fast import (
    HUD_ADDITIONAL_USES_Y,
    HUD_SIDEBAR_SLOTS,
    HUD_SLOT_X,
    OVERFLOW_DOT_X,
    OVERFLOW_DOT_YS,
    OVERFLOW_GAP_YS,
    STAMINA_BAR_ROI,
)
from extensions.hif.battle_engine.perception import (
    BATTLE_END_ROI,
    BATTLE_END_TEMPLATE,
    FLASH_BAND_SLICE,
    MOVE_CARDS_ROI,
    MOVE_CARDS_TEMPLATE,
    NAME_BAR_SLICE,
    SKIP_ROUND_ROI,
    SKIP_ROUND_TEMPLATES,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "extensions" / "hif" / "battle_engine"
RES_ROOT = resolve_resource_root(ROOT)


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


def _unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(dim).astype(np.float32)
    return v / float(np.linalg.norm(v))


def _paste_green_masked_template(canvas: np.ndarray, tpl_path: pathlib.Path, x: int, y: int) -> None:
    tpl = cv2.imread(str(tpl_path))
    assert tpl is not None, f"missing template: {tpl_path}"
    h, w = tpl.shape[:2]
    fg = ~((tpl[:, :, 0] < 15) & (tpl[:, :, 1] > 240) & (tpl[:, :, 2] < 15))
    roi = canvas[y : y + h, x : x + w]
    roi[fg] = tpl[fg]


def _make_textured_card_frame(
    box: tuple[int, int, int, int],
    *,
    seed: int = 7,
    name_bgr: tuple[int, int, int] = (245, 245, 245),
    add_emerald_badge: bool = False,
    add_blue_plus: bool = False,
) -> np.ndarray:
    frame = np.full((1280, 720, 3), 30, dtype=np.uint8)
    bx, by, bw, bh = box
    rng = np.random.default_rng(seed)
    art_patch = rng.integers(40, 210, size=(bh, bw, 3), dtype=np.uint8)
    frame[by : by + bh, bx : bx + bw] = art_patch
    # 底部 32px 白名条与黑色模拟字迹
    bot = min(1280, by + bh, 1134)
    frame[bot - 32 : bot, bx : bx + bw] = name_bgr
    frame[bot - 22 : bot - 10, bx + 16 : bx + min(bw - 16, 110) : 4] = (25, 25, 25)
    if add_emerald_badge:
        cx = int(round(bx + bw * 0.505))
        cy = int(round(by + bh * 0.724))
        cv2.circle(frame, (cx, cy), 17, (240, 240, 240), -1)  # 外白描边
        cv2.circle(frame, (cx, cy), 14, (130, 210, 45), -1)   # 翠绿底环 (H≈74)
        cv2.circle(frame, (cx, cy), 5, (248, 248, 248), -1)   # 内白核心
    if add_blue_plus:
        py0, py1 = max(0, bot - 28), max(1, bot - 4)
        px0, px1 = max(0, bx + bw - 34), min(720, bx + bw - 6)
        frame[py0 + 6 : py1 - 6, px0 + 8 : px1 - 8] = (245, 165, 35)  # 亮蓝 `+`
    return frame


class StandaloneBoundaryTests(unittest.TestCase):
    def test_zero_maa_import_and_zero_drive_paths(self):
        expected_files = ("__init__.py", "types.py", "models.py", "gallery.py", "hud_fast.py", "perception.py")
        for fname in expected_files:
            path = ENGINE_DIR / fname
            self.assertTrue(path.is_file(), f"missing engine file: {path}")
            src = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[A-Za-z]:\\", src), f"hardcoded drive path in {fname}")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name == "maa" or alias.name.startswith("maa."),
                            f"maa imported in {fname}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod == "maa" or mod.startswith("maa."), f"maa imported in {fname}")

        submods = [
            "extensions.hif.battle_engine",
            "extensions.hif.battle_engine.types",
            "extensions.hif.battle_engine.models",
            "extensions.hif.battle_engine.gallery",
            "extensions.hif.battle_engine.hud_fast",
            "extensions.hif.battle_engine.perception",
        ]
        saved = {m: sys.modules.pop(m) for m in list(sys.modules) if m in submods}
        blocked = {k: None for k in list(sys.modules) if k == "maa" or k.startswith("maa.")}
        try:
            with patch.dict(sys.modules, blocked), patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
                for m in submods:
                    importlib.import_module(m)
        finally:
            for m in submods:
                sys.modules.pop(m, None)
            sys.modules.update(saved)

    def test_dataclass_contracts_and_serialization(self):
        card = HandCardState(
            slot=0,
            box=(40, 884, 180, 250),
            card_id=117,
            key="存在感+",
            conf=0.95,
            yolo_label="cards",
            upgraded=True,
            customized=True,
            custom_count=2,
            temp_support=False,
            extra_play_icon=False,
            identity_source="live_gallery",
            identity_score=0.99,
            clipped=False,
        )
        hud = HudState(
            remaining_turns=6,
            extra_turns=0,
            stamina_ratio=0.85,
            buffs={"concentration": 12},
            buff_overflow=True,
            pointer_state="strength",
            ring_final_attr="vocal",
            remaining_types=(2, 1, 3),
            drink_slots=({"slot": 0, "occupied": True, "matched_name": "初星黒酢"},),
        )
        fast = FastFrameMetrics(skip_visible=True, stage_mad=2.5, bar_mad=0.2, bar_iou=0.99, bar_mask_px=12000)
        state = BattleFrameState(timestamp=123.45, fast=fast, cards=(card,), hud=hud)
        payload = state.to_dict()
        dumped = json.dumps(payload, ensure_ascii=False)
        self.assertIn("存在感+", dumped)
        self.assertEqual(payload["hud"]["ring_final_attr"], "vocal")
        self.assertEqual(payload["cards"][0]["custom_count"], 2)


class ModelsDecoderTests(unittest.TestCase):
    def test_decode_yolo_output_per_class_nms_and_transposed_shape(self):
        # 720×1280 -> 640×640 letterbox: scale=0.5, pad_w=140, pad_h=0
        arr = np.zeros((1, 7, 10), dtype=np.float32)
        arr[0, :4, 0] = [300.0, 500.0, 90.0, 125.0]
        arr[0, 4, 0] = 0.92
        arr[0, :4, 1] = [302.0, 501.0, 90.0, 125.0]
        arr[0, 4, 1] = 0.71
        arr[0, :4, 2] = [300.0, 500.0, 90.0, 125.0]
        arr[0, 6, 2] = 0.88
        arr[0, :4, 3] = [200.0, 500.0, 80.0, 120.0]
        arr[0, 5, 3] = 0.30

        dets = decode_yolo_output(arr, (1280, 720), conf_threshold=0.45, iou_threshold=0.45)
        self.assertEqual(len(dets), 2)
        labels = [d["label"] for d in dets]
        self.assertEqual(labels, ["cards", "useless"])
        self.assertEqual(dets[0]["box"], [230, 875, 180, 250])
        self.assertAlmostEqual(dets[0]["score"], 0.92, places=4)

        dets_t = decode_yolo_output(arr.transpose(0, 2, 1), (1280, 720), conf_threshold=0.45, iou_threshold=0.45)
        self.assertEqual(len(dets_t), 2)
        self.assertEqual(dets_t[0]["box"], dets[0]["box"])

    def test_dynamic_rec_pad_width_bounds(self):
        self.assertEqual(compute_dynamic_rec_pad_width(30, 28), 96)
        self.assertEqual(compute_dynamic_rec_pad_width(120, 28), 224)
        self.assertEqual(compute_dynamic_rec_pad_width(185, 28), 320)
        self.assertEqual(compute_dynamic_rec_pad_width(600, 28), 480)
        self.assertEqual(compute_dynamic_rec_pad_width(0, 28), 96)
        for w in (32, 64, 111, 190, 275, 410):
            pw = compute_dynamic_rec_pad_width(w, 28)
            self.assertEqual(pw % 32, 0)
            self.assertGreaterEqual(pw, 96)
            self.assertLessEqual(pw, 480)

    def test_anti_double_softmax_guard_preserves_prob_dist_and_normalizes_logits(self):
        keys = ("<blank>", "精", "神", "統", "一", "+")
        vocab = 2000  # 大词表下二次 softmax 会将 0.97 压塌至 ~0.0013

        probs = np.full((7, vocab), 0.03 / float(vocab - 1), dtype=np.float32)
        seq_ids = [1, 1, 0, 2, 3, 4, 5]
        for t, cid in enumerate(seq_ids):
            probs[t, cid] = 0.97
        out_probs = ensure_probabilities(probs)
        self.assertAlmostEqual(float(out_probs[0, 1]), 0.97, places=5)
        text, min_p, mean_p = decode_ctc_sequence(probs, keys)
        self.assertEqual(text, "精神統一+")
        self.assertGreaterEqual(min_p, 0.969)
        self.assertGreaterEqual(mean_p, 0.969)

        logits = np.full((5, len(keys)), -6.0, dtype=np.float32)
        for t, cid in enumerate([1, 2, 0, 5, 5]):
            logits[t, cid] = 8.0
        norm_probs = ensure_probabilities(logits)
        np.testing.assert_allclose(norm_probs.sum(axis=1), np.ones(5, dtype=np.float32), atol=1e-5)
        text2, min_p2, mean_p2 = decode_ctc_sequence(logits, keys)
        self.assertEqual(text2, "精神+")
        self.assertGreater(min_p2, 0.99)
        self.assertGreater(mean_p2, 0.99)

    def test_real_onnx_models_smoke_if_present(self):
        yolo_path = RES_ROOT / "model" / "detect" / "cards.onnx"
        rec_path = RES_ROOT / "model" / "ocr" / "rec.onnx"
        keys_path = RES_ROOT / "model" / "ocr" / "keys.txt"
        if yolo_path.is_file():
            det = CardsYoloDetector(yolo_path)
            blank = np.zeros((1280, 720, 3), dtype=np.uint8)
            out = det.detect(blank)
            self.assertIsInstance(out, list)
        if rec_path.is_file() and keys_path.is_file():
            rec = CardNameRecDecoder(rec_path, keys_path)
            strip = np.full((28, 160, 3), 240, dtype=np.uint8)
            text, min_p, mean_p = rec.decode(strip)
            self.assertIsInstance(text, str)
            self.assertGreaterEqual(min_p, 0.0)
            self.assertLessEqual(mean_p, 1.0001)
            batch = rec.decode_batch([strip, strip[:, :80]])
            self.assertEqual(len(batch), 2)


class LiveDeckArtGalleryTests(unittest.TestCase):
    def setUp(self):
        clear_task_live_gallery()

    def tearDown(self):
        clear_task_live_gallery()

    def test_real_catalog_391_static_98_idol_variants_and_collision_groups(self):
        gal = LiveDeckArtGallery(base_dir=ROOT, load_static=True)
        self.assertEqual(len(gal.static_ids), 392)
        self.assertEqual(len(gal.idol_variant_ids), 98)
        self.assertTrue(set(gal.static_ids).isdisjoint(gal.idol_variant_ids))
        for group in ART_COLLISION_GROUPS:
            self.assertTrue(group.issubset(gal.collision_ids))
        for cid, rarity in gal.rarity_by_id.items():
            if rarity in ("L", "LR"):
                self.assertIn(cid, gal.collision_ids)

        if 790 in gal.static_ids:
            idx = gal.static_ids.index(790)
            vec_790 = gal.static_matrix[idx]
            res = gal.match(vec_790)
            self.assertIsNone(res["card_id"])
            self.assertEqual(res["reason"], "collision_group")

        ok, reason = gal.observe_for_enrollment(
            card_id=790,
            feature=_unit_vec(780, 1),
            source="grid",
            min_char_prob=0.99,
            mean_char_prob=0.99,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "collision_group")

    def test_five_layer_anti_pollution_gates(self):
        gal = LiveDeckArtGallery(base_dir=ROOT, load_static=False)
        gal.id_to_name = {101: "存在感+", 202: "精神統一+", 303: "祝福+"}
        v1 = _unit_vec(780, 11)
        v1_close = v1 + 0.05 * _unit_vec(780, 12)
        v1_close = v1_close / float(np.linalg.norm(v1_close))
        v_other = _unit_vec(780, 99)

        ok, reason = gal.observe_for_enrollment(
            card_id=101, feature=v1, source="hand", clipped=True, vis_width=130,
            is_partial=False, min_char_prob=0.99, mean_char_prob=0.99,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "occluded_or_narrow")

        ok, reason = gal.observe_for_enrollment(
            card_id=101, feature=v1, source="hand", clipped=False, vis_width=155,
            is_partial=False, min_char_prob=0.99, mean_char_prob=0.99,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "occluded_or_narrow")

        for kwargs in (
            {"is_partial": True, "min_char_prob": 0.99, "mean_char_prob": 0.99},
            {"is_partial": False, "min_char_prob": 0.87, "mean_char_prob": 0.96},
            {"is_partial": False, "min_char_prob": 0.90, "mean_char_prob": 0.92},
        ):
            ok, reason = gal.observe_for_enrollment(card_id=101, feature=v1, source="hand", vis_width=188, **kwargs)
            self.assertFalse(ok)
            self.assertEqual(reason, "ocr_quality_low")

        for kwargs in (
            {"flashing": True, "partial_flash": False, "name_p75": 245.0},
            {"flashing": False, "partial_flash": True, "name_p75": 245.0},
            {"flashing": False, "partial_flash": False, "name_p75": 185.0},
        ):
            ok, reason = gal.observe_for_enrollment(
                card_id=101, feature=v1, source="hand", vis_width=188,
                min_char_prob=0.98, mean_char_prob=0.99, **kwargs,
            )
            self.assertFalse(ok)
            self.assertEqual(reason, "unclean_or_dimmed_frame")

        ok1, r1 = gal.observe_for_enrollment(
            card_id=101, feature=v1, source="hand", vis_width=188, min_char_prob=0.96, mean_char_prob=0.98,
        )
        self.assertFalse(ok1)
        self.assertEqual(r1, "pending_consensus")
        self.assertNotIn(101, gal.live_card_ids)

        ok_drift, r_drift = gal.observe_for_enrollment(
            card_id=101, feature=v_other, source="hand", vis_width=188, min_char_prob=0.96, mean_char_prob=0.98,
        )
        self.assertFalse(ok_drift)
        self.assertEqual(r_drift, "consensus_cosine_low")
        self.assertNotIn(101, gal.live_card_ids)

        gal.observe_for_enrollment(
            card_id=101, feature=v1, source="hand", vis_width=188, min_char_prob=0.96, mean_char_prob=0.98,
        )
        ok2, r2 = gal.observe_for_enrollment(
            card_id=101, feature=v1_close, source="hand", vis_width=188, min_char_prob=0.96, mean_char_prob=0.98,
        )
        self.assertTrue(ok2)
        self.assertEqual(r2, "enrolled_hand_consensus")
        self.assertIn(101, gal.live_card_ids)

        hit = gal.match(v1, allow_static=False)
        self.assertEqual(hit["card_id"], 101)
        self.assertEqual(hit["source"], "live_gallery")

        ok_grid, r_grid = gal.observe_for_enrollment(
            card_id=303, feature=v_other, source="grid", min_char_prob=0.95, mean_char_prob=0.97,
        )
        self.assertTrue(ok_grid)
        self.assertEqual(r_grid, "enrolled_grid")
        self.assertIn(303, gal.live_card_ids)

        evicted_noisy = gal.verify_or_evict(
            ocr_card_id=202, feature=v1, source="hand", clipped=True, vis_width=120,
            min_char_prob=0.99, mean_char_prob=0.99,
        )
        self.assertEqual(evicted_noisy, [])
        self.assertIn(101, gal.live_card_ids)

        evicted = gal.verify_or_evict(
            ocr_card_id=202, feature=v1, source="hand", clipped=False, vis_width=188,
            min_char_prob=0.97, mean_char_prob=0.98,
        )
        self.assertEqual(evicted, [101])
        self.assertNotIn(101, gal.live_card_ids)
        self.assertEqual(gal.eviction_count, 1)

    def test_task_isolation_and_lru_cap(self):
        g1 = get_task_live_gallery(task_id="task_A", base_dir=ROOT, load_static=False)
        g2 = get_task_live_gallery(task_id="task_B", base_dir=ROOT, load_static=False)
        self.assertIsNot(g1, g2)
        g1.observe_for_enrollment(card_id=101, feature=_unit_vec(780, 1), source="grid", min_char_prob=0.99, mean_char_prob=0.99)
        self.assertIn(101, g1.live_card_ids)
        self.assertNotIn(101, g2.live_card_ids)

        capped = LiveDeckArtGallery(base_dir=ROOT, max_live_entries=3, load_static=False)
        for idx, cid in enumerate((11, 22, 33, 44)):
            capped.observe_for_enrollment(
                card_id=cid, feature=_unit_vec(780, 50 + idx), source="grid", min_char_prob=0.99, mean_char_prob=0.99,
            )
        self.assertEqual(capped.live_card_ids, (22, 33, 44))

    def test_safe_art_feature_dimension_and_badge_invariance(self):
        box = (60, 884, 186, 250)
        f_plain = _make_textured_card_frame(box, seed=123, add_emerald_badge=False)
        f_custom = _make_textured_card_frame(box, seed=123, add_emerald_badge=True)
        v_plain = extract_safe_art_feature(f_plain, box)
        v_custom = extract_safe_art_feature(f_custom, box)
        self.assertIsNotNone(v_plain)
        self.assertIsNotNone(v_custom)
        self.assertEqual(v_plain.shape, (780,))
        self.assertAlmostEqual(float(np.linalg.norm(v_plain)), 1.0, places=4)
        # 特征内区避开底中角标 (cy=0.724 > 0.66)
        self.assertGreater(float(np.dot(v_plain, v_custom)), 0.99)
        crop = f_plain[894:1084, 59:249]
        v_crop = compute_safe_art_feature_from_crop(crop)
        self.assertIsNotNone(v_crop)
        self.assertAlmostEqual(float(np.dot(v_plain, v_crop)), 1.0, places=4)


class FastHudReaderTests(unittest.TestCase):
    def test_overflow_dots_positive_negative_and_glare_guard(self):
        dark = np.full((1280, 720, 3), 40, dtype=np.uint8)
        self.assertFalse(detect_sidebar_overflow_dots(dark))

        # 构造 ⋮ 三联描边白点
        with_dots = dark.copy()
        for gy in OVERFLOW_GAP_YS:
            with_dots[gy : gy + 2, OVERFLOW_DOT_X - 2 : OVERFLOW_DOT_X + 3] = (45, 45, 45)
        for dy in OVERFLOW_DOT_YS:
            with_dots[dy - 1 : dy + 2, OVERFLOW_DOT_X - 1 : OVERFLOW_DOT_X + 2] = (235, 235, 235)
        self.assertTrue(detect_sidebar_overflow_dots(with_dots))

        glare = np.full((1280, 720, 3), 245, dtype=np.uint8)
        self.assertFalse(detect_sidebar_overflow_dots(glare))

    def test_stamina_bar_ratio(self):
        x, y, w, h = STAMINA_BAR_ROI
        empty = np.full((1280, 720, 3), 30, dtype=np.uint8)
        self.assertEqual(read_stamina_bar_ratio(empty), 0.0)

        full = empty.copy()
        full[y : y + h, x : x + w] = (120, 220, 70)
        self.assertAlmostEqual(read_stamina_bar_ratio(full), 1.0, places=3)

        half = empty.copy()
        half[y : y + h, x : x + w // 2] = (120, 220, 70)
        self.assertAlmostEqual(read_stamina_bar_ratio(half), (w // 2) / float(w), places=2)
        self.assertIsNone(read_stamina_bar_ratio(np.zeros((720, 1280, 3), dtype=np.uint8)))

    def test_drink_slot_and_numeric_roi_hash_caching(self):
        reader = FastHudReader(base_dir=ROOT, drink_templates={})
        frame = np.full((1280, 720, 3), 25, dtype=np.uint8)
        s1 = reader.scan_drink_slots(frame)
        self.assertEqual(len(s1), len(drink_vision.BAR_SLOT_XS))
        self.assertTrue(all(not item["cached"] for item in s1))

        s2 = reader.scan_drink_slots(frame)
        self.assertTrue(all(item["cached"] for item in s2))

        frame2 = frame.copy()
        sx1 = drink_vision.BAR_SLOT_XS[1]
        sy = drink_vision.BATTLE_BAR_SLOT_Y
        frame2[sy + 10 : sy + 40, sx1 + 10 : sx1 + 40] = (180, 180, 180)
        s3 = reader.scan_drink_slots(frame2)
        self.assertTrue(s3[0]["cached"])
        self.assertFalse(s3[1]["cached"])
        self.assertTrue(s3[2]["cached"])

        calls = {"n": 0}

        def _fake_reader(_img, _roi):
            calls["n"] += 1
            return 8

        v1 = reader._read_cached_number("turn", frame, (34, 68, 56, 44), number_reader=_fake_reader)
        v2 = reader._read_cached_number("turn", frame, (34, 68, 56, 44), number_reader=_fake_reader)
        self.assertEqual((v1, v2), (8, 8))
        self.assertEqual(calls["n"], 1)
        frame_chg = frame.copy()
        frame_chg[72:88, 40:56] = (240, 240, 240)
        reader._read_cached_number("turn", frame_chg, (34, 68, 56, 44), number_reader=_fake_reader)
        self.assertEqual(calls["n"], 2)

    def test_blas_buff_slot_scan_with_real_templates(self):
        good_tpl = RES_ROOT / "image" / "hif" / "hud_buffs" / "good_condition.png"
        add_tpl = RES_ROOT / "image" / "hif" / "hud_buffs" / "additional_card_uses.png"
        if not (good_tpl.is_file() and add_tpl.is_file()):
            self.skipTest("hud_buffs templates not found")

        frame = np.full((1280, 720, 3), 35, dtype=np.uint8)
        _paste_green_masked_template(frame, good_tpl, HUD_SLOT_X, HUD_SIDEBAR_SLOTS[0])
        _paste_green_masked_template(frame, add_tpl, HUD_SLOT_X, HUD_ADDITIONAL_USES_Y)

        reader = FastHudReader(base_dir=ROOT, drink_templates={})
        hud = reader.read_hud(frame, remaining_turns_hint=5, read_drinks=False)
        self.assertIn("good_condition", hud.buffs)
        self.assertTrue(hud.additional_card_uses_detected)


class BattlePerceptionEngineTests(unittest.TestCase):
    def setUp(self):
        clear_task_live_gallery()

    def tearDown(self):
        clear_task_live_gallery()

    def test_fast_probe_bright_dimmed_low_mask_and_flash(self):
        eng = BattlePerceptionEngine(base_dir=ROOT)
        by0, by1, bx0, bx1 = NAME_BAR_SLICE

        m_bad = eng.fast_probe(np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertFalse(m_bad.skip_visible)

        bright = np.full((1280, 720, 3), 35, dtype=np.uint8)
        bright[by0:by1, bx0 + 20 : bx0 + 500] = (242, 242, 242)
        m_bright = eng.fast_probe(bright, bright)
        self.assertFalse(m_bright.low_mask)
        self.assertGreaterEqual(m_bright.bar_mask_px, 1500)
        self.assertAlmostEqual(m_bright.bar_iou, 1.0, places=4)
        self.assertAlmostEqual(m_bright.bar_mad, 0.0, places=4)
        self.assertFalse(m_bright.flashing)

        dim1 = np.full((1280, 720, 3), 25, dtype=np.uint8)
        dim1[by0:by1, bx0 + 40 : bx0 + 420] = (158, 158, 160)
        dim2 = np.full((1280, 720, 3), 25, dtype=np.uint8)
        dim2[by0:by1, bx0 + 180 : bx0 + 560] = (158, 158, 160)
        m_dim = eng.fast_probe(dim2, dim1)
        self.assertFalse(m_dim.low_mask)
        self.assertGreaterEqual(m_dim.bar_mask_px, 1000)
        self.assertLess(m_dim.bar_iou, 0.90)
        self.assertGreater(m_dim.bar_mad, 10.0)

        # 彩色非中性底不计入白名条掩码
        dark_empty = np.full((1280, 720, 3), (120, 155, 190), dtype=np.uint8)
        m_low = eng.fast_probe(dark_empty, dark_empty)
        self.assertTrue(m_low.low_mask)
        self.assertLess(m_low.bar_mask_px, 1000)
        self.assertAlmostEqual(m_low.bar_iou, 1.0, places=4)
        self.assertAlmostEqual(m_low.bar_mad, 0.0, places=4)

        flash = bright.copy()
        fy0, fy1, fx0, _ = FLASH_BAND_SLICE
        flash[fy0:fy1, fx0 + 120 : fx0 + 280] = (248, 248, 248)
        m_flash = eng.fast_probe(flash, bright)
        self.assertTrue(m_flash.flashing)

    def test_fast_probe_templates_skip_move_and_battle_end(self):
        skip_path = RES_ROOT / "image" / SKIP_ROUND_TEMPLATES[0]
        move_path = RES_ROOT / "image" / MOVE_CARDS_TEMPLATE
        end_path = RES_ROOT / "image" / BATTLE_END_TEMPLATE
        if not (skip_path.is_file() and move_path.is_file() and end_path.is_file()):
            self.skipTest("half-res probe templates not found")

        eng = BattlePerceptionEngine(base_dir=ROOT)

        f_skip = np.full((1280, 720, 3), 30, dtype=np.uint8)
        tpl_s = cv2.imread(str(skip_path))
        sx, sy, _, _ = SKIP_ROUND_ROI
        f_skip[sy + 8 : sy + 8 + tpl_s.shape[0], sx + 8 : sx + 8 + tpl_s.shape[1]] = tpl_s
        m_skip = eng.fast_probe(f_skip)
        self.assertTrue(m_skip.skip_visible)
        self.assertFalse(m_skip.move_cards_open)
        self.assertFalse(m_skip.battle_end_visible)

        f_end = np.full((1280, 720, 3), 30, dtype=np.uint8)
        tpl_e = cv2.imread(str(end_path))
        ex, ey, _, _ = BATTLE_END_ROI
        f_end[ey + 10 : ey + 10 + tpl_e.shape[0], ex + 10 : ex + 10 + tpl_e.shape[1]] = tpl_e
        m_end = eng.fast_probe(f_end)
        self.assertFalse(m_end.skip_visible)
        self.assertTrue(m_end.battle_end_visible)
        self.assertFalse(m_end.move_cards_open)

        f_move = np.full((1280, 720, 3), 30, dtype=np.uint8)
        tpl_m = cv2.imread(str(move_path))
        mx, my, _, _ = MOVE_CARDS_ROI
        f_move[my + 20 : my + 20 + tpl_m.shape[0], mx + 20 : mx + 20 + tpl_m.shape[1]] = tpl_m
        m_move = eng.fast_probe(f_move)
        self.assertFalse(m_move.skip_visible)
        self.assertFalse(m_move.battle_end_visible)
        self.assertTrue(m_move.move_cards_open)

    def test_full_perceive_rescue_enrollment_and_custom_guardrails(self):
        box_s0 = (60, 884, 186, 250)
        box_dim = (460, 884, 186, 250)
        box_flight = (260, 420, 180, 240)
        frame = _make_textured_card_frame(
            box_s0,
            seed=42,
            name_bgr=(246, 246, 246),
            add_emerald_badge=True,
            add_blue_plus=True,
        )
        dx, dy, dw, dh = box_dim
        frame[dy : dy + dh, dx : dx + dw] = (65, 65, 65)
        fx, fy, fw, fh = box_flight
        frame[fy : fy + fh, fx : fx + fw] = (90, 130, 170)

        class _MockYolo:
            def detect(self, _img):
                return [
                    {"label": "useless", "box": list(box_s0), "score": 0.91, "class_id": 2},
                    {"label": "useless", "box": list(box_dim), "score": 0.94, "class_id": 2},
                    {"label": "cards", "box": list(box_flight), "score": 0.89, "class_id": 0},
                ]

        rec_calls = {"n": 0}

        class _MockRec:
            def decode_batch(self, crops):
                rec_calls["n"] += len(crops)
                return [("存在感++", 0.97, 0.99) for _ in crops]

        class _MockHud:
            def read_hud(self, _img, **_kwargs):
                return HudState(remaining_turns=5, extra_turns=0, stamina_ratio=0.9)

        eng = BattlePerceptionEngine(
            base_dir=ROOT,
            yolo_detector=_MockYolo(),
            rec_decoder=_MockRec(),
            hud_reader=_MockHud(),
        )
        gal = get_task_live_gallery(task_id="perc_test", base_dir=ROOT, load_static=False)
        gal.id_to_name = {117: "存在感+", 649: "リアクションの基本+"}
        gal.name_to_id = {v: k for k, v in gal.id_to_name.items()}

        st1 = eng.full_perceive(frame, task_id="perc_test", base_dir=ROOT)
        self.assertEqual(len(st1.cards), 1)
        self.assertEqual(len(st1.useless_boxes), 1)
        self.assertEqual(len(st1.flight_boxes), 1)
        c0 = st1.cards[0]
        self.assertEqual(c0.card_id, 117)
        self.assertEqual(c0.key, "存在感+")
        self.assertTrue(c0.rescued_from_useless)
        self.assertTrue(c0.customized)
        self.assertTrue(c0.upgraded)
        self.assertTrue(c0.temp_support)
        self.assertEqual(c0.identity_source, "rec_onnx")
        self.assertEqual(rec_calls["n"], 1)
        self.assertNotIn(117, gal.live_card_ids)

        st2 = eng.full_perceive(frame, task_id="perc_test", base_dir=ROOT)
        self.assertEqual(st2.cards[0].card_id, 117)
        self.assertIn(117, gal.live_card_ids)
        self.assertEqual(rec_calls["n"], 2)

        st3 = eng.full_perceive(frame, task_id="perc_test", base_dir=ROOT)
        self.assertEqual(st3.cards[0].card_id, 117)
        self.assertEqual(st3.cards[0].identity_source, "live_gallery")
        self.assertEqual(rec_calls["n"], 2)

        gal.clear_live()

        class _MockRecBasic:
            def decode_batch(self, crops):
                return [("リアクションの基本+", 0.98, 0.99) for _ in crops]

        eng_basic = BattlePerceptionEngine(
            base_dir=ROOT,
            yolo_detector=_MockYolo(),
            rec_decoder=_MockRecBasic(),
            hud_reader=_MockHud(),
        )
        st_basic = eng_basic.full_perceive(frame, task_id="perc_test", base_dir=ROOT)
        self.assertEqual(st_basic.cards[0].card_id, 649)
        self.assertFalse(st_basic.cards[0].customized)
        self.assertEqual(st_basic.cards[0].custom_count, 0)

    def test_clipped_customized_card_forces_upgraded_true(self):
        box_left = (20, 884, 186, 250)
        box_right = (145, 884, 186, 250)
        frame = _make_textured_card_frame(box_left, seed=9, add_emerald_badge=True)
        rx, ry, rw, rh = box_right
        frame[ry : ry + rh, rx : rx + rw] = (200, 200, 200)

        class _MockYolo:
            def detect(self, _img):
                return [
                    {"label": "cards", "box": list(box_left), "score": 0.95, "class_id": 0},
                    {"label": "cards", "box": list(box_right), "score": 0.95, "class_id": 0},
                ]

        class _MockRec:
            def decode_batch(self, crops):
                return [("精神統-", 0.95, 0.97) for _ in crops]

        class _MockHud:
            def read_hud(self, _img, **_kwargs):
                return HudState()

        eng = BattlePerceptionEngine(
            base_dir=ROOT,
            yolo_detector=_MockYolo(),
            rec_decoder=_MockRec(),
            hud_reader=_MockHud(),
        )
        gal = get_task_live_gallery(task_id="clip_test", base_dir=ROOT, load_static=False)
        gal.id_to_name = {752: "精神統一+"}
        gal.name_to_id = {"精神統一+": 752}

        st = eng.full_perceive(frame, task_id="clip_test", base_dir=ROOT)
        left_card = st.cards[0]
        self.assertTrue(left_card.clipped)
        self.assertEqual(left_card.card_id, 752)
        self.assertTrue(left_card.customized)
        self.assertTrue(left_card.upgraded)
        self.assertNotIn(752, gal.live_card_ids)


if __name__ == "__main__":
    unittest.main()
