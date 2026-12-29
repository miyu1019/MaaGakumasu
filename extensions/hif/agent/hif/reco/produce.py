import re
import time
from typing import Union, Optional

import numpy as np

from utils import logger
from maa.define import RectType
from maa.context import Context
from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition
from extensions.hif.recovery import state as _hif_recovery
from extensions.hif.show_screen import unrotated_show
from ..action.produce import (
    ProduceHIF__ProduceCardsAuto,
    ProduceHIF__ProduceHIFConsultAuto,
    ProduceHIF__ProduceHIFLessonAuto,
    ProduceHIF__ProduceHIFOptionAuto,
    ProduceHIF__ProduceHIFRestAuto,
    ProduceHIF__ProduceHIFTrainAuto,
)


@AgentServer.custom_recognition('ProduceHIF__DateRequestedAuto')
class ProduceHIF__DateRequestedAuto(CustomRecognition):
    def analyze(self, context, argv):
        return CustomRecognition.AnalyzeResult(
            box=[0, 0, 1, 1] if _hif_recovery.date_requested else None, detail={'detail': '日期中断恢复'})


@AgentServer.custom_recognition('ProduceHIF__ProduceHIFRecoveryExpiredAuto')
class ProduceHIF__ProduceHIFRecoveryExpiredAuto(CustomRecognition):
    def analyze(self, context, argv):
        state = _hif_recovery.bind(argv)
        expired = state.deadline is not None and state.now() >= state.deadline
        return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1] if expired else None, detail={'detail': '恢复预算检查'})


@AgentServer.custom_recognition('ProduceHIF__ProduceExtraTurns')
class ProduceHIF__ProduceExtraTurns(CustomRecognition):
    """独立查询待转入倒计时的额外回合；不触发出牌或用饮。"""
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        count = ProduceHIF__ProduceCardsAuto._read_extra_turn_count(context, argv.image)
        return CustomRecognition.AnalyzeResult(
            box=ProduceHIF__ProduceCardsAuto.EXTRA_TURN_ROI if count and count > 0 else None,
            detail={'extra_turns': count, 'confirmed': count is not None})


