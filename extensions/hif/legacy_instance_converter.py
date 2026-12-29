"""旧版 HIF 实例与任务选项提取及适配模块（严格零 maa / 零 cv2 导入）。"""
from __future__ import annotations

import re
import copy
from typing import Any, Iterable, Optional

from extensions.hif.strategy_v2 import (
    PROFESSIONS,
    VALID_ATTRS,
    VALID_CATEGORIES,
    VALID_DAY3_ACTIONS,
    VALID_DAY6_ACTIONS,
    VALID_SECOND_SWAP_MODES,
)

# 迁入 strategy_v2.json 的 18 个旧任务选项名（对应 16 组日程/商店/重抽/换卡字段）
MIGRATED_SCHEDULE_OPTION_NAMES: frozenset[str] = frozenset({
    "HIF.老师活动",
    "HIF.第1次授业属性",
    "HIF.第1次授业卡类别",
    "HIF.第2次授业属性",
    "HIF.第2次授业卡类别",
    "HIF.SP第一优先级",
    "HIF.SP第二优先级",
    "HIF.第3天行动",
    "HIF.第6天行动",
    "HIF.第二次授业：优先换出首次换入卡",
    "HIF.第二次授业：相谈删除本次换入卡",
    "HIF.授业再抽选",
    "HIF.支给再抽选",
    "HIF.所持上限页按优先级保留",
    "HIF.相谈购买饮料",
    "HIF.自定义卡后购买饮料",
    "HIF.HIF中场休息回血",
    "HIF.HIF技能卡定制",
})

# 4 个已收敛至「HIF 策略」页的纯按钮占位选项
RETIRED_BUTTON_OPTION_NAMES: frozenset[str] = frozenset({
    "HIF.HIF优先获取卡配置",
    "HIF.HIF授业优先换出卡配置",
    "HIF.HIF饮料配置",
    "HIF.HIF自定义卡配置",
})

# 已移除的旧版任务选项
RETIRED_LEGACY_OPTION_NAMES: frozenset[str] = frozenset({
    "HIF.HIF Debug",
    "HIF.国民脚光等待回合",
    "HIF.HIF本战流程配置",
})

LEGACY_RESOURCE_RENAMES: dict[str, str] = {
    "插件版汉化": "官服",
    "DMM插件汉化版": "DMM",
}

_REMOVED_HIF_OPTION_NAMES: frozenset[str] = (
    MIGRATED_SCHEDULE_OPTION_NAMES | RETIRED_BUTTON_OPTION_NAMES | RETIRED_LEGACY_OPTION_NAMES
)

_LEGACY_HIF_TASK_NAME = "HIF培育"
_CANONICAL_HIF_TASK_NAME = "HIF本战"
_HIF_TASK_ENTRY = "ProduceHIF"
_LEGACY_HIF_TASK_LABEL = "$HIF培育"
_CANONICAL_HIF_TASK_LABEL = "$HIF本战"
_LEGACY_HIF_TASK_DOC = "$HIF培育说明"
_CANONICAL_HIF_TASK_DOC = "$HIF本战说明"
_HISTORY_SEPARATOR = "<|||>"
_LEGACY_HIF_HISTORY_KEYS = frozenset({
    f"{_LEGACY_HIF_TASK_NAME}{_HISTORY_SEPARATOR}{_HIF_TASK_ENTRY}",
    f"{_LEGACY_HIF_TASK_NAME}:{_HIF_TASK_ENTRY}",
})
_CANONICAL_HIF_HISTORY_KEY = f"{_CANONICAL_HIF_TASK_NAME}{_HISTORY_SEPARATOR}{_HIF_TASK_ENTRY}"

_COUNT_OPTION_NAME = "HIF.培育次数"
_LEGACY_MANUAL_COUNT_OPTION_NAME = "HIF.手动输入培育次数"
_LEGACY_MANUAL_CASE_NAME = "手动输入次数"
_COUNT_FIELD_NAME = "produce_times"
_INFINITE_COUNT_VALUE = "∞"
_MIN_PRODUCE_COUNT = 1
_MAX_PRODUCE_COUNT = 999
_DEFAULT_PRODUCE_COUNT = 1

_DEBUG_OPTION_NAME = "HIF.HIF Debug"
_COMBO_WAIT_OPTION_NAME = "HIF.国民脚光等待回合"
_PROFESSION_OPTION_NAME = "HIF.角色职业"
_DEFAULT_PROFESSION = "集中"
_SP_DEFAULT_ORDER: tuple[str, ...] = ("Da", "Vo", "Vi")

_YES_NO_CASES: tuple[str, str] = ("Yes", "No")
# 高危反转项：全表唯一 index 0=No, 1=Yes 的开关（其余 11 个旧 switch 均为 0=Yes, 1=No）
_KEEP_DRINK_CASES: tuple[str, str] = ("No", "Yes")
_ATTR_CASES: tuple[str, str, str] = ("Vo", "Da", "Vi")
_CATEGORY_CASES: tuple[str, str, str] = ("好调/好印象/強気", "集中/干劲/全力", "不限")

_LEGACY_OPTION_SPECS: dict[str, tuple[tuple[str, ...], str]] = {
    _PROFESSION_OPTION_NAME: (PROFESSIONS, _DEFAULT_PROFESSION),
    "HIF.老师活动": (_YES_NO_CASES, "No"),
    "HIF.第1次授业属性": (_ATTR_CASES, "Vo"),
    "HIF.第1次授业卡类别": (_CATEGORY_CASES, "好调/好印象/強気"),
    "HIF.第2次授业属性": (_ATTR_CASES, "Vo"),
    "HIF.第2次授业卡类别": (_CATEGORY_CASES, "好调/好印象/強気"),
    "HIF.SP第一优先级": (_ATTR_CASES, "Da"),
    "HIF.SP第二优先级": (_ATTR_CASES, "Vo"),
    "HIF.第3天行动": (("rest", "supply"), "rest"),
    "HIF.第6天行动": (("rest", "consult"), "rest"),
    "HIF.第二次授业：优先换出首次换入卡": (_YES_NO_CASES, "No"),
    "HIF.第二次授业：相谈删除本次换入卡": (_YES_NO_CASES, "No"),
    "HIF.授业再抽选": (_YES_NO_CASES, "Yes"),
    "HIF.支给再抽选": (_YES_NO_CASES, "No"),
    "HIF.所持上限页按优先级保留": (_KEEP_DRINK_CASES, "No"),
    "HIF.相谈购买饮料": (_YES_NO_CASES, "No"),
    "HIF.自定义卡后购买饮料": (_YES_NO_CASES, "No"),
    "HIF.HIF中场休息回血": (_YES_NO_CASES, "No"),
    "HIF.HIF技能卡定制": (_YES_NO_CASES, "Yes"),
    _DEBUG_OPTION_NAME: (_YES_NO_CASES, "No"),
}

