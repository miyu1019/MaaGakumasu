"""C# <-> Python Schema v2 跨语言契约向量对账、职业视图与出牌决策等价测试（零 maa 依赖，无 dotnet 亦完整可跑）。"""
from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from extensions.hif import followups, hud_vision, strategy_v2

ACTION_DIR = ROOT / "extensions" / "hif" / "agent" / "hif" / "action"
HELPER_DIR = ROOT / "frontend" / "MFAAvalonia" / "Helper"
PANEL_QA_DIR = ROOT / "tools" / "PanelQa"
VECTOR_FORMAT = "hif-cross-lang-vectors-v1"
VECTOR_VERSION = 1


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported in parity test: {name}")
        return None


def _load_standalone_action_modules():
    """不导入 maa，仅加载 common 与 battle_decision 验证纯 Python 视图与决策链路。"""
    utils = types.ModuleType("utils")
    utils.logger = types.SimpleNamespace(
        **{level: (lambda *_a, **_k: None) for level in ("debug", "info", "warning", "error")}
    )
    pkg_name = "hif_action_cross_lang_parity"
    if f"{pkg_name}.common" in sys.modules and f"{pkg_name}.battle_decision" in sys.modules:
        return sys.modules[f"{pkg_name}.common"], sys.modules[f"{pkg_name}.battle_decision"]

    spec = importlib.util.spec_from_file_location(
        pkg_name,
        ACTION_DIR / "__init__.py",
        submodule_search_locations=[str(ACTION_DIR)],
    )
    package = importlib.util.module_from_spec(spec)
    # 仅临时注入 utils/maa 隔离键与缺失时的轻量 numpy 桩，避免 patch.dict 退出时卸载真实 C 扩展。
    overrides: dict[str, object] = {
        "utils": utils,
        pkg_name: package,
        **{key: None for key in list(sys.modules) if key == "maa" or key.startswith("maa.")},
    }
    if "numpy" not in sys.modules:
        overrides["numpy"] = types.ModuleType("numpy")
    if "cv2" not in sys.modules:
        overrides["cv2"] = None
    sentinel = object()
    previous = {key: sys.modules.get(key, sentinel) for key in overrides}
    try:
        for key, val in overrides.items():
            sys.modules[key] = val
        with patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
            common_mod = importlib.import_module(f"{pkg_name}.common")
            decision_mod = importlib.import_module(f"{pkg_name}.battle_decision")
    finally:
        for key, old in previous.items():
            if key == pkg_name:
                continue
            if old is sentinel:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old
    return common_mod, decision_mod


COMMON, DECISION = _load_standalone_action_modules()


class _DecisionProbe(DECISION.BattleDecisionMixin):
    """接入真实 BattleDecisionMixin._load_config / _load_hif_sequences / _decide 的纯逻辑探针。"""

    TIME_OUT = 10

    def __init__(self, profession: str) -> None:
        self.profession = profession
        self._paired_card = None
        self._paired_deadline = None
        self._paired_unusable_count = 0
        self._last_turn_count = 5
        self._active_pointer_state = None
        self._full_power_value = None
        self._extra_turn_read_confirmed = True
        self._pending_extra_turns = 0
        self._hud_snapshot = None
        self._card_played_counts: dict[str, int] = {}
        self._followup_skip_turn = None
        self._followup_skip_deadline = None
        self._sequence_before_failed: set[str] = set()
        self._load_config(profession)
        self._load_hif_sequences()

    def _sequence_waiting_drinks(self, _context) -> bool:
        return False


def _hand_card(key: str | None, idx: int, *, conf: float = 0.95, upgraded: bool | None = None) -> dict:
    card = {"key": key, "box": [idx * 170, 884, 160, 240], "conf": conf}
    if upgraded is not None:
        card["upgraded"] = upgraded
    return card


