"""HIF 卡牌零外部库智能兜底引擎（严格零 maa 依赖，消费本地 target/priority 目录）。"""
from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional, Sequence

_EXT_DIR = Path(__file__).resolve().parent

PROFESSION_PLAN: dict[str, str] = {
    "好调": "sense",
    "集中": "sense",
    "好印象": "logic",
    "元気": "logic",
    "全力": "anomaly",
    "強気": "anomaly",
}

ACQUIRE_RARITY_RANK: dict[str, int] = {"L": 5, "LR": 5, "SSR": 4, "SR": 3, "R": 2, "N": 1}
REMOVE_RARITY_RANK: dict[str, int] = {"N": 40, "R": 30, "SR": 20, "SSR": 10, "L": 5, "LR": 5}

_OCR_CONFUSABLE_TABLE = str.maketrans({
    "夕": "タ",
    "一": "ー",
    "爱": "愛",
    "现": "現",
    "线": "線",
    "儿": "ル",
    "妇": "好",
    "彼": "線",
    "琪": "現",
    "要": "愛",
    "在": "仕",
    "章": "草",
})
_OCR_PRESERVED_SYMBOLS = frozenset("♡♥()")
OCR_FUZZY_MIN_CONFIDENCE = 0.65
OCR_FUZZY_MIN_LENGTH = 5
OCR_FUZZY_1SUB_MIN_SIM = 0.80
OCR_FUZZY_GENERAL_MIN_SIM = 0.90
OCR_FUZZY_MIN_MARGIN = 0.08
_OCR_FLOAT_EPS = 1e-12


def _strip_ocr_invisible(text: str) -> str:
    """NFKC 归一化并移除空白、Unicode Cf 格式符与变体选择符。"""
    return "".join(
        ch
        for ch in unicodedata.normalize("NFKC", str(text or ""))
        if not ch.isspace()
        and unicodedata.category(ch) != "Cf"
        and not (0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF)
    )


def _fold_confusables_normalized(exact: str) -> str:
    # 一人→ーズ 必须在 一→ー 之前执行，避免 一 被提前改写导致组合映射失效。
    return exact.replace("一人", "ーズ").translate(_OCR_CONFUSABLE_TABLE)


def _hiragana_to_katakana(text: str) -> str:
    return "".join(chr(ord(ch) + 0x60) if "\u3041" <= ch <= "\u3096" else ch for ch in text)


def normalize_card_ocr_exact(text: str) -> str:
    """NFKC 归一化、去空白/Cf/变体选择符并去掉末尾 +，保留全部标点与符号用于原名精确查表。"""
    return _strip_ocr_invisible(text).rstrip("+")


def fold_card_ocr_confusables(text: str) -> str:
    """折叠日文 OCR 实证形近字（含 一人→ーズ 及 CJK 混淆表），保留标点与符号。"""
    return _fold_confusables_normalized(normalize_card_ocr_exact(text))


def _strip_non_preserved_punct(folded: str) -> str:
    return "".join(ch for ch in folded if ch.isalnum() or ch in _OCR_PRESERVED_SYMBOLS)


def _strip_all_punct(folded: str) -> str:
    return "".join(ch for ch in folded if ch.isalnum())


def normalize_card_ocr_punctuation(text: str) -> str:
    """形近字折叠并剥离一般标点，但强制保留 ♡/♥ 与括号 () 防姐妹卡碰撞。"""
    return _strip_non_preserved_punct(fold_card_ocr_confusables(text))


def normalize_card_ocr_kana(text: str) -> str:
    """保 ♡/♥/() 去标点后将平假名统一映射至片假名（+0x60），仅作精确归一未命中时的唯一兜底。"""
    return _hiragana_to_katakana(normalize_card_ocr_punctuation(text))


