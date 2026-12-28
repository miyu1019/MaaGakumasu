"""HIF 本战按需惰性 HUD 视觉解析与条件策略求值模块（纯 Python + numpy / 可选 cv2，严格零 maa 导入）。

职责：
1. 定义纯标量数据快照 `BattleHudSnapshot` 与指标元数据；
2. 静态提取策略引用的 `required_metrics`（无 HUD 条件时为空集 -> 0 额外采样开销）；
3. 严格执行 Fail-Safe 校验与求值（固定仪表 `None` 保守返回 `False`；左侧可滚出 Buff 栏
   严禁 `== 0` / `!= 0` / `<= 0` / `< 0` / `< 1` / `>= 0`，且当 `not buffs_complete` 时未检出绝不判 0）；
4. 提供纯算法 HUD 解析：体力（避爱心 ROI）、元气、绝对属性倍率 `%`、审查属性与色环联动、
   `08ca400` 宽框数字+状态名粘连检测与窄框 `digits_roi_offset` 复核、以及左侧 Buff 栏满格/截断判定。

绿幕 Buff 模板来源固定自上游 `MaaGakumasu` 提交 `fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d`
（基准分辨率 `720×1280` 竖屏 / MuMu `1280×720 240DPI`，56×56 绿幕 PNG）。
"""
from __future__ import annotations

import re
import math
import unicodedata
from typing import Any, Callable, Mapping, Optional
from dataclasses import field, dataclass

# 纯数据快照、规则校验、条件求值与 OCR 文本解析严格仅依赖 Python 标准库（零 maa、零顶层 numpy/cv2 绑定），
# 像素级辅助函数按需懒加载 numpy 与 battle_vision，兼容单测对 numpy/cv2 的模块桩替换与 cv2 缺失降级。
cv2: Any = None


def _numpy():
    import numpy as np
    return np


def _battle_vision():
    from extensions.hif import battle_vision
    return battle_vision

HUD_BUFF_TEMPLATE_SOURCE_COMMIT = "fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d"
HUD_BUFF_TEMPLATE_RESOLUTION = (720, 1280)

NUMERIC_GAUGE_METRICS: frozenset[str] = frozenset({
    "remaining_turns",
    "stamina",
    "stamina_max",
    "stamina_pct",
    "genki",
    "full_power",
    "extra_turn",
    "multiplier_pct",
})

ENUM_GAUGE_VALUES: dict[str, frozenset[str]] = {
    "pointer_state": frozenset({"full_power", "strong", "preserve"}),
    "attribute": frozenset({"vocal", "dance", "visual"}),
}
ENUM_GAUGE_METRICS: frozenset[str] = frozenset(ENUM_GAUGE_VALUES)
FIXED_GAUGE_METRICS: frozenset[str] = NUMERIC_GAUGE_METRICS | ENUM_GAUGE_METRICS

SUPPORTED_BUFF_KEYS: frozenset[str] = frozenset({
    "good_condition",
    "great_condition",
    "concentration",
    "good_impression",
    "enthusiasm",
    "enthusiastic",
})
BUFF_METRICS: frozenset[str] = frozenset(f"buff:{key}" for key in SUPPORTED_BUFF_KEYS)
ALL_HUD_METRICS: frozenset[str] = FIXED_GAUGE_METRICS | BUFF_METRICS

NUMERIC_OPS: frozenset[str] = frozenset({"<", "<=", "==", "!=", ">=", ">"})
ENUM_OPS: frozenset[str] = frozenset({"==", "!=", "in", "not_in"})
BUFF_FORBIDDEN_ZERO_OPS: frozenset[str] = frozenset({"==", "!=", "<", "<=", ">="})

POINTER_STATE_ALIASES: dict[str, str] = {
    "full_power": "full_power",
    "全力": "full_power",
    "fullpower": "full_power",
    "strong": "strong",
    "強気": "strong",
    "强气": "strong",
    "strength": "strong",
    "preserve": "preserve",
    "温存": "preserve",
    "preservation": "preserve",
}

ATTRIBUTE_ALIASES: dict[str, str] = {
    "vocal": "vocal",
    "vo": "vocal",
    "ボーカル": "vocal",
    "声乐": "vocal",
    "聲樂": "vocal",
    "dance": "dance",
    "da": "dance",
    "ダンス": "dance",
    "舞蹈": "dance",
    "visual": "visual",
    "vi": "visual",
    "ビジュアル": "visual",
    "形象": "visual",
}

CANONICAL_TO_RING_ATTR: dict[str, str] = {
    "vocal": "Vo",
    "dance": "Da",
    "visual": "Vi",
}
RING_ATTR_TO_CANONICAL: dict[str, str] = {
    "Vo": "vocal",
    "Da": "dance",
    "Vi": "visual",
}

# 720×1280 竖屏（MuMu 1280×720 240DPI）战斗 HUD ROI（对齐 upstream/main@fa3d421 与 gkmsuinet d1fe024）
# 体力 ROI 避开左侧绿心图标，避免 0 体力时把图标右缘连读成十位数。
STAMINA_ROI: tuple[int, int, int, int] = (580, 206, 62, 44)
# 对齐 gkmsuinet@f23ef94 (d1fe024)：加宽元气 ROI 以覆盖 3~4 位数向左溢出，并配合双 3× 放大仲裁。
GENKI_ROIS: tuple[tuple[int, int, int, int], ...] = (
    (606, 170, 109, 43),
    (591, 169, 126, 45),
)
GENKI_CONFLICT_WEAK_CONF = 0.85
GENKI_CONFLICT_STRONG_CONF = 0.95
MULTIPLIER_ATTR_ROI: tuple[int, int, int, int] = (106, 44, 115, 81)
POINTER_SLOT_ROI: tuple[int, int, int, int] = (0, 220, 95, 85)
BUFF_SIDEBAR_ROI: tuple[int, int, int, int] = (0, 232, 84, 538)
BUFF_SLOT_COUNT = 8
BUFF_SLOT_BASE_Y = 263.0
BUFF_SLOT_PITCH_Y = 61.4
BUFF_OVERFLOW_BOTTOM_Y = 680
BUFF_AMBIGUITY_MARGIN = 0.025
BUFF_WIDE_PREFIX_MIN_CONFIDENCE = 0.70
BUFF_NARROW_MIN_CONFIDENCE = 0.90

