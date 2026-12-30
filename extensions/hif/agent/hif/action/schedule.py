"""HIF 日程行动：授业、训练、休息/支给/相谈入口、选项、道具、演出跳过与本战1再挑战。"""
import math
import re
import time

import numpy as np

# opencv 为可选依赖。未安装时不让 agent 启动整体崩溃；
# 饮料识别降级，授业定制标记未确认时按非定制卡处理。
try:
    import cv2
except ImportError:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from typing import List, Optional

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from extensions.hif.recovery import state as _hif_recovery
from extensions.hif.show_screen import unrotated_show

from . import common
from .deck import ProduceHIF__ProduceHIFCardSwapAuto
from .shop import ProduceHIF__ProduceHIFConsultAuto, STAMINA_DAY_ROI, maybe_sample_stamina_max
from .battle import ProduceHIF__ProduceCardsAuto
from .common import _hif_date_interrupt


def _gate_gray_region(image, roi):
    """将 9:16 帧归一化至 720×1280 并裁出识别门控灰度区，防非 720p 切错象限。"""
    if cv2 is None or not hasattr(cv2, "cvtColor") or image is None:
        return None
    frame = common.normalized_image(image)
    if frame is None:
        return None
    x, y, w, h = roi
    height, width = frame.shape[:2]
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > width or y + h > height:
        return None
    region = frame[y:y + h, x:x + w]
    if not getattr(region, "size", 0):
        return None
    return cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)


class ProduceHIF__ProduceChooseEventBase(CustomAction):
    """HIF 行动页共用能力：SP 优先级读取、截图与 SP 课程徽章识别。"""

    PREFERENCE_LIST = ["Da", "Vi", "Vo"]

    @staticmethod
    def _v2_schedule(context: Context) -> Optional[dict]:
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

    def _get_preference(self, context: Context) -> dict:
        """获取 SP 偏好设置：优先读 Schema v2 schedule.sp_priority，未启用 v2 时回退读旧管线占位节点，兜底 Da / Vo。"""
        schedule = self._v2_schedule(context)
        if isinstance(schedule, dict):
            sp = schedule.get("sp_priority")
            first = sp[0] if isinstance(sp, list) and len(sp) >= 1 and sp[0] in self.PREFERENCE_LIST else "Da"
            second = sp[1] if isinstance(sp, list) and len(sp) >= 2 and sp[1] in self.PREFERENCE_LIST else "Vo"
            return {"first": first, "second": second}

        def _enabled_attr(prefix):
            for attr in ("Da", "Vo", "Vi"):
                try:
                    if context.get_node_data(prefix + attr).get("enabled"):
                        return attr
                except Exception:  # pylint: disable=broad-except
                    continue
            return None

        first = _enabled_attr("ProduceHIF__ProduceHIFSPFirst")
        second = _enabled_attr("ProduceHIF__ProduceHIFSPSecond")
        return {"first": first if first in self.PREFERENCE_LIST else "Da",
                "second": second if second in self.PREFERENCE_LIST else "Vo"}

    @staticmethod
    def _get_screenshot(context: Context):
        return common._hif_nonbattle_screencap(context)

    def _get_sp_course(self, context: Context, image, sp_roi: List[int]) -> bool:
        reco_detail = context.run_recognition(
            "ProduceHIF__ProduceChooseEventSp",
            image,
            pipeline_override={
                "ProduceHIF__ProduceChooseEventSp": {
                    "recognition": "TemplateMatch",
                    "template": "hif/produce/sp.png",
                    "roi": sp_roi,
                }
            },
        )
        if reco_detail and reco_detail.hit:
            logger.debug(f"HIF训练: {sp_roi}存在SP课程")
            return True
        return False


