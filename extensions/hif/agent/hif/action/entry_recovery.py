"""HIF 入口恢复、单局战绩零点击采集、本战2败退联动与三态选拔回忆暂停状态机。"""
import re
import time
from pathlib import Path
from typing import Any, Optional

from utils import logger
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from extensions.hif import run_history
from extensions.hif.recovery import state as _hif_recovery

from . import common
from .shop import ProduceHIF__ProduceHIFConsultAuto
from .common import _hif_date_interrupt
from .schedule import ProduceHIF__ProduceHIFTrainAuto, ProduceHIF__ProduceHIFLessonAuto, ProduceHIF__ProduceHIFOptionAuto

_PROFESSION_NODE = 'ProduceHIF__ProduceHIFProfessionFlag'
_PROFESSION_BY_MAX_HIT = {
    1: '好调', 2: '集中', 3: '好印象', 4: '元気', 5: '全力', 6: '強気',
}
_RECALL_MODE_NODE = 'ProduceHIF__ProduceHIFRecallSwapModeFlag'
_RECALL_MODE_BY_MAX_HIT = {0: 'skip', 1: 'first', 2: 'always'}
_DEFEAT_POLICY_NODE = 'ProduceHIF__ProduceHIFFinalDefeatPolicyFlag'
_DEFEAT_POLICY_BY_MAX_HIT = {1: 'stop', 2: 'retry', 3: 'continue'}

# 完结/评价页零点击 OCR 区域（严格位于底部「完了する」「プロデュース履歴」按钮上方，绝不点击任何按钮）。
_SETTLEMENT_OCR_ROI = [0, 120, 720, 760]
_DEFEAT_SCORE_ROI = [0, 240, 720, 710]
_RETRY_COUNT_ROI = [340, 1045, 240, 85]
_RETRY_COUNT_EXPECT = r'(?:あと)?\d+回'

_active_run: Optional[run_history.RunRecordBuilder] = None
_active_run_entered_gameplay: bool = False
_recall_swap_state = run_history.RecallSwapState()
_HISTORY_ROOT_OVERRIDE: Optional[Path] = None


def _history_root() -> Path:
    return _HISTORY_ROOT_OVERRIDE if _HISTORY_ROOT_OVERRIDE is not None else Path(common.BASE_DIR)


def get_active_run() -> Optional[run_history.RunRecordBuilder]:
    return _active_run


def get_recall_swap_state() -> run_history.RecallSwapState:
    return _recall_swap_state


def reset_history_session(*, reset_recall: bool = True) -> None:
    """重置进程内当前局战绩构建器（供单测隔离与跨局复位使用）。"""
    global _active_run, _active_run_entered_gameplay
    _active_run = None
    _active_run_entered_gameplay = False
    if reset_recall:
        _recall_swap_state.reset()


def record_run_event(kind: str, detail: Any = '', **extra: Any) -> None:
    """向当前活动局追加紧凑事件摘要；若尚无活动局则静默忽略。"""
    if _active_run is not None and not _active_run.finalized:
        _active_run.record_event(kind, detail, **extra)


def _extract_task_id(argv) -> Optional[int]:
    detail = getattr(argv, 'task_detail', None)
    return getattr(detail, 'task_id', None)


def _read_node_max_hit(context, node_name: str) -> Optional[int]:
    getter = getattr(context, 'get_node_data', None)
    if not callable(getter):
        return None
    try:
        data = getter(node_name)
        if isinstance(data, dict) and data.get('max_hit') is not None:
            return int(data['max_hit'])
    except Exception:  # pylint: disable=broad-except
        return None
    return None


def _read_profession(context) -> str:
    hit = _read_node_max_hit(context, _PROFESSION_NODE)
    return _PROFESSION_BY_MAX_HIT.get(hit, '集中') if hit is not None else '集中'


def _read_recall_swap_mode(context) -> str:
    hit = _read_node_max_hit(context, _RECALL_MODE_NODE)
    return _RECALL_MODE_BY_MAX_HIT.get(hit, 'skip') if hit is not None else 'skip'


def _read_defeat_policy(context) -> str:
    hit = _read_node_max_hit(context, _DEFEAT_POLICY_NODE)
    return _DEFEAT_POLICY_BY_MAX_HIT.get(hit, 'stop') if hit is not None else 'stop'