@AgentServer.custom_recognition("ProduceHIF__ProduceShowStart")
class ProduceHIF__ProduceShowStart(CustomRecognition):
    """只读判断演出开始（横屏旋转或竖屏演出画面）；不执行任何点击副作用。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = argv.image
        height, width = image.shape[0], image.shape[1]
        if height < width:
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "屏幕旋转"})
        if unrotated_show(image):
            # 模拟器卡顿时可能不转横屏，演出仍以竖屏截图播放；按演出开始处理，等它放完。
            logger.info("HIF演出: 模拟器未转横屏，按竖屏演出等待播放结束")
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "竖屏演出"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "屏幕未旋转"})


@AgentServer.custom_recognition("ProduceHIF__ProduceShowEnd")
class ProduceHIF__ProduceShowEnd(CustomRecognition):
    """只读判断演出结束（横屏转回竖屏且非竖屏演出）；不执行点击副作用。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = argv.image
        height, width = image.shape[0], image.shape[1]
        if height > width:
            if unrotated_show(image):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "竖屏演出播放中"})
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "屏幕旋转"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "屏幕未旋转"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHideNotice")
class ProduceHIF__ProduceHideNotice(CustomRecognition):
    """识别纯日文弹窗「次回以降表示しない」左侧未勾选灰底方框，避开饮料上限页彩色与右边缘复选框。"""

    NOTICE_EXPECTED = "次回以降表示しない"
    MIN_OCR_SCORE = 0.8
    GREY_PTP_LIMIT = 24
    MAX_COLOR_PIXEL_RATIO = 0.1
    RIGHT_TEXT_OFFSET_X = 14
    MIN_RIGHT_SPACE = 125
    MAX_OCR_WIDTH = 375
    OCR_HALF_HEIGHT = 32
    MAX_HORIZONTAL_GAP = 35
    MAX_VERTICAL_DELTA = 15

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        shape = getattr(image, "shape", None)
        if not isinstance(shape, tuple) or len(shape) != 3 or shape[2] != 3:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})

        marks = context.run_recognition("ProduceHIF__ProduceRecognitionUncheckedMark", image)
        if not (marks and marks.hit):
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到未勾选框"})
        raw_marks = list(getattr(marks, "filtered_results", None) or ())
        mark_boxes = [res.box for res in raw_marks if getattr(res, "box", None)]
        if not mark_boxes and getattr(marks, "box", None):
            mark_boxes = [marks.box]
        if not mark_boxes:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未勾选框无坐标"})

        height, width = int(shape[0]), int(shape[1])
        for mark_box in mark_boxes:
            mx, my, mw, mh = int(mark_box[0]), int(mark_box[1]), int(mark_box[2]), int(mark_box[3])
            cx = mx + mw // 2
            cy = my + mh // 2
            # 先做灰底过滤，彩色复选框（如饮料上限页橙框）零 OCR 直接跳过。
            patch = image[max(0, cy - 10):min(height, cy + 10), max(0, cx - 10):min(width, cx + 10)]
            if patch.size == 0:
                continue
            if float((np.ptp(patch, axis=2) > self.GREY_PTP_LIMIT).mean()) > self.MAX_COLOR_PIXEL_RATIO:
                continue
            # 右侧剩余宽度不足以容纳「次回以降表示しない」（如饮料页右边缘 x≈608..650 灰框）直接零 OCR 跳过。
            left = cx + self.RIGHT_TEXT_OFFSET_X
            if width - left < self.MIN_RIGHT_SPACE:
                continue
            top = max(0, cy - self.OCR_HALF_HEIGHT)
            roi = [left, top, min(self.MAX_OCR_WIDTH, width - left), min(self.OCR_HALF_HEIGHT * 2, height - top)]
            ocr = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": roi,
                        "expected": self.NOTICE_EXPECTED,
                    }
                },
            )
            if not (ocr and ocr.hit):
                continue
            for res in getattr(ocr, "filtered_results", None) or ():
                box = getattr(res, "box", None)
                score = getattr(res, "score", 1.0)
                text = re.sub(r"\s+", "", getattr(res, "text", "") or "")
                if box is None or score < self.MIN_OCR_SCORE or self.NOTICE_EXPECTED not in text:
                    continue
                tx, ty, _tw, th = box
                cy_text = ty + th / 2.0
                if tx <= left + self.MAX_HORIZONTAL_GAP and abs(cy_text - cy) <= self.MAX_VERTICAL_DELTA:
                    return CustomRecognition.AnalyzeResult(
                        box=[max(0, cx - 5), max(0, cy - 5), 10, 10],
                        detail={"detail": "识别到次回以降表示しない未勾选框"},
                    )
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未匹配灰底未勾选框与提示文字"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFCardsFlagAuto")
class ProduceHIF__ProduceHIFCardsFlagAuto(CustomRecognition):
    """HIF 出牌入口：回合数、战斗HUD锚点及可操作标志同时存在时进入。"""

    TURN_TITLE_ROI = [0, 0, 150, 45]
    TURN_TITLE_EXPECTED = "残りターン"
    RANKING_ROI = [200, 0, 380, 175]
    RANKING_EXPECTED = r"(?:1st|2nd|3rd|4th)"
    TURN_COUNT_ROI = [34, 68, 56, 44]
    TURN_COUNT_WIDE_ROI = [14, 64, 88, 64]
    TURN_COUNT_ONLY_REC_EXPECTED = r"^[1-9]\d?$"

    @classmethod
    def _has_turn_count(cls, context: Context, image) -> bool:
        """优先 only_rec 读回合数，漏检时依次回退常规窄框与宽框 [14,64,88,64] 防贴边漏读。"""
        narrow_roi = getattr(ProduceHIF__ProduceCardsAuto, "TURN_COUNT_ROI", cls.TURN_COUNT_ROI)
        if not isinstance(narrow_roi, (list, tuple)):
            narrow_roi = cls.TURN_COUNT_ROI
        wide_roi = getattr(ProduceHIF__ProduceCardsAuto, "TURN_COUNT_WIDE_ROI", cls.TURN_COUNT_WIDE_ROI)
        if not isinstance(wide_roi, (list, tuple)):
            wide_roi = cls.TURN_COUNT_WIDE_ROI
        expected = getattr(ProduceHIF__ProduceCardsAuto, "TURN_COUNT_EXPECTED", cls.TURN_COUNT_ONLY_REC_EXPECTED)
        if not isinstance(expected, str):
            expected = cls.TURN_COUNT_ONLY_REC_EXPECTED
        attempts = (
            {"recognition": "OCR", "expected": cls.TURN_COUNT_ONLY_REC_EXPECTED, "roi": list(narrow_roi),
             "only_rec": True, "threshold": 0.9},
            {"recognition": "OCR", "expected": expected, "roi": list(narrow_roi),
             "only_rec": False, "threshold": 0.3},
            {"recognition": "OCR", "expected": expected, "roi": list(wide_roi),
             "only_rec": False, "threshold": 0.3},
        )
        for param in attempts:
            turn = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": param},
            )
            if turn and turn.hit and (turn.filtered_results or getattr(turn, "best_result", None)):
                return True
        return False

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        title = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            argv.image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "expected": self.TURN_TITLE_EXPECTED,
                    "roi": self.TURN_TITLE_ROI,
                }
            },
        )
        if not (title and title.hit and title.filtered_results):
            ranking = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": self.RANKING_EXPECTED,
                        "roi": self.RANKING_ROI,
                    }
                },
            )
            if not (ranking and ranking.hit and ranking.filtered_results):
                return CustomRecognition.AnalyzeResult(
                    box=None, detail={"detail": "未识别到HIF本战场景"}
                )

        if not self._has_turn_count(context, argv.image):
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到HIF本战场景"})

        skip = context.run_recognition("ProduceHIF__ProduceRecognitionSkipRound", argv.image)
        cards = None if skip and skip.hit else context.run_recognition("ProduceHIF__ProduceRecognitionCards", argv.image)
        if (skip and skip.hit) or (cards and cards.hit):
            return CustomRecognition.AnalyzeResult(
                box=[0, 0, 1, 1], detail={"detail": "识别到HIF本战场景"}
            )
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到HIF本战场景"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFCardCustomFlagAuto")
class ProduceHIF__ProduceHIFCardCustomFlagAuto(CustomRecognition):
    """自动识别 P点商店界面(スキルカードカスタマイズ绿钮)，触发技能卡定制。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        reco = context.run_recognition(
            "ProduceHIF__ProduceIdentityMatch",
            argv.image,
            pipeline_override={
                "ProduceHIF__ProduceIdentityMatch": {
                    "recognition": "TemplateMatch",
                    "template": "hif/produce/hif_customize_btn.png",
                    "roi": [270, 850, 340, 150],
                    "threshold": 0.8,
                }
            },
        )
        if reco and reco.hit:
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "识别到技能卡定制入口"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到技能卡定制入口"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFRestConfirmFlagAuto")
class ProduceHIF__ProduceHIFRestConfirmFlagAuto(CustomRecognition):
    """休み確認按钮识别：仅在刚点击休む后的 _confirm_until 窗口内触发，防通信错误弹窗误匹配。"""

    TPL = "hif/produce/hif_rest_confirm.png"
    ROI = [0, 1080, 720, 125]
    THRESHOLD = 0.8

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        # 门控: 仅在自己刚点过休む后的窗口内才允许确认(防通信错误弹窗等误触发)
        if time.time() > ProduceHIF__ProduceHIFRestAuto._confirm_until:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非休み確認窗口,不触发"})
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                argv.image,
                pipeline_override={"ProduceHIF__ProduceIdentityMatch": {"recognition": "TemplateMatch", "template": self.TPL, "roi": self.ROI, "threshold": self.THRESHOLD}},
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF休み確認: 模板匹配异常 {e!r}")
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})
        if reco and reco.hit:
            logger.debug("HIF休み確認: 窗口内命中确认按钮 → 确认休み")
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail={"detail": "休み確認弹窗"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "模板未命中"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFConsultShopFlagAuto")
class ProduceHIF__ProduceHIFConsultShopFlagAuto(CustomRecognition):
    """相谈商店识别：终了后的退场动画内不重复触发购饮。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        if ProduceHIF__ProduceHIFConsultAuto._shop_finish_guard_active():
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "相谈已终了，忽略退场动画"}
            )
        try:
            if ProduceHIF__ProduceHIFConsultAuto()._shop_visible(context, argv.image):
                return CustomRecognition.AnalyzeResult(
                    box=[0, 0, 1, 1], detail={"detail": "相谈标题及兑换说明均已确认"}
                )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF相谈商店flag: OCR异常 {e!r}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非相谈商店"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFRestFlagAuto")