def _canonical_sha256(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _make_sequence(
    seq_id: str,
    source_cid: int,
    target_cids: list[int],
    wait_turns: int,
    wait_after_success: bool,
    target_policy: str,
    before_drinks: list[int],
    after_drinks: list[int],
    waiting_drinks: list[int],
    per_target_drinks: dict[int, tuple[list[int], list[int]]] | None,
    conditions: list[dict],
    catalog: strategy_v2.StrategyCatalog,
) -> dict:
    """按与 C# HifPlaySequenceConfig.Normalize 完全一致的规则构造规范化出牌编排。"""
    targets_obj: dict[str, dict[str, list[int]]] = {}
    for tid in target_cids:
        b_list, a_list = (per_target_drinks or {}).get(tid, ([], []))
        targets_obj[str(tid)] = {"before": list(b_list), "after": list(a_list)}
    eff_waiting = list(waiting_drinks) if target_cids else []
    steps: list[dict] = [{"kind": "drink", "drink_id": d} for d in before_drinks]
    steps.append({"kind": "card", "card_id": source_cid})
    if target_cids:
        steps.extend({"kind": "drink", "drink_id": d} for d in eff_waiting)
        steps.extend({"kind": "card", "card_id": tid} for tid in target_cids)
    steps.extend({"kind": "drink", "drink_id": d} for d in after_drinks)

    start_name = catalog.card_name(source_cid)
    if target_cids:
        target_label = "/".join(catalog.card_name(t) or f"#{t}" for t in target_cids[:2])
        name = f"{start_name} -> {target_label}"
    else:
        name = start_name
    return {
        "id": seq_id,
        "name": name,
        "source_card_id": source_cid,
        "target_card_ids": list(target_cids),
        "wait_turns": wait_turns,
        "wait_after_success": wait_after_success,
        "target_policy": target_policy,
        "conditions": copy.deepcopy(conditions),
        "steps": steps,
        "drinks": {
            "before": list(before_drinks),
            "after": list(after_drinks),
            "waiting": eff_waiting,
            "targets": targets_obj,
        },
    }


def _build_golden_complex_strategy(catalog: strategy_v2.StrategyCatalog) -> dict:
    """与 CrossLangVectorsQa.BuildComplexStrategySeed 规范化后完全镜像的 6 职业复杂策略。"""
    doc = strategy_v2.blank_strategy_v2()
    profs = doc["professions"]

    profs["好调"] = {
        "schedule": {
            "lesson1_attr": "Vo",
            "lesson1_category": "好调",
            "lesson2_attr": "Da",
            "lesson2_category": "不限",
            "sp_priority": ["Vo", "Da", "Vi"],
            "rest_days": [2, 6],
            "day3_action": "go_out",
            "day6_action": "rest",
            "teacher_event": True,
            "lesson_redraw": True,
            "supply_redraw": False,
            "revert_random_upgrade": True,
            "second_swap_mode": "prefer_first_out",
            "exam1_retry_threshold": 700000,
            "exam2_fail_policy": "retry_then_continue",
            "recall_swap_mode": "first",
            "use_items": {"support_point": True, "note": False},
            "custom_shop": {
                "enabled": True,
                "interval_heal": True,
                "consult_buy_drink": True,
                "custom_end_buy_drink": False,
                "keep_drink_by_priority": True,
                "drink_fallback_buy": False,
                "heal_reserve": 150,
                "drink_reserve": 100,
            },
        },
        "battle": {
            "priority_card_ids": [295, 25, 31, 27],
            "unknown_priority": 10.5,
            "unconfigured_card_policy": "remaining_turns",
            "unconfigured_card_preference": {
                "mode": "remaining_turns",
                "early": "mental",
                "late": "active",
                "remaining_turns_lte": 4,
                "prefer_upgraded": True,
            },
            "no_extra_turn_card_ids": [31],
            "hold_priority_card_ids": [],
            "hold_priority_ordered": True,
            "card_rules": [
                {
                    "card_id": 25,
                    "priority_boost": 4,
                    "priority_override": None,
                    "max_uses_per_battle": 2,
                    "gate": None,
                    "conditions": [
                        {"metric": "buff:good_condition", "op": ">=", "value": 3},
                        {"metric": "attribute", "op": "in", "value": ["vocal", "dance"]},
                    ],
                },
                {
                    "card_id": 27,
                    "priority_boost": 0,
                    "priority_override": None,
                    "max_uses_per_battle": None,
                    "gate": True,
                    "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 5}],
                },
            ],
            "play_sequences": [
                _make_sequence(
                    "seq_kouchou_spotlight",
                    295,
                    [25, 31],
                    2,
                    True,
                    "combo_only",
                    [3],
                    [1],
                    [21],
                    {25: ([12], []), 31: ([], [14])},
                    [{"metric": "remaining_turns", "op": ">=", "value": 3}],
                    catalog,
                )
            ],
        },
        "acquisition": {
            "preferred_card_ids": [295, 25],
            "swap_out_card_ids": [25, 2],
            "swap_out_options": {
                "25": {"prefer_uncustomized": False, "allow_customized": True},
                "2": {"prefer_uncustomized": True, "allow_customized": False},
            },
            "auto_clear_trouble": True,
            "customizations": [
                {
                    "card_id": 25,
                    "options": {"65": 3, "68": 2, "18": 1},
                    "protect_from_swap_out": True,
                }
            ],
        },
        "drinks": {
            "preferred_drink_ids": [21, 12, 3, 14],
            "keep_drink_ids": [21, 12],
            "shop_buy_drink_ids": [21, 3],
            "disabled_drink_ids": [19],
            "drink_limits": {
                "21": {"max": 1},
            },
            "first_battle_policy": {"enabled": True, "max_uses": 2, "unconfigured_max_uses": 1},
            "default_timing": {"mode": "remaining_turn", "turn": 5},
            "battle_rules": [
                {
                    "id": "dr_kouchou_21",
                    "drink_id": 21,
                    "trigger": "hud_condition",
                    "first_battle_enabled": True,
                    "second_battle_enabled": True,
                    "first_battle_max_uses": 1,
                    "conditions": [
                        {"metric": "stamina_pct", "op": "<=", "value": 65.5},
                        {"metric": "buff:good_condition", "op": ">=", "value": 2},
                    ],
                    "retrieve_card_ids": [],
                },
                {
                    "id": "dr_kouchou_12",
                    "drink_id": 12,
                    "trigger": "remaining_turn",
                    "turn": 5,
                    "follow_default": True,
                    "first_battle_enabled": True,
                    "second_battle_enabled": True,
                    "conditions": [],
                    "retrieve_card_ids": [],
                },
            ],
        },
    }

    profs["集中"] = {
        "schedule": {
            "lesson1_attr": "Da",
            "lesson1_category": "集中",
            "lesson2_attr": "Vi",
            "lesson2_category": "集中",
            "sp_priority": ["Da", "Vi", "Vo"],
            "rest_days": [],
            "day3_action": "supply",
            "day6_action": "consult",
            "teacher_event": False,
            "lesson_redraw": False,
            "supply_redraw": True,
            "revert_random_upgrade": True,
            "revert_random_change": True,
            "second_swap_mode": "consult_delete",
            "exam1_retry_threshold": 850000,
            "exam2_fail_policy": "retry",
            "recall_swap_mode": "always",
            "use_items": {"support_point": False, "note": True},
            "custom_shop": {
                "enabled": True,
                "interval_heal": False,
                "consult_buy_drink": True,
                "custom_end_buy_drink": True,
                "keep_drink_by_priority": True,
                "drink_fallback_buy": True,
                "heal_reserve": 80,
                "drink_reserve": 120,
            },
        },
        "battle": {
            "priority_card_ids": [816, 762, 163, 111, 752],
            "unknown_priority": 13.0,
            "unconfigured_card_policy": "default",
            "unconfigured_card_preference": {
                "mode": "none",
                "early": "mental",
                "late": "active",
                "remaining_turns_lte": 3,
                "prefer_upgraded": False,
            },
            "no_extra_turn_card_ids": [762],
            "hold_priority_card_ids": [],
            "hold_priority_ordered": True,
            "card_rules": [
                {
                    "card_id": 762,
                    "priority_boost": 0,
                    "priority_override": 0.5,
                    "max_uses_per_battle": 1,
                    "gate": False,
                    "conditions": [
                        {"metric": "buff:concentration", "op": ">=", "value": 8},
                        {"metric": "multiplier_pct", "op": ">=", "value": 150},
                    ],
                }
            ],
            "play_sequences": [
                _make_sequence(
                    "seq_shuchu_163",
                    163,
                    [762],
                    3,
                    False,
                    "reserve_first",
                    [],
                    [14],
                    [22],
                    {762: ([12], [])},
                    [{"metric": "buff:concentration", "op": ">", "value": 0}],
                    catalog,
                ),
                _make_sequence(
                    "seq_shuchu_111_drink",
                    111,
                    [],
                    0,
                    False,
                    "normal",
                    [4],
                    [],
                    [],
                    None,
                    [],
                    catalog,
                ),
            ],
        },
        "acquisition": {
            "preferred_card_ids": [111, 752],
            "swap_out_card_ids": [667, 111],
            "swap_out_options": {"667": {"prefer_uncustomized": True, "allow_customized": True}},
            "auto_clear_trouble": False,
            "customizations": [
                {
                    "card_id": 111,
                    "options": {"28": 1, "52": 2, "54": 2},
                    "protect_from_swap_out": False,
                }
            ],
        },
        "drinks": {
            "preferred_drink_ids": [22, 12, 14, 4],
            "keep_drink_ids": [22, 12],
            "shop_buy_drink_ids": [22, 14],
            "disabled_drink_ids": [19],
            "drink_limits": {
                "22": {"max": 2, "pre_battle2_max": 1},
            },
            "first_battle_policy": {"enabled": False, "max_uses": 0, "unconfigured_max_uses": 0},
            "default_timing": {"mode": "first_turn"},
            "battle_rules": [
                {
                    "id": "dr_shuchu_22",
                    "drink_id": 22,
                    "trigger": "combo_only",
                    "conditions": [],
                    "retrieve_card_ids": [762, 163],
                },
                {
                    "id": "dr_shuchu_14",
                    "drink_id": 14,
                    "trigger": "remaining_turn",
                    "turn": 6,
                    "first_battle_enabled": False,
                    "second_battle_enabled": False,
                    "conditions": [],
                    "retrieve_card_ids": [],
                },
            ],
        },
    }

    profs["好印象"] = {
        "schedule": {
            "lesson1_attr": "Vi",
            "lesson1_category": "不限",
            "lesson2_attr": "Vo",
            "lesson2_category": "好调",
            "sp_priority": ["Vi", "Vo", "Da"],
            "rest_days": [3],
            "day3_action": "rest",
            "day6_action": "consult",
            "teacher_event": False,
            "lesson_redraw": False,
            "supply_redraw": False,
            "second_swap_mode": "none",
            "exam1_retry_threshold": 0,
            "exam2_fail_policy": "continue",
            "recall_swap_mode": "manual_first",
            "use_items": {"support_point": False, "note": False},
            "custom_shop": {
                "enabled": False,
                "interval_heal": False,
                "consult_buy_drink": False,
                "custom_end_buy_drink": False,
                "keep_drink_by_priority": False,
                "drink_fallback_buy": False,
                "heal_reserve": 0,
                "drink_reserve": 0,
            },
        },
        "battle": {
            "priority_card_ids": [39, 41, 43],
            "unknown_priority": 11.0,
            "unconfigured_card_policy": "mental",
            "unconfigured_card_preference": {
                "mode": "mental",
                "early": "mental",
                "late": "active",
                "remaining_turns_lte": 3,
                "prefer_upgraded": False,
            },
            "no_extra_turn_card_ids": [],
            "hold_priority_card_ids": [],
            "hold_priority_ordered": True,
            "card_rules": [
                {
                    "card_id": 41,
                    "priority_boost": 2.5,
                    "priority_override": None,
                    "max_uses_per_battle": None,
                    "conditions": [
                        {"metric": "buff:good_impression", "op": ">=", "value": 6},
                        {"metric": "genki", "op": ">=", "value": 0},
                    ],
                }
            ],
            "play_sequences": [],
        },
        "acquisition": {
            "preferred_card_ids": [39],
            "swap_out_card_ids": [2],
            "swap_out_options": {},
            "auto_clear_trouble": True,
            "customizations": [
                {
                    "card_id": 39,
                    "options": {"71": 3, "7": 1},
                    "protect_from_swap_out": True,
                }
            ],
        },
        "drinks": {
            "preferred_drink_ids": [23, 16, 5],
            "keep_drink_ids": [23, 16],
            "shop_buy_drink_ids": [23],
            "disabled_drink_ids": [],
            "first_battle_policy": {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1},
            "default_timing": {"mode": "remaining_turn", "turn": 3},
            "battle_rules": [
                {
                    "id": "dr_kouinsho_23",
                    "drink_id": 23,
                    "trigger": "hud_condition",
                    "conditions": [
                        {"metric": "buff:good_impression", "op": ">=", "value": 4},
                        {"metric": "stamina", "op": ">=", "value": 5},
                    ],
                    "retrieve_card_ids": [],
                }
            ],
        },
    }

    profs["元気"] = {
        "schedule": {
            "lesson1_attr": "Vo",
            "lesson1_category": "好调",
            "lesson2_attr": "Da",
            "lesson2_category": "集中",
            "sp_priority": ["Da", "Vo", "Vi"],
            "rest_days": [1],
            "day3_action": "go_out",
            "day6_action": "consult",
            "teacher_event": True,
            "lesson_redraw": False,
            "supply_redraw": False,
            "second_swap_mode": "none",
            "exam1_retry_threshold": 500000,
            "exam2_fail_policy": "retry_then_stop",
            "recall_swap_mode": "manual_every",
            "use_items": {"support_point": True, "note": True},
            "custom_shop": {
                "enabled": True,
                "interval_heal": True,
                "consult_buy_drink": False,
                "custom_end_buy_drink": True,
                "keep_drink_by_priority": False,
                "drink_fallback_buy": False,
                "heal_reserve": 200,
                "drink_reserve": 50,
            },
        },
        "battle": {
            "priority_card_ids": [49, 51, 71],
            "unknown_priority": 12.0,
            "unconfigured_card_policy": "active",
            "unconfigured_card_preference": {
                "mode": "active",
                "early": "mental",
                "late": "active",
                "remaining_turns_lte": 2,
                "prefer_upgraded": True,
            },
            "no_extra_turn_card_ids": [],
            "hold_priority_card_ids": [],
            "hold_priority_ordered": True,
            "card_rules": [
                {
                    "card_id": 71,
                    "priority_boost": -2,
                    "priority_override": None,
                    "max_uses_per_battle": None,
                    "conditions": [
                        {"metric": "buff:enthusiasm", "op": ">=", "value": 5},
                        {"metric": "stamina_max", "op": ">=", "value": 30},
                    ],
                }
            ],
            "play_sequences": [],
        },
        "acquisition": {
            "preferred_card_ids": [71],
            "swap_out_card_ids": [23],
            "swap_out_options": {},
            "auto_clear_trouble": True,
            "customizations": [
                {
                    "card_id": 71,
                    "options": {"59": 2, "4": 1},
                    "protect_from_swap_out": True,
                }
            ],
        },
        "drinks": {
            "preferred_drink_ids": [24, 25, 6],
            "keep_drink_ids": [24],
            "shop_buy_drink_ids": [25],
            "disabled_drink_ids": [2],
            "first_battle_policy": {"enabled": True, "max_uses": 4, "unconfigured_max_uses": 2},
            "default_timing": {"mode": "never"},
            "battle_rules": [
                {
                    "id": "dr_genki_24",
                    "drink_id": 24,
                    "trigger": "first_turn",
                    "conditions": [],
                    "retrieve_card_ids": [],
                }
            ],
        },
    }

    profs["全力"] = {
        "schedule": {
            "lesson1_attr": "Da",
            "lesson1_category": "好调",
            "lesson2_attr": "Vi",
            "lesson2_category": "不限",
            "sp_priority": ["Vo", "Vi", "Da"],
            "rest_days": [6],
            "day3_action": "supply",
            "day6_action": "rest",
            "teacher_event": False,
            "lesson_redraw": True,
            "supply_redraw": True,
            "revert_random_change": True,
            "second_swap_mode": "prefer_first_out",
            "exam1_retry_threshold": 900000,
            "exam2_fail_policy": "stop",
            "recall_swap_mode": "skip",
            "use_items": {"support_point": False, "note": False},
            "custom_shop": {
                "enabled": True,
                "interval_heal": False,
                "consult_buy_drink": True,
                "custom_end_buy_drink": False,
                "keep_drink_by_priority": True,
                "drink_fallback_buy": False,
                "heal_reserve": 120,
                "drink_reserve": 180,
            },
        },
        "battle": {
            "priority_card_ids": [780, 878, 754, 441, 381, 547],
            "unknown_priority": 8.0,
            "unconfigured_card_policy": "default",
            "unconfigured_card_preference": {
                "mode": "none",
                "early": "mental",
                "late": "active",
                "remaining_turns_lte": 3,
                "prefer_upgraded": False,
            },
            "no_extra_turn_card_ids": [780],
            "hold_priority_card_ids": [547, 381],
            "hold_priority_ordered": True,
            "card_rules": [
                {
                    "card_id": 381,
                    "priority_boost": 3,
                    "priority_override": None,
                    "max_uses_per_battle": None,
                    "conditions": [
                        {"metric": "pointer_state", "op": "==", "value": "full_power"},
                        {"metric": "full_power", "op": ">=", "value": 8},
                        {"metric": "extra_turn", "op": "==", "value": 0},
                    ],
                }
            ],
            "play_sequences": [
                _make_sequence(
                    "seq_zenryoku_441",
                    441,
                    [780, 878],
                    2,
                    False,
                    "reserve_first",
                    [27],
                    [],
                    [28],
                    {780: ([], []), 878: ([7], [])},
                    [{"metric": "pointer_state", "op": "in", "value": ["strong", "preserve"]}],
                    catalog,
                )
            ],
        },
        "acquisition": {
            "preferred_card_ids": [547, 381],
            "swap_out_card_ids": [2],
            "swap_out_options": {},
            "auto_clear_trouble": True,
            "customizations": [
                {
                    "card_id": 547,
                    "options": {"73": 3, "43": 1},
                    "protect_from_swap_out": True,
                },
                {
                    "card_id": 381,
                    "options": {"65": 2, "77": 1},
                    "protect_from_swap_out": False,
                },
            ],
        },
        "drinks": {
            "preferred_drink_ids": [28, 27, 26, 7],
            "keep_drink_ids": [28, 27],
            "shop_buy_drink_ids": [28, 26],
            "disabled_drink_ids": [8],
            "drink_limits": {
                "28": {"pre_battle2_max": 0},
            },
            "first_battle_policy": {"enabled": True, "max_uses": 3, "unconfigured_max_uses": -1},
            "default_timing": {"mode": "remaining_turn", "turn": 4},
            "battle_rules": [
                {
                    "id": "dr_zenryoku_28",
                    "drink_id": 28,
                    "trigger": "hud_condition",
                    "first_battle_enabled": False,
                    "second_battle_enabled": True,
                    "first_battle_max_uses": 1,
                    "conditions": [
                        {"metric": "pointer_state", "op": "==", "value": "full_power"},
                        {"metric": "remaining_turns", "op": "<=", "value": 3},
                    ],
                    "retrieve_card_ids": [],
                }
            ],
        },
    }

    profs["強気"] = {
        "schedule": {
            "lesson1_attr": "Vi",
            "lesson1_category": "集中",
            "lesson2_attr": "Vo",
            "lesson2_category": "不限",
            "sp_priority": ["Vi", "Da", "Vo"],
            "rest_days": [6],
            "day3_action": "go_out",
            "day6_action": "rest",
            "teacher_event": False,
            "lesson_redraw": False,
            "supply_redraw": False,
            "second_swap_mode": "none",
            "exam1_retry_threshold": 0,
            "exam2_fail_policy": "stop",
            "recall_swap_mode": "skip",
            "use_items": {"support_point": False, "note": False},
            "custom_shop": {
                "enabled": True,
                "interval_heal": False,
                "consult_buy_drink": False,
                "custom_end_buy_drink": False,
                "keep_drink_by_priority": False,
                "drink_fallback_buy": False,
                "heal_reserve": 60,
                "drink_reserve": 90,
            },
        },
        "battle": {
            "priority_card_ids": [383, 385, 381],
            "priority_values": {"383": 0.5, "385": 2.5, "381": 12},
            "unknown_priority": 9.5,
            "unconfigured_card_policy": "default",
            "unconfigured_card_preference": {
                "mode": "none",
                "early": "mental",
                "late": "active",
                "remaining_turns_lte": 3,
                "prefer_upgraded": False,
            },
            "no_extra_turn_card_ids": [],
            "hold_priority_card_ids": [385, 383],
            "hold_priority_ordered": False,
            "card_rules": [
                {
                    "card_id": 383,
                    "priority_boost": 0,
                    "priority_override": 0,
                    "max_uses_per_battle": None,
                    "conditions": [
                        {"metric": "pointer_state", "op": "!=", "value": "preserve"},
                        {"metric": "buff:enthusiastic", "op": ">=", "value": 2},
                        {"metric": "buff:great_condition", "op": ">=", "value": 1},
                    ],
                }
            ],
            "play_sequences": [],
        },
        "acquisition": {
            "preferred_card_ids": [383],
            "swap_out_card_ids": [2],
            "swap_out_options": {},
            "auto_clear_trouble": True,
            "customizations": [
                {
                    "card_id": 383,
                    "options": {"29": 1, "65": 2, "78": 3},
                    "protect_from_swap_out": True,
                }
            ],
        },
        "drinks": {
            "preferred_drink_ids": [26, 28, 7, 17],
            "keep_drink_ids": [26, 28],
            "shop_buy_drink_ids": [26],
            "disabled_drink_ids": [19],
            "first_battle_policy": {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1},
            "default_timing": {"mode": "remaining_turn", "turn": 5},
            "battle_rules": [
                {
                    "id": "dr_tsuyoki_17",
                    "drink_id": 17,
                    "trigger": "remaining_turn",
                    "turn": 5,
                    "conditions": [{"metric": "attribute", "op": "not_in", "value": ["visual"]}],
                    "retrieve_card_ids": [383, 385],
                }
            ],
        },
    }

    return doc


def _build_golden_vector_bundle() -> dict:
    """构造与 CrossLangVectorsQa.cs 逐项对齐的黄金跨语言向量包（不依赖 dotnet）。"""
    catalog = strategy_v2.load_catalog()
    default_doc = json.loads((ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json").read_text(encoding="utf-8"))
    complex_doc = _build_golden_complex_strategy(catalog)

    share_roundtrips = []
    full_specs = [
        ("kouchou_full_go_out", "好调", "第3/6天=外出/休息", "，持有上限 1 种", "，随机撤回=强化"),
        ("genki_full_go_out_consult", "元気", "第3/6天=外出/相谈", "", ""),
        ("kouinsho_full_all_modules", "好印象", "第3/6天=休息/相谈", "", ""),
        ("zenryoku_full_all_modules", "全力", "第3/6天=支给/休息", "，持有上限 1 种", "，随机撤回=换卡"),
        ("tsuyoki_full_all_modules", "強気", "第3/6天=外出/休息", "", ""),
    ]
    for case_id, prof, sched_token, drinks_token, revert_token in full_specs:
        pkg = strategy_v2.export_share_package(complex_doc, prof, modules=strategy_v2.ALL_SHARE_MODULES, catalog=catalog)
        imported = strategy_v2.import_share_package(
            strategy_v2.blank_strategy_v2(), pkg, target_profession=prof, catalog=catalog
        )
        share_roundtrips.append({
            "case_id": case_id,
            "profession": prof,
            "modules": list(strategy_v2.ALL_SHARE_MODULES),
            "package": pkg,
            "module_summaries": {"schedule": f"{sched_token}{revert_token}", "drinks": drinks_token},
            "imported_profession": imported["professions"][prof],
            "roundtrip_equal": True,
        })

    min_pkg = strategy_v2.export_share_package(complex_doc, "集中", modules=strategy_v2.REQUIRED_SHARE_MODULES, catalog=catalog)
    dest = strategy_v2.blank_strategy_v2()
    dest["professions"]["集中"]["schedule"]["day3_action"] = "go_out"
    dest["professions"]["集中"]["schedule"]["rest_days"] = [6]
    dest["professions"]["集中"]["acquisition"]["preferred_card_ids"] = [295]
    dest["professions"]["集中"]["drinks"]["preferred_drink_ids"] = [3]
    merged_min = strategy_v2.import_share_package(
        dest, min_pkg, target_profession="集中", modules=strategy_v2.REQUIRED_SHARE_MODULES, catalog=catalog
    )
    share_roundtrips.append({
        "case_id": "shuchu_required_only_isolation",
        "profession": "集中",
        "modules": list(strategy_v2.REQUIRED_SHARE_MODULES),
        "package": min_pkg,
        "module_summaries": {},
        "imported_profession": merged_min["professions"]["集中"],
        "preserved_schedule_day3_action": "go_out",
        "preserved_acquisition_preferred_card_ids": [295],
        "preserved_drinks_preferred_drink_ids": [3],
        "roundtrip_equal": True,
    })

    normalization_cases = [
        {
            "case_id": "sync_rest_days_go_out",
            "kind": "schedule_rest_days",
            "input": {"day3_action": "go_out", "day6_action": "rest", "rest_days": [2, 3, 6]},
            "normalized": {"day3_action": "go_out", "day6_action": "rest", "rest_days": [2, 6]},
        },
        {
            "case_id": "sync_rest_days_supply_consult",
            "kind": "schedule_rest_days",
            "input": {"day3_action": "supply", "day6_action": "consult", "rest_days": [1, 3, 6]},
            "normalized": {"day3_action": "supply", "day6_action": "consult", "rest_days": [1]},
        },
        {
            "case_id": "sync_rest_days_restore_rest",
            "kind": "schedule_rest_days",
            "input": {"day3_action": "rest", "day6_action": "rest", "rest_days": [2]},
            "normalized": {"day3_action": "rest", "day6_action": "rest", "rest_days": [2, 3, 6]},
        },
        {
            "case_id": "sequence_normalize_bounds_and_self_target",
            "kind": "play_sequence",
            "input": {
                "id": "seq_norm_bounds",
                "source_card_id": 163,
                "target_card_ids": [163, 762, 762],
                "wait_turns": 99,
                "wait_after_success": "invalid",
                "target_policy": "bogus_policy",
            },
            "normalized": _make_sequence(
                "seq_norm_bounds", 163, [762], 3, False, "normal", [3], [], [22], {762: ([12], [])}, [], catalog
            ),
        },
        {
            "case_id": "follow_default_drink_sync",
            "kind": "drinks_follow_default",
            "input": {
                "default_timing": {"mode": "remaining_turn", "turn": 2},
                "battle_rules": [{
                    "id": "dr_follow_12",
                    "drink_id": 12,
                    "trigger": "first_turn",
                    "follow_default": True,
                    "conditions": [],
                    "retrieve_card_ids": [],
                }],
            },
            "normalized": {
                "default_timing": {"mode": "remaining_turn", "turn": 2},
                "battle_rules": [{
                    "id": "dr_follow_12",
                    "drink_id": 12,
                    "trigger": "remaining_turn",
                    "turn": 2,
                    "follow_default": True,
                    "conditions": [],
                    "retrieve_card_ids": [],
                }],
            },
        },
        {
            "case_id": "legacy_smart_policy_normalized_on_share",
            "kind": "smart_policy",
            "input_policy": "smart",
            "normalized_policy": "default",
        },
        {
            "case_id": "drink_limits_normalize_prune_null_and_empty",
            "kind": "drink_limits",
            "input": {
                "drink_limits": {
                    "22": {"max": 2, "pre_battle2_max": None},
                    "28": {"max": None, "pre_battle2_max": 0},
                    "21": {"max": None, "pre_battle2_max": None},
                    "12": {},
                }
            },
            "normalized": {
                "drink_limits": {
                    "22": {"max": 2},
                    "28": {"pre_battle2_max": 0},
                }
            },
        },
        {
            "case_id": "drink_limits_normalize_omit_when_empty",
            "kind": "drink_limits",
            "input": {
                "drink_limits": {
                    "21": {"max": None},
                    "12": {},
                }
            },
            "normalized": {},
        },
        {
            "case_id": "schedule_optional_flags_omit_false_keep_true",
            "kind": "schedule_optional_flags",
            "input": {
                "day3_action": "rest",
                "day6_action": "rest",
                "rest_days": [3, 6],
                "revert_random_upgrade": True,
                "revert_random_change": False,
            },
            "normalized": {
                "day3_action": "rest",
                "day6_action": "rest",
                "rest_days": [3, 6],
                "revert_random_upgrade": True,
            },
        },
        {
            "case_id": "priority_values_normalize_prune_and_materialize",
            "kind": "priority_values",
            "input": {
                "priority_card_ids": [816, 762, 163],
                "priority_values": {"762": 2.5, "163": 5.0, "111": 99},
            },
            "normalized": {
                "priority_card_ids": [816, 762, 163],
                "priority_values": {"816": 0, "762": 2.5, "163": 5},
            },
        },
        {
            "case_id": "priority_values_normalize_omit_when_sequential",
            "kind": "priority_values",
            "input": {
                "priority_card_ids": [816, 762, 163],
                "priority_values": {"816": 0, "762": 1.0, "163": 2, "111": 99},
            },
            "normalized": {
                "priority_card_ids": [816, 762, 163],
            },
        },
        {
            "case_id": "priority_values_sort_stable_and_normalize",
            "kind": "priority_values_sort",
            "input": {
                "priority_card_ids": [816, 762, 163, 111],
                "priority_values": {"816": 15.0, "762": 2, "163": 2.0, "111": 0.5, "752": 8},
            },
            "normalized": {
                "priority_card_ids": [111, 762, 163, 816],
                "priority_values": {"111": 0.5, "762": 2, "163": 2, "816": 15},
            },
        },
        {
            "case_id": "priority_values_sort_omit_when_sorted_sequential",
            "kind": "priority_values_sort",
            "input": {
                "priority_card_ids": [816, 762, 163],
                "priority_values": {"816": 2, "762": 0.0, "163": 1, "111": 5},
            },
            "normalized": {
                "priority_card_ids": [762, 163, 816],
            },
        },
    ]

    invalid_cases = []

    def add_strat_invalid(case_id: str, keyword: str, mutator) -> None:
        payload = strategy_v2.blank_strategy_v2()
        mutator(payload)
        invalid_cases.append({
            "case_id": case_id,
            "target": "strategy_v2",
            "expected_profession": None,
            "expected_error_keyword": keyword,
            "payload": payload,
        })

    def add_hud_invalid(case_id: str, keyword: str, cond: dict) -> None:
        invalid_cases.append({
            "case_id": case_id,
            "target": "hud_condition",
            "expected_profession": None,
            "expected_error_keyword": keyword,
            "payload": cond,
        })

    base_share = strategy_v2.export_share_package(complex_doc, "好调", modules=strategy_v2.ALL_SHARE_MODULES, catalog=catalog)

    def add_share_invalid(case_id: str, expected_prof: str | None, keyword: str, mutator) -> None:
        payload = copy.deepcopy(base_share)
        mutator(payload)
        invalid_cases.append({
            "case_id": case_id,
            "target": "share_package",
            "expected_profession": expected_prof,
            "expected_error_keyword": keyword,
            "payload": payload,
        })

    add_strat_invalid("invalid_schema_version", "schema_version", lambda d: d.__setitem__("schema_version", 1))
    add_strat_invalid(
        "unknown_profession", "未知职业",
        lambda d: d["professions"].__setitem__("未知职业", strategy_v2.blank_profession_strategy()),
    )
    add_strat_invalid("missing_profession", "缺少必需职业", lambda d: d["professions"].pop("強気"))
    add_strat_invalid(
        "invalid_day3_action_string", "day3_action",
        lambda d: d["professions"]["集中"]["schedule"].__setitem__("day3_action", "invalid_out"),
    )
    add_strat_invalid(
        "invalid_day3_action_bool", "day3_action",
        lambda d: d["professions"]["集中"]["schedule"].__setitem__("day3_action", True),
    )
    add_strat_invalid(
        "invalid_revert_random_upgrade_int", "revert_random_upgrade",
        lambda d: d["professions"]["集中"]["schedule"].__setitem__("revert_random_upgrade", 1),
    )
    add_strat_invalid(
        "invalid_revert_random_upgrade_null", "revert_random_upgrade",
        lambda d: d["professions"]["集中"]["schedule"].__setitem__("revert_random_upgrade", None),
    )
    add_strat_invalid(
        "invalid_revert_random_change_string", "revert_random_change",
        lambda d: d["professions"]["集中"]["schedule"].__setitem__("revert_random_change", "false"),
    )
    add_strat_invalid(
        "invalid_revert_random_change_zero", "revert_random_change",
        lambda d: d["professions"]["集中"]["schedule"].__setitem__("revert_random_change", 0),
    )
    add_strat_invalid(
        "negative_heal_reserve", "heal_reserve",
        lambda d: d["professions"]["集中"]["schedule"]["custom_shop"].__setitem__("heal_reserve", -1),
    )
    add_strat_invalid(
        "negative_drink_reserve", "drink_reserve",
        lambda d: d["professions"]["集中"]["schedule"]["custom_shop"].__setitem__("drink_reserve", -10),
    )
    add_strat_invalid(
        "fractional_heal_reserve", "heal_reserve",
        lambda d: d["professions"]["集中"]["schedule"]["custom_shop"].__setitem__("heal_reserve", 50.5),
    )
    add_strat_invalid(
        "unknown_card_id_priority", "999999",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_card_ids", [999999]),
    )
    add_strat_invalid(
        "unknown_card_id_customization", "999999",
        lambda d: d["professions"]["好调"]["acquisition"].__setitem__(
            "customizations", [{"card_id": 999999, "options": {}, "protect_from_swap_out": True}]
        ),
    )
    add_strat_invalid(
        "string_card_id_priority", "card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_card_ids", ["脚光+"]),
    )
    add_strat_invalid(
        "duplicate_card_id_priority", "重复",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_card_ids", [816, 816]),
    )
    add_strat_invalid(
        "unknown_drink_id", "drink_id",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("preferred_drink_ids", [999]),
    )
    add_strat_invalid(
        "custom_option_over_max", "上限",
        lambda d: d["professions"]["好调"]["acquisition"].__setitem__(
            "customizations", [{"card_id": 25, "options": {"65": 4}, "protect_from_swap_out": True}]
        ),
    )
    add_strat_invalid(
        "custom_option_unknown_id", "不存在定制项目",
        lambda d: d["professions"]["好调"]["acquisition"].__setitem__(
            "customizations", [{"card_id": 25, "options": {"9999": 1}, "protect_from_swap_out": True}]
        ),
    )
    add_strat_invalid(
        "sequence_cycle", "循环",
        lambda d: d["professions"]["集中"]["battle"].__setitem__(
            "play_sequences",
            [
                {"id": "s1", "source_card_id": 163, "target_card_ids": [762], "wait_turns": 2},
                {"id": "s2", "source_card_id": 762, "target_card_ids": [163], "wait_turns": 2},
            ],
        ),
    )
    add_strat_invalid(
        "sequence_wait_turns_out_of_range", "wait_turns",
        lambda d: d["professions"]["集中"]["battle"].__setitem__(
            "play_sequences", [{"id": "s1", "source_card_id": 163, "target_card_ids": [762], "wait_turns": 7}]
        ),
    )
    add_strat_invalid(
        "sequence_empty_no_drinks", "空的出牌编排",
        lambda d: d["professions"]["集中"]["battle"].__setitem__(
            "play_sequences",
            [{
                "id": "s1",
                "source_card_id": 163,
                "target_card_ids": [],
                "drinks": {"before": [], "after": [], "waiting": [], "targets": {}},
            }],
        ),
    )
    add_strat_invalid(
        "sequence_waiting_without_targets", "等待用饮",
        lambda d: d["professions"]["集中"]["battle"].__setitem__(
            "play_sequences",
            [{
                "id": "s1",
                "source_card_id": 163,
                "target_card_ids": [],
                "drinks": {"before": [], "after": [], "waiting": [22], "targets": {}},
            }],
        ),
    )
    add_strat_invalid(
        "drink_first_battle_max_uses_over_max", "max_uses",
        lambda d: d["professions"]["集中"]["drinks"]["first_battle_policy"].__setitem__("max_uses", 5),
    )
    add_strat_invalid(
        "drink_first_battle_max_uses_below_min", "max_uses",
        lambda d: d["professions"]["集中"]["drinks"]["first_battle_policy"].__setitem__("max_uses", -2),
    )
    add_strat_invalid(
        "drink_hud_condition_empty", "hud_condition",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__(
            "battle_rules", [{"id": "dr_empty", "drink_id": 22, "trigger": "hud_condition", "conditions": []}]
        ),
    )
    add_strat_invalid(
        "drink_limits_not_object", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", []),
    )
    add_strat_invalid(
        "drink_limits_null", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", None),
    )
    add_strat_invalid(
        "drink_limits_entry_not_object", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": 2}),
    )
    add_strat_invalid(
        "drink_limits_unknown_drink_id", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"999": {"max": 1}}),
    )
    add_strat_invalid(
        "drink_limits_non_canonical_key", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"022": {"max": 1}}),
    )
    add_strat_invalid(
        "drink_limits_non_canonical_key_plus", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"+22": {"max": 1}}),
    )
    add_strat_invalid(
        "drink_limits_non_canonical_key_alpha", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"abc": {"max": 1}}),
    )
    add_strat_invalid(
        "drink_limits_non_canonical_key_zero", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"0": {"max": 1}}),
    )
    add_strat_invalid(
        "drink_limits_unknown_field", "drink_limits",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"foo": 1}}),
    )
    add_strat_invalid(
        "drink_limits_max_below_min", "max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"max": 0}}),
    )
    add_strat_invalid(
        "drink_limits_max_over_max", "max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"max": 5}}),
    )
    add_strat_invalid(
        "drink_limits_max_bool", "max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"max": True}}),
    )
    add_strat_invalid(
        "drink_limits_max_float", "max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"max": 2.5}}),
    )
    add_strat_invalid(
        "drink_limits_pre_battle2_max_below_min", "pre_battle2_max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"pre_battle2_max": -1}}),
    )
    add_strat_invalid(
        "drink_limits_pre_battle2_max_over_max", "pre_battle2_max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"pre_battle2_max": 5}}),
    )
    add_strat_invalid(
        "drink_limits_pre_battle2_max_bool", "pre_battle2_max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"pre_battle2_max": False}}),
    )
    add_strat_invalid(
        "drink_limits_pre_battle2_max_float", "pre_battle2_max",
        lambda d: d["professions"]["集中"]["drinks"].__setitem__("drink_limits", {"22": {"pre_battle2_max": 1.5}}),
    )
    add_strat_invalid(
        "priority_values_not_object", "必须是对象",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", []),
    )
    add_strat_invalid(
        "priority_values_null", "必须是对象",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", None),
    )
    add_strat_invalid(
        "priority_values_key_leading_zero", "键必须是整数 card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"0816": 1}),
    )
    add_strat_invalid(
        "priority_values_key_plus", "键必须是整数 card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"+816": 1}),
    )
    add_strat_invalid(
        "priority_values_key_space", "键必须是整数 card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {" 816": 1}),
    )
    add_strat_invalid(
        "priority_values_key_negative", "键必须是整数 card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"-1": 1}),
    )
    add_strat_invalid(
        "priority_values_key_zero", "键必须是整数 card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"0": 1}),
    )
    add_strat_invalid(
        "priority_values_key_alpha", "键必须是整数 card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"abc": 1}),
    )
    add_strat_invalid(
        "priority_values_unknown_card_id", "无效 card_id",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"999999": 1}),
    )
    add_strat_invalid(
        "priority_values_val_negative", "必须是非负数字",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"816": -0.5}),
    )
    add_strat_invalid(
        "priority_values_val_bool", "必须是非负数字",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"816": True}),
    )
    add_strat_invalid(
        "priority_values_val_null", "必须是非负数字",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"816": None}),
    )
    add_strat_invalid(
        "priority_values_val_string", "必须是非负数字",
        lambda d: d["professions"]["集中"]["battle"].__setitem__("priority_values", {"816": "2"}),
    )

    add_hud_invalid("failsafe_left_buff_eq_zero", "Fail-Safe", {"metric": "buff:concentration", "op": "==", "value": 0})
    add_hud_invalid("failsafe_left_buff_neq_zero", "Fail-Safe", {"metric": "buff:enthusiasm", "op": "!=", "value": 0})
    add_hud_invalid("failsafe_left_buff_lte_zero", "Fail-Safe", {"metric": "buff:good_condition", "op": "<=", "value": 0})
    add_hud_invalid("failsafe_left_buff_lt_one", "Fail-Safe", {"metric": "buff:great_condition", "op": "<", "value": 1})
    add_hud_invalid("failsafe_left_buff_gte_zero", "无正向检出保护", {"metric": "buff:good_impression", "op": ">=", "value": 0})
    add_hud_invalid("stamina_pct_over_100", "stamina_pct", {"metric": "stamina_pct", "op": "<=", "value": 105})

    add_share_invalid("share_missing_required_module", "好调", "必选模块", lambda p: p.__setitem__("modules", ["battle"]))
    add_share_invalid(
        "share_invalid_day3_action", "好调", "day3_action",
        lambda p: p["data"]["schedule"].__setitem__("day3_action", "invalid_action"),
    )
    add_share_invalid(
        "share_invalid_revert_random_upgrade", "好调", "revert_random_upgrade",
        lambda p: p["data"]["schedule"].__setitem__("revert_random_upgrade", "true"),
    )
    add_share_invalid(
        "share_invalid_drink_limits", "好调", "max",
        lambda p: p["data"]["drinks"].__setitem__("drink_limits", {"22": {"max": 0}}),
    )
    add_share_invalid(
        "share_invalid_priority_values", "好调", "必须是非负数字",
        lambda p: p["data"]["battle"].__setitem__("priority_values", {"295": -1}),
    )
    add_share_invalid("share_profession_mismatch", "集中", "好调", lambda _p: None)

    return {
        "vector_format": VECTOR_FORMAT,
        "vector_version": VECTOR_VERSION,
        "contract": {
            "schema_version": strategy_v2.SCHEMA_VERSION,
            "professions": list(strategy_v2.PROFESSIONS),
            "legacy_v1_filenames": list(strategy_v2.LEGACY_V1_FILENAMES),
            "share_format": strategy_v2.SHARE_FORMAT,
            "share_version": strategy_v2.SHARE_VERSION,
            "share_required_modules": list(strategy_v2.REQUIRED_SHARE_MODULES),
            "share_optional_modules": list(strategy_v2.OPTIONAL_SHARE_MODULES),
            "share_all_modules": list(strategy_v2.ALL_SHARE_MODULES),
            "play_sequence_policies": list(followups.POLICIES),
            "fixed_numeric_metrics": sorted(strategy_v2.FIXED_NUMERIC_METRICS),
            "fixed_enum_metrics": {k: sorted(v) for k, v in sorted(strategy_v2.FIXED_ENUM_METRICS.items())},
            "known_buff_metrics": sorted(strategy_v2.KNOWN_BUFF_METRICS),
            "numeric_ops": sorted(strategy_v2.NUMERIC_OPS),
            "enum_ops": sorted(strategy_v2.ENUM_OPS),
            "valid_attrs": sorted(strategy_v2.VALID_ATTRS),
            "valid_categories": sorted(strategy_v2.VALID_CATEGORIES),
            "valid_day3_actions": sorted(strategy_v2.VALID_DAY3_ACTIONS),
            "valid_day6_actions": sorted(strategy_v2.VALID_DAY6_ACTIONS),
            "valid_second_swap_modes": sorted(strategy_v2.VALID_SECOND_SWAP_MODES),
            "valid_exam2_fail_policies": sorted(strategy_v2.VALID_EXAM2_FAIL_POLICIES),
            "valid_recall_swap_modes": sorted(strategy_v2.VALID_RECALL_SWAP_MODES),
            "valid_unconfigured_policies": sorted(strategy_v2.VALID_UNCONFIGURED_POLICIES),
            "valid_drink_triggers": sorted(strategy_v2.VALID_DRINK_TRIGGERS),
            "valid_target_policies": sorted(strategy_v2.VALID_TARGET_POLICIES),
            "catalog_counts": {
                "cards": len(catalog.card_ids),
                "drinks": len(catalog.drink_ids),
                "customizable_cards": len(catalog.custom_options_by_card_id),
            },
        },
        "blank_strategy_v2": strategy_v2.blank_strategy_v2(),
        "default_strategy": {
            "document": default_doc,
            "roundtrip_idempotent": True,
            "sha256": _canonical_sha256(default_doc),
        },
        "complex_strategy": {
            "document": complex_doc,
            "roundtrip_idempotent": True,
            "sha256": _canonical_sha256(complex_doc),
            "pruned_empty_sequence_source_id": 599,
        },
        "share_roundtrips": share_roundtrips,
        "normalization_cases": normalization_cases,
        "invalid_cases": invalid_cases,
    }