_CATEGORY_CANONICAL_MAP: dict[str, str] = {
    "好调/好印象/強気": "好调",
    "好调": "好调",
    "集中/干劲/全力": "集中",
    "集中": "集中",
    "不限": "不限",
}

_CATEGORY_CASE_ALIASES: dict[str, str] = {
    "好调": "好调/好印象/強気",
    "集中": "集中/干劲/全力",
}

_SIGNED_ASCII_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_BAK_SUFFIX = ".before-task-state-v1.bak"


def _make_issue(level: str, category: str, path: str, message: str) -> dict[str, str]:
    return {
        "level": level,
        "category": category,
        "path": path,
        "message": message,
    }


def _join_path(prefix: str, suffix: str) -> str:
    if not prefix:
        return suffix
    if not suffix:
        return prefix
    return f"{prefix}:{suffix}"


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _option_name(item: Any) -> Optional[str]:
    if isinstance(item, dict):
        name = item.get("name")
        return name if isinstance(name, str) and name else None
    if isinstance(item, str) and item:
        return item
    return None


def _iter_options_recursive(options: Any) -> Iterable[dict[str, Any]]:
    """按先顶层后 sub_options 递归遍历选项（支持字符串简写，忽略 null 与非法元素）。"""
    if not isinstance(options, list):
        return
    queue: list[Any] = list(options)
    seen_ids: set[int] = set()
    while queue:
        item = queue.pop(0)
        if isinstance(item, str) and item:
            yield {"name": item}
            continue
        if not isinstance(item, dict):
            continue
        obj_id = id(item)
        if obj_id in seen_ids:
            continue
        seen_ids.add(obj_id)
        yield item
        sub_options = item.get("sub_options")
        if isinstance(sub_options, list):
            queue.extend(sub_options)


def _index_options(options: Any) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for opt in _iter_options_recursive(options):
        name = _option_name(opt)
        if name and name not in indexed:
            indexed[name] = opt
    return indexed


def _resolve_option_case(
    option: dict[str, Any],
    option_name: str,
    *,
    source_label: str,
    issues: list[dict[str, str]],
    aliases: Optional[dict[str, str]] = None,
) -> str:
    """按 MFAAvalonia v2.17 规则解析选项值：优先非空 selected_case，再查专属 case 表的 index，否则跟随默认。"""
    cases, default_case = _LEGACY_OPTION_SPECS[option_name]
    raw_selected = option.get("selected_case")
    if isinstance(raw_selected, str) and raw_selected.strip():
        candidate = raw_selected.strip()
        if candidate in cases:
            return candidate
        if aliases and candidate in aliases:
            return aliases[candidate]
        issues.append(_make_issue(
            "warning",
            "invalid_option_value",
            _join_path(source_label, option_name),
            f"选项 {option_name} 的 selected_case={raw_selected!r} 不在合法值 {list(cases)} 中，尝试回退 index/默认值",
        ))

    raw_index = option.get("index")
    if raw_index is not None:
        if _is_strict_int(raw_index) and 0 <= raw_index < len(cases):
            return cases[raw_index]
        issues.append(_make_issue(
            "warning",
            "invalid_option_value",
            _join_path(source_label, option_name),
            f"选项 {option_name} 的 index={raw_index!r} 超出合法范围 0..{len(cases) - 1}，已回退默认值 {default_case!r}",
        ))
        return default_case

    return default_case


def _read_input_field(option: dict[str, Any], field_name: str, default: Optional[str] = None) -> Optional[str]:
    data = option.get("data")
    if not isinstance(data, dict) or field_name not in data:
        return default
    value = data[field_name]
    if value is None or isinstance(value, bool):
        return default
    return str(value)


def _is_hif_task(task: Any) -> bool:
    if not isinstance(task, dict):
        return False
    entry = task.get("entry")
    if entry == _HIF_TASK_ENTRY:
        return True
    if not entry and task.get("name") in (_LEGACY_HIF_TASK_NAME, _CANONICAL_HIF_TASK_NAME):
        return True
    return False


def _select_primary_hif_task(
    hif_tasks: list[dict[str, Any]],
    *,
    source_label: str,
    issues: list[dict[str, str]],
) -> dict[str, Any]:
    if len(hif_tasks) == 1:
        return hif_tasks[0]

    def _task_rank(pair: tuple[int, dict[str, Any]]) -> tuple[int, int, int]:
        idx, task = pair
        opt_names = set(_index_options(task.get("option")))
        has_sched = 1 if (opt_names & MIGRATED_SCHEDULE_OPTION_NAMES) else 0
        checked = 1 if task.get("default_check") is True else 0
        return (-has_sched, -checked, idx)

    ordered = sorted(enumerate(hif_tasks), key=_task_rank)
    primary = ordered[0][1]
    issues.append(_make_issue(
        "warning",
        "multiple_hif_tasks",
        source_label or "TaskItems",
        f"实例中存在 {len(hif_tasks)} 个 HIF 任务项，已按优先含旧日程选项及勾选状态选取主项提取",
    ))
    return primary