class ProduceHIF__ProduceHIFRestFlagAuto(CustomRecognition):
    """仅识别第3/6天行动页，日期不明或其它日的「休む」不得触发。"""

    REST_ROI = [580, 755, 140, 150]
    REST_EXPECTED = "休む"

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        day = ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(context, argv.image)
        if day not in ProduceHIF__ProduceHIFRestAuto.REST_POS:
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "非已确认的第3/6天行动页", "day": day}
            )
        if ProduceHIF__ProduceHIFTrainFlagAuto._click_gate_active(
            day, argv.image, argv.task_detail.task_id
        ):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "训练点击后的动画期，忽略残留休む"}
            )
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.REST_ROI,
                        "expected": self.REST_EXPECTED,
                    }
                },
            )
            if reco and reco.hit:
                return CustomRecognition.AnalyzeResult(
                    box=[0, 0, 1, 1], detail={"detail": "识别到休む"}
                )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF休息flag: OCR异常 {e!r}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到休む"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFLessonFlagAuto")
class ProduceHIF__ProduceHIFLessonFlagAuto(CustomRecognition):
    """HIF授业识别：点击授业后的动画期不重复触发另一列授业。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        if ProduceHIF__ProduceHIFLessonAuto._recognition_gate_active(argv.image):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "授业点击后的动画期，忽略残留授業"}
            )
        day = ProduceHIF__ProduceHIFTrainFlagAuto._read_day_counter(context, argv.image)
        if day not in (6, 3):
            return CustomRecognition.AnalyzeResult(box=None, detail={'detail': '非已确认的授业日', 'day': day})
        try:
            if ProduceHIF__ProduceHIFLessonAuto._lesson_buttons_ready(context, argv.image):
                return CustomRecognition.AnalyzeResult(
                    box=ProduceHIF__ProduceHIFLessonAuto.RECOGNITION_GATE_ROI,
                    detail={'detail': '授业日期与三列授業按钮均已确认', 'day': day}
                )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF授业flag: OCR异常 {e!r}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到授業"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFOptionFlagAuto")
class ProduceHIF__ProduceHIFOptionFlagAuto(CustomRecognition):
    """HIF授业后三选项识别：选择后不重复点击残留选项。"""

    OPTION_ROI = [100, 290, 520, 140]
    OPTION_EXPECTED = "3200"
    CHOICE_ROI = [70, 660, 510, 275]
    CHOICE_ROWS = ((660, 735), (760, 835), (860, 935))

    @classmethod
    def _has_three_choice_rows(cls, context, image) -> bool:
        """确认三个固定选项行都有文字，不依赖按钮配色或边界对比度。"""
        result = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore", image,
            pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                "recognition": "OCR", "roi": cls.CHOICE_ROI, "expected": r"\S.{1,}",
            }},
        )
        rows = set()
        for item in result.all_results if result and result.hit else ():
            if len(re.sub(r"\s+", "", item.text or "")) < 2:
                continue
            x, y, width, height = item.box
            if not 70 <= x + width / 2 <= 580:
                continue
            for index, (top, bottom) in enumerate(cls.CHOICE_ROWS):
                if top <= y + height / 2 <= bottom:
                    rows.add(index)
        return len(rows) == 3

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        if ProduceHIF__ProduceHIFOptionAuto._recognition_gate_active(argv.image):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "授业选项点击后的动画期，忽略残留标题"}
            )
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.OPTION_ROI,
                        "expected": self.OPTION_EXPECTED,
                    }
                },
            )
            if reco and reco.hit:
                title = context.run_recognition(
                    "ProduceHIF__ProduceRecognitionScore", argv.image,
                    pipeline_override={"ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": [30, 35, 150, 115], "expected": "授業",
                    }},
                )
                if not (title and title.hit):
                    return CustomRecognition.AnalyzeResult(
                        box=None, detail={"detail": "属性上限可见，但未确认授业标识"}
                    )
                if not self._has_three_choice_rows(context, argv.image):
                    return CustomRecognition.AnalyzeResult(
                        box=None, detail={"detail": "属性上限可见，但未见授业三条选项"}
                    )
                return CustomRecognition.AnalyzeResult(
                    box=[0, 0, 1, 1], detail={"detail": "识别到授业后三选项"}
                )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF授业选项flag: OCR异常 {e!r}")
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到授业后三选项"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFTrainFlagAuto")
class ProduceHIF__ProduceHIFTrainFlagAuto(CustomRecognition):
    """HIF 训练 flag：底部「公開」OCR 命中，或训练日（计数 5/2）三列按钮就绪时强制触发。"""

    TRAIN_ROI = [0, 1000, 720, 150]     # 底部公開按钮OCR区(与 ProduceHIF__ProduceHIFTrainFlag 原OCR一致)
    TRAIN_EXPECT = "公開"
    DAY_COUNTER_ROI = [72, 80, 78, 50]  # 行动屏左上「N日」计数(同 ProduceHIF__ProduceHIFHomeActionBase)
    FORCE_TRAIN_DAYS = {5, 2}           # 计数=5(第2天)/计数=2(第5天) 都强制训练
    # 返回完整操作区，让 pipeline 的 pre_wait_freezes 等待换卡提示、按钮与 SP 图标稳定。
    STABLE_BOX = ProduceHIF__ProduceHIFTrainAuto.RECOGNITION_GATE_ROI

    @classmethod
    def _read_day_counter(cls, context: Context, image) -> Optional[int]:
        """读取行动页日期计数；动画或非行动页返回 None。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "expected": r"\d+日",
                        "roi": cls.DAY_COUNTER_ROI,
                    }
                },
            )
            if reco and reco.hit and reco.filtered_results:
                for result in reco.filtered_results:
                    match = re.search(r"(\d+)", result.text or "")
                    if match:
                        return int(match.group(1))
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF训练flag: 读计数异常 {e!r}")
        return None

    @staticmethod
    def _click_gate_active(day: Optional[int], image, task_id: Optional[int]) -> bool:
        """阻止动画期重复命中；若点击前画面仍存在，则解锁以便重试。"""
        blocked_task_id = ProduceHIF__ProduceHIFTrainAuto._recognition_blocked_task_id
        if (
            task_id is not None
            and blocked_task_id is not None
            and task_id != blocked_task_id
        ):
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        now = time.time()
        if day is not None and day not in ProduceHIF__ProduceHIFTrainAuto.TRAIN_DAYS:
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if now >= ProduceHIF__ProduceHIFTrainAuto._recognition_block_expires:
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if now < ProduceHIF__ProduceHIFTrainAuto._recognition_block_until:
            return True
        blocked_day = ProduceHIF__ProduceHIFTrainAuto._recognition_blocked_day
        if day is not None and blocked_day is not None and day != blocked_day:
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if ProduceHIF__ProduceHIFTrainAuto._same_screen_as_before_click(image):
            logger.warning("HIF训练flag: 点击后仍停留在训练选择画面，判定点击未生效，解除门控重试")
            ProduceHIF__ProduceHIFTrainAuto._clear_recognition_gate()
            return False
        if day is None or blocked_day is None or day == blocked_day:
            return True
        return False

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        day = self._read_day_counter(context, argv.image)
        if self._click_gate_active(day, argv.image, argv.task_detail.task_id):
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "训练点击后的动画/同日门控"})
        if day not in self.FORCE_TRAIN_DAYS:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非训练日或日期未确认"})

        # ① 正常路径: 底部「公開」OCR 命中即触发训练
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                argv.image,
                pipeline_override={"ProduceHIF__ProduceRecognitionScore": {"recognition": "OCR", "roi": self.TRAIN_ROI, "expected": self.TRAIN_EXPECT}},
            )
            if reco and reco.hit and reco.filtered_results:
                return CustomRecognition.AnalyzeResult(box=self.STABLE_BOX, detail={"detail": "识别到公開按钮"})
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF训练flag: OCR公開异常 {e!r}")
        # ② 兜底: 「公開」漏检时, 训练日(计数=5/2, 第2/5天)强制触发训练
        if day in self.FORCE_TRAIN_DAYS and ProduceHIF__ProduceHIFTrainAuto._training_buttons_ready(context, argv.image):
            logger.debug(f"HIF训练flag: 计数={day}（训练日）强制训练")
            return CustomRecognition.AnalyzeResult(box=self.STABLE_BOX, detail={"detail": "训练日强制训练"})
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非训练屏"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFPhotoMemoryFlagAuto")
class ProduceHIF__ProduceHIFPhotoMemoryFlagAuto(CustomRecognition):
    """回忆照片选择：仅在竖屏且「次へ」连续命中稳定帧时触发，避开横屏演出与切屏期。"""

    STABLE_N = 2                   # 连续命中N帧才点次へ(抗转场特效瞬帧)
    _stable = 0

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        h, w = argv.image.shape[:2]
        if h < w:
            # 横屏(演出中/旋转期) → 不触发
            self._stable = 0
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "横屏(演出中),不处理回忆选择"})
        reco = context.run_recognition(
            "ProduceHIF__ProduceIdentityMatch",
            argv.image,
            pipeline_override={
                "ProduceHIF__ProduceIdentityMatch": {
                    "recognition": "TemplateMatch",
                    "template": "hif/produce/hif_next_button.png",
                    "roi": [230, 1105, 260, 100],
                    "threshold": 0.78,
                }
            },
        )
        if reco and reco.hit and reco.filtered_results:
            self._stable += 1
            # 达到稳定帧后不清零：页面停留期间每帧都算命中，入口恢复的连续确认才能成立；未命中时才清零。
            if self._stable >= self.STABLE_N:
                # 返回次へ实际命中框,action 点其中心(自适应位置,抗坐标漂移)
                b = reco.filtered_results[0].box
                return CustomRecognition.AnalyzeResult(box=list(b), detail={"detail": "竖屏+次へ,识别到回忆选择"})
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "次へ命中但未达稳定帧"})
        self._stable = 0
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "竖屏但未见次へ"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFFinalRatingFlagAuto")
class ProduceHIF__ProduceHIFFinalRatingFlagAuto(CustomRecognition):
    """最终评价页：标题模板连续命中稳定帧后返回屏幕中部点击区。"""

    # 最终评价标题模板(竖屏, 顶部"最終プロデュース評価" 实测 y165-240)
    TPL = "hif/produce/hif_final_rating.png"
    ROI = [0, 150, 720, 120]     # 标题搜索区(720x1280基线)
    THRESHOLD = 0.85
    TAP_BOX = [120, 560, 480, 200]   # 点TAP: 屏幕中部(该界面"TAPで次へ"任意点击推进)
    STABLE_N = 2                   # 连续命中N帧才点(抗转场特效瞬帧)
    _stable = 0                    # 连续命中计数(类属性,跨帧)

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        reco = context.run_recognition(
            "ProduceHIF__ProduceIdentityMatch",
            argv.image,
            pipeline_override={
                "ProduceHIF__ProduceIdentityMatch": {
                    "recognition": "TemplateMatch",
                    "template": self.TPL,
                    "roi": self.ROI,
                    "threshold": self.THRESHOLD,
                }
            },
        )
        if reco and reco.hit:
            self._stable += 1
            if self._stable == self.STABLE_N:
                logger.info(f"HIF最终评价: 连续{self.STABLE_N}帧命中，确认最终评价页")
            # 达到稳定帧后不清零：页面停留期间每帧都算命中，入口恢复的连续确认才能成立；未命中时才清零。
            if self._stable >= self.STABLE_N:
                return CustomRecognition.AnalyzeResult(box=list(self.TAP_BOX), detail={"detail": "识别到最终评价界面,点TAP"})
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "最终评价命中但未达稳定帧"})
        self._stable = 0
        return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "非最终评价界面"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFCardGetFlagAuto")