def _extract_cs_string_literals(text: str) -> list[str]:
    return re.findall(r'"((?:\\.|[^"\\])*)"', text)


def _extract_cs_set(source: str, field_name: str) -> set[str]:
    pattern = (
        rf"public\s+static\s+readonly\s+IReadOnlySet<string>\s+{re.escape(field_name)}"
        r"\s*=\s*new\s+HashSet<string>\([^)]*\)\s*\{([^}]*)\};"
    )
    match = re.search(pattern, source, re.S)
    if not match:
        raise AssertionError(f"Missing C# IReadOnlySet<string> {field_name}")
    return set(_extract_cs_string_literals(match.group(1)))


def _extract_cs_array(source: str, field_name: str) -> list[str]:
    pattern = rf"public\s+static\s+readonly\s+string\[\]\s+{re.escape(field_name)}\s*=\s*\[([^\]]*)\];"
    match = re.search(pattern, source, re.S)
    if not match:
        raise AssertionError(f"Missing C# string[] {field_name}")
    return _extract_cs_string_literals(match.group(1))


class _VectorParityMixin:
    """复用的双端向量包全量验证器：对黄金向量与真实 C# 导出向量跑同一套断言。"""

    def _assert_contract_and_blank_parity(self, bundle: dict, label: str) -> None:
        self.assertEqual(bundle["vector_format"], VECTOR_FORMAT, label)
        self.assertEqual(bundle["vector_version"], VECTOR_VERSION, label)
        c = bundle["contract"]
        self.assertEqual(c["schema_version"], strategy_v2.SCHEMA_VERSION, label)
        self.assertEqual(tuple(c["professions"]), strategy_v2.PROFESSIONS, label)
        self.assertEqual(tuple(c["legacy_v1_filenames"]), strategy_v2.LEGACY_V1_FILENAMES, label)
        self.assertEqual(c["share_format"], strategy_v2.SHARE_FORMAT, label)
        self.assertEqual(c["share_version"], strategy_v2.SHARE_VERSION, label)
        self.assertEqual(tuple(c["share_required_modules"]), strategy_v2.REQUIRED_SHARE_MODULES, label)
        self.assertEqual(tuple(c["share_optional_modules"]), strategy_v2.OPTIONAL_SHARE_MODULES, label)
        self.assertEqual(tuple(c["share_all_modules"]), strategy_v2.ALL_SHARE_MODULES, label)
        self.assertEqual(tuple(c["play_sequence_policies"]), followups.POLICIES, label)
        self.assertEqual(set(c["fixed_numeric_metrics"]), strategy_v2.FIXED_NUMERIC_METRICS, label)
        self.assertEqual(set(c["fixed_numeric_metrics"]), hud_vision.NUMERIC_GAUGE_METRICS, label)
        self.assertEqual(
            {k: frozenset(v) for k, v in c["fixed_enum_metrics"].items()},
            strategy_v2.FIXED_ENUM_METRICS,
            label,
        )
        self.assertEqual(
            {k: frozenset(v) for k, v in c["fixed_enum_metrics"].items()},
            hud_vision.ENUM_GAUGE_VALUES,
            label,
        )
        self.assertEqual(set(c["known_buff_metrics"]), strategy_v2.KNOWN_BUFF_METRICS, label)
        self.assertEqual(set(c["known_buff_metrics"]), hud_vision.BUFF_METRICS, label)
        self.assertEqual(set(c["numeric_ops"]), strategy_v2.NUMERIC_OPS, label)
        self.assertEqual(set(c["enum_ops"]), strategy_v2.ENUM_OPS, label)
        self.assertEqual(set(c["valid_attrs"]), strategy_v2.VALID_ATTRS, label)
        self.assertEqual(set(c["valid_categories"]), strategy_v2.VALID_CATEGORIES, label)
        self.assertEqual(set(c["valid_day3_actions"]), strategy_v2.VALID_DAY3_ACTIONS, label)
        self.assertEqual(set(c["valid_day6_actions"]), strategy_v2.VALID_DAY6_ACTIONS, label)
        self.assertEqual(set(c["valid_second_swap_modes"]), strategy_v2.VALID_SECOND_SWAP_MODES, label)
        self.assertEqual(set(c["valid_exam2_fail_policies"]), strategy_v2.VALID_EXAM2_FAIL_POLICIES, label)
        self.assertEqual(set(c["valid_recall_swap_modes"]), strategy_v2.VALID_RECALL_SWAP_MODES, label)
        self.assertEqual(set(c["valid_unconfigured_policies"]), strategy_v2.VALID_UNCONFIGURED_POLICIES, label)
        self.assertEqual(set(c["valid_drink_triggers"]), strategy_v2.VALID_DRINK_TRIGGERS, label)
        self.assertEqual(set(c["valid_target_policies"]), strategy_v2.VALID_TARGET_POLICIES, label)

        cat = strategy_v2.load_catalog()
        self.assertEqual(
            c["catalog_counts"],
            {"cards": len(cat.card_ids), "drinks": len(cat.drink_ids), "customizable_cards": len(cat.custom_options_by_card_id)},
            label,
        )
        self.assertEqual(strategy_v2.validate_strategy_v2(bundle["blank_strategy_v2"], catalog=cat), [], label)
        self.assertEqual(bundle["blank_strategy_v2"], strategy_v2.blank_strategy_v2(), label)

    def _assert_default_strategy_parity(self, bundle: dict, label: str) -> None:
        cat = strategy_v2.load_catalog()
        default_doc = bundle["default_strategy"]["document"]
        self.assertTrue(bundle["default_strategy"]["roundtrip_idempotent"], label)
        self.assertEqual(strategy_v2.validate_strategy_v2(default_doc, catalog=cat), [], label)
        repo_defaults = json.loads((ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json").read_text(encoding="utf-8"))
        self.assertEqual(default_doc, repo_defaults, label)
        self.assertEqual(
            strategy_v2.extract_required_hud_metrics(default_doc),
            {"buff:good_condition", "hand_card_count", "remaining_card_uses"},
            label,
        )

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = Path(tmp) / "strategy_v2.json"
            v2_path.write_text(json.dumps(default_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            with patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)):
                for prof in strategy_v2.PROFESSIONS:
                    via_common = COMMON.load_profession_view(prof)
                    via_core = strategy_v2.project_profession_view(default_doc["professions"][prof], prof, catalog=cat)
                    self.assertEqual(via_common, via_core, f"{label}:{prof}")
                    self.assertIs(via_core["schedule"]["revert_random_upgrade"], False, f"{label}:{prof}")
                    self.assertIs(via_core["schedule"]["revert_random_change"], False, f"{label}:{prof}")

                probe = _DecisionProbe("集中")
                self.assertEqual(probe.priority_index["わたしだけの思い出+"], 0)
                self.assertEqual(probe.priority_index["脚光+"], 1)
                self.assertEqual(probe.priority_index["国民的アイドル+"], 8)
                self.assertIn("国民的アイドル+", probe._sequences)
                self.assertEqual(probe._sequences["国民的アイドル+"]["targets"], ["脚光+"])
                self.assertEqual(probe._sequences["国民的アイドル+"]["drinks"]["waiting"], ["初星黒酢"])

                # 默认 reserve_first：衔接前锁留 脚光+，优先打出 国民的アイドル+ 起始卡
                hand_start = [_hand_card("脚光+", 0), _hand_card("国民的アイドル+", 1)]
                dec1 = probe._decide(None, hand_start)
                self.assertEqual((dec1["type"], dec1["key"], dec1.get("followup_role")), ("play", "国民的アイドル+", "start"))
                probe._followups.committed("国民的アイドル+", "start")

                # 衔接中：候选 脚光+ 优先于高优先级 わたしだけの思い出+
                hand_target = [_hand_card("わたしだけの思い出+", 0), _hand_card("脚光+", 1)]
                dec2 = probe._decide(None, hand_target)
                self.assertEqual(
                    (dec2["type"], dec2["key"], dec2.get("followup_role"), dec2.get("followup_source")),
                    ("play", "脚光+", "target", "国民的アイドル+"),
                )
                probe._followups.committed("脚光+", "target")

                # 衔接完成后释放锁留，按优先级序打出 わたしだけの思い出+
                dec3 = probe._decide(None, hand_target)
                self.assertEqual((dec3["type"], dec3["key"]), ("play", "わたしだけの思い出+"))

    def _assert_complex_six_profession_parity(self, bundle: dict, label: str) -> None:
        cat = strategy_v2.load_catalog()
        complex_doc = bundle["complex_strategy"]["document"]
        self.assertTrue(bundle["complex_strategy"]["roundtrip_idempotent"], label)
        self.assertEqual(strategy_v2.validate_strategy_v2(complex_doc, catalog=cat), [], label)

        with tempfile.TemporaryDirectory() as tmp:
            v2_path = Path(tmp) / "strategy_v2.json"
            v2_path.write_text(json.dumps(complex_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            with patch.object(COMMON, "STRATEGY_V2_CONFIG_PATH", str(v2_path)):
                views: dict[str, dict] = {}
                for prof in strategy_v2.PROFESSIONS:
                    via_common = COMMON.load_profession_view(prof)
                    via_core = strategy_v2.project_profession_view(complex_doc["professions"][prof], prof, catalog=cat)
                    self.assertEqual(via_common, via_core, f"{label}:{prof}")
                    views[prof] = via_common
                    # followups_from_v2 校验每职业的 play_sequences
                    rules, _state = followups.followups_from_v2(complex_doc["professions"][prof]["battle"]["play_sequences"], catalog=cat)
                    self.assertEqual(set(rules), set(via_common["battle"]["followup_rules"]), f"{label}:{prof}:seq")

                # 0. 与 CrossLangVectorsQa.BuildComplexStrategySeed 一致的原始 drink_limits 与随机撤回开关种子经 Python 归一化对账
                raw_seed = copy.deepcopy(complex_doc)
                raw_seed["professions"]["好调"]["drinks"]["drink_limits"] = {
                    "21": {"max": 1, "pre_battle2_max": None},
                    "12": {"max": None},
                }
                raw_seed["professions"]["集中"]["drinks"]["drink_limits"] = {
                    "22": {"max": 2, "pre_battle2_max": 1},
                }
                raw_seed["professions"]["好印象"]["drinks"]["drink_limits"] = {"23": {}}
                raw_seed["professions"]["全力"]["drinks"]["drink_limits"] = {
                    "28": {"pre_battle2_max": 0},
                }
                raw_seed["professions"]["好调"]["schedule"]["revert_random_upgrade"] = True
                raw_seed["professions"]["好调"]["schedule"]["revert_random_change"] = False
                raw_seed["professions"]["集中"]["schedule"]["revert_random_upgrade"] = True
                raw_seed["professions"]["集中"]["schedule"]["revert_random_change"] = True
                raw_seed["professions"]["好印象"]["schedule"]["revert_random_upgrade"] = False
                raw_seed["professions"]["好印象"]["schedule"]["revert_random_change"] = False
                raw_seed["professions"]["全力"]["schedule"]["revert_random_change"] = True
                raw_seed["professions"]["好印象"]["battle"]["priority_values"] = {
                    "39": 0,
                    "41": 1.0,
                    "43": 2,
                    "295": 7,
                }
                raw_seed["professions"]["強気"]["battle"]["priority_card_ids"] = [381, 383, 385]
                raw_seed["professions"]["強気"]["battle"]["priority_values"] = {
                    "381": 12.0,
                    "383": 0.5,
                    "385": 2.5,
                    "295": 99,
                }
                raw_seed_snapshot = copy.deepcopy(raw_seed)
                self.assertEqual(strategy_v2.validate_strategy_v2(raw_seed, catalog=cat), [], f"{label}:raw_seed")
                raw_v2_path = Path(tmp) / "raw_seed_strategy_v2.json"
                saved_from_raw = strategy_v2.save_strategy_v2(tmp, raw_seed, path=raw_v2_path, catalog=cat)
                reloaded_from_raw = json.loads(raw_v2_path.read_text(encoding="utf-8"))
                self.assertEqual(saved_from_raw, complex_doc, f"{label}:raw_seed_save")
                self.assertEqual(reloaded_from_raw, complex_doc, f"{label}:raw_seed_reload")
                self.assertEqual(
                    _canonical_sha256(saved_from_raw), bundle["complex_strategy"]["sha256"], f"{label}:raw_seed_sha256"
                )
                self.assertEqual(raw_seed, raw_seed_snapshot, f"{label}:raw_seed_save_mutated")
                # 验证 complex_doc 本身已严格归一化（仅保留 True、省略 False）
                self.assertIs(complex_doc["professions"]["好调"]["schedule"].get("revert_random_upgrade"), True)
                self.assertNotIn("revert_random_change", complex_doc["professions"]["好调"]["schedule"])
                self.assertIs(complex_doc["professions"]["集中"]["schedule"].get("revert_random_upgrade"), True)
                self.assertIs(complex_doc["professions"]["集中"]["schedule"].get("revert_random_change"), True)
                self.assertNotIn("revert_random_upgrade", complex_doc["professions"]["全力"]["schedule"])
                self.assertIs(complex_doc["professions"]["全力"]["schedule"].get("revert_random_change"), True)
                for omit_prof in ("好印象", "元気", "強気"):
                    for flag_key in strategy_v2.SCHEDULE_OPTIONAL_BOOL_FLAGS:
                        self.assertNotIn(
                            flag_key,
                            complex_doc["professions"][omit_prof]["schedule"],
                            f"{label}:{omit_prof}:{flag_key}",
                        )
                raw_saved_bytes = raw_v2_path.read_bytes()
                bad_empty = copy.deepcopy(complex_doc)
                bad_empty["professions"]["集中"]["drinks"]["drink_limits"] = {"999": {}}
                with self.assertRaisesRegex(ValueError, "drink_limits"):
                    strategy_v2.save_strategy_v2(tmp, bad_empty, path=raw_v2_path, catalog=cat)
                self.assertEqual(raw_v2_path.read_bytes(), raw_saved_bytes, f"{label}:rejected_save_mutated_disk")
                bad_revert = copy.deepcopy(complex_doc)
                bad_revert["professions"]["集中"]["schedule"]["revert_random_upgrade"] = None
                with self.assertRaisesRegex(ValueError, "revert_random_upgrade"):
                    strategy_v2.save_strategy_v2(tmp, bad_revert, path=raw_v2_path, catalog=cat)
                self.assertEqual(raw_v2_path.read_bytes(), raw_saved_bytes, f"{label}:rejected_revert_save_mutated_disk")
                bad_prio = copy.deepcopy(complex_doc)
                bad_prio["professions"]["集中"]["battle"]["priority_values"] = {"999999": 1}
                with self.assertRaisesRegex(ValueError, "无效 card_id"):
                    strategy_v2.save_strategy_v2(tmp, bad_prio, path=raw_v2_path, catalog=cat)
                self.assertEqual(raw_v2_path.read_bytes(), raw_saved_bytes, f"{label}:rejected_prio_save_mutated_disk")
                for prof in ("好调", "集中", "好印象", "全力"):
                    raw_pkg = strategy_v2.export_share_package(
                        raw_seed, prof, modules=strategy_v2.ALL_SHARE_MODULES, catalog=cat
                    )
                    norm_pkg = strategy_v2.export_share_package(
                        complex_doc, prof, modules=strategy_v2.ALL_SHARE_MODULES, catalog=cat
                    )
                    self.assertEqual(raw_pkg, norm_pkg, f"{label}:{prof}:raw_seed_share")
                self.assertEqual(raw_seed, raw_seed_snapshot, f"{label}:raw_seed_export_mutated")
                raw_import_pkg = copy.deepcopy(
                    strategy_v2.export_share_package(
                        complex_doc, "好调", modules=strategy_v2.ALL_SHARE_MODULES, catalog=cat
                    )
                )
                raw_import_pkg["data"]["schedule"]["revert_random_change"] = False
                raw_import_snapshot = copy.deepcopy(raw_import_pkg)
                imported_raw_kouchou = strategy_v2.import_share_package(
                    strategy_v2.blank_strategy_v2(),
                    raw_import_pkg,
                    target_profession="好调",
                    modules=strategy_v2.ALL_SHARE_MODULES,
                    catalog=cat,
                )
                self.assertIs(
                    imported_raw_kouchou["professions"]["好调"]["schedule"].get("revert_random_upgrade"),
                    True,
                    f"{label}:raw_import_keep_true",
                )
                self.assertNotIn(
                    "revert_random_change",
                    imported_raw_kouchou["professions"]["好调"]["schedule"],
                    f"{label}:raw_import_omit_false",
                )
                self.assertEqual(raw_import_pkg, raw_import_snapshot, f"{label}:raw_import_mutated_pkg")

                # 1. 好调视图与决策验证
                vk = views["好调"]
                self.assertEqual(vk["drinks"]["drink_limits_by_id"], {21: {"max": 1}}, f"{label}:kouchou_limits")
                self.assertEqual(
                    vk["drinks"]["drink_limits_by_name"], {"初星ブーストエナジー": {"max": 1}}, f"{label}:kouchou_limits_name"
                )
                self.assertEqual(strategy_v2.resolve_drink_owned_limit(vk, 21), 1)
                self.assertEqual(strategy_v2.resolve_drink_owned_limit(vk, 21, is_pre_battle2=True), 1)
                self.assertEqual(vk["schedule"]["day3_action"], "go_out")
                self.assertEqual(vk["schedule"]["rest_days"], [2, 6])
                self.assertIs(vk["schedule"]["revert_random_upgrade"], True)
                self.assertIs(vk["schedule"]["revert_random_change"], False)
                self.assertEqual(vk["schedule"]["custom_shop"]["heal_reserve"], 150)
                self.assertEqual(vk["schedule"]["custom_shop"]["drink_reserve"], 100)
                self.assertEqual(vk["acquisition"]["swap_out_options"]["軽い足取り"], (False, False))
                self.assertEqual(vk["acquisition"]["customizations"][0]["option_targets"], {65: 3, 68: 2, 18: 1})
                dr12 = next(r for r in vk["drinks"]["battle_rules"] if r["id"] == "dr_kouchou_12")
                self.assertEqual((dr12["trigger"], dr12["turn"]), ("remaining_turn", 5))
                seq_k = vk["battle"]["followup_rules"]["スポットライト+"]
                self.assertEqual(seq_k["targets"], ["軽い足取り+", "ファンサ+"])
                self.assertEqual((seq_k["wait_turns"], seq_k["wait_after_success"], seq_k["target_policy"]), (2, True, "combo_only"))
                self.assertEqual(seq_k["drinks"]["before"], ["ビタミンドリンク"])
                self.assertEqual(seq_k["drinks"]["after"], ["初星水"])
                self.assertEqual(seq_k["drinks"]["waiting"], ["初星ブーストエナジー"])
                self.assertEqual(seq_k["drinks"]["targets"]["軽い足取り+"]["before"], ["ブーストエキス"])
                self.assertEqual(seq_k["drinks"]["targets"]["ファンサ+"]["after"], ["センブリソーダ"])
                self.assertEqual(vk["required_hud_metrics"], {"buff:good_condition", "attribute", "remaining_turns", "stamina_pct"})

                probe_k = _DecisionProbe("好调")
                probe_k._last_turn_count = 5
                probe_k._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=5)
                # remaining_turns=5：combo_only 锁住 軽い足取り+，gate=True 放行 愛嬌+
                dec_k1 = probe_k._decide(None, [_hand_card("軽い足取り+", 0), _hand_card("愛嬌+", 1)])
                self.assertEqual((dec_k1["type"], dec_k1["key"]), ("play", "愛嬌+"))
                # remaining_turns=6：愛嬌+ 被 gate=True(<=5) 阻断，軽い足取り+ 被 combo_only 锁留 -> 空过
                probe_k._last_turn_count = 6
                probe_k._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=6)
                dec_k2 = probe_k._decide(None, [_hand_card("軽い足取り+", 0), _hand_card("愛嬌+", 1)])
                self.assertEqual(dec_k2["type"], "skip")
                # remaining_turns=2：编排条件(>=3)不满足，combo_only 解除；buff:good_condition>=3 & vocal 触发 boost=4 逆转 0 vs 1
                probe_k._last_turn_count = 2
                probe_k._hud_snapshot = hud_vision.BattleHudSnapshot(
                    remaining_turns=2, attribute="vocal", buffs={"good_condition": 3}
                )
                dec_k3 = probe_k._decide(None, [_hand_card("スポットライト+", 0), _hand_card("軽い足取り+", 1)])
                self.assertEqual((dec_k3["type"], dec_k3["key"]), ("play", "軽い足取り+"))
                # Fail-Safe：缺少 buff:good_condition（未检出）时不触发 boost，スポットライト+ 胜出
                probe_k._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=2, attribute="vocal", buffs={})
                dec_k4 = probe_k._decide(None, [_hand_card("スポットライト+", 0), _hand_card("軽い足取り+", 1)])
                self.assertEqual((dec_k4["type"], dec_k4["key"]), ("play", "スポットライト+"))
                # no_extra_turn_card_ids=[31]：存在额外回合时禁用 ファンサ+
                probe_k._pending_extra_turns = 1
                dec_k5 = probe_k._decide(None, [_hand_card("ファンサ+", 0), _hand_card("愛嬌+", 1)])
                self.assertEqual((dec_k5["type"], dec_k5["key"]), ("play", "愛嬌+"))
                probe_k._pending_extra_turns = 0
                # unconfigured_card_policy="remaining_turns"(lte=4, early=mental, late=active, prefer_upgraded=True)
                unconf_hand = [
                    _hand_card("精神統一+", 0, upgraded=True),
                    _hand_card("準備運動+", 1, upgraded=True),
                ]
                probe_k._last_turn_count = 6
                probe_k._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=6)
                self.assertEqual(probe_k._decide(None, unconf_hand)["key"], "精神統一+")
                probe_k._last_turn_count = 3
                probe_k._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=3)
                self.assertEqual(probe_k._decide(None, unconf_hand)["key"], "準備運動+")

                # 2. 集中视图与决策验证
                vs = views["集中"]
                self.assertEqual(
                    vs["drinks"]["drink_limits_by_id"], {22: {"max": 2, "pre_battle2_max": 1}}, f"{label}:shuchu_limits"
                )
                self.assertEqual(strategy_v2.resolve_drink_owned_limit(vs, 22), 2)
                self.assertEqual(strategy_v2.resolve_drink_owned_limit(vs, 22, is_pre_battle2=True), 1)
                self.assertEqual(
                    (vs["schedule"]["day3_action"], vs["schedule"]["day6_action"], vs["schedule"]["rest_days"]),
                    ("supply", "consult", []),
                )
                self.assertIs(vs["schedule"]["revert_random_upgrade"], True)
                self.assertIs(vs["schedule"]["revert_random_change"], True)
                self.assertEqual(vs["battle"]["unconfigured_card_policy"], "default")
                self.assertEqual(vs["drinks"]["disabled_drink_ids"], [19, 14])
                self.assertEqual(vs["drinks"]["disabled_drink_names"], ["初星スペシャル青汁", "センブリソーダ"])
                self.assertNotIn("静かな意志", vs["acquisition"]["swap_out_options"])
                self.assertFalse(vs["acquisition"]["customizations"][0]["protect_from_swap_out"])
                dr22 = next(r for r in vs["drinks"]["battle_rules"] if r["id"] == "dr_shuchu_22")
                self.assertEqual(dr22["retrieve_card_names"], ["脚光+", "国民的アイドル+"])
                self.assertIn("国民的アイドル+", vs["battle"]["followup_rules"])
                self.assertIn("静かな意志+", vs["battle"]["followup_rules"])
                self.assertEqual(vs["battle"]["followup_rules"]["静かな意志+"]["drinks"]["before"], ["アイスコーヒー"])
                self.assertNotIn("天賦の才+", vs["battle"]["followup_rules"])

                probe_s = _DecisionProbe("集中")
                probe_s._followups.successful.add("国民的アイドル+")
                probe_s._hud_snapshot = hud_vision.BattleHudSnapshot(
                    remaining_turns=4, multiplier_pct=180, buffs={"concentration": 10}
                )
                # priority_override=0.5 使 脚光+ 优先于 国民的アイドル+(2)，且仍次于 わたしだけの思い出+(0)
                self.assertEqual(probe_s._decide(None, [_hand_card("国民的アイドル+", 0), _hand_card("脚光+", 1)])["key"], "脚光+")
                self.assertEqual(probe_s._decide(None, [_hand_card("わたしだけの思い出+", 0), _hand_card("脚光+", 1)])["key"], "わたしだけの思い出+")
                # max_uses_per_battle=1 命中上限后禁选 脚光+
                probe_s._card_played_counts["脚光+"] = 1
                self.assertEqual(probe_s._decide(None, [_hand_card("脚光+", 0), _hand_card("精神統一+", 1)])["key"], "精神統一+")

                # 3. 好印象视图与决策验证
                vi = views["好印象"]
                self.assertEqual(vi["drinks"]["drink_limits_by_id"], {}, f"{label}:kouinsho_limits")
                self.assertEqual(
                    (vi["schedule"]["day3_action"], vi["schedule"]["day6_action"], vi["schedule"]["rest_days"]),
                    ("rest", "consult", [3]),
                )
                self.assertIs(vi["schedule"]["revert_random_upgrade"], False)
                self.assertIs(vi["schedule"]["revert_random_change"], False)
                self.assertEqual(vi["battle"]["unconfigured_card_policy"], "mental")
                self.assertEqual(vi["required_hud_metrics"], {"buff:good_impression", "genki", "stamina"})
                probe_i = _DecisionProbe("好印象")
                probe_i._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=4, genki=0, buffs={"good_impression": 6})
                self.assertEqual(
                    probe_i._decide(None, [_hand_card("今日もおはよう+", 0), _hand_card("ゆるふわおしゃべり+", 1)])["key"],
                    "ゆるふわおしゃべり+",
                )
                probe_i._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=4, genki=0, buffs={})
                self.assertEqual(
                    probe_i._decide(None, [_hand_card("今日もおはよう+", 0), _hand_card("ゆるふわおしゃべり+", 1)])["key"],
                    "今日もおはよう+",
                )

                # 4. 元気视图与决策验证
                vg = views["元気"]
                self.assertEqual(vg["drinks"]["drink_limits_by_id"], {}, f"{label}:genki_limits")
                self.assertEqual(
                    (vg["schedule"]["day3_action"], vg["schedule"]["day6_action"], vg["schedule"]["rest_days"]),
                    ("go_out", "consult", [1]),
                )
                self.assertIs(vg["schedule"]["revert_random_upgrade"], False)
                self.assertIs(vg["schedule"]["revert_random_change"], False)
                self.assertEqual(vg["acquisition"]["swap_out_card_names"], ["眠気"])
                self.assertEqual(vg["battle"]["unconfigured_card_policy"], "active")
                self.assertEqual(vg["required_hud_metrics"], {"buff:enthusiasm", "stamina_max"})
                probe_g = _DecisionProbe("元気")
                probe_g._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=4, stamina_max=35, buffs={"enthusiasm": 5})
                # 负向 boost=-2 使 前途洋々+ 从 2 降权至 4，依然劣于 ファーストステップ+(1)
                _, eff_g, _ = probe_g._full_power_priority(_hand_card("前途洋々+", 0), 4)
                self.assertEqual(eff_g, 4)

                # 5. 全力视图与决策验证
                vz = views["全力"]
                self.assertEqual(vz["drinks"]["drink_limits_by_id"], {28: {"pre_battle2_max": 0}}, f"{label}:zenryoku_limits")
                self.assertIsNone(strategy_v2.resolve_drink_owned_limit(vz, 28))
                self.assertEqual(strategy_v2.resolve_drink_owned_limit(vz, 28, is_pre_battle2=True), 0)
                self.assertEqual(
                    (vz["schedule"]["day3_action"], vz["schedule"]["day6_action"], vz["schedule"]["rest_days"]),
                    ("supply", "rest", [6]),
                )
                self.assertIs(vz["schedule"]["revert_random_upgrade"], False)
                self.assertIs(vz["schedule"]["revert_random_change"], True)
                self.assertEqual(vz["battle"]["unknown_priority"], 8.0)
                self.assertEqual(vz["battle"]["hold_priority_names"], ["セッティング+", "ジャストアピール+"])
                self.assertTrue(vz["battle"]["hold_priority_ordered"])
                self.assertEqual(vz["required_hud_metrics"], {"pointer_state", "full_power", "extra_turn", "remaining_turns"})

                probe_z = _DecisionProbe("全力")
                self.assertEqual(probe_z.hold_priority_keys, ["セッティング+", "ジャストアピール+"])
                self.assertTrue(probe_z.hold_priority_ordered)
                # pointer_state="full_power" + full_power=8 + extra_turn=0：ジャストアピール+(4-3=1) 优于 本領発揮+(2)
                probe_z._active_pointer_state = "全力"
                probe_z._full_power_value = 8
                probe_z._hud_snapshot = hud_vision.BattleHudSnapshot(
                    remaining_turns=4, pointer_state="full_power", full_power=8, extra_turn=0
                )
                self.assertEqual(
                    probe_z._decide(None, [_hand_card("本領発揮+", 0), _hand_card("ジャストアピール+", 1)])["key"],
                    "ジャストアピール+",
                )
                # pointer_state="strong" 满足 seq_zenryoku_441 条件 -> 锁留 羽ばたけ！+ 并打出 アイドルになります+
                probe_z._active_pointer_state = "強気"
                probe_z._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=4, pointer_state="strong")
                dec_z_seq = probe_z._decide(None, [_hand_card("羽ばたけ！+", 0), _hand_card("アイドルになります+", 1)])
                self.assertEqual((dec_z_seq["type"], dec_z_seq["key"], dec_z_seq.get("followup_role")), ("play", "アイドルになります+", "start"))
                # pointer_state="full_power" 不满足 seq 条件 -> 不锁留，直接打出 羽ばたけ！+(0)
                probe_z._active_pointer_state = "全力"
                probe_z._hud_snapshot = hud_vision.BattleHudSnapshot(remaining_turns=4, pointer_state="full_power")
                dec_z_free = probe_z._decide(None, [_hand_card("羽ばたけ！+", 0), _hand_card("アイドルになります+", 1)])
                self.assertEqual((dec_z_free["type"], dec_z_free["key"]), ("play", "羽ばたけ！+"))

                # 6. 強気视图与决策验证（含自定义 priority_values：0.5 / 2.5 / 12 > unknown_priority=9.5）
                vt = views["強気"]
                self.assertEqual(vt["drinks"]["drink_limits_by_id"], {}, f"{label}:tsuyoki_limits")
                self.assertEqual(
                    complex_doc["professions"]["強気"]["battle"].get("priority_values"),
                    {"383": 0.5, "385": 2.5, "381": 12},
                    f"{label}:tsuyoki_priority_values",
                )
                self.assertEqual(
                    [e["priority"] for e in vt["battle"]["priority_entries"]],
                    [0.5, 2.5, 12],
                    f"{label}:tsuyoki_priority_entries",
                )
                self.assertEqual(
                    (vt["schedule"]["day3_action"], vt["schedule"]["day6_action"], vt["schedule"]["rest_days"]),
                    ("go_out", "rest", [6]),
                )
                self.assertIs(vt["schedule"]["revert_random_upgrade"], False)
                self.assertIs(vt["schedule"]["revert_random_change"], False)
                self.assertEqual(vt["battle"]["hold_priority_names"], ["一歩+", "スターライト+"])
                self.assertFalse(vt["battle"]["hold_priority_ordered"])
                self.assertEqual(vt["drinks"]["battle_rules"][0]["retrieve_card_names"], ["スターライト+", "一歩+"])
                self.assertEqual(vt["required_hud_metrics"], {"pointer_state", "buff:enthusiastic", "buff:great_condition", "attribute"})
                probe_t = _DecisionProbe("強気")
                self.assertEqual(probe_t.hold_priority_keys, ["一歩+", "スターライト+"])
                self.assertFalse(probe_t.hold_priority_ordered)
                # priority_values["381"]=12 > unknown_priority=9.5 -> 未配置卡 精神統一+ 先于 ジャストアピール+ 出牌
                self.assertEqual(
                    probe_t._decide(None, [_hand_card("ジャストアピール+", 0), _hand_card("精神統一+", 1)])["key"],
                    "精神統一+",
                )
                # priority_values["385"]=2.5 < unknown_priority=9.5 -> 一歩+ 先于未配置卡出牌
                self.assertEqual(
                    probe_t._decide(None, [_hand_card("精神統一+", 0), _hand_card("一歩+", 1)])["key"],
                    "一歩+",
                )
                probe_t._active_pointer_state = "強気"
                probe_t._hud_snapshot = hud_vision.BattleHudSnapshot(
                    remaining_turns=4, pointer_state="strong", buffs={"enthusiastic": 2, "great_condition": 1}
                )
                _, eff_t, _ = probe_t._full_power_priority(_hand_card("スターライト+", 0), 4)
                self.assertEqual(eff_t, 0)

    def _assert_share_normalization_and_invalid_parity(self, bundle: dict, label: str) -> None:
        cat = strategy_v2.load_catalog()
        complex_doc = bundle["complex_strategy"]["document"]

        # 分享包导出/校验/导入逐项对账
        seen_share_ids = set()
        for item in bundle["share_roundtrips"]:
            cid = item["case_id"]
            seen_share_ids.add(cid)
            prof = item["profession"]
            mods = item["modules"]
            pkg = item["package"]
            self.assertTrue(item["roundtrip_equal"], f"{label}:{cid}")
            self.assertEqual(strategy_v2.validate_share_package(pkg, expected_profession=prof, catalog=cat), [], f"{label}:{cid}")
            py_exported = strategy_v2.export_share_package(complex_doc, prof, modules=mods, catalog=cat)
            self.assertEqual(py_exported, pkg, f"{label}:{cid}:export_mismatch")

            if cid == "shuchu_required_only_isolation":
                dest = strategy_v2.blank_strategy_v2()
                dest["professions"]["集中"]["schedule"]["day3_action"] = item["preserved_schedule_day3_action"]
                dest["professions"]["集中"]["schedule"]["rest_days"] = [6]
                dest["professions"]["集中"]["acquisition"]["preferred_card_ids"] = list(item["preserved_acquisition_preferred_card_ids"])
                dest["professions"]["集中"]["drinks"]["preferred_drink_ids"] = list(item["preserved_drinks_preferred_drink_ids"])
            else:
                dest = strategy_v2.blank_strategy_v2()
            py_imported = strategy_v2.import_share_package(dest, pkg, target_profession=prof, modules=mods, catalog=cat)
            self.assertEqual(py_imported["professions"][prof], item["imported_profession"], f"{label}:{cid}:import_mismatch")

            if cid == "kouchou_full_go_out":
                self.assertIn("外出", item["module_summaries"]["schedule"], f"{label}:{cid}")
                self.assertTrue(
                    item["module_summaries"]["schedule"].endswith("，随机撤回=强化"),
                    f"{label}:{cid}:schedule_revert",
                )
                self.assertIn("，持有上限 1 种", item["module_summaries"]["drinks"], f"{label}:{cid}")
            elif cid == "genki_full_go_out_consult":
                self.assertIn("外出/相谈", item["module_summaries"]["schedule"], f"{label}:{cid}")
                self.assertNotIn("随机撤回", item["module_summaries"]["schedule"], f"{label}:{cid}")
                self.assertNotIn("持有上限", item["module_summaries"]["drinks"], f"{label}:{cid}")
            elif cid == "kouinsho_full_all_modules":
                self.assertNotIn("随机撤回", item["module_summaries"]["schedule"], f"{label}:{cid}")
                self.assertNotIn("持有上限", item["module_summaries"]["drinks"], f"{label}:{cid}")
            elif cid == "zenryoku_full_all_modules":
                self.assertTrue(
                    item["module_summaries"]["schedule"].endswith("，随机撤回=换卡"),
                    f"{label}:{cid}:schedule_revert",
                )
                self.assertIn("，持有上限 1 种", item["module_summaries"]["drinks"], f"{label}:{cid}")
            elif cid == "tsuyoki_full_all_modules":
                self.assertNotIn("随机撤回", item["module_summaries"]["schedule"], f"{label}:{cid}")
                self.assertNotIn("持有上限", item["module_summaries"]["drinks"], f"{label}:{cid}")
        self.assertGreaterEqual(len(seen_share_ids), 6, label)

        # 规范化用例对账
        self.assertGreaterEqual(len(bundle["normalization_cases"]), 13, label)
        seen_norm_ids = set()
        for item in bundle["normalization_cases"]:
            cid = item["case_id"]
            seen_norm_ids.add(cid)
            kind = item["kind"]
            if kind == "schedule_rest_days":
                sched = copy.deepcopy(item["input"])
                strategy_v2.sync_schedule_rest_days(sched)
                self.assertEqual(sched, item["normalized"], f"{label}:{cid}")
            elif kind == "play_sequence":
                doc = strategy_v2.blank_strategy_v2()
                doc["professions"]["集中"]["battle"]["play_sequences"] = [copy.deepcopy(item["normalized"])]
                self.assertEqual(strategy_v2.validate_strategy_v2(doc, catalog=cat), [], f"{label}:{cid}")
                view = strategy_v2.project_profession_view(doc["professions"]["集中"], "集中", catalog=cat)
                self.assertEqual(view["battle"]["followup_rules"]["国民的アイドル+"]["targets"], ["脚光+"])
            elif kind == "drinks_follow_default":
                prof_cfg = strategy_v2.blank_profession_strategy("集中")
                prof_cfg["drinks"]["default_timing"] = copy.deepcopy(item["input"]["default_timing"])
                prof_cfg["drinks"]["battle_rules"] = copy.deepcopy(item["input"]["battle_rules"])
                view = strategy_v2.project_profession_view(prof_cfg, "集中", catalog=cat)
                rule = view["drinks"]["battle_rules"][0]
                expected_rule = item["normalized"]["battle_rules"][0]
                self.assertEqual(rule["trigger"], expected_rule["trigger"], f"{label}:{cid}")
                self.assertEqual(rule["turn"], expected_rule["turn"], f"{label}:{cid}")
            elif kind == "smart_policy":
                smart_doc = strategy_v2.blank_strategy_v2()
                smart_doc["professions"]["集中"]["battle"]["unconfigured_card_policy"] = item["input_policy"]
                pkg = strategy_v2.export_share_package(smart_doc, "集中", catalog=cat)
                self.assertEqual(pkg["data"]["battle"]["unconfigured_card_policy"], item["normalized_policy"], f"{label}:{cid}")
            elif kind == "drink_limits":
                drinks_in = copy.deepcopy(item["input"])
                strategy_v2.normalize_drink_limits(drinks_in)
                self.assertEqual(drinks_in, item["normalized"], f"{label}:{cid}:normalize")

                doc = strategy_v2.blank_strategy_v2()
                doc["professions"]["集中"]["drinks"]["drink_limits"] = copy.deepcopy(item["input"]["drink_limits"])
                self.assertEqual(strategy_v2.validate_strategy_v2(doc, catalog=cat), [], f"{label}:{cid}:validate")
                with tempfile.TemporaryDirectory() as tmp:
                    saved_path = Path(tmp) / "strategy_v2.json"
                    saved_doc = strategy_v2.save_strategy_v2(tmp, doc, path=saved_path, catalog=cat)
                    reloaded_doc = json.loads(saved_path.read_text(encoding="utf-8"))
                expected_limits = item["normalized"].get("drink_limits")
                for step_label, target_doc in (("save", saved_doc), ("reload", reloaded_doc)):
                    target_drinks = target_doc["professions"]["集中"]["drinks"]
                    if expected_limits is None:
                        self.assertNotIn("drink_limits", target_drinks, f"{label}:{cid}:{step_label}")
                    else:
                        self.assertEqual(target_drinks.get("drink_limits"), expected_limits, f"{label}:{cid}:{step_label}")

                doc_before_export = copy.deepcopy(doc)
                pkg = strategy_v2.export_share_package(doc, "集中", modules=strategy_v2.ALL_SHARE_MODULES, catalog=cat)
                self.assertEqual(doc, doc_before_export, f"{label}:{cid}:export_mutated_source")
                pkg_drinks = pkg["data"]["drinks"]
                if expected_limits is None:
                    self.assertNotIn("drink_limits", pkg_drinks, f"{label}:{cid}:share_export")
                else:
                    self.assertEqual(pkg_drinks.get("drink_limits"), expected_limits, f"{label}:{cid}:share_export")
                imported_doc = strategy_v2.import_share_package(
                    strategy_v2.blank_strategy_v2(),
                    pkg,
                    target_profession="集中",
                    modules=strategy_v2.ALL_SHARE_MODULES,
                    catalog=cat,
                )
                imp_drinks = imported_doc["professions"]["集中"]["drinks"]
                if expected_limits is None:
                    self.assertNotIn("drink_limits", imp_drinks, f"{label}:{cid}:share_import")
                else:
                    self.assertEqual(imp_drinks.get("drink_limits"), expected_limits, f"{label}:{cid}:share_import")
            elif kind == "schedule_optional_flags":
                sched_in = copy.deepcopy(item["input"])
                strategy_v2.normalize_schedule_optional_flags(sched_in)
                self.assertEqual(sched_in, item["normalized"], f"{label}:{cid}:normalize")

                doc = strategy_v2.blank_strategy_v2()
                doc["professions"]["集中"]["schedule"].update(copy.deepcopy(item["input"]))
                self.assertEqual(strategy_v2.validate_strategy_v2(doc, catalog=cat), [], f"{label}:{cid}:validate")
                doc_before_save = copy.deepcopy(doc)
                with tempfile.TemporaryDirectory() as tmp:
                    saved_path = Path(tmp) / "strategy_v2.json"
                    saved_doc = strategy_v2.save_strategy_v2(tmp, doc, path=saved_path, catalog=cat)
                    reloaded_doc = json.loads(saved_path.read_text(encoding="utf-8"))
                self.assertEqual(doc, doc_before_save, f"{label}:{cid}:save_mutated_source")
                for step_label, target_doc in (("save", saved_doc), ("reload", reloaded_doc)):
                    target_sched = target_doc["professions"]["集中"]["schedule"]
                    for flag_key in strategy_v2.SCHEDULE_OPTIONAL_BOOL_FLAGS:
                        if flag_key in item["normalized"]:
                            self.assertIs(
                                target_sched.get(flag_key),
                                item["normalized"][flag_key],
                                f"{label}:{cid}:{step_label}:{flag_key}",
                            )
                        else:
                            self.assertNotIn(flag_key, target_sched, f"{label}:{cid}:{step_label}:{flag_key}")

                doc_before_export = copy.deepcopy(doc)
                pkg = strategy_v2.export_share_package(doc, "集中", modules=strategy_v2.ALL_SHARE_MODULES, catalog=cat)
                self.assertEqual(doc, doc_before_export, f"{label}:{cid}:export_mutated_source")
                pkg_sched = pkg["data"]["schedule"]
                for flag_key in strategy_v2.SCHEDULE_OPTIONAL_BOOL_FLAGS:
                    if flag_key in item["normalized"]:
                        self.assertIs(
                            pkg_sched.get(flag_key),
                            item["normalized"][flag_key],
                            f"{label}:{cid}:share_export:{flag_key}",
                        )
                    else:
                        self.assertNotIn(flag_key, pkg_sched, f"{label}:{cid}:share_export:{flag_key}")

                raw_pkg = copy.deepcopy(pkg)
                for flag_key in strategy_v2.SCHEDULE_OPTIONAL_BOOL_FLAGS:
                    if flag_key in item["input"]:
                        raw_pkg["data"]["schedule"][flag_key] = item["input"][flag_key]
                raw_pkg_before_import = copy.deepcopy(raw_pkg)
                imported_doc = strategy_v2.import_share_package(
                    strategy_v2.blank_strategy_v2(),
                    raw_pkg,
                    target_profession="集中",
                    modules=strategy_v2.ALL_SHARE_MODULES,
                    catalog=cat,
                )
                self.assertEqual(raw_pkg, raw_pkg_before_import, f"{label}:{cid}:import_mutated_pkg")
                imp_sched = imported_doc["professions"]["集中"]["schedule"]
                for flag_key in strategy_v2.SCHEDULE_OPTIONAL_BOOL_FLAGS:
                    if flag_key in item["normalized"]:
                        self.assertIs(
                            imp_sched.get(flag_key),
                            item["normalized"][flag_key],
                            f"{label}:{cid}:share_import:{flag_key}",
                        )
                    else:
                        self.assertNotIn(flag_key, imp_sched, f"{label}:{cid}:share_import:{flag_key}")
            elif kind == "priority_values":
                battle_in = copy.deepcopy(item["input"])
                strategy_v2.normalize_priority_values(battle_in)
                self.assertEqual(battle_in, item["normalized"], f"{label}:{cid}:normalize")

                doc = strategy_v2.blank_strategy_v2()
                doc["professions"]["集中"]["battle"]["priority_card_ids"] = list(item["input"]["priority_card_ids"])
                doc["professions"]["集中"]["battle"]["priority_values"] = copy.deepcopy(item["input"]["priority_values"])
                self.assertEqual(strategy_v2.validate_strategy_v2(doc, catalog=cat), [], f"{label}:{cid}:validate")

                doc_before_export = copy.deepcopy(doc)
                pkg = strategy_v2.export_share_package(doc, "集中", modules=strategy_v2.REQUIRED_SHARE_MODULES, catalog=cat)
                self.assertEqual(doc, doc_before_export, f"{label}:{cid}:export_mutated_source")
                expected_pv = item["normalized"].get("priority_values")
                if expected_pv is None:
                    self.assertNotIn("priority_values", pkg["data"]["battle"], f"{label}:{cid}:share_export")
                else:
                    self.assertEqual(pkg["data"]["battle"].get("priority_values"), expected_pv, f"{label}:{cid}:share_export")

                raw_pkg = copy.deepcopy(pkg)
                raw_pkg["data"]["battle"]["priority_values"] = copy.deepcopy(item["input"]["priority_values"])
                raw_pkg_snapshot = copy.deepcopy(raw_pkg)
                imported_doc = strategy_v2.import_share_package(
                    strategy_v2.blank_strategy_v2(),
                    raw_pkg,
                    target_profession="集中",
                    modules=strategy_v2.REQUIRED_SHARE_MODULES,
                    catalog=cat,
                )
                self.assertEqual(raw_pkg, raw_pkg_snapshot, f"{label}:{cid}:import_mutated_pkg")
                imp_battle = imported_doc["professions"]["集中"]["battle"]
                if expected_pv is None:
                    self.assertNotIn("priority_values", imp_battle, f"{label}:{cid}:share_import")
                else:
                    self.assertEqual(imp_battle.get("priority_values"), expected_pv, f"{label}:{cid}:share_import")
            elif kind == "priority_values_sort":
                battle_in = copy.deepcopy(item["input"])
                strategy_v2.sort_priority_cards_by_values(battle_in)
                self.assertEqual(battle_in, item["normalized"], f"{label}:{cid}:sort")

                doc = strategy_v2.blank_strategy_v2()
                doc["professions"]["集中"]["battle"]["priority_card_ids"] = list(item["input"]["priority_card_ids"])
                doc["professions"]["集中"]["battle"]["priority_values"] = copy.deepcopy(item["input"]["priority_values"])
                self.assertEqual(strategy_v2.validate_strategy_v2(doc, catalog=cat), [], f"{label}:{cid}:validate")
                doc_before_save = copy.deepcopy(doc)
                with tempfile.TemporaryDirectory() as tmp:
                    saved_path = Path(tmp) / "strategy_v2.json"
                    saved_doc = strategy_v2.save_strategy_v2(tmp, doc, path=saved_path, catalog=cat)
                    reloaded_doc = json.loads(saved_path.read_text(encoding="utf-8"))
                self.assertEqual(doc, doc_before_save, f"{label}:{cid}:save_mutated_source")
                expected_ids = item["normalized"]["priority_card_ids"]
                expected_pv = item["normalized"].get("priority_values")
                for step_label, target_doc in (("save", saved_doc), ("reload", reloaded_doc)):
                    tb = target_doc["professions"]["集中"]["battle"]
                    self.assertEqual(tb["priority_card_ids"], expected_ids, f"{label}:{cid}:{step_label}:ids")
                    if expected_pv is None:
                        self.assertNotIn("priority_values", tb, f"{label}:{cid}:{step_label}:pv")
                    else:
                        self.assertEqual(tb.get("priority_values"), expected_pv, f"{label}:{cid}:{step_label}:pv")
            else:
                self.fail(f"Unknown normalization case kind: {kind}")
        self.assertIn("drink_limits_normalize_prune_null_and_empty", seen_norm_ids, label)
        self.assertIn("drink_limits_normalize_omit_when_empty", seen_norm_ids, label)
        self.assertIn("schedule_optional_flags_omit_false_keep_true", seen_norm_ids, label)
        self.assertIn("priority_values_normalize_prune_and_materialize", seen_norm_ids, label)
        self.assertIn("priority_values_normalize_omit_when_sequential", seen_norm_ids, label)
        self.assertIn("priority_values_sort_stable_and_normalize", seen_norm_ids, label)
        self.assertIn("priority_values_sort_omit_when_sorted_sequential", seen_norm_ids, label)

        # 边界非法输入对账：C# 与 Python 必须全部拒绝并命中同类关键原因
        self.assertGreaterEqual(len(bundle["invalid_cases"]), 68, label)
        for item in bundle["invalid_cases"]:
            cid = item["case_id"]
            target = item["target"]
            keyword = item["expected_error_keyword"]
            payload = item["payload"]
            if target == "strategy_v2":
                errs = strategy_v2.validate_strategy_v2(payload, catalog=cat)
            elif target == "hud_condition":
                errs = strategy_v2.validate_hud_condition(payload)
                hud_errs = hud_vision.validate_hud_condition(payload)
                self.assertTrue(hud_errs, f"{label}:{cid}: hud_vision accepted invalid condition")
            elif target == "share_package":
                errs = strategy_v2.validate_share_package(
                    payload, expected_profession=item["expected_profession"], catalog=cat
                )
            else:
                self.fail(f"Unknown invalid case target: {target}")
            self.assertTrue(errs, f"{label}:{cid}: Python unexpectedly accepted invalid payload")
            self.assertTrue(
                any(keyword in err for err in errs),
                f"{label}:{cid}: expected keyword {keyword!r} in Python errors {errs!r}",
            )

    def _verify_vector_bundle(self, bundle: dict, *, source_label: str) -> None:
        self._assert_contract_and_blank_parity(bundle, source_label)
        self._assert_default_strategy_parity(bundle, source_label)
        self._assert_complex_six_profession_parity(bundle, source_label)
        self._assert_share_normalization_and_invalid_parity(bundle, source_label)