# 核心 6 职业绿幕 Buff 模板规格（来源提交 fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d，720×1280 / 56×56）
HUD_BUFF_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "good_condition",
        "buff_key": "good_condition",
        "metric": "buff:good_condition",
        "name": "好調",
        "template": "hif/hud_buffs/good_condition.png",
        "template_sha256": "d0bb940f6071efcaf1d74fa67ce3c0d2d31a45302b4620f8675572a4624d4a9a",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.015,
        "format": "turns",
        "roi_offset": (44, 23, 117, 45),
        "second_roi_offset": (48, 25, 113, 43),
        "digits_roi_offset": (46, 25, 52, 34),
    },
    {
        "id": "good_condition_inactive",
        "buff_key": "good_condition",
        "metric": "buff:good_condition",
        "name": "好調",
        "template": "hif/hud_buffs/good_condition_inactive.png",
        "template_sha256": "f76fbad20fd2d219b684fc793bd5fe67f4e03959f9f71211830c412c6d994d3e",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.015,
        "format": "turns",
        "roi_offset": (44, 23, 117, 45),
        "second_roi_offset": (48, 25, 113, 43),
        "digits_roi_offset": (46, 25, 52, 34),
    },
    {
        "id": "perfect_condition",
        "buff_key": "great_condition",
        "metric": "buff:great_condition",
        "name": "絶好調",
        "template": "hif/hud_buffs/perfect_condition.png",
        "template_sha256": "5ef25b82bfeb2a33d4fbf0f40411a9b39e0188966035afa8d1c6312b6b41d50d",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.015,
        "format": "turns",
        "roi_offset": (44, 23, 117, 45),
        "second_roi_offset": (48, 25, 113, 43),
        "digits_roi_offset": (46, 25, 52, 34),
    },
    {
        "id": "concentration",
        "buff_key": "concentration",
        "metric": "buff:concentration",
        "name": "集中",
        "value_family": "concentration",
        "template": "hif/hud_buffs/concentration.png",
        "template_sha256": "f8fbdbb68b539e19309334bc5ee65aaae3c3b1747efbe3714efb1855da26c0a7",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.025,
        "format": "integer",
        "roi_offset": (36, 29, 100, 42),
        "second_roi_offset": (42, 31, 94, 40),
        "digits_roi_offset": (42, 33, 46, 24),
    },
    {
        "id": "concentration_effect",
        "buff_key": "concentration_effect",
        "metric": None,
        "name": "集中効果上昇",
        "value_family": "concentration",
        "auxiliary": True,
        "template": "hif/hud_buffs/concentration_effect.png",
        "template_sha256": "5b917b82d932cbfa957c234e0fe0d2a2888ae52203714d0458f31fef32e735d2",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.025,
        "format": "percent",
        "roi_offset": (36, 29, 125, 42),
        "second_roi_offset": (42, 31, 119, 40),
        "digits_roi_offset": None,
    },
    {
        "id": "good_impression",
        "buff_key": "good_impression",
        "metric": "buff:good_impression",
        "name": "好印象",
        "template": "hif/hud_buffs/good_impression.png",
        "template_sha256": "25a10f7a5440f8819b115d927b3e1faa7614e8ad2db9445da38604607f8d3547",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.025,
        "format": "integer",
        "roi_offset": (36, 29, 100, 42),
        "second_roi_offset": (42, 31, 94, 40),
        "digits_roi_offset": (42, 33, 46, 24),
    },
    {
        "id": "motivation",
        "buff_key": "enthusiasm",
        "metric": "buff:enthusiasm",
        "name": "やる気",
        "template": "hif/hud_buffs/motivation.png",
        "template_sha256": "d6ee7562195578293a5747d0ca33592038fe36f1c5ada48e26615b5c29a1c021",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.025,
        "format": "integer",
        "roi_offset": (36, 29, 100, 42),
        "second_roi_offset": (42, 31, 94, 40),
        "digits_roi_offset": (42, 33, 46, 24),
    },
    {
        "id": "enthusiasm",
        "buff_key": "enthusiastic",
        "metric": "buff:enthusiastic",
        "name": "熱意",
        "template": "hif/hud_buffs/enthusiasm.png",
        "template_sha256": "7038c3634f8d40cafe8566615e221f9452d12d849a862727d982f182472faaa9",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.025,
        "format": "integer",
        "roi_offset": (36, 29, 100, 42),
        "second_roi_offset": (42, 31, 94, 40),
        "digits_roi_offset": (42, 33, 46, 24),
    },
    {
        "id": "enthusiasm_inactive",
        "buff_key": "enthusiastic",
        "metric": "buff:enthusiastic",
        "name": "熱意",
        "template": "hif/hud_buffs/enthusiasm_inactive.png",
        "template_sha256": "63d4f46ff860b1d2a60e245594c89fc9023011546c9a526783d7e1fa8f586350",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": 0.025,
        "format": "integer",
        "roi_offset": (36, 29, 100, 42),
        "second_roi_offset": (40, 31, 96, 40),
        "digits_roi_offset": (42, 33, 46, 24),
    },
)

# 视觉易混淆对：请求其中任一指标时，同组互斥模板也纳入消歧匹配
BUFF_RIVAL_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"good_condition", "great_condition"}),
    frozenset({"concentration", "concentration_effect"}),
)


def normalize_pointer_state(value: Any) -> Optional[str]:
    """将指针状态归一化为标准值 full_power / strong / preserve；无法识别返回 None。"""
    if not isinstance(value, str):
        return None
    cleaned = unicodedata.normalize("NFKC", value).strip()
    if not cleaned:
        return None
    return POINTER_STATE_ALIASES.get(cleaned) or POINTER_STATE_ALIASES.get(cleaned.casefold())


