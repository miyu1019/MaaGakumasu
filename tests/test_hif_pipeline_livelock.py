"""Regression tests for HIF pipeline anti-livelock guards, snapshot flag, and asset cleanup."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTENT_ROOT = ROOT if (ROOT / "interface.json").is_file() else ROOT / "assets"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from validate import FORBIDDEN_INTERFACE_KEYS  # noqa: E402


def _read_content_json(rel_path: str) -> dict:
    return json.loads((CONTENT_ROOT / rel_path).read_text(encoding="utf-8"))


def _is_direct_hit(node: dict) -> bool:
    rec = node.get("recognition")
    return rec == "DirectHit" or (isinstance(rec, dict) and rec.get("type") == "DirectHit")


class TestHifPipelineLivelockAndAssets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hif = _read_content_json("resource/base/pipeline/HIF.json")
        cls.interface = _read_content_json("interface.json")
        cls.produce_hif = _read_content_json("tasks/produce_hif.json")

    def test_entry_hub_never_hijacks_into_defeat_subgraphs(self):
        entry_next = self.hif["ProduceHIF__ProduceEntryHIF"]["next"]
        bare_next = [item.split("]", 1)[-1] for item in entry_next]

        self.assertNotIn("ProduceHIF__ProduceHIFFinalBonus", bare_next)
        self.assertNotIn("ProduceHIF__ProduceHIFRetryPrompt", bare_next)
        self.assertIn("ProduceHIF__ProduceHIFFinalDefeat", entry_next)

        # Defeat subgraphs retain their own retry prompt and final bonus edges.
        self.assertIn("ProduceHIF__ProduceHIFRetryPrompt", self.hif["ProduceHIF__ProduceHIFFinalDefeat"]["next"])
        self.assertIn("ProduceHIF__ProduceHIFFinalBonus", self.hif["ProduceHIF__ProduceHIFFinalDefeat"]["next"])
        self.assertIn("ProduceHIF__ProduceHIFFinalBonus", self.hif["ProduceHIF__ProduceHIFDefeatEnd"]["next"])

    def test_star_bonus_tap_is_pure_jumpback_leaf_after_next_flag(self):
        entry_next = self.hif["ProduceHIF__ProduceEntryHIF"]["next"]
        self.assertIn("[JumpBack]ProduceHIF__ProduceHIFStarBonusTap", entry_next)
        self.assertGreater(
            entry_next.index("[JumpBack]ProduceHIF__ProduceHIFStarBonusTap"),
            entry_next.index("[JumpBack]ProduceHIF__ProduceHIFNextFlag"),
        )

        node = self.hif["ProduceHIF__ProduceHIFStarBonusTap"]
        self.assertNotIn("next", node)
        self.assertEqual(node["recognition"]["type"], "OCR")
        self.assertEqual(node["recognition"]["param"]["roi"], [120, 310, 485, 155])
        self.assertEqual(node["recognition"]["param"]["expected"], ["スター性獲得"])
        self.assertEqual(node["pre_wait_freezes"], 200)
        self.assertEqual(node["action"]["type"], "Click")
        self.assertEqual(node["action"]["param"]["target"], [360, 1120, 40, 30])
        self.assertEqual(node["post_delay"], 500)

    def test_jumpback_direct_hit_nodes_have_bounded_max_hit_and_throttle(self):
        click_1 = self.hif["ProduceHIF__Click_1"]
        self.assertIsInstance(click_1.get("max_hit"), int)
        self.assertGreater(click_1["max_hit"], 0)
        self.assertIsInstance(click_1.get("post_delay"), int)
        self.assertGreater(click_1["post_delay"], 0)

        skip_show = self.hif["ProduceHIF__ProduceSkipShow"]
        self.assertIsInstance(skip_show.get("max_hit"), int)
        self.assertGreater(skip_show["max_hit"], 0)

        # Every [JumpBack] DirectHit target across HIF.json must define a finite max_hit
        # so it cannot silently reset its parent node's timeout forever.
        for parent_name, parent in self.hif.items():
            if not isinstance(parent, dict):
                continue
            for edge in parent.get("next") or []:
                if not isinstance(edge, str) or not edge.startswith("[JumpBack]"):
                    continue
                target_name = edge[len("[JumpBack]"):]
                target = self.hif.get(target_name)
                if isinstance(target, dict) and _is_direct_hit(target):
                    max_hit = target.get("max_hit")
                    self.assertIsInstance(
                        max_hit,
                        int,
                        f"{parent_name} -> {edge} is DirectHit without finite max_hit",
                    )
                    self.assertGreater(
                        max_hit,
                        0,
                        f"{parent_name} -> {edge} must have positive max_hit",
                    )

    def test_strategy_snapshot_placeholder_node_contract(self):
        node = self.hif["ProduceHIF__StrategySnapshotFlag"]
        self.assertIs(node.get("enabled"), False)
        self.assertEqual(node["recognition"], {"type": "DirectHit", "param": {}})
        self.assertEqual(node["action"], {"type": "DoNothing", "param": {}})

    def test_interface_metadata_and_controllers_clean(self):
        for forbidden in FORBIDDEN_INTERFACE_KEYS:
            self.assertNotIn(forbidden, self.interface)

        desc = self.interface.get("description", "")
        self.assertTrue(desc)
        self.assertNotIn("仅手动更新", desc)

        controller_names = [item.get("name") for item in self.interface.get("controller", [])]
        controller_types = [item.get("type") for item in self.interface.get("controller", [])]
        self.assertNotIn("PlayCover", controller_names)
        self.assertNotIn("PlayCover", controller_types)
        for res in self.interface.get("resource", []):
            self.assertNotIn("PlayCover", res.get("controller", []))

    def test_produce_hif_option_copy_and_i18n_fixes(self):
        options = self.produce_hif["option"]
        rechallenge_desc = options["HIF.本战1再挑战"]["description"]
        self.assertNotIn("顺位非第一", rechallenge_desc)
        self.assertIn("分数", rechallenge_desc)
        self.assertIn("重开分数线", rechallenge_desc)

        self.assertNotIn("HIF.手动输入培育次数", options)
        count_opt = options["HIF.培育次数"]
        self.assertEqual(count_opt["type"], "input")
        self.assertEqual(count_opt["label"], "$培育次数")
        self.assertEqual(count_opt["description"], "$培育次数说明")
        self.assertEqual(count_opt["pipeline_override"], {})
        self.assertEqual(len(count_opt["inputs"]), 1)
        self.assertEqual(count_opt["inputs"][0]["name"], "produce_times")
        self.assertEqual(count_opt["inputs"][0]["pipeline_type"], "string")

    def test_dead_nodes_and_legacy_orphan_assets_removed(self):
        shopping = _read_content_json("resource/base/pipeline/Shopping.json")
        work = _read_content_json("resource/base/pipeline/Work.json")
        self.assertNotIn("ShoppingBack", shopping)
        self.assertNotIn("WorkTimeAutoShowFlag", work)
        self.assertNotIn("WorkTimeAutoLiveFlag", work)

        removed_root_files = [
            "assets/resource/mfa_layout.json",
            "extensions/hif/namespace.json",
            "agent/main.py",
        ]
        for rel in removed_root_files:
            self.assertFalse((ROOT / rel).exists(), f"Dead/orphan file should be removed: {rel}")

        removed_content_images = [
            "resource/base/image/challenge_skip.png",
            "resource/base/image/challenge_star.png",
            "resource/base/image/date_change.png",
            "resource/base/image/decide_refused.png",
            "resource/base/image/downloading.png",
            "resource/base/image/gift.png",
            "resource/base/image/homeflag.png",
            "resource/base/image/idol.png",
            "resource/base/image/shopping_shortcoming.png",
        ]
        for rel in removed_content_images:
            self.assertFalse((CONTENT_ROOT / rel).exists(), f"Orphan image should be removed: {rel}")

        vscode_settings = ROOT / ".vscode/settings.json"
        if vscode_settings.is_file():
            vscode = vscode_settings.read_text(encoding="utf-8")
            self.assertNotIn("/assets/resource/mfa_layout.json", vscode)
            self.assertIn("/extensions/hif/first-run/resource/mfa_layout.json", vscode)


if __name__ == "__main__":
    unittest.main()
