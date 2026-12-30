"""HIF 商店与定制：相谈商店（购饮/删卡）与中场技能卡定制。"""
import os
import re
import json
import math
import time
import traceback
import unicodedata
from collections import Counter

import numpy as np

# opencv 为可选依赖。未安装时不让 agent 启动整体崩溃；
# 饮料识别降级，授业定制标记未确认时按非定制卡处理。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from typing import Iterable, Optional

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from extensions.hif import drink_policy, strategy_v2
from extensions.hif.recovery import state as _hif_recovery

from . import common, drinks, ui_ops
from .deck import ProduceHIF__ProduceHIFCardSwapAuto, ProduceHIF__ProduceHIFCardDeleteAuto
from .battle import ProduceHIF__ProduceCardsAuto
from .common import _hif_date_interrupt
from .drinks import ProduceHIF__ProduceHIFDrinkAuto

# 战前最大体力按需被动采样：仅策略引用 stamina_max/stamina_pct 时触发 1 次 OCR，未引用时零开销。
# 日程 HUD 位于商店 HUD 下方；左缘 x=328 避开红心防 ❤33/33 掉分，高度避开下方 P 点行。
_STAMINA_MAX_METRICS = frozenset({"stamina_max", "stamina_pct"})
STAMINA_DAY_ROI = [328, 56, 122, 50]
STAMINA_SHOP_ROI = [328, 48, 122, 42]
STAMINA_INTERVAL_SHOP_ROI = [328, 48, 122, 42]
STAMINA_MIN_OCR_SCORE = 0.80


def _log_debug(message: str) -> None:
    """安全写入 DEBUG 日志，兼容仅提供 info/warning 的精简测试桩。"""
    debug_fn = getattr(logger, "debug", None)
    if callable(debug_fn):
        debug_fn(message)


def _format_skip_reason_for_log(reason: str) -> str:
    """将内部 skipped_cards 原因转为平铺中文玩家日志（去内部黑话与嵌套括号）。"""
    text = str(reason or "").strip()
    if not text:
        return ""
    if "有界复核后仍未确认" in text:
        text = re.sub(
            r"（([^（）]*(?:（[^（）]*）[^（）]*)*)有界复核后仍未确认，已跳过）",
            lambda m: "，" + re.sub(r"（第\d+行第\d+列）", "", m.group(1)) + "多次复核仍未能确认卡名已跳过",
            text,
        )
        text = text.replace("有界复核后仍未确认", "多次复核仍未能确认卡名")
    if "未完成目标: " in text:
        head, tail = text.split("未完成目标: ", 1)
        items = [part.strip().replace("=", " ") for part in tail.split(",") if part.strip()]
        text = f"{head}未完成目标：{'、'.join(items)}"
    return text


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


def _strategy_needs_stamina_max(context: Context) -> bool:
    try:
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
    except Exception:  # pylint: disable=broad-except
        return False
    view = common._safe_profession_view(profession)
    if not isinstance(view, dict):
        return False
    battle = view.get("battle")
    metrics = battle.get("required_hud_metrics") if isinstance(battle, dict) else None
    if not isinstance(metrics, (set, frozenset, list, tuple)):
        return False
    return bool(_STAMINA_MAX_METRICS.intersection(metrics))


def read_hud_stamina(context: Context, image, roi: list[int]) -> Optional[tuple[int, int]]:
    """只读采集战前/商店 HUD 体力 (current, maximum)，通过 common.parse_stamina_fraction_ocr 剥离下方 P 点残片。"""
    if image is None or common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
        return None
    try:
        reco = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": r"\d{1,3}\s*/\s*\d{1,3}",
                }
            },
        )
    except Exception as exc:  # pylint: disable=broad-except
        _log_debug(f"HIF体力上限采样: OCR异常 roi={list(roi)} {exc!r}")
        logger.warning(f"HIF体力上限采样: 体力识别异常：{exc}")
        return None
    if reco is None:
        return None
    parsed = None
    if getattr(reco, "hit", False):
        items = list(getattr(reco, "filtered_results", None) or ())
        if not items and getattr(reco, "best_result", None) is not None:
            items = [reco.best_result]
        parsed = common.parse_stamina_fraction_ocr(items, min_score=STAMINA_MIN_OCR_SCORE)
    if parsed is None:
        all_items = list(getattr(reco, "all_results", None) or ())
        if all_items:
            parsed = common.parse_stamina_fraction_ocr(all_items, min_score=STAMINA_MIN_OCR_SCORE)
    return parsed


def maybe_sample_stamina_max(context: Context, image, roi: list[int]) -> Optional[int]:
    """仅当当前策略需要 stamina_max/stamina_pct 时做 1 次只读 OCR 并透传最大体力；失败静默返回 None。"""
    if image is None or common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
        return None
    if not _strategy_needs_stamina_max(context):
        return None
    parsed = read_hud_stamina(context, image, roi)
    if parsed is None:
        return None
    cur_val, max_val = parsed
    recorder = getattr(common, "record_task_stamina_max", None)
    if callable(recorder):
        recorder(max_val)
    logger.debug(f"HIF体力上限采样: {cur_val}/{max_val} (roi={list(roi)})")
    return max_val


