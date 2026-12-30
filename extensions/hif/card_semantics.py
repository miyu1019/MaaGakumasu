"""Structured HIF card & customization semantics registry (pure Python, zero maa import)."""

from __future__ import annotations

from functools import lru_cache
import json
import math
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

SEMANTICS_SCHEMA_VERSION = 1
CARD_SEMANTICS_FILENAME = "hif_card_semantics.json"
DEFAULT_SEMANTICS_PATH = Path(__file__).resolve().parent / "catalog" / CARD_SEMANTICS_FILENAME
DEFAULT_DRINK_CATALOG_PATH = Path(__file__).resolve().parent / "catalog" / "hif_drink_catalog.json"

BOOST_EXTRACT_DRINK_ID = 12
WADAI_FUTTOU_CARD_ID = 776
KYAKKOU_CARD_ID = 762
TODOITE_CARD_ID = 153
TROUBLE_CARD_ID = 23
REMOVES_LIMIT_OPTION_ID = 37
GRANTS_EXTRA_PLAY_OPTION_ID = 38
HAZARD_CUSTOM_OPTION_IDS: frozenset[int] = frozenset({37, 42, 43, 89, 93, 94})
RESOURCE_COST_REDUCTION_OPTION_IDS: frozenset[int] = frozenset({31, 32, 33, 34, 35, 104})

CARD_TRAIT_KEYS = (
    "has_limit",
    "unique_dup_forbidden",
    "extra_play",
    "immediate_extra_play",
    "stance_change",
    "has_play_condition",
    "multi_hit_score",
    "direct_stamina_cost",
    "direct_stamina_cost_value",
    "base_cost_value",
    "resource_buff_cost",
    "has_growth",
    "force_initial_hand",
    "legend_double_immune",
    "retain_hold",
    "in_battle_upgrade",
    "double_next_card",
    "extra_turn",
    "consumes_all_genki",
    "consumes_all_resource",
    "adds_deck_cards",
    "draw_or_move",
    "has_triggered_effects",
    "compression_timing_sensitive",
    "compression_tier",
)

VALID_COMPRESSION_TIERS = ("safe_free", "safe_normal", "timing_sensitive", "risky", "none")

CUSTOMIZATION_TRAIT_KEYS = (
    "grants_extra_play",
    "removes_limit",
    "adds_retain",
    "forces_initial_hand",
    "adds_in_battle_upgrade",
    "adds_extra_turn",
    "stance_mod",
    "cost_delta",
    "condition_changed",
)

_STANCE_MAP = {
    "strength": "strong",
    "strength2": "strong",
    "preservation": "preservation",
    "preservation2": "preservation",
    "fullPower": "full_power",
    "fullPower2": "full_power",
    "leisure": "leisure",
}