class ProduceHIF__ProduceHIFCardGetFlagAuto(CustomRecognition):
    """通用技能卡领取页识别：匹配「受け取る.+を選」且排除「差し入れ」、饮料与道具领取页。"""

    PROMPT_ROI = [60, 480, 600, 260]
    PROMPT_EXPECTED = "受け取る.+を選"
    SUPPLY_HEADER_ROI = [0, 0, 220, 100]
    SUPPLY_HEADER_EXPECTED = "差し入れ"
    EXCLUDED_PROMPT_EXPECTED = "ドリン[クグ]|アイテム"

    @staticmethod
    def _ocr_hit(context: Context, image, roi: list, expected: str):
        reco = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": expected,
                }
            },
        )
        if not (reco and getattr(reco, "hit", False)):
            return None
        results = getattr(reco, "filtered_results", None) or ()
        if results:
            return results[0]
        return getattr(reco, "best_result", None) or reco

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        try:
            prompt = self._ocr_hit(context, image, self.PROMPT_ROI, self.PROMPT_EXPECTED)
            if not prompt:
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到通用领卡提示"})
            text = re.sub(r"\s+", "", getattr(prompt, "text", "") or "")
            if re.search(self.EXCLUDED_PROMPT_EXPECTED, text) or self._ocr_hit(
                context, image, self.PROMPT_ROI, self.EXCLUDED_PROMPT_EXPECTED
            ):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "饮料或道具领取页，交由对应节点处理"})
            if self._ocr_hit(context, image, self.SUPPLY_HEADER_ROI, self.SUPPLY_HEADER_EXPECTED):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "差し入れ领取页，交由支给节点处理"})
            box = getattr(prompt, "box", None) or self.PROMPT_ROI
            return CustomRecognition.AnalyzeResult(box=list(box), detail={"detail": "识别到通用技能卡领取页"})
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF通用领卡flag: OCR异常 {e!r}")
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFGenericOptionsFlagAuto")
class ProduceHIF__ProduceHIFGenericOptionsFlagAuto(CustomRecognition):
    """非授业通用事件选项页识别：遵守授业选项 8s 门控并仅按左上「授業」排除授业页（保留含 3200 栏的「おでかけ」等）。"""

    OPTIONS_ROI = [0, 640, 720, 320]
    OPTIONS_TEMPLATES = (
        "produce/choose_null.png",
        "produce/choose_Vo.png",
        "produce/choose_Da.png",
        "produce/choose_Vi.png",
    )
    OPTIONS_THRESHOLD = 0.9
    LESSON_TITLE_ROI = [30, 35, 150, 115]
    LESSON_TITLE_EXPECTED = "授業"

    @staticmethod
    def _ocr_hit(context: Context, image, roi: list, expected: str) -> bool:
        reco = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": expected,
                }
            },
        )
        return bool(reco and getattr(reco, "hit", False))

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        option_cls = globals().get("ProduceHIF__ProduceHIFOptionAuto")
        if option_cls is not None and option_cls._recognition_gate_active(image):
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "授业选项点击后的门控期，不触发通用选项"}
            )
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceIdentityMatch",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceIdentityMatch": {
                        "recognition": "TemplateMatch",
                        "roi": list(self.OPTIONS_ROI),
                        "template": list(self.OPTIONS_TEMPLATES),
                        "green_mask": True,
                        "threshold": self.OPTIONS_THRESHOLD,
                    }
                },
            )
            if not (reco and getattr(reco, "hit", False)):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到通用选项条模板"})
            if self._ocr_hit(context, image, self.LESSON_TITLE_ROI, self.LESSON_TITLE_EXPECTED):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "授业标识可见，交由授业选项处理"})
            results = getattr(reco, "filtered_results", None) or ()
            if results and getattr(results[0], "box", None):
                box = results[0].box
            else:
                best = getattr(reco, "best_result", None)
                box = getattr(best, "box", None) or getattr(reco, "box", None) or self.OPTIONS_ROI
            return CustomRecognition.AnalyzeResult(box=list(box), detail={"detail": "识别到非授业通用事件选项页"})
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF通用选项flag: 识别异常 {e!r}")
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})