def normalize_attribute(value: Any) -> Optional[str]:
    """将审查属性归一化为标准值 vocal / dance / visual；无法识别返回 None。"""
    if not isinstance(value, str):
        return None
    cleaned = unicodedata.normalize("NFKC", value).strip()
    if not cleaned:
        return None
    return ATTRIBUTE_ALIASES.get(cleaned) or ATTRIBUTE_ALIASES.get(cleaned.casefold())


def is_buff_metric(metric: Any) -> bool:
    return isinstance(metric, str) and metric in BUFF_METRICS


def buff_key_from_metric(metric: Any) -> Optional[str]:
    if not isinstance(metric, str) or not metric.startswith("buff:"):
        return None
    key = metric[5:]
    return key if key in SUPPORTED_BUFF_KEYS else None


def templates_for_buff_keys(required_buff_keys: set[str] | frozenset[str]) -> list[dict[str, Any]]:
    """按所需 Buff 键筛选需匹配的模板，并自动补入视觉易混淆对以做歧义边界复核。"""
    if not required_buff_keys:
        return []
    expanded = set(required_buff_keys)
    for group in BUFF_RIVAL_GROUPS:
        if expanded & group:
            expanded |= group
    return [entry for entry in HUD_BUFF_TEMPLATES if entry["buff_key"] in expanded]


def _is_valid_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


@dataclass(frozen=True)
class BattleHudSnapshot:
    """本战单帧按需 HUD 纯标量快照（严格零 maa 依赖）。"""

    remaining_turns: Optional[int] = None
    stamina: Optional[int] = None
    stamina_max: Optional[int] = None
    stamina_pct: Optional[float] = None
    genki: Optional[int] = None
    full_power: Optional[int] = None
    pointer_state: Optional[str] = None
    extra_turn: Optional[int] = None
    multiplier_pct: Optional[int] = None
    attribute: Optional[str] = None
    buffs: dict[str, int] = field(default_factory=dict)
    buffs_complete: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "pointer_state", normalize_pointer_state(self.pointer_state))
        object.__setattr__(self, "attribute", normalize_attribute(self.attribute))
        pct = self.stamina_pct
        if pct is None and _is_valid_int(self.stamina) and _is_valid_int(self.stamina_max) and self.stamina_max > 0:
            pct = round(max(0.0, min(100.0, float(self.stamina) * 100.0 / float(self.stamina_max))), 2)
        elif pct is not None and _is_valid_number(pct):
            pct = float(pct)
        else:
            pct = None
        object.__setattr__(self, "stamina_pct", pct)
        normalized_buffs: dict[str, int] = {}
        if isinstance(self.buffs, Mapping):
            for raw_key, raw_val in self.buffs.items():
                if not isinstance(raw_key, str):
                    continue
                key = raw_key[5:] if raw_key.startswith("buff:") else raw_key
                if key in SUPPORTED_BUFF_KEYS and _is_valid_int(raw_val) and raw_val >= 0:
                    normalized_buffs[key] = int(raw_val)
        object.__setattr__(self, "buffs", normalized_buffs)
        object.__setattr__(self, "buffs_complete", bool(self.buffs_complete))

    def get_metric(self, metric: str) -> Optional[int | float | str]:
        """按标准指标名读取标量值；未读出或未知指标返回 None。"""
        if metric in FIXED_GAUGE_METRICS:
            return getattr(self, metric, None)
        buff_key = buff_key_from_metric(metric)
        if buff_key is not None:
            return self.buffs.get(buff_key)
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "remaining_turns": self.remaining_turns,
            "stamina": self.stamina,
            "stamina_max": self.stamina_max,
            "stamina_pct": self.stamina_pct,
            "genki": self.genki,
            "full_power": self.full_power,
            "pointer_state": self.pointer_state,
            "extra_turn": self.extra_turn,
            "multiplier_pct": self.multiplier_pct,
            "attribute": self.attribute,
            "buffs": dict(self.buffs),
            "buffs_complete": self.buffs_complete,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "BattleHudSnapshot":
        if isinstance(data, cls):
            return data
        if hasattr(data, "to_dict") and callable(data.to_dict):
            data = data.to_dict()
        if not isinstance(data, Mapping):
            return cls()
        return cls(
            remaining_turns=data.get("remaining_turns") if _is_valid_int(data.get("remaining_turns")) else None,
            stamina=data.get("stamina") if _is_valid_int(data.get("stamina")) else None,
            stamina_max=data.get("stamina_max") if _is_valid_int(data.get("stamina_max")) else None,
            stamina_pct=data.get("stamina_pct") if _is_valid_number(data.get("stamina_pct")) else None,
            genki=data.get("genki") if _is_valid_int(data.get("genki")) else None,
            full_power=data.get("full_power") if _is_valid_int(data.get("full_power")) else None,
            pointer_state=data.get("pointer_state"),
            extra_turn=data.get("extra_turn") if _is_valid_int(data.get("extra_turn")) else None,
            multiplier_pct=data.get("multiplier_pct") if _is_valid_int(data.get("multiplier_pct")) else None,
            attribute=data.get("attribute"),
            buffs=data.get("buffs") if isinstance(data.get("buffs"), Mapping) else {},
            buffs_complete=bool(data.get("buffs_complete", False)),
        )


