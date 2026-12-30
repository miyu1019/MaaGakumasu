"""HIF Schema v2 统一策略核心（整数 ID 目录、Fail-Safe 校验、旧 v1 归档、分享包与运行视图；严格零 maa 导入）。"""
from __future__ import annotations

import os
import re
import copy
import json
import math
import shutil
import logging
import secrets
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from functools import lru_cache
from typing import Any, Iterable, Optional

try:
    from utils import logger
except Exception:  # pragma: no cover - 独立运行/单测无 utils 时降级标准日志
    logger = logging.getLogger(__name__)


SCHEMA_VERSION = 2
PROFESSIONS: tuple[str, ...] = ("好调", "集中", "好印象", "元気", "全力", "強気")

STRATEGY_V2_REL_PATH = Path("config") / "hif" / "strategy_v2.json"
ARCHIVE_MARKER_REL_PATH = Path("config") / "hif" / ".legacy_v1_archived.json"
DEFAULT_STRATEGY_V2_REL_PATH = Path("extensions") / "hif" / "defaults" / "strategy_v2.json"

LEGACY_V1_FILENAMES: tuple[str, ...] = (
    "cards_priority.json",
    "cards_priority.before_visual_editor.json",
    "hif_drink_profiles.json",
    "hif_custom_card_selection.json",
    "custom_cards.json",
    "play_sequences.json",
    "swap_out_priority.json",
)

SHARE_FORMAT = "MaaGakumasu-HIF-strategy-v2"
SHARE_VERSION = 2
REQUIRED_SHARE_MODULES: tuple[str, ...] = ("battle", "sequences")
OPTIONAL_SHARE_MODULES: tuple[str, ...] = ("schedule", "acquisition", "drinks")
ALL_SHARE_MODULES: tuple[str, ...] = REQUIRED_SHARE_MODULES + OPTIONAL_SHARE_MODULES

# 固定仪表与左侧可滚出 Buff 栏指标定义
FIXED_NUMERIC_METRICS: frozenset[str] = frozenset({
    "remaining_turns",
    "stamina",
    "stamina_max",
    "stamina_pct",
    "genki",
    "full_power",
    "extra_turn",
    "multiplier_pct",
})

# 扩展标准 HUD 指标（与基础数值集合分列）
EXTENDED_NUMERIC_METRICS: frozenset[str] = frozenset({
    "additional_card_uses",
    "double_card_effect",
    "turns_until_last_main_attr",
    "remaining_card_uses",
    "hand_card_count",
})

EXTENDED_BOOL_METRICS: frozenset[str] = frozenset({
    "is_final_attr_turn",
})

FIXED_ENUM_METRICS: dict[str, frozenset[str]] = {
    "pointer_state": frozenset({"full_power", "strong", "preserve"}),
    "attribute": frozenset({"vocal", "dance", "visual"}),
}

KNOWN_BUFF_METRICS: frozenset[str] = frozenset({
    "buff:good_condition",
    "buff:great_condition",
    "buff:concentration",
    "buff:good_impression",
    "buff:enthusiasm",
    "buff:enthusiastic",
})

NUMERIC_OPS: frozenset[str] = frozenset({"<", "<=", "==", "!=", ">=", ">"})
ENUM_OPS: frozenset[str] = frozenset({"==", "!=", "in", "not_in"})
BOOL_OPS: frozenset[str] = frozenset({"==", "!="})

VALID_ATTRS: frozenset[str] = frozenset({"Vo", "Da", "Vi"})
VALID_CATEGORIES: frozenset[str] = frozenset({"好调", "集中", "不限"})
VALID_DAY3_ACTIONS: frozenset[str] = frozenset({"rest", "supply", "go_out"})
VALID_DAY6_ACTIONS: frozenset[str] = frozenset({"rest", "consult"})
VALID_SECOND_SWAP_MODES: frozenset[str] = frozenset({"none", "prefer_first_out", "consult_delete"})
VALID_EXAM2_FAIL_POLICIES: frozenset[str] = frozenset({"stop", "retry", "continue", "retry_then_continue", "retry_then_stop"})
VALID_RECALL_SWAP_MODES: frozenset[str] = frozenset({"skip", "first", "always", "manual_first", "manual_every"})
VALID_UNCONFIGURED_POLICIES: frozenset[str] = frozenset({"default", "smart", "mental", "active", "remaining_turns"})
VALID_DRINK_TRIGGERS: frozenset[str] = frozenset({"first_turn", "remaining_turn", "combo_only", "never", "hud_condition"})
VALID_TARGET_POLICIES: frozenset[str] = frozenset({"normal", "reserve_first", "combo_only"})
VALID_DRINK_LIMIT_FIELDS: frozenset[str] = frozenset({"max", "pre_battle2_max"})
VALID_COMPRESSION_SCOPES: tuple[str, ...] = ("unconfigured_only", "include_configured")
DEFAULT_COMPRESSION_MIN_REMAINING_TURNS = 4
DEFAULT_COMPRESSION_SCOPE = "unconfigured_only"
DEFAULT_COMPRESSION_PRIORITIZE_SAFE_EXTRA_PLAY = True
VALID_EARLY_COMPRESSION_KEYS: frozenset[str] = frozenset({
    "enabled",
    "min_remaining_turns",
    "scope",
    "priority",
    "prioritize_safe_extra_play",
    "exclude_card_ids",
})
VALID_SWAP_OUT_UPGRADE_POLICIES: tuple[str, ...] = (
    "prefer_unupgraded",
    "inherit_for_preferred",
    "prefer_upgraded",
)
DEFAULT_SWAP_OUT_UPGRADE_POLICY = "prefer_unupgraded"
VALID_SWAP_OUT_CARD_UPGRADE_PREFS: tuple[str, ...] = (
    "inherit",
    "prefer_unupgraded",
    "prefer_upgraded",
)
DEFAULT_SWAP_OUT_CARD_UPGRADE_PREF = "inherit"
VALID_CUSTOM_FILTERS: frozenset[str] = frozenset({"any", "customized", "uncustomized"})
VALID_PULL_SOURCE_KEYS: frozenset[str] = frozenset({"drink_ids", "conditions", "make_hand_room"})
SCHEDULE_OPTIONAL_BOOL_FLAGS: tuple[str, ...] = ("revert_random_upgrade", "revert_random_change")

_EXT_DIR = Path(__file__).resolve().parent


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


_PRIORITY_VALUE_EPS = 1e-9


def _parse_canonical_positive_int_key(key: Any) -> Optional[int]:
    """解析规范正十进制整数字符串键（拒 0/负/前导零/空白/+号/非 ASCII 数字/超 Int32）。"""
    if not isinstance(key, str) or not key or not key.isascii() or not key.isdigit():
        return None
    if len(key) > 10 or key[0] == "0":
        return None
    val = int(key)
    if val <= 0 or val > 2147483647 or str(val) != key:
        return None
    return val


_parse_canonical_drink_id_key = _parse_canonical_positive_int_key


def _normalize_priority_number(value: int | float) -> int | float:
    """将有限非负优先级数字归一化：整数（含容差内浮点整数）转为 int，其余保留 float。"""
    if _is_int(value):
        return value
    fv = float(value)
    rounded = round(fv)
    if abs(fv - rounded) <= _PRIORITY_VALUE_EPS:
        return int(rounded)
    return fv


def canonical_card_base_name(name_text: str) -> str:
    """规范化卡名并去除末尾强化 +/＋，用于跨界面/目录基名比对。"""
    name = "".join(unicodedata.normalize("NFKC", name_text or "").split())
    name = re.sub(r"^[A-Za-z0-9]+(?=[^\x00-\x7f])", "", name)
    name = re.sub(r"(?:[A-Za-z])?[+-][A-Za-z0-9]+[+＋]?$", "", name)
    return name.rstrip("+＋")


def canonical_drink_key(name_text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name_text or "").split())


class StrategyCatalog:
    """489 卡与 28 饮的只读双向映射表（不依赖 hif_card_renames.json）。"""

    def __init__(
        self,
        *,
        card_id_to_meta: dict[int, dict[str, Any]],
        custom_options_by_card_id: dict[int, list[dict[str, Any]]],
        drink_id_to_meta: dict[int, dict[str, Any]],
    ) -> None:
        self.card_id_to_meta: dict[int, dict[str, Any]] = dict(card_id_to_meta)
        self.card_ids: frozenset[int] = frozenset(self.card_id_to_meta)
        self.card_id_to_name: dict[int, str] = {cid: meta["name"] for cid, meta in self.card_id_to_meta.items()}
        self.card_id_to_ocr: dict[int, str] = {cid: meta["ocr"] for cid, meta in self.card_id_to_meta.items()}
        self.card_name_to_id: dict[str, int] = {meta["name"]: cid for cid, meta in self.card_id_to_meta.items()}
        self.card_base_name_to_id: dict[str, int] = {meta["base_name"]: cid for cid, meta in self.card_id_to_meta.items()}

        self.custom_options_by_card_id: dict[int, list[dict[str, Any]]] = {
            cid: [dict(opt) for opt in opts] for cid, opts in custom_options_by_card_id.items()
        }
        self.custom_option_max_by_card_id: dict[int, dict[int, int]] = {
            cid: {opt["id"]: opt["max"] for opt in opts} for cid, opts in self.custom_options_by_card_id.items()
        }
        self.custom_option_name_to_id: dict[int, dict[str, int]] = {
            cid: {opt["name"]: opt["id"] for opt in opts} for cid, opts in self.custom_options_by_card_id.items()
        }

        self.drink_id_to_meta: dict[int, dict[str, Any]] = dict(drink_id_to_meta)
        self.drink_ids: frozenset[int] = frozenset(self.drink_id_to_meta)
        self.drink_id_to_name: dict[int, str] = {did: meta["name"] for did, meta in self.drink_id_to_meta.items()}
        self.drink_name_to_id: dict[str, int] = {meta["name"]: did for did, meta in self.drink_id_to_meta.items()}
        self.drink_key_to_id: dict[str, int] = {
            canonical_drink_key(meta["name"]): did for did, meta in self.drink_id_to_meta.items()
        }

    def card_name(self, card_id: int) -> Optional[str]:
        return self.card_id_to_name.get(card_id) if _is_int(card_id) else None

    def card_ocr_term(self, card_id: int) -> Optional[str]:
        return self.card_id_to_ocr.get(card_id) if _is_int(card_id) else None

    def card_meta(self, card_id: int) -> Optional[dict[str, Any]]:
        meta = self.card_id_to_meta.get(card_id) if _is_int(card_id) else None
        return dict(meta) if meta is not None else None

    def card_id(self, name: str) -> Optional[int]:
        if not isinstance(name, str) or not name.strip():
            return None
        exact = self.card_name_to_id.get(name)
        if exact is not None:
            return exact
        return self.card_base_name_to_id.get(canonical_card_base_name(name))

    def drink_name(self, drink_id: int) -> Optional[str]:
        return self.drink_id_to_name.get(drink_id) if _is_int(drink_id) else None

    def drink_meta(self, drink_id: int) -> Optional[dict[str, Any]]:
        meta = self.drink_id_to_meta.get(drink_id) if _is_int(drink_id) else None
        return dict(meta) if meta is not None else None

    def drink_actions(self, drink_id: int) -> Optional[str]:
        meta = self.drink_id_to_meta.get(drink_id) if _is_int(drink_id) else None
        return str(meta.get("actions", "")) if meta is not None else None

    def drink_id(self, name: str) -> Optional[int]:
        if not isinstance(name, str) or not name.strip():
            return None
        exact = self.drink_name_to_id.get(name)
        if exact is not None:
            return exact
        return self.drink_key_to_id.get(canonical_drink_key(name))

    def custom_options(self, card_id: int) -> list[dict[str, Any]]:
        return [dict(opt) for opt in self.custom_options_by_card_id.get(card_id, ())]

    def resolve_custom_options(self, card_id: int, raw_options: Any) -> tuple[dict[int, int], list[str]]:
        """解析定制项目目标次数，支持选项名称列表、选项 ID 列表、{option_id, target} 列表或 {id: target} 字典。"""
        errors: list[str] = []
        if card_id not in self.custom_options_by_card_id:
            return {}, [f"card_id={card_id} 不在可定制卡牌目录中"]
        maxima = self.custom_option_max_by_card_id[card_id]
        name_to_id = self.custom_option_name_to_id[card_id]
        targets: dict[int, int] = {}

        if isinstance(raw_options, dict):
            for key, count in raw_options.items():
                try:
                    opt_id = int(key)
                except (TypeError, ValueError):
                    errors.append(f"定制项目键无效: {key!r}")
                    continue
                if opt_id not in maxima:
                    errors.append(f"card_id={card_id} 不存在定制项目 id={opt_id}")
                    continue
                if not _is_int(count) or not 0 <= count <= maxima[opt_id]:
                    errors.append(f"card_id={card_id} 定制项目 id={opt_id} 目标次数无效: {count!r}（上限 {maxima[opt_id]}）")
                    continue
                if count > 0:
                    targets[opt_id] = count
            return targets, errors

        if not isinstance(raw_options, list):
            return {}, [f"card_id={card_id} 的 options 必须是数组或对象"]

        for idx, item in enumerate(raw_options):
            if isinstance(item, str):
                opt_id = name_to_id.get(item)
                if opt_id is None:
                    errors.append(f"card_id={card_id} options[{idx}] 未知定制项名称: {item!r}")
                    continue
                targets[opt_id] = targets.get(opt_id, 0) + 1
            elif _is_int(item):
                if item not in maxima:
                    errors.append(f"card_id={card_id} options[{idx}] 未知定制项 ID: {item!r}")
                    continue
                targets[item] = targets.get(item, 0) + 1
            elif isinstance(item, dict):
                opt_id = item.get("option_id")
                if opt_id is None and isinstance(item.get("name"), str):
                    opt_id = name_to_id.get(item["name"])
                count = item.get("target", item.get("count", 1))
                if not _is_int(opt_id) or opt_id not in maxima:
                    errors.append(f"card_id={card_id} options[{idx}] 定制项无效: {item!r}")
                    continue
                if not _is_int(count) or not 1 <= count <= maxima[opt_id]:
                    errors.append(f"card_id={card_id} options[{idx}] 目标次数无效: {count!r}（上限 {maxima[opt_id]}）")
                    continue
                targets[opt_id] = targets.get(opt_id, 0) + count
            else:
                errors.append(f"card_id={card_id} options[{idx}] 格式无效: {item!r}")

        for opt_id, count in targets.items():
            if count > maxima[opt_id]:
                errors.append(f"card_id={card_id} 定制项目 id={opt_id} 累计次数 {count} 超过上限 {maxima[opt_id]}")
        return targets, errors


