"""HIF 本战按需惰性 HUD 视觉解析与 Fail-Safe 条件求值（纯 Python + cv2，严格零 maa 导入）。"""
from __future__ import annotations

import re
import math
import zlib
import base64
import unicodedata
from functools import lru_cache
from dataclasses import field, dataclass
from typing import Any, Callable, Mapping, Optional

import cv2

from extensions.hif.ui_vision import coerce_box4, coerce_coords


def _numpy():
    import numpy as np
    return np


def _battle_vision():
    from extensions.hif import battle_vision
    return battle_vision

HUD_BUFF_TEMPLATE_SOURCE_COMMIT = "fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d"
HUD_UPSTREAM_STANCE_SOURCE_COMMIT = "f23ef94465370294e12396abdffaab99e7788744"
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

EXTENDED_NUMERIC_METRICS: frozenset[str] = frozenset({
    "hand_card_count",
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
ALL_HUD_METRICS: frozenset[str] = FIXED_GAUGE_METRICS | EXTENDED_NUMERIC_METRICS | BUFF_METRICS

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
CANONICAL_TO_POINTER_LABEL: dict[str, str] = {
    "full_power": "全力",
    "strong": "強気",
    "preserve": "温存",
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

# 720×1280 竖屏 HUD ROI：体力避左侧绿心防 0 体力连读十位；双宽元气框防 3~4 位左溢并支持 3× 放大仲裁。
STAMINA_ROI: tuple[int, int, int, int] = (580, 206, 62, 44)
PREBATTLE_STAMINA_MIN_CONFIDENCE = 0.80
GENKI_ROIS: tuple[tuple[int, int, int, int], ...] = (
    (606, 170, 109, 43),
    (591, 169, 126, 45),
)
GENKI_CONFLICT_WEAK_CONF = 0.85
GENKI_CONFLICT_STRONG_CONF = 0.95
MULTIPLIER_ATTR_ROI: tuple[int, int, int, int] = (106, 44, 115, 81)
POINTER_SLOT_ROI: tuple[int, int, int, int] = (0, 220, 95, 85)
POINTER_AMBIGUITY_MARGIN = 0.025
POINTER_BUFF_OVERLAP_IOU = 0.45
FULL_POWER_CHARGE_OFFSETS: tuple[tuple[int, int, int, int], ...] = (
    (92, 6, 65, 40),
    (97, 8, 60, 38),
)
FULL_POWER_VALUE_FALLBACK_ROI: tuple[int, int, int, int] = (108, 238, 65, 46)
ADDITIONAL_CARD_USES_ROI: tuple[int, int, int, int] = (0, 720, 95, 130)
BUFF_SIDEBAR_ROI: tuple[int, int, int, int] = (0, 232, 84, 538)
BUFF_SLOT_COUNT = 8
BUFF_SLOT_BASE_Y = 263.0
BUFF_SLOT_PITCH_Y = 61.4
BUFF_OVERFLOW_BOTTOM_Y = 680
OVERFLOW_DOT_X = 43
OVERFLOW_DOT_YS: tuple[int, int, int] = (731, 738, 745)
OVERFLOW_GAP_YS: tuple[int, int, int, int] = (728, 734, 741, 748)
BUFF_AMBIGUITY_MARGIN = 0.025
BUFF_ABSENT_MAX_RAW_SCORE = 0.85
BUFF_WIDE_PREFIX_MIN_CONFIDENCE = 0.70
BUFF_NARROW_MIN_CONFIDENCE = 0.90

# 上游 4 张 56×56 绿幕状态指针模板规格（f23ef94 / 720×1280 基准；stance_neutral 仅内部判槽 0 占位）
POINTER_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "stance_strength",
        "state": "強気",
        "canonical_state": "strong",
        "name": "強気",
        "neutral": False,
        "template": "hif/hud_buffs/stance_strength.png",
        "template_sha256": "d30ec1f6d5ad34617e69db39b71dd56b4f6450a0c0f58cf5b9436732cc90f5bb",
        "roi": [0, 232, 84, 68],
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": POINTER_AMBIGUITY_MARGIN,
        "charge_offsets": FULL_POWER_CHARGE_OFFSETS,
    },
    {
        "id": "stance_preservation",
        "state": "温存",
        "canonical_state": "preserve",
        "name": "温存",
        "neutral": False,
        "template": "hif/hud_buffs/stance_preservation.png",
        "template_sha256": "17eaa9aa70ed992371c32f44a34cc3ea268c40aa45e5522947601a7a3778f25e",
        "roi": [0, 232, 84, 68],
        "threshold": 0.98,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": POINTER_AMBIGUITY_MARGIN,
        "charge_offsets": FULL_POWER_CHARGE_OFFSETS,
    },
    {
        "id": "stance_full_power",
        "state": "全力",
        "canonical_state": "full_power",
        "name": "全力",
        "neutral": False,
        "template": "hif/hud_buffs/stance_full_power.png",
        "template_sha256": "5aa90c5beebb4f97b6f76564da80a9ca67fc784d4fdb2d9759b3de563105978d",
        "roi": [0, 232, 84, 68],
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": POINTER_AMBIGUITY_MARGIN,
        "charge_offsets": FULL_POWER_CHARGE_OFFSETS,
    },
    {
        "id": "stance_neutral",
        "state": None,
        "canonical_state": None,
        "name": "通常",
        "neutral": True,
        "template": "hif/hud_buffs/stance_neutral.png",
        "template_sha256": "bfb3be05b3fc4e58537066f5dd35caaa302f6b7f9088840b0b0d288adca029f9",
        "roi": [0, 210, 84, 90],
        "threshold": 0.93,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": POINTER_AMBIGUITY_MARGIN,
        "charge_offsets": FULL_POWER_CHARGE_OFFSETS,
    },
)
_POINTER_TEMPLATE_BY_ID: dict[str, dict[str, Any]] = {entry["id"]: entry for entry in POINTER_TEMPLATES}
_POINTER_TEMPLATE_BY_CANONICAL: dict[str, dict[str, Any]] = {
    entry["canonical_state"]: entry for entry in POINTER_TEMPLATES if entry["canonical_state"] is not None
}

# 核心 6 职业绿幕 Buff 模板规格（720×1280 基准 / 56×56 绿幕 PNG）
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
        "digits_roi_offset": None,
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
        "digits_roi_offset": None,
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
        "digits_roi_offset": None,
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

# 固定非侧栏绿幕徽标模板（Phase 1 纯后端内用；sidebar=False 严禁送入侧栏截断判据）
HUD_FIXED_BADGE_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "additional_card_uses",
        "buff_key": "additional_card_uses",
        "metric": None,
        "name": "スキルカード使用数追加",
        "template": "hif/hud_buffs/additional_card_uses.png",
        "template_sha256": "06e31dc0801e14a57165f832ad24f2a7e8b9fa008c61f3e9a717c7b25d1ffe5a",
        "roi": ADDITIONAL_CARD_USES_ROI,
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": BUFF_AMBIGUITY_MARGIN,
        "format": "integer",
        "roi_offset": (36, 29, 70, 42),
        "second_roi_offset": (40, 31, 66, 40),
        "digits_roi_offset": (36, 36, 48, 30),
        "sidebar": False,
    },
)