def _ensure_active_run(context, argv, *, force_new: bool = False) -> run_history.RunRecordBuilder:
    global _active_run, _active_run_entered_gameplay
    task_id = _extract_task_id(argv)
    profession = _read_profession(context)
    need_new = (
        force_new
        or _active_run is None
        or _active_run.finalized
        or (task_id is not None and _active_run.task_id not in (None, task_id))
    )
    if need_new:
        _active_run = run_history.RunRecordBuilder(profession=profession, task_id=task_id)
        _active_run_entered_gameplay = False
    else:
        if task_id is not None and _active_run.task_id is None:
            _active_run.task_id = task_id
        _active_run.set_profession(profession)
    return _active_run


def _zero_click_ocr_results(context, image, roi: list[int], expected: str) -> list:
    """严格只读 OCR：绝不触发点击，失败时返回空列表以免影响正常结算流程。"""
    if image is None or common._hif_stopping(context):
        return []
    runner = getattr(context, 'run_recognition', None)
    if not callable(runner):
        return []
    try:
        reco = runner(
            'ProduceHIF__ProduceRecognitionScore',
            image,
            pipeline_override={
                'ProduceHIF__ProduceRecognitionScore': {
                    'recognition': 'OCR',
                    'roi': roi,
                    'expected': expected,
                }
            },
        )
    except Exception as error:  # pylint: disable=broad-except
        logger.warning(f'HIF战绩采集: 只读OCR异常 roi={roi} {error!r}')
        return []
    if not (reco and getattr(reco, 'hit', False)):
        return []
    results = getattr(reco, 'filtered_results', None) or ()
    return list(results)


def _capture_settlement_metrics(context, image) -> dict[str, Any]:
    """从当前完结/评价页零点击 OCR 提取总分与评价等级（严禁点击 プロデュース履歴）。"""
    results = _zero_click_ocr_results(context, image, _SETTLEMENT_OCR_ROI, r'[^\n]+')
    tokens = [getattr(item, 'text', '') or '' for item in results]
    return run_history.parse_settlement_ocr(tokens)


def _capture_defeat_exam2_score(context, image) -> Optional[int]:
    """从本战2败退结果页零点击读取「ログ」同排玩家分数。"""
    results = _zero_click_ocr_results(context, image, _DEFEAT_SCORE_ROI, r'ログ|日志|日誌|\d+')
    if not results:
        return None
    log_boxes = [
        item.box
        for item in results
        if getattr(item, 'box', None)
        and re.sub(r'\s', '', getattr(item, 'text', '') or '') in ('ログ', '日志', '日誌')
        and item.box[0] >= 600
    ]
    if len(log_boxes) != 1:
        return None
    log_box = log_boxes[0]
    scores: list[int] = []
    for item in results:
        box = getattr(item, 'box', None)
        if not box:
            continue
        text = re.sub(r'\s', '', getattr(item, 'text', '') or '')
        if not re.fullmatch(r'[0-9]+(?:[,，][0-9]{3})*', text):
            continue
        if (
            200 <= box[0]
            and box[0] + box[2] <= log_box[0]
            and abs(box[1] + box[3] / 2 - log_box[1] - log_box[3] / 2) < 40
        ):
            scores.append(int(re.sub(r'[^0-9]', '', text)))
    return scores[0] if len(scores) == 1 else None


def _retry_button_enabled(image, box) -> bool:
    """校验「再挑戦」按钮非置灰（灰度模板 challenge.png 在置灰时仍可能匹配）。

    可点击按钮底色为高亮白（min(BGR)>=220 占比>=0.45）或高亮橙；置灰按钮底色偏暗（约 150~195）则返回 False。
    """
    if image is None or not box:
        return True
    shape = getattr(image, 'shape', None)
    if not isinstance(shape, tuple) or len(shape) != 3 or shape[2] != 3:
        return True
    height, width = int(shape[0]), int(shape[1])
    x, y, bw, bh = int(box[0]), int(box[1]), int(box[2]), int(box[3])
    region = image[max(0, y):min(height, y + max(1, bh)), max(0, x):min(width, x + max(1, bw))]
    if region.size == 0:
        return False
    bright_white_ratio = float((region.min(axis=2) >= 220).mean())
    if bright_white_ratio >= 0.45:
        return True
    red = region[:, :, 2].astype(int)
    blue = region[:, :, 0].astype(int)
    orange_ratio = float(((red >= 210) & ((red - blue) >= 40)).mean())
    return orange_ratio >= 0.25


