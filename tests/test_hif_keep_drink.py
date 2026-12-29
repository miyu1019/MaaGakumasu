import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import cv2
import numpy as np
from test_hif_behavior import COMMON, PRODUCE, ROOT, hif_patch
from extensions.hif import drink_keep as KEEP
from extensions.hif import strategy_v2


class Page:
    def __init__(self, selected=(False, False, True, True), capacity=3, names=('new1', 'new2', 'held1', 'held2')):
        self.capacity, self.selected, self.names = capacity, list(selected), names
        self.offset, self.submitted, self.clicks, self.swipes, self.misses = 0, False, [], [], 0
        self.bounds = [(80, 110), (215, 155), (465, 225), (715, 110)]
        self.height = 860

    def image(self):
        image = np.full((1280, 720, 3), 255, np.uint8)
        if self.submitted:
            return image
        content = np.full((self.height, 720, 3), 255, np.uint8)
        for y, text in ((30, 'Received'), (420, 'Held')):
            cv2.putText(content, text, (60, y), cv2.FONT_HERSHEY_SIMPLEX, .7, (90, 90, 90), 2)
        for i, ((top, height), selected) in enumerate(zip(self.bounds, self.selected)):
            cy = top + height // 2
            color = (185, 237, 255) if selected else (247, 247, 247)
            cv2.rectangle(content, (53, top), (666, top + height), color, -1)
            cv2.rectangle(content, (61, cy - 42), (142, cy + 42), (250, 220, 90), -1)
            cv2.rectangle(content, (82, cy - 23), (113, cy + 24), (30 + i * 30, 65, 90), -1)
            cv2.putText(content, self.names[i], (168, top + 45), cv2.FONT_HERSHEY_SIMPLEX, .6, (40, 40, 40), 2)
            color = (0, 125, 255) if selected else (200, 200, 200)
            cv2.rectangle(content, (616, cy - 13), (642, cy + 13), color, -1)
            cv2.line(content, (621, cy), (626, cy + 5), (255, 255, 255), 3)
            cv2.line(content, (626, cy + 5), (637, cy - 6), (255, 255, 255), 3)
        visible = KEEP.VIEW[3] - KEEP.VIEW[1]
        image[KEEP.VIEW[1]:KEEP.VIEW[3]] = content[self.offset:self.offset + visible]
        thumb = int(visible * visible / self.height)
        bar_top = KEEP.VIEW[1] + int(self.offset * (visible - thumb) / (self.height - visible))
        cv2.rectangle(image, (678, bar_top), (682, bar_top + thumb), (145, 140, 135), -1)
        if self.capacity == sum(self.selected):
            image[1125:1185, 260:345] = (0, 130, 255)
        return image

    def post_screencap(self):
        return SimpleNamespace(wait=lambda: SimpleNamespace(get=self.image))

    def post_swipe(self, x1, y1, x2, y2, duration):
        self.swipes.append((y1, y2))
        self.offset = max(0, min(self.height - (KEEP.VIEW[3] - KEEP.VIEW[1]), self.offset + y1 - y2))
        return SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=True))

    def post_click(self, x, y):
        self.clicks.append((x, y))
        if y > 1100:
            self.submitted = True
        else:
            index = next(i for i, (top, height) in enumerate(self.bounds)
                         if abs(KEEP.VIEW[1] + top + height // 2 - self.offset - y) < 20)
            if self.misses:
                self.misses -= 1
            else:
                self.selected[index] = not self.selected[index]
        return SimpleNamespace(wait=lambda: None)


def action_for(page):
    def headers(_context, _image):
        return {group: KEEP.VIEW[1] + y - page.offset for group, y in (('received', 30), ('held', 420))
                if KEEP.VIEW[1] <= KEEP.VIEW[1] + y - page.offset < KEEP.VIEW[3]}
    def icon_name(row):
        # 扫描条目带内容坐标；实时行只有屏幕坐标。
        position = row['position'] if 'position' in row else row['y'] + page.offset
        return page.names[next(i for i, (top, h) in enumerate(page.bounds) if abs(KEEP.VIEW[1] + top + h // 2 - position) < 20)]
    return SimpleNamespace(_keep_icon_name=icon_name,_screencap=lambda _: page.image(), _window_open=lambda *_: not page.submitted,
        _selection_remaining=lambda *_: page.capacity - sum(page.selected),
        _keep_button_enabled=PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto._keep_button_enabled,
        _page_headers=headers, _log_throttled=lambda *_: None, KEEP_POS=(360, 1158),
        _keep_after_submit_state=lambda *_: ('page', None) if page.submitted else ('cap', None),
        _resolve_keep_name=lambda _c, row: page.names[next(i for i, (top, h) in enumerate(page.bounds)
            if abs(KEEP.VIEW[1] + top + h // 2 - page.offset - row['y']) < 20)])


class DrinkIconCacheTest(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads((ROOT / 'extensions/hif/catalog/hif_drink_catalog.json').read_text('utf-8'))['drinks'][:2]
        self.image_root = COMMON.hif_resource_root() / 'image/hif/hif_drink_icons'
        self.icons = [cv2.imread(str(self.image_root / (str(drink['id']) + '.webp'))) for drink in self.catalog]
        self.assertTrue(all(icon is not None for icon in self.icons))
        KEEP._icon_templates.cache_clear()
        self.addCleanup(KEEP._icon_templates.cache_clear)

    def test_warm_templates_skip_loading_and_scaling_but_recheck_each_icon(self):
        with patch.object(KEEP.cv2, 'imread', wraps=cv2.imread) as read, \
             patch.object(KEEP.cv2, 'resize', wraps=cv2.resize) as resize, \
             patch.object(KEEP.cv2, 'matchTemplate', wraps=cv2.matchTemplate) as match:
            self.assertEqual(KEEP.icon_name(self.icons[0], self.catalog, self.image_root), self.catalog[0]['name'])
            self.assertEqual(read.call_count, len(self.catalog))
            cold_resizes, cold_matches = resize.call_count, match.call_count
            self.assertGreater(cold_matches, 0)
            self.assertEqual(KEEP.icon_name(self.icons[1], self.catalog, self.image_root), self.catalog[1]['name'])
            self.assertIsNone(KEEP.icon_name(np.zeros_like(self.icons[0]), self.catalog, self.image_root))
            renamed = [{**drink, 'name': drink['name'] + ' renamed'} for drink in self.catalog]
            self.assertEqual(KEEP.icon_name(self.icons[0], renamed, self.image_root), renamed[0]['name'])
            self.assertEqual(read.call_count, len(self.catalog))
            self.assertEqual(resize.call_count - cold_resizes, 3)  # Only the three new query images.
            self.assertEqual(match.call_count, cold_matches * 4)

    def test_badge_lowered_score_needs_wide_lead(self):
        cases = [
            ([(0.783, 'a'), (0.40, 'b')], 'a'),   # 实测 i 角标压低分数但大幅领先。
            ([(0.83, 'a'), (0.78, 'b')], 'a'),
            ([(0.78, 'a'), (0.756, 'b')], None),  # 相似模板互相误配，不能放行。
            ([(0.71, 'a'), (0.20, 'b')], None),
            ([(0.80, 'a'), (0.61, 'b')], None),
        ]
        for scores, expected in cases:
            with self.subTest(scores=scores), patch.object(KEEP, 'icon_scores', return_value=scores):
                self.assertEqual(KEEP.icon_name(None, [], self.image_root), expected)

    def test_same_ids_in_different_roots_and_unconfirmed_templates_do_not_reuse_identity(self):
        cases = [
            ('original', self.icons, self.catalog[0]['name']),
            ('swapped', self.icons[::-1], self.catalog[1]['name']),
            ('ambiguous', [self.icons[0], self.icons[0]], None),
            ('missing', [None, None], None),
        ]
        for folder, templates, expected in cases:
            with self.subTest(folder=folder):
                root = self.image_root / folder
                images = {str((root / (str(drink['id']) + '.webp')).resolve()): template
                          for drink, template in zip(self.catalog, templates)}
                with patch.object(KEEP.cv2, 'imread', side_effect=images.__getitem__):
                    self.assertEqual(KEEP.icon_name(self.icons[0], self.catalog, root), expected)


class KeepDrinkTest(unittest.TestCase):
    def run_flow(self, page, priority=None, disabled=(), modify=None):
        action = action_for(page)
        context = SimpleNamespace(tasker=SimpleNamespace(controller=page, stopping=False))
        flow = KEEP.KeepDrinkFlow(action, context, priority, disabled)
        if modify:
            modify(flow, action)
        clock = [10.0]
        with patch.object(KEEP.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(KEEP.time, 'sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)):
            result = flow.run()
        return result, flow

    def test_missing_one_with_all_held_selected_supplements_received_without_identity(self):
        page = Page()
        def modify(_f, action):
            action._resolve_keep_name = action._keep_icon_name = lambda *_: self.fail('Basic mode must not identify names')
        result, flow = self.run_flow(page, modify=modify)
        self.assertTrue(result)
        self.assertEqual(page.selected, [True, False, True, True])
        self.assertEqual(flow.capacity, 3)
        self.assertEqual(page.clicks[-1], (360, 1158))
        self.assertEqual(sum(y > 1100 for _, y in page.clicks), 1)

    def test_missing_two_uses_unselected_held_then_received_and_handles_hidden_row(self):
        page = Page(selected=(False, False, True, False))
        self.assertTrue(self.run_flow(page)[0])
        self.assertEqual(page.selected, [True, False, True, True])
        self.assertLess(page.clicks[1][1], page.clicks[0][1])

    def test_ready_basic_page_does_not_scan_or_rank(self):
        page = Page(selected=(True, False, True, True))
        self.assertTrue(self.run_flow(page, modify=lambda f, _a: setattr(f, 'scan', lambda: self.fail('Already ready')))[0])
        self.assertEqual(page.swipes, [])
        self.assertEqual(page.clicks, [(360, 1158)])

    def test_missed_click_retries_same_item_but_submits_once(self):
        page = Page()
        page.misses = 1
        self.assertTrue(self.run_flow(page)[0])
        self.assertEqual(page.clicks[0], page.clicks[1])
        self.assertEqual(sum(y > 1100 for _, y in page.clicks), 1)

    def test_transient_missing_row_after_click_waits_without_retoggle(self):
        page, hidden = Page(), [0]
        original = KEEP.page_rows
        def rows(image):
            if page.clicks and hidden[0] < 2:
                hidden[0] += 1
                return []
            return original(image)
        with patch.object(KEEP, 'page_rows', side_effect=rows):
            self.assertTrue(self.run_flow(page)[0])
        self.assertEqual(len(page.clicks), 2)
        self.assertEqual(page.selected, [True, False, True, True])

    def test_priority_replaces_low_held_and_same_rank_preserves_held(self):
        page = Page(selected=(False, False, True, True))
        self.assertTrue(self.run_flow(page, ['new2', 'held1', 'new1', 'held2'])[0])
        self.assertEqual(page.selected, [True, True, True, False])
        entries = [{'name': 'a', 'group': 'received'}, {'name': 'a', 'group': 'held'},
                   {'name': 'b', 'group': 'held'}, {'name': 'bad', 'group': 'held'}]
        self.assertEqual(KEEP.keep_indices(entries, 3, ['a', 'b'], ['bad']), {0, 1, 2})

    def test_unknown_name_falls_back_to_basic(self):
        page = Page()
        def modify(_f, action):
            action._resolve_keep_name = action._keep_icon_name = lambda *_: None
        self.assertTrue(self.run_flow(page, ['new2'], modify=modify)[0])
        self.assertEqual(page.selected, [True, False, True, True])

    def test_icon_names_from_scan_skip_detail_and_full_rescan(self):
        page, scans = Page(selected=(False, False, True, True)), [0]
        def modify(flow, action):
            action._resolve_keep_name = lambda *_: self.fail('Icons already identified every bottle')
            original = flow.scan
            def scan():
                scans[0] += 1
                original()
            flow.scan = scan
        self.assertTrue(self.run_flow(page, ['new2', 'held1', 'new1', 'held2'], modify=modify)[0])
        self.assertEqual(page.selected, [True, True, True, False])
        self.assertEqual(scans[0], 1)

    def test_unmatched_icon_is_saved_once_with_scores(self):
        import tempfile
        from test_hif_behavior import COMMON
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        action._unmatched_icons_saved = set()
        catalog = json.loads((ROOT / 'extensions/hif/catalog/hif_drink_catalog.json').read_text('utf-8'))['drinks']
        icon = np.full((84, 81, 3), 128, np.uint8)
        with tempfile.TemporaryDirectory() as folder, patch.object(COMMON, 'BASE_DIR', folder):
            for _ in range(2):
                action._log_unmatched_icon({'icon': icon}, catalog[0]['name'], catalog)
            saved = list((Path(folder) / 'debug/custom/hif_drink_icons').iterdir())
        self.assertEqual(len(saved), 1)
        self.assertTrue(saved[0].name.endswith(f"-{catalog[0]['id']}.png"))

    def test_scan_ends_once_scrollbar_reaches_bottom(self):
        page = Page()
        self.assertTrue(self.run_flow(page)[0])
        # 回顶后一次下滑即到底，不再追加两次原地滑动确认。
        self.assertEqual(sum(y1 > y2 for y1, y2 in page.swipes), 1)

    def test_only_unmatched_icon_opens_detail_then_returns_to_top(self):
        page, opened, tops = Page(), [], [0]
        original_rows = KEEP.page_rows
        def rows(image):
            return [{**row, 'info': (132, row['y'])} for row in original_rows(image)]
        def modify(flow, action):
            matched = action._keep_icon_name
            action._keep_icon_name = lambda row: None if matched(row) == 'new2' else matched(row)
            def resolve(_context, row):
                opened.append(row['y'] + page.offset)
                return 'new2'
            action._resolve_keep_name = resolve
            original_top = flow.top
            def top():
                tops[0] += 1
                return original_top()
            flow.top = top
        with patch.object(KEEP, 'page_rows', side_effect=rows):
            self.assertTrue(self.run_flow(page, ['new2', 'held1', 'new1', 'held2'], modify=modify)[0])
        self.assertEqual(len(opened), 1)
        self.assertLess(abs(opened[0] - (KEEP.VIEW[1] + 215 + 155 // 2)), 20)
        self.assertEqual(tops[0], 2)  # 扫描起点，以及详情关闭后一次；扫描结束不再回顶。
        self.assertEqual(page.selected, [True, True, True, False])

    def test_selected_tall_row_with_white_rounded_margin_remains_identifiable(self):
        page = Page(selected=(False, True, True, True), capacity=4)
        image = page.image()
        for top, height in (page.bounds[1], page.bounds[2]):
            y = KEEP.VIEW[1] + top
            image[y:y + 6, 653:658] = 255
            image[y + height - 6:y + height, 653:658] = 255
        rows = KEEP.page_rows(image)
        self.assertEqual([r['selected'] for r in rows], [False, True, True])
        # P1：满栏行图标裁切固定为行中心 y 基准的标准方形 [65, y-36, 72, 72]（避免长行拉伸失真）
        for row in rows:
            self.assertIsNotNone(row['icon'])
            self.assertEqual(row['icon'].shape, (72, 72, 3))
            expected_crop = image[row['y'] - 36 : row['y'] + 36, 65:137]
            self.assertTrue(np.array_equal(row['icon'], expected_crop))

    def test_capacity_four_and_duplicate_items_are_not_merged(self):
        page = Page(selected=(False, False, True, True), capacity=4, names=('same', 'same', 'same', 'same'))
        result, flow = self.run_flow(page)
        self.assertTrue(result)
        self.assertEqual(len(flow.entries), 4)
        self.assertEqual(page.selected, [True] * 4)

    def test_fifth_hidden_selected_bottle_counts_toward_capacity_four(self):
        page = Page(selected=(False, False, True, True, True), capacity=4,
                    names=('new1', 'same', 'held1', 'held2', 'same'))
        page.bounds.append((850, 155))
        page.height = 1030
        result, flow = self.run_flow(page)
        self.assertTrue(result)
        self.assertEqual(len(flow.entries), 5)
        self.assertEqual(flow.capacity, 4)
        self.assertEqual(page.selected, [True, False, True, True, True])

    def test_basic_row_inventory_does_not_depend_on_successful_icon_crop(self):
        page = Page()
        image = page.image()
        image[KEEP.VIEW[1]:KEEP.VIEW[3], 59:144] = image[KEEP.VIEW[1]:KEEP.VIEW[3], 655:656]
        rows = KEEP.page_rows(image)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row['icon'] is None for row in rows))

    def test_checkbox_changed_without_counter_change_does_not_retry_toggle_or_submit(self):
        page = Page()
        def modify(_f, action):
            action._selection_remaining = lambda *_: 1
        with self.assertRaisesRegex(KEEP.KeepPageError, '选择数未确认'):
            self.run_flow(page, modify=modify)
        self.assertEqual(len(page.clicks), 1)
        self.assertFalse(page.submitted)

    def test_switch_default_off_and_migrated_to_strategy_v2(self):
        tasks = json.loads((COMMON.hif_tasks_root() / 'produce_hif.json').read_text(encoding='utf-8'))
        key = 'HIF.所持上限页按优先级保留'
        self.assertNotIn(key, tasks['option'])
        self.assertTrue(all(key not in t['option'] for t in tasks['task']))
        defaults_v2 = json.loads((ROOT / 'extensions/hif/defaults/strategy_v2.json').read_text(encoding='utf-8'))
        for prof, cfg in defaults_v2['professions'].items():
            self.assertFalse(cfg['schedule']['custom_shop']['keep_drink_by_priority'], prof)
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        with tempfile.TemporaryDirectory() as tmp:
            absent_v2 = Path(tmp) / 'absent_strategy_v2.json'
            with hif_patch('STRATEGY_V2_CONFIG_PATH', str(absent_v2)):
                self.assertFalse(action._priority_enabled(SimpleNamespace(get_node_data=lambda _: None)))
                self.assertTrue(action._priority_enabled(SimpleNamespace(get_node_data=lambda _: {'enabled': True})))
            v2_path = Path(tmp) / 'strategy_v2.json'
            defaults_v2['professions']['集中']['schedule']['custom_shop']['keep_drink_by_priority'] = True
            v2_path.write_text(json.dumps(defaults_v2, ensure_ascii=False), encoding='utf-8')
            with hif_patch('STRATEGY_V2_CONFIG_PATH', str(v2_path)):
                self.assertTrue(action._priority_enabled(SimpleNamespace(get_node_data=lambda _: None)))

    def test_information_name_is_read_above_effect_area_and_detail_closed(self):
        self.check_info_detail('初星スペシャル青汁')

    def test_unknown_information_name_returns_to_list_before_fallback(self):
        self.check_info_detail('未知のドリンク', expected=None)

    def test_information_close_failure_stops_before_next_bottle(self):
        with self.assertRaisesRegex(KEEP.KeepPageError, '未确认关闭'):
            self.check_info_detail('ブーストエキス', stuck=True)

    def check_info_detail(self, name, expected='same', stuck=False):
        state, clicks, clock = ['list'], [], [10.0]
        def click(x, y):
            clicks.append((x, y))
            state[0] = 'detail' if len(clicks) == 1 or stuck else 'list'
            return SimpleNamespace(wait=lambda: None)
        controller = SimpleNamespace(post_click=click)
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller, stopping=False))
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        result = lambda text, box: SimpleNamespace(text=text, box=box)
        detail = [result('Pドリンク詳細', [55, 133, 260, 30]),
                  result(name, [214, 229, 290, 30]), result('閉じる', [337, 1140, 92, 28])]
        action._screencap = lambda _: None
        action._selection_remaining = lambda *_: 1
        action._window_open = lambda *_: state[0] == 'list'
        action._keep_info_results = lambda *_: detail if state[0] == 'detail' else []
        with patch.object(KEEP, 'icon_name', return_value=None), \
             patch.object(KEEP.time, 'monotonic', side_effect=lambda: clock[0]), \
             patch.object(KEEP.time, 'sleep', side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)):
            actual = action._resolve_keep_name(context, {'icon': None, 'info': (132, 388)})
        self.assertEqual(actual, name if expected == 'same' else expected)
        self.assertEqual(state[0], 'list')
        self.assertEqual(clicks, [(132, 388), (383, 1154)])

    def test_ambiguous_scroll_is_bounded_and_never_changes_selection(self):
        page = Page()
        with patch.object(KEEP, 'scroll_delta', return_value=None):
            with self.assertRaisesRegex(KEEP.KeepPageError, '滚动位移'):
                self.run_flow(page)
        self.assertEqual(page.clicks, [])
        self.assertEqual(page.selected, [False, False, True, True])

    def test_priority_failure_restores_initial_selection_then_supplements(self):
        page = Page()
        def modify(flow, _action):
            original = flow.toggle
            failed = [False]
            def toggle(entry, selected):
                if selected and not failed[0]:
                    failed[0] = True
                    raise KEEP.KeepPageError('模拟未生效')
                original(entry, selected)
            flow.toggle = toggle
        self.assertTrue(self.run_flow(page, ['new2', 'held1', 'new1', 'held2'], modify=modify)[0])
        self.assertEqual(page.selected, [True, False, True, True])

    def test_submit_is_not_repeated_when_next_page_cannot_be_confirmed(self):
        # 已离开上限页但下一页无法分类：不补点，交回入口；上限行仍在时才报错停止。
        page = Page(selected=(True, False, True, True))
        result, _flow = self.run_flow(page, modify=lambda _f, a: setattr(a, '_keep_after_submit_state', lambda *_: ('unknown', None)))
        self.assertTrue(result)
        self.assertEqual(page.clicks, [(360, 1158)])
        page = Page(selected=(True, False, True, True))
        def stay_on_rows(_flow, action):
            action._keep_after_submit_state = lambda *_: ('unknown', None)
            original = page.image
            def image():
                submitted, page.submitted = page.submitted, False
                try:
                    return original()
                finally:
                    page.submitted = submitted
            action._screencap = lambda _: image()
        with self.assertRaisesRegex(KEEP.KeepPageError, '不盲目补点'):
            self.run_flow(page, modify=stay_on_rows)
        self.assertEqual(page.clicks, [(360, 1158)])

    def test_long_transition_after_leaving_cap_waits_without_extra_clicks(self):
        # 实测 20261031：领取动画后场景过渡超过单步 8 秒，随后才出现行动页。
        page = Page(selected=(True, False, True, True))
        blank = np.full((1280, 720, 3), 230, np.uint8)
        for transition, expected in ((15.0, '下一可操作页面已稳定'), (60.0, '交回HIF入口识别')):
            with self.subTest(transition=transition):
                page.submitted, page.clicks = False, []
                page.selected = [True, False, True, True]
                submitted_at, logs = [], []
                def modify(_flow, action):
                    action._log_throttled = lambda message, *_: logs.append(message)
                    original = action._screencap
                    def capture(context):
                        if page.submitted:
                            return blank
                        return original(context)
                    action._screencap = capture
                    def state(*_):
                        now = KEEP.time.monotonic()
                        if not submitted_at:
                            submitted_at.append(now)
                        return ('page', None) if now - submitted_at[0] >= transition else ('unknown', None)
                    action._keep_after_submit_state = state
                self.assertTrue(self.run_flow(page, modify=modify)[0])
                self.assertEqual(page.clicks, [(360, 1158)])
                self.assertTrue(any(expected in message for message in logs), logs[-3:])

    def test_reward_animation_taps_several_times_before_confirming_next_page(self):
        page = Page(selected=(True, False, True, True))
        rewards = ['new1', 'new1', 'new2', 'new2']
        original_click = page.post_click
        def click(x, y):
            if (x, y) == (22, 22):
                page.clicks.append((x, y))
                rewards.pop(0)
                return SimpleNamespace(wait=lambda: None)
            return original_click(x, y)
        page.post_click = click
        def modify(_flow, action):
            action._keep_after_submit_state = lambda *_: ('reward', rewards[0]) if rewards else ('page', None)
        self.assertTrue(self.run_flow(page, modify=modify)[0])
        self.assertEqual(page.clicks, [(360, 1158)] + [(22, 22)] * 4)

    def test_second_cap_returns_to_entry_then_uses_a_fresh_flow(self):
        page = Page(selected=(True, False, True, True))
        original_click, stage, keep_count = page.post_click, ['cap1'], [0]
        def click(x, y):
            if y > 1100:
                keep_count[0] += 1
                stage[0] = 'reward' if keep_count[0] == 1 else 'page'
                return original_click(x, y)
            if (x, y) == (22, 22):
                page.clicks.append((x, y))
                stage[0], page.submitted = 'cap2', False
                page.selected = [False, False, True, True]
                page.names = ('second1', 'second2', 'held1', 'held2')
                return SimpleNamespace(wait=lambda: None)
            return original_click(x, y)
        page.post_click = click
        def modify(_flow, action):
            action._keep_after_submit_state = lambda *_: {'cap1': ('cap', None), 'cap2': ('cap', None),
                'reward': ('reward', 'first'), 'page': ('page', None)}[stage[0]]
        first_result, first = self.run_flow(page, modify=modify)
        self.assertTrue(first_result)
        self.assertEqual(stage[0], 'cap2')
        self.assertEqual(keep_count[0], 1)
        second_result, second = self.run_flow(page, modify=modify)
        self.assertTrue(second_result)
        self.assertIsNot(first, second)
        self.assertEqual(second.capacity, 3)
        self.assertEqual(page.selected, [True, False, True, True])
        self.assertEqual(keep_count[0], 2)

    def test_original_cap_not_closed_retries_with_a_bounded_budget(self):
        page = Page(selected=(True, False, True, True))
        def click(x, y):
            page.clicks.append((x, y))
            return SimpleNamespace(wait=lambda: None)
        page.post_click = click
        with self.assertRaisesRegex(KEEP.KeepPageError, '累计6次'):
            self.run_flow(page)
        self.assertEqual(page.clicks, [(360, 1158)] * KEEP.KeepDrinkFlow.MAX_KEEP_ATTEMPTS)

    def test_keep_missed_twice_then_recovers_without_touching_checkboxes(self):
        page = Page(selected=(True, False, True, True))
        original, misses = page.post_click, [2]
        def click(x, y):
            if y > 1100 and misses[0]:
                misses[0] -= 1
                page.clicks.append((x, y))
                return SimpleNamespace(wait=lambda: None)
            return original(x, y)
        page.post_click = click
        self.assertTrue(self.run_flow(page)[0])
        self.assertEqual(page.clicks, [(360, 1158)] * 3)
        self.assertEqual(page.selected, [True, False, True, True])

    def test_second_identical_cap_without_observed_exit_does_not_block_progress(self):
        page = Page(selected=(True, False, True, True))
        original, count = page.post_click, [0]
        def click(x, y):
            if y > 1100:
                count[0] += 1
                if count[0] == 1:
                    page.clicks.append((x, y))
                    # 第一个已接受，第二个画面完全相同，未采到退出帧。
                    return SimpleNamespace(wait=lambda: None)
            return original(x, y)
        page.post_click = click
        self.assertTrue(self.run_flow(page)[0])
        self.assertEqual(page.clicks, [(360, 1158)] * 2)

    def test_unobserved_second_cap_with_vacancy_reapplies_priority_before_click(self):
        page = Page(selected=(True, False, True, True))
        original, count = page.post_click, [0]
        def click(x, y):
            if y > 1100:
                count[0] += 1
                if count[0] == 1:
                    page.clicks.append((x, y))
                    page.selected = [False, False, True, True]
                    page.names = ('second1', 'second2', 'held1', 'held2')
                    return SimpleNamespace(wait=lambda: None)
            return original(x, y)
        page.post_click = click
        self.assertTrue(self.run_flow(page, ['second2', 'held1', 'held2', 'new1', 'new2'])[0])
        self.assertEqual(count[0], 1)
        self.assertTrue(self.run_flow(page, ['second2', 'held1', 'held2', 'new1', 'new2'])[0])
        self.assertEqual(count[0], 2)
        self.assertEqual(page.selected, [False, True, True, True])
        self.assertEqual(sum(y < 1100 for _, y in page.clicks), 1)

    def test_visibly_changed_cap_hands_back_to_entry_without_retrying_old_page(self):
        page = Page(selected=(True, False, True, True))
        image, click, changed = page.image, page.post_click, [False]
        def changed_image():
            frame = image()
            if changed[0]:
                frame[300:380, 170:600] = 20
            return frame
        def first_click(x, y):
            if y > 1100:
                page.clicks.append((x, y))
                changed[0] = True
                page.selected = [False, False, True, True]
                return SimpleNamespace(wait=lambda: None)
            return click(x, y)
        page.image, page.post_click = changed_image, first_click
        self.assertTrue(self.run_flow(page)[0])
        self.assertEqual(page.clicks, [(360, 1158)])
        self.assertFalse(page.submitted)
        # 入口创建新事务后，先补新页名额，再提交。
        page.image, page.post_click = image, click
        self.assertTrue(self.run_flow(page)[0])
        self.assertEqual(page.selected, [True, False, True, True])

    def test_delayed_acceptance_during_rescan_does_not_submit_again(self):
        page = Page(selected=(True, False, True, True))
        page.post_click = lambda x, y: (page.clicks.append((x, y)) or SimpleNamespace(wait=lambda: None))
        def modify(flow, _action):
            def scan():
                page.submitted = True
                raise KEEP.KeepPageError('重扫时原提交延迟生效')
            flow.scan = scan
        self.assertTrue(self.run_flow(page, modify=modify)[0])
        self.assertEqual(page.clicks, [(360, 1158)])

    def test_delayed_acceptance_while_waiting_to_retry_stops_the_retry(self):
        page = Page(selected=(True, False, True, True))
        page.post_click = lambda x, y: (page.clicks.append((x, y)) or SimpleNamespace(wait=lambda: None))
        def modify(flow, _action):
            original = flow.click_keep
            def click_keep():
                if flow.keep_clicks:
                    page.submitted = True
                original()
            flow.click_keep = click_keep
        self.assertTrue(self.run_flow(page, modify=modify)[0])
        self.assertEqual(page.clicks, [(360, 1158)])

    def test_uncertain_cap_classification_rechecks_instead_of_failing(self):
        page = Page(selected=(True, False, True, True))
        original, count = page.post_click, [0]
        def click(x, y):
            count[0] += 1
            if count[0] == 1:
                page.clicks.append((x, y))
                return SimpleNamespace(wait=lambda: None)
            return original(x, y)
        page.post_click = click
        def modify(_flow, action):
            action._keep_after_submit_state = lambda *_: ('page', None) if page.submitted else ('unknown', None)
        self.assertTrue(self.run_flow(page, modify=modify)[0])
        self.assertEqual(page.clicks, [(360, 1158)] * 2)

    def test_stuck_reward_skip_is_bounded(self):
        page = Page(selected=(True, False, True, True))
        original_click = page.post_click
        def click(x, y):
            if (x, y) == (22, 22):
                page.clicks.append((x, y))
                return SimpleNamespace(wait=lambda: None)
            return original_click(x, y)
        page.post_click = click
        with self.assertRaisesRegex(KEEP.KeepPageError, '跳过12次'):
            self.run_flow(page, modify=lambda _f, a: setattr(a, '_keep_after_submit_state', lambda *_: ('reward', 'new1')))
        self.assertEqual(page.clicks.count((22, 22)), 12)

    def test_reward_effect_text_is_not_classified_as_operable_page(self):
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        result = lambda text, box: SimpleNamespace(text=text, box=box)
        results = [result('レッスン終了時に削除される', [50, 970, 510, 28])]
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=True, filtered_results=results))
        self.assertEqual(action._keep_after_submit_state(context, None), ('unknown', None))
        results.extend([result('H.I.F本戦まで', [45, 60, 140, 25]),
                        result('初星スペシャル青汁', [272, 854, 277, 28])])
        self.assertEqual(action._keep_after_submit_state(context, None), ('reward', '初星スペシャル青汁'))
        results.pop()
        self.assertEqual(action._keep_after_submit_state(context, None), ('unknown', None))
        results[:] = [result('H.I.F本戦まで', [45, 60, 140, 25])]
        self.assertEqual(action._keep_after_submit_state(context, None), ('page', None))

    def test_consult_action_page_after_reward_is_recognized(self):
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        rows = [SimpleNamespace(text='行動を選択してください', box=[230, 780, 320, 28]),
                SimpleNamespace(text='イベント', box=[270, 1060, 150, 25]),
                SimpleNamespace(text='相談', box=[310, 1095, 70, 28])]
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=True, filtered_results=rows))
        self.assertEqual(action._keep_after_submit_state(context, None), ('page', None))
        # 领取横幅仍覆盖行动页时，必须先结束动画。
        rows.append(SimpleNamespace(text='初星水', box=[295, 854, 129, 28]))
        self.assertEqual(action._keep_after_submit_state(context, None), ('reward', '初星水'))
        rows[:] = [SimpleNamespace(text='先生に相談して', box=[170, 970, 350, 28])]
        self.assertEqual(action._keep_after_submit_state(context, None), ('unknown', None))

    def test_reward_name_tolerates_short_icon_prefix_but_not_effect_text(self):
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        results = [SimpleNamespace(text='', box=[235, 851, 255, 38])]
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=True, filtered_results=results))
        for prefix in ('', '団', '囗★'):
            results[0].text = prefix + '特製ハツボシエキス'
            self.assertEqual(action._keep_after_submit_state(context, None), ('reward', '特製ハツボシエキス'))
        for text in ('獲得した特製ハツボシエキス', '特製ハツボシエキスを獲得', '団特製ハツボシエキ'):
            results[0].text = text
            self.assertEqual(action._keep_after_submit_state(context, None), ('unknown', None))
        results[0].text = '団特製ハツボシエキス'
        results[0].box = [235, 230, 255, 38]
        self.assertEqual(action._keep_after_submit_state(context, None), ('unknown', None))

    def test_receive_prompt_precedes_drink_name_printed_on_bottle(self):
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        result = lambda text, box: SimpleNamespace(text=text, box=box)
        results = [result('受け取るPドリンクを選んでください。', [145, 613, 413, 28]),
                   result('初星水', [190, 876, 61, 38]),
                   result('受け取らない', [285, 993, 147, 25]),
                   result('受け取る', [298, 1076, 119, 35])]
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=True, filtered_results=results))
        self.assertEqual(action._keep_after_submit_state(context, None), ('page', None))
        results.pop()  # 过渡中按钮尚未出现，即使读到瓶身名字，也不能继续跳动画。
        self.assertEqual(action._keep_after_submit_state(context, None), ('unknown', None))
        results[:] = [result('初星水', [295, 854, 129, 28])]
        self.assertEqual(action._keep_after_submit_state(context, None), ('reward', '初星水'))

    def test_sp_effect_banner_and_connecting_from_failed_run(self):
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        rows = [SimpleNamespace(text='ダンスSPレッスン終了時、', box=[167, 465, 279, 25]),
                SimpleNamespace(text='ランダムなPドリンクを2つ獲得', box=[186, 501, 371, 25])]
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=True, filtered_results=rows))
        self.assertEqual(action._keep_after_submit_state(context, None), ('reward', 'SPレッスン追加飲料'))
        rows.append(SimpleNamespace(text='CONNECTING', box=[580, 1250, 125, 20]))
        self.assertEqual(action._keep_after_submit_state(context, None), ('connecting', None))
        rows[:] = [SimpleNamespace(text='ランダムなPドリンクを2つ獲得', box=[190, 970, 371, 25])]
        self.assertEqual(action._keep_after_submit_state(context, None), ('unknown', None))

    def test_connecting_waits_beyond_eight_seconds_without_clicking_and_is_bounded(self):
        for stuck in (False, True):
            page = Page(selected=(True, False, True, True))
            captures = [0]
            def modify(_flow, action):
                def state(*_):
                    captures[0] += 1
                    return ('connecting', None) if stuck or captures[0] < 60 else ('page', None)
                action._keep_after_submit_state = state
            if stuck:
                with self.assertRaises(KEEP.KeepPageError):
                    self.run_flow(page, modify=modify)
            else:
                result, _ = self.run_flow(page, modify=modify)
                self.assertTrue(result)
            self.assertEqual(page.clicks, [(360, 1158)])
            self.assertLess(captures[0], 155)


