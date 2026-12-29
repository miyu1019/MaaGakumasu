"""HIF 入口恢复、单局战绩零点击采集、本战2败退联动与三态选拔回忆暂停状态机。"""
import re
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace as _SimpleNamespace
from typing import Any, Optional

try:
    import numpy as np
except ImportError:  # pragma: no cover - 隔离单测桩环境降级
    np = None

from utils import logger
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

try:
    from maa.custom_recognition import CustomRecognition
except ImportError:  # pragma: no cover - 隔离单测桩环境未注入 maa.custom_recognition 时降级
    class CustomRecognition:  # type: ignore[no-redef]
        AnalyzeArg = object
        AnalyzeResult = _SimpleNamespace


class _FallbackRecoServer:
    @staticmethod
    def custom_recognition(_name: str):
        return lambda cls: cls


_RecoServer = AgentServer if callable(getattr(AgentServer, 'custom_recognition', None)) else _FallbackRecoServer

from extensions.hif import run_history
from extensions.hif.recovery import state as _hif_recovery

from . import common, deck
from .battle import ProduceHIF__ProduceCardsAuto
from .shop import ProduceHIF__ProduceHIFConsultAuto
from .common import _hif_date_interrupt
from .schedule import (
    ProduceHIF__ProduceHIFTrainAuto,
    ProduceHIF__ProduceHIFRestAuto,
    ProduceHIF__ProduceHIFLessonAuto,
    ProduceHIF__ProduceHIFOptionAuto,
    ProduceHIF__ProduceHIFReChallengeAuto,
)

_PROFESSION_NODE = 'ProduceHIF__ProduceHIFProfessionFlag'
_PROFESSION_BY_MAX_HIT = {
    1: '好调', 2: '集中', 3: '好印象', 4: '元気', 5: '全力', 6: '強気',
}
_RECALL_MODE_NODE = 'ProduceHIF__ProduceHIFRecallSwapModeFlag'
_RECALL_MODE_BY_MAX_HIT = {0: 'skip', 1: 'first', 2: 'always'}
_DEFEAT_POLICY_NODE = 'ProduceHIF__ProduceHIFFinalDefeatPolicyFlag'
_DEFEAT_POLICY_BY_MAX_HIT = {1: 'stop', 2: 'retry', 3: 'continue'}
_LOOP_NODE = 'ProduceHIF__ProduceLoop'
_ROUND_PROGRESS_NODE = 'ProduceHIF__ProduceRoundProgress'

# 完结/评价页零点击 OCR 区域（严格位于底部「完了する」「プロデュース履歴」按钮上方，绝不点击任何按钮）。
_SETTLEMENT_OCR_ROI = [0, 120, 720, 860]
_FINAL_EVAL_HEADING_ROI = [0, 80, 720, 190]
_FINAL_EVAL_HEADING_EXPECT = r'最終プロデュース評価|選抜試験評価'
_FINAL_EVAL_SCORE_BASE_Y = 800
_FINAL_EVAL_RANK_BASE_Y = 310
_DEFEAT_SCORE_ROI = [0, 240, 720, 710]
_DEFEAT_HEADING_ROI = [0, 0, 270, 220]
_DEFEAT_LOG_MIN_X = 550
_DEFEAT_ROW_CENTERS = (310, 490, 670, 850)
_DEFEAT_ROW_TOLERANCE = 55
_CHANGE_RESULT_ROI = [40, 930, 640, 141]
_RETRY_COUNT_ROI = [340, 1045, 240, 85]
_RETRY_COUNT_EXPECT = r'(?:あと)?\d+回'

_active_run: Optional[run_history.RunRecordBuilder] = None
_active_run_entered_gameplay: bool = False
_recall_swap_state = run_history.RecallSwapState()
_round_progress_state = run_history.RoundProgressTracker()
_HISTORY_ROOT_OVERRIDE: Optional[Path] = None
_DIRTY_DEFEAT_RETRY_NEXT: set[tuple[Optional[int], str]] = set()
_FINAL_NEXT_BOX_CACHE_TTL = 0.5
# 单槽同帧缓存: (ctx_ref_or_none, scope_key, shape, roi_bytes, expires_at, next_box)
_FINAL_NEXT_BOX_CACHE = None


def _history_root() -> Path:
    return _HISTORY_ROOT_OVERRIDE if _HISTORY_ROOT_OVERRIDE is not None else Path(common.BASE_DIR)


def get_active_run() -> Optional[run_history.RunRecordBuilder]:
    return _active_run


