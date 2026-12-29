"""HIF 饮料按流派效果评分兜底引擎（严格零 maa 依赖；禁饮永不复活，用户配置最高优先）。"""
from __future__ import annotations

import json
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

_EXT_DIR = Path(__file__).resolve().parent


def _drink_name_key(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name or "").split())

# HIF 6 职业 → (效果域, 目录 plan)
PROFESSION_SCOPES: dict[str, tuple[str, str]] = {
    "好调": ("感性·好调", "sense"),
    "集中": ("感性·集中", "sense"),
    "好印象": ("理性·好印象", "logic"),
    "元気": ("理性·干劲", "logic"),
    "全力": ("非凡·全力", "anomaly"),
    "強気": ("非凡·强气", "anomaly"),
}

RARITY_RANK: dict[str, int] = {"SSR": 3, "SR": 2, "R": 1}

# 饮料核心效果 DSL 评分表（匹配本地 hif_drink_catalog.json 的 actions）
HIF_DRINK_EFFECT_SCORES: dict[str, dict[str, tuple[int, str]]] = {
    "common": {
        "addRandomUpgradedSSRCardToHand": (95, "生成强化 SSR，补充打分手牌"),
        "cardUsesRemaining+=1": (81, "追加一次出牌机会"),
        "setScoreBuff(0.3,3); halfCostTurns+=3; fixedStamina-=2": (76, "增分并减费"),
        "setScoreBuff(0.1,5); drawCard(2); fixedStamina-=2; at:afterStartOfTurn { drawCard; limit:5 }": (
            73,
            "增分并持续补牌",
        ),
    },
    "感性·集中": {
        "at:endOfTurn { concentration+=1 }": (71, "持续积累集中"),
    },
    "sense": {
        "moveSelectedToHand[deck | discarded]; nullifyCostCards+=2; fixedStamina-=2; doubleCostTurns+=1": (
            78,
            "取回输出牌并免除费用",
        ),
        "perfectConditionTurns+=2; upgradeHand": (76, "绝好调并强化手牌"),
    },
    "理性·好印象": {
        "score+=goodImpressionTurns; genki+=3": (85, "好印象直接转分"),
        "at:endOfTurn { goodImpressionTurns+=1 }": (71, "每回合补好印象"),
    },
    "理性·干劲": {
        "at:endOfTurn { motivation+=1 }": (71, "每回合补干劲"),
    },
    "logic": {
        "at:cardUsed[active] { if:cardRarity!=L { doubleCardEffectCards+=1 }; limit:1; ttl:1 }; fixedStamina-=2; doubleCostTurns+=1": (
            82,
            "重复发动主动牌",
        ),
    },
    "非凡·全力": {
        "at:startOfTurn { fullPowerCharge+=1 }": (73, "每回合充能"),
    },
    "anomaly": {
        "turnsRemaining+=1; fixedStamina-=2; doubleCostTurns+=1": (84, "延长一回合"),
        "setStance(strength2); halfCostTurns+=1": (74, "进入强气二阶并减费"),
    },
}


@lru_cache(maxsize=8)
def _load_catalog_cached(path_str: str) -> dict[str, dict]:
    try:
        with open(path_str, encoding="utf-8") as file:
            drinks = json.load(file).get("drinks", [])
    except (OSError, ValueError, TypeError):
        return {}
    by_key: dict[str, dict] = {}
    for item in drinks:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]:
            by_key[_drink_name_key(item["name"])] = item
    return by_key


def load_drink_catalog(catalog_path=None) -> dict[str, dict]:
    """按标准化名称索引本地 28 瓶饮料目录（含 id/name/rarity/plan/actions）。"""
    path = Path(catalog_path).resolve() if catalog_path is not None else (_EXT_DIR / "catalog" / "hif_drink_catalog.json").resolve()
    return dict(_load_catalog_cached(str(path)))


