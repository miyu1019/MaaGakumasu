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


def _log_debug(message: str) -> None:
    log_fn = getattr(logger, "debug", None)
    if not callable(log_fn):
        return
    if type(logger).__module__.startswith("loguru") and not hasattr(log_fn, "mock_calls"):
        logger.opt(depth=1).debug(message)
    else:
        log_fn(message)


class BattleDrinkMixin:
    """HIF 本战用饮：面板时机、出牌编排的前置/后置/等待用饮与饮料详情弹窗。"""

    # 开始饮料扫描前等技能特效/回合切换收尾再操作饮料栏；本回合前序已完成手牌稳态等待时动态缩短至 0.6s。
    DRINK_ACTION_PRE_DELAY = 3.0
    DRINK_ACTION_PRE_DELAY_SETTLED = 0.6
    DRINK_SCREENCAP_MAX_RETRY_SECONDS = 300.0
    HATSUBOSHI_YU_NAME = "初星湯"
    BATTLE_DRINK_DETAIL_ROI = [20, 560, 680, 430]
    BATTLE_DRINK_NAME_DY = (50, 110)
    BROWN_USE_POS = (502, 1169)              # 详情弹窗「✓使う」兼容坐标
    BROWN_CANCEL_POS = (206, 1188)           # 详情弹窗「✕キャンセル」兼容坐标
    # 以详情底部「使う/キャンセル」作为展开门槛，避免固定延时下误点未展开的弹窗。
    DRINK_DETAIL_BUTTON_ROI = [80, 1120, 550, 140]
    DRINK_DETAIL_BUTTON_EXPECTED = "使う|キャンセル|キヤンセル"
    # 720p 详情底部左白钮「✕キャンセル」预筛区 (x0, y0, x1, y1)；抗 0.90x 模态压暗。
    DRINK_DETAIL_CANCEL_BUTTON_BOX = (115, 1145, 315, 1215)
    DRINK_DETAIL_WHITE_MIN_CHANNEL = 195
    DRINK_DETAIL_WHITE_MAX_SAT = 28
    DRINK_DETAIL_WHITE_MIN_RATIO = 0.35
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
            logger.warning(f"HIF本战饮料: 饮料图标模板加载失败，将改用打开详情识别（{exc}）")
            _log_debug(f"HIF本战饮料详情: 饮料图标模板加载失败 {exc!r}")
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
            logger.warning(f"HIF本战饮料: 青汁图标文字识别异常，将改用打开详情识别（{exc}）")
            _log_debug(f"HIF本战饮料详情: 青汁图标文字识别异常 {exc!r}")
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
        """浅色圆环处于 weak 区间且无空杯时，先过占位门禁再用瓶身直查补强，须同时满足高分与分差才升格为 drink。"""
        if not self._drink_vision_usable():
            return False
        crop = self._battle_vision().battle_slot_crop(image, slot_x, self.DRINK_SLOT_BOX_Y, self.DRINK_SLOT_SIZE, inset=3)
        if crop is None:
            return False
        dv = self._drink_vision_module()
        if dv is None or not callable(getattr(dv, "classify_battle_slot_drink", None)):
            return False
        templates = self._get_drink_vision_templates()
        has_drink_fn = getattr(dv, "_slot_crop_has_drink", None)
        if not callable(has_drink_fn):
            from extensions.hif import drink_vision as _real_dv
            has_drink_fn = _real_dv._slot_crop_has_drink
        try:
            has_drink = has_drink_fn(crop, templates=templates)
        except TypeError:
            has_drink = has_drink_fn(crop)
        except Exception as exc:  # pylint: disable=broad-except
            self._hif_log_changed(
                "drink_slot_check_err",
                f"HIF本战饮料: 饮料栏状态复核异常，暂按不确定处理（{exc}）",
                level="warning",
            )
            _log_debug(f"HIF本战饮料详情: 不确定栏位占位检测异常 {exc!r}")
            return False
        if not has_drink:
            return False
        try:
            result = dv.classify_battle_slot_drink(
                crop, target_names=set(), templates=templates,
            )
        except Exception as exc:  # pylint: disable=broad-except
            self._hif_log_changed(
                "drink_slot_check_err",
                f"HIF本战饮料: 饮料栏状态复核异常，暂按不确定处理（{exc}）",
                level="warning",
            )
            _log_debug(f"HIF本战饮料详情: 不确定栏位图标复核异常 {exc!r}")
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
            self._hif_log_changed(
                "drink_prescreen_err",
                f"HIF本战饮料: 饮料栏图标快检异常，改用打开详情识别（{exc}）",
                level="warning",
            )
            _log_debug(f"HIF本战饮料详情: 栏位图标快检异常 {exc!r}")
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

    def _effective_drink_pre_delay(self) -> float:
        """本回合已完成手牌稳态确认且尚未执行动作/换回合时，将前置等待动态缩短至 0.6s；否则保持保守等待。"""
        settled_turn = getattr(self, "_hand_settled_for_drink_turn", None)
        if settled_turn is not None:
            cur_turn = (self._current_turn_epoch(), getattr(self, "_last_turn_count", None))
            if settled_turn == cur_turn:
                return min(float(self.DRINK_ACTION_PRE_DELAY), float(self.DRINK_ACTION_PRE_DELAY_SETTLED))
        return float(self.DRINK_ACTION_PRE_DELAY)

    def _sync_drink_rule_turn_uses(self, turn: Optional[int], *, epoch: Optional[int] = None) -> dict[str, int]:
        """按 (epoch, turn) 同步规则级单回合用饮计数；回合变化时自动清零。"""
        eff_epoch = self._current_turn_epoch() if epoch is None else epoch
        cur_key = (eff_epoch, turn)
        if getattr(self, "_drink_rule_turn_key", None) != cur_key:
            self._drink_rule_turn_key = cur_key
            self._drink_rule_turn_uses = {}
        uses = self.__dict__.get("_drink_rule_turn_uses")
        if not isinstance(uses, dict):
            uses = {}
            self._drink_rule_turn_uses = uses
        return uses

    def _record_drink_rule_turn_use(
        self, rule_id: Optional[str], turn: Optional[int], *, epoch: Optional[int] = None,
    ) -> None:
        if not isinstance(rule_id, str) or not rule_id:
            return
        uses = self._sync_drink_rule_turn_uses(turn, epoch=epoch)
        uses[rule_id] = int(uses.get(rule_id, 0) or 0) + 1

    def _drink_turn_cap_carryover_map(self) -> dict[str, tuple[int, int]]:
        """规则级跨回合续喝表：rule_id -> (origin_epoch, origin_turn)。"""
        carry = self.__dict__.get("_drink_turn_cap_carryover")
        if not isinstance(carry, dict):
            carry = {}
            self._drink_turn_cap_carryover = carry
        return carry

    def _drink_turn_cap_carryover_rollovers_map(self) -> dict[str, int]:
        """规则级续喝起点额外回合纪元表：rule_id -> origin_rollover_epoch。"""
        rollovers = self.__dict__.get("_drink_turn_cap_carryover_rollovers")
        if not isinstance(rollovers, dict):
            rollovers = {}
            self._drink_turn_cap_carryover_rollovers = rollovers
        return rollovers

    def _set_drink_turn_cap_carryover(
        self, rule_id: str, epoch: int, turn: int, *, rollover_epoch: Optional[int] = None,
    ) -> None:
        self._drink_turn_cap_carryover_map()[rule_id] = (epoch, turn)
        eff_rollover = int(getattr(self, "_rollover_epoch", 0) or 0) if rollover_epoch is None else rollover_epoch
        self._drink_turn_cap_carryover_rollovers_map()[rule_id] = eff_rollover

    def _clear_all_drink_turn_cap_carryover(self) -> None:
        self._drink_turn_cap_carryover_map().clear()
        self._drink_turn_cap_carryover_rollovers_map().clear()

    def _is_carryover_after_origin(
        self, origin, epoch: int, turn: int, *, rule_id: Optional[str] = None,
    ) -> bool:
        """判定当前 (epoch, turn) 是否严格晚于续喝起点，防同回合或同回合初星湯+1跳变误触发。"""
        if not (isinstance(origin, tuple) and len(origin) == 2):
            return False
        origin_epoch, origin_turn = origin
        if type(origin_epoch) is not int or type(origin_turn) is not int:
            return False
        if epoch < origin_epoch:
            return False
        if epoch == origin_epoch:
            return turn < origin_turn
        rollovers = self.__dict__.get("_drink_turn_cap_carryover_rollovers")
        if isinstance(rule_id, str) and isinstance(rollovers, dict) and type(rollovers.get(rule_id)) is int:
            origin_rollover = rollovers[rule_id]
        else:
            origin_rollover = origin_epoch
        return (
            turn <= origin_turn
            or int(getattr(self, "_rollover_epoch", 0) or 0) > origin_rollover
        )

    def _drink_rule_battle_limit_reached(self, name: str, rule: dict) -> bool:
        """检查规则与瓶级本场/一战总上限（独立于临时 _active_drink_turn_limits）。"""
        if name in self._drink_disabled_names or name in self._drink_absent_names:
            return True
        if not self._rule_enabled_for_current_battle(
            rule.get("first_battle_enabled", True),
            rule.get("second_battle_enabled", True),
        ):
            return True
        if self.hif_battle_number == 2:
            return name in self._drink_second_battle_disabled
        if self.hif_battle_number is None and name in self._drink_second_battle_disabled:
            return True
        policy = self._drink_first_battle_policy
        if not self._drink_first_battle_enabled.get(name, policy["enabled"]):
            return True
        total = policy["max_uses"]
        used_total = sum(self._drink_used_counts.values())
        if total >= 0 and used_total >= total:
            return True
        used_name = self._drink_used_counts.get(name, 0)
        bottle_limit = self._drink_first_battle_limits.get(name, policy["unconfigured_max_uses"])
        if bottle_limit >= 0 and used_name >= bottle_limit:
            return True
        rule_limit = rule.get("first_battle_max_uses", -1)
        return (
            isinstance(rule_limit, int)
            and not isinstance(rule_limit, bool)
            and rule_limit >= 0
            and used_name >= rule_limit
        )

    def _clear_drink_timing_carryover(self, name: str, *, keep_rule_ids: Optional[set[str]] = None) -> None:
        carry = self._drink_turn_cap_carryover_map()
        rollovers = self._drink_turn_cap_carryover_rollovers_map()
        if not carry and not rollovers:
            return
        keep = keep_rule_ids or set()
        for rule in (getattr(self, "_drink_timing_rules", None) or {}).get(name, ()):
            rid = str(rule.get("id") or name)
            if rid not in keep:
                carry.pop(rid, None)
                rollovers.pop(rid, None)

    def _clear_drink_hud_carryover(self, name: str, *, keep_rule_ids: Optional[set[str]] = None) -> None:
        carry = self._drink_turn_cap_carryover_map()
        rollovers = self._drink_turn_cap_carryover_rollovers_map()
        if not carry and not rollovers:
            return
        keep = keep_rule_ids or set()
        for rule in getattr(self, "_drink_hud_rules", None) or ():
            if isinstance(rule, dict) and rule.get("name") == name:
                rid = rule.get("id")
                if isinstance(rid, str) and rid and rid not in keep:
                    carry.pop(rid, None)
                    rollovers.pop(rid, None)

    def _export_battle_drink_session(self) -> dict:
        """导出本场战斗饮料计数与防重状态，供任务级会话缓存跨宽限/跨日重入保持。"""
        turn_key = getattr(self, "_drink_rule_turn_key", None)
        return {
            "drink_used_counts": dict(getattr(self, "_drink_used_counts", None) or {}),
            "drink_attempted_triggers": set(getattr(self, "_drink_attempted_triggers", None) or ()),
            "drink_hud_attempted": set(getattr(self, "_drink_hud_attempted", None) or ()),
            "drink_absent_names": set(getattr(self, "_drink_absent_names", None) or ()),
            "drink_rule_turn_key": list(turn_key) if isinstance(turn_key, tuple) else None,
            "drink_rule_turn_uses": dict(getattr(self, "_drink_rule_turn_uses", None) or {}),
            "drink_turn_cap_carryover": {
                str(rid): [val[0], val[1]]
                for rid, val in (getattr(self, "_drink_turn_cap_carryover", None) or {}).items()
                if isinstance(rid, str) and rid
                and isinstance(val, (tuple, list)) and len(val) == 2
                and type(val[0]) is int and type(val[1]) is int
            },
            "drink_turn_cap_carryover_rollovers": {
                str(rid): val
                for rid, val in (getattr(self, "_drink_turn_cap_carryover_rollovers", None) or {}).items()
                if isinstance(rid, str) and rid and type(val) is int and val >= 0
            },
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
        raw_rtk = session.get("drink_rule_turn_key")
        if isinstance(raw_rtk, (list, tuple)) and len(raw_rtk) == 2:
            self._drink_rule_turn_key = (raw_rtk[0], raw_rtk[1])
        raw_rtu = session.get("drink_rule_turn_uses")
        if isinstance(raw_rtu, dict):
            self._drink_rule_turn_uses = {
                str(rid): int(cnt)
                for rid, cnt in raw_rtu.items()
                if isinstance(rid, str) and rid and type(cnt) is int and cnt > 0
            }
        raw_carry = session.get("drink_turn_cap_carryover")
        if raw_carry is None:
            raw_carry = session.get("_drink_turn_cap_carryover")
        if isinstance(raw_carry, dict):
            self._drink_turn_cap_carryover = {
                str(rid): (val[0], val[1])
                for rid, val in raw_carry.items()
                if isinstance(rid, str) and rid
                and isinstance(val, (list, tuple)) and len(val) == 2
                and type(val[0]) is int and type(val[1]) is int
            }
        raw_rollovers = session.get("drink_turn_cap_carryover_rollovers")
        if raw_rollovers is None:
            raw_rollovers = session.get("_drink_turn_cap_carryover_rollovers")
        if isinstance(raw_rollovers, dict):
            self._drink_turn_cap_carryover_rollovers = {
                str(rid): val
                for rid, val in raw_rollovers.items()
                if isinstance(rid, str) and rid and type(val) is int and val >= 0
            }

    def _validate_drink_hud_conditions(self, conds) -> list[str]:
        validator = getattr(self, "_validate_hud_conditions", None)
        if callable(validator):
            return validator(conds)
        return hud_vision.validate_hud_conditions(conds)

    def _evaluate_drink_hud_conditions(self, conds, snapshot, *, mode: str = "all") -> bool:
        evaluator = getattr(self, "_evaluate_hud_conditions", None)
        if callable(evaluator):
            return evaluator(conds, snapshot, mode=mode)
        snap = snapshot if isinstance(snapshot, hud_vision.BattleHudSnapshot) else hud_vision.BattleHudSnapshot.from_dict(snapshot)
        return hud_vision.evaluate_conditions(conds, snap, mode=mode)

    def _resolve_current_hand_cards(self, identified=None) -> Optional[list[dict]]:
        if identified is not None:
            return list(identified) if isinstance(identified, (list, tuple)) else None
        cur_key = (self._current_turn_epoch(), getattr(self, "_last_turn_count", None))
        last_hand = getattr(self, "_last_identified_hand", None)
        last_turn = getattr(self, "_last_identified_hand_turn", None)
        if isinstance(last_hand, (list, tuple)) and (last_turn is None or last_turn == cur_key):
            return list(last_hand)
        pending = getattr(self, "_pending_card_hand", None)
        if isinstance(pending, (list, tuple)):
            cards = []
            for item in pending:
                if isinstance(item, dict):
                    cards.append(item)
                elif isinstance(item, (list, tuple)) and len(item) >= 4:
                    cards.append({
                        "key": item[0],
                        "upgraded": item[1],
                        "customized": item[2],
                        "custom_count": item[3],
                    })
            return cards
        return None

    @staticmethod
    def _playable_hand_cards(hand_cards: list[dict]) -> list[dict]:
        return [
            card for card in hand_cards
            if isinstance(card, dict)
            and card.get("playable") is not False
            and card.get("yolo_label") != "useless"
        ]

    def _hand_preconditions_met(
        self,
        rule: dict,
        hand_cards: Optional[list[dict]],
        *,
        context: Optional[Context] = None,
        image=None,
        full_hand_info: Optional[tuple[set[str], bool]] = None,
    ) -> bool:
        req_ids = set(rule.get("hand_contains_card_ids") or ())
        req_names = set(rule.get("hand_contains_card_names") or ())
        excl_ids = set(rule.get("hand_excludes_card_ids") or ())
        excl_names = set(rule.get("hand_excludes_card_names") or ())
        min_playable = rule.get("min_playable_cards")
        if not req_ids and not req_names and not excl_ids and not excl_names and min_playable is None:
            return True
        if hand_cards is None:
            return False
        playable = self._playable_hand_cards(hand_cards)
        if isinstance(min_playable, int) and not isinstance(min_playable, bool) and min_playable >= 1:
            if len(playable) < min_playable:
                return False
        id_map = getattr(self, "_card_id_to_key", None) or {}
        id_lookup = getattr(self, "_card_id_from_key", None)
        if req_ids or req_names:
            expanded_names = set(req_names)
            for cid in req_ids:
                mapped = id_map.get(cid)
                if mapped:
                    expanded_names.add(mapped)
            matched = False
            for card in playable:
                cid = card.get("card_id")
                key = card.get("key")
                if type(cid) is int and cid in req_ids:
                    matched = True
                    break
                if key and key in expanded_names:
                    matched = True
                    break
                if key and req_ids and callable(id_lookup) and id_lookup(key) in req_ids:
                    matched = True
                    break
            if not matched:
                return False
        if excl_ids or excl_names:
            if full_hand_info is not None:
                full_keys, has_unknown = full_hand_info
            else:
                identify_fn = getattr(self, "_identify_full_hand_keys", None)
                if callable(identify_fn):
                    try:
                        full_keys, has_unknown = identify_fn(
                            context, image, hand_cards, force_scan_useless=True,
                        )
                    except TypeError:
                        full_keys, has_unknown = identify_fn(context, image, hand_cards)
                else:
                    full_keys = {c.get("key") for c in hand_cards if isinstance(c, dict) and c.get("key")}
                    has_unknown = any(
                        not (isinstance(c, dict) and c.get("key")) for c in hand_cards
                    ) or bool(getattr(self, "_last_useless_boxes", ()))
            if has_unknown:
                return False
            expanded_excl = set(excl_names)
            for cid in excl_ids:
                mapped = id_map.get(cid)
                if mapped:
                    expanded_excl.add(mapped)
            card_name_fn = getattr(self, "_hif_card_name", None)
            excl_bases = {
                card_name_fn(name) if callable(card_name_fn) else str(name).rstrip("+")
                for name in expanded_excl
                if isinstance(name, str) and name
            }
            for card in hand_cards:
                if isinstance(card, dict) and type(card.get("card_id")) is int and card["card_id"] in excl_ids:
                    return False
            for key in full_keys:
                if not isinstance(key, str) or not key:
                    return False
                if key in expanded_excl:
                    return False
                base = card_name_fn(key) if callable(card_name_fn) else key.rstrip("+")
                if base and base in excl_bases:
                    return False
                if excl_ids and callable(id_lookup) and id_lookup(key) in excl_ids:
                    return False
        return True

    def _first_battle_drink_blocked(self, name: str) -> bool:
        policy = getattr(self, "_drink_first_battle_policy", None) or {
            "enabled": True, "max_uses": -1, "unconfigured_max_uses": -1,
        }
        if not self._drink_first_battle_enabled.get(name, policy.get("enabled", True)):
            return True
        total = policy.get("max_uses", -1)
        limit = self._drink_first_battle_limits.get(name, policy.get("unconfigured_max_uses", -1))
        return bool(
            (total >= 0 and sum(self._drink_used_counts.values()) >= total)
            or (limit >= 0 and self._drink_used_counts.get(name, 0) >= limit)
        )

    def _drinks_unavailable_for_battle(self) -> bool:
        """检查饮料栏是否不可用；仅因上一场次 1→0 清空置位且已切换至不同场次时解除，配置损坏保持 Fail-Closed。"""
        empty_battle = getattr(self, "_drinks_empty_battle_number", None)
        if self._drinks_unavailable and empty_battle is not None and self.hif_battle_number != empty_battle:
            self._drinks_unavailable = False
            self._drinks_empty_battle_number = None
        return bool(self._drinks_unavailable)

    def _is_any_drink_held_zero_click(
        self,
        image,
        drink_names,
        *,
        is_first_battle: bool = False,
    ) -> bool:
        """零点击确认目标饮料至少 1 瓶在栏（复用 FastHudReader 缓存，碰撞对/未确证严格 Fail-Safe 返 False）。"""
        if self._drinks_unavailable_for_battle() or not drink_names:
            return False
        wanted: set[str] = set()
        for raw in drink_names:
            if not isinstance(raw, str) or not raw.strip():
                continue
            name = raw.strip()
            if name in self._drink_disabled_names or name in self._drink_absent_names:
                continue
            if self._battle_drink_limit_reached(name):
                continue
            if is_first_battle and self._first_battle_drink_blocked(name):
                continue
            wanted.add(name)
        if not wanted:
            return False
        bv = self._battle_vision()
        if not bv._is_bgr_image(image):
            return False
        dv = self._drink_vision_module()
        if dv is None:
            return False

        min_score = float(getattr(dv, "BAR_COUNT_MIN_SCORE", 0.80))
        min_margin = float(getattr(dv, "BAR_COUNT_MIN_MARGIN", 0.08))
        collision_names = {
            n for pair in (getattr(dv, "HIGH_COLLISION_PAIRS", None) or ()) for n in pair
        }
        wanted = {n for n in wanted if n not in collision_names}
        if not wanted:
            return False

        if self.__dict__.get("_drink_vision") is None:
            slots = None
            cached_hud = self.__dict__.get("_last_fast_hud_state")
            if isinstance(cached_hud, tuple) and len(cached_hud) == 2 and cached_hud[0] == id(image):
                slots = getattr(cached_hud[1], "drink_slots", None)
            elif cached_hud is not None and not isinstance(cached_hud, tuple):
                slots = getattr(cached_hud, "drink_slots", None)
            if not slots:
                engine = self.__dict__.get("_battle_perception_engine")
                hud_reader = getattr(engine, "hud_reader", None) if engine is not None else None
                scanner = getattr(hud_reader, "scan_drink_slots", None)
                if callable(scanner):
                    try:
                        slots = scanner(image)
                    except Exception:  # pylint: disable=broad-except
                        slots = None
            if slots:
                any_occupied = False
                all_confirmed_non_wanted = True
                for slot in slots:
                    if not isinstance(slot, dict) or not slot.get("occupied"):
                        continue
                    any_occupied = True
                    mname = slot.get("matched_name")
                    try:
                        score = float(slot.get("score") or 0.0)
                        margin = float(slot.get("margin") or 0.0)
                    except (TypeError, ValueError):
                        all_confirmed_non_wanted = False
                        continue
                    if (
                        not isinstance(mname, str)
                        or not mname
                        or mname in collision_names
                        or slot.get("collision_ambiguous")
                        or score < min_score
                        or margin < min_margin
                    ):
                        all_confirmed_non_wanted = False
                        continue
                    if mname in wanted:
                        return True
                if not any_occupied or (all_confirmed_non_wanted and self.AOJIRU_NAME not in wanted):
                    return False

        counter_fn = getattr(dv, "count_held_bar_drinks", None)
        if not callable(counter_fn):
            return False
        slot_y = getattr(dv, "BATTLE_BAR_SLOT_Y", self.DRINK_SLOT_BOX_Y)
        templates = self._get_drink_vision_templates()
        try:
            if templates is not None:
                counts, _unknown = counter_fn(image, slot_y=slot_y, templates=templates)
            else:
                counts, _unknown = counter_fn(image, slot_y=slot_y)
        except TypeError:
            try:
                counts, _unknown = counter_fn(image, slot_y=slot_y)
            except Exception as exc:  # pylint: disable=broad-except
                logger.debug(f"HIF本战饮料: 零点击持饮检查异常: {exc!r}")
                return False
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF本战饮料: 零点击持饮检查异常: {exc!r}")
            return False
        if not hasattr(counts, "get"):
            return False
        return any(int(counts.get(name, 0) or 0) >= 1 for name in wanted)

    def _consume_pull_source_drink(
        self,
        context: Context,
        image,
        seq_id: str,
        source_name: str,
        drink_names,
        *,
        is_first_battle: bool = False,
    ) -> tuple[bool, Optional[bool]]:
        """编排反向检索用饮入口：按 source_name 检索选卡，返回 (consumed, self._last_move_target_found)。"""
        _ = image
        if self._drinks_unavailable_for_battle() or not source_name or not drink_names:
            return False, None
        eligible: list[str] = []
        for raw in drink_names:
            if not isinstance(raw, str) or not raw.strip():
                continue
            name = raw.strip()
            if name in self._drink_disabled_names or name in self._drink_absent_names:
                continue
            if self._battle_drink_limit_reached(name):
                continue
            if is_first_battle and self._first_battle_drink_blocked(name):
                continue
            if name not in eligible:
                eligible.append(name)
        if not eligible:
            return False, None
        prev_targets = self._followup_move_targets
        prev_label = getattr(self, "_followup_move_label", None)
        self._last_move_target_found = None
        self._last_move_cards_handled = False
        self._followup_move_targets = [source_name]
        self._followup_move_label = "HIF出牌编排选卡"
        label = f"HIF出牌编排「{source_name}」缺起始卡用饮"
        _log_debug(f"HIF出牌编排详情: 缺起始卡用饮(seq={seq_id or source_name}, source={source_name}, drinks={eligible})")
        try:
            consumed = bool(
                self._consume_battle_drinks(
                    context,
                    eligible,
                    label,
                    max_uses=1,
                    remember_absent=True,
                )
            )
        finally:
            self._followup_move_targets = prev_targets
            self._followup_move_label = prev_label
        if not consumed:
            return False, None
        return True, getattr(self, "_last_move_target_found", None)

    def _record_pending_drink_used(self, name: Optional[str]) -> bool:
        """宽限认定待确认用饮已离页生效时补记消耗计数、规则单回合计数、续喝标记与待提交去重键。"""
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
        meta = self.__dict__.pop("_pending_drink_turn_meta", None)
        kind = None
        key = None
        if isinstance(pending_dedup, tuple) and len(pending_dedup) == 2:
            kind, key = pending_dedup
        elif isinstance(pending_dedup, tuple) and len(pending_dedup) == 3:
            kind, key, extra_meta = pending_dedup
            if meta is None and isinstance(extra_meta, dict):
                meta = extra_meta
        if not isinstance(meta, dict):
            if kind == "timing" and isinstance(key, tuple) and len(key) in (2, 3):
                self.__dict__.setdefault("_drink_attempted_triggers", set()).add(key)
            elif kind == "hud" and isinstance(key, tuple) and len(key) in (2, 3):
                self.__dict__.setdefault("_drink_hud_attempted", set()).add(key)
            return True

        meta_epoch = meta.get("epoch")
        if type(meta_epoch) is not int:
            meta_epoch = self._current_turn_epoch()
        meta_rollover = meta.get("rollover_epoch")
        if type(meta_rollover) is not int:
            meta_rollover = int(getattr(self, "_rollover_epoch", 0) or 0)
        meta_turn = meta.get("turn")
        expected_after = meta.get("expected_after_count")

        if kind == "timing" and isinstance(key, tuple) and len(key) in (2, 3):
            triggers = self.__dict__.setdefault("_drink_attempted_triggers", set())
            triggers.add(key)
            if not meta.get("first_turn"):
                for rule_turn in meta.get("matched_turns") or ():
                    if type(rule_turn) is int:
                        triggers.add((meta_epoch, "remaining_turn", rule_turn))
            if type(meta_turn) is int:
                turn_uses_map = self._sync_drink_rule_turn_uses(meta_turn, epoch=meta_epoch)
                rule_ids_for_name = (meta.get("turn_rule_ids") or {}).get(drink_name) or ()
                for rid, rcap in rule_ids_for_name:
                    if rcap is None or int(turn_uses_map.get(rid, 0) or 0) < rcap:
                        self._record_drink_rule_turn_use(rid, meta_turn, epoch=meta_epoch)
                if expected_after == 0 or self._drinks_unavailable_for_battle():
                    self._clear_all_drink_turn_cap_carryover()
                else:
                    matched_rules = (meta.get("matched_rules") or {}).get(drink_name) or ()
                    was_capped = drink_name in (meta.get("turn_caps") or {})
                    was_regular = drink_name in (meta.get("regular_drinks") or ())
                    hit_cap_rules = [
                        r for r in matched_rules
                        if type(r.get("max_uses_per_turn")) is int
                        and r["max_uses_per_turn"] >= 1
                        and int(turn_uses_map.get(str(r.get("id") or drink_name), 0) or 0) >= r["max_uses_per_turn"]
                    ]
                    capped_rules = [
                        r for r in matched_rules
                        if type(r.get("max_uses_per_turn")) is int and r["max_uses_per_turn"] >= 1
                    ]
                    target_rules = hit_cap_rules or capped_rules
                    if was_capped and target_rules:
                        active_rule = max(target_rules, key=lambda r: int(r["max_uses_per_turn"]))
                        active_rid = str(active_rule.get("id") or drink_name)
                        if not self._drink_rule_battle_limit_reached(drink_name, active_rule):
                            self._clear_drink_timing_carryover(drink_name, keep_rule_ids={active_rid})
                            self._set_drink_turn_cap_carryover(
                                active_rid, meta_epoch, meta_turn, rollover_epoch=meta_rollover,
                            )
                        else:
                            self._clear_drink_timing_carryover(drink_name)
                    elif was_regular and not was_capped:
                        self._clear_drink_timing_carryover(drink_name)
        elif kind == "hud" and isinstance(key, tuple) and len(key) in (2, 3):
            rule_id = meta.get("rule_id")
            max_per_turn = meta.get("max_uses_per_turn")
            has_turn_cap = type(max_per_turn) is int and max_per_turn >= 1
            used_this_turn = 0
            if isinstance(rule_id, str) and rule_id and type(meta_turn) is int:
                self._record_drink_rule_turn_use(rule_id, meta_turn, epoch=meta_epoch)
                turn_uses_map = self._sync_drink_rule_turn_uses(meta_turn, epoch=meta_epoch)
                used_this_turn = int(turn_uses_map.get(rule_id, 0) or 0)
            if has_turn_cap and used_this_turn >= max_per_turn:
                self.__dict__.setdefault("_drink_hud_attempted", set()).add(key)
            if expected_after == 0 or self._drinks_unavailable_for_battle():
                self._clear_all_drink_turn_cap_carryover()
            else:
                if meta.get("is_regular"):
                    self._clear_drink_hud_carryover(drink_name, keep_rule_ids={rule_id} if rule_id else None)
                trigger = meta.get("trigger", "hud_condition")
                is_timed_hud_capped = (
                    has_turn_cap
                    and isinstance(rule_id, str)
                    and bool(rule_id)
                    and type(meta_turn) is int
                    and trigger in ("remaining_turn", "first_turn")
                    and (trigger != "remaining_turn" or meta.get("rule_turn") is not None)
                )
                if is_timed_hud_capped:
                    rule_stub = {
                        "first_battle_enabled": meta.get("first_battle_enabled", True),
                        "second_battle_enabled": meta.get("second_battle_enabled", True),
                        "first_battle_max_uses": meta.get("first_battle_max_uses", -1),
                    }
                    if used_this_turn >= max_per_turn:
                        if not self._drink_rule_battle_limit_reached(drink_name, rule_stub):
                            self._clear_drink_hud_carryover(drink_name, keep_rule_ids={rule_id})
                            self._set_drink_turn_cap_carryover(
                                rule_id, meta_epoch, meta_turn, rollover_epoch=meta_rollover,
                            )
                        else:
                            self._clear_drink_hud_carryover(drink_name)
                    elif self._drink_rule_battle_limit_reached(drink_name, rule_stub):
                        self._clear_drink_hud_carryover(drink_name)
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
        if hasattr(self, "_sequence_custom_filter") and hasattr(self, "_card_matches_custom_filter"):
            source_filter = self._sequence_custom_filter(key, "source")
            if source_filter != "any":
                chosen = getattr(self, "_last_decided_card", None)
                if chosen is not None and not self._card_matches_custom_filter(chosen, source_filter):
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
            prev_label = getattr(self, "_followup_move_label", None)
            self._followup_move_targets = list(move_targets) if move_targets else None
            self._followup_move_label = "HIF出牌编排选卡" if move_targets else prev_label
            self._last_drink_consume_completed = None
            try:
                if self._consume_battle_drinks(context, [name], label, max_uses=1, remember_absent=True):
                    used = True
                elif self._last_drink_consume_completed is False:
                    any_incomplete = True
            finally:
                self._followup_move_targets = None
                self._followup_move_label = prev_label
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
        chosen_card = getattr(self, "_last_decided_card", None)
        if not (isinstance(chosen_card, dict) and chosen_card.get("key") == decision.get("key")):
            chosen_card = decision
        card_label = self._card_label(
            decision.get("key"),
            chosen_card.get("upgraded"),
            chosen_card.get("customized"),
            chosen_card.get("custom_count"),
        )
        logger.info(f"{plan['label']}: 前置饮料已用，锁定「{card_label}」，重新确认手牌位置后打出")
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
            logger.info(f"{pending['label']}: 打出后已离开原回合，跳过后置饮料，不补喝")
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
        used = self._consume_sequence_drinks(context, names, f'HIF出牌编排「{state.active}」缺后续卡用饮', rule['targets'])
        if used or self._last_drink_consume_completed is not False:
            state.waiting_attempted = True
        if used:
            self._reset_hif_recognition()
        return used

    def _recover_paired_drink(self, context, *, reason: str = "timeout") -> None:
        """前置饮料已确认用过；先确认处于战斗或结算安全页，战斗结束静默清理，超时则告警并放弃本次锁定。"""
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
        key = (self._paired_card or {}).get('key')
        if context is None or not common._hif_observe_result(context, safe):
            self._abort_drink_flow(
                context,
                f"HIF出牌编排: 前置饮料已用但未能打出「{key}」，且无法确认当前处于战斗或结算界面",
            )
        if reason == "battle_end":
            _log_debug(f"HIF出牌编排: 本战已结束，清理未打出的前置锁定卡「{key}」")
            self._paired_card = self._paired_deadline = None
            self._paired_unusable_count = 0
            return
        logger.warning(
            f"HIF出牌编排: 前置饮料已用但「{key}」等待{self.TIME_OUT:.0f}秒仍未能打出，取消锁定（本场这张卡不再使用前置饮料）"
        )
        self._paired_card = self._paired_deadline = None
        self._paired_unusable_count = 0
        if key:
            self._sequence_before_failed.add(key)

    def _release_unusable_paired_card(self, results: list, image=None) -> None:
        if self._paired_card is None:
            self._paired_unusable_count = 0
            return
        bv = self._battle_vision()
        valid_fn = getattr(self, "_hif_valid_hand_result", None)
        if image is not None and hasattr(self, "_hif_partition_useless"):
            true_useless, _, rescued_ids = self._hif_partition_useless(results, image)
        else:
            true_useless = [
                r for r in results or ()
                if getattr(r, "label", None) == "useless"
                and (valid_fn(r) if callable(valid_fn) else True)
            ]
            rescued_ids = set()
        strong_useless = [
            r for r in true_useless
            if getattr(r, "score", 0) >= getattr(self, "HIF_USELESS_SUPPRESS_MIN_SCORE", 0.80)
        ]
        suppress_fn = getattr(self, "_hif_suppressed_by_useless", None)
        hand_entries = []
        for result in results or ():
            label = getattr(result, "label", None)
            if label not in ('cards', 'suggestions', 'useless'):
                continue
            if callable(valid_fn):
                if not valid_fn(result):
                    continue
            else:
                box = common.coerce_box4(getattr(result, "box", None), require_positive=True)
                if not (
                    box is not None and getattr(result, "score", 0) >= 0.5
                    and self._in_range(box) and 0 <= box[0] < 720 and box[2] >= 90
                    and 180 <= box[3] <= 330 and box[1] + box[3] <= 1170
                ):
                    continue
            score = getattr(result, "score", 0)
            trimmed = bv.trim_overwide_hand_box(result.box, score)
            if label != 'useless' and callable(suppress_fn) and suppress_fn(trimmed, score, strong_useless):
                continue
            hand_entries.append((result, trimmed))
        # 抽牌/换手前置饮料使原手牌移位或新增可出牌时，绝不凭用饮前旧框误解锁并诱发二次用饮。
        pre_boxes = self._paired_card.get("hand_boxes")
        if pre_boxes:
            unique_slots = []
            for res, tbox in sorted(hand_entries, key=lambda item: item[1][2] * item[1][3], reverse=True):
                if not any(self._hif_duplicate_box(tbox, other_box) for _, other_box in unique_slots):
                    unique_slots.append((res, tbox))
            tol = getattr(self, "CARD_HAND_X_TOLERANCE", 30)
            used_indices = set()
            for old in pre_boxes:
                old_cx = old[0] + old[2] // 2
                candidates = [
                    (abs((cur_box[0] + cur_box[2] // 2) - old_cx), idx)
                    for idx, (_, cur_box) in enumerate(unique_slots)
                    if idx not in used_indices and abs((cur_box[0] + cur_box[2] // 2) - old_cx) <= tol
                ]
                if not candidates:
                    self._paired_unusable_count = 0
                    return
                used_indices.add(min(candidates)[1])
            playable_slots = sum(
                1 for res, _ in unique_slots
                if res.label in ('cards', 'suggestions') or id(res) in rescued_ids
            )
            if playable_slots > max(0, len(pre_boxes) - 1):
                self._paired_unusable_count = 0
                return
        box = self._paired_card['box']
        matches = [res for res, tbox in hand_entries if self._hif_duplicate_box(tbox, box)]
        unusable = bool(matches) and all(
            result.label == 'useless' and id(result) not in rescued_ids for result in matches
        )
        self._paired_unusable_count = self._paired_unusable_count + 1 if unusable else 0
        if self._paired_unusable_count >= 2:
            key = self._paired_card.get('key')
            logger.info(f"HIF出牌编排: 确认「{key}」当前不可打出，取消锁定并重新选牌（本场这张卡不再重复使用前置饮料）")
            self._paired_card = None
            self._paired_deadline = None
            self._paired_unusable_count = 0
            if key:
                self._sequence_before_failed.add(key)

    @staticmethod
    def _describe_drink_timing(mode: str, turn=None) -> str:
        """日志用的饮料时机文字（与前台面板术语对齐）。"""
        return {
            "first_turn": "每场第1回合",
            "never": "不自动使用",
            "combo_only": "只在出牌编排中使用",
            "hud_condition": "按战斗条件触发",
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
        if conds is None:
            conds = []
        if not isinstance(conds, list):
            return False
        id_map = card_id_to_key if card_id_to_key is not None else (getattr(self, "_card_id_to_key", None) or {})
        raw_hand_ids = rule.get("hand_contains_card_ids")
        if raw_hand_ids is None:
            hand_ids: list[int] = []
        elif isinstance(raw_hand_ids, list) and all(type(cid) is int and cid > 0 for cid in raw_hand_ids):
            hand_ids = list(dict.fromkeys(raw_hand_ids))
        else:
            logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「手牌包含」配置无效，已忽略")
            _log_debug(f"HIF条件用饮详情: 规则={rule.get('id', name)} hand_contains_card_ids={raw_hand_ids!r}")
            return False
        hand_names: list[str] = []
        raw_hand_names = rule.get("hand_contains_card_names") or []
        if isinstance(raw_hand_names, list):
            hand_names.extend(item for item in raw_hand_names if isinstance(item, str) and item.strip())
        for cid in hand_ids:
            mapped = id_map.get(cid)
            if mapped and mapped not in hand_names:
                hand_names.append(mapped)
        raw_excl_ids = rule.get("hand_excludes_card_ids")
        if raw_excl_ids is None:
            excl_ids: list[int] = []
        elif isinstance(raw_excl_ids, list) and all(type(cid) is int and cid > 0 for cid in raw_excl_ids):
            excl_ids = list(dict.fromkeys(raw_excl_ids))
        else:
            logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「手牌不含」配置无效，已忽略")
            _log_debug(f"HIF条件用饮详情: 规则={rule.get('id', name)} hand_excludes_card_ids={raw_excl_ids!r}")
            return False
        excl_names: list[str] = []
        raw_excl_names = rule.get("hand_excludes_card_names") or []
        if isinstance(raw_excl_names, list):
            excl_names.extend(item for item in raw_excl_names if isinstance(item, str) and item.strip())
        for cid in excl_ids:
            mapped = id_map.get(cid)
            if mapped and mapped not in excl_names:
                excl_names.append(mapped)
        make_hand_room = rule.get("make_hand_room", False)
        if not isinstance(make_hand_room, bool):
            logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「满5张先腾空位」配置无效，已忽略")
            _log_debug(f"HIF条件用饮详情: 规则={rule.get('id', name)} make_hand_room={make_hand_room!r}")
            return False
        min_playable = rule.get("min_playable_cards")
        if min_playable is not None and (type(min_playable) is not int or min_playable < 1):
            logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「最少可出牌数」配置无效，已忽略")
            _log_debug(f"HIF条件用饮详情: 规则={rule.get('id', name)} min_playable_cards={min_playable!r}")
            return False
        has_hand_precond = bool(hand_ids or hand_names or excl_ids or excl_names or min_playable is not None)
        if not conds and not has_hand_precond:
            return False
        if conds:
            errors = self._validate_drink_hud_conditions(conds)
            if errors:
                logger.warning(f"HIF本战饮料: 饮料「{name}」规则的战斗条件无效，已忽略（{'；'.join(errors)}）")
                return False
        trigger = rule.get("trigger", "hud_condition")
        if trigger not in ("hud_condition", "any_turn", "first_turn", "remaining_turn"):
            logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「触发时机」配置无效，已忽略")
            _log_debug(f"HIF条件用饮详情: 规则={rule.get('id', name)} trigger={trigger!r}")
            return False
        turn = rule.get("turn")
        if trigger == "remaining_turn":
            has_turn_cond = any(isinstance(c, dict) and c.get("metric") == "remaining_turns" for c in conds)
            if turn is None:
                if not has_turn_cond:
                    logger.warning(f"HIF本战饮料: 饮料「{name}」规则缺少触发回合或剩余回合条件，已忽略")
                    return False
            elif not isinstance(turn, int) or isinstance(turn, bool) or not 1 <= turn <= 99:
                logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「触发回合」配置无效，已忽略")
                _log_debug(f"HIF条件用饮详情: 规则={rule.get('id', name)} turn={turn!r}")
                return False
        first_enabled = rule.get("first_battle_enabled", True)
        second_enabled = rule.get("second_battle_enabled", True)
        if not isinstance(first_enabled, bool) or not isinstance(second_enabled, bool):
            logger.warning(f"HIF本战饮料: 饮料「{name}」规则的本战1/2开关配置无效，已忽略")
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
        if isinstance(raw_ids, list) and id_map:
            for cid in raw_ids:
                if isinstance(cid, int) and not isinstance(cid, bool) and cid in id_map:
                    key = id_map[cid]
                    if key not in retrieve_names:
                        retrieve_names.append(key)
        limit = rule.get("first_battle_max_uses", -1)
        if not self._valid_drink_use_limit(limit):
            limit = -1
        raw_mut = rule.get("max_uses_per_turn")
        if raw_mut is None:
            max_uses_per_turn = None
        elif type(raw_mut) is int and raw_mut >= 1:
            max_uses_per_turn = raw_mut
        else:
            logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「单回合最多」配置无效，已忽略")
            _log_debug(f"HIF条件用饮详情: 规则={rule.get('id', name)} max_uses_per_turn={raw_mut!r}")
            return False
        rules = self.__dict__.setdefault("_drink_hud_rules", [])
        rules.append({
            "id": rule_id.strip(),
            "name": name.strip(),
            "trigger": trigger,
            "turn": turn if trigger == "remaining_turn" else None,
            "conditions": list(conds),
            "retrieve_card_names": retrieve_names,
            "hand_contains_card_ids": hand_ids,
            "hand_contains_card_names": hand_names,
            "hand_excludes_card_ids": excl_ids,
            "hand_excludes_card_names": excl_names,
            "make_hand_room": make_hand_room,
            "min_playable_cards": min_playable,
            "first_battle_enabled": first_enabled,
            "second_battle_enabled": second_enabled,
            "first_battle_max_uses": limit,
            "max_uses_per_turn": max_uses_per_turn,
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
                raise ValueError(f"{self.profession}本战1饮料配置无效")
            self._drink_first_battle_policy.update(fbp)

        if "default_timing" in drinks_cfg:
            dt = drinks_cfg["default_timing"]
            if not self._valid_battle_drink_timing(dt, allow_never=True):
                raise ValueError(f"{self.profession}未指定饮料使用时机无效")
            self._drink_default_timing = dict(dt)

        raw_rules = drinks_cfg.get("battle_rules") or []
        if not isinstance(raw_rules, list):
            raise ValueError("本战饮料规则列表格式无效")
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
                    logger.warning(f"HIF本战饮料: 饮料「{name}」规则的本战1/2开关无效，跳过该条")
                    _log_debug(f"HIF本战饮料详情: 规则={rule.get('id', name)} first={first_en!r} second={second_en!r}")
                    continue
                limit = rule.get("first_battle_max_uses", -1)
                if not self._valid_drink_use_limit(limit):
                    logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「本战1单种上限」无效，跳过该条")
                    _log_debug(f"HIF本战饮料详情: 规则={rule.get('id', name)} first_battle_max_uses={limit!r}")
                    continue
                raw_mut = rule.get("max_uses_per_turn")
                if raw_mut is None:
                    max_uses_per_turn = None
                elif type(raw_mut) is int and raw_mut >= 1:
                    max_uses_per_turn = raw_mut
                else:
                    logger.warning(f"HIF本战饮料: 饮料「{name}」规则的「单回合最多」配置无效，跳过该条")
                    _log_debug(f"HIF本战饮料详情: 规则={rule.get('id', name)} max_uses_per_turn={raw_mut!r}")
                    continue
                if not first_en and not second_en:
                    first_flags.append(False)
                    second_flags.append(False)
                    continue
                conds = rule.get("conditions") or []
                trigger = rule.get("trigger")
                turn_val = rule.get("turn")
                has_hand_precond = bool(
                    rule.get("hand_contains_card_ids")
                    or rule.get("hand_contains_card_names")
                    or rule.get("hand_excludes_card_ids")
                    or rule.get("hand_excludes_card_names")
                    or rule.get("min_playable_cards") is not None
                )
                if rule.get("follow_default") is True and not conds and not has_hand_precond:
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
                elif trigger == "hud_condition" and not conds and not has_hand_precond:
                    # 空 hud_condition 显式按 never 保留开关与限次，绝不跳过导致回落 default_timing。
                    timing_entry = {"mode": "never"}
                    self._drink_specific_timings.setdefault(name, {"mode": "never"})
                    accepted = True
                elif conds or has_hand_precond:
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
                raw_rule_id = rule.get("id")
                rule_id = (
                    raw_rule_id.strip()
                    if isinstance(raw_rule_id, str) and raw_rule_id.strip()
                    else f"timing_drink_{idx}_{name}"
                )
                timing_list.append({
                    **timing_entry,
                    "id": rule_id,
                    "first_battle_enabled": first_en,
                    "second_battle_enabled": second_en,
                    "first_battle_max_uses": limit,
                    "max_uses_per_turn": max_uses_per_turn,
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

    def _battle_drink_limit_reason(self, name: str) -> Optional[str]:
        """返回饮料被规则上限/场次开关拦截的具体中文原因；未受限返回 None。"""
        active_turn_caps = getattr(self, "_active_drink_turn_limits", None)
        if isinstance(active_turn_caps, dict) and name in active_turn_caps:
            rem_cap = active_turn_caps[name]
            if type(rem_cap) is int and rem_cap <= 0:
                return "已达到单回合最多上限，本回合保留"
        # 仅确认二战放开一战限制；场次未知时双边保守（同时遵守一战策略与二战禁用）。
        if self.hif_battle_number == 2:
            return "本战2已禁用，保留" if name in self._drink_second_battle_disabled else None
        if self.hif_battle_number is None and name in self._drink_second_battle_disabled:
            return "场次未确认且本战2已禁用，保守保留"
        policy = self._drink_first_battle_policy
        if not self._drink_first_battle_enabled.get(name, policy["enabled"]):
            return "本战1未启用，保留"
        total = policy["max_uses"]
        if total >= 0 and sum(self._drink_used_counts.values()) >= total:
            return "已达到本战1总使用上限，保留"
        limit = self._drink_first_battle_limits.get(name, policy["unconfigured_max_uses"])
        active_limits = getattr(self, "_active_drink_rule_limits", None)
        if active_limits and name in active_limits:
            rule_limit = active_limits[name]
            if rule_limit >= 0:
                limit = rule_limit if limit < 0 else min(limit, rule_limit)
        if limit >= 0 and self._drink_used_counts.get(name, 0) >= limit:
            return "已达到本战1单种上限，保留"
        return None

    def _battle_drink_limit_reached(self, name: str) -> bool:
        return self._battle_drink_limit_reason(name) is not None

    def _load_hif_battle_drink_policy(self) -> None:
        """加载当前职业的本战用饮规则；配置损坏时停止自动喝饮料。"""
        self._drink_id_to_name = {}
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
        self._drinks_empty_battle_number = None
        try:
            with open(common.HIF_DRINK_CATALOG_PATH, encoding="utf-8") as file:
                catalog = json.load(file)["drinks"]
            by_id = {item["id"]: item["name"] for item in catalog}
            self._drink_id_to_name = dict(by_id)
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
                    f"HIF本战饮料: 职业={self.profession}，已导入={len(self._drink_imported_names)}，"
                    f"不使用={len(self._drink_disabled_names)}，战斗条件规则={len(self._drink_hud_rules)}，"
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
                raise ValueError("本战1饮料配置结构无效")
            policy = policies.get(self.profession, {})
            if (not isinstance(policy, dict) or not isinstance(policy.get("enabled", True), bool)
                    or any(not self._valid_drink_use_limit(policy.get(key, -1))
                           for key in ("max_uses", "unconfigured_max_uses"))):
                raise ValueError(f"{self.profession}本战1饮料配置无效")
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
                    raise ValueError(f"{name}本战1使用上限无效")
                self._drink_first_battle_limits[name] = limit
                if "disabled" in entry and ("first_battle_enabled" not in entry or "second_battle_enabled" not in entry):
                    common._hif_note_incompatible("饮料")
                first = entry.get("first_battle_enabled", True)
                second = entry.get("second_battle_enabled", True)
                if not isinstance(first, bool) or not isinstance(second, bool):
                    raise ValueError(f"{name}本战1/2使用开关无效")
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
            self._drink_id_to_name = {}
            self._drink_catalog_by_key = {}
            self._drink_imported_names = []
            self._drink_specific_timings = {}
            self._drink_timing_rules = {}
            self._drink_disabled_names = set()
            self._drink_default_timing = {"mode": "never"}
            self._drinks_unavailable = True
            self._drinks_empty_battle_number = None
            self._drink_first_battle_policy = {"enabled": False, "max_uses": 0, "unconfigured_max_uses": 0}
            self._drink_first_battle_limits = {}
            self._drink_first_battle_enabled = {}
            self._drink_second_battle_disabled = set()
            self._drink_hud_rules = []
            logger.warning(f"HIF本战饮料: 配置读取失败，停止自动使用饮料（{exc}）")
            _log_debug(f"HIF本战饮料配置读取失败详情: {exc!r}")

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
                logger.warning(f"HIF本战饮料: 详情名称识别异常，稍后重试（{exc}）")
                _log_debug(f"HIF本战饮料详情: 名称识别异常 {exc!r}")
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
            elif score < self.DRINK_SLOT_WEAK_SCORE:
                states.append('low')
            elif self._confirm_weak_drink_slot(context, image, x):
                states.append('drink')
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
    def _merge_slot_evidence(seen: set, *, require_cup: bool = False) -> str:
        """任一帧命中且从未见空杯即有瓶；见空杯且从未命中即空槽；非严格模式只见低分亦为空槽；其余不确定。"""
        if 'drink' in seen:
            return 'unknown' if 'cup' in seen else 'drink'
        if 'cup' in seen or (not require_cup and seen == {'low'}):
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
            _log_debug(f"HIF本战饮料详情: 饮料栏四槽证据不足 {[sorted(s) for s in seen]}，不据此计数")
            return None
        except HifDrinkFlowError:
            raise
        except Exception as exc:  # pylint: disable=broad-except
            self._hif_log_changed(
                "drink_box_err",
                f"HIF本战饮料: 饮料栏识别异常，暂跳过本轮检查（{exc}）",
                level="warning",
            )
            _log_debug(f"HIF本战饮料详情: 饮料栏定位异常 {exc!r}")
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

    def _quick_prescreen_drink_bar(
        self, context: Context, wanted: set[str],
    ) -> tuple[str, Optional[list], Optional[tuple]]:
        """3.0s 前置等待前的轻量 1 帧空栏/视觉预筛快检：仅在亮 SKIP 且尾部空槽全由正空杯确认时才跳过延迟。"""
        if context.tasker.stopping:
            return "stopped", None, None
        bv = self._battle_vision()
        try:
            image = self._drink_screencap(context)
            if bv._is_bgr_image(image):
                if image.shape[:2] != (1280, 720) or not hud_vision._is_playable_skip_card_bright(image):
                    return "need_scan", None, None
            rings_reco = context.run_recognition("ProduceHIF__ProduceCheckDrinkButton", image)
            cups_reco = context.run_recognition("ProduceHIF__ProduceDrinkEmptySlot", image)
            boxes = self._dedup_drink_bar_boxes(
                rings_reco.filtered_results if rings_reco and rings_reco.hit else []
            )
            frame_states = self._drink_slot_states_from_recos(context, image, rings_reco, cups_reco)
        except HifDrinkFlowError:
            raise
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug(f"HIF本战饮料: 前置轻量预筛异常，回退完整流程: {exc!r}")
            return "need_scan", None, None

        # 单帧预筛严禁将无空杯支撑的 'low' 当作 'empty'，防止遮挡帧绕过 pre_delay 烧毁触发。
        merged = [self._merge_slot_evidence({state}, require_cup=True) for state in frame_states]
        slot_boxes = self._drink_slot_boxes(merged) if "unknown" not in merged else None
        if slot_boxes is None:
            return "need_scan", None, None
        if not slot_boxes:
            return "empty", [], (image, boxes, frame_states)
        if self._drink_vision_usable() and bv._is_bgr_image(image):
            slot_rarities = self._detect_battle_ring_rarities(context, image)
            all_skippable = True
            for box in slot_boxes:
                verdict = self._prescreen_battle_drink_slot(
                    context,
                    image,
                    box,
                    wanted,
                    rarity_hint=slot_rarities.get(box[0]),
                    rarity_checked=True,
                )
                if not (verdict and verdict.get("can_skip")):
                    all_skippable = False
                    break
            if all_skippable:
                return "all_skipped", slot_boxes, None
        return "need_scan", slot_boxes, None

    def _wait_and_scan_drink_boxes(
        self, context: Context, expected_count: Optional[int] = None, *, initial_frame=None,
    ) -> tuple[bool, Optional[list]]:
        """单次 3 帧稳态同步完成四槽证据汇总（完整保留 3 帧稳态与轮询步长，消除重复 3 帧采样）。"""
        self._last_drink_bar_image = None
        bv = self._battle_vision()
        deadline = self._drink_now() + self.DRINK_LIST_STABLE_TIMEOUT
        stable_need = self.DRINK_LIST_INITIAL_STABLE_COUNT
        previous = None
        stable = 0
        seen = [set() for _ in self.DRINK_SLOT_XS]
        if initial_frame is not None:
            init_img, init_boxes, init_states = initial_frame
            if expected_count is None or len(init_boxes) == expected_count:
                previous = self._drink_list_signature(init_boxes)
                stable = 1
                seen = [{state} for state in init_states]
                if bv._is_bgr_image(init_img):
                    self._last_drink_bar_image = init_img
                if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                    return False, None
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
                self._hif_log_changed(
                    "drink_bar_poll_err",
                    f"HIF本战饮料: 饮料栏识别异常，继续重试（{exc}）",
                    level="warning",
                )
                _log_debug(f"HIF本战饮料详情: 饮料栏轮询识别异常 {exc!r}")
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
                    _log_debug(f"HIF本战饮料: {note}饮料栏已稳定，共{count}瓶，从第一瓶开始检查")
                return True, slot_boxes
            if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                return False, None

        if expected_count is not None:
            logger.warning(
                f"HIF本战饮料: 用饮后饮料栏未在{self.DRINK_LIST_STABLE_TIMEOUT:.1f}秒内更新至{expected_count}瓶，转为延长观察确认"
            )
        else:
            logger.warning(
                f"HIF本战饮料: 饮料栏未在{self.DRINK_LIST_STABLE_TIMEOUT:.1f}秒内稳定，暂跳过本轮检查"
            )
        return False, None

    def _consume_battle_drinks(
        self, context: Context, wanted_names: list[str], label: str,
        max_uses: int = 4, verify_post_use: bool = True, remember_absent: bool = False,
    ) -> bool:
        """从左到右逐瓶用饮（同批补位跳过已确认前缀）；remember_absent 为 True 时整栏确认缺饮后记入本场缺少名单。"""
        self._last_drink_consume_completed = False
        self._last_drink_scan_uncertain = False
        self._last_drink_after_count = None
        self._last_drink_stopped_by_turn_delta = False
        self._last_move_cards_handled = False
        unavailable = self._drinks_unavailable_for_battle()
        absent = self._drink_absent_names if remember_absent else set()
        wanted = {name for name in wanted_names
                  if name not in self._drink_disabled_names and name not in absent
                  and not self._battle_drink_limit_reached(name)}
        if unavailable or not wanted:
            self._last_drink_consume_completed = True
            return False
        merge_scan = self._can_merge_drink_bar_scan()
        pre_delay = self._effective_drink_pre_delay()
        prefetched_boxes = None
        if merge_scan:
            quick_state, quick_boxes, quick_frame = self._quick_prescreen_drink_bar(context, wanted)
            if quick_state == "stopped":
                return False
            if quick_state == "all_skipped":
                logger.debug(
                    f"{label}: 轻量视觉预筛确认全部{len(quick_boxes or ())}瓶非目标，跳过"
                    f"{pre_delay:.1f}秒前置等待"
                )
                self._last_drink_scan_uncertain = False
                self._last_drink_consume_completed = True
                return False
            if quick_state == "empty":
                stable_ok, prefetched_boxes = self._wait_and_scan_drink_boxes(
                    context, initial_frame=quick_frame,
                )
                if not stable_ok:
                    return False
            else:
                if not self._wait_running(context, pre_delay):
                    return False
                stable_ok, prefetched_boxes = self._wait_and_scan_drink_boxes(context)
                if not stable_ok:
                    return False
        else:
            if not self._wait_running(context, pre_delay):
                return False
            if not self._wait_for_drink_list_stable(context):
                return False
        used = False
        used_count = 0
        rescans = 0
        skipped_boxes = []
        # 绝对安全红线：凡本轮存在经视觉预筛跳过的槽位，严禁写入 _drink_absent_names。
        any_visual_skipped = False
        for _ in range(max_uses + self.DRINK_DETAIL_RESCAN_ATTEMPTS):
            if used_count >= max_uses:
                if any(not self._battle_drink_limit_reached(w) for w in wanted):
                    self._last_drink_scan_uncertain = True
                self._last_drink_consume_completed = True
                return used
            if context.tasker.stopping:
                self._last_drink_scan_uncertain = True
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
                logger.warning(f"{label}: 饮料栏识别不稳定，暂跳过本轮用饮")
                self._last_drink_scan_uncertain = True
                self._last_drink_consume_completed = used
                return used
            bar_image = self._drink_prescreen_image(context) if boxes else None
            slot_rarities = (
                self._detect_battle_ring_rarities(context, bar_image)
                if boxes and self._drink_vision_usable() and bar_image is not None
                else {}
            )
            before_count = len(boxes)
            if before_count == 0 and self._last_drink_after_count is None:
                self._last_drink_after_count = 0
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
                    self._last_drink_scan_uncertain = True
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
                if not self._open_drink_detail(context, pos, f"{label}: 第{index + 1}瓶"):
                    skipped_boxes = []
                    open_failed = True
                    logger.warning(
                        f"{label}: 第{index + 1}瓶详情未在 {self.DRINK_DETAIL_OPEN_TIMEOUT:.1f} 秒内稳定打开"
                    )
                    image = self._drink_screencap(context)
                    if self._is_drink_detail_open(context, image) and not self._close_drink_detail(context):
                        self._last_drink_scan_uncertain = True
                        self._last_drink_consume_completed = used
                        return used
                    continue
                name, raw = self._read_battle_drink_identity(context)
                uncertain = uncertain or not name
                category = (
                    "不使用" if name in self._drink_disabled_names else
                    "已配置" if name in self._drink_imported_names else
                    "未配置" if name else "无法识别"
                )
                limit_reason = self._battle_drink_limit_reason(name) if name in wanted else None
                skip = name not in wanted or limit_reason is not None or self._battle_drink_limit_reached(name)
                verdict = (
                    "直接使用" if not skip else
                    (limit_reason or "已达到使用上限，保留") if name in wanted else "本次不使用"
                )
                _log_debug(f"{label}: 第{index + 1}瓶 名称=[{name or raw or '未读到'}]，分类={category} → {verdict}")
                if context.tasker.stopping:
                    self._last_drink_scan_uncertain = True
                    self._last_drink_consume_completed = used
                    return used
                if skip:
                    if not self._close_drink_detail(context):
                        self._abort_drink_flow(context, f"{label}: 「{name or '当前饮料'}」详情弹窗未能关闭")
                    if name and index == len(skipped_boxes):
                        skipped_boxes.append(list(box))
                    elif not name:
                        skipped_boxes = []
                    continue
                _hif_recovery.pending = f'用饮:{name}'
                pending_meta = self.__dict__.get("_pending_drink_turn_meta")
                if isinstance(pending_meta, dict):
                    pending_meta["expected_after_count"] = max(0, before_count - 1)
                self._move_drink_source = name  # 用饮后的选卡页按饮料来源处理，处理时清除
                self._last_use_drink_clicked = None
                self._last_use_drink_self_closed = False
                self._last_use_drink_inactive = False
                self._last_use_drink_block_reason = None
                try:
                    used_ok = self._use_drink(context, initial_identity=name)
                except TypeError as exc:
                    if "initial_identity" not in str(exc):
                        raise
                    used_ok = self._use_drink(context)
                if not used_ok:
                    if self._last_use_drink_clicked is False:
                        _hif_recovery.pending = None
                        self._move_drink_source = None
                    if context.tasker.stopping:
                        self._last_drink_scan_uncertain = True
                        self._last_drink_consume_completed = used
                        return used
                    block_reason = self._last_use_drink_block_reason
                    if self._last_use_drink_inactive or block_reason in ("inactive", "unstable"):
                        reason_text = (
                            "详情「使う」按钮仍在动画中（坐标抖动未稳定）"
                            if block_reason == "unstable"
                            else "当前不可使用（「使う」按钮未亮橙激活）"
                        )
                        logger.warning(f"{label}: 「{name}」{reason_text}，关闭详情并跳过本瓶")
                        uncertain = True
                        if not self._close_drink_detail(context):
                            self._abort_drink_flow(context, f"{label}: 「{name}」详情弹窗未能关闭")
                        if index == len(skipped_boxes):
                            skipped_boxes.append(list(box))
                        continue
                    if self._last_use_drink_self_closed:
                        logger.warning(f"{label}: 「{name}」点击「使う」前详情已自行关闭，将重新扫描饮料栏")
                        skipped_boxes = []
                        open_failed = True
                        continue
                    if self._last_use_drink_clicked is False:
                        self._abort_drink_flow(
                            context,
                            f"{label}: 「{name}」详情界面未能识别到「使う」按钮且未关闭，未执行使用",
                        )
                    self._abort_drink_flow(context, f"{label}: 「{name}」使用后详情界面未恢复")
                # 已执行使う并关闭详情；即使后续校验失败，主循环也必须重新截图。
                used = True
                trigger_note = (getattr(self, "_active_drink_trigger_reasons", None) or {}).get(name)
                if not verify_post_use:
                    self._drink_used_counts[name] = self._drink_used_counts.get(name, 0) + 1
                    if name == self.HATSUBOSHI_YU_NAME:
                        self._pending_drink_turn_delta = getattr(self, "_pending_drink_turn_delta", 0) + 1
                    _hif_recovery.pending = None
                    if trigger_note:
                        logger.info(f"{label}: 已使用「{name}」（触发：{trigger_note}）")
                    else:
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
                                    self._last_move_cards_handled = True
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
                            f"{label}: 使用「{name}」后未能确认返回战斗页或饮料数减少，为防重复使用暂不补点",
                            fatal=False,
                        )
                    after = None
                    after_count = before_count - 1
                _hif_recovery.pending = None
                self._last_drink_after_count = after_count
                if trigger_note:
                    logger.info(
                        f"{label}: 已使用「{name}」（触发：{trigger_note}，饮料栏{before_count}→{after_count}瓶）"
                    )
                else:
                    logger.info(f"{label}: 已使用「{name}」（饮料栏{before_count}→{after_count}瓶）")
                self._drink_used_counts[name] = self._drink_used_counts.get(name, 0) + 1
                used_count += 1
                active_turn_caps = getattr(self, "_active_drink_turn_limits", None)
                if isinstance(active_turn_caps, dict) and name in active_turn_caps and type(active_turn_caps[name]) is int:
                    active_turn_caps[name] = max(0, active_turn_caps[name] - 1)
                active_rule_ids = getattr(self, "_active_drink_turn_rule_ids", None)
                if isinstance(active_rule_ids, dict) and name in active_rule_ids:
                    turn_for_rec = getattr(self, "_active_drink_turn_number", getattr(self, "_last_turn_count", None))
                    rule_ids_for_name = active_rule_ids[name]
                    turn_uses_map = self._sync_drink_rule_turn_uses(turn_for_rec)
                    for rid, rcap in rule_ids_for_name:
                        if rcap is None or int(turn_uses_map.get(rid, 0) or 0) < rcap:
                            self._record_drink_rule_turn_use(rid, turn_for_rec)
                if name == self.HATSUBOSHI_YU_NAME:
                    self._pending_drink_turn_delta = getattr(self, "_pending_drink_turn_delta", 0) + 1
                    if getattr(self, "_stop_batch_on_turn_delta", False):
                        logger.info(
                            f"{label}: 因「{name}」增加了剩余回合，暂缓本回合其余定时用饮（待剩余回合再次达到设定值时触发）"
                        )
                        self._last_drink_stopped_by_turn_delta = True
                        self._last_drink_consume_completed = True
                        return True
                if after_count == 0:
                    self._drinks_unavailable = True
                    self._drinks_empty_battle_number = self.hif_battle_number
                    _log_debug(f"{label}: 饮料栏已全部清空(0瓶)，本场后续回合跳过饮料栏扫描")
                    self._last_drink_consume_completed = True
                    return True
                if not any(not self._battle_drink_limit_reached(w) for w in wanted):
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
                    _log_debug(f"{label}: 饮料栏已确认没有「{'、'.join(sorted(missing))}」，本场不再为它扫描")
                self._last_drink_scan_uncertain = bool(open_failed or uncertain)
                self._last_drink_consume_completed = True
                return used
        self._last_drink_scan_uncertain = True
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
                    self._last_move_cards_handled = True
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

    def _remaining_turn_attempted_ever(self, rule_turn: int) -> bool:
        attempted = getattr(self, "_drink_attempted_triggers", None) or ()
        return any(
            item == ("remaining_turn", rule_turn)
            or (isinstance(item, tuple) and len(item) == 3 and item[1] == "remaining_turn" and item[2] == rule_turn)
            for item in attempted
        )

    def _remaining_turn_rule_matches(self, rule_turn: Optional[int], current_turn: int, *, allow_catchup: bool) -> bool:
        if not isinstance(rule_turn, int) or isinstance(rule_turn, bool):
            return False
        if rule_turn == current_turn:
            return True
        return bool(allow_catchup and rule_turn > current_turn and not self._remaining_turn_attempted_ever(rule_turn))

    def _timing_rule_matches_carryover(self, rule: dict, epoch: int, turn: int) -> bool:
        """检查带显式 max_uses_per_turn 的定时规则是否在本回合通过跨回合续喝命中。"""
        max_per_turn = rule.get("max_uses_per_turn")
        if type(max_per_turn) is not int or max_per_turn < 1:
            return False
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            return False
        origin = self._drink_turn_cap_carryover_map().get(rule_id)
        if not self._is_carryover_after_origin(origin, epoch, turn, rule_id=rule_id):
            return False
        mode = rule.get("mode")
        if mode == "first_turn":
            return True
        if mode == "remaining_turn":
            rule_turn = rule.get("turn")
            if not isinstance(rule_turn, int) or isinstance(rule_turn, bool):
                return False
            if epoch == origin[0]:
                return rule_turn > turn
            return True
        return False

    def _hud_rule_matches_carryover(
        self, rule: dict, epoch: int, turn: Optional[int], *, rule_id: Optional[str] = None,
    ) -> bool:
        """检查带显式 max_uses_per_turn 的定时触发型 HUD 规则是否通过跨回合续喝命中。"""
        if type(turn) is not int:
            return False
        max_per_turn = rule.get("max_uses_per_turn")
        if type(max_per_turn) is not int or max_per_turn < 1:
            return False
        trigger = rule.get("trigger", "hud_condition")
        if trigger not in ("first_turn", "remaining_turn"):
            return False
        if trigger == "remaining_turn" and rule.get("turn") is None:
            return False
        rid = rule_id if isinstance(rule_id, str) and rule_id else rule.get("id")
        if not isinstance(rid, str) or not rid:
            return False
        origin = self._drink_turn_cap_carryover_map().get(rid)
        if not self._is_carryover_after_origin(origin, epoch, turn, rule_id=rid):
            return False
        if trigger == "remaining_turn":
            rule_turn = rule.get("turn")
            if not isinstance(rule_turn, int) or isinstance(rule_turn, bool):
                return False
            if epoch == origin[0]:
                return rule_turn > turn
        return True

    def _matching_timing_rules_for_turn(
        self, name: str, turn: int, first_turn: bool = False, *, allow_catchup: bool = False,
    ) -> tuple[list[dict], set[int], bool]:
        """统一定时规则过滤（场次/一战限次/单回合限次/常规优先于续喝），消除多规则过滤漂移与叠喝。"""
        timing_rules_map = getattr(self, "_drink_timing_rules", None) or {}
        rules = timing_rules_map.get(name)
        if not rules:
            return [], set(), False
        epoch = self._current_turn_epoch()
        turn_uses = self._sync_drink_rule_turn_uses(turn)
        regular_matched: list[dict] = []
        matched_turns: set[int] = set()
        carryover_matched: list[dict] = []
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
            max_per_turn = rule.get("max_uses_per_turn")
            rule_id = rule.get("id")
            if (
                type(max_per_turn) is int
                and max_per_turn >= 1
                and isinstance(rule_id, str)
                and int(turn_uses.get(rule_id, 0) or 0) >= max_per_turn
            ):
                continue
            if first_turn:
                if rule["mode"] == "first_turn":
                    regular_matched.append(rule)
            elif rule["mode"] == "remaining_turn" and self._remaining_turn_rule_matches(
                rule.get("turn"), turn, allow_catchup=allow_catchup,
            ):
                regular_matched.append(rule)
                matched_turns.add(int(rule["turn"]))
            elif self._timing_rule_matches_carryover(rule, epoch, turn) and not self._drink_rule_battle_limit_reached(
                name, rule
            ):
                carryover_matched.append(rule)
        if regular_matched:
            return regular_matched, matched_turns, False
        if carryover_matched:
            if len(carryover_matched) > 1:
                carry = self._drink_turn_cap_carryover_map()

                def _carry_rank(rule: dict) -> tuple:
                    rid = str(rule.get("id") or name)
                    cap = int(rule.get("max_uses_per_turn") or 0)
                    rem_cap = max(0, cap - int(turn_uses.get(rid, 0) or 0))
                    rlim = rule.get("first_battle_max_uses", -1)
                    lim_rank = float("inf") if (self.hif_battle_number == 2 or not isinstance(rlim, int) or rlim < 0) else rlim
                    origin = carry.get(rid) or (0, 0)
                    return (rem_cap, lim_rank, origin[0], -origin[1])

                winner = max(carryover_matched, key=_carry_rank)
                return [winner], set(), True
            return carryover_matched, set(), True
        return [], set(), False

    def _due_battle_drink_entries(
        self, turn: Optional[int], first_turn: bool = False, *, allow_catchup: bool = False,
    ) -> tuple[list[str], set[int]]:
        if turn is None:
            return [], set()
        ordered = self._drink_imported_names + [
            name for name in self._drink_catalog_by_key.values()
            if name not in self._drink_imported_names
        ]
        timing_rules_map = getattr(self, "_drink_timing_rules", None) or {}
        due = []
        matched_turns: set[int] = set()
        self._sync_drink_rule_turn_uses(turn)
        for name in ordered:
            if name in self._drink_disabled_names:
                continue
            # 出牌编排用到的饮料照常按时机使用；只有「只在出牌编排中使用」(combo_only) 不在这里喝。
            if name in timing_rules_map:
                matched_rules, rule_turns, _via_carry = self._matching_timing_rules_for_turn(
                    name, turn, first_turn, allow_catchup=allow_catchup,
                )
                matched = bool(matched_rules)
                matched_turns |= rule_turns
            else:
                timing = self._drink_specific_timings.get(name, self._drink_default_timing)
                if first_turn:
                    matched = timing["mode"] == "first_turn"
                else:
                    matched = timing["mode"] == "remaining_turn" and self._remaining_turn_rule_matches(
                        timing.get("turn"), turn, allow_catchup=allow_catchup,
                    )
                    if matched and isinstance(timing.get("turn"), int):
                        matched_turns.add(int(timing["turn"]))
            if matched:
                due.append(name)
        return due, matched_turns

    def _due_battle_drink_names(
        self, turn: Optional[int], first_turn: bool = False, *, allow_catchup: bool = False,
    ) -> list[str]:
        due, _ = self._due_battle_drink_entries(turn, first_turn, allow_catchup=allow_catchup)
        return due

    def _timing_batch_rule_limits(
        self, due: list[str], turn: int, first_turn: bool, *, allow_catchup: bool = False,
    ) -> dict[str, int]:
        """汇总本批次匹配定时规则的瓶级一战上限（同一瓶多条命中规则取并集上界），防多规则越界超喝。"""
        batch_limits: dict[str, int] = {}
        for name in due:
            matched, _, _ = self._matching_timing_rules_for_turn(
                name, turn, first_turn, allow_catchup=allow_catchup,
            )
            if not matched:
                continue
            matched_limits = [rule.get("first_battle_max_uses", -1) for rule in matched]
            batch_limits[name] = (
                -1 if any(lim < 0 for lim in matched_limits) else max(matched_limits)
            )
        return batch_limits

    def _timing_batch_turn_limits(
        self, due: list[str], turn: int, first_turn: bool, *, allow_catchup: bool = False,
    ) -> tuple[dict[str, int], dict[str, list[tuple[str, Optional[int]]]]]:
        """汇总本批次匹配定时规则的显式 max_uses_per_turn 剩余额度；同瓶多规则取 max 防配额叠加。"""
        turn_uses = self._sync_drink_rule_turn_uses(turn)
        turn_caps: dict[str, int] = {}
        turn_rule_ids: dict[str, list[tuple[str, Optional[int]]]] = {}
        for name in due:
            matched, _, _ = self._matching_timing_rules_for_turn(
                name, turn, first_turn, allow_catchup=allow_catchup,
            )
            if not matched:
                continue
            ids_and_caps: list[tuple[str, Optional[int]]] = []
            all_capped = True
            rem_max = 0
            for rule in matched:
                rid = str(rule.get("id") or name)
                cap = rule.get("max_uses_per_turn")
                if type(cap) is int and cap >= 1:
                    ids_and_caps.append((rid, cap))
                    rem_max = max(rem_max, max(0, cap - int(turn_uses.get(rid, 0) or 0)))
                else:
                    ids_and_caps.append((rid, None))
                    all_capped = False
            turn_rule_ids[name] = ids_and_caps
            if all_capped:
                turn_caps[name] = rem_max
        return turn_caps, turn_rule_ids

    def _process_battle_drink_timing(
        self, context: Context, turn: Optional[int], first_turn: bool = False, *, identified=None,
    ) -> bool:
        if turn is None:
            return False
        mode = "first_turn" if first_turn else "remaining_turn"
        epoch = self._current_turn_epoch()
        trigger = (mode, turn) if first_turn else (epoch, mode, turn)
        if trigger in self._drink_attempted_triggers or (mode, turn) in self._drink_attempted_triggers:
            return False
        if not first_turn and turn == 1 and not self._final_turn_extra_confirmed_clear():
            return False
        allow_catchup = not first_turn
        due, matched_turns = self._due_battle_drink_entries(turn, first_turn, allow_catchup=allow_catchup)
        if not due:
            return False
        matched_rules_by_drink: dict[str, list[dict]] = {}
        regular_drinks: set[str] = set()
        timing_rules_map = getattr(self, "_drink_timing_rules", None) or {}
        trigger_reasons: dict[str, str] = {}
        for name in due:
            matched_rules, rule_turns, via_carry = self._matching_timing_rules_for_turn(
                name, turn, first_turn, allow_catchup=allow_catchup,
            )
            if matched_rules:
                matched_rules_by_drink[name] = matched_rules
                if not via_carry:
                    regular_drinks.add(name)
                if first_turn:
                    trigger_reasons[name] = "每场第1回合"
                elif via_carry:
                    trigger_reasons[name] = "跨回合续喝"
                elif turn in rule_turns:
                    trigger_reasons[name] = f"剩余{turn}回合"
                elif rule_turns:
                    orig_turn = max(rule_turns)
                    trigger_reasons[name] = f"延迟补喝（原定剩余{orig_turn}回合，当前剩余{turn}回合）"
                else:
                    trigger_reasons[name] = f"剩余{turn}回合"
            else:
                is_default_timing = name not in self._drink_specific_timings and name not in timing_rules_map
                timing = self._drink_specific_timings.get(name, self._drink_default_timing)
                if first_turn:
                    trigger_reasons[name] = "每场第1回合（默认时机）" if is_default_timing else "每场第1回合"
                else:
                    rule_turn = timing.get("turn")
                    if isinstance(rule_turn, int) and not isinstance(rule_turn, bool) and rule_turn > turn:
                        trigger_reasons[name] = f"延迟补喝（原定剩余{rule_turn}回合，当前剩余{turn}回合）"
                    elif is_default_timing:
                        trigger_reasons[name] = f"剩余{turn}回合（默认时机）"
                    else:
                        trigger_reasons[name] = f"剩余{turn}回合"
        self._pending_drink_timing_note = f"时机={self._describe_drink_timing(mode, turn)}，目标{len(due)}种，"
        self._active_drink_trigger_reasons = trigger_reasons
        self._stop_batch_on_turn_delta = not first_turn
        self._active_drink_rule_limits = self._timing_batch_rule_limits(
            due, turn, first_turn, allow_catchup=allow_catchup,
        )
        turn_caps, turn_rule_ids = self._timing_batch_turn_limits(
            due, turn, first_turn, allow_catchup=allow_catchup,
        )
        self._active_drink_turn_limits = dict(turn_caps) if turn_caps else None
        self._active_drink_turn_rule_ids = turn_rule_ids or None
        self._active_drink_turn_number = turn
        self._last_drink_consume_completed = None
        self._last_drink_scan_uncertain = False
        self._last_drink_after_count = None
        self._last_drink_stopped_by_turn_delta = False
        used_counts_before = dict(self._drink_used_counts)
        self._pending_drink_dedup = ("timing", trigger)
        self._pending_drink_turn_meta = {
            "kind": "timing",
            "epoch": epoch,
            "rollover_epoch": int(getattr(self, "_rollover_epoch", 0) or 0),
            "turn": turn,
            "first_turn": first_turn,
            "matched_turns": set(matched_turns),
            "turn_caps": dict(turn_caps),
            "turn_rule_ids": {k: list(v) for k, v in turn_rule_ids.items()},
            "regular_drinks": set(regular_drinks),
            "matched_rules": {k: list(v) for k, v in matched_rules_by_drink.items()},
        }
        try:
            used = self._consume_battle_drinks(context, due, "HIF本战饮料")
        finally:
            self._pending_drink_timing_note = ""
            self._active_drink_trigger_reasons = None
            self._stop_batch_on_turn_delta = False
            self._active_drink_rule_limits = None
            self._active_drink_turn_limits = None
            self._active_drink_turn_rule_ids = None
            self._active_drink_turn_number = None
            if _hif_recovery.pending is None:
                self._pending_drink_dedup = None
                self._pending_drink_turn_meta = None
        if used or self._last_drink_consume_completed is not False:
            self._drink_attempted_triggers.add(trigger)
            if not first_turn:
                for rule_turn in matched_turns:
                    self._drink_attempted_triggers.add((epoch, "remaining_turn", rule_turn))
        self._update_timing_carryover_after_batch(
            due=due,
            epoch=epoch,
            turn=turn,
            matched_rules_by_drink=matched_rules_by_drink,
            regular_drinks=regular_drinks,
            turn_caps=turn_caps,
            used_counts_before=used_counts_before,
        )
        return used

    def _update_timing_carryover_after_batch(
        self,
        *,
        due: list[str],
        epoch: int,
        turn: int,
        matched_rules_by_drink: dict[str, list[dict]],
        regular_drinks: set[str],
        turn_caps: dict[str, int],
        used_counts_before: dict[str, int],
    ) -> None:
        """按扫描结果精确维护定时规则跨回合续喝：触顶且有余瓶续挂，完整扫空收口，弹窗失败/读名不明保留。"""
        if self._last_drink_after_count == 0 or self._drinks_unavailable_for_battle():
            self._clear_all_drink_turn_cap_carryover()
            return
        completed = self._last_drink_consume_completed is not False
        stopped_by_turn_delta = bool(getattr(self, "_last_drink_stopped_by_turn_delta", False))
        scan_uncertain = bool(getattr(self, "_last_drink_scan_uncertain", False))
        clean_completed = completed and not stopped_by_turn_delta and not scan_uncertain
        turn_uses = self._sync_drink_rule_turn_uses(turn, epoch=epoch)
        for name in due:
            matched_rules = matched_rules_by_drink.get(name)
            if not matched_rules:
                continue
            was_regular = name in regular_drinks
            was_capped = name in turn_caps
            drank_delta = self._drink_used_counts.get(name, 0) - used_counts_before.get(name, 0)
            drank_this_batch = drank_delta > 0
            hit_cap_rules = [
                r for r in matched_rules
                if type(r.get("max_uses_per_turn")) is int
                and r["max_uses_per_turn"] >= 1
                and int(turn_uses.get(str(r.get("id") or name), 0) or 0) >= r["max_uses_per_turn"]
            ]
            if was_capped and hit_cap_rules and (drank_delta >= turn_caps[name] or not clean_completed):
                active_rule = max(hit_cap_rules, key=lambda r: int(r["max_uses_per_turn"]))
                active_rid = str(active_rule.get("id") or name)
                if not self._drink_rule_battle_limit_reached(name, active_rule):
                    self._clear_drink_timing_carryover(name, keep_rule_ids={active_rid})
                    self._set_drink_turn_cap_carryover(active_rid, epoch, turn)
                    logger.debug(
                        f"HIF本战饮料: 规则={active_rid}({name})达单回合上限({active_rule['max_uses_per_turn']}), "
                        f"登记跨回合续喝 origin=({epoch},{turn})"
                    )
                else:
                    self._clear_drink_timing_carryover(name)
            elif was_regular and not was_capped:
                if drank_this_batch or clean_completed:
                    self._clear_drink_timing_carryover(name)
            elif clean_completed:
                self._clear_drink_timing_carryover(name)

    def _is_hud_first_turn(self, turn: int) -> bool:
        """精确判定是否处于本场第 1 回合（区分本战1=9/本战2=12，且尚未确认出牌）。"""
        if getattr(self, "_battle_confirmed_plays", 0) > 0:
            return False
        if self.hif_battle_number == 1:
            return turn == 9
        if self.hif_battle_number == 2:
            return turn == 12
        return turn in self.BATTLE_START_TURNS

    def _process_hud_drink_rules(
        self,
        context: Context,
        snapshot: Optional[hud_vision.BattleHudSnapshot],
        *,
        identified=None,
        image=None,
        full_hand_info: Optional[tuple[set[str], bool]] = None,
    ) -> bool:
        """手牌稳定后按 (epoch, turn, rule_id) 与显式 max_uses_per_turn 执行 HUD/手牌条件用饮。"""
        rules = getattr(self, "_drink_hud_rules", None) or []
        if not rules or self._drinks_unavailable_for_battle() or snapshot is None:
            return False
        snap = snapshot if isinstance(snapshot, hud_vision.BattleHudSnapshot) else hud_vision.BattleHudSnapshot.from_dict(snapshot)
        turn = snap.remaining_turns if snap.remaining_turns is not None else self._last_turn_count
        if turn is None:
            return False
        epoch = self._current_turn_epoch()
        turn_uses = self._sync_drink_rule_turn_uses(turn)
        hand_cards = self._resolve_current_hand_cards(identified)
        cur_image = image if image is not None else getattr(self, "_hif_last_hand_image", None)
        attempted = self.__dict__.setdefault("_drink_hud_attempted", set())
        regular_entries: list[tuple[dict, bool]] = []
        carryover_entries: list[tuple[dict, bool]] = []
        for rule in rules:
            trigger = rule.get("trigger", "hud_condition")
            if trigger == "first_turn":
                if self._is_hud_first_turn(turn):
                    regular_entries.append((rule, True))
                elif self._hud_rule_matches_carryover(rule, epoch, turn):
                    carryover_entries.append((rule, False))
            elif trigger == "remaining_turn" and rule.get("turn") is not None:
                if rule.get("turn") == turn:
                    regular_entries.append((rule, True))
                elif self._hud_rule_matches_carryover(rule, epoch, turn):
                    carryover_entries.append((rule, False))
            else:
                regular_entries.append((rule, True))
        if len(carryover_entries) > 1:
            carry_map = self._drink_turn_cap_carryover_map()

            def _hud_carry_sort_key(item: tuple[dict, bool]) -> tuple:
                r = item[0]
                rid = r["id"]
                cap = int(r.get("max_uses_per_turn") or 0)
                rem_cap = max(0, cap - int(turn_uses.get(rid, 0) or 0))
                origin = carry_map.get(rid) or (0, 0)
                return (-rem_cap, -origin[0], origin[1])

            carryover_entries.sort(key=_hud_carry_sort_key)
        for rule, is_regular in (*regular_entries, *carryover_entries):
            if context is not None and getattr(context.tasker, "stopping", False):
                break
            rule_id = rule["id"]
            name = rule["name"]
            dedup_key = (epoch, turn, rule_id)
            max_per_turn = rule.get("max_uses_per_turn")
            has_turn_cap = type(max_per_turn) is int and max_per_turn >= 1
            if has_turn_cap and int(turn_uses.get(rule_id, 0) or 0) >= max_per_turn:
                continue
            if dedup_key in attempted:
                continue
            if not is_regular and not self._hud_rule_matches_carryover(rule, epoch, turn):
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
            conds = rule.get("conditions") or []
            if conds and not self._evaluate_drink_hud_conditions(conds, snapshot, mode="all"):
                continue
            if not self._hand_preconditions_met(
                rule, hand_cards, context=context, image=cur_image, full_hand_info=full_hand_info,
            ):
                continue
            turn_text = f"剩余{turn}回合" if turn is not None else "当前回合"
            trigger_reason = f"{turn_text}满足条件（跨回合续喝）" if not is_regular else f"{turn_text}满足条件"
            _log_debug(f"HIF条件用饮详情: 规则={rule_id}, 触发={trigger_reason}, 检查是否持有「{name}」")
            move_targets = rule.get("retrieve_card_names") or None
            prev_move_label = getattr(self, "_followup_move_label", None)
            self._followup_move_targets = list(move_targets) if move_targets else None
            self._followup_move_label = "HIF条件用饮选卡" if move_targets else prev_move_label
            self._active_drink_trigger_reasons = {name: trigger_reason}
            self._last_drink_consume_completed = None
            self._last_drink_scan_uncertain = False
            self._last_drink_after_count = None
            self._last_drink_stopped_by_turn_delta = False
            self._pending_drink_dedup = ("hud", dedup_key)
            self._pending_drink_turn_meta = {
                "kind": "hud",
                "epoch": epoch,
                "rollover_epoch": int(getattr(self, "_rollover_epoch", 0) or 0),
                "turn": turn,
                "rule_id": rule_id,
                "trigger": trigger,
                "rule_turn": rule.get("turn"),
                "max_uses_per_turn": max_per_turn,
                "first_battle_enabled": rule.get("first_battle_enabled", True),
                "second_battle_enabled": rule.get("second_battle_enabled", True),
                "first_battle_max_uses": rule_limit,
                "is_regular": is_regular,
            }
            try:
                used = self._consume_battle_drinks(
                    context,
                    [name],
                    "HIF条件用饮",
                    max_uses=1,
                    remember_absent=True,
                )
            finally:
                self._followup_move_targets = None
                self._followup_move_label = prev_move_label
                self._active_drink_trigger_reasons = None
                if _hif_recovery.pending is None:
                    self._pending_drink_dedup = None
                    self._pending_drink_turn_meta = None
            is_timed_hud_capped = (
                has_turn_cap
                and trigger in ("remaining_turn", "first_turn")
                and (trigger != "remaining_turn" or rule.get("turn") is not None)
            )
            if used:
                self._record_drink_rule_turn_use(rule_id, turn, epoch=epoch)
                used_this_turn = int(self._sync_drink_rule_turn_uses(turn, epoch=epoch).get(rule_id, 0) or 0)
                if has_turn_cap and used_this_turn >= max_per_turn:
                    attempted.add(dedup_key)
                if self._last_drink_after_count == 0 or self._drinks_unavailable_for_battle():
                    self._clear_all_drink_turn_cap_carryover()
                else:
                    if is_regular or is_timed_hud_capped:
                        self._clear_drink_hud_carryover(name, keep_rule_ids={rule_id})
                    if is_timed_hud_capped:
                        if used_this_turn >= max_per_turn:
                            if not self._drink_rule_battle_limit_reached(name, rule):
                                self._set_drink_turn_cap_carryover(rule_id, epoch, turn)
                            else:
                                self._clear_drink_hud_carryover(name)
                        elif self._drink_rule_battle_limit_reached(name, rule):
                            self._clear_drink_hud_carryover(name)
                return True
            if self._last_drink_consume_completed is not False:
                attempted.add(dedup_key)
                if self._last_drink_after_count == 0 or self._drinks_unavailable_for_battle():
                    self._clear_all_drink_turn_cap_carryover()
                elif not getattr(self, "_last_drink_scan_uncertain", False) and not getattr(
                    self, "_last_drink_stopped_by_turn_delta", False
                ):
                    if is_regular or is_timed_hud_capped:
                        self._clear_drink_hud_carryover(name)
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
            self._hif_log_changed(
                "drink_btn_err",
                f"HIF本战饮料: 详情按钮识别异常，继续重试（{e}）",
                level="warning",
            )
            _log_debug(f"HIF本战饮料详情: 详情按钮识别异常 {e!r}")
            return {}
        if not (reco and reco.hit and reco.filtered_results):
            return {}
        actions = {}
        for result in reco.filtered_results:
            box = common.coerce_box4(getattr(result, "box", None), require_positive=True)
            if box is None:
                continue
            text = (result.text or "").replace(" ", "").replace("　", "")
            if "使う" in text:
                actions["use"] = list(box)
            elif "キャンセル" in text or "キヤンセル" in text:
                actions["cancel"] = list(box)
        return actions

    @classmethod
    def _has_drink_detail_cancel_button(cls, image) -> bool:
        """720p 实帧前置 <0.1ms numpy 白钮预筛（抗 0.90x 压暗）；非 720p 或无图测试桩透传 True 走 OCR。"""
        shape = getattr(image, "shape", None)
        if shape is None or len(shape) != 3 or shape[:2] != (1280, 720) or shape[2] < 3:
            return True
        if not hasattr(image, "dtype"):
            return True
        x0, y0, x1, y1 = cls.DRINK_DETAIL_CANCEL_BUTTON_BOX
        patch = image[y0:y1, x0:x1, :3]
        if not getattr(patch, "size", 0):
            return True
        min_ch = patch.min(axis=2)
        max_ch = patch.max(axis=2)
        white = (min_ch >= cls.DRINK_DETAIL_WHITE_MIN_CHANNEL) & ((max_ch - min_ch) <= cls.DRINK_DETAIL_WHITE_MAX_SAT)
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
                self._hif_log_changed(
                    "drink_bar_poll_err",
                    f"HIF本战饮料: 饮料栏识别异常，继续重试（{e}）",
                    level="warning",
                )
                _log_debug(f"HIF本战饮料详情: 饮料栏轮询识别异常 {e!r}")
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
                        _log_debug(f"HIF本战饮料: {note}饮料栏已稳定，共{len(boxes)}瓶，从第一瓶开始检查")
                    return True
            else:
                previous = signature
                stable = 1
            if not self._wait_running(context, self.DRINK_LIST_STABLE_POLL_INTERVAL):
                return False

        if expected_count is not None:
            logger.warning(
                f"HIF本战饮料: 用饮后饮料栏未在{self.DRINK_LIST_STABLE_TIMEOUT:.1f}秒内更新至{expected_count}瓶，转为延长观察确认"
            )
        else:
            logger.warning(
                f"HIF本战饮料: 饮料栏未在{self.DRINK_LIST_STABLE_TIMEOUT:.1f}秒内稳定，暂跳过本轮检查"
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
                    logger.debug(f"{label} 第{attempt}/{self.DRINK_DETAIL_OPEN_ATTEMPTS}次重试后详情已稳定打开")
                return True
            _log_debug(
                f"{label} 第{attempt}/{self.DRINK_DETAIL_OPEN_ATTEMPTS}次详情未在 "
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
            parsed_box = common.coerce_box4(
                self._find_drink_detail_actions(context, image).get("use"),
                require_positive=True,
            )
            if parsed_box is None:
                if check == 0:
                    return None, "missing"
                missing_streak += 1
                prev_box = None
                last_state = "missing"
                if missing_streak >= 2:
                    return None, "missing"
            else:
                missing_streak = 0
                cur_box = list(parsed_box)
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
        suppress_warn = bool(getattr(self, "_suppress_drink_click_block_warning", False))
        if action == "use":
            box, status = self._confirm_drink_use_button(context)
            if not box:
                self._last_drink_use_block_reason = status
                if status == "inactive":
                    if suppress_warn:
                        _log_debug("HIF本战饮料详情: 「使う」按钮未亮橙不可用，不点击")
                    else:
                        logger.warning("HIF本战饮料: 详情「使う」按钮未亮橙不可用，不点击")
                elif status == "unstable":
                    if suppress_warn:
                        _log_debug("HIF本战饮料详情: 「使う」按钮坐标偏移超过3px未稳定，不点击")
                    else:
                        logger.warning("HIF本战饮料: 详情「使う」按钮坐标偏移超过3px未稳定，不点击")
                elif status != "stopped":
                    _log_debug("HIF本战饮料详情: 「使う」操作按钮在点击前已消失，重新确认页面，不继续点击")
                return False
        else:
            image = self._drink_screencap(context)
            box = self._find_drink_detail_actions(context, image).get(action)
            if not box:
                _log_debug(f"HIF本战饮料详情: 「{action}」操作按钮在点击前已消失，重新确认页面，不继续点击")
                return False
        if not compatibility:
            # 首次按识别位置点击不单独记录；未生效时由调用方的告警带上坐标。
            x, y = box[0] + box[2] // 2, box[1] + box[3] // 2
        else:
            x, y = self.BROWN_USE_POS if action == "use" else self.BROWN_CANCEL_POS
            btn_name = "使う" if action == "use" else "キャンセル"
            logger.info(f"HIF本战饮料: 首次点击未生效，改用备用位置再次点击「{btn_name}」")
            _log_debug(f"HIF本战饮料详情: 第二次点击{btn_name}，使用兼容坐标 @ ({x}, {y})")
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
                logger.warning('HIF本战饮料: 两次点击「キャンセル」后详情仍未关闭，等待10秒后复核并最后重试')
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
                drink_tag = f"「{identity}」" if identity else ""
                self._abort_drink_flow(context, f"取消重试前无法确认仍是同一饮料{drink_tag}详情")
            if current:
                identity = current
            clicked = self._click_drink_detail_action(context, "cancel", compatibility=attempt > 1)
            if clicked is False and getattr(context.tasker, 'stopping', False):
                return False
            if self._wait_for_drink_detail(
                context, should_be_open=False, timeout=self.DRINK_DETAIL_CLOSE_TIMEOUT
            ):
                return True
            click_note = self._drink_detail_click_note()
            logger.warning(
                f"HIF本战饮料: 第{attempt}/{self.DRINK_DETAIL_ACTION_ATTEMPTS + 1}次"
                "点「キャンセル」后未确认详情关闭"
            )
            if click_note:
                _log_debug(f"HIF本战饮料详情: キャンセル未确认关闭点击坐标{click_note}")
        if getattr(context.tasker, 'stopping', False):
            return False
        drink_tag = f"「{identity}」" if identity else "饮料"
        self._abort_drink_flow(context, f"{drink_tag}详情等待10秒并最后重试后仍未关闭")

    def _use_drink(self, context: Context, *, initial_identity: Optional[str] = None) -> bool:
        """使用当前详情饮料；首次点击复用已读身份省一次 OCR，重试时仍复核同一详情，绝不将弹窗自闭当已喝。"""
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
                        _log_debug("HIF本战饮料详情: 点击「使う」前详情已自行关闭，未执行使用")
                        self._last_use_drink_self_closed = True
                        return False
                    if getattr(context.tasker, 'stopping', False):
                        return False
                    continue
                # 上次点击已生效但饮料演出未结束（实测ジンジャーエール约 6 秒），交给下方较长复核，不补点。
                break
            if not clicked_use and isinstance(initial_identity, str) and initial_identity.strip():
                current = initial_identity.strip()
            else:
                read = self._read_battle_drink_identity(context)
                current = read[0] or read[1].strip()
            if clicked_use and (not identity or current != identity):
                drink_tag = f"「{identity}」" if identity else ""
                self._abort_drink_flow(context, f"使用重试前无法确认仍是同一饮料{drink_tag}详情")
            identity = current
            self._last_drink_use_block_reason = None
            prev_suppress = getattr(self, "_suppress_drink_click_block_warning", False)
            self._suppress_drink_click_block_warning = True
            try:
                clicked = self._click_drink_detail_action(context, "use", compatibility=clicked_use)
            finally:
                self._suppress_drink_click_block_warning = prev_suppress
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
                    _log_debug("HIF本战饮料详情: 点击「使う」前按钮消失且详情已关闭，未执行使用")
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
            click_note = self._drink_detail_click_note()
            logger.warning(
                f"HIF本战饮料: 第{attempt}/{self.DRINK_DETAIL_ACTION_ATTEMPTS}次"
                "点「使う」后未确认详情关闭"
            )
            if click_note:
                _log_debug(f"HIF本战饮料详情: 使う未确认关闭点击坐标{click_note}")
        if getattr(context.tasker, 'stopping', False):
            return False
        if not clicked_use:
            return False
        if self._wait_for_drink_detail(context, should_be_open=False, timeout=10.0, confirmation_count=3):
            drink_tag = f"「{identity}」" if identity else ""
            logger.info(f"HIF本战饮料: {drink_tag}详情延迟关闭，确认已使用，不再补点「使う」")
            return True
        if getattr(context.tasker, 'stopping', False):
            return False
        drink_tag = f"「{identity}」" if identity else "饮料"
        self._abort_drink_flow(context, f"{drink_tag}连续两次点击「使う」后详情弹窗仍未关闭")

    def _abort_drink_flow(self, context: Context, message: str, *, fatal: bool = True) -> None:
        if context is not None and getattr(context.tasker, 'stopping', False):
            raise HifDrinkFlowError('任务已停止，取消后续饮料操作')
        try:
            image = context.tasker.controller.post_screencap().wait().get()
            path = os.path.join(common.BASE_DIR, "debug", "custom", "hif_drink_failures", f"{time.time_ns()}.png")
            if common.save_debug_png(path, image):
                if fatal:
                    logger.error(f"HIF饮料异常截图: {path}")
                else:
                    logger.warning(f"HIF本战饮料: 已保存等待恢复前的诊断截图: {path}")
        except Exception as exc:
            logger.warning(f"HIF本战饮料: 异常截图保存失败（{exc}）")
            _log_debug(f"HIF本战饮料详情: 异常截图保存失败 {exc!r}")
        error_cls = common.HifBattleFatalError if fatal else HifDrinkFlowError
        raise error_cls(message)
