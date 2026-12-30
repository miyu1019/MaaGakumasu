"""HIF 旧版配置转换 CLI、4 类输入源端到端、安全回滚、交互向导与 Windows .bat 集成测试。"""
from __future__ import annotations

import io
import os
import sys
import copy
import json
import hashlib
import zipfile
import tempfile
import unittest
import subprocess
from typing import Any, Optional
from pathlib import Path
from datetime import datetime
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import strategy_v2  # noqa: E402
from tools import convert_legacy_config as cli  # noqa: E402

CATALOG = strategy_v2.load_catalog()
BAT_PATH = ROOT / "convert_legacy_config_转换旧版配置.bat"


def _write_json(path: Path, payload: Any) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    snap: dict[str, bytes] = {}
    for item in sorted(root.rglob("*"), key=lambda p: p.as_posix()):
        if item.is_file():
            snap[item.relative_to(root).as_posix()] = item.read_bytes()
    return snap


def _build_minimal_interface(target_root: Path) -> None:
    """在临时目标运行包中布置最小单层 interface.json + import 任务文件。"""
    _write_json(
        target_root / "tasks" / "produce_hif.json",
        {
            "task": [
                {"name": "HIF本战", "entry": "ProduceHIF", "default_check": True},
            ],
        },
    )
    _write_json(
        target_root / "interface.json",
        {
            "interface_version": 2,
            "import": ["./tasks/produce_hif.json"],
            "task": [
                {"name": "启动游戏", "entry": "StartUp", "default_check": True},
                {"name": "领取奖励", "entry": "Award", "default_check": True},
            ],
        },
    )