def validate_hud_condition(cond: Any) -> list[str]:
    """严格校验单条 HUD 条件规则，返回中文错误列表（空列表表示合法）。

    Fail-Safe 铁律：
    - 仅允许白名单指标与对应运算符；
    - 左侧可滚出 Buff 栏（`buff:*`）严禁 `== 0` / `!= 0` / `<= 0` / `< 0` / `< 1` / `>= 0`
      （以及任何负数阈值），杜绝把“滚出屏幕未看见”当成 0。
    """
    if not isinstance(cond, Mapping):
        return ["HUD 条件必须为对象"]
    errors: list[str] = []
    extra_keys = set(cond) - {"metric", "op", "value"}
    if extra_keys:
        errors.append(f"HUD 条件包含未知字段: {sorted(extra_keys)}")
    for required in ("metric", "op", "value"):
        if required not in cond:
            errors.append(f"HUD 条件缺少必填字段: {required}")
    if errors:
        return errors

    metric = cond["metric"]
    op = cond["op"]
    value = cond["value"]

    if not isinstance(metric, str) or metric not in ALL_HUD_METRICS:
        return [f"不支持的 HUD 指标: {metric!r}"]

    if metric in NUMERIC_GAUGE_METRICS:
        if not isinstance(op, str) or op not in NUMERIC_OPS:
            errors.append(f"数值仪表 {metric} 不支持运算符 {op!r}")
        if metric == "stamina_pct":
            if not _is_valid_number(value) or not (0.0 <= float(value) <= 100.0):
                errors.append(f"体力百分比 {metric} 阈值必须为 0~100 的数值，收到 {value!r}")
        else:
            if not _is_valid_int(value) or value < 0:
                errors.append(f"数值仪表 {metric} 阈值必须为非负整数，收到 {value!r}")
        return errors

    if metric in ENUM_GAUGE_METRICS:
        valid_values = ENUM_GAUGE_VALUES[metric]
        if not isinstance(op, str) or op not in ENUM_OPS:
            errors.append(f"枚举仪表 {metric} 不支持运算符 {op!r}")
            return errors
        if op in ("==", "!="):
            if not isinstance(value, str) or value not in valid_values:
                errors.append(f"枚举仪表 {metric} 取值无效: {value!r}，允许 {sorted(valid_values)}")
        else:
            if not isinstance(value, (list, tuple)) or not value or any(
                not isinstance(item, str) or item not in valid_values for item in value
            ):
                errors.append(f"枚举仪表 {metric} 列表取值无效: {value!r}，允许 {sorted(valid_values)}")
        return errors

    # 左侧可滚出 Buff 栏（buff:*）严格 Fail-Safe 校验
    if not isinstance(op, str) or op not in NUMERIC_OPS:
        errors.append(f"左侧 Buff 指标 {metric} 不支持运算符 {op!r}")
        return errors
    if not _is_valid_int(value):
        errors.append(f"左侧 Buff 指标 {metric} 阈值必须为整数，收到 {value!r}")
        return errors
    if value < 0:
        errors.append(f"左侧 Buff 指标 {metric} 阈值不能为负数: {value}")
        return errors
    if value == 0 and op in BUFF_FORBIDDEN_ZERO_OPS:
        errors.append(
            f"左侧 Buff 栏可能滚出屏幕，禁止使用 {metric} {op} 0 判定缺失或零值；正向检出请使用 >= 1 或 > 0"
        )
        return errors
    if op == "<" and value <= 1:
        errors.append(
            f"左侧 Buff 栏可能滚出屏幕，禁止使用 {metric} < {value} 等价判定为 0"
        )
    return errors


def validate_hud_conditions(conditions: Any) -> list[str]:
    """校验条件列表；空列表视为无条件（合法）。"""
    if not isinstance(conditions, (list, tuple)):
        return ["HUD 条件列表必须为数组"]
    errors: list[str] = []
    for idx, cond in enumerate(conditions):
        for err in validate_hud_condition(cond):
            errors.append(f"第{idx + 1}条条件无效: {err}")
    return errors


def _compare_numeric(actual: int | float, op: str, target: int | float) -> bool:
    if op == "<":
        return actual < target
    if op == "<=":
        return actual <= target
    if op == "==":
        return actual == target
    if op == "!=":
        return actual != target
    if op == ">=":
        return actual >= target
    if op == ">":
        return actual > target
    return False


def _compare_enum(actual: str, op: str, target: Any) -> bool:
    if op == "==":
        return actual == target
    if op == "!=":
        return actual != target
    if op == "in":
        return actual in target
    if op == "not_in":
        return actual not in target
    return False


def evaluate_condition(cond: Any, snapshot: Optional[BattleHudSnapshot | Mapping[str, Any]]) -> bool:
    """对单条 HUD 条件做纯 Python Fail-Safe 求值。

    - 无效条件或空快照一律返回 `False`；
    - 固定仪表读数为 `None` 时一律保守返回 `False`（含 `!=` / `not_in`）；
    - 左侧 Buff 未在 `snapshot.buffs` 中且 `not snapshot.buffs_complete` 时，
      无论运算符为何一律返回 `False`（绝不把滚出未见当成 0）。
    """
    if snapshot is None:
        return False
    if validate_hud_condition(cond):
        return False
    snap = snapshot if isinstance(snapshot, BattleHudSnapshot) else BattleHudSnapshot.from_dict(snapshot)
    metric = cond["metric"]
    op = cond["op"]
    value = cond["value"]

    if metric in NUMERIC_GAUGE_METRICS:
        actual = snap.get_metric(metric)
        if actual is None or not _is_valid_number(actual):
            return False
        return _compare_numeric(actual, op, value)

    if metric in ENUM_GAUGE_METRICS:
        actual = snap.get_metric(metric)
        if not isinstance(actual, str):
            return False
        return _compare_enum(actual, op, value)

    # buff:*
    buff_key = buff_key_from_metric(metric)
    if buff_key is None:
        return False
    if buff_key in snap.buffs:
        actual_buff = snap.buffs[buff_key]
        if not _is_valid_int(actual_buff):
            return False
        return _compare_numeric(actual_buff, op, value)
    if not snap.buffs_complete:
        return False
    return _compare_numeric(0, op, value)


def evaluate_conditions(
    conditions: Any,
    snapshot: Optional[BattleHudSnapshot | Mapping[str, Any]],
    *,
    mode: str = "all",
) -> bool:
    """对条件列表求值；空列表返回 True，非法结构或 mode 返回 False。"""
    if not isinstance(conditions, (list, tuple)):
        return False
    if not conditions:
        return True
    if mode not in ("all", "any"):
        return False
    if snapshot is None:
        return False
    snap = snapshot if isinstance(snapshot, BattleHudSnapshot) else BattleHudSnapshot.from_dict(snapshot)
    results = (evaluate_condition(cond, snap) for cond in conditions)
    return all(results) if mode == "all" else any(results)