ProduceHIF__ProduceHIFReChallengeAuto._active_run_getter = staticmethod(get_active_run)


def get_recall_swap_state() -> run_history.RecallSwapState:
    return _recall_swap_state


def get_round_progress_state() -> run_history.RoundProgressTracker:
    return _round_progress_state


def reset_history_session(*, reset_recall: bool = True, reset_progress: bool = True) -> None:
    global _active_run, _active_run_entered_gameplay, _FINAL_NEXT_BOX_CACHE
    _active_run = None
    _active_run_entered_gameplay = False
    _DIRTY_DEFEAT_RETRY_NEXT.clear()
    _FINAL_NEXT_BOX_CACHE = None
    if reset_recall:
        _recall_swap_state.reset()
    if reset_progress:
        _round_progress_state.reset()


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
        if isinstance(data, dict):
            raw = data.get('max_hit')
            if raw is not None and not isinstance(raw, bool):
                return int(raw)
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


def _capture_final_evaluation_metrics(context, image) -> dict[str, Any]:
    """在「最終プロデュース評価」页按标题 y 偏移零点击预采培育评价分与评级（绝不点击 プロデュース履歴）。"""
    headings = _zero_click_ocr_results(context, image, list(_FINAL_EVAL_HEADING_ROI), _FINAL_EVAL_HEADING_EXPECT)
    valid_headings = [
        item for item in headings
        if getattr(item, 'box', None)
        and getattr(item, 'score', 1.0) >= 0.8
        and 80 <= item.box[1] <= 270
        and re.search(_FINAL_EVAL_HEADING_EXPECT, re.sub(r'\s+', '', unicodedata.normalize('NFKC', getattr(item, 'text', '') or '')))
    ]
    offset = 0
    if len(valid_headings) == 1:
        offset = max(-45, min(45, int(valid_headings[0].box[1]) - 165))
    score_roi = [175, _FINAL_EVAL_SCORE_BASE_Y + offset, 370, 115]
    rank_roi = [165, _FINAL_EVAL_RANK_BASE_Y + offset, 390, 420]
    score_items = _zero_click_ocr_results(context, image, score_roi, r'[^\n]+')
    rank_items = _zero_click_ocr_results(context, image, rank_roi, r'[^\n]+')
    parsed = run_history.parse_final_evaluation_ocr(score_items, rank_items)
    if parsed.get('ocr_rank') and parsed.get('rank') and parsed['ocr_rank'] != parsed['rank']:
        logger.info(
            f"HIF最终评价预采: OCR评级={parsed['ocr_rank']} 按评价分={parsed['final_score']} 校验修正为 {parsed['rank']}"
        )
    return {'final_score': parsed.get('final_score'), 'rank': parsed.get('rank')}


def _parse_plain_int_score(raw: str) -> Optional[int]:
    cleaned = re.sub(r'\s+', '', unicodedata.normalize('NFKC', raw or '')).replace('，', ',')
    if not re.fullmatch(r'(?:[0-9]{1,8}|[0-9]{1,3}(?:,[0-9]{3})+)', cleaned):
        return None
    return int(cleaned.replace(',', ''))


def _capture_defeat_exam2_score(context, image, *, exam1_score: Optional[int] = None) -> Optional[int]:
    """从本战2败退结果页零点击读取「ログ」同排玩家本战2得分；双段（总分+本战2分）取末段，防误写两轮总分。"""
    results = _zero_click_ocr_results(context, image, _DEFEAT_SCORE_ROI, r'ロ\s*グ|日\s*志|日\s*誌|[+＋0-9０-９]')
    if not results:
        return None
    log_boxes = [
        item.box
        for item in results
        if getattr(item, 'box', None)
        and getattr(item, 'score', 1.0) >= 0.8
        and re.sub(r'\s', '', unicodedata.normalize('NFKC', getattr(item, 'text', '') or '')) in ('ログ', '日志', '日誌')
        and item.box[0] >= _DEFEAT_LOG_MIN_X
        and 250 < item.box[1] < 1080
    ]
    if len(log_boxes) != 1:
        return None
    log_box = log_boxes[0]
    log_cy = log_box[1] + log_box[3] / 2.0
    row_items = []
    for item in results:
        box = getattr(item, 'box', None)
        if not box or getattr(item, 'score', 1.0) < 0.8:
            continue
        if (
            195 <= box[0]
            and box[0] + box[2] <= log_box[0]
            and abs(box[1] + box[3] / 2.0 - log_cy) < 40
        ):
            normalized = re.sub(r'\s+', '', unicodedata.normalize('NFKC', getattr(item, 'text', '') or ''))
            normalized = normalized.replace('＋', '+').replace('，', ',')
            if normalized and re.fullmatch(r'[0-9,+]+', normalized):
                row_items.append((box[0], normalized))
    if not row_items:
        return None
    row_items.sort(key=lambda pair: pair[0])
    joined = ''.join(text for _, text in row_items)
    if '+' in joined:
        parts = joined.split('+')
        if len(parts) != 2:
            return None
        values = [_parse_plain_int_score(part) for part in parts]
        if None in values or values[0] < values[1]:
            return None
        return values[-1]

    # 无 '+' 号：先尝试按独立分数框判断双段（防 OCR 漏掉小加号），再做单段安全回退。
    parsed_tokens = [_parse_plain_int_score(text) for _, text in row_items]
    if any(val is None for val in parsed_tokens):
        return None
    if len(parsed_tokens) == 2:
        total_val, bonus_val = parsed_tokens[0], parsed_tokens[1]
        return bonus_val if total_val >= bonus_val else None
    if len(parsed_tokens) == 1:
        sole = parsed_tokens[0]
        if exam1_score is not None and sole > exam1_score:
            return None
        return sole
    return None


