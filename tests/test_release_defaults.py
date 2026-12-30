import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from extensions.hif import strategy_v2
from hif_app import assets_root, initialize_defaults, lang_root, resource_root, tasks_root


class PublicDefaultsTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'temp').mkdir(exist_ok=True)

    def test_strategy_v2_is_sole_public_default_and_concentration_only(self):
        defaults_dir = ROOT / 'extensions/hif/defaults'
        self.assertEqual(sorted(p.name for p in defaults_dir.glob('*.json')), ['strategy_v2.json'])
        data = json.loads((defaults_dir / 'strategy_v2.json').read_text(encoding='utf-8'))
        self.assertEqual(strategy_v2.validate_strategy_v2(data), [])
        self.assertEqual(tuple(data['professions'].keys()), strategy_v2.PROFESSIONS)

        conc = data['professions']['集中']
        self.assertTrue(conc['battle']['priority_card_ids'])
        self.assertTrue(conc['drinks']['preferred_drink_ids'])
        self.assertEqual(
            conc['battle']['card_rules'],
            [
                {
                    'card_id': 163,
                    'gate': False,
                    'priority_boost': 20,
                    'priority_override': None,
                    'max_uses_per_battle': None,
                    'hand_contains_card_ids': [762],
                    'conditions': [{'metric': 'buff:good_condition', 'op': '>', 'value': 3}],
                }
            ],
        )
        self.assertEqual(
            conc['battle']['play_sequences'][0]['pull_source'],
            {
                'drink_ids': [22],
                'conditions': [
                    {'metric': 'buff:good_condition', 'op': '>', 'value': 3},
                    {'metric': 'hand_card_count', 'op': '<=', 'value': 4},
                    {'metric': 'remaining_card_uses', 'op': '>=', 'value': 1},
                ],
                'make_hand_room': True,
            },
        )
        self.assertEqual(
            strategy_v2.extract_required_hud_metrics(data),
            {'buff:good_condition', 'hand_card_count', 'remaining_card_uses'},
        )
        self.assertEqual(strategy_v2.normalize_strategy_v2(data), data)
        for profession in strategy_v2.PROFESSIONS:
            if profession == '集中':
                continue
            self.assertEqual(data['professions'][profession], strategy_v2.blank_profession_strategy(profession), profession)

    def test_initialize_defaults_installs_v2_and_preserves_existing_file(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            root = Path(directory)
            defaults_dir = root / 'extensions/hif/defaults'
            defaults_dir.mkdir(parents=True)
            public_default = strategy_v2.blank_strategy_v2()
            (defaults_dir / 'strategy_v2.json').write_text(json.dumps(public_default), encoding='utf-8')

            first = initialize_defaults(root)
            self.assertEqual(first['status'], 'initialized')
            personal = root / 'config/hif/strategy_v2.json'
            self.assertTrue(personal.is_file())
            self.assertEqual(json.loads(personal.read_text(encoding='utf-8')), public_default)

            custom = strategy_v2.blank_strategy_v2()
            custom['professions']['集中']['battle']['unknown_priority'] = 99.0
            personal.write_text(json.dumps(custom), encoding='utf-8')
            second = initialize_defaults(root)
            self.assertEqual(second['status'], 'existing')
            self.assertEqual(json.loads(personal.read_text(encoding='utf-8')), custom)

    def test_initialize_defaults_auto_archives_legacy_v1_files(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            root = Path(directory)
            config_dir = root / 'config/hif'
            config_dir.mkdir(parents=True)
            legacy_payloads = {
                'cards_priority.json': '{"priority_profiles": {"集中": []}}\n',
                'hif_drink_profiles.json': '{"profiles": {"集中": []}}\n',
                'hif_custom_card_selection.json': '{"profiles": {"集中": {}}}\n',
            }
            for name, payload in legacy_payloads.items():
                (config_dir / name).write_text(payload, encoding='utf-8')

            result = initialize_defaults(root)
            self.assertEqual(result['status'], 'archived_and_initialized')
            self.assertTrue(result['archived'])
            self.assertTrue((config_dir / 'strategy_v2.json').is_file())
            marker = json.loads((config_dir / '.legacy_v1_archived.json').read_text(encoding='utf-8'))
            self.assertEqual(sorted(marker['legacy_files']), sorted(legacy_payloads))
            archive_dir = Path(marker['archive_dir'])
            for name, payload in legacy_payloads.items():
                self.assertFalse((config_dir / name).exists())
                self.assertEqual((archive_dir / name).read_text(encoding='utf-8'), payload)

    def test_safe_first_run_and_slimmed_task_options(self):
        doc = json.loads((tasks_root(ROOT) / 'produce_hif.json').read_text(encoding='utf-8'))
        task_options = doc['task'][0]['option']
        options = doc['option']
        for key, expected in {
            '角色职业': '集中',
            '使用体力药': 'No',
            '跳过准备阶段': 'No',
            '选拔回忆': '不更换',
            '本战2败退处理': '停止任务',
            'SKIP本战1': 'No',
            'SKIP本战2': 'No',
            '本战1再挑战': 'No',
        }.items():
            self.assertEqual(options['HIF.' + key]['default_case'], expected)

        count_opt = options['HIF.培育次数']
        self.assertEqual(count_opt['type'], 'input')
        self.assertEqual(count_opt['label'], '$培育次数')
        self.assertEqual(count_opt['description'], '$培育次数说明')
        self.assertEqual(count_opt['pipeline_override'], {})
        self.assertEqual(len(count_opt['inputs']), 1)
        count_input = count_opt['inputs'][0]
        self.assertEqual(count_input['name'], 'produce_times')
        self.assertEqual(count_input['default'], '1')
        self.assertEqual(count_input['pipeline_type'], 'string')
        self.assertEqual(count_input['verify'], r'^(?:[1-9]\d{0,2}|∞)$')
        self.assertNotIn('HIF.手动输入培育次数', options)
        self.assertNotIn('HIF.手动输入培育次数', task_options)

        # 职业强绑定选项、重复策略面板占位项及已合并至全局「启用保存截图 (用于调试)」的 HIF Debug 均不再暴露于任务栏
        for migrated in (
            'HIF.HIF Debug',
            'HIF.第1次授业属性', 'HIF.第1次授业卡类别', 'HIF.第2次授业属性', 'HIF.第2次授业卡类别',
            'HIF.SP第一优先级', 'HIF.SP第二优先级', 'HIF.第3天行动', 'HIF.第6天行动',
            'HIF.老师活动', 'HIF.授业再抽选', 'HIF.支给再抽选', 'HIF.所持上限页按优先级保留',
            'HIF.相谈购买饮料', 'HIF.自定义卡后购买饮料', 'HIF.HIF中场休息回血', 'HIF.HIF技能卡定制',
            'HIF.第二次授业：优先换出首次换入卡', 'HIF.第二次授业：相谈删除本次换入卡',
            'HIF.HIF优先获取卡配置', 'HIF.HIF授业优先换出卡配置', 'HIF.HIF饮料配置', 'HIF.HIF自定义卡配置',
        ):
            self.assertNotIn(migrated, task_options)
            self.assertNotIn(migrated, options)
        self.assertEqual(len(task_options), 12)

    def test_slimmed_hif_pipeline_placeholders_and_zh_cn_lang(self):
        hif_pipe = json.loads((resource_root(ROOT) / 'base/pipeline/HIF.json').read_text(encoding='utf-8'))
        for removed in (
            'ProduceHIF__ProduceHIFIntervalHeal',
            'ProduceHIF__ProduceHIFCardCustomEnabled',
            'ProduceHIF__ProduceHIFLesson1AttrFlag',
            'ProduceHIF__ProduceHIFLesson2AttrFlag',
            'ProduceHIF__ProduceHIFLesson1CategoryFlag',
            'ProduceHIF__ProduceHIFLesson2CategoryFlag',
            'ProduceHIF__ProduceHIFSPFirstDa',
            'ProduceHIF__ProduceHIFSPFirstVo',
            'ProduceHIF__ProduceHIFSPFirstVi',
            'ProduceHIF__ProduceHIFSPSecondDa',
            'ProduceHIF__ProduceHIFSPSecondVo',
            'ProduceHIF__ProduceHIFSPSecondVi',
            'ProduceHIF__ProduceHIFDay3Rest',
            'ProduceHIF__ProduceHIFDay3Supply',
            'ProduceHIF__ProduceHIFDay6Rest',
            'ProduceHIF__ProduceHIFDay6Consult',
            'ProduceHIF__ProduceHIFConsultBuyDrink',
            'ProduceHIF__ProduceHIFCustomEndBuyDrink',
            'ProduceHIF__ProduceHIFSecondSwapPreferFirstAcquiredCardOut',
            'ProduceHIF__ProduceHIFSecondSwapConsultDeleteAcquiredCard',
            'ProduceHIF__ProduceHIFTeacherEvent',
            'ProduceHIF__ProduceHIFLessonRedraw',
            'ProduceHIF__ProduceHIFSupplyRedraw',
            'ProduceHIF__ProduceHIFKeepDrinkPriority',
        ):
            self.assertNotIn(removed, hif_pipe)
        for kept in (
            'ProduceHIF__ProduceHIFProfessionFlag',
            'ProduceHIF__ProduceHIFBattle1Skip',
            'ProduceHIF__ProduceHIFBattle2Skip',
            'ProduceHIF__ProduceHIFDebug',
            'ProduceHIF__ProduceHIFRecallSwapModeFlag',
            'ProduceHIF__ProduceHIFFinalDefeatPolicyFlag',
            'ProduceHIF__ProduceRoundProgress',
        ):
            self.assertIn(kept, hif_pipe)
        self.assertNotIn('max_hit', hif_pipe['ProduceHIF__ProduceLoop'])
        debug_node = hif_pipe['ProduceHIF__ProduceHIFDebug']
        self.assertIs(debug_node['enabled'], False)
        self.assertEqual(debug_node['recognition']['type'], 'DirectHit')
        self.assertEqual(debug_node['action']['type'], 'DoNothing')
        self.assertTrue(hif_pipe['ProduceHIF__ProduceHIFSupplyCardFlag']['enabled'])
        self.assertTrue(hif_pipe['ProduceHIF__ProduceHIFConsultShopFlag']['enabled'])

        interface = json.loads((assets_root(ROOT) / 'interface.json').read_text(encoding='utf-8'))
        self.assertEqual(interface.get('languages'), {'zh-CN': './lang/zh-CN.json'})
        self.assertFalse((lang_root(ROOT) / 'zh-Hant.json').exists())
        self.assertEqual(sorted(p.name for p in lang_root(ROOT).glob('*.json')), ['zh-CN.json'])

        zh_cn = json.loads((lang_root(ROOT) / 'zh-CN.json').read_text(encoding='utf-8'))
        self.assertNotIn('HIF培育', zh_cn)
        self.assertNotIn('HIF培育说明', zh_cn)
        self.assertEqual(zh_cn['HIF本战'], 'HIF本战')
        self.assertIn('HIF本战', zh_cn['HIF本战说明'])
        self.assertIn('HIF 策略', zh_cn['HIF本战说明'])
        self.assertIn('HIF 战绩', zh_cn['HIF本战说明'])
        for internal_token in ('heal_reserve', 'drink_reserve', 'Schema v2', 'strategy_v2.json', 'run_history.jsonl'):
            self.assertNotIn(internal_token, zh_cn['HIF本战说明'])
        self.assertNotIn('Debug 诊断开关', zh_cn['HIF本战说明'])
        self.assertNotIn('开启 Debug 可保存', zh_cn['HIF本战说明'])
        self.assertNotIn('所持上限页按优先级保留', zh_cn)
        self.assertNotIn('所持上限页按优先级保留说明', zh_cn)
        for removed_lang_key in ('手动输入次数', '手动输入培育次数', '手动输入培育次数输入框说明'):
            self.assertNotIn(removed_lang_key, zh_cn)
        self.assertIn('1～999', zh_cn['培育次数说明'])
        self.assertIn('∞', zh_cn['培育次数说明'])
        self.assertIn('-1', zh_cn['培育次数说明'])

    def test_public_instance_contains_only_hif_and_no_connection(self):
        root = ROOT / 'extensions/hif/first-run'
        instance = json.loads((root / 'config/instances/hif.json').read_text(encoding='utf-8'))
        self.assertEqual(instance['InstanceName'], '一键培育')
        self.assertEqual(instance['CurrentTasks'], ['HIF本战<|||>ProduceHIF'])
        self.assertEqual([task['entry'] for task in instance['TaskItems']], ['ProduceHIF'])
        self.assertEqual(instance['TaskItems'][0]['name'], 'HIF本战')
        self.assertEqual(instance['TaskItems'][0]['label'], '$HIF本战')
        self.assertEqual(instance['TaskItems'][0]['doc'], ['$HIF本战说明'])
        self.assertFalse(any('Device' in key or 'Preset' in key for key in instance))

        task_def = json.loads((tasks_root(ROOT) / 'produce_hif.json').read_text(encoding='utf-8'))['task'][0]
        self.assertEqual(task_def['name'], 'HIF本战')
        self.assertEqual(task_def['label'], '$HIF本战')
        self.assertEqual(task_def['doc'], '$HIF本战说明')
        instance_options = [opt['name'] for opt in instance['TaskItems'][0]['option']]
        self.assertEqual(instance_options, task_def['option'])
        count_instance_opt = next(opt for opt in instance['TaskItems'][0]['option'] if opt['name'] == 'HIF.培育次数')
        self.assertEqual(count_instance_opt, {'name': 'HIF.培育次数', 'data': {'produce_times': '1'}})
        self.assertNotIn('index', count_instance_opt)
        self.assertNotIn('HIF.HIF Debug', instance_options)
        self.assertEqual(len(instance_options), 12)
        self.assertEqual(instance['TaskItems'][0]['pipeline_override'], task_def['pipeline_override'])

        ui = json.loads((root / 'config/config.json').read_text(encoding='utf-8'))
        self.assertFalse(any('Position' in key for key in ui))
        layout = json.loads((root / 'resource/mfa_layout.json').read_text(encoding='utf-8'))
        occupied = set()
        for name in ('settings', 'task_list', 'task_desc', 'live_view', 'log'):
            card = layout[name]
            for row in range(card['row'], card['row'] + card['row_span']):
                for col in range(card['col'], card['col'] + card['col_span']):
                    self.assertNotIn((row, col), occupied, name)
                    self.assertLess(row, layout['rows'])
                    self.assertLess(col, layout['columns'])
                    occupied.add((row, col))


if __name__ == '__main__':
    unittest.main()