_SET_STANCE_RE = re.compile(r"\bsetStance\(([A-Za-z0-9_]+)\)")
_EXTRA_PLAY_RE = re.compile(r"\bcardUsesRemaining\+=")
_SCORE_ADD_RE = re.compile(r"(?<!g\.)\bscore\+=")
_SELF_SCORE_TIMES_RE = re.compile(
    r"target:this\s*\{[^}]*\bg\.scoreTimes\+=|movedCardId==\d+[^{]*\{\s*target:held\s*\{[^}]*\bg\.scoreTimes\+="
)
_DIRECT_STAMINA_COST_RE = re.compile(r"\b(?:fixed)?[Ss]tamina-=")
_FIXED_STAMINA_RE = re.compile(r"\bfixedStamina-=")
_DIRECT_STAMINA_NUM_RE = re.compile(r"\b(?:fixed)?[Ss]tamina-=(\d+)")
_STAMINA_MAX_WIPE_RE = re.compile(r"\bfixedStamina-=maxStamina\b")
_BASE_COST_NUM_RE = re.compile(r"\bcost-=(\d+)")
_RESOURCE_BUFF_COST_RE = re.compile(
    r"\b(?:goodConditionTurns|perfectConditionTurns|concentration|goodImpressionTurns"
    r"|motivation|fullPowerCharge|enthusiasm)-="
)
_GROWTH_RE = re.compile(r"\bg\.[A-Za-z_]+")
_RETAIN_HOLD_RE = re.compile(r"\bhold(?:Selected(?:Upto)?|ThisCard)\b")
_HOLD_SELECTED_RE = re.compile(r"\bholdSelected(?:Upto)?\b")
_TEAM_GROWTH_RE = re.compile(r"target:(?!this\b)[^{]*\{[^}]*\bg\.score\+=")
_FP_COND_BLOCK_RE = re.compile(r"(?:@[A-Za-z0-9_]+\s+)?if:isFullPower\s*\{")
_DELAY_NUM_RE = re.compile(r"\bdelay:(\d+)\b")
_UPGRADE_HAND_RE = re.compile(r"\bupgradeHand\b")
_DOUBLE_NEXT_CARD_RE = re.compile(r"\bdoubleCardEffectCards\+=")
_EXTRA_TURN_RE = re.compile(r"\bturnsRemaining\+=")
_CONSUMES_ALL_GENKI_RE = re.compile(r"\bgenki(?<![=!<>+-])=0\b|\bgenki-=genki\b")
_CONSUMES_ALL_RESOURCE_RE = re.compile(
    r"\b(?:genki|goodConditionTurns|perfectConditionTurns|concentration"
    r"|goodImpressionTurns|motivation|fullPowerCharge)(?<![=!<>+-])=0\b"
    r"|\bgenki-=genki\b|\bfixedStamina-=maxStamina\b"
)
_GENKI_HALVE_RE = re.compile(r"\bgenki/=2\b")
_ADDS_DECK_CARDS_RE = re.compile(r"\baddCardTo(?:TopOf)?Deck\b|\baddRandomCardToDeck\b")
_ADDS_TROUBLE_CARDS_RE = re.compile(r"\baddCardTo(?:TopOf)?Deck\(\s*23\s*\)|\baddRandomCardToDeck\b")
_ADDS_RANDOM_HAND_CARD_RE = re.compile(r"\baddRandom[A-Za-z0-9_]*ToHand\b")
_DOUBLE_COST_TURNS_RE = re.compile(r"\bdoubleCostTurns\+=")
_NULLIFY_GENKI_TURNS_RE = re.compile(r"\bnullifyGenkiTurns\+=")
_EXCHANGE_HAND_RE = re.compile(r"\bexchangeHand\b")
_CARD_TYPE_LOCK_RE = re.compile(r"\bno(?:Active|Mental)Turns\b")
_HEAVY_DEBUFF_RE = re.compile(r"\b(?:doubleCostTurns\+=|nullifyGenkiTurns\+=|no(?:Active|Mental)Turns\b)")
_SELF_GROWTH_SCORE_RE = re.compile(r"target:this\s*\{[^}]*\bg\.(?:score|scoreTimes)\b")
_SCALING_FINISHER_RE = re.compile(
    r"score\+=(?:\d+\+)?(?:genki|goodImpressionTurns|consumedGenki|cumulativeFullPowerCharge"
    r"|motivation|enthusiasm|concentration|goodConditionTurns)\*([0-9.]+)"
)
_MULTIPLIER_FINISHER_RE = re.compile(
    r"\b(?:goodConditionTurns|concentration|motivation)Multiplier=([0-9.]+)"
)
_RESOURCE_MULTIPLY_RE = re.compile(
    r"\b(?:goodConditionTurns|concentration|goodImpressionTurns|motivation|genki)\*=([0-9.]+)"
)
_CARDS_USED_SCALING_RE = re.compile(r"\bcardsUsed\*([0-9.]+)")
_LATE_TURN_GATE_RE = re.compile(r"\bturnsRemaining\s*(?:==|<=|<)\s*(\d+)")
_DELAY_HIGH_RE = re.compile(r"\bdelay:([2-9]|\d{2,})\b")
_AT_EVENT_HEADER_RE = re.compile(r"(?:@[A-Za-z0-9_]+\s+)?at:([A-Za-z0-9_\[\]]+)\s*\{")
_TIMED_SCORE_WINDOW_EVENTS = frozenset({
    "startOfTurn",
    "endOfTurn",
    "afterCardUsed",
    "goodImpressionTurnsIncreased",
})
_TIMED_SCORE_WINDOW_BODY_RE = re.compile(r"\b(?:score\+=|goodImpressionTurns\*=)")
_TIMED_LIMIT_2_5_RE = re.compile(r"\b(?:limit|ttl):[2-5]\b")
_TIMED_LIMIT_1_2_RE = re.compile(r"\b(?:limit|ttl):[12]\b")
_DELAY_ANY_RE = re.compile(r"\bdelay:[1-9]\d*\b")
_PERMANENT_BUFF_RE = re.compile(r"\bset[A-Za-z]+Buff\([^,)]+\)")
_BUFF_GAIN_RE = re.compile(
    r"\b(?:goodConditionTurns|perfectConditionTurns|concentration|goodImpressionTurns"
    r"|motivation|fullPowerCharge|enthusiasm|genki|fixedGenki|fixedStamina"
    r"|halfCostTurns|nullifyCostCards|costReduction|prideTurns|enthusiasmExtensionTurns)\+="
    r"|\b(?:goodConditionTurns|perfectConditionTurns|concentration|goodImpressionTurns"
    r"|motivation|fullPowerCharge)\*="
    r"|\bset[A-Za-z]+Buff\("
    r"|\bsetEnthusiasm[A-Za-z]*\("
    r"|\benthusiasmMultiplier="
    r"|\bg\.(?:score|goodImpressionTurns)\+="
    r"|\b(?:upgradeHand|drawCard)\b"
)
_ENGINE_AT_MEANINGFUL_RE = re.compile(
    r"\b(?:goodConditionTurns|perfectConditionTurns|concentration|goodImpressionTurns"
    r"|motivation|fullPowerCharge|enthusiasm|score|g\.score|g\.goodImpressionTurns|genki)\+="
    r"|\b(?:goodConditionTurns|concentration|goodImpressionTurns|motivation)\*="
    r"|\bset[A-Za-z]+Buff\(|\bsetEnthusiasm[A-Za-z]*\(|\bdrawCard\b|\buseRandomFree\b"
    r"|\bsetStance\((?:strength2?|preservation2?)\)|\bmoveRandomToTopOfDeck\b"
)
_PROFESSION_ALLOWED_PLANS: dict[str, tuple[str, ...]] = {
    "集中": ("sense", "free"),
    "好调": ("sense", "free"),
    "好印象": ("logic", "free"),
    "元気": ("logic", "free"),
    "全力": ("anomaly", "free"),
    "強気": ("anomaly", "free"),
}
_RE_CONC_GAIN = re.compile(r"\bconcentration(?:\+=|\*=)|\bsetConcentration[A-Za-z]*Buff\(")
_RE_GOOD_COND_GAIN = re.compile(
    r"\b(?:goodConditionTurns|perfectConditionTurns)(?:\+=|\*=)|\bsetGoodConditionTurns[A-Za-z]*Buff\("
)
_RE_PERFECT_COND_GAIN = re.compile(r"\bperfectConditionTurns(?:\+=|\*=)")
_RE_SCORE_BUFF_GAIN = re.compile(r"\bsetScoreBuff\(")
_RE_GOOD_IMPR_GAIN = re.compile(
    r"\bgoodImpressionTurns(?:\+=|\*=)|\bg\.goodImpressionTurns\+=|\bsetGoodImpressionTurns[A-Za-z]*Buff\("
)
_RE_MOTIV_GAIN = re.compile(r"\bmotivation(?:\+=|\*=)|\bsetMotivation[A-Za-z]*Buff\(")
_RE_GENKI_GAIN = re.compile(r"\b(?:genki|fixedGenki)\+=")
_RE_FP_CHARGE_GAIN = re.compile(r"\bfullPowerCharge(?:\+=|\*=)|\bsetFullPowerCharge[A-Za-z]*Buff\(")
_RE_ENTHUSIASM_GAIN = re.compile(
    r"\benthusiasm\+=|\bsetEnthusiasm[A-Za-z]*\(|\benthusiasmMultiplier=|\benthusiasmExtensionTurns\+="
)
_RE_STRONG_STANCE_TOKEN = re.compile(r"\bsetStance\(strength2?\)")
_RE_PRES_STANCE_TOKEN = re.compile(r"\bsetStance\(preservation2?\)")
_RE_PRES2_STANCE_TOKEN = re.compile(r"\bsetStance\(preservation2\)")
_RE_PRES_EXIT_LINK = re.compile(r"\bif:isPreservation\b|\bat:turn\s*\{\s*setStance\(preservation2?\)")
_RE_SENSE_ENGINE = re.compile(r"concentration|goodConditionTurns|perfectConditionTurns|score\+=|drawCard", re.I)
_RE_GOOD_IMPR_ENGINE = re.compile(r"goodImpressionTurns", re.I)
_RE_GOOD_IMPR_OUT_ENGINE = re.compile(r"goodImpressionTurns(?:\+=|\*=)|setGoodImpressionTurns", re.I)
_RE_GENKI_ENGINE = re.compile(
    r"motivation(?:\+=|\*=)|at:motivationIncreased|\bgenki\+=|at:genkiIncreased"
    r"|score\+=genki|if:genki>=|if:genki==0"
)
_RE_FULL_POWER_ENGINE = re.compile(
    r"fullPowerCharge|g\.score\+=|isFullPower|prevStance==fullPower|setStance\(preservation|setEnthusiasm"
)
_RE_STRONG_ENGINE_SKIP = re.compile(r"prevStance==fullPower|isPreservation\s*\{\s*fullPowerCharge")
_RE_STRONG_ENGINE = re.compile(
    r"isStrength|stance==strength|cardHasEffect\(strength\)|setStance\(strength|setEnthusiasm|g\.score\+="
)
_RE_GENERIC_CORE_BUFF = re.compile(
    r"\b(?:goodConditionTurns|perfectConditionTurns|concentration|goodImpressionTurns"
    r"|motivation|fullPowerCharge|enthusiasm)(?:\+=|\*=)"
    r"|\bset(?:Score|Concentration|GoodConditionTurns|GoodImpressionTurns|Motivation"
    r"|FullPowerCharge|Enthusiasm)[A-Za-z]*\("
    r"|\benthusiasmMultiplier=|\benthusiasmExtensionTurns\+="
)
_DELAYED_SCORE_TURN_EVENTS = frozenset({"turn", "startOfTurn", "afterStartOfTurn"})
_DELAYED_SCORE_REACTIVE_EVENTS = frozenset({
    "cardUsed",
    "afterCardUsed",
    "concentrationIncreased",
    "genkiIncreased",
    "goodImpressionTurnsIncreased",
})
_TIMED_SCORE_WINDOW_RE = re.compile(
    r"\bat:(?:startOfTurn|endOfTurn|goodImpressionTurnsIncreased)\s*\{[^}]*"
    r"(?:score\+=|goodImpressionTurns\*=)[^}]*(?:limit|ttl):[2-5]\b"
)
_TIMED_BURST_BUFF_RE = re.compile(
    r"\bset(?:Score|GoodImpressionTurnsEffect|GoodImpressionTurns"
    r"|Enthusiasm|FullPowerCharge)Buff\([^,)]+,\s*[1-5]\s*\)"
)
_DRAW_CARD_COUNT_RE = re.compile(r"\bdrawCard\b(?:\((\d+)\))?")
_ADD_TO_HAND_COUNT_RE = re.compile(r"\badd(?:Random)?[A-Za-z0-9_]*ToHand\b(?:\((\d+)\))?")
_MOVE_TO_HAND_COUNT_RE = re.compile(r"\bmoveRandomToHand\b(?:\[[^\]]*\])?(?:\((\d+)\))?")
_MOVE_HELD_TO_HAND_RE = re.compile(r"\bmoveHeldCardsToHand\b")
_COMPRESSION_TIER_STRICTNESS: dict[str, int] = {
    "safe_free": 0,
    "safe_normal": 1,
    "none": 2,
    "timing_sensitive": 3,
    "risky": 4,
}
_UNCONFIGURED_RARITY_RANK: dict[str, int] = {
    "L": 0,
    "LR": 0,
    "SSR": 0,
    "SR": 1,
    "R": 2,
    "N": 3,
}
_POINTER_STATE_ALIASES: dict[str, str] = {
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
_DRAW_OR_MOVE_RE = re.compile(r"\b(?:drawCard|moveRandomToHand|moveRandomToTopOfDeck|useSelectedFree)\b")
_TRIGGERED_EFFECT_RE = re.compile(r"\bat:(?!prestage\b)")
_STANCE_LEVEL_RE = re.compile(r"\bg\.stanceLevel\+=")
_COST_GROWTH_RE = re.compile(r"\bg\.(?:cost|typedCost|staminaCost)\s*([+-])=\s*(\d+)")
_BASE_COST_GROWTH_RE = re.compile(r"\bg\.cost\s*([+-])=\s*(\d+)")
_STAMINA_COST_GROWTH_RE = re.compile(r"\bg\.staminaCost\s*([+-])=\s*(\d+)")
_COND_PATCH_RE = re.compile(r"@\w+\s+if:")
_AT_BLOCK_HEADER_RE = re.compile(r"(?:@[A-Za-z0-9_]+\s+)?at:[^{]+\{")
_COND_OR_AT_BLOCK_HEADER_RE = re.compile(r"(?:@[A-Za-z0-9_]+\s+)?(?:if|at):[^{]+\{")
_ADDS_TO_HAND_IMMEDIATE_RE = re.compile(
    r"\b(?:drawCard|exchangeHand|add(?:Random)?[A-Za-z0-9_]*ToHand|move[A-Za-z0-9_]*ToHand)\b"
)
_OPENS_CARD_MODAL_IMMEDIATE_RE = re.compile(
    r"\b(?:useSelectedFree|useRandomFree|useAllFree|holdSelected(?:Upto)?|moveSelected[A-Za-z0-9_]*)\b"
)
_COST_TOKEN_TO_HUD_METRIC: dict[str, str] = {
    "goodConditionTurns": "buff:good_condition",
    "concentration": "buff:concentration",
    "goodImpressionTurns": "buff:good_impression",
    "motivation": "buff:enthusiasm",
    "fullPowerCharge": "full_power",
    "perfectConditionTurns": "buff:great_condition",
}
_FIXED_RESOURCE_COST_RE = re.compile(
    r"\b(goodConditionTurns|concentration|goodImpressionTurns|motivation|fullPowerCharge|perfectConditionTurns)-=(\d+)"
)
_CUSTOM_RESOURCE_COST_REDUCTION: dict[int, tuple[str, int]] = {
    31: ("buff:good_condition", 1),
    32: ("buff:concentration", 1),
    33: ("buff:good_impression", 1),
    34: ("buff:enthusiasm", 1),
    35: ("full_power", 1),
    104: ("buff:great_condition", 1),
}
_CUSTOM_DIRECT_STAMINA_COST_REDUCTION: dict[int, int] = {
    30: 1,
}
_CUSTOM_BASE_COST_REDUCTION: dict[int, int] = {
    29: 2,
}


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _canonical_card_base_name(name_text: str) -> str:
    name = "".join(unicodedata.normalize("NFKC", name_text or "").split())
    return name.rstrip("+＋")


def _compare_numeric(actual: float, op: str, target: float) -> bool:
    if op == ">":
        return actual > target
    if op == ">=":
        return actual >= target
    if op == "==":
        return actual == target
    return True


def _count_confirmed_custom_options(confirmed_custom_options: Any) -> dict[int, int]:
    counts: dict[int, int] = {}
    if not confirmed_custom_options:
        return counts
    if isinstance(confirmed_custom_options, Mapping):
        for raw_key, raw_count in confirmed_custom_options.items():
            if _is_int(raw_key) and raw_key > 0:
                oid = raw_key
            elif isinstance(raw_key, str) and raw_key.isascii() and raw_key.isdigit() and int(raw_key) > 0:
                oid = int(raw_key)
            else:
                continue
            if _is_int(raw_count) and raw_count > 0:
                counts[oid] = counts.get(oid, 0) + raw_count
        return counts
    if isinstance(confirmed_custom_options, (Sequence, set, frozenset)) and not isinstance(
        confirmed_custom_options, (str, bytes)
    ):
        for item in confirmed_custom_options:
            if _is_int(item) and item > 0:
                counts[item] = counts.get(item, 0) + 1
            elif isinstance(item, Mapping):
                oid = item.get("option_id", item.get("id"))
                cnt = item.get("count", item.get("times", 1))
                if _is_int(oid) and oid > 0 and _is_int(cnt) and cnt > 0:
                    counts[oid] = counts.get(oid, 0) + cnt
    return counts


def _extract_planned_option_ids(planned_custom_options: Any, cid: Optional[int]) -> set[int]:
    if not planned_custom_options:
        return set()
    if isinstance(planned_custom_options, Mapping):
        if cid is not None and any(
            isinstance(v, (Sequence, set, frozenset, Mapping)) and not isinstance(v, (str, bytes))
            for v in planned_custom_options.values()
        ):
            scoped = planned_custom_options.get(cid)
            if scoped is None:
                scoped = planned_custom_options.get(str(cid))
            return _extract_planned_option_ids(scoped, None)
        return set(_count_confirmed_custom_options(planned_custom_options))
    return set(_count_confirmed_custom_options(planned_custom_options))


def _strip_brace_blocks(text: str, header_re: re.Pattern[str]) -> str:
    if not text:
        return text
    out: list[str] = []
    idx = 0
    length = len(text)
    while idx < length:
        match = header_re.search(text, idx)
        if not match:
            out.append(text[idx:])
            break
        out.append(text[idx : match.start()])
        depth = 1
        pos = match.end()
        while pos < length and depth > 0:
            ch = text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1
        idx = pos
    return "".join(out)


def _strip_at_blocks(text: str) -> str:
    if not text or "at:" not in text:
        return text
    return _strip_brace_blocks(text, _AT_BLOCK_HEADER_RE)


def _strip_cond_and_at_blocks(text: str) -> str:
    if not text or ("at:" not in text and "if:" not in text):
        return text
    return _strip_brace_blocks(text, _COND_OR_AT_BLOCK_HEADER_RE)


def _iter_at_blocks(text: str) -> list[tuple[str, str]]:
    """Extract balanced `(event_name, body)` pairs for top-level `at:... { ... }` blocks."""
    if not text or "at:" not in text:
        return []
    blocks: list[tuple[str, str]] = []
    idx = 0
    length = len(text)
    while idx < length:
        match = _AT_EVENT_HEADER_RE.search(text, idx)
        if not match:
            break
        ev_raw = match.group(1)
        ev_name = ev_raw.split("[", 1)[0]
        start = match.end()
        depth = 1
        pos = start
        while pos < length and depth > 0:
            ch = text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1
        blocks.append((ev_name, text[start : max(start, pos - 1)]))
        idx = pos
    return blocks


def _has_timed_score_window(actions: str) -> bool:
    if not actions or "at:" not in actions:
        return False
    if _TIMED_SCORE_WINDOW_RE.search(actions):
        return True
    for ev_name, body in _iter_at_blocks(actions):
        if ev_name not in _TIMED_SCORE_WINDOW_EVENTS:
            continue
        if _TIMED_SCORE_WINDOW_BODY_RE.search(body) and _TIMED_LIMIT_2_5_RE.search(body):
            return True
    return False


def _has_scaling_or_multiplier_finisher(actions: str, non_at_actions: str) -> bool:
    if any(float(m) >= 2.5 for m in _SCALING_FINISHER_RE.findall(non_at_actions)):
        return True
    if any(float(m) >= 2.5 for m in _MULTIPLIER_FINISHER_RE.findall(non_at_actions)):
        return True
    if any(float(m) >= 1.3 for m in _RESOURCE_MULTIPLY_RE.findall(non_at_actions)):
        return True
    if any(float(m) >= 5.0 for m in _CARDS_USED_SCALING_RE.findall(non_at_actions)):
        return True
    # Catch delayed next-turn burst finishers (e.g. #523 `at:turn { score+=8+cumulativeFullPowerCharge*3; limit:1 }`)
    # while keeping late-turn mines (`turnsRemaining<=1/3` like #471/#473/#483/#641) unaffected.
    for ev_name, body in _iter_at_blocks(actions):
        if ev_name == "turn" and not _LATE_TURN_GATE_RE.search(body):
            if any(float(m) >= 2.5 for m in _SCALING_FINISHER_RE.findall(body)):
                return True
    return False


@lru_cache(maxsize=4096)
def _engine_payload_text(actions: str) -> str:
    """Extract permanent buff and qualifying persistent `at:` engine clauses (excluding delayed nukes/leisure/pure defense)."""
    if not actions or _DELAY_HIGH_RE.search(actions) or "setStance(leisure)" in actions:
        return ""
    parts: list[str] = list(_PERMANENT_BUFF_RE.findall(actions))
    for ev_name, body in _iter_at_blocks(actions):
        if ev_name == "prestage" or _LATE_TURN_GATE_RE.search(body):
            continue
        if _TIMED_LIMIT_1_2_RE.search(body) or _DELAY_ANY_RE.search(body):
            continue
        if (
            ev_name in _TIMED_SCORE_WINDOW_EVENTS
            and _TIMED_SCORE_WINDOW_BODY_RE.search(body)
            and _TIMED_LIMIT_2_5_RE.search(body)
        ):
            continue
        if "setStance(leisure)" in body:
            continue
        if not _ENGINE_AT_MEANINGFUL_RE.search(body):
            continue
        parts.append(f"at:{ev_name} {{{body}}}")
    return "\n".join(parts)


def _is_persistent_engine_dsl(dsl: Mapping[str, Any]) -> bool:
    return bool(_engine_payload_text(str(dsl.get("actions") or "")))


@lru_cache(maxsize=4096)
def _is_profession_engine_cached(actions: str, plan: str, profession: str) -> bool:
    eng = _engine_payload_text(actions)
    if not eng:
        return False
    if not profession:
        return True
    allowed_plans = _PROFESSION_ALLOWED_PLANS.get(profession)
    if allowed_plans and plan and plan not in allowed_plans:
        return False
    if _RE_SCORE_BUFF_GAIN.search(eng):
        return True
    if plan == "free" and _SCORE_ADD_RE.search(eng):
        return True
    if profession in ("集中", "好调"):
        return bool(_RE_SENSE_ENGINE.search(eng))
    if profession == "好印象":
        if _RE_GOOD_IMPR_ENGINE.search(eng):
            return True
        if "drawCard" in eng and _RE_GOOD_IMPR_ENGINE.search(actions):
            return True
        return False
    if profession == "元気":
        if _RE_GOOD_IMPR_OUT_ENGINE.search(eng):
            return False
        return bool(_RE_GENKI_ENGINE.search(eng))
    if profession == "全力":
        if _RE_STRONG_STANCE_TOKEN.search(eng):
            return False
        return bool(_RE_FULL_POWER_ENGINE.search(eng))
    if profession == "強気":
        if _RE_STRONG_ENGINE_SKIP.search(eng):
            return False
        return bool(_RE_STRONG_ENGINE.search(eng))
    return True


@lru_cache(maxsize=4096)
def _growth_tier_cached(
    actions: str,
    effects: str,
    plan: str,
    profession: str,
    norm_pointer: Optional[str],
) -> tuple[int, str]:
    """Return `(growth_tier, zh_tag)` with `0=L0 core > 1=L1 synergy > 2=L2 utility/cross > 3=L3 score-only`."""
    ae = f"{actions}\n{effects}" if effects else actions
    prof_eng = _is_profession_engine_cached(actions, plan, profession)
    has_buff = bool(_BUFF_GAIN_RE.search(ae))

    if profession == "集中":
        if _RE_CONC_GAIN.search(ae):
            return 0, "集中"
        if prof_eng:
            return 0, "持续效果"
        if _RE_PERFECT_COND_GAIN.search(ae):
            return 1, "绝好调"
        if _RE_GOOD_COND_GAIN.search(ae):
            return 1, "好调"
        if _RE_SCORE_BUFF_GAIN.search(ae):
            return 1, "分数加成"
        return (2, "泛用增益") if has_buff else (3, "")

    if profession == "好调":
        if _RE_PERFECT_COND_GAIN.search(ae):
            return 0, "绝好调"
        if _RE_GOOD_COND_GAIN.search(ae):
            return 0, "好调"
        if prof_eng:
            return 0, "持续效果"
        if _RE_CONC_GAIN.search(ae):
            return 1, "集中"
        if _RE_SCORE_BUFF_GAIN.search(ae):
            return 1, "分数加成"
        return (2, "泛用增益") if has_buff else (3, "")

    if profession == "好印象":
        if _RE_GOOD_IMPR_GAIN.search(ae):
            return 0, "好印象"
        if prof_eng:
            return 0, "持续效果"
        return (2, "泛用增益") if has_buff else (3, "")

    if profession == "元気":
        if _RE_MOTIV_GAIN.search(ae):
            return 0, "干劲"
        if prof_eng:
            return 0, "持续效果"
        if _RE_GENKI_GAIN.search(ae):
            return 1, "元气"
        if _RE_SCORE_BUFF_GAIN.search(ae):
            return 1, "分数加成"
        return (2, "泛用增益") if has_buff else (3, "")

    if profession == "全力":
        if _RE_FP_CHARGE_GAIN.search(ae):
            return 0, "全力值"
        if _TEAM_GROWTH_RE.search(ae):
            return 0, "全队成长"
        if prof_eng:
            return 0, "持续效果"
        if norm_pointer != "preservation" and _RE_PRES2_STANCE_TOKEN.search(actions):
            return 0, "温存"
        if _RE_ENTHUSIASM_GAIN.search(ae):
            return 1, "热意"
        if norm_pointer != "preservation" and _RE_PRES_STANCE_TOKEN.search(actions):
            return 1, "温存"
        if _RE_SCORE_BUFF_GAIN.search(ae):
            return 1, "分数加成"
        if _RE_STRONG_STANCE_TOKEN.search(actions):
            return 1, "强气协同"
        return (2, "泛用增益") if has_buff else (3, "")

    if profession == "強気":
        if _RE_ENTHUSIASM_GAIN.search(ae):
            return 0, "热意"
        if _TEAM_GROWTH_RE.search(ae):
            return 0, "全队成长"
        if _RE_STRONG_STANCE_TOKEN.search(actions):
            return 0, ("强气温存联动" if _RE_PRES_EXIT_LINK.search(ae) else "强气")
        if prof_eng:
            return 0, "持续效果"
        if _RE_FP_CHARGE_GAIN.search(ae):
            return 1, "全力值"
        if _RE_SCORE_BUFF_GAIN.search(ae):
            return 1, "分数加成"
        return (2, "泛用增益") if has_buff else (3, "")

    if prof_eng or _RE_GENERIC_CORE_BUFF.search(ae) or _TEAM_GROWTH_RE.search(ae):
        return 0, "核心增益"
    return (2, "泛用增益") if has_buff else (3, "")


@lru_cache(maxsize=4096)
def _score_profile_cached(actions: str) -> tuple[bool, bool, tuple[tuple[str, int], ...]]:
    """Return `(has_immediate_score, immediate_score_only_fp, delayed_score_events)` for an actions string."""
    if not actions:
        return False, False, ()
    non_at = _strip_at_blocks(actions)
    has_imm = bool(_SCORE_ADD_RE.search(non_at))
    imm_only_fp = False
    if has_imm and "if:isFullPower" in non_at:
        non_fp = _strip_brace_blocks(non_at, _FP_COND_BLOCK_RE)
        imm_only_fp = not bool(_SCORE_ADD_RE.search(non_fp))
    delayed_events: list[tuple[str, int]] = []
    for ev_name, body in _iter_at_blocks(actions):
        if not _SCORE_ADD_RE.search(body):
            continue
        delay_match = _DELAY_NUM_RE.search(body)
        delay_val = int(delay_match.group(1)) if delay_match else 0
        delayed_events.append((ev_name, delay_val))
    return has_imm, imm_only_fp, tuple(delayed_events)


def _compute_score_tier(
    actions: str,
    *,
    norm_pointer: Optional[str],
    remaining_turns: Optional[int],
    remaining_card_uses: int,
    immediate_extra_play: bool,
) -> int:
    """Return `0=immediate score`, `1=delayed score realizable in remaining turns`, `2=zero realizable score`."""
    has_imm, imm_only_fp, delayed_events = _score_profile_cached(actions)
    if has_imm and (not imm_only_fp or norm_pointer == "full_power"):
        return 0
    for ev_name, delay_val in delayed_events:
        if ev_name == "endOfTurn":
            if remaining_turns is None or remaining_turns >= 1 + delay_val:
                return 1
        elif ev_name in _DELAYED_SCORE_TURN_EVENTS:
            if remaining_turns is None or remaining_turns >= 2 + delay_val:
                return 1
        elif ev_name in _DELAYED_SCORE_REACTIVE_EVENTS:
            if remaining_turns is None or remaining_turns >= 2 or remaining_card_uses >= 2 or immediate_extra_play:
                return 1
    return 2


def _immediate_draw_count_from_actions(actions: str) -> int:
    imm = _strip_at_blocks(actions)
    if not imm:
        return 0
    total = 0
    for digits in _DRAW_CARD_COUNT_RE.findall(imm):
        total += int(digits) if digits else 1
    for digits in _ADD_TO_HAND_COUNT_RE.findall(imm):
        total += int(digits) if digits else 1
    for digits in _MOVE_TO_HAND_COUNT_RE.findall(imm):
        total += int(digits) if digits else 1
    if _MOVE_HELD_TO_HAND_RE.search(imm):
        total += 2
    return total


def _normalize_pointer_state(pointer_state: Optional[str]) -> Optional[str]:
    if not isinstance(pointer_state, str):
        return None
    cleaned = "".join(unicodedata.normalize("NFKC", pointer_state).split())
    if not cleaned:
        return None
    return _POINTER_STATE_ALIASES.get(cleaned) or _POINTER_STATE_ALIASES.get(cleaned.lower())


def _has_intrinsic_timing_sensitivity(dsl: Mapping[str, Any]) -> bool:
    conditions = str(dsl.get("conditions") or "")
    actions = str(dsl.get("actions") or "")
    effects = str(dsl.get("effects") or "")
    actions_effects = f"{actions}\n{effects}"
    non_at_actions = _strip_at_blocks(actions)
    has_scaling_finisher = _has_scaling_or_multiplier_finisher(actions, non_at_actions)
    # Exclude `at:*` blocks so delayed `turnsRemaining<=1` triggers are not treated as late-turn gates.
    has_late_turn_gate = bool(_LATE_TURN_GATE_RE.search(f"{conditions}\n{non_at_actions}"))
    has_timed_window = bool(
        _DELAY_HIGH_RE.search(actions)
        or _has_timed_score_window(actions)
        or _TIMED_BURST_BUFF_RE.search(actions)
    )
    return bool(
        _SELF_GROWTH_SCORE_RE.search(actions_effects)
        or has_scaling_finisher
        or has_late_turn_gate
        or has_timed_window
        or _EXCHANGE_HAND_RE.search(actions_effects)
        or _CARD_TYPE_LOCK_RE.search(actions_effects)
        or _GENKI_HALVE_RE.search(actions_effects)
        or _ADDS_RANDOM_HAND_CARD_RE.search(actions_effects)
        or _OPENS_CARD_MODAL_IMMEDIATE_RE.search(non_at_actions)
    )


def _extract_dsl_extra_flags(dsl: Mapping[str, Any]) -> dict[str, Any]:
    actions = str(dsl.get("actions") or "")
    effects = str(dsl.get("effects") or "")
    actions_effects = f"{actions}\n{effects}"
    non_at_actions = _strip_at_blocks(actions)
    has_imm_score, _, delayed_score_events = _score_profile_cached(actions)
    return {
        "adds_to_hand_immediate": bool(_ADDS_TO_HAND_IMMEDIATE_RE.search(non_at_actions)),
        "opens_card_modal_immediate": bool(_OPENS_CARD_MODAL_IMMEDIATE_RE.search(non_at_actions)),
        "adds_random_hand_card": bool(_ADDS_RANDOM_HAND_CARD_RE.search(actions_effects)),
        "adds_trouble_cards": bool(_ADDS_TROUBLE_CARDS_RE.search(actions_effects)),
        "exchange_hand": bool(_EXCHANGE_HAND_RE.search(actions_effects)),
        "has_heavy_debuff": bool(_HEAVY_DEBUFF_RE.search(actions_effects)),
        "genki_halve": bool(_GENKI_HALVE_RE.search(actions_effects)),
        "has_hold_selected": bool(_HOLD_SELECTED_RE.search(actions_effects)),
        "immediate_stance_change": _extract_immediate_stance(actions, effects),
        "delayed_stance_change": _extract_delayed_stance(actions, effects),
        "intrinsic_timing_sensitive": _has_intrinsic_timing_sensitivity(dsl),
        "is_persistent_engine": _is_persistent_engine_dsl(dsl),
        "has_buff_gain": bool(_BUFF_GAIN_RE.search(actions_effects)),
        "has_immediate_score": has_imm_score,
        "has_delayed_score": bool(delayed_score_events),
        "has_score_output": has_imm_score,
        "immediate_draw_count": _immediate_draw_count_from_actions(actions),
    }


def _extract_immediate_stance(actions: str, effects: str) -> Optional[str]:
    for text in (_strip_at_blocks(actions), _strip_at_blocks(effects)):
        if not text:
            continue
        match = _SET_STANCE_RE.search(text)
        if match:
            mapped = _STANCE_MAP.get(match.group(1))
            if mapped:
                return mapped
    return None


def _extract_delayed_stance(actions: str, effects: str) -> Optional[str]:
    found: list[str] = []
    for text in (actions, effects):
        if not text or "at:" not in text:
            continue
        for _ev_name, body in _iter_at_blocks(text):
            for tok in _SET_STANCE_RE.findall(body):
                mapped = _STANCE_MAP.get(tok)
                if mapped:
                    found.append(mapped)
    if "leisure" in found:
        return "leisure"
    return found[0] if found else None


def _extract_stance(actions: str, effects: str, *, include_delayed: bool = True) -> Optional[str]:
    immediate = _extract_immediate_stance(actions, effects)
    if immediate is not None or not include_delayed:
        return immediate
    return _extract_delayed_stance(actions, effects)


def _compute_compression_tier(
    traits: Mapping[str, Any],
    *,
    card_type: str,
    effective_base_cost: int,
    effective_direct_stamina_cost: int,
    has_risky_debuff: bool = False,
) -> str:
    if not traits.get("has_limit"):
        return "none"
    if (
        card_type == "trouble"
        or traits.get("consumes_all_resource")
        or traits.get("adds_deck_cards")
        or has_risky_debuff
        or effective_direct_stamina_cost >= 4
        or effective_base_cost >= 8
    ):
        return "risky"
    if traits.get("compression_timing_sensitive"):
        return "timing_sensitive"
    if traits.get("immediate_extra_play"):
        return "safe_free"
    return "safe_normal"


def extract_card_traits(
    dsl: Mapping[str, Any],
    *,
    rarity: str,
    limit: Optional[int],
    unique: bool,
    force_initial_hand: bool,
    card_type: str = "",
) -> dict[str, Any]:
    """Derive deterministic combat traits from a card's upstream DSL fields."""
    conditions = str(dsl.get("conditions") or "")
    cost = str(dsl.get("cost") or "")
    actions = str(dsl.get("actions") or "")
    effects = str(dsl.get("effects") or "")
    actions_effects = f"{actions}\n{effects}"
    all_dsl = f"{conditions}\n{cost}\n{actions}\n{effects}"

    top_level_actions = _strip_cond_and_at_blocks(actions)
    non_at_actions = _strip_at_blocks(actions)

    has_limit = bool(limit is not None and limit > 0)
    extra_play = bool(_EXTRA_PLAY_RE.search(actions_effects))
    immediate_extra_play = bool(_EXTRA_PLAY_RE.search(top_level_actions))
    stance_change = _extract_stance(actions, effects)
    resource_buff_cost = bool(_RESOURCE_BUFF_COST_RE.search(cost))
    retain_hold = bool(_RETAIN_HOLD_RE.search(actions_effects))
    double_next_card = bool(_DOUBLE_NEXT_CARD_RE.search(actions_effects))
    extra_turn = bool(_EXTRA_TURN_RE.search(actions_effects))
    consumes_all_genki = bool(_CONSUMES_ALL_GENKI_RE.search(all_dsl))
    consumes_all_resource = bool(_CONSUMES_ALL_RESOURCE_RE.search(all_dsl))
    adds_deck_cards = bool(_ADDS_DECK_CARDS_RE.search(actions_effects))

    if _STAMINA_MAX_WIPE_RE.search(cost) or _STAMINA_MAX_WIPE_RE.search(actions):
        direct_stamina_cost_value = 999
    else:
        stam_nums = [int(v) for v in _DIRECT_STAMINA_NUM_RE.findall(f"{cost}\n{actions}")]
        direct_stamina_cost_value = max(stam_nums) if stam_nums else 0

    cost_nums = [int(v) for v in _BASE_COST_NUM_RE.findall(cost)]
    base_cost_value = max(cost_nums) if cost_nums else 0

    compression_timing_sensitive = bool(
        double_next_card
        or extra_turn
        or stance_change is not None
        or retain_hold
        or resource_buff_cost
        or _has_intrinsic_timing_sensitivity(dsl)
    )
    has_risky_debuff = bool(
        _DOUBLE_COST_TURNS_RE.search(actions_effects) or _NULLIFY_GENKI_TURNS_RE.search(actions_effects)
    )

    traits: dict[str, Any] = {
        "has_limit": has_limit,
        "unique_dup_forbidden": bool(unique),
        "extra_play": extra_play,
        "immediate_extra_play": immediate_extra_play,
        "stance_change": stance_change,
        "has_play_condition": bool(conditions.strip()),
        "multi_hit_score": bool(
            _SCORE_ADD_RE.search(actions)
            and (len(_SCORE_ADD_RE.findall(actions)) >= 2 or _SELF_SCORE_TIMES_RE.search(actions_effects))
        ),
        "direct_stamina_cost": bool(
            _DIRECT_STAMINA_COST_RE.search(cost) or _FIXED_STAMINA_RE.search(actions)
        ),
        "direct_stamina_cost_value": direct_stamina_cost_value,
        "base_cost_value": base_cost_value,
        "resource_buff_cost": resource_buff_cost,
        "has_growth": bool(_GROWTH_RE.search(actions_effects)),
        "force_initial_hand": bool(force_initial_hand),
        "legend_double_immune": rarity == "L",
        "retain_hold": retain_hold,
        "in_battle_upgrade": bool(_UPGRADE_HAND_RE.search(actions_effects)),
        "double_next_card": double_next_card,
        "extra_turn": extra_turn,
        "consumes_all_genki": consumes_all_genki,
        "consumes_all_resource": consumes_all_resource,
        "adds_deck_cards": adds_deck_cards,
        "draw_or_move": bool(_DRAW_OR_MOVE_RE.search(actions_effects)),
        "has_triggered_effects": bool(_TRIGGERED_EFFECT_RE.search(actions_effects)),
        "compression_timing_sensitive": compression_timing_sensitive,
    }
    inferred_type = card_type or ("trouble" if rarity == "T" else "")
    traits["compression_tier"] = _compute_compression_tier(
        traits,
        card_type=inferred_type,
        effective_base_cost=base_cost_value,
        effective_direct_stamina_cost=direct_stamina_cost_value,
        has_risky_debuff=has_risky_debuff,
    )
    return traits


def extract_customization_traits(
    dsl: Mapping[str, Any],
    *,
    name: str = "",
    ctype: str = "",
) -> dict[str, Any]:
    """Derive deterministic delta traits from a customization option's upstream DSL fields."""
    conditions = str(dsl.get("conditions") or "")
    actions = str(dsl.get("actions") or "")
    effects = str(dsl.get("effects") or "")
    actions_effects = f"{actions}\n{effects}"

    stance_mod = _extract_stance(actions, effects)
    if stance_mod is None and _STANCE_LEVEL_RE.search(effects):
        if "強気" in name:
            stance_mod = "strong"
        elif "温存" in name:
            stance_mod = "preservation"

    # In upstream DSL, costs are negative (`cost-=6`), so `g.cost+=2` reduces cost by 2 (`cost_delta = -2`).
    cost_delta = 0
    for sign, digits in _COST_GROWTH_RE.findall(actions_effects):
        amount = int(digits)
        cost_delta += -amount if sign == "+" else amount

    limit_val = dsl.get("limit")
    return {
        "grants_extra_play": bool(_EXTRA_PLAY_RE.search(actions_effects)),
        "removes_limit": _is_int(limit_val) and limit_val == 0,
        "adds_retain": bool(_RETAIN_HOLD_RE.search(actions_effects)),
        "forces_initial_hand": bool(dsl.get("forceInitialHand")),
        "adds_in_battle_upgrade": bool(_UPGRADE_HAND_RE.search(actions_effects)),
        "adds_extra_turn": bool(_EXTRA_TURN_RE.search(actions_effects)),
        "stance_mod": stance_mod,
        "cost_delta": cost_delta,
        "condition_changed": bool(
            conditions.strip() or _COND_PATCH_RE.search(actions) or name.startswith("条件変更")
        ),
    }


def _copy_card_entry(card: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(card)
    out["availableCustomizations"] = list(card.get("availableCustomizations", ()))
    out["dsl"] = dict(card.get("dsl", {}))
    unupgraded_dsl = card.get("unupgraded_dsl")
    out["unupgraded_dsl"] = dict(unupgraded_dsl) if isinstance(unupgraded_dsl, Mapping) else None
    out["traits"] = dict(card.get("traits", {}))
    return out


def _copy_custom_entry(opt: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(opt)
    out["prices"] = list(opt.get("prices", ()))
    out["dsl"] = dict(opt.get("dsl", {}))
    out["traits"] = dict(opt.get("traits", {}))
    return out


def _extract_option_ids_from_raw(raw_options: Any) -> list[int]:
    """Accept option_id lists, option dict lists, or `{option_id: count}` dicts from strategy_v2."""
    option_ids: list[int] = []
    if isinstance(raw_options, Mapping):
        for raw_key, raw_count in raw_options.items():
            try:
                oid = int(raw_key)
            except (TypeError, ValueError):
                continue
            if raw_count is None or (_is_int(raw_count) and raw_count > 0) or raw_count is True:
                option_ids.append(oid)
        return option_ids
    if isinstance(raw_options, Sequence) and not isinstance(raw_options, (str, bytes)):
        for item in raw_options:
            if _is_int(item):
                option_ids.append(item)
            elif isinstance(item, Mapping):
                oid = item.get("option_id", item.get("id"))
                count = item.get("count", item.get("times", 1))
                if _is_int(oid) and (count is None or (_is_int(count) and count > 0)):
                    option_ids.append(oid)
    return option_ids


def _is_gate_rule(rule: Mapping[str, Any]) -> bool:
    """Mirror `battle_decision.py` gate semantics: explicit bool, else gate when no boost/override."""
    gate_flag = rule.get("gate")
    if isinstance(gate_flag, bool):
        return gate_flag
    boost = rule.get("priority_boost")
    override = rule.get("priority_override")
    return (boost is None or boost == 0) and override is None


def _has_final_turn_condition(conditions: Any) -> bool:
    if not isinstance(conditions, Sequence) or isinstance(conditions, (str, bytes)):
        return False
    for cond in conditions:
        if not isinstance(cond, Mapping):
            continue
        metric = cond.get("metric")
        op = cond.get("op")
        val = cond.get("value")
        if metric == "remaining_turns" and _is_int(val):
            if (op == "==" and val == 1) or (op == "<=" and val <= 2) or (op == "<" and val <= 2):
                return True
        elif metric == "is_final_attr_turn":
            if op == "==" and val in (True, 1, "true", "True"):
                return True
        elif metric == "turns_until_last_main_attr" and _is_int(val):
            if (op in ("==", "<=") and val <= 1) or (op == "<" and val <= 2):
                return True
    return False


def _extract_sequence_endpoints(seq: Mapping[str, Any]) -> tuple[Optional[int], list[int]]:
    source_cid: Optional[int] = None
    target_cids: list[int] = []
    seen_targets: set[int] = set()

    steps = seq.get("steps")
    if isinstance(steps, Sequence) and not isinstance(steps, (str, bytes)):
        step_cards = [
            step.get("card_id")
            for step in steps
            if isinstance(step, Mapping) and step.get("kind") == "card" and _is_int(step.get("card_id"))
        ]
        if step_cards:
            source_cid = step_cards[0]
            for cid in step_cards[1:]:
                if cid != source_cid and cid not in seen_targets:
                    seen_targets.add(cid)
                    target_cids.append(cid)

    if _is_int(seq.get("source_card_id")):
        source_cid = seq["source_card_id"]
    raw_targets = seq.get("target_card_ids")
    if isinstance(raw_targets, Sequence) and not isinstance(raw_targets, (str, bytes)):
        for cid in raw_targets:
            if _is_int(cid) and cid != source_cid and cid not in seen_targets:
                seen_targets.add(cid)
                target_cids.append(cid)
    return source_cid, target_cids


class CardSemanticsRegistry:
    """In-memory query, trait-resolution, and strategy-audit engine over `hif_card_semantics.json`."""

    def __init__(
        self,
        *,
        schema_version: int,
        source_revision: str,
        cards: Mapping[int, Mapping[str, Any]],
        customizations: Mapping[int, Mapping[str, Any]],
    ) -> None:
        self.schema_version = schema_version
        self.source_revision = source_revision
        self._cards: dict[int, dict[str, Any]] = {int(cid): _copy_card_entry(entry) for cid, entry in cards.items()}
        self._customizations: dict[int, dict[str, Any]] = {
            int(oid): _copy_custom_entry(entry) for oid, entry in customizations.items()
        }
        self.card_ids: frozenset[int] = frozenset(self._cards)
        self.customization_ids: frozenset[int] = frozenset(self._customizations)
        self._name_to_id: dict[str, int] = {}
        self._base_name_to_id: dict[str, int] = {}
        self._unupgraded_id_to_id: dict[int, int] = {}
        self._base_traits_cache: dict[tuple[int, bool], tuple[dict[str, Any], dict[str, Any]]] = {}
        for cid, entry in self._cards.items():
            cname = str(entry.get("name") or "")
            if cname:
                self._name_to_id[cname] = cid
                norm_name = "".join(unicodedata.normalize("NFKC", cname).split())
                self._name_to_id.setdefault(norm_name, cid)
                base_name = _canonical_card_base_name(cname)
                if base_name:
                    self._base_name_to_id.setdefault(base_name, cid)
            unupg_id = entry.get("unupgraded_id")
            if _is_int(unupg_id):
                self._unupgraded_id_to_id[unupg_id] = cid

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CardSemanticsRegistry":
        if not isinstance(data, Mapping):
            raise ValueError("hif_card_semantics payload must be a JSON object")
        schema_version = data.get("schema_version")
        if not _is_int(schema_version) or schema_version != SEMANTICS_SCHEMA_VERSION:
            raise ValueError(f"Unsupported hif_card_semantics schema_version: {schema_version!r}")
        source_revision = str(data.get("sourceRevision") or "")
        raw_cards = data.get("cards")
        raw_customizations = data.get("customizations")
        if not isinstance(raw_cards, Mapping) or not isinstance(raw_customizations, Mapping):
            raise ValueError("hif_card_semantics payload must contain 'cards' and 'customizations' objects")

        cards: dict[int, Mapping[str, Any]] = {}
        for key, entry in raw_cards.items():
            cid = int(key)
            if not isinstance(entry, Mapping):
                raise ValueError(f"Invalid card semantics entry for {key!r}")
            cards[cid] = entry

        customizations: dict[int, Mapping[str, Any]] = {}
        for key, entry in raw_customizations.items():
            oid = int(key)
            if not isinstance(entry, Mapping):
                raise ValueError(f"Invalid customization semantics entry for {key!r}")
            customizations[oid] = entry

        return cls(
            schema_version=schema_version,
            source_revision=source_revision,
            cards=cards,
            customizations=customizations,
        )

    @classmethod
    def from_file(cls, path: Optional[Union[str, Path]] = None) -> "CardSemanticsRegistry":
        target = Path(path) if path is not None else DEFAULT_SEMANTICS_PATH
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
        return cls.from_dict(raw)

    def get_card(self, card_id: int) -> Optional[dict[str, Any]]:
        if not _is_int(card_id):
            return None
        entry = self._cards.get(card_id)
        return _copy_card_entry(entry) if entry is not None else None

    def get_customization(self, option_id: int) -> Optional[dict[str, Any]]:
        if not _is_int(option_id):
            return None
        entry = self._customizations.get(option_id)
        return _copy_custom_entry(entry) if entry is not None else None

    def card_name(self, card_id: int, fallback: Optional[str] = None) -> str:
        entry = self._cards.get(card_id)
        if entry and entry.get("name"):
            return str(entry["name"])
        return fallback or f"card#{card_id}"

    def _resolve_card_input(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = True,
    ) -> tuple[Optional[int], Optional[dict[str, Any]], Optional[bool]]:
        """Resolve `int | str | Mapping` card reference while preserving `upgraded=None`."""
        ref: Any = card
        if isinstance(card, Mapping):
            raw_cid = card.get("card_id", card.get("id"))
            if _is_int(raw_cid):
                ref = raw_cid
            else:
                ref = card.get("key") or card.get("name")
        if _is_int(ref):
            entry = self._cards.get(ref)
            if entry is not None:
                return ref, entry, upgraded
            mapped = self._unupgraded_id_to_id.get(ref)
            if mapped is not None:
                return mapped, self._cards.get(mapped), False
            return None, None, upgraded
        if isinstance(ref, str) and ref.strip():
            cid = self._name_to_id.get(ref)
            if cid is None:
                norm_name = "".join(unicodedata.normalize("NFKC", ref).split())
                cid = self._name_to_id.get(norm_name)
            if cid is None:
                cid = self._base_name_to_id.get(_canonical_card_base_name(ref))
            if cid is not None:
                return cid, self._cards.get(cid), upgraded
        return None, None, upgraded

    def _resolve_card_entry(
        self,
        card_id_or_name: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: bool = True,
    ) -> tuple[Optional[int], Optional[dict[str, Any]], bool]:
        cid, entry, resolved_upg = self._resolve_card_input(card_id_or_name, upgraded=bool(upgraded))
        return cid, entry, bool(resolved_upg)

    def _cached_base_traits_and_flags(
        self,
        cid: int,
        entry: Mapping[str, Any],
        *,
        upgraded: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        cache_key = (cid, bool(upgraded))
        cached = self._base_traits_cache.get(cache_key)
        if cached is not None:
            return dict(cached[0]), dict(cached[1])
        active_dsl = self._active_dsl(entry, upgraded=upgraded)
        base_traits = extract_card_traits(
            active_dsl,
            rarity=str(entry.get("rarity") or ""),
            limit=entry.get("limit"),
            unique=bool(entry.get("unique")),
            force_initial_hand=bool(entry.get("forceInitialHand")),
            card_type=str(entry.get("type") or ""),
        )
        extra_flags = _extract_dsl_extra_flags(active_dsl)
        self._base_traits_cache[cache_key] = (base_traits, extra_flags)
        return dict(base_traits), dict(extra_flags)

    def _active_dsl(self, entry: Mapping[str, Any], *, upgraded: bool) -> Mapping[str, Any]:
        if not upgraded and isinstance(entry.get("unupgraded_dsl"), Mapping):
            return entry["unupgraded_dsl"]
        dsl = entry.get("dsl")
        return dsl if isinstance(dsl, Mapping) else {}

    def _custom_actions_match(
        self,
        confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]],
        pattern: re.Pattern[str],
    ) -> bool:
        for oid in _count_confirmed_custom_options(confirmed_custom_options):
            opt = self._customizations.get(oid)
            if not opt:
                continue
            opt_dsl = opt.get("dsl")
            if not isinstance(opt_dsl, Mapping):
                continue
            opt_actions = str(opt_dsl.get("actions") or "")
            if opt_actions and pattern.search(_strip_at_blocks(opt_actions)):
                return True
        return False

    def adds_to_hand_immediate(
        self,
        card_id_or_name: Union[int, str],
        *,
        upgraded: bool = True,
        confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
    ) -> bool:
        _cid, entry, eff_upgraded = self._resolve_card_entry(card_id_or_name, upgraded=upgraded)
        if entry is None:
            return False
        actions = str(self._active_dsl(entry, upgraded=eff_upgraded).get("actions") or "")
        if _ADDS_TO_HAND_IMMEDIATE_RE.search(_strip_at_blocks(actions)):
            return True
        if eff_upgraded and confirmed_custom_options:
            return self._custom_actions_match(confirmed_custom_options, _ADDS_TO_HAND_IMMEDIATE_RE)
        return False

    def opens_card_modal_immediate(
        self,
        card_id_or_name: Union[int, str],
        *,
        upgraded: bool = True,
        confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
    ) -> bool:
        _cid, entry, eff_upgraded = self._resolve_card_entry(card_id_or_name, upgraded=upgraded)
        if entry is None:
            return False
        actions = str(self._active_dsl(entry, upgraded=eff_upgraded).get("actions") or "")
        if _OPENS_CARD_MODAL_IMMEDIATE_RE.search(_strip_at_blocks(actions)):
            return True
        if eff_upgraded and confirmed_custom_options:
            return self._custom_actions_match(confirmed_custom_options, _OPENS_CARD_MODAL_IMMEDIATE_RE)
        return False

    def fixed_resource_costs(
        self,
        card_id_or_name: Union[int, str],
        *,
        upgraded: bool = True,
        confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
    ) -> dict[str, int]:
        _cid, entry, eff_upgraded = self._resolve_card_entry(card_id_or_name, upgraded=upgraded)
        if entry is None:
            return {}
        cost_text = str(self._active_dsl(entry, upgraded=eff_upgraded).get("cost") or "")
        costs: dict[str, int] = {}
        for token, raw_amount in _FIXED_RESOURCE_COST_RE.findall(cost_text):
            amount = int(raw_amount)
            if amount > 0:
                metric = _COST_TOKEN_TO_HUD_METRIC[token]
                costs[metric] = costs.get(metric, 0) + amount
        if eff_upgraded and confirmed_custom_options and costs:
            for oid, layers in _count_confirmed_custom_options(confirmed_custom_options).items():
                reduction = _CUSTOM_RESOURCE_COST_REDUCTION.get(oid)
                if reduction is None:
                    continue
                metric, per_layer = reduction
                if metric in costs:
                    rem = costs[metric] - per_layer * layers
                    if rem > 0:
                        costs[metric] = rem
                    else:
                        costs.pop(metric, None)
        return costs

    def _effective_hp_cost_components(
        self,
        cid: int,
        *,
        upgraded: bool,
        confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
    ) -> tuple[int, int]:
        traits = self.resolve_effective_traits(cid, upgraded=upgraded)
        direct_stam = int(traits.get("direct_stamina_cost_value", 0))
        base_cost = int(traits.get("base_cost_value", 0))
        if upgraded and confirmed_custom_options:
            opt_counts = _count_confirmed_custom_options(confirmed_custom_options)
            direct_red = sum(amt * opt_counts.get(oid, 0) for oid, amt in _CUSTOM_DIRECT_STAMINA_COST_REDUCTION.items())
            base_red = sum(amt * opt_counts.get(oid, 0) for oid, amt in _CUSTOM_BASE_COST_REDUCTION.items())
            if direct_stam < 999:
                direct_stam = max(0, direct_stam - direct_red)
            base_cost = max(0, base_cost - base_red)
        return direct_stam, base_cost

    def card_worst_case_hp_cost(
        self,
        card_id_or_name: Union[int, str],
        *,
        upgraded: bool = True,
        genki: Optional[int] = None,
        confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
    ) -> int:
        cid, entry, eff_upgraded = self._resolve_card_entry(card_id_or_name, upgraded=upgraded)
        if cid is None or entry is None:
            return 0
        direct_stam, base_cost = self._effective_hp_cost_components(
            cid, upgraded=eff_upgraded, confirmed_custom_options=confirmed_custom_options,
        )
        known_genki = genki if (_is_int(genki) and genki >= 0) else 0
        return direct_stam + max(0, base_cost - known_genki)

    def immediate_draw_count(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = True,
    ) -> int:
        """Immediate cards added to hand on play; when `upgraded is None`, take max across `{False, True}`."""
        cid, entry, resolved_upg = self._resolve_card_input(card, upgraded=upgraded)
        if cid is None or entry is None:
            return 0
        if resolved_upg is None and isinstance(entry.get("unupgraded_dsl"), Mapping):
            states = (False, True)
        else:
            states = (True if resolved_upg is None else bool(resolved_upg),)
        return max(
            _immediate_draw_count_from_actions(str(self._active_dsl(entry, upgraded=st).get("actions") or ""))
            for st in states
        )

    def is_safe_hand_room_card(
        self,
        card_id_or_name: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = True,
        conditions: Sequence[Mapping[str, Any]] = (),
        hud_values: Optional[Mapping[str, Any]] = None,
        remaining_card_uses: Optional[int] = None,
        confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
        drink_fixed_stamina_cost: int = 0,
        excluded_card_ids: Sequence[int] = (),
        excluded_card_names: Sequence[str] = (),
        customized: Optional[bool] = None,
        planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    ) -> bool:
        cid, entry, resolved_upg = self._resolve_card_input(card_id_or_name, upgraded=upgraded)
        if cid is None or entry is None:
            return False

        excluded_ids = {x for x in excluded_card_ids if _is_int(x)}
        if cid in excluded_ids or entry.get("unupgraded_id") in excluded_ids:
            return False

        entry_name = str(entry.get("name") or "")
        entry_base = _canonical_card_base_name(entry_name)
        for raw_name in excluded_card_names:
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            if raw_name == entry_name or _canonical_card_base_name(raw_name) == entry_base:
                return False
            ex_cid, _, _ = self._resolve_card_entry(raw_name, upgraded=True)
            if ex_cid == cid:
                return False

        if entry.get("type") == "trouble" or entry.get("rarity") == "T":
            return False

        cons = self.resolve_conservative_traits(
            cid,
            upgraded=resolved_upg,
            customized=customized,
            confirmed_custom_options=confirmed_custom_options,
            planned_custom_options=planned_custom_options,
        )
        if not cons or cons.get("hazard_custom_uncertain"):
            return False
        traits = cons["traits"]
        if (
            traits.get("adds_to_hand_immediate")
            or traits.get("opens_card_modal_immediate")
            or traits.get("double_next_card")
            or traits.get("consumes_all_resource")
            or traits.get("consumes_all_genki")
            or traits.get("extra_turn")
            or traits.get("adds_deck_cards")
        ):
            return False

        has_immediate_extra_play = bool(traits.get("immediate_extra_play"))
        eff_rem_uses: Optional[int] = None
        if remaining_card_uses is not None:
            eff_rem_uses = remaining_card_uses if _is_int(remaining_card_uses) else None
        elif isinstance(hud_values, Mapping):
            raw_hud_uses = hud_values.get("remaining_card_uses")
            eff_rem_uses = raw_hud_uses if _is_int(raw_hud_uses) else None
        has_spare_card_use = eff_rem_uses is not None and eff_rem_uses >= 2
        if not (has_immediate_extra_play or has_spare_card_use):
            return False

        eval_states = (
            (False, True)
            if (resolved_upg is None and isinstance(entry.get("unupgraded_dsl"), Mapping))
            else (True if resolved_upg is None else bool(resolved_upg),)
        )
        res_costs: dict[str, int] = {}
        eff_direct_stam = 0
        eff_base_cost = 0
        for st in eval_states:
            st_opts = confirmed_custom_options if (st and customized is not False) else ()
            for metric, amount in self.fixed_resource_costs(
                cid, upgraded=st, confirmed_custom_options=st_opts,
            ).items():
                if amount > res_costs.get(metric, 0):
                    res_costs[metric] = amount
            st_direct, st_base = self._effective_hp_cost_components(
                cid, upgraded=st, confirmed_custom_options=st_opts,
            )
            if st_direct > eff_direct_stam:
                eff_direct_stam = st_direct
            if st_base > eff_base_cost:
                eff_base_cost = st_base

        raw_genki = hud_values.get("genki") if isinstance(hud_values, Mapping) else None
        known_genki = raw_genki if (_is_int(raw_genki) and raw_genki >= 0) else 0
        worst_hp_cost = eff_direct_stam + max(0, eff_base_cost - known_genki)

        for cond in conditions:
            if not isinstance(cond, Mapping):
                continue
            metric = cond.get("metric")
            op = cond.get("op")
            target = cond.get("value")
            if metric == "pointer_state" and traits.get("stance_change") is not None:
                return False
            if op not in (">", ">=", "=="):
                continue
            if not _is_number(target):
                continue
            deduction = res_costs.get(metric, 0) if isinstance(metric, str) else 0
            if deduction == 0 and metric == "remaining_card_uses" and not has_immediate_extra_play:
                deduction = 1
            elif deduction == 0 and metric == "stamina" and worst_hp_cost > 0:
                deduction = worst_hp_cost
            elif deduction == 0 and metric == "genki" and eff_base_cost > 0:
                deduction = eff_base_cost
            if deduction <= 0:
                continue
            if metric == "remaining_card_uses":
                actual: Any = eff_rem_uses
            else:
                actual = hud_values.get(metric) if isinstance(hud_values, Mapping) else None
            if not _is_number(actual):
                return False
            if not _compare_numeric(float(actual) - float(deduction), op, float(target)):
                return False

        if _is_int(drink_fixed_stamina_cost) and drink_fixed_stamina_cost > 0:
            raw_stamina = hud_values.get("stamina") if isinstance(hud_values, Mapping) else None
            if raw_stamina is not None and _is_number(raw_stamina):
                if float(raw_stamina) - float(worst_hp_cost) <= float(drink_fixed_stamina_cost):
                    return False

        return True

    def resolve_effective_traits(
        self,
        card_id: Union[int, str, Mapping[str, Any]],
        custom_option_ids: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        *,
        upgraded: bool = True,
        customized: Optional[bool] = None,
        confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    ) -> dict[str, Any]:
        """Merge base card traits (upgraded or unupgraded) with applied customization traits."""
        cid, card, eff_upgraded = self._resolve_card_entry(card_id, upgraded=upgraded)
        if cid is None or card is None:
            return {}

        card_type = str(card.get("type") or "")
        active_dsl = self._active_dsl(card, upgraded=eff_upgraded)
        traits, extra_flags = self._cached_base_traits_and_flags(cid, card, upgraded=eff_upgraded)

        active_ae = f"{active_dsl.get('actions') or ''}\n{active_dsl.get('effects') or ''}"
        has_risky_debuff = bool(
            _DOUBLE_COST_TURNS_RE.search(active_ae) or _NULLIFY_GENKI_TURNS_RE.search(active_ae)
        )
        raw_opt_sources: list[Any] = []
        if custom_option_ids:
            raw_opt_sources.append(custom_option_ids)
        if confirmed_custom_options:
            raw_opt_sources.append(confirmed_custom_options)

        applied: list[int] = []
        opt_counts: dict[int, int] = {}
        cost_delta = 0
        base_cost_delta = 0
        stamina_cost_delta = 0
        condition_changed = False
        adds_hand_imm = bool(extra_flags["adds_to_hand_immediate"])
        opens_modal_imm = bool(extra_flags["opens_card_modal_immediate"])
        has_hold_selected = bool(extra_flags["has_hold_selected"])
        imm_stance = extra_flags["immediate_stance_change"]
        del_stance = extra_flags["delayed_stance_change"]

        # Unupgraded or explicitly uncustomized cards cannot hold customizations in Gakumas.
        if eff_upgraded and customized is not False and raw_opt_sources:
            seen_opts: set[int] = set()
            for raw_src in raw_opt_sources:
                src_counts = _count_confirmed_custom_options(raw_src)
                for oid, layers in src_counts.items():
                    if oid not in self._customizations:
                        continue
                    if oid not in seen_opts:
                        seen_opts.add(oid)
                        applied.append(oid)
                    if layers > opt_counts.get(oid, 0):
                        opt_counts[oid] = layers

            for oid in applied:
                opt = self._customizations[oid]
                layers = opt_counts[oid]
                ct = opt.get("traits", {})
                opt_dsl = opt.get("dsl", {})
                opt_actions = str(opt_dsl.get("actions") or "")
                opt_effects = str(opt_dsl.get("effects") or "")
                opt_ae = f"{opt_actions}\n{opt_effects}"
                if ct.get("removes_limit"):
                    traits["has_limit"] = False
                if ct.get("grants_extra_play"):
                    traits["extra_play"] = True
                    traits["immediate_extra_play"] = True
                if ct.get("adds_retain"):
                    traits["retain_hold"] = True
                    if _HOLD_SELECTED_RE.search(opt_ae) or not _RETAIN_HOLD_RE.search(opt_ae):
                        has_hold_selected = True
                if ct.get("forces_initial_hand"):
                    traits["force_initial_hand"] = True
                if ct.get("adds_in_battle_upgrade"):
                    traits["in_battle_upgrade"] = True
                if ct.get("adds_extra_turn"):
                    traits["extra_turn"] = True
                if ct.get("stance_mod"):
                    traits["stance_change"] = ct["stance_mod"]
                    opt_imm_st = _extract_immediate_stance(opt_actions, opt_effects)
                    opt_del_st = _extract_delayed_stance(opt_actions, opt_effects)
                    if opt_imm_st is not None or opt_del_st is None:
                        imm_stance = ct["stance_mod"]
                    if opt_del_st is not None:
                        del_stance = "leisure" if (del_stance == "leisure" or opt_del_st == "leisure") else opt_del_st
                if ct.get("condition_changed"):
                    traits["has_play_condition"] = True
                    condition_changed = True
                if opt_actions:
                    opt_non_at = _strip_at_blocks(opt_actions)
                    if _ADDS_TO_HAND_IMMEDIATE_RE.search(opt_non_at):
                        adds_hand_imm = True
                    if _OPENS_CARD_MODAL_IMMEDIATE_RE.search(opt_non_at):
                        opens_modal_imm = True
                if _SELF_SCORE_TIMES_RE.search(opt_ae):
                    traits["multi_hit_score"] = True
                if _is_int(ct.get("cost_delta")):
                    delta = ct["cost_delta"] * layers
                    cost_delta += delta
                    if _BASE_COST_GROWTH_RE.search(opt_ae):
                        base_cost_delta += delta
                    elif _STAMINA_COST_GROWTH_RE.search(opt_ae) or "体力消費" in str(opt.get("name") or ""):
                        stamina_cost_delta += delta

        # Recompute remaining fixed resource costs after opt#31/32/33/34/35/104 (preserving multi-layer counts)
        # and re-derive resource_buff_cost & compression_timing_sensitive when costs reach {}.
        remaining_res_costs = self.fixed_resource_costs(
            cid,
            upgraded=eff_upgraded,
            confirmed_custom_options=opt_counts if (eff_upgraded and customized is not False) else (),
        )
        traits["resource_buff_cost"] = bool(remaining_res_costs)
        traits["compression_timing_sensitive"] = bool(
            traits.get("double_next_card")
            or traits.get("extra_turn")
            or traits.get("stance_change") is not None
            or traits.get("retain_hold")
            or traits["resource_buff_cost"]
            or opens_modal_imm
            or extra_flags["adds_random_hand_card"]
            or extra_flags["exchange_hand"]
            or _has_intrinsic_timing_sensitivity(active_dsl)
        )

        base_cost = int(traits.get("base_cost_value", 0))
        eff_base_cost = max(0, base_cost + base_cost_delta)
        direct_stam = int(traits.get("direct_stamina_cost_value", 0))
        eff_direct_stam = direct_stam if direct_stam >= 999 else max(0, direct_stam + stamina_cost_delta)
        traits["effective_base_cost"] = eff_base_cost
        traits["effective_direct_stamina_cost"] = eff_direct_stam
        traits["compression_tier"] = _compute_compression_tier(
            traits,
            card_type=card_type,
            effective_base_cost=eff_base_cost,
            effective_direct_stamina_cost=eff_direct_stam,
            has_risky_debuff=has_risky_debuff,
        )
        traits["applied_custom_option_ids"] = applied
        traits["cost_delta"] = cost_delta
        traits["condition_changed"] = condition_changed
        traits["upgraded"] = bool(eff_upgraded)
        traits["fixed_resource_costs"] = dict(remaining_res_costs)
        traits["adds_to_hand_immediate"] = adds_hand_imm
        traits["opens_card_modal_immediate"] = opens_modal_imm
        traits["adds_random_hand_card"] = bool(extra_flags["adds_random_hand_card"])
        traits["adds_trouble_cards"] = bool(extra_flags["adds_trouble_cards"])
        traits["exchange_hand"] = bool(extra_flags["exchange_hand"])
        traits["has_heavy_debuff"] = bool(extra_flags["has_heavy_debuff"])
        traits["genki_halve"] = bool(extra_flags["genki_halve"])
        traits["has_hold_selected"] = has_hold_selected
        traits["immediate_stance_change"] = imm_stance
        traits["delayed_stance_change"] = del_stance
        traits["intrinsic_timing_sensitive"] = bool(extra_flags["intrinsic_timing_sensitive"])
        traits["is_persistent_engine"] = bool(extra_flags["is_persistent_engine"])
        traits["has_buff_gain"] = bool(extra_flags["has_buff_gain"])
        traits["has_immediate_score"] = bool(extra_flags["has_immediate_score"])
        traits["has_delayed_score"] = bool(extra_flags["has_delayed_score"])
        traits["has_score_output"] = bool(extra_flags["has_score_output"])
        traits["immediate_draw_count"] = int(extra_flags["immediate_draw_count"])
        traits["risky"] = traits["compression_tier"] == "risky"
        return traits

    def resolve_conservative_traits(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = None,
        customized: Optional[bool] = None,
        confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        custom_options_ambiguous: bool = False,
    ) -> dict[str, Any]:
        """Resolve conservative traits across `{False, True}` when `upgraded is None` plus hazard-custom uncertainty."""
        cid, entry, resolved_upg = self._resolve_card_input(card, upgraded=upgraded)
        if cid is None or entry is None:
            return {}

        avail = tuple(entry.get("availableCustomizations") or ())
        avail_set = set(avail)
        avail_hazard = sorted(avail_set & HAZARD_CUSTOM_OPTION_IDS)
        confirmed_counts = _count_confirmed_custom_options(confirmed_custom_options)
        planned_opts = _extract_planned_option_ids(planned_custom_options, cid)

        custom_count_hint = 0
        if isinstance(card, Mapping):
            raw_cnt = card.get("custom_count")
            if _is_int(raw_cnt) and raw_cnt > 0:
                custom_count_hint = raw_cnt

        inferred_customized = customized is True or (
            customized is None and (bool(confirmed_counts) or custom_count_hint > 0)
        )
        hazard_custom_uncertain = False
        if avail_hazard and resolved_upg is not False and customized is not False:
            if custom_options_ambiguous:
                hazard_custom_uncertain = True
            elif inferred_customized:
                if not confirmed_counts or (custom_count_hint > 0 and sum(confirmed_counts.values()) < custom_count_hint):
                    hazard_custom_uncertain = True
            elif customized is None and (set(avail_hazard) & planned_opts):
                hazard_custom_uncertain = True

        if resolved_upg is None and isinstance(entry.get("unupgraded_dsl"), Mapping):
            states: tuple[bool, ...] = (False, True)
        else:
            states = (True if resolved_upg is None else bool(resolved_upg),)

        state_traits: list[dict[str, Any]] = []
        for st in states:
            st_confirmed = confirmed_counts if (st and customized is not False) else None
            state_traits.append(
                self.resolve_effective_traits(
                    cid,
                    upgraded=st,
                    customized=customized,
                    confirmed_custom_options=st_confirmed,
                )
            )

        if len(state_traits) == 1:
            merged = dict(state_traits[0])
            merged_costs = dict(merged["fixed_resource_costs"])
            merged_draw = int(merged["immediate_draw_count"])
            effective_tier = str(merged["compression_tier"])
        else:
            t_unup, t_upg = state_traits[0], state_traits[1]
            merged = dict(t_upg)
            for and_key in ("has_limit", "immediate_extra_play"):
                merged[and_key] = bool(t_unup.get(and_key)) and bool(t_upg.get(and_key))
            for or_key in (
                "unique_dup_forbidden",
                "extra_play",
                "has_play_condition",
                "multi_hit_score",
                "direct_stamina_cost",
                "resource_buff_cost",
                "has_growth",
                "force_initial_hand",
                "legend_double_immune",
                "retain_hold",
                "in_battle_upgrade",
                "double_next_card",
                "extra_turn",
                "consumes_all_genki",
                "consumes_all_resource",
                "adds_deck_cards",
                "adds_trouble_cards",
                "adds_random_hand_card",
                "adds_to_hand_immediate",
                "opens_card_modal_immediate",
                "exchange_hand",
                "has_heavy_debuff",
                "genki_halve",
                "has_hold_selected",
                "intrinsic_timing_sensitive",
                "draw_or_move",
                "has_triggered_effects",
                "compression_timing_sensitive",
                "risky",
                "condition_changed",
            ):
                merged[or_key] = bool(t_unup.get(or_key)) or bool(t_upg.get(or_key))
            for and_pos_key in (
                "is_persistent_engine",
                "has_buff_gain",
                "has_immediate_score",
                "has_delayed_score",
                "has_score_output",
            ):
                merged[and_pos_key] = bool(t_unup.get(and_pos_key)) and bool(t_upg.get(and_pos_key))
            merged["stance_change"] = t_upg.get("stance_change") or t_unup.get("stance_change")
            merged["immediate_stance_change"] = (
                t_upg.get("immediate_stance_change") or t_unup.get("immediate_stance_change")
            )
            del_u = t_upg.get("delayed_stance_change")
            del_p = t_unup.get("delayed_stance_change")
            merged["delayed_stance_change"] = "leisure" if ("leisure" in (del_u, del_p)) else (del_u or del_p)
            for max_key in (
                "direct_stamina_cost_value",
                "effective_direct_stamina_cost",
                "base_cost_value",
                "effective_base_cost",
                "immediate_draw_count",
            ):
                merged[max_key] = max(int(t_unup.get(max_key, 0)), int(t_upg.get(max_key, 0)))

            merged_costs = {}
            for src_costs in (t_unup.get("fixed_resource_costs") or {}, t_upg.get("fixed_resource_costs") or {}):
                for metric, amount in src_costs.items():
                    if amount > merged_costs.get(metric, 0):
                        merged_costs[metric] = amount
            merged["fixed_resource_costs"] = dict(merged_costs)
            merged_draw = int(merged["immediate_draw_count"])

            tier_unup = str(t_unup.get("compression_tier") or "none")
            tier_upg = str(t_upg.get("compression_tier") or "none")
            effective_tier = (
                tier_unup
                if _COMPRESSION_TIER_STRICTNESS.get(tier_unup, 2) >= _COMPRESSION_TIER_STRICTNESS.get(tier_upg, 2)
                else tier_upg
            )
            merged["compression_tier"] = effective_tier
            merged["risky"] = bool(merged["risky"] or effective_tier == "risky")
            merged["upgraded"] = None

        return {
            "card_id": cid,
            "traits": merged,
            "hazard_custom_uncertain": hazard_custom_uncertain,
            "fixed_resource_costs": merged_costs,
            "immediate_draw_count": merged_draw,
            "effective_tier": effective_tier,
            "available_customizations": list(avail),
            "hazard_custom_options": avail_hazard,
            "upgraded": resolved_upg,
            "customized": customized,
        }

    def is_safe_extra_play_card(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = None,
        customized: Optional[bool] = None,
        confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        extra_play_icon: Optional[bool] = None,
        custom_options_ambiguous: bool = False,
    ) -> bool:
        """Return True iff card is conservatively guaranteed +1 immediate play with 0 resource cost and 0 side effects."""
        cid, entry, resolved_upg = self._resolve_card_input(card, upgraded=upgraded)
        if cid is None or entry is None:
            return False
        if entry.get("type") == "trouble" or entry.get("rarity") == "T":
            return False

        cons = self.resolve_conservative_traits(
            card if isinstance(card, Mapping) else cid,
            upgraded=resolved_upg,
            customized=customized,
            confirmed_custom_options=confirmed_custom_options,
            planned_custom_options=planned_custom_options,
            custom_options_ambiguous=custom_options_ambiguous,
        )
        if not cons or cons.get("hazard_custom_uncertain"):
            return False
        traits = cons["traits"]

        avail_set = set(cons.get("available_customizations") or ())
        has_guaranteed_extra = bool(traits.get("immediate_extra_play"))
        if not has_guaranteed_extra and extra_play_icon is True:
            is_delayed_or_cond_trap = bool(traits.get("extra_play") and not traits.get("immediate_extra_play"))
            if (
                resolved_upg is not False
                and customized is not False
                and GRANTS_EXTRA_PLAY_OPTION_ID in avail_set
                and not is_delayed_or_cond_trap
            ):
                # Visual `[+1]` on a non-native extra-play card implies opt#38 customization, so treat
                # occluded `customized=None` as customized when checking hazard-custom uncertainty (e.g. #219[94?]).
                if cons.get("hazard_custom_options"):
                    cons_as_custom = self.resolve_conservative_traits(
                        card if isinstance(card, Mapping) else cid,
                        upgraded=resolved_upg,
                        customized=True,
                        confirmed_custom_options=confirmed_custom_options,
                        planned_custom_options=planned_custom_options,
                        custom_options_ambiguous=custom_options_ambiguous,
                    )
                    if not cons_as_custom or cons_as_custom.get("hazard_custom_uncertain"):
                        return False
                has_guaranteed_extra = True
        if not has_guaranteed_extra:
            return False

        if cons.get("fixed_resource_costs") or traits.get("resource_buff_cost"):
            return False
        if traits.get("compression_timing_sensitive") or traits.get("risky") or cons.get("effective_tier") == "risky":
            return False
        if int(traits.get("effective_direct_stamina_cost", 0)) >= 4 or int(traits.get("effective_base_cost", 0)) >= 8:
            return False
        if (
            traits.get("double_next_card")
            or traits.get("stance_change") is not None
            or traits.get("retain_hold")
            or traits.get("extra_turn")
            or traits.get("adds_deck_cards")
            or traits.get("adds_trouble_cards")
            or traits.get("adds_random_hand_card")
            or traits.get("exchange_hand")
            or traits.get("opens_card_modal_immediate")
            or traits.get("has_heavy_debuff")
            or traits.get("consumes_all_resource")
            or traits.get("consumes_all_genki")
            or traits.get("genki_halve")
        ):
            return False
        return True

    def is_safe_compression_card(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = None,
        customized: Optional[bool] = None,
        confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        custom_options_ambiguous: bool = False,
    ) -> bool:
        """Return True iff card is a conservatively safe limit-1 early-compression candidate."""
        cid, entry, resolved_upg = self._resolve_card_input(card, upgraded=upgraded)
        if cid is None or entry is None:
            return False
        if entry.get("type") == "trouble" or entry.get("rarity") == "T":
            return False

        cons = self.resolve_conservative_traits(
            card if isinstance(card, Mapping) else cid,
            upgraded=resolved_upg,
            customized=customized,
            confirmed_custom_options=confirmed_custom_options,
            planned_custom_options=planned_custom_options,
            custom_options_ambiguous=custom_options_ambiguous,
        )
        if not cons or cons.get("hazard_custom_uncertain"):
            return False
        traits = cons["traits"]
        if not traits.get("has_limit"):
            return False
        if cons.get("effective_tier") not in ("safe_free", "safe_normal"):
            return False
        if traits.get("compression_timing_sensitive") or traits.get("risky"):
            return False
        if cons.get("fixed_resource_costs") or traits.get("resource_buff_cost"):
            return False
        if (
            traits.get("adds_deck_cards")
            or traits.get("adds_trouble_cards")
            or traits.get("adds_random_hand_card")
            or traits.get("opens_card_modal_immediate")
            or traits.get("exchange_hand")
            or traits.get("has_heavy_debuff")
            or traits.get("consumes_all_resource")
            or traits.get("consumes_all_genki")
            or traits.get("double_next_card")
            or traits.get("stance_change") is not None
            or traits.get("retain_hold")
            or traits.get("extra_turn")
            or traits.get("genki_halve")
        ):
            return False
        return True

    def growth_tier_for_card(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        profession: str = "",
        pointer_state: Optional[str] = None,
        upgraded: Optional[bool] = True,
    ) -> int:
        """Return deterministic 6-profession growth tier (`0=L0 core, 1=L1 synergy, 2=L2 utility/cross, 3=L3 none`)."""
        cid, entry, resolved_upg = self._resolve_card_input(card, upgraded=upgraded)
        if cid is None or entry is None:
            return 3
        norm_ptr = _normalize_pointer_state(pointer_state)
        plan = str(entry.get("plan") or "")
        states = (
            (False, True)
            if (resolved_upg is None and isinstance(entry.get("unupgraded_dsl"), Mapping))
            else (True if resolved_upg is None else bool(resolved_upg),)
        )
        return max(
            _growth_tier_cached(
                str(self._active_dsl(entry, upgraded=st).get("actions") or ""),
                str(self._active_dsl(entry, upgraded=st).get("effects") or ""),
                plan,
                profession,
                norm_ptr,
            )[0]
            for st in states
        )

    def is_profession_engine_card(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        profession: str = "",
        upgraded: Optional[bool] = True,
    ) -> bool:
        """Return True iff card is a persistent engine relevant to `profession`."""
        cid, entry, resolved_upg = self._resolve_card_input(card, upgraded=upgraded)
        if cid is None or entry is None:
            return False
        plan = str(entry.get("plan") or "")
        states = (
            (False, True)
            if (resolved_upg is None and isinstance(entry.get("unupgraded_dsl"), Mapping))
            else (True if resolved_upg is None else bool(resolved_upg),)
        )
        return all(
            _is_profession_engine_cached(
                str(self._active_dsl(entry, upgraded=st).get("actions") or ""),
                plan,
                profession,
            )
            for st in states
        )

    def evaluate_unconfigured_card(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = None,
        profession: str = "",
        pointer_state: Optional[str] = None,
        remaining_turns: Optional[int] = None,
        is_confirmed_final_turn: bool = False,
        remaining_card_uses: int = 1,
        has_other_playable: bool = True,
        preferred_type: str = "none",
        prefer_upgraded: bool = False,
        is_late_phase: bool = False,
        customized: Optional[bool] = None,
        custom_count: int = 0,
        confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        double_window_active: bool = False,
        extra_play_icon: Optional[bool] = None,
    ) -> tuple[tuple, dict[str, Any]]:
        """Return `(rank_tuple, detail_meta)` for deterministic U1–U4 ranking and causal logging."""
        if isinstance(card, Mapping):
            if customized is None and "customized" in card:
                customized = card.get("customized")
            if not custom_count and _is_int(card.get("custom_count")):
                custom_count = int(card["custom_count"])
            if extra_play_icon is None and ("extra_play_icon" in card or "extra_play_diamond" in card):
                extra_play_icon = bool(card.get("extra_play_icon") is True or card.get("extra_play_diamond") is True)
            raw_label = card.get("key") or card.get("name")
            has_identity = bool(raw_label or _is_int(card.get("card_id", card.get("id"))))
        else:
            raw_label = card if isinstance(card, str) else None
            has_identity = bool(card is not None and (not isinstance(card, str) or card.strip()))

        cid, entry, resolved_upg = self._resolve_card_input(card, upgraded=upgraded)
        custom_rank = 0 if customized is True else 1
        custom_cnt_key = -custom_count if (customized is True and custom_count > 0) else 0
        # Cross-card comparison only rewards confirmed `upgraded is True`; `None` and `False` tie at 1.
        cross_upg_rank = 0 if (prefer_upgraded and resolved_upg is True) else 1
        norm_pointer = _normalize_pointer_state(pointer_state)
        is_late_or_fp = bool(is_late_phase or norm_pointer == "full_power")
        default_phase = (1, 2, 1, 3, 3, 1) if is_late_or_fp else (1, 1, 1, 1, 3, 3)

        if cid is None or entry is None:
            recognized_rank = 0 if has_identity else 1
            rank = (0, 0, recognized_rank, 0, 1, 1, default_phase, custom_rank, custom_cnt_key, cross_upg_rank)
            meta = {
                "card_id": None,
                "card_type": "",
                "rarity": "",
                "is_basic": False,
                "u_reason_kind": "unrecognized" if recognized_rank else "normal",
                "growth_tier": 3,
                "growth_tag": "",
                "is_profession_engine": False,
                "score_tier": 2,
                "u1_safe_extra": False,
                "is_late_or_fp": is_late_or_fp,
                "norm_pointer": norm_pointer,
            }
            return rank, meta

        is_trouble = entry.get("type") == "trouble" or entry.get("rarity") == "T" or cid == TROUBLE_CARD_ID
        if is_trouble:
            rank = (1, 0, 0, 4, 0, 1, default_phase, custom_rank, custom_cnt_key, cross_upg_rank)
            meta = {
                "card_id": cid,
                "card_type": "trouble",
                "rarity": "T",
                "is_basic": False,
                "u_reason_kind": "trouble",
                "growth_tier": 3,
                "growth_tag": "",
                "is_profession_engine": False,
                "score_tier": 2,
                "u1_safe_extra": False,
                "is_late_or_fp": is_late_or_fp,
                "norm_pointer": norm_pointer,
            }
            return rank, meta

        cons = self.resolve_conservative_traits(
            card if isinstance(card, Mapping) else cid,
            upgraded=resolved_upg,
            customized=customized,
            confirmed_custom_options=confirmed_custom_options,
            planned_custom_options=planned_custom_options,
        )
        traits = cons["traits"]
        double_legend_rank = 1 if (double_window_active and traits.get("legend_double_immune")) else 0
        imm_stance = traits.get("immediate_stance_change")
        del_stance = traits.get("delayed_stance_change")

        is_wipe = bool(traits.get("consumes_all_resource") or traits.get("consumes_all_genki"))
        final_single_or_sole = bool(
            is_confirmed_final_turn and (remaining_card_uses == 1 or not has_other_playable)
        )
        u4_unlocked = bool(is_wipe and final_single_or_sole)
        genki_halve_unlocked = bool(traits.get("genki_halve") and final_single_or_sole)
        finisher_unlocked = u4_unlocked or genki_halve_unlocked

        drowsy_relaxed = bool(
            is_confirmed_final_turn or (_is_int(remaining_turns) and remaining_turns <= 2)
        )
        has_heavy_debuff = bool(traits.get("has_heavy_debuff"))
        adds_trouble = bool(traits.get("adds_trouble_cards"))

        # Same-stance continuation exempt: 強気 keeps strong, 全力 early keeps preservation (never in Full Power).
        imm_stance_penalty = False
        if imm_stance is not None and norm_pointer != "full_power":
            if profession == "強気" and imm_stance == "strong":
                imm_stance_penalty = False
            elif profession == "全力" and imm_stance == "preservation" and not is_late_phase:
                imm_stance_penalty = False
            else:
                imm_stance_penalty = True

        # Delayed `at:` stance change never breaks current Full Power; only leisure/cross-archetype penalizes U2a.
        del_stance_penalty = False
        if del_stance is not None:
            if del_stance == "leisure":
                del_stance_penalty = True
            elif del_stance == "preservation" and profession in ("全力", "強気"):
                del_stance_penalty = False
            elif del_stance == "strong" and profession == "強気":
                del_stance_penalty = False
            else:
                del_stance_penalty = True

        strong_disruptor = bool(
            traits.get("double_next_card")
            or traits.get("extra_turn")
            or traits.get("exchange_hand")
            or traits.get("has_hold_selected")
            or traits.get("opens_card_modal_immediate")
            or (traits.get("genki_halve") and not genki_halve_unlocked)
            or (imm_stance is not None and norm_pointer == "full_power")
        )
        has_res_cost = bool(cons.get("fixed_resource_costs") or traits.get("resource_buff_cost"))

        plan = str(entry.get("plan") or "")
        eval_states = (
            (False, True)
            if (resolved_upg is None and isinstance(entry.get("unupgraded_dsl"), Mapping))
            else (True if resolved_upg is None else bool(resolved_upg),)
        )
        is_prof_engine = all(
            _is_profession_engine_cached(
                str(self._active_dsl(entry, upgraded=st).get("actions") or ""),
                plan,
                profession,
            )
            for st in eval_states
        )
        gt_pairs = [
            _growth_tier_cached(
                str(self._active_dsl(entry, upgraded=st).get("actions") or ""),
                str(self._active_dsl(entry, upgraded=st).get("effects") or ""),
                plan,
                profession,
                norm_pointer,
            )
            for st in eval_states
        ]
        worst_gt = max(gt_pairs, key=lambda pair: pair[0])
        growth_tier, growth_tag = worst_gt[0], worst_gt[1]

        imm_extra_flag = bool(traits.get("immediate_extra_play"))
        score_tier = max(
            _compute_score_tier(
                str(self._active_dsl(entry, upgraded=st).get("actions") or ""),
                norm_pointer=norm_pointer,
                remaining_turns=remaining_turns,
                remaining_card_uses=remaining_card_uses,
                immediate_extra_play=imm_extra_flag,
            )
            for st in eval_states
        )

        if is_wipe:
            if u4_unlocked:
                u_tier, u_sub, u_reason_kind = 0, 0, "u4_unlocked"
            else:
                u_tier, u_sub, u_reason_kind = 3, 0, "wipe"
        elif genki_halve_unlocked:
            u_tier, u_sub, u_reason_kind = 0, 0, "genki_halve_unlocked"
        elif has_heavy_debuff:
            u_tier, u_sub, u_reason_kind = 2, 0, "heavy_debuff"
        elif adds_trouble and not drowsy_relaxed:
            u_tier, u_sub, u_reason_kind = 2, 0, "adds_trouble"
        elif adds_trouble and drowsy_relaxed:
            u_tier, u_sub, u_reason_kind = 1, 1, "adds_trouble"
        elif strong_disruptor:
            u_tier, u_sub = 1, 1
            if imm_stance is not None and norm_pointer == "full_power":
                u_reason_kind = "strong_disruptor_fp_stance"
            elif traits.get("genki_halve"):
                u_reason_kind = "genki_halve"
            elif traits.get("double_next_card"):
                u_reason_kind = "strong_disruptor_double"
            elif traits.get("extra_turn"):
                u_reason_kind = "strong_disruptor_extra_turn"
            elif traits.get("exchange_hand"):
                u_reason_kind = "strong_disruptor_exchange"
            else:
                u_reason_kind = "strong_disruptor_modal"
        elif has_res_cost:
            u_tier, u_sub, u_reason_kind = 1, 0, "res_cost"
        elif imm_stance_penalty or del_stance_penalty:
            u_tier, u_sub, u_reason_kind = 1, 0, "stance"
        elif traits.get("adds_random_hand_card"):
            u_tier, u_sub, u_reason_kind = 1, 0, "adds_random"
        elif traits.get("intrinsic_timing_sensitive") and not is_prof_engine and not (is_late_or_fp and score_tier == 0):
            u_tier, u_sub, u_reason_kind = 1, 0, "timing_sensitive"
        else:
            u_tier, u_sub, u_reason_kind = 0, 1, "normal"

        card_type = str(entry.get("type") or "")
        pref = preferred_type if isinstance(preferred_type, str) else "none"
        type_mismatch = 0 if (pref in ("", "none") or card_type == pref or finisher_unlocked) else 1

        rarity = str(entry.get("rarity") or "").upper()
        quality_rank = _UNCONFIGURED_RARITY_RANK.get(rarity, 3)
        is_basic = entry.get("sourceType") == "default"
        safe_extra = self.is_safe_extra_play_card(
            card if isinstance(card, Mapping) else cid,
            upgraded=resolved_upg,
            customized=customized,
            confirmed_custom_options=confirmed_custom_options,
            planned_custom_options=planned_custom_options,
            extra_play_icon=extra_play_icon,
        )
        # Cards that already cleared all U1 safety/stance gates with guaranteed immediate +1 play (e.g. #439 in 強気)
        # also earn U1 extra-play priority without weakening L2 cross-profession compression checks.
        u1_safe_extra = bool(
            safe_extra
            or (
                u_tier == 0
                and not cons.get("hazard_custom_uncertain")
                and imm_extra_flag
                and not has_res_cost
                and not strong_disruptor
                and not has_heavy_debuff
                and not adds_trouble
                and not is_wipe
                and not traits.get("adds_deck_cards")
                and not traits.get("adds_random_hand_card")
            )
        )
        has_core_growth = 0 if growth_tier <= 1 else 1
        basic_rank = 1 if is_basic else 0

        if is_late_or_fp:
            phase_key = (
                0 if u1_safe_extra else 1,
                score_tier,
                basic_rank,
                quality_rank,
                growth_tier,
                0 if is_prof_engine else 1,
            )
        elif profession == "元気":
            phase_key = (
                0 if is_prof_engine else 1,
                0 if u1_safe_extra else 1,
                has_core_growth,
                basic_rank,
                growth_tier,
                quality_rank,
            )
        else:
            phase_key = (
                0 if is_prof_engine else 1,
                0 if u1_safe_extra else 1,
                has_core_growth,
                basic_rank,
                quality_rank,
                growth_tier,
            )

        rank = (
            0,
            double_legend_rank,
            0,
            u_tier,
            u_sub,
            type_mismatch,
            phase_key,
            custom_rank,
            custom_cnt_key,
            cross_upg_rank,
        )
        meta = {
            "card_id": cid,
            "card_type": card_type,
            "rarity": rarity,
            "is_basic": is_basic,
            "u_reason_kind": u_reason_kind,
            "growth_tier": growth_tier,
            "growth_tag": growth_tag,
            "is_profession_engine": is_prof_engine,
            "score_tier": score_tier,
            "u1_safe_extra": u1_safe_extra,
            "is_late_or_fp": is_late_or_fp,
            "norm_pointer": norm_pointer,
        }
        return rank, meta

    def unconfigured_card_rank(
        self,
        card: Union[int, str, Mapping[str, Any]],
        *,
        upgraded: Optional[bool] = None,
        profession: str = "",
        pointer_state: Optional[str] = None,
        remaining_turns: Optional[int] = None,
        is_confirmed_final_turn: bool = False,
        remaining_card_uses: int = 1,
        has_other_playable: bool = True,
        preferred_type: str = "none",
        prefer_upgraded: bool = False,
        is_late_phase: bool = False,
        customized: Optional[bool] = None,
        custom_count: int = 0,
        confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
        double_window_active: bool = False,
        extra_play_icon: Optional[bool] = None,
    ) -> tuple:
        """Return deterministic U1–U4 priority tuple (smaller = play earlier) for unconfigured cards."""
        rank, _meta = self.evaluate_unconfigured_card(
            card,
            upgraded=upgraded,
            profession=profession,
            pointer_state=pointer_state,
            remaining_turns=remaining_turns,
            is_confirmed_final_turn=is_confirmed_final_turn,
            remaining_card_uses=remaining_card_uses,
            has_other_playable=has_other_playable,
            preferred_type=preferred_type,
            prefer_upgraded=prefer_upgraded,
            is_late_phase=is_late_phase,
            customized=customized,
            custom_count=custom_count,
            confirmed_custom_options=confirmed_custom_options,
            planned_custom_options=planned_custom_options,
            double_window_active=double_window_active,
            extra_play_icon=extra_play_icon,
        )
        return rank

    def audit_strategy_warnings(
        self,
        profession: str,
        battle_cfg: Mapping[str, Any],
        catalog: Any = None,
        *,
        drinks_cfg: Optional[Mapping[str, Any]] = None,
        acquisition_cfg: Optional[Mapping[str, Any]] = None,
    ) -> list[dict[str, Any]]:
        """Run non-blocking semantic sanity checks against a profession's battle/drink/custom config."""
        if not isinstance(battle_cfg, Mapping):
            return []

        if isinstance(battle_cfg.get("battle"), Mapping):
            battle = battle_cfg["battle"]
            drinks = drinks_cfg if drinks_cfg is not None else battle_cfg.get("drinks")
            acquisition = acquisition_cfg if acquisition_cfg is not None else battle_cfg.get("acquisition")
        else:
            battle = battle_cfg
            drinks = drinks_cfg if drinks_cfg is not None else battle_cfg.get("drinks")
            acquisition = acquisition_cfg if acquisition_cfg is not None else battle_cfg.get("acquisition")

        warnings: list[dict[str, Any]] = []
        priority_ids = [
            cid for cid in battle.get("priority_card_ids", ()) if _is_int(cid)
        ] if isinstance(battle.get("priority_card_ids"), Sequence) else []
        card_rules = [
            rule for rule in battle.get("card_rules", ()) if isinstance(rule, Mapping)
        ] if isinstance(battle.get("card_rules"), Sequence) else []
        play_sequences = [
            seq for seq in battle.get("play_sequences", ()) if isinstance(seq, Mapping)
        ] if isinstance(battle.get("play_sequences"), Sequence) else []

        active_card_ids: set[int] = set(priority_ids)
        sequence_target_ids: set[int] = set()

        seen_double_pairs: set[tuple[int, int]] = set()
        for seq in play_sequences:
            source_cid, target_cids = _extract_sequence_endpoints(seq)
            if source_cid is not None:
                active_card_ids.add(source_cid)
            for target_cid in target_cids:
                active_card_ids.add(target_cid)
                sequence_target_ids.add(target_cid)
            if source_cid is None:
                continue
            source_card = self._cards.get(source_cid)
            if not source_card or not source_card.get("traits", {}).get("double_next_card"):
                continue
            for target_cid in target_cids:
                target_card = self._cards.get(target_cid)
                if not target_card or not target_card.get("traits", {}).get("legend_double_immune"):
                    continue
                pair = (source_cid, target_cid)
                if pair in seen_double_pairs:
                    continue
                seen_double_pairs.add(pair)
                warnings.append(
                    {
                        "code": "legend_double_target",
                        "severity": "warning",
                        "profession": profession,
                        "card_id": target_cid,
                        "source_card_id": source_cid,
                        "drink_id": None,
                        "message": (
                            f"出牌编排中 {self.card_name(source_cid)} 的追加发动效果对 L 卡 "
                            f"{self.card_name(target_cid)} 无效，建议更换后续目标卡。"
                        ),
                    }
                )

        configured_custom_opts: dict[int, set[int]] = {}
        for source_map in (acquisition, battle):
            if not isinstance(source_map, Mapping):
                continue
            raw_customs = source_map.get("customizations")
            if not isinstance(raw_customs, Sequence) or isinstance(raw_customs, (str, bytes)):
                continue
            for entry in raw_customs:
                if not isinstance(entry, Mapping):
                    continue
                cid = entry.get("card_id")
                if not _is_int(cid):
                    continue
                opts = _extract_option_ids_from_raw(entry.get("options", ()))
                if opts:
                    configured_custom_opts.setdefault(cid, set()).update(opts)

        warned_limit_cards: set[int] = set()
        for rule in card_rules:
            cid = rule.get("card_id")
            if not _is_int(cid):
                continue
            if rule.get("max_uses_per_battle") != 1:
                continue
            if rule.get("custom_filter") == "uncustomized":
                continue
            rule_opts = set(_extract_option_ids_from_raw(rule.get("custom_option_ids", ())))
            combined_opts = configured_custom_opts.get(cid, set()) | rule_opts
            has_removes_limit = any(
                (self._customizations.get(oid) or {}).get("traits", {}).get("removes_limit")
                for oid in combined_opts
            )
            if has_removes_limit and cid not in warned_limit_cards:
                warned_limit_cards.add(cid)
                warnings.append(
                    {
                        "code": "removes_limit_with_single_use_cap",
                        "severity": "warning",
                        "profession": profession,
                        "card_id": cid,
                        "drink_id": None,
                        "message": (
                            f"{self.card_name(cid)} 已配置「レッスン中1回の制限削除」定制，"
                            "但卡牌规则仍设置为本场限 1 次，建议放宽或移除本场使用上限。"
                        ),
                    }
                )

        drink_rules: list[Mapping[str, Any]] = []
        if isinstance(drinks, Mapping):
            for key in ("battle_rules", "rules"):
                raw = drinks.get(key)
                if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
                    drink_rules.extend(r for r in raw if isinstance(r, Mapping))
        for key in ("drink_rules", "battle_rules"):
            raw = battle.get(key)
            if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
                drink_rules.extend(r for r in raw if isinstance(r, Mapping))

        warned_boost_extract = False
        for drule in drink_rules:
            if warned_boost_extract:
                break
            if drule.get("drink_id") != BOOST_EXTRACT_DRINK_ID:
                continue
            trigger = drule.get("trigger")
            turn = drule.get("turn")
            if (trigger == "remaining_turn" and turn == 1) or trigger == "last_turn":
                warned_boost_extract = True
                warnings.append(
                    {
                        "code": "boost_extract_last_turn",
                        "severity": "warning",
                        "profession": profession,
                        "card_id": None,
                        "drink_id": BOOST_EXTRACT_DRINK_ID,
                        "message": (
                            "ブーストエキス 持续 3 回合，配置在剩余 1 回合使用会浪费 2 回合增益，"
                            "建议提前至剩余 3–4 回合。"
                        ),
                    }
                )

        if WADAI_FUTTOU_CARD_ID in active_card_ids and KYAKKOU_CARD_ID in active_card_ids:
            warnings.append(
                {
                    "code": "wadai_kyakkou_conflict",
                    "severity": "warning",
                    "profession": profession,
                    "card_id": WADAI_FUTTOU_CARD_ID,
                    "related_card_id": KYAKKOU_CARD_ID,
                    "drink_id": None,
                    "message": (
                        f"{self.card_name(WADAI_FUTTOU_CARD_ID)}（需好调≥8且耗绝好调）与 "
                        f"{self.card_name(KYAKKOU_CARD_ID)}（持续消耗好调）同池混配容易互相抢占好调资源，"
                        "建议二选一或补充好调供给。"
                    ),
                }
            )

        checked_wipe_cards: set[int] = set()
        for cid in (*priority_ids, *sorted(sequence_target_ids)):
            if cid in checked_wipe_cards:
                continue
            checked_wipe_cards.add(cid)
            card = self._cards.get(cid)
            if not card:
                continue
            ctraits = card.get("traits", {})
            if not (ctraits.get("consumes_all_genki") or ctraits.get("consumes_all_resource")):
                continue
            has_guard = any(
                rule.get("card_id") == cid
                and _is_gate_rule(rule)
                and _has_final_turn_condition(rule.get("conditions"))
                for rule in card_rules
            )
            if not has_guard:
                is_genki = bool(ctraits.get("consumes_all_genki"))
                warnings.append(
                    {
                        "code": "consumes_all_genki_unprotected" if is_genki else "consumes_all_resource_unprotected",
                        "severity": "warning",
                        "profession": profession,
                        "card_id": cid,
                        "drink_id": None,
                        "message": (
                            f"{self.card_name(cid)} 使用后会清零全部元气，"
                            "建议配置末回合触发条件（如剩余回合 <= 1）避免提前耗光元气。"
                            if is_genki
                            else f"{self.card_name(cid)} 使用后会清零关键资源或全部体力，"
                            "建议配置末回合触发条件（如剩余回合 <= 1）避免提前误用。"
                        ),
                    }
                )

        return warnings


_CACHE_LOCK = threading.Lock()
_CACHE: dict[Path, tuple[int, int, CardSemanticsRegistry]] = {}
_DRINK_STAMINA_CACHE: dict[Path, tuple[int, int, dict[int, int]]] = {}


def clear_card_semantics_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
        _DRINK_STAMINA_CACHE.clear()


def _load_drink_fixed_stamina_costs(path: Optional[Union[str, Path]] = None) -> dict[int, int]:
    target = (Path(path) if path is not None else DEFAULT_DRINK_CATALOG_PATH).resolve()
    stat = target.stat()
    key_stamp = (stat.st_mtime_ns, stat.st_size)
    with _CACHE_LOCK:
        cached = _DRINK_STAMINA_CACHE.get(target)
        if cached is not None and cached[0] == key_stamp[0] and cached[1] == key_stamp[1]:
            return cached[2]
    doc = json.loads(target.read_text(encoding="utf-8-sig"))
    costs: dict[int, int] = {}
    for drink in doc.get("drinks", ()):
        if not isinstance(drink, Mapping) or not _is_int(drink.get("id")):
            continue
        actions = _strip_at_blocks(str(drink.get("actions") or ""))
        nums = [int(v) for v in _DIRECT_STAMINA_NUM_RE.findall(actions)]
        if nums:
            costs[drink["id"]] = sum(nums)
    with _CACHE_LOCK:
        _DRINK_STAMINA_CACHE[target] = (key_stamp[0], key_stamp[1], costs)
    return costs


def load_card_semantics(path: Optional[Union[str, Path]] = None) -> CardSemanticsRegistry:
    """Load `hif_card_semantics.json` with thread-safe path + stat caching."""
    target = (Path(path) if path is not None else DEFAULT_SEMANTICS_PATH).resolve()
    stat = target.stat()
    key_stamp = (stat.st_mtime_ns, stat.st_size)
    with _CACHE_LOCK:
        cached = _CACHE.get(target)
        if cached is not None and cached[0] == key_stamp[0] and cached[1] == key_stamp[1]:
            return cached[2]
    registry = CardSemanticsRegistry.from_file(target)
    with _CACHE_LOCK:
        _CACHE[target] = (key_stamp[0], key_stamp[1], registry)
    return registry


def adds_to_hand_immediate(
    card_id_or_name: Union[int, str],
    *,
    upgraded: bool = True,
    confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
) -> bool:
    return load_card_semantics().adds_to_hand_immediate(
        card_id_or_name,
        upgraded=upgraded,
        confirmed_custom_options=confirmed_custom_options,
    )


def opens_card_modal_immediate(
    card_id_or_name: Union[int, str],
    *,
    upgraded: bool = True,
    confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
) -> bool:
    return load_card_semantics().opens_card_modal_immediate(
        card_id_or_name,
        upgraded=upgraded,
        confirmed_custom_options=confirmed_custom_options,
    )


def fixed_resource_costs(
    card_id_or_name: Union[int, str],
    *,
    upgraded: bool = True,
    confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
) -> dict[str, int]:
    return load_card_semantics().fixed_resource_costs(
        card_id_or_name,
        upgraded=upgraded,
        confirmed_custom_options=confirmed_custom_options,
    )


def card_worst_case_hp_cost(
    card_id_or_name: Union[int, str],
    *,
    upgraded: bool = True,
    genki: Optional[int] = None,
    confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
) -> int:
    return load_card_semantics().card_worst_case_hp_cost(
        card_id_or_name,
        upgraded=upgraded,
        genki=genki,
        confirmed_custom_options=confirmed_custom_options,
    )


def drink_fixed_stamina_cost(drink_id: int) -> int:
    if not _is_int(drink_id):
        return 0
    return _load_drink_fixed_stamina_costs().get(drink_id, 0)


def is_safe_hand_room_card(
    card_id_or_name: Union[int, str, Mapping[str, Any]],
    *,
    upgraded: Optional[bool] = True,
    conditions: Sequence[Mapping[str, Any]] = (),
    hud_values: Optional[Mapping[str, Any]] = None,
    remaining_card_uses: Optional[int] = None,
    confirmed_custom_options: Union[Sequence[int], Mapping[Any, int]] = (),
    drink_fixed_stamina_cost: int = 0,
    excluded_card_ids: Sequence[int] = (),
    excluded_card_names: Sequence[str] = (),
    customized: Optional[bool] = None,
    planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
) -> bool:
    return load_card_semantics().is_safe_hand_room_card(
        card_id_or_name,
        upgraded=upgraded,
        conditions=conditions,
        hud_values=hud_values,
        remaining_card_uses=remaining_card_uses,
        confirmed_custom_options=confirmed_custom_options,
        drink_fixed_stamina_cost=drink_fixed_stamina_cost,
        excluded_card_ids=excluded_card_ids,
        excluded_card_names=excluded_card_names,
        customized=customized,
        planned_custom_options=planned_custom_options,
    )


def resolve_effective_traits(
    card: Union[int, str, Mapping[str, Any]],
    custom_option_ids: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    *,
    upgraded: bool = True,
    customized: Optional[bool] = None,
    confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
) -> dict[str, Any]:
    return load_card_semantics().resolve_effective_traits(
        card,
        custom_option_ids,
        upgraded=upgraded,
        customized=customized,
        confirmed_custom_options=confirmed_custom_options,
    )


def resolve_conservative_traits(
    card: Union[int, str, Mapping[str, Any]],
    *,
    upgraded: Optional[bool] = None,
    customized: Optional[bool] = None,
    confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    custom_options_ambiguous: bool = False,
) -> dict[str, Any]:
    return load_card_semantics().resolve_conservative_traits(
        card,
        upgraded=upgraded,
        customized=customized,
        confirmed_custom_options=confirmed_custom_options,
        planned_custom_options=planned_custom_options,
        custom_options_ambiguous=custom_options_ambiguous,
    )


def is_safe_extra_play_card(
    card: Union[int, str, Mapping[str, Any]],
    *,
    upgraded: Optional[bool] = None,
    customized: Optional[bool] = None,
    confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    extra_play_icon: Optional[bool] = None,
    custom_options_ambiguous: bool = False,
) -> bool:
    return load_card_semantics().is_safe_extra_play_card(
        card,
        upgraded=upgraded,
        customized=customized,
        confirmed_custom_options=confirmed_custom_options,
        planned_custom_options=planned_custom_options,
        extra_play_icon=extra_play_icon,
        custom_options_ambiguous=custom_options_ambiguous,
    )


def is_safe_compression_card(
    card: Union[int, str, Mapping[str, Any]],
    *,
    upgraded: Optional[bool] = None,
    customized: Optional[bool] = None,
    confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    custom_options_ambiguous: bool = False,
) -> bool:
    return load_card_semantics().is_safe_compression_card(
        card,
        upgraded=upgraded,
        customized=customized,
        confirmed_custom_options=confirmed_custom_options,
        planned_custom_options=planned_custom_options,
        custom_options_ambiguous=custom_options_ambiguous,
    )


def immediate_draw_count(
    card: Union[int, str, Mapping[str, Any]],
    *,
    upgraded: Optional[bool] = True,
) -> int:
    return load_card_semantics().immediate_draw_count(card, upgraded=upgraded)


def growth_tier_for_card(
    card: Union[int, str, Mapping[str, Any]],
    *,
    profession: str = "",
    pointer_state: Optional[str] = None,
    upgraded: Optional[bool] = True,
) -> int:
    return load_card_semantics().growth_tier_for_card(
        card,
        profession=profession,
        pointer_state=pointer_state,
        upgraded=upgraded,
    )


def is_profession_engine_card(
    card: Union[int, str, Mapping[str, Any]],
    *,
    profession: str = "",
    upgraded: Optional[bool] = True,
) -> bool:
    return load_card_semantics().is_profession_engine_card(
        card,
        profession=profession,
        upgraded=upgraded,
    )


def evaluate_unconfigured_card(
    card: Union[int, str, Mapping[str, Any]],
    *,
    upgraded: Optional[bool] = None,
    profession: str = "",
    pointer_state: Optional[str] = None,
    remaining_turns: Optional[int] = None,
    is_confirmed_final_turn: bool = False,
    remaining_card_uses: int = 1,
    has_other_playable: bool = True,
    preferred_type: str = "none",
    prefer_upgraded: bool = False,
    is_late_phase: bool = False,
    customized: Optional[bool] = None,
    custom_count: int = 0,
    confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    double_window_active: bool = False,
    extra_play_icon: Optional[bool] = None,
) -> tuple[tuple, dict[str, Any]]:
    return load_card_semantics().evaluate_unconfigured_card(
        card,
        upgraded=upgraded,
        profession=profession,
        pointer_state=pointer_state,
        remaining_turns=remaining_turns,
        is_confirmed_final_turn=is_confirmed_final_turn,
        remaining_card_uses=remaining_card_uses,
        has_other_playable=has_other_playable,
        preferred_type=preferred_type,
        prefer_upgraded=prefer_upgraded,
        is_late_phase=is_late_phase,
        customized=customized,
        custom_count=custom_count,
        confirmed_custom_options=confirmed_custom_options,
        planned_custom_options=planned_custom_options,
        double_window_active=double_window_active,
        extra_play_icon=extra_play_icon,
    )


def unconfigured_card_rank(
    card: Union[int, str, Mapping[str, Any]],
    *,
    upgraded: Optional[bool] = None,
    profession: str = "",
    pointer_state: Optional[str] = None,
    remaining_turns: Optional[int] = None,
    is_confirmed_final_turn: bool = False,
    remaining_card_uses: int = 1,
    has_other_playable: bool = True,
    preferred_type: str = "none",
    prefer_upgraded: bool = False,
    is_late_phase: bool = False,
    customized: Optional[bool] = None,
    custom_count: int = 0,
    confirmed_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    planned_custom_options: Optional[Union[Sequence[int], Mapping[Any, int]]] = None,
    double_window_active: bool = False,
    extra_play_icon: Optional[bool] = None,
) -> tuple:
    return load_card_semantics().unconfigured_card_rank(
        card,
        upgraded=upgraded,
        profession=profession,
        pointer_state=pointer_state,
        remaining_turns=remaining_turns,
        is_confirmed_final_turn=is_confirmed_final_turn,
        remaining_card_uses=remaining_card_uses,
        has_other_playable=has_other_playable,
        preferred_type=preferred_type,
        prefer_upgraded=prefer_upgraded,
        is_late_phase=is_late_phase,
        customized=customized,
        custom_count=custom_count,
        confirmed_custom_options=confirmed_custom_options,
        planned_custom_options=planned_custom_options,
        double_window_active=double_window_active,
        extra_play_icon=extra_play_icon,
    )


def audit_strategy_warnings(
    profession: str,
    battle_cfg: Mapping[str, Any],
    catalog: Any = None,
    *,
    drinks_cfg: Optional[Mapping[str, Any]] = None,
    acquisition_cfg: Optional[Mapping[str, Any]] = None,
) -> list[dict[str, Any]]:
    registry = catalog if isinstance(catalog, CardSemanticsRegistry) else load_card_semantics()
    return registry.audit_strategy_warnings(
        profession,
        battle_cfg,
        catalog=catalog,
        drinks_cfg=drinks_cfg,
        acquisition_cfg=acquisition_cfg,
    )