@lru_cache(maxsize=16)
def _build_ocr_match_index(scope_keys: tuple[str, ...]) -> dict:
    exact_map: dict[str, list[str]] = {}
    fold_map: dict[str, list[str]] = {}
    punct_map: dict[str, list[str]] = {}
    alnum_map: dict[str, list[str]] = {}
    kana_map: dict[str, list[str]] = {}
    alnum_kana_map: dict[str, list[str]] = {}
    entries: list[tuple[str, str]] = []
    for key in scope_keys:
        exact = normalize_card_ocr_exact(key)
        if not exact:
            continue
        exact_map.setdefault(exact, []).append(key)
        folded = _fold_confusables_normalized(exact)
        fold_map.setdefault(folded, []).append(key)
        punct = _strip_non_preserved_punct(folded)
        if punct:
            punct_map.setdefault(punct, []).append(key)
            entries.append((key, punct))
            kana = _hiragana_to_katakana(punct)
            if kana:
                kana_map.setdefault(kana, []).append(key)
        alnum = _strip_all_punct(folded)
        if alnum:
            alnum_map.setdefault(alnum, []).append(key)
            alnum_kana = _hiragana_to_katakana(alnum)
            if alnum_kana:
                alnum_kana_map.setdefault(alnum_kana, []).append(key)
    return {
        "exact_map": exact_map,
        "fold_map": fold_map,
        "punct_map": punct_map,
        "alnum_map": alnum_map,
        "kana_map": kana_map,
        "alnum_kana_map": alnum_kana_map,
        "entries": tuple(entries),
    }


def _has_longer_prefix_match(query: str, bucket_map: dict[str, list[str]]) -> bool:
    return any(other != query and other.startswith(query) for other in bucket_map)


@lru_cache(maxsize=16)
def _prepare_ocr_match_context(
    catalog_keys: tuple[str, ...],
    full_catalog_keys: Optional[tuple[str, ...]] = None,
) -> Optional[tuple[frozenset[str], dict]]:
    cat_list = tuple(dict.fromkeys(k for k in catalog_keys if normalize_card_ocr_exact(k)))
    if not cat_list:
        return None
    cat_set = frozenset(cat_list)
    if full_catalog_keys is not None:
        cat_exacts = {normalize_card_ocr_exact(k) for k in cat_list}
        scope_list = list(cat_list)
        seen_scope = set(cat_list)
        for key in full_catalog_keys:
            if key not in seen_scope:
                ex = normalize_card_ocr_exact(key)
                if ex and ex not in cat_exacts:
                    scope_list.append(key)
                    seen_scope.add(key)
        scope_keys = tuple(scope_list)
    else:
        scope_keys = cat_list
    return cat_set, _build_ocr_match_index(scope_keys)


