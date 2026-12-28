"""商店预算与保留 P 点数下限测试：定制刷新、相谈/定制后买饮 `drink_reserve` 与中场回血 `heal_reserve`。"""
import json
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from extensions.hif import strategy_v2
from tests.test_hif_behavior import COMMON, MODULES, PRODUCE, _ABSENT_V2_PATH, hif_patch

SHOP = MODULES["shop"]
Custom = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto
Consult = PRODUCE.ProduceHIF__ProduceHIFConsultAuto


def _write_v2_strategy(root: pathlib.Path, *, profession: str = "集中", **custom_shop_updates) -> pathlib.Path:
    doc = strategy_v2.blank_strategy_v2()
    doc["professions"][profession]["schedule"]["custom_shop"].update(custom_shop_updates)
    path = root / "config" / "hif" / "strategy_v2.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class ShopBudgetTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))
        self.context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))

    def test_refresh_checks_balance_before_and_after_one_click(self):
        for before, after, clicks, ended in (
            (None, None, 0, True), (0, None, 0, True), (39, None, 0, True),
            (40, 30, 1, True), (49, 39, 1, True), (50, 40, 1, False),
            (80, 60, 1, False), (80, 80, 1, True), (80, 90, 1, True),
            (80, None, 1, True),
        ):
            with self.subTest(before=before, after=after):
                action = Custom()
                action._queue = ["目标卡"]
                action._cur_card = "目标卡"
                action._click = Mock()
                # 刷新成功后名额稍后才显示，期间不可再次点击刷新。
                action._read_left = Mock(side_effect=[0, None, 2, 2])
                values = [before, after] if clicks else [before]
                with patch.object(Consult, "_wait_shop_points", side_effect=values) as read, \
                        hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                        patch.object(COMMON.time, "sleep"):
                    self.assertEqual(action._refresh_custom_shop(self.context, object()), "refresh")
                self.assertEqual(action._click.call_count, clicks)
                self.assertEqual(read.call_count, 1 + clicks)
                self.assertEqual(action._done_all, ended)
                self.assertFalse(action.done_cards)
                if ended:
                    self.assertTrue(action._shop_consumption_stopped)
                    self.assertIn("目标卡", action.skipped_cards)

    def test_deducted_balance_with_unreadable_slots_never_repeats_refresh(self):
        action = Custom()
        action._queue = ["目标卡"]
        action._click = Mock()
        action._read_left = Mock(return_value=None)
        with patch.object(Consult, "_wait_shop_points", side_effect=[80, 60]), \
                hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                patch.object(COMMON.time, "sleep"):
            self.assertEqual(action._refresh_custom_shop(self.context, object()), "refresh")
        action._click.assert_called_once()
        self.assertTrue(action._done_all)
        self.assertIn("刷新成功", action.skipped_cards["目标卡"])

    def test_stop_during_refresh_does_not_read_or_click_again(self):
        action = Custom()
        action._click = Mock(side_effect=lambda *_a, **_kw: setattr(self.context.tasker, "stopping", True))
        with patch.object(Consult, "_wait_shop_points", return_value=80) as read, \
                hif_patch("_hif_nonbattle_screencap") as capture:
            self.assertEqual(action._refresh_custom_shop(self.context, object()), "stopped")
        action._click.assert_called_once()
        read.assert_called_once()
        capture.assert_not_called()

    def test_existing_slots_enter_without_balance_reads(self):
        action = Custom()
        action._read_left = Mock(return_value=1)
        action._click = Mock()
        self.context.run_recognition = lambda *_a: SimpleNamespace(hit=False)
        with patch.object(Consult, "_wait_shop_points") as read, \
                hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                patch.object(COMMON.time, "sleep"):
            self.assertEqual(action._handle_main(self.context, object()), "enter")
        read.assert_not_called()
        action._click.assert_called_once_with(self.context, action.CUSTOMIZE_POS, delay=1.0)

    def test_confirmed_submission_continues_current_card_without_returning_to_shop(self):
        action = Custom()
        action.custom_cards = {"目标卡": {"menu": []}}
        action._load_custom_cards = Mock()
        action._customization_enabled = Mock(return_value=True)
        action._heal_before_customization = Mock(return_value=True)
        events = []
        action._handle_main = Mock(side_effect=lambda *_a: events.append("main") or ("enter" if len(events) == 1 else "exit"))
        action._handle_select = Mock(side_effect=["detail", "back"])
        action._handle_detail_execute = Mock(side_effect=lambda *_a: events.append("execute") or ("confirm" if events.count("execute") == 1 else "list"))
        action._handle_execution_confirmation = Mock(return_value="execute")
        action._wait_custom_page = Mock(return_value=True)
        action._click = Mock()
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, "_load_hif_profession", return_value="集中"), \
                patch.object(Consult, "_wait_shop_points") as read:
            self.assertTrue(action._run_inner(self.context, None))
        self.assertEqual(events, ["main", "execute", "execute", "main"])
        action._click.assert_not_called()
        read.assert_not_called()


class ShopReserveHelpersTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        self.addCleanup(COMMON.clear_task_strategy_snapshot)

    def test_reads_reserve_points_from_v2_and_defaults_to_zero_when_absent_or_invalid(self):
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            get_node_data=lambda name: {"max_hit": 2} if name == "ProduceHIF__ProduceHIFProfessionFlag" else None,
        )
        with hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)):
            self.assertEqual(Consult._drink_reserve_points(ctx), 0)
            self.assertEqual(Consult._heal_reserve_points(ctx), 0)
            self.assertEqual(Custom._heal_reserve_points(ctx), 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(root, profession="集中", heal_reserve=120, drink_reserve=80)
            with hif_patch("BASE_DIR", str(root)), hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)):
                self.assertEqual(Consult._heal_reserve_points(ctx), 120)
                self.assertEqual(Custom._heal_reserve_points(ctx), 120)
                self.assertEqual(Consult._drink_reserve_points(ctx), 80)

        # 非法或非正值一律安全归零（含 bool 防止 True 被误当 1）
        for bad in (0, -50, True, False, None, "100", 12.5):
            with self.subTest(bad=bad):
                self.assertEqual(Consult._parse_reserve_points({"drink_reserve": bad}, "drink_reserve"), 0)
                self.assertEqual(Consult._parse_reserve_points({"heal_reserve": bad}, "heal_reserve"), 0)
        self.assertEqual(Consult._parse_reserve_points(None, "drink_reserve"), 0)


class DrinkReserveBudgetTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))
        self.context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
                ),
            ),
        )

    def test_select_priority_drink_respects_reserve_boundaries_and_conservative_skips(self):
        action = Consult()
        slots = action.DRINK_SLOTS[:3]
        names = {slots[0]: "初星スペシャル青汁", slots[1]: "初星水", slots[2]: "烏龍茶"}
        action._read_shop_drink = lambda _ctx, pos, _idx: (names[pos], object())

        # 1) 第1格 80P 买后剩 70 < 100 跳过；第2格 50P 买后剩 100 == 100 允许购买
        prices = {slots[0]: 80, slots[1]: 50, slots[2]: 30}
        action._read_slot_price = lambda _ctx, _img, pos: prices[pos]
        with patch.object(SHOP.logger, "info", create=True) as info_log:
            chosen = action._select_priority_shop_drink(
                self.context, slots, ["初星スペシャル青汁", "初星水", "烏龍茶"], 150, 100
            )
        self.assertEqual(chosen, "初星水")
        self.assertTrue(
            any("买后剩余P点=70P < 买饮保留下限=100P" in str(call.args[0]) for call in info_log.call_args_list)
        )

        # 2) drink_reserve > 0 且 available_points is None → 保守跳过全部
        action._read_slot_price = Mock(side_effect=AssertionError("P点未知时不应再调用读价"))
        with patch.object(SHOP.logger, "warning", create=True) as warn_log:
            self.assertIsNone(
                action._select_priority_shop_drink(
                    self.context, slots, ["初星スペシャル青汁", "初星水"], None, 100
                )
            )
        self.assertTrue(any("当前P点未知" in str(call.args[0]) for call in warn_log.call_args_list))

        # 3) drink_reserve > 0 且 price is None → 保守跳过该格（若后格有明确可买价仍可选后格）
        prices_partial = {slots[0]: None, slots[1]: 50, slots[2]: None}
        action._read_slot_price = lambda _ctx, _img, pos: prices_partial[pos]
        with patch.object(SHOP.logger, "warning", create=True) as warn_log:
            self.assertEqual(
                action._select_priority_shop_drink(
                    self.context, slots, ["初星スペシャル青汁", "初星水"], 150, 100
                ),
                "初星水",
            )
        self.assertTrue(any("价格未知" in str(call.args[0]) for call in warn_log.call_args_list))

        # 全格价格均未知 → 返回 None 并置 _last_selection_price_unknown=True
        action._read_slot_price = lambda *_a: None
        self.assertIsNone(
            action._select_priority_shop_drink(
                self.context, slots, ["初星スペシャル青汁", "初星水"], 200, 100
            )
        )
        self.assertTrue(action._last_selection_price_unknown)

        # 4) drink_reserve == 0 保持原行为：available_points=None 或 price=None 均允许购买
        action._read_slot_price = lambda *_a: None
        self.assertEqual(
            action._select_priority_shop_drink(
                self.context, slots, ["初星スペシャル青汁", "初星水"], None, 0
            ),
            "初星スペシャル青汁",
        )
        self.assertEqual(
            action._select_priority_shop_drink(
                self.context, slots, ["初星スペシャル青汁", "初星水"], 150, 0
            ),
            "初星スペシャル青汁",
        )

    def test_select_priority_drink_allows_exact_reserve_with_real_sale_price_ocr(self):
        """SALE 原价 100P → 折后现价 50P，当前 150P、保留 100P 时 150 - 50 == 100 须允许购买。"""
        for slots in (Consult.DRINK_SLOTS[:1], Consult.CUSTOM_END_DRINK_SLOTS[:1]):
            with self.subTest(slots=slots):
                pos = slots[0]
                bx = pos[0] - Consult.SLOT_BOX_HALF
                by = pos[1] - Consult.SLOT_BOX_HALF

                def run_rec(_node, _img, pipeline_override=None):
                    cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    if cfg["roi"] == [bx + 24, by + 112, 104, 23]:
                        return SimpleNamespace(
                            hit=True,
                            filtered_results=[SimpleNamespace(text="SALE", score=0.96, box=[bx + 26, by + 113, 50, 20])],
                        )
                    if cfg["roi"] == [bx + 68, by + 132, 60, 35]:
                        return SimpleNamespace(
                            hit=True,
                            filtered_results=[SimpleNamespace(text="50", score=0.98, box=[bx + 74, by + 136, 36, 26])],
                        )
                    return SimpleNamespace(
                        hit=True,
                        filtered_results=[SimpleNamespace(text="100", score=0.98, box=[bx + 32, by + 136, 48, 26])],
                    )

                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False), run_recognition=run_rec)
                action = Consult()
                action._read_shop_drink = lambda _c, _p, _i: ("初星スペシャル青汁", object())
                self.assertEqual(
                    action._select_priority_shop_drink(ctx, slots, ["初星スペシャル青汁"], 150, 100),
                    "初星スペシャル青汁",
                )
                # 若余额仅 149P，149 - 50 = 99 < 100 则跳过
                self.assertIsNone(
                    action._select_priority_shop_drink(ctx, slots, ["初星スペシャル青汁"], 149, 100)
                )

    def test_consult_run_shop_stops_before_scan_when_points_at_or_below_reserve_or_unknown(self):
        for current_points, expect_warn in ((100, False), (80, False), (None, True)):
            with self.subTest(current_points=current_points):
                action = Consult()
                action._shop_finish_guard_active = lambda: False
                action._buy_drinks_enabled = lambda _c: True
                action._delete_card_enabled = lambda _c: False
                action._drink_reserve_points = lambda _c: 100
                action._read_shop_points = lambda _c, _img: current_points
                action._select_priority_shop_drink = Mock(side_effect=AssertionError("不应扫描货架"))
                finished = []
                action._finish_consult = lambda _c: finished.append(True)

                with hif_patch("_hif_drink_priority_names", return_value=["初星水"]), \
                        patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                        patch.object(SHOP.logger, "info", create=True) as info_log, \
                        patch.object(SHOP.logger, "warning", create=True) as warn_log:
                    self.assertTrue(action.run_shop(self.context, wait_for_ready=False))

                self.assertEqual(finished, [True])
                if expect_warn:
                    self.assertTrue(any("当前P点未知" in str(c.args[0]) for c in warn_log.call_args_list))
                else:
                    self.assertTrue(
                        any(
                            f"当前P点={current_points}P ≤ 买饮保留下限=100P，跳过买饮" in str(c.args[0])
                            for c in info_log.call_args_list
                        )
                    )

    def test_consult_run_shop_multi_buy_enforces_drink_reserve_across_updated_points(self):
        action = Consult()
        action._shop_finish_guard_active = lambda: False
        action._buy_drinks_enabled = lambda _c: True
        action._delete_card_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 100

        slots = action.DRINK_SLOTS
        slot_names = {
            slots[0]: "初星スペシャル青汁",
            slots[1]: "初星水",
            slots[2]: "烏龍茶",
            slots[3]: "ほっと緑茶",
        }
        # 初始 190P，保留 100P：
        # 第1轮：第1格 100P (剩90<100 跳过)，第2格 50P (剩140>=100 买入) → 余额变为 140P
        # 第2轮：第3格 40P (剩100==100 买入) → 余额变为 100P
        # 第3轮：余额 100 <= 100 → 提前停止并终了，不买第4格 30P
        slot_prices = {slots[0]: 100, slots[1]: 50, slots[2]: 40, slots[3]: 30}
        points_state = [190]
        redeemed = set()
        selected_slot = [None]
        bought = []
        finished = []

        def fake_read_drink(_c, pos, _idx):
            if pos in redeemed:
                return "", None
            selected_slot[0] = pos
            return slot_names[pos], object()

        def fake_exchange(_c, _img, _roi, _exp, _fb, label, **_kw):
            if label == "交换する":
                pos = selected_slot[0]
                bought.append(slot_names[pos])
                redeemed.add(pos)
                points_state[0] -= slot_prices[pos]

        action._read_shop_drink = fake_read_drink
        action._read_shop_points = lambda _c, _img: points_state[0]
        action._read_slot_price = lambda _c, _img, pos: slot_prices[pos]
        action._click_ocr_or_fallback = fake_exchange
        action._confirm_exchange = lambda _c: True
        action._wait_after_consult_exchange = lambda _c: True
        action._finish_consult = lambda _c: finished.append(True)

        with hif_patch(
            "_hif_drink_priority_names",
            return_value=["初星スペシャル青汁", "初星水", "烏龍茶", "ほっと緑茶"],
        ), patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            self.assertTrue(action.run_shop(self.context, wait_for_ready=False))

        self.assertEqual(bought, ["初星水", "烏龍茶"])
        self.assertEqual(points_state[0], 100)
        self.assertEqual(finished, [True])

    def test_consult_run_shop_zero_reserve_keeps_legacy_unknown_points_behavior(self):
        action = Consult()
        action._shop_finish_guard_active = lambda: False
        action._buy_drinks_enabled = lambda _c: True
        action._delete_card_enabled = lambda _c: False
        action._drink_reserve_points = lambda _c: 0
        action._read_shop_points = lambda _c, _img: None

        seen_args = []

        def legacy_four_arg_selector(ctx, slots, names, avail):
            seen_args.append((ctx, slots, names, avail))
            return None

        action._select_priority_shop_drink = legacy_four_arg_selector
        action._finish_consult = lambda _c: None

        with hif_patch("_hif_drink_priority_names", return_value=["初星水"]), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            self.assertTrue(action.run_shop(self.context, wait_for_ready=False))

        self.assertEqual(len(seen_args), 1)
        self.assertIsNone(seen_args[0][3])

    def test_custom_end_buy_drinks_enforces_reserve_stop_exact_buy_multi_buy_and_no_over_refresh(self):
        # 1) points_before <= drink_reserve 直接停止，不扫货架、不刷新
        for points in (100, 70):
            with self.subTest(stop_points=points):
                action = Consult()
                action._buy_custom_end_drinks_enabled = lambda _c: True
                action._drink_reserve_points = lambda _c: 100
                action._wait_shop_points = lambda _c, _img, interval=False: points
                action._select_priority_shop_drink = Mock(side_effect=AssertionError("不应扫描货架"))
                action._click = Mock(side_effect=AssertionError("不应点击刷新或购买"))
                with hif_patch("_hif_drink_priority_names", return_value=["初星水"]), \
                        patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False), \
                        patch.object(SHOP.logger, "info", create=True) as info_log:
                    action.buy_custom_end_drinks(self.context)
                self.assertTrue(
                    any(
                        f"当前P点={points}P ≤ 买饮保留下限=100P，跳过买饮" in str(c.args[0])
                        for c in info_log.call_args_list
                    )
                )

        # 2) 连买 + 恰好等于保留下限：190P → 买 50P 剩 140P → 买 40P(SALE) 剩 100P == 100P → 停止且不刷新
        action = Consult()
        action._buy_custom_end_drinks_enabled = lambda _c: True
        action._drink_reserve_points = lambda _c: 100
        slots = action.CUSTOM_END_DRINK_SLOTS
        slot_names = {slots[0]: "初星水", slots[1]: "烏龍茶"}
        slot_prices = {slots[0]: 50, slots[1]: 40}
        points_state = [190]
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

        action._wait_shop_points = lambda _c, _img, interval=False: points_state[0]
        action._read_shop_drink = fake_read
        action._read_slot_price = lambda _c, _img, pos: slot_prices[pos]
        action._click_ocr_or_fallback = fake_exchange
        action._confirm_custom_end_exchange = lambda _c: True
        action._wait_after_custom_end_exchange = lambda _c: True
        action._click = Mock(side_effect=AssertionError("不应触发刷新"))

        with hif_patch("_hif_drink_priority_names", return_value=["初星水", "烏龍茶"]), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action.buy_custom_end_drinks(self.context)

        self.assertEqual(bought, ["初星水", "烏龍茶"])
        self.assertEqual(points_state[0], 100)

        # 3) 货架饮品价格未知（price=None）时保守跳过且不浪费刷新
        action_unknown = Consult()
        action_unknown._buy_custom_end_drinks_enabled = lambda _c: True
        action_unknown._drink_reserve_points = lambda _c: 100
        action_unknown._wait_shop_points = lambda _c, _img, interval=False: 220
        action_unknown._read_shop_drink = lambda _c, pos, _i: ("初星水", object()) if pos == slots[0] else ("无关饮", object())
        action_unknown._read_slot_price = lambda *_a: None
        action_unknown._click = Mock(side_effect=AssertionError("价格未知时不应刷新"))
        with hif_patch("_hif_drink_priority_names", return_value=["初星水"]), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action_unknown.buy_custom_end_drinks(self.context)

        # 4) 可用预算 < 50P（如 130P、保留 100P、当前格 50P 跳过）不点刷新，防止刷新费跌破保留下限
        action_low_margin = Consult()
        action_low_margin._buy_custom_end_drinks_enabled = lambda _c: True
        action_low_margin._drink_reserve_points = lambda _c: 100
        action_low_margin._wait_shop_points = lambda _c, _img, interval=False: 130
        action_low_margin._read_shop_drink = lambda _c, pos, _i: ("初星水", object())
        action_low_margin._read_slot_price = lambda *_a: 50
        action_low_margin._click = Mock(side_effect=AssertionError("可用预算不足50P时不应刷新"))
        with hif_patch("_hif_drink_priority_names", return_value=["初星水"]), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action_low_margin.buy_custom_end_drinks(self.context)

        # 5) 真实 Schema v2 配置端到端驱动 drink_reserve（相谈买饮）
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(
                root, profession="集中", consult_buy_drink=True, drink_reserve=120
            )
            ctx_v2 = SimpleNamespace(
                tasker=self.context.tasker,
                get_node_data=lambda name: {"max_hit": 2} if name == "ProduceHIF__ProduceHIFProfessionFlag" else None,
            )
            action_v2 = Consult()
            action_v2._shop_finish_guard_active = lambda: False
            action_v2._delete_card_enabled = lambda _c: False
            action_v2._read_shop_points = lambda _c, _img: 120
            action_v2._select_priority_shop_drink = Mock(side_effect=AssertionError("v2 drink_reserve=120 时不应扫描货架"))
            finished_v2 = []
            action_v2._finish_consult = lambda _c: finished_v2.append(True)
            with hif_patch("BASE_DIR", str(root)), \
                    hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    hif_patch("_hif_drink_priority_names", return_value=["初星水"]), \
                    patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
                self.assertTrue(action_v2.run_shop(ctx_v2, wait_for_ready=False))
            self.assertEqual(finished_v2, [True])


class HealReserveBudgetTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)
        Custom._skip_heal_until = 0.0
        self.addCleanup(COMMON.clear_task_strategy_snapshot)
        self.addCleanup(PRODUCE._hif_recovery.reset, None)
        self.addCleanup(setattr, Custom, "_skip_heal_until", 0.0)

    def _make_context(self, *, heal_enabled: bool = True):
        return SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
                ),
            ),
            get_node_data=lambda name: (
                {"max_hit": 2}
                if name == "ProduceHIF__ProduceHIFProfessionFlag"
                else {"enabled": heal_enabled}
            ),
            run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=True),
        )

    def test_read_p_points_reuses_calibrated_interval_shop_roi(self):
        seen = []

        def run_rec(_node, _img, pipeline_override=None):
            seen.append(pipeline_override["ProduceHIF__ProduceRecognitionScore"])
            return SimpleNamespace(
                hit=True,
                filtered_results=[SimpleNamespace(text="1,250", box=[340, 82, 86, 28])],
            )

        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False), run_recognition=run_rec)
        self.assertEqual(Custom._read_p_points(ctx, object()), 1250)
        self.assertEqual(seen[-1]["roi"], [320, 80, 130, 60])

    def test_heal_skipped_without_opening_dialog_when_points_at_or_below_reserve(self):
        for current_points in (120, 80):
            with self.subTest(current_points=current_points):
                action = Custom()
                action._heal_reserve_points = lambda _c: 120
                action._read_p_points = Mock(return_value=current_points)
                action._click = Mock(side_effect=AssertionError("余额不大于回血保留下限时不得点 HEAL_OPEN_POS"))
                with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                        patch.object(SHOP.logger, "info", create=True) as info_log:
                    self.assertTrue(action._heal_before_customization(self._make_context()))
                action._read_p_points.assert_called_once()
                self.assertTrue(
                    any(
                        f"当前P点={current_points}P ≤ 回血保留下限=120P，跳过回血" in str(c.args[0])
                        for c in info_log.call_args_list
                    )
                )

    def test_heal_conservatively_skipped_when_points_unreadable_and_reserve_positive(self):
        action = Custom()
        action._heal_reserve_points = lambda _c: 120
        action._read_p_points = Mock(return_value=None)
        action._click = Mock(side_effect=AssertionError("P点无法确认时不得点 HEAL_OPEN_POS"))
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                patch.object(SHOP.logger, "warning", create=True) as warn_log:
            self.assertTrue(action._heal_before_customization(self._make_context()))
        action._read_p_points.assert_called_once()
        self.assertTrue(
            any(
                "设置了回血保留下限=120P，但无法确认当前P点，保守跳过回血" in str(c.args[0])
                for c in warn_log.call_args_list
            )
        )

    def test_heal_proceeds_normally_when_points_strictly_above_reserve(self):
        action = Custom()
        action._heal_reserve_points = lambda _c: 120
        action._read_p_points = Mock(return_value=121)
        action._heal_dialog_visible = lambda *_a: True
        action._heal_plus_pos = lambda *_a: action.HEAL_PLUS_POS
        action._heal_button_pos = lambda *_a, cancel=False: action.HEAL_CANCEL_POS if cancel else action.HEAL_CONFIRM_POS
        action._wait_heal_shop = lambda *_a: True
        clicks = []
        action._click = lambda _c, pos, **_kw: clicks.append(pos)

        with hif_patch("_hif_nonbattle_screencap", return_value=object()), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._heal_before_customization(self._make_context()))

        action._read_p_points.assert_called_once()
        self.assertEqual(clicks, [action.HEAL_OPEN_POS] + [action.HEAL_PLUS_POS] * 10 + [action.HEAL_CONFIRM_POS])

    def test_heal_reserve_zero_does_not_call_read_p_points_or_extra_screencap(self):
        action = Custom()
        action._read_p_points = Mock(side_effect=AssertionError("heal_reserve=0 时不应调用 _read_p_points"))
        action._heal_dialog_visible = lambda *_a: True
        action._heal_plus_pos = lambda *_a: None
        action._heal_button_pos = lambda *_a, cancel=False: action.HEAL_CANCEL_POS if cancel else action.HEAL_CONFIRM_POS
        action._wait_heal_shop = lambda *_a: True
        clicks = []
        action._click = lambda _c, pos, **_kw: clicks.append(pos)

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(root, profession="集中", interval_heal=True, heal_reserve=0)
            with hif_patch("BASE_DIR", str(root)), \
                    hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    hif_patch("_hif_nonbattle_screencap", return_value=object()) as cap, \
                    patch.object(COMMON.time, "sleep"):
                self.assertTrue(action._heal_before_customization(self._make_context()))

        # 精确 3 次截图（确认弹窗1 + 检查加号1 + 取消弹窗1），无额外预算截图
        self.assertEqual(cap.call_count, 3)
        self.assertEqual(clicks, [action.HEAL_OPEN_POS, action.HEAL_CANCEL_POS])

    def test_heal_reserve_respects_stop_during_budget_read(self):
        action = Custom()
        ctx = self._make_context()
        action._heal_reserve_points = lambda _c: 100

        def stop_on_read(_ctx, _img):
            ctx.tasker.stopping = True
            return None

        action._read_p_points = stop_on_read
        action._click = Mock(side_effect=AssertionError("停止时不得点击"))
        with hif_patch("_hif_nonbattle_screencap", return_value=object()):
            self.assertFalse(action._heal_before_customization(ctx))

    def test_v2_strategy_end_to_end_heal_reserve_allows_entry_heal_and_skips_exit_heal(self):
        """端到端校验 Schema v2 heal_reserve：进店 200P > 120P 允许回血，离店 100P ≤ 120P 跳过回血。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            v2_path = _write_v2_strategy(
                root,
                profession="集中",
                enabled=True,
                interval_heal=True,
                heal_reserve=120,
                custom_end_buy_drink=False,
            )
            action = Custom()
            action._heal_dialog_visible = lambda *_a: True
            action._heal_plus_pos = lambda *_a: None
            action._heal_button_pos = lambda *_a, cancel=False: action.HEAL_CANCEL_POS if cancel else action.HEAL_CONFIRM_POS
            action._wait_heal_shop = lambda *_a: True
            clicks = []
            action._click = lambda _c, pos, **_kw: clicks.append(pos)
            points_seq = iter([200, 100])
            action._read_p_points = lambda _c, _img: next(points_seq)

            with hif_patch("BASE_DIR", str(root)), \
                    hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)), \
                    hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(COMMON.time, "sleep"):
                self.assertTrue(action._heal_before_customization(self._make_context()))
                self.assertEqual(clicks, [action.HEAL_OPEN_POS, action.HEAL_CANCEL_POS])
                clicks.clear()
                self.assertTrue(action._heal_before_customization(self._make_context()))
                self.assertEqual(clicks, [])


class ShopSlotRedeemedRoiTest(unittest.TestCase):
    def test_redeemed_roi_matches_upstream_box_offset_for_interval_and_consult_slots(self):
        action = Consult()
        image = SimpleNamespace(shape=(1280, 720, 3))

        cases = [
            (action.CUSTOM_END_DRINK_SLOTS[0], [380, 742, 114, 62], 826),
            (action.CUSTOM_END_DRINK_SLOTS[1], [540, 742, 114, 62], 826),
            (action.DRINK_SLOTS[0], [71, 715, 114, 62], 799),
            (action.DRINK_SLOTS[1], [225, 715, 114, 62], 799),
            (action.DRINK_SLOTS[2], [380, 715, 114, 62], 799),
            (action.DRINK_SLOTS[3], [535, 715, 114, 62], 799),
            ((437, 731), [380, 716, 114, 62], 800),
        ]
        for pos, expected_roi, price_top_y in cases:
            with self.subTest(pos=pos):
                slot_x = pos[0] - action.SLOT_BOX_HALF
                slot_y = pos[1] - action.SLOT_BOX_HALF
                self.assertEqual(expected_roi, [slot_x + 6, slot_y + 48, 114, 62])
                self.assertLess(expected_roi[1] + expected_roi[3], price_top_y)

                captured = []

                def run_rec(_node, _img, pipeline_override=None):
                    cfg = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                    captured.append(cfg)
                    return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="交換済")])

                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False), run_recognition=run_rec)
                self.assertTrue(action._shop_slot_redeemed(ctx, image, pos))
                self.assertEqual(captured[-1]["roi"], expected_roi)
                self.assertEqual(captured[-1]["expected"], action.REDEEMED_EXPECTED)

    def test_redeemed_returns_false_for_empty_ocr_or_small_image(self):
        action = Consult()
        full_image = SimpleNamespace(shape=(1280, 720, 3))
        small_image = SimpleNamespace(shape=(400, 300, 3))
        ctx_miss = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=False, filtered_results=[]),
        )
        ctx_fail = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=Mock(side_effect=AssertionError("尺寸不足时不应调用 OCR")),
        )
        self.assertFalse(action._shop_slot_redeemed(ctx_miss, full_image, action.CUSTOM_END_DRINK_SLOTS[0]))
        self.assertFalse(action._shop_slot_redeemed(ctx_fail, small_image, action.CUSTOM_END_DRINK_SLOTS[0]))


if __name__ == "__main__":
    unittest.main()