def extract_legacy_hif_options_from_instance(
    instance_data: dict[str, Any],
    *,
    source_label: str = "",
) -> dict[str, Any]:
    """从单个实例配置字典提取旧版 HIF 任务选项，映射到 strategy_v2.schedule 补丁与 save_draw 标志。"""
    issues: list[dict[str, str]] = []
    if not isinstance(instance_data, dict):
        issues.append(_make_issue("warning", "invalid_instance_payload", source_label or "instance", "实例配置不是有效的 JSON 对象"))
        return {
            "found_hif_task": False,
            "has_legacy_schedule_options": False,
            "profession": _DEFAULT_PROFESSION,
            "schedule_patch": {},
            "enable_save_draw": False,
            "extracted_option_names": [],
            "issues": issues,
        }

    raw_tasks = instance_data.get("TaskItems")
    if raw_tasks is None:
        return {
            "found_hif_task": False,
            "has_legacy_schedule_options": False,
            "profession": _DEFAULT_PROFESSION,
            "schedule_patch": {},
            "enable_save_draw": False,
            "extracted_option_names": [],
            "issues": issues,
        }
    if not isinstance(raw_tasks, list):
        issues.append(_make_issue("warning", "invalid_task_items", _join_path(source_label, "TaskItems"), "TaskItems 不是数组，已跳过提取"))
        return {
            "found_hif_task": False,
            "has_legacy_schedule_options": False,
            "profession": _DEFAULT_PROFESSION,
            "schedule_patch": {},
            "enable_save_draw": False,
            "extracted_option_names": [],
            "issues": issues,
        }

    null_count = sum(1 for item in raw_tasks if item is None)
    if null_count:
        issues.append(_make_issue(
            "info",
            "null_task_item",
            _join_path(source_label, "TaskItems"),
            f"TaskItems 中跳过 {null_count} 个空(null)元素",
        ))

    hif_tasks = [item for item in raw_tasks if _is_hif_task(item)]
    if not hif_tasks:
        return {
            "found_hif_task": False,
            "has_legacy_schedule_options": False,
            "profession": _DEFAULT_PROFESSION,
            "schedule_patch": {},
            "enable_save_draw": False,
            "extracted_option_names": [],
            "issues": issues,
        }

    primary_task = _select_primary_hif_task(hif_tasks, source_label=source_label, issues=issues)
    opt_map = _index_options(primary_task.get("option"))

    # 解析职业（默认 集中）
    profession = _DEFAULT_PROFESSION
    if _PROFESSION_OPTION_NAME in opt_map:
        resolved_prof = _resolve_option_case(
            opt_map[_PROFESSION_OPTION_NAME],
            _PROFESSION_OPTION_NAME,
            source_label=source_label,
            issues=issues,
        )
        if resolved_prof in PROFESSIONS:
            profession = resolved_prof

    # 检测 HIF.HIF Debug（扫描全部 HIF 任务，避免多任务时漏检）
    enable_save_draw = False
    for hif_task in hif_tasks:
        task_opts = opt_map if hif_task is primary_task else _index_options(hif_task.get("option"))
        if _DEBUG_OPTION_NAME in task_opts:
            debug_case = _resolve_option_case(
                task_opts[_DEBUG_OPTION_NAME],
                _DEBUG_OPTION_NAME,
                source_label=source_label,
                issues=issues,
            )
            if debug_case == "Yes":
                enable_save_draw = True
    if enable_save_draw:
        issues.append(_make_issue(
            "info",
            "legacy_debug_option",
            _join_path(source_label, _DEBUG_OPTION_NAME),
            "检测到旧版 HIF.HIF Debug = Yes，将映射至 config/maa_option.json 的 save_draw: true",
        ))

    # 检测远古选项 HIF.国民脚光等待回合
    if _COMBO_WAIT_OPTION_NAME in opt_map:
        wait_val = _read_input_field(opt_map[_COMBO_WAIT_OPTION_NAME], "combo_wait_turns", default="3")
        issues.append(_make_issue(
            "warning",
            "retired_combo_wait_option",
            _join_path(source_label, _COMBO_WAIT_OPTION_NAME),
            f"检测到早期废弃选项 HIF.国民脚光等待回合（值={wait_val!r}），新版已由「出牌编排」的 wait_turns 取代，请在策略页核对编排等待回合",
        ))

    extracted_names: list[str] = [
        name for name in opt_map if name in MIGRATED_SCHEDULE_OPTION_NAMES
    ]
    has_legacy_schedule = bool(extracted_names)
    schedule_patch: dict[str, Any] = {}
    custom_shop_patch: dict[str, bool] = {}

    if "HIF.老师活动" in opt_map:
        val = _resolve_option_case(opt_map["HIF.老师活动"], "HIF.老师活动", source_label=source_label, issues=issues)
        schedule_patch["teacher_event"] = val == "Yes"

    for opt_name, target_key in (
        ("HIF.第1次授业属性", "lesson1_attr"),
        ("HIF.第2次授业属性", "lesson2_attr"),
    ):
        if opt_name in opt_map:
            val = _resolve_option_case(opt_map[opt_name], opt_name, source_label=source_label, issues=issues)
            if val in VALID_ATTRS:
                schedule_patch[target_key] = val

    for opt_name, target_key in (
        ("HIF.第1次授业卡类别", "lesson1_category"),
        ("HIF.第2次授业卡类别", "lesson2_category"),
    ):
        if opt_name in opt_map:
            val = _resolve_option_case(
                opt_map[opt_name],
                opt_name,
                source_label=source_label,
                issues=issues,
                aliases=_CATEGORY_CASE_ALIASES,
            )
            canonical_cat = _CATEGORY_CANONICAL_MAP.get(val, "好调")
            if canonical_cat in VALID_CATEGORIES:
                schedule_patch[target_key] = canonical_cat

    has_sp_first = "HIF.SP第一优先级" in opt_map
    has_sp_second = "HIF.SP第二优先级" in opt_map
    if has_sp_first or has_sp_second:
        sp_first = (
            _resolve_option_case(opt_map["HIF.SP第一优先级"], "HIF.SP第一优先级", source_label=source_label, issues=issues)
            if has_sp_first
            else _LEGACY_OPTION_SPECS["HIF.SP第一优先级"][1]
        )
        sp_second = (
            _resolve_option_case(opt_map["HIF.SP第二优先级"], "HIF.SP第二优先级", source_label=source_label, issues=issues)
            if has_sp_second
            else _LEGACY_OPTION_SPECS["HIF.SP第二优先级"][1]
        )
        sp_order: list[str] = [sp_first] if sp_first in VALID_ATTRS else []
        if sp_second in VALID_ATTRS:
            if sp_second in sp_order:
                if has_sp_first and has_sp_second:
                    issues.append(_make_issue(
                        "warning",
                        "sp_priority_conflict",
                        _join_path(source_label, "HIF.SP第一优先级+HIF.SP第二优先级"),
                        f"SP第一与第二优先级同为 {sp_first}，已按默认顺位 ['Da', 'Vo', 'Vi'] 去重补齐 3 元排列",
                    ))
                else:
                    issues.append(_make_issue(
                        "info",
                        "sp_priority_fallback",
                        _join_path(source_label, "sp_priority"),
                        f"旧配置仅包含单项 SP 优先级（{sp_first}），已按默认顺位 ['Da', 'Vo', 'Vi'] 补齐 3 元排列",
                    ))
            else:
                sp_order.append(sp_second)
        for attr in _SP_DEFAULT_ORDER:
            if attr not in sp_order:
                sp_order.append(attr)
        schedule_patch["sp_priority"] = sp_order

    has_day3 = "HIF.第3天行动" in opt_map
    has_day6 = "HIF.第6天行动" in opt_map
    if has_day3 or has_day6:
        day3 = (
            _resolve_option_case(opt_map["HIF.第3天行动"], "HIF.第3天行动", source_label=source_label, issues=issues)
            if has_day3
            else "rest"
        )
        day6 = (
            _resolve_option_case(opt_map["HIF.第6天行动"], "HIF.第6天行动", source_label=source_label, issues=issues)
            if has_day6
            else "rest"
        )
        if day3 in VALID_DAY3_ACTIONS:
            schedule_patch["day3_action"] = day3
        if day6 in VALID_DAY6_ACTIONS:
            schedule_patch["day6_action"] = day6
        rest_days: list[int] = []
        if day3 == "rest":
            rest_days.append(3)
        if day6 == "rest":
            rest_days.append(6)
        schedule_patch["rest_days"] = rest_days

    prefer_opt = "HIF.第二次授业：优先换出首次换入卡"
    delete_opt = "HIF.第二次授业：相谈删除本次换入卡"
    has_prefer = prefer_opt in opt_map
    has_delete = delete_opt in opt_map
    if has_prefer or has_delete:
        prefer_on = (
            _resolve_option_case(opt_map[prefer_opt], prefer_opt, source_label=source_label, issues=issues) == "Yes"
            if has_prefer
            else False
        )
        delete_on = (
            _resolve_option_case(opt_map[delete_opt], delete_opt, source_label=source_label, issues=issues) == "Yes"
            if has_delete
            else False
        )
        if prefer_on and delete_on:
            # 沿用旧版明确优先级：相谈删除本次换入卡优先于优先换出首次换入卡
            mode = "consult_delete"
            issues.append(_make_issue(
                "warning",
                "second_swap_mode_conflict",
                _join_path(source_label, "second_swap_mode"),
                "旧配置同时开启了「优先换出首次换入卡」与「相谈删除本次换入卡」，新版互斥枚举已按旧版优先级落盘为 consult_delete",
            ))
        elif delete_on:
            mode = "consult_delete"
        elif prefer_on:
            mode = "prefer_first_out"
        else:
            mode = "none"
        if mode in VALID_SECOND_SWAP_MODES:
            schedule_patch["second_swap_mode"] = mode

    if "HIF.授业再抽选" in opt_map:
        val = _resolve_option_case(opt_map["HIF.授业再抽选"], "HIF.授业再抽选", source_label=source_label, issues=issues)
        schedule_patch["lesson_redraw"] = val == "Yes"
    elif has_legacy_schedule:
        issues.append(_make_issue(
            "info",
            "missing_lesson_redraw",
            _join_path(source_label, "HIF.授业再抽选"),
            "旧实例未包含 HIF.授业再抽选（可能早于 v261105.2），已保留 v2 默认值 false，如需重抽请在策略页开启",
        ))

    if "HIF.支给再抽选" in opt_map:
        val = _resolve_option_case(opt_map["HIF.支给再抽选"], "HIF.支给再抽选", source_label=source_label, issues=issues)
        schedule_patch["supply_redraw"] = val == "Yes"

    for opt_name, shop_key in (
        ("HIF.所持上限页按优先级保留", "keep_drink_by_priority"),
        ("HIF.相谈购买饮料", "consult_buy_drink"),
        ("HIF.自定义卡后购买饮料", "custom_end_buy_drink"),
        ("HIF.HIF中场休息回血", "interval_heal"),
        ("HIF.HIF技能卡定制", "enabled"),
    ):
        if opt_name in opt_map:
            val = _resolve_option_case(opt_map[opt_name], opt_name, source_label=source_label, issues=issues)
            custom_shop_patch[shop_key] = val == "Yes"

    if custom_shop_patch:
        schedule_patch["custom_shop"] = custom_shop_patch

    if enable_save_draw and _DEBUG_OPTION_NAME not in extracted_names:
        extracted_names.append(_DEBUG_OPTION_NAME)

    return {
        "found_hif_task": True,
        "has_legacy_schedule_options": has_legacy_schedule,
        "profession": profession,
        "schedule_patch": schedule_patch,
        "enable_save_draw": enable_save_draw,
        "extracted_option_names": extracted_names,
        "issues": issues,
    }


