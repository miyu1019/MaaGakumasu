"""HIF 中间事件动作：非差し入れ通用领卡、事件强化、通用事件选项、支援效果 OK 与防戻す安全确认。"""
from __future__ import annotations

import os
import re
import json
import time
import unicodedata
from dataclasses import dataclass
from itertools import product
from typing import Optional

import numpy as np

# cv2 可选，缺失时视觉灰态/滚动测距降级，不阻塞 Agent 启动。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from extensions.hif import card_fallback

from . import common, deck
from .common import _hif_date_interrupt

SCORE_NODE = "ProduceHIF__ProduceRecognitionScore"
PROFESSION_NODE = "ProduceHIF__ProduceHIFProfessionFlag"
PROFESSION_BY_MAX_HIT = {
    1: "好调",
    2: "集中",
    3: "好印象",
    4: "元気",
    5: "全力",
    6: "強気",
}
DEFAULT_PROFESSION = "集中"

REVERT_ROI = [40, 1040, 340, 180]
REVERT_EXPECTED = r"戻す|もどす"
RECOMMEND_BADGE_ROI = [60, 947, 600, 92]
RECOMMEND_BADGE_TEMPLATE = "hif/produce/recommend.png"
RECOMMEND_BADGE_THRESHOLD = 0.7
RECOMMEND_BADGE_EXPECTED = "おすすめ"
RECOMMEND_SLOT_MAX_X_DIST = 95

_STAMINA_FULL_NODE = "ProduceHIF__ProduceHIFStaminaFullPopup"
_STAMINA_FULL_TEXT_ROI = [35, 980, 645, 125]
_STAMINA_FULL_TEXT_EXPECTED = r"体力.{0,5}最大"
_STAMINA_FULL_BTN_ROI = [350, 1100, 330, 110]
_STAMINA_FULL_BTN_TEMPLATE = "produce/choose.png"
_STAMINA_FULL_BTN_EXPECTED = r"選択する|OK|決定"


def _load_profession(context: Context) -> str:
    """读取当前角色职业；缺失或异常时回退默认集中职业。"""
    getter = getattr(context, "get_node_data", None)
    if not callable(getter):
        return DEFAULT_PROFESSION
    try:
        node = getter(PROFESSION_NODE)
        if isinstance(node, dict) and node.get("max_hit") is not None:
            prof = PROFESSION_BY_MAX_HIT.get(int(node["max_hit"]))
            if prof:
                return prof
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug(f"HIF中间事件: 读取职业异常详情 {exc!r}")
        logger.warning(f"HIF中间事件: 读取职业异常（{exc}），将使用默认职业{DEFAULT_PROFESSION}")
    return DEFAULT_PROFESSION


def _load_strategy_card_lists(context: Context) -> dict:
    """安全读取当前职业策略中的各类卡牌名单（优先 Schema v2，未启用时兼容 v1）。"""
    profession = _load_profession(context)
    view = common._safe_profession_view(
        profession,
        legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
        default_legacy_name="cards_priority.json",
    )
    if view is not None:
        battle = view.get("battle") or {}
        acq = view.get("acquisition") or {}
        return {
            "profession": profession,
            "preferred_card_names": [n for n in acq.get("preferred_card_names", []) if isinstance(n, str) and n],
            "priority_card_names": [n for n in battle.get("priority_card_names", []) if isinstance(n, str) and n],
            "hold_card_names": [n for n in battle.get("hold_priority_names", []) if isinstance(n, str) and n],
            "custom_card_names": [n for n in acq.get("custom_card_names", []) if isinstance(n, str) and n],
        }

    preferred_names: list[str] = []
    priority_names: list[str] = []
    hold_names: list[str] = []
    custom_names: list[str] = []
    try:
        cfg = common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
        if isinstance(cfg, dict):
            pref_raw = (cfg.get("preferred_acquisition_profiles") or {}).get(profession, [])
            if isinstance(pref_raw, list):
                for item in pref_raw:
                    name = item.get("name") if isinstance(item, dict) else item
                    if isinstance(name, str) and name:
                        preferred_names.append(name)
            prio_raw = (cfg.get("priority_profiles") or {}).get(profession, [])
            if isinstance(prio_raw, list):
                for item in prio_raw:
                    name = item.get("key") if isinstance(item, dict) else item
                    if isinstance(name, str) and name:
                        priority_names.append(name)
            hold_rule = (cfg.get("hold_priority_profiles") or {}).get(profession, {})
            hold_raw = hold_rule.get("cards", []) if isinstance(hold_rule, dict) else []
            if isinstance(hold_raw, list):
                for item in hold_raw:
                    if isinstance(item, str) and item:
                        hold_names.append(item)
    except (OSError, ValueError, TypeError):
        pass

    selection_path = os.path.join(common.BASE_DIR, "config", "hif", "hif_custom_card_selection.json")
    try:
        if os.path.exists(selection_path):
            with open(selection_path, encoding="utf-8") as file:
                custom_cfg = json.load(file)
            cards = (custom_cfg.get("profiles") or {}).get(profession, {}) if isinstance(custom_cfg, dict) else {}
            if isinstance(cards, dict) and cards:
                id_to_name: dict[str, str] = {}
                try:
                    with open(common.hif_catalog_root() / "hif_customization_catalog.json", encoding="utf-8") as cfile:
                        for entry in json.load(cfile).get("cards", []):
                            if isinstance(entry, dict) and entry.get("id") is not None and entry.get("name"):
                                id_to_name[str(entry["id"])] = str(entry["name"])
                except (OSError, ValueError, TypeError):
                    pass
                for card_key, entry in cards.items():
                    if not isinstance(card_key, str) or not card_key:
                        continue
                    if isinstance(entry, dict):
                        if entry.get("enabled") is False:
                            continue
                        if not any(isinstance(v, int) and v > 0 for v in entry.values()):
                            continue
                    custom_names.append(id_to_name.get(card_key, card_key))
    except (OSError, ValueError, TypeError):
        pass

    return {
        "profession": profession,
        "preferred_card_names": preferred_names,
        "priority_card_names": priority_names,
        "hold_card_names": hold_names,
        "custom_card_names": custom_names,
    }


def _norm_frame(image):
    """安全归一化至 720×1280 图像；测试桩或无效帧返回 None。"""
    if image is None:
        return None
    shape = getattr(image, "shape", None)
    if not isinstance(shape, tuple) or len(shape) != 3 or shape[2] != 3:
        return None
    if shape[0] == 1280 and shape[1] == 720:
        return image
    return common.normalized_image(image)


def _extract_reco_results(reco) -> list:
    if not reco or not getattr(reco, "hit", False):
        return []
    filtered = getattr(reco, "filtered_results", None)
    if filtered:
        return list(filtered)
    best = getattr(reco, "best_result", None)
    if best is not None and getattr(best, "box", None) is not None:
        return [best]
    if getattr(reco, "box", None) is not None:
        return [reco]
    return []


def _run_ocr_results(
    context: Context,
    image,
    roi: list[int],
    expected: str = r"[^\n]+",
    *,
    log_label: str = "HIF中间事件",
) -> list:
    if common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
        return []
    try:
        reco = context.run_recognition(
            SCORE_NODE,
            image,
            pipeline_override={
                SCORE_NODE: {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": expected,
                }
            },
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug(f"{log_label}: OCR异常 roi={roi} exc={exc!r}")
        logger.warning(f"{log_label}: 文字识别异常: {exc}")
        return []
    return _extract_reco_results(reco)


def _run_ocr_text(
    context: Context,
    image,
    roi: list[int],
    expected: str = r"[^\n]+",
    *,
    log_label: str = "HIF中间事件",
) -> str:
    results = _run_ocr_results(context, image, roi, expected, log_label=log_label)
    return "".join(getattr(item, "text", "") or "" for item in results)


def _run_template_results(
    context: Context,
    image,
    template,
    roi: list[int],
    *,
    threshold: float = 0.7,
    green_mask: bool = False,
    log_label: str = "HIF中间事件",
) -> list:
    if common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
        return []
    cfg = {
        "recognition": "TemplateMatch",
        "template": template,
        "roi": list(roi),
        "threshold": threshold,
    }
    if green_mask:
        cfg["green_mask"] = True
    try:
        reco = context.run_recognition(
            SCORE_NODE,
            image,
            pipeline_override={SCORE_NODE: cfg},
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug(f"{log_label}: 模板匹配异常 tpl={template} roi={roi} exc={exc!r}")
        logger.warning(f"{log_label}: 画面识别异常: {exc}")
        return []
    return _extract_reco_results(reco)


def _box_tuple(box) -> Optional[tuple[int, int, int, int]]:
    return common.coerce_box4(box, require_positive=True)


def _box_center(box) -> tuple[int, int]:
    parsed = _box_tuple(box)
    if parsed is None:
        parsed = common.coerce_box4(box, require_positive=False)
    if parsed is None:
        raise ValueError(f"invalid box for _box_center: {box!r}")
    return parsed[0] + parsed[2] // 2, parsed[1] + parsed[3] // 2


def _boxes_overlap(box_a, box_b, *, margin: int = 0) -> bool:
    a = _box_tuple(box_a)
    b = _box_tuple(box_b)
    if a is None or b is None:
        return False
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (
        ax + aw + margin <= bx
        or bx + bw + margin <= ax
        or ay + ah + margin <= by
        or by + bh + margin <= ay
    )


def _point_in_box(pos: tuple[int, int], box, *, margin: int = 0) -> bool:
    b = _box_tuple(box)
    if b is None:
        return False
    px, py = int(pos[0]), int(pos[1])
    bx, by, bw, bh = b
    return (bx - margin) <= px <= (bx + bw + margin) and (by - margin) <= py <= (by + bh + margin)


def _find_revert_boxes(
    context: Context,
    image,
    *,
    roi: list[int] = REVERT_ROI,
    log_label: str = "HIF中间事件",
) -> list[tuple[int, int, int, int]]:
    """定位「戻す」撤销按钮边界框，供所有确认/取消路径作为硬禁区排除。"""
    results = _run_ocr_results(context, image, roi, REVERT_EXPECTED, log_label=log_label)
    boxes = []
    for item in results:
        b = _box_tuple(getattr(item, "box", None))
        if b is not None:
            boxes.append(b)
    return boxes


def _overlaps_any_revert(box, revert_boxes: list[tuple[int, int, int, int]], *, margin: int = 12) -> bool:
    if not revert_boxes:
        return False
    b = _box_tuple(box)
    if b is None:
        return True
    cx, cy = _box_center(b)
    for rbox in revert_boxes:
        if _boxes_overlap(b, rbox, margin=margin) or _point_in_box((cx, cy), rbox, margin=margin + 8):
            return True
    return False


def _is_outside_revert_zone(box, revert_boxes: list[tuple[int, int, int, int]]) -> bool:
    """确认按钮是否严格位于「戻す」禁区之外（左半屏戻す按钮本体覆盖至 x≈340，正向钮须在右侧安全区）。"""
    b = _box_tuple(box)
    if b is None:
        return False
    if _overlaps_any_revert(b, revert_boxes, margin=12):
        return False
    cx, cy = _box_center(b)
    for rx, ry, rw, rh in revert_boxes:
        rcx = rx + rw / 2.0
        rcy = ry + rh // 2
        if abs(cy - rcy) < 60:
            min_safe_x = max(360, rx + rw + 60) if rcx < 360 else (rx + rw + 20)
            if cx <= min_safe_x:
                return False
    return True


def _nearest_slot_index_for_box(box, slots: list[tuple[int, int]]) -> Optional[int]:
    b = _box_tuple(box)
    if not slots or b is None:
        return None
    cx = b[0] + b[2] / 2.0
    nearest_index, nearest_dist = min(
        ((idx, abs(slot[0] - cx)) for idx, slot in enumerate(slots)),
        key=lambda item: item[1],
    )
    return nearest_index if nearest_dist <= RECOMMEND_SLOT_MAX_X_DIST else None


def _detect_recommended_slot(
    context: Context,
    slots: list[tuple[int, int]],
    *,
    image=None,
    log_label: str = "HIF通用领卡",
) -> Optional[int]:
    """定位候选卡下方「おすすめ」推荐徽标（先模板后 OCR），并映射到最近卡槽。"""
    if not slots or common._hif_stopping(context):
        return None
    if image is None:
        try:
            image = common._hif_nonbattle_screencap(context)
        except Exception:  # pylint: disable=broad-except
            return None
    if common._hif_stopping(context):
        return None
    tpl_results = _run_template_results(
        context,
        image,
        RECOMMEND_BADGE_TEMPLATE,
        RECOMMEND_BADGE_ROI,
        threshold=RECOMMEND_BADGE_THRESHOLD,
        log_label=log_label,
    )
    if tpl_results:
        best = max(tpl_results, key=lambda item: getattr(item, "score", 0.0) or 0.0)
        idx = _nearest_slot_index_for_box(getattr(best, "box", None), slots)
        if idx is not None:
            return idx
    ocr_results = _run_ocr_results(
        context,
        image,
        RECOMMEND_BADGE_ROI,
        RECOMMEND_BADGE_EXPECTED,
        log_label=log_label,
    )
    if ocr_results:
        return _nearest_slot_index_for_box(getattr(ocr_results[0], "box", None), slots)
    return None


def _ui_vision():
    from extensions.hif import ui_vision

    return ui_vision


def _is_flat_transition(image) -> bool:
    """判断真实图像是否为黑/白/彩色/带噪淡入淡出过渡帧；非数组桩帧与精确常量中灰单测桩返回 False。"""
    return common._is_live_flat_transition_frame(image)


def _is_card_cell_dimmed(image, pos: tuple[int, int]) -> bool:
    """判定卡格是否明显压暗（委托 common.deck_card_disabled 720p 统一判定，防暗插画误判）。"""
    frame = _norm_frame(image)
    if frame is None:
        return False
    x, y = int(pos[0]), int(pos[1])
    return common.deck_card_disabled(frame, [x - 56, y - 56, 112, 112])


def _is_button_active(image, box) -> Optional[bool]:
    """校验主按钮是否处于亮橙可点击态（委托 ui_vision 720p 内缩判定）；非图像或均匀灰桩帧返回 None。"""
    b = _box_tuple(box)
    if b is None or image is None or not hasattr(image, "dtype") or getattr(image, "ndim", None) != 3:
        return None
    uv = _ui_vision()
    frame = uv.normalize_720p(image)
    if frame is None:
        return False
    # 均匀纯灰单测桩帧（排除全黑/全白过渡帧与彩色平帧）返回 None，兼容纯色单测桩。
    if uv.is_flat_transition_frame(frame, max_span=0) and int(frame.min()) == int(frame.max()):
        val = int(frame.flat[0])
        return None if 10 < val < 245 else False
    return uv.is_bright_orange_button_enabled(frame, b, inset=True)


def _extract_first_line_card_name(results, *, y_min: int = 0, y_max: int = 1280, strip_plus: bool = False) -> str:
    """从详情标题区 OCR 结果中提取首行卡名，过滤孤立费用/符号块；strip_plus=False 时保留同顶行右侧拆出的 +/＋。"""
    candidates = []
    plus_tokens = []
    for item in results:
        text = (getattr(item, "text", "") or "").strip()
        if not text:
            continue
        b = _box_tuple(getattr(item, "box", None))
        if b is not None and (b[1] < y_min or b[1] > y_max):
            continue
        if re.fullmatch(r"[+＋]+", text):
            if not strip_plus:
                plus_tokens.append((b[1] if b is not None else y_min, b[0] if b is not None else 9999, text))
            continue
        if re.fullmatch(r"[A-Za-z0-9+＋\-/]+", text):
            continue
        candidates.append((b[1] if b is not None else y_min, b[0] if b is not None else 0, text))
    if not candidates:
        joined = "".join((getattr(item, "text", "") or "") for item in results).strip()
        if not joined:
            return ""
        return card_fallback.canonical_card_name(joined) if strip_plus else "".join(joined.split())
    top_y = min(entry[0] for entry in candidates)
    line = sorted((entry for entry in candidates if abs(entry[0] - top_y) <= 16), key=lambda entry: entry[1])
    joined = "".join(entry[2] for entry in line)
    if not strip_plus and plus_tokens and not joined.endswith(("+", "＋")):
        min_x = line[0][1]
        trailing_plus = [tok for tok in plus_tokens if abs(tok[0] - top_y) <= 18 and tok[1] >= min_x]
        if trailing_plus:
            joined += "+"
    return card_fallback.canonical_card_name(joined) if strip_plus else "".join(joined.split())


def _card_names_match(left: str, right: str) -> bool:
    a = card_fallback.canonical_card_name(left)
    b = card_fallback.canonical_card_name(right)
    return bool(a and b and a == b)


def _compact_ocr(value: str) -> str:
    """NFKC 归一并去除空白、控制字符与变体选择符。"""
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value or ""))
        if not ch.isspace()
        and unicodedata.category(ch) != "Cf"
        and not (0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF)
    )