class TestGoldenVectorParity(_VectorParityMixin, unittest.TestCase):
    """纯 Python 黄金向量对账：零 dotnet 依赖，在 hif_verify.py 59 进程单测下稳定高速通过。"""

    def test_golden_vectors_full_parity(self):
        bundle = _build_golden_vector_bundle()
        self._verify_vector_bundle(bundle, source_label="golden")


class TestStaticCSharpSourceParity(unittest.TestCase):
    """无 dotnet 时逐项静态对账 C# Helper 源码常量与 Python strategy_v2 / hud_vision 真源。"""

    def test_csharp_helper_constants_match_python_source(self):
        store_cs = HELPER_DIR / "HifStrategyV2Store.cs"
        share_cs = HELPER_DIR / "HifPriorityShare.cs"
        seq_cs = HELPER_DIR / "HifPlaySequenceConfig.cs"
        if not store_cs.is_file() or not share_cs.is_file() or not seq_cs.is_file():
            self.skipTest("frontend/MFAAvalonia/Helper C# sources not present in this runtime layout")

        store_src = store_cs.read_text(encoding="utf-8")
        share_src = share_cs.read_text(encoding="utf-8")
        seq_src = seq_cs.read_text(encoding="utf-8")

        ver_match = re.search(r"public\s+const\s+int\s+SchemaVersion\s*=\s*(\d+)\s*;", store_src)
        self.assertIsNotNone(ver_match)
        self.assertEqual(int(ver_match.group(1)), strategy_v2.SCHEMA_VERSION)
        self.assertEqual(tuple(_extract_cs_array(store_src, "Professions")), strategy_v2.PROFESSIONS)
        self.assertEqual(tuple(_extract_cs_array(store_src, "LegacyV1Filenames")), strategy_v2.LEGACY_V1_FILENAMES)

        set_pairs = [
            ("FixedNumericMetrics", strategy_v2.FIXED_NUMERIC_METRICS),
            ("KnownBuffMetrics", strategy_v2.KNOWN_BUFF_METRICS),
            ("NumericOps", strategy_v2.NUMERIC_OPS),
            ("EnumOps", strategy_v2.ENUM_OPS),
            ("ValidAttrs", strategy_v2.VALID_ATTRS),
            ("ValidCategories", strategy_v2.VALID_CATEGORIES),
            ("ValidDay3Actions", strategy_v2.VALID_DAY3_ACTIONS),
            ("ValidDay6Actions", strategy_v2.VALID_DAY6_ACTIONS),
            ("ValidSecondSwapModes", strategy_v2.VALID_SECOND_SWAP_MODES),
            ("ValidExam2FailPolicies", strategy_v2.VALID_EXAM2_FAIL_POLICIES),
            ("ValidRecallSwapModes", strategy_v2.VALID_RECALL_SWAP_MODES),
            ("ValidUnconfiguredPolicies", strategy_v2.VALID_UNCONFIGURED_POLICIES),
            ("ValidDrinkTriggers", strategy_v2.VALID_DRINK_TRIGGERS),
            ("ValidTargetPolicies", strategy_v2.VALID_TARGET_POLICIES),
        ]
        for cs_name, py_set in set_pairs:
            self.assertEqual(_extract_cs_set(store_src, cs_name), set(py_set), f"C# {cs_name} drifted from Python")

        # 核对 FixedEnumMetrics（pointer_state 与 attribute）
        for enum_key, expected_vals in strategy_v2.FIXED_ENUM_METRICS.items():
            m = re.search(rf'\["{re.escape(enum_key)}"\]\s*=\s*new\s+HashSet<string>\([^)]*\)\s*\{{([^}}]*)\}}', store_src, re.S)
            self.assertIsNotNone(m, f"Missing FixedEnumMetrics[{enum_key}] in HifStrategyV2Store.cs")
            self.assertEqual(set(_extract_cs_string_literals(m.group(1))), set(expected_vals))

        # 核对 HifPriorityShare 常量与最新第 3/6 天中文标签
        fmt_match = re.search(r'public\s+const\s+string\s+Format\s*=\s*"([^"]+)"\s*;', share_src)
        self.assertIsNotNone(fmt_match)
        self.assertEqual(fmt_match.group(1), strategy_v2.SHARE_FORMAT)
        share_ver_match = re.search(r"public\s+const\s+int\s+Version\s*=\s*(\d+)\s*;", share_src)
        self.assertIsNotNone(share_ver_match)
        self.assertEqual(int(share_ver_match.group(1)), strategy_v2.SHARE_VERSION)
        self.assertEqual(tuple(_extract_cs_array(share_src, "RequiredModules")), strategy_v2.REQUIRED_SHARE_MODULES)
        self.assertEqual(tuple(_extract_cs_array(share_src, "OptionalModules")), strategy_v2.OPTIONAL_SHARE_MODULES)
        self.assertEqual(tuple(_extract_cs_array(share_src, "AllModules")), strategy_v2.ALL_SHARE_MODULES)
        for token in ('"go_out" => "外出"', '"supply" => "支给"', '"rest" => "休息"', '"consult" => "相谈"'):
            self.assertIn(token, share_src, f"HifPriorityShare.cs missing label mapping: {token}")
        for flag_key in strategy_v2.SCHEDULE_OPTIONAL_BOOL_FLAGS:
            self.assertIn(f'"{flag_key}"', store_src, f"HifStrategyV2Store.cs missing schedule flag: {flag_key}")
            self.assertIn(f'"{flag_key}"', share_src, f"HifPriorityShare.cs missing schedule flag: {flag_key}")
        for token in (
            '"随机撤回=强化/换卡"',
            '"随机撤回=强化"',
            '"随机撤回=换卡"',
            'string.Join("，", parts)',
        ):
            self.assertIn(token, share_src, f"HifPriorityShare.cs missing revert summary token: {token}")
        for token in (
            "ReadPriorityValue(",
            "NormalizePriorityValues(",
            "SortPriorityCardsByValues(",
            "priority_values: 必须是对象",
            "键必须是整数 card_id",
            "无效 card_id",
            "必须是非负数字",
        ):
            self.assertIn(token, store_src, f"HifStrategyV2Store.cs missing priority_values token: {token}")
        self.assertIn("NormalizePriorityValues(", share_src, "HifPriorityShare.cs missing NormalizePriorityValues call")

        # 核对 HifPlaySequenceConfig.Policies
        self.assertEqual(tuple(_extract_cs_array(seq_src, "Policies")), followups.POLICIES)

    def test_panelqa_registration_and_no_drive_letter_literals(self):
        program_cs = PANEL_QA_DIR / "Program.cs"
        vectors_cs = PANEL_QA_DIR / "CrossLangVectorsQa.cs"
        if program_cs.is_file():
            self.assertIn('case "cross-lang-vectors":', program_cs.read_text(encoding="utf-8"))
        drive_re = re.compile(r"(?<![A-Za-z])[A-Za-z]:[/\\]")
        for path in (vectors_cs, Path(__file__)):
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(drive_re.search(text), f"Drive letter literal found in {path.name}")


