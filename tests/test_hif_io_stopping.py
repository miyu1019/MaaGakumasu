"""统一可中断交互底座、路径解析与全模块 stopping 漏洞回归测试。"""
import pathlib
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np

from test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch
from extensions.hif.recovery import state as _hif_recovery


def _load_ui_ops():
    return MODULES["shop"].ui_ops


class CommonPathAndPrimitivesTest(unittest.TestCase):
    def test_root_resolvers_prefer_runtime_then_single_layer_then_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            ext = root / "extensions" / "hif"
            (ext / "catalog").mkdir(parents=True)
            (ext / "resource" / "base" / "image" / "hif").mkdir(parents=True)
            (ext / "tasks").mkdir(parents=True)
            (ext / "tasks" / "produce_hif.json").write_text("{}", encoding="utf-8")
            (ext / "lang").mkdir(parents=True)
            (ext / "lang" / "zh-CN.json").write_text("{}", encoding="utf-8")

            with patch.object(COMMON, "BASE_DIR", str(root)), patch.object(COMMON, "EXT_DIR", str(ext)):
                self.assertEqual(COMMON.hif_catalog_root(), ext / "catalog")
                self.assertEqual(COMMON.hif_resource_root(), ext / "resource" / "base")
                self.assertEqual(COMMON.hif_tasks_root(), ext / "tasks")
                self.assertEqual(COMMON.hif_lang_root(), ext / "lang")

                # 单层 assets/ 存在后优先于旧布局
                (root / "assets" / "resource" / "base" / "image" / "hif").mkdir(parents=True)
                (root / "assets" / "tasks").mkdir(parents=True)
                (root / "assets" / "tasks" / "produce_hif.json").write_text("{}", encoding="utf-8")
                (root / "assets" / "lang").mkdir(parents=True)
                (root / "assets" / "lang" / "zh-CN.json").write_text("{}", encoding="utf-8")
                self.assertEqual(COMMON.hif_resource_root(), root / "assets" / "resource" / "base")
                self.assertEqual(COMMON.hif_tasks_root(), root / "assets" / "tasks")
                self.assertEqual(COMMON.hif_lang_root(), root / "assets" / "lang")

                # 运行包根 resource/base、tasks、lang 最高优先
                (root / "resource" / "base").mkdir(parents=True)
                (root / "tasks").mkdir(parents=True)
                (root / "lang").mkdir(parents=True)
                self.assertEqual(COMMON.hif_resource_root(), root / "resource" / "base")
                self.assertEqual(COMMON.hif_tasks_root(), root / "tasks")
                self.assertEqual(COMMON.hif_lang_root(), root / "lang")

    def test_normalized_image_and_scale_point(self):
        frame_720 = np.zeros((1280, 720, 3), dtype=np.uint8)
        frame_1080 = np.zeros((1920, 1080, 3), dtype=np.uint8)
        square = np.zeros((720, 720, 3), dtype=np.uint8)
        with hif_patch("cv2", cv2):
            self.assertIs(COMMON.normalized_image(frame_720), frame_720)
            resized = COMMON.normalized_image(frame_1080)
            self.assertIsNotNone(resized)
            self.assertEqual(resized.shape, (1280, 720, 3))
            self.assertIsNone(COMMON.normalized_image(square))
            self.assertIsNone(COMMON.normalized_image("not-an-image"))
        with hif_patch("cv2", None):
            self.assertIs(COMMON.normalized_image(frame_720), frame_720)
            self.assertIsNone(COMMON.normalized_image(frame_1080))

        self.assertEqual(COMMON.scale_point(360, 640, None), (360, 640))
        self.assertEqual(COMMON.scale_point(360, 640, (720, 1280)), (360, 640))
        self.assertEqual(COMMON.scale_point(360, 640, (1080, 1920)), (540, 960))
        self.assertEqual(COMMON.scale_point(720, 1280, (1080, 1920)), (1079, 1919))

    def test_wait_running_interrupts_early_and_never_spins_on_mocked_sleep(self):
        context = NS(tasker=NS(stopping=False))
        sleeps = []

        def stop_on_third(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 3:
                context.tasker.stopping = True

        with patch.object(COMMON.time, "sleep", side_effect=stop_on_third), \
                patch.object(COMMON.time, "monotonic", return_value=100.0):
            self.assertFalse(COMMON.wait_running(context, 3.0, step=0.1))
        self.assertEqual(len(sleeps), 3)

        # 未停止且 monotonic 冻结、sleep 为 no-op 时按分片正常退出，不死循环
        context.tasker.stopping = False
        sleeps.clear()
        with patch.object(COMMON.time, "sleep", side_effect=sleeps.append), \
                patch.object(COMMON.time, "monotonic", return_value=100.0):
            self.assertTrue(COMMON.wait_running(context, 0.5, step=0.1))
        self.assertEqual(len(sleeps), 5)

    def test_click_double_click_swipe_and_poll_stable(self):
        clicks, swipes = [], []
        tasker = NS(stopping=False)

        def post_click(x, y):
            clicks.append((x, y))
            return NS(wait=lambda: NS(succeeded=True))

        def post_swipe(x1, y1, x2, y2, duration):
            swipes.append((x1, y1, x2, y2, duration))
            return NS(wait=lambda: NS(succeeded=True))

        tasker.controller = NS(post_click=post_click, post_swipe=post_swipe)
        context = NS(tasker=tasker)

        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(COMMON.click_running(context, 100, 200, delay=0.2, source_size=(1080, 1920)))
            self.assertEqual(clicks, [(150, 300)])

            # 双击间隔期间触发停止，绝不发第二击
            def stop_on_sleep(_s):
                tasker.stopping = True

            clicks.clear()
            with patch.object(COMMON.time, "sleep", side_effect=stop_on_sleep):
                self.assertFalse(COMMON.double_click_running(context, 250, 715, interval=0.4, delay=0.5))
            self.assertEqual(clicks, [(250, 715)])

            tasker.stopping = False
            self.assertTrue(COMMON.swipe_running(context, 100, 900, 100, 700, 650, delay=0.1))
            self.assertEqual(swipes, [(100, 900, 100, 700, 650)])

            readings = iter(["a", "b", "b"])
            self.assertEqual(COMMON.poll_stable(context, lambda: next(readings), required=2, timeout=2.0, interval=0.1), "b")

            tasker.stopping = True
            self.assertIsNone(COMMON.poll_stable(context, lambda: "x", required=1))

    def test_hif_task_stopped_never_triggers_failure_or_clears_pending(self):
        _hif_recovery.reset(None)
        argv = NS(task_detail=NS(task_id=901), node_name="TestStopNode")
        _hif_recovery.bind(argv).pending = "待确认提交:不应清空"

        @COMMON._hif_date_interrupt
        class _DummyAction:
            def run(self, context, _argv):
                COMMON.check_stop(context)
                return True

        context = NS(tasker=NS(stopping=True))
        with hif_patch("_hif_failure") as failure:
            self.assertFalse(_DummyAction().run(context, argv))
        failure.assert_not_called()
        self.assertEqual(_hif_recovery.pending, "待确认提交:不应清空")
        _hif_recovery.reset(None)

    def test_ui_ops_helpers_respect_stopping(self):
        ui_ops = _load_ui_ops()
        clicks = []
        context = NS(
            tasker=NS(stopping=False, controller=NS(
                post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
            )),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=[NS(text="確認", box=[100, 200, 80, 40])]),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(ui_ops.read_ocr(context, object(), [0, 0, 720, 1280], "確認"), "確認")
            self.assertTrue(ui_ops.click_ocr_or_fallback(context, object(), [0, 0, 720, 1280], "確認", (1, 1), "确认", delay=0.1))
            self.assertEqual(clicks, [(140, 220)])
            self.assertTrue(ui_ops.click_required_ocr(context, [0, 0, 720, 1280], "確認", "确认", stable_count=2, delay=0.1))
            self.assertEqual(len(clicks), 2)

            context.tasker.stopping = True
            self.assertEqual(ui_ops.read_ocr(context, object(), [0, 0, 720, 1280], "確認"), "")
            self.assertFalse(ui_ops.click_ocr_or_fallback(context, object(), [0, 0, 720, 1280], "確認", (1, 1), "确认"))
            with self.assertRaises(COMMON.HifTaskStopped):
                ui_ops.click_required_ocr(context, [0, 0, 720, 1280], "確認", "确认", raise_on_stop=True)
            self.assertEqual(len(clicks), 2)


class ModuleStoppingRemediationTest(unittest.TestCase):
    def setUp(self):
        _hif_recovery.reset(None)

    def tearDown(self):
        _hif_recovery.reset(None)

    def test_supply_card_stop_during_scan_never_falls_back_to_slot1_or_receive(self):
        action = PRODUCE.ProduceHIF__ProduceHIFSupplyCardAuto()
        clicks = []
        tasker = NS(stopping=False)
        tasker.controller = NS(
            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        )
        context = NS(tasker=tasker)
        action._is_card_screen = lambda *_: True

        def stop_in_select(_ctx):
            tasker.stopping = True
            return False

        action._select_wanted_card = stop_in_select
        with hif_patch("_hif_failure") as failure:
            self.assertFalse(action.run(context, None))
        failure.assert_not_called()
        self.assertEqual(clicks, [])

    def test_card_delete_and_copy_abort_immediately_on_stopping(self):
        for cls in (PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto, PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto):
            with self.subTest(cls=cls.__name__):
                action = cls()
                clicks = []
                tasker = NS(stopping=False)

                def post_click(x, y):
                    clicks.append((x, y))
                    tasker.stopping = True
                    return NS(wait=lambda: NS(succeeded=True))

                tasker.controller = NS(
                    post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
                    post_click=post_click,
                )
                context = NS(tasker=tasker)
                action.wait_for_delete_page = lambda _c: True
                action._selectable_slots = lambda _img: [0, 1, 2]
                action._wait_stable_card_name = lambda _c: (object(), "表現の基本")
                action._click_required_ocr = Mock(side_effect=AssertionError("停止后不得点确认删除/复制"))
                with patch.object(COMMON.time, "sleep", return_value=None), hif_patch("_hif_failure") as failure:
                    self.assertFalse(action.run(context, None))
                failure.assert_not_called()
                self.assertEqual(len(clicks), 1)
                action._click_required_ocr.assert_not_called()

    def test_option_auto_stops_between_first_and_second_click(self):
        action = PRODUCE.ProduceHIF__ProduceHIFOptionAuto()
        clicks = []
        tasker = NS(stopping=False)
        tasker.controller = NS(
            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: None)),
            post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
        )
        context = NS(tasker=tasker, get_node_data=lambda _n: {"max_hit": 1})

        def stop_during_interval(_s):
            tasker.stopping = True

        with patch.object(COMMON.time, "sleep", side_effect=stop_during_interval), hif_patch("_hif_failure") as failure:
            self.assertFalse(action.run(context, None))
        failure.assert_not_called()
        self.assertEqual(len(clicks), 1)

    def test_rechallenge_auto_does_not_click_when_stopping(self):
        action = PRODUCE.ProduceHIF__ProduceHIFReChallengeAuto()
        clicks = []
        context = NS(tasker=NS(
            stopping=True,
            controller=NS(
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
                post_click=lambda x, y: clicks.append((x, y)) or NS(wait=lambda: NS(succeeded=True)),
            ),
        ))
        self.assertFalse(action.run(context, None))
        self.assertEqual(clicks, [])

    def test_drink_auto_stops_cleanly_without_clicking_receive_or_decline(self):
        action = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        clicks = []
        tasker = NS(stopping=False)

        def post_click(x, y):
            clicks.append((x, y))
            tasker.stopping = True
            return NS(wait=lambda: NS(succeeded=True))

        tasker.controller = NS(
            post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object())),
            post_click=post_click,
        )
        context = NS(tasker=tasker, get_node_data=lambda _n: {})
        action._is_receive_drink_screen = lambda *_: True
        action._wait_for_bar_stable = lambda _c, img: (img, 2)
        action._read_supply_drink_ocr = lambda *_: "初星水"
        action._try_decline = Mock(side_effect=AssertionError("停止后不得拒领"))
        with hif_patch("_hif_drink_priority_names", return_value=[]), \
                patch.object(COMMON.time, "sleep", return_value=None), \
                hif_patch("_hif_failure") as failure:
            self.assertFalse(action.run(context, None))
        failure.assert_not_called()
        action._try_decline.assert_not_called()
        self.assertEqual(len(clicks), 1)

    def test_network_retry_wait_interrupts_on_stopping(self):
        sleeps = []
        tasker = NS(stopping=False)
        tasker.controller = NS(post_click=lambda _x, _y: NS(wait=lambda: NS(succeeded=True)))
        context = NS(
            tasker=tasker,
            run_recognition=lambda *_a, **_k: NS(hit=True, box=[470, 1140, 120, 35]),
        )

        def stop_fast(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 2:
                tasker.stopping = True

        with hif_patch("_hif_network_dialog_possible", return_value=True), \
                patch.object(COMMON.time, "sleep", side_effect=stop_fast):
            self.assertTrue(COMMON._hif_retry_network(context, object()))
        self.assertEqual(len(sleeps), 2)


if __name__ == "__main__":
    unittest.main()