def score_drink(name: str, profession: str = "", *, catalog=None) -> tuple[int, int, int]:
    """返回 (效果分, 稀有度分, 计划匹配分)；未收录返回 (0, 0, 0)。"""
    key = _drink_name_key(name)
    if not key:
        return (0, 0, 0)
    by_key = load_drink_catalog() if catalog is None else {
        _drink_name_key(d["name"]): d for d in catalog if isinstance(d, dict) and d.get("name")
    }
    item = by_key.get(key)
    if not item:
        return (0, 0, 0)
    actions = str(item.get("actions", "") or "")
    effect_scope, plan_scope = PROFESSION_SCOPES.get(profession, ("", ""))
    effect_score = 0
    for scope in (effect_scope, plan_scope, "common"):
        if not scope:
            continue
        matched = HIF_DRINK_EFFECT_SCORES.get(scope, {}).get(actions)
        if matched is not None:
            effect_score = matched[0]
            break
    rarity_score = RARITY_RANK.get(str(item.get("rarity", "")), 0)
    drink_plan = str(item.get("plan", "") or "")
    plan_score = 2 if plan_scope and drink_plan == plan_scope else (1 if drink_plan == "free" else 0)
    return (effect_score, rarity_score, plan_score)


def choose_fallback_drink(
    candidates: Iterable[str],
    profession: str = "",
    *,
    disabled_names: Iterable[str] = (),
    catalog=None,
) -> Optional[int]:
    """在未命中用户显式名单时，从候选饮料中按效果评分择优；严禁选入 disabled_names。"""
    disabled = {_drink_name_key(name) for name in disabled_names if name}
    best_index: Optional[int] = None
    best_key = None
    for index, raw_name in enumerate(candidates):
        key = _drink_name_key(raw_name)
        if not key or key in disabled:
            continue
        score = score_drink(raw_name, profession, catalog=catalog)
        rank = (score[0], score[1], score[2], -index)
        if best_key is None or rank > best_key:
            best_key = rank
            best_index = index
    return best_index


def rank_keep_drinks(
    entries: list[dict],
    capacity: int,
    priority: Iterable[str],
    disabled: Iterable[str] = (),
    profession: str = "",
    *,
    catalog=None,
    max_counts: Optional[dict[str, int]] = None,
) -> set[int]:
    """满栏所持上限页保留集选择：未超上限名单/评分优先 > 超上限多余副本(tier 2) > 禁用垫底(tier 3)。"""
    priority_list = list(priority or ())
    ranks = {_drink_name_key(name): i for i, name in enumerate(priority_list)}
    disabled_keys = {_drink_name_key(name) for name in (disabled or ())}
    cap_by_key: dict[str, int] = {}
    if isinstance(max_counts, dict):
        for raw_name, raw_cap in max_counts.items():
            if not isinstance(raw_name, str) or type(raw_cap) is not int or raw_cap < 0:
                continue
            key = _drink_name_key(raw_name)
            if key:
                cap_by_key[key] = raw_cap

    # 同种饮料按 held 优先、列表靠前优先编副本序 copy_idx=0,1,2...，用于判定超上限副本。
    copy_indices: dict[int, int] = {}
    if cap_by_key:
        seen_copies: dict[str, int] = {}
        for idx in sorted(range(len(entries)), key=lambda i: (entries[i].get("group") != "held", i)):
            key = _drink_name_key(entries[idx].get("name") or "")
            if key:
                copy_indices[idx] = seen_copies.get(key, 0)
                seen_copies[key] = copy_indices[idx] + 1

    def sort_key(i: int):
        entry = entries[i]
        name = entry.get("name") or ""
        key = _drink_name_key(name)
        is_received = entry.get("group") != "held"
        if key in disabled_keys:
            return (3, 0, (0, 0, 0), is_received, i)
        if key in ranks:
            base_tier = 0
            base_sub = (ranks[key], 0, 0)
        else:
            base_tier = 1
            if profession:
                e_score, r_score, p_score = score_drink(name, profession, catalog=catalog)
                base_sub = (-e_score, -r_score, -p_score)
            else:
                base_sub = (0, 0, 0)
        cap = cap_by_key.get(key)
        if cap is not None and copy_indices.get(i, 0) >= cap:
            return (2, base_tier, base_sub, is_received, i)
        return (base_tier, 0, base_sub, is_received, i)

    return set(sorted(range(len(entries)), key=sort_key)[:capacity])