@lru_cache(maxsize=8)
def _load_catalog_cached(catalog_root_str: str) -> StrategyCatalog:
    root = Path(catalog_root_str)
    images = json.loads((root / "hif_priority_card_images.json").read_text(encoding="utf-8"))
    priority_catalog = json.loads((root / "hif_priority_card_catalog.json").read_text(encoding="utf-8"))
    target_catalog = json.loads((root / "hif_target_card_catalog.json").read_text(encoding="utf-8"))
    custom_catalog = json.loads((root / "hif_customization_catalog.json").read_text(encoding="utf-8"))
    drink_catalog = json.loads((root / "hif_drink_catalog.json").read_text(encoding="utf-8"))

    target_by_id: dict[int, dict[str, Any]] = {}
    for item in target_catalog:
        if isinstance(item, dict) and _is_int(item.get("id")):
            target_by_id[item["id"]] = item

    card_id_to_meta: dict[int, dict[str, Any]] = {}
    for name, card_id in images.items():
        if not isinstance(name, str) or not _is_int(card_id) or card_id <= 0:
            continue
        target = target_by_id.get(card_id, {})
        prio_entry = priority_catalog.get(name, {}) if isinstance(priority_catalog, dict) else {}
        base_name = canonical_card_base_name(name)
        ocr_term = str(prio_entry.get("name") or base_name)
        card_type = str(target.get("type") or prio_entry.get("type") or ("trouble" if base_name == "眠気" else ""))
        source_type = str(target.get("sourceType") or ("trouble" if card_type == "trouble" else ""))
        card_id_to_meta[card_id] = {
            "id": card_id,
            "name": name,
            "base_name": base_name,
            "ocr": ocr_term,
            "rarity": str(target.get("rarity", "") or ""),
            "plan": str(target.get("plan", "") or ("free" if card_type == "trouble" else "")),
            "type": card_type,
            "sourceType": source_type,
            "upgraded": bool(target.get("upgraded", name.endswith("+"))),
        }

    custom_options_by_card_id: dict[int, list[dict[str, Any]]] = {}
    for card in custom_catalog.get("cards", []):
        if not isinstance(card, dict) or not _is_int(card.get("id")):
            continue
        opts = []
        for opt in card.get("options", []):
            if isinstance(opt, dict) and _is_int(opt.get("id")) and _is_int(opt.get("max")):
                opts.append({"id": opt["id"], "name": str(opt.get("name", "")), "max": opt["max"]})
        if opts:
            custom_options_by_card_id[card["id"]] = opts

    drink_id_to_meta: dict[int, dict[str, Any]] = {}
    for drink in drink_catalog.get("drinks", []):
        if not isinstance(drink, dict) or not _is_int(drink.get("id")) or drink["id"] <= 0:
            continue
        drink_id_to_meta[drink["id"]] = {
            "id": drink["id"],
            "name": str(drink.get("name", "")),
            "rarity": str(drink.get("rarity", "")),
            "plan": str(drink.get("plan", "")),
            "actions": str(drink.get("actions", "")),
        }

    return StrategyCatalog(
        card_id_to_meta=card_id_to_meta,
        custom_options_by_card_id=custom_options_by_card_id,
        drink_id_to_meta=drink_id_to_meta,
    )


def load_catalog(catalog_root: Optional[Path | str] = None) -> StrategyCatalog:
    """加载并缓存 489 卡 / 28 饮双向映射目录。"""
    root = Path(catalog_root).resolve() if catalog_root is not None else (_EXT_DIR / "catalog").resolve()
    return _load_catalog_cached(str(root))