@AgentServer.custom_recognition("ProduceHIF__ProduceHIFMidOverlayTapAuto")
class ProduceHIF__ProduceHIFMidOverlayTapAuto(CustomRecognition):
    """中间纯TAP结果/提示浮层识别：命中实机过场文案且排除「戻す」及最终评价稳定期，返回安全中性区点击框。"""

    OVERLAY_CHECKS = (
        ("スター性獲得", [80, 320, 560, 170], "スター性獲得"),
        ("卡片结果浮层", [65, 920, 585, 140], "を(?:強化|削除|獲得)(?:しました|されました)"),
        ("点击继续提示", [200, 1140, 320, 85], "タップして次へ"),
        ("山札22枚说明", [60, 900, 600, 170], "山札にあるスキルカードが22枚になるよう"),
    )
    REVERT_ROI = [40, 1040, 340, 180]
    REVERT_EXPECTED = "戻す"
    SAFE_TAP_BOX = [360, 640, 1, 1]

    @staticmethod
    def _ocr_hit(context: Context, image, roi: list, expected: str) -> bool:
        reco = context.run_recognition(
            "ProduceHIF__ProduceRecognitionScore",
            image,
            pipeline_override={
                "ProduceHIF__ProduceRecognitionScore": {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": expected,
                }
            },
        )
        return bool(reco and getattr(reco, "hit", False))

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> Union[CustomRecognition.AnalyzeResult, Optional[RectType]]:
        image = getattr(argv, "image", None)
        if image is None:
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "截图不可用"})
        final_rating_cls = globals().get("ProduceHIF__ProduceHIFFinalRatingFlagAuto")
        if final_rating_cls is not None and getattr(final_rating_cls, "_stable", 0) > 0:
            return CustomRecognition.AnalyzeResult(
                box=None, detail={"detail": "最终评价页稳定确认中，礼让不点纯TAP过场"}
            )
        try:
            matched_label = None
            for label, roi, expected in self.OVERLAY_CHECKS:
                if self._ocr_hit(context, image, roi, expected):
                    matched_label = label
                    break
            if matched_label is None:
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "未识别到中间纯TAP浮层"})
            if self._ocr_hit(context, image, self.REVERT_ROI, self.REVERT_EXPECTED):
                return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "含戻す按钮，不走纯TAP过场"})
            return CustomRecognition.AnalyzeResult(
                box=list(self.SAFE_TAP_BOX),
                detail={"detail": f"识别到中间纯TAP浮层({matched_label})"},
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF中间浮层flag: OCR异常 {e!r}")
            return CustomRecognition.AnalyzeResult(box=None, detail={"detail": "识别异常"})