def _np_ready(image) -> Optional[object]:
    """校验真实 numpy 像素能力与 720×1280 帧；测试桩 numpy 下安全返回 None。"""
    if not all(hasattr(np, attr) for attr in ("int16", "int8", "diff", "r_", "flatnonzero", "ogrid", "count_nonzero")):
        return None
    return _norm_frame(image)


def _detect_orange_option_bands(image) -> list[tuple[int, int, int, int]]:
    """在 720×1280 选项区定位整行橙色已选条（委托 ui_vision，兼容 0.80x 压暗与长白字）。"""
    frame = _np_ready(image)
    if frame is None:
        return []
    return _ui_vision().detect_orange_option_bands(frame)


def _is_row_orange_selected(image, box) -> bool:
    """判断单个选项行是否处于整行橙色已选预览态（委托 ui_vision）。"""
    frame = _np_ready(image)
    b = _box_tuple(box)
    if frame is None or b is None:
        return False
    return _ui_vision().is_row_orange_selected(frame, b)


def _has_upper_option_slot(image) -> bool:
    """检测 3 选项布局顶部行槽位是否存在（委托 ui_vision，抗压暗且排斥局部白衣误判）。"""
    frame = _np_ready(image)
    if frame is None:
        return False
    return _ui_vision().has_upper_option_slot(frame)


def _selected_card_box_matches(image, box) -> bool:
    """校验候选卡外缘四角是否均出现橙色选中框（委托 ui_vision，抗 0.80x 轻暗与渗色）。"""
    frame = _np_ready(image)
    b = _box_tuple(box)
    if frame is None or b is None:
        return False
    return _ui_vision().is_card_orange_selected(frame, b)


def _reward_card_row(candidates: list[dict]) -> list[dict]:
    """动态识别 3 卡 (220,360,500) 或 4 卡 (150,290,430,570) 领卡行并裁去顶部事件角标。"""
    valid = []
    for candidate in candidates:
        b = _box_tuple(candidate.get("box"))
        if b is None:
            continue
        x, y, w, h = b
        if not (700 <= y <= 1000 and 100 <= w <= 145 and 100 <= h <= 165 and 0.75 <= w / h <= 1.15):
            continue
        valid.append({**candidate, "box": [x, y, w, h]})
    rows = []
    for centers in ((150, 290, 430, 570), (220, 360, 500)):
        slots = [
            [c for c in valid if abs(c["box"][0] + c["box"][2] / 2.0 - center) <= 18]
            for center in centers
        ]
        if not all(slots):
            continue
        for row in product(*slots):
            bottoms = [c["box"][1] + c["box"][3] for c in row]
            widths = [c["box"][2] for c in row]
            if max(bottoms) - min(bottoms) > 12 or max(widths) - min(widths) > 12:
                continue
            rows.append(row)
    if not rows:
        return []
    best = max(rows, key=lambda row: (len(row), sum(float(c.get("detector_score", 0.0) or 0.0) for c in row)))
    trimmed = []
    for candidate in best:
        x, y, w, h = candidate["box"]
        trimmed.append({**candidate, "box": [x, y + h - w, w, w]})
    return trimmed


YOLO_MIN_DETECTION_SCORE = 0.35


def _extract_useless_boxes(results, *, min_score: float = YOLO_MIN_DETECTION_SCORE) -> list[tuple[int, int, int, int]]:
    """提取 YOLO 标记为 useless 的不可强化卡框（带置信下限过滤）；同格重叠 suggestions 绝不覆盖 useless。"""
    boxes: list[tuple[int, int, int, int]] = []
    for item in results or ():
        if getattr(item, "label", None) != "useless":
            continue
        score = getattr(item, "score", None)
        if score is not None and float(score) < min_score:
            continue
        b = _box_tuple(getattr(item, "box", None))
        if b is None:
            continue
        _x, _y, w, h = b
        if 100 <= w <= 145 and 100 <= h <= 170:
            boxes.append(b)
    return boxes


def _is_pos_marked_useless(pos: tuple[int, int], useless_boxes: list[tuple[int, int, int, int]]) -> bool:
    """判断卡格中心是否命中任意 YOLO useless 框。"""
    if not useless_boxes:
        return False
    px, py = int(pos[0]), int(pos[1])
    for box in useless_boxes:
        cx, cy = _box_center(box)
        if _point_in_box((px, py), box, margin=4) or (abs(cx - px) <= 36 and abs(cy - py) <= 40):
            return True
    return False


@dataclass(frozen=True)
class OutingOffer:
    """外出预览结构化收益项（对齐 EX outing.py 收益分级与低体力回血权重）。"""

    index: int
    cost: int
    trouble: bool
    heal: int
    rewards: tuple[str, ...]
    sleepy: bool = False
    preview_text: str = ""

    def rank(self, low_health: bool) -> tuple:
        benefits = tuple(
            name in self.rewards
            for name in ("强化已有卡", "删基本卡", "获得已强化卡", "获得技能卡", "获得饮料", "概率强化")
        )
        return (
            not self.trouble,
            self.heal if low_health else 0,
            benefits,
            self.heal,
            -self.cost,
            -self.index,
        )

    def summary(self) -> str:
        parts = [f"消耗{self.cost}P" if self.cost else "不扣P"]
        if self.heal:
            parts.append(f"回复{self.heal}体力")
        parts.extend(self.rewards)
        if self.trouble:
            parts.append("追加烦恼卡")
        return "，".join(parts)


def _parse_outing_cost(text: str) -> int:
    compact = _compact_ocr(text)
    match = re.search(r"[-−ー](\d{1,4})(?!\d)", compact)
    if match:
        return int(match.group(1))
    match = re.search(r"(\d{1,4})[Pp]消費", compact)
    return int(match.group(1)) if match else 0


def _parse_outing_offer(
    index: int,
    badge: str,
    text: str,
    delta: int,
    health: Optional[tuple[int, int]],
    *,
    row_negative: bool = False,
) -> Optional[OutingOffer]:
    """解析外出预览效果面板 + HUD 增量，返回结构化 OutingOffer（不可负担或无有效收益返回 None）。"""
    compact_text = _compact_ocr(text)
    compact_badge = _compact_ocr(badge)
    combined = compact_text + compact_badge
    if re.search(r"足りません|不足|不够|不夠", combined):
        return None

    pct_recovery = re.search(r"最大[体體]力[の的]?(\d{1,3})%.*?(?:回復|恢复|回复)", compact_text)
    flat_recovery = re.search(r"[体體]力[を+＋]?(\d{1,3})(?:回復|恢复|回复)?", compact_text)
    generic_recovery = re.search(r"[体體]力(?:を)?(?:回復|恢复|回复)", compact_text)
    has_recovery = bool(pct_recovery or flat_recovery or generic_recovery)

    heal = int(delta or 0)
    if not heal:
        if pct_recovery and health:
            heal = round(health[1] * int(pct_recovery.group(1)) / 100)
        elif flat_recovery:
            heal = int(flat_recovery.group(1))
    if health:
        heal = max(0, min(heal, max(0, health[1] - health[0])))

    rewards: list[str] = []
    if re.search(
        r"カードを(?:[^。、,，削除獲得]{0,12})強化(?!済)|(?<!済)スキルカード強化(?!済)"
        r"|强化(?:一张|技能卡|所选)|強化(?:一張|技能卡|所選)|技能卡.*?进行强化",
        compact_text,
    ):
        rewards.append("概率强化" if re.search(r"確率|概率|機率", compact_text) else "强化已有卡")
    if re.search(r"基本.*?(?:削除|除去)|(?:删除|刪除|移除).*?(?:基本|基础|基礎)", compact_text):
        rewards.append("删基本卡")
    if re.search(r"強化済|强化过|已强化|已強化|强化后的", compact_text):
        rewards.append("获得已强化卡")
    if re.search(
        r"(?<!強化済みの)(?<!強化済み)スキルカードを(?:選択して)?獲得|(?:获得|獲得)(?:一张|一張)?技能卡",
        compact_text,
    ):
        rewards.append("获得技能卡")
    if re.search(r"カードにチェンジ|替换技能卡|替換技能卡", compact_text):
        rewards.append("替换技能卡")
    if re.search(r"ドリンク|饮料|飲料", compact_text):
        rewards.append("获得饮料")

    if not (has_recovery or heal > 0 or rewards):
        return None
    sleepy = bool(re.search(r"眠気|睡意|困意", combined))
    trouble = bool(
        row_negative
        or sleepy
        or any(word in combined for word in ("トラブル", "麻烦", "麻煩", "负面牌", "負面牌"))
    )
    return OutingOffer(
        index=index,
        cost=_parse_outing_cost(compact_badge),
        trouble=trouble,
        heal=heal,
        rewards=tuple(rewards),
        sleepy=sleepy,
        preview_text=compact_text,
    )


