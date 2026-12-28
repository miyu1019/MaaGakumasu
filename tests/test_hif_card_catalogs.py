import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "extensions/hif/catalog"
ICONS = ROOT / "extensions/hif/resource/base/image/hif/hif_card_icons"
PENDING_ICON_IDS = set()


def load(name):
    return json.loads((CATALOG / name).read_text(encoding="utf-8"))


class CardCatalogTests(unittest.TestCase):
    def test_shared_catalogs_and_icons_stay_in_sync(self):
        target = load("hif_target_card_catalog.json")
        priority = load("hif_priority_card_catalog.json")
        images = load("hif_priority_card_images.json")
        sources = load("hif_card_icon_sources.json")["icons"]
        self.assertEqual(len({card["id"] for card in target}), len(target))
        self.assertEqual(len({card["name"] for card in target}), len(target))
        self.assertEqual({card["name"] for card in target} | {"眠気"}, set(priority))
        pending_names = {card["name"] for card in target if card["id"] in PENDING_ICON_IDS}
        self.assertEqual(len(pending_names), len(PENDING_ICON_IDS))
        self.assertTrue(set(images) <= set(priority))
        self.assertEqual(set(priority) - set(images), pending_names)
        self.assertEqual(len(set(images.values())), len(images))
        self.assertEqual({str(card_id) for card_id in images.values()}, set(sources))
        for card in target:
            if card["id"] in PENDING_ICON_IDS:
                self.assertNotIn(card["name"], images)
                self.assertNotIn(str(card["id"]), sources)
            else:
                self.assertEqual(images[card["name"]], card["id"])
        for card_id, source in sources.items():
            with self.subTest(card_id=card_id):
                self.assertIn(source["source"], (f"{card_id}.webp", f"{card_id}_8.webp"))
                self.assertEqual(hashlib.sha256((ICONS / f"{card_id}.webp").read_bytes()).hexdigest(), source["sha256"])

    def test_roar_and_garakuta_road_cards_use_full_name_ocr(self):
        cards = {card["id"]: card for card in load("hif_target_card_catalog.json")}
        priority = load("hif_priority_card_catalog.json")
        expected = {
            910: ("獲物はあなた+", "SSR", "sense", "active", "pIdol", True),
            912: ("結果としての今+", "SSR", "anomaly", "active", "pIdol", True),
            914: ("ファンが望むこと+", "SSR", "anomaly", "mental", "pIdol", True),
            916: ("なにかを続ける尊さ+", "SSR", "anomaly", "mental", "pIdol", True),
            918: ("わずかずつの歩み+", "SSR", "anomaly", "mental", "pIdol", True),
            920: ("ありのままのわたし+", "SSR", "logic", "mental", "pIdol", True),
            922: ("認めてくれるひと+", "SSR", "logic", "active", "pIdol", True),
            924: ("柔らかな光の中で+", "SSR", "sense", "active", "pIdol", True),
            926: ("忠義を胸に+", "SR", "sense", "mental", "pIdol", True),
            928: ("一途な従者+", "R", "sense", "active", "pIdol", True),
            930: ("噛み合わない理屈+", "SSR", "sense", "mental", "pIdol", True),
            932: ("噛み合わないプライド+", "SSR", "anomaly", "active", "pIdol", True),
            934: ("勝たしてもらうで！+", "SSR", "sense", "mental", "support", True),
            935: ("恩に報いる一番星", "L", "anomaly", "mental", "pIdol", False),
            937: ("スーパースターの光+", "SSR", "sense", "mental", "pIdol", True),
            939: ("私のなりたい姿+", "SSR", "sense", "active", "pIdol", True),
            941: ("海底のゆりかご+", "SSR", "logic", "active", "pIdol", True),
            947: ("叶えた夢は、いまも+", "SSR", "sense", "mental", "pIdol", True),
            949: ("皆さんを夢中に+", "SSR", "sense", "mental", "pIdol", True),
            953: ("夢みたいな現実+", "SSR", "logic", "mental", "pIdol", True),
            955: ("伝われ～～～っ！+", "SSR", "logic", "mental", "pIdol", True),
        }
        for card_id, (name, rarity, plan, card_type, source_type, upgraded) in expected.items():
            with self.subTest(card_id=card_id):
                self.assertEqual(cards[card_id], {"id": card_id, "name": name, "rarity": rarity, "plan": plan,
                                                  "type": card_type, "sourceType": source_type, "upgraded": upgraded})
                ocr_name = name[:-1] if upgraded else name
                self.assertEqual(priority[name], {"name": ocr_name, "template": ""})

    def test_drink_icons_match_catalog_hashes(self):
        drinks = load("hif_drink_catalog.json")["drinks"]
        icons = ROOT / "extensions/hif/resource/base/image/hif/hif_drink_icons"
        self.assertEqual(len({drink["id"] for drink in drinks}), len(drinks))
        self.assertEqual({path.name for path in icons.iterdir()}, {f"{drink['id']}.webp" for drink in drinks})
        for drink in drinks:
            with self.subTest(drink=drink["name"]):
                self.assertEqual(hashlib.sha256((icons / f"{drink['id']}.webp").read_bytes()).hexdigest(), drink["icon_sha256"])


if __name__ == "__main__":
    unittest.main()