def _collect_metrics(node: Any, out: set[str]) -> None:
    if isinstance(node, Mapping):
        metric = node.get("metric")
        if isinstance(metric, str) and "op" in node and "value" in node:
            if metric in ALL_HUD_METRICS:
                out.add(metric)
            return
        for key, value in node.items():
            if key in (
                "conditions",
                "card_rules",
                "play_sequences",
                "battle_rules",
                "battle",
                "drinks",
                "professions",
                "conditional_priority_rules",
                "conditional_priority_profiles",
                "use_conditions",
                "use_condition_profiles",
                "hud_drink_rules",
                "use_timing",
            ) or isinstance(value, (Mapping, list, tuple)):
                _collect_metrics(value, out)
    elif isinstance(node, (list, tuple, set, frozenset)):
        for item in node:
            _collect_metrics(item, out)


def extract_required_metrics(rules_or_cfg: Any, *, profession: Optional[str] = None) -> set[str]:
    """静态提取策略规则/配置中引用的全部合法 HUD 指标名。

    未引用任何 HUD 条件时返回空集 `set()`，用于保证 0 额外采样开销。
    当传入 `strategy_v2` 根结构且指定 `profession` 时，仅提取该职业所需指标。
    """
    if rules_or_cfg is None:
        return set()
    target = rules_or_cfg
    if profession and isinstance(rules_or_cfg, Mapping) and isinstance(rules_or_cfg.get("professions"), Mapping):
        target = rules_or_cfg["professions"].get(profession)
        if target is None:
            return set()
    metrics: set[str] = set()
    _collect_metrics(target, metrics)
    return metrics


# ---------------------------------------------------------------------------
# 纯 Python / numpy / 可选 cv2 HUD 视觉与 OCR 解析原语
# ---------------------------------------------------------------------------

def compute_offset_roi(
    box: list[int] | tuple[int, ...],
    roi_offset: list[int] | tuple[int, ...],
    *,
    frame_size: tuple[int, int] = HUD_BUFF_TEMPLATE_RESOLUTION,
) -> Optional[list[int]]:
    """根据模板命中框与相对偏移计算裁剪 ROI，并安全限制在画面内。"""
    if box is None or roi_offset is None or len(box) < 4 or len(roi_offset) < 4:
        return None
    frame_w, frame_h = frame_size
    left = max(0, int(box[0]) + int(roi_offset[0]))
    top = max(0, int(box[1]) + int(roi_offset[1]))
    width = min(int(roi_offset[2]), frame_w - left)
    height = min(int(roi_offset[3]), frame_h - top)
    if width <= 0 or height <= 0:
        return None
    return [left, top, width, height]


def normalize_ocr_tokens(raw_or_reco: Any) -> list[dict[str, Any]]:
    """将 Maa 识别结果或测试字典列表统一为 [{text, confidence, box}]（鸭子类型，零 maa 导入）。"""
    if raw_or_reco is None:
        return []
    items = raw_or_reco
    if not isinstance(raw_or_reco, (list, tuple)):
        hit = getattr(raw_or_reco, "hit", True)
        if not hit:
            return []
        items = getattr(raw_or_reco, "filtered_results", None) or getattr(raw_or_reco, "all_results", None) or []
    tokens: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            text = str(item.get("text") or "")
            conf = item.get("confidence", item.get("score", 1.0))
            box = item.get("box")
        else:
            text = str(getattr(item, "text", None) or "")
            conf = getattr(item, "score", getattr(item, "confidence", 1.0))
            box = getattr(item, "box", None)
        if conf is None:
            conf = 1.0
        tokens.append({
            "text": text,
            "confidence": float(conf),
            "box": list(box) if box is not None else None,
        })
    return tokens


def parse_number_tokens(
    tokens: Any,
    *,
    maximum: int = 99999,
    percent: bool = False,
    min_confidence: float = 0.70,
) -> dict[str, Any]:
    """解析纯数字或百分比 OCR token 列表；存在多值分歧或置信度不足时返回 value=None。"""
    normalized = normalize_ocr_tokens(tokens)
    pattern = r"\d[\d,]*\s*%" if percent else r"[(), .]*\d[\d,]*[(), .]*"
    values: list[tuple[int, float]] = []
    for item in normalized:
        text = unicodedata.normalize("NFKC", item["text"]).strip()
        if not re.fullmatch(pattern, text) or item["confidence"] < min_confidence:
            continue
        value = int(re.sub(r"\D", "", text))
        if 0 <= value <= maximum:
            values.append((value, item["confidence"]))
    if len({val for val, _ in values}) != 1:
        return {
            "value": None,
            "confidence": None,
            "raw_ocr": normalized,
            "reason": "missing_or_ambiguous_number",
        }
    val, conf = max(values, key=lambda pair: pair[1])
    return {"value": val, "confidence": conf, "raw_ocr": normalized, "reason": None}


def merge_number_views(views: list[dict[str, Any]]) -> dict[str, Any]:
    """合并多视角数字读数；仅当所有非空视图一致时采信，存在冲突保守返回 None。"""
    if not views:
        return {"value": None, "confidence": None, "raw_ocr": [], "reason": "no_views"}
    observed = [view for view in views if view.get("value") is not None]
    distinct = {view["value"] for view in observed}
    if len(distinct) == 1:
        best = max(observed, key=lambda view: float(view.get("confidence") or 0.0))
        return {**best, "views": views}
    reason = "conflicting_number_views" if distinct else "missing_or_ambiguous_number"
    merged_raw = [tok for view in views for tok in (view.get("raw_ocr") or ())]
    return {"value": None, "confidence": None, "raw_ocr": merged_raw, "reason": reason, "views": views}