@AgentServer.custom_action("ProduceHIFCardGetAuto")
@_hif_date_interrupt
class ProduceHIFCardGetAuto(CustomAction):
    """非差し入れ通用 3/4 选 1 领卡页：动态识别卡行、校验橙框与详情自愈，复核后点击受け取る。"""

    LOG_LABEL = "HIF通用领卡"
    CARD_SLOTS = [(220, 885), (360, 885), (500, 885)]
    CARD_SLOTS_3 = [(220, 885), (360, 885), (500, 885)]
    CARD_SLOTS_4 = [(150, 885), (290, 885), (430, 885), (570, 885)]
    YOLO_NODE = "ProduceHIF__ProduceRecognitionCards"
    CARD_NAME_ROI = [120, 490, 440, 50]
    CARD_DETAIL_TITLE_ROI = [0, 90, 560, 120]
    CARD_DETAIL_TITLE_EXPECTED = r"スキルカード詳細|技能卡.{0,4}[详詳][情細]"
    CARD_DETAIL_CLOSE_ROI = [150, 1110, 420, 130]
    CARD_DETAIL_CLOSE_EXPECTED = r"閉じる|关闭|關閉"
    CARD_DETAIL_CLOSE_FALLBACK = (294, 1188)
    CARD_DETAIL_MAX_CLOSE_ATTEMPTS = 3
    SELECTION_VERIFY_RETRIES = 2
    PROMPT_ROI = [60, 480, 600, 260]
    PROMPT_EXPECTED = r"受け取る.+を選"
    PROMPT_EXCLUDE_EXPECTED = r"ドリン[クグ]|アイテム"
    PROMPT_EXCLUDE_RE = re.compile(r"ドリン[クグ]|アイテム")
    SUPPLY_HEADER_ROI = [0, 0, 220, 100]
    SUPPLY_HEADER_EXPECTED = r"差し入れ"
    CONFIRM_ROI = [0, 980, 720, 300]
    CONFIRM_TEMPLATE = "produce/cards_get.png"
    CONFIRM_THRESHOLD = 0.7
    CONFIRM_OCR_EXPECTED = r"受け取る"
    EXCLUDE_BTN_RE = re.compile(r"キャンセル|キヤンセル|スキップ|戻す|もどす")
    RECEIVE_FALLBACK_POS = (358, 1094)
    CLICK_DELAY = 0.6
    NAME_STABLE_COUNT = 2
    NAME_TIMEOUT = 3.0
    CONFIRM_TIMEOUT = 5.0
    PAGE_CLOSE_TIMEOUT = 6.0
    CLOSE_STABLE_COUNT = 2
    POLL_INTERVAL = 0.25

    def _is_card_detail_open(self, context: Context, image) -> bool:
        if image is None or common._hif_stopping(context):
            return False
        return bool(
            _run_ocr_results(
                context,
                image,
                self.CARD_DETAIL_TITLE_ROI,
                self.CARD_DETAIL_TITLE_EXPECTED,
                log_label=self.LOG_LABEL,
            )
        )

    def _close_card_detail(self, context: Context, image=None) -> bool:
        """显式检测并关闭误点开的 スキルカード詳細 详情页，绝不触碰戻す禁区。"""
        cur = image
        for _ in range(self.CARD_DETAIL_MAX_CLOSE_ATTEMPTS):
            common.check_stop(context)
            if cur is None:
                cur = common._hif_nonbattle_screencap(context)
                common.check_stop(context)
            if not self._is_card_detail_open(context, cur):
                return True
            revert_boxes = _find_revert_boxes(context, cur, log_label=self.LOG_LABEL)
            close_pos = None
            close_hits = _run_ocr_results(
                context,
                cur,
                self.CARD_DETAIL_CLOSE_ROI,
                self.CARD_DETAIL_CLOSE_EXPECTED,
                log_label=self.LOG_LABEL,
            )
            for item in close_hits:
                box = getattr(item, "box", None)
                if _box_tuple(box) is not None and not _overlaps_any_revert(box, revert_boxes):
                    close_pos = _box_center(box)
                    break
            if close_pos is None and not any(
                _point_in_box(self.CARD_DETAIL_CLOSE_FALLBACK, rbox, margin=20) for rbox in revert_boxes
            ):
                close_pos = self.CARD_DETAIL_CLOSE_FALLBACK
            if close_pos is None:
                logger.error(
                    f"{self.LOG_LABEL}: 未能定位技能卡详情关闭按钮，将安全停止任务并保留当前培育现场，请手动处理"
                )
                return False
            logger.debug(f"{self.LOG_LABEL}: 检测到スキルカード詳細详情页，点击关闭 @ {close_pos}")
            common.click_running(context, close_pos[0], close_pos[1], delay=0.5)
            common.check_stop(context)
            cur = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if not self._is_card_detail_open(context, cur):
                return True
        if self._is_card_detail_open(context, cur):
            logger.error(
                f"{self.LOG_LABEL}: 多次尝试关闭技能卡详情页均未关闭，将安全停止任务并保留当前培育现场，请手动处理"
            )
            return False
        return True

    def _detect_card_slots(self, context: Context, image) -> tuple[list[tuple[int, int]], list[list[int]], bool]:
        """优先用 YOLO 动态识别 3 卡 (220,360,500) 或 4 卡 (150,290,430,570) 行；未命中回退默认 3 卡位。"""
        if image is not None and callable(getattr(context, "run_recognition", None)) and not common._hif_stopping(context):
            cur = image
            for attempt in range(2):
                try:
                    reco = context.run_recognition(self.YOLO_NODE, cur)
                except Exception:  # pylint: disable=broad-except
                    reco = None
                if not (reco and getattr(reco, "hit", False)):
                    break
                raw_items = list(getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None) or ())
                candidates = []
                for item in raw_items:
                    label = getattr(item, "label", None)
                    score = getattr(item, "score", None)
                    if score is not None and float(score) < YOLO_MIN_DETECTION_SCORE:
                        continue
                    b = _box_tuple(getattr(item, "box", None))
                    if label in ("cards", "suggestions") and b is not None:
                        candidates.append({
                            "box": list(b),
                            "label": label,
                            "detector_score": float(score or 0.0),
                        })
                row = _reward_card_row(candidates)
                if len(row) in (3, 4):
                    boxes = [item["box"] for item in row]
                    centers = [_box_center(box) for box in boxes]
                    logger.debug(f"{self.LOG_LABEL}: 动态识别 {len(row)} 卡领卡行 centers={centers}")
                    return centers, boxes, True
                if not candidates or attempt == 1:
                    break
                if not common.wait_running(context, self.POLL_INTERVAL):
                    raise common.HifTaskStopped()
                cur = common._hif_nonbattle_screencap(context)
                common.check_stop(context)
        fallback_centers = list(self.CARD_SLOTS)
        fallback_boxes = [[cx - 62, cy - 62, 124, 124] for cx, cy in fallback_centers]
        return fallback_centers, fallback_boxes, False

    @staticmethod
    def _has_textured_card_area(image) -> bool:
        frame = _norm_frame(image)
        if frame is None:
            return False
        region = frame[800:980, 80:640]
        return bool(getattr(region, "size", 0) > 0 and float(region.std()) >= 2.0)

    def _is_prompt_visible(self, context: Context, image) -> bool:
        prompt_hits = _run_ocr_results(context, image, self.PROMPT_ROI, self.PROMPT_EXPECTED, log_label=self.LOG_LABEL)
        if not prompt_hits:
            return False
        joined = "".join(getattr(item, "text", "") or "" for item in prompt_hits)
        if self.PROMPT_EXCLUDE_RE.search(joined):
            return False
        if _run_ocr_results(context, image, self.PROMPT_ROI, self.PROMPT_EXCLUDE_EXPECTED, log_label=self.LOG_LABEL):
            return False
        if _run_ocr_results(context, image, self.SUPPLY_HEADER_ROI, self.SUPPLY_HEADER_EXPECTED, log_label=self.LOG_LABEL):
            return False
        return True

    def _wait_stable_card_name(self, context: Context) -> tuple[object, str]:
        deadline = time.monotonic() + self.NAME_TIMEOUT
        previous = ""
        stable = 0
        last_image = None
        while time.monotonic() < deadline:
            common.check_stop(context)
            last_image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if self._is_card_detail_open(context, last_image):
                return last_image, ""
            results = _run_ocr_results(context, last_image, self.CARD_NAME_ROI, log_label=self.LOG_LABEL)
            name = _extract_first_line_card_name(results, y_min=485, y_max=535, strip_plus=False)
            if name and name == previous:
                stable += 1
            elif name:
                previous = name
                stable = 1
            else:
                previous = ""
                stable = 0
            if stable >= self.NAME_STABLE_COUNT:
                return last_image, name
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        return last_image, previous

    def _click_and_verify_slot(
        self,
        context: Context,
        idx: int,
        slot_pos: tuple[int, int],
        slot_boxes: list[list[int]],
        *,
        expected_name: str = "",
        expected_upgraded: Optional[bool] = None,
        already_clicked: bool = False,
        last_image=None,
    ) -> tuple[object, str, bool]:
        """点击候选卡并校验选中橙框、标题与强化 + 状态；误点开详情页时自动关闭并重试。"""
        target_box = slot_boxes[idx]
        cur_image = last_image
        name = ""
        for attempt in range(self.SELECTION_VERIFY_RETRIES + 1):
            common.check_stop(context)
            need_click = not (already_clicked and attempt == 0)
            if need_click:
                if cur_image is not None and self._is_card_detail_open(context, cur_image):
                    if not self._close_card_detail(context, cur_image):
                        return cur_image, "", False
                    cur_image = common._hif_nonbattle_screencap(context)
                    common.check_stop(context)
                # 若当前槽已带橙色选中框则直接核对标题，避免重复点开 スキルカード詳細。
                if cur_image is None or not _selected_card_box_matches(cur_image, target_box):
                    common.click_running(context, slot_pos[0], slot_pos[1], delay=self.CLICK_DELAY)
                    common.check_stop(context)
            cur_image, name = self._wait_stable_card_name(context)
            if self._is_card_detail_open(context, cur_image):
                if not self._close_card_detail(context, cur_image):
                    return cur_image, "", False
                cur_image = common._hif_nonbattle_screencap(context)
                common.check_stop(context)
                already_clicked = False
                continue

            orange_ok = _selected_card_box_matches(cur_image, target_box)
            other_orange = any(
                other_idx != idx and _selected_card_box_matches(cur_image, other_box)
                for other_idx, other_box in enumerate(slot_boxes)
            )
            base_ok = bool(name) and (not expected_name or _card_names_match(name, expected_name))
            upgrade_ok = (
                expected_upgraded is None
                or not name
                or (card_fallback.is_upgraded_card_name(name) == expected_upgraded)
            )
            name_ok = base_ok and upgrade_ok
            has_more_retries = attempt < self.SELECTION_VERIFY_RETRIES
            retry_suffix = "，将重试选中" if has_more_retries else "，重试均未确认"
            if other_orange:
                logger.warning(f"{self.LOG_LABEL}: 第{idx + 1}张卡未成功选中{retry_suffix}")
                already_clicked = False
                continue
            if expected_name and not name:
                logger.warning(f"{self.LOG_LABEL}: 未读到选中卡名（期望「{expected_name}」）{retry_suffix}")
                already_clicked = False
                continue
            if expected_name and name and not name_ok:
                logger.warning(
                    f"{self.LOG_LABEL}: 选中卡名或强化状态不符（当前识别为「{name}」，期望「{expected_name}」）{retry_suffix}"
                )
                already_clicked = False
                continue
            if orange_ok or name_ok or (not self._has_textured_card_area(cur_image) and not _is_flat_transition(cur_image)):
                return cur_image, name, True
            already_clicked = False
        return cur_image, name, False

    def _find_confirm_button(self, context: Context, image) -> Optional[tuple[int, int]]:
        revert_boxes = _find_revert_boxes(context, image, log_label=self.LOG_LABEL)
        tpl_hits = _run_template_results(
            context,
            image,
            self.CONFIRM_TEMPLATE,
            self.CONFIRM_ROI,
            threshold=self.CONFIRM_THRESHOLD,
            log_label=self.LOG_LABEL,
        )
        valid_tpl = [
            item for item in tpl_hits
            if not _overlaps_any_revert(getattr(item, "box", None), revert_boxes)
        ]
        if valid_tpl:
            best = max(valid_tpl, key=lambda item: getattr(item, "score", 0.0) or 0.0)
            return _box_center(best.box)

        ocr_hits = _run_ocr_results(
            context,
            image,
            self.CONFIRM_ROI,
            self.CONFIRM_OCR_EXPECTED,
            log_label=self.LOG_LABEL,
        )
        for item in ocr_hits:
            text = getattr(item, "text", "") or ""
            box = getattr(item, "box", None)
            if self.EXCLUDE_BTN_RE.search(text) or _overlaps_any_revert(box, revert_boxes):
                continue
            if _box_tuple(box) is not None:
                return _box_center(box)
        return None

    def _click_confirm_receive(self, context: Context) -> bool:
        deadline = time.monotonic() + self.CONFIRM_TIMEOUT
        last_image = None
        while time.monotonic() < deadline:
            common.check_stop(context)
            last_image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if self._is_card_detail_open(context, last_image):
                if not self._close_card_detail(context, last_image):
                    return False
                continue
            pos = self._find_confirm_button(context, last_image)
            if pos is not None:
                logger.debug(f"{self.LOG_LABEL}: 点击受け取る @ {pos}")
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                common.check_stop(context)
                return True
            if not self._is_prompt_visible(context, last_image):
                return True
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        if last_image is not None and self._is_prompt_visible(context, last_image):
            revert_boxes = _find_revert_boxes(context, last_image, log_label=self.LOG_LABEL)
            if not any(_point_in_box(self.RECEIVE_FALLBACK_POS, rbox, margin=20) for rbox in revert_boxes):
                logger.debug(f"{self.LOG_LABEL}: 未识别受け取る按钮，使用默认位置 @ {self.RECEIVE_FALLBACK_POS}")
                logger.warning(f"{self.LOG_LABEL}: 未识别到「受け取る」按钮，点击默认位置")
                common.click_running(context, *self.RECEIVE_FALLBACK_POS, delay=self.CLICK_DELAY)
                common.check_stop(context)
                return True
        logger.error(
            f"{self.LOG_LABEL}: 未找到可用「受け取る」按钮（不盲点取消/跳过），将安全停止任务并保留当前培育现场，请手动处理"
        )
        return False

    def _wait_prompt_closed(self, context: Context, before_frame) -> bool:
        deadline = time.monotonic() + self.PAGE_CLOSE_TIMEOUT
        retry_at = time.monotonic() + 2.5
        retried = False
        closed_count = 0
        refreshed_count = 0
        prev_refreshed_cards = None
        before_norm = _norm_frame(before_frame)
        before_cards = before_norm[800:980, 80:640].copy() if before_norm is not None else None
        while time.monotonic() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if self._is_card_detail_open(context, image):
                self._close_card_detail(context, image)
                closed_count = 0
                refreshed_count = 0
                prev_refreshed_cards = None
                continue
            if not self._is_prompt_visible(context, image):
                closed_count += 1
                refreshed_count = 0
                prev_refreshed_cards = None
                if closed_count >= self.CLOSE_STABLE_COUNT:
                    return True
            else:
                closed_count = 0
                # 连续领卡（如外出连弹 3 选 1）须连续 2 帧变化且画面已稳定且非过渡平帧，才判定新轮刷新。
                cur_norm = _norm_frame(image)
                if before_cards is not None and cur_norm is not None and not _is_flat_transition(cur_norm):
                    cur_cards = cur_norm[800:980, 80:640]
                    diff = float(abs(cur_cards.astype(int) - before_cards.astype(int)).mean())
                    if diff >= 12.0:
                        settled = (
                            prev_refreshed_cards is not None
                            and float(abs(cur_cards.astype(int) - prev_refreshed_cards.astype(int)).mean()) <= 2.5
                        )
                        refreshed_count = (refreshed_count + 1) if settled else 1
                        prev_refreshed_cards = cur_cards.copy()
                        if refreshed_count >= 2:
                            logger.debug(f"{self.LOG_LABEL}: 检测到新一轮领卡候选刷新并稳定，交回流程继续")
                            return True
                    else:
                        refreshed_count = 0
                        prev_refreshed_cards = None
                else:
                    refreshed_count = 0
                    prev_refreshed_cards = None
                if not retried and time.monotonic() >= retry_at:
                    retried = True
                    pos = self._find_confirm_button(context, image)
                    if pos is not None:
                        logger.debug(f"{self.LOG_LABEL}: 领卡页未离开，补点一次受け取る @ {pos}")
                        common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        return True

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        entry_image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        if self._is_card_detail_open(context, entry_image):
            if not self._close_card_detail(context, entry_image):
                return False
            entry_image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)

        slot_centers, slot_boxes, detected_from_yolo = self._detect_card_slots(context, entry_image)
        strategy = _load_strategy_card_lists(context)
        preferred = strategy["preferred_card_names"]
        priority = strategy["priority_card_names"]
        profession = strategy["profession"]

        scanned: list[tuple[int, tuple[int, int], str]] = []
        best_preferred: Optional[tuple[tuple[int, int, int], int, int, tuple[int, int], str, bool]] = None
        last_clicked_idx: Optional[int] = None
        last_image = entry_image

        for idx, pos in enumerate(slot_centers):
            common.check_stop(context)
            last_image, name, _ = self._click_and_verify_slot(
                context,
                idx,
                pos,
                slot_boxes,
                already_clicked=False,
                last_image=last_image,
            )
            last_clicked_idx = idx
            scanned.append((idx, pos, name))
            if name and preferred:
                rank = next((i for i, want in enumerate(preferred) if _card_names_match(name, want)), None)
                if rank is not None:
                    is_upgraded = card_fallback.is_upgraded_card_name(name)
                    is_upgradable = deck._is_card_upgradable(name)
                    cand_key = (rank, 0 if is_upgraded else 1, idx)
                    if best_preferred is None or cand_key < best_preferred[0]:
                        best_preferred = (cand_key, rank, idx, pos, name, is_upgraded)
                    if rank == 0 and (is_upgraded or not is_upgradable):
                        break

        if best_preferred is not None:
            _, rank, chosen_idx, chosen_pos, chosen_name, chosen_upgraded = best_preferred
            logger.debug(f"{self.LOG_LABEL}: 命中优先获取第{rank + 1}位「{chosen_name}」@ 第{chosen_idx + 1}槽 {chosen_pos}")
            logger.info(f"{self.LOG_LABEL}: 选择优先获取卡「{chosen_name}」（第{rank + 1}顺位）")
        else:
            rec_idx = _detect_recommended_slot(context, slot_centers, image=last_image, log_label=self.LOG_LABEL)
            names = [item[2] for item in scanned]
            choice = card_fallback.choose_acquisition_candidate(
                names,
                profession=profession,
                priority_card_names=priority,
                recommended_index=rec_idx,
            )
            chosen_idx = choice.get("index")
            if chosen_idx is None or not (0 <= chosen_idx < len(scanned)):
                chosen_idx = 0
                reason = "first_slot"
            else:
                reason = choice.get("reason") or "first_slot"
            _, chosen_pos, chosen_name = scanned[chosen_idx]
            chosen_upgraded = card_fallback.is_upgraded_card_name(chosen_name) if chosen_name else None
            reason_zh = common.format_fallback_reason(reason)
            logger.debug(
                f"{self.LOG_LABEL}: 默认选择第{chosen_idx + 1}槽「{chosen_name or '未识别'}」"
                f"@ {chosen_pos}（raw_reason={reason}）"
            )
            logger.info(
                f"{self.LOG_LABEL}: 默认选择第{chosen_idx + 1}张「{chosen_name or '未识别'}」（{reason_zh}）"
            )

        need_reverify = chosen_idx != last_clicked_idx or (
            detected_from_yolo
            and self._has_textured_card_area(last_image)
            and not _selected_card_box_matches(last_image, slot_boxes[chosen_idx])
        )
        if need_reverify:
            last_image, _, verified = self._click_and_verify_slot(
                context,
                chosen_idx,
                chosen_pos,
                slot_boxes,
                expected_name=chosen_name,
                expected_upgraded=chosen_upgraded,
                already_clicked=(chosen_idx == last_clicked_idx),
                last_image=last_image,
            )
            if not verified and (
                chosen_name or self._has_textured_card_area(last_image) or _is_flat_transition(last_image)
            ):
                logger.error(
                    f"{self.LOG_LABEL}: 未能确认第{chosen_idx + 1}张卡已选中，未执行领取；将安全停止任务以防误拿，请手动处理"
                )
                return False

        if self._is_card_detail_open(context, last_image):
            if not self._close_card_detail(context, last_image):
                return False

        if not self._click_confirm_receive(context):
            return False
        return self._wait_prompt_closed(context, last_image)


