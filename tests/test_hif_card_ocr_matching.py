"""基于真实 489 卡表的 OCR 容错全碰撞回归测试（严格零 maa 依赖）。"""
import sys
import json
import math
import pathlib
import unittest
import importlib
from collections import defaultdict
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
CATALOG_DIR = ROOT / "extensions/hif/catalog"


class _BlockMaa:
    def find_spec(self, name, path=None, target=None):
        if name == "maa" or name.startswith("maa."):
            raise ImportError(f"maa must not be imported: {name}")
        return None


def _load_real_489_catalog():
    target = json.loads((CATALOG_DIR / "hif_target_card_catalog.json").read_text(encoding="utf-8"))
    priority = json.loads((CATALOG_DIR / "hif_priority_card_catalog.json").read_text(encoding="utf-8"))
    all_keys = tuple(dict.fromkeys([*priority.keys(), *(card["name"] for card in target)]))
    return target, priority, all_keys


class CardOcrMatching489Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.target_cards, cls.priority_catalog, cls.all_keys = _load_real_489_catalog()
        cls.id_to_name = {card["id"]: card["name"] for card in cls.target_cards}

    def test_card_fallback_ocr_matching_imports_strictly_without_maa(self):
        blocked = {key: None for key in list(sys.modules) if key == "maa" or key.startswith("maa.")}
        sys.modules.pop("extensions.hif.card_fallback", None)
        with patch.dict(sys.modules, blocked), \
                patch.object(sys, "path", [str(ROOT), *sys.path]), \
                patch.object(sys, "meta_path", [_BlockMaa(), *sys.meta_path]):
            cf = importlib.import_module("extensions.hif.card_fallback")
            self.assertEqual(cf.match_card_name_tolerant("脚光+", self.all_keys), "脚光+")

    def test_489_catalog_exact_confusable_and_punctuation_layers_have_zero_collisions(self):
        from extensions.hif import card_fallback as cf

        self.assertEqual(len(self.all_keys), 490)
        for layer_fn in (
            cf.normalize_card_ocr_exact,
            cf.fold_card_ocr_confusables,
            cf.normalize_card_ocr_punctuation,
        ):
            buckets = defaultdict(list)
            for key in self.all_keys:
                buckets[layer_fn(key)].append(key)
            collisions = {norm: keys for norm, keys in buckets.items() if len(keys) > 1}
            self.assertEqual(collisions, {}, f"{layer_fn.__name__} 发生碰撞: {collisions}")

        # 全部 489 张卡带/不带 +、全角 ＋、夹空格均 100% 精确命中原卡
        for key in self.all_keys:
            base = key.rstrip("+")
            self.assertEqual(cf.match_card_name_tolerant(key, self.all_keys), key)
            self.assertEqual(cf.match_card_name_tolerant(base, self.all_keys), key)
            self.assertEqual(cf.match_card_name_tolerant(f" {base} ＋ ", self.all_keys), key)

        # 合成多对一去标点碰撞目录：带标点原名优先精确命中，裸名歧义严禁静默覆盖必须判 None
        synthetic = ("テスト！+", "テスト？+")
        self.assertEqual(cf.match_card_name_tolerant("テスト！+", synthetic), "テスト！+")
        self.assertEqual(cf.match_card_name_tolerant("テスト？+", synthetic), "テスト？+")
        self.assertIsNone(cf.match_card_name_tolerant("テスト+", synthetic))
        self.assertIsNone(cf.match_card_name_tolerant("テスト+", ("テスト！+",), full_catalog_keys=synthetic))

    def test_607_vs_833_heart_and_756_vs_758_parentheses_protection(self):
        from extensions.hif import card_fallback as cf

        c607 = self.id_to_name[607]
        c833 = self.id_to_name[833]
        c756 = self.id_to_name[756]
        c758 = self.id_to_name[758]
        self.assertEqual((c607, c833), ("微熱ノスタルジー+", "微熱ノスタルジー♡+"))
        self.assertEqual((c756, c758), ("私を超えて+", "私を超えて（翔）+"))

        # [607] ↔ [833]：保留 ♡，原名互不干扰，♡ 误读为其他符号绝不坍缩到 [607]
        self.assertEqual(cf.normalize_card_ocr_punctuation(c607), "微熱ノスタルジー")
        self.assertEqual(cf.normalize_card_ocr_punctuation(c833), "微熱ノスタルジー♡")
        self.assertEqual(cf.match_card_name_tolerant("微熱ノスタルジー+", self.all_keys), c607)
        self.assertEqual(cf.match_card_name_tolerant("微熱ノスタルジー♡+", self.all_keys), c833)
        self.assertEqual(cf.match_card_name_tolerant("微熱ノスタルジー♡！+", self.all_keys), c833)
        self.assertIsNone(cf.match_card_name_tolerant("微熱ノスタルジー☆+", self.all_keys))
        self.assertIsNone(cf.match_card_name_tolerant("微熱ノスタルジー・+", self.all_keys))

        # [756] ↔ [758]：保留括号 ()，全/半角括号均可精确命中，丢括号残读与截断绝不误配 [756]
        self.assertEqual(cf.normalize_card_ocr_punctuation(c758), "私を超えて(翔)")
        self.assertEqual(cf.match_card_name_tolerant("私を超えて+", self.all_keys), c756)
        self.assertEqual(cf.match_card_name_tolerant("私を超えて（翔）+", self.all_keys), c758)
        self.assertEqual(cf.match_card_name_tolerant("私を超えて(翔)+", self.all_keys), c758)
        self.assertIsNone(cf.match_card_name_tolerant("私を超えて翔+", self.all_keys))
        self.assertIsNone(cf.match_card_name_tolerant("私を超えて（", self.all_keys))
        self.assertIsNone(cf.match_card_name_tolerant("私を超えて", self.all_keys, clipped=True))
        self.assertEqual(cf.match_card_name_tolerant("私を超えて(仮)+", self.all_keys), c758)
        self.assertEqual(cf.match_card_name_tolerant("私を超えて(翔", self.all_keys), c758)

    def test_hamming1_sister_pairs_and_cross_profession_full_catalog_protection(self):
        from extensions.hif import card_fallback as cf

        norms = {key: cf.normalize_card_ocr_punctuation(key) for key in self.all_keys}
        h1_ge5 = []
        for idx, k1 in enumerate(self.all_keys):
            n1 = norms[k1]
            if len(n1) < 5:
                continue
            for k2 in self.all_keys[idx + 1 :]:
                n2 = norms[k2]
                if len(n1) == len(n2) and sum(a != b for a, b in zip(n1, n2)) == 1:
                    h1_ge5.append((k1, k2, n1, n2))

        expected_pairs = {
            tuple(sorted((self.id_to_name[796], self.id_to_name[798]))),
            tuple(sorted((self.id_to_name[14], self.id_to_name[18]))),
            tuple(sorted((self.id_to_name[20], self.id_to_name[665]))),
            tuple(sorted((self.id_to_name[333], self.id_to_name[573]))),
        }
        actual_pairs = {tuple(sorted((k1, k2))) for k1, k2, _, _ in h1_ge5}
        self.assertEqual(actual_pairs, expected_pairs)

        # 4 对 len>=5 Hamming=1 姐妹卡在差异位出错时，margin=0 全部安全拒判
        for k1, k2, n1, n2 in h1_ge5:
            diff_pos = next(i for i, (a, b) in enumerate(zip(n1, n2)) if a != b)
            corrupted = n1[:diff_pos] + "仮" + n1[diff_pos + 1 :]
            self.assertIsNone(cf.match_card_name_tolerant(corrupted, self.all_keys), f"{k1} vs {k2}")

        # 跨职业子集保护：catalog_keys 仅含一侧时，传 full_catalog_keys 仍完整阻断跨职业误配
        for own_id, sister_id, diff_pos, safe_pos in (
            (796, 798, 2, 8),  # いつかあなたの隣で+ vs いつもあなたの隣で+
            (20, 665, 0, 2),   # 目線の基本+ vs 視線の基本+
        ):
            own_key = self.id_to_name[own_id]
            sister_key = self.id_to_name[sister_id]
            own_norm = norms[own_key]
            subset = (own_key,)
            # 差异位破坏与姐妹卡原名均必须拒判
            ambig = own_norm[:diff_pos] + "仮" + own_norm[diff_pos + 1 :]
            self.assertIsNone(cf.match_card_name_tolerant(ambig, subset, full_catalog_keys=self.all_keys))
            self.assertIsNone(cf.match_card_name_tolerant(sister_key, subset, full_catalog_keys=self.all_keys))
            # 非差异位单字错读且最优落在 subset 中时可高分差挽回
            recoverable = own_norm[:safe_pos] + "仮" + own_norm[safe_pos + 1 :]
            self.assertEqual(cf.match_card_name_tolerant(recoverable, subset, full_catalog_keys=self.all_keys), own_key)

        # 短卡 Hamming=1 ([303] 覚醒+ ↔ [445] 覚悟+) 因 len<5 天然拦截
        self.assertIsNone(cf.match_card_name_tolerant("覚仮+", self.all_keys))

    def test_52_hamming2_midpoints_zero_false_matches(self):
        from extensions.hif import card_fallback as cf

        norms = {key: cf.normalize_card_ocr_punctuation(key) for key in self.all_keys}
        norm_set = set(norms.values())
        h2_pairs = []
        for idx, k1 in enumerate(self.all_keys):
            n1 = norms[k1]
            if len(n1) < 5:
                continue
            for k2 in self.all_keys[idx + 1 :]:
                n2 = norms[k2]
                if len(n1) == len(n2) and sum(a != b for a, b in zip(n1, n2)) == 2:
                    h2_pairs.append((k1, k2, n1, n2))

        self.assertGreaterEqual(len(h2_pairs), 52)
        tested_midpoints = 0
        for k1, k2, n1, n2 in h2_pairs:
            diffs = [i for i in range(len(n1)) if n1[i] != n2[i]]
            m1 = n1[: diffs[1]] + n2[diffs[1]] + n1[diffs[1] + 1 :]
            m2 = n2[: diffs[1]] + n1[diffs[1]] + n2[diffs[1] + 1 :]
            for mid in (m1, m2):
                if mid in norm_set:
                    continue
                tested_midpoints += 1
                self.assertIsNone(
                    cf.match_card_name_tolerant(mid, self.all_keys),
                    f"Hamming=2 中点误匹配: {k1} ↔ {k2} mid={mid}",
                )
        self.assertGreaterEqual(tested_midpoints, 90)

    def test_7_prefix_parent_child_pairs_and_plus_upgrade_preservation(self):
        from extensions.hif import card_fallback as cf

        norms = {key: cf.normalize_card_ocr_punctuation(key) for key in self.all_keys}
        prefix_pairs = []
        for k1 in self.all_keys:
            n1 = norms[k1]
            for k2 in self.all_keys:
                if k1 != k2 and norms[k2].startswith(n1):
                    prefix_pairs.append((k1, k2))

        expected_prefix_pairs = {
            (self.id_to_name[31], self.id_to_name[651]),
            (self.id_to_name[75], self.id_to_name[661]),
            (self.id_to_name[115], self.id_to_name[185]),
            (self.id_to_name[235], self.id_to_name[679]),
            (self.id_to_name[421], self.id_to_name[629]),
            (self.id_to_name[607], self.id_to_name[833]),
            (self.id_to_name[756], self.id_to_name[758]),
            (self.id_to_name[949], self.id_to_name[951]),
        }
        self.assertEqual(set(prefix_pairs), expected_prefix_pairs)

        # 截断态（clipped=True）下：无末尾 + 的父卡裸名与子卡截断前缀均拒判，带末尾 + 或未截断仍正常命中
        for parent, child in expected_prefix_pairs:
            p_base = parent.rstrip("+")
            c_base = child.rstrip("+")
            self.assertIsNone(cf.match_card_name_tolerant(p_base, self.all_keys, clipped=True), parent)
            self.assertEqual(cf.match_card_name_tolerant(f"{p_base}+", self.all_keys, clipped=True), parent)
            self.assertEqual(cf.match_card_name_tolerant(p_base, self.all_keys, clipped=False), parent)
            for cut in range(len(p_base) + 1, len(c_base)):
                self.assertIsNone(cf.match_card_name_tolerant(c_base[:cut], self.all_keys, clipped=True))

        # 经典重叠尾字与截断反杀样本在 clipped=True 下全部 0 误匹配（绝不照搬 _overlap_name / hand_title_only）
        for trap in ("プライドの", "ファンサの", "アドリブの", "距離感の", "意地っ", "私を超えて〆", "微熱ノスタルジー〆"):
            self.assertIsNone(cf.match_card_name_tolerant(trap, self.all_keys, clipped=True), trap)
        for unclipped_trap in ("プライドの", "ファンサの", "アドリブの", "距離感の", "意地っ", "微熱ノスタルジー〆"):
            self.assertIsNone(cf.match_card_name_tolerant(unclipped_trap, self.all_keys, clipped=False), unclipped_trap)

        # 320+ 张 len>=6 卡不吞 +，28 张无 + LR 卡强化判定不混淆
        long_cards = [key for key in self.all_keys if len(norms[key]) >= 6]
        self.assertGreaterEqual(len(long_cards), 320)
        for key in long_cards:
            plus_text = key if key.endswith("+") else f"{key}+"
            self.assertTrue(cf.is_upgraded_card_name(plus_text))
            self.assertEqual(cf.match_card_name_tolerant(plus_text, self.all_keys), key)

        lr_cards = [card["name"] for card in self.target_cards if not card.get("upgraded", True)]
        self.assertEqual(len(lr_cards), 28)
        for lr_name in lr_cards:
            self.assertFalse(cf.is_upgraded_card_name(lr_name))
            self.assertEqual(cf.match_card_name_tolerant(lr_name, self.all_keys), lr_name)

    def test_confusable_folding_confidence_gate_and_full_catalog_sub_unseen(self):
        from extensions.hif import card_fallback as cf

        # 夕→タ、一→ー 双向折叠在全量 489 卡上 0 碰撞且精准召回
        folded_tested = 0
        for key in self.all_keys:
            base = key.rstrip("+")
            if "タ" in base or "ー" in base:
                noisy = base.replace("タ", "夕").replace("ー", "一")
                self.assertEqual(cf.match_card_name_tolerant(noisy, self.all_keys), key)
                folded_tested += 1
            if "一" in base:
                noisy = base.replace("一", "ー")
                self.assertEqual(cf.match_card_name_tolerant(noisy, self.all_keys), key)
                folded_tested += 1
        self.assertGreater(folded_tested, 100)

        # 置信度门控与 clipped 门控仅影响 Layer 4 模糊匹配，不误杀 Layer 1–3
        self.assertEqual(cf.match_card_name_tolerant("国民的アイド仮+", self.all_keys, confidence=None), "国民的アイドル+")
        self.assertEqual(cf.match_card_name_tolerant("国民的アイド仮+", self.all_keys, confidence=0.65), "国民的アイドル+")
        self.assertIsNone(cf.match_card_name_tolerant("国民的アイド仮+", self.all_keys, confidence=0.64))
        self.assertIsNone(cf.match_card_name_tolerant("国民的アイド仮+", self.all_keys, confidence=math.nan))
        self.assertIsNone(cf.match_card_name_tolerant("国民的アイド仮+", self.all_keys, confidence=True))
        self.assertIsNone(cf.match_card_name_tolerant("国民的アイド仮+", self.all_keys, clipped=True))
        # Layer 2/3 不受低置信度阻断
        self.assertEqual(cf.match_card_name_tolerant("羽ばたけ+", self.all_keys, confidence=0.50), "羽ばたけ！+")

        # 全表 489 卡逐位单字替换（alnum 未见字）0 误匹配回归
        recovered = 0
        for key in self.all_keys:
            norm = cf.normalize_card_ocr_punctuation(key)
            for pos in range(len(norm)):
                mutated = norm[:pos] + "仮" + norm[pos + 1 :]
                got = cf.match_card_name_tolerant(mutated, self.all_keys)
                if got is not None:
                    self.assertEqual(got, key, f"单字替换误匹配: {key} ({mutated}) -> {got}")
                    recovered += 1
        self.assertGreater(recovered, 2500)


if __name__ == "__main__":
    unittest.main()
