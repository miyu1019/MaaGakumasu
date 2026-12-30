"""中场商店零时序风险减负测试：0 点击视觉预筛、已选中复用、买后免重扫兄弟格与刷新费用门禁。"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import drink_vision, strategy_v2  # noqa: E402
from tests.test_hif_behavior import STUB_MODULES, load_action_package  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DRINKS = _MODS["drinks"]
SHOP = _MODS["shop"]

Consult = SHOP.ProduceHIF__ProduceHIFConsultAuto

CATALOG_DIR = ROOT / "extensions" / "hif" / "catalog"
_RESOURCE_ROOT = ROOT / "assets" / "resource" if (ROOT / "assets" / "resource").is_dir() else ROOT / "resource"
DRINK_ICON_DIR = _RESOURCE_ROOT / "base" / "image" / "hif" / "hif_drink_icons"


def _write_v2_strategy(
    root: pathlib.Path,
    *,
    profession: str = "集中",
    custom_shop: dict | None = None,
    drinks: dict | None = None,
) -> pathlib.Path:
    doc = strategy_v2.blank_strategy_v2()
    if custom_shop:
        doc["professions"][profession]["schedule"]["custom_shop"].update(custom_shop)
    if drinks:
        doc["professions"][profession]["drinks"].update(drinks)
    path = root / "config" / "hif" / "strategy_v2.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _make_interval_shelf_frame(
    slot_drinks: tuple[str | None, str | None],
    *,
    by_name: dict[str, dict],
    bar_drinks: list[str | None] | None = None,
    size: tuple[int, int] = (720, 1280),
) -> np.ndarray:
    """构造合成中场商店帧：在下排右两格 (437,757)/(597,757) 绘制 126×126 真实饮料图标，左下绘制持饮栏。"""
    width, height = size
    frame = np.full((height, width, 3), 132, dtype=np.uint8)
    half = Consult.SLOT_BOX_HALF
    if (width, height) == (720, 1280):
        for pos, name in zip(Consult.CUSTOM_END_DRINK_SLOTS, slot_drinks):
            if not name:
                continue
            raw = cv2.imread(str(DRINK_ICON_DIR / f"{by_name[name]['id']}.webp"))
            assert raw is not None, name
            x0, y0 = pos[0] - half, pos[1] - half
            frame[y0 : y0 + half * 2, x0 : x0 + half * 2] = cv2.resize(raw, (half * 2, half * 2))
        for sx, item in zip(drink_vision.BAR_SLOT_XS, bar_drinks or [None, None, None, None]):
            x0 = sx + drink_vision.BAR_SLOT_INSET
            y0 = drink_vision.NONBATTLE_BAR_SLOT_Y + drink_vision.BAR_SLOT_INSET
            if item is None:
                cv2.circle(frame, (x0 + 32, y0 + 32), 24, (148, 148, 148), -1)
            else:
                raw = cv2.imread(str(DRINK_ICON_DIR / f"{by_name[item]['id']}.webp"))
                assert raw is not None, item
                inner = cv2.resize(raw, (96, 96))[12:84, 12:84]
                frame[y0 : y0 + 64, x0 : x0 + 64] = cv2.resize(inner, (64, 64))
    return frame


def _make_context(profession_hit: int = 2, run_recognition=None):
    return NS(
        tasker=NS(
            stopping=False,
            controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
            ),
        ),
        get_node_data=lambda name: (
            {"max_hit": profession_hit} if name == "ProduceHIF__ProduceHIFProfessionFlag" else None
        ),
        run_recognition=run_recognition or (lambda *_a, **_k: NS(hit=False, filtered_results=[])),
    )


class IntervalShopPrescreenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = json.loads((CATALOG_DIR / "hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {d["name"]: d for d in catalog}

    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        COMMON.clear_last_good_strategy_cache()
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(COMMON.clear_last_good_strategy_cache)

    def test_low_fps_timing_constants_unchanged(self):
        """低帧率红线：禁止缩短商店详情/交易后/刷新盲等常量。"""
        self.assertEqual(Consult.DRINK_DETAIL_WAIT, 1.5)
        self.assertEqual(Consult.CUSTOM_END_POST_EXCHANGE_DELAY, 3.0)
        self.assertEqual(Consult.CUSTOM_END_DRINK_SLOTS, [(437, 757), (597, 757)])
        self.assertEqual(Consult.CUSTOM_END_REFRESH_COST_ROI, [74, 1091, 104, 36])

    def test_prescreen_skips_non_target_and_capped_with_zero_clicks_but_always_ocr_verifies_targets(self):
        """720p 货架：高置信非目标与已达上限 0 点击跳过并记名；命中目标必须点击 OCR 复核绝不盲买。"""
        # 1) 两格均为非目标 -> 0 次 _read_shop_drink
        frame_non_targets = _make_interval_shelf_frame(
            ("スタミナ爆発ドリンク", "ミックススムージー"), by_name=self.by_name
        )
        action = Consult()
        action._read_shop_drink = Mock(side_effect=AssertionError("高置信非目标不应点击进详情"))
        with patch.object(SHOP.logger, "debug", create=True) as debug_log, \
                patch.object(SHOP.logger, "info", create=True) as info_log:
            chosen = action._select_priority_shop_drink(
                _make_context(),
                action.CUSTOM_END_DRINK_SLOTS,
                ["初星黒酢", "ブーストエキス", "センブリソーダ"],
                available_points=300,
                is_pre_battle2=True,
                prescreen_image=frame_non_targets,
            )
        self.assertIsNone(chosen)
        logged = [str(call.args[0]) for call in debug_log.call_args_list]
        self.assertTrue(any("スタミナ爆発ドリンク" in m and "0点击跳过" in m for m in logged), logged)
        self.assertTrue(any("ミックススムージー" in m and "0点击跳过" in m for m in logged), logged)
        self.assertEqual(info_log.call_args_list, [])

        # 2) 左格非目标、右格目标 -> 左格 0 点击跳过，右格必须点击 OCR 复核且免复点重读
        frame_mixed = _make_interval_shelf_frame(
            ("初星スペシャル青汁", "初星黒酢"), by_name=self.by_name
        )
        action2 = Consult()
        reads = []
        action2._read_shop_drink = lambda _c, pos, idx: (
            reads.append((idx, pos)) or ("初星黒酢", frame_mixed)
        )
        action2._read_slot_price = lambda _c, _img, _pos: 100
        chosen2 = action2._select_priority_shop_drink(
            _make_context(),
            action2.CUSTOM_END_DRINK_SLOTS,
            ["初星黒酢", "ブーストエキス"],
            available_points=300,
            is_pre_battle2=True,
            prescreen_image=frame_mixed,
        )
        self.assertEqual(chosen2, "初星黒酢")
        self.assertEqual(reads, [(1, action2.CUSTOM_END_DRINK_SLOTS[1])])

        # 3) 目标已达 pre_battle2_max 上限（含 cap=0）-> 0 点击跳过并记名与上限
        frame_capped = _make_interval_shelf_frame(("初星湯", "初星黒酢"), by_name=self.by_name)
        drinks_view = {
            "drink_limits_by_name": {
                "初星湯": {"max": 3, "pre_battle2_max": 0},
                "初星黒酢": {"max": 1, "pre_battle2_max": 1},
            }
        }
        action3 = Consult()
        action3._read_shop_drink = Mock(side_effect=AssertionError("已达上限饮料不应点击进详情"))
        with patch.object(SHOP.logger, "debug", create=True) as debug_log3, \
                patch.object(SHOP.logger, "info", create=True) as info_log3:
            chosen3 = action3._select_priority_shop_drink(
                _make_context(),
                action3.CUSTOM_END_DRINK_SLOTS,
                ["初星湯", "初星黒酢"],
                available_points=300,
                held_counts={"初星黒酢": 1},
                drinks_view=drinks_view,
                is_pre_battle2=True,
                prescreen_image=frame_capped,
            )
        self.assertIsNone(chosen3)
        logged3 = [str(call.args[0]) for call in debug_log3.call_args_list]
        self.assertTrue(any("初星湯" in m and "0/上限 0" in m and "0点击" in m for m in logged3), logged3)
        self.assertTrue(any("初星黒酢" in m and "1/上限 1" in m and "0点击" in m for m in logged3), logged3)
        self.assertEqual(info_log3.call_args_list, [])

    def test_prescreen_respects_fallback_buy_disabled_collision_low_confidence_and_non_720p(self):
        """兜底候选、高碰撞目标伙伴、低分/低分差、非 720p 与测试桩一律照旧点击 OCR 复核。"""
        slots = Consult.CUSTOM_END_DRINK_SLOTS

        # 1) fallback_buy=True：禁用格 0 点击跳过，可用兜底格必须点击 OCR 复核
        frame_fb = _make_interval_shelf_frame(("センブリソーダ", "初星水"), by_name=self.by_name)
        action_fb = Consult()
        reads_fb = []
        action_fb._read_shop_drink = lambda _c, pos, idx: (
            reads_fb.append(idx) or ("初星水", frame_fb)
        )
        chosen_fb = action_fb._select_priority_shop_drink(
            _make_context(),
            slots,
            ["初星黒酢"],
            available_points=300,
            is_pre_battle2=True,
            fallback_buy=True,
            profession="集中",
            disabled_names=["センブリソーダ"],
            prescreen_image=frame_fb,
        )
        self.assertEqual(chosen_fb, "初星水")
        self.assertEqual(reads_fb, [1])

        # 2) 碰撞对目标保护：货架为 烏龍茶，目标含碰撞伙伴 ほうじ茶 -> 禁止 0 点击跳过
        frame_col = _make_interval_shelf_frame(("烏龍茶", "スタミナ爆発ドリンク"), by_name=self.by_name)
        action_col = Consult()
        reads_col = []
        action_col._read_shop_drink = lambda _c, pos, idx: (
            reads_col.append(idx) or ("烏龍茶", frame_col)
        )
        self.assertIsNone(
            action_col._select_priority_shop_drink(
                _make_context(),
                slots,
                ["ほうじ茶"],
                available_points=300,
                is_pre_battle2=True,
                prescreen_image=frame_col,
            )
        )
        # slot 0 (烏龍茶) 命中碰撞保护必须点击，slot 1 (スタミナ爆発ドリンク) 非碰撞非目标仍 0 点击跳过
        self.assertEqual(reads_col, [0])

        # 3) 低分 / 低分差 / 目标近分 -> 禁止 0 点击跳过
        frame_any = _make_interval_shelf_frame(("初星水", "烏龍茶"), by_name=self.by_name)
        for mock_ret in (
            (None, [(0.78, "初星水"), (0.70, "烏龍茶")]),
            ("初星水", [(0.83, "初星水"), (0.50, "烏龍茶")]),
            ("初星水", [(0.90, "初星水"), (0.83, "烏龍茶")]),
            ("初星水", [(0.88, "初星水"), (0.73, "初星黒酢")]),
        ):
            with self.subTest(mock_ret=mock_ret):
                action_low = Consult()
                reads_low = []
                action_low._read_shop_drink = lambda _c, pos, idx: (
                    reads_low.append(idx) or ("初星水", frame_any)
                )
                with patch.object(drink_vision, "match_square_drink_icon", return_value=mock_ret):
                    action_low._select_priority_shop_drink(
                        _make_context(),
                        slots,
                        ["初星黒酢"],
                        available_points=300,
                        is_pre_battle2=True,
                        prescreen_image=frame_any,
                    )
                self.assertEqual(reads_low, [0, 1])

        # 4) 非 720p 图像与测试桩 -> 不触发视觉预筛，照旧逐格点击 OCR
        for bad_img in (
            object(),
            NS(shape=(1280, 720, 3)),
            _make_interval_shelf_frame((None, None), by_name=self.by_name, size=(1080, 1920)),
            _make_interval_shelf_frame((None, None), by_name=self.by_name, size=(1280, 720)),
        ):
            with self.subTest(bad_type=type(bad_img).__name__, shape=getattr(bad_img, "shape", None)):
                action_bad = Consult()
                reads_bad = []
                action_bad._read_shop_drink = lambda _c, pos, idx: (
                    reads_bad.append(idx) or ("初星水", object())
                )
                with patch.object(
                    drink_vision,
                    "match_square_drink_icon",
                    side_effect=AssertionError("非 720p 或测试桩不得调用图标预筛"),
                ):
                    action_bad._select_priority_shop_drink(
                        _make_context(),
                        slots,
                        ["初星黒酢"],
                        available_points=300,
                        is_pre_battle2=True,
                        prescreen_image=bad_img,
                    )
                self.assertEqual(reads_bad, [0, 1])

    def test_wait_shop_points_records_settled_frame_for_prescreen(self):
        """低帧率防串帧：刷新后 _wait_shop_points 记录稳定余额帧，预筛使用稳定帧而非首帧旧图。"""
        stale_frame = _make_interval_shelf_frame(
            ("スタミナ爆発ドリンク", "ミックススムージー"), by_name=self.by_name
        )
        settled_frame = _make_interval_shelf_frame(
            ("初星スペシャル青汁", "初星黒酢"), by_name=self.by_name
        )
        action = Consult()
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_fallback_buy_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._v2_drinks_view = lambda _c: ("集中", None)

        # 首帧返回旧货架（余额滚动 580），后两帧返回稳定新货架（余额 570、570）
        cap_seq = iter([stale_frame, settled_frame, settled_frame, settled_frame, settled_frame])
        pts_seq = iter([580, 570, 570])
        reads = []
        bought = []
        action._read_shop_points = lambda _c, _img, interval=False: next(pts_seq, 570)
        action._read_shop_drink = lambda _c, pos, idx: (
            reads.append((idx, pos)) or ("初星黒酢", settled_frame)
        )
        action._read_slot_price = lambda _c, _img, _pos: 100
        action._click_ocr_or_fallback = lambda _c, _img, _roi, _exp, _fb, label, **_k: (
            bought.append("初星黒酢") if label == "交换する" else None
        )
        action._confirm_custom_end_exchange = lambda _c: True
        action._wait_after_custom_end_exchange = lambda _c: False  # 买完即退出循环验证本轮行为

        ctx = _make_context()
        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: next(cap_seq, settled_frame)), \
                patch.object(COMMON.time, "sleep"):
            action.buy_custom_end_drinks(ctx)

        # 若误用 stale_frame，两格会被误判全非目标而漏买；使用 settled_frame 必跳过左格并买入右格初星黒酢
        self.assertEqual(bought, ["初星黒酢"])
        self.assertEqual(reads, [(1, action.CUSTOM_END_DRINK_SLOTS[1])])


class SelectedSlotReuseTest(unittest.TestCase):
    def test_reuses_last_clicked_slot_without_reclick_for_priority_and_fallback(self):
        """已选中格免冗余复点：命中刚点中且确认详情的最后一格时直接复用，不再二次调用 _read_shop_drink。"""
        slots = Consult.CUSTOM_END_DRINK_SLOTS

        # 1) 扫完第 1 格再点第 2 格命中第 2 格 -> 仅 2 次读格，不复点第 2 格
        action = Consult()
        calls = []
        names = {slots[0]: "厳選初星マキアート", slots[1]: "初星黒酢"}
        action._read_shop_drink = lambda _c, pos, _i: (calls.append(pos) or names[pos], object())
        chosen = action._select_priority_shop_drink(None, slots, ["初星黒酢"])
        self.assertEqual(chosen, "初星黒酢")
        self.assertEqual(calls, [slots[0], slots[1]])
        self.assertEqual(action._last_chosen_pos, slots[1])

        # 2) 兜底购饮命中最后一格 -> 同样复用当前选中态
        action_fb = Consult()
        calls_fb = []
        names_fb = {slots[0]: "初星水", slots[1]: "初星ホエイプロテイン"}
        action_fb._read_shop_drink = lambda _c, pos, _i: (calls_fb.append(pos) or names_fb[pos], object())
        chosen_fb = action_fb._select_priority_shop_drink(
            None, slots, [], fallback_buy=True, profession="集中"
        )
        self.assertEqual(chosen_fb, "初星ホエイプロテイン")
        self.assertEqual(calls_fb, [slots[0], slots[1]])

        # 3) 命中第 1 格且第 2 格也被点过 -> 当前选中为第 2 格，必须复点第 1 格
        action_re = Consult()
        calls_re = []
        names_re = {slots[0]: "初星黒酢", slots[1]: "センブリソーダ"}
        action_re._read_shop_drink = lambda _c, pos, _i: (calls_re.append(pos) or names_re[pos], object())
        chosen_re = action_re._select_priority_shop_drink(None, slots, ["初星黒酢", "センブリソーダ"])
        self.assertEqual(chosen_re, "初星黒酢")
        self.assertEqual(calls_re, [slots[0], slots[1], slots[0]])

    def test_failed_reselect_invalidates_last_selected_before_falling_back_to_second_candidate(self):
        """首选复选失败会破坏原选中态，切换次优候选时必须重新点击确认，不能误复用旧选中。"""
        slots = Consult.CUSTOM_END_DRINK_SLOTS
        action = Consult()
        calls = []

        def read(_c, pos, _i):
            calls.append(pos)
            if pos == slots[0]:
                # 第 1 次扫描命中，第 2 次复选失败
                return ("初星黒酢", object()) if calls.count(pos) == 1 else ("", None)
            return ("センブリソーダ", object())

        action._read_shop_drink = read
        chosen = action._select_priority_shop_drink(None, slots, ["初星黒酢", "センブリソーダ"])
        self.assertEqual(chosen, "センブリソーダ")
        # 顺序：扫 slot0 -> 扫 slot1 -> 复选 slot0 失败(清选中态) -> 重新点选 slot1 确认
        self.assertEqual(calls, [slots[0], slots[1], slots[0], slots[1]])

    def test_failed_scan_after_candidate_clears_last_selected(self):
        """候选格之后若下一格 _read_shop_drink 返回空，须清除选中缓存并复选原候选格。"""
        slots = Consult.CUSTOM_END_DRINK_SLOTS
        action = Consult()
        calls = []

        def read(_c, pos, _i):
            calls.append(pos)
            return ("初星黒酢", object()) if pos == slots[0] else ("", None)

        action._read_shop_drink = read
        self.assertEqual(action._select_priority_shop_drink(None, slots, ["初星黒酢"]), "初星黒酢")
        self.assertEqual(calls, [slots[0], slots[1], slots[0]])


class SiblingRescanSkipTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = json.loads((CATALOG_DIR / "hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {d["name"]: d for d in catalog}

    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        COMMON.clear_last_good_strategy_cache()
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(COMMON.clear_last_good_strategy_cache)

    def test_skips_sibling_rescan_when_sibling_confirmed_non_target_even_without_prescreen(self):
        """买完 1 格后若另一兄弟格已确认非目标且无兜底，直接免重扫进刷新（纯 OCR 测试桩路径亦生效）。"""
        action = Consult()
        slots = action.CUSTOM_END_DRINK_SLOTS
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_fallback_buy_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._v2_drinks_view = lambda _c: ("集中", None)

        shelves = [
            {slots[0]: "センブリソーダ", slots[1]: "初星スペシャル青汁"},
            {slots[0]: "烏龍茶", slots[1]: "初星水"},
        ]
        shelf_idx = [0]
        points_state = [300]
        reads = []
        bought = []
        refreshes = []

        def fake_read(_c, pos, idx):
            reads.append((shelf_idx[0], idx))
            name = shelves[shelf_idx[0]].get(pos, "")
            return (name, object()) if name else ("", None)

        def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_k):
            if label == "交换する":
                pos = action._last_chosen_pos
                bought.append(shelves[shelf_idx[0]].pop(pos))
                points_state[0] -= 75

        def fake_click(_c, pos, delay=None):
            if pos == action.CUSTOM_END_REFRESH_POS:
                self.assertEqual(delay, action.CUSTOM_END_REFRESH_CLICK_DELAY)
                refreshes.append(shelf_idx[0])
                shelf_idx[0] += 1
                points_state[0] -= 20
                if shelf_idx[0] >= len(shelves):
                    points_state[0] = 20  # 结束循环

        action._read_shop_drink = fake_read
        action._wait_shop_points = lambda _c, _img, interval=False: points_state[0]
        action._read_slot_price = lambda _c, _img, _pos: 75
        action._click_ocr_or_fallback = fake_exchange
        action._confirm_custom_end_exchange = lambda _c: True
        action._wait_after_custom_end_exchange = lambda _c: True
        action._click = fake_click

        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["センブリソーダ"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action.buy_custom_end_drinks(_make_context())

        self.assertEqual(bought, ["センブリソーダ"])
        self.assertEqual(refreshes, [0, 1])
        # 第 0 轮买完 slot0 后不再重扫第 0 轮 slot0/slot1，直接刷新进入第 1 轮！
        self.assertEqual([r for r in reads if r[0] == 0], [(0, 0), (0, 1), (0, 0)])

    def test_skips_sibling_when_post_buy_reaches_cap_but_rescans_when_sibling_is_buyable_or_fallback(self):
        """同货架买后兄弟格因持饮上限满（含同种双瓶）免重扫；兄弟格仍为目标或可用兜底时照常重扫购买。"""
        slots = Consult.CUSTOM_END_DRINK_SLOTS

        # 1) 两格均为 初星黒酢 且上限 1 -> 买第 1 格后第 2 格触达 1/1，免重扫且因全满停止不刷新
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"custom_end_buy_drink": True, "drink_fallback_buy": False},
                drinks={"shop_buy_drink_ids": [22], "drink_limits": {"22": {"max": 1}}},
            )
            action = Consult()
            reads = []
            bought = []
            action._read_shop_drink = lambda _c, pos, idx: (reads.append(idx) or ("初星黒酢", object()))
            action._wait_shop_points = lambda _c, _img, interval=False: 300
            action._read_slot_price = lambda _c, _img, _pos: 100
            action._click_ocr_or_fallback = lambda _c, _img, _roi, _exp, _fb, label, **_k: (
                bought.append("初星黒酢") if label == "交换する" else None
            )
            action._confirm_custom_end_exchange = lambda _c: True
            action._wait_after_custom_end_exchange = lambda _c: True
            action._click = Mock(side_effect=AssertionError("全满时不应刷新"))
            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
                action.buy_custom_end_drinks(_make_context())
            self.assertEqual(bought, ["初星黒酢"])
            self.assertEqual(reads, [0, 1, 0])

        # 2) fallback_buy=True 且兄弟格是可用兜底（初星水）-> 买完目标后必须重扫并买下兜底兄弟格
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"custom_end_buy_drink": True, "drink_fallback_buy": True},
                drinks={"shop_buy_drink_ids": [22]},
            )
            action2 = Consult()
            shelf = {slots[0]: "初星黒酢", slots[1]: "初星水"}
            points = [200]
            bought2 = []

            def read2(_c, pos, _idx):
                name = shelf.get(pos, "")
                return (name, object()) if name else ("", None)

            def exch2(_c, _img, _roi, _exp, _fb, label, **_k):
                if label == "交换する":
                    bought2.append(shelf.pop(action2._last_chosen_pos))
                    points[0] -= 80

            action2._read_shop_drink = read2
            action2._wait_shop_points = lambda _c, _img, interval=False: points[0]
            action2._read_slot_price = lambda _c, _img, _pos: 80
            action2._click_ocr_or_fallback = exch2
            action2._confirm_custom_end_exchange = lambda _c: True
            action2._wait_after_custom_end_exchange = lambda _c: True
            action2._click = Mock(side_effect=AssertionError("余额不足 50P 后不应刷新"))
            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
                action2.buy_custom_end_drinks(_make_context())
            self.assertEqual(bought2, ["初星黒酢", "初星水"])

        # 3) 买完第 4 瓶满栏时即使兄弟格非目标也直接停止，不刷也不重扫
        action3 = Consult()
        action3._buy_custom_end_drinks_enabled = lambda _c: True
        action3._drink_fallback_buy_enabled = lambda _c: False
        action3._drink_reserve_points = lambda _c: 0
        action3._v2_drinks_view = lambda _c: ("集中", None)
        bar_full_state = [False]
        action3._read_shop_drink = lambda _c, pos, _i: (
            ("初星黒酢", object()) if pos == slots[0] else ("初星スペシャル青汁", object())
        )
        action3._wait_shop_points = lambda _c, _img, interval=False: 300
        action3._read_slot_price = lambda _c, _img, _pos: 100
        action3._click_ocr_or_fallback = lambda *_a, **_k: bar_full_state.__setitem__(0, True)
        action3._confirm_custom_end_exchange = lambda _c: True
        action3._wait_after_custom_end_exchange = lambda _c: True
        action3._click = Mock(side_effect=AssertionError("饮料栏满后不应刷新"))
        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", side_effect=lambda _img: bar_full_state[0]):
            action3.buy_custom_end_drinks(_make_context())


class RefreshCostGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = json.loads((CATALOG_DIR / "hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {d["name"]: d for d in catalog}

    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        COMMON.clear_last_good_strategy_cache()
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(COMMON.clear_last_good_strategy_cache)

    def test_read_refresh_cost_parsing_and_roi(self):
        """核验刷新费用 ROI 与多形态 OCR 解析（含全角/拆框/P前缀/异常安全回落）。"""
        action = Consult()
        seen_rois = []

        def make_ctx(results):
            def run_rec(_node, _img, pipeline_override=None):
                cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                seen_rois.append(cfg["roi"])
                return NS(hit=bool(results), filtered_results=results)

            return NS(tasker=NS(stopping=False), run_recognition=run_rec)

        cases = (
            ([NS(text="10", score=1.0, box=[104, 1095, 36, 28])], 10),
            ([NS(text="50", score=1.0, box=[103, 1095, 37, 28])], 50),
            ([NS(text="５０", score=0.98)], 50),
            ([NS(text="P 40", score=0.95)], 40),
            ([NS(text="5", score=0.99, box=[103, 1095, 18, 28]), NS(text="0", score=0.99, box=[121, 1095, 18, 28])], 50),
            ([NS(text="0", score=1.0)], None),
            ([NS(text="1000", score=1.0)], None),
            ([NS(text="50", score=0.50)], None),
            ([NS(text="50", score=float("nan"))], None),
            ([NS(text="50", score=float("inf"))], None),
            ([NS(text="50", score=float("-inf"))], None),
            ([NS(text="50", score=float("nan")), NS(text="40", score=0.95)], 40),
            ([NS(text="5", box=[80, 1095, 18, 28]), NS(text="0", box=[140, 1095, 18, 28])], None),
            ([], None),
        )
        for results, expected in cases:
            with self.subTest(expected=expected, texts=[r.text for r in results]):
                self.assertEqual(action._read_refresh_cost(make_ctx(results), object()), expected)
        self.assertTrue(seen_rois)
        self.assertTrue(all(roi == [74, 1091, 104, 36] for roi in seen_rois))
        self.assertIsNone(action._read_refresh_cost(NS(tasker=NS(stopping=False)), object()))

    def test_refresh_cost_gate_boundaries_and_fallback(self):
        """刷新 P 点门禁：综合 CUSTOM_END_MIN_POINTS 与 drink_reserve；读不出费用时安全回落刷新。"""
        cases = (
            # (points, drink_reserve, refresh_cost, expect_refresh)
            (70, 0, 50, False),     # 70 - 50 = 20 < 50（实机第 9 次白亏场景）
            (99, 0, 50, False),     # 49 < 50
            (100, 0, 50, True),     # 50 == 50，允许刷新
            (59, 0, 10, False),     # 49 < 50
            (60, 0, 10, True),      # 50 == 50
            (180, 100, 50, False),  # 130 < 150 (50 + 100)
            (199, 100, 50, False),  # 149 < 150
            (200, 100, 50, True),   # 150 == 150
            (155, 100, 10, False),  # 145 < 150
            (160, 100, 10, True),   # 150 == 150
            (70, 0, None, True),    # OCR 读不出费用时安全回落既有行为
        )
        for points, reserve, cost, expect_refresh in cases:
            with self.subTest(points=points, reserve=reserve, cost=cost, expect_refresh=expect_refresh):
                action = Consult()
                action._buy_custom_end_drinks_enabled = lambda _c: True
                action._drink_fallback_buy_enabled = lambda _c: False
                action._drink_reserve_points = lambda _c: reserve
                action._v2_drinks_view = lambda _c: ("集中", None)
                action._select_priority_shop_drink = lambda *_a: None

                pts_state = [points]
                refreshes = []

                def fake_rec(_node, _img, pipeline_override=None):
                    cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    if cfg["roi"] == action.CUSTOM_END_REFRESH_COST_ROI and cost is not None:
                        return NS(hit=True, filtered_results=[NS(text=str(cost), score=1.0, box=[103, 1095, 37, 28])])
                    return NS(hit=False, filtered_results=[])

                def fake_click(_c, pos, delay=None):
                    if pos == action.CUSTOM_END_REFRESH_POS:
                        self.assertEqual(delay, action.CUSTOM_END_REFRESH_CLICK_DELAY)
                        refreshes.append(pos)
                        pts_state[0] = 0  # 刷新一次后余额归零结束循环

                action._wait_shop_points = lambda _c, _img, interval=False: pts_state[0]
                action._click = fake_click
                ctx = _make_context(run_recognition=fake_rec)

                with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星水"]), \
                        patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                        patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                        patch.object(SHOP.logger, "info", create=True) as info_log:
                    action.buy_custom_end_drinks(ctx)

                if expect_refresh:
                    self.assertEqual(refreshes, [action.CUSTOM_END_REFRESH_POS])
                else:
                    self.assertEqual(refreshes, [])
                    self.assertTrue(
                        any(
                            f"当前P点={points}P - 刷新费={cost}P" in str(c.args[0]) and "停止刷新" in str(c.args[0])
                            for c in info_log.call_args_list
                        ),
                        [c.args[0] for c in info_log.call_args_list],
                    )

    def test_end_to_end_interval_shop_combines_all_four_optimizations(self):
        """端到端闭环：预筛跳过非目标 + 目标单次点击复用 + 买后免重扫兄弟格 + 70P 遇到 50P 刷新费停刷。"""
        slots = Consult.CUSTOM_END_DRINK_SLOTS
        shelves = [
            # R1: 两非目标 -> 0 点击刷新 (-10P: 215->205)
            (("スタミナ爆発ドリンク", "ミックススムージー"), [75, 75], 10),
            # R2: 左非目标(0点击) + 右目标(1点击复用买入 -100P: 205->105) -> 免重扫左格直接刷新 (-35P: 105->70)
            (("初星スペシャル青汁", "初星黒酢"), [100, 100], 35),
            # R3: 70P，两非目标(0点击)，刷新费 50P -> 70 - 50 = 20 < 50 停止刷新，保留 70P
            (("厳選初星マキアート", "烏龍茶"), [100, 50], 50),
        ]
        frames = [_make_interval_shelf_frame(pair, by_name=self.by_name) for pair, _, _ in shelves]
        round_idx = [0]
        points = [225]
        reads = []
        bought = []
        refreshes = []

        action = Consult()
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_fallback_buy_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._v2_drinks_view = lambda _c: ("集中", None)

        def fake_read(_c, pos, idx):
            r = round_idx[0]
            name = shelves[r][0][idx]
            reads.append((r, idx, name))
            return name, frames[r]

        def fake_wait_pts(_c, img, interval=False):
            action._last_points_image = img
            return points[0]

        def fake_rec(_node, _img, pipeline_override=None):
            cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if cfg["roi"] == action.CUSTOM_END_REFRESH_COST_ROI:
                cost = shelves[round_idx[0]][2]
                return NS(hit=True, filtered_results=[NS(text=str(cost), score=1.0, box=[103, 1095, 37, 28])])
            return NS(hit=False, filtered_results=[])

        def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_k):
            if label == "交换する":
                r = round_idx[0]
                idx = slots.index(action._last_chosen_pos)
                bought.append(shelves[r][0][idx])
                points[0] -= shelves[r][1][idx]

        def fake_click(_c, pos, delay=None):
            if pos == action.CUSTOM_END_REFRESH_POS:
                self.assertEqual(delay, action.CUSTOM_END_REFRESH_CLICK_DELAY)
                cost = shelves[round_idx[0]][2]
                refreshes.append((round_idx[0], points[0], cost))
                points[0] -= cost
                round_idx[0] += 1

        action._read_shop_drink = fake_read
        action._wait_shop_points = fake_wait_pts
        action._read_slot_price = lambda _c, _img, pos: shelves[round_idx[0]][1][slots.index(pos)]
        action._click_ocr_or_fallback = fake_exchange
        action._confirm_custom_end_exchange = lambda _c: True
        action._wait_after_custom_end_exchange = lambda _c: True
        action._click = fake_click

        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢", "ブーストエキス"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: frames[round_idx[0]]), \
                patch.object(COMMON.time, "sleep"):
            action.buy_custom_end_drinks(_make_context(run_recognition=fake_rec))

        self.assertEqual(bought, ["初星黒酢"])
        # 3 轮共 6 个货架格仅 1 次进详情 OCR（即实际买入的 初星黒酢），零冗余复点、零买后重扫；R3 80-50=30 < SR(75) 停刷
        self.assertEqual(reads, [(1, 1, "初星黒酢")])
        self.assertEqual(refreshes, [(0, 225, 10), (1, 115, 35)])
        self.assertEqual(points[0], 80)

    def test_refresh_continues_past_ten_until_cost_gate_stops_naturally(self):
        """放宽刷新上限至 40：超过 10 次后只要满足 points - refresh_cost >= 50 + reserve 必须继续刷新直至费用门禁收口。"""
        self.assertEqual(Consult.CUSTOM_END_MAX_REFRESHES, 40)
        self.assertEqual(Consult.CUSTOM_END_MAX_STALE_REFRESHES, 2)

        # 1) 实机复现：入店 580P，买 1 瓶 ブーストエキス(-75P) + 10 次刷新(-360P) 剩 145P，第 11 次刷新(-50P) 剩 95P，
        #    随后 95 - 50 = 45 < 50 由费用门禁自然停刷（不得在 10 次 / 145P 提前退出）。
        action = Consult()
        slots = action.CUSTOM_END_DRINK_SLOTS
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_fallback_buy_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._v2_drinks_view = lambda _c: ("集中", None)

        refresh_costs = [10, 20, 25, 30, 35, 40, 50, 50, 50, 50, 50, 50]
        points = [580]
        bought = []
        refreshes = []
        bought_once = [False]

        def fake_select(*_a, **_kw):
            if not bought_once[0]:
                action._last_chosen_pos = slots[0]
                action._last_slot_observations = {slots[1]: {"name": "初星スペシャル青汁", "source": "ocr"}}
                return "ブーストエキス"
            return None

        def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
            if label == "交换する":
                bought_once[0] = True
                bought.append("ブーストエキス")
                points[0] -= 75

        def fake_rec(_node, _img, pipeline_override=None):
            cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if cfg["roi"] == action.CUSTOM_END_REFRESH_COST_ROI:
                cost = refresh_costs[min(len(refreshes), len(refresh_costs) - 1)]
                return NS(hit=True, filtered_results=[NS(text=str(cost), score=1.0, box=[103, 1095, 37, 28])])
            return NS(hit=False, filtered_results=[])

        def fake_click(_c, pos, delay=None):
            if pos == action.CUSTOM_END_REFRESH_POS:
                self.assertEqual(delay, action.CUSTOM_END_REFRESH_CLICK_DELAY)
                cost = refresh_costs[min(len(refreshes), len(refresh_costs) - 1)]
                refreshes.append((len(refreshes) + 1, points[0], cost))
                points[0] -= cost

        action._select_priority_shop_drink = fake_select
        action._wait_shop_points = lambda _c, _img, interval=False: points[0]
        action._click_ocr_or_fallback = fake_exchange
        action._confirm_custom_end_exchange = lambda _c: True
        action._wait_after_custom_end_exchange = lambda _c: True
        action._click = fake_click

        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["ブーストエキス", "初星黒酢", "初星水"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                patch.object(SHOP.logger, "info", create=True) as info_log:
            action.buy_custom_end_drinks(_make_context(run_recognition=fake_rec))

        self.assertEqual(bought, ["ブーストエキス"])
        self.assertEqual(len(refreshes), 11)
        self.assertEqual(refreshes[10], (11, 145, 50))
        self.assertEqual(points[0], 95)
        self.assertTrue(
            any("当前P点=95P - 刷新费=50P = 45P < 最低购饮需求=50P" in str(c.args[0]) for c in info_log.call_args_list),
            [c.args[0] for c in info_log.call_args_list],
        )

        # 2) 含 drink_reserve=100 的 12 次刷新：650P 连续刷新 12 次至 150P，第 13 次 150 - 50 = 100 < 150 自然停刷。
        action2 = Consult()
        action2._buy_custom_end_drinks_enabled = lambda _c: True
        action2._drink_fallback_buy_enabled = lambda _c: False
        action2._drink_reserve_points = lambda _c: 100
        action2._v2_drinks_view = lambda _c: ("集中", None)
        action2._select_priority_shop_drink = lambda *_a, **_kw: None

        costs2 = [10, 20, 30, 40] + [50] * 12
        points2 = [650]
        refreshes2 = []

        def fake_rec2(_node, _img, pipeline_override=None):
            cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            if cfg["roi"] == action2.CUSTOM_END_REFRESH_COST_ROI:
                cost = costs2[min(len(refreshes2), len(costs2) - 1)]
                return NS(hit=True, filtered_results=[NS(text=str(cost), score=1.0, box=[103, 1095, 37, 28])])
            return NS(hit=False, filtered_results=[])

        def fake_click2(_c, pos, delay=None):
            if pos == action2.CUSTOM_END_REFRESH_POS:
                self.assertEqual(delay, action2.CUSTOM_END_REFRESH_CLICK_DELAY)
                cost = costs2[min(len(refreshes2), len(costs2) - 1)]
                refreshes2.append((len(refreshes2) + 1, points2[0], cost))
                points2[0] -= cost

        action2._wait_shop_points = lambda _c, _img, interval=False: points2[0]
        action2._click = fake_click2

        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢", "初星水"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                patch.object(SHOP.logger, "info", create=True) as info_log2:
            action2.buy_custom_end_drinks(_make_context(run_recognition=fake_rec2))

        self.assertEqual(len(refreshes2), 12)
        self.assertEqual(refreshes2[11], (12, 200, 50))
        self.assertEqual(points2[0], 150)
        self.assertTrue(
            any("当前P点=150P - 刷新费=50P = 100P < 最低购饮需求=150P" in str(c.args[0]) for c in info_log2.call_args_list),
            [c.args[0] for c in info_log2.call_args_list],
        )

    def test_stale_refresh_guard_stops_after_two_unchanged_and_resets_on_drop_or_purchase(self):
        """连续 2 次刷新后 P 点未下降立即停刷（不空点到 40 次）；期间余额下降或发生买饮均正确复位计数。"""

        def make_refresh_rec(cost: int = 50):
            def _rec(_node, _img, pipeline_override=None):
                cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                if cfg["roi"] == Consult.CUSTOM_END_REFRESH_COST_ROI:
                    return NS(hit=True, filtered_results=[NS(text=str(cost), score=1.0, box=[103, 1095, 37, 28])])
                return NS(hit=False, filtered_results=[])

            return _rec

        # 1) 连续 2 次刷新 P 点均未下降（145P -> 145P -> 145P）：仅点 2 次即停刷并记录中文警告，不空点到 40 次
        action = Consult()
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_fallback_buy_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._v2_drinks_view = lambda _c: ("集中", None)
        scans = []
        refreshes = []
        action._select_priority_shop_drink = lambda *_a, **_kw: scans.append(1) or None
        action._wait_shop_points = lambda _c, _img, interval=False: 145
        action._click = lambda _c, pos, delay=None: (
            self.assertEqual(delay, action.CUSTOM_END_REFRESH_CLICK_DELAY) or refreshes.append(pos)
            if pos == action.CUSTOM_END_REFRESH_POS
            else None
        )
        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢", "初星水"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                patch.object(SHOP.logger, "warning", create=True) as warn_log:
            action.buy_custom_end_drinks(_make_context(run_recognition=make_refresh_rec(50)))

        self.assertEqual(len(refreshes), 2)
        self.assertEqual(len(scans), 2)
        self.assertTrue(
            any("连续2次刷新后P点未下降" in str(c.args[0]) and "停止刷新" in str(c.args[0]) for c in warn_log.call_args_list),
            [c.args[0] for c in warn_log.call_args_list],
        )

        # 2) 中途余额下降复位计数：300 -> (刷1无变化)300 -> (刷2降价)250[复位] -> (刷3无变化)250 -> (刷4无变化)250[停]
        action_drop = Consult()
        action_drop._buy_custom_end_drinks_enabled = lambda _c: True
        action_drop._drink_fallback_buy_enabled = lambda _c: False
        action_drop._drink_reserve_points = lambda _c: 0
        action_drop._v2_drinks_view = lambda _c: ("集中", None)
        action_drop._select_priority_shop_drink = lambda *_a, **_kw: None
        points_drop = [300]
        refreshes_drop = []

        def click_drop(_c, pos, delay=None):
            if pos == action_drop.CUSTOM_END_REFRESH_POS:
                self.assertEqual(delay, action_drop.CUSTOM_END_REFRESH_CLICK_DELAY)
                refreshes_drop.append(points_drop[0])
                if len(refreshes_drop) == 2:
                    points_drop[0] -= 50  # 第 2 次刷新成功扣费，应复位 stale_refresh_count

        action_drop._wait_shop_points = lambda _c, _img, interval=False: points_drop[0]
        action_drop._click = click_drop
        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action_drop.buy_custom_end_drinks(_make_context(run_recognition=make_refresh_rec(50)))

        self.assertEqual(refreshes_drop, [300, 300, 250, 250])

        # 3) 中途成功买饮复位计数：300 -> (刷1无变化)300[stale=1] -> 买入(-75P)[复位stale=0] -> (刷2无变化)225 -> (刷3无变化)225[停]
        action_buy = Consult()
        action_buy._buy_custom_end_drinks_enabled = lambda _c: True
        action_buy._drink_fallback_buy_enabled = lambda _c: False
        action_buy._drink_reserve_points = lambda _c: 0
        action_buy._v2_drinks_view = lambda _c: ("集中", None)
        points_buy = [300]
        refreshes_buy = []
        bought = []
        scan_turn = [0]

        def select_buy(*_a, **_kw):
            scan_turn[0] += 1
            if scan_turn[0] == 2:
                return "初星黒酢"
            return None

        def exchange_buy(_c, _img, _roi, _exp, _fb, label, **_kw):
            if label == "交换する":
                bought.append("初星黒酢")
                points_buy[0] -= 75

        action_buy._select_priority_shop_drink = select_buy
        action_buy._wait_shop_points = lambda _c, _img, interval=False: points_buy[0]
        action_buy._click_ocr_or_fallback = exchange_buy
        action_buy._confirm_custom_end_exchange = lambda _c: True
        action_buy._wait_after_custom_end_exchange = lambda _c: True
        action_buy._click = lambda _c, pos, delay=None: (
            self.assertEqual(delay, action_buy.CUSTOM_END_REFRESH_CLICK_DELAY) or refreshes_buy.append(points_buy[0])
            if pos == action_buy.CUSTOM_END_REFRESH_POS
            else None
        )
        with patch.object(DRINKS, "_hif_drink_priority_names", return_value=["初星黒酢"]), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action_buy.buy_custom_end_drinks(_make_context(run_recognition=make_refresh_rec(50)))

        self.assertEqual(bought, ["初星黒酢"])
        self.assertEqual(refreshes_buy, [300, 225, 225])


if __name__ == "__main__":
    unittest.main()