@AgentServer.custom_action("ProduceHIFCardStrengthenAuto")
@_hif_date_interrupt
class ProduceHIFCardStrengthenAuto(CustomAction):
    """事件触发技能卡强化页：支持单选 1 张与 0~2 张多选强化，防重复点击反选，严禁误点戻す。"""

    LOG_LABEL = "HIF事件强化"
    YOLO_NODE = "ProduceHIF__ProduceRecognitionCards"
    COLUMN_X = (140, 287, 434, 581)
    ROW_CENTER_Y0 = 757
    ROW_PITCH = 147
    CARD_GRID = [(x, y) for y in (757, 904, 1040) for x in (140, 287, 434, 581)]
    LIST_VIEW = (75, 690, 645, 1098)
    ROW_CLICK_RANGE = (735, 1045)
    MAX_ROWS = 40
    SWIPE_X = 360
    SWIPE_SPAN = (1000, 860)
    SWIPE_DURATION = 1000
    SWIPE_END_HOLD = 350
    MAX_SCROLLS = 14
    SHIFT_TEMPLATE_HEIGHT = 120
    SHIFT_OVERLAP_SCORE = 0.85
    SCROLL_SETTLE_TIMEOUT = 2.0

    # 强化页顶部展示强化前原卡（y≈95..170），中部 y≈390..500 为强化后预览。
    CARD_NAME_ROI = [180, 95, 455, 75]
    HEADER_ICON_TEMPLATE = "produce/strengthen_icon.png"
    HEADER_ICON_ROI = [0, 28, 182, 58]
    HEADER_OCR_ROI = [0, 20, 220, 80]
    HEADER_OCR_EXPECTED = r"強化"
    MULTI_PROMPT_ROIS = ([40, 20, 640, 140], [100, 1020, 520, 80])
    MULTI_MAX2_RE = re.compile(r"2枚まで|最大2枚|あと2枚|\b[01]\s*/\s*2\b")
    MULTI_COUNT_RE = re.compile(r"(\d+)\s*/\s*2")

    STRENGTHEN_BTN_ROI = [180, 1080, 520, 170]
    STRENGTHEN_BTN_TEMPLATE = "produce/strengthen.png"
    STRENGTHEN_BTN_EXPECTED = r"強化|決定|選択する"
    CONFIRM_POPUP_TEMPLATE = "produce/strengthen_paid_confirm.png"
    CONFIRM_POPUP_ROI = [300, 1080, 380, 170]
    # 避开主选卡页顶部 y=220..380 提示带，仅认明确二次确认对话文案。
    CONFIRM_POPUP_TITLE_ROI = [25, 420, 670, 440]
    CONFIRM_POPUP_TITLE_EXPECTED = r"強化確認|強化しますか|強化してよろしい|P[ポボ]イント.{0,12}強化"
    CONFIRM_POPUP_OCR_EXPECTED = r"強化|決定|はい"
    RESULT_OVERLAY_ROI = [65, 920, 585, 140]
    RESULT_OVERLAY_EXPECTED = r"強化(?:しました|されました)"
    CANCEL_ROI = [40, 1080, 320, 160]
    CANCEL_EXPECTED = r"キャンセル|キヤンセル"

    CLICK_DELAY = 0.6
    NAME_STABLE_COUNT = 2
    NAME_TIMEOUT = 2.5
    CONFIRM_TIMEOUT = 6.0
    CLOSE_STABLE_COUNT = 2
    POLL_INTERVAL = 0.25

    def _list_image(self, context: Context):
        image = common._hif_nonbattle_screencap(context)
        return _norm_frame(image)

    def _is_strengthen_page_visible(self, context: Context, image) -> bool:
        if _run_template_results(
            context, image, self.HEADER_ICON_TEMPLATE, self.HEADER_ICON_ROI, threshold=0.7, log_label=self.LOG_LABEL
        ):
            return True
        if _run_ocr_results(context, image, self.HEADER_OCR_ROI, self.HEADER_OCR_EXPECTED, log_label=self.LOG_LABEL):
            # 确认页弹窗或浮层不含顶部「強化」图标，但选卡页具备底部强化/取消区。
            if _run_ocr_results(context, image, self.RESULT_OVERLAY_ROI, self.RESULT_OVERLAY_EXPECTED, log_label=self.LOG_LABEL):
                return False
            return True
        return False

    def _detect_max_picks(self, context: Context, image) -> int:
        for roi in self.MULTI_PROMPT_ROIS:
            text = _run_ocr_text(context, image, roi, log_label=self.LOG_LABEL)
            if text and self.MULTI_MAX2_RE.search(text):
                return 2
        return 1

    def _read_multi_selected_count(self, context: Context, image) -> Optional[int]:
        for roi in self.MULTI_PROMPT_ROIS:
            text = _run_ocr_text(context, image, roi, log_label=self.LOG_LABEL)
            match = self.MULTI_COUNT_RE.search(text or "")
            if match:
                return int(match.group(1))
        return None

    def _wait_stable_card_name(self, context: Context) -> tuple[object, str]:
        deadline = time.monotonic() + self.NAME_TIMEOUT
        previous = ""
        stable = 0
        last_image = None
        while time.monotonic() < deadline:
            common.check_stop(context)
            last_image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            results = _run_ocr_results(context, last_image, self.CARD_NAME_ROI, log_label=self.LOG_LABEL)
            name = _extract_first_line_card_name(results, y_min=88, y_max=175, strip_plus=False)
            if name and name == previous:
                stable += 1
            elif name:
                previous = name
                stable = 1
            else:
                previous = ""
                stable = 0
            if stable >= self.NAME_STABLE_COUNT:
                return last_image, name
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        return last_image, previous

    def _find_active_strengthen_button(self, context: Context, image) -> Optional[tuple[int, int]]:
        revert_boxes = _find_revert_boxes(context, image, log_label=self.LOG_LABEL)
        tpl_hits = _run_template_results(
            context,
            image,
            self.STRENGTHEN_BTN_TEMPLATE,
            self.STRENGTHEN_BTN_ROI,
            threshold=0.7,
            log_label=self.LOG_LABEL,
        )
        valid_tpl = [
            item for item in tpl_hits
            if not _overlaps_any_revert(getattr(item, "box", None), revert_boxes)
            and _is_button_active(image, getattr(item, "box", None)) is not False
        ]
        if valid_tpl:
            best = max(valid_tpl, key=lambda item: getattr(item, "score", 0.0) or 0.0)
            return _box_center(best.box)

        ocr_hits = _run_ocr_results(
            context,
            image,
            self.STRENGTHEN_BTN_ROI,
            self.STRENGTHEN_BTN_EXPECTED,
            log_label=self.LOG_LABEL,
        )
        for item in ocr_hits:
            box = getattr(item, "box", None)
            text = getattr(item, "text", "") or ""
            if re.search(REVERT_EXPECTED, text) or _overlaps_any_revert(box, revert_boxes):
                continue
            if _box_tuple(box) is None:
                continue
            if _is_button_active(image, box) is False:
                continue
            return _box_center(box)
        return None

    def _settled_list_image(self, context: Context):
        deadline = time.monotonic() + self.SCROLL_SETTLE_TIMEOUT
        last = None
        while time.monotonic() < deadline:
            common.check_stop(context)
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
            image = self._list_image(context)
            if image is None:
                return None
            if last is not None and common._hif_list_still(last, image, self.LIST_VIEW):
                return image
            last = image
        return last

    def _recover_top(self, context: Context) -> None:
        """滚动位移无法确认时滑回顶部重置基准，避免后续选卡全部失效。"""
        for _ in range(self.MAX_SCROLLS + 2):
            common.check_stop(context)
            before = self._list_image(context)
            if before is None:
                break
            start_y, end_y = self.SWIPE_SPAN[::-1]
            if not common.swipe_running(
                context, self.SWIPE_X, start_y, self.SWIPE_X, end_y, self.SWIPE_DURATION, end_hold=self.SWIPE_END_HOLD
            ):
                break
            after = self._settled_list_image(context)
            if after is not None and common._hif_list_still(before, after, self.LIST_VIEW):
                self._list_offset = 0
                return
        self._list_offset = None

    def _scroll_list(self, context: Context, direction: int) -> Optional[int]:
        common.check_stop(context)
        if self._list_offset is None:
            return None
        before = self._list_image(context)
        if before is None:
            return None
        start_y, end_y = self.SWIPE_SPAN if direction > 0 else self.SWIPE_SPAN[::-1]
        if not common.swipe_running(
            context, self.SWIPE_X, start_y, self.SWIPE_X, end_y, self.SWIPE_DURATION, end_hold=self.SWIPE_END_HOLD
        ):
            return None
        after = self._settled_list_image(context)
        delta = common._hif_list_scroll_shift(
            before, after, direction, self.LIST_VIEW, self.SHIFT_TEMPLATE_HEIGHT, self.SHIFT_OVERLAP_SCORE
        )
        if delta is None:
            self._recover_top(context)
            return None
        if delta == 0 and direction < 0:
            self._list_offset = 0
        else:
            self._list_offset += delta
        return delta

    def _visible_rows(self) -> list[tuple[int, int]]:
        if self._list_offset is None:
            return []
        low, high = self.ROW_CLICK_RANGE
        rows = []
        for row in range(self.MAX_ROWS):
            y = self.ROW_CENTER_Y0 + row * self.ROW_PITCH - self._list_offset
            if low <= y <= high:
                rows.append((row, min(y, 1040)))
        return rows

    def _ensure_visible(self, context: Context, location: tuple[int, tuple[int, int]]) -> Optional[tuple[int, int]]:
        saved_offset, (x, y) = location
        low, high = self.ROW_CLICK_RANGE
        for _ in range(self.MAX_SCROLLS + 1):
            if self._list_offset is None:
                return None
            if saved_offset == self._list_offset:
                return x, y
            current_y = y + saved_offset - self._list_offset
            if low <= current_y <= high:
                return x, min(current_y, 1040)
            delta = self._scroll_list(context, 1 if current_y > high else -1)
            if delta is None or (delta == 0 and self._list_offset != saved_offset):
                return None
        return None

    def _selection_confirmed(
        self,
        context: Context,
        image,
        *,
        is_additional_pick: bool,
        prev_multi_count: Optional[int],
    ) -> bool:
        if prev_multi_count is not None:
            cur_count = self._read_multi_selected_count(context, image)
            if cur_count is not None:
                return cur_count > prev_multi_count
            return True if is_additional_pick else (self._find_active_strengthen_button(context, image) is not None)
        return True if is_additional_pick else (self._find_active_strengthen_button(context, image) is not None)

    def _select_candidate_without_deselect(
        self,
        context: Context,
        candidate: dict,
        *,
        is_additional_pick: bool = False,
        prev_multi_count: Optional[int] = None,
    ) -> bool:
        self._last_select_failure_reason = None
        location = candidate["location"]
        target_name = candidate["name"]
        # 若该卡槽已在扫描末尾被选中且按钮/计数确认已勾选，绝不重复点击导致单选/多选反选取消。
        if not is_additional_pick and self._last_tapped_location == location:
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if self._selection_confirmed(
                context, image, is_additional_pick=False, prev_multi_count=prev_multi_count
            ):
                cur_results = _run_ocr_results(context, image, self.CARD_NAME_ROI, log_label=self.LOG_LABEL)
                cur_name = _extract_first_line_card_name(cur_results, y_min=88, y_max=175, strip_plus=False)
                if not cur_name or _card_names_match(cur_name, target_name):
                    logger.debug(f"{self.LOG_LABEL}: 「{target_name}」已处选中激活态，直接强化不重复点卡")
                    return True

        pos = self._ensure_visible(context, location)
        if pos is None:
            self._last_select_failure_reason = "scroll_failed"
            logger.debug(f"{self.LOG_LABEL}: 无法将「{target_name}」滚回可见区域 location={location}")
            return False
        common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
        common.check_stop(context)
        self._last_tapped_location = location
        image, _ = self._wait_stable_card_name(context)
        if self._selection_confirmed(
            context, image, is_additional_pick=is_additional_pick, prev_multi_count=prev_multi_count
        ):
            return True
        # 若为“首点预览、次点选中”的多选页，仅在按钮/多选计数尚未推进时补点一次。
        common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
        common.check_stop(context)
        image = common._hif_nonbattle_screencap(context)
        confirmed = self._selection_confirmed(
            context, image, is_additional_pick=is_additional_pick, prev_multi_count=prev_multi_count
        )
        if not confirmed:
            self._last_select_failure_reason = "not_confirmed"
        return confirmed

    def _find_confirm_popup_button(self, context: Context, image) -> Optional[tuple[int, int]]:
        revert_boxes = _find_revert_boxes(context, image, log_label=self.LOG_LABEL)
        tpl_hits = _run_template_results(
            context,
            image,
            self.CONFIRM_POPUP_TEMPLATE,
            self.CONFIRM_POPUP_ROI,
            threshold=0.85,
            log_label=self.LOG_LABEL,
        )
        valid_tpl = [
            item for item in tpl_hits
            if not _overlaps_any_revert(getattr(item, "box", None), revert_boxes)
            and _is_button_active(image, getattr(item, "box", None)) is not False
        ]
        if valid_tpl:
            best = max(valid_tpl, key=lambda item: getattr(item, "score", 0.0) or 0.0)
            return _box_center(best.box)

        # 主选卡页原「強化」按钮仍激活时属于转场未完成，绝不误把主选卡页当成二次确认弹窗。
        main_btn_hits = _run_template_results(
            context,
            image,
            self.STRENGTHEN_BTN_TEMPLATE,
            self.STRENGTHEN_BTN_ROI,
            threshold=0.7,
            log_label=self.LOG_LABEL,
        )
        if any(_is_button_active(image, getattr(item, "box", None)) is not False for item in main_btn_hits):
            return None

        has_title = bool(
            _run_ocr_results(
                context,
                image,
                self.CONFIRM_POPUP_TITLE_ROI,
                self.CONFIRM_POPUP_TITLE_EXPECTED,
                log_label=self.LOG_LABEL,
            )
        )
        if not has_title:
            return None
        ocr_hits = _run_ocr_results(
            context,
            image,
            self.CONFIRM_POPUP_ROI,
            self.CONFIRM_POPUP_OCR_EXPECTED,
            log_label=self.LOG_LABEL,
        )
        for item in ocr_hits:
            text = getattr(item, "text", "") or ""
            box = getattr(item, "box", None)
            if re.search(REVERT_EXPECTED, text) or _overlaps_any_revert(box, revert_boxes):
                continue
            if _box_tuple(box) is None or _is_button_active(image, box) is False:
                continue
            return _box_center(box)
        return None

    def _confirm_and_wait_closed(self, context: Context, btn_pos: tuple[int, int]) -> bool:
        logger.debug(f"{self.LOG_LABEL}: 点击强化按钮 @ {btn_pos}")
        common.click_running(context, btn_pos[0], btn_pos[1], delay=self.CLICK_DELAY)
        common.check_stop(context)

        deadline = time.monotonic() + self.CONFIRM_TIMEOUT
        popup_clicked = False
        closed_count = 0
        while time.monotonic() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)

            popup_pos = self._find_confirm_popup_button(context, image)
            if popup_pos is not None:
                if not popup_clicked:
                    logger.debug(f"{self.LOG_LABEL}: 识别到二次确认弹窗，点击确认 @ {popup_pos}")
                    common.click_running(context, popup_pos[0], popup_pos[1], delay=self.CLICK_DELAY)
                    common.check_stop(context)
                    popup_clicked = True
                closed_count = 0
                if not common.wait_running(context, self.POLL_INTERVAL):
                    raise common.HifTaskStopped()
                continue

            if _run_ocr_results(
                context, image, self.RESULT_OVERLAY_ROI, self.RESULT_OVERLAY_EXPECTED, log_label=self.LOG_LABEL
            ):
                # 出现「強化しました」结果浮层：无「戻す」禁区时轻点中性区关闭，有「戻す」则立即交由安全确认节点。
                if not _find_revert_boxes(context, image, log_label=self.LOG_LABEL):
                    logger.debug(f"{self.LOG_LABEL}: 检测到強化しました浮层，点击安全空白区关闭")
                    common.click_running(context, 120, 320, delay=0.4)
                return True

            if not self._is_strengthen_page_visible(context, image):
                closed_count += 1
                if closed_count >= self.CLOSE_STABLE_COUNT:
                    return True
            else:
                closed_count = 0

            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        logger.error(
            f"{self.LOG_LABEL}: 已点击强化提交，但超时未确认离开强化页；"
            "将安全停止任务并保留当前培育现场，请在游戏内确认强化结果"
        )
        return False

    def _safe_cancel_without_revert(self, context: Context, image) -> bool:
        """无卡可强化时的安全退出：只认明确キャンセル且避开戻す，绝不盲点左下坐标。"""
        revert_boxes = _find_revert_boxes(context, image, log_label=self.LOG_LABEL)
        cancel_hits = _run_ocr_results(context, image, self.CANCEL_ROI, self.CANCEL_EXPECTED, log_label=self.LOG_LABEL)
        for item in cancel_hits:
            box = getattr(item, "box", None)
            text = getattr(item, "text", "") or ""
            if re.search(REVERT_EXPECTED, text) or _overlaps_any_revert(box, revert_boxes):
                continue
            if _box_tuple(box) is not None:
                pos = _box_center(box)
                logger.debug(f"{self.LOG_LABEL}: 无可强化未强化卡，安全点击キャンセル @ {pos}")
                logger.info(f"{self.LOG_LABEL}: 当前没有可强化的卡牌，点击取消")
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                return True
        # 0~2 枚多选允许 0 枚完成：仅当主确认按钮已高亮激活且远离戻す时点击。
        active_btn = self._find_active_strengthen_button(context, image)
        if active_btn is not None:
            logger.info(f"{self.LOG_LABEL}: 当前没有可强化的卡牌，直接确认跳过")
            return self._confirm_and_wait_closed(context, active_btn)
        logger.error(
            f"{self.LOG_LABEL}: 当前无可强化卡且未发现安全退出按钮（为防误点「戻す」），"
            "将安全停止任务并保留当前培育现场，请手动处理"
        )
        return False

    def _detect_useless_boxes(self, context: Context, image) -> list[tuple[int, int, int, int]]:
        """扫描当前视口 YOLO useless 框；即使同格叠加 suggestions 也一律标为不可选。"""
        if image is None or common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
            return []
        try:
            reco = context.run_recognition(self.YOLO_NODE, image)
        except Exception:  # pylint: disable=broad-except
            return []
        if not (reco and (getattr(reco, "hit", False) or getattr(reco, "all_results", None))):
            return []
        raw_items = list(getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None) or ())
        return _extract_useless_boxes(raw_items)

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        entry_image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)

        strategy = _load_strategy_card_lists(context)
        max_picks = self._detect_max_picks(context, entry_image)
        initial_multi_count = self._read_multi_selected_count(context, entry_image) if max_picks >= 2 else None
        multi_single_tap_toggle = False
        multi_probe_done = False
        unprobed_tapped: list[tuple[int, tuple[int, int]]] = []
        self._list_offset = 0
        self._last_tapped_location = None

        candidates: list[dict] = []
        scanned_rows = {0, 1, 2}
        viewport_useless = self._detect_useless_boxes(context, entry_image)

        def scan_cell(pos: tuple[int, int]) -> bool:
            nonlocal multi_single_tap_toggle, multi_probe_done
            common.check_stop(context)
            if _is_pos_marked_useless(pos, viewport_useless):
                return False
            frame = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if common._hif_empty_card_cell(frame, pos):
                return True
            x, y = int(pos[0]), int(pos[1])
            if common.deck_card_disabled(frame, [x - 56, y - 56, 112, 112]):
                return False
            common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            loc = (self._list_offset, pos)
            self._last_tapped_location = loc
            detail_img, name = self._wait_stable_card_name(context)
            is_valid_unupgraded = (
                bool(name)
                and not common._hif_empty_card_cell(detail_img, pos)
                and not card_fallback.is_upgraded_card_name(name)
                and not "".join(name.split()).endswith(("+", "＋"))
            )
            if max_picks >= 2 and initial_multi_count is not None and is_valid_unupgraded:
                if not multi_probe_done:
                    after_count = self._read_multi_selected_count(context, detail_img)
                    if after_count is None:
                        unprobed_tapped.append(loc)
                    else:
                        multi_probe_done = True
                        if after_count > initial_multi_count:
                            multi_single_tap_toggle = True
                            for prior_loc in unprobed_tapped:
                                prior_pos = self._ensure_visible(context, prior_loc)
                                if prior_pos is not None:
                                    common.click_running(context, prior_pos[0], prior_pos[1], delay=0.3)
                                    common.check_stop(context)
                            unprobed_tapped.clear()
                if multi_single_tap_toggle:
                    # 1 击即勾选的多选页扫描后立刻还原勾选，防止低优卡占满 2/2 上限。
                    cur_pos = self._ensure_visible(context, loc) or pos
                    common.click_running(context, cur_pos[0], cur_pos[1], delay=0.3)
                    common.check_stop(context)
                    self._last_tapped_location = None
            if not is_valid_unupgraded:
                return False
            candidates.append({
                "index": len(candidates),
                "name": name,
                "location": loc,
                "customized": False,
            })
            return False

        last_cell_empty = False
        for pos in self.CARD_GRID:
            last_cell_empty = scan_cell(pos)

        page0_last_empty = last_cell_empty or (
            bool(self.CARD_GRID) and common._hif_empty_card_cell(entry_image, self.CARD_GRID[-1])
        )
        if not page0_last_empty:
            for _ in range(self.MAX_SCROLLS):
                delta = self._scroll_list(context, 1)
                if not delta:
                    break
                viewport_useless = self._detect_useless_boxes(context, common._hif_nonbattle_screencap(context))
                reached_end = False
                for row, y in self._visible_rows():
                    if row in scanned_rows:
                        continue
                    scanned_rows.add(row)
                    for x in self.COLUMN_X:
                        if scan_cell((x, y)):
                            reached_end = True
                            break
                    if reached_end:
                        break
                if reached_end:
                    break

        primary = card_fallback.choose_strengthen_candidate(
            candidates,
            preferred_card_names=strategy["preferred_card_names"],
            hold_card_names=strategy["hold_card_names"],
            custom_card_names=strategy["custom_card_names"],
            priority_card_names=strategy["priority_card_names"],
            profession=strategy["profession"],
        )
        if primary is None:
            cur_img = common._hif_nonbattle_screencap(context)
            return self._safe_cancel_without_revert(context, cur_img)

        primary_reason_zh = common.format_fallback_reason(primary["reason"])
        logger.debug(
            f"{self.LOG_LABEL}: 选中强化目标「{primary['name']}」"
            f"（raw_reason={primary['reason']}，score={primary['score']}）"
        )
        logger.info(f"{self.LOG_LABEL}: 选择强化「{primary['name']}」（{primary_reason_zh}）")
        pre_first_count = (
            self._read_multi_selected_count(context, common._hif_nonbattle_screencap(context))
            if max_picks >= 2
            else None
        )
        if not self._select_candidate_without_deselect(context, primary, prev_multi_count=pre_first_count):
            if getattr(self, "_last_select_failure_reason", None) == "scroll_failed":
                logger.error(
                    f"{self.LOG_LABEL}: 无法将强化目标「{primary['name']}」滚回可见区域，"
                    "将安全停止任务并保留当前培育现场，请手动处理"
                )
            else:
                logger.error(
                    f"{self.LOG_LABEL}: 选中「{primary['name']}」后强化按钮未激活，"
                    "将安全停止任务并保留当前培育现场，请手动处理"
                )
            return False

        if max_picks >= 2:
            after_first = common._hif_nonbattle_screencap(context)
            prev_count = self._read_multi_selected_count(context, after_first)
            remaining = [cand for cand in candidates if cand["index"] != primary["index"]]
            secondary = card_fallback.choose_strengthen_candidate(
                remaining,
                preferred_card_names=strategy["preferred_card_names"],
                hold_card_names=strategy["hold_card_names"],
                custom_card_names=strategy["custom_card_names"],
                priority_card_names=strategy["priority_card_names"],
                profession=strategy["profession"],
            )
            if secondary is not None and secondary["location"] != primary["location"]:
                secondary_reason_zh = common.format_fallback_reason(secondary["reason"])
                logger.debug(
                    f"{self.LOG_LABEL}: 多选尝试追加第2张强化目标「{secondary['name']}」"
                    f"（raw_reason={secondary['reason']}，score={secondary.get('score')}）"
                )
                if self._select_candidate_without_deselect(
                    context, secondary, is_additional_pick=True, prev_multi_count=prev_count
                ):
                    logger.info(f"{self.LOG_LABEL}: 追加强化「{secondary['name']}」（{secondary_reason_zh}）")
                elif getattr(self, "_last_select_failure_reason", None) == "scroll_failed":
                    logger.warning(
                        f"{self.LOG_LABEL}: 无法将第2张强化目标「{secondary['name']}」滚回可见区域，仅强化第1张"
                    )
                else:
                    logger.warning(f"{self.LOG_LABEL}: 未能选中第2张强化目标「{secondary['name']}」，仅强化第1张")

        confirm_img = common._hif_nonbattle_screencap(context)
        btn_pos = self._find_active_strengthen_button(context, confirm_img)
        if btn_pos is None:
            logger.error(
                f"{self.LOG_LABEL}: 底部强化按钮未激活（为防误点「戻す」），未执行提交；"
                "将安全停止任务并保留当前培育现场，请手动处理"
            )
            return False
        return self._confirm_and_wait_closed(context, btn_pos)