def _retry_button_enabled(image, box) -> bool:
    """校验「再挑戦」按钮非置灰（高亮白或高亮橙底色），防灰度模板误匹配置灰按钮。"""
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


def _emit_round_progress(context, argv, written: dict[str, Any]) -> Optional[dict[str, Any]]:
    outcome = written.get('outcome')
    if outcome not in run_history.COMPLETION_PROGRESS_OUTCOMES:
        return None
    task_id = _extract_task_id(argv)
    if task_id is None and _active_run is not None:
        task_id = _active_run.task_id
    max_hit = _read_node_max_hit(context, _LOOP_NODE)
    event = _round_progress_state.record_completion(
        task_id=task_id,
        run_id=str(written.get('run_id') or ''),
        outcome=outcome,
        max_hit=max_hit,
    )
    if event is None:
        return None
    runner = getattr(context, 'run_task', None)
    if callable(runner):
        logger.debug(event['log_text'])
        try:
            runner(
                _ROUND_PROGRESS_NODE,
                {
                    _ROUND_PROGRESS_NODE: {
                        'focus': {
                            'Node.Action.Succeeded': event['focus_text'],
                            'hif_round_progress': event['payload'],
                        }
                    }
                },
            )
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f'HIF培育次数: 上报进度失败: {error!r}')
    else:
        logger.info(event['log_text'])
    return event['payload']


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
        need_score = run.final_score is None
        need_rank = run.rank is None
        metrics = _capture_settlement_metrics(context, image) if (need_score or need_rank) else {}
        screenshot_rel = (
            run_history.save_finish_screenshot(image, run.run_id, root=target_root)
            if save_screenshot and run.finish_screenshot is None
            else None
        )
        run.set_final_evaluation(
            final_score=metrics.get('final_score') if need_score else None,
            rank=metrics.get('rank') if need_rank else None,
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
        _emit_round_progress(context, argv, written)
    return written


def _flush_stopped_run_if_active(context, argv) -> Optional[dict[str, Any]]:
    global _active_run_entered_gameplay
    if _active_run is None or _active_run.finalized or not _active_run_entered_gameplay:
        return None
    task_id = _extract_task_id(argv)
    if task_id is None or _active_run.task_id != task_id:
        return None
    if _active_run.checkpoint_saved:  # 已预采最终评价，保留原结局且不计完成进度
        _active_run.finalized = True
        _active_run_entered_gameplay = False
        return None
    return _flush_active_run(context, argv, default_outcome='stopped', image=None, save_screenshot=False)


def _flush_abandoned_run(
    run: run_history.RunRecordBuilder,
    *,
    root: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """跨 task_id 补录被外部/看门狗中断的旧局为 outcome='stopped'（保旧局字段、已预采终评不覆盖、绝不扣次）。"""
    global _active_run_entered_gameplay
    if run.finalized:
        return None
    if run.checkpoint_saved:
        run.finalized = True
        _active_run_entered_gameplay = False
        return None
    target_root = root if root is not None else _history_root()
    run.set_outcome('stopped')
    try:
        written = run.flush(outcome='stopped', root=target_root)
    except Exception as error:  # pylint: disable=broad-except
        logger.warning(f'HIF战绩补录中断局失败（不影响新局启动）: {error!r}')
        return None
    _active_run_entered_gameplay = False
    if written is not None:
        logger.info(
            f"HIF战绩已补录中断局: run_id={written['run_id']} prev_task_id={run.task_id} "
            f"profession={written['profession']} outcome={written['outcome']} duration={written['duration_sec']}s"
        )
    return written


def _clear_click_1_hit_count(context) -> None:
    """刷新兜底过场点击 ProduceHIF__Click_1 的分段命中预算，异常降级记日志不阻断主流程。"""
    clear = getattr(context, 'clear_hit_count', None)
    if not callable(clear):
        return
    try:
        clear('ProduceHIF__Click_1')
    except Exception as error:  # pylint: disable=broad-except
        logger.warning(f'HIF入口状态重置: 清理 ProduceHIF__Click_1 命中计数失败 {error!r}')


def _clear_loop_page_hit_counts(context) -> None:
    """清空跨局有上限节点命中计数（翻页及防活锁兜底点击/跳过演出），避免多局连刷耗尽 max_hit 预算。"""
    clear = getattr(context, 'clear_hit_count', None)
    if not callable(clear):
        return
    for node in (
        'ProduceHIF__ProduceLastPage',
        'ProduceHIF__ProduceNextPage',
        'ProduceHIF__Click_1',
        'ProduceHIF__ProduceSkipShow',
    ):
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
        if task_id is not None:
            for clear_name in ('clear_task_stamina_max', 'clear_task_battle_session'):
                clear_fn = getattr(common, clear_name, None)
                if callable(clear_fn):
                    clear_fn(task_id=task_id)
        _round_progress_state.ensure_task(task_id)
        if _active_run is not None and not _active_run.finalized and _active_run_entered_gameplay:
            if task_id is not None and _active_run.task_id == task_id:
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
            elif _active_run.task_id is not None and task_id != _active_run.task_id:
                _flush_abandoned_run(_active_run)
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
            score = _capture_defeat_exam2_score(context, image, exam1_score=run.exam1_score)
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f'HIF本战2败退采集异常（继续正常点击推进）: {error!r}')
        if score is not None:
            run.record_exam2_score(score)
        run.record_event('exam2_defeat', score=score)
        common.check_stop(context)
        _clear_click_1_hit_count(context)
        _click_argv_box(context, argv, delay=0.5)
        common.check_stop(context)
        return True


@AgentServer.custom_action('ProduceHIF__ProduceHIFRetryRecordAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFRetryRecordAuto(CustomAction):
    """本战2败退自动再挑战：严格隔离本战1失败并校验按钮非置灰/有剩余次数，通过后再累计 exam2_retries 并点击。"""

    _DEFAULT_RETRY_NEXT = [
        '[JumpBack]ProduceHIF__ProduceNetworkRetry',
        'ProduceHIF__DateRecover',
        '[JumpBack]ProduceHIF__ProduceHideNotice',
        '[JumpBack]ProduceHIF__ProduceHIFRetryConfirm',
        'ProduceHIF__ProduceHIFRetryBattleReady',
    ]

    def run(self, context, argv):
        common.check_stop(context)
        node_name = getattr(argv, 'node_name', None) or 'ProduceHIF__ProduceHIFDefeatRetry'
        dirty_key = (_extract_task_id(argv), node_name)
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
                    _DIRTY_DEFEAT_RETRY_NEXT.add(dirty_key)
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF本战1失败隔离覆盖失败: {error!r}')
            return True

        # SKIP本战2 优先级高于本战2自动再挑战，避免循环烧光全部再挑战次数。
        if ProduceHIF__ProduceCardsAuto._load_hif_battle_skip(context, 2):
            logger.info('HIF本战2再挑战: SKIP本战2已开启，忽略再挑战并转入終了结算')
            run.set_outcome('exam2_fail')
            run.record_event('exam2_retry_skipped_by_battle2_skip')
            if callable(override_next):
                try:
                    override_next(
                        node_name,
                        [
                            '[JumpBack]ProduceHIF__ProduceNetworkRetry',
                            'ProduceHIF__DateRecover',
                            '[JumpBack]ProduceHIF__ProduceHideNotice',
                            'ProduceHIF__ProduceHIFDefeatEnd',
                            'ProduceHIF__ProduceHIFDefeatStop',
                        ],
                    )
                    _DIRTY_DEFEAT_RETRY_NEXT.add(dirty_key)
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF本战2再挑战SKIP覆盖失败: {error!r}')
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
                            'ProduceHIF__ProduceHIFDefeatStop',
                        ],
                    )
                    _DIRTY_DEFEAT_RETRY_NEXT.add(dirty_key)
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF本战2再挑战降级转終了覆盖失败: {error!r}')
            return True

        # 多局同任务中若前序局曾覆写过本节点 next（如 exam1_fail/降级），正常重试前必须显式还原默认重战等待链。
        live_next = None
        getter = getattr(context, 'get_node_data', None)
        if callable(getter):
            try:
                node_data = getter(node_name)
                if isinstance(node_data, dict) and isinstance(node_data.get('next'), list):
                    live_next = node_data['next']
            except Exception:  # pylint: disable=broad-except
                live_next = None
        if callable(override_next) and (
            dirty_key in _DIRTY_DEFEAT_RETRY_NEXT
            or (live_next is not None and live_next != self._DEFAULT_RETRY_NEXT)
        ):
            try:
                override_next(node_name, list(self._DEFAULT_RETRY_NEXT))
                _DIRTY_DEFEAT_RETRY_NEXT.discard(dirty_key)
            except Exception as error:  # pylint: disable=broad-except
                logger.warning(f'HIF本战2再挑战恢复默认等待链覆盖失败: {error!r}')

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
        _clear_click_1_hit_count(context)
        return True