class ProduceHIF__ProduceHIFHomeActionBase(ProduceHIF__ProduceChooseEventBase):
    """HIF 主界面行动基类：提供点击与左上「N日」倒计时识别。"""

    ATTRS = ["Vo", "Da", "Vi"]

    @staticmethod
    def _click_pos(context: Context, x: int, y: int, delay: float = 0.5):
        if common._hif_stopping(context):
            return
        common.click_running(context, x, y, delay=delay)

    DAY_DIGIT_ONLY_REC_ROI = [75, 79, 38, 50]
    DAY_DIGIT_ONLY_REC_MIN_SCORE = 0.9

    def _read_day_counter(self, context: Context, image) -> Optional[int]:
        """OCR 左上「N日」倒计时（用户天数 = 7 - 计数），失败返回 None。
        主匹配 ``\\d+日`` 漏检时用 ``only_rec=True`` 兜底数字区 ``[75, 79, 38, 50]``。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": "\\d+日",
                        "roi": self.DAY_COUNTER_ROI,
                    }
                },
            )
            if reco and reco.hit and reco.filtered_results:
                for r in reco.filtered_results:
                    m = re.search(r"(\d+)", r.text or "")
                    if m:
                        return int(m.group(1))
            digit_reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": "^[1-6]$",
                        "roi": list(self.DAY_DIGIT_ONLY_REC_ROI),
                        "only_rec": True,
                    }
                },
            )
            if digit_reco and digit_reco.hit:
                candidates = []
                best = getattr(digit_reco, "best_result", None)
                if best is not None:
                    candidates.append(best)
                candidates.extend(getattr(digit_reco, "filtered_results", None) or ())
                for item in candidates:
                    score = getattr(item, "score", 0.0)
                    text = (getattr(item, "text", "") or "").strip()
                    if score >= self.DAY_DIGIT_ONLY_REC_MIN_SCORE and re.fullmatch(r"[1-6]", text):
                        return int(text)
        except Exception as e:  # 识别异常不阻塞，交由调用方按各自兜底
            logger.warning(f"HIF行动: 读取距本战剩余天数异常: {e}")
        return None


@AgentServer.custom_action("ProduceHIF__ProduceHIFLessonAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFLessonAuto(ProduceHIF__ProduceHIFHomeActionBase):
    """HIF 授业：按左上「N日」倒计时（6=第1次，3=第2次）依策略选属性，日期或三列按钮未确认时不点击。"""

    # 实测：三个授業卡片中心(由彩色属性徽章定位) Vo/Da/Vi ≈ (202,/377,/533, y~1045)
    LESSON_BUTTONS = [(202, 1045), (377, 1045), (533, 1045)]
    # 授业屏左上「N日」计数文字区(x82-141,y85-125)
    DAY_COUNTER_ROI = [72, 80, 78, 50]
    # 属性经专用占位节点(enabled:false)的 max_hit(Vo=1/Da=2/Vi=3) 传递，避免占用授业/训练 flag 的触发上限。
    MAXHIT_NODE = {"lesson1": "ProduceHIF__ProduceHIFLesson1AttrFlag", "lesson2": "ProduceHIF__ProduceHIFLesson2AttrFlag"}
    MAXHIT_TO_ATTR = {1: "Vo", 2: "Da", 3: "Vi"}
    DEFAULT_LESSON_ATTR = "Vo"   # 未绑定天数的路线兜底属性(授业不读属性)
    # 点击授业后，旧的「授業」按钮会在转场动画里保留数秒；门控避免再次点到另一属性。
    RECOGNITION_GATE_MIN = 8.0
    RECOGNITION_GATE_ROI = [0, 850, 720, 300]
    _recognition_gate_until = 0.0
    _recognition_screen_snapshot = None

    @classmethod
    def _arm_recognition_gate(cls, image) -> None:
        cls._recognition_gate_until = time.time() + cls.RECOGNITION_GATE_MIN
        cls._recognition_screen_snapshot = None
        gray = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
        if gray is not None:
            cls._recognition_screen_snapshot = gray.copy()

    @classmethod
    def _recognition_gate_active(cls, image) -> bool:
        if time.time() < cls._recognition_gate_until:
            return True
        snapshot = cls._recognition_screen_snapshot
        same_screen = False
        if snapshot is not None and cv2 is not None and hasattr(cv2, "matchTemplate"):
            current = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
            if current is not None and current.shape[:2] == snapshot.shape[:2]:
                score = float(cv2.matchTemplate(current, snapshot, cv2.TM_CCOEFF_NORMED)[0, 0])
                same_screen = math.isfinite(score) and score >= 0.82
        cls._recognition_gate_until = 0.0
        cls._recognition_screen_snapshot = None
        if same_screen:
            logger.warning("HIF授业: 点击后画面未变化，将重新点击")
        return False

    def _read_lesson_attr(self, context, node: str) -> Optional[str]:
        """读取授业属性配置；优先读 Schema v2 schedule，未启用 v2 时回退读旧管线节点。"""
        schedule = self._v2_schedule(context)
        if isinstance(schedule, dict):
            key = "lesson2_attr" if node == self.MAXHIT_NODE["lesson2"] else "lesson1_attr"
            attr = schedule.get(key)
            return attr if attr in self.ATTRS else None
        try:
            nd = context.get_node_data(node)
            if nd is not None and nd.get("max_hit"):
                attr = self.MAXHIT_TO_ATTR.get(int(nd["max_hit"]))
                if attr:
                    return attr
        except Exception as e:
            logger.debug(f"HIF授业: 读取旧版属性配置异常 {e!r}")
        return None

    LESSON_LABEL_RE = re.compile(r"^授業$")

    @classmethod
    def _lesson_buttons_ready(cls, context: Context, image) -> bool:
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                'recognition': 'OCR', 'roi': [0, 1000, 720, 150], 'expected': '授業'}})
        columns = set()
        for r in (reco.filtered_results if reco and reco.hit else []):
            text = getattr(r, "text", None)
            if text is not None and not cls.LESSON_LABEL_RE.fullmatch(str(text).strip()):
                continue
            b = common.coerce_box4(getattr(r, "box", None))
            if b is None:
                continue
            columns.add(min(range(3), key=lambda i: abs(b[0] + b[2] / 2 - cls.LESSON_BUTTONS[i][0])))
        return columns == {0, 1, 2}

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        _hif_recovery.bind(argv)
        if common._hif_stopping(context):
            return True
        image = self._get_screenshot(context)
        day = self._read_day_counter(context, image)
        if day not in (6, 3):
            day_text = day if day is not None else "未知"
            return common._hif_defer(context, argv, f"授业日期未确认，距本战天数={day_text}")
        if not common.wait_running(context, 0.25):
            return True
        image = self._get_screenshot(context)
        if self._read_day_counter(context, image) != day:
            return common._hif_defer(context, argv, "授业日期仍在切换")
        if not self._lesson_buttons_ready(context, image):
            return common._hif_defer(context, argv, "授业按钮未就绪")
        if common._hif_stopping(context):
            return True
        maybe_sample_stamina_max(context, image, STAMINA_DAY_ROI)
        _hif_recovery.bind(argv).progress(('行动日期', day))
        ProduceHIF__ProduceHIFOptionAuto._lesson_index = 2 if day == 3 else 1
        if day == 6:
            # 每轮从计数6重开，清空上一轮换卡 a/b、再抽選与局内定制注册表状态。
            ProduceHIF__ProduceHIFCardSwapAuto.reset_delete_card_state()
            ProduceHIF__ProduceHIFCardSwapAuto.reset_redraw_state()
            task_id = getattr(getattr(argv, "task_detail", None), "task_id", None)
            if task_id is None:
                task_id = common._CURRENT_TASK_ID.get()
            if task_id is not None and not isinstance(task_id, bool):
                clear_custom = getattr(common, "clear_task_custom_registry", None)
                if callable(clear_custom):
                    clear_custom(task_id=task_id)
            attr = self._read_lesson_attr(context, self.MAXHIT_NODE["lesson1"]) or self.DEFAULT_LESSON_ATTR
            day_desc = "第1天（距本战6天）"
            reset_note = "，已清空上一场换卡与再抽选状态"
        elif day == 3:
            attr = self._read_lesson_attr(context, self.MAXHIT_NODE["lesson2"]) or self.DEFAULT_LESSON_ATTR
            day_desc = "第4天（距本战3天）"
            reset_note = ""
        else:
            attr = self.DEFAULT_LESSON_ATTR
            day_desc = f"距本战{day}天"
            reset_note = ""
        idx = self.ATTRS.index(attr)
        x, y = self.LESSON_BUTTONS[idx]
        logger.debug(f"HIF授业详情: {day_desc}{reset_note} → 点击第{idx + 1}个授業({attr}) @ ({x}, {y})")
        logger.info(f"HIF授业: {day_desc}，选择 {attr} 授業")
        self._arm_recognition_gate(image)
        self._click_pos(context, x, y)
        return True


@AgentServer.custom_action("ProduceHIF__ProduceHIFTrainAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFTrainAuto(ProduceHIF__ProduceHIFHomeActionBase):
    """HIF 训练：按策略 SP 优先级（默认 Da>Vo）依次点首个 SP 徽章，无 SP 时按同一顺序点普通公開レッスン。"""

    # 三个公开按钮中心（卡片可点击面），按实测坐标映射到点击坐标
    TRAIN_BUTTONS = {"Vo": (172, 1092), "Da": (362, 1092), "Vi": (548, 1092)}
    # SP 徽章检查区域与点击位置（映射到 Vo/Da/Vi）：徽章在卡片顶部偏左，y≈900-980
    SP_ROIS = {"Vo": [70, 900, 80, 80], "Da": [250, 900, 80, 80], "Vi": [430, 900, 80, 80]}
    SP_POSITIONS = {"Vo": (110, 945), "Da": (290, 945), "Vi": (470, 945)}
    DAY_COUNTER_ROI = [72, 80, 78, 50]
    TRAIN_DAYS = (5, 2)
    # 点击训练后，TrainFlag 在动画和结果过渡期间不得再次触发。识别层会持续阻止同一
    # 日期计数，直到进入下一天；最短门控过滤点击后的即时残影，最长门控防中断后残留。
    RECOGNITION_GATE_MIN = 8.0
    RECOGNITION_GATE_MAX = 90.0
    RECOGNITION_GATE_ROI = [0, 850, 720, 300]
    RECOGNITION_SAME_SCREEN_THRESHOLD = 0.82
    _recognition_blocked_day = None
    _recognition_block_until = 0.0
    _recognition_block_expires = 0.0
    _recognition_screen_snapshot = None
    _recognition_blocked_task_id = None

    @classmethod
    def _arm_recognition_gate(cls, day: Optional[int], image, task_id: Optional[int]) -> None:
        now = time.time()
        cls._recognition_blocked_day = day
        cls._recognition_block_until = now + cls.RECOGNITION_GATE_MIN
        cls._recognition_block_expires = now + cls.RECOGNITION_GATE_MAX
        cls._recognition_blocked_task_id = task_id
        cls._recognition_screen_snapshot = None
        gray = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
        if gray is not None:
            cls._recognition_screen_snapshot = gray.copy()

    @classmethod
    def _same_screen_as_before_click(cls, image) -> bool:
        """判断训练选择区是否仍与点击前一致；一致表示点击可能因卡顿未生效。"""
        snapshot = cls._recognition_screen_snapshot
        if snapshot is None or cv2 is None or not hasattr(cv2, "matchTemplate"):
            return False
        current = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
        if current is None or current.shape[:2] != snapshot.shape[:2]:
            return False
        score = float(cv2.matchTemplate(current, snapshot, cv2.TM_CCOEFF_NORMED)[0, 0])
        return math.isfinite(score) and score >= cls.RECOGNITION_SAME_SCREEN_THRESHOLD

    @classmethod
    def _clear_recognition_gate(cls) -> None:
        cls._recognition_blocked_day = None
        cls._recognition_block_until = 0.0
        cls._recognition_block_expires = 0.0
        cls._recognition_screen_snapshot = None
        cls._recognition_blocked_task_id = None

    # 精确匹配公开课/训练按钮（兼容实机右列截断 Vi.公開/Vi.公開レッ/Vi.公開レッス 与 公開トレーニング），
    # 同时严格拒判卡牌说明里的「レッスン中1回」及「SPレッスン終了時」。
    COURSE_LABEL_EXPECTED = (
        r"^(?:(?:Vo|Da|Vi)\s*[.．・]\s*)?"
        r"(?:公開(?:レ(?:ッ(?:ス(?:ン)?)?)?|ト(?:レ(?:ー(?:ニ(?:ン(?:グ)?)?)?)?)?)?|レッスン|トレーニング)$|^公開$"
    )
    COURSE_LABEL_RE = re.compile(COURSE_LABEL_EXPECTED)

    @classmethod
    def _training_buttons_ready(cls, context: Context, image) -> bool:
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                'recognition': 'OCR', 'roi': [0, 1000, 720, 150], 'expected': cls.COURSE_LABEL_EXPECTED}})
        positions = list(cls.TRAIN_BUTTONS.values())
        columns = set()
        for r in (reco.filtered_results if reco and reco.hit else []):
            text = getattr(r, "text", None)
            if text is not None and not cls.COURSE_LABEL_RE.fullmatch(str(text).strip()):
                continue
            b = common.coerce_box4(getattr(r, "box", None))
            if b is None:
                continue
            columns.add(min(range(3), key=lambda i: abs(b[0] + b[2] / 2 - positions[i][0])))
        return columns == {0, 1, 2}

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        if common._hif_stopping(context):
            return True
        image = self._get_screenshot(context)
        if common._hif_stopping(context):
            return True
        day = self._read_day_counter(context, image)
        if day not in self.TRAIN_DAYS:
            day_text = day if day is not None else "未知"
            logger.debug(f"HIF训练: 非训练日或日期未确认（距本战天数={day_text}），等待重新识别")
            return True
        if not common.wait_running(context, 0.25):
            return True
        image = self._get_screenshot(context)
        if common._hif_stopping(context):
            return True
        if self._read_day_counter(context, image) != day or not self._training_buttons_ready(context, image):
            logger.debug("HIF训练: 日期变化或三个训练按钮未齐全，不点击，等待重新识别")
            return True
        maybe_sample_stamina_max(context, image, STAMINA_DAY_ROI)
        pref = self._get_preference(context)
        order = [pref["first"], pref["second"]] + [
            a for a in self.ATTRS if a != pref["first"] and a != pref["second"]
        ]
        logger.debug(f"HIF训练: SP优先级顺序={order} (第一={pref['first']}, 第二={pref['second']})")
        for attr in order:
            if common._hif_stopping(context):
                return True
            roi = self.SP_ROIS[attr]
            if self._get_sp_course(context, image, roi):
                pos = self.SP_POSITIONS[attr]
                logger.debug(f"HIF训练详情: 优先{attr}的SP @ {pos}")
                logger.info(f"HIF训练: 选择 {attr} SP 课程")
                self._arm_recognition_gate(day, image, argv.task_detail.task_id)
                self._click_pos(context, pos[0], pos[1])
                return True
        if common._hif_stopping(context):
            return True
        # 无 SP 时沿用同一优先级选第一优先普通课。
        attr = order[0]
        x, y = self.TRAIN_BUTTONS[attr]
        logger.debug(f"HIF训练详情: 无SP，按属性优先级{order}点击{attr}公開レッスン @ ({x}, {y})")
        logger.info(f"HIF训练: 无 SP 课程，按优先级选择 {attr} 普通训练(公開レッスン)")
        self._arm_recognition_gate(day, image, argv.task_detail.task_id)
        self._click_pos(context, x, y)
        return True


@AgentServer.custom_action("ProduceHIF__ProduceHIFRestAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFRestAuto(ProduceHIF__ProduceHIFHomeActionBase):
    """HIF 第3/6天行动：按策略选择支给/外出/相谈或休息（第3天=计数4，第6天=计数1）。"""

    # 各天「休む」按钮中心（按左上计数区分；实测：第3天=计数4在 (638,861)，第6天=计数1在 (643,840)）
    REST_POS = {4: (638, 861), 1: (643, 840)}
    # 第3天「差し入れ」文字按钮搜索区；点击其识别框中心，与原 SupplyFlag 的识别范围一致。
    DAY3_SUPPLY_ROI = [0, 1000, 720, 150]
    DAY3_SUPPLY_EXPECT = "差し入れ"
    # 第3天「おでかけ」外出图标与文字搜索区；文字命中时上偏 60px 落入图标中心。
    DAY3_GO_OUT_TPL = "produce/NIA/go_out.png"
    DAY3_GO_OUT_TPL_ROI = [0, 880, 720, 230]
    DAY3_GO_OUT_OCR_ROI = [160, 1020, 240, 90]
    DAY3_GO_OUT_EXPECT = "おでかけ"
    DAY3_GO_OUT_OCR_Y_OFFSET = -60
    # 第3天目标（支给/外出）未命中时的有界重识别与休息「あと0回」防呆。
    DAY3_TARGET_RETRY_COUNT = 3
    DAY3_TARGET_RETRY_INTERVAL = 0.25
    REST_EXHAUSTED_ROI = [540, 760, 180, 160]
    REST_EXHAUSTED_EXPECTED = r"(?:あと)?\s*[0０]\s*回"
    REST_EXHAUSTED_RE = re.compile(r"(?<!\d)(?:あと)?\s*[0０]\s*回(?!\d)")
    # 行动屏左上「N日」计数文字区（与授业屏一致）
    DAY_COUNTER_ROI = [72, 80, 78, 50]
    # 休み確認门控：点击休む后此时间戳之前才允许 RestConfirm 确认。
    # 防止通信错误弹窗等界面底部按钮误匹配 hif_rest_confirm.png(模板无状态门控会误触发)。
    REST_CONFIRM_WINDOW = 8.0          # 点击休む后 8s 内才允许确认
    _confirm_until = 0.0               # 最近一次点击休む的确认截止时间戳(类属性,供 RestConfirmFlagAuto 读取)
    # 第3/6天短点击门控：点击支给/外出/休む后的转场动画期内阻止 RestFlag 重复命中；
    # 超过 3.5s 且点击前画面未变则自动解锁重试，最长 8s 兜底释放防跨局残留。
    RECOGNITION_CLICK_GATE_SECONDS = 3.5
    RECOGNITION_GATE_MAX_SECONDS = 8.0
    RECOGNITION_GATE_ROI = [0, 750, 720, 400]
    RECOGNITION_SAME_SCREEN_THRESHOLD = 0.82
    _recognition_blocked_day = None
    _recognition_block_until = 0.0
    _recognition_block_expires = 0.0
    _recognition_screen_snapshot = None
    _recognition_blocked_task_id = None

    @classmethod
    def _arm_recognition_gate(cls, day: Optional[int], image, task_id: Optional[int]) -> None:
        now = time.time()
        cls._recognition_blocked_day = day
        cls._recognition_block_until = now + cls.RECOGNITION_CLICK_GATE_SECONDS
        cls._recognition_block_expires = now + cls.RECOGNITION_GATE_MAX_SECONDS
        cls._recognition_blocked_task_id = task_id
        cls._recognition_screen_snapshot = None
        gray = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
        if gray is not None:
            cls._recognition_screen_snapshot = gray.copy()

    @classmethod
    def _same_screen_as_before_click(cls, image) -> bool:
        """判断第3/6天行动区是否仍与点击前一致；一致表示点击可能因卡顿未生效。"""
        snapshot = cls._recognition_screen_snapshot
        if snapshot is None or cv2 is None or not hasattr(cv2, "matchTemplate"):
            return False
        current = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
        if current is None or current.shape[:2] != snapshot.shape[:2]:
            return False
        score = float(cv2.matchTemplate(current, snapshot, cv2.TM_CCOEFF_NORMED)[0, 0])
        return math.isfinite(score) and score >= cls.RECOGNITION_SAME_SCREEN_THRESHOLD

    @classmethod
    def _clear_recognition_gate(cls) -> None:
        cls._recognition_blocked_day = None
        cls._recognition_block_until = 0.0
        cls._recognition_block_expires = 0.0
        cls._recognition_screen_snapshot = None
        cls._recognition_blocked_task_id = None

    @classmethod
    def _day_name(cls, day: Optional[int]) -> str:
        """将左上倒计时计数（4=第3天，1=第6天）映射为无 HIF 前缀的阶段名。"""
        if day in cls.REST_POS:
            return f"第{7 - day}天行动"
        return "第3/6天行动"

    @classmethod
    def _day_tag(cls, day: Optional[int]) -> str:
        """将左上倒计时计数（4=第3天，1=第6天）映射为分天日志前缀。"""
        return f"HIF{cls._day_name(day)}"

    @classmethod
    def _click_gate_active(cls, day: Optional[int], image, task_id: Optional[int]) -> bool:
        """阻止点击支给/外出/休む后的转场动画期重复命中；若点击前画面仍存在则自动解锁重试。"""
        if cls._recognition_block_expires <= 0.0:
            return False
        if task_id != cls._recognition_blocked_task_id:
            cls._clear_recognition_gate()
            return False
        if day is not None and day not in cls.REST_POS:
            cls._clear_recognition_gate()
            return False
        blocked_day = cls._recognition_blocked_day
        if day is not None and blocked_day is not None and day != blocked_day:
            cls._clear_recognition_gate()
            return False
        now = time.time()
        if now >= cls._recognition_block_expires:
            cls._clear_recognition_gate()
            return False
        if now < cls._recognition_block_until:
            return True
        if cls._same_screen_as_before_click(image):
            gate_day = day if day in cls.REST_POS else blocked_day
            logger.warning(f"{cls._day_tag(gate_day)}: 点击后画面未变化，将重新点击")
            cls._clear_recognition_gate()
            return False
        if day is None or blocked_day is None or day == blocked_day:
            return True
        return False

    @staticmethod
    def _enabled(context: Context, node_name: str) -> bool:
        """读取旧管线回退动作开关（仅在 Schema v2 未激活时使用）；缺失或读取失败时保持默认休息。"""
        try:
            node = context.get_node_data(node_name)
            return bool(node and node.get("enabled"))
        except Exception as e:  # pylint: disable=broad-except
            logger.debug(f"HIF行动: 读取旧版策略开关 {node_name} 异常 {e!r}")
            logger.warning(f"HIF行动: 读取旧版行动开关异常: {e}")
            return False

    def _find_day3_supply_pos(self, context: Context, image) -> Optional[tuple[int, int]]:
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": self.DAY3_SUPPLY_EXPECT,
                        "roi": self.DAY3_SUPPLY_ROI,
                    }
                },
            )
            if reco and reco.hit and reco.filtered_results:
                box = common.coerce_box4(getattr(reco.filtered_results[0], "box", None))
                if box is not None:
                    return box[0] + box[2] // 2, box[1] + box[3] // 2
        except Exception as e:  # pylint: disable=broad-except
            logger.debug(f"HIF第3天行动: 识别支给按钮异常详情 {e!r}")
            logger.warning(f"HIF第3天行动: 识别支给按钮异常: {e}")
        return None

    def _find_day3_go_out_pos(self, context: Context, image) -> Optional[tuple[int, int, str]]:
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None
        tpl_err: Optional[BaseException] = None
        try:
            tpl_reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "template": self.DAY3_GO_OUT_TPL,
                        "roi": self.DAY3_GO_OUT_TPL_ROI,
                    }
                },
            )
            if tpl_reco and tpl_reco.hit:
                results = getattr(tpl_reco, "filtered_results", None) or ()
                box = common.coerce_box4(getattr(results[0], "box", None)) if results else None
                if box is None:
                    box = common.coerce_box4(getattr(tpl_reco, "box", None))
                if box is not None:
                    return box[0] + box[2] // 2, box[1] + box[3] // 2, "模板"
        except Exception as e:  # pylint: disable=broad-except
            tpl_err = e
            logger.debug(f"HIF第3天行动: 模板识别外出按钮异常 {e!r}")
        ocr_err: Optional[BaseException] = None
        try:
            ocr_reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": self.DAY3_GO_OUT_EXPECT,
                        "roi": self.DAY3_GO_OUT_OCR_ROI,
                    }
                },
            )
            if ocr_reco and ocr_reco.hit and ocr_reco.filtered_results:
                box = common.coerce_box4(getattr(ocr_reco.filtered_results[0], "box", None))
                if box is not None:
                    x = box[0] + box[2] // 2
                    y = max(0, box[1] + box[3] // 2 + self.DAY3_GO_OUT_OCR_Y_OFFSET)
                    return x, y, "OCR"
        except Exception as e:  # pylint: disable=broad-except
            ocr_err = e
            logger.debug(f"HIF第3天行动: OCR识别外出按钮异常 {e!r}")
        if tpl_err is not None and ocr_err is not None:
            logger.warning(f"HIF第3天行动: 识别外出按钮异常: {ocr_err}")
        elif tpl_err is not None:
            logger.warning(f"HIF第3天行动: 识别外出按钮异常: {tpl_err}")
        elif ocr_err is not None:
            logger.warning(f"HIF第3天行动: 识别外出按钮异常: {ocr_err}")
        return None

    def _click_day3_supply(self, context: Context, image) -> bool:
        """识别并点击第3天「差し入れ」按钮；未命中交由调用方做有界重识别。"""
        pos = self._find_day3_supply_pos(context, image)
        if pos is not None:
            logger.debug(f"HIF第3天行动详情: 选支给(差し入れ) @ {pos}")
            logger.info("HIF第3天行动: 选支给(差し入れ)")
            self._click_pos(context, pos[0], pos[1])
            return True
        return False

    def _click_day3_go_out(self, context: Context, image) -> bool:
        """优先用图标模板识别第3天「おでかけ」外出，兜底 OCR 上偏 60px 点图标中心；未命中交由调用方重识别。"""
        hit = self._find_day3_go_out_pos(context, image)
        if hit is not None:
            x, y, mode = hit
            logger.debug(f"HIF第3天行动详情: 选外出(おでかけ, {mode}) @ ({x}, {y})")
            logger.info("HIF第3天行动: 选外出(おでかけ)")
            self._click_pos(context, x, y)
            return True
        return False

    def _is_rest_exhausted(self, context: Context, image, *, day_tag: str = "HIF第3/6天行动") -> bool:
        """检查「休む」附近是否显示「あと0回」，防止无剩余次数时盲点休息。"""
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return False
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": self.REST_EXHAUSTED_EXPECTED,
                        "roi": list(self.REST_EXHAUSTED_ROI),
                    }
                },
            )
            if reco and reco.hit:
                items = list(getattr(reco, "filtered_results", None) or ())
                if not items and getattr(reco, "best_result", None) is not None:
                    items = [reco.best_result]
                for item in items:
                    text = getattr(item, "text", None)
                    if text is None or self.REST_EXHAUSTED_RE.search(str(text)):
                        return True
        except Exception as e:  # pylint: disable=broad-except
            logger.debug(f"{day_tag}: 识别休息次数异常详情 {e!r}")
            logger.warning(f"{day_tag}: 识别休息次数异常: {e}")
        return False

    def _has_day3_sibling(self, context: Context, image, target: str) -> bool:
        """检测第3天兄弟槽位是否存在（目标为 go_out 时查差し入れ，反之查おでかけ）。"""
        if target == "go_out":
            return self._find_day3_supply_pos(context, image) is not None
        return self._find_day3_go_out_pos(context, image) is not None

    def _try_day3_target(
        self, context: Context, argv: CustomAction.RunArg, image, target: str
    ) -> tuple[str, object, bool]:
        """执行第3天目标（supply/go_out）识别与有界多帧重采样，严禁在兄弟槽可见时静默回退休息。"""
        click_fn = self._click_day3_supply if target == "supply" else self._click_day3_go_out
        label = "支给" if target == "supply" else "外出"
        if click_fn(context, image):
            return "clicked", image, True

        cur_image = image
        sibling_seen = self._has_day3_sibling(context, cur_image, target)
        for _ in range(self.DAY3_TARGET_RETRY_COUNT):
            if common._hif_stopping(context):
                return "stopped", cur_image, True
            if not common.wait_running(context, self.DAY3_TARGET_RETRY_INTERVAL):
                return "stopped", cur_image, True
            cur_image = self._get_screenshot(context)
            if common._hif_stopping(context):
                return "stopped", cur_image, True
            if self._read_day_counter(context, cur_image) != 4 or not self._rest_buttons_ready(context, cur_image):
                ok = common._hif_defer(context, argv, f"第3天{label}重识别期间画面已变化")
                return "deferred", cur_image, ok
            if click_fn(context, cur_image):
                return "clicked", cur_image, True
            if not sibling_seen and self._has_day3_sibling(context, cur_image, target):
                sibling_seen = True

        if sibling_seen:
            logger.warning(f"HIF第3天行动: 暂未识别到{label}按钮（同排其他行动按钮可见），不改选休息，等待重新识别")
            ok = common._hif_defer(context, argv, f"第3天{label}按钮未确认且同排其他行动按钮可见")
            return "deferred", cur_image, ok
        logger.warning(f"HIF第3天行动: 多次识别未找到{label}按钮及同排其他行动按钮，检查是否可改选休息")
        return "fallback_rest", cur_image, True

    @staticmethod
    def _rest_buttons_ready(context, image) -> bool:
        result = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                'recognition': 'OCR', 'roi': [580, 755, 140, 150], 'expected': '休む'}})
        return bool(result and result.hit)

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        _hif_recovery.bind(argv)
        if common._hif_stopping(context):
            return True
        image = self._get_screenshot(context)
        day = self._read_day_counter(context, image)
        if day not in self.REST_POS:
            day_text = day if day is not None else "未知"
            return common._hif_defer(context, argv, f"第3/6天行动日期未确认，距本战天数={day_text}")
        day_name = self._day_name(day)
        day_tag = self._day_tag(day)
        if not common.wait_running(context, 0.25):
            return True
        image = self._get_screenshot(context)
        if self._read_day_counter(context, image) != day:
            return common._hif_defer(context, argv, f"{day_name}日期仍在切换")
        if not self._rest_buttons_ready(context, image):
            return common._hif_defer(context, argv, f"{day_name}按钮未就绪")
        if common._hif_stopping(context):
            return True
        maybe_sample_stamina_max(context, image, STAMINA_DAY_ROI)
        _hif_recovery.bind(argv).progress(('行动日期', day))
        # 第3天可选支给/外出/休息、第6天仅可相谈/休息；优先读 Schema v2 schedule，未启用 v2 时回退旧管线开关。
        schedule = self._v2_schedule(context)
        if isinstance(schedule, dict):
            day3_action = schedule.get("day3_action")
            day3_supply = day3_action == "supply"
            day3_go_out = day3_action == "go_out"
            day6_consult = schedule.get("day6_action") == "consult"
        else:
            day3_supply = self._enabled(context, "ProduceHIF__ProduceHIFDay3Supply")
            day3_go_out = False
            day6_consult = self._enabled(context, "ProduceHIF__ProduceHIFDay6Consult")
        task_id = getattr(getattr(argv, "task_detail", None), "task_id", None)
        fallback_from: Optional[str] = None
        if day == 4 and day3_supply:
            status, image, outcome = self._try_day3_target(context, argv, image, "supply")
            if status == "clicked" and not common._hif_stopping(context):
                self._arm_recognition_gate(day, image, task_id)
            if status != "fallback_rest":
                return outcome
            fallback_from = "支给"
        if day == 4 and day3_go_out:
            status, image, outcome = self._try_day3_target(context, argv, image, "go_out")
            if status == "clicked" and not common._hif_stopping(context):
                self._arm_recognition_gate(day, image, task_id)
            if status != "fallback_rest":
                return outcome
            fallback_from = "外出"
        if day == 1 and day6_consult:
            # 相谈(仅第6天, 计数1)：由专用动作从行动页进入商店并在返回管线前完成购饮/终了。
            # 若只在这里点相談后返回，入口中的 ProduceHIF__ProduceHIFEndFlag 会在商店页抢先点終了。
            logger.info(f"{day_tag}: 选相谈(相談)，进入商店")
            return ProduceHIF__ProduceHIFConsultAuto().run(context, argv)
        if self._is_rest_exhausted(context, image, day_tag=day_tag):
            logger.warning(f"{day_tag}: 休息次数已用完(あと0回)，暂不点击并等待复核（若已无休息次数请调整第3/6天行动策略）")
            return common._hif_defer(context, argv, f"{day_name}休息次数已用完(あと0回)")
        # 已确认的第3/6天且休息可用：按配置或回退点休む。
        x, y = self.REST_POS[day]
        logger.debug(f"{day_tag}详情: 选休息(休む) @ ({x}, {y}) fallback_from={fallback_from}")
        if fallback_from:
            logger.info(f"{day_tag}: 未找到{fallback_from}按钮，回退选休息(休む)")
        else:
            logger.info(f"{day_tag}: 选休息(休む)")
        self._click_pos(context, x, y)
        if common._hif_stopping(context):
            return True
        self._arm_recognition_gate(day, image, task_id)
        # 打开确认窗口: 让 RestConfirmFlagAuto 仅在随后短暂窗口内允许确认休み
        ProduceHIF__ProduceHIFRestAuto._confirm_until = time.time() + ProduceHIF__ProduceHIFRestAuto.REST_CONFIRM_WINDOW
        return True


@AgentServer.custom_action("ProduceHIF__ProduceHIFOptionAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFOptionAuto(CustomAction):
    """HIF 授业后三选项：按策略选择好调、集中或不限。"""

    # 720x1280 基线：图片中三个选项从上到下的安全兜底点击坐标。
    OPTION_POSITIONS = {
        "好调": (250, 715),
        "集中": (250, 810),
        "不限": (250, 900),
    }
    CATEGORY_ORDER = ("好调", "集中", "不限")
    CATEGORY_NODES = ("ProduceHIF__ProduceHIFLesson1CategoryFlag", "ProduceHIF__ProduceHIFLesson2CategoryFlag")
    _lesson_index = 1
    MAXHIT_TO_CATEGORY = {1: "好调", 2: "集中", 3: "不限"}
    DEFAULT_CATEGORY = "好调"
    CATEGORY_LABELS = {"好调": "好调/好印象/強気", "集中": "集中/元気/全力", "不限": "不限"}
    # 三选项先点选中、再点同一项确认；留出选中框显示时间，避免第二击落在动画前。
    OPTION_CONFIRM_DELAY = 0.4
    STABLE_POLL_INTERVAL = 0.18
    STABLE_MAX_POLLS = 4
    EXIT_POLL_INTERVAL = 0.3
    EXIT_CONFIRM_TIMEOUT = 4.5
    EXIT_STABLE_FRAMES = 2
    MAX_DYNAMIC_CLICKS = 3
    # 选项被点击后，原选项标题会短暂残留；与授业门控相同，超时后允许未生效的点击重试。
    RECOGNITION_GATE_MIN = 8.0
    RECOGNITION_GATE_ROI = [0, 250, 720, 800]
    _recognition_gate_until = 0.0
    _recognition_screen_snapshot = None

    @classmethod
    def _arm_recognition_gate(cls, image) -> None:
        cls._recognition_gate_until = time.time() + cls.RECOGNITION_GATE_MIN
        cls._recognition_screen_snapshot = None
        gray = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
        if gray is not None:
            cls._recognition_screen_snapshot = gray.copy()

    @classmethod
    def _recognition_gate_active(cls, image) -> bool:
        if time.time() < cls._recognition_gate_until:
            return True
        snapshot = cls._recognition_screen_snapshot
        same_screen = False
        if snapshot is not None and cv2 is not None and hasattr(cv2, "matchTemplate"):
            current = _gate_gray_region(image, cls.RECOGNITION_GATE_ROI)
            if current is not None and current.shape[:2] == snapshot.shape[:2]:
                score = float(cv2.matchTemplate(current, snapshot, cv2.TM_CCOEFF_NORMED)[0, 0])
                same_screen = math.isfinite(score) and score >= 0.82
        cls._recognition_gate_until = 0.0
        cls._recognition_screen_snapshot = None
        if same_screen:
            logger.warning("HIF授业选项: 点击后画面未变化，将重新点击")
        return False

    def _read_category(self, context: Context) -> str:
        """读取本次授业的卡类别；优先读 Schema v2 schedule，未启用 v2 时回退读旧管线节点。"""
        schedule = ProduceHIF__ProduceChooseEventBase._v2_schedule(context)
        if isinstance(schedule, dict):
            key = "lesson2_category" if self._lesson_index == 2 else "lesson1_category"
            category = schedule.get(key)
            return category if category in self.OPTION_POSITIONS else self.DEFAULT_CATEGORY
        try:
            node = context.get_node_data(self.CATEGORY_NODES[1 if self._lesson_index == 2 else 0])
            if node is not None and node.get("max_hit"):
                category = self.MAXHIT_TO_CATEGORY.get(int(node["max_hit"]))
                if category:
                    return category
        except Exception as e:  # pylint: disable=broad-except
            logger.debug(f"HIF授业选项: 读取旧版类别配置异常 {e!r}")
        return self.DEFAULT_CATEGORY

    @staticmethod
    def _np_ready(image) -> Optional[object]:
        """校验真实 numpy 与 720×1280 三通道帧，测试桩环境安全返回 None。"""
        if image is None or not all(hasattr(np, attr) for attr in ("int16", "int8", "float32", "diff", "r_", "flatnonzero")):
            return None
        frame = common.normalized_image(image)
        if frame is None:
            return None
        shape = getattr(frame, "shape", None)
        if not isinstance(shape, tuple) or len(shape) != 3 or shape[0] != 1280 or shape[1] != 720 or shape[2] < 3:
            return None
        return frame

    @staticmethod
    def _segments(mask) -> list[tuple[int, int]]:
        edges = np.diff(np.r_[False, mask, False].astype(np.int8))
        return list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)))

    @staticmethod
    def _attribute_masks(pixels) -> dict:
        b, g, r = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
        return {
            "Vo": (r >= 190) & (g <= 145) & (b >= 80) & (r - b >= 30),
            "Da": (b >= 190) & (r <= 120) & (g >= 80),
            "Vi": (r >= 210) & (g >= 140) & (b <= 140),
        }

    @classmethod
    def _choice_bands(cls, fill) -> list[tuple[int, int]]:
        mask = fill.mean(axis=1) >= 0.76
        for start, end in cls._segments(~mask):
            if start > 0 and end < len(mask) and end - start <= 3:
                mask[start:end] = True
        bands = [(int(620 + start), int(620 + end)) for start, end in cls._segments(mask) if 35 <= end - start <= 100]
        if len(bands) != 3 or any(not 80 <= b[0] - a[0] <= 140 for a, b in zip(bands, bands[1:])):
            return []
        return bands

    @classmethod
    def _detect_choice_rows(cls, image) -> list[tuple[str, list[int], bool]]:
        """动态检测授业/公开课三横条（兼容亮白条与紫幕预览态），返回 [(attr, [x,y,w,h], selected), ...]。"""
        frame = cls._np_ready(image)
        if frame is None:
            return []
        area = frame[620:970, 120:610, :3].astype(np.int16)
        bright = (area.min(axis=2) >= 165) & (area.max(axis=2) >= 225) & (area.mean(axis=2) >= 205)
        colors = cls._attribute_masks(area)
        saturated = colors["Vo"] | colors["Da"] | colors["Vi"]
        bands = cls._choice_bands(bright | saturated)
        if not bands:
            # 预览紫幕叠深色服装可压暗未选半透明条至 ~148；伴随实色高亮已选条(>=0.45)时放宽至 125/175/145。
            shaded = (area.min(axis=2) >= 125) & (area.max(axis=2) >= 175) & (area.mean(axis=2) >= 145)
            bands = cls._choice_bands(shaded | saturated)
            if not any(saturated[start - 620:end - 620].mean() >= 0.45 for start, end in bands):
                return []
        if not bands:
            return []
        preview = any(saturated[start - 620:end - 620].mean() >= 0.45 for start, end in bands)
        rows: list[tuple[str, list[int], bool]] = []
        for start, end in bands:
            pixels = frame[start:end, 75:460, :3].astype(np.int16)
            counts = {name: int(mask.sum()) for name, mask in cls._attribute_masks(pixels).items()}
            ranked = sorted(counts, key=counts.get, reverse=True)
            best, second = counts[ranked[0]], counts[ranked[1]]
            if preview and best < 40:
                b, g, r = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
                tinted = {
                    "Vo": (r >= 180) & (g <= 180) & (b - g >= 10) & (r - g >= 30) & (r - b >= 15),
                    "Da": (b >= 190) & (r <= 180) & (g >= 110) & (b - r >= 30) & (g - r >= 15),
                    "Vi": (r >= 200) & (g >= 150) & (b <= 200) & (r - b >= 30) & (g - b >= 10),
                }
                counts = {name: int(mask.sum()) for name, mask in tinted.items()}
                ranked = sorted(counts, key=counts.get, reverse=True)
                best, second = counts[ranked[0]], counts[ranked[1]]
            if best < 40 or best < second * 2:
                return []
            is_selected = bool(saturated[start - 620:end - 620].mean() >= 0.45)
            rows.append((ranked[0], [52, start, 616, end - start], is_selected))
        return rows

    @classmethod
    def _observations_stable(cls, prev_rows, cur_rows, prev_image, cur_image) -> bool:
        """校验三横条几何及按钮内部像素稳定（忽略边缘微光与已选行箭头动效）。"""
        if not prev_rows or not cur_rows or len(prev_rows) != len(cur_rows):
            return False
        geometry_ok = all(
            a[0] == b[0]
            and all(abs(p - q) <= tol for p, q, tol in zip(a[1], b[1], (3, 3, 4, 4)))
            for a, b in zip(prev_rows, cur_rows)
        )
        if not geometry_ok:
            return False
        before = cls._np_ready(prev_image)
        after = cls._np_ready(cur_image)
        if before is None or after is None or before.shape != after.shape:
            return geometry_ok
        for _, (x, y, w, h), _ in cur_rows:
            old = before[y + 12:y + h - 12:3, x + 28:x + w - 28:3, :3].astype(np.float32)
            new = after[y + 12:y + h - 12:3, x + 28:x + w - 28:3, :3].astype(np.float32)
            if not old.size or float(np.mean(np.abs(old - new).mean(axis=2) > 12)) > 0.25:
                return False
        return True

    @classmethod
    def _is_lesson_header_present(cls, context: Context, image) -> bool:
        """白底标题预筛 + OCR 确认左上「授業」仍在屏，防止行检测瞬漏被误判为离页。"""
        frame = cls._np_ready(image)
        if frame is None or context is None or not callable(getattr(context, "run_recognition", None)):
            return False
        panel = frame[40:155:2, 32:192:2, :3]
        if float((panel.min(axis=2) >= 190).mean()) < 0.40:
            return False
        modal = frame[310:420:2, 180:540:2, :3].astype(np.int16)
        modal_neutral = (modal.min(axis=2) >= 215) & ((modal.max(axis=2) - modal.min(axis=2)) <= 25)
        if float(modal_neutral.mean()) > 0.85:
            # 仅当弹窗两侧外缘被压暗幕遮挡（非全屏亮白背景/亮衣）时视作居中白弹窗拦截。
            left_margin = frame[310:420:2, :45:2, :3]
            right_margin = frame[310:420:2, 675::2, :3]
            if float(left_margin.mean()) < 165.0 and float(right_margin.mean()) < 165.0:
                return False
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": [30, 35, 150, 115],
                        "expected": r"^授業$",
                    }
                },
            )
            return bool(reco and reco.hit)
        except Exception:  # pylint: disable=broad-except
            return False

    @classmethod
    def _detect_ocr_choice_rows(cls, context: Context, image) -> list[tuple[str, list[int], bool]]:
        """长文案切裂紫幕阴影条时的 OCR 三行兜底定位（需同时确认局部属性图标）。"""
        frame = cls._np_ready(image)
        if frame is None or context is None or not callable(getattr(context, "run_recognition", None)):
            return []
        try:
            detail = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": [40, 650, 550, 300],
                        "expected": r"[^\n]+",
                    }
                },
            )
        except Exception:  # pylint: disable=broad-except
            return []
        if not (detail and detail.hit):
            return []
        candidates = []
        raw_rows = list(getattr(detail, "all_results", None) or getattr(detail, "filtered_results", None) or ())
        for result in raw_rows:
            box = common.coerce_box4(getattr(result, "box", None))
            if box is None:
                continue
            x, y, w, h = box
            center = y + h // 2
            score = getattr(result, "score", 1.0)
            text = re.sub(r"\s+", "", str(getattr(result, "text", "") or ""))
            if (
                (score is None or float(score) >= 0.65)
                and 45 <= x <= 180
                and w >= 100
                and 20 <= h <= 60
                and 675 <= center <= 925
                and len(text) >= 3
                and not re.fullmatch(r"[\d+\-/]+", text)
            ):
                candidates.append((center, x, w))
        groups = []
        for row in sorted(candidates):
            if groups and abs(row[0] - groups[-1][0]) <= 18:
                if row[2] > groups[-1][2]:
                    groups[-1] = row
            else:
                groups.append(row)
        if len(groups) != 3 or any(not 80 <= b[0] - a[0] <= 125 for a, b in zip(groups, groups[1:])):
            return []
        rows: list[tuple[str, list[int], bool]] = []
        for center, _, _ in groups:
            pixels = frame[center - 25:center + 25, 75:460, :3].astype(np.int16)
            b, g, r = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
            masks = cls._attribute_masks(pixels)
            tinted = {
                "Vo": (r >= 180) & (g <= 180) & (b - g >= 10) & (r - g >= 30) & (r - b >= 15),
                "Da": (b >= 190) & (r <= 180) & (g >= 110) & (b - r >= 30) & (g - r >= 15),
                "Vi": (r >= 200) & (g >= 150) & (b <= 200) & (r - b >= 30) & (g - b >= 10),
            }
            counts = {name: int((masks[name] | tinted[name]).sum()) for name in masks}
            ranked = sorted(counts, key=counts.get, reverse=True)
            if counts[ranked[0]] < 40 or counts[ranked[0]] < 2 * counts[ranked[1]]:
                return []
            bar_pixels = frame[center - 25:center + 25, 120:610, :3].astype(np.int16)
            sat = cls._attribute_masks(bar_pixels)
            selected = bool((sat["Vo"] | sat["Da"] | sat["Vi"]).mean() >= 0.45)
            rows.append((ranked[0], [52, center - 37, 616, 74], selected))
        return rows

    @classmethod
    def _frame_region_changed(cls, before_image, after_image) -> bool:
        before = cls._np_ready(before_image)
        after = cls._np_ready(after_image)
        if before is None or after is None or before.shape != after.shape:
            return True
        old = before[640:960:4, 20:700:4, :3].astype(np.float32)
        new = after[640:960:4, 20:700:4, :3].astype(np.float32)
        return bool(old.size and float(np.mean(np.abs(old - new))) > 8.0)

    def _detect_option_rows(self, context: Context, image) -> list[tuple[str, list[int], bool]]:
        rows = self._detect_choice_rows(image)
        if not rows and self._is_lesson_header_present(context, image):
            rows = self._detect_ocr_choice_rows(context, image)
        return rows

    @classmethod
    def _has_choice_or_preview_bars(cls, image) -> bool:
        """检测首击后画面是否仍处于三横条或实色高亮预览态（防把已离页帧误作对比基线）。"""
        if cls._detect_choice_rows(image):
            return True
        frame = cls._np_ready(image)
        if frame is None:
            return False
        area = frame[620:970, 120:610, :3].astype(np.int16)
        colors = cls._attribute_masks(area)
        saturated = colors["Vo"] | colors["Da"] | colors["Vi"]
        row_mask = saturated.mean(axis=1) >= 0.45
        return any(end - start >= 35 for start, end in cls._segments(row_mask))

    def _run_dynamic_option(self, context: Context, category: str, initial_image, initial_rows) -> bool:
        """动态三横条路径：内部像素稳定帧 -> 两步点击（兼容已选预览态）-> 双帧变化离页确认。"""
        target_idx = self.CATEGORY_ORDER.index(category)
        label = self.CATEGORY_LABELS[category]
        prev_rows = initial_rows
        prev_image = initial_image
        cur_rows = initial_rows
        cur_image = initial_image

        # 1) 等待三横条内部像素稳定（同步兼容像素条与长文案 OCR 兜底行）
        for _ in range(self.STABLE_MAX_POLLS):
            if not common.wait_running(context, self.STABLE_POLL_INTERVAL):
                common.check_stop(context)
                return False
            fresh = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            fresh_rows = self._detect_option_rows(context, fresh)
            if fresh_rows and self._observations_stable(prev_rows, fresh_rows, prev_image, fresh):
                cur_rows, cur_image = fresh_rows, fresh
                break
            if fresh_rows:
                prev_rows, prev_image = fresh_rows, fresh
                cur_rows, cur_image = fresh_rows, fresh

        box = cur_rows[target_idx][1]
        already_selected = cur_rows[target_idx][2]
        pos = (box[0] + box[2] // 2, box[1] + box[3] // 2)
        logger.debug(f"HIF授业选项详情: 动态三横条选择并确认{label} @ {pos}（已预览={already_selected}）")
        logger.info(f"HIF授业选项: 选择{label}")
        self._arm_recognition_gate(cur_image)
        clicked_image = cur_image.copy() if hasattr(cur_image, "copy") else cur_image
        clicks = 0

        # 2) 两步确认：未预览时先首击再次击；若重入时目标已处预览态，首击即提交。
        if not common.click_running(context, pos[0], pos[1], delay=self.OPTION_CONFIRM_DELAY):
            common.check_stop(context)
            return False
        clicks += 1
        if not already_selected:
            post_click1 = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            if post_click1 is not None and self._has_choice_or_preview_bars(post_click1):
                clicked_image = post_click1.copy() if hasattr(post_click1, "copy") else post_click1
            if not common.click_running(context, pos[0], pos[1], delay=self.EXIT_POLL_INTERVAL):
                common.check_stop(context)
                return False
            clicks += 1

        # 3) 双帧离页确认：需连续 2 帧无三横条且画面较点击前发生像素变化；若仍滞留则有界补点。
        deadline = time.monotonic() + self.EXIT_CONFIRM_TIMEOUT
        missing = 0
        stable_prev_rows = None
        stable_prev_img = None
        while time.monotonic() < deadline:
            common.check_stop(context)
            frame = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            rows = self._detect_option_rows(context, frame)
            if not rows:
                changed = self._frame_region_changed(clicked_image, frame)
                missing = missing + 1 if changed else 0
                stable_prev_rows = None
                stable_prev_img = None
                if missing >= self.EXIT_STABLE_FRAMES:
                    return True
            else:
                missing = 0
                if clicks < self.MAX_DYNAMIC_CLICKS and stable_prev_rows is not None and self._observations_stable(
                    stable_prev_rows, rows, stable_prev_img, frame
                ):
                    retry_box = rows[target_idx][1]
                    retry_pos = (retry_box[0] + retry_box[2] // 2, retry_box[1] + retry_box[3] // 2)
                    logger.debug(f"HIF授业选项: 选项页仍滞留，补点确认{label} @ {retry_pos}")
                    clicked_image = frame.copy() if hasattr(frame, "copy") else frame
                    if not common.click_running(context, retry_pos[0], retry_pos[1], delay=self.EXIT_POLL_INTERVAL):
                        common.check_stop(context)
                        return False
                    clicks += 1
                    stable_prev_rows = None
                    stable_prev_img = None
                    continue
                stable_prev_rows = rows
                stable_prev_img = frame
            if not common.wait_running(context, self.EXIT_POLL_INTERVAL):
                common.check_stop(context)
                return False
        return True

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        category = self._read_category(context)
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        dynamic_rows = self._detect_option_rows(context, image)
        if dynamic_rows:
            return self._run_dynamic_option(context, category, image, dynamic_rows)

        pos = self.OPTION_POSITIONS[category]
        label = self.CATEGORY_LABELS[category]
        logger.debug(f"HIF授业选项详情: 固定坐标选择并确认{label} @ {pos}")
        logger.info(f"HIF授业选项: 选择{label}")
        self._arm_recognition_gate(image)
        if not common.click_running(context, pos[0], pos[1], delay=self.OPTION_CONFIRM_DELAY):
            common.check_stop(context)
            return False
        common.click_running(context, pos[0], pos[1], delay=0.5)
        common.check_stop(context)
        return True


# 基类不单独注册：流水线只使用下方两个子类，子类各自注册并包装日期中断。
class ProduceHIF__ProduceUseItemClickAuto(CustomAction):
    """道具页点选指定道具（模板命中框中心，未命中回退固定坐标）。
    因 MAA 无法传参 custom_action_param，按道具拆为独立子类防重复点击。"""

    # 道具卡片本体中心(实测720x1280校准): L票券(575,970)、S球(660,975)
    # 模板按卡片本体裁,命中中心=卡片中心(resource/base/image/produce/hif_item_*.png)
    # 子类通过 _TARGET 指定只点哪个道具
    ITEM_ROI = [510, 900, 210, 170]   # 两道具卡片搜索区(720x1280)
    ITEM_THRESHOLD = 0.8
    CLICK_DELAY = 0.4
    TPL = ""            # 子类填充: 模板
    FALLBACK = (0, 0)   # 子类填充: 回退坐标
    LABEL = ""          # 子类填充: 日志名

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        # 由子类决定点哪个道具
        try:
            image = common._hif_nonbattle_screencap(context)
        except Exception as e:
            logger.debug(f"HIF使用道具: {self.LABEL}截图失败详情 {e!r}")
            logger.warning(f"HIF使用道具: {self.LABEL}截图失败（{e}），将改用默认位置点击")
            image = None
        common.check_stop(context)
        hit = None
        box_str = ""
        if image is not None:
            try:
                reco = context.run_recognition(
                    "ProduceHIF__ProduceIdentityMatch", image,
                    pipeline_override={"ProduceHIF__ProduceIdentityMatch": {"recognition": "TemplateMatch",
                                                                "template": self.TPL, "roi": self.ITEM_ROI,
                                                                "threshold": self.ITEM_THRESHOLD}},
                )
                if reco and reco.hit and reco.filtered_results:
                    b = common.coerce_box4(getattr(reco.filtered_results[0], "box", None))
                    if b is not None:
                        hit = (b[0] + b[2] // 2, b[1] + b[3] // 2)
                        box_str = f"（模板命中 box={list(b)}）"
            except Exception as e:
                logger.debug(f"HIF使用道具: {self.LABEL}识别异常详情 {e!r}")
                logger.warning(f"HIF使用道具: {self.LABEL}识别异常（{e}），将改用默认位置点击")
        common.check_stop(context)
        click_pos = hit or self.FALLBACK
        logger.debug(
            f"HIF使用道具详情: 点{self.LABEL} @ {click_pos}"
            + (box_str if hit else "（模板未命中，用默认坐标）")
        )
        logger.info(f"HIF使用道具: 使用{self.LABEL}")
        common.click_running(context, click_pos[0], click_pos[1], delay=self.CLICK_DELAY)
        common.check_stop(context)
        return True


@AgentServer.custom_action("ProduceHIF__ProduceUseNoteClickAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceUseNoteClickAuto(ProduceHIF__ProduceUseItemClickAuto):
    """点笔记数量提升道具(ProduceHIF__ProduceUseNote)。只点这个,避免重复。"""
    TPL = "hif/produce/hif_item_ticket.png"
    FALLBACK = (575, 970)
    LABEL = "笔记数量提升"


@AgentServer.custom_action("ProduceHIF__ProduceUsePtClickAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceUsePtClickAuto(ProduceHIF__ProduceUseItemClickAuto):
    """点支援强化Pt提升道具(ProduceHIF__ProduceUsePt)。只点这个,避免重复。"""
    TPL = "hif/produce/hif_item_skillball.png"
    FALLBACK = (660, 975)
    LABEL = "支援强化Pt提升"


@AgentServer.custom_action("ProduceHIF__ProduceSkipShowAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceSkipShowAuto(CustomAction):
    """跳过演出：横屏时点右上两次、左上一次（限坐标在画面内），异常直接交还流水线。"""

    TARGETS = ((1192, 80), (1192, 80), (20, 20))
    CLICK_INTERVAL = 0.3
    UNROTATED_WAIT = 1.0

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        node = getattr(argv, "node_name", None) or "?"
        controller = context.tasker.controller
        for target_x, target_y in self.TARGETS:
            if context.tasker.stopping:
                return True
            try:
                image = controller.post_screencap().wait().get()
            except Exception as exc:
                logger.debug(f"{node}: 跳过演出截图异常: {exc!r}")
                logger.warning(f"HIF跳过演出: 截图异常（{exc}），将自动重试")
                return True
            if image is None or getattr(image, "size", 0) == 0:
                logger.debug(f"{node}: 跳过演出截图失败")
                logger.warning("HIF跳过演出: 截图失败，将自动重试")
                return True
            height, width = image.shape[:2]
            if height >= width:
                if unrotated_show(image):
                    # 模拟器未转横屏：不点跳过，稍等后交还流水线，等演出自然放完。
                    common.wait_running(context, self.UNROTATED_WAIT, step=self.UNROTATED_WAIT)
                elif callable(getattr(context, "run_recognition", None)):
                    common._hif_retry_network(context, image)
                # 演出已结束或尚在切屏，交还流水线判断，避免误点结算页面。
                return True
            if common._hif_stopping(context):
                return True
            x = max(0, min(width - 1, target_x))
            y = max(0, min(height - 1, target_y))
            if not controller.post_click(x, y).wait().succeeded:
                logger.debug(f"{node}: 跳过演出点击失败 @ ({x}, {y})")
                logger.warning("HIF跳过演出: 点击失败，将自动重试")
                return True
            if not common.wait_running(context, self.CLICK_INTERVAL):
                return True
        return True


@AgentServer.custom_action("ProduceHIF__ProduceHIFClickRecoBoxAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFClickRecoBoxAuto(CustomAction):
    """点击前序识别框中心；结算生成节点在等待后重截重验，按钮仍在当前画面时才点击以防跨页误点。"""

    CLICK_DELAY = 0.3
    SETTLEMENT_REVERIFY_NODES = frozenset({
        "ProduceHIF__ProduceGeneration",
        "ProduceHIF__ProduceHIFGenerateFlag",
        "ProduceHIF__ProduceHIFDefeatGenerate",
        "ProduceHIF__ProduceEndNext",
    })
    BRIGHT_ORANGE_ENABLED_NODES = frozenset({
        "ProduceHIF__ProduceEndNext",
        "ProduceHIF__ProduceEventResultButton",
        "ProduceHIF__ProduceNext",
    })
    # 实机亮橙启用态次へ框内占比 ~0.62–0.86，变暗禁用态为 0.000–0.005（对齐 drinks.py R>=235 口径）。
    BRIGHT_ORANGE_MIN_FRAC = 0.35

    @classmethod
    def _is_bright_orange_enabled(cls, image, box) -> bool:
        """校验结算/活动橙色按钮处于亮橙启用态（委托 ui_vision 720p 门禁；拒绝纯黑/纯白平帧，非数组桩放行）。"""
        if not hasattr(image, "dtype") or not isinstance(getattr(image, "shape", None), tuple):
            return True
        from extensions.hif import ui_vision
        if not ui_vision.is_ndarray(image):
            return True
        norm_box = common.coerce_box4(box, require_positive=True)
        if norm_box is None:
            return False
        return ui_vision.is_bright_orange_button_enabled(
            image,
            norm_box,
            inset=True,
            min_active_frac=cls.BRIGHT_ORANGE_MIN_FRAC,
        )

    @staticmethod
    def _reverify_node(context: Context, node: str, image):
        """结算节点复验时屏蔽 focus，避免重复刷出「回忆已生成」等前置焦点日志。"""
        try:
            return context.run_recognition(node, image, pipeline_override={node: {"focus": None}})
        except TypeError as exc:
            if "pipeline_override" not in str(exc):
                raise
            return context.run_recognition(node, image)

    @staticmethod
    def _clear_click_1_hit_count(context: Context, node: str) -> None:
        """结算成功点击后尽力清零 ProduceHIF__Click_1 计数，防止结算长链触及 max_hit 上限。"""
        clear = getattr(context, "clear_hit_count", None)
        if not callable(clear):
            return
        try:
            clear("ProduceHIF__Click_1")
        except Exception as error:  # pylint: disable=broad-except
            logger.debug(f"{node}: 清理 ProduceHIF__Click_1 命中计数失败 {error!r}")

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        node = getattr(argv, "node_name", None) or "?"
        raw_argv_box = getattr(argv, "box", None)
        box = common.coerce_box4(raw_argv_box, require_positive=True)
        fallback_coords = None if box is not None else common.coerce_coords(raw_argv_box, min_len=2)
        image = None
        if node in self.SETTLEMENT_REVERIFY_NODES:
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            detail = self._reverify_node(context, node, image)
            if not detail or not getattr(detail, "hit", False):
                logger.debug(f"{node}: 结算等待后画面已切走，跳过点击防跨页误点")
                return True
            raw_detail_box = getattr(detail, "box", None)
            fresh_box = common.coerce_box4(raw_detail_box, require_positive=True)
            if fresh_box is not None:
                box = fresh_box
            elif box is None:
                fallback_coords = common.coerce_coords(raw_detail_box, min_len=2) or fallback_coords
        if box is not None:
            if node in self.BRIGHT_ORANGE_ENABLED_NODES:
                if image is None:
                    controller = getattr(getattr(context, "tasker", None), "controller", None)
                    if callable(getattr(controller, "post_screencap", None)):
                        image = common._hif_nonbattle_screencap(context)
                        common.check_stop(context)
                if image is not None and not self._is_bright_orange_enabled(image, box):
                    logger.debug(f"{node}: 按钮处于变暗禁用态（非亮橙），跳过点击防抢点")
                    return True
            cx = box[0] + box[2] // 2
            cy = box[1] + box[3] // 2
            box_log = list(box)
        elif fallback_coords is not None and len(fallback_coords) == 2:
            cx, cy = fallback_coords[0], fallback_coords[1]
            box_log = list(fallback_coords)
        else:
            logger.debug(f"{node}: 无前序识别框，无法点击")
            logger.warning("HIF通用点击: 未获取到可点击区域，跳过")
            return True
        logger.debug(f"{node}: 点击识别框中心 @ ({cx}, {cy})（box={box_log}）")
        if common.click_running(context, cx, cy, delay=self.CLICK_DELAY):
            self._clear_click_1_hit_count(context, node)
        common.check_stop(context)
        return True


@AgentServer.custom_action("ProduceHIF__ProduceHIFReChallengeAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFReChallengeAuto(CustomAction):
    """本战1结果页按玩家分数决定再挑战；用玩家行独有的「ログ」按钮定位。"""

    RE_CHALLENGE_POS = (134, 1131)   # 底部「再挑戦」按钮中心(230319实测,仅确认仍有次数时回退)
    NEXT_POS         = (360, 1095)   # 「次へ」按钮中心(模板未命中时回退)
    NEXT_TPL         = "hif/produce/hif_result_next.png"
    NEXT_ROI         = [180, 1030, 400, 180]
    NEXT_THRESHOLD   = 0.7
    RECHALLENGE_TPL  = "hif/produce/hif_rechallenge.png"   # 纯白胶囊内「↺ 再挑戦」模板(156x42, 720x1280 基准)
    RECHALLENGE_TPL_SIZE = (156, 42)
    RECHALLENGE_ROI  = [10, 1080, 220, 100]
    # 「あとN回」与免费再挑战徽章在再挑战按钮左上；N=0 或徽章/按钮不出现时必须推进，不能再点固定坐标。
    RECHALLENGE_COUNT_ROI = [8, 1060, 182, 50]
    RECHALLENGE_COUNT_EXPECT = r"(?:あと)?\d+回"
    # 顶部「H.I.F本戦 ラウンド1結果」判定区
    # 用「ラウンド1結果」完整匹配: 不能带「本戦」(授业/训练行动屏顶部「H.I.F本戦まで N日」含「本戦」会误判,
    # 卡死授业); 也不能只用「ラウンド1」(本战过渡/结算屏顶部也会出现孤立的「ラウンド1」,日志02:11:33实证
    # 会二次触发再点次へ)。只有真正的本战1结果屏才含「ラウンド1結果」。
    ROUND1_ROI = [0, 70, 420, 80]
    ROUND1_EXPECT = r"ラウンド1結果"
    # 覆盖四人顺位列表和玩家行的「ログ」按钮；分数<门槛才再挑战。
    SCORE_ROI = [0, 240, 720, 710]
    THRESHOLD = 700000   # 用户分数低于此分才再挑戦(70万)
    CLICK_DELAY = 0.5

    def _find_next(self, context, image) -> Optional[tuple]:
        """优先模板匹配「次へ」按钮，返回中心坐标；未命中返回 None。"""
        if image is None or not callable(getattr(context, "run_recognition", None)):
            return None
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "template": self.NEXT_TPL,
                        "roi": list(self.NEXT_ROI),
                        "threshold": self.NEXT_THRESHOLD,
                    }
                },
            )
        except Exception:  # pylint: disable=broad-except
            return None
        if reco and reco.hit and reco.filtered_results:
            b = common.coerce_box4(getattr(reco.filtered_results[0], "box", None))
            if b is not None:
                return (b[0] + b[2] // 2, b[1] + b[3] // 2)
        return None

    _active_run_getter = None

    @classmethod
    def _active_run(cls):
        getter = cls._active_run_getter
        if callable(getter):
            return getter()
        try:
            from . import entry_recovery
            return entry_recovery.get_active_run()
        except Exception:  # pylint: disable=broad-except
            return None

    def _find_rechallenge(self, context, image) -> Optional[tuple]:
        """模板匹配「再挑戦」按钮，返回中心坐标；匹配不到返回 None。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "template": self.RECHALLENGE_TPL,
                        "roi": self.RECHALLENGE_ROI,
                        "threshold": 0.85,
                    }
                },
            )
        except Exception:
            return None
        if reco and reco.hit and reco.filtered_results:
            b = common.coerce_box4(getattr(reco.filtered_results[0], "box", None))
            if b is not None:
                return (b[0] + b[2] // 2, b[1] + b[3] // 2)
        return None

    @classmethod
    def _rechallenge_enabled(cls, image, pos) -> bool:
        """委托 ui_vision 校验再挑戦按钮启用态（720p 归一、胶囊内缩防渗边、拒绝平帧与置灰）。"""
        if pos is None:
            return False
        box4 = common.coerce_box4(pos, require_positive=True)
        if box4 is not None:
            box = list(box4)
        else:
            coords = common.coerce_coords(pos, min_len=2)
            if coords is None or len(coords) != 2:
                return False
            w, h = cls.RECHALLENGE_TPL_SIZE
            box = [coords[0] - w // 2, coords[1] - h // 2, w, h]
        from extensions.hif import ui_vision
        return ui_vision.is_retry_button_enabled(image, box, inset=True, allow_white=True)

    def _read_rechallenge_count(self, context, image) -> Optional[int]:
        """读取「あとN回」；返回 None 表示该按钮或其次数徽章不在当前结果页。"""
        text = self._ocr(context, image, self.RECHALLENGE_COUNT_ROI, self.RECHALLENGE_COUNT_EXPECT)
        match = re.search(r"(\d+)", text)
        return int(match.group(1)) if match else None

    def _ocr(self, context, image, roi, expected):
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore", image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {"recognition": "OCR", "roi": roi, "expected": expected}},
            )
        except Exception:
            return ""
        if not (reco and reco.hit and reco.filtered_results):
            return ""
        return "".join(r.text for r in reco.filtered_results)

    def _read_my_score(self, context, image) -> Optional[int]:
        """读取「ログ」按钮左侧同排的分数，不依赖固定偶像名或排名。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.SCORE_ROI,
                        "expected": r"ログ|日志|日誌|\d+",
                    }
                },
            )
        except Exception:
            return None
        if not (reco and reco.hit and reco.filtered_results):
            return None
        results = reco.filtered_results
        log_boxes = [
            b
            for r in results
            if re.sub(r"\s", "", r.text) in ("ログ", "日志", "日誌")
            and (b := common.coerce_box4(getattr(r, "box", None))) is not None
            and b[0] >= 600
        ]
        if len(log_boxes) != 1:
            logger.debug(f"HIF本战1分数详情: 无法唯一定位日志按钮 OCR={[(r.text, r.box) for r in results]}")
            logger.warning("HIF本战1分数: 未能唯一定位玩家分数行，暂不判定分数")
            return None
        log_box = log_boxes[0]
        scores = []
        for r in results:
            b = common.coerce_box4(getattr(r, "box", None))
            if b is None:
                continue
            text = re.sub(r"\s", "", r.text)
            if not re.fullmatch(r"[0-9]+(?:[,，][0-9]{3})*", text):
                continue
            if 200 <= b[0] and b[0] + b[2] <= log_box[0] and abs(b[1] + b[3] / 2 - log_box[1] - log_box[3] / 2) < 40:
                scores.append(int(re.sub(r"[^0-9]", "", text)))
        if len(scores) == 1:
            return scores[0]
        logger.debug(f"HIF本战1分数详情: 玩家行分数数量={len(scores)} OCR={[(r.text, r.box) for r in results]}")
        if not scores:
            logger.warning("HIF本战1分数: 未在玩家行识别到分数，暂不判定分数")
        else:
            logger.warning("HIF本战1分数: 识别到多个候选分数，暂不判定分数")
        return None

    def _read_threshold(self, context) -> int:
        """读取本战1重开分数线（优先任务节点 max_hit，回退 v2 schedule，兜底 700000）。"""
        try:
            nd = context.get_node_data("ProduceHIF__ProduceHIFReChallengeFlag")
            if nd is not None and nd.get("max_hit"):
                return int(nd["max_hit"])
        except Exception:
            pass
        schedule = ProduceHIF__ProduceChooseEventBase._v2_schedule(context)
        if isinstance(schedule, dict):
            thr = schedule.get("exam1_retry_threshold")
            if type(thr) is int and thr > 0:
                return thr
        return self.THRESHOLD

    RECHALLENGE_NEXT_NODES = (
        "[JumpBack]ProduceHIF__ProduceNetworkRetry",
        "ProduceHIF__DateRecover",
        "[JumpBack]ProduceHIF__ProduceHideNotice",
        "[JumpBack]ProduceHIF__ProduceHIFRetryConfirm",
        "ProduceHIF__ProduceHIFRetryBattleReady",
    )
    ROUND1_TRANSITION_NEXT_NODES = ("ProduceHIF__ProduceHIFRound1Transition",)

    @staticmethod
    def _set_next(context, node_name: str, targets: list[str], label: str) -> None:
        override_next = getattr(context, "override_next", None)
        if not callable(override_next):
            return
        try:
            override_next(node_name, list(targets))
        except Exception as error:  # pylint: disable=broad-except
            logger.debug(f"HIF本战1再挑战: {label}参数更新失败 {error!r}")
            logger.warning(f"HIF本战1再挑战: 切换后续流程失败: {error}")

    @classmethod
    def _prepare_round1_transition(cls, context, node_name: str) -> None:
        cls._set_next(context, node_name, list(cls.ROUND1_TRANSITION_NEXT_NODES), "次へ过渡链路")
        clear = getattr(context, "clear_hit_count", None)
        if not callable(clear):
            return
        try:
            clear("ProduceHIF__Click_1")
        except Exception as error:  # pylint: disable=broad-except
            logger.debug(f"HIF本战1再挑战: 清理 ProduceHIF__Click_1 命中计数失败 {error!r}")

    def run(self, context, argv) -> bool:
        common.check_stop(context)
        node_name = getattr(argv, "node_name", None) or "ProduceHIF__ProduceHIFReChallengeFlag"
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        top = self._ocr(context, image, self.ROUND1_ROI, self.ROUND1_EXPECT)
        # SKIP本战1 优先级高于本战1再挑战：若在结果页仍顺手记录本战1分数，直接推进结果页。
        if ProduceHIF__ProduceCardsAuto._load_hif_battle_skip(context, 1):
            if top:
                my_score = self._read_my_score(context, image)
                run = self._active_run()
                if run is not None and not run.finalized and my_score is not None:
                    run.record_exam1_score(my_score)
            next_pos = self._find_next(context, image) or self.NEXT_POS
            logger.debug(f"HIF本战1再挑战详情: SKIP本战1已开启 → 点次へ @ {next_pos}")
            logger.info("HIF本战1再挑战: SKIP本战1已开启，忽略再挑战，点击「次へ」继续")
            self._prepare_round1_transition(context, node_name)
            common.click_running(context, next_pos[0], next_pos[1], delay=self.CLICK_DELAY)
            common.check_stop(context)
            return True
        if not top:
            logger.debug("HIF本战1再挑战: 非本战1结果界面，跳过")
            self._set_next(context, node_name, ["ProduceHIF__ProduceEntryHIF"], "非结果页回退入口")
            return True
        my_score = self._read_my_score(context, image)
        run = self._active_run()
        if run is not None and not run.finalized and my_score is not None:
            run.record_exam1_score(my_score)
        threshold = self._read_threshold(context)
        logger.debug(f"HIF本战1再挑战: 顶部判定=[{top}] 用户分数={my_score} 分数线={threshold}")
        common.check_stop(context)
        # 分数 < 配置分数线才再挑战；达标/读不到 → 优先模板点「次へ」推进，并显式还原次へ过渡链防持久污染。
        did_rechallenge = False
        if my_score is not None and my_score < threshold:
            pos = self._find_rechallenge(context, image)
            remaining = self._read_rechallenge_count(context, image)
            # 模板可能因「あとN回」数字变化而不命中；有正数次数时仍允许安全地按坐标点击。
            if remaining == 0:
                target = self._find_next(context, image) or self.NEXT_POS
                logger.debug(f"HIF本战1再挑战详情: 剩余0次 → 点次へ @ {target}")
                logger.info(f"HIF本战1再挑战: 分数 {my_score} 低于分数线 {threshold}，再挑战剩余 0 次，点击「次へ」继续")
            elif remaining is not None and remaining > 0:
                target = pos or self.RE_CHALLENGE_POS
                did_rechallenge = True
                logger.debug(f"HIF本战1再挑战详情: 剩余{remaining}次 → 点再挑戦 @ {target}")
                logger.info(f"HIF本战1再挑战: 分数 {my_score} 低于分数线 {threshold}，剩余 {remaining} 次，点击「再挑戦」")
            elif pos is not None and not self._rechallenge_enabled(image, pos):
                target = self._find_next(context, image) or self.NEXT_POS
                logger.debug(f"HIF本战1再挑战详情: 按钮置灰 → 点次へ @ {target}")
                logger.info(f"HIF本战1再挑战: 分数 {my_score} 低于分数线 {threshold}，再挑战按钮已置灰不可用，点击「次へ」继续")
            elif pos is not None:
                # OCR 可能漏读徽章；若已可靠识别到可点击的再挑战按钮，仍执行重开。
                did_rechallenge = True
                logger.debug(f"HIF本战1再挑战详情: 次数OCR未读到但按钮可见 → 点再挑戦 @ {pos}")
                logger.info(f"HIF本战1再挑战: 分数 {my_score} 低于分数线 {threshold}，再挑战按钮可用，点击「再挑戦」")
                target = pos
            else:
                target = self._find_next(context, image) or self.NEXT_POS
                logger.debug(f"HIF本战1再挑战详情: 次数用完或按钮不存在 → 点次へ @ {target}")
                logger.info(f"HIF本战1再挑战: 分数 {my_score} 低于分数线 {threshold}，再挑战次数已用完或按钮不可用，点击「次へ」继续")
            if did_rechallenge and run is not None and not run.finalized:
                run.increment_exam1_retries(1)
                run.record_event("exam1_retry", score=my_score, attempt=run.exam1_retries)
            if did_rechallenge:
                # 点「再挑戦」后显式接入再挑戦確認复核与进战就绪等待，不走本战1后过渡盲点。
                self._set_next(context, node_name, list(self.RECHALLENGE_NEXT_NODES), "再挑戦確認链路")
            else:
                self._prepare_round1_transition(context, node_name)
            common.click_running(context, target[0], target[1], delay=self.CLICK_DELAY)
        elif my_score is not None:
            next_pos = self._find_next(context, image) or self.NEXT_POS
            logger.debug(f"HIF本战1再挑战详情: 达标 → 点次へ @ {next_pos}")
            logger.info(f"HIF本战1再挑战: 分数 {my_score} 已达标（分数线 {threshold}），点击「次へ」继续")
            self._prepare_round1_transition(context, node_name)
            common.click_running(context, next_pos[0], next_pos[1], delay=self.CLICK_DELAY)
        else:
            next_pos = self._find_next(context, image) or self.NEXT_POS
            logger.debug(f"HIF本战1再挑战详情: 未读到分数 → 点次へ @ {next_pos}")
            logger.info("HIF本战1再挑战: 未识别到当前分数，点击「次へ」继续")
            self._prepare_round1_transition(context, node_name)
            common.click_running(context, next_pos[0], next_pos[1], delay=self.CLICK_DELAY)
        common.check_stop(context)
        return True