# 侧栏内用绿幕 Buff 模板（Phase 1 纯后端内用，不加入 KNOWN_BUFF_METRICS / SUPPORTED_BUFF_KEYS）
HUD_INTERNAL_BUFF_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "double_card_effect",
        "buff_key": "double_card_effect",
        "metric": None,
        "name": "スキルカード追加発動",
        "template": "hif/hud_buffs/double_card_effect_inactive.png",
        "template_sha256": "aee6926e94eae5769f9b5097afef607ff2bceaf2e1d0ae20e1285e5f531312a4",
        "roi": list(BUFF_SIDEBAR_ROI),
        "threshold": 0.94,
        "method": 10001,
        "green_mask": True,
        "ambiguity_margin": BUFF_AMBIGUITY_MARGIN,
        "format": "times",
        "roi_offset": (36, 29, 125, 42),
        "second_roi_offset": (40, 31, 121, 40),
        "digits_roi_offset": None,
        "sidebar": True,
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
    additional_card_uses: Optional[int] = None
    double_card_effect: Optional[int] = None
    hand_card_count: Optional[int] = None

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
        object.__setattr__(
            self,
            "additional_card_uses",
            int(self.additional_card_uses) if _is_valid_int(self.additional_card_uses) else None,
        )
        object.__setattr__(
            self,
            "double_card_effect",
            int(self.double_card_effect) if _is_valid_int(self.double_card_effect) else None,
        )
        object.__setattr__(
            self,
            "hand_card_count",
            int(self.hand_card_count)
            if _is_valid_int(self.hand_card_count) and self.hand_card_count >= 0
            else None,
        )

    def get_metric(self, metric: str) -> Optional[int | float | str]:
        """按标准指标名读取标量值；未读出或未知指标返回 None。"""
        if metric in FIXED_GAUGE_METRICS or metric in EXTENDED_NUMERIC_METRICS:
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
            "additional_card_uses": self.additional_card_uses,
            "double_card_effect": self.double_card_effect,
            "hand_card_count": self.hand_card_count,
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
            additional_card_uses=(
                data.get("additional_card_uses") if _is_valid_int(data.get("additional_card_uses")) else None
            ),
            double_card_effect=(
                data.get("double_card_effect") if _is_valid_int(data.get("double_card_effect")) else None
            ),
            hand_card_count=(
                data.get("hand_card_count")
                if _is_valid_int(data.get("hand_card_count")) and data.get("hand_card_count") >= 0
                else None
            ),
        )


def validate_hud_condition(cond: Any) -> list[str]:
    """严格校验单条 HUD 条件；Fail-Safe 铁律：buff:* 严禁 ==0/!=0/<=0/<1/>=0 或负数阈值。"""
    if not isinstance(cond, Mapping):
        return ["战斗条件必须为对象"]
    errors: list[str] = []
    extra_keys = set(cond) - {"metric", "op", "value"}
    if extra_keys:
        errors.append(f"战斗条件包含未知字段: {sorted(extra_keys)}")
    for required in ("metric", "op", "value"):
        if required not in cond:
            errors.append(f"战斗条件缺少必填字段: {required}")
    if errors:
        return errors

    metric = cond["metric"]
    op = cond["op"]
    value = cond["value"]

    if not isinstance(metric, str) or metric not in ALL_HUD_METRICS:
        return [f"不支持的战斗条件: {metric!r}"]

    if metric in NUMERIC_GAUGE_METRICS or metric in EXTENDED_NUMERIC_METRICS:
        if not isinstance(op, str) or op not in NUMERIC_OPS:
            errors.append(f"数值指标 {metric} 不支持运算符 {op!r}")
        if metric == "stamina_pct":
            if not _is_valid_number(value) or not (0.0 <= float(value) <= 100.0):
                errors.append(f"体力百分比 {metric} 阈值必须为 0~100 的数值，收到 {value!r}")
        else:
            if not _is_valid_int(value) or value < 0:
                errors.append(f"数值指标 {metric} 阈值必须为非负整数，收到 {value!r}")
        return errors

    if metric in ENUM_GAUGE_METRICS:
        valid_values = ENUM_GAUGE_VALUES[metric]
        if not isinstance(op, str) or op not in ENUM_OPS:
            errors.append(f"选项指标 {metric} 不支持运算符 {op!r}")
            return errors
        if op in ("==", "!="):
            if not isinstance(value, str) or value not in valid_values:
                errors.append(f"选项指标 {metric} 取值无效: {value!r}，允许 {sorted(valid_values)}")
        else:
            if not isinstance(value, (list, tuple)) or not value or any(
                not isinstance(item, str) or item not in valid_values for item in value
            ):
                errors.append(f"选项指标 {metric} 列表取值无效: {value!r}，允许 {sorted(valid_values)}")
        return errors

    # 左侧可滚出 Buff 栏（buff:*）严格 Fail-Safe 校验
    if not isinstance(op, str) or op not in NUMERIC_OPS:
        errors.append(f"左侧状态 {metric} 不支持运算符 {op!r}")
        return errors
    if not _is_valid_int(value):
        errors.append(f"左侧状态 {metric} 阈值必须为整数，收到 {value!r}")
        return errors
    if value < 0:
        errors.append(f"左侧状态 {metric} 阈值不能为负数: {value}")
        return errors
    if value == 0 and op in BUFF_FORBIDDEN_ZERO_OPS:
        errors.append(
            f"左侧状态栏可能滚出屏幕，禁止使用 {metric} {op} 0 判定缺失或零值；"
            "仅支持判断至少 1 层（>= 1 或 > 0）（安全保护 / Fail-Safe）"
        )
        return errors
    if op == "<" and value <= 1:
        errors.append(
            f"左侧状态栏可能滚出屏幕，禁止使用 {metric} < {value} 等价判定为 0（安全保护 / Fail-Safe）"
        )
    return errors


def validate_hud_conditions(conditions: Any) -> list[str]:
    """校验条件列表；空列表视为无条件（合法）。"""
    if not isinstance(conditions, (list, tuple)):
        return ["战斗条件列表必须为数组"]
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
    """单条 HUD 条件 Fail-Safe 求值：固定仪表 None 或 not buffs_complete 未检出 Buff 一律返 False。"""
    if snapshot is None:
        return False
    if validate_hud_condition(cond):
        return False
    snap = snapshot if isinstance(snapshot, BattleHudSnapshot) else BattleHudSnapshot.from_dict(snapshot)
    metric = cond["metric"]
    op = cond["op"]
    value = cond["value"]

    if metric in NUMERIC_GAUGE_METRICS or metric in EXTENDED_NUMERIC_METRICS:
        actual = snap.get_metric(metric)
        if actual is None or not _is_valid_number(actual):
            return False
        return _compare_numeric(actual, op, value)

    if metric in ENUM_GAUGE_METRICS:
        actual = snap.get_metric(metric)
        if not isinstance(actual, str):
            return False
        return _compare_enum(actual, op, value)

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


evaluate_hud_condition = evaluate_condition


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
    """静态提取策略规则/配置引用的全部合法 HUD 指标（空集表示 0 额外采样开销）。"""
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