@AgentServer.custom_action('ProduceHIF__ProduceHIFRecordHistoryAuto')
@_hif_date_interrupt
class ProduceHIF__ProduceHIFRecordHistoryAuto(CustomAction):
    """最终评价页零点击预采与完结/败退结算页原子落盘（严禁点击 プロデュース履歴）。"""

    _PRECAPTURE_RATING_NODE = 'ProduceHIF__ProduceHIFFinalRatingFlag'
    _PRECAPTURE_RATING_NODES = frozenset({
        'ProduceHIF__ProduceHIFFinalRatingFlag',
        'ProduceHIF__ProduceHIFDefeatFinalRatingFlag',
        'ProduceHIF__ProduceHIFEndFinalRatingFlag',
    })
    _PRECAPTURE_MAX_RETRIES = 2
    _PRECAPTURE_RETRY_DELAY = 0.45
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

        # 普通结果页点次へ：若为本战1结果页且尚未记录 exam1_score，零点击顺手采集后再点次へ。
        if node_name == 'ProduceHIF__ProduceHIFNextFlag':
            run = _ensure_active_run(context, argv, force_new=False)
            if not run.finalized and run.exam1_score is None:
                try:
                    image = common._hif_nonbattle_screencap(context)
                    if common._hif_stopping(context):
                        _flush_stopped_run_if_active(context, argv)
                        common.check_stop(context)
                    rechallenge = ProduceHIF__ProduceHIFReChallengeAuto()
                    top = rechallenge._ocr(context, image, rechallenge.ROUND1_ROI, rechallenge.ROUND1_EXPECT)
                    if top:
                        score = rechallenge._read_my_score(context, image)
                        if score is not None:
                            run.record_exam1_score(score)
                            run.record_event('exam1_result', score=score)
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF本战1结果采集异常（继续点击次へ）: {error!r}')
            common.check_stop(context)
            _clear_click_1_hit_count(context)
            _click_argv_box(context, argv, delay=0.5)
            common.check_stop(context)
            return True

        # 本战2优胜结果页：零点击采集本战2分数并记录事件，再点击识别到的次へ按钮推进演出/结算。
        if node_name == 'ProduceHIF__ProduceHIFFinalVictory':
            run = _ensure_active_run(context, argv, force_new=False)
            score = None
            try:
                image = common._hif_nonbattle_screencap(context)
                if common._hif_stopping(context):
                    _flush_stopped_run_if_active(context, argv)
                    common.check_stop(context)
                score = _capture_defeat_exam2_score(context, image, exam1_score=run.exam1_score)
            except Exception as error:  # pylint: disable=broad-except
                logger.warning(f'HIF本战2优胜采集异常（继续正常点击推进）: {error!r}')
            if score is not None:
                run.record_exam2_score(score)
            run.record_event('exam2_victory', score=score)
            common.check_stop(context)
            _clear_click_1_hit_count(context)
            _click_argv_box(context, argv, delay=0.5)
            common.check_stop(context)
            return True

        # 预采成功即落盘并截最终评价图，保持 finalized=False 不扣次
        if node_name in self._PRECAPTURE_RATING_NODES:
            run = _ensure_active_run(context, argv, force_new=False)
            if not run.finalized:
                try:
                    image = common._hif_nonbattle_screencap(context)
                    if common._hif_stopping(context):
                        _flush_stopped_run_if_active(context, argv)
                        common.check_stop(context)
                    metrics = _capture_final_evaluation_metrics(context, image)
                    retries = 0
                    while (
                        metrics.get('final_score') is None
                        and metrics.get('rank') is None
                        and retries < self._PRECAPTURE_MAX_RETRIES
                    ):
                        if not common.wait_running(context, self._PRECAPTURE_RETRY_DELAY):
                            _flush_stopped_run_if_active(context, argv)
                            common.check_stop(context)
                            break
                        retries += 1
                        try:
                            retry_image = common._hif_nonbattle_screencap(context)
                        except Exception as retry_err:  # pylint: disable=broad-except
                            logger.warning(f'HIF最终评价预采第{retries}次重截屏失败: {retry_err!r}')
                            break
                        if common._hif_stopping(context):
                            _flush_stopped_run_if_active(context, argv)
                            common.check_stop(context)
                        if retry_image is None:
                            break
                        image = retry_image
                        metrics = _capture_final_evaluation_metrics(context, image)
                    if metrics.get('final_score') is not None or metrics.get('rank') is not None:
                        target_root = _history_root()
                        screenshot_rel = run_history.save_finish_screenshot(
                            image, run.run_id, root=target_root
                        )
                        run.set_final_evaluation(
                            final_score=metrics.get('final_score'),
                            rank=metrics.get('rank'),
                            finish_screenshot=screenshot_rel,
                        )
                        precapture_outcome = (
                            run.outcome
                            if run.outcome in ('exam1_fail', 'exam2_fail')
                            else ('exam2_fail' if 'Defeat' in node_name else 'win')
                        )
                        try:
                            run.save_checkpoint(outcome=precapture_outcome, root=target_root)
                        except Exception as error:  # pylint: disable=broad-except
                            logger.warning(f'HIF最终评价预采落盘失败: {error!r}')
                        logger.info(
                            f"HIF最终评价预采: rank={run.rank} final_score={run.final_score}"
                        )
                except Exception as error:  # pylint: disable=broad-except
                    logger.warning(f'HIF最终评价预采异常: {error!r}')
            common.check_stop(context)
            _clear_click_1_hit_count(context)
            _click_argv_box(context, argv, delay=0.3)
            common.check_stop(context)
            return True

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
            _clear_click_1_hit_count(context)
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
        _clear_click_1_hit_count(context)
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
        ProduceHIF__ProduceHIFRestAuto._clear_recognition_gate()
        for cls in (ProduceHIF__ProduceHIFLessonAuto, ProduceHIF__ProduceHIFOptionAuto):
            cls._recognition_gate_until = 0.0
            cls._recognition_screen_snapshot = None
        ProduceHIF__ProduceHIFConsultAuto._shop_finished_until = 0.0
        deck.ProduceHIF__ProduceHIFExchangeAuto._clear_active_exchange_guard()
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
        if _hif_recovery.pending:
            return common._hif_failure(context, argv.node_name, _hif_recovery.pending, '提交结果未确认，禁止入口重放')
        if _hif_recovery.deadline is not None and _hif_recovery.now() >= _hif_recovery.deadline:
            return True  # The expiration candidate terminates without another scene recovery.
        cleared_loop = False
        if (
            not _hif_recovery.entry_recovered
            and state.task_id is not None
            and self.__class__._cleared_task_id != state.task_id
        ):
            _clear_loop_page_hit_counts(context)
            self.__class__._cleared_task_id = state.task_id
            cleared_loop = True
        click_1_cleared = cleared_loop
        if not click_1_cleared and not _hif_recovery.entry_recovered:
            _clear_click_1_hit_count(context)
            click_1_cleared = True
        if _hif_recovery.deadline is not None or _hif_recovery.entry_recovered:
            frame = common._hif_nonbattle_screencap(context)
            scene = common._hif_safe_scene(context, frame)
            if scene and scene != _hif_recovery.entry_scene and common._hif_observe_result(
                    context, lambda image: common._hif_safe_scene(context, image) == scene):
                _hif_recovery.progress(('已确认场景', scene))
                _hif_recovery.entry_scene = scene
                if not click_1_cleared and not _hif_recovery.entry_recovered:
                    _clear_click_1_hit_count(context)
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


