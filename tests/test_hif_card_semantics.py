import copy
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import sync_hif_catalog as catalog_sync  # noqa: E402
from extensions.hif import card_semantics  # noqa: E402

CATALOG_DIR = ROOT / "extensions/hif/catalog"
SEMANTICS_PATH = CATALOG_DIR / "hif_card_semantics.json"
DEFAULT_STRATEGY_PATH = ROOT / "extensions/hif/defaults/strategy_v2.json"
PINNED_REV = "2e6cf3d92342521d286180a8c3b21d80ef3a0462"


class _BlockForbiddenImports:
    def __init__(self, prefixes):
        self._prefixes = tuple(prefixes)

    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == p or fullname.startswith(f"{p}.") for p in self._prefixes):
            raise ModuleNotFoundError(f"Blocked forbidden import in pure helper test: {fullname}")
        return None


class CardSemanticsArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw_text = SEMANTICS_PATH.read_text(encoding="utf-8")
        cls.doc = json.loads(cls.raw_text)
        cls.target = json.loads((CATALOG_DIR / "hif_target_card_catalog.json").read_text(encoding="utf-8"))
        cls.priority = json.loads((CATALOG_DIR / "hif_priority_card_catalog.json").read_text(encoding="utf-8"))
        cls.images = json.loads((CATALOG_DIR / "hif_priority_card_images.json").read_text(encoding="utf-8"))
        cls.custom_doc = json.loads((CATALOG_DIR / "hif_customization_catalog.json").read_text(encoding="utf-8"))

    def test_artifact_size_schema_and_counts(self):
        byte_size = SEMANTICS_PATH.stat().st_size
        self.assertLess(byte_size, 700 * 1024, f"hif_card_semantics.json too large: {byte_size} bytes")
        self.assertEqual(self.doc["schema_version"], 1)
        self.assertEqual(self.doc["sourceRevision"], PINNED_REV)
        self.assertNotRegex(self.raw_text, r"[A-Za-z]:\\")

        cards = self.doc["cards"]
        customs = self.doc["customizations"]
        self.assertEqual(len(cards), 490)
        self.assertEqual(len(customs), 111)

        card_int_keys = [int(k) for k in cards]
        self.assertEqual(card_int_keys, sorted(card_int_keys))
        custom_int_keys = [int(k) for k in customs]
        self.assertEqual(custom_int_keys, sorted(custom_int_keys))

        upgraded_entries = [c for c in cards.values() if c["unupgraded_id"] is not None]
        non_upgraded_entries = [c for c in cards.values() if c["unupgraded_id"] is None]
        self.assertEqual(len(upgraded_entries), 461)
        self.assertEqual(len(non_upgraded_entries), 29)
        for entry in upgraded_entries:
            self.assertEqual(entry["unupgraded_id"], entry["id"] - 1)
            self.assertIsInstance(entry["unupgraded_dsl"], dict)
        for entry in non_upgraded_entries:
            self.assertIsNone(entry["unupgraded_dsl"])
            self.assertIn(entry["rarity"], ("L", "T"))

    def test_customization_menu_order_parity_249_of_249(self):
        cards = self.doc["cards"]
        custom_cards = self.custom_doc["cards"]
        self.assertEqual(len(custom_cards), 249)

        customizable_ids = {int(k) for k, v in cards.items() if v["availableCustomizations"]}
        expected_ids = {card["id"] for card in custom_cards}
        self.assertEqual(customizable_ids, expected_ids)

        for card in custom_cards:
            cid = card["id"]
            expected_menu = [opt["id"] for opt in card["options"]]
            self.assertEqual(
                cards[str(cid)]["availableCustomizations"],
                expected_menu,
                f"Menu order mismatch for card {cid} ({card['name']})",
            )

    def test_key_cards_and_customizations_traits(self):
        cards = self.doc["cards"]
        customs = self.doc["customizations"]

        l_cards = [c for c in cards.values() if c["rarity"] == "L"]
        self.assertEqual(len(l_cards), 28)
        for card in cards.values():
            self.assertEqual(card["traits"]["legend_double_immune"], card["rarity"] == "L")

        opt94 = customs["94"]
        self.assertEqual(opt94["id"], 94)
        self.assertIn("turnsRemaining+=1", opt94["dsl"]["actions"])
        self.assertTrue(opt94["traits"]["adds_extra_turn"])
        self.assertEqual(opt94["prices"], [120])

        self.assertTrue(customs["36"]["traits"]["forces_initial_hand"])
        self.assertTrue(customs["37"]["traits"]["removes_limit"])
        self.assertTrue(customs["38"]["traits"]["grants_extra_play"])
        self.assertTrue(customs["39"]["traits"]["adds_in_battle_upgrade"])
        self.assertEqual(customs["40"]["traits"]["stance_mod"], "strong")
        self.assertEqual(customs["41"]["traits"]["stance_mod"], "preservation")
        self.assertEqual(customs["42"]["traits"]["stance_mod"], "preservation")
        self.assertTrue(customs["43"]["traits"]["adds_retain"])
        self.assertEqual(customs["89"]["traits"]["stance_mod"], "preservation")
        self.assertEqual(customs["93"]["traits"]["stance_mod"], "strong")
        self.assertEqual(customs["29"]["traits"]["cost_delta"], -2)
        for oid in ("30", "31", "32", "33", "34", "35", "104"):
            self.assertEqual(customs[oid]["traits"]["cost_delta"], -1)
        for oid in ("85", "87", "88", "97", "100", "101", "105"):
            self.assertTrue(customs[oid]["traits"]["condition_changed"])

        self.assertTrue(cards["153"]["traits"]["consumes_all_genki"])
        self.assertTrue(cards["153"]["traits"]["consumes_all_resource"])
        self.assertTrue(cards["153"]["traits"]["direct_stamina_cost"])
        self.assertEqual(cards["153"]["traits"]["direct_stamina_cost_value"], 1)
        self.assertTrue(cards["163"]["traits"]["double_next_card"])
        self.assertTrue(cards["163"]["traits"]["extra_play"])
        self.assertTrue(cards["163"]["traits"]["immediate_extra_play"])
        self.assertTrue(cards["171"]["traits"]["extra_turn"])
        self.assertTrue(cards["728"]["traits"]["extra_turn"])
        self.assertTrue(cards["728"]["traits"]["legend_double_immune"])
        self.assertTrue(cards["762"]["traits"]["resource_buff_cost"])
        self.assertTrue(cards["776"]["traits"]["has_play_condition"])
        self.assertTrue(cards["776"]["traits"]["has_limit"])
        self.assertEqual(cards["908"]["traits"]["stance_change"], "strong")
        self.assertTrue(cards["935"]["traits"]["legend_double_immune"])
        self.assertFalse(cards["935"]["traits"]["multi_hit_score"])
        self.assertEqual(cards["23"]["name"], "眠気")
        self.assertIsNone(cards["23"]["unupgraded_id"])
        self.assertEqual(cards["23"]["traits"]["compression_tier"], "risky")

    def test_compression_tiers_traps_mines_and_hif_basic_cards(self):
        cards = self.doc["cards"]

        for cid in (599, 581, 525, 349, 413, 509, 627):
            with self.subTest(trap_card=cid):
                tr = cards[str(cid)]["traits"]
                self.assertTrue(tr["extra_play"])
                self.assertFalse(tr["immediate_extra_play"])
                self.assertNotEqual(tr["compression_tier"], "safe_free")

        wipe_ids = {int(k) for k, c in cards.items() if c["traits"]["consumes_all_resource"]}
        self.assertEqual(wipe_ids, {153, 619, 787})
        for cid in (153, 619, 787):
            self.assertEqual(cards[str(cid)]["traits"]["compression_tier"], "risky")
        self.assertEqual(cards["787"]["traits"]["direct_stamina_cost_value"], 999)
        self.assertFalse(cards["619"]["traits"]["consumes_all_genki"])
        self.assertFalse(cards["787"]["traits"]["consumes_all_genki"])

        self.assertEqual(cards["721"]["traits"]["compression_tier"], "timing_sensitive")
        self.assertEqual(cards["599"]["traits"]["compression_tier"], "risky")
        self.assertEqual(cards["599"]["traits"]["direct_stamina_cost_value"], 4)
        self.assertTrue(cards["705"]["traits"]["adds_deck_cards"])
        self.assertEqual(cards["705"]["traits"]["compression_tier"], "risky")
        self.assertEqual(cards["723"]["traits"]["compression_tier"], "timing_sensitive")

        for cid in (501, 517, 521, 571, 772, 778, 941, 161, 475, 717, 719, 831):
            with self.subTest(protected_card=cid):
                self.assertIn(cards[str(cid)]["traits"]["compression_tier"], ("timing_sensitive", "risky"))

        for cid in (471, 473, 483, 641):
            with self.subTest(mine_card=cid):
                tr = cards[str(cid)]["traits"]
                self.assertFalse(tr["compression_timing_sensitive"])
                self.assertEqual(tr["compression_tier"], "safe_normal")

        for cid in (99, 159, 245, 253, 255, 585, 722, 724, 835, 837, 853):
            with self.subTest(safe_free_card=cid):
                tr = cards[str(cid)]["traits"]
                self.assertTrue(tr["immediate_extra_play"])
                self.assertEqual(tr["compression_tier"], "safe_free")

        hif_basic_ids = list(range(643, 690, 2))
        self.assertEqual(len(hif_basic_ids), 24)
        stance_or_hold_basics = {657, 659, 663, 683, 685, 687, 689}
        for cid in hif_basic_ids:
            with self.subTest(hif_basic=cid):
                tr = cards[str(cid)]["traits"]
                self.assertTrue(tr["has_limit"])
                expected_tier = "timing_sensitive" if cid in stance_or_hold_basics else "safe_normal"
                self.assertEqual(tr["compression_tier"], expected_tier)


