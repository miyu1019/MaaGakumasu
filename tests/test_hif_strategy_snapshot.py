"""HIF Python 任务级策略快照冻结、消除旧 Flag get_node_data 报错与跨局计数清理回归测试。"""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import strategy_v2
from tests.test_hif_behavior import COMMON, MODULES, PRODUCE, hif_patch

DECK = MODULES["deck"]
DRINKS = MODULES["drinks"]
SCHEDULE = MODULES["schedule"]
SHOP = MODULES["shop"]
ENTRY = MODULES["entry_recovery"]

REMOVED_WAVE3B_NODES = frozenset({
    "ProduceHIF__ProduceHIFSecondSwapConsultDeleteAcquiredCard",
    "ProduceHIF__ProduceHIFSecondSwapPreferFirstAcquiredCardOut",
    "ProduceHIF__ProduceHIFTeacherEvent",
    "ProduceHIF__ProduceHIFLessonRedraw",
    "ProduceHIF__ProduceHIFSupplyRedraw",
    "ProduceHIF__ProduceHIFSPFirstDa",
    "ProduceHIF__ProduceHIFSPFirstVo",
    "ProduceHIF__ProduceHIFSPFirstVi",
    "ProduceHIF__ProduceHIFSPSecondDa",
    "ProduceHIF__ProduceHIFSPSecondVo",
    "ProduceHIF__ProduceHIFSPSecondVi",
    "ProduceHIF__ProduceHIFDay3Supply",
    "ProduceHIF__ProduceHIFDay6Consult",
    "ProduceHIF__ProduceHIFLesson1AttrFlag",
    "ProduceHIF__ProduceHIFLesson2AttrFlag",
    "ProduceHIF__ProduceHIFLesson1CategoryFlag",
    "ProduceHIF__ProduceHIFLesson2CategoryFlag",
    "ProduceHIF__ProduceHIFKeepDrinkPriority",
    "ProduceHIF__ProduceHIFConsultBuyDrink",
    "ProduceHIF__ProduceHIFCustomEndBuyDrink",
    "ProduceHIF__ProduceHIFIntervalHeal",
    "ProduceHIF__ProduceHIFCardCustomEnabled",
})


def _make_strategy(
    *,
    lesson1_attr="Vo",
    lesson2_attr="Da",
    lesson1_category="好调",
    lesson2_category="集中",
    sp_priority=None,
    day3_action="rest",
    day6_action="rest",
    teacher_event=False,
    lesson_redraw=False,
    supply_redraw=False,
    second_swap_mode="none",
    custom_enabled=True,
    interval_heal=False,
    consult_buy_drink=False,
    custom_end_buy_drink=False,
    keep_drink_by_priority=False,
    priority_card_ids=None,
) -> dict:
    doc = strategy_v2.blank_strategy_v2()
    prof = doc["professions"]["集中"]
    prof["schedule"].update({
        "lesson1_attr": lesson1_attr,
        "lesson2_attr": lesson2_attr,
        "lesson1_category": lesson1_category,
        "lesson2_category": lesson2_category,
        "sp_priority": sp_priority or ["Da", "Vo", "Vi"],
        "day3_action": day3_action,
        "day6_action": day6_action,
        "teacher_event": teacher_event,
        "lesson_redraw": lesson_redraw,
        "supply_redraw": supply_redraw,
        "second_swap_mode": second_swap_mode,
    })
    prof["schedule"]["custom_shop"].update({
        "enabled": custom_enabled,
        "interval_heal": interval_heal,
        "consult_buy_drink": consult_buy_drink,
        "custom_end_buy_drink": custom_end_buy_drink,
        "keep_drink_by_priority": keep_drink_by_priority,
    })
    if priority_card_ids is not None:
        prof["battle"]["priority_card_ids"] = list(priority_card_ids)
    return doc


