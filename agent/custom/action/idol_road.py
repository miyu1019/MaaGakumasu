"""偶像之路（IdolRoad）自动出牌动作：抽离自原版通用出牌逻辑，独立于非 HIF 培育。"""
import time
from collections import Counter

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils import logger


@AgentServer.custom_action("ProduceCardsAuto")
class ProduceCardsAuto(CustomAction):
    """偶像之路自动出牌：优先推荐牌，超时打出最高置信可用牌，无体力退出。"""

    CLICK_DELAY = 0.3
    TIME_OUT = 15.0

    CARD_Y_MIN = 840
    CARD_Y_MAX = 1000

    def __init__(self):
        super().__init__()
        self.start_time = time.time()

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> bool:
        self._wait_until_playable(context)
        image = context.tasker.controller.post_screencap().wait().get()
        reco_detail = context.run_recognition("ProduceCheckDrinkButton", image)
        hit_count = len(reco_detail.filtered_results) if reco_detail and reco_detail.filtered_results else 0
        logger.info(f"识别到{hit_count}瓶饮料")
        for _ in range(hit_count):
            if context.tasker.stopping:
                logger.info("任务中断")
                return True
            context.run_task("ProduceUseDrink")
            self._wait_until_playable(context, 2)

        self.start_time = time.time()
        while True:
            if context.tasker.stopping:
                logger.info("任务中断")
                return True

            image = context.tasker.controller.post_screencap().wait().get()

            if not self._is_playing_card(context, image):
                logger.info("未检测到体力")
                logger.success("事件: 退出出牌")
                break

            reco_detail = context.run_recognition("ProduceRecognitionCards", image)
            if reco_detail and reco_detail.hit:
                results = reco_detail.all_results
                suggestions, useless, cards, suggestions_box, best_box = self._get_card_info(results)

                if suggestions > 0:
                    if suggestions_box[1] < self.CARD_Y_MIN or suggestions_box[1] > self.CARD_Y_MAX:
                        continue
                    self._play_a_card(context, suggestions_box)
                elif cards == 1:
                    if best_box[1] < self.CARD_Y_MIN or best_box[1] > self.CARD_Y_MAX:
                        continue
                    time.sleep(1)
                    self._play_a_card(context, best_box)
                elif useless > 0 and suggestions == 0 and cards == 0:
                    logger.warning("!!!!!!!!无可用牌!!!!!!!!!!!")
                    context.run_task("ProduceRecognitionSkipRound")
                    self._wait_until_playable(context)
                    self.start_time = time.time()

                end_time = time.time()
                if end_time - self.start_time > self.TIME_OUT:
                    if best_box[1] < self.CARD_Y_MIN or best_box[1] > self.CARD_Y_MAX:
                        continue
                    logger.warning("检测超时")
                    self._play_a_card(context, best_box)
            else:
                reco_detail = context.run_recognition("ProduceRecognitionNoCards", image)
                if reco_detail and reco_detail.hit:
                    logger.info("无手牌")
                    context.run_task("ProduceRecognitionSkipRound")
                    self._wait_until_playable(context)
                    self.start_time = time.time()

            time.sleep(self.CLICK_DELAY)

        return True

    @staticmethod
    def _get_card_info(results: list):
        label_counts = Counter()
        suggestions_box = [0, 0, 1, 1]
        best_box = [0, 0, 1, 1]
        best_score = 0
        for result in results:
            label_counts[result.label] += 1
            if result.label == "suggestions":
                suggestions_box = result.box
            if result.label == "cards" and result.score > best_score:
                best_score = result.score
                best_box = result.box
        return (
            label_counts["suggestions"],
            label_counts["useless"],
            label_counts["cards"],
            suggestions_box,
            best_box,
        )

    def _play_a_card(self, context: Context, box: list) -> bool:
        cx = box[0] + box[2] // 2
        cy = box[1] + box[3] // 2
        context.tasker.controller.post_click(cx, cy).wait()
        time.sleep(self.CLICK_DELAY)
        context.tasker.controller.post_click(cx, cy).wait()
        logger.info("出牌 耗时:{:.2f}秒".format(time.time() - self.start_time))

        time.sleep(1)
        self._wait_until_playable(context)
        self.start_time = time.time()
        return True

    @staticmethod
    def _handle_move_cards(context: Context, image=None) -> bool:
        if image is None:
            image = context.tasker.controller.post_screencap().wait().get()

        reco_detail = context.run_recognition("ProduceRecognitionChooseMoveCards", image)
        if reco_detail and reco_detail.hit:
            y = 450
            while y < 1100:
                for x in (140, 285):
                    context.tasker.controller.post_click(x, y).wait()
                    time.sleep(0.2)
                    context.tasker.controller.post_click(x, y).wait()
                    time.sleep(0.2)
                image = context.tasker.controller.post_screencap().wait().get()
                reco_detail = context.run_recognition("ProduceRecognitionChooseMoveCards", image)
                if not (reco_detail and reco_detail.hit):
                    context.run_task("ProduceMoveCards")
                    return True
                y += 100
                if context.tasker.stopping:
                    return False
        return False

    @staticmethod
    def _is_playing_card(context: Context, image=None) -> bool:
        if image is None:
            image = context.tasker.controller.post_screencap().wait().get()
        reco_detail = context.run_recognition("ProduceRecognitionHealthFlag", image)
        return bool(reco_detail and reco_detail.hit)

    def _wait_until_playable(self, context: Context, confirmation_count: int = 1) -> bool:
        count_playable = 0
        count_exit = 0
        while True:
            if context.tasker.stopping:
                return False

            image = context.tasker.controller.post_screencap().wait().get()

            reco_detail = context.run_recognition("ProduceRecognitionSkipRound", image)
            if reco_detail and reco_detail.hit:
                count_playable += 1
                if count_playable >= confirmation_count:
                    return True

            reco_detail = context.run_recognition("ProduceRecognitionHealthFlag", image)
            if not (reco_detail and reco_detail.hit):
                count_exit += 1
                if count_exit >= 2:
                    return False

            reco_detail = context.run_recognition("ProduceButton", image)
            if reco_detail and reco_detail.hit:
                context.run_task("ProduceButton")

            if self._handle_move_cards(context, image):
                count_playable = 0
                count_exit = 0

            if context.tasker.stopping:
                return False

            time.sleep(1)
