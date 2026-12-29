"""HIF strategy_v2.json (mtime_ns, size) 缓存与外部写坏保旧机制单元测试。"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import strategy_v2
from tests.test_hif_behavior import COMMON, hif_patch


def _make_strategy(
    *,
    lesson1_attr: str = "Vo",
    day3_action: str = "rest",
    priority_card_ids: list[int] | None = None,
) -> dict:
    doc = strategy_v2.blank_strategy_v2()
    prof = doc["professions"]["集中"]
    prof["schedule"]["lesson1_attr"] = lesson1_attr
    prof["schedule"]["day3_action"] = day3_action
    if priority_card_ids is not None:
        prof["battle"]["priority_card_ids"] = list(priority_card_ids)
    return doc


def _write_json(path: Path, doc: dict, *, encoding: str = "utf-8") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(doc, ensure_ascii=False, indent=2).encode(encoding)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _age_file(path: Path, seconds_ago: float = 10.0) -> None:
    past = time.time() - seconds_ago
    os.utime(path, (past, past))


class TestStrategyLastGoodCache(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        COMMON.clear_last_good_strategy_cache()

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        COMMON.clear_last_good_strategy_cache()

    def test_mtime_size_cache_hit_zero_reparse_and_deepcopy_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strategy_v2.json"
            doc_v1 = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            expected_sha = _write_json(path, doc_v1)
            _age_file(path, 10.0)
            st = path.stat()

            first = COMMON.load_strategy_v2("集中", path=path)
            self.assertEqual(first["schedule"]["lesson1_attr"], "Vo")
            self.assertEqual(first["battle"]["priority_card_ids"], [816])
            # 刻意污染返回字典，验证不影响缓存内容。
            first["battle"]["priority_card_ids"].append(999999)

            norm = COMMON._norm_path(path)
            self.assertIn(norm, COMMON._LAST_GOOD_STRATEGY_CACHE)
            cached_mtime, cached_size, cached_sha, cached_doc = COMMON._LAST_GOOD_STRATEGY_CACHE[norm]
            self.assertEqual((cached_mtime, cached_size, cached_sha), (st.st_mtime_ns, st.st_size, expected_sha))
            self.assertEqual(cached_doc["professions"]["集中"]["battle"]["priority_card_ids"], [816])

            # 命中非 racy (mtime_ns, size) 缓存：零磁盘重读、零重复解析/校验。
            with patch.object(Path, "read_bytes", side_effect=AssertionError("should not re-read")), \
                    patch.object(COMMON, "_parse_and_validate_strategy_v2_bytes", side_effect=AssertionError("should not reparse")), \
                    patch.object(COMMON._strategy_v2, "validate_strategy_v2", side_effect=AssertionError("should not revalidate")):
                second = COMMON.load_strategy_v2("集中", path=path)
                view = COMMON.load_profession_view("集中", path=path)

            self.assertEqual(second["battle"]["priority_card_ids"], [816])
            self.assertEqual(view["battle"]["priority_card_ids"], [816])
            second["battle"]["priority_card_ids"].append(888888)
            third = COMMON.load_strategy_v2("集中", path=path)
            self.assertEqual(third["battle"]["priority_card_ids"], [816])

            # 仅修改 mtime 不改内容：sha256 命中，依然零重复解析并刷新 mtime。
            _age_file(path, 5.0)
            new_st = path.stat()
            with patch.object(COMMON, "_parse_and_validate_strategy_v2_bytes", side_effect=AssertionError("should not reparse")):
                fourth = COMMON.load_strategy_v2("集中", path=path)
            self.assertEqual(fourth["battle"]["priority_card_ids"], [816])
            self.assertEqual(COMMON._LAST_GOOD_STRATEGY_CACHE[norm][0], new_st.st_mtime_ns)

    def test_immediate_same_tick_hit_zero_reparse_and_same_size_update_refreshes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strategy_v2.json"
            doc_v1 = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            doc_v2 = _make_strategy(lesson1_attr="Da", priority_card_ids=[762])
            sha1 = _write_json(path, doc_v1)

            cfg1 = COMMON.load_strategy_v2("集中", path=path)
            self.assertEqual(cfg1["schedule"]["lesson1_attr"], "Vo")

            # 同刻度立刻再读（文件未改）：即使在 racy 窗口内，sha256 命中仍保持零重复解析。
            with patch.object(COMMON, "_parse_and_validate_strategy_v2_bytes", side_effect=AssertionError("should not reparse")):
                cfg1_again = COMMON.load_strategy_v2("集中", path=path)
            self.assertEqual(cfg1_again["schedule"]["lesson1_attr"], "Vo")

            # 同字节大小、同 Windows 时间戳刻度内立刻覆写新配置：必须立刻刷新，绝不返回旧值。
            sha2 = _write_json(path, doc_v2)
            self.assertNotEqual(sha1, sha2)
            cfg2 = COMMON.load_strategy_v2("集中", path=path)
            self.assertEqual(cfg2["schedule"]["lesson1_attr"], "Da")
            self.assertEqual(cfg2["battle"]["priority_card_ids"], [762])
            self.assertEqual(COMMON._LAST_GOOD_STRATEGY_CACHE[COMMON._norm_path(path)][2], sha2)

            # UTF-8 BOM 写入同样正常解析并刷新缓存。
            doc_v3 = _make_strategy(lesson1_attr="Vi", day3_action="supply", priority_card_ids=[111])
            _write_json(path, doc_v3, encoding="utf-8-sig")
            cfg3 = COMMON.load_strategy_v2("集中", path=path)
            self.assertEqual(cfg3["schedule"]["lesson1_attr"], "Vi")
            self.assertEqual(cfg3["schedule"]["day3_action"], "supply")

    def test_corrupt_truncated_empty_and_bad_utf8_retain_last_good_with_deduped_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strategy_v2.json"
            doc_v1 = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            doc_v2 = _make_strategy(lesson1_attr="Vi", day3_action="go_out", priority_card_ids=[762])
            _write_json(path, doc_v1)

            self.assertEqual(COMMON.load_strategy_v2("集中", path=path)["battle"]["priority_card_ids"], [816])

            with patch.object(COMMON.time, "sleep") as sleep_mock, \
                    patch.object(COMMON.logger, "warning") as warn_mock:
                # 1) 半截截断 JSON -> 短重试后保旧返回上次有效深拷贝，记录 1 条告警。
                path.write_bytes(b'{"schema_version": 2, "professions": {')
                _age_file(path, 5.0)
                kept1 = COMMON.load_strategy_v2("集中", path=path)
                self.assertEqual(kept1["schedule"]["lesson1_attr"], "Vo")
                self.assertEqual(kept1["battle"]["priority_card_ids"], [816])
                self.assertEqual(warn_mock.call_count, 1)
                self.assertEqual(sleep_mock.call_count, COMMON._SNAPSHOT_READ_RETRIES - 1)
                kept1["battle"]["priority_card_ids"].append(12345)

                # 同一损坏状态重复读取：不刷屏告警、不重复睡眠，且返回独立深拷贝。
                kept2 = COMMON.load_strategy_v2("集中", path=path)
                self.assertEqual(kept2["battle"]["priority_card_ids"], [816])
                self.assertEqual(warn_mock.call_count, 1)
                self.assertEqual(sleep_mock.call_count, COMMON._SNAPSHOT_READ_RETRIES - 1)

                # 2) 空文件（写半截清空）-> 保旧并返回深拷贝。
                path.write_bytes(b"")
                kept_empty = COMMON.load_strategy_v2("集中", path=path)
                self.assertEqual(kept_empty["battle"]["priority_card_ids"], [816])
                self.assertEqual(warn_mock.call_count, 2)

                # 3) 仅空白字符 -> JSONDecodeError -> 保旧。
                path.write_bytes(b"   \r\n  ")
                kept_ws = COMMON.load_strategy_v2("集中", path=path)
                self.assertEqual(kept_ws["battle"]["priority_card_ids"], [816])
                self.assertEqual(warn_mock.call_count, 3)

                # 4) UTF-8 多字节截断 -> UnicodeDecodeError -> 保旧。
                path.write_bytes('{"集中": "脚光'.encode("utf-8")[:-1])
                kept_utf8 = COMMON.load_strategy_v2("集中", path=path)
                self.assertEqual(kept_utf8["battle"]["priority_card_ids"], [816])
                self.assertEqual(warn_mock.call_count, 4)

                # 5) 恢复写入合法新配置 -> 刷新缓存并清空告警去重；后续再损坏保旧新版本。
                _write_json(path, doc_v2)
                recovered = COMMON.load_strategy_v2("集中", path=path)
                self.assertEqual(recovered["schedule"]["lesson1_attr"], "Vi")
                self.assertEqual(recovered["schedule"]["day3_action"], "go_out")
                self.assertEqual(recovered["battle"]["priority_card_ids"], [762])
                self.assertEqual(warn_mock.call_count, 4)

                path.write_bytes(b"{broken-again")
                kept_v2 = COMMON.load_strategy_v2("集中", path=path)
                self.assertEqual(kept_v2["battle"]["priority_card_ids"], [762])
                self.assertEqual(warn_mock.call_count, 5)

    def test_transient_oserror_unlink_and_mid_retry_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            doc_v1 = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            doc_v2 = _make_strategy(lesson1_attr="Da", priority_card_ids=[762])
            _write_json(live_path, doc_v1)
            _age_file(live_path, 5.0)

            with hif_patch("BASE_DIR", str(root)), \
                    patch.object(COMMON.time, "sleep"), \
                    patch.object(COMMON.logger, "warning") as warn_mock:
                # 首次加载建立 last-good。
                self.assertEqual(COMMON.load_strategy_v2("集中")["battle"]["priority_card_ids"], [816])

                # A) 外部替换短暂删文件（FileNotFoundError）：load_strategy_v2 与 _safe_profession_view 均保旧。
                live_path.unlink()
                kept = COMMON.load_strategy_v2("集中")
                self.assertEqual(kept["battle"]["priority_card_ids"], [816])
                view = COMMON._safe_profession_view("集中")
                self.assertIsNotNone(view)
                self.assertEqual(view["battle"]["priority_card_ids"], [816])
                self.assertEqual(warn_mock.call_count, 1)

                # B) 重建文件但遭遇持续 PermissionError（先改 mtime 触发重读）-> 保旧。
                _write_json(live_path, doc_v2)
                with patch.object(Path, "read_bytes", side_effect=PermissionError("locked")):
                    kept_perm = COMMON.load_strategy_v2("集中")
                self.assertEqual(kept_perm["battle"]["priority_card_ids"], [816])
                self.assertEqual(warn_mock.call_count, 2)

                # C) 瞬态写半截在第 2 次重试恢复为合法 doc_v2 -> 零新增告警且直接返回新配置。
                real_read_bytes = Path.read_bytes
                calls = {"n": 0}

                def flaky_half_write(path_obj):
                    if path_obj == live_path and calls["n"] == 0:
                        calls["n"] += 1
                        return b'{"schema_version": 2'
                    return real_read_bytes(path_obj)

                with patch.object(Path, "read_bytes", flaky_half_write):
                    reloaded = COMMON.load_strategy_v2("集中")
                self.assertEqual(calls["n"], 1)
                self.assertEqual(reloaded["schedule"]["lesson1_attr"], "Da")
                self.assertEqual(reloaded["battle"]["priority_card_ids"], [762])
                self.assertEqual(warn_mock.call_count, 2)

    def test_first_load_corrupt_or_oserror_does_not_swallow_and_missing_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.json"
            self.assertIsNone(COMMON.load_strategy_v2("集中", path=missing))

            truncated = root / "truncated.json"
            truncated.write_bytes(b'{"schema_version": 2, "professions": {')
            empty = root / "empty.json"
            empty.write_bytes(b"")
            bad_utf8 = root / "bad_utf8.json"
            bad_utf8.write_bytes('{"集中": 1}'.encode("utf-8")[:4])
            locked = root / "locked.json"
            _write_json(locked, _make_strategy())

            with patch.object(COMMON.time, "sleep"):
                with self.assertRaises(json.JSONDecodeError):
                    COMMON.load_strategy_v2("集中", path=truncated)
                with self.assertRaises(json.JSONDecodeError):
                    COMMON.load_strategy_v2("集中", path=empty)
                with self.assertRaises(UnicodeDecodeError):
                    COMMON.load_strategy_v2("集中", path=bad_utf8)
                with patch.object(Path, "read_bytes", side_effect=PermissionError("denied")):
                    with self.assertRaises(PermissionError):
                        COMMON.load_strategy_v2("集中", path=locked)

                # _safe_profession_view 首次加载即坏时仍按原契约安全降级为 None。
                live = root / "config" / "hif" / "strategy_v2.json"
                live.parent.mkdir(parents=True, exist_ok=True)
                live.write_bytes(b"{broken-first-load")
                with hif_patch("BASE_DIR", str(root)), patch.object(COMMON.logger, "warning") as warn_mock:
                    self.assertIsNone(COMMON._safe_profession_view("集中"))
                    self.assertTrue(warn_mock.called)

    def test_schema_validation_errors_and_retain_last_good_false_preserve_strict_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strategy_v2.json"
            doc_v1 = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            _write_json(path, doc_v1)

            self.assertEqual(COMMON.load_strategy_v2("集中", path=path)["battle"]["priority_card_ids"], [816])

            # 未知职业始终报错，绝不误吞。
            with self.assertRaises(ValueError):
                COMMON.load_strategy_v2("不存在的职业", path=path)

            # 不支持的 schema_version（完整合法 JSON 但版本不合法）必须显式抛 ValueError，不回退旧缓存。
            bad_ver = _make_strategy()
            bad_ver["schema_version"] = 99
            _write_json(path, bad_ver)
            with self.assertRaises(ValueError) as ctx1:
                COMMON.load_strategy_v2("集中", path=path)
            self.assertIn("校验失败", str(ctx1.exception))
            # 连续再次读取同一非法版本文件仍抛 ValueError。
            with self.assertRaises(ValueError):
                COMMON.load_strategy_v2("集中", path=path)

            # 语义非法（非法 card_id + Fail-Safe 违规）同样显式抛 ValueError。
            bad_semantic = _make_strategy(priority_card_ids=[999999])
            bad_semantic["professions"]["集中"]["battle"]["card_rules"] = [
                {"card_id": 816, "conditions": [{"metric": "buff:concentration", "op": "==", "value": 0}]}
            ]
            _write_json(path, bad_semantic)
            with self.assertRaises(ValueError) as ctx2:
                COMMON.load_strategy_v2("集中", path=path)
            self.assertIn("Fail-Safe", str(ctx2.exception))

            # 恢复合法配置后继续正常读取。
            _write_json(path, doc_v1)
            self.assertEqual(COMMON.load_strategy_v2("集中", path=path)["battle"]["priority_card_ids"], [816])

            # 显式 retain_last_good=False 时，损坏与删除均不走保旧。
            with patch.object(COMMON.time, "sleep"):
                path.write_bytes(b'{"half')
                with self.assertRaises(json.JSONDecodeError):
                    COMMON.load_strategy_v2("集中", path=path, retain_last_good=False)
                # 默认 retain_last_good=True 仍可从保旧恢复。
                self.assertEqual(COMMON.load_strategy_v2("集中", path=path)["battle"]["priority_card_ids"], [816])

                path.unlink()
                self.assertIsNone(COMMON.load_strategy_v2("集中", path=path, retain_last_good=False))
                self.assertEqual(COMMON.load_strategy_v2("集中", path=path)["battle"]["priority_card_ids"], [816])

            # 传入自定义非默认 catalog 时不跳过校验，严格按自定义 catalog 报错。
            _write_json(path, doc_v1)
            _age_file(path, 10.0)
            self.assertEqual(COMMON.load_strategy_v2("集中", path=path)["battle"]["priority_card_ids"], [816])
            empty_catalog = strategy_v2.StrategyCatalog(
                card_id_to_meta={},
                custom_options_by_card_id={},
                drink_id_to_meta={},
            )
            with self.assertRaises(ValueError):
                COMMON.load_strategy_v2("集中", path=path, catalog=empty_catalog)

    def test_clear_last_good_cache_granularity_and_lru_eviction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path_a = root / "a.json"
            path_b = root / "b.json"
            _write_json(path_a, _make_strategy(priority_card_ids=[816]))
            _write_json(path_b, _make_strategy(priority_card_ids=[762]))

            COMMON.load_strategy_v2("集中", path=path_a)
            COMMON.load_strategy_v2("集中", path=path_b)
            self.assertEqual(len(COMMON._LAST_GOOD_STRATEGY_CACHE), 2)

            # 仅清理 path_a，path_b 保持保旧能力。
            COMMON.clear_last_good_strategy_cache(path_a)
            path_a.write_bytes(b"{broken-a")
            path_b.write_bytes(b"{broken-b")
            with patch.object(COMMON.time, "sleep"):
                with self.assertRaises(json.JSONDecodeError):
                    COMMON.load_strategy_v2("集中", path=path_a)
                self.assertEqual(COMMON.load_strategy_v2("集中", path=path_b)["battle"]["priority_card_ids"], [762])

            # 无参清空全部。
            COMMON.clear_last_good_strategy_cache()
            self.assertEqual(len(COMMON._LAST_GOOD_STRATEGY_CACHE), 0)
            self.assertEqual(len(COMMON._LAST_GOOD_STRATEGY_META), 0)
            self.assertEqual(len(COMMON._LAST_GOOD_WARNED_FAILURE), 0)

            # LRU 上限淘汰不泄漏辅助字典。
            doc = _make_strategy()
            total = COMMON._LAST_GOOD_STRATEGY_MAX_ENTRIES + 4
            for idx in range(total):
                p = root / f"cfg_{idx}.json"
                _write_json(p, doc)
                COMMON.load_strategy_v2("集中", path=p)
            self.assertEqual(len(COMMON._LAST_GOOD_STRATEGY_CACHE), COMMON._LAST_GOOD_STRATEGY_MAX_ENTRIES)
            self.assertEqual(len(COMMON._LAST_GOOD_STRATEGY_META), COMMON._LAST_GOOD_STRATEGY_MAX_ENTRIES)
            self.assertNotIn(COMMON._norm_path(root / "cfg_0.json"), COMMON._LAST_GOOD_STRATEGY_CACHE)
            self.assertIn(COMMON._norm_path(root / f"cfg_{total - 1}.json"), COMMON._LAST_GOOD_STRATEGY_CACHE)

    def test_coexistence_with_t0_task_snapshot_and_legacy_v1_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_path = root / "config" / "hif" / "strategy_v2.json"
            snap_path = root / "temp" / "snap_7001.json"

            doc_live = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            doc_snap = _make_strategy(lesson1_attr="Da", priority_card_ids=[762])
            _write_json(live_path, doc_live)
            snap_sha = _write_json(snap_path, doc_snap)

            with hif_patch("BASE_DIR", str(root)), patch.object(COMMON.time, "sleep"):
                # 作用域外先读取一次主策略，建立 live_path 的 last-good。
                self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["lesson1_attr"], "Vo")

                # task_id=7001 绑定前台 T=0 快照（doc_snap），与 live_path 的 last-good 互不干扰。
                snap_meta = {"run_id": "run-7001", "snapshot_path": str(snap_path), "sha256": snap_sha}
                with COMMON.task_strategy_scope(7001, snapshot_meta=snap_meta):
                    self.assertEqual(COMMON.load_strategy_v2("集中")["schedule"]["lesson1_attr"], "Da")

                    # 外部删快照且写坏主策略文件。
                    snap_path.unlink()
                    live_path.write_bytes(b'{"schema_version": 2, "broken')

                    # 1) 同 task_id=7001 仍严格命中 T=0 冻结快照（Da / 762）。
                    cfg_t0 = COMMON.load_strategy_v2("集中")
                    self.assertEqual(cfg_t0["schedule"]["lesson1_attr"], "Da")
                    self.assertEqual(cfg_t0["battle"]["priority_card_ids"], [762])

                    # 2) task_id=None 绕过任务快照时，对已写坏的主策略保旧返回 doc_live（Vo / 816）。
                    with COMMON.task_strategy_scope(None):
                        cfg_live = COMMON.load_strategy_v2("集中")
                        self.assertEqual(cfg_live["schedule"]["lesson1_attr"], "Vo")
                        self.assertEqual(cfg_live["battle"]["priority_card_ids"], [816])

                # 清理单任务快照不误清路径级 last-good 缓存；新无头任务 task_id=7002 可安全回退保旧配置并锁定。
                COMMON.clear_task_strategy_snapshot(7001)
                with COMMON.task_strategy_scope(7002, snapshot_meta=None):
                    cfg_t2 = COMMON.load_strategy_v2("集中")
                    self.assertEqual(cfg_t2["schedule"]["lesson1_attr"], "Vo")
                    self.assertEqual(cfg_t2["battle"]["priority_card_ids"], [816])

            # 旧版 v1 归档与保留已有 v2 契约不受影响。
            root_v1 = Path(tmp) / "legacy_root"
            cfg_dir = root_v1 / "config" / "hif"
            cfg_dir.mkdir(parents=True)
            custom_v2 = _make_strategy(lesson1_attr="Vi", priority_card_ids=[111])
            _write_json(cfg_dir / "strategy_v2.json", custom_v2)
            (cfg_dir / "cards_priority.json").write_text('{"legacy": true}\n', encoding="utf-8")

            loaded = COMMON.load_strategy_v2("集中", root=root_v1, auto_ensure=True)
            self.assertEqual(loaded["schedule"]["lesson1_attr"], "Vi")
            self.assertEqual(loaded["battle"]["priority_card_ids"], [111])
            self.assertFalse((cfg_dir / "cards_priority.json").exists())
            self.assertIsNotNone(COMMON.read_legacy_archive_marker(root_v1))

    def test_concurrent_readers_writer_corruption_and_cache_clear_thread_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "config" / "hif" / "strategy_v2.json"
            doc_v1 = _make_strategy(lesson1_attr="Vo", priority_card_ids=[816])
            doc_v2 = _make_strategy(lesson1_attr="Da", priority_card_ids=[762])
            _write_json(path, doc_v1)

            # 预热建立 last-good，使并发写坏期间读者均可安全保旧。
            self.assertEqual(COMMON.load_strategy_v2("集中", path=path)["schedule"]["lesson1_attr"], "Vo")

            stop_event = threading.Event()
            errors: list[BaseException] = []
            read_counts = [0] * 6

            def writer():
                try:
                    for idx in range(40):
                        mode = idx % 4
                        if mode == 0:
                            _write_json(path, doc_v2)
                        elif mode == 1:
                            path.write_bytes(b'{"schema_version": 2, "professions": {')
                        elif mode == 2:
                            path.write_bytes(b"")
                        else:
                            _write_json(path, doc_v1)
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)
                finally:
                    stop_event.set()

            def reader(slot: int):
                try:
                    while not stop_event.is_set() or read_counts[slot] < 15:
                        cfg = COMMON.load_strategy_v2("集中", path=path)
                        attr = cfg["schedule"]["lesson1_attr"]
                        cards = cfg["battle"]["priority_card_ids"]
                        if (attr, cards) not in (("Vo", [816]), ("Da", [762])):
                            raise AssertionError(f"unexpected concurrent config: {(attr, cards)!r}")
                        # 刻意原地修改返回值，校验深拷贝线程隔离。
                        cards.append(999000 + slot)
                        read_counts[slot] += 1
                except BaseException as exc:  # pragma: no cover
                    errors.append(exc)

            with patch.object(COMMON.time, "sleep"):
                threads = [threading.Thread(target=writer)]
                threads.extend(threading.Thread(target=reader, args=(i,)) for i in range(6))
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=10.0)
                    self.assertFalse(t.is_alive(), "concurrent thread hung")

            self.assertEqual(errors, [])
            self.assertTrue(all(count >= 15 for count in read_counts), msg=read_counts)

            # 并发 clear_last_good_strategy_cache + task_strategy_scope 零锁竞争异常。
            _write_json(path, doc_v2)
            clear_errors: list[BaseException] = []

            def mixed_worker(worker_id: int):
                try:
                    for step in range(25):
                        if step % 5 == 0:
                            COMMON.clear_last_good_strategy_cache(path)
                        with COMMON.task_strategy_scope(8000 + worker_id, snapshot_meta=None):
                            res = COMMON.load_strategy_v2("集中", path=path)
                            if res["schedule"]["lesson1_attr"] != "Da":
                                raise AssertionError(f"unexpected attr: {res['schedule']['lesson1_attr']!r}")
                except BaseException as exc:  # pragma: no cover
                    clear_errors.append(exc)

            with hif_patch("BASE_DIR", str(root)), patch.object(COMMON.time, "sleep"):
                workers = [threading.Thread(target=mixed_worker, args=(i,)) for i in range(4)]
                for t in workers:
                    t.start()
                for t in workers:
                    t.join(timeout=10.0)
                    self.assertFalse(t.is_alive(), "mixed worker thread hung")

            self.assertEqual(clear_errors, [])


if __name__ == "__main__":
    unittest.main()