def resolve_genki_views(
    views: list[dict[str, Any]],
    *,
    enlarged_reader: Optional[Callable[[tuple[int, int, int, int]], Any]] = None,
) -> dict[str, Any]:
    """融合双宽框元气读数；分歧时按 gkmsuinet d1fe024 执行双 3× 放大仲裁，双空时放大宽框补读。"""
    merged = merge_number_views(views)
    if merged["value"] is not None:
        return merged
    if merged.get("reason") == "conflicting_number_views":
        observed = [view for view in views if view.get("value") is not None]
        if len(observed) == 2 and enlarged_reader is not None:
            weak, strong = sorted(observed, key=lambda view: float(view.get("confidence") or 0.0))
            if (
                float(weak.get("confidence") or 0.0) < GENKI_CONFLICT_WEAK_CONF
                and float(strong.get("confidence") or 0.0) >= GENKI_CONFLICT_STRONG_CONF
            ):
                checks = []
                for view in observed:
                    roi = view.get("roi")
                    raw = enlarged_reader(tuple(roi)) if roi is not None else []
                    checks.append(parse_number_tokens(raw, maximum=99999, percent=False))
                if all(
                    check["value"] == strong["value"]
                    and float(check.get("confidence") or 0.0) >= GENKI_CONFLICT_STRONG_CONF
                    for check in checks
                ):
                    return {**strong, "views": views, "enlarged_views": checks, "reason": None}
        return merged
    if enlarged_reader is not None:
        wide_roi = GENKI_ROIS[-1]
        if views and views[-1].get("roi") is not None:
            wide_roi = tuple(views[-1]["roi"])
        enlarged = parse_number_tokens(enlarged_reader(wide_roi), maximum=99999, percent=False)
        if enlarged["value"] is not None:
            return {**enlarged, "views": views, "enlarged_views": [enlarged], "reason": None}
    return merged


def parse_stamina_tokens(tokens: Any, *, min_confidence: float = 0.70) -> tuple[Optional[int], Optional[int]]:
    """解析体力读数：兼容纯当前值（如 '28'）与 '当前/上限'（如 '28/35'）。"""
    normalized = normalize_ocr_tokens(tokens)
    slash_pairs: list[tuple[int, int]] = []
    for item in normalized:
        if item["confidence"] < min_confidence:
            continue
        text = unicodedata.normalize("NFKC", item["text"]).strip()
        match = re.fullmatch(r"(\d{1,3})\s*/\s*(\d{1,3})", text)
        if match:
            cur, total = int(match.group(1)), int(match.group(2))
            if 0 <= cur <= total <= 999 and total > 0:
                slash_pairs.append((cur, total))
    if slash_pairs:
        if len(set(slash_pairs)) == 1:
            return slash_pairs[0]
        return None, None
    parsed = parse_number_tokens(normalized, maximum=999, percent=False, min_confidence=min_confidence)
    return parsed["value"], None


def parse_multiplier_pct(tokens: Any, *, min_confidence: float = 0.70) -> Optional[int]:
    """解析绝对属性倍率百分比（严格要求带 '%'，如 '200%' -> 200，防止把无关数字当倍率或首回合假阳性）。"""
    parsed = parse_number_tokens(tokens, maximum=99999, percent=True, min_confidence=min_confidence)
    return parsed["value"]


def parse_attribute_tokens(tokens: Any, *, min_confidence: float = 0.70) -> Optional[str]:
    """从倍率区 OCR 文本中解析当前审查属性（vocal / dance / visual）；冲突返回 None。"""
    normalized = normalize_ocr_tokens(tokens)
    found: set[str] = set()
    token_groups = (
        ("vocal", ("ボーカル", "声乐", "聲樂", "vocal")),
        ("dance", ("ダンス", "舞蹈", "dance")),
        ("visual", ("ビジュアル", "形象", "visual")),
    )
    for item in normalized:
        if item["confidence"] < min_confidence:
            continue
        text = unicodedata.normalize("NFKC", item["text"]).casefold()
        for attr, markers in token_groups:
            if any(marker in text for marker in markers):
                found.add(attr)
    return next(iter(found)) if len(found) == 1 else None


def resolve_attribute_and_ring(
    image: Any,
    remaining_turns: Optional[int] = None,
    ocr_attribute: Optional[str] = None,
) -> dict[str, Any]:
    """综合倍率区 OCR、底色分类与 720×1280 回合色环解算当前审查属性与日程。

    底色分类仅用于交叉核验完整色环：当 OCR 未读出属性时，仅当 `exam_turn_ring` 成功解算
    （`ring is not None`）才采信底色对应的属性，避免无色环核验时误报。
    """
    bv = _battle_vision()
    ocr_resolved = normalize_attribute(ocr_attribute)
    resolved = ocr_resolved
    ring = None
    if _is_valid_int(remaining_turns) and remaining_turns >= 1:
        ring_attr = CANONICAL_TO_RING_ATTR.get(ocr_resolved) if ocr_resolved else None
        ring = bv.exam_turn_ring(
            image,
            remaining_turns,
            ring_attr,
            allow_color_attribute=(ring_attr is None),
        )
        if resolved is None and isinstance(ring, dict) and ring.get("remaining_types"):
            code_map = {1: "vocal", 2: "dance", 3: "visual"}
            resolved = code_map.get(ring["remaining_types"][0])
    return {"attribute": resolved, "ring": ring}


def parse_buff_value_tokens(
    tokens: Any,
    format_name: str,
    *,
    min_confidence: float = 0.70,
    allow_bare_digits_for_turns: bool = False,
) -> dict[str, Any]:
    """解析单个 Buff 数值视图，支持 bc24af9 容错（ターン|ターノ|夕ーン|回合）。"""
    normalized = normalize_ocr_tokens(tokens)
    if format_name in ("integer", "percent"):
        return parse_number_tokens(
            normalized,
            maximum=9999,
            percent=(format_name == "percent"),
            min_confidence=min_confidence,
        )
    if format_name == "turns":
        accepted = []
        for item in normalized:
            text = unicodedata.normalize("NFKC", item["text"]).strip()
            match = re.fullmatch(r"(\d{1,4})\s*(?:ターン|ターノ|夕ーン|回合)", text)
            if match:
                accepted.append({**item, "text": match.group(1)})
            elif allow_bare_digits_for_turns and re.fullmatch(r"\d{1,4}", text):
                accepted.append({**item, "text": text})
        result = parse_number_tokens(accepted, maximum=9999, percent=False, min_confidence=min_confidence)
        result["raw_ocr"] = normalized
        return result
    return {"value": None, "confidence": None, "raw_ocr": normalized, "reason": "unsupported_format"}