class CommonAndDrinksContractTest(unittest.TestCase):
    def setUp(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def tearDown(self):
        COMMON.clear_task_strategy_snapshot()
        PRODUCE._hif_recovery.reset(None)

    def test_keep_button_enabled_rejects_cool_white_and_light_gray_uint8_underflow(self):
        fn = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto._keep_button_enabled
        # 冷白/浅灰像素在 uint8 下 (r - b) 会下溢成 >160，必须用 int16 判定为禁用。
        for bgr, expected in (
            ((230, 228, 225), False),
            ((255, 250, 240), False),
            ((255, 255, 255), False),
            ((180, 180, 180), False),
            ((0, 130, 255), True),
            ((40, 140, 235), True),
        ):
            with self.subTest(bgr=bgr):
                frame = np.full((1280, 720, 3), 240, np.uint8)
                frame[1125:1185, 260:345] = bgr
                self.assertIs(fn(frame), expected)

        # 非 720x1280 的 9:16 帧经 normalized_image 归一化后同样正确判别。
        with patch.object(COMMON, "cv2", cv2):
            hi_cool = np.full((1920, 1080, 3), (230, 228, 225), np.uint8)
            self.assertFalse(fn(hi_cool))
            hi_orange = np.full((1920, 1080, 3), 240, np.uint8)
            hi_orange[int(1125 * 1.5):int(1185 * 1.5), int(260 * 1.5):int(345 * 1.5)] = (0, 130, 255)
            self.assertTrue(fn(hi_orange))

        self.assertFalse(fn(None))
        self.assertFalse(fn(np.full((720, 1280, 3), (0, 130, 255), np.uint8)))

    def test_stop_inventory_flow_does_not_call_post_stop_and_preserves_error_log(self):
        action = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        post_stop = Mock(side_effect=AssertionError("不得在 _stop_inventory_flow 中调用 post_stop()"))
        errors = []
        fake_logger = SimpleNamespace(
            debug=lambda *_a, **_k: None,
            info=lambda *_a, **_k: None,
            warning=lambda *_a, **_k: None,
            error=lambda msg: errors.append(msg),
        )
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, post_stop=post_stop))
        action._run_receive = lambda ctx, _argv: action._stop_inventory_flow(ctx, "HIF满栏换饮料: 持有饮料详情未关闭，停止")

        with hif_patch("_hif_timeout", return_value=False), hif_patch("logger", fake_logger):
            self.assertFalse(action.run(context, None))
        post_stop.assert_not_called()
        self.assertTrue(any("持有饮料详情未关闭" in msg for msg in errors), errors)

    def test_inventory_stop_passes_popup_still_there_guard(self):
        popup_rows = [
            SimpleNamespace(text="キャンセル", box=[166, 1144, 145, 30]),
            SimpleNamespace(text="捨てる", box=[572, 923, 66, 30]),
        ]
        for case in ("make_room", "discard_detail"):
            with self.subTest(case=case):
                action = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
                context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
                action._inventory_popup_results = lambda _ctx, img: popup_rows if img == "popup" else []
                captured_kwargs = {}

                def fake_timeout(*_args, **kwargs):
                    captured_kwargs.update(kwargs)
                    return False

                with hif_patch("_hif_timeout", side_effect=fake_timeout):
                    if case == "make_room":
                        action._inventory_detail = lambda *_a: {"name": "初星水", "discard": [572, 923, 66, 30]}
                        action._cancel_inventory_detail = lambda *_a: False
                        with self.assertRaises(PRODUCE.HifDrinkFlowError):
                            action._make_inventory_room(context, "初星湯", ["初星湯"])
                    else:
                        action._inventory_detail = lambda *_a: None
                        with self.assertRaises(PRODUCE.HifDrinkFlowError):
                            action._discard_inventory_drink(context, (62, 1210), "初星水")

                still_there = captured_kwargs.get("still_there")
                self.assertTrue(callable(still_there))
                self.assertTrue(still_there("popup"))
                self.assertFalse(still_there("receive_page"))

    def test_v2_both_battles_disabled_drinks_treated_as_disabled_in_supply_shop_and_keep(self):
        cat = strategy_v2.load_catalog()
        doc = strategy_v2.blank_strategy_v2()
        prof = doc["professions"]["集中"]
        prof["schedule"]["custom_shop"]["keep_drink_by_priority"] = True
        prof["drinks"]["preferred_drink_ids"] = [28, 14, 12]
        prof["drinks"]["keep_drink_ids"] = [28, 14, 12]
        prof["drinks"]["shop_buy_drink_ids"] = [28, 14, 12]
        prof["drinks"]["disabled_drink_ids"] = [19]
        prof["drinks"]["battle_rules"] = [
            {
                "id": "both-off-14",
                "drink_id": 14,
                "trigger": "remaining_turn",
                "turn": 4,
                "first_battle_enabled": False,
                "second_battle_enabled": False,
            },
            {
                "id": "partial-off-12-a",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 4,
                "first_battle_enabled": False,
                "second_battle_enabled": False,
            },
            {
                "id": "partial-off-12-b",
                "drink_id": 12,
                "trigger": "remaining_turn",
                "turn": 2,
                "first_battle_enabled": False,
                "second_battle_enabled": True,
            },
        ]
        name_28, name_14, name_12, name_19 = (cat.drink_name(i) for i in (28, 14, 12, 19))
        context = SimpleNamespace(
            get_node_data=lambda _name: None,
            tasker=SimpleNamespace(stopping=False),
        )
        with tempfile.TemporaryDirectory() as tmp:
            v2_path = Path(tmp) / "strategy_v2.json"
            v2_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            with hif_patch("STRATEGY_V2_CONFIG_PATH", str(v2_path)):
                self.assertEqual(PRODUCE._hif_drink_priority_names(context), [name_28, name_12])
                self.assertEqual(PRODUCE._hif_drink_priority_names(context, purchase_only=True), [name_28, name_12])
                disabled = PRODUCE._hif_drink_priority_names(context, disabled_only=True)
                self.assertIn(name_19, disabled)
                self.assertIn(name_14, disabled)
                self.assertNotIn(name_12, disabled)
                self.assertEqual(
                    PRODUCE._hif_drink_priority_names(context, purchase_only=True, include_disabled=True),
                    [name_28, name_14, name_12],
                )

                keep_action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
                keep_action._screencap = lambda _ctx: object()
                keep_action._window_open = lambda *_a: True
                with patch("extensions.hif.drink_keep.KeepDrinkFlow") as flow_cls:
                    flow_cls.return_value.run.return_value = True
                    self.assertTrue(keep_action.run(context, None))
                passed_priority = flow_cls.call_args.args[2]
                passed_disabled = flow_cls.call_args.args[3]
                self.assertEqual(passed_priority, [name_28, name_12])
                self.assertIn(name_14, passed_disabled)
                self.assertIn(name_19, passed_disabled)
                self.assertNotIn(name_12, passed_disabled)

                # 满栏换饮料保护集合不再保护双战全关饮料（即使 shop_buy_drink_ids 仍残留该 ID）。
                receive_action = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
                held_iter = iter([name_14, name_28, name_12, name_28])
                discarded = []
                receive_action._inventory_detail = lambda *_a: {"name": next(held_iter)}
                receive_action._cancel_inventory_detail = lambda *_a: True
                receive_action._discard_inventory_drink = lambda _c, _pos, name: discarded.append(name) or True
                self.assertTrue(
                    receive_action._make_inventory_room(context, name_28, [name_28, name_12], [name_19, name_14])
                )
                self.assertEqual(discarded, [name_14])

    def test_receive_cap_banner_marks_bar_full_and_inventory_detail_avoids_instantiation(self):
        action = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        declined = []

        def run_reco(_name, _img, pipeline_override):
            expected = pipeline_override["ProduceHIF__ProduceRecognitionScore"]["expected"]
            if expected == action.RECEIVE_CAP_BANNER_EXPECTED:
                return SimpleNamespace(hit=True, filtered_results=[])
            return SimpleNamespace(hit=False, filtered_results=[])

        context = SimpleNamespace(
            run_recognition=run_reco,
            get_node_data=lambda _n: None,
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
                ),
            ),
        )
        action._wait_for_bar_stable = lambda _ctx, img: (img, 3)

        def fake_select(*_a):
            action._supply_fallback_pos = action.SUPPLY_DRINK_SLOTS[0]
            return None

        action._select_priority_supply_drink = fake_select
        action._try_decline = lambda _ctx: declined.append(True) or True
        with hif_patch("_hif_drink_priority_names", side_effect=[["初星湯"], []]):
            self.assertTrue(action.run(context, None))
        self.assertEqual(declined, [True])

        # _inventory_detail 应直接类调用 _battle_drink_identity_from_results，不得实例化 ProduceCardsAuto。
        detail_rows = [
            SimpleNamespace(text="Pドリンク詳細", box=[53, 841, 100, 30]),
            SimpleNamespace(text="初星水", box=[191, 927, 200, 30]),
            SimpleNamespace(text="捨てる", box=[572, 923, 66, 30]),
            SimpleNamespace(text="キャンセル", box=[166, 1144, 145, 30]),
        ]
        detail_action = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        detail_action._click = lambda *_a, **_k: None
        detail_action._inventory_popup_results = lambda *_a: detail_rows
        with patch.object(
            PRODUCE.ProduceHIF__ProduceCardsAuto, "__init__", side_effect=AssertionError("不应实例化 ProduceCardsAuto")
        ), patch.object(COMMON.time, "sleep", return_value=None):
            detail = detail_action._inventory_detail(context, (62, 1210))
        self.assertEqual(detail["name"], "初星水")

    def test_task_stamina_max_and_battle_session_isolation_and_cleanup(self):
        # task_id=None（无作用域）时读返 None、写/清均为空操作。
        self.assertFalse(COMMON.record_task_stamina_max(40))
        self.assertIsNone(COMMON.get_task_stamina_max())
        COMMON.save_task_battle_session({"battle_number": 1})
        self.assertIsNone(COMMON.get_task_battle_session())

        # 参数合法性校验（仅允许 1..999 整数）。
        for bad in (0, -1, 1000, True, False, None, "abc", 40.5, float("nan")):
            with self.subTest(bad=bad):
                self.assertFalse(COMMON.record_task_stamina_max(bad, task_id=101))
        self.assertTrue(COMMON.record_task_stamina_max(1, task_id=101))
        self.assertEqual(COMMON.get_task_stamina_max(task_id=101), 1)
        self.assertTrue(COMMON.record_task_stamina_max(999, task_id=101))
        self.assertEqual(COMMON.get_task_stamina_max(task_id=101), 999)

        # 跨 task_id 与 base_dir 隔离，并验证 _CURRENT_TASK_ID 作用域与 None 内层隔离。
        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            with COMMON.task_strategy_scope(201):
                self.assertTrue(COMMON.record_task_stamina_max(42))
                raw_state = {"battle_number": 2, "drink_used_counts": {"初星湯": 1}}
                COMMON.save_task_battle_session(raw_state)
                raw_state["battle_number"] = 99
                raw_state["drink_used_counts"]["初星湯"] = 99
                loaded = COMMON.get_task_battle_session()
                self.assertEqual(loaded, {"battle_number": 2, "drink_used_counts": {"初星湯": 1}})
                loaded["drink_used_counts"]["初星湯"] = 77
                self.assertEqual(COMMON.get_task_battle_session()["drink_used_counts"]["初星湯"], 1)

                with COMMON.task_strategy_scope(None):
                    self.assertIsNone(COMMON.get_task_stamina_max())
                    self.assertFalse(COMMON.record_task_stamina_max(88))
                    self.assertIsNone(COMMON.get_task_battle_session())
                    COMMON.save_task_battle_session({"battle_number": 9})
                self.assertEqual(COMMON.get_task_stamina_max(), 42)
                self.assertEqual(COMMON.get_task_battle_session()["battle_number"], 2)

            self.assertTrue(COMMON.record_task_stamina_max(55, task_id=202))
            self.assertTrue(COMMON.record_task_stamina_max(60, task_id=201, base_dir=dir_a))
            self.assertTrue(COMMON.record_task_stamina_max(70, task_id=201, base_dir=dir_b))
            COMMON.save_task_battle_session({"battle_number": 1}, task_id=202)
            COMMON.save_task_battle_session({"battle_number": 1}, task_id=201, base_dir=dir_a)

            self.assertEqual(COMMON.get_task_stamina_max(task_id=201, base_dir=dir_a), 60)
            self.assertEqual(COMMON.get_task_stamina_max(task_id=201, base_dir=dir_b), 70)
            # clear_task_stamina_max / clear_task_battle_session 支持位置与关键字传 task_id，None 清全表。
            COMMON.clear_task_stamina_max(201, base_dir=dir_a)
            self.assertIsNone(COMMON.get_task_stamina_max(task_id=201, base_dir=dir_a))
            self.assertEqual(COMMON.get_task_stamina_max(task_id=201, base_dir=dir_b), 70)
            COMMON.clear_task_battle_session(201, base_dir=dir_a)
            self.assertIsNone(COMMON.get_task_battle_session(task_id=201, base_dir=dir_a))
            self.assertEqual(COMMON.get_task_battle_session(task_id=201)["battle_number"], 2)

            # clear_task_strategy_snapshot 联动按 task_id 与全量清理。
            COMMON.clear_task_strategy_snapshot(task_id=201)
            self.assertIsNone(COMMON.get_task_stamina_max(task_id=201))
            self.assertIsNone(COMMON.get_task_stamina_max(task_id=201, base_dir=dir_b))
            self.assertIsNone(COMMON.get_task_battle_session(task_id=201))
            self.assertIsNone(COMMON.get_task_battle_session(task_id=201, base_dir=dir_a))
            self.assertEqual(COMMON.get_task_stamina_max(task_id=202), 55)
            self.assertEqual(COMMON.get_task_battle_session(task_id=202), {"battle_number": 1})

            COMMON.clear_task_stamina_max()
            COMMON.clear_task_battle_session()
            self.assertIsNone(COMMON.get_task_stamina_max(task_id=202))
            self.assertIsNone(COMMON.get_task_battle_session(task_id=202))

            self.assertTrue(COMMON.record_task_stamina_max(66, task_id=203))
            COMMON.save_task_battle_session({"battle_number": 2}, task_id=203)
            COMMON.clear_task_strategy_snapshot()
            self.assertIsNone(COMMON.get_task_stamina_max(task_id=203))
            self.assertIsNone(COMMON.get_task_battle_session(task_id=203))

    def test_save_debug_png_unicode_path_fifo_and_failure_safety(self):
        img = np.full((32, 48, 3), (10, 120, 240), np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            unicode_dir = Path(tmp) / "中文路径_测试" / "调试图"
            first = unicode_dir / "截图_01.png"
            with patch.object(COMMON, "cv2", cv2):
                self.assertTrue(COMMON.save_debug_png(first, img, max_files=3))
                self.assertTrue(first.is_file())
                decoded = cv2.imdecode(np.frombuffer(first.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
                self.assertIsNotNone(decoded)
                self.assertEqual(decoded.shape, img.shape)

                # 同目录非 PNG 文件不受影响；按 mtime FIFO 仅保留最新 3 个 PNG。
                marker = unicode_dir / "readme.txt"
                marker.write_text("keep", encoding="utf-8")
                files = [first]
                os.utime(first, (1000, 1000))
                for idx in range(2, 6):
                    path = unicode_dir / f"截图_0{idx}.png"
                    self.assertTrue(COMMON.save_debug_png(path, img, max_files=3))
                    os.utime(path, (1000 + idx * 10, 1000 + idx * 10))
                    files.append(path)
                # 再写入第 6 张，确认最旧文件被裁掉且仅剩 3 张 PNG。
                sixth = unicode_dir / "截图_06.png"
                self.assertTrue(COMMON.save_debug_png(sixth, img, max_files=3))
                remaining_pngs = sorted(p.name for p in unicode_dir.glob("*.png"))
                self.assertEqual(len(remaining_pngs), 3)
                self.assertIn("截图_06.png", remaining_pngs)
                self.assertNotIn("截图_01.png", remaining_pngs)
                self.assertTrue(marker.is_file())

            # cv2 缺失或编码失败时安全返回 False，不抛异常。
            missing_target = Path(tmp) / "未创建目录" / "fail.png"
            with patch.object(COMMON, "cv2", None):
                self.assertFalse(COMMON.save_debug_png(missing_target, img))
            self.assertFalse(missing_target.exists())
            broken_cv2 = SimpleNamespace(imencode=lambda *_a: (False, None))
            with patch.object(COMMON, "cv2", broken_cv2):
                self.assertFalse(COMMON.save_debug_png(missing_target, img))

            # _hif_failure 也经 save_debug_png 落盘，兼容中文 BASE_DIR。
            unicode_base = Path(tmp) / "根目录_中文"
            ctx = SimpleNamespace(
                tasker=SimpleNamespace(
                    stopping=False,
                    controller=SimpleNamespace(
                        post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: img))
                    ),
                )
            )
            with patch.object(COMMON, "cv2", cv2), hif_patch("BASE_DIR", str(unicode_base)):
                self.assertFalse(COMMON._hif_failure(ctx, "Node", "stage", "reason"))
            saved_failures = list((unicode_base / "debug" / "custom" / "hif_recovery_failures").glob("*.png"))
            self.assertEqual(len(saved_failures), 1)

    def test_battle_fatal_error_and_screencap_wall_clock_retry_limit(self):
        self.assertTrue(issubclass(COMMON.HifBattleFatalError, COMMON.HifDrinkFlowError))
        clock = [0.0]

        def retry_forever(_ctx, _img):
            clock[0] += 4.0
            return True

        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: "network"))
                ),
            )
        )
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                hif_patch("_hif_retry_network", side_effect=retry_forever):
            with self.assertRaises(COMMON.HifBattleFatalError):
                COMMON._hif_nonbattle_screencap(context, max_retry_seconds=10.0)
        self.assertGreaterEqual(PRODUCE._hif_recovery.paused, 10.0)

        # 最后一次重试后若恰好恢复，必须正常返回恢复画面而不误抛异常。
        PRODUCE._hif_recovery.reset(None)
        clock[0] = 0.0
        frames = iter(["network", "network", "network", "normal"])
        context_recover = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: next(frames)))
                ),
            )
        )

        def retry_if_network(_ctx, img):
            if img != "network":
                return False
            clock[0] += 4.0
            return True

        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                hif_patch("_hif_retry_network", side_effect=retry_if_network):
            self.assertEqual(COMMON._hif_nonbattle_screencap(context_recover, max_retry_seconds=10.0), "normal")

        # 重试途中收到停止请求时直接返回，不误抛 HifBattleFatalError。
        PRODUCE._hif_recovery.reset(None)
        clock[0] = 0.0
        stop_ctx = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: "network"))
                ),
            )
        )

        def retry_then_stop(ctx, _img):
            clock[0] += 15.0
            ctx.tasker.stopping = True
            return True

        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                hif_patch("_hif_retry_network", side_effect=retry_then_stop):
            self.assertEqual(COMMON._hif_nonbattle_screencap(stop_ctx, max_retry_seconds=10.0), "network")


if __name__ == '__main__':
    unittest.main()
