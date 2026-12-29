"""HIF 中间事件动作：非差し入れ通用领卡、事件强化、通用事件选项、支援效果 OK 与防戻す安全确认。"""
from __future__ import annotations

import os
import re
import json
import time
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

from . import common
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
        logger.warning(f"HIF中间事件: 读取职业异常 {exc!r}，使用默认职业{DEFAULT_PROFESSION}")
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
        logger.warning(f"{log_label}: OCR异常 roi={roi} {exc!r}")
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
        logger.warning(f"{log_label}: 模板匹配异常 tpl={template} roi={roi} {exc!r}")
        return []
    return _extract_reco_results(reco)


def _box_tuple(box) -> Optional[tuple[int, int, int, int]]:
    if box is None:
        return None
    try:
        x, y, w, h = int(box[0]), int(box[1]), int(box[2]), int(box[3])
    except (TypeError, ValueError, IndexError):
        return None
    if w <= 0 or h <= 0:
        return None
    return x, y, w, h


def _box_center(box) -> tuple[int, int]:
    return int(box[0]) + int(box[2]) // 2, int(box[1]) + int(box[3]) // 2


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


def _is_card_cell_dimmed(image, pos: tuple[int, int], *, bright_ratio: float = 0.05, mean_threshold: float = 155.0) -> bool:
    """判定卡格是否明显压暗（不可选/不可强化卡或空位）；测试桩图像一律返回 False。"""
    frame = _norm_frame(image)
    if frame is None:
        return False
    x, y = int(pos[0]), int(pos[1])
    y0, y1 = max(0, y - 32), min(1280, y + 32)
    x0, x1 = max(0, x - 32), min(720, x + 32)
    region = frame[y0:y1, x0:x1]
    if getattr(region, "size", 0) == 0:
        return False
    # 均匀纯色桩帧不误判为灰态卡，避免干扰单测。
    if float(region.std()) < 2.0:
        return False
    ratio = float((region.max(axis=2) > 180).mean())
    return ratio < bright_ratio and float(region.mean()) < mean_threshold


def _is_button_active(image, box) -> Optional[bool]:
    """根据按钮底色鲜艳度判断主按钮是否已高亮激活；无法判断时返回 None。"""
    frame = _norm_frame(image)
    b = _box_tuple(box)
    if frame is None or b is None:
        return None
    x, y, w, h = b
    x0, y0 = max(0, x - 24), max(0, y - 12)
    x1, y1 = min(720, x + w + 24), min(1280, y + h + 12)
    patch = frame[y0:y1, x0:x1]
    if getattr(patch, "size", 0) == 0 or float(patch.std()) < 2.0:
        return None
    cmax = patch.max(axis=2)
    cmin = patch.min(axis=2)
    chroma = cmax.astype(int) - cmin.astype(int)
    vivid_ratio = float(((chroma >= 45) & (cmax >= 145)).mean())
    if vivid_ratio >= 0.12:
        return True
    if vivid_ratio < 0.05:
        return False
    return None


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