def _build_legacy_cards_priority(
    *,
    professions: tuple[str, ...] = ("集中",),
    extra_priority_by_prof: Optional[dict[str, list[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    priority_profiles: dict[str, Any] = {}
    unknown_profiles: dict[str, Any] = {}
    acq_profiles: dict[str, Any] = {}
    swap_profiles: dict[str, Any] = {}
    swap_opts_profiles: dict[str, Any] = {}
    play_seq_profiles: dict[str, Any] = {}
    cond_profiles: dict[str, Any] = {}
    no_extra_profiles: dict[str, Any] = {}

    default_cards: dict[str, list[dict[str, Any]]] = {
        "集中": [
            {"key": "わたしだけの思い出+", "name": "わたしだけの思い出", "priority": 0},
            {"key": "国民的アイドル+", "name": "国民的アイドル", "priority": 1},
            {"key": "脚光+", "name": "脚光", "priority": 2},
        ],
        "好调": [
            {"key": "軽い足取り+", "name": "軽い足取り", "priority": 0},
            {"key": "愛嬌+", "name": "愛嬌", "priority": 1},
        ],
        "好印象": [
            {"key": "ファンサ+", "name": "ファンサ", "priority": 0},
        ],
    }

    for prof in professions:
        entries = (extra_priority_by_prof or {}).get(prof) or default_cards.get(prof) or default_cards["集中"]
        priority_profiles[prof] = copy.deepcopy(entries)
        unknown_profiles[prof] = 12.0 if prof == "集中" else 10.0
        acq_profiles[prof] = [{"name": "静かな意志+"}] if prof == "集中" else [{"name": "準備運動+"}]
        swap_profiles[prof] = ["愛嬌+"]
        swap_opts_profiles[prof] = {"愛嬌+": {"prefer_uncustomized": True, "allow_customized": False}}
        no_extra_profiles[prof] = ["国民的アイドル+"] if prof == "集中" else []
        if prof == "集中":
            play_seq_profiles[prof] = {
                "国民的アイドル+": {
                    "targets": ["脚光+"],
                    "wait_turns": 3,
                    "wait_after_success": False,
                },
            }
            cond_profiles[prof] = {
                "脚光+": {
                    "priority": 0,
                    "mode": "all",
                    "remaining_turns_lte": 5,
                },
            }

    return {
        "priority_profiles": priority_profiles,
        "unknown_priority_profiles": unknown_profiles,
        "preferred_acquisition_profiles": acq_profiles,
        "swap_out_priority_profiles": swap_profiles,
        "swap_out_options_profiles": swap_opts_profiles,
        "play_sequence_profiles": play_seq_profiles,
        "conditional_priority_profiles": cond_profiles,
        "no_extra_turn_profiles": no_extra_profiles,
        "fallback": "suggestion",
    }


def _build_legacy_drink_profiles(professions: tuple[str, ...] = ("集中",)) -> dict[str, Any]:
    profiles: dict[str, Any] = {}
    timings: dict[str, Any] = {}
    first_policies: dict[str, Any] = {}
    for prof in professions:
        profiles[prof] = [
            {
                "id": 12,
                "name": "ブーストエキス",
                "purchase_enabled": True,
                "use_timing": {"mode": "remaining_turn", "turn": 3},
                "first_battle_enabled": True,
                "second_battle_enabled": True,
            },
            {
                "id": 10,
                "name": "リカバリドリンク",
                "purchase_enabled": False,
                "first_battle_enabled": False,
                "second_battle_enabled": False,
            },
        ]
        timings[prof] = {"mode": "remaining_turn", "turn": 5}
        first_policies[prof] = {"enabled": True, "max_uses": 2, "unconfigured_max_uses": 1}
    return {
        "schema_version": 1,
        "profiles": profiles,
        "default_use_timing_profiles": timings,
        "first_battle_policy_profiles": first_policies,
    }


def _build_legacy_custom_selection(professions: tuple[str, ...] = ("集中",)) -> dict[str, Any]:
    profiles: dict[str, Any] = {}
    for prof in professions:
        profiles[prof] = {
            "25": {"65": 2, "18": 1},
            "29": {"70": 1},
        }
    return {
        "version": 2,
        "profiles": profiles,
    }


def _build_legacy_share_payload() -> dict[str, Any]:
    return {
        "format": "MaaGakumasu-HIF-priority",
        "version": 1,
        "priority": [
            {"key": "軽い足取り+", "name": "軽い足取り", "priority": 0},
            {"key": "愛嬌+", "name": "愛嬌", "priority": 1},
        ],
        "unknown_priority": 9.5,
        "acquisition": [{"name": "準備運動+"}],
        "swap_out": ["ファンサ+"],
        "customizations": {"25": {"65": 1}},
        "drinks": [
            {"id": 3, "name": "ビタミンドリンク", "purchase_enabled": True},
        ],
        "recognition": ["軽い足取り+"],
    }


def _build_all_18_legacy_schedule_options() -> list[dict[str, Any]]:
    """构造全部 18 个旧版迁移任务选项（含非默认值与高危反转项 index=1 -> Yes）。"""
    return [
        {"name": "HIF.老师活动", "selected_case": "Yes"},
        {"name": "HIF.第1次授业属性", "selected_case": "Da"},
        {"name": "HIF.第1次授业卡类别", "selected_case": "集中/干劲/全力"},
        {"name": "HIF.第2次授业属性", "selected_case": "Vi"},
        {"name": "HIF.第2次授业卡类别", "selected_case": "不限"},
        {"name": "HIF.SP第一优先级", "selected_case": "Vi"},
        {"name": "HIF.SP第二优先级", "selected_case": "Da"},
        {"name": "HIF.第3天行动", "selected_case": "supply"},
        {"name": "HIF.第6天行动", "selected_case": "consult"},
        {"name": "HIF.第二次授业：优先换出首次换入卡", "selected_case": "Yes"},
        {"name": "HIF.第二次授业：相谈删除本次换入卡", "selected_case": "No"},
        {"name": "HIF.授业再抽选", "selected_case": "Yes"},
        {"name": "HIF.支给再抽选", "selected_case": "Yes"},
        # 高危反转项：全表唯一 index=1 表示 Yes（0=No, 1=Yes）
        {"name": "HIF.所持上限页按优先级保留", "index": 1},
        {"name": "HIF.相谈购买饮料", "selected_case": "Yes"},
        {"name": "HIF.自定义卡后购买饮料", "selected_case": "Yes"},
        {"name": "HIF.HIF中场休息回血", "selected_case": "Yes"},
        {"name": "HIF.HIF技能卡定制", "selected_case": "No"},
    ]


def _assert_all_16_schedule_fields_migrated(testcase: unittest.TestCase, schedule: dict[str, Any]) -> None:
    testcase.assertIs(schedule["teacher_event"], True)
    testcase.assertEqual(schedule["lesson1_attr"], "Da")
    testcase.assertEqual(schedule["lesson1_category"], "集中")
    testcase.assertEqual(schedule["lesson2_attr"], "Vi")
    testcase.assertEqual(schedule["lesson2_category"], "不限")
    testcase.assertEqual(schedule["sp_priority"], ["Vi", "Da", "Vo"])
    testcase.assertEqual(schedule["day3_action"], "supply")
    testcase.assertEqual(schedule["day6_action"], "consult")
    testcase.assertEqual(schedule["rest_days"], [])
    testcase.assertEqual(schedule["second_swap_mode"], "prefer_first_out")
    testcase.assertIs(schedule["lesson_redraw"], True)
    testcase.assertIs(schedule["supply_redraw"], True)
    shop = schedule["custom_shop"]
    testcase.assertIs(shop["keep_drink_by_priority"], True)
    testcase.assertIs(shop["consult_buy_drink"], True)
    testcase.assertIs(shop["custom_end_buy_drink"], True)
    testcase.assertIs(shop["interval_heal"], True)
    testcase.assertIs(shop["enabled"], False)


def _build_legacy_instance(
    *,
    profession: str = "集中",
    include_schedule: bool = True,
    enable_debug: bool = True,
    include_removed_task: bool = True,
) -> dict[str, Any]:
    hif_options: list[dict[str, Any]] = [
        {
            "name": "HIF.培育次数",
            "index": 7,
            "selected_case": "手动输入次数",
            "sub_options": [
                {"name": "HIF.手动输入培育次数", "data": {"produce_times": "5"}},
            ],
        },
        {"name": "HIF.角色职业", "selected_case": profession},
        {"name": "HIF.HIF饮料配置", "index": 0},
    ]
    if include_schedule:
        hif_options.extend(_build_all_18_legacy_schedule_options())
    if enable_debug:
        hif_options.append({"name": "HIF.HIF Debug", "selected_case": "Yes"})

    tasks: list[dict[str, Any]] = [
        {
            "name": "HIF培育",
            "label": "$HIF培育",
            "entry": "ProduceHIF",
            "default_check": True,
            "resource": ["插件版汉化", "DMM"],
            "doc": "$HIF培育说明",
            "option": hif_options,
            "pipeline_override": {"LegacyNode": {"timeout": 1000}},
        },
        {
            "name": "启动游戏",
            "entry": "StartUp",
            "default_check": True,
        },
    ]
    current_tasks = ["HIF培育<|||>ProduceHIF", "启动游戏<|||>StartUp"]
    if include_removed_task:
        tasks.append({"name": "开始培育", "entry": "ProduceStart", "default_check": False})
        current_tasks.append("开始培育<|||>ProduceStart")

    return {
        "InstanceName": "旧版一键培育",
        "CurrentControllerName": "模拟器",
        "Resource": "插件版汉化",
        "CurrentTasks": current_tasks,
        "TaskItems": tasks,
        "ResourceOptionItems": {"插件版汉化": [{"name": "测试选项", "index": 0}]},
    }


def _build_cleaned_v2_instance(profession: str = "集中") -> dict[str, Any]:
    return {
        "InstanceName": "新版一键培育",
        "CurrentControllerName": "模拟器",
        "Resource": "官服",
        "CurrentTasks": ["HIF本战<|||>ProduceHIF"],
        "TaskItems": [
            {
                "name": "HIF本战",
                "label": "$HIF本战",
                "entry": "ProduceHIF",
                "default_check": True,
                "option": [
                    {"name": "HIF.培育次数", "data": {"produce_times": "2"}},
                    {"name": "HIF.角色职业", "selected_case": profession},
                ],
            },
        ],
        "ResourceOptionItems": {},
    }


def _build_legacy_zip(
    zip_path: Path,
    *,
    wrapper_dir: str = "MaaSettingsExport",
    mixed_case: bool = True,
    professions: tuple[str, ...] = ("集中",),
    instance_profession: str = "集中",
    enable_debug: bool = True,
    include_removed_task: bool = True,
    include_non_config_decoys: bool = True,
) -> None:
    prefix = f"{wrapper_dir.rstrip('/')}/" if wrapper_dir else ""
    cfg_dir = "Config" if mixed_case else "config"
    hif_dir = "HIF" if mixed_case else "hif"
    inst_dir = "Instances" if mixed_case else "instances"
    res_dir = "Resource" if mixed_case else "resource"

    entries: dict[str, bytes] = {
        f"{cfg_dir}/{hif_dir}/{'Cards_Priority.json' if mixed_case else 'cards_priority.json'}": (
            json.dumps(_build_legacy_cards_priority(professions=professions), ensure_ascii=False, indent=2).encode("utf-8")
        ),
        f"{cfg_dir}/{hif_dir}/{'HIF_Drink_Profiles.json' if mixed_case else 'hif_drink_profiles.json'}": (
            json.dumps(_build_legacy_drink_profiles(professions=professions), ensure_ascii=False, indent=2).encode("utf-8")
        ),
        f"{cfg_dir}/{hif_dir}/{'HIF_Custom_Card_Selection.json' if mixed_case else 'hif_custom_card_selection.json'}": (
            json.dumps(_build_legacy_custom_selection(professions=professions), ensure_ascii=False, indent=2).encode("utf-8")
        ),
        f"{cfg_dir}/{inst_dir}/hif.json": (
            json.dumps(
                _build_legacy_instance(
                    profession=instance_profession,
                    enable_debug=enable_debug,
                    include_removed_task=include_removed_task,
                ),
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
        ),
        f"{cfg_dir}/{'Config.json' if mixed_case else 'config.json'}": (
            json.dumps({"Theme": "Dark", "CurrentInstance": "hif"}, ensure_ascii=False).encode("utf-8")
        ),
        f"{cfg_dir}/{'Maa_Option.json' if mixed_case else 'maa_option.json'}": (
            json.dumps({"logging": True, "save_draw": False}, ensure_ascii=False).encode("utf-8")
        ),
        ("AppSettings.json" if mixed_case else "appsettings.json"): (
            json.dumps({"Language": "zh-CN", "CustomSetting": "from-zip"}, ensure_ascii=False).encode("utf-8")
        ),
        f"{res_dir}/{'MFA_Layout.json' if mixed_case else 'mfa_layout.json'}": (
            json.dumps({"layout": "v1-custom"}, ensure_ascii=False).encode("utf-8")
        ),
    }

    manifest_files = {
        rel.lower(): {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        for rel, raw in entries.items()
    }
    manifest_bytes = json.dumps({"format": 1, "files": manifest_files}, ensure_ascii=False).encode("utf-8")
    manifest_name = "Backup-Manifest.json" if mixed_case else "backup-manifest.json"

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{prefix}{manifest_name}", manifest_bytes)
        for rel, raw in entries.items():
            zf.writestr(f"{prefix}{rel}", raw)
        if include_non_config_decoys:
            zf.writestr(f"{prefix}upstream/MaaGakumasu/interface.json", b'{"legacy": true}')
            zf.writestr(f"{prefix}data/hif/run_history.jsonl", b'{"run": 1}\n')


def _run_cli(
    argv: list[str],
    *,
    input_fn: Any = None,
) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    kwargs: dict[str, Any] = {}
    if input_fn is not None:
        kwargs["input_fn"] = input_fn
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        code = cli.main(argv, **kwargs)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class TestFourSourceTypesEndToEnd(unittest.TestCase):
    """覆盖 4 种旧版输入源端到端迁移与 ZIP 安全对抗。"""

    def test_type_a_zip_mixed_case_wrapper_full_migration_and_readonly_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-20261229.zip"
            target = base / "runtime_v2"
            _build_minimal_interface(target)
            _build_legacy_zip(src_zip, wrapper_dir="MaaSettingsWrapper", mixed_case=True, enable_debug=True)
            source_bytes_before = src_zip.read_bytes()

            report = cli.convert_runtime(
                src_zip,
                target_root=target,
                skip_process_check=True,
                now=datetime(2026, 12, 29, 10, 0, 0),
            )

            self.assertTrue(report["ok"])
            self.assertEqual(report["source_kind"], "zip")
            self.assertEqual(report["source_label"], "旧版设置备份 ZIP")
            self.assertTrue(any(it["category"] == "zip_wrapper" for it in report["issues"]))

            # 校验产出 strategy_v2.json 合法且策略/日程完整迁入
            strat_path = target / "config" / "hif" / "strategy_v2.json"
            self.assertTrue(strat_path.is_file())
            strategy = json.loads(strat_path.read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(strategy, catalog=CATALOG), [])
            conc = strategy["professions"]["集中"]
            self.assertEqual(
                conc["battle"]["priority_card_ids"],
                [CATALOG.card_id("わたしだけの思い出+"), CATALOG.card_id("国民的アイドル+"), CATALOG.card_id("脚光+")],
            )
            self.assertEqual(conc["drinks"]["preferred_drink_ids"], [12])
            self.assertEqual(conc["drinks"]["shop_buy_drink_ids"], [12])
            self.assertEqual(conc["drinks"]["disabled_drink_ids"], [10])
            self.assertEqual([c["card_id"] for c in conc["acquisition"]["customizations"]], [25, 29])
            _assert_all_16_schedule_fields_migrated(self, conc["schedule"])

            # 实例适配验证
            inst_path = target / "config" / "instances" / "hif.json"
            inst = json.loads(inst_path.read_text(encoding="utf-8"))
            self.assertEqual(inst["Resource"], "官服")
            self.assertIn("官服", inst["ResourceOptionItems"])
            self.assertNotIn("插件版汉化", inst["ResourceOptionItems"])
            self.assertIn("HIF本战<|||>ProduceHIF", inst["CurrentTasks"])
            hif_task = next(t for t in inst["TaskItems"] if t.get("entry") == "ProduceHIF")
            self.assertEqual(hif_task["name"], "HIF本战")
            self.assertEqual(hif_task["label"], "$HIF本战")
            self.assertNotIn("pipeline_override", hif_task)
            count_opt = next(o for o in hif_task["option"] if o["name"] == "HIF.培育次数")
            self.assertEqual(count_opt["data"]["produce_times"], "5")
            opt_names = {o["name"] for o in hif_task["option"]}
            self.assertNotIn("HIF.HIF Debug", opt_names)
            self.assertNotIn("HIF.老师活动", opt_names)
            self.assertNotIn("HIF.HIF饮料配置", opt_names)

            # HIF Debug=Yes -> config/maa_option.json save_draw=True（并保留原有键）
            maa_opt = json.loads((target / "config" / "maa_option.json").read_text(encoding="utf-8"))
            self.assertIs(maa_opt["save_draw"], True)
            self.assertIs(maa_opt["logging"], True)

            # 透传 appsettings.json / resource/mfa_layout.json / config/config.json（归一化路径）
            self.assertEqual(
                json.loads((target / "appsettings.json").read_text(encoding="utf-8"))["CustomSetting"],
                "from-zip",
            )
            self.assertEqual(
                json.loads((target / "resource" / "mfa_layout.json").read_text(encoding="utf-8"))["layout"],
                "v1-custom",
            )
            self.assertEqual(
                json.loads((target / "config" / "config.json").read_text(encoding="utf-8"))["Theme"],
                "Dark",
            )

            # ZIP 中非配置目录严禁复制
            self.assertFalse((target / "upstream").exists())
            self.assertFalse((target / "data").exists())

            # 源 ZIP 逐字节只读未被改写
            self.assertEqual(src_zip.read_bytes(), source_bytes_before)

    def test_type_a_zip_security_adversarial_entries_all_blocked(self):
        drive_prefix = chr(67) + ":"
        cases: list[tuple[str, Any]] = [
            ("traversal_posix", lambda zf: zf.writestr("../evil.json", b"{}")),
            ("traversal_nested", lambda zf: zf.writestr("config/../../evil.json", b"{}")),
            ("traversal_backslash", lambda zf: zf.writestr("..\\evil.json", b"{}")),
            ("absolute_slash", lambda zf: zf.writestr("/config/hif/cards_priority.json", b"{}")),
            ("absolute_backslash", lambda zf: zf.writestr("\\config\\hif\\cards_priority.json", b"{}")),
            ("colon_segment", lambda zf: zf.writestr("foo:bar/config.json", b"{}")),
            ("colon_drive_slash", lambda zf: zf.writestr(drive_prefix + "/evil.json", b"{}")),
            ("colon_drive_backslash", lambda zf: zf.writestr(drive_prefix + "\\evil.json", b"{}")),
            (
                "symlink_entry",
                lambda zf: zf.writestr(
                    self._make_zip_info("config/hif/cards_priority.json", mode=0o120777),
                    b"/etc/passwd",
                ),
            ),
            (
                "special_fifo_entry",
                lambda zf: zf.writestr(
                    self._make_zip_info("config/hif/cards_priority.json", mode=0o010644),
                    b"",
                ),
            ),
            (
                "case_duplicate",
                lambda zf: (
                    zf.writestr("config/hif/cards_priority.json", b"{}"),
                    zf.writestr("Config/HIF/CARDS_PRIORITY.JSON", b"{}"),
                ),
            ),
        ]

        for label, writer in cases:
            with self.subTest(attack=label), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                evil_zip = base / f"maa-settings-{label}.zip"
                target = base / "target"
                target.mkdir()
                with zipfile.ZipFile(evil_zip, "w") as zf:
                    writer(zf)
                zip_bytes_before = evil_zip.read_bytes()
                target_snap_before = _snapshot_tree(target)

                with self.assertRaises(ValueError):
                    cli.convert_runtime(evil_zip, target_root=target, skip_process_check=True)

                code, _out, err = _run_cli([str(evil_zip), "--target", str(target), "--yes", "--skip-process-check"])
                self.assertNotEqual(code, 0)
                self.assertIn("转换失败", err)
                self.assertEqual(_snapshot_tree(target), target_snap_before)
                self.assertEqual(evil_zip.read_bytes(), zip_bytes_before)

    @staticmethod
    def _make_zip_info(filename: str, *, mode: int) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(filename)
        info.external_attr = mode << 16
        return info

    def test_type_b_legacy_dual_layer_runtime_dir_excludes_upstream_and_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            legacy_dir = base / "old_dual_layer"
            target = base / "new_single_layer"
            _build_minimal_interface(target)

            # 目标自有 data/ 必须原样保留
            target_history = target / "data" / "hif" / "run_history.jsonl"
            target_history.parent.mkdir(parents=True, exist_ok=True)
            target_history.write_bytes(b'{"target_only": true}\n')

            # 构造旧双层运行目录（含严禁复制的 upstream/ 与 data/）
            _write_json(legacy_dir / "config" / "hif" / "cards_priority.json", _build_legacy_cards_priority())
            _write_json(legacy_dir / "config" / "hif" / "hif_drink_profiles.json", _build_legacy_drink_profiles())
            _write_json(legacy_dir / "config" / "hif" / "hif_custom_card_selection.json", _build_legacy_custom_selection())
            _write_json(legacy_dir / "config" / "instances" / "hif.json", _build_legacy_instance(enable_debug=False))
            _write_json(legacy_dir / "config" / "config.json", {"CurrentInstance": "hif"})
            _write_json(legacy_dir / "config" / "maa_option.json", {"logging": False})
            _write_json(legacy_dir / "appsettings.json", {"Marker": "dual-layer"})
            _write_json(legacy_dir / "resource" / "mfa_layout.json", {"dock": "left"})

            (legacy_dir / "upstream" / "MaaGakumasu").mkdir(parents=True)
            (legacy_dir / "upstream" / "MaaGakumasu" / "interface.json").write_bytes(b'{"upstream": true}')
            (legacy_dir / "data" / "hif").mkdir(parents=True)
            (legacy_dir / "data" / "hif" / "run_history.jsonl").write_bytes(b'{"legacy_run": 99}\n')
            (legacy_dir / "data" / "hif" / "screenshot.png").write_bytes(b"\x89PNGlegacy")
            (legacy_dir / "extensions" / "hif").mkdir(parents=True)
            (legacy_dir / "extensions" / "hif" / "legacy.txt").write_bytes(b"do-not-copy")

            src_snap_before = _snapshot_tree(legacy_dir)

            report = cli.convert_runtime(legacy_dir, target_root=target, skip_process_check=True)

            self.assertTrue(report["ok"])
            self.assertEqual(report["source_kind"], "runtime_dir")
            strategy = json.loads((target / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(strategy, catalog=CATALOG), [])
            _assert_all_16_schedule_fields_migrated(self, strategy["professions"]["集中"]["schedule"])

            # 仅迁移用户配置，严禁复制 upstream/、data/、extensions/
            self.assertTrue((target / "config" / "instances" / "hif.json").is_file())
            self.assertEqual(
                json.loads((target / "appsettings.json").read_text(encoding="utf-8"))["Marker"],
                "dual-layer",
            )
            self.assertEqual(
                json.loads((target / "resource" / "mfa_layout.json").read_text(encoding="utf-8"))["dock"],
                "left",
            )
            self.assertFalse((target / "upstream").exists())
            self.assertFalse((target / "extensions").exists())
            self.assertFalse((target / "data" / "hif" / "screenshot.png").exists())
            self.assertEqual(target_history.read_bytes(), b'{"target_only": true}\n')

            # 源运行目录逐字节只读未被改写
            self.assertEqual(_snapshot_tree(legacy_dir), src_snap_before)

    def test_type_c_legacy_archive_dir_ignores_editor_backup_warns_placeholders_and_rescues_bak(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "runtime_v2"
            _build_minimal_interface(target)

            archive_dir = target / "backup" / "legacy_v1_20261229_090000"
            _write_json(archive_dir / "cards_priority.json", _build_legacy_cards_priority())
            # 早期编辑器快照包含不同哨兵卡，应被忽略
            _write_json(
                archive_dir / "cards_priority.before_visual_editor.json",
                {
                    "priority_profiles": {
                        "集中": [{"key": "ファンサ+", "priority": 0}],
                    },
                },
            )
            _write_json(archive_dir / "hif_drink_profiles.json", _build_legacy_drink_profiles())
            _write_json(archive_dir / "hif_custom_card_selection.json", _build_legacy_custom_selection())
            # 3 个历史占位文件均应触发 warning
            for placeholder in ("custom_cards.json", "play_sequences.json", "swap_out_priority.json"):
                _write_json(archive_dir / placeholder, {})

            # 目标活实例已被新版清理旧日程，旧 18 项仅存于 .before-task-state-v1.bak 中
            live_inst_path = target / "config" / "instances" / "hif.json"
            bak_inst_path = target / "config" / "instances" / "hif.json.before-task-state-v1.bak"
            live_bytes_before = _write_json(live_inst_path, _build_cleaned_v2_instance(profession="集中"))
            bak_bytes_before = _write_json(bak_inst_path, _build_legacy_instance(profession="集中", enable_debug=False))
            archive_snap_before = _snapshot_tree(archive_dir)

            report = cli.convert_runtime(archive_dir, target_root=target, skip_process_check=True)

            self.assertTrue(report["ok"])
            self.assertEqual(report["source_kind"], "archive_dir")
            strategy = json.loads((target / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(strategy, catalog=CATALOG), [])

            # 校验 before_visual_editor 被忽略
            conc_prio = strategy["professions"]["集中"]["battle"]["priority_card_ids"]
            self.assertNotIn(CATALOG.card_id("ファンサ+"), conc_prio)
            self.assertIn(CATALOG.card_id("わたしだけの思い出+"), conc_prio)
            self.assertTrue(
                any(it["level"] == "info" and it["category"] == "legacy_backup_ignored" for it in report["issues"])
            )

            # 校验 3 个占位文件均发出 warning
            placeholder_warnings = [
                it for it in report["issues"] if it["level"] == "warning" and it["category"] == "legacy_placeholder_file"
            ]
            self.assertEqual(len(placeholder_warnings), 3)

            # 校验自动只读回探目标 .bak 成功抢救全部 16 项旧日程
            _assert_all_16_schedule_fields_migrated(self, strategy["professions"]["集中"]["schedule"])
            self.assertTrue(any(src.endswith(".before-task-state-v1.bak") for src in report["schedule_sources_used"]))
            self.assertTrue(any(it["category"] == "legacy_option_rescue" for it in report["issues"]))

            # 源归档目录及目标实例/.bak 均逐字节未改写
            self.assertEqual(_snapshot_tree(archive_dir), archive_snap_before)
            self.assertEqual(live_inst_path.read_bytes(), live_bytes_before)
            self.assertEqual(bak_inst_path.read_bytes(), bak_bytes_before)

    def test_type_d_single_legacy_strategy_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "target"
            _build_minimal_interface(target)

            # 1) 标准文件名 cards_priority.json
            single_file = base / "cards_priority.json"
            src_bytes = _write_json(single_file, _build_legacy_cards_priority(professions=("好调",)))
            report = cli.convert_runtime(single_file, target_root=target, skip_process_check=True)

            self.assertTrue(report["ok"])
            self.assertEqual(report["source_kind"], "single_file")
            self.assertEqual(report["converted_professions"], ["好调"])
            strategy = json.loads((target / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(strategy, catalog=CATALOG), [])
            self.assertEqual(
                strategy["professions"]["好调"]["battle"]["priority_card_ids"],
                [CATALOG.card_id("軽い足取り+"), CATALOG.card_id("愛嬌+")],
            )
            self.assertEqual(single_file.read_bytes(), src_bytes)

            # 2) 重命名的单饮料策略 JSON（按内容结构自动识别）
            renamed_drinks = base / "my_old_drinks_backup.json"
            drink_bytes = _write_json(renamed_drinks, _build_legacy_drink_profiles(professions=("好调",)))
            report2 = cli.convert_runtime(renamed_drinks, target_root=target, skip_process_check=True)
            self.assertTrue(report2["ok"])
            self.assertEqual(report2["source_kind"], "single_file")
            strategy2 = json.loads((target / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(strategy2, catalog=CATALOG), [])
            self.assertEqual(strategy2["professions"]["好调"]["drinks"]["preferred_drink_ids"], [12])
            self.assertEqual(renamed_drinks.read_bytes(), drink_bytes)

    def test_type_d_rejects_already_v2_strategy_and_v2_share(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "target"
            target.mkdir()

            v2_strategy = strategy_v2.blank_strategy_v2()
            v2_strategy_path = base / "strategy_v2.json"
            v2_strat_bytes = _write_json(v2_strategy_path, v2_strategy)

            v2_share = strategy_v2.export_share_package(v2_strategy, "集中", catalog=CATALOG)
            v2_share_path = base / "share_v2.json"
            v2_share_bytes = _write_json(v2_share_path, v2_share)

            for path, orig_bytes, expected_hint in (
                (v2_strategy_path, v2_strat_bytes, "Schema v2 策略文件"),
                (v2_share_path, v2_share_bytes, "Schema v2 分享包"),
            ):
                with self.subTest(file=path.name):
                    code, _out, err = _run_cli([str(path), "--target", str(target), "--yes", "--skip-process-check"])
                    self.assertNotEqual(code, 0)
                    self.assertIn(expected_hint, err)
                    self.assertEqual(path.read_bytes(), orig_bytes)
                    self.assertEqual(_snapshot_tree(target), {})

    def test_type_d_legacy_share_requires_profession_and_produces_importable_v2_share(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "target"
            target.mkdir()
            share_file = base / "old_sense_share.json"
            src_bytes = _write_json(share_file, _build_legacy_share_payload())

            # 未传 --share-profession：非交互模式返回非零且输出中文提示
            code, _out, err = _run_cli([str(share_file), "--target", str(target), "--yes", "--skip-process-check"])
            self.assertEqual(code, 2)
            self.assertIn("旧版单职业分享", err)
            self.assertIn("--share-profession", err)
            self.assertFalse(share_file.with_name("old_sense_share.v2_share.json").exists())

            # 传入 --share-profession：产出合法 v2 分享包并可被 validate_share_package 与 import_share_package 接收
            out_share = base / "converted_share_v2.json"
            code2, out2, err2 = _run_cli([
                str(share_file),
                "--target",
                str(target),
                "--share-profession",
                "好调",
                "--output",
                str(out_share),
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code2, 0, msg=err2)
            self.assertIn("单职业分享包转换", out2)
            self.assertTrue(out_share.is_file())

            pkg = json.loads(out_share.read_text(encoding="utf-8"))
            self.assertEqual(
                strategy_v2.validate_share_package(pkg, expected_profession="好调", catalog=CATALOG),
                [],
            )
            imported = strategy_v2.import_share_package(
                strategy_v2.blank_strategy_v2(),
                pkg,
                target_profession="好调",
                catalog=CATALOG,
            )
            self.assertEqual(strategy_v2.validate_strategy_v2(imported, catalog=CATALOG), [])
            self.assertEqual(
                imported["professions"]["好调"]["battle"]["priority_card_ids"],
                [CATALOG.card_id("軽い足取り+"), CATALOG.card_id("愛嬌+")],
            )
            self.assertEqual(imported["professions"]["好调"]["drinks"]["preferred_drink_ids"], [3])
            self.assertEqual(share_file.read_bytes(), src_bytes)


class TestCliOptionsSafetyAndRollback(unittest.TestCase):
    """覆盖 CLI 参数、安全备份、故障注入全量回滚、归档标记清理与进程检测阻断。"""

    def test_dry_run_performs_zero_disk_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-dryrun.zip"
            target = base / "target"
            _build_minimal_interface(target)
            _write_json(target / "config" / "hif" / "strategy_v2.json", strategy_v2.blank_strategy_v2())
            _write_json(target / "config" / "hif" / ".legacy_v1_archived.json", {"archive_rel_dir": "backup/legacy_v1_x"})
            _write_json(target / "config" / "instances" / "hif.json", _build_cleaned_v2_instance())
            _build_legacy_zip(src_zip)

            before_snap = _snapshot_tree(target)
            code, out, err = _run_cli([str(src_zip), "--target", str(target), "--dry-run", "--skip-process-check"])

            self.assertEqual(code, 0, msg=err)
            self.assertIn("预演模式", out)
            self.assertEqual(_snapshot_tree(target), before_snap)
            self.assertFalse((target / "backup").exists())

    def test_strategy_only_writes_only_strategy_v2_while_extracting_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-strategy-only.zip"
            target = base / "target"
            _build_minimal_interface(target)

            orig_inst = _write_json(target / "config" / "instances" / "hif.json", _build_cleaned_v2_instance())
            orig_app = _write_json(target / "appsettings.json", {"KeepMe": True})
            orig_layout = _write_json(target / "resource" / "mfa_layout.json", {"layout": "target-original"})
            orig_opt = _write_json(target / "config" / "maa_option.json", {"save_draw": False})
            _build_legacy_zip(src_zip, enable_debug=True)
            rep_path = base / "strategy_only_report.json"

            code, _out, err = _run_cli([
                str(src_zip),
                "--target",
                str(target),
                "--strategy-only",
                "--report-json",
                str(rep_path),
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code, 0, msg=err)
            report = json.loads(rep_path.read_text(encoding="utf-8"))

            self.assertEqual(report["written_files"], ["config/hif/strategy_v2.json"])
            strategy = json.loads((target / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(strategy, catalog=CATALOG), [])
            # 仍从源实例提取 16 项旧日程
            _assert_all_16_schedule_fields_migrated(self, strategy["professions"]["集中"]["schedule"])

            # 目标实例、appsettings、layout、maa_option 均未被改写
            self.assertEqual((target / "config" / "instances" / "hif.json").read_bytes(), orig_inst)
            self.assertEqual((target / "appsettings.json").read_bytes(), orig_app)
            self.assertEqual((target / "resource" / "mfa_layout.json").read_bytes(), orig_layout)
            self.assertEqual((target / "config" / "maa_option.json").read_bytes(), orig_opt)

    def test_merge_mode_merge_vs_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_file = base / "cards_priority.json"
            _write_json(src_file, _build_legacy_cards_priority(professions=("好调",)))

            existing_v2 = strategy_v2.blank_strategy_v2()
            existing_v2["professions"]["集中"]["battle"]["priority_card_ids"] = [CATALOG.card_id("わたしだけの思い出+")]
            existing_v2["professions"]["好印象"]["battle"]["priority_card_ids"] = [CATALOG.card_id("ファンサ+")]

            # merge 模式保留既有 集中/好印象，仅更新来源涉及的 好调
            target_merge = base / "target_merge"
            _write_json(target_merge / "config" / "hif" / "strategy_v2.json", existing_v2)
            code_m, _out_m, err_m = _run_cli([
                str(src_file),
                "--target",
                str(target_merge),
                "--merge-mode",
                "merge",
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code_m, 0, msg=err_m)
            merged = json.loads((target_merge / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(merged, catalog=CATALOG), [])
            self.assertEqual(merged["professions"]["集中"]["battle"]["priority_card_ids"], [CATALOG.card_id("わたしだけの思い出+")])
            self.assertEqual(merged["professions"]["好印象"]["battle"]["priority_card_ids"], [CATALOG.card_id("ファンサ+")])
            self.assertEqual(
                merged["professions"]["好调"]["battle"]["priority_card_ids"],
                [CATALOG.card_id("軽い足取り+"), CATALOG.card_id("愛嬌+")],
            )

            # overwrite 模式按空白骨架重建，既有 集中/好印象 清空
            target_over = base / "target_overwrite"
            _write_json(target_over / "config" / "hif" / "strategy_v2.json", existing_v2)
            code_o, _out_o, err_o = _run_cli([
                str(src_file),
                "--target",
                str(target_over),
                "--merge-mode",
                "overwrite",
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code_o, 0, msg=err_o)
            overwritten = json.loads((target_over / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(overwritten, catalog=CATALOG), [])
            self.assertEqual(overwritten["professions"]["集中"]["battle"]["priority_card_ids"], [])
            self.assertEqual(overwritten["professions"]["好印象"]["battle"]["priority_card_ids"], [])
            self.assertEqual(
                overwritten["professions"]["好调"]["battle"]["priority_card_ids"],
                [CATALOG.card_id("軽い足取り+"), CATALOG.card_id("愛嬌+")],
            )

    def test_schedule_scope_instance_profession_vs_all_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-multi-prof.zip"
            _build_legacy_zip(
                src_zip,
                professions=("集中", "好调"),
                instance_profession="集中",
                enable_debug=False,
            )

            # instance-profession：仅写入实例所属职业 集中，好调 保持默认日程
            target_single = base / "target_single"
            _build_minimal_interface(target_single)
            code_s, _out_s, err_s = _run_cli([
                str(src_zip),
                "--target",
                str(target_single),
                "--schedule-scope",
                "instance-profession",
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code_s, 0, msg=err_s)
            st_single = json.loads((target_single / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            _assert_all_16_schedule_fields_migrated(self, st_single["professions"]["集中"]["schedule"])
            self.assertIs(st_single["professions"]["好调"]["schedule"]["teacher_event"], False)
            self.assertEqual(st_single["professions"]["好调"]["schedule"]["day3_action"], "rest")

            # all-configured：广播至全部已配置职业（集中 + 好调），未配置职业 元気 保持默认
            target_all = base / "target_all"
            _build_minimal_interface(target_all)
            code_a, _out_a, err_a = _run_cli([
                str(src_zip),
                "--target",
                str(target_all),
                "--schedule-scope",
                "all-configured",
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code_a, 0, msg=err_a)
            st_all = json.loads((target_all / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            _assert_all_16_schedule_fields_migrated(self, st_all["professions"]["集中"]["schedule"])
            _assert_all_16_schedule_fields_migrated(self, st_all["professions"]["好调"]["schedule"])
            self.assertIs(st_all["professions"]["元気"]["schedule"]["teacher_event"], False)

    def test_clean_removed_tasks_default_warns_and_flag_cleans(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-tasks.zip"
            _build_legacy_zip(src_zip, include_removed_task=True, enable_debug=False)

            # 默认不清理已移除上游任务，仅告警保留
            target_keep = base / "target_keep"
            _build_minimal_interface(target_keep)
            rep_keep_path = base / "rep_keep.json"
            code_k, _out_k, err_k = _run_cli([
                str(src_zip),
                "--target",
                str(target_keep),
                "--report-json",
                str(rep_keep_path),
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code_k, 0, msg=err_k)
            rep_keep = json.loads(rep_keep_path.read_text(encoding="utf-8"))
            inst_keep = json.loads((target_keep / "config" / "instances" / "hif.json").read_text(encoding="utf-8"))
            self.assertIn("ProduceStart", [t["entry"] for t in inst_keep["TaskItems"]])
            self.assertIn("开始培育<|||>ProduceStart", inst_keep["CurrentTasks"])
            self.assertTrue(any(it["category"] == "removed_upstream_task" for it in rep_keep["issues"]))

            # 开启 --clean-removed-tasks 自动剔除 ProduceStart
            target_clean = base / "target_clean"
            _build_minimal_interface(target_clean)
            rep_clean_path = base / "rep_clean.json"
            code_c, _out_c, err_c = _run_cli([
                str(src_zip),
                "--target",
                str(target_clean),
                "--clean-removed-tasks",
                "--report-json",
                str(rep_clean_path),
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code_c, 0, msg=err_c)
            rep_clean = json.loads(rep_clean_path.read_text(encoding="utf-8"))
            inst_clean = json.loads((target_clean / "config" / "instances" / "hif.json").read_text(encoding="utf-8"))
            self.assertNotIn("ProduceStart", [t["entry"] for t in inst_clean["TaskItems"]])
            self.assertNotIn("开始培育<|||>ProduceStart", inst_clean["CurrentTasks"])
            self.assertIn("ProduceHIF", [t["entry"] for t in inst_clean["TaskItems"]])
            self.assertIn("StartUp", [t["entry"] for t in inst_clean["TaskItems"]])
            self.assertEqual(rep_clean["adapted_instances"][0]["removed_tasks"], ["开始培育"])

    def test_output_option_and_blocks_output_inside_readonly_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / "legacy_dir"
            target = base / "target"
            _build_minimal_interface(target)
            _write_json(src_dir / "config" / "hif" / "cards_priority.json", _build_legacy_cards_priority())
            src_snap = _snapshot_tree(src_dir)
            target_snap = _snapshot_tree(target)

            # 独立 --output 输出有效 v2 且完全不触碰目标目录
            out_file = base / "standalone" / "out_v2.json"
            code_ok, out_txt, err_txt = _run_cli([
                str(src_dir),
                "--target",
                str(target),
                "--output",
                str(out_file),
                "--yes",
                "--skip-process-check",
            ])
            self.assertEqual(code_ok, 0, msg=err_txt)
            self.assertIn("独立文件输出", out_txt)
            self.assertTrue(out_file.is_file())
            self.assertEqual(strategy_v2.validate_strategy_v2(json.loads(out_file.read_text(encoding="utf-8")), catalog=CATALOG), [])
            self.assertEqual(_snapshot_tree(target), target_snap)

            # 拦截 --output 落入只读源目录内部
            inside_out = src_dir / "config" / "hif" / "strategy_v2.json"
            code_bad1, _o1, err_bad1 = _run_cli([
                str(src_dir),
                "--target",
                str(target),
                "--output",
                str(inside_out),
                "--yes",
                "--skip-process-check",
            ])
            self.assertNotEqual(code_bad1, 0)
            self.assertIn("只读源目录内部", err_bad1)
            self.assertEqual(_snapshot_tree(src_dir), src_snap)

            # 拦截 --output 与单源文件同名
            single_src = src_dir / "config" / "hif" / "cards_priority.json"
            code_bad2, _o2, err_bad2 = _run_cli([
                str(single_src),
                "--target",
                str(target),
                "--output",
                str(single_src),
                "--yes",
                "--skip-process-check",
            ])
            self.assertNotEqual(code_bad2, 0)
            self.assertIn("不能与源文件路径相同", err_bad2)
            self.assertEqual(_snapshot_tree(src_dir), src_snap)

    def test_report_json_option_writes_report_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-rep.zip"
            target = base / "target"
            _build_minimal_interface(target)
            _build_legacy_zip(src_zip)
            rep_path = base / "reports" / "cli_report.json"

            code, _out, err = _run_cli([
                str(src_zip),
                "--target",
                str(target),
                "--dry-run",
                "--report-json",
                str(rep_path),
                "--skip-process-check",
            ])
            self.assertEqual(code, 0, msg=err)
            self.assertTrue(rep_path.is_file())
            data = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertTrue(data["ok"])
            self.assertTrue(data["dry_run"])
            self.assertEqual(data["source_kind"], "zip")
            self.assertIn("集中", data["converted_professions"])

    def test_pre_convert_backup_stores_originals_and_conversion_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-backup.zip"
            target = base / "target"
            _build_minimal_interface(target)
            orig_strat = _write_json(target / "config" / "hif" / "strategy_v2.json", strategy_v2.blank_strategy_v2())
            orig_inst = _write_json(target / "config" / "instances" / "hif.json", _build_cleaned_v2_instance())
            orig_app = _write_json(target / "appsettings.json", {"Version": "before"})
            _build_legacy_zip(src_zip)

            report = cli.convert_runtime(
                src_zip,
                target_root=target,
                skip_process_check=True,
                now=datetime(2026, 12, 29, 11, 22, 33),
            )

            backup_dir = Path(report["backup_dir"])
            self.assertEqual(backup_dir.name, "pre_convert_20261229_112233")
            self.assertEqual((backup_dir / "config" / "hif" / "strategy_v2.json").read_bytes(), orig_strat)
            self.assertEqual((backup_dir / "config" / "instances" / "hif.json").read_bytes(), orig_inst)
            self.assertEqual((backup_dir / "appsettings.json").read_bytes(), orig_app)

            txt_path = backup_dir / "conversion_report.txt"
            json_path = backup_dir / "conversion_report.json"
            self.assertTrue(txt_path.is_file())
            self.assertTrue(json_path.is_file())
            self.assertIn("HIF 旧版配置迁移报告", txt_path.read_text(encoding="utf-8"))
            saved_rep = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertTrue(saved_rep["ok"])
            self.assertEqual(saved_rep["backup_dir"], str(backup_dir))

    def test_mid_write_fault_triggers_full_atomic_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-rollback.zip"
            target = base / "target"
            _build_minimal_interface(target)

            orig_strat = _write_json(target / "config" / "hif" / "strategy_v2.json", strategy_v2.blank_strategy_v2())
            orig_inst = _write_json(target / "config" / "instances" / "hif.json", _build_cleaned_v2_instance())
            orig_marker = _write_json(target / "config" / "hif" / ".legacy_v1_archived.json", {"archived": True})
            _build_legacy_zip(src_zip, enable_debug=True)

            # 1) 写盘中途（改写既有 strategy_v2/hif.json 并新建 appsettings.json 之后，写 resource/mfa_layout.json 时）注入异常
            real_atomic_write = cli._atomic_write_bytes
            fail_path = (target / "resource" / "mfa_layout.json").resolve()
            triggered = {"hit": False}

            def _flaky_write(path: Path, raw_bytes: bytes) -> None:
                if path.resolve() == fail_path and not triggered["hit"]:
                    triggered["hit"] = True
                    raise OSError("simulated disk write failure")
                real_atomic_write(path, raw_bytes)

            with mock.patch.object(cli, "_atomic_write_bytes", side_effect=_flaky_write):
                with self.assertRaises(RuntimeError) as ctx:
                    cli.convert_runtime(src_zip, target_root=target, skip_process_check=True)

            self.assertTrue(triggered["hit"])
            self.assertIn("已自动全量回滚", str(ctx.exception))
            # 既有文件逐字节恢复原状
            self.assertEqual((target / "config" / "hif" / "strategy_v2.json").read_bytes(), orig_strat)
            self.assertEqual((target / "config" / "instances" / "hif.json").read_bytes(), orig_inst)
            self.assertEqual((target / "config" / "hif" / ".legacy_v1_archived.json").read_bytes(), orig_marker)
            # 中途新建的文件已清理，无半截文件与 .tmp 残留
            self.assertFalse((target / "appsettings.json").exists())
            self.assertFalse((target / "resource" / "mfa_layout.json").exists())
            self.assertFalse((target / "config" / "maa_option.json").exists())
            self.assertEqual(list(target.rglob("*.tmp")), [])
            # 备份目录完整保留
            pre_backups = list((target / "backup").glob("pre_convert_*"))
            self.assertEqual(len(pre_backups), 1)
            self.assertEqual((pre_backups[0] / "config" / "hif" / "strategy_v2.json").read_bytes(), orig_strat)

            # 2) 删除归档标记阶段注入异常，同样触发全部已写文件回滚
            marker_target = (target / "config" / "hif" / ".legacy_v1_archived.json").resolve()
            real_unlink = Path.unlink
            del_triggered = {"hit": False}

            def _flaky_unlink(self_path: Path, *args: Any, **kwargs: Any) -> None:
                if self_path.resolve() == marker_target and not del_triggered["hit"]:
                    del_triggered["hit"] = True
                    raise OSError("simulated marker unlink failure")
                real_unlink(self_path, *args, **kwargs)

            with mock.patch.object(Path, "unlink", _flaky_unlink):
                with self.assertRaises(RuntimeError) as ctx2:
                    cli.convert_runtime(src_zip, target_root=target, skip_process_check=True)

            self.assertTrue(del_triggered["hit"])
            self.assertIn("已自动全量回滚", str(ctx2.exception))
            self.assertEqual((target / "config" / "hif" / "strategy_v2.json").read_bytes(), orig_strat)
            self.assertEqual((target / "config" / "instances" / "hif.json").read_bytes(), orig_inst)
            self.assertEqual((target / "config" / "hif" / ".legacy_v1_archived.json").read_bytes(), orig_marker)
            self.assertFalse((target / "appsettings.json").exists())

    def test_legacy_archive_marker_removed_only_after_real_strategy_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "target"
            _build_minimal_interface(target)
            marker_path = target / "config" / "hif" / ".legacy_v1_archived.json"
            marker_bytes = _write_json(marker_path, {"archive_rel_dir": "backup/legacy_v1_old"})

            src_zip = base / "maa-settings-marker.zip"
            _build_legacy_zip(src_zip)

            # 1) --dry-run 不删除归档标记
            dry_rep = cli.convert_runtime(src_zip, target_root=target, dry_run=True, skip_process_check=True)
            self.assertIn("config/hif/.legacy_v1_archived.json", dry_rep["planned_removals"])
            self.assertEqual(dry_rep["removed_files"], [])
            self.assertEqual(marker_path.read_bytes(), marker_bytes)

            # 2) 无策略变更（仅透传 appsettings.json）不删除归档标记
            no_strat_dir = base / "no_strat_runtime"
            (no_strat_dir / "config").mkdir(parents=True)
            _write_json(no_strat_dir / "appsettings.json", {"OnlyAppSettings": True})
            no_strat_rep = cli.convert_runtime(no_strat_dir, target_root=target, skip_process_check=True)
            self.assertEqual(no_strat_rep["removed_files"], [])
            self.assertEqual(marker_path.read_bytes(), marker_bytes)

            # 3) 真实成功落盘 strategy_v2.json 后才备份并删除
            real_rep = cli.convert_runtime(src_zip, target_root=target, skip_process_check=True)
            self.assertIn("config/hif/.legacy_v1_archived.json", real_rep["removed_files"])
            self.assertFalse(marker_path.exists())
            backup_marker = Path(real_rep["backup_dir"]) / "config" / "hif" / ".legacy_v1_archived.json"
            self.assertEqual(backup_marker.read_bytes(), marker_bytes)

    def test_process_check_blocks_active_and_elevated_frontend_and_skip_allows(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "maa-settings-proc.zip"
            target = base / "target"
            _build_minimal_interface(target)
            _build_legacy_zip(src_zip)
            before_snap = _snapshot_tree(target)

            # 1) 常规存活前台进程阻断
            active_result = {
                "checked": True,
                "running": [
                    {
                        "pid": 4321,
                        "name": "MaaGakumasu.exe",
                        "executable_path": str(target / "MaaGakumasu.exe"),
                    },
                ],
                "warning": None,
            }
            with mock.patch.object(cli, "check_target_processes", return_value=active_result):
                code, _out, err = _run_cli([str(src_zip), "--target", str(target), "--yes"])
            self.assertEqual(code, 1)
            self.assertIn("MaaGakumasu.exe(PID=4321)", err)
            self.assertEqual(_snapshot_tree(target), before_snap)

            # 2) 管理员提权空路径前台进程保守阻断
            elevated_result = {
                "checked": True,
                "running": [
                    {
                        "pid": 9876,
                        "name": "MFAAvalonia.exe",
                        "executable_path": "",
                    },
                ],
                "warning": None,
            }
            with mock.patch.object(cli, "check_target_processes", return_value=elevated_result):
                with self.assertRaises(RuntimeError) as ctx:
                    cli.convert_runtime(src_zip, target_root=target, skip_process_check=False)
            self.assertIn("MFAAvalonia.exe(PID=9876)", str(ctx.exception))
            self.assertEqual(_snapshot_tree(target), before_snap)

            # 3) 校验 check_target_processes 本身对 PowerShell 返回 ExecutablePath=null 的解析
            fake_proc = subprocess.CompletedProcess(
                args=["powershell.exe"],
                returncode=0,
                stdout='{"ProcessId": 9876, "Name": "MFAAvalonia.exe", "ExecutablePath": null}',
                stderr="",
            )
            with mock.patch.object(cli.os, "name", "nt"), mock.patch.object(cli.subprocess, "run", return_value=fake_proc):
                parsed = cli.check_target_processes(target)
            self.assertTrue(parsed["checked"])
            self.assertEqual(parsed["running"], [{"pid": 9876, "name": "MFAAvalonia.exe", "executable_path": ""}])

            # 4) --skip-process-check 放行写入
            with mock.patch.object(cli, "check_target_processes", return_value=elevated_result) as mocked_check:
                code_ok, _out_ok, err_ok = _run_cli([
                    str(src_zip),
                    "--target",
                    str(target),
                    "--yes",
                    "--skip-process-check",
                ])
            self.assertEqual(code_ok, 0, msg=err_ok)
            mocked_check.assert_not_called()
            self.assertTrue((target / "config" / "hif" / "strategy_v2.json").is_file())


class TestInteractiveWizard(unittest.TestCase):
    """覆盖交互式向导（backup/ 自动发现、完整/仅策略二选一、Y/n 取消与确认、分享职业选择）。"""

    def test_wizard_backup_discovery_scope_choice_cancel_and_confirm(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "runtime_v2"
            _build_minimal_interface(target)

            orig_inst = _write_json(target / "config" / "instances" / "hif.json", _build_cleaned_v2_instance())
            orig_app = _write_json(target / "appsettings.json", {"Origin": "target"})

            # 布置 2 个 backup/ 候选：旧 archive 目录 + 更新的 ZIP（按 mtime 降序排第 1）
            old_archive = target / "backup" / "legacy_v1_20261228_080000"
            _write_json(old_archive / "cards_priority.json", _build_legacy_cards_priority())
            newer_zip = target / "backup" / "maa-settings-20261229.zip"
            _build_legacy_zip(newer_zip, enable_debug=False)
            os.utime(old_archive, (1700000000, 1700000000))
            os.utime(newer_zip, (1800000000, 1800000000))

            before_snap = _snapshot_tree(target)

            # 1) 选候选 [1] ZIP -> 选 [2] 仅迁移策略 -> 输入 n 取消 -> 零落盘
            answers_cancel = iter(["1", "2", "n"])
            code_c, out_c, err_c = _run_cli(
                ["--target", str(target), "--skip-process-check"],
                input_fn=lambda _prompt: next(answers_cancel),
            )
            self.assertEqual(code_c, 0, msg=err_c)
            self.assertIn("maa-settings-20261229.zip", out_c)
            self.assertIn("legacy_v1_20261228_080000", out_c)
            self.assertIn("仅迁移 HIF 策略", out_c)
            self.assertIn("已取消写入", out_c)
            self.assertEqual(_snapshot_tree(target), before_snap)

            # 2) 选候选 [1] ZIP -> 选 [2] 仅迁移策略 -> 输入 y 确认 -> 仅写 strategy_v2.json
            answers_strat = iter(["1", "2", "y"])
            code_s, out_s, err_s = _run_cli(
                ["--target", str(target), "--skip-process-check"],
                input_fn=lambda _prompt: next(answers_strat),
            )
            self.assertEqual(code_s, 0, msg=err_s)
            self.assertIn("转换已完成", out_s)
            strategy = json.loads((target / "config" / "hif" / "strategy_v2.json").read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_strategy_v2(strategy, catalog=CATALOG), [])
            _assert_all_16_schedule_fields_migrated(self, strategy["professions"]["集中"]["schedule"])
            self.assertEqual((target / "config" / "instances" / "hif.json").read_bytes(), orig_inst)
            self.assertEqual((target / "appsettings.json").read_bytes(), orig_app)

            # 3) 选候选 [1] ZIP -> 选 [1] 完整迁移 -> 回车默认 Y 确认 -> 同步更新实例与 appsettings.json
            answers_full = iter(["1", "1", ""])
            code_f, _out_f, err_f = _run_cli(
                ["--target", str(target), "--skip-process-check"],
                input_fn=lambda _prompt: next(answers_full),
            )
            self.assertEqual(code_f, 0, msg=err_f)
            self.assertEqual(
                json.loads((target / "appsettings.json").read_text(encoding="utf-8"))["CustomSetting"],
                "from-zip",
            )
            updated_inst = json.loads((target / "config" / "instances" / "hif.json").read_text(encoding="utf-8"))
            self.assertEqual(updated_inst["InstanceName"], "旧版一键培育")

    def test_wizard_legacy_share_interactive_profession_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "target"
            target.mkdir()
            share_file = base / "share_old.json"
            _write_json(share_file, _build_legacy_share_payload())

            # 职业菜单 [3] 对应 "好印象"，随后输入 y 确认落盘
            answers = iter(["3", "y"])
            code, out, err = _run_cli(
                [str(share_file), "--target", str(target), "--skip-process-check"],
                input_fn=lambda _prompt: next(answers),
            )
            self.assertEqual(code, 0, msg=err)
            self.assertIn("请选择要转换的目标职业", out)
            out_path = share_file.with_name("share_old.v2_share.json")
            self.assertTrue(out_path.is_file())
            pkg = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession="好印象", catalog=CATALOG), [])


@unittest.skipUnless(sys.platform == "win32", "Windows .bat 包装脚本仅在 win32 平台实测")
class TestWindowsBatWrapper(unittest.TestCase):
    """实测 Windows 批处理包装脚本对中文/空格路径、--no-pause 及非零退出码的处理。"""

    @staticmethod
    def _run_bat_without_closing_stdin(args: list[str], *, timeout: int = 30) -> tuple[int, str, str]:
        """保持 stdin 打开（绝不触发 EOF），验证 --no-pause 确实不会卡在 pause。"""
        with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
            proc = subprocess.Popen(
                ["cmd", "/c", str(BAT_PATH), *args],
                cwd=str(ROOT),
                stdin=subprocess.PIPE,
                stdout=out_f,
                stderr=err_f,
            )
            try:
                code = proc.wait(timeout=timeout)
            finally:
                if proc.stdin is not None:
                    proc.stdin.close()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            out_f.seek(0)
            err_f.seek(0)
            stdout_text = out_f.read().decode("utf-8", errors="replace")
            stderr_text = err_f.read().decode("utf-8", errors="replace")
            return code, stdout_text, stderr_text

    def test_bat_chinese_and_spaces_path_dry_run_no_pause_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_zip = base / "旧版 配置 备份" / "maa-settings-中文 空格.zip"
            src_dir = base / "旧版 目录 备份" / "legacy_v1_20261229"
            target = base / "新版 运行包 目录"
            _build_minimal_interface(target)
            _build_legacy_zip(src_zip)
            _write_json(src_dir / "cards_priority.json", _build_legacy_cards_priority())
            before_snap = _snapshot_tree(target)

            for label, src_path in (("zip_path", src_zip), ("dir_path", src_dir)):
                with self.subTest(source=label):
                    code, out, err = self._run_bat_without_closing_stdin([
                        str(src_path),
                        "--target",
                        str(target),
                        "--dry-run",
                        "--no-pause",
                        "--skip-process-check",
                    ])

                    self.assertEqual(code, 0, msg=f"stdout={out}\nstderr={err}")
                    self.assertIn("HIF 旧版配置迁移报告", out)
                    self.assertIn("预演模式", out)
                    self.assertEqual(_snapshot_tree(target), before_snap)

    def test_bat_invalid_source_returns_nonzero_without_hanging_on_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            missing_src = base / "不存在 的 路径" / "missing_legacy.zip"
            target = base / "target"
            target.mkdir()

            code, out, err = self._run_bat_without_closing_stdin([
                "--no-pause",
                str(missing_src),
                "--target",
                str(target),
                "--yes",
                "--skip-process-check",
            ])

            self.assertNotEqual(code, 0, msg=f"stdout={out}\nstderr={err}")
            self.assertIn("转换失败", err)
            self.assertIn("不存在", err)

    def test_bat_unquoted_parenthesis_path_without_spaces_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 模拟 Windows 资源管理器拖放含括号且无空格路径（不自动加引号）
            src_zip = base / "legacy(1)" / "maa-settings(2).zip"
            target = base / "runtime(3)"
            self.assertNotIn(" ", str(src_zip))
            _build_minimal_interface(target)
            _build_legacy_zip(src_zip)
            before_snap = _snapshot_tree(target)

            code, out, err = self._run_bat_without_closing_stdin([
                str(src_zip),
                "--target",
                str(target),
                "--dry-run",
                "--no-pause",
                "--skip-process-check",
            ])

            self.assertEqual(code, 0, msg=f"stdout={out}\nstderr={err}")
            self.assertIn("HIF 旧版配置迁移报告", out)
            self.assertIn("预演模式", out)
            self.assertEqual(_snapshot_tree(target), before_snap)


if __name__ == "__main__":
    unittest.main()