def _normalize_rel_path(rel_path: str) -> str:
    return rel_path.replace("\\", "/").lstrip("./")


def _instance_id_from_rel_path(rel_path: str) -> str:
    base = _normalize_rel_path(rel_path).rsplit("/", 1)[-1]
    if base.endswith(_BAK_SUFFIX):
        base = base[: -len(_BAK_SUFFIX)]
    if base.endswith(".json"):
        base = base[:-5]
    return base


def _iter_config_task_sources(
    config_payload: dict[str, Any],
    cleaned_instance_ids: set[str],
) -> list[tuple[str, str, dict[str, Any]]]:
    """提取 config/config.json 中早期 Instance.<id>.TaskItems 与无前缀 TaskItems，返回 (inst_id, label, payload)。"""
    matched_cleaned: list[tuple[str, str, dict[str, Any]]] = []
    other_scoped: list[tuple[str, str, dict[str, Any]]] = []
    unprefixed: list[tuple[str, str, dict[str, Any]]] = []

    for key, value in config_payload.items():
        if key == "TaskItems" and isinstance(value, list):
            unprefixed.append(("", "config/config.json:TaskItems", {"TaskItems": value}))
        elif key.startswith("Instance.") and key.endswith(".TaskItems") and isinstance(value, list):
            inst_id = key[len("Instance.") : -len(".TaskItems")]
            if not inst_id:
                continue
            entry = (inst_id, f"config/config.json:{key}", {"TaskItems": value})
            if inst_id in cleaned_instance_ids:
                matched_cleaned.append(entry)
            else:
                other_scoped.append(entry)

    return matched_cleaned + other_scoped + unprefixed