def blank_profession_strategy(profession: str = "") -> dict[str, Any]:
    """返回单个职业的空白合法 Schema v2 骨架。"""
    default_unknown = 8.0 if profession == "全力" else 11.0
    return {
        "schedule": {
            "lesson1_attr": "Vo",
            "lesson1_category": "好调",
            "lesson2_attr": "Vo",
            "lesson2_category": "好调",
            "sp_priority": ["Da", "Vo", "Vi"],
            "rest_days": [3, 6],
            "day3_action": "rest",
            "day6_action": "rest",
            "teacher_event": False,
            "lesson_redraw": False,
            "supply_redraw": False,
            "second_swap_mode": "none",
            "exam1_retry_threshold": 0,
            "exam2_fail_policy": "stop",
            "recall_swap_mode": "skip",
            "use_items": {
                "support_point": False,
                "note": False,
            },
            "custom_shop": {
                "enabled": True,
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
            "priority_card_ids": [],
            "unknown_priority": default_unknown,
            "unconfigured_card_policy": "default",
            "unconfigured_card_preference": {
                "mode": "none",
                "early": "mental",
                "late": "active",
                "remaining_turns_lte": 3,
                "prefer_upgraded": False,
            },
            "no_extra_turn_card_ids": [],
            "hold_priority_card_ids": [],
            "hold_priority_ordered": True,
            "card_rules": [],
            "play_sequences": [],
        },
        "acquisition": {
            "preferred_card_ids": [],
            "swap_out_card_ids": [],
            "swap_out_options": {},
            "auto_clear_trouble": True,
            "customizations": [],
        },
        "drinks": {
            "preferred_drink_ids": [],
            "keep_drink_ids": [],
            "shop_buy_drink_ids": [],
            "disabled_drink_ids": [],
            "first_battle_policy": {
                "enabled": True,
                "max_uses": -1,
                "unconfigured_max_uses": -1,
            },
            "default_timing": {
                "mode": "remaining_turn",
                "turn": 4,
            },
            "battle_rules": [],
        },
    }


def blank_strategy_v2() -> dict[str, Any]:
    """返回完整 6 职业空白 Schema v2 配置。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "professions": {prof: blank_profession_strategy(prof) for prof in PROFESSIONS},
    }


def validate_hud_condition(cond: Any, *, path: str = "condition") -> list[str]:
    """校验单条 HUD 条件规则，强制执行左侧可滚出 Buff 栏 Fail-Safe 铁律。"""
    errors: list[str] = []
    if not isinstance(cond, dict):
        return [f"{path}: 条件必须是对象"]
    unknown_keys = set(cond) - {"metric", "op", "value"}
    if unknown_keys:
        errors.append(f"{path}: 含不支持的字段 {sorted(unknown_keys)}")
    metric = cond.get("metric")
    op = cond.get("op")
    value = cond.get("value")
    if not isinstance(metric, str) or not metric:
        return errors + [f"{path}.metric: 必须是非空字符串"]
    if not isinstance(op, str) or not op:
        return errors + [f"{path}.op: 必须是非空字符串"]

    if metric in FIXED_NUMERIC_METRICS or metric in EXTENDED_NUMERIC_METRICS:
        if op not in NUMERIC_OPS:
            errors.append(f"{path}.op: 战斗条件 {metric} 不支持运算符 {op!r}")
        if metric == "stamina_pct":
            if not _is_number(value):
                errors.append(f"{path}.value: 战斗条件 {metric} 的值必须是数字")
            elif not 0.0 <= float(value) <= 100.0:
                errors.append(f"{path}.value: stamina_pct 必须在 0–100 范围内")
        else:
            if not _is_int(value) or value < 0:
                errors.append(f"{path}.value: 战斗条件 {metric} 的值必须是非负整数")
        return errors

    if metric in EXTENDED_BOOL_METRICS:
        if op not in BOOL_OPS:
            errors.append(f"{path}.op: 战斗条件 {metric} 不支持运算符 {op!r}")
        if type(value) is not bool:
            errors.append(f"{path}.value: 战斗条件 {metric} 的值必须是布尔值")
        return errors

    if metric in FIXED_ENUM_METRICS:
        allowed = FIXED_ENUM_METRICS[metric]
        if op not in ENUM_OPS:
            errors.append(f"{path}.op: 战斗条件 {metric} 不支持运算符 {op!r}")
        if op in ("in", "not_in"):
            if not isinstance(value, list) or not value or any(not isinstance(v, str) or v not in allowed for v in value):
                errors.append(f"{path}.value: {metric} 的 {op} 值必须是非空合法选项数组 {sorted(allowed)}")
        else:
            if not isinstance(value, str) or value not in allowed:
                errors.append(f"{path}.value: {metric} 的值必须是合法选项 {sorted(allowed)}")
        return errors

    if metric.startswith("buff:"):
        if metric not in KNOWN_BUFF_METRICS:
            errors.append(f"{path}.metric: 未知左侧状态 {metric!r}")
            return errors
        if op not in NUMERIC_OPS:
            errors.append(f"{path}.op: 左侧状态 {metric} 不支持运算符 {op!r}")
            return errors
        if not _is_int(value):
            errors.append(f"{path}.value: 左侧状态 {metric} 的值必须是整数")
            return errors
        if value < 0:
            errors.append(f"{path}.value: 左侧状态 {metric} 不能为负数")
        # 安全保护（Fail-Safe）：严禁对左侧可滚出状态使用 == 0 / != 0 / <= 0 / < 1 / >= 0（未检出绝不等价于 0！）
        elif op in ("==", "!=") and value == 0:
            errors.append(f"{path}: 左侧状态 {metric} 不允许使用 '{op} 0'（安全保护 / Fail-Safe）")
        elif op == "<=" and value <= 0:
            errors.append(f"{path}: 左侧状态 {metric} 不允许使用 '<= 0'（安全保护 / Fail-Safe）")
        elif op == "<" and value <= 1:
            errors.append(f"{path}: 左侧状态 {metric} 不允许使用 '< {value}'（等价于 == 0，违反安全保护 / Fail-Safe）")
        elif op == ">=" and value <= 0:
            errors.append(f"{path}: 左侧状态 {metric} 不允许使用 '>= 0'（安全保护：无正向检出保护）")
        return errors

    errors.append(f"{path}.metric: 不支持的战斗条件 {metric!r}")
    return errors


def _validate_id_list(
    values: Any, valid_ids: frozenset[int], *, path: str, label: str, allow_duplicates: bool = False,
) -> list[str]:
    if not isinstance(values, list):
        return [f"{path}: 必须是整数 ID 数组"]
    errors: list[str] = []
    seen: set[int] = set()
    for idx, item in enumerate(values):
        if not _is_int(item) or item not in valid_ids:
            errors.append(f"{path}[{idx}]: 无效 {label} {item!r}")
            continue
        if not allow_duplicates and item in seen:
            errors.append(f"{path}[{idx}]: 重复 {label} {item}")
        seen.add(item)
    return errors


def _validate_conditions_list(conditions: Any, *, path: str) -> list[str]:
    if conditions is None:
        return []
    if not isinstance(conditions, list):
        return [f"{path}: conditions 必须是数组"]
    errors: list[str] = []
    for idx, cond in enumerate(conditions):
        errors.extend(validate_hud_condition(cond, path=f"{path}[{idx}]"))
    return errors


def _validate_schedule(schedule: Any, *, path: str) -> list[str]:
    if not isinstance(schedule, dict):
        return [f"{path}: 必须是对象"]
    errors: list[str] = []
    if "rest_days" in schedule:
        rest_days = schedule["rest_days"]
        if not isinstance(rest_days, list) or any(not _is_int(d) or not 1 <= d <= 6 for d in rest_days):
            errors.append(f"{path}.rest_days: 必须是 1–6 的整数数组")
        elif len(set(rest_days)) != len(rest_days):
            errors.append(f"{path}.rest_days: 不能含重复天数")
    if "exam1_retry_threshold" in schedule:
        thr = schedule["exam1_retry_threshold"]
        if not _is_int(thr) or thr < 0:
            errors.append(f"{path}.exam1_retry_threshold: 必须是非负整数")
    if "exam2_fail_policy" in schedule and schedule["exam2_fail_policy"] not in VALID_EXAM2_FAIL_POLICIES:
        errors.append(f"{path}.exam2_fail_policy: 无效策略 {schedule['exam2_fail_policy']!r}")
    if "recall_swap_mode" in schedule and schedule["recall_swap_mode"] not in VALID_RECALL_SWAP_MODES:
        errors.append(f"{path}.recall_swap_mode: 无效回忆切换模式 {schedule['recall_swap_mode']!r}")
    if "use_items" in schedule:
        use_items = schedule["use_items"]
        if not isinstance(use_items, dict) or any(not isinstance(k, str) or type(v) is not bool for k, v in use_items.items()):
            errors.append(f"{path}.use_items: 必须是键值均为布尔的对象")
    if "custom_shop" in schedule:
        shop = schedule["custom_shop"]
        if not isinstance(shop, dict):
            errors.append(f"{path}.custom_shop: 必须是对象")
        else:
            for bool_key in (
                "enabled", "interval_heal", "consult_buy_drink", "custom_end_buy_drink",
                "keep_drink_by_priority", "drink_fallback_buy",
            ):
                if bool_key in shop and type(shop[bool_key]) is not bool:
                    errors.append(f"{path}.custom_shop.{bool_key}: 必须是布尔值")
            for int_key in ("heal_reserve", "drink_reserve"):
                if int_key in shop and (not _is_int(shop[int_key]) or shop[int_key] < 0):
                    errors.append(f"{path}.custom_shop.{int_key}: 必须是非负整数")
    for attr_key in ("lesson1_attr", "lesson2_attr"):
        if attr_key in schedule and schedule[attr_key] not in VALID_ATTRS:
            errors.append(f"{path}.{attr_key}: 必须是 Vo/Da/Vi 之一")
    for cat_key in ("lesson1_category", "lesson2_category"):
        if cat_key in schedule and schedule[cat_key] not in VALID_CATEGORIES:
            errors.append(f"{path}.{cat_key}: 必须是 好调/集中/不限 之一")
    if "sp_priority" in schedule:
        sp = schedule["sp_priority"]
        if not isinstance(sp, list) or len(sp) != 3 or set(sp) != VALID_ATTRS:
            errors.append(f"{path}.sp_priority: 必须是 ['Vo', 'Da', 'Vi'] 的排列")
    if "day3_action" in schedule and (
        not isinstance(schedule["day3_action"], str) or schedule["day3_action"] not in VALID_DAY3_ACTIONS
    ):
        errors.append(f"{path}.day3_action: 无效第3天行动 {schedule['day3_action']!r}")
    if "day6_action" in schedule and schedule["day6_action"] not in VALID_DAY6_ACTIONS:
        errors.append(f"{path}.day6_action: 无效第6天行动 {schedule['day6_action']!r}")
    if "second_swap_mode" in schedule and schedule["second_swap_mode"] not in VALID_SECOND_SWAP_MODES:
        errors.append(f"{path}.second_swap_mode: 无效二次换卡模式 {schedule['second_swap_mode']!r}")
    for bkey in ("teacher_event", "lesson_redraw", "supply_redraw", *SCHEDULE_OPTIONAL_BOOL_FLAGS):
        if bkey in schedule and type(schedule[bkey]) is not bool:
            errors.append(f"{path}.{bkey}: 必须是布尔值")
    return errors


def _validate_play_sequences(sequences: Any, catalog: StrategyCatalog, *, path: str) -> list[str]:
    if not isinstance(sequences, list):
        return [f"{path}: 必须是数组"]
    errors: list[str] = []
    seen_ids: set[str] = set()
    seen_sources: set[int] = set()
    graph: dict[int, list[int]] = {}
    for idx, seq in enumerate(sequences):
        sp = f"{path}[{idx}]"
        if not isinstance(seq, dict):
            errors.append(f"{sp}: 必须是对象")
            continue
        seq_id = seq.get("id")
        if not isinstance(seq_id, str) or not seq_id.strip():
            errors.append(f"{sp}.id: 必须是非空字符串")
        elif seq_id in seen_ids:
            errors.append(f"{sp}.id: 重复编排 ID {seq_id!r}")
        else:
            seen_ids.add(seq_id)
        if "name" in seq and not isinstance(seq["name"], str):
            errors.append(f"{sp}.name: 必须是字符串")
        errors.extend(_validate_conditions_list(seq.get("conditions", []), path=f"{sp}.conditions"))

        has_steps = "steps" in seq
        has_source = "source_card_id" in seq
        if not has_steps and not has_source:
            errors.append(f"{sp}: 必须提供 steps 或 source_card_id")
            continue

        source_cid: Optional[int] = None
        target_cids: list[int] = []
        step_card_steps: list[int] = []
        step_has_drinks = False
        had_card_step_error = False

        if has_steps:
            steps = seq["steps"]
            if not isinstance(steps, list) or not steps:
                errors.append(f"{sp}.steps: 必须是非空数组")
            else:
                for s_idx, step in enumerate(steps):
                    stp = f"{sp}.steps[{s_idx}]"
                    if not isinstance(step, dict):
                        errors.append(f"{stp}: 必须是对象")
                        continue
                    kind = step.get("kind")
                    if kind == "card":
                        cid = step.get("card_id")
                        if not _is_int(cid) or cid not in catalog.card_ids:
                            errors.append(f"{stp}.card_id: 无效 card_id {cid!r}")
                            had_card_step_error = True
                        else:
                            step_card_steps.append(cid)
                    elif kind == "drink":
                        did = step.get("drink_id")
                        if not _is_int(did) or did not in catalog.drink_ids:
                            errors.append(f"{stp}.drink_id: 无效 drink_id {did!r}")
                        else:
                            step_has_drinks = True
                    else:
                        errors.append(f"{stp}.kind: 必须是 'card' 或 'drink'")
                if step_card_steps:
                    source_cid = step_card_steps[0]
                    seen_step_targets: set[int] = set()
                    for cid in step_card_steps[1:]:
                        if cid == source_cid:
                            errors.append(f"{sp}.steps: 不能包含与起始卡相同的后续卡 {cid}")
                        elif cid in seen_step_targets:
                            errors.append(f"{sp}.steps: 后续目标卡重复 {cid}")
                        else:
                            seen_step_targets.add(cid)
                            target_cids.append(cid)
                elif not has_source and not had_card_step_error:
                    errors.append(f"{sp}.steps: 编排至少需要一张起始卡（不能为纯饮料编排）")

        if has_source:
            cid = seq["source_card_id"]
            if not _is_int(cid) or cid not in catalog.card_ids:
                errors.append(f"{sp}.source_card_id: 无效 card_id {cid!r}")
            else:
                if step_card_steps and step_card_steps[0] != cid:
                    errors.append(f"{sp}: steps 首个卡牌 {step_card_steps[0]} 与 source_card_id {cid} 不一致")
                source_cid = cid
        if "target_card_ids" in seq:
            errors.extend(_validate_id_list(seq["target_card_ids"], catalog.card_ids, path=f"{sp}.target_card_ids", label="card_id"))
            if isinstance(seq["target_card_ids"], list):
                if source_cid is not None and source_cid in seq["target_card_ids"]:
                    errors.append(f"{sp}.target_card_ids: 不能包含起始卡 {source_cid}")
                target_cids = [c for c in seq["target_card_ids"] if _is_int(c) and c in catalog.card_ids]
        if "wait_turns" in seq and (not _is_int(seq["wait_turns"]) or not 0 <= seq["wait_turns"] <= 6):
            errors.append(f"{sp}.wait_turns: 必须是 0–6 的整数")
        if "wait_after_success" in seq and type(seq["wait_after_success"]) is not bool:
            errors.append(f"{sp}.wait_after_success: 必须是布尔值")
        if "target_policy" in seq and seq["target_policy"] not in VALID_TARGET_POLICIES:
            errors.append(f"{sp}.target_policy: 无效后续卡策略 {seq['target_policy']!r}")
        for cf_key in ("source_custom_filter", "target_custom_filter"):
            if cf_key in seq:
                cf_val = seq[cf_key]
                if not isinstance(cf_val, str) or cf_val not in VALID_CUSTOM_FILTERS:
                    errors.append(f"{sp}.{cf_key}: 无效定制过滤 {cf_val!r}")

        has_before_or_after = step_has_drinks and not target_cids
        has_waiting_drinks = False
        if "drinks" in seq:
            drinks_cfg = seq["drinks"]
            if not isinstance(drinks_cfg, dict) or set(drinks_cfg) - {"before", "after", "waiting", "targets"}:
                errors.append(f"{sp}.drinks: 格式无效")
            else:
                for slot in ("before", "after", "waiting"):
                    if slot in drinks_cfg:
                        errors.extend(_validate_id_list(drinks_cfg[slot], catalog.drink_ids, path=f"{sp}.drinks.{slot}", label="drink_id"))
                if isinstance(drinks_cfg.get("before"), list) and drinks_cfg["before"]:
                    has_before_or_after = True
                if isinstance(drinks_cfg.get("after"), list) and drinks_cfg["after"]:
                    has_before_or_after = True
                if isinstance(drinks_cfg.get("waiting"), list) and drinks_cfg["waiting"]:
                    has_waiting_drinks = True
                if "targets" in drinks_cfg:
                    per_target = drinks_cfg["targets"]
                    if not isinstance(per_target, dict):
                        errors.append(f"{sp}.drinks.targets: 必须是对象")
                    else:
                        valid_targets = {str(c) for c in target_cids}
                        for tkey, tval in per_target.items():
                            if tkey not in valid_targets:
                                errors.append(f"{sp}.drinks.targets.{tkey}: 不在目标卡列表中")
                                continue
                            if not isinstance(tval, dict) or set(tval) - {"before", "after"}:
                                errors.append(f"{sp}.drinks.targets.{tkey}: 格式无效")
                                continue
                            for slot in ("before", "after"):
                                if slot in tval:
                                    errors.extend(_validate_id_list(
                                        tval[slot], catalog.drink_ids,
                                        path=f"{sp}.drinks.targets.{tkey}.{slot}", label="drink_id",
                                    ))

        if "pull_source" in seq and seq["pull_source"] is not None:
            ps = seq["pull_source"]
            psp = f"{sp}.pull_source"
            if not isinstance(ps, dict):
                errors.append(f"{psp}: 必须是对象或 null")
            else:
                unknown_ps = set(ps) - VALID_PULL_SOURCE_KEYS
                if unknown_ps:
                    errors.append(f"{psp}: 含不支持的字段 {sorted(unknown_ps)}")
                raw_ps_drinks = ps.get("drink_ids", []) if "drink_ids" in ps else []
                if "drink_ids" in ps:
                    errors.extend(_validate_id_list(
                        ps["drink_ids"], catalog.drink_ids, path=f"{psp}.drink_ids", label="drink_id",
                    ))
                raw_ps_conds = ps.get("conditions", []) if "conditions" in ps else []
                if "conditions" in ps:
                    if not isinstance(ps["conditions"], list):
                        errors.append(f"{psp}.conditions: conditions 必须是数组")
                    else:
                        errors.extend(_validate_conditions_list(ps["conditions"], path=f"{psp}.conditions"))
                raw_ps_room = ps.get("make_hand_room", False) if "make_hand_room" in ps else False
                if "make_hand_room" in ps and type(ps["make_hand_room"]) is not bool:
                    errors.append(f"{psp}.make_hand_room: 必须是布尔值")

                has_ps_drinks = isinstance(raw_ps_drinks, list) and len(raw_ps_drinks) > 0
                has_ps_conds = isinstance(raw_ps_conds, list) and len(raw_ps_conds) > 0
                has_ps_room = raw_ps_room is True
                if (has_ps_conds or has_ps_room) and not has_ps_drinks:
                    errors.append(f"{psp}.drink_ids: 配置缺起始卡用饮条件或满5张先腾空位时至少需要 1 瓶饮料")
                if (has_ps_drinks or has_ps_conds or has_ps_room) and not target_cids:
                    errors.append(f"{psp}: 没有后续卡的编排不能配置缺起始卡用饮")

        if source_cid is not None:
            if source_cid in seen_sources:
                errors.append(f"{sp}: 重复起始卡 card_id={source_cid}（同一起始卡仅允许一条编排）")
            else:
                seen_sources.add(source_cid)
            if not target_cids and has_waiting_drinks:
                errors.append(f"{sp}: 没有后续卡的编排不能设置等待用饮")
            if not target_cids and not has_before_or_after:
                errors.append(f"{sp}: 空的出牌编排（至少需要后续卡或前置/后置用饮）")
        if source_cid is not None and target_cids:
            graph.setdefault(source_cid, []).extend(target_cids)

    visited: set[int] = set()
    visiting: set[int] = set()

    def _visit(node: int) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for nxt in graph.get(node, ()):
            if _visit(nxt):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    for node in graph:
        if _visit(node):
            errors.append(f"{path}: 出牌编排之间不能形成循环编排")
            break
    return errors


def _validate_battle(battle: Any, catalog: StrategyCatalog, *, path: str) -> list[str]:
    if not isinstance(battle, dict):
        return [f"{path}: 必须是对象"]
    errors: list[str] = []
    if "priority_card_ids" not in battle:
        errors.append(f"{path}.priority_card_ids: 缺少必填字段")
    else:
        errors.extend(_validate_id_list(battle["priority_card_ids"], catalog.card_ids, path=f"{path}.priority_card_ids", label="card_id"))
    if "priority_values" in battle:
        raw_pvals = battle["priority_values"]
        if not isinstance(raw_pvals, dict):
            errors.append(f"{path}.priority_values: 必须是对象")
        else:
            for key, val in raw_pvals.items():
                cid = _parse_canonical_positive_int_key(key)
                if cid is None:
                    errors.append(f"{path}.priority_values.{key}: 键必须是整数 card_id")
                    continue
                if cid not in catalog.card_ids:
                    errors.append(f"{path}.priority_values.{key}: 无效 card_id")
                    continue
                if not _is_number(val) or float(val) < 0:
                    errors.append(f"{path}.priority_values.{key}: 必须是非负数字")
    if "unknown_priority" in battle and (not _is_number(battle["unknown_priority"]) or float(battle["unknown_priority"]) < 0):
        errors.append(f"{path}.unknown_priority: 必须是非负数字")
    if "unconfigured_card_policy" in battle and battle["unconfigured_card_policy"] not in VALID_UNCONFIGURED_POLICIES:
        errors.append(f"{path}.unconfigured_card_policy: 无效策略 {battle['unconfigured_card_policy']!r}")
    if "unconfigured_card_preference" in battle:
        pref = battle["unconfigured_card_preference"]
        if not isinstance(pref, dict):
            errors.append(f"{path}.unconfigured_card_preference: 必须是对象")
        else:
            if set(pref) - {"mode", "early", "late", "remaining_turns_lte", "prefer_upgraded"}:
                errors.append(f"{path}.unconfigured_card_preference: 含不支持字段")
            if pref.get("mode", "none") not in ("none", "mental", "active", "remaining_turns"):
                errors.append(f"{path}.unconfigured_card_preference.mode: 无效值")
            if pref.get("early", "mental") not in ("none", "mental", "active"):
                errors.append(f"{path}.unconfigured_card_preference.early: 无效值")
            if pref.get("late", "active") not in ("none", "mental", "active"):
                errors.append(f"{path}.unconfigured_card_preference.late: 无效值")
            if "remaining_turns_lte" in pref and (not _is_int(pref["remaining_turns_lte"]) or not 1 <= pref["remaining_turns_lte"] <= 99):
                errors.append(f"{path}.unconfigured_card_preference.remaining_turns_lte: 必须是 1–99 整数")
            if "prefer_upgraded" in pref and type(pref["prefer_upgraded"]) is not bool:
                errors.append(f"{path}.unconfigured_card_preference.prefer_upgraded: 必须是布尔值")
    for list_field in ("no_extra_turn_card_ids", "hold_priority_card_ids"):
        if list_field in battle:
            errors.extend(_validate_id_list(battle[list_field], catalog.card_ids, path=f"{path}.{list_field}", label="card_id"))
    if "hold_priority_ordered" in battle and type(battle["hold_priority_ordered"]) is not bool:
        errors.append(f"{path}.hold_priority_ordered: 必须是布尔值")
    if "prefer_customized" in battle and type(battle["prefer_customized"]) is not bool:
        errors.append(f"{path}.prefer_customized: 必须是布尔值")
    if "early_deck_compression" in battle:
        edc = battle["early_deck_compression"]
        if not isinstance(edc, dict):
            errors.append(f"{path}.early_deck_compression: 必须是对象")
        else:
            unknown_edc = set(edc) - VALID_EARLY_COMPRESSION_KEYS
            if unknown_edc:
                errors.append(f"{path}.early_deck_compression: 含不支持字段 {sorted(unknown_edc)}")
            if "enabled" in edc and type(edc["enabled"]) is not bool:
                errors.append(f"{path}.early_deck_compression.enabled: 必须是布尔值")
            if "min_remaining_turns" in edc:
                mrt = edc["min_remaining_turns"]
                if not _is_int(mrt) or not 2 <= mrt <= 12:
                    errors.append(f"{path}.early_deck_compression.min_remaining_turns: 必须是 2–12 的整数")
            if "scope" in edc:
                scope = edc["scope"]
                if not isinstance(scope, str) or scope not in VALID_COMPRESSION_SCOPES:
                    errors.append(f"{path}.early_deck_compression.scope: 无效作用范围 {scope!r}")
            if "priority" in edc and edc["priority"] is not None:
                edc_prio = edc["priority"]
                if not _is_number(edc_prio) or float(edc_prio) < 0:
                    errors.append(f"{path}.early_deck_compression.priority: 必须是非负数字或 null")
            if "prioritize_safe_extra_play" in edc and type(edc["prioritize_safe_extra_play"]) is not bool:
                errors.append(f"{path}.early_deck_compression.prioritize_safe_extra_play: 必须是布尔值")
            if "exclude_card_ids" in edc:
                errors.extend(_validate_id_list(
                    edc["exclude_card_ids"], catalog.card_ids,
                    path=f"{path}.early_deck_compression.exclude_card_ids", label="card_id",
                ))

    card_rules = battle.get("card_rules", [])
    if not isinstance(card_rules, list):
        errors.append(f"{path}.card_rules: 必须是数组")
    else:
        for idx, rule in enumerate(card_rules):
            rp = f"{path}.card_rules[{idx}]"
            if not isinstance(rule, dict):
                errors.append(f"{rp}: 必须是对象")
                continue
            cid = rule.get("card_id")
            cid_valid = _is_int(cid) and cid in catalog.card_ids
            if not cid_valid:
                errors.append(f"{rp}.card_id: 无效 card_id {cid!r}")
            if "priority_boost" in rule and rule["priority_boost"] is not None and not _is_number(rule["priority_boost"]):
                errors.append(f"{rp}.priority_boost: 必须是数字")
            if "priority_override" in rule and rule["priority_override"] is not None:
                if not _is_number(rule["priority_override"]) or float(rule["priority_override"]) < 0:
                    errors.append(f"{rp}.priority_override: 必须是非负数字或 null")
            if "max_uses_per_battle" in rule and rule["max_uses_per_battle"] is not None:
                if not _is_int(rule["max_uses_per_battle"]) or rule["max_uses_per_battle"] < 1:
                    errors.append(f"{rp}.max_uses_per_battle: 必须是正整数或 null")
            if "gate" in rule and rule["gate"] is not None and type(rule["gate"]) is not bool:
                errors.append(f"{rp}.gate: 必须是布尔值或 null")
            if "custom_filter" in rule:
                cf = rule["custom_filter"]
                if not isinstance(cf, str) or cf not in VALID_CUSTOM_FILTERS:
                    errors.append(f"{rp}.custom_filter: 无效定制过滤 {cf!r}")
            if "min_custom_count" in rule and rule["min_custom_count"] is not None:
                mcc = rule["min_custom_count"]
                if not _is_int(mcc) or not 1 <= mcc <= 3:
                    errors.append(f"{rp}.min_custom_count: 必须是 1–3 的整数或 null")
            if "custom_option_ids" in rule:
                raw_opt_ids = rule["custom_option_ids"]
                if not isinstance(raw_opt_ids, list):
                    errors.append(f"{rp}.custom_option_ids: 必须是整数 option_id 数组")
                elif raw_opt_ids:
                    valid_opt_map = catalog.custom_option_max_by_card_id.get(cid) if cid_valid else None
                    if cid_valid and valid_opt_map is None:
                        errors.append(f"{rp}.custom_option_ids: card_id={cid} 不在可定制卡牌目录中")
                    else:
                        seen_opts: set[int] = set()
                        for oidx, oid in enumerate(raw_opt_ids):
                            if not _is_int(oid) or (valid_opt_map is not None and oid not in valid_opt_map):
                                errors.append(f"{rp}.custom_option_ids[{oidx}]: 无效定制项 ID {oid!r}")
                                continue
                            if oid in seen_opts:
                                errors.append(f"{rp}.custom_option_ids[{oidx}]: 重复定制项 ID {oid}")
                            seen_opts.add(oid)
            for hand_field in ("hand_contains_card_ids", "hand_excludes_card_ids"):
                if hand_field in rule:
                    errors.extend(_validate_id_list(
                        rule[hand_field], catalog.card_ids,
                        path=f"{rp}.{hand_field}", label="card_id",
                    ))
            errors.extend(_validate_conditions_list(rule.get("conditions", []), path=f"{rp}.conditions"))

    if "play_sequences" in battle:
        errors.extend(_validate_play_sequences(battle["play_sequences"], catalog, path=f"{path}.play_sequences"))
    return errors


def _validate_acquisition(acquisition: Any, catalog: StrategyCatalog, *, path: str) -> list[str]:
    if not isinstance(acquisition, dict):
        return [f"{path}: 必须是对象"]
    errors: list[str] = []
    if "preferred_card_ids" in acquisition:
        errors.extend(_validate_id_list(
            acquisition["preferred_card_ids"], catalog.card_ids, path=f"{path}.preferred_card_ids", label="card_id",
        ))
    if "swap_out_card_ids" in acquisition:
        errors.extend(_validate_id_list(
            acquisition["swap_out_card_ids"], catalog.card_ids, path=f"{path}.swap_out_card_ids", label="card_id",
        ))
    if "auto_clear_trouble" in acquisition and type(acquisition["auto_clear_trouble"]) is not bool:
        errors.append(f"{path}.auto_clear_trouble: 必须是布尔值")
    if "swap_out_upgrade_policy" in acquisition:
        swap_policy = acquisition["swap_out_upgrade_policy"]
        if not isinstance(swap_policy, str) or swap_policy not in VALID_SWAP_OUT_UPGRADE_POLICIES:
            errors.append(f"{path}.swap_out_upgrade_policy: 无效换出强化卡策略 {swap_policy!r}")
    if "swap_out_options" in acquisition:
        opts = acquisition["swap_out_options"]
        if not isinstance(opts, dict):
            errors.append(f"{path}.swap_out_options: 必须是对象")
        else:
            for key, rule in opts.items():
                try:
                    cid = int(key)
                except (TypeError, ValueError):
                    errors.append(f"{path}.swap_out_options.{key}: 键必须是整数 card_id")
                    continue
                if cid not in catalog.card_ids:
                    errors.append(f"{path}.swap_out_options.{key}: 无效 card_id")
                    continue
                if not isinstance(rule, dict):
                    errors.append(f"{path}.swap_out_options.{key}: 值必须是对象")
                    continue
                for bkey in ("prefer_uncustomized", "allow_customized"):
                    if bkey in rule and type(rule[bkey]) is not bool:
                        errors.append(f"{path}.swap_out_options.{key}.{bkey}: 必须是布尔值")
                if "upgrade_preference" in rule:
                    upref = rule["upgrade_preference"]
                    if not isinstance(upref, str) or upref not in VALID_SWAP_OUT_CARD_UPGRADE_PREFS:
                        errors.append(f"{path}.swap_out_options.{key}.upgrade_preference: 无效强化偏好 {upref!r}")
    customizations = acquisition.get("customizations", [])
    if not isinstance(customizations, list):
        errors.append(f"{path}.customizations: 必须是数组")
    else:
        seen_cids: set[int] = set()
        for idx, entry in enumerate(customizations):
            cp = f"{path}.customizations[{idx}]"
            if not isinstance(entry, dict):
                errors.append(f"{cp}: 必须是对象")
                continue
            cid = entry.get("card_id")
            if not _is_int(cid) or cid not in catalog.card_ids:
                errors.append(f"{cp}.card_id: 无效 card_id {cid!r}")
                continue
            if cid in seen_cids:
                errors.append(f"{cp}.card_id: 重复定制卡牌 {cid}")
            seen_cids.add(cid)
            if "protect_from_swap_out" in entry and type(entry["protect_from_swap_out"]) is not bool:
                errors.append(f"{cp}.protect_from_swap_out: 必须是布尔值")
            raw_opts = entry.get("options", [])
            if raw_opts:
                _, opt_errors = catalog.resolve_custom_options(cid, raw_opts)
                errors.extend(f"{cp}: {err}" for err in opt_errors)
            elif not isinstance(raw_opts, (list, dict)):
                errors.append(f"{cp}.options: 必须是数组或对象")
    return errors


def _validate_drinks(drinks: Any, catalog: StrategyCatalog, *, path: str) -> list[str]:
    if not isinstance(drinks, dict):
        return [f"{path}: 必须是对象"]
    errors: list[str] = []
    for field in ("preferred_drink_ids", "keep_drink_ids", "shop_buy_drink_ids", "disabled_drink_ids"):
        if field in drinks:
            errors.extend(_validate_id_list(drinks[field], catalog.drink_ids, path=f"{path}.{field}", label="drink_id"))
    if "drink_limits" in drinks:
        raw_limits = drinks["drink_limits"]
        if not isinstance(raw_limits, dict):
            errors.append(f"{path}.drink_limits: 必须是对象")
        else:
            for raw_key, entry in raw_limits.items():
                ep = f"{path}.drink_limits.{raw_key}"
                did = _parse_canonical_drink_id_key(raw_key)
                if did is None:
                    errors.append(f"{ep}: 键必须是规范正十进制整数 drink_id 字符串")
                    continue
                if did not in catalog.drink_ids:
                    errors.append(f"{ep}: 无效 drink_id {did}")
                    continue
                if not isinstance(entry, dict):
                    errors.append(f"{ep}: 值必须是对象")
                    continue
                unknown_fields = set(entry) - VALID_DRINK_LIMIT_FIELDS
                if unknown_fields:
                    errors.append(f"{ep}: 含不支持的字段 {sorted(unknown_fields)}")
                if "max" in entry and entry["max"] is not None:
                    max_val = entry["max"]
                    if not _is_int(max_val) or not 1 <= max_val <= 4:
                        errors.append(f"{ep}.max: 必须是 1..4 整数或 null")
                if "pre_battle2_max" in entry and entry["pre_battle2_max"] is not None:
                    pre_val = entry["pre_battle2_max"]
                    if not _is_int(pre_val) or not 0 <= pre_val <= 4:
                        errors.append(f"{ep}.pre_battle2_max: 必须是 0..4 整数或 null")
    if "first_battle_policy" in drinks:
        fbp = drinks["first_battle_policy"]
        if not isinstance(fbp, dict):
            errors.append(f"{path}.first_battle_policy: 必须是对象")
        else:
            if "enabled" in fbp and type(fbp["enabled"]) is not bool:
                errors.append(f"{path}.first_battle_policy.enabled: 必须是布尔值")
            for k in ("max_uses", "unconfigured_max_uses"):
                if k in fbp and (not _is_int(fbp[k]) or not -1 <= fbp[k] <= 4):
                    errors.append(f"{path}.first_battle_policy.{k}: 必须是 -1..4 整数")
    if "default_timing" in drinks:
        dt = drinks["default_timing"]
        if not isinstance(dt, dict):
            errors.append(f"{path}.default_timing: 必须是对象")
        else:
            mode = dt.get("mode")
            if mode not in ("never", "first_turn", "remaining_turn"):
                errors.append(f"{path}.default_timing.mode: 无效模式 {mode!r}")
            elif mode == "remaining_turn":
                turn = dt.get("turn")
                if not _is_int(turn) or not 1 <= turn <= 99:
                    errors.append(f"{path}.default_timing.turn: 必须是 1–99 整数")
    battle_rules = drinks.get("battle_rules", [])
    if not isinstance(battle_rules, list):
        errors.append(f"{path}.battle_rules: 必须是数组")
    else:
        seen_rids: set[str] = set()
        for idx, rule in enumerate(battle_rules):
            rp = f"{path}.battle_rules[{idx}]"
            if not isinstance(rule, dict):
                errors.append(f"{rp}: 必须是对象")
                continue
            rid = rule.get("id")
            if not isinstance(rid, str) or not rid.strip():
                errors.append(f"{rp}.id: 必须是非空字符串")
            elif rid in seen_rids:
                errors.append(f"{rp}.id: 重复饮料规则 ID {rid!r}")
            else:
                seen_rids.add(rid)
            did = rule.get("drink_id")
            if not _is_int(did) or did not in catalog.drink_ids:
                errors.append(f"{rp}.drink_id: 无效 drink_id {did!r}")
            trigger = rule.get("trigger")
            if trigger not in VALID_DRINK_TRIGGERS:
                errors.append(f"{rp}.trigger: 无效触发时机 {trigger!r}")
            elif trigger == "remaining_turn":
                turn = rule.get("turn")
                conds = rule.get("conditions", [])
                has_turn_cond = isinstance(conds, list) and any(
                    isinstance(c, dict) and c.get("metric") == "remaining_turns" for c in conds
                )
                if turn is None and not has_turn_cond:
                    errors.append(f"{rp}.turn: remaining_turn 触发必须提供 turn 或 remaining_turns 条件")
                elif turn is not None and (not _is_int(turn) or not 1 <= turn <= 99):
                    errors.append(f"{rp}.turn: 必须是 1–99 整数")
            elif trigger == "hud_condition":
                conds = rule.get("conditions")
                if conds is None or (isinstance(conds, list) and not conds):
                    errors.append(f"{rp}.conditions: hud_condition 触发至少需要 1 条战斗条件")
            for bkey in ("first_battle_enabled", "second_battle_enabled", "follow_default"):
                if bkey in rule and type(rule[bkey]) is not bool:
                    errors.append(f"{rp}.{bkey}: 必须是布尔值")
            if "first_battle_max_uses" in rule and (not _is_int(rule["first_battle_max_uses"]) or not -1 <= rule["first_battle_max_uses"] <= 4):
                errors.append(f"{rp}.first_battle_max_uses: 必须是 -1..4 整数")
            errors.extend(_validate_conditions_list(rule.get("conditions", []), path=f"{rp}.conditions"))
            if "retrieve_card_ids" in rule:
                errors.extend(_validate_id_list(
                    rule["retrieve_card_ids"], catalog.card_ids, path=f"{rp}.retrieve_card_ids", label="card_id",
                ))
            if "hand_contains_card_ids" in rule:
                errors.extend(_validate_id_list(
                    rule["hand_contains_card_ids"], catalog.card_ids,
                    path=f"{rp}.hand_contains_card_ids", label="card_id",
                ))
            if "hand_excludes_card_ids" in rule:
                errors.extend(_validate_id_list(
                    rule["hand_excludes_card_ids"], catalog.card_ids,
                    path=f"{rp}.hand_excludes_card_ids", label="card_id",
                ))
            if "min_playable_cards" in rule and rule["min_playable_cards"] is not None:
                mpc = rule["min_playable_cards"]
                if not _is_int(mpc) or mpc < 1:
                    errors.append(f"{rp}.min_playable_cards: 必须是正整数或 null")
            if "max_uses_per_turn" in rule and rule["max_uses_per_turn"] is not None:
                mut = rule["max_uses_per_turn"]
                if not _is_int(mut) or mut < 1:
                    errors.append(f"{rp}.max_uses_per_turn: 必须是正整数或 null")
            if "make_hand_room" in rule and type(rule["make_hand_room"]) is not bool:
                errors.append(f"{rp}.make_hand_room: 必须是布尔值")
    return errors


def validate_profession_strategy(
    prof_cfg: Any, *, catalog: Optional[StrategyCatalog] = None, catalog_root: Optional[Path | str] = None, path: str = "profession",
) -> list[str]:
    """校验单个职业策略对象（供全文件校验与分享包校验共用）。"""
    cat = catalog if catalog is not None else load_catalog(catalog_root)
    if not isinstance(prof_cfg, dict):
        return [f"{path}: 必须是对象"]
    errors: list[str] = []
    for section in ("schedule", "battle", "acquisition", "drinks"):
        if section not in prof_cfg:
            errors.append(f"{path}.{section}: 缺少必填分区")
    if "schedule" in prof_cfg:
        errors.extend(_validate_schedule(prof_cfg["schedule"], path=f"{path}.schedule"))
    if "battle" in prof_cfg:
        errors.extend(_validate_battle(prof_cfg["battle"], cat, path=f"{path}.battle"))
    if "acquisition" in prof_cfg:
        errors.extend(_validate_acquisition(prof_cfg["acquisition"], cat, path=f"{path}.acquisition"))
    if "drinks" in prof_cfg:
        errors.extend(_validate_drinks(prof_cfg["drinks"], cat, path=f"{path}.drinks"))
    return errors


def validate_strategy_v2(
    data: Any, *, catalog: Optional[StrategyCatalog] = None, catalog_root: Optional[Path | str] = None,
) -> list[str]:
    """严格校验完整 strategy_v2.json，返回所有错误列表（空列表表示通过）。"""
    cat = catalog if catalog is not None else load_catalog(catalog_root)
    if not isinstance(data, dict):
        return ["strategy_v2: 顶层必须是 JSON 对象"]
    errors: list[str] = []
    version = data.get("schema_version")
    if not _is_int(version) or version != SCHEMA_VERSION:
        errors.append(f"schema_version 必须为整数 {SCHEMA_VERSION}，实际为 {version!r}")
    professions = data.get("professions")
    if not isinstance(professions, dict):
        return errors + ["professions 必须是对象"]
    missing = [p for p in PROFESSIONS if p not in professions]
    if missing:
        errors.append(f"professions 缺少必需职业: {missing}")
    extra = [p for p in professions if p not in PROFESSIONS]
    if extra:
        errors.append(f"professions 含未知职业: {extra}")
    for prof in PROFESSIONS:
        if prof in professions:
            errors.extend(validate_profession_strategy(professions[prof], catalog=cat, path=f"professions.{prof}"))
    return errors


def extract_required_hud_metrics(profession_cfg: Any) -> set[str]:
    """静态扫描策略引用的 HUD 指标集合；无 HUD 条件时返回空集（0 额外采样开销）。"""
    metrics: set[str] = set()

    def _collect_conditions(conditions: Any) -> None:
        if not isinstance(conditions, list):
            return
        for cond in conditions:
            if isinstance(cond, dict):
                metric = cond.get("metric")
                if isinstance(metric, str) and metric:
                    metrics.add(metric)

    def _collect_rules(rules: Any) -> None:
        if not isinstance(rules, list):
            return
        for rule in rules:
            if isinstance(rule, dict):
                if "conditions" in rule:
                    _collect_conditions(rule.get("conditions"))
                elif "metric" in rule:
                    metric = rule.get("metric")
                    if isinstance(metric, str) and metric:
                        metrics.add(metric)
                pull_source = rule.get("pull_source")
                if isinstance(pull_source, dict):
                    _collect_conditions(pull_source.get("conditions"))

    def _collect_profession(cfg: Any) -> None:
        if not isinstance(cfg, dict):
            return
        battle = cfg.get("battle")
        if isinstance(battle, dict):
            _collect_rules(battle.get("card_rules"))
            _collect_rules(battle.get("play_sequences"))
        drinks = cfg.get("drinks")
        if isinstance(drinks, dict):
            _collect_rules(drinks.get("battle_rules"))

    if isinstance(profession_cfg, list):
        _collect_rules(profession_cfg)
        return metrics
    if not isinstance(profession_cfg, dict):
        return metrics
    if "professions" in profession_cfg and isinstance(profession_cfg["professions"], dict):
        for prof_data in profession_cfg["professions"].values():
            _collect_profession(prof_data)
    else:
        _collect_profession(profession_cfg)
    return metrics


def _atomic_write_bytes(path: Path, raw_bytes: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}"
    tmp = path.with_suffix(path.suffix + f".{token}.tmp")
    try:
        with open(tmp, "wb") as file:
            file.write(raw_bytes)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_bytes(path, text.encode("utf-8"))


def _resolve_defaults_path(root: Path, defaults_path: Optional[Path | str] = None) -> Path:
    if defaults_path is not None:
        return Path(defaults_path)
    candidate = root / DEFAULT_STRATEGY_V2_REL_PATH
    if candidate.is_file():
        return candidate
    return _EXT_DIR / "defaults" / "strategy_v2.json"


def ensure_strategy_v2(
    root: Path | str,
    *,
    defaults_path: Optional[Path | str] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """确保 config/hif/strategy_v2.json 存在；若发现旧 v1 配置，先原样归档至 backup/legacy_v1_<ts>/（保留已有 v2）。"""
    root_path = Path(root).resolve()
    config_dir = root_path / "config" / "hif"
    strategy_path = root_path / STRATEGY_V2_REL_PATH
    strategy_exists = strategy_path.is_file()
    legacy_found = [
        name for name in LEGACY_V1_FILENAMES if (config_dir / name).is_file()
    ]
    if strategy_exists and not legacy_found:
        return {"status": "existing", "strategy_path": str(strategy_path), "archived": False, "metadata": None}

    default_bytes: Optional[bytes] = None
    if not strategy_exists:
        src_defaults = _resolve_defaults_path(root_path, defaults_path)
        if src_defaults.is_file():
            raw_bytes = src_defaults.read_bytes()
            json.loads(raw_bytes.decode("utf-8-sig"))
            default_bytes = raw_bytes
        else:
            default_bytes = (json.dumps(blank_strategy_v2(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    if not legacy_found:
        assert default_bytes is not None
        _atomic_write_bytes(strategy_path, default_bytes)
        logger.info(f"HIF 策略配置: 已初始化默认配置 {strategy_path}")
        return {"status": "initialized", "strategy_path": str(strategy_path), "archived": False, "metadata": None}

    timestamp_dt = now or datetime.now()
    ts_str = timestamp_dt.strftime("%Y%m%d_%H%M%S")
    backup_root = root_path / "backup"
    archive_dir = backup_root / f"legacy_v1_{ts_str}"
    suffix = 1
    while archive_dir.exists():
        archive_dir = backup_root / f"legacy_v1_{ts_str}_{suffix}"
        suffix += 1
    archive_dir.mkdir(parents=True, exist_ok=True)

    archived_files: list[str] = []
    for name in legacy_found:
        src = config_dir / name
        dst = archive_dir / name
        shutil.copy2(src, dst)
        if dst.stat().st_size != src.stat().st_size:
            raise OSError(f"归档校验失败: {src} -> {dst}")
        archived_files.append(name)

    # 仅在 strategy_v2.json 不存在时写入默认模板，已有 v2 保持原样不覆写。
    if not strategy_exists:
        assert default_bytes is not None
        _atomic_write_bytes(strategy_path, default_bytes)
    rel_dir = archive_dir.relative_to(root_path).as_posix()
    metadata = {
        "schema_version": SCHEMA_VERSION,
        "archived_at": timestamp_dt.isoformat(timespec="seconds"),
        "legacy_files": archived_files,
        "archive_dir": str(archive_dir),
        "archive_rel_dir": rel_dir,
        "strategy_path": STRATEGY_V2_REL_PATH.as_posix(),
    }
    _atomic_write_json(root_path / ARCHIVE_MARKER_REL_PATH, metadata)
    for name in archived_files:
        try:
            (config_dir / name).unlink()
        except OSError as exc:
            logger.warning(f"HIF 策略配置: 移除已归档旧文件失败 {name}: {exc!r}")

    if strategy_exists:
        logger.warning(
            f"HIF 策略配置: 检测到旧版策略 {archived_files}，已原样归档至 {rel_dir}（保留已有 strategy_v2.json）"
        )
        status = "archived_existing"
    else:
        logger.warning(
            f"HIF 策略配置: 检测到旧版策略 {archived_files}，已原样归档至 {rel_dir} 并生成默认 strategy_v2.json"
        )
        status = "archived_and_initialized"
    return {
        "status": status,
        "strategy_path": str(strategy_path),
        "archived": True,
        "metadata": metadata,
    }


def read_legacy_archive_marker(root: Path | str) -> Optional[dict[str, Any]]:
    """读取旧 v1 归档横幅元数据；不存在或损坏时返回 None。"""
    marker_path = Path(root) / ARCHIVE_MARKER_REL_PATH
    if not marker_path.is_file():
        return None
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _normalize_share_modules(modules: Iterable[str]) -> list[str]:
    chosen = list(dict.fromkeys(modules))
    unknown = [m for m in chosen if m not in ALL_SHARE_MODULES]
    if unknown:
        raise ValueError(f"包含未知分享模块: {unknown}")
    missing_req = [m for m in REQUIRED_SHARE_MODULES if m not in chosen]
    if missing_req:
        raise ValueError(f"分享模块必须包含必选模块 {list(REQUIRED_SHARE_MODULES)}，缺少 {missing_req}")
    return [m for m in ALL_SHARE_MODULES if m in chosen]


def read_priority_value(battle: Any, card_id: int, fallback_index: int) -> int | float:
    """读取单张卡的有效基础优先级；priority_values 命中有效非负数时返回归一化值，否则回退 fallback_index。"""
    if isinstance(battle, dict) and _is_int(card_id):
        raw_pvals = battle.get("priority_values")
        if isinstance(raw_pvals, dict):
            raw_val = raw_pvals.get(str(card_id))
            if _is_number(raw_val) and float(raw_val) >= 0:
                return _normalize_priority_number(raw_val)
    return fallback_index


def normalize_priority_values(battle: Any) -> dict[str, int | float]:
    """归一化 battle.priority_values：仅保留 priority_card_ids 键；全等于 0..N-1（容差 1e-9）时省略，否则全量显式写出。"""
    if not isinstance(battle, dict):
        return {}
    if "priority_values" in battle and not isinstance(battle["priority_values"], dict):
        return {}
    raw_ids = battle.get("priority_card_ids")
    if not isinstance(raw_ids, list):
        battle.pop("priority_values", None)
        return {}
    resolved: list[tuple[int, int, int | float]] = []
    seen: set[int] = set()
    for idx, cid in enumerate(raw_ids):
        if not _is_int(cid) or cid in seen:
            continue
        seen.add(cid)
        resolved.append((idx, cid, read_priority_value(battle, cid, idx)))
    if not resolved or all(abs(float(val) - idx) <= _PRIORITY_VALUE_EPS for idx, _cid, val in resolved):
        battle.pop("priority_values", None)
        return {}
    cleaned = {str(cid): val for _idx, cid, val in resolved}
    battle["priority_values"] = cleaned
    return cleaned


def sort_priority_cards_by_values(battle: Any) -> dict[str, int | float]:
    """按 (有效基础优先级, 原出现顺序) 稳定升序重排 battle.priority_card_ids 并归一化 priority_values。"""
    if not isinstance(battle, dict):
        return {}
    if "priority_values" in battle and not isinstance(battle["priority_values"], dict):
        return {}
    raw_ids = battle.get("priority_card_ids")
    if not isinstance(raw_ids, list):
        battle.pop("priority_values", None)
        return {}
    indexed: list[tuple[float, int, int, int | float]] = []
    seen: set[int] = set()
    for orig_idx, cid in enumerate(raw_ids):
        if not _is_int(cid) or cid in seen:
            continue
        seen.add(cid)
        val = read_priority_value(battle, cid, orig_idx)
        indexed.append((float(val), orig_idx, cid, val))
    indexed.sort(key=lambda item: (item[0], item[1]))
    battle["priority_card_ids"] = [cid for _fval, _orig_idx, cid, _val in indexed]
    if indexed:
        battle["priority_values"] = {str(cid): val for _fval, _orig_idx, cid, val in indexed}
    return normalize_priority_values(battle)


def normalize_drink_limits(drinks: Any) -> dict[str, Any]:
    """清理 drinks.drink_limits 中的 null 子字段与空条目；若整体为空则省略该键。"""
    if not isinstance(drinks, dict) or "drink_limits" not in drinks:
        return {}
    raw_limits = drinks["drink_limits"]
    if not isinstance(raw_limits, dict):
        return {}
    cleaned_map: dict[str, Any] = {}
    for raw_key, entry in raw_limits.items():
        if not isinstance(entry, dict):
            cleaned_map[raw_key] = entry
            continue
        cleaned_entry = {
            k: v
            for k, v in entry.items()
            if not (k in VALID_DRINK_LIMIT_FIELDS and v is None)
        }
        if cleaned_entry:
            cleaned_map[raw_key] = cleaned_entry
    if cleaned_map:
        drinks["drink_limits"] = cleaned_map
    else:
        drinks.pop("drink_limits", None)
    return cleaned_map


def normalize_schedule_optional_flags(schedule: Any) -> dict[str, Any]:
    """移除 schedule 中值为严格 False 的可选布尔开关（仅保留 True，绝不吞掉非布尔值）。"""
    if not isinstance(schedule, dict):
        return {}
    for key in SCHEDULE_OPTIONAL_BOOL_FLAGS:
        if schedule.get(key) is False:
            schedule.pop(key, None)
    return schedule


def default_early_deck_compression() -> dict[str, Any]:
    """返回早中期优先压缩牌库的默认规范对象。"""
    return {
        "enabled": False,
        "min_remaining_turns": DEFAULT_COMPRESSION_MIN_REMAINING_TURNS,
        "scope": DEFAULT_COMPRESSION_SCOPE,
    }


def _normalize_positive_int_id_list_field(obj: dict[str, Any], key: str) -> None:
    if key not in obj:
        return
    raw = obj[key]
    if isinstance(raw, list):
        if not raw:
            obj.pop(key, None)
        elif all(_is_int(item) and item > 0 for item in raw):
            obj[key] = list(dict.fromkeys(raw))


def _extract_sequence_target_ids(seq: dict[str, Any]) -> list[int]:
    source_cid = seq.get("source_card_id") if _is_int(seq.get("source_card_id")) else None
    if "target_card_ids" in seq:
        raw_targets = seq.get("target_card_ids")
        if isinstance(raw_targets, list):
            return list(dict.fromkeys(c for c in raw_targets if _is_int(c) and c > 0 and c != source_cid))
        return []
    raw_steps = seq.get("steps")
    if isinstance(raw_steps, list):
        cards = [
            step["card_id"]
            for step in raw_steps
            if isinstance(step, dict) and step.get("kind") == "card" and _is_int(step.get("card_id")) and step["card_id"] > 0
        ]
        if cards:
            src = source_cid if source_cid is not None else cards[0]
            return list(dict.fromkeys(c for c in cards[1:] if c != src))
    return []


def normalize_battle_optional_fields(battle: Any) -> dict[str, Any]:
    """归一化 battle 中 Schema v2 可选扩展字段（等于默认时省略，静默剥离遗留 decision_mode，绝不吞掉非法类型）。"""
    if not isinstance(battle, dict):
        return {}
    battle.pop("decision_mode", None)
    if battle.get("prefer_customized") is True:
        battle.pop("prefer_customized", None)
    if "early_deck_compression" in battle:
        raw_edc = battle["early_deck_compression"]
        if isinstance(raw_edc, dict) and not (set(raw_edc) - VALID_EARLY_COMPRESSION_KEYS):
            raw_enabled = raw_edc.get("enabled", False)
            raw_turns = raw_edc.get("min_remaining_turns", DEFAULT_COMPRESSION_MIN_REMAINING_TURNS)
            raw_scope = raw_edc.get("scope", DEFAULT_COMPRESSION_SCOPE)
            raw_priority = raw_edc.get("priority", None)
            raw_safe_ep = raw_edc.get("prioritize_safe_extra_play", DEFAULT_COMPRESSION_PRIORITIZE_SAFE_EXTRA_PLAY)
            raw_exclude = raw_edc.get("exclude_card_ids", [])
            priority_valid = raw_priority is None or (_is_number(raw_priority) and float(raw_priority) >= 0)
            safe_ep_valid = type(raw_safe_ep) is bool
            exclude_valid = isinstance(raw_exclude, list) and all(_is_int(c) and c > 0 for c in raw_exclude)
            if (
                type(raw_enabled) is bool
                and _is_int(raw_turns)
                and 2 <= raw_turns <= 12
                and isinstance(raw_scope, str)
                and raw_scope in VALID_COMPRESSION_SCOPES
                and priority_valid
                and safe_ep_valid
                and exclude_valid
            ):
                if not raw_enabled:
                    battle.pop("early_deck_compression", None)
                else:
                    norm_edc: dict[str, Any] = {
                        "enabled": True,
                        "min_remaining_turns": raw_turns,
                        "scope": raw_scope,
                    }
                    if raw_priority is not None:
                        norm_edc["priority"] = _normalize_priority_number(raw_priority)
                    if raw_safe_ep is False:
                        norm_edc["prioritize_safe_extra_play"] = False
                    if raw_exclude:
                        norm_edc["exclude_card_ids"] = list(dict.fromkeys(raw_exclude))
                    battle["early_deck_compression"] = norm_edc
    card_rules = battle.get("card_rules")
    if isinstance(card_rules, list):
        for rule in card_rules:
            if not isinstance(rule, dict):
                continue
            if rule.get("custom_filter") == "any":
                rule.pop("custom_filter", None)
            if "min_custom_count" in rule and rule["min_custom_count"] is None:
                rule.pop("min_custom_count", None)
            if "custom_option_ids" in rule and isinstance(rule["custom_option_ids"], list) and not rule["custom_option_ids"]:
                rule.pop("custom_option_ids", None)
            _normalize_positive_int_id_list_field(rule, "hand_contains_card_ids")
            _normalize_positive_int_id_list_field(rule, "hand_excludes_card_ids")
    sequences = battle.get("play_sequences")
    if isinstance(sequences, list):
        for seq in sequences:
            if not isinstance(seq, dict):
                continue
            for cf_key in ("source_custom_filter", "target_custom_filter"):
                if seq.get(cf_key) == "any":
                    seq.pop(cf_key, None)
            if "pull_source" in seq:
                raw_ps = seq["pull_source"]
                if raw_ps is None:
                    seq.pop("pull_source", None)
                elif isinstance(raw_ps, dict) and not (set(raw_ps) - VALID_PULL_SOURCE_KEYS):
                    raw_dids = raw_ps.get("drink_ids", []) if "drink_ids" in raw_ps else []
                    raw_conds = raw_ps.get("conditions", []) if "conditions" in raw_ps else []
                    raw_room = raw_ps.get("make_hand_room", False) if "make_hand_room" in raw_ps else False
                    dids_valid = isinstance(raw_dids, list) and all(_is_int(d) and d > 0 for d in raw_dids)
                    conds_valid = isinstance(raw_conds, list)
                    room_valid = type(raw_room) is bool
                    if dids_valid and conds_valid and room_valid:
                        dedup_dids = list(dict.fromkeys(raw_dids))
                        if not dedup_dids and not raw_conds and not raw_room:
                            seq.pop("pull_source", None)
                        elif dedup_dids and _extract_sequence_target_ids(seq):
                            norm_ps: dict[str, Any] = {
                                "drink_ids": dedup_dids,
                                "conditions": copy.deepcopy(raw_conds),
                            }
                            if raw_room:
                                norm_ps["make_hand_room"] = True
                            seq["pull_source"] = norm_ps
    return battle


def normalize_acquisition_optional_fields(acquisition: Any) -> dict[str, Any]:
    """清理 acquisition 中值为默认的可选换出强化策略与逐卡强化偏好（保留既有自定义布尔项，绝不吞掉非法值）。"""
    if not isinstance(acquisition, dict):
        return {}
    if acquisition.get("swap_out_upgrade_policy") == DEFAULT_SWAP_OUT_UPGRADE_POLICY:
        acquisition.pop("swap_out_upgrade_policy", None)
    raw_opts = acquisition.get("swap_out_options")
    if isinstance(raw_opts, dict):
        for key in list(raw_opts):
            rule = raw_opts[key]
            if not isinstance(rule, dict):
                continue
            if rule.get("upgrade_preference") == DEFAULT_SWAP_OUT_CARD_UPGRADE_PREF:
                rule.pop("upgrade_preference", None)
            if not rule and _parse_canonical_positive_int_key(key) is not None:
                raw_opts.pop(key, None)
    return acquisition


def normalize_drink_rule_optional_fields(drinks: Any) -> dict[str, Any]:
    """清理 drinks.battle_rules 中值为默认空列表/null/False 的可选手牌前提、满手腾空位与单回合限次字段。"""
    if not isinstance(drinks, dict):
        return {}
    rules = drinks.get("battle_rules")
    if isinstance(rules, list):
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            _normalize_positive_int_id_list_field(rule, "hand_contains_card_ids")
            _normalize_positive_int_id_list_field(rule, "hand_excludes_card_ids")
            if "min_playable_cards" in rule and rule["min_playable_cards"] is None:
                rule.pop("min_playable_cards", None)
            if "max_uses_per_turn" in rule and rule["max_uses_per_turn"] is None:
                rule.pop("max_uses_per_turn", None)
            if rule.get("make_hand_room") is False:
                rule.pop("make_hand_room", None)
    return drinks


def export_share_package(
    strategy_data: dict[str, Any],
    profession: str,
    *,
    modules: Iterable[str] = REQUIRED_SHARE_MODULES,
    catalog: Optional[StrategyCatalog] = None,
) -> dict[str, Any]:
    """按所选模块导出单职业 Schema v2 分享包（battle+sequences 必选，可选 schedule/acquisition/drinks）。"""
    if profession not in PROFESSIONS:
        raise ValueError(f"未知职业: {profession!r}")
    cat = catalog if catalog is not None else load_catalog()
    prof_cfg = (strategy_data.get("professions") or {}).get(profession)
    errors = validate_profession_strategy(prof_cfg, catalog=cat, path=f"professions.{profession}")
    if errors:
        raise ValueError(f"源配置校验失败，无法导出: {'; '.join(errors)}")
    selected = _normalize_share_modules(modules)
    data_payload: dict[str, Any] = {}
    battle_copy = copy.deepcopy(prof_cfg["battle"])
    if battle_copy.get("unconfigured_card_policy") == "smart":
        battle_copy["unconfigured_card_policy"] = "default"
    normalize_priority_values(battle_copy)
    normalize_battle_optional_fields(battle_copy)
    sequences_copy = battle_copy.pop("play_sequences", [])
    data_payload["battle"] = battle_copy
    data_payload["sequences"] = sequences_copy
    for opt_mod in OPTIONAL_SHARE_MODULES:
        if opt_mod in selected:
            mod_copy = copy.deepcopy(prof_cfg[opt_mod])
            if opt_mod == "drinks":
                normalize_drink_limits(mod_copy)
                normalize_drink_rule_optional_fields(mod_copy)
            elif opt_mod == "schedule":
                normalize_schedule_optional_flags(mod_copy)
            elif opt_mod == "acquisition":
                normalize_acquisition_optional_fields(mod_copy)
            data_payload[opt_mod] = mod_copy
    return {
        "format": SHARE_FORMAT,
        "version": SHARE_VERSION,
        "profession": profession,
        "modules": selected,
        "data": data_payload,
    }


def validate_share_package(
    package: Any,
    *,
    expected_profession: Optional[str] = None,
    catalog: Optional[StrategyCatalog] = None,
) -> list[str]:
    """校验 Schema v2 模块化分享包（含 Fail-Safe 铁律与整数 ID 校验）。"""
    cat = catalog if catalog is not None else load_catalog()
    if not isinstance(package, dict):
        return ["分享包必须是 JSON 对象"]
    errors: list[str] = []
    if package.get("format") != SHARE_FORMAT:
        errors.append(f"分享包 format 不受支持: {package.get('format')!r}")
    if not _is_int(package.get("version")) or package.get("version") != SHARE_VERSION:
        errors.append(f"分享包 version 必须为 {SHARE_VERSION}")
    profession = package.get("profession")
    if profession not in PROFESSIONS:
        errors.append(f"分享包职业无效: {profession!r}")
    elif expected_profession is not None and profession != expected_profession:
        errors.append(f"分享包职业为 {profession}，与目标职业 {expected_profession} 不一致")

    raw_modules = package.get("modules")
    if not isinstance(raw_modules, list):
        errors.append("分享包 modules 必须是数组")
        selected: list[str] = []
    else:
        try:
            selected = _normalize_share_modules(raw_modules)
        except ValueError as exc:
            errors.append(str(exc))
            selected = []

    payload = package.get("data")
    if not isinstance(payload, dict):
        return errors + ["分享包 data 必须是对象"]

    if selected:
        if set(payload) != set(selected):
            errors.append(f"分享包 data 键 {sorted(payload)} 与 modules {sorted(selected)} 不一致")
        merged = blank_profession_strategy(profession if isinstance(profession, str) else "")
        if "battle" in payload and isinstance(payload["battle"], dict):
            battle_obj = copy.deepcopy(payload["battle"])
            if "sequences" in payload:
                battle_obj["play_sequences"] = copy.deepcopy(payload["sequences"])
            merged["battle"] = battle_obj
        else:
            errors.append("分享包缺少有效 battle 数据")
        if "sequences" in payload and not isinstance(payload["sequences"], list):
            errors.append("分享包 sequences 必须是数组")
        for opt_mod in OPTIONAL_SHARE_MODULES:
            if opt_mod in selected:
                merged[opt_mod] = copy.deepcopy(payload.get(opt_mod))
        errors.extend(validate_profession_strategy(merged, catalog=cat, path="share.data"))
    return errors


def import_share_package(
    strategy_data: dict[str, Any],
    package: dict[str, Any],
    *,
    target_profession: Optional[str] = None,
    modules: Optional[Iterable[str]] = None,
    catalog: Optional[StrategyCatalog] = None,
) -> dict[str, Any]:
    """校验并将分享包中指定模块合并进 strategy_data，返回新的完整配置副本（未选中模块保持原样）。"""
    cat = catalog if catalog is not None else load_catalog()
    errors = validate_share_package(package, expected_profession=target_profession, catalog=cat)
    if errors:
        raise ValueError(f"分享包校验失败: {'; '.join(errors)}")
    profession = package["profession"]
    pkg_modules = package["modules"]
    if modules is None:
        apply_modules = list(pkg_modules)
    else:
        apply_modules = _normalize_share_modules(modules)
        missing_in_pkg = [m for m in apply_modules if m not in pkg_modules]
        if missing_in_pkg:
            raise ValueError(f"分享包不包含所选模块: {missing_in_pkg}")

    result = copy.deepcopy(strategy_data)
    profs = result.setdefault("professions", {})
    if profession not in profs or not isinstance(profs[profession], dict):
        profs[profession] = blank_profession_strategy(profession)
    target = profs[profession]
    payload = package["data"]

    battle_merged = copy.deepcopy(payload["battle"])
    if battle_merged.get("unconfigured_card_policy") == "smart":
        battle_merged["unconfigured_card_policy"] = "default"
    normalize_priority_values(battle_merged)
    battle_merged["play_sequences"] = copy.deepcopy(payload["sequences"])
    normalize_battle_optional_fields(battle_merged)
    target["battle"] = battle_merged
    for opt_mod in OPTIONAL_SHARE_MODULES:
        if opt_mod in apply_modules:
            mod_copy = copy.deepcopy(payload[opt_mod])
            if opt_mod == "drinks":
                normalize_drink_limits(mod_copy)
                normalize_drink_rule_optional_fields(mod_copy)
            elif opt_mod == "schedule":
                normalize_schedule_optional_flags(mod_copy)
            elif opt_mod == "acquisition":
                normalize_acquisition_optional_fields(mod_copy)
            target[opt_mod] = mod_copy
    return result


def _project_pull_source(
    raw_ps: Any,
    *,
    has_targets: bool,
    catalog: StrategyCatalog,
) -> Optional[dict[str, Any]]:
    if not has_targets or not isinstance(raw_ps, dict):
        return None
    raw_dids = raw_ps.get("drink_ids")
    if not isinstance(raw_dids, list):
        return None
    drink_ids = list(dict.fromkeys(d for d in raw_dids if _is_int(d) and d in catalog.drink_ids))
    if not drink_ids:
        return None
    drink_names = [dn for d in drink_ids if (dn := catalog.drink_name(d))]
    raw_conds = raw_ps.get("conditions")
    conditions = copy.deepcopy(raw_conds) if isinstance(raw_conds, list) else []
    return {
        "drink_ids": drink_ids,
        "drink_names": drink_names,
        "conditions": conditions,
        "make_hand_room": raw_ps.get("make_hand_room") is True,
    }


def _project_sequences_to_followups(play_sequences: list[dict[str, Any]], catalog: StrategyCatalog) -> dict[str, dict[str, Any]]:
    """将 Schema v2 play_sequences 列表投影为 followups.Followups 兼容的按起始卡名索引字典。"""
    projected: dict[str, dict[str, Any]] = {}
    for seq in play_sequences:
        if not isinstance(seq, dict):
            continue
        source_cid = seq.get("source_card_id")
        target_cids = list(seq.get("target_card_ids", []))
        before_dids: list[int] = []
        after_dids: list[int] = []
        waiting_dids: list[int] = []
        per_target_dids: dict[int, dict[str, list[int]]] = {}

        if isinstance(seq.get("steps"), list) and seq["steps"]:
            cards_in_steps: list[int] = []
            seen_first_card = False
            pending_drinks: list[int] = []
            for step in seq["steps"]:
                if not isinstance(step, dict):
                    continue
                if step.get("kind") == "card" and _is_int(step.get("card_id")):
                    cid = step["card_id"]
                    if not seen_first_card:
                        seen_first_card = True
                        if source_cid is None:
                            source_cid = cid
                        before_dids.extend(pending_drinks)
                        pending_drinks = []
                    else:
                        if cid != source_cid and cid not in cards_in_steps:
                            cards_in_steps.append(cid)
                        if pending_drinks:
                            waiting_dids.extend(pending_drinks)
                            pending_drinks = []
                elif step.get("kind") == "drink" and _is_int(step.get("drink_id")):
                    pending_drinks.append(step["drink_id"])
            if pending_drinks:
                after_dids.extend(pending_drinks)
            if not target_cids and cards_in_steps:
                target_cids = cards_in_steps

        drinks_cfg = seq.get("drinks")
        if isinstance(drinks_cfg, dict):
            before_dids = list(drinks_cfg.get("before", before_dids))
            after_dids = list(drinks_cfg.get("after", after_dids))
            waiting_dids = list(drinks_cfg.get("waiting", waiting_dids))
            for tkey, tval in (drinks_cfg.get("targets") or {}).items():
                try:
                    tcid = int(tkey)
                except (TypeError, ValueError):
                    continue
                if isinstance(tval, dict):
                    per_target_dids[tcid] = {
                        "before": list(tval.get("before", [])),
                        "after": list(tval.get("after", [])),
                    }

        source_name = catalog.card_name(source_cid) if _is_int(source_cid) else None
        if not source_name:
            continue
        target_names: list[str] = []
        target_drinks_by_name: dict[str, dict[str, list[str]]] = {}
        for tcid in target_cids:
            tname = catalog.card_name(tcid)
            if tname and tname != source_name and tname not in target_names:
                target_names.append(tname)
                td = per_target_dids.get(tcid, {})
                target_drinks_by_name[tname] = {
                    "before": [dn for d in td.get("before", []) if (dn := catalog.drink_name(d))],
                    "after": [dn for d in td.get("after", []) if (dn := catalog.drink_name(d))],
                }

        before_names = list(dict.fromkeys(dn for d in before_dids if (dn := catalog.drink_name(d))))
        after_names = list(dict.fromkeys(dn for d in after_dids if (dn := catalog.drink_name(d))))
        waiting_names = list(dict.fromkeys(dn for d in waiting_dids if (dn := catalog.drink_name(d)))) if target_names else []
        if not target_names and not before_names and not after_names:
            continue
        projected[source_name] = {
            "id": seq.get("id", ""),
            "name": seq.get("name", ""),
            "targets": target_names,
            "wait_turns": int(seq.get("wait_turns", 3 if target_names else 0)),
            "wait_after_success": bool(seq.get("wait_after_success", False)),
            "target_policy": str(seq.get("target_policy", "normal")),
            "source_custom_filter": (
                seq["source_custom_filter"] if seq.get("source_custom_filter") in VALID_CUSTOM_FILTERS else "any"
            ),
            "target_custom_filter": (
                seq["target_custom_filter"] if seq.get("target_custom_filter") in VALID_CUSTOM_FILTERS else "any"
            ),
            "conditions": copy.deepcopy(seq.get("conditions", [])),
            "pull_source": _project_pull_source(seq.get("pull_source"), has_targets=bool(target_names), catalog=catalog),
            "drinks": {
                "before": before_names,
                "after": after_names,
                "waiting": waiting_names,
                "targets": target_drinks_by_name,
            },
        }
    return projected


def sync_schedule_rest_days(schedule: dict[str, Any]) -> list[int]:
    """按 day3_action/day6_action 同步 rest_days（仅对应天为 'rest' 时含 3/6）。"""
    raw_days = schedule.get("rest_days")
    days = [d for d in raw_days if _is_int(d) and 1 <= d <= 6 and d not in (3, 6)] if isinstance(raw_days, list) else []
    if schedule.get("day3_action", "rest") == "rest":
        days.append(3)
    if schedule.get("day6_action", "rest") == "rest":
        days.append(6)
    synced = sorted(set(days))
    schedule["rest_days"] = synced
    return synced


def project_profession_view(
    profession_cfg: dict[str, Any],
    profession: str,
    *,
    catalog: Optional[StrategyCatalog] = None,
) -> dict[str, Any]:
    """将单职业 Schema v2 配置投影为各动作模块可直接消费的规范化视图（整数 ID -> 正式日文名/OCR 词）。"""
    cat = catalog if catalog is not None else load_catalog()
    defaults = blank_profession_strategy(profession)

    raw_schedule = profession_cfg.get("schedule") if isinstance(profession_cfg, dict) else {}
    raw_schedule = raw_schedule if isinstance(raw_schedule, dict) else {}
    schedule = copy.deepcopy(defaults["schedule"])
    for key, val in raw_schedule.items():
        if key in ("use_items", "custom_shop") and isinstance(val, dict):
            schedule[key].update(val)
        else:
            schedule[key] = copy.deepcopy(val)
    sync_schedule_rest_days(schedule)
    for flag_key in SCHEDULE_OPTIONAL_BOOL_FLAGS:
        schedule[flag_key] = bool(raw_schedule.get(flag_key, False))

    raw_battle = profession_cfg.get("battle") if isinstance(profession_cfg, dict) else {}
    raw_battle = raw_battle if isinstance(raw_battle, dict) else {}
    priority_card_ids = [cid for cid in raw_battle.get("priority_card_ids", []) if _is_int(cid) and cid in cat.card_ids]
    pv_probe: dict[str, Any] = {"priority_card_ids": priority_card_ids}
    if isinstance(raw_battle.get("priority_values"), dict):
        pv_probe["priority_values"] = raw_battle["priority_values"]
    priority_values = normalize_priority_values(pv_probe)
    priority_entries = []
    priority_card_names = []
    for idx, cid in enumerate(priority_card_ids):
        name = cat.card_name(cid)
        ocr_term = cat.card_ocr_term(cid)
        if name:
            priority_card_names.append(name)
            priority_entries.append({
                "card_id": cid,
                "key": name,
                "name": ocr_term or name,
                "priority": priority_values.get(str(cid), idx),
            })

    no_extra_ids = [cid for cid in raw_battle.get("no_extra_turn_card_ids", []) if _is_int(cid) and cid in cat.card_ids]
    hold_ids = [cid for cid in raw_battle.get("hold_priority_card_ids", []) if _is_int(cid) and cid in cat.card_ids]
    raw_prefer_custom = raw_battle.get("prefer_customized")
    prefer_customized = raw_prefer_custom if type(raw_prefer_custom) is bool else True
    raw_edc = raw_battle.get("early_deck_compression")
    if isinstance(raw_edc, dict) and raw_edc.get("enabled") is True:
        raw_edc_turns = raw_edc.get("min_remaining_turns")
        edc_turns = (
            raw_edc_turns
            if _is_int(raw_edc_turns) and 2 <= raw_edc_turns <= 12
            else DEFAULT_COMPRESSION_MIN_REMAINING_TURNS
        )
        raw_edc_scope = raw_edc.get("scope")
        edc_scope = (
            raw_edc_scope
            if isinstance(raw_edc_scope, str) and raw_edc_scope in VALID_COMPRESSION_SCOPES
            else DEFAULT_COMPRESSION_SCOPE
        )
        early_deck_compression: dict[str, Any] = {
            "enabled": True,
            "min_remaining_turns": edc_turns,
            "scope": edc_scope,
        }
        raw_edc_priority = raw_edc.get("priority")
        if _is_number(raw_edc_priority) and float(raw_edc_priority) >= 0:
            early_deck_compression["priority"] = _normalize_priority_number(raw_edc_priority)
        if raw_edc.get("prioritize_safe_extra_play") is False:
            early_deck_compression["prioritize_safe_extra_play"] = False
        raw_edc_exclude = raw_edc.get("exclude_card_ids")
        if isinstance(raw_edc_exclude, list):
            edc_exclude_ids = list(dict.fromkeys(c for c in raw_edc_exclude if _is_int(c) and c in cat.card_ids))
            if edc_exclude_ids:
                early_deck_compression["exclude_card_ids"] = edc_exclude_ids
    else:
        early_deck_compression = default_early_deck_compression()
    edc_exclude_names = [
        cat.card_name(cid) for cid in early_deck_compression.get("exclude_card_ids", ()) if cat.card_name(cid)
    ]
    card_rules = []
    for rule in raw_battle.get("card_rules", []):
        if isinstance(rule, dict) and _is_int(rule.get("card_id")) and rule["card_id"] in cat.card_ids:
            cid = rule["card_id"]
            projected_rule = {**copy.deepcopy(rule), "card_name": cat.card_name(cid)}
            raw_cf = rule.get("custom_filter")
            projected_rule["custom_filter"] = (
                raw_cf if isinstance(raw_cf, str) and raw_cf in VALID_CUSTOM_FILTERS else "any"
            )
            raw_mcc = rule.get("min_custom_count")
            projected_rule["min_custom_count"] = raw_mcc if (_is_int(raw_mcc) and 1 <= raw_mcc <= 3) else None
            valid_opts = cat.custom_option_max_by_card_id.get(cid, {})
            raw_oids = rule.get("custom_option_ids")
            projected_rule["custom_option_ids"] = (
                list(dict.fromkeys(oid for oid in raw_oids if _is_int(oid) and oid in valid_opts))
                if isinstance(raw_oids, list)
                else []
            )
            raw_hc = rule.get("hand_contains_card_ids")
            hand_contains_ids = (
                list(dict.fromkeys(c for c in raw_hc if _is_int(c) and c in cat.card_ids))
                if isinstance(raw_hc, list)
                else []
            )
            raw_he = rule.get("hand_excludes_card_ids")
            hand_excludes_ids = (
                list(dict.fromkeys(c for c in raw_he if _is_int(c) and c in cat.card_ids))
                if isinstance(raw_he, list)
                else []
            )
            projected_rule["hand_contains_card_ids"] = hand_contains_ids
            projected_rule["hand_contains_card_names"] = [
                cat.card_name(c) for c in hand_contains_ids if cat.card_name(c)
            ]
            projected_rule["hand_excludes_card_ids"] = hand_excludes_ids
            projected_rule["hand_excludes_card_names"] = [
                cat.card_name(c) for c in hand_excludes_ids if cat.card_name(c)
            ]
            card_rules.append(projected_rule)
    raw_play_sequences = raw_battle.get("play_sequences", [])
    play_sequences = []
    if isinstance(raw_play_sequences, list):
        for seq in raw_play_sequences:
            if not isinstance(seq, dict):
                continue
            projected_seq = copy.deepcopy(seq)
            projected_seq["pull_source"] = _project_pull_source(
                seq.get("pull_source"),
                has_targets=bool(_extract_sequence_target_ids(seq)),
                catalog=cat,
            )
            play_sequences.append(projected_seq)
    followup_rules = _project_sequences_to_followups(play_sequences, cat)

    raw_acq = profession_cfg.get("acquisition") if isinstance(profession_cfg, dict) else {}
    raw_acq = raw_acq if isinstance(raw_acq, dict) else {}
    preferred_card_ids = [cid for cid in raw_acq.get("preferred_card_ids", []) if _is_int(cid) and cid in cat.card_ids]
    preferred_card_names = [cat.card_name(cid) for cid in preferred_card_ids if cat.card_name(cid)]
    swap_out_card_ids = [cid for cid in raw_acq.get("swap_out_card_ids", []) if _is_int(cid) and cid in cat.card_ids]
    swap_out_card_names = [cat.card_name(cid) for cid in swap_out_card_ids if cat.card_name(cid)]

    raw_swap_upgrade_policy = raw_acq.get("swap_out_upgrade_policy")
    swap_out_upgrade_policy = (
        raw_swap_upgrade_policy
        if isinstance(raw_swap_upgrade_policy, str) and raw_swap_upgrade_policy in VALID_SWAP_OUT_UPGRADE_POLICIES
        else DEFAULT_SWAP_OUT_UPGRADE_POLICY
    )

    swap_out_options: dict[str, tuple[bool, bool]] = {}
    swap_out_upgrade_preferences: dict[str, str] = {}
    swap_out_upgrade_preferences_by_id: dict[int, str] = {}
    for key, rule in (raw_acq.get("swap_out_options") or {}).items():
        try:
            cid = int(key)
        except (TypeError, ValueError):
            continue
        cname = cat.card_name(cid)
        if cname and isinstance(rule, dict):
            base = canonical_card_base_name(cname)
            swap_out_options[base] = (
                rule.get("prefer_uncustomized", True) is not False,
                rule.get("allow_customized", True) is True,
            )
            raw_upref = rule.get("upgrade_preference")
            if (
                isinstance(raw_upref, str)
                and raw_upref in VALID_SWAP_OUT_CARD_UPGRADE_PREFS
                and raw_upref != DEFAULT_SWAP_OUT_CARD_UPGRADE_PREF
            ):
                swap_out_upgrade_preferences[base] = raw_upref
                swap_out_upgrade_preferences_by_id[cid] = raw_upref

    customizations = []
    custom_card_names = []
    for entry in raw_acq.get("customizations", []):
        if not isinstance(entry, dict) or not _is_int(entry.get("card_id")):
            continue
        cid = entry["card_id"]
        cname = cat.card_name(cid)
        if not cname:
            continue
        option_targets, opt_errors = cat.resolve_custom_options(cid, entry.get("options", [])) if entry.get("options") else ({}, [])
        if opt_errors:
            continue
        protect = entry.get("protect_from_swap_out", True) is not False
        customizations.append({
            "card_id": cid,
            "card_name": cname,
            "option_targets": option_targets,
            "protect_from_swap_out": protect,
        })
        if option_targets:
            custom_card_names.append(cname)
        if protect:
            base = canonical_card_base_name(cname)
            existing = swap_out_options.get(base)
            prefer_plain = existing[0] if existing is not None else True
            swap_out_options[base] = (prefer_plain, False)

    raw_drinks = profession_cfg.get("drinks") if isinstance(profession_cfg, dict) else {}
    raw_drinks = raw_drinks if isinstance(raw_drinks, dict) else {}
    preferred_drink_ids = [did for did in raw_drinks.get("preferred_drink_ids", []) if _is_int(did) and did in cat.drink_ids]
    keep_drink_ids = [did for did in raw_drinks.get("keep_drink_ids", []) if _is_int(did) and did in cat.drink_ids]
    shop_buy_drink_ids = [did for did in raw_drinks.get("shop_buy_drink_ids", []) if _is_int(did) and did in cat.drink_ids]
    explicit_disabled_drink_ids = [did for did in raw_drinks.get("disabled_drink_ids", []) if _is_int(did) and did in cat.drink_ids]

    fbp = copy.deepcopy(defaults["drinks"]["first_battle_policy"])
    if isinstance(raw_drinks.get("first_battle_policy"), dict):
        fbp.update(raw_drinks["first_battle_policy"])
    default_timing = copy.deepcopy(defaults["drinks"]["default_timing"])
    if isinstance(raw_drinks.get("default_timing"), dict):
        default_timing.update(raw_drinks["default_timing"])

    battle_drink_rules = []
    rules_by_drink_id: dict[int, list[dict[str, Any]]] = {}
    for rule in raw_drinks.get("battle_rules", []):
        if not isinstance(rule, dict) or not _is_int(rule.get("drink_id")) or rule["drink_id"] not in cat.drink_ids:
            continue
        retrieve_ids = [cid for cid in rule.get("retrieve_card_ids", []) if _is_int(cid) and cid in cat.card_ids]
        raw_hand_ids = rule.get("hand_contains_card_ids")
        hand_contains_ids = (
            list(dict.fromkeys(cid for cid in raw_hand_ids if _is_int(cid) and cid in cat.card_ids))
            if isinstance(raw_hand_ids, list)
            else []
        )
        raw_exclude_ids = rule.get("hand_excludes_card_ids")
        hand_excludes_ids = (
            list(dict.fromkeys(cid for cid in raw_exclude_ids if _is_int(cid) and cid in cat.card_ids))
            if isinstance(raw_exclude_ids, list)
            else []
        )
        raw_mpc = rule.get("min_playable_cards")
        min_playable = raw_mpc if (_is_int(raw_mpc) and raw_mpc >= 1) else None
        raw_mut = rule.get("max_uses_per_turn")
        max_uses_per_turn = raw_mut if (_is_int(raw_mut) and raw_mut >= 1) else None
        projected_rule = {
            **copy.deepcopy(rule),
            "drink_name": cat.drink_name(rule["drink_id"]),
            "retrieve_card_names": [cat.card_name(cid) for cid in retrieve_ids if cat.card_name(cid)],
            "hand_contains_card_ids": hand_contains_ids,
            "hand_contains_card_names": [cat.card_name(cid) for cid in hand_contains_ids if cat.card_name(cid)],
            "hand_excludes_card_ids": hand_excludes_ids,
            "hand_excludes_card_names": [cat.card_name(cid) for cid in hand_excludes_ids if cat.card_name(cid)],
            "min_playable_cards": min_playable,
            "max_uses_per_turn": max_uses_per_turn,
            "make_hand_room": rule.get("make_hand_room") is True,
        }
        if projected_rule.get("follow_default") is True:
            dt_mode = default_timing.get("mode", "remaining_turn")
            projected_rule["trigger"] = dt_mode
            if dt_mode == "remaining_turn":
                projected_rule["turn"] = default_timing.get("turn", 4)
            else:
                projected_rule.pop("turn", None)
        elif projected_rule.get("trigger") == "hud_condition" and not projected_rule.get("conditions"):
            # 防御：未过校验的空 hud_condition 绝不退回默认时机，按 never 保留场次与限次语义。
            projected_rule["trigger"] = "never"
        battle_drink_rules.append(projected_rule)
        rules_by_drink_id.setdefault(rule["drink_id"], []).append(projected_rule)

    # 双战均关饮料同步并入禁用集，与前台灰显购买承诺保持一致。
    both_battles_disabled_ids = [
        did
        for did, rules_for_did in rules_by_drink_id.items()
        if rules_for_did and all(
            r.get("first_battle_enabled", True) is False and r.get("second_battle_enabled", True) is False
            for r in rules_for_did
        )
    ]
    disabled_drink_ids = list(dict.fromkeys([*explicit_disabled_drink_ids, *both_battles_disabled_ids]))

    preferred_drink_names = [cat.drink_name(d) for d in preferred_drink_ids if cat.drink_name(d)]
    keep_drink_names = [cat.drink_name(d) for d in keep_drink_ids if cat.drink_name(d)]
    shop_buy_drink_names = [cat.drink_name(d) for d in shop_buy_drink_ids if cat.drink_name(d)]
    disabled_drink_names = [cat.drink_name(d) for d in disabled_drink_ids if cat.drink_name(d)]
    disabled_drink_names_set = set(disabled_drink_names)
    protected_drink_names = [
        name for name in dict.fromkeys([*shop_buy_drink_names, *keep_drink_names])
        if name not in disabled_drink_names_set
    ]

    drink_limits_by_id: dict[int, dict[str, int]] = {}
    drink_limits_by_name: dict[str, dict[str, int]] = {}
    raw_limits = raw_drinks.get("drink_limits")
    if isinstance(raw_limits, dict):
        for raw_key, entry in raw_limits.items():
            did = _parse_canonical_drink_id_key(raw_key)
            if did is None or did not in cat.drink_ids or not isinstance(entry, dict):
                continue
            cleaned_limit: dict[str, int] = {}
            max_val = entry.get("max")
            if _is_int(max_val) and 1 <= max_val <= 4:
                cleaned_limit["max"] = max_val
            pre_val = entry.get("pre_battle2_max")
            if _is_int(pre_val) and 0 <= pre_val <= 4:
                cleaned_limit["pre_battle2_max"] = pre_val
            if not cleaned_limit:
                continue
            drink_limits_by_id[did] = cleaned_limit
            dname = cat.drink_name(did)
            if dname:
                drink_limits_by_name[dname] = dict(cleaned_limit)

    required_metrics = extract_required_hud_metrics(profession_cfg)
    raw_unconfigured_policy = raw_battle.get("unconfigured_card_policy", "default")
    if raw_unconfigured_policy == "smart":
        raw_unconfigured_policy = "default"

    return {
        "profession": profession,
        "schedule": schedule,
        "battle": {
            "prefer_customized": prefer_customized,
            "early_deck_compression": early_deck_compression,
            "early_deck_compression_exclude_names": edc_exclude_names,
            "priority_card_ids": priority_card_ids,
            "priority_card_names": priority_card_names,
            "priority_entries": priority_entries,
            "priority_values": priority_values,
            "unknown_priority": raw_battle.get("unknown_priority", defaults["battle"]["unknown_priority"]),
            "unconfigured_card_policy": raw_unconfigured_policy,
            "unconfigured_card_preference": copy.deepcopy(
                raw_battle.get("unconfigured_card_preference", defaults["battle"]["unconfigured_card_preference"])
            ),
            "no_extra_turn_card_ids": no_extra_ids,
            "no_extra_turn_names": [cat.card_name(cid) for cid in no_extra_ids if cat.card_name(cid)],
            "hold_priority_card_ids": hold_ids,
            "hold_priority_names": [cat.card_name(cid) for cid in hold_ids if cat.card_name(cid)],
            "hold_priority_ordered": bool(raw_battle.get("hold_priority_ordered", True)),
            "card_rules": card_rules,
            "play_sequences": play_sequences,
            "followup_rules": followup_rules,
            "required_hud_metrics": set(required_metrics),
        },
        "acquisition": {
            "preferred_card_ids": preferred_card_ids,
            "preferred_card_names": preferred_card_names,
            "swap_out_card_ids": swap_out_card_ids,
            "swap_out_card_names": swap_out_card_names,
            "swap_out_upgrade_policy": swap_out_upgrade_policy,
            "swap_out_options": swap_out_options,
            "swap_out_upgrade_preferences": swap_out_upgrade_preferences,
            "swap_out_upgrade_preferences_by_id": swap_out_upgrade_preferences_by_id,
            "auto_clear_trouble": bool(raw_acq.get("auto_clear_trouble", True)),
            "customizations": customizations,
            "custom_card_names": custom_card_names,
        },
        "drinks": {
            "preferred_drink_ids": preferred_drink_ids,
            "preferred_drink_names": preferred_drink_names,
            "keep_drink_ids": keep_drink_ids,
            "keep_drink_names": keep_drink_names,
            "shop_buy_drink_ids": shop_buy_drink_ids,
            "shop_buy_drink_names": shop_buy_drink_names,
            "disabled_drink_ids": disabled_drink_ids,
            "disabled_drink_names": disabled_drink_names,
            "protected_drink_names": protected_drink_names,
            "drink_limits_by_id": drink_limits_by_id,
            "drink_limits_by_name": drink_limits_by_name,
            "first_battle_policy": fbp,
            "default_timing": default_timing,
            "battle_rules": battle_drink_rules,
            "required_hud_metrics": set(required_metrics),
        },
        "required_hud_metrics": required_metrics,
    }


def resolve_drink_owned_limit(
    view_or_drinks: Any,
    drink_key: int | str,
    *,
    is_pre_battle2: bool = False,
) -> Optional[int]:
    """解析单种饮料的生效持有上限（二战前优先 pre_battle2_max，否则回退 max，均无返回 None）。"""
    if not isinstance(view_or_drinks, dict):
        return None
    drinks_obj = (
        view_or_drinks["drinks"]
        if isinstance(view_or_drinks.get("drinks"), dict)
        else view_or_drinks
    )
    entry: Any = None
    if _is_int(drink_key):
        by_id = drinks_obj.get("drink_limits_by_id")
        if isinstance(by_id, dict):
            entry = by_id.get(drink_key)
        elif isinstance(drinks_obj.get("drink_limits"), dict) and drink_key > 0:
            entry = drinks_obj["drink_limits"].get(str(drink_key))
        elif isinstance(drinks_obj.get("drink_limits_by_name"), dict):
            name = load_catalog().drink_name(drink_key)
            if name:
                entry = drinks_obj["drink_limits_by_name"].get(name)
    elif isinstance(drink_key, str) and drink_key.strip():
        by_name = drinks_obj.get("drink_limits_by_name")
        if isinstance(by_name, dict):
            entry = by_name.get(drink_key)
            if entry is None:
                target_key = canonical_drink_key(drink_key)
                for name, val in by_name.items():
                    if isinstance(name, str) and canonical_drink_key(name) == target_key:
                        entry = val
                        break
        elif isinstance(drinks_obj.get("drink_limits_by_id"), dict):
            did = load_catalog().drink_id(drink_key)
            if did is not None:
                entry = drinks_obj["drink_limits_by_id"].get(did)
        elif isinstance(drinks_obj.get("drink_limits"), dict):
            did = load_catalog().drink_id(drink_key)
            if did is not None:
                entry = drinks_obj["drink_limits"].get(str(did))
    else:
        return None

    if not isinstance(entry, dict):
        return None
    pre_val = entry.get("pre_battle2_max")
    max_val = entry.get("max")
    valid_pre = pre_val if (_is_int(pre_val) and 0 <= pre_val <= 4) else None
    valid_max = max_val if (_is_int(max_val) and 1 <= max_val <= 4) else None
    if is_pre_battle2 and valid_pre is not None:
        return valid_pre
    return valid_max


def normalize_strategy_v2(data: dict[str, Any]) -> dict[str, Any]:
    """返回归一化后的 Schema v2 副本（清理 priority_values、drink_limits 与可选布尔开关，并同步 rest_days）。"""
    normalized = copy.deepcopy(data)
    professions = normalized.get("professions")
    if isinstance(professions, dict):
        for prof_cfg in professions.values():
            if not isinstance(prof_cfg, dict):
                continue
            if isinstance(prof_cfg.get("battle"), dict):
                sort_priority_cards_by_values(prof_cfg["battle"])
                normalize_battle_optional_fields(prof_cfg["battle"])
            if isinstance(prof_cfg.get("acquisition"), dict):
                normalize_acquisition_optional_fields(prof_cfg["acquisition"])
            if isinstance(prof_cfg.get("drinks"), dict):
                normalize_drink_limits(prof_cfg["drinks"])
                normalize_drink_rule_optional_fields(prof_cfg["drinks"])
            if isinstance(prof_cfg.get("schedule"), dict):
                sync_schedule_rest_days(prof_cfg["schedule"])
                normalize_schedule_optional_flags(prof_cfg["schedule"])
    return normalized


def save_strategy_v2(
    root: Path | str,
    data: dict[str, Any],
    *,
    path: Optional[Path | str] = None,
    catalog: Optional[StrategyCatalog] = None,
) -> dict[str, Any]:
    """严格校验、归一化清理后原子保存 strategy_v2.json，返回落盘的配置副本。"""
    errors = validate_strategy_v2(data, catalog=catalog)
    if errors:
        raise ValueError(f"strategy_v2.json 校验失败: {'; '.join(errors)}")
    normalized = normalize_strategy_v2(data)
    root_path = Path(root)
    target_path = Path(path) if path is not None else (root_path / STRATEGY_V2_REL_PATH)
    _atomic_write_json(target_path, normalized)
    return normalized


def load_strategy_v2(
    root: Path | str,
    *,
    profession: Optional[str] = None,
    path: Optional[Path | str] = None,
    auto_ensure: bool = False,
    catalog: Optional[StrategyCatalog] = None,
) -> Optional[dict[str, Any]]:
    """读取并校验 strategy_v2.json；指定 profession 时返回该职业配置，文件不存在返回 None（除非 auto_ensure=True）。"""
    root_path = Path(root)
    target_path = Path(path) if path is not None else (root_path / STRATEGY_V2_REL_PATH)
    if auto_ensure and path is None:
        ensure_strategy_v2(root_path)
    if not target_path.is_file():
        return None
    data = json.loads(target_path.read_text(encoding="utf-8"))
    errors = validate_strategy_v2(data, catalog=catalog)
    if errors:
        raise ValueError(f"strategy_v2.json 校验失败: {'; '.join(errors)}")
    for prof_cfg in data["professions"].values():
        if isinstance(prof_cfg, dict) and isinstance(prof_cfg.get("battle"), dict):
            prof_cfg["battle"].pop("decision_mode", None)
    if profession is None:
        return data
    if profession not in PROFESSIONS:
        raise ValueError(f"未知职业: {profession!r}")
    return data["professions"][profession]


def load_profession_view(
    root: Path | str,
    profession: str,
    *,
    path: Optional[Path | str] = None,
    auto_ensure: bool = False,
    catalog: Optional[StrategyCatalog] = None,
) -> Optional[dict[str, Any]]:
    """加载 strategy_v2.json 并投影指定职业的运行时视图。"""
    prof_cfg = load_strategy_v2(root, profession=profession, path=path, auto_ensure=auto_ensure, catalog=catalog)
    if prof_cfg is None:
        return None
    return project_profession_view(prof_cfg, profession, catalog=catalog)