def _read_retry_remaining_count(context, image) -> Optional[int]:
    """只读 OCR 本战2再挑战按钮附近「あとN回」次数；未命中返回 None。"""
    results = _zero_click_ocr_results(context, image, _RETRY_COUNT_ROI, _RETRY_COUNT_EXPECT)
    if not results:
        return None
    joined = ''.join(getattr(item, 'text', '') or '' for item in results)
    match = re.search(r'(\d+)', joined)
    return int(match.group(1)) if match else None


def _click_argv_box(context, argv, *, delay: float = 0.5) -> bool:
    box = getattr(argv, 'box', None)
    if not box:
        return True
    try:
        cx = int(box[0]) + int(box[2]) // 2
        cy = int(box[1]) + int(box[3]) // 2
    except Exception:  # pylint: disable=broad-except
        cx, cy = int(box[0]), int(box[1])
    return common.click_running(context, cx, cy, delay=delay)


def _flush_active_run(
    context,
    argv,
    *,
    default_outcome: str = 'win',
    image: Any = None,
    save_screenshot: bool = True,
    root: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    global _active_run_entered_gameplay
    run = _ensure_active_run(context, argv, force_new=False)
    if run.finalized:
        return None
    target_root = root if root is not None else _history_root()
    if image is not None and default_outcome != 'stopped':
        metrics = _capture_settlement_metrics(context, image)
        screenshot_rel = (
            run_history.save_finish_screenshot(image, run.run_id, root=target_root)
            if save_screenshot
            else None
        )
        run.set_final_evaluation(
            final_score=metrics.get('final_score') if run.final_score is None else None,
            rank=metrics.get('rank') if run.rank is None else None,
            finish_screenshot=screenshot_rel,
        )
    if default_outcome == 'stopped':
        outcome = 'stopped'
    elif run.outcome in ('exam1_fail', 'exam2_fail'):
        outcome = run.outcome
    else:
        outcome = default_outcome
    run.set_outcome(outcome)
    try:
        written = run.flush(outcome=outcome, root=target_root)
    except Exception as error:  # pylint: disable=broad-except
        logger.warning(f'HIF战绩落盘失败（不影响正常结算流程）: {error!r}')
        return None
    _active_run_entered_gameplay = False
    if written is not None:
        logger.info(
            f"HIF战绩已记录: run_id={written['run_id']} profession={written['profession']} "
            f"outcome={written['outcome']} rank={written['rank']} final_score={written['final_score']} "
            f"duration={written['duration_sec']}s"
        )
    return written


def _flush_stopped_run_if_active(context, argv) -> Optional[dict[str, Any]]:
    """仅当本局已真正进入培育流程且尚未落盘时，在手动停止时安全写入 outcome='stopped'。"""
    if _active_run is None or _active_run.finalized or not _active_run_entered_gameplay:
        return None
    task_id = _extract_task_id(argv)
    if task_id is None or _active_run.task_id != task_id:
        return None
    return _flush_active_run(context, argv, default_outcome='stopped', image=None, save_screenshot=False)


def _clear_loop_page_hit_counts(context) -> None:
    """清空换页节点命中计数，避免单次续跑/循环重入时卡在 ProduceLastPage/ProduceNextPage 上限。"""
    clear = getattr(context, 'clear_hit_count', None)
    if not callable(clear):
        return
    for node in ('ProduceHIF__ProduceLastPage', 'ProduceHIF__ProduceNextPage'):
        try:
            clear(node)
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f'HIF入口循环重置: 清理 {node} 命中计数失败 {error!r}')