def extract_schedule_overrides_from_sources(
    *,
    instance_payloads: dict[str, dict[str, Any]],
    bak_payloads: Optional[dict[str, dict[str, Any]]] = None,
    config_payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """跨活实例、.before-task-state-v1.bak 与 config/config.json 提取并汇总旧版日程选项。

    优先级严格为：显式活实例 > .bak > config.json；同职业冲突时保留高优并记 warning。
    """
    schedule_by_profession: dict[str, dict[str, Any]] = {}
    winner_by_profession: dict[str, tuple[int, str]] = {}
    sources_used: list[str] = []
    issues: list[dict[str, str]] = []
    enable_save_draw = False
    cleaned_live_by_id: dict[str, str] = {}

    def _record_source_used(label: str) -> None:
        if label and label not in sources_used:
            sources_used.append(label)

    def _apply_extracted(
        res: dict[str, Any],
        *,
        tier: int,
        label: str,
        rescued_from_live: Optional[str] = None,
    ) -> bool:
        nonlocal enable_save_draw
        contributed = False

        if res["enable_save_draw"]:
            if not enable_save_draw:
                contributed = True
            enable_save_draw = True
            _record_source_used(label)

        if res["has_legacy_schedule_options"]:
            prof = res["profession"]
            if prof not in schedule_by_profession:
                schedule_by_profession[prof] = copy.deepcopy(res["schedule_patch"])
                winner_by_profession[prof] = (tier, label)
                _record_source_used(label)
                contributed = True
            else:
                _, winner_label = winner_by_profession[prof]
                issues.append(_make_issue(
                    "warning",
                    "schedule_profession_conflict",
                    label,
                    f"职业「{prof}」存在多份旧日程来源冲突，保留更高优先级来源 {winner_label}，忽略 {label}",
                ))

        if contributed and rescued_from_live:
            issues.append(_make_issue(
                "info",
                "legacy_option_rescue",
                label,
                f"实例 {rescued_from_live} 已被新版清理旧日程选项，已从 {label} 抢救回 {len(res['extracted_option_names'])} 项旧选项",
            ))
        return contributed

    # Tier 1: 显式活实例
    satisfied_live_ids: set[str] = set()
    live_ids_seen: set[str] = set()
    if isinstance(instance_payloads, dict):
        for rel_path, payload in instance_payloads.items():
            res = extract_legacy_hif_options_from_instance(payload, source_label=rel_path)
            issues.extend(res["issues"])
            inst_id = _instance_id_from_rel_path(rel_path)
            if res["found_hif_task"] and inst_id:
                live_ids_seen.add(inst_id)
                if res["has_legacy_schedule_options"]:
                    satisfied_live_ids.add(inst_id)
                else:
                    cleaned_live_by_id[inst_id] = rel_path
            _apply_extracted(res, tier=1, label=rel_path)

    # Tier 2: MFAAvalonia v2.17.0 写入前自动留存的 .before-task-state-v1.bak
    handled_bak_ids: set[str] = set()
    if isinstance(bak_payloads, dict):
        for bak_path, bak_data in bak_payloads.items():
            bak_id = _instance_id_from_rel_path(bak_path)
            if bak_id and bak_id in satisfied_live_ids:
                continue
            rescued_live = cleaned_live_by_id.get(bak_id) if bak_id else None
            res = extract_legacy_hif_options_from_instance(bak_data, source_label=bak_path)
            if bak_id and (res["has_legacy_schedule_options"] or res["enable_save_draw"]):
                handled_bak_ids.add(bak_id)
            contributed = _apply_extracted(res, tier=2, label=bak_path, rescued_from_live=rescued_live)
            if contributed:
                issues.extend(res["issues"])

    # Tier 3: 更早期 config/config.json 中的 Instance.<id>.TaskItems 或无前缀 TaskItems
    if isinstance(config_payload, dict):
        handled_ids = satisfied_live_ids | handled_bak_ids
        unrescued_cleaned_ids = set(cleaned_live_by_id) - handled_bak_ids
        for inst_id, cfg_label, synth_payload in _iter_config_task_sources(config_payload, unrescued_cleaned_ids):
            if inst_id:
                if inst_id in handled_ids:
                    continue
                rescued_live = cleaned_live_by_id.get(inst_id) if inst_id in unrescued_cleaned_ids else None
            else:
                if live_ids_seen and not unrescued_cleaned_ids:
                    continue
                rescued_live = cleaned_live_by_id[next(iter(unrescued_cleaned_ids))] if unrescued_cleaned_ids else None
            res = extract_legacy_hif_options_from_instance(synth_payload, source_label=cfg_label)
            if inst_id and (res["has_legacy_schedule_options"] or res["enable_save_draw"]):
                handled_ids.add(inst_id)
                unrescued_cleaned_ids.discard(inst_id)
            if _apply_extracted(res, tier=3, label=cfg_label, rescued_from_live=rescued_live):
                issues.extend(res["issues"])

    return {
        "schedule_by_profession": schedule_by_profession,
        "enable_save_draw": enable_save_draw,
        "sources_used": sources_used,
        "issues": issues,
    }


def _is_canonical_count_value(raw: Any) -> bool:
    if not isinstance(raw, str) or not raw:
        return False
    if raw == _INFINITE_COUNT_VALUE:
        return True
    if not (raw.isascii() and raw.isdigit()):
        return False
    parsed = int(raw)
    return _MIN_PRODUCE_COUNT <= parsed <= _MAX_PRODUCE_COUNT and raw == str(parsed)


def _clamp_or_default_manual_count(raw: Optional[str]) -> str:
    if raw is None or not raw.strip():
        return str(_DEFAULT_PRODUCE_COUNT)
    trimmed = raw.strip()
    if _SIGNED_ASCII_INT_RE.fullmatch(trimmed):
        parsed = int(trimmed)
        if parsed <= 0:
            return str(_DEFAULT_PRODUCE_COUNT)
        return str(min(_MAX_PRODUCE_COUNT, parsed))
    return str(_DEFAULT_PRODUCE_COUNT)


def _resolve_legacy_count_value(
    index: Optional[int],
    selected_case: Optional[str],
    manual_produce_times: Optional[str],
) -> str:
    """与前端 HifProduceCountLogic.ResolveLegacyCountValue 完全等价的旧次数解析。"""
    if _is_strict_int(index):
        if 0 <= index <= 5:
            return str(index + 1)
        if index == 6:
            return _INFINITE_COUNT_VALUE
        if index == 7:
            return _clamp_or_default_manual_count(manual_produce_times)

    if isinstance(selected_case, str) and selected_case.strip():
        trimmed = selected_case.strip()
        if trimmed == _INFINITE_COUNT_VALUE:
            return _INFINITE_COUNT_VALUE
        if trimmed == _LEGACY_MANUAL_CASE_NAME:
            return _clamp_or_default_manual_count(manual_produce_times)
        if _SIGNED_ASCII_INT_RE.fullmatch(trimmed):
            parsed = int(trimmed)
            if parsed > 0:
                return str(min(_MAX_PRODUCE_COUNT, max(_MIN_PRODUCE_COUNT, parsed)))

    return str(_DEFAULT_PRODUCE_COUNT)


def _remove_legacy_manual_count_options(options: list[Any]) -> bool:
    removed = False
    for idx in range(len(options) - 1, -1, -1):
        opt = options[idx]
        if _option_name(opt) == _LEGACY_MANUAL_COUNT_OPTION_NAME:
            del options[idx]
            removed = True
            continue
        if not isinstance(opt, dict):
            continue
        subs = opt.get("sub_options")
        if not isinstance(subs, list) or not subs:
            continue
        if _remove_legacy_manual_count_options(subs):
            removed = True
            if not subs:
                opt.pop("sub_options", None)
    return removed


def _migrate_produce_count_options(
    options: list[Any],
    *,
    source_label: str,
    issues: list[dict[str, str]],
) -> bool:
    """按 HifProduceCountLogic.MigrateLegacyCountOptions 语义幂等迁移 HIF.培育次数。"""
    if not options:
        return False

    count_option: Optional[dict[str, Any]] = None
    manual_raw: Optional[str] = None
    has_manual = False

    for opt in options:
        if isinstance(opt, dict) and opt.get("name") == _COUNT_OPTION_NAME and count_option is None:
            count_option = opt
        elif _option_name(opt) == _LEGACY_MANUAL_COUNT_OPTION_NAME:
            has_manual = True
            if manual_raw is None and isinstance(opt, dict):
                val = _read_input_field(opt, _COUNT_FIELD_NAME)
                if val and val.strip():
                    manual_raw = val

        if isinstance(opt, dict) and isinstance(opt.get("sub_options"), list):
            for sub in _iter_options_recursive(opt["sub_options"]):
                if sub.get("name") != _LEGACY_MANUAL_COUNT_OPTION_NAME:
                    continue
                has_manual = True
                if manual_raw is None:
                    val = _read_input_field(sub, _COUNT_FIELD_NAME)
                    if val and val.strip():
                        manual_raw = val

    if count_option is None:
        if not has_manual:
            return False
        if _remove_legacy_manual_count_options(options):
            issues.append(_make_issue(
                "info",
                "produce_count_migrated",
                _join_path(source_label, _COUNT_OPTION_NAME),
                "已清理冗余旧子项 HIF.手动输入培育次数（保留默认值 '1'）",
            ))
            return True
        return False

    existing_data = count_option.get("data")
    has_valid_data = isinstance(existing_data, dict) and _is_canonical_count_value(existing_data.get(_COUNT_FIELD_NAME))
    has_index_field = "index" in count_option and count_option["index"] is not None
    has_selected_case_field = "selected_case" in count_option and count_option["selected_case"] is not None
    has_legacy_selection = has_index_field or has_selected_case_field

    if not has_legacy_selection and not has_manual:
        return False

    migrated_value: Optional[str] = None
    if not has_valid_data and has_legacy_selection:
        raw_index = count_option.get("index")
        legacy_index = raw_index if _is_strict_int(raw_index) else None
        raw_case = count_option.get("selected_case")
        legacy_case = raw_case if isinstance(raw_case, str) else None
        migrated_value = _resolve_legacy_count_value(legacy_index, legacy_case, manual_raw)
        target_data = dict(existing_data) if isinstance(existing_data, dict) else {}
        target_data[_COUNT_FIELD_NAME] = migrated_value
        count_option["data"] = target_data

    if has_legacy_selection:
        count_option.pop("index", None)
        count_option.pop("selected_case", None)

    if has_manual:
        _remove_legacy_manual_count_options(options)

    final_val = migrated_value or (existing_data.get(_COUNT_FIELD_NAME) if isinstance(existing_data, dict) else None)
    msg = (
        "已清理冗余旧子项 HIF.手动输入培育次数（保留默认值 '1'）"
        if final_val is None
        else f"HIF.培育次数 已迁移为新版输入格式 data.produce_times={final_val!r}"
    )
    issues.append(_make_issue(
        "info",
        "produce_count_migrated",
        _join_path(source_label, _COUNT_OPTION_NAME),
        msg,
    ))
    return True


def _split_history_key(key: str) -> tuple[str, str]:
    sep_pos = key.find(_HISTORY_SEPARATOR)
    if sep_pos > 0 and sep_pos == key.rfind(_HISTORY_SEPARATOR):
        return key[:sep_pos], key[sep_pos + len(_HISTORY_SEPARATOR) :]
    if sep_pos >= 0:
        return "", ""
    colon_pos = key.find(":")
    if colon_pos > 0 and colon_pos == key.rfind(":"):
        return key[:colon_pos], key[colon_pos + 1 :]
    return "", ""


def _merge_resource_option_lists(target_list: list[Any], legacy_list: list[Any]) -> list[Any]:
    merged = list(target_list)
    existing_names = {name for item in merged if (name := _option_name(item))}
    for item in legacy_list:
        name = _option_name(item)
        if name and name in existing_names:
            continue
        merged.append(item)
        if name:
            existing_names.add(name)
    return merged


def _adapt_resource_fields(
    data: dict[str, Any],
    *,
    source_label: str,
    issues: list[dict[str, str]],
) -> bool:
    changed = False
    raw_resource = data.get("Resource")
    if isinstance(raw_resource, str) and raw_resource in LEGACY_RESOURCE_RENAMES:
        new_res = LEGACY_RESOURCE_RENAMES[raw_resource]
        data["Resource"] = new_res
        changed = True
        issues.append(_make_issue(
            "warning",
            "legacy_resource_renamed",
            _join_path(source_label, "Resource"),
            f"已移除的汉化资源「{raw_resource}」已替换为「{new_res}」",
        ))

    res_options = data.get("ResourceOptionItems")
    if isinstance(res_options, dict):
        for old_res, new_res in LEGACY_RESOURCE_RENAMES.items():
            if old_res not in res_options:
                continue
            old_bucket = res_options.pop(old_res)
            changed = True
            existing_bucket = res_options.get(new_res)
            if new_res not in res_options or not existing_bucket:
                if old_bucket or new_res not in res_options:
                    res_options[new_res] = old_bucket
                issues.append(_make_issue(
                    "warning",
                    "legacy_resource_options_migrated",
                    _join_path(source_label, f"ResourceOptionItems.{old_res}"),
                    f"ResourceOptionItems 键「{old_res}」已迁移至「{new_res}」",
                ))
            else:
                if isinstance(existing_bucket, list) and isinstance(old_bucket, list):
                    res_options[new_res] = _merge_resource_option_lists(existing_bucket, old_bucket)
                issues.append(_make_issue(
                    "warning",
                    "legacy_resource_options_merged",
                    _join_path(source_label, f"ResourceOptionItems.{old_res}"),
                    f"ResourceOptionItems 键「{old_res}」已合并至已有「{new_res}」（同名冲突项保留目标原值）",
                ))

    if data.get("CurrentControllerName") == "PlayCover":
        issues.append(_make_issue(
            "warning",
            "unsupported_controller",
            _join_path(source_label, "CurrentControllerName"),
            "检测到已移除的 PlayCover 控制器，新版 HIF 独立包仅支持「模拟器」(Adb) 与「PC」(Win32)，请在前台重新选择",
        ))

    return changed


def adapt_instance_payload(
    instance_data: dict[str, Any],
    *,
    valid_task_entries: Optional[set[str]] = None,
    clean_removed_tasks: bool = False,
    source_label: str = "",
) -> dict[str, Any]:
    """幂等适配旧版实例配置 JSON（绝不原地修改调用方传入对象，原样透传全部隐私/连接字段）。"""
    issues: list[dict[str, str]] = []
    if not isinstance(instance_data, dict):
        issues.append(_make_issue("warning", "invalid_instance_payload", source_label or "instance", "实例配置不是有效的 JSON 对象"))
        return {
            "data": {},
            "changed": False,
            "enable_save_draw": False,
            "removed_tasks": [],
            "issues": issues,
        }

    data = copy.deepcopy(instance_data)
    changed = False
    enable_save_draw = False
    removed_tasks: list[str] = []
    removed_task_name_set: set[str] = set()
    has_produce_hif_task = False

    if _adapt_resource_fields(data, source_label=source_label, issues=issues):
        changed = True

    raw_tasks = data.get("TaskItems")
    if isinstance(raw_tasks, list):
        cleaned_tasks: list[Any] = []
        null_count = 0
        for item in raw_tasks:
            if item is None:
                null_count += 1
                changed = True
                continue
            cleaned_tasks.append(item)
        if null_count:
            issues.append(_make_issue(
                "info",
                "null_task_item",
                _join_path(source_label, "TaskItems"),
                f"TaskItems 中包含 {null_count} 个空(null)元素，已跳过清理",
            ))

        retained_tasks: list[Any] = []
        for task in cleaned_tasks:
            if not isinstance(task, dict):
                retained_tasks.append(task)
                continue

            entry = task.get("entry")
            if valid_task_entries is not None and isinstance(entry, str) and entry.strip():
                if entry not in valid_task_entries:
                    task_name = str(task.get("name") or entry)
                    if clean_removed_tasks:
                        changed = True
                        if task_name not in removed_task_name_set:
                            removed_tasks.append(task_name)
                            removed_task_name_set.add(task_name)
                        issues.append(_make_issue(
                            "info",
                            "removed_upstream_task_cleaned",
                            _join_path(source_label, f"TaskItems.{task_name}"),
                            f"已清理新版移除的非 HIF 任务「{task_name}」(entry={entry})",
                        ))
                        continue
                    issues.append(_make_issue(
                        "warning",
                        "removed_upstream_task",
                        _join_path(source_label, f"TaskItems.{task_name}"),
                        f"检测到新版已移除的非 HIF 任务「{task_name}」(entry={entry})，如需自动剔除可开启清理选项",
                    ))

            # 同步清理任务级 resource 列表中的已移除汉化名
            task_resources = task.get("resource")
            if isinstance(task_resources, list) and any(r in LEGACY_RESOURCE_RENAMES for r in task_resources if isinstance(r, str)):
                new_res_list: list[Any] = []
                for res in task_resources:
                    mapped = LEGACY_RESOURCE_RENAMES.get(res, res) if isinstance(res, str) else res
                    if mapped not in new_res_list:
                        new_res_list.append(mapped)
                if new_res_list != task_resources:
                    task["resource"] = new_res_list
                    changed = True

            if _is_hif_task(task):
                has_produce_hif_task = True
                if task.get("name") == _LEGACY_HIF_TASK_NAME:
                    task["name"] = _CANONICAL_HIF_TASK_NAME
                    changed = True
                    issues.append(_make_issue(
                        "info",
                        "task_renamed",
                        _join_path(source_label, "TaskItems"),
                        f"旧任务键「{_LEGACY_HIF_TASK_NAME}」已迁移为「{_CANONICAL_HIF_TASK_NAME}」",
                    ))
                if task.get("label") == _LEGACY_HIF_TASK_LABEL:
                    task["label"] = _CANONICAL_HIF_TASK_LABEL
                    changed = True
                doc_val = task.get("doc")
                if doc_val == _LEGACY_HIF_TASK_DOC:
                    task["doc"] = _CANONICAL_HIF_TASK_DOC
                    changed = True
                elif isinstance(doc_val, list):
                    doc_changed = False
                    for i, item in enumerate(doc_val):
                        if item == _LEGACY_HIF_TASK_DOC:
                            doc_val[i] = _CANONICAL_HIF_TASK_DOC
                            doc_changed = True
                    if doc_changed:
                        changed = True

                task_options = task.get("option")
                if isinstance(task_options, list):
                    # 迁移前先检测 HIF.HIF Debug 与远古选项，再清理已迁移/已移除选项
                    opt_map = _index_options(task_options)
                    if _DEBUG_OPTION_NAME in opt_map:
                        dbg = _resolve_option_case(
                            opt_map[_DEBUG_OPTION_NAME],
                            _DEBUG_OPTION_NAME,
                            source_label=source_label,
                            issues=issues,
                        )
                        if dbg == "Yes":
                            enable_save_draw = True
                            issues.append(_make_issue(
                                "info",
                                "legacy_debug_option",
                                _join_path(source_label, _DEBUG_OPTION_NAME),
                                "检测到旧版 HIF.HIF Debug = Yes，已标记需启用 config/maa_option.json 的 save_draw",
                            ))
                    if _COMBO_WAIT_OPTION_NAME in opt_map:
                        wait_val = _read_input_field(opt_map[_COMBO_WAIT_OPTION_NAME], "combo_wait_turns", default="3")
                        issues.append(_make_issue(
                            "warning",
                            "retired_combo_wait_option",
                            _join_path(source_label, _COMBO_WAIT_OPTION_NAME),
                            f"已清理废弃选项 HIF.国民脚光等待回合（原值={wait_val!r}），请确认出牌编排中的 wait_turns",
                        ))

                    if _migrate_produce_count_options(task_options, source_label=source_label, issues=issues):
                        changed = True

                    kept_options: list[Any] = []
                    removed_opt_count = 0
                    for opt in task_options:
                        if opt is None:
                            removed_opt_count += 1
                            continue
                        name = _option_name(opt)
                        if name in _REMOVED_HIF_OPTION_NAMES:
                            removed_opt_count += 1
                            continue
                        kept_options.append(opt)
                    if removed_opt_count:
                        task["option"] = kept_options
                        changed = True
                        issues.append(_make_issue(
                            "info",
                            "legacy_hif_options_cleaned",
                            _join_path(source_label, "HIF本战.option"),
                            f"已从 HIF本战 任务选项清理 {removed_opt_count} 项已迁移或已废弃旧选项",
                        ))

                if "pipeline_override" in task:
                    task.pop("pipeline_override")
                    changed = True
                    issues.append(_make_issue(
                        "info",
                        "stale_pipeline_override",
                        _join_path(source_label, "HIF本战.pipeline_override"),
                        "已清理 HIF本战 过时内联 pipeline_override，交由新版 produce_hif.json 合并",
                    ))

            retained_tasks.append(task)

        if retained_tasks != raw_tasks:
            data["TaskItems"] = retained_tasks

    # CurrentTasks: HIF培育→HIF本战（新旧分隔符 <|||> 与 :）及可选移除废弃任务历史键
    current_tasks = data.get("CurrentTasks")
    if isinstance(current_tasks, list):
        migrated_current: list[Any] = []
        seen_current: set[str] = set()
        current_changed = False
        for item in current_tasks:
            if not isinstance(item, str):
                migrated_current.append(item)
                continue
            normalized = item
            if item in _LEGACY_HIF_HISTORY_KEYS:
                normalized = _CANONICAL_HIF_HISTORY_KEY
                current_changed = True

            if clean_removed_tasks and valid_task_entries is not None:
                hist_name, hist_entry = _split_history_key(normalized)
                if (hist_entry and hist_entry not in valid_task_entries) or (
                    hist_name and hist_name in removed_task_name_set
                ):
                    current_changed = True
                    if hist_name and hist_name not in removed_task_name_set:
                        removed_tasks.append(hist_name)
                        removed_task_name_set.add(hist_name)
                    continue

            if normalized not in seen_current:
                seen_current.add(normalized)
                migrated_current.append(normalized)
            else:
                current_changed = True

        if current_changed:
            data["CurrentTasks"] = migrated_current
            changed = True

    # DeletedTaskNames / MissingTaskSessions: 幂等对齐 InstanceConfiguration.cs
    deleted_names = data.get("DeletedTaskNames")
    if isinstance(deleted_names, list) and _LEGACY_HIF_TASK_NAME in deleted_names:
        new_deleted: list[Any] = []
        for item in deleted_names:
            if item == _LEGACY_HIF_TASK_NAME:
                if not has_produce_hif_task and _CANONICAL_HIF_TASK_NAME not in new_deleted:
                    new_deleted.append(_CANONICAL_HIF_TASK_NAME)
                continue
            if item not in new_deleted:
                new_deleted.append(item)
        if new_deleted != deleted_names:
            data["DeletedTaskNames"] = new_deleted
            changed = True

    missing_sessions = data.get("MissingTaskSessions")
    if isinstance(missing_sessions, dict):
        if _LEGACY_HIF_TASK_NAME in missing_sessions:
            session_id = missing_sessions.pop(_LEGACY_HIF_TASK_NAME)
            missing_sessions.setdefault(_CANONICAL_HIF_TASK_NAME, session_id)
            changed = True
        if clean_removed_tasks and removed_task_name_set:
            for removed_name in removed_task_name_set:
                if removed_name in missing_sessions:
                    missing_sessions.pop(removed_name, None)
                    changed = True

    return {
        "data": data,
        "changed": changed,
        "enable_save_draw": enable_save_draw,
        "removed_tasks": removed_tasks,
        "issues": issues,
    }


def apply_save_draw_to_maa_option(
    maa_option_data: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], bool]:
    """将 config/maa_option.json 的 save_draw 设为 True（不原地修改输入），返回 (updated_dict, changed)。"""
    updated = copy.deepcopy(maa_option_data) if isinstance(maa_option_data, dict) else {}
    if updated.get("save_draw") is True:
        return updated, False
    updated["save_draw"] = True
    return updated, True