class CardSemanticsRegistryTests(unittest.TestCase):
    def setUp(self):
        card_semantics.clear_card_semantics_cache()
        self.reg = card_semantics.load_card_semantics()

    def test_cache_and_defensive_copy(self):
        reg2 = card_semantics.load_card_semantics()
        self.assertIs(self.reg, reg2)

        card = self.reg.get_card(163)
        self.assertIsNotNone(card)
        card["traits"]["double_next_card"] = False
        card["availableCustomizations"].append(999)
        fresh = self.reg.get_card(163)
        self.assertTrue(fresh["traits"]["double_next_card"])
        self.assertNotIn(999, fresh["availableCustomizations"])

        opt = self.reg.get_customization(94)
        self.assertIsNotNone(opt)
        opt["traits"]["adds_extra_turn"] = False
        self.assertTrue(self.reg.get_customization(94)["traits"]["adds_extra_turn"])

        self.assertIsNone(self.reg.get_card(999999))
        self.assertIsNone(self.reg.get_card(True))
        self.assertIsNone(self.reg.get_customization(999999))
        self.assertIsNone(self.reg.get_customization(False))

    def test_cache_reloads_when_file_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir) / "hif_card_semantics.json"
            payload = json.loads(SEMANTICS_PATH.read_text(encoding="utf-8"))
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            r1 = card_semantics.load_card_semantics(tmp_path)
            self.assertEqual(r1.get_card(23)["name"], "眠気")

            payload["cards"]["23"]["name"] = "眠気(改)"
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False) + "\n   ", encoding="utf-8")
            r2 = card_semantics.load_card_semantics(tmp_path)
            self.assertIsNot(r1, r2)
            self.assertEqual(r2.get_card(23)["name"], "眠気(改)")

    def test_resolve_effective_traits(self):
        base_776 = self.reg.resolve_effective_traits(776)
        self.assertTrue(base_776["has_limit"])
        self.assertEqual(base_776["compression_tier"], "timing_sensitive")
        self.assertEqual(base_776["cost_delta"], 0)
        eff_776 = self.reg.resolve_effective_traits(776, [104, 37])
        self.assertFalse(eff_776["has_limit"])
        self.assertEqual(eff_776["compression_tier"], "none")
        self.assertEqual(eff_776["cost_delta"], -1)
        self.assertEqual(eff_776["applied_custom_option_ids"], [104, 37])

        self.assertEqual(self.reg.resolve_effective_traits(79)["compression_tier"], "safe_normal")
        eff_79 = self.reg.resolve_effective_traits(79, [37])
        self.assertFalse(eff_79["has_limit"])
        self.assertEqual(eff_79["compression_tier"], "none")

        base_219 = self.reg.resolve_effective_traits(219)
        self.assertFalse(base_219["extra_turn"])
        self.assertFalse(base_219["extra_play"])
        self.assertFalse(base_219["immediate_extra_play"])
        self.assertEqual(base_219["compression_tier"], "safe_normal")

        eff_219_38 = self.reg.resolve_effective_traits(219, [38])
        self.assertTrue(eff_219_38["extra_play"])
        self.assertTrue(eff_219_38["immediate_extra_play"])
        self.assertEqual(eff_219_38["compression_tier"], "safe_free")

        eff_219_both = self.reg.resolve_effective_traits(219, [94, 38])
        self.assertTrue(eff_219_both["extra_turn"])
        self.assertTrue(eff_219_both["immediate_extra_play"])
        self.assertEqual(eff_219_both["compression_tier"], "timing_sensitive")

        self.assertEqual(self.reg.resolve_effective_traits(219, [43])["compression_tier"], "timing_sensitive")
        self.assertEqual(self.reg.resolve_effective_traits(219, [93])["compression_tier"], "timing_sensitive")

        eff_219_cost = self.reg.resolve_effective_traits(219, [29])
        self.assertEqual(eff_219_cost["base_cost_value"], 6)
        self.assertEqual(eff_219_cost["effective_base_cost"], 4)

        eff_stance = self.reg.resolve_effective_traits(117, [39, 43, 36, 93])
        self.assertTrue(eff_stance["in_battle_upgrade"])
        self.assertTrue(eff_stance["retain_hold"])
        self.assertTrue(eff_stance["force_initial_hand"])
        self.assertEqual(eff_stance["stance_change"], "strong")

        eff_multi = self.reg.resolve_effective_traits(29, [4])
        self.assertTrue(eff_multi["multi_hit_score"])

        self.assertFalse(self.reg.resolve_effective_traits(99, upgraded=True)["direct_stamina_cost"])
        unupg_99 = self.reg.resolve_effective_traits(99, [38], upgraded=False)
        self.assertTrue(unupg_99["direct_stamina_cost"])
        self.assertEqual(unupg_99["applied_custom_option_ids"], [])

        self.assertEqual(self.reg.resolve_effective_traits(441, upgraded=True)["stance_change"], "preservation")
        self.assertIsNone(self.reg.resolve_effective_traits(441, upgraded=False)["stance_change"])

        self.assertEqual(self.reg.resolve_effective_traits(999999, [37]), {})
        eff_unknown_opt = self.reg.resolve_effective_traits(776, [999999, 37, 37])
        self.assertFalse(eff_unknown_opt["has_limit"])
        self.assertEqual(eff_unknown_opt["applied_custom_option_ids"], [37])

    def test_audit_strategy_warnings_default_is_clean(self):
        defaults = json.loads(DEFAULT_STRATEGY_PATH.read_text(encoding="utf-8"))
        for prof_name, prof_cfg in defaults["professions"].items():
            with self.subTest(profession=prof_name):
                self.assertEqual(self.reg.audit_strategy_warnings(prof_name, prof_cfg), [])

    def test_audit_strategy_warnings_all_five_pitfalls(self):
        w_legend = self.reg.audit_strategy_warnings(
            "集中",
            {
                "priority_card_ids": [163, 935],
                "play_sequences": [
                    {"id": "s1", "source_card_id": 163, "target_card_ids": [935]},
                ],
            },
        )
        self.assertEqual([w["code"] for w in w_legend], ["legend_double_target"])
        self.assertEqual(w_legend[0]["card_id"], 935)

        w_limit = self.reg.audit_strategy_warnings(
            "集中",
            {
                "battle": {
                    "priority_card_ids": [776],
                    "card_rules": [{"card_id": 776, "max_uses_per_battle": 1}],
                },
                "acquisition": {
                    "customizations": [{"card_id": 776, "options": [37]}],
                },
            },
        )
        self.assertEqual([w["code"] for w in w_limit], ["removes_limit_with_single_use_cap"])

        w_limit_rule = card_semantics.audit_strategy_warnings(
            "集中",
            {
                "priority_card_ids": [908],
                "card_rules": [{"card_id": 908, "max_uses_per_battle": 1, "custom_option_ids": [37]}],
            },
        )
        self.assertEqual([w["code"] for w in w_limit_rule], ["removes_limit_with_single_use_cap"])
        w_limit_uncustom = self.reg.audit_strategy_warnings(
            "集中",
            {
                "battle": {
                    "priority_card_ids": [776],
                    "card_rules": [{"card_id": 776, "max_uses_per_battle": 1, "custom_filter": "uncustomized"}],
                },
                "acquisition": {"customizations": [{"card_id": 776, "options": [37]}]},
            },
        )
        self.assertEqual(w_limit_uncustom, [])

        w_drink = self.reg.audit_strategy_warnings(
            "集中",
            {
                "battle": {"priority_card_ids": []},
                "drinks": {
                    "battle_rules": [{"id": "d1", "drink_id": 12, "trigger": "remaining_turn", "turn": 1}],
                },
            },
        )
        self.assertEqual([w["code"] for w in w_drink], ["boost_extract_last_turn"])
        self.assertEqual(w_drink[0]["drink_id"], 12)

        w_mix = self.reg.audit_strategy_warnings("集中", {"priority_card_ids": [762, 776]})
        self.assertEqual([w["code"] for w in w_mix], ["wadai_kyakkou_conflict"])

        w_genki = self.reg.audit_strategy_warnings("元気", {"priority_card_ids": [153], "card_rules": []})
        self.assertEqual([w["code"] for w in w_genki], ["consumes_all_genki_unprotected"])

        w_genki_boost_only = self.reg.audit_strategy_warnings(
            "元気",
            {
                "priority_card_ids": [153],
                "card_rules": [
                    {
                        "card_id": 153,
                        "priority_boost": 5,
                        "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 1}],
                    }
                ],
            },
        )
        self.assertEqual([w["code"] for w in w_genki_boost_only], ["consumes_all_genki_unprotected"])

        w_genki_guarded = self.reg.audit_strategy_warnings(
            "元気",
            {
                "priority_card_ids": [153],
                "card_rules": [
                    {
                        "card_id": 153,
                        "conditions": [{"metric": "remaining_turns", "op": "<=", "value": 1}],
                    }
                ],
            },
        )
        self.assertEqual(w_genki_guarded, [])

        w_res_wipe = self.reg.audit_strategy_warnings("全力", {"priority_card_ids": [619, 787], "card_rules": []})
        self.assertEqual([w["code"] for w in w_res_wipe], ["consumes_all_resource_unprotected"] * 2)