@_RecoServer.custom_recognition('ProduceHIF__ProduceChangeResultAuto')
class ProduceHIF__ProduceChangeResultAuto(CustomRecognition):
    """识别技能卡变换完成浮层卡下方文案，按 y 排序多行拼接兼容「チェンジ」后折行。"""

    ROI = list(_CHANGE_RESULT_ROI)
    MIN_OCR_SCORE = 0.8
    DISMISS_BOX = [480, 150, 1, 1]

    def analyze(self, context, argv):
        image = getattr(argv, 'image', None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '截图不可用'})
        runner = getattr(context, 'run_recognition', None)
        if not callable(runner):
            return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '无识别器'})
        try:
            reco = runner(
                'ProduceHIF__ProduceRecognitionScore',
                image,
                pipeline_override={
                    'ProduceHIF__ProduceRecognitionScore': {
                        'recognition': 'OCR',
                        'roi': list(self.ROI),
                        'expected': r'[^\n]+',
                    }
                },
            )
        except Exception as error:  # pylint: disable=broad-except
            logger.warning(f'HIF换牌结果浮层识别异常: {error!r}')
            return CustomRecognition.AnalyzeResult(box=None, detail={'detail': f'异常:{error!r}'})
        if not reco:
            return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '未识别到文字'})
        items = list(getattr(reco, 'filtered_results', None) or getattr(reco, 'all_results', None) or ())
        if not items:
            return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '无OCR候选'})
        eligible = [
            item for item in items
            if getattr(item, 'score', 1.0) >= self.MIN_OCR_SCORE and getattr(item, 'box', None)
        ]
        eligible.sort(key=lambda item: (item.box[1], item.box[0]))
        joined = ''.join(
            ''.join(unicodedata.normalize('NFKC', getattr(item, 'text', '') or '').split())
            for item in eligible
        )
        if 'にチェンジしました' in joined:
            return CustomRecognition.AnalyzeResult(
                box=list(self.DISMISS_BOX),
                detail={'detail': '识别到换牌完成浮层', 'text': joined, 'roi': list(self.ROI)},
            )
        return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '非换牌完成浮层', 'text': joined})