@AgentServer.custom_action("ProduceHIFGenericOptionsAuto")
@_hif_date_interrupt
class ProduceHIFGenericOptionsAuto(CustomAction):
    """非授業通用 2~3 行事件选项页：外出支持单点橙框预览比价与已选橙框续接，处理满体力弹窗并确认离页。"""

    LOG_LABEL = "HIF通用选项"
    OPTIONS_ROI = [0, 640, 720, 320]
    OPTIONS_TEMPLATES = (
        ("Vo", "produce/choose_Vo.png"),
        ("Da", "produce/choose_Da.png"),
        ("Vi", "produce/choose_Vi.png"),
        ("null", "produce/choose_null.png"),
    )
    TEMPLATE_THRESHOLD = 0.9
    TEMPLATE_FALLBACK_THRESHOLD = 0.8
    OUTING_HEADER_ROI = [0, 0, 240, 180]
    OUTING_HEADER_EXPECTED = r"おでかけ|お出かけ"
    OUTING_HEALTH_ROIS = ([328, 56, 122, 50], [276, 56, 170, 50])
    OUTING_POINTS_ROIS = ([328, 104, 114, 38], [320, 100, 130, 54])
    OUTING_HUD_DELTA_ROI = [150, 48, 136, 117]
    OUTING_BADGE_ROI = [420, 620, 280, 290]
    TROUBLE_BADGE_ROI = [435, 620, 250, 320]
    NEGATIVE_RE = re.compile(r"トラブル|眠気")
    UNAVAILABLE_RE = re.compile(r"不足|足りません")
    CLICK_DELAY = 0.5
    PREVIEW_CLICK_DELAY = 0.4
    PREVIEW_SETTLE_DELAY = 0.15
    PAGE_CLOSE_TIMEOUT = 5.0
    CLOSE_STABLE_COUNT = 2
    POLL_INTERVAL = 0.25

    def _detect_option_rows(self, context: Context, image, *, log_label: Optional[str] = None) -> list[dict]:
        """在 [0,640,720,320] 内组合模板匹配、已选橙框条与 OCR 行分箱定位 2~3 行选项。"""
        label = log_label or self.LOG_LABEL
        orange_bands = _detect_orange_option_bands(image)
        hits: list[tuple[str, float, tuple[int, int, int, int]]] = []
        for threshold in (self.TEMPLATE_THRESHOLD, self.TEMPLATE_FALLBACK_THRESHOLD):
            for kind, tpl in self.OPTIONS_TEMPLATES:
                results = _run_template_results(
                    context,
                    image,
                    tpl,
                    self.OPTIONS_ROI,
                    threshold=threshold,
                    green_mask=True,
                    log_label=label,
                )
                for item in results:
                    b = _box_tuple(getattr(item, "box", None))
                    if b is not None:
                        hits.append((kind, float(getattr(item, "score", 0.0) or 0.0), b))
            distinct_ys: list[float] = []
            for _, _, box in hits:
                cy = box[1] + box[3] / 2.0
                if not any(abs(cy - prev) < 36.0 for prev in distinct_ys):
                    distinct_ys.append(cy)
            if len(distinct_ys) >= 2 and not orange_bands:
                break
            if len(distinct_ys) >= 2 and len(orange_bands) == 1:
                break

        merged: list[tuple[float, dict]] = []
        for kind, score, box in sorted(hits, key=lambda item: (item[0] != "null", item[1]), reverse=True):
            cy = box[1] + box[3] / 2.0
            if not any(abs(cy - exist_cy) < max(36.0, box[3] * 0.5) for exist_cy, _ in merged):
                merged.append((cy, {"kind": kind, "box": box}))

        if len(orange_bands) == 1:
            obox = orange_bands[0]
            ocy = obox[1] + obox[3] / 2.0
            replaced = False
            for idx, (exist_cy, entry) in enumerate(merged):
                if abs(ocy - exist_cy) < max(36.0, obox[3] * 0.5):
                    merged[idx] = (ocy, {**entry, "kind": "null", "box": obox, "orange": True})
                    replaced = True
                    break
            if not replaced:
                merged.append((ocy, {"kind": "null", "box": obox, "orange": True}))

        # 模板不足 2 行，或橙框预览压暗其余行导致漏检时，用左侧正文 OCR 行分箱补齐缺失行。
        need_ocr_fill = len(merged) < 2 or (bool(orange_bands) and len(merged) < 3)
        if need_ocr_fill:
            has_upper = True
            if orange_bands:
                has_upper = any(cy < 750 for cy, _ in merged) or _has_upper_option_slot(image)
            ocr_hits = _run_ocr_results(context, image, [40, 640, 440, 320], log_label=label)
            clusters: list[tuple[float, list[tuple[int, int, int, int]]]] = []
            for item in ocr_hits:
                text = (getattr(item, "text", "") or "").strip()
                b = _box_tuple(getattr(item, "box", None))
                if not text or b is None or b[3] < 12 or "トラブル追加" in text:
                    continue
                cy = b[1] + b[3] / 2.0
                # 2 选项橙框预览时上方空槽显示效果面板文案，不得误识别为第 3 行按钮。
                if orange_bands and not has_upper and cy < 750:
                    continue
                placed = False
                for idx, (cluster_cy, boxes) in enumerate(clusters):
                    if abs(cy - cluster_cy) <= 42.0:
                        boxes.append(b)
                        clusters[idx] = (sum(x[1] + x[3] / 2.0 for x in boxes) / len(boxes), boxes)
                        placed = True
                        break
                if not placed:
                    clusters.append((cy, [b]))
            for cluster_cy, _ in clusters:
                if any(abs(cluster_cy - exist_cy) < 55.0 for exist_cy, _ in merged):
                    continue
                if orange_bands and merged and not any(75.0 <= abs(cluster_cy - exist_cy) <= 135.0 for exist_cy, _ in merged):
                    continue
                top = max(640, min(880, int(round(cluster_cy - 40))))
                merged.append((cluster_cy, {"kind": "ocr", "box": (53, top, 614, 80)}))

        merged.sort(key=lambda item: item[0])
        rows = [entry for _, entry in merged]
        for row in rows:
            row["orange"] = bool(row.get("orange") or _is_row_orange_selected(image, row["box"]))
        return rows

    def _is_outing_header_visible(self, context: Context, image) -> bool:
        return bool(
            _run_ocr_results(
                context,
                image,
                self.OUTING_HEADER_ROI,
                self.OUTING_HEADER_EXPECTED,
                log_label=self.LOG_LABEL,
            )
        )

    def _read_outing_health(self, context: Context, image, *, log_label: str = "HIF外出") -> Optional[tuple[int, int]]:
        for roi in self.OUTING_HEALTH_ROIS:
            results = _run_ocr_results(context, image, roi, log_label=log_label)
            if not results:
                continue
            ordered = sorted(
                (item for item in results if _box_tuple(getattr(item, "box", None)) is not None),
                key=lambda item: (item.box[1], item.box[0]),
            )
            joined = "".join(_compact_ocr(getattr(item, "text", "")) for item in ordered)
            match = re.search(r"(?<!\d)(\d{1,3})/(\d{1,3})(?!\d)", joined)
            if match:
                cur_val, max_val = int(match.group(1)), int(match.group(2))
                if 0 <= cur_val <= max_val <= 200 and max_val > 0:
                    return cur_val, max_val
        return None

    def _read_outing_points(self, context: Context, image, *, log_label: str = "HIF外出") -> Optional[int]:
        for roi in self.OUTING_POINTS_ROIS:
            results = _run_ocr_results(context, image, roi, log_label=log_label)
            if not results:
                continue
            ordered = sorted(
                (item for item in results if _box_tuple(getattr(item, "box", None)) is not None),
                key=lambda item: (item.box[1], item.box[0]),
            )
            joined = "".join(_compact_ocr(getattr(item, "text", "")) for item in ordered)
            match = re.search(r"[Pp]?(\d{1,5}|\d{1,2}(?:,\d{3})+)(?!\d)", joined)
            if match:
                val = int(match.group(1).replace(",", ""))
                if 0 <= val <= 99999:
                    return val
        return None

    def _read_outing_preview(
        self,
        context: Context,
        image,
        index: int,
        badge: str,
        health: Optional[tuple[int, int]],
        first_top: int,
        *,
        row_negative: bool = False,
        log_label: str = "HIF外出",
    ) -> Optional[OutingOffer]:
        """读取自适应 2/3 行外出效果面板与顶部 HUD 增减量，返回结构化 OutingOffer。"""
        bottom = int(first_top) - 26
        panel_height = max(60, int(first_top) + 10 - 385)
        words = sorted(
            (
                item for item in _run_ocr_results(context, image, [36, 385, 656, panel_height], log_label=log_label)
                if _box_tuple(getattr(item, "box", None)) is not None
            ),
            key=lambda item: (item.box[1], item.box[0]),
        )
        changes = sorted(
            (
                item for item in _run_ocr_results(context, image, self.OUTING_HUD_DELTA_ROI, log_label=log_label)
                if _box_tuple(getattr(item, "box", None)) is not None
            ),
            key=lambda item: (item.box[1], item.box[0]),
        )
        delta = 0
        merged_badge = badge
        for row in changes:
            text = _compact_ocr(getattr(row, "text", ""))
            if row.box[1] < 98 and re.fullmatch(r"\+\d{1,3}", text):
                delta = int(text[1:])
            elif row.box[1] >= 98 and _parse_outing_cost(text):
                hud_cost = _parse_outing_cost(text)
                badge_cost = _parse_outing_cost(merged_badge)
                if badge_cost and hud_cost != badge_cost:
                    return None
                merged_badge = text + merged_badge
        panel_text = "".join(getattr(row, "text", "") or "" for row in words if row.box[1] < bottom)
        return _parse_outing_offer(index, merged_badge, panel_text, delta, health, row_negative=row_negative)

    def _observe_orange_state(
        self,
        context: Context,
        expected_boxes: list[tuple[int, int, int, int]],
        expected_labels: list[str],
        *,
        log_label: Optional[str] = None,
    ) -> Optional[tuple[object, list[tuple[int, int, int, int]], Optional[int]]]:
        """截新鲜帧并校验外出选项几何与标题稳定，返回 (image, fresh_boxes, selected_idx)；多橙行/离页返回 None。"""
        label = log_label or self.LOG_LABEL
        common.check_stop(context)
        fresh_image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        if self._handle_stamina_full_popup(context, fresh_image, log_label=label):
            return None
        if len(_detect_orange_option_bands(fresh_image)) > 1:
            return None
        fresh_rows = self._detect_option_rows(context, fresh_image, log_label=label)
        if len(fresh_rows) != len(expected_boxes):
            return None
        fresh_boxes = [row["box"] for row in fresh_rows]
        if any(abs(a[1] - b[1]) > 8 for a, b in zip(expected_boxes, fresh_boxes)):
            return None
        selected_indices = [idx for idx, row in enumerate(fresh_rows) if row.get("orange")]
        if len(selected_indices) > 1:
            return None
        name_hits = _run_ocr_results(context, fresh_image, [68, 640, 420, 320], log_label=label)
        for (_, y, _, h), old_label in zip(fresh_boxes, expected_labels):
            if not old_label:
                continue
            cur_label = "".join(
                _compact_ocr(getattr(item, "text", ""))
                for item in name_hits
                if (b := _box_tuple(getattr(item, "box", None))) is not None
                and abs(b[1] + b[3] / 2.0 - (y + h / 2.0)) <= 24
            )
            if cur_label and cur_label != old_label:
                return None
        return fresh_image, fresh_boxes, (selected_indices[0] if selected_indices else None)

    def _run_outing_preview_flow(
        self,
        context: Context,
        image,
        rows: list[dict],
        *,
        already_selected_idx: Optional[int],
    ) -> bool:
        """外出（已确认 おでかけ 标题）单点橙框预览比价 + 已选橙框续接：择优并二次核验后第 2 击确认。"""
        outing_label = "HIF外出"
        boxes = [row["box"] for row in rows]
        health = self._read_outing_health(context, image, log_label=outing_label)
        points = self._read_outing_points(context, image, log_label=outing_label)
        low_health = bool(health and (health[0] < 8 or health[0] < health[1] * 0.2))

        name_hits = sorted(
            (
                item for item in _run_ocr_results(context, image, [68, 640, 420, 320], log_label=outing_label)
                if _box_tuple(getattr(item, "box", None)) is not None
            ),
            key=lambda item: (item.box[1], item.box[0]),
        )
        labels = [
            "".join(
                _compact_ocr(getattr(item, "text", ""))
                for item in name_hits
                if abs(item.box[1] + item.box[3] / 2.0 - (box[1] + box[3] / 2.0)) <= 24
            )
            for box in boxes
        ]
        hint_hits = sorted(
            (
                item for item in _run_ocr_results(context, image, self.OUTING_BADGE_ROI, log_label=outing_label)
                if _box_tuple(getattr(item, "box", None)) is not None
            ),
            key=lambda item: (item.box[1], item.box[0]),
        )
        badges = [
            "".join(
                _compact_ocr(getattr(item, "text", ""))
                for item in hint_hits
                if abs(item.box[1] + item.box[3] / 2.0 - box[1]) <= 27
            )
            for box in boxes
        ]
        row_negatives = [
            bool(row.get("negative") or self.NEGATIVE_RE.search(badges[i] + labels[i]))
            for i, row in enumerate(rows)
        ]

        cur_image = image
        selected = already_selected_idx

        def affordable(cost: int) -> bool:
            return cost == 0 or (points is not None and cost <= points)

        def reveal(target_idx: int) -> bool:
            nonlocal cur_image, boxes, selected
            if selected == target_idx:
                return True
            cx, cy = _box_center(boxes[target_idx])
            if not common.click_running(context, cx, cy, delay=self.PREVIEW_CLICK_DELAY):
                common.check_stop(context)
                return False
            obs = self._observe_orange_state(context, boxes, labels, log_label=outing_label)
            if obs is None:
                # 切行淡入偶发双橙行重叠帧，等待 0.15s 复观察一次避免误退。
                if not common.wait_running(context, self.PREVIEW_SETTLE_DELAY):
                    raise common.HifTaskStopped()
                obs = self._observe_orange_state(context, boxes, labels, log_label=outing_label)
                if obs is None:
                    return False
            cur_image, boxes, selected = obs
            if selected != target_idx:
                # 防止延迟高亮归属上一选项，只等待复观察而不盲目连点误提交。
                if not common.wait_running(context, self.PREVIEW_SETTLE_DELAY):
                    raise common.HifTaskStopped()
                obs = self._observe_orange_state(context, boxes, labels, log_label=outing_label)
                if obs is None:
                    return False
                cur_image, boxes, selected = obs
            return True

        # 重入时已处于橙色选中态的选项优先读取，零点击纳入比价避免误提交。
        order = sorted(range(len(boxes)), key=lambda i: (i != selected, i))
        offers: list[OutingOffer] = []
        for idx in order:
            common.check_stop(context)
            label_cost_match = re.search(r"(\d{1,4})[Pp]消費", labels[idx])
            badge_cost = _parse_outing_cost(badges[idx]) or (int(label_cost_match.group(1)) if label_cost_match else 0)
            if not affordable(badge_cost) or self.UNAVAILABLE_RE.search(badges[idx] + labels[idx]):
                if badge_cost > 0 and points is None:
                    logger.info(f"HIF外出: 第{idx + 1}项需 {badge_cost}P，未能识别当前P点，保守跳过")
                elif badge_cost > 0 and not affordable(badge_cost):
                    logger.info(f"HIF外出: 第{idx + 1}项需 {badge_cost}P（当前 {points}P），P点不足，跳过")
                else:
                    logger.info(f"HIF外出: 第{idx + 1}项不可选，跳过")
                continue
            if not reveal(idx):
                if not self._is_options_page_visible(context, cur_image, log_label=outing_label):
                    return True
                return True
            if selected != idx:
                continue
            offer = self._read_outing_preview(
                context,
                cur_image,
                idx,
                badges[idx],
                health,
                boxes[0][1],
                row_negative=row_negatives[idx],
                log_label=outing_label,
            )
            if offer is not None and affordable(offer.cost):
                offers.append(offer)
                logger.info(f"HIF外出: 预览第{idx + 1}项（{offer.summary()}）")
            elif offer is None:
                logger.info(f"HIF外出: 预览第{idx + 1}项收益未识别，跳过")
            elif points is None:
                logger.info(f"HIF外出: 第{idx + 1}项需 {offer.cost}P，未能识别当前P点，保守跳过")
            else:
                logger.info(f"HIF外出: 第{idx + 1}项需 {offer.cost}P（当前 {points}P），P点不足，跳过")

        if not offers:
            logger.warning("HIF外出: 未确认可用外出奖励，等待重新识别")
            return True

        best = max(offers, key=lambda item: item.rank(low_health))
        obs = self._observe_orange_state(context, boxes, labels, log_label=outing_label)
        if obs is None:
            return True
        cur_image, boxes, selected = obs
        if not reveal(best.index) or selected != best.index:
            logger.warning(f"HIF外出: 未确认第{best.index + 1}项已选中，等待重新识别")
            return True

        verified = self._read_outing_preview(
            context,
            cur_image,
            best.index,
            badges[best.index],
            health,
            boxes[0][1],
            row_negative=row_negatives[best.index],
            log_label=outing_label,
        )
        if verified != best:
            logger.warning("HIF外出: 确认前外出奖励预览发生变化，暂不提交并等待重新识别")
            return True

        cx, cy = _box_center(boxes[best.index])
        logger.debug(
            f"HIF外出详情: 比价择优第{best.index + 1}项 @ ({cx}, {cy})（{best.summary()}，low_health={low_health}）"
        )
        low_hp_note = "，低体力优先回体" if (low_health and best.heal > 0) else ""
        logger.info(f"HIF外出: 选择第{best.index + 1}项（{best.summary()}{low_hp_note}）")
        if not common.click_running(context, cx, cy, delay=self.CLICK_DELAY):
            common.check_stop(context)
            return False
        after_commit = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        self._handle_stamina_full_popup(context, after_commit, log_label=outing_label)
        anchor = labels[best.index][:12]
        self._wait_options_closed(context, had_template_rows=True, ocr_anchor=anchor, log_label=outing_label)
        return True

    def _annotate_rows(self, context: Context, image, rows: list[dict]) -> tuple[list[dict], bool]:
        """对每个选项行做 OCR 文案、右上角トラブル徽标与视觉灰态检测。"""
        badge_results = _run_ocr_results(
            context, image, self.TROUBLE_BADGE_ROI, r"トラブル|眠気", log_label=self.LOG_LABEL
        )
        badge_centers = [
            _box_center(b)[1]
            for item in badge_results
            if (b := _box_tuple(getattr(item, "box", None))) is not None
        ]

        frame = _norm_frame(image)
        row_luma: list[Optional[tuple[float, float]]] = []
        for row in rows:
            box = row["box"]
            text = _run_ocr_text(context, image, list(box), log_label=self.LOG_LABEL)
            # 右上角トラブル追加徽标位于选项框顶边附近，归属至紧邻其下的选项行。
            has_badge = any(abs(by - box[1]) <= 28 for by in badge_centers)
            row["text"] = text
            row["negative"] = bool(has_badge or self.NEGATIVE_RE.search(text or ""))
            row["dimmed"] = bool(self.UNAVAILABLE_RE.search(text or ""))

            luma_info = None
            if frame is not None:
                x, y, w, h = box
                x0, x1 = max(0, x + 60), min(720, x + w - 60)
                y0, y1 = max(0, y + 12), min(1280, y + h - 12)
                patch = frame[y0:y1, x0:x1]
                if getattr(patch, "size", 0) > 0 and float(patch.std()) >= 2.0:
                    mean_luma = float(patch.mean())
                    bright_ratio = float((patch.max(axis=2) > 200).mean())
                    luma_info = (mean_luma, bright_ratio)
            row_luma.append(luma_info)

        has_orange_row = any(r.get("orange") for r in rows)
        valid_lumas = [info[0] for info in row_luma if info is not None]
        visual_checked = bool(valid_lumas) and not has_orange_row
        # 预览态存在已选橙行时，未选半透明横条叠在暗背景上易掉亮度，跳过亮度置灰误判并仅依文案不可选判断。
        if not has_orange_row:
            max_luma = max(valid_lumas) if valid_lumas else 0.0
            for row, info in zip(rows, row_luma):
                if info is None:
                    continue
                mean_luma, bright_ratio = info
                if (mean_luma < 150.0 and bright_ratio < 0.20) or (
                    max_luma >= 180.0 and (max_luma - mean_luma) >= 30.0 and mean_luma < 175.0
                ):
                    row["dimmed"] = True
        return rows, visual_checked

    @staticmethod
    def _pick_row_index(rows: list[dict], *, visual_checked: bool) -> int:
        selectable = [idx for idx, row in enumerate(rows) if not row["dimmed"] and not row["negative"]]
        if not selectable:
            non_dimmed = [idx for idx, row in enumerate(rows) if not row["dimmed"]]
            return non_dimmed[-1] if non_dimmed else len(rows) - 1
        # 全为无属性底板且无文本/灰态/负面区分时，保守选最底行防止灰项卡死（对齐上游 HIF 经验）。
        if (
            len(selectable) == len(rows) > 1
            and not any(row["text"].strip() for row in rows)
            and all(row["kind"] == "null" for row in rows)
        ):
            return selectable[-1]
        if len(selectable) == len(rows) > 1 and not visual_checked and not any(row["text"].strip() for row in rows):
            return selectable[-1]
        return selectable[0]

    def _handle_stamina_full_popup(self, context: Context, image, *, log_label: Optional[str] = None) -> bool:
        """检测并确认「体力最大」满体力弹窗（优先走节点识别，回退直接 OCR + choose.png）。"""
        label = log_label or self.LOG_LABEL
        if image is None or common._hif_stopping(context):
            return False
        try:
            reco = context.run_recognition(_STAMINA_FULL_NODE, image)
            if reco and getattr(reco, "hit", False) and _box_tuple(getattr(reco, "box", None)) is not None:
                pos = _box_center(reco.box)
                logger.debug(f"{label}: 满体力弹窗节点确认 @ {pos}")
                logger.info(f"{label}: 检测到满体力提示，点击确认")
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                common.check_stop(context)
                return True
        except Exception:  # pylint: disable=broad-except
            pass

        if not _run_ocr_results(
            context, image, _STAMINA_FULL_TEXT_ROI, _STAMINA_FULL_TEXT_EXPECTED, log_label=label
        ):
            return False
        revert_boxes = _find_revert_boxes(context, image, log_label=label)
        tpl_hits = _run_template_results(
            context,
            image,
            _STAMINA_FULL_BTN_TEMPLATE,
            _STAMINA_FULL_BTN_ROI,
            threshold=0.8,
            log_label=label,
        )
        valid_tpl = [
            item for item in tpl_hits
            if not _overlaps_any_revert(getattr(item, "box", None), revert_boxes)
        ]
        if valid_tpl:
            best = max(valid_tpl, key=lambda item: getattr(item, "score", 0.0) or 0.0)
            pos = _box_center(best.box)
            logger.debug(f"{label}: 满体力弹窗模板确认 @ {pos}")
            logger.info(f"{label}: 检测到满体力提示，点击确认")
            common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            return True

        ocr_hits = _run_ocr_results(
            context, image, _STAMINA_FULL_BTN_ROI, _STAMINA_FULL_BTN_EXPECTED, log_label=label
        )
        for item in ocr_hits:
            box = getattr(item, "box", None)
            if _box_tuple(box) is not None and not _overlaps_any_revert(box, revert_boxes):
                pos = _box_center(box)
                logger.debug(f"{label}: 满体力弹窗OCR确认 @ {pos}")
                logger.info(f"{label}: 检测到满体力提示，点击确认")
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                common.check_stop(context)
                return True
        return False

    def _is_options_page_visible(
        self, context: Context, image, *, ocr_anchor: str = "", log_label: Optional[str] = None
    ) -> bool:
        label = log_label or self.LOG_LABEL
        for _, tpl in self.OPTIONS_TEMPLATES:
            if _run_template_results(
                context,
                image,
                tpl,
                self.OPTIONS_ROI,
                threshold=self.TEMPLATE_FALLBACK_THRESHOLD,
                green_mask=True,
                log_label=label,
            ):
                return True
        if len(_detect_orange_option_bands(image)) == 1:
            return True
        if ocr_anchor:
            text = _run_ocr_text(context, image, [40, 640, 640, 320], log_label=label)
            return ocr_anchor in text
        return False

    def _click_and_confirm_row(
        self,
        context: Context,
        box: tuple[int, int, int, int],
        *,
        had_template_rows: bool,
        ocr_anchor: str = "",
        already_selected: bool = False,
    ) -> bool:
        cx, cy = _box_center(box)
        if not common.click_running(context, cx, cy, delay=self.CLICK_DELAY):
            common.check_stop(context)
            return False
        after_first = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        if self._handle_stamina_full_popup(context, after_first):
            return True
        # 重入时目标行已处于橙色选中态：首击即提交，不再重复盲点第二下。
        if already_selected:
            return True
        # 首击选中后单行白底模板可能变橙失效；仅在非空 ocr_anchor 与模板均已消失时才允许早退。
        if had_template_rows and ocr_anchor and not self._is_options_page_visible(
            context, after_first, ocr_anchor=ocr_anchor
        ):
            return True
        if not common.click_running(context, cx, cy, delay=self.CLICK_DELAY):
            common.check_stop(context)
            return False
        after_second = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        self._handle_stamina_full_popup(context, after_second)
        return True

    def _wait_options_closed(
        self, context: Context, *, had_template_rows: bool, ocr_anchor: str = "", log_label: Optional[str] = None
    ) -> bool:
        label = log_label or self.LOG_LABEL
        deadline = time.monotonic() + self.PAGE_CLOSE_TIMEOUT
        closed_count = 0
        while time.monotonic() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if self._handle_stamina_full_popup(context, image, log_label=label):
                closed_count = 0
                continue
            if not self._is_options_page_visible(context, image, ocr_anchor=ocr_anchor, log_label=label):
                closed_count += 1
                if closed_count >= self.CLOSE_STABLE_COUNT:
                    return True
            else:
                closed_count = 0
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        return False

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)

        rows = self._detect_option_rows(context, image)
        if not rows:
            logger.warning(f"{self.LOG_LABEL}: 暂未检测到可选项，等待重新识别")
            return True
        had_template_rows = any(row["kind"] != "ocr" for row in rows)
        is_neutral_multi = len(rows) in (2, 3) and all(row["kind"] in ("null", "ocr") for row in rows)
        orange_indices = [idx for idx, row in enumerate(rows) if row.get("orange")]
        if len(orange_indices) > 1:
            logger.warning(f"{self.LOG_LABEL}: 选项页面仍在切换，等待重新识别")
            return True
        selected_idx = orange_indices[0] if orange_indices else None

        # 仅在确认外出标题（おでかけ/お出かけ）时进入外出橙框预览比价；非外出事件绝不误入外出比价。
        if is_neutral_multi and self._is_outing_header_visible(context, image):
            return self._run_outing_preview_flow(
                context,
                image,
                rows,
                already_selected_idx=selected_idx,
            )

        rows, visual_checked = self._annotate_rows(context, image, rows)
        chosen_idx = self._pick_row_index(rows, visual_checked=visual_checked)
        chosen = rows[chosen_idx]
        anchor = (chosen["text"] or "").strip()[:12]
        already_selected = selected_idx is not None and chosen_idx == selected_idx
        logger.debug(
            f"{self.LOG_LABEL}: 共{len(rows)}行，选择第{chosen_idx + 1}行 @ {_box_center(chosen['box'])}"
            f"（dim={chosen['dimmed']} neg={chosen['negative']} orange={already_selected} text={chosen['text'][:24]!r}）"
        )
        preview = (chosen["text"] or "").strip()[:20]
        preview_part = f"「{preview}」" if preview else ""
        logger.info(f"{self.LOG_LABEL}: 选择第{chosen_idx + 1}/{len(rows)}项{preview_part}")
        if not self._click_and_confirm_row(
            context,
            chosen["box"],
            had_template_rows=had_template_rows,
            ocr_anchor=anchor,
            already_selected=already_selected,
        ):
            return False
        if self._wait_options_closed(context, had_template_rows=had_template_rows, ocr_anchor=anchor):
            return True

        # 若所选上方行因灰态未生效导致页面未离开，保守尝试最底非负面行（或最底行）自愈。
        fallback_indices = [i for i in range(len(rows) - 1, -1, -1) if i != chosen_idx and not rows[i]["negative"]]
        fallback_idx = fallback_indices[0] if fallback_indices else (len(rows) - 1 if chosen_idx != len(rows) - 1 else None)
        if fallback_idx is not None:
            fb_row = rows[fallback_idx]
            fb_anchor = (fb_row["text"] or "").strip()[:12]
            logger.debug(
                f"{self.LOG_LABEL}: 原选项未离开页面，改选第{fallback_idx + 1}行 @ {_box_center(fb_row['box'])}"
            )
            logger.warning(f"{self.LOG_LABEL}: 原选项未生效，改选第{fallback_idx + 1}项")
            if not self._click_and_confirm_row(context, fb_row["box"], had_template_rows=had_template_rows, ocr_anchor=fb_anchor):
                return False
            self._wait_options_closed(context, had_template_rows=had_template_rows, ocr_anchor=fb_anchor)
        return True