def _write_json(path: Path, doc: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


class _RecordingContext:
    def __init__(self, *, profession_max_hit=2, nodes=None, cleared=None):
        self._nodes = dict(nodes or {})
        self._nodes.setdefault("ProduceHIF__ProduceHIFProfessionFlag", {"max_hit": profession_max_hit})
        self.queried = []
        self.cleared = cleared if cleared is not None else []
        self.tasker = NS(stopping=False)

    def get_node_data(self, name):
        self.queried.append(name)
        return self._nodes.get(name)

    def clear_hit_count(self, name):
        self.cleared.append(name)


class TestTaskStrategySnapshot(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)
        ENTRY.reset_history_session(reset_recall=True)
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto._cleared_task_id = None

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)
        ENTRY.reset_history_session(reset_recall=True)
        ENTRY.ProduceHIF__ProduceHIFEntryObserveAuto._cleared_task_id = None

    def test_attach_snapshot_freezes_mid_run_edits_and_deletion_until_new_task_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            snap1_path = root / "temp" / "snap_run1.json"
            snap2_path = root / "temp" / "snap_run2.json"

            doc_v1 = _make_strategy(lesson1_attr="Da", lesson_redraw=True, priority_card_ids=[816])
            doc_v2 = _make_strategy(lesson1_attr="Vi", lesson_redraw=False, priority_card_ids=[762])
            _write_json(live_path, doc_v1)
            sha1 = _write_json(snap1_path, doc_v1)
            sha2 = _write_json(snap2_path, doc_v2)

            ctx1 = _RecordingContext(nodes={
                COMMON.STRATEGY_SNAPSHOT_NODE: {
                    "enabled": False,
                    "attach": {
                        "run_id": "run-001",
                        "snapshot_path": str(snap1_path),
                        "sha256": sha1,
                    },
                }
            })
            argv1 = NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=1001))

            with hif_patch("BASE_DIR", str(root)):
                # 第一个动作（ProduceLoopResetAuto）触发 @_hif_date_interrupt 并立即冻结 task_id=1001 快照
                self.assertTrue(ENTRY.ProduceHIF__ProduceLoopResetAuto().run(ctx1, argv1))
                self.assertTrue(COMMON.has_task_strategy_snapshot(1001))
                self.assertEqual(ctx1.queried.count(COMMON.STRATEGY_SNAPSHOT_NODE), 1)

                # 任务运行中：前台修改并保存 strategy_v2.json，甚至删除临时快照文件
                _write_json(live_path, doc_v2)
                snap1_path.unlink()

                # 同 task_id 后续动作：不再查询 StrategySnapshotFlag，也不受磁盘改动/删文件影响
                observed = {}

                @COMMON._hif_date_interrupt
                class _ProbeAction:
                    def run(self, context, argv):
                        cfg = COMMON.load_strategy_v2("集中")
                        observed["priority_card_ids"] = list(cfg["battle"]["priority_card_ids"])
                        # 刻意修改返回字典，确认不会污染缓存快照
                        cfg["battle"]["priority_card_ids"].append(999999)
                        observed["lesson1_attr"] = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto()._read_lesson_attr(
                            context, SCHEDULE.ProduceHIF__ProduceHIFLessonAuto.MAXHIT_NODE["lesson1"]
                        )
                        observed["lesson_redraw"] = DECK.ProduceHIF__ProduceHIFCardSwapAuto.redraw_switch_enabled(
                            context, DECK.ProduceHIF__ProduceHIFCardSwapAuto.LESSON_REDRAW_NODE, "授业"
                        )
                        return True

                probe = _ProbeAction()
                self.assertTrue(probe.run(ctx1, argv1))
                self.assertEqual(observed, {"priority_card_ids": [816], "lesson1_attr": "Da", "lesson_redraw": True})
                self.assertEqual(ctx1.queried.count(COMMON.STRATEGY_SNAPSHOT_NODE), 1)

                # 再次调用确认上次的 dict 变更没有污染冻结副本
                self.assertTrue(probe.run(ctx1, argv1))
                self.assertEqual(observed["priority_card_ids"], [816])

                # 重新开始任务（新 task_id=1002 + 新快照）立即生效新配置
                ctx2 = _RecordingContext(nodes={
                    COMMON.STRATEGY_SNAPSHOT_NODE: {
                        "enabled": False,
                        "attach": {
                            "run_id": "run-002",
                            "snapshot_path": str(snap2_path),
                            "sha256": sha2,
                        },
                    }
                })
                argv2 = NS(node_name="ProduceHIF__ProduceLoop", task_detail=NS(task_id=1002))
                self.assertTrue(probe.run(ctx2, argv2))
                self.assertEqual(observed, {"priority_card_ids": [762], "lesson1_attr": "Vi", "lesson_redraw": False})
                self.assertEqual(ctx2.queried.count(COMMON.STRATEGY_SNAPSHOT_NODE), 1)

    def test_attach_sha256_mismatch_logs_warning_and_falls_back_to_live_strategy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            snap_path = root / "temp" / "snap_tampered.json"

            doc_live = _make_strategy(lesson1_attr="Vi", priority_card_ids=[762])
            doc_snap = _make_strategy(lesson1_attr="Da", priority_card_ids=[816])
            _write_json(live_path, doc_live)
            _write_json(snap_path, doc_snap)

            with hif_patch("BASE_DIR", str(root)), patch.object(COMMON.logger, "warning") as warn_mock:
                with COMMON.task_strategy_scope(
                    2001,
                    snapshot_meta={
                        "run_id": "run-bad-sha",
                        "snapshot_path": str(snap_path),
                        "sha256": "0" * 64,
                    },
                ):
                    cfg = COMMON.load_strategy_v2("集中")
                    self.assertEqual(cfg["schedule"]["lesson1_attr"], "Vi")
                    self.assertEqual(cfg["battle"]["priority_card_ids"], [762])
                self.assertTrue(any("sha256" in str(call.args[0]) for call in warn_mock.call_args_list))

    def test_headless_fallback_reads_strategy_v2_with_retry_and_freezes_per_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            doc_v1 = _make_strategy(lesson1_attr="Vo", day3_action="supply", priority_card_ids=[816])
            doc_v2 = _make_strategy(lesson1_attr="Da", day3_action="rest", priority_card_ids=[762])
            _write_json(live_path, doc_v1)

            real_read_bytes = Path.read_bytes
            attempts = {"count": 0}

            def flaky_read_bytes(path_obj):
                if path_obj == live_path and attempts["count"] < 2:
                    attempts["count"] += 1
                    raise PermissionError("simulated transient atomic replace lock")
                return real_read_bytes(path_obj)

            with hif_patch("BASE_DIR", str(root)), \
                    patch.object(Path, "read_bytes", flaky_read_bytes), \
                    patch.object(COMMON.time, "sleep"):
                with COMMON.task_strategy_scope(3001, snapshot_meta=None):
                    self.assertEqual(attempts["count"], 2)
                    self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["day3_action"], "supply")

                # 运行中修改主策略文件，同 task_id=3001 仍命中内存冻结副本
                _write_json(live_path, doc_v2)
                with COMMON.task_strategy_scope(3001, snapshot_meta=None):
                    cfg1 = COMMON.load_strategy_v2("集中")
                    self.assertEqual(cfg1["schedule"]["lesson1_attr"], "Vo")
                    self.assertEqual(cfg1["schedule"]["day3_action"], "supply")

                # 新 task_id=3002 读取并锁定新配置
                with COMMON.task_strategy_scope(3002, snapshot_meta=None):
                    cfg2 = COMMON.load_strategy_v2("集中")
                    self.assertEqual(cfg2["schedule"]["lesson1_attr"], "Da")
                    self.assertEqual(cfg2["schedule"]["day3_action"], "rest")

    def test_bypass_cache_for_none_task_id_explicit_path_root_or_monkeypatched_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            other_root = root / "other_root"
            other_live = other_root / "config" / "hif" / "strategy_v2.json"
            explicit_file = root / "explicit.json"

            doc_v1 = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            doc_v2 = _make_strategy(lesson1_attr="Da", priority_card_ids=[762])
            doc_other = _make_strategy(lesson1_attr="Vi", priority_card_ids=[111])
            _write_json(live_path, doc_v1)
            _write_json(other_live, doc_other)
            _write_json(explicit_file, doc_other)

            with hif_patch("BASE_DIR", str(root)):
                with COMMON.task_strategy_scope(4001, snapshot_meta=None):
                    self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["lesson1_attr"], "Vo")
                    _write_json(live_path, doc_v2)

                    # task_id=4001 内显式 path/root 绕过任务缓存
                    self.assertEqual(COMMON.load_strategy_v2("集中", path=explicit_file)["schedule"]["lesson1_attr"], "Vi")
                    self.assertEqual(COMMON.load_strategy_v2("集中", root=other_root)["schedule"]["lesson1_attr"], "Vi")
                    # 未传 path/root 仍命中冻结快照
                    self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["lesson1_attr"], "Vo")

                    # task_id=None（内层单测作用域）绕过缓存，直接读实时磁盘
                    with COMMON.task_strategy_scope(None):
                        self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["lesson1_attr"], "Da")

                    # 测试显式 monkeypatch STRATEGY_V2_CONFIG_PATH 绕过缓存
                    with hif_patch("STRATEGY_V2_CONFIG_PATH", str(explicit_file)):
                        self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["lesson1_attr"], "Vi")

                # 作用域外（默认 task_id=None）直接读实时磁盘
                self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["lesson1_attr"], "Da")

    def test_v2_active_zero_get_node_data_calls_for_all_22_removed_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            doc = _make_strategy(
                lesson1_attr="Da",
                lesson2_attr="Vi",
                lesson1_category="集中",
                lesson2_category="不限",
                sp_priority=["Vi", "Da", "Vo"],
                day3_action="supply",
                day6_action="consult",
                teacher_event=True,
                lesson_redraw=True,
                supply_redraw=False,
                second_swap_mode="consult_delete",
                custom_enabled=False,
                interval_heal=False,
                consult_buy_drink=True,
                custom_end_buy_drink=False,
                keep_drink_by_priority=True,
            )
            _write_json(live_path, doc)

            # 刻意在 context 节点表里塞满相反的旧节点值，验证既不命中也不查询任何已删旧 Flag
            decoy_nodes = {name: {"enabled": True, "max_hit": 1} for name in REMOVED_WAVE3B_NODES}
            ctx = _RecordingContext(nodes=decoy_nodes)

            with hif_patch("BASE_DIR", str(root)):
                with COMMON.task_strategy_scope(5001, snapshot_meta=None):
                    # deck.py (4)
                    swap = DECK.ProduceHIF__ProduceHIFCardSwapAuto()
                    self.assertTrue(swap.redraw_switch_enabled(ctx, swap.LESSON_REDRAW_NODE, "授业"))
                    self.assertFalse(swap.redraw_switch_enabled(ctx, swap.SUPPLY_REDRAW_NODE, "支给"))
                    self.assertTrue(swap._delete_card_enabled(ctx))
                    self.assertFalse(swap._wanted_card_swap_enabled(ctx))
                    self.assertTrue(swap._teacher_event_enabled(ctx))

                    # drinks.py (1)
                    self.assertTrue(DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()._priority_enabled(ctx))

                    # schedule.py (4: SP / lesson1&2 attr / day3&6 / lesson1&2 category)
                    ev = SCHEDULE.ProduceHIF__ProduceChooseEventBase()
                    self.assertEqual(ev._get_preference(ctx), {"first": "Vi", "second": "Da"})

                    lesson = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto()
                    self.assertEqual(lesson._read_lesson_attr(ctx, lesson.MAXHIT_NODE["lesson1"]), "Da")
                    self.assertEqual(lesson._read_lesson_attr(ctx, lesson.MAXHIT_NODE["lesson2"]), "Vi")

                    opt = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto()
                    SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 1
                    self.assertEqual(opt._read_category(ctx), "集中")
                    SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 2
                    self.assertEqual(opt._read_category(ctx), "不限")

                    # RestAuto.run (day3=supply / day6=consult)
                    rest = SCHEDULE.ProduceHIF__ProduceHIFRestAuto()
                    with patch.object(rest, "_get_screenshot", return_value="img"), \
                            patch.object(rest, "_read_day_counter", return_value=4), \
                            patch.object(rest, "_rest_buttons_ready", return_value=True), \
                            patch.object(rest, "_click_day3_supply", return_value=True) as supply_click, \
                            patch.object(COMMON, "wait_running", return_value=True):
                        self.assertTrue(rest.run(ctx, NS(node_name="ProduceHIF__ProduceHIFRestFlag", task_detail=NS(task_id=5001))))
                        supply_click.assert_called_once()

                    with patch.object(rest, "_get_screenshot", return_value="img"), \
                            patch.object(rest, "_read_day_counter", return_value=1), \
                            patch.object(rest, "_rest_buttons_ready", return_value=True), \
                            patch.object(SHOP.ProduceHIF__ProduceHIFConsultAuto, "run", return_value=True) as consult_run, \
                            patch.object(COMMON, "wait_running", return_value=True):
                        self.assertTrue(rest.run(ctx, NS(node_name="ProduceHIF__ProduceHIFRestFlag", task_detail=NS(task_id=5001))))
                        consult_run.assert_called_once()

                    # shop.py (4)
                    consult = SHOP.ProduceHIF__ProduceHIFConsultAuto()
                    self.assertTrue(consult._buy_drinks_enabled(ctx))
                    self.assertFalse(consult._buy_custom_end_drinks_enabled(ctx))

                    custom_auto = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
                    self.assertTrue(custom_auto._heal_before_customization(ctx))  # interval_heal=False -> 直接返回 True
                    self.assertFalse(custom_auto._customization_enabled(ctx))

            queried_removed = sorted(set(ctx.queried) & REMOVED_WAVE3B_NODES)
            self.assertEqual(queried_removed, [], f"Schema v2 激活时仍调用了已删旧 Flag: {queried_removed}")

    def test_v2_inactive_preserves_legacy_pipeline_flag_fallback(self):
        with tempfile.TemporaryDirectory() as empty_root:
            nodes = {
                "ProduceHIF__ProduceHIFLessonRedraw": {"enabled": True},
                "ProduceHIF__ProduceHIFSupplyRedraw": {"enabled": True},
                "ProduceHIF__ProduceHIFSecondSwapConsultDeleteAcquiredCard": {"enabled": True},
                "ProduceHIF__ProduceHIFSecondSwapPreferFirstAcquiredCardOut": {"enabled": False},
                "ProduceHIF__ProduceHIFTeacherEvent": {"enabled": True},
                "ProduceHIF__ProduceHIFKeepDrinkPriority": {"enabled": True},
                "ProduceHIF__ProduceHIFSPFirstVi": {"enabled": True},
                "ProduceHIF__ProduceHIFSPSecondDa": {"enabled": True},
                "ProduceHIF__ProduceHIFLesson1AttrFlag": {"max_hit": 2},
                "ProduceHIF__ProduceHIFLesson2AttrFlag": {"max_hit": 3},
                "ProduceHIF__ProduceHIFLesson1CategoryFlag": {"max_hit": 2},
                "ProduceHIF__ProduceHIFLesson2CategoryFlag": {"max_hit": 3},
                "ProduceHIF__ProduceHIFDay3Supply": {"enabled": True},
                "ProduceHIF__ProduceHIFDay6Consult": {"enabled": True},
                "ProduceHIF__ProduceHIFConsultBuyDrink": {"enabled": True},
                "ProduceHIF__ProduceHIFCustomEndBuyDrink": {"enabled": True},
                "ProduceHIF__ProduceHIFIntervalHeal": {"enabled": False},
                "ProduceHIF__ProduceHIFCardCustomEnabled": {"enabled": False},
            }
            ctx = _RecordingContext(nodes=nodes)

            with hif_patch("BASE_DIR", empty_root):
                swap = DECK.ProduceHIF__ProduceHIFCardSwapAuto()
                self.assertTrue(swap.redraw_switch_enabled(ctx, swap.LESSON_REDRAW_NODE, "授业"))
                self.assertTrue(swap.redraw_switch_enabled(ctx, swap.SUPPLY_REDRAW_NODE, "支给"))
                self.assertTrue(swap._delete_card_enabled(ctx))
                self.assertFalse(swap._wanted_card_swap_enabled(ctx))
                self.assertTrue(swap._teacher_event_enabled(ctx))

                self.assertTrue(DRINKS.ProduceHIF__ProduceHIFKeepDrinkAuto()._priority_enabled(ctx))

                ev = SCHEDULE.ProduceHIF__ProduceChooseEventBase()
                self.assertEqual(ev._get_preference(ctx), {"first": "Vi", "second": "Da"})

                lesson = SCHEDULE.ProduceHIF__ProduceHIFLessonAuto()
                self.assertEqual(lesson._read_lesson_attr(ctx, lesson.MAXHIT_NODE["lesson1"]), "Da")
                self.assertEqual(lesson._read_lesson_attr(ctx, lesson.MAXHIT_NODE["lesson2"]), "Vi")

                opt = SCHEDULE.ProduceHIF__ProduceHIFOptionAuto()
                SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 1
                self.assertEqual(opt._read_category(ctx), "集中")
                SCHEDULE.ProduceHIF__ProduceHIFOptionAuto._lesson_index = 2
                self.assertEqual(opt._read_category(ctx), "不限")

                rest = SCHEDULE.ProduceHIF__ProduceHIFRestAuto()
                with patch.object(rest, "_get_screenshot", return_value="img"), \
                        patch.object(rest, "_read_day_counter", return_value=4), \
                        patch.object(rest, "_rest_buttons_ready", return_value=True), \
                        patch.object(rest, "_click_day3_supply", return_value=True) as supply_click, \
                        patch.object(COMMON, "wait_running", return_value=True):
                    self.assertTrue(rest.run(ctx, None))
                    supply_click.assert_called_once()

                consult = SHOP.ProduceHIF__ProduceHIFConsultAuto()
                self.assertTrue(consult._buy_drinks_enabled(ctx))
                self.assertTrue(consult._buy_custom_end_drinks_enabled(ctx))

                custom_auto = SHOP.ProduceHIF__ProduceHIFCardCustomAuto()
                self.assertTrue(custom_auto._heal_before_customization(ctx))
                self.assertFalse(custom_auto._customization_enabled(ctx))

    def test_clear_loop_page_hit_counts_includes_click_1_and_skip_show(self):
        cleared = []
        ctx = _RecordingContext(cleared=cleared)
        ENTRY._clear_loop_page_hit_counts(ctx)
        self.assertEqual(
            cleared,
            [
                "ProduceHIF__ProduceLastPage",
                "ProduceHIF__ProduceNextPage",
                "ProduceHIF__Click_1",
                "ProduceHIF__ProduceSkipShow",
            ],
        )

    def test_cache_eviction_bounds_memory_for_many_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            _write_json(live_path, _make_strategy())
            with hif_patch("BASE_DIR", str(root)):
                for tid in range(6001, 6001 + COMMON._TASK_SNAPSHOT_MAX_ENTRIES + 4):
                    with COMMON.task_strategy_scope(tid, snapshot_meta=None):
                        self.assertIsNotNone(COMMON.load_strategy_v2("集中"))
                self.assertLessEqual(len(COMMON._TASK_STRATEGY_CACHE), COMMON._TASK_SNAPSHOT_MAX_ENTRIES)
                self.assertFalse(COMMON.has_task_strategy_snapshot(6001))
                self.assertTrue(COMMON.has_task_strategy_snapshot(6001 + COMMON._TASK_SNAPSHOT_MAX_ENTRIES + 3))


if __name__ == "__main__":
    unittest.main()