def _csharp_source_mtimes_ns(
    *,
    panel_qa_dir: Path = PANEL_QA_DIR,
    helper_dir: Path = HELPER_DIR,
) -> tuple[int, int]:
    """返回 (PanelQa 源码最新 mtime_ns, Helper 源码最新 mtime_ns)，用于区分产物新鲜度。"""
    panel_mtimes = [
        (panel_qa_dir / name).stat().st_mtime_ns
        for name in ("CrossLangVectorsQa.cs", "Program.cs", "PanelQa.csproj")
        if (panel_qa_dir / name).is_file()
    ]
    helper_mtimes = [p.stat().st_mtime_ns for p in helper_dir.glob("Hif*.cs")] if helper_dir.is_dir() else []
    return (max(panel_mtimes, default=0), max(helper_mtimes, default=0))


def _discover_panelqa_assembly(
    *,
    panel_qa_dir: Path = PANEL_QA_DIR,
    helper_dir: Path = HELPER_DIR,
) -> tuple[Path | None, str | None]:
    """按源码新鲜度在 Release/Debug 间择新返回 PanelQa.dll；仅存过期产物时返回 None 及重编提示。"""
    panel_src_mtime, helper_src_mtime = _csharp_source_mtimes_ns(panel_qa_dir=panel_qa_dir, helper_dir=helper_dir)
    required_panel_mtime = max(panel_src_mtime, helper_src_mtime)
    fresh: list[tuple[tuple[int, int], Path]] = []
    stale_configs: list[str] = []

    for config in ("Release", "Debug"):
        candidate = panel_qa_dir / "bin" / config / "net10.0" / "PanelQa.dll"
        core_dll = candidate.parent / "MFAAvalonia.Core.dll"
        if not (candidate.is_file() and core_dll.is_file()):
            continue
        dll_mtime = candidate.stat().st_mtime_ns
        core_mtime = core_dll.stat().st_mtime_ns
        # PanelQa.dll 依赖 PanelQa 与 Helper 源码；MFAAvalonia.Core.dll 依赖 Helper 源码。
        if dll_mtime >= required_panel_mtime and core_mtime >= helper_src_mtime:
            fresh.append(((dll_mtime, core_mtime), candidate))
        else:
            stale_configs.append(config)

    if fresh:
        return max(fresh, key=lambda item: item[0])[1], None
    if stale_configs:
        stale_text = ", ".join(stale_configs)
        return (
            None,
            f"Stale PanelQa.dll ({stale_text}) older than C# sources; rebuild tools/PanelQa/PanelQa.csproj to run live check",
        )
    return None, "Compiled PanelQa.dll unavailable; golden + static parity already verified"