def compute_offset_roi(
    box: list[int] | tuple[int, ...],
    roi_offset: list[int] | tuple[int, ...],
    *,
    frame_size: tuple[int, int] = HUD_BUFF_TEMPLATE_RESOLUTION,
) -> Optional[list[int]]:
    """根据模板命中框与相对偏移计算裁剪 ROI，并安全限制在画面内。"""
    parsed_box = coerce_box4(box, require_positive=True)
    parsed_offset = coerce_box4(roi_offset, require_positive=True)
    if parsed_box is None or parsed_offset is None:
        return None
    frame_w, frame_h = frame_size
    left = max(0, parsed_box[0] + parsed_offset[0])
    top = max(0, parsed_box[1] + parsed_offset[1])
    width = min(parsed_offset[2], frame_w - left)
    height = min(parsed_offset[3], frame_h - top)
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
        norm_box = coerce_coords(box, min_len=2)
        if norm_box is not None and len(norm_box) == 4 and (norm_box[2] <= 0 or norm_box[3] <= 0):
            norm_box = None
        tokens.append({
            "text": text,
            "confidence": float(conf),
            "box": list(norm_box) if norm_box is not None else None,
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
    """融合双宽框元气读数；分歧时双 3× 放大仲裁，双空时放大宽框补读。"""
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


def _parse_stamina_slash_text(text: str) -> tuple[Optional[tuple[int, int]], bool]:
    """从单段 NFKC 文本解析唯一合法 '当前/上限' 体力对；返回 (pair, saw_invalid_slash)。"""
    if "/" not in text:
        return None, False
    match = re.fullmatch(r"[^\d/\-]*(\d{1,3})\s*/\s*(\d{1,3})[^\d/]*", text)
    if match:
        cur, total = int(match.group(1)), int(match.group(2))
        if 0 <= cur <= total <= 999 and total > 0:
            return (cur, total), False
        return None, True
    if re.search(r"\d\s*/\s*\d", text):
        return None, True
    return None, False


def parse_stamina_tokens(tokens: Any, *, min_confidence: float = 0.70) -> tuple[Optional[int], Optional[int]]:
    """解析体力读数：兼容纯当前值（如 '28'）与 '当前/上限'（如 '28/35'、三位数及拆框）。"""
    normalized = normalize_ocr_tokens(tokens)
    eligible = [item for item in normalized if item["confidence"] >= min_confidence]
    slash_pairs: list[tuple[int, int]] = []
    saw_invalid_slash = False
    for item in eligible:
        text = unicodedata.normalize("NFKC", item["text"]).strip()
        pair, invalid = _parse_stamina_slash_text(text)
        if pair is not None:
            slash_pairs.append(pair)
        elif invalid:
            saw_invalid_slash = True
    if saw_invalid_slash:
        return None, None
    if slash_pairs:
        return slash_pairs[0] if len(set(slash_pairs)) == 1 else (None, None)
    if len(eligible) >= 2 and any("/" in unicodedata.normalize("NFKC", item["text"]) for item in eligible):
        box_coords = [coerce_coords(item["box"], min_len=2) for item in eligible]
        ordered = (
            [item for _, item in sorted(zip(box_coords, eligible), key=lambda pair: (pair[0][0], pair[0][1]))]
            if all(coords is not None for coords in box_coords)
            else eligible
        )
        joined = "".join(unicodedata.normalize("NFKC", item["text"]).strip() for item in ordered)
        pair, invalid = _parse_stamina_slash_text(joined)
        if pair is not None:
            return pair
        if invalid:
            return None, None
    parsed = parse_number_tokens(normalized, maximum=999, percent=False, min_confidence=min_confidence)
    return parsed["value"], None


def parse_prebattle_stamina_max(
    tokens: Any,
    *,
    min_confidence: float = PREBATTLE_STAMINA_MIN_CONFIDENCE,
) -> Optional[int]:
    """战前日程/商店体力栏解析上限（仅采信合法 'cur/max' 且 score >= min_confidence，拒收纯数字）。"""
    _cur, stamina_max = parse_stamina_tokens(tokens, min_confidence=min_confidence)
    return stamina_max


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
    *,
    allowed_totals: Optional[tuple[int, ...]] = None,
) -> dict[str, Any]:
    """综合倍率区 OCR、底色与色环解算当前审查属性；无 OCR 时须色环解算成功才采信底色。"""
    bv = _battle_vision()
    ocr_resolved = normalize_attribute(ocr_attribute)
    resolved = ocr_resolved
    ring = None
    if _is_valid_int(remaining_turns) and remaining_turns >= 1:
        ring_attr = CANONICAL_TO_RING_ATTR.get(ocr_resolved) if ocr_resolved else None
        ring_kwargs: dict[str, Any] = {"allow_color_attribute": (ring_attr is None)}
        if allowed_totals is not None:
            ring_kwargs["allowed_totals"] = allowed_totals
        ring = bv.exam_turn_ring(
            image,
            remaining_turns,
            ring_attr,
            **ring_kwargs,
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
    """解析单个 Buff 数值视图（含 ターン/ターノ/夕ーン/回合 与 回/次 OCR 容错）。"""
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
    if format_name == "times":
        accepted = []
        for item in normalized:
            text = unicodedata.normalize("NFKC", item["text"]).strip()
            match = re.fullmatch(r"(\d{1,4})\s*(?:回|次)", text)
            if match:
                accepted.append({**item, "text": match.group(1)})
        result = parse_number_tokens(accepted, maximum=9999, percent=False, min_confidence=min_confidence)
        result["raw_ocr"] = normalized
        return result
    return {"value": None, "confidence": None, "raw_ocr": normalized, "reason": "unsupported_format"}


def has_incompatible_buff_unit(views: list[dict[str, Any]], format_name: str) -> bool:
    """检查宽框 OCR 中是否出现与目标 Buff 语义冲突的单位（如基础层数读出 % 或 ターン）。"""
    pattern = {
        "integer": r"\d\s*(?:%|ターン|ターノ|夕ーン|回合|回|次)",
        "turns": r"\d\s*%",
        "times": r"\d\s*(?:%|ターン|ターノ|夕ーン|回合)",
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
    """宽框粘连检测：单 token 高置信时提取状态名前的数字前缀（如 '12好印象' -> 12）。"""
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
    """融合宽框 Buff 数值，遇单位冲突拒收，遇粘连或分歧时调窄框（置信度 >=0.90）核验。"""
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


def box_iou(
    a: Optional[list[int] | tuple[int, ...]],
    b: Optional[list[int] | tuple[int, ...]],
) -> float:
    """计算两个 [x, y, w, h] 矩形的 IoU；输入无效或非正尺寸时返回 0.0。"""
    pa = coerce_box4(a, require_positive=True)
    pb = coerce_box4(b, require_positive=True)
    if pa is None or pb is None:
        return 0.0
    aw, ah = float(pa[2]), float(pa[3])
    bw, bh = float(pb[2]), float(pb[3])
    x0 = max(float(pa[0]), float(pb[0]))
    y0 = max(float(pa[1]), float(pb[1]))
    x1 = min(float(pa[0]) + aw, float(pb[0]) + bw)
    y1 = min(float(pa[1]) + ah, float(pb[1]) + bh)
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0.0 else 0.0


def box_overlap_ratio(left: list[int] | tuple[int, ...], right: list[int] | tuple[int, ...]) -> float:
    """计算两个 [x, y, w, h] 矩形的 IoU（兼容旧名）。"""
    return box_iou(left, right)


def resolve_pointer_candidates(
    candidates: Any,
    buff_hits: Any = (),
    *,
    ambiguity_margin: float = POINTER_AMBIGUITY_MARGIN,
    overlap_iou: float = POINTER_BUFF_OVERLAP_IOU,
) -> dict[str, Any]:
    """全量最高分 + 歧义差 + 槽 0 Buff 重叠仲裁，返回中文 state 与规范 canonical_state。"""
    empty: dict[str, Any] = {
        "state": None,
        "canonical_state": None,
        "box": None,
        "score": None,
        "id": None,
        "neutral": False,
        "ambiguous": False,
        "reason": "no_pointer_match",
        "definition": None,
    }
    valid: list[dict[str, Any]] = []
    for raw in candidates or ():
        if not isinstance(raw, Mapping):
            continue
        box = coerce_box4(raw.get("box"), require_positive=True)
        score = raw.get("score")
        if box is None or not _is_valid_number(score):
            continue
        entry = raw.get("definition") if isinstance(raw.get("definition"), Mapping) else {}
        cid = raw.get("id") or entry.get("id")
        raw_state = raw.get("state") if "state" in raw else entry.get("state")
        raw_canonical = raw.get("canonical_state") if "canonical_state" in raw else entry.get("canonical_state")
        canonical = normalize_pointer_state(raw_canonical) or normalize_pointer_state(raw_state)
        is_neutral = bool(
            raw.get("neutral", entry.get("neutral", False))
            or cid == "stance_neutral"
            or raw_state in ("neutral", "none", "通常")
        )
        default_def = (
            _POINTER_TEMPLATE_BY_ID.get(str(cid))
            if cid
            else (_POINTER_TEMPLATE_BY_ID["stance_neutral"] if is_neutral else _POINTER_TEMPLATE_BY_CANONICAL.get(canonical or ""))
        )
        definition = dict(entry) if entry else (dict(default_def) if default_def else None)
        if not is_neutral and canonical is None:
            continue
        resolved_id = str(cid or (definition["id"] if definition else canonical))
        threshold_val = raw.get("threshold", definition["threshold"] if definition and "threshold" in definition else 0.0)
        margin_val = raw.get(
            "ambiguity_margin",
            definition.get("ambiguity_margin", ambiguity_margin) if definition else ambiguity_margin,
        )
        if not _is_valid_number(threshold_val) or not _is_valid_number(margin_val):
            continue
        valid.append({
            "id": resolved_id,
            "state": None if is_neutral else CANONICAL_TO_POINTER_LABEL.get(canonical or ""),
            "canonical_state": None if is_neutral else canonical,
            "neutral": is_neutral,
            "box": list(box),
            "score": float(score),
            "threshold": float(threshold_val),
            "ambiguity_margin": float(margin_val),
            "definition": definition,
        })

    if not valid:
        return empty

    valid.sort(key=lambda item: -item["score"])
    qualified = [item for item in valid if item["score"] >= item["threshold"]]
    if not qualified:
        return empty

    best = qualified[0]
    best_key = best["id"]
    # 同框或全量候选中存在其他姿态得分接近最优值（含未达自身阈值但高于/贴近最优分的竞争项）-> 歧义拒判。
    for rival in valid:
        if rival["id"] == best_key:
            continue
        margin = max(best["ambiguity_margin"], rival["ambiguity_margin"], float(ambiguity_margin))
        if best["score"] - rival["score"] < margin - 1e-9:
            return {**empty, "ambiguous": True, "reason": "ambiguous_pointer_templates"}

    # 同模板在非重叠区域多次达阈值 -> 异常多图标拒判。
    for other in qualified[1:]:
        if other["id"] == best_key and box_iou(best["box"], other["box"]) < overlap_iou:
            return {**empty, "ambiguous": True, "reason": "multiple_pointer_icons"}

    # 槽 0 Buff 重叠仲裁：同槽 Buff IoU >= 0.45 且得分 >= stance_score - margin 时拒判指针。
    overlap_margin = max(best["ambiguity_margin"], float(ambiguity_margin))
    for buff in buff_hits or ():
        if isinstance(buff, Mapping):
            buff_box = coerce_box4(buff.get("box"), require_positive=True)
            buff_score = buff.get("score")
        else:
            buff_box = coerce_box4(getattr(buff, "box", None), require_positive=True)
            buff_score = getattr(buff, "score", None)
        if buff_box is None or not _is_valid_number(buff_score):
            continue
        if (
            box_iou(best["box"], buff_box) >= overlap_iou - 1e-9
            and float(buff_score) >= best["score"] - overlap_margin - 1e-9
        ):
            return {**empty, "ambiguous": True, "reason": "conflicts_with_buff_icon"}

    return {
        "state": best["state"],
        "canonical_state": best["canonical_state"],
        "box": best["box"],
        "score": best["score"],
        "id": best["id"],
        "neutral": best["neutral"],
        "ambiguous": False,
        "reason": None,
        "definition": best["definition"],
    }


def buff_absence_ambiguous(
    max_raw_score: Optional[float],
    threshold: float,
    *,
    absent_max_raw_score: float = BUFF_ABSENT_MAX_RAW_SCORE,
) -> bool:
    """目标 Buff 未达阈值时，若全侧栏最高原始分落入 [absent_max_raw_score, threshold) 灰区则返回 True；None 返 False。"""
    if max_raw_score is None:
        return False
    if not _is_valid_number(max_raw_score) or not _is_valid_number(threshold) or not _is_valid_number(absent_max_raw_score):
        return True
    low = float(absent_max_raw_score)
    high = float(threshold)
    if high <= low:
        return False
    return low <= float(max_raw_score) < high


def resolve_buff_template_groups(
    hits: list[dict[str, Any]],
    *,
    default_ambiguity_margin: float = BUFF_AMBIGUITY_MARGIN,
    value_reader: Optional[Callable[[list[int], dict[str, Any]], list[Any]]] = None,
    deduplicate_keys: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    """按位置聚类 Buff 模板命中，高分优先做 value_family 单位消歧与歧义边界裁决。"""
    groups: list[list[dict[str, Any]]] = []
    valid_hits = []
    for hit in hits:
        box = coerce_box4(hit.get("box"), require_positive=True)
        score = float(hit.get("score") or 0.0)
        if box is not None and math.isfinite(score):
            valid_hits.append({**hit, "box": list(box), "score": score})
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


def detect_sidebar_overflow_dots(image: Any) -> bool:
    """检测 720×1280 槽 7 下方 ⋮ 溢出三点标记（同像素白低饱和 + 纵横反差 + ±1..2px 抖动容错）。"""
    bv = _battle_vision()
    np = _numpy()
    if not bv._is_bgr_image(image) or image.shape[:2] != (bv.FRAME_HEIGHT, bv.FRAME_WIDTH):
        return False
    for dx in (0, -1, 1, -2, 2):
        cx = OVERFLOW_DOT_X + dx
        for dy_off in (0, -1, 1):
            dot_lumas: list[float] = []
            flank_ok_cnt = 0
            valid = True
            for dy_base in OVERFLOW_DOT_YS:
                dy = dy_base + dy_off
                patch = image[dy - 1 : dy + 2, cx - 1 : cx + 2, :3].astype(np.int16)
                mn = patch.min(axis=2)
                mx = patch.max(axis=2)
                # 同像素白且低饱和（兼容 0.72x 压暗，拒彩色舞台光拼凑）。
                same_px = (mn >= 170) & ((mx - mn) <= 45)
                if not same_px.any():
                    valid = False
                    break
                dot_luma = float(patch[same_px].mean())
                dot_lumas.append(dot_luma)
                left_flank = float(image[dy - 1 : dy + 2, cx - 4 : cx - 1, :3].mean(axis=2).min())
                right_flank = float(image[dy - 1 : dy + 2, cx + 2 : cx + 5, :3].mean(axis=2).min())
                if (dot_luma - left_flank) >= 30.0 and (dot_luma - right_flank) >= 30.0:
                    flank_ok_cnt += 1
            if not valid or flank_ok_cnt < 2:
                continue
            gap_lumas = [
                float(image[gy_base + dy_off : gy_base + dy_off + 2, cx - 1 : cx + 2, :3].mean())
                for gy_base in OVERFLOW_GAP_YS
            ]
            # 严求 3 个白点各自显著亮于上下相邻黑间隔 (>=30)，彻底封堵实心白带绕过。
            if all(
                (dot_lumas[i] - gap_lumas[i]) >= 30.0 and (dot_lumas[i] - gap_lumas[i + 1]) >= 30.0
                for i in range(3)
            ):
                return True
    return False


def _slot_looks_occupied(image: Any, roi: tuple[int, int, int, int]) -> bool:
    """纯 numpy 检测 Buff 槽位是否存在 56×56 环形边界图标徽标（兼容 cv2 is None，拒平滑彩光/单边剪影）。"""
    bv = _battle_vision()
    np = _numpy()
    crop = bv._crop_bgr(image, roi)
    if crop is None:
        return True
    arr = crop.astype(np.float32)
    h, w = arr.shape[:2]
    gray = arr.mean(axis=2)
    gx_arr = np.abs(np.diff(gray, axis=1))
    gy_arr = np.abs(np.diff(gray, axis=0))
    edge_energy = float(gx_arr.mean() + gy_arr.mean())
    luminance_std = float(gray.std())
    if edge_energy < 12.0 or luminance_std < 24.0:
        return False
    if h < 20 or w < 20:
        return True
    gmag = np.zeros((h, w), dtype=np.float32)
    gmag[:, 1:] += gx_arr
    gmag[1:, :] += gy_arr
    cy_f, cx_f = (h - 1) * 0.5, (w - 1) * 0.5
    yy, xx = np.ogrid[:h, :w]
    dist = np.hypot(xx - cx_f, yy - cy_f)
    span = float(min(h, w))
    ring = (dist >= span * 0.27) & (dist <= span * 0.49)
    if not ring.any() or float(gmag[ring].mean()) < 11.5:
        return False
    ang = np.arctan2(yy - cy_f, xx - cx_f)
    sec_g = []
    for k in range(4):
        a0 = -math.pi + k * (math.pi * 0.5)
        m = ring & (ang >= a0) & (ang < a0 + math.pi * 0.5)
        sec_g.append(float(gmag[m].mean()) if m.any() else 0.0)
    sec_g.sort()
    return sec_g[0] >= 5.5 and sec_g[1] >= 9.0


def detect_buff_sidebar_truncated(
    image: Any,
    matched_boxes: Any = (),
    *,
    ignored_boxes: Any = (),
) -> bool:
    """纯侧栏溢出判定（保守返 True）：溢出三点、slot 6/7 被占、匹配框逼近底部或扣除 ignored_boxes 后占槽 >= 6。"""
    bv = _battle_vision()
    if not bv._is_bgr_image(image) or image.shape[:2] != (
        bv.FRAME_HEIGHT,
        bv.FRAME_WIDTH,
    ):
        return True
    if detect_sidebar_overflow_dots(image):
        return True
    boxes = [b for b in (coerce_box4(box, require_positive=True) for box in (matched_boxes or ())) if b is not None]
    ignored = [b for b in (coerce_box4(box, require_positive=True) for box in (ignored_boxes or ())) if b is not None]
    safe_limit = BUFF_SLOT_COUNT - 2
    if len(boxes) >= safe_limit:
        return True
    if any(int(box[1]) + int(box[3]) >= BUFF_OVERFLOW_BOTTOM_Y for box in boxes):
        return True
    # 方案 C：不要求 slot 0..5 中非目标图标命中模板；仅防 slot 6/7 溢出及扣除指针等 ignored_boxes 后满 6 槽。
    occupied_slots: set[int] = set()
    for slot in range(BUFF_SLOT_COUNT):
        cy = round(BUFF_SLOT_BASE_Y + slot * BUFF_SLOT_PITCH_Y)
        slot_roi = (14, cy - 30, 60, 60)
        visual_hit = _slot_looks_occupied(image, slot_roi)
        box_hit = any(
            abs((float(box[1]) + float(box[3]) / 2.0) - cy) <= BUFF_SLOT_PITCH_Y / 2.0
            or box_overlap_ratio(box, slot_roi) >= 0.25
            for box in boxes
        )
        ignored_hit = any(
            abs((float(box[1]) + float(box[3]) / 2.0) - cy) <= BUFF_SLOT_PITCH_Y / 2.0
            or box_overlap_ratio(box, slot_roi) >= 0.25
            for box in ignored
        )
        if slot >= safe_limit:
            if box_hit or (visual_hit and not ignored_hit):
                return True
            continue
        if box_hit or (visual_hit and not ignored_hit):
            occupied_slots.add(slot)
    return len(occupied_slots) >= safe_limit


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


# 720×1280 基准：左下固定 `[+1]` 追加使用数徽标、右侧白底黑边数字及可操作 SKIP 门禁常量
ADDITIONAL_USES_BADGE_POS: tuple[int, int] = (16, 752)
ADDITIONAL_USES_BADGE_SIZE: int = 56
ADDITIONAL_USES_BADGE_INNER_OFFSET: tuple[int, int, int, int] = (10, 5, 26, 42)
ADDITIONAL_USES_BADGE_SEARCH_PAD: int = 2
ADDITIONAL_USES_BADGE_ABSENT_MAX: float = 0.91
ADDITIONAL_USES_BADGE_PRESENT_MIN: float = 0.95
ADDITIONAL_USES_DIGIT_ROI_OFFSET: tuple[int, int, int, int] = (36, 36, 48, 30)
ADDITIONAL_USES_DIGIT_NCC_MIN: float = 0.65
ADDITIONAL_USES_DIGIT_NCC_MARGIN: float = 0.12
ADDITIONAL_USES_BADGE_FLASH_ROI: tuple[int, int, int, int] = (12, 748, 86, 72)
ADDITIONAL_USES_FLASH_RATIO: float = 0.85

SKIP_WORD_SEARCH_ROI: tuple[int, int, int, int] = (624, 786, 78, 32)
SKIP_WORD_SHAPE: tuple[int, int] = (20, 58)
SKIP_WORD_NCC_MIN: float = 0.80
SKIP_CARD_WHITE_P75_MIN: float = 225.0
SKIP_CARD_WHITE_RATIO_MIN: float = 0.55

_ADDITIONAL_USES_BADGE_BGR_B64 = (
    "eNqll1tvG8cVx22ncG2SWlIkJVGybpZV1bYU20nqS4teglhxXvrUb9GHfoC85DvkoQmCoqnqCLpQS3K53F1SvqMw0iYVHEcybMdx"
    "bOtimhYvpnhZLndn5vTMLOUojOME6OKPg9nZmR/PzJw5M9y160cehzHCGAVKwbVcRMgBagO1gDWAmcK+HMV2PCD0/I0KEQY2A4sx"
    "k0KTvowGUAWoCG3tkFtTFaoJ1QFMgAbaH0SxW8CWt/Wl0E0h93X5u19XgN0GuvJC1NI/Jm+gpiZv/nPy5vmzy+fPrpx/69YnLa2g"
    "sPITrJ/Ewq2p3y9PvXnj47c///u576MezU1ko2M51MJYXh7Lx0YLsdFi7FBRHim4io3kZVeH8PVZfDg3P7A+O7oxf6QNlddPlhID"
    "tWS3iVK7LDVspUJ2KmhrnY4WdPROW+NlYYNNLYRllglZqlRVuuvaQBvt8dxIVT3Q0MIWSg/aXAFioCTH6HAMH1qbS0I10eqSo3ss"
    "1VtLhuqpyI4V3EBbUQ6ZyZ4mdyboaAGCKF2iukQMHzV85Ft1CHgHL2gebGOlwvVkl4uizAG475ZttZupIZYKMS3ItE7QAqD7wZBA"
    "l3ZYP+MKMP4Jhb/e01S5b7ZDKAY1PMCypURoshvUMEsFWaqTqUEkgxqElB80L5cqQbIT1E4n2V1ODG7GRnPRX+bmRivykK0OYEBi"
    "ZFMMbljltGQvqH0sGabpoJ0Omko3xTZqPyQkWNwH6h5IdcFcENTeXHRwOfrb3NK7QD8F+Bf2NWMjgkb5VoF1TlMj9kIH6MFm2lfW"
    "Ajm5b3N+sD7fA3oXaLvhqheSQTrTW1dP0y/+AuwajghgE+Ab7FuPHwQoI034tsZpWhdL++CKt6L/LJuU1owTG5lTueRgIeWvXd1X"
    "XtxdTXmysQmxag8B8mKvmS7NTPa5NLZNa2hd5KKfXvh5RXulfGlU9Eqgzao9WWNv+cr+guZ5FBvn9TQL8BSgKPbpN8KTIMAzYIRi"
    "snFHmuq14n6i8nh4EjssaI+g/EFePlyK+eFy2FR85fhQ49Kf8NNXmT+LBqUWzfDuoK0Jb/uJetBO9De1nq+njwsfylCQ1+d/V1aO"
    "VuN9zBiuyn216EhubuKe/AdBK7uxauleTuY04vpWV4arC+Obs4dX50fvLEy2fvqxeu2jc3ejby99MFJST5YWhq1YoGYMrcwcEz+H"
    "sVoR0RVuo5Xc0RU+hPpHUJgGsgFsC8y7kEtDdgaq0/DwvWLqjKN11ZPh+wuvCZrt0hpqRNCc5xGyOv8G0JsAOXzFGabgWI7I3M0t"
    "Pic4h/BfbLaVGKrE+taip7ZHKuJhMdxGW4ueIA1DRBEqZ0HVATwBmqIL8lcAMtisbBzclHseTP9K0NbcXbmZ8LkjFTQ+k2VlqJQ+"
    "fn/mF+szE7dmzonGq/DEuPHhH+9MnVqdPfJscXxN9leu+p9ooa9nT7cWHe7wKEr2t9FMtcdUPbbuwdy1rrzeitLizMbMGdM46FyQ"
    "SHqfmfE91kP3lIn//O0d0SCLaZyn2fjJ79EiNN1pZfxZtWtp/kSLVvr4q+jxx4q3eekVWNxbT3Tz+uyUffsiL9h4+pV4Irr/Ps4t"
    "42vaouG6WIq3FN9bvHjgtiICAL6E0vur8SPVK51mZg9cCVB1RNTf5jvUwXCtgL3uLlAbzUpF2NVeuBh4Ku9+pg3zXlt/5fMZ7WeX"
    "w1uJPc2k10mOCdplgH8DLAEsA3wO8AXAdbFPxWHurnIqYis+WPSzC1I9JpH4qzT6euN8L1MiDcXDLgWJFqzMR6qzrxXlNz+bPnFd"
    "/vW1md98Gj17ffqtz6bPoG88dHnuvdfKw5pIlZjG1SCJR0gcUV1UDTBN4lldw10csuN9Zry/pPRvJg88Vftyav+GMvCUZ8syYQ7l"
    "EfXApRGth+lhTOMUzyMt4KZrZkhMR3VsS0I4Fx4Zqf00IzV0v2V0Is1GxzjtoUtramGHn1CSOJt8tuG1DY9t7HcMj8OtW+Aihofp"
    "Pp7k9W6H+x8RNMKvP5Dlu14/ZusRlgmwjJ9lJJrpoBmfkOe5WEteLqMDjyE8O4jSTXi23GriKvD71GbLN3UQjBAmc0DPdXFg4Tml"
    "dwj5uNU6tl95PTO8LO03tVAthb7VLEYdfnnitLuz72Sjpwvy8YJ8TOjVgjxRkMfz8tFC7GhBdjVebGmiGDuaj4/l1fHVxLFHiTc4"
    "DU9TpIFJsuld/98DrF63iY0zR3AhNkRIF3fc3CovusK1qYw7i3fBTAgNm4JpAyFEZLC8OIMwATaFrB8T3ihNypqWYxFw+E63nKYD"
    "TYTxr3WcQYfnR7ZtCeXJut0SYSl6wYhNCRLLDat19yCAInyL2UxsM36zRTy37Acs/+reE0zLxhS9VW98e/dGICWE0ucX5p8ofIjo"
    "17YiNnFzOq4v5S3FbwtLd9S45W2L7Zt4x6fEdl7070AM4CeJtgp8K5FGrfLCmOET8p1eL3s4C4OfEcvik/Y/tTg5nA=="
)

_ADDITIONAL_USES_BADGE_MASK_B64 = (
    "eNotzLsNg0AURNFFDggJHVIKpbgCl/C0bsixAxIKQHIJzw1YAiE0lrzsZf2Z7Iw0E1qGhqkmHaCCAaZIauEIIyiCswkMuZk8XuVv"
    "U/YTN89P0X9gBfEs920VZXOHBRL8UQ5yCA3f/KoZXh25hgs8dhqKb30="
)

_SKIP_WORD_TPL_B64 = (
    "eNpl1M1vG0UYB+C/hBsSTey1d3fsjZuGIlQBh4pDL1TAjYIE4ksUIUWoSAjRhopwQEIEBAgkaElCvvDGjl0npmkahZQ0hEqNEEma"
    "Jo3j3Zmd75nddVwV3Au2lPc0l0cz8/7eGcYeFo18JCEVUnoiokwLSn2iKWfUV4L5IqxxSQhROFANn2HC/i8hGW4iRfZZrBC+jyiN"
    "JZeQ4wPKBH6AGT+4J4UiMWVbsYh1W/qYxXfmxn6cWd6DGsPrlcq1AxLotcpEeXVvZW66guTyTLFSni0uao94QVtGms2dzVp2MjVw"
    "ixGdzyTLNcK3B1NPXbrTKPfY7kEwedxKmyBrvT0vVdiWuLb2om2fGzxtOe/tNGDeeKLQjPzvDOfiXaaXujOuxFfS1pmzb7xqW0lX"
    "obZs6MvHrGEUXDuXzBWkX+pNjNGaa4EPNrWiVy0776sycKb+qW+P2c6bHm1LSAYyqTVFovK469YejKeNm2gFdL/zlyJCljOgIKKC"
    "2VXShOlPDGtVtSWlP5v29zsCB0TRGLo2yK+8nHp+jnsh4bPAyYf1Yk9uElOqL+TSNzpSUWTRSeXeH16CYZ1pWMqAUn+6dxoJKLVX"
    "PZ6YYrKcsPMciZtPG69vdEgY4eGXegyQ+/AnpDw681j2rd6EuxtJAWmjmrSLBF3p6/t06KsvnnHM6Z2oLTVp4tujg6fSj564sCfY"
    "6DH7PLA+gjQIWSBnjcwMxzPgkRNdRgI8+8N2k3VIH2OJmuuVV44kXS6msuDXz+3kt3WNmYCVo+Yk4yWnb2hkZLy6pLiAbempTX8L"
    "k/r+Qsb50uOFI878H+8+2f2LgliLqmMWtSp2ZVzKdZ2yKOg4bYS/Of1ahUR0vifxtcQP9zy4cRKAKfovoldNkMe8CjITAW49As0I"
    "7pihoJjL9v++sf5xzsyHZNqwZuu6YuaeW4jq8DcblAJYTGVdQQWPESe886J3B5xk7lQ6YX+2i2geGIW4riaMVP8yU1VgukzOpu2p"
    "Vj8Y5TjsSKU1CxuXzhw1zBdGtluRuqney/cp3R0C5vnVRgWYE1KPPm6OxOxQCaZiurGyvHQr0IGka6vzW2qfRpsr1//8G+3Mra1z"
    "vLW4cK92WDLkYyE4jXTIINdBa8mkEoI1BSZIhFBQSJSWh2EYR4IyziFu/RQthSSGmnsEMhyHQSs/LhHXXmdn2H/UzXSh"
)

ADDITIONAL_USES_DIGIT_GLYPHS: dict[int, tuple[str, ...]] = {
    0: (
        "......####......",
        "....#########...",
        "..############..",
        ".##############.",
        ".#####.....#####",
        "#####......#####",
        "####........####",
        "####........####",
        "####........####",
        "####........####",
        "####........####",
        "####........####",
        "####........####",
        "####........####",
        "####........####",
        "####........####",
        "#####......#####",
        ".####.....######",
        ".#####...######.",
        "..############..",
        "...##########...",
        "....#######.....",
    ),
    1: (
        ".........#......",
        "......####......",
        "....######......",
        "..########......",
        "..########......",
        "..###.####......",
        "..##..####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "......####......",
        "##############..",
        "################",
        "################",
        "################",
    ),
    2: (
        "....########....",
        "...##########...",
        "..############..",
        ".######...#####.",
        "#####......#####",
        "#####......#####",
        "####........####",
        "............####",
        "...........#####",
        "..........#####.",
        "..........####..",
        ".........####...",
        ".......######...",
        "......######....",
        ".....######.....",
        ".....#####......",
        "....#####.......",
        "...#####........",
        "..###########...",
        ".##############.",
        "###############.",
        "################",
    ),
    3: (
        ".#############..",
        ".#############..",
        ".#############..",
        ".############...",
        ".......#####....",
        "......#####.....",
        ".....#####......",
        "....######......",
        "....########....",
        "...##########...",
        "...############.",
        ".........######.",
        "..........######",
        "...........#####",
        "...........#####",
        "...........#####",
        "...........#####",
        "..........#####.",
        ".......########.",
        "..############..",
        ".###########....",
        "##########......",
    ),
    4: (
        "............#...",
        "............#...",
        "...........##...",
        "..........###...",
        "..........###...",
        ".........####...",
        "........#####...",
        ".......######...",
        ".......######...",
        "......#######...",
        ".....########...",
        ".....###..###...",
        "....####..###...",
        "...####...###...",
        "...###....###...",
        "..#####..#####..",
        ".###############",
        "###############.",
        "##############..",
        ".........####...",
        ".........####...",
        ".........####...",
    ),
    5: (
        "....###########.",
        "....###########.",
        "....###########.",
        "....###########.",
        "...####.........",
        "...####.........",
        "...####.........",
        "...########.....",
        "..###########...",
        "..############..",
        "........#######.",
        "..........######",
        "...........#####",
        "...........#####",
        "............####",
        "...........#####",
        "...........#####",
        "..........######",
        ".......########.",
        "..############..",
        ".###########....",
        "#########.......",
    ),
    6: (
        "........####....",
        ".......#####....",
        "......#####.....",
        "......####......",
        ".....#####......",
        "....#####.......",
        "....####........",
        "...#####........",
        "..##########....",
        "..###########...",
        ".#############..",
        "#####......####.",
        "####.......#####",
        "####........####",
        "####........####",
        "####........####",
        "####.......#####",
        "#####......#####",
        ".######..######.",
        ".#############..",
        "..###########...",
        "....########....",
    ),
    7: (
        "################",
        "################",
        ".###############",
        ".##############.",
        "..........#####.",
        "..........####..",
        ".........#####..",
        ".........####...",
        "........#####...",
        "........####....",
        ".......#####....",
        "......#####.....",
        "......####......",
        ".....#####......",
        ".....#####......",
        ".....####.......",
        "....####........",
        "....####........",
        "...####.........",
        "...####.........",
        "..#####.........",
        "..####..........",
    ),
    8: (
        "......####......",
        "...#########....",
        "..###########...",
        "..############..",
        ".#####....####..",
        ".####......####.",
        ".####......####.",
        ".####......####.",
        ".####.....####..",
        "..#####..#####..",
        "...##########...",
        "..############..",
        ".#####....#####.",
        "#####......####.",
        "####.......#####",
        "####.......#####",
        "####.......#####",
        "#####......#####",
        ".######..######.",
        ".#############..",
        "..############..",
        "....########....",
    ),
    9: (
        "......####......",
        "...#########....",
        "..############..",
        ".##############.",
        ".#####....#####.",
        "#####......#####",
        "####........####",
        "####........####",
        "####........####",
        "####.......#####",
        "#####......#####",
        ".##############.",
        "..############..",
        "...###########..",
        ".....########...",
        "........####....",
        ".......#####....",
        "......#####.....",
        "......####......",
        ".....#####......",
        "....#####.......",
        "....#####.......",
    ),
}


@lru_cache(maxsize=1)
def _remaining_action_assets() -> tuple[Any, Any, Any, Any, Any]:
    np = _numpy()
    _, _, cw, ch = ADDITIONAL_USES_BADGE_INNER_OFFSET
    badge_bgr = np.frombuffer(
        zlib.decompress(base64.b64decode(_ADDITIONAL_USES_BADGE_BGR_B64)),
        dtype=np.uint8,
    ).reshape(ch, cw, 3).copy()
    mask_bits = np.unpackbits(
        np.frombuffer(zlib.decompress(base64.b64decode(_ADDITIONAL_USES_BADGE_MASK_B64)), dtype=np.uint8)
    )[: ch * cw].reshape(ch, cw)
    badge_mask_u8 = np.ascontiguousarray(np.repeat(mask_bits[:, :, None] * np.uint8(255), 3, axis=2))
    skip_tpl = np.frombuffer(
        zlib.decompress(base64.b64decode(_SKIP_WORD_TPL_B64)),
        dtype=np.uint8,
    ).reshape(SKIP_WORD_SHAPE).copy()

    rows_mat = []
    for d in range(10):
        mat = np.array([[1.0 if ch_ == "#" else 0.0 for ch_ in row] for row in ADDITIONAL_USES_DIGIT_GLYPHS[d]], dtype=np.float32)
        mat -= float(mat.mean())
        norm = float(np.linalg.norm(mat))
        rows_mat.append((mat / norm if norm > 1e-6 else mat).ravel())
    glyph_mat = np.ascontiguousarray(np.stack(rows_mat, axis=0), dtype=np.float32)
    dilate_k5 = np.ones((5, 5), dtype=np.uint8)
    return badge_bgr, badge_mask_u8, skip_tpl, glyph_mat, dilate_k5


def _parse_ocr_reader_additional_uses(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= 99 else None
    if isinstance(raw, str):
        parsed = parse_buff_value_tokens([{"text": raw, "confidence": 1.0}], "integer")
        val = parsed["value"]
        return int(val) if val is not None and 0 <= int(val) <= 99 else None
    if isinstance(raw, tuple) and raw and isinstance(raw[0], str):
        conf = float(raw[1]) if len(raw) >= 2 and _is_valid_number(raw[1]) else 1.0
        parsed = parse_buff_value_tokens([{"text": raw[0], "confidence": conf}], "integer")
        val = parsed["value"]
        return int(val) if val is not None and 0 <= int(val) <= 99 else None
    parsed = parse_buff_value_tokens(raw, "integer")
    if has_incompatible_buff_unit([parsed], "integer"):
        return None
    val = parsed["value"]
    return int(val) if val is not None and 0 <= int(val) <= 99 else None


def read_additional_card_uses_digit(
    image: Any,
    box: list[int] | tuple[int, ...] = (*ADDITIONAL_USES_BADGE_POS, ADDITIONAL_USES_BADGE_SIZE, ADDITIONAL_USES_BADGE_SIZE),
    *,
    ocr_reader: Optional[Callable[[Any, list[int]], Any]] = None,
) -> Optional[int]:
    """读取左下 `[+1]` 徽标右下白底黑边整数（0..99），纯 cv2 连通域字模优先，必要时回退 ocr_reader。"""
    bv = _battle_vision()
    if cv2 is None or not bv._is_bgr_image(image) or image.shape[:2] != (bv.FRAME_HEIGHT, bv.FRAME_WIDTH):
        return None
    coords = coerce_coords(box, min_len=2)
    if coords is None:
        return None
    if len(coords) == 4 and (coords[2] <= 0 or coords[3] <= 0):
        return None
    np = _numpy()
    bx, by = coords[0], coords[1]
    ox, oy, ow, oh = ADDITIONAL_USES_DIGIT_ROI_OFFSET
    digit_roi = compute_offset_roi([bx, by, ADDITIONAL_USES_BADGE_SIZE, ADDITIONAL_USES_BADGE_SIZE], (ox, oy, ow, oh))
    if digit_roi is None or digit_roi[2] < 24 or digit_roi[3] < 24:
        return None

    patch = bv._crop_bgr(image, digit_roi)
    if patch is not None:
        _, _, _, glyph_mat, dilate_k5 = _remaining_action_assets()
        b = patch[:, :, 0].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        r = patch[:, :, 2].astype(np.int16)
        mn = np.minimum(np.minimum(b, g), r)
        mx = np.maximum(np.maximum(b, g), r)
        white = ((mn >= 205) & ((mx - mn) <= 40)).astype(np.uint8)
        dark = (mx <= 125).astype(np.uint8)
        n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(white, connectivity=8)

        comps: list[tuple[int, int, int, int, Any]] = []
        for idx in range(1, int(n_labels)):
            cx, cy, cw, ch, area = (int(stats[idx, k]) for k in range(5))
            # 数字基线严格锁在 by+37..by+63（相对 digit_roi y0=by+36 为 cy∈[1,6]、cy+ch∈[22,27]），排斥左侧白卡框。
            if not (18 <= ch <= 25 and 6 <= cw <= 21 and area >= 45):
                continue
            if not (1 <= cy <= 6 and 22 <= cy + ch <= 27):
                continue
            comp = (labels == idx).astype(np.uint8)
            ring = cv2.dilate(comp, dilate_k5) - comp
            ring_px = int(ring.sum())
            if ring_px <= 0:
                continue
            if float((ring & dark).sum()) / float(ring_px) < 0.22:
                continue
            comps.append((cx, cy, cw, ch, comp[cy : cy + ch, cx : cx + cw]))

        if comps:
            comps.sort(key=lambda item: item[0])
            first_idx = next((i for i, item in enumerate(comps) if 0 <= item[0] <= 8), None)
            if first_idx is not None:
                kept = [comps[first_idx]]
                for nxt in comps[first_idx + 1 :]:
                    prev = kept[-1]
                    gap = nxt[0] - (prev[0] + prev[2])
                    if 0 <= gap <= 8 and abs(nxt[1] - prev[1]) <= 3:
                        kept.append(nxt)
                    else:
                        break
                if len(kept) <= 2:
                    digits: list[int] = []
                    for _cx, _cy, _cw, _ch, sub in kept:
                        g16 = cv2.resize(sub.astype(np.float32), (16, 22), interpolation=cv2.INTER_AREA).ravel()
                        g16 -= float(g16.mean())
                        gn = float(np.linalg.norm(g16))
                        if gn <= 1e-6:
                            digits = []
                            break
                        scores = glyph_mat @ (g16 / gn)
                        top_idx = int(np.argmax(scores))
                        top1 = float(scores[top_idx])
                        scores_copy = scores.copy()
                        scores_copy[top_idx] = -2.0
                        top2 = float(scores_copy.max())
                        if top1 < ADDITIONAL_USES_DIGIT_NCC_MIN or (top1 - top2) < ADDITIONAL_USES_DIGIT_NCC_MARGIN:
                            digits = []
                            break
                        digits.append(top_idx)
                    if digits:
                        val = 0
                        for d in digits:
                            val = val * 10 + d
                        return val

    if callable(ocr_reader):
        try:
            return _parse_ocr_reader_additional_uses(ocr_reader(image, digit_roi))
        except Exception:  # pylint: disable=broad-except
            return None
    return None


def detect_additional_card_uses_badge(
    image: Any,
    *,
    ocr_reader: Optional[Callable[[Any, list[int]], Any]] = None,
) -> dict[str, Any]:
    """检测左下固定 `[+1]` 徽标三态（present / absent / ambiguous）及精确数值。"""
    empty: dict[str, Any] = {"state": "ambiguous", "score": 0.0, "box": None, "value": None}
    bv = _battle_vision()
    if cv2 is None or not bv._is_bgr_image(image) or image.shape[:2] != (bv.FRAME_HEIGHT, bv.FRAME_WIDTH):
        return empty
    badge_bgr, badge_mask_u8, _, _, _ = _remaining_action_assets()
    bx0, by0 = ADDITIONAL_USES_BADGE_POS
    ox, oy, cw, ch = ADDITIONAL_USES_BADGE_INNER_OFFSET
    pad = ADDITIONAL_USES_BADGE_SEARCH_PAD
    sx0, sy0 = bx0 + ox - pad, by0 + oy - pad
    search = bv._crop_bgr(image, (sx0, sy0, cw + pad * 2, ch + pad * 2))
    if search is None:
        return empty
    res = cv2.matchTemplate(search, badge_bgr, cv2.TM_SQDIFF_NORMED, mask=badge_mask_u8)
    min_val, _, min_loc, _ = cv2.minMaxLoc(res)
    if not math.isfinite(float(min_val)):
        return empty
    sim = float(1.0 - min_val)
    bx = sx0 + int(min_loc[0]) - ox
    by = sy0 + int(min_loc[1]) - oy
    box = [bx, by, ADDITIONAL_USES_BADGE_SIZE, ADDITIONAL_USES_BADGE_SIZE]
    if sim < ADDITIONAL_USES_BADGE_ABSENT_MAX:
        return {"state": "absent", "score": sim, "box": None, "value": 0}
    if sim < ADDITIONAL_USES_BADGE_PRESENT_MIN:
        return {"state": "ambiguous", "score": sim, "box": box, "value": None}
    val = read_additional_card_uses_digit(image, box, ocr_reader=ocr_reader)
    return {"state": "present", "score": sim, "box": box, "value": val}


def _is_playable_skip_card_bright(image: Any) -> bool:
    bv = _battle_vision()
    np = _numpy()
    _, _, skip_tpl, _, _ = _remaining_action_assets()
    roi = bv._crop_bgr(image, SKIP_WORD_SEARCH_ROI)
    if roi is None:
        return False
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    res = cv2.matchTemplate(gray, skip_tpl, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    if not math.isfinite(float(max_val)) or float(max_val) < SKIP_WORD_NCC_MIN:
        return False
    lx, ly = int(max_loc[0]), int(max_loc[1])
    sh, sw = SKIP_WORD_SHAPE
    card = roi[ly : ly + sh, lx : lx + sw, :3]
    min_ch = card.min(axis=2)
    return (
        float(np.percentile(min_ch, 75)) >= SKIP_CARD_WHITE_P75_MIN
        and float((min_ch >= 220).mean()) >= SKIP_CARD_WHITE_RATIO_MIN
    )


def _is_remaining_uses_frame_flashing(image: Any) -> bool:
    bv = _battle_vision()
    np = _numpy()
    badge_zone = bv._crop_bgr(image, ADDITIONAL_USES_BADGE_FLASH_ROI)
    if badge_zone is None:
        return True
    bz = badge_zone.astype(np.int16)
    bz_min = bz.min(axis=2)
    bz_max = bz.max(axis=2)
    if float(((bz_min >= 230) & ((bz_max - bz_min) <= bv.HAND_BAND_FLASH_MAX_SAT)).mean()) >= bv.HAND_BAND_FLASH_RATIO:
        return True
    return bool(bv.is_hand_band_flashing(image))


def _is_card_detail_preview_open(image: Any) -> bool:
    return _battle_vision().panel_title_roi(image) is not None


def detect_remaining_card_uses(
    image: Any,
    *,
    ocr_reader: Optional[Callable[[Any, list[int]], Any]] = None,
    extra_uses_hint: Optional[int] = None,
) -> Optional[int]:
    """检测当前回合总剩余行动次数（普通回合 1、+1 追加为 2、+2 为 3）；白闪/变暗/非战斗/预览/不确定帧 Fail-Safe 返回 None。"""
    bv = _battle_vision()
    if cv2 is None or not bv._is_bgr_image(image) or image.shape[:2] != (bv.FRAME_HEIGHT, bv.FRAME_WIDTH):
        return None
    if _is_remaining_uses_frame_flashing(image):
        return None
    # 选中卡详情弹出时左下 `[+1]` 会被改写为出牌后预览值，必须拒判。
    if _is_card_detail_preview_open(image):
        return None
    if not _is_playable_skip_card_bright(image):
        return None

    badge = detect_additional_card_uses_badge(image, ocr_reader=ocr_reader)
    state = badge["state"]
    if state == "absent":
        return 1
    if state != "present":
        return None

    val = badge["value"]
    if _is_valid_int(val):
        return (1 + int(val)) if val >= 1 else None
    if _is_valid_int(extra_uses_hint) and extra_uses_hint >= 1:
        return 1 + int(extra_uses_hint)
    return None