@AgentServer.custom_action("ProduceHIF__ProduceHIFConsultAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFConsultAuto(CustomAction):
    """HIF 相谈：按当前职业饮料名单购买，随后结束相谈。"""

    CLICK_DELAY = 0.8
    # 从行动页进入商店时，必须先同时看到左上「相谈」和中央兑换说明，才说明真正
    # 进入了商店；随后饮料格仍会播放展开动画。不能从点击相谈起直接计时。
    SHOP_READY_MIN_DELAY = 1.5
    SHOP_FINISH_ONLY_MIN_DELAY = 1.0
    SHOP_READY_DELAY = 10.0
    FINISH_CONFIRM_TIMEOUT = 3.5
    FINISH_RETRY_DELAY = 1.2
    FINISH_CONFIRM_POLL = 0.25
    SHOP_SHELF_VIEW = (50, 620, 670, 865)
    # 进店动画会压暗价格条：上排 y=610..680，相谈下排 y=760..840，中场下排 y=820..865；
    # 顶部 P 点区覆盖中场 (y=80..140) 与相谈 (y=100..154)，止滚后再读余额与货架。
    SHOP_UPPER_PRICE_STRIP = (610, 680, 50, 665)
    SHOP_LOWER_PRICE_STRIP = (760, 840, 50, 670)
    INTERVAL_LOWER_PRICE_STRIP = (820, 865, 50, 670)
    SHOP_BALANCE_STRIP = (80, 154, 320, 450)
    INTERVAL_BALANCE_STRIP = (80, 140, 320, 450)
    CONSULT_BALANCE_STRIP = (100, 154, 320, 450)
    SHOP_UPPER_BRIGHT_THRESHOLD = 230
    SHOP_UPPER_BRIGHT_RATIO = 0.12
    SHOP_LOWER_BRIGHT_THRESHOLD = 200
    SHOP_LOWER_BRIGHT_RATIO = 0.08
    SHOP_BALANCE_PIXEL_DIFF = 25
    SHOP_BALANCE_CHANGE_RATIO = 0.015
    CONSULT_POST_EXCHANGE_TIMEOUT = 5.0
    CONSULT_POST_EXCHANGE_POLL = 0.25
    # 入店前每秒点左上角跳过卡/饮料获得演出；选择页交给对应节点。
    SHOP_READY_TAP_POS = (10, 20)
    SHOP_READY_TAP_INTERVAL = 1.0
    SHOP_READY_TIMEOUT = 30.0
    SHOP_READY_POLL_INTERVAL = 0.2
    SHOP_TITLE_ROI = [0, 0, 220, 170]
    SHOP_TITLE_EXPECTED = r"(?:相[谈談]|相談)"
    SHOP_DETAIL_ROI = [40, 240, 650, 125]
    SHOP_DETAIL_EXPECTED = r"(?:Pポイント.*)?交換するものを選んでください"
    # 点击终了后，背景仍会短暂显示相谈商店。该窗口内禁止商店识别再次触发购饮。
    SHOP_FINISHED_GUARD_SECONDS = 6.0
    _shop_finished_until = 0.0
    CONSULT_ROI = [0, 1000, 720, 150]
    # 按钮文字只有「相談」；整行匹配，避免剧情台词「……相談させてほしい。」误命中。
    CONSULT_EXPECTED = r"^相[谈談]$"
    CONSULT_FALLBACK_POS = (360, 1000)
    # 商店只扫描下排 4 个 P 饮料；上排是技能卡，不能购买。
    DRINK_SLOTS = [(128, 730), (282, 730), (437, 730), (592, 730)]
    # 饮料点击后详情面板的刷新可能慢于按钮响应；先确认当前格出现选中边框，
    # 再读名称，避免已兑换格点不动时沿用上一格的详情。
    DRINK_DETAIL_WAIT = 1.5
    DRINK_DETAIL_MAX_ATTEMPTS = 3
    NAME_ROI = [190, 170, 470, 50]  # 只覆盖商店详情标题行，避开 y≈224 起的效果文字
    OCR_ALL = r"[^\n]+"
    EXCHANGE_ROI = [220, 1020, 300, 130]
    EXCHANGE_EXPECTED = "交換する"
    EXCHANGE_FALLBACK_POS = (360, 1085)
    # 点击「交換する」后出现的二次确认弹窗（截图 20260904-223305）。
    # ROI 仅覆盖右下确认按钮，避免把弹窗标题「交換確認」误当成按钮。
    EXCHANGE_CONFIRM_ROI = [350, 1080, 320, 150]
    EXCHANGE_CONFIRM_EXPECTED = "交換"
    END_ROI = [550, 1020, 170, 160]
    END_EXPECTED = "終了"
    END_FALLBACK_POS = (642, 1085)
    # 饮料栏最多 4 格；上限用于应对余额不足、点击未生效等异常，避免留在商店循环。
    MAX_PURCHASES = 4
    BUY_DRINK_NODE = "ProduceHIF__ProduceHIFConsultBuyDrink"
    CUSTOM_END_BUY_DRINK_NODE = "ProduceHIF__ProduceHIFCustomEndBuyDrink"
    # 中场（インターバル）下排右两格饮料中心（y=757），与相谈商店下排 y=730 解耦，防价格与售罄 ROI 截断。
    CUSTOM_END_DRINK_SLOTS = [(437, 757), (597, 757)]
    CUSTOM_END_MIN_POINTS = 50
    DRINK_RARITY_MIN_POINTS = {"R": 50, "SR": 75, "SSR": 100}
    CUSTOM_END_REFRESH_POS = (118, 1058)
    CUSTOM_END_REFRESH_CLICK_DELAY = 0.25
    CUSTOM_END_REFRESH_MIN_WAIT = 0.35
    CUSTOM_END_REFRESH_TIMEOUT = 2.0
    CUSTOM_END_REFRESH_POLL = 0.15
    CUSTOM_END_REFRESH_SHELF_DIFF = 8.0
    CUSTOM_END_DRINK_SHELF_VIEW = (374, 694, 660, 820)
    # リフレッシュ按钮下方白胶囊右侧 P 点费用（避开 x=52..70 黄色 P 标防粘连成 "P 40"，实机 10/10 帧 1.000 命中）。
    CUSTOM_END_REFRESH_COST_ROI = [74, 1091, 104, 36]
    CUSTOM_END_REFRESH_COST_MAX = 999
    CUSTOM_END_REFRESH_COST_MIN_SCORE = 0.70
    # 放宽人工刷新上限作防死循环兜底；常规退出交由刷新费/余额门禁、持饮上限与连续未扣费防呆收口。
    CUSTOM_END_MAX_REFRESHES = 40
    CUSTOM_END_MAX_STALE_REFRESHES = 2
    # 中场货架 126×126 图标 0 点击视觉预筛门禁（严格高分/大分差，仅跳过确定不可买项，零盲买风险）。
    SHOP_PRESCREEN_MIN_SCORE = 0.84
    SHOP_PRESCREEN_MIN_MARGIN = 0.08
    SHOP_PRESCREEN_TARGET_GAP = 0.12
    SHOP_PRESCREEN_TARGET_ABS_CEIL = 0.72
    SHOP_PRESCREEN_COLLISION_MARGIN = 0.14
    SHOP_PRESCREEN_COLLISION_SECOND_CEIL = 0.75
    # P 点余额 ROI 区分相谈（y=100..154）与中场（y=80..140），支持四位数与千分位逗号。
    SHOP_POINTS_ROI = [320, 100, 130, 54]
    INTERVAL_SHOP_POINTS_ROI = [320, 80, 130, 60]
    # MaaFramework OCR 按 expected 逐框过滤；先保留数字与半/全角逗号片段，避免 "1," / "," / 全角数字被底层截丢，
    # 拼接并 NFKC 归一化后再用 SHOP_POINTS_EXPECTED 做完整千分位校验。
    SHOP_POINTS_OCR_EXPECTED = r"^[0-9０-９,，]+$"
    SHOP_POINTS_EXPECTED = r"^[0-9]+(?:,[0-9]{3})*$"
    SHOP_POINTS_MAX_VALUE = 99999
    SLOT_BOX_HALF = 63
    SALE_BADGE_EXPECTED = r"[Ss][Aa][Ll][Ee]"
    REDEEMED_EXPECTED = r"交換済|購入済|SOLD\s*OUT|売り切れ"
    CUSTOM_END_POST_EXCHANGE_DELAY = 3.0
    CUSTOM_END_POST_EXCHANGE_MIN_WAIT = 0.5
    CUSTOM_END_POST_EXCHANGE_CONTINUE_DELAY = 0.25
    CUSTOM_END_POST_EXCHANGE_RETRY_TAP_AFTER = 1.5
    CUSTOM_END_POST_EXCHANGE_EXITED_RETRY_AFTER = 1.0
    CUSTOM_END_POST_EXCHANGE_MAX_RETRY_TAPS = 2
    CUSTOM_END_POST_EXCHANGE_OVERLAY_EXIT_DIFF = 15.0
    CUSTOM_END_POST_EXCHANGE_OVERLAY_EXIT_FRAMES = 2
    CUSTOM_END_POST_EXCHANGE_OVERLAY_VIEW = (60, 200, 660, 1080)
    CUSTOM_END_CONFIRM_TIMEOUT = 3.0
    CUSTOM_END_POST_EXCHANGE_TIMEOUT = 5.0
    CUSTOM_END_POST_EXCHANGE_POLL = 0.25
    # 上方安全空白/提示区：避开顶栏返回/HUD(y<=170)与两排商品槽(y>=450，原 y=640 紧邻货架边缘)。
    CUSTOM_END_CONTINUE_POS = (360, 320)
    CUSTOM_END_SHOP_TITLE_EXPECTED = "インターバル"
    CUSTOM_END_SHOP_DETAIL_EXPECTED = r"(?:Pポイント.*)?利用するものを選んでください"
    # 相谈商店中的「削除」入口（截图 20260911-225746）：位于强化按钮右侧。
    DELETE_ENTRY_ROI = [350, 900, 350, 130]
    DELETE_ENTRY_EXPECTED = "削除"
    DELETE_ENTRY_FALLBACK_POS = (520, 970)
    # 商店购删后偶发偶像纯白评论气泡盖住右下 ✕終了（实测白色占比 ≈0.93，正常商品页 0.0）。
    COMMENT_BUBBLE_BOX = (60, 975, 600, 110)
    COMMENT_BUBBLE_TAP_POINT = (360, 1020)

    @staticmethod
    def _click(context: Context, pos, delay=None) -> None:
        if common._hif_stopping(context):
            return
        delay_s = delay if delay is not None else ProduceHIF__ProduceHIFConsultAuto.CLICK_DELAY
        common.click_running(context, pos[0], pos[1], delay=delay_s)

    @classmethod
    def _shop_finish_guard_active(cls) -> bool:
        """终了退出动画期间，避免将残留的相谈画面重新识别为商店。"""
        return time.time() < cls._shop_finished_until

    def _read_ocr(self, context: Context, image, roi: list, expected: str) -> str:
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
            _log_debug(f"HIF相谈: OCR异常 roi={roi} {e!r}")
            logger.warning(f"HIF相谈: 文字识别异常：{e}")
            return ""
        if not (reco and reco.hit and reco.filtered_results):
            return ""
        return "".join(result.text for result in reco.filtered_results)

    _OCR_BUTTON_DISPLAY_LABELS = {
        "交换する": "交換する",
        "终了": "終了",
        "削除入口": "削除",
    }

    def _click_ocr_or_fallback(
        self, context: Context, image, roi: list, expected: str, fallback, label: str, log_label: str = "HIF相谈",
    ) -> None:
        display_label = self._OCR_BUTTON_DISPLAY_LABELS.get(label, label)
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": roi, "expected": expected,
                    }
                },
            )
            if reco and reco.hit and reco.filtered_results:
                box = common.coerce_box4(getattr(reco.filtered_results[0], "box", None), require_positive=True)
                if box is not None:
                    pos = (box[0] + box[2] // 2, box[1] + box[3] // 2)
                    _log_debug(f"{log_label}: 点击{display_label} @ {pos}")
                    self._click(context, pos)
                    return
        except Exception as e:  # pylint: disable=broad-except
            _log_debug(f"{log_label}: {display_label} OCR异常 roi={roi} {e!r}")
            logger.warning(f"{log_label}: 识别「{display_label}」按钮异常：{e}")
        _log_debug(f"{log_label}: 未识别到「{display_label}」，按默认位置点击 @ {fallback}")
        logger.info(f"{log_label}: 未识别到「{display_label}」按钮，按默认位置点击")
        self._click(context, fallback)

    def _open_consult(self, context: Context) -> None:
        image = common._hif_nonbattle_screencap(context)
        self._click_ocr_or_fallback(
            context, image, self.CONSULT_ROI, self.CONSULT_EXPECTED,
            self.CONSULT_FALLBACK_POS, "相谈",
        )

    @staticmethod
    def _v2_custom_shop(context: Context) -> Optional[dict]:
        try:
            profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        except Exception:  # pylint: disable=broad-except
            return None
        view = common._safe_profession_view(
            profession,
            legacy_path=common.HIF_DRINK_PROFILES_PATH,
            default_legacy_name="hif_drink_profiles.json",
        )
        return view["schedule"].get("custom_shop") if view is not None else None

    @staticmethod
    def _parse_reserve_points(shop_cfg: Optional[dict], key: str) -> int:
        """解析非负整数保留 P 点数；非法值或 <=0 视为不限（0）。"""
        if not isinstance(shop_cfg, dict):
            return 0
        raw = shop_cfg.get(key, 0)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            return 0
        return raw

    @classmethod
    def _drink_reserve_points(cls, context: Context) -> int:
        """读取 Schema v2 schedule.custom_shop.drink_reserve（买饮保留 P 点数下限）；未启用或未配置返回 0。"""
        return cls._parse_reserve_points(cls._v2_custom_shop(context), "drink_reserve")

    @classmethod
    def _heal_reserve_points(cls, context: Context) -> int:
        """读取 Schema v2 schedule.custom_shop.heal_reserve（回血保留 P 点数下限）；未启用或未配置返回 0。"""
        return cls._parse_reserve_points(cls._v2_custom_shop(context), "heal_reserve")

    def _buy_drinks_enabled(self, context: Context) -> bool:
        """读取「相谈购买饮料」开关；优先读 Schema v2 schedule.custom_shop，未启用 v2 时回退读旧管线节点。"""
        shop_cfg = self._v2_custom_shop(context)
        if shop_cfg is not None:
            return bool(shop_cfg.get("consult_buy_drink", False))
        try:
            node = context.get_node_data(self.BUY_DRINK_NODE)
            if node and node.get("enabled") is True:
                return True
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF相谈: 读取购买饮料策略开关失败（已按关闭处理）：{e}")
        return False

    def _buy_custom_end_drinks_enabled(self, context: Context) -> bool:
        """读取「技能卡定制后购买饮料」开关；优先读 Schema v2 schedule.custom_shop，未启用 v2 时回退读旧管线节点。"""
        shop_cfg = self._v2_custom_shop(context)
        if shop_cfg is not None:
            return bool(shop_cfg.get("custom_end_buy_drink", False))
        try:
            node = context.get_node_data(self.CUSTOM_END_BUY_DRINK_NODE)
            if node and node.get("enabled") is True:
                return True
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF相谈: 读取中场购饮策略开关失败（已按关闭处理）：{e}")
        return False

    def _read_shop_points(self, context: Context, image, interval: bool = False) -> Optional[int]:
        roi = self.INTERVAL_SHOP_POINTS_ROI if interval else self.SHOP_POINTS_ROI
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR", "roi": roi, "expected": self.SHOP_POINTS_OCR_EXPECTED,
                }},
            )
        except Exception as error:
            logger.warning(f"HIF相谈: P点识别异常：{error}")
            return None
        candidates = []
        x, y, width, height = roi
        for result in reco.filtered_results if reco and reco.hit else []:
            box = common.coerce_box4(getattr(result, "box", None), require_positive=True)
            if box is None or not (
                x <= box[0] + box[2] / 2 < x + width and y <= box[1] + box[3] / 2 < y + height
            ):
                continue
            text = unicodedata.normalize("NFKC", result.text or "").strip()
            if re.fullmatch(r"[0-9,]+", text):
                candidates.append((box, text))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0][0])
        # 同一余额可能拆成多个框（含千分位逗号）；只合并同一行且紧邻的片段，拒绝重叠候选和其他行。
        last_digit_box = None
        for idx, (box, tok) in enumerate(candidates):
            if idx > 0:
                left_box, left_tok = candidates[idx - 1]
                gap = box[0] - (left_box[0] + left_box[2])
                if not (-4 <= gap <= 8):
                    return None
                if tok == "," or left_tok == ",":
                    comma_box, digit_box = (box, left_box) if tok == "," else (left_box, box)
                    comma_cy = comma_box[1] + comma_box[3] / 2
                    if not (digit_box[1] - 4 <= comma_cy <= digit_box[1] + digit_box[3] + 4):
                        return None
            if tok != ",":
                if last_digit_box is not None and not (
                    abs(last_digit_box[1] + last_digit_box[3] / 2 - box[1] - box[3] / 2) <= 6
                    and min(last_digit_box[3], box[3]) >= max(last_digit_box[3], box[3]) * 0.6
                ):
                    return None
                last_digit_box = box
        text = "".join(text for _, text in candidates)
        if not re.fullmatch(self.SHOP_POINTS_EXPECTED, text):
            return None
        value = int(text.replace(",", ""))
        return value if 0 <= value <= self.SHOP_POINTS_MAX_VALUE else None

    def _wait_shop_points(self, context: Context, image, interval: bool = False) -> Optional[int]:
        previous = None
        # 刷新后可能处于动画中；最多读取8帧，连续两帧同值后才用于购买判断。
        for attempt in range(8):
            if common._hif_stopping(context):
                return None
            if attempt:
                if not common.wait_running(context, 0.25):
                    return None
                image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return None
            points = self._read_shop_points(context, image, True) if interval else self._read_shop_points(context, image)
            if points is not None and points == previous:
                self._last_points_image = image
                return points
            previous = points
        return None

    def _shop_main_visible(self, context: Context, image) -> bool:
        return bool(
            self._read_ocr(context, image, self.SHOP_TITLE_ROI, self.CUSTOM_END_SHOP_TITLE_EXPECTED)
            and self._read_ocr(context, image, self.SHOP_DETAIL_ROI, self.CUSTOM_END_SHOP_DETAIL_EXPECTED)
        )

    @classmethod
    def _min_target_drink_points(
        cls,
        priority_names: list[str],
        held_counts: dict[str, int],
        drinks_view: Optional[dict],
        *,
        is_pre_battle2: bool,
        fallback_buy: bool,
    ) -> int:
        """按剩余未达上限目标饮目录最低价（R=50/SR=75/SSR=100）计算最低购饮 P 点；开启兜底或含未知饮回落 50P。"""
        if fallback_buy or not priority_names:
            return cls.CUSTOM_END_MIN_POINTS
        catalog = drink_policy.load_drink_catalog()
        min_price: Optional[int] = None
        for name in priority_names:
            key = common._hif_drink_name_key(name)
            if not key:
                continue
            cap = strategy_v2.resolve_drink_owned_limit(
                drinks_view, name, is_pre_battle2=is_pre_battle2
            )
            if cap is not None and held_counts.get(key, 0) >= cap:
                continue
            entry = catalog.get(key)
            rarity = str(entry.get("rarity", "")).upper() if isinstance(entry, dict) else ""
            price = cls.DRINK_RARITY_MIN_POINTS.get(rarity)
            if price is None:
                return cls.CUSTOM_END_MIN_POINTS
            if min_price is None or price < min_price:
                min_price = price
        return min_price if min_price is not None else cls.CUSTOM_END_MIN_POINTS

    def _wait_after_custom_end_refresh(self, context: Context, before_image, points_before: Optional[int]) -> bool:
        """刷新后动态检测货架变化或 P 点下降并等待两帧稳态（带 2.0s 上限超时保底）；仅正常两帧稳态透传余额与截图。"""
        self._last_refresh_stable_state = None
        if common._hif_stopping(context):
            return False
        before_frame = common.normalized_image(before_image)
        click_is_stubbed = self._click is not ProduceHIF__ProduceHIFConsultAuto._click
        if before_frame is None and click_is_stubbed:
            return True
        controller = getattr(getattr(context, "tasker", None), "controller", None)
        if controller is None or not callable(getattr(controller, "post_screencap", None)):
            return common.wait_running(context, max(0.0, self.CUSTOM_END_REFRESH_TIMEOUT - self.CUSTOM_END_REFRESH_CLICK_DELAY))

        x0, y0, x1, y1 = self.CUSTOM_END_DRINK_SHELF_VIEW
        before_crop = before_frame[y0:y1, x0:x1] if before_frame is not None else None
        start = time.monotonic()
        max_wait = max(0.0, float(self.CUSTOM_END_REFRESH_TIMEOUT) - float(self.CUSTOM_END_REFRESH_CLICK_DELAY))
        deadline = start + max_wait
        min_wait = max(0.0, float(self.CUSTOM_END_REFRESH_MIN_WAIT) - float(self.CUSTOM_END_REFRESH_CLICK_DELAY))
        changed = False
        stable = 0
        prev_frame = None
        prev_points: Optional[int] = None
        while not common._hif_stopping(context) and time.monotonic() < deadline:
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            frame = common.normalized_image(image)
            pts = self._read_shop_points(context, image, interval=True)
            if pts is not None and points_before is not None and pts < points_before:
                changed = True
            if frame is not None and before_crop is not None:
                cur_crop = frame[y0:y1, x0:x1]
                if cur_crop.shape == before_crop.shape and cur_crop.size > 0:
                    diff = float(np.abs(cur_crop.astype(np.int16) - before_crop.astype(np.int16)).mean())
                    if diff >= self.CUSTOM_END_REFRESH_SHELF_DIFF:
                        changed = True
            if changed:
                points_conflict = pts is not None and prev_points is not None and pts != prev_points
                if frame is not None:
                    is_still = (
                        prev_frame is not None
                        and not points_conflict
                        and common._hif_list_still(prev_frame, frame, self.CUSTOM_END_DRINK_SHELF_VIEW)
                        and self._shop_balance_stable(prev_frame, frame, interval=True)
                    )
                    stable = stable + 1 if is_still else 1
                elif pts is not None and pts == prev_points:
                    stable += 1
                else:
                    stable = 1
                if stable >= 2 and (time.monotonic() - start) >= min_wait:
                    if (
                        isinstance(pts, int)
                        and not isinstance(pts, bool)
                        and pts == prev_points
                        and (points_before is None or pts < points_before)
                    ):
                        self._last_refresh_stable_state = (pts, image)
                    return True
            else:
                stable = 0
            prev_frame = frame
            prev_points = pts
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not common.wait_running(context, min(self.CUSTOM_END_REFRESH_POLL, remaining)):
                return False
        return not common._hif_stopping(context)

    @classmethod
    def _overlay_exited(cls, overlay_ref_frame, frame) -> bool:
        """确认当前 720p 帧已明显离开金光获得浮层，避免淡出早期或非图像桩误判。"""
        if overlay_ref_frame is None or frame is None:
            return False
        try:
            x0, y0, x1, y1 = cls.CUSTOM_END_POST_EXCHANGE_OVERLAY_VIEW
            ref_crop = overlay_ref_frame[y0:y1, x0:x1]
            cur_crop = frame[y0:y1, x0:x1]
            if ref_crop.size == 0 or ref_crop.shape != cur_crop.shape:
                return False
            diff = float(np.abs(cur_crop.astype(np.int16) - ref_crop.astype(np.int16)).mean())
            return diff >= cls.CUSTOM_END_POST_EXCHANGE_OVERLAY_EXIT_DIFF
        except (AttributeError, IndexError, TypeError, ValueError):
            return False

    def _wait_after_custom_end_exchange(self, context: Context) -> bool:
        """购买后动态检测弹窗稳态或商店直接恢复（带 3.0s/5.0s 上限超时保底），安全区有界补点防多被动卡超时。"""
        if common._hif_stopping(context):
            return False
        controller = getattr(getattr(context, "tasker", None), "controller", None)
        has_screencap = controller is not None and callable(getattr(controller, "post_screencap", None))
        if not has_screencap:
            if not common.wait_running(context, self.CUSTOM_END_POST_EXCHANGE_DELAY):
                return False
            logger.debug("HIF技能卡定制后购饮: 购买动画等待完成 → 点屏幕继续")
            self._click(context, self.CUSTOM_END_CONTINUE_POS, delay=self.CUSTOM_END_POST_EXCHANGE_CONTINUE_DELAY)
            return not common._hif_stopping(context)

        anim_start = time.monotonic()
        anim_deadline = anim_start + self.CUSTOM_END_POST_EXCHANGE_DELAY
        if not common.wait_running(context, self.CUSTOM_END_POST_EXCHANGE_MIN_WAIT):
            return False

        shop_stable = 0
        overlay_stable = 0
        prev_frame = None
        overlay_ref_frame = None
        while not common._hif_stopping(context) and time.monotonic() < anim_deadline:
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            frame = common.normalized_image(image)
            if self._shop_main_visible(context, image):
                if frame is None:
                    return True
                still = (
                    prev_frame is not None
                    and common._hif_list_still(prev_frame, frame, self.CUSTOM_END_DRINK_SHELF_VIEW)
                    and self._shop_balance_stable(prev_frame, frame, interval=True)
                )
                shop_stable = shop_stable + 1 if still else 1
                prev_frame = frame
                if shop_stable >= 2:
                    logger.debug("HIF技能卡定制后购饮: 已直接返回商店且P点稳定，无需补点继续")
                    return True
            else:
                shop_stable = 0
                if frame is not None:
                    overlay_ref_frame = frame
                    still = (
                        prev_frame is not None
                        and common._hif_list_still(prev_frame, frame, self.CUSTOM_END_POST_EXCHANGE_OVERLAY_VIEW)
                    )
                    overlay_stable = overlay_stable + 1 if still else 1
                    prev_frame = frame
                    if overlay_stable >= 2:
                        break
            remaining = anim_deadline - time.monotonic()
            if remaining <= 0:
                break
            if not common.wait_running(context, min(self.CUSTOM_END_POST_EXCHANGE_POLL, remaining)):
                return False

        if common._hif_stopping(context):
            return False
        logger.debug("HIF技能卡定制后购饮: 购买动画稳态达成 → 点屏幕继续")
        self._click(context, self.CUSTOM_END_CONTINUE_POS, delay=self.CUSTOM_END_POST_EXCHANGE_CONTINUE_DELAY)

        recover_start = time.monotonic()
        deadline = recover_start + self.CUSTOM_END_POST_EXCHANGE_TIMEOUT
        last_tap_at = recover_start
        retry_taps = 0
        overlay_exited_frames = 0
        recover_stable = 0
        prev_recover_frame = None
        while not common._hif_stopping(context) and time.monotonic() < deadline:
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            frame = common.normalized_image(image)
            if self._shop_main_visible(context, image):
                overlay_exited_frames = 0
                if frame is None:
                    return True
                still = (
                    prev_recover_frame is not None
                    and common._hif_list_still(prev_recover_frame, frame, self.CUSTOM_END_DRINK_SHELF_VIEW)
                    and self._shop_balance_stable(prev_recover_frame, frame, interval=True)
                )
                recover_stable = recover_stable + 1 if still else 1
                prev_recover_frame = frame
                if recover_stable >= 2:
                    return True
            else:
                recover_stable = 0
                prev_recover_frame = frame
                if self._overlay_exited(overlay_ref_frame, frame):
                    overlay_exited_frames += 1
                else:
                    overlay_exited_frames = 0
                overlay_exited = overlay_exited_frames >= self.CUSTOM_END_POST_EXCHANGE_OVERLAY_EXIT_FRAMES
                max_retries = self.CUSTOM_END_POST_EXCHANGE_MAX_RETRY_TAPS if overlay_exited else 1
                retry_interval = (
                    self.CUSTOM_END_POST_EXCHANGE_EXITED_RETRY_AFTER
                    if overlay_exited
                    else self.CUSTOM_END_POST_EXCHANGE_RETRY_TAP_AFTER
                )
                if retry_taps < max_retries and (time.monotonic() - last_tap_at) >= retry_interval:
                    retry_taps += 1
                    logger.debug(
                        f"HIF技能卡定制后购饮: 暂未返回商店，安全区补点继续 ({retry_taps}/{max_retries})"
                    )
                    self._click(context, self.CUSTOM_END_CONTINUE_POS, delay=self.CUSTOM_END_POST_EXCHANGE_CONTINUE_DELAY)
                    last_tap_at = time.monotonic()
                    continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not common.wait_running(context, min(self.CUSTOM_END_POST_EXCHANGE_POLL, remaining)):
                return False
        if not common._hif_stopping(context):
            logger.warning("HIF技能卡定制后购饮: 交易后未确认返回商店，停止后续购买")
        return False

    def _confirm_custom_end_exchange(self, context: Context, log_label: str = "HIF商店饮料") -> bool:
        """只在确认弹窗确实出现时点击；未出现时停止购买。"""
        deadline = time.time() + self.CUSTOM_END_CONFIRM_TIMEOUT
        while not common._hif_stopping(context) and time.time() < deadline:
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "roi": self.EXCHANGE_CONFIRM_ROI,
                            "expected": self.EXCHANGE_CONFIRM_EXPECTED,
                        }
                    },
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(f"{log_label}: 识别确认交换按钮异常：{e}")
                reco = None
            if reco and reco.hit and reco.filtered_results:
                box = common.coerce_box4(getattr(reco.filtered_results[0], "box", None), require_positive=True)
                if box is not None:
                    pos = (box[0] + box[2] // 2, box[1] + box[3] // 2)
                    if common._hif_stopping(context):
                        return False
                    logger.debug(f"{log_label}: 点击确认交换 @ {pos}")
                    self._click(context, pos, delay=1.0)
                    return True
            if not common.wait_running(context, self.CUSTOM_END_POST_EXCHANGE_POLL):
                return False
        logger.warning(f"{log_label}: 交换确认弹窗未出现，停止购买")
        return False

    @staticmethod
    def _v2_drinks_view(context: Context) -> tuple[str, Optional[dict]]:
        if context is None:
            return "", None
        try:
            profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        except Exception:  # pylint: disable=broad-except
            return "", None
        view = common._safe_profession_view(
            profession,
            legacy_path=common.HIF_DRINK_PROFILES_PATH,
            default_legacy_name="hif_drink_profiles.json",
        )
        drinks_view = view.get("drinks") if isinstance(view, dict) else None
        return profession or "", drinks_view if isinstance(drinks_view, dict) else None

    @classmethod
    def _drink_fallback_buy_enabled(cls, context: Context) -> bool:
        """读取 Schema v2 schedule.custom_shop.drink_fallback_buy（显式名单无可买项时兜底买饮）；默认关闭。"""
        shop_cfg = cls._v2_custom_shop(context)
        return bool(shop_cfg.get("drink_fallback_buy", False)) if isinstance(shop_cfg, dict) else False

    def _count_held_shop_drinks(self, context: Context, image) -> tuple[Counter[str], int]:
        """零点击读取非战斗页左下饮料栏 (y0=1178) 明确持有数与未知非空槽数；非图像或异常安全降级为空计数。"""
        from extensions.hif import drink_vision

        ocr_fn = None
        if context is not None and callable(getattr(context, "run_recognition", None)):
            ocr_fn = lambda tile, roi: ui_ops.read_ocr_results(
                context, tile, roi, expected="青汁", log_label="HIF商店饮料"
            )
        try:
            raw_counts, unknown_count = drink_vision.count_held_bar_drinks(
                image,
                slot_y=drink_vision.NONBATTLE_BAR_SLOT_Y,
                ocr_fn=ocr_fn,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF商店饮料: 识别左下饮料栏持有数异常，本次暂不统计上限：{exc}")
            return Counter(), 0
        normalized: Counter[str] = Counter()
        for name, count in (raw_counts or {}).items():
            key = common._hif_drink_name_key(name)
            if key and isinstance(count, int) and not isinstance(count, bool) and count > 0:
                normalized[key] += count
        return normalized, int(unknown_count or 0)

    @staticmethod
    def _effective_held_counts(observed: dict[str, int], bought_floor: dict[str, int]) -> dict[str, int]:
        """合并观测持有数与本次进店乐观已买下界，防止购入后下帧短暂读不清连买超限。"""
        keys = set(observed) | set(bought_floor)
        return {key: max(int(observed.get(key, 0)), int(bought_floor.get(key, 0))) for key in keys}

    @staticmethod
    def _all_drinks_at_cap(
        priority_names: list[str],
        held_counts: dict[str, int],
        drinks_view: Optional[dict],
        *,
        is_pre_battle2: bool,
    ) -> bool:
        """显式购饮名单非空且每项均已达生效持有上限（含 cap == 0）时返回 True。"""
        if not priority_names:
            return False
        for name in priority_names:
            cap = strategy_v2.resolve_drink_owned_limit(
                drinks_view, name, is_pre_battle2=is_pre_battle2
            )
            if cap is None:
                return False
            if held_counts.get(common._hif_drink_name_key(name), 0) < cap:
                return False
        return True

    def _invoke_select_shop_drink(
        self,
        context: Context,
        slots,
        priority_names: list[str],
        available_points: Optional[int],
        drink_reserve: int,
        *,
        held_counts: dict[str, int],
        drinks_view: Optional[dict],
        is_pre_battle2: bool,
        fallback_buy: bool,
        profession: str,
        disabled_names: Iterable[str],
        prescreen_image=None,
    ):
        """调用选饮方法；若已被单测打桩替换则保持旧位置签名向后兼容。"""
        selector = self._select_priority_shop_drink
        if getattr(selector, "__func__", None) is ProduceHIF__ProduceHIFConsultAuto._select_priority_shop_drink:
            return selector(
                context,
                slots,
                priority_names,
                available_points,
                drink_reserve,
                held_counts=held_counts,
                drinks_view=drinks_view,
                is_pre_battle2=is_pre_battle2,
                fallback_buy=fallback_buy,
                profession=profession,
                disabled_names=disabled_names,
                prescreen_image=prescreen_image,
            )
        if drink_reserve > 0:
            return selector(context, slots, priority_names, available_points, drink_reserve)
        return selector(context, slots, priority_names, available_points)

    def _read_refresh_cost(self, context: Context, image) -> Optional[int]:
        """读取中场商店リフレッシュ下方 P 点刷新费用；读不出或异常返回 None（安全回落既有行为）。"""
        if (
            context is None
            or image is None
            or common._hif_stopping(context)
            or not callable(getattr(context, "run_recognition", None))
        ):
            return None
        results = ui_ops.read_ocr_results(
            context,
            image,
            list(self.CUSTOM_END_REFRESH_COST_ROI),
            r"[0-9０-９]+",
            log_label="HIF技能卡定制后购饮刷新费用",
        )
        if not results:
            return None
        valid = []
        for res in results:
            score = getattr(res, "score", None)
            if score is not None:
                try:
                    score_val = float(score)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(score_val) or score_val < self.CUSTOM_END_REFRESH_COST_MIN_SCORE:
                    continue
            text = unicodedata.normalize("NFKC", getattr(res, "text", "") or "").strip()
            digits = re.findall(r"[0-9]+", text)
            if len(digits) != 1:
                continue
            valid.append((getattr(res, "box", None), digits[0]))
        if not valid:
            return None
        if len(valid) == 1:
            value = int(valid[0][1])
            return value if 1 <= value <= self.CUSTOM_END_REFRESH_COST_MAX else None
        boxed_valid = []
        for raw_box, tok in valid:
            parsed_box = common.coerce_box4(raw_box, require_positive=True)
            if parsed_box is None:
                return None
            boxed_valid.append((parsed_box, tok))
        boxed_valid.sort(key=lambda item: item[0][0])
        prev_box = boxed_valid[0][0]
        for box, _ in boxed_valid[1:]:
            gap = box[0] - (prev_box[0] + prev_box[2])
            cy_diff = abs((prev_box[1] + prev_box[3] / 2.0) - (box[1] + box[3] / 2.0))
            if not (-4 <= gap <= 8) or cy_diff > 6:
                return None
            prev_box = box
        value = int("".join(tok for _, tok in boxed_valid))
        return value if 1 <= value <= self.CUSTOM_END_REFRESH_COST_MAX else None

    @staticmethod
    def _drink_unbuyable_reason(
        name: str,
        *,
        priority_keys: set[str],
        held_by_key: dict[str, int],
        drinks_view: Optional[dict],
        is_pre_battle2: bool,
        fallback_buy: bool,
        profession: str,
        disabled_keys: set[str],
    ) -> Optional[tuple[str, str]]:
        """判定已知饮料名是否确定不可购买；可买返回 None，不可买返回 (kind, detail)。"""
        name_key = common._hif_drink_name_key(name)
        if not name_key:
            return None
        if name_key not in priority_keys:
            if not fallback_buy:
                return ("non_target", "非目标")
            if name_key in disabled_keys:
                return ("disabled", "已禁用")
            if drink_policy.score_drink(name, profession)[1] <= 0:
                return ("non_catalog", "不在饮料目录中")
        cap = strategy_v2.resolve_drink_owned_limit(
            drinks_view, name, is_pre_battle2=is_pre_battle2
        )
        if cap is not None:
            held = held_by_key.get(name_key, 0)
            if held >= cap:
                return ("at_cap", f"已持有 {held}/上限 {cap}")
        return None

    def _prescreen_shop_drink_slot(
        self,
        image,
        pos,
        *,
        priority_keys: set[str],
        held_by_key: dict[str, int],
        drinks_view: Optional[dict],
        is_pre_battle2: bool,
        fallback_buy: bool,
        profession: str,
        disabled_keys: set[str],
    ) -> Optional[tuple[str, str, str, float, float]]:
        """对 720p 中场货架 126×126 图标做 0 点击预筛；仅高置信确定不可买时返回 (name, kind, detail, score, margin)。"""
        if not _is_image_array(image):
            return None
        height, width = int(image.shape[0]), int(image.shape[1])
        if (width, height) != common.PRODUCE_FRAME_SIZE:
            return None
        half = self.SLOT_BOX_HALF
        x0, y0 = int(pos[0]) - half, int(pos[1]) - half
        x1, y1 = x0 + half * 2, y0 + half * 2
        if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
            return None
        crop = image[y0:y1, x0:x1]
        if crop.shape[:2] != (half * 2, half * 2):
            return None
        try:
            from extensions.hif import drink_vision
            matched_name, scores = drink_vision.match_square_drink_icon(crop)
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF商店饮料: 视觉预筛异常，回落点击OCR {exc!r}")
            return None
        if not isinstance(matched_name, str) or not matched_name or not scores or len(scores) < 2:
            return None
        if common._hif_drink_name_key(str(scores[0][1])) != common._hif_drink_name_key(matched_name):
            return None
        try:
            top_score = float(scores[0][0])
            second_score = float(scores[1][0])
        except (TypeError, ValueError, IndexError):
            return None
        margin = top_score - second_score
        if (
            not math.isfinite(top_score)
            or not math.isfinite(second_score)
            or top_score < self.SHOP_PRESCREEN_MIN_SCORE
            or margin < self.SHOP_PRESCREEN_MIN_MARGIN
        ):
            return None
        unbuyable = self._drink_unbuyable_reason(
            matched_name,
            priority_keys=priority_keys,
            held_by_key=held_by_key,
            drinks_view=drinks_view,
            is_pre_battle2=is_pre_battle2,
            fallback_buy=fallback_buy,
            profession=profession,
            disabled_keys=disabled_keys,
        )
        if unbuyable is None:
            return None
        # 高相似碰撞对或可买候选近分时禁止 0 点击跳过，回落点击详情 OCR 复核。
        partners: set[str] = set()
        for pair in getattr(drink_vision, "HIGH_COLLISION_PAIRS", ()):
            if matched_name in pair:
                partners.update(pair)
        partners.discard(matched_name)
        score_by_name: dict[str, float] = {}
        for raw_score, raw_name in scores:
            if not raw_name:
                continue
            try:
                val = float(raw_score)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val):
                score_by_name[str(raw_name)] = val
        for partner in partners:
            partner_score = score_by_name.get(partner)
            if partner_score is not None and (
                top_score - partner_score < self.SHOP_PRESCREEN_COLLISION_MARGIN
                or partner_score >= self.SHOP_PRESCREEN_COLLISION_SECOND_CEIL
            ):
                return None
            if (
                self._drink_unbuyable_reason(
                    partner,
                    priority_keys=priority_keys,
                    held_by_key=held_by_key,
                    drinks_view=drinks_view,
                    is_pre_battle2=is_pre_battle2,
                    fallback_buy=fallback_buy,
                    profession=profession,
                    disabled_keys=disabled_keys,
                )
                is None
            ):
                return None
        target_ceil = min(top_score - self.SHOP_PRESCREEN_TARGET_GAP, self.SHOP_PRESCREEN_TARGET_ABS_CEIL)
        for raw_score, cand_name in scores[1:]:
            try:
                cand_score = float(raw_score)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(cand_score) or cand_score < target_ceil:
                continue
            if (
                self._drink_unbuyable_reason(
                    str(cand_name),
                    priority_keys=priority_keys,
                    held_by_key=held_by_key,
                    drinks_view=drinks_view,
                    is_pre_battle2=is_pre_battle2,
                    fallback_buy=fallback_buy,
                    profession=profession,
                    disabled_keys=disabled_keys,
                )
                is None
            ):
                return None
        kind, detail = unbuyable
        return (matched_name, kind, detail, top_score, margin)

    def _unbuyable_sibling_skip_reason(
        self,
        slots,
        chosen_pos,
        slot_observations: dict,
        *,
        priority_names: list[str],
        held_counts: dict[str, int],
        drinks_view: Optional[dict],
        is_pre_battle2: bool,
        fallback_buy: bool,
        profession: str,
        disabled_names: Iterable[str],
    ) -> Optional[str]:
        """买完 1 格后若同排另一格已扫知且确定不可买（无可用兜底），返回跳过说明以省二次重扫。"""
        if len(slots) != 2 or chosen_pos not in slots or not isinstance(slot_observations, dict):
            return None
        sibling_pos = slots[1] if slots[0] == chosen_pos else slots[0]
        obs = slot_observations.get(sibling_pos)
        if not isinstance(obs, dict):
            return None
        sib_name = obs.get("name")
        if not isinstance(sib_name, str) or not sib_name:
            return None
        priority_keys = {common._hif_drink_name_key(n) for n in priority_names if n}
        disabled_keys = {common._hif_drink_name_key(n) for n in disabled_names if n}
        held_by_key = {
            common._hif_drink_name_key(k): int(v)
            for k, v in (held_counts or {}).items()
            if common._hif_drink_name_key(k) and isinstance(v, int) and not isinstance(v, bool) and v > 0
        }
        reason = self._drink_unbuyable_reason(
            sib_name,
            priority_keys=priority_keys,
            held_by_key=held_by_key,
            drinks_view=drinks_view,
            is_pre_battle2=is_pre_battle2,
            fallback_buy=fallback_buy,
            profession=profession,
            disabled_keys=disabled_keys,
        )
        if reason is None:
            return None
        _, detail = reason
        return f"同排另一格「{sib_name}」已确认{detail}"

    def buy_custom_end_drinks(self, context: Context) -> None:
        """技能卡定制后按名单比较右下两格，买不到时限次刷新。"""
        if common._hif_stopping(context) or not self._buy_custom_end_drinks_enabled(context):
            return
        priority_names = drinks._hif_drink_priority_names(context, purchase_only=True)
        fallback_buy = self._drink_fallback_buy_enabled(context)
        if not priority_names and not fallback_buy:
            logger.info("HIF技能卡定制后购饮: 当前职业未勾选任何可购买的商店饮料（且未开启兜底购饮），跳过购买")
            return
        profession, drinks_view = self._v2_drinks_view(context)
        disabled_names = (
            drinks._v2_effective_disabled_drink_names(drinks_view)
            if (fallback_buy and isinstance(drinks_view, dict))
            else ()
        )
        drink_reserve = self._drink_reserve_points(context)
        bought_floor: dict[str, int] = {}
        refresh_count = 0
        last_refresh_points: Optional[int] = None
        stale_refresh_count = 0
        skip_next_scan_reason: Optional[str] = None
        cached_refresh_state: Optional[tuple[int, object]] = None
        while not common._hif_stopping(context):
            self._last_selection_price_unknown = False
            self._last_points_image = None
            reused_points: Optional[int] = None
            if cached_refresh_state is not None:
                reused_points, image = cached_refresh_state
                cached_refresh_state = None
                self._last_points_image = image
            else:
                image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return
            if ProduceHIF__ProduceHIFDrinkAuto._bar_full(image):
                logger.info("HIF技能卡定制后购饮: 饮料栏已满，停止购饮")
                return
            observed_counts, _ = self._count_held_shop_drinks(context, image)
            held_counts = self._effective_held_counts(observed_counts, bought_floor)
            if not fallback_buy and self._all_drinks_at_cap(
                priority_names, held_counts, drinks_view, is_pre_battle2=True
            ):
                logger.info("HIF技能卡定制后购饮: 名单饮料均已达当前持有上限，停止购买和刷新")
                return
            if reused_points is not None:
                points_before = reused_points
            else:
                points_before = self._wait_shop_points(context, image, interval=True)
            if points_before is None:
                if not common._hif_stopping(context):
                    logger.warning("HIF技能卡定制后购饮: 重读后仍无法确认稳定 P 点，停止购买和刷新")
                return
            if last_refresh_points is not None:
                prev_refresh_points = last_refresh_points
                last_refresh_points = None
                if points_before < prev_refresh_points:
                    stale_refresh_count = 0
                else:
                    stale_refresh_count += 1
                    if stale_refresh_count >= self.CUSTOM_END_MAX_STALE_REFRESHES:
                        logger.warning(
                            f"HIF技能卡定制后购饮: 连续{stale_refresh_count}次刷新后P点未下降"
                            f"（刷新前={prev_refresh_points}P，当前={points_before}P），停止刷新"
                        )
                        return
                    logger.debug(
                        f"HIF技能卡定制后购饮: 刷新后P点未下降"
                        f"（刷新前={prev_refresh_points}P，当前={points_before}P，"
                        f"连续{stale_refresh_count}/{self.CUSTOM_END_MAX_STALE_REFRESHES}次）"
                    )
            shelf_image = self._last_points_image if self._last_points_image is not None else image
            if drink_reserve > 0 and points_before <= drink_reserve:
                logger.info(
                    f"HIF技能卡定制后购饮: 当前P点={points_before}P ≤ 买饮保留下限={drink_reserve}P，跳过买饮"
                )
                return
            if points_before < self.CUSTOM_END_MIN_POINTS:
                logger.info(
                    f"HIF技能卡定制后购饮: P点不足（当前 {points_before}，低于 {self.CUSTOM_END_MIN_POINTS}），停止购饮"
                )
                return
            self._last_chosen_pos = None
            self._last_slot_observations = {}
            if skip_next_scan_reason:
                _log_debug(f"HIF技能卡定制后购饮: {skip_next_scan_reason}，免重扫当前货架直接进入刷新判定")
                skip_next_scan_reason = None
                chosen = None
            else:
                chosen = self._invoke_select_shop_drink(
                    context,
                    self.CUSTOM_END_DRINK_SLOTS,
                    priority_names,
                    points_before,
                    drink_reserve,
                    held_counts=held_counts,
                    drinks_view=drinks_view,
                    is_pre_battle2=True,
                    fallback_buy=fallback_buy,
                    profession=profession,
                    disabled_names=disabled_names,
                    prescreen_image=shelf_image,
                )
            if common._hif_stopping(context):
                return
            if chosen is False:
                logger.warning("HIF技能卡定制后购饮: 候选饮料选中确认失败，停止继续购买与刷新")
                return
            if chosen:
                chosen_pos = getattr(self, "_last_chosen_pos", None)
                slot_obs = dict(getattr(self, "_last_slot_observations", None) or {})
                logger.debug(f"HIF技能卡定制后购饮: 选择「{chosen}」，准备交换")
                image = common._hif_nonbattle_screencap(context)
                self._click_ocr_or_fallback(
                    context, image, self.EXCHANGE_ROI, self.EXCHANGE_EXPECTED,
                    self.EXCHANGE_FALLBACK_POS, "交换する", log_label="HIF商店饮料",
                )
                if not self._confirm_custom_end_exchange(context):
                    return
                stale_refresh_count = 0
                last_refresh_points = None
                chosen_key = common._hif_drink_name_key(chosen)
                if chosen_key:
                    bought_floor[chosen_key] = held_counts.get(chosen_key, 0) + 1
                post_buy_held = self._effective_held_counts(held_counts, bought_floor)
                skip_next_scan_reason = self._unbuyable_sibling_skip_reason(
                    self.CUSTOM_END_DRINK_SLOTS,
                    chosen_pos,
                    slot_obs,
                    priority_names=priority_names,
                    held_counts=post_buy_held,
                    drinks_view=drinks_view,
                    is_pre_battle2=True,
                    fallback_buy=fallback_buy,
                    profession=profession,
                    disabled_names=disabled_names,
                )
                if not self._wait_after_custom_end_exchange(context):
                    return
                continue
            if drink_reserve > 0 and getattr(self, "_last_selection_price_unknown", False):
                logger.warning(
                    f"HIF技能卡定制后购饮: 已设买饮保留下限={drink_reserve}P 且名单饮料价格未知，保守停止购买和刷新"
                )
                return
            if not fallback_buy and self._all_drinks_at_cap(
                priority_names, held_counts, drinks_view, is_pre_battle2=True
            ):
                logger.info("HIF技能卡定制后购饮: 名单饮料均已达当前持有上限，停止刷新")
                return
            min_drink_points = self._min_target_drink_points(
                priority_names,
                held_counts,
                drinks_view,
                is_pre_battle2=True,
                fallback_buy=fallback_buy,
            )
            effective_min_points = min_drink_points + drink_reserve
            if drink_reserve > 0 and points_before - drink_reserve < min_drink_points:
                logger.info(
                    f"HIF技能卡定制后购饮: 当前 P 点 {points_before}P，扣除买饮保留下限 {drink_reserve}P 后"
                    f"可用 {points_before - drink_reserve}P，低于剩余目标最低饮价 {min_drink_points}P，停止刷新"
                )
                return
            if points_before < effective_min_points:
                logger.info(
                    f"HIF技能卡定制后购饮: 当前P点={points_before}P < 最低购饮需求={effective_min_points}P"
                    f"（剩余目标最低饮价{min_drink_points}P），停止刷新"
                )
                return
            if refresh_count >= self.CUSTOM_END_MAX_REFRESHES:
                logger.warning(
                    f"HIF技能卡定制后购饮: 已达到刷新上限 {self.CUSTOM_END_MAX_REFRESHES} 次，停止刷新"
                )
                return
            refresh_cost = self._read_refresh_cost(context, shelf_image)
            if common._hif_stopping(context):
                return
            if refresh_cost is not None and points_before - refresh_cost < effective_min_points:
                remaining_after_refresh = points_before - refresh_cost
                if drink_reserve > 0:
                    reserve_detail = f"（最低饮价{min_drink_points}P + 保留{drink_reserve}P）"
                elif min_drink_points > self.CUSTOM_END_MIN_POINTS:
                    reserve_detail = f"（剩余目标最低饮价{min_drink_points}P）"
                else:
                    reserve_detail = ""
                logger.info(
                    f"HIF技能卡定制后购饮: 当前P点={points_before}P - 刷新费={refresh_cost}P = "
                    f"{remaining_after_refresh}P < 最低购饮需求={effective_min_points}P{reserve_detail}，停止刷新"
                )
                return
            logger.debug("HIF技能卡定制后购饮: 右下两格无可购买的名单饮料 → 刷新")
            self._click(context, self.CUSTOM_END_REFRESH_POS, delay=self.CUSTOM_END_REFRESH_CLICK_DELAY)
            self._last_refresh_stable_state = None
            refresh_ok = self._wait_after_custom_end_refresh(context, shelf_image, points_before)
            cached_refresh_state = (
                getattr(self, "_last_refresh_stable_state", None)
                if refresh_ok and not common._hif_stopping(context)
                else None
            )
            self._last_refresh_stable_state = None
            last_refresh_points = points_before
            refresh_count += 1

    @staticmethod
    def _delete_card_enabled(context: Context) -> bool:
        """读取「删卡」模式开关。"""
        return ProduceHIF__ProduceHIFCardSwapAuto._delete_card_enabled(context)

    def _delete_remembered_card(self, context: Context) -> bool:
        """进入削除页并删除 b；仅在确认回到相谈后返回 True。"""
        if ProduceHIF__ProduceHIFCardSwapAuto._delete_card_delete_attempted:
            _log_debug("HIF相谈删卡: 本局已尝试过删除，跳过重复入口")
            return True
        target = ProduceHIF__ProduceHIFCardSwapAuto._delete_card_b
        if not target:
            logger.warning("HIF相谈删卡: 未记录第二次换入的卡牌，跳过删卡")
            # b 缺失时没有进入删卡页，当前仍安全停留在相谈；不要让 action
            # 返回失败而被调度器反复重试、重复点击商店。
            return True
        # 在进入删除页前锁定本局尝试。若确认后的页面状态不明确，也不再次
        # 删除同名卡，避免页面残留识别导致不可逆的重复操作。
        ProduceHIF__ProduceHIFCardSwapAuto._delete_card_delete_attempted = True
        image = common._hif_nonbattle_screencap(context)
        logger.info(f"HIF相谈删卡: 进入删卡页，目标卡「{target}」")
        self._click_ocr_or_fallback(
            context, image, self.DELETE_ENTRY_ROI, self.DELETE_ENTRY_EXPECTED,
            self.DELETE_ENTRY_FALLBACK_POS, "削除入口",
        )
        delete_action = ProduceHIF__ProduceHIFCardDeleteAuto()
        delete_action.delete_remembered_card(context, target)
        if not delete_action.wait_for_consult(context):
            if not common._hif_observe_result(context, lambda frame: delete_action._detect_state(context, frame) == 'consult'):
                logger.warning("HIF相谈删卡: 未确认返回相谈，不重复删除或购买")
                return False
            logger.warning("HIF相谈删卡: 异常恢复后已回到相谈，不再重试删卡")
        return True

    @staticmethod
    def _shop_slot_selected(image, pos) -> bool:
        """用卡格两侧窄橙边框确认详情属于刚点击的饮料（720p 归一、零邻格重叠、拒判纯黄与平帧、抗 0.80x 轻暗）。"""
        try:
            from extensions.hif import ui_vision
            frame = ui_vision.normalize_720p(image)
            if frame is None or ui_vision.is_flat_transition_frame(frame):
                return False
            x, y = int(pos[0]), int(pos[1])
            y0, y1 = y - 50, y + 95
            if y0 < 0 or y1 > ui_vision.FRAME_HEIGHT or x - 73 < 0 or x + 73 > ui_vision.FRAME_WIDTH:
                return False
            for x0, x1 in ((x - 73, x - 63), (x + 63, x + 73)):
                border = frame[y0:y1, x0:x1, :3].astype(np.int32)
                b, g, r = border[:, :, 0], border[:, :, 1], border[:, :, 2]
                orange = (
                    (r >= 190)
                    & (g >= 70)
                    & (g <= 195)
                    & (b <= 115)
                    & ((r - g) >= 45)
                    & ((r - b) >= 85)
                    & ((g - b) >= 20)
                )
                if int(orange.sum()) < 75 or float(orange.any(axis=1).mean()) < 0.25:
                    return False
            return True
        except (AttributeError, IndexError, TypeError, ValueError):
            return False

    def _read_shop_drink(self, context: Context, pos, index: int):
        """跳过已兑换格；选中后只读名称，未选中时不沿用旧详情。"""
        for attempt in range(1, self.DRINK_DETAIL_MAX_ATTEMPTS + 1):
            if common._hif_stopping(context):
                return "", None
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return "", None
            if self._shop_slot_redeemed(context, image, pos):
                logger.debug(f"HIF商店饮料: 第{index + 1}格已兑换，跳过")
                return "", None
            self._click(context, pos, delay=self.DRINK_DETAIL_WAIT)
            if common._hif_stopping(context):
                return "", None
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return "", None
            if not self._shop_slot_selected(image, pos):
                if self._shop_slot_redeemed(context, image, pos):
                    logger.debug(f"HIF商店饮料: 第{index + 1}格已兑换，停止重试")
                    return "", None
                logger.debug(f"HIF商店饮料: 第{index + 1}格未见选中边框（第{attempt}/{self.DRINK_DETAIL_MAX_ATTEMPTS}次）")
                continue
            name = self._read_ocr(context, image, self.NAME_ROI, self.OCR_ALL)
            retry = f"（第{attempt}/{self.DRINK_DETAIL_MAX_ATTEMPTS}次）" if attempt > 1 else ""
            logger.debug(f"HIF商店饮料: 第{index + 1}格 名称=[{name}]{retry}")
            if name:
                return name, image
        return "", None

    def _read_slot_price(self, context: Context, image, pos) -> Optional[int]:
        """读取单个饮料货位下方的 P 点价格；先判 SALE 徽标并右切现价避开 P 标与划线原价，不可读返回 None。"""
        if context is None or image is None or not callable(getattr(context, "run_recognition", None)):
            return None
        slot_x = int(pos[0]) - self.SLOT_BOX_HALF
        slot_y = int(pos[1]) - self.SLOT_BOX_HALF
        # 先检 SALE 徽标：折扣仅读右侧现价 [x+68, y+132, 60, 35]，非折扣读 [x+24, y+132, 104, 35]，避开 P 标与划线原价粘连。
        sale_roi = [max(0, slot_x + 24), max(0, slot_y + 112), 104, 23]
        badge_results = ui_ops.read_ocr_results(context, image, sale_roi, self.SALE_BADGE_EXPECTED, log_label="HIF商店折扣")
        is_sale = any(
            re.search(r"SALE", unicodedata.normalize("NFKC", getattr(res, "text", "") or ""), re.I)
            and (getattr(res, "score", None) is None or float(res.score) >= 0.8)
            for res in badge_results
        )
        price_roi = [
            max(0, slot_x + (68 if is_sale else 24)),
            max(0, slot_y + 132),
            60 if is_sale else 104,
            35,
        ]
        results = ui_ops.read_ocr_results(context, image, price_roi, r"[0-9０-９]+", log_label="HIF商店饮料价格")
        if not results:
            return None
        parsed = []
        for res in results:
            text = unicodedata.normalize("NFKC", getattr(res, "text", "") or "")
            digits = re.findall(r"[0-9]+", text)
            if not digits:
                continue
            value = int(digits[-1])
            if 1 <= value <= 999:
                parsed_box = common.coerce_box4(getattr(res, "box", None), require_positive=True)
                x = parsed_box[0] + parsed_box[2] / 2.0 if parsed_box is not None else 0.0
                parsed.append((x, value))
        if not parsed:
            return None
        # 若未检出 SALE 仍同时读到原价+现价，原价在左、折后现价在右，取最右侧数值。
        parsed.sort(key=lambda item: item[0])
        return parsed[-1][1]

    def _shop_slot_redeemed(self, context: Context, image, pos) -> bool:
        """只读当前格的兑换/售罄标记；空白名称或未选中边框不代表已兑换。"""
        shape = getattr(image, "shape", ())
        if len(shape) != 3 or shape[0] < 1000 or shape[1] < 700:
            return False
        # 格框 [x+6, y+48, 114, 62]（相对中心 [-57, -15]），覆盖交換済且避开下方价格
        roi = [pos[0] - 57, pos[1] - 15, 114, 62]
        return bool(self._read_ocr(context, image, roi, self.REDEEMED_EXPECTED))

    def _select_priority_shop_drink(
        self,
        context: Context,
        slots,
        priority_names: list[str],
        available_points: Optional[int] = None,
        drink_reserve: int = 0,
        *,
        held_counts: Optional[dict[str, int]] = None,
        drinks_view: Optional[dict] = None,
        is_pre_battle2: bool = False,
        fallback_buy: bool = False,
        profession: str = "",
        disabled_names: Optional[Iterable[str]] = None,
        prescreen_image=None,
    ):
        """读完本页饮料格并择优；遵守持有上限、余额/保留下限与可选兜底购饮；None=无可选，False=复选未确认。"""
        priority = {common._hif_drink_name_key(name): rank for rank, name in enumerate(priority_names)}
        priority_keys = set(priority)
        candidates = []
        fallback_candidates = []
        blocked = False
        self._last_selection_price_unknown = False
        self._last_chosen_pos = None
        self._last_slot_observations = {}
        last_selected: Optional[tuple[object, str]] = None
        reserve = drink_reserve if isinstance(drink_reserve, int) and not isinstance(drink_reserve, bool) and drink_reserve > 0 else 0
        if drinks_view is None and context is not None:
            loaded_prof, drinks_view = self._v2_drinks_view(context)
            if not profession:
                profession = loaded_prof
        held_by_key: dict[str, int] = {}
        if isinstance(held_counts, dict):
            for raw_name, raw_count in held_counts.items():
                key = common._hif_drink_name_key(raw_name)
                if key and isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0:
                    held_by_key[key] = max(held_by_key.get(key, 0), raw_count)
        if disabled_names is not None:
            disabled_list = [str(name) for name in disabled_names if name]
        elif fallback_buy and isinstance(drinks_view, dict):
            drinks_obj = drinks_view["drinks"] if isinstance(drinks_view.get("drinks"), dict) else drinks_view
            disabled_list = drinks._v2_effective_disabled_drink_names(drinks_obj)
        else:
            disabled_list = []
        disabled_keys = {common._hif_drink_name_key(name) for name in disabled_list if name}

        for index, pos in enumerate(slots):
            if common._hif_stopping(context):
                return None
            if prescreen_image is not None:
                prescreened = self._prescreen_shop_drink_slot(
                    prescreen_image,
                    pos,
                    priority_keys=priority_keys,
                    held_by_key=held_by_key,
                    drinks_view=drinks_view,
                    is_pre_battle2=is_pre_battle2,
                    fallback_buy=fallback_buy,
                    profession=profession,
                    disabled_keys=disabled_keys,
                )
                if prescreened is not None:
                    matched_name, kind, detail, top_score, margin = prescreened
                    self._last_slot_observations[pos] = {"name": matched_name, "source": "prescreen"}
                    if kind == "at_cap":
                        _log_debug(
                            f"HIF商店饮料: 第{index + 1}格视觉预筛跳过饮料 {matched_name}: {detail} "
                            f"({top_score:.2f}/{margin:.2f}，0点击)"
                        )
                    else:
                        _log_debug(
                            f"HIF商店饮料: 第{index + 1}格视觉预筛「{matched_name}」"
                            f"({top_score:.2f}/{margin:.2f})，{detail}0点击跳过"
                        )
                    continue
            name, image = self._read_shop_drink(context, pos, index)
            if common._hif_stopping(context):
                return None
            if not name or image is None:
                last_selected = None
                continue
            last_selected = (pos, name)
            self._last_slot_observations[pos] = {"name": name, "source": "ocr"}
            name_key = common._hif_drink_name_key(name)
            rank = priority.get(name_key)
            if rank is None:
                if not fallback_buy:
                    continue
                if name_key in disabled_keys:
                    logger.debug(f"HIF商店饮料: 第{index + 1}格「{name}」已禁用，跳过备选")
                    continue
                if drink_policy.score_drink(name, profession)[1] <= 0:
                    logger.debug(f"HIF商店饮料: 第{index + 1}格「{name}」不在饮料目录中，跳过备选")
                    continue
            cap = strategy_v2.resolve_drink_owned_limit(
                drinks_view, name, is_pre_battle2=is_pre_battle2
            )
            if cap is not None:
                held = held_by_key.get(name_key, 0)
                if held >= cap:
                    logger.info(f"HIF商店饮料: 第{index + 1}格「{name}」已达持有上限（{held}/{cap}），跳过")
                    continue
            if reserve > 0:
                if available_points is None:
                    logger.warning(
                        f"HIF商店饮料: 第{index + 1}格「{name}」设置了买饮保留下限={reserve}P，但当前P点未知，保守跳过"
                    )
                    continue
                price = self._read_slot_price(context, image, pos)
                if price is None:
                    self._last_selection_price_unknown = True
                    logger.warning(
                        f"HIF商店饮料: 第{index + 1}格「{name}」设置了买饮保留下限={reserve}P，但价格未知，保守跳过"
                    )
                    continue
                if price > available_points:
                    logger.info(
                        f"HIF商店饮料: 第{index + 1}格「{name}」价格={price}P > 当前P点={available_points}P，余额不足跳过"
                    )
                    continue
                remaining_after = available_points - price
                if remaining_after < reserve:
                    logger.info(
                        f"HIF商店饮料: 第{index + 1}格「{name}」价格={price}P，"
                        f"买后剩余P点={remaining_after}P < 买饮保留下限={reserve}P，跳过"
                    )
                    continue
            elif available_points is not None:
                price = self._read_slot_price(context, image, pos)
                if price is not None and price > available_points:
                    logger.info(
                        f"HIF商店饮料: 第{index + 1}格「{name}」价格={price}P > 当前P点={available_points}P，余额不足跳过"
                    )
                    continue
            if rank is not None:
                candidates.append((rank, index, pos, name))
            else:
                fallback_candidates.append((index, pos, name))

        def _is_already_selected(slot_pos, drink_name: str) -> bool:
            return (
                last_selected is not None
                and last_selected[0] == slot_pos
                and common._hif_drink_name_key(last_selected[1]) == common._hif_drink_name_key(drink_name)
            )

        for rank, index, pos, name in sorted(candidates):
            if common._hif_stopping(context):
                return None
            if _is_already_selected(pos, name):
                self._last_chosen_pos = pos
                logger.info(f"HIF商店饮料: 准备购买「{name}」（第{index + 1}格，名单第{rank + 1}位）")
                return name
            selected_name, image = self._read_shop_drink(context, pos, index)
            if common._hif_stopping(context):
                return None
            last_selected = (pos, selected_name) if (selected_name and image is not None) else None
            if image is not None and common._hif_drink_name_key(selected_name) == common._hif_drink_name_key(name):
                self._last_chosen_pos = pos
                logger.info(f"HIF商店饮料: 准备购买「{name}」（第{index + 1}格，名单第{rank + 1}位）")
                return name
            logger.warning(f"HIF商店饮料: 第{index + 1}格「{name}」未能选中，改试下一项")
            blocked = True
        if not candidates and fallback_buy and fallback_candidates:
            remaining_fb = list(fallback_candidates)
            while remaining_fb:
                if common._hif_stopping(context):
                    return None
                pick = drink_policy.choose_fallback_drink(
                    [item[2] for item in remaining_fb],
                    profession,
                    disabled_names=disabled_list,
                )
                if pick is None:
                    break
                index, pos, name = remaining_fb.pop(pick)
                if _is_already_selected(pos, name):
                    self._last_chosen_pos = pos
                    logger.info(f"HIF商店饮料: 名单无可买饮料，按兜底购饮（流派评分）准备购买第{index + 1}格「{name}」")
                    return name
                selected_name, image = self._read_shop_drink(context, pos, index)
                if common._hif_stopping(context):
                    return None
                last_selected = (pos, selected_name) if (selected_name and image is not None) else None
                if image is not None and common._hif_drink_name_key(selected_name) == common._hif_drink_name_key(name):
                    self._last_chosen_pos = pos
                    logger.info(f"HIF商店饮料: 名单无可买饮料，按兜底购饮（流派评分）准备购买第{index + 1}格「{name}」")
                    return name
                logger.warning(f"HIF商店饮料: 备选第{index + 1}格「{name}」未能选中，改试下一项")
                blocked = True
        return False if blocked else None

    @classmethod
    def _comment_bubble_present(cls, image) -> bool:
        """检测商店底部大面积纯白偶像评论气泡（遮挡右下 ✕終了）；拒绝全屏白闪/平帧并要求气泡内有深色文字笔画。"""
        if not _is_image_array(image):
            return False
        from extensions.hif import ui_vision
        frame = ui_vision.normalize_720p(image)
        if frame is None or ui_vision.is_flat_transition_frame(frame):
            return False
        # 气泡上方主画面大面积纯白说明处于白闪/全屏过曝过渡，非商店内底栏评论气泡。
        upper = frame[180:940:4, 40:680:4, :3]
        if upper.size > 0 and float((upper.min(axis=2) > 235).mean()) > 0.85:
            return False
        x, y, width, height = cls.COMMENT_BUBBLE_BOX
        crop = frame[y : y + height, x : x + width, :3]
        if getattr(crop, "size", 0) == 0:
            return False
        if float((crop.min(axis=2) > 238).mean()) < 0.50:
            return False
        inner = crop[10:-10, 20:-20, :3].astype(np.int32)
        if inner.size == 0:
            return False
        luma = (inner[:, :, 0] * 114 + inner[:, :, 1] * 587 + inner[:, :, 2] * 299) // 1000
        dark_ink = float((luma <= 165).mean())
        if dark_ink < 0.003 or dark_ink > 0.35:
            return False
        gx = np.abs(luma[:, 1:] - luma[:, :-1]) >= 35
        gy = np.abs(luma[1:, :] - luma[:-1, :]) >= 35
        return float((gx[:-1, :] | gy[:, :-1]).mean()) >= 0.003

    def _comment_bubble_header_visible(self, context: Context, image, *, interval: bool = False) -> bool:
        """气泡只遮挡底栏；通过未遮挡的顶部商店标题确认仍在商店页，避免误点其他白色面板。"""
        if interval:
            try:
                flag = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
                if flag and getattr(flag, "hit", False):
                    return True
            except Exception:  # pylint: disable=broad-except
                pass
            return bool(self._read_ocr(context, image, self.SHOP_TITLE_ROI, self.CUSTOM_END_SHOP_TITLE_EXPECTED))
        return bool(self._read_ocr(context, image, self.SHOP_TITLE_ROI, self.SHOP_TITLE_EXPECTED))

    def _dismiss_comment_bubble(self, context: Context, *, image=None, interval: bool = False) -> bool:
        """点掉商店底部纯白偶像评论气泡，避免遮挡右下 ✕終了；最多尝试 3 次。"""
        for attempt in range(3):
            if common._hif_stopping(context):
                return False
            cur_image = image if (attempt == 0 and image is not None) else common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            if not self._comment_bubble_present(cur_image):
                return True
            if not self._comment_bubble_header_visible(context, cur_image, interval=interval):
                return False
            if attempt == 0:
                _log_debug("HIF商店: 检测到偶像评论气泡遮挡退出按钮，点击关闭")
            else:
                logger.debug(f"HIF商店: 评论气泡关闭重试 ({attempt + 1}/3)")
            tap_pos = common.scale_point(
                self.COMMENT_BUBBLE_TAP_POINT[0],
                self.COMMENT_BUBBLE_TAP_POINT[1],
                (cur_image.shape[1], cur_image.shape[0]),
            )
            self._click(context, tap_pos, delay=0.6)
        if common._hif_stopping(context):
            return False
        cur_image = common._hif_nonbattle_screencap(context)
        if common._hif_stopping(context):
            return False
        if self._comment_bubble_present(cur_image):
            logger.warning("HIF商店: 评论气泡连续点击3次仍未关闭，暂不点击「終了」")
            return False
        return True

    def _finish_consult(self, context: Context) -> None:
        if common._hif_stopping(context):
            return
        image = common._hif_nonbattle_screencap(context)
        if common._hif_stopping(context):
            return
        if self._comment_bubble_present(image):
            if not self._dismiss_comment_bubble(context, image=image, interval=False):
                return
            if common._hif_stopping(context):
                return
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return
        # 先打开门控再点击，覆盖点击到实际退场之间仍可见商店标题的动画帧；随后做有界离页确认，防动画锁输入导致二次进店。
        start = time.monotonic()
        deadline = start + self.FINISH_CONFIRM_TIMEOUT
        self.__class__._shop_finished_until = time.time() + self.SHOP_FINISHED_GUARD_SECONDS
        self._click_ocr_or_fallback(
            context, image, self.END_ROI, self.END_EXPECTED,
            self.END_FALLBACK_POS, "终了",
        )
        retried = False
        prev_frame = None
        max_polls = max(1, int(self.FINISH_CONFIRM_TIMEOUT / self.FINISH_CONFIRM_POLL) + 2)
        for _ in range(max_polls):
            if common._hif_stopping(context):
                return
            check_image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return
            if not self._shop_visible(context, check_image):
                return
            curr_frame = common.normalized_image(check_image)
            if curr_frame is None:
                balance_ok = True
            elif prev_frame is None:
                balance_ok = False
            else:
                balance_ok = self._shop_balance_stable(prev_frame, curr_frame, interval=False)
            prev_frame = curr_frame
            elapsed = time.monotonic() - start
            if not retried and elapsed >= self.FINISH_RETRY_DELAY and balance_ok:
                if self._comment_bubble_present(check_image):
                    if not self._dismiss_comment_bubble(context, image=check_image, interval=False):
                        return
                    check_image = common._hif_nonbattle_screencap(context)
                    if common._hif_stopping(context) or not self._shop_visible(context, check_image):
                        return
                retried = True
                prev_frame = None
                self.__class__._shop_finished_until = max(
                    self.__class__._shop_finished_until,
                    time.time() + self.SHOP_FINISHED_GUARD_SECONDS,
                )
                _log_debug("HIF相谈: 点击終了后仍在商店且余额止滚，补点一次終了")
                self._click_ocr_or_fallback(
                    context, check_image, self.END_ROI, self.END_EXPECTED,
                    self.END_FALLBACK_POS, "终了",
                )
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not common.wait_running(context, min(self.FINISH_CONFIRM_POLL, remaining)):
                return

    def _shop_visible(self, context: Context, image) -> bool:
        """左上标题和中央兑换说明必须同时出现，前置事件不算商店。"""
        return bool(self._read_ocr(context, image, self.SHOP_TITLE_ROI, self.SHOP_TITLE_EXPECTED)
                    and self._read_ocr(context, image, self.SHOP_DETAIL_ROI, self.SHOP_DETAIL_EXPECTED))

    def _end_visible(self, context: Context, image) -> bool:
        return bool(self._read_ocr(context, image, self.END_ROI, self.END_EXPECTED))

    @classmethod
    def _shop_shelf_rendered(cls, image, interval: bool = False, *, require_lower: bool = False) -> bool:
        """检测价格条是否已展开（720p 归一且拒绝平帧；购饮场景 require_lower=True 必检下排饮料条）。"""
        frame = common.normalized_image(image)
        if frame is None:
            return False
        try:
            from extensions.hif import ui_vision
            if ui_vision.is_flat_transition_frame(frame):
                return False
            ly0, ly1, lx0, lx1 = cls.INTERVAL_LOWER_PRICE_STRIP if interval else cls.SHOP_LOWER_PRICE_STRIP
            lower = frame[ly0:ly1, lx0:lx1]
            lower_ready = (
                lower.size > 0
                and float((lower.min(axis=2) > cls.SHOP_LOWER_BRIGHT_THRESHOLD).mean()) > cls.SHOP_LOWER_BRIGHT_RATIO
            )
            if require_lower:
                return bool(lower_ready)
            uy0, uy1, ux0, ux1 = cls.SHOP_UPPER_PRICE_STRIP
            upper = frame[uy0:uy1, ux0:ux1]
            upper_ready = (
                upper.size > 0
                and float((upper.min(axis=2) > cls.SHOP_UPPER_BRIGHT_THRESHOLD).mean()) > cls.SHOP_UPPER_BRIGHT_RATIO
            )
            return bool(upper_ready or lower_ready)
        except (AttributeError, IndexError, TypeError, ValueError):
            return False

    @classmethod
    def _shop_balance_stable(cls, prev_frame, curr_frame, *, interval: Optional[bool] = None) -> bool:
        """核验顶部 P 点区停止滚动（覆盖中场 y=80..140 与相谈 y=100..154，像素变化率 <0.015）。"""
        if prev_frame is None or curr_frame is None:
            return False
        try:
            if interval is True:
                y0, y1, x0, x1 = cls.INTERVAL_BALANCE_STRIP
            elif interval is False:
                y0, y1, x0, x1 = cls.CONSULT_BALANCE_STRIP
            else:
                y0, y1, x0, x1 = cls.SHOP_BALANCE_STRIP
            prev_bal = prev_frame[y0:y1, x0:x1]
            curr_bal = curr_frame[y0:y1, x0:x1]
            if prev_bal.size == 0 or prev_bal.shape != curr_bal.shape:
                return False
            diff_ratio = float(
                (abs(curr_bal.astype(int) - prev_bal.astype(int)) > cls.SHOP_BALANCE_PIXEL_DIFF).mean()
            )
            return diff_ratio < cls.SHOP_BALANCE_CHANGE_RATIO
        except (AttributeError, IndexError, TypeError, ValueError):
            return False

    def _wait_after_consult_exchange(self, context: Context) -> bool:
        """相谈连购后的只读稳态等待（严禁盲点 (360, 640)）：确认商店标题、货架与 P 点余额稳定恢复后再买下一瓶。"""
        deadline = time.monotonic() + self.CONSULT_POST_EXCHANGE_TIMEOUT
        stable = 0
        previous_image = None
        while not common._hif_stopping(context) and time.monotonic() < deadline:
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            visible = self._shop_visible(context, image)
            frame = common.normalized_image(image)
            if visible and frame is not None:
                still = (
                    previous_image is not None
                    and common._hif_list_still(previous_image, frame, self.SHOP_SHELF_VIEW)
                    and self._shop_balance_stable(previous_image, frame, interval=False)
                )
                stable = stable + 1 if still else 1
                previous_image = frame
            elif visible:
                stable += 1
            else:
                stable = 0
                previous_image = None
            if stable >= 2:
                return True
            if not common.wait_running(context, self.CONSULT_POST_EXCHANGE_POLL):
                return False
        if not common._hif_stopping(context):
            logger.warning("HIF相谈: 购买后未确认商店稳定恢复，停止后续购买")
        return False

    def _wait_for_shop_ready(
        self, context: Context, finish_only: bool = False, interval: bool = False, *, buy_drinks: bool = False
    ) -> bool:
        """先推进入店事件/饮料选择，确认商店后动态等待货架亮条展开且 P 点止滚（最短 1.5s，上限 10s 兜底）；仅终了时只确认终了按钮。"""
        ready_delay = 0.0 if finish_only else self.SHOP_READY_DELAY
        deadline = time.monotonic() + self.SHOP_READY_TIMEOUT
        next_tap, shop_since, stable = 0.0, None, 0
        shelf_stable, prev_shelf_image = 0, None
        handled_receive = None
        receive_nodes = (
            "ProduceHIF__ProduceHIFDrinkFullKeepFlag",
            "ProduceHIF__ProduceHIFDrinkFullConfirmFlag",
            "ProduceHIF__ProduceHIFDrinkFullFlag",
            "ProduceHIF__ProduceHIFDrinkFlag",
        )
        while time.monotonic() < deadline:
            if common._hif_stopping(context):
                return False
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            shop_shown = self._shop_main_visible(context, image) if interval else self._shop_visible(context, image)
            if shop_shown:
                if shop_since is None:
                    shop_since = time.monotonic()
                    shelf_stable, prev_shelf_image = 0, None
                    logger.debug("HIF相谈: 标题及兑换说明已确认，" + ("不购买也不删卡，确认终了按钮后退出" if finish_only
                                else "等待商店商品展开") + "，不再点击跳过")
                stable = stable + 1 if not finish_only or self._end_visible(context, image) else 0
                elapsed = time.monotonic() - shop_since
                frame = common.normalized_image(image)
                if not finish_only:
                    if frame is not None and self._shop_shelf_rendered(
                        frame, interval=interval, require_lower=buy_drinks
                    ):
                        if (
                            prev_shelf_image is not None
                            and common._hif_list_still(prev_shelf_image, frame, self.SHOP_SHELF_VIEW)
                            and self._shop_balance_stable(prev_shelf_image, frame, interval=interval)
                        ):
                            shelf_stable += 1
                        else:
                            shelf_stable = 1
                        prev_shelf_image = frame
                    else:
                        shelf_stable, prev_shelf_image = 0, None
                    if stable >= 3 and shelf_stable >= 3 and elapsed >= self.SHOP_READY_MIN_DELAY:
                        logger.debug(f"HIF相谈: 商店货架与P点余额已展开稳定（{elapsed:.1f}s），提前结束等待")
                        maybe_sample_stamina_max(
                            context, image, STAMINA_INTERVAL_SHOP_ROI if interval else STAMINA_SHOP_ROI
                        )
                        return True
                elif frame is not None:
                    # 仅终了模式在真图帧上同样等待 >=1.0s 且顶部 P 点止滚，避开支援被动横幅锁输入；非真图测试桩直通。
                    if prev_shelf_image is not None and self._shop_balance_stable(
                        prev_shelf_image, frame, interval=interval
                    ):
                        shelf_stable += 1
                    else:
                        shelf_stable = 1
                    prev_shelf_image = frame
                    if stable >= 3 and shelf_stable >= 3 and elapsed >= self.SHOP_FINISH_ONLY_MIN_DELAY:
                        logger.debug(f"HIF相谈: 仅终了模式终了按钮与P点余额已稳定（{elapsed:.1f}s），准备退出")
                        maybe_sample_stamina_max(
                            context, image, STAMINA_INTERVAL_SHOP_ROI if interval else STAMINA_SHOP_ROI
                        )
                        return True
                    if stable >= 3 and elapsed >= self.SHOP_READY_DELAY:
                        maybe_sample_stamina_max(
                            context, image, STAMINA_INTERVAL_SHOP_ROI if interval else STAMINA_SHOP_ROI
                        )
                        return True
                    if not common.wait_running(context, self.SHOP_READY_POLL_INTERVAL):
                        return False
                    continue
                if stable >= 3 and elapsed >= ready_delay:
                    maybe_sample_stamina_max(
                        context, image, STAMINA_INTERVAL_SHOP_ROI if interval else STAMINA_SHOP_ROI
                    )
                    return True
            else:
                shop_since, stable, shelf_stable, prev_shelf_image = None, 0, 0, None
                for node in receive_nodes:
                    result = context.run_recognition(node, image)
                    if result and result.hit:
                        if node == handled_receive:
                            break  # 已执行的领取页只观察退出，不重新提交。
                        if common._hif_stopping(context):
                            return False
                        _log_debug(f"HIF相谈: 入店前饮料事件，复用处理节点 {node}")
                        logger.info("HIF相谈: 入店前先处理饮料领取事件")
                        # 子任务只能处理当前页，不能递归进入育成主入口。
                        detail = context.run_task(node, pipeline_override={node: {
                            "next": [], "on_error": [], "timeout": 3000,
                        }})
                        if common._hif_stopping(context):
                            return False
                        if detail is None or not detail.status.succeeded:
                            _log_debug(f"HIF相谈: 入店前饮料事件未完成 {node}，转入等待恢复")
                            logger.warning("HIF相谈: 入店前饮料领取未完成，转入等待恢复")
                            return False
                        handled_receive = node
                        # 饮料选择页可能耗时数十秒；处理完成后重新计时，留给商店展开确认。
                        deadline = time.monotonic() + self.SHOP_READY_TIMEOUT
                        break
                else:
                    handled_receive = None
                    if time.monotonic() >= next_tap:
                        if common._hif_stopping(context):
                            return False
                        self._click(context, self.SHOP_READY_TAP_POS, delay=0)
                        next_tap = time.monotonic() + self.SHOP_READY_TAP_INTERVAL
            if not common.wait_running(context, self.SHOP_READY_POLL_INTERVAL):
                return False
        logger.warning(f"HIF相谈: {self.SHOP_READY_TIMEOUT:.1f}秒内未完成前置事件及商店稳定确认，转入等待恢复")
        return False

    def _confirm_exchange(self, context: Context) -> bool:
        """只有确认弹窗确实出现才提交购买。"""
        if getattr(self._confirm_custom_end_exchange, "__func__", None) is ProduceHIF__ProduceHIFConsultAuto._confirm_custom_end_exchange:
            return self._confirm_custom_end_exchange(context, log_label="HIF相谈")
        return self._confirm_custom_end_exchange(context)

    def run_shop(self, context: Context, wait_for_ready: bool = False) -> bool:
        """处理已经进入的相谈商店；供行动页入口和商店页恢复节点共同调用。"""
        if common._hif_stopping(context):
            return False
        if self._shop_finish_guard_active():
            logger.debug("HIF相谈: 已完成商店处理，忽略退出动画中的商店残留识别")
            return True
        buy_drinks = self._buy_drinks_enabled(context)
        delete_card = self._delete_card_enabled(context)
        # 不购买也不删卡时无需等待商品展开，终了按钮稳定可见即可退出。
        finish_only = not buy_drinks and not delete_card
        if wait_for_ready and not self._wait_for_shop_ready(
            context, finish_only=finish_only, buy_drinks=buy_drinks
        ):
            if common._hif_stopping(context):
                return True
            if not common._hif_observe_result(context, lambda frame: self._shop_visible(context, frame)):
                return common._hif_timeout(context, 'ProduceHIFConsultFlag', '进入商店', '相谈商店未安全恢复')
            logger.warning("HIF相谈: 异常恢复后已回到相谈商店，跳过本次购买及删卡")
            self._finish_consult(context)
            return True
        if not wait_for_ready and _strategy_needs_stamina_max(context):
            sample_img = common._hif_nonbattle_screencap(context)
            maybe_sample_stamina_max(context, sample_img, STAMINA_SHOP_ROI)
        if finish_only:
            logger.info("HIF相谈: 策略未开启购买饮料或删卡，点击「終了」结束相谈")
            self._finish_consult(context)
            return True
        # 删卡优先于饮料兑换，确保 200 P 点不会被先行购买消耗；失败时会取消并回到商店。
        if delete_card:
            if not self._delete_remembered_card(context):
                return False
            common.check_stop(context)
            if buy_drinks:
                controller = getattr(getattr(context, "tasker", None), "controller", None)
                if callable(getattr(controller, "post_screencap", None)):
                    post_del_img = common._hif_nonbattle_screencap(context)
                    if common._hif_stopping(context):
                        return False
                    if self._comment_bubble_present(post_del_img):
                        self._dismiss_comment_bubble(context, image=post_del_img, interval=False)
        if not buy_drinks:
            logger.info("HIF相谈: 删卡流程结束，策略未开启购买饮料，点击「終了」结束相谈")
            self._finish_consult(context)
            return True
        priority_names = drinks._hif_drink_priority_names(context, purchase_only=True)
        fallback_buy = self._drink_fallback_buy_enabled(context)
        if not priority_names and not fallback_buy:
            logger.info("HIF相谈: 当前职业未勾选任何可购买的商店饮料（且未开启兜底购饮），跳过购买")
            self._finish_consult(context)
            return True
        profession, drinks_view = self._v2_drinks_view(context)
        disabled_names = (
            drinks._v2_effective_disabled_drink_names(drinks_view)
            if (fallback_buy and isinstance(drinks_view, dict))
            else ()
        )
        drink_reserve = self._drink_reserve_points(context)
        bought_floor: dict[str, int] = {}
        for purchase_index in range(self.MAX_PURCHASES):
            if common._hif_stopping(context):
                return False
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            if ProduceHIF__ProduceHIFDrinkAuto._bar_full(image):
                logger.info("HIF相谈: 左下饮料栏已满，点击「終了」结束相谈")
                break
            observed_counts, _ = self._count_held_shop_drinks(context, image)
            held_counts = self._effective_held_counts(observed_counts, bought_floor)
            if not fallback_buy and self._all_drinks_at_cap(
                priority_names, held_counts, drinks_view, is_pre_battle2=False
            ):
                logger.info("HIF相谈: 名单饮料均已达持有上限，点击「終了」结束相谈")
                break
            available_points = self._read_shop_points(context, image)
            if drink_reserve > 0:
                if available_points is None:
                    logger.warning(
                        f"HIF相谈: 设置了买饮保留下限={drink_reserve}P，但当前P点未知，保守跳过买饮"
                    )
                    break
                if available_points <= drink_reserve:
                    logger.info(
                        f"HIF相谈: 当前P点={available_points}P ≤ 买饮保留下限={drink_reserve}P，跳过买饮"
                    )
                    break
            reserve_note = f"，买饮保留下限={drink_reserve}P" if drink_reserve > 0 else ""
            logger.debug(
                f"HIF相谈: 饮料未满，检查商店饮料（第{purchase_index + 1}次购买，当前P点="
                f"{available_points if available_points is not None else '未知'}{reserve_note}）"
            )
            chosen = self._invoke_select_shop_drink(
                context,
                self.DRINK_SLOTS,
                priority_names,
                available_points,
                drink_reserve,
                held_counts=held_counts,
                drinks_view=drinks_view,
                is_pre_battle2=False,
                fallback_buy=fallback_buy,
                profession=profession,
                disabled_names=disabled_names,
            )
            if common._hif_stopping(context):
                return False
            if chosen is False:
                logger.warning("HIF相谈: 商店饮料选中确认失败，停止购买并结束相谈")
                break
            if not chosen:
                logger.info(
                    "HIF相谈: 商店无可购买的饮料，点击「終了」结束相谈"
                    if fallback_buy
                    else "HIF相谈: 商店无可购买的名单饮料，点击「終了」结束相谈"
                )
                break
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            self._click_ocr_or_fallback(
                context, image, self.EXCHANGE_ROI, self.EXCHANGE_EXPECTED,
                self.EXCHANGE_FALLBACK_POS, "交换する",
            )
            if common._hif_stopping(context):
                return False
            if not self._confirm_exchange(context):
                if common._hif_stopping(context):
                    return False
                break
            chosen_key = common._hif_drink_name_key(chosen)
            if chosen_key:
                bought_floor[chosen_key] = held_counts.get(chosen_key, 0) + 1
            if purchase_index + 1 < self.MAX_PURCHASES and not self._wait_after_consult_exchange(context):
                if common._hif_stopping(context):
                    return False
                break
        else:
            logger.warning("HIF相谈: 已达到单次相谈购买上限，点击「終了」结束相谈")
        if common._hif_stopping(context):
            return False
        self._finish_consult(context)
        return True

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        if self._shop_finish_guard_active():
            logger.debug("HIF相谈: 处于退场保护窗内，忽略重复进入相谈")
            return True
        self._open_consult(context)
        common.check_stop(context)
        return self.run_shop(context, wait_for_ready=True)


@AgentServer.custom_action("ProduceHIF__ProduceHIFConsultShopAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFConsultShopAuto(CustomAction):
    """任务从相谈商店页恢复时，抢在通用「終了」前处理商店。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        _log_debug("HIF相谈: 已在相谈商店，进入商店处理流程")
        return ProduceHIF__ProduceHIFConsultAuto().run_shop(context, wait_for_ready=True)


@AgentServer.custom_action("ProduceHIF__ProduceHIFCardCustomAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFCardCustomAuto(CustomAction):
    """HIF 技能卡定制状态机：按主界面 → 选卡 → 详情执行 → 提交确认循环处理面板定制队列，含步数与无进展防死锁。"""

    STEP_LIMIT = 200     # 主循环防死步数
    MAX_CARDS = 6        # 一次育成最多定制6张卡(再多元点/P点不够)
    MASTER_LIMIT = 6     # 单张卡最多定制次数（防单卡死循环）
    CLICK_DELAY = 0.5
    BETWEEN_LIMIT = 10   # 连续识别不到当前阶段的最大容忍次数（防卡界面）
    MAIN_CYCLE_LIMIT = 5 # 连续N次回主界面但队列没推进(目标卡不在批次/钱不够) → 强制结束,防 back/刷新/重进死循环
    MIN_CUSTOM_POINTS = 40
    HEAL_NODE = "ProduceHIF__ProduceHIFIntervalHeal"
    # 超时宽限交回入口后，该时限内重新进入商店跳过一次定制前回血（离店前回血照常）。
    REENTRY_HEAL_SKIP_SECONDS = 180.0
    _skip_heal_until = 0.0
    CARD_CUSTOM_ENABLED_NODE = "ProduceHIF__ProduceHIFCardCustomEnabled"
    HEAL_OPEN_POS = (622, 930)
    HEAL_PLUS_POS = (594, 944)
    HEAL_CONFIRM_POS = (512, 1162)
    HEAL_CANCEL_POS = (220, 1162)

    # —— A 商店主界面(094632) ——
    CUSTOMIZE_POS  = (445, 924)                        # 点绿钮(185223实测)
    REFRESH_POS    = (118, 1058)                       # 「リフレッシュ」(目测)
    MAIN_LEFT_ROI  = [330, 958, 240, 32]               # 「カスタマイズ可能枚数あとN枚」白字(185223实测 center 452,980)
    LEFT_PAT       = r"あと(\d+)"              # あとN

    # —— B 选卡界面(185300实测) ——
    SELECT_LEFT_ROI = [180, 1078, 360, 18]             # 「カスタマイズ可能スキルカード あとN枚」白字(center 361,1087)
    BACK_POS        = (165, 1150)                      # 「<< もどる」(目测)
    # 选卡：逐格点取 + OCR 顶部卡名确认（目标卡位置会变,故不用固定坐标/模板匹配,改为逐个点格、文字确认）
    # 点击、灰态检测和选中角框共用实测卡格中心，避免第三排偏移。
    CARD_GRID = [(x, y) for y in (624, 771, 917) for x in (140, 286, 433, 580)]
    SELECT_CELL_CENTERS = CARD_GRID
    SELECT_LIST_VIEW = (75, 560, 645, 985)
    SELECT_ROW_CENTER_Y0 = 624
    SELECT_ROW_PITCH = 146.5
    SELECT_COLUMN_X = (140, 286, 433, 580)
    SELECT_ROW_CLICK_RANGE = (624, 918)
    SELECT_MAX_ROWS = 40
    SELECT_SWIPE_X = 360
    SELECT_SWIPE_SPAN = (940, 790)
    SELECT_SWIPE_DURATION = 900
    SELECT_SWIPE_END_HOLD = 350
    SELECT_SCROLL_SETTLE_TIMEOUT = 2.0
    SELECT_SHIFT_TEMPLATE_HEIGHT = 120
    SELECT_SHIFT_OVERLAP_SCORE = 0.85
    SELECT_MAX_SCROLLS = 14
    SELECT_TILE_HALF = 56
    SELECT_CUSTOMIZED_BADGE_ROI = [60, 560, 600, 490]
    SELECT_CUSTOMIZED_BADGE_EXPECTED = "カスタマイズ済"
    DISABLED_CARD_BRIGHT_RATIO = 0.05
    SELECT_CONFIRM_TIMEOUT = 5.0
    SELECT_CONFIRM_POLL = 0.25
    # 选中卡详情的标题行位于 x≈194, y≈114（MuMu 720×1280）。此前 ROI
    # 从 y=140 开始，实际读到的是标题下方的效果文字，导致卡名匹配失效。
    NAME_ROI   = [185, 105, 450, 45]
    OCR_ALL    = r"[^\n]+"             # 宽匹配: 读该区全部卡名文字(含非配置卡名, 供子串判断). 勿只列配置卡名否则纯假名卡被过滤读不到(卡面兜底不触发)

    # —— C/D 卡详情与待执行(185641实测) ——
    DO_CUSTOMIZE_POS = (500, 1155)                     # 「→ カスタマイズ」(目测,TODO)
    MENU_ITEMS = [(140, 929), (360, 929), (580, 929)]  # 720×1280 画面的三列按钮中心；两项菜单使用前两列
    MENU_LEFT_ROIS = [[40, 875, 200, 30], [260, 875, 200, 30], [480, 875, 200, 30]]  # 2026-10-11 五张 MuMu 样本：逐项「あとN回」，避开上方菜单标题
    MENU_LIMIT_ROIS = [[40, 980, 200, 35], [260, 980, 200, 35], [480, 980, 200, 35]]  # 已达上限文字位于菜单按钮下方，不在次数徽章处
    EXEC_POS   = (501, 1160)                           # 「実行する」(192151实测)
    # 「合計あとN回」绿标签(192151实测 center 501,1104)—— 剩余可加总次数,驱动连续加
    TOTAL_ROI  = [425, 1090, 155, 40]
    TOTAL_PAT  = r"あと(\d+)"

    # —— F 返回与上限 ——
    BACK_TO_LIST_POS = (230, 1160)                     # 「一覧に戻る」(与実行对称,目测)
    TAP_CENTER_POS   = (360, 640)                      # 完成提示「点屏幕中间」
    TERMINATE_POS    = (635, 1072)                     # 技能卡定制主界面「終了」(全部定制完→进下一场景)
    MAX_CUSTOM_CLICK = 3                               # 单张卡最多点「カスタマイズ」次数,超限=该卡无法定制(上限/P不足)→跳过
    EXEC_STALL_LIMIT = 3                               # 待执行时「合計」连续N次不减少(点実行する不生效=P点不足/上限) → 跳过该卡

    def __init__(self):
        super().__init__()
        self.done_cards = set()   # 已确认完成的卡（同名只做一张）
        self.skipped_cards = {}   # 未完成的卡及原因
        self._unconfirmed_slots = []  # 本轮选卡超时的格位；不猜测其卡名
        self._card_selected = False  # 选卡界面是否已选中某卡(等OCR确认)
        self._try_idx = 0            # 逐卡点取当前尝试的格位索引
        self._cur_card = None        # 当前要定制的卡名(OCR卡名匹配配置)
        self._menu_attempt = 0       # 待执行时在勾选项间轮换的索引(读合計自动点满)
        self._total_none = 0         # 合計连续读不到的计数(防到上限合計标签消失不停止)
        self._exec_stall = 0         # 待执行时「合計」连续不减少的计数(点実行する不生效=P点不足/上限)
        self._last_total = None      # 上一次读到的「合計」值(比较是否减少)
        self._option_counts = {}     # 当前卡逐项累计次数；仅由稳定 OCR 或已确认提交推进
        self._pending_option = None  # 一次提交只确认一次，不把点击当作成功
        self._queue = []             # 需要定制的卡队列(勾选了项的卡)
        self._queue_idx = 0          # 当前队列下标
        self._done_all = False       # 全部卡已处理完(可点終了退出)
        self._ocr_none = 0           # 卡名OCR连续读不出计数(点卡后详情未弹,等稳定再判,防点太快跳过)
        self._unmatched_card_name = ""  # 当前格读到的非目标卡名；与真正无有效OCR分开记录
        self._card_custom_click = 0  # 当前卡已点「カスタマイズ」次数(防死循环)
        self._last_back_qidx = -1    # 上次回主界面时的队列下标(判队列是否推进)
        self._no_progress_cycles = 0 # 连续回主界面但队列没推进的次数(防 back/刷新/重进死循环)
        self._select_list_offset = 0
        self._select_scanned_rows = {0, 1, 2}
        self._select_scrolls = 0
        self._select_reached_end = False
        self._select_needs_rewind = False
        self._select_active_pos = None
        self._select_pending_slots = []
        self._select_last_page_image = None
        self._select_page0_badges = None
        self._select_page0_badges_ctx = None
        self._heal_entry_health = None
        self._heal_entry_points = None
        self._load_custom_cards()

    def _reset_select_scroll(self, *, clear_rewind: bool = False) -> None:
        self._select_list_offset = 0
        self._select_scanned_rows = {0, 1, 2}
        self._select_scrolls = 0
        self._select_reached_end = False
        if clear_rewind:
            self._select_needs_rewind = False
        self._select_active_pos = None
        self._select_pending_slots = []
        self._select_last_page_image = None
        self._select_page0_badges = None
        self._select_page0_badges_ctx = None

    def _load_custom_cards(self, profession=ProduceHIF__ProduceCardsAuto.DEFAULT_PROFESSION):
        """读取当前职业的技能卡定制选择；优先消费 Schema v2 整数 card_id，未启用时兼容 v1。"""
        self.custom_cards = {}
        self._catalog_card_names = {}
        try:
            with open(common.hif_catalog_root() / "hif_customization_catalog.json", encoding="utf-8") as f:
                catalog = json.load(f)["cards"]
            self._catalog_card_names = {
                re.sub(r"\s+", "", unicodedata.normalize("NFKC", card["name"])): card["name"]
                for card in catalog
            }
            view = common._safe_profession_view(profession)
            if view is not None:
                catalog_by_id = {card["id"]: card for card in catalog if isinstance(card, dict) and "id" in card}
                for entry in view["acquisition"].get("customizations", []):
                    card_id = entry.get("card_id")
                    targets = entry.get("option_targets") or {}
                    card = catalog_by_id.get(card_id)
                    if not card or not any(targets.values()):
                        continue
                    options = card["options"]
                    if len(options) not in (2, 3):
                        continue
                    menu = [
                        {"id": option["id"], "name": option["name"], "pos": self.MENU_ITEMS[index],
                         "index": index, "max": option["max"], "target": targets[option["id"]]}
                        for index, option in enumerate(options) if targets.get(option["id"], 0) > 0
                    ]
                    if menu:
                        self.custom_cards[card["name"]] = {"card_id": card_id, "menu": menu, "option_count": len(options)}
                return

            selection_path = os.path.join(common.BASE_DIR, "config", "hif", "hif_custom_card_selection.json")
            selected = {}
            if os.path.exists(selection_path):
                with open(selection_path, encoding="utf-8") as f:
                    selection = json.load(f)
                profiles = selection.get("profiles") if isinstance(selection, dict) else None
                if not isinstance(profiles, dict):
                    common._hif_note_incompatible("技能卡定制")
                    profiles = {}
                selected = profiles.get(profession, {})
                if not isinstance(selected, dict):
                    raise ValueError(f"{profession}职业定制配置不是对象")
            for card in catalog:
                card_id = card["id"]
                options = card["options"]
                targets = self._custom_targets(selected.get(str(card_id), {}), options, card_id)
                if not any(targets.values()) or len(options) not in (2, 3):
                    continue
                menu = [
                    {"id": option["id"], "name": option["name"], "pos": self.MENU_ITEMS[index],
                     "index": index, "max": option["max"], "target": targets[option["id"]]}
                    for index, option in enumerate(options) if targets.get(option["id"], 0) > 0
                ]
                if not menu:
                    logger.warning(f"HIF技能卡定制: 卡牌「{card['name']}」的已选定制项不在目录中，已跳过")
                    continue
                self.custom_cards[card["name"]] = {"card_id": card_id, "menu": menu, "option_count": len(options)}
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError) as e:
            self.custom_cards = {}
            logger.warning(f"HIF技能卡定制: 读取定制配置或卡牌目录失败：{e}")
    @staticmethod
    def _custom_targets(selected, options, card_id=None) -> dict:
        """读取各项目目标次数，兼容 v261015 临时项目 ID；旧勾选数组忽略并提示，非法目标拒绝执行。"""
        maxima = {option["id"]: option["max"] for option in options}
        if any(type(value) is not int or value < 1 for value in maxima.values()):
            raise ValueError("定制目录缺少有效上限")

        def official(option_id):
            # 临时 ID 为 -(卡ID×10+菜单序号)，按菜单顺序换成官方 ID；面板保存时会写回官方 ID。
            if (
                type(option_id) is int
                and card_id is not None
                and option_id < 0
                and -option_id // 10 == card_id
                and 1 <= -option_id % 10 <= len(options)
            ):
                return options[-option_id % 10 - 1]["id"]
            return option_id

        if isinstance(selected, list):
            common._hif_note_incompatible("技能卡定制")
            return {}
        if not isinstance(selected, dict):
            raise ValueError("定制目标必须是对象")
        targets = {}
        for key, value in selected.items():
            option_id = official(int(key))
            if option_id not in maxima or type(value) is not int or not 0 <= value <= maxima[option_id]:
                raise ValueError(f"定制项目 {key} 的目标次数无效: {value!r}")
            targets[option_id] = value
        return targets

    @staticmethod
    def _click(context: Context, pos, delay=None):
        if common._hif_stopping(context):
            return
        delay_s = delay if delay is not None else ProduceHIF__ProduceHIFCardCustomAuto.CLICK_DELAY
        common.click_running(context, pos[0], pos[1], delay=delay_s)

    @staticmethod
    def _heal_dialog_visible(context: Context, image) -> bool:
        dialog = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR", "roi": [20, 580, 450, 185],
                "expected": "体力回復確認",
            }},
        )
        return bool(dialog and dialog.hit)

    @staticmethod
    def _heal_plus_pos(context: Context, image):
        result = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "TemplateMatch", "roi": [500, 820, 180, 250],
                "template": "shopping_plus.png", "threshold": 0.85,
            }},
        )
        if result and result.hit:
            box = common.coerce_box4(getattr(result, "box", None), require_positive=True)
            if box is not None:
                x, y, width, height = box
                return (x + width // 2, y + height // 2)
        return None

    @staticmethod
    def _heal_full_health_visible(context: Context, image) -> bool:
        notice = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR", "roi": [20, 580, 450, 185],
                "expected": "^体力は最大です$",
            }},
        )
        return bool(notice and notice.hit)

    @staticmethod
    def _heal_button_pos(context: Context, image, cancel=False):
        result = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR",
                "roi": [50, 1100, 310, 120] if cancel else [360, 1100, 310, 120],
                "expected": "キャンセル" if cancel else "回復する",
            }},
        )
        if result and result.hit:
            box = common.coerce_box4(getattr(result, "box", None), require_positive=True)
            if box is not None:
                x, y, width, height = box
                return (x + width // 2, y + height // 2)
        return None

    def _cancel_heal_dialog(self, context: Context) -> bool:
        if common._hif_stopping(context):
            return False
        image = common._hif_nonbattle_screencap(context)
        if not self._heal_dialog_visible(context, image):
            return False
        pos = self._heal_button_pos(context, image, cancel=True)
        if pos is None or common._hif_stopping(context):
            return False
        self._click(context, pos, delay=0.5)
        return self._wait_heal_shop(context)

    @staticmethod
    def _wait_heal_shop(context: Context) -> bool:
        stable = 0
        for _ in range(30):
            if common._hif_stopping(context):
                return False
            image = common._hif_nonbattle_screencap(context)
            shop = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
            stable = stable + 1 if shop and shop.hit else 0
            # 商店按钮会先于回体退出动画出现；连续四帧（至少1.5秒）后再点击。
            if stable >= 4:
                return True
            if not common.wait_running(context, 0.5):
                return False
        return False

    @staticmethod
    def _heal_reserve_points(context: Context) -> int:
        return ProduceHIF__ProduceHIFConsultAuto._heal_reserve_points(context)

    @staticmethod
    def _read_p_points(context: Context, image) -> Optional[int]:
        """复用中场商店已校准的 P 点余额 OCR（ROI=[320, 80, 130, 60]）。"""
        return ProduceHIF__ProduceHIFConsultAuto()._read_shop_points(context, image, interval=True)

    @staticmethod
    def _heal_index_groups(mask_1d) -> list[tuple[int, int]]:
        indices = [idx for idx, flag in enumerate(mask_1d) if flag]
        if not indices:
            return []
        groups = []
        start = prev = indices[0]
        for idx in indices[1:]:
            if idx - prev > 2:
                groups.append((start, prev + 1))
                start = idx
            prev = idx
        groups.append((start, prev + 1))
        return groups

    @classmethod
    def _heal_fraction_roi(cls, image, roi: list[int]) -> Optional[list[int]]:
        """定位回血弹窗中绿心图标，返回其右侧纯数字区 [x, y, w, h]；按心形宽高比并取最下方候选防低血窄条干扰。"""
        if not _is_image_array(image):
            return None
        frame = common.normalized_image(image)
        if frame is None:
            return None
        x, y, w, h = map(int, roi)
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > frame.shape[1] or y + h > frame.shape[0]:
            return None
        patch = frame[y : y + h, x : x + w, :3].astype("int16")
        if patch.shape[:2] != (h, w):
            return None
        b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        color = (g > 155) & (g - r > 45)
        green = (g > 170) & (g - r > 35) & (g - b > 25)
        candidates = []
        # 先按行分段并按心形宽高比 (0.7..1.5) 过滤上方低血量窄绿 HP 条；多候选时取最下方绿心行。
        for top, bottom in cls._heal_index_groups(color.sum(axis=1) >= 2):
            bh = bottom - top
            if not 10 <= bh <= 50:
                continue
            for left, right in cls._heal_index_groups(color[top:bottom].sum(axis=0) >= 2):
                bw = right - left
                aspect = bw / float(bh)
                if 15 <= bw <= 55 and 0.7 <= aspect <= 1.5 and int(green[top:bottom, left:right].sum()) >= 15:
                    candidates.append((bottom, top, left, right))
        if not candidates:
            return None
        max_bottom = max(item[0] for item in candidates)
        lowest = [item for item in candidates if max_bottom - item[0] <= 6]
        if len(lowest) != 1:
            return None
        _, _, _, right = lowest[0]
        start = right + 3
        if not 0 < start < w - 25:
            return None
        return [x + start, y, w - start, h]

    @classmethod
    def _heal_point_row(cls, image, start: int) -> Optional[tuple[int, int]]:
        """定位回血弹窗内黄色 P 币图标行，兼容不同滑条高度。"""
        if not _is_image_array(image):
            return None
        start = max(0, int(start))
        patch = image[start : min(image.shape[0], start + 280), 60:175, :3].astype("int16")
        if getattr(patch, "size", 0) == 0:
            return None
        b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        yellow = (r > 150) & (g > 140) & (b < 140) & (r - b > 60) & (g - b > 50)
        found = []
        for top, bottom in cls._heal_index_groups(yellow.sum(axis=1) >= 8):
            cols = [idx for idx, flag in enumerate(yellow[top:bottom].sum(axis=0) >= 3) if flag]
            if cols and 25 <= bottom - top <= 80 and 25 <= cols[-1] - cols[0] + 1 <= 80:
                found.append((start + top, start + bottom))
        return found[0] if len(found) == 1 else None

    @staticmethod
    def _heal_dialog_ocr_rows(context: Context, image, roi: list[int], *, only_rec: bool = False) -> list:
        if image is None or not callable(getattr(context, "run_recognition", None)):
            return []
        x, y, w, h = map(int, roi)
        shape = getattr(image, "shape", None)
        if shape is not None and len(shape) >= 2:
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > shape[1] or y + h > shape[0]:
                return []
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": [x, y, w, h],
                        "expected": r"[^\n]+",
                        "order_by": "Horizontal",
                        "only_rec": only_rec,
                    }
                },
            )
        except Exception as exc:  # pylint: disable=broad-except
            _log_debug(f"HIF中场回体: 弹窗检查 OCR 异常 roi={roi} {exc!r}")
            logger.warning(f"HIF中场回体: 识别回体弹窗异常：{exc}")
            return []
        if not (reco and getattr(reco, "hit", False) and getattr(reco, "filtered_results", None)):
            return []
        out = []
        for row in reco.filtered_results:
            score = getattr(row, "score", None)
            if score is None or float(score) >= 0.90:
                out.append(row)
        return out

    @classmethod
    def _heal_dialog_one(cls, context: Context, image, roi: list[int], pattern: str, *, only_rec: bool = False):
        found = []
        for row in cls._heal_dialog_ocr_rows(context, image, roi, only_rec=only_rec):
            norm = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(getattr(row, "text", "") or "")))
            match = re.fullmatch(pattern, norm)
            if match:
                found.append((row, match))
        return found[0] if len(found) == 1 else (None, None)

    @classmethod
    def _heal_dialog_numeric_one(cls, context: Context, image, roi: list[int], pattern: str):
        candidates = []
        for row in cls._heal_dialog_ocr_rows(context, image, roi):
            cleaned = common._clean_stamina_numeric_text(getattr(row, "text", ""))
            if cleaned == "":
                continue
            candidates.append((row, cleaned))
        if len(candidates) != 1 or candidates[0][1] is None:
            return None, None
        row, text = candidates[0]
        match = re.fullmatch(pattern, text)
        return (row, match) if match else (None, None)

    @classmethod
    def _read_heal_fraction(cls, context: Context, image, roi: list[int]) -> Optional[tuple[int, int]]:
        """先切出绿心右侧纯数字区，再按单行/检测双尝试解析目标体力分数。"""
        crop = cls._heal_fraction_roi(image, roi)
        if crop is None:
            return None
        rows = cls._heal_dialog_ocr_rows(context, image, crop, only_rec=True)
        health = common.parse_stamina_fraction_ocr(rows, min_score=0.90, max_value=99)
        if health is None:
            rows = cls._heal_dialog_ocr_rows(context, image, crop, only_rec=False)
            health = common.parse_stamina_fraction_ocr(rows, min_score=0.90, max_value=99)
        return health

    @classmethod
    def _read_heal_dialog_quote(
        cls, context: Context, image, expected_health: Optional[tuple[int, int]] = None,
    ) -> Optional[dict]:
        """定位 体力回復確認 弹窗并执行严格代数交叉核验（before-after==cost 与 projected-amount==expected_health）。"""
        if not _is_image_array(image):
            return None
        frame = common.normalized_image(image)
        if frame is None:
            return None
        patch = frame[180:950, 35:670, :3].astype("int16")
        b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        yellow = (r > 210) & (g > 130) & (g < 240) & (b < 150) & (r - b > 70)
        bands = [(a + 180, z + 180) for a, z in cls._heal_index_groups(yellow.sum(axis=1) > 300) if 20 <= z - a <= 100]
        heading = None
        for top, bottom in bands:
            _, match = cls._heal_dialog_one(context, frame, [35, top, 340, bottom - top], r"(体力回復確認|体力恢复确认|體力回復確認)")
            if match:
                if heading is not None:
                    return None
                heading = (top, bottom)
        if heading is None:
            return None
        _, bottom = heading
        hp_roi = [275, bottom + 175, 205, 70]
        amount_roi = [295, bottom + 80, 140, 80]
        question_roi = [45, bottom + 16, 620, 70]
        hp = cls._read_heal_fraction(context, frame, hp_roi)
        _, amount_match = cls._heal_dialog_numeric_one(context, frame, amount_roi, r"\+([0-9]{1,2})")
        _, question_match = cls._heal_dialog_one(context, frame, question_roi, r".*体力を(\d{1,2})回復.*")
        before_roi = [285, bottom + 310, 115, 115]
        after_roi = [455, bottom + 310, 130, 115]
        coin = cls._heal_point_row(frame, bottom + 245)
        if coin:
            row_y = max(0, coin[0] - 10)
            row_h = coin[1] - coin[0] + 20
            before_roi = [285, row_y, 115, row_h]
            after_roi = [455, row_y, 130, row_h]
        before_row, before_match = cls._heal_dialog_numeric_one(
            context, frame, before_roi, r"([0-9]{1,4}|[0-9]{1,2},[0-9]{3})"
        )
        after_row, after_match = cls._heal_dialog_numeric_one(
            context, frame, after_roi, r"(-?(?:[0-9]{1,4}|[0-9]{1,2},[0-9]{3}))"
        )
        fields = {
            "hp": hp,
            "amount": amount_match.group(1) if amount_match else None,
            "question": question_match.group(1) if question_match else None,
            "before": before_match.group(1) if before_match else None,
            "after": after_match.group(1) if after_match else None,
        }
        rois = {
            "hp": cls._heal_fraction_roi(frame, hp_roi),
            "amount": amount_roi,
            "question": question_roi,
            "before": before_roi,
            "after": after_roi,
        }
        if hp is None or not all((amount_match, question_match, before_match, after_match)):
            return {"ok": False, "reason": "fields", "fields": fields, "rois": rois, "quote": None}
        amount = int(amount_match.group(1))
        before = int(before_match.group(1).replace(",", ""))
        after = int(after_match.group(1).replace(",", ""))
        projected, maximum = hp
        # HIF 回血每 2 点体力收 10P；满血截断时末步仍收 10P（如 20/33 → +13 收 70P）。
        cost = ((amount + 1) // 2) * 10 if projected == maximum else 5 * amount
        before_box = common.coerce_box4(getattr(before_row, "box", None), require_positive=True)
        after_box = common.coerce_box4(getattr(after_row, "box", None), require_positive=True)
        row_delta = abs(before_box[1] - after_box[1]) if (before_box is not None and after_box is not None) else 0
        if (
            int(question_match.group(1)) != amount
            or not 0 < amount <= projected <= maximum
            or before - after != cost
            or before <= 0
            or after < 0
            or row_delta > 20
            or (expected_health is not None and expected_health != (projected - amount, maximum))
        ):
            return {"ok": False, "reason": "cross_check", "fields": fields, "rois": rois, "quote": None}
        return {
            "ok": True,
            "reason": "ok",
            "fields": fields,
            "rois": rois,
            "quote": {
                "amount": amount,
                "projected": projected,
                "maximum": maximum,
                "before": before,
                "after": after,
                "cost": cost,
            },
        }

    def _heal_enabled(self, context: Context) -> bool:
        shop_cfg = ProduceHIF__ProduceHIFConsultAuto._v2_custom_shop(context)
        if shop_cfg is not None:
            return bool(shop_cfg.get("interval_heal", False))
        getter = getattr(context, "get_node_data", None)
        if not callable(getter):
            return False
        try:
            node = getter(self.HEAL_NODE)
            return bool(node and node.get("enabled") is True)
        except Exception:  # pylint: disable=broad-except
            return False

    def _verify_heal_quote(
        self,
        context: Context,
        image,
        *,
        expected_health: Optional[tuple[int, int]] = None,
        expected_points: Optional[int] = None,
    ) -> Optional[dict]:
        """在真实 720p 帧上最多连续 3 帧核验回血代数不变量；非图像桩直接返回 None 跳过。"""
        if not _is_image_array(image) or common.normalized_image(image) is None:
            return None
        last_check = None
        cur_image = image
        for attempt in range(3):
            if common._hif_stopping(context):
                return {"ok": False, "reason": "stopped"}
            if attempt:
                if not common.wait_running(context, 0.25):
                    return {"ok": False, "reason": "stopped"}
                cur_image = common._hif_nonbattle_screencap(context)
            last_check = self._read_heal_dialog_quote(context, cur_image, expected_health=expected_health)
            if last_check and last_check.get("ok"):
                quote = last_check["quote"]
                if expected_points is not None and quote["before"] != expected_points:
                    last_check = {**last_check, "ok": False, "reason": "points_mismatch"}
                else:
                    return {**last_check, "image": cur_image}
        return last_check or {"ok": False, "reason": "dialog_unverified"}

    @staticmethod
    def _is_full_health(expected_health: Optional[tuple[int, int]]) -> bool:
        if not isinstance(expected_health, tuple) or len(expected_health) != 2:
            return False
        cur_hp, max_hp = expected_health
        if isinstance(cur_hp, bool) or isinstance(max_hp, bool):
            return False
        return isinstance(cur_hp, int) and isinstance(max_hp, int) and max_hp > 0 and cur_hp >= max_hp

    def _heal_before_customization(self, context: Context) -> bool:
        """按中间回血开关执行回血；定制前与离店前各执行一次。优先读 Schema v2 schedule.custom_shop。"""
        if common._hif_stopping(context):
            return False
        expected_health = getattr(self, "_heal_entry_health", None)
        expected_points = getattr(self, "_heal_entry_points", None)
        stage_label = getattr(self, "_heal_stage_label", "") or ""
        self._heal_entry_health = None
        self._heal_entry_points = None
        self._heal_stage_label = ""
        heal_tag = f"HIF中场回体（{stage_label}）" if stage_label else "HIF中场回体"
        shop_cfg = ProduceHIF__ProduceHIFConsultAuto._v2_custom_shop(context)
        if shop_cfg is not None:
            enabled = bool(shop_cfg.get("interval_heal", False))
        else:
            try:
                node = context.get_node_data(self.HEAL_NODE)
                enabled = bool(node and node.get("enabled") is True)
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(f"{heal_tag}: 读取策略开关失败，跳过回体：{e}")
                return True
        if not enabled:
            return True
        if self._is_full_health(expected_health):
            cur_hp, max_hp = expected_health
            logger.info(f"{heal_tag}: 当前体力已满（{cur_hp}/{max_hp}），跳过回体")
            return True

        heal_reserve = self._heal_reserve_points(context)
        if heal_reserve > 0:
            image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return False
            current_points = self._read_p_points(context, image)
            if common._hif_stopping(context):
                return False
            if current_points is None:
                logger.warning(
                    f"{heal_tag}: 设置了回体保留下限={heal_reserve}P，但无法确认当前P点，保守跳过回体"
                )
                return True
            if current_points <= heal_reserve:
                logger.info(
                    f"{heal_tag}: 当前P点={current_points}P ≤ 回体保留下限={heal_reserve}P，跳过回体"
                )
                return True
            expected_points = current_points
            if expected_health is None and _is_image_array(image):
                expected_health = read_hud_stamina(context, image, STAMINA_INTERVAL_SHOP_ROI)
                if self._is_full_health(expected_health):
                    cur_hp, max_hp = expected_health
                    logger.info(f"{heal_tag}: 当前体力已满（{cur_hp}/{max_hp}），跳过回体")
                    return True
            logger.debug(
                f"{heal_tag}: 当前P点={current_points}P > 回体保留下限={heal_reserve}P，允许执行回体"
            )

        for attempt in range(2):
            logger.debug(f"{heal_tag}: 点击「回復」打开回体弹窗（第{attempt + 1}次）")
            self._click(context, self.HEAL_OPEN_POS, delay=1.5)
            for _ in range(6):
                if common._hif_stopping(context):
                    return False
                image = common._hif_nonbattle_screencap(context)
                if self._heal_dialog_visible(context, image):
                    if not common.wait_running(context, 0.5):  # 弹窗标题可能先于按钮动画出现
                        return False
                    break
                if self._heal_full_health_visible(context, image):
                    shop = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
                    if shop and shop.hit:
                        logger.info(f"{heal_tag}: 体力已满，跳过回体并继续商店流程")
                        return True
                if not common.wait_running(context, 0.5):
                    return False
            else:
                shop = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
                if not (shop and shop.hit):
                    logger.warning(f"{heal_tag}: 未确认回体弹窗或商店页，取消后续回体操作")
                    return False
                if attempt == 0:
                    logger.debug(f"{heal_tag}: 仍在商店页，重试一次「回復」入口")
                    continue
                logger.info(f"{heal_tag}: 两次未打开回体弹窗（可能体力已满或 P 点不足），跳过回体并继续商店流程")
                return True
            break

        plus_clicks = 0
        for _ in range(10):
            if common._hif_stopping(context):
                return False
            image = common._hif_nonbattle_screencap(context)
            pos = self._heal_plus_pos(context, image)
            if pos is None:
                if plus_clicks == 0:
                    logger.info(f"{heal_tag}: 未见加量按钮（可能体力已满或 P 点不足），安全取消本次回体")
                    return self._cancel_heal_dialog(context)
                break
            self._click(context, pos, delay=0.3)
            plus_clicks += 1
        if common._hif_stopping(context):
            return False
        image = common._hif_nonbattle_screencap(context)
        check = self._verify_heal_quote(
            context, image, expected_health=expected_health, expected_points=expected_points
        )
        if check is not None and not check.get("ok"):
            if check.get("reason") == "stopped":
                return False
            _log_debug(
                f"{heal_tag}: 弹窗数值检查未通过 (reason={check.get('reason')}, "
                f"fields={check.get('fields')}, expected_health={expected_health}, "
                f"expected_points={expected_points})"
            )
            logger.warning(f"{heal_tag}: 回体弹窗数值核对未通过，已取消回体以防误扣 P 点")
            return self._cancel_heal_dialog(context)
        verify_image = check["image"] if (check and check.get("image") is not None) else image
        pos = self._heal_button_pos(context, verify_image)
        if pos is None:
            logger.warning(f"{heal_tag}: 未确认「回復する」按钮，取消本次回体")
            return self._cancel_heal_dialog(context)
        if check and check.get("quote"):
            q = check["quote"]
            logger.info(
                f"{heal_tag}: 已加量 {plus_clicks} 次（体力 {q['projected'] - q['amount']}→{q['projected']}/{q['maximum']}，"
                f"P点 {q['before']}→{q['after']}，花费 {q['cost']}P），确认回体"
            )
        else:
            logger.info(f"{heal_tag}: 已加量 {plus_clicks} 次，确认回体")
        # 回体消耗P点：结果未确认前标记待确认，超时宽限不会交回入口重放回体。
        _hif_recovery.pending = '中场回体'
        self._click(context, pos, delay=1.0)
        if self._wait_heal_shop(context):
            _hif_recovery.pending = None
            logger.debug(f"{heal_tag}: 商店页已恢复，继续商店流程")
            return True
        if context.tasker.stopping:
            return False
        image = common._hif_nonbattle_screencap(context)
        if self._heal_dialog_visible(context, image):
            # 弹窗仍在说明回復未执行，取消即可。
            _hif_recovery.pending = None
            logger.warning(f"{heal_tag}: 回体未确认，取消弹窗并继续商店流程")
            return self._cancel_heal_dialog(context)
        logger.warning(f"{heal_tag}: 等待商店页恢复超时，取消后续回体操作")
        return False

    @classmethod
    def _customization_enabled(cls, context: Context) -> bool:
        """读取技能卡定制开关；优先读 Schema v2 schedule.custom_shop.enabled，未启用 v2 时回退读旧管线节点。"""
        shop_cfg = ProduceHIF__ProduceHIFConsultAuto._v2_custom_shop(context)
        if shop_cfg is not None:
            return bool(shop_cfg.get("enabled", True))
        try:
            node = context.get_node_data(cls.CARD_CUSTOM_ENABLED_NODE)
            if node is not None and node.get("enabled") is False:
                return False
            return bool(node.get("enabled", True)) if node else True
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF技能卡定制: 读取策略开关失败（保持开启）：{e}")
            return True

    @staticmethod
    def _read_left(context: Context, image, roi) -> Optional[int]:
        """OCR 读「あとN」并返回 N；识别失败/读不到返回 None。"""
        pat = ProduceHIF__ProduceHIFCardCustomAuto.LEFT_PAT
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": roi, "expected": pat,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF技能卡定制: 识别剩余次数异常：{e}")
            return None
        if not (reco and reco.hit and reco.filtered_results):
            return None
        for r in reco.filtered_results:
            m = re.search(r"あと(\d+)|(\d+)枚", r.text or "")
            if m:
                return int(m.group(1) or m.group(2))
        return None

    def _end_customization(self, reason: str) -> None:
        self.skipped_cards.update({name: reason for name in self._queue[self._queue_idx:]})
        self._done_all = True
        self._shop_consumption_stopped = True
        logger.info(f"HIF技能卡定制: {reason}，结束剩余定制并跳过后续购饮")

    def _refresh_custom_shop(self, context: Context, image) -> str:
        """只在刷新前后读余额；确认扣款后等名额稳定，不读取价格。"""
        consult = ProduceHIF__ProduceHIFConsultAuto()
        before = consult._wait_shop_points(context, image, interval=True)
        if common._hif_stopping(context):
            return "stopped"
        if before is None or before < self.MIN_CUSTOM_POINTS:
            self._end_customization(
                "刷新前 P 点无法确认"
                if before is None
                else f"刷新前 P 点 {before}P，低于最低所需 {self.MIN_CUSTOM_POINTS}P"
            )
            return "refresh"
        logger.info(f"HIF技能卡定制: 本批可定制名额已用完（当前 P 点 {before}P），尝试刷新一次")
        self._click(context, self.REFRESH_POS, delay=1.0)
        if common._hif_stopping(context) or not common.wait_running(context, 2.0):
            return "stopped"
        image = common._hif_nonbattle_screencap(context)
        after = consult._wait_shop_points(context, image, interval=True)
        if common._hif_stopping(context):
            return "stopped"
        if after is None or after >= before:
            self._end_customization(
                "刷新后 P 点无法确认" if after is None else f"刷新前后 P 点未减少（{before}P→{after}P）"
            )
            return "refresh"
        logger.info(f"HIF技能卡定制: 刷新成功（P 点 {before}P→{after}P）")
        if after < self.MIN_CUSTOM_POINTS:
            self._end_customization(f"刷新后 P 点 {after}P，低于最低所需 {self.MIN_CUSTOM_POINTS}P")
            return "refresh"
        # 余额减少已证明刷新成功；名额显示过渡期间不再点击刷新。
        stable = 0
        previous = None
        for _ in range(8):
            if common._hif_stopping(context):
                return "stopped"
            image = common._hif_nonbattle_screencap(context)
            left = self._read_left(context, image, self.MAIN_LEFT_ROI)
            stable = (stable + 1 if left == previous else 1) if left is not None and left > 0 else 0
            previous = left
            if stable >= 2:
                return "refresh"
            if not common.wait_running(context, 0.25):
                return "stopped"
        self._end_customization("刷新成功，但未确认到可定制名额")
        return "refresh"

    def _handle_main(self, context: Context, image) -> str:
        """商店主界面(A)：返回 'enter'(进选卡) / 'refresh'(点刷新) / 'exit'(全部完成点终了) / 'unknown'。"""
        if common._hif_stopping(context):
            return "stopped"
        if self._done_all:
            shop = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
            if not (shop and shop.hit):
                return "unknown"
            if not getattr(self, "_stamina_max_sampled", False):
                self._stamina_max_sampled = True
                maybe_sample_stamina_max(context, image, STAMINA_INTERVAL_SHOP_ROI)
            consult = ProduceHIF__ProduceHIFConsultAuto()
            if not getattr(self, "_shop_consumption_stopped", False):
                consult.buy_custom_end_drinks(context)
            if common._hif_stopping(context):
                logger.info("HIF技能卡定制: 任务已停止，保留商店现场，不点击「終了」")
                return "stopped"
            has_shop_actions = self._customization_enabled(context) or consult._buy_custom_end_drinks_enabled(context)
            if has_shop_actions:
                if _is_image_array(image) and self._heal_enabled(context):
                    controller = getattr(getattr(context, "tasker", None), "controller", None)
                    heal_ref_img = (
                        common._hif_nonbattle_screencap(context)
                        if callable(getattr(controller, "post_screencap", None))
                        else image
                    )
                    if common._hif_stopping(context):
                        return "stopped"
                    if _is_image_array(heal_ref_img):
                        self._heal_entry_health = read_hud_stamina(context, heal_ref_img, STAMINA_INTERVAL_SHOP_ROI)
                        if not self._is_full_health(self._heal_entry_health):
                            self._heal_entry_points = consult._wait_shop_points(context, heal_ref_img, interval=True)
                        if common._hif_stopping(context):
                            return "stopped"
                self._heal_stage_label = "离店前"
                if not self._heal_before_customization(context):
                    if common._hif_stopping(context):
                        return "stopped"
                    if self._hand_back(context, "离店前回体", "未确认回体后返回商店，不点击「終了」"):
                        return "handed_back"
                    return "failed"
            if common._hif_stopping(context):
                return "stopped"
            exit_image = image
            controller = getattr(getattr(context, "tasker", None), "controller", None)
            if _is_image_array(image) and callable(getattr(controller, "post_screencap", None)):
                exit_image = common._hif_nonbattle_screencap(context)
                if common._hif_stopping(context):
                    return "stopped"
            if consult._comment_bubble_present(exit_image):
                if not consult._dismiss_comment_bubble(context, image=exit_image, interval=True):
                    return "stopped" if common._hif_stopping(context) else "unknown"
            _log_debug(
                f"HIF技能卡定制: 处理结束，已完成={sorted(self.done_cards)}，"
                f"未完成={self.skipped_cards} → 点終了退出 @ {self.TERMINATE_POS}"
            )
            if getattr(self, "_customization_disabled", False) and not self.done_cards and not self.skipped_cards:
                logger.info("HIF中场商店: 已关闭技能卡定制，点击「終了」退出")
            else:
                summary_parts = []
                if self.done_cards:
                    summary_parts.append(f"已完成：{'、'.join(sorted(self.done_cards))}")
                if self.skipped_cards:
                    skipped_desc = "；".join(
                        f"「{name}」{_format_skip_reason_for_log(reason)}" if reason else f"「{name}」"
                        for name, reason in self.skipped_cards.items()
                    )
                    summary_parts.append(f"未完成：{skipped_desc}")
                summary_text = "；".join(summary_parts) if summary_parts else "无待定制项"
                logger.info(f"HIF技能卡定制: 处理结束（{summary_text}），点击「終了」退出")
            self._click(context, self.TERMINATE_POS)
            return "exit"
        left = self._read_left(context, image, self.MAIN_LEFT_ROI)
        if left is None:
            # 入口点击后的过渡可能跨帧；只在选卡页枚数可读时推进。
            shop = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
            if not (shop and shop.hit) and self._read_left(context, image, self.SELECT_LEFT_ROI) is not None:
                self._reset_select_scroll(clear_rewind=True)
                return "enter"
            return "unknown"
        if not getattr(self, "_stamina_max_sampled", False):
            self._stamina_max_sampled = True
            maybe_sample_stamina_max(context, image, STAMINA_INTERVAL_SHOP_ROI)
        if left >= 0:
            logger.debug(f"HIF技能卡定制: 主界面 可选{left}张")
        if left > 0:
            logger.debug(f"HIF技能卡定制: 主界面 点スキルカードカスタマイズ @ {self.CUSTOMIZE_POS}")
            self._click(context, self.CUSTOMIZE_POS, delay=1.0)   # 点绿钮后等选卡界面过渡稳定
            if not common.wait_running(context, 0.5):
                return "stopped"
            image = common._hif_nonbattle_screencap(context)
            shop = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
            if shop and shop.hit:
                logger.debug("HIF技能卡定制: 点击后仍在商店页，等待并重试自定义入口")
                return "unknown"
            if self._read_left(context, image, self.SELECT_LEFT_ROI) is not None:
                self._reset_select_scroll(clear_rewind=True)
                return "enter"
            logger.debug("HIF技能卡定制: 尚未确认选卡页，等待页面稳定")
            return "unknown"
        return self._refresh_custom_shop(context, image)

    @staticmethod
    def _slot_label(index: int) -> str:
        return f"第{index + 1}格（第{index // 4 + 1}行第{index % 4 + 1}列）"

    def _save_unconfirmed_slot(self, context: Context) -> None:
        """跳过前保存当前现场，避免保存十秒等待前的旧截图。"""
        if common._hif_stopping(context):
            return
        try:
            image = context.tasker.controller.post_screencap().wait().get()
            if common._hif_stopping(context):
                return
            folder = os.path.join(common.BASE_DIR, "debug", "custom", "hif_custom_unconfirmed")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"{time.time_ns()}-slot-{self._try_idx + 1}.png")
            if cv2 is None or image is None or not cv2.imwrite(path, image):
                logger.warning(f"HIF技能卡定制: {self._slot_label(self._try_idx)}未确认现场截图保存失败")
                return
            _log_debug(f"HIF技能卡定制未确认截图: 候选={self._slot_label(self._try_idx)}, OCR=[{self._last_card_name_ocr}], 路径={path}")
        except Exception as exc:  # 截图失败不能阻止继续扫描其他候选。
            logger.warning(f"HIF技能卡定制: {self._slot_label(self._try_idx)}保存现场截图异常：{exc}")

    def _handle_select(self, context: Context, image) -> str:
        """选卡界面(B)：确认后选卡/进入定制/返回；未确认跳过当前格，取消时停止。"""
        # 已选中某卡 → OCR 顶部卡名：当前列表中先处理任意尚未完成的目标卡。
        if self._card_selected:
            self._last_card_name_ocr = ""
            status, card = self._wait_selected_card(context, image)
            if status == "stopped":
                return "stopped"
            if status != "ready" or card is None:
                reason = f"{self._slot_label(self._try_idx)}多次复核仍未能确认卡名，已跳过该格"
                self._unconfirmed_slots.append(self._try_idx)
                logger.warning(f"HIF技能卡定制: {reason}，继续扫描其他候选")
                self._save_unconfirmed_slot(context)
                if common._hif_stopping(context):
                    return "stopped"
                return self._advance_select_candidate(context, image, reason)
            if card in self._queue[self._queue_idx:]:
                if card != self._cur_card:
                    found_idx = self._queue.index(card, self._queue_idx)
                    self._queue[self._queue_idx], self._queue[found_idx] = (
                        self._queue[found_idx], self._queue[self._queue_idx]
                    )
                    self._cur_card = card
                    self._card_custom_click = 0
                    logger.debug(f"HIF技能卡定制: 当前列表先处理「{card}」，其余目标保留待处理")
                # 反复点カスタマイズ无效(该卡已到上限/Pポイント不足) → 跳过该卡,换成队列下一张
                if self._card_custom_click >= self.MAX_CUSTOM_CLICK:
                    _log_debug(f"HIF技能卡定制: 目标卡「{card}」多次点击「カスタマイズ」未进入，跳过该卡")
                    self._card_selected = False
                    self._try_idx = 0
                    if self._select_list_offset > 0:
                        self._select_needs_rewind = True
                    self._reset_select_scroll()
                    self._advance_queue(reason="多次点击「カスタマイズ」未进入（可能已达定制上限或 P 点不足）")
                    return "pick"
                self._card_selected = False
                self._try_idx = 0
                if self._select_list_offset > 0:
                    self._select_needs_rewind = True
                self._reset_select_scroll()
                self._ocr_none = 0
                self._unmatched_card_name = ""
                self._menu_attempt = 0
                self._card_custom_click += 1
                _log_debug(
                    f"HIF技能卡定制: 找到待定制目标卡「{card}」(队列{self._queue_idx}) "
                    f"→ 点カスタマイズ进入详情(尝试{self._card_custom_click}/{self.MAX_CUSTOM_CLICK}) @ {self.DO_CUSTOMIZE_POS}"
                )
                logger.info(f"HIF技能卡定制: 找到目标卡「{card}」，进入定制详情")
                self._click(context, self.DO_CUSTOMIZE_POS)
                return "detail"
            self._ocr_none = 0
            if card in self.done_cards:
                logger.info(f"HIF技能卡定制: {self._slot_label(self._try_idx)}「{card}」已完成，跳过，不重复定制")
                return self._advance_select_candidate(context, image, f"「{card}」已完成，跳过")
            reason = f"识别到非目标卡「{card}」"
            return self._advance_select_candidate(context, image, reason)
        # 未选中：队列空了全部完成，或读枚数
        if self._done_all:
            logger.debug("HIF技能卡定制: 目标卡处理结束 → 点<<もどる回主界面")
            self._reset_select_scroll(clear_rewind=True)
            self._click(context, self.BACK_POS)
            return "back"
        left = self._read_left(context, image, self.SELECT_LEFT_ROI)
        if left is not None and left <= 0:
            logger.debug("HIF技能卡定制: 选卡界面 可选0张 → 点<<もどる")
            self._reset_select_scroll(clear_rewind=True)
            self._click(context, self.BACK_POS)
            return "back"
        if self._select_needs_rewind:
            if not self._rewind_select_top(context):
                if common._hif_stopping(context):
                    return "stopped"
                return self._finish_select_scan(context)
            fresh = self._select_list_image(context)
            if fresh is not None:
                image = fresh
        self._reset_select_scroll(clear_rewind=True)
        self._try_idx = self._next_selectable_card(image, 0, context=context)
        if self._try_idx >= len(self.CARD_GRID):
            return self._scroll_to_next_select_slot(context, image, "首屏无可选卡")
        self._select_active_pos = self.CARD_GRID[self._try_idx]
        self._card_selected = True
        self._unmatched_card_name = ""
        self._click(context, self._select_active_pos, delay=1.0)   # 点卡后留足详情弹出时间
        logger.debug(f"HIF技能卡定制: 点{self._slot_label(self._try_idx)} @ {self._select_active_pos}")
        return "pick"

    def _slot_center(self, index: int) -> Optional[tuple[int, int]]:
        if self._select_active_pos is not None and index == self._try_idx:
            return self._select_active_pos
        if 0 <= index < len(self.SELECT_CELL_CENTERS):
            return self.SELECT_CELL_CENTERS[index]
        return None

    def _customized_badge_centers(self, context: Optional[Context], image) -> list[tuple[float, float]]:
        """单次 OCR 读取当前可视网格内所有 カスタマイズ済 徽标中心，命中格直接跳过。"""
        if context is None or image is None or common._hif_stopping(context) or not callable(getattr(context, "run_recognition", None)):
            return []
        results = ui_ops.read_ocr_results(
            context,
            image,
            self.SELECT_CUSTOMIZED_BADGE_ROI,
            self.SELECT_CUSTOMIZED_BADGE_EXPECTED,
            log_label="HIF技能卡定制",
        )
        centers = []
        for row in results:
            score = getattr(row, "score", None)
            if score is not None and float(score) < 0.85:
                continue
            norm = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(getattr(row, "text", "") or "")))
            if norm != self.SELECT_CUSTOMIZED_BADGE_EXPECTED:
                continue
            box = common.coerce_box4(getattr(row, "box", None), require_positive=True)
            if box is not None:
                centers.append((box[0] + box[2] / 2.0, box[1] + box[3] / 2.0))
        return centers

    @classmethod
    def _pos_has_customized_badge(cls, pos: tuple[int, int], badge_centers: list[tuple[float, float]]) -> bool:
        if not badge_centers:
            return False
        x, y = pos
        half = cls.SELECT_TILE_HALF
        return any(abs(cx - x) <= half and abs(cy - y) <= half for cx, cy in badge_centers)

    @classmethod
    def _select_cell_selectable(cls, image, pos: tuple[int, int], badge_centers: list[tuple[float, float]]) -> bool:
        """过滤已定制(カスタマイズ済)、空位与暗幕不可选卡（统一 720p 归一化；非 9:16 保守放行点击+OCR）。"""
        if cls._pos_has_customized_badge(pos, badge_centers):
            return False
        x, y = int(pos[0]), int(pos[1])
        if _is_image_array(image):
            frame = common.normalized_image(image)
            if frame is None:
                return True
            if common._hif_empty_card_cell(frame, pos, 8):
                return False
            half = cls.SELECT_TILE_HALF
            return not common.deck_card_disabled(frame, [x - half, y - half, half * 2, half * 2])
        shape = getattr(image, "shape", ())
        if len(shape) != 3 or shape[0] < 1000 or shape[1] < 700:
            return True
        region = image[y - 32:y + 32, x - 32:x + 32]
        if getattr(region, "size", 0) == 0:
            return True
        bright_ratio = float((region.max(axis=2) > 180).mean())
        return bright_ratio >= cls.DISABLED_CARD_BRIGHT_RATIO or float(region.mean()) >= 155

    def _select_list_image(self, context: Context):
        try:
            image = common._hif_nonbattle_screencap(context)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF技能卡定制: 获取选卡列表截图异常：{exc}")
            return None
        return common.normalized_image(image)

    def _settled_select_image(self, context: Context):
        deadline = time.monotonic() + self.SELECT_SCROLL_SETTLE_TIMEOUT
        last = None
        while time.monotonic() < deadline:
            if common._hif_stopping(context):
                return None
            if not common.wait_running(context, self.SELECT_CONFIRM_POLL):
                return None
            image = self._select_list_image(context)
            if image is None:
                return None
            if last is not None and common._hif_list_still(last, image, self.SELECT_LIST_VIEW):
                return image
            last = image
        return last

    def _swipe_select_list(self, context: Context, direction: int = 1) -> bool:
        if common._hif_stopping(context):
            return False
        start, end = self.SELECT_SWIPE_SPAN if direction > 0 else self.SELECT_SWIPE_SPAN[::-1]
        return common.swipe_running(
            context,
            self.SELECT_SWIPE_X,
            start,
            self.SELECT_SWIPE_X,
            end,
            self.SELECT_SWIPE_DURATION,
            end_hold=self.SELECT_SWIPE_END_HOLD,
        )

    def _rewind_select_top(self, context: Optional[Context]) -> bool:
        """从详情页返回列表时若此前曾向下滚动，有界上滑回顶至画面静止，避免首屏角框校验错位。"""
        if not self._select_needs_rewind:
            return True
        self._select_needs_rewind = False
        if context is None or common._hif_stopping(context):
            return False
        for _ in range(self.SELECT_MAX_SCROLLS + 2):
            if common._hif_stopping(context):
                return False
            before = self._select_list_image(context)
            if before is None or not self._swipe_select_list(context, -1):
                return False
            after = self._settled_select_image(context)
            if after is not None and common._hif_list_still(before, after, self.SELECT_LIST_VIEW):
                logger.debug("HIF技能卡定制: 已滑回选卡列表顶部，按首屏重新扫描")
                return True
        logger.warning("HIF技能卡定制: 未能确认选卡列表回到顶部，保守结束本轮扫描")
        return False

    def _scroll_select_list(self, context: Context, direction: int = 1) -> Optional[int]:
        if common._hif_stopping(context):
            return None
        before = self._select_list_image(context)
        if before is None:
            return None
        if not self._swipe_select_list(context, direction):
            logger.warning("HIF技能卡定制: 选卡列表滑动失败，停止继续滚动")
            return None
        after = self._settled_select_image(context)
        delta = common._hif_list_scroll_shift(
            before, after, direction, self.SELECT_LIST_VIEW,
            self.SELECT_SHIFT_TEMPLATE_HEIGHT, self.SELECT_SHIFT_OVERLAP_SCORE,
        )
        if delta is None:
            logger.warning("HIF技能卡定制: 无法确认选卡列表滚动位移，停止滚动以免点错格位")
            return None
        if delta > 0:
            self._select_list_offset += delta
            self._select_scrolls += 1
            self._select_last_page_image = after
        logger.debug(f"HIF技能卡定制: 选卡列表下滑，实测位移={delta}，当前偏移={self._select_list_offset}")
        return delta

    def _visible_select_rows(self) -> list[tuple[int, int]]:
        low, high = self.SELECT_ROW_CLICK_RANGE
        rows = []
        for row in range(self.SELECT_MAX_ROWS):
            y = round(self.SELECT_ROW_CENTER_Y0 + row * self.SELECT_ROW_PITCH) - self._select_list_offset
            if low <= y <= high:
                rows.append((row, y))
        return rows

    def _can_scroll_select_list(self, context: Optional[Context], image) -> bool:
        if self._select_reached_end or context is None or common._hif_stopping(context) or not _is_image_array(image):
            return False
        frame = common.normalized_image(image)
        if frame is None or cv2 is None:
            return False
        if self._select_list_offset == 0 and common._hif_empty_card_cell(frame, self.CARD_GRID[-1], 8):
            return False
        return self._select_scrolls < self.SELECT_MAX_SCROLLS

    def _scroll_to_next_select_slot(self, context: Optional[Context], image, reason: str) -> str:
        """首屏 12 格扫完后向下滚动扫描 >12 张卡；到底或不可滚动时结束扫描返回主界面。"""
        if not self._can_scroll_select_list(context, image):
            return self._finish_select_scan(context)
        while self._select_scrolls < self.SELECT_MAX_SCROLLS:
            if common._hif_stopping(context):
                return "stopped"
            delta = self._scroll_select_list(context, 1)
            if common._hif_stopping(context):
                return "stopped"
            if not delta:
                break
            page_img = self._select_last_page_image
            if page_img is None:
                break
            badge_centers = self._customized_badge_centers(context, page_img)
            visible_rows = self._visible_select_rows()
            new_slots = []
            saw_empty_tail = False
            for row, y in visible_rows:
                if row in self._select_scanned_rows:
                    continue
                self._select_scanned_rows.add(row)
                for col, x in enumerate(self.SELECT_COLUMN_X):
                    pos = (x, y)
                    if common._hif_empty_card_cell(page_img, pos, 8):
                        saw_empty_tail = True
                        continue
                    if self._select_cell_selectable(page_img, pos, badge_centers):
                        new_slots.append((row * 4 + col, pos))
                    else:
                        logger.debug(f"HIF技能卡定制: 跳过滚动区不可选/已定制候选 {self._slot_label(row * 4 + col)}")
            if saw_empty_tail:
                self._select_reached_end = True
            if new_slots:
                self._select_pending_slots = new_slots[1:]
                self._try_idx, self._select_active_pos = new_slots[0]
                self._card_selected = True
                if not common.wait_running(context, 0.4):
                    return "stopped"
                self._click(context, self._select_active_pos)
                logger.debug(
                    f"HIF技能卡定制: {reason}, 下滑后点下一候选{self._slot_label(self._try_idx)} @ {self._select_active_pos}"
                )
                return "pick"
            if saw_empty_tail:
                break
        return self._finish_select_scan(context)

    def _advance_select_candidate(self, context: Context, image, reason: str) -> str:
        self._unmatched_card_name = ""
        if self._select_pending_slots:
            self._try_idx, self._select_active_pos = self._select_pending_slots.pop(0)
            if not common.wait_running(context, 0.4):
                return "stopped"
            self._click(context, self._select_active_pos)
            logger.debug(f"HIF技能卡定制: {reason}, 点下一候选{self._slot_label(self._try_idx)} @ {self._select_active_pos}")
            return "pick"
        if self._select_list_offset > 0:
            return self._scroll_to_next_select_slot(context, image, reason)
        self._try_idx = self._next_selectable_card(image, self._try_idx + 1, context=context)
        if self._try_idx >= len(self.CARD_GRID):
            return self._scroll_to_next_select_slot(context, image, reason)
        self._select_active_pos = self.CARD_GRID[self._try_idx]
        if not common.wait_running(context, 0.4):
            return "stopped"
        self._click(context, self._select_active_pos)
        logger.debug(f"HIF技能卡定制: {reason}, 点下一候选{self._slot_label(self._try_idx)} @ {self._select_active_pos}")
        return "pick"

    @staticmethod
    def _selected_card_pos(image, pos: tuple[int, int]) -> bool:
        """四个橙色角框必须都在指定卡格中心（720p 归一、支持 ±3px 纵向漂移搜索、抗 0.80x 轻暗并拒绝全橙平帧）。"""
        from extensions.hif import ui_vision
        frame = ui_vision.normalize_720p(image)
        if frame is None:
            return False
        if ui_vision.is_flat_transition_frame(frame):
            frame_med = np.median(ui_vision._subsample_bgr(frame).reshape(-1, 3), axis=0).astype(np.int32)
            fb, fg, fr = int(frame_med[0]), int(frame_med[1]), int(frame_med[2])
            if fr >= 195 and 80 <= fg <= 195 and fb <= 125 and (fr - fg) >= 45 and (fr - fb) >= 85 and (fg - fb) >= 20:
                return False
        x, y = int(pos[0]), int(pos[1])
        # 2026-10-11 八张选卡页：当前格四角橙色占比0.701～0.948，其他格为0；允许 ±3px 纵向偏移抗滚屏累积误差。
        for bx, by in ((x - 66, y - 70), (x + 30, y - 70), (x - 66, y + 63), (x + 30, y + 63)):
            if bx < 0 or bx + 36 > ui_vision.FRAME_WIDTH:
                return False
            matched = False
            for dy in (0, -1, 1, -2, 2, -3, 3):
                yy = by + dy
                if yy < 0 or yy + 8 > ui_vision.FRAME_HEIGHT:
                    continue
                region = frame[yy : yy + 8, bx : bx + 36, :3].astype(np.int32)
                b, g, r = region[..., 0], region[..., 1], region[..., 2]
                orange = (
                    (r >= 195)
                    & (g >= 80)
                    & (g <= 195)
                    & (b <= 125)
                    & ((r - g) >= 45)
                    & ((r - b) >= 85)
                    & ((g - b) >= 20)
                )
                if float(orange.mean()) >= 0.5:
                    matched = True
                    break
            if not matched:
                return False
        return True

    def _selected_card_slot(self, image, index: int) -> bool:
        """四个橙色角框必须都在当前格；不是卡面内的橙色图案。"""
        pos = self._slot_center(index)
        if pos is None:
            return False
        return self._selected_card_pos(image, pos)

    def _selection_state(self, context: Context, image) -> str:
        """选中状态独立于详情/卡名；没有明确证据时返回 unknown。"""
        if self._selected_card_slot(image, self._try_idx):
            return "selected"
        if self._select_list_offset == 0:
            if any(self._selected_card_slot(image, index) for index in range(len(self.CARD_GRID)) if index != self._try_idx):
                return "unselected"
        else:
            active_pos = self._slot_center(self._try_idx)
            visible_positions = [(x, y) for _, y in self._visible_select_rows() for x in self.SELECT_COLUMN_X]
            if any(pos != active_pos and self._selected_card_pos(image, pos) for pos in visible_positions):
                return "unselected"
        result = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR", "roi": [40, 275, 640, 85],
                "expected": r"カスタマイズするスキルカードを[1１]つ選んでください",
            }},
        )
        return "unselected" if result and result.hit else "unknown"

    def _wait_selected_card(self, context: Context, image) -> tuple:
        """两段各五秒观察；已选中不补点，仅连续确认未选中才重试一次。"""
        selected_seen = False
        for attempt in range(2):
            deadline = time.monotonic() + self.SELECT_CONFIRM_TIMEOUT
            last_card, stable = None, 0
            while not context.tasker.stopping:
                card = None
                selected = self._selected_card_slot(image, self._try_idx)
                selected_seen = selected_seen or selected
                if selected:
                    card = self._match_card_name(context, image)
                if context.tasker.stopping:
                    return "stopped", None
                stable = stable + 1 if card is not None and card == last_card else (1 if card is not None else 0)
                last_card = card
                if stable >= 2:
                    logger.debug(f"HIF技能卡定制: {self._slot_label(self._try_idx)}选中角框已确认，卡名「{card}」连续两帧稳定")
                    return "ready", card
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if not common.wait_running(context, min(self.SELECT_CONFIRM_POLL, remaining)):
                    return "stopped", None
                image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return "stopped", None
            if attempt == 0:
                self._save_unconfirmed_slot(context)
                if common._hif_stopping(context):
                    return "stopped", None
                if selected_seen:
                    logger.debug(f"HIF技能卡定制: {self._slot_label(self._try_idx)}已选中，继续复核卡名，不重复点击")
                    continue
                first_state = self._selection_state(context, image)
                if common._hif_stopping(context):
                    return "stopped", None
                if not common.wait_running(context, self.SELECT_CONFIRM_POLL):
                    return "stopped", None
                image = common._hif_nonbattle_screencap(context)
                if context.tasker.stopping:
                    return "stopped", None
                second_state = self._selection_state(context, image)
                if first_state == second_state == "unselected":
                    retry_pos = self._slot_center(self._try_idx)
                    if retry_pos is not None:
                        _log_debug(f"HIF技能卡定制: {self._slot_label(self._try_idx)}连续两帧确认未选中，补点当前格一次")
                        self._click(context, retry_pos, delay=self.SELECT_CONFIRM_POLL)
                        if context.tasker.stopping:
                            return "stopped", None
                        image = common._hif_nonbattle_screencap(context)
                else:
                    logger.debug(f"HIF技能卡定制: {self._slot_label(self._try_idx)}选中状态={first_state}/{second_state}，继续观察，不补点")
        return "failed", None

    def _next_selectable_card(self, image, start: int, *, context: Optional[Context] = None) -> int:
        """跳过已定制(カスタマイズ済)、空位与暗幕不可选卡；首屏复用已定制徽标缓存。"""
        if context is None:
            badge_centers = []
        elif self._select_page0_badges is not None and self._select_page0_badges_ctx is context:
            badge_centers = self._select_page0_badges
        else:
            badge_centers = self._customized_badge_centers(context, image)
            if self._select_list_offset == 0:
                self._select_page0_badges = badge_centers
                self._select_page0_badges_ctx = context
        shape = getattr(image, "shape", ())
        has_frame = len(shape) == 3 and shape[0] >= 1000 and shape[1] >= 700
        if not has_frame and not badge_centers:
            return start
        skipped = []
        for index in range(start, len(self.CARD_GRID)):
            pos = self.CARD_GRID[index]
            if self._select_cell_selectable(image, pos, badge_centers):
                if skipped:
                    logger.debug(f"HIF技能卡定制: 跳过灰态/已定制候选 {[self._slot_label(i) for i in skipped]}")
                return index
            skipped.append(index)
        if skipped:
            logger.debug(f"HIF技能卡定制: 跳过灰态/已定制候选 {[self._slot_label(i) for i in skipped]}，后续无可选卡")
        return len(self.CARD_GRID)

    def _finish_select_scan(self, context: Context) -> str:
        """本批次已无可处理候选，返回商店主界面。"""
        self._card_selected = False
        self._try_idx = 0
        self._reset_select_scroll(clear_rewind=True)
        missing = self._queue[self._queue_idx:]
        reason = "当前列表未找到可定制目标"
        if self._unconfirmed_slots:
            slots_text = "、".join(self._slot_label(index) for index in self._unconfirmed_slots)
            reason += f"（{slots_text}有界复核后仍未确认，已跳过）"
        self.skipped_cards.update({name: reason for name in missing})
        self._queue_idx = len(self._queue)
        self._cur_card = None
        self._done_all = True
        missing_text = "、".join(missing) if missing else "无"
        logger.info(f"HIF技能卡定制: 当前列表没有可定制的目标卡（{missing_text}），返回商店")
        self._click(context, self.BACK_POS)
        return "back"

    def _match_card_name(self, context: Context, image) -> Optional[str]:
        """识别已选目标或完整目录卡名；无法确定时返回 None，供上层重试。"""
        if not self.custom_cards:
            return None
        keys = self.custom_cards
        text = ""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": self.NAME_ROI,
                        "expected": self.OCR_ALL,  # 读取完整标题，不能用目标卡名过滤掉非目标文字。
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF技能卡定制: 卡名识别异常：{e}")
            reco = None
        if reco and reco.hit and reco.filtered_results:
            text = "".join(r.text for r in reco.filtered_results)
            self._last_card_name_ocr = text
            _log_debug(f"HIF技能卡定制: 卡名区域OCR读出=[{text}]")
            # 只忽略空白和全半角；保留强化标记+，完整相等才能认定卡名。
            normalized_text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
            catalog_card = self._catalog_card_names.get(normalized_text)
            if catalog_card and catalog_card not in self.custom_cards:
                return catalog_card
            for card in keys:
                normalized_name = re.sub(r"\s+", "", unicodedata.normalize("NFKC", card))
                if normalized_name == normalized_text:
                    return card
        # 完整卡名未确认时等待或跳过，不使用卡面猜测。
        return None

    @staticmethod
    def _success_text_key(text: str) -> str:
        """仅用于成功提示比对，将已证实的易混字符统一到同一形式。"""
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))
        return text.translate(str.maketrans({"ヘ": "へ", "ー": "一"}))

    def _confirm_completed(self, context: Context, image) -> bool:
        """白条仅辅助定位；必须读到当前卡的定制成功提示（720p 归一并防空切片 NaN 旁路）。"""
        try:
            if _is_image_array(image):
                from extensions.hif import ui_vision
                frame = ui_vision.normalize_720p(image)
                if frame is None:
                    return False
                band = frame[975:1050, 30:690, :3]
            else:
                band = image[975:1050, 30:690]
            if getattr(band, "size", 1) == 0:
                return False
            r, g, b = band[..., 2].astype(int), band[..., 1].astype(int), band[..., 0].astype(int)
            sat = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
            white = (r > 200) & (g > 200) & (b > 200) & (sat < 40)
            white_ratio = float(white.mean())
            if not math.isfinite(white_ratio) or white_ratio <= 0.6:
                return False
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR", "roi": [90, 960, 540, 130], "expected": r"[^\n]+",
                }},
            )
            # 长卡名会让成功提示换行；只合并气泡文字区，避开两侧闪光和背后的商店文字。
            results = []
            for result in reco.filtered_results if reco and reco.hit else []:
                raw_box = getattr(result, "box", None)
                if raw_box is not None:
                    box = common.coerce_box4(raw_box, require_positive=True)
                    if box is None or not (
                        90 <= box[0] + box[2] / 2 < 630 and 960 <= box[1] + box[3] / 2 < 1090
                    ):
                        continue
                    results.append((box, result))
                else:
                    results.append((None, result))
            results.sort(key=lambda item: (item[0][1], item[0][0]) if item[0] is not None else (0, 0))
            texts = [self._success_text_key(result.text) for _, result in results]
            card = self._success_text_key(self._cur_card)
            expected = self._success_text_key(f"{self._cur_card or ''}をカスタマイズしました")
            return bool(card and (expected in texts or "".join(texts) == expected))
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF技能卡定制: 检测完成提示异常：{e}")
            return False

    def _at_custom_limit(self, context: Context, image) -> bool:
        """只接受合計位置的明确上限文字，不能把菜单单项上限当作整卡完成。"""
        reco = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR", "roi": self.TOTAL_ROI, "expected": "カスタマイズ上限",
            }},
        )
        return bool(reco and reco.hit and any(
            "カスタマイズ上限" in re.sub(r"\s+", "", result.text or "") for result in reco.filtered_results
        ))

    def _all_options_at_custom_limit(self, context: Context, image) -> bool:
        """校验当前卡全部菜单选项齐变 カスタマイズ上限（末次定制触发整卡上限时的精确回执）。"""
        if not self._cur_card or not callable(getattr(context, "run_recognition", None)):
            return False
        cfg = self.custom_cards.get(self._cur_card) or {}
        option_count = cfg.get("option_count")
        if isinstance(option_count, int) and 2 <= option_count <= len(self.MENU_LIMIT_ROIS):
            indices = list(range(option_count))
        else:
            menu = cfg.get("menu") or []
            indices = sorted({item["index"] for item in menu if isinstance(item, dict) and isinstance(item.get("index"), int)})
        if not indices or any(idx < 0 or idx >= len(self.MENU_LIMIT_ROIS) for idx in indices):
            return False
        for idx in indices:
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "roi": self.MENU_LIMIT_ROIS[idx],
                            "expected": "カスタマイズ上限",
                        }
                    },
                )
            except Exception as exc:  # pylint: disable=broad-except
                _log_debug(f"HIF技能卡定制: 整卡上限回执 OCR 异常 col={idx} {exc!r}")
                logger.warning(f"HIF技能卡定制: 识别定制上限提示异常：{exc}")
                return False
            if not (
                reco
                and getattr(reco, "hit", False)
                and any(
                    "カスタマイズ上限" in re.sub(r"\s+", "", unicodedata.normalize("NFKC", r.text or ""))
                    for r in (getattr(reco, "filtered_results", None) or ())
                )
            ):
                return False
        return True

    @staticmethod
    def _confirmation_network_busy(context: Context, image) -> bool:
        """只确认通信弹窗或右下角 CONNECTING，不将商店残影视为提交结果。"""
        if not hasattr(context, "run_recognition"):
            return False
        if common._hif_network_dialog_possible(image):
            retry = context.run_recognition("ProduceHIF__ProduceNetworkRetry", image)
            if retry and retry.hit:
                return True
        reco = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR", "roi": [500, 1200, 220, 80], "expected": "CONNECTING",
            }},
        )
        return bool(reco and reco.hit and any(
            re.sub(r"\s+", "", result.text or "").upper() == "CONNECTING"
            for result in getattr(reco, "filtered_results", [])
        ))

    def _cur_card_custom_label(self) -> str:
        if not (self._cur_card and str(self._cur_card).strip()):
            return ""
        total_done = sum(
            v
            for v in (self._option_counts or {}).values()
            if isinstance(v, int) and not isinstance(v, bool) and v > 0
        )
        return common.format_card_log_label(
            self._cur_card,
            upgraded=True,
            customized=True,
            custom_count=total_done if total_done > 0 else None,
        )

    def _handle_execution_confirmation(self, context: Context, image) -> str:
        """正常确认10秒；通信等待最多30秒，恢复后重新确认，整体最多40秒。"""
        deadline = _hif_recovery.now() + 10.0
        wall_deadline = time.monotonic() + 40.0
        network_deadline = None
        paused = _hif_recovery.paused
        network_waiting = network_timeout = False
        success_frames = stable_frames = unchanged_frames = 0
        stable_total = None
        success_seen = False
        while not context.tasker.stopping:
            if time.monotonic() >= wall_deadline:
                network_timeout = True
                break
            if _hif_recovery.paused > paused:
                # 通信弹窗重试可能在原10秒预算即将耗尽时才出现。
                paused = _hif_recovery.paused
                network_deadline = network_deadline or time.monotonic() + 30.0
                network_waiting = True
            if self._confirmation_network_busy(context, image):
                if network_deadline is None:
                    network_deadline = time.monotonic() + 30.0
                if not network_waiting:
                    _log_debug("HIF技能卡定制: 通信处理中，只等待原提交结果，不重复执行")
                network_waiting = True
                success_frames = stable_frames = unchanged_frames = 0
                stable_total = None
                remaining = min(network_deadline, wall_deadline) - time.monotonic()
                if remaining <= 0:
                    network_timeout = True
                    break
                if not common.wait_running(context, min(0.5, remaining)):
                    return "stopped"
                image = common._hif_nonbattle_screencap(context, retry_limit=1)
                continue
            if network_waiting:
                deadline = _hif_recovery.now() + 10.0
                success_frames = stable_frames = unchanged_frames = 0
                stable_total = None
                network_waiting = False
                _log_debug("HIF技能卡定制: 通信恢复，重新等待原提交结果确认")
            success_frames = success_frames + 1 if self._confirm_completed(context, image) else 0
            if context.tasker.stopping:
                return "stopped"
            if success_frames >= 3 and not success_seen:
                success_seen = True
                self._confirm_pending_option()
                card_label = self._cur_card_custom_label()
                _log_debug(f"HIF技能卡定制: 「{card_label}」卡名及完成提示连续三帧确认")
                logger.info(f"HIF技能卡定制: 「{card_label}」定制成功")
                self._click(context, self.TAP_CENTER_POS)
                # 成功提示可能遮住合計；下一帧再判断剩余次数/上限。
                stable_frames = 0
            else:
                total = self._read_total(context, image)
                # 提交前只剩一次时末次定制触发整卡上限：合計标签消失且全部选项齐变 カスタマイズ上限，
                # 即使完成气泡未捕获也构成精确成功回执（其余选项的 0 不覆盖各自累计次数）。
                all_capped = (
                    total is None
                    and (self._last_total == 1 or success_seen)
                    and self._all_options_at_custom_limit(context, image)
                )
                exhausted = (
                    total == 0
                    or all_capped
                    or (success_seen and (
                        self._last_total == 1 or (total is None and self._at_custom_limit(context, image))
                    ))
                )
                observed = 0 if exhausted else total
                stable_frames = stable_frames + 1 if observed is not None and observed == stable_total else 1
                stable_total = observed
                if stable_frames >= 3 and observed is not None:
                    if context.tasker.stopping:
                        return "stopped"
                    if observed == 0:
                        if self._last_total is not None and observed < self._last_total:
                            self._confirm_pending_option()
                            if all_capped and not success_seen:
                                card_label = self._cur_card_custom_label()
                                _log_debug(f"HIF技能卡定制: 「{card_label}」末次定制全部选项齐变カスタマイズ上限")
                                logger.info(f"HIF技能卡定制: 「{card_label}」定制成功（已达可定制上限）")
                        if not self._option_counts:
                            return "execute"  # 尚未读逐项次数，不能把总次数耗尽当作目标完成。
                        return self._finish_custom_targets(context, "游戏总次数已耗尽")
                    if self._last_total is None:
                        return "execute"   # 提交前动画已稳定，现在才允许首次提交。
                    if observed < self._last_total:
                        self._confirm_pending_option()
                        card_label = self._cur_card_custom_label()
                        _log_debug(f"HIF技能卡定制: 「{card_label}」剩余次数 {self._last_total}→{observed}")
                        if not success_seen:
                            logger.info(f"HIF技能卡定制: 「{card_label}」定制成功（剩余可定制 {observed} 次）")
                        self._exec_stall = 0
                        return "execute"
                    unchanged_frames += 1
            if context.tasker.stopping:
                return "stopped"
            remaining = min(deadline - _hif_recovery.now(), wall_deadline - time.monotonic())
            if remaining <= 0:
                break
            if not common.wait_running(context, min(0.5, remaining)):
                return "stopped"
            image = common._hif_nonbattle_screencap(context, retry_limit=1)
        if context.tasker.stopping:
            return "stopped"
        if network_timeout:
            common._hif_failure(context, 'ProduceHIFCardCustomFlag', '定制通信等待', '等待网络或提交结果超时，不重复提交')
            return "failed"
        reason = "执行结果未确认"
        if unchanged_frames >= self.EXEC_STALL_LIMIT:
            reason += f"（剩余可定制 {stable_total} 次未变化，可能 P 点不足或无法继续定制）"
        if self._pending_option is not None:
            common._hif_failure(
                context,
                "ProduceHIFCardCustomFlag",
                "定制提交后",
                f"「{self._cur_card}」{reason}，不重复提交也不返回列表",
            )
            return "failed"
        logger.warning(f"HIF技能卡定制: 「{self._cur_card}」{reason}，返回列表")
        self._click(context, self.BACK_TO_LIST_POS)
        self._advance_queue(reason=reason)
        return "list"

    def _menu_available(self, context: Context, image, idx: int) -> Optional[int]:
        """逐项剩余次数；只有明确上限文字才返回0，未读到返回None。"""
        for roi, expected in ((self.MENU_LEFT_ROIS[idx], r"あと\s*\d+"),
                              (self.MENU_LIMIT_ROIS[idx], "カスタマイズ上限")):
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
                logger.warning(f"HIF技能卡定制: 识别定制项剩余次数异常：{e}")
                return None
            if not (reco and reco.hit and reco.filtered_results):
                continue
            for r in reco.filtered_results:
                text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", r.text or ""))
                if "カスタマイズ上限" in text:
                    return 0
                m = re.search(r"あと(\d+)", text)
                if m:
                    return int(m.group(1))
        return None

    def _read_custom_counts(self, context: Context, image) -> Optional[dict]:
        """逐项次数连续两帧一致才使用；OCR未知或上游与实机矛盾时不提交。"""
        menu = self.custom_cards[self._cur_card]["menu"]
        deadline = time.monotonic() + 5.0
        previous = None
        while not context.tasker.stopping:
            counts = {}
            for option in menu:
                if context.tasker.stopping:
                    return None
                remaining = self._menu_available(context, image, option["index"])
                if remaining is None or not 0 <= remaining <= option["max"]:
                    counts = None
                    break
                counts[option["id"]] = option["max"] - remaining
            if context.tasker.stopping:
                return None
            total = self._read_total(context, image)
            observed = (counts, total)
            if counts is not None and total is not None and observed == previous:
                self._last_total = total
                return {key: max(value, self._option_counts.get(key, 0)) for key, value in counts.items()}
            previous = observed
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0:
                return None
            if not common.wait_running(context, min(0.5, remaining_time)):
                return None
            image = common._hif_nonbattle_screencap(context)
        return None

    def _confirm_pending_option(self):
        if self._pending_option is not None:
            option_id = self._pending_option
            self._option_counts[option_id] = self._option_counts.get(option_id, 0) + 1
            self._pending_option = None

            _hif_recovery.pending = None

    def _finish_custom_targets(self, context: Context, reason="") -> str:
        menu = self.custom_cards.get(self._cur_card, {}).get("menu", [])
        missing = [f"{item['name']}={self._option_counts.get(item['id'], '?')}/{item['target']}"
                   for item in menu if self._option_counts.get(item['id'], -1) < item["target"]]
        if context.tasker.stopping:
            return "stopped"
        self._click(context, self.BACK_TO_LIST_POS)
        detail = reason + "；未完成目标: " + ", ".join(missing) if missing else ""
        self._advance_queue(completed=not missing, reason=detail)
        return "list"

    def _current_menu_items(self, context: Context) -> list:
        """返回面板已选定制项目在两列或三列菜单中的格位。"""
        if not self._cur_card:
            return []
        cfg = self.custom_cards.get(self._cur_card)
        if not cfg or not isinstance(cfg.get("menu"), list):
            return []
        return [tuple(item["pos"]) for item in cfg["menu"]]

    def _read_total(self, context: Context, image) -> Optional[int]:
        """读「合計あとN回」绿标签的剩余可加总次数；读不到返回 None。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {"recognition": "OCR", "roi": self.TOTAL_ROI, "expected": self.TOTAL_PAT}
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF技能卡定制: 识别总剩余定制次数异常：{e}")
            return None
        if not (reco and reco.hit and reco.filtered_results):
            return None
        for r in reco.filtered_results:
            m = re.search(r"あと(\d+)", r.text or "")
            if m:
                return int(m.group(1))
        return None

    def _resolve_custom_card_id(self, card_name: Optional[str]) -> Optional[int]:
        if not card_name:
            return None
        cfg = self.custom_cards.get(card_name)
        if isinstance(cfg, dict):
            cid = cfg.get("card_id")
            if isinstance(cid, int) and not isinstance(cid, bool) and cid > 0:
                return cid
        try:
            catalog = common.load_strategy_catalog()
        except Exception:  # pylint: disable=broad-except
            return None
        return catalog.card_id(card_name)

    def _record_current_card_custom(self) -> None:
        if not self._cur_card or not isinstance(self._option_counts, dict):
            return
        applied_options = {
            int(opt_id): int(cnt)
            for opt_id, cnt in self._option_counts.items()
            if not isinstance(opt_id, bool)
            and not isinstance(cnt, bool)
            and isinstance(opt_id, int)
            and isinstance(cnt, int)
            and opt_id > 0
            and cnt > 0
        }
        if not applied_options:
            return
        card_id = self._resolve_custom_card_id(self._cur_card)
        if card_id is None:
            return
        total_count = sum(applied_options.values())
        recorder = getattr(common, "record_task_card_custom", None)
        if callable(recorder):
            recorder(
                card_id,
                custom_count=total_count,
                option_counts=applied_options,
                source="interval",
            )

    def _advance_queue(self, *, completed: bool = False, reason: str = "") -> None:
        """记录当前卡结果后推进队列；前缀中的卡不再重复处理。"""
        if self._cur_card:
            self._record_current_card_custom()
            if completed:
                self.done_cards.add(self._cur_card)
                logger.info(f"HIF技能卡定制: 「{self._cur_card}」已完成")
            else:
                self.skipped_cards[self._cur_card] = reason
                logger.info(f"HIF技能卡定制: 「{self._cur_card}」未完成：{_format_skip_reason_for_log(reason)}")
        self._queue_idx += 1
        self._card_custom_click = 0   # 换新卡,重置点カスタマイズ计数
        self._total_none = 0
        if self._queue_idx >= len(self._queue):
            self._done_all = True
            self._cur_card = None
            logger.debug("HIF技能卡定制: 队列已全部处理完")
        else:
            self._cur_card = self._queue[self._queue_idx]
            logger.debug(f"HIF技能卡定制: 队列推进到下一张「{self._cur_card}」")
        self._menu_attempt = 0
        self._exec_stall = 0          # 换新卡,重置合計不减少计数
        self._last_total = None       # 换新卡,重置上次合計
        self._option_counts = {}
        self._pending_option = None

    def _handle_detail_execute(self, context: Context, image) -> str:
        """只补足逐项累计目标；轮换未达目标项，一次提交后等待确认。"""
        if context.tasker.stopping:
            return "stopped"
        menu_items = self._current_menu_items(context)
        if not menu_items:
            self._menu_attempt = 0
            _log_debug(f"HIF技能卡定制: 当前卡未勾选定制项 → 点一覧に戻る @ {self.BACK_TO_LIST_POS}")
            self._click(context, self.BACK_TO_LIST_POS)
            self._advance_queue(reason="当前卡未勾选定制项")
            return "list"
        total = self._read_total(context, image)
        if total is None:
            # 未提交前OCR缺失也只等待；零次数需连续两帧确认。
            self._last_total = None
            return "confirm"
        self._last_total = total
        counts = self._read_custom_counts(context, image)
        if context.tasker.stopping:
            return "stopped"
        if counts is None:
            self._click(context, self.BACK_TO_LIST_POS)
            self._advance_queue(reason="逐项定制次数未确认，不提交")
            return "list"
        self._option_counts = counts
        total = self._last_total
        menu = self.custom_cards[self._cur_card]["menu"]
        eligible = [index for index, item in enumerate(menu) if counts[item["id"]] < item["target"]]
        if not eligible or total == 0:
            return self._finish_custom_targets(context, "游戏总次数已耗尽" if total == 0 else "")
        chosen = next((index % len(menu) for index in range(self._menu_attempt, self._menu_attempt + len(menu))
                       if index % len(menu) in eligible))
        self._menu_attempt = chosen + 1
        pos = menu_items[chosen]
        option = self.custom_cards[self._cur_card]["menu"][chosen]
        total_str = str(total) if total is not None else "?"
        _log_debug(
            f"HIF技能卡定制: 「{self._cur_card}」合計剩余{total_str}次 "
            f"→ 选择「{option['name']}」(ID={option['id']}, 累计{counts[option['id']]}/{option['target']}) "
            f"@ {pos} → 点実行する @ {self.EXEC_POS}"
        )
        logger.info(
            f"HIF技能卡定制: 定制「{self._cur_card}」→「{option['name']}」"
            f"（当前已完成 {counts[option['id']]}/{option['target']}，剩余可定制 {total_str} 次）"
        )
        self._click(context, pos)
        if context.tasker.stopping:
            return "stopped"
        self._pending_option = option["id"]
        _hif_recovery.pending = f'定制:{self._cur_card}:{option["id"]}'
        self._click(context, self.EXEC_POS)
        logger.debug(f"HIF技能卡定制: 「{self._cur_card}」已提交，进入等待确认，提交前剩余{total}次")
        return "confirm"

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        """按显式 stage 状态机推进技能卡定制（主界面 → 选卡 → 待执行 → 确认），避免跨界面误判。"""
        _hif_recovery.bind(argv)
        if common._hif_stopping(context):
            return True
        logger.debug("HIF技能卡定制: CardCustomAuto.run 已调用, 开始构建队列")
        try:
            return self._run_inner(context, argv)
        except Exception as e:  # pylint: disable=broad-except
            _log_debug(f"HIF技能卡定制: 执行异常详情：{e!r}\n{traceback.format_exc()}")
            logger.warning(f"HIF技能卡定制: 执行过程发生异常：{e}")
            return self._skip_customization(context, f"定制过程发生异常（{e}）")

    def _skip_customization(self, context, reason) -> bool:
        """Skip only from a confirmed shop, without an unresolved submission."""
        if common._hif_stopping(context):
            return True
        if _hif_recovery.pending or getattr(self, '_pending_option', None) is not None:
            return common._hif_failure(context, 'ProduceHIFCardCustomFlag', '定制/回体恢复', reason + '；提交结果待确认')
        def shop(frame):
            flag = context.run_recognition('ProduceHIF__ProduceHIFCardCustomFlag', frame)
            return bool(flag and flag.hit and not self._heal_dialog_visible(context, frame))
        if not common._hif_observe_result(context, shop):
            return self._hand_back(context, '定制/回体恢复', reason + '；商店未确认')
        if common._hif_stopping(context):
            return True
        controller = getattr(getattr(context, "tasker", None), "controller", None)
        if callable(getattr(controller, "post_screencap", None)):
            exit_image = common._hif_nonbattle_screencap(context)
            if common._hif_stopping(context):
                return True
            consult = ProduceHIF__ProduceHIFConsultAuto()
            if consult._comment_bubble_present(exit_image):
                if not consult._dismiss_comment_bubble(context, image=exit_image, interval=True):
                    if common._hif_stopping(context):
                        return True
                    return self._hand_back(
                        context, '商店退出', reason + '；评论气泡未关闭，不盲点「終了」', still_there=shop
                    )
                if common._hif_stopping(context):
                    return True
        logger.warning(f"HIF中场商店: 异常恢复后已回到商店，跳过剩余定制及购饮（{reason}）")
        self._click(context, self.TERMINATE_POS)
        if common._hif_stopping(context):
            return True
        if common._hif_observe_result(context, lambda frame: bool(common._hif_safe_scene(
                context, frame, exclude=('ProduceHIFCardCustomFlag', 'ProduceHIFConsultShopFlag')))):
            return True
        # 商店仍在时不交回入口，避免重新进入定制流程；离开后出现其他已知场景即继续。
        return self._hand_back(context, '商店退出', '未确认退出，不重复结束点击', still_there=shop)

    def _wait_custom_page(self, context: Context, stage: str) -> bool:
        """返回点击后只观察；连续确认目标页面，才允许下一阶段操作。"""
        def visible(image):
            shop = context.run_recognition("ProduceHIF__ProduceHIFCardCustomFlag", image)
            if stage == "main":
                return bool(shop and shop.hit and not self._heal_dialog_visible(context, image))
            if shop and shop.hit:
                return False
            # 选卡页正常保留当前卡的详情与定制菜单。以底部「もどる」和枚数确认列表，
            # 不能把顶部菜单当成弹窗，也不能用会读到同一枚数的合計 ROI 排除列表。
            back = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR", "roi": [90, 1120, 270, 90], "expected": "もどる",
                }},
            )
            return bool(back and back.hit and self._read_left(context, image, self.SELECT_LEFT_ROI) is not None)

        return common._hif_observe_result(context, visible)

    def _custom_page_lost(self, context: Context, stage: str) -> bool:
        """返回点击后未确认目标页：只读宽限后交回入口（结束本动作）；定制结果待确认时停止。"""
        if common._hif_stopping(context):
            return True
        return self._hand_back(context, '返回商店' if stage == 'main' else '返回列表', '未确认返回，不继续选卡、购饮或结束点击')

    def _hand_back(self, context: Context, stage: str, reason: str, still_there=None) -> bool:
        """定制商店内的超时统一走宽限；交回入口后重新进入商店时跳过一次定制前回血，避免重复消耗P点。"""
        if not common._hif_timeout(context, 'ProduceHIFCardCustomFlag', stage, reason, still_there=still_there):
            return False
        type(self)._skip_heal_until = time.monotonic() + self.REENTRY_HEAL_SKIP_SECONDS
        return True

    def _run_inner(self, context: Context, argv: CustomAction.RunArg) -> bool:
        self._shop_consumption_stopped = False
        self._stamina_max_sampled = False
        self._reset_select_scroll(clear_rewind=True)
        self._heal_entry_health = None
        self._heal_entry_points = None
        if time.monotonic() < type(self)._skip_heal_until:
            type(self)._skip_heal_until = 0.0
            logger.info("HIF中场回体: 恢复后重新进入商店，跳过本次定制前回体以防重复消耗 P 点")
        else:
            if not common._hif_stopping(context) and self._heal_enabled(context):
                controller = getattr(getattr(context, "tasker", None), "controller", None)
                if callable(getattr(controller, "post_screencap", None)):
                    pre_heal_img = common._hif_nonbattle_screencap(context)
                    if _is_image_array(pre_heal_img):
                        self._heal_entry_health = read_hud_stamina(context, pre_heal_img, STAMINA_INTERVAL_SHOP_ROI)
                        if not self._is_full_health(self._heal_entry_health):
                            self._heal_entry_points = ProduceHIF__ProduceHIFConsultAuto()._wait_shop_points(
                                context, pre_heal_img, interval=True
                            )
            self._heal_stage_label = "定制前"
            if not self._heal_before_customization(context):
                return self._skip_customization(context, '中场回体后商店未恢复')
        stage, step, unknown = "main", 0, 0
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        self._load_custom_cards(profession)
        # 面板文件只保留已导入卡；每张卡的 menu 只含已勾选的定制项目。
        enabled = self._customization_enabled(context)
        self._customization_disabled = not enabled
        self._unconfirmed_slots = []
        self._queue = list(self.custom_cards) if enabled else []
        if not enabled:
            logger.info("HIF技能卡定制: 已关闭技能卡定制，跳过定制")
        self._queue = self._queue[: self.MAX_CARDS]   # 一次育成最多6张,再多钱不够
        self._queue_idx = 0
        self.done_cards.clear()
        self.skipped_cards.clear()
        self._option_counts = {}
        self._pending_option = None
        self._menu_attempt = 0
        self._last_total = None
        self._done_all = not bool(self._queue)
        self._cur_card = self._queue[0] if self._queue else None
        _log_debug(f"HIF技能卡定制: 职业={profession}, 进入状态机, 需定制队列={self._queue}")
        if self._queue:
            logger.info(f"HIF技能卡定制: 开始定制（职业：{profession}，目标：{'、'.join(self._queue)}）")
        elif enabled:
            logger.info(f"HIF技能卡定制: 当前职业未配置待定制目标卡（职业：{profession}）")
        try:
            while not context.tasker.stopping and step < self.STEP_LIMIT:
                step += 1
                # 提交后的通信弹窗每帧最多重试一次，由确认阶段统一限制等待时间。
                if stage == "confirm":
                    image = common._hif_nonbattle_screencap(context, retry_limit=1)
                else:
                    image = common._hif_nonbattle_screencap(context)
                if common._hif_stopping(context):
                    return True

                if stage == "main":
                    act = self._handle_main(context, image)
                    if act == "stopped":
                        return True
                    if act == "failed":
                        return False
                    if act in ("exit", "handed_back"):
                        return True   # 已在商店主界面完成购饮和終了，不再误点もどる
                    if act == "enter":
                        stage = "select"; unknown = 0; continue
                    if act == "refresh":
                        continue   # 保持main：等刷新动画完成，下帧重新读枚数(不直接进选卡)
                    unknown += 1
                    if unknown >= self.BETWEEN_LIMIT:
                        logger.warning("HIF技能卡定制: 定制入口未能进入选卡页，停止后续操作")
                        return self._skip_customization(context, "定制入口未能进入选卡页")
                    if not common.wait_running(context, 0.5):
                        return True
                    continue
                if stage == "select":
                    act = self._handle_select(context, image)
                    if act == "stopped":
                        return True
                    if act == "pick":
                        unknown = 0; continue
                    if act == "detail":
                        stage = "execute"; unknown = 0; continue
                    if act == "back":
                        if not self._wait_custom_page(context, "main"):
                            return self._custom_page_lost(context, "main")
                        # 回主界面：队列完成→点終了；没次数→_handle_main 会点刷新并重进。不 break。
                        # 无进展安全网: 连续多次回主界面但队列没推进(目标卡不在可刷新批次) → 强制结束点終了
                        if self._queue_idx != self._last_back_qidx:
                            self._no_progress_cycles = 0      # 队列有推进 → 正常
                        else:
                            self._no_progress_cycles += 1
                            if self._no_progress_cycles >= self.MAIN_CYCLE_LIMIT:
                                logger.info(f"HIF技能卡定制: 连续 {self.MAIN_CYCLE_LIMIT} 次返回商店无进展（目标卡不在列表或 P 点不足），结束定制")
                                self.skipped_cards.update({name: "多次返回商店仍无进展" for name in self._queue[self._queue_idx:]})
                                self._done_all = True
                        self._last_back_qidx = self._queue_idx
                        stage = "main"; unknown = 0; continue
                    # unknown：非待选卡界面，转待执行处理
                    stage = "execute"; continue
                if stage == "confirm":
                    act = self._handle_execution_confirmation(context, image)
                    if act == 'failed':
                        return False
                    if act == "stopped":
                        return True
                    if act == "list" and not self._wait_custom_page(context, "select"):
                        return self._custom_page_lost(context, "select")
                    stage = "select" if act == "list" else "execute"
                    unknown = 0
                    continue
                if stage == "execute":
                    act = self._handle_detail_execute(context, image)
                    if act == "stopped":
                        return True
                    if act == "confirm":
                        stage = "confirm"; unknown = 0; continue
                    if act == "execute":
                        # 保持 execute：连续加本卡的下一个菜单项(点完一个接着点下一个,不重识别卡名)
                        unknown = 0; continue
                    if act == "list":
                        if not self._wait_custom_page(context, "select"):
                            return self._custom_page_lost(context, "select")
                        stage = "select"; unknown = 0; continue # 本卡菜单项点完→回选卡
                    unknown += 1
                    if unknown >= self.BETWEEN_LIMIT:
                        logger.warning(f"HIF技能卡定制: 连续 {self.BETWEEN_LIMIT} 步无进展，结束定制以防卡死")
                        break
        finally:
            self._record_current_card_custom()

        if context.tasker.stopping:
            logger.info("HIF技能卡定制: 任务已停止，跳过退出收尾点击")
            return True
        return self._skip_customization(context, "定制流程多次尝试仍未完成")