def _lookup_final_next_box_cache(context, argv, image):
    """仅对真实 720×1280 ndarray 启用 <=0.5s 同帧 next_box 缓存，避免 FinalVictory/FinalDefeat 双扫次へ。"""
    ndarray_type = getattr(np, 'ndarray', None) if np is not None else None
    if not (isinstance(ndarray_type, type) and isinstance(image, ndarray_type)):
        return None, False, None
    shape = getattr(image, 'shape', None)
    if not (isinstance(shape, tuple) and len(shape) == 3 and shape[0] == 1280 and shape[1] == 720 and shape[2] >= 3):
        return None, False, None
    roi_bytes = image[960:1280, 180:540].tobytes()
    is_maa_ctx = (getattr(type(context), '__module__', '') or '').startswith('maa.')
    scope_key = ('maa', _extract_task_id(argv)) if is_maa_ctx else ('ctx', id(context))
    ctx_ref = None if is_maa_ctx else context
    now = time.monotonic()
    cached = _FINAL_NEXT_BOX_CACHE
    if cached is not None:
        c_ref, c_scope, c_shape, c_bytes, c_expires, c_box = cached
        if (
            now <= c_expires
            and c_scope == scope_key
            and (is_maa_ctx or c_ref is context)
            and c_shape == shape
            and c_bytes == roi_bytes
        ):
            return (ctx_ref, scope_key, shape, roi_bytes), True, (list(c_box) if c_box is not None else None)
    return (ctx_ref, scope_key, shape, roi_bytes), False, None


