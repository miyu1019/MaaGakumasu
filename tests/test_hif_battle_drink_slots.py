from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from test_hif_behavior import PRODUCE, COMMON, hif_patch


# 2026-11-04 14:30 实测饮料栏圆环模板 all_results：(框左边缘, 分数)。
# 第一槽ジンジャーエール浅色圆环在 0.76~0.89 间跳动，后四帧单帧漏检。
BEFORE_USE = [
    ((27, .851), (31, .608), (111, .932), (118, .769), (120, .625), (197, .943), (204, .774), (208, .630)),
    ((27, .844), (34, .630), (112, .925), (117, .700), (125, .553), (197, .924), (203, .731), (206, .599), (288, .699), (288, .560)),
    ((32, .779), (35, .608), (112, .912), (117, .755), (118, .606), (197, .908), (203, .756), (205, .608), (289, .731), (290, .563)),
    ((31, .639), (32, .781), (112, .914), (117, .754), (120, .618), (197, .934), (203, .739), (206, .606), (290, .651)),
    ((27, .787), (31, .590), (112, .916), (117, .602), (197, .920), (203, .746), (205, .599), (288, .537), (289, .719)),
    ((27, .761), (31, .562), (112, .911), (117, .753), (118, .610), (197, .920), (203, .752), (205, .618), (287, .619), (287, .556)),
]
AFTER_USE = [
    ((26, .523), (27, .848), (112, .939), (290, .523)),
    ((27, .799), (35, .622), (112, .935), (206, .552), (290, .599)),
    ((27, .844), (31, .532), (111, .939), (117, .544), (202, .614), (287, .590)),
    ((26, .509), (27, .840), (111, .945), (118, .575), (202, .612), (287, .596)),
]
CUP_DX = 19


def frame(rings, cups=()):
    return {'rings': [NS(box=[x, 1165, 70, 70], score=s) for x, s in rings],
            'cups': [NS(box=[x + CUP_DX, 1178, 33, 43], score=.75) for x in cups]}