@AgentServer.custom_action("ProduceHIFSupportOKAuto")
@_hif_date_interrupt
class ProduceHIFSupportOKAuto(CustomAction):
    """サポートイベント効果 弹窗确认：排除戻す禁区后优先识别真实 OK/確認/閉じる/次へ，安全回退居中坐标。"""

    LOG_LABEL = "HIF支援事件"
    REVERT_ROI = list(REVERT_ROI)
    BUTTON_ROI = [180, 1080, 360, 160]
    RIGHT_BUTTON_ROI = [340, 1080, 340, 160]
    BUTTON_OCR_EXPECTED = r"OK|確認|閉じる|次[へヘ入]"
    BUTTON_TEMPLATES = ("produce/ok.png", "hif/produce/ok_1.png")
    BUTTON_THRESHOLD = 0.7
    FALLBACK_POS = (360, 1160)
    CLICK_DELAY = 0.4

    def _find_safe_button(self, context: Context, image, revert_boxes: list[tuple[int, int, int, int]]) -> Optional[tuple[int, int]]:
        # 检测到「戻す」双按钮底栏时仅扫右半屏正向区，避免命中左侧戻す本体。
        search_rois = [self.RIGHT_BUTTON_ROI] if revert_boxes else [self.BUTTON_ROI]

        for roi in search_rois:
            ocr_hits = _run_ocr_results(context, image, roi, self.BUTTON_OCR_EXPECTED, log_label=self.LOG_LABEL)
            valid_ocr = [
                item for item in ocr_hits
                if not re.search(REVERT_EXPECTED, getattr(item, "text", "") or "")
                and _is_outside_revert_zone(getattr(item, "box", None), revert_boxes)
            ]
            if valid_ocr:
                best = max(valid_ocr, key=lambda item: (getattr(item, "score", 0.0) or 0.0, item.box[0]))
                return _box_center(best.box)

        for roi in search_rois:
            tpl_hits = []
            for tpl in self.BUTTON_TEMPLATES:
                tpl_hits.extend(
                    _run_template_results(
                        context, image, tpl, roi, threshold=self.BUTTON_THRESHOLD, log_label=self.LOG_LABEL
                    )
                )
            valid_tpl = [
                item for item in tpl_hits
                if _is_outside_revert_zone(getattr(item, "box", None), revert_boxes)
            ]
            if valid_tpl:
                best = max(valid_tpl, key=lambda item: (getattr(item, "score", 0.0) or 0.0, item.box[0]))
                return _box_center(best.box)
        return None

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)

        revert_boxes = _find_revert_boxes(context, image, roi=self.REVERT_ROI, log_label=self.LOG_LABEL)
        pos = self._find_safe_button(context, image, revert_boxes)
        if pos is not None:
            logger.debug(f"{self.LOG_LABEL}: 点击确认按钮 @ {pos}")
            common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            return True

        # 画面存在「戻す」双钮布局时无居中按钮，未定位到右侧正向钮一律拒绝盲点回退。
        if revert_boxes:
            logger.debug(f"{self.LOG_LABEL}: 画面含戻す禁区({revert_boxes})且未识到右侧正向钮，拒绝回退盲点")
            logger.error(
                f"{self.LOG_LABEL}: 页面包含「戻す」且未找到右侧确认按钮，"
                "将安全停止任务并保留当前培育现场，请手动处理"
            )
            return False

        logger.debug(f"{self.LOG_LABEL}: 未识别实体按钮，使用默认位置 @ {self.FALLBACK_POS}")
        common.click_running(context, self.FALLBACK_POS[0], self.FALLBACK_POS[1], delay=self.CLICK_DELAY)
        common.check_stop(context)
        return True