def has_incompatible_buff_unit(views: list[dict[str, Any]], format_name: str) -> bool:
    """检查宽框 OCR 中是否出现与目标 Buff 语义冲突的单位（如基础层数读出 % 或 ターン）。"""
    pattern = {
        "integer": r"\d\s*(?:%|ターン|ターノ|夕ーン|回合|回|次)",
        "turns": r"\d\s*%",
    }.get(format_name)
    if not pattern:
        return False
    for view in views:
        for item in view.get("raw_ocr") or ():
            text = unicodedata.normalize("NFKC", str(item.get("text") or ""))
            if re.search(pattern, text):
                return True
    return False


def extract_glued_digit_prefix(
    tokens: Any,
    *,
    min_confidence: float = BUFF_WIDE_PREFIX_MIN_CONFIDENCE,
) -> Optional[int]:
    """08ca400 宽框粘连检测：单 token 且置信度达标时提取紧跟状态名前的纯数字前缀（如 '12好印象' -> 12）。"""
    normalized = normalize_ocr_tokens(tokens)
    if len(normalized) != 1 or normalized[0]["confidence"] < min_confidence:
        return None
    text = unicodedata.normalize("NFKC", normalized[0]["text"]).strip()
    match = re.fullmatch(r"(\d{1,4})[a-zA-Z\u3040-\u30ff\u3400-\u9fff]+", text)
    return int(match.group(1)) if match else None


def resolve_buff_number_views(
    wide_raw_views: list[Any],
    format_name: str,
    narrow_reader: Optional[Callable[[], Any]] = None,
    *,
    narrow_min_confidence: float = BUFF_NARROW_MIN_CONFIDENCE,
) -> dict[str, Any]:
    """08ca400 纯算法：融合宽框视图并在粘连/分歧时触发窄框 digits_roi_offset 独立核验。

    规则：
    1. 任一宽框出现冲突单位（例如 integer 槽出现 '%' 或 'ターン'）立即拒绝；
    2. 宽框得到唯一有效数值时直接采信，不触发窄框 OCR；
    3. 当宽框无有效值且各宽框均呈现同一数字+状态名粘连前缀，或宽框出现多值分歧时，
       调用 `narrow_reader()`；仅当窄框读数命中候选值且置信度 >= 0.90 时采信。
    """
    parsed_views = [parse_buff_value_tokens(raw, format_name) for raw in wide_raw_views]
    if not parsed_views:
        return {"value": None, "confidence": None, "reason": "no_views", "narrow_checked": False, "views": []}
    if has_incompatible_buff_unit(parsed_views, format_name):
        return {
            "value": None,
            "confidence": None,
            "reason": "value_unit_conflict",
            "narrow_checked": False,
            "views": parsed_views,
        }
    observed_values = {view["value"] for view in parsed_views if view["value"] is not None}
    if len(observed_values) == 1:
        best = max((v for v in parsed_views if v["value"] is not None), key=lambda v: float(v.get("confidence") or 0.0))
        return {
            "value": best["value"],
            "confidence": best["confidence"],
            "reason": None,
            "narrow_checked": False,
            "views": parsed_views,
        }

    prefixes = [extract_glued_digit_prefix(view["raw_ocr"]) for view in parsed_views]
    confirmed_prefix = bool(prefixes) and all(p is not None for p in prefixes) and len(set(prefixes)) == 1
    if narrow_reader is not None and (len(observed_values) > 1 or confirmed_prefix):
        narrow_raw = narrow_reader()
        narrow_view = parse_buff_value_tokens(
            narrow_raw,
            format_name,
            allow_bare_digits_for_turns=True,
        )
        all_views = [*parsed_views, narrow_view]
        if has_incompatible_buff_unit([narrow_view], format_name):
            return {
                "value": None,
                "confidence": None,
                "reason": "value_unit_conflict",
                "narrow_checked": True,
                "views": all_views,
            }
        candidates = observed_values if observed_values else {prefixes[0]}
        if (
            narrow_view["value"] in candidates
            and float(narrow_view.get("confidence") or 0.0) >= narrow_min_confidence
        ):
            return {
                "value": narrow_view["value"],
                "confidence": narrow_view["confidence"],
                "reason": None,
                "narrow_checked": True,
                "views": all_views,
            }
        return {
            "value": None,
            "confidence": narrow_view.get("confidence"),
            "reason": "narrow_recheck_rejected",
            "narrow_checked": True,
            "views": all_views,
        }

    reason = "conflicting_value_views" if len(observed_values) > 1 else "value_not_observed"
    return {
        "value": None,
        "confidence": None,
        "reason": reason,
        "narrow_checked": False,
        "views": parsed_views,
    }


def box_overlap_ratio(left: list[int] | tuple[int, ...], right: list[int] | tuple[int, ...]) -> float:
    """计算两个 [x, y, w, h] 矩形的 IoU。"""
    x0 = max(left[0], right[0])
    y0 = max(left[1], right[1])
    x1 = min(left[0] + left[2], right[0] + right[2])
    y1 = min(left[1] + left[3], right[1] + right[3])
    inter = max(0, x1 - x0) * max(0, y1 - y0)
    union = left[2] * left[3] + right[2] * right[3] - inter
    return float(inter) / float(union) if union > 0 else 0.0