def match_card_name_tolerant(
    text: str,
    catalog_keys: Sequence[str],
    *,
    clipped: bool = False,
    confidence: Optional[float] = None,
    full_catalog_keys: Optional[Sequence[str]] = None,
) -> Optional[str]:
    """489 卡实证安全 OCR 纯文本容错匹配：原名精确 → 形近字折叠 → 保 ♡/♥/() 去标点 → 平假名→片假名唯一兜底 → 分差模糊匹配。"""
    raw_compact = _strip_ocr_invisible(text)
    query_exact = raw_compact.rstrip("+")
    if not query_exact or not catalog_keys:
        return None
    has_trailing_plus = raw_compact.endswith("+")

    cat_tuple = tuple(k for k in catalog_keys if isinstance(k, str))
    if not cat_tuple:
        return None
    full_tuple = (
        tuple(k for k in full_catalog_keys if isinstance(k, str))
        if full_catalog_keys is not None
        else None
    )
    prepared = _prepare_ocr_match_context(cat_tuple, full_tuple)
    if prepared is None:
        return None
    cat_set, index = prepared
    allow_prefix_ambiguity = not (clipped and not has_trailing_plus)

    # Layer 1: 带标点原名精确查表优先
    exact_hits = index["exact_map"].get(query_exact, ())
    if exact_hits:
        if len(exact_hits) != 1 or (not allow_prefix_ambiguity and _has_longer_prefix_match(query_exact, index["exact_map"])):
            return None
        return exact_hits[0] if exact_hits[0] in cat_set else None

    # Layer 2: 形近字折叠（一人→ーズ 及实证 CJK/假名混淆表）
    query_fold = _fold_confusables_normalized(query_exact)
    fold_hits = index["fold_map"].get(query_fold, ())
    if fold_hits:
        if len(fold_hits) != 1 or (not allow_prefix_ambiguity and _has_longer_prefix_match(query_fold, index["fold_map"])):
            return None
        return fold_hits[0] if fold_hits[0] in cat_set else None

    # Layer 3: 保 ♡/♥ 与 () 去标点归一化（多对一或被剥离符号撞姐妹卡一律拒判）
    query_punct = _strip_non_preserved_punct(query_fold)
    if not query_punct:
        return None
    punct_hits = index["punct_map"].get(query_punct, ())
    if punct_hits:
        if len(punct_hits) != 1 or (not allow_prefix_ambiguity and _has_longer_prefix_match(query_punct, index["punct_map"])):
            return None
        query_alnum = _strip_all_punct(query_punct)
        if query_punct != query_fold and query_punct == query_alnum and len(index["alnum_map"].get(query_alnum, ())) > 1:
            return None
        return punct_hits[0] if punct_hits[0] in cat_set else None

    # Layer 3.5: 平假名→片假名（+0x60）唯一兜底，严格沿用 ♡/♥/() 防姐妹卡碰撞门禁
    query_kana = _hiragana_to_katakana(query_punct)
    kana_hits = index["kana_map"].get(query_kana, ())
    if kana_hits:
        if len(kana_hits) != 1 or (not allow_prefix_ambiguity and _has_longer_prefix_match(query_kana, index["kana_map"])):
            return None
        query_alnum_kana = _strip_all_punct(query_kana)
        if (
            query_punct != query_fold
            and query_kana == query_alnum_kana
            and len(index["alnum_kana_map"].get(query_alnum_kana, ())) > 1
        ):
            return None
        return kana_hits[0] if kana_hits[0] in cat_set else None

    # Layer 4: 全量卡表相似度 + margin>=0.08 模糊容错（仅未截断、达置信度且长度 >= 5）
    if clipped or len(query_punct) < OCR_FUZZY_MIN_LENGTH:
        return None
    if confidence is not None and (isinstance(confidence, bool) or not (float(confidence) >= OCR_FUZZY_MIN_CONFIDENCE)):
        return None

    best_sim = -1.0
    second_sim = 0.0
    best_key: Optional[str] = None
    best_norm = ""
    q_len = len(query_punct)
    for key, cand_norm in index["entries"]:
        c_len = len(cand_norm)
        # 任意候选上界 < 0.70 时既不可能达 0.80 也不可能将分差压到 0.08 以下
        if 2 * min(q_len, c_len) < 0.70 * (q_len + c_len):
            continue
        sim = SequenceMatcher(None, query_punct, cand_norm).ratio()
        if sim > best_sim:
            if best_sim >= 0.0:
                second_sim = best_sim
            best_sim = sim
            best_key = key
            best_norm = cand_norm
        elif sim > second_sim:
            second_sim = sim

    if best_key is None or best_key not in cat_set:
        return None
    same_len_1sub = len(query_punct) == len(best_norm) and sum(a != b for a, b in zip(query_punct, best_norm)) == 1
    passes_threshold = (
        (same_len_1sub and best_sim + _OCR_FLOAT_EPS >= OCR_FUZZY_1SUB_MIN_SIM)
        or best_sim + _OCR_FLOAT_EPS >= OCR_FUZZY_GENERAL_MIN_SIM
    )
    if not passes_threshold or (best_sim - second_sim) + _OCR_FLOAT_EPS < OCR_FUZZY_MIN_MARGIN:
        return None
    return best_key


def canonical_card_name(name_text: str) -> str:
    """清理 OCR 附带的费用/属性前后缀与末尾 +，返回可跨界面比对的基础卡名。"""
    name = _strip_ocr_invisible(name_text)
    name = re.sub(r"^[A-Za-z0-9]+(?=[^\x00-\x7f])", "", name)
    name = re.sub(r"(?:[A-Za-z])?[+-][A-Za-z0-9]+[+＋]?$", "", name)
    return name.rstrip("+＋")


def is_upgraded_card_name(name_text: str) -> bool:
    """判断原始卡名是否带强化标记 +/＋（剔除费用尾缀后检查）。"""
    name = _strip_ocr_invisible(name_text)
    name = re.sub(r"^[A-Za-z0-9]+(?=[^\x00-\x7f])", "", name)
    name = re.sub(r"(?:[A-Za-z])?[+-][A-Za-z0-9]+$", "", name)
    return name.endswith("+") or name.endswith("＋")