@AgentServer.custom_action("ProduceHIFRevertSafeConfirmAuto")
@_hif_date_interrupt
class ProduceHIFRevertSafeConfirmAuto(CustomAction):
    """含「戻す」撤销按钮的随机强化/随机基本卡チェンジ结果确认页：严格避开戻す禁区，仅点正向确认并等待离页。"""

    LOG_LABEL = "HIF事件确认"
    REVERT_ROI = list(REVERT_ROI)
    CONFIRM_ROI = [280, 1040, 420, 180]
    CONFIRM_OCR_EXPECTED = r"OK|決定|閉じる|次[へヘ入]"
    CONFIRM_TEMPLATES = ("produce/ok.png", "hif/produce/ok_1.png", "hif/produce/decide.png")
    CONFIRM_THRESHOLD = 0.7
    CLICK_DELAY = 0.5
    PAGE_CLOSE_TIMEOUT = 5.0
    CLOSE_STABLE_COUNT = 2
    POLL_INTERVAL = 0.25

    @staticmethod
    def _is_outside_revert_zone(box, revert_boxes: list[tuple[int, int, int, int]]) -> bool:
        return _is_outside_revert_zone(box, revert_boxes)

    def _find_positive_confirm(
        self, context: Context, image, revert_boxes: list[tuple[int, int, int, int]]
    ) -> Optional[tuple[int, int]]:
        ocr_hits = _run_ocr_results(
            context, image, self.CONFIRM_ROI, self.CONFIRM_OCR_EXPECTED, log_label=self.LOG_LABEL
        )
        valid_ocr = [
            item for item in ocr_hits
            if not re.search(REVERT_EXPECTED, getattr(item, "text", "") or "")
            and self._is_outside_revert_zone(getattr(item, "box", None), revert_boxes)
        ]
        if valid_ocr:
            best = max(valid_ocr, key=lambda item: (item.box[0], getattr(item, "score", 0.0) or 0.0))
            return _box_center(best.box)

        tpl_hits = []
        for tpl in self.CONFIRM_TEMPLATES:
            tpl_hits.extend(
                _run_template_results(
                    context, image, tpl, self.CONFIRM_ROI, threshold=self.CONFIRM_THRESHOLD, log_label=self.LOG_LABEL
                )
            )
        valid_tpl = [
            item for item in tpl_hits
            if self._is_outside_revert_zone(getattr(item, "box", None), revert_boxes)
        ]
        if valid_tpl:
            best = max(valid_tpl, key=lambda item: (getattr(item, "score", 0.0) or 0.0, item.box[0]))
            return _box_center(best.box)
        return None

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)

        revert_boxes = _find_revert_boxes(context, image, roi=self.REVERT_ROI, log_label=self.LOG_LABEL)
        pos = self._find_positive_confirm(context, image, revert_boxes)
        if pos is None:
            logger.debug(f"{self.LOG_LABEL}: 禁区外未定位到正向确认按钮（revert={revert_boxes}），拒绝盲点")
            logger.error(
                f"{self.LOG_LABEL}: 未能安全定位确认按钮（避开「戻す」），"
                "将安全停止任务并保留当前培育现场，请手动处理"
            )
            return False

        logger.debug(f"{self.LOG_LABEL}: 避开戻す禁区({revert_boxes})，点击正向确认 @ {pos}")
        logger.info(f"{self.LOG_LABEL}: 确认当前结果（避开「戻す」）")
        common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
        common.check_stop(context)

        deadline = time.monotonic() + self.PAGE_CLOSE_TIMEOUT
        retry_at = time.monotonic() + 2.5
        retried = False
        closed_count = 0
        while time.monotonic() < deadline:
            common.check_stop(context)
            frame = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            cur_reverts = _find_revert_boxes(context, frame, roi=self.REVERT_ROI, log_label=self.LOG_LABEL)
            if not cur_reverts:
                closed_count += 1
                if closed_count >= self.CLOSE_STABLE_COUNT:
                    return True
            else:
                closed_count = 0
                if not retried and time.monotonic() >= retry_at:
                    retried = True
                    retry_pos = self._find_positive_confirm(context, frame, cur_reverts)
                    if retry_pos is not None:
                        logger.debug(f"{self.LOG_LABEL}: 仍停留含戻す页，补点一次正向确认 @ {retry_pos}")
                        logger.info(f"{self.LOG_LABEL}: 页面未关闭，再次点击确认")
                        common.click_running(context, retry_pos[0], retry_pos[1], delay=self.CLICK_DELAY)
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        logger.error(
            f"{self.LOG_LABEL}: 已点击确认但页面超时未关闭，"
            "将安全停止任务并保留当前培育现场，请在游戏内确认结果"
        )
        return False


