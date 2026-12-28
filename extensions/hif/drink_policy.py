"""HIF 饮料按流派效果评分兜底引擎（零 maa 依赖，直接消费本地 hif_drink_catalog.json）。

严格分层原则：
- Tier 0（硬禁红线）：用户配置中禁用的饮料（first_battle_enabled=False 且 second_battle_enabled=False）永不复活；
- Tier 1（用户显式配置）：用户在「HIF 策略 → 饮料」中设置的顺序与购买开关永远最高优先；
- Tier 2（免费场景兜底）：仅在未命中用户显式名单时，按当前职业效果 DSL 评分择优（取代盲选第一瓶）。
"""
from __future__ import annotations

import json
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

_EXT_DIR = Path(__file__).resolve().parent


def _drink_name_key(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name or "").split())

# HIF 6 职业映射到效果域（与上游 4ac2ef8 hif_drinks 及本地目录 plan 对应）。
PROFESSION_SCOPES: dict[str, tuple[str, str]] = {
    "好调": ("感性·好调", "sense"),
    "集中": ("感性·集中", "sense"),
    "好印象": ("理性·好印象", "logic"),
    "元気": ("理性·干劲", "logic"),
    "全力": ("非凡·全力", "anomaly"),
    "強気": ("非凡·强气", "anomaly"),
}

RARITY_RANK: dict[str, int] = {"SSR": 3, "SR": 2, "R": 1}

# 上游 4ac2ef8 hif_drinks 14 条核心效果 DSL 评分表（100% 匹配本地 hif_drink_catalog.json 的 actions）。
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
) -> set[int]:
    """满栏所持上限页保留集选择：用户名单绝对优先 > 未配置按流派效果评分 > 禁用垫底。"""
    priority_list = list(priority or ())
    ranks = {_drink_name_key(name): i for i, name in enumerate(priority_list)}
    disabled_keys = {_drink_name_key(name) for name in (disabled or ())}

    def sort_key(i: int):
        entry = entries[i]
        name = entry.get("name") or ""
        key = _drink_name_key(name)
        if key in disabled_keys:
            tier = 2
            sub = (0, 0, 0)
        elif key in ranks:
            tier = 0
            sub = (ranks[key], 0, 0)
        else:
            tier = 1
            if profession:
                e_score, r_score, p_score = score_drink(name, profession, catalog=catalog)
                sub = (-e_score, -r_score, -p_score)
            else:
                sub = (0, 0, 0)
        return (tier, sub, entry.get("group") != "held", i)

    return set(sorted(range(len(entries)), key=sort_key)[:capacity])
