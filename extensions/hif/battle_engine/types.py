"""HIF 战斗感知数据结构（零 maa 导入）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

BoxXYWH = tuple[int, int, int, int]


def _normalize_box(box: Any) -> BoxXYWH:
    return (int(box[0]), int(box[1]), int(box[2]), int(box[3]))


@dataclass(frozen=True)
class HandCardState:
    slot: int
    box: BoxXYWH
    card_id: Optional[int] = None
    key: Optional[str] = None
    conf: float = 0.0
    yolo_label: Optional[str] = None
    upgraded: Optional[bool] = None
    customized: Optional[bool] = None
    custom_count: Optional[int] = None
    temp_support: Optional[bool] = None
    extra_play_icon: Optional[bool] = None
    identity_source: str = "unknown"
    identity_score: float = 0.0
    clipped: bool = False
    raw_text: str = ""
    rescued_from_useless: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "slot", int(self.slot))
        object.__setattr__(self, "box", _normalize_box(self.box))
        object.__setattr__(self, "conf", float(self.conf))
        object.__setattr__(self, "identity_score", float(self.identity_score))
        object.__setattr__(self, "clipped", bool(self.clipped))
        object.__setattr__(self, "rescued_from_useless", bool(self.rescued_from_useless))

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "box": list(self.box),
            "card_id": self.card_id,
            "key": self.key,
            "conf": round(self.conf, 4),
            "yolo_label": self.yolo_label,
            "upgraded": self.upgraded,
            "customized": self.customized,
            "custom_count": self.custom_count,
            "temp_support": self.temp_support,
            "extra_play_icon": self.extra_play_icon,
            "identity_source": self.identity_source,
            "identity_score": round(self.identity_score, 4),
            "clipped": self.clipped,
            "raw_text": self.raw_text,
            "rescued_from_useless": self.rescued_from_useless,
        }


@dataclass(frozen=True)
class HudState:
    remaining_turns: Optional[int] = None
    extra_turns: Optional[int] = None
    stamina_ratio: Optional[float] = None
    buffs: dict[str, int] = field(default_factory=dict)
    buff_overflow: bool = False
    pointer_state: Optional[str] = None
    ring_final_attr: Optional[str] = None
    remaining_types: tuple[int, ...] = ()
    drink_slots: tuple[dict[str, Any], ...] = ()
    buff_boxes: dict[str, BoxXYWH] = field(default_factory=dict)
    buff_scores: dict[str, float] = field(default_factory=dict)
    additional_card_uses_detected: bool = False
    pointer_neutral: bool = False
    pointer_box: Optional[BoxXYWH] = None
    attribute: Optional[str] = None
    remaining_card_uses: Optional[int] = None
    hand_card_count: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "remaining_turns": self.remaining_turns,
            "extra_turns": self.extra_turns,
            "stamina_ratio": round(self.stamina_ratio, 4) if self.stamina_ratio is not None else None,
            "buffs": dict(self.buffs),
            "buff_overflow": self.buff_overflow,
            "pointer_state": self.pointer_state,
            "ring_final_attr": self.ring_final_attr,
            "remaining_types": list(self.remaining_types),
            "drink_slots": [dict(item) for item in self.drink_slots],
            "buff_boxes": {k: list(v) for k, v in self.buff_boxes.items()},
            "buff_scores": {k: round(v, 4) for k, v in self.buff_scores.items()},
            "additional_card_uses_detected": self.additional_card_uses_detected,
            "pointer_neutral": self.pointer_neutral,
            "pointer_box": list(self.pointer_box) if self.pointer_box is not None else None,
            "attribute": self.attribute,
            "remaining_card_uses": self.remaining_card_uses,
            "hand_card_count": self.hand_card_count,
        }


@dataclass(frozen=True)
class FastFrameMetrics:
    skip_visible: bool = False
    stage_mad: float = 0.0
    bar_mad: float = 0.0
    bar_iou: float = 0.0
    bar_mask_px: int = 0
    flashing: bool = False
    move_cards_open: bool = False
    battle_end_visible: bool = False
    drink_detail_open: bool = False
    card_detail_open: bool = False
    low_mask: bool = False
    skip_score: float = 0.0
    move_cards_score: float = 0.0
    battle_end_score: float = 0.0
    has_prev_frame: bool = False
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "skip_visible": self.skip_visible,
            "stage_mad": round(self.stage_mad, 3),
            "bar_mad": round(self.bar_mad, 3),
            "bar_iou": round(self.bar_iou, 4),
            "bar_mask_px": self.bar_mask_px,
            "flashing": self.flashing,
            "move_cards_open": self.move_cards_open,
            "battle_end_visible": self.battle_end_visible,
            "drink_detail_open": self.drink_detail_open,
            "card_detail_open": self.card_detail_open,
            "low_mask": self.low_mask,
            "skip_score": round(self.skip_score, 4),
            "move_cards_score": round(self.move_cards_score, 4),
            "battle_end_score": round(self.battle_end_score, 4),
            "has_prev_frame": self.has_prev_frame,
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


@dataclass(frozen=True)
class BattleFrameState:
    timestamp: float = 0.0
    fast: FastFrameMetrics = field(default_factory=FastFrameMetrics)
    cards: tuple[HandCardState, ...] = ()
    hud: HudState = field(default_factory=HudState)
    raw_detections: tuple[dict[str, Any], ...] = ()
    flight_boxes: tuple[BoxXYWH, ...] = ()
    useless_boxes: tuple[BoxXYWH, ...] = ()
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": round(self.timestamp, 4),
            "fast": self.fast.to_dict(),
            "cards": [card.to_dict() for card in self.cards],
            "hud": self.hud.to_dict(),
            "flight_boxes": [list(b) for b in self.flight_boxes],
            "useless_boxes": [list(b) for b in self.useless_boxes],
            "elapsed_ms": round(self.elapsed_ms, 3),
        }