def _stage_minimal_panelqa_root(target_dir: Path) -> None:
    """在临时目录中仅复制 catalog 与 defaults/strategy_v2.json，避免污染仓库目录。"""
    src_cat = ROOT / "extensions" / "hif" / "catalog"
    dst_cat = target_dir / "extensions" / "hif" / "catalog"
    shutil.copytree(src_cat, dst_cat)
    dst_def = target_dir / "extensions" / "hif" / "defaults" / "strategy_v2.json"
    dst_def.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "extensions" / "hif" / "defaults" / "strategy_v2.json", dst_def)


class TestPanelQaAssemblyDiscovery(unittest.TestCase):
    """验证 _discover_panelqa_assembly 优先选取新鲜产物并在产物过期时安全跳过。"""

    @staticmethod
    def _touch(path: Path, mtime_sec: float) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"stub")
        os.utime(path, (mtime_sec, mtime_sec))
        return path

    def test_prefers_fresh_debug_over_stale_release_and_skips_when_all_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            panel_dir = root / "tools" / "PanelQa"
            helper_dir = root / "frontend" / "MFAAvalonia" / "Helper"
            self._touch(helper_dir / "HifStrategyV2Store.cs", 1000.0)
            self._touch(panel_dir / "Program.cs", 1050.0)
            self._touch(panel_dir / "CrossLangVectorsQa.cs", 1100.0)
            self._touch(panel_dir / "PanelQa.csproj", 1000.0)

            rel_dll = self._touch(panel_dir / "bin" / "Release" / "net10.0" / "PanelQa.dll", 1080.0)
            self._touch(rel_dll.parent / "MFAAvalonia.Core.dll", 1080.0)
            dbg_dll = self._touch(panel_dir / "bin" / "Debug" / "net10.0" / "PanelQa.dll", 1200.0)
            self._touch(dbg_dll.parent / "MFAAvalonia.Core.dll", 1150.0)

            # 陈旧 Release + 新鲜 Debug -> 优先选中新鲜 Debug
            found, reason = _discover_panelqa_assembly(panel_qa_dir=panel_dir, helper_dir=helper_dir)
            self.assertEqual(found, dbg_dll)
            self.assertIsNone(reason)

            # 仅更新 CrossLangVectorsQa.cs 并重编 Release（Core 仍不早于 Helper）-> 选中更新的 Release
            self._touch(panel_dir / "CrossLangVectorsQa.cs", 1250.0)
            self._touch(rel_dll, 1300.0)
            found_rel, reason_rel = _discover_panelqa_assembly(panel_qa_dir=panel_dir, helper_dir=helper_dir)
            self.assertEqual(found_rel, rel_dll)
            self.assertIsNone(reason_rel)

            # 更新 Helper 源码使所有既有 Core DLL 过期 -> 返回 None 并提示重编，不误用陈旧产物
            self._touch(helper_dir / "HifStrategyV2Store.cs", 1400.0)
            found_stale, reason_stale = _discover_panelqa_assembly(panel_qa_dir=panel_dir, helper_dir=helper_dir)
            self.assertIsNone(found_stale)
            self.assertIsNotNone(reason_stale)
            self.assertIn("Stale PanelQa.dll", reason_stale)