class BattleDrinkSlotTest(unittest.TestCase):
    def setup(self, frames):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        state = {'index': -1}
        def screen():
            state['index'] += 1
            return frames[min(state['index'], len(frames) - 1)]
        def recognize(node, image):
            if node == 'ProduceHIF__ProduceCheckDrinkButton':
                hits = [r for r in image['rings'] if r.score >= .8]
                return NS(hit=bool(hits), all_results=image['rings'], filtered_results=hits)
            if node == 'ProduceHIF__ProduceDrinkEmptySlot':
                return NS(hit=bool(image['cups']), all_results=image['cups'], filtered_results=image['cups'])
            raise AssertionError(node)
        controller = NS(post_screencap=lambda: NS(wait=lambda: NS(get=screen)))
        context = NS(tasker=NS(controller=controller, stopping=False), run_recognition=recognize)
        return action, context, state

    def test_recorded_flicker_before_use_counts_three_bottles(self):
        action, context, _ = self.setup([frame(r, cups=(282,)) for r in BEFORE_USE])
        with patch.object(COMMON.time, 'sleep'):
            boxes = action._battle_drink_boxes(context)
        self.assertEqual([box[0] for box in boxes], [27, 111, 197])

    def test_only_missed_frames_keep_first_slot_uncertain_instead_of_counting_two(self):
        action, context, state = self.setup([frame(r, cups=(282,)) for r in BEFORE_USE[2:]])
        with patch.object(COMMON.time, 'sleep'):
            self.assertIsNone(action._battle_drink_boxes(context))
        self.assertEqual(state['index'] + 1, action.DRINK_SLOT_MAX_FRAMES)

    def test_recorded_frames_after_use_count_two_bottles(self):
        action, context, _ = self.setup([frame(r, cups=(197, 282)) for r in AFTER_USE])
        with patch.object(COMMON.time, 'sleep'):
            boxes = action._battle_drink_boxes(context)
        self.assertEqual([box[0] for box in boxes], [27, 111])

    def test_single_frame_rejects_gap_and_conflicting_evidence(self):
        action, context, _ = self.setup([])
        gap = frame(((27, .9), (197, .9)), cups=(111, 282))
        self.assertIsNone(action._battle_drink_boxes(context, gap))
        missed = frame(AFTER_USE[1], cups=(197, 282))
        self.assertIsNone(action._battle_drink_boxes(context, missed))
        self.assertEqual(action._merge_slot_evidence({'drink', 'cup'}), 'unknown')
        self.assertEqual(action._merge_slot_evidence({'low'}), 'empty')
        self.assertEqual(action._merge_slot_evidence({'low', 'weak'}), 'unknown')

    def test_same_name_use_is_confirmed_by_count_and_left_contiguous_bar(self):
        before = [frame(r, cups=(282,)) for r in BEFORE_USE]
        after = [frame(r, cups=(197, 282)) for r in AFTER_USE]
        action, context, state = self.setup(before)
        bar = {'frames': before}
        state_frames = lambda: bar['frames'][min(state['index'], len(bar['frames']) - 1)]
        def screen():
            state['index'] += 1
            return state_frames()
        context.tasker.controller = NS(post_screencap=lambda: NS(wait=lambda: NS(get=screen)))
        names = ['烏龍茶', '初星スーパーソーダ', '初星スーパーソーダ']
        opened, used = [], []
        def open_detail(_context, pos, _label):
            opened.append(pos)
            return True
        action._open_drink_detail = open_detail
        action._read_battle_drink_identity = lambda _c: (names[len(opened) - 1],) * 2
        action._close_drink_detail = lambda _c: True
        def use(_c):
            used.append(names[len(opened) - 1])
            bar['frames'], state['index'] = after, -1
            return True
        action._use_drink = use
        action._wait_for_battle_drink_return = lambda _c: True
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        logs = []
        with patch.object(COMMON.time, 'sleep'), hif_patch('logger', NS(info=logs.append, warning=lambda *_: None)):
            self.assertTrue(action._consume_battle_drinks(context, ['初星スーパーソーダ'], 'test', max_uses=1))
        self.assertEqual(opened, [(62, 1200), (146, 1200)])
        self.assertEqual(used, ['初星スーパーソーダ'])
        self.assertTrue(any('3→2' in message for message in logs))

    def test_uncertain_bar_skips_drinks_without_opening_any_bottle(self):
        action, context, _ = self.setup([frame(r, cups=(282,)) for r in BEFORE_USE[2:]])
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._open_drink_detail = lambda *_a: self.fail('瓶数不明时不可点开饮料')
        with patch.object(COMMON.time, 'sleep'):
            self.assertFalse(action._consume_battle_drinks(context, ['初星スーパーソーダ'], 'test'))

    def test_wait_for_drink_list_stable_dedups_duplicate_templates_per_physical_slot(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        dup_hits = [
            NS(box=[27, 1165, 70, 70], score=0.92),
            NS(box=[30, 1165, 70, 70], score=0.84),
            NS(box=[111, 1165, 70, 70], score=0.91),
            NS(box=[115, 1165, 70, 70], score=0.83),
        ]
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
            run_recognition=lambda *_a, **_k: NS(hit=True, filtered_results=dup_hits),
        )
        with patch.object(COMMON.time, 'sleep'):
            self.assertTrue(action._wait_for_drink_list_stable(context, expected_count=2))

    def test_use_drink_never_counts_self_closed_dialog_without_click_and_respects_stopping(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
        )
        # attempt==1 未见「使う」且详情已自闭：绝不能当作已喝
        action._find_drink_detail_actions = lambda *_a: {}
        action._wait_for_drink_detail = lambda *_a, **_k: True
        action._click_drink_detail_action = lambda *_a, **_k: self.fail('未见按钮不应点击')
        self.assertFalse(action._use_drink(context))
        self.assertIs(action._last_use_drink_clicked, False)

        # attempt==1 按钮点击前消失导致 _click_drink_detail_action 返回 False 且详情自闭：同样返回 False
        action._find_drink_detail_actions = lambda *_a: {'use': [1, 1, 1, 1], 'cancel': [2, 2, 1, 1]}
        action._read_battle_drink_identity = lambda *_a: ('初星水', '初星水')
        action._click_drink_detail_action = lambda *_a, **_k: False
        self.assertFalse(action._use_drink(context))
        self.assertIs(action._last_use_drink_clicked, False)

        # attempt==1 首帧 OCR 漏读「使う」但弹窗仍未关闭 -> attempt==2 首次真实点击用 compatibility=False 并成功
        actions_seq = iter([{}, {'use': [1, 1, 1, 1], 'cancel': [2, 2, 1, 1]}])
        waits_seq = iter([False, True])
        clicks = []
        action._find_drink_detail_actions = lambda *_a: next(actions_seq)
        action._wait_for_drink_detail = lambda *_a, **_k: next(waits_seq)
        action._click_drink_detail_action = lambda _c, act, **kw: clicks.append((act, kw['compatibility'])) or True
        self.assertTrue(action._use_drink(context))
        self.assertEqual(clicks, [('use', False)])

        # stopping=True 立即返回 False
        context.tasker.stopping = True
        self.assertFalse(action._use_drink(context))

    def test_close_drink_detail_retries_when_identity_unreadable_and_aborts_fatal_on_change(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
        )
        action._find_drink_detail_actions = lambda *_a: {'cancel': [1, 1, 1, 1]}
        action._read_battle_drink_identity = lambda *_a: (None, '')
        clicks = []
        action._click_drink_detail_action = lambda _c, act, **kw: clicks.append((act, kw['compatibility'])) or True
        waits = iter([False, True])
        action._wait_for_drink_detail = lambda *_a, **_k: next(waits)
        self.assertTrue(action._close_drink_detail(context))
        self.assertEqual(clicks, [('cancel', False), ('cancel', True)])

        # 身份明确切换为另一瓶饮料时，抛 A 级 HifBattleFatalError
        identities = iter([('初星湯', '初星湯'), ('初星水', '初星水')])
        action._read_battle_drink_identity = lambda *_a: next(identities)
        action._wait_for_drink_detail = lambda *_a, **_k: False
        with patch.object(COMMON, 'save_debug_png', return_value=False):
            with self.assertRaises(COMMON.HifBattleFatalError):
                action._close_drink_detail(context)

    def test_used_safely_recovers_choose_move_cards_and_multiframe_flicker(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._drink_disabled_names = set()
        action._drink_imported_names = ['初星黒酢']
        action._battle_drink_limit_reached = lambda _: False
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._open_drink_detail = lambda *_: True
        action._read_battle_drink_identity = lambda _: ('初星黒酢', '初星黒酢')
        action._use_drink = lambda _: True
        action._wait_for_battle_drink_return = lambda _: False
        action._is_drink_detail_open = lambda *_: False

        handled_move = []
        action._handle_move_cards = lambda _c, _img: handled_move.append(True) or True
        # 初扫返回 2 瓶；用后单帧 image!=None 模拟浅色圆环闪断返回 None，多帧 image=None 返回 1 瓶
        before_done = [False]

        def fake_boxes(_ctx, image=None):
            if not before_done[0]:
                before_done[0] = True
                return [[27, 1165, 70, 70], [111, 1165, 70, 70]]
            if image is not None:
                return None
            return [[27, 1165, 70, 70]]

        action._battle_drink_boxes = fake_boxes
        frames = iter(['move', 'battle', 'battle', 'battle'])
        context = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda node, image: NS(
                hit=(image == 'move' if 'ChooseMoveCards' in node else image == 'battle')
            ),
        )
        with hif_patch('_hif_nonbattle_screencap', side_effect=lambda _c, **_k: next(frames)), \
             patch.object(COMMON.time, 'sleep'):
            self.assertTrue(action._consume_battle_drinks(context, ['初星黒酢'], 'test', max_uses=1))
        self.assertEqual(handled_move, [True])
        self.assertEqual(action._drink_used_counts, {'初星黒酢': 1})
        self.assertIsNone(PRODUCE._hif_recovery.pending)

    def test_drink_wait_loops_route_screencap_and_exclude_network_pause_from_clock(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        PRODUCE._hif_recovery.reset(None)
        self.addCleanup(PRODUCE._hif_recovery.reset, None)
        clock = [10.0]
        calls = []

        def fake_screencap(ctx, **kw):
            calls.append(kw.get('max_retry_seconds'))
            if len(calls) == 1:
                # 模拟断网重试耗时 6 秒（超过 4 秒超时，但 paused 同步加 6 秒，有效耗时为 0）
                clock[0] += 6.0
                PRODUCE._hif_recovery.paused += 6.0
                return 'retry_done'
            return 'playable'

        context = NS(
            tasker=NS(stopping=False),
            run_recognition=lambda node, image: NS(hit=(node.endswith('SkipRound') and image == 'playable')),
        )
        action._is_drink_detail_open = lambda *_: False
        with patch.object(COMMON.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, 'sleep', return_value=None), \
             hif_patch('_hif_nonbattle_screencap', side_effect=fake_screencap):
            self.assertTrue(action._wait_for_battle_drink_return(context))
        self.assertTrue(all(v == 300.0 for v in calls))
        self.assertGreaterEqual(len(calls), 3)

    def test_use_drink_self_closed_before_click_rescans_instead_of_fatal_abort(self):
        PRODUCE._hif_recovery.reset(None)
        self.addCleanup(PRODUCE._hif_recovery.reset, None)
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._drink_disabled_names = set()
        action._drink_imported_names = ['初星水']
        action._battle_drink_limit_reached = lambda _: False
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._wait_for_battle_drink_return = lambda _c: True
        action._open_drink_detail = lambda *_a: True
        action._read_battle_drink_identity = lambda _c: ('初星水', '初星水')

        inventory = ['初星水']
        action._battle_drink_boxes = lambda _c: [[27, 1165, 70, 70]] * len(inventory)
        # 第一次进 _use_drink 未见「使う」且弹窗自闭；重扫后第二次正常点击并喝下
        actions_seq = iter([{}, {'use': [1, 1, 1, 1], 'cancel': [2, 2, 1, 1]}])
        action._find_drink_detail_actions = lambda *_a: next(actions_seq)
        action._wait_for_drink_detail = lambda *_a, **_k: True
        clicked = []

        def click_action(_c, act, **_k):
            clicked.append(act)
            inventory.clear()
            return True

        action._click_drink_detail_action = click_action
        context = NS(
            tasker=NS(
                stopping=False,
                controller=NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: object()))),
            ),
        )
        with patch.object(COMMON.time, 'sleep', return_value=None):
            self.assertTrue(action._consume_battle_drinks(context, ['初星水'], 'test', max_uses=1))
        self.assertEqual(clicked, ['use'])
        self.assertEqual(action._drink_used_counts, {'初星水': 1})
        self.assertIsNone(PRODUCE._hif_recovery.pending)


if __name__ == '__main__':
    unittest.main()