def _analyze_hif_final_result(context, argv, *, expect_victory: bool):
    """本战2优胜/败退结果页交叉校验：次へ按钮 + 左上「現在順位」与胜负标题 + 本人行「ログ」名次。"""
    global _FINAL_NEXT_BOX_CACHE
    image = getattr(argv, 'image', None)
    if image is None:
        return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '截图不可用'})
    runner = getattr(context, 'run_recognition', None)
    if not callable(runner):
        return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '无识别器'})

    cache_meta, cache_hit, next_box = _lookup_final_next_box_cache(context, argv, image)
    if not cache_hit:
        next_box = None
        had_error = False
        for next_node in ('ProduceHIF__ProduceHIFNextFlag', 'ProduceHIF__ProduceNext'):
            try:
                hit_next = runner(next_node, image)
            except Exception:  # pylint: disable=broad-except
                had_error = True
                hit_next = None
            if hit_next and getattr(hit_next, 'hit', False) and getattr(hit_next, 'box', None):
                next_box = list(hit_next.box)
                break
        if cache_meta is not None and not had_error:
            ctx_ref, scope_key, shape, roi_bytes = cache_meta
            _FINAL_NEXT_BOX_CACHE = (
                ctx_ref,
                scope_key,
                shape,
                roi_bytes,
                time.monotonic() + _FINAL_NEXT_BOX_CACHE_TTL,
                list(next_box) if next_box is not None else None,
            )
    if next_box is None:
        return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '未识别到次へ按钮'})

    min_score = 0.8
    heading_items = _zero_click_ocr_results(context, image, list(_DEFEAT_HEADING_ROI), r'[^\n]+')
    eligible_heading = [
        item for item in heading_items
        if getattr(item, 'score', 1.0) >= min_score
    ]
    eligible_heading.sort(
        key=lambda item: (item.box[1], item.box[0]) if getattr(item, 'box', None) else (0, 0)
    )
    heading_texts = [
        re.sub(r'\s+', '', unicodedata.normalize('NFKC', getattr(item, 'text', '') or ''))
        for item in eligible_heading
    ]
    heading_joined = ''.join(heading_texts)
    has_rank_header = '現在順位' in heading_joined
    target_word = '優勝' if expect_victory else '敗退'
    conflict_word = '敗退' if expect_victory else '優勝'
    has_target = target_word in heading_joined
    has_conflict = conflict_word in heading_joined or 'ラウンド1結果' in heading_joined
    if not (has_rank_header and has_target) or has_conflict:
        return CustomRecognition.AnalyzeResult(
            box=None,
            detail={'detail': f'标题未通过{target_word}+現在順位交叉校验', 'heading': heading_texts},
        )

    log_items = _zero_click_ocr_results(context, image, list(_DEFEAT_SCORE_ROI), r'ロ\s*グ|日\s*志|日\s*誌')
    log_boxes = [
        item.box
        for item in log_items
        if getattr(item, 'box', None)
        and getattr(item, 'score', 1.0) >= min_score
        and re.sub(r'\s', '', unicodedata.normalize('NFKC', getattr(item, 'text', '') or '')) in ('ログ', '日志', '日誌')
        and item.box[0] >= _DEFEAT_LOG_MIN_X
        and 250 < item.box[1] < 1080
    ]
    if len(log_boxes) != 1:
        return CustomRecognition.AnalyzeResult(
            box=None,
            detail={'detail': f'未能唯一定位本人ログ行（count={len(log_boxes)}）'},
        )
    log_y = log_boxes[0][1] + log_boxes[0][3] / 2.0
    place = next(
        (idx for idx, center in enumerate(_DEFEAT_ROW_CENTERS, 1) if abs(log_y - center) <= _DEFEAT_ROW_TOLERANCE),
        None,
    )
    if place is None or (expect_victory and place != 1) or (not expect_victory and place == 1):
        return CustomRecognition.AnalyzeResult(
            box=None,
            detail={'detail': f'本人名次校验未通过（place={place}, y={log_y:.1f}）'},
        )
    label = '本战2优胜' if expect_victory else '本战2败退'
    return CustomRecognition.AnalyzeResult(
        box=next_box,
        detail={'detail': f'确认{label}（place={place}）', 'place': place, 'log_y': log_y},
    )


