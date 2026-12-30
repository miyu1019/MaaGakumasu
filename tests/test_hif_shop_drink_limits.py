"""P1-5 商店购饮持有上限与兜底购饮、P1-7a 满血 0 点击跳过、#864 相谈退场防双进专项回归单测。"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import tempfile
import unittest
from collections import Counter
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import drink_vision, strategy_v2  # noqa: E402
from tests.test_hif_behavior import STUB_MODULES, _ABSENT_V2_PATH, load_action_package  # noqa: E402
from tests.test_hif_ex_shop_and_deck import _make_heal_dialog_frame  # noqa: E402

_REAL_CV_STUBS = {k: v for k, v in STUB_MODULES.items() if k not in ("numpy", "cv2")}
_PKG, _MODS = load_action_package(_REAL_CV_STUBS)
COMMON = _MODS["common"]
DRINKS = _MODS["drinks"]
SHOP = _MODS["shop"]

Consult = SHOP.ProduceHIF__ProduceHIFConsultAuto
Custom = SHOP.ProduceHIF__ProduceHIFCardCustomAuto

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


def _make_bar_frame(
    slot_contents: list[str | np.ndarray | None],
    *,
    by_name: dict[str, dict],
    slot_y: int = drink_vision.NONBATTLE_BAR_SLOT_Y,
) -> np.ndarray:
    """构造 720×1280 非战斗商店帧并在 y0=1178 左下饮料栏绘制真实图标或空灰杯。"""
    frame = np.full((1280, 720, 3), 132, dtype=np.uint8)
    for sx, item in zip(drink_vision.BAR_SLOT_XS, slot_contents):
        x0 = sx + drink_vision.BAR_SLOT_INSET
        y0 = slot_y + drink_vision.BAR_SLOT_INSET
        if item is None:
            cv2.circle(frame, (x0 + 32, y0 + 32), 24, (148, 148, 148), -1)
        elif isinstance(item, str):
            raw = cv2.imread(str(DRINK_ICON_DIR / f"{by_name[item]['id']}.webp"))
            assert raw is not None, item
            inner = cv2.resize(raw, (96, 96))[12:84, 12:84]
            frame[y0 : y0 + 64, x0 : x0 + 64] = cv2.resize(inner, (64, 64))
        else:
            frame[y0 : y0 + 64, x0 : x0 + 64] = item
    return frame


def _make_shop_balance_frame(balance_val: int) -> np.ndarray:
    frame = np.full((1280, 720, 3), 60, dtype=np.uint8)
    frame[95:132, 360:435] = balance_val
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


class ShopDrinkOwnedLimitsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = json.loads((CATALOG_DIR / "hif_drink_catalog.json").read_text(encoding="utf-8"))["drinks"]
        cls.by_name = {d["name"]: d for d in catalog}

    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        COMMON.clear_last_good_strategy_cache()
        Consult._shop_finished_until = 0.0
        Custom._skip_heal_until = 0.0
        SHOP._hif_recovery.pending = None
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(COMMON.clear_last_good_strategy_cache)
        self.addCleanup(setattr, Consult, "_shop_finished_until", 0.0)
        self.addCleanup(setattr, Custom, "_skip_heal_until", 0.0)
        self.addCleanup(setattr, SHOP._hif_recovery, "pending", None)

    def test_consult_uses_general_max_and_ignores_pre_battle2_max_zero(self):
        """相谈（本战 1 前）遵循通用 max，忽略 pre_battle2_max=0；跳过已满买次优并输出简洁日志。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 初星黒酢(22): max=2, pre_battle2_max=0 -> 相谈上限=2（已持有2，应跳过）
            # 初星湯(28): pre_battle2_max=0 -> 相谈不限（已持有0，应买入）
            # ブーストエキス(12): max=1 -> 相谈上限=1（已持有0，次优待购）
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"consult_buy_drink": True, "drink_fallback_buy": False},
                drinks={
                    "shop_buy_drink_ids": [22, 28, 12],
                    "drink_limits": {
                        "22": {"max": 2, "pre_battle2_max": 0},
                        "28": {"pre_battle2_max": 0},
                        "12": {"max": 1},
                    },
                },
            )
            action = Consult()
            slots = action.DRINK_SLOTS
            slot_names = {
                slots[0]: "初星黒酢",
                slots[1]: "初星湯",
                slots[2]: "ブーストエキス",
                slots[3]: "初星水",
            }
            redeemed = set()
            selected = [None]
            bought = []
            finished = []
            # 真实 720p 左下饮料栏：2 瓶初星黒酢 + 2 空槽
            bar_img = _make_bar_frame(["初星黒酢", "初星黒酢", None, None], by_name=self.by_name)
            bar_state = [bar_img]

            def fake_read(_c, pos, _idx):
                if pos in redeemed:
                    return "", None
                selected[0] = pos
                return slot_names[pos], bar_state[0]

            def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
                if label == "交换する":
                    pos = selected[0]
                    bought.append(slot_names[pos])
                    redeemed.add(pos)
                    if len(bought) == 1:
                        bar_state[0] = _make_bar_frame(
                            ["初星黒酢", "初星黒酢", "初星湯", None], by_name=self.by_name
                        )
                    elif len(bought) == 2:
                        bar_state[0] = _make_bar_frame(
                            ["初星黒酢", "初星黒酢", "初星湯", "ブーストエキス"], by_name=self.by_name
                        )

            action._read_shop_drink = fake_read
            action._read_shop_points = lambda _c, _img: 500
            action._read_slot_price = lambda _c, _img, _pos: 60
            action._click_ocr_or_fallback = fake_exchange
            action._confirm_exchange = lambda _c: True
            action._wait_after_consult_exchange = lambda _c: True
            action._finish_consult = lambda _c: finished.append(True)
            ctx = _make_context()

            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: bar_state[0]), \
                    patch.object(SHOP.logger, "info", create=True) as info_log:
                self.assertTrue(action.run_shop(ctx, wait_for_ready=False))

            self.assertEqual(bought, ["初星湯", "ブーストエキス"])
            self.assertEqual(finished, [True])
            self.assertTrue(
                any("第1格「初星黒酢」已达持有上限（2/2），跳过" in str(c.args[0]) for c in info_log.call_args_list),
                [c.args[0] for c in info_log.call_args_list],
            )

    def test_custom_end_enforces_pre_battle2_zero_and_overrides_and_stops_refresh_when_all_capped(self):
        """中场（本战 2 前）：pre_battle2_max=0 精确拒补；pre_battle2_max 独立覆盖 max；全满停刷不花 30P。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 初星黒酢(22): max=1, pre_battle2_max=2 -> 中场放宽至 2（已持有1，允许再买1瓶后停刷）
            # 初星湯(28): max=3, pre_battle2_max=0 -> 中场精确=0（已持有0也不补，绝不被 falsy 吞掉）
            # ブーストエキス(12): max=1 -> 未设二战前上限，回退 max=1（已持有1，已满）
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"custom_end_buy_drink": True, "drink_fallback_buy": False},
                drinks={
                    "shop_buy_drink_ids": [28, 22, 12],
                    "drink_limits": {
                        "22": {"max": 1, "pre_battle2_max": 2},
                        "28": {"max": 3, "pre_battle2_max": 0},
                        "12": {"max": 1},
                    },
                },
            )
            action = Consult()
            slots = action.CUSTOM_END_DRINK_SLOTS
            slot_names = {slots[0]: "初星湯", slots[1]: "初星黒酢"}
            redeemed = set()
            selected = [None]
            bought = []
            refreshes = []
            bar_img = _make_bar_frame(["初星黒酢", "ブーストエキス", None, None], by_name=self.by_name)
            bar_after = _make_bar_frame(["初星黒酢", "ブーストエキス", "初星黒酢", None], by_name=self.by_name)

            def fake_read(_c, pos, _idx):
                if pos in redeemed:
                    return "", None
                selected[0] = pos
                return slot_names[pos], bar_img

            def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
                if label == "交换する":
                    pos = selected[0]
                    bought.append(slot_names[pos])
                    redeemed.add(pos)

            action._read_shop_drink = fake_read
            action._wait_shop_points = lambda _c, _img, interval=False: 300
            action._read_slot_price = lambda _c, _img, _pos: 60
            action._click_ocr_or_fallback = fake_exchange
            action._confirm_custom_end_exchange = lambda _c: True
            action._wait_after_custom_end_exchange = lambda _c: True
            action._click = lambda _c, pos, **_kw: refreshes.append(pos)
            ctx = _make_context()

            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=lambda _c: bar_after if bought else bar_img), \
                    patch.object(SHOP.logger, "info", create=True) as info_log:
                action.buy_custom_end_drinks(ctx)

            # 跳过 初星湯 (0/0)，买入第 2 瓶 初星黒酢（1->2/2）；随后 3 项全满（0/0, 2/2, 1/1）直接停刷不花 30P
            self.assertEqual(bought, ["初星黒酢"])
            self.assertEqual(refreshes, [])
            self.assertTrue(
                any("第1格「初星湯」已达持有上限（0/0），跳过" in str(c.args[0]) for c in info_log.call_args_list),
                [c.args[0] for c in info_log.call_args_list],
            )

        # 场景 B：进店时显式名单全部 pre_battle2_max=0（无兜底）-> 0 扫格、0 刷新、不花 30P
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"custom_end_buy_drink": True, "drink_fallback_buy": False},
                drinks={
                    "shop_buy_drink_ids": [28, 22],
                    "drink_limits": {
                        "28": {"pre_battle2_max": 0},
                        "22": {"max": 2, "pre_battle2_max": 0},
                    },
                },
            )
            action = Consult()
            action._wait_shop_points = Mock(side_effect=AssertionError("名单全满时不应浪费读余额或刷新"))
            action._read_shop_drink = Mock(side_effect=AssertionError("名单全满时不应扫描货架"))
            action._click = Mock(side_effect=AssertionError("名单全满时不应花 30P 刷新"))
            bar_empty = _make_bar_frame([None, None, None, None], by_name=self.by_name)
            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=bar_empty):
                action.buy_custom_end_drinks(_make_context())

    def test_optimistic_bought_floor_prevents_overbuy_when_next_frame_unreadable(self):
        """同次进店确认购入后更新乐观下界 bought_floor，下帧读不清/延迟更新也不连买超限；未确认时不递增。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 初星黒酢(22) 上限 2，进店已持有 1
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"consult_buy_drink": True, "drink_fallback_buy": False},
                drinks={
                    "shop_buy_drink_ids": [22, 12],
                    "drink_limits": {"22": {"max": 2}, "12": {"max": 1}},
                },
            )
            action = Consult()
            slots = action.DRINK_SLOTS
            slot_names = {
                slots[0]: "初星黒酢",
                slots[1]: "初星黒酢",
                slots[2]: "ブーストエキス",
                slots[3]: "初星水",
            }
            redeemed = set()
            selected = [None]
            bought = []

            def fake_read(_c, pos, _idx):
                if pos in redeemed:
                    return "", None
                selected[0] = pos
                return slot_names[pos], object()

            def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
                if label == "交换する":
                    pos = selected[0]
                    bought.append(slot_names[pos])
                    redeemed.add(pos)

            # 第 1 轮清晰读到 1 瓶初星黒酢；第 2 轮故意返回全未知 (Counter(), 2) 模拟买后短暂读不清！
            bar_counts_seq = iter([
                (Counter({"初星黒酢": 1}), 0),
                (Counter(), 2),
                (Counter(), 3),
            ])
            action._count_held_shop_drinks = lambda _c, _img: next(bar_counts_seq, (Counter(), 3))
            action._read_shop_drink = fake_read
            action._read_shop_points = lambda _c, _img: 500
            action._read_slot_price = lambda _c, _img, _pos: 50
            action._click_ocr_or_fallback = fake_exchange
            action._confirm_exchange = lambda _c: True
            action._wait_after_consult_exchange = lambda _c: True
            action._finish_consult = lambda _c: None

            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
                self.assertTrue(action.run_shop(_make_context(), wait_for_ready=False))

            # 第 1 轮买初星黒酢 (1->floor 2)，第 2 轮即使 bar 读为空仍靠 floor=2 跳过第 2 格初星黒酢改买ブーストエキス，
            # 第 3 轮双双触达 floor 上限 (2/2, 1/1) 提前停买，绝不连买超限！
            self.assertEqual(bought, ["初星黒酢", "ブーストエキス"])

        # 场景 B：兜底购饮确认购入后同样更新 bought_floor，下帧读不清时绝不连买超兜底饮料上限
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"consult_buy_drink": True, "drink_fallback_buy": True},
                drinks={
                    "shop_buy_drink_ids": [],
                    "drink_limits": {"19": {"max": 1}},  # 初星スペシャル青汁 上限 1
                },
            )
            action_fb = Consult()
            slots = action_fb.DRINK_SLOTS
            slot_names_fb = {
                slots[0]: "初星スペシャル青汁",
                slots[1]: "初星スペシャル青汁",
                slots[2]: "初星水",
                slots[3]: "烏龍茶",
            }
            redeemed_fb = set()
            selected_fb = [None]
            bought_fb = []

            def read_fb(_c, pos, _idx):
                if pos in redeemed_fb:
                    return "", None
                selected_fb[0] = pos
                return slot_names_fb[pos], object()

            def exchange_fb(_c, _img, _roi, _exp, _fb, label, **_kw):
                if label == "交换する":
                    pos = selected_fb[0]
                    bought_fb.append(slot_names_fb[pos])
                    redeemed_fb.add(pos)

            action_fb._count_held_shop_drinks = lambda _c, _img: (Counter(), 1)
            action_fb._read_shop_drink = read_fb
            action_fb._read_shop_points = lambda _c, _img: 500
            action_fb._read_slot_price = lambda _c, _img, _pos: 50
            action_fb._click_ocr_or_fallback = exchange_fb
            action_fb._confirm_exchange = lambda _c: True
            action_fb._wait_after_consult_exchange = lambda _c: True
            action_fb._finish_consult = lambda _c: None

            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
                self.assertTrue(action_fb.run_shop(_make_context(), wait_for_ready=False))

            # 第 1 轮兜底买青汁(floor->1)，第 2 轮即使 bar 读不清也跳过第 2 格青汁改买初星水，青汁总计最多 1 瓶
            self.assertEqual(bought_fb.count("初星スペシャル青汁"), 1)
            self.assertIn("初星水", bought_fb)

    def test_unknown_bar_slots_never_block_purchase_and_aojiru_ocr_fn_is_wired(self):
        """保守底线：未知槽 unknown_count 绝不误算为满上限；深色青汁罐经 ocr_fn 识别后正常计入上限。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 初星黒酢(22) 上限 1，初星スペシャル青汁(19) 上限 1
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={"consult_buy_drink": True, "drink_fallback_buy": False},
                drinks={
                    "shop_buy_drink_ids": [19, 22],
                    "drink_limits": {"19": {"max": 1}, "22": {"max": 1}},
                },
            )
            # 槽 0：高碰撞低分彩块（unknown=1，绝不可计作初星黒酢）；槽 1：深色青汁罐（靠 ocr_fn 确认青汁=1）
            weird_colored = np.zeros((64, 64, 3), dtype=np.uint8)
            weird_colored[:, :32] = (15, 220, 20)
            weird_colored[:, 32:] = (220, 15, 220)
            weird_colored[::4, :] = (25, 45, 25)
            dark_green_can = np.full((64, 64, 3), (22, 95, 22), dtype=np.uint8)
            dark_green_can[14:50, 18:46] = (18, 125, 28)
            dark_green_can[14:50:4, 18:46] = (10, 45, 12)
            dark_green_can[14:50, 18:46:4] = (32, 160, 40)
            frame = _make_bar_frame([weird_colored, dark_green_can, None, None], by_name=self.by_name)

            ocr_calls = []

            def rec_aojiru(_node, img, pipeline_override=None):
                p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                if p.get("expected") == "青汁":
                    ocr_calls.append((img.shape, list(p["roi"])))
                    # 仅深色绿罐(G 远高于 R/B 且均值偏暗)命中「青汁」，杂色未知槽返回空
                    is_dark_green = float(img[:, :, 1].mean()) > float(img[:, :, 2].mean()) + 30 and float(img.mean()) < 120
                    if is_dark_green:
                        return NS(hit=True, filtered_results=[NS(text="青汁", score=0.96)])
                return NS(hit=False, filtered_results=[])

            ctx = _make_context(run_recognition=rec_aojiru)
            action = Consult()
            counts, unknown = action._count_held_shop_drinks(ctx, frame)
            self.assertEqual(counts, Counter({"初星スペシャル青汁": 1}))
            self.assertEqual(unknown, 1)
            self.assertTrue(ocr_calls)
            self.assertTrue(all(item == ((126, 126, 3), list(drink_vision.AOJIRU_OCR_ROI)) for item in ocr_calls))

            # 跑相谈：青汁已持有 1/1 被跳过，初星黒酢不受 unknown=1 误拦正常买入 1 瓶
            slots = action.DRINK_SLOTS
            slot_names = {slots[0]: "初星スペシャル青汁", slots[1]: "初星黒酢", slots[2]: "初星水", slots[3]: "烏龍茶"}
            redeemed = set()
            selected = [None]
            bought = []

            def fake_read(_c, pos, _idx):
                if pos in redeemed:
                    return "", None
                selected[0] = pos
                return slot_names[pos], frame

            def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
                if label == "交换する":
                    pos = selected[0]
                    bought.append(slot_names[pos])
                    redeemed.add(pos)

            action._read_shop_drink = fake_read
            action._read_shop_points = lambda _c, _img: 300
            action._read_slot_price = lambda _c, _img, _pos: 60
            action._click_ocr_or_fallback = fake_exchange
            action._confirm_exchange = lambda _c: True
            action._wait_after_consult_exchange = lambda _c: True
            action._finish_consult = lambda _c: None

            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=frame):
                self.assertTrue(action.run_shop(ctx, wait_for_ready=False))

            self.assertEqual(bought, ["初星黒酢"])

    def test_drink_fallback_buy_wiring_respects_caps_disabled_reserve_and_explicit_priority(self):
        """接通 custom_shop.drink_fallback_buy：默认关闭；开启后显式优先、兜底遵守上限/禁用/预算并写入下界。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 显式名单: 初星黒酢(22, max=1)；禁用: センブリソーダ(14) + 双战全关 初星ホエイプロテイン(18)；
            # 兜底上限: 初星スペシャル青汁(19, max=1)
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                custom_shop={
                    "consult_buy_drink": True,
                    "custom_end_buy_drink": True,
                    "drink_fallback_buy": True,
                    "drink_reserve": 100,
                },
                drinks={
                    "shop_buy_drink_ids": [22],
                    "disabled_drink_ids": [14],
                    "battle_rules": [
                        {
                            "id": "ban_protein",
                            "drink_id": 18,
                            "trigger": "remaining_turn",
                            "turn": 4,
                            "first_battle_enabled": False,
                            "second_battle_enabled": False,
                        }
                    ],
                    "drink_limits": {
                        "22": {"max": 1},
                        "19": {"max": 1, "pre_battle2_max": 0},
                    },
                },
            )
            ctx = _make_context()

            # 1) 相谈：初星黒酢已满 1/1 -> 显式无可买 -> 兜底跳过禁用(センブリソーダ/ホエイプロテイン)与超保留预算(青汁 120P 剩80<100)
            #    改选满足保留预算且评分最高的 ブーストエキス(60P 剩140>=100)
            action = Consult()
            slots = action.DRINK_SLOTS
            slot_names = {
                slots[0]: "初星黒酢",
                slots[1]: "センブリソーダ",
                slots[2]: "初星スペシャル青汁",
                slots[3]: "ブーストエキス",
            }
            slot_prices = {slots[0]: 60, slots[1]: 50, slots[2]: 120, slots[3]: 60}
            points_state = [200]
            redeemed = set()
            selected = [None]
            bought = []

            def fake_read(_c, pos, _idx):
                if pos in redeemed:
                    return "", None
                selected[0] = pos
                return slot_names[pos], object()

            def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
                if label == "交换する":
                    pos = selected[0]
                    bought.append(slot_names[pos])
                    redeemed.add(pos)
                    points_state[0] -= slot_prices[pos]

            action._count_held_shop_drinks = lambda _c, _img: (Counter({"初星黒酢": 1}), 0)
            action._read_shop_drink = fake_read
            action._read_shop_points = lambda _c, _img: points_state[0]
            action._read_slot_price = lambda _c, _img, pos: slot_prices[pos]
            action._click_ocr_or_fallback = fake_exchange
            action._confirm_exchange = lambda _c: True
            action._wait_after_consult_exchange = lambda _c: True
            action._finish_consult = lambda _c: None

            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
                self.assertTrue(action.run_shop(ctx, wait_for_ready=False))

            self.assertEqual(bought, ["ブーストエキス"])
            self.assertEqual(points_state[0], 140)

            # 2) 中场（pre_battle2_max=0 禁止青汁兜底）：货架为 青汁(pre_battle2_max=0) + ホエイプロテイン(双战全关)
            #    显式名单初星黒酢已满 1/1，但 drink_fallback_buy=True -> 允许刷新寻找未禁用未满上限的兜底饮料！
            interval_action = Consult()
            cslots = interval_action.CUSTOM_END_DRINK_SLOTS
            refresh_calls = []
            round_shelves = [
                {cslots[0]: "初星スペシャル青汁", cslots[1]: "初星ホエイプロテイン"},
                {cslots[0]: "未收录乱码名", cslots[1]: "初星水"},
            ]
            shelf_idx = [0]
            int_selected = [None]
            int_bought = []
            int_points = [250]

            def int_read(_c, pos, _idx):
                shelf = round_shelves[min(shelf_idx[0], len(round_shelves) - 1)]
                name = shelf.get(pos, "")
                if not name:
                    return "", None
                int_selected[0] = pos
                return name, object()

            def int_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
                if label == "交换する":
                    pos = int_selected[0]
                    name = round_shelves[shelf_idx[0]].pop(pos)
                    int_bought.append(name)
                    int_points[0] -= 150  # 买完剩 100 == drink_reserve，自然停止

            def int_click(_c, pos, **_kw):
                refresh_calls.append(pos)
                shelf_idx[0] += 1
                int_points[0] -= 30

            interval_action._count_held_shop_drinks = lambda _c, _img: (Counter({"初星黒酢": 1}), 0)
            interval_action._read_shop_drink = int_read
            interval_action._wait_shop_points = lambda _c, _img, interval=False: int_points[0]
            interval_action._read_slot_price = lambda _c, _img, _pos: 60
            interval_action._click_ocr_or_fallback = int_exchange
            interval_action._confirm_custom_end_exchange = lambda _c: True
            interval_action._wait_after_custom_end_exchange = lambda _c: True
            interval_action._click = int_click

            with patch.object(COMMON, "BASE_DIR", str(root)), \
                    patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    patch.object(COMMON, "_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(DRINKS.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
                interval_action.buy_custom_end_drinks(ctx)

            # 第 1 轮青汁(pre_battle2_max=0)与ホエイプロテイン(双战全关)均跳过 -> 刷新 1 次 -> 跳过非目录乱码名，买入初星水
            self.assertEqual(refresh_calls, [interval_action.CUSTOM_END_REFRESH_POS])
            self.assertEqual(int_bought, ["初星水"])

        # 3) 显式名单空 + drink_fallback_buy=True 仍正常走兜底；显式名单命中时永远优先显式而非更高分兜底
        action_prio = Consult()
        slots = action_prio.DRINK_SLOTS[:2]
        action_prio._read_shop_drink = lambda _c, pos, _i: (
            ("初星ホエイプロテイン", object()) if pos == slots[0] else ("初星水", object())
        )
        self.assertEqual(
            action_prio._select_priority_shop_drink(
                None,
                slots,
                priority_names=["初星水"],
                fallback_buy=True,
                profession="集中",
            ),
            "初星水",
        )
        self.assertEqual(
            action_prio._select_priority_shop_drink(
                None,
                slots,
                priority_names=[],
                fallback_buy=True,
                profession="集中",
            ),
            "初星ホエイプロテイン",
        )
        # 默认 fallback_buy=False 时不兜底
        self.assertIsNone(
            action_prio._select_priority_shop_drink(
                None,
                slots,
                priority_names=[],
                fallback_buy=False,
                profession="集中",
            )
        )


class HealFullHealthSkipTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        SHOP._hif_recovery.pending = None
        Custom._skip_heal_until = 0.0
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(setattr, SHOP._hif_recovery, "pending", None)
        self.addCleanup(setattr, Custom, "_skip_heal_until", 0.0)

    def test_full_health_from_hud_skips_with_zero_clicks_and_logs(self):
        """P1-7a：enabled=True 且 720p HUD 明确满血 (cur >= max > 0) 时 0 点击跳过并写日志。"""
        for health in ((33, 33), (35, 33)):
            with self.subTest(health=health):
                action = Custom()
                action._heal_entry_health = health
                action._heal_entry_points = 300
                action._click = Mock(side_effect=AssertionError("满血时严禁点击 HEAL_OPEN_POS"))
                action._read_p_points = Mock(side_effect=AssertionError("已读满血时不应再读 P 点"))
                ctx = NS(
                    tasker=NS(stopping=False),
                    get_node_data=lambda name: {"enabled": True} if name == action.HEAL_NODE else {},
                )
                with patch.object(Consult, "_v2_custom_shop", return_value=None), \
                        patch.object(SHOP.logger, "info", create=True) as info_log:
                    self.assertTrue(action._heal_before_customization(ctx))
                self.assertIsNone(action._heal_entry_health)
                self.assertTrue(
                    any("当前体力已满" in str(c.args[0]) and "跳过回体" in str(c.args[0]) for c in info_log.call_args_list)
                )

        # heal_reserve > 0 且入店未预读 _heal_entry_health，但在余额校验截图中读出满血 -> 同样 0 点击跳过
        action_res = Custom()
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        action_res._heal_reserve_points = lambda _c: 100
        action_res._read_p_points = lambda _c, _img: 220
        action_res._click = Mock(side_effect=AssertionError("reserve 截图中读出满血时严禁点击"))
        ctx_res = NS(
            tasker=NS(stopping=False),
            get_node_data=lambda name: {"enabled": True} if name == action_res.HEAL_NODE else {},
        )
        with patch.object(Consult, "_v2_custom_shop", return_value=None), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=frame), \
                patch.object(SHOP, "read_hud_stamina", return_value=(33, 33)):
            self.assertTrue(action_res._heal_before_customization(ctx_res))

        # _handle_main (_done_all=True) 离店前回血：HUD 满血直接跳过，不点 HEAL_OPEN_POS 也不浪费 _wait_shop_points
        action_exit = Custom()
        action_exit._done_all = True
        action_exit._shop_consumption_stopped = True
        action_exit._stamina_max_sampled = True
        exit_clicks = []
        action_exit._click = lambda _c, pos, **_kw: exit_clicks.append(pos)
        ctx_exit = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: frame))),
            ),
            get_node_data=lambda name: {"enabled": True} if name == action_exit.HEAL_NODE else {},
            run_recognition=lambda node, *_a, **_k: NS(hit=node == "ProduceHIF__ProduceHIFCardCustomFlag"),
        )
        with patch.object(Consult, "_v2_custom_shop", return_value=None), \
                patch.object(action_exit, "_customization_enabled", return_value=True), \
                patch.object(Consult, "_buy_custom_end_drinks_enabled", return_value=False), \
                patch.object(COMMON, "_hif_nonbattle_screencap", return_value=frame), \
                patch.object(SHOP, "read_hud_stamina", return_value=(33, 33)), \
                patch.object(Consult, "_wait_shop_points", side_effect=AssertionError("满血不应读稳定余额")):
            self.assertEqual(action_exit._handle_main(ctx_exit, frame), "exit")
        self.assertEqual(exit_clicks, [action_exit.TERMINATE_POS])

    def test_partial_health_or_none_keeps_original_dialog_and_algebraic_verification(self):
        """残血 (cur < max) 或 expected_health is None 或 (0, 0) 100% 保留原弹窗与 3 帧代数核验。"""
        for health in ((20, 35), None, (0, 0)):
            with self.subTest(health=health):
                frame = _make_heal_dialog_frame()
                action = Custom()
                action._heal_entry_health = health
                action._heal_entry_points = 300 if health is not None else None
                clicks = []
                plus_calls = [0]

                def run_rec(node, _img, pipeline_override=None):
                    if node == "ProduceHIF__ProduceHIFCardCustomFlag":
                        return NS(hit=True)
                    p = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    exp, roi = p.get("expected"), p.get("roi")
                    if exp == "体力回復確認":
                        return NS(hit=True)
                    if p.get("template") == "shopping_plus.png":
                        plus_calls[0] += 1
                        return NS(hit=True, box=[570, 920, 48, 48]) if plus_calls[0] == 1 else NS(hit=False)
                    if exp == "回復する":
                        return NS(hit=True, box=[460, 1130, 120, 50])
                    if exp == "キャンセル":
                        return NS(hit=True, box=[160, 1130, 120, 50])
                    if roi == [35, 400, 340, 44]:
                        return NS(hit=True, filtered_results=[NS(text="体力回復確認", score=0.98, box=[40, 405, 180, 32])])
                    if roi == [322, 619, 158, 70]:
                        return NS(hit=True, filtered_results=[NS(text="30/35", score=0.96, box=[330, 635, 90, 28])])
                    if roi == [295, 524, 140, 80]:
                        return NS(hit=True, filtered_results=[NS(text="+10", score=0.97, box=[320, 540, 60, 34])])
                    if roi == [45, 460, 620, 70]:
                        return NS(hit=True, filtered_results=[NS(text="体力を10回復しますか？", score=0.97, box=[70, 470, 420, 32])])
                    if roi == [285, 750, 115, 60]:
                        return NS(hit=True, filtered_results=[NS(text="300", score=0.97, box=[300, 766, 70, 28])])
                    if roi == [455, 750, 130, 60]:
                        return NS(hit=True, filtered_results=[NS(text="250", score=0.97, box=[470, 768, 70, 28])])
                    return NS(hit=False, filtered_results=[])

                ctx = NS(
                    tasker=NS(stopping=False),
                    run_recognition=run_rec,
                    get_node_data=lambda name: {"enabled": True} if name == action.HEAL_NODE else {},
                )
                with patch.object(Consult, "_v2_custom_shop", return_value=None), \
                        patch.object(COMMON, "_hif_nonbattle_screencap", return_value=frame), \
                        patch.object(COMMON, "wait_running", return_value=True), \
                        patch.object(COMMON, "click_running", side_effect=lambda _c, x, y, **_k: clicks.append((x, y)) or True):
                    self.assertTrue(action._heal_before_customization(ctx))

                # 必然打开弹窗并点加量；(20, 35) 与 None 代数校验通过点回復する，(0, 0) 代数不符安全取消
                self.assertEqual(clicks[0], action.HEAL_OPEN_POS)
                if health == (0, 0):
                    self.assertIn((220, 1155), clicks)
                    self.assertNotIn((520, 1155), clicks)
                else:
                    self.assertIn((520, 1155), clicks)


