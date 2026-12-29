"""Profession isolation, inclusive turn intervals, and extra-turn counter rollover."""
import json
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from test_hif_behavior import COMMON, PRODUCE, ROOT, default_v1_cards_config, hif_patch


class TurnRangeTest(unittest.TestCase):
    def test_each_profession_loads_its_own_rule_and_selects_by_inclusive_interval(self):
        config = default_v1_cards_config()
        professions = ('好调', '集中', '好印象', '元気', '全力', '強気')
        config['conditional_priority_profiles'] = {p: {'脚光+': {
            'priority': i, 'remaining_turns_gte': 3, 'remaining_turns_lte': 6, 'mode': 'any'
        }} for i, p in enumerate(professions)}
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'cards.json'
            path.write_text(json.dumps(config), encoding='utf-8')
            for i, profession in enumerate(professions):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                with hif_patch('CARDS_PRIORITY_CONFIG_PATH', str(path)):
                    action._load_config(profession)
                action.priority_index = {'脚光+': 20, '存在感+': 10}
                hand = [{'key': key, 'box': [0, 0, 20, 40], 'conf': 1} for key in action.priority_index]
                for turns in (2, 3, 6, 7, None):
                    action._last_turn_count = turns
                    expected = '脚光+' if turns in (3, 6) else '存在感+'
                    self.assertEqual(action._decide_legacy(None, hand)['key'], expected, (profession, turns))
                self.assertEqual(action.conditional_priority_rules['脚光+']['priority'], i)

    def test_bad_range_and_unknown_turns_do_not_override_base(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.priority_index = {'a': 9}
        for rule, turns in (({'remaining_turns_gte': 6, 'remaining_turns_lte': 3}, 4),
                            ({'remaining_turns_gte': True}, 4), ({'remaining_turns_gte': 3}, None)):
            action.conditional_priority_rules = {'a': {'priority': 0, **rule}}
            self.assertEqual(action._full_power_priority({'key': 'a'}, turns)[1], 9)
        action.conditional_priority_rules = {'a': {'priority': 0, 'remaining_turns_gte': 3}}
        self.assertEqual(action._full_power_priority({'key': 'a'}, 3)[1], 0)

    def test_extra_badge_is_independent_and_requires_plus_and_white_blue_pixels(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        image = np.zeros((1280, 720, 3), dtype=np.uint8)
        x, y, w, h = action.EXTRA_TURN_ROI
        image[y:y+h, x:x+w] = 255
        image[y+5:y+10, x+5:x+12] = (255, 190, 0)
        for text, expected in (('+1', 1), ('＋ 3', 3), ('8', None), ('+0', None), ('+101', None)):
            calls = []
            context = SimpleNamespace(run_recognition=lambda *args, **kw: calls.append((args, kw)) or SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=text, box=[x, y, w, h])]))
            with hif_patch('np', np):
                self.assertEqual(action._read_extra_turn_count(context, image), expected)
            self.assertEqual(calls[0][1]['pipeline_override']['ProduceHIF__ProduceExtraTurnNumber']['roi'], [98, 119, 62, 39])
            self.assertFalse(calls[0][1]['pipeline_override']['ProduceHIF__ProduceExtraTurnNumber']['only_rec'])
        # 拆框 ["+", "2"] 经底层 expected 逐框过滤后仍可正确拼接为 +2
        split_ctx = SimpleNamespace(run_recognition=lambda node, _img, pipeline_override=None: SimpleNamespace(
            hit=True,
            filtered_results=[
                SimpleNamespace(text=t, box=[x + i * 10, y, 10, h])
                for i, t in enumerate(('+', '2'))
                if __import__('re').search(pipeline_override[node]['expected'], t)
            ],
        ))
        with hif_patch('np', np):
            self.assertEqual(action._read_extra_turn_count(split_ctx, image), 2)
        with hif_patch('np', np):
            self.assertEqual(action._read_extra_turn_count(None, np.zeros_like(image)), 0)

    def test_rollover_requires_two_frames_and_can_confirm_same_number_skip(self):
        for extra in (1, 2, 3):
            action = PRODUCE.ProduceHIF__ProduceCardsAuto()
            action._last_turn_count = 1
            action._pending_extra_turns = extra
            action._read_extra_turn_count = lambda *_args: 0
            action._looks_like_turn_seven = lambda *_args: False
            context = SimpleNamespace(run_recognition=lambda *_a, **_kw: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=str(extra), box=[34, 68, 56, 44])]))
            self.assertIsNone(action._read_turn_count(context, object()))
            self.assertEqual(action._read_turn_count(context, object()), extra)
            self.assertTrue(action._extra_turn_transition)
            skips = []
            action._followups = SimpleNamespace(active='start', skips=1, skipped=lambda: skips.append(True))
            action._followup_skip_turn = 1
            action._observe_followup_turn(extra)
            self.assertEqual(skips, [True])
            self.assertIsNone(action._followup_skip_turn)
            self.assertEqual(action._pending_extra_turns, 0)

    def test_pending_extra_turn_exclusion_applies_to_normal_combo_and_fallback(self):
        from extensions.hif.followups import Followups
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.no_extra_turn_keys = {'脚光+'}
        action.priority_index = {'脚光+': 0, '存在感+': 8}
        action._followups = Followups({'国民的アイドル+': {'targets': ['脚光+'], 'wait_turns': 0,
            'wait_after_success': False, 'target_policy': 'normal'}})
        hand = [{'key': k, 'box': [20, 900, 100, 200], 'conf': 1} for k in action.priority_index]
        for pending, confirmed, allowed in ((1, True, False), (3, True, False), (0, True, True), (0, False, False), (None, False, False)):
            action._pending_extra_turns, action._extra_turn_read_confirmed = pending, confirmed
            self.assertEqual(action._allowed_by_use_conditions('脚光+'), allowed)
            self.assertEqual(action._decide(None, hand)['key'], '脚光+' if allowed else '存在感+')
            action._followups.committed('国民的アイドル+', 'start')
            self.assertEqual(action._decide(None, hand)['key'], '脚光+' if allowed else '存在感+')
            action._followups.release()
        action._pending_extra_turns, action._extra_turn_read_confirmed = 1, True
        action._get_card_info = lambda _: (1, 0, 1, hand[0]['box'], hand[0]['box'])
        action._identify_card = lambda *_: ('脚光+', 1)
        action._in_range = lambda *_: True
        skipped = []
        action._skip_round = lambda *_: skipped.append(True)
        action._play_a_card = lambda *_: self.fail('Fallback bypassed pending extra-turn restriction')
        action._play_fallback(None, None, [])
        self.assertEqual(skipped, [True])

    def test_extra_reserve_stays_independent_when_countdown_ocr_fails(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._pending_extra_turns = 0
        action.no_extra_turn_keys = {'a'}
        action._read_extra_turn_count = lambda *_: 1
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False, filtered_results=[]))
        self.assertIsNone(action._read_turn_count(context, object()))
        self.assertEqual(action._pending_extra_turns, 1)
        self.assertFalse(action._allowed_by_use_conditions('a'))

    def test_rollover_keeps_reserve_across_failed_ocr_but_requires_two_valid_frames(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._last_turn_count = 1
        action._pending_extra_turns = 3
        action.no_extra_turn_keys = {'a'}
        action._read_extra_turn_count = lambda *_: 0
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False, filtered_results=[]))
        self.assertIsNone(action._read_turn_count(context, object()))
        self.assertFalse(action._allowed_by_use_conditions('a'))
        context.run_recognition = lambda *_a, **_k: SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text='3', box=[34, 68, 56, 44])])
        self.assertIsNone(action._read_turn_count(context, object()))
        self.assertEqual(action._read_turn_count(context, object()), 3)
        self.assertTrue(action._allowed_by_use_conditions('a'))

    def test_rollover_first_frame_all_useless_calls_read_turn_once_and_preserves_transition(self):
        # P0-5 / I1：1(+1) 转入 1(0) 首帧全 useless，主循环每帧仅调一次 _read_turn_count，
        # 外层 _observe_followup_turn 与 _process_sequence_after 完整收到 _extra_turn_transition=True。
        from extensions.hif.followups import Followups

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        after_drinks, transitions_seen, no_playable_transitions = [], [], []
        useless = SimpleNamespace(label='useless', box=[268, 884, 184, 250], score=0.95)
        frame_idx = {'n': 0}

        def screencap(_ctx, **_kw):
            frame_idx['n'] += 1
            return object()

        def reco(name, _img, pipeline_override=None):
            if name == 'ProduceHIF__ProduceRecognitionSkipRound':
                return SimpleNamespace(hit=True)
            if name == 'ProduceHIF__ProduceRecognitionCards':
                return SimpleNamespace(hit=True, all_results=[useless])
            if name == 'ProduceHIF__ProduceRecognitionScore':
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text='1', box=[34, 68, 56, 44])])
            return SimpleNamespace(hit=False, filtered_results=[], all_results=[], best_result=None)

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
            )),
            run_recognition=reco,
            get_node_data=lambda _name: None,
        )
        action._load_config = lambda *_a: None
        action._load_hif_battle_drink_policy = lambda: None
        action._load_hif_sequences = lambda: None
        action._wait_until_playable = lambda *_a, **_k: True
        action._load_hif_battle_skip = lambda *_a: False
        action._is_battle_end = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a, **_k: False
        action._is_drink_detail_open = lambda *_a, **_k: False
        action._process_battle_drink_timing = lambda *_a, **_k: False
        action._read_extra_turn_count = lambda *_a: 0
        action._looks_like_turn_seven = lambda *_a: False
        action._hif_log_detection = lambda *_a: None
        action._skip_round = lambda *_a: self.fail('首帧转入全 useless 尚未连稳两帧，不应误跳过')
        action._consume_sequence_drinks = lambda _c, names, *_a: after_drinks.extend(names) or True
        followups = Followups({'国民的アイドル+': {
            'targets': ['脚光+'], 'wait_turns': 2, 'wait_after_success': False, 'target_policy': 'normal',
        }})
        followups.committed('国民的アイドル+', 'start')

        def fake_detect(*_a, **_k):
            action._last_turn_count = 1
            action._pending_extra_turns = 1
            action._extra_rollover_reserve = 1
            action._extra_turn_read_confirmed = True
            action._followups = followups
            action._followup_skip_turn = 1
            action._sequence_after = {
                'label': 'seq', 'after': ['ブーストエキス'], 'move_targets': None,
                'turn': 1, 'epoch': 0, 'deadline': 1e12,
            }
            return 1

        action._detect_battle_number = fake_detect
        orig_read_turn = action._read_turn_count
        read_turn_calls = []

        def tracked_read_turn(c, img):
            res = orig_read_turn(c, img)
            read_turn_calls.append((frame_idx['n'], res, action._extra_turn_transition))
            return res

        orig_observe = action._observe_followup_turn

        def tracked_observe(turn):
            transitions_seen.append((turn, action._extra_turn_transition))
            return orig_observe(turn)

        orig_no_playable = action._hif_no_playable_hand

        def tracked_no_playable(c, img, res, *, current_turn=None):
            out = orig_no_playable(c, img, res, current_turn=current_turn)
            no_playable_transitions.append((frame_idx['n'], current_turn, out, action._extra_turn_transition))
            if frame_idx['n'] >= 3:
                ctx.tasker.stopping = True
            return out

        action._read_turn_count = tracked_read_turn
        action._observe_followup_turn = tracked_observe
        action._hif_no_playable_hand = tracked_no_playable
        with patch.object(COMMON, '_hif_nonbattle_screencap', screencap), \
                patch.object(COMMON, 'get_task_battle_session', return_value=None), \
                patch.object(COMMON.time, 'sleep'):
            action._run_battle(ctx, SimpleNamespace(node_name='ProduceHIF__ProduceCardsAuto'))
        # 帧 2（turn=None）由 _process_sequence_after 暂缓等待，帧 3 转入 1(0) 才进 _hif_no_playable_hand。
        self.assertEqual(read_turn_calls, [(2, None, False), (3, 1, True)])
        self.assertEqual(transitions_seen, [(None, False), (1, True)])
        self.assertEqual(no_playable_transitions, [(3, 1, False, True)])
        self.assertTrue(action._extra_turn_transition)
        self.assertEqual(action._rollover_epoch, 1)
        self.assertEqual(followups.skips, 1)
        self.assertEqual(after_drinks, [])

    def test_skip_battle_end_animation_blocks_clicks_when_extra_unconfirmed_or_reserved(self):
        # P0-6 / I5：存在待兑现储备或未确认 +N 时严禁点击过场；仅确认无储备且无 +N 才点击。
        for confirmed, pending, reserve in (
            (False, None, None),
            (True, 1, 1),
            (True, 0, 2),
            (False, 0, None),
        ):
            with self.subTest(confirmed=confirmed, pending=pending, reserve=reserve):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._last_turn_count = 1
                action._extra_turn_read_confirmed = confirmed
                action._pending_extra_turns = pending
                action._extra_rollover_reserve = reserve
                clicks = []
                ctx = SimpleNamespace(
                    tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                        post_click=lambda x, y: clicks.append((x, y)) or SimpleNamespace(wait=lambda: None),
                    )),
                    run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False),
                )
                clock = [100.0]
                with hif_patch('_hif_retry_network', return_value=False), \
                        patch.object(COMMON.time, 'monotonic', lambda: clock[0]):
                    for _ in range(8):
                        clock[0] += 3.0
                        action._skip_battle_end_animation(ctx, object())
                self.assertEqual(clicks, [])
                self.assertEqual(action._battle_transition_misses, 0)

        # 动画期被动探针识别到 +2 徽标后应立即写入储备，阻断后续过场点击。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._last_turn_count = 1
        action._extra_turn_read_confirmed = True
        action._pending_extra_turns = 0
        action._extra_rollover_reserve = None
        badge_img = np.zeros((1280, 720, 3), dtype=np.uint8)
        x, y, w, h = action.EXTRA_TURN_ROI
        badge_img[y:y + h, x:x + w] = 255
        badge_img[y + 5:y + 10, x + 5:x + 12] = (255, 190, 0)
        clicks = []
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_click=lambda px, py: clicks.append((px, py)) or SimpleNamespace(wait=lambda: None),
            )),
            run_recognition=lambda node, *_a, **_k: (
                SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text='+2', box=[x, y, w, h])])
                if node == 'ProduceHIF__ProduceExtraTurnNumber'
                else SimpleNamespace(hit=False)
            ),
        )
        with hif_patch('np', np), hif_patch('_hif_retry_network', return_value=False):
            action._probe_transition_extra_turn(ctx, badge_img)
            self.assertEqual(action._extra_rollover_reserve, 2)
            self.assertEqual(action._pending_extra_turns, 2)
            clock = [200.0]
            with patch.object(COMMON.time, 'monotonic', lambda: clock[0]):
                for _ in range(6):
                    clock[0] += 3.0
                    action._skip_battle_end_animation(ctx, badge_img)
        self.assertEqual(clicks, [])

    def test_rollover_pitfall_g_direct_last_card_grant_and_p0_3_none_extra_guard(self):
        def make_ctx(digit: str):
            return SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=digit, box=[34, 68, 56, 44])],
            ))

        # 1) 新坑 G：1(+1) 末牌再叠 +1/+2 直结 → 转入 2(0)/3(0) 两帧提交。
        for target in (2, 3):
            with self.subTest(case='pitfall_g', target=target):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._last_turn_count = 1
                action._pending_extra_turns = 1
                action._extra_rollover_reserve = 1
                action._read_extra_turn_count = lambda *_: 0
                action._looks_like_turn_seven = lambda *_: False
                ctx = make_ctx(str(target))
                self.assertIsNone(action._read_turn_count(ctx, object()))
                self.assertFalse(action._extra_turn_read_confirmed)
                self.assertEqual(action._read_turn_count(ctx, object()), target)
                self.assertTrue(action._extra_turn_transition)
                self.assertEqual(action._rollover_epoch, 1)
                self.assertEqual(action._turn_epoch, 1)
                self.assertIsNone(action._extra_rollover_reserve)

        # 2) 末牌直给 +2/+3（无先前储备）与强制空过直给 +1 两帧提交。
        for target, forced in ((1, True), (2, False), (3, False)):
            with self.subTest(case='direct_grant', target=target, forced=forced):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._last_turn_count = 1
                action._pending_extra_turns = 0
                action._extra_rollover_reserve = None
                action._extra_turn_read_confirmed = True
                action._turn_end_forced = forced
                action._read_extra_turn_count = lambda *_: 0
                action._looks_like_turn_seven = lambda *_: False
                ctx = make_ctx(str(target))
                self.assertIsNone(action._read_turn_count(ctx, object()))
                self.assertEqual(action._read_turn_count(ctx, object()), target)
                self.assertTrue(action._extra_turn_transition)
                self.assertEqual(action._rollover_epoch, 1)
                self.assertFalse(action._turn_end_forced)

        # 3) #526 P0-3：1(+1)/1(+2) 转入首帧 extra=None 严禁落入步长，防止误喝上回合后置饮料。
        for reserve in (1, 2):
            with self.subTest(case='p0_3_none_extra', reserve=reserve):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action._last_turn_count = 1
                action._pending_extra_turns = reserve
                action._extra_rollover_reserve = reserve
                action._looks_like_turn_seven = lambda *_: False
                action._sequence_after = {
                    'label': 'seq', 'after': ['ブーストエキス'], 'move_targets': None,
                    'turn': 1, 'epoch': 0, 'deadline': 1e12,
                }
                drank = []
                action._consume_sequence_drinks = lambda _c, names, *_a: drank.extend(names) or True
                extras = iter([None, 0, 0])
                action._read_extra_turn_count = lambda *_: next(extras)
                ctx = make_ctx(str(reserve))
                turn1 = action._read_turn_count(ctx, object())
                self.assertIsNone(turn1)
                self.assertEqual(action._last_turn_count, 1)
                self.assertEqual(action._extra_rollover_reserve, reserve)
                self.assertFalse(action._extra_turn_transition)
                self.assertIsNone(action._process_sequence_after(ctx, turn1))
                self.assertIsNone(action._read_turn_count(ctx, object()))
                turn3 = action._read_turn_count(ctx, object())
                self.assertEqual(turn3, reserve)
                self.assertTrue(action._extra_turn_transition)
                self.assertFalse(action._process_sequence_after(ctx, turn3))
                self.assertEqual(drank, [])

    def test_rollover_pitfall_h_flash_preserves_reserve_and_pitfall_i_half_transition_returns_none(self):
        def make_ctx(digit: str):
            return SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=digit, box=[34, 68, 56, 44])],
            ))

        # 新坑 H：2(+2) → 1(+2) 过渡帧闪白 extra=None 绝不抹除储备。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._last_turn_count = 2
        action._pending_extra_turns = 2
        action._extra_rollover_reserve = 2
        action._looks_like_turn_seven = lambda *_: False
        action._read_extra_turn_count = lambda *_: None
        self.assertEqual(action._read_turn_count(make_ctx('1'), object()), 1)
        self.assertFalse(action._extra_turn_read_confirmed)
        self.assertEqual(action._extra_rollover_reserve, 2)

        # 新坑 I：1(+2) 徽标先消失但倒计时滞留 1 的半切帧返回 None，不误作普通 1 回合。
        action._read_extra_turn_count = lambda *_: 0
        self.assertIsNone(action._read_turn_count(make_ctx('1'), object()))
        self.assertFalse(action._extra_turn_read_confirmed)
        self.assertEqual(action._extra_rollover_reserve, 2)
        self.assertEqual(action._rollover_epoch, 0)

        # 随后两帧清晰读到 2 → 正常转入额外回合。
        self.assertIsNone(action._read_turn_count(make_ctx('2'), object()))
        self.assertEqual(action._read_turn_count(make_ctx('2'), object()), 2)
        self.assertTrue(action._extra_turn_transition)
        self.assertEqual(action._rollover_epoch, 1)
        self.assertIsNone(action._extra_rollover_reserve)

    def test_upward_ocr_rejected_but_hatsuboshi_yu_delta_allows_plus_one_or_two_and_clears(self):
        def make_ctx(digit: str):
            return SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=digit, box=[34, 68, 56, 44])],
            ))

        # 1) 常态 5 → 6 向上误读必须拒收。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._last_turn_count = 5
        action._read_extra_turn_count = lambda *_: 0
        action._looks_like_turn_seven = lambda *_: False
        self.assertIsNone(action._read_turn_count(make_ctx('6'), object()))
        self.assertEqual(action._last_turn_count, 5)
        self.assertEqual(action._turn_epoch, 0)

        # 2) 确认喝下 初星湯 后写入 _pending_drink_turn_delta=1，放行 5→6 并清零、递增 _turn_epoch。
        drink_ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        action._wait_running = lambda *_a, **_k: True
        action._wait_for_drink_list_stable = lambda *_a, **_k: True
        action._battle_drink_boxes = lambda *_a, **_k: [[27, 1165, 70, 70]]
        action._drink_prescreen_image = lambda *_a, **_k: None
        action._open_drink_detail = lambda *_a, **_k: True
        action._read_battle_drink_identity = lambda *_a, **_k: ('初星湯', '初星湯')
        action._use_drink = lambda *_a, **_k: True
        self.assertTrue(action._consume_battle_drinks(drink_ctx, ['初星湯'], 'test', verify_post_use=False))
        self.assertEqual(action._pending_drink_turn_delta, 1)
        self.assertEqual(action._read_turn_count(make_ctx('6'), object()), 6)
        self.assertEqual(action._pending_drink_turn_delta, 0)
        self.assertEqual(action._turn_epoch, 1)
        self.assertIsNone(action._read_turn_count(make_ctx('7'), object()))

        # 3) 连续两瓶 初星湯 (+2 额度)：6→8 需两帧确认后放行并清零。
        action._pending_drink_turn_delta = 2
        self.assertIsNone(action._read_turn_count(make_ctx('8'), object()))
        self.assertEqual(action._read_turn_count(make_ctx('8'), object()), 8)
        self.assertEqual(action._pending_drink_turn_delta, 0)
        self.assertEqual(action._turn_epoch, 2)

        # 4) 未消费的额度在回合正常递减时立即清零，不跨回合泄漏。
        action._pending_drink_turn_delta = 1
        self.assertEqual(action._read_turn_count(make_ctx('7'), object()), 7)
        self.assertEqual(action._pending_drink_turn_delta, 0)

    def test_nested_extra_rollover_network_recovery_and_battle2_reentry_keeps_session(self):
        def make_ctx(digit: str):
            return SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=digit, box=[34, 68, 56, 44])],
            ))

        # 1) 额外中再叠：1(+2) → 2(0)[epoch=1] → 2(+1) → 1(+1) → 1(0)[epoch=2] 递进 _rollover_epoch。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._last_turn_count = 1
        action._pending_extra_turns = 2
        action._extra_rollover_reserve = 2
        action._looks_like_turn_seven = lambda *_: False
        action._read_extra_turn_count = lambda *_: 0
        self.assertIsNone(action._read_turn_count(make_ctx('2'), object()))
        self.assertEqual(action._read_turn_count(make_ctx('2'), object()), 2)
        self.assertEqual(action._rollover_epoch, 1)
        action._read_extra_turn_count = lambda *_: 1
        self.assertEqual(action._read_turn_count(make_ctx('2'), object()), 2)
        self.assertEqual(action._extra_rollover_reserve, 1)
        self.assertEqual(action._read_turn_count(make_ctx('1'), object()), 1)
        action._read_extra_turn_count = lambda *_: 0
        self.assertIsNone(action._read_turn_count(make_ctx('1'), object()))
        self.assertEqual(action._read_turn_count(make_ctx('1'), object()), 1)
        self.assertTrue(action._extra_turn_transition)
        self.assertEqual(action._rollover_epoch, 2)
        self.assertEqual(action._turn_epoch, 2)

        # 2) 断网弹窗打断额外回合转入：重试恢复后储备与回合完整，随后两帧顺利转入。
        net_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        net_action._last_turn_count = 1
        net_action._pending_extra_turns = 2
        net_action._extra_rollover_reserve = 2
        net_action._looks_like_turn_seven = lambda *_: False
        net_clicks = []
        net_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_click=lambda x, y: SimpleNamespace(wait=lambda: net_clicks.append((x, y))),
            )),
            run_recognition=lambda node, *_a, **_k: (
                SimpleNamespace(hit=True, box=[470, 1140, 120, 35])
                if node == 'ProduceHIF__ProduceNetworkRetry'
                else SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text='2', box=[34, 68, 56, 44])])
            ),
        )
        with hif_patch('_hif_network_dialog_possible', return_value=True), patch.object(COMMON.time, 'sleep'):
            net_action._skip_battle_end_animation(net_ctx, object())
        self.assertEqual(net_clicks, [(530, 1157)])
        self.assertEqual(net_action._extra_rollover_reserve, 2)
        self.assertEqual(net_action._last_turn_count, 1)
        net_action._read_extra_turn_count = lambda *_: 0
        self.assertIsNone(net_action._read_turn_count(net_ctx, object()))
        self.assertEqual(net_action._read_turn_count(net_ctx, object()), 2)
        self.assertTrue(net_action._extra_turn_transition)
        self.assertEqual(net_action._rollover_epoch, 1)

        # 3) P0-4 / #585：本战 2 额外回合重入 _run_battle 禁止调用色环，绝不误清本战 2 会话。
        from extensions.hif import battle_vision as bv

        reentry = PRODUCE.ProduceHIF__ProduceCardsAuto()
        saved_session = {
            'battle_number': 2,
            'rollover_epoch': 1,
            'turn_epoch': 2,
            'last_turn_count': 2,
            'drink_used_counts': {'ブーストエキス': 1},
            'drink_attempted_triggers': [(0, 'remaining_turn', 4)],
            'ring_final_attribute': 'vocal',
        }
        cleared, synced = [], []
        reentry._load_config = lambda *_a: None
        reentry._load_hif_battle_drink_policy = lambda: None
        reentry._load_hif_sequences = lambda: None
        reentry._wait_until_playable = lambda *_a, **_k: True
        reentry._load_hif_battle_skip = lambda *_a: False
        reentry._read_extra_turn_count = lambda *_: 0
        reentry._looks_like_turn_seven = lambda *_: False
        reentry._process_battle_drink_timing = lambda *_a, **_k: False
        cap_count = {'n': 0}

        def reentry_screencap(_ctx, **_kw):
            cap_count['n'] += 1
            if cap_count['n'] >= 2:
                reentry_ctx.tasker.stopping = True
            return np.zeros((1280, 720, 3), dtype=np.uint8)

        reentry_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
            )),
            run_recognition=lambda node, *_a, **_k: (
                SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text='2', box=[34, 68, 56, 44])])
                if node == 'ProduceHIF__ProduceRecognitionScore'
                else SimpleNamespace(hit=False)
            ),
            get_node_data=lambda _name: None,
        )
        with patch.object(COMMON, '_hif_nonbattle_screencap', reentry_screencap), \
                patch.object(COMMON, 'get_task_battle_session', return_value=saved_session), \
                patch.object(COMMON, 'save_task_battle_session', side_effect=synced.append), \
                patch.object(COMMON, 'clear_task_battle_session', side_effect=lambda **kw: cleared.append(kw)), \
                patch.object(bv, 'exam_turn_ring', side_effect=AssertionError('额外回合重入禁止调用 exam_turn_ring')), \
                patch.object(COMMON.time, 'sleep'):
            reentry._run_battle(reentry_ctx, SimpleNamespace(node_name='ProduceHIF__ProduceCardsAuto'))
        self.assertEqual(cleared, [])
        self.assertEqual(reentry.hif_battle_number, 2)
        self.assertEqual(reentry._rollover_epoch, 1)
        self.assertEqual(reentry._drink_used_counts, {'ブーストエキス': 1})
        self.assertEqual(reentry._ring_final_attribute, 'vocal')
        self.assertTrue(synced)

        # 直接校验 _reconcile_battle_session：即便误传 detected_battle=1 且来自色环，也不误清本战 2 额外回合。
        guard = PRODUCE.ProduceHIF__ProduceCardsAuto()
        guard._last_turn_count = 2
        guard._battle_number_from_ring = True
        with patch.object(COMMON, 'clear_task_battle_session', side_effect=AssertionError('不应清空本战2会话')):
            self.assertTrue(guard._reconcile_battle_session(1, saved_session))
        self.assertEqual(guard.hif_battle_number, 2)
        self.assertEqual(guard._rollover_epoch, 1)
        self.assertEqual(guard._ring_final_attribute, 'vocal')


if __name__ == '__main__':
    unittest.main()