class CardSemanticsStandaloneAndSyncTests(unittest.TestCase):
    def test_zero_maa_and_cv2_import(self):
        import extensions.hif as hif_pkg

        blocker = _BlockForbiddenImports(("maa", "cv2", "numpy"))
        saved = sys.modules.pop("extensions.hif.card_semantics", None)
        saved_attr = getattr(hif_pkg, "card_semantics", None)
        sys.meta_path.insert(0, blocker)
        try:
            fresh = importlib.import_module("extensions.hif.card_semantics")
            reg = fresh.load_card_semantics()
            self.assertEqual(len(reg.card_ids), 490)
            self.assertEqual(len(reg.customization_ids), 111)
            self.assertFalse(reg.resolve_effective_traits(776, [37])["has_limit"])
            self.assertTrue(fresh.audit_strategy_warnings("集中", {"priority_card_ids": [762, 776]}))
        finally:
            sys.meta_path.remove(blocker)
            if saved is not None:
                sys.modules["extensions.hif.card_semantics"] = saved
                setattr(hif_pkg, "card_semantics", saved)
            elif saved_attr is not None:
                setattr(hif_pkg, "card_semantics", saved_attr)

    def test_sync_hif_catalog_check_and_negative_validation(self):
        summary = catalog_sync.check_catalogs(ROOT)
        self.assertEqual(summary["semantics_cards"], 490)
        self.assertEqual(summary["semantics_customizations"], 111)

        doc = json.loads(SEMANTICS_PATH.read_text(encoding="utf-8"))
        target = json.loads((CATALOG_DIR / "hif_target_card_catalog.json").read_text(encoding="utf-8"))
        priority = json.loads((CATALOG_DIR / "hif_priority_card_catalog.json").read_text(encoding="utf-8"))
        images = json.loads((CATALOG_DIR / "hif_priority_card_images.json").read_text(encoding="utf-8"))
        custom_doc = json.loads((CATALOG_DIR / "hif_customization_catalog.json").read_text(encoding="utf-8"))

        errs = catalog_sync.validate_card_semantics(doc, target, priority, images, custom_doc, raw_text='{"x":"D:\\foo"}')
        self.assertTrue(any("drive path" in e for e in errs))

        bad_order = copy.deepcopy(doc)
        bad_order["cards"]["117"]["availableCustomizations"].reverse()
        errs = catalog_sync.validate_card_semantics(bad_order, target, priority, images, custom_doc)
        self.assertTrue(any("order mismatch" in e for e in errs))

        bad_meta = copy.deepcopy(doc)
        bad_meta["schema_version"] = 99
        bad_meta["sourceRevision"] = "main"
        errs = catalog_sync.validate_card_semantics(bad_meta, target, priority, images, custom_doc)
        self.assertTrue(any("schema_version" in e for e in errs))
        self.assertTrue(any("40-char" in e for e in errs))

        bad_traits = copy.deepcopy(doc)
        bad_traits["cards"]["99"]["traits"]["compression_tier"] = "unknown_tier"
        bad_traits["cards"]["99"]["traits"]["direct_stamina_cost_value"] = -1
        errs = catalog_sync.validate_card_semantics(bad_traits, target, priority, images, custom_doc)
        self.assertTrue(any("compression_tier" in e for e in errs))
        self.assertTrue(any("direct_stamina_cost_value" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