def resolve_buff_template_groups(
    hits: list[dict[str, Any]],
    *,
    default_ambiguity_margin: float = BUFF_AMBIGUITY_MARGIN,
    value_reader: Optional[Callable[[list[int], dict[str, Any]], list[Any]]] = None,
    deduplicate_keys: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    """对 Buff 模板命中结果按位置聚类，按匹配分降序做 value_family 消歧与歧义边界裁决。

    每条 hit 须含 `box`、`score`、`definition`。
    - 聚类后按最高匹配分降序遍历（对齐 upstream/main state.py:277），避免上方误匹配抢占 key；
    - 当 `value_reader` 传入且同簇包含同一 `value_family` 的不同格式模板（如 `concentration` 整数
      与 `concentration_effect` 百分比）时，通过宽框 OCR 单位互斥筛选候选族；
    - `deduplicate_keys=False` 供调用方在宽框单位校验通过后再写入 `seen_keys`。
    """
    groups: list[list[dict[str, Any]]] = []
    valid_hits = []
    for hit in hits:
        box = hit.get("box")
        score = float(hit.get("score") or 0.0)
        if box and len(box) >= 4 and math.isfinite(score):
            valid_hits.append({**hit, "score": score})
    for hit in sorted(valid_hits, key=lambda item: -item["score"]):
        box = hit["box"]
        group = next((g for g in groups if box_overlap_ratio(g[0]["box"], box) >= 0.45), None)
        if group is None:
            groups.append([hit])
        else:
            group.append(hit)
    groups.sort(key=lambda g: -g[0]["score"])

    accepted: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    had_ambiguity = False
    for group in groups:
        active_group = group
        family = active_group[0]["definition"].get("value_family")
        relatives = [h for h in active_group if family and h["definition"].get("value_family") == family]
        if value_reader is not None and len({h["definition"]["format"] for h in relatives}) > 1:
            observed_formats: set[str] = set()
            for rel in relatives:
                rel_def = rel["definition"]
                fmt = rel_def["format"]
                wide_raw = value_reader(rel["box"], rel_def) or []
                parsed = [parse_buff_value_tokens(raw, fmt) for raw in wide_raw]
                if has_incompatible_buff_unit(parsed, fmt):
                    continue
                if any(view["value"] is not None for view in parsed) or (
                    fmt == "integer" and any(extract_glued_digit_prefix(view["raw_ocr"]) is not None for view in parsed)
                ):
                    observed_formats.add(fmt)
            if len(observed_formats) == 1:
                winner_fmt = next(iter(observed_formats))
                active_group = [
                    h for h in active_group
                    if h["definition"].get("value_family") != family or h["definition"]["format"] == winner_fmt
                ]
        best = active_group[0]
        entry = best["definition"]
        if float(best.get("score") or 0.0) < float(entry["threshold"]):
            continue
        rival = next((item for item in active_group[1:] if item["definition"]["buff_key"] != entry["buff_key"]), None)
        margin = (
            max(
                float(entry.get("ambiguity_margin", default_ambiguity_margin)),
                float(rival["definition"].get("ambiguity_margin", default_ambiguity_margin)),
            )
            if rival is not None
            else default_ambiguity_margin
        )
        if rival is not None and float(best["score"]) - float(rival["score"]) < margin:
            had_ambiguity = True
            continue
        if deduplicate_keys:
            if entry["buff_key"] in seen_keys:
                had_ambiguity = True
                continue
            seen_keys.add(entry["buff_key"])
        accepted.append(best)
    return accepted, had_ambiguity


def _slot_looks_occupied(image: Any, roi: tuple[int, int, int, int]) -> bool:
    """纯 numpy 检测 Buff 槽位是否存在高对比度图标徽标（兼容 cv2 is None）。"""
    bv = _battle_vision()
    np = _numpy()
    crop = bv._crop_bgr(image, roi)
    if crop is None:
        return True
    arr = crop.astype(np.float32)
    gray = arr.mean(axis=2)
    # 图标具有明显的边界梯度与亮度动态范围；空槽仅呈现平滑背景。
    gx = np.abs(np.diff(gray, axis=1)).mean()
    gy = np.abs(np.diff(gray, axis=0)).mean()
    edge_energy = float(gx + gy)
    luminance_std = float(gray.std())
    chroma = float((arr.max(axis=2) - arr.min(axis=2)).mean())
    return (edge_energy >= 12.0 and luminance_std >= 28.0) or (chroma >= 45.0 and luminance_std >= 22.0)


def detect_buff_sidebar_truncated(
    image: Any,
    matched_boxes: Any = (),
    *,
    ignored_boxes: Any = (),
) -> bool:
    """判定左侧 Buff 栏是否满格/可能发生滚动截断（无法证明完整时保守返回 True）。

    `ignored_boxes` 用于排除已识别的固定非 Buff 槽位（例如全力/強気指针图标 `[0, 220, 95, 85]`
    对槽 0 `(14, 233, 60, 60)` 的占用），不计入 Buff 数量上限与底部溢出判据。
    """
    bv = _battle_vision()
    if not bv._is_bgr_image(image) or image.shape[:2] != (
        bv.FRAME_HEIGHT,
        bv.FRAME_WIDTH,
    ):
        return True
    boxes = [box for box in (matched_boxes or ()) if box is not None and len(box) >= 4]
    ignored = [box for box in (ignored_boxes or ()) if box is not None and len(box) >= 4]
    if len(boxes) >= BUFF_SLOT_COUNT - 1:
        return True
    if any(int(box[1]) + int(box[3]) >= BUFF_OVERFLOW_BOTTOM_Y for box in boxes):
        return True
    explained_boxes = [*boxes, *ignored]
    # 遍历全部 8 个左侧 Buff 槽位：
    # - 底部两槽（slot 6/7）被占说明侧栏满格或已发生滚动截断；
    # - 前 6 槽（slot 0..5）若视觉被占却未被 matched_boxes / ignored_boxes 覆盖（如淡色/闪白漏检或未注册图标），
    #   同样保守判为不完整，严禁后续将漏检 Buff 视作 0。
    for slot in range(BUFF_SLOT_COUNT):
        cy = round(BUFF_SLOT_BASE_Y + slot * BUFF_SLOT_PITCH_Y)
        slot_roi = (14, cy - 30, 60, 60)
        if not _slot_looks_occupied(image, slot_roi):
            continue
        if slot >= BUFF_SLOT_COUNT - 2:
            return True
        covered = any(
            abs((float(box[1]) + float(box[3]) / 2.0) - cy) <= BUFF_SLOT_PITCH_Y / 2.0
            or box_overlap_ratio(box, slot_roi) >= 0.25
            for box in explained_boxes
        )
        if not covered:
            return True
    return False


def is_buff_sidebar_complete(
    image: Any,
    matched_boxes: Any = (),
    *,
    ambiguous: bool = False,
    has_errors: bool = False,
    ignored_boxes: Any = (),
) -> bool:
    """仅当画面有效、无模板歧义、无识别错误且左侧栏未满格/截断时才判定 buffs_complete=True。"""
    if ambiguous or has_errors:
        return False
    return not detect_buff_sidebar_truncated(image, matched_boxes, ignored_boxes=ignored_boxes)
