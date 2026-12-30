import sys
import json
import hashlib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import sync_hif_catalog as catalog_sync  # noqa: E402

CATALOG = ROOT / 'extensions/hif/catalog'
ICONS = catalog_sync.resolve_hif_image_dir(ROOT, 'hif_card_icons')
DRINK_ICONS = catalog_sync.resolve_hif_image_dir(ROOT, 'hif_drink_icons')
PENDING_ICON_IDS = set()


def load(name):
    return json.loads((CATALOG / name).read_text(encoding='utf-8'))


class CardCatalogTests(unittest.TestCase):
    def test_shared_catalogs_and_icons_stay_in_sync(self):
        target = load('hif_target_card_catalog.json')
        priority = load('hif_priority_card_catalog.json')
        images = load('hif_priority_card_images.json')
        sources = load('hif_card_icon_sources.json')['icons']
        self.assertEqual(len({card['id'] for card in target}), len(target))
        self.assertEqual(len({card['name'] for card in target}), len(target))
        self.assertEqual({card['name'] for card in target} | {'眠気'}, set(priority))
        pending_names = {card['name'] for card in target if card['id'] in PENDING_ICON_IDS}
        self.assertEqual(len(pending_names), len(PENDING_ICON_IDS))
        self.assertTrue(set(images) <= set(priority))
        self.assertEqual(set(priority) - set(images), pending_names)
        self.assertEqual(len(set(images.values())), len(images))
        self.assertEqual({str(card_id) for card_id in images.values()}, set(sources))
        for card in target:
            if card['id'] in PENDING_ICON_IDS:
                self.assertNotIn(card['name'], images)
                self.assertNotIn(str(card['id']), sources)
            else:
                self.assertEqual(images[card['name']], card['id'])
        for card_id, source in sources.items():
            with self.subTest(card_id=card_id):
                self.assertIn(source['source'], (f'{card_id}.webp', f'{card_id}_8.webp'))
                self.assertEqual(hashlib.sha256((ICONS / f'{card_id}.webp').read_bytes()).hexdigest(), source['sha256'])

    def test_roar_and_garakuta_road_cards_use_full_name_ocr(self):
        cards = {card['id']: card for card in load('hif_target_card_catalog.json')}
        priority = load('hif_priority_card_catalog.json')
        expected = {
            910: ('獲物はあなた+', 'SSR', 'sense', 'active', 'pIdol', True),
            912: ('結果としての今+', 'SSR', 'anomaly', 'active', 'pIdol', True),
            914: ('ファンが望むこと+', 'SSR', 'anomaly', 'mental', 'pIdol', True),
            916: ('なにかを続ける尊さ+', 'SSR', 'anomaly', 'mental', 'pIdol', True),
            918: ('わずかずつの歩み+', 'SSR', 'anomaly', 'mental', 'pIdol', True),
            920: ('ありのままのわたし+', 'SSR', 'logic', 'mental', 'pIdol', True),
            922: ('認めてくれるひと+', 'SSR', 'logic', 'active', 'pIdol', True),
            924: ('柔らかな光の中で+', 'SSR', 'sense', 'active', 'pIdol', True),
            926: ('忠義を胸に+', 'SR', 'sense', 'mental', 'pIdol', True),
            928: ('一途な従者+', 'R', 'sense', 'active', 'pIdol', True),
            930: ('噛み合わない理屈+', 'SSR', 'sense', 'mental', 'pIdol', True),
            932: ('噛み合わないプライド+', 'SSR', 'anomaly', 'active', 'pIdol', True),
            934: ('勝たしてもらうで！+', 'SSR', 'sense', 'mental', 'support', True),
            935: ('恩に報いる一番星', 'L', 'anomaly', 'mental', 'pIdol', False),
            937: ('スーパースターの光+', 'SSR', 'sense', 'mental', 'pIdol', True),
            939: ('私のなりたい姿+', 'SSR', 'sense', 'active', 'pIdol', True),
            941: ('海底のゆりかご+', 'SSR', 'logic', 'active', 'pIdol', True),
            947: ('叶えた夢は、いまも+', 'SSR', 'sense', 'mental', 'pIdol', True),
            949: ('皆さんを夢中に+', 'SSR', 'sense', 'mental', 'pIdol', True),
            951: ('皆さんを夢中に（輝）+', 'SSR', 'sense', 'active', 'pIdol', True),
            953: ('夢みたいな現実+', 'SSR', 'logic', 'mental', 'pIdol', True),
            955: ('伝われ～～～っ！+', 'SSR', 'logic', 'mental', 'pIdol', True),
        }
        for card_id, (name, rarity, plan, card_type, source_type, upgraded) in expected.items():
            with self.subTest(card_id=card_id):
                self.assertEqual(cards[card_id], {'id': card_id, 'name': name, 'rarity': rarity, 'plan': plan,
                                                  'type': card_type, 'sourceType': source_type, 'upgraded': upgraded})
                ocr_name = name[:-1] if upgraded else name
                self.assertEqual(priority[name], {'name': ocr_name, 'template': ''})

    def test_drink_icons_match_catalog_hashes(self):
        drinks = load('hif_drink_catalog.json')['drinks']
        self.assertEqual(len({drink['id'] for drink in drinks}), len(drinks))
        self.assertEqual({path.name for path in DRINK_ICONS.iterdir()}, {f"{drink['id']}.webp" for drink in drinks})
        for drink in drinks:
            with self.subTest(drink=drink['name']):
                self.assertEqual(hashlib.sha256((DRINK_ICONS / f"{drink['id']}.webp").read_bytes()).hexdigest(), drink['icon_sha256'])

    def test_unified_catalog_sync_offline_check_and_three_source_helpers(self):
        summary = catalog_sync.check_catalogs(ROOT, pending_icon_ids=PENDING_ICON_IDS)
        self.assertEqual(summary['gakumas_tools_revision'], catalog_sync.GAKUMAS_TOOLS_REVISION)
        self.assertEqual(summary['gk_img_revision'], catalog_sync.GK_IMG_REVISION)
        self.assertGreaterEqual(summary['target_cards'], 480)
        self.assertEqual(summary['priority_cards'], summary['target_cards'] + 1)

        with self.assertRaises(ValueError):
            catalog_sync.require_full_sha('master', 'test')
        with self.assertRaises(ValueError):
            catalog_sync.verify_bytes_sha256(b'abc', '0' * 64, 'test')

        yaml_sample = (
            '- id: item_1\n'
            '  name: "集中+"\n'
            '  customizeCountMax: 3\n'
            '- id: item_2\n'
            '  name: "保留追加"\n'
            '  customizeCountMax: 1\n'
        )
        items = catalog_sync.parse_produce_customize_items(yaml_sample)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]['customizeCountMax'], 3)
        custom_sample = {'cards': [{'id': 1, 'options': [{'id': 70, 'name': '集中+', 'max': 3}, {'id': 43, 'name': '保留追加', 'max': 2}]}]}
        mismatches = catalog_sync.cross_check_customize_items(custom_sample, items)
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]['option'], '保留追加')

        local = [{'id': 10, 'name': '旧名+', 'rarity': 'SSR', 'plan': 'sense', 'type': 'active', 'sourceType': 'pIdol', 'upgraded': True}]
        upstream = [
            {'id': 10, 'name': '正式名+', 'rarity': 'SSR', 'plan': 'sense', 'type': 'active', 'sourceType': 'pIdol', 'upgraded': True},
            {'id': 998, 'name': '新LR', 'rarity': 'L', 'plan': 'logic', 'type': 'mental', 'sourceType': 'pIdol', 'upgraded': False},
            {'id': 999, 'name': '未强化普通卡', 'rarity': 'SSR', 'plan': 'logic', 'type': 'active', 'sourceType': 'pIdol', 'upgraded': False},
        ]
        diff = catalog_sync.diff_skill_cards(local, upstream)
        self.assertEqual(diff['renames'], [{'id': 10, 'old': '旧名+', 'new': '正式名+'}])
        self.assertEqual([c['id'] for c in diff['new_candidates']], [998])


if __name__ == '__main__':
    unittest.main()
