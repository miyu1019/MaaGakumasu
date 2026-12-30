"""非战斗 P0-2 / P0-3 / P1-3 优化专项单测：标题页预筛与跨日节流、授业选项双门禁离页、结算亮橙按钮校验。"""
from __future__ import annotations

import contextlib
import importlib
import importlib.util
import sys
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
for _path in (str(ROOT), str(TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
SCHEDULE = _MODS["schedule"]

_STUB_PKG, _STUB_MODS = load_action_package(STUB_MODULES)
STUB_COMMON = _STUB_MODS["common"]
STUB_SCHEDULE = _STUB_MODS["schedule"]

_VO_BGR = (100, 80, 230)
_DA_BGR = (230, 130, 70)
_VI_BGR = (60, 180, 240)
_TINTED_VO_BGR = (165, 150, 185)
_TINTED_DA_BGR = (205, 165, 140)
_TINTED_VI_BGR = (155, 175, 205)


@contextlib.contextmanager
def _virtual_clock(start: float = 500.0):
    clock = [float(start)]

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += max(0.0, float(seconds))

    with patch.object(time, "monotonic", side_effect=fake_monotonic), \
            patch.object(time, "sleep", side_effect=fake_sleep), \
            patch.object(COMMON.time, "monotonic", side_effect=fake_monotonic), \
            patch.object(COMMON.time, "sleep", side_effect=fake_sleep), \
            patch.object(SCHEDULE.time, "monotonic", side_effect=fake_monotonic):
        yield clock


def _make_title_frame(bg_bgr=(40, 60, 90), *, size=(1280, 720)) -> np.ndarray:
    """构造含左上白底深灰文字「データ連携」胶囊按钮的标题页正样本。"""
    h, w = size
    frame = np.empty((h, w, 3), dtype=np.uint8)
    frame[:, :] = bg_bgr
    sy, sx = h / 1280.0, w / 720.0
    y0, y1 = int(round(102 * sy)), int(round(138 * sy))
    x0, x1 = int(round(32 * sx)), int(round(166 * sx))
    frame[y0:y1, x0:x1] = (248, 248, 248)
    # 模拟 5 组深灰字笔画（~10% 深灰像素，与实机白胶囊按钮一致）
    for i in range(5):
        cx = int(round((48 + i * 20) * sx))
        gy0, gy1 = int(round(111 * sy)), int(round(128 * sy))
        gx0, gx1 = cx, cx + max(2, int(round(12 * sx)))
        frame[gy0:gy1:2, gx0:gx1:2] = (75, 75, 75)
        frame[gy0 + 2:gy1 - 2, gx0 + 2:min(gx1, gx0 + max(2, int(round(5 * sx))))] = (65, 65, 65)
    return frame


def _paint_lesson_bars(
    frame: np.ndarray,
    *,
    mode: str = "white",
    with_header_panel: bool = True,
) -> None:
    color_map = {"Vo": _VO_BGR, "Da": _DA_BGR, "Vi": _VI_BGR}
    tinted_map = {"Vo": _TINTED_VO_BGR, "Da": _TINTED_DA_BGR, "Vi": _TINTED_VI_BGR}
    if with_header_panel:
        frame[40:155, 32:192] = (240, 240, 240)
        frame[310:420, 180:540] = (90, 90, 110)
    for attr, top in zip(("Vo", "Da", "Vi"), (665, 765, 865)):
        bottom = top + 70
        if mode == "white":
            frame[top:bottom, 120:610] = (235, 235, 235)
            frame[top + 15:bottom - 15, 85:115] = color_map[attr]
        elif mode == "ocr_broken":
            frame[top:bottom, 120:610] = (70, 70, 90)
            frame[top + 15:bottom - 15, 85:115] = tinted_map[attr]


def _load_template(rel_path: str) -> np.ndarray:
    path = CONTENT_ROOT / "resource/base/image" / rel_path
    img = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert img is not None, f"missing template {path}"
    return img


class TitlePossibleAndThrottleTest(unittest.TestCase):
    def setUp(self):
        COMMON._last_title_check_at = None

    def tearDown(self):
        COMMON._last_title_check_at = None

    def test_title_possible_passes_all_title_backgrounds_and_9_16_scales(self):
        for label, bg in (
            ("dark_stage", (30, 35, 50)),
            ("blue_sky", (235, 185, 110)),
            ("white_sky_pv", (250, 250, 250)),
            ("sunset", (95, 145, 240)),
        ):
            with self.subTest(bg=label):
                self.assertTrue(COMMON._hif_title_possible(_make_title_frame(bg)))
        # 1080x1920 9:16 高分标题页经 normalized_image 缩放后同样放行
        self.assertTrue(COMMON._hif_title_possible(_make_title_frame((60, 90, 120), size=(1920, 1080))))

    def test_title_possible_rejects_white_panels_loading_and_colored_stage_icons(self):
        # 1) 纯白面板 / 换卡 / 支给 / 手札へ移動（左上纯白无字）
        white_panel = np.full((1280, 720, 3), 80, dtype=np.uint8)
        white_panel[95:390, 20:700] = (248, 248, 248)
        self.assertFalse(COMMON._hif_title_possible(white_panel))

        # 2) 全白载入页（NOW LOADING...）
        loading = np.full((1280, 720, 3), 252, dtype=np.uint8)
        loading[1050:1200, 520:660] = (120, 110, 140)
        self.assertFalse(COMMON._hif_title_possible(loading))

        # 3) 中场商店 インターバル / 授业 / 支给 / 相谈 白底彩色图标阶段徽章（高饱和彩色图，无深灰字）
        for icon_name, icon_bgr in (
            ("interval_purple_door", (205, 95, 105)),
            ("lesson_blue_desk", (230, 145, 70)),
            ("supply_pink_gift", (150, 90, 235)),
            ("consult_orange_icon", (70, 155, 240)),
        ):
            with self.subTest(icon=icon_name):
                badge = np.full((1280, 720, 3), 100, dtype=np.uint8)
                badge[70:148, 30:185] = (248, 248, 248)
                badge[105:135, 80:115] = icon_bgr
                self.assertFalse(COMMON._hif_title_possible(badge))

        # 4) 普通暗底/战斗页与横屏演出页
        self.assertFalse(COMMON._hif_title_possible(np.zeros((1280, 720, 3), dtype=np.uint8)))
        landscape_white = np.full((720, 1280, 3), 250, dtype=np.uint8)
        landscape_white[110:130, 50:140:2] = (70, 70, 70)
        self.assertFalse(COMMON._hif_title_possible(landscape_white))

    def test_title_possible_stub_and_non_720p_compatibility(self):
        for non_img in (None, "date", "shop", {}, object()):
            self.assertFalse(COMMON._hif_title_possible(non_img))
            self.assertFalse(STUB_COMMON._hif_title_possible(non_img))

        # 非 9:16 合成小数组：含白块兼容放行，纯黑不误触
        small_white = np.full((300, 300, 3), 245, dtype=np.uint8)
        small_black = np.zeros((300, 300, 3), dtype=np.uint8)
        self.assertTrue(COMMON._hif_title_possible(small_white))
        self.assertFalse(COMMON._hif_title_possible(small_black))
        # stub numpy/cv2 模块下 720x1280 真实标题帧零异常放行
        self.assertTrue(STUB_COMMON._hif_title_possible(_make_title_frame()))

    def test_retry_network_title_throttle_caps_frequency_and_catches_within_1s(self):
        self.assertGreaterEqual(COMMON._TITLE_CHECK_MIN_INTERVAL, 0.8)
        self.assertLessEqual(COMMON._TITLE_CHECK_MIN_INTERVAL, 1.0)
        title_like = _make_title_frame()
        calls: list[tuple[float, str]] = []
        hit_flag = [False]

        with _virtual_clock(100.0) as clock:
            ctx = NS(
                tasker=NS(stopping=False),
                run_recognition=lambda node, _img: calls.append((clock[0], node)) or NS(hit=hit_flag[0]),
            )
            # t=100.0 首次放行查 DateTitle（未命中）
            self.assertFalse(COMMON._hif_retry_network(ctx, title_like))
            self.assertEqual(len(calls), 1)
            # 0.2s / 0.5s / 0.85s 密集轮询全部节流跳过
            for dt in (0.2, 0.5, 0.85):
                clock[0] = 100.0 + dt
                self.assertFalse(COMMON._hif_retry_network(ctx, title_like))
            self.assertEqual(len(calls), 1)
            # t=100.9（<=1.0s）恢复检查并立即捕获真实跨日标题页
            hit_flag[0] = True
            clock[0] = 100.95
            with self.assertRaises(COMMON._HifDateChanged):
                COMMON._hif_retry_network(ctx, title_like)
            self.assertEqual(len(calls), 2)
            # 命中后重置节流时间戳，紧接再次检测不延迟
            with self.assertRaises(COMMON._HifDateChanged):
                COMMON._hif_retry_network(ctx, title_like)
            self.assertEqual(len(calls), 3)

            # 时钟回拨（如切换虚拟时钟）不锁死标题检查
            hit_flag[0] = False
            COMMON._last_title_check_at = 9999.0
            clock[0] = 10.0
            self.assertFalse(COMMON._hif_retry_network(ctx, title_like))
            self.assertEqual(len(calls), 4)

    def test_common_module_imports_strictly_without_maa(self):
        class _BlockMaa:
            def find_spec(self, name, path=None, target=None):
                if name == "maa" or name.startswith("maa."):
                    raise ImportError(f"forbidden maa import: {name}")
                return None

        utils = types.ModuleType("utils")
        utils.logger = NS(**{k: (lambda *_a, **_k: None) for k in ("debug", "info", "warning", "error")})
        pkg_name = "hif_common_zero_maa_check"
        action_dir = ROOT / "extensions/hif/agent/hif/action"
        spec = importlib.util.spec_from_file_location(
            pkg_name, action_dir / "__init__.py", submodule_search_locations=[str(action_dir)]
        )
        pkg = importlib.util.module_from_spec(spec)
        blocked = {k: None for k in list(sys.modules) if k == "maa" or k.startswith("maa.")}
        with patch.dict(sys.modules, {"utils": utils, pkg_name: pkg, **blocked}), \
                patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
            mod = importlib.import_module(f"{pkg_name}.common")
        self.assertTrue(mod._hif_title_possible(_make_title_frame()))


class LessonOptionExitLivelockFixTest(unittest.TestCase):
    def setUp(self):
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 1
        COMMON._last_title_check_at = None

    def tearDown(self):
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_gate_until = 0.0
        SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._recognition_screen_snapshot = None
        COMMON._last_title_check_at = None

    @staticmethod
    def _make_option_ctx(frames: list[np.ndarray], *, ocr_fn, clicks: list):
        idx = [0]

        def screencap():
            cur = frames[min(idx[0], len(frames) - 1)]
            idx[0] += 1
            return cur

        controller = NS(
            post_screencap=lambda: NS(wait=lambda: NS(get=screencap)),
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        )
        ctx = NS(
            tasker=NS(stopping=False, controller=controller),
            run_recognition=ocr_fn,
            get_node_data=lambda _n: {},
        )
        return ctx, idx

    def test_exits_in_two_frames_even_when_lesson_header_persists_into_dialogue_or_sleepy(self):
        # 复现 Run #2 两次 4.5s 死等：点击后画面切入对白/眠気提示，但左上「授業」白底标题仍在屏
        f_opts = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_lesson_bars(f_opts, mode="white", with_header_panel=True)

        f_dialogue = np.full((1280, 720, 3), 150, dtype=np.uint8)
        f_dialogue[40:155, 32:192] = (240, 240, 240)   # 左上「授業」白底标题残留
        f_dialogue[310:420, 180:540] = (90, 90, 110)  # 非全白弹窗
        self.assertTrue(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._frame_region_changed(f_opts, f_dialogue))

        header_ocr_calls = [0]
        row_ocr_calls = [0]

        def run_rec(node, _img, pipeline_override=None):
            param = (pipeline_override or {}).get(node, {})
            roi = param.get("roi")
            if roi == [30, 35, 150, 115]:
                header_ocr_calls[0] += 1
                return NS(hit=True, filtered_results=[NS(text="授業", box=[45, 55, 80, 40], score=0.99)])
            if roi == [40, 650, 550, 300]:
                row_ocr_calls[0] += 1
                return NS(
                    hit=True,
                    all_results=[NS(text="ダンストレーナー", box=[56, 907, 254, 38], score=0.99)],
                    filtered_results=[NS(text="ダンストレーナー", box=[56, 907, 254, 38], score=0.99)],
                )
            return NS(hit=False, filtered_results=[])

        frames = [f_opts, f_opts, f_dialogue, f_dialogue, f_dialogue]
        clicks: list[tuple[int, int]] = []
        ctx, idx = self._make_option_ctx(frames, ocr_fn=run_rec, clicks=clicks)
        view = {"schedule": {"lesson1_category": "好调"}}

        with _virtual_clock(100.0) as clock, patch.object(COMMON, "_safe_profession_view", return_value=view):
            t0 = clock[0]
            ok = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFOptionFlag"))
            elapsed = clock[0] - t0

        self.assertTrue(ok)
        self.assertEqual(clicks, [(360, 700), (360, 700)])
        # 2 帧离页即退出（含首击后基准刷新截屏，总耗时约 1.18s，远低于旧 bug 的 ~5.4s 硬超时，OCR 仅 2 轮而非 15 轮）
        self.assertLess(elapsed, 2.0)
        self.assertEqual(idx[0], 5)
        self.assertEqual(header_ocr_calls[0], 2)
        self.assertEqual(row_ocr_calls[0], 2)

    def test_dual_gate_blocks_premature_exit_when_unchanged_or_single_frame_flicker(self):
        f_opts = np.full((1280, 720, 3), 60, dtype=np.uint8)
        _paint_lesson_bars(f_opts, mode="white", with_header_panel=True)

        # 区域未变化但属性标瞬间遮挡导致行检漏检
        f_unchanged_miss = f_opts.copy()
        f_unchanged_miss[665:935, 85:115] = (60, 60, 60)
        self.assertFalse(SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._frame_region_changed(f_opts, f_unchanged_miss))

        # 变化帧（含残留授業标题）
        f_exit = np.full((1280, 720, 3), 165, dtype=np.uint8)
        f_exit[40:155, 32:192] = (240, 240, 240)
        f_exit[310:420, 180:540] = (90, 90, 110)

        def run_rec(node, _img, pipeline_override=None):
            roi = ((pipeline_override or {}).get(node, {})).get("roi")
            if roi == [30, 35, 150, 115]:
                return NS(hit=True, filtered_results=[NS(text="授業", box=[45, 55, 80, 40], score=0.99)])
            return NS(hit=False, filtered_results=[])

        # 序列：稳定2帧 -> 2帧未变假缺失(不退) -> 1帧变化闪烁(missing=1) -> 回到选项条(missing归0) -> 连续2帧真变化离页
        frames = [
            f_opts, f_opts,
            f_unchanged_miss, f_unchanged_miss,
            f_exit, f_opts,
            f_exit, f_exit,
        ]
        clicks: list[tuple[int, int]] = []
        ctx, idx = self._make_option_ctx(frames, ocr_fn=run_rec, clicks=clicks)
        view = {"schedule": {"lesson1_category": "集中"}}

        with _virtual_clock(200.0), patch.object(COMMON, "_safe_profession_view", return_value=view):
            ok = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFOptionFlag"))

        self.assertTrue(ok)
        self.assertEqual(clicks, [(360, 800), (360, 800)])
        self.assertEqual(idx[0], 8)

    def test_ocr_broken_bars_still_detected_and_retried_without_false_exit(self):
        # 紫幕长文案切裂像素条时，_detect_option_rows 仍靠 OCR 3 行兜底识别并触发有界补点
        f_broken = np.full((1280, 720, 3), 50, dtype=np.uint8)
        _paint_lesson_bars(f_broken, mode="ocr_broken", with_header_panel=True)
        f_exit = np.full((1280, 720, 3), 170, dtype=np.uint8)
        f_exit[40:155, 32:192] = (240, 240, 240)
        f_exit[310:420, 180:540] = (90, 90, 110)

        def run_rec(node, img, pipeline_override=None):
            roi = ((pipeline_override or {}).get(node, {})).get("roi")
            if roi == [30, 35, 150, 115]:
                return NS(hit=True, filtered_results=[NS(text="授業", box=[45, 55, 80, 40], score=0.99)])
            if roi == [40, 650, 550, 300] and int(img[10, 10, 0]) == 50:
                rows = [
                    NS(text="ボーカルを大きく伸ばす", box=[80, 684, 340, 32], score=0.96),
                    NS(text="ダンスを大きく伸ばす", box=[80, 784, 340, 32], score=0.96),
                    NS(text="ビジュアルを大きく伸ばす", box=[80, 884, 360, 32], score=0.96),
                ]
                return NS(hit=True, all_results=rows, filtered_results=rows)
            return NS(hit=False, filtered_results=[])

        frames = [f_broken, f_broken, f_broken, f_broken, f_broken, f_exit, f_exit]
        clicks: list[tuple[int, int]] = []
        ctx, idx = self._make_option_ctx(frames, ocr_fn=run_rec, clicks=clicks)
        view = {"schedule": {"lesson1_category": "不限"}}

        with _virtual_clock(300.0), patch.object(COMMON, "_safe_profession_view", return_value=view):
            ok = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto().run(ctx, NS(node_name="ProduceHIF__ProduceHIFOptionFlag"))

        self.assertTrue(ok)
        # 初始双击（含首击后基准刷新截屏）+ 滞留补点第 3 击，随后双帧离页
        self.assertEqual(len(clicks), 3)
        self.assertEqual(idx[0], 7)


class ClickRecoBoxBrightOrangeEnabledTest(unittest.TestCase):
    def setUp(self):
        COMMON._last_title_check_at = None

    def tearDown(self):
        COMMON._last_title_check_at = None

    @staticmethod
    def _frame_with_template(tpl: np.ndarray, *, box_xy=(314, 1129), dim_scale: float = 1.0) -> tuple[np.ndarray, list[int]]:
        frame = np.full((1280, 720, 3), 245, dtype=np.uint8)
        frame[:300, :] = (50, 45, 70)
        x, y = box_xy
        h, w = tpl.shape[:2]
        patch = tpl.copy()
        if dim_scale != 1.0:
            # 模拟实机禁用态压暗按钮（BGR 约 (82, 114, 185)，R<=195，同时保留白字轮廓）
            b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
            is_white = (b > 180) & (g > 180) & (r > 180)
            dimmed = np.clip(patch.astype(np.float32) * dim_scale, 0, 255).astype(np.uint8)
            dimmed[~is_white, 0] = np.clip(dimmed[~is_white, 0].astype(np.int16) + 28, 0, 255).astype(np.uint8)
            patch = dimmed
        frame[y:y + h, x:x + w] = patch
        return frame, [x, y, w, h]

    @staticmethod
    def _make_ctx(frame, *, reverify_hit: bool = True, fresh_box=None, clicks: list, cleared: list):
        controller = NS(
            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame)),
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        )
        return NS(
            tasker=NS(stopping=False, controller=controller),
            run_recognition=lambda _node, _img, pipeline_override=None: NS(hit=reverify_hit, box=fresh_box),
            clear_hit_count=cleared.append,
        )

    def test_real_next_and_ok_templates_enabled_vs_dimmed_disabled(self):
        cls = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto
        for tpl_rel, xy in (
            ("next.png", (314, 1129)),
            ("produce/ok.png", (273, 1130)),
            ("hif/produce/ok_1.png", (280, 1130)),
        ):
            tpl = _load_template(tpl_rel)
            with self.subTest(tpl=tpl_rel):
                enabled_frame, box = self._frame_with_template(tpl, box_xy=xy, dim_scale=1.0)
                dimmed_frame, _ = self._frame_with_template(tpl, box_xy=xy, dim_scale=0.74)
                self.assertTrue(cls._is_bright_orange_enabled(enabled_frame, box))
                self.assertFalse(cls._is_bright_orange_enabled(dimmed_frame, box))

        # 灰显禁用按钮在真实底图上必须拒判
        gray_frame = np.full((1280, 720, 3), 240, dtype=np.uint8)
        gray_frame[:200, :] = (40, 40, 60)
        gray_frame[1129:1190, 314:403] = (145, 145, 145)
        self.assertFalse(cls._is_bright_orange_enabled(gray_frame, [314, 1129, 89, 61]))

        # 1080x1920 高分 9:16 帧经 720p 归一化后与 MaaFramework 720p 逻辑 box 准确区分亮橙与变暗禁用态
        next_tpl = _load_template("next.png")
        hi_enabled_720, box_720 = self._frame_with_template(next_tpl, box_xy=(314, 1129), dim_scale=1.0)
        hi_dimmed_720, _ = self._frame_with_template(next_tpl, box_xy=(314, 1129), dim_scale=0.74)
        hi_enabled = cv2.resize(hi_enabled_720, (1080, 1920))
        hi_dimmed = cv2.resize(hi_dimmed_720, (1080, 1920))
        self.assertTrue(cls._is_bright_orange_enabled(hi_enabled, box_720))
        self.assertFalse(cls._is_bright_orange_enabled(hi_dimmed, box_720))

    def test_click_reco_box_blocks_dimmed_end_next_and_event_result_but_allows_bright_and_blue_gen(self):
        action = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto()
        next_tpl = _load_template("next.png")
        enabled_end, box_end = self._frame_with_template(next_tpl, box_xy=(314, 1129), dim_scale=1.0)
        dimmed_end, _ = self._frame_with_template(next_tpl, box_xy=(314, 1129), dim_scale=0.74)
        enabled_evt, box_evt = self._frame_with_template(next_tpl, box_xy=(331, 1103), dim_scale=1.0)
        dimmed_evt, _ = self._frame_with_template(next_tpl, box_xy=(331, 1103), dim_scale=0.74)

        with patch.object(COMMON.time, "sleep", return_value=None):
            # 1) 变暗禁用态 ProduceEndNext（复现 18:28:14）-> 跳过点击且不清零 Click_1
            clicks, cleared = [], []
            ctx = self._make_ctx(dimmed_end, reverify_hit=True, fresh_box=box_end, clicks=clicks, cleared=cleared)
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceEndNext", box=box_end)))
            self.assertEqual(clicks, [])
            self.assertEqual(cleared, [])

            # 2) 亮橙启用态 ProduceEndNext -> 正常点击并清零 Click_1
            clicks, cleared = [], []
            ctx = self._make_ctx(enabled_end, reverify_hit=True, fresh_box=box_end, clicks=clicks, cleared=cleared)
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceEndNext", box=box_end)))
            self.assertEqual(clicks, [(314 + 89 // 2, 1129 + 61 // 2)])
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])

            # 3) 变暗禁用态 ProduceEventResultButton（复现 18:28:54）-> 跳过点击；亮橙态正常点击
            clicks, cleared = [], []
            ctx = self._make_ctx(dimmed_evt, clicks=clicks, cleared=cleared)
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceEventResultButton", box=box_evt)))
            self.assertEqual(clicks, [])
            self.assertEqual(cleared, [])

            clicks, cleared = [], []
            ctx = self._make_ctx(enabled_evt, clicks=clicks, cleared=cleared)
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceEventResultButton", box=box_evt)))
            self.assertEqual(clicks, [(331 + 89 // 2, 1103 + 61 // 2)])
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])

            # 4) 蓝色「生成」按钮（ProduceGeneration）绝不受亮橙门禁误拦
            blue_gen = np.full((1280, 720, 3), 40, dtype=np.uint8)
            blue_gen[945:1005, 310:410] = (230, 175, 70)  # 蓝青色圆钮
            clicks, cleared = [], []
            ctx = self._make_ctx(blue_gen, reverify_hit=True, fresh_box=[310, 945, 100, 60], clicks=clicks, cleared=cleared)
            self.assertTrue(action.run(ctx, NS(node_name="ProduceHIF__ProduceGeneration", box=[310, 945, 100, 60])))
            self.assertEqual(clicks, [(360, 975)])
            self.assertEqual(cleared, ["ProduceHIF__Click_1"])

    def test_bright_orange_check_passes_non_array_stubs_and_rejects_flat_or_non_9_16_arrays(self):
        cls = SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto
        stub_cls = STUB_SCHEDULE.ProduceHIF__ProduceHIFClickRecoBoxAuto
        box = [314, 1129, 89, 61]
        for stub_img in (None, object(), "fake_img", NS(shape=(1280, 720, 3))):
            self.assertTrue(cls._is_bright_orange_enabled(stub_img, box), type(stub_img))
            self.assertTrue(stub_cls._is_bright_orange_enabled(stub_img, box), type(stub_img))
        for flat_or_invalid in (
            np.zeros((1280, 720, 3), dtype=np.uint8),
            np.full((1280, 720, 3), 255, dtype=np.uint8),
            np.full((1280, 720, 3), 128, dtype=np.uint8),
            np.zeros((400, 400, 3), dtype=np.uint8),
            np.zeros((720, 1280, 3), dtype=np.uint8),
        ):
            self.assertFalse(cls._is_bright_orange_enabled(flat_or_invalid, box), flat_or_invalid.shape)
            self.assertFalse(stub_cls._is_bright_orange_enabled(flat_or_invalid, box), flat_or_invalid.shape)


if __name__ == "__main__":
    unittest.main()
