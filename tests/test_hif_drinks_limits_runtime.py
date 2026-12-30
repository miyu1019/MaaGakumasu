"""Wave 2B 单种饮料持有上限运行时接线专项单测（支给领饮、满栏换饮、所持上限页）。"""
from __future__ import annotations

import re
import sys
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / "tests"
for entry in (str(ROOT), str(TESTS_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from extensions.hif import drink_keep, drink_vision, strategy_v2
from test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch
from test_hif_keep_drink import Page

DRINKS = MODULES["drinks"]
CATALOG_DIR = ROOT / "extensions" / "hif" / "catalog"
_RESOURCE_ROOT = ROOT / "assets" / "resource" if (ROOT / "assets" / "resource").is_dir() else ROOT / "resource"
DRINK_ICON_DIR = _RESOURCE_ROOT / "base" / "image" / "hif" / "hif_drink_icons"


def _write_v2_config(
    tmp_dir: str,
    *,
    profession: str = "集中",
    preferred_ids: list[int] = (),
    shop_buy_ids: list[int] = (),
    disabled_ids: list[int] = (),
    keep_drink_ids: list[int] = (),
    drink_limits: dict | None = None,
    keep_by_priority: bool = False,
) -> str:
    doc = strategy_v2.blank_strategy_v2()
    prof = doc["professions"][profession]
    prof["schedule"]["custom_shop"]["keep_drink_by_priority"] = keep_by_priority
    prof["drinks"]["preferred_drink_ids"] = list(preferred_ids)
    prof["drinks"]["shop_buy_drink_ids"] = list(shop_buy_ids)
    prof["drinks"]["disabled_drink_ids"] = list(disabled_ids)
    prof["drinks"]["keep_drink_ids"] = list(keep_drink_ids)
    if drink_limits is not None:
        prof["drinks"]["drink_limits"] = drink_limits
    path = Path(tmp_dir) / "strategy_v2.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return str(path)


class _FakeLogger:
    def __init__(self):
        self.infos: list[str] = []
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def debug(self, *_args, **_kwargs):
        pass

    def info(self, msg, *_args, **_kwargs):
        self.infos.append(str(msg))

    def warning(self, msg, *_args, **_kwargs):
        self.warnings.append(str(msg))

    def error(self, msg, *_args, **_kwargs):
        self.errors.append(str(msg))


class _BarFrameMixin:
    @classmethod
    def _init_drink_icons(cls):
        cls.catalog = json.loads((CATALOG_DIR / "hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {item["name"]: item for item in cls.catalog}

    def _slot_crop_64(self, name: str) -> np.ndarray:
        raw = cv2.imread(str(DRINK_ICON_DIR / f"{self.by_name[name]['id']}.webp"))
        self.assertIsNotNone(raw, name)
        inner = cv2.resize(raw, (96, 96))[12:84, 12:84]
        return cv2.resize(inner, (64, 64))

    def _make_bar_frame(
        self,
        slot_contents: list[str | np.ndarray | None],
        *,
        slot_y: int = drink_vision.NONBATTLE_BAR_SLOT_Y,
    ) -> np.ndarray:
        frame = np.full((1280, 720, 3), 132, dtype=np.uint8)
        for sx, item in zip(drink_vision.BAR_SLOT_XS, slot_contents):
            x0 = sx + drink_vision.BAR_SLOT_INSET
            y0 = slot_y + drink_vision.BAR_SLOT_INSET
            if item is None:
                cv2.circle(frame, (x0 + 32, y0 + 32), 24, (148, 148, 148), -1)
            elif isinstance(item, str):
                frame[y0 : y0 + 64, x0 : x0 + 64] = self._slot_crop_64(item)
            else:
                frame[y0 : y0 + 64, x0 : x0 + 64] = item
        return frame


class TestSupplyDrinkLimitsRuntime(_BarFrameMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._init_drink_icons()

    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def _make_receive_context(self, first_image, *, clicks: list, ocr_handler=None):
        def post_screencap():
            return NS(wait=lambda: NS(get=lambda: first_image))

        def post_click(x, y):
            clicks.append((x, y))
            return NS(wait=lambda: NS(succeeded=True))

        def run_reco(node, image, pipeline_override=None):
            if ocr_handler is not None:
                return ocr_handler(node, image, pipeline_override)
            return NS(hit=False, filtered_results=[])

        return NS(
            get_node_data=lambda _n: None,
            run_recognition=run_reco,
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=post_screencap, post_click=post_click),
            ),
        )

    def test_unfull_bar_y1178_demotes_at_cap_priority_to_next_uncapped_priority(self):
        bar_frame = self._make_bar_frame(["初星黒酢", "初星黒酢", None, None], slot_y=1178)
        clicks: list[tuple[int, int]] = []
        observed_calls = []
        fake_log = _FakeLogger()
        context = self._make_receive_context(bar_frame, clicks=clicks)

        action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        names = iter(["初星黒酢", "ブーストエキス", "初星水", "ブーストエキス"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        orig_count = drink_vision.count_held_bar_drinks

        def spy_count(image, **kwargs):
            observed_calls.append((len(clicks), kwargs.get("slot_y"), callable(kwargs.get("ocr_fn"))))
            return orig_count(image, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],  # 初星黒酢, ブーストエキス
                drink_limits={"22": {"max": 2}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 hif_patch("logger", fake_log), \
                 patch.object(drink_vision, "count_held_bar_drinks", side_effect=spy_count), \
                 patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action.run(context, None))

        # 读 3 瓶前零点击调用，slot_y=1178，并透传青汁 ocr_fn
        self.assertEqual(observed_calls, [(0, 1178, True)])
        # 前 3 次读 3 瓶，第 4 次复选第 2 瓶 ブーストエキス（降权已满 2/2 的初星黒酢），第 5 次点受け取る
        self.assertEqual(clicks[:3], list(action.SUPPLY_DRINK_SLOTS))
        self.assertEqual(clicks[3], action.SUPPLY_DRINK_SLOTS[1])
        self.assertEqual(clicks[4], (360, 1090))
        self.assertTrue(any("已达持有上限延后" in msg and "初星黒酢 2/2" in msg for msg in fake_log.infos), fake_log.infos)

    def test_unfull_bar_demotes_at_cap_priority_below_uncapped_stream_fallback_above_disabled(self):
        bar_frame = self._make_bar_frame(["初星黒酢", "初星黒酢", None, None], slot_y=1178)
        clicks: list[tuple[int, int]] = []
        fake_log = _FakeLogger()
        context = self._make_receive_context(bar_frame, clicks=clicks)

        action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        # Slot 0: 优先但满上限 初星黒酢；Slot 1: 禁用 青汁；Slot 2: 未满上限流派兜底 ホエイプロテイン
        names = iter(["初星黒酢", "初星スペシャル青汁", "初星ホエイプロテイン", "初星ホエイプロテイン"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22],
                disabled_ids=[19],
                drink_limits={"22": {"max": 2}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 hif_patch("logger", fake_log), \
                 patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action.run(context, None))

        # 复选第 3 瓶未满上限兜底 初星ホエイプロテイン，绝不选禁用青汁，也不选已满上限初星黒酢
        self.assertEqual(clicks[3], action.SUPPLY_DRINK_SLOTS[2])
        self.assertEqual(clicks[4], (360, 1090))
        self.assertTrue(any("改选未满上限备选" in msg and "初星ホエイプロテイン" in msg for msg in fake_log.infos))

        # 流派兜底内部同样降权已满上限的高分饮料（ホエイプロテイン 满 1/1 -> 改选未满上限 初星水）
        action2 = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action2._click = lambda *_a, **_k: None
        names2 = iter(["初星ホエイプロテイン", "初星水", "初星スペシャル青汁"])
        action2._read_supply_drink_ocr = lambda *_: next(names2)
        res = action2._select_priority_supply_drink(
            context,
            [],
            ["初星スペシャル青汁"],
            profession="集中",
            held_counts={"初星ホエイプロテイン": 1},
            max_counts={"初星ホエイプロテイン": 1},
        )
        self.assertIsNone(res)
        self.assertEqual(action2._supply_fallback_pos, action2.SUPPLY_DRINK_SLOTS[1])

    def test_all_three_at_cap_still_picks_highest_priority_and_beats_disabled(self):
        # 1) 3 瓶全部满上限（含 2 优先 + 1 兜底）-> 仍按原优先级领最优先 初星黒酢 不白丢
        bar_frame = self._make_bar_frame(["初星黒酢", "ブーストエキス", "初星水", None], slot_y=1178)
        clicks: list[tuple[int, int]] = []
        fake_log = _FakeLogger()
        context = self._make_receive_context(bar_frame, clicks=clicks)

        action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)
        names = iter(["ブーストエキス", "初星黒酢", "初星水", "初星黒酢"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"max": 1}, "12": {"max": 1}, "1": {"max": 1}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 hif_patch("logger", fake_log), \
                 patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action.run(context, None))

        self.assertEqual(clicks[3], action.SUPPLY_DRINK_SLOTS[1])
        self.assertEqual(clicks[4], (360, 1090))
        self.assertTrue(any("均已达持有上限" in msg and "初星黒酢" in msg for msg in fake_log.infos))

        # 2) 1 瓶满上限优先 + 2 瓶禁用 -> 满上限仍高于禁用，正常领取不跳过
        action2 = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action2._click = lambda *_a, **_k: None
        names2 = iter(["初星スペシャル青汁", "初星黒酢", "センブリソーダ", "初星黒酢"])
        action2._read_supply_drink_ocr = lambda *_: next(names2)
        picked = action2._select_priority_supply_drink(
            context,
            ["初星黒酢"],
            ["初星スペシャル青汁", "センブリソーダ"],
            profession="集中",
            held_counts={"初星黒酢": 2},
            max_counts={"初星黒酢": 2},
        )
        self.assertEqual(picked, action2.SUPPLY_DRINK_SLOTS[1])
        self.assertEqual(action2._supply_target_name, "初星黒酢")

        # 3) 3 瓶均为已满上限的非名单兜底 -> 仍按流派评分挑最高分不白丢
        action3 = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action3._click = lambda *_a, **_k: None
        names3 = iter(["初星水", "初星ホエイプロテイン", "烏龍茶"])
        action3._read_supply_drink_ocr = lambda *_: next(names3)
        picked3 = action3._select_priority_supply_drink(
            context,
            [],
            [],
            profession="集中",
            held_counts={"初星水": 1, "初星ホエイプロテイン": 1, "烏龍茶": 1},
            max_counts={"初星水": 1, "初星ホエイプロテイン": 1, "烏龍茶": 1},
        )
        self.assertIsNone(picked3)
        self.assertEqual(action3._supply_fallback_pos, action3.SUPPLY_DRINK_SLOTS[1])

    def test_unknown_slots_conservative_no_false_demotion_and_aojiru_ocr_path(self):
        # 1) 1 瓶明确 初星黒酢 + 2 瓶无法确判的非空槽（异色图 + 高碰撞 ほうじ茶）-> known=1 < cap=2，绝不误判已达上限
        weird = np.zeros((64, 64, 3), dtype=np.uint8)
        weird[:, :32] = (15, 220, 20)
        weird[:, 32:] = (220, 15, 220)
        bar_frame = self._make_bar_frame(["初星黒酢", weird, "ほうじ茶", None], slot_y=1178)
        clicks: list[tuple[int, int]] = []
        context = self._make_receive_context(bar_frame, clicks=clicks)

        action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 3)
        names = iter(["初星黒酢", "ブーストエキス", "初星水", "初星黒酢"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"max": 2}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action.run(context, None))
        # 初星黒酢 仅明确识别 1 瓶（unknown=2 不计入），仍优先选第 1 瓶 初星黒酢
        self.assertEqual(clicks[3], action.SUPPLY_DRINK_SLOTS[0])

        # 2) 深色青汁罐经复用青汁 OCR 确认 -> 触发 cap=1 降权；OCR 未命中则保守进 unknown 不误降权
        dark_green_can = np.full((64, 64, 3), (22, 95, 22), dtype=np.uint8)
        dark_green_can[14:50, 18:46] = (18, 125, 28)
        dark_green_can[14:50:4, 18:46] = (10, 45, 12)
        dark_green_can[14:50, 18:46:4] = (32, 160, 40)
        aojiru_bar = self._make_bar_frame([dark_green_can, None, None, None], slot_y=1178)
        for ocr_hit, expected_slot in ((True, 1), (False, 0)):
            with self.subTest(ocr_hit=ocr_hit):
                clicks_case: list[tuple[int, int]] = []
                ocr_seen = []

                def ocr_handler(_node, img, override):
                    expected = override["ProduceHIF__ProduceRecognitionScore"]["expected"]
                    if expected == "青汁":
                        ocr_seen.append(getattr(img, "shape", None))
                        if ocr_hit:
                            return NS(hit=True, filtered_results=[NS(text="青汁", score=0.96, box=[0, 0, 20, 20])])
                    return NS(hit=False, filtered_results=[])

                ctx_case = self._make_receive_context(aojiru_bar, clicks=clicks_case, ocr_handler=ocr_handler)
                act = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                act._is_receive_drink_screen = lambda *_: True
                act._wait_for_bar_stable = lambda _c, img: (img, 1)
                expected_name = "ブーストエキス" if ocr_hit else drink_vision.AOJIRU_NAME
                names_iter = iter([drink_vision.AOJIRU_NAME, "ブーストエキス", "初星水", expected_name])
                act._read_supply_drink_ocr = lambda *_: next(names_iter)
                act._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

                with tempfile.TemporaryDirectory() as tmp:
                    v2_path = _write_v2_config(
                        tmp,
                        preferred_ids=[19, 12],
                        drink_limits={"19": {"max": 1}},
                    )
                    with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                         patch.object(COMMON.time, "sleep", return_value=None):
                        self.assertTrue(act.run(ctx_case, None))
                self.assertEqual(ocr_seen, [(126, 126, 3)])
                self.assertEqual(clicks_case[3], act.SUPPLY_DRINK_SLOTS[expected_slot])

    def test_non_image_stub_and_pre_battle2_only_limit_degrade_safely(self):
        # 1) 非真图测试桩（object()）在配置了 max 时安全降级为空 Counter，零回归
        stub_image = object()
        clicks: list[tuple[int, int]] = []
        context = self._make_receive_context(stub_image, clicks=clicks)
        action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        names = iter(["初星黒酢", "ブーストエキス", "初星水", "初星黒酢"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"max": 1}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action.run(context, None))
        self.assertEqual(clicks[3], action.SUPPLY_DRINK_SLOTS[0])

        # 2) 仅配置 pre_battle2_max（未配置通用 max）时，支给页按 is_pre_battle2=False 不受限
        bar_frame = self._make_bar_frame(["初星黒酢", "初星黒酢", None, None], slot_y=1178)
        clicks2: list[tuple[int, int]] = []
        context2 = self._make_receive_context(bar_frame, clicks=clicks2)
        action2 = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action2._is_receive_drink_screen = lambda *_: True
        action2._wait_for_bar_stable = lambda _c, img: (img, 2)
        names2 = iter(["初星黒酢", "ブーストエキス", "初星水", "初星黒酢"])
        action2._read_supply_drink_ocr = lambda *_: next(names2)
        action2._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"pre_battle2_max": 1}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action2.run(context2, None))
        self.assertEqual(clicks2[3], action2.SUPPLY_DRINK_SLOTS[0])


class TestFullBarMakeInventoryRoomLimits(_BarFrameMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._init_drink_icons()

    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def test_make_inventory_room_rejects_incoming_at_generic_cap_and_declines_in_run(self):
        fake_log = _FakeLogger()
        context = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                shop_buy_ids=[22],
                drink_limits={"22": {"max": 2, "pre_battle2_max": 1}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), hif_patch("logger", fake_log):
                # 1) 手持 2 瓶初星黒酢 >= max 2：直接拒领不腾位
                action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                held_iter = iter(["初星黒酢", "初星黒酢", "初星水", "烏龍茶"])
                action._inventory_detail = lambda *_a: {"name": next(held_iter)}
                action._cancel_inventory_detail = lambda *_a: True
                action._discard_inventory_drink = lambda *_a: self.fail("待领饮料已达上限时不得舍弃任何手持饮料")
                self.assertFalse(action._make_inventory_room(context, "初星黒酢", ["初星黒酢", "ブーストエキス"]))
                self.assertTrue(any("已达持有上限（2/2）" in msg for msg in fake_log.infos), fake_log.infos)

                # 2) 手持 3 瓶初星黒酢（超上限）且待领仍为初星黒酢：仍直接拒领，不得换同款
                action_over = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                held_over = iter(["初星黒酢", "初星黒酢", "初星黒酢", "初星水"])
                action_over._inventory_detail = lambda *_a: {"name": next(held_over)}
                action_over._cancel_inventory_detail = lambda *_a: True
                action_over._discard_inventory_drink = lambda *_a: self.fail("待领同类已超上限时不得腾位")
                self.assertFalse(action_over._make_inventory_room(context, "初星黒酢", ["初星黒酢"]))

                # 3) 手持仅 1 瓶初星黒酢（< max 2，尽管 pre_battle2_max=1）：允许换入（通用上限 is_pre_battle2=False）
                action_ok = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                held_ok = iter(["初星黒酢", "初星水", "烏龍茶", "初星水"])
                discarded = []
                action_ok._inventory_detail = lambda *_a: {"name": next(held_ok)}
                action_ok._cancel_inventory_detail = lambda *_a: True
                action_ok._discard_inventory_drink = lambda _c, pos, name: discarded.append((pos, name)) or True
                self.assertTrue(action_ok._make_inventory_room(context, "初星黒酢", ["初星黒酢"]))
                self.assertEqual(discarded, [((action_ok.BAR_SLOT_X[3], action_ok.BAR_SLOT_Y), "初星水")])

                # 4) 端到端满栏 run()：待领已达上限 -> _make_inventory_room 返回 False -> 走 _try_decline 拒领
                declined = []
                run_action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                run_ctx = NS(
                    get_node_data=lambda _n: None,
                    tasker=NS(
                        stopping=False,
                        controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
                    ),
                )
                run_action._is_receive_drink_screen = lambda *_: True
                run_action._wait_for_bar_stable = lambda _c, img: (img, 4)

                def _select(*_):
                    run_action._supply_target_name = "初星黒酢"
                    return run_action.SUPPLY_DRINK_SLOTS[0]

                run_action._select_priority_supply_drink = _select
                held_run = iter(["初星黒酢", "初星黒酢", "初星水", "烏龍茶"])
                run_action._inventory_detail = lambda *_a: {"name": next(held_run)}
                run_action._cancel_inventory_detail = lambda *_a: True
                run_action._discard_inventory_drink = lambda *_a: self.fail("满上限拒领时不得执行舍弃")
                run_action._wait_for_receive_button = lambda *_a: self.fail("拒领后不得点领取")
                run_action._try_decline = lambda _c: declined.append(True) or True
                self.assertTrue(run_action.run(run_ctx, None))
                self.assertEqual(declined, [True])

    def test_make_inventory_room_prioritizes_over_cap_copy_even_when_purchase_protected(self):
        context = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))
        fake_log = _FakeLogger()

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12, 28],  # 初星黒酢, ブーストエキス, 初星湯
                shop_buy_ids=[22, 12],       # 初星黒酢 与 ブーストエキス 均勾选购买保护
                drink_limits={"22": {"max": 2}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), hif_patch("logger", fake_log):
                # 1) 手持 3 瓶受购买保护的初星黒酢（> cap 2）+ 1 瓶非保护初星水；待领未满上限 ブーストエキス
                #    必须优先淘汰超上限的初星黒酢末槽（槽 3，index=2），覆盖购买保护！
                action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                held_iter = iter(["初星黒酢", "初星黒酢", "初星黒酢", "初星水"])
                discarded = []
                action._inventory_detail = lambda *_a: {"name": next(held_iter)}
                action._cancel_inventory_detail = lambda *_a: True
                action._discard_inventory_drink = lambda _c, pos, name: discarded.append((pos, name)) or True

                self.assertTrue(
                    action._make_inventory_room(context, "ブーストエキス", ["初星黒酢", "ブーストエキス", "初星湯"])
                )
                self.assertEqual(discarded, [((action.BAR_SLOT_X[2], action.BAR_SLOT_Y), "初星黒酢")])
                self.assertTrue(any("超上限副本 3/2" in msg for msg in fake_log.infos), fake_log.infos)

                # 2) 全 4 瓶都勾选购买保护，但其中 3 瓶初星黒酢超上限 -> 淘汰最右初星黒酢（槽 4，index=3）
                action_all_prot = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                held_iter2 = iter(["初星黒酢", "ブーストエキス", "初星黒酢", "初星黒酢"])
                discarded2 = []
                action_all_prot._inventory_detail = lambda *_a: {"name": next(held_iter2)}
                action_all_prot._cancel_inventory_detail = lambda *_a: True
                action_all_prot._discard_inventory_drink = lambda _c, pos, name: discarded2.append((pos, name)) or True
                self.assertTrue(
                    action_all_prot._make_inventory_room(context, "初星湯", ["初星黒酢", "ブーストエキス", "初星湯"])
                )
                self.assertEqual(discarded2, [((action_all_prot.BAR_SLOT_X[3], action_all_prot.BAR_SLOT_Y), "初星黒酢")])

        # 3) 多种饮料同时超上限时，按优先级从低到高 + 末槽淘汰（含空格/NFKC 名称归一化）
        choose = DRINKS.ProduceHIF__ProduceHIFDrinkAuto._replacement_slot
        idx = choose(
            ["初星黒酢", "ブーストエキス", "初星 黒酢", "ブーストエキス"],
            "初星湯",
            ["初星黒酢", "ブーストエキス", "初星湯"],
            protected_names=["初星黒酢", "ブーストエキス"],
            max_counts={"初星黒酢": 1, "ブーストエキス": 1},
        )
        self.assertEqual(idx, 3)

    def test_make_inventory_room_without_over_cap_preserves_existing_protection_logic(self):
        choose = DRINKS.ProduceHIF__ProduceHIFDrinkAuto._replacement_slot
        # 初星黒酢 恰好等于上限 2/2（非严格超上限），受购买保护，不淘汰；改淘汰非保护最低优初星水（index=2）
        self.assertEqual(
            choose(
                ["初星黒酢", "初星黒酢", "初星水", "ブーストエキス"],
                "初星湯",
                ["初星黒酢", "ブーストエキス", "初星湯"],
                protected_names=["初星黒酢", "ブーストエキス"],
                max_counts={"初星黒酢": 2},
            ),
            2,
        )
        # 全 4 瓶受购买保护且均未超上限（<= cap）-> 返回 None 不舍弃
        self.assertIsNone(
            choose(
                ["初星黒酢", "初星黒酢", "ブーストエキス", "ブーストエキス"],
                "初星湯",
                ["初星黒酢", "ブーストエキス", "初星湯"],
                protected_names=["初星黒酢", "ブーストエキス"],
                max_counts={"初星黒酢": 2, "ブーストエキス": 2},
            )
        )
        # 仅配 pre_battle2_max（未配通用 max）时，满栏换饮行为完全不变
        context = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))
        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                shop_buy_ids=[22, 12],
                drink_limits={"22": {"pre_battle2_max": 1}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path):
                action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
                held_iter = iter(["初星黒酢", "初星黒酢", "初星黒酢", "ブーストエキス"])
                action._inventory_detail = lambda *_a: {"name": next(held_iter)}
                action._cancel_inventory_detail = lambda *_a: True
                action._discard_inventory_drink = lambda *_a: self.fail("无通用超上限且全购买保护时不得舍弃")
                self.assertFalse(action._make_inventory_room(context, "ブーストエキス", ["初星黒酢", "ブーストエキス"]))

    def test_full_bar_with_real_frame_skips_at_cap_rank0_and_swaps_for_uncapped_rank1(self):
        # 满 4 瓶真图：手持 2 瓶初星黒酢（满上限 2/2）+ 初星水 + 烏龍茶；
        # 供给 3 瓶含 [初星黒酢(第1位但满上限), ブーストエキス(第2位未满上限), 初星水] -> 应选 ブーストエキス 并换出烏龍茶！
        bar_frame = self._make_bar_frame(["初星黒酢", "初星黒酢", "初星水", "烏龍茶"], slot_y=1178)
        clicks: list[tuple[int, int]] = []
        discarded = []
        context = NS(
            get_node_data=lambda _n: None,
            run_recognition=lambda *_a, **_k: NS(hit=False, filtered_results=[]),
            tasker=NS(
                stopping=False,
                controller=NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: bar_frame)),
                    post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                ),
            ),
        )
        action = DRINKS.ProduceHIF__ProduceHIFDrinkAuto()
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 4)
        # 3 瓶读取 + 复选确认 ブーストエキス + 舍弃后再次复选确认 ブーストエキス
        names = iter(["初星黒酢", "ブーストエキス", "初星水", "ブーストエキス", "ブーストエキス"])
        action._read_supply_drink_ocr = lambda *_: next(names)
        held_iter = iter(["初星黒酢", "初星黒酢", "初星水", "烏龍茶"])
        action._inventory_detail = lambda *_a: {"name": next(held_iter)}
        action._cancel_inventory_detail = lambda *_a: True
        action._discard_inventory_drink = lambda _c, pos, name: discarded.append((pos, name)) or True
        action._wait_for_receive_button = lambda _c: [300, 1070, 120, 40]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                shop_buy_ids=[22],
                drink_limits={"22": {"max": 2}},
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action.run(context, None))

        self.assertEqual(discarded, [((action.BAR_SLOT_X[3], action.BAR_SLOT_Y), "烏龍茶")])
        self.assertEqual(clicks[-1], (360, 1090))


