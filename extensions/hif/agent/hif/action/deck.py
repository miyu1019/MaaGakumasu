"""HIF 技能卡换入与删除：授业换卡、交换、删卡事件与支给领卡。"""
import os
import re
import json
import time
import inspect
import unicodedata

import numpy as np

# opencv 为可选依赖。未安装时不让 agent 启动整体崩溃；
# 饮料识别降级，授业定制标记未确认时按非定制卡处理。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from typing import Optional

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from extensions.hif import card_fallback
from extensions.hif.recovery import state as _hif_recovery

from . import common, ui_ops
from .battle import ProduceHIF__ProduceCardsAuto
from .common import _hif_date_interrupt
from .drinks import ProduceHIF__ProduceHIFDrinkAuto


class _ExchangeStopped(common.HifTaskStopped):
    """用户停止任务时中断交换页扫描，保留现场。"""


_FALLBACK_REASON_ZH: dict[str, str] = {
    "game_recommended": "游戏推荐",
    "priority_profile_card": "出牌优先级高",
    "preferred_card": "优先获取卡",
    "priority_card": "出牌优先级高",
    "hold_card": "优先保留卡",
    "custom_card": "待定制卡",
    "catalog_L": "目录LR",
    "catalog_LR": "目录LR",
    "catalog_SSR": "目录SSR",
    "catalog_SR": "目录SR",
    "catalog_R": "目录R",
    "catalog_N": "目录N",
    "catalog_card": "目录推荐",
    "non_basic_L": "非基本LR",
    "non_basic_LR": "非基本LR",
    "non_basic_SSR": "非基本SSR",
    "non_basic_SR": "非基本SR",
    "non_basic_R": "非基本R",
    "non_basic_N": "非基本N",
    "non_basic_card": "非基本卡",
    "normal_N": "普通N",
    "normal_R": "普通R",
    "normal_SR": "普通SR",
    "normal_SSR": "普通SSR",
    "normal_L": "普通LR",
    "normal_LR": "普通LR",
    "normal_unknown": "普通卡",
    "trouble_card": "烦恼卡",
    "basic_card": "基本卡",
    "pidol_unique_protected": "固有卡受保护",
    "custom_target_protected": "待定制卡受保护",
    "priority_card_protected": "出牌优先级卡受保护",
    "unknown_card_protected": "未收录卡受保护",
    "first_slot": "默认第1张",
    "empty": "默认规则",
}