class TestLiveCSharpExportParity(_VectorParityMixin, unittest.TestCase):
    """若本机已编译 PanelQa 且存在 dotnet（或指定 HIF_CROSSLANG_VECTOR_FILE），执行端到端 C# 导出 -> Python 对账。"""

    def test_live_csharp_exported_vectors_match_python_and_golden(self):
        env_vector = os.environ.get("HIF_CROSSLANG_VECTOR_FILE", "").strip()
        if env_vector and Path(env_vector).is_file():
            live_bundle = json.loads(Path(env_vector).read_text(encoding="utf-8"))
            self._verify_vector_bundle(live_bundle, source_label="env-vector-file")
            return

        assembly, skip_reason = _discover_panelqa_assembly()
        dotnet = shutil.which("dotnet")
        use_dotnet_run = (
            assembly is None
            and dotnet is not None
            and os.environ.get("HIF_CROSSLANG_DOTNET_RUN") == "1"
            and (PANEL_QA_DIR / "PanelQa.csproj").is_file()
        )
        if dotnet is None:
            self.skipTest("dotnet CLI unavailable; golden + static parity already verified")
        if assembly is None and not use_dotnet_run:
            self.skipTest(skip_reason or "Compiled PanelQa.dll unavailable; golden + static parity already verified")

        def run_panelqa(qa_root: Path, extra_args: list[str]) -> subprocess.CompletedProcess:
            if assembly is not None:
                cmd = [dotnet, str(assembly), str(qa_root), *extra_args]
            else:
                cmd = [dotnet, "run", "--project", str(PANEL_QA_DIR / "PanelQa.csproj"), "-c", "Release", "--", str(qa_root), *extra_args]
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=90,
            )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            qa_root = tmp_path / "qa-root"
            _stage_minimal_panelqa_root(qa_root)
            out1 = tmp_path / "vectors-1.json"
            out2 = tmp_path / "vectors-2.json"

            # 1) 分别用 --out 与 --vectors-out= 两次导出，验证对称参数与逐字节确定性
            for extra_args, out_path in (
                (["--cross-lang-vectors-only", "--out", str(out1)], out1),
                (["--cross-lang-vectors-only", f"--vectors-out={out2}"], out2),
            ):
                proc = run_panelqa(qa_root, extra_args)
                self.assertEqual(proc.returncode, 0, msg=f"PanelQa failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")
                self.assertTrue(out_path.is_file(), f"Missing exported vector file: {out_path}")

            raw1 = out1.read_bytes()
            raw2 = out2.read_bytes()
            self.assertEqual(raw1, raw2, "C# PanelQa cross-lang vector export is not byte-deterministic")

            # 2) 无 --out 参数默认输出至 <root>/temp/hif_cross_lang_vectors.json 且逐字节一致，且不留 config/hif 残留
            proc_default = run_panelqa(qa_root, ["--cross-lang-vectors-only"])
            self.assertEqual(
                proc_default.returncode, 0,
                msg=f"PanelQa default mode failed:\nstdout={proc_default.stdout}\nstderr={proc_default.stderr}",
            )
            default_out = qa_root / "temp" / "hif_cross_lang_vectors.json"
            self.assertTrue(default_out.is_file(), "Default temp vector file not created")
            self.assertEqual(default_out.read_bytes(), raw1, "Default output differs from --out output")
            self.assertFalse((qa_root / "config" / "hif").exists(), "CrossLangVectorsQa leaked config/hif after cleanup")

            # 3) 已有用户 config/hif/strategy_v2.json 时，运行 --modes cross-lang-vectors 后必须逐字节原样恢复
            existing_cfg = qa_root / "config" / "hif" / "strategy_v2.json"
            existing_cfg.parent.mkdir(parents=True, exist_ok=True)
            sentinel_doc = strategy_v2.blank_strategy_v2()
            sentinel_doc["professions"]["集中"]["battle"]["unknown_priority"] = 7.25
            sentinel_bytes = (json.dumps(sentinel_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            existing_cfg.write_bytes(sentinel_bytes)
            proc_preserve = run_panelqa(qa_root, ["--modes", "cross-lang-vectors"])
            self.assertEqual(
                proc_preserve.returncode, 0,
                msg=f"PanelQa --modes failed:\nstdout={proc_preserve.stdout}\nstderr={proc_preserve.stderr}",
            )
            self.assertEqual(existing_cfg.read_bytes(), sentinel_bytes, "CrossLangVectorsQa mutated pre-existing config/hif/strategy_v2.json")

            live_bundle = json.loads(raw1.decode("utf-8"))

        # 3) 对真实 C# 导出载荷运行完整 Python 校验、职业视图与 6 职业决策对账
        self._verify_vector_bundle(live_bundle, source_label="live-csharp")

        # 4) 核对真实 C# 导出与 Python 黄金向量零漂移
        golden = _build_golden_vector_bundle()
        self.assertEqual(live_bundle["contract"], golden["contract"])
        self.assertEqual(live_bundle["blank_strategy_v2"], golden["blank_strategy_v2"])
        self.assertEqual(live_bundle["default_strategy"]["document"], golden["default_strategy"]["document"])
        self.assertEqual(live_bundle["complex_strategy"]["document"], golden["complex_strategy"]["document"])
        self.assertEqual(live_bundle["complex_strategy"]["sha256"], golden["complex_strategy"]["sha256"])
        self.assertEqual(
            [item["case_id"] for item in live_bundle["share_roundtrips"]],
            [item["case_id"] for item in golden["share_roundtrips"]],
        )
        for live_item, golden_item in zip(live_bundle["share_roundtrips"], golden["share_roundtrips"]):
            self.assertEqual(live_item["package"], golden_item["package"], live_item["case_id"])
            self.assertEqual(live_item["imported_profession"], golden_item["imported_profession"], live_item["case_id"])
        self.assertEqual(
            [item["case_id"] for item in live_bundle["normalization_cases"]],
            [item["case_id"] for item in golden["normalization_cases"]],
        )
        for live_norm, golden_norm in zip(live_bundle["normalization_cases"], golden["normalization_cases"]):
            self.assertEqual(live_norm["kind"], golden_norm["kind"], live_norm["case_id"])
            if live_norm["kind"] in ("drink_limits", "schedule_optional_flags", "priority_values", "priority_values_sort"):
                self.assertEqual(live_norm["input"], golden_norm["input"], live_norm["case_id"])
            if "normalized" in golden_norm:
                self.assertEqual(live_norm["normalized"], golden_norm["normalized"], live_norm["case_id"])
            if "normalized_policy" in golden_norm:
                self.assertEqual(live_norm["normalized_policy"], golden_norm["normalized_policy"], live_norm["case_id"])
        self.assertEqual(
            [item["case_id"] for item in live_bundle["invalid_cases"]],
            [item["case_id"] for item in golden["invalid_cases"]],
        )
        for live_inv, golden_inv in zip(live_bundle["invalid_cases"], golden["invalid_cases"]):
            self.assertEqual(live_inv["target"], golden_inv["target"], live_inv["case_id"])
            self.assertEqual(live_inv["expected_profession"], golden_inv["expected_profession"], live_inv["case_id"])
            self.assertEqual(live_inv["expected_error_keyword"], golden_inv["expected_error_keyword"], live_inv["case_id"])
            self.assertEqual(live_inv["payload"], golden_inv["payload"], live_inv["case_id"])
            self.assertTrue(live_inv["csharp_rejected"], live_inv["case_id"])
            self.assertGreater(live_inv["csharp_error_count"], 0, live_inv["case_id"])


if __name__ == "__main__":
    unittest.main()