@_RecoServer.custom_recognition('ProduceHIF__ProduceHIFFinalDefeatAuto')
class ProduceHIF__ProduceHIFFinalDefeatAuto(CustomRecognition):
    """本战2败退结果页交叉校验：次へ按钮 + 左上「現在順位」与「敗退」+ 本人行「ログ」名次 place != 1。"""

    HEADING_ROI = list(_DEFEAT_HEADING_ROI)
    LOG_ROI = list(_DEFEAT_SCORE_ROI)
    MIN_OCR_SCORE = 0.8

    def analyze(self, context, argv):
        return _analyze_hif_final_result(context, argv, expect_victory=False)


@_RecoServer.custom_recognition('ProduceHIF__ProduceHIFFinalVictoryAuto')
class ProduceHIF__ProduceHIFFinalVictoryAuto(CustomRecognition):
    """本战2优胜结果页交叉校验：次へ按钮 + 左上「現在順位」与「優勝」+ 本人行「ログ」名次 place == 1。"""

    HEADING_ROI = list(_DEFEAT_HEADING_ROI)
    LOG_ROI = list(_DEFEAT_SCORE_ROI)
    MIN_OCR_SCORE = 0.8

    def analyze(self, context, argv):
        return _analyze_hif_final_result(context, argv, expect_victory=True)