@AgentServer.custom_action("ProduceHIFCardGetAuto")
@_hif_date_interrupt
class ProduceHIFCardGetAuto(CustomAction):
    """非差し入れ通用 3 选 1 领卡页：优先获取名单顺序 > 推荐徽标 > 本地卡库兜底 > 首张，复核后点击受け取る。"""

    LOG_LABEL = "HIF通用领卡"
    CARD_SLOTS = [(220, 885), (360, 885), (500, 885)]
    CARD_NAME_ROI = [120, 490, 440, 50]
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
            pos = self._find_confirm_button(context, last_image)
            if pos is not None:
                logger.info(f"{self.LOG_LABEL}: 点击受け取る @ {pos}")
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
                logger.warning(f"{self.LOG_LABEL}: 未识别受け取る按钮，安全回退点击 @ {self.RECEIVE_FALLBACK_POS}")
                common.click_running(context, *self.RECEIVE_FALLBACK_POS, delay=self.CLICK_DELAY)
                common.check_stop(context)
                return True
        logger.warning(f"{self.LOG_LABEL}: 未找到可用受け取る按钮，不盲点取消/跳过")
        return False

    def _wait_prompt_closed(self, context: Context, before_frame) -> bool:
        deadline = time.monotonic() + self.PAGE_CLOSE_TIMEOUT
        retry_at = time.monotonic() + 2.5
        retried = False
        closed_count = 0
        before_norm = _norm_frame(before_frame)
        before_cards = before_norm[800:980, 80:640].copy() if before_norm is not None else None
        while time.monotonic() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if not self._is_prompt_visible(context, image):
                closed_count += 1
                if closed_count >= self.CLOSE_STABLE_COUNT:
                    return True
            else:
                closed_count = 0
                # 连续领卡（如外出连弹 3 选 1）卡面已刷新时直接交回主流程处理下一轮。
                cur_norm = _norm_frame(image)
                if before_cards is not None and cur_norm is not None:
                    cur_cards = cur_norm[800:980, 80:640]
                    diff = float(abs(cur_cards.astype(int) - before_cards.astype(int)).mean())
                    if diff >= 12.0:
                        logger.info(f"{self.LOG_LABEL}: 检测到新一轮领卡候选刷新，交回流程继续")
                        return True
                if not retried and time.monotonic() >= retry_at:
                    retried = True
                    pos = self._find_confirm_button(context, image)
                    if pos is not None:
                        logger.info(f"{self.LOG_LABEL}: 领卡页未离开，补点一次受け取る @ {pos}")
                        common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        return True

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        strategy = _load_strategy_card_lists(context)
        preferred = strategy["preferred_card_names"]
        priority = strategy["priority_card_names"]
        profession = strategy["profession"]

        scanned: list[tuple[int, tuple[int, int], str]] = []
        best_preferred: Optional[tuple[int, int, tuple[int, int], str]] = None
        last_clicked_idx: Optional[int] = None
        last_image = None

        for idx, pos in enumerate(self.CARD_SLOTS):
            common.check_stop(context)
            common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            last_clicked_idx = idx
            last_image, name = self._wait_stable_card_name(context)
            scanned.append((idx, pos, name))
            if name and preferred:
                rank = next((i for i, want in enumerate(preferred) if _card_names_match(name, want)), None)
                if rank is not None and (best_preferred is None or rank < best_preferred[0]):
                    best_preferred = (rank, idx, pos, name)
                    if rank == 0:
                        break

        if best_preferred is not None:
            rank, chosen_idx, chosen_pos, chosen_name = best_preferred
            logger.info(f"{self.LOG_LABEL}: 命中优先获取第{rank + 1}位「{chosen_name}」@ 第{chosen_idx + 1}槽")
        else:
            rec_idx = _detect_recommended_slot(context, self.CARD_SLOTS, image=last_image, log_label=self.LOG_LABEL)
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
            logger.info(
                f"{self.LOG_LABEL}: 兜底选择第{chosen_idx + 1}槽「{chosen_name or '未识别'}」@ {chosen_pos}（原因={reason}）"
            )

        # 若目标槽不是最后点击的槽位，重新点击并复核选中态。
        if chosen_idx != last_clicked_idx:
            common.check_stop(context)
            common.click_running(context, chosen_pos[0], chosen_pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            last_image, verified_name = self._wait_stable_card_name(context)
            if chosen_name and verified_name and not _card_names_match(verified_name, chosen_name):
                logger.warning(f"{self.LOG_LABEL}: 复核槽位卡名不一致([{verified_name}] != [{chosen_name}])，补点一次")
                common.click_running(context, chosen_pos[0], chosen_pos[1], delay=self.CLICK_DELAY)
                last_image, _ = self._wait_stable_card_name(context)

        if not self._click_confirm_receive(context):
            return False
        return self._wait_prompt_closed(context, last_image)


@AgentServer.custom_action("ProduceHIFCardStrengthenAuto")
@_hif_date_interrupt
class ProduceHIFCardStrengthenAuto(CustomAction):
    """事件触发技能卡强化页：支持单选 1 张与 0~2 张多选强化，防重复点击反选，严禁误点戻す。"""

    LOG_LABEL = "HIF事件强化"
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
            if not common.swipe_running(context, self.SWIPE_X, start_y, self.SWIPE_X, end_y, self.SWIPE_DURATION):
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
        if not common.swipe_running(context, self.SWIPE_X, start_y, self.SWIPE_X, end_y, self.SWIPE_DURATION):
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
                    logger.info(f"{self.LOG_LABEL}: 「{target_name}」已处选中激活态，直接强化不重复点卡")
                    return True

        pos = self._ensure_visible(context, location)
        if pos is None:
            logger.warning(f"{self.LOG_LABEL}: 无法将「{target_name}」滚回可见区域")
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
        return self._selection_confirmed(
            context, image, is_additional_pick=is_additional_pick, prev_multi_count=prev_multi_count
        )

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
        logger.info(f"{self.LOG_LABEL}: 点击强化按钮 @ {btn_pos}")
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
                    logger.info(f"{self.LOG_LABEL}: 识别到二次确认弹窗，点击确认 @ {popup_pos}")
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
                    logger.info(f"{self.LOG_LABEL}: 检测到強化しました浮层，点击中性区关闭")
                    common.click_running(context, 360, 640, delay=0.4)
                return True

            if not self._is_strengthen_page_visible(context, image):
                closed_count += 1
                if closed_count >= self.CLOSE_STABLE_COUNT:
                    return True
            else:
                closed_count = 0

            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        logger.warning(f"{self.LOG_LABEL}: 强化提交后超时未确认离开强化页")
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
                logger.info(f"{self.LOG_LABEL}: 无可强化未强化卡，安全点击キャンセル @ {pos}")
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                return True
        # 0~2 枚多选允许 0 枚完成：仅当主确认按钮已高亮激活且远离戻す时点击。
        active_btn = self._find_active_strengthen_button(context, image)
        if active_btn is not None:
            return self._confirm_and_wait_closed(context, active_btn)
        logger.warning(f"{self.LOG_LABEL}: 无可强化卡且未发现安全退出按钮（绝不误点戻す）")
        return False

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

        def scan_cell(pos: tuple[int, int]) -> None:
            nonlocal multi_single_tap_toggle, multi_probe_done
            common.check_stop(context)
            frame = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if common._hif_empty_card_cell(frame, pos) or _is_card_cell_dimmed(frame, pos):
                return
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
                return
            candidates.append({
                "index": len(candidates),
                "name": name,
                "location": loc,
                "customized": False,
            })

        for pos in self.CARD_GRID:
            scan_cell(pos)

        for _ in range(self.MAX_SCROLLS):
            delta = self._scroll_list(context, 1)
            if not delta:
                break
            for row, y in self._visible_rows():
                if row in scanned_rows:
                    continue
                scanned_rows.add(row)
                for x in self.COLUMN_X:
                    scan_cell((x, y))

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

        logger.info(
            f"{self.LOG_LABEL}: 选中强化目标「{primary['name']}」（原因={primary['reason']}，分值={primary['score']}）"
        )
        pre_first_count = (
            self._read_multi_selected_count(context, common._hif_nonbattle_screencap(context))
            if max_picks >= 2
            else None
        )
        if not self._select_candidate_without_deselect(context, primary, prev_multi_count=pre_first_count):
            logger.warning(f"{self.LOG_LABEL}: 选中「{primary['name']}」后强化按钮未激活")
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
                logger.info(
                    f"{self.LOG_LABEL}: 多选追加第2张强化目标「{secondary['name']}」（原因={secondary['reason']}）"
                )
                self._select_candidate_without_deselect(
                    context, secondary, is_additional_pick=True, prev_multi_count=prev_count
                )

        confirm_img = common._hif_nonbattle_screencap(context)
        btn_pos = self._find_active_strengthen_button(context, confirm_img)
        if btn_pos is None:
            logger.warning(f"{self.LOG_LABEL}: 底部强化按钮未激活，放弃提交（不误点戻す）")
            return False
        return self._confirm_and_wait_closed(context, btn_pos)


@AgentServer.custom_action("ProduceHIFGenericOptionsAuto")
@_hif_date_interrupt
class ProduceHIFGenericOptionsAuto(CustomAction):
    """非授業通用 2~3 行事件选项页：排除灰态与トラブル/眠気行，优先高收益行，处理满体力弹窗并确认离页。"""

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
    TROUBLE_BADGE_ROI = [435, 620, 250, 320]
    NEGATIVE_RE = re.compile(r"トラブル|眠気")
    UNAVAILABLE_RE = re.compile(r"不足")
    CLICK_DELAY = 0.5
    PAGE_CLOSE_TIMEOUT = 5.0
    CLOSE_STABLE_COUNT = 2
    POLL_INTERVAL = 0.25

    def _detect_option_rows(self, context: Context, image) -> list[dict]:
        """在 [0,640,720,320] 内组合模板匹配与 OCR 行分箱定位 2~3 行选项。"""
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
                    log_label=self.LOG_LABEL,
                )
                for item in results:
                    b = _box_tuple(getattr(item, "box", None))
                    if b is not None:
                        hits.append((kind, float(getattr(item, "score", 0.0) or 0.0), b))
            if hits:
                break

        merged: list[tuple[float, dict]] = []
        for kind, score, box in sorted(hits, key=lambda item: (item[0] != "null", item[1]), reverse=True):
            cy = box[1] + box[3] / 2.0
            if not any(abs(cy - exist_cy) < max(36.0, box[3] * 0.5) for exist_cy, _ in merged):
                merged.append((cy, {"kind": kind, "box": box}))

        # 若模板仅命中 <2 行（如首行被徽章/灰态遮挡），用左侧正文 OCR 行分箱补齐缺失行。
        if len(merged) < 2:
            ocr_hits = _run_ocr_results(context, image, [40, 640, 440, 320], log_label=self.LOG_LABEL)
            clusters: list[tuple[float, list[tuple[int, int, int, int]]]] = []
            for item in ocr_hits:
                text = (getattr(item, "text", "") or "").strip()
                b = _box_tuple(getattr(item, "box", None))
                if not text or b is None or b[3] < 12 or "トラブル追加" in text:
                    continue
                cy = b[1] + b[3] / 2.0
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
                top = max(640, min(880, int(round(cluster_cy - 40))))
                merged.append((cluster_cy, {"kind": "ocr", "box": (53, top, 614, 80)}))

        merged.sort(key=lambda item: item[0])
        return [entry for _, entry in merged]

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

        valid_lumas = [info[0] for info in row_luma if info is not None]
        visual_checked = bool(valid_lumas)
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

    def _handle_stamina_full_popup(self, context: Context, image) -> bool:
        """检测并确认「体力最大」满体力弹窗（优先走节点识别，回退直接 OCR + choose.png）。"""
        if image is None or common._hif_stopping(context):
            return False
        try:
            reco = context.run_recognition(_STAMINA_FULL_NODE, image)
            if reco and getattr(reco, "hit", False) and _box_tuple(getattr(reco, "box", None)) is not None:
                pos = _box_center(reco.box)
                logger.info(f"{self.LOG_LABEL}: 检测到满体力弹窗，点击确认 @ {pos}")
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                common.check_stop(context)
                return True
        except Exception:  # pylint: disable=broad-except
            pass

        if not _run_ocr_results(
            context, image, _STAMINA_FULL_TEXT_ROI, _STAMINA_FULL_TEXT_EXPECTED, log_label=self.LOG_LABEL
        ):
            return False
        revert_boxes = _find_revert_boxes(context, image, log_label=self.LOG_LABEL)
        tpl_hits = _run_template_results(
            context,
            image,
            _STAMINA_FULL_BTN_TEMPLATE,
            _STAMINA_FULL_BTN_ROI,
            threshold=0.8,
            log_label=self.LOG_LABEL,
        )
        valid_tpl = [
            item for item in tpl_hits
            if not _overlaps_any_revert(getattr(item, "box", None), revert_boxes)
        ]
        if valid_tpl:
            best = max(valid_tpl, key=lambda item: getattr(item, "score", 0.0) or 0.0)
            pos = _box_center(best.box)
            logger.info(f"{self.LOG_LABEL}: 满体力弹窗模板确认 @ {pos}")
            common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            return True

        ocr_hits = _run_ocr_results(
            context, image, _STAMINA_FULL_BTN_ROI, _STAMINA_FULL_BTN_EXPECTED, log_label=self.LOG_LABEL
        )
        for item in ocr_hits:
            box = getattr(item, "box", None)
            if _box_tuple(box) is not None and not _overlaps_any_revert(box, revert_boxes):
                pos = _box_center(box)
                logger.info(f"{self.LOG_LABEL}: 满体力弹窗 OCR 确认 @ {pos}")
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                common.check_stop(context)
                return True
        return False

    def _is_options_page_visible(self, context: Context, image, *, ocr_anchor: str = "") -> bool:
        for _, tpl in self.OPTIONS_TEMPLATES:
            if _run_template_results(
                context,
                image,
                tpl,
                self.OPTIONS_ROI,
                threshold=self.TEMPLATE_FALLBACK_THRESHOLD,
                green_mask=True,
                log_label=self.LOG_LABEL,
            ):
                return True
        if ocr_anchor:
            text = _run_ocr_text(context, image, [40, 640, 640, 320], log_label=self.LOG_LABEL)
            return ocr_anchor in text
        return False

    def _click_and_confirm_row(
        self, context: Context, box: tuple[int, int, int, int], *, had_template_rows: bool, ocr_anchor: str = ""
    ) -> bool:
        cx, cy = _box_center(box)
        if not common.click_running(context, cx, cy, delay=self.CLICK_DELAY):
            common.check_stop(context)
            return False
        after_first = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        if self._handle_stamina_full_popup(context, after_first):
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

    def _wait_options_closed(self, context: Context, *, had_template_rows: bool, ocr_anchor: str = "") -> bool:
        deadline = time.monotonic() + self.PAGE_CLOSE_TIMEOUT
        closed_count = 0
        while time.monotonic() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if self._handle_stamina_full_popup(context, image):
                closed_count = 0
                continue
            if not self._is_options_page_visible(context, image, ocr_anchor=ocr_anchor):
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
            logger.warning(f"{self.LOG_LABEL}: 未检测到可见选项行，交回流程重判")
            return True
        had_template_rows = any(row["kind"] != "ocr" for row in rows)
        rows, visual_checked = self._annotate_rows(context, image, rows)
        chosen_idx = self._pick_row_index(rows, visual_checked=visual_checked)
        chosen = rows[chosen_idx]
        anchor = (chosen["text"] or "").strip()[:12]
        logger.info(
            f"{self.LOG_LABEL}: 共{len(rows)}行，选择第{chosen_idx + 1}行 @ {_box_center(chosen['box'])}"
            f"（dim={chosen['dimmed']} neg={chosen['negative']} text={chosen['text'][:24]!r}）"
        )
        if not self._click_and_confirm_row(context, chosen["box"], had_template_rows=had_template_rows, ocr_anchor=anchor):
            return False
        if self._wait_options_closed(context, had_template_rows=had_template_rows, ocr_anchor=anchor):
            return True

        # 若所选上方行因灰态未生效导致页面未离开，保守尝试最底非负面行（或最底行）自愈。
        fallback_indices = [i for i in range(len(rows) - 1, -1, -1) if i != chosen_idx and not rows[i]["negative"]]
        fallback_idx = fallback_indices[0] if fallback_indices else (len(rows) - 1 if chosen_idx != len(rows) - 1 else None)
        if fallback_idx is not None:
            fb_row = rows[fallback_idx]
            fb_anchor = (fb_row["text"] or "").strip()[:12]
            logger.warning(f"{self.LOG_LABEL}: 原选项未离开页面，保守回退第{fallback_idx + 1}行 @ {_box_center(fb_row['box'])}")
            if not self._click_and_confirm_row(context, fb_row["box"], had_template_rows=had_template_rows, ocr_anchor=fb_anchor):
                return False
            self._wait_options_closed(context, had_template_rows=had_template_rows, ocr_anchor=fb_anchor)
        return True