@AgentServer.custom_action('ProduceHIF__ProduceLoopResetAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceLoopResetAuto(CustomAction):
    """培育循环节点（ProduceLoop）入口重置：清理翻页节点的 max_hit 计数，兜底收口上一局并开启新局会话。"""

    def run(self, context, argv):
        common.check_stop(context)
        _clear_loop_page_hit_counts(context)
        # 防御性兜底：若同任务的上一局绕过完结/主页记录节点直接经 ProduceHIFMainScreenFlag 回到 ProduceLoop，
        # 先落盘上一局战绩并在本战2败退非继续策略下拦截新开局。
        task_id = _extract_task_id(argv)
        if (
            task_id is not None
            and _active_run is not None
            and not _active_run.finalized
            and _active_run_entered_gameplay
            and _active_run.task_id == task_id
        ):
            prior_outcome = _active_run.outcome
            _flush_active_run(context, argv, default_outcome='win', image=None, save_screenshot=False)
            if prior_outcome == 'exam2_fail' and _read_defeat_policy(context) != 'continue':
                override_next = getattr(context, 'override_next', None)
                if callable(override_next):
                    try:
                        override_next(
                            getattr(argv, 'node_name', None) or 'ProduceHIF__ProduceLoop',
                            ['ProduceHIF__ProduceHIFFinalDefeatStop'],
                        )
                    except Exception as error:  # pylint: disable=broad-except
                        logger.warning(f'HIF入口循环重置: 本战2败退停止覆盖失败: {error!r}')
                return True
        _ensure_active_run(context, argv, force_new=True)
        return True


@AgentServer.custom_action('ProduceHIF__RecallSwapPauseAuto')
@_hif_date_interrupt
class ProduceHIF__RecallSwapPauseAuto(CustomAction):
    """三态「HIF.选拔回忆」准备页暂停后记录状态；首局模式完成后自动禁用本任务后续局暂停。"""

    def run(self, context, argv):
        common.check_stop(context)
        mode = _read_recall_swap_mode(context)
        task_id = _extract_task_id(argv)
        run = _ensure_active_run(context, argv, force_new=False)
        if _recall_swap_state.should_pause(mode, task_id):
            count = _recall_swap_state.mark_paused(task_id)
            run.record_event('recall_swap_pause', mode=mode, count=count)
            logger.info(f'HIF选拔回忆: 已完成手动更换确认（模式={mode}，本任务第{count}次暂停）')
        if mode == 'first':
            override = getattr(context, 'override_pipeline', None)
            if callable(override):
                try:
                    override({'ProduceHIF__RecallSwapPause': {'enabled': False}})
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF选拔回忆: 关闭后续局暂停覆盖失败（仍由 max_hit=1 兜底）: {error!r}')
        return True


@AgentServer.custom_action('ProduceHIF__ProduceHIFDefeatObserveAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFDefeatObserveAuto(CustomAction):
    """本战2败退结果页：零点击采集本战2分数并标记 exam2_fail，再点击识别到的次へ按钮推进。"""

    def run(self, context, argv):
        common.check_stop(context)
        run = _ensure_active_run(context, argv, force_new=False)
        run.set_outcome('exam2_fail')
        score = None
        try:
            image = common._hif_nonbattle_screencap(context)
            score = _capture_defeat_exam2_score(context, image)
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f'HIF本战2败退采集异常（继续正常点击推进）: {error!r}')
        if score is not None:
            run.record_exam2_score(score)
        run.record_event('exam2_defeat', score=score)
        common.check_stop(context)
        _click_argv_box(context, argv, delay=0.5)
        common.check_stop(context)
        return True


@AgentServer.custom_action('ProduceHIF__ProduceHIFRetryRecordAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFRetryRecordAuto(CustomAction):
    """本战2败退自动再挑战：严格隔离本战1失败并校验按钮非置灰/有剩余次数，通过后再累计 exam2_retries 并点击。"""

    def run(self, context, argv):
        common.check_stop(context)
        node_name = getattr(argv, 'node_name', None) or 'ProduceHIF__ProduceHIFDefeatRetry'
        run = _ensure_active_run(context, argv, force_new=False)
        override_next = getattr(context, 'override_next', None)

        # 本战1失败与「HIF.本战2败退处理」彻底隔离：不误触发本战2重试、不增 exam2_retries、保留 exam1_fail。
        if run.outcome == 'exam1_fail':
            logger.info('HIF本战2再挑战: 当前局已标记本战1失败，跳过本战2自动再挑战并转入本战1结算')
            if callable(override_next):
                try:
                    override_next(
                        node_name,
                        [
                            '[JumpBack]ProduceHIF__ProduceNetworkRetry',
                            'ProduceHIF__DateRecover',
                            'ProduceHIF__ProduceHIFFailedEnd',
                            'ProduceHIF__ProduceHIFFailedStop',
                        ],
                    )
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF本战1失败隔离覆盖失败: {error!r}')
            return True

        image = None
        try:
            image = common._hif_nonbattle_screencap(context)
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f'HIF本战2再挑战: 按钮状态复核截图失败: {error!r}')
        common.check_stop(context)

        box = getattr(argv, 'box', None)
        remaining = _read_retry_remaining_count(context, image) if image is not None else None
        enabled = _retry_button_enabled(image, box)
        if remaining == 0 or not enabled:
            logger.warning(
                f'HIF本战2再挑战: 按钮已置灰或剩余0次（remaining={remaining}, enabled={enabled}），'
                '不累加计数，保留 exam2_fail 并转入終了结算'
            )
            run.set_outcome('exam2_fail')
            run.record_event('exam2_retry_exhausted', remaining=remaining)
            if callable(override_next):
                try:
                    override_next(
                        node_name,
                        [
                            '[JumpBack]ProduceHIF__ProduceNetworkRetry',
                            'ProduceHIF__DateRecover',
                            '[JumpBack]ProduceHIF__ProduceHideNotice',
                            'ProduceHIF__ProduceHIFDefeatEnd',
                            'ProduceHIF__ProduceHIFFailedStop',
                        ],
                    )
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF本战2再挑战降级转終了覆盖失败: {error!r}')
            return True

        run.increment_exam2_retries(1)
        run.set_outcome(None)
        run.record_event('exam2_retry', attempt=run.exam2_retries)
        logger.info(f'HIF本战2再挑战: 第{run.exam2_retries}次自动重试')
        _click_argv_box(context, argv, delay=0.5)
        common.check_stop(context)
        return True


@AgentServer.custom_action('ProduceHIF__ProduceHIFFailedMarkAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFFailedMarkAuto(CustomAction):
    """本战1/考试失败页零点击标记（不改变原有点击终止链路）。"""

    def run(self, context, argv):
        common.check_stop(context)
        run = _ensure_active_run(context, argv, force_new=False)
        if run.outcome != 'exam2_fail':
            run.set_outcome('exam1_fail')
            run.record_event('exam1_fail')
        return True


@AgentServer.custom_action('ProduceHIF__ProduceHIFRecordHistoryAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFRecordHistoryAuto(CustomAction):
    """完结/败退结算页零点击战绩采集与原子落盘（严禁点击 プロデュース履歴）。"""

    _HOME_FALLBACK_NODES = frozenset({
        'ProduceHIF__ProduceBackHome',
        'ProduceHIF__ProduceHIFFinalDefeatHome',
        'ProduceHIF__ProduceHIFMainScreenRecord',
        'ProduceHIF__ProduceHIFMainScreenFlag',
    })
    _STOP_OVERRIDE_HOME_NODES = frozenset({
        'ProduceHIF__ProduceBackHome',
        'ProduceHIF__ProduceHIFMainScreenRecord',
        'ProduceHIF__ProduceHIFMainScreenFlag',
    })

    def run(self, context, argv):
        if common._hif_stopping(context):
            _flush_stopped_run_if_active(context, argv)
            common.check_stop(context)
        node_name = getattr(argv, 'node_name', '') or ''
        is_home_fallback = node_name in self._HOME_FALLBACK_NODES
        default_outcome = 'exam2_fail' if 'Defeat' in node_name else 'win'

        # 若本战2败退后经共用回主页链路返回，且策略非「继续下一局」，改写后继直接停止任务。
        if (
            node_name in self._STOP_OVERRIDE_HOME_NODES
            and _active_run is not None
            and _active_run.outcome == 'exam2_fail'
            and _read_defeat_policy(context) != 'continue'
        ):
            override_next = getattr(context, 'override_next', None)
            if callable(override_next):
                try:
                    override_next(node_name, ['ProduceHIF__ProduceHIFFinalDefeatStop'])
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF本战2败退停止兜底覆盖失败: {error!r}')

        if _active_run is not None and _active_run.finalized:
            return True

        image = None
        if not is_home_fallback:
            try:
                image = common._hif_nonbattle_screencap(context)
            except Exception as error:  # pylint: disable=broad-except
                logger.warning(f'HIF战绩采集截图失败（仍落盘已有字段）: {error!r}')
            if common._hif_stopping(context):
                _flush_stopped_run_if_active(context, argv)
                common.check_stop(context)

        _flush_active_run(
            context,
            argv,
            default_outcome=default_outcome,
            image=image,
            save_screenshot=not is_home_fallback,
        )
        return True


@AgentServer.custom_action('ProduceHIF__DateRecoverAuto')
class ProduceHIF__DateRecoverAuto(CustomAction):
    def run(self, context, argv):
        state = _hif_recovery.bind(argv)
        state.date_requested = False
        deadline = time.monotonic() + 180
        phase, stable, previous, date_clicked = 'login', 0, None, False
        # These guards describe pre-login animations, not progress in the saved cultivation.
        ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
        for cls in (ProduceHIF__ProduceHIFLessonAuto, ProduceHIF__ProduceHIFOptionAuto):
            cls._recognition_gate_until = 0.0
            cls._recognition_screen_snapshot = None
        ProduceHIF__ProduceHIFConsultAuto._shop_finished_until = 0.0
        logger.warning('HIF日期变更: 返回标题并登录；从主界面正常继续育成，不跳过准备入口')

        def hit(node, image):
            result = context.run_recognition(node, image)
            return result if result and result.hit else None

        def act(node, result):
            if common._hif_stopping(context) or time.monotonic() >= deadline:
                return False
            action = context.run_action(node, result.box)
            if not action or not action.success:
                logger.error(f'HIF日期恢复: 动作未成功 {node}: {action}')
            return bool(action and action.success)

        try:
            while not common._hif_stopping(context) and time.monotonic() < deadline:
                image = context.tasker.controller.post_screencap().wait().get()
                if time.monotonic() >= deadline:
                    break
                retry = hit('ProduceHIF__ProduceNetworkRetry', image) if common._hif_network_dialog_possible(image) else None
                if retry:
                    if not act('ProduceHIF__ProduceNetworkRetry', retry):
                        break
                elif phase == 'login':
                    date, result = common._hif_date_screen(context, image)
                    home = hit('ProduceHIF__ProduceHomeFlag', image) if not date else None
                    if home:
                        # Bypass ProduceLoop (max_hit) and SkipPreparation without overriding saved options.
                        result = hit('ProduceHIF__ProduceContinue', image)
                        if not result:
                            return common._hif_failure(context, argv.node_name, '日期恢复', '主界面没有继续育成入口，不新开育成')
                        if not act('ProduceHIF__ProduceContinue', result):
                            break
                        phase = 'continue'
                    elif date == 'ProduceHIF__DateChanged':
                        if not date_clicked:
                            if not act(date, result):
                                break
                            date_clicked = True
                    else:
                        # HIF tasks load only their isolated resources, never the upstream startup bundle.
                        startup = context.get_node_data('ProduceHIF__StartUpTestScreen')
                        if not startup:
                            return common._hif_failure(context, argv.node_name, '日期恢复',
                                                'HIF登录恢复节点 ProduceHIF__StartUpTestScreen 不存在')
                        for candidate in startup.get('next', []):
                            node = candidate['name'] if isinstance(candidate, dict) else candidate.split(']')[-1]
                            if node == 'ProduceHIF__ClickCenter' and date != 'ProduceHIF__DateTitle':
                                continue
                            result = hit(node, image)
                            if result:
                                if not act(node, result):
                                    return common._hif_failure(context, argv.node_name, '日期恢复', f'登录动作失败: {node}')
                                if node == 'ProduceHIF__StartUpGetFriendPoints':
                                    phase = 'friend_close'
                                break
                elif phase == 'friend_close':
                    result = hit('ProduceHIF__StartUpCloseButton', image)
                    if result:
                        if not act('ProduceHIF__StartUpCloseButton', result):
                            break
                        phase = 'login'
                elif phase == 'continue':
                    result = hit('ProduceHIF__ProduceChooseContinue', image)
                    if result:
                        if not act('ProduceHIF__ProduceChooseContinue', result):
                            break
                        phase = 'verify'
                    elif common._hif_safe_scene(context, image, exclude=('ProduceHIFMainScreenFlag', 'ProduceContinue')):
                        phase = 'verify'
                else:
                    scene = common._hif_safe_scene(context, image, exclude=('ProduceHIFMainScreenFlag', 'ProduceContinue'))
                    stable = stable + 1 if scene and scene == previous else (1 if scene else 0)
                    previous = scene
                    if stable >= 3:
                        if time.monotonic() >= deadline or common._hif_stopping(context):
                            break
                        state.reset(state.task_id)
                        logger.info(f'HIF日期恢复成功: 已确认育成画面 {scene}，重新进入HIF识别')
                        return True
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not common.wait_running(context, min(0.5, remaining)):
                    break
        except Exception as error:
            return common._hif_failure(context, argv.node_name, '日期恢复', f'恢复异常: {error!r}')
        if common._hif_stopping(context):
            return False
        return common._hif_failure(context, argv.node_name, '日期恢复', '180秒内未能完成登录及续育')


@AgentServer.custom_action('ProduceHIF__ProduceHIFEntryObserveAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFEntryObserveAuto(CustomAction):
    _cleared_task_id = None

    def run(self, context, argv):
        global _active_run_entered_gameplay
        state = _hif_recovery.bind(argv)
        if common._hif_stopping(context):
            _flush_stopped_run_if_active(context, argv)
            return True
        _ensure_active_run(context, argv, force_new=False)
        _active_run_entered_gameplay = True
        if state.task_id is not None and self.__class__._cleared_task_id != state.task_id:
            _clear_loop_page_hit_counts(context)
            self.__class__._cleared_task_id = state.task_id
        if _hif_recovery.pending:
            return common._hif_failure(context, argv.node_name, _hif_recovery.pending, '提交结果未确认，禁止入口重放')
        if _hif_recovery.deadline is not None and _hif_recovery.now() >= _hif_recovery.deadline:
            return True  # The expiration candidate terminates without another scene recovery.
        if _hif_recovery.deadline is not None or _hif_recovery.entry_recovered:
            frame = common._hif_nonbattle_screencap(context)
            scene = common._hif_safe_scene(context, frame)
            if scene and scene != _hif_recovery.entry_scene and common._hif_observe_result(
                    context, lambda image: common._hif_safe_scene(context, image) == scene):
                _hif_recovery.progress(('已确认场景', scene))
                _hif_recovery.entry_scene = scene
        return True


@AgentServer.custom_action('ProduceHIF__ProduceHIFRecoveryExpiredAction')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFRecoveryExpiredAction(CustomAction):
    def run(self, context, argv):
        return common._hif_timeout(context, argv.node_name, '点击前重识别', '30秒恢复预算耗尽')


@AgentServer.custom_action('ProduceHIF__ProduceHIFEntryRecoveryAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFEntryRecoveryAuto(CustomAction):
    def run(self, context, argv):
        state = _hif_recovery.bind(argv)
        if common._hif_stopping(context):
            return True
        if state.pending:
            return common._hif_failure(context, argv.node_name, state.pending, '禁止重放提交')
        if state.entry_recovered:
            # 同一步骤再次入口超时：只读宽限，次数由 grace 限制。
            return common._hif_timeout(context, argv.node_name, str(state.step), '主入口重复超时')
        state.entry_recovered = True
        deadline, previous, stable = state.now() + 30, None, 0
        while not common._hif_stopping(context) and state.now() < deadline:
            if state.deadline is not None and state.now() >= state.deadline:
                break
            image = common._hif_nonbattle_screencap(context)
            scene = common._hif_safe_scene(context, image, deadline=deadline)
            stable = stable + 1 if scene and scene == previous else (1 if scene else 0)
            previous = scene
            if stable >= 3:
                state.entry_scene = scene
                logger.warning(f'HIF重新识别: 主入口超时后已稳定确认 {scene}，返回入口；不执行恢复点击')
                return True
            if not common.wait_running(context, 0.5):
                break
        if common._hif_stopping(context):
            return True
        return common._hif_timeout(context, argv.node_name, str(state.step), '主入口30秒恢复未确认安全页面')
