"""旧版 HIF 策略（v1）→ Schema v2 统一转换核心（纯标准库 + strategy_v2，严格零 maa/cv2 导入）。"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any, Optional

from extensions.hif import strategy_v2
from extensions.hif.strategy_v2 import (
    PROFESSIONS,
    VALID_ATTRS,
    SHARE_FORMAT,
    SCHEMA_VERSION,
    VALID_CATEGORIES,
    VALID_DAY3_ACTIONS,
    VALID_DAY6_ACTIONS,
    VALID_TARGET_POLICIES,
    VALID_RECALL_SWAP_MODES,
    VALID_SECOND_SWAP_MODES,
    VALID_EXAM2_FAIL_POLICIES,
    SCHEDULE_OPTIONAL_BOOL_FLAGS,
    StrategyCatalog,
    load_catalog,
    blank_strategy_v2,
    export_share_package,
    validate_strategy_v2,
    validate_hud_condition,
    validate_share_package,
    canonical_card_base_name,
    blank_profession_strategy,
    normalize_schedule_optional_flags,
)

LEGACY_STRATEGY_MAIN_FILES: tuple[str, ...] = (
    "cards_priority.json",
    "hif_drink_profiles.json",
    "hif_custom_card_selection.json",
)
LEGACY_IGNORED_BACKUP_FILES: tuple[str, ...] = (
    "cards_priority.before_visual_editor.json",
)
LEGACY_PLACEHOLDER_FILES: tuple[str, ...] = (
    "custom_cards.json",
    "play_sequences.json",
    "swap_out_priority.json",
)

_EXT_DIR = Path(__file__).resolve().parent
_LEGACY_SHARE_FORMAT = "MaaGakumasu-HIF-priority"
_ANOMALY_PROFESSIONS: frozenset[str] = frozenset({"全力", "強気"})
_BLACK_VINEGAR_DRINK_ID = 22

_POINTER_STATE_MAP: dict[str, str] = {
    "全力": "full_power",
    "強気": "strong",
    "温存": "preserve",
}

# 历史定制目录项目 ID 变更（a9bc77f -> 8f501bb/f49dd82）：(card_id, old_option_id) -> new_option_id
_HISTORICAL_CUSTOM_OPTION_REMAPS: dict[tuple[int, int], int] = {
    (35, 27): 28,
    (47, 29): 30,
}

_CARDS_PRIORITY_MIGRATED_KEYS: frozenset[str] = frozenset({
    "priority_profiles",
    "unknown_priority_profiles",
    "no_extra_turn_profiles",
    "hold_priority_profiles",
    "unconfigured_card_preference_profiles",
    "conditional_priority_profiles",
    "use_condition_profiles",
    "play_sequence_profiles",
    "followup_profiles",
    "preferred_acquisition_profiles",
    "swap_out_priority_profiles",
    "swap_out_options_profiles",
})

_CARDS_PRIORITY_DEPRECATED_MESSAGES: dict[str, tuple[str, str]] = {
    "fallback": ("info", "v2 已移除兜底模式 `fallback`，已忽略"),
    "match_threshold": ("info", "v2 已移除旧模板匹配阈值 `match_threshold`，已忽略"),
    "recognition_profiles": ("info", "v2 已改为全目录卡牌直识，旧识别白名单 `recognition_profiles` 已忽略"),
    "default_no_drink": ("warning", "远古拒饮开关 `default_no_drink` 已废弃，请在饮料策略中配置默认时机或禁用列表"),
    "priority": ("warning", "旧版全局 `priority` 字段已废弃（非按职业表），已忽略"),
    "combo": ("warning", "远古 `combo` 字段已废弃，请使用出牌编排 `play_sequences` 配置"),
    "skip_limit": ("warning", "远古 `skip_limit` 字段已废弃，已由出牌编排 `wait_turns` 取代"),
    "use_turn_limit_profiles": ("warning", "旧版 `use_turn_limit_profiles` 已废弃（由 `use_condition_profiles` 取代），已忽略"),
    "full_power_state_use_profiles": ("warning", "旧版 `full_power_state_use_profiles` 已废弃（由 `use_condition_profiles` 取代），已忽略"),
}

_LEGACY_SHARE_KEYS: frozenset[str] = frozenset({
    "priority",
    "unknown_priority",
    "unconfigured_card_preference",
    "use_conditions",
    "conditional_priorities",
    "conditional_priority",
    "play_sequences",
    "followups",
    "hold_priority",
    "no_extra_turn",
    "drinks",
    "recognition",
    "acquisition",
    "preferred_acquisition",
    "swap_out",
    "swap_out_priority",
    "swap_out_options",
    "customizations",
})

_DEFAULT_UNCONFIGURED_PREFERENCE: dict[str, Any] = {
    "mode": "none",
    "early": "mental",
    "late": "active",
    "remaining_turns_lte": 3,
    "prefer_upgraded": False,
}
_DEFAULT_DRINK_TIMING: dict[str, Any] = {"mode": "remaining_turn", "turn": 4}
_DEFAULT_FIRST_BATTLE_POLICY: dict[str, Any] = {
    "enabled": True,
    "max_uses": -1,
    "unconfigured_max_uses": -1,
}


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _parse_int_key(raw: Any) -> Optional[int]:
    if type(raw) is int:
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _add_issue(
    issues: Optional[list[dict[str, str]]],
    level: str,
    category: str,
    path: str,
    message: str,
) -> None:
    if issues is None:
        return
    issues.append({
        "level": level,
        "category": category,
        "path": path,
        "message": message,
    })


def _join_path(prefix: str, key: str) -> str:
    return f"{prefix}.{key}" if prefix else key


def load_card_renames(catalog_root: Optional[Path] = None) -> dict[str, str]:
    """读取 hif_card_renames.json（旧卡名 -> 正式卡名）；缺失或无效时安全返回 {}。"""
    root = Path(catalog_root).resolve() if catalog_root is not None else (_EXT_DIR / "catalog").resolve()
    renames_path = root / "hif_card_renames.json"
    if not renames_path.is_file():
        return {}
    try:
        data = json.loads(renames_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in data.items()):
        return {}
    return dict(data)


def apply_card_renames(
    data: Any,
    renames: dict[str, str],
    *,
    issues: Optional[list[dict[str, str]]] = None,
    path_prefix: str = "",
) -> Any:
    """按 f49dd82:common.py 语义递归改名，新旧卡名并存时保留新名条目并记录 info。"""
    if not renames:
        return copy.deepcopy(data)

    if isinstance(data, dict):
        result: dict[Any, Any] = {}
        for key, item in data.items():
            child_path = _join_path(path_prefix, str(key))
            if isinstance(key, str) and key in renames:
                new_key = renames[key]
                if new_key in data or new_key in result:
                    _add_issue(
                        issues,
                        "info",
                        "card_rename",
                        child_path,
                        f"旧卡名「{key}」与新卡名「{new_key}」并存，已保留新卡名条目并忽略旧条目",
                    )
                    continue
                _add_issue(
                    issues,
                    "info",
                    "card_rename",
                    child_path,
                    f"旧卡名「{key}」已自动更名为「{new_key}」",
                )
                target_key = new_key
            else:
                target_key = key
            result[target_key] = apply_card_renames(
                item,
                renames,
                issues=issues,
                path_prefix=_join_path(path_prefix, str(target_key)),
            )
        return result

    if isinstance(data, list):
        def _identity(entry: Any) -> Optional[str]:
            name = entry.get("key") or entry.get("name") if isinstance(entry, dict) else entry
            return name if isinstance(name, str) else None

        kept = {_identity(entry) for entry in data if _identity(entry) not in renames}
        out: list[Any] = []
        for idx, entry in enumerate(data):
            ident = _identity(entry)
            item_path = f"{path_prefix}[{idx}]" if path_prefix else f"[{idx}]"
            if ident is not None and ident in renames and renames[ident] in kept:
                _add_issue(
                    issues,
                    "info",
                    "card_rename",
                    item_path,
                    f"旧卡名「{ident}」与新卡名「{renames[ident]}」并存，已保留新卡名条目并忽略旧条目",
                )
                continue
            out.append(apply_card_renames(entry, renames, issues=issues, path_prefix=item_path))
        return out

    if isinstance(data, str) and data in renames:
        new_name = renames[data]
        _add_issue(
            issues,
            "info",
            "card_rename",
            path_prefix,
            f"旧卡名「{data}」已自动更名为「{new_name}」",
        )
        return new_name

    return copy.deepcopy(data)


def detect_legacy_share_payload(payload: Any) -> bool:
    """识别误传的旧版单职业分享 JSON（无 *_profiles/profiles 包装且含旧分享特征键）。"""
    if not isinstance(payload, dict) or not payload:
        return False
    if payload.get("format") == SHARE_FORMAT:
        return False
    if payload.get("schema_version") == SCHEMA_VERSION and isinstance(payload.get("professions"), dict):
        return False
    if payload.get("format") == _LEGACY_SHARE_FORMAT:
        return True
    if any(
        (isinstance(k, str) and (k.endswith("_profiles") or k == "profiles") and isinstance(v, dict))
        for k, v in payload.items()
    ):
        return False
    matched = set(payload) & _LEGACY_SHARE_KEYS
    if not matched:
        return False
    if payload.get("profession") in PROFESSIONS:
        return True
    if len(matched) >= 2:
        return True
    return False


def _build_base_renames(renames: dict[str, str]) -> dict[str, str]:
    return {canonical_card_base_name(old): new for old, new in renames.items() if old and new}


def _resolve_card_id(
    raw_name: Any,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    base_renames: dict[str, str],
) -> Optional[int]:
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    name = renames.get(raw_name, raw_name)
    cid = catalog.card_id(name)
    if cid is not None:
        return cid
    base = canonical_card_base_name(name)
    mapped = base_renames.get(base)
    if mapped:
        return catalog.card_id(mapped)
    return None


def _resolve_drink_id(raw_drink: Any, catalog: StrategyCatalog) -> Optional[int]:
    if _is_int(raw_drink) and raw_drink in catalog.drink_ids:
        return raw_drink
    if isinstance(raw_drink, str) and raw_drink.strip():
        return catalog.drink_id(raw_drink)
    return None


def _load_default_strategy_v2(catalog_root: Optional[Path] = None) -> dict[str, Any]:
    candidates: list[Path] = []
    if catalog_root is not None:
        candidates.append(Path(catalog_root).resolve().parent / "defaults" / "strategy_v2.json")
    candidates.append(_EXT_DIR / "defaults" / "strategy_v2.json")
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                continue
    return blank_strategy_v2()


def _check_profile_dict(
    container: dict[str, Any],
    key: str,
    *,
    prefix: str,
    issues: list[dict[str, str]],
) -> dict[str, Any]:
    if key not in container:
        return {}
    raw = container[key]
    path = _join_path(prefix, key)
    if not isinstance(raw, dict):
        _add_issue(issues, "warning", "invalid_structure", path, f"`{key}` 不是对象，已忽略")
        return {}
    for prof_key in raw:
        if prof_key not in PROFESSIONS:
            _add_issue(issues, "warning", "unknown_profession", _join_path(path, str(prof_key)), f"未知职业 `{prof_key}`，已忽略")
    return raw


def _default_unknown_priority(profession: str) -> float:
    return 8.0 if profession == "全力" else 11.0


def _is_non_default_unconfigured_pref(raw: Any) -> bool:
    if not isinstance(raw, dict) or not raw:
        return False
    return any(raw.get(k, v) != v for k, v in _DEFAULT_UNCONFIGURED_PREFERENCE.items())


def _is_non_default_drink_timing(raw: Any) -> bool:
    if not isinstance(raw, dict) or not raw:
        return False
    return raw.get("mode") != "remaining_turn" or raw.get("turn") != 4


def _is_non_default_first_battle_policy(raw: Any) -> bool:
    if not isinstance(raw, dict) or not raw:
        return False
    return any(raw.get(k, v) != v for k, v in _DEFAULT_FIRST_BATTLE_POLICY.items())


def _profession_has_cards_data(prof: str, sections: dict[str, dict[str, Any]]) -> bool:
    for list_key in (
        "priority_profiles",
        "no_extra_turn_profiles",
        "preferred_acquisition_profiles",
        "swap_out_priority_profiles",
    ):
        val = sections[list_key].get(prof)
        if isinstance(val, list) and val:
            return True
    for dict_key in (
        "conditional_priority_profiles",
        "use_condition_profiles",
        "play_sequence_profiles",
        "followup_profiles",
        "swap_out_options_profiles",
    ):
        val = sections[dict_key].get(prof)
        if isinstance(val, dict) and val:
            return True
    if prof in sections["unknown_priority_profiles"]:
        raw_unk = sections["unknown_priority_profiles"][prof]
        if not _is_number(raw_unk) or float(raw_unk) != _default_unknown_priority(prof):
            return True
    if _is_non_default_unconfigured_pref(sections["unconfigured_card_preference_profiles"].get(prof)):
        return True
    # v1 面板保存时会为全部 6 职业写入空占位 {"ordered": false, "cards": []}，须排除该空占位以防误覆盖 merge 目标
    if prof in _ANOMALY_PROFESSIONS:
        raw_hold = sections["hold_priority_profiles"].get(prof)
        if isinstance(raw_hold, dict) and raw_hold:
            cards = raw_hold.get("cards")
            if (isinstance(cards, list) and cards) or raw_hold.get("ordered") is True or "ordered" not in raw_hold:
                return True
    return False


def _profession_has_drink_data(
    prof: str,
    profiles: dict[str, Any],
    default_timings: dict[str, Any],
    first_policies: dict[str, Any],
) -> bool:
    entries = profiles.get(prof)
    if isinstance(entries, list) and entries:
        return True
    if _is_non_default_drink_timing(default_timings.get(prof)):
        return True
    if _is_non_default_first_battle_policy(first_policies.get(prof)):
        return True
    return False


def _profession_has_custom_data(prof: str, profiles: dict[str, Any]) -> bool:
    selected = profiles.get(prof)
    return isinstance(selected, dict) and bool(selected)


def _convert_priority_list(
    raw_entries: Any,
    *,
    path: str,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    base_renames: dict[str, str],
    issues: list[dict[str, str]],
) -> tuple[list[int], dict[str, int | float]]:
    if not isinstance(raw_entries, list):
        _add_issue(issues, "warning", "invalid_value", path, "优先级列表不是数组，已按空表处理")
        return [], {}

    indexed: list[tuple[float, int, dict[str, Any]]] = []
    dropped_meta_count = 0
    for idx, entry in enumerate(raw_entries):
        item_path = f"{path}[{idx}]"
        if not isinstance(entry, dict):
            _add_issue(issues, "warning", "invalid_value", item_path, "优先级条目不是对象，已跳过")
            continue
        if "template" in entry or "name" in entry:
            dropped_meta_count += 1
        if "priority" in entry:
            raw_prio = entry["priority"]
            if _is_number(raw_prio) and float(raw_prio) >= 0:
                prio = float(raw_prio)
            else:
                _add_issue(issues, "warning", "invalid_value", f"{item_path}.priority", f"优先级值无效 {raw_prio!r}，已按列表序号 {idx} 排序")
                prio = float(idx)
        else:
            prio = float(idx)
        indexed.append((prio, idx, entry))

    if dropped_meta_count > 0:
        _add_issue(
            issues,
            "info",
            "deprecated_field",
            path,
            f"已丢弃 {dropped_meta_count} 条优先级记录中的旧识别元数据（template/name），v2 统一使用整数 card_id",
        )

    indexed.sort(key=lambda item: (item[0], item[1]))

    result: list[int] = []
    raw_values: dict[str, int | float] = {}
    seen: set[int] = set()
    for prio, orig_idx, entry in indexed:
        raw_key = entry.get("key")
        if not isinstance(raw_key, str) or not raw_key.strip():
            _add_issue(issues, "warning", "invalid_value", f"{path}[{orig_idx}].key", "优先级条目缺少有效卡名 key，已跳过")
            continue
        cid = _resolve_card_id(raw_key, catalog, renames, base_renames)
        if cid is None:
            _add_issue(issues, "warning", "unknown_card", f"{path}[{orig_idx}].key", f"未知卡牌「{raw_key}」，已跳过")
            continue
        if cid in seen:
            _add_issue(issues, "info", "duplicate_card", f"{path}[{orig_idx}].key", f"重复卡牌「{catalog.card_name(cid)}」，已保留首次出现")
            continue
        seen.add(cid)
        result.append(cid)
        raw_values[str(cid)] = prio

    priority_values = strategy_v2.normalize_priority_values({
        "priority_card_ids": result,
        "priority_values": raw_values,
    })
    return result, priority_values


def _convert_card_name_list(
    raw_items: Any,
    *,
    path: str,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    base_renames: dict[str, str],
    issues: list[dict[str, str]],
    allow_dict_name: bool = False,
    expect_dict_name: bool = False,
) -> list[int]:
    if not isinstance(raw_items, list):
        _add_issue(issues, "warning", "invalid_value", path, "卡牌列表不是数组，已按空表处理")
        return []

    result: list[int] = []
    seen: set[int] = set()
    bare_str_count = 0
    for idx, item in enumerate(raw_items):
        item_path = f"{path}[{idx}]"
        raw_name: Any = None
        if isinstance(item, str):
            raw_name = item
            if expect_dict_name:
                bare_str_count += 1
        elif allow_dict_name and isinstance(item, dict):
            raw_name = item.get("name") or item.get("key")
        else:
            _add_issue(issues, "warning", "invalid_value", item_path, f"卡牌列表项格式无效 {item!r}，已跳过")
            continue
        if not isinstance(raw_name, str) or not raw_name.strip():
            _add_issue(issues, "warning", "invalid_value", item_path, "卡牌列表项缺少有效卡名，已跳过")
            continue
        cid = _resolve_card_id(raw_name, catalog, renames, base_renames)
        if cid is None:
            _add_issue(issues, "warning", "unknown_card", item_path, f"未知卡牌「{raw_name}」，已跳过")
            continue
        if cid in seen:
            _add_issue(issues, "info", "duplicate_card", item_path, f"重复卡牌「{catalog.card_name(cid)}」，已去重")
            continue
        seen.add(cid)
        result.append(cid)

    if bare_str_count > 0:
        _add_issue(issues, "info", "legacy_format_compat", path, f"兼容转换了 {bare_str_count} 条早期裸字符串格式优先获取卡")
    return result


def _convert_unconfigured_preference(
    raw: Any,
    *,
    path: str,
    issues: list[dict[str, str]],
) -> tuple[dict[str, Any], str]:
    pref = dict(_DEFAULT_UNCONFIGURED_PREFERENCE)
    if not isinstance(raw, dict):
        _add_issue(issues, "warning", "invalid_value", path, "未配置卡偏好不是对象，已回退默认")
        return pref, "default"

    unknown_keys = sorted(set(raw) - set(_DEFAULT_UNCONFIGURED_PREFERENCE))
    if unknown_keys:
        _add_issue(issues, "warning", "deprecated_field", path, f"未配置卡偏好含不支持字段 {unknown_keys}，已忽略")

    raw_mode = raw.get("mode", "none")
    if raw_mode == "smart":
        _add_issue(issues, "warning", "deprecated_value", f"{path}.mode", "已废弃的 `smart` 策略已归一化为 `none` / `default`")
        pref["mode"] = "none"
    elif raw_mode in ("none", "mental", "active", "remaining_turns"):
        pref["mode"] = raw_mode
    else:
        _add_issue(issues, "warning", "invalid_value", f"{path}.mode", f"未配置卡偏好 mode 无效 {raw_mode!r}，已回退 none")

    for phase_key, fallback in (("early", "mental"), ("late", "active")):
        val = raw.get(phase_key, fallback)
        if val in ("none", "mental", "active"):
            pref[phase_key] = val
        else:
            _add_issue(issues, "warning", "invalid_value", f"{path}.{phase_key}", f"未配置卡偏好 {phase_key} 无效 {val!r}，已回退 {fallback}")

    rtl = raw.get("remaining_turns_lte", 3)
    if _is_int(rtl) and 1 <= rtl <= 99:
        pref["remaining_turns_lte"] = rtl
    else:
        _add_issue(issues, "warning", "invalid_value", f"{path}.remaining_turns_lte", f"收尾回合阈值无效 {rtl!r}，已回退 3")

    pu = raw.get("prefer_upgraded", False)
    if type(pu) is bool:
        pref["prefer_upgraded"] = pu
    else:
        _add_issue(issues, "warning", "invalid_value", f"{path}.prefer_upgraded", f"优先强化开关无效 {pu!r}，已回退 false")

    policy = "default" if pref["mode"] == "none" else pref["mode"]
    return pref, policy


def _convert_conditional_priorities(
    raw_map: Any,
    *,
    profession: str,
    path: str,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    base_renames: dict[str, str],
    issues: list[dict[str, str]],
) -> list[dict[str, Any]]:
    if not isinstance(raw_map, dict):
        _add_issue(issues, "warning", "invalid_value", path, "条件优先级配置不是对象，已跳过")
        return []

    rules_out: list[dict[str, Any]] = []
    allowed_keys = {"priority", "mode", "remaining_turns_gte", "remaining_turns_lte", "full_power_lt", "pointer_states"}
    for card_name, rule in raw_map.items():
        rp = _join_path(path, str(card_name))
        cid = _resolve_card_id(card_name, catalog, renames, base_renames)
        if cid is None:
            _add_issue(issues, "warning", "unknown_card", rp, f"条件优先级引用未知卡牌「{card_name}」，已跳过")
            continue
        if not isinstance(rule, dict):
            _add_issue(issues, "warning", "invalid_value", rp, f"卡牌「{card_name}」的条件优先级规则不是对象，已跳过")
            continue

        extra_keys = sorted(set(rule) - allowed_keys)
        if extra_keys:
            _add_issue(issues, "warning", "deprecated_field", rp, f"卡牌「{card_name}」条件优先级含不支持字段 {extra_keys}，已忽略")

        raw_prio = rule.get("priority")
        if not _is_number(raw_prio) or float(raw_prio) < 0:
            _add_issue(issues, "warning", "invalid_value", f"{rp}.priority", f"卡牌「{card_name}」条件优先级值无效 {raw_prio!r}，已跳过")
            continue
        prio_override: int | float = raw_prio if _is_int(raw_prio) else float(raw_prio)

        mode = rule.get("mode", "any")
        if mode not in ("any", "all"):
            _add_issue(issues, "warning", "invalid_value", f"{rp}.mode", f"卡牌「{card_name}」条件模式无效 {mode!r}，已跳过")
            continue

        groups: list[list[dict[str, Any]]] = []
        rule_invalid = False

        # 回合上下界在 v1 中同属一个 AND 条件组
        turn_group: list[dict[str, Any]] = []
        gte_val: Optional[int] = None
        lte_val: Optional[int] = None
        if "remaining_turns_gte" in rule and rule["remaining_turns_gte"] is not None:
            val = rule["remaining_turns_gte"]
            if not _is_int(val) or val < 0:
                _add_issue(issues, "warning", "invalid_value", f"{rp}.remaining_turns_gte", f"回合下限无效 {val!r}，已跳过该规则")
                rule_invalid = True
            else:
                gte_val = val
                turn_group.append({"metric": "remaining_turns", "op": ">=", "value": val})
        if not rule_invalid and "remaining_turns_lte" in rule and rule["remaining_turns_lte"] is not None:
            val = rule["remaining_turns_lte"]
            if not _is_int(val) or val < 0:
                _add_issue(issues, "warning", "invalid_value", f"{rp}.remaining_turns_lte", f"回合上限无效 {val!r}，已跳过该规则")
                rule_invalid = True
            else:
                lte_val = val
                turn_group.append({"metric": "remaining_turns", "op": "<=", "value": val})
        if not rule_invalid and gte_val is not None and lte_val is not None and gte_val > lte_val:
            _add_issue(issues, "warning", "invalid_value", rp, f"回合下限 {gte_val} 大于上限 {lte_val}，已跳过该规则")
            rule_invalid = True
        if rule_invalid:
            continue
        if turn_group:
            groups.append(turn_group)

        if "full_power_lt" in rule and rule["full_power_lt"] is not None:
            if profession not in _ANOMALY_PROFESSIONS:
                _add_issue(
                    issues,
                    "warning",
                    "unsupported_for_profession",
                    f"{rp}.full_power_lt",
                    f"{profession} 职业不支持 full_power_lt 条件，已忽略",
                )
                if mode == "all":
                    continue
            else:
                fp_val = rule["full_power_lt"]
                if not _is_int(fp_val) or fp_val < 0:
                    _add_issue(issues, "warning", "invalid_value", f"{rp}.full_power_lt", f"全力值阈值无效 {fp_val!r}，已跳过该规则")
                    continue
                groups.append([{"metric": "full_power", "op": "<", "value": fp_val}])

        if "pointer_states" in rule and rule["pointer_states"] is not None:
            if profession not in _ANOMALY_PROFESSIONS:
                _add_issue(
                    issues,
                    "warning",
                    "unsupported_for_profession",
                    f"{rp}.pointer_states",
                    f"{profession} 职业不支持 pointer_states 条件，已忽略",
                )
                if mode == "all":
                    continue
            else:
                raw_states = rule["pointer_states"]
                if not isinstance(raw_states, list) or not raw_states:
                    _add_issue(issues, "warning", "invalid_value", f"{rp}.pointer_states", f"指针状态列表无效 {raw_states!r}，已跳过该规则")
                    continue
                mapped_states: list[str] = []
                bad_state = False
                for st in raw_states:
                    if not isinstance(st, str) or st not in _POINTER_STATE_MAP:
                        _add_issue(issues, "warning", "invalid_value", f"{rp}.pointer_states", f"未知指针状态 {st!r}，已跳过该规则")
                        bad_state = True
                        break
                    canonical = _POINTER_STATE_MAP[st]
                    if canonical not in mapped_states:
                        mapped_states.append(canonical)
                if bad_state or not mapped_states:
                    continue
                if len(mapped_states) == 1:
                    groups.append([{"metric": "pointer_state", "op": "==", "value": mapped_states[0]}])
                else:
                    groups.append([{"metric": "pointer_state", "op": "in", "value": mapped_states}])

        if not groups:
            _add_issue(issues, "warning", "invalid_value", rp, f"卡牌「{card_name}」条件优先级缺少有效条件，已跳过")
            continue

        if mode == "all" or len(groups) == 1:
            merged_conds = [cond for group in groups for cond in group]
            if any(validate_hud_condition(cond) for cond in merged_conds):
                _add_issue(issues, "warning", "invalid_value", rp, f"卡牌「{card_name}」转换后的 HUD 条件未通过校验，已跳过")
                continue
            rules_out.append({
                "card_id": cid,
                "gate": False,
                "priority_override": prio_override,
                "priority_boost": 0,
                "max_uses_per_battle": None,
                "conditions": merged_conds,
            })
        else:
            # v1 mode="any" 含 k>=2 组条件 -> 拆为 k 条同 priority_override 规则（数学等价于 OR）
            valid_groups: list[list[dict[str, Any]]] = []
            for group in groups:
                if any(validate_hud_condition(cond) for cond in group):
                    _add_issue(issues, "warning", "invalid_value", rp, f"卡牌「{card_name}」部分 HUD 条件未通过校验，已跳过该子组")
                    continue
                valid_groups.append(group)
            for group in valid_groups:
                rules_out.append({
                    "card_id": cid,
                    "gate": False,
                    "priority_override": prio_override,
                    "priority_boost": 0,
                    "max_uses_per_battle": None,
                    "conditions": list(group),
                })
            if len(valid_groups) >= 2:
                _add_issue(
                    issues,
                    "info",
                    "conditional_or_split",
                    rp,
                    f"卡牌「{catalog.card_name(cid)}」的 mode=any 条件优先级已等价拆分为 {len(valid_groups)} 条 v2 规则",
                )
    return rules_out


def _convert_use_conditions(
    raw_map: Any,
    *,
    profession: str,
    path: str,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    base_renames: dict[str, str],
    issues: list[dict[str, str]],
) -> list[dict[str, Any]]:
    if not isinstance(raw_map, dict):
        _add_issue(issues, "warning", "invalid_value", path, "使用限制配置不是对象，已跳过")
        return []

    rules_out: list[dict[str, Any]] = []
    for card_name, clauses in raw_map.items():
        rp = _join_path(path, str(card_name))
        cid = _resolve_card_id(card_name, catalog, renames, base_renames)
        if cid is None:
            _add_issue(issues, "warning", "unknown_card", rp, f"使用限制引用未知卡牌「{card_name}」，已跳过")
            continue
        if not isinstance(clauses, list):
            _add_issue(issues, "warning", "invalid_value", rp, f"卡牌「{card_name}」使用限制不是数组，已跳过")
            continue
        for c_idx, clause in enumerate(clauses):
            cp = f"{rp}[{c_idx}]"
            if not isinstance(clause, dict) or not clause:
                _add_issue(issues, "warning", "invalid_value", cp, "使用限制子句不是非空对象，已跳过")
                continue
            extra = sorted(set(clause) - {"state", "remaining_turns_lte"})
            if extra:
                _add_issue(issues, "warning", "invalid_value", cp, f"使用限制子句含不支持字段 {extra}，已拒收")
                continue
            conds: list[dict[str, Any]] = []
            rejected = False
            if "state" in clause:
                if profession not in _ANOMALY_PROFESSIONS:
                    _add_issue(
                        issues,
                        "warning",
                        "unsupported_for_profession",
                        f"{cp}.state",
                        f"{profession} 职业不支持使用限制 state 条件，已拒收该子句",
                    )
                    rejected = True
                else:
                    st = clause["state"]
                    if not isinstance(st, str) or st not in _POINTER_STATE_MAP:
                        _add_issue(issues, "warning", "invalid_value", f"{cp}.state", f"使用限制状态值无效 {st!r}，已拒收该子句")
                        rejected = True
                    else:
                        conds.append({"metric": "pointer_state", "op": "==", "value": _POINTER_STATE_MAP[st]})
            if not rejected and "remaining_turns_lte" in clause:
                rtl = clause["remaining_turns_lte"]
                if not _is_int(rtl) or not 1 <= rtl <= 99:
                    _add_issue(issues, "warning", "invalid_value", f"{cp}.remaining_turns_lte", f"剩余回合上限无效 {rtl!r}，已拒收该子句")
                    rejected = True
                else:
                    conds.append({"metric": "remaining_turns", "op": "<=", "value": rtl})
            if rejected or not conds:
                continue
            if any(validate_hud_condition(cond) for cond in conds):
                _add_issue(issues, "warning", "invalid_value", cp, "使用限制子句转换后的 HUD 条件未通过校验，已拒收")
                continue
            rules_out.append({
                "card_id": cid,
                "gate": True,
                "priority_override": None,
                "priority_boost": 0,
                "max_uses_per_battle": None,
                "conditions": conds,
            })
    return rules_out


def _parse_drink_id_list(
    raw_list: Any,
    *,
    path: str,
    catalog: StrategyCatalog,
    issues: list[dict[str, str]],
) -> list[int]:
    if raw_list is None:
        return []
    if not isinstance(raw_list, list):
        _add_issue(issues, "warning", "invalid_value", path, "编排饮料列表不是数组，已忽略")
        return []
    result: list[int] = []
    seen: set[int] = set()
    for idx, item in enumerate(raw_list):
        did = _resolve_drink_id(item, catalog)
        if did is None:
            _add_issue(issues, "warning", "unknown_drink", f"{path}[{idx}]", f"编排引用未知饮料 {item!r}，已忽略")
            continue
        if did in seen:
            _add_issue(issues, "info", "duplicate_drink", f"{path}[{idx}]", f"编排重复饮料「{catalog.drink_name(did)}」，已去重")
            continue
        seen.add(did)
        result.append(did)
    return result


def _would_create_cycle(graph: dict[int, list[int]], source_cid: int, candidate_tid: int) -> bool:
    if candidate_tid == source_cid:
        return True
    seen: set[int] = set()
    stack = [candidate_tid]
    while stack:
        current = stack.pop()
        if current == source_cid:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(graph.get(current, ()))
    return False


def _build_sequence_entry(
    *,
    source_cid: int,
    target_cids: list[int],
    wait_turns: int,
    wait_after_success: bool,
    target_policy: str,
    before_dids: list[int],
    after_dids: list[int],
    waiting_dids: list[int],
    per_target_drinks: dict[str, dict[str, list[int]]],
    catalog: StrategyCatalog,
) -> dict[str, Any]:
    start_name = catalog.card_name(source_cid) or f"#{source_cid}"
    if target_cids:
        target_preview = "/".join(catalog.card_name(t) or f"#{t}" for t in target_cids[:2])
        seq_name = f"{start_name} -> {target_preview}"
    else:
        seq_name = start_name

    steps: list[dict[str, Any]] = [{"kind": "drink", "drink_id": did} for did in before_dids]
    steps.append({"kind": "card", "card_id": source_cid})
    if target_cids:
        steps.extend({"kind": "drink", "drink_id": did} for did in waiting_dids)
        steps.extend({"kind": "card", "card_id": tid} for tid in target_cids)
    steps.extend({"kind": "drink", "drink_id": did} for did in after_dids)

    normalized_targets = {
        str(tid): {
            "before": list(per_target_drinks.get(str(tid), {}).get("before", [])),
            "after": list(per_target_drinks.get(str(tid), {}).get("after", [])),
        }
        for tid in target_cids
    }

    return {
        "id": f"seq_{source_cid}",
        "name": seq_name,
        "source_card_id": source_cid,
        "target_card_ids": list(target_cids),
        "wait_turns": wait_turns,
        "wait_after_success": wait_after_success,
        "target_policy": target_policy,
        "conditions": [],
        "steps": steps,
        "drinks": {
            "before": list(before_dids),
            "after": list(after_dids),
            "waiting": list(waiting_dids) if target_cids else [],
            "targets": normalized_targets,
        },
    }


def _convert_play_sequences(
    raw_sequences: Any,
    raw_followups: Any,
    *,
    path: str,
    followup_path: str,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    base_renames: dict[str, str],
    issues: list[dict[str, str]],
) -> list[dict[str, Any]]:
    use_followup_fallback = False
    if isinstance(raw_sequences, dict) and raw_sequences:
        source_map = raw_sequences
        active_path = path
        if isinstance(raw_followups, dict) and raw_followups:
            _add_issue(
                issues,
                "info",
                "deprecated_field",
                followup_path,
                "同时存在 play_sequence_profiles 与早期 followup_profiles，已以 play_sequence_profiles 为准",
            )
    elif raw_sequences is not None and not isinstance(raw_sequences, dict):
        _add_issue(issues, "warning", "invalid_value", path, "出牌编排配置不是对象，已跳过")
        source_map = {}
        active_path = path
        if isinstance(raw_followups, dict) and raw_followups:
            source_map = raw_followups
            active_path = followup_path
            use_followup_fallback = True
    elif isinstance(raw_followups, dict) and raw_followups:
        source_map = raw_followups
        active_path = followup_path
        use_followup_fallback = True
    else:
        return []

    if use_followup_fallback:
        _add_issue(
            issues,
            "warning",
            "legacy_followup_fallback",
            followup_path,
            "未检测到新版 play_sequence_profiles，已从更早期 followup_profiles 抢救迁移至 play_sequences（请复核编排详情）",
        )

    sequences_out: list[dict[str, Any]] = []
    seen_sources: set[int] = set()
    graph: dict[int, list[int]] = {}

    for source_name, rule in source_map.items():
        sp = _join_path(active_path, str(source_name))
        source_cid = _resolve_card_id(source_name, catalog, renames, base_renames)
        if source_cid is None:
            _add_issue(issues, "warning", "unknown_card", sp, f"出牌编排起始卡未知「{source_name}」，已跳过")
            continue
        if source_cid in seen_sources:
            _add_issue(issues, "warning", "duplicate_sequence", sp, f"起始卡「{catalog.card_name(source_cid)}」重复编排，已保留首条")
            continue
        if not isinstance(rule, dict):
            _add_issue(issues, "warning", "invalid_value", sp, f"出牌编排「{source_name}」不是对象，已跳过")
            continue

        src_label = catalog.card_name(source_cid) or str(source_name)

        raw_targets = rule.get("targets", [])
        target_cids: list[int] = []
        if not isinstance(raw_targets, list):
            _add_issue(issues, "warning", "invalid_value", f"{sp}.targets", f"出牌编排「{src_label}」targets 不是数组，已按空处理")
        else:
            for t_idx, t_name in enumerate(raw_targets):
                tid = _resolve_card_id(t_name, catalog, renames, base_renames)
                if tid is None:
                    _add_issue(issues, "warning", "unknown_card", f"{sp}.targets[{t_idx}]", f"出牌编排「{src_label}」目标卡未知「{t_name}」，已跳过")
                    continue
                if tid == source_cid:
                    _add_issue(issues, "warning", "sequence_self_reference", f"{sp}.targets[{t_idx}]", f"出牌编排「{src_label}」包含自引用目标卡，已移除")
                    continue
                if tid in target_cids:
                    _add_issue(
                        issues,
                        "info",
                        "duplicate_card",
                        f"{sp}.targets[{t_idx}]",
                        f"出牌编排「{src_label}」重复目标卡「{catalog.card_name(tid)}」，已去重",
                    )
                    continue
                if _would_create_cycle(graph, source_cid, tid):
                    _add_issue(
                        issues,
                        "warning",
                        "sequence_cycle",
                        f"{sp}.targets[{t_idx}]",
                        f"出牌编排「{src_label} -> {catalog.card_name(tid)}」会形成循环引用，已拦截移除",
                    )
                    continue
                target_cids.append(tid)

        before_dids: list[int] = []
        after_dids: list[int] = []
        waiting_dids: list[int] = []
        per_target_drinks: dict[str, dict[str, list[int]]] = {str(tid): {"before": [], "after": []} for tid in target_cids}

        if use_followup_fallback:
            use_bv = rule.get("use_black_vinegar", False)
            if type(use_bv) is not bool:
                _add_issue(issues, "warning", "invalid_value", f"{sp}.use_black_vinegar", f"use_black_vinegar 无效 {use_bv!r}，已按 false 处理")
                use_bv = False
            if use_bv and target_cids and _BLACK_VINEGAR_DRINK_ID in catalog.drink_ids:
                waiting_dids = [_BLACK_VINEGAR_DRINK_ID]
                _add_issue(
                    issues,
                    "info",
                    "legacy_followup_fallback",
                    f"{sp}.use_black_vinegar",
                    f"早期 followup_profiles「{src_label}」的 use_black_vinegar=true 已转为缺后续卡用饮「{catalog.drink_name(_BLACK_VINEGAR_DRINK_ID)}」",
                )
        else:
            raw_drinks = rule.get("drinks", {})
            if raw_drinks is None:
                raw_drinks = {}
            elif not isinstance(raw_drinks, dict):
                _add_issue(issues, "warning", "invalid_value", f"{sp}.drinks", f"出牌编排「{src_label}」drinks 不是对象，已忽略")
                raw_drinks = {}
            else:
                unknown_drink_keys = sorted(set(raw_drinks) - {"before", "after", "waiting", "targets"})
                if unknown_drink_keys:
                    _add_issue(issues, "warning", "deprecated_field", f"{sp}.drinks", f"编排饮料含不支持字段 {unknown_drink_keys}，已忽略")

            before_dids = _parse_drink_id_list(raw_drinks.get("before"), path=f"{sp}.drinks.before", catalog=catalog, issues=issues)
            after_dids = _parse_drink_id_list(raw_drinks.get("after"), path=f"{sp}.drinks.after", catalog=catalog, issues=issues)
            waiting_dids = _parse_drink_id_list(raw_drinks.get("waiting"), path=f"{sp}.drinks.waiting", catalog=catalog, issues=issues)

            raw_per_target = raw_drinks.get("targets", {})
            if raw_per_target is not None and not isinstance(raw_per_target, dict):
                _add_issue(issues, "warning", "invalid_value", f"{sp}.drinks.targets", "后续卡用饮不是对象，已忽略")
            elif isinstance(raw_per_target, dict):
                target_set = set(target_cids)
                for t_key, t_val in raw_per_target.items():
                    tp = f"{sp}.drinks.targets.{t_key}"
                    tcid = _resolve_card_id(t_key, catalog, renames, base_renames)
                    if tcid is None:
                        parsed_int = _parse_int_key(t_key)
                        if parsed_int in catalog.card_ids:
                            tcid = parsed_int
                    if tcid is None or tcid not in target_set:
                        _add_issue(issues, "warning", "sequence_orphan_target_drinks", tp, f"后续卡用饮「{t_key}」不在有效目标卡列表中，已忽略")
                        continue
                    if not isinstance(t_val, dict):
                        _add_issue(issues, "warning", "invalid_value", tp, "后续卡用饮配置不是对象，已忽略")
                        continue
                    extra_slots = sorted(set(t_val) - {"before", "after"})
                    if extra_slots:
                        _add_issue(issues, "warning", "deprecated_field", tp, f"后续卡用饮含不支持字段 {extra_slots}，已忽略")
                    t_before = _parse_drink_id_list(t_val.get("before"), path=f"{tp}.before", catalog=catalog, issues=issues)
                    t_after = _parse_drink_id_list(t_val.get("after"), path=f"{tp}.after", catalog=catalog, issues=issues)
                    slot_entry = per_target_drinks[str(tcid)]
                    slot_entry["before"] = list(dict.fromkeys([*slot_entry["before"], *t_before]))
                    slot_entry["after"] = list(dict.fromkeys([*slot_entry["after"], *t_after]))

        if not target_cids and waiting_dids:
            _add_issue(
                issues,
                "warning",
                "sequence_invalid_waiting",
                f"{sp}.drinks.waiting",
                f"出牌编排「{src_label}」无有效后续目标卡，已清空缺后续卡用饮",
            )
            waiting_dids = []

        if not target_cids and not before_dids and not after_dids:
            _add_issue(issues, "info", "empty_sequence_dropped", sp, f"出牌编排「{src_label}」无后续目标卡且无前后用饮，已过滤")
            continue

        default_wait = 3 if target_cids else 0
        raw_wt = rule.get("wait_turns", default_wait)
        if _is_int(raw_wt) and 0 <= raw_wt <= 6:
            wait_turns = raw_wt
        else:
            _add_issue(issues, "warning", "invalid_value", f"{sp}.wait_turns", f"等待回合无效 {raw_wt!r}，已回退 {default_wait}")
            wait_turns = default_wait

        raw_was = rule.get("wait_after_success", False)
        if type(raw_was) is bool:
            wait_after_success = raw_was
        else:
            _add_issue(issues, "warning", "invalid_value", f"{sp}.wait_after_success", f"wait_after_success 无效 {raw_was!r}，已回退 false")
            wait_after_success = False

        raw_policy = rule.get("target_policy", "normal")
        if isinstance(raw_policy, str) and raw_policy in VALID_TARGET_POLICIES:
            target_policy = raw_policy
        else:
            _add_issue(issues, "warning", "invalid_value", f"{sp}.target_policy", f"后续卡策略无效 {raw_policy!r}，已回退 normal")
            target_policy = "normal"

        seen_sources.add(source_cid)
        if target_cids:
            graph[source_cid] = list(target_cids)

        sequences_out.append(_build_sequence_entry(
            source_cid=source_cid,
            target_cids=target_cids,
            wait_turns=wait_turns,
            wait_after_success=wait_after_success,
            target_policy=target_policy,
            before_dids=before_dids,
            after_dids=after_dids,
            waiting_dids=waiting_dids,
            per_target_drinks=per_target_drinks,
            catalog=catalog,
        ))

    return sequences_out


def _convert_swap_out_options(
    raw_map: Any,
    *,
    path: str,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    base_renames: dict[str, str],
    issues: list[dict[str, str]],
) -> tuple[dict[str, dict[str, bool]], set[int]]:
    if not isinstance(raw_map, dict):
        _add_issue(issues, "warning", "invalid_value", path, "换出选项配置不是对象，已跳过")
        return {}, set()

    result: dict[str, dict[str, bool]] = {}
    explicit_allow_customized: set[int] = set()
    for card_name, rule in raw_map.items():
        rp = _join_path(path, str(card_name))
        cid = _resolve_card_id(card_name, catalog, renames, base_renames)
        if cid is None:
            _add_issue(issues, "warning", "unknown_card", rp, f"换出选项引用未知卡牌「{card_name}」，已跳过")
            continue
        if not isinstance(rule, dict):
            _add_issue(issues, "warning", "invalid_value", rp, f"卡牌「{card_name}」换出选项不是对象，已跳过")
            continue
        extra = sorted(set(rule) - {"prefer_uncustomized", "allow_customized"})
        if extra:
            _add_issue(issues, "warning", "deprecated_field", rp, f"换出选项含不支持字段 {extra}，已忽略")

        prefer_uncustomized = True
        if "prefer_uncustomized" in rule:
            if type(rule["prefer_uncustomized"]) is bool:
                prefer_uncustomized = rule["prefer_uncustomized"]
            else:
                _add_issue(issues, "warning", "invalid_value", f"{rp}.prefer_uncustomized", "prefer_uncustomized 不是布尔值，已回退 true")

        allow_customized = True
        if "allow_customized" in rule:
            if type(rule["allow_customized"]) is bool:
                allow_customized = rule["allow_customized"]
                if allow_customized is True:
                    explicit_allow_customized.add(cid)
            else:
                _add_issue(issues, "warning", "invalid_value", f"{rp}.allow_customized", "allow_customized 不是布尔值，已回退 true")

        result[str(cid)] = {
            "prefer_uncustomized": prefer_uncustomized,
            "allow_customized": allow_customized,
        }
    return result, explicit_allow_customized


def _convert_customizations(
    raw_selected: Any,
    *,
    path: str,
    catalog: StrategyCatalog,
    explicit_allow_customized: set[int],
    issues: list[dict[str, str]],
) -> list[dict[str, Any]]:
    if not isinstance(raw_selected, dict):
        _add_issue(issues, "warning", "invalid_value", path, "技能卡定制职业配置不是对象，已跳过")
        return []

    by_cid: dict[int, dict[str, Any]] = {}
    for raw_cid_key, raw_opts in raw_selected.items():
        cp = _join_path(path, str(raw_cid_key))
        cid = _parse_int_key(raw_cid_key)
        if cid is None or cid <= 0 or cid not in catalog.card_ids:
            _add_issue(issues, "warning", "unknown_card", cp, f"定制配置引用未知卡牌 ID {raw_cid_key!r}，已跳过")
            continue
        if cid not in catalog.custom_options_by_card_id:
            _add_issue(
                issues,
                "warning",
                "non_customizable_card",
                cp,
                f"卡牌「{catalog.card_name(cid)}」(id={cid}) 不在可定制目录中，已跳过",
            )
            continue

        card_name = catalog.card_name(cid) or f"#{cid}"
        card_options = catalog.custom_options_by_card_id[cid]
        maxima = catalog.custom_option_max_by_card_id[cid]
        options_int: dict[int, int] = {}

        if isinstance(raw_opts, list):
            if raw_opts:
                _add_issue(
                    issues,
                    "warning",
                    "legacy_custom_array",
                    cp,
                    f"卡牌「{card_name}」使用早期旧勾选数组格式 {raw_opts!r}，无法迁移目标次数，已保留空白定制槽",
                )
            else:
                _add_issue(issues, "info", "legacy_custom_array", cp, f"卡牌「{card_name}」旧空勾选数组已转为空白定制槽")
        elif isinstance(raw_opts, dict):
            for raw_oid_key, raw_count in raw_opts.items():
                op = _join_path(cp, str(raw_oid_key))
                oid = _parse_int_key(raw_oid_key)
                if oid is None:
                    _add_issue(issues, "warning", "invalid_value", op, f"定制项目 ID 无效 {raw_oid_key!r}，已跳过")
                    continue
                if oid < 0 and (-oid) // 10 == cid and 1 <= (-oid) % 10 <= len(card_options):
                    mapped_oid = card_options[(-oid) % 10 - 1]["id"]
                    _add_issue(
                        issues,
                        "info",
                        "custom_option_remap",
                        op,
                        f"卡牌「{card_name}」临时定制项 ID {oid} 已映射为正式 ID {mapped_oid}",
                    )
                    oid = mapped_oid
                if (cid, oid) in _HISTORICAL_CUSTOM_OPTION_REMAPS:
                    mapped_oid = _HISTORICAL_CUSTOM_OPTION_REMAPS[(cid, oid)]
                    _add_issue(
                        issues,
                        "info",
                        "custom_option_remap",
                        op,
                        f"卡牌「{card_name}」历史定制项 ID {oid} 已更新为 {mapped_oid}",
                    )
                    oid = mapped_oid
                if oid not in maxima:
                    _add_issue(issues, "warning", "unknown_custom_option", op, f"卡牌「{card_name}」不存在定制项 ID {oid}，已跳过")
                    continue
                if not _is_int(raw_count) or raw_count < 0:
                    _add_issue(issues, "warning", "invalid_value", op, f"卡牌「{card_name}」定制项 {oid} 目标次数无效 {raw_count!r}，已跳过")
                    continue
                if raw_count == 0:
                    continue
                count = raw_count
                if count > maxima[oid]:
                    _add_issue(
                        issues,
                        "warning",
                        "custom_count_clamped",
                        op,
                        f"卡牌「{card_name}」定制项 {oid} 目标次数 {count} 超过上限 {maxima[oid]}，已钳制为 {maxima[oid]}",
                    )
                    count = maxima[oid]
                if oid in options_int:
                    merged_count = min(maxima[oid], max(options_int[oid], count))
                    _add_issue(issues, "info", "custom_option_remap", op, f"卡牌「{card_name}」定制项 {oid} 映射后合并为 {merged_count}")
                    options_int[oid] = merged_count
                else:
                    options_int[oid] = count
        else:
            _add_issue(issues, "warning", "invalid_value", cp, f"卡牌「{card_name}」定制目标格式无效，已跳过")
            continue

        protect = cid not in explicit_allow_customized
        if not protect:
            _add_issue(
                issues,
                "info",
                "swap_out_protection_linkage",
                cp,
                f"卡牌「{card_name}」在旧换出选项中显式 allow_customized=true，已设 protect_from_swap_out=false",
            )
        by_cid[cid] = {
            "card_id": cid,
            "options": {str(oid): options_int[oid] for oid in sorted(options_int)},
            "protect_from_swap_out": protect,
        }

    return [by_cid[cid] for cid in sorted(by_cid)]


def _convert_default_drink_timing(
    raw: Any,
    *,
    path: str,
    issues: list[dict[str, str]],
) -> dict[str, Any]:
    if raw is None:
        return dict(_DEFAULT_DRINK_TIMING)
    if not isinstance(raw, dict):
        _add_issue(issues, "warning", "invalid_value", path, "默认用饮时机不是对象，已回退 remaining_turn=4")
        return dict(_DEFAULT_DRINK_TIMING)
    mode = raw.get("mode")
    if mode in ("never", "first_turn"):
        if "turn" in raw:
            _add_issue(issues, "info", "deprecated_field", f"{path}.turn", f"默认用饮模式为 {mode}，已移除多余 turn 字段")
        return {"mode": mode}
    if mode == "remaining_turn":
        turn = raw.get("turn")
        if _is_int(turn) and 1 <= turn <= 99:
            return {"mode": "remaining_turn", "turn": turn}
        _add_issue(issues, "warning", "invalid_value", f"{path}.turn", f"默认用饮回合无效 {turn!r}，已回退 4")
        return dict(_DEFAULT_DRINK_TIMING)
    _add_issue(issues, "warning", "invalid_value", f"{path}.mode", f"默认用饮模式无效 {mode!r}，已回退 remaining_turn=4")
    return dict(_DEFAULT_DRINK_TIMING)


def _convert_first_battle_policy(
    raw: Any,
    *,
    path: str,
    issues: list[dict[str, str]],
) -> dict[str, Any]:
    policy = dict(_DEFAULT_FIRST_BATTLE_POLICY)
    if raw is None:
        return policy
    if not isinstance(raw, dict):
        _add_issue(issues, "warning", "invalid_value", path, "一战饮料策略不是对象，已回退默认")
        return policy
    extra = sorted(set(raw) - set(_DEFAULT_FIRST_BATTLE_POLICY))
    if extra:
        _add_issue(issues, "warning", "deprecated_field", path, f"一战饮料策略含不支持字段 {extra}，已忽略")
    if "enabled" in raw:
        if type(raw["enabled"]) is bool:
            policy["enabled"] = raw["enabled"]
        else:
            _add_issue(issues, "warning", "invalid_value", f"{path}.enabled", f"一战饮料开关无效 {raw['enabled']!r}，已回退 true")
    for key in ("max_uses", "unconfigured_max_uses"):
        if key in raw:
            val = raw[key]
            if _is_int(val) and -1 <= val <= 4:
                policy[key] = val
            else:
                _add_issue(issues, "warning", "invalid_value", f"{path}.{key}", f"一战饮料限次 {key} 无效 {val!r}，已回退 -1")
    return policy


def _convert_drinks_section(
    raw_entries: Any,
    raw_default_timing: Any,
    raw_first_policy: Any,
    *,
    path: str,
    timing_path: str,
    policy_path: str,
    catalog: StrategyCatalog,
    renames: dict[str, str],
    issues: list[dict[str, str]],
) -> dict[str, Any]:
    default_timing = _convert_default_drink_timing(raw_default_timing, path=timing_path, issues=issues)
    first_battle_policy = _convert_first_battle_policy(raw_first_policy, path=policy_path, issues=issues)

    preferred_drink_ids: list[int] = []
    shop_buy_drink_ids: list[int] = []
    disabled_drink_ids: list[int] = []
    battle_rules: list[dict[str, Any]] = []

    if raw_entries is None:
        entries_list: list[Any] = []
    elif not isinstance(raw_entries, list):
        _add_issue(issues, "warning", "invalid_value", path, "饮料配置列表不是数组，已按空表处理")
        entries_list = []
    else:
        entries_list = raw_entries

    allowed_entry_keys = {
        "id",
        "name",
        "purchase_enabled",
        "use_timing",
        "first_battle_enabled",
        "second_battle_enabled",
        "first_battle_max_uses",
        "disabled",
        "before_card_targets",
    }
    seen_dids: set[int] = set()
    for idx, entry in enumerate(entries_list):
        ep = f"{path}[{idx}]"
        if not isinstance(entry, dict):
            _add_issue(issues, "warning", "invalid_value", ep, "饮料条目不是对象，已跳过")
            continue
        did = _resolve_drink_id(entry.get("id"), catalog)
        if did is None and "name" in entry:
            did = _resolve_drink_id(entry.get("name"), catalog)
        if did is None:
            _add_issue(issues, "warning", "unknown_drink", ep, f"未知饮料条目 {entry.get('id', entry.get('name'))!r}，已跳过")
            continue
        drink_name = catalog.drink_name(did) or f"#{did}"
        if did in seen_dids:
            _add_issue(issues, "info", "duplicate_drink", ep, f"重复饮料「{drink_name}」，已保留首次出现")
            continue
        seen_dids.add(did)

        extra = sorted(set(entry) - allowed_entry_keys)
        if extra:
            _add_issue(issues, "warning", "deprecated_field", ep, f"饮料「{drink_name}」含不支持字段 {extra}，已忽略")

        if "before_card_targets" in entry:
            raw_bct = entry["before_card_targets"]
            if isinstance(raw_bct, list):
                card_names = [renames.get(c, c) if isinstance(c, str) else str(c) for c in raw_bct]
                target_desc = "、".join(card_names) if card_names else "（空）"
            else:
                target_desc = repr(raw_bct)
            _add_issue(
                issues,
                "warning",
                "deprecated_before_card_targets",
                f"{ep}.before_card_targets",
                f"饮料「{drink_name}」包含已废弃关联卡牌 before_card_targets（{target_desc}），请在「出牌编排」中改配前置/后置用饮",
            )

        purchase_enabled = False
        if "purchase_enabled" in entry:
            if type(entry["purchase_enabled"]) is bool:
                purchase_enabled = entry["purchase_enabled"]
            else:
                _add_issue(issues, "warning", "invalid_value", f"{ep}.purchase_enabled", f"饮料「{drink_name}」purchase_enabled 无效，已按 false 处理")

        has_first = "first_battle_enabled" in entry
        has_second = "second_battle_enabled" in entry
        first_enabled = True
        if has_first:
            if type(entry["first_battle_enabled"]) is bool:
                first_enabled = entry["first_battle_enabled"]
            else:
                _add_issue(issues, "warning", "invalid_value", f"{ep}.first_battle_enabled", f"饮料「{drink_name}」一战开关无效，已按 true 处理")
        second_enabled = True
        if has_second:
            if type(entry["second_battle_enabled"]) is bool:
                second_enabled = entry["second_battle_enabled"]
            else:
                _add_issue(issues, "warning", "invalid_value", f"{ep}.second_battle_enabled", f"饮料「{drink_name}」二战开关无效，已按 true 处理")

        legacy_disabled = False
        if "disabled" in entry:
            if type(entry["disabled"]) is bool:
                legacy_disabled = entry["disabled"]
            else:
                _add_issue(issues, "warning", "invalid_value", f"{ep}.disabled", f"饮料「{drink_name}」disabled 无效，已按 false 处理")
            if has_first or has_second:
                _add_issue(issues, "info", "deprecated_field", f"{ep}.disabled", f"饮料「{drink_name}」已以一二战开关为准，忽略旧 disabled 字段")

        is_disabled = (
            (first_enabled is False and second_enabled is False)
            or (not has_first and not has_second and legacy_disabled)
        )
        if is_disabled:
            disabled_drink_ids.append(did)
            if purchase_enabled:
                _add_issue(
                    issues,
                    "warning",
                    "disabled_drink_purchase_dropped",
                    f"{ep}.purchase_enabled",
                    f"已禁用饮料「{drink_name}」原带有 purchase_enabled=true，v2 已移除禁用饮购买保护，已取消购买标记",
                )
            continue

        preferred_drink_ids.append(did)
        if purchase_enabled:
            shop_buy_drink_ids.append(did)

        first_max_uses = -1
        if "first_battle_max_uses" in entry:
            raw_limit = entry["first_battle_max_uses"]
            if _is_int(raw_limit) and -1 <= raw_limit <= 4:
                first_max_uses = raw_limit
            else:
                _add_issue(issues, "warning", "invalid_value", f"{ep}.first_battle_max_uses", f"饮料「{drink_name}」一战上限无效 {raw_limit!r}，已回退 -1")

        has_custom_flags = (first_enabled is False) or (second_enabled is False) or (first_max_uses != -1)
        raw_timing = entry.get("use_timing")

        if raw_timing is None:
            if not has_custom_flags:
                continue
            rule: dict[str, Any] = {
                "id": f"dr_{did}",
                "drink_id": did,
                "follow_default": True,
                "trigger": default_timing["mode"],
                "conditions": [],
                "retrieve_card_ids": [],
            }
            if default_timing["mode"] == "remaining_turn":
                rule["turn"] = default_timing["turn"]
        else:
            rule = _build_explicit_drink_rule(
                did=did,
                drink_name=drink_name,
                raw_timing=raw_timing,
                path=f"{ep}.use_timing",
                issues=issues,
            )

        if first_enabled is False:
            rule["first_battle_enabled"] = False
        if second_enabled is False:
            rule["second_battle_enabled"] = False
        if first_max_uses != -1:
            rule["first_battle_max_uses"] = first_max_uses
        battle_rules.append(rule)

    return {
        "preferred_drink_ids": preferred_drink_ids,
        "keep_drink_ids": list(preferred_drink_ids),
        "shop_buy_drink_ids": shop_buy_drink_ids,
        "disabled_drink_ids": disabled_drink_ids,
        "first_battle_policy": first_battle_policy,
        "default_timing": default_timing,
        "battle_rules": battle_rules,
    }


def _build_explicit_drink_rule(
    *,
    did: int,
    drink_name: str,
    raw_timing: Any,
    path: str,
    issues: list[dict[str, str]],
) -> dict[str, Any]:
    rule: dict[str, Any] = {
        "id": f"dr_{did}",
        "drink_id": did,
        "trigger": "never",
        "conditions": [],
        "retrieve_card_ids": [],
    }
    if not isinstance(raw_timing, dict):
        _add_issue(issues, "warning", "invalid_value", path, f"饮料「{drink_name}」use_timing 不是对象，已安全设为 never")
        return rule
    mode = raw_timing.get("mode")
    if mode in ("first_turn", "combo_only", "never"):
        rule["trigger"] = mode
        return rule
    if mode == "remaining_turn":
        turn = raw_timing.get("turn")
        if _is_int(turn) and 1 <= turn <= 99:
            rule["trigger"] = "remaining_turn"
            rule["turn"] = turn
            return rule
        _add_issue(issues, "warning", "invalid_value", f"{path}.turn", f"饮料「{drink_name}」remaining_turn 回合无效 {turn!r}，已安全设为 never")
        return rule
    _add_issue(issues, "warning", "invalid_value", f"{path}.mode", f"饮料「{drink_name}」use_timing.mode 无效 {mode!r}，已安全设为 never")
    return rule


_CUSTOM_SHOP_BOOL_KEYS: frozenset[str] = frozenset({
    "enabled",
    "interval_heal",
    "consult_buy_drink",
    "custom_end_buy_drink",
    "keep_drink_by_priority",
    "drink_fallback_buy",
})
_CUSTOM_SHOP_INT_KEYS: frozenset[str] = frozenset({"heal_reserve", "drink_reserve"})
_SCHEDULE_BOOL_KEYS: frozenset[str] = frozenset({
    "teacher_event",
    "lesson_redraw",
    "supply_redraw",
    *SCHEDULE_OPTIONAL_BOOL_FLAGS,
})


def _apply_schedule_patch(
    schedule: dict[str, Any],
    patch: dict[str, Any],
    *,
    path: str,
    issues: list[dict[str, str]],
) -> bool:
    applied_any = False
    valid_rest_days_written = False
    wrote_day3 = False
    wrote_day6 = False

    for key, val in patch.items():
        fp = _join_path(path, str(key))
        if key in ("lesson1_attr", "lesson2_attr"):
            if isinstance(val, str) and val in VALID_ATTRS:
                schedule[key] = val
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程属性 {key} 无效 {val!r}，已保留原值")
        elif key in ("lesson1_category", "lesson2_category"):
            if isinstance(val, str) and val in VALID_CATEGORIES:
                schedule[key] = val
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程卡类别 {key} 无效 {val!r}，已保留原值")
        elif key == "sp_priority":
            if isinstance(val, list) and len(val) == 3 and all(isinstance(v, str) for v in val) and set(val) == VALID_ATTRS:
                schedule["sp_priority"] = list(val)
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 sp_priority 无效 {val!r}，已保留原值")
        elif key == "rest_days":
            if (
                isinstance(val, list)
                and all(_is_int(d) and 1 <= d <= 6 for d in val)
                and len(set(val)) == len(val)
            ):
                schedule["rest_days"] = list(val)
                valid_rest_days_written = True
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 rest_days 无效 {val!r}，已保留原值")
        elif key == "day3_action":
            if isinstance(val, str) and val in VALID_DAY3_ACTIONS:
                schedule["day3_action"] = val
                wrote_day3 = True
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 day3_action 无效 {val!r}，已保留原值")
        elif key == "day6_action":
            if isinstance(val, str) and val in VALID_DAY6_ACTIONS:
                schedule["day6_action"] = val
                wrote_day6 = True
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 day6_action 无效 {val!r}，已保留原值")
        elif key in _SCHEDULE_BOOL_KEYS:
            if type(val) is bool:
                if key in SCHEDULE_OPTIONAL_BOOL_FLAGS and val is False:
                    schedule.pop(key, None)
                else:
                    schedule[key] = val
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程开关 {key} 不是布尔值 {val!r}，已保留原值")
        elif key == "second_swap_mode":
            if isinstance(val, str) and val in VALID_SECOND_SWAP_MODES:
                schedule["second_swap_mode"] = val
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 second_swap_mode 无效 {val!r}，已保留原值")
        elif key == "exam1_retry_threshold":
            if _is_int(val) and val >= 0:
                schedule["exam1_retry_threshold"] = val
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 exam1_retry_threshold 无效 {val!r}，已保留原值")
        elif key == "exam2_fail_policy":
            if isinstance(val, str) and val in VALID_EXAM2_FAIL_POLICIES:
                schedule["exam2_fail_policy"] = val
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 exam2_fail_policy 无效 {val!r}，已保留原值")
        elif key == "recall_swap_mode":
            if isinstance(val, str) and val in VALID_RECALL_SWAP_MODES:
                schedule["recall_swap_mode"] = val
                applied_any = True
            else:
                _add_issue(issues, "warning", "invalid_value", fp, f"日程 recall_swap_mode 无效 {val!r}，已保留原值")
        elif key == "use_items":
            if not isinstance(val, dict):
                _add_issue(issues, "warning", "invalid_value", fp, "日程 use_items 不是对象，已保留原值")
                continue
            target_items = schedule.get("use_items")
            if not isinstance(target_items, dict):
                target_items = {}
                schedule["use_items"] = target_items
            for item_key, item_val in val.items():
                if isinstance(item_key, str) and type(item_val) is bool:
                    target_items[item_key] = item_val
                    applied_any = True
                else:
                    _add_issue(issues, "warning", "invalid_value", f"{fp}.{item_key}", f"日程 use_items.{item_key} 无效 {item_val!r}，已忽略")
        elif key == "custom_shop":
            if not isinstance(val, dict):
                _add_issue(issues, "warning", "invalid_value", fp, "日程 custom_shop 不是对象，已保留原值")
                continue
            target_shop = schedule.get("custom_shop")
            if not isinstance(target_shop, dict):
                target_shop = blank_profession_strategy()["schedule"]["custom_shop"]
                schedule["custom_shop"] = target_shop
            for shop_key, shop_val in val.items():
                sp = f"{fp}.{shop_key}"
                if shop_key in _CUSTOM_SHOP_BOOL_KEYS:
                    if type(shop_val) is bool:
                        target_shop[shop_key] = shop_val
                        applied_any = True
                    else:
                        _add_issue(issues, "warning", "invalid_value", sp, f"商店开关 {shop_key} 不是布尔值 {shop_val!r}，已保留原值")
                elif shop_key in _CUSTOM_SHOP_INT_KEYS:
                    if _is_int(shop_val) and shop_val >= 0:
                        target_shop[shop_key] = shop_val
                        applied_any = True
                    else:
                        _add_issue(issues, "warning", "invalid_value", sp, f"商店预留 {shop_key} 无效 {shop_val!r}，已保留原值")
                else:
                    _add_issue(issues, "warning", "deprecated_field", sp, f"商店设置含不支持字段 `{shop_key}`，已忽略")
        else:
            _add_issue(issues, "warning", "deprecated_field", fp, f"日程设置含不支持字段 `{key}`，已忽略")

    if not valid_rest_days_written and (wrote_day3 or wrote_day6):
        rest_days = set(d for d in schedule.get("rest_days", [3, 6]) if _is_int(d) and 1 <= d <= 6)
        if wrote_day3:
            if schedule.get("day3_action") == "rest":
                rest_days.add(3)
            else:
                rest_days.discard(3)
        if wrote_day6:
            if schedule.get("day6_action") == "rest":
                rest_days.add(6)
            else:
                rest_days.discard(6)
        schedule["rest_days"] = sorted(rest_days)

    normalize_schedule_optional_flags(schedule)
    return applied_any


def _profession_stats(prof_cfg: dict[str, Any], *, schedule_overridden: bool) -> dict[str, Any]:
    battle = prof_cfg["battle"]
    acq = prof_cfg["acquisition"]
    drinks = prof_cfg["drinks"]
    return {
        "priority_cards": len(battle["priority_card_ids"]),
        "no_extra_turn_cards": len(battle["no_extra_turn_card_ids"]),
        "hold_priority_cards": len(battle["hold_priority_card_ids"]),
        "card_rules": len(battle["card_rules"]),
        "play_sequences": len(battle["play_sequences"]),
        "preferred_cards": len(acq["preferred_card_ids"]),
        "swap_out_cards": len(acq["swap_out_card_ids"]),
        "customizations": len(acq["customizations"]),
        "preferred_drinks": len(drinks["preferred_drink_ids"]),
        "shop_buy_drinks": len(drinks["shop_buy_drink_ids"]),
        "disabled_drinks": len(drinks["disabled_drink_ids"]),
        "drink_battle_rules": len(drinks["battle_rules"]),
        "schedule_overridden": schedule_overridden,
    }


def _issue_counts(issues: list[dict[str, str]]) -> dict[str, int]:
    return {
        "info": sum(1 for item in issues if item["level"] == "info"),
        "warning": sum(1 for item in issues if item["level"] == "warning"),
        "error": sum(1 for item in issues if item["level"] == "error"),
    }


def convert_legacy_strategy_data(
    *,
    cards_priority: Optional[dict[str, Any]] = None,
    drink_profiles: Optional[dict[str, Any]] = None,
    custom_card_selection: Optional[dict[str, Any]] = None,
    schedule_overrides_by_profession: Optional[dict[str, dict[str, Any]]] = None,
    apply_schedule_to_all_configured: bool = False,
    base_strategy: Optional[dict[str, Any]] = None,
    merge_mode: str = "merge",
    catalog: Optional[StrategyCatalog] = None,
    catalog_root: Optional[Path] = None,
) -> dict[str, Any]:
    """将旧版策略数据（cards_priority / drink_profiles / custom_card_selection + schedule patch）转为合法 Schema v2。"""
    if merge_mode not in ("merge", "overwrite"):
        raise ValueError(f"无效 merge_mode: {merge_mode!r}（仅支持 'merge' 或 'overwrite'）")

    cat = catalog if catalog is not None else load_catalog(catalog_root)
    renames = load_card_renames(catalog_root)
    base_renames = _build_base_renames(renames)
    issues: list[dict[str, str]] = []

    if merge_mode == "merge":
        strategy = copy.deepcopy(base_strategy) if base_strategy is not None else _load_default_strategy_v2(catalog_root)
        if not isinstance(strategy, dict):
            raise ValueError("base_strategy 必须是 JSON 对象")
        strategy["schema_version"] = SCHEMA_VERSION
        profs_root = strategy.setdefault("professions", {})
        if not isinstance(profs_root, dict):
            raise ValueError("base_strategy.professions 必须是 JSON 对象")
        for prof in PROFESSIONS:
            if prof not in profs_root or not isinstance(profs_root[prof], dict):
                profs_root[prof] = blank_profession_strategy(prof)
    else:
        strategy = blank_strategy_v2()

    # 1. 校验并预处理 cards_priority
    has_cards_input = cards_priority is not None
    cards_sections: dict[str, dict[str, Any]] = {key: {} for key in _CARDS_PRIORITY_MIGRATED_KEYS}
    if cards_priority is not None:
        if not isinstance(cards_priority, dict):
            _add_issue(issues, "warning", "invalid_structure", "cards_priority", "cards_priority 不是对象，已忽略")
            has_cards_input = False
        elif detect_legacy_share_payload(cards_priority):
            _add_issue(
                issues,
                "warning",
                "legacy_share_misplaced",
                "cards_priority",
                "检测到输入为旧版单职业分享 JSON（缺少 *_profiles 包装），非 config/hif/ 运行策略文件；请使用单职业分享转换接口或 --share-profession",
            )
            has_cards_input = False
        else:
            for key, val in cards_priority.items():
                if key in _CARDS_PRIORITY_MIGRATED_KEYS:
                    continue
                if key in _CARDS_PRIORITY_DEPRECATED_MESSAGES:
                    level, msg = _CARDS_PRIORITY_DEPRECATED_MESSAGES[key]
                    if key == "fallback" and val != "suggestion":
                        level = "warning"
                        msg = f"v2 已移除兜底模式 `fallback={val!r}`，已忽略"
                    _add_issue(issues, level, "deprecated_field", f"cards_priority.{key}", msg)
                else:
                    _add_issue(issues, "warning", "deprecated_field", f"cards_priority.{key}", f"未识别或已废弃字段 `{key}`，已忽略")
            for sec_key in _CARDS_PRIORITY_MIGRATED_KEYS:
                raw_sec = _check_profile_dict(cards_priority, sec_key, prefix="cards_priority", issues=issues)
                cards_sections[sec_key] = apply_card_renames(
                    raw_sec,
                    renames,
                    issues=issues,
                    path_prefix=f"cards_priority.{sec_key}",
                )

    # 2. 校验并预处理 drink_profiles
    has_drinks_input = drink_profiles is not None
    drink_prof_map: dict[str, Any] = {}
    drink_timing_map: dict[str, Any] = {}
    drink_first_policy_map: dict[str, Any] = {}
    if drink_profiles is not None:
        if not isinstance(drink_profiles, dict):
            _add_issue(issues, "warning", "invalid_structure", "hif_drink_profiles", "hif_drink_profiles 不是对象，已忽略")
            has_drinks_input = False
        elif detect_legacy_share_payload(drink_profiles):
            _add_issue(
                issues,
                "warning",
                "legacy_share_misplaced",
                "hif_drink_profiles",
                "检测到输入为旧版单职业分享 JSON，非 hif_drink_profiles.json 运行策略文件，已忽略",
            )
            has_drinks_input = False
        else:
            for key, val in drink_profiles.items():
                if key in ("profiles", "default_use_timing_profiles", "first_battle_policy_profiles"):
                    continue
                if key == "schema_version":
                    level = "info" if val == 1 else "warning"
                    _add_issue(issues, level, "deprecated_field", "hif_drink_profiles.schema_version", f"旧饮料配置 schema_version={val!r} 已升级至 v2")
                else:
                    _add_issue(issues, "warning", "deprecated_field", f"hif_drink_profiles.{key}", f"未识别或已废弃字段 `{key}`，已忽略")
            drink_prof_map = _check_profile_dict(drink_profiles, "profiles", prefix="hif_drink_profiles", issues=issues)
            drink_timing_map = _check_profile_dict(
                drink_profiles, "default_use_timing_profiles", prefix="hif_drink_profiles", issues=issues,
            )
            drink_first_policy_map = _check_profile_dict(
                drink_profiles, "first_battle_policy_profiles", prefix="hif_drink_profiles", issues=issues,
            )

    # 3. 校验并预处理 custom_card_selection
    has_custom_input = custom_card_selection is not None
    custom_prof_map: dict[str, Any] = {}
    if custom_card_selection is not None:
        if not isinstance(custom_card_selection, dict):
            _add_issue(issues, "warning", "invalid_structure", "hif_custom_card_selection", "hif_custom_card_selection 不是对象，已忽略")
            has_custom_input = False
        else:
            for key, val in custom_card_selection.items():
                if key == "profiles":
                    continue
                if key in ("version", "sourceRevision"):
                    _add_issue(issues, "info", "deprecated_field", f"hif_custom_card_selection.{key}", f"旧定制配置元字段 `{key}` 已忽略")
                elif key == "cards":
                    if isinstance(val, dict) and val:
                        _add_issue(
                            issues,
                            "warning",
                            "deprecated_field",
                            "hif_custom_card_selection.cards",
                            "检测到早期顶层全局 `cards` 定制配置（非按职业 profiles 结构），v2 需按职业配置，请核对并手动补录",
                        )
                    elif isinstance(val, list) and val:
                        _add_issue(
                            issues,
                            "warning",
                            "deprecated_field",
                            "hif_custom_card_selection.cards",
                            "检测到早期顶层 `cards` 勾选数组配置，无法按职业迁移，请核对并手动补录",
                        )
                    else:
                        _add_issue(issues, "info", "deprecated_field", "hif_custom_card_selection.cards", "旧顶层空 `cards` 字段已忽略")
                else:
                    _add_issue(issues, "warning", "deprecated_field", f"hif_custom_card_selection.{key}", f"未识别或已废弃字段 `{key}`，已忽略")
            custom_prof_map = _check_profile_dict(custom_card_selection, "profiles", prefix="hif_custom_card_selection", issues=issues)

    # 4. 校验 schedule_overrides_by_profession
    valid_schedule_overrides: dict[str, dict[str, Any]] = {}
    if schedule_overrides_by_profession is not None:
        if not isinstance(schedule_overrides_by_profession, dict):
            _add_issue(issues, "warning", "invalid_structure", "schedule_overrides", "日程覆盖参数不是对象，已忽略")
        else:
            for prof_key, patch in schedule_overrides_by_profession.items():
                if prof_key not in PROFESSIONS:
                    _add_issue(issues, "warning", "unknown_profession", f"schedule_overrides.{prof_key}", f"日程覆盖含未知职业 `{prof_key}`，已忽略")
                    continue
                if not isinstance(patch, dict):
                    _add_issue(issues, "warning", "invalid_structure", f"schedule_overrides.{prof_key}", "日程覆盖内容不是对象，已忽略")
                    continue
                if patch:
                    valid_schedule_overrides[prof_key] = copy.deepcopy(patch)

    # 5. 检查非全力/強気职业中非法出现的 hold_priority_profiles（即便该职业其余字段为空也要告警）
    if has_cards_input:
        for prof in PROFESSIONS:
            if prof in _ANOMALY_PROFESSIONS:
                continue
            raw_hold = cards_sections["hold_priority_profiles"].get(prof)
            if raw_hold is None:
                continue
            if not isinstance(raw_hold, dict):
                _add_issue(
                    issues,
                    "warning",
                    "unsupported_for_profession",
                    f"cards_priority.hold_priority_profiles.{prof}",
                    f"{prof} 职业不支持保留卡设置，已跳过",
                )
            elif raw_hold.get("cards") or raw_hold.get("ordered") is True:
                _add_issue(
                    issues,
                    "warning",
                    "unsupported_for_profession",
                    f"cards_priority.hold_priority_profiles.{prof}",
                    f"{prof} 职业不支持保留卡设置，已跳过 hold_priority_profiles.{prof}",
                )

    # 6. 按职业预计算各分区是否有真实旧数据，避免 merge 模式按全局文件标志误清空他区
    prof_has_cards_map = {
        prof: has_cards_input and _profession_has_cards_data(prof, cards_sections)
        for prof in PROFESSIONS
    }
    prof_has_drinks_map = {
        prof: has_drinks_input and _profession_has_drink_data(prof, drink_prof_map, drink_timing_map, drink_first_policy_map)
        for prof in PROFESSIONS
    }
    prof_has_custom_map = {
        prof: has_custom_input and _profession_has_custom_data(prof, custom_prof_map)
        for prof in PROFESSIONS
    }
    converted_professions: list[str] = [
        prof
        for prof in PROFESSIONS
        if prof_has_cards_map[prof] or prof_has_drinks_map[prof] or prof_has_custom_map[prof] or prof in valid_schedule_overrides
    ]

    # 决定 schedule 广播目标
    schedule_for_prof: dict[str, dict[str, Any]] = dict(valid_schedule_overrides)
    if apply_schedule_to_all_configured and valid_schedule_overrides:
        if len(valid_schedule_overrides) == 1:
            src_prof, src_patch = next(iter(valid_schedule_overrides.items()))
            broadcast_targets = [p for p in converted_professions if p != src_prof]
            for target_prof in broadcast_targets:
                schedule_for_prof[target_prof] = copy.deepcopy(src_patch)
            if broadcast_targets:
                _add_issue(
                    issues,
                    "info",
                    "schedule_broadcast",
                    "schedule",
                    f"已将「{src_prof}」的旧实例日程配置同步应用至全部已转换职业（{'、'.join(converted_professions)}）",
                )
        else:
            _add_issue(
                issues,
                "info",
                "schedule_broadcast",
                "schedule",
                f"检测到多个来源职业的日程配置（{'、'.join(valid_schedule_overrides)}），各职业分别应用自身日程，不跨职业广播",
            )

    # 7. 逐职业转换
    applied_schedule_profs: set[str] = set()
    for prof in converted_professions:
        if merge_mode == "merge":
            prof_cfg = copy.deepcopy(strategy["professions"][prof])
        else:
            prof_cfg = blank_profession_strategy(prof)

        explicit_allow_customized: set[int] = set()
        write_cards = has_cards_input and (merge_mode == "overwrite" or prof_has_cards_map[prof])
        write_custom = has_custom_input and (merge_mode == "overwrite" or prof_has_custom_map[prof])
        write_drinks = has_drinks_input and (merge_mode == "overwrite" or prof_has_drinks_map[prof])

        if write_cards:
            battle_cfg = blank_profession_strategy(prof)["battle"]
            if prof in cards_sections["priority_profiles"]:
                prio_ids, prio_values = _convert_priority_list(
                    cards_sections["priority_profiles"][prof],
                    path=f"cards_priority.priority_profiles.{prof}",
                    catalog=cat,
                    renames=renames,
                    base_renames=base_renames,
                    issues=issues,
                )
                battle_cfg["priority_card_ids"] = prio_ids
                if prio_values:
                    battle_cfg["priority_values"] = prio_values

            if prof in cards_sections["unknown_priority_profiles"]:
                raw_unk = cards_sections["unknown_priority_profiles"][prof]
                if _is_number(raw_unk) and float(raw_unk) >= 0:
                    battle_cfg["unknown_priority"] = float(raw_unk)
                else:
                    default_unk = _default_unknown_priority(prof)
                    _add_issue(
                        issues,
                        "warning",
                        "invalid_value",
                        f"cards_priority.unknown_priority_profiles.{prof}",
                        f"兜底优先级无效 {raw_unk!r}，已回退职业默认 {default_unk:g}",
                    )
                    battle_cfg["unknown_priority"] = default_unk

            if prof in cards_sections["no_extra_turn_profiles"]:
                battle_cfg["no_extra_turn_card_ids"] = _convert_card_name_list(
                    cards_sections["no_extra_turn_profiles"][prof],
                    path=f"cards_priority.no_extra_turn_profiles.{prof}",
                    catalog=cat,
                    renames=renames,
                    base_renames=base_renames,
                    issues=issues,
                )

            if prof in _ANOMALY_PROFESSIONS and prof in cards_sections["hold_priority_profiles"]:
                raw_hold = cards_sections["hold_priority_profiles"][prof]
                hp = f"cards_priority.hold_priority_profiles.{prof}"
                if not isinstance(raw_hold, dict):
                    _add_issue(issues, "warning", "invalid_value", hp, "保留卡配置不是对象，已忽略")
                else:
                    if "ordered" in raw_hold:
                        if type(raw_hold["ordered"]) is bool:
                            battle_cfg["hold_priority_ordered"] = raw_hold["ordered"]
                        else:
                            _add_issue(issues, "warning", "invalid_value", f"{hp}.ordered", "保留卡 ordered 不是布尔值，已按 v1 默认 false 处理")
                            battle_cfg["hold_priority_ordered"] = False
                    else:
                        # v1 显式存在该职业对象但缺 ordered 时默认为 false（不同于 v2 空白默认 true）
                        battle_cfg["hold_priority_ordered"] = False
                    if "cards" in raw_hold:
                        battle_cfg["hold_priority_card_ids"] = _convert_card_name_list(
                            raw_hold["cards"],
                            path=f"{hp}.cards",
                            catalog=cat,
                            renames=renames,
                            base_renames=base_renames,
                            issues=issues,
                        )

            if prof in cards_sections["unconfigured_card_preference_profiles"]:
                pref, policy = _convert_unconfigured_preference(
                    cards_sections["unconfigured_card_preference_profiles"][prof],
                    path=f"cards_priority.unconfigured_card_preference_profiles.{prof}",
                    issues=issues,
                )
                battle_cfg["unconfigured_card_preference"] = pref
                battle_cfg["unconfigured_card_policy"] = policy

            card_rules: list[dict[str, Any]] = []
            if prof in cards_sections["conditional_priority_profiles"]:
                card_rules.extend(_convert_conditional_priorities(
                    cards_sections["conditional_priority_profiles"][prof],
                    profession=prof,
                    path=f"cards_priority.conditional_priority_profiles.{prof}",
                    catalog=cat,
                    renames=renames,
                    base_renames=base_renames,
                    issues=issues,
                ))
            if prof in cards_sections["use_condition_profiles"]:
                card_rules.extend(_convert_use_conditions(
                    cards_sections["use_condition_profiles"][prof],
                    profession=prof,
                    path=f"cards_priority.use_condition_profiles.{prof}",
                    catalog=cat,
                    renames=renames,
                    base_renames=base_renames,
                    issues=issues,
                ))
            battle_cfg["card_rules"] = card_rules

            battle_cfg["play_sequences"] = _convert_play_sequences(
                cards_sections["play_sequence_profiles"].get(prof),
                cards_sections["followup_profiles"].get(prof),
                path=f"cards_priority.play_sequence_profiles.{prof}",
                followup_path=f"cards_priority.followup_profiles.{prof}",
                catalog=cat,
                renames=renames,
                base_renames=base_renames,
                issues=issues,
            )

            prof_cfg["battle"] = battle_cfg

            acq_cfg = prof_cfg.setdefault("acquisition", blank_profession_strategy(prof)["acquisition"])
            acq_cfg["preferred_card_ids"] = (
                _convert_card_name_list(
                    cards_sections["preferred_acquisition_profiles"][prof],
                    path=f"cards_priority.preferred_acquisition_profiles.{prof}",
                    catalog=cat,
                    renames=renames,
                    base_renames=base_renames,
                    issues=issues,
                    allow_dict_name=True,
                    expect_dict_name=True,
                )
                if prof in cards_sections["preferred_acquisition_profiles"]
                else []
            )
            acq_cfg["swap_out_card_ids"] = (
                _convert_card_name_list(
                    cards_sections["swap_out_priority_profiles"][prof],
                    path=f"cards_priority.swap_out_priority_profiles.{prof}",
                    catalog=cat,
                    renames=renames,
                    base_renames=base_renames,
                    issues=issues,
                    allow_dict_name=True,
                )
                if prof in cards_sections["swap_out_priority_profiles"]
                else []
            )
            if prof in cards_sections["swap_out_options_profiles"]:
                swap_opts, explicit_allow_customized = _convert_swap_out_options(
                    cards_sections["swap_out_options_profiles"][prof],
                    path=f"cards_priority.swap_out_options_profiles.{prof}",
                    catalog=cat,
                    renames=renames,
                    base_renames=base_renames,
                    issues=issues,
                )
                acq_cfg["swap_out_options"] = swap_opts
            else:
                acq_cfg["swap_out_options"] = {}
        else:
            # 仅提供 custom_card_selection 时，从现有 swap_out_options 读取显式 allow_customized 保持联动一致
            existing_swap_opts = (prof_cfg.get("acquisition") or {}).get("swap_out_options") or {}
            if isinstance(existing_swap_opts, dict):
                for cid_key, rule in existing_swap_opts.items():
                    cid_int = _parse_int_key(cid_key)
                    if cid_int is not None and isinstance(rule, dict) and rule.get("allow_customized") is True:
                        explicit_allow_customized.add(cid_int)

        if write_custom:
            acq_cfg = prof_cfg.setdefault("acquisition", blank_profession_strategy(prof)["acquisition"])
            if prof in custom_prof_map:
                acq_cfg["customizations"] = _convert_customizations(
                    custom_prof_map[prof],
                    path=f"hif_custom_card_selection.profiles.{prof}",
                    catalog=cat,
                    explicit_allow_customized=explicit_allow_customized,
                    issues=issues,
                )
            else:
                acq_cfg["customizations"] = []
        elif write_cards and explicit_allow_customized:
            # 反向联动：merge 保留既有定制项时，若新迁入的 swap_out_options 显式允许换出定制版，须关闭保护防投影反覆写
            existing_custs = (prof_cfg.get("acquisition") or {}).get("customizations")
            if isinstance(existing_custs, list):
                for entry in existing_custs:
                    if not isinstance(entry, dict):
                        continue
                    cid_val = entry.get("card_id")
                    if (
                        _is_int(cid_val)
                        and cid_val in explicit_allow_customized
                        and entry.get("protect_from_swap_out", True) is not False
                    ):
                        entry["protect_from_swap_out"] = False
                        card_label = cat.card_name(cid_val) or f"#{cid_val}"
                        _add_issue(
                            issues,
                            "info",
                            "swap_out_protection_linkage",
                            f"professions.{prof}.acquisition.customizations",
                            f"卡牌「{card_label}」在旧换出选项中显式 allow_customized=true，已同步将既有定制项 protect_from_swap_out 设为 false",
                        )

        acq_cfg = prof_cfg.setdefault("acquisition", blank_profession_strategy(prof)["acquisition"])
        if write_cards or merge_mode == "overwrite":
            acq_cfg["auto_clear_trouble"] = True
        else:
            acq_cfg.setdefault("auto_clear_trouble", True)

        if write_drinks:
            prof_cfg["drinks"] = _convert_drinks_section(
                drink_prof_map.get(prof),
                drink_timing_map.get(prof),
                drink_first_policy_map.get(prof),
                path=f"hif_drink_profiles.profiles.{prof}",
                timing_path=f"hif_drink_profiles.default_use_timing_profiles.{prof}",
                policy_path=f"hif_drink_profiles.first_battle_policy_profiles.{prof}",
                catalog=cat,
                renames=renames,
                issues=issues,
            )

        if prof in schedule_for_prof:
            if _apply_schedule_patch(
                prof_cfg["schedule"],
                schedule_for_prof[prof],
                path=f"schedule_overrides.{prof}",
                issues=issues,
            ):
                applied_schedule_profs.add(prof)

        strategy["professions"][prof] = prof_cfg

    # 8. 最终 Schema v2 严格校验门禁
    errors = validate_strategy_v2(strategy, catalog=cat)
    if errors:
        raise ValueError(f"转换后的 strategy_v2 未通过校验: {'; '.join(errors)}")

    stats: dict[str, Any] = {
        "merge_mode": merge_mode,
        "converted_professions": list(converted_professions),
        "issue_counts": _issue_counts(issues),
        "professions": {
            prof: _profession_stats(strategy["professions"][prof], schedule_overridden=prof in applied_schedule_profs)
            for prof in converted_professions
        },
    }
    return {
        "strategy": strategy,
        "converted_professions": converted_professions,
        "issues": issues,
        "stats": stats,
    }


def convert_legacy_share_to_v2(
    payload: dict[str, Any],
    *,
    profession: str,
    catalog: Optional[StrategyCatalog] = None,
    catalog_root: Optional[Path] = None,
) -> dict[str, Any]:
    """将旧版单职业分享 JSON 转为合法 MaaGakumasu-HIF-strategy-v2 分享包。"""
    if profession not in PROFESSIONS:
        raise ValueError(f"未知职业: {profession!r}")
    if not isinstance(payload, dict):
        raise ValueError("旧版分享数据必须是 JSON 对象")
    if payload.get("format") == SHARE_FORMAT:
        raise ValueError("输入已是 Schema v2 分享包，无需旧版转换")

    cat = catalog if catalog is not None else load_catalog(catalog_root)
    pre_issues: list[dict[str, str]] = []

    raw_format = payload.get("format")
    if raw_format is not None and raw_format != _LEGACY_SHARE_FORMAT:
        _add_issue(pre_issues, "warning", "unexpected_format", "format", f"分享文件 format={raw_format!r} 非标准旧版格式，仍尝试按旧分享结构转换")

    raw_prof = payload.get("profession")
    if isinstance(raw_prof, str) and raw_prof in PROFESSIONS and raw_prof != profession:
        _add_issue(
            pre_issues,
            "warning",
            "share_profession_mismatch",
            "profession",
            f"旧分享文件标注职业为「{raw_prof}」，已按指定目标职业「{profession}」转换",
        )

    cards_priority: dict[str, Any] = {}
    if "priority" in payload:
        cards_priority["priority_profiles"] = {profession: payload["priority"]}
    if "unknown_priority" in payload:
        cards_priority["unknown_priority_profiles"] = {profession: payload["unknown_priority"]}
    if "unconfigured_card_preference" in payload:
        cards_priority["unconfigured_card_preference_profiles"] = {profession: payload["unconfigured_card_preference"]}
    if "no_extra_turn" in payload:
        cards_priority["no_extra_turn_profiles"] = {profession: payload["no_extra_turn"]}
    if "hold_priority" in payload:
        cards_priority["hold_priority_profiles"] = {profession: payload["hold_priority"]}
    if "conditional_priorities" in payload:
        cards_priority["conditional_priority_profiles"] = {profession: payload["conditional_priorities"]}
    elif "conditional_priority" in payload:
        cards_priority["conditional_priority_profiles"] = {profession: payload["conditional_priority"]}
    if "use_conditions" in payload:
        cards_priority["use_condition_profiles"] = {profession: payload["use_conditions"]}
    if "play_sequences" in payload:
        cards_priority["play_sequence_profiles"] = {profession: payload["play_sequences"]}
    if "followups" in payload:
        cards_priority["followup_profiles"] = {profession: payload["followups"]}

    include_acquisition = False
    if "acquisition" in payload:
        cards_priority["preferred_acquisition_profiles"] = {profession: payload["acquisition"]}
        include_acquisition = True
    elif "preferred_acquisition" in payload:
        cards_priority["preferred_acquisition_profiles"] = {profession: payload["preferred_acquisition"]}
        include_acquisition = True
    if "swap_out" in payload:
        cards_priority["swap_out_priority_profiles"] = {profession: payload["swap_out"]}
        include_acquisition = True
    elif "swap_out_priority" in payload:
        cards_priority["swap_out_priority_profiles"] = {profession: payload["swap_out_priority"]}
        include_acquisition = True
    if "swap_out_options" in payload:
        cards_priority["swap_out_options_profiles"] = {profession: payload["swap_out_options"]}
        include_acquisition = True

    custom_selection: Optional[dict[str, Any]] = None
    if "customizations" in payload:
        custom_selection = {"profiles": {profession: payload["customizations"]}}
        include_acquisition = True

    drink_profiles_wrapped: Optional[dict[str, Any]] = None
    include_drinks = False
    if "drinks" in payload or "default_use_timing" in payload or "first_battle_policy" in payload:
        include_drinks = True
        drink_profiles_wrapped = {}
        raw_drinks = payload.get("drinks")
        if isinstance(raw_drinks, list):
            drink_profiles_wrapped["profiles"] = {profession: raw_drinks}
        elif isinstance(raw_drinks, dict):
            entries = raw_drinks.get("entries", raw_drinks.get("items", raw_drinks.get("profiles")))
            if isinstance(entries, list):
                drink_profiles_wrapped["profiles"] = {profession: entries}
            elif isinstance(entries, dict) and profession in entries:
                drink_profiles_wrapped["profiles"] = {profession: entries[profession]}
            if "default_use_timing" in raw_drinks:
                drink_profiles_wrapped["default_use_timing_profiles"] = {profession: raw_drinks["default_use_timing"]}
            if "first_battle_policy" in raw_drinks:
                drink_profiles_wrapped["first_battle_policy_profiles"] = {profession: raw_drinks["first_battle_policy"]}
        elif raw_drinks is not None:
            _add_issue(pre_issues, "warning", "invalid_value", "drinks", "旧分享文件 drinks 字段格式无效，已按空处理")
            drink_profiles_wrapped["profiles"] = {profession: []}
        if "default_use_timing" in payload:
            drink_profiles_wrapped["default_use_timing_profiles"] = {profession: payload["default_use_timing"]}
        if "first_battle_policy" in payload:
            drink_profiles_wrapped["first_battle_policy_profiles"] = {profession: payload["first_battle_policy"]}

    if "recognition" in payload:
        _add_issue(pre_issues, "info", "deprecated_field", "recognition", "旧版分享中的 `recognition` 识别白名单在 v2 已废弃，已忽略")

    known_share_top_keys = {
        "format",
        "version",
        "profession",
        "recognition",
        "default_use_timing",
        "first_battle_policy",
        *_LEGACY_SHARE_KEYS,
    }
    for key in payload:
        if key not in known_share_top_keys:
            _add_issue(pre_issues, "warning", "deprecated_field", str(key), f"旧版分享含未识别或已废弃字段 `{key}`，已忽略")

    converted = convert_legacy_strategy_data(
        cards_priority=cards_priority or None,
        drink_profiles=drink_profiles_wrapped,
        custom_card_selection=custom_selection,
        merge_mode="overwrite",
        catalog=cat,
        catalog_root=catalog_root,
    )
    issues = [*pre_issues, *converted["issues"]]

    # 空卡表分享文件若显式携带 hold_priority.ordered（全力/強気），仍忠实保留该布尔值
    if (
        profession not in converted["converted_professions"]
        and profession in _ANOMALY_PROFESSIONS
        and isinstance(payload.get("hold_priority"), dict)
    ):
        raw_ordered = payload["hold_priority"].get("ordered")
        if type(raw_ordered) is bool:
            converted["strategy"]["professions"][profession]["battle"]["hold_priority_ordered"] = raw_ordered
        elif "ordered" not in payload["hold_priority"]:
            converted["strategy"]["professions"][profession]["battle"]["hold_priority_ordered"] = False

    modules = list(strategy_v2.REQUIRED_SHARE_MODULES)
    if include_acquisition:
        modules.append("acquisition")
    if include_drinks:
        modules.append("drinks")

    share = export_share_package(converted["strategy"], profession, modules=modules, catalog=cat)
    share_errors = validate_share_package(share, expected_profession=profession, catalog=cat)
    if share_errors:
        raise ValueError(f"生成的 v2 分享包校验失败: {'; '.join(share_errors)}")

    stats: dict[str, Any] = {
        "profession": profession,
        "modules": modules,
        "issue_counts": _issue_counts(issues),
        "profession_stats": _profession_stats(converted["strategy"]["professions"][profession], schedule_overridden=False),
    }
    return {
        "share": share,
        "issues": issues,
        "stats": stats,
    }