@AgentServer.custom_action("ProduceHIFSupportOKAuto")
@_hif_date_interrupt
class ProduceHIFSupportOKAuto(CustomAction):
    """サポートイベント効果 弹窗确认：排除戻す禁区后优先识别真实 OK/確認/閉じる/次へ，安全回退居中坐标。"""

    LOG_LABEL = "HIF支援事件OK"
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
            logger.info(f"{self.LOG_LABEL}: 点击确认按钮 @ {pos}")
            common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            return True

        # 画面存在「戻す」双钮布局时无居中按钮，未定位到右侧正向钮一律拒绝盲点回退。
        if revert_boxes:
            logger.warning(f"{self.LOG_LABEL}: 画面含戻す禁区({revert_boxes})且未识到右侧正向钮，拒绝回退盲点")
            return False

        logger.info(f"{self.LOG_LABEL}: 未识别实体按钮，安全回退点击 @ {self.FALLBACK_POS}")
        common.click_running(context, self.FALLBACK_POS[0], self.FALLBACK_POS[1], delay=self.CLICK_DELAY)
        common.check_stop(context)
        return True


@AgentServer.custom_action("ProduceHIFRevertSafeConfirmAuto")
@_hif_date_interrupt
class ProduceHIFRevertSafeConfirmAuto(CustomAction):
    """含「戻す」撤销按钮的随机强化/随机基本卡チェンジ结果确认页：严格避开戻す禁区，仅点正向确认并等待离页。"""

    LOG_LABEL = "HIF防戻す确认"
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
            logger.warning(f"{self.LOG_LABEL}: 禁区外未定位到正向确认按钮（revert={revert_boxes}），拒绝盲点")
            return False

        logger.info(f"{self.LOG_LABEL}: 避开戻す禁区({revert_boxes})，点击正向确认 @ {pos}")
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
                        logger.info(f"{self.LOG_LABEL}: 仍停留含戻す页，补点一次正向确认 @ {retry_pos}")
                        common.click_running(context, retry_pos[0], retry_pos[1], delay=self.CLICK_DELAY)
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        logger.warning(f"{self.LOG_LABEL}: 确认后仍停留含戻す页面，超时返回 False")
        return False


__all__ = (
    "ProduceHIFCardGetAuto",
    "ProduceHIFCardStrengthenAuto",
    "ProduceHIFGenericOptionsAuto",
    "ProduceHIFSupportOKAuto",
    "ProduceHIFRevertSafeConfirmAuto",
)
