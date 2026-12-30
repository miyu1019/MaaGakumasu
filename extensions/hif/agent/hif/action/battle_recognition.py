"""HIF 本战识别与操作 mixin。"""
import os
import re
import math
import time
import unicodedata
from dataclasses import replace as _dc_replace

import numpy as np

# cv2 可选，缺失时相关视觉辅助降级。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from typing import Optional

from utils import logger
from maa.context import Context

from extensions.hif import ui_vision as _ui_vision
from extensions.hif.recovery import state as _hif_recovery

from . import common


def _log_debug(message: str) -> None:
    log_fn = getattr(logger, "debug", None)
    if not callable(log_fn):
        return
    if type(logger).__module__.startswith("loguru") and not hasattr(log_fn, "mock_calls"):
        logger.opt(depth=1).debug(message)
    else:
        log_fn(message)


def _coerce_box4_local(box, *, require_positive: bool = True) -> Optional[tuple[int, int, int, int]]:
    """兼容 maa.define.Rect（无 __len__/零框真值）与序列的 4 元框解包，直接委托 ui_vision.coerce_box4。"""
    return _ui_vision.coerce_box4(box, require_positive=require_positive)


def _coerce_coords_local(box, *, min_len: int = 2) -> Optional[tuple[int, ...]]:
    """兼容 Rect 与序列的 2..4 维坐标解包，直接委托 ui_vision.coerce_coords。"""
    return _ui_vision.coerce_coords(box, min_len=min_len)


class BattleRecognitionMixin:
    """HIF 本战识别与操作：手牌检测、卡名识别、选卡出牌、回合数、移动/保留页与结算判定。"""

    CLICK_DELAY = 0.3
    TIME_OUT = 15.0
    # 连续命中 SKIP 按钮 N 次才判定特效结束、可稳定识别手牌。
    SKIP_STABLE_COUNT = 3
    # 低帧安全轮询步长（保留 3 连稳与全部安全门禁）。
    SKIP_OK_SLEEP = 0.28
    SKIP_FAIL_SLEEP = 0.30
    # 结算「次へ」连续命中次数，防单帧动画误判退出。
    BATTLE_END_STABLE = 2
    # 最后一回合过场跳过上限（间隔约 2s，覆盖约 35s 过场；回到可操作 HUD 时清零）。
    BATTLE_TRANSITION_MAX_TAPS = 15
    # 「残りターン」环中心白色数字 ROI（避开彩色刻度与指针）。
    TURN_COUNT_ROI = [34, 68, 56, 44]
    TURN_COUNT_WIDE_ROI = [14, 64, 88, 64]  # 贴边回合数宽框兜底
    TURN_COUNT_EXPECTED = r"\d{1,2}"
    # 普通单回合变化上限（含技能/饮料 +1）；更大跳变视作 OCR 异常。
    TURN_COUNT_MAX_STEP = 1
    EXTRA_TURN_ROI = [98, 119, 62, 39]  # 宽边距 +N 徽标 OCR 框
    # 初始回合数判定本战 1/2（加回合仅发生在后续回合，结果本场缓存）。
    BATTLE_START_TURNS = {9: 1, 12: 2}
    # 本战 2 开场识别延迟时允许 11/10 回退；本战 1 不回退防误判。
    BATTLE_EARLY_TURNS = {11: 2, 10: 2}
    CARD_Y_MIN = 840
    CARD_Y_MAX = 1000
    # 整手可出牌需连续两帧数量、身份及横向位置一致才允许点击。
    CARD_HAND_STABLE_COUNT = 2
    CARD_HAND_X_TOLERANCE = 30
    CARD_HAND_POLL_INTERVAL = 0.2
    HIF_CARD_SELECT_POST_CLICK_DELAY = 0.15
    HIF_CARD_CONFIRM_POLL_INTERVAL = 0.10
    HIF_SELECT_REFRESH_MIN_ELAPSED = 0.45
    HIF_SELECT_SCORE_BURST_MAX_WAIT = 1.2
    HIF_SELECT_SCORE_BURST_POLL_INTERVAL = 0.10
    HIF_CARD_STATE_TIMEOUT = 3.0
    HIF_CARD_CLICK_ATTEMPTS = 2
    HIF_PREVIEW_X_TOLERANCE = 45
    # 抬起牌遮挡邻牌时其余卡位偏移 ≤3px；换手时邻位偏移约 40px。
    HIF_OCCLUDED_X_TOLERANCE = 15
    # 选中牌抬起约 28px；邻牌高出此值视为抬起。
    HIF_RAISED_Y = 15
    # 取消选中点最左上角（再点已选中卡会直接打出）。
    HIF_DESELECT_POS = (5, 5)
    PROFESSION_POINTER_TEMPLATES = {
        "全力": "hif/produce/hif_full_power_pointer.png",
        "強気": "hif/produce/hif_strong_pointer.png",
        "温存": "hif/produce/hif_conserve_pointer.png",
    }
    # 仅覆盖最左侧当前状态指针，不含右侧全力值与下回合提示图标。
    PROFESSION_POINTER_ROI = [0, 220, 95, 85]
    PROFESSION_POINTER_THRESHOLD = 0.8
    FULL_POWER_VALUE_ROI = [110, 238, 50, 46]  # 指针右侧灰色全力值框
    # 移动/保留页（720x1280）：两种版式均按多行可滚扫描——上方浅灰空详情板达 y≈476 时首行 y≈569，否则（详情板止于 y≈383）首行 y≈457。
    MOVE_PANEL_PROBE = (60, 440, 660, 476)
    MOVE_COLUMN_X = (139, 286, 433, 580)
    MOVE_ROW0_Y = 569
    MOVE_HIGH_ROW0_Y = 457
    MOVE_ROW_PITCH = 147
    MOVE_LIST_VIEW = (75, 500, 645, 1100)       # x0, y0, x1, y1；不含右侧滚动条
    MOVE_HIGH_LIST_VIEW = (75, 395, 645, 1100)  # y0=457 版式视口（详情板止于 y≈383，右侧滚动条在 x≈680..686）
    MOVE_ROW_CLICK_RANGE = (560, 1040)          # 卡中心在此范围内整张卡可见
    MOVE_HIGH_ROW_CLICK_RANGE = (440, 1055)     # y0=457 5 行可见中心 y≈457/604/751/898/1045
    MOVE_MAX_ROWS = 40
    MOVE_SWIPE_X = 360
    MOVE_SWIPE_SPAN = (1000, 860)           # 慢速上滑约一行，控制惯性在可测位移内
    MOVE_SWIPE_DURATION = 1000
    MOVE_SCROLL_SETTLE_TIMEOUT = 2.0
    MOVE_MAX_SCROLLS = 14
    # 选中格四角有橙色框（至少 3 角命中）；点末行空位时框与详情停在上一张。
    MOVE_FRAME_CORNER = 66
    MOVE_FRAME_PATCH = 12
    MOVE_FRAME_MIN_CORNERS = 3
    MOVE_GRID = [(139, 457), (286, 457), (433, 457), (580, 457),
                 (139, 604), (286, 604), (433, 604), (580, 604),
                 (139, 741), (286, 741), (433, 741), (580, 741)]
    # 详情标题位于分隔线上方，避开左侧卡图、右侧消耗和下方效果。
    HIF_MOVE_NAME_ROI = [190, 105, 410, 40]
    MOVE_DISCARD_PROMPT_ROIS = ([40, 20, 640, 90], [40, 375, 640, 75])
    MOVE_DISCARD_PROMPT_EXPECTED = "捨札|捨て"
    MOVE_TARGET_CARD = "脚光"
    MOVE_OCR_ALL = r"[^\n]+"
    MOVE_NAME_STABLE_COUNT = 2
    MOVE_NAME_TIMEOUT = 2.5
    MOVE_TITLE_INK_THRESHOLD = 130
    MOVE_TITLE_INK_MIN_PIXELS = 80
    MOVE_TITLE_INK_MAX_RATIO = 0.60
    MOVE_TITLE_SAME_IOU = 0.985
    MOVE_TITLE_PREV_MAX_IOU = 0.90
    HOLD_GREEN_TEA = "ほっと緑茶"
    HOLD_MULTI_SOURCE = "本領発揮+"          # 可保留两张：首点看详情、次点选中，可取消
    HOLD_CANCEL_POS = (220, 1160)
    MOVE_ENABLED_TIMEOUT = 3.0
    MOVE_ENABLED_STABLE_COUNT = 2
    MOVE_ENABLED_POLL = 0.2
    MOVE_SUBMIT_ATTEMPTS = 3
    MOVE_SUBMIT_CONFIRM_TIMEOUT = 2.0
    MOVE_SUBMIT_POLL = 0.25
    OCR_CACHE_MAX = 256
    # 手牌抬起判据（720x1280）：未选中 suggestions 光晕框 y≈870..874、底边 >=1133，必须排除。
    HIF_HAND_BASELINE_Y = 885
    HIF_RAISED_TOP_MAX = 868
    HIF_RAISED_BOTTOM_MAX = 1118
    HIF_EDGE_CARD_MIN_WIDTH = 20
    HIF_EDGE_CARD_MAX_WIDTH = 220
    HIF_EDGE_CARD_MIN_SCORE = 0.65
    HIF_EDGE_VETO_MAX_SECONDS = 3.0
    HIF_EDGE_VETO_MAX_FRAMES = 5
    HIF_FLIGHT_BLOCK_MAX_SECONDS = 2.5
    HIF_FLIGHT_STATIC_MAX_FRAMES = 5
    EXTRA_TURN_MIN_SCORE = 0.75
    EXTRA_TURN_TIGHT_MIN_SCORE = 0.90
    HIF_SCREENCAP_RETRY_SECONDS = 300.0
    HIF_DETAIL_VERIFY_PASS_NCC = 0.92
    HIF_DETAIL_VERIFY_REJECT_NCC = 0.90
    HIF_DETAIL_VERIFY_RESET_LIMIT = 2
    HIF_MISSING_CARD_TTL = 4
    HIF_PROBE_SKIP_LIMIT = 2
    HIF_USELESS_SUPPRESS_MIN_SCORE = 0.80
    HIF_USELESS_SUPPRESS_MARGIN = 0.15
    HIF_USELESS_SUPPRESS_MIN_IOU = 0.65
    HIF_USELESS_SUPPRESS_MAX_DX = 25
    HIF_CLIPPED_NAME_MIN_WIDTH = 36
    HIF_UNCLIPPED_CARD_MIN_WIDTH = 175
    HIF_PLUS_BADGE_MIN_PIXELS = 35
    HIF_PLUS_BADGE_MAX_G = 130
    HIF_PLUS_BADGE_FLASH_RATIO = 0.80
    _SHORT_NAME_REC_MIN_CHAR_PROB = 0.80
    _SHORT_NAME_REC_MIN_MEAN_PROB = 0.90
    _ENGINE_UNSET = object()
    _HAND_COUNT_UNSET = object()
    _EXTENDED_HUD_METRICS: frozenset[str] = frozenset({
        "additional_card_uses",
        "remaining_card_uses",
        "double_card_effect",
        "is_final_attr_turn",
        "turns_until_last_main_attr",
        "hand_card_count",
    })
    _last_hand_card_count: Optional[int] = None
    _last_useless_boxes: tuple = ()
    _last_move_target_found: Optional[bool] = None
    _last_move_cards_handled: bool = False
    _last_full_hand_keys: Optional[set[str]] = None
    _last_full_hand_has_unknown: bool = False
    _DETAIL_GREEN_MIN_G = 90
    _DETAIL_GREEN_MAX_G = 215
    _DETAIL_GREEN_MIN_GR = 45
    _DETAIL_GREEN_MIN_GB = 35
    _DETAIL_GREEN_MIN_BR = 15
    _DETAIL_GREEN_MIN_PIXELS = 12
    _DETAIL_GREEN_LINE_MIN_PIXELS = 8
    _DETAIL_GREEN_BG_MIN_WHITE = 215
    _DETAIL_GREEN_BG_MAX_SAT = 25
    _DETAIL_GREEN_BG_MIN_RATIO = 0.55
    SKIP_CONFIRM_TIMEOUT = 1.0
    SKIP_CONFIRM_POLL_INTERVAL = 0.2
    _REC_ONNX_MIN_MEAN_PROB = 0.70
    _BATTLE_TRACE_MAX_FILES = 200
    _BLUE_PLUS_MIN_PIXELS = 18

    @staticmethod
    def _battle_vision():
        from extensions.hif import battle_vision
        return battle_vision

    @staticmethod
    def _hud_vision():
        from extensions.hif import hud_vision
        return hud_vision

    @staticmethod
    def _card_fallback():
        from extensions.hif import card_fallback
        return card_fallback

    @staticmethod
    def _load_card_semantics_safe():
        try:
            from extensions.hif import card_semantics
            return card_semantics.load_card_semantics()
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF卡效语义库加载失败: {exc!r}")
            return None

    @staticmethod
    def _current_battle_task_id() -> Optional[int]:
        tid_var = getattr(common, "_CURRENT_TASK_ID", None)
        tid = tid_var.get() if tid_var is not None and callable(getattr(tid_var, "get", None)) else None
        return tid if isinstance(tid, int) and not isinstance(tid, bool) else None

    def _card_id_for_key(self, key: Optional[str]) -> Optional[int]:
        if not key:
            return None
        id_map = getattr(self, "_card_id_to_key", None) or {}
        if not id_map:
            loader = getattr(self, "_load_card_id_map", None)
            if callable(loader):
                try:
                    id_map = loader() or {}
                    if id_map:
                        self._card_id_to_key = id_map
                except Exception:  # pylint: disable=broad-except
                    id_map = {}
        card_id = next((cid for cid, name in id_map.items() if name == key), None)
        if card_id is not None:
            return int(card_id)
        base = self._hif_card_name(key)
        card_id = next((cid for cid, name in id_map.items() if self._hif_card_name(name) == base), None)
        return int(card_id) if card_id is not None else None

    @classmethod
    def _card_catalog_trait_sets(cls) -> tuple[frozenset[str], frozenset[str]]:
        """缓存目录中的单副本卡（unique=True）与不可强化卡（28 张 LR 与 眠気）基准名集合。"""
        cached = getattr(cls, "_hif_cached_catalog_trait_sets", None)
        if cached is not None:
            return cached
        unique_bases: set[str] = set()
        non_upgradable_bases: set[str] = set()
        sem = cls._load_card_semantics_safe()
        if sem is not None:
            raw_ids = sem.card_ids() if callable(getattr(sem, "card_ids", None)) else getattr(sem, "card_ids", ())
            for cid in raw_ids or ():
                info = sem.get_card(cid)
                if not isinstance(info, dict):
                    continue
                base = cls._hif_card_name(info.get("name"))
                if not base:
                    continue
                traits = info.get("traits") if isinstance(info.get("traits"), dict) else {}
                if info.get("unique") is True or traits.get("unique_dup_forbidden") is True:
                    unique_bases.add(base)
                if info.get("unupgraded_id") is None:
                    non_upgradable_bases.add(base)
        try:
            meta = cls._card_fallback().load_card_metadata()
            for entry in (meta or {}).values():
                if not isinstance(entry, dict):
                    continue
                if entry.get("upgraded") is False:
                    base = cls._hif_card_name(entry.get("name"))
                    if base:
                        non_upgradable_bases.add(base)
        except Exception:  # pylint: disable=broad-except
            pass
        result = (frozenset(unique_bases), frozenset(non_upgradable_bases))
        cls._hif_cached_catalog_trait_sets = result
        return result

    def _is_card_unique(self, key: Optional[str]) -> bool:
        if not key:
            return False
        base = self._hif_card_name(key)
        if not base:
            return False
        unique_bases, _ = self._card_catalog_trait_sets()
        return base in unique_bases

    def _is_card_upgradable(self, key: Optional[str]) -> bool:
        if not key:
            return True
        base = self._hif_card_name(key)
        if not base:
            return True
        _, non_upgradable_bases = self._card_catalog_trait_sets()
        return base not in non_upgradable_bases

    def _reset_battle_upgrade_memory(self) -> None:
        self._battle_memory_epoch = int(self.__dict__.get("_battle_memory_epoch", 0) or 0) + 1
        self._battle_upgrade_memory = {}
        self._battle_upgrade_memory_scope = (self._current_battle_task_id(), self._battle_memory_epoch)

    def _battle_upgrade_memory_map(self) -> dict:
        scope = (self._current_battle_task_id(), int(self.__dict__.get("_battle_memory_epoch", 0) or 0))
        if self.__dict__.get("_battle_upgrade_memory_scope") != scope or not isinstance(
            self.__dict__.get("_battle_upgrade_memory"), dict
        ):
            self._battle_upgrade_memory = {}
            self._battle_upgrade_memory_scope = scope
        return self._battle_upgrade_memory

    def _record_battle_upgrade_memory(
        self,
        key: Optional[str],
        upgraded: Optional[bool],
        *,
        temp_support: Optional[bool] = None,
        from_detail: bool = False,
        clipped: bool = False,
    ) -> None:
        """记录本场已确证的同态卡强化态；unique 卡已确认强化时绝不被非详情/裁切瞬时 False 翻成 mixed。"""
        _ = clipped
        if not key or not isinstance(upgraded, bool) or temp_support is True:
            return
        base = self._hif_card_name(key)
        if not base:
            return
        mem = self._battle_upgrade_memory_map()
        prev = mem.get(base)
        if prev is None:
            mem[base] = upgraded
        elif prev != "mixed" and prev != upgraded:
            # 单副本唯一卡在战中不会从已强化退化为未强化；非详情瞬时 False（如叠牌裁切）绝不翻 mixed。
            if prev is True and upgraded is False and not from_detail and self._is_card_unique(key):
                return
            mem[base] = "mixed"
            mem_slots = self.__dict__.get("_hif_detail_upgraded_from_memory")
            if isinstance(mem_slots, set):
                for slot_idx in list(mem_slots):
                    if self._hif_card_name(self._hif_detail_keys.get(slot_idx)) == base:
                        self._hif_detail_upgraded.pop(slot_idx, None)
                        mem_slots.discard(slot_idx)

    def _lookup_battle_upgrade_memory(self, key: Optional[str]) -> Optional[bool]:
        if not key:
            return None
        if not self._is_card_upgradable(key):
            return False
        base = self._hif_card_name(key)
        if not base:
            return None
        val = self._battle_upgrade_memory_map().get(base)
        return val if isinstance(val, bool) else None

    def _get_battle_perception_engine(self):
        """懒初始化进程内战斗感知引擎；缺模型或测试桩无 cv2.dnn 时优雅返回 None 走旧路径。"""
        base_key = common._norm_path(common.BASE_DIR)
        cached = self.__dict__.get("_battle_perception_engine", self._ENGINE_UNSET)
        cached_base = self.__dict__.get("_battle_perception_engine_base_dir", self._ENGINE_UNSET)
        if cached is not self._ENGINE_UNSET:
            if cached_base is self._ENGINE_UNSET or cached_base == base_key:
                return cached
        if (
            cv2 is None
            or not hasattr(cv2, "dnn")
            or not callable(getattr(cv2.dnn, "readNetFromONNX", None))
        ):
            self._battle_perception_engine = None
            self._battle_perception_engine_base_dir = base_key
            return None
        try:
            from extensions.hif.battle_engine import BattlePerceptionEngine, resolve_resource_root
            res_root = resolve_resource_root(common.BASE_DIR)
            if not (
                (res_root / "model" / "detect" / "cards.onnx").is_file()
                and (res_root / "model" / "ocr" / "rec.onnx").is_file()
                and (res_root / "model" / "ocr" / "keys.txt").is_file()
            ):
                self._battle_perception_engine = None
                self._battle_perception_engine_base_dir = base_key
                return None
            engine = BattlePerceptionEngine(base_dir=common.BASE_DIR)
            self._battle_perception_engine = engine
            self._battle_perception_engine_base_dir = base_key
            return engine
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF进程内感知引擎初始化跳过，回退旧链路: {exc!r}")
            self._battle_perception_engine = None
            self._battle_perception_engine_base_dir = base_key
            return None

    def _get_battle_settle_controller(self):
        """懒初始化抗低帧/2D 舞台自适应稳态控制器（单场战斗内复用以延续舞台标定与卡顿遥测）。"""
        ctrl = self.__dict__.get("_battle_settle_controller", None)
        if ctrl is not None:
            return ctrl
        try:
            from extensions.hif.battle_engine.settle import AdaptiveSettleController
            ctrl = AdaptiveSettleController()
            self._battle_settle_controller = ctrl
            self._reset_battle_upgrade_memory()
            return ctrl
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF自适应稳态器初始化跳过: {exc!r}")
            return None

    def _get_battle_trace_recorder(self):
        """懒初始化结构化 JSONL 战报追踪器；debug 关闭时严格零磁盘 I/O。"""
        enabled = bool(getattr(self, "_hif_debug_enabled", False))
        recorder = self.__dict__.get("_battle_trace_recorder", None)
        if recorder is not None:
            recorder.debug_enabled = enabled
            return recorder
        try:
            from extensions.hif.battle_engine.trace import BattleTraceRecorder
            battle_no = getattr(self, "hif_battle_number", None)
            run_id = f"battle{battle_no or 0}_{time.time_ns()}"
            recorder = BattleTraceRecorder(
                debug_enabled=enabled,
                base_dir=common.BASE_DIR,
                run_id=run_id,
                max_files=self._BATTLE_TRACE_MAX_FILES,
            )
            self._battle_trace_recorder = recorder
            return recorder
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF战报追踪器初始化跳过: {exc!r}")
            return None

    def _trace_battle_event(
        self,
        event: str,
        *,
        state: Optional[str] = None,
        prev_state: Optional[str] = None,
        reason: Optional[str] = None,
        payload: Optional[dict] = None,
        image=None,
    ):
        if not getattr(self, "_hif_debug_enabled", False):
            return None
        recorder = self._get_battle_trace_recorder()
        if recorder is None:
            return None
        ctrl = self.__dict__.get("_battle_settle_controller", None)
        stage_mode = getattr(getattr(ctrl, "stage_mode", None), "value", None)
        try:
            return recorder.record(
                event,
                state=state,
                prev_state=prev_state,
                stage_mode=stage_mode,
                reason=reason,
                payload=payload,
                image=image,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF战报写入失败({event}): {exc!r}")
            return None

    @staticmethod
    def _clear_battle_live_gallery(*, task_id=None, base_dir=None) -> None:
        try:
            from extensions.hif.battle_engine.gallery import clear_task_live_gallery
            clear_task_live_gallery(task_id=task_id, base_dir=base_dir)
        except Exception:  # pylint: disable=broad-except
            pass

    def _has_complete_custom_options(self, card_id: int, *, custom_count: Optional[int] = None) -> bool:
        getter = getattr(common, "get_task_custom_registry", None)
        if not callable(getter):
            return False
        try:
            registry = getter()
        except Exception:  # pylint: disable=broad-except
            return False
        if not isinstance(registry, dict):
            return False
        entry = registry.get(card_id)
        if entry is None:
            entry = registry.get(str(card_id))
        if not isinstance(entry, dict):
            return False
        variants = entry.get("variants")
        if not isinstance(variants, list):
            return False
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            opts = variant.get("options")
            if not isinstance(opts, dict) or not opts:
                continue
            total = sum(int(v) for v in opts.values() if isinstance(v, int) and not isinstance(v, bool) and v > 0)
            if total <= 0:
                continue
            if custom_count is None or (isinstance(custom_count, int) and total >= custom_count):
                return True
        return False

    def _locate_detail_text_region(self, image) -> Optional[tuple[int, int, int, int]]:
        bv = self._battle_vision()
        if not bv._is_bgr_image(image) or image.shape[:2] != (1280, 720):
            return None
        title_roi = bv.panel_title_roi(image)
        if title_roi is not None:
            x0 = max(96, int(title_roi[0]) - 12)
            x1 = min(624, int(title_roi[0]) + int(title_roi[2]) + 12)
            y0 = min(812, int(title_roi[1]) + int(title_roi[3]))
            y1 = 812
            return (x0, y0, x1, y1) if (x1 - x0 >= 60 and y1 - y0 >= 20) else None
        top = self._hif_panel_top_cv2(image) if self._is_panel_top_unpatched() else self._hif_panel_top(image)
        if top is not None:
            y0 = min(812, int(top) + 52)
            return (108, y0, 612, 812) if (812 - y0 >= 20) else None
        return None

    def _find_detail_green_line_rois(self, image, text_region: tuple[int, int, int, int]) -> list[list[int]]:
        x0, y0, x1, y1 = text_region
        patch = image[y0:y1, x0:x1, :3].astype(np.int16)
        b, g, r = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        green = (
            (g - r >= self._DETAIL_GREEN_MIN_GR)
            & (g - b >= self._DETAIL_GREEN_MIN_GB)
            & (g >= self._DETAIL_GREEN_MIN_G)
            & (g <= self._DETAIL_GREEN_MAX_G)
            & (b - r >= self._DETAIL_GREEN_MIN_BR)
        )
        if int(green.sum()) < self._DETAIL_GREEN_MIN_PIXELS:
            return []
        row_hits = np.flatnonzero(green.sum(axis=1) >= 2)
        if len(row_hits) == 0:
            return []
        bands: list[list[int]] = []
        start = prev = int(row_hits[0])
        for row_idx in row_hits[1:]:
            val = int(row_idx)
            if val - prev <= 8:
                prev = val
            else:
                bands.append([start, prev])
                start = prev = val
        bands.append([start, prev])

        rois: list[list[int]] = []
        for ry0, ry1 in bands:
            if int(green[ry0 : ry1 + 1].sum()) < self._DETAIL_GREEN_LINE_MIN_PIXELS:
                continue
            py0 = max(y0, y0 + ry0 - 6)
            py1 = min(y1, y0 + ry1 + 7)
            line_patch = image[py0:py1, x0:x1, :3]
            lp = line_patch.astype(np.int16)
            lmin = lp.min(axis=2)
            lmax = lp.max(axis=2)
            white_bg = float(
                ((lmin >= self._DETAIL_GREEN_BG_MIN_WHITE) & ((lmax - lmin) <= self._DETAIL_GREEN_BG_MAX_SAT)).mean()
            )
            if white_bg < self._DETAIL_GREEN_BG_MIN_RATIO:
                continue
            ink_cols = np.flatnonzero(
                (line_patch.min(axis=2) < 175).any(axis=0)
                | green[max(0, py0 - y0) : max(1, py1 - y0)].any(axis=0)
            )
            if len(ink_cols):
                lx0 = max(x0, x0 + int(ink_cols[0]) - 14)
                lx1 = min(x1, x0 + int(ink_cols[-1]) + 15)
            else:
                lx0, lx1 = x0, x1
            if lx1 - lx0 >= 16 and py1 - py0 >= 10:
                rois.append([lx0, py0, lx1 - lx0, py1 - py0])
            if len(rois) >= 4:
                break
        return rois

    @staticmethod
    def _infer_custom_option_level(text: str, opt: dict, base_dsl: dict) -> int:
        opt_max = int(opt.get("max") or 1)
        if opt_max <= 1:
            return 1
        eff = str((opt.get("dsl") or {}).get("effects") or "")
        level_pattern = (
            r"level:(\d+)\s*\{[^}]*g\.(score|goodConditionTurns|perfectConditionTurns"
            r"|concentration|goodImpressionTurns|motivation|fullPowerCharge"
            r"|halfCostTurns|genki)\+=([0-9.]+)"
        )
        level_deltas = {}
        for m in re.finditer(level_pattern, eff):
            lvl, field_name, val = int(m.group(1)), m.group(2), float(m.group(3))
            level_deltas[lvl] = (field_name, val)
        if not level_deltas:
            return 1
        field_name = next(iter(level_deltas.values()))[0]
        base_actions = str((base_dsl or {}).get("actions") or "")
        base_m = re.search(rf"\b{re.escape(field_name)}\+=([0-9.]+)", base_actions)
        if not base_m:
            return 1
        base_val = float(base_m.group(1))
        nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
        if not nums:
            return 1
        for lvl in sorted(level_deltas, reverse=True):
            expected = base_val + level_deltas[lvl][1]
            if any(abs(num - expected) <= 0.05 for num in nums):
                return min(lvl, opt_max)
        return 1

    @classmethod
    def _score_detail_line_for_option(cls, norm_line: str, opt: dict) -> int:
        if not norm_line or not isinstance(opt, dict):
            return 0
        traits = opt.get("traits") or {}
        dsl = opt.get("dsl") or {}
        opt_name = "".join(unicodedata.normalize("NFKC", str(opt.get("name") or "")).split())
        opt_base = opt_name.rstrip("+")
        ae = f"{dsl.get('actions') or ''}\n{dsl.get('effects') or ''}\n{dsl.get('conditions') or ''}"

        if traits.get("adds_extra_turn"):
            if any(k in norm_line for k in ("ターン追加", "残りターン", "ターン+1", "ターン＋1", "ターンを+1", "ターン+")) and "情熱ターン" not in norm_line:
                return 100
        if traits.get("grants_extra_play"):
            if any(k in norm_line for k in ("スキルカード使用数追加", "使用数追加", "使用数+1", "使用数+")):
                return 100
        if traits.get("removes_limit"):
            if any(k in norm_line for k in ("制限削除", "レッスン中1回の制限")):
                return 100
        if traits.get("forces_initial_hand"):
            if any(k in norm_line for k in ("開始時手札", "開始時に手札")):
                return 100
        if traits.get("adds_in_battle_upgrade"):
            if any(k in norm_line for k in ("スキルカード強化", "手札を強化", "強化追加", "を強化")):
                return 95
        if traits.get("adds_retain"):
            if "保留" in norm_line:
                return 95
        if traits.get("stance_mod") == "strong":
            if "強気" in norm_line and "コスト" not in norm_line:
                return 90
        if traits.get("stance_mod") == "preservation":
            if "温存" in norm_line and "コスト" not in norm_line:
                return 90

        if "成長" in opt_base or "target:held" in ae or "target:hand" in ae:
            if "成長" in norm_line or ("保留" in norm_line and "target:held" in ae) or ("手札" in norm_line and "target:hand" in ae):
                if "target:held" in ae and "手札" in norm_line and "保留" not in norm_line:
                    return 0
                if "target:hand" in ae and "保留" in norm_line and "手札" not in norm_line:
                    return 0
                return 85

        if opt_base and opt_base not in ("効果追加", "効果変更", "条件変更", "持続効果", "成長変更") and opt_base in norm_line:
            return 85

        if opt.get("type") == "cost" or (isinstance(traits.get("cost_delta"), int) and traits["cost_delta"] < 0):
            if "体力" in opt_base and any(k in norm_line for k in ("消費体力", "体力消費", "体力-")):
                return 80
            for res_kw in ("絶好調", "好調", "集中", "好印象", "やる気", "全力値"):
                if res_kw in opt_base:
                    return 80 if (res_kw in norm_line and any(c in norm_line for c in ("消費", "コスト", "-"))) else 0
            if any(k in norm_line for k in ("消費体力", "コスト", "体力-")):
                return 75
            return 0

        # 匹配顺序不变量：絶好調 须先于 好調，元気分パラメータ 须先于 元気。
        if "パラメータ上昇回数" in opt_base or "scoreTimes" in ae:
            if any(k in norm_line for k in ("上昇回数", "回発動", "×2", "×3", "2回", "3回")):
                return 80
            return 0
        if "消費体力減少" in opt_base or "halfCostTurns" in ae:
            return 80 if "消費体力減少" in norm_line else 0
        if "好印象分パラメータ" in opt_base or "scoreByGoodImpressionTurns" in ae:
            return 80 if ("好印象" in norm_line and ("パラメータ" in norm_line or "スコア" in norm_line or "倍" in norm_line or "%" in norm_line)) else 0
        if "やる気分パラメータ" in opt_base or "scoreByMotivation" in ae:
            return 80 if ("やる気" in norm_line and ("パラメータ" in norm_line or "スコア" in norm_line or "倍" in norm_line or "%" in norm_line)) else 0
        if "元気分パラメータ" in opt_base or "scoreByGenki" in ae:
            return 80 if ("元気" in norm_line and ("パラメータ" in norm_line or "スコア" in norm_line or "倍" in norm_line or "%" in norm_line)) else 0
        if "絶好調" in opt_base or "perfectConditionTurns" in ae:
            return 80 if "絶好調" in norm_line else 0
        if "好調" in opt_base or "goodConditionTurns" in ae:
            cleaned = norm_line.replace("絶好調", "")
            return 78 if "好調" in cleaned else 0
        if "集中" in opt_base or "concentration" in ae:
            return 78 if "集中" in norm_line else 0
        if "好印象" in opt_base or "goodImpressionTurns" in ae:
            return 78 if "好印象" in norm_line else 0
        if "やる気" in opt_base or "motivation" in ae:
            return 78 if "やる気" in norm_line else 0
        if "全力値" in opt_base or "fullPowerCharge" in ae:
            return 78 if "全力値" in norm_line else 0
        if "元気" in opt_base or "genki" in ae:
            return 76 if "元気" in norm_line else 0
        if "山札" in norm_line and "moveRandomToTopOfDeck" in ae:
            return 80
        if opt.get("type") == "score" or "score+=" in ae or "g.score+=" in ae:
            return 70 if ("パラメータ" in norm_line or "スコア" in norm_line) else 0
        return 0

    @classmethod
    def _match_detail_green_text_to_options(
        cls,
        lines: list[str],
        card_info: dict,
        sem,
        *,
        custom_count: Optional[int] = None,
        extra_unmatched: int = 0,
    ) -> dict[int, int]:
        avail = [int(oid) for oid in (card_info.get("availableCustomizations") or ()) if isinstance(oid, int)]
        if not avail or not lines:
            return {}
        opts_by_id = {oid: opt for oid in avail if (opt := sem.get_customization(oid)) is not None}
        if not opts_by_id:
            return {}
        base_dsl = card_info.get("dsl") or {}
        matched: dict[int, int] = {}
        unmatched_lines = max(0, int(extra_unmatched or 0))
        for raw_line in lines:
            norm = "".join(unicodedata.normalize("NFKC", str(raw_line or "")).split())
            if not norm:
                continue
            scored = sorted(
                ((cls._score_detail_line_for_option(norm, opt), oid) for oid, opt in opts_by_id.items()),
                reverse=True,
            )
            if not scored or scored[0][0] <= 0:
                unmatched_lines += 1
                continue
            best_score, best_oid = scored[0]
            if len(scored) > 1 and scored[1][0] == best_score:
                unmatched_lines += 1
                continue
            inferred = cls._infer_custom_option_level(norm, opts_by_id[best_oid], base_dsl)
            prev = matched.get(best_oid, 0)
            opt_max = int(opts_by_id[best_oid].get("max") or 1)
            matched[best_oid] = min(opt_max, max(prev, inferred))
        # 仅当全部有效绿字行均成功匹配时才按 custom_count 补满单项等级，严禁存在未匹配行时盲目放大。
        if (
            unmatched_lines == 0
            and len(matched) == 1
            and isinstance(custom_count, int)
            and not isinstance(custom_count, bool)
            and custom_count > 1
        ):
            sole_oid = next(iter(matched))
            opt_max = int(opts_by_id[sole_oid].get("max") or 1)
            if matched[sole_oid] == 1 and opt_max >= custom_count:
                matched[sole_oid] = min(custom_count, opt_max)
        return matched

    def _extract_detail_custom_options(
        self,
        context: Context,
        image,
        card_id: int,
        *,
        custom_count: Optional[int] = None,
    ) -> dict[int, int]:
        """选牌展开白板详情框时零额外点击解析绿字定制行并写入局内注册表。"""
        if not isinstance(card_id, int) or isinstance(card_id, bool) or card_id <= 0:
            return {}
        try:
            sem = self._load_card_semantics_safe()
            if sem is None:
                return {}
            card_info = sem.get_card(card_id)
            if not card_info or not card_info.get("availableCustomizations"):
                return {}
            text_region = self._locate_detail_text_region(image)
            if text_region is None:
                return {}
            green_rois = self._find_detail_green_line_rois(image, text_region)
            if not green_rois:
                return {}

            bv = self._battle_vision()
            ocr_lines: list[str] = []
            unrecognized_rois = 0
            engine = self._get_battle_perception_engine()
            if engine is not None and engine.has_rec_model():
                crops = [c for roi in green_rois if (c := bv._crop_bgr(image, roi)) is not None]
                if crops:
                    decoded = engine.recognize_text_crops(crops, trim_vertical=False)
                    for raw_text, _min_p, mean_p in decoded:
                        if raw_text and float(mean_p) >= 0.45:
                            ocr_lines.append(raw_text)
                        else:
                            unrecognized_rois += 1

            if not ocr_lines and context is not None and callable(getattr(context, "run_recognition", None)):
                unrecognized_rois = 0
                ux0 = min(r[0] for r in green_rois)
                uy0 = min(r[1] for r in green_rois)
                ux1 = max(r[0] + r[2] for r in green_rois)
                uy1 = max(r[1] + r[3] for r in green_rois)
                combined_roi = [ux0, uy0, max(16, ux1 - ux0), max(12, uy1 - uy0)]
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityDetail",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceIdentityDetail": {
                            "recognition": "OCR",
                            "expected": r"[^\n]+",
                            "roi": combined_roi,
                        }
                    },
                )
                if reco and getattr(reco, "hit", False):
                    items = getattr(reco, "filtered_results", None) or getattr(reco, "all_results", None) or []
                    for item in items:
                        txt = str(getattr(item, "text", "") or "").strip()
                        if txt:
                            ocr_lines.append(txt)

            matched = self._match_detail_green_text_to_options(
                ocr_lines, card_info, sem, custom_count=custom_count, extra_unmatched=unrecognized_rois,
            )
            if not matched:
                return {}
            recorder = getattr(common, "record_task_card_custom", None)
            if callable(recorder):
                resolved_cnt = max(
                    sum(matched.values()),
                    int(custom_count) if isinstance(custom_count, int) and custom_count > 0 else 0,
                )
                recorder(card_id, custom_count=resolved_cnt, option_counts=matched, source="detail")
                _log_debug(f"HIF绿字定制识别: card_id={card_id} count={resolved_cnt} options={matched}")
            return matched
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF绿字定制识别忽略异常(card_id={card_id}): {exc!r}")
            return {}

    def _maybe_learn_selected_card_custom(self, context: Context, image, index: int) -> None:
        custom_info = getattr(self, "_hif_detail_custom", {}).get(index)
        key = getattr(self, "_hif_detail_keys", {}).get(index)
        if not key or custom_info is None:
            cached = getattr(self, "_hif_last_title_cache", {}).get(index)
            if cached is not None:
                if not key:
                    key = self._unpack_title_cache(cached)[2]
                if custom_info is None:
                    custom_info = self._unpack_title_cache_meta(cached)[0]
        if not key or not isinstance(custom_info, tuple) or custom_info[0] is not True:
            return
        card_id = self._card_id_for_key(key)
        if card_id is None:
            return
        custom_count = custom_info[1] if isinstance(custom_info[1], int) and custom_info[1] > 0 else None
        if self._has_complete_custom_options(card_id, custom_count=custom_count):
            return
        self._extract_detail_custom_options(context, image, card_id, custom_count=custom_count)

    def _maybe_learn_selected_card_upgrade(
        self,
        context: Context,
        image,
        index: int,
        *,
        target_box: Optional[list] = None,
        title_roi: Optional[list] = None,
        title_roi_checked: bool = False,
    ) -> Optional[bool]:
        """选牌展开详情白板时零额外点击顺手提取详情卡名强化态并写入局内强化记忆（遵循 unique/冲突保护）。"""
        try:
            key = getattr(self, "_hif_detail_keys", {}).get(index)
            upgraded = getattr(self, "_hif_detail_upgraded", {}).get(index)
            custom_info = getattr(self, "_hif_detail_custom", {}).get(index)
            temp_support = getattr(self, "_hif_detail_temp_support", {}).get(index)
            cached = getattr(self, "_hif_last_title_cache", {}).get(index)
            if cached is not None:
                _, _, cached_key, cached_upgraded, _, _ = self._unpack_title_cache(cached)
                cached_custom, cached_temp, _ = self._unpack_title_cache_meta(cached)
                if not key:
                    key = cached_key
                if upgraded is None:
                    upgraded = cached_upgraded
                if custom_info is None:
                    custom_info = cached_custom
                if temp_support is None:
                    temp_support = cached_temp
            if not key or temp_support is True or not self._is_card_upgradable(key):
                return None
            if isinstance(custom_info, tuple) and custom_info[0] is True and upgraded is None:
                upgraded = True
            base = self._hif_card_name(key)
            if not base:
                return None
            mem = self._battle_upgrade_memory_map()
            mem_val = mem.get(base)
            if mem_val == "mixed":
                return None
            mem_slots = self.__dict__.get("_hif_detail_upgraded_from_memory")
            from_memory = isinstance(mem_slots, set) and index in mem_slots
            directly_known = isinstance(upgraded, bool) and not from_memory
            if directly_known:
                self._record_battle_upgrade_memory(
                    key,
                    upgraded,
                    temp_support=temp_support,
                    clipped=bool(self._hif_detail_clipped.get(index, False)),
                )
                return upgraded
            if self._is_card_unique(key) and isinstance(mem_val, bool):
                self._hif_detail_upgraded[index] = mem_val
                return mem_val

            bv = self._battle_vision()
            if not bv._is_bgr_image(image) or getattr(image, "shape", ())[:2] != (1280, 720):
                return None

            # 先护临时支援蓝 '+'，再仅用抬起卡橙 '+' 做正向确证（绝不在 OCR 前采信 False）。
            target_box4 = _coerce_box4_local(target_box)
            if target_box4 is not None:
                target_box_list = list(target_box4)
                blue_plus = self._detect_temp_support_blue_plus(
                    image,
                    target_box_list,
                    None,
                    allow_clipped=True,
                    yolo_label=self._hif_box_yolo_label(target_box_list),
                )
                if blue_plus is True:
                    return None
                if self._detect_orange_plus_badge(image, target_box_list) is True:
                    self._record_battle_upgrade_memory(key, True, temp_support=False, from_detail=True)
                    self._hif_detail_upgraded[index] = True
                    if isinstance(mem_slots, set):
                        mem_slots.discard(index)
                    logger.debug(f"HIF选牌顺手记强化: {key} upgraded=True (orange_plus)")
                    return True

            resolved_title_roi = title_roi
            if resolved_title_roi is None and not title_roi_checked and self._is_panel_top_unpatched():
                resolved_title_roi = bv.panel_title_roi(image)
            if resolved_title_roi is not None:
                detail_roi = [int(resolved_title_roi[0]) + 30, int(resolved_title_roi[1]), 410, 40]
            else:
                top = self._hif_panel_top_cv2(image) if title_roi_checked else self._hif_panel_top(image)
                if top is None:
                    return None
                detail_roi = [150, int(top) + 8, 410, 40]

            detail_text = ""
            engine = self._get_battle_perception_engine()
            if engine is not None and engine.has_rec_model():
                crop = bv._crop_bgr(image, detail_roi)
                if crop is not None:
                    decoded = engine.recognize_text_crops([crop], trim_vertical=True)
                    if decoded:
                        raw_text, min_p, mean_p = decoded[0]
                        if (
                            raw_text
                            and float(mean_p) >= self._REC_ONNX_MIN_MEAN_PROB
                            and float(min_p) >= 0.50
                        ):
                            detail_text = str(raw_text)

            if not detail_text and context is not None and callable(getattr(context, "run_recognition", None)):
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityDetail",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceIdentityDetail": {
                            "recognition": "OCR",
                            "expected": r"[^\n]+",
                            "roi": detail_roi,
                        }
                    },
                )
                if reco and getattr(reco, "hit", False):
                    items = getattr(reco, "filtered_results", None) or getattr(reco, "all_results", None) or []
                    detail_text = "".join(
                        str(getattr(r, "text", "") or "")
                        for r in sorted(
                            items,
                            key=lambda r: (_coerce_coords_local(getattr(r, "box", None), min_len=1) or (0,))[0],
                        )
                    )

            if not detail_text:
                return None
            matched_key = self._hif_name_key(detail_text) or self._match_detail_name_tolerant(detail_text)
            if not matched_key or self._hif_card_name(matched_key) != base:
                return None

            compact = "".join(unicodedata.normalize("NFKC", detail_text).split())
            plus_count = len(compact) - len(compact.rstrip("+"))
            if plus_count >= 2:
                return None
            if plus_count == 1:
                detail_upgraded = True
            elif compact == base:
                detail_upgraded = False
            else:
                return None

            self._record_battle_upgrade_memory(key, detail_upgraded, temp_support=False, from_detail=True)
            self._hif_detail_upgraded[index] = detail_upgraded
            if isinstance(mem_slots, set):
                mem_slots.discard(index)
            logger.debug(f"HIF选牌顺手记强化: {key} upgraded={detail_upgraded}")
            return detail_upgraded
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF选牌顺手记强化忽略异常(index={index}): {exc!r}")
            return None

    def _format_card_label(
        self,
        key: Optional[str],
        upgraded: Optional[bool] = None,
        customized: Optional[bool] = None,
        custom_count: Optional[int] = None,
    ) -> str:
        """统一格式化卡名（兼容 2 参/4 参 _card_label，按 #543 规避假 + 并展示 [定制N]）。"""
        label_fn = getattr(self, "_card_label", None)
        if callable(label_fn):
            try:
                return label_fn(key, upgraded, customized, custom_count)
            except TypeError:
                pass
        if not key:
            return "暂未识别"
        text = str(key)
        is_customized = customized is True
        base_text = text if (upgraded is True or is_customized) else text.rstrip("+")
        if is_customized:
            if isinstance(custom_count, int) and not isinstance(custom_count, bool) and custom_count > 0:
                return f"{base_text}[定制{custom_count}]"
            return f"{base_text}[定制]"
        return base_text

    def _warn_rate_limited(
        self,
        slot: str,
        message: str,
        *,
        signature=None,
        debug_detail: Optional[str] = None,
        interval: float = 15.0,
    ) -> None:
        """高频异常限频告警：同类异常在冷却期内仅记录 debug，避免刷爆前台日志栏。"""
        cache = self.__dict__.setdefault("_hif_warn_rate_cache", {})
        sig = message if signature is None else signature
        clock_fn = getattr(self, "_hif_clock_now", None)
        now = float(clock_fn()) if callable(clock_fn) else time.monotonic()
        last = cache.get(slot)
        if last is not None and last[0] == sig and (now - last[1]) < interval:
            last[2] += 1
            if debug_detail:
                _log_debug(debug_detail)
            return
        out = f"{message}（此前同类告警已省略{last[2]}次）" if (last is not None and last[2] > 0) else message
        cache[slot] = [sig, now, 0]
        logger.warning(out)
        if debug_detail:
            _log_debug(debug_detail)

    @staticmethod
    def _has_score_burst_digits(image) -> bool:
        """仅检测中上部爆发得分大白字（严禁调用 _detect_sidebar_trigger_popup 防金发误报）。"""
        bv = BattleRecognitionMixin._battle_vision()
        if not bv._is_bgr_image(image) or getattr(image, "shape", ())[:2] != (1280, 720):
            return False
        try:
            from extensions.hif.battle_engine import perception as _battle_perception
            fn = getattr(_battle_perception, "_detect_score_burst_digits", None)
            return bool(fn(image)) if callable(fn) else False
        except Exception:  # pylint: disable=broad-except
            return False

    def _hif_box_yolo_label(self, box) -> Optional[str]:
        box4 = _coerce_box4_local(box, require_positive=False)
        if box4 is None:
            return None
        labels = self.__dict__.get("_hif_box_labels")
        if not isinstance(labels, dict):
            return None
        return labels.get(box4)

    def _detect_orange_plus_badge(self, image, box: list) -> Optional[bool]:
        """优先走 battle_vision.detect_orange_plus_badge，兼容实例打桩 _hif_card_orange_plus_badge。"""
        if "_hif_card_orange_plus_badge" in self.__dict__:
            res = self._hif_card_orange_plus_badge(image, box)
            return res if isinstance(res, bool) else None
        fn = getattr(self._battle_vision(), "detect_orange_plus_badge", None)
        if callable(fn):
            res = fn(image, box)
            return res if isinstance(res, bool) else None
        res = self._hif_card_orange_plus_badge(image, box)
        return res if isinstance(res, bool) else None

    def _detect_custom_badge(
        self,
        image,
        box: list,
        *,
        card_kind: str = "hand",
        yolo_label: Optional[str] = None,
    ) -> tuple[Optional[bool], Optional[int]]:
        box4 = _coerce_box4_local(box)
        if box4 is None or image is None:
            return None, None
        box_list = list(box4)
        fn = getattr(self._battle_vision(), "detect_custom_badge", None)
        if not callable(fn):
            return None, None
        try:
            raw = fn(image, box_list, card_kind=card_kind, yolo_label=yolo_label)
        except TypeError:
            try:
                raw = fn(image, box_list)
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"HIF定制标检测异常: {exc!r}")
                return None, None
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF定制标检测异常: {exc!r}")
            return None, None
        if not isinstance(raw, (tuple, list)) or len(raw) < 2:
            return None, None
        flag = raw[0] if isinstance(raw[0], bool) else None
        cnt = raw[1] if isinstance(raw[1], int) and not isinstance(raw[1], bool) and raw[1] > 0 else None
        if flag is not True:
            cnt = None
        return flag, cnt

    def _detect_extra_play_diamond(self, image, box: list, *, yolo_label: Optional[str] = None) -> Optional[bool]:
        box4 = _coerce_box4_local(box)
        if box4 is None or image is None:
            return None
        box_list = list(box4)
        fn = getattr(self._battle_vision(), "detect_extra_play_diamond", None)
        if not callable(fn):
            return None
        try:
            res = fn(image, box_list, yolo_label=yolo_label)
        except TypeError:
            try:
                res = fn(image, box_list)
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"HIF追加使用菱形标检测异常: {exc!r}")
                return None
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF追加使用菱形标检测异常: {exc!r}")
            return None
        return res if isinstance(res, bool) else None

    def _apply_custom_catalog_guard(
        self,
        key: Optional[str],
        customized: Optional[bool],
        custom_count: Optional[int],
        *,
        upgraded: Optional[bool] = None,
    ) -> tuple[Optional[bool], Optional[int]]:
        """目录先验护栏：未强化或不可定制卡拒收 customized=True；超稀有度上限降级 custom_count=None。"""
        if upgraded is False and customized is True:
            return False, None
        if not key:
            return customized, (custom_count if customized is True else None)
        limit_fn = getattr(self, "_card_customization_limit", None)
        limit = limit_fn(key) if callable(limit_fn) else None
        if limit == 0:
            if customized is True:
                return False, None
            return customized, None
        if customized is not True:
            return customized, None
        if (
            limit is not None
            and custom_count is not None
            and (not isinstance(custom_count, int) or isinstance(custom_count, bool) or custom_count <= 0 or custom_count > limit)
        ):
            return True, None
        return True, custom_count

    def _lookup_custom_registry(self, key: Optional[str]) -> Optional[dict]:
        if not key:
            return None
        getter = getattr(common, "get_task_custom_registry", None)
        if not callable(getter):
            return None
        try:
            registry = getter()
        except Exception:  # pylint: disable=broad-except
            return None
        if not isinstance(registry, dict) or not registry:
            return None
        id_map = getattr(self, "_card_id_to_key", None) or {}
        card_id = next((cid for cid, name in id_map.items() if name == key), None)
        if card_id is None:
            base = self._hif_card_name(key)
            card_id = next((cid for cid, name in id_map.items() if self._hif_card_name(name) == base), None)
        if card_id is None:
            return None
        entry = registry.get(card_id)
        if entry is None:
            entry = registry.get(str(card_id))
        return entry if isinstance(entry, dict) else None

    def _enrich_custom_from_registry(
        self,
        key: Optional[str],
        customized: Optional[bool],
        custom_count: Optional[int],
        *,
        upgraded: Optional[bool] = None,
    ) -> tuple[Optional[bool], Optional[int]]:
        if customized is False or (customized is True and custom_count is not None):
            return self._apply_custom_catalog_guard(key, customized, custom_count, upgraded=upgraded)
        entry = self._lookup_custom_registry(key)
        if not entry:
            return self._apply_custom_catalog_guard(key, customized, custom_count, upgraded=upgraded)
        variants = entry.get("variants") if isinstance(entry.get("variants"), list) else []
        valid_counts = sorted({
            v.get("count")
            for v in variants
            if isinstance(v, dict)
            and isinstance(v.get("count"), int)
            and not isinstance(v.get("count"), bool)
            and v.get("count") > 0
        })
        if customized is None and variants and entry.get("uncustomized_possible") is False:
            customized = True
        if customized is True and custom_count is None and len(valid_counts) == 1:
            custom_count = valid_counts[0]
        return self._apply_custom_catalog_guard(key, customized, custom_count, upgraded=upgraded)

    def _classify_card_attributes(
        self,
        image,
        box: Optional[list],
        key: Optional[str],
        raw_text: str,
        *,
        complete: bool = False,
        unclipped: bool = False,
        card_kind: str = "hand",
        yolo_label: Optional[str] = None,
    ) -> tuple[Optional[bool], Optional[bool], Optional[int], Optional[bool], Optional[bool]]:
        """返回 (upgraded, customized, custom_count, temp_support, extra_play_icon)。"""
        compact = "".join(unicodedata.normalize("NFKC", raw_text or "").split())
        plus_count = len(compact) - len(compact.rstrip("+"))
        upgraded: Optional[bool]
        temp_support: Optional[bool]
        if plus_count >= 2:
            temp_support = True
            upgraded = True
            if unclipped and box is not None:
                orange = self._detect_orange_plus_badge(image, box)
                if orange is not None:
                    upgraded = orange
        elif plus_count == 1:
            upgraded = True
            temp_support = None
            if unclipped and box is not None:
                orange = self._detect_orange_plus_badge(image, box)
                if orange is False:
                    upgraded = False
                    temp_support = True
                elif orange is True:
                    upgraded = True
                    temp_support = False
        else:
            upgraded = False if complete else None
            temp_support = False if complete else None
            if unclipped and box is not None:
                orange = self._detect_orange_plus_badge(image, box)
                if upgraded is None and orange is not None:
                    upgraded = orange
                if orange is False:
                    temp_support = False
        if box is not None:
            resolved_label = yolo_label if yolo_label is not None else self._hif_box_yolo_label(box)
            customized, custom_count = self._detect_custom_badge(
                image, box, card_kind=card_kind, yolo_label=resolved_label,
            )
            extra_play = self._detect_extra_play_diamond(image, box, yolo_label=resolved_label)
        else:
            customized, custom_count, extra_play = None, None, None
        customized, custom_count = self._enrich_custom_from_registry(
            key, customized, custom_count, upgraded=upgraded,
        )
        if customized is True:
            upgraded = True
        if upgraded is None and key and not self._is_card_upgradable(key):
            upgraded = False
        return upgraded, customized, custom_count, temp_support, extra_play

    def _close_stray_card_detail(self, context: Context, image) -> bool:
        """检测到残留「スキルカード詳細」弹窗时关闭，避免战斗主循环因 SKIP 持续不可见而死锁。"""
        if context is None or image is None or not callable(getattr(context, "run_recognition", None)):
            return False
        if common._hif_stopping(context):
            return False
        try:
            reco = context.run_recognition("ProduceHIF__ProduceHIFCloseCardDetail", image)
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF本战卡详情补认异常: {exc!r}")
            return False
        if not (reco and getattr(reco, "hit", False)):
            return False
        box = _coerce_box4_local(getattr(reco, "box", None), require_positive=True)
        if box is None:
            best = getattr(reco, "best_result", None)
            box = _coerce_box4_local(getattr(best, "box", None), require_positive=True) if best is not None else None
        logger.warning("HIF战斗: 检测到残留技能卡详情弹窗，尝试关闭以恢复战斗操作")
        if box is not None:
            cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
            return self._click_running(context, cx, cy, delay=0.5)
        run_task = getattr(context, "run_task", None)
        if callable(run_task):
            run_task("ProduceHIF__ProduceHIFCloseCardDetail")
            return self._wait_running(context, 0.5)
        return False

    @classmethod
    def _is_raised_box(cls, box, *, image=None, baseline_y: Optional[int] = None) -> bool:
        """统一抬起判据：常规几何抬起或实图经 battle_vision.is_raised_hand_box 判定（含建议卡 >=8px 小抬起）。"""
        box4 = _coerce_box4_local(box)
        if box4 is None:
            return False
        box_list = list(box4)
        bottom = box_list[1] + box_list[3]
        if box_list[1] <= cls.HIF_RAISED_TOP_MAX and bottom <= cls.HIF_RAISED_BOTTOM_MAX:
            return True
        if image is None:
            return False
        bv = cls._battle_vision()
        if not bv._is_bgr_image(image):
            return False
        ref_y = cls.HIF_HAND_BASELINE_Y if baseline_y is None else int(baseline_y)
        if not bv.is_raised_hand_box(image, box_list, ref_y):
            return False
        if bottom <= cls.HIF_RAISED_BOTTOM_MAX:
            return True
        # 底边未离地（如未选中 suggestions 光晕框 y≈870, bottom>=1133）必须见橙标与详情板才算抬起。
        return bv.detect_select_badge_orange(image, box_list) and bv.panel_title_roi(image) is not None

    def _hif_hand_baseline_y(self, boxes=None) -> int:
        """推算本手未抬起牌的基线纵坐标（取 >=880 的中位数，无有效基线时回退 885）。"""
        ys: list[int] = []
        for b, _ in boxes or ():
            b4 = _coerce_box4_local(b, require_positive=False)
            if b4 is not None:
                ys.append(b4[1])
        for b in self._hif_hand_boxes or ():
            b4 = _coerce_box4_local(b, require_positive=False)
            if b4 is not None:
                ys.append(b4[1])
        resting = sorted(y for y in ys if y >= 880)
        return resting[len(resting) // 2] if resting else self.HIF_HAND_BASELINE_Y

    @classmethod
    def _hif_flight_boxes(cls, results, image=None) -> list[list[int]]:
        """返回屏幕中部飞行动画牌框（300<=y<740），排斥已展开详情白板全宽区内的误框。"""
        bv = cls._battle_vision()
        panel_roi = bv.panel_title_roi(image) if image is not None else None
        flight: list[list[int]] = []
        for row in results or ():
            if getattr(row, "label", None) not in ("cards", "suggestions", "useless"):
                continue
            box4 = _coerce_box4_local(getattr(row, "box", None))
            if box4 is None:
                continue
            try:
                score = float(getattr(row, "score", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            x, y, w, h = box4
            if not (score >= 0.5 and 120 <= w <= 260 and 180 <= h <= 350 and 300 <= y < 740):
                continue
            cand = [x, y, w, h]
            if image is not None and bv.is_detail_panel_false_card(image, cand):
                continue
            if (
                panel_roi is not None
                and panel_roi[0] - 40 <= x
                and x + w <= panel_roi[0] + panel_roi[2] + 40
                and y >= panel_roi[1] - 20
                and y + h <= 850
            ):
                continue
            flight.append(cand)
        return flight

    @classmethod
    def _hif_cards_in_flight(cls, results, image=None) -> bool:
        """检出屏幕中部飞行中动画牌（300<=y<740），并排除详情白板误框避免死等。"""
        return bool(cls._hif_flight_boxes(results, image))

    def _hif_flight_blocks_hand(self, results, image=None) -> bool:
        """飞行动画牌有界拦截：静态舞台误框连出 >=5 帧或持续 >2.5s 自动放行防活锁。"""
        boxes = self._hif_flight_boxes(results, image)
        if not boxes:
            self._hif_flight_started_at = None
            self._hif_flight_static_sig = None
            self._hif_flight_static_count = 0
            return False
        sig = tuple(sorted((round(b[0] / 12), round(b[1] / 12), round(b[2] / 12), round(b[3] / 12)) for b in boxes))
        now = self._hif_clock_now()
        started_at = getattr(self, "_hif_flight_started_at", None)
        if started_at is None:
            started_at = now
            self._hif_flight_started_at = started_at
        if sig == getattr(self, "_hif_flight_static_sig", None):
            self._hif_flight_static_count = getattr(self, "_hif_flight_static_count", 0) + 1
        else:
            self._hif_flight_static_sig = sig
            self._hif_flight_static_count = 1
        if (
            self._hif_flight_static_count >= self.HIF_FLIGHT_STATIC_MAX_FRAMES
            or (now - started_at) > self.HIF_FLIGHT_BLOCK_MAX_SECONDS
        ):
            self._hif_log_changed("hand_flight_ignored", "HIF手牌: 中部疑似静态舞台误框持续超限，放行手牌识别", level="debug")
            return False
        self._hif_log_changed("hand_flight", "HIF手牌: 检测到屏幕中部飞行动画牌，等待手牌落地", level="debug")
        return True

    @classmethod
    def _hif_strip_unchanged(cls, first, second, roi) -> bool:
        """手牌 32px 标题条判稳：±2px 对齐 NCC>=0.99 抗微抖，仅在含暗字墨水时允许 same_title_panel 补判。"""
        bv = cls._battle_vision()
        if bv.title_glyph_unchanged(first, second, roi):
            return True
        aligned = bv.title_ncc_aligned(first, second, roi, shifts=(-2, -1, 0, 1, 2))
        if aligned is not None and aligned >= bv.TITLE_NCC_THRESHOLD:
            return True
        inner = bv.title_inner_roi(roi)
        crop_a = bv._crop_bgr(first, inner) if inner is not None else None
        crop_b = bv._crop_bgr(second, inner) if inner is not None else None
        if (
            crop_a is not None
            and crop_b is not None
            and (crop_a.min(axis=2) < 180).any()
            and (crop_b.min(axis=2) < 180).any()
        ):
            return bv.same_title_panel(first, second, roi=roi)
        return False

    def _hif_screencap(self, context: Context):
        """统一通过 common._hif_nonbattle_screencap 抓图，自动恢复通信弹窗并受 300s 墙钟上限保护。"""
        try:
            return common._hif_nonbattle_screencap(context, max_retry_seconds=self.HIF_SCREENCAP_RETRY_SECONDS)
        except TypeError:
            return common._hif_nonbattle_screencap(context)

    def _hif_clock_now(self) -> float:
        """统一使用恢复时钟，断网重试期间暂停超时计时。"""
        recovery = self.__dict__.get("_hif_recovery", _hif_recovery)
        return recovery.now()

    @staticmethod
    def _wait_running(context: Context, seconds: float, step: float = 0.1) -> bool:
        """优先调用 common.wait_running；未合并时分片睡眠并随时响应 stopping。"""
        if common._hif_stopping(context):
            return False
        if seconds <= 0:
            return True
        fn = getattr(common, "wait_running", None)
        if callable(fn):
            return bool(fn(context, seconds, step=step))
        remaining = float(seconds)
        while remaining > 1e-9:
            if common._hif_stopping(context):
                return False
            chunk = min(step, remaining)
            common.time.sleep(chunk)
            remaining -= chunk
        return not common._hif_stopping(context)

    @staticmethod
    def _click_running(context: Context, x: int, y: int, *, delay: float = 0.0, source_size=None) -> bool:
        """优先调用 common.click_running；未合并时检查 stopping 后点击并等待。"""
        if common._hif_stopping(context):
            return False
        fn = getattr(common, "click_running", None)
        if callable(fn):
            return bool(fn(context, x, y, delay=delay, source_size=source_size))
        job = context.tasker.controller.post_click(x, y)
        job.wait()
        if getattr(job, "succeeded", True) is False:
            return False
        return BattleRecognitionMixin._wait_running(context, delay) if delay > 0 else True

    def _hif_run_ocr_cached(
        self, context: Context, node_name: str, image, roi: list, expected: str, *, skip_uniform: bool = False, **extra,
    ):
        """按 ROI 像素 SHA-256 与上下文短期缓存 OCR；非 ndarray 测试对象直接透传不缓存。"""
        cache = self.__dict__.setdefault("_hif_ocr_cache", {})
        # 绑定当前 context 对象引用，防止短生命周期桩对象回收后 id(context) 地址复用命中过期缓存。
        if self.__dict__.get("_hif_ocr_cache_ctx") is not context:
            cache.clear()
            self._hif_ocr_cache_ctx = context
        bv = self._battle_vision()
        use_cache = True
        if skip_uniform and bv._is_bgr_image(image):
            crop = bv._crop_bgr(image, roi)
            if crop is not None and int(crop.max()) == int(crop.min()):
                use_cache = False
        digest = bv.crop_hash(image, roi) if use_cache else None
        cache_key = None
        if digest is not None:
            cache_key = (id(context), node_name, tuple(roi), expected, tuple(sorted(extra.items())), digest)
            if cache_key in cache:
                return cache[cache_key]
        reco = context.run_recognition(
            node_name, image,
            pipeline_override={node_name: {"recognition": "OCR", "roi": roi, "expected": expected, **extra}},
        )
        if cache_key is not None:
            if len(cache) >= self.OCR_CACHE_MAX:
                cache.pop(next(iter(cache)))
            cache[cache_key] = reco
        return reco

    def _is_hand_flashing(self, image, kept: list, results=None) -> bool:
        """检测抽牌/强化白光或屏幕中部飞行动画牌，避免未落地手牌送入 OCR/详情补认；顺带缓存同帧。"""
        self._hif_last_hand_image = image
        if self._battle_vision().is_hand_flash_frame(image, kept):
            return True
        frame_results = self._hif_last_hand_results if results is None else results
        if frame_results and self._hif_flight_blocks_hand(frame_results, image):
            return True
        return False

    @staticmethod
    def _load_hif_battle_skip(context: Context, battle_number: Optional[int]) -> bool:
        """读取前台「SKIP本战1/2」开关；场次未识别时默认不跳过。"""
        if battle_number not in (1, 2):
            return False
        try:
            node = context.get_node_data(f"ProduceHIF__ProduceHIFBattle{battle_number}Skip")
            return bool(node and node.get("enabled", False))
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF战斗: 读取本战{battle_number} SKIP开关异常，默认不跳过（{e}）")
            _log_debug(f"HIF战斗SKIP开关读取异常详情(battle={battle_number}): {e!r}")
            return False

    def _detect_battle_number(self, context: Context, image, *, allow_ring: bool = True) -> Optional[int]:
        """以战斗开始时的 9/12 回合数与常规色环解算判定本战1/2，兼容续跑并防本战2剩9误判。"""
        self._battle_number_from_ring = False
        self._battle_number_unknown_warned = False
        self._reset_battle_upgrade_memory()
        bv = self._battle_vision()
        ring_attr_map = {1: "vocal", 2: "dance", 3: "visual"}
        current_image = image
        for attempt in range(3):
            turn = self._read_turn_count(context, current_image)
            # 仅常规段且 remaining >= 2 时用无硬限色环校验 total in (9, 12)，破除本战2剩9误判并补齐续跑。
            if (
                allow_ring
                and turn is not None
                and turn >= 2
                and int(getattr(self, "_rollover_epoch", 0) or 0) == 0
                and not self._extra_turn_transition
            ):
                ring = bv.exam_turn_ring(current_image, turn, allow_color_attribute=True)
                if isinstance(ring, dict) and ring.get("remaining_types"):
                    final_attr = ring_attr_map.get(ring["remaining_types"][-1])
                    if final_attr:
                        self._ring_final_attribute = final_attr
                    ring_battle = self.BATTLE_START_TURNS.get(ring.get("limit"))
                    if ring_battle is not None:
                        self._battle_number_from_ring = True
                        limit_val = ring.get("limit")
                        logger.info(f"HIF战斗: 进入本战{ring_battle}（共{limit_val}回合，剩余{turn}回合）")
                        _log_debug(f"HIF战斗详情: 回合色环解算 total={limit_val}(剩余={turn}) → 判定本战{ring_battle}")
                        return ring_battle
            battle_number = self.BATTLE_START_TURNS.get(turn)
            if battle_number is not None:
                logger.info(f"HIF战斗: 进入本战{battle_number}（剩余{turn}回合）")
                return battle_number
            battle_number = self.BATTLE_EARLY_TURNS.get(turn)
            if battle_number is not None:
                logger.info(f"HIF战斗: 进入本战{battle_number}（剩余{turn}回合）")
                _log_debug(f"HIF战斗详情: 首次可读剩余回合数={turn}（开场识别延迟）→ 回退判定本战{battle_number}")
                return battle_number
            if attempt < 2:
                if not self._wait_running(context, 0.4):
                    return None
                fn = common._hif_nonbattle_screencap
                try:
                    current_image = fn(context, max_retry_seconds=300.0)
                except TypeError as exc:
                    if "max_retry_seconds" not in str(exc):
                        raise
                    current_image = fn(context)
        turn_text = self._last_turn_count if self._last_turn_count is not None else "未读到"
        self._battle_number_unknown_warned = True
        logger.warning(
            f"HIF战斗: 未能识别本战场次（当前读取剩余回合：{turn_text}），安全起见不启用SKIP，且本战1/2饮料规则将按保守策略受限"
        )
        return None

    def _in_range(self, box: list) -> bool:
        """校验卡牌Y轴坐标，超出范围视为识别异常，不点击。"""
        return self.CARD_Y_MIN <= box[1] <= self.CARD_Y_MAX

    def _reset_hif_recognition(self, *, preserve_verify_budget: bool = False) -> None:
        self._hif_hand_geometry = ()
        self._hif_hand_boxes = ()
        self._hif_missing_cards = []
        self._hif_missing_card_meta = []
        self._hif_unclear_select_count = 0
        self._hif_detail_keys = {}
        self._hif_detail_upgraded = {}
        self._hif_detail_upgraded_from_memory = set()
        self._hif_detail_custom = {}
        self._hif_detail_temp_support = {}
        self._hif_detail_extra_play = {}
        self._hif_detail_clipped = {}
        self._hif_detail_attempted = set()
        self._hif_box_labels = {}
        self._hif_last_useless_partition = None
        self._hif_last_useless_partition_key = None
        self._hif_play_prefetched = None
        self._hif_last_upgraded = None
        self._hif_last_customized = None
        self._hif_last_custom_count = None
        self._hif_last_temp_support = None
        self._hif_last_extra_play_icon = None
        self._hif_last_was_clipped = False
        self._hif_last_detail_frame = None
        self._hif_last_detail_target_box = None
        self._hif_probe_skip_counts = {}
        self._hif_probe_started_at = None
        self._hif_probe_expired = False
        self._hif_empty_started_at = None
        self._hif_empty_count = 0
        self._hif_empty_timeout_reported = False
        self._hif_skip_reason = None
        self._hif_recognition_turn = None
        self._hif_unusable_signature = None
        self._hif_unusable_count = 0
        self._hif_edge_veto_started_at = None
        self._hif_edge_veto_count = 0
        self._hif_edge_veto_turn = None
        self._hif_flight_started_at = None
        self._hif_flight_static_sig = None
        self._hif_flight_static_count = 0
        self._hif_selection_index = None
        self._hif_unselected_count = 0
        self._last_fast_hud_state = None
        self._last_identified_hand = None
        self._last_identified_hand_turn = None
        self._last_hand_card_count = None
        self._last_useless_boxes = ()
        self._last_full_hand_keys = None
        self._last_full_hand_has_unknown = False
        self._hif_last_hand_count_key = None
        self._hif_full_hand_cache_key = None
        self._hif_full_hand_cache_val = None
        self._hif_diagnostic_saved = set()
        self._hif_selection_pair_saved = False
        self._hif_ocr_cache = {}
        self._hif_ocr_cache_ctx = None
        self._hif_last_title_cache = {}
        self._hif_title_cache_turns = {}
        self._hif_last_hand_image = None
        self._hif_last_hand_results = None
        self._hif_last_frame_results = None
        self._hif_last_select_acted = False
        self._hif_select_prefetched = None
        self._hif_last_selected_snapshot = None
        if not preserve_verify_budget:
            self._hif_verify_reset_counts = {}
        self._reset_card_hand_stability()

    def _hif_valid_hand_result(self, r) -> bool:
        box = _coerce_box4_local(getattr(r, "box", None))
        return bool(
            box is not None
            and getattr(r, "score", 0) >= 0.5
            and self._in_range(box)
            and 0 <= box[0] < 720 and box[2] >= 90
            and 180 <= box[3] <= 330 and box[1] + box[3] <= 1170
        )

    @classmethod
    def _hif_suppressed_by_useless(cls, box: list, score: float, useless_results: list) -> bool:
        bv = cls._battle_vision()
        cx = box[0] + box[2] // 2
        for u in useless_results:
            u_score = getattr(u, "score", 0)
            if u_score < cls.HIF_USELESS_SUPPRESS_MIN_SCORE or u_score < score + cls.HIF_USELESS_SUPPRESS_MARGIN:
                continue
            u_raw = _coerce_box4_local(getattr(u, "box", None))
            if u_raw is None:
                continue
            u_box = bv.trim_overwide_hand_box(list(u_raw), u_score)
            u_cx = u_box[0] + u_box[2] // 2
            if abs(cx - u_cx) <= cls.HIF_USELESS_SUPPRESS_MAX_DX and cls._iou(box, u_box) >= cls.HIF_USELESS_SUPPRESS_MIN_IOU:
                return True
        return False

    def _hif_hand_card_boxes_raw(self, results: list) -> list[list[int]]:
        """提取本帧有效手牌框（cards/suggestions/useless，去过宽裁剪），供亮牌右邻裁切使用。"""
        bv = self._battle_vision()
        boxes: list[list[int]] = []
        for r in results or ():
            if getattr(r, "label", None) not in ("cards", "suggestions", "useless") or not self._hif_valid_hand_result(r):
                continue
            raw = _coerce_box4_local(getattr(r, "box", None))
            if raw is not None:
                boxes.append(bv.trim_overwide_hand_box(list(raw), getattr(r, "score", 0)))
        return boxes

    def _hif_partition_useless(self, results: list, image=None) -> tuple[list, list[tuple[list[int], float]], set[int]]:
        """拆分有效 useless 框为真实不可用与像素救回亮牌；image=None 时不救回以兼容存量单测。"""
        bv = self._battle_vision()
        valid_useless = [
            r for r in results or ()
            if getattr(r, "label", None) == "useless"
            and self._hif_valid_hand_result(r)
        ]
        if image is None or not valid_useless:
            return valid_useless, [], set()
        all_card_boxes = self._hif_hand_card_boxes_raw(results)
        true_useless = []
        rescued_boxes: list[tuple[list[int], float]] = []
        rescued_ids: set[int] = set()
        for r in valid_useless:
            score = getattr(r, "score", 0)
            raw = _coerce_box4_local(getattr(r, "box", None))
            if raw is None:
                continue
            box = bv.trim_overwide_hand_box(list(raw), score)
            if bv.is_bright_playable_hand_card(image, box, neighbor_boxes=all_card_boxes):
                rescued_boxes.append((box, score))
                rescued_ids.add(id(r))
            else:
                true_useless.append(r)
        return true_useless, rescued_boxes, rescued_ids

    def _hif_card_boxes(self, results: list, image=None, *, update_hand_count: bool = True) -> list:
        """建议是手牌属性；归一化裁剪过宽手牌框，高分 useless 压制同槽低分幽灵框，亮牌误判 useless 经像素复核救回。"""
        bv = self._battle_vision()
        partition = self._hif_partition_useless(results, image=image)
        self._hif_last_useless_partition = partition
        self._hif_last_useless_partition_key = (id(results), id(image))
        true_useless, rescued_boxes, _ = partition
        useless_results = [
            r for r in true_useless
            if getattr(r, "score", 0) >= self.HIF_USELESS_SUPPRESS_MIN_SCORE
        ]
        candidates = []
        for r in results or ():
            label = getattr(r, "label", None)
            if label not in ("cards", "suggestions") or not self._hif_valid_hand_result(r):
                continue
            score = getattr(r, "score", 0)
            raw = _coerce_box4_local(getattr(r, "box", None))
            if raw is None:
                continue
            box = bv.trim_overwide_hand_box(list(raw), score)
            if self._hif_suppressed_by_useless(box, score, useless_results):
                continue
            candidates.append((box, score, label))
        if rescued_boxes:
            logged_rescued = [
                (box, score) for box, score in rescued_boxes
                if not any(self._hif_duplicate_box(box, cbox) for cbox, _, _ in candidates)
                or any(
                    self._hif_duplicate_box(box, cbox)
                    and score >= self.HIF_USELESS_SUPPRESS_MIN_SCORE
                    and score >= cscore + self.HIF_USELESS_SUPPRESS_MARGIN
                    for cbox, cscore, _ in candidates
                )
            ]
            candidates.extend((box, score, "cards") for box, score in rescued_boxes)
            if logged_rescued:
                boxes_text = ", ".join(f"{box}:{score:.2f}" for box, score in logged_rescued)
                sig = (
                    getattr(self, "_last_turn_count", None),
                    tuple(sorted(round((box[0] + box[2] / 2) / 20) for box, _ in logged_rescued)),
                )
                self._hif_log_changed(
                    "hand_useless_rescue",
                    f"HIF手牌救回: 检测到{len(logged_rescued)}张可出亮卡，已恢复可用",
                    signature=sig,
                )
                _log_debug(f"HIF手牌救回详情: [{boxes_text}]")
        kept = []
        labels_by_box: dict[tuple[int, int, int, int], str] = {}
        for box, score, label in sorted(
            candidates,
            key=lambda item: (item[1] >= 0.75, item[0][2] * item[0][3], item[1]),
            reverse=True,
        ):
            if not any(self._hif_duplicate_box(box, other) for other, _ in kept):
                kept.append((box, score))
                labels_by_box[tuple(int(v) for v in box[:4])] = label
        self._hif_box_labels = labels_by_box
        sorted_kept = sorted(kept, key=lambda item: item[0][0] + item[0][2] // 2)
        if update_hand_count:
            self._update_hand_card_count(sorted_kept, results, image=image)
        return sorted_kept

    def _dedup_true_useless_boxes(self, true_useless: list, kept_boxes=()) -> tuple[tuple[int, int, int, int], ...]:
        bv = self._battle_vision()
        candidates = []
        for r in true_useless or ():
            direct_box = _coerce_box4_local(r) if not hasattr(r, "box") else None
            if direct_box is not None:
                box = list(direct_box)
                score = 1.0
            else:
                raw_box = _coerce_box4_local(getattr(r, "box", None))
                if raw_box is None:
                    continue
                score = float(getattr(r, "score", 0.0) or 0.0)
                box = bv.trim_overwide_hand_box(list(raw_box), score)
            candidates.append((box, score))
        unique: list[list[int]] = []
        for box, _ in sorted(
            candidates,
            key=lambda item: (item[1] >= 0.75, item[0][2] * item[0][3], item[1]),
            reverse=True,
        ):
            if any(self._hif_duplicate_box(box, kb) for kb in kept_boxes):
                continue
            if not any(self._hif_duplicate_box(box, ub) for ub in unique):
                unique.append(box)
        unique.sort(key=lambda b: b[0] + b[2] // 2)
        return tuple((int(b[0]), int(b[1]), int(b[2]), int(b[3])) for b in unique)

    def _update_hand_card_count(
        self,
        kept: list,
        results: Optional[list] = None,
        *,
        image=None,
        flashing: Optional[bool] = None,
        no_cards_confirmed: bool = False,
    ) -> Optional[int]:
        """更新去重后的真实不可用卡框与手牌总张数（任一门禁不满足时 Fail-Safe 置 None）。"""
        bv = self._battle_vision()
        playable_boxes: list[list[int]] = []
        for item in kept or ():
            if isinstance(item, tuple) and item:
                b4 = _coerce_box4_local(item[0])
                if b4 is not None:
                    playable_boxes.append(list(b4))
                    continue
            if isinstance(item, dict):
                b4 = _coerce_box4_local(item.get("box"))
                if b4 is not None:
                    playable_boxes.append(list(b4))
                    continue
            b4 = _coerce_box4_local(item)
            if b4 is not None:
                playable_boxes.append(list(b4))

        if results is not None:
            cached_part = (
                self._hif_last_useless_partition
                if getattr(self, "_hif_last_useless_partition_key", None) == (id(results), id(image))
                else None
            )
            if cached_part is None:
                cached_part = self._hif_partition_useless(results, image=image)
                self._hif_last_useless_partition = cached_part
                self._hif_last_useless_partition_key = (id(results), id(image))
            true_useless = cached_part[0]
            useless_boxes = self._dedup_true_useless_boxes(true_useless, kept_boxes=playable_boxes)
            self._last_useless_boxes = useless_boxes
            useless_strong = [
                r for r in true_useless
                if getattr(r, "score", 0) >= self.HIF_USELESS_SUPPRESS_MIN_SCORE
            ]
            relaxed_candidates = self._hif_relaxed_edge_playable_results(results, useless_strong)
            has_relaxed_edge = any(
                not any(self._hif_duplicate_box(rbox, pbox) for pbox in playable_boxes)
                and not any(self._hif_duplicate_box(rbox, list(ubox)) for ubox in useless_boxes)
                for rbox, _ in relaxed_candidates
            )
            has_flight_boxes = bool(self._hif_flight_boxes(results, image=image))
        else:
            useless_boxes = tuple(getattr(self, "_last_useless_boxes", ()) or ())
            has_relaxed_edge = False
            has_flight_boxes = False

        card_detail_open = bool(
            self._hif_selection_index is not None
            or (bv._is_bgr_image(image) and bv.panel_title_roi(image) is not None)
        )
        if flashing is None:
            all_boxes = playable_boxes + [list(u) for u in useless_boxes]
            is_flashing = bool(bv._is_bgr_image(image) and all_boxes and bv.is_hand_flash_frame(image, all_boxes))
        else:
            is_flashing = bool(flashing)

        rest_geometry_ok = True
        if playable_boxes or useless_boxes:
            try:
                from extensions.hif.battle_engine.settle import check_canonical_rest_geometry
                hand_items = [
                    {"box": b, "yolo_label": self._hif_box_yolo_label(b) or "cards"}
                    for b in playable_boxes
                ] + [
                    {"box": list(u), "yolo_label": "useless"}
                    for u in useless_boxes
                ]
                rest_geometry_ok = bool(check_canonical_rest_geometry(hand_items).ok)
            except Exception:  # pylint: disable=broad-except
                rest_geometry_ok = True

        infer_fn = getattr(bv, "infer_hand_card_count", None)
        if callable(infer_fn):
            kwargs = {
                "card_detail_open": card_detail_open,
                "flashing": is_flashing,
                "has_flight_boxes": has_flight_boxes,
                "has_relaxed_edge": has_relaxed_edge,
                "rest_geometry_ok": rest_geometry_ok,
            }
            if no_cards_confirmed:
                kwargs["no_cards_confirmed"] = True
            try:
                count = infer_fn(playable_boxes, useless_boxes, **kwargs)
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"HIF手牌总张数推断异常: {exc!r}")
                count = None
            self._last_hand_card_count = count if (type(count) is int and count >= 0) else None
        else:
            self._last_hand_card_count = None
        self._hif_last_hand_count_key = (id(results), id(image), len(playable_boxes))
        return self._last_hand_card_count

    def _collect_pull_source_pairs(self) -> list[tuple[Optional[str], dict]]:
        """汇总全部编排反向检索配置（兼容 _iter_pull_sources、_sequence_pull_sources 与 _sequences[k].pull_source）。"""
        pairs: list[tuple[Optional[str], dict]] = []
        seen_ids: set[int] = set()
        seen_keys: set[tuple[Optional[str], Optional[str]]] = set()

        def _add(source_name: Optional[str], item) -> None:
            if not isinstance(item, dict) or id(item) in seen_ids:
                return
            resolved_source = source_name or (
                item.get("source_name") if isinstance(item.get("source_name"), str) else None
            )
            seq_id = item.get("seq_id") if isinstance(item.get("seq_id"), str) and item.get("seq_id") else None
            logical_key = (resolved_source, seq_id) if (resolved_source or seq_id) else None
            if logical_key is not None and (
                logical_key in seen_keys
                or (resolved_source is not None and (resolved_source, None) in seen_keys)
            ):
                return
            seen_ids.add(id(item))
            if logical_key is not None:
                seen_keys.add(logical_key)
                if resolved_source is not None:
                    seen_keys.add((resolved_source, None))
            pairs.append((resolved_source, item))

        iter_fn = getattr(self, "_iter_pull_sources", None)
        if callable(iter_fn):
            try:
                for entry in iter_fn() or ():
                    if isinstance(entry, dict):
                        _add(None, entry)
                    elif isinstance(entry, (tuple, list)):
                        src = next((p for p in entry if isinstance(p, str) and p), None)
                        for part in entry:
                            if isinstance(part, dict):
                                _add(src, part)
            except Exception:  # pylint: disable=broad-except
                pass

        pull_map = getattr(self, "_sequence_pull_sources", None)
        if isinstance(pull_map, dict):
            for key, val in pull_map.items():
                src = key if isinstance(key, str) and key else None
                if isinstance(val, dict):
                    _add(src, val)
                elif isinstance(val, (list, tuple)):
                    for item in val:
                        _add(src, item)
        elif isinstance(pull_map, (list, tuple)):
            for item in pull_map:
                _add(None, item)

        seqs = getattr(self, "_sequences", None)
        if isinstance(seqs, dict):
            for key, rule in seqs.items():
                if isinstance(rule, dict):
                    ps = rule.get("pull_source")
                    if isinstance(ps, dict):
                        _add(key if isinstance(key, str) and key else None, ps)
        return pairs

    def _strategy_needs_full_hand_keys(self) -> bool:
        """仅当策略配置了 hand_excludes 或编排 pull_source 时才惰性扫描灰卡。"""
        needs_fn = getattr(self, "_needs_full_hand_identification", None)
        if callable(needs_fn):
            try:
                if needs_fn():
                    return True
            except Exception:  # pylint: disable=broad-except
                pass
        for rule in getattr(self, "_drink_hud_rules", None) or ():
            if not isinstance(rule, dict):
                continue
            if (
                rule.get("hand_excludes_card_ids")
                or rule.get("hand_excludes_card_names")
                or rule.get("make_hand_room") is True
            ):
                return True
        for rules in (getattr(self, "card_hud_rules", None) or {}).values():
            if not isinstance(rules, (list, tuple)):
                continue
            for rule in rules:
                if isinstance(rule, dict) and (
                    rule.get("hand_excludes_card_ids") or rule.get("hand_excludes_card_names")
                ):
                    return True
        for _src, ps in self._collect_pull_source_pairs():
            if ps.get("drink_ids") or ps.get("drink_names"):
                return True
        return False

    def _has_make_hand_room_rules(self, identified: Optional[list] = None) -> bool:
        for rule in getattr(self, "_drink_hud_rules", None) or ():
            if isinstance(rule, dict) and rule.get("make_hand_room") is True:
                return True
        for source_name, ps in self._collect_pull_source_pairs():
            if ps.get("make_hand_room") is True and self._pull_source_needed_for_hand(source_name, ps, identified):
                return True
        return False

    def _identify_useless_box_zero_click(
        self,
        image,
        box: list[int] | tuple[int, int, int, int],
        all_boxes: list[tuple[list[int], float]],
    ) -> Optional[str]:
        """零点击识别单张不可用灰卡（仅活卡库 + 进程内 rec.onnx，严禁点开卡详情）。"""
        bv = self._battle_vision()
        if not bv._is_bgr_image(image):
            return None
        engine = self._get_battle_perception_engine()
        if engine is None:
            return None
        ubox = [int(v) for v in box[:4]]
        bx, _, bw, _ = ubox
        label_right = self._hif_label_right_from_boxes(ubox, all_boxes)
        vis_w = bw
        clipped = False
        if label_right is not None and label_right - bx - 2 < bw:
            vis_w = label_right - bx - 2
            clipped = True
        vis_right = bx + max(0, vis_w)
        task_id = self._current_battle_task_id()

        art_res = None
        match_fn = getattr(engine, "match_card_art", None)
        if callable(match_fn):
            try:
                art_res = match_fn(
                    image,
                    ubox,
                    task_id=task_id,
                    base_dir=common.BASE_DIR,
                    yolo_label="useless",
                    vis_right=vis_right,
                )
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"HIF灰卡图库匹配异常: {exc!r}")
                art_res = None
            if isinstance(art_res, dict) and art_res.get("card_id") is not None and art_res.get("key"):
                resolved = self._resolve_gallery_key_to_index(art_res["key"])
                return resolved or str(art_res["key"])

        has_rec = getattr(engine, "has_rec_model", None)
        if (
            callable(has_rec)
            and has_rec()
            and not (isinstance(art_res, dict) and art_res.get("flashing"))
            and vis_w >= self.HIF_CLIPPED_NAME_MIN_WIDTH
        ):
            roi = bv.title_strip_roi(ubox, label_right)
            title_crop = bv._crop_bgr(image, roi) if roi is not None else None
            if title_crop is not None:
                try:
                    rec_text, _min_p, mean_p = engine.recognize_title_crop(title_crop)
                except Exception as exc:  # pylint: disable=broad-except
                    logger.debug(f"HIF灰卡rec.onnx识别异常: {exc!r}")
                    return None
                if rec_text and float(mean_p) >= self._REC_ONNX_MIN_MEAN_PROB:
                    catalog_keys = tuple(
                        dict.fromkeys(k for entries in self._hif_name_index.values() for k in entries if k)
                    )
                    full_catalog_keys = self._hif_full_catalog_keys() or catalog_keys
                    prefix_parents = self._hif_prefix_parent_bases(full_catalog_keys)
                    matched, _ = self._match_single_text_to_name_index(
                        rec_text,
                        clipped=clipped,
                        confidence=float(mean_p),
                        catalog_keys=catalog_keys,
                        full_catalog_keys=full_catalog_keys,
                        prefix_parents=prefix_parents,
                    )
                    if matched is not None:
                        return matched
                    fallback_keys = tuple(
                        dict.fromkeys(
                            [
                                *(v for v in (getattr(self, "_card_id_to_key", None) or {}).values() if v),
                                *full_catalog_keys,
                            ]
                        )
                    )
                    if fallback_keys:
                        return self._card_fallback().match_card_name_tolerant(
                            rec_text,
                            fallback_keys,
                            clipped=clipped,
                            confidence=float(mean_p),
                            full_catalog_keys=fallback_keys,
                        )
        return None

    def _identify_full_hand_keys(
        self,
        context: Context,
        image,
        identified: Optional[list] = None,
        *,
        force_scan_useless: Optional[bool] = None,
    ) -> tuple[set[str], bool]:
        """惰性汇总全手牌卡名（含不可用灰卡零点击补识）；任一槽未识出即返回 has_unknown=True。"""
        _ = context
        hand_items = identified if identified is not None else (getattr(self, "_last_identified_hand", None) or ())
        keys: set[str] = set()
        has_unknown = False
        playable_sig: list[Optional[str]] = []
        for card in hand_items:
            key = card.get("key") if isinstance(card, dict) else getattr(card, "key", None)
            if isinstance(key, str) and key:
                keys.add(key)
                playable_sig.append(key)
            else:
                has_unknown = True
                playable_sig.append(None)

        useless_boxes = tuple(getattr(self, "_last_useless_boxes", ()) or ())
        if not useless_boxes:
            return keys, has_unknown

        should_scan = (
            self._strategy_needs_full_hand_keys()
            if force_scan_useless is None
            else bool(force_scan_useless)
        )
        if not should_scan:
            return keys, True

        cache_key = (id(image) if image is not None else None, useless_boxes, tuple(playable_sig))
        if getattr(self, "_hif_full_hand_cache_key", None) == cache_key:
            cached = getattr(self, "_hif_full_hand_cache_val", None)
            if isinstance(cached, tuple) and len(cached) == 2:
                return set(cached[0]), bool(cached[1])

        all_boxes: list[tuple[list[int], float]] = []
        for card in hand_items:
            if not isinstance(card, dict):
                continue
            b4 = _coerce_box4_local(card.get("box"))
            if b4 is not None:
                all_boxes.append((list(b4), 1.0))
        all_boxes.extend((list(ubox), 1.0) for ubox in useless_boxes)

        for ubox in useless_boxes:
            ukey = self._identify_useless_box_zero_click(image, ubox, all_boxes)
            if isinstance(ukey, str) and ukey:
                keys.add(ukey)
            else:
                has_unknown = True

        self._hif_full_hand_cache_key = cache_key
        self._hif_full_hand_cache_val = (frozenset(keys), has_unknown)
        return keys, has_unknown

    @classmethod
    def _hif_duplicate_box(cls, box: list, other: list) -> bool:
        # 选中牌抬起后会遮住邻牌；只去掉至少半数落在另一框内的重复框/窄条。
        area, other_area = box[2] * box[3], other[2] * other[3]
        iou = cls._iou(box, other)
        intersection = iou * (area + other_area) / (1 + iou)
        return intersection >= min(area, other_area) * 0.50

    @classmethod
    def _hif_slot_in_place(cls, box: list, old_box: list) -> bool:
        """原地判据：常规中心偏移 <=15px，或左缘不动 (<=8px) 且宽度扩展致中心偏移 <=30px。"""
        cx = box[0] + box[2] // 2
        old_cx = old_box[0] + old_box[2] // 2
        dx = abs(cx - old_cx)
        return dx <= cls.HIF_OCCLUDED_X_TOLERANCE or (abs(box[0] - old_box[0]) <= 8 and dx <= 30)

    @staticmethod
    def _hif_geometry(boxes: list) -> tuple:
        return tuple(box[0] + box[2] // 2 for box, _ in boxes)

    def _hif_same_geometry(self, boxes: list) -> bool:
        current = self._hif_geometry(boxes)
        return len(current) == len(self._hif_hand_geometry) and all(
            abs(old - new) <= self.CARD_HAND_X_TOLERANCE
            for old, new in zip(self._hif_hand_geometry, current))

    def _hif_fill_occluded(self, kept: list, results: list, image=None) -> list:
        """抬起的选中牌遮住已识别邻牌、使其多数帧漏检时，按其原卡位补回本帧手牌。

        仅在其余卡位原地不动、相邻牌明显抬起、该卡位没有高置信度不可用框时补回；
        换手或卡牌变为不可用时不补。补回的牌点选时仍须 SELECT 与详情连续两帧确认。
        """
        self._hif_last_hand_results = results
        previous = self._hif_hand_boxes
        if len(previous) < 3 or len(kept) != len(previous) - 1:
            return kept
        mapping = {}
        for box, _ in kept:
            slots = [old for old, other in enumerate(previous)
                     if self._hif_slot_in_place(box, other) and old not in mapping.values()]
            if len(slots) != 1:
                return kept
            mapping[tuple(box)] = slots[0]
        missing = next(old for old in range(len(previous)) if old not in mapping.values())
        key = self._hif_detail_keys.get(missing)
        slot = list(previous[missing])
        raised = any(old in (missing - 1, missing + 1) and slot[1] - box[1] >= self.HIF_RAISED_Y
                     for box, old in mapping.items())
        bv = self._battle_vision()
        all_card_boxes = self._hif_hand_card_boxes_raw(results)
        if image is not None and kept:
            all_card_boxes.extend(list(box) for box, _ in kept)
        unusable = False
        for r in results or ():
            if (
                getattr(r, "label", None) != "useless"
                or getattr(r, "score", 0) < 0.8
                or not self._hif_valid_hand_result(r)
            ):
                continue
            raw_box = _coerce_box4_local(getattr(r, "box", None))
            if raw_box is None:
                continue
            trimmed = bv.trim_overwide_hand_box(list(raw_box), getattr(r, "score", 0))
            if not self._hif_duplicate_box(trimmed, slot):
                continue
            if image is not None and bv.is_bright_playable_hand_card(image, trimmed, neighbor_boxes=all_card_boxes):
                continue
            unusable = True
            break
        if not key or not raised or unusable:
            return kept
        self._hif_log_changed("hand_occluded", f"HIF手牌: 「{key}」被抬起的邻牌遮挡漏检，按原卡位补回 box={slot}",
                              signature=(self._last_turn_count, key, missing), level="debug")
        return sorted(kept + [(slot, 0.5)], key=lambda item: item[0][0] + item[0][2] // 2)

    def _hif_match_slots(self, boxes: list, current: tuple, ref_boxes: list, ref_geometry: list,
                         *, allowed_new=None, used_old=None) -> dict:
        mapping = {}
        taken_old = set(used_old or ())
        allowed = set(range(len(boxes))) if allowed_new is None else set(allowed_new)
        pairs = sorted((abs(x - cx), index, old)
                       for index, cx in enumerate(current) if index in allowed
                       for old, x in enumerate(ref_geometry) if old not in taken_old
                       and abs(x - cx) <= self.HIF_PREVIEW_X_TOLERANCE)
        for _, index, old in pairs:
            if index not in mapping and old not in taken_old:
                mapping[index] = old
                taken_old.add(old)
        # 末张牌可能只剩右侧窄条，中心会偏移超过 45px；仅接受一对一的半框重叠。
        overlap = {index: [old for old, previous in enumerate(ref_boxes)
                           if old not in taken_old and self._hif_duplicate_box(box, previous)]
                   for index, (box, _) in enumerate(boxes) if index in allowed and index not in mapping}
        for index, matches in overlap.items():
            if len(matches) == 1 and sum(matches[0] in others for others in overlap.values()) == 1:
                mapping[index] = matches[0]
                taken_old.add(matches[0])
        return mapping

    def _hif_bind_hand(self, boxes: list) -> None:
        current = self._hif_geometry(boxes)
        previous_boxes = list(self._hif_hand_boxes)
        previous_geometry = list(self._hif_hand_geometry)
        previous_keys = dict(self._hif_detail_keys)
        previous_upgraded = dict(self._hif_detail_upgraded)
        previous_upgraded_from_memory = set(getattr(self, "_hif_detail_upgraded_from_memory", ()))
        previous_custom = dict(getattr(self, "_hif_detail_custom", {}))
        previous_temp_support = dict(getattr(self, "_hif_detail_temp_support", {}))
        previous_extra_play = dict(getattr(self, "_hif_detail_extra_play", {}))
        previous_clipped = dict(getattr(self, "_hif_detail_clipped", {}))
        previous_attempted = set(self._hif_detail_attempted)
        previous_titles = dict(getattr(self, "_hif_last_title_cache", {}))
        previous_title_turns = dict(getattr(self, "_hif_title_cache_turns", {}))
        previous_probe_skips = dict(getattr(self, "_hif_probe_skip_counts", {}))
        previous_visible_count = len(previous_boxes)

        # 先匹配可见旧槽位以判断是否换手，避免换手后用过期漏框身份污染新卡。
        mapping = self._hif_match_slots(boxes, current, previous_boxes, previous_geometry)
        shifted_visible = sum(
            1 for new, old in mapping.items()
            if not self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
        )
        visible_hand_changed = (
            previous_visible_count > 0
            and (
                len(mapping) == 0
                or shifted_visible >= 2
                or (
                    len(mapping) == 1
                    and shifted_visible == 1
                    and not self._is_raised_box(boxes[next(iter(mapping))][0])
                )
            )
        )
        # 确认整手位移换手时清空旧映射，阻断旧卡详情/标题缓存串位。
        if visible_hand_changed:
            mapping = {}

        previous_ttls = {i: self.HIF_MISSING_CARD_TTL for i in range(previous_visible_count)}
        if not visible_hand_changed and self._hif_missing_cards:
            missing_start = len(previous_boxes)
            prev_meta_list = getattr(self, "_hif_missing_card_meta", None)
            has_meta_list = isinstance(prev_meta_list, list) and len(prev_meta_list) == len(self._hif_missing_cards)
            for idx, item in enumerate(self._hif_missing_cards):
                custom_info = None
                temp_support = None
                extra_play = None
                if len(item) >= 6:
                    box, key, upgraded, attempted, title_cache, ttl = item[:6]
                else:
                    box, key, attempted = item[:3]
                    upgraded, title_cache, ttl = None, None, self.HIF_MISSING_CARD_TTL
                if has_meta_list and isinstance(prev_meta_list[idx], tuple) and len(prev_meta_list[idx]) == 3:
                    custom_info, temp_support, extra_play = prev_meta_list[idx]
                elif isinstance(title_cache, tuple) and len(title_cache) >= 9:
                    custom_info, temp_support, extra_play = self._unpack_title_cache_meta(title_cache)
                if ttl <= 0:
                    continue
                old = len(previous_boxes)
                previous_boxes.append(box)
                previous_geometry.append(box[0] + box[2] // 2)
                previous_ttls[old] = ttl
                if key:
                    previous_keys[old] = key
                if upgraded is not None:
                    previous_upgraded[old] = upgraded
                if custom_info is not None:
                    previous_custom[old] = custom_info
                if temp_support is not None:
                    previous_temp_support[old] = temp_support
                if extra_play is not None:
                    previous_extra_play[old] = extra_play
                if attempted:
                    previous_attempted.add(old)
                if title_cache is not None:
                    previous_titles[old] = title_cache
            unmatched_new = [i for i in range(len(boxes)) if i not in mapping]
            if unmatched_new and len(previous_boxes) > missing_start:
                restored = self._hif_match_slots(
                    boxes, current, previous_boxes, previous_geometry,
                    allowed_new=unmatched_new, used_old=set(range(missing_start)),
                )
                if previous_visible_count == 0:
                    restored = {
                        new: old for new, old in restored.items()
                        if self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
                    }
                mapping.update(restored)

        shifted_all = sum(
            1 for new, old in mapping.items()
            if not self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
        )
        raised_shift_only = (
            shifted_all == 1
            and any(
                not self._hif_slot_in_place(boxes[new][0], previous_boxes[old])
                and (self._is_raised_box(boxes[new][0]) or self._is_raised_box(previous_boxes[old]))
                for new, old in mapping.items()
            )
        )
        in_place_ok = (
            not visible_hand_changed
            and len(mapping) > 0
            and (shifted_all == 0 or (shifted_all == 1 and (len(mapping) >= 3 or raised_shift_only)))
        )
        if in_place_ok:
            next_missing = []
            next_missing_meta = []
            for old, box in enumerate(previous_boxes):
                if old in mapping.values():
                    continue
                if old not in previous_keys and old not in previous_attempted:
                    continue
                ttl = self.HIF_MISSING_CARD_TTL if old < previous_visible_count else previous_ttls[old] - 1
                if ttl > 0:
                    next_missing.append((
                        list(box),
                        previous_keys.get(old),
                        previous_upgraded.get(old),
                        old in previous_attempted,
                        previous_titles.get(old),
                        ttl,
                    ))
                    next_missing_meta.append((
                        previous_custom.get(old),
                        previous_temp_support.get(old),
                        previous_extra_play.get(old),
                    ))
            self._hif_missing_cards = next_missing
            self._hif_missing_card_meta = next_missing_meta
        else:
            self._hif_missing_cards = []
            self._hif_missing_card_meta = []
            self._hif_unclear_select_count = 0

        self._hif_detail_keys = {new: previous_keys[old] for new, old in mapping.items() if old in previous_keys}
        self._hif_detail_upgraded = {new: previous_upgraded[old] for new, old in mapping.items() if old in previous_upgraded}
        self._hif_detail_upgraded_from_memory = {
            new for new, old in mapping.items() if old in previous_upgraded_from_memory
        }
        self._hif_detail_custom = {new: previous_custom[old] for new, old in mapping.items() if old in previous_custom}
        self._hif_detail_temp_support = {
            new: previous_temp_support[old] for new, old in mapping.items() if old in previous_temp_support
        }
        self._hif_detail_extra_play = {
            new: previous_extra_play[old] for new, old in mapping.items() if old in previous_extra_play
        }
        self._hif_detail_clipped = {
            new: previous_clipped[old] for new, old in mapping.items() if old in previous_clipped
        }
        self._hif_detail_attempted = {new for new, old in mapping.items() if old in previous_attempted}
        self._hif_last_title_cache = {new: previous_titles[old] for new, old in mapping.items() if old in previous_titles}
        self._hif_title_cache_turns = {new: previous_title_turns[old] for new, old in mapping.items() if old in previous_title_turns}
        self._hif_probe_skip_counts = {new: previous_probe_skips[old] for new, old in mapping.items() if old in previous_probe_skips}
        self._hif_selection_index = next((new for new, old in mapping.items()
                                         if old == self._hif_selection_index), None)
        self._hif_hand_geometry = current
        self._hif_hand_boxes = tuple(list(box) for box, _ in boxes)
        if boxes:
            self._hif_edge_veto_started_at = None
            self._hif_edge_veto_count = 0
            self._hif_edge_veto_turn = None

    @staticmethod
    def _load_hif_debug(context: Context) -> bool:
        """读取内部节点 ProduceHIF__ProduceHIFDebug（由前台「设置 → 启用保存截图 (用于调试)」通过 pipeline_override 联动控制）。"""
        try:
            node = context.get_node_data("ProduceHIF__ProduceHIFDebug")
            return isinstance(node, dict) and node.get("enabled") is True
        except Exception as exc:
            logger.warning(f"HIF调试截图: 设置读取失败，已关闭调试截图保存（{exc}）")
            _log_debug(f"HIF调试截图设置读取异常详情: {exc!r}")
            return False

    def _hif_log_detection(self, image, results: list, reason: str) -> None:
        bucket = (reason or "").split(":", 1)[0]
        saved = getattr(self, "_hif_diagnostic_saved", None)
        if not isinstance(saved, set):
            saved = set()
            self._hif_diagnostic_saved = saved
        if bucket in saved:
            return
        saved.add(bucket)
        detected = ", ".join(f"{r.label}{list(r.box)}:{r.score:.2f}" for r in results or ())
        shot = ""
        if self._hif_debug_enabled and image is not None:
            try:
                folder = os.path.join(common.BASE_DIR, "debug", "custom", "hif_cards")
                path = os.path.join(folder, f"{time.time_ns()}.png")
                if common.save_debug_png(path, image):
                    shot = f"，截图={path}"
            except Exception as exc:  # 诊断失败不能阻止战斗。
                logger.warning(f"HIF手牌: 诊断截图保存失败（{exc}）")
                _log_debug(f"HIF手牌诊断截图保存异常详情: {exc!r}")
        _log_debug(f"HIF手牌诊断: {reason}，检测结果=[{detected}]{shot}")

    def _hif_relaxed_edge_playable_results(self, results: list, useless_strong: list) -> list:
        """放宽宽度边缘牌（20<=w<=220, score>=0.65），用于否决常规宽手牌为空时的全 useless 误跳。"""
        bv = self._battle_vision()
        relaxed = []
        for r in results or ():
            if getattr(r, "label", None) not in ("cards", "suggestions"):
                continue
            raw_box = _coerce_box4_local(getattr(r, "box", None))
            if raw_box is None:
                continue
            try:
                score = float(getattr(r, "score", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if score < self.HIF_EDGE_CARD_MIN_SCORE:
                continue
            box = bv.trim_overwide_hand_box(list(raw_box), score)
            if not (
                self._in_range(box)
                and 0 <= box[0] < 720
                and self.HIF_EDGE_CARD_MIN_WIDTH <= box[2] <= self.HIF_EDGE_CARD_MAX_WIDTH
                and 180 <= box[3] <= 330
                and box[1] + box[3] <= 1170
            ):
                continue
            if self._hif_suppressed_by_useless(box, score, useless_strong):
                continue
            if any(
                getattr(u, "score", 0) >= score + self.HIF_USELESS_SUPPRESS_MARGIN
                and self._hif_duplicate_box(box, bv.trim_overwide_hand_box(u.box, getattr(u, "score", 0)))
                for u in useless_strong
            ):
                continue
            relaxed.append((box, score))
        return relaxed

    def _hif_no_playable_hand(
        self,
        context: Context,
        image,
        results: list,
        *,
        current_turn: Optional[int] = None,
        drink_detail_checked: bool = False,
        skip_confirmed: bool = False,
        useless_partition=None,
    ) -> bool:
        """仅确认无牌或整手游戏内不可用牌时允许空过；识别不明继续观察，严禁二次驱动回合状态机。"""
        self._hif_skip_reason = None
        if not drink_detail_checked and image is not None and self._is_drink_detail_open(context, image):
            self._hif_empty_started_at = None
            self._hif_empty_count = 0
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0
            self._hif_edge_veto_started_at = None
            self._hif_edge_veto_count = 0
            self._hif_edge_veto_turn = None
            return False
        if self._hif_flight_blocks_hand(results, image):
            self._reset_card_hand_stability()
            self._hif_empty_started_at = None
            self._hif_empty_count = 0
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0
            self._hif_edge_veto_started_at = None
            self._hif_edge_veto_count = 0
            self._hif_edge_veto_turn = None
            return False
        self._reset_card_hand_stability()
        now = self._hif_clock_now()
        if self._hif_empty_started_at is None:
            self._hif_empty_started_at = now
        # 任何有效手牌框（含游戏内不可用牌）都否决“无手牌”判断；同步过滤被高分 useless 压制的同槽幽灵框，
        # 并对称排除经像素救回的亮牌误判 useless，防止单牌/整手亮牌误判「游戏内不可用」空过。
        raw_hand = [
            r for r in results or ()
            if getattr(r, "label", None) in ("cards", "suggestions", "useless")
            and self._hif_valid_hand_result(r)
        ]
        if useless_partition is not None:
            true_useless, _, rescued_ids = useless_partition
        else:
            true_useless, _, rescued_ids = self._hif_partition_useless(results, image=image)
        useless_strong = [
            r for r in true_useless
            if getattr(r, "score", 0) >= self.HIF_USELESS_SUPPRESS_MIN_SCORE
        ]
        bv = self._battle_vision()
        hand = [
            r for r in raw_hand
            if r.label == "useless"
            or not self._hif_suppressed_by_useless(bv.trim_overwide_hand_box(r.box, r.score), r.score, useless_strong)
        ]
        turn = current_turn if current_turn is not None else self._last_turn_count
        unusable = bool(hand) and all(r.label == "useless" and id(r) not in rescued_ids for r in hand)
        if unusable or not hand:
            relaxed_edge = self._hif_relaxed_edge_playable_results(results, useless_strong)
            if relaxed_edge:
                if (
                    getattr(self, "_hif_edge_veto_started_at", None) is None
                    or getattr(self, "_hif_edge_veto_turn", None) != turn
                ):
                    self._hif_edge_veto_started_at = now
                    self._hif_edge_veto_count = 0
                    self._hif_edge_veto_turn = turn
                if (
                    self._hif_edge_veto_count < self.HIF_EDGE_VETO_MAX_FRAMES
                    and (now - self._hif_edge_veto_started_at) <= self.HIF_EDGE_VETO_MAX_SECONDS
                ):
                    self._hif_edge_veto_count += 1
                    self._hif_unusable_signature = None
                    self._hif_unusable_count = 0
                    self._hif_empty_count = 0
                    self._hif_log_changed("edge_veto", "HIF手牌: 残缺边缘可用卡框否决无可用牌判定，等待手牌完整", level="debug")
                    if self._hif_edge_veto_count == 1:
                        self._hif_log_detection(image, results, "残缺边缘可用卡框否决无可用牌判定，等待手牌完整")
                    return False
                self._hif_log_changed("edge_veto_expired", "HIF手牌: 残缺边缘框持续超限，放行后续无可用牌复核", level="debug")
            else:
                self._hif_edge_veto_started_at = None
                self._hif_edge_veto_count = 0
                self._hif_edge_veto_turn = None
        self._hif_log_detection(
            image, results, "检测到游戏内不可用牌，等待复核" if unusable else "尚未确认手牌状态，等待复核")
        empty = context.run_recognition("ProduceHIF__ProduceRecognitionNoCards", image) if not hand else None
        self._hif_empty_count = self._hif_empty_count + 1 if empty and empty.hit else 0
        if self._hif_empty_count >= 2:
            self._hif_skip_reason = "确认无手牌"
            logger.debug("HIF手牌: 连续两次确认无手牌")
            return True
        if unusable:
            playable_ok = True if skip_confirmed else bool(
                (reco := context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)) and reco.hit
            )
        else:
            playable_ok = False
        if (
            unusable
            and playable_ok
            and turn is not None
            and (drink_detail_checked or image is not None or not self._is_drink_detail_open(context, image))
        ):
            trimmed_hand = sorted(
                ((bv.trim_overwide_hand_box(r.box, r.score), r.label) for r in hand),
                key=lambda item: item[0][0],
            )
            signature = (turn, tuple((round((tb[0] + tb[2] / 2) / 20), label) for tb, label in trimmed_hand))
            self._hif_unusable_count = self._hif_unusable_count + 1 if signature == self._hif_unusable_signature else 1
            self._hif_unusable_signature = signature
            if self._hif_unusable_count >= 2:
                self._hif_skip_reason = "游戏内不可用"
                logger.debug("HIF手牌: 连续两帧确认整手牌游戏内不可用")
                return True
        else:
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0
        if now - self._hif_empty_started_at >= self.TIME_OUT and not self._hif_empty_timeout_reported:
            self._hif_empty_timeout_reported = True
            self._hif_log_detection(image, results, "手牌识别超时不明: 未确认无手牌或游戏内不可用")
            logger.warning("HIF手牌: 连续15秒未识别到可出牌，且暂无法确认是否无手牌或均不可打出，继续观察（暂不跳过回合）")
        return False

    def _hif_log_selection_pair(self, before, after, index: int) -> None:
        if not self._hif_debug_enabled or self._hif_selection_pair_saved:
            return
        self._hif_selection_pair_saved = True
        try:
            folder = os.path.join(common.BASE_DIR, "debug", "custom", "hif_cards")
            prefix = f"{time.time_ns()}-select-{index + 1}"
            saved = [
                phase for phase, image in (("before", before), ("after", after))
                if image is not None and common.save_debug_png(os.path.join(folder, f"{prefix}-{phase}.png"), image)
            ]
            if saved:
                _log_debug(f"HIF选中点击对照截图: 第{index + 1}张 {os.path.join(folder, prefix)}-{{{','.join(saved)}}}.png")
        except Exception as exc:
            logger.warning(f"HIF选牌: 点击对照截图保存失败（{exc}）")
            _log_debug(f"HIF选中点击对照截图保存异常详情: {exc!r}")

    @classmethod
    def _hif_panel_top_cv2(cls, image) -> Optional[int]:
        if (
            cv2 is None
            or not callable(getattr(cv2, "connectedComponentsWithStats", None))
            or getattr(np, "uint8", None) is None
            or image is None
            or getattr(image, "shape", None) is None
            or image.ndim != 3
            or image.shape[:2] != (1280, 720)
            or image.shape[2] < 3
        ):
            return None
        region = image[240:850, 80:640, :3]
        white = (
            (region.min(axis=2) > 218)
            & ((region.max(axis=2) - region.min(axis=2)) < 30)
        ).astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(white, 8)
        panels = []
        for x, y, w, h, area in stats[1:]:
            ix, iy, iw, ih, iarea = int(x), int(y), int(w), int(h), int(area)
            if not (480 <= iw <= 560 and ih >= 160 and iarea >= 50000 and 0 <= ix <= 35 and 810 <= iy + ih + 240 <= 845):
                continue
            if iarea / float(iw * ih) < 0.72:
                continue
            top = iy + 240
            above = image[max(0, top - 20) : max(1, top - 5), 150:570, :3]
            if above.size and float((above.min(axis=2) > 220).mean()) > 0.60:
                continue
            title_band = image[top + 8 : min(1280, top + 80), 120:600, :3]
            if title_band.size == 0 or int((title_band.max(axis=2) < 130).sum()) < 30:
                continue
            panels.append((iarea, top))
        return max(panels)[1] if panels else None

    @classmethod
    def _hif_panel_top(cls, image) -> Optional[int]:
        """详情框向上扩展；优先纯 numpy panel_title_roi 定位顶边，未命中时回退连通域。"""
        title_roi = cls._battle_vision().panel_title_roi(image)
        if title_roi is not None:
            return int(title_roi[1]) - 8
        return cls._hif_panel_top_cv2(image)

    _HIF_PANEL_TOP_ORIG = _hif_panel_top.__func__

    def _is_panel_top_unpatched(self) -> bool:
        return (
            getattr(getattr(type(self), "_hif_panel_top", None), "__func__", None)
            is BattleRecognitionMixin._HIF_PANEL_TOP_ORIG
            and "_hif_panel_top" not in self.__dict__
        )

    @classmethod
    def _hif_has_select(cls, context: Context, image, box: list, *, allow_visual_shortcut: bool = True) -> bool:
        bv = cls._battle_vision()
        if (
            allow_visual_shortcut
            and bv._is_bgr_image(image)
            and bv.detect_select_badge_orange(image, box)
            and bv.panel_title_roi(image) is not None
        ):
            return True
        cx = box[0] + box[2] // 2
        # 两个局部裁剪覆盖九张实测样本，避免整条手牌 OCR 与邻卡名字连读。
        for left, top, width, height in ((cx - 70, 1106, 140, 40), (cx - 60, 1110, 120, 35)):
            reco = context.run_recognition("ProduceHIF__ProduceIdentitySelected", image, pipeline_override={
                "ProduceHIF__ProduceIdentitySelected": {"recognition": "OCR", "expected": "SELECT",
                                            "roi": [max(0, left), top, width, height]}})
            if reco and reco.hit:
                return True
        return False

    _HIF_HAS_SELECT_ORIG = _hif_has_select.__func__

    def _can_use_select_shortcut(self, image) -> bool:
        """未对实例或类打桩 _hif_has_select 且为 720x1280 真实帧时启用零 OCR 选牌快路径。"""
        return (
            getattr(getattr(type(self), "_hif_has_select", None), "__func__", None)
            is BattleRecognitionMixin._HIF_HAS_SELECT_ORIG
            and "_hif_has_select" not in self.__dict__
            and self._battle_vision()._is_reference_frame(image)
        )

    def _hif_verify_select_ocr(self, context: Context, image, box: list) -> bool:
        """绕过橙标快路径直接用 SELECT OCR 核验；兼容外部无关键字参数的测试桩。"""
        if self._can_use_select_shortcut(image):
            return self._hif_has_select(context, image, box, allow_visual_shortcut=False)
        return self._hif_has_select(context, image, box)

    def _hif_selected_index(self, context: Context, image, boxes: list, *, pending: bool = True) -> int:
        bv = self._battle_vision()
        baseline_y = self._hif_hand_baseline_y(boxes)
        panel = self._hif_panel_top(image)
        raised_indices = [
            i for i, (box, _) in enumerate(boxes)
            if self._is_raised_box(box, image=image, baseline_y=baseline_y)
        ]
        raised = bool(raised_indices)
        if self._can_use_select_shortcut(image):
            orange_selected = [i for i, (b, _) in enumerate(boxes) if bv.detect_select_badge_orange(image, b)]
            if panel is not None and len(orange_selected) == 1:
                selected = orange_selected
            elif panel is not None and len(orange_selected) > 1:
                disambiguated = [i for i in orange_selected if i in raised_indices]
                if len(disambiguated) == 1:
                    selected = disambiguated
                else:
                    selected = [index for index, (box, _) in enumerate(boxes)
                                if self._hif_verify_select_ocr(context, image, box)]
            elif panel is None and not orange_selected and not raised:
                selected = []
            else:
                selected = [index for index, (box, _) in enumerate(boxes)
                            if self._hif_verify_select_ocr(context, image, box)]
        else:
            selected = [index for index, (box, _) in enumerate(boxes)
                        if self._hif_has_select(context, image, box)]
        if len(selected) == 1:
            # A temporarily missing neighbor must not shift the selected card's identity/index.
            if self._hif_hand_geometry:
                box = boxes[selected[0]][0]
                center = box[0] + box[2] // 2
                positions = [i for i, old in enumerate(self._hif_hand_geometry)
                             if abs(old - center) <= self.HIF_PREVIEW_X_TOLERANCE]
                if not positions and self._hif_hand_boxes:
                    candidates = [
                        i for i, old_box in enumerate(self._hif_hand_boxes)
                        if self._hif_duplicate_box(box, old_box)
                    ]
                    if len(candidates) == 1:
                        target_old = self._hif_hand_boxes[candidates[0]]
                        other_claims = sum(
                            1 for idx, (other_box, _) in enumerate(boxes)
                            if idx != selected[0] and self._hif_duplicate_box(other_box, target_old)
                        )
                        if other_claims == 0:
                            positions = candidates
                if len(positions) != 1:
                    return -2
                selected = positions
            self._hif_unselected_count = 0
            self._hif_selection_index = selected[0]
            return selected[0]
        if selected or panel is not None or raised:
            self._hif_unselected_count = 0
            return -2
        # 延迟选中失败后可能留下旧提示。两帧完整原手牌、无详情/SELECT/抬起牌才清理。
        if (cv2 is not None or bv._is_bgr_image(image)) and self._hif_same_geometry(boxes):
            self._hif_unselected_count += 1
            if pending and self._hif_unselected_count >= 2 and self._hif_selection_index is not None:
                logger.debug("HIF点击前复核: 连续两帧未选中，清理上次选中记录")
                self._hif_selection_index = None
        else:
            self._hif_unselected_count = 0
        return -2 if pending and self._hif_selection_index is not None else -1

    def _hif_frame_boxes(self, context: Context, image) -> list:
        reco = context.run_recognition("ProduceHIF__ProduceRecognitionCards", image)
        results = list(reco.all_results or []) if reco else []
        self._hif_last_frame_results = results
        # 选卡/确认/取消选中帧跳过静息手牌计数，避免重复扫 panel_title_roi 并保护 _last_hand_card_count。
        try:
            return self._hif_card_boxes(results, image=image, update_hand_count=False)
        except TypeError as exc:
            msg = str(exc)
            if "unexpected keyword argument" not in msg:
                raise
            if "update_hand_count" in msg:
                try:
                    return self._hif_card_boxes(results, image=image)
                except TypeError as exc2:
                    if "unexpected keyword argument" not in str(exc2) or "image" not in str(exc2):
                        raise
                    return self._hif_card_boxes(results)
            if "image" not in msg:
                raise
            return self._hif_card_boxes(results)

    def _hif_preview_box(self, boxes: list, index: int, *, context=None, image=None):
        """选中期间允许邻牌暂时漏框，但不接受新卡位或跨卡位关联。"""
        if index >= len(self._hif_hand_geometry):
            return None
        matches = {}
        extra = False
        for box, _ in boxes:
            cx = box[0] + box[2] // 2
            nearby = [i for i, x in enumerate(self._hif_hand_geometry)
                      if abs(x - cx) <= self.HIF_PREVIEW_X_TOLERANCE]
            if not nearby:
                nearby = [i for i, previous in enumerate(self._hif_hand_boxes)
                          if self._hif_duplicate_box(box, previous)]
            # 抬起的选中牌会遮住带建议光效的邻牌，使其在两侧卡位之间时有时无；
            # 这种中间漏框不改变已绑定卡位，仅在其余卡位全部可见时忽略；换手时卡位整体移动，仍会被拒绝。
            if not nearby and min(self._hif_hand_geometry) < cx < max(self._hif_hand_geometry):
                extra = True
                continue
            if len(nearby) != 1 or nearby[0] in matches:
                return None
            matches[nearby[0]] = box
        geometry = self._hif_hand_geometry
        steady = all(
            self._hif_slot_in_place(box, self._hif_hand_boxes[i])
            if i < len(self._hif_hand_boxes)
            else abs(box[0] + box[2] // 2 - geometry[i]) <= self.HIF_OCCLUDED_X_TOLERANCE
            for i, box in matches.items()
        )
        if extra and (len(matches) != len(geometry) or not steady):
            return None
        target = matches.get(index)
        # 目标牌本身被抬起的邻牌遮挡漏框：其余卡位原地可见且相邻牌明显抬起时，按记录的卡位点选；
        # 选中后由 SELECT 与详情连续两帧确认，不会盲目出牌。
        if (target is None and not extra and steady and len(geometry) >= 3 and len(matches) == len(geometry) - 1
                and index < len(self._hif_hand_boxes)):
            previous = self._hif_hand_boxes[index]
            if any(
                i in matches
                and (previous[1] - matches[i][1] >= self.HIF_RAISED_Y
                     or self._is_raised_box(matches[i], image=image, baseline_y=previous[1]))
                for i in (index - 1, index + 1)
            ):
                return list(previous)
        # 选中后模型可能只检测到详情面板；必须用当前帧 SELECT 和面板确认原卡位。
        if (target is None and context is not None and self._hif_selection_index == index
                and index < len(self._hif_hand_boxes) and self._hif_panel_top(image) is not None):
            previous = self._hif_hand_boxes[index]
            if self._hif_has_select(context, image, previous):
                return previous
        return target

    @staticmethod
    def _hif_click_card(context: Context, box: list, index: int, phase: str, attempt: int) -> bool:
        if common._hif_stopping(context):
            return False
        point = (box[0] + box[2] // 2, box[1] + box[3] // 2)
        job_id = None
        try:
            job = context.tasker.controller.post_click(*point)
            job_id = job.job_id
            job.wait()
            if not job.succeeded:
                logger.warning(f"HIF{phase}: 第{index + 1}张点击未成功，重新识别")
                _log_debug(f"HIF{phase}点击未成功详情: 第{index + 1}张 @ {point} job_id={job_id}")
                return False
            if attempt:
                _log_debug(f"HIF{phase}点击: 第{index + 1}张 @ {point}（第{attempt + 1}次），等待画面确认")
            else:
                _log_debug(f"HIF{phase}点击: 第{index + 1}张 @ {point}")
            return True
        except Exception as exc:
            logger.warning(f"HIF{phase}: 第{index + 1}张点击执行异常（{exc}），重新识别")
            _log_debug(f"HIF{phase}点击异常详情: 第{index + 1}张 @ {point} job_id={job_id} error={exc!r}")
            return False

    def _hif_target_slot_turned_useless(self, image, results: Optional[list], index: int) -> bool:
        """判定选卡确认期目标槽位是否已翻为真实游戏内不可用（严排除像素救回亮卡）。"""
        if not results or index < 0 or index >= len(self._hif_hand_geometry):
            return False
        bv = self._battle_vision()
        if (cv2 is not None or bv._is_bgr_image(image)) and self._hif_panel_top(image) is not None:
            return False
        cached_part = (
            self._hif_last_useless_partition
            if getattr(self, "_hif_last_useless_partition_key", None) == (id(results), id(image))
            else None
        )
        if cached_part is None:
            cached_part = self._hif_partition_useless(results, image=image)
        true_useless = cached_part[0]
        if not true_useless:
            return False
        target_cx = self._hif_hand_geometry[index]
        prev_box = self._hif_hand_boxes[index] if index < len(self._hif_hand_boxes) else None
        for r in true_useless:
            score = float(getattr(r, "score", 0.0) or 0.0)
            if score < self.HIF_USELESS_SUPPRESS_MIN_SCORE:
                continue
            u_box = bv.trim_overwide_hand_box(r.box, score)
            u_cx = u_box[0] + u_box[2] // 2
            if abs(u_cx - target_cx) <= self.HIF_PREVIEW_X_TOLERANCE or (
                prev_box is not None and self._hif_duplicate_box(u_box, prev_box)
            ):
                return True
        return False

    def _hif_select_card(self, context: Context, image, index: int):
        self._hif_last_select_acted = False
        self._hif_last_selected_snapshot = None
        prefetched = getattr(self, "_hif_select_prefetched", None)
        self._hif_select_prefetched = None
        if context.tasker.stopping:
            return None
        if prefetched is not None and image is not None and prefetched[0] is image:
            boxes, last_results = prefetched[1], prefetched[2]
            self._hif_last_frame_results = last_results
        else:
            image = self._hif_screencap(context)
            self._hif_last_frame_results = None
            boxes = self._hif_frame_boxes(context, image)
            last_results = self._hif_last_frame_results
        if self._hif_preview_box(boxes, index) is None:
            self._hif_log_changed("select_skip", f"HIF选中: 第{index + 1}张卡位与当前帧不一致，本次不点击; "
                                  f"卡位={self._hif_hand_geometry}，当前={self._hif_geometry(boxes)}", signature=("mismatch", index), level="debug")
            return None
        skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
        if not (skip and skip.hit):
            self._hif_log_changed("select_skip", f"HIF选中: 第{index + 1}张选中前未见SKIP，本次不点击", level="debug")
            return None
        selected = self._hif_selected_index(context, image, boxes)
        if selected != -2:
            self._hif_unclear_select_count = 0
        else:
            # 无选中索引却残留详情板/抬起牌或连续两轮 -2 时取消选中一次防死锁；单帧不明不贸然点击。
            if self._hif_selection_index is None:
                self._hif_unclear_select_count = getattr(self, "_hif_unclear_select_count", 0) + 1
                baseline_y = self._hif_hand_baseline_y(boxes)
                visual_stray = (
                    self._hif_panel_top(image) is not None
                    or any(self._is_raised_box(b, image=image, baseline_y=baseline_y) for b, _ in boxes)
                )
                if visual_stray or self._hif_unclear_select_count >= 2:
                    self._hif_unclear_select_count = 0
                    logger.warning("HIF选中: 画面残留选中状态，先取消选中后重试")
                    self._hif_last_select_acted = True
                    if not self._hif_clear_selection(context):
                        return None
                    image = self._hif_screencap(context)
                    self._hif_last_frame_results = None
                    boxes = self._hif_frame_boxes(context, image)
                    last_results = self._hif_last_frame_results
                    if self._hif_preview_box(boxes, index) is None:
                        return None
                    skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                    if not (skip and skip.hit):
                        return None
                    selected = self._hif_selected_index(context, image, boxes)
            if selected == -2:
                _log_debug("HIF选中: 已选中卡的位置未确认，本次不点击")
                return None
        for attempt in range(self.HIF_CARD_CLICK_ATTEMPTS):
            clicked = False
            bv = self._battle_vision()
            if attempt == 0 and selected != index and self._has_score_burst_digits(image):
                burst_deadline = self._hif_clock_now() + self.HIF_SELECT_SCORE_BURST_MAX_WAIT
                while self._hif_clock_now() + 1e-6 < burst_deadline and not context.tasker.stopping:
                    if not self._wait_running(context, self.HIF_SELECT_SCORE_BURST_POLL_INTERVAL):
                        return None
                    image = self._hif_screencap(context)
                    self._hif_last_frame_results = None
                    boxes = self._hif_frame_boxes(context, image)
                    last_results = self._hif_last_frame_results
                    if not self._hif_same_geometry(boxes) or self._hif_preview_box(boxes, index) is None:
                        _log_debug(f"HIF选中: 第{index + 1}张等待爆发得分大字期间手牌几何变化，取消本次点击")
                        return None
                    skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                    if not (skip and skip.hit):
                        _log_debug(f"HIF选中: 第{index + 1}张等待爆发得分大字期间未见SKIP，取消本次点击")
                        return None
                    if not self._has_score_burst_digits(image):
                        _log_debug(f"HIF选中: 第{index + 1}张爆发得分大字已散去，继续点击选卡")
                        break
                else:
                    if not context.tasker.stopping:
                        _log_debug(
                            f"HIF选中: 第{index + 1}张爆发得分大字等待达{self.HIF_SELECT_SCORE_BURST_MAX_WAIT:.1f}秒上限，继续点击选卡"
                        )
                if context.tasker.stopping:
                    return None
            before_image = image.copy() if self._hif_debug_enabled and hasattr(image, "copy") else image
            click_ref_image = image.copy() if bv._is_bgr_image(image) else image
            click_started_at = self._hif_clock_now()
            if selected != index:
                box = self._hif_preview_box(boxes, index)
                if box is None:
                    return None
                self._hif_last_select_acted = True
                if not self._hif_click_card(context, box, index, "选中", attempt):
                    return None
                clicked = True
                self._hif_selection_index = index
                self._hif_unselected_count = 0
                if not self._wait_running(context, self.HIF_CARD_SELECT_POST_CLICK_DELAY):
                    return None
            else:
                self._hif_last_select_acted = True
                logger.debug(f"HIF选中: 第{index + 1}张已处于选中状态，不再点击")
            deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
            stable = missed = useless_abort_streak = 0
            prev_poll_image = click_ref_image
            saw_hand_refresh = False
            refresh_settled_frames = 0
            while self._hif_clock_now() < deadline and not context.tasker.stopping:
                image = self._hif_screencap(context)
                self._hif_last_frame_results = None
                boxes = self._hif_frame_boxes(context, image)
                last_results = self._hif_last_frame_results
                target = self._hif_preview_box(boxes, index, context=context, image=image)
                if target is None:
                    stable = missed = 0
                    refresh_settled_frames = 0
                    if self._hif_target_slot_turned_useless(image, last_results, index):
                        playable = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                        if playable and playable.hit:
                            useless_abort_streak += 1
                            if useless_abort_streak >= 2:
                                self._hif_selection_index = None
                                slot_key = getattr(self, "_hif_detail_keys", {}).get(index)
                                if slot_key:
                                    slot_up = getattr(self, "_hif_detail_upgraded", {}).get(index)
                                    slot_cust_pair = getattr(self, "_hif_detail_custom", {}).get(index)
                                    slot_cust, slot_cnt = (
                                        slot_cust_pair
                                        if isinstance(slot_cust_pair, tuple) and len(slot_cust_pair) == 2
                                        else (None, None)
                                    )
                                    card_part = f"「{self._format_card_label(slot_key, slot_up, slot_cust, slot_cnt)}」"
                                else:
                                    card_part = ""
                                logger.info(f"HIF选牌: 第{index + 1}张{card_part}当前已不可打出，提前中止选卡并重新决策")
                                return None
                        else:
                            useless_abort_streak = 0
                    else:
                        useless_abort_streak = 0
                    prev_poll_image = image
                    if not self._wait_running(context, self.HIF_CARD_CONFIRM_POLL_INTERVAL):
                        return None
                    continue
                useless_abort_streak = 0
                if self._is_panel_top_unpatched():
                    title_roi = bv.panel_title_roi(image)
                    has_title_panel = title_roi is not None
                    panel_open = has_title_panel or self._hif_panel_top_cv2(image) is not None
                else:
                    title_roi = None
                    has_title_panel = None
                    panel_open = self._hif_panel_top(image) is not None
                if self._can_use_select_shortcut(image):
                    target_orange = bv.detect_select_badge_orange(image, target)
                    if not panel_open and not target_orange:
                        target_selected = False
                    elif panel_open and target_orange:
                        orange_hits = sum(1 for b, _ in boxes if bv.detect_select_badge_orange(image, b))
                        baseline_y = self._hif_hand_baseline_y(boxes)
                        raised_hits = sum(
                            1 for b, _ in boxes if self._is_raised_box(b, image=image, baseline_y=baseline_y)
                        )
                        if orange_hits <= 1 or (
                            raised_hits == 1 and self._is_raised_box(target, image=image, baseline_y=baseline_y)
                        ):
                            target_selected = True
                        else:
                            target_selected = self._hif_verify_select_ocr(context, image, target)
                    else:
                        target_selected = self._hif_verify_select_ocr(context, image, target)
                else:
                    target_selected = self._hif_has_select(context, image, target)
                panel_ok = panel_open if (cv2 is not None or bv._is_bgr_image(image)) else True
                stable = stable + 1 if target_selected and panel_ok else 0
                if stable >= 2:
                    self._hif_selection_index = index
                    self._hif_last_selected_snapshot = (image, boxes, has_title_panel)
                    self._maybe_learn_selected_card_custom(context, image, index)
                    self._maybe_learn_selected_card_upgrade(
                        context,
                        image,
                        index,
                        target_box=target,
                        title_roi=title_roi,
                        title_roi_checked=(has_title_panel is not None),
                    )
                    if attempt:
                        _log_debug(f"HIF选中: 第{index + 1}张第{attempt + 1}次点击后已确认选中")
                    else:
                        _log_debug(f"HIF选中: 第{index + 1}张已确认选中")
                    return image
                # 保留满3秒慢机展开时间；仅当首点被 Buff/卡分刷新/再动横幅吞掉且刷新完成连稳两帧未选中时提前重拍。
                if target_selected:
                    missed = 0
                    refresh_settled_frames = 0
                else:
                    observed = self._hif_selected_index(context, image, boxes, pending=False)
                    playable = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                    missed = missed + 1 if observed != -2 and playable and playable.hit else 0
                    if (
                        clicked
                        and attempt == 0
                        and not panel_open
                        and bv._is_bgr_image(image)
                        and bv._is_bgr_image(click_ref_image)
                    ):
                        banner_now = bv.detect_extra_play_banner(image)
                        flash_now = bv.is_hand_flash_frame(image, boxes)
                        top_mad_ref = bv.measure_hand_card_top_mad(image, click_ref_image, boxes)
                        top_mad_step = (
                            bv.measure_hand_card_top_mad(image, prev_poll_image, boxes)
                            if bv._is_bgr_image(prev_poll_image)
                            else 0.0
                        )
                        if banner_now or flash_now or top_mad_ref >= bv.HAND_CARD_TOP_REFRESH_MAD:
                            saw_hand_refresh = True
                        if (
                            saw_hand_refresh
                            and not banner_now
                            and not flash_now
                            and top_mad_step <= bv.HAND_CARD_TOP_SETTLED_MAD
                        ):
                            refresh_settled_frames += 1
                        else:
                            refresh_settled_frames = 0
                        if (
                            missed >= 2
                            and saw_hand_refresh
                            and refresh_settled_frames >= 2
                            and observed == -1
                            and self._hif_same_geometry(boxes)
                            and (self._hif_clock_now() - click_started_at) >= self.HIF_SELECT_REFRESH_MIN_ELAPSED
                        ):
                            _log_debug(
                                f"HIF选中: 第{index + 1}张等待期间检测到手牌数值/闪光刷新完成且未选中，提前重试点击"
                            )
                            break
                prev_poll_image = image
                if not self._wait_running(context, self.HIF_CARD_CONFIRM_POLL_INTERVAL):
                    return None
            if missed < 2 or context.tasker.stopping:
                break
            self._hif_selection_index = None
            if not clicked:
                _log_debug(f"HIF选中: 第{index + 1}张原选中状态已消失（本次未点击），重新识别")
                return None
            selected = -1
            if attempt == 0:
                _log_debug(f"HIF选中: 第{index + 1}张点击已执行但画面仍未选中，重试一次")
                self._hif_log_selection_pair(before_image, image, index)
        if not context.tasker.stopping:
            self._hif_log_detection(image, last_results or [], f"选卡未确认: 第{index + 1}张")
        logger.warning(f"HIF选牌: 第{index + 1}张未能确认选中状态，暂不继续点击并重新识别手牌")
        return None

    def _hif_read_detail(self, context: Context, index: int, *, initial_image=None) -> tuple:
        deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
        previous = ""
        count = 0
        first_image = initial_image
        snap = getattr(self, "_hif_last_selected_snapshot", None)
        self._hif_last_detail_frame = None
        self._hif_last_detail_target_box = None
        while self._hif_clock_now() < deadline and not context.tasker.stopping:
            if first_image is not None:
                image = first_image
                first_image = None
                if snap is not None and snap[0] is image:
                    boxes = snap[1]
                else:
                    boxes = self._hif_frame_boxes(context, image)
            else:
                image = self._hif_screencap(context)
                boxes = self._hif_frame_boxes(context, image)
            top = self._hif_panel_top(image)
            target = self._hif_preview_box(boxes, index, context=context, image=image)
            if target is None:
                count = 0
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return None, ""
                continue
            text = ""
            if top is not None and self._hif_has_select(context, image, target):
                title_roi = self._battle_vision().panel_title_roi(image)
                detail_roi = [title_roi[0] + 30, title_roi[1], 410, 40] if title_roi is not None else [150, top + 8, 410, 40]
                reco = context.run_recognition("ProduceHIF__ProduceIdentityDetail", image, pipeline_override={
                    "ProduceHIF__ProduceIdentityDetail": {"recognition": "OCR", "expected": r"[^\n]+",
                                              "roi": detail_roi}})
                if reco and reco.hit:
                    text = "".join(r.text or "" for r in sorted(reco.filtered_results, key=lambda r: r.box[0]))
            # 判稳保留末尾 +，避免帧 1 读 "脚光+"、帧 2 漏 "+" 污染 upgraded。
            stable_text = "".join(unicodedata.normalize("NFKC", text or "").split())
            count = count + 1 if stable_text and stable_text == previous else 1 if stable_text else 0
            previous = stable_text
            if count >= 2:
                self._hif_last_detail_frame = image
                self._hif_last_detail_target_box = list(target)
                key = self._hif_name_key(text) or self._match_detail_name_tolerant(text)
                return key, text
            if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                return None, ""
        return None, ""

    def _hif_probe_unknowns(self, context: Context, image, identified: list, *, detection_results: list) -> bool:
        if self._hif_probe_expired:
            return False
        pending = [index for index, card in enumerate(identified)
                   if not card["key"] and index not in self._hif_detail_attempted]
        if not pending:
            return False
        now = self._hif_clock_now()
        if self._hif_probe_started_at is None:
            self._hif_probe_started_at = now
        if now - self._hif_probe_started_at >= self.TIME_OUT:
            self._hif_probe_expired = True
            self._hif_log_detection(image, detection_results, "详情补认超时: 已达15秒进入出牌决策")
            logger.warning("HIF手牌核对: 逐张点开未识别手牌核对卡名已达15秒，将按已有识别结果进入出牌决策")
            return False
        if cv2 is None and not self._battle_vision()._is_bgr_image(image):
            self._hif_detail_attempted.update(pending)
            logger.warning("HIF手牌核对: 缺少图像组件，未识别手牌将按「未配置卡」默认规则处理")
            return False
        # 当前帧沿用主循环的检测结果；选中与详情复核仍重新截图、检测。
        self._hif_log_detection(image, detection_results, "暂未识别或存在歧义的卡进入详情补认")
        cur_boxes = [
            (card["box"], card.get("conf", 0.9))
            for card in identified
            if isinstance(card, dict) and card.get("box")
        ]
        if len(cur_boxes) != len(self._hif_hand_boxes):
            cur_boxes = None
        cur_results = detection_results
        for index in pending:
            if context.tasker.stopping:
                break
            if self._hif_clock_now() - self._hif_probe_started_at >= self.TIME_OUT:
                self._hif_probe_expired = True
                self._hif_log_detection(image, detection_results, "详情补认超时: 补认循环达15秒结束")
                logger.warning("HIF手牌核对: 逐张点开未识别手牌核对卡名已达15秒，结束核对并重新识别")
                break
            self._hif_last_select_acted = True
            self._hif_select_prefetched = (image, cur_boxes, cur_results) if (image is not None and cur_boxes) else None
            try:
                selected = self._hif_select_card(context, image, index)
            finally:
                self._hif_select_prefetched = None
            if selected is None and not self._hif_last_select_acted:
                if context.tasker.stopping:
                    break
                skips = self._hif_probe_skip_counts.get(index, 0) + 1
                self._hif_probe_skip_counts[index] = skips
                if skips >= self.HIF_PROBE_SKIP_LIMIT:
                    self._hif_detail_attempted.add(index)
                logger.debug(
                    f"HIF手牌详情补认: 第{index + 1}张选卡零点击早退({skips}/{self.HIF_PROBE_SKIP_LIMIT})"
                )
                continue
            self._hif_detail_attempted.add(index)
            if selected is not None:
                try:
                    key, text = self._hif_read_detail(context, index, initial_image=selected)
                except TypeError as exc:
                    if "initial_image" not in str(exc):
                        raise
                    key, text = self._hif_read_detail(context, index)
            else:
                key, text = None, ""
            _log_debug(f"HIF手牌详情补认: 第{index + 1}张 原文=[{text}] -> {key or '暂未识别'}")
            if key:
                detail_frame = getattr(self, "_hif_last_detail_frame", None)
                if detail_frame is None:
                    detail_frame = selected
                detail_box = getattr(self, "_hif_last_detail_target_box", None)
                if detail_box is None and index < len(self._hif_hand_boxes):
                    detail_box = list(self._hif_hand_boxes[index])
                upgraded, customized, custom_count, temp_support, extra_play = self._classify_card_attributes(
                    detail_frame,
                    detail_box,
                    key,
                    text,
                    complete=True,
                    unclipped=True,
                    card_kind="hand",
                    yolo_label=self._hif_box_yolo_label(detail_box),
                )
                self._hif_detail_keys[index] = key
                self._hif_detail_upgraded[index] = upgraded
                self._hif_detail_custom[index] = (customized, custom_count)
                self._hif_detail_temp_support[index] = temp_support
                self._hif_detail_extra_play[index] = extra_play
                self._hif_detail_clipped[index] = False
                self._record_battle_upgrade_memory(key, upgraded, temp_support=temp_support, from_detail=True)
                cid = self._card_id_for_key(key)
                if cid is not None and detail_frame is not None:
                    if customized is True and not self._has_complete_custom_options(cid, custom_count=custom_count):
                        self._extract_detail_custom_options(context, detail_frame, cid, custom_count=custom_count)
                    engine = self._get_battle_perception_engine()
                    task_id = self._current_battle_task_id()
                    can_enroll = task_id is not None or (
                        engine is not None and getattr(engine, "_default_gallery", None) is not None
                    )
                    if (
                        can_enroll
                        and engine is not None
                        and detail_box is not None
                        and self._battle_vision()._is_bgr_image(detail_frame)
                    ):
                        if detail_frame.shape[:2] == (1280, 720):
                            engine.enroll_hand_card(
                                cid,
                                frame=detail_frame,
                                box=detail_box,
                                source="detail",
                                clipped=False,
                                vis_width=int(detail_box[2]),
                                is_partial=False,
                                min_char_prob=1.0,
                                mean_char_prob=1.0,
                                task_id=task_id,
                                base_dir=common.BASE_DIR,
                                yolo_label=self._hif_box_yolo_label(detail_box),
                            )
            # 选中牌抬起会遮住邻牌、使其被判为不可用；先取消选中，再按原手牌复核卡位。
            if not self._hif_clear_selection(context):
                break
            image = self._hif_screencap(context)
            self._hif_last_frame_results = None
            fresh = self._hif_frame_boxes(context, image)
            cur_boxes = fresh
            cur_results = self._hif_last_frame_results
            if not self._hif_same_geometry(fresh):
                self._hif_bind_hand(fresh)
                break
        return True

    def _hif_selection_visible(self, context: Context, image, boxes: list) -> bool:
        bv = self._battle_vision()
        baseline_y = self._hif_hand_baseline_y(boxes)
        if any(self._is_raised_box(box, image=image, baseline_y=baseline_y) for box, _ in boxes):
            return True
        if self._hif_panel_top(image) is not None:
            return True
        if self._can_use_select_shortcut(image):
            orange_boxes = [box for box, _ in boxes if bv.detect_select_badge_orange(image, box)]
            return any(self._hif_verify_select_ocr(context, image, box) for box in orange_boxes)
        return any(self._hif_has_select(context, image, box) for box, _ in boxes)

    def _hif_clear_selection(self, context: Context) -> bool:
        """取消选中并确认连续两帧无 SELECT、详情和抬起牌；画面本就未选中时不点击。"""
        # 第0轮只看画面：首帧仍选中才点左上角；之后每次点击等满状态超时再判断。
        last_image = None
        last_results = None
        for attempt in range(self.HIF_CARD_CLICK_ATTEMPTS + 1):
            if attempt:
                if not self._click_running(context, *self.HIF_DESELECT_POS):
                    return False
                retry = f" (第{attempt}次)" if attempt > 1 else ""
                logger.debug(f"HIF取消选中: 点左上角 @ {self.HIF_DESELECT_POS}{retry}")
                if not self._wait_running(context, 0.4):
                    return False
            deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
            clear = 0
            while self._hif_clock_now() < deadline and not context.tasker.stopping:
                image = self._hif_screencap(context)
                last_image = image
                self._hif_last_frame_results = None
                boxes = self._hif_frame_boxes(context, image)
                last_results = self._hif_last_frame_results
                if boxes:
                    frame_clear = not self._hif_selection_visible(context, image, boxes)
                    clear = clear + 1 if frame_clear else 0
                    if clear >= 2:
                        self._hif_selection_index = None
                        return True
                    if not attempt and not frame_clear:
                        break
                else:
                    # 单张易漏检卡（如眠気）取消选中后可能短暂 boxes==[]；确认无面板/SELECT 时等待重检不误点。
                    skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                    panel_open = self._hif_panel_top(image) is not None
                    bv = self._battle_vision()
                    if self._can_use_select_shortcut(image) and not panel_open:
                        orange_old = [
                            old_box for old_box in self._hif_hand_boxes
                            if bv.detect_select_badge_orange(image, old_box)
                        ]
                        old_selected = any(
                            self._hif_verify_select_ocr(context, image, old_box)
                            for old_box in orange_old
                        )
                    else:
                        old_selected = any(
                            self._hif_has_select(context, image, old_box)
                            for old_box in self._hif_hand_boxes
                        )
                    if skip and skip.hit and not panel_open and not old_selected:
                        clear += 1
                        if clear >= 2:
                            self._hif_selection_index = None
                            return True
                    else:
                        clear = 0
                        if not attempt:
                            break
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return False
            if context.tasker.stopping:
                return False
        self._hif_log_detection(last_image, last_results or [], "取消选中失败: 未确认连续两帧无选中态")
        logger.warning("HIF选牌: 未能确认取消选中，将重新识别手牌")
        return False

    def _play_hif_card(self, context: Context, box: list, *, pre_turn: Optional[int] = None) -> bool:
        prefetched_play = getattr(self, "_hif_play_prefetched", None)
        self._hif_play_prefetched = None
        if prefetched_play is not None:
            image, boxes, frame_results = prefetched_play
            self._hif_last_frame_results = frame_results
        else:
            image = self._hif_screencap(context)
            self._hif_last_frame_results = None
            boxes = self._hif_frame_boxes(context, image)
            frame_results = self._hif_last_frame_results
        cx = box[0] + box[2] // 2
        if not self._hif_hand_geometry:
            self._hif_log_changed("play_skip", "HIF出牌: 尚无已绑定卡位，重新识别", level="debug")
            return False
        index = min(range(len(self._hif_hand_geometry)), key=lambda i: abs(self._hif_hand_geometry[i] - cx))
        if abs(self._hif_hand_geometry[index] - cx) > self.CARD_HAND_X_TOLERANCE:
            self._hif_log_changed("play_skip", f"HIF出牌: 目标卡位已偏移 cx={cx}，卡位={self._hif_hand_geometry}，重新识别",
                                  signature="offset", level="debug")
            return False
        if not boxes or self._hif_preview_box(boxes, index) is None:
            self._hif_log_changed("play_skip", f"HIF出牌: 当前帧手牌与已绑定卡位不一致，重新识别; "
                                  f"卡位={self._hif_hand_geometry}，当前={self._hif_geometry(boxes)}", signature="mismatch", level="debug")
            self._hif_log_reset("decide")
            self._reset_card_hand_stability()
            if boxes:
                self._hif_bind_hand(boxes)
            return False
        baseline_turn = self._last_turn_count if pre_turn is None else pre_turn
        if not self._hif_verify_play_target(
            context, image, boxes, index, results=frame_results, pre_turn=baseline_turn,
        ):
            self._hif_log_detection(image, frame_results or [], f"出牌前复核拒点: 第{index + 1}张")
            self._trace_battle_event(
                "play_rejected",
                state="CONFIRMING",
                reason="verify_play_target_failed",
                payload={"slot": index, "turn": self._last_turn_count, "box": list(box)},
                image=image,
            )
            if self._consume_verify_reset_budget(index):
                self._reset_hif_recognition(preserve_verify_budget=True)
            else:
                self._reset_card_hand_stability()
            return False
        bv = self._battle_vision()
        pre_select_image = image.copy() if bv._is_bgr_image(image) else image
        pre_flight_boxes = self._hif_flight_boxes(frame_results, pre_select_image)
        pre_rois = []
        if bv._is_bgr_image(pre_select_image):
            for slot_box, _ in boxes:
                lr = (
                    self._hif_label_right(slot_box, frame_results)
                    if frame_results is not None
                    else self._hif_label_right_from_boxes(slot_box, boxes)
                )
                pre_rois.append(bv.title_strip_roi(slot_box, lr))
        # 通过实例属性透传/回传同帧快照，保持 _hif_select_card 位置参数签名以兼容 lambda 单测桩。
        self._hif_select_prefetched = (image, boxes, frame_results)
        self._hif_last_selected_snapshot = None
        try:
            image = self._hif_select_card(context, image, index)
            if image is None:
                return False
            snap = getattr(self, "_hif_last_selected_snapshot", None)
        finally:
            self._hif_select_prefetched = None
            self._hif_last_selected_snapshot = None
        selected_frame = image.copy() if bv._is_bgr_image(image) else image
        if snap is not None and snap[0] is image:
            boxes = snap[1]
            selected_has_panel = (
                bool(snap[2])
                if snap[2] is not None
                else (bv._is_reference_frame(selected_frame) and bv.panel_title_roi(selected_frame) is not None)
            )
        else:
            selected_has_panel = bv._is_reference_frame(selected_frame) and bv.panel_title_roi(selected_frame) is not None
            boxes = self._hif_frame_boxes(context, image)
        target = self._hif_preview_box(boxes, index, context=context, image=image)
        if target is None:
            return False
        last_results = None
        for attempt in range(self.HIF_CARD_CLICK_ATTEMPTS):
            if not self._hif_click_card(context, target, index, "确认出牌", attempt):
                return False
            deadline = self._hif_clock_now() + self.HIF_CARD_STATE_TIMEOUT
            transitioned = still_selected = deselected = 0
            saw_skip_gone = False
            while self._hif_clock_now() < deadline and not context.tasker.stopping:
                image = self._hif_screencap(context)
                skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                skip_hit = bool(skip and skip.hit)
                panel = self._hif_panel_top(image)
                if (
                    self._can_use_select_shortcut(image)
                    and panel is None
                    and not bv.detect_select_badge_orange(image, target)
                ):
                    selected = False
                else:
                    selected = self._hif_has_select(context, image, target)
                if not skip_hit:
                    saw_skip_gone = True
                if not skip_hit or (saw_skip_gone and panel is None and not selected):
                    changed = True
                    deselected = 0
                elif panel is None and not selected:
                    self._hif_last_frame_results = None
                    cur_boxes = self._hif_frame_boxes(context, image)
                    last_results = self._hif_last_frame_results
                    if not self._hif_same_geometry(cur_boxes):
                        # 级 1：几何变化（含 [A,A] 双同名卡打一留一与 cur_boxes==[]）
                        changed = True
                        deselected = 0
                    elif any(
                        not any(max(abs(a - b) for a, b in zip(fb, pb)) <= 12 for pb in pre_flight_boxes)
                        for fb in self._hif_flight_boxes(last_results, image)
                    ):
                        changed = True
                        deselected = 0
                    elif bv._is_bgr_image(image) and (
                        bv.is_hand_flash_frame(image, cur_boxes)
                        or not (
                            bool(pre_rois)
                            and all(
                                r is not None and self._hif_strip_unchanged(pre_select_image, image, r)
                                for r in pre_rois
                            )
                        )
                    ):
                        # 级 2：真实 BGR 帧见白光或标题变化（±2px 对齐 NCC 与含暗墨补判）
                        changed = True
                        deselected = 0
                    else:
                        # 级 3：几何与标题均未变、无白光且无他牌选中 → 连稳 2 帧判误取消选中
                        if self._can_use_select_shortcut(image):
                            orange_cur = [
                                cur_box for cur_box, _ in cur_boxes
                                if bv.detect_select_badge_orange(image, cur_box)
                            ]
                            other_selected = any(
                                self._hif_verify_select_ocr(context, image, cur_box)
                                for cur_box in orange_cur
                            )
                        else:
                            other_selected = any(
                                self._hif_has_select(context, image, cur_box)
                                for cur_box, _ in cur_boxes
                            )
                        changed = False
                        deselected = 0 if other_selected else deselected + 1
                else:
                    changed = False
                    deselected = 0
                transitioned = transitioned + 1 if changed else 0
                panel_ok = (panel is not None) if (cv2 is not None or bv._is_bgr_image(image)) else True
                same_panel = (not selected_has_panel) or bv.same_title_panel(selected_frame, image)
                still_selected = still_selected + 1 if (selected and panel_ok and same_panel) else 0
                if transitioned >= 2:
                    retry = f"（第{attempt + 1}次确认）" if attempt else ""
                    card_key = getattr(self, "_hif_detail_keys", {}).get(index)
                    card_up = getattr(self, "_hif_detail_upgraded", {}).get(index)
                    custom_pair = getattr(self, "_hif_detail_custom", {}).get(index)
                    card_cust, card_cnt = (
                        custom_pair
                        if isinstance(custom_pair, tuple) and len(custom_pair) == 2
                        else (None, None)
                    )
                    decided = getattr(self, "_last_decided_card", None)
                    if isinstance(decided, dict) and decided.get("box") == box:
                        if not card_key and decided.get("key"):
                            card_key = decided.get("key")
                            if card_up is None:
                                card_up = decided.get("upgraded")
                        if card_cust is None and decided.get("customized") is not None:
                            card_cust = decided.get("customized")
                            card_cnt = decided.get("custom_count")
                    if card_key:
                        card_text = self._format_card_label(card_key, card_up, card_cust, card_cnt)
                        logger.info(f"HIF出牌: 已打出第{index + 1}张「{card_text}」{retry}")
                    else:
                        logger.info(f"HIF出牌: 已打出第{index + 1}张（未识别卡名）{retry}")
                    self._hif_log_reset("play_skip", "select_skip")
                    self._reset_hif_recognition()
                    try:
                        self._wait_until_playable(
                            context,
                            confirmation_count=self.SKIP_STABLE_COUNT,
                            after_card_play=True,
                        )
                    except TypeError as exc:
                        if "after_card_play" not in str(exc):
                            raise
                        self._wait_until_playable(context, confirmation_count=self.SKIP_STABLE_COUNT)
                    return True
                if deselected >= 2:
                    self._hif_selection_index = None
                    self._hif_log_detection(image, last_results or [], f"出牌确认误取消选中: 第{index + 1}张")
                    self._trace_battle_event(
                        "play_rejected",
                        state="CONFIRMING",
                        reason="deselected_without_play",
                        payload={"slot": index, "turn": self._last_turn_count, "box": list(box)},
                        image=image,
                    )
                    logger.warning(f"HIF出牌: 第{index + 1}张点击确认后手牌未变化，可能误触发取消选中，将重新识别手牌")
                    return False
                if not self._wait_running(context, self.HIF_CARD_CONFIRM_POLL_INTERVAL):
                    return False
            self._hif_last_frame_results = None
            cur_boxes = self._hif_frame_boxes(context, image)
            last_results = self._hif_last_frame_results
            target = self._hif_preview_box(cur_boxes, index, context=context, image=image)
            baseline_y = self._hif_hand_baseline_y(cur_boxes)
            target_in_cur = target is not None and any(list(b) == list(target) for b, _ in cur_boxes)
            still_raised = target is not None and (
                not bv._is_bgr_image(image)
                or self._is_raised_box(target, image=image, baseline_y=baseline_y)
                or (
                    not target_in_cur
                    and bv.detect_select_badge_orange(image, target)
                    and bv.panel_title_roi(image) is not None
                )
            )
            same_panel_final = (not selected_has_panel) or bv.same_title_panel(selected_frame, image)
            if still_selected < 2 or target is None or not still_raised or not same_panel_final or context.tasker.stopping:
                break
            if attempt == 0:
                _log_debug(f"HIF出牌: 第{index + 1}张确认点击未命中，原卡仍抬起且标题板未变，重试一次")
        if not context.tasker.stopping:
            self._hif_log_detection(image, last_results or [], f"出牌确认失败: 第{index + 1}张")
            self._trace_battle_event(
                "play_rejected",
                state="CONFIRMING",
                reason="confirm_timeout",
                payload={"slot": index, "turn": self._last_turn_count, "box": list(box)},
                image=image,
            )
        logger.warning(f"HIF出牌: 第{index + 1}张点击出牌后未确认生效，暂不重试并重新识别画面")
        return False

    def _reset_card_hand_stability(self) -> None:
        self._pending_card_hand = None
        self._pending_card_hand_count = 0
        self._pending_card_hand_started_at = None
        self._pending_hand_card_count = None

    @staticmethod
    def _card_hand_snapshot(identified: list) -> tuple:
        """按横向顺序保存整手可出牌的身份、强化、定制状态与中心位置。"""
        return tuple(
            (
                card.get("key"),
                card.get("upgraded"),
                card.get("customized"),
                card.get("custom_count"),
                card["box"][0] + card["box"][2] // 2,
            )
            for card in sorted(
                identified,
                key=lambda card: card["box"][0] + card["box"][2] // 2,
            )
        )

    def _same_card_hand(self, previous: tuple, current: tuple) -> bool:
        if len(previous) != len(current):
            return False
        for old_item, new_item in zip(previous, current):
            if len(old_item) >= 5 and len(new_item) >= 5:
                old_key, old_up, old_cust, old_cnt, old_x = old_item[:5]
                new_key, new_up, new_cust, new_cnt, new_x = new_item[:5]
                if not (
                    old_key == new_key
                    and old_up == new_up
                    and old_cust == new_cust
                    and old_cnt == new_cnt
                    and abs(old_x - new_x) <= self.CARD_HAND_X_TOLERANCE
                ):
                    return False
            else:
                old_key, old_up, old_x = old_item[:3]
                new_key, new_up, new_x = new_item[:3]
                if not (
                    old_key == new_key
                    and old_up == new_up
                    and abs(old_x - new_x) <= self.CARD_HAND_X_TOLERANCE
                ):
                    return False
        return True

    def _confirm_card_hand(
        self,
        identified: list,
        *,
        image=None,
        results: Optional[list] = None,
        hand_card_count=_HAND_COUNT_UNSET,
    ) -> str:
        """所有职业共用：整手牌连续稳定后才进入出牌决策，回填标题复核基线并在整宽恢复时补齐未知标记。"""
        hand = self._card_hand_snapshot(identified)
        now = self._hif_clock_now()
        if self._pending_card_hand_started_at is None:
            self._pending_card_hand_started_at = now

        frame = image if image is not None else getattr(self, "_hif_last_hand_image", None)
        frame_results = results if results is not None else getattr(self, "_hif_last_hand_results", None)
        if hand_card_count is self._HAND_COUNT_UNSET:
            if results is not None and getattr(self, "_hif_last_hand_count_key", None) != (
                id(results),
                id(image),
                len(identified),
            ):
                self._update_hand_card_count(
                    [(card["box"], card.get("conf", 0.9)) for card in identified if card.get("box")],
                    results,
                    image=frame,
                )
            cur_hand_count = getattr(self, "_last_hand_card_count", None)
        else:
            cur_hand_count = hand_card_count

        if (
            self._pending_card_hand is not None
            and self._same_card_hand(self._pending_card_hand, hand)
            and getattr(self, "_pending_hand_card_count", None) == cur_hand_count
        ):
            self._pending_card_hand_count += 1
        else:
            self._pending_card_hand_count = 1
        self._pending_card_hand = hand
        self._pending_hand_card_count = cur_hand_count

        if self._pending_card_hand_count >= self.CARD_HAND_STABLE_COUNT:
            existing_detail_slots = set(self._hif_detail_keys)
            bv = self._battle_vision()
            fallback_boxes = [(card["box"], card.get("conf", 0.9)) for card in identified if card.get("box")]
            if self._hif_selection_index is None and bv._is_bgr_image(frame):
                cache = self.__dict__.setdefault("_hif_last_title_cache", {})
                turn_cache = self.__dict__.setdefault("_hif_title_cache_turns", {})
                baseline_y = self._hif_hand_baseline_y(fallback_boxes)
                for index, card in enumerate(identified):
                    box = card.get("box")
                    key = self._hif_detail_keys.get(index) or card.get("key")
                    if not key or not box or bv.is_card_flashing(frame, box):
                        continue
                    lr = (
                        self._hif_label_right(box, frame_results)
                        if frame_results is not None
                        else self._hif_label_right_from_boxes(box, fallback_boxes)
                    )
                    now_clipped = lr is not None and (lr - box[0] - 2) < box[2]
                    if not now_clipped:
                        if card.get("upgraded") is None:
                            badge = self._detect_orange_plus_badge(frame, box)
                            if badge is not None:
                                card["upgraded"] = badge
                        if card.get("customized") is None:
                            c_flag, c_cnt = self._detect_custom_badge(
                                frame,
                                box,
                                card_kind="hand",
                                yolo_label=card.get("yolo_label") or self._hif_box_yolo_label(box),
                            )
                            c_flag, c_cnt = self._enrich_custom_from_registry(
                                key, c_flag, c_cnt, upgraded=card.get("upgraded"),
                            )
                            if c_flag is not None:
                                card["customized"] = c_flag
                                card["custom_count"] = c_cnt
                    if index not in existing_detail_slots:
                        continue
                    if self._is_raised_box(box, image=frame, baseline_y=baseline_y):
                        continue
                    prev_entry = cache.get(index)
                    if prev_entry is not None and not self._unpack_title_cache(prev_entry)[5]:
                        continue
                    roi = bv.title_strip_roi(box, lr)
                    if roi is not None:
                        upgraded = card.get("upgraded")
                        if upgraded is None:
                            upgraded = self._hif_detail_upgraded.get(index)
                        custom_info = (card.get("customized"), card.get("custom_count"))
                        if custom_info[0] is None and index in self._hif_detail_custom:
                            custom_info = self._hif_detail_custom[index]
                        temp_support = card.get("temp_support")
                        if temp_support is None:
                            temp_support = self._hif_detail_temp_support.get(index)
                        extra_play = card.get("extra_play_icon")
                        if extra_play is None:
                            extra_play = self._hif_detail_extra_play.get(index)
                        cache[index] = (
                            box[0] + box[2] // 2,
                            roi,
                            key,
                            upgraded,
                            frame,
                            True,
                            custom_info,
                            temp_support,
                            extra_play,
                        )
                        turn_cache[index] = self._last_turn_count
            # 局内同态卡强化记忆：先录入本手全部直接确证槽（遇冲突标 mixed），再安全回填剩余未知槽。
            mem_slots = self.__dict__.setdefault("_hif_detail_upgraded_from_memory", set())
            for index, card in enumerate(identified):
                ckey = card.get("key")
                if not ckey:
                    continue
                if card.get("customized") is True and card.get("upgraded") is None:
                    card["upgraded"] = True
                if isinstance(card.get("upgraded"), bool) and not card.get("_upgraded_from_memory"):
                    mem_slots.discard(index)
                    self._record_battle_upgrade_memory(
                        ckey,
                        card["upgraded"],
                        temp_support=card.get("temp_support"),
                        clipped=bool(card.get("clipped") or self._hif_detail_clipped.get(index, False)),
                    )
            for index, card in enumerate(identified):
                ckey = card.get("key")
                if ckey and card.get("upgraded") is None:
                    remembered = self._lookup_battle_upgrade_memory(ckey)
                    if remembered is not None:
                        card["upgraded"] = remembered
                        card["_upgraded_from_memory"] = True
                        mem_slots.add(index)
            # 两帧稳定的名字身份与详情身份共用本手缓存，邻牌被遮挡时不重复补认。
            for index, card in enumerate(identified):
                if card.get("key"):
                    self._hif_detail_keys[index] = card["key"]
                if card.get("upgraded") is not None:
                    self._hif_detail_upgraded[index] = card["upgraded"]
                if card.get("customized") is not None:
                    self._hif_detail_custom[index] = (card.get("customized"), card.get("custom_count"))
                if card.get("temp_support") is not None:
                    self._hif_detail_temp_support[index] = card["temp_support"]
                if card.get("extra_play_icon") is not None:
                    self._hif_detail_extra_play[index] = card["extra_play_icon"]
                if card.get("box"):
                    lr = (
                        self._hif_label_right(card["box"], frame_results)
                        if frame_results is not None
                        else self._hif_label_right_from_boxes(card["box"], fallback_boxes)
                    )
                    self._hif_detail_clipped[index] = bool(lr is not None and (lr - card["box"][0] - 2) < card["box"][2])
            hand = self._card_hand_snapshot(identified)
            names = [
                self._format_card_label(item[0], item[1], item[2], item[3])
                if len(item) >= 5
                else self._format_card_label(item[0], item[1] if len(item) > 1 else None)
                for item in hand
            ]
            waited = now - self._pending_card_hand_started_at
            note = f"（等待{waited:.1f}秒才稳定）" if waited >= 2 else ""
            self._hif_log_changed(
                "hand", f"HIF手牌: 整手牌识别已稳定 {names}{note}",
                signature=(self._last_turn_count, names), level="debug",
            )
            self._trace_battle_event(
                "hand_stable",
                state="DECIDING",
                reason="hand_confirmed",
                payload={
                    "turn": self._last_turn_count,
                    "hand_card_count": cur_hand_count,
                    "cards": [
                        {
                            "key": c.get("key"),
                            "box": list(c.get("box", ())),
                            "upgraded": c.get("upgraded"),
                            "customized": c.get("customized"),
                            "custom_count": c.get("custom_count"),
                        }
                        for c in identified
                    ],
                },
            )
            self._reset_card_hand_stability()
            return "stable"
        if now - self._pending_card_hand_started_at >= self.TIME_OUT:
            self._hif_log_detection(frame, frame_results or [], "整手牌未稳定超时: 采用最后一次识别")
            hand_text = "、".join(
                self._format_card_label(item[0], item[1], item[2], item[3])
                if len(item) >= 5
                else self._format_card_label(item[0], item[1] if len(item) > 1 else None)
                for item in hand
            ) or "无"
            logger.warning(f"HIF手牌: 手牌识别连续{self.TIME_OUT:.0f}秒仍有波动，按最新结果继续决策：{hand_text}")
            self._reset_card_hand_stability()
            return "stable"
        return "wait"

    @staticmethod
    def _iou(a: list, b: list) -> float:
        """两框交集/并集(IOU)。"""
        ax0, ay0, aw, ah = a
        bx0, by0, bw, bh = b
        ax1, ay1 = ax0 + aw, ay0 + ah
        bx1, by1 = bx0 + bw, by0 + bh
        ix0, iy0 = max(ax0, bx0), max(ay0, by0)
        ix1, iy1 = min(ax1, bx1), min(ay1, by1)
        inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
        union = aw * ah + bw * bh - inter
        return inter / union if union > 0 else 0.0

    @staticmethod
    def _unpack_title_cache(entry: tuple) -> tuple:
        if len(entry) >= 6:
            return entry[0], entry[1], entry[2], entry[3], entry[4], bool(entry[5])
        old_cx, old_roi, old_key, old_upgraded, ref_image = entry
        return old_cx, old_roi, old_key, old_upgraded, ref_image, False

    @staticmethod
    def _unpack_title_cache_meta(entry: tuple) -> tuple[tuple[Optional[bool], Optional[int]], Optional[bool], Optional[bool]]:
        if len(entry) >= 9:
            custom_info = entry[6] if isinstance(entry[6], tuple) and len(entry[6]) == 2 else (None, None)
            return custom_info, entry[7], entry[8]
        return (None, None), None, None

    def _consume_verify_reset_budget(self, index: int) -> bool:
        counts = self.__dict__.setdefault("_hif_verify_reset_counts", {})
        key = (self._last_turn_count, self._hif_hand_geometry, index)
        used = counts.get(key, 0)
        if used < self.HIF_DETAIL_VERIFY_RESET_LIMIT:
            counts[key] = used + 1
            return True
        return False

    def _hif_verify_play_target(
        self,
        context: Context,
        image,
        boxes: list,
        index: int,
        *,
        results: Optional[list] = None,
        pre_turn: Optional[int] = None,
    ) -> bool:
        """出牌前用标题内区 NCC 与定制标复核目标未换卡/换回合；详情补认槽用对齐 NCC 防光晕死循环。"""
        if pre_turn is not None and pre_turn != self._last_turn_count:
            logger.warning(f"HIF出牌前复核: 剩余回合已变化（{pre_turn}→{self._last_turn_count}），取消本次出牌并重新识别手牌")
            return False
        cached_turn = getattr(self, "_hif_title_cache_turns", {}).get(index)
        if cached_turn is not None and self._last_turn_count is not None and cached_turn != self._last_turn_count:
            logger.warning(f"HIF出牌前复核: 手牌记录回合（{cached_turn}）与当前回合（{self._last_turn_count}）不一致，取消本次出牌并重新识别手牌")
            return False
        entry = getattr(self, "_hif_last_title_cache", {}).get(index)
        if not entry:
            return True
        target = self._hif_preview_box(boxes, index)
        if target is None or self._is_raised_box(target, image=image, baseline_y=self._hif_hand_baseline_y(boxes)):
            return True
        _, roi, expected_key, expected_upgraded, ref_image, from_detail = self._unpack_title_cache(entry)
        (expected_custom, expected_custom_count), _, _ = self._unpack_title_cache_meta(entry)
        exp_label = self._format_card_label(expected_key, expected_upgraded, expected_custom, expected_custom_count)
        bv = self._battle_vision()
        if not (bv._is_bgr_image(ref_image) and bv._is_bgr_image(image)):
            return True
        if bv.title_glyph_unchanged(ref_image, image, roi) or (
            not bv.is_card_flashing(image, target) and self._hif_strip_unchanged(ref_image, image, roi)
        ):
            if expected_custom is True and not bv.is_card_flashing(image, target):
                cur_custom, _ = self._detect_custom_badge(
                    image, target, card_kind="hand", yolo_label=self._hif_box_yolo_label(target),
                )
                if cur_custom is False:
                    logger.warning(
                        f"HIF出牌前复核: 第{index + 1}张「{exp_label}」复核识别为未定制（预期已定制），取消本次出牌并重新识别手牌"
                    )
                    return False
            return True
        label_right = (
            self._hif_label_right(target, results)
            if results is not None
            else self._hif_label_right_from_boxes(target, boxes)
        )
        self._hif_last_upgraded = None
        self._hif_last_customized = None
        self._hif_last_custom_count = None
        observed_key = self._identify_by_name(context, image, target, label_right=label_right)
        observed_upgraded = self._hif_last_upgraded
        observed_custom = self._hif_last_customized
        observed_custom_count = self._hif_last_custom_count
        obs_label = (
            self._format_card_label(observed_key, observed_upgraded, observed_custom, observed_custom_count)
            if observed_key
            else "未识别"
        )
        if from_detail:
            if observed_key is not None:
                if observed_key != expected_key:
                    logger.warning(
                        f"HIF出牌前复核: 第{index + 1}张卡复核识别变为「{obs_label}」（预期「{exp_label}」），取消本次出牌并重新识别手牌"
                    )
                    return False
                if expected_upgraded is True and observed_upgraded is False:
                    logger.warning(
                        f"HIF出牌前复核: 第{index + 1}张「{exp_label}」复核识别为未强化（预期已强化），取消本次出牌并重新识别手牌"
                    )
                    return False
                if expected_custom is True and observed_custom is False:
                    logger.warning(
                        f"HIF出牌前复核: 第{index + 1}张「{exp_label}」复核识别为未定制（预期已定制），取消本次出牌并重新识别手牌"
                    )
                    return False
                return True
            flashing = bv.is_card_flashing(image, target)
            aligned = None if flashing else bv.title_ncc_aligned(ref_image, image, roi)
            if not flashing and aligned is not None and aligned >= self.HIF_DETAIL_VERIFY_PASS_NCC:
                return True
            if not flashing and aligned is not None and aligned >= self.HIF_DETAIL_VERIFY_REJECT_NCC:
                resets = getattr(self, "_hif_verify_reset_counts", {}).get(
                    (self._last_turn_count, self._hif_hand_geometry, index), 0
                )
                if resets >= self.HIF_DETAIL_VERIFY_RESET_LIMIT:
                    logger.warning(f"HIF出牌前复核: 第{index + 1}张「{exp_label}」卡面有光效波动但字形吻合，不再重复复核，继续出牌")
                    _log_debug(
                        f"HIF出牌前复核详情: 第{index + 1}张详情槽「{exp_label}」已达复核重置上限"
                        f"(aligned_ncc={aligned:.3f})"
                    )
                    return True
            logger.warning(f"HIF出牌前复核: 第{index + 1}张「{exp_label}」画面仍有波动，取消本次出牌并重新识别手牌")
            _log_debug(
                f"HIF出牌前复核详情: 第{index + 1}张详情槽「{exp_label}」未通过对齐NCC"
                f"(flashing={flashing}, aligned={aligned})"
            )
            return False
        if observed_key != expected_key:
            logger.warning(
                f"HIF出牌前复核: 第{index + 1}张卡复核识别变为「{obs_label}」（预期「{exp_label}」），取消本次出牌并重新识别手牌"
            )
            return False
        if expected_upgraded is True and observed_upgraded is False:
            logger.warning(
                f"HIF出牌前复核: 第{index + 1}张「{exp_label}」复核识别为未强化（预期已强化），取消本次出牌并重新识别手牌"
            )
            return False
        if expected_custom is True and observed_custom is False:
            logger.warning(
                f"HIF出牌前复核: 第{index + 1}张「{exp_label}」复核识别为未定制（预期已定制），取消本次出牌并重新识别手牌"
            )
            return False
        return True

    def _identify_card_cached(self, context: Context, image, index: int, box: list, label_right: Optional[int] = None):
        """优先用标题内区 NCC 复用上一帧同槽卡名，字形变化或首次观测再调用 OCR。"""
        self._hif_last_hand_image = image
        bv = self._battle_vision()
        cache = self.__dict__.setdefault("_hif_last_title_cache", {})
        turn_cache = self.__dict__.setdefault("_hif_title_cache_turns", {})
        cx = box[0] + box[2] // 2
        now_clipped = label_right is not None and (label_right - box[0] - 2) < box[2]
        cached = cache.get(index)
        if cached:
            old_cx, old_roi, old_key, old_upgraded, ref_image, from_detail = self._unpack_title_cache(cached)
            (old_custom, old_custom_count), old_temp_support, old_extra_play = self._unpack_title_cache_meta(cached)
            if (
                old_key
                and abs(old_cx - cx) <= self.CARD_HAND_X_TOLERANCE
                and (
                    bv.title_glyph_unchanged(ref_image, image, old_roi)
                    or (not bv.is_card_flashing(image, box) and self._hif_strip_unchanged(ref_image, image, old_roi))
                )
            ):
                upgraded = old_upgraded
                customized, custom_count = old_custom, old_custom_count
                temp_support = old_temp_support
                extra_play = old_extra_play
                enriched = False
                if not now_clipped and bv._is_bgr_image(image) and not bv.is_card_flashing(image, box):
                    if upgraded is None:
                        badge = self._detect_orange_plus_badge(image, box)
                        if badge is not None:
                            upgraded = badge
                            enriched = True
                    if customized is None:
                        c_flag, c_cnt = self._detect_custom_badge(
                            image, box, card_kind="hand", yolo_label=self._hif_box_yolo_label(box),
                        )
                        c_flag, c_cnt = self._enrich_custom_from_registry(
                            old_key, c_flag, c_cnt, upgraded=upgraded,
                        )
                        if c_flag is not None:
                            customized, custom_count = c_flag, c_cnt
                            enriched = True
                    if extra_play is None:
                        ep = self._detect_extra_play_diamond(image, box, yolo_label=self._hif_box_yolo_label(box))
                        if ep is not None:
                            extra_play = ep
                            enriched = True
                if enriched:
                    cache[index] = (
                        cx,
                        old_roi,
                        old_key,
                        upgraded,
                        ref_image,
                        from_detail,
                        (customized, custom_count),
                        temp_support,
                        extra_play,
                    )
                self._hif_last_upgraded = upgraded
                self._hif_last_customized = customized
                self._hif_last_custom_count = custom_count
                self._hif_last_temp_support = temp_support
                self._hif_last_extra_play_icon = extra_play
                self._hif_last_was_clipped = now_clipped
                return old_key, 0.0
        key, score = self._identify_card(context, image, box, label_right)
        if key and bv._is_bgr_image(image):
            roi = bv.title_strip_roi(box, label_right)
            if roi is not None:
                cache[index] = (
                    cx,
                    roi,
                    key,
                    self._hif_last_upgraded,
                    image,
                    False,
                    (self._hif_last_customized, self._hif_last_custom_count),
                    self._hif_last_temp_support,
                    self._hif_last_extra_play_icon,
                )
                turn_cache[index] = self._last_turn_count
        elif index in cache:
            cache.pop(index, None)
            turn_cache.pop(index, None)
        return key, score

    def _identify_card(self, context: Context, image, box: list, label_right: Optional[int] = None):
        """只读卡名识别单张手牌（禁用卡面模板兜底防串邻牌）；label_right 为右侧邻牌左缘。"""
        if not self._hif_name_index:
            return None, 0.0
        name_key = self._identify_by_name(context, image, box, label_right=label_right)
        return (name_key, 0.0) if name_key else (None, 0.0)

    @classmethod
    def _hif_label_right(cls, box: list, results: list) -> Optional[int]:
        """右侧最近邻牌（含高分不可用牌）的左缘；过滤低分/同槽重叠 useless 防自截断。"""
        bv = cls._battle_vision()
        cx = box[0] + box[2] // 2
        edges = []
        for r in results or []:
            label = getattr(r, "label", None)
            if label not in ("cards", "suggestions", "useless"):
                continue
            score = getattr(r, "score", 0)
            if score < (0.8 if label == "useless" else 0.5):
                continue
            rbox4 = _coerce_box4_local(getattr(r, "box", None))
            if rbox4 is None:
                continue
            rbox = bv.trim_overwide_hand_box(list(rbox4), score)
            if not (rbox[1] >= 800 and 180 <= rbox[3] <= 330):
                continue
            if not (rbox[0] + rbox[2] // 2 > cx + 40 and box[0] < rbox[0] < box[0] + box[2]):
                continue
            if cls._hif_duplicate_box(box, rbox):
                continue
            edges.append(rbox[0])
        return min(edges) if edges else None

    @classmethod
    def _hif_label_right_from_boxes(cls, box: list, boxes: list) -> Optional[int]:
        """无完整 results 时从已过滤牌框列表推算右侧最近邻牌左缘。"""
        cx = box[0] + box[2] // 2
        edges = [
            other[0] for other, _ in boxes
            if other[0] + other[2] // 2 > cx + 40
            and box[0] < other[0] < box[0] + box[2]
            and not cls._hif_duplicate_box(box, other)
        ]
        return min(edges) if edges else None

    @classmethod
    def _hif_full_catalog_keys(cls) -> tuple[str, ...]:
        cached = getattr(cls, "_hif_cached_full_catalog_keys", None)
        if cached is not None:
            return cached
        try:
            meta = cls._card_fallback().load_card_metadata()
            keys = tuple(dict.fromkeys(
                str(entry["name"]) for entry in meta.values()
                if isinstance(entry, dict) and entry.get("name")
            ))
        except Exception:  # pylint: disable=broad-except
            keys = ()
        cls._hif_cached_full_catalog_keys = keys
        return keys

    @classmethod
    def _hif_prefix_parent_bases(cls, scope_keys: tuple[str, ...]) -> frozenset[str]:
        cache = getattr(cls, "_hif_prefix_parent_cache", None)
        if cache is None:
            cache = {}
            cls._hif_prefix_parent_cache = cache
        if scope_keys in cache:
            return cache[scope_keys]
        cf = cls._card_fallback()
        norm_set = {cf.normalize_card_ocr_punctuation(k) for k in scope_keys if k}
        norm_set.discard("")
        parents = frozenset(
            norm for norm in norm_set
            if any(other != norm and other.startswith(norm) for other in norm_set)
        )
        if len(cache) >= 8:
            cache.clear()
        cache[scope_keys] = parents
        return parents

    def _hif_name_key_folded(self, text: str, *, partial: bool = False) -> Optional[str]:
        """形近字折叠（夕→タ、一→ー）后的精确/前缀唯一匹配，用于截断态安全召回。"""
        cf = self._card_fallback()
        folded = cf.fold_card_ocr_confusables(text)
        if not folded:
            return None
        complete = "".join(unicodedata.normalize("NFKC", text or "").split()).endswith("+")
        exact_keys = []
        prefix_keys = []
        for base, entries in self._hif_name_index.items():
            base_folded = cf.fold_card_ocr_confusables(base)
            if base_folded == folded:
                exact_keys.extend(entries)
            if partial and not complete and base_folded.startswith(folded):
                prefix_keys.extend(entries)
        if partial and not complete and (exact_keys or len(folded) >= 3):
            unique = list(dict.fromkeys(prefix_keys))
            return unique[0] if len(unique) == 1 else None
        unique = list(dict.fromkeys(exact_keys))
        return unique[0] if len(unique) == 1 else None

    def _match_detail_name_tolerant(self, text: str) -> Optional[str]:
        if not text or not self._hif_name_index:
            return None
        catalog_keys = tuple(dict.fromkeys(k for entries in self._hif_name_index.values() for k in entries if k))
        if not catalog_keys:
            return None
        full_keys = self._hif_full_catalog_keys() or catalog_keys
        return self._card_fallback().match_card_name_tolerant(
            text, catalog_keys, clipped=False, full_catalog_keys=full_keys,
        )

    @staticmethod
    def _hif_full_name_visible(image, box: list, roi: list, result) -> bool:
        """无强化符号的短名须居中且末尾留白，委托 battle_vision 右白边判据并叠加白闪门禁。"""
        bv = BattleRecognitionMixin._battle_vision()
        text_box4 = _coerce_box4_local(getattr(result, "box", None), require_positive=False)
        box4 = _coerce_box4_local(box, require_positive=False)
        roi4 = _coerce_box4_local(roi, require_positive=False)
        if (
            image is None
            or getattr(image, "shape", ())[:2] != (1280, 720)
            or text_box4 is None
            or box4 is None
            or roi4 is None
        ):
            return False
        x, y, w, h = text_box4
        right = x + w
        # 720×1280 下卡面宽190；检测框常只覆盖其左侧可见部分。
        if (
            x < roi4[0] + 4
            or right > roi4[0] + roi4[2] - 12
            or abs(x + w / 2 - (box4[0] + 95)) > 12
            or not roi4[1] <= y + h / 2 <= roi4[1] + roi4[3]
            or w <= 0
            or h <= 4
        ):
            return False
        if not bv._is_bgr_image(image):
            if cv2 is None or not callable(getattr(cv2, "mean", None)):
                return False
            blank = image[y + 2 : y + h - 2, right + 2 : right + 12]
            return getattr(blank, "size", 0) > 0 and min(cv2.mean(blank)[:3]) > 225
        if bv.is_card_flashing(image, box, ratio=bv.BRIGHT_HAND_FLASH_RATIO):
            return False
        if bv._is_card_flash_or_washed(
            image, int(box[0]), int(box[1]), int(box[2]), int(box[3]), check_nameplate_washout=True,
        ):
            return False
        blank = image[y + 2 : y + h - 2, right + 2 : right + 12, :3]
        if blank.size == 0:
            return False
        bmin = blank.min(axis=2)
        bmax = blank.max(axis=2)
        if (bmin < 165).any():
            return False
        if float(((bmin >= 205) & ((bmax - bmin) <= 35)).mean()) < bv.CLIPPED_SHORT_NAME_WHITE_RATIO_MIN:
            return False
        vis_right = int(roi[0]) + int(roi[2])
        card_right = int(box[0]) + int(box[2])
        if vis_right >= card_right - 2:
            vis_right = card_right - 4
        return bv.has_clipped_title_right_white_margin(image, box, vis_right, min_right_blank=12)

    @classmethod
    def _hif_card_orange_plus_badge(cls, image, box: list) -> Optional[bool]:
        """委托 battle_vision.detect_orange_plus_badge 执行 720p 未遮挡橙红「+」三态检测。"""
        return cls._battle_vision().detect_orange_plus_badge(image, box)

    @classmethod
    def _detect_temp_support_blue_plus(
        cls,
        image,
        box: list,
        vis_right: Optional[int] = None,
        *,
        allow_clipped: bool = False,
        yolo_label: Optional[str] = None,
    ) -> Optional[bool]:
        """委托 battle_vision.detect_temp_support_blue_plus 检测手牌白名条临时支援蓝 `+`。"""
        bv = cls._battle_vision()
        parsed = bv._parse_card_box(box)
        if parsed is None:
            return None
        cbx, _cby, cbw, _cbh = bv._canonical_hand_card_box(*parsed, yolo_label=yolo_label)
        clamped_vr = None if vis_right is None else min(int(vis_right), cbx + cbw)
        return bv.detect_temp_support_blue_plus(
            image,
            box,
            clamped_vr,
            allow_clipped=allow_clipped,
            yolo_label=yolo_label,
        )

    def _infer_clipped_short_name_upgrade(
        self,
        image,
        box: list,
        vis_right: int,
        target_key: str,
        rec_text: str,
        min_p: float,
        mean_p: float,
    ) -> tuple[Optional[bool], Optional[bool]]:
        """4 张叠牌短名条末尾纯白留白时，按高置信 rec.onnx 文本与蓝 `+` 像素复判强化态。"""
        if (
            not rec_text
            or not target_key
            or float(min_p) < self._SHORT_NAME_REC_MIN_CHAR_PROB
            or float(mean_p) < self._SHORT_NAME_REC_MIN_MEAN_PROB
        ):
            return None, None
        compact = "".join(unicodedata.normalize("NFKC", rec_text).split())
        if not compact:
            return None, None
        cf = self._card_fallback()
        rec_base = cf.fold_card_ocr_confusables(compact.rstrip("+"))
        key_base = cf.fold_card_ocr_confusables(self._hif_card_name(target_key))
        if not rec_base or rec_base != key_base:
            return None, None
        trailing_plus = len(compact) - len(compact.rstrip("+"))
        blue_flag = self._detect_temp_support_blue_plus(image, box, vis_right, allow_clipped=True)
        if trailing_plus >= 2:
            return True, True
        if trailing_plus == 1:
            if blue_flag is True:
                return False, True
            if blue_flag is False:
                return True, False
            return None, None
        if blue_flag is False:
            return False, False
        return None, None

    def _resolve_gallery_key_to_index(self, gallery_key: Optional[str]) -> Optional[str]:
        if not gallery_key or not self._hif_name_index:
            return None
        base = self._hif_card_name(gallery_key)
        entries = self._hif_name_index.get(base)
        if not entries:
            return None
        if gallery_key in entries:
            return gallery_key
        return entries[0]

    def _match_single_text_to_name_index(
        self,
        text: str,
        *,
        clipped: bool,
        confidence: Optional[float],
        catalog_keys: tuple[str, ...],
        full_catalog_keys: tuple[str, ...],
        prefix_parents: frozenset[str],
    ) -> tuple[Optional[str], bool]:
        if not text:
            return None, False
        cf = self._card_fallback()
        compact = "".join(unicodedata.normalize("NFKC", text).split())
        has_plus = compact.endswith("+")
        exact = self._hif_name_key(text)
        key = self._hif_name_key(text, partial=True)
        is_partial = key is not None and exact != key
        if key is None and exact is not None and (has_plus or not clipped):
            if has_plus or cf.normalize_card_ocr_punctuation(exact) not in prefix_parents:
                key = exact
                is_partial = False
        if key is None and clipped:
            folded_exact = self._hif_name_key_folded(text, partial=False)
            folded_key = self._hif_name_key_folded(text, partial=True)
            if folded_key is not None:
                key = folded_key
                is_partial = folded_exact != folded_key
        if key is None and exact is None and catalog_keys:
            cand = cf.match_card_name_tolerant(
                text,
                catalog_keys,
                clipped=clipped,
                confidence=confidence,
                full_catalog_keys=full_catalog_keys,
            )
            if cand is not None:
                if not has_plus and cf.normalize_card_ocr_punctuation(cand) in prefix_parents:
                    cand = None
                else:
                    key = cand
                    is_partial = False
        return key, is_partial

    def _identify_by_name(
        self, context: Context, image, box: list, label_right: Optional[int] = None, *, yolo_label: Optional[str] = None,
    ):
        """按活卡/静态图库 → 进程内 rec.onnx → MaaFW OCR 依次识别卡名并按门禁自动入库。"""
        self._hif_last_upgraded = None
        self._hif_last_customized = None
        self._hif_last_custom_count = None
        self._hif_last_temp_support = None
        self._hif_last_extra_play_icon = None
        self._hif_last_was_clipped = False
        self._hif_last_identity_source = "unknown"
        try:
            # 名字居中；优先读可见整宽、避开上一行属性。建议框的光晕可延伸到牌底之外。
            # 手牌重叠时首个区域只读到右侧邻牌左缘，避免把邻牌卡名开头连进本牌卡名。
            bottom = min(box[1] + box[3], 1134)
            width = box[2]
            clipped = False
            if label_right is not None and label_right - box[0] - 2 < width:
                vis_w = label_right - box[0] - 2
                if vis_w < self.HIF_CLIPPED_NAME_MIN_WIDTH:
                    return None
                width = vis_w
                clipped = True
            self._hif_last_was_clipped = clipped
            roi0_x = max(0, box[0])
            roi1_y = max(0, box[1] + box[3] - 52)
            roi1_h = min(58, 1280 - roi1_y)
            roi1_w = min(max(int(box[2] * 0.75), 78), width)
            rois = [[roi0_x, bottom - 32, width, 32]]
            if roi1_h > 0 and roi1_w > 0:
                rois.append([roi0_x, roi1_y, roi1_w, roi1_h])
            cf = self._card_fallback()
            bv = self._battle_vision()
            catalog_keys = tuple(dict.fromkeys(k for entries in self._hif_name_index.values() for k in entries if k))
            full_catalog_keys = self._hif_full_catalog_keys() or catalog_keys
            prefix_parents = self._hif_prefix_parent_bases(full_catalog_keys)
            resolved_label = yolo_label if yolo_label is not None else self._hif_box_yolo_label(box)
            vis_right = int(box[0]) + int(width)
            task_id = self._current_battle_task_id()

            engine = None
            art_res = None
            can_enroll = False
            if bv._is_bgr_image(image) and image.shape[:2] == (1280, 720):
                engine = self._get_battle_perception_engine()
            if engine is not None:
                can_enroll = task_id is not None or getattr(engine, "_default_gallery", None) is not None
                art_res = engine.match_card_art(
                    image,
                    box,
                    task_id=task_id,
                    base_dir=common.BASE_DIR,
                    yolo_label=resolved_label,
                    vis_right=vis_right,
                )
                if art_res["card_id"] is not None and art_res["key"]:
                    gallery_key = self._resolve_gallery_key_to_index(art_res["key"])
                    if gallery_key is not None:
                        unclipped_full = not clipped
                        upgraded = self._detect_orange_plus_badge(image, box) if unclipped_full else None
                        temp_support = self._detect_temp_support_blue_plus(image, box, vis_right)
                        customized, custom_count = self._detect_custom_badge(
                            image, box, card_kind="hand", yolo_label=resolved_label,
                        )
                        extra_play = self._detect_extra_play_diamond(image, box, yolo_label=resolved_label)
                        customized, custom_count = self._enrich_custom_from_registry(
                            gallery_key, customized, custom_count, upgraded=upgraded,
                        )
                        if customized is True:
                            upgraded = True
                        if (
                            upgraded is None
                            and clipped
                            and engine.has_rec_model()
                            and not art_res["flashing"]
                            and bv.has_clipped_title_right_white_margin(image, box, vis_right)
                        ):
                            title_crop = bv._crop_bgr(image, rois[0])
                            if title_crop is not None:
                                s_text, s_min_p, s_mean_p = engine.recognize_title_crop(title_crop)
                                s_up, s_temp = self._infer_clipped_short_name_upgrade(
                                    image, box, vis_right, gallery_key, s_text, float(s_min_p), float(s_mean_p),
                                )
                                if s_up is not None:
                                    upgraded = s_up
                                if s_temp is not None:
                                    temp_support = s_temp
                        if upgraded is None and not self._is_card_upgradable(gallery_key):
                            upgraded = False
                        self._record_battle_upgrade_memory(
                            gallery_key, upgraded, temp_support=temp_support, clipped=clipped,
                        )
                        self._hif_last_upgraded = upgraded
                        self._hif_last_customized = customized
                        self._hif_last_custom_count = custom_count
                        self._hif_last_temp_support = temp_support
                        self._hif_last_extra_play_icon = extra_play
                        self._hif_last_identity_source = str(art_res.get("source") or "live_gallery")
                        return gallery_key

                if engine.has_rec_model() and not art_res["flashing"]:
                    title_crop = bv._crop_bgr(image, rois[0])
                    if title_crop is not None:
                        rec_text, min_p, mean_p = engine.recognize_title_crop(title_crop)
                        if rec_text and float(mean_p) >= self._REC_ONNX_MIN_MEAN_PROB:
                            rec_key, rec_partial = self._match_single_text_to_name_index(
                                rec_text,
                                clipped=clipped,
                                confidence=float(mean_p),
                                catalog_keys=catalog_keys,
                                full_catalog_keys=full_catalog_keys,
                                prefix_parents=prefix_parents,
                            )
                            if rec_key is not None:
                                unclipped_full = not clipped and not rec_partial
                                complete = unclipped_full and "".join(unicodedata.normalize("NFKC", rec_text).split()).endswith("+")
                                upgraded, customized, custom_count, temp_support, extra_play = self._classify_card_attributes(
                                    image,
                                    box,
                                    rec_key,
                                    rec_text,
                                    complete=complete,
                                    unclipped=unclipped_full,
                                    card_kind="hand",
                                    yolo_label=resolved_label,
                                )
                                if (
                                    upgraded is None
                                    and clipped
                                    and not rec_partial
                                    and bv.has_clipped_title_right_white_margin(image, box, vis_right)
                                ):
                                    s_up, s_temp = self._infer_clipped_short_name_upgrade(
                                        image, box, vis_right, rec_key, rec_text, float(min_p), float(mean_p),
                                    )
                                    if s_up is not None:
                                        upgraded = s_up
                                    if s_temp is not None:
                                        temp_support = s_temp
                                self._record_battle_upgrade_memory(
                                    rec_key, upgraded, temp_support=temp_support, clipped=clipped,
                                )
                                self._hif_last_upgraded = upgraded
                                self._hif_last_customized = customized
                                self._hif_last_custom_count = custom_count
                                self._hif_last_temp_support = temp_support
                                self._hif_last_extra_play_icon = extra_play
                                self._hif_last_identity_source = "rec_onnx"
                                cid = self._card_id_for_key(rec_key)
                                if can_enroll and cid is not None and art_res["feature"] is not None:
                                    engine.enroll_hand_card(
                                        cid,
                                        feature=art_res["feature"],
                                        source="hand",
                                        clipped=clipped,
                                        vis_width=int(width),
                                        is_partial=rec_partial,
                                        min_char_prob=float(min_p),
                                        mean_char_prob=float(mean_p),
                                        flashing=art_res["flashing"],
                                        partial_flash=art_res["partial_flash"],
                                        name_p75=art_res["name_p75"],
                                        task_id=task_id,
                                        base_dir=common.BASE_DIR,
                                    )
                                return rec_key

            for roi in rois:
                reco = self._hif_run_ocr_cached(context, "ProduceHIF__ProduceIdentityName", image, roi, r"[^\n]+")
                raw_results = list(reco.filtered_results if reco and reco.hit else [])
                filtered = (
                    [r for r in raw_results if getattr(r, "box", None) is None or r.box[0] < label_right]
                    if label_right is not None
                    else raw_results
                )
                roi_clipped = clipped if roi is rois[0] else True
                matched_pairs = []  # (result, matched_key, is_partial)
                for result in filtered:
                    text = result.text or ""
                    compact = "".join(unicodedata.normalize("NFKC", text).split())
                    has_plus = compact.endswith("+")
                    full_visible = roi is rois[0] and self._hif_full_name_visible(image, box, roi, result)
                    exact = self._hif_name_key(text)
                    key = self._hif_name_key(text, partial=True)
                    is_partial = key is not None and exact != key
                    if key is None and exact is not None and full_visible:
                        key = exact
                        is_partial = False
                    if key is None and roi_clipped:
                        folded_exact = self._hif_name_key_folded(text, partial=False)
                        folded_key = self._hif_name_key_folded(text, partial=True)
                        if folded_key is not None:
                            key = folded_key
                            is_partial = folded_exact != folded_key
                        elif folded_exact is not None and full_visible:
                            key = folded_exact
                            is_partial = False
                    if key is None and exact is None and catalog_keys:
                        conf = getattr(result, "score", getattr(result, "confidence", None))
                        cand = cf.match_card_name_tolerant(
                            text,
                            catalog_keys,
                            clipped=roi_clipped,
                            confidence=conf,
                            full_catalog_keys=full_catalog_keys,
                        )
                        if cand is not None:
                            if not has_plus and not full_visible and cf.normalize_card_ocr_punctuation(cand) in prefix_parents:
                                cand = None
                            else:
                                key = cand
                                is_partial = False
                    if key is not None:
                        matched_pairs.append((result, key, is_partial))
                if roi is rois[0] and clipped and not matched_pairs:
                    # 邻牌左缘常切掉末字的一部分（如「コ」读成「ニ」）；截断名去掉末字再按前缀唯一匹配。
                    trimmed = set()
                    for result in filtered:
                        text = result.text or ""
                        if (
                            len(self._hif_card_name(text)) >= 4
                            and not "".join(unicodedata.normalize("NFKC", text).split()).endswith("+")
                        ):
                            tkey = self._hif_name_key(text[:-1], partial=True) or self._hif_name_key_folded(text[:-1], partial=True)
                            if tkey:
                                trimmed.add(tkey)
                    if len(trimmed) == 1:
                        key = next(iter(trimmed))
                        upgraded, customized, custom_count, temp_support, extra_play = self._classify_card_attributes(
                            image, box, key, "", complete=False, unclipped=False, card_kind="hand", yolo_label=yolo_label,
                        )
                        self._hif_last_upgraded = upgraded
                        self._hif_last_customized = customized
                        self._hif_last_custom_count = custom_count
                        self._hif_last_temp_support = temp_support
                        self._hif_last_extra_play_icon = extra_play
                        self._hif_last_identity_source = "maafw_ocr"
                        return key
                matched_keys = {key for _, key, _ in matched_pairs}
                if len(matched_keys) == 1:
                    key = next(iter(matched_keys))
                    preferred = sorted(
                        matched_pairs,
                        key=lambda item: (
                            item[2],
                            not "".join(unicodedata.normalize("NFKC", item[0].text or "").split()).endswith("+"),
                        ),
                    )
                    result, _, is_partial = preferred[0]
                    raw_text = result.text or ""
                    complete = (
                        not is_partial
                        and roi is rois[0]
                        and self._hif_full_name_visible(image, box, roi, result)
                    )
                    unclipped_full = roi is rois[0] and not clipped and not is_partial
                    upgraded, customized, custom_count, temp_support, extra_play = self._classify_card_attributes(
                        image,
                        box,
                        key,
                        raw_text,
                        complete=complete,
                        unclipped=unclipped_full,
                        card_kind="hand",
                        yolo_label=yolo_label,
                    )
                    self._record_battle_upgrade_memory(
                        key, upgraded, temp_support=temp_support, clipped=clipped,
                    )
                    self._hif_last_upgraded = upgraded
                    self._hif_last_customized = customized
                    self._hif_last_custom_count = custom_count
                    self._hif_last_temp_support = temp_support
                    self._hif_last_extra_play_icon = extra_play
                    self._hif_last_identity_source = "maafw_ocr"
                    if can_enroll and engine is not None and art_res is not None and art_res["feature"] is not None:
                        cid = self._card_id_for_key(key)
                        raw_conf = getattr(result, "score", getattr(result, "confidence", 0.0))
                        ocr_conf = float(raw_conf) if isinstance(raw_conf, (int, float)) else 0.0
                        if cid is not None:
                            engine.enroll_hand_card(
                                cid,
                                feature=art_res["feature"],
                                source="hand",
                                clipped=clipped,
                                vis_width=int(width),
                                is_partial=is_partial,
                                min_char_prob=ocr_conf,
                                mean_char_prob=ocr_conf,
                                flashing=art_res["flashing"],
                                partial_flash=art_res["partial_flash"],
                                name_p75=art_res["name_p75"],
                                task_id=task_id,
                                base_dir=common.BASE_DIR,
                            )
                    return key
                if len(matched_keys) > 1:
                    return None
            return None
        except Exception as exc:
            self._warn_rate_limited(
                "card_name_ocr",
                f"HIF手牌: 卡名识别异常，将重试（{exc}）",
                signature=type(exc).__name__,
                debug_detail=f"HIF手牌卡名识别异常详情: {exc!r}",
            )
            return None

    def _scan_pointer_candidates(self, context: Context, image, *, include_neutral: bool = True) -> list[dict]:
        """全量扫描 4 张绿幕状态指针模板，收集 >= (threshold - margin) 的候选供竞争与槽 0 重叠仲裁。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return []
        hv = self._hud_vision()
        candidates: list[dict] = []
        for entry in hv.POINTER_TEMPLATES:
            if entry.get("neutral") and not include_neutral:
                continue
            margin = float(entry.get("ambiguity_margin", hv.POINTER_AMBIGUITY_MARGIN))
            search_threshold = max(0.0, float(entry["threshold"]) - margin)
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityMatch",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceIdentityMatch": {
                            "recognition": "TemplateMatch",
                            "template": entry["template"],
                            "roi": list(entry["roi"]),
                            "threshold": search_threshold,
                            "method": entry["method"],
                            "green_mask": bool(entry.get("green_mask", True)),
                        }
                    },
                )
            except Exception as e:  # pylint: disable=broad-except
                pointer_name = entry.get("name") or entry.get("id")
                self._warn_rate_limited(
                    f"hud_pointer:{entry['id']}",
                    f"HIF战斗状态: 指针状态（{pointer_name}）识别异常，暂跳过本次读取（{e}）",
                    signature=type(e).__name__,
                    debug_detail=f"HIF指针状态({entry['id']})识别异常详情: {e!r}",
                )
                continue
            raw_hits = getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None)
            if not raw_hits and getattr(reco, "hit", False) and getattr(reco, "best_result", None) is not None:
                raw_hits = [reco.best_result]
            if not raw_hits and getattr(reco, "hit", False):
                raw_hits = [type("_Hit", (), {"box": list(entry["roi"]), "score": float(entry["threshold"])})()]
            for res in raw_hits or ():
                box4 = _coerce_box4_local(getattr(res, "box", None))
                score = getattr(res, "score", None)
                if score is None:
                    score = float(entry["threshold"])
                score_val = float(score)
                if box4 is not None and math.isfinite(score_val) and score_val >= search_threshold:
                    candidates.append({
                        "id": entry["id"],
                        "state": entry["state"],
                        "canonical_state": entry["canonical_state"],
                        "neutral": bool(entry.get("neutral", False)),
                        "box": list(box4),
                        "score": score_val,
                        "threshold": float(entry["threshold"]),
                        "ambiguity_margin": margin,
                        "definition": entry,
                    })
        return candidates

    def _read_active_pointer_state(self, context: Context, image, *, buff_hits=()) -> Optional[str]:
        """全量绿幕竞争识别当前状态指针；对外保中文 3 态/None，内部缓存实测 box 与 stance_neutral。"""
        hv = self._hud_vision()
        include_neutral = self.profession in ("全力", "強気")
        candidates = self._scan_pointer_candidates(context, image, include_neutral=include_neutral)
        resolved = hv.resolve_pointer_candidates(candidates, buff_hits=buff_hits)
        self._active_pointer_candidates = candidates
        self._active_pointer_result = resolved
        self._active_pointer_box = resolved.get("box")
        self._active_pointer_score = resolved.get("score")
        self._active_pointer_neutral = bool(resolved.get("neutral", False))
        return resolved.get("state")

    def _read_full_power_value(self, context: Context, image, *, pointer_box=None) -> Optional[int]:
        """锚定当前状态指针相对框（及宽回退框）读取全力值，走 parse_number_tokens + 3× 补读。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None
        hv = self._hud_vision()
        box4 = _coerce_box4_local(pointer_box if pointer_box is not None else getattr(self, "_active_pointer_box", None))
        rois: list[list[int]] = []
        if box4 is not None:
            box_list = list(box4)
            for offset in hv.FULL_POWER_CHARGE_OFFSETS:
                roi = hv.compute_offset_roi(box_list, offset)
                if roi is not None and roi not in rois:
                    rois.append(roi)
        if not rois:
            rois = [list(hv.FULL_POWER_VALUE_FALLBACK_ROI)]

        def read_views(target_rois: list[list[int]]) -> list[dict]:
            views: list[dict] = []
            for roi in target_rois:
                tokens = self._ocr_hud_tokens(context, image, roi, expected=r"\d+", allow_enlarge=False)
                parsed = hv.parse_number_tokens(tokens, maximum=99, percent=False, min_confidence=0.70)
                parsed["roi"] = tuple(roi)
                views.append(parsed)
            return views

        try:
            views = read_views(rois)
            merged = hv.merge_number_views(views)
            if merged["value"] is not None:
                return int(merged["value"])
            if merged.get("reason") == "conflicting_number_views":
                return None
            fallback_roi = list(hv.FULL_POWER_VALUE_FALLBACK_ROI)
            enlarge_target = rois[0]
            if fallback_roi not in rois:
                fb_merged = hv.merge_number_views(read_views([fallback_roi]))
                if fb_merged["value"] is not None:
                    return int(fb_merged["value"])
                enlarge_target = fallback_roi
            enlarged = self._battle_vision().enlarge_roi_crop(image, enlarge_target, scale=3)
            if enlarged is None:
                return None
            tile, tile_roi = enlarged
            retry = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                tile,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": tile_roi,
                        "expected": r"\d+",
                    }
                },
            )
            parsed_retry = hv.parse_number_tokens(retry, maximum=99, percent=False, min_confidence=0.70)
            return int(parsed_retry["value"]) if parsed_retry["value"] is not None else None
        except Exception as e:  # pylint: disable=broad-except
            self._warn_rate_limited(
                "hud_full_power",
                f"HIF战斗状态: 全力值识别异常，暂跳过本次读取（{e}）",
                signature=type(e).__name__,
                debug_detail=f"HIF全力值识别异常详情: {e!r}",
            )
            return None

    @classmethod
    def _collect_extended_hud_metrics(cls, node, out: set[str]) -> None:
        if isinstance(node, dict):
            metric = node.get("metric")
            if isinstance(metric, str) and "op" in node and "value" in node:
                if metric in cls._EXTENDED_HUD_METRICS:
                    out.add(metric)
                return
            for value in node.values():
                if isinstance(value, (dict, list, tuple, set, frozenset)):
                    cls._collect_extended_hud_metrics(value, out)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for item in node:
                cls._collect_extended_hud_metrics(item, out)

    def _pull_source_needed_for_hand(self, source_name: Optional[str], ps: dict, identified: Optional[list]) -> bool:
        if identified is None or not source_name:
            return True
        seq_id = str(ps.get("seq_id") or source_name)
        if seq_id in (getattr(self, "_reverse_retrieve_attempted", None) or ()):
            return False
        absent = getattr(self, "_pull_source_absent", None) or ()
        if seq_id in absent or f"{seq_id}:{source_name}" in absent or (seq_id, source_name) in absent:
            return False
        decision_need = getattr(self, "_sequence_pull_source_hud_needed", None)
        if callable(decision_need):
            try:
                return bool(decision_need(source_name, ps, identified))
            except TypeError:
                try:
                    return bool(decision_need(source_name, identified))
                except TypeError:
                    pass
        seqs = getattr(self, "_sequences", None) or {}
        rule = seqs.get(source_name) if isinstance(seqs, dict) else None
        targets = tuple(rule.get("targets") or ()) if isinstance(rule, dict) else ()
        if not targets:
            return True
        state = getattr(self, "_followups", None)
        if state is not None:
            if state.active is not None:
                return False
            frule = state.rules.get(source_name) if isinstance(state.rules, dict) else None
            wait_after = bool(frule.get("wait_after_success")) if isinstance(frule, dict) else False
            if source_name in (state.successful | state.released) and not wait_after:
                return False
        hand_keys = {card.get("key") for card in identified if isinstance(card, dict)}
        if source_name in hand_keys:
            return False
        return None in hand_keys or bool(hand_keys & set(targets))

    def _pull_source_conditions(self, identified: Optional[list] = None) -> list:
        out: list = []
        for source_name, ps in self._collect_pull_source_pairs():
            conds = ps.get("conditions")
            if not isinstance(conds, (list, tuple)) or not conds:
                continue
            if self._pull_source_needed_for_hand(source_name, ps, identified):
                out.extend(conds)
        return out

    def _extract_extended_metrics_for_hand(self, identified: list) -> set[str]:
        metrics: set[str] = set()
        hand_keys = {card.get("key") for card in identified or () if isinstance(card, dict)}
        has_unknown = None in hand_keys
        card_rules = getattr(self, "card_hud_rules", None) or {}
        active_card_rules = (
            card_rules
            if has_unknown
            else {k: v for k, v in card_rules.items() if k in hand_keys}
        )
        # 仅在决策侧未提供 _active_hud_metrics_for_hand 统一过滤时才由本方法兜底收集 pull_source 扩展指标。
        include_pull_fallback = not callable(getattr(self, "_active_hud_metrics_for_hand", None))
        pull_conds = self._pull_source_conditions(identified) if include_pull_fallback else None
        for source in (
            getattr(self, "conditional_priority_rules", None),
            getattr(self, "use_conditions", None),
            active_card_rules or None,
            getattr(self, "_drink_hud_rules", None),
            pull_conds or None,
        ):
            if source:
                self._collect_extended_hud_metrics(source, metrics)
        seq_conds = getattr(self, "_sequence_conditions", None) or {}
        need_fn = getattr(self, "_sequence_hud_source_needed", None)
        for start_key, conds in seq_conds.items():
            if conds and (not callable(need_fn) or need_fn(start_key, identified)):
                self._collect_extended_hud_metrics(conds, metrics)
        return metrics

    def _required_hud_metrics(self) -> set[str]:
        """静态汇总当前策略全部 HUD 条件引用的指标集合；未引用时为空集以保持 0 额外开销。"""
        hv = self._hud_vision()
        metrics: set[str] = set()
        super_fn = getattr(super(), "_required_hud_metrics", None)
        if callable(super_fn):
            try:
                metrics |= set(super_fn() or ())
            except Exception:  # pylint: disable=broad-except
                pass
        pull_conds = self._pull_source_conditions()
        for source in (
            getattr(self, "conditional_priority_rules", None),
            getattr(self, "use_conditions", None),
            getattr(self, "card_hud_rules", None),
            getattr(self, "_sequence_conditions", None),
            getattr(self, "_drink_hud_rules", None),
            pull_conds or None,
        ):
            if source:
                metrics |= hv.extract_required_metrics(source)
                self._collect_extended_hud_metrics(source, metrics)
        return metrics

    def _ocr_hud_tokens(
        self,
        context: Context,
        image,
        roi: list[int] | tuple[int, ...],
        *,
        expected: str = r"[^\n]+",
        allow_enlarge: bool = False,
    ) -> list[dict]:
        """单帧读取 HUD 局部 OCR token（复用 ROI 缓存；可选 3× 放大补读）。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return []
        hv = self._hud_vision()
        roi_list = [int(v) for v in roi]
        try:
            reco = self._hif_run_ocr_cached(
                context, "ProduceHIF__ProduceRecognitionScore", image, roi_list, expected,
            )
            tokens = hv.normalize_ocr_tokens(reco)
            if tokens or not allow_enlarge:
                return tokens
            enlarged = self._battle_vision().enlarge_roi_crop(image, roi_list, scale=3)
            if enlarged is None:
                return []
            tile, tile_roi = enlarged
            retry = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                tile,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": tile_roi,
                        "expected": expected,
                    }
                },
            )
            return hv.normalize_ocr_tokens(retry)
        except Exception as exc:  # pylint: disable=broad-except
            self._warn_rate_limited(
                "hud_ocr",
                f"HIF战斗状态: 数值读取异常，暂跳过本次读取（{exc}）",
                signature=(tuple(roi_list), type(exc).__name__),
                debug_detail=f"HIF战斗状态读取异常详情(roi={roi_list}): {exc!r}",
            )
            return []

    def _read_hud_stamina(self, context: Context, image) -> tuple[Optional[int], Optional[int]]:
        """避开左侧爱心 ROI 读取体力；无明确 cur/max 时不以当前体力冒充上限。"""
        hv = self._hud_vision()
        tokens = self._ocr_hud_tokens(context, image, hv.STAMINA_ROI, allow_enlarge=False)
        stamina, obs_max = hv.parse_stamina_tokens(tokens)
        if stamina is None and context is not None and callable(getattr(context, "run_recognition", None)):
            enlarged = self._battle_vision().enlarge_roi_crop(image, hv.STAMINA_ROI, scale=3)
            if enlarged is not None:
                tile, tile_roi = enlarged
                try:
                    retry = context.run_recognition(
                        "ProduceHIF__ProduceRecognitionScore",
                        tile,
                        pipeline_override={
                            "ProduceHIF__ProduceRecognitionScore": {
                                "recognition": "OCR",
                                "roi": tile_roi,
                                "expected": r"[^\n]+",
                            }
                        },
                    )
                    stamina, obs_max = hv.parse_stamina_tokens(hv.normalize_ocr_tokens(retry))
                except Exception as exc:  # pylint: disable=broad-except
                    self._warn_rate_limited(
                        "hud_stamina",
                        f"HIF战斗状态: 体力识别异常，暂跳过本次读取（{exc}）",
                        signature=type(exc).__name__,
                        debug_detail=f"HIF战斗状态体力补充识别异常详情: {exc!r}",
                    )
        if obs_max is not None:
            self._battle_stamina_max = obs_max
        return stamina, getattr(self, "_battle_stamina_max", None)

    def _read_hud_genki(self, context: Context, image) -> Optional[int]:
        """双宽框交叉读取元气值；分歧时双 3× 放大仲裁，双空时放大宽框补读。"""
        hv = self._hud_vision()
        views = []
        for roi in hv.GENKI_ROIS:
            tokens = self._ocr_hud_tokens(context, image, roi, allow_enlarge=False)
            parsed = hv.parse_number_tokens(tokens, maximum=99999, percent=False)
            parsed["roi"] = tuple(roi)
            views.append(parsed)

        def enlarged_reader(roi: tuple[int, int, int, int]):
            if context is None or not callable(getattr(context, "run_recognition", None)):
                return []
            enlarged = self._battle_vision().enlarge_roi_crop(image, roi, scale=3)
            if enlarged is None:
                return []
            tile, tile_roi = enlarged
            try:
                return context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    tile,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "roi": tile_roi,
                            "expected": r"[^\n]+",
                        }
                    },
                )
            except Exception as exc:  # pylint: disable=broad-except
                self._warn_rate_limited(
                    "hud_genki",
                    f"HIF战斗状态: 元气识别异常，暂跳过本次读取（{exc}）",
                    signature=type(exc).__name__,
                    debug_detail=f"HIF战斗状态元气3×放大补读异常详情(roi={list(roi)}): {exc!r}",
                )
                return []

        return hv.resolve_genki_views(views, enlarged_reader=enlarged_reader)["value"]

    def _read_hud_multiplier_and_attribute(
        self,
        context: Context,
        image,
        *,
        need_multiplier: bool,
        need_attribute: bool,
    ) -> tuple[Optional[int], Optional[str]]:
        """读取左上倍率/属性区（共享 3× 补读），并按常规/末回合/额外回合分级印证审查属性。"""
        hv = self._hud_vision()
        tokens = self._ocr_hud_tokens(context, image, hv.MULTIPLIER_ATTR_ROI, allow_enlarge=False)
        multiplier_pct = hv.parse_multiplier_pct(tokens) if need_multiplier else None
        ocr_attr = hv.parse_attribute_tokens(tokens) if need_attribute else None
        if (need_multiplier and multiplier_pct is None) or (need_attribute and ocr_attr is None):
            enlarged = self._battle_vision().enlarge_roi_crop(image, hv.MULTIPLIER_ATTR_ROI, scale=3)
            if enlarged is not None and context is not None and callable(getattr(context, "run_recognition", None)):
                tile, tile_roi = enlarged
                try:
                    retry = context.run_recognition(
                        "ProduceHIF__ProduceRecognitionScore",
                        tile,
                        pipeline_override={
                            "ProduceHIF__ProduceRecognitionScore": {
                                "recognition": "OCR",
                                "roi": tile_roi,
                                "expected": r"[^\n]+",
                            }
                        },
                    )
                    enlarged_tokens = hv.normalize_ocr_tokens(retry)
                    if need_multiplier and multiplier_pct is None:
                        multiplier_pct = hv.parse_multiplier_pct(enlarged_tokens)
                    if need_attribute and ocr_attr is None:
                        ocr_attr = hv.parse_attribute_tokens(enlarged_tokens)
                except Exception as exc:  # pylint: disable=broad-except
                    self._warn_rate_limited(
                        "hud_mult_attr",
                        f"HIF战斗状态: 倍率/属性识别异常，暂跳过本次读取（{exc}）",
                        signature=type(exc).__name__,
                        debug_detail=f"HIF战斗状态倍率/属性补充识别异常详情: {exc!r}",
                    )
        attribute = None
        if need_attribute:
            self._last_ring_remaining_types = None
            bv = self._battle_vision()
            ring_attr_map = {1: "vocal", 2: "dance", 3: "visual"}
            rollover_epoch = int(getattr(self, "_rollover_epoch", 0) or 0)
            remaining = self._last_turn_count
            if rollover_epoch == 0:
                allowed_totals = None
                if remaining == 1:
                    if self.hif_battle_number == 1:
                        allowed_totals = (9,)
                    elif self.hif_battle_number == 2:
                        allowed_totals = (12,)
                    else:
                        allowed_totals = (9, 12)
                resolved = hv.resolve_attribute_and_ring(
                    image,
                    remaining,
                    ocr_attr,
                    allowed_totals=allowed_totals,
                )
                attribute = resolved["attribute"]
                ring = resolved.get("ring")
                if isinstance(ring, dict) and ring.get("remaining_types"):
                    self._last_ring_remaining_types = tuple(int(v) for v in ring["remaining_types"])
                    if remaining is not None and remaining >= 2:
                        final_attr = ring_attr_map.get(ring["remaining_types"][-1])
                        if final_attr:
                            self._ring_final_attribute = final_attr
            else:
                attribute = hv.normalize_attribute(ocr_attr)
            # 常规末回合色环未解或一切额外回合（rollover_epoch >= 1）：用底色 == _ring_final_attribute 双向印证。
            if attribute is None and (rollover_epoch >= 1 or remaining == 1):
                cached_final = getattr(self, "_ring_final_attribute", None)
                if cached_final in ("vocal", "dance", "visual"):
                    color_attr = hv.RING_ATTR_TO_CANONICAL.get(bv.exam_attribute_color(image))
                    if color_attr == cached_final:
                        attribute = cached_final
        return multiplier_pct, attribute

    def _read_hud_buffs(
        self,
        context: Context,
        image,
        required_buff_keys: set[str],
        *,
        ignored_boxes: tuple = (),
        pointer_candidates: Optional[list[dict]] = None,
        pointer_arbitration_out: Optional[dict] = None,
    ) -> tuple[dict[str, int], bool]:
        """按需匹配绿幕 Buff（方案 C：非截断与目标灰区解耦 + 槽 0 指针重叠仲裁 + 窄框复核）。"""
        if not required_buff_keys or context is None or not callable(getattr(context, "run_recognition", None)):
            return {}, False
        hv = self._hud_vision()
        templates = hv.templates_for_buff_keys(required_buff_keys)
        hits: list[dict] = []
        raw_hits_by_entry: dict[str, list[tuple[list[int], float]]] = {}
        has_errors = False
        for entry in templates:
            margin = float(entry.get("ambiguity_margin", hv.BUFF_AMBIGUITY_MARGIN))
            search_threshold = max(0.0, float(entry["threshold"]) - margin)
            query_threshold = min(search_threshold, float(hv.BUFF_ABSENT_MAX_RAW_SCORE))
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityMatch",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceIdentityMatch": {
                            "recognition": "TemplateMatch",
                            "template": entry["template"],
                            "roi": list(entry["roi"]),
                            "threshold": query_threshold,
                            "method": entry["method"],
                            "green_mask": True,
                        }
                    },
                )
            except Exception as exc:  # pylint: disable=broad-except
                labels = getattr(self, "_BATTLE_METRIC_LABELS", None) or {}
                buff_key = entry.get("buff_key")
                metric_key = entry.get("metric")
                metric_label = (
                    (labels.get(metric_key) if metric_key else None)
                    or (labels.get(f"buff:{buff_key}") if buff_key else None)
                    or labels.get(entry.get("id"))
                    or entry.get("name")
                    or entry.get("id")
                )
                self._warn_rate_limited(
                    f"hud_buff:{entry['id']}",
                    f"HIF战斗状态: 状态图标（{metric_label}）识别异常，暂跳过本次读取（{exc}）",
                    signature=type(exc).__name__,
                    debug_detail=f"HIF左侧状态图标匹配异常详情({entry['id']}): {exc!r}",
                )
                has_errors = True
                continue
            raw_hits = getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None)
            if not raw_hits and getattr(reco, "hit", False) and getattr(reco, "best_result", None) is not None:
                raw_hits = [reco.best_result]
            for res in raw_hits or ():
                box4 = _coerce_box4_local(getattr(res, "box", None))
                score = float(getattr(res, "score", 0.0) or 0.0)
                if box4 is not None and math.isfinite(score) and score >= query_threshold:
                    box_list = list(box4)
                    raw_hits_by_entry.setdefault(entry["id"], []).append((box_list, score))
                    if score >= search_threshold:
                        hits.append({"box": box_list, "score": score, "definition": entry})

        wide_ocr_cache: dict[tuple[int, int, int, int], list[dict]] = {}

        def read_wide_views(box: list[int], entry: dict) -> list[list[dict]]:
            views: list[list[dict]] = []
            for offset_key in ("roi_offset", "second_roi_offset"):
                offset = entry.get(offset_key)
                if not offset:
                    continue
                roi = hv.compute_offset_roi(box, offset)
                if roi is None:
                    continue
                roi_key = tuple(roi)
                if roi_key not in wide_ocr_cache:
                    wide_ocr_cache[roi_key] = self._ocr_hud_tokens(context, image, roi, allow_enlarge=False)
                views.append(wide_ocr_cache[roi_key])
            return views

        accepted, had_ambiguity = hv.resolve_buff_template_groups(
            hits,
            value_reader=read_wide_views,
            deduplicate_keys=False,
        )
        matched_boxes: list[list[int]] = []
        seen_keys: set[str] = set()
        buffs: dict[str, int] = {}
        has_unit_conflict = False
        for item in accepted:
            entry = item["definition"]
            buff_key = entry["buff_key"]
            if buff_key in seen_keys:
                had_ambiguity = True
                continue
            box = item["box"]
            wide_views = read_wide_views(box, entry)
            parsed_wide = [hv.parse_buff_value_tokens(raw, entry["format"]) for raw in wide_views]
            if hv.has_incompatible_buff_unit(parsed_wide, entry["format"]):
                # 单位冲突（如 % 槽误中整数模板）绝不占用 seen_keys，放行后续真实 Buff 槽。
                has_unit_conflict = True
                continue
            seen_keys.add(buff_key)
            if entry.get("sidebar", True):
                matched_boxes.append(box)
            if buff_key not in required_buff_keys:
                continue
            digits_offset = entry.get("digits_roi_offset")
            narrow_reader = None
            if digits_offset:
                digits_roi = hv.compute_offset_roi(box, digits_offset)
                if digits_roi is not None:
                    narrow_reader = lambda r=digits_roi: self._ocr_hud_tokens(  # noqa: E731
                        context, image, r, expected=r"\d+", allow_enlarge=True,
                    )
            resolved = hv.resolve_buff_number_views(wide_views, entry["format"], narrow_reader=narrow_reader)
            if resolved["value"] is not None:
                buffs[buff_key] = int(resolved["value"])
            else:
                # 已命中图标但数值 OCR 失败/冲突时，必须标记 has_errors 置 buffs_complete=False，
                # 防止在屏 Buff 被下游规则误判为 0。
                has_errors = True

        # 槽 0 指针 × Buff 重叠仲裁（IoU >= 0.45）：同槽 Buff 得分逼近/反超时拒判指针并置歧义。
        effective_ignored = ignored_boxes
        if pointer_candidates:
            re_pointer = hv.resolve_pointer_candidates(pointer_candidates, buff_hits=hits)
            if pointer_arbitration_out is not None:
                pointer_arbitration_out.update(re_pointer)
            if re_pointer.get("ambiguous"):
                had_ambiguity = True
                effective_ignored = ()

        # 方案 C 目标级灰区拒判：未命中的必需 Buff 若在未认领槽位最高分落入 [0.85, threshold)，保守置不完整。
        if not had_ambiguity:
            for missed_key in required_buff_keys - seen_keys:
                for entry in templates:
                    if entry["buff_key"] != missed_key or entry.get("auxiliary"):
                        continue
                    unclaimed_scores = [
                        sc for bx, sc in raw_hits_by_entry.get(entry["id"], ())
                        if not any(hv.box_iou(bx, acc_box) >= hv.POINTER_BUFF_OVERLAP_IOU for acc_box in matched_boxes)
                    ]
                    max_raw = max(unclaimed_scores) if unclaimed_scores else None
                    if hv.buff_absence_ambiguous(max_raw, float(entry["threshold"])):
                        had_ambiguity = True
                        break
                if had_ambiguity:
                    break

        buffs_complete = hv.is_buff_sidebar_complete(
            image,
            matched_boxes,
            ambiguous=had_ambiguity,
            has_errors=has_errors or has_unit_conflict,
            ignored_boxes=effective_ignored,
        )
        return buffs, buffs_complete

    def _read_hud_internal_template(self, context: Context, image, entry: dict) -> Optional[int]:
        """按需单次采样内用绿幕模板（double_card_effect / additional_card_uses）；未命中恒返 None。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None
        hv = self._hud_vision()
        threshold = float(entry["threshold"])
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "template": entry["template"],
                        "roi": list(entry["roi"]),
                        "threshold": threshold,
                        "method": entry["method"],
                        "green_mask": bool(entry.get("green_mask", True)),
                    }
                },
            )
        except Exception as exc:  # pylint: disable=broad-except
            labels = getattr(self, "_BATTLE_METRIC_LABELS", None) or {}
            buff_key = entry.get("buff_key")
            metric_key = entry.get("metric")
            metric_label = (
                (labels.get(metric_key) if metric_key else None)
                or labels.get(entry.get("id"))
                or (labels.get(f"buff:{buff_key}") if buff_key else None)
                or entry.get("name")
                or entry.get("id")
            )
            self._warn_rate_limited(
                f"hud_internal:{entry['id']}",
                f"HIF战斗状态: 状态图标（{metric_label}）识别异常，暂跳过本次读取（{exc}）",
                signature=type(exc).__name__,
                debug_detail=f"HIF战斗状态图标匹配异常详情({entry['id']}): {exc!r}",
            )
            return None
        raw_hits = getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None)
        if not raw_hits and getattr(reco, "hit", False) and getattr(reco, "best_result", None) is not None:
            raw_hits = [reco.best_result]
        hits = []
        for res in raw_hits or ():
            box4 = _coerce_box4_local(getattr(res, "box", None))
            score = float(getattr(res, "score", 0.0) or 0.0)
            if box4 is not None and math.isfinite(score) and score >= threshold:
                hits.append({"box": list(box4), "score": score, "definition": entry})
        if not hits:
            return None
        accepted, had_ambiguity = hv.resolve_buff_template_groups(hits, deduplicate_keys=True)
        if had_ambiguity or len(accepted) != 1:
            return None
        box = accepted[0]["box"]
        wide_views: list[list[dict]] = []
        for offset_key in ("roi_offset", "second_roi_offset"):
            offset = entry.get(offset_key)
            if not offset:
                continue
            roi = hv.compute_offset_roi(box, offset)
            if roi is None:
                continue
            wide_views.append(self._ocr_hud_tokens(context, image, roi, allow_enlarge=False))
        resolved = hv.resolve_buff_number_views(wide_views, entry["format"])
        return int(resolved["value"]) if resolved["value"] is not None else None

    def _extract_fast_hud_remaining_uses(self, fast_hud_state, image) -> Optional[int]:
        """从 FastHudReader 已采 HudState 读取 remaining_card_uses（有效 int >= 1 才采信）。"""
        src = fast_hud_state
        if src is None:
            cached = self.__dict__.get("_last_fast_hud_state")
            if isinstance(cached, tuple) and len(cached) == 2:
                if image is not None and cached[0] == id(image):
                    src = cached[1]
            elif cached is not None:
                src = cached
        if src is None:
            return None
        val = src.get("remaining_card_uses") if isinstance(src, dict) else getattr(src, "remaining_card_uses", None)
        if type(val) is int and val >= 1:
            return val
        return None

    def _extract_fast_hud_hand_card_count(self, fast_hud_state, image) -> Optional[int]:
        """零 OCR 读取手牌总张数：优先取 fast_hud_state.hand_card_count，否则回落 self._last_hand_card_count。"""
        src = fast_hud_state
        if src is None:
            cached = self.__dict__.get("_last_fast_hud_state")
            if isinstance(cached, tuple) and len(cached) == 2:
                if image is not None and cached[0] == id(image):
                    src = cached[1]
            elif cached is not None:
                src = cached
        if src is not None:
            val = src.get("hand_card_count") if isinstance(src, dict) else getattr(src, "hand_card_count", None)
            if type(val) is int and val >= 0:
                return val
        last = getattr(self, "_last_hand_card_count", None)
        if type(last) is int and last >= 0:
            return last
        return None

    def _read_hud_metrics(
        self,
        context: Context,
        image,
        required_metrics: set[str],
        *,
        attribute: Optional[str] = None,
        remaining_types: Optional[tuple[int, ...]] = None,
        extra_turn: Optional[int] = None,
        sample_double_card_effect: bool = False,
        sample_additional_card_uses: bool = False,
        sample_remaining_card_uses: bool = False,
        fast_hud_state=None,
    ) -> dict:
        hv = self._hud_vision()
        req = set(required_metrics or ())
        need_double = bool(sample_double_card_effect or ("double_card_effect" in req) or ("buff:double_card_effect" in req))
        need_additional = bool(sample_additional_card_uses or ("additional_card_uses" in req))
        need_remaining = bool(sample_remaining_card_uses or ("remaining_card_uses" in req))
        need_final_attr = "is_final_attr_turn" in req
        need_turns_until = "turns_until_last_main_attr" in req

        double_card_effect = None
        if need_double and hv.HUD_INTERNAL_BUFF_TEMPLATES:
            double_card_effect = self._read_hud_internal_template(context, image, hv.HUD_INTERNAL_BUFF_TEMPLATES[0])

        # additional_card_uses 为固定非侧栏徽标（sidebar=False），独立采样，严禁进入侧栏 matched_boxes。
        additional_card_uses = None
        if need_additional and hv.HUD_FIXED_BADGE_TEMPLATES:
            additional_card_uses = self._read_hud_internal_template(context, image, hv.HUD_FIXED_BADGE_TEMPLATES[0])

        bv = self._battle_vision()
        is_real_frame = bv._is_bgr_image(image) and image.shape[:2] == (bv.FRAME_HEIGHT, bv.FRAME_WIDTH)
        remaining_card_uses = self._extract_fast_hud_remaining_uses(fast_hud_state, image)
        if remaining_card_uses is None and need_remaining:
            detector = getattr(hv, "detect_remaining_card_uses", None)
            detector_ran_on_frame = False
            if callable(detector):
                ocr_reader = None
                if context is not None and callable(getattr(context, "run_recognition", None)):
                    def _ocr_reader(*args):
                        if len(args) == 1:
                            return self._ocr_hud_tokens(context, image, args[0], allow_enlarge=False)
                        if len(args) >= 2:
                            return self._ocr_hud_tokens(context, args[0], args[1], allow_enlarge=False)
                        return []
                    ocr_reader = _ocr_reader
                try:
                    detected = detector(image, ocr_reader=ocr_reader, extra_uses_hint=additional_card_uses)
                    detector_ran_on_frame = is_real_frame
                except TypeError:
                    detected = detector(image)
                    detector_ran_on_frame = is_real_frame
                except Exception as exc:  # pylint: disable=broad-except
                    self._warn_rate_limited(
                        "hud_rem_uses",
                        f"HIF战斗状态: 技能卡使用次数识别异常，暂跳过本次读取（{exc}）",
                        signature=type(exc).__name__,
                        debug_detail=f"HIF战斗状态技能卡使用次数检测异常详情: {exc!r}",
                    )
                    detected = None
                if type(detected) is int and detected >= 1:
                    remaining_card_uses = detected
            # 实帧上 detect_remaining_card_uses 主动返回 None（白闪/卡详情预览/变暗）须严格 Fail-Safe，禁回退无护栏模板。
            if remaining_card_uses is None and not detector_ran_on_frame:
                if additional_card_uses is None and not need_additional and hv.HUD_FIXED_BADGE_TEMPLATES:
                    additional_card_uses = self._read_hud_internal_template(
                        context, image, hv.HUD_FIXED_BADGE_TEMPLATES[0],
                    )
                if type(additional_card_uses) is int and additional_card_uses >= 0:
                    remaining_card_uses = 1 + additional_card_uses
        elif remaining_card_uses is None and type(additional_card_uses) is int and additional_card_uses >= 0:
            remaining_card_uses = 1 + additional_card_uses

        is_final_attr_turn: Optional[bool] = None
        turns_until_last_main_attr: Optional[int] = None
        if need_final_attr or need_turns_until:
            ring_attr_map = {1: "vocal", 2: "dance", 3: "visual"}
            rollover_epoch = int(getattr(self, "_rollover_epoch", 0) or 0)
            remaining = self._last_turn_count
            extra_add = (
                int(extra_turn)
                if isinstance(extra_turn, int) and not isinstance(extra_turn, bool) and extra_turn > 0
                else 0
            )
            seq = tuple(int(v) for v in remaining_types) if remaining_types else ()
            if not seq and rollover_epoch == 0 and isinstance(remaining, int) and remaining >= 1:
                allowed_totals = None
                if remaining == 1:
                    if self.hif_battle_number == 1:
                        allowed_totals = (9,)
                    elif self.hif_battle_number == 2:
                        allowed_totals = (12,)
                    else:
                        allowed_totals = (9, 12)
                ring_attr = hv.CANONICAL_TO_RING_ATTR.get(attribute) if attribute else None
                ring = bv.exam_turn_ring(
                    image,
                    remaining,
                    ring_attr,
                    allow_color_attribute=(ring_attr is None),
                    allowed_totals=allowed_totals,
                )
                if isinstance(ring, dict) and ring.get("remaining_types"):
                    seq = tuple(int(v) for v in ring["remaining_types"])
                    self._last_ring_remaining_types = seq
                    if remaining >= 2:
                        final_attr = ring_attr_map.get(seq[-1])
                        if final_attr:
                            self._ring_final_attribute = final_attr
            if seq:
                main_code = seq[-1]
                if need_final_attr:
                    is_final_attr_turn = bool(seq[0] == main_code)
                if need_turns_until:
                    last_main_idx = max(idx for idx, code in enumerate(seq) if code == main_code)
                    turns_until_last_main_attr = last_main_idx + extra_add
            else:
                cached_final = getattr(self, "_ring_final_attribute", None)
                cur_attr = attribute
                if cur_attr is None and cached_final in ("vocal", "dance", "visual"):
                    color_attr = hv.RING_ATTR_TO_CANONICAL.get(bv.exam_attribute_color(image))
                    if color_attr == cached_final:
                        cur_attr = cached_final
                if cur_attr in ("vocal", "dance", "visual") and cached_final in ("vocal", "dance", "visual"):
                    if need_final_attr:
                        is_final_attr_turn = (cur_attr == cached_final)
                    if need_turns_until and cur_attr == cached_final:
                        if rollover_epoch >= 1 and isinstance(remaining, int) and remaining >= 1:
                            turns_until_last_main_attr = (remaining - 1) + extra_add
                        elif remaining == 1:
                            turns_until_last_main_attr = extra_add

        hand_card_count = self._extract_fast_hud_hand_card_count(fast_hud_state, image)
        return {
            "additional_card_uses": additional_card_uses,
            "remaining_card_uses": remaining_card_uses,
            "double_card_effect": double_card_effect,
            "is_final_attr_turn": is_final_attr_turn,
            "turns_until_last_main_attr": turns_until_last_main_attr,
            "hand_card_count": hand_card_count,
        }

    def _sample_hud_snapshot(
        self,
        context: Context,
        image,
        required_metrics: Optional[set[str]] = None,
        *,
        pointer_checked: bool = False,
        full_power_checked: bool = False,
        sample_double_card_effect: bool = False,
        sample_additional_card_uses: bool = False,
        sample_remaining_card_uses: bool = False,
        fast_hud_state=None,
    ):
        """单帧按需惰性采样 BattleHudSnapshot；未引用任何 HUD/内用/扩展指标时 0 额外 OCR/模板调用。"""
        hv = self._hud_vision()
        if required_metrics is not None:
            req = set(required_metrics)
        elif getattr(self, "_hud_required_metrics", None) is not None:
            req = set(self._hud_required_metrics)
        else:
            req = self._required_hud_metrics()

        need_double_card_effect = bool(
            sample_double_card_effect or ("double_card_effect" in req) or ("buff:double_card_effect" in req)
        )
        need_additional_card_uses = bool(sample_additional_card_uses or ("additional_card_uses" in req))
        need_remaining_card_uses = bool(sample_remaining_card_uses or ("remaining_card_uses" in req))

        remaining_turns = self._last_turn_count
        extra_turn = self._pending_extra_turns if self._extra_turn_read_confirmed else None
        pointer_state = hv.normalize_pointer_state(self._active_pointer_state)
        full_power = self._full_power_value
        stamina_max = getattr(self, "_battle_stamina_max", None)

        if (
            not req
            and not need_double_card_effect
            and not need_additional_card_uses
            and not need_remaining_card_uses
        ):
            fast_remaining = self._extract_fast_hud_remaining_uses(fast_hud_state, image)
            hand_card_count = self._extract_fast_hud_hand_card_count(fast_hud_state, image)
            self._is_final_attr_turn = None
            self._turns_until_last_main_attr = None
            self._remaining_card_uses = fast_remaining
            snap = hv.BattleHudSnapshot(
                remaining_turns=remaining_turns,
                stamina_max=stamina_max,
                full_power=full_power,
                pointer_state=pointer_state,
                extra_turn=extra_turn,
                buffs={},
                buffs_complete=False,
            )
            object.__setattr__(snap, "is_final_attr_turn", None)
            object.__setattr__(snap, "turns_until_last_main_attr", None)
            object.__setattr__(snap, "remaining_card_uses", fast_remaining)
            object.__setattr__(snap, "hand_card_count", hand_card_count)
            return snap

        req_buffs = {hv.buff_key_from_metric(m) for m in req if hv.is_buff_metric(m)}
        req_buffs.discard(None)

        if (
            self.profession in ("全力", "強気")
            and not pointer_checked
            and pointer_state is None
            and not getattr(self, "_active_pointer_neutral", False)
            and ("pointer_state" in req or bool(req_buffs))
        ):
            raw_pointer = self._read_active_pointer_state(context, image)
            self._active_pointer_state = raw_pointer
            pointer_state = hv.normalize_pointer_state(raw_pointer)

        pointer_box = getattr(self, "_active_pointer_box", None)
        pointer_neutral = bool(getattr(self, "_active_pointer_neutral", False))

        if (
            self.profession in ("全力", "強気")
            and not full_power_checked
            and full_power is None
            and ("full_power" in req or (pointer_neutral and bool(req_buffs)))
        ):
            full_power = self._read_full_power_value(context, image, pointer_box=pointer_box)
            self._full_power_value = full_power

        stamina = None
        if req & {"stamina", "stamina_max", "stamina_pct"}:
            stamina, stamina_max = self._read_hud_stamina(context, image)

        genki = self._read_hud_genki(context, image) if "genki" in req else None

        multiplier_pct = None
        attribute = None
        ring_types_this_frame = None
        if req & {"multiplier_pct", "attribute"}:
            multiplier_pct, attribute = self._read_hud_multiplier_and_attribute(
                context,
                image,
                need_multiplier=("multiplier_pct" in req),
                need_attribute=("attribute" in req),
            )
            if "attribute" in req:
                ring_types_this_frame = getattr(self, "_last_ring_remaining_types", None)

        buffs: dict[str, int] = {}
        buffs_complete = False
        if req_buffs:
            ignored_boxes: tuple = ()
            if self.profession in ("全力", "強気"):
                if pointer_state is not None:
                    ignored_boxes = (pointer_box,) if pointer_box is not None else (hv.POINTER_SLOT_ROI,)
                elif pointer_neutral and pointer_box is not None and full_power is not None:
                    # stance_neutral 经蓄力读数二次确认后，仅将实测 box 写入 ignored_boxes。
                    ignored_boxes = (pointer_box,)
            pointer_arbitration: dict = {}
            buffs, buffs_complete = self._read_hud_buffs(
                context,
                image,
                req_buffs,
                ignored_boxes=ignored_boxes,
                pointer_candidates=getattr(self, "_active_pointer_candidates", None) if self.profession in ("全力", "強気") else None,
                pointer_arbitration_out=pointer_arbitration,
            )
            if pointer_arbitration.get("ambiguous"):
                self._active_pointer_state = None
                self._active_pointer_box = None
                self._active_pointer_neutral = False
                self._active_pointer_result = pointer_arbitration
                self._full_power_value = None
                pointer_state = None
                full_power = None

        ext = self._read_hud_metrics(
            context,
            image,
            req,
            attribute=attribute,
            remaining_types=ring_types_this_frame,
            extra_turn=extra_turn,
            sample_double_card_effect=need_double_card_effect,
            sample_additional_card_uses=need_additional_card_uses,
            sample_remaining_card_uses=need_remaining_card_uses,
            fast_hud_state=fast_hud_state,
        )
        self._is_final_attr_turn = ext["is_final_attr_turn"]
        self._turns_until_last_main_attr = ext["turns_until_last_main_attr"]
        self._remaining_card_uses = ext["remaining_card_uses"]

        snap = hv.BattleHudSnapshot(
            remaining_turns=remaining_turns,
            stamina=stamina,
            stamina_max=stamina_max,
            genki=genki,
            full_power=full_power,
            pointer_state=pointer_state,
            extra_turn=extra_turn,
            multiplier_pct=multiplier_pct,
            attribute=attribute,
            buffs=buffs,
            buffs_complete=buffs_complete,
            additional_card_uses=ext["additional_card_uses"],
            double_card_effect=ext["double_card_effect"],
        )
        object.__setattr__(snap, "is_final_attr_turn", ext["is_final_attr_turn"])
        object.__setattr__(snap, "turns_until_last_main_attr", ext["turns_until_last_main_attr"])
        object.__setattr__(snap, "remaining_card_uses", ext["remaining_card_uses"])
        object.__setattr__(snap, "hand_card_count", ext["hand_card_count"])
        return snap

    def _play_fallback(self, context: Context, image, results) -> None:
        """兜底出牌：按 fallback 配置跟系统建议或打最高分牌；受组合留卡或使用限制时跳过回合。"""
        try:
            suggestions, useless, cards, suggestions_box, best_box = self._get_card_info(results, image=image)
        except TypeError as exc:
            if "image" not in str(exc):
                raise
            suggestions, useless, cards, suggestions_box, best_box = self._get_card_info(results)
        if self.fallback == "suggestion" and suggestions > 0:
            box = suggestions_box
        else:
            box = best_box

        if box and box[2] > 1 and self._in_range(box):
            label_right = self._hif_label_right(box, results)
            self._hif_last_upgraded = None
            self._hif_last_customized = None
            self._hif_last_custom_count = None
            try:
                key, _ = self._identify_card(context, image, box, label_right)
            except TypeError:
                key, _ = self._identify_card(context, image, box)
            card_text = self._format_card_label(
                key,
                getattr(self, "_hif_last_upgraded", None),
                getattr(self, "_hif_last_customized", None),
                getattr(self, "_hif_last_custom_count", None),
            )
            final_clear = self._is_confirmed_final_turn() if hasattr(self, "_is_confirmed_final_turn") else False
            if self._followups is not None and (
                self._followups.active
                or not self._followups.ordinary_allowed(key, confirmed_final_turn=final_clear)
            ):
                if key:
                    self._hif_skip_reason = f"出牌编排留卡（不单独打出「{card_text}」）"
                else:
                    self._hif_skip_reason = "出牌编排留卡（不单独出牌）"
                self._skip_round(context)
                return
            if not self._allowed_by_use_conditions(key):
                self._hif_skip_reason = f"「{card_text}」未满足使用限制"
                self._skip_round(context)
                return
            kind = "系统建议牌" if box is suggestions_box else "最高分牌"
            logger.info(f"HIF默认出牌: 选定{kind}「{card_text}」，准备出牌")
            self._play_a_card(context, box)
            return

        self._hif_skip_reason = "无可出牌"
        self._skip_round(context)

    def _peek_turn_number(self, context: Context, image) -> Optional[int]:
        """只读探测左上角剩余回合数字，绝不修改回合状态机字段。"""
        try:
            reco = self._hif_run_ocr_cached(
                context,
                "ProduceHIF__ProduceRecognitionScore",
                image,
                self.TURN_COUNT_ROI,
                r"^[1-9]\d?$",
                skip_uniform=True,
                only_rec=True,
                threshold=0.9,
            )
        except Exception:  # pylint: disable=broad-except
            return None
        if not (reco and getattr(reco, "hit", False) and getattr(reco, "filtered_results", None)):
            return None
        results = sorted(
            reco.filtered_results,
            key=lambda r: r.box[0] if getattr(r, "box", None) else 0,
        )
        text = "".join(str(getattr(r, "text", "") or "").strip() for r in results)
        match = re.fullmatch(r"[1-9]\d?", unicodedata.normalize("NFKC", text))
        if not match:
            return None
        val = int(match.group(0))
        if val == 1 and self._looks_like_turn_seven(image):
            return 7
        return val

    def _confirm_or_retry_skip_round(self, context: Context, turn_before_skip: Optional[int]) -> None:
        """点 SKIP 后短窗核验其消失或回合变化；若 ~1.0s 后仍稳定亮显且回合未变则有界补点一次。"""
        tasker = getattr(context, "tasker", None)
        if (
            context is None
            or tasker is None
            or not callable(getattr(context, "run_recognition", None))
            or common._hif_stopping(context)
        ):
            return
        controller = getattr(tasker, "controller", None)
        if "_hif_screencap" not in self.__dict__ and not callable(getattr(controller, "post_screencap", None)):
            return
        bv = self._battle_vision()
        hv = self._hud_vision()
        deadline = self._hif_clock_now() + self.SKIP_CONFIRM_TIMEOUT
        solid_bright_count = 0
        last_solid_bright = False
        while self._hif_clock_now() < deadline and not common._hif_stopping(context):
            if not self._wait_running(context, self.SKIP_CONFIRM_POLL_INTERVAL):
                return
            image = self._hif_screencap(context)
            skip_reco = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
            if not (skip_reco and getattr(skip_reco, "hit", False)):
                return
            is_720p = bv._is_bgr_image(image) and image.shape[:2] == (1280, 720)
            skip_bright = bool(hv._is_playable_skip_card_bright(image)) if is_720p else True
            if skip_bright:
                solid_bright_count += 1
                last_solid_bright = True
            else:
                solid_bright_count = 0
                last_solid_bright = False
            if turn_before_skip is not None:
                cur_turn = self._peek_turn_number(context, image)
                if cur_turn is not None and cur_turn != turn_before_skip:
                    return
        if last_solid_bright and solid_bright_count >= 2 and not common._hif_stopping(context):
            _log_debug("HIF跳过回合: 约1.0秒后SKIP仍亮显且回合未变，执行有界补点一次")
            context.run_task("ProduceHIF__ProduceRecognitionSkipRound")

    def _skip_round(self, context: Context) -> None:
        """空过：跳过本回合；组合等待中记录空过前回合，由回合变化确认空过计数。"""
        reason = self._hif_skip_reason or "策略等待"
        turn_before_skip = self._last_turn_count
        self._reset_hif_recognition()
        self._reset_card_hand_stability()
        self._pending_drink_turn_delta = 0
        if turn_before_skip == 1:
            self._turn_end_forced = True
        self._battle_confirmed_skips = getattr(self, "_battle_confirmed_skips", 0) + 1
        logger.info(f"HIF跳过回合: {reason}")
        if self._followups is not None and self._followups.active and turn_before_skip is not None:
            self._followup_skip_turn = turn_before_skip
            self._followup_skip_deadline = self._hif_clock_now() + self.TIME_OUT
        context.run_task("ProduceHIF__ProduceRecognitionSkipRound")
        self._confirm_or_retry_skip_round(context, turn_before_skip)
        self._wait_until_playable(context)

    def _play_a_card(self, context: Context, box: list) -> bool:
        """选中并确认打出一张手牌，仅观察到画面转换时返回 True。"""
        played = self._play_hif_card(context, box)
        if played:
            self._pending_drink_turn_delta = 0
            self._battle_confirmed_plays = getattr(self, '_battle_confirmed_plays', 0) + 1
        return played

    MOVE_SWIPE_END_HOLD = 350
    MOVE_BUTTON_TEXT_ROI = [320, 1100, 400, 180]

    def _default_move_targets(self) -> list[str]:
        priority = getattr(self, "priority_index", None) or {}
        if any(self._move_name(key) == self.MOVE_TARGET_CARD for key in priority):
            return [self.MOVE_TARGET_CARD]
        if priority:
            return [
                key
                for key, _ in sorted(priority.items(), key=lambda item: item[1])
                if isinstance(key, str) and key
            ]
        return [self.MOVE_TARGET_CARD]

    def _is_move_discard_modal(self, context: Context, image) -> bool:
        if context is None or image is None or not callable(getattr(context, "run_recognition", None)):
            return False
        for roi in self.MOVE_DISCARD_PROMPT_ROIS:
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "roi": list(roi),
                            "expected": self.MOVE_DISCARD_PROMPT_EXPECTED,
                        }
                    },
                )
            except TypeError as exc:
                if "pipeline_override" not in str(exc):
                    raise
                return False
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"HIF移动界面弃牌提示OCR异常: {exc!r}")
                return False
            text = self._extract_move_reco_text(reco)
            if text and ("捨札" in text or "捨て" in text):
                return True
        return False

    def _match_move_target_rank(
        self,
        title: str,
        keys: list[str],
        target_catalog: tuple[str, ...],
        full_keys: tuple[str, ...],
    ) -> Optional[int]:
        norm = self._move_name(title)
        if norm in keys:
            return keys.index(norm)
        if not target_catalog:
            return None
        try:
            cand = self._card_fallback().match_card_name_tolerant(
                title,
                target_catalog,
                clipped=False,
                full_catalog_keys=full_keys or target_catalog,
            )
        except Exception:  # pylint: disable=broad-except
            cand = None
        if cand:
            cand_norm = self._move_name(cand)
            if cand_norm in keys:
                return keys.index(cand_norm)
        return None

    def _handle_move_cards(self, context: Context, image=None) -> bool:
        """处理移动/保留技能卡界面：编排按后续候选、全力/強気与绿茶按保留名单、其余找脚光或职业优先级。"""
        if image is None:
            image = self._hif_screencap(context)
        reco_detail = context.run_recognition("ProduceHIF__ProduceRecognitionChooseMoveCards", image)
        if not (reco_detail and reco_detail.hit):
            # 出牌后会先经过一两帧非保留页；不能在这里清空来源。
            return False
        drink = self._move_drink_source
        hold_source = self._hold_source
        is_hold_flow = False
        try:
            if self._followup_move_targets is not None:
                move_label = getattr(self, "_followup_move_label", None)
                if not move_label:
                    pending_meta = getattr(self, "_pending_drink_turn_meta", None)
                    pending_dedup = getattr(self, "_pending_drink_dedup", None)
                    is_hud_drink = (
                        (isinstance(pending_meta, dict) and pending_meta.get("kind") == "hud")
                        or (isinstance(pending_dedup, tuple) and bool(pending_dedup) and pending_dedup[0] == "hud")
                    )
                    move_label = "HIF条件用饮选卡" if is_hud_drink else "HIF出牌编排选卡"
                ok = self._select_move_cards(context, image, list(self._followup_move_targets), True, move_label)
            elif drink == self.HOLD_GREEN_TEA or (drink is None and self.profession in ("全力", "強気")):
                is_hold_flow = True
                source = drink or hold_source
                ordered = self.hold_priority_ordered
                order_text = "按优先级" if ordered else "先找到先保留"
                label = f"HIF保留（{source}，{order_text}）" if source else f"HIF保留（{order_text}）"
                if source == self.HOLD_MULTI_SOURCE:
                    ok = self._select_move_cards(
                        context, image, self.hold_priority_keys, ordered, label, picks=2, multi=True,
                    )
                else:
                    ok = self._select_move_cards(context, image, self.hold_priority_keys, ordered, label)
            else:
                ok = self._select_move_cards(context, image, self._default_move_targets(), True, "HIF移动选卡")
            # 仅在选牌实际提交成功后才清除来源，失败重试时保留原语义（如 本領発揮+ 双选/绿茶保留）。
            if ok:
                self._last_move_cards_handled = True
                self._move_drink_source = None
                if is_hold_flow:
                    self._hold_source = None
            return ok
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF选卡界面处理异常，将重试（{e}）")
            _log_debug(f"HIF移动/保留选卡界面异常详情: {e!r}")
            return False

    def _move_name(self, text: Optional[str]) -> str:
        return self._hif_card_name(text).replace("腳", "脚")

    def _select_move_cards(self, context: Context, image, targets: list, ordered: bool, label: str,
                           picks: int = 1, multi: bool = False) -> bool:
        """扫描移动页卡组并选卡后移动。

        ordered=True 时按名单顺序取最靠前的；False 时扫描中先找到的即选，找够即停。
        multi=True（本領発揮）点一次只看详情，再点一次才选中；名单非空但都未找到时点取消。
        """
        self._last_move_target_found = None
        keys: list[str] = []
        target_catalog_list: list[str] = []
        for target in targets:
            key = self._move_name(target)
            if key and key not in keys:
                keys.append(key)
                target_catalog_list.append(str(target))
        target_catalog = tuple(target_catalog_list)
        full_keys = self._hif_full_catalog_keys() or tuple(
            dict.fromkeys(k for entries in self._hif_name_index.values() for k in entries if k)
        )
        is_discard = self._is_move_discard_modal(context, image)
        self._move_low_layout = self._move_has_panel(image)
        self._move_offset = 0
        self._move_last_tap = None
        self._move_prev_title = None
        self._move_prev_title_mask = None
        self._move_initial_image = image
        self._move_last_title_image = None
        self._move_last_cell_custom = (None, None)
        found: dict[int, list[dict]] = {}  # 名单顺位 -> 同卡名候选列表，支持 picks>1 同名多选与定制优选
        seen_locations: set = set()
        order_seq = [0]

        def variant_sort_key(entry: dict) -> tuple:
            cust = entry["customized"]
            cnt = self._custom_count_value(entry["custom_count"])
            up = entry["upgraded"]
            if is_discard:
                cust_rank = 0 if cust is False else (1 if cust is None else 2)
                up_rank = 0 if up is False else (1 if up is None else 2)
                return (cust_rank, cnt, up_rank, entry["order"])
            return (
                self._custom_sort_rank(cust),
                -cnt,
                self._upgraded_sort_rank(up),
                entry["order"],
            )

        def entry_is_optimal(entry: dict) -> bool:
            canonical_key = entry["canonical_key"]
            if self._is_card_unique(canonical_key):
                return True
            is_upgradable = self._is_card_upgradable(canonical_key)
            up = entry["upgraded"]
            cust = entry["customized"]
            if is_discard:
                if cust is True:
                    return False
                up_worst = (not is_upgradable) or (up is False)
                if cust is False:
                    return up_worst
                return up_worst if up is not None else True
            up_best = (not is_upgradable) or (up is True)
            if up is False and is_upgradable:
                return False
            if cust is None:
                return up_best if up is not None else True
            limit_fn = getattr(self, "_card_customization_limit", None)
            limit = limit_fn(canonical_key) if callable(limit_fn) else None
            if limit == 0:
                return up_best
            if cust is True:
                if limit is not None and entry["custom_count"] is not None and entry["custom_count"] < limit:
                    return False
                return up_best
            return False

        def on_card(title, location) -> bool:
            if location in seen_locations:
                return False
            if title:
                compact_title = "".join(unicodedata.normalize("NFKC", str(title)).split())
                if not compact_title.endswith("++"):
                    self._record_battle_upgrade_memory(
                        title, self._hif_title_upgraded(title, complete=True), from_detail=True,
                    )
            rank = self._match_move_target_rank(title, keys, target_catalog, full_keys)
            if rank is not None:
                seen_locations.add(location)
                canonical_key = target_catalog[rank] if rank < len(target_catalog) else title
                raw_cust, raw_cnt = getattr(self, "_move_last_cell_custom", (None, None))
                upgraded = self._hif_title_upgraded(title, complete=True)
                cust, cnt = self._apply_custom_catalog_guard(
                    canonical_key, raw_cust, raw_cnt, upgraded=upgraded,
                )
                entry = {
                    "location": location,
                    "title": title,
                    "canonical_key": canonical_key,
                    "customized": cust,
                    "custom_count": cnt,
                    "upgraded": upgraded,
                    "order": order_seq[0],
                }
                order_seq[0] += 1
                found.setdefault(rank, []).append(entry)
                title_label = self._format_card_label(title, upgraded, cust, cnt)
                logger.info(f"{label}: 找到名单第{rank + 1}位「{title_label}」")
            if not ordered:
                all_entries = [e for items in found.values() for e in items]
                if len(all_entries) < picks:
                    return False
                best_k = sorted(all_entries, key=variant_sort_key)[:picks]
                return all(entry_is_optimal(e) for e in best_k)
            if picks == 1:
                return 0 in found and any(entry_is_optimal(e) for e in found[0])
            top_entries = found.get(0, [])
            return len(top_entries) >= picks and sum(1 for e in top_entries if entry_is_optimal(e)) >= picks

        if keys:
            mode_note = "（弃牌优先未定制）" if is_discard else ""
            keys_display = f"{'、'.join(keys[:5])}等共{len(keys)}张" if len(keys) > 5 else "、".join(keys)
            logger.info(f"{label}: 名单：{keys_display}{mode_note}，扫描卡组")
            if len(keys) > 5:
                _log_debug(f"{label}完整名单({len(keys)}张): {'、'.join(keys)}{mode_note}")
            if not self._scan_move_cards(context, on_card, label):
                return False
        chosen = []
        if ordered:
            for rank in sorted(found):
                for entry in sorted(found[rank], key=variant_sort_key):
                    chosen.append((
                        entry["location"],
                        entry["title"],
                        entry["upgraded"],
                        entry["customized"],
                        entry["custom_count"],
                    ))
                    if len(chosen) >= picks:
                        break
                if len(chosen) >= picks:
                    break
        else:
            for rank in sorted(found, key=lambda r: min(e["order"] for e in found[r])):
                for entry in sorted(found[rank], key=variant_sort_key):
                    chosen.append((
                        entry["location"],
                        entry["title"],
                        entry["upgraded"],
                        entry["customized"],
                        entry["custom_count"],
                    ))
                    if len(chosen) >= picks:
                        break
                if len(chosen) >= picks:
                    break
        if not chosen:
            if multi and keys:
                logger.info(f"{label}: 名单卡都未找到，点击取消")
                _log_debug(f"{label}: 名单卡都未找到 → 点取消 @ {self.HOLD_CANCEL_POS}")
                if not self._click_running(context, *self.HOLD_CANCEL_POS, delay=0.8):
                    return False
                self._last_move_target_found = False
                return True
            first = (0, (self.MOVE_COLUMN_X[0], self._move_row0_y()))
            logger.info(f"{label}: {'未配置优先名单' if not keys else '名单卡都未找到'}，默认选择第1张卡")
            pos = self._move_ensure_visible(context, first)
            if pos is None:
                return False
            self._move_tap(context, pos, first)
            if multi:
                self._move_tap(context, pos, first)
            if not self._wait_running(context, 0.8):
                return False
            submitted = self._submit_move(context, label)
            if submitted:
                self._last_move_target_found = False
            return submitted
        for location, title, up, cust, cnt in chosen:
            title_label = self._format_card_label(title, up, cust, cnt)
            pos = self._move_ensure_visible(context, location)
            if pos is None:
                logger.warning(f"{label}: 无法把「{title_label}」滚回可点范围，暂不确认并等待重试")
                return False
            if self._move_last_tap != location or location[0] != self._move_offset:
                self._move_prev_title = None
                self._move_prev_title_mask = None
                self._move_tap(context, pos, location)
                read = self._read_move_title_stable(context)
                expected_rank = self._match_move_target_rank(title, keys, target_catalog, full_keys)
                read_rank = self._match_move_target_rank(read or "", keys, target_catalog, full_keys)
                if self._move_name(read) != self._move_name(title) and (
                    expected_rank is None or read_rank != expected_rank
                ):
                    logger.warning(
                        f"{label}: 再次点选后卡名不符（读到「{read or '未读到'}」，期望「{title_label}」），暂不确认并等待重试"
                    )
                    return False
            if multi:
                self._move_tap(context, pos, None)
                if not self._wait_running(context, 0.8):
                    return False
            logger.info(f"{label}: 选择「{title_label}」")
        if not multi and not self._wait_for_move_enabled(context):
            return False
        required = len(chosen) if multi else 1
        if required >= 2 and not self._confirm_hold_selection_count(context, label, required=required):
            return False
        self._move_submit_required = required
        try:
            submitted = self._submit_move(context, label)
        finally:
            self._move_submit_required = 1
        if submitted:
            self._last_move_target_found = True
        return submitted

    def _submit_move(self, context: Context, label: str, *, required_count: int = 1) -> bool:
        """点确认按钮并确认离开选卡页；多卡保留在计数可解析时须双帧达标，仅在页与按钮均可见时补点。"""
        if required_count >= 2 and not self._confirm_hold_selection_count(context, label, required=required_count):
            return False
        retry_required = max(required_count, int(getattr(self, "_move_submit_required", 1) or 1))
        for attempt in range(1, self.MOVE_SUBMIT_ATTEMPTS + 1):
            if attempt > 1:
                if retry_required >= 2 and not self._confirm_hold_selection_count(
                    context, label, required=retry_required
                ):
                    return False
                logger.warning(f"{label}: 点击确认按钮后仍停留在选卡页，第{attempt}次点击")
            context.run_task("ProduceHIF__ProduceMoveCards")
            deadline = self._hif_clock_now() + self.MOVE_SUBMIT_CONFIRM_TIMEOUT
            image = None
            while self._hif_clock_now() < deadline:
                if not self._wait_running(context, self.MOVE_SUBMIT_POLL):
                    return False
                image = self._hif_screencap(context)
                page = context.run_recognition("ProduceHIF__ProduceRecognitionChooseMoveCards", image)
                if not (page and page.hit):
                    return True
            button = context.run_recognition("ProduceHIF__ProduceMoveCards", image) if image is not None else None
            if not (button and button.hit):
                logger.warning(f"{label}: 仍停留在选卡页但确认按钮不可用，暂不继续点击并等待重试")
                return False
        logger.warning(f"{label}: 点击确认按钮{self.MOVE_SUBMIT_ATTEMPTS}次后仍停留在选卡页，等待重试")
        return False

    def _move_button_ocr_roi(self, button_reco) -> list[int]:
        if not (button_reco and getattr(button_reco, "hit", False)):
            return list(self.MOVE_BUTTON_TEXT_ROI)
        box = _coerce_box4_local(getattr(button_reco, "box", None), require_positive=True)
        if box is None:
            best = getattr(button_reco, "best_result", None)
            box = _coerce_box4_local(getattr(best, "box", None), require_positive=True) if best is not None else None
        if box is not None:
            bx, by, bw, bh = box
            left = max(0, bx - 10)
            top = max(1100, by - 8)
            right = min(720, bx + bw + 10)
            bottom = min(1280, by + bh + 28)
            if right > left and bottom > top:
                return [left, top, right - left, bottom - top]
        return list(self.MOVE_BUTTON_TEXT_ROI)

    @staticmethod
    def _extract_move_reco_text(reco) -> Optional[str]:
        if not (reco and getattr(reco, "hit", False)):
            return None
        items = getattr(reco, "filtered_results", None)
        if items:
            positioned = []
            for idx, item in enumerate(items):
                text = str(getattr(item, "text", "") or "").strip()
                if not text:
                    continue
                coords = _coerce_coords_local(getattr(item, "box", None), min_len=2)
                if coords is not None:
                    positioned.append((coords[1], coords[0], idx, text))
                    continue
                positioned.append((0, idx, idx, text))
            if positioned:
                positioned.sort(key=lambda row: (row[0], row[1], row[2]))
                lines: list[list[tuple[int, int, int, str]]] = []
                for row in positioned:
                    if lines and abs(row[0] - lines[-1][0][0]) <= 18:
                        lines[-1].append(row)
                    else:
                        lines.append([row])
                return " ".join(row[3] for line in lines for row in sorted(line, key=lambda r: (r[1], r[2])))
        best = getattr(reco, "best_result", None)
        best_text = str(getattr(best, "text", "") or "").strip() if best is not None else ""
        if best_text:
            return best_text
        direct = str(getattr(reco, "text", "") or "").strip()
        return direct or None

    def _read_move_button_text(self, context: Context, image, button_reco=None) -> Optional[str]:
        """读取移动/保留确认按钮文本；兼容带文本的测试桩与实机 OCR 覆盖节点。"""
        direct = self._extract_move_reco_text(button_reco)
        if direct:
            return direct
        roi = self._move_button_ocr_roi(button_reco)
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": roi,
                        "expected": self.MOVE_OCR_ALL,
                    }
                },
            )
        except TypeError as exc:
            if "pipeline_override" not in str(exc):
                raise
            return None
        return self._extract_move_reco_text(reco)

    def _confirm_hold_selection_count(self, context: Context, label: str, *, required: int = 2) -> bool:
        """多卡保留提交前计数确认：可解析出 n/m 时须连续两帧满足 required/required；纯文案按钮沿用双帧激活。"""
        if required < 2:
            return True
        bv = self._battle_vision()
        deadline = self._hif_clock_now() + self.MOVE_ENABLED_TIMEOUT
        prev_count_text: Optional[str] = None
        saw_count = False
        plain_enabled = 0
        frames_read = 0
        while self._hif_clock_now() < deadline:
            if common._hif_stopping(context):
                return False
            try:
                image = self._hif_screencap(context)
            except AttributeError:
                return frames_read == 0
            except StopIteration:
                break
            frames_read += 1
            if image is None:
                prev_count_text = None
                plain_enabled = 0
                if not self._wait_running(context, self.MOVE_ENABLED_POLL):
                    return False
                continue
            button = context.run_recognition("ProduceHIF__ProduceMoveCards", image)
            button_hit = bool(button and button.hit)
            ocr_failed = False
            try:
                text = self._read_move_button_text(context, image, button)
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"{label}: 保留按钮计数OCR异常 {exc!r}")
                text = None
                ocr_failed = True
            parsed = bv.parse_hold_selection_count(text) if text else None
            if parsed is not None:
                saw_count = True
                plain_enabled = 0
                if button_hit:
                    if prev_count_text is not None and bv.is_hold_count_satisfied(
                        prev_count_text, text, required=required
                    ):
                        return True
                    prev_count_text = text
                else:
                    prev_count_text = None
            else:
                prev_count_text = None
                if not saw_count and not ocr_failed and button_hit:
                    plain_enabled += 1
                    if plain_enabled >= self.MOVE_ENABLED_STABLE_COUNT:
                        return True
                else:
                    plain_enabled = 0
            if not self._wait_running(context, self.MOVE_ENABLED_POLL):
                return False
        if saw_count:
            logger.warning(f"{label}: 确认按钮已选数量未稳定达到({required}/{required})，暂不确认并等待重试")
        else:
            logger.warning(f"{label}: 点选后确认按钮未稳定可用，暂不确认并等待重试")
        return False

    def _move_tap(self, context: Context, pos, location) -> None:
        if self._click_running(context, *pos):
            self._move_last_tap = location

    def _move_row0_y(self) -> int:
        return self.MOVE_ROW0_Y if getattr(self, "_move_low_layout", True) else self.MOVE_HIGH_ROW0_Y

    def _move_row_click_range(self) -> tuple[int, int]:
        return self.MOVE_ROW_CLICK_RANGE if getattr(self, "_move_low_layout", True) else self.MOVE_HIGH_ROW_CLICK_RANGE

    def _move_list_view(self) -> tuple[int, int, int, int]:
        return self.MOVE_LIST_VIEW if getattr(self, "_move_low_layout", True) else self.MOVE_HIGH_LIST_VIEW

    def _move_has_panel(self, image) -> bool:
        """优先用 square_outline_boxes([457, 569]) 判别移动页首行版式，回退时校验中性浅灰并拒纯白淡入。"""
        bv = self._battle_vision()
        if not bv._is_bgr_image(image) or image.shape[:2] != (1280, 720):
            return True
        boxes = bv.square_outline_boxes(
            image, [self.MOVE_HIGH_ROW0_Y, self.MOVE_ROW0_Y], col_xs=self.MOVE_COLUMN_X,
        )
        high_hits = sum(1 for b in boxes if abs((b[1] + b[3] * 0.5) - self.MOVE_HIGH_ROW0_Y) <= 30)
        low_hits = sum(1 for b in boxes if abs((b[1] + b[3] * 0.5) - self.MOVE_ROW0_Y) <= 30)
        if low_hits != high_hits:
            return low_hits > high_hits
        x0, y0, x1, y1 = self.MOVE_PANEL_PROBE
        band = image[y0:y1, x0:x1, :3]
        mean_val = float(band.mean())
        std_val = float(band.std())
        sat_mean = float((band.max(axis=2) - band.min(axis=2)).mean())
        return 160.0 <= mean_val <= 244.0 and std_val <= 8.0 and sat_mean <= 14.0

    @classmethod
    def _move_title_ink_mask(cls, image):
        """720p 移动页标题区暗字墨水二值掩码（B,G,R<130）；非720p、纯色或像素不足时返回 None。"""
        bv = cls._battle_vision()
        if not bv._is_bgr_image(image) or getattr(image, "shape", ())[:2] != (1280, 720):
            return None
        crop = bv._crop_bgr(image, cls.HIF_MOVE_NAME_ROI)
        if crop is None:
            return None
        mask = (
            (crop[:, :, 0] < cls.MOVE_TITLE_INK_THRESHOLD)
            & (crop[:, :, 1] < cls.MOVE_TITLE_INK_THRESHOLD)
            & (crop[:, :, 2] < cls.MOVE_TITLE_INK_THRESHOLD)
        )
        ink_pixels = int(mask.sum())
        if ink_pixels < cls.MOVE_TITLE_INK_MIN_PIXELS or ink_pixels > int(mask.size * cls.MOVE_TITLE_INK_MAX_RATIO):
            return None
        return mask

    @staticmethod
    def _move_title_mask_iou(mask_a, mask_b) -> float:
        if mask_a is None or mask_b is None or getattr(mask_a, "shape", None) != getattr(mask_b, "shape", None):
            return 0.0
        union = int((mask_a | mask_b).sum())
        if union <= 0:
            return 0.0
        return float((mask_a & mask_b).sum()) / float(union)

    def _read_move_title_stable(self, context: Context) -> Optional[str]:
        """点卡后等标题连续读到相同卡名；第2帧暗字墨水掩码高IoU且异于上一卡时复用首帧OCR。"""
        prev_title = getattr(self, "_move_prev_title", None)
        prev_norm = self._move_name(prev_title) if prev_title else ""
        prev_mask = getattr(self, "_move_prev_title_mask", None)
        deadline = self._hif_clock_now() + self.MOVE_NAME_TIMEOUT
        last, last_mask, last_image, count = None, None, None, 0
        while self._hif_clock_now() < deadline and not context.tasker.stopping:
            if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                break
            image = self._hif_screencap(context)
            last_image = image
            cur_mask = self._move_title_ink_mask(image)
            can_reuse = (
                cur_mask is not None
                and last_mask is not None
                and bool(last)
                and (not prev_norm or self._move_name(last) != prev_norm)
                and self._move_title_mask_iou(cur_mask, last_mask) >= self.MOVE_TITLE_SAME_IOU
                and (
                    prev_mask is None
                    or self._move_title_mask_iou(cur_mask, prev_mask) < self.MOVE_TITLE_PREV_MAX_IOU
                )
            )
            title = last if can_reuse else self._read_hif_move_card_title(context, image)
            if title and title == last:
                count += 1
                if cur_mask is not None:
                    last_mask = cur_mask
            else:
                last = title
                last_mask = cur_mask if title else None
                count = 1 if title else 0
            if count >= self.MOVE_NAME_STABLE_COUNT:
                break
        self._move_prev_title_mask = last_mask if last else None
        self._move_last_title_image = last_image
        return last

    @classmethod
    def _move_cell_selected(cls, image, pos) -> Optional[bool]:
        """卡格四角是否有橙色选中框（统一 battle_vision.is_bright_orange_mask 与 ±12px 角块）；截图不可用时返回 None。"""
        bv = cls._battle_vision()
        if not bv._is_bgr_image(image) or image.shape[:2] != (1280, 720):
            return None
        x, y = int(pos[0]), int(pos[1])
        c, h = cls.MOVE_FRAME_CORNER, cls.MOVE_FRAME_PATCH
        corners = 0
        for dx in (-c, c):
            for dy in (-c, c):
                y0, y1 = max(0, y + dy - h), min(1280, y + dy + h)
                x0, x1 = max(0, x + dx - h), min(720, x + dx + h)
                if y1 <= y0 or x1 <= x0:
                    continue
                orange = bv.is_bright_orange_mask(image[y0:y1, x0:x1, :3])
                corners += int(orange.sum()) > 15
        return corners >= cls.MOVE_FRAME_MIN_CORNERS

    def _move_cell_has_square_outline(self, image, pos, *, anchors=None) -> bool:
        """真实 ndarray 帧上同行存在其他已确认卡格时，用 square_outline_boxes 核验目标格物理四边梯度。"""
        bv = self._battle_vision()
        if not bv._is_bgr_image(image):
            return False
        x, y = int(pos[0]), int(pos[1])
        box_size = int(getattr(bv, "SQUARE_GRID_BOX_SIZE", 132))
        half = box_size // 2
        col_tol = max(16.0, box_size * 0.25)
        row_tol = max(16.0, box_size * 0.25)

        anchor_boxes: list[list[int]] = []
        for item in anchors or ():
            box4 = _coerce_box4_local(item, require_positive=True)
            if box4 is not None:
                ax, ay, aw, ah = box4
                if abs((ax + aw * 0.5) - x) > col_tol and abs((ay + ah * 0.5) - y) <= half:
                    anchor_boxes.append([ax, ay, aw, ah])
                continue
            coords = _coerce_coords_local(item, min_len=2)
            if coords is not None and len(coords) == 2:
                ax, ay = coords
                if abs(ax - x) > col_tol and abs(ay - y) <= half:
                    anchor_boxes.append([int(round(ax - box_size / 2.0)), int(round(ay - box_size / 2.0)), box_size, box_size])

        if anchor_boxes:
            recovered = bv.square_outline_boxes(image, anchor_boxes, col_xs=self.MOVE_COLUMN_X)
            return any(
                abs((bx + bw * 0.5) - x) <= col_tol and abs((by + bh * 0.5) - y) <= row_tol
                for bx, by, bw, bh in recovered
            )

        # 同行尚未扫到其他列（常见最左列 MOVE_COLUMN_X[0]）：仅当同行存在其他物理卡格且本槽四边达标才补回。
        row_boxes = bv.square_outline_boxes(image, [y], col_xs=self.MOVE_COLUMN_X)
        has_self = False
        has_other = False
        for bx, by, bw, bh in row_boxes:
            bcx = bx + bw * 0.5
            bcy = by + bh * 0.5
            if abs(bcy - y) > row_tol:
                continue
            if abs(bcx - x) <= col_tol:
                has_self = True
            else:
                has_other = True
        return has_self and has_other

    def _safe_move_list_image(self, context: Context):
        try:
            return self._move_list_image(context)
        except (AttributeError, StopIteration):
            return None

    def _move_cell_empty(self, context: Context, pos) -> bool:
        """点格后选中框不在该格即为空位；真实帧经四边轮廓复核非空时不判空，截图不可用时不判空。"""
        image = self._move_list_image(context)
        self._move_last_cell_image = image
        if self._move_cell_selected(image, pos) is not False:
            return False
        if self._move_cell_has_square_outline(image, pos, anchors=getattr(self, "_move_row_confirmed", None)):
            return False
        return True

    def _scan_move_cards(self, context: Context, on_card, label: str) -> bool:
        """逐格点卡读标题，交给 on_card(标题, 位置)；返回 True 时停止。被停止任务时返回 False。"""
        previous = []

        def scan(location, pos, row_confirmed=None) -> Optional[bool]:
            if context.tasker.stopping:
                return None
            self._move_tap(context, pos, location)
            title = self._read_move_title_stable(context)
            # 卡组按行排满，末行空位之后不会再有卡；不再下滑防背景动画干扰位移测算。
            if title and previous and title == previous[-1]:
                self._move_row_confirmed = row_confirmed
                self._move_last_cell_image = None
                is_empty = self._move_cell_empty(context, pos)
                if is_empty and self._move_last_cell_image is None:
                    image = self._safe_move_list_image(context)
                    if image is not None and self._move_cell_has_square_outline(image, pos, anchors=row_confirmed):
                        is_empty = False
                if is_empty:
                    logger.debug(f"{label}: 偏移{location[0]} {pos} 为空位，卡组已到底")
                    return True
            previous.append(title)
            self._move_prev_title = title
            if title and row_confirmed is not None:
                row_confirmed.append(pos)
            cell_image = getattr(self, "_move_last_title_image", None)
            if cell_image is None:
                cell_image = getattr(self, "_move_last_cell_image", None)
            if cell_image is None and location[0] == 0:
                cell_image = getattr(self, "_move_initial_image", None)
            if title and cell_image is not None:
                box_size = int(getattr(self._battle_vision(), "SQUARE_GRID_BOX_SIZE", 132))
                half = box_size // 2
                cell_box = [max(0, int(pos[0]) - half), max(0, int(pos[1]) - half), box_size, box_size]
                self._move_last_cell_custom = self._detect_custom_badge(cell_image, cell_box, card_kind="grid")
            else:
                self._move_last_cell_custom = (None, None)
            logger.debug(f"{label}: 偏移{location[0]} {pos} 卡名=[{title or '未读到'}]")
            return bool(title) and on_card(title, location)

        scanned = set()
        self._move_row_confirmed = None
        self._move_last_cell_image = None
        try:
            for _ in range(self.MOVE_MAX_SCROLLS + 1):
                for row, y in self._move_visible_rows():
                    if row in scanned:
                        continue
                    scanned.add(row)
                    row_confirmed: list[tuple[int, int]] = []
                    for x in self.MOVE_COLUMN_X:
                        result = scan((self._move_offset, (x, y)), (x, y), row_confirmed)
                        if result is None:
                            return False
                        if result:
                            return True
                delta = self._move_scroll(context, 1)
                if not delta:
                    break
        finally:
            self._move_row_confirmed = None
            self._move_last_cell_image = None
        return True

    def _move_visible_rows(self) -> list:
        low, high = self._move_row_click_range()
        row0_y = self._move_row0_y()
        rows = []
        for row in range(self.MOVE_MAX_ROWS):
            y = row0_y + row * self.MOVE_ROW_PITCH - self._move_offset
            if low <= y <= high:
                rows.append((row, y))
        return rows

    def _move_list_image(self, context: Context):
        image = self._hif_screencap(context)
        return image if getattr(image, "shape", None) == (1280, 720, 3) else None

    def _move_settled_image(self, context: Context):
        deadline = self._hif_clock_now() + self.MOVE_SCROLL_SETTLE_TIMEOUT
        list_view = self._move_list_view()
        last = None
        while self._hif_clock_now() < deadline:
            if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                return None
            image = self._move_list_image(context)
            if image is None:
                return None
            if last is not None and common._hif_list_still(last, image, list_view):
                return image
            last = image
        return last

    def _move_swipe(self, context: Context, direction: int) -> bool:
        start, end = self.MOVE_SWIPE_SPAN if direction > 0 else self.MOVE_SWIPE_SPAN[::-1]
        return common.swipe_running(
            context,
            self.MOVE_SWIPE_X,
            start,
            self.MOVE_SWIPE_X,
            end,
            self.MOVE_SWIPE_DURATION,
            end_hold=self.MOVE_SWIPE_END_HOLD,
        )

    def _move_scroll(self, context: Context, direction: int) -> Optional[int]:
        """direction=1 看下方、-1 回上方；返回实测位移，0 表示到头，None 表示无法确认（已尝试回到顶部）。"""
        if self._move_offset is None or context.tasker.stopping:
            return None
        before = self._move_list_image(context)
        if before is None or not self._move_swipe(context, direction):
            return None
        self._move_last_tap = None
        after = self._move_settled_image(context)
        delta = common._hif_list_scroll_shift(before, after, direction, self._move_list_view())
        if delta is None:
            logger.warning("HIF选卡界面: 无法确认卡组滚动位移，将回到顶部重新定位")
            self._move_recover_top(context)
            return None
        self._move_offset = 0 if delta == 0 and direction < 0 else self._move_offset + delta
        logger.debug(f"HIF移动界面: 卡组{'下' if direction > 0 else '上'}滑，实测位移={delta}，当前偏移={self._move_offset}")
        return delta

    def _move_recover_top(self, context: Context) -> None:
        """位移无法确认时上滑到列表不再移动，以顶部为基准；仍无法确认时不再按坐标点卡。"""
        list_view = self._move_list_view()
        for _ in range(self.MOVE_MAX_SCROLLS + 2):
            before = self._move_list_image(context)
            if before is None or context.tasker.stopping or not self._move_swipe(context, -1):
                break
            after = self._move_settled_image(context)
            if after is not None and common._hif_list_still(before, after, list_view):
                self._move_offset = 0
                return
        self._move_offset = None

    def _move_ensure_visible(self, context: Context, location) -> Optional[tuple]:
        """把扫描时记下的卡格滚回可点范围，返回当前坐标；无法确认时返回 None。"""
        offset, (x, y) = location
        low, high = self._move_row_click_range()
        for _ in range(self.MOVE_MAX_SCROLLS + 1):
            if self._move_offset is None:
                return None
            current = y + offset - self._move_offset
            if offset == self._move_offset or (low <= current <= high):
                return x, current
            if not self._move_scroll(context, 1 if current > high else -1):
                if self._move_offset is not None and offset == self._move_offset:
                    return x, y
                return None
        return None

    def _wait_for_move_enabled(self, context: Context) -> bool:
        """等待「移动」按钮连续可用，确认点选已生效。"""
        deadline = self._hif_clock_now() + self.MOVE_ENABLED_TIMEOUT
        stable_count = 0
        while self._hif_clock_now() < deadline:
            if common._hif_stopping(context):
                return False
            image = self._hif_screencap(context)
            reco = context.run_recognition("ProduceHIF__ProduceMoveCards", image)
            if reco and reco.hit:
                stable_count += 1
                if stable_count >= self.MOVE_ENABLED_STABLE_COUNT:
                    return True
            else:
                stable_count = 0
            if not self._wait_running(context, self.MOVE_ENABLED_POLL):
                return False
        logger.warning("HIF选卡界面: 点选后确认按钮未稳定可用，暂不确认并等待重试")
        return False

    def _read_hif_move_card_title(self, context: Context, image) -> Optional[str]:
        """只读取 HIF 移动页标题；非目标卡也返回卡名，None 仅表示未读到。"""
        try:
            left, top, width, height = self.HIF_MOVE_NAME_ROI
            # 只把标题裁图交给 OCR；不回退到宽详情区识别效果文字。
            title_image = image[top:top + height, left:left + width].copy()
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", title_image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": [0, 0, width, height],
                        "expected": self.MOVE_OCR_ALL,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            self._warn_rate_limited(
                "move_title_ocr",
                f"HIF选卡: 标题文字识别异常，将重试（{e}）",
                signature=type(e).__name__,
                debug_detail=f"HIF选卡标题文字识别异常详情: {e!r}",
            )
            return None
        if not (reco and reco.hit and reco.filtered_results):
            return None
        # 逐帧读名不写日志；调用方在读稳后记录卡名。
        text = "".join(r.text or "" for r in sorted(reco.filtered_results, key=lambda r: r.box[0]))
        return text if text.strip() else None

    def _match_move_card_name(self, context: Context, image) -> Optional[str]:
        """识别移动页是否为脚光；完整匹配标题，不使用效果或相似度兜底。"""
        text = self._read_hif_move_card_title(context, image)
        return self.MOVE_TARGET_CARD if self._is_move_target(text) else None

    def _is_move_target(self, title: Optional[str]) -> bool:
        return self._hif_card_name(title).replace("腳", "脚") == self.MOVE_TARGET_CARD

    BATTLE_END_ROI = [180, 1030, 400, 180]
    TURN_COUNT_BALANCED_ROI = [24, 61, 76, 60]
    MAX_EXTRA_ROLLOVER = 5

    @staticmethod
    def _is_battle_end(context: Context, image=None, consecutive: list = None) -> bool:
        """反向判定战斗结束：结算页「次へ」模板在跨帧 consecutive 计数中连续命中达标才返回 True。"""
        if image is None:
            fn = common._hif_nonbattle_screencap
            try:
                image = fn(context, max_retry_seconds=300.0)
            except TypeError as exc:
                if "max_retry_seconds" not in str(exc):
                    raise
                image = fn(context)

        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionBattleEnd",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionBattleEnd": {
                        "recognition": "TemplateMatch",
                        "template": "hif/produce/hif_result_next.png",
                        "roi": BattleRecognitionMixin.BATTLE_END_ROI,
                        "threshold": 0.7,
                    }
                },
            )
        except TypeError as exc:
            if "pipeline_override" not in str(exc):
                raise
            reco = context.run_recognition("ProduceHIF__ProduceRecognitionBattleEnd", image)
        _score = 0.0
        best_result = getattr(reco, "best_result", None) if reco else None
        if best_result is not None:
            _score = getattr(best_result, "scoring", None)
            if _score is None:
                _score = getattr(best_result, "score", 0.0) or 0.0
            _score = _score or 0.0
        hit = bool(reco and reco.hit)

        # 连续计数：consecutive 为 [n] 形式传入；用尾部计数避免误退出
        need = BattleRecognitionMixin.BATTLE_END_STABLE
        if consecutive is None:
            consecutive = [0]
        if hit:
            consecutive[0] += 1
        else:
            consecutive[0] = 0
        # 只在连续命中达标时记一行；战斗期间每帧 miss 与单帧命中都不记录。
        if hit and consecutive[0] == need:
            logger.info("HIF战斗: 检测到结算界面，本场战斗结束")
            _log_debug(f"HIF战斗详情: 结算次へ连续{need}帧命中(score={_score:.3f})")
        return consecutive[0] >= need

    def _skip_battle_end_animation(self, context: Context, image) -> None:
        """最后一回合明确无待兑现额外回合且 HUD 稳定消失后，点击可跳过的结算过场。"""
        if self._last_turn_count != 1:
            return
        # 退出战斗的联网阶段可出现通信错误；不重启出牌动作或清空战斗状态。
        if common._hif_retry_network(context, image):
            self._battle_transition_misses = 0
            return
        if not (
            self._extra_turn_read_confirmed
            and self._pending_extra_turns == 0
            and not self._extra_rollover_reserve
        ):
            self._battle_transition_misses = 0
            return
        # 出牌效果与分数结算期间点击无效，可跳过的过场稍后才开始；配额需覆盖整段过场。
        if self._battle_transition_taps >= self.BATTLE_TRANSITION_MAX_TAPS:
            return
        title = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "expected": "残りターン",
                    "roi": [0, 0, 150, 45],
                }
            },
        )
        self._battle_transition_misses = 0 if title and title.hit else self._battle_transition_misses + 1
        now = time.monotonic()
        if self._battle_transition_misses < 3 or now - self._last_battle_transition_tap < 2:
            return
        self._battle_transition_misses = 0
        self._battle_transition_taps += 1
        self._last_battle_transition_tap = now
        _log_debug(f"HIF最后一回合过场: 战斗界面已切离，点击跳过 ({self._battle_transition_taps}/{self.BATTLE_TRANSITION_MAX_TAPS})")
        self._click_running(context, 360, 640)

    @classmethod
    def _looks_like_turn_seven(cls, image) -> bool:
        """OCR 返回 1 时按白色笔画上宽下窄形态复核是否实为 7（限 720p 与居中单字连通域）。"""
        bv = cls._battle_vision()
        if cv2 is None or not bv._is_bgr_image(image) or image.shape[:2] != (1280, 720):
            return False
        x, y, w, h = cls.TURN_COUNT_ROI
        region = image[y : y + h, x : x + w, :3]
        if region.size == 0:
            return False
        white = cv2.inRange(region, np.array([205, 205, 205]), np.array([255, 255, 255]))
        count, labels, stats, _ = cv2.connectedComponentsWithStats(white)
        components = []
        roi_cx = w * 0.5
        for index in range(1, count):
            left, top, width, height, area = (int(value) for value in stats[index])
            if (
                40 <= area <= 500
                and height >= 18
                and width <= 32
                and abs((left + width * 0.5) - roi_cx) <= 10.0
            ):
                components.append((area, index, left, top, width, height))
        if not components:
            return False
        _, index, left, top, width, height = max(components)
        component = labels == index
        band = max(1, height // 4)
        top_pixels = int(component[top : top + band, left : left + width].sum())
        bottom_pixels = int(component[top + height - band : top + height, left : left + width].sum())
        return top_pixels > bottom_pixels * 1.35

    @classmethod
    def _parse_extra_turn_reco(cls, reco, *, min_score: float = 0.0) -> Optional[int]:
        if not (reco and getattr(reco, "hit", False) and getattr(reco, "filtered_results", None)):
            return None
        results = sorted(
            reco.filtered_results,
            key=lambda r: r.box[0] if getattr(r, "box", None) else 0,
        )
        if min_score > 0.0:
            for item in results:
                score = getattr(item, "score", getattr(item, "confidence", None))
                if score is not None and not isinstance(score, bool):
                    try:
                        score_val = float(score)
                    except (TypeError, ValueError):
                        return None
                    if not math.isfinite(score_val) or score_val < min_score:
                        return None
        text = "".join(r.text or "" for r in results)
        match = re.fullmatch(r"\s*\+\s*([1-9]\d?)\s*", unicodedata.normalize("NFKC", text))
        return int(match.group(1)) if match else None

    @classmethod
    def _read_extra_turn_count(cls, context: Context, image) -> Optional[int]:
        """双阈值三态读取尚未转入倒计时的 +N：整框失配/低置信时走蓝墨紧裁 only_rec=True 补读。"""
        bv = cls._battle_vision()
        state = bv.extra_turn_badge_state(image, roi=cls.EXTRA_TURN_ROI)
        if state == "absent":
            return 0
        if state != "present":
            return None
        try:
            reco = context.run_recognition(
                'ProduceHIF__ProduceExtraTurnNumber', image,
                pipeline_override={'ProduceHIF__ProduceExtraTurnNumber': {
                    'recognition': 'OCR', 'roi': cls.EXTRA_TURN_ROI,
                    'expected': r'[+＋0-9０-９]+', 'only_rec': False, 'threshold': cls.EXTRA_TURN_MIN_SCORE,
                }},
            )
            value = cls._parse_extra_turn_reco(reco, min_score=cls.EXTRA_TURN_MIN_SCORE)
            if value is not None:
                return value
            tight_roi = bv.extra_turn_blue_tight_roi(image, roi=cls.EXTRA_TURN_ROI)
            if tight_roi is None:
                return None
            retry = context.run_recognition(
                'ProduceHIF__ProduceExtraTurnNumber', image,
                pipeline_override={'ProduceHIF__ProduceExtraTurnNumber': {
                    'recognition': 'OCR', 'roi': tight_roi,
                    'expected': r'[+＋0-9０-９]+', 'only_rec': True, 'threshold': cls.EXTRA_TURN_TIGHT_MIN_SCORE,
                }},
            )
            return cls._parse_extra_turn_reco(retry, min_score=cls.EXTRA_TURN_TIGHT_MIN_SCORE)
        except Exception as error:
            logger.debug(f'HIF追加回合标记未确认: {error!r}')
            return None

    def _read_turn_count(self, context: Context, image) -> Optional[int]:
        """读左上角「残りターン」环中心剩余回合数：严格单调/初星湯显式额度与零漏洞额外回合转入。"""
        self._extra_turn_transition = False
        rollover_seen = self._extra_rollover_seen
        self._extra_rollover_seen = None
        extra = self._read_extra_turn_count(context, image)
        self._extra_turn_ever_checked = True
        known_reserve = self._extra_rollover_reserve
        if known_reserve is None and isinstance(self._pending_extra_turns, int) and self._pending_extra_turns > 0:
            known_reserve = self._pending_extra_turns
        forced_end = bool(getattr(self, "_turn_end_forced", False))
        self._extra_turn_raw = extra
        self._pending_extra_turns = extra
        if extra is not None and extra > 0:
            self._extra_rollover_reserve = extra
            self._extra_turn_read_confirmed = True
        elif extra is None:
            # 遇闪白/半遮挡返回 None 时绝不抹除已确认的 +N 储备记忆（根治新坑 H）。
            if known_reserve is not None and known_reserve > 0:
                self._extra_rollover_reserve = known_reserve
            self._extra_turn_read_confirmed = False
        else:
            if self._last_turn_count == 1 and ((known_reserve is not None and known_reserve > 0) or forced_end):
                if known_reserve is not None and known_reserve > 0:
                    self._extra_rollover_reserve = known_reserve
                self._extra_turn_read_confirmed = False
            else:
                self._extra_rollover_reserve = None
                self._extra_turn_read_confirmed = True

        try:
            # 固定数字区已经定位；省去文字检测，避免4被裁成窄框后识别成X；走同 ROI 像素缓存避免重复 OCR。
            reco = self._hif_run_ocr_cached(
                context,
                "ProduceHIF__ProduceRecognitionScore",
                image,
                self.TURN_COUNT_ROI,
                r"^[1-9]\d?$",
                skip_uniform=True,
                only_rec=True,
                threshold=0.9,
            )
        except Exception as e:  # pylint: disable=broad-except
            self._warn_rate_limited(
                "turn_count_ocr",
                f"HIF战斗: 剩余回合数识别异常，将重试（{e}）",
                signature=type(e).__name__,
                debug_detail=f"HIF战斗剩余回合数(主读)识别异常详情: {e!r}",
            )
            return None
        if not (reco and reco.hit and reco.filtered_results):
            # 主读法失败后，用另一种 OCR 裁剪方式补读；不沿用旧回合数猜测。
            try:
                reco = self._hif_run_ocr_cached(
                    context,
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    self.TURN_COUNT_ROI,
                    r"^[1-9]\d?$",
                    skip_uniform=True,
                    only_rec=False,
                    threshold=0.3,
                )
            except Exception as e:  # pylint: disable=broad-except
                self._warn_rate_limited(
                    "turn_count_ocr",
                    f"HIF战斗: 剩余回合数识别异常，将重试（{e}）",
                    signature=type(e).__name__,
                    debug_detail=f"HIF战斗剩余回合数(复核)识别异常详情: {e!r}",
                )
                return None
            if not (reco and reco.hit and reco.filtered_results):
                bv = self._battle_vision()
                if bv._is_bgr_image(image):
                    # 贴边数字在窄框漏读时，依次补扫宽框、上游第三平衡框，最后走 3× 放大。
                    for label, roi in (
                        ("宽框", self.TURN_COUNT_WIDE_ROI),
                        ("平衡框", self.TURN_COUNT_BALANCED_ROI),
                    ):
                        try:
                            reco = self._hif_run_ocr_cached(
                                context,
                                "ProduceHIF__ProduceRecognitionScore",
                                image,
                                roi,
                                r"^[1-9]\d?$",
                                skip_uniform=True,
                                only_rec=False,
                                threshold=0.3,
                            )
                        except Exception as e:  # pylint: disable=broad-except
                            self._warn_rate_limited(
                                "turn_count_ocr",
                                f"HIF战斗: 剩余回合数识别异常，将重试（{e}）",
                                signature=type(e).__name__,
                                debug_detail=f"HIF战斗剩余回合数({label}补充)识别异常详情: {e!r}",
                            )
                            return None
                        if reco and reco.hit and reco.filtered_results:
                            _log_debug(f"HIF剩余回合OCR{label}补读: {[result.text for result in reco.filtered_results]}")
                            break
                if not (reco and reco.hit and reco.filtered_results):
                    # 常规与扩展框均未读出时，对小号描边数字做 3× 放大补读；仍受 1/7 纠错与单步约束。
                    enlarged = bv.enlarge_roi_crop(image, self.TURN_COUNT_ROI, scale=3)
                    if enlarged is None:
                        return None
                    tile, tile_roi = enlarged
                    try:
                        reco = context.run_recognition(
                            "ProduceHIF__ProduceRecognitionScore", tile,
                            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                                "recognition": "OCR", "roi": tile_roi,
                                "expected": r"^[1-9]\d?$", "only_rec": False, "threshold": 0.5,
                            }},
                        )
                    except Exception as e:  # pylint: disable=broad-except
                        self._warn_rate_limited(
                            "turn_count_ocr",
                            f"HIF战斗: 剩余回合数识别异常，将重试（{e}）",
                            signature=type(e).__name__,
                            debug_detail=f"HIF战斗剩余回合数(放大补充)识别异常详情: {e!r}",
                        )
                        return None
                    if not (reco and reco.hit and reco.filtered_results):
                        return None
                    _log_debug(f"HIF剩余回合OCR 3×放大补读: {[result.text for result in reco.filtered_results]}")
            else:
                _log_debug(f"HIF剩余回合OCR复核: 直接读取为空，文字检测补读={[result.text for result in reco.filtered_results]}")
        candidates = []
        digit_parts = []
        results = sorted(
            reco.filtered_results,
            key=lambda result: result.box[0] if getattr(result, "box", None) else 0,
        )
        for result in results:
            text = result.text or ""
            candidates.extend(int(m.group(0)) for m in re.finditer(r"\d{1,2}", text))
            digit_parts.extend(re.findall(r"\d", text))
        # OCR 偶尔把12/11拆成两个结果；按水平顺序拼回完整两位数。
        if len(digit_parts) == 2:
            candidates.append(int("".join(digit_parts)))
        candidates = [turn for turn in candidates if turn >= 1]
        if not candidates:
            return None

        if set(candidates) == {1} and self._looks_like_turn_seven(image):
            _log_debug("HIF剩余回合OCR纠错: OCR=1，白色笔画顶部宽、底部窄 → 7")
            candidates = [7]

        previous = self._last_turn_count
        if previous is None:
            # 若 OCR 将两位数拆成多个候选，首次读取优先采用较大的完整数值。
            turn = max(candidates)
            self._last_turn_count = turn
            self._extra_rollover_seen = None
            self._turn_end_forced = False
            return turn

        drink_delta = max(0, int(getattr(self, "_pending_drink_turn_delta", 0) or 0))
        if drink_delta > 0:
            boosted = [c for c in candidates if previous < c <= previous + drink_delta]
            if boosted:
                target = max(boosted)
                if target - previous >= 2 and rollover_seen != target:
                    self._extra_rollover_seen = target
                    return None
                self._pending_drink_turn_delta = 0
                self._turn_epoch = int(getattr(self, "_turn_epoch", 0) or 0) + 1
                self._last_turn_count = target
                self._extra_rollover_seen = None
                self._turn_end_forced = False
                logger.info(f"HIF战斗: 因饮料效果，剩余回合增加 {previous}→{target}")
                _log_debug(f"HIF战斗详情: 剩余回合增加 {previous}→{target} (epoch={self._turn_epoch})")
                return target

        if previous >= 2:
            # 常态严格单调递减/保持（0 <= previous - turn <= 1），彻底拒收 5→6 向上误读。
            plausible = [c for c in candidates if 0 <= previous - c <= self.TURN_COUNT_MAX_STEP]
            if not plausible:
                _log_debug(
                    f"HIF剩余回合OCR跳变: 上次={previous}, 本次={candidates}，"
                    "超出单回合允许变化范围，忽略本次结果"
                )
                return None
            turn = min(plausible, key=lambda value: abs(value - previous))
            if turn < previous:
                self._pending_drink_turn_delta = 0
            self._last_turn_count = turn
            self._extra_rollover_seen = None
            return turn

        # previous == 1：额外回合转入与半切帧防护状态机
        active_reserve = self._extra_rollover_reserve
        if extra is None:
            # ① 存在待兑现储备或刚强制 SKIP 时绝不落入步长，直接返 None 等徽标清晰（根治 #526 P0-3）。
            if (active_reserve is not None and active_reserve > 0) or forced_end:
                return None
            if 1 in candidates:
                self._last_turn_count = 1
                return 1
            _log_debug(f"HIF剩余回合OCR跳变: 上次=1, 本次={candidates}（追加回合标记未确认），忽略本次结果")
            return None

        if extra > 0:
            if 1 in candidates:
                self._last_turn_count = 1
                return 1
            _log_debug(f"HIF剩余回合OCR跳变: 上次=1(+{extra}), 本次={candidates}，忽略本次结果")
            return None

        # extra == 0
        # ② 徽标刚消失但数字滞留 1 且储备 >= 2 且非强制 SKIP：半切帧暂缓决策（根治新坑 I）。
        if active_reserve is not None and active_reserve >= 2 and set(candidates) == {1} and not forced_end:
            self._extra_turn_read_confirmed = False
            return None

        rollover_target = None
        if active_reserve is not None and active_reserve > 0 and active_reserve in candidates:
            rollover_target = active_reserve
        else:
            elevated = [
                c for c in candidates
                if 2 <= c <= self.MAX_EXTRA_ROLLOVER and (active_reserve is None or c > active_reserve)
            ]
            if elevated:
                rollover_target = max(elevated)
            elif forced_end:
                min_target = active_reserve if (active_reserve is not None and active_reserve >= 2) else 1
                valid_forced = [c for c in candidates if min_target <= c <= self.MAX_EXTRA_ROLLOVER]
                if valid_forced:
                    rollover_target = min(valid_forced)

        if rollover_target is not None:
            if rollover_seen != rollover_target:
                self._extra_rollover_seen = rollover_target
                self._extra_turn_read_confirmed = False
                return None  # 两帧确认标记消失及新倒计时，避免动画中间帧误判
            turn = rollover_target
            self._last_turn_count = turn
            self._rollover_epoch = int(getattr(self, "_rollover_epoch", 0) or 0) + 1
            self._turn_epoch = int(getattr(self, "_turn_epoch", 0) or 0) + 1
            self._extra_turn_transition = True
            self._extra_turn_read_confirmed = True
            self._extra_rollover_reserve = None
            self._extra_rollover_seen = None
            self._turn_end_forced = False
            self._pending_drink_turn_delta = 0
            logger.info(f"HIF战斗: 进入追加回合，剩余回合更新为{turn}")
            _log_debug(f"HIF战斗详情: 剩余1回合结束，+{turn}转为倒计时{turn} (epoch={self._rollover_epoch})")
            return turn

        if 1 in candidates and active_reserve is None and not forced_end:
            self._last_turn_count = 1
            self._extra_rollover_seen = None
            return 1

        _log_debug(
            f"HIF剩余回合OCR跳变: 上次=1, 本次={candidates}，"
            "超出单回合允许变化范围，忽略本次结果"
        )
        return None

    def _classify_wait_yolo_dets(self, image, raw_dets) -> tuple[list[dict], list[dict]]:
        """拆分手牌区与中屏飞牌区 YOLO 检测，复用静息几何与 hand_moving 局部稳态核验。"""
        bv = self._battle_vision()
        hand_dets: list[dict] = []
        flight_dets: list[dict] = []
        for det in raw_dets or ():
            label = det.get("label")
            box4 = _coerce_box4_local(det.get("box"))
            score = float(det.get("score") or 0.0)
            if label not in ("cards", "suggestions", "useless") or box4 is None or score < 0.5:
                continue
            bx, by, bw, bh = box4
            if 300 <= by < 740 and 120 <= bw <= 260 and 180 <= bh <= 350:
                if not bv.is_detail_panel_false_card(image, [bx, by, bw, bh]):
                    flight_dets.append({"box": [bx, by, bw, bh], "yolo_label": label})
            elif self.CARD_Y_MIN <= by <= self.CARD_Y_MAX and bw >= 90 and 180 <= bh <= 330:
                hand_dets.append({"box": [bx, by, bw, bh], "yolo_label": label})
        return hand_dets, flight_dets

    @staticmethod
    def _observe_settle_compat(
        settle,
        probe_metrics,
        *,
        now_s: float,
        screencap_ms: float,
        extra_play_banner: bool,
        score_jumping: bool,
        expected_sleep_ms: float,
        hand_box_stable: bool,
        score_animating: bool = False,
    ):
        """向后兼容调用 settle.observe（逐层回退新旧关键字参数，不吞内部 TypeError）。"""
        attempts = (
            {
                "extra_play_banner": extra_play_banner,
                "score_jumping": score_jumping,
                "score_animating": score_animating,
                "expected_sleep_ms": expected_sleep_ms,
                "hand_box_stable": hand_box_stable,
            },
            {
                "extra_play_banner": extra_play_banner,
                "score_jumping": score_jumping,
                "expected_sleep_ms": expected_sleep_ms,
                "hand_box_stable": hand_box_stable,
            },
            {
                "extra_play_banner": extra_play_banner,
                "score_jumping": score_jumping,
                "score_animating": score_animating,
            },
            {
                "extra_play_banner": extra_play_banner,
                "score_jumping": score_jumping,
            },
            {
                "expected_sleep_ms": expected_sleep_ms,
                "hand_box_stable": hand_box_stable,
            },
            {},
        )
        known_optional = (
            "expected_sleep_ms",
            "hand_box_stable",
            "extra_play_banner",
            "score_jumping",
            "score_animating",
        )
        for extra_kwargs in attempts:
            try:
                return settle.observe(
                    probe_metrics,
                    now_s=now_s,
                    screencap_ms=screencap_ms,
                    **extra_kwargs,
                )
            except TypeError as exc:
                if not extra_kwargs or not any(k in str(exc) for k in known_optional):
                    raise
        return settle.observe(probe_metrics, now_s=now_s, screencap_ms=screencap_ms)

    def _check_hand_moving_box_stable(
        self,
        engine,
        settle,
        image,
        prev_frame,
        *,
        now_s: float,
        is_live: bool,
    ) -> bool:
        """持续 hand_moving 时核验手牌静息框几何与 IN_CARDS 局部像素稳态（<2.2），任一不满足严返 False。"""
        if not is_live or prev_frame is None or engine is None or not engine.has_yolo_model():
            return False
        local_mad_fn = getattr(engine, "compute_local_card_band_mad", None)
        if not callable(local_mad_fn):
            try:
                from extensions.hif.battle_engine import perception as _battle_perception
                local_mad_fn = getattr(_battle_perception, "compute_local_card_band_mad", None)
            except Exception:  # pylint: disable=broad-except
                local_mad_fn = None
        if not callable(local_mad_fn):
            return False
        raw_dets = engine.yolo.detect(image)
        hand_dets, flight_dets = self._classify_wait_yolo_dets(image, raw_dets)
        if not hand_dets:
            return False
        try:
            import sys as _sys
            from extensions.hif.battle_engine import settle as _battle_settle
            settle_cls = type(settle)
            cur_verify = getattr(settle_cls, "verify_rest_geometry", None)
            use_pure_check = (
                settle_cls.__name__ == "AdaptiveSettleController"
                and getattr(settle_cls, "__module__", "").endswith(".settle")
                and "verify_rest_geometry" not in getattr(settle, "__dict__", {})
                and not hasattr(cur_verify, "assert_called")
            )
            if use_pure_check:
                settle_mod = _sys.modules.get(settle_cls.__module__) or _battle_settle
                check_fn = getattr(settle_mod, "check_canonical_rest_geometry", _battle_settle.check_canonical_rest_geometry)
                geom = check_fn(hand_dets, extra_detections=flight_dets)
            else:
                geom = settle.verify_rest_geometry(hand_dets, now_s=now_s, extra_detections=flight_dets)
            if not bool(getattr(geom, "ok", False)) or bool(getattr(geom, "bypassed", False)):
                return False
        except Exception:  # pylint: disable=broad-except
            return False
        try:
            local_mad = local_mad_fn(image, prev_frame, hand_dets)
        except Exception:  # pylint: disable=broad-except
            return False
        if local_mad is None or isinstance(local_mad, bool):
            return False
        mad_val = float(local_mad)
        bar_mad_max = float(getattr(getattr(settle, "config", None), "bar_mad_max", 2.2) or 2.2)
        return math.isfinite(mad_val) and mad_val < bar_mad_max

    @staticmethod
    def _estimate_hand_moving_local_probe(
        settle,
        probe_metrics,
        *,
        banner_active: bool,
        score_jumping: bool,
        score_animating: bool = False,
    ) -> tuple[bool, bool]:
        """判定当前帧是否仍处于未干净名条带的 hand_moving（无闪光/门禁 A|B），并返回活帧估计。"""
        if (
            bool(getattr(probe_metrics, "flashing", False))
            or banner_active
            or bool(getattr(probe_metrics, "extra_play_banner", False))
            or score_jumping
            or bool(getattr(probe_metrics, "score_jumping", False))
            or score_animating
            or bool(getattr(probe_metrics, "score_animating", False))
        ):
            return False, False
        cfg = getattr(settle, "config", None)
        bar_mask_min_px = int(getattr(cfg, "bar_mask_min_px", 1000) or 1000)
        bar_mad_max = float(getattr(cfg, "bar_mad_max", 2.2) or 2.2)
        bar_iou_min = float(getattr(cfg, "bar_iou_min", 0.990) or 0.990)
        mask_px = int(getattr(probe_metrics, "bar_mask_px", 0) or 0)
        low_mask = bool(getattr(probe_metrics, "low_mask", False)) or mask_px < bar_mask_min_px
        bar_mad = float(getattr(probe_metrics, "bar_mad", 999.0))
        bar_iou = float(getattr(probe_metrics, "bar_iou", 0.0))
        band_clean = low_mask or (
            math.isfinite(bar_mad)
            and math.isfinite(bar_iou)
            and bar_mad < bar_mad_max
            and bar_iou >= bar_iou_min
        )
        if band_clean:
            return False, False
        stage_mode = getattr(settle, "stage_mode", None)
        stage_live_mad = float(getattr(cfg, "stage_live_mad", 2.0) or 2.0)
        stage_mad = float(getattr(probe_metrics, "stage_mad", 0.0))
        if not math.isfinite(stage_mad):
            stage_mad = 0.0
        is_static_2d = (stage_mode == "static_2d") or (getattr(stage_mode, "value", None) == "static_2d")
        return True, (is_static_2d or stage_mad >= stage_live_mad)

    def _wait_until_playable(
        self,
        context: Context,
        confirmation_count=1,
        *,
        allow_health_exit: bool = True,
        after_card_play: bool = False,
    ):
        """等待可操作稳态：真实 720p 帧启用自适应稳态、A|B 动画门禁与规范静息几何，桩环境回退固定连稳判定。"""
        _ = allow_health_exit  # 保留参数签名兼容调用方；已废除脆弱的 HealthFlag 早退。
        bv = self._battle_vision()
        engine = self._get_battle_perception_engine()
        settle = self._get_battle_settle_controller() if engine is not None else None
        if settle is not None:
            try:
                settle.reset_settle(arm_post_play_score_gate=bool(after_card_play))
            except TypeError as exc:
                if "arm_post_play_score_gate" not in str(exc):
                    raise
                settle.reset_settle()
        prev_frame = None
        last_sleep_ms = 0.0
        hand_moving_streak = 0
        count_playable = 0
        battle_end_count = [0]
        hud_missing_count = 0
        fallback_banner_started_at: Optional[float] = None
        fallback_banner_last_seen: Optional[float] = None
        fallback_score_gate_started_at: Optional[float] = None
        last_decision_reason: Optional[str] = None
        last_geom_reason: Optional[str] = None
        deadline = self._hif_clock_now() + self.TIME_OUT
        while True:
            if context.tasker.stopping:
                return False
            if self._hif_clock_now() >= deadline:
                logger.warning("HIF战斗: 等待可出牌状态超过15秒，重新检测当前界面")
                _log_debug(
                    f"HIF战斗详情: 等待可出牌超时15秒 "
                    f"(decision_reason={last_decision_reason}, geom_reason={last_geom_reason}, "
                    f"count_playable={count_playable}, hud_missing={hud_missing_count})"
                )
                return False
            paused_before = _hif_recovery.paused
            cap_t0 = time.perf_counter()
            image = self._hif_screencap(context)
            screencap_ms = max(0.0, (time.perf_counter() - cap_t0) * 1000.0)
            if _hif_recovery.paused != paused_before:
                count_playable = 0
                battle_end_count[0] = 0
                hud_missing_count = 0
                prev_frame = None
                last_sleep_ms = 0.0
                hand_moving_streak = 0
                fallback_banner_started_at = None
                fallback_banner_last_seen = None
                fallback_score_gate_started_at = None
                if settle is not None:
                    try:
                        settle.reset_settle(arm_post_play_score_gate=False)
                    except TypeError:
                        settle.reset_settle()

            use_adaptive = (
                engine is not None
                and settle is not None
                and bv._is_bgr_image(image)
                and image.shape[:2] == (1280, 720)
                and engine.has_fast_probe_templates()
            )
            if use_adaptive:
                prev_for_local = prev_frame
                fast = engine.fast_probe(image, prev_frame)
                gates = engine.probe_action_gates(image, prev_frame) if callable(getattr(engine, "probe_action_gates", None)) else None
                prev_frame = image
                synthetic_skip = False
                if fast.skip_visible:
                    skip_hit = True
                    probe_metrics = fast
                else:
                    reco_detail = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                    skip_hit = bool(reco_detail and reco_detail.hit)
                    if skip_hit and float(getattr(fast, "skip_score", 0.0) or 0.0) < 0.30:
                        synthetic_skip = True
                        probe_metrics = fast
                    elif skip_hit:
                        probe_metrics = _dc_replace(fast, skip_visible=True)
                    else:
                        probe_metrics = fast
                if synthetic_skip:
                    count_playable += 1
                    battle_end_count[0] = 0
                    hud_missing_count = 0
                    hand_moving_streak = 0
                    if count_playable >= confirmation_count:
                        return True
                    if context.tasker.stopping or not self._wait_running(context, self.SKIP_OK_SLEEP):
                        return False
                    last_sleep_ms = self.SKIP_OK_SLEEP * 1000.0
                    continue

                now_s = self._hif_clock_now()
                banner_active = bool(getattr(gates, "extra_play_banner", False)) if gates is not None else False
                score_jumping = bool(getattr(gates, "score_jumping", False)) if gates is not None else False
                score_animating = bool(getattr(gates, "score_animating", False)) if gates is not None else False
                expected_sleep_ms = last_sleep_ms
                last_sleep_ms = 0.0
                hand_box_stable = False
                if hand_moving_streak >= 1 and skip_hit and prev_for_local is not None:
                    need_local_probe, is_live_est = self._estimate_hand_moving_local_probe(
                        settle,
                        probe_metrics,
                        banner_active=banner_active,
                        score_jumping=score_jumping,
                        score_animating=score_animating,
                    )
                    if need_local_probe:
                        hand_box_stable = self._check_hand_moving_box_stable(
                            engine,
                            settle,
                            image,
                            prev_for_local,
                            now_s=now_s,
                            is_live=is_live_est,
                        )
                decision = self._observe_settle_compat(
                    settle,
                    probe_metrics,
                    now_s=now_s,
                    screencap_ms=screencap_ms,
                    extra_play_banner=banner_active,
                    score_jumping=score_jumping,
                    score_animating=score_animating,
                    expected_sleep_ms=expected_sleep_ms,
                    hand_box_stable=hand_box_stable,
                )
                last_decision_reason = getattr(decision, "reason", None)
                if skip_hit:
                    battle_end_count[0] = 0
                    hud_missing_count = 0
                    if decision.settled:
                        geom_ok = True
                        if confirmation_count > 1 and engine.has_yolo_model():
                            raw_dets = engine.yolo.detect(image)
                            hand_dets, flight_dets = self._classify_wait_yolo_dets(image, raw_dets)
                            geom = settle.verify_rest_geometry(hand_dets, now_s=now_s, extra_detections=flight_dets)
                            geom_ok = bool(geom.ok)
                            last_geom_reason = getattr(geom, "reason", None)
                        if geom_ok:
                            return True
                        hand_moving_streak = 0
                    elif getattr(decision, "reason", None) == "hand_moving":
                        hand_moving_streak += 1
                    else:
                        hand_moving_streak = 0
                    poll_s = max(0.05, min(0.09, settle.min_settle_ms / 3000.0))
                    if context.tasker.stopping or not self._wait_running(context, poll_s):
                        return False
                    last_sleep_ms = poll_s * 1000.0
                    continue
                hand_moving_streak = 0
                count_playable = 0
            else:
                hand_moving_streak = 0
                reco_detail = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                skip_hit = bool(reco_detail and reco_detail.hit)
                if skip_hit:
                    gate_blocked = False
                    if bv._is_bgr_image(image) and image.shape[:2] == (1280, 720):
                        now_s = self._hif_clock_now()
                        if bv.detect_extra_play_banner(image):
                            if fallback_banner_started_at is None:
                                fallback_banner_started_at = now_s
                            fallback_banner_last_seen = now_s
                            if (now_s - fallback_banner_started_at) < 2.5:
                                gate_blocked = True
                        elif fallback_banner_last_seen is not None and fallback_banner_started_at is not None:
                            if (now_s - fallback_banner_last_seen) < 0.5 and (now_s - fallback_banner_started_at) < 2.5:
                                gate_blocked = True
                            else:
                                fallback_banner_last_seen = None
                                fallback_banner_started_at = None
                        if after_card_play and not gate_blocked:
                            if fallback_score_gate_started_at is None:
                                fallback_score_gate_started_at = now_s
                            if (now_s - fallback_score_gate_started_at) < 2.5 and bv.is_top_score_jumping(image, prev_frame):
                                gate_blocked = True
                        prev_frame = image
                    battle_end_count[0] = 0
                    hud_missing_count = 0
                    if gate_blocked:
                        count_playable = 0
                        if context.tasker.stopping or not self._wait_running(context, 0.12):
                            return False
                        last_sleep_ms = 120.0
                        continue
                    count_playable += 1
                    if count_playable >= confirmation_count:
                        return True
                    if context.tasker.stopping:
                        return False
                    if not self._wait_running(context, self.SKIP_OK_SLEEP):
                        return False
                    last_sleep_ms = self.SKIP_OK_SLEEP * 1000.0
                    continue
                if bv._is_bgr_image(image) and image.shape[:2] == (1280, 720):
                    prev_frame = image
                count_playable = 0

            if self._is_battle_end(context, image, consecutive=battle_end_count):
                return False

            if context.tasker.stopping:
                return False

            moved_cards = bool(self._handle_move_cards(context, image))
            if moved_cards:
                count_playable = 0
                battle_end_count[0] = 0
                hud_missing_count = 0
                prev_frame = None
                hand_moving_streak = 0
                fallback_banner_started_at = None
                fallback_banner_last_seen = None
                fallback_score_gate_started_at = None
                if settle is not None:
                    try:
                        settle.reset_settle(arm_post_play_score_gate=False)
                    except TypeError:
                        settle.reset_settle()
            elif (
                battle_end_count[0] == 0
                and not context.tasker.stopping
                and self._last_turn_count == 1
                and self._extra_turn_read_confirmed
                and self._pending_extra_turns == 0
                and not self._extra_rollover_reserve
            ):
                title = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "expected": "残りターン",
                            "roi": [0, 0, 150, 45],
                        }
                    },
                )
                if title and title.hit:
                    hud_missing_count = 0
                else:
                    hud_missing_count += 1
                    if hud_missing_count >= 3:
                        _log_debug("HIF等待可出牌: 最后一回合战斗界面已切离，提前交回主循环处理结算/过场")
                        return False
            else:
                hud_missing_count = 0

            fail_sleep_s = 0.2 if battle_end_count[0] else self.SKIP_FAIL_SLEEP
            if not self._wait_running(context, fail_sleep_s):
                return False
            last_sleep_ms = 0.0 if moved_cards else fail_sleep_s * 1000.0