@lru_cache(maxsize=8)
def _load_catalog_by_id_cached(path_str: str) -> dict[int, dict]:
    try:
        with open(path_str, encoding="utf-8") as file:
            drinks = json.load(file).get("drinks", [])
    except (OSError, ValueError, TypeError):
        return {}
    by_id: dict[int, dict] = {}
    for item in drinks:
        if isinstance(item, dict) and type(item.get("id")) is int and item["id"] > 0:
            by_id[item["id"]] = item
    return by_id


def load_drink_catalog_by_id(catalog_path=None) -> dict[int, dict]:
    """按整数 drink_id 索引本地 28 瓶饮料目录（Schema v2 主键访问）。"""
    path = Path(catalog_path).resolve() if catalog_path is not None else (_EXT_DIR / "catalog" / "hif_drink_catalog.json").resolve()
    return dict(_load_catalog_by_id_cached(str(path)))


def score_drink_id(drink_id: int, profession: str = "", *, catalog_by_id=None) -> tuple[int, int, int]:
    """按整数 drink_id 计算 (效果分, 稀有度分, 计划匹配分)；未收录返回 (0, 0, 0)。"""
    if type(drink_id) is not int:
        return (0, 0, 0)
    by_id = load_drink_catalog_by_id() if catalog_by_id is None else catalog_by_id
    item = by_id.get(drink_id)
    if not item or not item.get("name"):
        return (0, 0, 0)
    return score_drink(str(item["name"]), profession, catalog=list(by_id.values()))


def choose_fallback_drink_id(
    candidate_ids: Iterable[int],
    profession: str = "",
    *,
    disabled_ids: Iterable[int] = (),
    catalog_by_id=None,
) -> Optional[int]:
    """按整数 drink_id 在候选中按流派效果评分择优；严禁选入 disabled_ids。"""
    disabled = {did for did in disabled_ids if type(did) is int}
    by_id = load_drink_catalog_by_id() if catalog_by_id is None else catalog_by_id
    best_index: Optional[int] = None
    best_key = None
    for index, did in enumerate(candidate_ids):
        if type(did) is not int or did in disabled or did not in by_id:
            continue
        score = score_drink_id(did, profession, catalog_by_id=by_id)
        rank = (score[0], score[1], score[2], -index)
        if best_key is None or rank > best_key:
            best_key = rank
            best_index = index
    return best_index


def rank_keep_drinks_v2(
    entries: list[dict],
    capacity: int,
    keep_drink_ids: Iterable[int],
    disabled_drink_ids: Iterable[int] = (),
    profession: str = "",
    *,
    catalog_by_id=None,
    max_counts: Optional[dict[int | str, int]] = None,
) -> set[int]:
    """Schema v2 满栏保留集选择：以整数 drink_id 解析名称后复用 rank_keep_drinks 分层逻辑。"""
    by_id = load_drink_catalog_by_id() if catalog_by_id is None else catalog_by_id
    priority_names = [str(by_id[did]["name"]) for did in keep_drink_ids if did in by_id and by_id[did].get("name")]
    disabled_names = [str(by_id[did]["name"]) for did in disabled_drink_ids if did in by_id and by_id[did].get("name")]
    resolved_max_counts: Optional[dict[str, int]] = None
    if isinstance(max_counts, dict):
        resolved_max_counts = {}
        for k, cap in max_counts.items():
            if type(cap) is not int or cap < 0:
                continue
            if type(k) is int and k in by_id and by_id[k].get("name"):
                resolved_max_counts[str(by_id[k]["name"])] = cap
            elif isinstance(k, str) and k:
                resolved_max_counts[k] = cap
    normalized_entries = []
    for entry in entries:
        if entry.get("name"):
            normalized_entries.append(entry)
        else:
            did = entry.get("drink_id")
            name = str(by_id[did]["name"]) if type(did) is int and did in by_id and by_id[did].get("name") else ""
            normalized_entries.append({**entry, "name": name})
    return rank_keep_drinks(
        normalized_entries,
        capacity,
        priority_names,
        disabled_names,
        profession=profession,
        catalog=list(by_id.values()),
        max_counts=resolved_max_counts,
    )