@AgentServer.custom_action("ProduceHIF__ProduceHIFCardOverlayDismissAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFCardOverlayDismissAuto(CustomAction):
    """卡片结果浮层统一离场：默认避卡点击 (120, 320)；开启对应开关且见右上角「戻す」时先撤回再离场。"""

    LOG_LABEL = "HIF卡片结果"
    CHANGE_RESULT_NODE = "ProduceHIF__ProduceChangeResult"
    MID_OVERLAY_NODE = "ProduceHIF__ProduceHIFMidOverlayTap"
    CARD_OVERLAY_REVERT_ROI = [480, 420, 190, 110]
    CARD_OVERLAY_REVERT_EXPECTED = r"戻す|もどす"
    CARD_OVERLAY_REVERT_MIN_SCORE = 0.8
    SAFE_DISMISS_POS = (120, 320)
    UPGRADE_TEXT_ROI = [65, 920, 585, 140]
    UPGRADE_TEXT_EXPECTED = r"を強化(?:しました|されました)"
    REVERTED_TEXT_EXPECTED = r"を戻しました"
    DISMISS_DELAY = 0.3
    REVERT_CLICK_DELAY = 0.5
    POST_REVERT_DISMISS_DELAY = 0.4
    REVERT_WAIT_TIMEOUT = 2.5
    REVERT_RETRY_AFTER = 1.2
    REVERT_POLL_INTERVAL = 0.3

    @staticmethod
    def _load_revert_flags(context: Context) -> tuple[bool, bool]:
        profession = _load_profession(context)
        view = common._safe_profession_view(
            profession,
            legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
            default_legacy_name="cards_priority.json",
        )
        if not isinstance(view, dict):
            return False, False
        schedule = view.get("schedule") or {}
        if not isinstance(schedule, dict):
            return False, False
        return (
            bool(schedule.get("revert_random_upgrade", False)),
            bool(schedule.get("revert_random_change", False)),
        )

    def _dismiss_safe(self, context: Context, *, delay: Optional[float] = None) -> bool:
        common.click_running(
            context,
            self.SAFE_DISMISS_POS[0],
            self.SAFE_DISMISS_POS[1],
            delay=self.DISMISS_DELAY if delay is None else delay,
        )
        common.check_stop(context)
        return True

    def _read_bottom_overlay_text(self, context: Context, image) -> str:
        results = _run_ocr_results(
            context,
            image,
            self.UPGRADE_TEXT_ROI,
            r"[^\n]+",
            log_label=self.LOG_LABEL,
        )
        if not results:
            return ""
        indexed = []
        for idx, item in enumerate(results):
            box = _box_tuple(getattr(item, "box", None))
            order = (box[1], box[0], idx) if box is not None else (10**9, 10**9, idx)
            indexed.append((order, _compact_ocr(getattr(item, "text", "") or "")))
        indexed.sort(key=lambda pair: pair[0])
        return "".join(text for _, text in indexed)

    def _find_top_right_revert(self, context: Context, image) -> Optional[tuple[int, int]]:
        hits = _run_ocr_results(
            context,
            image,
            self.CARD_OVERLAY_REVERT_ROI,
            self.CARD_OVERLAY_REVERT_EXPECTED,
            log_label=self.LOG_LABEL,
        )
        valid = []
        for item in hits:
            score = getattr(item, "score", 1.0)
            if score is not None and float(score) < self.CARD_OVERLAY_REVERT_MIN_SCORE:
                continue
            box = _box_tuple(getattr(item, "box", None))
            if box is None or not _point_in_box(_box_center(box), self.CARD_OVERLAY_REVERT_ROI):
                continue
            text = getattr(item, "text", None)
            if text is not None and not re.search(self.CARD_OVERLAY_REVERT_EXPECTED, _compact_ocr(text)):
                continue
            valid.append((float(score) if score is not None else 1.0, box))
        if not valid:
            return None
        valid.sort(key=lambda pair: pair[0], reverse=True)
        return _box_center(valid[0][1])

    def _has_reverted_text(self, context: Context, image) -> bool:
        return bool(re.search(self.REVERTED_TEXT_EXPECTED, self._read_bottom_overlay_text(context, image)))

    def _execute_revert(self, context: Context, revert_pos: tuple[int, int], *, source_label: str) -> bool:
        logger.debug(f"{self.LOG_LABEL}: {source_label}命中右上角戻す @ {revert_pos}，自动撤回")
        logger.info(f"{self.LOG_LABEL}: 按策略撤回{source_label}（点击「戻す」）")
        common.click_running(context, revert_pos[0], revert_pos[1], delay=self.REVERT_CLICK_DELAY)
        common.check_stop(context)

        started = time.monotonic()
        elapsed_logical = 0.0
        retried = False
        while True:
            common.check_stop(context)
            frame = common._hif_nonbattle_screencap(context)
            common.check_stop(context)

            if frame is not None:
                cur_revert = self._find_top_right_revert(context, frame)
                if cur_revert is None or self._has_reverted_text(context, frame):
                    logger.debug(f"{self.LOG_LABEL}: 撤回完成，点击安全空白区 {self.SAFE_DISMISS_POS} 离场")
                    return self._dismiss_safe(context, delay=self.POST_REVERT_DISMISS_DELAY)
            else:
                cur_revert = None

            elapsed = max(time.monotonic() - started, elapsed_logical)
            if not retried and cur_revert is not None and elapsed + 1e-9 >= self.REVERT_RETRY_AFTER:
                retried = True
                logger.debug(f"{self.LOG_LABEL}: 戻す仍在场，补点一次 @ {cur_revert}")
                common.click_running(context, cur_revert[0], cur_revert[1], delay=self.REVERT_CLICK_DELAY)
                common.check_stop(context)
                elapsed_logical += self.REVERT_CLICK_DELAY
                continue

            if elapsed + 1e-9 >= self.REVERT_WAIT_TIMEOUT:
                break

            step_wait = min(self.REVERT_POLL_INTERVAL, max(0.0, self.REVERT_WAIT_TIMEOUT - elapsed))
            if step_wait <= 0.0:
                break
            if not common.wait_running(context, step_wait):
                raise common.HifTaskStopped()
            elapsed_logical += step_wait

        logger.warning(f"HIF卡片结果: 自动撤回等待超时（{self.REVERT_WAIT_TIMEOUT:.1f}秒），等待重新识别")
        return True

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        node_name = getattr(argv, "node_name", "") or ""
        if node_name not in (self.CHANGE_RESULT_NODE, self.MID_OVERLAY_NODE):
            return self._dismiss_safe(context)

        revert_random_upgrade, revert_random_change = self._load_revert_flags(context)
        if node_name == self.CHANGE_RESULT_NODE:
            if not revert_random_change:
                return self._dismiss_safe(context)
            task_id = getattr(getattr(argv, "task_detail", None), "task_id", None)
            if task_id is None:
                task_id = common._CURRENT_TASK_ID.get()
            if deck.ProduceHIF__ProduceHIFExchangeAuto.is_active_exchange_guard_active(task_id):
                logger.debug(f"{self.LOG_LABEL}: 授业主动换卡护栏生效(task_id={task_id})，跳过随机换卡撤回")
                return self._dismiss_safe(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if image is None:
                return self._dismiss_safe(context)
            revert_pos = self._find_top_right_revert(context, image)
            if revert_pos is None:
                return self._dismiss_safe(context)
            return self._execute_revert(context, revert_pos, source_label="随机换卡")

        if not revert_random_upgrade:
            return self._dismiss_safe(context)
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        if image is None:
            return self._dismiss_safe(context)
        bottom_text = self._read_bottom_overlay_text(context, image)
        if (
            not re.search(self.UPGRADE_TEXT_EXPECTED, bottom_text)
            or re.search(self.REVERTED_TEXT_EXPECTED, bottom_text)
        ):
            return self._dismiss_safe(context)
        revert_pos = self._find_top_right_revert(context, image)
        if revert_pos is None:
            return self._dismiss_safe(context)
        return self._execute_revert(context, revert_pos, source_label="随机强化")


__all__ = (
    "ProduceHIFCardGetAuto",
    "ProduceHIFCardStrengthenAuto",
    "ProduceHIFGenericOptionsAuto",
    "ProduceHIFSupportOKAuto",
    "ProduceHIFRevertSafeConfirmAuto",
    "ProduceHIF__ProduceHIFCardOverlayDismissAuto",
)
