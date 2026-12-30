"""HIF 出牌决策 mixin（纯逻辑，不依赖 maa，可单独测试）。"""
from __future__ import annotations

import os
import re
import json
import math
import pathlib
import unicodedata
from typing import TYPE_CHECKING, Any, Optional, Sequence
from collections import Counter
from collections.abc import Mapping

from utils import logger

if TYPE_CHECKING:
    from maa.context import Context

from extensions.hif import hud_vision
from extensions.hif.recovery import state as _hif_recovery
from extensions.hif.followups import Followups, validate_sequences

from . import common
from .common import HifConfigError


def _log_debug(message: str) -> None:
    log_fn = getattr(logger, "debug", None)
    if not callable(log_fn):
        return
    if type(logger).__module__.startswith("loguru") and not hasattr(log_fn, "mock_calls"):
        logger.opt(depth=1).debug(message)
    else:
        log_fn(message)


class BattleDecisionMixin:
    """HIF 出牌决策：按职业计算优先级、条件规则、使用限制与组合衔接（零 maa 依赖）。"""

    PROFESSION_NODE = "ProduceHIF__ProduceHIFProfessionFlag"
    PROFESSION_BY_MAX_HIT = {
        1: "好调", 2: "集中", 3: "好印象", 4: "元気", 5: "全力", 6: "強気",
    }
    DEFAULT_PROFESSION = "集中"
    _hud_snapshot = None
    _hud_required_metrics = None
    card_hud_rules = None
    _card_played_counts = None
    _sequence_conditions = None
    _sequence_custom_filters = None
    _sequence_pull_sources = None
    _sequence_ids = None
    _card_id_to_key = None
    _card_key_to_id = None
    _drink_id_to_name = None
    _planned_custom_opts = None
    _card_semantics = None
    _last_identified_hand = None
    _last_identified_hand_turn = None
    _last_hand_card_count = None
    _last_full_hand_keys = None
    _last_full_hand_has_unknown = False
    _last_full_hand_turn = None
    _active_full_hand_keys = None
    _active_full_hand_has_unknown = None
    _pull_source_absent = None
    _reverse_retrieve_attempted = None
    _pull_source_locked_card = None
    _make_hand_room_turn_used = None
    _last_decided_card = None
    _ring_remaining_types = None
    _hud_is_final_attr_turn = None
    _hud_turns_until_last_main_attr = None
    _hud_remaining_card_uses = None
    _remaining_card_uses = None
    _followup_skip_epoch = None
    _followup_last_epoch = None
    early_deck_compression = None
    prefer_customized = True
    _double_effect_pending_count = 0
    _hif_card_rarities = None
    _hif_customizable_limits = None
    _HIF_CATALOG_RARITIES_CACHE: Optional[dict[str, str]] = None
    _HIF_CUSTOM_LIMITS_CACHE: Optional[dict[str, int]] = None
    _HIF_DRINK_ID_MAP_CACHE: Optional[dict[int, str]] = None
    _HIF_CARD_SEMANTICS_CACHE = None
    _CARD_SEMANTICS_LOAD_FAILED = object()
    _DEFAULT_METRIC_LABELS = {
        "remaining_turns": "剩余回合",
        "remaining_card_uses": "技能卡使用次数",
        "hand_card_count": "手牌张数",
        "additional_card_uses": "技能卡使用数追加",
        "double_card_effect": "技能卡追加发动",
        "turns_until_last_main_attr": "距末次主属性回合",
        "is_final_attr_turn": "是否与末回合同属性",
        "stamina": "当前体力",
        "stamina_max": "体力上限",
        "stamina_pct": "体力百分比",
        "genki": "元气",
        "full_power": "全力值",
        "attribute": "当前回合属性",
        "extra_turn": "剩余追加回合",
        "multiplier_pct": "当前得分倍率",
        "pointer_state": "指针状态",
        "buff:good_condition": "左侧状态·好调",
        "buff:great_condition": "左侧状态·绝好调",
        "buff:concentration": "左侧状态·集中",
        "buff:good_impression": "左侧状态·好印象",
        "buff:enthusiasm": "左侧状态·干劲",
        "buff:enthusiastic": "左侧状态·热意",
    }
    CUSTOM_RARITY_LIMITS = {"R": 3, "SR": 2, "SSR": 1}
    VALID_CUSTOM_FILTERS = frozenset({"any", "customized", "uncustomized"})
    VALID_COMPRESSION_SCOPES = frozenset({"unconfigured_only", "include_configured"})
    DEFAULT_COMPRESSION_MIN_REMAINING_TURNS = 4
    COMPRESSION_MIN_TURNS_RANGE = (2, 12)
    EXTENDED_NUMERIC_HUD_METRICS = frozenset({
        "additional_card_uses",
        "remaining_card_uses",
        "double_card_effect",
        "turns_until_last_main_attr",
        "hand_card_count",
    })
    EXTENDED_BOOL_HUD_METRICS = frozenset({"is_final_attr_turn"})
    EXTENDED_HUD_METRICS = EXTENDED_NUMERIC_HUD_METRICS | EXTENDED_BOOL_HUD_METRICS
    BOOL_HUD_OPS = frozenset({"==", "!="})
    COMPRESS_MIN_REMAINING_TURNS = 4
    COMPRESS_MAX_GAP = 3.0
    REMOVES_LIMIT_OPTION_ID = 37
    GRANTS_EXTRA_PLAY_OPTION_ID = 38
    HAZARD_CUSTOM_OPTION_IDS = frozenset({37, 42, 43, 89, 93, 94})
    _U4_WIPE_CARD_IDS = frozenset({153, 619, 787})
    PULL_SOURCE_LOCK_TIMEOUT = 15.0
    _DRINK_FIXED_STAMINA_COSTS = {22: 2}
    _RESOURCE_COST_TOKENS = (
        (re.compile(r"\bgoodConditionTurns-=(\d+)"), "buff:good_condition"),
        (re.compile(r"\bconcentration-=(\d+)"), "buff:concentration"),
        (re.compile(r"\bgoodImpressionTurns-=(\d+)"), "buff:good_impression"),
        (re.compile(r"\bmotivation-=(\d+)"), "buff:enthusiasm"),
        (re.compile(r"\bfullPowerCharge-=(\d+)"), "full_power"),
        (re.compile(r"\bperfectConditionTurns-=(\d+)"), "buff:great_condition"),
    )
    _RESOURCE_COST_REDUCTION_OPTIONS = {
        31: ("buff:good_condition", 1),
        32: ("buff:concentration", 1),
        33: ("buff:good_impression", 1),
        34: ("buff:enthusiasm", 1),
        35: ("full_power", 1),
        104: ("buff:great_condition", 1),
    }
    _DIRECT_STAMINA_REDUCTION_OPTION_ID = 30
    _BASE_COST_REDUCTION_OPTION_ID = 29
    _HAND_ADD_IMMEDIATE_RE = re.compile(
        r"\b(?:drawCard|exchangeHand|add(?:Random)?[A-Za-z0-9_]*ToHand|move[A-Za-z0-9_]*ToHand)\b"
    )
    _ADD_RANDOM_TO_HAND_RE = re.compile(r"\baddRandom[A-Za-z0-9_]*ToHand\b")
    _DRAW_CARD_COUNT_RE = re.compile(r"\bdrawCard(?:\((\d+)\)|\b)")
    _ADD_OR_MOVE_HAND_RE = re.compile(r"\b(?:add(?:Random)?[A-Za-z0-9_]*ToHand|move[A-Za-z0-9_]*ToHand)\b")
    _MODAL_IMMEDIATE_RE = re.compile(
        r"\b(?:useSelectedFree|useRandomFree|useAllFree|useSelected|holdSelected(?:Upto)?|moveSelected(?:ToTopOfDeck|[A-Za-z0-9_]*)?)\b"
    )
    _EXCHANGE_HAND_RE = re.compile(r"\bexchangeHand\b")
    _HEAVY_DEBUFF_RE = re.compile(r"\b(?:doubleCostTurns\+=|nullifyGenkiTurns\+=|no(?:Active|Mental)Turns)\b")
    _ADDS_SLEEPY_RE = re.compile(r"\baddCardTo(?:TopOf)?Deck\(\s*23\s*\)")
    _HIGH_MULT_OR_BURST_RE = re.compile(
        r"(?:goodConditionTurnsMultiplier|concentrationMultiplier)=([0-9.]+)|(?:concentration|motivation)\*=([0-9.]+)"
    )
    _TIMED_NESTED_BURST_RE = re.compile(
        r"\bat:(?:turn|endOfTurn|afterCardUsed\b)[^{]*\{.*?"
        r"(?:score\+=[^;}]*\*|goodImpressionTurns\*=|concentrationMultiplier=|goodConditionTurnsMultiplier=)"
        r".*?(?:limit|ttl):[1-5]\b"
    )
    _BUFF_ACTION_RE = re.compile(
        r"\b(?:goodConditionTurns|perfectConditionTurns|concentration|goodImpressionTurns"
        r"|motivation|fullPowerCharge|enthusiasm|genki|fixedGenki|fixedStamina"
        r"|halfCostTurns|nullifyCostCards|costReduction|prideTurns|enthusiasmExtensionTurns)\+="
        r"|\b(?:goodConditionTurns|perfectConditionTurns|concentration|goodImpressionTurns"
        r"|motivation|fullPowerCharge)\*="
        r"|\bset[A-Za-z]+Buff\(|\bsetEnthusiasm[A-Za-z]*\(|\benthusiasmMultiplier="
        r"|\bg\.(?:score|goodImpressionTurns)\+=|\b(?:upgradeHand|drawCard)\b"
    )
    _SCORE_ACTION_RE = re.compile(r"(?<!g\.)\bscore\+=")
    _HOLD_SELECTED_RE = re.compile(r"\bholdSelected(?:Upto)?\b")
    _SET_STANCE_LOCAL_RE = re.compile(r"\bsetStance\(([A-Za-z0-9_]+)\)")
    _STANCE_LOCAL_MAP = {
        "strength": "strong",
        "strength2": "strong",
        "preservation": "preservation",
        "preservation2": "preservation",
        "fullPower": "full_power",
        "fullPower2": "full_power",
        "leisure": "leisure",
    }
    _CARD_TYPE_ZH = {"active": "行动卡", "mental": "精神卡", "trouble": "烦恼卡"}
    _U_REASON_ZH = {
        "trouble": "避开烦恼卡",
        "wipe": "避开消耗全部资源的终结卡",
        "heavy_debuff": "避开重负面副作用卡",
        "adds_trouble": "避开塞入烦恼卡",
        "res_cost": "避开消耗核心资源的卡（如需优先请加入卡表）",
        "strong_disruptor_fp_stance": "全力爆发期间避开切换指针卡",
        "strong_disruptor_double": "避开追加发动联动卡（如需优先请加入卡表）",
        "strong_disruptor_extra_turn": "避开追加回合关键卡（如需优先请加入卡表）",
        "strong_disruptor_exchange": "避开换手牌卡",
        "strong_disruptor_modal": "避开触发选卡或保留弹窗的卡",
        "genki_halve": "非末回合最后一动避开减半元气终结卡",
        "stance": "避开打乱指针状态的卡",
        "adds_random": "避开向手牌随机加卡",
        "timing_sensitive": "避开时机敏感卡",
    }
    _AT_BLOCK_HEADER_RE = re.compile(r"(?:@[A-Za-z0-9_]+\s+)?at:[^{]+\{")
    _STRICT_TIER_RANK = {
        "safe_free": 0,
        "safe_normal": 1,
        "none": 2,
        "timing_sensitive": 3,
        "risky": 4,
    }
    _RARITY_ORDER = {"L": 0, "LR": 0, "SSR": 0, "SR": 1, "R": 2, "N": 3}
    _COMPRESSION_TIER_RANK = {
        "safe_free": 0,
        "safe_normal": 0,
        "none": 1,
        "timing_sensitive": 2,
        "risky": 3,
    }

    @classmethod
    def _load_catalog_rarities_cached(cls) -> dict[str, str]:
        if cls._HIF_CATALOG_RARITIES_CACHE is not None:
            return cls._HIF_CATALOG_RARITIES_CACHE
        path = pathlib.Path(common.EXT_DIR) / "catalog" / "hif_target_card_catalog.json"
        try:
            cards = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            cls._HIF_CATALOG_RARITIES_CACHE = {}
            return cls._HIF_CATALOG_RARITIES_CACHE
        rarities: dict[str, str] = {}
        if isinstance(cards, list):
            for card in cards:
                if not isinstance(card, dict):
                    continue
                base = cls._hif_card_name(card.get("name", ""))
                rarity = card.get("rarity")
                if base and isinstance(rarity, str) and rarity:
                    rarities[base] = rarity
        cls._HIF_CATALOG_RARITIES_CACHE = rarities
        return rarities

    @classmethod
    def _load_customization_limits_cached(cls) -> dict[str, int]:
        if cls._HIF_CUSTOM_LIMITS_CACHE is not None:
            return cls._HIF_CUSTOM_LIMITS_CACHE
        path = pathlib.Path(common.EXT_DIR) / "catalog" / "hif_customization_catalog.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            cls._HIF_CUSTOM_LIMITS_CACHE = {}
            return cls._HIF_CUSTOM_LIMITS_CACHE
        cards = data.get("cards") if isinstance(data, dict) else None
        limits: dict[str, int] = {}
        if isinstance(cards, list):
            for card in cards:
                if not isinstance(card, dict):
                    continue
                base = cls._hif_card_name(card.get("name", ""))
                if not base:
                    continue
                explicit = card.get("customizationLimit")
                if isinstance(explicit, int) and not isinstance(explicit, bool) and explicit > 0:
                    limit = explicit
                elif card.get("sourceType") == "pIdol" or card.get("rarity") == "SSR":
                    limit = 1
                else:
                    limit = cls.CUSTOM_RARITY_LIMITS.get(str(card.get("rarity") or ""), 1)
                limits[base] = limit
        cls._HIF_CUSTOM_LIMITS_CACHE = limits
        return limits

    def _card_rarity(self, key: Optional[str]) -> Optional[str]:
        if not key:
            return None
        base = self._hif_card_name(key)
        if not base:
            return None
        local = getattr(self, "_hif_card_rarities", None)
        if isinstance(local, dict) and base in local:
            return local[base]
        return self._load_catalog_rarities_cached().get(base)

    def _is_legend_card(self, key: Optional[str]) -> bool:
        """L/LR 稀有度卡免疫双发效果（不吃双发且不消耗双发计数）。"""
        return self._card_rarity(key) in ("L", "LR")

    def _card_customization_limit(self, key: Optional[str]) -> Optional[int]:
        if not key:
            return None
        base = self._hif_card_name(key)
        if not base:
            return None
        local = self.__dict__.get("_hif_customizable_limits")
        if isinstance(local, dict):
            return int(local.get(base, 0))
        cached = self._load_customization_limits_cached()
        if not cached:
            return None
        return int(cached.get(base, 0))

    def _has_active_double_effect(self) -> bool:
        snap = self._current_hud_snapshot()
        double_effect = getattr(snap, "double_card_effect", None)
        if isinstance(double_effect, int) and not isinstance(double_effect, bool):
            return double_effect >= 1
        pending = getattr(self, "_double_effect_pending_count", 0)
        return isinstance(pending, int) and not isinstance(pending, bool) and pending >= 1

    def _consume_double_card_effect(self, played_key: Optional[str]) -> bool:
        """记录出牌后双发计数消化；L 卡免疫双发，绝不消耗双发计数。"""
        pending = getattr(self, "_double_effect_pending_count", 0)
        if not (isinstance(pending, int) and not isinstance(pending, bool) and pending >= 1):
            return False
        if self._is_legend_card(played_key):
            _log_debug(f"HIF追加发动保护: L卡「{played_key}」不触发追加发动，保留追加发动计数={pending}")
            return False
        self._double_effect_pending_count = max(0, pending - 1)
        return True

    def _sequence_hud_source_needed(self, start_key: str, identified: list) -> bool:
        """编排起始卡既不在手牌也无法再锁留当前手牌目标时，跳过对应 HUD（如 good_condition）轮询。"""
        if not start_key:
            return False
        hand_keys = {card.get("key") for card in identified or ()}
        if start_key in hand_keys:
            return True
        state = getattr(self, "_followups", None)
        if state is None or start_key not in state.rules:
            return False
        rule = state.rules[start_key]
        policy = rule.get("target_policy")
        if policy not in ("reserve_first", "combo_only"):
            return False
        if self._is_confirmed_final_turn():
            return False
        if start_key in getattr(state, "bypassed", ()):
            return False
        if policy == "reserve_first" and (start_key in state.successful or start_key in state.released):
            return False
        played = int((getattr(self, "_card_played_counts", None) or {}).get(start_key, 0))
        if (
            played > 0
            and state.active != start_key
            and start_key not in state.successful
            and start_key not in state.released
        ):
            return False
        targets = set(rule.get("targets") or ())
        return None in hand_keys or bool(hand_keys & targets)

    @classmethod
    def _metric_display_label(cls, metric: str) -> str:
        labels = getattr(cls, "_BATTLE_METRIC_LABELS", None)
        if isinstance(labels, Mapping) and metric in labels:
            return str(labels[metric])
        return cls._DEFAULT_METRIC_LABELS.get(metric, metric)

    @classmethod
    def _validate_hud_condition(cls, cond) -> list[str]:
        if not isinstance(cond, Mapping):
            return ["战斗条件必须为对象"]
        metric = cond.get("metric")
        if isinstance(metric, str) and metric in cls.EXTENDED_HUD_METRICS:
            metric_label = cls._metric_display_label(metric)
            errors: list[str] = []
            extra_keys = set(cond) - {"metric", "op", "value"}
            if extra_keys:
                _log_debug(f"HIF配置详情: 战斗条件包含未知字段 metric={metric} extra={sorted(extra_keys)}")
                errors.append(f"指标「{metric_label}」的战斗条件包含未知字段")
            req_labels = {"metric": "指标", "op": "运算符", "value": "阈值"}
            for required in ("metric", "op", "value"):
                if required not in cond:
                    errors.append(f"战斗条件缺少必填项「{req_labels[required]}」")
            if errors:
                return errors
            op = cond["op"]
            value = cond["value"]
            if metric in cls.EXTENDED_NUMERIC_HUD_METRICS:
                if not isinstance(op, str) or op not in hud_vision.NUMERIC_OPS:
                    _log_debug(f"HIF配置详情: 数值指标 {metric} 不支持运算符 {op!r}")
                    errors.append(f"数值指标「{metric_label}」不支持该运算符")
                if type(value) is not int or value < 0:
                    _log_debug(f"HIF配置详情: 数值指标 {metric} 阈值无效 {value!r}")
                    errors.append(f"数值指标「{metric_label}」阈值必须为非负整数")
                return errors
            if not isinstance(op, str) or op not in cls.BOOL_HUD_OPS:
                _log_debug(f"HIF配置详情: 布尔指标 {metric} 不支持运算符 {op!r}")
                errors.append(f"布尔指标「{metric_label}」不支持该运算符")
            if type(value) is not bool:
                _log_debug(f"HIF配置详情: 布尔指标 {metric} 阈值无效 {value!r}")
                errors.append(f"布尔指标「{metric_label}」阈值必须为布尔值")
            return errors
        return hud_vision.validate_hud_condition(cond)

    @classmethod
    def _validate_hud_conditions(cls, conditions) -> list[str]:
        if not isinstance(conditions, (list, tuple)):
            return ["战斗条件列表必须为数组"]
        errors: list[str] = []
        for idx, cond in enumerate(conditions):
            for err in cls._validate_hud_condition(cond):
                errors.append(f"第{idx + 1}条条件无效: {err}")
        return errors

    @classmethod
    def _collect_extended_hud_metrics(cls, node, out: set[str]) -> None:
        if isinstance(node, Mapping):
            metric = node.get("metric")
            if isinstance(metric, str) and "op" in node and "value" in node:
                if metric in cls.EXTENDED_HUD_METRICS:
                    out.add(metric)
                return
            for value in node.values():
                if isinstance(value, (Mapping, list, tuple, set, frozenset)):
                    cls._collect_extended_hud_metrics(value, out)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for item in node:
                cls._collect_extended_hud_metrics(item, out)

    @classmethod
    def _extract_required_hud_metrics(cls, rules_or_cfg) -> set[str]:
        if rules_or_cfg is None:
            return set()
        metrics = hud_vision.extract_required_metrics(rules_or_cfg)
        BattleDecisionMixin._collect_extended_hud_metrics(rules_or_cfg, metrics)
        return metrics

    def _required_hud_metrics(self) -> set[str]:
        metrics: set[str] = set()
        for source in (
            getattr(self, "conditional_priority_rules", None),
            getattr(self, "use_conditions", None),
            getattr(self, "card_hud_rules", None),
            getattr(self, "_sequence_conditions", None),
            getattr(self, "_sequence_pull_sources", None),
            getattr(self, "_drink_hud_rules", None),
        ):
            if source:
                metrics |= self._extract_required_hud_metrics(source)
        for seq_rule in (getattr(self, "_sequences", None) or {}).values():
            if isinstance(seq_rule, Mapping) and seq_rule.get("pull_source"):
                metrics |= self._extract_required_hud_metrics(seq_rule["pull_source"])
        return metrics

    @staticmethod
    def _read_raw_snapshot_field(raw_snapshot, field: str):
        if isinstance(raw_snapshot, Mapping):
            return raw_snapshot.get(field)
        return getattr(raw_snapshot, field, None)

    def _resolve_extended_hud_metric(
        self,
        metric: str,
        snapshot: hud_vision.BattleHudSnapshot,
        raw_snapshot=None,
    ):
        """解析扩展 HUD 指标；信息不足时 Fail-Safe 返回 None。"""
        sources = (raw_snapshot, getattr(self, "_hud_snapshot", None))
        if metric == "hand_card_count":
            if raw_snapshot is not None:
                if isinstance(raw_snapshot, Mapping) and "hand_card_count" in raw_snapshot:
                    raw_val = raw_snapshot["hand_card_count"]
                    return raw_val if (type(raw_val) is int and raw_val >= 0) else None
                raw_val = self._read_raw_snapshot_field(raw_snapshot, "hand_card_count")
                if type(raw_val) is int and raw_val >= 0:
                    return raw_val
            snap_val = getattr(snapshot, "hand_card_count", None)
            if type(snap_val) is int and snap_val >= 0:
                return snap_val
            if raw_snapshot is None:
                cur_snap = getattr(self, "_hud_snapshot", None)
                if isinstance(cur_snap, Mapping) and "hand_card_count" in cur_snap:
                    raw_val = cur_snap["hand_card_count"]
                    return raw_val if (type(raw_val) is int and raw_val >= 0) else None
                cur_val = self._read_raw_snapshot_field(cur_snap, "hand_card_count")
                if type(cur_val) is int and cur_val >= 0:
                    return cur_val
            fallback_val = getattr(self, "_last_hand_card_count", None)
            if type(fallback_val) is int and fallback_val >= 0:
                return fallback_val
            return None
        if metric == "additional_card_uses":
            val = snapshot.additional_card_uses
            if type(val) is int:
                return val
            for src in sources:
                raw_val = self._read_raw_snapshot_field(src, "additional_card_uses")
                if type(raw_val) is int:
                    return raw_val
            return None
        if metric == "remaining_card_uses":
            for src in sources:
                raw_val = self._read_raw_snapshot_field(src, "remaining_card_uses")
                if type(raw_val) is int and raw_val >= 0:
                    return raw_val
            snap_val = getattr(snapshot, "remaining_card_uses", None)
            if type(snap_val) is int and snap_val >= 0:
                return snap_val
            if raw_snapshot is None:
                for attr in ("_hud_remaining_card_uses", "_remaining_card_uses"):
                    explicit = getattr(self, attr, None)
                    if type(explicit) is int and explicit >= 0:
                        return explicit
            extra_uses = self._resolve_extended_hud_metric("additional_card_uses", snapshot, raw_snapshot)
            if type(extra_uses) is int and extra_uses >= 0:
                return 1 + extra_uses
            return None
        if metric == "double_card_effect":
            val = snapshot.double_card_effect
            if type(val) is int:
                return val
            for src in sources:
                raw_val = self._read_raw_snapshot_field(src, "double_card_effect")
                if type(raw_val) is int:
                    return raw_val
            return None

        ring_types = None
        for src in sources:
            cand = self._read_raw_snapshot_field(src, "remaining_types")
            if isinstance(cand, (list, tuple)) and cand:
                ring_types = cand
                break
        if ring_types is None:
            for attr in ("_ring_remaining_types", "_last_ring_remaining_types"):
                cand = getattr(self, attr, None)
                if isinstance(cand, (list, tuple)) and cand:
                    ring_types = cand
                    break

        if metric == "is_final_attr_turn":
            for src in sources:
                raw_val = self._read_raw_snapshot_field(src, "is_final_attr_turn")
                if type(raw_val) is bool:
                    return raw_val
            for attr in ("_hud_is_final_attr_turn", "_is_final_attr_turn"):
                explicit = getattr(self, attr, None)
                if type(explicit) is bool:
                    return explicit
            if ring_types is not None:
                return bool(ring_types[0] == ring_types[-1])
            final_attr = getattr(self, "_ring_final_attribute", None)
            if final_attr is None:
                for src in sources:
                    cand_attr = self._read_raw_snapshot_field(src, "ring_final_attr")
                    if isinstance(cand_attr, str) and cand_attr:
                        final_attr = hud_vision.normalize_attribute(cand_attr)
                        break
            if snapshot.attribute and final_attr:
                return bool(snapshot.attribute == final_attr)
            if (
                type(snapshot.remaining_turns) is int
                and snapshot.remaining_turns == 1
                and (
                    (type(snapshot.extra_turn) is int and snapshot.extra_turn == 0)
                    or self._final_turn_extra_confirmed_clear()
                )
            ):
                return True
            return None

        if metric == "turns_until_last_main_attr":
            for src in sources:
                raw_val = self._read_raw_snapshot_field(src, "turns_until_last_main_attr")
                if type(raw_val) is int and raw_val >= 0:
                    return raw_val
            for attr in ("_hud_turns_until_last_main_attr", "_turns_until_last_main_attr"):
                explicit = getattr(self, attr, None)
                if type(explicit) is int and explicit >= 0:
                    return explicit
            extra = snapshot.extra_turn if (type(snapshot.extra_turn) is int and snapshot.extra_turn >= 0) else None
            if extra is None and self._final_turn_extra_confirmed_clear():
                extra = 0
            if ring_types is not None:
                base_steps = len(ring_types) - 1
                if extra is not None:
                    return base_steps + extra
                return base_steps
            rem = snapshot.remaining_turns
            if type(rem) is int and rem >= 1 and extra is not None:
                return (rem - 1) + extra
            return None
        return None

    def _evaluate_hud_condition(self, cond, snapshot=None) -> bool:
        if self._validate_hud_condition(cond):
            return False
        raw_snapshot = snapshot if snapshot is not None else getattr(self, "_hud_snapshot", None)
        if snapshot is None:
            snap = self._current_hud_snapshot()
        elif isinstance(snapshot, hud_vision.BattleHudSnapshot):
            snap = snapshot
        else:
            snap = hud_vision.BattleHudSnapshot.from_dict(snapshot)
        metric = cond["metric"]
        op = cond["op"]
        value = cond["value"]
        if metric in self.EXTENDED_NUMERIC_HUD_METRICS:
            actual = self._resolve_extended_hud_metric(metric, snap, raw_snapshot)
            if type(actual) is not int:
                return False
            return hud_vision._compare_numeric(actual, op, value)
        if metric in self.EXTENDED_BOOL_HUD_METRICS:
            actual = self._resolve_extended_hud_metric(metric, snap, raw_snapshot)
            if type(actual) is not bool:
                return False
            return (actual == value) if op == "==" else (actual != value)
        return hud_vision.evaluate_condition(cond, snap)

    def _evaluate_hud_conditions(self, conditions, snapshot=None, *, mode: str = "all") -> bool:
        if not isinstance(conditions, (list, tuple)):
            return False
        if not conditions:
            return True
        if mode not in ("all", "any"):
            return False
        results = (self._evaluate_hud_condition(cond, snapshot) for cond in conditions)
        return all(results) if mode == "all" else any(results)

    def _sequence_pull_source_hud_needed(
        self,
        start_key: str,
        ps: Mapping[str, Any],
        identified: list,
    ) -> bool:
        """仅当反向检索当前帧确有可能触发（含目标卡、不含起始卡、未完成/未释放/未除外）时采样其 HUD 指标。"""
        state = getattr(self, "_followups", None)
        if state is not None and state.active is not None:
            return False
        source_name = str(ps.get("source_name") or start_key)
        seq_id = str(ps.get("seq_id") or (getattr(self, "_sequence_ids", None) or {}).get(source_name) or source_name)
        if seq_id in self._reverse_retrieve_attempted_set():
            return False
        if self._is_pull_source_marked_absent(seq_id, source_name):
            return False
        rule = self._sequence_rule_for_source(source_name)
        targets = list((rule or {}).get("targets") or ())
        if not targets:
            return False
        wait_after = bool((rule or {}).get("wait_after_success", False))
        if state is not None and source_name in (state.successful | state.released) and not wait_after:
            return False
        if self._source_card_removed_by_limit(source_name):
            return False
        playable = self._playable_hand_entries(identified)
        if not playable:
            return False
        source_id = self._card_id_from_key(source_name)
        src_names, src_bases, src_ids = self._expand_card_targets(
            (source_id,) if type(source_id) is int else (),
            (source_name,),
        )
        if any(
            self._card_key_matches_target(c.get("key"), src_names, src_bases, src_ids, card_id=c.get("card_id"))
            for c in playable
        ):
            return False
        target_names, target_bases, target_ids = self._expand_card_targets((), targets)
        return any(
            self._card_key_matches_target(c.get("key"), target_names, target_bases, target_ids, card_id=c.get("card_id"))
            for c in playable
        )

    def _active_hud_metrics_for_hand(self, identified: list) -> set[str]:
        if isinstance(identified, list):
            self._last_identified_hand = list(identified)
            self._last_identified_hand_turn = (self._current_rollover_epoch(), getattr(self, "_last_turn_count", None))
        metrics: set[str] = set()
        for source in (
            getattr(self, "conditional_priority_rules", None),
            getattr(self, "use_conditions", None),
            getattr(self, "_drink_hud_rules", None),
        ):
            if source:
                metrics |= self._extract_required_hud_metrics(source)
        card_rules = getattr(self, "card_hud_rules", None) or {}
        if card_rules:
            hand_keys = {card.get("key") for card in (identified or ()) if isinstance(card, Mapping)}
            has_unknown_slot = None in hand_keys or "" in hand_keys
            if has_unknown_slot or not identified:
                metrics |= self._extract_required_hud_metrics(card_rules)
            else:
                hand_bases = {self._hif_card_name(k) for k in hand_keys if isinstance(k, str) and k}
                active_card_rules = []
                for ckey, rules in card_rules.items():
                    if not rules or not (ckey in hand_keys or self._hif_card_name(ckey) in hand_bases):
                        continue
                    for rule in rules:
                        if not isinstance(rule, Mapping):
                            continue
                        hc_ids = rule.get("hand_contains_card_ids") or ()
                        hc_names = rule.get("hand_contains_card_names") or ()
                        if (hc_ids or hc_names) and not self._hand_contains_any(identified, hc_ids, hc_names):
                            continue
                        active_card_rules.append(rule)
                if active_card_rules:
                    metrics |= self._extract_required_hud_metrics(active_card_rules)
        seq_conds = getattr(self, "_sequence_conditions", None) or {}
        active_seq = {
            start_key: conds
            for start_key, conds in seq_conds.items()
            if conds and self._sequence_hud_source_needed(start_key, identified)
        }
        if active_seq:
            metrics |= self._extract_required_hud_metrics(active_seq)
        for start_key, ps in self._iter_pull_sources():
            conds = ps.get("conditions") or ()
            if conds and self._sequence_pull_source_hud_needed(start_key, ps, identified):
                metrics |= self._extract_required_hud_metrics(conds)
        return metrics

    def _current_hud_snapshot(self) -> hud_vision.BattleHudSnapshot:
        """返回本回合 HUD 快照；独立单测未采样时由已有标量状态即时构造。"""
        snap = getattr(self, "_hud_snapshot", None)
        if isinstance(snap, hud_vision.BattleHudSnapshot):
            return snap
        if snap is not None and (isinstance(snap, dict) or hasattr(snap, "to_dict")):
            built = hud_vision.BattleHudSnapshot.from_dict(snap)
            for field in ("remaining_card_uses", "is_final_attr_turn", "turns_until_last_main_attr", "hand_card_count"):
                raw_val = self._read_raw_snapshot_field(snap, field)
                if raw_val is not None:
                    object.__setattr__(built, field, raw_val)
            return built
        extra_confirmed = bool(getattr(self, "_extra_turn_read_confirmed", False))
        built = hud_vision.BattleHudSnapshot(
            remaining_turns=getattr(self, "_last_turn_count", None),
            pointer_state=getattr(self, "_active_pointer_state", None),
            full_power=getattr(self, "_full_power_value", None),
            extra_turn=getattr(self, "_pending_extra_turns", None) if extra_confirmed else None,
            additional_card_uses=getattr(snap, "additional_card_uses", None) if snap is not None else None,
            double_card_effect=getattr(snap, "double_card_effect", None) if snap is not None else None,
        )
        rem_uses = getattr(self, "_hud_remaining_card_uses", None)
        if type(rem_uses) is not int:
            rem_uses = getattr(self, "_remaining_card_uses", None)
        if type(rem_uses) is int and rem_uses >= 0:
            object.__setattr__(built, "remaining_card_uses", rem_uses)
        hand_count = getattr(self, "_last_hand_card_count", None)
        if type(hand_count) is int and hand_count >= 0:
            object.__setattr__(built, "hand_card_count", hand_count)
        return built

    def _card_key_from_id(self, card_id) -> Optional[str]:
        if not isinstance(card_id, int) or isinstance(card_id, bool):
            return None
        mapping = getattr(self, "_card_id_to_key", None) or {}
        return mapping.get(card_id)

    def _resolve_card_name_by_id(
        self,
        card_id,
        id_map: Optional[Mapping[int, str]] = None,
    ) -> Optional[str]:
        """解析整数 card_id 对应卡名：优先映射表，其次 common.CARD_NAME_BY_ID、目录与语义库。"""
        if type(card_id) is not int or card_id <= 0:
            return None
        if isinstance(id_map, Mapping):
            name = id_map.get(card_id)
            if isinstance(name, str) and name:
                return name
        local_map = getattr(self, "_card_id_to_key", None)
        if isinstance(local_map, Mapping):
            name = local_map.get(card_id)
            if isinstance(name, str) and name:
                return name
        common_map = getattr(common, "CARD_NAME_BY_ID", None)
        if isinstance(common_map, Mapping):
            name = common_map.get(card_id)
            if isinstance(name, str) and name:
                return name
        semantics = self._get_card_semantics()
        if semantics is not None:
            meta = semantics.get_card(card_id)
            if isinstance(meta, Mapping) and isinstance(meta.get("name"), str) and meta["name"]:
                return meta["name"]
        loaded = self._load_card_id_map()
        name = loaded.get(card_id)
        return name if isinstance(name, str) and name else None

    @classmethod
    def _load_drink_id_map(cls) -> dict[int, str]:
        if cls._HIF_DRINK_ID_MAP_CACHE is not None:
            return cls._HIF_DRINK_ID_MAP_CACHE
        catalog_loader = getattr(common, "load_strategy_catalog", None)
        if callable(catalog_loader):
            try:
                cat = catalog_loader()
                id_to_name = getattr(cat, "drink_id_to_name", None)
                if isinstance(id_to_name, dict) and id_to_name:
                    cls._HIF_DRINK_ID_MAP_CACHE = {
                        int(did): str(name)
                        for did, name in id_to_name.items()
                        if type(did) is int and isinstance(name, str) and name
                    }
                    return cls._HIF_DRINK_ID_MAP_CACHE
            except (OSError, ValueError, TypeError):
                pass
        path = pathlib.Path(common.EXT_DIR) / "catalog" / "hif_drink_catalog.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            cls._HIF_DRINK_ID_MAP_CACHE = {}
            return cls._HIF_DRINK_ID_MAP_CACHE
        drinks = data.get("drinks") if isinstance(data, dict) else None
        mapping: dict[int, str] = {}
        if isinstance(drinks, list):
            for item in drinks:
                if (
                    isinstance(item, dict)
                    and type(item.get("id")) is int
                    and isinstance(item.get("name"), str)
                    and item["name"]
                ):
                    mapping[item["id"]] = item["name"]
        cls._HIF_DRINK_ID_MAP_CACHE = mapping
        return mapping

    def _drink_id_map(self) -> dict[int, str]:
        local = self.__dict__.get("_drink_id_to_name")
        if isinstance(local, dict) and local:
            return local
        return self._load_drink_id_map()

    def _drink_id_from_name(self, name: Optional[str]) -> Optional[int]:
        if not isinstance(name, str) or not name.strip():
            return None
        target = name.strip()
        for did, dname in self._drink_id_map().items():
            if dname == target:
                return did
        return None

    def _get_card_semantics(self):
        """懒加载纯 Python 卡效语义库（严格零 maa 导入）；加载失败写入哨兵防止每帧重复刷屏。"""
        local = self.__dict__.get("_card_semantics")
        if local is not None:
            return local
        cached = type(self)._HIF_CARD_SEMANTICS_CACHE
        if cached is self._CARD_SEMANTICS_LOAD_FAILED:
            return None
        if cached is not None:
            return cached
        try:
            from extensions.hif import card_semantics

            loaded = card_semantics.load_card_semantics()
            type(self)._HIF_CARD_SEMANTICS_CACHE = loaded
            return loaded
        except (OSError, ValueError, TypeError, ImportError) as exc:
            type(self)._HIF_CARD_SEMANTICS_CACHE = self._CARD_SEMANTICS_LOAD_FAILED
            logger.warning(
                f"HIF卡牌效果数据加载失败，已停用早中期压缩、满手腾空位及未配置卡智能分层，改按基础优先级出牌（{exc}）"
            )
            _log_debug(f"HIF卡牌效果数据加载失败详情: {exc!r}")
            return None

    def _card_id_from_key(self, key: Optional[str]) -> Optional[int]:
        if not key or not isinstance(key, str):
            return None
        rev = self.__dict__.get("_card_key_to_id")
        if isinstance(rev, dict) and key in rev:
            return rev[key]
        id_map = getattr(self, "_card_id_to_key", None)
        if isinstance(id_map, dict) and id_map:
            rebuilt = {name: cid for cid, name in id_map.items() if isinstance(name, str) and name}
            self._card_key_to_id = rebuilt
            if key in rebuilt:
                return rebuilt[key]
        semantics = self._get_card_semantics()
        if semantics is not None:
            by_name = getattr(semantics, "_by_name", None)
            if isinstance(by_name, dict):
                if key in by_name:
                    return by_name[key]
                plus_key = key if key.endswith("+") else f"{key}+"
                if plus_key in by_name:
                    return by_name[plus_key]
            for cid, entry in (getattr(semantics, "_cards", None) or {}).items():
                name = entry.get("name")
                if name == key or self._hif_card_name(name or "") == self._hif_card_name(key):
                    return cid
        return None

    def _get_card_registry_entry(self, card: Optional[dict], *, card_id: Optional[int] = None) -> Optional[dict]:
        cid = card_id
        if cid is None and isinstance(card, Mapping):
            raw_cid = card.get("card_id")
            if type(raw_cid) is int:
                cid = raw_cid
            else:
                cid = self._card_id_from_key(card.get("key"))
        if type(cid) is not int:
            return None
        getter = getattr(common, "get_task_custom_registry", None)
        if not callable(getter):
            return None
        try:
            registry = getter()
        except Exception:  # pylint: disable=broad-except
            return None
        if not isinstance(registry, Mapping):
            return None
        entry = registry.get(cid)
        return entry if isinstance(entry, Mapping) else None

    @staticmethod
    def _extract_option_id_set(raw_opts) -> set[int]:
        if isinstance(raw_opts, Mapping):
            return {
                int(oid)
                for oid, cnt in raw_opts.items()
                if type(oid) is int and oid > 0 and type(cnt) is int and cnt > 0
            }
        if isinstance(raw_opts, (list, tuple, set, frozenset)):
            return {int(oid) for oid in raw_opts if type(oid) is int and oid > 0}
        return set()

    def _confirmed_card_custom_options(
        self,
        card: Optional[dict],
        registry_entry: Optional[dict] = None,
    ) -> tuple[set[int], bool, bool]:
        """返回 (已确证定制项ID集合, 变体选项是否完整确证, 删限定制是否多变体歧义)；未知时 Fail-Safe。"""
        if not isinstance(card, Mapping):
            return set(), False, False
        if card.get("customized") is False or card.get("upgraded") is False:
            return set(), True, False
        direct_opts = self._extract_option_id_set(card.get("custom_option_ids"))
        if direct_opts:
            return direct_opts, True, False
        entry = registry_entry if isinstance(registry_entry, Mapping) else self._get_card_registry_entry(card)
        if not isinstance(entry, Mapping):
            return set(), False, False
        variants = [v for v in (entry.get("variants") or ()) if isinstance(v, Mapping)]
        if not variants:
            return set(), False, False
        customized = card.get("customized")
        if customized is None and entry.get("uncustomized_possible", True):
            has_any_37 = any(
                self.REMOVES_LIMIT_OPTION_ID in self._extract_option_id_set(v.get("options"))
                for v in variants
            )
            return set(), False, has_any_37
        card_count = self._custom_count_value(card.get("custom_count"))
        if card_count > 0:
            matched = [v for v in variants if v.get("count") == card_count]
            if not matched:
                matched = [v for v in variants if v.get("count") is None]
        else:
            matched = variants
        if not matched:
            return set(), False, False
        opt_sets = [self._extract_option_id_set(v.get("options")) for v in matched]
        any_37 = any(self.REMOVES_LIMIT_OPTION_ID in s for s in opt_sets)
        all_37 = all(self.REMOVES_LIMIT_OPTION_ID in s for s in opt_sets)
        if any(not s for s in opt_sets):
            return set(), False, any_37
        confirmed = set.intersection(*opt_sets)
        all_identical = all(s == opt_sets[0] for s in opt_sets)
        return confirmed, all_identical, (any_37 and not all_37)

    @staticmethod
    def _extract_option_counts(raw_opts) -> dict[int, int]:
        counts: dict[int, int] = {}
        if isinstance(raw_opts, Mapping):
            for raw_oid, raw_cnt in raw_opts.items():
                try:
                    oid = int(raw_oid)
                except (TypeError, ValueError):
                    continue
                if oid > 0 and type(raw_cnt) is int and raw_cnt > 0:
                    counts[oid] = counts.get(oid, 0) + raw_cnt
            return counts
        if isinstance(raw_opts, (list, tuple)):
            for oid in raw_opts:
                if type(oid) is int and oid > 0:
                    counts[oid] = counts.get(oid, 0) + 1
            return counts
        if isinstance(raw_opts, (set, frozenset)):
            for oid in raw_opts:
                if type(oid) is int and oid > 0:
                    counts[oid] = 1
        return counts

    def _confirmed_card_custom_option_list(
        self,
        card: Optional[dict],
        registry_entry: Optional[dict] = None,
    ) -> list[int]:
        """返回卡牌已确证定制项列表（按确证层数重复）；未确证或仅计划定制一律返回空。"""
        if not isinstance(card, Mapping):
            return []
        if card.get("customized") is False or card.get("upgraded") is False:
            return []
        direct_counts = self._extract_option_counts(card.get("custom_option_ids"))
        if direct_counts:
            out: list[int] = []
            for oid in sorted(direct_counts):
                out.extend([oid] * direct_counts[oid])
            return out
        entry = registry_entry if isinstance(registry_entry, Mapping) else self._get_card_registry_entry(card)
        if not isinstance(entry, Mapping):
            return []
        variants = [v for v in (entry.get("variants") or ()) if isinstance(v, Mapping)]
        if not variants:
            return []
        if card.get("customized") is None and entry.get("uncustomized_possible", True):
            return []
        card_count = self._custom_count_value(card.get("custom_count"))
        if card_count > 0:
            matched = [v for v in variants if v.get("count") == card_count]
            if not matched:
                matched = [v for v in variants if v.get("count") is None]
        else:
            matched = variants
        if not matched:
            return []
        variant_maps = [self._extract_option_counts(v.get("options")) for v in matched]
        if any(not vm for vm in variant_maps):
            return []
        common_oids = set.intersection(*(set(vm) for vm in variant_maps))
        out = []
        for oid in sorted(common_oids):
            min_cnt = min(vm[oid] for vm in variant_maps)
            if min_cnt > 0:
                out.extend([oid] * min_cnt)
        return out

    def _current_decision_epoch(self) -> int:
        rollover = getattr(self, "_rollover_epoch", None)
        turn_epoch = getattr(self, "_turn_epoch", None)
        vals = [v for v in (rollover, turn_epoch) if type(v) is int and v >= 0]
        return max(vals) if vals else 0

    def _pull_source_absent_set(self) -> set[str]:
        val = self.__dict__.get("_pull_source_absent")
        if isinstance(val, set):
            return val
        new_set: set[str] = set(val) if isinstance(val, (list, tuple, frozenset)) else set()
        self._pull_source_absent = new_set
        return new_set

    def _reverse_retrieve_attempted_set(self) -> set[str]:
        val = self.__dict__.get("_reverse_retrieve_attempted")
        if isinstance(val, set):
            return val
        new_set: set[str] = set(val) if isinstance(val, (list, tuple, frozenset)) else set()
        self._reverse_retrieve_attempted = new_set
        return new_set

    def _make_hand_room_turn_used_set(self) -> set[tuple[Any, Any, str]]:
        val = self.__dict__.get("_make_hand_room_turn_used")
        if isinstance(val, set):
            return val
        new_set: set[tuple[Any, Any, str]] = (
            {tuple(x) if isinstance(x, list) else x for x in val}
            if isinstance(val, (list, tuple, frozenset))
            else set()
        )
        self._make_hand_room_turn_used = new_set
        return new_set

    def _arm_pull_source_lock(self, source_name: str, seq_id: str) -> None:
        """反向检索命中起始卡后挂单次锁打，超时或确认打出后释放。"""
        self._pull_source_locked_card = {
            "card_name": str(source_name),
            "seq_id": str(seq_id),
            "armed_at": float(_hif_recovery.now()),
        }

    def _clear_pull_source_lock(self) -> None:
        self._pull_source_locked_card = None

    def _mark_pull_source_absent(self, seq_id: str, source_name: str) -> None:
        self._pull_source_absent_set().add(f"{seq_id}:{source_name}")

    def _is_pull_source_marked_absent(self, seq_id: str, source_name: str) -> bool:
        absent = self._pull_source_absent_set()
        return (
            seq_id in absent
            or f"{seq_id}:{source_name}" in absent
            or (seq_id, source_name) in absent
        )

    def _mark_reverse_retrieve_attempted(self, seq_id: str) -> None:
        self._reverse_retrieve_attempted_set().add(str(seq_id))

    def _mark_hand_room_used(self, rule_id: str, epoch: Any = None, turn: Any = None) -> None:
        eff_epoch = self._current_decision_epoch() if epoch is None else epoch
        if turn is None:
            snap = self._current_hud_snapshot()
            eff_turn = snap.remaining_turns if snap.remaining_turns is not None else getattr(self, "_last_turn_count", None)
        else:
            eff_turn = turn
        self._make_hand_room_turn_used_set().add((eff_epoch, eff_turn, str(rule_id)))

    def _is_pull_source_lock_active(self) -> bool:
        lock = getattr(self, "_pull_source_locked_card", None)
        if not isinstance(lock, Mapping) or not lock.get("card_name"):
            return False
        armed_at = lock.get("armed_at")
        if not isinstance(armed_at, (int, float)) or isinstance(armed_at, bool):
            return False
        return (_hif_recovery.now() - float(armed_at)) < self.PULL_SOURCE_LOCK_TIMEOUT

    @staticmethod
    def _playable_hand_entries(hand_cards: Optional[Sequence[Any]]) -> list[dict]:
        if not hand_cards:
            return []
        return [
            card for card in hand_cards
            if isinstance(card, Mapping)
            and card.get("playable") is not False
            and card.get("yolo_label") != "useless"
        ]

    def _card_key_matches_target(
        self,
        key: Optional[str],
        target_names: set[str],
        target_bases: set[str],
        target_ids: set[int],
        *,
        card_id: Optional[int] = None,
    ) -> bool:
        if type(card_id) is int and card_id in target_ids:
            return True
        if not isinstance(key, str) or not key:
            return False
        if key in target_names:
            return True
        if self._hif_card_name(key) in target_bases:
            return True
        if target_ids:
            resolved_id = self._card_id_from_key(key)
            if type(resolved_id) is int and resolved_id in target_ids:
                return True
        return False

    def _expand_card_targets(
        self,
        card_ids: Sequence[Any] = (),
        card_names: Sequence[Any] = (),
    ) -> tuple[set[str], set[str], set[int]]:
        ids = {cid for cid in card_ids if type(cid) is int and cid > 0}
        names = {n.strip() for n in card_names if isinstance(n, str) and n.strip()}
        for cid in ids:
            resolved = self._resolve_card_name_by_id(cid)
            if resolved:
                names.add(resolved)
        bases = {self._hif_card_name(n) for n in names if n}
        return names, bases, ids

    def _resolve_full_hand_state(
        self,
        identified: Optional[Sequence[Any]] = None,
        *,
        full_hand_keys=None,
        full_hand_has_unknown: Optional[bool] = None,
    ) -> tuple[set[str], bool]:
        """汇总全手牌（含灰卡）卡名与未知标记；无法确认全手牌时严格 Fail-Safe 置 has_unknown=True。"""
        has_unknown = bool(full_hand_has_unknown) if full_hand_has_unknown is not None else False
        explicit_keys = full_hand_keys
        if explicit_keys is None:
            active_keys = self.__dict__.get("_active_full_hand_keys")
            active_unk = self.__dict__.get("_active_full_hand_has_unknown")
            if active_keys is not None or active_unk is not None:
                explicit_keys = active_keys
                has_unknown = has_unknown or bool(active_unk)
        if explicit_keys is None:
            cur_turn_key = (self._current_decision_epoch(), getattr(self, "_last_turn_count", None))
            cached_keys = getattr(self, "_last_full_hand_keys", None)
            cached_turn = getattr(self, "_last_full_hand_turn", None)
            cached_unk = getattr(self, "_last_full_hand_has_unknown", False)
            if cached_keys is not None and (cached_turn is None or cached_turn == cur_turn_key):
                explicit_keys = cached_keys
                has_unknown = has_unknown or bool(cached_unk)
            elif cached_unk and (cached_turn is None or cached_turn == cur_turn_key):
                has_unknown = True

        keys: set[str] = set()
        hand_source = identified if identified is not None else getattr(self, "_last_identified_hand", None)
        if explicit_keys is not None:
            for item in explicit_keys:
                if not isinstance(item, str) or not item.strip():
                    has_unknown = True
                else:
                    keys.add(item.strip())
            if hand_source is not None:
                for card in hand_source:
                    if not isinstance(card, Mapping):
                        continue
                    ckey = card.get("key")
                    if not isinstance(ckey, str) or not ckey.strip():
                        has_unknown = True
                    else:
                        keys.add(ckey.strip())
            return keys, has_unknown

        if getattr(self, "_last_useless_boxes", None):
            has_unknown = True
        if hand_source is None:
            return keys, True
        for card in hand_source:
            if not isinstance(card, Mapping):
                continue
            ckey = card.get("key")
            if not isinstance(ckey, str) or not ckey.strip():
                has_unknown = True
            else:
                keys.add(ckey.strip())
        return keys, has_unknown

    def _hand_contains_any(
        self,
        hand_cards: Optional[Sequence[Any]],
        card_ids: Sequence[Any] = (),
        card_names: Sequence[Any] = (),
    ) -> bool:
        names, bases, ids = self._expand_card_targets(card_ids, card_names)
        if not names and not ids:
            return True
        playable = self._playable_hand_entries(hand_cards)
        if not playable:
            return False
        return any(
            self._card_key_matches_target(card.get("key"), names, bases, ids, card_id=card.get("card_id"))
            for card in playable
        )

    def _hand_excludes_all(
        self,
        full_hand_keys: set[str],
        full_hand_has_unknown: bool,
        card_ids: Sequence[Any] = (),
        card_names: Sequence[Any] = (),
    ) -> bool:
        names, bases, ids = self._expand_card_targets(card_ids, card_names)
        if not names and not ids:
            return True
        if full_hand_has_unknown:
            return False
        for key in full_hand_keys:
            if not isinstance(key, str) or not key.strip():
                return False
            if self._card_key_matches_target(key, names, bases, ids):
                return False
        return True

    def _card_rule_matches_hand(
        self,
        rule: Mapping[str, Any],
        *,
        identified: Optional[Sequence[Any]] = None,
        full_hand_keys=None,
        full_hand_has_unknown: Optional[bool] = None,
    ) -> bool:
        hc_ids = rule.get("hand_contains_card_ids") or ()
        hc_names = rule.get("hand_contains_card_names") or ()
        he_ids = rule.get("hand_excludes_card_ids") or ()
        he_names = rule.get("hand_excludes_card_names") or ()
        if not hc_ids and not hc_names and not he_ids and not he_names:
            return True
        hand_source = identified if identified is not None else getattr(self, "_last_identified_hand", None)
        if (hc_ids or hc_names) and not self._hand_contains_any(hand_source, hc_ids, hc_names):
            return False
        if he_ids or he_names:
            fk, has_unk = self._resolve_full_hand_state(
                hand_source,
                full_hand_keys=full_hand_keys,
                full_hand_has_unknown=full_hand_has_unknown,
            )
            if not self._hand_excludes_all(fk, has_unk, he_ids, he_names):
                return False
        return True

    def _needs_full_hand_identification(self) -> bool:
        """当前策略存在 hand_excludes 或 pull_source 时需要惰性识别全手牌（含灰卡）。"""
        for rules in (getattr(self, "card_hud_rules", None) or {}).values():
            for rule in rules or ():
                if isinstance(rule, Mapping) and (
                    rule.get("hand_excludes_card_ids") or rule.get("hand_excludes_card_names")
                ):
                    return True
        for rule in getattr(self, "_drink_hud_rules", None) or ():
            if isinstance(rule, Mapping) and (
                rule.get("hand_excludes_card_ids") or rule.get("hand_excludes_card_names")
            ):
                return True
        return bool(self._iter_pull_sources())

    def _parse_pull_source(
        self,
        raw_ps,
        *,
        seq_id: str,
        start_key: str,
        drink_id_to_name: Optional[Mapping[int, str]] = None,
        error_cls=HifConfigError,
    ) -> Optional[dict[str, Any]]:
        if raw_ps is None:
            return None
        display_name = start_key or seq_id
        if not isinstance(raw_ps, Mapping):
            _log_debug(f"HIF配置详情: play_sequences[{seq_id}].pull_source={raw_ps!r}")
            raise error_cls(f"HIF配置: 出牌编排「{display_name}」的「缺起始卡用饮」配置格式无效")
        if not raw_ps:
            return None
        extra = set(raw_ps) - {"drink_ids", "drink_names", "conditions", "make_hand_room"}
        if extra:
            _log_debug(f"HIF配置详情: play_sequences[{seq_id}].pull_source extra={sorted(extra)}")
            raise error_cls(f"HIF配置: 出牌编排「{display_name}」的「缺起始卡用饮」包含未知配置项")
        dmap = drink_id_to_name if isinstance(drink_id_to_name, Mapping) else self._drink_id_map()
        raw_dids = raw_ps.get("drink_ids")
        if "drink_ids" in raw_ps:
            if not isinstance(raw_dids, list) or any(type(did) is not int or did <= 0 for did in raw_dids):
                _log_debug(f"HIF配置详情: play_sequences[{seq_id}].pull_source.drink_ids={raw_dids!r}")
                raise error_cls(f"HIF配置: 出牌编排「{display_name}」的「缺起始卡用饮」饮料列表无效")
            drink_ids = list(dict.fromkeys(raw_dids))
        else:
            drink_ids = []
        drink_names: list[str] = []
        raw_dnames = raw_ps.get("drink_names")
        if "drink_names" in raw_ps:
            if not isinstance(raw_dnames, list) or any(not isinstance(n, str) or not n.strip() for n in raw_dnames):
                _log_debug(f"HIF配置详情: play_sequences[{seq_id}].pull_source.drink_names={raw_dnames!r}")
                raise error_cls(f"HIF配置: 出牌编排「{display_name}」的「缺起始卡用饮」饮料名称无效")
            drink_names.extend(dict.fromkeys(n.strip() for n in raw_dnames))
        for did in drink_ids:
            mapped = dmap.get(did)
            if mapped and mapped not in drink_names:
                drink_names.append(mapped)
        if "conditions" in raw_ps:
            raw_conds = raw_ps["conditions"]
            if not isinstance(raw_conds, list):
                raise error_cls(f"HIF配置: 出牌编排「{display_name}」的「缺起始卡用饮」战斗条件列表格式无效")
            conds = list(raw_conds)
        else:
            conds = []
        if conds:
            errors = self._validate_hud_conditions(conds)
            if errors:
                raise error_cls(f"HIF配置: 出牌编排「{display_name}」的「缺起始卡用饮」战斗条件无效：{'；'.join(errors)}")
        if "make_hand_room" in raw_ps:
            make_room = raw_ps["make_hand_room"]
            if type(make_room) is not bool:
                _log_debug(f"HIF配置详情: play_sequences[{seq_id}].pull_source.make_hand_room={make_room!r}")
                raise error_cls(f"HIF配置: 出牌编排「{display_name}」的「满5张先腾空位」开关配置无效")
        else:
            make_room = False
        if not drink_ids and not drink_names and not conds and not make_room:
            return None
        if (conds or make_room) and not (drink_ids or drink_names):
            raise error_cls(f"HIF配置: 出牌编排「{display_name}」启用条件或满5张先腾空位时必须指定饮料")
        return {
            "seq_id": str(seq_id or start_key),
            "source_name": str(start_key),
            "drink_ids": drink_ids,
            "drink_names": drink_names,
            "conditions": conds,
            "make_hand_room": make_room,
        }

    def _iter_pull_sources(self) -> list[tuple[str, dict[str, Any]]]:
        items: list[tuple[str, dict[str, Any]]] = []
        seen: set[str] = set()
        stored = getattr(self, "_sequence_pull_sources", None)
        if isinstance(stored, Mapping):
            for start_key, ps in stored.items():
                if isinstance(start_key, str) and start_key and isinstance(ps, Mapping):
                    items.append((start_key, dict(ps)))
                    seen.add(start_key)
        for src_map in (
            getattr(self, "_sequences", None),
            getattr(getattr(self, "_followups", None), "rules", None),
        ):
            if not isinstance(src_map, Mapping):
                continue
            for start_key, rule in src_map.items():
                if start_key in seen or not isinstance(rule, Mapping):
                    continue
                raw_ps = rule.get("pull_source")
                if not isinstance(raw_ps, Mapping):
                    continue
                seq_id = str(rule.get("id") or (getattr(self, "_sequence_ids", None) or {}).get(start_key) or start_key)
                try:
                    parsed = self._parse_pull_source(raw_ps, seq_id=seq_id, start_key=start_key)
                except HifConfigError:
                    parsed = None
                if parsed is not None:
                    items.append((start_key, parsed))
                    seen.add(start_key)
        return items

    def _card_has_custom_37_confirmed_or_uncertain(self, card_id: int, meta: Mapping[str, Any]) -> bool:
        avail = set(meta.get("availableCustomizations") or ())
        if self.REMOVES_LIMIT_OPTION_ID not in avail:
            return False
        planned = (getattr(self, "_planned_custom_opts", None) or {}).get(card_id) or set()
        if self.REMOVES_LIMIT_OPTION_ID in planned:
            return True
        entry = self._get_card_registry_entry(None, card_id=card_id)
        if isinstance(entry, Mapping):
            variants = [v for v in (entry.get("variants") or ()) if isinstance(v, Mapping)]
            for variant in variants:
                opts = self._extract_option_id_set(variant.get("options"))
                if not opts or self.REMOVES_LIMIT_OPTION_ID in opts:
                    return True
        return False

    def _source_card_removed_by_limit(self, source_name: str) -> bool:
        """限 1 且唯一、无确证/不确定删限定制的起始卡在本场已打出过则已进除外，不再废喝检索。"""
        played_counts = getattr(self, "_card_played_counts", None) or {}
        if int(played_counts.get(source_name, 0) or 0) < 1:
            return False
        source_id = self._card_id_from_key(source_name)
        if source_id is None:
            return False
        semantics = self._get_card_semantics()
        if semantics is None:
            return False
        meta = semantics.get_card(source_id)
        if not isinstance(meta, Mapping):
            return False
        traits = meta.get("traits") or {}
        if not (traits.get("has_limit") and traits.get("unique_dup_forbidden")):
            return False
        return not self._card_has_custom_37_confirmed_or_uncertain(source_id, meta)

    def _sequence_rule_for_source(self, source_name: str) -> Optional[Mapping[str, Any]]:
        state = getattr(self, "_followups", None)
        if state is not None and isinstance(state.rules.get(source_name), Mapping):
            return state.rules[source_name]
        seqs = getattr(self, "_sequences", None)
        if isinstance(seqs, Mapping) and isinstance(seqs.get(source_name), Mapping):
            return seqs[source_name]
        return None

    def _pull_source_common_eligible(
        self,
        start_key: str,
        ps: Mapping[str, Any],
        playable_cards: list[dict],
        full_hand_keys: set[str],
        full_hand_has_unknown: bool,
    ) -> Optional[dict[str, Any]]:
        state = getattr(self, "_followups", None)
        if state is not None and state.active is not None:
            return None
        source_name = str(ps.get("source_name") or start_key)
        seq_id = str(ps.get("seq_id") or (getattr(self, "_sequence_ids", None) or {}).get(source_name) or source_name)
        if seq_id in self._reverse_retrieve_attempted_set():
            return None
        if self._is_pull_source_marked_absent(seq_id, source_name):
            return None
        rule = self._sequence_rule_for_source(source_name)
        targets = list((rule or {}).get("targets") or ())
        if not targets:
            return None
        if state is not None and source_name in state.successful and not bool((rule or {}).get("wait_after_success", False)):
            return None
        if self._source_card_removed_by_limit(source_name):
            return None
        if full_hand_has_unknown:
            return None
        source_id = self._card_id_from_key(source_name)
        src_ids = {source_id} if type(source_id) is int else set()
        if not self._hand_excludes_all(full_hand_keys, False, src_ids, (source_name,)):
            return None
        target_names, target_bases, target_ids = self._expand_card_targets((), targets)
        target_filter = self._sequence_custom_filter(source_name, "target")
        has_playable_target = any(
            self._card_key_matches_target(
                c.get("key"), target_names, target_bases, target_ids, card_id=c.get("card_id"),
            )
            and self._card_matches_custom_filter(c, target_filter)
            and self._use_condition_status(c.get("key"), c)[0]
            for c in playable_cards
        )
        if not has_playable_target:
            return None
        drink_ids = list(ps.get("drink_ids") or ())
        drink_names = list(ps.get("drink_names") or ())
        if not drink_names and drink_ids:
            dmap = self._drink_id_map()
            drink_names = [dmap[did] for did in drink_ids if did in dmap]
        if not drink_names:
            return None
        disabled = getattr(self, "_drink_disabled_names", None) or set()
        absent_drinks = getattr(self, "_drink_absent_names", None) or set()
        if all(dn in disabled or dn in absent_drinks for dn in drink_names):
            return None
        return {
            "seq_id": seq_id,
            "source_name": source_name,
            "source_id": source_id,
            "targets": targets,
            "drink_ids": drink_ids,
            "drink_names": drink_names,
            "conditions": list(ps.get("conditions") or ()),
            "make_hand_room": bool(ps.get("make_hand_room", False)),
        }

    def _select_pull_source_plan(
        self,
        identified,
        *,
        hud_snapshot=None,
        full_hand_keys=None,
        full_hand_has_unknown: bool = False,
    ) -> Optional[dict[str, Any]]:
        """反向检索决策：先拿到后续卡且缺起始卡时，严格互斥与 Fail-Safe 校验后返回用饮拉取计划。"""
        if getattr(self, "_paired_card", None) is not None or self._is_pull_source_lock_active():
            return None
        pull_sources = self._iter_pull_sources()
        if not pull_sources:
            return None
        playable = self._playable_hand_entries(identified)
        if not playable:
            return None
        prev_hud = self.__dict__.get("_hud_snapshot", None)
        had_hud = "_hud_snapshot" in self.__dict__
        prev_fk = self.__dict__.get("_active_full_hand_keys", None)
        prev_fu = self.__dict__.get("_active_full_hand_has_unknown", None)
        if hud_snapshot is not None:
            self._hud_snapshot = hud_snapshot
        if full_hand_keys is not None or full_hand_has_unknown:
            self._active_full_hand_keys = full_hand_keys
            self._active_full_hand_has_unknown = full_hand_has_unknown
        try:
            fk, has_unk = self._resolve_full_hand_state(
                identified,
                full_hand_keys=full_hand_keys,
                full_hand_has_unknown=True if full_hand_has_unknown else None,
            )
            if has_unk:
                return None
            for start_key, ps in pull_sources:
                elig = self._pull_source_common_eligible(start_key, ps, playable, fk, has_unk)
                if elig is None:
                    continue
                seq_conds = (getattr(self, "_sequence_conditions", None) or {}).get(elig["source_name"])
                if seq_conds and not self._evaluate_hud_conditions(seq_conds, hud_snapshot, mode="all"):
                    continue
                ps_conds = elig["conditions"]
                if ps_conds and (
                    self._validate_hud_conditions(ps_conds)
                    or not self._evaluate_hud_conditions(ps_conds, hud_snapshot, mode="all")
                ):
                    continue
                return {
                    "seq_id": elig["seq_id"],
                    "source_name": elig["source_name"],
                    "drink_ids": elig["drink_ids"],
                    "drink_names": elig["drink_names"],
                    "conditions": ps_conds,
                    "make_hand_room": elig["make_hand_room"],
                }
            return None
        finally:
            if had_hud:
                self._hud_snapshot = prev_hud
            else:
                self.__dict__.pop("_hud_snapshot", None)
            self._active_full_hand_keys = prev_fk
            self._active_full_hand_has_unknown = prev_fu

    def _decide_pull_source_lock(self, identified: list) -> Optional[dict]:
        """处理反向检索拉回起始卡后的单次锁打（超时 15s 或不可用时自动释放）。"""
        lock = getattr(self, "_pull_source_locked_card", None)
        if not isinstance(lock, Mapping) or not lock.get("card_name"):
            return None
        locked_name = str(lock["card_name"])
        seq_id = str(lock.get("seq_id") or locked_name)
        armed_at = lock.get("armed_at")
        if not isinstance(armed_at, (int, float)) or isinstance(armed_at, bool):
            self._clear_pull_source_lock()
            return None
        if (_hif_recovery.now() - float(armed_at)) >= self.PULL_SOURCE_LOCK_TIMEOUT:
            logger.warning(
                f"HIF出牌编排: 用饮拉回的起始卡「{locked_name}」超过{self.PULL_SOURCE_LOCK_TIMEOUT:.0f}秒未出现在可出手牌中，取消锁定"
            )
            _log_debug(f"HIF出牌编排详情: 拉回起始卡超时取消锁定(seq={seq_id}, card={locked_name})")
            self._clear_pull_source_lock()
            return None
        playable = self._playable_hand_entries(identified)
        locked_base = self._hif_card_name(locked_name)
        matches = [
            card for card in playable
            if card.get("key")
            and (card["key"] == locked_name or self._hif_card_name(card["key"]) == locked_base)
        ]
        if not matches:
            return {"type": "retry"}
        allowed_matches = []
        blocked_statuses: list[str] = []
        for card in matches:
            ok, status = self._use_condition_status(card.get("key"), card)
            if ok:
                allowed_matches.append(card)
            elif status and status != "未设置":
                blocked_statuses.append(self._strip_unmet_prefix(status))
        if not allowed_matches:
            reason_part = f"（{'；'.join(dict.fromkeys(blocked_statuses))}）" if blocked_statuses else ""
            logger.warning(f"HIF出牌编排: 用饮拉回的起始卡「{locked_name}」不满足使用限制{reason_part}，取消锁定")
            _log_debug(f"HIF出牌编排详情: 拉回起始卡不满足使用限制取消锁定(seq={seq_id}, card={locked_name}, reason={reason_part})")
            self._clear_pull_source_lock()
            return None
        source_filter = self._sequence_custom_filter(locked_name, "source")
        filtered = [card for card in allowed_matches if self._card_matches_custom_filter(card, source_filter)]
        best = self._pick_best_same_key_copy(filtered or allowed_matches)
        self._last_decided_card = best
        best_label = self._card_label(
            best.get("key"), best.get("upgraded"), best.get("customized"), best.get("custom_count"),
        )
        self._hif_log_changed("pull_source_play", f"HIF出牌编排: 优先打出用饮拉回的起始卡「{best_label}」")
        _log_debug(f"HIF出牌编排详情: 拉回起始卡锁定出牌(seq={seq_id}, card={best.get('key')})")
        return {
            "type": "play",
            "box": best["box"],
            "combo": None,
            "key": best["key"],
            "pull_source_lock": True,
        }

    @classmethod
    def _strip_at_blocks_local(cls, text: str) -> str:
        if not text or "at:" not in text:
            return text
        out: list[str] = []
        idx = 0
        length = len(text)
        while idx < length:
            match = cls._AT_BLOCK_HEADER_RE.search(text, idx)
            if not match:
                out.append(text[idx:])
                break
            out.append(text[idx:match.start()])
            depth = 1
            pos = match.end()
            while pos < length and depth > 0:
                if text[pos] == "{":
                    depth += 1
                elif text[pos] == "}":
                    depth -= 1
                pos += 1
            idx = pos
        return "".join(out)

    def _drink_fixed_stamina_cost_for_drinks(
        self,
        drink_ids: Sequence[Any] = (),
        drink_names: Sequence[Any] = (),
    ) -> int:
        resolved_ids = [did for did in drink_ids if type(did) is int and did > 0]
        if not resolved_ids:
            for dname in drink_names:
                did = self._drink_id_from_name(dname)
                if type(did) is int and did > 0:
                    resolved_ids.append(did)
        if not resolved_ids:
            return 0
        cost_fn = None
        try:
            from extensions.hif import card_semantics as _cs_mod

            cost_fn = getattr(_cs_mod, "drink_fixed_stamina_cost", None)
        except ImportError:
            cost_fn = None
        costs = []
        for did in resolved_ids:
            if callable(cost_fn):
                val = cost_fn(did)
                costs.append(int(val) if type(val) is int and val > 0 else 0)
            else:
                costs.append(int(self._DRINK_FIXED_STAMINA_COSTS.get(did, 0)))
        return min(costs) if costs else 0

    def _build_hand_room_hud_values(
        self,
        snap: hud_vision.BattleHudSnapshot,
        raw_snapshot=None,
    ) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for metric in (
            "remaining_turns",
            "stamina",
            "stamina_max",
            "stamina_pct",
            "genki",
            "full_power",
            "pointer_state",
            "extra_turn",
            "multiplier_pct",
            "attribute",
        ):
            val = snap.get_metric(metric)
            if val is not None:
                values[metric] = val
        if snap.buffs:
            values["buffs"] = dict(snap.buffs)
            for bkey, bval in snap.buffs.items():
                if type(bval) is int and bval >= 0:
                    values[f"buff:{bkey}"] = bval
        for ext_metric in self.EXTENDED_NUMERIC_HUD_METRICS:
            val = self._resolve_extended_hud_metric(ext_metric, snap, raw_snapshot)
            if val is not None:
                values[ext_metric] = val
        for ext_bool in self.EXTENDED_BOOL_HUD_METRICS:
            val = self._resolve_extended_hud_metric(ext_bool, snap, raw_snapshot)
            if val is not None:
                values[ext_bool] = val
        return values

    @staticmethod
    def _read_hud_value_from_map(hud_values: Optional[Mapping[str, Any]], metric: str):
        if not isinstance(hud_values, Mapping):
            return None
        if metric in hud_values:
            return hud_values[metric]
        if metric.startswith("buff:") and isinstance(hud_values.get("buffs"), Mapping):
            return hud_values["buffs"].get(metric[5:])
        return None

    @staticmethod
    def _remaining_uses_preserved_after_spare_play(
        conditions: Sequence[Mapping[str, Any]],
        remaining_card_uses: Optional[int],
    ) -> bool:
        if type(remaining_card_uses) is not int or remaining_card_uses < 2:
            return False
        post_uses = remaining_card_uses - 1
        for cond in conditions:
            if isinstance(cond, Mapping) and cond.get("metric") == "remaining_card_uses":
                op = cond.get("op")
                val = cond.get("value")
                if isinstance(op, str) and type(val) is int and not hud_vision._compare_numeric(post_uses, op, val):
                    return False
        return True

    def _is_safe_hand_room_card_fallback(
        self,
        card_id_or_name,
        *,
        upgraded: bool = True,
        conditions: Sequence[Mapping[str, Any]] = (),
        hud_values: Optional[Mapping[str, Any]] = None,
        remaining_card_uses: Optional[int] = None,
        confirmed_custom_options: Sequence[int] = (),
        drink_fixed_stamina_cost: int = 0,
        excluded_card_ids: Sequence[int] = (),
        excluded_card_names: Sequence[str] = (),
    ) -> bool:
        semantics = self._get_card_semantics()
        if semantics is None:
            return False
        cid = card_id_or_name if type(card_id_or_name) is int else self._card_id_from_key(card_id_or_name)
        if type(cid) is not int:
            return False
        meta = semantics.get_card(cid)
        if not isinstance(meta, Mapping):
            return False
        excl_names, excl_bases, excl_ids = self._expand_card_targets(excluded_card_ids, excluded_card_names)
        cname = str(meta.get("name") or "")
        if self._card_key_matches_target(cname, excl_names, excl_bases, excl_ids, card_id=cid):
            return False
        if meta.get("type") == "trouble" or meta.get("rarity") == "T":
            return False
        active_dsl = (
            meta["unupgraded_dsl"]
            if (not upgraded and isinstance(meta.get("unupgraded_dsl"), Mapping))
            else (meta.get("dsl") or {})
        )
        opt_counts = (
            Counter(oid for oid in confirmed_custom_options if type(oid) is int and oid > 0)
            if upgraded
            else Counter()
        )
        traits = semantics.resolve_effective_traits(cid, list(opt_counts) if upgraded else None, upgraded=upgraded)
        if not isinstance(traits, Mapping) or not traits:
            return False
        immediate_actions = self._strip_at_blocks_local(str(active_dsl.get("actions") or ""))
        if self._HAND_ADD_IMMEDIATE_RE.search(immediate_actions):
            return False
        if self._MODAL_IMMEDIATE_RE.search(immediate_actions):
            return False
        if upgraded and opt_counts:
            for oid in opt_counts:
                opt_meta = semantics.get_customization(oid)
                if not isinstance(opt_meta, Mapping):
                    continue
                opt_actions = self._strip_at_blocks_local(str((opt_meta.get("dsl") or {}).get("actions") or ""))
                if self._HAND_ADD_IMMEDIATE_RE.search(opt_actions) or self._MODAL_IMMEDIATE_RE.search(opt_actions):
                    return False
        if (
            traits.get("double_next_card")
            or traits.get("consumes_all_resource")
            or traits.get("consumes_all_genki")
            or traits.get("extra_turn")
            or traits.get("adds_deck_cards")
        ):
            return False
        if any(isinstance(c, Mapping) and c.get("metric") == "pointer_state" for c in conditions):
            if traits.get("stance_change") is not None:
                return False
        has_immediate_extra_play = bool(
            traits.get("immediate_extra_play") or (upgraded and self.GRANTS_EXTRA_PLAY_OPTION_ID in opt_counts)
        )
        if not has_immediate_extra_play and not self._remaining_uses_preserved_after_spare_play(
            conditions, remaining_card_uses,
        ):
            return False
        cost_str = str(active_dsl.get("cost") or "")
        res_costs: dict[str, int] = {}
        for pattern, metric_key in self._RESOURCE_COST_TOKENS:
            total = sum(int(m) for m in pattern.findall(cost_str))
            if total > 0:
                res_costs[metric_key] = total
        for oid, (metric_key, delta) in self._RESOURCE_COST_REDUCTION_OPTIONS.items():
            if oid in opt_counts and metric_key in res_costs:
                res_costs[metric_key] = max(0, res_costs[metric_key] - delta * opt_counts[oid])
        for cond in conditions:
            if not isinstance(cond, Mapping):
                continue
            metric = cond.get("metric")
            op = cond.get("op")
            target = cond.get("value")
            if metric in res_costs and res_costs[metric] > 0 and op in (">", ">=", "=="):
                actual = self._read_hud_value_from_map(hud_values, metric)
                if type(actual) is not int or type(target) is not int:
                    return False
                if not hud_vision._compare_numeric(actual - res_costs[metric], op, target):
                    return False
        direct_stam = int(traits.get("direct_stamina_cost_value", 0) or 0)
        if direct_stam < 999:
            direct_stam = max(0, direct_stam - opt_counts.get(self._DIRECT_STAMINA_REDUCTION_OPTION_ID, 0))
        base_cost = max(
            0,
            int(traits.get("base_cost_value", 0) or 0) - 2 * opt_counts.get(self._BASE_COST_REDUCTION_OPTION_ID, 0),
        )
        stamina = self._read_hud_value_from_map(hud_values, "stamina")
        genki_raw = self._read_hud_value_from_map(hud_values, "genki")
        genki = genki_raw if (type(genki_raw) is int and genki_raw >= 0) else 0
        worst_hp = direct_stam + max(0, base_cost - genki)
        if type(stamina) is int:
            if drink_fixed_stamina_cost > 0 and not ((stamina - worst_hp) > drink_fixed_stamina_cost):
                return False
            for cond in conditions:
                if (
                    isinstance(cond, Mapping)
                    and cond.get("metric") == "stamina"
                    and cond.get("op") in (">", ">=", "==")
                    and worst_hp > 0
                ):
                    target = cond.get("value")
                    if type(target) is not int or not hud_vision._compare_numeric(stamina - worst_hp, cond["op"], target):
                        return False
        if base_cost > 0:
            for cond in conditions:
                if isinstance(cond, Mapping) and cond.get("metric") == "genki" and cond.get("op") in (">", ">=", "=="):
                    target = cond.get("value")
                    if type(genki_raw) is not int or type(target) is not int:
                        return False
                    if not hud_vision._compare_numeric(max(0, genki_raw - base_cost), cond["op"], target):
                        return False
        return True

    def _is_card_safe_for_hand_room(
        self,
        card: Mapping[str, Any],
        *,
        conditions: Sequence[Mapping[str, Any]],
        hud_values: Mapping[str, Any],
        remaining_card_uses: Optional[int],
        drink_fixed_stamina_cost: int,
        excluded_card_ids: Sequence[int],
        excluded_card_names: Sequence[str],
    ) -> tuple[bool, bool]:
        """校验单张候选卡是否满足腾格安全红线（含 upgraded=None 双态保守交集与高危定制歧义护栏），返回 (是否安全, 是否即时再动)。"""
        ckey = card.get("key")
        if not isinstance(ckey, str) or not ckey.strip():
            return False, False
        cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
        card_ref = cid if type(cid) is int else ckey
        raw_upgraded = card.get("upgraded")
        confirmed_opts = self._confirmed_card_custom_option_list(card)
        cons = self._resolve_card_conservative_traits(card)
        if cons is not None:
            if cons.get("hazard_custom_uncertain"):
                return False, False
            ctraits = cons.get("traits") or {}
            if ctraits.get("adds_to_hand_immediate") or ctraits.get("opens_card_modal_immediate"):
                return False, False
            has_immediate_extra_play = bool(ctraits.get("immediate_extra_play"))
        else:
            traits = self._resolve_card_runtime_traits(card)
            has_immediate_extra_play = bool(
                (traits and traits.get("immediate_extra_play"))
                or (raw_upgraded is True and self.GRANTS_EXTRA_PLAY_OPTION_ID in confirmed_opts)
            )

        if raw_upgraded is False:
            states_to_check: tuple[bool, ...] = (False,)
        elif raw_upgraded is True:
            states_to_check = (True,)
        else:
            semantics = self._get_card_semantics()
            meta = semantics.get_card(cid) if (semantics is not None and type(cid) is int) else None
            if isinstance(meta, Mapping) and isinstance(meta.get("unupgraded_dsl"), Mapping):
                states_to_check = (False, True)
            else:
                states_to_check = (True,)

        if not has_immediate_extra_play and not self._remaining_uses_preserved_after_spare_play(
            conditions, remaining_card_uses,
        ):
            return False, False

        checker = None
        try:
            from extensions.hif import card_semantics as _cs_mod

            checker = getattr(_cs_mod, "is_safe_hand_room_card", None)
        except ImportError:
            checker = None
        if not callable(checker):
            semantics = self._get_card_semantics()
            checker = getattr(semantics, "is_safe_hand_room_card", None) if semantics is not None else None

        for upg_state in states_to_check:
            opts_for_state = confirmed_opts if upg_state else []
            if callable(checker):
                safe = bool(
                    checker(
                        card_ref,
                        upgraded=upg_state,
                        conditions=conditions,
                        hud_values=hud_values,
                        remaining_card_uses=remaining_card_uses,
                        confirmed_custom_options=opts_for_state,
                        drink_fixed_stamina_cost=drink_fixed_stamina_cost,
                        excluded_card_ids=excluded_card_ids,
                        excluded_card_names=excluded_card_names,
                    )
                )
            else:
                safe = self._is_safe_hand_room_card_fallback(
                    card_ref,
                    upgraded=upg_state,
                    conditions=conditions,
                    hud_values=hud_values,
                    remaining_card_uses=remaining_card_uses,
                    confirmed_custom_options=opts_for_state,
                    drink_fixed_stamina_cost=drink_fixed_stamina_cost,
                    excluded_card_ids=excluded_card_ids,
                    excluded_card_names=excluded_card_names,
                )
            if not safe:
                return False, False
        return True, has_immediate_extra_play

    def _conditions_ready_for_hand_room(
        self,
        conditions: Sequence[Mapping[str, Any]],
        hud_snapshot=None,
    ) -> tuple[bool, list[Mapping[str, Any]]]:
        """校验非手牌上限条件全部成立，且手牌上限条件在腾出 1 格后（5->4）能被满足。"""
        if not conditions:
            return True, []
        if self._validate_hud_conditions(conditions):
            return False, []
        non_hand = [c for c in conditions if c.get("metric") != "hand_card_count"]
        hand_conds = [c for c in conditions if c.get("metric") == "hand_card_count"]
        if non_hand and not self._evaluate_hud_conditions(non_hand, hud_snapshot, mode="all"):
            return False, []
        for cond in hand_conds:
            if not hud_vision._compare_numeric(4, cond["op"], cond["value"]):
                return False, []
        return True, non_hand

    def _check_drink_held_for_hand_room(
        self,
        drink_held_checker,
        image,
        drink_names: Sequence[str],
        *,
        is_first_battle: bool,
    ) -> bool:
        checker = drink_held_checker
        if checker is None and image is not None:
            fallback_checker = getattr(self, "_is_any_drink_held_zero_click", None)
            if callable(fallback_checker):
                checker = fallback_checker
        if not callable(checker):
            return False
        try:
            return bool(checker(image, list(drink_names), is_first_battle=is_first_battle))
        except TypeError as exc:
            if "is_first_battle" not in str(exc):
                raise
            return bool(checker(image, list(drink_names)))

    def _pick_hand_room_card(
        self,
        playable: list[dict],
        *,
        turn: Optional[int],
        conditions: Sequence[Mapping[str, Any]],
        hud_values: Mapping[str, Any],
        remaining_card_uses: Optional[int],
        drink_fixed_stamina_cost: int,
        excluded_card_ids: Sequence[int],
        excluded_card_names: Sequence[str],
    ) -> Optional[tuple[dict, bool]]:
        state = getattr(self, "_followups", None)
        final_turn = self._is_confirmed_final_turn()
        ordered = sorted(
            playable,
            key=lambda c: (
                1 if self._is_unconfigured_trouble(c.get("key")) else 0,
                self._full_power_priority(c, turn)[1],
                self._same_key_copy_rank(c),
            ),
        )
        fp_keys = {c.get("key") for c in playable if c.get("key")}
        safe_candidates: list[tuple[int, int, dict, bool]] = []
        for idx, card in enumerate(ordered):
            ckey = card.get("key")
            if not isinstance(ckey, str) or not ckey.strip():
                continue
            if self._is_unconfigured_trouble(ckey):
                continue
            if not self._use_condition_status(ckey, card)[0]:
                continue
            if self.profession == "全力":
                if ckey == "本領発揮+" and {"羽ばたけ！+", "わたしは、風！+"} <= fp_keys:
                    continue
                if ckey == "アイドルになります+" and not (fp_keys & {"羽ばたけ！+", "わたしは、風！+"}):
                    continue
            if state is not None and not self._ordinary_card_allowed(
                state,
                card,
                source_allowed=self._sequence_reserve_allowed,
                confirmed_final_turn=final_turn,
            ):
                continue
            safe, has_immediate_extra_play = self._is_card_safe_for_hand_room(
                card,
                conditions=conditions,
                hud_values=hud_values,
                remaining_card_uses=remaining_card_uses,
                drink_fixed_stamina_cost=drink_fixed_stamina_cost,
                excluded_card_ids=excluded_card_ids,
                excluded_card_names=excluded_card_names,
            )
            if safe:
                safe_candidates.append((0 if has_immediate_extra_play else 1, idx, card, has_immediate_extra_play))
        if not safe_candidates:
            return None
        _, _, best_card, best_extra = min(safe_candidates, key=lambda item: (item[0], item[1]))
        return best_card, best_extra

    def _hud_drink_rule_carryover_active(
        self,
        rule: Mapping[str, Any],
        rule_id: str,
        epoch: int,
        turn: Optional[int],
    ) -> bool:
        """纯 Python 判定定时触发型 HUD 饮料规则是否处于跨回合续喝（零 maa 依赖）。"""
        carry_checker = getattr(self, "_hud_rule_matches_carryover", None)
        if callable(carry_checker):
            return bool(carry_checker(rule, epoch, turn, rule_id=rule_id))
        if type(turn) is not int:
            return False
        max_per_turn = rule.get("max_uses_per_turn")
        if type(max_per_turn) is not int or max_per_turn < 1:
            return False
        trigger = rule.get("trigger", "hud_condition")
        if trigger not in ("first_turn", "remaining_turn"):
            return False
        if trigger == "remaining_turn" and rule.get("turn") is None:
            return False
        carry = getattr(self, "_drink_turn_cap_carryover", None)
        if not isinstance(carry, Mapping):
            return False
        origin = carry.get(rule_id)
        if not (isinstance(origin, tuple) and len(origin) == 2):
            return False
        origin_epoch, origin_turn = origin
        if type(origin_epoch) is not int or type(origin_turn) is not int:
            return False
        if epoch < origin_epoch:
            return False
        if epoch == origin_epoch:
            if turn >= origin_turn:
                return False
            if trigger == "remaining_turn":
                rule_turn = rule.get("turn")
                if not isinstance(rule_turn, int) or isinstance(rule_turn, bool) or rule_turn <= turn:
                    return False
            return True
        rollovers = getattr(self, "_drink_turn_cap_carryover_rollovers", None)
        if isinstance(rollovers, Mapping) and type(rollovers.get(rule_id)) is int:
            origin_rollover = rollovers[rule_id]
        else:
            origin_rollover = origin_epoch
        return (
            turn <= origin_turn
            or int(getattr(self, "_rollover_epoch", 0) or 0) > origin_rollover
        )

    def _select_hand_room_action(
        self,
        identified,
        *,
        image=None,
        hud_snapshot=None,
        full_hand_keys=None,
        full_hand_has_unknown: bool = False,
        drink_held_checker=None,
        is_first_battle: bool = False,
    ) -> Optional[dict[str, Any]]:
        """手牌满 5 张时为显式开启 make_hand_room 的规则选 1 张安全腾格牌；无安全牌返回 None。"""
        if (
            getattr(self, "_paired_card", None) is not None
            or self._is_pull_source_lock_active()
            or getattr(getattr(self, "_followups", None), "active", None) is not None
        ):
            return None
        playable = self._playable_hand_entries(identified)
        if not playable:
            return None

        prev_hud = self.__dict__.get("_hud_snapshot", None)
        had_hud = "_hud_snapshot" in self.__dict__
        prev_fk = self.__dict__.get("_active_full_hand_keys", None)
        prev_fu = self.__dict__.get("_active_full_hand_has_unknown", None)
        if hud_snapshot is not None:
            self._hud_snapshot = hud_snapshot
        if full_hand_keys is not None or full_hand_has_unknown:
            self._active_full_hand_keys = full_hand_keys
            self._active_full_hand_has_unknown = full_hand_has_unknown
        try:
            if self._is_double_window_active():
                return None
            raw_snap = hud_snapshot if hud_snapshot is not None else getattr(self, "_hud_snapshot", None)
            snap = (
                hud_snapshot
                if isinstance(hud_snapshot, hud_vision.BattleHudSnapshot)
                else (
                    hud_vision.BattleHudSnapshot.from_dict(hud_snapshot)
                    if hud_snapshot is not None
                    else self._current_hud_snapshot()
                )
            )
            hand_count = self._resolve_extended_hud_metric("hand_card_count", snap, raw_snap)
            if hand_count != 5:
                return None

            epoch = self._current_decision_epoch()
            turn = snap.remaining_turns if snap.remaining_turns is not None else getattr(self, "_last_turn_count", None)
            used_set = self._make_hand_room_turn_used_set()
            rem_uses = self._resolve_extended_hud_metric("remaining_card_uses", snap, raw_snap)
            hud_values = self._build_hand_room_hud_values(snap, raw_snap)
            fk, has_unk = self._resolve_full_hand_state(
                identified,
                full_hand_keys=full_hand_keys,
                full_hand_has_unknown=True if full_hand_has_unknown else None,
            )

            # 1) 扫描开启 make_hand_room 的编排反向检索规则
            for start_key, ps in self._iter_pull_sources():
                if ps.get("make_hand_room") is not True:
                    continue
                elig = self._pull_source_common_eligible(start_key, ps, playable, fk, has_unk)
                if elig is None:
                    continue
                rule_id = elig["seq_id"]
                if (epoch, turn, rule_id) in used_set:
                    continue
                seq_conds = (getattr(self, "_sequence_conditions", None) or {}).get(elig["source_name"])
                if seq_conds and not self._evaluate_hud_conditions(seq_conds, hud_snapshot, mode="all"):
                    continue
                conds_ok, non_hand_conds = self._conditions_ready_for_hand_room(elig["conditions"], hud_snapshot)
                if not conds_ok:
                    continue
                if not self._check_drink_held_for_hand_room(
                    drink_held_checker, image, elig["drink_names"], is_first_battle=is_first_battle,
                ):
                    continue
                target_ids = [cid for t in elig["targets"] if type(cid := self._card_id_from_key(t)) is int]
                excl_ids = ([elig["source_id"]] if type(elig["source_id"]) is int else []) + target_ids
                excl_names = [elig["source_name"], *elig["targets"]]
                drink_stam = self._drink_fixed_stamina_cost_for_drinks(elig["drink_ids"], elig["drink_names"])
                picked = self._pick_hand_room_card(
                    playable,
                    turn=turn,
                    conditions=[*(seq_conds or ()), *non_hand_conds],
                    hud_values=hud_values,
                    remaining_card_uses=rem_uses,
                    drink_fixed_stamina_cost=drink_stam,
                    excluded_card_ids=excl_ids,
                    excluded_card_names=excl_names,
                )
                if picked is not None:
                    card_item, has_immediate_extra_play = picked
                    mode_tag = "使用数+1" if has_immediate_extra_play else f"本回合剩余{rem_uses}次出牌"
                    reason = f"编排缺起始卡用饮腾空位({mode_tag}, seq={rule_id})"
                    card_text = self._card_label(
                        card_item.get("key"),
                        card_item.get("upgraded"),
                        card_item.get("customized"),
                        card_item.get("custom_count"),
                    )
                    drinks_text = "/".join(f"「{dn}」" for dn in elig["drink_names"])
                    self._hif_log_changed(
                        "hand_room",
                        f"HIF满手腾空位: 为使用饮料{drinks_text}腾出手牌空间，先打出「{card_text}」（{mode_tag}）",
                    )
                    _log_debug(f"HIF满手腾空位详情: 规则={rule_id}, 目标饮={drinks_text}, 先打={card_text}, 原因={reason}")
                    return {
                        "card": card_item,
                        "rule_id": rule_id,
                        "reason": reason,
                        "drink_names": list(elig["drink_names"]),
                    }

            # 2) 扫描开启 make_hand_room 的战斗条件饮料规则
            unavail_checker = getattr(self, "_drinks_unavailable_for_battle", None)
            if callable(unavail_checker):
                if unavail_checker():
                    return None
            elif getattr(self, "_drinks_unavailable", False):
                return None
            drink_rules = getattr(self, "_drink_hud_rules", None) or ()
            hud_attempted = getattr(self, "_drink_hud_attempted", None) or ()
            disabled_drinks = getattr(self, "_drink_disabled_names", None) or set()
            absent_drinks = getattr(self, "_drink_absent_names", None) or set()
            used_counts = getattr(self, "_drink_used_counts", None) or {}
            limit_checker = getattr(self, "_battle_drink_limit_reached", None)
            battle_num = 1 if is_first_battle else getattr(self, "hif_battle_number", None)
            regular_drink_rules: list[tuple[int, Mapping[str, Any], str, str]] = []
            carry_drink_rules: list[tuple[int, Mapping[str, Any], str, str]] = []
            ft_checker = getattr(self, "_is_hud_first_turn", None)
            for idx, rule in enumerate(drink_rules):
                if not isinstance(rule, Mapping) or rule.get("make_hand_room") is not True:
                    continue
                dname = rule.get("name") or rule.get("drink_name")
                if not isinstance(dname, str) or not dname.strip():
                    did = rule.get("drink_id")
                    dname = self._drink_id_map().get(did) if type(did) is int else None
                if not isinstance(dname, str) or not dname.strip():
                    continue
                dname = dname.strip()
                rule_id = str(rule.get("id") or f"hud_drink_{idx}_{dname}")
                trigger = rule.get("trigger", "hud_condition")
                if trigger == "first_turn":
                    is_ft = (
                        turn is not None and bool(ft_checker(turn))
                        if callable(ft_checker)
                        else turn in (9, 12)
                    )
                    if is_ft:
                        regular_drink_rules.append((idx, rule, dname, rule_id))
                    elif self._hud_drink_rule_carryover_active(rule, rule_id, epoch, turn):
                        carry_drink_rules.append((idx, rule, dname, rule_id))
                elif trigger == "remaining_turn" and rule.get("turn") is not None:
                    if rule.get("turn") == turn:
                        regular_drink_rules.append((idx, rule, dname, rule_id))
                    elif self._hud_drink_rule_carryover_active(rule, rule_id, epoch, turn):
                        carry_drink_rules.append((idx, rule, dname, rule_id))
                else:
                    regular_drink_rules.append((idx, rule, dname, rule_id))
            for _idx, rule, dname, rule_id in (*regular_drink_rules, *carry_drink_rules):
                if (epoch, turn, rule_id) in used_set or (epoch, turn, rule_id) in hud_attempted:
                    continue
                max_per_turn = rule.get("max_uses_per_turn")
                if type(max_per_turn) is int and max_per_turn >= 1:
                    turn_uses_key = getattr(self, "_drink_rule_turn_key", None)
                    turn_uses_map = getattr(self, "_drink_rule_turn_uses", None) or {}
                    if turn_uses_key == (epoch, turn) and int(turn_uses_map.get(rule_id, 0) or 0) >= max_per_turn:
                        continue
                first_en = bool(rule.get("first_battle_enabled", True))
                second_en = bool(rule.get("second_battle_enabled", True))
                if battle_num == 1 and not first_en:
                    continue
                if battle_num == 2 and not second_en:
                    continue
                if battle_num is None and not (first_en and second_en):
                    continue
                if dname in disabled_drinks or dname in absent_drinks:
                    continue
                if callable(limit_checker) and limit_checker(dname):
                    continue
                rule_limit = rule.get("first_battle_max_uses", -1)
                if battle_num != 2 and type(rule_limit) is int and rule_limit >= 0 and used_counts.get(dname, 0) >= rule_limit:
                    continue
                conds_ok, non_hand_conds = self._conditions_ready_for_hand_room(rule.get("conditions") or (), hud_snapshot)
                if not conds_ok:
                    continue
                hc_ids = rule.get("hand_contains_card_ids") or ()
                hc_names = rule.get("hand_contains_card_names") or ()
                he_ids = rule.get("hand_excludes_card_ids") or ()
                he_names = rule.get("hand_excludes_card_names") or ()
                if (hc_ids or hc_names) and not self._hand_contains_any(playable, hc_ids, hc_names):
                    continue
                if (he_ids or he_names) and not self._hand_excludes_all(fk, has_unk, he_ids, he_names):
                    continue
                min_playable = rule.get("min_playable_cards")
                if type(min_playable) is int and min_playable >= 1 and (len(playable) - 1) < min_playable:
                    continue
                if not self._check_drink_held_for_hand_room(
                    drink_held_checker, image, (dname,), is_first_battle=is_first_battle,
                ):
                    continue
                ret_ids = rule.get("retrieve_card_ids") or ()
                ret_names = rule.get("retrieve_card_names") or ()
                excl_ids = [cid for cid in (*hc_ids, *ret_ids) if type(cid) is int and cid > 0]
                excl_names = [n for n in (*hc_names, *ret_names) if isinstance(n, str) and n.strip()]
                did_list = [rule["drink_id"]] if type(rule.get("drink_id")) is int else []
                drink_stam = self._drink_fixed_stamina_cost_for_drinks(did_list, (dname,))
                picked = self._pick_hand_room_card(
                    playable,
                    turn=turn,
                    conditions=non_hand_conds,
                    hud_values=hud_values,
                    remaining_card_uses=rem_uses,
                    drink_fixed_stamina_cost=drink_stam,
                    excluded_card_ids=excl_ids,
                    excluded_card_names=excl_names,
                )
                if picked is not None:
                    card_item, has_immediate_extra_play = picked
                    mode_tag = "使用数+1" if has_immediate_extra_play else f"本回合剩余{rem_uses}次出牌"
                    reason = f"条件用饮腾空位({mode_tag}, rule={rule_id})"
                    card_text = self._card_label(
                        card_item.get("key"),
                        card_item.get("upgraded"),
                        card_item.get("customized"),
                        card_item.get("custom_count"),
                    )
                    self._hif_log_changed(
                        "hand_room",
                        f"HIF满手腾空位: 为使用饮料「{dname}」腾出手牌空间，先打出「{card_text}」（{mode_tag}）",
                    )
                    _log_debug(f"HIF满手腾空位详情: 规则={rule_id}, 目标饮={dname}, 先打={card_text}, 原因={reason}")
                    return {
                        "card": card_item,
                        "rule_id": rule_id,
                        "reason": reason,
                        "drink_names": [dname],
                    }
            return None
        finally:
            if had_hud:
                self._hud_snapshot = prev_hud
            else:
                self.__dict__.pop("_hud_snapshot", None)
            self._active_full_hand_keys = prev_fk
            self._active_full_hand_has_unknown = prev_fu

    @staticmethod
    def _card_matches_custom_filter(card: Optional[dict], custom_filter: str) -> bool:
        if not custom_filter or custom_filter == "any":
            return True
        if not isinstance(card, Mapping):
            return False
        if custom_filter == "customized":
            return card.get("customized") is True
        if custom_filter == "uncustomized":
            return card.get("customized") is False
        return False

    def _card_rule_matches_variant(
        self,
        rule: dict,
        card: Optional[dict],
        registry_entry: Optional[dict] = None,
    ) -> bool:
        """校验 card_rules 单条规则的定制变体筛选条件；未知/不确定时严格 Fail-Safe 返回 False。"""
        if not isinstance(rule, Mapping):
            return False
        custom_filter = rule.get("custom_filter") or "any"
        min_count = rule.get("min_custom_count")
        req_opts = rule.get("custom_option_ids") or ()
        if custom_filter == "any" and min_count is None and not req_opts:
            return True
        if not isinstance(card, Mapping):
            return False
        if not self._card_matches_custom_filter(card, custom_filter):
            return False
        if type(min_count) is int and min_count >= 1:
            if card.get("customized") is False:
                return False
            if self._custom_count_value(card.get("custom_count")) < min_count:
                return False
        if req_opts:
            confirmed_opts, _, _ = self._confirmed_card_custom_options(card, registry_entry)
            if not all(oid in confirmed_opts for oid in req_opts):
                return False
        return True

    def _sequence_custom_filter(self, source_key: Optional[str], role: str) -> str:
        if not source_key:
            return "any"
        field = f"{role}_custom_filter"
        state = getattr(self, "_followups", None)
        if state is not None and isinstance(state.rules.get(source_key), Mapping):
            val = state.rules[source_key].get(field)
            if val in self.VALID_CUSTOM_FILTERS:
                return val
        seq_rule = (getattr(self, "_sequences", None) or {}).get(source_key)
        if isinstance(seq_rule, Mapping):
            val = seq_rule.get(field)
            if val in self.VALID_CUSTOM_FILTERS:
                return val
        stored = (getattr(self, "_sequence_custom_filters", None) or {}).get(source_key)
        if isinstance(stored, Mapping):
            val = stored.get(role)
            if val in self.VALID_CUSTOM_FILTERS:
                return val
        return "any"

    @staticmethod
    def _card_semantics_module():
        try:
            from extensions.hif import card_semantics as _cs_mod

            return _cs_mod
        except ImportError:
            return None

    def _hazard_custom_option_ids(self) -> frozenset[int]:
        cs_mod = self._card_semantics_module()
        ext = getattr(cs_mod, "HAZARD_CUSTOM_OPTION_IDS", None) if cs_mod is not None else None
        if isinstance(ext, (set, frozenset)) and ext:
            return frozenset(ext)
        return self.HAZARD_CUSTOM_OPTION_IDS

    def _card_custom_hazard_uncertain(
        self,
        card: Optional[Mapping[str, Any]],
        *,
        card_id: Optional[int],
        avail_customs: set[int],
        force_customized: bool = False,
    ) -> bool:
        """检查 6 项高危定制 {37,42,43,89,93,94} 的未确证歧义（含注册表多变体、已定制层数完整性与计划定制）。"""
        if not isinstance(card, Mapping) or card_id is None:
            return False
        if card.get("upgraded") is False or card.get("customized") is False:
            return False
        hazard_ids = self._hazard_custom_option_ids()
        avail_hazards = avail_customs & hazard_ids
        if not avail_hazards:
            return False
        card_count = self._custom_count_value(card.get("custom_count"))
        direct_counts = self._extract_option_counts(card.get("custom_option_ids"))
        if direct_counts:
            if card_count > 0 and sum(direct_counts.values()) < card_count:
                return True
            return False
        planned_opts = (getattr(self, "_planned_custom_opts", None) or {}).get(card_id) or set()
        effective_customized = True if force_customized else card.get("customized")
        inferred_customized = effective_customized is True or (
            effective_customized is None and card_count > 0
        )
        entry = self._get_card_registry_entry(card, card_id=card_id)
        variants = [v for v in (entry.get("variants") or ()) if isinstance(v, Mapping)] if isinstance(entry, Mapping) else []
        if variants:
            if effective_customized is None and not inferred_customized and entry.get("uncustomized_possible", True):
                if avail_hazards & planned_opts:
                    return True
                for variant in variants:
                    v_opts = self._extract_option_id_set(variant.get("options"))
                    if not v_opts or (v_opts & avail_hazards):
                        return True
                return False
            if card_count > 0:
                matched = [v for v in variants if v.get("count") == card_count]
                if not matched:
                    matched = [v for v in variants if v.get("count") is None]
            else:
                matched = variants
            if not matched:
                return inferred_customized or bool(avail_hazards & planned_opts)
            opt_sets = [self._extract_option_id_set(v.get("options")) for v in matched]
            if any(not s for s in opt_sets):
                return True
            any_hazard = any(bool(s & avail_hazards) for s in opt_sets)
            if not any_hazard:
                return False
            # 多变体不一致且任一变体含高危定制 -> 歧义阻断；若全变体一致含同一高危项，则已进入 confirmed_opts 由有效特性拦截。
            all_identical = all(s == opt_sets[0] for s in opt_sets)
            return not all_identical
        if inferred_customized:
            return True
        return bool(effective_customized is None and (avail_hazards & planned_opts))

    def _single_state_effective_traits_fallback(
        self,
        semantics,
        cid: int,
        meta: Mapping[str, Any],
        *,
        upgraded: bool,
        confirmed_opt_list: Sequence[int],
    ) -> dict[str, Any]:
        """单态（upgraded=True/False）特性的本地协议对齐补全（当 card_semantics 尚未包含 v2 新函数时兜底）。"""
        applied_list = list(confirmed_opt_list) if (upgraded and confirmed_opt_list) else []
        raw_traits = semantics.resolve_effective_traits(cid, applied_list or None, upgraded=upgraded)
        traits = dict(raw_traits) if isinstance(raw_traits, Mapping) else {}
        active_dsl = (
            meta["unupgraded_dsl"]
            if (not upgraded and isinstance(meta.get("unupgraded_dsl"), Mapping))
            else (meta.get("dsl") or {})
        )
        conditions_str = str(active_dsl.get("conditions") or "")
        cost_str = str(active_dsl.get("cost") or "")
        actions_str = str(active_dsl.get("actions") or "")
        effects_str = str(active_dsl.get("effects") or "")
        ae_str = f"{actions_str}\n{effects_str}"
        imm_actions = self._strip_at_blocks_local(actions_str)
        opt_counts = Counter(oid for oid in applied_list if type(oid) is int and oid > 0)

        # 剩余固定资源消耗重算（opt#31–35/104 归 0 时同步重算 resource_buff_cost / timing_sensitive / tier）
        res_costs: dict[str, int] = {}
        for pattern, metric_key in self._RESOURCE_COST_TOKENS:
            total = sum(int(m) for m in pattern.findall(cost_str))
            if total > 0:
                res_costs[metric_key] = total
        for oid, (metric_key, delta) in self._RESOURCE_COST_REDUCTION_OPTIONS.items():
            if oid in opt_counts and metric_key in res_costs:
                rem = res_costs[metric_key] - delta * opt_counts[oid]
                if rem > 0:
                    res_costs[metric_key] = rem
                else:
                    res_costs.pop(metric_key, None)
        if upgraded and opt_counts and traits.get("resource_buff_cost") and not res_costs:
            traits["resource_buff_cost"] = False
            # 重新评估 compression_timing_sensitive（除去已归 0 的资源消耗后是否仍有其他时机敏感因素）
            has_other_ts = bool(
                traits.get("double_next_card")
                or traits.get("extra_turn")
                or traits.get("stance_change") is not None
                or traits.get("retain_hold")
                or self._EXCHANGE_HAND_RE.search(ae_str)
                or self._HEAVY_DEBUFF_RE.search(ae_str)
                or re.search(r"\bturnsRemaining\s*(?:==|<=|<)\s*\d+", f"{conditions_str}\n{imm_actions}")
                or re.search(r"\bdelay:(?:[2-9]|\d{2,})\b", actions_str)
                or re.search(r"target:this\s*\{[^}]*\bg\.(?:score|scoreTimes)\b", ae_str)
                or re.search(r"\bgenki/=2\b", ae_str)
                or re.search(
                    r"score\+=(?:genki|goodImpressionTurns|consumedGenki|cumulativeFullPowerCharge"
                    r"|motivation|enthusiasm|concentration|goodConditionTurns)\*([0-9.]+)",
                    imm_actions,
                )
                and any(
                    float(m) >= 2.5
                    for m in re.findall(
                        r"score\+=(?:genki|goodImpressionTurns|consumedGenki|cumulativeFullPowerCharge"
                        r"|motivation|enthusiasm|concentration|goodConditionTurns)\*([0-9.]+)",
                        imm_actions,
                    )
                )
                or re.search(
                    r"\bset(?:Score|GoodImpressionTurnsEffect|GoodImpressionTurns"
                    r"|Enthusiasm|FullPowerCharge)Buff\([^,)]+,\s*[1-5]\s*\)",
                    actions_str,
                )
            )
            traits["compression_timing_sensitive"] = has_other_ts

        adds_to_hand = bool(self._HAND_ADD_IMMEDIATE_RE.search(imm_actions))
        adds_random_hand = bool(self._ADD_RANDOM_TO_HAND_RE.search(imm_actions))
        opens_modal = bool(self._MODAL_IMMEDIATE_RE.search(imm_actions))
        exchange_hand = bool(self._EXCHANGE_HAND_RE.search(ae_str))
        heavy_debuff = bool(self._HEAVY_DEBUFF_RE.search(ae_str))
        adds_sleepy = bool(self._ADDS_SLEEPY_RE.search(ae_str))
        if upgraded and opt_counts:
            for oid in opt_counts:
                opt_meta = semantics.get_customization(oid)
                if not isinstance(opt_meta, Mapping):
                    continue
                opt_act = self._strip_at_blocks_local(str((opt_meta.get("dsl") or {}).get("actions") or ""))
                if self._HAND_ADD_IMMEDIATE_RE.search(opt_act):
                    adds_to_hand = True
                if self._ADD_RANDOM_TO_HAND_RE.search(opt_act):
                    adds_random_hand = True
                if self._MODAL_IMMEDIATE_RE.search(opt_act):
                    opens_modal = True

        # 补齐高倍率（>=2.5）与嵌套花括号限时爆发窗口卡进 timing_sensitive
        high_mult_burst = False
        for m_mult, m_mul_eq in self._HIGH_MULT_OR_BURST_RE.findall(imm_actions):
            if m_mult and float(m_mult) >= 2.5:
                high_mult_burst = True
                break
            if m_mul_eq and float(m_mul_eq) >= 1.5:
                high_mult_burst = True
                break
        if high_mult_burst or self._TIMED_NESTED_BURST_RE.search(actions_str):
            traits["compression_timing_sensitive"] = True

        # 计算即时进手牌张数
        draw_cnt = 0
        for raw_n in self._DRAW_CARD_COUNT_RE.findall(imm_actions):
            draw_cnt += int(raw_n) if raw_n else 1
        if self._ADD_OR_MOVE_HAND_RE.search(imm_actions):
            draw_cnt += len(self._ADD_OR_MOVE_HAND_RE.findall(imm_actions))

        card_type = str(meta.get("type") or "")
        rarity = str(meta.get("rarity") or "")
        eff_base = int(traits.get("effective_base_cost", traits.get("base_cost_value", 0)) or 0)
        eff_stam = int(traits.get("effective_direct_stamina_cost", traits.get("direct_stamina_cost_value", 0)) or 0)
        if not traits.get("has_limit"):
            eff_tier = "none"
        elif (
            card_type == "trouble"
            or rarity == "T"
            or traits.get("consumes_all_resource")
            or traits.get("consumes_all_genki")
            or traits.get("adds_deck_cards")
            or heavy_debuff
            or eff_stam >= 4
            or eff_base >= 8
        ):
            eff_tier = "risky"
        elif traits.get("compression_timing_sensitive"):
            eff_tier = "timing_sensitive"
        elif traits.get("immediate_extra_play"):
            eff_tier = "safe_free"
        else:
            eff_tier = "safe_normal"

        traits.update({
            "adds_to_hand_immediate": adds_to_hand,
            "adds_random_card_to_hand": adds_random_hand,
            "opens_card_modal_immediate": opens_modal,
            "exchange_hand": exchange_hand,
            "heavy_debuff": heavy_debuff,
            "adds_sleepy": adds_sleepy,
            "compression_tier": eff_tier,
            "fixed_resource_costs": res_costs,
            "immediate_draw_count": draw_cnt,
            "card_id": cid,
            "card_type": card_type,
            "rarity": rarity,
        })
        return traits

    def _resolve_card_conservative_traits(
        self,
        card: Optional[Mapping[str, Any]],
        *,
        key_fallback: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """解析保守双态交集特性（优先委派 card_semantics.resolve_conservative_traits，缺失时本地协议对齐兜底）。"""
        semantics = self._get_card_semantics()
        if semantics is None:
            return None
        key = card.get("key") if isinstance(card, Mapping) else key_fallback
        cid = card.get("card_id") if (isinstance(card, Mapping) and type(card.get("card_id")) is int) else None
        if cid is None:
            cid = self._card_id_from_key(key)
        if cid is None:
            return None
        meta = semantics.get_card(cid)
        if not isinstance(meta, Mapping):
            return None
        avail_customs = set(meta.get("availableCustomizations") or ())
        raw_upgraded = card.get("upgraded") if isinstance(card, Mapping) else True
        if raw_upgraded not in (True, False, None):
            raw_upgraded = None
        raw_customized = card.get("customized") if isinstance(card, Mapping) else None
        confirmed_opts_set, c2_known, _ = self._confirmed_card_custom_options(card)
        confirmed_opt_list = self._confirmed_card_custom_option_list(card)
        planned_opts = (getattr(self, "_planned_custom_opts", None) or {}).get(cid) or set()
        reg_hazard_uncertain = self._card_custom_hazard_uncertain(card, card_id=cid, avail_customs=avail_customs)
        passed_confirmed = confirmed_opt_list if (c2_known or confirmed_opt_list) else None

        cs_mod = self._card_semantics_module()
        ext_fn = getattr(semantics, "resolve_conservative_traits", None)
        if not callable(ext_fn) and cs_mod is not None:
            ext_fn = getattr(cs_mod, "resolve_conservative_traits", None)
        card_count = self._custom_count_value(card.get("custom_count")) if isinstance(card, Mapping) else 0
        card_ref: Any = {"card_id": cid, "custom_count": card_count} if card_count > 0 else cid
        if callable(ext_fn):
            try:
                res = ext_fn(
                    card_ref,
                    upgraded=raw_upgraded,
                    customized=raw_customized,
                    confirmed_custom_options=passed_confirmed,
                    planned_custom_options=sorted(planned_opts) if planned_opts else None,
                    custom_options_ambiguous=reg_hazard_uncertain,
                )
            except TypeError:
                try:
                    res = ext_fn(
                        card_ref,
                        upgraded=raw_upgraded,
                        customized=raw_customized,
                        confirmed_custom_options=passed_confirmed,
                        planned_custom_options=sorted(planned_opts) if planned_opts else None,
                    )
                except TypeError:
                    res = None
            if isinstance(res, Mapping) and isinstance(res.get("traits"), Mapping):
                out = dict(res)
                out["traits"] = dict(res["traits"])
                out["hazard_custom_uncertain"] = bool(res.get("hazard_custom_uncertain")) or reg_hazard_uncertain
                out["card_id"] = cid
                out["card_type"] = meta.get("type")
                out["rarity"] = meta.get("rarity")
                out["available_customizations"] = avail_customs
                return out

        has_unupg = isinstance(meta.get("unupgraded_dsl"), Mapping)
        if raw_upgraded is False:
            t = self._single_state_effective_traits_fallback(
                semantics, cid, meta, upgraded=False, confirmed_opt_list=(),
            )
            merged_traits = t
            res_costs = dict(t["fixed_resource_costs"])
            draw_cnt = int(t["immediate_draw_count"])
            eff_tier = str(t["compression_tier"])
        elif raw_upgraded is True or not has_unupg:
            t = self._single_state_effective_traits_fallback(
                semantics, cid, meta, upgraded=True, confirmed_opt_list=confirmed_opt_list,
            )
            merged_traits = t
            res_costs = dict(t["fixed_resource_costs"])
            draw_cnt = int(t["immediate_draw_count"])
            eff_tier = str(t["compression_tier"])
        else:
            t_false = self._single_state_effective_traits_fallback(
                semantics, cid, meta, upgraded=False, confirmed_opt_list=(),
            )
            t_true = self._single_state_effective_traits_fallback(
                semantics, cid, meta, upgraded=True, confirmed_opt_list=confirmed_opt_list,
            )
            merged_traits = dict(t_true)
            # 保守双态交集：有利属性取 AND，风险/限制属性取 OR，费用/抽牌取 max，tier 取更严
            merged_traits["immediate_extra_play"] = bool(
                t_false.get("immediate_extra_play") and t_true.get("immediate_extra_play")
            )
            merged_traits["has_limit"] = bool(t_false.get("has_limit") and t_true.get("has_limit"))
            for risk_key in (
                "adds_to_hand_immediate",
                "adds_random_card_to_hand",
                "opens_card_modal_immediate",
                "compression_timing_sensitive",
                "adds_deck_cards",
                "consumes_all_resource",
                "consumes_all_genki",
                "double_next_card",
                "extra_turn",
                "retain_hold",
                "exchange_hand",
                "heavy_debuff",
                "adds_sleepy",
                "resource_buff_cost",
            ):
                merged_traits[risk_key] = bool(t_false.get(risk_key) or t_true.get(risk_key))
            merged_traits["stance_change"] = t_true.get("stance_change") or t_false.get("stance_change")
            merged_traits["effective_base_cost"] = max(
                int(t_false.get("effective_base_cost", 0) or 0),
                int(t_true.get("effective_base_cost", 0) or 0),
            )
            merged_traits["effective_direct_stamina_cost"] = max(
                int(t_false.get("effective_direct_stamina_cost", 0) or 0),
                int(t_true.get("effective_direct_stamina_cost", 0) or 0),
            )
            merged_traits["base_cost_value"] = max(
                int(t_false.get("base_cost_value", 0) or 0),
                int(t_true.get("base_cost_value", 0) or 0),
            )
            merged_traits["direct_stamina_cost_value"] = max(
                int(t_false.get("direct_stamina_cost_value", 0) or 0),
                int(t_true.get("direct_stamina_cost_value", 0) or 0),
            )
            res_costs = {}
            for mkey in set(t_false["fixed_resource_costs"]) | set(t_true["fixed_resource_costs"]):
                res_costs[mkey] = max(
                    int(t_false["fixed_resource_costs"].get(mkey, 0) or 0),
                    int(t_true["fixed_resource_costs"].get(mkey, 0) or 0),
                )
            draw_cnt = max(int(t_false["immediate_draw_count"]), int(t_true["immediate_draw_count"]))
            tf_tier = str(t_false.get("compression_tier") or "none")
            tt_tier = str(t_true.get("compression_tier") or "none")
            eff_tier = (
                tf_tier
                if self._STRICT_TIER_RANK.get(tf_tier, 2) >= self._STRICT_TIER_RANK.get(tt_tier, 2)
                else tt_tier
            )
            if eff_tier == "safe_free" and not merged_traits["immediate_extra_play"]:
                eff_tier = "safe_normal"
            if merged_traits["compression_timing_sensitive"] and eff_tier in ("safe_free", "safe_normal"):
                eff_tier = "timing_sensitive"
            if not merged_traits["has_limit"] and eff_tier in ("safe_free", "safe_normal"):
                eff_tier = "none"
            merged_traits["compression_tier"] = eff_tier
            merged_traits["fixed_resource_costs"] = res_costs
            merged_traits["immediate_draw_count"] = draw_cnt

        return {
            "traits": merged_traits,
            "hazard_custom_uncertain": reg_hazard_uncertain,
            "fixed_resource_costs": res_costs,
            "immediate_draw_count": draw_cnt,
            "effective_tier": eff_tier,
            "card_id": cid,
            "card_type": meta.get("type"),
            "rarity": meta.get("rarity"),
            "available_customizations": avail_customs,
            "confirmed_custom_options": confirmed_opts_set,
        }

    def _is_safe_extra_play_card(self, card: Mapping[str, Any]) -> bool:
        """L2a 安全再动判定：优先调用 card_semantics.is_safe_extra_play_card，并叠加注册表高危定制与体力护栏。"""
        semantics = self._get_card_semantics()
        if semantics is None or not isinstance(card, Mapping):
            return False
        ckey = card.get("key")
        cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
        if cid is None:
            return False
        meta = semantics.get_card(cid)
        if not isinstance(meta, Mapping):
            return False
        avail_customs = set(meta.get("availableCustomizations") or ())
        if self._card_custom_hazard_uncertain(card, card_id=cid, avail_customs=avail_customs):
            return False
        cons = self._resolve_card_conservative_traits(card)
        if cons is None or cons.get("hazard_custom_uncertain"):
            return False
        ctraits = cons.get("traits") or {}
        if not self._compression_stamina_safe(ctraits):
            return False

        raw_upgraded = card.get("upgraded") if card.get("upgraded") in (True, False, None) else None
        raw_customized = card.get("customized")
        _, c2_known, _ = self._confirmed_card_custom_options(card)
        confirmed_opt_list = self._confirmed_card_custom_option_list(card)
        passed_confirmed = confirmed_opt_list if (c2_known or confirmed_opt_list) else None
        planned_opts = (getattr(self, "_planned_custom_opts", None) or {}).get(cid) or set()
        extra_icon = True if (card.get("extra_play_icon") is True or card.get("extra_play_diamond") is True) else None

        cs_mod = self._card_semantics_module()
        ext_fn = getattr(semantics, "is_safe_extra_play_card", None)
        if not callable(ext_fn) and cs_mod is not None:
            ext_fn = getattr(cs_mod, "is_safe_extra_play_card", None)
        card_count = self._custom_count_value(card.get("custom_count"))
        card_ref: Any = {"card_id": cid, "custom_count": card_count} if card_count > 0 else cid
        if callable(ext_fn):
            try:
                return bool(
                    ext_fn(
                        card_ref,
                        upgraded=raw_upgraded,
                        customized=raw_customized,
                        confirmed_custom_options=passed_confirmed,
                        planned_custom_options=sorted(planned_opts) if planned_opts else None,
                        extra_play_icon=extra_icon,
                        custom_options_ambiguous=False,
                    )
                )
            except TypeError:
                try:
                    return bool(
                        ext_fn(
                            card_ref,
                            upgraded=raw_upgraded,
                            customized=raw_customized,
                            confirmed_custom_options=passed_confirmed,
                            planned_custom_options=sorted(planned_opts) if planned_opts else None,
                            extra_play_icon=extra_icon,
                        )
                    )
                except TypeError:
                    pass

        if meta.get("type") == "trouble" or meta.get("rarity") == "T":
            return False
        if cons.get("fixed_resource_costs") or ctraits.get("resource_buff_cost"):
            return False
        if ctraits.get("compression_timing_sensitive") or cons.get("effective_tier") in ("risky", "timing_sensitive"):
            return False
        if (
            int(ctraits.get("effective_direct_stamina_cost", 0) or 0) >= 4
            or int(ctraits.get("effective_base_cost", 0) or 0) >= 8
        ):
            return False
        if (
            ctraits.get("double_next_card")
            or ctraits.get("extra_turn")
            or ctraits.get("stance_change") is not None
            or ctraits.get("retain_hold")
            or ctraits.get("adds_deck_cards")
            or ctraits.get("consumes_all_resource")
            or ctraits.get("consumes_all_genki")
            or ctraits.get("exchange_hand")
            or ctraits.get("heavy_debuff")
            or ctraits.get("opens_card_modal_immediate")
            or ctraits.get("adds_random_card_to_hand")
        ):
            return False
        if ctraits.get("immediate_extra_play"):
            return True
        if extra_icon is True:
            is_delayed_trap = bool(ctraits.get("extra_play") and not ctraits.get("immediate_extra_play"))
            if (
                raw_upgraded is not False
                and raw_customized is not False
                and self.GRANTS_EXTRA_PLAY_OPTION_ID in avail_customs
                and not is_delayed_trap
            ):
                # 非原生即时再动卡借视觉 [+1]（opt#38）解锁即证明已定制；遮挡态 customized=None 须按已定制复核高危定制。
                if (avail_customs & self._hazard_custom_option_ids()) and self._card_custom_hazard_uncertain(
                    card, card_id=cid, avail_customs=avail_customs, force_customized=True,
                ):
                    return False
                return True
        return False

    def _is_safe_compression_card(self, card: Mapping[str, Any]) -> bool:
        """L2b 安全限 1 回压缩判定：优先调用 card_semantics.is_safe_compression_card，叠加高危定制与动态体力护栏。"""
        semantics = self._get_card_semantics()
        if semantics is None or not isinstance(card, Mapping):
            return False
        ckey = card.get("key")
        cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
        if cid is None:
            return False
        meta = semantics.get_card(cid)
        if not isinstance(meta, Mapping):
            return False
        avail_customs = set(meta.get("availableCustomizations") or ())
        if self._card_custom_hazard_uncertain(card, card_id=cid, avail_customs=avail_customs):
            return False
        cons = self._resolve_card_conservative_traits(card)
        if cons is None or cons.get("hazard_custom_uncertain"):
            return False
        ctraits = cons.get("traits") or {}
        if not self._compression_stamina_safe(ctraits):
            return False

        raw_upgraded = card.get("upgraded") if card.get("upgraded") in (True, False, None) else None
        raw_customized = card.get("customized")
        _, c2_known, _ = self._confirmed_card_custom_options(card)
        confirmed_opt_list = self._confirmed_card_custom_option_list(card)
        passed_confirmed = confirmed_opt_list if (c2_known or confirmed_opt_list) else None
        planned_opts = (getattr(self, "_planned_custom_opts", None) or {}).get(cid) or set()

        cs_mod = self._card_semantics_module()
        ext_fn = getattr(semantics, "is_safe_compression_card", None)
        if not callable(ext_fn) and cs_mod is not None:
            ext_fn = getattr(cs_mod, "is_safe_compression_card", None)
        card_count = self._custom_count_value(card.get("custom_count"))
        card_ref: Any = {"card_id": cid, "custom_count": card_count} if card_count > 0 else cid
        if callable(ext_fn):
            try:
                return bool(
                    ext_fn(
                        card_ref,
                        upgraded=raw_upgraded,
                        customized=raw_customized,
                        confirmed_custom_options=passed_confirmed,
                        planned_custom_options=sorted(planned_opts) if planned_opts else None,
                        custom_options_ambiguous=False,
                    )
                )
            except TypeError:
                try:
                    return bool(
                        ext_fn(
                            card_ref,
                            upgraded=raw_upgraded,
                            customized=raw_customized,
                            confirmed_custom_options=passed_confirmed,
                            planned_custom_options=sorted(planned_opts) if planned_opts else None,
                        )
                    )
                except TypeError:
                    pass

        if not ctraits.get("has_limit"):
            return False
        if meta.get("type") == "trouble" or meta.get("rarity") == "T":
            return False
        if ctraits.get("compression_timing_sensitive"):
            return False
        if cons.get("effective_tier") not in ("safe_free", "safe_normal"):
            return False
        if (
            ctraits.get("opens_card_modal_immediate")
            or ctraits.get("adds_random_card_to_hand")
            or ctraits.get("adds_deck_cards")
            or ctraits.get("consumes_all_resource")
            or ctraits.get("consumes_all_genki")
            or ctraits.get("exchange_hand")
            or ctraits.get("heavy_debuff")
        ):
            return False
        return True

    def _immediate_draw_count(self, card: Mapping[str, Any]) -> int:
        """当回合立即进手牌张数（upgraded=None 取双态 max）。"""
        semantics = self._get_card_semantics()
        if semantics is None or not isinstance(card, Mapping):
            return 0
        ckey = card.get("key")
        cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
        if cid is None:
            return 0
        raw_upgraded = card.get("upgraded") if card.get("upgraded") in (True, False, None) else None
        cs_mod = self._card_semantics_module()
        ext_fn = getattr(semantics, "immediate_draw_count", None)
        if not callable(ext_fn) and cs_mod is not None:
            ext_fn = getattr(cs_mod, "immediate_draw_count", None)
        if callable(ext_fn):
            try:
                val = ext_fn(cid, upgraded=raw_upgraded)
                if type(val) is int and val >= 0:
                    return val
            except TypeError:
                pass
        cons = self._resolve_card_conservative_traits(card)
        if cons is not None and type(cons.get("immediate_draw_count")) is int:
            return max(0, cons["immediate_draw_count"])
        return 0

    def _is_u4_wipe_card(self, card: Mapping[str, Any]) -> bool:
        if not isinstance(card, Mapping):
            return False
        ckey = card.get("key")
        if not ckey:
            return False
        cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
        if cid in self._U4_WIPE_CARD_IDS:
            return True
        cons = self._resolve_card_conservative_traits(card)
        if cons is not None:
            tr = cons.get("traits") or {}
            return bool(tr.get("consumes_all_resource") or tr.get("consumes_all_genki"))
        return False

    @classmethod
    def _normalize_pointer_local(cls, pointer_state: Optional[str]) -> Optional[str]:
        if not isinstance(pointer_state, str):
            return None
        cleaned = "".join(unicodedata.normalize("NFKC", pointer_state).split())
        if not cleaned:
            return None
        aliases = {
            "全力": "full_power",
            "fullpower": "full_power",
            "fullpower2": "full_power",
            "full_power": "full_power",
            "強気": "strong",
            "強気2": "strong",
            "strength": "strong",
            "strength2": "strong",
            "strong": "strong",
            "strong2": "strong",
            "温存": "preservation",
            "温存2": "preservation",
            "preservation": "preservation",
            "preservation2": "preservation",
            "のんびり": "leisure",
            "leisure": "leisure",
        }
        return aliases.get(cleaned) or aliases.get(cleaned.lower())

    def _card_type_for_log(self, card: Mapping[str, Any], meta: Optional[Mapping[str, Any]] = None) -> str:
        ctype = str((meta or {}).get("card_type") or "")
        if not ctype:
            ckey = card.get("key")
            if isinstance(ckey, str) and ckey:
                ctype = str((getattr(self, "_hif_card_types", None) or {}).get(self._hif_card_name(ckey)) or "")
        return self._CARD_TYPE_ZH.get(ctype, "未知类型")

    def _unconfigured_card_rank_with_meta(
        self,
        card: Mapping[str, Any],
        *,
        remaining_turns: Optional[int],
        is_confirmed_final_turn: bool,
        remaining_card_uses: int,
        has_other_playable: bool,
        preferred_type: str,
        prefer_upgraded: bool,
        is_late_phase: bool,
        double_window_active: bool = False,
    ) -> tuple[tuple, dict[str, Any]]:
        """L4 未配置卡 U1–U4 透明分层排序键与因果元数据（优先调用 card_semantics.evaluate_unconfigured_card）。"""
        ckey = card.get("key") if isinstance(card, Mapping) else None
        raw_upgraded = card.get("upgraded") if isinstance(card, Mapping) else None
        if raw_upgraded not in (True, False, None):
            raw_upgraded = None
        prefer_custom = bool(getattr(self, "prefer_customized", True))
        raw_customized = card.get("customized") if (isinstance(card, Mapping) and prefer_custom) else None
        raw_custom_cnt = (
            self._custom_count_value(card.get("custom_count"))
            if (isinstance(card, Mapping) and prefer_custom)
            else 0
        )
        extra_icon = (
            True
            if (isinstance(card, Mapping) and (card.get("extra_play_icon") is True or card.get("extra_play_diamond") is True))
            else None
        )
        ptr_raw = getattr(self, "_active_pointer_state", None)
        norm_ptr = self._normalize_pointer_local(ptr_raw)
        is_late_or_fp = bool(is_late_phase or norm_ptr == "full_power")
        semantics = self._get_card_semantics()
        cid = None
        meta = None
        if semantics is not None and isinstance(card, Mapping):
            cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
            if cid is not None:
                meta = semantics.get_card(cid)
        if cid is not None and isinstance(meta, Mapping):
            cs_mod = self._card_semantics_module()
            eval_fn = getattr(semantics, "evaluate_unconfigured_card", None)
            if not callable(eval_fn) and cs_mod is not None:
                eval_fn = getattr(cs_mod, "evaluate_unconfigured_card", None)
            _, c2_known, _ = self._confirmed_card_custom_options(card)
            confirmed_opt_list = self._confirmed_card_custom_option_list(card)
            passed_confirmed = confirmed_opt_list if (c2_known or confirmed_opt_list) else None
            planned_opts = (getattr(self, "_planned_custom_opts", None) or {}).get(cid) or set()
            if callable(eval_fn):
                try:
                    ranked, detail = eval_fn(
                        cid,
                        upgraded=raw_upgraded,
                        profession=self.profession,
                        pointer_state=ptr_raw,
                        remaining_turns=remaining_turns,
                        is_confirmed_final_turn=is_confirmed_final_turn,
                        remaining_card_uses=remaining_card_uses,
                        has_other_playable=has_other_playable,
                        preferred_type=preferred_type,
                        prefer_upgraded=prefer_upgraded,
                        is_late_phase=is_late_phase,
                        customized=raw_customized,
                        custom_count=raw_custom_cnt,
                        confirmed_custom_options=passed_confirmed,
                        planned_custom_options=sorted(planned_opts) if planned_opts else None,
                        double_window_active=double_window_active,
                        extra_play_icon=extra_icon,
                    )
                    if isinstance(ranked, tuple) and isinstance(detail, Mapping):
                        return ranked, dict(detail)
                except TypeError:
                    pass
            ext_fn = getattr(semantics, "unconfigured_card_rank", None)
            if not callable(ext_fn) and cs_mod is not None:
                ext_fn = getattr(cs_mod, "unconfigured_card_rank", None)
            if callable(ext_fn):
                try:
                    ranked = ext_fn(
                        cid,
                        upgraded=raw_upgraded,
                        profession=self.profession,
                        pointer_state=ptr_raw,
                        remaining_turns=remaining_turns,
                        is_confirmed_final_turn=is_confirmed_final_turn,
                        remaining_card_uses=remaining_card_uses,
                        has_other_playable=has_other_playable,
                        preferred_type=preferred_type,
                        prefer_upgraded=prefer_upgraded,
                        is_late_phase=is_late_phase,
                        customized=raw_customized,
                        custom_count=raw_custom_cnt,
                        confirmed_custom_options=passed_confirmed,
                        planned_custom_options=sorted(planned_opts) if planned_opts else None,
                        double_window_active=double_window_active,
                        extra_play_icon=extra_icon,
                    )
                    if isinstance(ranked, tuple):
                        return ranked, {
                            "card_id": cid,
                            "card_type": str(meta.get("type") or ""),
                            "rarity": str(meta.get("rarity") or "").upper(),
                            "is_basic": meta.get("sourceType") == "default",
                            "u_reason_kind": "normal",
                            "growth_tier": 3,
                            "growth_tag": "",
                            "is_profession_engine": False,
                            "score_tier": 2,
                            "u1_safe_extra": False,
                            "is_late_or_fp": is_late_or_fp,
                            "norm_pointer": norm_ptr,
                        }
                except TypeError:
                    try:
                        ranked = ext_fn(
                            cid,
                            upgraded=raw_upgraded,
                            profession=self.profession,
                            pointer_state=ptr_raw,
                            remaining_turns=remaining_turns,
                            is_confirmed_final_turn=is_confirmed_final_turn,
                            remaining_card_uses=remaining_card_uses,
                            has_other_playable=has_other_playable,
                            preferred_type=preferred_type,
                            prefer_upgraded=prefer_upgraded,
                            is_late_phase=is_late_phase,
                        )
                        if isinstance(ranked, tuple):
                            return ranked, {
                                "card_id": cid,
                                "card_type": str(meta.get("type") or ""),
                                "rarity": str(meta.get("rarity") or "").upper(),
                                "is_basic": meta.get("sourceType") == "default",
                                "u_reason_kind": "normal",
                                "growth_tier": 3,
                                "growth_tag": "",
                                "is_profession_engine": False,
                                "score_tier": 2,
                                "u1_safe_extra": False,
                                "is_late_or_fp": is_late_or_fp,
                                "norm_pointer": norm_ptr,
                            }
                    except TypeError:
                        pass

        # 本地协议对齐 U1–U4 兜底（同 10 元组 + 6 维 phase_key，确保混合实卡与虚拟测试卡零 TypeError）
        card_type = self._hif_card_types.get(self._hif_card_name(ckey)) if ckey else None
        if card_type is None and isinstance(meta, Mapping):
            card_type = meta.get("type")
        type_rank = 0 if (preferred_type in ("", "none") or card_type == preferred_type) else 1
        upg_rank = self._cross_card_upgraded_rank(raw_upgraded) if prefer_upgraded else 1
        cust_rank = 0 if raw_customized is True else 1
        cust_cnt_key = -raw_custom_cnt if (raw_customized is True and raw_custom_cnt > 0) else 0
        rec_rank = 0 if ckey else 1
        default_phase = (1, 2, 1, 3, 3, 1) if is_late_or_fp else (1, 1, 1, 1, 3, 3)
        if cid is None or not isinstance(meta, Mapping):
            return (
                (0, 0, rec_rank, 0, 1, type_rank, default_phase, cust_rank, cust_cnt_key, upg_rank),
                {
                    "card_id": None,
                    "card_type": str(card_type or ""),
                    "rarity": "",
                    "is_basic": False,
                    "u_reason_kind": "unrecognized" if rec_rank else "normal",
                    "growth_tier": 3,
                    "growth_tag": "",
                    "is_profession_engine": False,
                    "score_tier": 2,
                    "u1_safe_extra": False,
                    "is_late_or_fp": is_late_or_fp,
                    "norm_pointer": norm_ptr,
                },
            )

        cons = self._resolve_card_conservative_traits(card)
        tr = (cons.get("traits") or {}) if cons is not None else (meta.get("traits") or {})
        rarity = str(meta.get("rarity") or "").upper()
        rarity_rank = self._RARITY_ORDER.get(rarity, 3)
        is_basic = meta.get("sourceType") == "default"
        basic_rank = 1 if is_basic else 0
        double_l = 1 if (double_window_active and self._is_legend_card(ckey)) else 0
        active_dsl = (
            meta["unupgraded_dsl"]
            if (raw_upgraded is False and isinstance(meta.get("unupgraded_dsl"), Mapping))
            else (meta.get("dsl") or {})
        )
        actions_str = str(active_dsl.get("actions") or "")
        effects_str = str(active_dsl.get("effects") or "")
        ae_str = f"{actions_str}\n{effects_str}"
        imm_actions = self._strip_at_blocks_local(actions_str)

        imm_st_m = self._SET_STANCE_LOCAL_RE.search(imm_actions)
        imm_stance = self._STANCE_LOCAL_MAP.get(imm_st_m.group(1)) if imm_st_m else tr.get("immediate_stance_change")
        del_stance = tr.get("delayed_stance_change")
        has_hold_selected = bool(tr.get("has_hold_selected") or self._HOLD_SELECTED_RE.search(ae_str))
        genki_halve = bool(tr.get("genki_halve") or re.search(r"\bgenki/=2\b", ae_str))
        final_single_or_sole = bool(
            is_confirmed_final_turn and (remaining_card_uses == 1 or not has_other_playable)
        )
        is_u4 = cid in self._U4_WIPE_CARD_IDS or bool(tr.get("consumes_all_resource") or tr.get("consumes_all_genki"))
        u4_unlocked = bool(is_u4 and final_single_or_sole)
        genki_halve_unlocked = bool(genki_halve and final_single_or_sole)
        finisher_unlocked = u4_unlocked or genki_halve_unlocked

        has_imm_score = bool(self._SCORE_ACTION_RE.search(imm_actions))
        has_delayed_score = bool(
            self._SCORE_ACTION_RE.search(actions_str) and (remaining_turns is None or remaining_turns >= 2)
        )
        score_tier = 0 if has_imm_score else (1 if has_delayed_score else 2)
        has_buff = bool(self._BUFF_ACTION_RE.search(ae_str))
        growth_tier = 2 if has_buff else 3
        is_persistent = bool(
            tr.get("is_persistent_engine")
            or (
                tr.get("has_triggered_effects")
                and not re.search(r"\b(?:limit|ttl):[12]\b|\bdelay:[2-9]|setStance\(leisure\)", actions_str)
            )
        )
        if is_persistent:
            growth_tier = 0
        has_core = 0 if growth_tier <= 1 else 1
        u1_safe_extra = bool(tr.get("immediate_extra_play") and not tr.get("resource_buff_cost"))

        if is_late_or_fp:
            phase_key = (0 if u1_safe_extra else 1, score_tier, basic_rank, rarity_rank, growth_tier, 0 if is_persistent else 1)
        elif self.profession == "元気":
            phase_key = (0 if is_persistent else 1, 0 if u1_safe_extra else 1, has_core, basic_rank, growth_tier, rarity_rank)
        else:
            phase_key = (0 if is_persistent else 1, 0 if u1_safe_extra else 1, has_core, basic_rank, rarity_rank, growth_tier)

        heavy_debuff = bool(tr.get("heavy_debuff") or tr.get("has_heavy_debuff") or self._HEAVY_DEBUFF_RE.search(ae_str))
        adds_sleepy = bool(tr.get("adds_sleepy") or tr.get("adds_trouble_cards") or self._ADDS_SLEEPY_RE.search(ae_str))
        sleepy_relaxed = bool(
            adds_sleepy and (is_confirmed_final_turn or (type(remaining_turns) is int and remaining_turns <= 2))
        )
        imm_st_pen = bool(
            imm_stance is not None
            and norm_ptr != "full_power"
            and not (
                (self.profession == "強気" and imm_stance == "strong")
                or (self.profession == "全力" and imm_stance == "preservation" and not is_late_phase)
            )
        )
        del_st_pen = bool(
            del_stance is not None
            and not (
                (del_stance == "preservation" and self.profession in ("全力", "強気"))
                or (del_stance == "strong" and self.profession == "強気")
            )
        )
        strong_dis = bool(
            tr.get("double_next_card")
            or tr.get("extra_turn")
            or tr.get("exchange_hand")
            or has_hold_selected
            or tr.get("opens_card_modal_immediate")
            or (genki_halve and not genki_halve_unlocked)
            or (imm_stance is not None and norm_ptr == "full_power")
        )
        has_res_cost = bool((cons.get("fixed_resource_costs") if cons else None) or tr.get("resource_buff_cost"))

        if is_u4:
            u_tier, u_sub, u_reason = (0, 0, "u4_unlocked") if u4_unlocked else (3, 0, "wipe")
        elif genki_halve_unlocked:
            u_tier, u_sub, u_reason = 0, 0, "genki_halve_unlocked"
        elif heavy_debuff:
            u_tier, u_sub, u_reason = 2, 0, "heavy_debuff"
        elif adds_sleepy and not sleepy_relaxed:
            u_tier, u_sub, u_reason = 2, 0, "adds_trouble"
        elif adds_sleepy and sleepy_relaxed:
            u_tier, u_sub, u_reason = 1, 1, "adds_trouble"
        elif strong_dis:
            u_tier, u_sub = 1, 1
            if imm_stance is not None and norm_ptr == "full_power":
                u_reason = "strong_disruptor_fp_stance"
            elif genki_halve:
                u_reason = "genki_halve"
            elif tr.get("double_next_card"):
                u_reason = "strong_disruptor_double"
            elif tr.get("extra_turn"):
                u_reason = "strong_disruptor_extra_turn"
            elif tr.get("exchange_hand"):
                u_reason = "strong_disruptor_exchange"
            else:
                u_reason = "strong_disruptor_modal"
        elif has_res_cost:
            u_tier, u_sub, u_reason = 1, 0, "res_cost"
        elif imm_st_pen or del_st_pen:
            u_tier, u_sub, u_reason = 1, 0, "stance"
        elif tr.get("adds_random_hand_card") or tr.get("adds_random_card_to_hand"):
            u_tier, u_sub, u_reason = 1, 0, "adds_random"
        elif tr.get("intrinsic_timing_sensitive") and not is_persistent and not (is_late_or_fp and score_tier == 0):
            u_tier, u_sub, u_reason = 1, 0, "timing_sensitive"
        else:
            u_tier, u_sub, u_reason = 0, 1, "normal"

        eff_type_rank = 0 if finisher_unlocked else type_rank
        return (
            (0, double_l, 0, u_tier, u_sub, eff_type_rank, phase_key, cust_rank, cust_cnt_key, upg_rank),
            {
                "card_id": cid,
                "card_type": str(card_type or ""),
                "rarity": rarity,
                "is_basic": is_basic,
                "u_reason_kind": u_reason,
                "growth_tier": growth_tier,
                "growth_tag": "持续效果" if is_persistent else ("泛用增益" if has_buff else ""),
                "is_profession_engine": is_persistent,
                "score_tier": score_tier,
                "u1_safe_extra": u1_safe_extra,
                "is_late_or_fp": is_late_or_fp,
                "norm_pointer": norm_ptr,
            },
        )

    def _unconfigured_card_rank(
        self,
        card: Mapping[str, Any],
        *,
        remaining_turns: Optional[int],
        is_confirmed_final_turn: bool,
        remaining_card_uses: int,
        has_other_playable: bool,
        preferred_type: str,
        prefer_upgraded: bool,
        is_late_phase: bool,
        double_window_active: bool = False,
    ) -> tuple:
        """L4 未配置卡 U1–U4 透明分层排序键（优先调用 card_semantics.unconfigured_card_rank）。"""
        ranked, _meta = self._unconfigured_card_rank_with_meta(
            card,
            remaining_turns=remaining_turns,
            is_confirmed_final_turn=is_confirmed_final_turn,
            remaining_card_uses=remaining_card_uses,
            has_other_playable=has_other_playable,
            preferred_type=preferred_type,
            prefer_upgraded=prefer_upgraded,
            is_late_phase=is_late_phase,
            double_window_active=double_window_active,
        )
        return ranked

    def _resolve_card_runtime_traits(
        self,
        card: Optional[dict],
        *,
        key_fallback: Optional[str] = None,
    ) -> Optional[dict]:
        cons = self._resolve_card_conservative_traits(card, key_fallback=key_fallback)
        if cons is None:
            return None
        traits = dict(cons.get("traits") or {})
        avail_customs = cons.get("available_customizations") or set()
        has_37_confirmed = self.REMOVES_LIMIT_OPTION_ID in (traits.get("applied_custom_option_ids") or ())
        hazard_uncertain = bool(cons.get("hazard_custom_uncertain"))
        visual_extra = bool(
            isinstance(card, Mapping)
            and (card.get("extra_play_icon") is True or card.get("extra_play_diamond") is True)
        )
        return {
            **traits,
            "card_id": cons.get("card_id"),
            "card_type": cons.get("card_type"),
            "rarity": cons.get("rarity"),
            "available_customizations": avail_customs,
            "removes_limit_confirmed": has_37_confirmed,
            "removes_limit_uncertain": hazard_uncertain,
            "hazard_custom_uncertain": hazard_uncertain,
            "fixed_resource_costs": cons.get("fixed_resource_costs") or {},
            "immediate_draw_count": cons.get("immediate_draw_count", 0),
            "visual_extra_play": visual_extra,
        }

    def _is_double_window_active(self) -> bool:
        if self._has_active_double_effect():
            return True
        state = getattr(self, "_followups", None)
        if state is not None and state.active:
            active_traits = self._resolve_card_runtime_traits(None, key_fallback=state.active)
            if active_traits and active_traits.get("double_next_card"):
                return True
        return False

    def _is_sequence_protected(self, key: Optional[str]) -> bool:
        if not key:
            return False
        seqs = getattr(self, "_sequences", None) or {}
        if key in seqs:
            return True
        return any(key in (rule.get("targets") or ()) for rule in seqs.values() if isinstance(rule, Mapping))

    def _compression_stamina_safe(self, traits: Optional[dict]) -> bool:
        if not isinstance(traits, Mapping):
            return True
        dstam = int(traits.get("effective_direct_stamina_cost", traits.get("direct_stamina_cost_value", 0)) or 0)
        ecost = int(traits.get("effective_base_cost", traits.get("base_cost_value", 0)) or 0)
        if dstam >= 4 or ecost >= 8:
            return False
        snap = self._current_hud_snapshot()
        stam = snap.stamina
        stam_pct = snap.stamina_pct
        genki = snap.genki
        if dstam > 0:
            if (stam_pct is not None and stam_pct < 45) or (stam is not None and stam <= 10):
                return False
        if ecost >= 4 and stam_pct is not None and stam_pct < 30 and (genki or 0) < ecost:
            return False
        return True

    def _card_is_safe_free_play(self, card: dict, traits: Optional[dict]) -> bool:
        """判定是否可安全作 0 动再行动前置（排除延迟/条件再行动陷阱、未确证高危定制及高危牌）。"""
        if isinstance(card, Mapping) and (card.get("key") or card.get("card_id")):
            return self._is_safe_extra_play_card(card)
        visual_extra = bool(card.get("extra_play_icon") is True or card.get("extra_play_diamond") is True)
        if traits is None:
            return visual_extra
        if traits.get("hazard_custom_uncertain") or traits.get("removes_limit_uncertain"):
            return False
        tier = traits.get("compression_tier")
        if tier == "safe_free":
            return True
        if tier in ("timing_sensitive", "risky") or traits.get("compression_timing_sensitive"):
            return False
        return bool(traits.get("immediate_extra_play"))

    @classmethod
    def _default_early_deck_compression(cls) -> dict:
        return {
            "enabled": False,
            "min_remaining_turns": cls.DEFAULT_COMPRESSION_MIN_REMAINING_TURNS,
            "scope": "unconfigured_only",
        }

    @classmethod
    def _parse_early_deck_compression(cls, raw) -> dict:
        if raw is None:
            return cls._default_early_deck_compression()
        if not isinstance(raw, Mapping):
            _log_debug(f"HIF配置详情: early_deck_compression={raw!r}")
            raise HifConfigError("HIF配置: 「早中期优先出限1回卡」配置格式无效")
        allowed = {
            "enabled",
            "min_remaining_turns",
            "scope",
            "priority",
            "prioritize_safe_extra_play",
            "exclude_card_ids",
        }
        extra = set(raw) - allowed
        if extra:
            _log_debug(f"HIF配置详情: early_deck_compression extra={sorted(extra)}")
            raise HifConfigError("HIF配置: 「早中期优先出限1回卡」包含未知配置项")
        enabled = raw.get("enabled", False)
        if type(enabled) is not bool:
            _log_debug(f"HIF配置详情: early_deck_compression.enabled={enabled!r}")
            raise HifConfigError("HIF配置: 「早中期优先出限1回卡」开关配置无效")
        min_turns = raw.get("min_remaining_turns", cls.DEFAULT_COMPRESSION_MIN_REMAINING_TURNS)
        lo, hi = cls.COMPRESSION_MIN_TURNS_RANGE
        if type(min_turns) is not int or not (lo <= min_turns <= hi):
            _log_debug(f"HIF配置详情: early_deck_compression.min_remaining_turns={min_turns!r}")
            raise HifConfigError(f"HIF配置: 「早中期优先出限1回卡」生效剩余回合门槛无效（需 {lo}～{hi}）")
        scope = raw.get("scope", "unconfigured_only")
        if not isinstance(scope, str) or scope not in cls.VALID_COMPRESSION_SCOPES:
            _log_debug(f"HIF配置详情: early_deck_compression.scope={scope!r}")
            raise HifConfigError("HIF配置: 「早中期优先出限1回卡」作用范围配置无效")
        priority = None
        if "priority" in raw and raw["priority"] is not None:
            priority = cls._parse_priority_number(raw["priority"])
            if priority is None:
                _log_debug(f"HIF配置详情: early_deck_compression.priority={raw['priority']!r}")
                raise HifConfigError("HIF配置: 「早中期优先出限1回卡」插入优先级配置无效")
        prioritize_extra = raw.get("prioritize_safe_extra_play", True)
        if type(prioritize_extra) is not bool:
            _log_debug(f"HIF配置详情: early_deck_compression.prioritize_safe_extra_play={prioritize_extra!r}")
            raise HifConfigError("HIF配置: 「早中期优先出限1回卡」的「优先安全再动」开关配置无效")
        exclude_ids: list[int] = []
        if "exclude_card_ids" in raw and raw["exclude_card_ids"] is not None:
            raw_excl = raw["exclude_card_ids"]
            if not isinstance(raw_excl, list) or any(type(cid) is not int or cid <= 0 for cid in raw_excl):
                _log_debug(f"HIF配置详情: early_deck_compression.exclude_card_ids={raw_excl!r}")
                raise HifConfigError("HIF配置: 「早中期优先出限1回卡」的排除卡牌列表无效")
            exclude_ids = list(dict.fromkeys(raw_excl))
        out: dict[str, Any] = {
            "enabled": enabled,
            "min_remaining_turns": min_turns,
            "scope": scope,
        }
        if priority is not None:
            out["priority"] = priority
        if not prioritize_extra:
            out["prioritize_safe_extra_play"] = False
        if exclude_ids:
            out["exclude_card_ids"] = exclude_ids
        return out

    def _early_deck_compression_config(self) -> dict:
        raw = getattr(self, "early_deck_compression", None)
        if not isinstance(raw, Mapping) or raw.get("enabled") is not True:
            return {
                "enabled": False,
                "min_remaining_turns": self.DEFAULT_COMPRESSION_MIN_REMAINING_TURNS,
                "scope": "unconfigured_only",
                "priority": None,
                "prioritize_safe_extra_play": True,
                "exclude_card_ids": (),
            }
        min_turns = raw.get("min_remaining_turns", self.DEFAULT_COMPRESSION_MIN_REMAINING_TURNS)
        lo, hi = self.COMPRESSION_MIN_TURNS_RANGE
        if type(min_turns) is not int or not (lo <= min_turns <= hi):
            min_turns = self.DEFAULT_COMPRESSION_MIN_REMAINING_TURNS
        scope = raw.get("scope", "unconfigured_only")
        if not isinstance(scope, str) or scope not in self.VALID_COMPRESSION_SCOPES:
            scope = "unconfigured_only"
        priority = self._parse_priority_number(raw.get("priority")) if raw.get("priority") is not None else None
        raw_psep = raw.get("prioritize_safe_extra_play", True)
        prioritize_extra = raw_psep if type(raw_psep) is bool else True
        raw_excl = raw.get("exclude_card_ids")
        exclude_ids = (
            tuple(dict.fromkeys(cid for cid in raw_excl if type(cid) is int and cid > 0))
            if isinstance(raw_excl, (list, tuple, set, frozenset))
            else ()
        )
        return {
            "enabled": True,
            "min_remaining_turns": min_turns,
            "scope": scope,
            "priority": priority,
            "prioritize_safe_extra_play": prioritize_extra,
            "exclude_card_ids": exclude_ids,
        }

    def _early_compression_active(self, remaining_turns: Optional[int]) -> Optional[dict]:
        cfg = self._early_deck_compression_config()
        if not cfg["enabled"]:
            return None
        if type(remaining_turns) is not int or remaining_turns < cfg["min_remaining_turns"]:
            return None
        if self._is_double_window_active():
            return None
        return cfg

    def _effective_compression_tier(self, card: dict, traits: Optional[dict]) -> str:
        if traits is None:
            return "none"
        tier = str(traits.get("compression_tier") or "none")
        if (
            traits.get("removes_limit_confirmed")
            or traits.get("removes_limit_uncertain")
            or traits.get("hazard_custom_uncertain")
        ):
            if tier in ("safe_free", "safe_normal"):
                tier = "none"
        if tier == "safe_normal" and self._card_is_safe_free_play(card, traits):
            return "safe_free"
        if tier == "safe_free" and not self._card_is_safe_free_play(card, traits):
            tier = "safe_normal" if self._is_safe_compression_card(card) else "none"
        return tier

    def _card_hit_delay_rule(
        self,
        card: Mapping[str, Any],
        base: int | float,
        eff: int | float,
        compression_priority: int | float,
        remaining_turns: Optional[int],
    ) -> bool:
        """命中延后型规则（eff > base 或命中 priority_override >= compression_priority）时禁止 L2 拉起。"""
        if eff > base:
            return True
        key = card.get("key")
        if not key:
            return False
        rules = (getattr(self, "card_hud_rules", None) or {}).get(key)
        if not rules:
            return False
        snapshot = self._current_hud_snapshot()
        if remaining_turns is not None and snapshot.remaining_turns != remaining_turns:
            rebuilt = hud_vision.BattleHudSnapshot.from_dict({
                **snapshot.to_dict(),
                "remaining_turns": remaining_turns,
            })
            for field in ("remaining_card_uses", "is_final_attr_turn", "turns_until_last_main_attr", "hand_card_count"):
                val = getattr(snapshot, field, None)
                if val is not None:
                    object.__setattr__(rebuilt, field, val)
            snapshot = rebuilt
        for rule in rules:
            if not isinstance(rule, Mapping):
                continue
            override = rule.get("priority_override")
            if (
                override is None
                or not isinstance(override, (int, float))
                or isinstance(override, bool)
                or override < compression_priority
            ):
                continue
            if not self._card_rule_matches_variant(rule, card):
                continue
            if not self._card_rule_matches_hand(rule):
                continue
            conds = rule.get("conditions") or []
            if not self._validate_hud_conditions(conds) and self._evaluate_hud_conditions(conds, snapshot, mode="all"):
                return True
        return False

    def _apply_early_deck_compression(
        self,
        best: dict,
        candidates: list,
        remaining_turns: Optional[int],
    ) -> dict:
        """旧版 scope=include_configured（未设显式 priority）兼容入口：保留旧护栏并叠加保守双态与高危定制拦截。"""
        cfg = self._early_compression_active(remaining_turns)
        if cfg is None or cfg["priority"] is not None or cfg["scope"] != "include_configured" or len(candidates) < 2:
            return best
        best_key = best.get("key")
        if self._is_sequence_protected(best_key):
            return best

        best_traits = self._resolve_card_runtime_traits(best)
        if self._card_is_safe_free_play(best, best_traits) or (
            best_traits and best_traits.get("immediate_extra_play")
        ):
            return best
        if best_traits and best_traits.get("has_limit") and not best_traits.get("removes_limit_confirmed"):
            return best

        if self.priority_index and best_key in self.priority_index:
            top_k = min(3, len(self.priority_index))
            cutoff = sorted(self.priority_index.values())[top_k - 1]
            if self.priority_index[best_key] <= cutoff:
                return best

        best_base, best_eff, best_reason = self._full_power_priority(best, remaining_turns)
        if (best_eff < best_base) or ("条件提前" in best_reason) or ("已触发" in best_reason):
            return best

        exclude_ids = set(cfg["exclude_card_ids"])
        prioritize_extra = cfg["prioritize_safe_extra_play"]
        snap = self._current_hud_snapshot()
        raw_snap = getattr(self, "_hud_snapshot", None)
        hand_card_count = self._resolve_extended_hud_metric("hand_card_count", snap, raw_snap)

        compress_cands = []
        for card in candidates:
            if card is best:
                continue
            ckey = card.get("key")
            if not ckey or self._is_unconfigured_trouble(ckey) or self._is_sequence_protected(ckey):
                continue
            if ckey not in self.priority_index:
                continue
            cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
            if cid is not None and cid in exclude_ids:
                continue
            cbase, ceff, _ = self._full_power_priority(card, remaining_turns)
            if cbase > self.unknown_priority or ceff > self.unknown_priority:
                continue
            if self._card_hit_delay_rule(card, cbase, ceff, best_eff, remaining_turns):
                continue
            if ceff - best_eff > self.COMPRESS_MAX_GAP + 1e-9:
                continue
            is_l2a = bool(prioritize_extra and self._is_safe_extra_play_card(card))
            is_l2b = self._is_safe_compression_card(card)
            if not is_l2a and not is_l2b:
                continue
            draw_cnt = self._immediate_draw_count(card)
            will_overflow = (
                hand_card_count is not None
                and draw_cnt > 0
                and hand_card_count - 1 + draw_cnt > 5
            )
            tier = "safe_free" if is_l2a else "safe_normal"
            cons = self._resolve_card_conservative_traits(card)
            has_limit = bool((cons.get("traits") or {}).get("has_limit")) if cons is not None else bool(is_l2b)
            compress_cands.append((
                0 if is_l2a else 1,
                1 if will_overflow else 0,
                ceff,
                cbase,
                self._same_key_copy_rank(card),
                tier,
                has_limit,
                card,
            ))
        if compress_cands:
            chosen_item = min(compress_cands, key=lambda item: item[:5])
            chosen_tier = chosen_item[5]
            chosen_has_limit = chosen_item[6]
            chosen = chosen_item[7]
            chosen_label = self._card_label(
                chosen.get("key"), chosen.get("upgraded"), chosen.get("customized"), chosen.get("custom_count"),
            )
            best_label = self._card_label(
                best_key, best.get("upgraded"), best.get("customized"), best.get("custom_count"),
            )
            if chosen_tier == "safe_free":
                limit_tag = "限1回" if chosen_has_limit else "可循环"
                self._hif_log_changed(
                    "early_compress_extra",
                    f"HIF再动前置: 剩余{remaining_turns}回合，优先打出安全再动卡「{chosen_label}」（{limit_tag}，替代「{best_label}」）",
                )
            else:
                self._hif_log_changed(
                    "early_compress",
                    f"HIF早中期优先出限1回卡: 剩余{remaining_turns}回合，优先打出「{chosen_label}」（限1回，替代「{best_label}」）",
                )
            self._last_l2_decision_label = "安全再动前置" if chosen_tier == "safe_free" else "早中期优先出限1回卡"
            return chosen
        return best

    @staticmethod
    def _load_card_id_map() -> dict[int, str]:
        """加载 489 张卡牌的整数 card_id -> 日文正式卡名映射（优先复用 strategy_v2 目录，否则读 hif_priority_card_images.json）。"""
        catalog_loader = getattr(common, "load_strategy_catalog", None)
        if callable(catalog_loader):
            try:
                cat = catalog_loader()
                id_to_name = getattr(cat, "card_id_to_name", None)
                if isinstance(id_to_name, dict) and id_to_name:
                    return {
                        int(cid): str(name)
                        for cid, name in id_to_name.items()
                        if isinstance(cid, int) and not isinstance(cid, bool) and isinstance(name, str) and name
                    }
            except (OSError, ValueError, TypeError) as exc:
                logger.warning(f"HIF策略配置卡牌目录读取失败，改用内置目录（{exc}）")
                _log_debug(f"HIF策略配置卡牌目录读取失败详情: {exc!r}")
        images_path = pathlib.Path(common.EXT_DIR) / "catalog" / "hif_priority_card_images.json"
        try:
            data = json.loads(images_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(f"HIF卡牌目录映射读取失败（{exc}）")
            _log_debug(f"HIF卡牌目录映射读取失败详情: {exc!r}")
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            int(cid): key
            for key, cid in data.items()
            if isinstance(key, str) and key and isinstance(cid, int) and not isinstance(cid, bool)
        }

    def _sequence_hud_allowed(self, start_key: Optional[str]) -> bool:
        """判断起始卡对应出牌编排的 HUD 触发条件是否满足（无条件时默认放行）。"""
        if not start_key:
            return True
        conds = (getattr(self, "_sequence_conditions", None) or {}).get(start_key)
        if not conds:
            return True
        return self._evaluate_hud_conditions(conds, mode="all")

    def _final_turn_extra_confirmed_clear(self) -> bool:
        """确认无待兑现额外回合（与 BattleDrinkMixin 语义对齐，支持纯决策单测独立运行）。"""
        if getattr(self, "_extra_rollover_reserve", None):
            return False
        if getattr(self, "_extra_rollover_seen", None):
            return False
        pending = getattr(self, "_pending_extra_turns", None)
        if pending is not None and not isinstance(pending, bool) and pending > 0:
            return False
        if getattr(self, "_extra_turn_read_confirmed", False):
            return pending == 0 and not isinstance(pending, bool)
        extra_state_active = (
            getattr(self, "_extra_turn_state_active", False)
            or getattr(self, "_extra_turn_ever_checked", False)
            or getattr(self, "_last_turn_count", None) is not None
            or pending is not None
            or self._current_rollover_epoch() > 0
        )
        return not extra_state_active

    def _is_confirmed_final_turn(self) -> bool:
        """剩余 1 回合且已确认无额外回合（已无下一回合）。"""
        turn = getattr(self, "_last_turn_count", None)
        return type(turn) is int and turn == 1 and bool(self._final_turn_extra_confirmed_clear())

    def _sequence_reserve_allowed(self, start_key: Optional[str]) -> bool:
        """判断编排当前是否应锁留后续目标卡：末回合无额外回合时解除 reserve_first/combo_only；有条件编排未满足或起始卡空打后不锁卡。"""
        if not start_key:
            return True
        state = getattr(self, "_followups", None)
        if (
            self._is_confirmed_final_turn()
            and state is not None
            and isinstance(state.rules.get(start_key), dict)
            and state.rules[start_key].get("target_policy") in ("reserve_first", "combo_only")
        ):
            return False
        conds = (getattr(self, "_sequence_conditions", None) or {}).get(start_key)
        if not conds:
            return True
        if not self._evaluate_hud_conditions(conds, mode="all"):
            return False
        if state is not None:
            if start_key in getattr(state, "bypassed", ()):
                return False
            played = int((getattr(self, "_card_played_counts", None) or {}).get(start_key, 0))
            if (
                played > 0
                and state.active != start_key
                and start_key not in state.successful
                and start_key not in state.released
            ):
                return False
        return True

    def _load_v2_profession_view(
        self,
        profession: str,
        *,
        legacy_path: str,
        default_legacy_name: str,
    ) -> Optional[dict]:
        """懒接 common.load_profession_view；未启用或单测重定向旧路径时返回 None。"""
        loader = getattr(common, "load_profession_view", None)
        if not callable(loader):
            return None
        return loader(
            profession,
            legacy_path=legacy_path,
            default_legacy_name=default_legacy_name,
        )

    @staticmethod
    def _parse_priority_number(raw_val) -> Optional[int | float]:
        if (
            isinstance(raw_val, (int, float))
            and not isinstance(raw_val, bool)
            and math.isfinite(float(raw_val))
            and raw_val >= 0
        ):
            if type(raw_val) is int:
                return raw_val
            fv = float(raw_val)
            rounded = round(fv)
            return int(rounded) if abs(fv - rounded) <= 1e-9 else fv
        return None

    def _apply_strategy_v2_battle(
        self,
        battle_cfg: dict,
        *,
        card_id_to_key: Optional[dict[int, str]] = None,
    ) -> None:
        """应用 strategy_v2 的 battle 配置或投影视图（支持 card_name/card_id、priority_values、priority_boost/override 与编排条件）。"""
        if not isinstance(battle_cfg, dict):
            raise HifConfigError("HIF配置: 战斗策略配置格式无效")
        id_map = card_id_to_key if card_id_to_key is not None else (getattr(self, "_card_id_to_key", None) or {})
        if card_id_to_key is not None:
            self._card_id_to_key = dict(card_id_to_key)
            self._card_key_to_id = {name: cid for cid, name in self._card_id_to_key.items() if isinstance(name, str) and name}

        if "early_deck_compression" in battle_cfg:
            self.early_deck_compression = self._parse_early_deck_compression(battle_cfg["early_deck_compression"])

        if isinstance(battle_cfg.get("priority_entries"), list):
            new_priority = {}
            for idx, entry in enumerate(battle_cfg["priority_entries"]):
                if not isinstance(entry, dict):
                    continue
                key = entry.get("key") or entry.get("card_name") or id_map.get(entry.get("card_id"))
                if key and key not in new_priority:
                    pr = self._parse_priority_number(entry.get("priority"))
                    new_priority[key] = pr if pr is not None else idx
            self.priority_index = new_priority
        elif isinstance(battle_cfg.get("priority_card_names"), list):
            self.priority_index = {
                key: idx
                for idx, key in enumerate(dict.fromkeys(k for k in battle_cfg["priority_card_names"] if isinstance(k, str) and k))
            }
        elif "priority_card_ids" in battle_cfg:
            raw_ids = battle_cfg["priority_card_ids"]
            if not isinstance(raw_ids, list):
                raise HifConfigError("HIF配置: 出牌优先级列表格式无效")
            raw_pvals = battle_cfg.get("priority_values")
            pvals = raw_pvals if isinstance(raw_pvals, dict) else {}
            new_priority = {}
            for idx, cid in enumerate(raw_ids):
                key = id_map.get(cid) if isinstance(cid, int) and not isinstance(cid, bool) else None
                if key and key not in new_priority:
                    pr = self._parse_priority_number(pvals.get(str(cid)))
                    new_priority[key] = pr if pr is not None else idx
            self.priority_index = new_priority

        default_unknown = 8 if self.profession == "全力" else 11
        if "unknown_priority" in battle_cfg:
            unknown = battle_cfg["unknown_priority"]
            if isinstance(unknown, (int, float)) and not isinstance(unknown, bool) and math.isfinite(float(unknown)) and unknown >= 0:
                self.unknown_priority = unknown
            else:
                self.unknown_priority = default_unknown

        pref = battle_cfg.get("unconfigured_card_preference")
        valid_pref = (
            isinstance(pref, dict)
            and pref.get("mode", "none") in ("none", "mental", "active", "remaining_turns")
            and pref.get("early", "mental") in ("none", "mental", "active")
            and pref.get("late", "active") in ("none", "mental", "active")
            and type(pref.get("remaining_turns_lte", 3)) is int
            and 1 <= pref.get("remaining_turns_lte", 3) <= 99
            and type(pref.get("prefer_upgraded", False)) is bool
            and not set(pref) - {"mode", "early", "late", "remaining_turns_lte", "prefer_upgraded"}
        )
        resolved_pref = dict(pref) if valid_pref else None
        policy = battle_cfg.get("unconfigured_card_policy")
        if policy == "smart":
            policy = "default"
        if isinstance(policy, str) and policy in ("default", "none", "mental", "active", "remaining_turns"):
            policy_mode = "none" if policy in ("default", "none") else policy
            if resolved_pref is None:
                resolved_pref = {"mode": policy_mode}
            elif policy_mode != "none":
                resolved_pref["mode"] = policy_mode
        if resolved_pref is not None:
            self.unconfigured_card_preference = resolved_pref
        if "prefer_customized" in battle_cfg:
            raw_prefer_custom = battle_cfg["prefer_customized"]
            if type(raw_prefer_custom) is not bool:
                _log_debug(f"HIF配置详情: battle.prefer_customized={raw_prefer_custom!r}")
                raise HifConfigError("HIF配置: 「优先使用定制卡」开关配置无效")
            self.prefer_customized = raw_prefer_custom

        if isinstance(battle_cfg.get("no_extra_turn_names"), list):
            self.no_extra_turn_keys = {k for k in battle_cfg["no_extra_turn_names"] if isinstance(k, str) and k}
        elif isinstance(battle_cfg.get("no_extra_turn_card_ids"), list):
            self.no_extra_turn_keys = {
                key
                for cid in battle_cfg["no_extra_turn_card_ids"]
                if isinstance(cid, int) and not isinstance(cid, bool) and (key := id_map.get(cid))
            }

        if self.profession in ("全力", "強気"):
            if isinstance(battle_cfg.get("hold_priority_names"), list):
                self.hold_priority_keys = list(
                    dict.fromkeys(k for k in battle_cfg["hold_priority_names"] if isinstance(k, str) and k.strip())
                )
            elif isinstance(battle_cfg.get("hold_priority_card_ids"), list):
                self.hold_priority_keys = list(
                    dict.fromkeys(
                        key
                        for cid in battle_cfg["hold_priority_card_ids"]
                        if isinstance(cid, int) and not isinstance(cid, bool) and (key := id_map.get(cid))
                    )
                )
            if isinstance(battle_cfg.get("hold_priority_ordered"), bool):
                self.hold_priority_ordered = battle_cfg["hold_priority_ordered"]
        else:
            self.hold_priority_keys, self.hold_priority_ordered = [], False

        parsed_rules: dict[str, list[dict]] = {}
        raw_rules = battle_cfg.get("card_rules") or []
        if not isinstance(raw_rules, list):
            raise HifConfigError("HIF配置: 单卡条件规则列表格式无效")
        for idx, rule in enumerate(raw_rules):
            if not isinstance(rule, dict):
                raise HifConfigError(f"HIF配置: 第{idx + 1}条单卡条件规则格式无效")
            key = rule.get("card_name") or rule.get("key")
            if not isinstance(key, str) or not key:
                key = self._resolve_card_name_by_id(rule.get("card_id"), id_map)
            if not key:
                continue
            raw_boost = rule.get("priority_boost")
            boost = 0 if raw_boost is None else raw_boost
            if not isinstance(boost, (int, float)) or isinstance(boost, bool):
                _log_debug(f"HIF配置详情: card_rules[{key}].priority_boost={raw_boost!r}")
                raise HifConfigError(f"HIF配置: 单卡「{key}」的优先级调整值无效")
            override = rule.get("priority_override")
            if override is not None and (
                not isinstance(override, (int, float)) or isinstance(override, bool) or override < 0
            ):
                _log_debug(f"HIF配置详情: card_rules[{key}].priority_override={override!r}")
                raise HifConfigError(f"HIF配置: 单卡「{key}」的覆盖优先级无效")
            max_uses = rule.get("max_uses_per_battle")
            if max_uses is not None and (not isinstance(max_uses, int) or isinstance(max_uses, bool) or max_uses < 1):
                _log_debug(f"HIF配置详情: card_rules[{key}].max_uses_per_battle={max_uses!r}")
                raise HifConfigError(f"HIF配置: 单卡「{key}」的「本场限N次」配置无效")
            raw_gate = rule.get("gate")
            if raw_gate is not None and not isinstance(raw_gate, bool):
                _log_debug(f"HIF配置详情: card_rules[{key}].gate={raw_gate!r}")
                raise HifConfigError(f"HIF配置: 单卡「{key}」的「作为使用条件」开关配置无效")
            raw_cf = rule.get("custom_filter", "any")
            if not isinstance(raw_cf, str) or raw_cf not in self.VALID_CUSTOM_FILTERS:
                _log_debug(f"HIF配置详情: card_rules[{key}].custom_filter={raw_cf!r}")
                raise HifConfigError(f"HIF配置: 单卡「{key}」的定制筛选配置无效")
            raw_mcc = rule.get("min_custom_count")
            if raw_mcc is not None and (type(raw_mcc) is not int or not 1 <= raw_mcc <= 3):
                _log_debug(f"HIF配置详情: card_rules[{key}].min_custom_count={raw_mcc!r}")
                raise HifConfigError(f"HIF配置: 单卡「{key}」的最低定制次数配置无效")
            raw_oids = rule.get("custom_option_ids")
            if raw_oids is None:
                parsed_oids: list[int] = []
            elif isinstance(raw_oids, list) and all(type(oid) is int and oid > 0 for oid in raw_oids):
                parsed_oids = list(dict.fromkeys(raw_oids))
            else:
                _log_debug(f"HIF配置详情: card_rules[{key}].custom_option_ids={raw_oids!r}")
                raise HifConfigError(f"HIF配置: 单卡「{key}」的限定定制项配置无效")
            hand_fields: dict[str, list] = {}
            for id_field, name_field, field_zh in (
                ("hand_contains_card_ids", "hand_contains_card_names", "手牌包含"),
                ("hand_excludes_card_ids", "hand_excludes_card_names", "手牌不含"),
            ):
                raw_hids = rule.get(id_field)
                if raw_hids is None:
                    parsed_hids: list[int] = []
                elif isinstance(raw_hids, list) and all(type(cid) is int and cid > 0 for cid in raw_hids):
                    parsed_hids = list(dict.fromkeys(raw_hids))
                else:
                    _log_debug(f"HIF配置详情: card_rules[{key}].{id_field}={raw_hids!r}")
                    raise HifConfigError(f"HIF配置: 单卡「{key}」的「{field_zh}」卡牌列表无效")
                raw_hnames = rule.get(name_field)
                if raw_hnames is None:
                    parsed_hnames: list[str] = []
                elif isinstance(raw_hnames, list) and all(isinstance(n, str) and n.strip() for n in raw_hnames):
                    parsed_hnames = list(dict.fromkeys(n.strip() for n in raw_hnames))
                else:
                    _log_debug(f"HIF配置详情: card_rules[{key}].{name_field}={raw_hnames!r}")
                    raise HifConfigError(f"HIF配置: 单卡「{key}」的「{field_zh}」卡名列表无效")
                for cid in parsed_hids:
                    resolved_name = self._resolve_card_name_by_id(cid, id_map)
                    if resolved_name and resolved_name not in parsed_hnames:
                        parsed_hnames.append(resolved_name)
                hand_fields[id_field] = parsed_hids
                hand_fields[name_field] = parsed_hnames
            conds = rule.get("conditions") or []
            errors = self._validate_hud_conditions(conds)
            if errors:
                raise HifConfigError(f"HIF配置: 单卡「{key}」战斗条件无效：{'；'.join(errors)}")
            parsed_rules.setdefault(key, []).append({
                "key": key,
                "card_id": rule.get("card_id"),
                "priority_boost": boost,
                "priority_override": override,
                "max_uses_per_battle": max_uses,
                "conditions": list(conds),
                "gate": raw_gate if isinstance(raw_gate, bool) else None,
                "custom_filter": raw_cf,
                "min_custom_count": raw_mcc,
                "custom_option_ids": parsed_oids,
                **hand_fields,
            })
        self.card_hud_rules = parsed_rules

        seq_conds = dict(getattr(self, "_sequence_conditions", None) or {})
        seq_filters = dict(getattr(self, "_sequence_custom_filters", None) or {})
        seq_pulls = dict(getattr(self, "_sequence_pull_sources", None) or {})
        seq_ids = dict(getattr(self, "_sequence_ids", None) or {})
        drink_map = self._drink_id_map()
        raw_followups = battle_cfg.get("followup_rules")
        if isinstance(raw_followups, dict):
            for start_key, rule in raw_followups.items():
                if not isinstance(rule, dict):
                    continue
                seq_id = str(rule.get("id") or seq_ids.get(start_key) or start_key)
                seq_ids[start_key] = seq_id
                for role, field, field_zh in (
                    ("source", "source_custom_filter", "起始卡定制筛选"),
                    ("target", "target_custom_filter", "后续卡定制筛选"),
                ):
                    if field in rule:
                        cf_val = rule[field]
                        if not isinstance(cf_val, str) or cf_val not in self.VALID_CUSTOM_FILTERS:
                            _log_debug(f"HIF配置详情: followup_rules[{start_key}].{field}={cf_val!r}")
                            raise HifConfigError(f"HIF配置: 出牌编排「{start_key}」的「{field_zh}」无效")
                        seq_filters.setdefault(start_key, {"source": "any", "target": "any"})[role] = cf_val
                if "pull_source" in rule:
                    parsed_ps = self._parse_pull_source(
                        rule.get("pull_source"),
                        seq_id=seq_id,
                        start_key=start_key,
                        drink_id_to_name=drink_map,
                    )
                    if parsed_ps is not None:
                        seq_pulls[start_key] = parsed_ps
                    else:
                        seq_pulls.pop(start_key, None)
                conds = rule.get("conditions") or []
                if not conds:
                    continue
                errors = self._validate_hud_conditions(conds)
                if errors:
                    raise HifConfigError(f"HIF配置: 出牌编排「{start_key}」战斗条件无效：{'；'.join(errors)}")
                seq_conds[start_key] = list(conds)
        raw_seqs = battle_cfg.get("play_sequences") or []
        if isinstance(raw_seqs, list):
            for seq in raw_seqs:
                if not isinstance(seq, dict):
                    continue
                start_key = seq.get("start_key") or self._resolve_card_name_by_id(seq.get("source_card_id"), id_map)
                if not start_key:
                    for step in seq.get("steps") or ():
                        if isinstance(step, dict) and step.get("kind") == "card":
                            start_key = (
                                step.get("card_name")
                                or step.get("key")
                                or self._resolve_card_name_by_id(step.get("card_id"), id_map)
                            )
                            if start_key:
                                break
                if start_key:
                    seq_id = str(seq.get("id") or seq_ids.get(start_key) or start_key)
                    seq_ids[start_key] = seq_id
                else:
                    seq_id = str(seq.get("id") or "?")
                seq_label = start_key or seq_id
                for role, field, field_zh in (
                    ("source", "source_custom_filter", "起始卡定制筛选"),
                    ("target", "target_custom_filter", "后续卡定制筛选"),
                ):
                    if field in seq:
                        cf_val = seq[field]
                        if not isinstance(cf_val, str) or cf_val not in self.VALID_CUSTOM_FILTERS:
                            _log_debug(f"HIF配置详情: play_sequences[{seq_id}].{field}={cf_val!r}")
                            raise HifConfigError(f"HIF配置: 出牌编排「{seq_label}」的「{field_zh}」无效")
                        if start_key:
                            seq_filters.setdefault(start_key, {"source": "any", "target": "any"})[role] = cf_val
                if "pull_source" in seq and start_key:
                    parsed_ps = self._parse_pull_source(
                        seq.get("pull_source"),
                        seq_id=seq_id,
                        start_key=start_key,
                        drink_id_to_name=drink_map,
                    )
                    if parsed_ps is not None:
                        seq_pulls[start_key] = parsed_ps
                    else:
                        seq_pulls.pop(start_key, None)
                conds = seq.get("conditions") or []
                if not conds:
                    continue
                errors = self._validate_hud_conditions(conds)
                if errors:
                    raise HifConfigError(f"HIF配置: 出牌编排「{seq_label}」战斗条件无效：{'；'.join(errors)}")
                if start_key:
                    seq_conds[start_key] = list(conds)
        self._sequence_conditions = seq_conds
        self._sequence_custom_filters = seq_filters
        self._sequence_pull_sources = seq_pulls
        self._sequence_ids = seq_ids
        self._hud_required_metrics = None

    def _load_hif_sequences(self) -> None:
        """读取当前职业的出牌编排：优先接入 strategy_v2 职业视图，未启用时兼容旧版配置。"""
        self._sequence_conditions = {}
        self._sequence_custom_filters = {}
        self._sequence_pull_sources = {}
        self._sequence_ids = {}
        self._pull_source_absent = set()
        self._reverse_retrieve_attempted = set()
        self._pull_source_locked_card = None
        self._make_hand_room_turn_used = set()
        self._hud_required_metrics = None
        self._followup_skip_epoch = None
        self._followup_last_epoch = None
        try:
            v2_view = self._load_v2_profession_view(
                self.profession,
                legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
                default_legacy_name="cards_priority.json",
            )
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(
                f"HIF出牌编排: 策略配置读取失败，本战停用出牌编排（含编排用饮），基础出牌优先级、使用限制与常规饮料策略照常；原因：{exc}"
            )
            self._sequences = {}
            self._followups = Followups({})
            return

        try:
            # 保持 v1 路径下「个人配置 → 卡目录 → 饮料目录」的原始读取顺序，兼容旧单测文件流打桩。
            config = None if v2_view is not None else common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
            with open(common.HIF_PRIORITY_CATALOG_PATH, encoding='utf-8') as file:
                catalog = json.load(file)
            with open(common.HIF_DRINK_CATALOG_PATH, encoding='utf-8') as file:
                drink_items = json.load(file)['drinks']
            drinks = {item['name'] for item in drink_items}
            drink_id_to_name = {
                item['id']: item['name']
                for item in drink_items
                if isinstance(item, dict) and type(item.get('id')) is int and isinstance(item.get('name'), str)
            }
            if drink_id_to_name:
                self._drink_id_to_name = drink_id_to_name
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HifConfigError(f'HIF配置: 出牌编排配置读取失败：{exc}') from exc

        raw_v2_seqs: list = []
        if v2_view is not None:
            battle_view = v2_view.get("battle") or {}
            raw_prof = battle_view.get("followup_rules") or {}
            raw_v2_seqs = battle_view.get("play_sequences") or []
        else:
            if 'followup_profiles' in config:
                common._hif_note_incompatible('后续卡')
            profiles = config.get('play_sequence_profiles', {})
            if not isinstance(profiles, dict):
                logger.warning(
                    "HIF出牌编排: 本职业配置无效，本战停用出牌编排（含编排用饮），基础出牌优先级、使用限制与常规饮料策略照常；原因：出牌编排配置格式异常"
                )
                self._sequences = {}
                self._followups = Followups({})
                return
            raw_prof = profiles.get(self.profession, {})

        try:
            cleaned_prof = raw_prof
            if isinstance(raw_prof, dict):
                cleaned_prof = {}
                for start_key, rule in raw_prof.items():
                    if isinstance(rule, dict):
                        seq_id = str(rule.get('id') or start_key)
                        self._sequence_ids[start_key] = seq_id
                        if 'conditions' in rule:
                            conds = rule['conditions']
                            errors = self._validate_hud_conditions(conds)
                            if errors:
                                raise ValueError(f'编排「{start_key}」战斗条件无效：{"；".join(errors)}')
                            if conds:
                                self._sequence_conditions[start_key] = list(conds)
                        for role, field, field_zh in (
                            ('source', 'source_custom_filter', '起始卡定制筛选'),
                            ('target', 'target_custom_filter', '后续卡定制筛选'),
                        ):
                            if field in rule:
                                cf_val = rule[field]
                                if not isinstance(cf_val, str) or cf_val not in self.VALID_CUSTOM_FILTERS:
                                    _log_debug(f"HIF配置详情: 编排[{start_key}].{field}={cf_val!r}")
                                    raise ValueError(f'编排「{start_key}」的「{field_zh}」无效')
                                self._sequence_custom_filters.setdefault(
                                    start_key, {'source': 'any', 'target': 'any'},
                                )[role] = cf_val
                        if 'pull_source' in rule:
                            parsed_ps = self._parse_pull_source(
                                rule.get('pull_source'),
                                seq_id=seq_id,
                                start_key=start_key,
                                drink_id_to_name=drink_id_to_name,
                                error_cls=ValueError,
                            )
                            if parsed_ps is not None:
                                self._sequence_pull_sources[start_key] = parsed_ps
                        cleaned_prof[start_key] = {
                            k: v for k, v in rule.items()
                            if k not in ('conditions', 'id', 'name', 'source_custom_filter', 'target_custom_filter', 'pull_source')
                        }
                    else:
                        cleaned_prof[start_key] = rule
            sequences = validate_sequences(cleaned_prof, catalog, drinks)
            if isinstance(raw_v2_seqs, list):
                for seq in raw_v2_seqs:
                    if not isinstance(seq, dict) or 'pull_source' not in seq:
                        continue
                    start_key = seq.get('start_key') or self._resolve_card_name_by_id(seq.get('source_card_id'))
                    if not start_key or start_key in self._sequence_pull_sources or start_key not in sequences:
                        continue
                    seq_id = str(seq.get('id') or self._sequence_ids.get(start_key) or start_key)
                    self._sequence_ids[start_key] = seq_id
                    parsed_ps = self._parse_pull_source(
                        seq.get('pull_source'),
                        seq_id=seq_id,
                        start_key=start_key,
                        drink_id_to_name=drink_id_to_name,
                        error_cls=ValueError,
                    )
                    if parsed_ps is not None:
                        self._sequence_pull_sources[start_key] = parsed_ps
        except ValueError as exc:
            logger.warning(
                f'HIF出牌编排: 本职业配置无效，本战停用出牌编排（含编排用饮），基础出牌优先级、使用限制与常规饮料策略照常；原因：{exc}'
            )
            sequences = {}
            self._sequence_conditions = {}
            self._sequence_custom_filters = {}
            self._sequence_pull_sources = {}
            self._sequence_ids = {}
        self._sequences = sequences
        self._followups = Followups(
            {key: rule for key, rule in sequences.items() if rule['targets']},
            source_allowed=self._sequence_reserve_allowed,
        )

    def _current_rollover_epoch(self) -> int:
        epoch = getattr(self, "_rollover_epoch", None)
        if isinstance(epoch, int) and not isinstance(epoch, bool):
            return epoch
        turn_epoch = getattr(self, "_turn_epoch", None)
        if isinstance(turn_epoch, int) and not isinstance(turn_epoch, bool):
            return turn_epoch
        return 0

    def _observe_followup_turn(self, turn) -> None:
        current_epoch = self._current_rollover_epoch()
        if self._followups is None or self._followup_skip_turn is None:
            self._followup_skip_epoch = None
            self._followup_last_epoch = current_epoch
            return
        if turn is None:
            return
        skip_epoch = self._followup_skip_epoch
        if skip_epoch is None:
            last_epoch = self._followup_last_epoch
            skip_epoch = last_epoch if last_epoch is not None else current_epoch
            self._followup_skip_epoch = skip_epoch
        rollover_advanced = current_epoch > skip_epoch
        if turn < self._followup_skip_turn or getattr(self, "_extra_turn_transition", False) or rollover_advanced:
            source = self._followups.active
            self._followups.skipped()
            rules_map = getattr(self._followups, "rules", None)
            rule = rules_map.get(source) if isinstance(rules_map, Mapping) else None
            targets = list((rule or {}).get("targets") or ())
            wait_turns = (rule or {}).get("wait_turns")
            if targets and isinstance(wait_turns, int) and wait_turns > 0:
                targets_text = "、".join(f"「{t}」" for t in targets[:2])
                if len(targets) > 2:
                    targets_text += f"等{len(targets)}张"
                logger.info(
                    f"HIF出牌编排: 「{source}」等待后续卡（{targets_text}），已空过 {self._followups.skips}/{wait_turns} 回合"
                )
            else:
                logger.info(f"HIF出牌编排: 「{source}」等待后续卡，已空过第{self._followups.skips}回合")
            self._followup_skip_turn = None
            self._followup_skip_deadline = None
            self._followup_skip_epoch = None
            self._followup_last_epoch = current_epoch

    @classmethod
    def _load_hif_profession(cls, context: Context) -> str:
        """读取前台角色职业；无效或缺失时使用现有的集中职业。"""
        try:
            node = context.get_node_data(cls.PROFESSION_NODE)
            if node and node.get("max_hit") is not None:
                profession = cls.PROFESSION_BY_MAX_HIT.get(int(node["max_hit"]))
                if profession:
                    return profession
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF角色职业读取异常（{e}），使用「{cls.DEFAULT_PROFESSION}」")
            _log_debug(f"HIF角色职业读取异常详情: {e!r}")
        return cls.DEFAULT_PROFESSION

    def _load_config(self, profession: str = DEFAULT_PROFESSION) -> None:
        """按当前职业加载卡名、模板和出牌优先级；优先接入 strategy_v2 职业视图，未启用时兼容旧版配置。"""
        try:
            v2_view = self._load_v2_profession_view(
                profession,
                legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
                default_legacy_name="cards_priority.json",
            )
        except (OSError, ValueError, TypeError) as exc:
            raise HifConfigError(f"HIF配置: 策略配置读取失败：{exc}") from exc

        if v2_view is not None:
            self.profession = profession
            self.fallback = "suggestion"
            self.early_deck_compression = self._default_early_deck_compression()
            self.unconfigured_card_preference = {}
            self.prefer_customized = True
            self.conditional_priority_rules = {}
            self.use_conditions = {}
            self.no_extra_turn_keys = set()
            self.hold_priority_keys, self.hold_priority_ordered = [], False
            self.priority_index = {}
            self.unknown_priority = 8 if profession == "全力" else 11
            self._hif_card_types = {}
            self._hif_card_rarities = {}
            self._last_identified_hand = None
            self._last_identified_hand_turn = None
            self._last_decided_card = None
            self._planned_custom_opts = {}
            try:
                with open(os.path.join(common.EXT_DIR, "catalog", "hif_target_card_catalog.json"), encoding="utf-8") as f:
                    target_cards = json.load(f)
                    self._hif_card_types = {self._hif_card_name(card["name"]): card["type"] for card in target_cards}
                    self._hif_card_rarities = {
                        self._hif_card_name(card["name"]): card["rarity"]
                        for card in target_cards
                        if isinstance(card.get("rarity"), str) and card["rarity"]
                    }
            except (OSError, ValueError, KeyError, TypeError) as e:
                logger.warning(f"HIF目标卡目录读取失败（{e}），将无法识别部分卡种类型与稀有度")
            try:
                with open(common.HIF_PRIORITY_CATALOG_PATH, encoding="utf-8") as f:
                    catalog = json.load(f)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"HIF卡目录读取失败（{e}），使用当前优先级表识别")
                catalog = {}
            self._merge_catalog_card_types(catalog)
            self._card_id_to_key = self._load_card_id_map()
            self._card_key_to_id = {name: cid for cid, name in self._card_id_to_key.items() if isinstance(name, str) and name}
            acq = v2_view.get("acquisition") if isinstance(v2_view.get("acquisition"), Mapping) else {}
            planned: dict[int, set[int]] = {}
            for entry in acq.get("customizations") or ():
                if not isinstance(entry, Mapping) or type(entry.get("card_id")) is not int:
                    continue
                opts = self._extract_option_id_set(entry.get("option_targets"))
                if opts:
                    planned.setdefault(entry["card_id"], set()).update(opts)
            self._planned_custom_opts = planned
            self.card_hud_rules = {}
            self._sequence_conditions = {}
            self._sequence_custom_filters = {}
            self._sequence_pull_sources = {}
            self._sequence_ids = {}
            self._last_hand_card_count = None
            self._last_full_hand_keys = None
            self._last_full_hand_has_unknown = False
            self._last_full_hand_turn = None
            battle_view = v2_view.get("battle") or {}
            if isinstance(battle_view.get("fallback"), str):
                self.fallback = battle_view["fallback"]
            self._apply_strategy_v2_battle(battle_view)
            self._hif_name_index = {}
            for key in dict.fromkeys([*self.priority_index, *catalog]):
                if key:
                    self._hif_name_index.setdefault(self._hif_card_name(key), [key])
            return

        try:
            cfg = common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
        except (OSError, json.JSONDecodeError) as e:
            raise HifConfigError(f'HIF配置: 基础出牌策略无法读取：{e}') from e

        if not isinstance(cfg, dict):
            raise HifConfigError('HIF配置: 基础出牌策略格式无效')
        self.fallback = cfg.get("fallback", "suggestion")

        profiles = cfg.get("priority_profiles", {}) or {}
        if not isinstance(profiles, dict):
            raise HifConfigError('HIF配置: 基础出牌优先级结构无效')
        if "priority" in cfg:
            common._hif_note_incompatible("出牌优先级")
        priority = profiles.get(profession)
        using_default = priority is None
        if using_default:
            priority = profiles.get(self.DEFAULT_PROFESSION, []) or []
        if profession != self.DEFAULT_PROFESSION and using_default:
            logger.warning(f"HIF出牌策略: 未找到「{profession}」的优先级表，沿用「{self.DEFAULT_PROFESSION}」")
        if not isinstance(priority, list) or any(not isinstance(item, dict) for item in priority):
            raise HifConfigError('HIF配置: 基础出牌优先级列表格式无效')

        self.profession = profession
        self.early_deck_compression = self._default_early_deck_compression()
        self.unconfigured_card_preference = {}
        self.prefer_customized = True
        self._last_identified_hand = None
        self._last_identified_hand_turn = None
        self._last_decided_card = None
        self._planned_custom_opts = {}
        self._sequence_custom_filters = {}
        self._sequence_pull_sources = {}
        self._sequence_ids = {}
        self._last_hand_card_count = None
        self._last_full_hand_keys = None
        self._last_full_hand_has_unknown = False
        self._last_full_hand_turn = None
        preference = (cfg.get("unconfigured_card_preference_profiles") or {}).get(profession, {})
        if isinstance(preference, dict) and (
            preference.get("mode", "none") in ("none", "mental", "active", "remaining_turns")
            and preference.get("early", "mental") in ("none", "mental", "active")
            and preference.get("late", "active") in ("none", "mental", "active")
            and type(preference.get("remaining_turns_lte", 3)) is int
            and 1 <= preference.get("remaining_turns_lte", 3) <= 99
            and type(preference.get("prefer_upgraded", False)) is bool
            and not set(preference) - {"mode", "early", "late", "remaining_turns_lte", "prefer_upgraded"}
        ):
            self.unconfigured_card_preference = preference
        else:
            logger.warning("HIF出牌策略: 未配置卡偏好配置无效，沿用无偏好")
            _log_debug(f"HIF出牌策略详情: 未配置卡偏好={preference!r}")
        self._hif_card_types = {}
        self._hif_card_rarities = {}
        try:
            with open(os.path.join(common.EXT_DIR, "catalog", "hif_target_card_catalog.json"), encoding="utf-8") as f:
                target_cards = json.load(f)
                self._hif_card_types = {self._hif_card_name(card["name"]): card["type"] for card in target_cards}
                self._hif_card_rarities = {
                    self._hif_card_name(card["name"]): card["rarity"]
                    for card in target_cards
                    if isinstance(card.get("rarity"), str) and card["rarity"]
                }
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.warning(f"HIF目标卡目录读取失败（{e}），将无法识别部分卡种类型与稀有度")
        default_unknown = 8 if profession == "全力" else 11
        unknown = (cfg.get("unknown_priority_profiles") or {}).get(profession, default_unknown)
        if isinstance(unknown, (int, float)) and not isinstance(unknown, bool) and unknown >= 0:
            self.unknown_priority = unknown
        else:
            logger.warning(f"HIF出牌策略: 未配置卡默认优先级无效，沿用{default_unknown}")
            _log_debug(f"HIF出牌策略详情: unknown_priority={unknown!r}")
            self.unknown_priority = default_unknown
        rules = (cfg.get("conditional_priority_profiles") or {}).get(profession, {})
        self.conditional_priority_rules = rules if isinstance(rules, dict) else {}
        self.hold_priority_keys, self.hold_priority_ordered = self._parse_hold_priority(cfg, profession)
        excluded = (cfg.get('no_extra_turn_profiles') or {}).get(profession, [])
        self.no_extra_turn_keys = {key for key in excluded if isinstance(key, str) and key} if isinstance(excluded, list) else set()
        conditions = {}
        condition_profiles = cfg.get("use_condition_profiles") or {}
        if not isinstance(condition_profiles, dict):
            raise HifConfigError('HIF配置: 职业使用限制配置格式无效')
        configured = condition_profiles.get(profession, {})
        if not isinstance(configured, dict):
            raise HifConfigError('HIF配置: 卡牌使用限制结构无效，不能忽略限制继续')
        for key, clauses in configured.items():
            if not isinstance(clauses, list) or len(clauses) > 3 or any(
                not isinstance(clause, dict)
                or not clause
                or set(clause) - {"state", "remaining_turns_lte", "conditions"}
                or ("state" in clause and (
                    profession not in ("全力", "強気")
                    or clause["state"] not in ("全力", "強気", "温存")
                ))
                or ("remaining_turns_lte" in clause and (
                    not isinstance(clause["remaining_turns_lte"], int)
                    or isinstance(clause["remaining_turns_lte"], bool)
                    or not 1 <= clause["remaining_turns_lte"] <= 99
                ))
                or ("conditions" in clause and (
                    not isinstance(clause["conditions"], list)
                    or not clause["conditions"]
                    or bool(hud_vision.validate_hud_conditions(clause["conditions"]))
                ))
                for clause in clauses
            ):
                logger.warning(f"HIF出牌策略: 职业「{profession}」卡牌「{key}」使用限制配置无效")
                _log_debug(f"HIF卡牌使用限制详情: 职业={profession}, 卡牌={key}, 条件={clauses!r}")
                raise HifConfigError(f'HIF配置: 卡牌「{key}」使用限制无效')
            conditions[key] = clauses
        self.use_conditions = conditions
        self.priority_index = {}
        for i, entry in enumerate(priority):
            key = entry.get("key")
            if not key:
                continue
            self.priority_index[key] = entry.get("priority", i)
        try:
            with open(common.HIF_PRIORITY_CATALOG_PATH, encoding="utf-8") as f:
                catalog = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"HIF卡目录读取失败（{e}），使用当前优先级表识别")
            catalog = {}
        self._merge_catalog_card_types(catalog)
        self._card_id_to_key = self._load_card_id_map()
        self._card_key_to_id = {name: cid for cid, name in self._card_id_to_key.items() if isinstance(name, str) and name}
        self.card_hud_rules = {}
        self._hud_required_metrics = None
        card_rule_profiles = cfg.get("card_rules_profiles")
        if isinstance(card_rule_profiles, dict) and profession in card_rule_profiles:
            self._apply_strategy_v2_battle({"card_rules": card_rule_profiles[profession]})
        self._hif_name_index = {}
        for key in dict.fromkeys([*(entry.get("key") for entry in priority), *catalog]):
            if key:
                self._hif_name_index.setdefault(self._hif_card_name(key), [key])

    @staticmethod
    def _parse_hold_priority(cfg: dict, profession: str) -> tuple[list, bool]:
        """读取全力/強気的「保留」名单与是否按顺序；缺失或无效时为空名单、先找到先保留。"""
        if profession not in ("全力", "強気"):
            return [], False
        rule = (cfg.get("hold_priority_profiles") or {}).get(profession, {})
        cards = rule.get("cards", []) if isinstance(rule, dict) else None
        if not isinstance(cards, list) or not isinstance(rule.get("ordered", False), bool):
            logger.warning("HIF保留配置: 配置格式无效，按空名单处理")
            _log_debug(f"HIF保留配置详情: {rule!r}")
            return [], False
        keys = list(dict.fromkeys(key for key in cards if isinstance(key, str) and key.strip()))
        return keys, rule.get("ordered", False)

    @staticmethod
    def _hif_card_name(text: str) -> str:
        return "".join(unicodedata.normalize("NFKC", text or "").split()).rstrip("+")

    @staticmethod
    def _hif_title_upgraded(text: str, *, complete: bool = False) -> Optional[bool]:
        title = "".join(unicodedata.normalize("NFKC", text or "").split())
        return True if title.endswith("+") else False if title and complete else None

    def _merge_catalog_card_types(self, catalog) -> None:
        """从优先级卡目录补齐目标卡目录缺失的卡种（如 眠気 的 trouble）。"""
        if not isinstance(catalog, dict):
            return
        for key, meta in catalog.items():
            if not isinstance(key, str) or not isinstance(meta, dict):
                continue
            card_type = meta.get("type")
            base = self._hif_card_name(key)
            if base and isinstance(card_type, str) and card_type:
                self._hif_card_types.setdefault(base, card_type)

    def _is_unconfigured_trouble(self, key: Optional[str]) -> bool:
        """未显式配置在 priority_index 中的 trouble 障碍卡（如 眠気）须严格沉底。"""
        if not key or key in self.priority_index:
            return False
        card_types = getattr(self, "_hif_card_types", None) or {}
        return card_types.get(self._hif_card_name(key)) == "trouble"

    @staticmethod
    def _custom_sort_rank(customized) -> int:
        """定制标记三档排序：明确已定制(0) < 未知/遮挡(1) < 明确未定制(2)。"""
        if customized is True:
            return 0
        if customized is False:
            return 2
        return 1

    @staticmethod
    def _custom_count_value(custom_count) -> int:
        if isinstance(custom_count, int) and not isinstance(custom_count, bool) and custom_count > 0:
            return custom_count
        return 0

    def _same_key_copy_rank(self, card: dict, *, prefer_upgraded: bool = True) -> tuple:
        prefer_custom = bool(getattr(self, "prefer_customized", True))
        return (
            self._custom_sort_rank(card.get("customized")) if prefer_custom else 0,
            -self._custom_count_value(card.get("custom_count")) if prefer_custom else 0,
            self._upgraded_sort_rank(card.get("upgraded")) if prefer_upgraded else 0,
            -float(card.get("conf", 0.0) or 0.0),
        )

    def _pick_best_same_key_copy(self, matches: list[dict], *, prefer_upgraded: bool = True) -> dict:
        return min(matches, key=lambda card: self._same_key_copy_rank(card, prefer_upgraded=prefer_upgraded))

    @staticmethod
    def _upgraded_sort_rank(upgraded) -> int:
        """同名副本强化排序：明确强化(0) < 未知/遮挡(1) < 明确未强化(2)。"""
        if upgraded is True:
            return 0
        if upgraded is False:
            return 2
        return 1

    @staticmethod
    def _cross_card_upgraded_rank(upgraded) -> int:
        """跨卡比较强化排序：仅加权明确强化(0)，未知与未强化平权(1)消除遮挡槽位偏置。"""
        return 0 if upgraded is True else 1

    @staticmethod
    def _upgraded_log_value(upgraded) -> str:
        if upgraded is True:
            return "已强化"
        if upgraded is False:
            return "未强化"
        return "未知"

    def _resolve_unconfigured_preference(self, remaining_turns: Optional[int]) -> tuple[str, bool, bool]:
        rule = self.unconfigured_card_preference or {}
        preferred = rule.get("mode", "none")
        rem_lte = rule.get("remaining_turns_lte", 3)
        is_late = type(remaining_turns) is int and remaining_turns <= rem_lte
        if preferred == "remaining_turns":
            preferred = (
                (rule.get("late", "active") if is_late else rule.get("early", "mental"))
                if type(remaining_turns) is int
                else "none"
            )
        prefer_upgraded = bool(rule.get("prefer_upgraded", False))
        return preferred, prefer_upgraded, is_late

    def _unconfigured_sort_key_with_meta(
        self,
        card: Mapping[str, Any],
        *,
        all_candidates: Sequence[Mapping[str, Any]],
        remaining_turns: Optional[int],
        double_active: bool,
        preferred_type: str,
        prefer_upgraded: bool,
        is_late_phase: bool,
        is_confirmed_final_turn: bool,
        remaining_card_uses: int,
    ) -> tuple[tuple, dict[str, Any]]:
        key = card.get("key")
        prefer_custom = bool(getattr(self, "prefer_customized", True))
        has_other_playable = any(
            other is not card
            and not self._is_unconfigured_trouble(other.get("key"))
            and not self._is_u4_wipe_card(other)
            for other in all_candidates
        )
        u_rank, detail = self._unconfigured_card_rank_with_meta(
            card,
            remaining_turns=remaining_turns,
            is_confirmed_final_turn=is_confirmed_final_turn,
            remaining_card_uses=remaining_card_uses,
            has_other_playable=has_other_playable,
            preferred_type=preferred_type,
            prefer_upgraded=prefer_upgraded,
            is_late_phase=is_late_phase,
            double_window_active=double_active,
        )
        sort_key = (
            1 if self._is_unconfigured_trouble(key) else 0,
            1 if (double_active and self._is_legend_card(key)) else 0,
            0 if key else 1,
            u_rank,
            self._custom_sort_rank(card.get("customized")) if prefer_custom else 0,
            -self._custom_count_value(card.get("custom_count")) if prefer_custom else 0,
            self._cross_card_upgraded_rank(card.get("upgraded")) if prefer_upgraded else 0,
            -float(card.get("conf", 0.0) or 0.0),
        )
        return sort_key, detail

    def _unconfigured_sort_key(
        self,
        card: Mapping[str, Any],
        *,
        all_candidates: Sequence[Mapping[str, Any]],
        remaining_turns: Optional[int],
        double_active: bool,
        preferred_type: str,
        prefer_upgraded: bool,
        is_late_phase: bool,
        is_confirmed_final_turn: bool,
        remaining_card_uses: int,
    ) -> tuple:
        sort_key, _detail = self._unconfigured_sort_key_with_meta(
            card,
            all_candidates=all_candidates,
            remaining_turns=remaining_turns,
            double_active=double_active,
            preferred_type=preferred_type,
            prefer_upgraded=prefer_upgraded,
            is_late_phase=is_late_phase,
            is_confirmed_final_turn=is_confirmed_final_turn,
            remaining_card_uses=remaining_card_uses,
        )
        return sort_key

    def _explain_unconfigured_choice(
        self,
        winner: Mapping[str, Any],
        w_key: tuple,
        w_meta: Mapping[str, Any],
        runner: Mapping[str, Any],
        r_key: tuple,
        r_meta: Mapping[str, Any],
        *,
        preferred_type: str,
        prefer_upgraded: bool,
        is_late_phase: bool,
        norm_pointer: Optional[str],
    ) -> str:
        """对比胜者与亚军排序元组首个分叉位，生成零黑话、零布尔/None 的纯中文因果原因。"""
        w_u, r_u = w_key[3], r_key[3]
        if w_key[0] < r_key[0] or w_u[0] < r_u[0]:
            return "避开烦恼卡"
        if w_key[1] < r_key[1] or w_u[1] < r_u[1]:
            return "追加发动期间避开L卡"
        if w_key[2] < r_key[2] or w_u[2] < r_u[2]:
            return "优先已识别卡"

        if (w_u[3], w_u[4]) < (r_u[3], r_u[4]):
            if (w_u[3], w_u[4]) == (0, 0):
                return "末回合解禁终结爆发卡"
            r_reason = str(r_meta.get("u_reason_kind") or "")
            mapped = self._U_REASON_ZH.get(r_reason)
            if mapped:
                return mapped
            if r_u[3] == 4:
                return "避开烦恼卡"
            if r_u[3] == 3:
                return "避开消耗全部资源的终结卡"
            if r_u[3] == 2:
                return "避开负面副作用卡"
            return "避开时机敏感或高风险卡"

        if w_u[5] < r_u[5]:
            if preferred_type == "mental":
                return "按偏好优先精神卡"
            if preferred_type == "active":
                return "按偏好优先行动卡"
            return "符合类型偏好"

        if w_u[6] < r_u[6]:
            w_pk, r_pk = w_u[6], r_u[6]
            div_idx = next((i for i in range(min(len(w_pk), len(r_pk))) if w_pk[i] != r_pk[i]), None)
            w_rar = str(w_meta.get("rarity") or "")
            r_rar = str(r_meta.get("rarity") or "")
            rarity_text = f"品质更高({w_rar}>{r_rar})" if (w_rar and r_rar and w_rar != r_rar) else "品质更高"
            w_tag = str(w_meta.get("growth_tag") or "")
            r_tag = str(r_meta.get("growth_tag") or "")
            is_late_or_fp = bool(is_late_phase or norm_pointer == "full_power")
            if is_late_or_fp:
                if div_idx == 0:
                    return "优先安全再动（使用数+1）卡"
                if div_idx == 1:
                    prefix = "全力爆发回合" if norm_pointer == "full_power" else "收尾"
                    return f"{prefix}优先即时出分卡" if w_pk[1] == 0 else f"{prefix}优先剩余回合内可出分卡"
                if div_idx == 2:
                    return "优先非基本卡"
                if div_idx == 3:
                    return rarity_text
                if div_idx == 4:
                    if w_pk[4] <= 1:
                        return f"优先本职业核心增益({w_tag})" if w_tag else "优先本职业核心增益"
                    return "优先带增益效果卡"
                if div_idx == 5:
                    return "优先本职业持续效果卡"
            else:
                if div_idx == 0:
                    return "前期优先持续效果卡"
                if div_idx == 1:
                    return "优先安全再动（使用数+1）卡"
                if div_idx == 2:
                    return f"优先本职业核心增益({w_tag})" if w_tag else "优先本职业核心增益"
                if div_idx == 3:
                    return "优先非基本卡"
                if self.profession == "元気":
                    if div_idx == 4:
                        if w_pk[4] == 0 and r_pk[4] == 1:
                            if w_tag and r_tag and w_tag != r_tag:
                                return f"前期优先{w_tag}成长高于{r_tag}"
                            return "前期优先干劲成长高于元气"
                        if w_pk[4] <= 1 and w_tag:
                            return f"优先本职业核心增益({w_tag})"
                        if w_pk[4] == 2 and r_pk[4] == 3:
                            return "优先带增益效果卡"
                        return "优先更高增益优先级"
                    if div_idx == 5:
                        return rarity_text
                else:
                    if div_idx == 4:
                        return rarity_text
                    if div_idx == 5:
                        if w_pk[5] <= 1 and w_tag:
                            return f"优先本职业核心增益({w_tag})"
                        if w_pk[5] == 2 and r_pk[5] == 3:
                            return "优先带增益效果卡"
                        return "优先更高增益优先级"

        if w_u[7] < r_u[7] or w_key[4] < r_key[4]:
            return "优先已定制版"
        if w_u[8] < r_u[8] or w_key[5] < r_key[5]:
            return "优先定制层数更多版本"
        if w_u[9] < r_u[9] or w_key[6] < r_key[6]:
            return "优先强化版"

        if winner.get("key") and winner.get("key") == runner.get("key"):
            wc = self._same_key_copy_rank(dict(winner), prefer_upgraded=prefer_upgraded)
            rc = self._same_key_copy_rank(dict(runner), prefer_upgraded=prefer_upgraded)
            if wc[0] < rc[0]:
                return "优先已定制版"
            if wc[1] < rc[1]:
                return "优先定制层数更多版本"
            if wc[2] < rc[2]:
                return "优先强化版"
            if wc[3] < rc[3]:
                return "同档识别置信度更高"

        if w_key[7] < r_key[7]:
            return "同档识别置信度更高"
        return "同档按手牌顺位选择"

    def _select_unconfigured_best(
        self,
        pool: list[dict],
        all_candidates: Sequence[dict],
        remaining_turns: Optional[int],
        *,
        double_active: Optional[bool] = None,
        emit_log: bool = True,
    ) -> dict:
        """L4 未配置卡透明分层择优（入口含追加发动 L 卡避让与已识别优先，内走 U1–U4 分层）。"""
        preferred, prefer_upgraded, is_late = self._resolve_unconfigured_preference(remaining_turns)
        eff_double = self._is_double_window_active() if double_active is None else bool(double_active)
        final_turn = self._is_confirmed_final_turn()
        snap = self._current_hud_snapshot()
        raw_snap = getattr(self, "_hud_snapshot", None)
        obs_rem_uses = self._resolve_extended_hud_metric("remaining_card_uses", snap, raw_snap)
        rem_uses = obs_rem_uses if (type(obs_rem_uses) is int and obs_rem_uses >= 1) else 1

        scored_entries: list[tuple[tuple, int, dict, dict[str, Any]]] = []
        for idx, card in enumerate(pool):
            s_key, detail = self._unconfigured_sort_key_with_meta(
                card,
                all_candidates=all_candidates,
                remaining_turns=remaining_turns,
                double_active=eff_double,
                preferred_type=preferred,
                prefer_upgraded=prefer_upgraded,
                is_late_phase=is_late,
                is_confirmed_final_turn=final_turn,
                remaining_card_uses=rem_uses,
            )
            scored_entries.append((s_key, idx, card, detail))
        scored_entries.sort(key=lambda item: (item[0], item[1]))
        selected = scored_entries[0][2]
        selected_key = scored_entries[0][0]
        selected_meta = scored_entries[0][3]

        if selected.get("key"):
            same_key = [c for c in pool if c.get("key") == selected.get("key")]
            if len(same_key) > 1:
                selected = self._pick_best_same_key_copy(same_key, prefer_upgraded=prefer_upgraded)
                for s_key, _idx, c, detail in scored_entries:
                    if c is selected:
                        selected_key, selected_meta = s_key, detail
                        break

        if emit_log and len(pool) >= 2:
            runner_entry = next(
                (item for item in scored_entries if item[2] is not selected and item[2].get("key") != selected.get("key")),
                None,
            )
            if runner_entry is None:
                runner_entry = next((item for item in scored_entries if item[2] is not selected), None)
            if runner_entry is not None:
                r_key, _r_idx, runner_card, r_meta = runner_entry
                norm_ptr = selected_meta.get("norm_pointer")
                phase_label = (
                    "全力爆发" if norm_ptr == "full_power"
                    else ("阶段未知" if type(remaining_turns) is not int else ("收尾" if is_late else "前期"))
                )
                policy_label = {
                    "none": "自动分层",
                    "mental": "优先精神卡",
                    "active": "优先行动卡",
                }.get(preferred, "自动分层")
                turn_text = f"剩余{remaining_turns}回合" if type(remaining_turns) is int else "剩余回合未知"
                winner_name = self._card_label(
                    selected.get("key"),
                    selected.get("upgraded"),
                    selected.get("customized"),
                    selected.get("custom_count"),
                )
                runner_name = self._card_label(
                    runner_card.get("key"),
                    runner_card.get("upgraded"),
                    runner_card.get("customized"),
                    runner_card.get("custom_count"),
                )
                winner_type = self._card_type_for_log(selected, selected_meta)
                runner_type = self._card_type_for_log(runner_card, r_meta)
                reason = self._explain_unconfigured_choice(
                    selected,
                    selected_key,
                    selected_meta,
                    runner_card,
                    r_key,
                    r_meta,
                    preferred_type=preferred,
                    prefer_upgraded=prefer_upgraded,
                    is_late_phase=is_late,
                    norm_pointer=norm_ptr,
                )
                self._hif_log_changed(
                    "unconfigured",
                    f"HIF未配置卡决策: {turn_text}({phase_label}·{policy_label})，"
                    f"选择「{winner_name}」({winner_type}) — 原因：{reason}，"
                    f"优先于「{runner_name}」({runner_type})",
                )
                compress_active = self._early_compression_active(remaining_turns) is not None
                upgraded_label = self._upgraded_log_value(selected.get("upgraded"))
                self._hif_debug_changed(
                    "unconfigured_debug",
                    f"HIF未配置卡决策详情: 策略={policy_label}, 阶段={phase_label}, "
                    f"优先强化={'是' if prefer_upgraded else '否'}, "
                    f"早中期优先出限1回卡={'是' if compress_active else '否'}, "
                    f"剩余回合={remaining_turns if type(remaining_turns) is int else '未读出'}, "
                    f"选择={winner_name}, 亚军={runner_name}, 强化={upgraded_label}, 原因={reason}",
                )
        return selected

    def _prefer_unconfigured_card(self, best: dict, candidates: list, remaining_turns: Optional[int]) -> dict:
        """保留卡名优先级；已配置同名副本择优，未配置卡转入 L4 透明分层（含追加发动 L 卡避让）。"""
        if best["key"] in self.priority_index:
            best_eff = self._full_power_priority(best, remaining_turns)[1]
            matches = [
                card for card in candidates
                if card["key"] == best["key"]
                and self._full_power_priority(card, remaining_turns)[1] == best_eff
            ]
            return self._pick_best_same_key_copy(matches) if matches else best
        rank = self._full_power_priority(best, remaining_turns)[1]
        pool = [
            card for card in candidates
            if card["key"] not in self.priority_index
            and self._full_power_priority(card, remaining_turns)[1] == rank
        ]
        if not pool:
            return best
        return self._select_unconfigured_best(pool, candidates, remaining_turns)

    def _hif_name_key(self, text: str, *, partial: bool = False) -> Optional[str]:
        name = self._hif_card_name(text)
        keys = self._hif_name_index.get(name, [])
        # 强化符号在标题末尾；「アドリブ+」不是「アドリブの基本」的截断前缀。
        complete = "".join(unicodedata.normalize("NFKC", text or "").split()).endswith("+")
        if partial and not complete and (keys or len(name) >= 3):
            keys = [key for base, entries in self._hif_name_index.items()
                    if base.startswith(name) for key in entries]
        return keys[0] if len(keys) == 1 else None

    def _card_label(
        self,
        key: Optional[str],
        upgraded: Optional[bool] = None,
        customized: Optional[bool] = None,
        custom_count: Optional[int] = None,
    ) -> str:
        return common.format_card_log_label(
            key,
            upgraded=upgraded,
            customized=customized,
            custom_count=custom_count,
        )

    def _format_pointer_state_text(self) -> str:
        if self._active_pointer_state:
            return str(self._active_pointer_state)
        if getattr(self, "_active_pointer_neutral", False):
            return "无（常态）"
        return "未识别"

    @staticmethod
    def _strip_unmet_prefix(status: str) -> str:
        text = str(status or "").strip()
        for prefix, suffix in (("未满足(", ")"), ("未满足（", "）")):
            if text.startswith(prefix) and text.endswith(suffix):
                inner = text[len(prefix):-len(suffix)].strip()
                if inner:
                    return inner
        return text

    @staticmethod
    def _format_priority_value(value) -> str:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f"{value:g}"
        return str(value)

    def _describe_hud_condition_zh(self, cond: Mapping[str, Any]) -> str:
        metric = str(cond.get("metric") or "")
        op = str(cond.get("op") or "")
        val = cond.get("value")
        metric_label = self._metric_display_label(metric)
        op_zh = {"==": "=", "!=": "≠", ">=": "≥", "<=": "≤"}.get(op, op)
        if isinstance(val, bool):
            val_zh = "是" if val else "否"
        elif metric == "attribute":
            val_zh = {"vocal": "Vocal", "dance": "Dance", "visual": "Visual"}.get(str(val), str(val))
        else:
            val_zh = str(val)
        return f"{metric_label}{op_zh}{val_zh}"

    def _format_blocked_hand_skip_reason(
        self,
        *,
        use_restricted: Sequence[tuple[dict, str]] = (),
        fp_blocked: Sequence[tuple[dict, str]] = (),
        reserved_items: Sequence[tuple[dict, Optional[str]]] = (),
    ) -> str:
        parts: list[str] = []
        if use_restricted:
            items: list[str] = []
            for card, status in use_restricted:
                label = self._card_label(
                    card.get("key"), card.get("upgraded"), card.get("customized"), card.get("custom_count"),
                )
                reason = self._strip_unmet_prefix(status)
                entry = f"「{label}」：{reason}" if reason and reason != "未设置" else f"「{label}」"
                if entry not in items:
                    items.append(entry)
            summary = "、".join(items[:3]) + (f"等{len(items)}张" if len(items) > 3 else "")
            parts.append(f"使用限制未满足（{summary}）")
        if fp_blocked:
            fp_msgs: list[str] = []
            for _card, fp_reason in fp_blocked:
                if fp_reason not in fp_msgs:
                    fp_msgs.append(fp_reason)
            parts.append(f"全力内置规则（{'；'.join(fp_msgs)}）")
        if reserved_items:
            res_msgs: list[str] = []
            for card, src in reserved_items:
                label = self._card_label(
                    card.get("key"), card.get("upgraded"), card.get("customized"), card.get("custom_count"),
                )
                entry = f"留「{label}」待「{src}」" if src else f"「{label}」仅限编排衔接"
                if entry not in res_msgs:
                    res_msgs.append(entry)
            summary = "、".join(res_msgs[:3]) + (f"等{len(res_msgs)}张" if len(res_msgs) > 3 else "")
            parts.append(f"出牌编排留卡（{summary}）")
        return "；".join(parts) if parts else "策略等待"

    def _hif_log_changed(self, slot: str, message: str, signature=None, level: str = "info") -> None:
        """同一来源内容不变时不重复写日志；内容变化时附上期间省略的次数。"""
        cache = self.__dict__.setdefault("_hif_log_last", {})
        signature = message if signature is None else signature
        last = cache.get(slot)
        if last is not None and last[0] == signature:
            last[1] += 1
            return
        if last is not None and last[1]:
            message += f"（上一条重复{last[1]}次已省略）"
        cache[slot] = [signature, 0]
        # loguru 记录调用方位置，而不是本工具函数。
        target = logger.opt(depth=1) if type(logger).__module__.startswith("loguru") else logger
        log_fn = getattr(target, level, None)
        if callable(log_fn):
            log_fn(message)

    def _hif_debug_changed(self, slot: str, message: str, signature=None) -> None:
        """与 _hif_log_changed 独立的 DEBUG 去重通道，不干扰单测对 _hif_log_changed 的拦截。"""
        cache = self.__dict__.setdefault("_hif_debug_log_last", {})
        sig = message if signature is None else signature
        last = cache.get(slot)
        if last is not None and last[0] == sig:
            last[1] += 1
            return
        if last is not None and last[1]:
            message += f"（上一条重复{last[1]}次已省略）"
        cache[slot] = [sig, 0]
        _log_debug(message)

    def _hif_log_reset(self, *slots: str) -> None:
        """清除去重记录；不传参数时全部清除。"""
        cache = self.__dict__.setdefault("_hif_log_last", {})
        debug_cache = self.__dict__.setdefault("_hif_debug_log_last", {})
        for slot in slots or list(cache):
            cache.pop(slot, None)
        for slot in slots or list(debug_cache):
            debug_cache.pop(slot, None)
            if slots:
                debug_cache.pop(f"{slot}_debug", None)

    def _hif_priority_source(self, key: Optional[str]) -> str:
        if not key:
            return "默认（暂未识别）"
        if self._is_unconfigured_trouble(key):
            return "烦恼卡沉底"
        return "卡牌配置" if key in self.priority_index else "未配置默认"

    def _apply_card_hud_priority_boosts(
        self,
        key: Optional[str],
        effective: int | float,
        reason: str,
        snapshot: hud_vision.BattleHudSnapshot,
        *,
        card: Optional[dict] = None,
    ) -> tuple[int | float, str]:
        """叠加 strategy_v2 card_rules 中的定制变体过滤与 HUD 条件 priority_boost/override。"""
        if not key:
            return effective, reason
        rules = (getattr(self, "card_hud_rules", None) or {}).get(key)
        if not rules:
            return effective, reason
        applied = []
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            if not self._card_rule_matches_variant(rule, card):
                continue
            if not self._card_rule_matches_hand(rule):
                continue
            raw_boost = rule.get("priority_boost")
            boost = 0 if raw_boost is None else raw_boost
            override = rule.get("priority_override")
            has_boost = isinstance(boost, (int, float)) and not isinstance(boost, bool) and boost != 0
            has_override = (
                override is not None
                and isinstance(override, (int, float))
                and not isinstance(override, bool)
                and override >= 0
            )
            if not has_boost and not has_override:
                continue
            conds = rule.get("conditions") or []
            if self._validate_hud_conditions(conds):
                continue
            if self._evaluate_hud_conditions(conds, snapshot, mode="all"):
                if has_override:
                    effective = override
                    applied.append(f"指定优先级={override:g}")
                if has_boost:
                    effective -= boost
                    applied.append(f"{boost:+g}")
        if not applied:
            return effective, reason
        boost_note = f"条件提前({','.join(applied)})"
        return effective, boost_note if reason == "未设置" else f"{reason}; {boost_note}"

    def _full_power_priority(self, card: dict, remaining_turns: Optional[int]) -> tuple:
        """返回基础优先级、生效优先级和条件优先级状态。"""
        key = card["key"]
        if self._is_unconfigured_trouble(key):
            return float("inf"), float("inf"), "未设置"
        base = self.priority_index.get(key, self.unknown_priority) if key else self.unknown_priority
        snapshot = self._current_hud_snapshot()
        if remaining_turns is not None and snapshot.remaining_turns != remaining_turns:
            rebuilt = hud_vision.BattleHudSnapshot.from_dict({
                **snapshot.to_dict(),
                "remaining_turns": remaining_turns,
            })
            for field in ("remaining_card_uses", "is_final_attr_turn", "turns_until_last_main_attr", "hand_card_count"):
                val = getattr(snapshot, field, None)
                if val is not None:
                    object.__setattr__(rebuilt, field, val)
            snapshot = rebuilt
        rule = self.conditional_priority_rules.get(key) if key else None
        if not isinstance(rule, dict):
            effective, reason = self._apply_card_hud_priority_boosts(key, base, "未设置", snapshot, card=card)
            return base, effective, reason
        def _invalid_rule():
            effective, summary = self._apply_card_hud_priority_boosts(key, base, "规则无效", snapshot, card=card)
            return base, effective, summary

        value = rule.get("priority")
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            return _invalid_rule()
        checks = []
        descriptions = []
        bounds = []
        for field, symbol in (('remaining_turns_gte', '≥'), ('remaining_turns_lte', '≤')):
            if field not in rule:
                continue
            limit = rule[field]
            if type(limit) is not int or limit < 0:
                return _invalid_rule()
            bounds.append((symbol, limit))
        if bounds:
            if len(bounds) == 2 and bounds[0][1] > bounds[1][1]:
                return _invalid_rule()
            checks.append(remaining_turns is not None and all(
                remaining_turns >= limit if symbol == '≥' else remaining_turns <= limit
                for symbol, limit in bounds))
            descriptions.append('且'.join(f'剩余回合{symbol}{limit}' for symbol, limit in bounds))
        power_limit = rule.get("full_power_lt")
        if self.profession in ("全力", "強気") and isinstance(power_limit, int) and not isinstance(power_limit, bool) and power_limit >= 0:
            checks.append(self._full_power_value is not None and self._full_power_value < power_limit)
            descriptions.append(f"全力值<{power_limit}")
        if "pointer_states" in rule and self.profession in ("全力", "強気"):
            states = rule["pointer_states"]
            if (not isinstance(states, list) or not states or len(set(states)) != len(states)
                    or any(state not in ("全力", "強気", "温存") for state in states)):
                return _invalid_rule()
            checks.append(self._active_pointer_state in states)
            descriptions.append(f"指针={'/'.join(states)}")
        if "conditions" in rule:
            conds = rule["conditions"]
            if not isinstance(conds, list) or not conds or self._validate_hud_conditions(conds):
                return _invalid_rule()
            checks.append(self._evaluate_hud_conditions(conds, snapshot, mode="all"))
            descriptions.append(f"战斗条件({len(conds)}项)")
        mode = rule.get("mode", "any")
        if not checks or mode not in ("any", "all"):
            return _invalid_rule()
        matched = any(checks) if mode == "any" else all(checks)
        reason = (" 或 " if mode == "any" else " 且 ").join(descriptions)
        hits = "、".join(label for label, hit in zip(descriptions, checks) if hit) or "无"
        status = "已触发" if matched else "未触发"
        effective = value if matched else base
        summary = f"{status}(规则={reason}; 命中={hits})"
        effective, summary = self._apply_card_hud_priority_boosts(key, effective, summary, snapshot, card=card)
        return base, effective, summary

    def _remaining_card_uses_log_item(self) -> Optional[str]:
        raw_snap = getattr(self, "_hud_snapshot", None)
        snap = self._current_hud_snapshot()
        val = self._resolve_extended_hud_metric("remaining_card_uses", snap, raw_snap)
        if type(val) is not int or val < 1:
            return None
        req = getattr(self, "_hud_required_metrics", None)
        if req is None:
            req = self._required_hud_metrics()
        if val >= 2 or "remaining_card_uses" in req:
            return f"技能卡使用次数={val}"
        return None

    def _select_l2_compression_card(
        self,
        scored: list[tuple[dict, int | float, int | float, str]],
        candidates: list[dict],
        *,
        compression_priority: int | float,
        comp_cfg: dict,
        remaining_turns: Optional[int],
        double_active: bool,
    ) -> Optional[dict]:
        """L2 早中期压缩区：L2a 安全再动前置（含满手防爆牌退让）→ L2b 安全限 1 回压缩卡。"""
        exclude_ids = set(comp_cfg["exclude_card_ids"])
        prioritize_extra = bool(comp_cfg["prioritize_safe_extra_play"])
        unconf_only_no_prio = comp_cfg["priority"] is None and comp_cfg["scope"] == "unconfigured_only"

        preferred_type, prefer_upgraded, is_late = self._resolve_unconfigured_preference(remaining_turns)
        final_turn = self._is_confirmed_final_turn()
        snap = self._current_hud_snapshot()
        raw_snap = getattr(self, "_hud_snapshot", None)
        hand_card_count = self._resolve_extended_hud_metric("hand_card_count", snap, raw_snap)
        obs_rem_uses = self._resolve_extended_hud_metric("remaining_card_uses", snap, raw_snap)
        rem_uses_for_u4 = obs_rem_uses if (type(obs_rem_uses) is int and obs_rem_uses >= 1) else 1

        l2a_items = []
        l2b_items = []
        for card, base, eff, _reason in scored:
            ckey = card.get("key")
            if not ckey or self._is_unconfigured_trouble(ckey):
                continue
            if eff < compression_priority:
                continue
            is_configured = ckey in self.priority_index
            if unconf_only_no_prio and is_configured:
                continue
            if is_configured:
                if base > self.unknown_priority:
                    continue
                if self._card_hit_delay_rule(card, base, eff, compression_priority, remaining_turns):
                    continue
            cid = card.get("card_id") if type(card.get("card_id")) is int else self._card_id_from_key(ckey)
            if cid is not None and cid in exclude_ids:
                continue

            is_l2a = bool(prioritize_extra and self._is_safe_extra_play_card(card))
            is_l2b = self._is_safe_compression_card(card)
            if not is_l2a and not is_l2b:
                continue

            draw_cnt = self._immediate_draw_count(card)
            will_overflow = (
                hand_card_count is not None
                and draw_cnt > 0
                and hand_card_count - 1 + draw_cnt > 5
            )
            cons = self._resolve_card_conservative_traits(card)
            has_limit = bool((cons.get("traits") or {}).get("has_limit")) if cons is not None else False
            u_key = (
                ()
                if is_configured
                else self._unconfigured_sort_key(
                    card,
                    all_candidates=candidates,
                    remaining_turns=remaining_turns,
                    double_active=double_active,
                    preferred_type=preferred_type,
                    prefer_upgraded=prefer_upgraded,
                    is_late_phase=is_late,
                    is_confirmed_final_turn=final_turn,
                    remaining_card_uses=rem_uses_for_u4,
                )
            )
            copy_rank = self._same_key_copy_rank(card, prefer_upgraded=True if is_configured else prefer_upgraded)

            if is_l2a:
                l2a_items.append({
                    "card": card,
                    "will_overflow": will_overflow,
                    "draw_count": draw_cnt,
                    "has_limit": has_limit,
                    "is_configured": is_configured,
                    "eff": eff,
                    "base": base,
                    "u_key": u_key,
                    "copy_rank": copy_rank,
                })
            if is_l2b:
                l2b_items.append({
                    "card": card,
                    "will_overflow": will_overflow,
                    "draw_count": draw_cnt,
                    "is_configured": is_configured,
                    "eff": eff,
                    "base": base,
                    "u_key": u_key,
                    "copy_rank": copy_rank,
                })

        if l2a_items:
            all_l2a_overflow = all(item["will_overflow"] for item in l2a_items)
            l2b_room = [item for item in l2b_items if not item["will_overflow"] and item["draw_count"] == 0]
            if all_l2a_overflow and type(obs_rem_uses) is int and obs_rem_uses >= 2 and l2b_room:
                chosen_b = min(
                    l2b_room,
                    key=lambda it: (
                        0 if it["is_configured"] else 1,
                        it["eff"] if it["is_configured"] else 0,
                        it["base"] if it["is_configured"] else 0,
                        it["u_key"],
                        it["copy_rank"],
                    ),
                )["card"]
                chosen_b_label = self._card_label(
                    chosen_b.get("key"),
                    chosen_b.get("upgraded"),
                    chosen_b.get("customized"),
                    chosen_b.get("custom_count"),
                )
                self._hif_log_changed(
                    "early_compress",
                    f"HIF早中期优先出限1回卡: 剩余{remaining_turns}回合，满手防抽牌溢出先打"
                    f"「{chosen_b_label}」腾出手牌空间",
                )
                self._last_l2_decision_label = "早中期优先出限1回卡"
                return chosen_b

            chosen_a_item = min(
                l2a_items,
                key=lambda it: (
                    1 if it["will_overflow"] else 0,
                    0 if it["has_limit"] else 1,
                    0 if it["is_configured"] else 1,
                    it["eff"] if it["is_configured"] else 0,
                    it["base"] if it["is_configured"] else 0,
                    it["u_key"],
                    it["copy_rank"],
                ),
            )
            chosen_a = chosen_a_item["card"]
            limit_tag = "限1回" if chosen_a_item["has_limit"] else "可循环"
            chosen_a_label = self._card_label(
                chosen_a.get("key"),
                chosen_a.get("upgraded"),
                chosen_a.get("customized"),
                chosen_a.get("custom_count"),
            )
            self._hif_log_changed(
                "early_compress_extra",
                f"HIF再动前置: 剩余{remaining_turns}回合，优先打出安全再动卡「{chosen_a_label}」（{limit_tag}）",
            )
            self._last_l2_decision_label = "安全再动前置"
            return chosen_a

        if l2b_items:
            chosen_b = min(
                l2b_items,
                key=lambda it: (
                    0 if it["is_configured"] else 1,
                    it["eff"] if it["is_configured"] else 0,
                    it["base"] if it["is_configured"] else 0,
                    it["u_key"],
                    it["copy_rank"],
                ),
            )["card"]
            chosen_b_label = self._card_label(
                chosen_b.get("key"),
                chosen_b.get("upgraded"),
                chosen_b.get("customized"),
                chosen_b.get("custom_count"),
            )
            self._hif_log_changed(
                "early_compress",
                f"HIF早中期优先出限1回卡: 剩余{remaining_turns}回合，优先打出「{chosen_b_label}」",
            )
            self._last_l2_decision_label = "早中期优先出限1回卡"
            return chosen_b
        return None

    def _pick_configured_or_plain_best(
        self,
        entries: list[tuple[dict, int | float, int | float, str]],
        candidates: list[dict],
        remaining_turns: Optional[int],
        *,
        double_active: bool,
        emit_unconfigured_log: bool = True,
    ) -> dict:
        """从非烦恼候选集合按 (eff, 追加发动避L卡, 已配置优先, 已识别优先, -conf) 择优；若落入未配置区转 L4。"""
        best, _base, best_eff, _reason = min(
            entries,
            key=lambda item: (
                item[2],
                1 if (double_active and self._is_legend_card(item[0].get("key"))) else 0,
                0 if (item[0].get("key") and item[0]["key"] in self.priority_index) else 1,
                0 if item[0].get("key") else 1,
                -float(item[0].get("conf", 0.0) or 0.0),
            ),
        )
        if best.get("key") and best["key"] in self.priority_index:
            matches = [
                card for card, _b, eff, _r in entries
                if card.get("key") == best["key"] and eff == best_eff
            ]
            return self._pick_best_same_key_copy(matches) if matches else best
        unconf_pool = [
            card for card, _b, eff, _r in entries
            if (not card.get("key") or card["key"] not in self.priority_index) and eff == best_eff
        ]
        if unconf_pool:
            return self._select_unconfigured_best(
                unconf_pool,
                candidates,
                remaining_turns,
                double_active=double_active,
                emit_log=emit_unconfigured_log,
            )
        return best

    def _filter_full_power_builtin(self, cards: list[dict], hand_keys=None) -> tuple[list[dict], list[tuple[dict, str]]]:
        """全力内置手牌配合规则过滤，返回 (保留列表, 被拦截明细列表)。"""
        keys_in_hand = (
            {key for key in hand_keys if key}
            if hand_keys is not None
            else {card["key"] for card in cards if card["key"]}
        )
        has_habatake = "羽ばたけ！+" in keys_in_hand
        has_wind = "わたしは、風！+" in keys_in_hand
        has_finisher = has_habatake or has_wind
        kept: list[dict] = []
        blocked: list[tuple[dict, str]] = []
        for card in cards:
            key = card.get("key")
            if key == "本領発揮+" and has_habatake and has_wind:
                blocked.append((card, "「本領発揮+」因手牌已有「羽ばたけ！+」与「わたしは、風！+」暂不打出"))
            elif key == "アイドルになります+" and not has_finisher:
                blocked.append((card, "「アイドルになります+」需与「羽ばたけ！+」或「わたしは、風！+」同手牌"))
            else:
                kept.append(card)
        return kept, blocked

    def _decide_unified(
        self,
        identified: list,
        *,
        hand_keys=None,
        pre_filtered: bool = False,
        empty_returns_fallback: bool = False,
        filtered_restricted_count: int = 0,
        filtered_reserved_count: int = 0,
        filtered_fp_count: int = 0,
        pre_blocked_items: Optional[dict[str, list]] = None,
    ) -> dict:
        """统一 L0–L5 单一决策引擎（全 6 职业共享，仅 L0 保留全力的显式手牌规则）。"""
        remaining_turns = self._last_turn_count
        use_restricted: list[tuple[dict, str]] = list((pre_blocked_items or {}).get("use_restricted") or ())
        fp_blocked: list[tuple[dict, str]] = list((pre_blocked_items or {}).get("fp_blocked") or ())
        reserved_items: list[tuple[dict, Optional[str]]] = list((pre_blocked_items or {}).get("reserved_items") or ())
        restricted_cnt = filtered_restricted_count
        reserved_cnt = filtered_reserved_count
        fp_cnt = filtered_fp_count
        if pre_filtered:
            candidates = list(identified)
        else:
            usable = []
            for card in identified:
                if self._allowed_by_use_conditions(card["key"], card):
                    usable.append(card)
                else:
                    _, status = self._use_condition_status(card["key"], card)
                    use_restricted.append((card, status))
            restricted_cnt += len(use_restricted)
            if identified and not usable:
                self._hif_skip_reason = self._format_blocked_hand_skip_reason(use_restricted=use_restricted)
                return {"type": "skip"}
            candidates = usable

        if self.profession == "全力" and (not pre_filtered or hand_keys is not None):
            candidates, new_fp_blocked = self._filter_full_power_builtin(candidates, hand_keys=hand_keys)
            if new_fp_blocked:
                fp_blocked.extend(new_fp_blocked)
                fp_cnt += len(new_fp_blocked)

        if not candidates:
            if empty_returns_fallback and not identified:
                logger.info("HIF出牌决策: 未获取到可识别手牌，按兜底策略出牌")
                return {"type": "fallback"}
            if use_restricted or fp_blocked or reserved_items:
                self._hif_skip_reason = self._format_blocked_hand_skip_reason(
                    use_restricted=use_restricted,
                    fp_blocked=fp_blocked,
                    reserved_items=reserved_items,
                )
            else:
                self._hif_skip_reason = "策略等待"
            return {"type": "skip"}

        double_active = self._is_double_window_active()
        scored = [(card, *self._full_power_priority(card, remaining_turns)) for card in candidates]
        non_trouble = [item for item in scored if not self._is_unconfigured_trouble(item[0].get("key"))]

        decision_reason_label = None
        if not non_trouble:
            # L5 烦恼卡沉底：仅当手牌全为未配置烦恼卡时才打出
            best = max(candidates, key=lambda c: float(c.get("conf", 0.0) or 0.0))
            decision_reason_label = "仅剩烦恼卡"
        else:
            comp_cfg = self._early_compression_active(remaining_turns)
            use_unified_l2 = (
                comp_cfg is not None
                and (comp_cfg["priority"] is not None or comp_cfg["scope"] == "unconfigured_only")
            )
            if use_unified_l2:
                compression_priority = (
                    comp_cfg["priority"] if comp_cfg["priority"] is not None else self.unknown_priority
                )
                # L1：严格高于压缩插入位（eff < compression_priority），100% 严守玩家优先级与 card_rules
                l1_entries = [item for item in non_trouble if item[2] < compression_priority]
                if l1_entries:
                    best = self._pick_configured_or_plain_best(
                        l1_entries, candidates, remaining_turns, double_active=double_active,
                    )
                else:
                    # L2：早中期压缩区（L2a 安全再动前置 → L2b 安全限 1 回压缩）
                    self._last_l2_decision_label = None
                    l2_chosen = self._select_l2_compression_card(
                        non_trouble,
                        candidates,
                        compression_priority=compression_priority,
                        comp_cfg=comp_cfg,
                        remaining_turns=remaining_turns,
                        double_active=double_active,
                    )
                    if l2_chosen is not None:
                        best = l2_chosen
                        decision_reason_label = getattr(self, "_last_l2_decision_label", None) or "早中期优先出限1回卡"
                    else:
                        # L3 → L4 → L5（压底已配置卡）
                        best = self._pick_configured_or_plain_best(
                            non_trouble, candidates, remaining_turns, double_active=double_active,
                        )
            elif comp_cfg is not None and comp_cfg["scope"] == "include_configured":
                # 旧版 scope=include_configured（未设 priority）：预判阶段先不输出未配置竞争日志，防止与 L2 压缩冲突
                best = self._pick_configured_or_plain_best(
                    non_trouble,
                    candidates,
                    remaining_turns,
                    double_active=double_active,
                    emit_unconfigured_log=False,
                )
                best_key = best.get("key")
                if not best_key or best_key not in self.priority_index:
                    # 全未配置牌池下，旧版 include_configured 同样运行 L2a/L2b 压缩
                    self._last_l2_decision_label = None
                    l2_chosen = self._select_l2_compression_card(
                        non_trouble,
                        candidates,
                        compression_priority=self.unknown_priority,
                        comp_cfg={**comp_cfg, "priority": None, "scope": "unconfigured_only"},
                        remaining_turns=remaining_turns,
                        double_active=double_active,
                    )
                    if l2_chosen is not None:
                        best = l2_chosen
                        decision_reason_label = getattr(self, "_last_l2_decision_label", None) or "早中期优先出限1回卡"
                    else:
                        best = self._pick_configured_or_plain_best(
                            non_trouble,
                            candidates,
                            remaining_turns,
                            double_active=double_active,
                            emit_unconfigured_log=True,
                        )
                else:
                    self._last_l2_decision_label = None
                    compressed = self._apply_early_deck_compression(best, candidates, remaining_turns)
                    if compressed is not best:
                        best = compressed
                        decision_reason_label = getattr(self, "_last_l2_decision_label", None) or "早中期优先出限1回卡"
            else:
                best = self._pick_configured_or_plain_best(
                    non_trouble, candidates, remaining_turns, double_active=double_active,
                )

        self._last_decided_card = best
        base, effective, reason = self._full_power_priority(best, remaining_turns)
        _, use_status = self._use_condition_status(best["key"], best)
        best_upgraded = best.get("upgraded")
        best_label = self._card_label(
            best["key"], best_upgraded, best.get("customized"), best.get("custom_count"),
        )
        priority_source = self._hif_priority_source(best["key"])
        rule_triggered = ("已触发" in reason) or ("条件提前" in reason)
        if decision_reason_label is not None:
            reason_label = decision_reason_label
        elif not best["key"]:
            reason_label = "默认（暂未识别）"
        elif effective != base:
            direction = "条件规则提前" if effective < base else "条件规则延后"
            reason_label = (
                f"{direction}（优先级{self._format_priority_value(base)}→{self._format_priority_value(effective)}）"
            )
        elif rule_triggered:
            reason_label = f"条件规则命中（优先级{self._format_priority_value(effective)}）"
        elif best["key"] in self.priority_index:
            reason_label = "按优先级"
        else:
            reason_label = "未配置默认"
        hand_names = "、".join(
            self._card_label(card["key"], card.get("upgraded"), card.get("customized"), card.get("custom_count"))
            for card, _, _, _ in scored
        )
        total_filtered = restricted_cnt + reserved_cnt + fp_cnt
        if total_filtered > 0:
            filter_tags = []
            if restricted_cnt > 0:
                filter_tags.append("受限")
            if reserved_cnt > 0:
                filter_tags.append("留卡")
            if fp_cnt > 0:
                filter_tags.append("规则跳过")
            hand_part = f"候选：{hand_names}（另有{total_filtered}张{'/'.join(filter_tags)}）"
        else:
            hand_part = f"手牌：{hand_names}"
        rem_uses_note = self._remaining_card_uses_log_item()
        info_parts = [reason_label, hand_part]
        state_note = ""
        pointer_text = self._format_pointer_state_text()
        if self.profession == "全力":
            state_items = [
                f"指针状态={pointer_text}",
                f"全力值={self._full_power_value if self._full_power_value is not None else '未读出'}",
            ]
            if remaining_turns is not None:
                state_items.append(f"剩余{remaining_turns}回合")
            state_note = "，".join(state_items)
            info_parts.append(state_note)
        elif self.profession == "強気":
            state_items = [f"指针状态={pointer_text}"]
            if remaining_turns is not None:
                state_items.append(f"剩余{remaining_turns}回合")
            state_note = "，".join(state_items)
            info_parts.append(state_note)
        elif remaining_turns is not None:
            info_parts.append(f"剩余{remaining_turns}回合")
        if rem_uses_note:
            info_parts.append(rem_uses_note)
        info_msg = f"HIF出牌决策: 拟出牌「{best_label}」（{'；'.join(info_parts)}）"

        debug_details = (
            [f"生效优先级={effective}", f"基础优先级={base}"]
            if self.profession == "全力"
            else [f"优先级={effective}"]
        )
        debug_details.append(f"强化={self._upgraded_log_value(best_upgraded)}")
        if reason != "未设置":
            debug_details.append(f"条件={reason}")
        if use_status != "未设置":
            debug_details.append(f"限制={use_status}")
        if rem_uses_note:
            debug_details.append(rem_uses_note)
        debug_details.append(f"优先级来源={priority_source}")
        if self.profession in ("全力", "強気"):
            debug_details.append(f"当前指针状态={pointer_text}")
        if self.profession == "全力":
            debug_details.append(f"剩余回合={remaining_turns if remaining_turns is not None else '未读出'}")
            debug_details.append(f"全力值={self._full_power_value if self._full_power_value is not None else '未读出'}")
        scored_tuples = [
            (
                self._card_label(c["key"], c.get("upgraded"), c.get("customized"), c.get("custom_count")),
                actual,
            )
            for c, _, actual, _ in scored
        ]
        debug_msg = (
            f"HIF出牌决策详情: 依据={reason_label}, 候选手牌={scored_tuples}"
            f" → 拟出牌={best_label}({', '.join(debug_details)})"
        )
        if self.profession == "全力":
            self._hif_log_changed("decide", info_msg)
            self._hif_debug_changed("decide_debug", debug_msg)
        else:
            decide_sig = (
                remaining_turns,
                [(c["key"], c.get("upgraded"), c.get("customized"), c.get("custom_count")) for c in candidates],
                best["key"],
                best_upgraded,
                best.get("customized"),
                best.get("custom_count"),
                reason_label,
                state_note,
                rem_uses_note,
                total_filtered,
            )
            self._hif_log_changed("decide", info_msg, signature=decide_sig)
            self._hif_debug_changed("decide_debug", debug_msg, signature=decide_sig)
        return {"type": "play", "box": best["box"], "combo": None, "key": best["key"]}

    def _decide_full_power(self, identified: list, hand_keys=None) -> dict:
        """全力职业兼容入口：转发至统一 L0–L5 决策流水线。"""
        return self._decide_unified(identified, hand_keys=hand_keys)

    def _release_paired_card(self, key: Optional[str], *, mark_before_failed: bool = False) -> None:
        self._paired_card = None
        self._paired_deadline = None
        self._paired_unusable_count = 0
        if mark_before_failed and key:
            failed = getattr(self, "_sequence_before_failed", None)
            if isinstance(failed, set):
                failed.add(key)

    def _decide(
        self,
        context: Context,
        identified: list,
        *,
        full_hand_keys=None,
        full_hand_has_unknown: Optional[bool] = None,
    ) -> dict:
        if isinstance(identified, list):
            self._last_identified_hand = list(identified)
            self._last_identified_hand_turn = (self._current_rollover_epoch(), getattr(self, "_last_turn_count", None))
        prev_fk = self.__dict__.get("_active_full_hand_keys", None)
        prev_fu = self.__dict__.get("_active_full_hand_has_unknown", None)
        if full_hand_keys is not None or full_hand_has_unknown is not None:
            self._active_full_hand_keys = full_hand_keys
            self._active_full_hand_has_unknown = full_hand_has_unknown
        self._last_decided_card = None
        try:
            decision = self._decide_card(context, identified)
            if decision["type"] == "play" and decision.get("key"):
                key = decision["key"]
                matches = [card for card in identified if card["key"] == key]
                if len(matches) > 1:
                    chosen = next((c for c in matches if c.get("box") == decision.get("box")), None)
                    eligible = [c for c in matches if self._use_condition_status(key, c)[0]]
                    role = decision.get("followup_role")
                    if role == "target":
                        tf = self._sequence_custom_filter(decision.get("followup_source"), "target")
                        eligible = [c for c in eligible if self._card_matches_custom_filter(c, tf)]
                    elif role in ("start", "repeat"):
                        sf = self._sequence_custom_filter(key, "source")
                        eligible = [c for c in eligible if self._card_matches_custom_filter(c, sf)]
                    if (
                        chosen is not None
                        and chosen in eligible
                        and role is None
                        and self._paired_card is None
                        and not decision.get("pull_source_lock")
                    ):
                        rem = getattr(self, "_last_turn_count", None)
                        chosen_eff = self._full_power_priority(chosen, rem)[1]
                        same_eff = [
                            c for c in eligible
                            if self._full_power_priority(c, rem)[1] == chosen_eff
                        ]
                        if same_eff:
                            eligible = same_eff
                    if eligible:
                        best = self._pick_best_same_key_copy(eligible)
                        self._last_decided_card = best
                        decision = {**decision, "box": best["box"]}
                elif len(matches) == 1:
                    self._last_decided_card = matches[0]
            return decision
        finally:
            self._active_full_hand_keys = prev_fk
            self._active_full_hand_has_unknown = prev_fu

    def _decide_card(self, context: Context, identified: list) -> dict:
        self._hif_skip_reason = None
        if self._paired_card is not None:
            key = self._paired_card['key']
            if _hif_recovery.now() >= self._paired_deadline:
                self._recover_paired_drink(context)
                return self._decide_card(context, identified)
            key_matches = [card for card in identified if card['key'] == key]
            allowed_matches = []
            last_status = "未设置"
            if key_matches:
                for card in key_matches:
                    ok, status = self._use_condition_status(key, card)
                    if ok:
                        allowed_matches.append(card)
                    else:
                        last_status = status
                allowed = bool(allowed_matches)
            else:
                allowed, last_status = self._use_condition_status(key)
            if not allowed:
                transient_extra = (
                    not key_matches
                    and key in self.no_extra_turn_keys
                    and not getattr(self, "_extra_turn_read_confirmed", False)
                )
                if not transient_extra:
                    reason_text = self._strip_unmet_prefix(last_status)
                    logger.warning(
                        f"HIF出牌编排: 前置用饮后「{key}」不再满足使用限制（{reason_text}），解除锁定并重新决策"
                    )
                    self._release_paired_card(key, mark_before_failed=True)
                    return self._decide_card(context, identified)
                return {'type': 'retry'}
            if allowed_matches:
                best = self._pick_best_same_key_copy(allowed_matches)
                self._last_decided_card = best
                return {**self._paired_card, 'box': best['box']}
            return {'type': 'retry'}
        if self._followups is not None:
            return self._decide_followup(context, identified)
        return self._decide_legacy(context, identified)

    def _card_reserve_source(
        self,
        state: Followups,
        card: dict,
        *,
        source_allowed,
        confirmed_final_turn: bool,
    ) -> tuple[bool, Optional[str]]:
        """判断卡牌是否被编排留卡拦截，返回 (是否放行, 留卡起始卡名或 None)。"""
        key = card.get("key")
        if key is None:
            allowed = state.ordinary_allowed(
                None, source_allowed=source_allowed, confirmed_final_turn=confirmed_final_turn,
            )
            return allowed, None
        for src, rule in state.rules.items():
            if key not in (rule.get("targets") or ()):
                continue
            if not state._reserved(
                src, rule, source_allowed=source_allowed, confirmed_final_turn=confirmed_final_turn,
            ):
                continue
            target_filter = self._sequence_custom_filter(src, "target")
            if target_filter == "any" or self._card_matches_custom_filter(card, target_filter):
                return False, src
        return True, None

    def _ordinary_card_allowed(
        self,
        state: Followups,
        card: dict,
        *,
        source_allowed,
        confirmed_final_turn: bool,
    ) -> bool:
        allowed, _ = self._card_reserve_source(
            state, card, source_allowed=source_allowed, confirmed_final_turn=confirmed_final_turn,
        )
        return allowed

    def _decide_followup(self, context, identified):
        state = self._followups
        final_turn_clear = self._is_confirmed_final_turn()
        double_active = self._has_active_double_effect()
        candidates = []
        use_restricted: list[tuple[dict, str]] = []
        for card in identified:
            if self._allowed_by_use_conditions(card['key'], card):
                candidates.append(card)
            else:
                _, status = self._use_condition_status(card['key'], card)
                use_restricted.append((card, status))
        fp_blocked: list[tuple[dict, str]] = []
        if self.profession == '全力':
            candidates, fp_blocked = self._filter_full_power_builtin(candidates)
        restricted_hand = bool(identified) and not candidates
        if restricted_hand:
            self._hif_skip_reason = self._format_blocked_hand_skip_reason(
                use_restricted=use_restricted,
                fp_blocked=fp_blocked,
            )
        if state.active:
            cur_lock = getattr(self, "_pull_source_locked_card", None)
            if isinstance(cur_lock, Mapping) and cur_lock.get("card_name") == state.active:
                self._clear_pull_source_lock()
            rule = state.rules[state.active]
            target_filter = self._sequence_custom_filter(state.active, "target")
            skipped_double_legend: list[str] = []
            skipped_custom_filter: list[str] = []
            skipped_use_restricted: list[str] = []
            for key in rule['targets']:
                key_in_candidates = [card for card in candidates if card['key'] == key]
                matches = [
                    card for card in key_in_candidates
                    if self._card_matches_custom_filter(card, target_filter)
                ]
                if not matches:
                    if key_in_candidates:
                        skipped_custom_filter.append(key)
                    elif any(card.get('key') == key for card, _ in use_restricted):
                        skipped_use_restricted.append(key)
                    continue
                if double_active and self._is_legend_card(key):
                    skipped_double_legend.append(key)
                    self._hif_log_changed(
                        "double_legend_target",
                        f"HIF出牌编排: 当前已有追加发动效果，L卡「{key}」不触发追加发动，暂不衔接",
                    )
                    continue
                card = self._pick_best_same_key_copy(matches)
                self._last_decided_card = card
                card_upgraded = card.get("upgraded")
                target_label = self._card_label(
                    key, card_upgraded, card.get("customized"), card.get("custom_count"),
                )
                rem_uses_note = self._remaining_card_uses_log_item()
                rem_suffix = f"；{rem_uses_note}" if rem_uses_note else ""
                self._hif_log_changed(
                    "followup_target",
                    f"HIF出牌编排: 「{state.active}」→「{target_label}」，按候选顺序衔接{rem_suffix}",
                )
                self._hif_debug_changed(
                    "followup_target_debug",
                    f"HIF出牌编排详情: 起始={state.active}, 目标={target_label}, "
                    f"强化={self._upgraded_log_value(card_upgraded)}{rem_suffix}",
                )
                return {'type': 'play', 'key': key, 'box': card['box'], 'combo': None,
                        'followup_role': 'target', 'followup_source': state.active}
            if state.full_wait:
                if self._sequence_waiting_drinks(context):
                    return {'type': 'retry'}
                source_filter = self._sequence_custom_filter(state.active, "source")
                matches = [
                    card for card in candidates
                    if card['key'] == state.active and self._card_matches_custom_filter(card, source_filter)
                ]
                if matches:
                    if double_active:
                        double_effect = getattr(self._current_hud_snapshot(), "double_card_effect", None)
                        pending = getattr(self, "_double_effect_pending_count", 0)
                        self._hif_log_changed(
                            "double_repeat",
                            f"HIF出牌编排: 当前已有追加发动效果，避免重复打出「{state.active}」",
                        )
                        self._hif_debug_changed(
                            "double_repeat_debug",
                            f"HIF出牌编排详情: 追加发动状态(hud={double_effect}, pending={pending})，避免重复打出「{state.active}」",
                        )
                    else:
                        card = self._pick_best_same_key_copy(matches)
                        self._last_decided_card = card
                        repeat_label = self._card_label(
                            card.get("key"), card.get("upgraded"), card.get("customized"), card.get("custom_count"),
                        )
                        self._hif_log_changed(
                            "followup_repeat",
                            f"HIF出牌编排: 等待后续卡期间再次打出「{repeat_label}」",
                        )
                        return {'type': 'play', 'key': state.active, 'box': card['box'], 'combo': None, 'followup_role': 'repeat'}
                if state.skips < rule['wait_turns'] and not final_turn_clear:
                    if self._followup_skip_turn is not None or self._last_turn_count is None:
                        if self._followup_skip_deadline is None:
                            self._followup_skip_deadline = _hif_recovery.now() + self.TIME_OUT
                        if _hif_recovery.now() >= self._followup_skip_deadline:
                            raise common.HifBattleFatalError('HIF出牌编排: 空过后未能确认回合变化')
                        return {'type': 'retry'}
                    self._followup_skip_epoch = self._current_rollover_epoch()
                    targets_text = "、".join(f"「{t}」" for t in rule['targets'][:2])
                    if len(rule['targets']) > 2:
                        targets_text += f"等{len(rule['targets'])}张"
                    self._hif_skip_reason = (
                        f"出牌编排「{state.active}」等待后续卡"
                        f"（{targets_text}，第{state.skips + 1}/{rule['wait_turns']}回合）"
                    )
                    return {'type': 'skip'}
            if final_turn_clear and state.full_wait and state.skips < rule['wait_turns']:
                logger.info(f"HIF出牌编排: 「{state.active}」末回合无追加回合，不再等待后续卡并解除衔接")
                self._followup_skip_turn = None
                self._followup_skip_deadline = None
                self._followup_skip_epoch = None
            elif skipped_double_legend:
                l_names = "、".join(f"「{k}」" for k in skipped_double_legend)
                logger.info(f"HIF出牌编排: 「{state.active}」目标L卡（{l_names}）不触发追加发动，解除衔接")
            elif skipped_custom_filter:
                cf_names = "、".join(f"「{k}」" for k in skipped_custom_filter)
                logger.info(f"HIF出牌编排: 「{state.active}」后续卡（{cf_names}）未满足定制筛选，解除衔接")
            elif skipped_use_restricted:
                ur_names = "、".join(f"「{k}」" for k in skipped_use_restricted)
                logger.info(f"HIF出牌编排: 「{state.active}」后续卡（{ur_names}）未满足使用限制，解除衔接")
            elif state.full_wait and rule['wait_turns'] > 0 and state.skips >= rule['wait_turns']:
                logger.info(
                    f"HIF出牌编排: 「{state.active}」已空过 {state.skips}/{rule['wait_turns']} 回合仍未抽到后续卡，解除衔接"
                )
            else:
                logger.info(f"HIF出牌编排: 「{state.active}」当手无可用后续卡，解除衔接")
            state.release()

        locked_decision = self._decide_pull_source_lock(identified)
        if locked_decision is not None:
            self._hif_skip_reason = None
            if locked_decision["type"] == "play":
                dec_key = locked_decision.get("key")
                lock_name = (getattr(self, "_pull_source_locked_card", None) or {}).get("card_name")
                rule_key = dec_key if dec_key in state.rules else (lock_name if lock_name in state.rules else None)
                if rule_key and self._sequence_hud_allowed(rule_key):
                    chosen_card = self._last_decided_card
                    source_filter = self._sequence_custom_filter(rule_key, "source")
                    if self._card_matches_custom_filter(chosen_card, source_filter):
                        locked_decision["key"] = rule_key
                        locked_decision["followup_role"] = "start"
            return locked_decision

        def reserve_allowed(src: str) -> bool:
            if (
                final_turn_clear
                and isinstance(state.rules.get(src), dict)
                and state.rules[src].get('target_policy') in ('reserve_first', 'combo_only')
            ):
                return False
            return self._sequence_reserve_allowed(src)

        usable_candidates = candidates
        kept_candidates: list[dict] = []
        reserved_items: list[tuple[dict, Optional[str]]] = []
        for card in candidates:
            allowed_ord, res_src = self._card_reserve_source(
                state, card, source_allowed=reserve_allowed, confirmed_final_turn=final_turn_clear,
            )
            if allowed_ord:
                kept_candidates.append(card)
            else:
                reserved_items.append((card, res_src))
        candidates = kept_candidates
        if not candidates:
            self._hif_skip_reason = self._format_blocked_hand_skip_reason(
                use_restricted=use_restricted,
                fp_blocked=fp_blocked,
                reserved_items=reserved_items,
            )
            return {'type': 'skip'}
        effective_keys = None
        if self.profession == '全力':
            effective_keys = {card['key'] for card in candidates if card['key']}
            if (
                'アイドルになります+' in effective_keys
                and not (effective_keys & {'羽ばたけ！+', 'わたしは、風！+'})
                and 'アイドルになります+' in state.rules
                and self._sequence_hud_allowed('アイドルになります+')
            ):
                usable_keys = {card['key'] for card in usable_candidates if card['key']}
                self_targets = set(state.rules['アイドルになります+'].get('targets') or ())
                for finisher in ('羽ばたけ！+', 'わたしは、風！+'):
                    if finisher in usable_keys and finisher in self_targets and state.ordinary_allowed(
                        finisher,
                        source_allowed=lambda src: src != 'アイドルになります+' and reserve_allowed(src),
                    ):
                        effective_keys.add(finisher)
        decision = self._decide_unified(
            candidates,
            hand_keys=effective_keys,
            pre_filtered=True,
            filtered_restricted_count=len(use_restricted),
            filtered_reserved_count=len(reserved_items),
            filtered_fp_count=len(fp_blocked),
            pre_blocked_items={
                "use_restricted": use_restricted,
                "fp_blocked": fp_blocked,
                "reserved_items": reserved_items,
            },
        )
        if decision['type'] == 'play' and decision.get('key') in state.rules and self._sequence_hud_allowed(decision.get('key')):
            chosen_card = self._last_decided_card or next(
                (c for c in candidates if c.get('box') == decision.get('box')), None,
            )
            source_filter = self._sequence_custom_filter(decision['key'], "source")
            if self._card_matches_custom_filter(chosen_card, source_filter):
                decision['followup_role'] = 'start'
        return decision

    def _decide_legacy(self, context: Context, identified: list) -> dict:
        """通用兼容入口：锁打判定后转发至统一 L0–L5 决策流水线。"""
        _ = context
        locked_decision = self._decide_pull_source_lock(identified)
        if locked_decision is not None:
            return locked_decision
        return self._decide_unified(identified, empty_returns_fallback=(self.profession != "全力"))

    def _use_condition_status(self, key: Optional[str], card: Optional[dict] = None) -> tuple[bool, str]:
        """返回当前卡是否满足使用限制，以及便于排查的命中组说明。"""
        if key in self.no_extra_turn_keys and (not self._extra_turn_read_confirmed or self._pending_extra_turns != 0):
            status = (
                f'尚有+{self._pending_extra_turns}追加回合'
                if self._extra_turn_read_confirmed and self._pending_extra_turns is not None
                else '追加回合标记未确认'
            )
            return False, f'有追加回合时不使用({status})'
        snapshot = self._current_hud_snapshot()
        card_rules = (getattr(self, "card_hud_rules", None) or {}).get(key) if key else None
        if card_rules:
            played_counts = getattr(self, "_card_played_counts", None) or {}
            used = int(played_counts.get(key, 0))
            gate_results = []
            gate_fail_reasons: list[str] = []
            for rule in card_rules:
                if not isinstance(rule, dict):
                    continue
                if not self._card_rule_matches_variant(rule, card):
                    continue
                conds = rule.get("conditions") or []
                has_hand_contains = bool(
                    rule.get("hand_contains_card_ids") or rule.get("hand_contains_card_names")
                )
                has_hand_excludes = bool(
                    rule.get("hand_excludes_card_ids") or rule.get("hand_excludes_card_names")
                )
                has_hand_conds = has_hand_contains or has_hand_excludes
                conds_matched = (
                    True
                    if not conds
                    else (
                        not self._validate_hud_conditions(conds)
                        and self._evaluate_hud_conditions(conds, snapshot, mode="all")
                    )
                )
                hand_matched = self._card_rule_matches_hand(rule)
                rule_matched = conds_matched and hand_matched
                limit = rule.get("max_uses_per_battle")
                if (
                    isinstance(limit, int)
                    and not isinstance(limit, bool)
                    and limit >= 0
                    and rule_matched
                    and used >= limit
                ):
                    return False, f"已达本场使用上限({used}/{limit})"
                raw_boost = rule.get("priority_boost")
                boost = 0 if raw_boost is None else raw_boost
                override = rule.get("priority_override")
                gate_flag = rule.get("gate")
                is_gate = gate_flag if isinstance(gate_flag, bool) else (boost == 0 and override is None)
                if (conds or has_hand_conds) and is_gate:
                    gate_results.append(rule_matched)
                    if not rule_matched:
                        fail_parts: list[str] = []
                        if conds and not conds_matched:
                            for cond in conds:
                                if isinstance(cond, Mapping) and (
                                    self._validate_hud_condition(cond)
                                    or not self._evaluate_hud_condition(cond, snapshot)
                                ):
                                    fail_parts.append(self._describe_hud_condition_zh(cond))
                        if has_hand_conds and not hand_matched:
                            if has_hand_contains:
                                req_names = list(rule.get("hand_contains_card_names") or ())
                                fail_parts.append(
                                    f"手牌需含{'/'.join(f'「{n}」' for n in req_names[:2])}"
                                    if req_names else "手牌包含未满足"
                                )
                            if has_hand_excludes:
                                excl_names = list(rule.get("hand_excludes_card_names") or ())
                                fail_parts.append(
                                    f"手牌不能含{'/'.join(f'「{n}」' for n in excl_names[:2])}"
                                    if excl_names else "手牌不含未满足"
                                )
                        if fail_parts:
                            gate_fail_reasons.append("且".join(fail_parts))
            if gate_results and not any(gate_results):
                if gate_fail_reasons:
                    return False, f"未满足({' 或 '.join(dict.fromkeys(gate_fail_reasons))})"
                return False, "未满足战斗使用条件"
        clauses = self.use_conditions.get(key) if key else None
        if not clauses:
            return True, "未设置"
        groups = []
        for index, clause in enumerate(clauses, 1):
            checks = []
            labels = []
            if "state" in clause:
                labels.append(f"指针状态={clause['state']}")
                checks.append(clause["state"] == self._active_pointer_state)
            if "remaining_turns_lte" in clause:
                labels.append(f"剩余≤{clause['remaining_turns_lte']}回合")
                checks.append(
                    self._last_turn_count is not None
                    and self._last_turn_count <= clause["remaining_turns_lte"]
                )
            if "conditions" in clause:
                conds = clause["conditions"]
                labels.append(f"战斗条件({len(conds) if isinstance(conds, list) else 0}项)")
                checks.append(
                    isinstance(conds, list)
                    and bool(conds)
                    and not self._validate_hud_conditions(conds)
                    and self._evaluate_hud_conditions(conds, snapshot, mode="all")
                )
            description = "且".join(labels)
            groups.append(description)
            if checks and all(checks):
                return True, f"第{index}组已满足({description})"
        return False, f"未满足({' 或 '.join(groups)})"

    def _allowed_by_use_conditions(self, key: Optional[str], card: Optional[dict] = None) -> bool:
        """组内同时满足、组间满足任一；无法确认状态或回合时不猜测。"""
        allowed, status = self._use_condition_status(key, card)
        if allowed:
            return True
        state_part = (
            f"，当前指针状态={self._format_pointer_state_text()}"
            if self.profession in ("全力", "強気")
            else ""
        )
        turn_text = f"剩余{self._last_turn_count}回合" if self._last_turn_count is not None else "剩余回合未读出"
        self._hif_log_changed(
            f"use:{key}",
            f"HIF卡牌使用限制: 「{key}」{status}{state_part}，{turn_text}，本次不选",
            level="debug",
        )
        return False

    @staticmethod
    def _get_card_info(results: list, *, y_min: int = 840, y_max: int = 1000, image=None):
        """统计手牌有效范围内各类框数量（统一过滤、过宽裁切、强 useless 压制与亮牌救回）并返回最高分建议/可用牌框。"""
        from extensions.hif import battle_vision as bv

        def _iou(a: list, b: list) -> float:
            ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
            ix1, iy1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
            inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
            union = a[2] * a[3] + b[2] * b[3] - inter
            return inter / union if union > 0 else 0.0

        valid_items = []
        for res in results or ():
            label = getattr(res, "label", None)
            if label not in ("cards", "suggestions", "useless"):
                continue
            box = common.coerce_box4(getattr(res, "box", None), require_positive=True)
            score = getattr(res, "score", 0.0) or 0.0
            if (
                box is None
                or score < 0.5
                or not (y_min <= box[1] <= y_max)
                or not (0 <= box[0] < 720 and box[2] >= 90 and 180 <= box[3] <= 330 and box[1] + box[3] <= 1170)
            ):
                continue
            valid_items.append((label, bv.trim_overwide_hand_box(box, score), float(score)))

        all_boxes = [box for _, box, _ in valid_items]
        true_useless = []
        rescued_cards = []
        for label, box, score in valid_items:
            if label != "useless":
                continue
            if image is not None and bv.is_bright_playable_hand_card(image, box, neighbor_boxes=all_boxes):
                rescued_cards.append((box, score))
            else:
                true_useless.append((box, score))

        strong_useless = [(box, score) for box, score in true_useless if score >= 0.80]

        def _suppressed(box: list, score: float) -> bool:
            cx = box[0] + box[2] // 2
            for u_box, u_score in strong_useless:
                if u_score < score + 0.15:
                    continue
                if abs(cx - (u_box[0] + u_box[2] // 2)) <= 25 and _iou(box, u_box) >= 0.65:
                    return True
            return False

        label_counts = Counter()
        suggestions_box = [0, 0, 1, 1]
        best_box = [0, 0, 1, 1]
        suggestions_score = -1.0
        best_score = -1.0
        label_counts["useless"] = len(true_useless)
        for label, box, score in valid_items:
            if label == "useless" or _suppressed(box, score):
                continue
            label_counts[label] += 1
            if label == "suggestions" and score > suggestions_score:
                suggestions_score = score
                suggestions_box = box
            elif label == "cards" and score > best_score:
                best_score = score
                best_box = box
        for box, score in rescued_cards:
            label_counts["cards"] += 1
            if score > best_score:
                best_score = score
                best_box = box
        return label_counts["suggestions"], label_counts["useless"], label_counts["cards"], suggestions_box, best_box
