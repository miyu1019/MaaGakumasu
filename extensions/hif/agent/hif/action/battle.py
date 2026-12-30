"""HIF 本战出牌动作：组合识别、用饮、决策三个 mixin 并运行主循环。"""
from collections import Counter
import traceback

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from extensions.hif.recovery import state as _hif_recovery

from . import common
from .common import HifConfigError, HifDrinkFlowError, _hif_date_interrupt
from .battle_drink import BattleDrinkMixin
from .battle_decision import BattleDecisionMixin
from .battle_recognition import BattleRecognitionMixin


def _log_debug(message: str) -> None:
    log_fn = getattr(logger, "debug", None)
    if not callable(log_fn):
        return
    if type(logger).__module__.startswith("loguru") and not hasattr(log_fn, "mock_calls"):
        logger.opt(depth=1).debug(message)
    else:
        log_fn(message)


@AgentServer.custom_action("ProduceHIF__ProduceCardsAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceCardsAuto(BattleRecognitionMixin, BattleDrinkMixin, BattleDecisionMixin, CustomAction):
    """HIF 本战出牌动作：组合识别、用饮、决策 mixin 并运行主循环。"""

    IMMEDIATE_DOUBLE_CARD_IDS = frozenset({163, 790, 792, 794})
    DELAYED_DOUBLE_CARD_IDS = frozenset({309})

    _BATTLE_METRIC_LABELS = {
        "remaining_turns": "剩余回合",
        "remaining_card_uses": "技能卡使用次数",
        "hand_card_count": "手牌张数",
        "additional_card_uses": "技能卡使用数追加",
        "double_card_effect": "技能卡追加发动",
        "turns_until_last_main_attr": "距末次主属性回合",
        "is_final_attr_turn": "是否与末回合同属性",
        "stamina": "当前体力",
        "stamina_max": "体力上限",
        "stamina_pct": "体力百分比",
        "genki": "元气",
        "full_power": "全力值",
        "attribute": "当前回合属性",
        "extra_turn": "剩余追加回合",
        "multiplier_pct": "当前得分倍率",
        "pointer_state": "指针状态",
        "buff:good_condition": "左侧状态·好调",
        "buff:great_condition": "左侧状态·绝好调",
        "buff:concentration": "左侧状态·集中",
        "buff:good_impression": "左侧状态·好印象",
        "buff:enthusiasm": "左侧状态·干劲",
        "buff:enthusiastic": "左侧状态·热意",
    }

    def __init__(self):
        super().__init__()
        self._last_turn_count = None
        self._extra_turn_raw = None
        self._pending_extra_turns = None
        self._extra_turn_read_confirmed = False
        self._extra_turn_ever_checked = False
        self._extra_turn_transition = False
        self._extra_rollover_seen = None
        self._extra_rollover_reserve = None
        self._rollover_epoch = 0
        self._turn_epoch = 0
        self._turn_end_forced = False
        self._pending_drink_turn_delta = 0
        self._ring_final_attribute = None
        self._last_ring_remaining_types = None
        self._is_final_attr_turn = None
        self._turns_until_last_main_attr = None
        self._remaining_card_uses = None
        self._last_fast_hud_state = None
        self._last_identified_hand = None
        self._last_identified_hand_turn = None
        self._last_hand_card_count = None
        self._last_useless_boxes = ()
        self._last_move_target_found = None
        self._last_move_cards_handled = False
        self._last_full_hand_keys = None
        self._last_full_hand_has_unknown = False
        self._pull_source_absent = set()
        self._reverse_retrieve_attempted = set()
        self._pull_source_locked_card = None
        self._make_hand_room_turn_used = set()
        self.early_deck_compression = self._default_early_deck_compression()
        self._battle_settle_controller = None
        self._battle_trace_recorder = None
        self._last_live_gallery_scope = None
        self._battle_number_from_ring = False
        self._battle_confirmed_plays = 0
        self._battle_confirmed_skips = 0
        self._battle_session_active = False
        self._hold_source = None
        self._move_drink_source = None
        self.hold_priority_keys = []
        self.hold_priority_ordered = False
        self._active_pointer_state = None
        self._active_pointer_box = None
        self._active_pointer_score = None
        self._active_pointer_neutral = False
        self._active_pointer_result = None
        self._active_pointer_candidates = None
        self._full_power_value = None
        self._hud_snapshot = None
        self._hud_required_metrics = None
        self._battle_stamina_max = None
        self._card_played_counts = Counter()
        self._double_effect_pending_count = 0
        self._force_sample_double_card_effect = False
        self._force_sample_double_next_turn_once = False
        self._hand_settled_for_drink_turn = None
        self._drink_rule_turn_key = None
        self._drink_rule_turn_uses = {}
        self._drink_turn_cap_carryover = {}
        self._drink_turn_cap_carryover_rollovers = {}
        self._pending_drink_dedup = None
        self._pending_drink_turn_meta = None
        self._skip_miss_streak = 0
        self.card_hud_rules = {}
        self._sequence_conditions = {}
        self._card_id_to_key = {}
        self._drink_hud_rules = []
        self._drink_hud_attempted = set()
        self._pending_card_hand = None
        self._pending_card_hand_count = 0
        self._pending_card_hand_started_at = None
        self.priority_index = {}
        self.unknown_priority = 11
        self.unconfigured_card_preference = {}
        self._hif_card_types = {}
        self._hif_last_upgraded = None
        self.conditional_priority_rules = {}
        self.no_extra_turn_keys = set()
        self.use_conditions = {}
        self.fallback = "suggestion"
        self.profession = self.DEFAULT_PROFESSION
        self._drink_catalog_by_key = {}
        self._drink_imported_names = []
        self._drink_specific_timings = {}
        self._drink_disabled_names = set()
        self._drink_default_timing = {"mode": "never"}
        self._drink_first_battle_policy = {"enabled": True, "max_uses": -1, "unconfigured_max_uses": -1}
        self._drink_first_battle_limits = {}
        self._drink_first_battle_enabled = {}
        self._drink_second_battle_disabled = set()
        self._drink_used_counts = {}
        self._drink_attempted_triggers = set()
        self._drink_absent_names = set()
        self._drinks_unavailable = False
        self._drinks_empty_battle_number = None
        self._sequences = {}
        self._sequence_after = None
        self._sequence_before_failed = set()
        self._followups = None
        self._followup_skip_turn = None
        self._followup_skip_deadline = None
        self._followup_move_targets = None
        self._followup_move_label = None
        self._battle_number_unknown_warned = False
        self._paired_card = None
        self._paired_unusable_count = 0
        self._paired_deadline = None
        self.hif_battle_skip = False
        self.hif_battle_number = None
        self._hif_debug_enabled = False
        self._hif_name_index = {}
        self._reset_hif_recognition()
        # Agent 注册阶段即实例化；配置无效仅记告警，开战时 _run_battle 会重新严格加载。
        try:
            self._load_config()
        except HifDrinkFlowError as exc:
            logger.warning(f"HIF出牌策略预加载失败，开战时将重新检查: {exc}")

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> bool:
        _hif_recovery.bind(argv)
        try:
            return self._run_battle(context, argv)
        except common._HifDateChanged:
            self._sync_battle_session()
            raise
        except HifDrinkFlowError as exc:
            if context is not None and getattr(context.tasker, 'stopping', False):
                logger.info('HIF战斗: 任务已停止，取消后续操作')
                return False
            node, stage = getattr(argv, 'node_name', '?'), _hif_recovery.pending or '本战'
            if isinstance(exc, (common.HifConfigError, common.HifBattleFatalError)):
                return common._hif_failure(context, node, stage, str(exc))
            pending_before = _hif_recovery.pending
            self._sync_battle_session()
            # 用饮待确认时，饮料详情仍开着就无法判断是否已使用；详情关闭并回到已知场景再交回入口。
            still_there = (lambda image: self._is_drink_detail_open(context, image)) if pending_before else None
            handed_back = common._hif_timeout(context, node, stage, str(exc), still_there=still_there)
            if handed_back and pending_before and pending_before.startswith("用饮:") and _hif_recovery.pending is None:
                drink_name = pending_before[len("用饮:"):].strip()
                if drink_name:
                    recorder = getattr(self, "_record_pending_drink_used", None)
                    if callable(recorder):
                        recorder(drink_name)
                    else:
                        self._drink_used_counts[drink_name] = self._drink_used_counts.get(drink_name, 0) + 1
                    self._sync_battle_session()
            return handed_back
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            _log_debug(f'HIF本战配置/状态异常详情: {exc!r}\n{traceback.format_exc()}')
            return common._hif_failure(
                context,
                getattr(argv, 'node_name', '?'),
                _hif_recovery.pending or '基础策略/本战',
                f'配置或状态异常（{exc}）',
            )
        finally:
            self._followups = None
            self._sequence_after = None
            self._paired_card = None
            self._paired_deadline = None
            self._followup_skip_turn = None
            self._followup_skip_deadline = None
            self._followup_move_targets = None
            self._followup_move_label = None
            self._move_drink_source = None
            self._extra_turn_raw = None
            self._pending_extra_turns = None
            self._extra_turn_read_confirmed = False
            self._extra_turn_ever_checked = False
            self._extra_turn_transition = False
            self._extra_rollover_seen = None
            self._extra_rollover_reserve = None
            self._rollover_epoch = 0
            self._turn_epoch = 0
            self._turn_end_forced = False
            self._pending_drink_turn_delta = 0
            self._ring_final_attribute = None
            self._last_ring_remaining_types = None
            self._is_final_attr_turn = None
            self._turns_until_last_main_attr = None
            self._remaining_card_uses = None
            self._last_fast_hud_state = None
            self._battle_settle_controller = None
            self._battle_trace_recorder = None
            if self._current_battle_task_id() is None:
                self._clear_battle_live_gallery(task_id=None, base_dir=common.BASE_DIR)
            self._battle_number_from_ring = False
            self._battle_confirmed_plays = 0
            self._battle_confirmed_skips = 0
            self._battle_session_active = False
            self._active_pointer_state = None
            self._active_pointer_box = None
            self._active_pointer_score = None
            self._active_pointer_neutral = False
            self._active_pointer_result = None
            self._active_pointer_candidates = None
            self._hud_snapshot = None
            self._hud_required_metrics = None
            self._battle_stamina_max = None
            self._drink_hud_attempted = set()
            self._card_played_counts = Counter()
            self._double_effect_pending_count = 0
            self._force_sample_double_card_effect = False
            self._force_sample_double_next_turn_once = False
            self._hand_settled_for_drink_turn = None
            self._drink_rule_turn_key = None
            self._drink_rule_turn_uses = {}
            self._drink_turn_cap_carryover = {}
            self._drink_turn_cap_carryover_rollovers = {}
            self._pending_drink_dedup = None
            self._pending_drink_turn_meta = None
            self._skip_miss_streak = 0
            self._last_hand_card_count = None
            self._last_useless_boxes = ()
            self._last_move_target_found = None
            self._last_move_cards_handled = False
            self._last_full_hand_keys = None
            self._last_full_hand_has_unknown = False
            self._pull_source_absent = set()
            self._reverse_retrieve_attempted = set()
            self._pull_source_locked_card = None
            self._make_hand_room_turn_used = set()

    @staticmethod
    def _battle_screencap(context: Context, *, max_retry_seconds: float = 300.0):
        fn = common._hif_nonbattle_screencap
        try:
            return fn(context, max_retry_seconds=max_retry_seconds)
        except TypeError as exc:
            if "max_retry_seconds" not in str(exc):
                raise
            return fn(context)

    def _export_battle_session(self) -> dict:
        exporter = getattr(self, "_export_battle_drink_session", None)
        drink_state = exporter() if callable(exporter) else {}
        if not isinstance(drink_state, dict):
            drink_state = {}
        session = {
            "battle_number": self.hif_battle_number,
            "drink_used_counts": dict(self._drink_used_counts),
            "drink_attempted_triggers": list(self._drink_attempted_triggers),
            "drink_hud_attempted": list(self._drink_hud_attempted),
            "drink_absent_names": list(self._drink_absent_names),
            "rollover_epoch": int(getattr(self, "_rollover_epoch", 0) or 0),
            "turn_epoch": int(getattr(self, "_turn_epoch", 0) or 0),
            "extra_reserve_known": getattr(self, "_extra_rollover_reserve", None),
            "last_turn_count": self._last_turn_count,
            "battle_confirmed_plays": int(getattr(self, "_battle_confirmed_plays", 0) or 0),
            "battle_confirmed_skips": int(getattr(self, "_battle_confirmed_skips", 0) or 0),
            "card_played_counts": dict(self._card_played_counts),
            "ring_final_attribute": getattr(self, "_ring_final_attribute", None),
            "pull_source_absent": [
                list(item) if isinstance(item, tuple) else item
                for item in (getattr(self, "_pull_source_absent", None) or ())
            ],
            "reverse_retrieve_attempted": list(getattr(self, "_reverse_retrieve_attempted", None) or ()),
            "make_hand_room_turn_used": [
                list(item) if isinstance(item, tuple) else item
                for item in (getattr(self, "_make_hand_room_turn_used", None) or ())
            ],
        }
        session.update(drink_state)
        return session

    def _restore_battle_session(self, session: dict) -> None:
        if not isinstance(session, dict):
            return
        restorer = getattr(self, "_restore_battle_drink_session", None)
        if callable(restorer):
            restorer(session)
        else:
            if isinstance(session.get("drink_used_counts"), dict):
                self._drink_used_counts = dict(session["drink_used_counts"])
            if isinstance(session.get("drink_attempted_triggers"), (list, tuple, set)):
                self._drink_attempted_triggers = {
                    tuple(item) if isinstance(item, list) else item
                    for item in session["drink_attempted_triggers"]
                }
            if isinstance(session.get("drink_hud_attempted"), (list, tuple, set)):
                self._drink_hud_attempted = {
                    tuple(item) if isinstance(item, list) else item
                    for item in session["drink_hud_attempted"]
                }
            if isinstance(session.get("drink_absent_names"), (list, tuple, set)):
                self._drink_absent_names = set(session["drink_absent_names"])
        if session.get("battle_number") in (1, 2):
            self.hif_battle_number = session["battle_number"]
        if isinstance(session.get("rollover_epoch"), int) and not isinstance(session.get("rollover_epoch"), bool):
            self._rollover_epoch = max(0, session["rollover_epoch"])
        if isinstance(session.get("turn_epoch"), int) and not isinstance(session.get("turn_epoch"), bool):
            self._turn_epoch = max(self._rollover_epoch, session["turn_epoch"])
        else:
            self._turn_epoch = self._rollover_epoch
        reserve = session.get("extra_reserve_known")
        if isinstance(reserve, int) and not isinstance(reserve, bool) and reserve > 0:
            self._extra_rollover_reserve = reserve
        if isinstance(session.get("battle_confirmed_plays"), int) and not isinstance(session.get("battle_confirmed_plays"), bool):
            self._battle_confirmed_plays = max(0, session["battle_confirmed_plays"])
        if isinstance(session.get("battle_confirmed_skips"), int) and not isinstance(session.get("battle_confirmed_skips"), bool):
            self._battle_confirmed_skips = max(0, session["battle_confirmed_skips"])
        if isinstance(session.get("card_played_counts"), dict):
            self._card_played_counts = Counter({
                str(k): int(v)
                for k, v in session["card_played_counts"].items()
                if isinstance(v, int) and not isinstance(v, bool) and v > 0
            })
        if session.get("ring_final_attribute") in ("vocal", "dance", "visual") and (
            self._ring_final_attribute is None or self._rollover_epoch > 0
        ):
            self._ring_final_attribute = session["ring_final_attribute"]
        raw_pull_absent = session.get("pull_source_absent")
        if isinstance(raw_pull_absent, (list, tuple, set)):
            self._pull_source_absent = {
                tuple(item) if isinstance(item, list) else item
                for item in raw_pull_absent
                if (isinstance(item, str) and item) or (isinstance(item, (list, tuple)) and item)
            }
        raw_rev = session.get("reverse_retrieve_attempted")
        if isinstance(raw_rev, (list, tuple, set)):
            self._reverse_retrieve_attempted = {
                str(item) for item in raw_rev if isinstance(item, str) and item
            }
        raw_room = session.get("make_hand_room_turn_used")
        if isinstance(raw_room, (list, tuple, set)):
            self._make_hand_room_turn_used = {
                tuple(item) if isinstance(item, list) else item
                for item in raw_room
                if isinstance(item, (list, tuple)) and len(item) == 3
            }

    @staticmethod
    def _clear_current_task_battle_session() -> None:
        """仅清理当前有效 task_id 的战斗会话；无有效 task_id 时不误清全表。"""
        clearer = getattr(common, "clear_task_battle_session", None)
        if not callable(clearer):
            return
        tid_var = getattr(common, "_CURRENT_TASK_ID", None)
        tid = tid_var.get() if tid_var is not None and callable(getattr(tid_var, "get", None)) else None
        if isinstance(tid, int) and not isinstance(tid, bool):
            clearer(task_id=tid)

    def _sync_battle_session(self) -> None:
        if not getattr(self, "_battle_session_active", False):
            return
        saver = getattr(common, "save_task_battle_session", None)
        if callable(saver):
            saver(self._export_battle_session())

    def _reconcile_battle_session(self, detected_battle, prev_session) -> bool:
        """区分同场重入与新场次：同场恢复会话防重放，新场次清空旧会话。"""
        if not isinstance(prev_session, dict):
            self.hif_battle_number = detected_battle
            return False
        prev_battle = prev_session.get("battle_number")
        prev_turn = prev_session.get("last_turn_count")
        cur_turn = self._last_turn_count
        raw_prev_rollover = prev_session.get("rollover_epoch")
        prev_in_extra = (
            isinstance(raw_prev_rollover, int)
            and not isinstance(raw_prev_rollover, bool)
            and raw_prev_rollover > 0
            and cur_turn is not None
            and cur_turn <= self.MAX_EXTRA_ROLLOVER
        )
        is_new_battle = False
        if prev_battle == 1 and detected_battle == 2:
            is_new_battle = True
        elif prev_battle == 2 and detected_battle == 1:
            if getattr(self, "_battle_number_from_ring", False) and not prev_in_extra:
                is_new_battle = True
            elif prev_turn is not None and cur_turn is not None and prev_turn <= 7 and cur_turn == 9:
                is_new_battle = True
        elif prev_battle in (1, 2) and prev_battle == detected_battle:
            start_turn = 9 if detected_battle == 1 else 12
            if prev_turn is not None and cur_turn == start_turn and prev_turn < start_turn - 1:
                is_new_battle = True
        elif prev_battle is None and detected_battle in (1, 2):
            if (
                prev_turn is not None
                and cur_turn is not None
                and cur_turn > prev_turn + 1
                and cur_turn != prev_session.get("extra_reserve_known")
            ):
                is_new_battle = True

        if is_new_battle:
            self._clear_current_task_battle_session()
            self.hif_battle_number = detected_battle
            return False

        self._restore_battle_session(prev_session)
        if self.hif_battle_number is None and detected_battle in (1, 2):
            self.hif_battle_number = detected_battle
        used_drinks = sum(self._drink_used_counts.values())
        battle_label = f"本战{self.hif_battle_number}" if self.hif_battle_number else "本战"
        logger.info(
            f"HIF战斗: 恢复{battle_label}进度（已出牌{self._battle_confirmed_plays}张，已用饮料{used_drinks}瓶）"
        )
        _log_debug(
            f"HIF战斗会话恢复详情: 本战={self.hif_battle_number or '未知'}, "
            f"已用饮={used_drinks}, epoch={self._turn_epoch}"
        )
        return True

    def _probe_transition_extra_turn(self, context: Context, image) -> None:
        """动画期零 OCR 被动探针：SKIP 隐去且剩 1 回合时先纯 numpy 检徽标，仅 present 才 OCR +N。"""
        if self._last_turn_count != 1:
            return
        bv = self._battle_vision()
        if bv.extra_turn_badge_state(image, roi=self.EXTRA_TURN_ROI) != "present":
            return
        extra = self._read_extra_turn_count(context, image)
        self._extra_turn_ever_checked = True
        if isinstance(extra, int) and extra > 0:
            self._extra_rollover_reserve = max(self._extra_rollover_reserve or 0, extra)
            self._extra_turn_raw = extra
            self._pending_extra_turns = extra
            self._extra_turn_read_confirmed = True
            self._sync_battle_session()

    def _reset_battle_stall_state(self, context: Context = None, image=None) -> None:
        """120秒停滞进入30秒恢复窗时执行一次只读复位（顺带关闭残留卡详情/取消残留选中，不重放消费）。"""
        if context is not None:
            if image is not None:
                self._close_stray_card_detail(context, image)
            has_controller = (
                callable(getattr(context, "run_recognition", None))
                and getattr(getattr(context, "tasker", None), "controller", None) is not None
            )
            if has_controller and (
                self._hif_selection_index is not None
                or (image is not None and self._hif_panel_top(image) is not None)
            ):
                self._hif_clear_selection(context)
        self._reset_hif_recognition()
        self._hif_selection_index = None
        self._hif_unselected_count = 0
        self._hif_probe_expired = False
        self._hif_probe_started_at = None
        self._move_drink_source = None
        self._followup_move_targets = None
        self._followup_move_label = None
        self._hold_source = None
        self._extra_rollover_seen = None
        self._skip_miss_streak = 0
        self._pull_source_locked_card = None
        self._hand_settled_for_drink_turn = None

    def _abort_battle_fatal(self, context: Context, message: str) -> None:
        """A级不可恢复致命故障：交由 run() -> common._hif_failure 统一落盘单张现场截图并安全停止（严禁进 _hif_timeout 重入）。"""
        if context is not None and getattr(context.tasker, 'stopping', False):
            raise common.HifBattleFatalError('任务已停止，取消后续战斗操作')
        raise common.HifBattleFatalError(message)

    def _finish_paired_drink_on_battle_end(self, context: Context) -> None:
        """战斗正常结算结束时清理未打出的前置锁定卡，兼容仅接受单参的测试桩。"""
        if self._paired_card is None:
            return
        try:
            self._recover_paired_drink(context, reason="battle_end")
        except TypeError as exc:
            if "reason" not in str(exc) and "unexpected keyword argument" not in str(exc):
                raise
            self._recover_paired_drink(context)

    def _run_battle(self, context: Context, argv: CustomAction.RunArg) -> bool:
        self._hif_debug_enabled = self._load_hif_debug(context)
        self._hif_log_reset()
        self._reset_hif_recognition()
        self._load_config(self._load_hif_profession(context))
        self._load_hif_battle_drink_policy()
        self._load_hif_sequences()
        if self._followups is not None:
            logger.debug(f"HIF出牌编排: {len(self._sequences)}条，其中组合衔接{len(self._followups.rules)}组")

        # 重置本场状态（先于开场等待，避免跨战泄漏）
        self._drink_attempted_triggers = set()
        self._drink_absent_names = set()
        self._sequence_after = None
        self._sequence_before_failed = set()
        self._followup_skip_turn = None
        self._drink_used_counts = {}
        self._followup_skip_deadline = None
        self._followup_move_targets = None
        self._followup_move_label = None
        self._battle_number_unknown_warned = False
        self._paired_card = None
        self._paired_deadline = None
        self._last_turn_count = None
        self._extra_turn_raw = None
        self._pending_extra_turns = None
        self._extra_turn_read_confirmed = False
        self._extra_turn_ever_checked = False
        self._extra_turn_transition = False
        self._extra_rollover_seen = None
        self._extra_rollover_reserve = None
        self._rollover_epoch = 0
        self._turn_epoch = 0
        self._turn_end_forced = False
        self._pending_drink_turn_delta = 0
        self._ring_final_attribute = None
        self._last_ring_remaining_types = None
        self._is_final_attr_turn = None
        self._turns_until_last_main_attr = None
        self._remaining_card_uses = None
        self._last_fast_hud_state = None
        self._last_identified_hand = None
        self._last_identified_hand_turn = None
        self._last_hand_card_count = None
        self._last_useless_boxes = ()
        self._last_move_target_found = None
        self._last_move_cards_handled = False
        self._last_full_hand_keys = None
        self._last_full_hand_has_unknown = False
        self._pull_source_absent = set()
        self._reverse_retrieve_attempted = set()
        self._pull_source_locked_card = None
        self._make_hand_room_turn_used = set()
        self._battle_settle_controller = None
        self._battle_trace_recorder = None
        cur_gallery_scope = (self._current_battle_task_id(), common._norm_path(common.BASE_DIR))
        prev_gallery_scope = getattr(self, "_last_live_gallery_scope", None)
        if prev_gallery_scope is not None and prev_gallery_scope != cur_gallery_scope:
            self._clear_battle_live_gallery(task_id=prev_gallery_scope[0], base_dir=prev_gallery_scope[1])
        elif cur_gallery_scope[0] is None:
            self._clear_battle_live_gallery(task_id=None, base_dir=common.BASE_DIR)
        self._last_live_gallery_scope = cur_gallery_scope
        self._battle_number_from_ring = False
        self._battle_transition_misses = 0
        self._battle_transition_taps = 0
        self._last_battle_transition_tap = 0.0
        self._active_pointer_state = None
        self._active_pointer_box = None
        self._active_pointer_score = None
        self._active_pointer_neutral = False
        self._active_pointer_result = None
        self._active_pointer_candidates = None
        self._full_power_value = None
        self._hud_snapshot = None
        stamina_getter = getattr(common, "get_task_stamina_max", None)
        self._battle_stamina_max = stamina_getter() if callable(stamina_getter) else None
        self._drink_hud_attempted = set()
        self._card_played_counts = Counter()
        self._double_effect_pending_count = 0
        self._force_sample_double_card_effect = False
        self._force_sample_double_next_turn_once = False
        self._hand_settled_for_drink_turn = None
        self._drink_rule_turn_key = None
        self._drink_rule_turn_uses = {}
        self._drink_turn_cap_carryover = {}
        self._drink_turn_cap_carryover_rollovers = {}
        self._pending_drink_dedup = None
        self._pending_drink_turn_meta = None
        self._skip_miss_streak = 0
        self._hud_required_metrics = self._required_hud_metrics()
        if self._hud_required_metrics:
            metrics_display = "、".join(self._BATTLE_METRIC_LABELS.get(m, m) for m in sorted(self._hud_required_metrics))
            _log_debug(f"HIF战斗状态: 本场按需检测指标：{metrics_display}")
            if self._hud_required_metrics & {"stamina_max", "stamina_pct"} and self._battle_stamina_max is None:
                _log_debug("HIF战斗状态: 战前未读取到体力上限，体力百分比条件将在读到当前/上限后生效")
        self._hold_source = None
        self._move_drink_source = None
        self._reset_card_hand_stability()

        # 开场禁用 HealthFlag 2 帧早退，避免开场动画/卡牌特性遮挡绿心导致漏判本战 1/2。
        self._wait_until_playable(
            context, confirmation_count=self.SKIP_STABLE_COUNT, allow_health_exit=False,
        )
        if not self._wait_running(context, 0.2):
            return True
        start_image = self._battle_screencap(context, max_retry_seconds=300.0)
        session_getter = getattr(common, "get_task_battle_session", None)
        prev_session = session_getter() if callable(session_getter) else None
        raw_prev_rollover = prev_session.get("rollover_epoch") if isinstance(prev_session, dict) else 0
        prev_in_extra = (
            isinstance(raw_prev_rollover, int)
            and not isinstance(raw_prev_rollover, bool)
            and raw_prev_rollover > 0
        )
        if prev_in_extra:
            try:
                detected_battle = self._detect_battle_number(context, start_image, allow_ring=False)
            except TypeError as exc:
                if "allow_ring" not in str(exc):
                    raise
                detected_battle = self._detect_battle_number(context, start_image)
        else:
            detected_battle = self._detect_battle_number(context, start_image)
        self._battle_confirmed_plays = 0
        self._battle_confirmed_skips = 0
        resumed_session = self._reconcile_battle_session(detected_battle, prev_session)
        self._battle_session_active = True
        self._sync_battle_session()
        self.hif_battle_skip = self._load_hif_battle_skip(context, self.hif_battle_number)
        if self.hif_battle_number is None:
            if not getattr(self, "_battle_number_unknown_warned", False):
                logger.warning("HIF战斗: 未能识别本战1/2，安全起见不启用SKIP，且饮料按保守策略限制")
        elif self.hif_battle_skip:
            logger.info(
                f"HIF战斗: 本战{self.hif_battle_number}已开启SKIP，"
                "本场不出牌且不用饮，所有可操作回合均点击SKIP"
            )
        # 判定结果已由 _detect_battle_number/会话恢复记录；battle_number 未知但处于 9/12 首回合且未出牌时也放行双战开场饮。
        is_initial_turn_number = (
            (self.hif_battle_number == 1 and self._last_turn_count == 9)
            or (self.hif_battle_number == 2 and self._last_turn_count == 12)
            or (self.hif_battle_number is None and self._last_turn_count in (9, 12))
        )
        is_first_turn = self._battle_confirmed_plays == 0 and is_initial_turn_number
        if not self.hif_battle_skip and is_first_turn:
            self._process_battle_drink_timing(context, self._last_turn_count, first_turn=True)
            self._sync_battle_session()
        elif not self.hif_battle_skip and self._last_turn_count is not None:
            if resumed_session and self._battle_confirmed_plays > 0:
                logger.info("HIF本战饮料: 恢复战斗进度时已出过牌，不再重复使用开场时机饮料")
            else:
                logger.info("HIF本战饮料: 首次可操作时已非本场第1回合，不补用开场时机饮料")
        _battle_end_count = [0]  # 「战斗结束」次へ模板 连续命中计数（跨帧累计）
        self._battle_progress_at = _hif_recovery.now()
        self._battle_recovery_deadline = None
        self._battle_progress_signature = None
        if not (resumed_session and self.hif_battle_number is None):
            _hif_recovery.progress(('本战', self.hif_battle_number))
        while True:
            if context.tasker.stopping:
                logger.info("HIF战斗: 任务已停止，结束出牌处理")
                return True
            if self._paired_card is not None and _hif_recovery.now() >= self._paired_deadline:
                self._recover_paired_drink(context)

            image = self._battle_screencap(context, max_retry_seconds=300.0)

            try:
                progress_retry = self._check_battle_progress(context, image, network_checked=True)
            except TypeError as exc:
                if "network_checked" not in str(exc):
                    raise
                progress_retry = self._check_battle_progress(context, image)
            if progress_retry:
                continue

            if _battle_end_count[0]:
                if self._is_battle_end(context, image, consecutive=_battle_end_count):
                    self._finish_paired_drink_on_battle_end(context)
                    self._battle_session_active = False
                    self._clear_current_task_battle_session()
                    logger.info(f"HIF战斗: 本战{self.hif_battle_number or ''}已结束，进入结算")
                    _hif_recovery.progress(('结算', self.hif_battle_number))
                    break
                if _battle_end_count[0]:
                    if not self._wait_running(context, 0.2):
                        return True
                    continue

            if self.hif_battle_skip:
                skip_reco = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                if skip_reco and skip_reco.hit:
                    self._skip_miss_streak = 0
                    self._battle_transition_misses = 0
                    self._battle_transition_taps = 0
                    self._read_turn_count(context, image)
                    self._sync_battle_session()
                    logger.debug(f"HIF战斗: 本战{self.hif_battle_number}已开启SKIP，跳过当前回合")
                    self._hif_skip_reason = "配置跳过本战"
                    self._skip_round(context)
                    self._sync_battle_session()
                else:
                    if self._is_battle_end(context, image, consecutive=_battle_end_count):
                        self._finish_paired_drink_on_battle_end(context)
                        self._battle_session_active = False
                        self._clear_current_task_battle_session()
                        logger.info(f"HIF战斗: 本战{self.hif_battle_number or ''}已结束，进入结算")
                        _hif_recovery.progress(('结算', self.hif_battle_number))
                        break
                    if _battle_end_count[0]:
                        if not self._wait_running(context, 0.2):
                            return True
                        continue
                    self._skip_miss_streak += 1
                    if self._skip_miss_streak >= 5 and self._close_stray_card_detail(context, image):
                        self._skip_miss_streak = 0
                        continue
                    self._probe_transition_extra_turn(context, image)
                    self._skip_battle_end_animation(context, image)
                    if not self._wait_running(context, 0.3):
                        return True
                continue

            # 移动/保留页必须在手牌识别前处理，否则会被误判为无手牌。
            if self._handle_move_cards(context, image):
                self._skip_miss_streak = 0
                self._reset_hif_recognition()
                logger.debug("HIF移动界面: 处理完成，继续出牌")
                continue

            if self._is_drink_detail_open(context, image):
                self._skip_miss_streak = 0
                if not self._close_drink_detail(context):
                    if context.tasker.stopping:
                        return True
                    self._abort_battle_fatal(context, "饮料详情无法关闭")
                self._reset_hif_recognition()
                continue

            # 仅在 SKIP 可见时识别手牌；SKIP 不可见时才检查结算「次へ」与残留卡详情弹窗，省去可操作帧冗余模板匹配。
            skip_reco = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
            if not (skip_reco and skip_reco.hit):
                if self._is_battle_end(context, image, consecutive=_battle_end_count):
                    self._finish_paired_drink_on_battle_end(context)
                    self._battle_session_active = False
                    self._clear_current_task_battle_session()
                    logger.info(f"HIF战斗: 本战{self.hif_battle_number or ''}已结束，进入结算")
                    _hif_recovery.progress(('结算', self.hif_battle_number))
                    break
                if _battle_end_count[0]:
                    if not self._wait_running(context, 0.2):
                        return True
                    continue
                self._skip_miss_streak += 1
                if self._skip_miss_streak >= 5 and self._close_stray_card_detail(context, image):
                    self._skip_miss_streak = 0
                    self._reset_hif_recognition()
                    continue
                self._reset_card_hand_stability()
                self._hand_settled_for_drink_turn = None
                # 单帧 SKIP 漏检不证明换手；实际动作/换回合才清空补认进度。
                self._hif_empty_started_at = None
                self._hif_empty_count = 0
                self._hif_empty_timeout_reported = False
                self._hif_skip_reason = None
                self._hif_unusable_signature = None
                self._hif_unusable_count = 0
                self._probe_transition_extra_turn(context, image)
                self._skip_battle_end_animation(context, image)
                if not self._wait_running(context, 0.3):
                    return True
                continue
            self._skip_miss_streak = 0
            self._battle_transition_misses = 0
            # 最后一回合连续出牌时，出牌动画中的误点不应占用过场跳过配额。
            self._battle_transition_taps = 0
            # 过场已没有可操作 HUD，不能把背景文字当成剩余回合数。
            prev_turn = self._last_turn_count
            prev_reco_turn = self._hif_recognition_turn
            turn = self._read_turn_count(context, image)
            if turn is not None and (turn != self._hif_recognition_turn or self._extra_turn_transition):
                if (
                    (prev_turn is not None and turn != prev_turn)
                    or (prev_reco_turn is not None and turn != prev_reco_turn)
                    or self._extra_turn_transition
                ):
                    # #309 在本回合最后一动触发的追加发动无 ttl 会延续到下回合，换回合保留下回合首帧一次采样。
                    if getattr(self, "_force_sample_double_card_effect", False):
                        self._force_sample_double_next_turn_once = True
                    self._force_sample_double_card_effect = False
                    self._hand_settled_for_drink_turn = None
                    clear_lock = getattr(self, "_clear_pull_source_lock", None)
                    if callable(clear_lock):
                        clear_lock()
                    else:
                        self._pull_source_locked_card = None
                self._reset_hif_recognition()
                self._hif_recognition_turn = turn
                self._sync_battle_session()
            self._observe_followup_turn(turn)
            # 上一张卡的后置饮料：仍是同一回合才喝，回合已结束就跳过。
            after = self._process_sequence_after(context, turn)
            if after is None:
                if not self._wait_running(context, 0.2):
                    return True
                continue
            if after:
                self._reset_hif_recognition()
                self._sync_battle_session()
                continue
            if (
                self._paired_card is None
                and getattr(self, "_pull_source_locked_card", None) is None
                and self._process_battle_drink_timing(context, turn)
            ):
                self._reset_hif_recognition()
                self._sync_battle_session()
                continue

            reco_detail = context.run_recognition("ProduceHIF__ProduceRecognitionCards", image)
            results = list(reco_detail.all_results or []) if reco_detail else []
            try:
                card_boxes = self._hif_card_boxes(results, image=image)
            except TypeError as exc:
                if "unexpected keyword argument" not in str(exc) or "image" not in str(exc):
                    raise
                card_boxes = self._hif_card_boxes(results)
            try:
                kept = self._hif_fill_occluded(card_boxes, results, image=image)
            except TypeError as exc:
                if "unexpected keyword argument" not in str(exc) or "image" not in str(exc):
                    raise
                kept = self._hif_fill_occluded(card_boxes, results)
            try:
                self._release_unusable_paired_card(results, image=image)
            except TypeError as exc:
                if "unexpected keyword argument" not in str(exc) or "image" not in str(exc):
                    raise
                self._release_unusable_paired_card(results)
            if not kept:
                cached_partition = (
                    self._hif_last_useless_partition
                    if getattr(self, "_hif_last_useless_partition_key", None) == (id(results), id(image))
                    else None
                )
                try:
                    no_playable = self._hif_no_playable_hand(
                        context,
                        image,
                        results,
                        current_turn=turn,
                        drink_detail_checked=True,
                        skip_confirmed=True,
                        useless_partition=cached_partition,
                    )
                except TypeError:
                    try:
                        no_playable = self._hif_no_playable_hand(context, image, results, current_turn=turn)
                    except TypeError as exc:
                        if "current_turn" not in str(exc):
                            raise
                        no_playable = self._hif_no_playable_hand(context, image, results)
                if no_playable:
                    no_playable_reason = self._hif_skip_reason
                    self._update_hand_card_count(
                        [],
                        results,
                        image=image,
                        no_cards_confirmed=not bool(getattr(self, "_last_useless_boxes", ())),
                    )
                    if self._paired_card is not None:
                        if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                            return True
                        continue
                    if self._followups is not None and self._followups.active:
                        drink_count_before = sum(self._drink_used_counts.values())
                        if self._decide(context, [])['type'] == 'retry':
                            if sum(self._drink_used_counts.values()) != drink_count_before:
                                self._reset_hif_recognition()
                                self._sync_battle_session()
                            if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                                return True
                            continue
                    self._hif_skip_reason = no_playable_reason
                    self._skip_round(context)
                    self._sync_battle_session()
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return True
                continue
            if self._is_hand_flashing(image, kept):
                self._reset_card_hand_stability()
                self._hif_log_changed("hand_flash", "HIF手牌: 检测到抽牌/强化白光动画帧，等待画面稳定", level="debug")
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return True
                continue
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0
            self._update_hand_card_count(kept, results, image=image)

            try:
                suggestions, useless, cards, suggestions_box, best_box = self._get_card_info(results, image=image)
            except TypeError as exc:
                if "image" not in str(exc):
                    raise
                suggestions, useless, cards, suggestions_box, best_box = self._get_card_info(results)

            if self._hif_hand_geometry and not self._hif_same_geometry(kept):
                self._hif_log_detection(image, results, "手牌数量或横向位置变化")
            self._hif_bind_hand(kept)
            self._hif_empty_started_at = None
            self._hif_empty_count = 0
            self._hif_empty_timeout_reported = False
            self._hif_skip_reason = None

            identified = []
            for index, (box, conf) in enumerate(kept):
                self._hif_last_upgraded = None
                self._hif_last_customized = None
                self._hif_last_custom_count = None
                self._hif_last_temp_support = None
                self._hif_last_extra_play_icon = None
                yolo_label = self._hif_box_yolo_label(box)
                label_right = self._hif_label_right(box, results)
                if index in self._hif_detail_keys:
                    key, score = self._hif_detail_keys[index], 0.0
                    upgraded = self._hif_detail_upgraded.get(index)
                    customized, custom_count = self._hif_detail_custom.get(index, (None, None))
                    temp_support = self._hif_detail_temp_support.get(index)
                    extra_play_icon = self._hif_detail_extra_play.get(index)
                    now_clipped = label_right is not None and (label_right - box[0] - 2) < box[2]
                    if not now_clipped and (upgraded is None or customized is None):
                        if upgraded is None:
                            badge = self._detect_orange_plus_badge(image, box)
                            if badge is not None:
                                upgraded = badge
                                self._hif_detail_upgraded[index] = upgraded
                        if customized is None:
                            c_flag, c_cnt = self._detect_custom_badge(
                                image, box, card_kind="hand", yolo_label=yolo_label,
                            )
                            c_flag, c_cnt = self._enrich_custom_from_registry(
                                key, c_flag, c_cnt, upgraded=upgraded,
                            )
                            if c_flag is not None:
                                customized, custom_count = c_flag, c_cnt
                                self._hif_detail_custom[index] = (customized, custom_count)
                else:
                    key, score = self._identify_card_cached(context, image, index, box, label_right)
                    upgraded = self._hif_last_upgraded
                    customized = self._hif_last_customized
                    custom_count = self._hif_last_custom_count
                    temp_support = self._hif_last_temp_support
                    extra_play_icon = self._hif_last_extra_play_icon
                identified.append({
                    "box": box,
                    "key": key,
                    "score": score,
                    "conf": conf,
                    "upgraded": upgraded,
                    "customized": customized,
                    "custom_count": custom_count,
                    "temp_support": temp_support,
                    "yolo_label": yolo_label,
                    "extra_play_icon": extra_play_icon,
                })

            stability = self._confirm_card_hand(identified)
            if stability == "wait":
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return True
                continue
            paired_visible = self._paired_card is not None and any(card['key'] == self._paired_card['key'] for card in identified)
            if not paired_visible and self._hif_probe_unknowns(
                context, image, identified, detection_results=results,
            ):
                self._reset_card_hand_stability()
                continue
            if self._hif_selection_index is not None:
                # 仍有选中记录时本帧可能是抬起牌遮挡后的残缺手牌；取消选中后重新识别再决策。
                self._hif_clear_selection(context)
                self._reset_card_hand_stability()
                self._hand_settled_for_drink_turn = None
                continue
            self._hand_settled_for_drink_turn = (
                self._current_turn_epoch(),
                getattr(self, "_last_turn_count", None),
            )

            pointer_checked = self.profession in ("全力", "強気")
            full_power_checked = self.profession in ("全力", "強気")
            if pointer_checked:
                self._active_pointer_state = self._read_active_pointer_state(context, image)
            else:
                self._active_pointer_state = None
                self._active_pointer_box = None
                self._active_pointer_score = None
                self._active_pointer_neutral = False
                self._active_pointer_result = None
                self._active_pointer_candidates = None
            if full_power_checked:
                self._full_power_value = self._read_full_power_value(context, image)
            need_repeat_double_check = bool(
                (
                    self._followups is not None
                    and self._followups.active
                    and (
                        any(card.get("key") == self._followups.active for card in identified)
                        or any(self._is_legend_card(card.get("key")) for card in identified)
                    )
                )
                or getattr(self, "_double_effect_pending_count", 0) > 0
                or bool(getattr(self, "_force_sample_double_card_effect", False))
                or bool(getattr(self, "_force_sample_double_next_turn_once", False))
            )
            sample_kwargs = {
                "pointer_checked": pointer_checked,
                "full_power_checked": full_power_checked,
                "sample_double_card_effect": need_repeat_double_check,
            }
            if self._sequence_conditions or self.card_hud_rules or self._pull_source_conditions():
                static_req = self._required_hud_metrics()
                if self._hud_required_metrics is None or self._hud_required_metrics == static_req:
                    active_req = set(self._active_hud_metrics_for_hand(identified))
                    active_req |= self._extract_extended_metrics_for_hand(identified)
                    sample_kwargs["required_metrics"] = active_req
            if getattr(self, "_last_hand_card_count", None) == 5 and self._has_make_hand_room_rules(identified):
                sample_kwargs["sample_remaining_card_uses"] = True
            self._hud_snapshot = self._sample_hud_snapshot(context, image, **sample_kwargs)
            obs_rem = getattr(self._hud_snapshot, "remaining_card_uses", None)
            if obs_rem is None and self._battle_vision()._is_bgr_image(image):
                rem_detector = getattr(self._hud_vision(), "detect_remaining_card_uses", None)
                if callable(rem_detector):
                    try:
                        obs_rem = rem_detector(
                            image,
                            ocr_reader=None,
                            extra_uses_hint=getattr(self._hud_snapshot, "additional_card_uses", None),
                        )
                    except TypeError:
                        obs_rem = rem_detector(image)
                    except Exception:  # pylint: disable=broad-except
                        obs_rem = None
                    if type(obs_rem) is int and obs_rem >= 1:
                        self._remaining_card_uses = obs_rem
                        object.__setattr__(self._hud_snapshot, "remaining_card_uses", obs_rem)
            obs_double = getattr(self._hud_snapshot, "double_card_effect", None)
            if isinstance(obs_double, int) and not isinstance(obs_double, bool):
                self._double_effect_pending_count = max(0, obs_double)
            if getattr(self, "_force_sample_double_next_turn_once", False):
                self._force_sample_double_next_turn_once = False
            self._last_identified_hand = list(identified)
            self._last_identified_hand_turn = (
                self._current_turn_epoch(),
                getattr(self, "_last_turn_count", None),
            )
            full_hand_keys: set[str] | None = None
            full_hand_has_unknown = False
            if self._strategy_needs_full_hand_keys():
                full_hand_keys, full_hand_has_unknown = self._identify_full_hand_keys(
                    context, image, identified,
                )
                self._last_full_hand_keys = set(full_hand_keys)
                self._last_full_hand_has_unknown = full_hand_has_unknown
            else:
                self._last_full_hand_keys = None
                self._last_full_hand_has_unknown = False

            if self._paired_card is None and getattr(self, "_pull_source_locked_card", None) is None:
                pull_selector = getattr(self, "_select_pull_source_plan", None)
                if callable(pull_selector):
                    if full_hand_keys is None:
                        full_hand_keys, full_hand_has_unknown = self._identify_full_hand_keys(
                            context, image, identified,
                        )
                        self._last_full_hand_keys = set(full_hand_keys)
                        self._last_full_hand_has_unknown = full_hand_has_unknown
                    pull_plan = pull_selector(
                        identified,
                        hud_snapshot=self._hud_snapshot,
                        full_hand_keys=full_hand_keys,
                        full_hand_has_unknown=full_hand_has_unknown,
                    )
                    if isinstance(pull_plan, dict):
                        seq_id = str(pull_plan.get("seq_id") or "")
                        source_name = str(pull_plan.get("source_name") or "")
                        drink_names = list(pull_plan.get("drink_names") or ())
                        if not drink_names and pull_plan.get("drink_ids"):
                            id_map = getattr(self, "_drink_id_to_name", None) or {}
                            drink_names = [
                                id_map[did] for did in pull_plan["drink_ids"]
                                if isinstance(did, int) and did in id_map
                            ]
                        if source_name and drink_names:
                            consumed, target_found = self._consume_pull_source_drink(
                                context,
                                image,
                                seq_id,
                                source_name,
                                drink_names,
                                is_first_battle=(self.hif_battle_number == 1),
                            )
                            if consumed:
                                mark_rev = getattr(self, "_mark_reverse_retrieve_attempted", None)
                                if callable(mark_rev):
                                    mark_rev(seq_id)
                                elif seq_id:
                                    self._reverse_retrieve_attempted.add(seq_id)
                                if target_found is True:
                                    arm_lock = getattr(self, "_arm_pull_source_lock", None)
                                    if callable(arm_lock):
                                        arm_lock(source_name, seq_id)
                                elif target_found is False:
                                    mark_abs = getattr(self, "_mark_pull_source_absent", None)
                                    if callable(mark_abs):
                                        mark_abs(seq_id, source_name)
                                    else:
                                        self._pull_source_absent.add(f"{seq_id}:{source_name}")
                                self._hand_settled_for_drink_turn = None
                                self._reset_hif_recognition()
                                self._sync_battle_session()
                                self._settle_after_move_cards(context)
                                if context.tasker.stopping:
                                    return True
                                continue

            if self._paired_card is None and getattr(self, "_pull_source_locked_card", None) is None:
                self._last_move_cards_handled = False
                full_info = (full_hand_keys, full_hand_has_unknown) if full_hand_keys is not None else None
                try:
                    hud_drink_used = self._process_hud_drink_rules(
                        context,
                        self._hud_snapshot,
                        identified=identified,
                        image=image,
                        full_hand_info=full_info,
                    )
                except TypeError:
                    hud_drink_used = self._process_hud_drink_rules(context, self._hud_snapshot)
                if hud_drink_used:
                    move_handled = bool(getattr(self, "_last_move_cards_handled", False))
                    self._last_move_cards_handled = False
                    self._hand_settled_for_drink_turn = None
                    self._reset_hif_recognition()
                    self._sync_battle_session()
                    if move_handled:
                        self._settle_after_move_cards(context)
                        if context.tasker.stopping:
                            return True
                    continue

            drink_count_before = sum(self._drink_used_counts.values())
            hand_count = getattr(self._hud_snapshot, "hand_card_count", None)
            if hand_count is None:
                hand_count = getattr(self, "_last_hand_card_count", None)
            room_action = None
            if (
                self._paired_card is None
                and getattr(self, "_pull_source_locked_card", None) is None
                and hand_count == 5
            ):
                select_room = getattr(self, "_select_hand_room_action", None)
                if callable(select_room):
                    if full_hand_keys is None:
                        full_hand_keys, full_hand_has_unknown = self._identify_full_hand_keys(
                            context, image, identified,
                        )
                        self._last_full_hand_keys = set(full_hand_keys)
                        self._last_full_hand_has_unknown = full_hand_has_unknown
                    room_action = select_room(
                        identified,
                        image=image,
                        hud_snapshot=self._hud_snapshot,
                        full_hand_keys=full_hand_keys,
                        full_hand_has_unknown=full_hand_has_unknown,
                        drink_held_checker=self._is_any_drink_held_zero_click,
                        is_first_battle=(self.hif_battle_number == 1),
                    )
            if (
                isinstance(room_action, dict)
                and isinstance(room_action.get("card"), dict)
                and room_action["card"].get("box")
            ):
                room_card = room_action["card"]
                decision = {
                    "type": "play",
                    "box": room_card["box"],
                    "combo": None,
                    "key": room_card.get("key"),
                    "hand_room_rule_id": room_action.get("rule_id"),
                }
            else:
                decision = self._call_decide(
                    context,
                    identified,
                    full_hand_keys=full_hand_keys,
                    full_hand_has_unknown=full_hand_has_unknown,
                )
            trace_payload = {
                "turn": self._last_turn_count,
                "type": decision.get("type"),
                "key": decision.get("key"),
                "box": list(decision["box"]) if decision.get("box") else None,
                "followup_role": decision.get("followup_role"),
                "skip_reason": self._hif_skip_reason,
            }
            if decision.get("hand_room_rule_id"):
                trace_payload["hand_room_rule_id"] = decision["hand_room_rule_id"]
            obs_rem_final = getattr(self._hud_snapshot, "remaining_card_uses", None)
            if type(obs_rem_final) is int and obs_rem_final >= 1:
                trace_payload["remaining_card_uses"] = obs_rem_final
            self._trace_battle_event(
                "decision",
                state="DECIDING",
                reason="hand_room" if decision.get("hand_room_rule_id") else decision.get("type"),
                payload=trace_payload,
            )
            if (
                decision['type'] == 'play'
                and not decision.get("hand_room_rule_id")
                and self._prepare_sequence_before(context, decision)
            ):
                self._hand_settled_for_drink_turn = None
                self._reset_hif_recognition()
                self._sync_battle_session()
                continue
            before_play = self._hold_source
            if decision["type"] == "play":
                box = decision["box"]
                self._move_drink_source = None  # 出牌后的选卡页不再归到之前用的饮料
                if self.profession in ("全力", "強気"):
                    self._hold_source = decision.get("key") or None
                if common._hif_stopping(context):
                    return True
                self._hif_play_prefetched = (image, kept, results)
                try:
                    played = self._play_a_card(context, box)
                finally:
                    self._hif_play_prefetched = None
                if not played:
                    self._hold_source = before_play
                    continue
                self._hand_settled_for_drink_turn = None
                self._pending_drink_turn_delta = 0
                played_key = decision.get("key")
                if decision.get("hand_room_rule_id"):
                    room_rule_id = str(decision["hand_room_rule_id"])
                    mark_room = getattr(self, "_mark_hand_room_used", None)
                    if callable(mark_room):
                        mark_room(room_rule_id)
                    else:
                        self._make_hand_room_turn_used.add(
                            (self._current_turn_epoch(), getattr(self, "_last_turn_count", None), room_rule_id)
                        )
                locked_card = getattr(self, "_pull_source_locked_card", None)
                locked_name = locked_card.get("card_name") if isinstance(locked_card, dict) else None
                if decision.get("pull_source_lock") or (played_key and locked_name == played_key):
                    clear_lock = getattr(self, "_clear_pull_source_lock", None)
                    if callable(clear_lock):
                        clear_lock()
                    else:
                        self._pull_source_locked_card = None
                if played_key:
                    self._card_played_counts[played_key] += 1
                # 先消化既有追加发动计数，再同步本牌新触发的追加发动，避免刚打出 #163 等立即被自消。
                double_active_before = self._has_active_double_effect()
                self._consume_double_card_effect(played_key)
                self._on_card_played_confirmed(decision, identified)
                self._paired_card = None
                self._paired_deadline = None
                if not decision.get("hand_room_rule_id"):
                    self._schedule_sequence_after(decision)
                if self._followups is not None:
                    self._followup_skip_turn = None
                    self._followup_skip_deadline = None
                    if not (
                        decision.get("followup_role") == "target"
                        and double_active_before
                        and self._is_legend_card(played_key)
                    ):
                        self._followups.committed(decision.get('key'), decision.get('followup_role'))
                self._sync_battle_session()
                continue
            elif decision["type"] == "fallback":
                self._hand_settled_for_drink_turn = None
                self._hold_source = None  # 兜底出牌不知道卡名，保留页按未知来源处理
                self._play_fallback(context, image, results)
                self._sync_battle_session()
                continue
            elif decision["type"] == "skip":
                self._hand_settled_for_drink_turn = None
                real_useless = bool(useless)
                if real_useless and image is not None and hasattr(self, "_hif_partition_useless"):
                    cached_part = (
                        self._hif_last_useless_partition
                        if getattr(self, "_hif_last_useless_partition_key", None) == (id(results), id(image))
                        else None
                    )
                    real_useless = bool(
                        cached_part[0] if cached_part is not None else self._hif_partition_useless(results, image)[0]
                    )
                if real_useless:
                    self._hif_skip_reason = (self._hif_skip_reason or "策略等待") + "；另有游戏内不可用牌"
                self._skip_round(context)
                ctrl = self.__dict__.get("_battle_settle_controller", None)
                if ctrl is not None:
                    ctrl.notify_flow_progress()
                self._sync_battle_session()
                continue
            elif decision["type"] == "retry":
                # 组合等待或前置用饮后的出牌确认中；若刚刚用饮必须清识别缓存防旧手牌污染。
                if sum(self._drink_used_counts.values()) != drink_count_before:
                    self._reset_hif_recognition()
                    self._sync_battle_session()
                else:
                    self._reset_card_hand_stability()
                if not self._wait_running(context, 0.2):
                    return True
                continue
            if not self._wait_running(context, self.CLICK_DELAY):
                return True

        return True

    def _settle_after_move_cards(self, context: Context) -> bool:
        """选卡检索返回战斗页后补一次稳态等待，防止低帧滞后读到旧手牌帧。"""
        if context is None or getattr(getattr(context, "tasker", None), "stopping", False):
            return False
        wait_fn = getattr(self, "_wait_until_playable", None)
        if not callable(wait_fn):
            return True
        try:
            return bool(wait_fn(context, confirmation_count=2, allow_health_exit=False))
        except TypeError:
            return bool(wait_fn(context, 2))

    def _call_decide(
        self,
        context: Context,
        identified: list,
        *,
        full_hand_keys: set[str] | None = None,
        full_hand_has_unknown: bool | None = None,
    ) -> dict:
        if full_hand_keys is not None:
            try:
                return self._decide(
                    context,
                    identified,
                    full_hand_keys=full_hand_keys,
                    full_hand_has_unknown=bool(full_hand_has_unknown),
                )
            except TypeError as exc:
                if "full_hand_keys" not in str(exc) and "unexpected keyword argument" not in str(exc):
                    raise
        return self._decide(context, identified)

    def _resolve_played_custom_option_ids(self, card_id: int, played_card: dict) -> list[int]:
        raw = played_card.get("custom_option_ids")
        if isinstance(raw, dict):
            return [int(k) for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool) and v > 0]
        if isinstance(raw, (list, tuple, set)):
            return [int(v) for v in raw if isinstance(v, int) and not isinstance(v, bool) and v > 0]
        if played_card.get("customized") is False:
            return []
        getter = getattr(common, "get_task_custom_registry", None)
        if not callable(getter):
            return []
        try:
            registry = getter()
        except Exception:  # pylint: disable=broad-except
            return []
        if not isinstance(registry, dict):
            return []
        entry = registry.get(card_id)
        if entry is None:
            entry = registry.get(str(card_id))
        if not isinstance(entry, dict):
            return []
        if played_card.get("customized") is not True and entry.get("uncustomized_possible") is not False:
            return []
        variants = entry.get("variants") if isinstance(entry.get("variants"), list) else []
        target_cnt = played_card.get("custom_count")
        opt_ids: list[int] = []
        matching = [
            v for v in variants
            if isinstance(v, dict)
            and isinstance(v.get("options"), dict)
            and v["options"]
            and (target_cnt is None or v.get("count") == target_cnt)
        ]
        pool = matching or [
            v for v in variants
            if isinstance(v, dict) and isinstance(v.get("options"), dict) and v["options"]
        ]
        for variant in pool:
            for raw_oid, cnt in variant["options"].items():
                if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0:
                    try:
                        oid = int(raw_oid)
                    except (TypeError, ValueError):
                        continue
                    if oid > 0 and oid not in opt_ids:
                        opt_ids.append(oid)
        return opt_ids

    def _on_card_played_confirmed(self, decision: dict, identified: list) -> None:
        ctrl = self.__dict__.get("_battle_settle_controller", None)
        if ctrl is not None:
            ctrl.notify_flow_progress()
        played_key = decision.get("key")
        played_box = decision.get("box")
        matched = None
        for card in identified or ():
            if isinstance(card, dict) and played_box is not None and card.get("box") == played_box:
                matched = card
                break
        if matched is None and played_key:
            for card in identified or ():
                if isinstance(card, dict) and card.get("key") == played_key:
                    matched = card
                    break
        played_card = dict(matched) if isinstance(matched, dict) else {"key": played_key, "box": played_box}
        if played_key and not played_card.get("key"):
            played_card["key"] = played_key
        card_id = played_card.get("card_id")
        if not (isinstance(card_id, int) and not isinstance(card_id, bool) and card_id > 0):
            card_id = self._card_id_for_key(played_card.get("key"))
        if card_id is not None:
            played_card["card_id"] = card_id
            custom_option_ids = self._resolve_played_custom_option_ids(card_id, played_card)
            if custom_option_ids:
                played_card["custom_option_ids"] = custom_option_ids
            raw_upgraded = played_card.get("upgraded")
            if isinstance(raw_upgraded, bool):
                resolved_upgraded = raw_upgraded
            elif played_card.get("customized") is True:
                resolved_upgraded = True
            else:
                resolved_upgraded = True
            sem = self._load_card_semantics_safe()
            effective_traits = {}
            card_meta = None
            if sem is not None:
                card_meta = sem.get_card(card_id)
                try:
                    effective_traits = sem.resolve_effective_traits(
                        card_id, custom_option_ids, upgraded=resolved_upgraded,
                    )
                except Exception as exc:  # pylint: disable=broad-except
                    logger.debug(f"HIF卡效语义解析异常(card_id={card_id}): {exc!r}")
                    effective_traits = {}
                if effective_traits:
                    played_card["effective_traits"] = effective_traits
                if effective_traits.get("adds_extra_turn") or effective_traits.get("extra_turn"):
                    self._pending_drink_turn_delta = int(getattr(self, "_pending_drink_turn_delta", 0) or 0) + 1
                    _log_debug(
                        f"HIF加回合卡效同步: 「{played_card.get('key') or card_id}」"
                        f"触发剩余回合+1容许窗口 (pending_delta={self._pending_drink_turn_delta})"
                    )
            is_immediate_double = card_id in self.IMMEDIATE_DOUBLE_CARD_IDS
            is_delayed_double = card_id in self.DELAYED_DOUBLE_CARD_IDS
            if not is_immediate_double and not is_delayed_double and effective_traits.get("double_next_card"):
                active_dsl = {}
                if isinstance(card_meta, dict):
                    active_dsl = (
                        card_meta.get("unupgraded_dsl")
                        if (not resolved_upgraded and isinstance(card_meta.get("unupgraded_dsl"), dict))
                        else (card_meta.get("dsl") or {})
                    )
                imm_actions = self._strip_at_blocks_local(str(active_dsl.get("actions") or ""))
                if "doubleCardEffectCards+=" in imm_actions:
                    is_immediate_double = True
                else:
                    is_delayed_double = True
            if is_immediate_double:
                self._double_effect_pending_count = int(getattr(self, "_double_effect_pending_count", 0) or 0) + 1
                # 清除旧快照里的 double_card_effect=0，确保下帧采样前 _has_active_double_effect 即刻反映待校准计数。
                cur_snap = getattr(self, "_hud_snapshot", None)
                if isinstance(cur_snap, dict) and cur_snap.get("double_card_effect") == 0:
                    cur_snap = dict(cur_snap)
                    cur_snap["double_card_effect"] = None
                    self._hud_snapshot = cur_snap
                elif cur_snap is not None and getattr(cur_snap, "double_card_effect", None) == 0:
                    try:
                        object.__setattr__(cur_snap, "double_card_effect", None)
                    except (AttributeError, TypeError):
                        pass
                _log_debug(
                    f"HIF追加发动同步: 「{played_card.get('key') or card_id}」"
                    f"触发追加发动计数={self._double_effect_pending_count}"
                )
            elif is_delayed_double:
                self._force_sample_double_card_effect = True
                _log_debug(
                    f"HIF追加发动监测: 「{played_card.get('key') or card_id}」"
                    "已开启本回合追加发动状态采样"
                )

    def _check_battle_progress(self, context, image, *, network_checked: bool = False) -> bool:
        """Clicks/animations are not progress; confirmed turns, rollovers, plays, uses and skips are."""
        if not network_checked and common._hif_retry_network(context, image):
            return True  # Discard the stale network-dialog image after retry.
        turn = self._last_turn_count
        signature = (
            turn,
            int(getattr(self, "_rollover_epoch", 0) or 0),
            int(getattr(self, "_battle_confirmed_plays", 0) or 0),
            sum(self._drink_used_counts.values()),
            int(getattr(self, "_battle_confirmed_skips", 0) or 0),
        )
        now = _hif_recovery.now()
        old = self._battle_progress_signature
        if old is None or (turn is not None and turn != old[0]) or signature[1:] != old[1:]:
            self._battle_progress_signature = (
                turn if turn is not None else (old[0] if old else None),
                *signature[1:],
            )
            self._battle_progress_at = now
            self._battle_recovery_deadline = None
        if now - self._battle_progress_at < 120:
            return False
        if self._battle_recovery_deadline is None:
            logger.warning("HIF战斗: 战斗已停滞120秒，尝试重置识别状态恢复（最多30秒，不会重复用饮或出牌）")
            self._trace_battle_event(
                "battle_stall_recovery",
                state="STALL",
                reason="no_progress_120s",
                payload={"signature": list(signature)},
                image=image,
            )
            self._reset_battle_stall_state(context, image)
            self._battle_recovery_deadline = now + 30
        if now >= self._battle_recovery_deadline:
            self._trace_battle_event(
                "battle_stall_fatal",
                state="FATAL",
                reason="recovery_timeout_30s",
                payload={"signature": list(signature)},
                image=image,
            )
            self._abort_battle_fatal(context, "30秒状态恢复后战局仍无变化（回合、出牌与用饮均未推进）")
        if self._close_stray_card_detail(context, image):
            return True
        # The main loop handles known details, move/hold and result pages during this window.
        return False
