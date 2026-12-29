"""HIF 本战出牌动作：组合识别、用饮、决策三个 mixin 并运行主循环。"""
from collections import Counter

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


@AgentServer.custom_action("ProduceHIF__ProduceCardsAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceCardsAuto(BattleRecognitionMixin, BattleDrinkMixin, BattleDecisionMixin, CustomAction):
    """HIF 本战出牌动作：组合识别、用饮、决策 mixin 并运行主循环。"""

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
        self._sequences = {}
        self._sequence_after = None
        self._sequence_before_failed = set()
        self._followups = None
        self._followup_skip_turn = None
        self._followup_skip_deadline = None
        self._followup_move_targets = None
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
            logger.warning(f"HIF出牌策略预加载失败，开战时将重新校验: {exc}")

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
                logger.info('HIF本战饮料: 任务已停止，取消后续操作')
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
            logger.exception(f'HIF本战配置/状态异常: {exc!r}')
            return common._hif_failure(context, getattr(argv, 'node_name', '?'), _hif_recovery.pending or '基础策略/本战', str(exc))
        finally:
            self._followups = None
            self._sequence_after = None
            self._paired_card = None
            self._paired_deadline = None
            self._followup_skip_turn = None
            self._followup_skip_deadline = None
            self._followup_move_targets = None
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
        logger.info(
            f"HIF战斗会话恢复: 本战{self.hif_battle_number or '未知'}, "
            f"已用饮={sum(self._drink_used_counts.values())}, epoch={self._turn_epoch}"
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

    def _reset_battle_stall_state(self) -> None:
        """120秒停滞进入30秒恢复窗时执行一次纯内存只读复位（清选择/补认/残留移动态，不重放消费）。"""
        self._reset_hif_recognition()
        self._hif_selection_index = None
        self._hif_unselected_count = 0
        self._hif_probe_expired = False
        self._hif_probe_started_at = None
        self._move_drink_source = None
        self._followup_move_targets = None
        self._hold_source = None
        self._extra_rollover_seen = None

    def _abort_battle_fatal(self, context: Context, message: str) -> None:
        """A级不可恢复致命故障：落盘现场截图并抛 HifBattleFatalError（严禁进 _hif_timeout 重入）。"""
        if context is not None and getattr(context.tasker, 'stopping', False):
            raise common.HifBattleFatalError('任务已停止，取消后续战斗操作')
        try:
            controller = getattr(getattr(context, 'tasker', None), 'controller', None)
            if controller is not None:
                image = controller.post_screencap().wait().get()
                path = common.os.path.join(
                    common.BASE_DIR, "debug", "custom", "hif_drink_failures", f"{common.time.time_ns()}.png"
                )
                if common.save_debug_png(path, image):
                    logger.error(f"HIF战斗致命故障截图: {path}")
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF战斗致命故障截图保存失败: {exc!r}")
        raise common.HifBattleFatalError(message)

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
        self._hud_required_metrics = self._required_hud_metrics()
        if self._hud_required_metrics:
            logger.info(f"HIF HUD惰性观测: 本场按需采样指标={sorted(self._hud_required_metrics)}")
            if self._hud_required_metrics & {"stamina_max", "stamina_pct"} and self._battle_stamina_max is None:
                logger.info("HIF HUD最大体力: 战前未采到最大体力缓存，本场 stamina_pct 将保持未就绪直至读到 cur/max")
        self._hold_source = None
        self._move_drink_source = None
        self._reset_card_hand_stability()

        # 开场禁用 HealthFlag 2 帧早退，避免开场动画/卡牌特性遮挡绿心导致漏判本战 1/2。
        self._wait_until_playable(
            context, confirmation_count=self.SKIP_STABLE_COUNT, allow_health_exit=False,
        )
        if not self._wait_running(context, 0.4):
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
            logger.warning("HIF战斗: 未能以初始回合数识别本战1/2，安全起见不启用SKIP")
        elif self.hif_battle_skip:
            logger.info(
                f"HIF战斗: 本战{self.hif_battle_number}已开启SKIP，"
                "本场不出牌，所有可操作回合均点击SKIP"
            )
        # 判定结果已由 _detect_battle_number/会话恢复记录；仅确认本场第1回合且尚未出牌才喝开场饮。
        is_first_turn = (
            self._battle_confirmed_plays == 0
            and (
                (self.hif_battle_number == 1 and self._last_turn_count == 9)
                or (self.hif_battle_number == 2 and self._last_turn_count == 12)
            )
        )
        if not self.hif_battle_skip and is_first_turn:
            self._process_battle_drink_timing(context, self._last_turn_count, first_turn=True)
            self._sync_battle_session()
        elif not self.hif_battle_skip and self._last_turn_count is not None:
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

            # 反向判定结束：仅在结算「次へ」连续命中后退出，避免战斗中 HUD 变化导致误退。
            if self._is_battle_end(context, image, consecutive=_battle_end_count):
                if self._paired_card is not None:
                    self._recover_paired_drink(context)
                self._battle_session_active = False
                self._clear_current_task_battle_session()
                logger.info(f"HIF战斗: 退出本战{self.hif_battle_number or ''}出牌处理")
                _hif_recovery.progress(('结算', self.hif_battle_number))
                break
            if self._check_battle_progress(context, image):
                continue
            if _battle_end_count[0]:
                if not self._wait_running(context, 0.2):
                    return True
                continue

            if self.hif_battle_skip:
                skip_reco = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
                if skip_reco and skip_reco.hit:
                    self._battle_transition_misses = 0
                    self._battle_transition_taps = 0
                    self._read_turn_count(context, image)
                    self._sync_battle_session()
                    logger.debug(f"HIF战斗: 本战{self.hif_battle_number}已开启SKIP，跳过当前回合")
                    self._hif_skip_reason = "配置跳过本战"
                    self._skip_round(context)
                    self._sync_battle_session()
                else:
                    self._probe_transition_extra_turn(context, image)
                    self._skip_battle_end_animation(context, image)
                    if not self._wait_running(context, 0.3):
                        return True
                continue

            # 移动/保留页必须在手牌识别前处理，否则会被误判为无手牌。
            if self._handle_move_cards(context, image):
                self._reset_hif_recognition()
                logger.debug("HIF移动界面: 处理完成，继续出牌")
                continue

            if self._is_drink_detail_open(context, image):
                if not self._close_drink_detail(context):
                    if context.tasker.stopping:
                        return True
                    self._abort_battle_fatal(context, "饮料详情无法关闭，停止当前HIF任务")
                self._reset_hif_recognition()
                continue

            # 仅在 SKIP 可见时识别手牌，避免动画过渡期漏框误判无手牌。
            skip_reco = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", image)
            if not (skip_reco and skip_reco.hit):
                self._reset_card_hand_stability()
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
            self._battle_transition_misses = 0
            # 最后一回合连续出牌时，出牌动画中的误点不应占用过场跳过配额。
            self._battle_transition_taps = 0
            # 过场已没有可操作 HUD，不能把背景文字当成剩余回合数。
            turn = self._read_turn_count(context, image)
            if turn is not None and (turn != self._hif_recognition_turn or self._extra_turn_transition):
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
            if self._paired_card is None and self._process_battle_drink_timing(context, turn):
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
                try:
                    no_playable = self._hif_no_playable_hand(context, image, results, current_turn=turn)
                except TypeError as exc:
                    if "current_turn" not in str(exc):
                        raise
                    no_playable = self._hif_no_playable_hand(context, image, results)
                if no_playable:
                    no_playable_reason = self._hif_skip_reason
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
                self._hif_log_changed("hand_flash", "HIF手牌: 检测到抽牌/强化白光动画帧，等待画面稳定")
                if not self._wait_running(context, self.CARD_HAND_POLL_INTERVAL):
                    return True
                continue
            self._hif_unusable_signature = None
            self._hif_unusable_count = 0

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
                if index in self._hif_detail_keys:
                    key, score = self._hif_detail_keys[index], 0.0
                    upgraded = self._hif_detail_upgraded.get(index)
                else:
                    key, score = self._identify_card_cached(context, image, index, box, self._hif_label_right(box, results))
                    upgraded = self._hif_last_upgraded
                identified.append({"box": box, "key": key, "score": score, "conf": conf, "upgraded": upgraded})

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
                continue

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
                self._followups is not None
                and self._followups.active
                and any(card.get("key") == self._followups.active for card in identified)
            )
            self._hud_snapshot = self._sample_hud_snapshot(
                context,
                image,
                pointer_checked=pointer_checked,
                full_power_checked=full_power_checked,
                sample_double_card_effect=need_repeat_double_check,
            )
            if self._paired_card is None and self._process_hud_drink_rules(context, self._hud_snapshot):
                self._reset_hif_recognition()
                self._sync_battle_session()
                continue
            drink_count_before = sum(self._drink_used_counts.values())
            decision = self._decide(context, identified)
            if decision['type'] == 'play' and self._prepare_sequence_before(context, decision):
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
                played = self._play_a_card(context, box)
                if not played:
                    self._hold_source = before_play
                    continue
                self._pending_drink_turn_delta = 0
                played_key = decision.get("key")
                if played_key:
                    self._card_played_counts[played_key] += 1
                self._paired_card = None
                self._paired_deadline = None
                self._schedule_sequence_after(decision)
                if self._followups is not None:
                    self._followup_skip_turn = None
                    self._followup_skip_deadline = None
                    self._followups.committed(decision.get('key'), decision.get('followup_role'))
                self._sync_battle_session()
            elif decision["type"] == "fallback":
                self._hold_source = None  # 兜底出牌不知道卡名，保留页按未知来源处理
                self._play_fallback(context, image, results)
                self._sync_battle_session()
            elif decision["type"] == "skip":
                real_useless = bool(useless)
                if real_useless and image is not None and hasattr(self, "_hif_partition_useless"):
                    real_useless = bool(self._hif_partition_useless(results, image)[0])
                if real_useless:
                    self._hif_skip_reason = (self._hif_skip_reason or "策略等待") + "；另有游戏内不可用牌"
                self._skip_round(context)
                self._sync_battle_session()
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

    def _check_battle_progress(self, context, image) -> bool:
        """Clicks/animations are not progress; confirmed turns, rollovers, plays, uses and skips are."""
        if common._hif_retry_network(context, image):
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
            logger.warning('HIF本战: 120秒无确认业务进展，进入30秒状态恢复；执行只读复位，不重放消费')
            self._reset_battle_stall_state()
            self._battle_recovery_deadline = now + 30
        if now >= self._battle_recovery_deadline:
            self._abort_battle_fatal(context, 'HIF本战: 30秒状态恢复仍无业务进展，保留现场停止')
        # The main loop handles known details, move/hold and result pages during this window.
        return False