@lru_cache(maxsize=8)
def _load_metadata_cached(catalog_root_str: str) -> dict[str, dict]:
    root = Path(catalog_root_str)
    index: dict[str, dict] = {}
    target_path = root / "hif_target_card_catalog.json"
    try:
        target_cards = json.loads(target_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        target_cards = []
    if isinstance(target_cards, list):
        for card in target_cards:
            if not isinstance(card, dict) or not card.get("name"):
                continue
            base = canonical_card_name(str(card["name"]))
            if not base:
                continue
            index[base] = {
                "id": card.get("id"),
                "name": str(card["name"]),
                "base_name": base,
                "rarity": str(card.get("rarity", "") or ""),
                "plan": str(card.get("plan", "") or ""),
                "type": str(card.get("type", "") or ""),
                "sourceType": str(card.get("sourceType", "") or ""),
            }
    priority_path = root / "hif_priority_card_catalog.json"
    try:
        priority_cards = json.loads(priority_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        priority_cards = {}
    if isinstance(priority_cards, dict):
        for raw_name, entry in priority_cards.items():
            if not isinstance(entry, dict):
                continue
            base = canonical_card_name(str(raw_name))
            if not base:
                continue
            card_type = str(entry.get("type", "") or "")
            if base not in index:
                index[base] = {
                    "id": None,
                    "name": str(raw_name),
                    "base_name": base,
                    "rarity": "",
                    "plan": "free",
                    "type": card_type or ("trouble" if base == "眠気" else ""),
                    "sourceType": "trouble" if card_type == "trouble" or base == "眠気" else "",
                }
            elif card_type == "trouble":
                index[base]["type"] = "trouble"
    return index


def load_card_metadata(catalog_root=None) -> dict[str, dict]:
    """加载合并后的基础名卡库索引（自动缓存）。"""
    root = Path(catalog_root).resolve() if catalog_root is not None else (_EXT_DIR / "catalog").resolve()
    return dict(_load_metadata_cached(str(root)))


def _is_acquisition_negative_card(meta: Optional[dict], base: str) -> bool:
    """判定未列入优先名单的兜底拿卡候选是否携带塞牌库/双倍消耗/重负面/全资源清零副作用。"""
    card_ref = meta.get("id") if isinstance(meta, dict) and type(meta.get("id")) is int else base
    if not card_ref:
        return False
    try:
        from extensions.hif import card_semantics

        traits = card_semantics.resolve_effective_traits(card_ref, upgraded=True)
    except (ImportError, OSError, ValueError):
        return False
    if not traits:
        return False
    return bool(
        traits.get("adds_deck_cards")
        or traits.get("adds_trouble_cards")
        or traits.get("has_heavy_debuff")
        or traits.get("consumes_all_resource")
        or traits.get("consumes_all_genki")
    )


def rank_removal_candidate(
    name: str,
    *,
    profession: str = "",
    custom_card_names: Iterable[str] = (),
    priority_card_names: Iterable[str] = (),
    metadata: Optional[dict[str, dict]] = None,
    upgrade_preference: str = "prefer_unupgraded",
) -> tuple[int, str]:
    """返回 (移除优先分, 原因)；分数越高越优先删除/换出，负分表示受保护卡。"""
    base = canonical_card_name(name)
    upgraded = is_upgraded_card_name(name)
    prefer_upg = upgrade_preference == "prefer_upgraded"
    if not base:
        return (-250, "unknown_card_protected")
    meta_map = load_card_metadata() if metadata is None else metadata
    meta = meta_map.get(base)
    if meta is None:
        # 含「基本」字样的卡按基础牌处理，其余目录未收录的新卡/OCR 异常卡强制保守保护（高于普通优先级卡）。
        if "基本" in base:
            return (205 if (upgraded if prefer_upg else not upgraded) else 200, "basic_card")
        return (-250, "unknown_card_protected")

    if meta.get("type") == "trouble" or base == "眠気":
        return (300, "trouble_card")

    custom_set = {canonical_card_name(c) for c in custom_card_names if c}
    priority_set = {canonical_card_name(c) for c in priority_card_names if c}

    if meta.get("sourceType") == "pIdol":
        return (-300, "pidol_unique_protected")
    if base in custom_set:
        return (-200, "custom_target_protected")

    if meta.get("sourceType") == "default" or "基本" in base:
        return (205 if (upgraded if prefer_upg else not upgraded) else 200, "basic_card")

    if base in priority_set:
        return (-150, "priority_card_protected")

    rarity_score = REMOVE_RARITY_RANK.get(meta.get("rarity", ""), 15)
    prof_plan = PROFESSION_PLAN.get(profession, "")
    plan_bonus = 3 if prof_plan and meta.get("plan") not in ("", "free", prof_plan) else 0
    upgrade_bonus = 2 if (upgraded if prefer_upg else not upgraded) else 0
    return (100 + rarity_score + plan_bonus + upgrade_bonus, f"normal_{meta.get('rarity') or 'unknown'}")


def choose_removal_candidate(
    candidates: Iterable[str],
    *,
    profession: str = "",
    custom_card_names: Iterable[str] = (),
    priority_card_names: Iterable[str] = (),
    metadata: Optional[dict[str, dict]] = None,
    upgrade_preference: str = "prefer_unupgraded",
) -> dict:
    """从无名单命中的候选中选择最安全可删除/换出的一张卡。"""
    meta_map = load_card_metadata() if metadata is None else metadata
    best_index: Optional[int] = None
    best_score = None
    best_reason = "empty"
    for index, name in enumerate(candidates):
        score, reason = rank_removal_candidate(
            name,
            profession=profession,
            custom_card_names=custom_card_names,
            priority_card_names=priority_card_names,
            metadata=meta_map,
            upgrade_preference=upgrade_preference,
        )
        rank = (score, -index)
        if best_score is None or rank > best_score:
            best_score = rank
            best_index = index
            best_reason = reason
    if best_index is None:
        return {"index": None, "score": -999, "reason": "empty", "protected_fallback": True}
    score_val = best_score[0]
    return {
        "index": best_index,
        "score": score_val,
        "reason": best_reason,
        "protected_fallback": score_val < 0,
    }


def choose_acquisition_candidate(
    candidates: Iterable[str],
    *,
    profession: str = "",
    priority_card_names: Iterable[str] = (),
    recommended_index: Optional[int] = None,
    metadata: Optional[dict[str, dict]] = None,
) -> dict:
    """换入三选一/支给领卡未命中优先获取名单时的兜底选择：推荐位 > 出牌高优卡 > 避负面目录元数据 > 首张。"""
    names = list(candidates)
    if not names:
        return {"index": None, "reason": "empty"}
    if recommended_index is not None and 0 <= recommended_index < len(names):
        return {"index": recommended_index, "reason": "game_recommended"}

    meta_map = load_card_metadata() if metadata is None else metadata
    prof_plan = PROFESSION_PLAN.get(profession, "")
    prio_rank = {}
    for rank, pname in enumerate(priority_card_names):
        base = canonical_card_name(pname)
        if base and base not in prio_rank:
            prio_rank[base] = rank

    best_index = 0
    best_key = None
    best_reason = "first_slot"
    for index, raw_name in enumerate(names):
        base = canonical_card_name(raw_name)
        meta = meta_map.get(base) if base else None
        is_trouble = bool(meta and meta.get("type") == "trouble") or base == "眠気"
        is_basic = bool(meta and meta.get("sourceType") == "default") or ("基本" in base)
        in_prio = base in prio_rank
        is_negative = (not is_trouble and not in_prio and _is_acquisition_negative_card(meta, base))
        prio_score = (len(prio_rank) - prio_rank[base]) if in_prio else 0
        rarity_score = ACQUIRE_RARITY_RANK.get(meta.get("rarity", ""), 0) if meta else 0
        plan_score = 0
        if meta:
            plan_score = 2 if prof_plan and meta.get("plan") == prof_plan else (1 if meta.get("plan") == "free" else 0)
        upgraded_score = 1 if is_upgraded_card_name(raw_name) else 0
        known_score = 1 if meta is not None else 0
        sort_key = (
            int(not is_trouble),
            int(in_prio),
            prio_score,
            int(not is_negative),
            int(not is_basic),
            known_score,
            plan_score,
            upgraded_score,
            rarity_score,
            -index,
        )
        if best_key is None or sort_key > best_key:
            best_key = sort_key
            best_index = index
            if in_prio:
                best_reason = "priority_profile_card"
            elif meta is not None and not is_trouble and not is_basic:
                best_reason = f"catalog_{meta.get('rarity') or 'card'}"
            else:
                best_reason = "first_slot"
    return {"index": best_index, "reason": best_reason}


def choose_copy_candidate(
    candidates: Iterable[str],
    *,
    profession: str = "",
    priority_card_names: Iterable[str] = (),
    metadata: Optional[dict[str, dict]] = None,
) -> dict:
    """复制卡事件未命中优先获取名单时的兜底选择：高优出牌卡 > 高稀有度非基本卡 > 非基本卡 > 首张。"""
    names = list(candidates)
    if not names:
        return {"index": None, "reason": "empty"}
    meta_map = load_card_metadata() if metadata is None else metadata
    prof_plan = PROFESSION_PLAN.get(profession, "")
    prio_rank = {}
    for rank, pname in enumerate(priority_card_names):
        base = canonical_card_name(pname)
        if base and base not in prio_rank:
            prio_rank[base] = rank

    best_index = 0
    best_key = None
    best_reason = "first_slot"
    for index, raw_name in enumerate(names):
        base = canonical_card_name(raw_name)
        meta = meta_map.get(base) if base else None
        is_trouble = bool(meta and meta.get("type") == "trouble") or base == "眠気"
        is_basic = bool(meta and meta.get("sourceType") == "default") or ("基本" in base)
        in_prio = base in prio_rank and not is_trouble and not is_basic
        prio_score = (len(prio_rank) - prio_rank[base]) if in_prio else 0
        rarity_score = ACQUIRE_RARITY_RANK.get(meta.get("rarity", ""), 0) if meta else 0
        plan_score = 0
        if meta:
            plan_score = 2 if prof_plan and meta.get("plan") == prof_plan else (1 if meta.get("plan") == "free" else 0)
        upgraded_score = 1 if is_upgraded_card_name(raw_name) else 0
        sort_key = (
            int(not is_trouble),
            int(not is_basic),
            int(in_prio),
            prio_score,
            rarity_score,
            upgraded_score,
            plan_score,
            -index,
        )
        if best_key is None or sort_key > best_key:
            best_key = sort_key
            best_index = index
            if in_prio:
                best_reason = "priority_profile_card"
            elif not is_trouble and not is_basic:
                best_reason = f"non_basic_{meta.get('rarity') if meta else 'card'}"
            else:
                best_reason = "first_slot"
    return {"index": best_index, "reason": best_reason}


def load_card_metadata_by_id(catalog_root=None) -> dict[int, dict]:
    """按整数 card_id 加载 489 张卡元数据索引（Schema v2 主键访问，零 maa 依赖）。"""
    from extensions.hif import strategy_v2

    return dict(strategy_v2.load_catalog(catalog_root).card_id_to_meta)


def resolve_card_names_from_ids(card_ids: Iterable[int], *, catalog=None) -> list[str]:
    """将 Schema v2 整数 card_id 列表解析为目录正式卡名列表。"""
    from extensions.hif import strategy_v2

    cat = catalog if catalog is not None else strategy_v2.load_catalog()
    return [name for cid in card_ids if (name := cat.card_name(cid))]


def choose_removal_candidate_v2(
    candidates: Iterable[str],
    *,
    profession: str = "",
    custom_card_ids: Iterable[int] = (),
    priority_card_ids: Iterable[int] = (),
    catalog=None,
    metadata: Optional[dict[str, dict]] = None,
    upgrade_preference: str = "prefer_unupgraded",
) -> dict:
    """Schema v2 删卡/换出兜底：直接接受整数 custom_card_ids 与 priority_card_ids。"""
    return choose_removal_candidate(
        candidates,
        profession=profession,
        custom_card_names=resolve_card_names_from_ids(custom_card_ids, catalog=catalog),
        priority_card_names=resolve_card_names_from_ids(priority_card_ids, catalog=catalog),
        metadata=metadata,
        upgrade_preference=upgrade_preference,
    )


def choose_acquisition_candidate_v2(
    candidates: Iterable[str],
    *,
    profession: str = "",
    priority_card_ids: Iterable[int] = (),
    recommended_index: Optional[int] = None,
    catalog=None,
    metadata: Optional[dict[str, dict]] = None,
) -> dict:
    """Schema v2 换入/支给兜底：直接接受整数 priority_card_ids。"""
    return choose_acquisition_candidate(
        candidates,
        profession=profession,
        priority_card_names=resolve_card_names_from_ids(priority_card_ids, catalog=catalog),
        recommended_index=recommended_index,
        metadata=metadata,
    )


def choose_copy_candidate_v2(
    candidates: Iterable[str],
    *,
    profession: str = "",
    priority_card_ids: Iterable[int] = (),
    catalog=None,
    metadata: Optional[dict[str, dict]] = None,
) -> dict:
    """Schema v2 复制卡兜底：直接接受整数 priority_card_ids。"""
    return choose_copy_candidate(
        candidates,
        profession=profession,
        priority_card_names=resolve_card_names_from_ids(priority_card_ids, catalog=catalog),
        metadata=metadata,
    )


def _resolve_card_metadata(catalog=None, metadata: Optional[dict[str, dict]] = None) -> dict[str, dict]:
    """将 catalog（None / 路径 / StrategyCatalog / 列表 / 字典）或 metadata 统一解析为基础卡名索引。"""
    if metadata is not None:
        return metadata
    if catalog is None:
        return load_card_metadata()
    if isinstance(catalog, (str, Path)):
        return load_card_metadata(catalog)
    card_id_to_meta = getattr(catalog, "card_id_to_meta", None)
    if isinstance(card_id_to_meta, dict):
        resolved: dict[str, dict] = {}
        for entry in card_id_to_meta.values():
            if not isinstance(entry, dict):
                continue
            base = canonical_card_name(str(entry.get("base_name") or entry.get("name") or ""))
            if base:
                resolved[base] = entry
        return resolved
    if isinstance(catalog, dict):
        resolved = {}
        for key, entry in catalog.items():
            if not isinstance(entry, dict):
                continue
            base = canonical_card_name(str(entry.get("base_name") or entry.get("name") or key or ""))
            if base:
                resolved[base] = entry
        return resolved
    if isinstance(catalog, (list, tuple)):
        resolved = {}
        for card in catalog:
            if not isinstance(card, dict) or not card.get("name"):
                continue
            base = canonical_card_name(str(card["name"]))
            if not base:
                continue
            resolved[base] = {
                "id": card.get("id"),
                "name": str(card["name"]),
                "base_name": base,
                "rarity": str(card.get("rarity", "") or ""),
                "plan": str(card.get("plan", "") or ""),
                "type": str(card.get("type", "") or ""),
                "sourceType": str(card.get("sourceType", "") or ""),
            }
        return resolved
    return load_card_metadata()


def _is_trouble_card(base: str, meta: Optional[dict]) -> bool:
    return (
        bool(meta and (meta.get("type") == "trouble" or meta.get("sourceType") == "trouble"))
        or base == "眠気"
        or "眠気" in base
        or "トラブル" in base
    )


def _build_name_rank_map(names: Iterable[str]) -> dict[str, int]:
    ranks: dict[str, int] = {}
    for rank, raw in enumerate(names or ()):
        base = canonical_card_name(str(raw or ""))
        if base and base not in ranks:
            ranks[base] = rank
    return ranks


def choose_strengthen_candidate(
    candidates: Iterable[object],
    *,
    preferred_card_names: Iterable[str] = (),
    hold_card_names: Iterable[str] = (),
    custom_card_names: Iterable[str] = (),
    priority_card_names: Iterable[str] = (),
    profession: str = "",
    catalog=None,
    metadata: Optional[dict[str, dict]] = None,
) -> Optional[dict]:
    """择优选择未强化技能卡（跳过末尾 +/＋ 已强化卡及不可强化的 眠気/トラブル 卡）。

    优先级：高优出牌卡 > 目标优先获取卡 > 保留卡 > 待定制卡 > 高稀有度（LR/SSR/SR/R）> 非基本卡 > 基本卡。
    无合法候选时返回 None。
    """
    meta_map = _resolve_card_metadata(catalog=catalog, metadata=metadata)
    prof_plan = PROFESSION_PLAN.get(profession, "")
    prio_rank = _build_name_rank_map(priority_card_names)
    pref_rank = _build_name_rank_map(preferred_card_names)
    hold_rank = _build_name_rank_map(hold_card_names)
    custom_rank = _build_name_rank_map(custom_card_names)

    best_key = None
    best_result: Optional[dict] = None
    for order_idx, item in enumerate(candidates or ()):
        if isinstance(item, dict):
            if (
                item.get("upgraded") is True
                or item.get("disabled") is True
                or item.get("type") == "trouble"
                or item.get("sourceType") == "trouble"
            ):
                continue
            raw_name = str(item.get("name") or "")
            raw_index = item.get("index")
            cand_index = order_idx if raw_index is None else raw_index
            customized = bool(item.get("customized", False))
            extra = {k: v for k, v in item.items() if k not in ("index", "name", "base_name", "score", "reason")}
        elif isinstance(item, str):
            raw_name = item
            cand_index = order_idx
            customized = False
            extra = {}
        else:
            continue

        raw_compact = _strip_ocr_invisible(raw_name)
        if not raw_compact or raw_compact.endswith(("+", "＋")) or is_upgraded_card_name(raw_name):
            continue
        base = canonical_card_name(raw_name)
        if not base:
            continue

        meta = meta_map.get(base)
        if _is_trouble_card(base, meta):
            continue

        is_basic = bool(meta and meta.get("sourceType") == "default") or ("基本" in base)
        is_pidol = bool(meta and meta.get("sourceType") == "pIdol")
        rarity = str(meta.get("rarity", "") or "").upper() if meta else ""
        rarity_rank = ACQUIRE_RARITY_RANK.get(rarity, 0)
        plan_score = 0
        if meta:
            plan_score = 2 if prof_plan and meta.get("plan") == prof_plan else (1 if meta.get("plan") == "free" else 0)

        in_prio = base in prio_rank
        in_pref = base in pref_rank
        in_hold = base in hold_rank
        in_custom = base in custom_rank
        if in_prio:
            strategy_tier, role_order, reason, base_score = 4, len(prio_rank) - prio_rank[base], "priority_card", 520
        elif in_pref:
            strategy_tier, role_order, reason, base_score = 3, len(pref_rank) - pref_rank[base], "preferred_card", 480
        elif in_hold:
            strategy_tier, role_order, reason, base_score = 2, len(hold_rank) - hold_rank[base], "hold_card", 440
        elif in_custom:
            strategy_tier, role_order, reason, base_score = 1, len(custom_rank) - custom_rank[base], "custom_card", 400
        elif not is_basic:
            strategy_tier, role_order = 0, 0
            if meta is not None:
                reason = f"catalog_{rarity or 'card'}"
                base_score = 100 + rarity_rank * 20
            else:
                reason = "non_basic_card"
                base_score = 90
        else:
            strategy_tier, role_order, reason, base_score = 0, 0, "basic_card", 20

        extra_roles = int(in_prio) + int(in_pref) + int(in_hold) + int(in_custom)
        numeric_score = (
            base_score
            + min(role_order, 30)
            + (rarity_rank * 2 if strategy_tier else 0)
            + int(is_pidol) * 5
            + plan_score * 2
            + int(customized)
        )
        sort_key = (
            int(strategy_tier > 0),
            strategy_tier,
            role_order,
            int(not is_basic),
            rarity_rank,
            int(is_pidol),
            extra_roles,
            plan_score,
            int(customized),
            -order_idx,
        )
        if best_key is None or sort_key > best_key:
            best_key = sort_key
            result = dict(extra)
            result.update({
                "index": cand_index,
                "name": raw_name,
                "base_name": base,
                "score": numeric_score,
                "reason": reason,
            })
            best_result = result
    return best_result
