"""HIF 本战用饮 mixin。"""
import os
import json
import time

# cv2 可选，缺失时饮料视觉预筛降级为详情 OCR。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from typing import Optional

from utils import logger
from maa.context import Context

from extensions.hif import hud_vision
from extensions.hif.recovery import state as _hif_recovery

from . import common
from .common import HifDrinkFlowError

_BUILTIN_TIME = time.time
_BUILTIN_MONOTONIC = time.monotonic


class BattleDrinkMixin:
    """HIF 本战用饮：面板时机、出牌编排的前置/后置/等待用饮与饮料详情弹窗。"""

    # 开始饮料扫描前等技能特效/回合切换收尾再操作饮料栏。
    DRINK_ACTION_PRE_DELAY = 3.0
    DRINK_SCREENCAP_MAX_RETRY_SECONDS = 300.0
    HATSUBOSHI_YU_NAME = "初星湯"
    BATTLE_DRINK_DETAIL_ROI = [20, 560, 680, 430]
    BATTLE_DRINK_NAME_DY = (50, 110)
    BROWN_USE_POS = (502, 1169)              # 详情弹窗「✓使う」兼容坐标
    BROWN_CANCEL_POS = (206, 1188)           # 详情弹窗「✕キャンセル」兼容坐标
    # 以详情底部「使う/キャンセル」作为展开门槛，避免固定延时下误点未展开的弹窗。
    DRINK_DETAIL_BUTTON_ROI = [80, 1120, 550, 140]
    DRINK_DETAIL_BUTTON_EXPECTED = "使う|キャンセル|キヤンセル"
    # 720p 详情底部左白钮「✕キャンセル」预筛区 (x0, y0, x1, y1)；开窗 0.65-0.78 vs 常态 P95 0.255。
    DRINK_DETAIL_CANCEL_BUTTON_BOX = (115, 1145, 315, 1215)
    DRINK_DETAIL_WHITE_MIN_CHANNEL = 225
    DRINK_DETAIL_WHITE_MIN_RATIO = 0.40
    DRINK_DETAIL_OPEN_TIMEOUT = 4.0
    DRINK_DETAIL_CLOSE_TIMEOUT = 4.0
    DRINK_DETAIL_POLL_INTERVAL = 0.2
    DRINK_DETAIL_STABLE_COUNT = 2
    DRINK_DETAIL_SETTLE_DELAY = 0.5
    # 详情延迟展开时单瓶重试一次，整轮未打开则重扫饮料栏一次。
    DRINK_DETAIL_OPEN_ATTEMPTS = 2
    DRINK_DETAIL_RESCAN_ATTEMPTS = 1
    DRINK_DETAIL_ACTION_ATTEMPTS = 2
    DRINK_USE_BUTTON_MAX_SHIFT = 3
    DRINK_USE_BUTTON_MAX_CHECKS = 8
    DRINK_USE_BUTTON_POLL_INTERVAL = 0.15
    DRINK_LIST_STABLE_TIMEOUT = 4.0
    DRINK_LIST_STABLE_POLL_INTERVAL = 0.2
    DRINK_LIST_INITIAL_STABLE_COUNT = 3
    DRINK_LIST_POSITION_QUANTUM = 8
    BROWN_DRINK_THRESHOLD = 0.8
    # 饮料栏固定四槽（左缘）：浅色圆环单帧分值易跳动，按物理槽汇总多帧并以空杯模板作反证。
    DRINK_SLOT_XS = (27, 111, 197, 282)
    DRINK_SLOT_BOX_Y = 1165
    DRINK_SLOT_SIZE = 70
    DRINK_SLOT_TOLERANCE = 8
    DRINK_EMPTY_CUP_DX = 19                 # 空杯模板 drink_empty_slot.png 相对槽框左缘偏移
    DRINK_SLOT_WEAK_SCORE = 0.6             # 圆环分低于此值视为空槽；0.6~0.8 且无空杯为不确定
    DRINK_SLOT_WEAK_BODY_MIN_SCORE = 0.80   # weak 槽瓶身直查升格为 drink 的最低相似度
    DRINK_SLOT_WEAK_BODY_MIN_MARGIN = 0.05  # weak 槽瓶身直查升格为 drink 的最低分差
    DRINK_RING_RARITY_TEMPLATES = (
        ("R", "produce/drink_1.png"),
        ("SR", "produce/drink_2.png"),
        ("SSR", "produce/drink_3.png"),
    )
    DRINK_RING_BAR_ROI = [10, 1150, 350, 100]
    DRINK_SLOT_MIN_FRAMES = 3
    DRINK_SLOT_MAX_FRAMES = 10
    AOJIRU_NAME = "初星スペシャル青汁"

    def _drink_vision_module(self):
        """懒加载 drink_vision（支持单测注入或独立工作副本未合并时平滑降级）。"""
        override = self.__dict__.get("_drink_vision")
        if override is not None:
            return override
        try:
            from extensions.hif import drink_vision
            return drink_vision
        except ImportError:
            return None

    def _drink_vision_usable(self) -> bool:
        return (
            cv2 is not None
            and callable(getattr(cv2, "resize", None))
            and self._drink_vision_module() is not None
        )

    @staticmethod
    def _drink_icon_root() -> Optional[str]:
        resource_root = getattr(common, "hif_resource_root", None)
        candidates = []
        if callable(resource_root):
            candidates.append(os.path.join(str(resource_root()), "image", "hif", "hif_drink_icons"))
        candidates.extend([
            os.path.join(common.BASE_DIR, "resource", "base", "image", "hif", "hif_drink_icons"),
            os.path.join(common.EXT_DIR, "resource", "base", "image", "hif", "hif_drink_icons"),
            os.path.join(common.BASE_DIR, "assets", "resource", "base", "image", "hif", "hif_drink_icons"),
        ])
        for path in candidates:
            if os.path.isdir(path):
                return path
        return None

    def _get_drink_vision_templates(self):
        cache = self.__dict__.get("_drink_vision_templates")
        if cache is not None:
            return cache
        dv = self._drink_vision_module()
        if dv is None or not callable(getattr(dv, "load_drink_templates", None)):
            return None
        try:
            templates = dv.load_drink_templates()
            if not templates:
                root = self._drink_icon_root()
                if root is not None:
                    templates = dv.load_drink_templates(root)
            if templates:
                self._drink_vision_templates = templates
            return templates or None
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF本战饮料: 饮料图标模板加载失败，降级详情OCR: {exc!r}")
            return None

    def _read_juice_label(self, context: Context, crop) -> Optional[str]:
        """深色青汁罐身与图库图不同：统一复用 drink_vision.read_juice_label_crop 核对「青汁」OCR 与目录动作。"""
        if context is None or not callable(getattr(context, "run_recognition", None)) or cv2 is None:
            return None
        bv = self._battle_vision()
        if not bv._is_bgr_image(crop):
            return None
        dv = self._drink_vision_module()
        reader = getattr(dv, "read_juice_label_crop", None)
        if not callable(reader):
            from extensions.hif import drink_vision as _real_dv
            reader = _real_dv.read_juice_label_crop

        def ocr_fn(tile, roi):
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                tile,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR", "roi": roi, "expected": "青汁",
                }},
            )
            return reco.filtered_results if reco and reco.hit and reco.filtered_results else []

        try:
            name = reader(crop, ocr_fn)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF本战饮料: 青汁罐身OCR异常 {exc!r}")
            return None
        if not name:
            return None
        if self._drink_catalog_by_key:
            candidates = sorted({item for item in self._drink_catalog_by_key.values() if "青汁" in item})
            if candidates != [name]:
                return None
        return name

    def _detect_battle_ring_rarities(self, context: Context, image) -> dict[int, Optional[str]]:
        """按 drink_1/2/3 圆环分模板得分计算战斗 4 槽稀有度分桶（R / SR / SSR / None）。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return {}
        bv = self._battle_vision()
        if not bv._is_bgr_image(image):
            return {}
        dv = self._drink_vision_module()
        detector = getattr(dv, "detect_battle_ring_rarity", None)
        if not callable(detector):
            from extensions.hif import drink_vision as _real_dv
            detector = _real_dv.detect_battle_ring_rarity

        scores_by_slot: dict[int, dict[str, float]] = {x: {} for x in self.DRINK_SLOT_XS}
        for rarity, template in self.DRINK_RING_RARITY_TEMPLATES:
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityMatch",
                    image,
                    pipeline_override={"ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "template": template,
                        "roi": list(self.DRINK_RING_BAR_ROI),
                        "threshold": 0.5,
                        "green_mask": True,
                    }},
                )
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"HIF本战饮料: 圆环稀有度模板({rarity})未就绪 {exc!r}")
                return {}
            hits = list(getattr(reco, "all_results", None) or getattr(reco, "filtered_results", None) or [])
            if not hits and getattr(reco, "hit", False) and getattr(reco, "best_result", None) is not None:
                hits = [reco.best_result]
            for slot_x in self.DRINK_SLOT_XS:
                best = max(
                    (
                        float(getattr(res, "score", 0.0) or 0.0)
                        for res in hits
                        if getattr(res, "box", None) and abs(res.box[0] - slot_x) <= self.DRINK_SLOT_TOLERANCE
                    ),
                    default=0.0,
                )
                if best > 0.0:
                    scores_by_slot[slot_x][rarity] = best

        return {
            slot_x: detector(ring_scores) if ring_scores else None
            for slot_x, ring_scores in scores_by_slot.items()
        }

    def _confirm_weak_drink_slot(self, context: Context, image, slot_x: int) -> bool:
        """浅色圆环处于 weak 区间且无空杯时，用槽内瓶身直查补强，须同时满足高分与分差才升格为 drink。"""
        if not self._drink_vision_usable():
            return False
        crop = self._battle_vision().battle_slot_crop(image, slot_x, self.DRINK_SLOT_BOX_Y, self.DRINK_SLOT_SIZE, inset=3)
        if crop is None:
            return False
        dv = self._drink_vision_module()
        if dv is None or not callable(getattr(dv, "classify_battle_slot_drink", None)):
            return False
        try:
            result = dv.classify_battle_slot_drink(
                crop, target_names=set(), templates=self._get_drink_vision_templates(),
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF本战饮料: weak槽瓶身直查异常 {exc!r}")
            return False
        if not isinstance(result, dict):
            return False
        score = float(result.get("score") or 0.0)
        margin = float(result.get("margin") or 0.0)
        if (
            result.get("matched_name")
            and score >= self.DRINK_SLOT_WEAK_BODY_MIN_SCORE
            and margin >= self.DRINK_SLOT_WEAK_BODY_MIN_MARGIN
        ):
            return True
        if result.get("is_aojiru_candidate") and self._read_juice_label(context, crop):
            return True
        return False

    def _prescreen_battle_drink_slot(
        self,
        context: Context,
        image,
        box: list,
        wanted: set[str],
        *,
        rarity_hint: Optional[str] = None,
        rarity_checked: bool = False,
    ) -> Optional[dict]:
        """零点击视觉预筛单槽饮料：仅在非目标高置信且全部目标均低分差时允许跳过详情。"""
        if not self._drink_vision_usable() or image is None:
            return None
        crop = self._battle_vision().battle_slot_crop(image, box[0], box[1], box[2], inset=3)
        if crop is None:
            return None
        dv = self._drink_vision_module()
        if dv is None or not callable(getattr(dv, "classify_battle_slot_drink", None)):
            return None
        resolved_rarity = rarity_hint
        if resolved_rarity is None and not rarity_checked:
            resolved_rarity = self._detect_battle_ring_rarities(context, image).get(box[0])
        try:
            result = dv.classify_battle_slot_drink(
                crop,
                target_names=set(wanted),
                templates=self._get_drink_vision_templates(),
                rarity_hint=resolved_rarity,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF本战饮料: 槽位视觉预筛异常，回退详情OCR: {exc!r}")
            return None
        if not isinstance(result, dict):
            return None
        verdict = dict(result)
        if verdict.get("is_aojiru_candidate") and not verdict.get("can_skip"):
            juice = self._read_juice_label(context, crop)
            if juice:
                verdict["matched_name"] = juice
                verdict["reason"] = "aojiru_label_ocr"
                verdict["can_skip"] = juice not in wanted
        if verdict.get("matched_name") in wanted:
            verdict["can_skip"] = False
        return verdict

    def _drink_now(self) -> float:
        """统一计时时钟：默认走 _hif_recovery.now() 排除断网耗时，兼容仅打桩 time.time 的旧单测。"""
        recovery = getattr(self, "_hif_recovery", _hif_recovery)
        if time.time is not _BUILTIN_TIME and time.monotonic is _BUILTIN_MONOTONIC:
            return time.time() - getattr(recovery, "paused", 0.0)
        return recovery.now()

    def _drink_screencap(self, context: Context):
        """战斗饮料流程统一观测截图：自动处理通信错误重试并兼容旧单测单参桩。"""
        try:
            return common._hif_nonbattle_screencap(
                context, max_retry_seconds=self.DRINK_SCREENCAP_MAX_RETRY_SECONDS,
            )
        except TypeError as exc:
            if "max_retry_seconds" not in str(exc):
                raise
            return common._hif_nonbattle_screencap(context)

    def _current_turn_epoch(self) -> int:
        turn_epoch = int(getattr(self, "_turn_epoch", 0) or 0)
        rollover_epoch = int(getattr(self, "_rollover_epoch", 0) or 0)
        return max(turn_epoch, rollover_epoch)

    def _export_battle_drink_session(self) -> dict:
        """导出本场战斗饮料计数与防重状态，供任务级会话缓存跨宽限/跨日重入保持。"""
        return {
            "drink_used_counts": dict(getattr(self, "_drink_used_counts", None) or {}),
            "drink_attempted_triggers": set(getattr(self, "_drink_attempted_triggers", None) or ()),
            "drink_hud_attempted": set(getattr(self, "_drink_hud_attempted", None) or ()),
            "drink_absent_names": set(getattr(self, "_drink_absent_names", None) or ()),
        }

    def _restore_battle_drink_session(self, session: Optional[dict]) -> None:
        """从任务级战斗会话恢复饮料计数与防重状态；缺失或非法字段忽略。"""
        if not isinstance(session, dict):
            return
        raw_counts = session.get("drink_used_counts")
        if raw_counts is None:
            raw_counts = session.get("_drink_used_counts")
        if isinstance(raw_counts, dict):
            self._drink_used_counts = {
                str(name): int(count)
                for name, count in raw_counts.items()
                if isinstance(name, str) and name
                and isinstance(count, int) and not isinstance(count, bool) and count > 0
            }
        raw_triggers = session.get("drink_attempted_triggers")
        if raw_triggers is None:
            raw_triggers = session.get("_drink_attempted_triggers")
        if isinstance(raw_triggers, (set, list, tuple)):
            self._drink_attempted_triggers = {
                tuple(item) if isinstance(item, list) else item
                for item in raw_triggers
                if isinstance(item, (tuple, list)) and len(item) in (2, 3)
            }
        raw_hud = session.get("drink_hud_attempted")
        if raw_hud is None:
            raw_hud = session.get("_drink_hud_attempted")
        if isinstance(raw_hud, (set, list, tuple)):
            self._drink_hud_attempted = {
                tuple(item) if isinstance(item, list) else item
                for item in raw_hud
                if isinstance(item, (tuple, list)) and len(item) in (2, 3)
            }
        raw_absent = session.get("drink_absent_names")
        if raw_absent is None:
            raw_absent = session.get("_drink_absent_names")
        if isinstance(raw_absent, (set, list, tuple)):
            self._drink_absent_names = {
                item for item in raw_absent if isinstance(item, str) and item
            }

    def _record_pending_drink_used(self, name: Optional[str]) -> bool:
        """宽限认定待确认用饮已离页生效时补记消耗计数与待提交去重键，防止重入双喝或破限次。"""
        if not isinstance(name, str):
            return False
        drink_name = name.strip()
        if drink_name.startswith("用饮:"):
            drink_name = drink_name[len("用饮:"):].strip()
        if not drink_name:
            return False
        counts = self.__dict__.setdefault("_drink_used_counts", {})
        counts[drink_name] = counts.get(drink_name, 0) + 1
        pending_dedup = self.__dict__.pop("_pending_drink_dedup", None)
        if isinstance(pending_dedup, tuple) and len(pending_dedup) == 2:
            kind, key = pending_dedup
            if kind == "timing" and isinstance(key, tuple) and len(key) in (2, 3):
                self.__dict__.setdefault("_drink_attempted_triggers", set()).add(key)
            elif kind == "hud" and isinstance(key, tuple) and len(key) in (2, 3):
                self.__dict__.setdefault("_drink_hud_attempted", set()).add(key)
        return True

    def _rule_enabled_for_current_battle(self, first_enabled: bool, second_enabled: bool) -> bool:
        """按当前场次校验规则开关；场次未知时双边保守（须一二战均启用）。"""
        if self.hif_battle_number == 1:
            return bool(first_enabled)
        if self.hif_battle_number == 2:
            return bool(second_enabled)
        return bool(first_enabled) and bool(second_enabled)

    def _final_turn_extra_confirmed_clear(self) -> bool:
        """剩余 1 回合非开场定时用饮：确认无待兑现额外回合才放行，未确认时延迟不写去重集。"""
        if getattr(self, "_extra_rollover_reserve", None):
            return False
        if getattr(self, "_extra_rollover_seen", None):
            return False
        pending = getattr(self, "_pending_extra_turns", None)
        if pending is not None and pending > 0:
            return False
        if getattr(self, "_extra_turn_read_confirmed", False):
            return pending == 0
        # 实机经 _read_turn_count 后 _last_turn_count 非 None；未跑回合读取的旧单测保持放行。
        extra_state_active = (
            getattr(self, "_extra_turn_state_active", False)
            or getattr(self, "_extra_turn_ever_checked", False)
            or self._last_turn_count is not None
            or pending is not None
            or self._current_turn_epoch() > 0
        )
        return not extra_state_active

    def _drink_prescreen_image(self, context: Context):
        """优先复用 _battle_drink_boxes 刚截的 BGR 图；非 ndarray 时按需补截一帧。"""
        bv = self._battle_vision()
        last = self.__dict__.get("_last_drink_bar_image")
        if bv._is_bgr_image(last):
            return last
        if not self._drink_vision_usable():
            return None
        controller = getattr(getattr(context, "tasker", None), "controller", None)
        if controller is None or not callable(getattr(controller, "post_screencap", None)):
            return None
        try:
            image = self._drink_screencap(context)
            return image if bv._is_bgr_image(image) else None
        except HifDrinkFlowError:
            raise
        except Exception:  # pylint: disable=broad-except
            return None

    def _sequence_play_plan(self, decision: dict) -> Optional[dict]:
        """这次出牌对应的编排用饮：衔接打出的后续卡用该候选位置的饮料，其余用这张卡自己的编排。"""
        key = decision.get('key')
        sequences = getattr(self, '_sequences', None) or {}
        if not key:
            return None
        if decision.get('followup_role') == 'target':
            source = decision.get('followup_source')
            rule = sequences.get(source)
            if rule is None:
                return None
            slot = rule['drinks']['targets'].get(key, {})
            return {'before': slot.get('before', []), 'after': slot.get('after', []),
                    'move_targets': None, 'label': f'HIF出牌编排「{source}」→「{key}」'}
        rule = sequences.get(key)
        if rule is None:
            return None
        if hasattr(self, "_sequence_hud_allowed") and not self._sequence_hud_allowed(key):
            return None
        return {'before': rule['drinks']['before'], 'after': rule['drinks']['after'],
                'move_targets': rule['targets'] or None, 'label': f'HIF出牌编排「{key}」'}

    def _consume_sequence_drinks(self, context, names: list, label: str, move_targets=None) -> bool:
        """按编排顺序各用一瓶；饮料栏没有、已达上限或该场关闭的饮料直接跳过，不补喝。"""
        used = False
        any_incomplete = False
        for name in names:
            if context is not None and context.tasker.stopping:
                any_incomplete = True
                break
            # 用饮后出现选卡页时，按这条编排的后续候选选卡。
            self._followup_move_targets = list(move_targets) if move_targets else None
            self._last_drink_consume_completed = None
            try:
                if self._consume_battle_drinks(context, [name], f'{label}「{name}」', max_uses=1, remember_absent=True):
                    used = True
                elif self._last_drink_consume_completed is False:
                    any_incomplete = True
            finally:
                self._followup_move_targets = None
        self._last_drink_consume_completed = used or not any_incomplete
        return used

    def _prepare_sequence_before(self, context, decision) -> bool:
        """出牌前用饮；用过饮料就锁定这张卡，重新识别后再打出，同一次出牌不重复用饮。"""
        if self._paired_card is not None:
            return False
        plan = self._sequence_play_plan(decision)
        if not plan or not plan['before'] or decision['key'] in self._sequence_before_failed:
            return False
        pre_hand_boxes = tuple(list(box) for box in (getattr(self, "_hif_hand_boxes", None) or ()))
        if not self._consume_sequence_drinks(context, plan['before'], f"{plan['label']}前置", plan['move_targets']):
            return False
        paired = dict(decision)
        if pre_hand_boxes:
            paired["hand_count"] = len(pre_hand_boxes)
            paired["hand_boxes"] = pre_hand_boxes
        self._paired_card = paired
        self._paired_unusable_count = 0
        self._paired_deadline = self._drink_now() + self.TIME_OUT
        logger.info(f"{plan['label']}: 前置饮料已用，锁定「{decision['key']}」，重新定位后出牌")
        return True

    def _schedule_sequence_after(self, decision: dict) -> None:
        """确认打出后登记后置饮料；只在回到同一回合的可操作页时使用。"""
        plan = self._sequence_play_plan(decision)
        if not plan or not plan['after']:
            return
        if self._last_turn_count is None:
            logger.info(f"{plan['label']}: 出牌时未读到剩余回合，无法确认同一回合，跳过后置饮料")
            return
        self._sequence_after = {
            **plan,
            'turn': self._last_turn_count,
            'epoch': self._current_turn_epoch(),
            'deadline': self._drink_now() + self.TIME_OUT,
        }

    def _process_sequence_after(self, context, turn) -> Optional[bool]:
        """回到可操作页时处理后置饮料：同回合才喝，返回 None 等待读回合、True 表示已用饮。"""
        pending = self._sequence_after
        if pending is None:
            return False
        if turn is None and self._drink_now() < pending['deadline']:
            return None
        self._sequence_after = None
        same_turn = (
            turn == pending['turn']
            and self._current_turn_epoch() == pending.get('epoch', 0)
            and not self._extra_turn_transition
        )
        if not same_turn:
            logger.info(f"{pending['label']}: 打出后回合已结束，跳过后置饮料，不补喝")
            return False
        return self._consume_sequence_drinks(context, pending['after'], f"{pending['label']}后置", pending['move_targets'])

    def _sequence_waiting_drinks(self, context) -> bool:
        """组合满等待且后续候选都不在手牌时，每次衔接只用一轮等待用饮。"""
        state = self._followups
        if state is None or not state.active or not state.full_wait or state.waiting_attempted:
            return False
        rule = (getattr(self, '_sequences', None) or {}).get(state.active)
        names = rule['drinks']['waiting'] if rule else []
        if not names:
            state.waiting_attempted = True
            return False
        self._last_drink_consume_completed = None
        used = self._consume_sequence_drinks(context, names, f'HIF出牌编排「{state.active}」等待', rule['targets'])
        if used or self._last_drink_consume_completed is not False:
            state.waiting_attempted = True
        if used:
            self._reset_hif_recognition()
        return used

    def _recover_paired_drink(self, context) -> None:
        """前置饮料已确认用过；只放弃未完成的这次出牌。"""
        # 结算次へ需跨帧连续命中才判定结束；计数必须在各帧间共用，每帧新建计数永远达不到要求。
        battle_end_count = [0]

        def safe(image):
            if self._is_drink_detail_open(context, image):
                return False
            if self._is_battle_end(context, image, consecutive=battle_end_count):
                return True
            skip = context.run_recognition('ProduceHIF__ProduceRecognitionSkipRound', image)
            if not (skip and skip.hit):
                return False
            if self._last_turn_count is not None:
                return True
            # 未缓存回合时仅做无状态 HUD 读表校验，绝不在回调内调 _read_turn_count 驱动额外回合状态机。
            try:
                hud = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "expected": "残りターン", "roi": [0, 0, 150, 45],
                    }},
                )
                return bool(hud and hud.hit)
            except TypeError:
                return True
        if context is None or not common._hif_observe_result(context, safe):
            self._abort_drink_flow(context, 'HIF出牌编排: 未确认安全战斗/结算页，保留现场停止')
        key = (self._paired_card or {}).get('key')
        logger.warning(f'HIF安全降级: 前置饮料已用但「{key}」未能打出，解除锁定；本场这张卡不再用前置饮料，不补喝')
        self._paired_card = self._paired_deadline = None
        self._paired_unusable_count = 0
        if key:
            self._sequence_before_failed.add(key)

    def _release_unusable_paired_card(self, results: list, image=None) -> None:
        if self._paired_card is None:
            self._paired_unusable_count = 0
            return
        hand_results = [
            result for result in results
            if result.label in ('cards', 'suggestions', 'useless') and result.score >= 0.5
            and self._in_range(result.box) and result.box[2] >= 90
            and 180 <= result.box[3] <= 330 and result.box[1] + result.box[3] <= 1170
        ]
        rescued_ids = set()
        if image is not None and hasattr(self, "_hif_partition_useless"):
            _, _, rescued_ids = self._hif_partition_useless(results, image)
        # 抽牌/换手前置饮料使原手牌移位或新增可出牌时，绝不凭用饮前旧框误解锁并诱发二次用饮。
        pre_boxes = self._paired_card.get("hand_boxes")
        if pre_boxes:
            unique_slots = []
            for res in sorted(hand_results, key=lambda r: r.box[2] * r.box[3], reverse=True):
                if not any(self._hif_duplicate_box(res.box, other.box) for other in unique_slots):
                    unique_slots.append(res)
            tol = getattr(self, "CARD_HAND_X_TOLERANCE", 30)
            used_indices = set()
            for old in pre_boxes:
                old_cx = old[0] + old[2] // 2
                candidates = [
                    (abs((cur.box[0] + cur.box[2] // 2) - old_cx), idx)
                    for idx, cur in enumerate(unique_slots)
                    if idx not in used_indices and abs((cur.box[0] + cur.box[2] // 2) - old_cx) <= tol
                ]
                if not candidates:
                    self._paired_unusable_count = 0
                    return
                used_indices.add(min(candidates)[1])
            playable_slots = sum(
                1 for res in unique_slots
                if res.label in ('cards', 'suggestions') or id(res) in rescued_ids
            )
            if playable_slots > max(0, len(pre_boxes) - 1):
                self._paired_unusable_count = 0
                return
        box = self._paired_card['box']
        matches = [result for result in hand_results if self._hif_duplicate_box(result.box, box)]
        unusable = bool(matches) and all(
            result.label == 'useless' and id(result) not in rescued_ids for result in matches
        )
        self._paired_unusable_count = self._paired_unusable_count + 1 if unusable else 0
        if self._paired_unusable_count >= 2:
            key = self._paired_card.get('key')
            logger.info(f"HIF出牌编排: 连续两帧确认{key}游戏内不可用，解除锁定并重新决策")
            self._paired_card = None
            self._paired_deadline = None
            self._paired_unusable_count = 0
            if key:
                self._sequence_before_failed.add(key)

    @staticmethod
    def _describe_drink_timing(mode: str, turn=None) -> str:
        """日志用的饮料时机文字。"""
        return {
            "first_turn": "开场第1回合",
            "never": "不使用",
            "combo_only": "只在出牌编排中使用",
            "hud_condition": "HUD条件用饮",
        }.get(mode, f"剩余{turn}回合" if mode == "remaining_turn" else str(mode))

    @staticmethod
    def _valid_battle_drink_timing(
        value, allow_never: bool = False, allow_combo_only: bool = False, allow_hud_condition: bool = False,
    ) -> bool:
        if not isinstance(value, dict):
            return False
        mode = value.get("mode")
        if allow_never and mode == "never":
            return set(value) == {"mode"}
        if allow_combo_only and mode == "combo_only":
            return set(value) == {"mode"}
        if allow_hud_condition and mode == "hud_condition":
            if set(value) - {"mode", "id", "conditions", "retrieve_cards", "trigger", "turn"}:
                return False
            conds = value.get("conditions")
            if not isinstance(conds, list) or not conds or hud_vision.validate_hud_conditions(conds):
                return False
            if "id" in value and (not isinstance(value["id"], str) or not value["id"].strip()):
                return False
            if "retrieve_cards" in value and (
                not isinstance(value["retrieve_cards"], list)
                or any(not isinstance(item, str) or not item.strip() for item in value["retrieve_cards"])
            ):
                return False
            trigger = value.get("trigger", "hud_condition")
            if trigger not in ("hud_condition", "any_turn", "first_turn", "remaining_turn"):
                return False
            if trigger == "remaining_turn":
                turn = value.get("turn")
                return isinstance(turn, int) and not isinstance(turn, bool) and 1 <= turn <= 99
            return "turn" not in value
        if mode == "first_turn":
            return set(value) == {"mode"}
        turn = value.get("turn")
        return (
            mode == "remaining_turn" and set(value) == {"mode", "turn"}
            and isinstance(turn, int) and not isinstance(turn, bool) and 1 <= turn <= 99
        )

    def _register_hud_drink_rule(
        self,
        rule: dict,
        *,
        drink_id_to_name: Optional[dict[int, str]] = None,
        card_id_to_key: Optional[dict[int, str]] = None,
        fallback_index: int = 0,
    ) -> bool:
        """校验并登记单条依赖 HUD 的条件用饮规则；规则无效时保守跳过。"""
        if not isinstance(rule, dict):
            return False
        name = rule.get("drink_name") or rule.get("name")
        if not isinstance(name, str) or not name.strip():
            did = rule.get("drink_id")
            if isinstance(did, int) and not isinstance(did, bool) and drink_id_to_name:
                name = drink_id_to_name.get(did)
        if not isinstance(name, str) or not name.strip():
            return False
        conds = rule.get("conditions")
        if not isinstance(conds, list) or not conds:
            return False
        errors = hud_vision.validate_hud_conditions(conds)
        if errors:
            logger.warning(f"HIF本战HUD条件用饮: 规则「{rule.get('id', name)}」条件无效，已忽略: {'; '.join(errors)}")
            return False
        trigger = rule.get("trigger", "hud_condition")
        if trigger not in ("hud_condition", "any_turn", "first_turn", "remaining_turn"):
            logger.warning(f"HIF本战HUD条件用饮: 规则「{rule.get('id', name)}」trigger无效={trigger!r}，已忽略")
            return False
        turn = rule.get("turn")
        if trigger == "remaining_turn":
            has_turn_cond = any(isinstance(c, dict) and c.get("metric") == "remaining_turns" for c in conds)
            if turn is None:
                if not has_turn_cond:
                    logger.warning(f"HIF本战HUD条件用饮: 规则「{rule.get('id', name)}」缺少 turn 或 remaining_turns 条件，已忽略")
                    return False
            elif not isinstance(turn, int) or isinstance(turn, bool) or not 1 <= turn <= 99:
                logger.warning(f"HIF本战HUD条件用饮: 规则「{rule.get('id', name)}」turn无效={turn!r}，已忽略")
                return False
        first_enabled = rule.get("first_battle_enabled", True)
        second_enabled = rule.get("second_battle_enabled", True)
        if not isinstance(first_enabled, bool) or not isinstance(second_enabled, bool):
            logger.warning(f"HIF本战HUD条件用饮: 规则「{rule.get('id', name)}」一二战开关无效，已忽略")
            return False
        if not first_enabled and not second_enabled:
            return False
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            rule_id = f"hud_drink_{fallback_index}_{name}"
        retrieve_names: list[str] = []
        raw_names = rule.get("retrieve_card_names") or rule.get("retrieve_cards") or []
        if isinstance(raw_names, list):
            retrieve_names.extend(item for item in raw_names if isinstance(item, str) and item.strip())
        raw_ids = rule.get("retrieve_card_ids") or []
        id_map = card_id_to_key if card_id_to_key is not None else (getattr(self, "_card_id_to_key", None) or {})
        if isinstance(raw_ids, list) and id_map:
            for cid in raw_ids:
                if isinstance(cid, int) and not isinstance(cid, bool) and cid in id_map:
                    key = id_map[cid]
                    if key not in retrieve_names:
                        retrieve_names.append(key)
        limit = rule.get("first_battle_max_uses", -1)
        if not self._valid_drink_use_limit(limit):
            limit = -1
        rules = self.__dict__.setdefault("_drink_hud_rules", [])
        rules.append({
            "id": rule_id.strip(),
            "name": name.strip(),
            "trigger": trigger,
            "turn": turn if trigger == "remaining_turn" else None,
            "conditions": list(conds),
            "retrieve_card_names": retrieve_names,
            "first_battle_enabled": first_enabled,
            "second_battle_enabled": second_enabled,
            "first_battle_max_uses": limit,
        })
        self._hud_required_metrics = None
        return True

    def _apply_strategy_v2_drinks(
        self,
        drinks_cfg: dict,
        drink_id_to_name: dict[int, str],
        card_id_to_key: Optional[dict[int, str]] = None,
    ) -> None:
        """应用 strategy_v2 drinks 分区（含禁用名单、一战策略、默认时机与单条/多条 battle_rules）。"""
        if not isinstance(drinks_cfg, dict):
            return
        self._drink_hud_rules = []
        self._drink_timing_rules = {}
        preferred_names = drinks_cfg.get("preferred_drink_names")
        if isinstance(preferred_names, list):
            self._drink_imported_names = list(dict.fromkeys(n for n in preferred_names if isinstance(n, str) and n))
        elif isinstance(drinks_cfg.get("preferred_drink_ids"), list):
            self._drink_imported_names = list(
                dict.fromkeys(
                    name
                    for did in drinks_cfg["preferred_drink_ids"]
                    if isinstance(did, int) and not isinstance(did, bool) and (name := drink_id_to_name.get(did))
                )
            )

        disabled_names = drinks_cfg.get("disabled_drink_names")
        if isinstance(disabled_names, list):
            self._drink_disabled_names |= {n for n in disabled_names if isinstance(n, str) and n}
        if isinstance(drinks_cfg.get("disabled_drink_ids"), list):
            for did in drinks_cfg["disabled_drink_ids"]:
                if isinstance(did, int) and not isinstance(did, bool) and (name := drink_id_to_name.get(did)):
                    self._drink_disabled_names.add(name)

        if "first_battle_policy" in drinks_cfg:
            fbp = drinks_cfg["first_battle_policy"]
            if (
                not isinstance(fbp, dict)
                or not isinstance(fbp.get("enabled", True), bool)
                or any(not self._valid_drink_use_limit(fbp.get(k, -1)) for k in ("max_uses", "unconfigured_max_uses"))
            ):
                raise ValueError(f"{self.profession}一战饮料配置无效")
            self._drink_first_battle_policy.update(fbp)

        if "default_timing" in drinks_cfg:
            dt = drinks_cfg["default_timing"]
            if not self._valid_battle_drink_timing(dt, allow_never=True):
                raise ValueError(f"{self.profession}未指定饮料使用时机无效")
            self._drink_default_timing = dict(dt)

        raw_rules = drinks_cfg.get("battle_rules") or []
        if not isinstance(raw_rules, list):
            raise ValueError("饮料 battle_rules 不是数组")
        # 同一种饮料可能配置多条规则：单条规则非法仅跳过该条，绝不把整瓶饮料误加入 _drink_disabled_names。
        rules_by_drink: dict[str, list[tuple[int, dict]]] = {}
        for idx, rule in enumerate(raw_rules):
            if not isinstance(rule, dict):
                continue
            did = rule.get("drink_id")
            name = rule.get("drink_name") or rule.get("name") or (
                drink_id_to_name.get(did) if isinstance(did, int) and not isinstance(did, bool) else None
            )
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            rules_by_drink.setdefault(name, []).append((idx, rule))

        for name, indexed_rules in rules_by_drink.items():
            if name not in self._drink_imported_names:
                self._drink_imported_names.append(name)
            first_flags = []
            second_flags = []
            first_enabled_limits = []
            all_accepted_limits = []
            timing_list: list[dict] = []
            for idx, rule in indexed_rules:
                first_en = rule.get("first_battle_enabled", True)
                second_en = rule.get("second_battle_enabled", True)
                if not isinstance(first_en, bool) or not isinstance(second_en, bool):
                    logger.warning(f"HIF本战饮料: 规则「{rule.get('id', name)}」一二战开关无效，跳过该条")
                    continue
                limit = rule.get("first_battle_max_uses", -1)
                if not self._valid_drink_use_limit(limit):
                    logger.warning(f"HIF本战饮料: 规则「{rule.get('id', name)}」一战上限无效，跳过该条")
                    continue
                if not first_en and not second_en:
                    first_flags.append(False)
                    second_flags.append(False)
                    continue
                conds = rule.get("conditions") or []
                trigger = rule.get("trigger")
                turn_val = rule.get("turn")
                if rule.get("follow_default") is True and not conds:
                    trigger = self._drink_default_timing.get("mode", "remaining_turn")
                    turn_val = self._drink_default_timing.get("turn") if trigger == "remaining_turn" else None
                timing_entry = None
                accepted = False
                if trigger == "never":
                    timing_entry = {"mode": "never"}
                    self._drink_specific_timings.setdefault(name, {"mode": "never"})
                    accepted = True
                elif trigger == "combo_only":
                    timing_entry = {"mode": "combo_only"}
                    self._drink_specific_timings.setdefault(name, {"mode": "combo_only"})
                    accepted = True
                elif trigger == "hud_condition" and not conds:
                    # 空 hud_condition 显式按 never 保留开关与限次，绝不跳过导致回落 default_timing。
                    timing_entry = {"mode": "never"}
                    self._drink_specific_timings.setdefault(name, {"mode": "never"})
                    accepted = True
                elif conds:
                    if self._register_hud_drink_rule(
                        {**rule, "drink_name": name},
                        drink_id_to_name=drink_id_to_name,
                        card_id_to_key=card_id_to_key,
                        fallback_index=idx,
                    ):
                        timing_entry = {"mode": "hud_condition"}
                        self._drink_specific_timings.setdefault(name, {"mode": "hud_condition"})
                        accepted = True
                elif trigger == "first_turn":
                    timing_entry = {"mode": "first_turn"}
                    self._drink_specific_timings.setdefault(name, {"mode": "first_turn"})
                    accepted = True
                elif (
                    trigger == "remaining_turn"
                    and isinstance(turn_val, int)
                    and not isinstance(turn_val, bool)
                    and 1 <= turn_val <= 99
                ):
                    timing_entry = {"mode": "remaining_turn", "turn": turn_val}
                    self._drink_specific_timings.setdefault(name, {"mode": "remaining_turn", "turn": turn_val})
                    accepted = True
                if not accepted:
                    continue
                timing_list.append({
                    **timing_entry,
                    "first_battle_enabled": first_en,
                    "second_battle_enabled": second_en,
                    "first_battle_max_uses": limit,
                })
                all_accepted_limits.append(limit)
                if first_en:
                    first_enabled_limits.append(limit)
                first_flags.append(first_en)
                second_flags.append(second_en)
            if timing_list:
                self._drink_timing_rules[name] = timing_list
            limit_source = first_enabled_limits or all_accepted_limits
            if limit_source:
                # 同瓶多规则的瓶级一战上限取并集上界（含 -1 则不限量，否则取 max），避免低上限规则误杀高上限规则；
                # 每条定时/HUD 规则自身仍独立严守各自的 first_battle_max_uses。
                self._drink_first_battle_limits[name] = (
                    -1 if any(limit < 0 for limit in limit_source) else max(limit_source)
                )
            if first_flags:
                self._drink_first_battle_enabled[name] = any(first_flags)
            if second_flags and not any(second_flags):
                self._drink_second_battle_disabled.add(name)
            if first_flags and second_flags and not any(first_flags) and not any(second_flags):
                self._drink_disabled_names.add(name)

        # preferred_drink_names 中经前台剪枝未落 battle_rules 的纯默认已配置饮料，补默认双战全开、不限量。
        for name in self._drink_imported_names:
            if name in rules_by_drink or name in self._drink_disabled_names:
                continue
            self._drink_first_battle_enabled.setdefault(name, True)
            self._drink_first_battle_limits.setdefault(name, -1)
        self._hud_required_metrics = None

    @staticmethod
    def _valid_drink_use_limit(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and -1 <= value <= 4

    def _battle_drink_limit_reached(self, name: str) -> bool:
        # 仅确认二战放开一战限制；场次未知时双边保守（同时遵守一战策略与二战禁用）。
        if self.hif_battle_number == 2:
            return name in self._drink_second_battle_disabled
        if self.hif_battle_number is None and name in self._drink_second_battle_disabled:
            return True
        policy = self._drink_first_battle_policy
        if not self._drink_first_battle_enabled.get(name, policy["enabled"]):
            return True
        total = policy["max_uses"]
        limit = self._drink_first_battle_limits.get(name, policy["unconfigured_max_uses"])
        active_limits = getattr(self, "_active_drink_rule_limits", None)
        if active_limits and name in active_limits:
            rule_limit = active_limits[name]
            if rule_limit >= 0:
                limit = rule_limit if limit < 0 else min(limit, rule_limit)
        return (total >= 0 and sum(self._drink_used_counts.values()) >= total
                or limit >= 0 and self._drink_used_counts.get(name, 0) >= limit)

    def _load_hif_battle_drink_policy(self) -> None:
        """加载当前职业的本战用饮规则；配置损坏时停止自动喝饮料。"""
        self._drink_catalog_by_key = {}
        self._drink_imported_names = []
        self._drink_specific_timings = {}
        self._drink_timing_rules = {}
        self._drink_disabled_names = set()
        self._drink_default_timing = {"mode": "never"}
        self._drink_first_battle_policy = {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1}
        self._drink_first_battle_limits = {}
        self._drink_first_battle_enabled = {}
        self._drink_second_battle_disabled = set()
        self._drink_hud_rules = []
        self._hud_required_metrics = None
        self._drinks_unavailable = False
        try:
            with open(common.HIF_DRINK_CATALOG_PATH, encoding="utf-8") as file:
                catalog = json.load(file)["drinks"]
            by_id = {item["id"]: item["name"] for item in catalog}
            self._drink_catalog_by_key = {
                common._hif_drink_name_key(name): name for name in by_id.values()
            }
            v2_loader = getattr(common, "load_profession_view", None)
            v2_view = (
                v2_loader(
                    self.profession,
                    legacy_path=common.HIF_DRINK_PROFILES_PATH,
                    default_legacy_name="hif_drink_profiles.json",
                )
                if callable(v2_loader)
                else None
            )
            if v2_view is not None:
                self._apply_strategy_v2_drinks(
                    v2_view.get("drinks") or {},
                    by_id,
                    getattr(self, "_card_id_to_key", None),
                )
                logger.debug(
                    f"HIF本战饮料(v2): 职业={self.profession}，已导入={len(self._drink_imported_names)}，"
                    f"不使用={len(self._drink_disabled_names)}，HUD条件规则={len(self._drink_hud_rules)}，"
                    f"未指定饮料时机={self._describe_drink_timing(self._drink_default_timing['mode'], self._drink_default_timing.get('turn'))}"
                )
                return
            config = common._hif_load_personal_config(common.HIF_DRINK_PROFILES_PATH)
            profiles = config.get("profiles", {})
            defaults = config.get("default_use_timing_profiles", {})
            if not isinstance(profiles, dict) or not isinstance(defaults, dict):
                raise ValueError("饮料职业配置结构无效")
            entries = profiles.get(self.profession, [])
            if not isinstance(entries, list):
                raise ValueError(f"{self.profession}饮料名单不是数组")
            fallback = defaults.get(self.profession, {"mode": "remaining_turn", "turn": 4})
            if not self._valid_battle_drink_timing(fallback, allow_never=True):
                raise ValueError(f"{self.profession}未指定饮料使用时机无效")
            self._drink_default_timing = fallback
            policies = config.get("first_battle_policy_profiles", {})
            if not isinstance(policies, dict):
                raise ValueError("一战饮料配置结构无效")
            policy = policies.get(self.profession, {})
            if (not isinstance(policy, dict) or not isinstance(policy.get("enabled", True), bool)
                    or any(not self._valid_drink_use_limit(policy.get(key, -1))
                           for key in ("max_uses", "unconfigured_max_uses"))):
                raise ValueError(f"{self.profession}一战饮料配置无效")
            self._drink_first_battle_policy.update(policy)
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("id") not in by_id:
                    continue
                name = by_id[entry["id"]]
                if name in self._drink_imported_names:
                    continue
                self._drink_imported_names.append(name)
                limit = entry.get("first_battle_max_uses", -1)
                if not self._valid_drink_use_limit(limit):
                    raise ValueError(f"{name}一战使用上限无效")
                self._drink_first_battle_limits[name] = limit
                if "disabled" in entry and ("first_battle_enabled" not in entry or "second_battle_enabled" not in entry):
                    common._hif_note_incompatible("饮料")
                first = entry.get("first_battle_enabled", True)
                second = entry.get("second_battle_enabled", True)
                if not isinstance(first, bool) or not isinstance(second, bool):
                    raise ValueError(f"{name}一二战使用开关无效")
                self._drink_first_battle_enabled[name] = first
                if not second:
                    self._drink_second_battle_disabled.add(name)
                if not first and not second:
                    self._drink_disabled_names.add(name)
                    continue
                timing = entry.get("use_timing")
                if 'before_card_targets' in entry:
                    common._hif_note_incompatible("饮料")
                if timing is not None:
                    if self._valid_battle_drink_timing(timing, allow_combo_only=True, allow_hud_condition=True):
                        if timing["mode"] == "hud_condition":
                            self._drink_specific_timings[name] = {"mode": "hud_condition"}
                            self._register_hud_drink_rule(
                                {**timing, "name": name},
                                drink_id_to_name=by_id,
                                fallback_index=len(self._drink_hud_rules),
                            )
                        else:
                            self._drink_specific_timings[name] = timing
                    else:
                        self._drink_disabled_names.add(name)
                        logger.warning(f"HIF本战饮料: 「{name}」使用时机无效，停止自动使用该饮料")
            hud_profiles = config.get("hud_drink_rule_profiles")
            if isinstance(hud_profiles, dict):
                raw_hud_rules = hud_profiles.get(self.profession, [])
                if isinstance(raw_hud_rules, list):
                    for idx, rule in enumerate(raw_hud_rules):
                        self._register_hud_drink_rule(
                            rule,
                            drink_id_to_name=by_id,
                            fallback_index=len(self._drink_hud_rules) + idx,
                        )
            logger.debug(
                f"HIF本战饮料: 职业={self.profession}，已导入={len(self._drink_imported_names)}，"
                f"不使用={len(self._drink_disabled_names)}，未指定饮料时机="
                f"{self._describe_drink_timing(self._drink_default_timing['mode'], self._drink_default_timing.get('turn'))}"
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self._drink_catalog_by_key = {}
            self._drink_imported_names = []
            self._drink_specific_timings = {}
            self._drink_timing_rules = {}
            self._drink_disabled_names = set()
            self._drink_default_timing = {"mode": "never"}
            self._drinks_unavailable = True
            self._drink_first_battle_policy = {"enabled": False, "max_uses": 0, "unconfigured_max_uses": 0}
            self._drink_first_battle_limits = {}
            self._drink_first_battle_enabled = {}
            self._drink_second_battle_disabled = set()
            self._drink_hud_rules = []
            logger.warning(f"HIF本战饮料: 配置读取失败，停止自动使用饮料: {exc!r}")

    @classmethod
    def _battle_drink_identity_from_results(cls, results, catalog_by_key: dict) -> tuple:
        """详情已由按钮确认打开；以 Pドリンク 定位标题下方的名称行。"""
        titles = [
            result for result in results
            if result.box[0] < 130
            and "Pドリンク" in common._hif_drink_name_key(result.text)
        ]
        if not titles:
            return None, ""
        title_y = min(titles, key=lambda result: result.box[1]).box[1]
        names = [
            result for result in results
            if 170 <= result.box[0] <= 540
            and cls.BATTLE_DRINK_NAME_DY[0] <= result.box[1] - title_y <= cls.BATTLE_DRINK_NAME_DY[1]
            and result.box[3] >= 20
        ]
        if not names:
            return None, ""
        raw = min(names, key=lambda result: result.box[1]).text
        return catalog_by_key.get(common._hif_drink_name_key(raw)), raw

    def _read_battle_drink_identity(self, context: Context) -> tuple:
        """对稳定展开的本战详情做有限次读名；未知身份保持未知。"""
        raw = ""
        for attempt in range(2):
            try:
                image = self._drink_screencap(context)
                reco = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore", image,
                    pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": self.BATTLE_DRINK_DETAIL_ROI,
                        "expected": r"[^\n]+",
                    }},
                )
                results = reco.filtered_results if reco and reco.hit else []
                name, raw = self._battle_drink_identity_from_results(results, self._drink_catalog_by_key)
                if name:
                    return name, raw
            except HifDrinkFlowError:
                raise
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning(f"HIF本战饮料: 详情读名异常 {exc!r}")
            if attempt == 0:
                if not self._wait_running(context, 0.2):
                    return None, raw
        return None, raw

    def _drink_slot_states_from_recos(self, context: Context, image, rings_reco, cups_reco) -> list[str]:
        """从同帧圆环与空杯识别结果汇总四槽证据：drink / cup / low / weak。"""
        rings = list(getattr(rings_reco, 'all_results', None) or [])
        cups = list(cups_reco.filtered_results or []) if cups_reco and cups_reco.hit else []
        states = []
        for x in self.DRINK_SLOT_XS:
            score = max((r.score for r in rings if abs(r.box[0] - x) <= self.DRINK_SLOT_TOLERANCE), default=0)
            if score >= self.BROWN_DRINK_THRESHOLD:
                states.append('drink')
            elif any(abs(r.box[0] - self.DRINK_EMPTY_CUP_DX - x) <= self.DRINK_SLOT_TOLERANCE for r in cups):
                states.append('cup')
            elif self._confirm_weak_drink_slot(context, image, x):
                states.append('drink')
            elif score < self.DRINK_SLOT_WEAK_SCORE:
                states.append('low')
            else:
                states.append('weak')
        return states

    def _drink_slot_states(self, context: Context, image) -> list[str]:
        """单帧四槽证据：drink 圆环命中或瓶身确认；cup 空杯命中；low 圆环分很低；weak 介于两者且无空杯。"""
        rings = context.run_recognition("ProduceHIF__ProduceCheckDrinkButton", image)
        cups = context.run_recognition("ProduceHIF__ProduceDrinkEmptySlot", image)
        return self._drink_slot_states_from_recos(context, image, rings, cups)

    _DRINK_SLOT_STATES_ORIG = _drink_slot_states

    @staticmethod
    def _merge_slot_evidence(seen: set) -> str:
        """任一帧命中且从未见空杯即有瓶；见空杯且从未命中即空槽；只见低分亦为空槽；其余不确定。"""
        if 'drink' in seen:
            return 'unknown' if 'cup' in seen else 'drink'
        if 'cup' in seen or seen == {'low'}:
            return 'empty'
        return 'unknown'

    def _drink_slot_boxes(self, states) -> Optional[list]:
        """四槽须为「有瓶…空槽…」从左连续；否则返回 None 表示证据不足。"""
        count = states.count('drink')
        if states != ['drink'] * count + ['empty'] * (len(states) - count):
            return None
        return [[x, self.DRINK_SLOT_BOX_Y, self.DRINK_SLOT_SIZE, self.DRINK_SLOT_SIZE] for x in self.DRINK_SLOT_XS[:count]]

    def _battle_drink_boxes(self, context: Context, image=None) -> Optional[list]:
        """指定 image 时只读单帧；否则按物理槽汇总多帧。证据不足返回 None，调用方不得据此计数或点击。"""
        self._last_drink_bar_image = None
        bv = self._battle_vision()
        try:
            if image is not None:
                if bv._is_bgr_image(image):
                    self._last_drink_bar_image = image
                return self._drink_slot_boxes([self._merge_slot_evidence({s}) for s in self._drink_slot_states(context, image)])
            seen = [set() for _ in self.DRINK_SLOT_XS]
            for frame in range(self.DRINK_SLOT_MAX_FRAMES):
                if context.tasker.stopping:
                    return None
                image = self._drink_screencap(context)
                if bv._is_bgr_image(image):
                    self._last_drink_bar_image = image
                for slot, state in zip(seen, self._drink_slot_states(context, image)):
                    slot.add(state)
                states = [self._merge_slot_evidence(s) for s in seen]
                if frame + 1 >= self.DRINK_SLOT_MIN_FRAMES and 'unknown' not in states:
                    boxes = self._drink_slot_boxes(states)
                    if boxes is not None:
                        return boxes
                if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                    return None
            logger.warning(f"HIF本战饮料: 饮料栏四槽证据不足 {[sorted(s) for s in seen]}，不据此计数")
            return None
        except HifDrinkFlowError:
            raise
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF本战饮料: 饮料栏定位异常 {exc!r}")
            return None

    _BATTLE_DRINK_BOXES_ORIG = _battle_drink_boxes

    def _can_merge_drink_bar_scan(self) -> bool:
        """未对实例或子类打桩 _wait_for_drink_list_stable/_battle_drink_boxes/_drink_slot_states 时合并双 3 帧采样。"""
        return (
            getattr(type(self), "_wait_for_drink_list_stable", None)
            is BattleDrinkMixin._WAIT_FOR_DRINK_LIST_STABLE_ORIG
            and "_wait_for_drink_list_stable" not in self.__dict__
            and getattr(type(self), "_battle_drink_boxes", None)
            is BattleDrinkMixin._BATTLE_DRINK_BOXES_ORIG
            and "_battle_drink_boxes" not in self.__dict__
            and getattr(type(self), "_drink_slot_states", None)
            is BattleDrinkMixin._DRINK_SLOT_STATES_ORIG
            and "_drink_slot_states" not in self.__dict__
        )

    def _wait_and_scan_drink_boxes(
        self, context: Context, expected_count: Optional[int] = None,
    ) -> tuple[bool, Optional[list]]:
        """单次 3 帧稳态同步完成四槽证据汇总（完整保留 3 帧稳态与轮询步长，消除重复 3 帧采样）。"""
        self._last_drink_bar_image = None
        bv = self._battle_vision()
        deadline = self._drink_now() + self.DRINK_LIST_STABLE_TIMEOUT
        stable_need = self.DRINK_LIST_INITIAL_STABLE_COUNT
        previous = None
        stable = 0
        seen = [set() for _ in self.DRINK_SLOT_XS]
        while self._drink_now() < deadline:
            if context.tasker.stopping:
                return False, None
            try:
                image = self._drink_screencap(context)
                rings_reco = context.run_recognition("ProduceHIF__ProduceCheckDrinkButton", image)
                cups_reco = context.run_recognition("ProduceHIF__ProduceDrinkEmptySlot", image)
                boxes = self._dedup_drink_bar_boxes(
                    rings_reco.filtered_results if rings_reco and rings_reco.hit else []
                )
                frame_states = self._drink_slot_states_from_recos(context, image, rings_reco, cups_reco)
            except HifDrinkFlowError:
                raise
            except Exception as exc:  # pylint: disable=broad-except
                logger.warning(f"HIF本战饮料: 饮料栏识别异常 {exc!r}")
                stable = 0
                previous = None
                seen = [set() for _ in self.DRINK_SLOT_XS]
                if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                    return False, None
                continue

            if expected_count is not None and len(boxes) != expected_count:
                previous = None
                stable = 0
                seen = [set() for _ in self.DRINK_SLOT_XS]
                if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                    return False, None
                continue
            signature = self._drink_list_signature(boxes)
            if signature == previous:
                stable += 1
                for slot, state in zip(seen, frame_states):
                    slot.add(state)
            else:
                previous = signature
                stable = 1
                seen = [{state} for state in frame_states]
            if stable >= stable_need:
                if bv._is_bgr_image(image):
                    self._last_drink_bar_image = image
                merged = [self._merge_slot_evidence(slot) for slot in seen]
                slot_boxes = self._drink_slot_boxes(merged) if "unknown" not in merged else None
                if slot_boxes is not None and expected_count is not None and len(slot_boxes) != expected_count:
                    slot_boxes = None
                if expected_count is None:
                    note = self.__dict__.pop("_pending_drink_timing_note", "")
                    count = len(slot_boxes) if slot_boxes is not None else len(boxes)
                    msg = f"HIF本战饮料: {note}饮料栏已稳定，共{count}瓶，从第一瓶开始检查"
                    (logger.info if count else logger.debug)(msg)
                return True, slot_boxes
            if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                return False, None

        waited = f"降至{expected_count}瓶并" if expected_count is not None else ""
        logger.warning(
            f"HIF本战饮料: 饮料栏未在{self.DRINK_LIST_STABLE_TIMEOUT:.1f}秒内{waited}稳定，"
            "结束本轮饮料扫描以避免点击残影"
        )
        return False, None

    def _consume_battle_drinks(
        self, context: Context, wanted_names: list[str], label: str,
        max_uses: int = 4, verify_post_use: bool = True, remember_absent: bool = False,
    ) -> bool:
        """从左到右逐瓶用饮（同批补位跳过已确认前缀）；remember_absent 为 True 时整栏确认缺饮后记入本场缺少名单。"""
        self._last_drink_consume_completed = False
        absent = self._drink_absent_names if remember_absent else set()
        wanted = {name for name in wanted_names
                  if name not in self._drink_disabled_names and name not in absent
                  and not self._battle_drink_limit_reached(name)}
        if self._drinks_unavailable or not wanted:
            self._last_drink_consume_completed = True
            return False
        if not self._wait_running(context, self.DRINK_ACTION_PRE_DELAY):
            return False
        merge_scan = self._can_merge_drink_bar_scan()
        prefetched_boxes = None
        if merge_scan:
            stable_ok, prefetched_boxes = self._wait_and_scan_drink_boxes(context)
            if not stable_ok:
                return False
        elif not self._wait_for_drink_list_stable(context):
            return False
        used = False
        used_count = 0
        rescans = 0
        skipped_boxes = []
        # 绝对安全红线：凡本轮存在经视觉预筛跳过的槽位，严禁写入 _drink_absent_names。
        any_visual_skipped = False
        for _ in range(max_uses + self.DRINK_DETAIL_RESCAN_ATTEMPTS):
            if used_count >= max_uses:
                self._last_drink_consume_completed = True
                return used
            if context.tasker.stopping:
                self._last_drink_consume_completed = used
                return used
            if prefetched_boxes is not None:
                boxes = prefetched_boxes
                prefetched_boxes = None
            else:
                boxes = self._battle_drink_boxes(context)
            if boxes is None:
                boxes = self._battle_drink_boxes(context)
            if boxes is None:
                # 瓶数不明时既不能选瓶也无法核对用后少一瓶，本轮不用饮料且不烧去重集。
                logger.warning(f"{label}: 饮料栏复读后仍有不确定槽位，本轮不用饮料")
                self._last_drink_consume_completed = used
                return used
            bar_image = self._drink_prescreen_image(context) if boxes else None
            slot_rarities = (
                self._detect_battle_ring_rarities(context, bar_image)
                if boxes and self._drink_vision_usable() and bar_image is not None
                else {}
            )
            before_count = len(boxes)
            # 只复用本批次已读名并关闭详情的连续前缀；补位后仍核对其位置。
            if self._drink_list_signature(boxes[:len(skipped_boxes)]) != self._drink_list_signature(skipped_boxes):
                skipped_boxes = []
            if skipped_boxes:
                logger.debug(f"{label}: 前{len(skipped_boxes)}瓶已确认本批次不使用且位置未变，跳过重复读名")
            open_failed = False
            uncertain = False
            for index in range(len(skipped_boxes), len(boxes)):
                box = boxes[index]
                if context.tasker.stopping:
                    self._last_drink_consume_completed = used
                    return used
                prescreen = self._prescreen_battle_drink_slot(
                    context,
                    bar_image,
                    box,
                    wanted,
                    rarity_hint=slot_rarities.get(box[0]),
                    rarity_checked=True,
                )
                if prescreen and prescreen.get("can_skip"):
                    any_visual_skipped = True
                    skipped_name = prescreen.get("matched_name") or "非目标"
                    logger.debug(
                        f"{label}: 第{index + 1}瓶 视觉预筛=[{skipped_name}]"
                        f"(score={float(prescreen.get('score') or 0.0):.2f}, "
                        f"margin={float(prescreen.get('margin') or 0.0):.2f}, "
                        f"reason={prescreen.get('reason', '')}) → 跳过详情"
                    )
                    if prescreen.get("matched_name") and index == len(skipped_boxes):
                        skipped_boxes.append(list(box))
                    continue
                pos = (box[0] + box[2] // 2, box[1] + box[3] // 2)
                if not self._open_drink_detail(context, pos, f"{label}第{index + 1}瓶"):
                    skipped_boxes = []
                    open_failed = True
                    logger.warning(f"{label}: 第{index + 1}瓶详情未打开")
                    image = self._drink_screencap(context)
                    if self._is_drink_detail_open(context, image) and not self._close_drink_detail(context):
                        self._last_drink_consume_completed = used
                        return used
                    continue
                name, raw = self._read_battle_drink_identity(context)
                uncertain = uncertain or not name
                category = (
                    "不使用" if name in self._drink_disabled_names else
                    "已导入" if name in self._drink_imported_names else
                    "未导入" if name else "无法识别"
                )
                skip = name not in wanted or self._battle_drink_limit_reached(name)
                verdict = (
                    "直接使用" if not skip else
                    "已达到一战单种或总使用上限，保留" if name in wanted else "本次不使用"
                )
                logger.info(f"{label}: 第{index + 1}瓶 名称=[{name or raw or '未读到'}]，分类={category} → {verdict}")
                if context.tasker.stopping:
                    self._last_drink_consume_completed = used
                    return used
                if skip:
                    if not self._close_drink_detail(context):
                        self._abort_drink_flow(context, f"{label}: 详情未能关闭，停止当前HIF任务")
                    if name and index == len(skipped_boxes):
                        skipped_boxes.append(list(box))
                    elif not name:
                        skipped_boxes = []
                    continue
                _hif_recovery.pending = f'用饮:{name}'
                self._move_drink_source = name  # 用饮后的选卡页按饮料来源处理，处理时清除
                self._last_use_drink_clicked = None
                self._last_use_drink_self_closed = False
                self._last_use_drink_inactive = False
                self._last_use_drink_block_reason = None
                if not self._use_drink(context):
                    if self._last_use_drink_clicked is False:
                        _hif_recovery.pending = None
                        self._move_drink_source = None
                    if context.tasker.stopping:
                        self._last_drink_consume_completed = used
                        return used
                    block_reason = self._last_use_drink_block_reason
                    if self._last_use_drink_inactive or block_reason in ("inactive", "unstable"):
                        reason_text = (
                            "使う按钮坐标抖动未稳定" if block_reason == "unstable" else "使う按钮未亮橙不可用"
                        )
                        logger.warning(f"{label}: 「{name}」{reason_text}，关闭详情并跳过本瓶")
                        uncertain = True
                        if not self._close_drink_detail(context):
                            self._abort_drink_flow(context, f"{label}: 详情未能关闭，停止当前HIF任务")
                        if index == len(skipped_boxes):
                            skipped_boxes.append(list(box))
                        continue
                    if self._last_use_drink_self_closed:
                        logger.warning(f"{label}: 「{name}」点击使う前详情已自行关闭，按未打开重试扫描")
                        skipped_boxes = []
                        open_failed = True
                        continue
                    self._abort_drink_flow(context, f"{label}: 「{name}」使用后未恢复，停止当前HIF任务")
                # 已执行使う并关闭详情；即使后续校验失败，主循环也必须重新截图。
                used = True
                if not verify_post_use:
                    self._drink_used_counts[name] = self._drink_used_counts.get(name, 0) + 1
                    if name == self.HATSUBOSHI_YU_NAME:
                        self._pending_drink_turn_delta = getattr(self, "_pending_drink_turn_delta", 0) + 1
                    _hif_recovery.pending = None
                    logger.info(f"{label}: 已使用「{name}」")
                    self._last_drink_consume_completed = True
                    return True
                returned = self._wait_for_battle_drink_return(context)
                after = None
                if returned:
                    self._move_drink_source = None
                    if merge_scan:
                        # 单次 3 帧稳态同步核对四槽证据，证据不足时再回落 _battle_drink_boxes。
                        _, after = self._wait_and_scan_drink_boxes(context, expected_count=before_count - 1)
                    else:
                        # 只用于等补位动画收尾；结果以四槽汇总为准，单帧漏检不改判。
                        self._wait_for_drink_list_stable(context, expected_count=before_count - 1)
                    if after is None:
                        after = self._battle_drink_boxes(context)
                # 用前已读名，用后只核对少一瓶且剩余从左连续；同名多瓶同样适用。
                after_count = len(after) if after is not None else None
                if after_count != before_count - 1:
                    handled_move = [False]

                    def used_safely(image):
                        battle = context.run_recognition('ProduceHIF__ProduceRecognitionSkipRound', image)
                        if not (battle and battle.hit):
                            move = context.run_recognition('ProduceHIF__ProduceRecognitionChooseMoveCards', image)
                            if move and move.hit:
                                logger.debug(f"{label}: 用后复核期间检测到选卡页，尝试处理选卡恢复战斗页")
                                if self._handle_move_cards(context, image):
                                    self._move_drink_source = None
                                    handled_move[0] = True
                            return False
                        if self._is_drink_detail_open(context, image):
                            return False
                        try:
                            slot_boxes = self._battle_drink_boxes(context, image)
                        except TypeError:
                            slot_boxes = self._battle_drink_boxes(context)
                        if slot_boxes is None:
                            slot_boxes = self._battle_drink_boxes(context)
                        return slot_boxes is not None and len(slot_boxes) == before_count - 1

                    confirmed = common._hif_observe_result(context, used_safely)
                    if not confirmed and handled_move[0]:
                        confirmed = common._hif_observe_result(context, used_safely)
                    if not confirmed:
                        # B 级可恢复超时：保留 pending 并交由 battle.py 带 still_there 走宽限观察。
                        self._abort_drink_flow(
                            context,
                            f"{label}: 「{name}」用饮后页面或少一瓶结果未确认，不重复使用",
                            fatal=False,
                        )
                    after = None
                    after_count = before_count - 1
                _hif_recovery.pending = None
                logger.info(f"{label}: 已使用「{name}」，饮料栏{before_count}→{after_count}瓶")
                self._drink_used_counts[name] = self._drink_used_counts.get(name, 0) + 1
                used_count += 1
                if name == self.HATSUBOSHI_YU_NAME:
                    self._pending_drink_turn_delta = getattr(self, "_pending_drink_turn_delta", 0) + 1
                    if getattr(self, "_stop_batch_on_turn_delta", False):
                        logger.info(f"{label}: 已使用「{name}」增加剩余回合，终止本批次剩余定时目标")
                        self._last_drink_consume_completed = True
                        return True
                if after_count == 0:
                    self._last_drink_consume_completed = True
                    return True
                if merge_scan and after is not None and len(after) == after_count:
                    prefetched_boxes = after
                break  # 重新定位补位后的目标，保留前面已确认不使用的瓶子。
            else:
                if open_failed and rescans < self.DRINK_DETAIL_RESCAN_ATTEMPTS:
                    if merge_scan:
                        stable_ok, prefetched_boxes = self._wait_and_scan_drink_boxes(context)
                    else:
                        stable_ok = self._wait_for_drink_list_stable(context)
                        prefetched_boxes = None
                    if stable_ok:
                        rescans += 1
                        skipped_boxes = []
                        continue
                missing = {name for name in wanted if not self._battle_drink_limit_reached(name)}
                if remember_absent and missing and not open_failed and not uncertain and not any_visual_skipped:
                    self._drink_absent_names |= missing
                    logger.info(f"{label}: 饮料栏已确认没有「{'、'.join(sorted(missing))}」，本场不再为它扫描")
                self._last_drink_consume_completed = True
                return used
        self._last_drink_consume_completed = True
        return used

    def _wait_for_battle_drink_return(self, context: Context) -> bool:
        """保留当前用饮批次，处理选卡后确认战斗页恢复，再允许校验饮料栏。"""
        deadline = self._drink_now() + self.DRINK_LIST_STABLE_TIMEOUT
        stable = 0
        handled_move = False
        while self._drink_now() < deadline:
            if context.tasker.stopping:
                return False
            image = self._drink_screencap(context)
            move = context.run_recognition("ProduceHIF__ProduceRecognitionChooseMoveCards", image)
            if move and move.hit:
                if handled_move:
                    stable = 0
                else:
                    logger.debug("HIF本战饮料: 进入选卡页，暂停用饮批次并处理选卡")
                    if not self._handle_move_cards(context, image):
                        return False
                    handled_move = True
                    stable = 0
                    deadline = self._drink_now() + self.DRINK_LIST_STABLE_TIMEOUT
                    continue
            else:
                playable = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                stable = stable + 1 if playable and playable.hit and not self._is_drink_detail_open(context, image) else 0
                if stable >= self.DRINK_DETAIL_STABLE_COUNT:
                    if handled_move:
                        logger.debug("HIF本战饮料: 已返回战斗页，继续当前用饮批次")
                    return True
            if not self._wait_running(
                context, self.DRINK_LIST_STABLE_POLL_INTERVAL, step=self.DRINK_LIST_STABLE_POLL_INTERVAL,
            ):
                return False
        return False

    def _due_battle_drink_names(self, turn: Optional[int], first_turn: bool = False) -> list[str]:
        if turn is None:
            return []
        ordered = self._drink_imported_names + [
            name for name in self._drink_catalog_by_key.values()
            if name not in self._drink_imported_names
        ]
        timing_rules_map = getattr(self, "_drink_timing_rules", None) or {}
        due = []
        for name in ordered:
            if name in self._drink_disabled_names:
                continue
            # 出牌编排用到的饮料照常按时机使用；只有「只在出牌编排中使用」(combo_only) 不在这里喝。
            if name in timing_rules_map:
                rules = timing_rules_map[name]
                matched = False
                for rule in rules:
                    if not self._rule_enabled_for_current_battle(
                        rule.get("first_battle_enabled", True),
                        rule.get("second_battle_enabled", True),
                    ):
                        continue
                    rule_limit = rule.get("first_battle_max_uses", -1)
                    if (
                        self.hif_battle_number != 2
                        and isinstance(rule_limit, int)
                        and not isinstance(rule_limit, bool)
                        and rule_limit >= 0
                        and self._drink_used_counts.get(name, 0) >= rule_limit
                    ):
                        continue
                    if (
                        rule["mode"] == "first_turn" if first_turn else
                        rule["mode"] == "remaining_turn" and rule.get("turn") == turn
                    ):
                        matched = True
                        break
            else:
                timing = self._drink_specific_timings.get(name, self._drink_default_timing)
                matched = (
                    timing["mode"] == "first_turn" if first_turn else
                    timing["mode"] == "remaining_turn" and timing["turn"] == turn
                )
            if matched:
                due.append(name)
        return due

    def _timing_batch_rule_limits(self, due: list[str], turn: int, first_turn: bool) -> dict[str, int]:
        """汇总本批次匹配定时规则的瓶级一战上限（同一瓶多条命中规则取并集上界），防多规则越界超喝。"""
        timing_rules_map = getattr(self, "_drink_timing_rules", None) or {}
        batch_limits: dict[str, int] = {}
        for name in due:
            rules = timing_rules_map.get(name)
            if not rules:
                continue
            matched_limits = []
            for rule in rules:
                if not self._rule_enabled_for_current_battle(
                    rule.get("first_battle_enabled", True),
                    rule.get("second_battle_enabled", True),
                ):
                    continue
                if (
                    rule["mode"] == "first_turn" if first_turn else
                    rule["mode"] == "remaining_turn" and rule.get("turn") == turn
                ):
                    matched_limits.append(rule.get("first_battle_max_uses", -1))
            if matched_limits:
                batch_limits[name] = (
                    -1 if any(lim < 0 for lim in matched_limits) else max(matched_limits)
                )
        return batch_limits

    def _process_battle_drink_timing(
        self, context: Context, turn: Optional[int], first_turn: bool = False,
    ) -> bool:
        if turn is None:
            return False
        mode = "first_turn" if first_turn else "remaining_turn"
        trigger = (mode, turn) if first_turn else (self._current_turn_epoch(), mode, turn)
        if trigger in self._drink_attempted_triggers or (mode, turn) in self._drink_attempted_triggers:
            return False
        if not first_turn and turn == 1 and not self._final_turn_extra_confirmed_clear():
            return False
        due = self._due_battle_drink_names(turn, first_turn)
        if not due:
            return False
        self._pending_drink_timing_note = f"时机={self._describe_drink_timing(mode, turn)}，目标{len(due)}种，"
        self._stop_batch_on_turn_delta = not first_turn
        self._active_drink_rule_limits = self._timing_batch_rule_limits(due, turn, first_turn)
        self._last_drink_consume_completed = None
        self._pending_drink_dedup = ("timing", trigger)
        try:
            used = self._consume_battle_drinks(context, due, "HIF本战饮料")
        finally:
            self._pending_drink_timing_note = ""
            self._stop_batch_on_turn_delta = False
            self._active_drink_rule_limits = None
            if _hif_recovery.pending is None:
                self._pending_drink_dedup = None
        if used or self._last_drink_consume_completed is not False:
            self._drink_attempted_triggers.add(trigger)
        return used

    def _is_hud_first_turn(self, turn: int) -> bool:
        """精确判定是否处于本场第 1 回合（区分本战1=9/本战2=12，且尚未确认出牌）。"""
        if getattr(self, "_battle_confirmed_plays", 0) > 0:
            return False
        if self.hif_battle_number == 1:
            return turn == 9
        if self.hif_battle_number == 2:
            return turn == 12
        return turn in self.BATTLE_START_TURNS

    def _process_hud_drink_rules(self, context: Context, snapshot: Optional[hud_vision.BattleHudSnapshot]) -> bool:
        """手牌稳定后按 (epoch, turn, rule_id) 去重执行 HUD 条件用饮，经 _consume_battle_drinks 保留缺饮安全红线。"""
        rules = getattr(self, "_drink_hud_rules", None) or []
        if not rules or self._drinks_unavailable or snapshot is None:
            return False
        snap = snapshot if isinstance(snapshot, hud_vision.BattleHudSnapshot) else hud_vision.BattleHudSnapshot.from_dict(snapshot)
        turn = snap.remaining_turns if snap.remaining_turns is not None else self._last_turn_count
        if turn is None:
            return False
        epoch = self._current_turn_epoch()
        attempted = self.__dict__.setdefault("_drink_hud_attempted", set())
        for rule in rules:
            if context is not None and getattr(context.tasker, "stopping", False):
                break
            rule_id = rule["id"]
            name = rule["name"]
            dedup_key = (epoch, turn, rule_id)
            if dedup_key in attempted:
                continue
            if not self._rule_enabled_for_current_battle(
                rule.get("first_battle_enabled", True),
                rule.get("second_battle_enabled", True),
            ):
                continue
            rule_limit = rule.get("first_battle_max_uses", -1)
            if (
                self.hif_battle_number != 2
                and isinstance(rule_limit, int)
                and not isinstance(rule_limit, bool)
                and rule_limit >= 0
                and self._drink_used_counts.get(name, 0) >= rule_limit
            ):
                continue
            if name in self._drink_disabled_names or self._battle_drink_limit_reached(name):
                continue
            trigger = rule.get("trigger", "hud_condition")
            if trigger == "first_turn" and not self._is_hud_first_turn(turn):
                continue
            if trigger == "remaining_turn" and rule.get("turn") is not None and rule.get("turn") != turn:
                continue
            conds = rule.get("conditions") or []
            if not conds or not hud_vision.evaluate_conditions(conds, snap, mode="all"):
                continue
            logger.info(f"HIF本战HUD条件用饮: 规则={rule_id}, 剩余回合={turn}, 饮料=「{name}」满足条件，开始执行用饮")
            move_targets = rule.get("retrieve_card_names") or None
            self._followup_move_targets = list(move_targets) if move_targets else None
            self._last_drink_consume_completed = None
            self._pending_drink_dedup = ("hud", dedup_key)
            try:
                used = self._consume_battle_drinks(
                    context,
                    [name],
                    f"HIF条件用饮[{rule_id}]「{name}」",
                    max_uses=1,
                    remember_absent=True,
                )
            finally:
                self._followup_move_targets = None
                if _hif_recovery.pending is None:
                    self._pending_drink_dedup = None
            if used or self._last_drink_consume_completed is not False:
                attempted.add(dedup_key)
            if used:
                return True
        return False

    def _find_drink_detail_actions(self, context: Context, image) -> dict:
        """返回当前详情窗中可点击的操作按钮文本框。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.DRINK_DETAIL_BUTTON_ROI,
                        "expected": self.DRINK_DETAIL_BUTTON_EXPECTED,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF本战饮料: 详情按钮识别异常 {e!r}")
            return {}
        if not (reco and reco.hit and reco.filtered_results):
            return {}
        actions = {}
        for result in reco.filtered_results:
            text = (result.text or "").replace(" ", "").replace("　", "")
            if "使う" in text:
                actions["use"] = list(result.box)
            elif "キャンセル" in text or "キヤンセル" in text:
                actions["cancel"] = list(result.box)
        return actions

    @classmethod
    def _has_drink_detail_cancel_button(cls, image) -> bool:
        """720p 实帧前置 <0.1ms numpy 白钮预筛；非 720p 或无图测试桩透传 True 走 OCR。"""
        if getattr(image, "shape", None) != (1280, 720, 3):
            return True
        if not hasattr(image, "dtype"):
            return True
        x0, y0, x1, y1 = cls.DRINK_DETAIL_CANCEL_BUTTON_BOX
        patch = image[y0:y1, x0:x1, :3]
        if not getattr(patch, "size", 0):
            return True
        thresh = cls.DRINK_DETAIL_WHITE_MIN_CHANNEL
        # 三通道均 >=225 自动保证中性纯白 (max-min <= 30) 且规避 axis=2 规约开销。
        white = (patch[:, :, 0] >= thresh) & (patch[:, :, 1] >= thresh) & (patch[:, :, 2] >= thresh)
        return float(white.mean()) >= cls.DRINK_DETAIL_WHITE_MIN_RATIO

    def _is_drink_detail_open(self, context: Context, image) -> bool:
        """详情弹窗是否已完整展开（720p 先以左白钮快筛拦截非详情帧，再以底部操作按钮 OCR 确认）。"""
        if not self._has_drink_detail_cancel_button(image):
            return False
        actions = self._find_drink_detail_actions(context, image)
        return "cancel" in actions and "use" in actions

    def _wait_for_drink_detail(self, context: Context, should_be_open: bool, timeout: float, confirmation_count=None) -> bool:
        """等待详情打开或关闭连续稳定，避免在动画帧操作按钮。"""
        deadline = self._drink_now() + timeout
        required = confirmation_count or self.DRINK_DETAIL_STABLE_COUNT
        stable = 0
        while self._drink_now() < deadline:
            if context.tasker.stopping:
                return False
            image = self._drink_screencap(context)
            actions = self._find_drink_detail_actions(context, image)
            is_open = "cancel" in actions and "use" in actions
            returned = False
            if not should_be_open and not actions:
                battle = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                move = context.run_recognition("ProduceHIF__ProduceRecognitionChooseMoveCards", image)
                returned = bool(battle and battle.hit or move and move.hit)
            matches = is_open if should_be_open else not actions and returned
            if matches:
                stable += 1
                if stable >= required:
                    if should_be_open and not self._wait_running(context, self.DRINK_DETAIL_SETTLE_DELAY):
                        return False
                    return True
            else:
                stable = 0
            interval = max(.25, self.DRINK_DETAIL_POLL_INTERVAL) if confirmation_count else self.DRINK_DETAIL_POLL_INTERVAL
            if not self._wait_running(context, interval):
                return False
        return False

    def _drink_list_signature(self, boxes) -> tuple:
        """把饮料栏识别结果归一化为稳定性签名，仅比较数量和从左到右的横向位置。"""
        quantum = self.DRINK_LIST_POSITION_QUANTUM
        return tuple(
            round((box[0] + box[2] / 2) / quantum)
            for box in sorted(boxes, key=lambda box: box[0])
        )

    def _dedup_drink_bar_boxes(self, results) -> list[list]:
        """按物理 4 槽与横向中心距离去重聚合饮料栏框，防多稀有度模板同槽重复命中误数。"""
        ordered = sorted(
            (r for r in results if getattr(r, "box", None)),
            key=lambda r: float(getattr(r, "score", 1.0) or 0.0),
            reverse=True,
        )
        kept_slots: dict[int, list] = {}
        kept_other: list[list] = []
        for res in ordered:
            box = list(res.box)
            nearest = min(self.DRINK_SLOT_XS, key=lambda sx: abs(box[0] - sx))
            if abs(box[0] - nearest) <= self.DRINK_SLOT_TOLERANCE:
                if nearest not in kept_slots:
                    kept_slots[nearest] = [
                        nearest, self.DRINK_SLOT_BOX_Y, self.DRINK_SLOT_SIZE, self.DRINK_SLOT_SIZE,
                    ]
                continue
            cx = box[0] + box[2] / 2
            if any(
                abs((other[0] + other[2] / 2) - cx) <= max(self.DRINK_SLOT_TOLERANCE * 2, min(box[2], other[2]) / 2)
                for other in (*kept_slots.values(), *kept_other)
            ):
                continue
            kept_other.append(box)
        return sorted([*kept_slots.values(), *kept_other], key=lambda b: b[0])[:len(self.DRINK_SLOT_XS)]

    def _wait_for_drink_list_stable(self, context: Context, expected_count: Optional[int] = None) -> bool:
        """等待饮料栏连续稳定；指定 expected_count 时还须先降到该瓶数（用后补位动画结束）。"""
        # 开始等待不单独记录；稳定或超时时各写一行。用后计数由调用方汇总为「饮料栏N→M瓶」。
        deadline = self._drink_now() + self.DRINK_LIST_STABLE_TIMEOUT
        stable_need = self.DRINK_LIST_INITIAL_STABLE_COUNT
        previous = None
        stable = 0
        while self._drink_now() < deadline:
            if context.tasker.stopping:
                return False
            try:
                image = self._drink_screencap(context)
                reco = context.run_recognition("ProduceHIF__ProduceCheckDrinkButton", image)
                boxes = self._dedup_drink_bar_boxes(reco.filtered_results if reco and reco.hit else [])
            except HifDrinkFlowError:
                raise
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(f"HIF本战饮料: 饮料栏识别异常 {e!r}")
                stable = 0
                previous = None
                if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                    return False
                continue

            if expected_count is not None and len(boxes) != expected_count:
                previous = None
                stable = 0
                if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                    return False
                continue
            signature = self._drink_list_signature(boxes)
            if signature == previous:
                stable += 1
                if stable >= stable_need:
                    if expected_count is None:
                        note = self.__dict__.pop("_pending_drink_timing_note", "")
                        msg = f"HIF本战饮料: {note}饮料栏已稳定，共{len(boxes)}瓶，从第一瓶开始检查"
                        (logger.info if boxes else logger.debug)(msg)
                    return True
            else:
                previous = signature
                stable = 1
            if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                return False

        waited = f"降至{expected_count}瓶并" if expected_count is not None else ""
        logger.warning(
            f"HIF本战饮料: 饮料栏未在{self.DRINK_LIST_STABLE_TIMEOUT:.1f}秒内{waited}稳定，"
            "结束本轮饮料扫描以避免点击残影"
        )
        return False

    _WAIT_FOR_DRINK_LIST_STABLE_ORIG = _wait_for_drink_list_stable

    def _open_drink_detail(self, context: Context, pos, label: str) -> bool:
        """点同一饮料并等详情稳定；失败时有限重试，调用方再决定是否重扫。"""
        for attempt in range(1, self.DRINK_DETAIL_OPEN_ATTEMPTS + 1):
            if not self._click_running(context, pos[0], pos[1]):
                return False
            if self._wait_for_drink_detail(
                context, should_be_open=True, timeout=self.DRINK_DETAIL_OPEN_TIMEOUT
            ):
                if attempt > 1:
                    logger.debug(f"{label}: 第{attempt}/{self.DRINK_DETAIL_OPEN_ATTEMPTS}次重试后详情已稳定打开")
                return True
            logger.warning(
                f"{label}: 第{attempt}/{self.DRINK_DETAIL_OPEN_ATTEMPTS}次详情未在 "
                f"{self.DRINK_DETAIL_OPEN_TIMEOUT:.1f} 秒内稳定打开"
            )
        return False

    def _is_drink_use_button_active(self, image, box: list) -> bool:
        """校验战斗详情「使う」按钮亮橙可点态；非 ndarray 测试桩优雅兼容放行。"""
        if not self._battle_vision()._is_bgr_image(image):
            return True
        dv = self._drink_vision_module()
        checker = getattr(dv, "is_drink_use_button_active", None)
        if not callable(checker):
            from extensions.hif import drink_vision as _real_dv
            checker = _real_dv.is_drink_use_button_active
        return bool(checker(image, box))

    def _confirm_drink_use_button(self, context: Context) -> tuple[Optional[list[int]], str]:
        """点击「使う」前做亮橙可点态 + 连续 2 帧坐标偏移 <= 3px 门禁。"""
        prev_box: Optional[list[int]] = None
        last_state = "missing"
        missing_streak = 0
        for check in range(self.DRINK_USE_BUTTON_MAX_CHECKS):
            if getattr(context.tasker, "stopping", False):
                return None, "stopped"
            image = self._drink_screencap(context)
            if getattr(context.tasker, "stopping", False):
                return None, "stopped"
            box = self._find_drink_detail_actions(context, image).get("use")
            if not box or len(box) < 4:
                if check == 0:
                    return None, "missing"
                missing_streak += 1
                prev_box = None
                last_state = "missing"
                if missing_streak >= 2:
                    return None, "missing"
            else:
                missing_streak = 0
                cur_box = [int(v) for v in box[:4]]
                if not self._is_drink_use_button_active(image, cur_box):
                    last_state = "inactive"
                    prev_box = None
                elif (
                    prev_box is not None
                    and max(abs(a - b) for a, b in zip(cur_box, prev_box)) <= self.DRINK_USE_BUTTON_MAX_SHIFT
                ):
                    return cur_box, "ready"
                else:
                    last_state = "unstable"
                    prev_box = cur_box
            if check + 1 < self.DRINK_USE_BUTTON_MAX_CHECKS:
                if not self._wait_running(context, self.DRINK_USE_BUTTON_POLL_INTERVAL):
                    return None, "stopped"
        return None, last_state

    def _click_drink_detail_action(self, context: Context, action: str, *, compatibility: bool = False) -> bool:
        """重新确认按钮仍存在；使う额外校验亮橙与连续2帧<=3px稳态，首次动态坐标、次次兼容坐标。"""
        self._last_drink_use_block_reason = None
        if action == "use":
            box, status = self._confirm_drink_use_button(context)
            if not box:
                self._last_drink_use_block_reason = status
                if status == "inactive":
                    logger.warning("HIF本战饮料: 详情「使う」按钮未亮橙不可用，不点击")
                elif status == "unstable":
                    logger.warning("HIF本战饮料: 详情「使う」按钮坐标偏移超过3px未稳定，不点击")
                elif status != "stopped":
                    logger.warning("HIF本战饮料: 详情操作按钮在点击前已消失，重新确认页面，不继续点击")
                return False
        else:
            image = self._drink_screencap(context)
            box = self._find_drink_detail_actions(context, image).get(action)
            if not box:
                logger.warning("HIF本战饮料: 详情操作按钮在点击前已消失，重新确认页面，不继续点击")
                return False
        if not compatibility:
            # 首次按识别位置点击不单独记录；未生效时由调用方的告警带上坐标。
            x, y = box[0] + box[2] // 2, box[1] + box[3] // 2
        else:
            x, y = self.BROWN_USE_POS if action == "use" else self.BROWN_CANCEL_POS
            logger.warning(
                f"HIF本战饮料: 第二次点击{'使う' if action == 'use' else 'キャンセル'}，"
                f"使用已有兼容坐标 @ ({x}, {y})"
            )
        self._drink_detail_last_click = (x, y)
        return self._click_running(context, x, y)

    def _drink_detail_click_note(self) -> str:
        point = self.__dict__.pop("_drink_detail_last_click", None)
        return f" @ {point}" if point else ""

    def _close_drink_detail(self, context: Context) -> bool:
        """两次取消未生效后观察十秒，再复核同一详情并补点一次。"""
        identity = None
        for attempt in range(1, self.DRINK_DETAIL_ACTION_ATTEMPTS + 2):
            if getattr(context.tasker, 'stopping', False):
                return False
            if attempt > self.DRINK_DETAIL_ACTION_ATTEMPTS:
                logger.warning('HIF本战饮料: 两次点キャンセル后详情仍未关闭，等待10秒后复核并最后重试')
                if self._wait_for_drink_detail(context, should_be_open=False, timeout=10.0):
                    return True
                if getattr(context.tasker, 'stopping', False):
                    return False
            image = self._drink_screencap(context)
            if getattr(context.tasker, 'stopping', False):
                return False
            if "cancel" not in self._find_drink_detail_actions(context, image):
                return self._wait_for_drink_detail(context, should_be_open=False, timeout=self.DRINK_DETAIL_CLOSE_TIMEOUT)
            current = self._read_battle_drink_identity(context)
            current = current[0] or current[1].strip()
            if attempt > 1 and identity and current and current != identity:
                self._abort_drink_flow(context, "取消重试前无法确认仍是同一饮料详情，停止当前HIF任务")
            if current:
                identity = current
            clicked = self._click_drink_detail_action(context, "cancel", compatibility=attempt > 1)
            if clicked is False and getattr(context.tasker, 'stopping', False):
                return False
            if self._wait_for_drink_detail(
                context, should_be_open=False, timeout=self.DRINK_DETAIL_CLOSE_TIMEOUT
            ):
                return True
            logger.warning(
                f"HIF本战饮料: 第{attempt}/{self.DRINK_DETAIL_ACTION_ATTEMPTS + 1}次"
                f"点キャンセル{self._drink_detail_click_note()}后未确认详情关闭"
            )
        if getattr(context.tasker, 'stopping', False):
            return False
        self._abort_drink_flow(context, "饮料详情等待10秒并最后重试后仍未关闭，停止当前HIF任务")

    def _use_drink(self, context: Context) -> bool:
        """使用当前详情饮料；首次点击未生效时只重试同一详情一次，绝不将未点击的弹窗自闭当已喝。"""
        identity = None
        clicked_use = False
        self._last_use_drink_clicked = False
        self._last_use_drink_self_closed = False
        self._last_use_drink_inactive = False
        self._last_use_drink_block_reason = None
        for attempt in range(1, self.DRINK_DETAIL_ACTION_ATTEMPTS + 1):
            if getattr(context.tasker, 'stopping', False):
                return False
            image = self._drink_screencap(context)
            if getattr(context.tasker, 'stopping', False):
                return False
            if "use" not in self._find_drink_detail_actions(context, image):
                if not clicked_use:
                    # 尚未点击「使う」就不见按钮：弹窗自闭绝不能当已喝；仍开着则允许下轮重试读钮。
                    if self._wait_for_drink_detail(context, should_be_open=False, timeout=self.DRINK_DETAIL_CLOSE_TIMEOUT):
                        logger.warning("HIF本战饮料: 点击使う前详情已自行关闭，未执行使用")
                        self._last_use_drink_self_closed = True
                        return False
                    if getattr(context.tasker, 'stopping', False):
                        return False
                    continue
                # 上次点击已生效但饮料演出未结束（实测ジンジャーエール约 6 秒），交给下方较长复核，不补点。
                break
            current = self._read_battle_drink_identity(context)
            current = current[0] or current[1].strip()
            if clicked_use and (not identity or current != identity):
                self._abort_drink_flow(context, "使用重试前无法确认仍是同一饮料详情，停止当前HIF任务")
            identity = current
            self._last_drink_use_block_reason = None
            clicked = self._click_drink_detail_action(context, "use", compatibility=clicked_use)
            if clicked is False:
                if getattr(context.tasker, 'stopping', False):
                    return False
                if clicked_use:
                    break
                if self._last_drink_use_block_reason in ("inactive", "unstable"):
                    self._last_use_drink_block_reason = self._last_drink_use_block_reason
                    self._last_use_drink_inactive = self._last_drink_use_block_reason == "inactive"
                    return False
                if self._wait_for_drink_detail(context, should_be_open=False, timeout=self.DRINK_DETAIL_CLOSE_TIMEOUT):
                    logger.warning("HIF本战饮料: 点击使う前按钮消失且详情已关闭，未执行使用")
                    self._last_use_drink_self_closed = True
                    return False
                continue
            clicked_use = True
            self._last_use_drink_clicked = True
            if self._wait_for_drink_detail(
                context, should_be_open=False, timeout=self.DRINK_DETAIL_CLOSE_TIMEOUT
            ):
                return True
            if getattr(context.tasker, 'stopping', False):
                return False
            logger.warning(
                f"HIF本战饮料: 第{attempt}/{self.DRINK_DETAIL_ACTION_ATTEMPTS}次"
                f"点使う{self._drink_detail_click_note()}后未确认详情关闭"
            )
        if getattr(context.tasker, 'stopping', False):
            return False
        if not clicked_use:
            return False
        if self._wait_for_drink_detail(context, should_be_open=False, timeout=10.0, confirmation_count=3):
            logger.info('HIF本战饮料: 详情延迟关闭，确认已使用，不再补点使う')
            return True
        if getattr(context.tasker, 'stopping', False):
            return False
        self._abort_drink_flow(context, "饮料连续两次点击使う后未恢复，停止当前HIF任务")

    def _abort_drink_flow(self, context: Context, message: str, *, fatal: bool = True) -> None:
        if context is not None and getattr(context.tasker, 'stopping', False):
            raise HifDrinkFlowError('任务已停止，取消后续饮料操作')
        try:
            image = context.tasker.controller.post_screencap().wait().get()
            path = os.path.join(common.BASE_DIR, "debug", "custom", "hif_drink_failures", f"{time.time_ns()}.png")
            if common.save_debug_png(path, image):
                logger.error(f"HIF饮料异常截图: {path}")
        except Exception as exc:
            logger.warning(f"HIF饮料异常截图保存失败: {exc!r}")
        error_cls = common.HifBattleFatalError if fatal else HifDrinkFlowError
        raise error_cls(message)