class ConsultExitHardeningTest(unittest.TestCase):
    def setUp(self):
        Consult._shop_finished_until = 0.0
        self.addCleanup(setattr, Consult, "_shop_finished_until", 0.0)

    def test_finish_only_waits_for_min_delay_and_balance_stability_on_real_frames(self):
        """#864：finish_only=True 在真 720p 帧上等待 >=1.0s 且顶部 P 点止滚，避免被动横幅锁输入。"""
        # 1) 静态余额帧：即使终了按钮立即可见，也至少等 >=1.0s
        action_static = Consult()
        clock = [0.0]
        settled = _make_shop_balance_frame(140)
        action_static._shop_visible = lambda _c, _img: True
        action_static._end_visible = lambda _c, _img: True
        ctx = NS(tasker=NS(stopping=False))

        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=settled), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
            self.assertTrue(action_static._wait_for_shop_ready(ctx, finish_only=True))
        self.assertGreaterEqual(clock[0], 1.0)
        self.assertLess(clock[0], 1.5)

        # 2) P 点滚动 2.4s 期间禁止提前返回，止滚连续 3 帧稳定后立即放行
        action_roll = Consult()
        clock2 = [0.0]
        tick = [0]
        roll_a = _make_shop_balance_frame(240)
        roll_b = _make_shop_balance_frame(40)
        action_roll._shop_visible = lambda _c, _img: True
        action_roll._end_visible = lambda _c, _img: True

        def next_frame(_c):
            tick[0] += 1
            if clock2[0] < 2.4:
                return roll_a if tick[0] % 2 else roll_b
            return settled

        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=next_frame), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock2[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock2.__setitem__(0, clock2[0] + s)):
            self.assertTrue(action_roll._wait_for_shop_ready(ctx, finish_only=True))
        self.assertGreaterEqual(clock2[0], 2.8)
        self.assertLess(clock2[0], 3.6)

        # 3) 非图像测试桩（frame is None）保持快速直通不击穿旧单测
        action_stub = Consult()
        clock3 = [0.0]
        action_stub._shop_visible = lambda _c, _img: True
        action_stub._end_visible = lambda _c, _img: True
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value="shop"), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock3[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock3.__setitem__(0, clock3[0] + s)):
            self.assertTrue(action_stub._wait_for_shop_ready(ctx, finish_only=True))
        self.assertLess(clock3[0], 1.0)

    def test_finish_consult_confirms_exit_retries_once_after_balance_settles_and_extends_guard(self):
        """#864：_finish_consult 离页确认、1.2s 后余额止滚补点 1 次并顺延保护窗、3.5s 有界退出。"""
        ctx = NS(tasker=NS(stopping=False))
        roll_a = _make_shop_balance_frame(240)
        roll_b = _make_shop_balance_frame(40)
        settled = _make_shop_balance_frame(140)

        # 1) 首次点终了后商店立即关闭 -> 0 补点、无额外等待
        action_fast = Consult()
        clock = [100.0]
        end_clicks = []
        action_fast._shop_visible = lambda _c, _img: False
        action_fast._click_ocr_or_fallback = lambda *_a, **_k: end_clicks.append(clock[0])
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=settled), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "time", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
            action_fast._finish_consult(ctx)
        self.assertEqual(len(end_clicks), 1)
        self.assertEqual(Consult._shop_finished_until, 100.0 + Consult.SHOP_FINISHED_GUARD_SECONDS)

        # 2) 点击后 0..1.6s 余额滚动（不盲补点），1.6s 后止滚并在下一帧确认稳定后补点 1 次且顺延 _shop_finished_until
        action_retry = Consult()
        clock2 = [200.0]
        tick = [0]
        end_clicks2 = []
        closed = [False]

        def click_end(*_a, **_k):
            end_clicks2.append(clock2[0])
            clock2[0] += 0.5
            if len(end_clicks2) == 2:
                closed[0] = True

        def cap_retry(_c):
            tick[0] += 1
            if clock2[0] < 201.6:
                return roll_a if tick[0] % 2 else roll_b
            return settled

        action_retry._click_ocr_or_fallback = click_end
        action_retry._shop_visible = lambda _c, _img: not closed[0]
        with patch.object(COMMON, "_hif_nonbattle_screencap", side_effect=cap_retry), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock2[0]), \
                patch.object(COMMON.time, "time", side_effect=lambda: clock2[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock2.__setitem__(0, clock2[0] + s)):
            action_retry._finish_consult(ctx)

        self.assertEqual(len(end_clicks2), 2)
        self.assertGreaterEqual(end_clicks2[1] - 200.0, 1.6)
        self.assertGreater(Consult._shop_finished_until, 200.0 + Consult.SHOP_FINISHED_GUARD_SECONDS)
        self.assertAlmostEqual(
            Consult._shop_finished_until,
            end_clicks2[1] + Consult.SHOP_FINISHED_GUARD_SECONDS,
            places=2,
        )

        # 3) 即使补点后仍停留在商店，最多补点 1 次并在 3.5s 有界退出，绝不点第 3 次
        action_stuck = Consult()
        clock3 = [300.0]
        end_clicks3 = []
        action_stuck._click_ocr_or_fallback = lambda *_a, **_k: end_clicks3.append(clock3[0])
        action_stuck._shop_visible = lambda _c, _img: True
        with patch.object(COMMON, "_hif_nonbattle_screencap", return_value=settled), \
                patch.object(COMMON.time, "monotonic", side_effect=lambda: clock3[0]), \
                patch.object(COMMON.time, "time", side_effect=lambda: clock3[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda s: clock3.__setitem__(0, clock3[0] + s)):
            action_stuck._finish_consult(ctx)

        self.assertEqual(len(end_clicks3), 2)
        self.assertGreaterEqual(end_clicks3[1] - 300.0, Consult.FINISH_RETRY_DELAY)
        self.assertLessEqual(clock3[0] - 300.0, Consult.FINISH_CONFIRM_TIMEOUT + 0.01)

    def test_consult_run_entry_respects_shop_finish_guard_window(self):
        """#864：ProduceHIFConsultAuto.run 入口命中退场保护窗时直接返回 True，不重复点相谈进店。"""
        ctx = NS(tasker=NS(stopping=False))
        action = Consult()
        action._open_consult = Mock(side_effect=AssertionError("退场保护窗内不应点击相谈入口"))
        action.run_shop = Mock(side_effect=AssertionError("退场保护窗内不应进入 run_shop"))

        with patch.object(COMMON.time, "time", return_value=500.0):
            Consult._shop_finished_until = 505.0
            self.assertTrue(action.run(ctx, None))

        # 保护窗过期后正常进入
        opened = []
        shopped = []
        action._open_consult = lambda _c: opened.append(True)
        action.run_shop = lambda _c, wait_for_ready=False: shopped.append(wait_for_ready) or True
        with patch.object(COMMON.time, "time", return_value=506.0):
            self.assertTrue(action.run(ctx, None))
        self.assertEqual(opened, [True])
        self.assertEqual(shopped, [True])


class ShopFileHygieneTest(unittest.TestCase):
    def test_shop_and_test_files_respect_line_width_and_no_drive_literals(self):
        drive_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
        for path in (
            ROOT / "extensions" / "hif" / "agent" / "hif" / "action" / "shop.py",
            pathlib.Path(__file__).resolve(),
        ):
            for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                self.assertIsNone(drive_re.search(line), f"{path.name}:{idx} 含盘符字面量")
                if path == pathlib.Path(__file__).resolve():
                    self.assertLessEqual(len(line), 144, f"{path.name}:{idx} 超过 144 字符")


if __name__ == "__main__":
    unittest.main()