class TestKeepDrinkAutoMaxCountsForwarding(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def test_keep_drink_auto_forwards_generic_max_counts_only_and_none_when_unset(self):
        context = NS(get_node_data=lambda _n: None, tasker=NS(stopping=False))

        # 1) 同时含通用 max 与仅 pre_battle2_max 的条目：仅透传有效通用 max
        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"max": 1, "pre_battle2_max": 0}, "28": {"pre_battle2_max": 0}},
                keep_by_priority=True,
            )
            action = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()
            action._screencap = lambda _c: object()
            action._window_open = lambda *_a: True
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch("extensions.hif.drink_keep.KeepDrinkFlow") as flow_cls:
                flow_cls.return_value.run.return_value = True
                self.assertTrue(action.run(context, None))
            self.assertEqual(flow_cls.call_args.kwargs.get("max_counts"), {"初星黒酢": 1})

        # 2) 未配置通用 max（仅配 pre_battle2_max 或空）：透传 None，零行为变化
        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"28": {"pre_battle2_max": 0}},
                keep_by_priority=True,
            )
            action2 = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()
            action2._screencap = lambda _c: object()
            action2._window_open = lambda *_a: True
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch("extensions.hif.drink_keep.KeepDrinkFlow") as flow_cls2:
                flow_cls2.return_value.run.return_value = True
                self.assertTrue(action2.run(context, None))
            self.assertIsNone(flow_cls2.call_args.kwargs.get("max_counts"))

        # 3) 关闭优先级保留时：priority=None 且 max_counts=None
        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"max": 1}},
                keep_by_priority=False,
            )
            action3 = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()
            action3._screencap = lambda _c: object()
            action3._window_open = lambda *_a: True
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch("extensions.hif.drink_keep.KeepDrinkFlow") as flow_cls3:
                flow_cls3.return_value.run.return_value = True
                self.assertTrue(action3.run(context, None))
            self.assertIsNone(flow_cls3.call_args.args[2])
            self.assertIsNone(flow_cls3.call_args.kwargs.get("max_counts"))

    def test_keep_drink_auto_end_to_end_discards_over_cap_duplicate_via_real_flow(self):
        # 端到端走真实 KeepDrinkFlow + keep_indices + rank_keep_drinks：
        # 收到=[初星黒酢, 初星水]，手持=[初星黒酢(已选), ブーストエキス(已选)]，容量=3
        # 设 初星黒酢 max=1 -> 应保留 1 瓶手持初星黒酢 + ブーストエキス + 收到初星水，丢弃超上限第 2 瓶初星黒酢！
        page = Page(
            selected=(False, False, True, True),
            capacity=3,
            names=("初星黒酢", "初星水", "初星黒酢", "ブーストエキス"),
        )
        action = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()
        action._screencap = lambda _c: page.image()
        action._window_open = lambda *_a: not page.submitted
        action._selection_remaining = lambda *_a: page.capacity - sum(page.selected)
        action._page_headers = lambda _c, _img: {
            group: drink_keep.VIEW[1] + y - page.offset
            for group, y in (("received", 30), ("held", 420))
            if drink_keep.VIEW[1] <= drink_keep.VIEW[1] + y - page.offset < drink_keep.VIEW[3]
        }
        action._keep_icon_name = lambda row: page.names[
            next(
                i
                for i, (top, h) in enumerate(page.bounds)
                if abs(
                    drink_keep.VIEW[1] + top + h // 2
                    - (row["position"] if "position" in row else row["y"] + page.offset)
                )
                < 20
            )
        ]
        action._keep_after_submit_state = lambda *_a: ("page", None) if page.submitted else ("cap", None)
        context = NS(
            get_node_data=lambda _n: None,
            tasker=NS(controller=page, stopping=False),
        )
        clock = [10.0]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"max": 1}},
                keep_by_priority=True,
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch.object(drink_keep.time, "monotonic", side_effect=lambda: clock[0]), \
                 patch.object(drink_keep.time, "sleep", side_effect=lambda sec: clock.__setitem__(0, clock[0] + sec)):
                self.assertTrue(action.run(context, None))

        self.assertTrue(page.submitted)
        self.assertEqual(page.selected, [False, True, True, True])

        # 反向场景：手持本身已有 2 瓶已选初星黒酢（超 cap=1），收到 [ブーストエキス, 初星水]，容量=3
        # 应取消勾选第 2 瓶超上限初星黒酢，同时勾选ブーストエキス与初星水！
        page2 = Page(
            selected=(False, False, True, True),
            capacity=3,
            names=("ブーストエキス", "初星水", "初星黒酢", "初星黒酢"),
        )
        action2 = DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()
        action2._screencap = lambda _c: page2.image()
        action2._window_open = lambda *_a: not page2.submitted
        action2._selection_remaining = lambda *_a: page2.capacity - sum(page2.selected)
        action2._page_headers = lambda _c, _img: {
            group: drink_keep.VIEW[1] + y - page2.offset
            for group, y in (("received", 30), ("held", 420))
            if drink_keep.VIEW[1] <= drink_keep.VIEW[1] + y - page2.offset < drink_keep.VIEW[3]
        }
        action2._keep_icon_name = lambda row: page2.names[
            next(
                i
                for i, (top, h) in enumerate(page2.bounds)
                if abs(
                    drink_keep.VIEW[1] + top + h // 2
                    - (row["position"] if "position" in row else row["y"] + page2.offset)
                )
                < 20
            )
        ]
        action2._keep_after_submit_state = lambda *_a: ("page", None) if page2.submitted else ("cap", None)
        context2 = NS(get_node_data=lambda _n: None, tasker=NS(controller=page2, stopping=False))
        clock2 = [10.0]

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = _write_v2_config(
                tmp,
                preferred_ids=[22, 12],
                drink_limits={"22": {"max": 1}},
                keep_by_priority=True,
            )
            with hif_patch("STRATEGY_V2_CONFIG_PATH", v2_path), \
                 patch.object(drink_keep.time, "monotonic", side_effect=lambda: clock2[0]), \
                 patch.object(drink_keep.time, "sleep", side_effect=lambda sec: clock2.__setitem__(0, clock2[0] + sec)):
                self.assertTrue(action2.run(context2, None))

        self.assertTrue(page2.submitted)
        self.assertEqual(page2.selected, [True, True, True, False])


class TestDrinksWiringHygiene(unittest.TestCase):
    def test_owned_files_line_width_and_no_drive_letters(self):
        drive_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
        for path in (
            ROOT / "extensions" / "hif" / "agent" / "hif" / "action" / "drinks.py",
            Path(__file__).resolve(),
        ):
            for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 不得含盘符字面量")


if __name__ == "__main__":
    unittest.main()