def _accepts_kwarg(fn, name: str) -> bool:
    """判断可调用对象是否接受指定关键字参数（兼容测试桩覆盖）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    param = sig.parameters.get(name)
    if param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ):
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def _log_debug(message: str) -> None:
    """安全写入 DEBUG 日志，兼容仅提供 info/warning 的精简测试桩。"""
    debug_fn = getattr(logger, "debug", None)
    if callable(debug_fn):
        debug_fn(message)


def _fallback_reason_zh(reason: object) -> str:
    text = str(reason or "").strip()
    if not text:
        return "默认规则"
    if text in _FALLBACK_REASON_ZH:
        return _FALLBACK_REASON_ZH[text]
    if text.startswith("catalog_"):
        rarity = text[len("catalog_"):]
        return f"目录{rarity}" if rarity and rarity != "card" else "目录推荐"
    if text.startswith("non_basic_"):
        rarity = text[len("non_basic_"):]
        return f"非基本{rarity}" if rarity and rarity != "card" else "非基本卡"
    if text.startswith("normal_"):
        rarity = text[len("normal_"):]
        return f"普通{rarity}" if rarity and rarity != "unknown" else "普通卡"
    return text


def _format_fallback_reason(reason: object) -> str:
    formatter = getattr(common, "format_fallback_reason", None)
    if callable(formatter):
        formatted = formatter(reason)
        if formatted and formatted != reason:
            return formatted
    return _fallback_reason_zh(reason)


def _load_card_fallback_context(context: Context) -> tuple[str, list[str], list[str]]:
    """安全读取当前职业、高优出牌卡名与待定制卡名，供 card_fallback 兜底评估使用。"""
    profession = ""
    try:
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
    except Exception:  # pylint: disable=broad-except
        profession = ""
    view = common._safe_profession_view(
        profession,
        legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
        default_legacy_name="cards_priority.json",
    )
    if view is not None:
        return (
            profession,
            list(view["battle"].get("priority_card_names", [])),
            list(view["acquisition"].get("custom_card_names", [])),
        )
    priority_names: list[str] = []
    custom_names: list[str] = []
    try:
        cfg = common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
        if isinstance(cfg, dict):
            profiles = cfg.get("priority_profiles")
            raw = profiles.get(profession, []) if isinstance(profiles, dict) else []
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and item.get("key"):
                        priority_names.append(str(item["key"]))
                    elif isinstance(item, str) and item:
                        priority_names.append(item)
    except (OSError, ValueError, TypeError):
        pass
    selection_path = os.path.join(common.BASE_DIR, "config", "hif", "hif_custom_card_selection.json")
    try:
        if os.path.exists(selection_path):
            with open(selection_path, encoding="utf-8") as file:
                custom_cfg = json.load(file)
            profiles = custom_cfg.get("profiles") if isinstance(custom_cfg, dict) else None
            cards = profiles.get(profession, {}) if isinstance(profiles, dict) else {}
            if isinstance(cards, dict) and cards:
                id_to_name: dict[str, str] = {}
                try:
                    with open(common.hif_catalog_root() / "hif_customization_catalog.json", encoding="utf-8") as cfile:
                        for item in json.load(cfile).get("cards", []):
                            if isinstance(item, dict) and item.get("id") is not None and item.get("name"):
                                id_to_name[str(item["id"])] = str(item["name"])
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
                    resolved = id_to_name.get(card_key, card_key)
                    custom_names.append(resolved)
    except (OSError, ValueError, TypeError):
        pass
    return profession, priority_names, custom_names


# 候选卡下方「おすすめ」推荐徽标模板（720×1280，115×36）与识别区（y=947..1039）。
RECOMMEND_BADGE_ROI = [60, 947, 600, 92]
RECOMMEND_BADGE_TEMPLATE = "hif/produce/recommend.png"
RECOMMEND_BADGE_THRESHOLD = 0.7
RECOMMEND_BADGE_EXPECTED = "おすすめ"
RECOMMEND_SLOT_MAX_X_DIST = 95


def _nearest_slot_index_for_box(box, slots: list[tuple[int, int]]) -> Optional[int]:
    parsed = common.coerce_box4(box, require_positive=True)
    if not slots or parsed is None:
        return None
    cx = parsed[0] + parsed[2] / 2.0
    nearest_index, nearest_dist = min(
        ((idx, abs(slot[0] - cx)) for idx, slot in enumerate(slots)),
        key=lambda item: item[1],
    )
    return nearest_index if nearest_dist <= RECOMMEND_SLOT_MAX_X_DIST else None


def _detect_recommended_slot(context: Context, slots: list[tuple[int, int]]) -> Optional[int]:
    """定位候选卡下方「おすすめ」推荐徽标（优先模板匹配，未命中回退 OCR）并映射到最近卡槽。"""
    if not slots or common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
        return None
    controller = getattr(getattr(context, "tasker", None), "controller", None)
    if controller is None or not callable(getattr(controller, "post_screencap", None)):
        return None
    try:
        image = common._hif_nonbattle_screencap(context)
    except Exception:  # pylint: disable=broad-except
        return None
    if common._hif_stopping(context):
        return None
    try:
        reco = context.run_recognition(
            ui_ops.SCORE_NODE,
            image,
            pipeline_override={
                ui_ops.SCORE_NODE: {
                    "recognition": "TemplateMatch",
                    "template": RECOMMEND_BADGE_TEMPLATE,
                    "roi": RECOMMEND_BADGE_ROI,
                    "threshold": RECOMMEND_BADGE_THRESHOLD,
                }
            },
        )
        if reco and getattr(reco, "hit", False):
            filtered = getattr(reco, "filtered_results", None) or []
            if filtered:
                best = max(filtered, key=lambda item: getattr(item, "score", 0.0) or 0.0)
                box = getattr(best, "box", None)
            else:
                best_result = getattr(reco, "best_result", None)
                box = getattr(best_result, "box", None) if best_result is not None else getattr(reco, "box", None)
            idx = _nearest_slot_index_for_box(box, slots)
            if idx is not None:
                return idx
    except Exception:  # pylint: disable=broad-except
        pass
    if common._hif_stopping(context):
        return None
    try:
        results = ui_ops.read_ocr_results(
            context, image, RECOMMEND_BADGE_ROI, expected=RECOMMEND_BADGE_EXPECTED, log_label="HIF推荐位"
        )
    except Exception:  # pylint: disable=broad-except
        return None
    if not results:
        return None
    return _nearest_slot_index_for_box(getattr(results[0], "box", None), slots)


def _normalize_scan_name(name: str) -> str:
    """规范化扫卡详情标题用于跨格同名比较，消除空白与全半角差异。"""
    return "".join(unicodedata.normalize("NFKC", name or "").split())


def _clean_ocr_card_name(name_text: str) -> str:
    """清理 OCR 附带的费用/属性前后缀，保留末尾强化 + 号。"""
    name = "".join(unicodedata.normalize("NFKC", name_text or "").split())
    name = re.sub(r"^[A-Za-z0-9]+(?=[^\x00-\x7f])", "", name)
    match = re.search(r"(?:[A-Za-z])?[+-][A-Za-z0-9]+([+＋])?$", name)
    if match:
        name = name[:match.start()] + ("+" if match.group(1) else "")
    return name


def _is_upgraded_name(name_text: str) -> bool:
    """判断详情 OCR 卡名是否带有强化标记 +/＋（剔除费用尾缀后检查）。"""
    cleaned = _clean_ocr_card_name(name_text)
    return bool(cleaned and cleaned.endswith(("+", "＋")))


def _is_card_upgradable(name: str = "", card_id: Optional[int] = None) -> bool:
    """按目录元数据判定卡牌是否可强化（排除 28 张无强化 LR 与 眠気）；目录未收录时默认 True 保守处理。"""
    base = ProduceHIF__ProduceHIFCardSwapAuto._canonical_remembered_card_name(name)
    if base == "眠気":
        return False
    try:
        catalog = common.load_strategy_catalog()
    except Exception:  # pylint: disable=broad-except
        return True
    cid = (
        card_id
        if isinstance(card_id, int) and not isinstance(card_id, bool) and card_id in catalog.card_id_to_meta
        else (catalog.card_id(name) if name else None)
    )
    if cid is None:
        return True
    meta = catalog.card_id_to_meta.get(cid)
    if not isinstance(meta, dict):
        return True
    return bool(meta.get("upgraded", True))


def _display_card_names(names) -> list[str]:
    """格式化不区分 + 的名单用于日志展示（去除目录键自带的伪 +）。"""
    result: list[str] = []
    for raw in names or ():
        if not isinstance(raw, str) or not raw:
            continue
        base = ProduceHIF__ProduceHIFCardSwapAuto._canonical_remembered_card_name(raw)
        result.append(base or raw)
    return result


def _rank_removal_with_upgrade_pref(
    name: str,
    *,
    profession: str,
    custom_card_names: list[str],
    priority_card_names: list[str],
    metadata: dict,
    upgrade_preference: str = "prefer_unupgraded",
) -> tuple[int, str]:
    """调用 card_fallback.rank_removal_candidate，兼容未传入 upgrade_preference 的旧签名。"""
    try:
        return card_fallback.rank_removal_candidate(
            name,
            profession=profession,
            custom_card_names=custom_card_names,
            priority_card_names=priority_card_names,
            metadata=metadata,
            upgrade_preference=upgrade_preference,
        )
    except TypeError:
        score, reason = card_fallback.rank_removal_candidate(
            name,
            profession=profession,
            custom_card_names=custom_card_names,
            priority_card_names=priority_card_names,
            metadata=metadata,
        )
        if upgrade_preference == "prefer_upgraded" and score > 0:
            upgraded = _is_upgraded_name(name)
            if reason == "basic_card":
                score += 5 if upgraded else -5
            elif reason.startswith("normal_"):
                score += 2 if upgraded else -2
        return score, reason


def _try_screencap_720p(context: Context):
    """在具备真实截屏控制器时截取并归一化至 720×1280；无控制器或测试桩返回 None。"""
    controller = getattr(getattr(context, "tasker", None), "controller", None)
    if controller is None or not callable(getattr(controller, "post_screencap", None)):
        return None
    try:
        image = common._hif_nonbattle_screencap(context)
    except Exception:  # pylint: disable=broad-except
        return None
    return common.normalized_image(image)


def _ui_vision():
    from extensions.hif import ui_vision

    return ui_vision


def _slot_orange_selected(frame, pos: tuple[int, int], *, half: int = 62) -> bool:
    """校验候选卡槽外缘四角是否已出现橙色选中框（委托 ui_vision 720p 判定，避免重复点击点开详情）。"""
    if frame is None or not all(hasattr(np, attr) for attr in ("ogrid", "count_nonzero")):
        return False
    x, y = int(pos[0]) - int(half), int(pos[1]) - int(half)
    size = int(half) * 2
    return _ui_vision().is_card_orange_selected(frame, (x, y, size, size))


_CANDIDATE_DETAIL_TITLE_ROI = [0, 90, 560, 120]
_CANDIDATE_DETAIL_TITLE_EXPECTED = r"スキルカード詳細|技能卡.{0,4}[详詳][情細]"
_CANDIDATE_DETAIL_CLOSE_ROI = [150, 1110, 420, 130]
_CANDIDATE_DETAIL_CLOSE_EXPECTED = r"閉じる|关闭|關閉"
_CANDIDATE_DETAIL_CLOSE_FALLBACK = (294, 1188)
_CANDIDATE_REVERT_ROI = [40, 1040, 340, 180]
_CANDIDATE_REVERT_EXPECTED = r"戻す|もどす"


def _is_candidate_detail_open(context: Context, image, *, log_label: str) -> bool:
    if image is None or common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
        return False
    return bool(
        ui_ops.read_ocr_results(
            context,
            image,
            _CANDIDATE_DETAIL_TITLE_ROI,
            _CANDIDATE_DETAIL_TITLE_EXPECTED,
            log_label=log_label,
        )
    )


def _close_candidate_detail(context: Context, image, *, log_label: str) -> bool:
    """关闭候选页误点开的スキルカード詳細浮层（严禁触碰戻す禁区）。"""
    cur = image
    for _ in range(3):
        common.check_stop(context)
        if cur is None:
            cur = _try_screencap_720p(context)
            if cur is None:
                return True
        if not _is_candidate_detail_open(context, cur, log_label=log_label):
            return True
        revert_results = ui_ops.read_ocr_results(
            context, cur, _CANDIDATE_REVERT_ROI, _CANDIDATE_REVERT_EXPECTED, log_label=log_label
        )
        revert_boxes = [
            parsed
            for item in revert_results
            if (parsed := common.coerce_box4(getattr(item, "box", None), require_positive=True)) is not None
        ]
        close_hits = ui_ops.read_ocr_results(
            context, cur, _CANDIDATE_DETAIL_CLOSE_ROI, _CANDIDATE_DETAIL_CLOSE_EXPECTED, log_label=log_label
        )
        close_pos = None
        for item in close_hits:
            box = common.coerce_box4(getattr(item, "box", None), require_positive=True)
            if box is None:
                continue
            cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
            if any(
                rb[0] - 20 <= cx <= rb[0] + rb[2] + 20
                and rb[1] - 20 <= cy <= rb[1] + rb[3] + 20
                for rb in revert_boxes
            ):
                continue
            close_pos = (cx, cy)
            break
        if close_pos is None and not any(
            rb[0] - 20 <= _CANDIDATE_DETAIL_CLOSE_FALLBACK[0] <= rb[0] + rb[2] + 20
            and rb[1] - 20 <= _CANDIDATE_DETAIL_CLOSE_FALLBACK[1] <= rb[1] + rb[3] + 20
            for rb in revert_boxes
        ):
            close_pos = _CANDIDATE_DETAIL_CLOSE_FALLBACK
        if close_pos is None:
            logger.warning(f"{log_label}: 未定位到「スキルカード詳細」的安全关闭按钮，取消关闭")
            return False
        _log_debug(f"{log_label}: 关闭「スキルカード詳細」坐标={close_pos}")
        logger.info(f"{log_label}: 误打开「スキルカード詳細」，已点击关闭")
        common.click_running(context, close_pos[0], close_pos[1], delay=0.5)
        common.check_stop(context)
        cur = _try_screencap_720p(context)
        if cur is None or not _is_candidate_detail_open(context, cur, log_label=log_label):
            return True
    return not _is_candidate_detail_open(context, cur, log_label=log_label)


def _wait_tiered_stable_name(
    owner,
    context: Context,
    read_frame,
    *,
    raise_on_stop: bool = False,
    timeout_warning: str = "",
) -> tuple:
    """分级稳态等待详情卡名：异名格连续 2 帧一致即返；首格/同名格须点击后累计 >=0.75s 且连续 3 帧一致。"""
    timeout = float(owner.DETAIL_STABLE_TIMEOUT)
    interval = float(owner.DETAIL_POLL_INTERVAL)
    fast_count = max(1, int(owner.DETAIL_STABLE_COUNT))
    safe_count = max(fast_count, int(owner.DETAIL_SAFE_STABLE_COUNT))
    safe_min_elapsed = float(owner.DETAIL_SAFE_MIN_ELAPSED)
    prev_raw = getattr(owner, "_scan_prev_name", None)
    tiered_active = prev_raw is not None
    prev_norm = _normalize_scan_name(prev_raw) if prev_raw else ""

    start_mono = time.monotonic()
    deadline = start_mono + timeout
    click_at = getattr(owner, "_scan_click_at", None)
    click_delay = float(getattr(owner, "_scan_click_delay", 0.0) or 0.0)
    origin = click_at if click_at is not None else start_mono
    initial_real = max(0.0, start_mono - origin)
    sleep_advanced_clock = click_at is not None and click_delay > 0.0 and initial_real >= click_delay * 0.5
    logical_elapsed = initial_real if sleep_advanced_clock else (click_delay if click_at is not None else 0.0)
    logical_wait = 0.0

    last_name = ""
    stable_count = 0
    last_image = None
    try:
        while time.monotonic() < deadline and logical_wait + 1e-9 < timeout:
            if raise_on_stop:
                owner._check_stop(context)
            elif common._hif_stopping(context):
                return last_image, ""
            last_image, name = read_frame()
            if raise_on_stop:
                owner._check_stop(context)
            elif common._hif_stopping(context):
                return last_image, ""
            normalized = _normalize_scan_name(name)
            if normalized and normalized == last_name:
                stable_count += 1
            elif normalized:
                last_name = normalized
                stable_count = 1
            else:
                last_name = ""
                stable_count = 0

            if normalized:
                needs_safe_guard = tiered_active and (not prev_norm or normalized == prev_norm)
                if not needs_safe_guard:
                    if stable_count >= fast_count:
                        return last_image, name
                else:
                    real_elapsed = max(0.0, time.monotonic() - origin)
                    elapsed = real_elapsed if sleep_advanced_clock else max(real_elapsed, logical_elapsed)
                    if stable_count >= safe_count and elapsed + 1e-9 >= safe_min_elapsed:
                        return last_image, name

            before_wait = time.monotonic()
            if not common.wait_running(context, interval):
                if raise_on_stop:
                    raise _ExchangeStopped()
                return last_image, ""
            after_wait = time.monotonic()
            actual_wait = max(0.0, after_wait - before_wait)
            if actual_wait >= interval * 0.5:
                sleep_advanced_clock = True
            step_elapsed = max(interval, actual_wait)
            logical_elapsed += step_elapsed
            logical_wait += step_elapsed

        if timeout_warning:
            logger.warning(timeout_warning)
        return last_image, ""
    finally:
        if click_at is not None or click_delay:
            owner._scan_click_at = None
            owner._scan_click_delay = 0.0


@AgentServer.custom_action("ProduceHIF__ProduceHIFCardSwapAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFCardSwapAuto(CustomAction):
    """HIF 授业换卡：逐张读取候选卡名匹配优先获取名单，未命中按开关「再抽選」（与支给共用次数）或兜底后点次へ。"""

    CLICK_DELAY = 0.8
    SCAN_CLICK_DELAY = 0.35
    NEXT_POS = (382, 1095)                                   # 底部「次へ」确认按钮(日常实测 次入 350-413,y1078-1114)
    NEXT_ROI = [270, 1060, 200, 60]
    NEXT_EXPECTED = "次[へヘ入]"
    CARD_SLOTS = [(220, 900), (360, 900), (500, 900)]        # 默认3张候选卡中心
    TEACHER_EVENT_CARD_SLOTS = [                              # 老师活动4张候选卡中心(20260921截图)
        (150, 902), (290, 902), (430, 902), (568, 902),
    ]
    REDRAW_PAGE_SAFETY_MAX = 10                              # 单页重抽保险上限，防止按钮未消失时(如变灰仍被 OCR 读到)无限重抽
    NAME_ROI = [185, 505, 370, 50]      # 详情标题行；避开左右两侧的费用和图标
    OCR_ALL = r"[^\n]+"                 # 宽匹配读取卡名，包括名单外候选卡
    REDRAW_ROI = [535, 1070, 145, 55]   # 「再抽選」按钮 OCR 定位区(日常 再抽選 578-645,y1083-1110)
    REDRAW_EXPECTED = "再抽選"
    REDRAW_LOCATE_ATTEMPTS = 3          # 连续多帧都读不到「再抽選」才判定按钮已消失
    REDRAW_LOCATE_INTERVAL = 0.3
    # 再抽選后须先看到候选卡区确实刷新；通信卡顿时画面不变，此前会把上一轮选中卡的详情名当成新候选。
    REDRAW_REFRESH_TIMEOUT = 12.0
    REDRAW_CHANGED_DIFF = 8.0           # 候选卡区逐像素平均差；页面稳定判定用 ≤2.5
    LESSON_REDRAW_NODE = "ProduceHIF__ProduceHIFLessonRedraw"
    SUPPLY_REDRAW_NODE = "ProduceHIF__ProduceHIFSupplyRedraw"
    DETAIL_STABLE_COUNT = 2
    DETAIL_SAFE_STABLE_COUNT = 3
    DETAIL_STABLE_TIMEOUT = 3.0
    DETAIL_POLL_INTERVAL = 0.12
    DETAIL_SAFE_MIN_ELAPSED = 0.75
    PAGE_READY_POLL_INTERVAL = 0.25
    _scan_prev_name: Optional[str] = None
    # a/b 仅在当前 HIF 授业场次内保存；培养入口与每场第一次授业(计数6)都会重置。
    SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE = "ProduceHIF__ProduceHIFSecondSwapPreferFirstAcquiredCardOut"
    SECOND_SWAP_CONSULT_DELETE_NODE = "ProduceHIF__ProduceHIFSecondSwapConsultDeleteAcquiredCard"
    TEACHER_EVENT_NODE = "ProduceHIF__ProduceHIFTeacherEvent"
    # 已完成的换出动作数：0=准备第一次，1=准备第二次。以交换完成为准，
    # 不因候选页被重复识别而跳过第二次“替换 a”的分支。
    _delete_card_exchange_count = 0
    _delete_card_a = None
    _delete_card_b = None
    _delete_card_delete_attempted = False
    _delete_card_swap_active = False
    _delete_card_swap_task_id = None
    # 离开候选页时记录本任务新换入卡上下文：(task_id, raw_name, is_preferred_hit, is_upgraded, is_upgradable)。
    _last_incoming_swap_card = None
    RESELECT_VERIFY_RETRIES = 2
    # 两次授业与支给的再抽選计数(仅日志用)；按钮消失后本轮不再尝试。
    _redraw_used = 0
    _redraw_exhausted = False

    @classmethod
    def reset_redraw_state(cls) -> None:
        """每轮第一次授业时清空再抽選计数与「按钮已消失」标记。"""
        cls._redraw_used = 0
        cls._redraw_exhausted = False

    @classmethod
    def _v2_schedule(cls, context: Context) -> Optional[dict]:
        try:
            profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        except Exception:  # pylint: disable=broad-except
            return None
        view = common._safe_profession_view(
            profession,
            legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
            default_legacy_name="cards_priority.json",
        )
        return view.get("schedule") if view is not None else None

    @classmethod
    def redraw_switch_enabled(cls, context: Context, node_name: str, label: str) -> bool:
        """读取授业/支给再抽选开关；优先读 Schema v2 schedule，未启用 v2 时回退兼容旧管线节点。"""
        schedule = cls._v2_schedule(context)
        if schedule is not None:
            if node_name == cls.LESSON_REDRAW_NODE:
                return bool(schedule.get("lesson_redraw", False))
            if node_name == cls.SUPPLY_REDRAW_NODE:
                return bool(schedule.get("supply_redraw", False))
            return False
        try:
            node = context.get_node_data(node_name)
            if node and node.get("enabled") is True:
                return True
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF{label}再抽选: 读取策略开关失败（已按关闭处理）：{e}")
        return False

    @classmethod
    def note_redraw(cls, label: str, pos: Optional[tuple] = None) -> None:
        cls._redraw_used += 1
        if pos is not None:
            _log_debug(f"HIF{label}再抽选: 点击「再抽選」坐标={pos}")
        logger.info(f"HIF{label}再抽选: 本轮第{cls._redraw_used}次再抽选")

    @classmethod
    def mark_redraw_exhausted(cls, label: str) -> None:
        cls._redraw_exhausted = True
        logger.info(f"HIF{label}再抽选: 未找到「再抽選」按钮，视为游戏内次数已用完，本轮停止再抽选")

    def locate_redraw(self, context: Context, roi: list) -> Optional[tuple]:
        """多帧 OCR 定位「再抽選」按钮中心；均未命中返回 None(按钮已消失)。"""
        for attempt in range(self.REDRAW_LOCATE_ATTEMPTS):
            if common._hif_stopping(context):
                return None
            if attempt and not common.wait_running(context, self.REDRAW_LOCATE_INTERVAL):
                return None
            try:
                image = common._hif_nonbattle_screencap(context)
                reco = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore", image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR", "roi": roi,
                            "expected": self.REDRAW_EXPECTED,
                        }
                    },
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(f"HIF再抽选: 识别「再抽選」按钮异常：{e}")
                continue
            if reco and reco.hit and reco.filtered_results:
                box = common.coerce_box4(getattr(reco.filtered_results[0], "box", None), require_positive=True)
                if box is not None:
                    return box[0] + box[2] // 2, box[1] + box[3] // 2
        return None

    @classmethod
    def reset_delete_card_state(cls) -> None:
        """清空当前授业场次的换卡状态，防止跨场沿用旧 OCR 结果。"""
        cls._delete_card_exchange_count = 0
        cls._delete_card_a = None
        cls._delete_card_b = None
        cls._delete_card_delete_attempted = False
        cls._delete_card_swap_active = False
        cls._delete_card_swap_task_id = None
        cls._last_incoming_swap_card = None

    @classmethod
    def _record_incoming_swap_card(
        cls,
        raw_name: str,
        *,
        is_preferred_hit: bool,
        card_id: Optional[int] = None,
        task_id=None,
    ) -> None:
        """离开授业候选页前记录新换入卡上下文（含同 task_id 隔离），供 HIF交换 判定是否触发继承强化 +。"""
        resolved_tid = task_id if task_id is not None else common._CURRENT_TASK_ID.get()
        if isinstance(resolved_tid, bool):
            resolved_tid = None
        cleaned = _clean_ocr_card_name(raw_name)
        is_upgraded = _is_upgraded_name(cleaned) if cleaned else False
        is_upgradable = _is_card_upgradable(cleaned, card_id=card_id) if cleaned else False
        cls._last_incoming_swap_card = (
            resolved_tid,
            cleaned,
            bool(is_preferred_hit),
            bool(is_upgraded),
            bool(is_upgradable),
        )

    @classmethod
    def _get_incoming_swap_card_for_task(cls) -> Optional[tuple]:
        """读取同 task_id 的新换入卡上下文；跨任务或未记录返回 None。"""
        entry = cls._last_incoming_swap_card
        if not isinstance(entry, tuple) or len(entry) != 5:
            return None
        recorded_tid = entry[0]
        current_tid = common._CURRENT_TASK_ID.get()
        if (
            recorded_tid is not None
            and current_tid is not None
            and not isinstance(recorded_tid, bool)
            and not isinstance(current_tid, bool)
            and recorded_tid != current_tid
        ):
            return None
        return entry

    @classmethod
    def _clear_incoming_swap_card(cls) -> None:
        cls._last_incoming_swap_card = None

    @classmethod
    def _delete_card_enabled(cls, context: Context) -> bool:
        """读取「删卡」模式；优先读 Schema v2 schedule.second_swap_mode，未启用 v2 时回退兼容旧管线节点。"""
        schedule = cls._v2_schedule(context)
        if schedule is not None:
            return schedule.get("second_swap_mode") == "consult_delete"
        try:
            node = context.get_node_data(cls.SECOND_SWAP_CONSULT_DELETE_NODE)
            if node and node.get("enabled") is True:
                return True
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF删卡: 读取策略开关失败（已按关闭处理）：{e}")
        return False

    @classmethod
    def _wanted_card_swap_enabled(cls, context: Context) -> bool:
        """读取「第二次优先获取卡」模式；优先读 Schema v2 schedule.second_swap_mode，未启用 v2 时回退兼容旧管线节点。"""
        schedule = cls._v2_schedule(context)
        if schedule is not None:
            return schedule.get("second_swap_mode") == "prefer_first_out"
        try:
            node = context.get_node_data(cls.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE)
            if node and node.get("enabled") is True:
                return True
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF第二次优先获取卡: 读取策略开关失败（已按关闭处理）：{e}")
        return False

    @classmethod
    def _tracked_swap_enabled(cls, context: Context) -> bool:
        """两种模式共用第一次换到的 a 与已完成换出次数。"""
        return cls._delete_card_enabled(context) or cls._wanted_card_swap_enabled(context)

    @classmethod
    def _teacher_event_enabled(cls, context: Context) -> bool:
        """读取「老师活动」开关；优先读 Schema v2 schedule.teacher_event，未启用 v2 时回退兼容旧管线节点。"""
        schedule = cls._v2_schedule(context)
        if schedule is not None:
            return bool(schedule.get("teacher_event", False))
        try:
            node = context.get_node_data(cls.TEACHER_EVENT_NODE)
            if node and node.get("enabled") is True:
                return True
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF老师活动: 读取策略开关失败（已按关闭处理）：{e}")
        return False

    @classmethod
    def _candidate_slots(cls, context: Context) -> list:
        return cls.TEACHER_EVENT_CARD_SLOTS if cls._teacher_event_enabled(context) else cls.CARD_SLOTS

    @classmethod
    def _begin_delete_card_swap(cls, enabled: bool) -> Optional[int]:
        """返回当前目标卡顺位；开始扫描时先清零活跃标记，待点次へ离页后再激活。"""
        cls._delete_card_swap_active = False
        cls._delete_card_swap_task_id = None
        if not enabled:
            return None
        index = cls._delete_card_exchange_count
        logger.debug(f"HIF换卡记录: 第{index + 1}次授业换卡目标选卡开始")
        return index

    @classmethod
    def _arm_delete_card_swap(cls) -> None:
        """授业候选页确认离页后激活本任务换卡链路标记，防中途停止泄漏至新任务。"""
        cls._delete_card_swap_active = True
        cls._delete_card_swap_task_id = common._CURRENT_TASK_ID.get()

    @classmethod
    def _delete_card_swap_matches_task(cls) -> bool:
        """校验授业换卡活跃标记与当前 task_id 一致（任一为 None 时兼容无 task_id 单测）。"""
        if not cls._delete_card_swap_active:
            return False
        recorded_tid = cls._delete_card_swap_task_id
        current_tid = common._CURRENT_TASK_ID.get()
        if recorded_tid is not None and current_tid is not None and recorded_tid != current_tid:
            return False
        return True

    @classmethod
    def finish_delete_card_exchange(cls, enabled: bool) -> None:
        """仅在当前任务的授业 CardSwapAuto 链路结束时推进计数，隔离随机事件与跨任务污染。"""
        active_for_task = cls._delete_card_swap_matches_task()
        cls._delete_card_swap_active = False
        cls._delete_card_swap_task_id = None
        if not enabled or not active_for_task:
            logger.debug("HIF换卡记录: 非授业换卡链路，保持当前换出计数与 a/b 状态不变")
            return
        cls._delete_card_exchange_count += 1
        logger.debug(f"HIF换卡记录: 第{cls._delete_card_exchange_count}次换出已结束")

    @classmethod
    def _remember_delete_card_target(cls, swap_index: Optional[int], name_text: str) -> None:
        """用选中目标卡详情区的 OCR 原文记录 a/b，不以配置目标名代替。"""
        if swap_index not in (0, 1):
            return
        card_name = cls._canonical_remembered_card_name(name_text)
        if not card_name:
            logger.warning(
                f"HIF换卡: 第{swap_index + 1}次目标卡名未识别，本次不记录目标卡"
            )
            return
        if swap_index == 0:
            cls._delete_card_a = card_name
            _log_debug(f"HIF换卡记录: 已记住首次换入卡「{card_name}」")
        else:
            cls._delete_card_b = card_name
            _log_debug(f"HIF换卡记录: 已记住第二次换入卡「{card_name}」")

    @staticmethod
    def _canonical_remembered_card_name(name_text: str) -> str:
        """清理换卡 OCR 中附带的费用/属性尾缀，保留可跨界面比较的卡名。"""
        name = "".join(unicodedata.normalize("NFKC", name_text or "").split())
        # 实测换卡页会把卡名与费用/属性连读为「アドリブ-4X」「魅惑の視線M-3+」；
        # 交换页还会附带卡种/数值前缀和参数尾缀，如「S成功への道筋+5」
        # 或「S脚光+D」；只清理这种位于边界的 ASCII UI 标记，不模糊匹配卡名正文。
        # 候选页也可能把左上数值连进卡名，如「7ひと呼吸+」。
        name = re.sub(r"^[A-Za-z0-9]+(?=[^\x00-\x7f])", "", name)
        name = re.sub(r"(?:[A-Za-z])?[+-][A-Za-z0-9]+[+＋]?$", "", name)
        return name.rstrip("+＋")

    @classmethod
    def remembered_card_name_hit(cls, name_text: str, target: str) -> bool:
        """跨界面严格匹配同一卡名；仅清理已知费用尾缀，不做模糊猜测。"""
        name = cls._canonical_remembered_card_name(name_text)
        wanted = cls._canonical_remembered_card_name(target)
        return bool(name and wanted and name == wanted)

    def _click(self, context: Context, pos, delay=None) -> None:
        common.check_stop(context)
        if delay is not None:
            delay_s = delay
        else:
            delay_s = getattr(self, "_active_click_delay", None)
            if delay_s is None:
                delay_s = self.CLICK_DELAY
        common.click_running(context, pos[0], pos[1], delay=delay_s)
        common.check_stop(context)

    def _reset_scan_state(self) -> None:
        self._scan_prev_name = ""
        self._scan_click_at = None
        self._scan_click_delay = 0.0

    def _click_scan_slot(self, context: Context, pos) -> None:
        if getattr(self, "_scan_prev_name", None) is None:
            self._scan_prev_name = ""
        self._scan_click_at = time.monotonic()
        self._scan_click_delay = self.SCAN_CLICK_DELAY
        prev_delay = getattr(self, "_active_click_delay", None)
        self._active_click_delay = self.SCAN_CLICK_DELAY
        try:
            self._click(context, pos)
        finally:
            self._active_click_delay = prev_delay

    def _load_swap_want(self, context: Context) -> list:
        """读取当前职业的优先获取卡名单（优先消费 Schema v2 整数 card_id）。"""
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        view = common._safe_profession_view(
            profession,
            legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
            default_legacy_name="cards_priority.json",
        )
        if view is not None:
            acq = view["acquisition"]
            specs = [
                {"name": name, "card_id": cid}
                for cid, name in zip(acq.get("preferred_card_ids", []), acq.get("preferred_card_names", []))
                if name
            ]
            wanted_names = _display_card_names(spec["name"] for spec in specs)
            _log_debug(
                f"HIF换卡: 角色职业={profession}，优先获取卡名单="
                f"{wanted_names if wanted_names else '空'}"
            )
            return specs
        try:
            cfg = common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"HIF换卡: 读取优先获取卡配置失败：{e}")
            return []
        profiles = cfg.get("preferred_acquisition_profiles")
        raw = profiles.get(profession, []) if isinstance(profiles, dict) else []
        specs = []
        for it in raw:
            if isinstance(it, dict):
                specs.append({"name": it.get("name")})
            else:
                common._hif_note_incompatible("优先获取卡")
        wanted_names = _display_card_names(spec["name"] for spec in specs if spec.get("name"))
        _log_debug(
            f"HIF换卡: 角色职业={profession}，优先获取卡名单="
            f"{wanted_names if wanted_names else '空'}"
        )
        return specs

    def _read_ocr(self, context: Context, image, roi: list, expected: str) -> str:
        """宽 OCR 读 roi 内全部文字并拼接(以 expected 为读全锚点)。读不到返回 "". """
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": roi, "expected": expected,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            _log_debug(f"HIF换卡: OCR异常 roi={roi} {e!r}")
            logger.warning(f"HIF换卡: 卡名识别异常：{e}")
            return ""
        if not (reco and reco.hit and reco.filtered_results):
            return ""
        return "".join(r.text for r in reco.filtered_results)

    def _wait_stable_card_name(self, context: Context) -> tuple:
        """等待候选卡详情名连续稳定，避免读取点击动画中的上一张卡名。"""
        def read_frame():
            image = common._hif_nonbattle_screencap(context)
            return image, self._read_ocr(context, image, self.NAME_ROI, self.OCR_ALL)

        return _wait_tiered_stable_name(
            self,
            context,
            read_frame,
            timeout_warning="HIF换卡: 候选卡名在等待时间内未稳定，本次按未识别处理",
        )

    @staticmethod
    def _candidate_region(image):
        if cv2 is None:
            return None
        frame = common.normalized_image(image)
        if frame is None:
            return None
        return frame[820:1020, 80:640].copy()

    def _wait_candidate_refresh(self, context: Context, before) -> bool:
        """等待再抽選后候选卡区与点击前明显不同；通信重试由截图函数在原步骤内处理。"""
        if before is None:
            return True
        deadline = time.time() + self.REDRAW_REFRESH_TIMEOUT
        while time.time() < deadline:
            if common._hif_stopping(context):
                return False
            current = self._candidate_region(common._hif_nonbattle_screencap(context))
            if current is not None and cv2.norm(current, before, cv2.NORM_L1) / current.size >= self.REDRAW_CHANGED_DIFF:
                return True
            if not common.wait_running(context, self.DETAIL_POLL_INTERVAL):
                return False
        return False

    def _wait_candidate_page_ready(self, context: Context) -> bool:
        """重抽/复核后同时确认候选页按钮与卡面稳定，避免点击仍在刷新的卡。"""
        deadline = time.time() + 6.0
        previous = None
        stable = 0
        while time.time() < deadline:
            if common._hif_stopping(context):
                return False
            image = common._hif_nonbattle_screencap(context)
            ready = self._read_ocr(context, image, self.NEXT_ROI, self.NEXT_EXPECTED)
            current = self._candidate_region(image)
            unchanged = current is None or (previous is not None and cv2.norm(
                current, previous, cv2.NORM_L1) / current.size <= 2.5)
            stable = stable + 1 if ready and unchanged else 0
            previous = current
            if stable >= 3:
                logger.debug("HIF换卡: 候选页按钮和卡面已连续稳定")
                return True
            if not common.wait_running(context, self.PAGE_READY_POLL_INTERVAL):
                return False
        logger.warning("HIF换卡: 候选页仍未稳定，等待超时，进入逐格复核")
        return False

    def _read_candidate_card(self, context: Context, pos) -> str:
        if getattr(getattr(context, "tasker", None), "stopping", False):
            return ""
        self._click_scan_slot(context, pos)
        _, name = self._wait_stable_card_name(context)
        if not name:
            self._wait_candidate_page_ready(context)
            if getattr(getattr(context, "tasker", None), "stopping", False):
                return ""
            logger.debug(f"HIF换卡: 候选卡名未确认，限时等待后复核同一格 @ {pos}")
            self._scan_prev_name = ""
            self._click_scan_slot(context, pos)
            _, name = self._wait_stable_card_name(context)
        self._scan_prev_name = _normalize_scan_name(name) if name else ""
        return name

    def _match_wanted(self, name_text: str, specs: list) -> Optional[str]:
        """规范化后完整匹配详情卡名，不用子串或相似度猜测。"""
        for spec in specs:
            nm = spec.get("name")
            if nm and self.remembered_card_name_hit(name_text, nm):
                return nm
        return None

    def _click_redraw(self, context: Context) -> bool:
        """OCR 定位并点击「再抽選」(重抽一次)；按钮已消失时标记次数用尽并返回 False。"""
        pos = self.locate_redraw(context, self.REDRAW_ROI)
        if pos is None:
            if not getattr(getattr(context, "tasker", None), "stopping", False):
                self.mark_redraw_exhausted("授业")
            return False
        before = self._candidate_region(common._hif_nonbattle_screencap(context))
        self._click(context, pos)
        self.note_redraw("授业", pos)
        if not self._wait_candidate_refresh(context, before):
            if context.tasker.stopping:
                return False
            # 不补点再抽選：点击可能只是被通信延后，补点会多消耗游戏内次数。
            logger.warning(f"HIF换卡: 再抽选后{self.REDRAW_REFRESH_TIMEOUT:.0f}秒候选卡仍未刷新（可能通信卡顿），按当前画面继续扫描")
        self._wait_candidate_page_ready(context)
        return True

    def _click_next(self, context: Context) -> None:
        """优先 OCR 点击候选页的次へ；识别失败才使用稳定回退坐标。"""
        try:
            image = common._hif_nonbattle_screencap(context)
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": self.NEXT_ROI,
                        "expected": self.NEXT_EXPECTED,
                    }
                },
            )
            if reco and reco.hit and reco.filtered_results:
                box = common.coerce_box4(getattr(reco.filtered_results[0], "box", None), require_positive=True)
                if box is not None:
                    pos = (box[0] + box[2] // 2, box[1] + box[3] // 2)
                    logger.debug(f"HIF换卡: OCR点击次へ @ {pos}")
                    self._click(context, pos)
                    return
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF换卡: 识别「次へ」按钮异常：{e}")
        _log_debug(f"HIF换卡: 未识别到「次へ」，按默认位置点击 @ {self.NEXT_POS}")
        logger.info("HIF换卡: 未识别到「次へ」按钮，按默认位置点击")
        self._click(context, self.NEXT_POS)

    def _match_wanted_with_rank(self, name_text: str, specs: list) -> Optional[tuple[int, dict]]:
        """返回 (顺位, spec)；规范化后完整匹配详情卡名，不用子串或相似度猜测。"""
        for idx, spec in enumerate(specs):
            nm = spec.get("name")
            if nm and self.remembered_card_name_hit(name_text, nm):
                return idx, spec
        return None

    def _reselect_and_verify_candidate(
        self,
        context: Context,
        pos: tuple[int, int],
        slots: list[tuple[int, int]],
        *,
        expected_name: str,
        expected_upgraded: bool,
    ) -> Optional[str]:
        """回点最优候选格并复核稳态卡名与强化 + 状态；已有橙框不重击，误开详情自动关闭。"""
        for _ in range(self.RESELECT_VERIFY_RETRIES + 1):
            if common._hif_stopping(context):
                return None
            cur_frame = _try_screencap_720p(context)
            if cur_frame is not None and _is_candidate_detail_open(context, cur_frame, log_label="HIF换卡"):
                if not _close_candidate_detail(context, cur_frame, log_label="HIF换卡"):
                    return None
                cur_frame = _try_screencap_720p(context)
            if cur_frame is None or not _slot_orange_selected(cur_frame, pos):
                self._scan_click_at = time.monotonic()
                self._scan_click_delay = self.CLICK_DELAY
                self._click(context, pos)
                if common._hif_stopping(context):
                    self._scan_click_at = None
                    self._scan_click_delay = 0.0
                    return None
            else:
                self._scan_click_at = None
                self._scan_click_delay = 0.0
            self._scan_prev_name = ""
            verified_img, verified_name = self._wait_stable_card_name(context)
            if common._hif_stopping(context):
                return None
            verified_frame = common.normalized_image(verified_img)
            if verified_frame is not None and _is_candidate_detail_open(context, verified_frame, log_label="HIF换卡"):
                if not _close_candidate_detail(context, verified_frame, log_label="HIF换卡"):
                    return None
                continue
            other_orange = verified_frame is not None and any(
                other != pos and _slot_orange_selected(verified_frame, other) for other in slots
            )
            if other_orange:
                logger.warning("HIF换卡: 重新选中核对时焦点仍在其他卡位，重试选卡")
                continue
            if (
                verified_name
                and self.remembered_card_name_hit(verified_name, expected_name)
                and _is_upgraded_name(verified_name) == expected_upgraded
            ):
                self._scan_prev_name = _normalize_scan_name(verified_name)
                return verified_name
            logger.warning(
                f"HIF换卡: 重新选中核对卡名或强化状态不符（期望「{expected_name}」，"
                f"实读「{verified_name or '未识别'}」），重试选卡"
            )
        return None

    def _scan(self, context: Context, specs: list, swap_index: Optional[int]) -> bool:
        """全扫当前候选卡并按 (顺位, 强化+, 槽位) 择优；仅 rank=0 且已强化或不可强化早停，非末格必回点复核。"""
        scanned: list[tuple[tuple[int, int], str]] = []
        self._last_scanned_candidates = scanned
        self._last_scan_verify_failed = False
        self._reset_scan_state()
        slots = list(self._candidate_slots(context))
        best = None  # ((rank, upg_rank, idx), idx, pos, name_text, card_id, is_upgraded)
        last_clicked_idx: Optional[int] = None
        for i, pos in enumerate(slots):
            if common._hif_stopping(context):
                return False
            name_text = self._read_candidate_card(context, pos)
            last_clicked_idx = i
            scanned.append((pos, name_text or ""))
            if not name_text:
                _log_debug(f"HIF换卡: 第{i + 1}张 @ {pos} 复核后仍未识别卡名")
                logger.warning(f"HIF换卡: 第{i + 1}张复核后仍未识别卡名，按非目标卡处理")
                if common._hif_stopping(context):
                    return False
                continue
            matched = self._match_wanted_with_rank(name_text, specs)
            if matched is not None:
                rank, spec = matched
                cid = spec.get("card_id")
                is_upgraded = _is_upgraded_name(name_text)
                is_upgradable = _is_card_upgradable(name_text, card_id=cid)
                cand_key = (rank, 0 if is_upgraded else 1, i)
                if best is None or cand_key < best[0]:
                    best = (cand_key, i, pos, name_text, cid, is_upgraded)
                logger.debug(
                    f"HIF换卡: 第{i + 1}张 卡名=[{name_text}] → 命中优先获取卡(顺位{rank + 1}，"
                    f"{'已强化' if is_upgraded else ('不可强化' if not is_upgradable else '未强化')})"
                )
                if rank == 0 and (is_upgraded or not is_upgradable):
                    break
                continue
            logger.debug(f"HIF换卡: 第{i + 1}张 卡名=[{name_text}] → 非需要卡")
        if best is None:
            return False
        (rank, _, _), best_idx, best_pos, best_name, best_cid, best_upgraded = best
        verified_name = best_name
        if best_idx != last_clicked_idx:
            rechecked = self._reselect_and_verify_candidate(
                context,
                best_pos,
                slots,
                expected_name=best_name,
                expected_upgraded=best_upgraded,
            )
            if rechecked is None:
                self._last_scan_verify_failed = True
                logger.warning(f"HIF换卡: 重新选中核对第{best_idx + 1}张「{best_name}」失败，取消点击「次へ」")
                return False
            verified_name = rechecked
        logger.info(
            f"HIF换卡: 选择第{best_idx + 1}张「{verified_name}」（优先获取第{rank + 1}位），点击「次へ」确认"
        )
        self._remember_delete_card_target(swap_index, verified_name)
        self._record_incoming_swap_card(verified_name, is_preferred_hit=True, card_id=best_cid)
        self._click_next(context)
        return True

    def _choose_fallback_slot(self, context: Context) -> tuple[int, int]:
        """未命中优先获取名单时：结合游戏おすすめ与本地目录元数据择优兜底。"""
        slots = self._candidate_slots(context)
        scanned = getattr(self, "_last_scanned_candidates", None) or []
        self._last_fallback_choice = (slots[0], "")
        if not scanned or not any(name for _, name in scanned):
            _log_debug(f"HIF换卡: 未命中优先获取名单（无候选卡名），默认选择第1张 @ {slots[0]}")
            logger.info("HIF换卡: 未命中优先获取名单，默认选择第1张")
            return slots[0]
        profession, priority_names, _ = _load_card_fallback_context(context)
        recommended_idx = _detect_recommended_slot(context, [pos for pos, _ in scanned])
        choice = card_fallback.choose_acquisition_candidate(
            [name for _, name in scanned],
            profession=profession,
            priority_card_names=priority_names,
            recommended_index=recommended_idx,
        )
        index = choice.get("index")
        if index is None or not (0 <= index < len(scanned)):
            _log_debug(f"HIF换卡: 未命中优先获取名单（兜底索引无效），默认选择第1张 @ {slots[0]}")
            logger.info("HIF换卡: 未命中优先获取名单，默认选择第1张")
            return slots[0]
        pos, name = scanned[index]
        self._last_fallback_choice = (pos, name)
        raw_reason = choice.get("reason")
        reason_zh = _format_fallback_reason(raw_reason)
        _log_debug(f"HIF换卡: 默认选择第{index + 1}张「{name}」@ {pos}（reason={raw_reason}）")
        logger.info(f"HIF换卡: 未命中优先获取名单，默认选择第{index + 1}张「{name}」（{reason_zh}）")
        return pos

    def _scan_delete_card_target(self, context: Context, swap_index: int) -> bool:
        """直接选卡并记录 a/b；老师活动固定使用第4张。"""
        self._reset_scan_state()
        slots = list(enumerate(self._candidate_slots(context), start=1))
        if self._teacher_event_enabled(context):
            slots = slots[-1:]
            logger.info("HIF换卡: 老师活动已开启，本次固定选择第4张候选卡")
        for number, pos in slots:
            common.check_stop(context)
            name_text = self._read_candidate_card(context, pos)
            common.check_stop(context)
            card_name = "".join((name_text or "").split())
            if not card_name:
                _log_debug(f"HIF换卡: 第{number}张 @ {pos} 未识别到精确卡名")
                logger.warning(f"HIF换卡: 第{number}张未识别到卡名")
                continue
            self._remember_delete_card_target(swap_index, name_text)
            self._record_incoming_swap_card(name_text, is_preferred_hit=False)
            role_note = "记为第1次换入卡，供第2次授业换出" if swap_index == 0 else "记为第2次换入卡，供相谈删除"
            logger.info(f"HIF换卡: 选择第{number}张「{name_text}」（{role_note}），点击「次へ」确认")
            self._click_next(context)
            return True
        common.check_stop(context)
        # 所有候选均没有卡名 OCR 时仍离开该页，避免阻塞培养；不会伪造 a/b，
        # 后续第二次交换会按规则安全回退到基础卡。
        logger.warning("HIF换卡: 候选卡名均未识别，直接接受当前选中卡（本次不记录换入卡）")
        self._clear_incoming_swap_card()
        self._click_next(context)
        return True

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        self._last_scanned_candidates = []
        self._last_scan_verify_failed = False
        self._last_fallback_choice = None
        self._clear_incoming_swap_card()
        delete_card = self._delete_card_enabled(context)
        wanted_card_swap = self._wanted_card_swap_enabled(context)
        tracked = delete_card or wanted_card_swap
        swap_index = self._begin_delete_card_swap(tracked)

        def finish_swap(ok: bool) -> bool:
            if ok and tracked and not common._hif_stopping(context):
                self._arm_delete_card_swap()
            return ok

        # 相谈删除模式保持前两次都直接记录 a/b；第二次优先获取卡模式只在第一次记录 a，
        # 第二次及之后恢复按 swap_want 扫描与重抽。
        if swap_index == 0 or (delete_card and swap_index == 1):
            return finish_swap(self._scan_delete_card_target(context, swap_index))
        specs = self._load_swap_want(context)
        if not specs:
            logger.info("HIF换卡: 当前职业未配置优先获取卡，直接点击「次へ」接受当前卡")
            self._click_next(context)
            return finish_swap(True)
        remember_index = swap_index if delete_card else None
        result = self._scan(context, specs, remember_index)
        if result:
            return finish_swap(True)
        if self._last_scan_verify_failed:
            return False
        common.check_stop(context)
        # 再抽選与支给共用游戏内次数：每次重抽后重扫，命中→次へ；按钮消失→次へ兜底
        if not self.redraw_switch_enabled(context, self.LESSON_REDRAW_NODE, "授业"):
            logger.debug("HIF换卡: 授业再抽选已关闭，不再抽选")
        elif self._redraw_exhausted:
            logger.debug("HIF换卡: 本轮「再抽選」按钮已消失，停止再抽选")
        else:
            for _ in range(self.REDRAW_PAGE_SAFETY_MAX):
                common.check_stop(context)
                logger.debug("HIF换卡: 候选卡均非需要卡 → 点「再抽選」重新扫描")
                if not self._click_redraw(context):
                    break
                if self._scan(context, specs, remember_index):
                    return finish_swap(True)
                if self._last_scan_verify_failed:
                    return False
            else:
                logger.warning(f"HIF换卡: 本页已再抽选 {self.REDRAW_PAGE_SAFETY_MAX} 次仍可见「再抽選」按钮，已达单页上限停止")
        common.check_stop(context)
        fallback_pos = self._choose_fallback_slot(context)
        fallback_name = ""
        if isinstance(self._last_fallback_choice, tuple) and self._last_fallback_choice[0] == fallback_pos:
            fallback_name = self._last_fallback_choice[1] or ""
        cur_frame = _try_screencap_720p(context)
        if cur_frame is None or not _slot_orange_selected(cur_frame, fallback_pos):
            self._click(context, fallback_pos)
        common.check_stop(context)
        if fallback_name:
            self._record_incoming_swap_card(fallback_name, is_preferred_hit=False)
        self._click_next(context)
        return finish_swap(True)


def _is_image_array(image) -> bool:
    """判断 image 是否为真实 3 通道图像数组（兼容单测 stub numpy）。"""
    ndarray = getattr(np, "ndarray", None)
    if isinstance(ndarray, type):
        return isinstance(image, ndarray) and image.ndim == 3 and image.shape[2] == 3
    return (
        getattr(image, "ndim", None) == 3
        and len(getattr(image, "shape", ())) == 3
        and image.shape[2] == 3
        and hasattr(image, "dtype")
    )


_EXCHANGE_CUSTOM_BADGE_ROI = (92, 362, 124, 394)
_DELETE_CUSTOM_BADGE_ROI = (92, 207, 124, 239)
_DETAIL_THUMB_BOX_BY_ROI = {
    _EXCHANGE_CUSTOM_BADGE_ROI: (35, 266, 143, 143),
    _DELETE_CUSTOM_BADGE_ROI: (35, 111, 143, 143),
}
_DETAIL_THUMB_ROI_OFFSET = (57, 96)
_DETAIL_THUMB_SIZE = (143, 143)


def _battle_vision():
    from extensions.hif import battle_vision

    return battle_vision


def _detail_thumb_box_for_roi(roi: Optional[tuple[int, int, int, int]]) -> Optional[list[int]]:
    """将详情页旧定制圆标 ROI 映射到 143×143 详情卡面缩略图框 [x, y, w, h]。"""
    if roi is None:
        return list(_DETAIL_THUMB_BOX_BY_ROI[_EXCHANGE_CUSTOM_BADGE_ROI])
    try:
        key = (int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3]))
    except (TypeError, ValueError, IndexError):
        return None
    mapped = _DETAIL_THUMB_BOX_BY_ROI.get(key)
    if mapped is not None:
        return list(mapped)
    dx, dy = _DETAIL_THUMB_ROI_OFFSET
    tw, th = _DETAIL_THUMB_SIZE
    return [key[0] - dx, key[1] - dy, tw, th]


def _detect_customized_badge_info(
    image,
    roi: Optional[tuple[int, int, int, int]] = None,
) -> tuple[Optional[bool], Optional[int]]:
    if image is None:
        return None, None
    frame = common.normalized_image(image)
    if frame is None:
        return None, None
    thumb_box = _detail_thumb_box_for_roi(roi)
    if thumb_box is None:
        return None, None
    return _battle_vision().detect_custom_badge(frame, thumb_box, card_kind="detail_thumb")


def _detect_customized_badge(
    image,
    roi: Optional[tuple[int, int, int, int]] = None,
) -> Optional[bool]:
    """识别详情卡面下方的绿色定制次数圆标；截图不可用时不猜测。"""
    customized, _ = _detect_customized_badge_info(image, roi)
    return customized


def _resolve_catalog_card_id(name: str) -> Optional[int]:
    if not isinstance(name, str) or not name.strip():
        return None
    try:
        catalog = common.load_strategy_catalog()
    except Exception:  # pylint: disable=broad-except
        return None
    return catalog.card_id(name)


def _record_passive_card_custom(
    name: str,
    customized: Optional[bool],
    custom_count: Optional[int],
) -> None:
    if customized is None:
        return
    card_id = _resolve_catalog_card_id(name)
    if card_id is None:
        return
    if customized is True:
        recorder = getattr(common, "record_task_card_custom", None)
        if callable(recorder):
            recorder(card_id, custom_count=custom_count, source="memory")
    elif customized is False:
        marker = getattr(common, "mark_task_card_uncustomized_possible", None)
        if callable(marker):
            marker(card_id)


@AgentServer.custom_action("ProduceHIF__ProduceHIFExchangeAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFExchangeAuto(CustomAction):
    """HIF 授业交换：滚动扫描卡组网格，按记录卡 a → 优先换出名单 → 基本卡 → 兜底替换旧卡（遵守逐卡定制保护）。"""

    CLICK_DELAY = 0.8
    SCAN_CLICK_DELAY = 0.35
    CARD_GRID = [  # 4列x3行网格卡中心(720x1280基准)
        (139, 697), (285, 697), (432, 697), (580, 697),
        (139, 843), (285, 843), (432, 843), (580, 843),
        (139, 990), (285, 990), (432, 990), (580, 990),
    ]
    NAME_ROI = [190, 260, 420, 48]     # 详情标题行；避开左侧卡面数字和右侧图标
    OCR_ALL = r"[^\n]+"
    TARGET = "基本"                    # 卡名含它才点替换(如 パフォーマンスの基本+)
    CHANGE_ROI = [0, 1050, 720, 180]
    CHANGE_EXPECTED = "チ[ェエヱ]ンジ"
    FALLBACK_CHANGE_POS = (530, 1160)  # 右侧深色交换按钮回退
    DETAIL_STABLE_COUNT = 2
    DETAIL_SAFE_STABLE_COUNT = 3
    DETAIL_STABLE_TIMEOUT = 3.0
    DETAIL_POLL_INTERVAL = 0.12
    DETAIL_SAFE_MIN_ELAPSED = 0.75
    PAGE_CLOSE_POLL_INTERVAL = 0.25
    SCROLL_SETTLE_POLL_INTERVAL = 0.25
    _scan_prev_name: Optional[str] = None
    PAGE_CLOSE_TIMEOUT = 6.0
    PAGE_CLOSE_STABLE_COUNT = 3
    SECOND_EXCHANGE_SCAN_PASSES = 2
    # 卡组列表滚动（按 720x1280 实机截图校准：可视区 y≈624-1098，行距146，卡高≈116）
    LIST_VIEW = (75, 624, 645, 1098)   # x0, y0, x1, y1；不含右侧滚动条
    ROW_CENTER_Y0 = 697                # 列表在顶部时第一行卡中心
    ROW_PITCH = 146
    COLUMN_X = (139, 285, 432, 580)
    ROW_CLICK_RANGE = (674, 1048)      # 卡中心在此范围内整张卡可见，才点击
    MAX_ROWS = 40
    SWIPE_X = 360
    SWIPE_SPAN = (1010, 870)           # 慢速上滑约一行；连惯性也须小于可测位移(可视区高-模板带≈344)
    SWIPE_DURATION = 1000
    SWIPE_END_HOLD = 350
    CELL_TILE_HALF = 56
    SCROLL_SETTLE_TIMEOUT = 2.0
    SHIFT_TEMPLATE_HEIGHT = 120
    SHIFT_OVERLAP_SCORE = 0.85         # 整个重叠区的相关度下限，排除错一行的匹配
    EMPTY_CELL_STD = 8                 # 卡组末行空位只有暗色背景（实机灰度标准差≤3，灰色眠気≈20）
    MAX_SCROLLS = 14
    EXCHANGE_ICON_TEMPLATE = "produce/exchange_icon.png"
    EXCHANGE_ICON_ROI = [0, 28, 182, 58]
    EXCHANGE_ICON_THRESHOLD = 0.7
    CUSTOM_BADGE_ROI = (92, 362, 124, 394)
    CHANGE_DIALOG_NODES = (
        "ProduceHIF__ProduceChangeDialog",
        "ProduceHIF__ProduceChangeDecide",
        "ProduceHIF__ProduceChangeResult",
    )
    CHANGE_DIALOG_TITLE_ROI = [35, 198, 540, 242]
    CHANGE_DIALOG_TITLE_EXPECTED = "スキルカードチェンジ確認"
    CHANGE_RESULT_ROI = [65, 920, 585, 140]
    CHANGE_RESULT_EXPECTED = r"にチェンジしました|を(?:獲得|削除|強化|コピー)(?:しました|されました)"
    CHANGE_CARD_GET_ROI = [60, 480, 600, 260]
    CHANGE_CARD_GET_EXPECTED = r"受け取る.+を選"
    ACTIVE_EXCHANGE_GUARD_SECONDS = 20.0
    _active_exchange_task_id = None
    _active_exchange_until = 0.0
    VALID_SWAP_OUT_UPGRADE_POLICIES = ("prefer_unupgraded", "inherit_for_preferred", "prefer_upgraded")
    VALID_SWAP_OUT_CARD_UPGRADE_PREFS = ("inherit", "prefer_unupgraded", "prefer_upgraded")

    @classmethod
    def _arm_active_exchange_guard(cls, task_id=None) -> None:
        """授业主动点击チェンジ并确认离页后开启同任务 20s 保护窗，抑制随机换卡撤回误伤。"""
        if task_id is None:
            task_id = common._CURRENT_TASK_ID.get()
        if task_id is None or isinstance(task_id, bool):
            return
        cls._active_exchange_task_id = task_id
        cls._active_exchange_until = time.monotonic() + float(cls.ACTIVE_EXCHANGE_GUARD_SECONDS)

    @classmethod
    def _clear_active_exchange_guard(cls) -> None:
        """清空授业主动换卡时间窗护栏。"""
        cls._active_exchange_task_id = None
        cls._active_exchange_until = 0.0

    @classmethod
    def is_active_exchange_guard_active(cls, task_id) -> bool:
        """纯只读查询指定 task_id 是否处于授业主动换卡 20s 护栏内（拒 None/bool，精确支持 task_id=0）。"""
        if task_id is None or isinstance(task_id, bool):
            return False
        recorded = cls._active_exchange_task_id
        if recorded is None or isinstance(recorded, bool) or task_id != recorded:
            return False
        try:
            return time.monotonic() < float(cls._active_exchange_until)
        except (TypeError, ValueError):
            return False

    @classmethod
    def _has_exchange_icon(cls, context: Context, image) -> Optional[bool]:
        """检验顶部 produce/exchange_icon.png 锚点，防止误入战斗内移动/保留选牌页；无法检测时返回 None。"""
        if image is None or not callable(getattr(context, "run_recognition", None)):
            return None
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "template": cls.EXCHANGE_ICON_TEMPLATE,
                        "roi": list(cls.EXCHANGE_ICON_ROI),
                        "threshold": cls.EXCHANGE_ICON_THRESHOLD,
                    }
                },
            )
            return bool(reco and reco.hit)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF交换: 检查交换页顶部图标异常：{exc}")
            return None

    @classmethod
    def _customized_card(cls, image) -> Optional[bool]:
        """识别详情卡面下方的绿色定制次数圆标；截图不可用时不猜测。"""
        return _detect_customized_badge(image, cls.CUSTOM_BADGE_ROI)

    def _customized_card_info(self, image) -> tuple[Optional[bool], Optional[int]]:
        """获取 (customized, custom_count)；兼容单测对 _customized_card 的实例/类级打桩。"""
        default_fn = ProduceHIF__ProduceHIFExchangeAuto._customized_card.__func__
        current = getattr(self, "_customized_card", None)
        if getattr(current, "__func__", None) is not default_fn:
            customized = current(image)
            if customized is True:
                return True, None
            if customized is False:
                return False, 0
            return None, None
        return _detect_customized_badge_info(image, self.CUSTOM_BADGE_ROI)

    @classmethod
    def _empty_cell(cls, image, pos) -> bool:
        """卡格中心只有暗色背景时为空位；截图不可用时不判空。"""
        return common._hif_empty_card_cell(image, pos, cls.EMPTY_CELL_STD)

    @classmethod
    def _disabled_cell(cls, image, pos) -> bool:
        """检测卡组方格暗幕（不可换出灰态卡）；非真实截图或非 9:16 帧时不判灰。"""
        if not _is_image_array(image):
            return False
        frame = common.normalized_image(image)
        if frame is None:
            return False
        half = cls.CELL_TILE_HALF
        x, y = int(pos[0]), int(pos[1])
        return common.deck_card_disabled(frame, [x - half, y - half, half * 2, half * 2])

    def _read_name(self, context, image) -> str:
        """OCR 中部详情卡名带, 返回拼接文本；读不到返回 "". """
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {"recognition": "OCR", "roi": self.NAME_ROI, "expected": self.OCR_ALL}},
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF交换: 卡名识别异常：{e}")
            return ""
        if not (reco and reco.hit and reco.filtered_results):
            return ""
        return "".join(r.text for r in reco.filtered_results)

    def _click_text(self, context, image, roi, expected, fallback, label: Optional[str] = None) -> bool:
        """OCR 定位 expected 文本并点击其框中心；失败回退 fallback。返回是否 OCR 命中。"""
        display_label = label or ("チェンジ" if expected == self.CHANGE_EXPECTED else expected)
        self._check_stop(context)
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {"recognition": "OCR", "roi": roi, "expected": expected}},
            )
            if reco and reco.hit and reco.filtered_results:
                valid_boxes = [
                    box
                    for r in reco.filtered_results
                    if (box := common.coerce_box4(getattr(r, "box", None), require_positive=True)) is not None
                ]
                if valid_boxes:
                    box = sorted(valid_boxes, key=lambda b: b[0])[0]
                    x = box[0] + box[2] // 2
                    y = box[1] + box[3] // 2
                    _log_debug(f"HIF交换: 点击「{display_label}」(expected={expected}) @ ({x}, {y})")
                    common.click_running(context, x, y, delay=self.CLICK_DELAY)
                    self._check_stop(context)
                    return True
        except Exception as e:  # pylint: disable=broad-except
            _log_debug(f"HIF交换: 识别「{display_label}」(expected={expected})异常 {e!r}")
            logger.warning(f"HIF交换: 识别「{display_label}」按钮异常：{e}")
        _log_debug(f"HIF交换: 未识别到「{display_label}」(expected={expected})，按默认位置点击 @ {fallback}")
        logger.info(f"HIF交换: 未识别到「{display_label}」按钮，按默认位置点击")
        common.click_running(context, fallback[0], fallback[1], delay=self.CLICK_DELAY)
        self._check_stop(context)
        return False

    def _reset_scan_state(self) -> None:
        self._scan_prev_name = ""
        self._scan_click_at = None
        self._scan_click_delay = 0.0

    def _wait_stable_name(self, context: Context) -> tuple:
        """等待被换卡详情名连续稳定，避免读取上一张卡的残留详情。"""
        def read_frame():
            image = common._hif_nonbattle_screencap(context)
            return image, self._read_name(context, image)

        return _wait_tiered_stable_name(
            self,
            context,
            read_frame,
            raise_on_stop=True,
            timeout_warning="HIF交换: 被换卡名在等待时间内未稳定，本格按未识别处理",
        )

    @classmethod
    def _exchange_transition_visible(cls, context: Context, image) -> bool:
        """检测换卡确认弹窗或换卡结果浮层，用于判定已离开选卡态。"""
        if image is None or not callable(getattr(context, "run_recognition", None)):
            return False
        get_node = getattr(context, "get_node_data", None)
        for node in cls.CHANGE_DIALOG_NODES:
            if callable(get_node):
                try:
                    if not get_node(node):
                        continue
                except Exception:  # pylint: disable=broad-except
                    pass
            try:
                reco = context.run_recognition(node, image)
                if reco and getattr(reco, "hit", False):
                    return True
            except Exception:  # pylint: disable=broad-except
                continue
        return bool(
            ui_ops.read_ocr(
                context, image, cls.CHANGE_DIALOG_TITLE_ROI, cls.CHANGE_DIALOG_TITLE_EXPECTED, log_label="HIF交换"
            )
            or ui_ops.read_ocr(
                context, image, cls.CHANGE_RESULT_ROI, cls.CHANGE_RESULT_EXPECTED, log_label="HIF交换"
            )
            or ui_ops.read_ocr(
                context, image, cls.CHANGE_CARD_GET_ROI, cls.CHANGE_CARD_GET_EXPECTED, log_label="HIF交换"
            )
        )

    @classmethod
    def _exchange_page_visible(cls, context: Context, image) -> bool:
        """判断是否仍在换卡选卡页：仅出现确认弹窗/结果浮层或 exchange_icon 消失才视为已离开。"""
        if cls._exchange_transition_visible(context, image):
            return False
        icon_visible = cls._has_exchange_icon(context, image)
        if icon_visible is False:
            return False
        if icon_visible is True:
            # 顶部 exchange_icon 仍在且未见弹窗/结果浮层，不因 choose_move_cards.png 选卡消失而假关闭。
            return True
        try:
            reco = context.run_recognition("ProduceHIF__ProduceHIFExchangeFlag", image)
            return bool(reco and reco.hit)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF交换: 检查交换页状态异常：{e}")
            return True

    def _wait_exchange_closed(self, context: Context) -> bool:
        """等待交换页连续稳定消失，确认点击已生效后才推进换卡阶段。"""
        deadline = time.time() + self.PAGE_CLOSE_TIMEOUT
        closed_count = 0
        while time.time() < deadline:
            self._check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            if not self._exchange_page_visible(context, image):
                closed_count += 1
                if closed_count >= self.PAGE_CLOSE_STABLE_COUNT:
                    return True
            else:
                closed_count = 0
            if not common.wait_running(context, self.PAGE_CLOSE_POLL_INTERVAL):
                raise _ExchangeStopped()
        return False

    def _replacement_targets(self, context: Context, include_recorded_a: bool = True) -> list:
        """返回本次可替换卡名，顺序即优先级。"""
        swap = ProduceHIF__ProduceHIFCardSwapAuto
        targets = []
        if (
            include_recorded_a
            and swap._tracked_swap_enabled(context)
            and swap._delete_card_swap_matches_task()
            and swap._delete_card_exchange_count == 1
        ):
            card_a = swap._delete_card_a
            if card_a:
                targets.append(card_a)
                logger.info(f"HIF换卡: 第2次授业换卡，优先查找首次换入卡「{card_a}」")
            else:
                logger.warning("HIF换卡: 第2次授业换卡未记录首次换入卡，继续查找优先换出名单与基本卡")
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        view = common._safe_profession_view(
            profession,
            legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
            default_legacy_name="cards_priority.json",
        )
        if view is not None:
            panel_names = []
            for name in view["acquisition"].get("swap_out_card_names", []):
                if isinstance(name, str) and name.strip() and not any(
                    swap.remembered_card_name_hit(name, existing) for existing in targets
                ):
                    panel_names.append(name.strip())
                    targets.append(name.strip())
            _log_debug(f"HIF交换: 职业={profession}，优先换出名单={_display_card_names(panel_names)}")
            return [*targets, self.TARGET]
        try:
            config = common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
            profiles = config.get("swap_out_priority_profiles") or {}
            names = profiles.get(profession, []) if isinstance(profiles, dict) else []
            panel_names = []
            if isinstance(names, list):
                for name in names:
                    if isinstance(name, str) and name.strip() and not any(
                        swap.remembered_card_name_hit(name, existing) for existing in targets
                    ):
                        panel_names.append(name.strip())
                        targets.append(name.strip())
            _log_debug(f"HIF交换: 职业={profession}，优先换出名单={_display_card_names(panel_names)}")
        except (OSError, json.JSONDecodeError) as error:
            logger.warning(f"HIF交换: 读取优先换出名单失败，沿用已有换出规则：{error}")
        return [*targets, self.TARGET]

    def _confirm_exchange(self, context: Context, image) -> bool:
        """点击チェンジ，并在删卡模式中推进已完成换出次数。"""
        self._check_stop(context)
        _hif_recovery.pending = '授业交换提交'
        self._click_text(
            context, image, self.CHANGE_ROI, self.CHANGE_EXPECTED,
            self.FALLBACK_CHANGE_POS,
        )
        if not self._wait_exchange_closed(context):
            if not common._hif_observe_result(context, lambda frame: not self._exchange_page_visible(context, frame)
                    and bool(common._hif_safe_scene(context, frame, exclude=('ProduceHIFExchangeFlag',)))):
                # 交换页仍在时无法判断チェンジ是否生效，不交回入口重放。
                if not common._hif_timeout(context, 'ProduceHIFExchangeFlag', '交换提交后', '未确认交换页关闭，不重复チェンジ',
                                           still_there=lambda frame: self._exchange_page_visible(context, frame)):
                    return False
        _hif_recovery.pending = None
        self.__class__._arm_active_exchange_guard(getattr(self, "_active_run_task_id", None))
        ProduceHIF__ProduceHIFCardSwapAuto._clear_incoming_swap_card()
        ProduceHIF__ProduceHIFCardSwapAuto.finish_delete_card_exchange(
            ProduceHIF__ProduceHIFCardSwapAuto._tracked_swap_enabled(context)
        )
        return True

    def _swap_out_options(self, context: Context) -> dict:
        """按职业读取逐卡版本规则；优先消费 Schema v2（自动纳入 protect_from_swap_out 保护）。"""
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        view = common._safe_profession_view(
            profession,
            legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
            default_legacy_name="cards_priority.json",
        )
        if view is not None:
            return dict(view["acquisition"].get("swap_out_options", {}))
        try:
            config = common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
            profiles = config.get("swap_out_options_profiles", {})
            rules = profiles.get(profession, {}) if isinstance(profiles, dict) else {}
            return {
                ProduceHIF__ProduceHIFCardSwapAuto._canonical_remembered_card_name(name): (
                    rule.get("prefer_uncustomized", True) is not False,
                    rule.get("allow_customized", True) is True,
                )
                for name, rule in rules.items() if isinstance(rule, dict)
            } if isinstance(rules, dict) else {}
        except (OSError, json.JSONDecodeError) as error:
            logger.warning(f"HIF交换: 读取定制卡换出保护规则失败，使用保护默认值：{error}")
            return {}

    def _swap_out_upgrade_settings(self, context: Context) -> tuple[str, dict[str, str]]:
        """读取当前职业换出强化策略与逐卡强化偏好（默认 prefer_unupgraded / 空覆写）。"""
        try:
            profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        except Exception:  # pylint: disable=broad-except
            return "prefer_unupgraded", {}
        view = common._safe_profession_view(
            profession,
            legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
            default_legacy_name="cards_priority.json",
        )
        if not isinstance(view, dict):
            return "prefer_unupgraded", {}
        acq = view.get("acquisition")
        if not isinstance(acq, dict):
            return "prefer_unupgraded", {}
        raw_policy = acq.get("swap_out_upgrade_policy")
        policy = (
            raw_policy
            if isinstance(raw_policy, str) and raw_policy in self.VALID_SWAP_OUT_UPGRADE_POLICIES
            else "prefer_unupgraded"
        )
        raw_prefs = acq.get("swap_out_upgrade_preferences")
        prefs: dict[str, str] = {}
        if isinstance(raw_prefs, dict):
            for raw_key, raw_pref in raw_prefs.items():
                if not isinstance(raw_key, str) or not isinstance(raw_pref, str):
                    continue
                if raw_pref not in self.VALID_SWAP_OUT_CARD_UPGRADE_PREFS or raw_pref == "inherit":
                    continue
                base = ProduceHIF__ProduceHIFCardSwapAuto._canonical_remembered_card_name(raw_key)
                if base:
                    prefs[base] = raw_pref
        return policy, prefs

    def _check_stop(self, context: Context) -> None:
        if common._hif_stopping(context):
            raise _ExchangeStopped()

    def _list_image(self, context: Context):
        """截取交换页并归一化至 720×1280；截图不可用或非 9:16 时返回 None，此时不滚动列表。"""
        try:
            image = common._hif_nonbattle_screencap(context)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF交换: 获取列表截图异常，暂不滚动卡组：{e}")
            return None
        return common.normalized_image(image)

    @classmethod
    def _list_still(cls, first, second) -> bool:
        return common._hif_list_still(first, second, cls.LIST_VIEW)

    @classmethod
    def _scroll_shift(cls, before, after, direction: int) -> Optional[int]:
        """测卡组列表实际位移（上移为正）；算法见 common._hif_list_scroll_shift。"""
        return common._hif_list_scroll_shift(before, after, direction, cls.LIST_VIEW,
                                             cls.SHIFT_TEMPLATE_HEIGHT, cls.SHIFT_OVERLAP_SCORE)

    def _settled_list_image(self, context: Context):
        """滑动后先拍首帧再间隔采样，等列表连续两帧不动，避开惯性和回弹。"""
        deadline = time.monotonic() + self.SCROLL_SETTLE_TIMEOUT
        logical_wait = 0.0
        last = None
        while True:
            self._check_stop(context)
            image = self._list_image(context)
            if image is None:
                return None
            if last is not None and self._list_still(last, image):
                return image
            last = image
            remaining = min(deadline - time.monotonic(), self.SCROLL_SETTLE_TIMEOUT - logical_wait)
            if remaining <= 1e-9:
                return last
            step = min(self.SCROLL_SETTLE_POLL_INTERVAL, remaining)
            before_wait = time.monotonic()
            if not common.wait_running(context, step):
                raise _ExchangeStopped()
            actual_wait = max(0.0, time.monotonic() - before_wait)
            logical_wait += max(step, actual_wait)

    def _save_scroll_images(self, before, after) -> None:
        if cv2 is None:
            return
        try:
            folder = os.path.join(common.BASE_DIR, "debug", "custom", "hif_exchange_scroll")
            os.makedirs(folder, exist_ok=True)
            stamp = time.time_ns()
            for label, image in (("before", before), ("after", after)):
                if image is not None:
                    cv2.imwrite(os.path.join(folder, f"{stamp}_{label}.png"), image)
            _log_debug(f"HIF交换: 已保存滚动前后截图 {folder}\\{stamp}_*.png")
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF交换: 保存滚动截图失败：{e}")

    def _swipe_list(self, context: Context, direction: int) -> bool:
        self._check_stop(context)
        start, end = self.SWIPE_SPAN if direction > 0 else self.SWIPE_SPAN[::-1]
        return common.swipe_running(
            context, self.SWIPE_X, start, self.SWIPE_X, end, self.SWIPE_DURATION, end_hold=self.SWIPE_END_HOLD
        )

    def _recover_top(self, context: Context) -> None:
        """位移无法确认时列表可能已移动：上滑到列表不再移动，重新以顶部为基准；仍无法确认时不再按坐标点卡。"""
        for _ in range(self.MAX_SCROLLS + 2):
            self._check_stop(context)
            before = self._list_image(context)
            if before is None or not self._swipe_list(context, -1):
                break
            after = self._settled_list_image(context)
            if after is not None and self._list_still(before, after):
                self._list_offset = 0
                logger.debug("HIF交换: 已滑回卡组列表顶部，按顶部重新定位")
                return
        self._list_offset = None
        logger.warning("HIF交换: 未能确认回到卡组列表顶部，不再按坐标点卡")

    def _scroll_list(self, context: Context, direction: int) -> Optional[int]:
        """direction=1 查看下方卡、-1 回到上方；返回实测位移，0 表示已到尽头，None 表示无法确认。"""
        prefetched = getattr(self, "_scroll_prefetched_before", None)
        self._scroll_prefetched_before = None
        self._check_stop(context)
        if self._list_offset is None:
            return None
        before = common.normalized_image(prefetched) if prefetched is not None else None
        if before is None:
            before = self._list_image(context)
        if before is None:
            return None
        if not self._swipe_list(context, direction):
            logger.warning("HIF交换: 卡组列表滑动失败，不再滚动")
            return None
        after = self._settled_list_image(context)
        delta = self._scroll_shift(before, after, direction)
        if delta is None:
            logger.warning("HIF交换: 无法确认卡组列表滚动位移，停止滚动以免点错位置")
            self._save_scroll_images(before, after)
            self._recover_top(context)
            return None
        if delta == 0 and direction < 0:
            self._list_offset = 0  # 已到顶部，消除累计误差
        else:
            self._list_offset += delta
        logger.debug(f"HIF交换: 卡组列表{'下' if direction > 0 else '上'}滑，实测位移={delta}，当前偏移={self._list_offset}")
        return delta

    def _visible_rows(self) -> list:
        """返回当前整行可点的 (行号, 卡中心y)。"""
        low, high = self.ROW_CLICK_RANGE
        rows = []
        for row in range(self.MAX_ROWS):
            y = self.ROW_CENTER_Y0 + row * self.ROW_PITCH - self._list_offset
            if low <= y <= high:
                rows.append((row, y))
        return rows

    def _ensure_visible(self, context: Context, location) -> Optional[tuple]:
        """把扫描时记下的卡格滚回可点范围，返回当前坐标；无法确认时返回 None。"""
        offset, (x, y) = location
        low, high = self.ROW_CLICK_RANGE
        for _ in range(self.MAX_SCROLLS + 1):
            if self._list_offset is None:
                return None
            if offset == self._list_offset:
                return x, y
            current = y + offset - self._list_offset
            if low <= current <= high:
                return x, current
            if not self._scroll_list(context, 1 if current > high else -1):
                return None
        return None

    def _scroll_to_top(self, context: Context) -> bool:
        for _ in range(self.MAX_SCROLLS + 1):
            if self._list_offset == 0:
                return True
            delta = self._scroll_list(context, -1)
            if delta is None:
                return self._list_offset == 0
            if delta == 0:
                return True
        return self._list_offset == 0

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        self._active_run_task_id = getattr(getattr(argv, "task_detail", None), "task_id", None)
        try:
            return self._run_exchange(context)
        except _ExchangeStopped:
            logger.info("HIF交换: 任务已停止，保留交换页现场，不再点卡或チェンジ")
            return False
        finally:
            self._active_run_task_id = None

    def _run_exchange(self, context: Context) -> bool:
        entry_image = self._list_image(context)
        if self._has_exchange_icon(context, entry_image) is False:
            _log_debug("HIF交换: 未检测到顶部交换图标(produce/exchange_icon.png)")
            logger.warning("HIF交换: 未检测到交换页顶部图标，跳过以防误操作其他页面")
            return True
        swap = ProduceHIF__ProduceHIFCardSwapAuto
        options = self._swap_out_options(context)
        global_upgrade_policy, card_upgrade_prefs = self._swap_out_upgrade_settings(context)
        incoming = swap._get_incoming_swap_card_for_task()
        if incoming is None and swap._last_incoming_swap_card is not None:
            swap._clear_incoming_swap_card()
        swap_active = swap._delete_card_swap_matches_task()
        is_consult_delete = swap._delete_card_enabled(context)
        is_prefer_first_out = swap._wanted_card_swap_enabled(context)
        exchange_count = swap._delete_card_exchange_count
        # 相谈删卡模式下 Swap#1(a) 与 Swap#2(b) 均注定弃置，绝不消耗强化 +。
        is_consult_delete_swap = bool(
            (swap_active or incoming is not None) and is_consult_delete and exchange_count in (0, 1)
        )
        # 第二次优先获取卡模式下 Swap#1(a) 是给 Swap#2 继承强化的中转载体。
        is_prefer_first_out_swap1 = bool(swap_active and is_prefer_first_out and exchange_count == 0)

        incoming_name = incoming[1] if incoming is not None else ""
        incoming_is_preferred = bool(incoming[2]) if incoming is not None else False
        incoming_is_upgraded = bool(incoming[3]) if incoming is not None else False
        incoming_is_upgradable = bool(incoming[4]) if incoming is not None else False
        incoming_can_inherit = bool(incoming is not None and not incoming_is_upgraded and incoming_is_upgradable)

        if is_consult_delete_swap:
            global_effective_pref = "prefer_unupgraded"
        elif global_upgrade_policy == "prefer_upgraded" and incoming_can_inherit:
            global_effective_pref = "prefer_upgraded"
        elif (
            global_upgrade_policy == "inherit_for_preferred"
            and incoming_can_inherit
            and (incoming_is_preferred or is_prefer_first_out_swap1)
        ):
            global_effective_pref = "prefer_upgraded"
        else:
            global_effective_pref = "prefer_unupgraded"

        def effective_upgrade_pref(base_name: str) -> str:
            if is_consult_delete_swap:
                return "prefer_unupgraded"
            override = card_upgrade_prefs.get(base_name, "inherit")
            if override == "prefer_unupgraded":
                return "prefer_unupgraded"
            if override == "prefer_upgraded":
                if incoming is not None and (incoming_is_upgraded or not incoming_is_upgradable):
                    return "prefer_unupgraded"
                return "prefer_upgraded"
            return global_effective_pref

        def inherit_log_suffix(chosen_name: str, eff_pref: str) -> str:
            if eff_pref == "prefer_upgraded":
                target_desc = (
                    f"首次换入中转卡「{incoming_name}」"
                    if is_prefer_first_out_swap1 and incoming_name
                    else (f"「{incoming_name}」" if incoming_name else "新换入卡")
                )
                if _is_upgraded_name(chosen_name):
                    return f"（为{target_desc}触发继承强化+，已换出强化版）"
                return f"（为{target_desc}尝试触发继承强化+，无强化版可换，改换未强化版）"
            if is_consult_delete_swap and global_upgrade_policy != "prefer_unupgraded":
                return "（相谈删卡模式不触发继承强化+，优先换出未强化版）"
            if global_upgrade_policy == "prefer_unupgraded":
                return ""
            if incoming is not None:
                if incoming_is_upgraded:
                    return f"（换入「{incoming_name}」已是强化版，无需继承 +，优先换出未强化版）"
                if not incoming_is_upgradable:
                    return f"（换入「{incoming_name}」不可强化，无需继承 +，优先换出未强化版）"
                if (
                    global_upgrade_policy == "inherit_for_preferred"
                    and not incoming_is_preferred
                    and not is_prefer_first_out_swap1
                ):
                    return f"（换入「{incoming_name}」不在优先获取名单，未触发继承 +，优先换出未强化版）"
            base = swap._canonical_remembered_card_name(chosen_name)
            if card_upgrade_prefs.get(base) == "prefer_unupgraded":
                return "（按单卡强化偏好，优先换出未强化版）"
            return "（优先换出未强化版）"

        self._list_offset = 0  # 交换页打开时卡组列表在顶部
        self._reset_scan_state()
        logged_protected_skips: set[str] = set()
        last_custom_info: tuple[Optional[bool], Optional[int]] = (None, None)

        def version_rank(image, name):
            nonlocal last_custom_info
            base = swap._canonical_remembered_card_name(name)
            prefer_plain, allow_custom = options.get(base, (True, True))
            customized, custom_count = self._customized_card_info(image)
            last_custom_info = (customized, custom_count)
            _record_passive_card_custom(name, customized, custom_count)
            eff_pref = effective_upgrade_pref(base)
            is_upgraded = _is_upgraded_name(name)
            if eff_pref == "prefer_upgraded":
                upgrade_rank = 0 if (is_upgraded or not _is_card_upgradable(name)) else 1
            else:
                upgrade_rank = 1 if is_upgraded else 0
            if customized is None:
                logger.debug(f"HIF交换: 「{name}」定制标记未确认，按非定制卡处理")
                return (0, upgrade_rank)
            if customized and not name:
                logger.info("HIF交换: 已识别为定制版，但卡名未确认，跳过")
                return None
            card_label = (
                common.format_card_log_label(name, upgraded=True, customized=customized, custom_count=custom_count)
                if (name and str(name).strip()) else ""
            )
            if customized and not allow_custom:
                logger.debug(f"HIF交换: 「{card_label}」有定制标记，受换出保护，跳过")
                if card_label not in logged_protected_skips:
                    logged_protected_skips.add(card_label)
                    logger.info(f"HIF交换: 「{card_label}」已定制且受换出保护，跳过")
                return None
            if customized:
                logger.debug(f"HIF交换: 「{card_label}」有定制标记，策略允许换出定制版")
            return (int(customized and prefer_plain), upgrade_rank)

        targets = self._replacement_targets(context)
        primary_targets = targets[:-1]
        fallback_target = targets[-1]
        profession, priority_names, custom_names = _load_card_fallback_context(context)
        card_meta = card_fallback.load_card_metadata()
        # 卡格位置记为 (扫描时列表偏移, 坐标)，滚动后按实测偏移换算，不沿用旧坐标。
        state = {
            "fallback": None,
            "fallback_version": None,
            "fallback_name": "",
            "fallback_pref": "prefer_unupgraded",
            "fallback_custom": None,
            "fallback_custom_count": None,
            "safe": None,
            "safe_name": "",
            "safe_version": None,
            "safe_rank": None,
            "safe_reason": "",
            "safe_pref": "prefer_unupgraded",
            "safe_custom": None,
            "safe_custom_count": None,
            "best": None,
            "last_empty": False,
            "last_disabled": False,
            "last_before_image": None,
        }
        recorded_a = bool(
            ProduceHIF__ProduceHIFCardSwapAuto._tracked_swap_enabled(context)
            and ProduceHIF__ProduceHIFCardSwapAuto._delete_card_swap_matches_task()
            and ProduceHIF__ProduceHIFCardSwapAuto._delete_card_exchange_count == 1
            and ProduceHIF__ProduceHIFCardSwapAuto._delete_card_a
        )
        scan_passes = self.SECOND_EXCHANGE_SCAN_PASSES if recorded_a else 1

        def target_label(rank: int) -> str:
            if recorded_a and rank == 0:
                return "首次换入卡"
            return f"优先换出卡（第{rank + 1 - int(recorded_a)}位）"

        def best_found() -> bool:
            return state["best"] is not None and state["best"][:2] == (0, (0, 0))

        def scan_cell(label: str, pos):
            """点一格并按卡名归类；基本卡可直接替换时返回 True。"""
            self._check_stop(context)
            state["last_empty"] = False
            state["last_disabled"] = False
            state["last_before_image"] = None
            pre_image = self._list_image(context)
            if self._empty_cell(pre_image, pos):
                state["last_empty"] = True
                logger.debug(f"HIF交换: {label}为空位，不点开")
                return False
            if self._disabled_cell(pre_image, pos):
                state["last_disabled"] = True
                state["last_before_image"] = pre_image
                logger.debug(f"HIF交换: {label}为置灰不可选卡，不点开")
                return False
            self._scan_click_at = time.monotonic()
            self._scan_click_delay = self.SCAN_CLICK_DELAY
            common.click_running(context, pos[0], pos[1], delay=self.SCAN_CLICK_DELAY)
            self._check_stop(context)
            image, name = self._wait_stable_name(context)
            if self._empty_cell(image, pos):
                # 末行空位点了不换选中卡，详情仍是上一张，不能记成该位置的卡。
                state["last_empty"] = True
                logger.debug(f"HIF交换: {label}为空位，跳过")
                return False
            state["last_before_image"] = (
                image if pre_image is not None and getattr(image, "shape", None) == (1280, 720, 3) else pre_image
            )
            if self._disabled_cell(image, pos):
                state["last_disabled"] = True
                logger.debug(f"HIF交换: {label}为置灰不可选卡，跳过")
                return False
            self._scan_prev_name = _normalize_scan_name(name) if name else ""
            version = version_rank(image, name)
            if version is None:
                logger.debug(f"HIF交换: {label} 卡名=[{name}] → 跳过")
                return False
            cell_custom, cell_custom_count = last_custom_info
            base = swap._canonical_remembered_card_name(name)
            eff_pref = effective_upgrade_pref(base)
            custom_rank, upgrade_rank = version
            location = (self._list_offset, pos)
            removal_score, removal_reason = _rank_removal_with_upgrade_pref(
                name,
                profession=profession,
                custom_card_names=custom_names,
                priority_card_names=priority_names,
                metadata=card_meta,
                upgrade_preference=eff_pref,
            )
            # 严格守序：受保护卡(负分) > custom_rank（绝不为继承+牺牲定制卡）> 稀有度/回退分 > upgrade_rank > 网格位。
            candidate_rank = (1 if removal_score < 0 else 0, custom_rank, -removal_score, upgrade_rank)
            if state["safe"] is None or candidate_rank < state["safe_rank"]:
                state.update(
                    safe=location,
                    safe_name=name,
                    safe_version=version,
                    safe_rank=candidate_rank,
                    safe_reason=removal_reason,
                    safe_pref=eff_pref,
                    safe_custom=cell_custom,
                    safe_custom_count=cell_custom_count,
                )
            normalized_name = "".join((name or "").split())
            rank = next((rank for rank, target in enumerate(primary_targets)
                         if ProduceHIF__ProduceHIFCardSwapAuto.remembered_card_name_hit(name, target)), None)
            if rank is not None:
                verdict = f"命中{target_label(rank)}「{name}」"
                if state["best"] is None or (rank, version) < state["best"][:2]:
                    state["best"] = (
                        rank,
                        version,
                        location,
                        primary_targets[rank],
                        name,
                        eff_pref,
                        cell_custom,
                        cell_custom_count,
                    )
                    _log_debug(f"HIF交换: {label} 卡名=[{name}] → {verdict}")
                else:
                    logger.debug(f"HIF交换: {label} 卡名=[{name}] → {verdict}，不优于已记录的候选")
                return False
            if fallback_target and fallback_target in normalized_name:
                if not primary_targets and version == (0, 0):
                    note = inherit_log_suffix(name, eff_pref)
                    name_label = (
                        common.format_card_log_label(
                            name, upgraded=True, customized=cell_custom, custom_count=cell_custom_count
                        )
                        if (name and str(name).strip()) else ""
                    )
                    _log_debug(f"HIF交换: {label} 命中基本卡「{name_label}」直接替换")
                    logger.info(f"HIF交换: 换出基本卡「{name_label}」{note}")
                    state["confirm_image"] = image
                    return True
                if state["fallback"] is None or version < state["fallback_version"]:
                    state.update(
                        fallback=location,
                        fallback_version=version,
                        fallback_name=name,
                        fallback_pref=eff_pref,
                        fallback_custom=cell_custom,
                        fallback_custom_count=cell_custom_count,
                    )
                    _log_debug(f"HIF交换: {label} 卡名=[{name}] → 命中基本卡，先保留并继续扫描优先换出名单")
                else:
                    logger.debug(f"HIF交换: {label} 卡名=[{name}] → 命中基本卡，不优于已保留的基本卡")
                return False
            logger.debug(f"HIF交换: {label} 卡名=[{name}] → 非目标卡")
            return False

        for scan_pass in range(scan_passes):
            if scan_pass:
                if not self._scroll_to_top(context):
                    logger.warning("HIF交换: 第二轮扫描前未能确认回到列表顶部，沿用第一轮结果")
                    break
                self._reset_scan_state()
            scanned_rows = {0, 1, 2}  # CARD_GRID 即顶部三行
            page0_last_empty = False
            page0_last_disabled = False
            page0_before_image = None
            for i, pos in enumerate(self.CARD_GRID):
                if scan_cell(f"第{scan_pass + 1}轮第{i + 1}格", pos):
                    return self._confirm_exchange(context, state["confirm_image"])
                if best_found():
                    break
                if i == 11:
                    page0_last_empty = state["last_empty"]
                    page0_last_disabled = state["last_disabled"]
                    page0_before_image = state["last_before_image"]
            if page0_last_empty:
                logger.debug(f"HIF交换: 第{scan_pass + 1}轮第12格为空位（卡组≤11张），跳过下滑")
                continue
            if page0_last_disabled:
                logger.debug(f"HIF交换: 第{scan_pass + 1}轮第12格为置灰不可选卡，跳过下滑")
                continue
            scroll_before = page0_before_image
            for _ in range(self.MAX_SCROLLS):
                if best_found():
                    break
                self._scroll_prefetched_before = scroll_before
                scroll_before = None
                try:
                    delta = self._scroll_list(context, 1)
                finally:
                    self._scroll_prefetched_before = None
                if not delta:
                    break
                reached_end = False
                for row, y in self._visible_rows():
                    if row in scanned_rows:
                        continue
                    scanned_rows.add(row)
                    for column, x in enumerate(self.COLUMN_X):
                        if scan_cell(f"第{scan_pass + 1}轮第{row + 1}行第{column + 1}列", (x, y)):
                            return self._confirm_exchange(context, state["confirm_image"])
                        if best_found():
                            break
                        if state["last_empty"]:
                            reached_end = True
                            logger.debug(
                                f"HIF交换: 第{scan_pass + 1}轮第{row + 1}行第{column + 1}列为空位，结束下滑探测"
                            )
                            break
                        if state["last_disabled"]:
                            reached_end = True
                            logger.debug(
                                f"HIF交换: 第{scan_pass + 1}轮第{row + 1}行第{column + 1}列为置灰不可选卡，结束下滑探测"
                            )
                            break
                    if best_found() or reached_end:
                        break
                if reached_end:
                    break
            if best_found():
                break

        def reselect(location, label: str):
            pos = self._ensure_visible(context, location)
            if pos is None:
                logger.warning(f"HIF交换: 无法把{label}滚回可点范围，停止本次换出以免换错卡")
                return None
            self._check_stop(context)
            self._scan_prev_name = ""
            self._scan_click_at = time.monotonic()
            self._scan_click_delay = self.CLICK_DELAY
            common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
            self._check_stop(context)
            return self._wait_stable_name(context)

        def _merge_custom_label(base_name: str, scanned_custom, scanned_count) -> str:
            if not (base_name and str(base_name).strip()):
                return ""
            re_custom, re_count = last_custom_info
            if re_custom is True:
                return common.format_card_log_label(
                    base_name,
                    upgraded=True,
                    customized=True,
                    custom_count=re_count if re_count is not None else scanned_count,
                )
            if re_custom is False:
                return common.format_card_log_label(
                    base_name, upgraded=True, customized=False, custom_count=0
                )
            return common.format_card_log_label(
                base_name, upgraded=True, customized=scanned_custom, custom_count=scanned_count
            )

        if state["best"] is not None:
            rank, selected_version, location, target, best_ocr_name, best_pref, best_custom, best_custom_count = state["best"]
            note = inherit_log_suffix(best_ocr_name, best_pref)
            best_label = (
                common.format_card_log_label(
                    best_ocr_name, upgraded=True, customized=best_custom, custom_count=best_custom_count
                )
                if (best_ocr_name and str(best_ocr_name).strip()) else ""
            )
            _log_debug(f"HIF交换: 准备换出{target_label(rank)}「{best_label}」@ {location[1]}{note}")
            picked = reselect(location, f"「{best_label}」")
            if picked is None:
                return False
            image, name = picked
            if not ProduceHIF__ProduceHIFCardSwapAuto.remembered_card_name_hit(name, target):
                logger.warning(f"HIF交换: 重新选中「{best_label}」后卡名不符（实读「{name or '未识别'}」），停止换出以免换错卡")
                return False
            version = version_rank(image, name)
            if version is None or version > selected_version:
                logger.warning("HIF交换: 复核时卡牌定制/强化状态变化或不符合换出保护规则，停止换出")
                return False
            final_label = _merge_custom_label(best_ocr_name, best_custom, best_custom_count)
            logger.info(f"HIF交换: 换出{target_label(rank)}「{final_label}」{note}")
            return self._confirm_exchange(context, image)
        if state["fallback"] is not None:
            display_primary = _display_card_names(primary_targets)
            fallback_name = state["fallback_name"] or fallback_target
            note = inherit_log_suffix(fallback_name, state["fallback_pref"])
            picked = reselect(state["fallback"], "基本卡")
            if picked is None:
                return False
            image, name = picked
            if fallback_target not in "".join((name or "").split()):
                logger.warning(f"HIF交换: 重新选中基本卡后卡名不符（实读「{name or '未识别'}」），停止换出以免换错卡")
                return False
            version = version_rank(image, name)
            if version is None or version > state["fallback_version"]:
                logger.warning("HIF交换: 基本卡复核不符合换出保护规则，停止换出")
                return False
            final_label = _merge_custom_label(fallback_name, state["fallback_custom"], state["fallback_custom_count"])
            if display_primary:
                targets_text = "、".join(display_primary)
                logger.info(f"HIF交换: 未找到优先换出卡（{targets_text}），改换出基本卡「{final_label}」{note}")
            else:
                logger.info(f"HIF交换: 换出基本卡「{final_label}」{note}")
            return self._confirm_exchange(context, image)
        if state["safe"] is None:
            logger.warning("HIF交换: 未找到符合换出保护规则的可换出卡，停止换出")
            return False
        display_primary = _display_card_names(primary_targets)
        note = inherit_log_suffix(state["safe_name"], state["safe_pref"])
        reason_zh = _format_fallback_reason(state["safe_reason"])
        _log_debug(
            f"HIF交换: 完整卡组未找到优先换出卡与基本卡，拟换出备选卡「{state['safe_name']}」"
            f"@ {state['safe'][1]}（reason={state['safe_reason']}）{note}"
        )
        picked = reselect(state["safe"], "备选卡")
        if picked is None:
            return False
        image, name = picked
        if not swap.remembered_card_name_hit(name, state["safe_name"]):
            logger.warning(f"HIF交换: 重新选中备选卡后卡名不符（实读「{name or '未识别'}」），停止换出以免换错卡")
            return False
        version = version_rank(image, name)
        if version is None or version > state["safe_version"]:
            logger.warning("HIF交换: 备选卡复核不符合换出保护规则，停止换出")
            return False
        final_label = _merge_custom_label(state["safe_name"], state["safe_custom"], state["safe_custom_count"])
        if state["safe_rank"] is not None and state["safe_rank"][0] == 1:
            logger.warning(
                f"HIF交换: 卡组中已无可换出的非受保护卡，被迫兜底换出受保护卡「{final_label}」（{reason_zh}）{note}"
            )
        elif display_primary:
            targets_text = "、".join(display_primary)
            logger.info(
                f"HIF交换: 卡组中未找到优先换出卡（{targets_text}）与基本卡，改换出备选卡「{final_label}」（{reason_zh}）{note}"
            )
        else:
            logger.info(
                f"HIF交换: 卡组中未找到基本卡，改换出备选卡「{final_label}」（{reason_zh}）{note}"
            )
        return self._confirm_exchange(context, image)


@AgentServer.custom_action("ProduceHIF__ProduceHIFCardDeleteAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFCardDeleteAuto(CustomAction):
    """HIF 删卡页：全卡组滚动扫描；相谈入口删本轮记录卡 b；事件删卡按优先换出名单 → 定制保护 → 兜底删除。"""

    CLICK_DELAY = 0.8
    CARD_FIRST_POS = (138, 457)
    CARD_GRID = [
        (139, 457), (285, 457), (432, 457), (580, 457),
        (139, 604), (285, 604), (432, 604), (580, 604),
        (139, 750), (285, 750), (432, 750), (580, 750),
        (139, 897), (285, 897), (432, 897), (580, 897),
    ]
    CARD_NAME_ROI = [185, 95, 455, 70]
    OCR_ALL = r"[^\n]+"
    # 全卡组 4 列滚动几何（720x1280 基准：可视 4 行 y=457/604/750/897，底部模板带对齐第 4 行避开底栏）
    LIST_VIEW = (75, 384, 645, 965)
    ROW_CENTER_Y0 = 457
    ROW_PITCH = 147
    COLUMN_X = (139, 285, 432, 580)
    ROW_CLICK_RANGE = (434, 920)
    MAX_ROWS = 40
    SWIPE_X = 360
    SWIPE_SPAN = (890, 740)
    SWIPE_DURATION = 1000
    SWIPE_END_HOLD = 350
    CELL_TILE_HALF = 56
    SCROLL_SETTLE_TIMEOUT = 2.0
    SHIFT_TEMPLATE_HEIGHT = 120
    SHIFT_OVERLAP_SCORE = 0.85
    EMPTY_CELL_STD = 8
    MAX_SCROLLS = 14
    DISABLED_CARD_BRIGHT_RATIO = 0.05
    DISABLED_CARD_MEAN = 155
    CUSTOM_BADGE_ROI = (92, 207, 124, 239)
    RESPECT_SWAP_OUT_OPTIONS = True
    PREFER_CUSTOMIZED = False
    MAX_CUSTOM_COUNT = 3
    # 覆盖事件居中主钮（x=232..487）与相谈/确认弹窗右下主钮，y>=1095 避开底栏白底提示行。
    DELETE_ROI = [180, 1095, 520, 155]
    DELETE_EXPECTED = "削除|削除する|決定|選択する"
    CONFIRM_BUTTON_EXPECTED = "削除|削除する|決定|はい"
    CANCEL_ROI = [40, 1095, 320, 155]
    CANCEL_EXPECTED = "キャンセル|キヤンセル"
    REVERT_ROI = [40, 1040, 340, 210]
    REVERT_EXPECTED = "戻す|もどす"
    BUTTON_ACTIVE_MIN_VAL = 160
    BUTTON_ACTIVE_MIN_SAT = 60
    BUTTON_ACTIVE_COLOR_RATIO = 0.15
    DELETE_TITLE_ROI = [0, 0, 300, 100]
    DELETE_TITLE_EXPECTED = "削除"
    # 同时覆盖普通确认弹窗（y=500..720）与双卡预览高弹窗（y=180..500）；低位扩展带重叠 70px 覆盖短卡弹窗（y=650..850）。
    CONFIRM_TITLE_ROI = [25, 180, 670, 540]
    CONFIRM_TITLE_LOW_ROI = [25, 650, 670, 200]
    CONFIRM_TITLE_EXPECTED = "スキルカード削除|削除確認"
    CONFIRM_QUESTION_EXPECTED = "削除しますか"
    CARD_GET_PROMPT_ROI = [60, 480, 600, 260]
    CARD_GET_PROMPT_EXPECTED = r"受け取る.+を選"
    RESULT_OVERLAY_ROI = [65, 900, 595, 170]
    RESULT_OVERLAY_EXPECTED = r"を(?:獲得|削除|強化|コピー)(?:しました|されました)"
    CONSULT_TITLE_ROI = [0, 0, 220, 170]
    CONSULT_TITLE_EXPECTED = r"相[谈談]"
    CONSULT_DETAIL_ROI = [40, 240, 650, 125]
    CONSULT_DETAIL_EXPECTED = r"(?:Pポイント.*)?交換するものを選んでください"
    STATE_TIMEOUT = 6.0
    DETAIL_STABLE_TIMEOUT = 3.0
    POLL_INTERVAL = 0.25
    STABLE_COUNT = 2
    DETAIL_STABLE_COUNT = 3
    RECOGNITION_NODE = "ProduceHIF__ProduceHIFCardDeleteRecognition"
    EVENT_FLAG_NODE = "ProduceHIF__ProduceHIFCardDeleteFlag"
    LOG_LABEL = "HIF删卡"

    def _log_label(self) -> str:
        return getattr(self, "_active_log_label", None) or self.LOG_LABEL

    def _click_box_center(self, context: Context, box) -> None:
        common.check_stop(context)
        parsed = common.coerce_box4(box, require_positive=True)
        if parsed is None:
            logger.debug(f"{self._log_label()}: 无效点击框，跳过点击")
            return
        bx, by, bw, bh = parsed
        x = bx + bw // 2
        y = by + bh // 2
        logger.debug(f"{self._log_label()}: 点击 @ ({x}, {y})")
        common.click_running(context, x, y, delay=self.CLICK_DELAY)
        common.check_stop(context)

    def _read_ocr(self, context: Context, image, roi: list, expected: str) -> str:
        return ui_ops.read_ocr(context, image, roi, expected, log_label=self._log_label())

    @classmethod
    def _customized_card(cls, image) -> Optional[bool]:
        """识别删卡页详情卡面下方的绿色定制次数圆标；截图不可用时不猜测。"""
        return _detect_customized_badge(image, cls.CUSTOM_BADGE_ROI)

    def _customized_card_info(self, image) -> tuple[Optional[bool], Optional[int]]:
        """获取 (customized, custom_count)；兼容单测对 _customized_card 的实例/类级打桩。"""
        default_fn = ProduceHIF__ProduceHIFCardDeleteAuto._customized_card.__func__
        current = getattr(self, "_customized_card", None)
        if getattr(current, "__func__", None) is not default_fn:
            customized = current(image)
            if customized is True:
                return True, None
            if customized is False:
                return False, 0
            return None, None
        return _detect_customized_badge_info(image, self.CUSTOM_BADGE_ROI)

    @staticmethod
    def _load_swap_out_options(context: Context) -> dict:
        try:
            return ProduceHIF__ProduceHIFExchangeAuto()._swap_out_options(context)
        except Exception:  # pylint: disable=broad-except
            return {}

    @staticmethod
    def _copy_version_rank(
        customized: Optional[bool],
        custom_count: Optional[int],
        name: str = "",
    ) -> tuple[int, int]:
        """复制场景版本优先级（越小越优）：高定制次数优先，未定制时显式优先复制 + 版。"""
        if customized is True:
            if isinstance(custom_count, int) and not isinstance(custom_count, bool) and custom_count > 0:
                custom_rank = -(custom_count * 2)
            else:
                custom_rank = -1
            upgrade_rank = 0
        else:
            custom_rank = 0
            upgrade_rank = 0 if _is_upgraded_name(name) else 1
        return (custom_rank, upgrade_rank)

    def _version_rank_from_badge(
        self,
        name: str,
        options: dict,
        customized: Optional[bool],
        custom_count: Optional[int] = None,
    ) -> Optional[tuple[int, int]]:
        base = ProduceHIF__ProduceHIFCardSwapAuto._canonical_remembered_card_name(name)
        prefer_plain, allow_custom = options.get(base, (True, True))
        upgrade_rank = 1 if _is_upgraded_name(name) else 0
        if customized is None:
            return (0, upgrade_rank)
        if customized and not name:
            logger.info(f"{self._log_label()}: 已识别为定制版但卡名未确认，跳过")
            return None
        if customized and not allow_custom:
            card_label = (
                common.format_card_log_label(name, upgraded=True, customized=customized, custom_count=custom_count)
                if (name and str(name).strip()) else ""
            )
            seen = getattr(self, "_logged_protected_skips", None)
            if seen is None or card_label not in seen:
                if seen is not None:
                    seen.add(card_label)
                logger.info(f"{self._log_label()}: 「{card_label}」已定制且受换出保护，跳过")
            return None
        return (int(customized and prefer_plain), upgrade_rank)

    def _version_rank(self, image, name: str, options: dict) -> Optional[tuple[int, int]]:
        """按逐卡定制规则评估当前卡版本（未定制且未强化最优先删除）；禁止删除定制版时返回 None。"""
        customized, custom_count = self._customized_card_info(image)
        return self._version_rank_from_badge(name, options, customized, custom_count)

    def _is_optimal_match(self, best) -> bool:
        return best is not None and best[:2] == (0, (0, 0))

    @classmethod
    def _is_button_enabled(cls, image, box) -> bool:
        """校验主按钮处于亮橙激活态（委托 ui_vision 720p 内缩判定，拒绝压暗橙/置灰/白底/平帧）；非图像帧保守放行。"""
        if not _is_image_array(image):
            return True
        parsed = common.coerce_box4(box, require_positive=True)
        if parsed is None:
            return True
        return _ui_vision().is_bright_orange_button_enabled(image, parsed, inset=True)

    @staticmethod
    def _boxes_overlap(box_a, box_b, margin: int = 12) -> bool:
        a = common.coerce_box4(box_a, require_positive=True)
        b = common.coerce_box4(box_b, require_positive=True)
        if a is None or b is None:
            return False
        ax0, ay0, ax1, ay1 = a[0], a[1], a[0] + a[2], a[1] + a[3]
        bx0, by0 = b[0] - margin, b[1] - margin
        bx1, by1 = b[0] + b[2] + margin, b[1] + b[3] + margin
        return ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0

    def _primary_button_enabled(self, context: Context, image) -> Optional[bool]:
        """检查底部主按钮是否可读且处于高亮可点态；无法识别时返回 None。"""
        if not callable(getattr(context, "run_recognition", None)):
            return None
        results = ui_ops.read_ocr_results(
            context, image, self.DELETE_ROI, self.DELETE_EXPECTED, log_label=self._log_label()
        )
        if not results:
            return False
        for item in results:
            text = getattr(item, "text", "") or ""
            if re.search(self.REVERT_EXPECTED, text) or re.search(self.CANCEL_EXPECTED, text):
                continue
            box = common.coerce_box4(getattr(item, "box", None), require_positive=True)
            if box is not None and self._is_button_enabled(image, box):
                return True
        return False

    def _post_delete_next_page_visible(self, context: Context, image) -> bool:
        """检测删卡/复制后是否已无弹窗直接跳至领卡页或结果浮层。"""
        if image is None or not callable(getattr(context, "run_recognition", None)):
            return False
        return bool(
            self._read_ocr(context, image, self.CARD_GET_PROMPT_ROI, self.CARD_GET_PROMPT_EXPECTED)
            or self._read_ocr(context, image, self.RESULT_OVERLAY_ROI, self.RESULT_OVERLAY_EXPECTED)
        )

    def _locate_confirm_title(self, context: Context, image) -> Optional[list[int]]:
        """定位确认弹窗标题框（优先主 ROI，未命中补扫短卡低位带），返回 [x, y, w, h]。"""
        if image is None or not callable(getattr(context, "run_recognition", None)):
            return None
        for roi in (self.CONFIRM_TITLE_ROI, self.CONFIRM_TITLE_LOW_ROI):
            results = ui_ops.read_ocr_results(
                context, image, roi, self.CONFIRM_TITLE_EXPECTED, log_label=self._log_label()
            )
            for item in results:
                parsed = common.coerce_box4(getattr(item, "box", None), require_positive=True)
                if parsed is not None:
                    return list(parsed)
                if getattr(item, "text", ""):
                    return list(roi)
        return None

    def _confirm_dialog_anchor(self, context: Context, image, title_box: list[int]) -> dict:
        """动态锚定 スキルカード削除 底边，定位确认问句与卡面区以适应不同文案长度导致的弹窗高度变化。"""
        title_bottom = int(title_box[1]) + int(title_box[3])
        q_top = title_bottom + 15
        q_height = min(115, max(0, 995 - q_top))
        question_roi = [30, q_top, 660, q_height]
        q_results = (
            ui_ops.read_ocr_results(
                context, image, question_roi, self.CONFIRM_QUESTION_EXPECTED, log_label=self._log_label()
            )
            if q_height > 0 else []
        )
        card_top = title_bottom + 100
        for item in q_results:
            qbox = common.coerce_box4(getattr(item, "box", None), require_positive=True)
            if qbox is not None:
                card_top = max(card_top, qbox[1] + qbox[3] + 25)
                break
        card_roi = [175, card_top, 500, 995 - card_top] if card_top < 995 else None
        return {
            "title_box": list(title_box),
            "title_bottom": title_bottom,
            "question_roi": question_roi,
            "question_hit": bool(q_results),
            "card_roi": card_roi,
        }

    def _verify_confirm_dialog(self, context: Context, image, target: str) -> bool:
        """动态锚定确认弹窗底边并核对弹窗内目标卡名；仅在读到明确不符卡名时拦截，兼容精简单测桩。"""
        if image is None or not target or not callable(getattr(context, "run_recognition", None)):
            return True
        title_box = self._locate_confirm_title(context, image)
        if title_box is None:
            return True
        anchor = self._confirm_dialog_anchor(context, image, title_box)
        card_roi = anchor["card_roi"]
        if not card_roi:
            return True
        card_results = ui_ops.read_ocr_results(context, image, card_roi, self.OCR_ALL, log_label=self._log_label())
        if not card_results:
            return True
        for item in card_results:
            if self._matches_target(getattr(item, "text", "") or "", target):
                return True
        boxed = [
            (parsed[1], parsed[0], getattr(item, "text", "") or "")
            for item in card_results
            if (parsed := common.coerce_box4(getattr(item, "box", None), require_positive=True)) is not None
        ]
        boxed.sort()
        lines: list[tuple[int, list[tuple[int, str]]]] = []
        for y, x, text in boxed:
            if lines and abs(y - lines[-1][0]) <= 14:
                lines[-1][1].append((x, text))
            else:
                lines.append((y, [(x, text)]))
        line_texts = [
            "".join(text for _x, text in sorted(parts, key=lambda item: item[0]))
            for _, parts in lines
        ]
        for line_text in line_texts:
            if self._matches_target(line_text, target):
                return True
        _log_debug(
            f"{self._log_label()}: 确认弹窗动态锚定核对卡名不符 (target=[{target}], title_bottom={anchor['title_bottom']}, "
            f"card_roi={card_roi}, lines={line_texts or [getattr(r, 'text', '') for r in card_results]})"
        )
        logger.warning(f"{self._log_label()}: 确认弹窗中的卡名与目标「{target}」不符，已取消确认")
        return False

    def _wait_for_text(self, context: Context, roi: list, expected: str, timeout=None):
        """等待指定文字连续稳定出现，成功返回最后一帧，超时或确认弹窗前已切页返回 None。"""
        deadline = time.time() + (timeout or self.STATE_TIMEOUT)
        stable_count = 0
        transition_count = 0
        waiting_confirm = (roi == self.CONFIRM_TITLE_ROI and expected == self.CONFIRM_TITLE_EXPECTED)
        while time.time() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            matched = (
                self._locate_confirm_title(context, image) is not None
                if waiting_confirm
                else bool(self._read_ocr(context, image, roi, expected))
            )
            if matched:
                stable_count += 1
                transition_count = 0
                if stable_count >= self.STABLE_COUNT:
                    return image
            else:
                stable_count = 0
                if waiting_confirm and (
                    self._post_delete_next_page_visible(context, image)
                    or self._detect_state(context, image) == "consult"
                ):
                    transition_count += 1
                    if transition_count >= self.STABLE_COUNT:
                        return None
                else:
                    transition_count = 0
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        return None

    def wait_for_delete_page(self, context: Context) -> bool:
        """等待相谈的削除选卡页完成转场。"""
        return self._wait_for_text(
            context, self.DELETE_TITLE_ROI, self.DELETE_TITLE_EXPECTED
        ) is not None

    def wait_for_consult(self, context: Context) -> bool:
        """等待删卡页或确认弹窗关闭并稳定返回相谈商店。"""
        return self._wait_for_state(context, ("consult",)) == "consult"

    def _wait_stable_card_name(self, context: Context) -> tuple:
        """等待删卡页顶部详情卡名连续稳定，避开选卡动画的旧详情。"""
        deadline = time.time() + self.DETAIL_STABLE_TIMEOUT
        stable_count = 0
        last_name = ""
        last_image = None
        while time.time() < deadline:
            common.check_stop(context)
            last_image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            name = self._read_ocr(context, last_image, self.CARD_NAME_ROI, self.OCR_ALL)
            normalized = "".join((name or "").split())
            if normalized and normalized == last_name:
                stable_count += 1
            elif normalized:
                last_name = normalized
                stable_count = 1
            else:
                last_name = ""
                stable_count = 0
            if stable_count >= self.DETAIL_STABLE_COUNT:
                return last_image, name
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        logger.warning(f"{self._log_label()}: 卡名在等待时间内未稳定，本格按未识别处理")
        return last_image, ""

    def _detect_state(self, context: Context, image) -> Optional[str]:
        """识别删卡确认、删卡选择或相谈商店状态。"""
        if self._locate_confirm_title(context, image) is not None:
            return "confirm"
        if self._read_ocr(
            context, image, self.DELETE_TITLE_ROI, self.DELETE_TITLE_EXPECTED
        ):
            return "delete"
        consult_title = self._read_ocr(
            context, image, self.CONSULT_TITLE_ROI, self.CONSULT_TITLE_EXPECTED
        )
        consult_detail = self._read_ocr(
            context, image, self.CONSULT_DETAIL_ROI, self.CONSULT_DETAIL_EXPECTED
        )
        if consult_title and consult_detail:
            return "consult"
        return None

    def _wait_for_state(self, context: Context, expected_states: tuple, timeout=None) -> Optional[str]:
        """等待任一页面状态连续稳定两帧。"""
        deadline = time.time() + (timeout or self.STATE_TIMEOUT)
        last_state = None
        stable_count = 0
        while time.time() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            state = self._detect_state(context, image)
            if state in expected_states and state == last_state:
                stable_count += 1
            elif state in expected_states:
                last_state = state
                stable_count = 1
            else:
                last_state = None
                stable_count = 0
            if stable_count >= self.STABLE_COUNT:
                return state
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        return None

    def _click_required_ocr(self, context: Context, roi: list, expected: str, label: str) -> bool:
        """连续稳定识别非置灰主按钮后才点击；严禁误点戻す/キャンセル或置灰按钮。"""
        deadline = time.time() + self.STATE_TIMEOUT
        stable_count = 0
        last_box = None
        disabled_logged = False
        while time.time() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR", "roi": roi, "expected": expected,
                        }
                    },
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(f"{self._log_label()}: 等待{label}识别异常：{e}")
                reco = None
            enabled_boxes = []
            saw_disabled = False
            if reco and reco.hit and reco.filtered_results:
                for item in reco.filtered_results:
                    text = getattr(item, "text", "") or ""
                    if re.search(self.REVERT_EXPECTED, text) or re.search(self.CANCEL_EXPECTED, text):
                        continue
                    box = common.coerce_box4(getattr(item, "box", None), require_positive=True)
                    if box is None:
                        continue
                    if self._is_button_enabled(image, box):
                        enabled_boxes.append(box)
                    else:
                        saw_disabled = True
            if enabled_boxes:
                last_box = max(enabled_boxes, key=lambda b: b[0])
                stable_count += 1
                if stable_count >= self.STABLE_COUNT:
                    self._click_box_center(context, last_box)
                    return True
            else:
                if saw_disabled and not disabled_logged:
                    logger.debug(f"{self._log_label()}: {label}当前置灰不可点，等待激活")
                    disabled_logged = True
                stable_count = 0
                last_box = None
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        logger.warning(f"{self._log_label()}: 超时未稳定识别到可点的{label}，不执行点击")
        return False

    @classmethod
    def _matches_target(cls, name: str, target: str) -> bool:
        """匹配 b 与删卡页卡名，容忍换卡页 OCR 附带费用/数值等尾部文字。"""
        return ProduceHIF__ProduceHIFCardSwapAuto.remembered_card_name_hit(name, target)

    def _click_cancel(self, context: Context, image) -> bool:
        """仅在左下 OCR 明确识别到キャンセル且避开戻す时才点击，禁止盲点固定坐标。"""
        common.check_stop(context)
        if not callable(getattr(context, "run_recognition", None)):
            logger.warning(f"{self._log_label()}: 无法识别确认「キャンセル」按钮，跳过取消以避开「戻す」")
            return False
        revert_results = ui_ops.read_ocr_results(
            context, image, self.REVERT_ROI, self.REVERT_EXPECTED, log_label=self._log_label()
        )
        revert_boxes = [
            parsed
            for item in revert_results
            if (parsed := common.coerce_box4(getattr(item, "box", None), require_positive=True)) is not None
        ]
        cancel_results = ui_ops.read_ocr_results(
            context, image, self.CANCEL_ROI, self.CANCEL_EXPECTED, log_label=self._log_label()
        )
        for item in cancel_results:
            text = getattr(item, "text", "") or ""
            box = common.coerce_box4(getattr(item, "box", None), require_positive=True)
            if box is None or re.search(self.REVERT_EXPECTED, text):
                continue
            if any(self._boxes_overlap(box, rbox) for rbox in revert_boxes):
                continue
            self._click_box_center(context, box)
            return True
        if revert_boxes:
            logger.warning(f"{self._log_label()}: 左下检测到「戻す」且未见「キャンセル」，拒绝点击取消")
        else:
            logger.warning(f"{self._log_label()}: 未识别到「キャンセル」按钮，跳过取消点击")
        return False

    def _cancel_to_consult(self, context: Context) -> bool:
        """从确认弹窗或删卡选择页取消返回相谈（确认弹窗取消后需再取消一次选卡页）。"""
        for _ in range(3):
            common.check_stop(context)
            state = self._wait_for_state(context, ("confirm", "delete", "consult"))
            if state == "consult":
                return True
            if state in ("confirm", "delete"):
                image = common._hif_nonbattle_screencap(context)
                label = "最终确认弹窗" if state == "confirm" else "删卡选择页"
                logger.info(f"HIF相谈删卡: 取消{label}")
                if self._click_cancel(context, image) is False:
                    return False
                continue
            break
        logger.warning("HIF相谈删卡: 取消后未确认返回相谈")
        return False

    def _recover_delete(self, context: Context, from_consult: bool) -> bool:
        common.check_stop(context)
        if from_consult:
            return self._cancel_to_consult(context)
        # 纯删卡事件需要选卡完成；只取消确认弹窗，不退出事件选择页。
        image = common._hif_nonbattle_screencap(context)
        if self._detect_state(context, image) == "confirm":
            self._click_cancel(context, image)
        return False

    def _wait_event_closed(self, context: Context) -> bool:
        """事件完成后等待删卡页及确认弹窗连续消失，交回 HIF 主流程。"""
        deadline = time.time() + self.STATE_TIMEOUT
        closed_count = 0
        while time.time() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            try:
                page = context.run_recognition(self.EVENT_FLAG_NODE, image)
                visible = page is None or page.hit or self._detect_state(context, image) == "confirm"
                if visible and self._post_delete_next_page_visible(context, image):
                    visible = False
            except Exception as error:  # pylint: disable=broad-except
                logger.warning(f"{self.LOG_LABEL}: 检查事件页面异常：{error}")
                visible = True
            closed_count = 0 if visible else closed_count + 1
            if closed_count >= self.STABLE_COUNT:
                return True
            if not common.wait_running(context, self.POLL_INTERVAL):
                raise common.HifTaskStopped()
        logger.warning(f"{self.LOG_LABEL}: 确认后事件页未稳定关闭")
        return False

    @staticmethod
    def _fallback_card(name: str) -> bool:
        """名单未命中时的次选卡：删卡事件优先删除基本卡。"""
        return "基本" in name

    @staticmethod
    def _location_pos(location):
        if isinstance(location, tuple) and len(location) == 2 and isinstance(location[1], tuple):
            return location[1]
        return location

    def _select_fallback_candidate(
        self,
        context: Context,
        scanned_entries: list[tuple[object, str]],
        versions: Optional[list] = None,
        *,
        custom_infos: Optional[list] = None,
        emit_log: bool = True,
    ) -> Optional[tuple[object, str]]:
        """无显式名单命中时，调用 card_fallback 选择最安全删除目标（同档优先未定制、未强化版）。"""
        self._last_fallback_meta = None
        if not scanned_entries:
            return None
        profession, priority_names, custom_names = _load_card_fallback_context(context)
        meta = card_fallback.load_card_metadata()
        best_index = None
        best_key = None
        best_reason = "empty"
        best_score = -999
        for index, (_, name) in enumerate(scanned_entries):
            score, reason = card_fallback.rank_removal_candidate(
                name,
                profession=profession,
                custom_card_names=custom_names,
                priority_card_names=priority_names,
                metadata=meta,
            )
            raw_ver = versions[index] if versions is not None and index < len(versions) else (0, 0)
            if isinstance(raw_ver, tuple) and len(raw_ver) >= 2:
                custom_rank, upgrade_rank = raw_ver[0], raw_ver[1]
            else:
                custom_rank, upgrade_rank = raw_ver, (1 if _is_upgraded_name(name) else 0)
            key = (0 if score >= 0 else -1, -custom_rank, score, -upgrade_rank, -index)
            if best_key is None or key > best_key:
                best_key = key
                best_index = index
                best_reason = reason
                best_score = score
        if best_index is None:
            return None
        location, name = scanned_entries[best_index]
        pos = self._location_pos(location)
        reason_zh = _format_fallback_reason(best_reason)
        custom_info = (
            custom_infos[best_index]
            if custom_infos is not None and best_index < len(custom_infos)
            else (None, None)
        )
        card_label = (
            common.format_card_log_label(name, upgraded=True, customized=custom_info[0], custom_count=custom_info[1])
            if (name and str(name).strip()) else ""
        )
        is_protected_forced = best_score < 0
        self._last_fallback_meta = {
            "reason_zh": reason_zh,
            "score": best_score,
            "is_protected_forced": is_protected_forced,
        }
        _log_debug(
            f"{self._log_label()}: 名单未命中，默认选择「{card_label}」@ {pos}"
            f"（reason={best_reason}，score={best_score}）"
        )
        if emit_log:
            if is_protected_forced:
                logger.warning(
                    f"{self._log_label()}: 未命中名单且无可删非受保护卡，被迫兜底选择「{card_label}」（{reason_zh}）"
                )
            else:
                logger.info(f"{self._log_label()}: 未命中名单，默认选择「{card_label}」（{reason_zh}）")
        return location, name

    def _confirm_title_missing(self, context: Context, from_consult: bool = False) -> Optional[bool]:
        """确认标题未出现时：若删卡/复制页已关闭或已切至下页直接视为完成，避免死等后误中止。"""
        if not callable(getattr(context, "run_recognition", None)):
            return None
        image = common._hif_nonbattle_screencap(context)
        if self._post_delete_next_page_visible(context, image):
            _log_debug(f"{self.LOG_LABEL}: 未出现二次弹窗但已切至后续结果/领卡页，视为完成")
            return True
        if from_consult:
            if self._detect_state(context, image) == "consult":
                return self.wait_for_consult(context)
            return None
        try:
            page = context.run_recognition(self.EVENT_FLAG_NODE, image)
            closed = page is not None and not page.hit
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f"{self.LOG_LABEL}: 检查事件页面异常：{error}")
            closed = False
        return self._wait_event_closed(context) if closed else None

    @classmethod
    def _cell_selectable(cls, image, pos) -> bool:
        """同时过滤空位（纯色背景）与暗幕不可选卡（统一归一化至 720×1280 并委托 common.deck_card_disabled）。"""
        if not _is_image_array(image):
            return True
        frame = common.normalized_image(image)
        if frame is None:
            return True
        if common._hif_empty_card_cell(frame, pos, cls.EMPTY_CELL_STD):
            return False
        half = cls.CELL_TILE_HALF
        x, y = int(pos[0]), int(pos[1])
        return not common.deck_card_disabled(frame, [x - half, y - half, half * 2, half * 2])

    def _selectable_slots(self, image) -> list[int]:
        """返回首屏需逐张读取的卡格序号，跳过空位与灰态不可选卡；截图不可用时保留全部候选。"""
        frame = common.normalized_image(image) if _is_image_array(image) else None
        if frame is None:
            return list(range(len(self.CARD_GRID)))
        slots = [index for index, pos in enumerate(self.CARD_GRID) if self._cell_selectable(frame, pos)]
        skipped = [index + 1 for index in range(len(self.CARD_GRID)) if index not in slots]
        if skipped:
            logger.debug(f"{self.LOG_LABEL}: 跳过灰态不可选卡/空位 第{skipped}张")
        return slots

    def _list_image(self, context: Context):
        """截取删卡/复制页；截图不可用或尺寸不符时返回 None，此时不滚动列表。"""
        try:
            image = common._hif_nonbattle_screencap(context)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"{self.LOG_LABEL}: 获取列表截图异常，暂不滚动卡组：{e}")
            return None
        return common.normalized_image(image)

    @classmethod
    def _list_still(cls, first, second) -> bool:
        return common._hif_list_still(first, second, cls.LIST_VIEW)

    @classmethod
    def _scroll_shift(cls, before, after, direction: int) -> Optional[int]:
        return common._hif_list_scroll_shift(
            before, after, direction, cls.LIST_VIEW,
            cls.SHIFT_TEMPLATE_HEIGHT, cls.SHIFT_OVERLAP_SCORE,
        )

    def _settled_list_image(self, context: Context):
        deadline = time.monotonic() + self.SCROLL_SETTLE_TIMEOUT
        logical_wait = 0.0
        last = None
        while True:
            common.check_stop(context)
            image = self._list_image(context)
            if image is None:
                return None
            if last is not None and self._list_still(last, image):
                return image
            last = image
            remaining = min(deadline - time.monotonic(), self.SCROLL_SETTLE_TIMEOUT - logical_wait)
            if remaining <= 1e-9:
                return last
            step = min(self.POLL_INTERVAL, remaining)
            before_wait = time.monotonic()
            if not common.wait_running(context, step):
                raise common.HifTaskStopped()
            actual_wait = max(0.0, time.monotonic() - before_wait)
            logical_wait += max(step, actual_wait)

    def _swipe_list(self, context: Context, direction: int) -> bool:
        common.check_stop(context)
        start, end = self.SWIPE_SPAN if direction > 0 else self.SWIPE_SPAN[::-1]
        return common.swipe_running(
            context, self.SWIPE_X, start, self.SWIPE_X, end, self.SWIPE_DURATION, end_hold=self.SWIPE_END_HOLD
        )

    def _recover_top(self, context: Context) -> None:
        for _ in range(self.MAX_SCROLLS + 2):
            common.check_stop(context)
            before = self._list_image(context)
            if before is None or not self._swipe_list(context, -1):
                break
            after = self._settled_list_image(context)
            if after is not None and self._list_still(before, after):
                self._list_offset = 0
                return
        self._list_offset = None
        logger.warning(f"{self.LOG_LABEL}: 未能确认回到卡组列表顶部，不再按坐标点卡")

    def _scroll_list(self, context: Context, direction: int) -> Optional[int]:
        common.check_stop(context)
        if self._list_offset is None:
            return None
        before = self._list_image(context)
        if before is None:
            return None
        if not self._swipe_list(context, direction):
            logger.warning(f"{self.LOG_LABEL}: 卡组列表滑动失败，不再滚动")
            return None
        after = self._settled_list_image(context)
        delta = self._scroll_shift(before, after, direction)
        if delta is None:
            logger.warning(f"{self.LOG_LABEL}: 无法确认卡组列表滚动位移，停止滚动以免点错位置")
            self._recover_top(context)
            return None
        if delta == 0 and direction < 0:
            self._list_offset = 0
        else:
            self._list_offset += delta
        logger.debug(
            f"{self.LOG_LABEL}: 卡组列表{'下' if direction > 0 else '上'}滑，实测位移={delta}，当前偏移={self._list_offset}"
        )
        return delta

    def _visible_rows(self) -> list:
        low, high = self.ROW_CLICK_RANGE
        rows = []
        for row in range(self.MAX_ROWS):
            y = self.ROW_CENTER_Y0 + row * self.ROW_PITCH - self._list_offset
            if low <= y <= high:
                rows.append((row, y))
        return rows

    def _ensure_visible(self, context: Context, location) -> Optional[tuple]:
        offset, (x, y) = location
        if offset == self._list_offset:
            return x, y
        low, high = self.ROW_CLICK_RANGE
        for _ in range(self.MAX_SCROLLS + 1):
            if self._list_offset is None:
                return None
            if offset == self._list_offset:
                return x, y
            current = y + offset - self._list_offset
            if low <= current <= high:
                return x, current
            delta = self._scroll_list(context, 1 if current > high else -1)
            if delta is None or (delta == 0 and self._list_offset != offset):
                return None
        return None

    @staticmethod
    def _visual_selection_changed(before_image, after_image, pos) -> Optional[bool]:
        """实机帧对比详情区及卡槽外圈环带（52..72px，扣除卡面内芯）变化；无真实图像返回 None。"""
        if not (_is_image_array(before_image) and _is_image_array(after_image)):
            return None
        before = common.normalized_image(before_image)
        after = common.normalized_image(after_image)
        if before is None or after is None:
            return None
        detail_diff = float(abs(after[95:245, 50:645].astype(int) - before[95:245, 50:645].astype(int)).mean())
        if detail_diff > 3.0:
            return True
        thumb_diff = float(abs(after[100:245, 50:180].astype(int) - before[100:245, 50:180].astype(int)).mean())
        if thumb_diff > 4.0:
            return True
        x, y = int(pos[0]), int(pos[1])
        h, w = before.shape[:2]
        oy0, oy1 = max(0, y - 72), min(h, y + 72)
        ox0, ox1 = max(0, x - 72), min(w, x + 72)
        iy0, iy1 = max(oy0, y - 52), min(oy1, y + 52)
        ix0, ix1 = max(ox0, x - 52), min(ox1, x + 52)
        strips = (
            (oy0, iy0, ox0, ox1),
            (iy1, oy1, ox0, ox1),
            (iy0, iy1, ox0, ix0),
            (iy0, iy1, ix1, ox1),
        )
        diff_sum = 0.0
        before_orange = 0.0
        after_orange = 0.0
        pixel_count = 0
        uv = _ui_vision()
        for sy0, sy1, sx0, sx1 in strips:
            if sy1 <= sy0 or sx1 <= sx0:
                continue
            b_raw = before[sy0:sy1, sx0:sx1]
            a_raw = after[sy0:sy1, sx0:sx1]
            b_crop = b_raw.astype(int)
            a_crop = a_raw.astype(int)
            n_px = int(b_crop.shape[0] * b_crop.shape[1])
            pixel_count += n_px
            diff_sum += float(abs(a_crop - b_crop).mean()) * n_px
            before_orange += float(uv.is_bright_orange_mask(b_raw).sum())
            after_orange += float(uv.is_bright_orange_mask(a_raw).sum())
        if pixel_count > 0:
            if diff_sum / pixel_count > 4.0:
                return True
            if (after_orange - before_orange) / pixel_count > 0.03:
                return True
        return False

    def delete_remembered_card(self, context: Context, target: str) -> bool:
        """只删除本轮记录的 b，不使用基本卡兜底。"""
        return self._delete_matching_card(context, [target], from_consult=True)

    def _delete_matching_card(
        self, context: Context, targets: list[str], allow_basic: bool = False, from_consult: bool = False,
    ) -> bool:
        """全卡组滚动扫描并按名单/定制保护/兜底选定目标，防灰卡串读与 toggle 反选后确认。"""
        log_label = "HIF相谈删卡" if from_consult else self.LOG_LABEL
        prev_label = getattr(self, "_active_log_label", None)
        prev_skips = getattr(self, "_logged_protected_skips", None)
        self._active_log_label = log_label
        self._logged_protected_skips = set()
        self._last_fallback_meta = None
        try:
            common.check_stop(context)
            if not self.wait_for_delete_page(context):
                logger.warning(f"{log_label}: 未稳定进入选卡页，不开始扫描卡片")
                return False
            self._list_offset = 0
            respect_options = (not from_consult) and bool(self.RESPECT_SWAP_OUT_OPTIONS)
            options = self._load_swap_out_options(context) if respect_options else {}
            entry_image = common._hif_nonbattle_screencap(context)
            slots = self._selectable_slots(entry_image)
            last_grid_empty = (
                _is_image_array(entry_image)
                and len(self.CARD_GRID) >= 16
                and common._hif_empty_card_cell(entry_image, self.CARD_GRID[15], self.EMPTY_CELL_STD)
            )
            can_scroll_below = (not last_grid_empty) and len(self.CARD_GRID) >= 16
            if not slots and not can_scroll_below:
                logger.warning(f"{log_label}: 选卡页没有可选的卡，取消操作")
                self._recover_delete(context, from_consult)
                return False

            best = None  # (rank, version, location, name, customized, custom_count)
            scanned_entries: list[tuple[object, str]] = []
            scanned_versions: list = []
            scanned_customs: list[tuple[Optional[bool], Optional[int]]] = []
            last_seen_name = ""
            last_seen_version = None
            last_click_frame = entry_image
            last_click_offset = 0
            last_selected_location = None

            def best_found() -> bool:
                return self._is_optimal_match(best)

            def scan_pos(label: str, pos, page_frame) -> None:
                nonlocal best, last_seen_name, last_seen_version
                nonlocal last_click_frame, last_click_offset, last_selected_location
                common.check_stop(context)
                before_frame = last_click_frame if last_click_offset == self._list_offset else page_frame
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                common.check_stop(context)
                # 点击新格后原选中态可能已切换，先清零，防止后续早退留下陈旧位置。
                last_selected_location = None
                image, name = self._wait_stable_card_name(context)
                logger.debug(f"{log_label}: {label} 卡名=[{name}]")
                if not name:
                    return
                if not self._cell_selectable(image, pos):
                    logger.debug(f"{log_label}: {label} 点击后确认为空位/灰卡，忽略")
                    return
                norm_name = "".join(name.split())
                customized, custom_count = self._customized_card_info(image)
                if respect_options:
                    version = self._version_rank_from_badge(name, options, customized, custom_count)
                elif self.PREFER_CUSTOMIZED:
                    version = self._copy_version_rank(customized, custom_count, name)
                else:
                    version = (0, 1 if _is_upgraded_name(name) else 0)
                rank = next((i for i, target in enumerate(targets) if self._matches_target(name, target)), None)
                # 仅在同名且定制版本相同时启用防串读校验；version 变化已证明详情刷新。
                if last_seen_name and norm_name == last_seen_name and version == last_seen_version:
                    visual_changed = self._visual_selection_changed(before_frame, image, pos)
                    if visual_changed is False:
                        logger.debug(f"{log_label}: {label} 详情与选框均未变化，疑似不可选灰卡串读，跳过")
                        return
                    if visual_changed is None:
                        is_better_target = (
                            rank is not None
                            and version is not None
                            and (best is None or (rank, version) < best[:2])
                        )
                        if not is_better_target:
                            logger.debug(f"{log_label}: {label} 卡名与上一格一致且非更优目标，跳过重复记录")
                            return
                _record_passive_card_custom(name, customized, custom_count)
                last_seen_name = norm_name
                last_seen_version = version
                last_click_frame = image
                last_click_offset = self._list_offset
                location = (self._list_offset, pos)
                last_selected_location = location
                if version is None:
                    return
                scanned_entries.append((location, name))
                scanned_versions.append(version)
                scanned_customs.append((customized, custom_count))
                if rank is not None and (best is None or (rank, version) < best[:2]):
                    best = (rank, version, location, name, customized, custom_count)

            for index in slots:
                scan_pos(f"第{index + 1}张", self.CARD_GRID[index], entry_image)
                if best_found():
                    break

            if not best_found() and can_scroll_below:
                scanned_rows = {0, 1, 2, 3}
                for _ in range(self.MAX_SCROLLS):
                    if best_found() or not self._scroll_list(context, 1):
                        break
                    page_img = self._list_image(context)
                    for row, y in self._visible_rows():
                        if row in scanned_rows:
                            continue
                        scanned_rows.add(row)
                        for col, x in enumerate(self.COLUMN_X):
                            pos = (x, y)
                            if not self._cell_selectable(page_img, pos):
                                continue
                            scan_pos(f"第{row + 1}行第{col + 1}列", pos, page_img)
                            if best_found():
                                break
                        if best_found():
                            break

            used_fallback = False
            if best is None and allow_basic:
                used_fallback = True
                if _accepts_kwarg(self._select_fallback_candidate, "emit_log"):
                    picked = self._select_fallback_candidate(
                        context,
                        scanned_entries,
                        versions=scanned_versions,
                        custom_infos=scanned_customs,
                        emit_log=False,
                    )
                else:
                    picked = self._select_fallback_candidate(
                        context, scanned_entries, versions=scanned_versions
                    )
                if picked is not None:
                    picked_loc, picked_name = picked
                    picked_ver = (0, 0)
                    picked_custom, picked_custom_count = None, None
                    for idx, (loc, nm) in enumerate(scanned_entries):
                        if loc == picked_loc and nm == picked_name:
                            picked_ver = scanned_versions[idx]
                            picked_custom, picked_custom_count = scanned_customs[idx]
                            break
                    best = (len(targets), picked_ver, picked_loc, picked_name, picked_custom, picked_custom_count)
            if best is None:
                if from_consult:
                    missing_name = targets[0] if targets else ""
                    logger.warning(f"{log_label}: 未在卡组中找到待删目标卡「{missing_name}」，取消删卡")
                else:
                    logger.warning(f"{log_label}: 卡组中无可操作的候选卡（可能均未识别或受定制保护），取消操作")
                self._recover_delete(context, from_consult)
                return False

            best_rank, selected_version, best_location, target, best_custom, best_custom_count = best
            selected_custom_rank = selected_version[0] if isinstance(selected_version, tuple) else selected_version
            need_reclick = True
            final_custom, final_custom_count = best_custom, best_custom_count
            if last_selected_location == best_location:
                # 避免对 toggle 型单选框二次点击同一格导致反选取消。
                image, name = self._wait_stable_card_name(context)
                re_custom, re_count = self._customized_card_info(image)
                if re_custom is not None:
                    final_custom = re_custom
                    final_custom_count = re_count if re_count is not None else best_custom_count
                version_ok = True
                if respect_options:
                    rechecked_ver = self._version_rank_from_badge(name, options, re_custom, re_count)
                    version_ok = rechecked_ver is not None and rechecked_ver <= selected_version
                elif self.PREFER_CUSTOMIZED:
                    if selected_custom_rank < 0:
                        if re_custom is not None:
                            version_ok = self._copy_version_rank(re_custom, re_count, name) <= selected_version
                    else:
                        version_ok = self._copy_version_rank(re_custom, re_count, name) <= selected_version
                else:
                    version_ok = (0, 1 if _is_upgraded_name(name) else 0) <= selected_version
                if self._matches_target(name, target) and version_ok:
                    button_lit = self._primary_button_enabled(context, image)
                    if button_lit is not False:
                        need_reclick = False
                        logger.debug(f"{log_label}: 当前已选中目标=[{target}]且主按钮可用，跳过重复点卡")
                else:
                    logger.debug(f"{log_label}: 当前选中卡复核不符=[{name}]，回落重选目标=[{target}]")

            if need_reclick:
                pos = self._ensure_visible(context, best_location)
                if pos is None:
                    target_label = (
                        common.format_card_log_label(
                            target, upgraded=True, customized=best_custom, custom_count=best_custom_count
                        )
                        if (target and str(target).strip()) else ""
                    )
                    logger.warning(f"{log_label}: 无法将目标「{target_label}」滚回可点范围，取消操作")
                    self._recover_delete(context, from_consult)
                    return False
                common.check_stop(context)
                common.click_running(context, pos[0], pos[1], delay=self.CLICK_DELAY)
                common.check_stop(context)
                image, name = self._wait_stable_card_name(context)
                if not self._matches_target(name, target):
                    logger.warning(f"{log_label}: 重新选中后卡名不符（实读「{name or '未识别'}」），取消操作")
                    self._recover_delete(context, from_consult)
                    return False
                re_custom, re_count = self._customized_card_info(image)
                if re_custom is not None:
                    final_custom = re_custom
                    final_custom_count = re_count if re_count is not None else best_custom_count
                if respect_options:
                    rechecked_ver = self._version_rank_from_badge(name, options, re_custom, re_count)
                    if rechecked_ver is None or rechecked_ver > selected_version:
                        logger.warning(f"{log_label}: 复核时卡牌定制状态变化或受保护，取消操作")
                        self._recover_delete(context, from_consult)
                        return False
                elif self.PREFER_CUSTOMIZED:
                    if selected_custom_rank < 0 and re_custom is False:
                        logger.warning(f"{log_label}: 复核时目标副本未见定制标记，取消操作以免误复制未定制版")
                        self._recover_delete(context, from_consult)
                        return False
                    if selected_custom_rank == 0 and selected_version == (0, 0) and not _is_upgraded_name(name):
                        logger.warning(f"{log_label}: 复核时目标副本非已强化版，取消操作以免误复制未强化版")
                        self._recover_delete(context, from_consult)
                        return False
                elif (0, 1 if _is_upgraded_name(name) else 0) > selected_version:
                    logger.warning(f"{log_label}: 复核时目标卡强化状态变化（实读「{name or '未识别'}」），取消操作")
                    self._recover_delete(context, from_consult)
                    return False

            target_label = (
                common.format_card_log_label(
                    target, upgraded=True, customized=final_custom, custom_count=final_custom_count
                )
                if (target and str(target).strip()) else ""
            )
            if from_consult:
                logger.info(f"{log_label}: 选中相谈待删卡「{target_label}」，点击确认")
            elif used_fallback:
                fb_meta = getattr(self, "_last_fallback_meta", None) or {}
                reason_zh = fb_meta.get("reason_zh", "")
                reason_part = f"（{reason_zh}）" if reason_zh else ""
                if fb_meta.get("is_protected_forced"):
                    logger.warning(
                        f"{log_label}: 未命中名单且无可删非受保护卡，被迫兜底选择「{target_label}」{reason_part}，点击确认"
                    )
                elif self.PREFER_CUSTOMIZED:
                    logger.info(f"{log_label}: 未命中名单，默认复制「{target_label}」{reason_part}，点击确认")
                else:
                    logger.info(f"{log_label}: 未命中名单，默认选择「{target_label}」{reason_part}，点击确认")
            elif self.PREFER_CUSTOMIZED:
                logger.info(f"{log_label}: 选中优先获取第{best_rank + 1}位「{target_label}」，点击确认")
            else:
                logger.info(f"{log_label}: 选中优先换出第{best_rank + 1}位「{target_label}」，点击确认")
            if not self._click_required_ocr(
                context, self.DELETE_ROI, self.DELETE_EXPECTED, "确认按钮"
            ):
                self._recover_delete(context, from_consult)
                return False
            image = self._wait_for_text(
                context, self.CONFIRM_TITLE_ROI, self.CONFIRM_TITLE_EXPECTED
            )
            if image is None:
                finished = self._confirm_title_missing(context, from_consult=from_consult)
                if finished is not None:
                    return finished
                logger.warning(f"{log_label}: 未识别到确认弹窗标题，直接尝试点击最终确认按钮")
            else:
                if not self._verify_confirm_dialog(context, image, target):
                    self._recover_delete(context, from_consult)
                    return False
                logger.debug(f"{log_label}: 已识别最终确认弹窗，点击确认")
            if not self._click_required_ocr(
                context, self.DELETE_ROI, self.CONFIRM_BUTTON_EXPECTED, "最终确认按钮"
            ):
                self._recover_delete(context, from_consult)
                return False
            if not from_consult:
                return self._wait_event_closed(context)
            state = self._wait_for_state(context, ("consult", "delete"))
            if state == "consult":
                return True
            if state == "delete":
                logger.info("HIF相谈删卡: 删除完成后仍在删卡选择页，取消返回相谈")
                return self._recover_delete(context, from_consult)
            logger.warning("HIF相谈删卡: 确认删除后未识别到相谈或删卡页")
            return False
        finally:
            self._active_log_label = prev_label
            self._logged_protected_skips = prev_skips

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        """流水线删卡页入口仅处理事件；相谈通过专用方法进入。"""
        targets = ProduceHIF__ProduceHIFExchangeAuto()._replacement_targets(context, include_recorded_a=False)[:-1]
        return self._delete_matching_card(context, targets, allow_basic=True)


@AgentServer.custom_action("ProduceHIF__ProduceHIFCardCopyAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFCardCopyAuto(ProduceHIF__ProduceHIFCardDeleteAuto):
    """HIF 复制卡事件：沿用删卡页核对与滚动流程，按优先获取名单 → 高优出牌/非基本卡兜底复制（同名优先高定制副本）。"""

    RESPECT_SWAP_OUT_OPTIONS = False
    PREFER_CUSTOMIZED = True
    DELETE_EXPECTED = "コピー|复制|複製"
    CONFIRM_BUTTON_EXPECTED = "コピー|复制|複製|決定|はい"
    DELETE_TITLE_EXPECTED = "コピー|复制|複製"
    CONFIRM_TITLE_EXPECTED = "スキルカードコピー|技能卡复制|技能卡複製|コピー確認"
    CONFIRM_QUESTION_EXPECTED = "コピーしますか|复制|複製"
    EVENT_FLAG_NODE = "ProduceHIF__ProduceHIFCardCopyFlag"
    LOG_LABEL = "HIF复制卡"

    def _is_optimal_match(self, best) -> bool:
        """仅当命中首位目标且已达最高定制次数（3 次）时早停，避免漏扫后续更高定制副本。"""
        if best is None or best[0] != 0:
            return False
        ver = best[1]
        custom_rank = ver[0] if isinstance(ver, tuple) else ver
        return custom_rank <= -(self.MAX_CUSTOM_COUNT * 2)

    @staticmethod
    def _fallback_card(name: str) -> bool:
        return "基本" not in name

    def _select_fallback_candidate(
        self,
        context: Context,
        scanned_entries: list[tuple[object, str]],
        versions: Optional[list[int]] = None,
        *,
        custom_infos: Optional[list] = None,
        emit_log: bool = True,
    ) -> Optional[tuple[object, str]]:
        """复制卡未命中优先获取名单时，按高优出牌卡 > 高稀有度非基本卡 > 非基本卡 > 首张兜底（同名优先高定制副本）。"""
        self._last_fallback_meta = None
        if not scanned_entries:
            return None
        profession, priority_names, _ = _load_card_fallback_context(context)
        choice = card_fallback.choose_copy_candidate(
            [name for _, name in scanned_entries],
            profession=profession,
            priority_card_names=priority_names,
        )
        index = choice.get("index")
        if index is None or not (0 <= index < len(scanned_entries)):
            return None
        chosen_index = index
        if versions is not None and chosen_index < len(versions):
            chosen_name = scanned_entries[chosen_index][1]
            best_ver = versions[chosen_index]
            for idx, (_, cand_name) in enumerate(scanned_entries):
                if idx >= len(versions):
                    break
                if self._matches_target(cand_name, chosen_name) and versions[idx] < best_ver:
                    best_ver = versions[idx]
                    chosen_index = idx
        location, name = scanned_entries[chosen_index]
        pos = self._location_pos(location)
        raw_reason = choice.get("reason")
        reason_zh = _format_fallback_reason(raw_reason)
        custom_info = (
            custom_infos[chosen_index]
            if custom_infos is not None and chosen_index < len(custom_infos)
            else (None, None)
        )
        card_label = (
            common.format_card_log_label(name, upgraded=True, customized=custom_info[0], custom_count=custom_info[1])
            if (name and str(name).strip()) else ""
        )
        self._last_fallback_meta = {"reason_zh": reason_zh, "is_protected_forced": False}
        _log_debug(f"{self._log_label()}: 名单未命中，默认复制「{card_label}」@ {pos}（reason={raw_reason}）")
        if emit_log:
            logger.info(f"{self._log_label()}: 未命中名单，默认复制「{card_label}」（{reason_zh}）")
        return location, name

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        specs = ProduceHIF__ProduceHIFCardSwapAuto()._load_swap_want(context)
        targets = [spec["name"] for spec in specs if spec.get("name")]
        return self._delete_matching_card(context, targets, allow_basic=True)


@AgentServer.custom_action("ProduceHIF__ProduceHIFSupplyCardAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFSupplyCardAuto(CustomAction):
    """HIF 差し入れ过场与技能卡领取：过场跳过动画，技能卡页按优先获取名单选卡（支持再抽選），饮料页交由专用动作。"""

    CLICK_DELAY = 1.0
    SCAN_CLICK_DELAY = 0.35
    # 支给技能卡页（720x1280）：默认3张；老师活动开启后为4张。
    SUPPLY_CARD_SLOTS = [(220, 885), (360, 885), (500, 885)]
    TEACHER_EVENT_SUPPLY_CARD_SLOTS = [(150, 885), (290, 885), (430, 885), (568, 885)]
    CARD_PROMPT_ROI = [90, 570, 560, 110]
    CARD_PROMPT_EXPECTED = "受け取るスキルカード"
    SUPPLY_TITLE_ROI = [0, 0, 200, 100]
    SUPPLY_TITLE_EXPECTED = "差し入れ"
    # 支给详情的居中标题在分隔线之上；右侧费用及下方效果不属于卡名。
    CARD_NAME_ROI = [120, 490, 440, 50]
    OCR_ALL = r"[^\n]+"
    RECEIVE_POS = (358, 1094)      # 底部「受け取る」
    # 「再抽選」在受け取る右侧，与授业候选页同一行；仅按 OCR 点击，读不到即视为次数已用完。
    REDRAW_ROI = [480, 1060, 240, 70]
    DETAIL_STABLE_COUNT = 2
    DETAIL_SAFE_STABLE_COUNT = 3
    DETAIL_STABLE_TIMEOUT = 3.0
    DETAIL_POLL_INTERVAL = 0.12
    DETAIL_SAFE_MIN_ELAPSED = 0.75
    ADVANCE_INTERVAL = 0.4
    ADVANCE_CLICKS_MAX = 20
    CARD_RECEIVED_GUARD_SECONDS = 60.0
    RESELECT_VERIFY_RETRIES = 2
    _card_received_task_id = None
    _card_received_until = 0.0
    _scan_prev_name: Optional[str] = None

    @classmethod
    def is_card_received_guard_active(cls, task_id) -> bool:
        """只读查询指定 task_id 是否仍处于领卡退场保护窗内（供识别器门控与动作共用）。"""
        if task_id is None or isinstance(task_id, bool):
            return False
        recorded = cls._card_received_task_id
        if recorded is None or isinstance(recorded, bool) or task_id != recorded:
            return False
        return time.monotonic() < cls._card_received_until

    def _click(self, context: Context, pos, delay=None):
        common.check_stop(context)
        if delay is not None:
            delay_s = delay
        else:
            delay_s = getattr(self, "_active_click_delay", None)
            if delay_s is None:
                delay_s = self.CLICK_DELAY
        common.click_running(context, pos[0], pos[1], delay=delay_s)
        common.check_stop(context)

    def _reset_scan_state(self) -> None:
        self._scan_prev_name = ""
        self._scan_click_at = None
        self._scan_click_delay = 0.0

    def _click_scan_slot(self, context: Context, pos) -> None:
        if getattr(self, "_scan_prev_name", None) is None:
            self._scan_prev_name = ""
        self._scan_click_at = time.monotonic()
        self._scan_click_delay = self.SCAN_CLICK_DELAY
        prev_delay = getattr(self, "_active_click_delay", None)
        self._active_click_delay = self.SCAN_CLICK_DELAY
        try:
            self._click(context, pos)
        finally:
            self._active_click_delay = prev_delay

    def _is_card_screen(self, context: Context, image) -> bool:
        """通过「受け取るスキルカード」提示，区分技能卡页和饮料页。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.CARD_PROMPT_ROI,
                        "expected": self.CARD_PROMPT_EXPECTED,
                    }
                },
            )
            return bool(reco and reco.hit)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF技能卡领取: 识别技能卡页异常：{e}")
            return False

    def _is_supply_scene(self, context: Context, image) -> bool:
        """确认仍在差し入れ场景，避免过场点击落到下一天行动页。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.SUPPLY_TITLE_ROI,
                        "expected": self.SUPPLY_TITLE_EXPECTED,
                    }
                },
            )
            return bool(reco and reco.hit)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF支给过场: 识别页眉异常：{e}")
            return False

    def _select_wanted_card(self, context: Context) -> bool:
        """按当前职业优先获取卡名单领取新卡；开启「支给再抽选」时重抽，直到「再抽選」按钮消失。"""
        self._last_scan_verify_failed = False
        self._last_wanted_empty = False
        swap = ProduceHIF__ProduceHIFCardSwapAuto()
        specs = swap._load_swap_want(context)
        if not specs:
            self._last_wanted_empty = True
            _log_debug("HIF技能卡领取: 当前职业未配置优先获取卡，跳过扫卡")
            return False
        if self._scan_wanted_card(context, swap, specs):
            return True
        if getattr(self, "_last_scan_verify_failed", False):
            return False
        if not swap.redraw_switch_enabled(context, swap.SUPPLY_REDRAW_NODE, "支给"):
            logger.debug("HIF技能卡领取: 支给再抽选已关闭，不再抽选")
            return False
        if swap._redraw_exhausted:
            logger.debug("HIF技能卡领取: 本轮「再抽選」按钮已消失，停止再抽选")
            return False
        for _ in range(swap.REDRAW_PAGE_SAFETY_MAX):
            if getattr(context.tasker, "stopping", False):
                return False
            pos = swap.locate_redraw(context, self.REDRAW_ROI)
            if pos is None:
                if not getattr(context.tasker, "stopping", False):
                    swap.mark_redraw_exhausted("支给")
                return False
            before = swap._candidate_region(common._hif_nonbattle_screencap(context))
            logger.debug(f"HIF技能卡领取: 候选卡均非优先获取卡 → 点「再抽選」 @ {pos}")
            self._click(context, pos)
            swap.note_redraw("支给", pos)
            if not swap._wait_candidate_refresh(context, before):
                if getattr(context.tasker, "stopping", False):
                    return False
                logger.warning(f"HIF技能卡领取: 再抽选后{swap.REDRAW_REFRESH_TIMEOUT:.0f}秒候选卡仍未刷新（可能通信卡顿），按当前画面继续扫描")
            self._wait_card_page_ready(context)
            if self._scan_wanted_card(context, swap, specs):
                return True
            if getattr(self, "_last_scan_verify_failed", False):
                return False
        logger.warning(f"HIF技能卡领取: 本页已再抽选 {swap.REDRAW_PAGE_SAFETY_MAX} 次仍可见「再抽選」按钮，已达单页上限停止")
        return False

    def _wait_card_page_ready(self, context: Context) -> bool:
        """再抽选后等领取提示可见且候选卡面连续稳定，再逐张扫描。"""
        deadline = time.monotonic() + 6.0
        previous, stable = None, 0
        while time.monotonic() < deadline:
            if common._hif_stopping(context):
                return False
            image = common._hif_nonbattle_screencap(context)
            current = None
            if cv2 is not None:
                frame = common.normalized_image(image)
                if frame is not None:
                    current = frame[800:980, 80:640].copy()
            unchanged = current is None or (previous is not None and cv2.norm(
                current, previous, cv2.NORM_L1) / current.size <= 2.5)
            stable = stable + 1 if self._is_card_screen(context, image) and unchanged else 0
            previous = current
            if stable >= 3:
                return True
            if not common.wait_running(context, 0.25):
                return False
        logger.warning("HIF技能卡领取: 再抽选后候选页仍未稳定，等待超时，继续扫描")
        return False

    def _reselect_and_verify_supply_slot(
        self,
        context: Context,
        swap,
        pos: tuple[int, int],
        slots: list[tuple[int, int]],
        *,
        expected_name: str,
        expected_upgraded: bool,
    ) -> Optional[str]:
        """回点支给最优候选格并复核稳态卡名与强化 + 状态；已有橙框不重击，误开详情自动关闭。"""
        for _ in range(self.RESELECT_VERIFY_RETRIES + 1):
            if common._hif_stopping(context):
                return None
            cur_frame = _try_screencap_720p(context)
            if cur_frame is not None and _is_candidate_detail_open(context, cur_frame, log_label="HIF技能卡领取"):
                if not _close_candidate_detail(context, cur_frame, log_label="HIF技能卡领取"):
                    return None
                cur_frame = _try_screencap_720p(context)
            if cur_frame is None or not _slot_orange_selected(cur_frame, pos):
                self._scan_click_at = time.monotonic()
                self._scan_click_delay = self.CLICK_DELAY
                self._click(context, pos)
                if common._hif_stopping(context):
                    self._scan_click_at = None
                    self._scan_click_delay = 0.0
                    return None
            else:
                self._scan_click_at = None
                self._scan_click_delay = 0.0
            self._scan_prev_name = ""
            verified_name = self._wait_supply_card_name(context)
            if common._hif_stopping(context):
                return None
            after_frame = _try_screencap_720p(context)
            if after_frame is not None and _is_candidate_detail_open(context, after_frame, log_label="HIF技能卡领取"):
                if not _close_candidate_detail(context, after_frame, log_label="HIF技能卡领取"):
                    return None
                continue
            other_orange = after_frame is not None and any(
                other != pos and _slot_orange_selected(after_frame, other) for other in slots
            )
            if other_orange:
                logger.warning("HIF技能卡领取: 重新选中核对时焦点仍在其他卡位，重试选卡")
                continue
            if (
                verified_name
                and swap.remembered_card_name_hit(verified_name, expected_name)
                and _is_upgraded_name(verified_name) == expected_upgraded
            ):
                self._scan_prev_name = _normalize_scan_name(verified_name)
                return verified_name
            logger.warning(
                f"HIF技能卡领取: 重新选中核对卡名或强化状态不符（期望「{expected_name}」，"
                f"实读「{verified_name or '未识别'}」），重试选卡"
            )
        return None

    def _scan_wanted_card(self, context: Context, swap, specs: list) -> bool:
        scanned: list[tuple[tuple[int, int], str]] = []
        self._last_scanned_candidates = scanned
        self._last_scan_verify_failed = False
        self._reset_scan_state()
        slots = list(self._candidate_slots(context))
        best = None  # ((rank, upg_rank, index), index, pos, name_text, is_upgraded)
        last_clicked_idx: Optional[int] = None
        for index, pos in enumerate(slots):
            if common._hif_stopping(context):
                return False
            self._click_scan_slot(context, pos)
            last_clicked_idx = index
            name_text = self._wait_supply_card_name(context)
            self._scan_prev_name = _normalize_scan_name(name_text) if name_text else ""
            scanned.append((pos, name_text or ""))
            matched = next(
                ((rank, spec) for rank, spec in enumerate(specs)
                 if spec.get("name") and swap.remembered_card_name_hit(name_text, spec.get("name"))),
                None,
            )
            if matched is not None:
                rank, spec = matched
                cid = spec.get("card_id")
                is_upgraded = _is_upgraded_name(name_text)
                is_upgradable = _is_card_upgradable(name_text, card_id=cid)
                cand_key = (rank, 0 if is_upgraded else 1, index)
                if best is None or cand_key < best[0]:
                    best = (cand_key, index, pos, name_text, is_upgraded)
                logger.debug(
                    f"HIF技能卡领取: 第{index + 1}张 卡名=[{name_text}] → 命中优先获取卡(顺位{rank + 1}，"
                    f"{'已强化' if is_upgraded else ('不可强化' if not is_upgradable else '未强化')})"
                )
                if rank == 0 and (is_upgraded or not is_upgradable):
                    break
                continue
            logger.debug(f"HIF技能卡领取: 第{index + 1}张 卡名=[{name_text or '未读到'}] → 非优先获取卡")
        if best is None:
            return False
        (rank, _, _), best_idx, best_pos, best_name, best_upgraded = best
        verified_name = best_name
        if best_idx != last_clicked_idx:
            rechecked = self._reselect_and_verify_supply_slot(
                context,
                swap,
                best_pos,
                slots,
                expected_name=best_name,
                expected_upgraded=best_upgraded,
            )
            if rechecked is None:
                self._last_scan_verify_failed = True
                logger.warning(f"HIF技能卡领取: 重新选中核对第{best_idx + 1}张「{best_name}」失败，取消点击「受け取る」")
                return False
            verified_name = rechecked
        logger.info(
            f"HIF技能卡领取: 选择第{best_idx + 1}张「{verified_name}」（优先获取第{rank + 1}位）"
        )
        return True

    def _choose_fallback_slot(self, context: Context) -> tuple[int, int]:
        """未命中优先获取名单时，按游戏おすすめ > 出牌高优卡 > 目录元数据 > 首张兜底。"""
        slots = self._candidate_slots(context)
        scanned = getattr(self, "_last_scanned_candidates", None) or []
        if not scanned or not any(name for _, name in scanned):
            if getattr(self, "_last_wanted_empty", False):
                _log_debug(f"HIF技能卡领取: 当前职业未配置优先获取卡，默认选择第1张 @ {slots[0]}")
                logger.info("HIF技能卡领取: 当前职业未配置优先获取卡，默认选择第1张")
            else:
                _log_debug(f"HIF技能卡领取: 未命中优先获取名单（无候选卡名），默认选择第1张 @ {slots[0]}")
                logger.info("HIF技能卡领取: 未命中优先获取名单，默认选择第1张")
            return slots[0]
        profession, priority_names, _ = _load_card_fallback_context(context)
        recommended_idx = _detect_recommended_slot(context, [pos for pos, _ in scanned])
        choice = card_fallback.choose_acquisition_candidate(
            [name for _, name in scanned],
            profession=profession,
            priority_card_names=priority_names,
            recommended_index=recommended_idx,
        )
        index = choice.get("index")
        if index is None or not (0 <= index < len(scanned)):
            _log_debug(f"HIF技能卡领取: 未命中优先获取名单（兜底索引无效），默认选择第1张 @ {slots[0]}")
            logger.info("HIF技能卡领取: 未命中优先获取名单，默认选择第1张")
            return slots[0]
        pos, name = scanned[index]
        raw_reason = choice.get("reason")
        reason_zh = _format_fallback_reason(raw_reason)
        _log_debug(f"HIF技能卡领取: 默认选择第{index + 1}张「{name}」@ {pos}（reason={raw_reason}）")
        logger.info(f"HIF技能卡领取: 未命中优先获取名单，默认选择第{index + 1}张「{name}」（{reason_zh}）")
        return pos

    @staticmethod
    def _supply_name_from_results(results) -> str:
        """只拼接卡名所在的第一行，排除卡种图标和下方效果文字，保留末尾强化 + 号。"""
        in_band = []
        for r in results or ():
            box = common.coerce_box4(getattr(r, "box", None), require_positive=True)
            if (
                box is not None
                and 120 <= box[0] < 560
                and 490 <= box[1] <= 520
                and box[1] + box[3] <= 540
                and box[3] >= 20
            ):
                in_band.append((box, r))
        plus_tokens = [
            (box, r) for box, r in in_band
            if re.fullmatch(r"[+＋]+", (r.text or "").strip())
        ]
        text = [
            (box, r) for box, r in in_band
            if not re.fullmatch(r"[A-Za-z0-9+＋\-]+", (r.text or "").strip())
        ]
        if not text:
            return ""
        top = min(box[1] for box, _ in text)
        line = sorted(((box, r) for box, r in text if abs(box[1] - top) <= 12), key=lambda item: item[0][0])
        cleaned = _clean_ocr_card_name("".join(r.text or "" for _, r in line))
        if cleaned and not cleaned.endswith(("+", "＋")) and plus_tokens:
            min_x = line[0][0][0]
            if any(abs(box[1] - top) <= 16 and box[0] >= min_x for box, _ in plus_tokens):
                cleaned += "+"
        return cleaned

    def _wait_supply_card_name(self, context: Context) -> str:
        def read_frame():
            image = common._hif_nonbattle_screencap(context)
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.CARD_NAME_ROI,
                        "expected": self.OCR_ALL,
                    }
                },
            )
            name = self._supply_name_from_results(reco.filtered_results if reco and reco.hit else [])
            return image, name

        _, name = _wait_tiered_stable_name(
            self,
            context,
            read_frame,
            timeout_warning="HIF技能卡领取: 卡名未能稳定识别，本格按未识别处理",
        )
        return name

    def _candidate_slots(self, context: Context) -> list:
        if ProduceHIF__ProduceHIFCardSwapAuto._teacher_event_enabled(context):
            return self.TEACHER_EVENT_SUPPLY_CARD_SLOTS
        return self.SUPPLY_CARD_SLOTS

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        self._last_scanned_candidates = []
        self._last_wanted_empty = False
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        task_id = getattr(getattr(argv, "task_detail", None), "task_id", None)
        if self._is_card_screen(context, image):
            self._last_scan_verify_failed = False
            selected = self._select_wanted_card(context)
            common.check_stop(context)
            if getattr(self, "_last_scan_verify_failed", False):
                return False
            if not selected:
                fallback_pos = self._choose_fallback_slot(context)
                cur_frame = _try_screencap_720p(context)
                if cur_frame is None or not _slot_orange_selected(cur_frame, fallback_pos):
                    self._click(context, fallback_pos)
            common.check_stop(context)
            logger.debug(f"HIF技能卡领取: 点击受け取る @ {self.RECEIVE_POS}")
            self._click(context, self.RECEIVE_POS)
            self.__class__._card_received_task_id = task_id
            self.__class__._card_received_until = time.monotonic() + self.CARD_RECEIVED_GUARD_SECONDS
            return True
        if self.__class__.is_card_received_guard_active(task_id):
            logger.debug("HIF技能卡领取: 本次任务已领卡，忽略退场动画中的支给页眉")
            return True
        if ProduceHIF__ProduceHIFDrinkAuto()._is_receive_drink_screen(context, image):
            return True  # 饮料领取交给优先级更高的 ProduceHIF__ProduceHIFDrinkFlag
        if not self._is_supply_scene(context, image):
            return True
        # 动画无需静止；每次左上角点击后重新确认页面，领取页出现就立即交回外层。
        for clicks in range(self.ADVANCE_CLICKS_MAX + 1):
            if common._hif_stopping(context):
                return True
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return True
            if (self._is_card_screen(context, image)
                    or ProduceHIF__ProduceHIFDrinkAuto()._is_receive_drink_screen(context, image)):
                return True
            if not self._is_supply_scene(context, image):
                logger.debug("HIF支给过场: 已离开支给场景，停止左上角点击")
                return True
            if clicks == self.ADVANCE_CLICKS_MAX:
                break
            logger.debug(f"HIF支给过场: 点击左上角跳过动画 {clicks + 1}/{self.ADVANCE_CLICKS_MAX}")
            context.run_action("ProduceHIF__Click_1")
            common.wait_running(context, self.ADVANCE_INTERVAL, step=self.ADVANCE_INTERVAL)
        logger.warning("HIF支给过场: 多次点击后仍未进入饮料或技能卡领取页")
        return False
