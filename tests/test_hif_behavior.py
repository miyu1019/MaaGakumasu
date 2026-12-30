import sys
import json
import atexit
import types
import pathlib
import tempfile
import unittest
import itertools
import contextlib
import importlib.util
from types import SimpleNamespace
from unittest.mock import DEFAULT, MagicMock, patch, mock_open


class _Logger:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


utils = types.ModuleType("utils")
utils.logger = _Logger()
numpy = types.ModuleType("numpy")
numpy.arange = lambda start, stop, step: [
    start + index * step for index in range(int((stop - start) / step) + 1)
]
cv2 = types.ModuleType("cv2")
context_module = types.ModuleType("maa.context")
context_module.Context = object
action_module = types.ModuleType("maa.custom_action")
action_module.CustomAction = type("CustomAction", (), {"RunArg": object})
server_module = types.ModuleType("maa.agent.agent_server")
server_module.AgentServer = type(
    "AgentServer",
    (),
    {"custom_action": staticmethod(lambda _name: lambda cls: cls)},
)
STUB_MODULES = {
    "utils": utils,
    "numpy": numpy,
    "cv2": cv2,
    "maa": types.ModuleType("maa"),
    "maa.context": context_module,
    "maa.custom_action": action_module,
    "maa.agent": types.ModuleType("maa.agent"),
    "maa.agent.agent_server": server_module,
}

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ACTION_DIR = ROOT / "extensions/hif/agent/hif/action"
ACTION_MODULES = ("common", "battle_recognition", "battle_drink", "battle_decision", "battle",
                  "drinks", "deck", "shop", "schedule", "entry_recovery", "mid_events", "produce")
_LOADS = itertools.count()


def load_action_package(stub_modules):
    """Load the HIF action package in isolation (without hif/__init__ or reco) under stubbed maa modules."""
    name = f"hif_action_under_test_{next(_LOADS)}"
    spec = importlib.util.spec_from_file_location(
        name, ACTION_DIR / "__init__.py", submodule_search_locations=[str(ACTION_DIR)])
    package = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stub_modules):
        sys.modules[name] = package
        spec.loader.exec_module(package)
        modules = {module: sys.modules[f"{name}.{module}"] for module in ACTION_MODULES}
    return package, modules


PACKAGE, MODULES = load_action_package(STUB_MODULES)
PRODUCE = MODULES["produce"]          # aggregated exports (classes and shared helpers)
COMMON = MODULES["common"]
DECISION = MODULES["battle_decision"]


@contextlib.contextmanager
def hif_patch(name, new=DEFAULT, **kwargs):
    """patch.object for a module global, applied to every split action module that defines it."""
    owners = [module for module in MODULES.values() if name in vars(module)]
    if not owners:
        raise AttributeError(f"no HIF action module defines {name!r}")
    if new is DEFAULT:
        new = MagicMock(**kwargs)
    with contextlib.ExitStack() as stack:
        for module in owners:
            stack.enter_context(patch.object(module, name, new))
        yield new


def default_v1_cards_config():
    """Synthesize a v1 cards_priority.json fixture from defaults/strategy_v2.json for legacy-path regression tests."""
    from extensions.hif import strategy_v2
    v2 = json.loads((ROOT / "extensions/hif/defaults/strategy_v2.json").read_text(encoding="utf-8"))
    cat = strategy_v2.load_catalog()
    profs = strategy_v2.PROFESSIONS
    priority_profiles = {}
    preferred_profiles = {}
    swap_out_profiles = {}
    play_sequence_profiles = {}
    no_extra_turn_profiles = {}
    for prof in profs:
        view = strategy_v2.project_profession_view(v2["professions"][prof], prof, catalog=cat)
        priority_profiles[prof] = [
            {"key": e["key"], "template": "", "priority": e["priority"], "name": e["name"]}
            for e in view["battle"]["priority_entries"]
        ]
        preferred_profiles[prof] = [{"name": n} for n in view["acquisition"]["preferred_card_names"]]
        swap_out_profiles[prof] = list(view["acquisition"]["swap_out_card_names"])
        play_sequence_profiles[prof] = {
            src: {k: v for k, v in rule.items() if k in ("targets", "wait_turns", "wait_after_success", "target_policy", "drinks")}
            for src, rule in view["battle"]["followup_rules"].items()
        }
        no_extra_turn_profiles[prof] = list(view["battle"]["no_extra_turn_names"])
    return {
        "fallback": "suggestion",
        "match_threshold": 0.7,
        "unknown_priority_profiles": {"集中": v2["professions"]["集中"]["battle"]["unknown_priority"]},
        "use_condition_profiles": {p: {} for p in profs},
        "conditional_priority_profiles": {"全力": {}},
        "swap_out_priority_profiles": swap_out_profiles,
        "preferred_acquisition_profiles": preferred_profiles,
        "priority_profiles": priority_profiles,
        "recognition_profiles": {p: [e["key"] for e in priority_profiles[p]] for p in profs},
        "play_sequence_profiles": play_sequence_profiles,
        "no_extra_turn_profiles": no_extra_turn_profiles,
    }


# Regression fixtures must not depend on private runtime strategies or removed v1 default templates.
(ROOT / "temp").mkdir(exist_ok=True)
_DEFAULT_V1_TMPDIR = tempfile.TemporaryDirectory()
atexit.register(_DEFAULT_V1_TMPDIR.cleanup)
_DEFAULT_V1_CARDS_PATH = pathlib.Path(_DEFAULT_V1_TMPDIR.name) / "cards_priority.json"
_DEFAULT_V1_CARDS_PATH.write_text(json.dumps(default_v1_cards_config(), ensure_ascii=False), encoding="utf-8")
_ABSENT_V2_PATH = pathlib.Path(_DEFAULT_V1_TMPDIR.name) / "absent_strategy_v2.json"
COMMON.CARDS_PRIORITY_CONFIG_PATH = str(_DEFAULT_V1_CARDS_PATH)


class _Context:
    def __init__(self, nodes):
        self.nodes = nodes

    def get_node_data(self, name):
        return self.nodes.get(name, {})


class WantedCardSwapTest(unittest.TestCase):
    def setUp(self):
        # Legacy mock-context tests must stay isolated from packaged config/hif/strategy_v2.json.
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))

    def test_hif_move_reads_only_cropped_title_and_requires_full_name(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        title_image = object()
        crops = []

        class Image:
            def __getitem__(self, region):
                crops.append(region)
                return SimpleNamespace(copy=lambda: title_image)

        for text, expected in [
            ("脚光", "脚光"), ("脚光+", "脚光"), (" 腳 光 ＋ ", "脚光"),
            ("パフォーマンスの基本", None), ("国民的アイドル+", None),
            ("の基本好調2ターン集中+2", None), ("好調消費2ターン", None),
            ("脚", None), ("光+", None), ("脚光+集中+9", None), ("", None),
        ]:
            with self.subTest(text=text):
                def recognize(name, image, pipeline_override):
                    self.assertEqual(name, "ProduceHIF__ProduceRecognitionScore")
                    self.assertIs(image, title_image)
                    node = pipeline_override[name]
                    self.assertEqual(node["roi"], [0, 0, 410, 40])
                    self.assertEqual(node["expected"], action.MOVE_OCR_ALL)
                    return SimpleNamespace(hit=bool(text), filtered_results=[
                        SimpleNamespace(text=text, box=[0, 0, 100, 30])
                    ])

                context = SimpleNamespace(run_recognition=recognize)
                self.assertEqual(action._match_move_card_name(context, Image()), expected)
                self.assertEqual(crops[-1], (slice(105, 145), slice(190, 600)))

    def test_hif_move_joins_split_title_in_reading_order(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        image = SimpleNamespace(copy=lambda: object())

        class Image:
            def __getitem__(self, _region):
                return image

        context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
            hit=True, filtered_results=[
                SimpleNamespace(text="光+", box=[30, 0, 50, 30]),
                SimpleNamespace(text="脚", box=[0, 0, 30, 30]),
            ],
        ))
        self.assertEqual(action._match_move_card_name(context, Image()), "脚光")


    def test_interval_heal_uses_ten_plus_clicks_then_waits_for_shop(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._heal_plus_pos = lambda *_a: action.HEAL_PLUS_POS
        action._heal_button_pos = lambda *_a, cancel=False: action.HEAL_CANCEL_POS if cancel else action.HEAL_CONFIRM_POS
        clicks = []
        recognized = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)
        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                    wait=lambda: SimpleNamespace(get=lambda: object())
                )),
            ),
            get_node_data=lambda _name: {"enabled": True},
            run_recognition=lambda name, _image, **_kwargs: (
                recognized.append(name) or SimpleNamespace(hit=True)
            ),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._heal_before_customization(context))
        self.assertEqual(clicks, [action.HEAL_OPEN_POS] + [action.HEAL_PLUS_POS] * 10 + [action.HEAL_CONFIRM_POS])
        self.assertEqual(recognized, ["ProduceHIF__ProduceRecognitionScore"] + ["ProduceHIF__ProduceHIFCardCustomFlag"] * 4)

    def test_custom_entry_waits_for_select_page_before_scanning_cards(self):
        for scenes, succeeds, entries in (
            (["shop", "shop", "shop", "select", "select", "shop"], True, 2),
            (["shop", "transition", "select", "select", "shop"], True, 1),
            (["shop"], False, 3),
            (["transition"], False, 0),
        ):
            with self.subTest(scenes=scenes):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                action._heal_dialog_visible = lambda *_a: False
                action.BETWEEN_LIMIT = 3
                action._heal_before_customization = lambda _context: True
                action.custom_cards = {"目标卡": {"menu": ["已选项目"]}}
                action._load_custom_cards = lambda _profession: None
                action._read_left = lambda _context, image, roi: (
                    2 if (image == "shop" and roi == action.MAIN_LEFT_ROI)
                    or (image == "select" and roi == action.SELECT_LEFT_ROI) else None
                )
                clicks, scanned = [], []
                action._click = lambda _context, pos, delay=None: clicks.append(pos)

                def select(_context, image):
                    self.assertEqual(image, "select")
                    scanned.append(image)
                    action._done_all = True
                    return "back"

                action._handle_select = select
                frames = iter(scenes)
                context = SimpleNamespace(
                    tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                        post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(
                            get=lambda: next(frames, scenes[-1])
                        )),
                    )),
                    get_node_data=lambda _name: {},
                    run_recognition=lambda _name, image: SimpleNamespace(hit=image == "shop"),
                )
                with patch.object(COMMON.time, "sleep", return_value=None), \
                        patch.object(action, "_skip_customization", return_value=False), \
                        patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks"):
                    self.assertEqual(action._run_inner(context, None), succeeds)
                self.assertEqual(clicks.count(action.CUSTOMIZE_POS), entries)
                self.assertEqual(scanned, ["select"] if succeeds else [])
                self.assertEqual(clicks.count(action.TERMINATE_POS), int(succeeds))

    def test_heal_dialog_without_plus_cancels_without_confirming_or_clicking_old_plus(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._heal_dialog_visible = lambda *_a: True
        action._heal_plus_pos = lambda *_a: None
        action._heal_button_pos = lambda *_a, cancel=False: action.HEAL_CANCEL_POS if cancel else action.HEAL_CONFIRM_POS
        action._wait_heal_shop = lambda *_a: True
        clicks = []
        action._click = lambda _ctx, pos, **_kw: clicks.append(pos)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False), get_node_data=lambda _: {"enabled": True})
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._heal_before_customization(context))
        self.assertEqual(clicks, [action.HEAL_OPEN_POS, action.HEAL_CANCEL_POS])

    def test_heal_dialog_controls_are_located_by_recognition_not_fixed_points(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        context = SimpleNamespace(run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=True, box=[570, 910, 80, 80]))
        self.assertEqual(action._heal_plus_pos(context, object()), (610, 950))
        context.run_recognition = lambda *_a, **_kw: SimpleNamespace(hit=False, box=None)
        self.assertIsNone(action._heal_plus_pos(context, object()))
        self.assertIsNone(action._heal_button_pos(context, object()))

    def test_heal_cancel_unconfirmed_button_preserves_dialog_without_clicks(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._heal_dialog_visible = lambda *_a: True
        action._heal_button_pos = lambda *_a, **_kw: None
        action._click = lambda *_a, **_kw: self.fail("Unconfirmed cancel button must not be clicked")
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        with hif_patch("_hif_nonbattle_screencap", return_value=object()):
            self.assertFalse(action._cancel_heal_dialog(context))

    def test_interval_heal_cancels_if_confirmation_does_not_close_dialog(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._heal_plus_pos = lambda *_a: action.HEAL_PLUS_POS
        action._heal_button_pos = lambda *_a, cancel=False: action.HEAL_CANCEL_POS if cancel else action.HEAL_CONFIRM_POS
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)
        action._wait_heal_shop = unittest.mock.Mock(side_effect=[False, True])
        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                    wait=lambda: SimpleNamespace(get=lambda: object())
                )),
            ),
            get_node_data=lambda _name: {"enabled": True},
            run_recognition=lambda _name, _image, **_kwargs: SimpleNamespace(hit=True),
        )
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._heal_before_customization(context))
        self.assertEqual(clicks[-2:], [action.HEAL_CONFIRM_POS, action.HEAL_CANCEL_POS])

    def test_interval_heal_skips_immediately_on_full_health_notice(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        clicks, expected_texts = [], []
        action._click = lambda _context, pos, **_kw: clicks.append(pos)
        def recognize(name, _image, **kwargs):
            if name == "ProduceHIF__ProduceRecognitionScore":
                expected_texts.append(kwargs["pipeline_override"][name]["expected"])
                return SimpleNamespace(hit=expected_texts[-1] == "^体力は最大です$")
            return SimpleNamespace(hit=True)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False),
            get_node_data=lambda *_a: {"enabled": True}, run_recognition=recognize)
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._heal_before_customization(context))
        self.assertEqual(clicks, [action.HEAL_OPEN_POS])
        self.assertEqual(expected_texts, ["体力回復確認", "^体力は最大です$"])

    def test_full_health_notice_without_shop_does_not_advance(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._heal_dialog_visible = lambda *_a: False
        action._heal_full_health_visible = lambda *_a: True
        clicks = []
        action._click = lambda _context, pos, **_kw: clicks.append(pos)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False),
            get_node_data=lambda *_a: {"enabled": True},
            run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=False))
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), patch.object(COMMON.time, "sleep"):
            self.assertFalse(action._heal_before_customization(context))
        self.assertEqual(clicks, [action.HEAL_OPEN_POS])

    def test_stop_while_waiting_for_heal_dialog_prevents_further_actions(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._heal_dialog_visible = lambda *_a: False
        action._heal_full_health_visible = lambda *_a: False
        clicks = []
        action._click = lambda _context, pos, **_kw: clicks.append(pos)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False), get_node_data=lambda *_a: {"enabled": True})
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                patch.object(COMMON.time, "sleep", side_effect=lambda _: setattr(context.tasker, "stopping", True)):
            self.assertFalse(action._heal_before_customization(context))
        self.assertEqual(clicks, [action.HEAL_OPEN_POS])

    def test_interval_heal_retries_open_once_then_skips_if_still_closed(self):
        for opens_on_retry in (True, False):
            with self.subTest(opens_on_retry=opens_on_retry):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                action._heal_plus_pos = lambda *_a: action.HEAL_PLUS_POS
                action._heal_button_pos = lambda *_a, cancel=False: action.HEAL_CANCEL_POS if cancel else action.HEAL_CONFIRM_POS
                clicks = []
                ocr_calls = 0
                action._click = lambda _context, pos, delay=None: clicks.append(pos)

                def recognize(name, _image, **kwargs):
                    nonlocal ocr_calls
                    if name == "ProduceHIF__ProduceRecognitionScore":
                        if kwargs["pipeline_override"][name]["expected"] == "^体力は最大です$":
                            return SimpleNamespace(hit=False)
                        ocr_calls += 1
                        return SimpleNamespace(hit=opens_on_retry and ocr_calls > 6)
                    return SimpleNamespace(hit=True)

                context = SimpleNamespace(
                    tasker=SimpleNamespace(
                        stopping=False,
                        controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                            wait=lambda: SimpleNamespace(get=lambda: object())
                        )),
                    ),
                    get_node_data=lambda _name: {"enabled": True},
                    run_recognition=recognize,
                )
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(action._heal_before_customization(context))
                self.assertEqual(clicks[:2], [action.HEAL_OPEN_POS] * 2)
                self.assertEqual(clicks.count(action.HEAL_PLUS_POS), 10 if opens_on_retry else 0)
                self.assertEqual(ocr_calls, 7 if opens_on_retry else 12)

    def test_card_custom_switch_skips_saved_cards_but_keeps_shop_finish(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        saved_cards = {"目标卡": {"menu": ["已选项目"]}}
        action.custom_cards = saved_cards
        action._load_custom_cards = lambda _profession: None
        healed = []
        action._heal_before_customization = lambda _context: healed.append(True) or True
        action._click = lambda _context, pos, delay=None: clicks.append(pos)
        action._handle_select = lambda *_args: self.fail("关闭时不应进入选卡")
        clicks = []
        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                    wait=lambda: SimpleNamespace(get=lambda: object())
                )),
            ),
            get_node_data=lambda _name: {"enabled": False},
            run_recognition=lambda name, *_args, **_kwargs: SimpleNamespace(
                hit=name == "ProduceHIF__ProduceHIFCardCustomFlag"),
        )
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks") as buy:
            self.assertTrue(action._run_inner(context, None))
            buy.assert_called_once_with(context)
        self.assertEqual(healed, [True])
        self.assertEqual(action.custom_cards, saved_cards)
        self.assertEqual(action._queue, [])
        self.assertEqual(clicks, [action.TERMINATE_POS])

    def test_card_custom_switch_defaults_on_and_uses_saved_queue(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action.custom_cards = {"目标卡": {"menu": ["已选项目"]}}
        action._load_custom_cards = lambda _profession: None
        action._heal_before_customization = lambda _context: True
        observed = []
        action._handle_main = lambda _context, _image: observed.append((action._queue[:], action._done_all)) or "exit"
        context = SimpleNamespace(
            tasker=SimpleNamespace(
                stopping=False,
                controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                    wait=lambda: SimpleNamespace(get=lambda: object())
                )),
            ),
            get_node_data=lambda _name: {},
        )
        self.assertTrue(action._run_inner(context, None))
        self.assertEqual(observed, [(["目标卡"], False)])
        self.assertTrue(action._customization_enabled(SimpleNamespace(
            get_node_data=lambda _name: {"enabled": True}
        )))
        self.assertTrue(action._customization_enabled(SimpleNamespace(
            get_node_data=lambda _name: (_ for _ in ()).throw(RuntimeError("旧配置"))
        )))

    def test_custom_card_panel_ids_use_common_menu_columns(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            config = pathlib.Path(directory) / "config" / "hif"
            config.mkdir(parents=True)
            catalog = pathlib.Path(directory) / "catalog"
            catalog.mkdir()
            (catalog / "hif_customization_catalog.json").write_text(
                (ROOT / "extensions/hif/catalog/hif_customization_catalog.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (config / "hif_custom_card_selection.json").write_text(
                json.dumps({"version": 2, "profiles": {"集中": {"381": {"65": 3, "77": 3}, "719": {"28": 1}}}}), encoding="utf-8"
            )
            with hif_patch("BASE_DIR", directory), hif_patch("EXT_DIR", directory):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()

        self.assertEqual(list(action.custom_cards), ["ジャストアピール+", "リスキーチャンス+"])
        self.assertEqual(action.custom_cards["ジャストアピール+"]["card_id"], 381)
        action._cur_card = "ジャストアピール+"
        self.assertEqual(action._current_menu_items(_Context({})), [(140, 929), (580, 929)])
        action._cur_card = "リスキーチャンス+"
        self.assertEqual(action._current_menu_items(_Context({})), [(360, 929)])


    def test_custom_shop_stop_during_purchase_does_not_click_exit(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._done_all = True
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        context.run_recognition = lambda *_a: SimpleNamespace(hit=True)
        action._click = lambda *_a, **_kw: self.fail("停止购饮后不能点終了")
        def stop_during_purchase(_context):
            _context.tasker.stopping = True
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks", side_effect=stop_during_purchase):
            self.assertEqual(action._handle_main(context, object()), "stopped")

    def test_custom_shop_already_stopped_does_not_start_purchase(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._done_all = True
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=True))
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks") as purchase:
            self.assertEqual(action._handle_main(context, object()), "stopped")
        purchase.assert_not_called()

    def test_shop_click_helpers_do_not_submit_after_stop(self):
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=True, controller=SimpleNamespace(
            post_click=lambda *_a: self.fail("停止后不能提交商店点击"))))
        for cls in (PRODUCE.ProduceHIF__ProduceHIFConsultAuto, PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto):
            cls._click(context, (635, 1072))

    def test_custom_shop_stop_during_purchase_animation_does_not_continue_click(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        action._click = lambda *_a, **_kw: self.fail("购买动画中停止后不能点继续")
        with patch.object(COMMON.time, "sleep", side_effect=lambda _: setattr(context.tasker, "stopping", True)):
            self.assertFalse(action._wait_after_custom_end_exchange(context))

    def test_custom_only_heals_before_and_after_customization_then_exits(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action.custom_cards = {"目标卡": {"menu": []}}
        action._load_custom_cards = lambda *_a: None
        action._customization_enabled = lambda *_a: True
        action._read_left = lambda *_a: 1
        action._heal_before_customization = lambda *_a: events.append("heal") or True
        events = []
        def click(_context, pos, **_kw):
            events.append("customize" if pos == action.CUSTOMIZE_POS else "exit")
        action._click = click
        action._handle_select = lambda *_a: setattr(action, "_done_all", True) or "back"
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False), get_node_data=lambda *_a: {})
        shop = iter([False])
        context.run_recognition = lambda *_a: SimpleNamespace(hit=next(shop, True))
        action._heal_dialog_visible = lambda *_a: False
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                patch.object(COMMON.time, "sleep"), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "_buy_custom_end_drinks_enabled", return_value=False):
            self.assertTrue(action._run_inner(context, None))
        self.assertEqual(events, ["heal", "customize", "heal", "exit"])

    def test_disabled_interval_heal_does_not_click_before_exit(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._done_all = True
        clicks = []
        action._click = lambda _context, pos, **_kw: clicks.append(pos)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False), get_node_data=lambda *_a: {"enabled": False})
        context.run_recognition = lambda *_a: SimpleNamespace(hit=True)
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks"):
            self.assertEqual(action._handle_main(context, object()), "exit")
        self.assertEqual(clicks, [action.TERMINATE_POS])

    def test_uncertain_post_custom_heal_stops_without_exit_or_replaying_purchase(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._load_custom_cards = lambda *_a: None
        action._customization_enabled = lambda *_a: True
        heal_results = iter([True, False])
        action._heal_before_customization = lambda *_a: next(heal_results)
        action._click = lambda *_a, **_kw: self.fail("回血结果不明不能退出")
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False), get_node_data=lambda *_a: {})
        context.run_recognition = lambda *_a: SimpleNamespace(hit=True)
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                hif_patch("_hif_timeout", return_value=False) as timeout, \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks") as buy:
            self.assertFalse(action._run_inner(context, None))
        buy.assert_called_once_with(context)
        self.assertEqual(timeout.call_args.args[2], "离店前回体")

    def test_stop_during_post_custom_heal_prevents_exit(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._done_all = True
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        context.run_recognition = lambda *_a: SimpleNamespace(hit=True)
        def heal(_context):
            _context.tasker.stopping = True
            return True
        action._heal_before_customization = heal
        action._click = lambda *_a, **_kw: self.fail("停止后不能退出商店")
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks"):
            self.assertEqual(action._handle_main(context, object()), "stopped")

    def test_only_interval_heal_enabled_heals_once_then_exits(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._load_custom_cards = lambda *_a: None
        action._customization_enabled = lambda *_a: False
        events = []
        action._heal_before_customization = lambda *_a: events.append("heal") or True
        action._click = lambda *_a, **_kw: events.append("exit")
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False), get_node_data=lambda *_a: {})
        context.run_recognition = lambda *_a: SimpleNamespace(hit=True)
        with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "_buy_custom_end_drinks_enabled", return_value=False):
            self.assertTrue(action._run_inner(context, None))
        self.assertEqual(events, ["heal", "exit"])

    def test_custom_card_stop_skips_exit_clicks(self):
        PRODUCE._hif_recovery.reset(None)
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action.custom_cards = {}
        action._load_custom_cards = lambda _profession: None
        action.STEP_LIMIT = 0  # Exercise the exit path without UI recognition.
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=True))
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)

        self.assertTrue(action._run_inner(context, None))
        self.assertEqual(clicks, [])

        context.tasker.stopping = False

        def stop_after_back(_context, pos, delay=None):
            clicks.append(pos)
            context.tasker.stopping = True

        action._click = stop_after_back
        with patch.object(COMMON.time, "sleep", return_value=None), hif_patch("_hif_observe_result", return_value=True):
            self.assertTrue(action._run_inner(context, None))
        self.assertEqual(clicks, [action.TERMINATE_POS])

        context.tasker.stopping = False
        clicks.clear()
        action._click = lambda _context, pos, delay=None: clicks.append(pos)
        with patch.object(COMMON.time, "sleep", return_value=None), hif_patch("_hif_observe_result", return_value=True):
            self.assertTrue(action._run_inner(context, None))
        self.assertEqual(clicks, [action.TERMINATE_POS])

    def test_custom_card_reload_selection_saved_after_action_creation(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            config = pathlib.Path(directory) / "config" / "hif"
            config.mkdir(parents=True)
            catalog = pathlib.Path(directory) / "catalog"
            catalog.mkdir()
            (catalog / "hif_customization_catalog.json").write_text(
                (ROOT / "extensions/hif/catalog/hif_customization_catalog.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            selection = config / "hif_custom_card_selection.json"
            selection.write_text(json.dumps({"version": 2, "profiles": {"集中": {"381": {"65": 1}}}}), encoding="utf-8")
            with hif_patch("BASE_DIR", directory), hif_patch("EXT_DIR", directory):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                self.assertEqual(list(action.custom_cards), ["ジャストアピール+"])
                selection.write_text(json.dumps({"version": 2, "profiles": {"集中": {"719": {"28": 1}}}}), encoding="utf-8")
                action.STEP_LIMIT = 0
                action._heal_before_customization = lambda *_a: True
                context = SimpleNamespace(tasker=SimpleNamespace(stopping=True))
                self.assertTrue(action._run_inner(context, None))
                self.assertEqual(action._queue, ["リスキーチャンス+"])


    def test_custom_card_selection_and_queue_are_scoped_to_task_profession(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            config = pathlib.Path(directory) / "config" / "hif"
            config.mkdir(parents=True)
            catalog = pathlib.Path(directory) / "catalog"
            catalog.mkdir()
            (catalog / "hif_customization_catalog.json").write_text(
                (ROOT / "extensions/hif/catalog/hif_customization_catalog.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            selection = config / "hif_custom_card_selection.json"
            saved = {
                "cards": {"719": [28]},  # 不分职业的旧全局名单不再读取。
                "profiles": {
                    "集中": {"381": {"65": 1}},
                    "全力": {"381": {"77": 2, "65": 0}},
                    "好调": {"719": {"28": 1}},
                    "元気": {"719": [28]},  # 旧勾选数组忽略。
                },
            }
            selection.write_text(json.dumps(saved), encoding="utf-8")
            with hif_patch("BASE_DIR", directory), hif_patch("EXT_DIR", directory):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                action.STEP_LIMIT = 0
                action._heal_before_customization = lambda _context: True
                for index, profession in PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_BY_MAX_HIT.items():
                    with self.subTest(profession=profession):
                        context = _Context({"ProduceHIF__ProduceHIFProfessionFlag": {"max_hit": index}})
                        context.tasker = SimpleNamespace(stopping=True)
                        self.assertTrue(action._run_inner(context, None))
                        expected = {card: [int(option) for option, count in targets.items() if count > 0]
                                    for card, targets in saved["profiles"].get(profession, {}).items()
                                    if isinstance(targets, dict)}
                        self.assertEqual(
                            {str(card["card_id"]): [item["id"] for item in card["menu"]]
                             for card in action.custom_cards.values()}, expected,
                        )
                        self.assertEqual(action._queue, list(action.custom_cards))
                self.assertEqual(json.loads(selection.read_text(encoding="utf-8")), saved)


    def test_custom_card_uses_visible_pending_card_once_then_rescans(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._queue = ["全身全霊", "セッティング", "出演"]
        action._cur_card = "全身全霊"
        action._card_selected = True
        action._try_idx = 6
        action._match_card_name = lambda *_args: "セッティング"
        action._wait_selected_card = lambda context, image: ("ready", action._match_card_name(context, image))
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)

        self.assertEqual(action._handle_select(None, object()), "detail")
        self.assertEqual(action._cur_card, "セッティング")
        self.assertEqual(clicks, [action.DO_CUSTOMIZE_POS])
        self.assertEqual(action.done_cards, set())

        action.custom_cards = {"セッティング": {"menu": [{"id": 1, "name": "项目", "pos": (100, 900), "target": 1}]}}
        action._read_custom_counts = lambda *_args: {1: 1}
        action._read_total = lambda *_args: 0
        action._confirm_completed = lambda *_args: False
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        self.assertEqual(action._handle_detail_execute(context, object()), "list")
        self.assertEqual(action.done_cards, {"セッティング"})
        self.assertEqual(action._cur_card, "全身全霊")

        action._card_selected = True
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(action._handle_select(None, object()), "pick")
        self.assertEqual(clicks[-1], action.CARD_GRID[1])
        self.assertEqual(action._queue_idx, 1)

        action._match_card_name = lambda *_args: "出演"
        self.assertEqual(action._handle_select(None, object()), "detail")
        self.assertEqual(action._cur_card, "出演")
        self.assertEqual(action._queue, ["セッティング", "出演", "全身全霊"])

    def test_custom_card_completed_at_list_end_is_logged_and_not_resubmitted(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._queue = ["届いて！+", "ファンシーチャーム+"]
        action._queue_idx = 1
        action._cur_card = "ファンシーチャーム+"
        action.done_cards = {"届いて！+"}
        action._card_selected = True
        action._try_idx = len(action.CARD_GRID) - 1
        action._wait_selected_card = lambda *_args: ("ready", "届いて！+")
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)
        with patch.object(COMMON.logger, "info", create=True) as log:
            self.assertEqual(action._handle_select(None, object()), "back")
        self.assertTrue(any("「届いて！+」已完成，跳过，不重复定制" in call.args[0]
                            for call in log.call_args_list))
        self.assertEqual(clicks, [action.BACK_POS])
        self.assertEqual(action.done_cards, {"届いて！+"})
        self.assertEqual(action.skipped_cards, {"ファンシーチャーム+": "当前列表未找到可定制目标"})

    def test_custom_card_missing_targets_stop_after_one_scan(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._queue = ["全身全霊", "セッティング"]
        action._cur_card = "全身全霊"
        action._match_card_name = lambda *_args: "非目标卡"
        action._wait_selected_card = lambda context, image: ("ready", action._match_card_name(context, image))
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)

        action._card_selected = True
        action._try_idx = len(action.CARD_GRID) - 1
        self.assertEqual(action._handle_select(None, object()), "back")
        self.assertTrue(action._done_all)
        self.assertEqual(action.done_cards, set())
        self.assertEqual(set(action.skipped_cards), {"全身全霊", "セッティング"})
        self.assertEqual(set(action.skipped_cards.values()), {"当前列表未找到可定制目标"})
        self.assertEqual(clicks, [action.BACK_POS])

    def test_custom_card_stops_before_greyed_out_tail(self):
        class CardRegion:
            size = 1

            def __init__(self, enabled):
                self.enabled = enabled

            def max(self, axis):
                assert axis == 2
                return self

            def __gt__(self, threshold):
                assert threshold == 180
                return SimpleNamespace(mean=lambda: 0.95 if self.enabled else 0.0)

            def mean(self):
                return 210 if self.enabled else 90

        class CardImage:
            shape = (1280, 720, 3)

            def __getitem__(self, slices):
                x = slices[1].start + 32
                y = slices[0].start + 32
                return CardRegion(y == 624)

        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._queue = ["積み重ね+"]
        action._card_selected = True
        action._try_idx = 3
        action._match_card_name = lambda *_args: "非目标卡"
        action._wait_selected_card = lambda context, image: ("ready", action._match_card_name(context, image))
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)

        self.assertEqual(action._next_selectable_card(CardImage(), 0), 0)
        self.assertEqual(action._next_selectable_card(CardImage(), 4), len(action.CARD_GRID))
        self.assertEqual(action._handle_select(None, CardImage()), "back")
        self.assertEqual(clicks, [action.BACK_POS])
        self.assertTrue(action._done_all)

    def test_custom_unconfirmed_slot_screenshot_uses_fresh_frame_and_slot_number(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._try_idx = 4
        fresh = object()
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: fresh)))))
        saved = []
        cv = SimpleNamespace(imwrite=lambda path, image: saved.append((path, image)) or True)
        with hif_patch("cv2", cv), patch.object(COMMON.os, "makedirs"), \
                patch.object(COMMON.time, "time_ns", return_value=123):
            action._save_unconfirmed_slot(context)
        self.assertEqual(pathlib.Path(saved[0][0]).name, "123-slot-5.png")
        self.assertEqual(pathlib.Path(saved[0][0]).parent, ROOT / "debug/custom/hif_custom_unconfirmed")
        self.assertIs(saved[0][1], fresh)

    def test_custom_unconfirmed_slot_stop_prevents_screenshot_capture(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=True, controller=SimpleNamespace(
            post_screencap=lambda: self.fail("停止后不能继续截图"))))
        action._save_unconfirmed_slot(context)

    def test_custom_unconfirmed_slot_screenshot_failure_does_not_stop_scanning(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._card_selected = True
        action._wait_selected_card = lambda *_a: ("failed", None)
        advanced = []
        action._advance_select_candidate = lambda *_a: advanced.append(True) or "pick"
        def broken_capture():
            raise RuntimeError("capture failed")
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(post_screencap=broken_capture)))
        self.assertEqual(action._handle_select(context, object()), "pick")
        self.assertEqual(advanced, [True])

    def test_custom_card_non_target_and_unconfirmed_selection_advance_without_customizing(self):
        for result, expected in ((("ready", "プライド+"), "pick"), (("failed", None), "pick")):
            with self.subTest(result=result):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                action._queue = ["スポットライト+"]
                action._card_selected = True
                action._wait_selected_card = lambda *_args: result
                clicks = []
                action._click = lambda _context, pos, **_kwargs: clicks.append(pos)
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertEqual(action._handle_select(None, object()), expected)
                self.assertEqual(clicks, [action.CARD_GRID[1]])
                self.assertEqual(action._unconfirmed_slots, [0] if result[0] == "failed" else [])
                self.assertEqual(action.skipped_cards, {})

    def test_custom_card_does_not_guess_unrelated_name_by_weak_similarity(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action.custom_cards = {"アイドルになります+": {}}
        action._match_card_face = lambda *_args: None
        context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
            hit=True, filtered_results=[SimpleNamespace(text="アイドル魂+")]
        ))
        self.assertEqual(action._match_card_name(context, object()), "アイドル魂+")
        action._catalog_card_names = {}
        self.assertIsNone(action._match_card_name(context, object()))

    def test_custom_card_partial_names_are_logged_as_unconfirmed_when_skipped(self):
        for raw, skip in (("私がスター+", True), (" 天 賦 の 才 ＋ ", True),
                          ("成長痛", False), ("止められない想", False), ("", False)):
            with self.subTest(raw=raw):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                action.custom_cards = {"スポットライト+": {}}
                action._queue = ["スポットライト+"]
                action._card_selected = True
                action._match_card_face = lambda *_args: None
                # These routing assertions start after the selection wait; its frame guards have separate tests.
                def confirmed(context, image):
                    card = action._match_card_name(context, image)
                    return ("ready", card) if card is not None else ("failed", None)
                action._wait_selected_card = confirmed
                clicks = []
                action._click = lambda _ctx, pos, **_kw: clicks.append(pos)
                context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
                    hit=bool(raw), filtered_results=[SimpleNamespace(text=raw)]
                ))
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertEqual(action._handle_select(context, object()), "pick")
                self.assertEqual(clicks, [action.CARD_GRID[1]])
                self.assertEqual(action._unconfirmed_slots, [] if skip else [0])

    def test_custom_execution_waits_without_resubmitting(self):
        for frames, result, completed, reason in (
            ([(None, True, False), (None, True, False), (None, True, False),
              (None, False, False), (None, False, False)], "list", True, ""),
            ([(None, True, False), (None, True, False),
              (None, False, False)], "failed", False, "执行结果未确认"),
            ([(None, False, False), (None, True, False), (None, True, False), (None, True, False),
              (None, False, True), (None, False, True), (None, False, True)], "list", True, ""),
            ([(None, False, False), (0, False, False), (0, False, False)], "list", True, ""),
            ([(None, False, False), (1, False, False), (1, False, False)], "execute", False, ""),
            ([(None, False, False)], "failed", False, "执行结果未确认"),
            ([(2, False, False)], "failed", False, "连续不减少"),
        ):
            with self.subTest(frames=frames):
                PRODUCE._hif_recovery.reset(None)
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                action._queue = ["目标卡+"]
                action._cur_card = "目标卡+"
                action.custom_cards = {"目标卡+": {"menu": [{"pos": (360, 929), "id": 24, "name": "项目", "index": 1, "max": 1, "target": 1}]}}
                action._read_custom_counts = lambda *_args: {24: 0}
                clicks = []
                action._click = lambda _context, pos, delay=None: clicks.append(pos)
                action._read_total = lambda _context, image: image[0]
                action._confirm_completed = lambda _context, image: image[1]
                action._at_custom_limit = lambda _context, image: image[2]
                clock = [0.0]
                remaining = iter(frames[1:])
                context = SimpleNamespace(tasker=SimpleNamespace(
                    stopping=False, controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                        wait=lambda: SimpleNamespace(get=lambda: next(remaining, frames[-1]))
                    )),
                ))
                initial = 1 if completed else 2
                with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                        patch.object(COMMON.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)):
                    self.assertEqual(action._handle_detail_execute(context, (initial, False, False)), "confirm")
                    self.assertEqual(action._handle_execution_confirmation(context, frames[0]), result)
                self.assertEqual(clicks.count(action.EXEC_POS), 1)
                self.assertEqual(clicks.count((360, 929)), 1)
                self.assertEqual(action.done_cards, {"目标卡+"} if completed else set())
                if result == "failed":
                    self.assertIsNotNone(action._pending_option)
                    self.assertNotIn(action.BACK_TO_LIST_POS, clicks)
                elif reason:
                    self.assertIn(reason, action.skipped_cards["目标卡+"])
                self.assertLessEqual(clock[0], 10.0)

    def test_custom_multiple_operations_require_confirmed_decrease(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._queue = ["目标卡+"]
        action._cur_card = "目标卡+"
        action.custom_cards = {"目标卡+": {"menu": [
            {"pos": (140, 929), "id": 1, "name": "项目1", "index": 0, "max": 1, "target": 1},
            {"pos": (360, 929), "id": 2, "name": "项目2", "index": 1, "max": 1, "target": 1},
        ]}}
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)
        action._read_custom_counts = lambda *_args: {item["id"]: action._option_counts.get(item["id"], 0) for item in action.custom_cards["目标卡+"]["menu"]}
        action._read_total = lambda _context, image: image
        action._confirm_completed = lambda *_args: False
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: next(images)))
        )))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(action._handle_detail_execute(context, 2), "confirm")
            images = iter([1, 1])
            self.assertEqual(action._handle_execution_confirmation(context, 1), "execute")
            self.assertEqual(action._handle_detail_execute(context, 1), "confirm")
            images = iter([0, 0])
            self.assertEqual(action._handle_execution_confirmation(context, 0), "list")
        self.assertEqual(clicks, [(140, 929), action.EXEC_POS, (360, 929), action.EXEC_POS, action.BACK_TO_LIST_POS])
        self.assertEqual(action.done_cards, {"目标卡+"})

    def test_custom_unreadable_initial_total_waits_before_first_submission(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._cur_card = "目标卡+"
        action.custom_cards = {"目标卡+": {"menu": [{"pos": (360, 929), "id": 24, "name": "项目", "index": 1, "max": 1, "target": 1}]}}
        clicks = []
        action._click = lambda _context, pos, delay=None: clicks.append(pos)
        action._read_custom_counts = lambda *_args: {item["id"]: action._option_counts.get(item["id"], 0) for item in action.custom_cards["目标卡+"]["menu"]}
        action._read_total = lambda _context, image: image
        action._confirm_completed = lambda *_args: False
        frames = iter([1, 1, 1])
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: next(frames)))
        )))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(action._handle_detail_execute(context, None), "confirm")
            self.assertEqual(action._handle_execution_confirmation(context, None), "execute")
            self.assertEqual(clicks, [])
            self.assertEqual(action._handle_detail_execute(context, 1), "confirm")
        self.assertEqual(clicks, [(360, 929), action.EXEC_POS])

    def test_custom_confirmation_stop_prevents_cleanup_clicks(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        action._confirm_completed = lambda *_args: False
        action._read_total = lambda *_args: None
        action._at_custom_limit = lambda *_args: False
        clicks = []
        action._click = lambda *_args: clicks.append(True)
        with patch.object(COMMON.time, "sleep", side_effect=lambda _seconds: setattr(context.tasker, "stopping", True)):
            self.assertEqual(action._handle_execution_confirmation(context, object()), "stopped")
        self.assertEqual(clicks, [])
        self.assertEqual(action.done_cards, set())
        self.assertEqual(action.skipped_cards, {})

    def test_custom_success_requires_current_card_text_not_just_white(self):
        # Lightweight array stand-in keeps this test independent of installed numpy.
        class Pixels:
            def __getitem__(self, _key): return self
            def astype(self, _kind): return self
            def __sub__(self, _other): return self
            def __gt__(self, _other): return self
            def __lt__(self, _other): return self
            def __and__(self, _other): return self
            def mean(self): return 1.0
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        for card, text, expected in (
            ("精神統一+", "精神統ー+をカスタマイズしました", True),
            ("デイドリーミング+", "デイドリ一ミング+をカスタマイズしました", True),
            ("デイドリーミング+", "デイドリ一ミング++をカスタマイズしました", False),
            ("ヘアメイク+", "へアメイク+をカスタマイズしました", True),
            ("精神統一+", "精神統ニ+をカスタマイズしました", False),
            ("輝くキミへ+", "輝くキミヘ+をカスタマイズしました", True),
            ("輝くキミへ++", "輝くキミヘ++をカスタマイズしました", True),
            ("輝くキミへ+", "輝くキミヘ++をカスタマイズしました", False),
            ("輝くキミへ+", "別の輝くキミヘ+をカスタマイズしました", False),
            ("精神統一+", "輝くキミヘ+をカスタマイズしました", False),
            ("仕切り直し+", "", False),
            ("仕切り直し+", "通常の白い画面", False),
            ("仕切り直し+", "びしっとキメ顔+をカスタマイズしました", False),
            ("仕切り直し+", "仕切り直し+をカスタマイズしました", True),
            # 15:39 and 16:38 feedback OCR: full-width punctuation changed after animation.
            ("届いて！+", "届いて!+をカスタマイズしました", True),
            ("届いて！+", "届いて！+をカスタマイズしました", True),
            ("届いて！+", "届いて！＋ を カスタマイズしました", True),
            ("届いて！+", "届いて!++をカスタマイズしました", False),
            ("届いて！+", "別の届いて!+をカスタマイズしました", False),
        ):
            action._cur_card = card
            context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=text)]
            ))
            with patch.object(numpy, "maximum", side_effect=lambda left, _right: left, create=True), \
                    patch.object(numpy, "minimum", side_effect=lambda left, _right: left, create=True):
                self.assertEqual(action._confirm_completed(context, Pixels()), expected)

    def test_custom_success_joins_wrapped_bubble_in_reading_order(self):
        class Pixels:
            def __getitem__(self, _key): return self
            def astype(self, _kind): return self
            def __sub__(self, _other): return self
            def __gt__(self, _other): return self
            def __lt__(self, _other): return self
            def __and__(self, _other): return self
            def mean(self): return 1.0
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._cur_card = "デイドリーミング+"
        first = SimpleNamespace(text="デイドリーミング+をカスタマイズしま", box=[118, 972, 470, 31])
        second = SimpleNamespace(text="した", box=[117, 1011, 59, 36])
        sparkle = SimpleNamespace(text="十", box=[649, 1019, 18, 18])
        outside = SimpleNamespace(text="した", box=[117, 1110, 59, 36])
        wrong = SimpleNamespace(text="別のデイドリーミング+をカスタマイズしま", box=[118, 972, 470, 31])
        different_upgrade = SimpleNamespace(text="デイドリーミング++をカスタマイズしま", box=[118, 972, 470, 31])
        for fragments, expected in (
            ([first, second, sparkle], True),
            ([second, sparkle, first], True),
            ([first], False),
            ([first, outside], False),
            ([wrong, second], False),
            ([different_upgrade, second], False),
        ):
            context = SimpleNamespace(run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=True, filtered_results=fragments))
            with self.subTest(expected=expected, texts=[item.text for item in fragments]), \
                    patch.object(numpy, "maximum", side_effect=lambda left, _right: left, create=True), \
                    patch.object(numpy, "minimum", side_effect=lambda left, _right: left, create=True):
                self.assertEqual(action._confirm_completed(context, Pixels()), expected)

    def test_full_power_zenshin_zenrei_template_and_priority(self):
        config = default_v1_cards_config()
        # Exercise editable full-power support with synthetic data. Public defaults
        # intentionally contain only the concentration profession.
        zenshin = {"key": "全身全霊+", "priority": 10, "template": "hif/cards/zenshin_zenrei_hand.png"}
        config["priority_profiles"]["全力"] = [zenshin]
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / 'cards_priority.json'
            path.write_text(json.dumps(config), encoding='utf-8')
            with hif_patch('CARDS_PRIORITY_CONFIG_PATH', str(path)):
                action._load_config("全力")
        self.assertEqual(action.priority_index["全身全霊+"], zenshin["priority"])
        self.assertIn("全身全霊", action._hif_name_index)
        card_images = json.loads(
            (ROOT / "extensions/hif/catalog/hif_priority_card_images.json").read_text(encoding="utf-8")
        )
        icon_id = card_images["全身全霊+"]
        self.assertTrue(
            (COMMON.hif_resource_root() / f"image/hif/hif_card_icons/{icon_id}.webp").exists()
        )

    def test_hif_card_templates_follow_current_profession(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        config = default_v1_cards_config()
        profiles = config["priority_profiles"]
        for profession in cards.PROFESSION_BY_MAX_HIT.values():
            cards._load_config(profession)
            priority_keys = [entry["key"] for entry in profiles[profession]]
            for key in priority_keys:
                self.assertIn(cards._hif_card_name(key), cards._hif_name_index)
            self.assertEqual(set(cards.priority_index), set(priority_keys))

        cards._load_config("集中")
        self.assertNotIn("ジャストアピール+", cards.priority_index)
        self.assertNotIn("眠気", cards.priority_index)
        box = [265, 884, 180, 250]
        memory_context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
            hit=True, filtered_results=[SimpleNamespace(text="わたしだけの思")]
        ))
        self.assertEqual(cards._identify_by_name(memory_context, object(), box), "わたしだけの思い出+")

        config['priority_profiles']['全力'] = [
            {'key': 'ジャストアピール+', 'priority': 7, 'template': 'hif/cards/just_appeal_hand.png'},
            {'key': '眠気', 'priority': 99, 'template': 'hif/cards/nemuke_hand.png'},
        ]
        config['recognition_profiles']['全力'] = ['ジャストアピール+', '眠気']
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / 'cards_priority.json'
            path.write_text(json.dumps(config), encoding='utf-8')
            with hif_patch('CARDS_PRIORITY_CONFIG_PATH', str(path)):
                cards._load_config("全力")
        self.assertNotIn("わたしだけの思い出+", cards.priority_index)
        self.assertIn(cards._hif_card_name("眠気"), cards._hif_name_index)
        configured_rank = next(
            item["priority"] for item in profiles["全力"] if item["key"] == "ジャストアピール+"
        )
        self.assertEqual(cards.priority_index["ジャストアピール+"], configured_rank)
        context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
            hit=True, filtered_results=[SimpleNamespace(text="ジャストアピール+")]
        ))
        self.assertEqual(cards._identify_card(context, object(), box)[0], "ジャストアピール+")

    def test_removing_priority_keeps_card_recognition(self):
        config = default_v1_cards_config()
        key = config["priority_profiles"]["集中"][0]["key"]
        config["priority_profiles"]["集中"] = [
            item for item in config["priority_profiles"]["集中"] if item["key"] != key
        ]
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as folder:
            path = pathlib.Path(folder) / "cards_priority.json"
            path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
                cards._load_config("集中")
        self.assertNotIn(key, cards.priority_index)
        self.assertEqual(cards._hif_name_index.get(cards._hif_card_name(key)), [key])

    def test_strong_profession_uses_its_pointer_template(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards.profession = "強気"
        overrides = []

        def recognize(*_args, **kwargs):
            override = kwargs["pipeline_override"]["ProduceHIF__ProduceIdentityMatch"]
            overrides.append(override)
            if override["template"] == "hif/hud_buffs/stance_strength.png":
                return SimpleNamespace(hit=True, best_result=SimpleNamespace(box=[10, 238, 56, 56], score=0.97))
            return SimpleNamespace(hit=False)

        context = SimpleNamespace(run_recognition=recognize)
        self.assertEqual(cards._read_active_pointer_state(context, object()), "強気")
        matched = [ov for ov in overrides if ov["template"] == "hif/hud_buffs/stance_strength.png"]
        self.assertEqual(len(matched), 1)
        self.assertTrue(matched[0]["green_mask"])
        self.assertEqual(matched[0]["method"], 10001)
        self.assertEqual(matched[0]["roi"], [0, 232, 84, 68])
        self.assertEqual(cards._active_pointer_box, [10, 238, 56, 56])
        self.assertTrue((COMMON.hif_resource_root() / "image/hif/hud_buffs/stance_strength.png").exists())

    def test_conserve_pointer_uses_current_state_icon(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        overrides = []

        def recognize(*_args, **kwargs):
            override = kwargs["pipeline_override"]["ProduceHIF__ProduceIdentityMatch"]
            overrides.append(override)
            self.assertEqual(override["roi"], [0, 232, 84, 68])
            self.assertTrue(override["green_mask"])
            self.assertEqual(override["method"], 10001)
            if override["template"] == "hif/hud_buffs/stance_preservation.png":
                return SimpleNamespace(hit=True, best_result=SimpleNamespace(box=[10, 238, 56, 56], score=0.99))
            return SimpleNamespace(hit=False)

        self.assertEqual(cards._read_active_pointer_state(SimpleNamespace(run_recognition=recognize), object()), "温存")
        self.assertIn("hif/hud_buffs/stance_preservation.png", [ov["template"] for ov in overrides])
        self.assertTrue((COMMON.hif_resource_root() / "image/hif/hud_buffs/stance_preservation.png").exists())

    def test_wind_card_is_allowed_on_strong_pointer_only_in_last_turn(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._load_config("全力")
        cards.use_conditions["わたしは、風！+"] = [
            {"state": "全力", "remaining_turns_lte": 3},
            {"state": "強気", "remaining_turns_lte": 1},
        ]
        wind = [{
            "key": "わたしは、風！+",
            "box": [100, 884, 180, 248],
            "score": 1.0,
            "conf": 0.9,
        }]

        cards._active_pointer_state = "強気"
        cards._last_turn_count = 2
        self.assertEqual(cards._decide_full_power(wind)["type"], "skip")
        cards._last_turn_count = 1
        self.assertEqual(cards._decide_full_power(wind)["key"], "わたしは、風！+")

        cards._active_pointer_state = "全力"
        cards._last_turn_count = 3
        self.assertEqual(cards._decide_full_power(wind)["key"], "わたしは、風！+")
        cards._last_turn_count = 4
        self.assertEqual(cards._decide_full_power(wind)["type"], "skip")
        cards._active_pointer_state = "温存"
        cards._last_turn_count = 1
        self.assertEqual(cards._decide_full_power(wind)["type"], "skip")

    def test_three_use_condition_groups_match_any_complete_group(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.profession = "強気"
        action.use_conditions = {"受限卡+": [
            {"state": "全力", "remaining_turns_lte": 3},
            {"state": "強気", "remaining_turns_lte": 1},
            {"state": "温存", "remaining_turns_lte": 2},
        ]}
        for state, turns, expected in [
            ("全力", 4, False), ("全力", 3, True),
            ("強気", 2, False), ("強気", 1, True),
            ("温存", 2, True), ("温存", 3, False),
            (None, 1, False), ("温存", None, False),
        ]:
            with self.subTest(state=state, turns=turns):
                action._active_pointer_state = state
                action._last_turn_count = turns
                self.assertEqual(action._allowed_by_use_conditions("受限卡+"), expected)

    def test_use_turn_limit_filters_cards_in_every_profession(self):
        card = {"key": "受限卡+", "box": [100, 884, 180, 248], "score": 1.0, "conf": 0.9}
        for profession in PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_BY_MAX_HIT.values():
            with self.subTest(profession=profession):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                action.profession = profession
                action.priority_index[card["key"]] = 0
                action.use_conditions = {card["key"]: [{"remaining_turns_lte": 3}]}
                action._last_turn_count = 4
                self.assertEqual(action._decide(None, [card])["type"], "skip")
                action._last_turn_count = 3
                self.assertEqual(action._decide(None, [card])["key"], card["key"])
                action._last_turn_count = None
                self.assertFalse(action._allowed_by_use_conditions(card["key"]))

    def test_full_power_has_no_implicit_use_conditions(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            config = default_v1_cards_config()
            config["use_condition_profiles"] = {}
            path = pathlib.Path(directory) / "cards_priority.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                action._load_config("全力")
        self.assertEqual(action.use_conditions, {})
        action._active_pointer_state = "全力"
        wind = [{"key": "わたしは、風！+", "box": [100, 884, 180, 248], "conf": 0.9}]
        action._last_turn_count = 4
        self.assertEqual(action._decide_full_power(wind)["key"], "わたしは、風！+")
        action.use_conditions["わたしは、風！+"] = [{"state": "全力", "remaining_turns_lte": 5}]
        self.assertEqual(action._decide_full_power(wind)["key"], "わたしは、風！+")

        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            config = default_v1_cards_config()
            config["use_condition_profiles"]["全力"]["わたしは、風！+"] = []
            path = pathlib.Path(directory) / "cards_priority.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                action._load_config("全力")
        self.assertEqual(action.use_conditions["わたしは、風！+"], [])

    def test_habatake_state_rule_can_be_changed_or_cleared(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("全力")
        card = [{"key": "羽ばたけ！+", "box": [100, 884, 180, 248], "conf": 0.9}]
        action._active_pointer_state = "強気"
        action.use_conditions["羽ばたけ！+"] = [{"state": "全力"}]
        self.assertEqual(action._decide_full_power(card)["type"], "skip")
        action.use_conditions["羽ばたけ！+"] = [{"state": "強気"}]
        self.assertEqual(action._decide_full_power(card)["key"], "羽ばたけ！+")
        action._active_pointer_state = "温存"
        action.use_conditions["羽ばたけ！+"] = []
        self.assertEqual(action._decide_full_power(card)["key"], "羽ばたけ！+")

    def test_fallback_does_not_play_identified_turn_limited_card(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.use_conditions = {"受限卡+": [{"remaining_turns_lte": 3}]}
        action._last_turn_count = 4
        action._get_card_info = lambda _results: (0, 0, 1, None, [100, 884, 180, 248])
        action._identify_card = lambda *_args: ("受限卡+", 1.0)
        action._play_a_card = lambda *_args: self.fail("restricted card must not be played")
        skipped = []
        action._skip_round = lambda _context: skipped.append(True)
        action._play_fallback(None, object(), [])
        self.assertEqual(skipped, [True])

    def test_all_professions_require_two_stable_full_hand_snapshots(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        hand = [
            {"key": "存在感+", "box": [100, 884, 180, 248]},
            {"key": "達成感+", "box": [320, 884, 180, 248]},
        ]
        shifted_hand = [
            {"key": "存在感+", "box": [112, 884, 180, 248]},
            {"key": "達成感+", "box": [330, 884, 180, 248]},
        ]
        self.assertEqual(cards._confirm_card_hand(hand), "wait")
        self.assertEqual(cards._confirm_card_hand(shifted_hand), "stable")

        changed_hand = [
            {"key": "存在感+", "box": [100, 884, 180, 248]},
            {"key": "覚悟+", "box": [320, 884, 180, 248]},
        ]
        self.assertEqual(cards._confirm_card_hand(hand), "wait")
        self.assertEqual(cards._confirm_card_hand(changed_hand), "wait")

    def test_unstable_card_timeout_accepts_last_recognition(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        first_hand = [{"key": "存在感+", "box": [100, 884, 180, 248]}]
        last_hand = [{"key": "達成感+", "box": [320, 884, 180, 248]}]

        with patch.object(PRODUCE._hif_recovery, "now", side_effect=[100.0, 115.0]):
            self.assertEqual(cards._confirm_card_hand(first_hand), "wait")
            self.assertEqual(cards._confirm_card_hand(last_hand), "stable")

    def test_full_power_accherellando_uses_configured_priority(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("全力")
        action.priority_index["アッチェレランド+"] = 17
        action.priority_index["レスポンスの基本+"] = 16
        action.conditional_priority_rules = {}
        cards = [
            {"key": "アッチェレランド+", "box": [1, 900, 100, 100], "conf": 0.1},
            {"key": "レスポンスの基本+", "box": [2, 900, 100, 100], "conf": 0.9},
        ]

        for turns, full_power in ((5, 10), (4, 10), (1, 9)):
            action._last_turn_count = turns
            action._full_power_value = full_power
            self.assertEqual(action._decide_full_power(cards)["key"], "レスポンスの基本+")

    def test_full_power_conditional_priority_any_and_all(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("全力")
        action.priority_index["アッチェレランド+"] = 17
        card = {"key": "アッチェレランド+"}
        rule = {"priority": 7, "remaining_turns_lte": 4, "full_power_lt": 10, "mode": "any"}
        action.conditional_priority_rules = {card["key"]: rule}
        action._full_power_value = 11
        self.assertEqual(action._full_power_priority(card, 5)[:2], (17, 17))
        triggered = action._full_power_priority(card, 4)
        self.assertEqual(triggered[:2], (17, 7))
        self.assertIn("命中=剩余回合≤4", triggered[2])
        action._full_power_value = 9
        self.assertEqual(action._full_power_priority(card, 5)[:2], (17, 7))
        rule["mode"] = "all"
        self.assertEqual(action._full_power_priority(card, 5)[:2], (17, 17))
        self.assertEqual(action._full_power_priority(card, 4)[:2], (17, 7))

    def test_conditional_priority_pointer_states(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        for profession in ("全力", "強気"):
            action._load_config(profession)
            action.priority_index["アッチェレランド+"] = 17
            card = {"key": "アッチェレランド+"}
            rule = {"priority": 7, "pointer_states": ["強気", "温存"], "mode": "any"}
            action.conditional_priority_rules = {card["key"]: rule}
            action._full_power_value = None
            for state, expected in (("強気", 7), ("温存", 7), ("全力", 17), (None, 17)):
                action._active_pointer_state = state
                self.assertEqual(action._full_power_priority(card, 5)[:2], (17, expected))
            action._active_pointer_state = "温存"
            self.assertIn("命中=指针=強気/温存", action._full_power_priority(card, 5)[2])
            rule.update(mode="all", remaining_turns_lte=4)
            self.assertEqual(action._full_power_priority(card, 5)[1], 17)
            self.assertEqual(action._full_power_priority(card, 4)[1], 7)
            rule["pointer_states"] = ["強気", "強気"]
            self.assertEqual(action._full_power_priority(card, 4)[2], "规则无效")

    def test_unknown_card_uses_profession_setting(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config("全力")
        action.priority_index["眠気"] = 15
        cards = [
            {"key": None, "box": [1, 900, 100, 100], "conf": 0.9},
            {"key": "眠気", "box": [2, 900, 100, 100], "conf": 0.1},
        ]
        action.unknown_priority = 20
        self.assertEqual(action._decide_full_power(cards)["key"], "眠気")
        action.unknown_priority = 5
        self.assertIsNone(action._decide_full_power(cards)["key"])

        action._load_config("集中")
        cards[1]["key"] = "存在感+"
        action.priority_index["存在感+"] = 5
        action.unknown_priority = 0
        self.assertIsNone(action._decide(None, cards)["key"])
        action.unknown_priority = 30
        self.assertEqual(action._decide(None, cards)["key"], "存在感+")

    def test_hif_full_drink_default_off_does_not_read_priority_profiles(self):
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        action._screencap = lambda _: object()
        action._window_open = lambda *_: True
        context = SimpleNamespace(get_node_data=lambda _: None)
        with patch('extensions.hif.drink_keep.KeepDrinkFlow') as flow, \
             hif_patch('_hif_drink_priority_names', side_effect=AssertionError('Priority read while off')):
            flow.return_value.run.return_value = True
            self.assertTrue(action.run(context, None))
            self.assertIsNone(flow.call_args.args[2])

    def test_hif_full_drink_retry_logs_are_throttled(self):
        action = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto
        action._log_times.clear()
        messages = []
        logger = SimpleNamespace(warning=lambda message: messages.append(message))
        with hif_patch("logger", logger), \
             patch.object(COMMON.time, "time", side_effect=[100.0, 105.0, 131.0]):
            action._log_throttled("timeout", "warning", "first")
            action._log_throttled("timeout", "warning", "suppressed")
            action._log_throttled("timeout", "warning", "later")
        self.assertEqual(messages, ["first", "later"])
        action._log_times.clear()

    def test_drink_actions_do_not_run_on_the_other_event_screen(self):
        controller = SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: object())
            ),
        )
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))

        receive = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        receive._is_receive_drink_screen = lambda *_args: False
        receive._click = lambda *_args: self.fail("非P饮料领取页不应点击")
        self.assertFalse(receive.run(context, None))

        limit = PRODUCE.ProduceHIF__ProduceHIFKeepDrinkAuto()
        limit._window_open = lambda *_args: False
        self.assertFalse(limit.run(context, None))

        support_card = PRODUCE.ProduceHIF__ProduceHIFSupplyCardAuto()
        support_card._is_card_screen = lambda *_args: False
        support_card._is_supply_scene = lambda *_args: False
        support_card._click = lambda *_args: self.fail("非技能卡领取页不应点击")
        self.assertTrue(support_card.run(context, None))

        pipeline = json.loads(
            (COMMON.hif_resource_root() / "pipeline/HIF.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            pipeline["ProduceHIF__ProduceHIFDrinkFlag"]["recognition"]["param"]["expected"],
            "受け取るPドリンク",
        )
        self.assertEqual(
            pipeline["ProduceHIF__ProduceHIFDrinkFullKeepFlag"]["recognition"]["param"]["expected"],
            "Pドリンク所持上限",
        )

    def test_supply_card_receipt_does_not_retry_transition_on_next_day(self):
        actions = []
        controller = SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: object())
            )
        )
        context = SimpleNamespace(
            tasker=SimpleNamespace(controller=controller),
            run_action=actions.append,
        )
        argv = SimpleNamespace(task_detail=SimpleNamespace(task_id=321))
        supply = PRODUCE.ProduceHIF__ProduceHIFSupplyCardAuto()
        on_card_page = [True]
        supply._is_card_screen = lambda *_args: on_card_page[0]
        supply._select_wanted_card = lambda *_args: True
        supply._click = lambda *_args: None
        supply._is_supply_scene = lambda *_args: self.fail("领卡后不应再推进过场")
        try:
            self.assertTrue(supply.run(context, argv))
            on_card_page[0] = False
            with patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_is_receive_drink_screen", return_value=False):
                self.assertTrue(supply.run(context, argv))
                supply.__class__._card_received_until = 0
                supply._is_supply_scene = lambda *_args: False
                self.assertTrue(supply.run(context, argv))
            self.assertEqual(actions, [])
        finally:
            supply.__class__._card_received_task_id = None
            supply.__class__._card_received_until = 0

    def test_removed_legacy_drink_discard_helpers_stay_deleted(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto
        for name in (
            "_choose_discard_pos",
            "_find_obtain_pos",
            "_find_slot",
            "_nearest_slot",
            "SUTERU_POS",
            "CONFIRM_HAI_POS",
        ):
            self.assertFalse(hasattr(drink, name), name)

    def test_initial_drink_stability_accepts_an_empty_bar(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()

        class _Controller:
            def post_screencap(self):
                return self

            def wait(self):
                return self

            @staticmethod
            def get():
                return object()

        frames = iter([[], [], []])
        calls = []
        context = SimpleNamespace(
            tasker=SimpleNamespace(controller=_Controller(), stopping=False),
            run_recognition=lambda *_args, **_kwargs: calls.append(True) or SimpleNamespace(
                hit=True, filtered_results=next(frames)
            ),
        )
        clock = iter(index * 0.1 for index in range(100))
        with patch.object(COMMON.time, "time", side_effect=lambda: next(clock)), \
             patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(cards._wait_for_drink_list_stable(context))
        self.assertEqual(len(calls), cards.DRINK_LIST_INITIAL_STABLE_COUNT)

    def test_drink_detail_retries_the_same_bottle_before_giving_up(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        clicks = []
        controller = SimpleNamespace(
            post_click=lambda x, y: clicks.append((x, y)) or SimpleNamespace(wait=lambda: None)
        )
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
        opened = iter([False, True])
        cards._wait_for_drink_detail = lambda *_args, **_kwargs: next(opened)

        self.assertTrue(cards._open_drink_detail(context, (61, 1200), "测试饮料"))
        self.assertEqual(clicks, [(61, 1200), (61, 1200)])

    def test_hold_source_survives_transition_before_hold_page(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._hold_source = "モチベ+"
        context = SimpleNamespace(
            tasker=SimpleNamespace(controller=SimpleNamespace(), stopping=False),
            run_recognition=lambda *_args, **_kwargs: SimpleNamespace(hit=False),
        )

        self.assertFalse(cards._handle_move_cards(context, object()))
        self.assertEqual(cards._hold_source, "モチベ+")

    def test_main_screen_completion_does_not_click_before_loop(self):
        pipeline = json.loads(
            (COMMON.hif_resource_root() / "pipeline/HIF.json").read_text(encoding="utf-8")
        )
        main_flag = pipeline["ProduceHIF__ProduceHIFMainScreenFlag"]
        self.assertEqual(main_flag["action"]["type"], "Custom")
        self.assertEqual(
            main_flag["action"]["param"]["custom_action"],
            "ProduceHIF__ProduceHIFRecordHistoryAuto",
        )
        self.assertEqual(main_flag["next"],
                         ["ProduceHIF__ProduceLoop", "ProduceHIF__TaskFinished"])
        self.assertEqual(pipeline["ProduceHIF__TaskFinished"]["action"]["type"], "StopTask")
        self.assertFalse(pipeline["ProduceHIF__TaskFinished"].get("next"))
        self.assertEqual(pipeline["ProduceHIF__ProduceHIFSupplyFlag"]["action"]["type"], "Click")

    def test_first_lesson_resets_previous_round_swap_state(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap._delete_card_exchange_count = 2
        swap._delete_card_a = "a"
        swap._delete_card_b = "b"
        swap._delete_card_delete_attempted = True
        clicks = []
        action = PRODUCE.ProduceHIF__ProduceHIFLessonAuto()
        action._get_screenshot = lambda _context: object()
        action._read_day_counter = lambda _context, _image: 6
        action._read_lesson_attr = lambda _context, _node: "Vo"
        action._lesson_buttons_ready = lambda *_args: True
        action._arm_recognition_gate = lambda _image: None
        action._click_pos = lambda _context, x, y: clicks.append((x, y))

        self.assertTrue(action.run(SimpleNamespace(), None))
        self.assertEqual(swap._delete_card_exchange_count, 0)
        self.assertIsNone(swap._delete_card_a)
        self.assertIsNone(swap._delete_card_b)
        self.assertFalse(swap._delete_card_delete_attempted)
        self.assertEqual(clicks, [action.LESSON_BUTTONS[0]])
        self.assertEqual(PRODUCE.ProduceHIF__ProduceHIFOptionAuto._lesson_index, 1)

    def test_second_lesson_keeps_current_round_swap_state(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap._delete_card_exchange_count = 1
        swap._delete_card_a = "a"
        swap._delete_card_b = None
        swap._delete_card_delete_attempted = False
        action = PRODUCE.ProduceHIF__ProduceHIFLessonAuto()
        action._get_screenshot = lambda _context: object()
        action._read_day_counter = lambda _context, _image: 3
        action._read_lesson_attr = lambda _context, _node: "Vi"
        action._lesson_buttons_ready = lambda *_args: True
        action._arm_recognition_gate = lambda _image: None
        action._click_pos = lambda _context, _x, _y: None

        self.assertTrue(action.run(SimpleNamespace(), None))
        self.assertEqual(swap._delete_card_exchange_count, 1)
        self.assertEqual(swap._delete_card_a, "a")
        self.assertIsNone(swap._delete_card_b)
        self.assertFalse(swap._delete_card_delete_attempted)
        self.assertEqual(PRODUCE.ProduceHIF__ProduceHIFOptionAuto._lesson_index, 2)


    def test_candidate_scan_waits_for_stable_name_and_ocr_clicks_next(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        action = swap()
        clicked = []
        action._candidate_slots = lambda _context: [(10, 10)]
        action._click = lambda _context, pos: clicked.append(pos)
        action._wait_stable_card_name = lambda _context: (object(), "頂点へ+")
        action._read_ocr = lambda *_args: ""

        class _Controller:
            def post_screencap(self):
                return self

            def wait(self):
                return self

            @staticmethod
            def get():
                return object()

        context = SimpleNamespace(
            tasker=SimpleNamespace(controller=_Controller()),
            run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
                hit=False, filtered_results=[]
            ),
        )
        self.assertTrue(action._scan(context, [{"name": "頂点へ", "effect": []}], None))
        self.assertEqual(clicked, [(10, 10), swap.NEXT_POS])

    def test_candidate_scan_uses_name_only_with_optional_plus(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
        self.assertEqual(action.NAME_ROI, [185, 505, 370, 50])
        action._candidate_slots = lambda _context: [(10, 10)]
        action._click = lambda *_args: None
        action._read_ocr = lambda *_args: self.fail("候选卡不应读取效果文字")
        action._click_next = lambda _context: None
        action._wait_stable_card_name = lambda _context: (object(), "積み重ね")
        specs = [{"name": "積み重ね+", "effect": ["无关效果"], "template": "missing.png"}]
        self.assertTrue(action._scan(_Context({}), specs, None))
        action._wait_stable_card_name = lambda _context: (object(), "")
        action._wait_candidate_page_ready = lambda _context: True
        self.assertFalse(action._scan(_Context({}), specs, None))

    def test_candidate_scan_rejects_similar_partial_and_unrelated_titles(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
        action._candidate_slots = lambda _context: [(10, 10)]
        action._click_next = lambda _context: self.fail("非目标卡不能点次へ")
        for title, target in [
            ("国民的アイドル", "アイドル魂+"),
            ("国民的アイドル+", "アイドル"),
            ("精神統", "精神統一+"),
            ("積み重ね+別のカード", "積み重ね+"),
        ]:
            with self.subTest(title=title, target=target):
                action._read_candidate_card = lambda *_args: title
                self.assertFalse(action._scan(_Context({}), [{"name": target}], None))
        for title in ("アイドル魂", " アイドル 魂 ＋ ", "アイドル魂++"):
            with self.subTest(title=title):
                self.assertEqual(action._match_wanted(title, [{"name": "アイドル魂+"}]), "アイドル魂+")

    def test_candidate_stable_name_reads_title_roi(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
        rois = []
        action._read_ocr = lambda _context, _image, roi, _expected: rois.append(roi) or "覚悟"
        controller = SimpleNamespace(post_screencap=lambda: SimpleNamespace(
            wait=lambda: SimpleNamespace(get=lambda: object())
        ))
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
        with patch.object(COMMON.time, "sleep", return_value=None):
            _, name = action._wait_stable_card_name(context)
        self.assertEqual(name, "覚悟")
        self.assertEqual(rois, [action.NAME_ROI] * action.DETAIL_STABLE_COUNT)

    def test_candidate_name_retry_can_recover_and_unread_still_continues(self):
        for replies, expected, clicks in ((["", "目标卡"], True, 2),
                                         (["", "", "目标卡"], True, 3),
                                         (["", "", "其他卡"], False, 3)):
            action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
            names = iter(replies)
            positions = []
            action._candidate_slots = lambda _context: [(10,10),(20,20)] if len(replies)==3 else [(10,10)]
            action._click = lambda _context,pos: positions.append(pos)
            action._wait_stable_card_name = lambda _context: (None,next(names))
            action._wait_candidate_page_ready = lambda _context: True
            action._click_next = lambda _context: None
            self.assertEqual(action._scan(_Context({}),[{"name":"目标卡"}],None),expected)
            self.assertEqual(len(positions),clicks)
            self.assertEqual(positions[:2],[(10,10),(10,10)])

    def test_redraw_waits_for_candidate_page_before_next_scan(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
        image = object()
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda:SimpleNamespace(get=lambda:image)))),
            run_recognition=lambda *_a,**_k: SimpleNamespace(hit=True,filtered_results=[SimpleNamespace(box=[580,1070,50,40])]))
        events = []
        action._click = lambda *_a: events.append("click")
        action._wait_candidate_page_ready = lambda *_a: events.append("wait") or True
        self.assertTrue(action._click_redraw(context))
        self.assertEqual(events,["click","wait"])

    def test_redraw_waits_until_candidates_actually_refresh(self):
        # 实测 19:37：通信卡顿时再抽選后画面不变，4张都读成上一轮选中卡「ひと呼吸」。
        import numpy as np
        old, new = np.zeros((1280, 720, 3), np.uint8), np.full((1280, 720, 3), 120, np.uint8)
        cv = SimpleNamespace(NORM_L1=1, norm=lambda a, b, _type: float(np.abs(a.astype(int) - b.astype(int)).sum()))
        for frames, refreshed in (([old] * 5 + [new], True), ([old] * 400, False)):
            with self.subTest(refreshed=refreshed):
                action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
                action.REDRAW_REFRESH_TIMEOUT = 0.05
                stream = iter(frames + [new] * 5)
                context = SimpleNamespace(
                    tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                        post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: next(stream))))),
                    run_recognition=lambda *_a, **_k: SimpleNamespace(
                        hit=True, filtered_results=[SimpleNamespace(box=[580, 1070, 50, 40])]))
                events, warnings = [], []
                action.locate_redraw = lambda *_a: (608, 1093)
                action._click = lambda *_a: events.append("click")
                action._wait_candidate_page_ready = lambda *_a: events.append("ready") or True
                with hif_patch("cv2", cv), hif_patch("logger", SimpleNamespace(info=lambda *_a: None, warning=warnings.append)), \
                        patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(action._click_redraw(context))
                # 未刷新时也不补点再抽選，避免多耗游戏内次数。
                self.assertEqual(events, ["click", "ready"])
                self.assertEqual(any("仍未刷新" in line for line in warnings), not refreshed)

    def test_candidate_ready_waits_for_animation_and_button(self):
        class Region:
            size = 1
            def __init__(self,value):self.value=value
            def copy(self):return self
        class Image:
            shape=(1280,720,3)
            def __init__(self,value):self.region=Region(value)
            def __getitem__(self,_key):return self.region
        action = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto()
        frames=iter([Image(v) for v in [0,10,20,20,20,20]])
        seen=[]
        def capture():
            frame=next(frames);seen.append(frame);return frame
        context=SimpleNamespace(tasker=SimpleNamespace(stopping=False,controller=SimpleNamespace(
            post_screencap=lambda:SimpleNamespace(wait=lambda:SimpleNamespace(get=capture)))))
        action._read_ocr=lambda *_a:"次へ"
        cv=SimpleNamespace(NORM_L1=1,norm=lambda a,b,_type:abs(a.value-b.value))
        with hif_patch("cv2",cv),patch.object(COMMON.time,"sleep",return_value=None):
            self.assertTrue(action._wait_candidate_page_ready(context))
        self.assertEqual(len(seen),6)

    def test_candidate_redraw_until_button_gone_selects_first_slot_in_both_layouts(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        for teacher, first_pos in ((False, swap.CARD_SLOTS[0]),
                                   (True, swap.TEACHER_EVENT_CARD_SLOTS[0])):
            with self.subTest(teacher=teacher):
                swap.reset_redraw_state()
                action = swap()
                context = _Context({swap.TEACHER_EVENT_NODE: {"enabled": teacher},
                                    swap.LESSON_REDRAW_NODE: {"enabled": True}})
                events = []
                buttons = iter([True] * 6 + [False])
                action._load_swap_want = lambda _context: [{"name": "目标卡"}]
                action._scan = lambda *_args: events.append("scan") or False
                action._click_redraw = lambda _context: next(buttons) and (events.append("redraw") or True)
                action._click = lambda _context, pos: events.append(("click", pos))
                action._click_next = lambda _context: events.append("next")
                self.assertTrue(action.run(context, None))
                self.assertEqual(events.count("redraw"), 6)
                self.assertEqual(events.count("scan"), 7)
                self.assertEqual(events[-2:], [("click", first_pos), "next"])
        swap.reset_redraw_state()

    def test_lesson_redraw_has_page_safety_cap(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap.reset_redraw_state()
        action = swap()
        events = []
        action._load_swap_want = lambda _context: [{"name": "目标卡"}]
        action._scan = lambda *_args: False
        action._click_redraw = lambda _context: events.append("redraw") or True
        action._click = lambda *_a: None
        action._click_next = lambda _context: None
        self.assertTrue(action.run(_Context({swap.LESSON_REDRAW_NODE: {"enabled": True}}), None))
        self.assertEqual(len(events), swap.REDRAW_PAGE_SAFETY_MAX)

    def test_lesson_redraw_skipped_when_switch_off_or_button_already_gone(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        for enabled, exhausted in ((False, False), (True, True)):
            with self.subTest(enabled=enabled, exhausted=exhausted):
                swap.reset_redraw_state()
                swap._redraw_exhausted = exhausted
                action = swap()
                events = []
                action._load_swap_want = lambda _context: [{"name": "目标卡"}]
                action._scan = lambda *_args: events.append("scan") or False
                action._click_redraw = lambda _context: self.fail("不应重抽")
                action._click = lambda _context, pos: events.append(("click", pos))
                action._click_next = lambda _context: events.append("next")
                self.assertTrue(action.run(_Context({swap.LESSON_REDRAW_NODE: {"enabled": enabled}}), None))
                self.assertEqual(events, ["scan", ("click", swap.CARD_SLOTS[0]), "next"])
        swap.reset_redraw_state()

    def test_missing_redraw_button_marks_exhausted_without_clicking(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap.reset_redraw_state()
        action = swap()
        image = object()
        context = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: image)))),
            run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False, filtered_results=[]))
        action._click = lambda *_a: self.fail("按钮消失时不应盲点")
        try:
            with patch.object(COMMON.time, "sleep", return_value=None):
                self.assertFalse(action._click_redraw(context))
            self.assertTrue(swap._redraw_exhausted)
            swap.reset_redraw_state()
            self.assertFalse(swap._redraw_exhausted)
        finally:
            swap.reset_redraw_state()

    def test_supply_redraw_rescans_until_hit_or_button_gone(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        supply_cls = PRODUCE.ProduceHIF__ProduceHIFSupplyCardAuto
        # (开关, 本轮按钮已消失, 可见按钮次数, 预期扫描次数, 预期结果)
        for enabled, exhausted, buttons, expected_scans, expected in (
                (False, False, 9, 1, False), (True, False, 9, 3, True),
                (True, False, 1, 2, False), (True, True, 9, 1, False)):
            with self.subTest(enabled=enabled, exhausted=exhausted, buttons=buttons):
                swap.reset_redraw_state()
                swap._redraw_exhausted = exhausted
                supply = supply_cls()
                context = _Context({swap.SUPPLY_REDRAW_NODE: {"enabled": enabled}})
                context.tasker = SimpleNamespace(stopping=False, controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=object))))
                scans, clicks = [], []
                hits = iter([False, False, True])
                visible = iter([(600, 1095)] * buttons + [None])
                with patch.object(swap, "_load_swap_want", lambda *_a: [{"name": "目标卡"}]),                         patch.object(swap, "locate_redraw", lambda *_a: next(visible)):
                    supply._scan_wanted_card = lambda *_a: scans.append(1) or next(hits)
                    supply._click = lambda _context, pos: clicks.append(pos)
                    supply._wait_card_page_ready = lambda _context: True
                    self.assertEqual(supply._select_wanted_card(context), expected)
                self.assertEqual(len(scans), expected_scans)
                self.assertEqual(len(clicks), expected_scans - 1)
                if buttons == 1:
                    self.assertTrue(swap._redraw_exhausted)
        swap.reset_redraw_state()

    def test_second_exchange_reselects_a_before_changing(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        exchange = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto

        class _Controller:
            def __init__(self):
                self.clicks = []

            def post_click(self, x, y):
                self.clicks.append((x, y))
                return self

            def wait(self):
                return self

        controller = _Controller()
        context = _Context({swap.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True}})
        context.tasker = SimpleNamespace(controller=controller)
        action = exchange()
        action.CARD_GRID = [(10, 10)]
        names = iter(["S脚光+D", "S脚光+D"])
        action._wait_stable_name = lambda _context: (object(), next(names))
        action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
        action._confirm_exchange = lambda _context, _image: True
        with patch.object(swap, "_delete_card_exchange_count", 1), \
                patch.object(swap, "_delete_card_a", "脚光"), \
                patch.object(swap, "_delete_card_swap_active", True), \
                patch.object(swap, "_delete_card_swap_task_id", None), \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(context, None))
        self.assertEqual(controller.clicks, [(10, 10), (10, 10)])

    def test_exchange_name_ocr_reads_only_title_without_requiring_plus(self):
        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
        self.assertEqual(action.NAME_ROI, [190, 260, 420, 48])
        for name in ("アイドル魂+", "達成感", "わたしは、風！+"):
            with self.subTest(name=name):
                def recognize(_node, _image, **kwargs):
                    self.assertEqual(kwargs["pipeline_override"]["ProduceHIF__ProduceRecognitionScore"]["roi"], action.NAME_ROI)
                    return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text=name)])

                self.assertEqual(action._read_name(SimpleNamespace(run_recognition=recognize), object()), name)

    def test_exchange_basic_fallback_rechecks_name_after_reselection(self):
        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
        action.CARD_GRID = [(10, 10), (20, 20)]
        action._replacement_targets = lambda _context: ["面板卡+", action.TARGET]

        class Controller:
            def __init__(self):
                self.clicks = []

            def post_click(self, x, y):
                self.clicks.append((x, y))
                return self

            def wait(self):
                return self

        for confirmed_name, expected in (("自己管理の基本", True), ("達成感", False)):
            with self.subTest(confirmed_name=confirmed_name):
                controller = Controller()
                context = _Context({})
                context.tasker = SimpleNamespace(controller=controller)
                names = iter(["自己管理の基本", "達成感", confirmed_name])
                action._wait_stable_name = lambda _context: (object(), next(names))
                action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
                action._confirm_exchange = lambda *_args: True
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertEqual(action.run(context, None), expected)
                self.assertEqual(controller.clicks, [(10, 10), (20, 20), (10, 10)])

    def test_remembered_card_name_strips_known_ui_affixes_only(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        cases = {
            "脚光-2+": "脚光",
            "S脚光+D": "脚光",
            "S成功への道筋+5": "成功への道筋",
            "魅惑の視線M-3+": "魅惑の視線",
            "アドリブ-4X": "アドリブ",
            "7ひと呼吸+": "ひと呼吸",
            "頂点へ+": "頂点へ",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(swap._canonical_remembered_card_name(raw), expected)
                self.assertTrue(swap.remembered_card_name_hit(raw, expected))
        self.assertFalse(swap.remembered_card_name_hit("脚光", "脚本"))
        self.assertFalse(swap.remembered_card_name_hit("国民的アイドル", "アイドル"))

    def test_second_exchange_two_passes_falls_back_to_basic_then_first_card(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        exchange = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto

        class _Controller:
            def __init__(self):
                self.clicks = []

            def post_click(self, x, y):
                self.clicks.append((x, y))
                return self

            def wait(self):
                return self

        def run_case(names):
            controller = _Controller()
            context = _Context({swap.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True}})
            context.tasker = SimpleNamespace(controller=controller)
            action = exchange()
            action.CARD_GRID = [(10, 10), (20, 20)]
            names_iter = iter(names)
            action._wait_stable_name = lambda _context: (object(), next(names_iter))
            action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
            action._confirm_exchange = lambda _context, _image: True
            with patch.object(swap, "_delete_card_exchange_count", 1), \
                    patch.object(swap, "_delete_card_a", "目标卡"), \
                    patch.object(swap, "_delete_card_swap_active", True), \
                    patch.object(swap, "_delete_card_swap_task_id", None), \
                    patch.object(COMMON.time, "sleep", return_value=None):
                self.assertTrue(action.run(context, None))
            return controller.clicks

        # 两轮均未命中目标时，已识别的基本卡优先于第一格。
        self.assertEqual(
            run_case(["其他", "パフォーマンスの基本+", "其他", "其他", "パフォーマンスの基本+"])[-1],
            (20, 20),
        )
        # 两轮都没有目标或基本卡时，才替换第一格。
        self.assertEqual(
            run_case(["其他", "其他", "其他", "其他", "其他"])[-1],
            (10, 10),
        )

    def test_exchange_panel_order_beats_grid_order_and_basic(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap._delete_card_exchange_count = 0
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "cards_priority.json"
            path.write_text(json.dumps({"swap_out_priority_profiles": {
                "集中": ["前のカード+", "後のカード+"]
            }}), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
                action.CARD_GRID = [(10, 10), (20, 20), (30, 30)]
                names = {(10, 10): "パフォーマンスの基本+",
                         (20, 20): "後のカード+", (30, 30): "前のカード+"}

                class Controller:
                    def __init__(self):
                        self.clicks = []

                    def post_click(self, x, y):
                        self.clicks.append((x, y))
                        return self

                    def wait(self):
                        return self

                controller = Controller()
                context = _Context({PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
                context.tasker = SimpleNamespace(controller=controller)
                action._wait_stable_name = lambda _context: (object(), names[controller.clicks[-1]])
                action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
                action._confirm_exchange = lambda _context, _image: True
                with patch.object(COMMON.time, "sleep", return_value=None), hif_patch("logger") as logs:
                    self.assertTrue(action.run(context, None))
                self.assertEqual(controller.clicks, [(10, 10), (20, 20), (30, 30), (30, 30)])
                self.assertTrue(any("换出优先换出卡（第1位）" in call.args[0]
                                    for call in logs.info.call_args_list))

    def test_exchange_recorded_card_beats_panel_in_both_swap_modes(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "cards_priority.json"
            path.write_text(json.dumps({"swap_out_priority_profiles": {
                "集中": ["面板卡+"]
            }}), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                for mode in (swap.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE, swap.SECOND_SWAP_CONSULT_DELETE_NODE):
                    with self.subTest(mode=mode):
                        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
                        action.CARD_GRID = [(10, 10), (20, 20), (30, 30)]
                        names = {(10, 10): "パフォーマンスの基本+",
                                 (20, 20): "面板卡+", (30, 30): "记录卡+"}

                        class Controller:
                            def __init__(self):
                                self.clicks = []

                            def post_click(self, x, y):
                                self.clicks.append((x, y))
                                return self

                            def wait(self):
                                return self

                        controller = Controller()
                        context = _Context({mode: {"enabled": True},
                                            PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
                        context.tasker = SimpleNamespace(controller=controller)
                        action._wait_stable_name = lambda _context: (object(), names[controller.clicks[-1]])
                        action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
                        action._confirm_exchange = lambda _context, _image: True
                        with patch.object(swap, "_delete_card_exchange_count", 1), \
                                patch.object(swap, "_delete_card_a", "记录卡+"), \
                                patch.object(swap, "_delete_card_swap_active", True), \
                                patch.object(swap, "_delete_card_swap_task_id", None), \
                                patch.object(COMMON.time, "sleep", return_value=None), hif_patch("logger") as logs:
                            self.assertTrue(action.run(context, None))
                        self.assertEqual(controller.clicks[-1], (30, 30))
                        self.assertTrue(any("换出首次换入卡" in call.args[0]
                                            for call in logs.info.call_args_list))

    def test_second_exchange_uses_panel_when_recorded_card_is_absent(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "cards_priority.json"
            path.write_text(json.dumps({"swap_out_priority_profiles": {"集中": ["面板卡+"]}}), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
                action.CARD_GRID = [(10, 10), (20, 20)]

                class Controller:
                    def __init__(self):
                        self.clicks = []

                    def post_click(self, x, y):
                        self.clicks.append((x, y))
                        return self

                    def wait(self):
                        return self

                controller = Controller()
                context = _Context({swap.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True},
                                    PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
                context.tasker = SimpleNamespace(controller=controller)
                names = {(10, 10): "パフォーマンスの基本+", (20, 20): "面板卡+"}
                action._wait_stable_name = lambda _context: (object(), names[controller.clicks[-1]])
                action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
                action._confirm_exchange = lambda _context, _image: True
                with patch.object(swap, "_delete_card_exchange_count", 1), \
                        patch.object(swap, "_delete_card_a", "未出现的记录卡+"), \
                        patch.object(swap, "_delete_card_swap_active", True), \
                        patch.object(swap, "_delete_card_swap_task_id", None), \
                        patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(action.run(context, None))
                self.assertEqual(controller.clicks, [(10, 10), (20, 20), (10, 10), (20, 20), (20, 20)])

    def test_exchange_panel_is_profession_scoped_and_missing_key_is_empty(self):
        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
        context = _Context({PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "cards_priority.json"
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                path.write_text("{}", encoding="utf-8")
                self.assertEqual(action._replacement_targets(context), [action.TARGET])
                path.write_text(json.dumps({"swap_out_priority_profiles": {
                    "集中": ["集中卡+"], "全力": ["全力卡+"]
                }}), encoding="utf-8")
                self.assertEqual(action._replacement_targets(context), ["集中卡+", action.TARGET])
                context.nodes[PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE] = {"max_hit": 5}
                self.assertEqual(action._replacement_targets(context), ["全力卡+", action.TARGET])

    def test_first_exchange_panel_miss_falls_back_to_basic_or_first_card(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap._delete_card_exchange_count = 0
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "cards_priority.json"
            path.write_text(json.dumps({"swap_out_priority_profiles": {"集中": ["面板卡+"]}}), encoding="utf-8")
            with hif_patch("CARDS_PRIORITY_CONFIG_PATH", str(path)):
                for names, expected in ((["其他", "パフォーマンスの基本+"], (20, 20)),
                                        (["其他", "其他"], (10, 10))):
                    with self.subTest(names=names):
                        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
                        action.CARD_GRID = [(10, 10), (20, 20)]

                        class Controller:
                            def __init__(self):
                                self.clicks = []

                            def post_click(self, x, y):
                                self.clicks.append((x, y))
                                return self

                            def wait(self):
                                return self

                        controller = Controller()
                        context = _Context({PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 2}})
                        context.tasker = SimpleNamespace(controller=controller)
                        by_position = dict(zip(action.CARD_GRID, names))
                        action._wait_stable_name = lambda _context: (object(), by_position[controller.clicks[-1]])
                        action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
                        actions = []
                        action._confirm_exchange = lambda _context, _image: actions.append("change") or True
                        with patch.object(COMMON.time, "sleep", return_value=None):
                            self.assertTrue(action.run(context, None))
                        self.assertEqual(actions, ["change"])
                        self.assertEqual(controller.clicks[-1], expected)

    def test_first_exchange_no_match_scans_all_twelve_then_changes_first(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap._delete_card_exchange_count = 0
        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
        action._replacement_targets = lambda _context: ["仕切り直し+", action.TARGET]
        clicks = []

        class Controller:
            def post_click(self, x, y):
                clicks.append((x, y))
                return self

            def wait(self):
                return self

        context = _Context({})
        context.tasker = SimpleNamespace(controller=Controller())
        action._wait_stable_name = lambda _context: (object(), "達成感")
        action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
        changes = []
        action._confirm_exchange = lambda *_args: changes.append(True) or True
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(context, None))
        self.assertEqual(clicks, action.CARD_GRID + [action.CARD_GRID[0]])
        self.assertEqual(changes, [True])

    def test_first_exchange_does_not_advance_when_change_page_stays_open(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        swap._delete_card_exchange_count = 0
        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
        action.CARD_GRID = [(10, 10)]
        action._replacement_targets = lambda _context: ["目标卡+", action.TARGET]

        class Controller:
            def post_click(self, _x, _y):
                return self

            def wait(self):
                return self

        context = _Context({swap.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True}})
        context.tasker = SimpleNamespace(controller=Controller())
        action._wait_stable_name = lambda _context: (object(), "其他卡")
        action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
        action._click_text = lambda *_args: True
        action._wait_exchange_closed = lambda _context: False
        with patch.object(COMMON.time, "sleep", return_value=None),                 hif_patch("_hif_timeout", return_value=False) as timeout:
            self.assertFalse(action.run(context, None))
        self.assertIsNotNone(timeout.call_args.kwargs["still_there"])  # 交换页仍在时不交回入口
        self.assertEqual(swap._delete_card_exchange_count, 0)

    def test_exchange_reselection_mismatch_does_not_change_card(self):
        action = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()
        action.CARD_GRID = [(10, 10)]
        action._replacement_targets = lambda _context: ["面板卡+", action.TARGET]

        class Controller:
            def __init__(self):
                self.clicks = []

            def post_click(self, x, y):
                self.clicks.append((x, y))
                return self

            def wait(self):
                return self

        controller = Controller()
        context = _Context({})
        context.tasker = SimpleNamespace(controller=controller)
        names = iter(["面板卡+", "其他卡+"])
        action._wait_stable_name = lambda _context: (object(), next(names))
        action._customized_card = lambda _image: False  # 本测试的详情截图代表未定制卡
        action._confirm_exchange = lambda *_args: self.fail("must not exchange an unconfirmed card")
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(action.run(context, None))

    def test_hif_second_battle_delayed_entry_fallback(self):
        self.assertEqual(PRODUCE.ProduceHIF__ProduceCardsAuto.BATTLE_EARLY_TURNS, {11: 2, 10: 2})
        pipeline = json.loads(
            (COMMON.hif_resource_root() / "pipeline/HIF.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            pipeline["ProduceHIF__ProduceHIFCardsFlag"]["recognition"]["param"]["custom_recognition"],
            "ProduceHIF__ProduceHIFCardsFlagAuto",
        )
        self.assertNotIn(
            "[JumpBack]ProduceHIF__ProduceRecognitionSkipRound",
            pipeline["ProduceHIF__ProduceEntryHIF"]["next"],
        )

    def test_custom_end_drink_stops_when_confirmation_does_not_appear(self):
        class _Controller:
            def __init__(self):
                self.clicks = []

            def post_screencap(self):
                return self

            def post_click(self, x, y):
                self.clicks.append((x, y))
                return self

            def wait(self):
                return self

            @staticmethod
            def get():
                return object()

        controller = _Controller()
        context = SimpleNamespace(
            tasker=SimpleNamespace(controller=controller),
            run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
                hit=False, filtered_results=[]
            ),
        )
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        action.CUSTOM_END_CONFIRM_TIMEOUT = 0

        self.assertFalse(action._confirm_custom_end_exchange(context))
        self.assertEqual(controller.clicks, [])

    def test_custom_end_drink_clicks_recognized_confirmation(self):
        class _Controller:
            def __init__(self):
                self.clicks = []

            def post_screencap(self):
                return self

            def post_click(self, x, y):
                self.clicks.append((x, y))
                return self

            def wait(self):
                return self

            @staticmethod
            def get():
                return object()

        controller = _Controller()
        context = SimpleNamespace(
            tasker=SimpleNamespace(controller=controller),
            run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(box=[400, 1100, 100, 80])]
            ),
        )
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._confirm_custom_end_exchange(context))
        self.assertEqual(controller.clicks, [(450, 1140)])

    def test_drink_profile_separates_receipt_from_purchase(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "profiles.json"
            path.write_text(json.dumps({"profiles": {
                "全力": [{"id": 27}, {"id": 28, "purchase_enabled": True},
                         {"id": 12, "purchase_enabled": False},
                         {"id": 14, "purchase_enabled": True, "first_battle_enabled": False, "second_battle_enabled": False}],
                "集中": [{"id": 14, "purchase_enabled": True}],
            }}), encoding="utf-8")
            context = _Context({PRODUCE.ProduceHIF__ProduceCardsAuto.PROFESSION_NODE: {"max_hit": 5}})
            with hif_patch("HIF_DRINK_PROFILES_PATH", str(path)):
                self.assertEqual(PRODUCE._hif_drink_priority_names(context),
                                 ["厳選初星チャイ", "初星湯", "ブーストエキス"])
                self.assertEqual(PRODUCE._hif_drink_priority_names(context, purchase_only=True),
                                 ["初星湯"])
                self.assertEqual(PRODUCE._hif_drink_priority_names(context, purchase_only=True, include_disabled=True),
                                 ["初星湯", "センブリソーダ"])
                self.assertEqual(PRODUCE._hif_drink_priority_names(context, disabled_only=True),
                                 ["センブリソーダ"])
                self.assertEqual(PRODUCE._hif_drink_priority_names(_Context({}), purchase_only=True),
                                 ["センブリソーダ"])

    def test_supply_reads_all_three_before_selecting_highest_priority(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        clicks = []
        names = iter(["センブリソーダ", "初星水", "初星湯", "初星湯"])
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        drink._click = lambda _context, pos, delay=None: clicks.append(pos)
        drink._read_supply_drink_ocr = lambda *_args: next(names)
        self.assertEqual(
            drink._select_priority_supply_drink(context, ["初星湯", "センブリソーダ"]),
            drink.SUPPLY_DRINK_SLOTS[2],
        )
        self.assertEqual(clicks, [*drink.SUPPLY_DRINK_SLOTS, drink.SUPPLY_DRINK_SLOTS[2]])

    def test_supply_name_ignores_small_ocr_symbol_beside_title(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
            hit=True, filtered_results=[
                SimpleNamespace(text="センブリソーダ", box=[252, 495, 213, 39]),
                SimpleNamespace(text="+", box=[585, 534, 14, 13]),
            ]
        ))
        self.assertEqual(
            drink._read_supply_drink_ocr(context, object(), drink.SUPPLY_DRINK_NAME_ROI),
            "センブリソーダ",
        )

    def test_supply_does_not_accept_a_stale_name_after_reselection(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        names = iter(["初星湯", "初星水", "センブリソーダ", "初星水"])
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        drink._click = lambda *_args, **_kwargs: None
        drink._read_supply_drink_ocr = lambda *_args: next(names)
        self.assertIsNone(drink._select_priority_supply_drink(context, ["初星湯"]))

    def test_disabled_supply_drink_is_not_selected_as_fallback(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        names = iter(["初星湯", "初星水", "センブリソーダ"])
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        drink._click = lambda *_args, **_kwargs: None
        drink._read_supply_drink_ocr = lambda *_args: next(names)
        self.assertIsNone(drink._select_priority_supply_drink(context, [], ["初星湯"]))
        self.assertEqual(drink._supply_fallback_pos, drink.SUPPLY_DRINK_SLOTS[1])

    def test_supply_does_not_receive_when_all_candidates_are_disabled(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        drink._is_receive_drink_screen = lambda *_args: True
        drink._wait_for_bar_stable = lambda _context, image: (image, 0)
        drink._click = lambda *_args, **_kwargs: self.fail("不可盲领禁用饮料")
        drink._try_decline = lambda _context: False

        def select(_context, _priority, _disabled):
            drink._supply_fallback_pos = None
            return None

        drink._select_priority_supply_drink = select
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        with hif_patch("_hif_drink_priority_names", side_effect=[[], ["初星湯"]]):
            self.assertFalse(drink.run(context, None))

    def test_shop_compares_all_slots_without_price_ocr(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        slots = action.DRINK_SLOTS
        names = ["初星湯", "センブリソーダ", "初星水", "ブーストエキス"]
        checked = []
        action._read_shop_drink = lambda _context, pos, _index: (
            checked.append(pos) or names[slots.index(pos)], pos
        )
        action._read_shop_price = lambda *_args: self.fail("选择饮料时不应读取价格")
        action._read_shop_points = lambda *_args: self.fail("选择饮料时不应读取余额")
        self.assertEqual(
            action._select_priority_shop_drink(None, slots, ["初星湯", "センブリソーダ", "初星水"]),
            "初星湯",
        )
        self.assertEqual(checked, [*slots, slots[0]])

    def test_shop_reads_only_name_after_slot_is_selected(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        image = object()
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: image))
        )))
        action._click = lambda *_args, **_kwargs: None
        action._shop_slot_selected = lambda _image, _pos: True

        def read(_context, _image, roi, _expected):
            self.assertEqual(roi, action.NAME_ROI)
            return "厳選初星チャイ"

        action._read_ocr = read
        self.assertEqual(action._read_shop_drink(context, action.DRINK_SLOTS[0], 0), ("厳選初星チャイ", image))

    def test_shop_does_not_read_stale_name_from_unselected_slot(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        clicks = []
        action._click = lambda *_args, **_kwargs: clicks.append(True)
        action._shop_slot_selected = lambda _image, _pos: False
        action._read_ocr = lambda *_args: self.fail("未选中格位时不应读取上一格名称")
        self.assertEqual(action._read_shop_drink(context, action.DRINK_SLOTS[0], 0), ("", None))
        self.assertEqual(len(clicks), action.DRINK_DETAIL_MAX_ATTEMPTS)

    def test_shop_does_not_buy_old_hardcoded_target_outside_profile(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        slots = action.DRINK_SLOTS
        action._read_shop_drink = lambda _context, pos, _index: ("初星黒酢", pos)
        self.assertIsNone(action._select_priority_shop_drink(None, slots, ["初星湯"]))

    def test_shop_skips_redeemed_slots_before_click_in_both_shop_layouts(self):
        for slots in (PRODUCE.ProduceHIF__ProduceHIFConsultAuto.DRINK_SLOTS,
                      PRODUCE.ProduceHIF__ProduceHIFConsultAuto.CUSTOM_END_DRINK_SLOTS):
            with self.subTest(slots=slots):
                action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
                image = SimpleNamespace(shape=(1280, 720, 3))
                context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: image))
                )))
                action._click = lambda *_a, **_kw: self.fail("已兑换格不应点击或重试")
                rois = []
                def read(_ctx, _image, roi, expected):
                    self.assertIs(_image, image)
                    self.assertEqual(expected, action.REDEEMED_EXPECTED)
                    rois.append(roi)
                    return "交換済み"
                action._read_ocr = read
                self.assertIsNone(action._select_priority_shop_drink(context, slots, ["初星湯"]))
                self.assertEqual(rois, [[x - 57, y - 15, 114, 62] for x, y in slots])

    def test_shop_rechecks_redeemed_marker_after_failed_click_and_after_refresh(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        states = iter([False, True, False])
        action._shop_slot_redeemed = lambda *_a: next(states)
        clicks = []
        action._click = lambda _ctx, pos, **_kw: clicks.append(pos)
        action._shop_slot_selected = lambda *_a: False
        action._read_ocr = lambda *_a: "初星湯"
        pos = action.DRINK_SLOTS[0]
        self.assertEqual(action._read_shop_drink(context, pos, 0), ("", None))
        self.assertEqual(clicks, [pos])
        action._shop_slot_selected = lambda *_a: True
        self.assertEqual(action._read_shop_drink(context, pos, 0)[0], "初星湯")
        self.assertEqual(clicks, [pos, pos])

    def test_shop_marks_unconfirmed_reselection_as_blocked(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        slots = action.DRINK_SLOTS
        calls = []
        def read(_context, pos, _index):
            calls.append(pos)
            return ("初星湯", pos) if pos == slots[0] and calls.count(pos) == 1 else ("", None)
        action._read_shop_drink = read
        self.assertIs(action._select_priority_shop_drink(None, slots, ["初星湯"]), False)

    def test_custom_end_stops_refresh_when_listed_drink_is_blocked(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        action._buy_custom_end_drinks_enabled = lambda _context: True
        action._read_shop_points = lambda *_args: 50
        selections = []
        action._select_priority_shop_drink = lambda *_args: selections.append(True) or False
        action._click = lambda *_args, **_kwargs: self.fail("购买不可确认时不应刷新")
        context = SimpleNamespace(tasker=SimpleNamespace(
            stopping=False,
            controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: object())
            )),
        ))
        with hif_patch("_hif_drink_priority_names", return_value=["初星湯"]), \
             patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action.buy_custom_end_drinks(context)
        self.assertEqual(selections, [True])

    def test_shop_points_merge_only_adjacent_digits_in_lower_row(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        upper = SimpleNamespace(text="143", box=[375, 88, 49, 10])
        points = SimpleNamespace(text="120", box=[375, 105, 63, 34])
        other = SimpleNamespace(text="50", box=[400, 106, 30, 28])
        for results, expected in (
            ([upper, points], 120),
            ([points, upper], 120),
            ([upper], None),
            ([points, other], None),
            ([], None),
            ([SimpleNamespace(text="０", box=[375, 105, 30, 34])], 0),
            ([SimpleNamespace(text="４９", box=[375, 105, 63, 34])], 49),
            ([SimpleNamespace(text="143120", box=[375, 105, 63, 34])], None),
            ([SimpleNamespace(text="120")], None),
            ([SimpleNamespace(text="7", box=[389, 100, 21, 31]),
              SimpleNamespace(text="0", box=[407, 101, 21, 26])], 70),
            ([SimpleNamespace(text="0", box=[407, 101, 21, 26]),
              SimpleNamespace(text="8", box=[389, 100, 21, 31])], 80),
            ([SimpleNamespace(text="1", box=[378, 103, 18, 30]),
              SimpleNamespace(text="2", box=[398, 103, 18, 30]),
              SimpleNamespace(text="0", box=[418, 103, 18, 30])], 120),
            ([SimpleNamespace(text="7", box=[377, 100, 15, 30]),
              SimpleNamespace(text="0", box=[420, 101, 15, 30])], None),
            ([SimpleNamespace(text="7", box=[389, 100, 21, 20]),
              SimpleNamespace(text="0", box=[411, 117, 21, 20])], None),
            ([SimpleNamespace(text="1,250", box=[345, 103, 85, 32])], 1250),
            ([SimpleNamespace(text="10", box=[365, 103, 30, 30]),
              SimpleNamespace(text="50", box=[397, 103, 30, 30])], 1050),
            ([SimpleNamespace(text="143", box=[350, 103, 45, 30]),
              SimpleNamespace(text="120", box=[397, 103, 45, 30])], None),
        ):
            context = SimpleNamespace(run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=True, filtered_results=results))
            with self.subTest(expected=expected, texts=[result.text for result in results]):
                self.assertEqual(action._read_shop_points(context, object()), expected)
        context = SimpleNamespace(run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=False, filtered_results=[points]))
        self.assertIsNone(action._read_shop_points(context, object()))

    def test_shop_points_wait_for_two_consecutive_values_and_bound_retries(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        for values, expected, calls in (
            ([80, 80], 80, 2),
            ([None, 7, None, 70, 70], 70, 5),
            ([80, 70, 70], 70, 3),
            ([0, 0], 0, 2),
            ([None] * 8, None, 8),
            ([70, 80] * 4, None, 8),
        ):
            with self.subTest(values=values), \
                 patch.object(action, '_read_shop_points', side_effect=values) as read, \
                 hif_patch('_hif_nonbattle_screencap', return_value=object()), \
                 patch.object(COMMON.time, 'sleep'):
                self.assertEqual(action._wait_shop_points(context, object()), expected)
                self.assertEqual(read.call_count, calls)
        context.tasker.stopping = True
        with patch.object(action, '_read_shop_points') as read:
            self.assertIsNone(action._wait_shop_points(context, object()))
            read.assert_not_called()

    def test_custom_end_stops_when_points_below_50(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        action._buy_custom_end_drinks_enabled = lambda _context: True
        action._read_shop_points = lambda *_args: 49
        action._select_priority_shop_drink = lambda *_args: self.fail("余额不足50 P时不应扫描饮料")
        context = SimpleNamespace(tasker=SimpleNamespace(
            stopping=False,
            controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: object())
            )),
        ))
        with hif_patch("_hif_drink_priority_names", return_value=["初星湯"]), \
             patch.object(PRODUCE.ProduceHIF__ProduceHIFDrinkAuto, "_bar_full", return_value=False):
            action.buy_custom_end_drinks(context)

    def test_battle_drink_policy_covers_unlisted_and_unspecified_drinks(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "profiles.json"
            path.write_text(json.dumps({
                "profiles": {"全力": [
                    {"id": 27, "use_timing": {"mode": "first_turn"}},
                    {"id": 28},
                    {"id": 14, "first_battle_enabled": False, "second_battle_enabled": False},
                    {"id": 22, "use_timing": {"mode": "remaining_turn", "turn": 4}},
                ]},
                "default_use_timing_profiles": {
                    "全力": {"mode": "remaining_turn", "turn": 4}
                },
            }), encoding="utf-8")
            cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
            cards.profession = "全力"
            with hif_patch("HIF_DRINK_PROFILES_PATH", str(path)):
                cards._load_hif_battle_drink_policy()
            self.assertEqual(cards._due_battle_drink_names(9, first_turn=True), ["厳選初星チャイ"])
            due = cards._due_battle_drink_names(4)
            self.assertIn("初星湯", due)  # 已导入、单项时机未指定
            self.assertIn("初星水", due)  # 未导入
            self.assertNotIn("センブリソーダ", due)  # 勾选不使用
            self.assertNotIn("厳選初星チャイ", due)  # 单项开场时机覆盖统一时机
            self.assertIn("初星黒酢", due)  # 出牌编排用到的饮料不暂停普通时机

    def test_turn_count_direct_ocr_recovers_four_and_triggers_drinks_once(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._last_turn_count = 5
        cards._drink_catalog_by_key = {"ブーストエキス": "ブーストエキス"}
        cards._drink_default_timing = {"mode": "remaining_turn", "turn": 4}
        reads = []
        def recognize(_node, _image, pipeline_override):
            rule = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            reads.append(rule)
            if len(reads) == 1:
                self.assertTrue(rule["only_rec"])
                self.assertEqual(rule["threshold"], 0.9)
                return SimpleNamespace(hit=False, filtered_results=[], all_results=[SimpleNamespace(text="X")])
            self.assertFalse(rule["only_rec"])
            self.assertEqual(rule["roi"], cards.TURN_COUNT_ROI)
            self.assertEqual(rule["threshold"], 0.3)
            self.assertEqual(rule["expected"], r"^[1-9]\d?$")
            return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="4", box=[34, 68, 56, 44])])
        context = SimpleNamespace(run_recognition=recognize)
        turn = cards._read_turn_count(context, object())
        self.assertEqual(turn, 4)
        self.assertEqual(cards._last_turn_count, 4)
        used = []
        cards._consume_battle_drinks = lambda _context, names, _label: used.extend(names) or True
        self.assertTrue(cards._process_battle_drink_timing(context, turn))
        self.assertFalse(cards._process_battle_drink_timing(context, turn))
        self.assertEqual(used, ["ブーストエキス"])

    def test_turn_count_direct_ocr_failure_and_jump_do_not_guess_four(self):
        for previous, fallback in ((4, None), (7, "4"), (5, "2")):
            with self.subTest(previous=previous, fallback=fallback):
                cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
                cards._last_turn_count = previous
                results = iter([
                    SimpleNamespace(hit=False, filtered_results=[]),
                    SimpleNamespace(hit=fallback is not None, filtered_results=(
                        [SimpleNamespace(text=fallback, box=[34, 68, 56, 44])] if fallback else [])),
                ])
                context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: next(results))
                self.assertIsNone(cards._read_turn_count(context, object()))
                self.assertEqual(cards._last_turn_count, previous)

    def test_battle_drink_detail_uses_title_relative_name_line(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        catalog = {PRODUCE._hif_drink_name_key("初星黒酢"): "初星黒酢"}
        results = [
            SimpleNamespace(text="Pドリンク詳細", box=[54, 723, 217, 34]),
            SimpleNamespace(text="初星黒酢", box=[187, 803, 123, 36]),
            SimpleNamespace(text="山札から選択", box=[191, 862, 480, 24]),
            SimpleNamespace(text="捨てる", box=[572, 802, 67, 26]),
        ]
        self.assertEqual(cards._battle_drink_identity_from_results(results, catalog),
                         ("初星黒酢", "初星黒酢"))
        results[1].text = "読めない飲料"
        self.assertEqual(cards._battle_drink_identity_from_results(results, catalog),
                         (None, "読めない飲料"))

    def test_battle_drink_detail_accepts_split_title_from_logs(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        name = "パワフル漢方ドリンク"
        catalog = {PRODUCE._hif_drink_name_key(name): name}
        for title_box, detail, detail_box, name_box in (
            ([53, 829, 159, 35], "詳細", [197, 830, 74, 34], [188, 911, 294, 35]),
            ([52, 829, 160, 35], "7詳細", [195, 830, 75, 35], [188, 912, 293, 32]),
        ):
            with self.subTest(detail=detail):
                results = [
                    SimpleNamespace(text="Pドリンク", box=title_box),
                    SimpleNamespace(text=detail, box=detail_box),
                    SimpleNamespace(text=name, box=name_box),
                    SimpleNamespace(text="捨てる", box=[572, 910, 66, 27]),
                ]
                self.assertEqual(cards._battle_drink_identity_from_results(results, catalog),
                                 (name, name))
                results[2].text = name + "青汁"
                self.assertEqual(cards._battle_drink_identity_from_results(results, catalog),
                                 (None, name + "青汁"))
                results[2].text = name
                results[2].box = [188, 967, 294, 35]
                self.assertEqual(cards._battle_drink_identity_from_results(results, catalog),
                                 (None, ""))
                results[2].box = name_box
                results[0].text = "スキルカード詳細"
                self.assertEqual(cards._battle_drink_identity_from_results(results, catalog),
                                 (None, ""))

    def test_battle_drink_skips_unknown_and_not_due_names(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._drink_imported_names = ["センブリソーダ"]
        cards._battle_drink_boxes = lambda _context: [[0, 0, 20, 20], [30, 0, 20, 20]]
        cards._open_drink_detail = lambda *_args: True
        names = iter([(None, "読めない飲料"), ("初星水", "初星水")])
        cards._read_battle_drink_identity = lambda _context: next(names)
        closed = []
        cards._close_drink_detail = lambda _context: closed.append(True) or True
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
        cards._use_drink = lambda _context: self.fail("未知或未到期饮料不可使用")
        info_logs, debug_logs = [], []
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)), \
             patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(cards._consume_battle_drinks(context, ["センブリソーダ"], "test"))
        self.assertEqual(closed, [True, True])
        self.assertEqual(info_logs, [])
        self.assertTrue(any("初星水" in message and "未配置" in message for message in debug_logs))
        self.assertTrue(any("読めない飲料" in message and "无法识别" in message for message in debug_logs))

    def test_battle_drink_uses_first_due_slot_without_cancel_or_reopen(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._wait_for_battle_drink_return = lambda _context: True
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
        counts = iter([[[0, 0, 20, 20], [40, 0, 20, 20]], [[0, 0, 20, 20]]])
        cards._battle_drink_boxes = lambda _context: next(counts)
        opened = []
        cards._open_drink_detail = lambda _context, pos, _label: opened.append(pos) or True
        names = iter([("初星水", "初星水")])
        cards._read_battle_drink_identity = lambda _context: next(names)
        cards._use_drink = lambda _context: True
        cards._close_drink_detail = lambda _context: self.fail("到期目标应在当前详情直接使用")
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(cards._consume_battle_drinks(
                context, ["初星湯", "初星水"], "test", max_uses=1
            ))
        self.assertEqual(opened, [(10, 10)])

    def test_battle_drink_uses_all_matching_copies_after_repositioning(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._wait_for_battle_drink_return = lambda _context: True
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
        opened = []
        cards._open_drink_detail = lambda _context, pos, _label: opened.append(pos) or True
        cards._read_battle_drink_identity = lambda _context: ("初星湯", "初星湯")
        cards._use_drink = lambda _context: True
        cards._close_drink_detail = lambda _context: self.fail("无需取消并复选同一瓶")
        counts = iter([
            [[0, 0, 20, 20], [40, 0, 20, 20]], [[0, 0, 20, 20]],
            [[0, 0, 20, 20]], [],
        ])
        cards._battle_drink_boxes = lambda _context: next(counts)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(cards._consume_battle_drinks(
                context, ["初星湯"], "test", max_uses=2
            ))
        self.assertEqual(opened, [(10, 10), (10, 10)])

    def test_battle_drink_skips_known_prefix_only_with_stable_positions_in_same_batch(self):
        for mode, expected_opens in (("known", 3), ("unknown", 5), ("moved", 5), ("open_failed", 4)):
            with self.subTest(mode=mode):
                cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
                cards._drink_disabled_names = {"初星水"}
                cards._wait_for_battle_drink_return = lambda _context: True
                cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
                remaining = ["初星水", "初星湯", "初星湯"]
                state = {"shift": 0, "selected": None}
                opened, read, used = [], [], []
                cards._battle_drink_boxes = lambda _context: [
                    [state["shift"] + index * 40, 0, 20, 20] for index in range(len(remaining))
                ]
                def open_detail(_context, pos, _label):
                    opened.append(pos)
                    state["selected"] = (pos[0] - state["shift"] - 10) // 40
                    return not (mode == "open_failed" and len(opened) == 1)
                cards._open_drink_detail = open_detail
                cards._is_drink_detail_open = lambda *_args: False
                def read_identity(_context):
                    name = remaining[state["selected"]]
                    read.append(name)
                    return (None, "読めない") if mode == "unknown" and name == "初星水" else (name, name)
                cards._read_battle_drink_identity = read_identity
                cards._close_drink_detail = lambda _context: True
                def use_drink(_context):
                    used.append(remaining.pop(state["selected"]))
                    if mode == "moved":
                        state["shift"] += 60
                    return True
                cards._use_drink = use_drink
                context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                    post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())))))
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(cards._consume_battle_drinks(context, ["初星水", "初星湯"], "test"))
                    self.assertEqual(len(opened), expected_opens)
                    self.assertEqual(read.count("初星水"), 1 if mode in ("known", "open_failed") else 3)
                    self.assertEqual(used, ["初星湯", "初星湯"])
                    self.assertEqual(remaining, ["初星水"])
                    # 新批次重新确认身份，不能沿用上批次的跳过记录。
                    before = len(opened)
                    self.assertFalse(cards._consume_battle_drinks(context, ["初星湯"], "test"))
                    self.assertEqual(len(opened), before + 1)

    def test_battle_drink_unconfirmed_bar_change_stops_reuse(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._wait_for_battle_drink_return = lambda _context: True
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
        cards._open_drink_detail = lambda *_args: True
        cards._read_battle_drink_identity = lambda _context: ("初星湯", "初星湯")
        uses = []
        cards._use_drink = lambda _context: uses.append(True) or True
        counts = iter([[[0, 0, 20, 20], [40, 0, 20, 20]], []])  # 2→0 不可能由一瓶消耗造成
        cards._battle_drink_boxes = lambda _context: next(counts)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        with patch.object(COMMON.time, "sleep", return_value=None):
            # 数量未可靠减少一瓶时停止饮料链，不继续使用下一瓶。
            with self.assertRaises(PRODUCE.HifDrinkFlowError):
                cards._consume_battle_drinks(context, ["初星湯"], "test")
        self.assertEqual(uses, [True])

    def test_battle_drink_batch_continues_after_move_page(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._last_turn_count = 4
        cards._drink_imported_names = ["初星黒酢", "ブーストエキス"]
        cards._drink_default_timing = {"mode": "remaining_turn", "turn": 4}
        remaining = ["初星黒酢", "烏龍茶", "初星ホエイプロテイン", "ブーストエキス"]
        cards._drink_catalog_by_key = {name: name for name in remaining}
        state = {"page": "battle", "move_count": 0}
        controller = SimpleNamespace(post_screencap=lambda: SimpleNamespace(
            wait=lambda: SimpleNamespace(get=lambda: state["page"])))
        context = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=controller),
            run_recognition=lambda node, image: SimpleNamespace(hit=(
                image == "move" if node == "ProduceHIF__ProduceRecognitionChooseMoveCards" else image == "battle"
            )),
        )
        def stable_bar(*_args, **_kwargs):
            self.assertEqual(state["page"], "battle")
            return True
        cards._wait_for_drink_list_stable = stable_bar
        selected = []
        cards._open_drink_detail = lambda _context, pos, _label: selected.append(remaining[pos[0]]) or True
        cards._read_battle_drink_identity = lambda _context: (selected[-1], selected[-1])
        def use_drink(_context):
            remaining.remove(selected[-1])
            state["page"] = "move" if selected[-1] == "初星黒酢" else "battle"
            return True
        cards._use_drink = use_drink
        def move_cards(_context, _image):
            state["move_count"] += 1
            state["page"] = "battle"
            return True
        cards._handle_move_cards = move_cards
        def boxes(_context):
            self.assertEqual(state["page"], "battle", "选卡页不能用于瓶数校验")
            return [[index, 0, 1, 1] for index in range(len(remaining))]
        cards._battle_drink_boxes = boxes
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(cards._process_battle_drink_timing(context, 4))
            self.assertFalse(cards._process_battle_drink_timing(context, 4))
        self.assertEqual(selected, ["初星黒酢", "烏龍茶", "初星ホエイプロテイン", "ブーストエキス"])
        self.assertEqual(remaining, [])
        self.assertEqual(state["move_count"], 1)

    def test_battle_drink_disabled_slot_is_cancelled_before_using_next_slot(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._drink_disabled_names = {"初星水"}
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
        cards._wait_for_battle_drink_return = lambda _context: True
        counts = iter([[[0, 0, 20, 20], [40, 0, 20, 20]], [[0, 0, 20, 20]]])
        cards._battle_drink_boxes = lambda _context: next(counts)
        names = iter([("初星水", "初星水"), ("初星湯", "初星湯")])
        cards._read_battle_drink_identity = lambda _context: next(names)
        events = []
        cards._open_drink_detail = lambda _context, pos, _label: events.append(("open", pos)) or True
        cards._close_drink_detail = lambda _context: events.append("cancel") or True
        cards._use_drink = lambda _context: events.append("use") or True
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(cards._consume_battle_drinks(
                context, ["初星水", "初星湯"], "test", max_uses=1))
        self.assertEqual(events, [("open", (10, 10)), "cancel", ("open", (50, 10)), "use"])

    def test_battle_drink_failed_open_rescans_once_before_direct_use(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
        cards._wait_for_battle_drink_return = lambda _context: True
        counts = iter([[[0, 0, 20, 20]], [[0, 0, 20, 20]], []])
        cards._battle_drink_boxes = lambda _context: next(counts)
        attempts = iter([False, True])
        opens = []
        def open_detail(_context, pos, _label):
            opens.append(pos)
            return next(attempts)
        cards._open_drink_detail = open_detail
        cards._is_drink_detail_open = lambda *_args: False
        cards._read_battle_drink_identity = lambda _context: ("初星湯", "初星湯")
        cards._close_drink_detail = lambda _context: self.fail("目标已展开，应直接使用")
        cards._use_drink = lambda _context: True
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())))))
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(cards._consume_battle_drinks(context, ["初星湯"], "test", max_uses=1))
        self.assertEqual(opens, [(10, 10), (10, 10)])

    def test_battle_drink_cancellation_after_identity_does_not_use_drink(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: True
        cards._battle_drink_boxes = lambda _context: [[0, 0, 20, 20]]
        cards._open_drink_detail = lambda *_args: True
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        def read_identity(_context):
            context.tasker.stopping = True
            return "初星湯", "初星湯"
        cards._read_battle_drink_identity = read_identity
        cards._use_drink = lambda _context: self.fail("停止后不可使用饮料")
        cards._close_drink_detail = lambda _context: self.fail("停止后不可点击取消")
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(cards._consume_battle_drinks(context, ["初星湯"], "test"))

    def test_battle_drink_move_failure_stops_without_bar_check(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        context = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())))),
            run_recognition=lambda *_args: SimpleNamespace(hit=True),
        )
        cards._handle_move_cards = lambda *_args: False
        cards._battle_drink_boxes = lambda _context: self.fail("选卡失败不可检查饮料栏")
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(cards._wait_for_battle_drink_return(context))
        context.tasker.stopping = True
        context.tasker.controller.post_screencap = lambda: self.fail("停止后不可截图或处理选卡")
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertFalse(cards._wait_for_battle_drink_return(context))

    def test_combo_only_excludes_all_normal_timings_for_any_drink(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as directory:
            path = pathlib.Path(directory) / "profiles.json"
            path.write_text(json.dumps({
                "profiles": {"集中": [{"id": 22, "use_timing": {"mode": "combo_only"}},
                                      {"id": 28, "use_timing": {"mode": "combo_only"}}]},
                "default_use_timing_profiles": {"集中": {"mode": "remaining_turn", "turn": 4}},
            }), encoding="utf-8")
            cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
            cards.profession = "集中"
            with hif_patch("HIF_DRINK_PROFILES_PATH", str(path)):
                cards._load_hif_battle_drink_policy()
            for name in ("初星黒酢", "初星湯"):
                self.assertNotIn(name, cards._drink_disabled_names)
                self.assertNotIn(name, cards._due_battle_drink_names(4))
                self.assertNotIn(name, cards._due_battle_drink_names(9, first_turn=True))
            used = []
            cards._consume_battle_drinks = lambda _context, names, *_args, **_kwargs: used.extend(names) or True
            self._waiting_sequence(cards)
            self.assertTrue(cards._sequence_waiting_drinks(None))
            self.assertEqual(used, ["初星黒酢"])
            self.assertFalse(cards._valid_battle_drink_timing({"mode": "combo_only"}))
            self.assertFalse(cards._valid_battle_drink_timing(
                {"mode": "combo_only", "turn": 4}, allow_combo_only=True))

    def test_disabled_waiting_drink_is_skipped_without_scanning(self):
        cards = PRODUCE.ProduceHIF__ProduceCardsAuto()
        cards._drink_disabled_names = {"初星黒酢"}
        cards._wait_for_drink_list_stable = lambda *_args, **_kwargs: self.fail("不使用不可进入喝饮流程")
        self._waiting_sequence(cards)
        self.assertFalse(cards._sequence_waiting_drinks(None))
        self.assertTrue(cards._followups.waiting_attempted)

    @staticmethod
    def _waiting_sequence(cards):
        rule = {"targets": ["脚光"], "wait_turns": 3, "wait_after_success": False, "target_policy": "reserve_first",
                "drinks": {"before": [], "after": [], "waiting": ["初星黒酢"], "targets": {"脚光": {"before": [], "after": []}}}}
        cards._sequences = {"国民": rule}
        cards._followups = DECISION.Followups({"国民": rule})
        cards._followups.committed("国民", "start")

    def test_consult_purchase_switch_with_no_checked_drinks_finishes_without_buying(self):
        action = PRODUCE.ProduceHIF__ProduceHIFConsultAuto()
        action._buy_drinks_enabled = lambda _context: True
        action._delete_card_enabled = lambda _context: False
        action._select_priority_shop_drink = lambda *_args: self.fail("未勾选饮料不得购买")
        finished = []
        action._finish_consult = lambda _context: finished.append(True)
        with hif_patch("_hif_drink_priority_names", return_value=[]), \
             patch.object(action, "_shop_finish_guard_active", return_value=False):
            self.assertTrue(action.run_shop(_Context({})))
        self.assertEqual(finished, [True])

    def test_supply_bar_waits_for_two_equal_slot_counts(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        screens = iter([object(), object()])
        controller = SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: next(screens))
            )
        )
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
        counts = iter([3, 4, 4])
        drink._bar_filled_count = lambda _image: next(counts)
        with patch.object(COMMON.time, "sleep", return_value=None):
            _image, filled = drink._wait_for_bar_stable(context, object())
        self.assertEqual(filled, 4)

    def test_receive_button_waits_for_two_matching_ocr_frames(self):
        drink = PRODUCE.ProduceHIF__ProduceHIFDrinkAuto()
        controller = SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: object())
            )
        )
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
        boxes = iter([None, [300, 1050, 100, 80], [300, 1050, 100, 80]])
        drink._ocr_receive_button = lambda *_args: next(boxes)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(
                drink._wait_for_receive_button(context), [300, 1050, 100, 80]
            )

    def test_teacher_event_direct_swap_uses_fourth_card(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        cases = (
            ({swap.SECOND_SWAP_PREFER_FIRST_ACQUIRED_OUT_NODE: {"enabled": True}}, 0, "_delete_card_a"),
            ({swap.SECOND_SWAP_CONSULT_DELETE_NODE: {"enabled": True}}, 1, "_delete_card_b"),
        )
        for nodes, exchange_count, remembered_attr in cases:
            with self.subTest(exchange_count=exchange_count):
                nodes[swap.TEACHER_EVENT_NODE] = {"enabled": True}
                context = _Context(nodes)
                swap.reset_delete_card_state()
                swap._delete_card_exchange_count = exchange_count
                clicked = []
                action = swap()
                action._click = lambda _context, pos: clicked.append(pos)
                action._wait_stable_card_name = lambda _context: (None, "第4张卡")

                self.assertTrue(action.run(context, None))
                self.assertEqual(
                    clicked,
                    [swap.TEACHER_EVENT_CARD_SLOTS[3], swap.NEXT_POS],
                )
                self.assertEqual(getattr(swap, remembered_attr), "第4张卡")




class HifBattleCardRecognitionTest(unittest.TestCase):
    def action(self, profession="集中"):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._load_config(profession)
        return action

    def test_playable_wait_exit_misses_are_consecutive(self):
        for expected, count in ((True,6),):
            action=self.action()
            frames=[]
            def capture():frames.append(1);return object()
            def recognize(name,*_a):
                hit=(len(frames)>=4 if name=="ProduceHIF__ProduceRecognitionSkipRound" else
                     len(frames) not in (1,3) if name=="ProduceHIF__ProduceRecognitionHealthFlag" else False)
                return SimpleNamespace(hit=hit)
            context=SimpleNamespace(tasker=SimpleNamespace(stopping=False,controller=SimpleNamespace(
                post_screencap=lambda:SimpleNamespace(wait=lambda:SimpleNamespace(get=capture)))),run_recognition=recognize)
            action._handle_move_cards=lambda *_a:False
            with patch.object(COMMON.time,"sleep",return_value=None):
                self.assertEqual(action._wait_until_playable(context,confirmation_count=3),expected)
            self.assertEqual(len(frames),count)

    def test_hif_playable_wait_times_out_and_stops_before_screencap(self):
        action=self.action()
        context,_,_=self.controller_context()
        context.run_recognition=lambda name,*_a:SimpleNamespace(hit=name=="ProduceHIF__ProduceRecognitionHealthFlag")
        action._handle_move_cards=lambda *_a:False
        clock = [0.0]

        def advance(seconds):
            clock[0] += seconds

        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=advance):
            self.assertFalse(action._wait_until_playable(context))
        self.assertGreaterEqual(clock[0], action.TIME_OUT)
        context.tasker.stopping=True
        context.tasker.controller.post_screencap=lambda:self.fail("停止后不能先截图")
        self.assertFalse(action._wait_until_playable(context))

    def test_debug_selection_pair_shares_prefix_and_saves_correct_images(self):
        action = self.action()
        action._hif_debug_enabled = True
        before, after = object(), object()
        encoded = []

        def imencode(ext, image):
            self.assertEqual(ext, ".png")
            encoded.append(image)
            payload = b"before" if image is before else b"after"
            return True, SimpleNamespace(tobytes=lambda p=payload: p)

        cv = SimpleNamespace(imencode=imencode)
        with tempfile.TemporaryDirectory() as tmpdir, \
                hif_patch("BASE_DIR", tmpdir), hif_patch("cv2", cv), \
                patch.object(COMMON.time, "time_ns", return_value=123):
            action._hif_log_selection_pair(before, after, 1)
            action._hif_log_selection_pair(before, after, 1)
            folder = pathlib.Path(tmpdir) / "debug" / "custom" / "hif_cards"
            self.assertEqual(sorted(p.name for p in folder.iterdir()),
                             ["123-select-2-after.png", "123-select-2-before.png"])
            self.assertEqual((folder / "123-select-2-before.png").read_bytes(), b"before")
            self.assertEqual((folder / "123-select-2-after.png").read_bytes(), b"after")
        self.assertEqual(encoded, [before, after])


    def test_debug_missing_or_unreadable_switch_does_not_enable_saving(self):
        action = self.action()
        self.assertFalse(action._hif_debug_enabled)
        for node in (None, {}, {"enabled": False}, {"enabled": "true"}):
            self.assertFalse(action._load_hif_debug(SimpleNamespace(get_node_data=lambda _name: node)))
        def fail(_name):
            raise RuntimeError("node unavailable")
        self.assertFalse(action._load_hif_debug(SimpleNamespace(get_node_data=fail)))

    def test_debug_off_does_not_write_and_on_saves_once_per_hand(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                action = self.action()
                action._hif_debug_enabled = enabled
                encoded, logs = [], []
                image = object()

                def imencode(ext, value):
                    encoded.append((ext, value))
                    return True, SimpleNamespace(tobytes=lambda: b"png")

                cv2_stub = SimpleNamespace(imencode=imencode)
                logger = SimpleNamespace(
                    warning=lambda message: self.fail(f"普通手牌诊断不应输出警告: {message}"),
                    info=lambda message: self.fail(f"普通手牌诊断不应刷屏INFO: {message}"),
                    debug=lambda message: logs.append(message) if message.startswith("HIF手牌诊断:") else None)
                ticks = iter([1001, 1002])
                with tempfile.TemporaryDirectory() as tmpdir, \
                        hif_patch("BASE_DIR", tmpdir), hif_patch("cv2", cv2_stub), hif_patch("logger", logger), \
                        patch.object(COMMON.time, "time_ns", side_effect=lambda: next(ticks)):
                    action._hif_log_detection(image, [], "unknown")
                    action._hif_log_detection(image, [], "unknown")
                    folder = pathlib.Path(tmpdir) / "debug" / "custom" / "hif_cards"
                    self.assertEqual(len(logs), 1)
                    self.assertEqual(len(encoded), int(enabled))
                    self.assertEqual(folder.exists(), enabled)
                    if enabled:
                        self.assertEqual(len(list(folder.glob("*.png"))), 1)
                        self.assertEqual(encoded[0], (".png", image))
                    action._reset_hif_recognition()
                    action._hif_log_detection(image, [], "new hand")
                    self.assertEqual(len(encoded), 2 * int(enabled))
                    if enabled:
                        self.assertEqual(len(list(folder.glob("*.png"))), 2)

    @staticmethod
    def controller_context(image=None):
        clicks = []
        image = object() if image is None else image
        controller = SimpleNamespace(
            post_click=lambda x, y: clicks.append((x, y)) or SimpleNamespace(
                wait=lambda: None, job_id=len(clicks), succeeded=True),
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: image)),
        )
        context = SimpleNamespace(tasker=SimpleNamespace(controller=controller, stopping=False),
                                  run_recognition=lambda *_args, **_kwargs: SimpleNamespace(hit=True))
        return context, clicks, image

    def test_basic_cards_use_global_catalog_without_adding_priority(self):
        action = self.action()
        for text in ("落ち着きの基本", "落ち着きの基本+", "落ち着きの基本＋＋"):
            self.assertEqual(action._hif_name_key(text), "落ち着きの基本+")
        self.assertNotIn("落ち着きの基本+", action.priority_index)
        self.assertEqual(action._hif_name_key("思考の基本"), "思考の基本+")
        self.assertEqual(action._hif_name_key("リアクションの", partial=True), "リアクションの基本+")
        self.assertEqual(action._hif_name_key("羽ばたけ!++"), "羽ばたけ！+")

    def test_shared_prefix_is_ambiguous_and_detail_requires_full_name(self):
        action = self.action()
        action._hif_name_index = {"夏夜に咲く思い出": ["summer-a"], "夏夜に響く歌": ["summer-b"]}
        self.assertIsNone(action._hif_name_key("夏夜に", partial=True))
        self.assertIsNone(action._hif_name_key("夏夜に咲く", partial=False))
        self.assertEqual(action._hif_name_key("夏夜に咲く思い出++"), "summer-a")
        action._hif_name_index = {"夏夜": ["short"], "夏夜の歌": ["long"]}
        self.assertIsNone(action._hif_name_key("夏夜", partial=True))
        self.assertEqual(action._hif_name_key("夏夜"), "short")

    def test_shared_prefix_with_explicit_title_end_matches_exact_family(self):
        action = self.action()
        for text in ("アドリブ+", "アドリブ++", "アドリブ＋＋"):
            self.assertEqual(action._hif_name_key(text, partial=True), "アドリブ+")
        self.assertIsNone(action._hif_name_key("アドリブ", partial=True))
        self.assertIsNone(action._hif_name_key("アドリ+", partial=True))
        self.assertIsNone(action._hif_name_key("タイミングの+", partial=True))
        self.assertEqual(action._hif_name_key("アドリブの基本++", partial=True), "アドリブの基本+")

    def test_name_strip_uses_visible_width_without_attribute_icons(self):
        action = self.action()
        reads = []
        def recognize(_name, _image, pipeline_override):
            roi = pipeline_override["ProduceHIF__ProduceIdentityName"]["roi"]
            reads.append(roi)
            return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="アドリブ+")])
        self.assertEqual(action._identify_by_name(SimpleNamespace(run_recognition=recognize),
                                                 object(), [184, 884, 175, 248]), "アドリブ+")
        self.assertEqual(reads, [[184, 1100, 175, 32]])

    def test_plain_shared_prefix_needs_centered_title_and_visible_blank_end(self):
        class Image:
            shape = (1280, 720, 3)
            def __getitem__(self, _region):
                return SimpleNamespace(size=240)
        image = Image()
        cases = (
            ([349, 884, 174, 248], [397, 1100, 97, 28], 239, "アドリブ+"),
            ([513, 884, 169, 250], [562, 1102, 87, 28], 239, "アドリブ+"),
            ([266, 884, 139, 248], [314, 1100, 87, 28], 239, None),  # 后端被裁断
            ([349, 884, 174, 248], [368, 1100, 87, 28], 239, None),  # 长名的左端前缀不居中
            ([349, 884, 174, 248], [397, 1100, 97, 28], 180, None),  # 后面仍有笔画
        )
        for box, text_box, blank, expected in cases:
            with self.subTest(box=box, text_box=text_box, blank=blank):
                action = self.action()
                result = SimpleNamespace(text="アドリブ", box=text_box)
                context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
                    hit=True, filtered_results=[result]))
                with hif_patch("cv2", SimpleNamespace(mean=lambda _region: (blank,) * 4)):
                    self.assertEqual(action._identify_by_name(context, image, box), expected)

    def test_hif_transition_without_skip_does_not_read_turn_count(self):
        for node, expected_reads in (("ProduceHIF__ProduceHIFCardsFlag", 0),):
            with self.subTest(node=node):
                action = PRODUCE.ProduceHIF__ProduceCardsAuto()
                context, _, _ = self.controller_context()
                context.get_node_data = lambda *_a: {}
                action._load_hif_battle_drink_policy = lambda: None
                action._wait_until_playable = lambda *_a, **_k: True
                action._detect_battle_number = lambda *_a: None
                action._is_battle_end = lambda *_a, **_k: False
                action._handle_move_cards = lambda *_a: False
                action._skip_battle_end_animation = lambda *_a: None
                reads, frames = [], []
                action._read_turn_count = lambda *_a: reads.append(_a) or 1
                def recognize(name, *_a, **_k):
                    self.assertEqual(name, "ProduceHIF__ProduceRecognitionSkipRound")
                    frames.append(name)
                    if len(frames) == 2:
                        context.tasker.stopping = True
                    return SimpleNamespace(hit=False)
                context.run_recognition = recognize
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(action.run(context, SimpleNamespace(node_name=node)))
                self.assertEqual(len(reads), expected_reads)

    def test_suggestion_glow_name_strip_keeps_legacy_fallback(self):
        action = self.action()
        reads = []
        def recognize(_name, _image, pipeline_override):
            reads.append(pipeline_override["ProduceHIF__ProduceIdentityName"]["roi"])
            return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(
                text="読めない" if len(reads) == 1 else "わたしだけの思")])
        self.assertEqual(action._identify_by_name(SimpleNamespace(run_recognition=recognize),
                                                 object(), [259, 870, 198, 282]), "わたしだけの思い出+")
        self.assertEqual(reads, [[259, 1102, 198, 32], [259, 1100, 148, 58]])

    def test_overlapped_name_strip_stops_at_right_neighbor(self):
        # 5张手牌时邻牌只隔约123px；整宽会读成「立ち位置チェックシ」这类连读，截到邻牌左缘后可唯一匹配。
        action = self.action()
        reads = []
        def recognize(_name, _image, pipeline_override):
            roi = pipeline_override["ProduceHIF__ProduceIdentityName"]["roi"]
            reads.append(roi)
            text = "立ち位置チェック" if roi[2] < 185 else "立ち位置チェックシ"
            return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text=text)])
        context = SimpleNamespace(run_recognition=recognize)
        self.assertEqual(action._identify_by_name(context, object(), [21, 885, 186, 248], label_right=183),
                         "立ち位置チェック+")
        self.assertEqual(reads, [[21, 1101, 160, 32]])
        self.assertIsNone(action._hif_last_upgraded)

    def test_clipped_name_drops_cut_last_glyph_only_when_clipped(self):
        # 邻牌左缘切坏末字：「シュプレヒコ」读成「シュプレヒニ」。
        action = self.action()
        context = SimpleNamespace(run_recognition=lambda _n, _i, pipeline_override: SimpleNamespace(
            hit=pipeline_override["ProduceHIF__ProduceIdentityName"]["roi"][3] == 32,
            filtered_results=[SimpleNamespace(text="シュプレヒニ")]))
        self.assertEqual(action._identify_by_name(context, object(), [265, 885, 184, 248], label_right=387),
                         "シュプレヒコール+")
        self.assertIsNone(action._identify_by_name(context, object(), [265, 885, 184, 248]))
        # 已带「+」的完整名或不足4字时不去末字。
        for text in ("シュプレヒニ+", "精神ニ"):
            with self.subTest(text=text):
                context = SimpleNamespace(run_recognition=lambda *_a, text=text, **_k: SimpleNamespace(
                    hit=True, filtered_results=[SimpleNamespace(text=text)]))
                self.assertIsNone(action._identify_by_name(context, object(), [18, 885, 186, 248], label_right=141))

    def test_label_right_uses_nearest_overlapping_neighbor_including_useless(self):
        action = self.action()
        result = lambda label, box, score=0.95: SimpleNamespace(label=label, box=box, score=score)
        results = [result("cards", [21, 885, 186, 248]), result("useless", [183, 885, 190, 248]),
                   result("cards", [347, 885, 191, 248]), result("useless", [150, 885, 190, 248], 0.3),
                   result("suggestions", [628, 188, 90, 350])]
        self.assertEqual(action._hif_label_right([21, 885, 186, 248], results), 183)
        self.assertEqual(action._hif_label_right([183, 885, 190, 248], results), 347)
        self.assertIsNone(action._hif_label_right([347, 885, 191, 248], results))
        # 两张牌不重叠时不截断。
        self.assertIsNone(action._hif_label_right([49, 884, 180, 250], [result("cards", [265, 884, 180, 250])]))

    def test_latest_rightmost_split_card_is_one_slot(self):
        action = self.action()
        raw = [[48, 884, 144, 250], [259, 870, 198, 282],
               [482, 884, 148, 250], [580, 884, 91, 248]]
        boxes = action._hif_card_boxes([SimpleNamespace(label="cards", box=box, score=0.9) for box in raw])
        self.assertEqual([box for box, _ in boxes], raw[:3])

    def test_four_cards_with_low_confidence_right_strip_do_not_become_five(self):
        action = self.action()
        raw = [[18,884,177,250], [184,886,175,250], [349,884,136,248],
               [511,886,141,248], [610,884,90,248]]
        scores = [.915, .945, .957, .954, .333]
        boxes = action._hif_card_boxes([SimpleNamespace(label="cards", box=box, score=score)
                                       for box, score in zip(raw, scores)])
        self.assertEqual([box for box, _ in boxes], raw[:4])


    def test_hif_turn_direct_primary_avoids_repeated_detection_review(self):
        action = self.action()
        action._last_turn_count = 5
        reads = []
        def recognize(_name, _image, pipeline_override):
            rule = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
            reads.append(rule)
            self.assertTrue(rule["only_rec"])
            self.assertEqual(rule["threshold"], 0.9)
            return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="4", box=[34,68,56,44])])
        self.assertEqual(action._read_turn_count(SimpleNamespace(run_recognition=recognize), object()), 4)
        self.assertEqual(len(reads), 1)

    def test_hif_turn_failed_direct_read_falls_back_without_accepting_jump(self):
        for previous, expected in ((5, 4), (7, None)):
            action = self.action()
            action._last_turn_count = previous
            reads = []
            def recognize(_name, _image, pipeline_override):
                rule = pipeline_override["ProduceHIF__ProduceRecognitionScore"]
                reads.append(rule)
                if rule["only_rec"]:
                    return SimpleNamespace(hit=False, filtered_results=[])
                self.assertEqual(rule["threshold"], 0.3)
                return SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="4", box=[34,68,56,44])])
            self.assertEqual(action._read_turn_count(SimpleNamespace(run_recognition=recognize), object()), expected)
            self.assertEqual(len(reads), 2)

    def test_name_ocr_reads_catalog_card_and_ignores_attribute_line(self):
        action = self.action()
        context = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
            hit=True, filtered_results=[SimpleNamespace(text="落ち着きの基"), SimpleNamespace(text="M")]))
        self.assertEqual(action._identify_by_name(context, object(), [184, 884, 176, 248]), "落ち着きの基本+")

    def test_suggestion_label_keeps_same_hand_and_offhand_is_rejected(self):
        action = self.action()
        result = lambda label, box: SimpleNamespace(label=label, box=box, score=0.95)
        ordinary = action._hif_card_boxes([
            result("cards", [49, 884, 148, 250]), result("cards", [266, 884, 162, 250])])
        action._hif_bind_hand(ordinary)
        suggested = action._hif_card_boxes([
            result("cards", [49, 884, 147, 250]), result("cards", [154, 884, 83, 250]),
            result("suggestions", [261, 870, 198, 282]), result("cards", [266, 884, 162, 250]),
            result("suggestions", [628, 188, 90, 350]), result("useless", [482, 884, 180, 250])])
        self.assertEqual(len(suggested), 2)
        self.assertTrue(action._hif_same_geometry(suggested))

    def test_hif_unreadable_name_never_matches_neighbor_template(self):
        action = self.action()
        context = SimpleNamespace(run_recognition=lambda *_a, **_k:
            self.fail("HIF 卡名未识别时不得调用卡面模板匹配"))
        with patch.object(action, "_identify_by_name", return_value=None) as ocr:
            self.assertIsNone(action._identify_card(context, object(), [100, 884, 180, 250])[0])
            self.assertEqual(ocr.call_count, 1)

    def test_raised_selected_card_does_not_delete_real_neighbor(self):
        action = self.action()
        results = [SimpleNamespace(label="cards", box=box, score=0.9) for box in (
            [20, 860, 187, 246], [160, 882, 123, 250], [266, 884, 138, 250])]
        self.assertEqual(len(action._hif_card_boxes(results)), 3)

    def test_preview_keeps_target_identity_when_neighbor_temporarily_missing(self):
        action = self.action()
        full = [([100, 884, 180, 250], 0.9), ([320, 884, 180, 250], 0.9)]
        action._hif_bind_hand(full)
        action._hif_detail_keys[0] = "落ち着きの基本+"
        action._hif_detail_attempted.add(0)
        partial = [([110, 858, 180, 250], 0.9)]
        self.assertEqual(action._hif_preview_box(partial, 0), partial[0][0])
        action._hif_bind_hand(partial)
        self.assertEqual(action._hif_detail_keys, {0: "落ち着きの基本+"})

    def test_right_edge_strip_preserves_slot_and_probe_progress(self):
        action = self.action()
        ordinary = [([x, 884, 139, 250], 0.9) for x in (18, 142, 266, 389, 513)]
        action._hif_bind_hand(ordinary)
        action._hif_detail_keys[4] = "シュプレヒコール+"
        action._hif_detail_attempted.add(4)
        action._hif_probe_started_at = 100.0
        narrow = ordinary[:4] + [([595, 884, 104, 248], 0.8)]
        self.assertEqual(action._hif_preview_box(narrow, 4), narrow[4][0])
        for _ in range(3):
            action._hif_bind_hand(narrow)
            raised = ordinary[:4] + [([511, 860, 147, 246], 0.9)]
            self.assertEqual(action._hif_preview_box(raised, 4), raised[4][0])
            action._hif_bind_hand(raised)
            action._hif_bind_hand(ordinary)
            self.assertEqual(action._hif_detail_keys, {4: "シュプレヒコール+"})
            self.assertEqual(action._hif_detail_attempted, {4})
            self.assertEqual(action._hif_probe_started_at, 100.0)

    def test_preview_ignores_flickering_middle_card_beside_raised_card(self):
        # 实测：详情补认后第2张保持抬起，第3张带建议光效的牌一帧有一帧无。
        action = self.action()
        four = [([19, 885, 185, 248], 0.96), ([141, 858, 189, 252], 0.96),
                ([388, 885, 189, 248], 0.95), ([512, 884, 188, 248], 0.96)]
        action._hif_bind_hand(four)
        for middle in ([261, 874, 192, 259], [303, 872, 158, 269]):
            five = sorted(four + [(middle, 0.9)], key=lambda item: item[0][0] + item[0][2] // 2)
            self.assertEqual(action._hif_preview_box(five, 0), four[0][0])
            self.assertEqual(action._hif_preview_box(five, 2), four[2][0])
        # 卡位整体移动（换手/新抽牌）仍拒绝点击。
        shifted = [([49, 884, 187, 250], 0.9), ([265, 885, 187, 248], 0.9), ([482, 884, 189, 249], 0.9)]
        self.assertIsNone(action._hif_preview_box(shifted, 0))

    OCCLUSION_FIVE = [([19, 885, 185, 248], 0.96), ([141, 858, 189, 252], 0.96), ([261, 874, 192, 259], 0.9),
                      ([388, 885, 189, 248], 0.95), ([512, 884, 189, 249], 0.96)]

    def test_known_card_hidden_by_raised_neighbor_is_filled_back_at_its_slot(self):
        # 实测：看完第2张详情后它保持抬起，第3张「魅惑のパフォーマンス+」一帧有一帧无。
        action = self.action()
        action._last_turn_count = 7
        five = self.OCCLUSION_FIVE
        four = five[:2] + five[3:]
        action._hif_bind_hand(five)
        keys = ["スポットライト+", "スポットライト+", "魅惑のパフォーマンス+", "オーバードライブ+", "全身全霊+"]
        action._hif_detail_keys.update(enumerate(keys))
        with hif_patch("logger"):
            for _ in range(3):
                filled = action._hif_fill_occluded(four, [])
                self.assertEqual([box for box, _ in filled], [box for box, _ in five])
                action._hif_bind_hand(filled)
                self.assertEqual(action._hif_detail_keys, dict(enumerate(keys)))
            # 相邻牌没有抬起、该卡位已是不可用牌、或手牌整体移位时都不补。
            flat = [([box[0], 885, box[2], 248], score) for box, score in four]
            self.assertEqual(action._hif_fill_occluded(flat, []), flat)
            useless = [SimpleNamespace(label="useless", box=[262, 885, 190, 248], score=0.96)]
            self.assertEqual(action._hif_fill_occluded(four, useless), four)
            shifted = [([x - 93, 885, 186, 248], 0.9) for x in (113, 278, 442, 606)]
            self.assertEqual(action._hif_fill_occluded(shifted, []), shifted)
            action._hif_detail_keys.pop(2)
            self.assertEqual(action._hif_fill_occluded(four, []), four)

    def test_occluded_fill_ignores_unusable_neighbor_and_glow_artifacts(self):
        # 实测 19:26：第1张补认后抬起，第2张魅惑15秒内几乎每帧漏检；第3张是游戏内不可用牌。
        action = self.action()
        action._last_turn_count = 6
        hand = [([19, 885, 185, 248], 0.96), ([141, 884, 187, 249], 0.94),
                ([388, 884, 189, 248], 0.95), ([512, 885, 189, 247], 0.96)]
        action._hif_bind_hand(hand)
        action._hif_detail_keys.update({0: "巻き返し+", 1: "魅惑のパフォーマンス+", 2: "立ち回りの基本+", 3: "スポットライト+"})
        frame = [([19, 858, 187, 252], 0.96), ([388, 885, 188, 248], 0.95), ([512, 885, 189, 248], 0.96)]
        results = [SimpleNamespace(label="useless", box=[263, 885, 188, 249], score=0.965),
                   SimpleNamespace(label="useless", box=[148, 879, 229, 255], score=0.59)]
        with hif_patch("logger"):
            filled = action._hif_fill_occluded(frame, results)
        self.assertEqual([box for box, _ in filled], [frame[0][0], hand[1][0], frame[1][0], frame[2][0]])

    def test_hidden_target_beside_raised_neighbor_is_selected_at_recorded_slot(self):
        action = self.action()
        five = self.OCCLUSION_FIVE
        four = five[:2] + five[3:]
        action._hif_bind_hand(five)
        self.assertEqual(action._hif_preview_box(four, 2), five[2][0])
        self.assertEqual(action._hif_preview_box(four, 0), five[0][0])
        # 相邻牌没有抬起时，目标漏框仍不点击。
        flat = [([box[0], 885, box[2], 248], score) for box, score in four]
        self.assertIsNone(action._hif_preview_box(flat, 2))

    def test_battle_log_repeats_are_collapsed_until_content_changes(self):
        action = self.action()
        messages = []
        logger = SimpleNamespace(info=messages.append)
        with hif_patch("logger", logger):
            for _ in range(3):
                action._hif_log_changed("decide", "拟出牌=A")
            action._hif_log_changed("decide", "拟出牌=B")
            action._hif_log_changed("hand", "手牌 x=1", signature="same")
            action._hif_log_changed("hand", "手牌 x=2", signature="same")
            action._hif_log_reset("decide")
            action._hif_log_changed("decide", "拟出牌=B")
        self.assertEqual(messages, ["拟出牌=A", "拟出牌=B（上一条重复2次已省略）", "手牌 x=1", "拟出牌=B"])

    def test_ambiguous_overlap_does_not_assign_identity_or_click_target(self):
        action = self.action()
        action._hif_bind_hand([([513, 884, 139, 250], 0.9)])
        action._hif_detail_keys[0] = "シュプレヒコール+"
        partials = [([595, 884, 104, 248], 0.8), ([605, 884, 94, 248], 0.8)]
        self.assertIsNone(action._hif_preview_box(partials, 0))
        action._hif_bind_hand(partials)
        self.assertEqual(action._hif_detail_keys, {})

    def test_only_two_matching_hand_observations_cache_identity(self):
        action = self.action()
        first = [{"box": [18, 884, 139, 250], "key": "存在感+"}]
        changed = [{"box": [18, 884, 139, 250], "key": "精神統一+"}]
        self.assertEqual(action._confirm_card_hand(first), "wait")
        self.assertEqual(action._hif_detail_keys, {})
        self.assertEqual(action._confirm_card_hand(first), "stable")
        self.assertEqual(action._hif_detail_keys, {0: "存在感+"})
        action._reset_hif_recognition()
        self.assertEqual(action._hif_detail_keys, {})
        with patch.object(PRODUCE._hif_recovery, "now", side_effect=[100.0, 116.0]):
            self.assertEqual(action._confirm_card_hand(first), "wait")
            self.assertEqual(action._confirm_card_hand(changed), "stable")
        self.assertEqual(action._hif_detail_keys, {})  # 超时的最后一帧不计为两帧确认。

    def test_temporarily_missing_neighbor_restores_cached_identity_and_attempt(self):
        action = self.action()
        full = [([x, 884, 139, 250], 0.9) for x in (18, 142, 266, 389, 513)]
        action._hif_bind_hand(full)
        keys = ["始まりの合図+", "シュプレヒコール+", "あなたがくれた夢+", "精神統一+", "存在感+"]
        action._hif_detail_keys = dict(enumerate(keys))
        action._hif_detail_attempted.add(2)
        partial = [full[0], ([142, 858, 142, 248], 0.9), ([382, 870, 148, 278], 0.9), full[4]]
        for _ in range(3):
            action._hif_bind_hand(partial)
            self.assertEqual([action._hif_detail_keys[i] for i in range(4)], [keys[0], keys[1], keys[3], keys[4]])
            self.assertEqual(len(action._hif_missing_cards), 1)
            action._hif_bind_hand(full)
            self.assertEqual(action._hif_detail_keys, dict(enumerate(keys)))
            self.assertEqual(action._hif_detail_attempted, {2})
        action._reset_hif_recognition()
        self.assertEqual(action._hif_missing_cards, [])

    def test_loop_log_extra_strip_is_removed_without_removing_neighbor(self):
        action = self.action()
        raw = [[19, 886, 139, 248], [141, 886, 141, 248], [266, 884, 138, 250],
               [389, 884, 139, 250], [511, 884, 148, 248], [597, 888, 102, 246]]
        boxes = action._hif_card_boxes([SimpleNamespace(label="cards", box=box, score=0.95) for box in raw])
        self.assertEqual(len(boxes), 5)
        self.assertEqual(boxes[-1][0], raw[-2])

    def test_extra_box_does_not_clear_other_cards_probe_progress(self):
        action = self.action()
        ordinary = [([x, 884, w, 250], 0.9) for x, w in ((19, 139), (141, 141), (266, 138), (389, 139), (511, 148))]
        raised = [([x, y, w, h], 0.9) for x, y, w, h in (
            (19, 858, 187, 246), (159, 882, 123, 250), (266, 884, 138, 250),
            (389, 884, 139, 250), (509, 870, 198, 282))]
        action._hif_bind_hand(ordinary)
        action._hif_detail_keys[1] = "落ち着きの基本+"
        action._hif_detail_attempted.update((0, 1))
        for _ in range(3):
            action._hif_bind_hand(ordinary + [([597, 888, 102, 246], 0.8)])
            action._hif_bind_hand(raised)
            action._hif_bind_hand(ordinary)
            self.assertEqual(action._hif_detail_keys[1], "落ち着きの基本+")
            self.assertTrue({0, 1}.issubset(action._hif_detail_attempted))

    def test_total_detail_timeout_enters_decision_and_survives_box_fluctuation(self):
        action = self.action()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_probe_started_at = 100.0
        cards = [{"key": None, "box": boxes[0][0], "conf": 0.9}]
        with patch.object(PRODUCE._hif_recovery, "now", return_value=116.0):
            self.assertFalse(action._hif_probe_unknowns(None, None, cards, detection_results=[]))
        self.assertTrue(action._hif_probe_expired)
        action._hif_bind_hand(boxes + [([320, 884, 100, 250], 0.8)])
        self.assertFalse(action._hif_probe_unknowns(None, None, cards, detection_results=[]))
        self.assertEqual(action._decide(None, cards)["type"], "play")

    def test_unconfigured_identity_uses_unknown_priority(self):
        action = self.action("全力")
        action.priority_index = {"レスポンスの基本+": 15}
        action.unknown_priority = 15.5
        action.conditional_priority_rules = {}
        self.assertEqual(action._full_power_priority({"key": "スピーチの基本+"}, 5)[:2], (15.5, 15.5))
        action = self.action()
        action.unknown_priority = 20
        cards = [{"key": "落ち着きの基本+", "box": [100, 884, 180, 250], "conf": 0.9},
                 {"key": "精神統一+", "box": [320, 884, 180, 250], "conf": 0.9}]
        self.assertEqual(action._decide(None, cards)["key"], "精神統一+")

    def test_hif_decision_log_distinguishes_identity_from_priority_source(self):
        for profession in ("集中", "全力"):
            for key, source in ((None, "默认（暂未识别）"),
                                ("落ち着きの基本+", "未配置默认"),
                                ("存在感+", "卡牌配置")):
                with self.subTest(profession=profession, key=key):
                    action = self.action(profession)
                    action.priority_index = {"存在感+": 1}
                    action.unknown_priority = 20
                    action.use_conditions = {}
                    action.conditional_priority_rules = {}
                    info_logs, debug_logs = [], []
                    cards = [{"key": key, "box": [100,884,180,250], "conf": 0.9}]
                    with hif_patch("logger", SimpleNamespace(info=info_logs.append, debug=debug_logs.append)):
                        decision = action._decide(None, cards)
                    self.assertEqual(decision["key"], key)
                    self.assertTrue(any(f"优先级来源={source}" in log for log in debug_logs))
                    self.assertFalse(any("未知卡" in log for log in (*info_logs, *debug_logs)))
                    expected_label = key.rstrip("+") if key else "暂未识别"
                    self.assertTrue(any(f"拟出牌「{expected_label}」" in log for log in info_logs), info_logs)

    def test_empty_hand_needs_two_observations_and_unknown_never_skips(self):
        action = self.action()
        action._hif_log_detection = lambda *_args: None
        context = SimpleNamespace(run_recognition=lambda *_a: SimpleNamespace(hit=True))
        with patch.object(PRODUCE._hif_recovery, "now", side_effect=[100, 101]):
            self.assertFalse(action._hif_no_playable_hand(context, None, []))
            self.assertTrue(action._hif_no_playable_hand(context, None, []))
        action._reset_hif_recognition()
        context.run_recognition = lambda *_a: SimpleNamespace(hit=False)
        with patch.object(PRODUCE._hif_recovery, "now", side_effect=[100, 115]):
            self.assertFalse(action._hif_no_playable_hand(context, None, []))
            self.assertFalse(action._hif_no_playable_hand(context, None, []))
        self.assertTrue(action._hif_empty_timeout_reported)
        self.assertIsNone(action._hif_skip_reason)

    def test_game_unusable_cards_override_false_empty_detection(self):
        action = self.action()
        action._hif_log_detection = lambda *_args: None
        action._is_drink_detail_open = lambda *_args: False
        action._last_turn_count = 9
        action._read_turn_count = lambda *_args: self.fail("_hif_no_playable_hand 不应二次调用 _read_turn_count")
        calls = []
        def read(name, _image):
            calls.append(name)
            return SimpleNamespace(hit=True)
        context = SimpleNamespace(run_recognition=read)
        result = SimpleNamespace(label="useless", score=0.95, box=[100, 884, 180, 250])
        self.assertFalse(action._hif_no_playable_hand(context, None, [result]))
        self.assertTrue(action._hif_no_playable_hand(context, None, [result]))
        self.assertEqual(action._hif_skip_reason, "游戏内不可用")
        self.assertNotIn("ProduceHIF__ProduceRecognitionNoCards", calls)

    def test_mixed_playable_and_unusable_cards_are_not_empty_or_all_unusable(self):
        action = self.action()
        action._hif_log_detection = lambda *_args: None
        context = SimpleNamespace(run_recognition=lambda *_a: self.fail("有手牌框时不能查询无牌模板"))
        results = [SimpleNamespace(label=label, score=0.95, box=[100 + 200 * i, 884, 180, 250])
                   for i, label in enumerate(("cards", "useless"))]
        self.assertFalse(action._hif_no_playable_hand(context, None, results))
        self.assertIsNone(action._hif_skip_reason)

    def test_unusable_observations_must_be_consecutive(self):
        action = self.action()
        action._hif_log_detection = lambda *_args: None
        action._is_drink_detail_open = lambda *_args: False
        action._read_turn_count = lambda *_args: self.fail("_hif_no_playable_hand 不应二次调用 _read_turn_count")
        context = SimpleNamespace(run_recognition=lambda *_a: SimpleNamespace(hit=True))
        result = SimpleNamespace(label="useless", score=0.95, box=[100, 884, 180, 250])
        self.assertFalse(action._hif_no_playable_hand(context, None, [result], current_turn=9))
        self.assertFalse(action._hif_no_playable_hand(context, None, [], current_turn=9))
        self.assertFalse(action._hif_no_playable_hand(context, None, [result], current_turn=9))
        self.assertTrue(action._hif_no_playable_hand(context, None, [result], current_turn=9))
        self.assertEqual(action._hif_skip_reason, "游戏内不可用")

    def test_skip_reason_survives_recognition_reset_and_is_cleared_after_skip(self):
        action = self.action()
        action._hif_skip_reason = "游戏内不可用"
        action._wait_until_playable = lambda *_a: True
        context = SimpleNamespace(run_task=lambda *_a: None)
        with patch.object(COMMON.logger, "info") as log:
            action._skip_round(context)
        self.assertTrue(any("HIF跳过回合: 游戏内不可用" in str(c) for c in log.call_args_list))
        self.assertIsNone(action._hif_skip_reason)

    def test_use_condition_skip_is_distinct_from_game_unusable(self):
        action = self.action()
        action.profession = "好印象"
        action._last_turn_count = 6
        action.use_conditions = {"アドリブ+": [{"remaining_turns_lte": 2}]}
        hand = [{"key": "アドリブ+", "box": [100, 884, 180, 250], "conf": 0.95}]
        self.assertEqual(action._decide_legacy(None, hand)["type"], "skip")
        self.assertIn("使用限制未满足", action._hif_skip_reason)
        self.assertIn("アドリブ", action._hif_skip_reason)
        self.assertIn("剩余≤2回合", action._hif_skip_reason)

    def test_detail_cache_is_cleared_when_hand_changes(self):
        action = self.action()
        action._hif_bind_hand([([100, 884, 180, 250], 0.9)])
        action._hif_detail_keys[0] = "落ち着きの基本+"
        action._hif_detail_attempted.add(0)
        action._hif_bind_hand([([300, 884, 180, 250], 0.9)])
        self.assertEqual(action._hif_detail_keys, {})
        self.assertEqual(action._hif_detail_attempted, set())

    def test_unknown_detail_is_probed_once_per_hand(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        detections = [SimpleNamespace(label="cards", box=boxes[0][0], score=0.9)]
        fresh, recognized = object(), []
        def recognize(node, frame):
            self.assertEqual(node, "ProduceHIF__ProduceRecognitionCards")
            self.assertIs(frame, fresh)
            recognized.append(frame)
            return SimpleNamespace(all_results=detections)
        context.run_recognition = recognize
        context.tasker.controller.post_screencap = lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: fresh))
        action._hif_select_card = lambda *_a: image
        action._hif_read_detail = lambda *_a: ("落ち着きの基本+", "落ち着きの基本++")
        action._hif_clear_selection = lambda *_a: True
        cards = [{"key": None, "box": boxes[0][0]}]
        with patch.object(action, "_hif_log_detection") as diagnostic:
            self.assertTrue(action._hif_probe_unknowns(context, image, cards, detection_results=detections))
        self.assertIs(diagnostic.call_args.args[0], image)
        self.assertIs(diagnostic.call_args.args[1], detections)
        self.assertEqual(action._hif_detail_keys[0], "落ち着きの基本+")
        self.assertFalse(action._hif_probe_unknowns(context, fresh, cards, detection_results=detections))
        self.assertEqual(recognized, [fresh])
        self.assertEqual(clicks, [])

    def test_probe_clears_selection_before_rechecking_hand(self):
        # 实测：补认第2张后它仍选中，邻牌被遮挡/判为不可用，残缺手牌被当作整手决策。
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([19, 885, 188, 248], 0.95), ([265, 885, 183, 248], 0.95),
                 ([387, 885, 190, 247], 0.94), ([512, 885, 188, 248], 0.96)]
        selected = [([265, 857, 188, 251], 0.96), ([512, 884, 188, 249], 0.96)]
        action._hif_bind_hand(boxes)
        frames = []
        action._hif_frame_boxes = lambda *_a: boxes if clicks else selected
        action._hif_has_select = lambda _c, _i, box: not clicks and box[1] < 870
        action._hif_panel_top = lambda *_a: None if clicks else 584
        action._hif_select_card = lambda *_a: image
        action._hif_read_detail = lambda *_a: ("オーバードライブ+", "オーバードライブ+")
        action._hif_log_detection = lambda *_a: frames.append(_a)
        cards = [{"key": "魅惑のパフォーマンス+"}, {"key": None}, {"key": "スポットライト+"}, {"key": "ウォームアップの基本+"}]
        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._hif_probe_unknowns(context, image, cards, detection_results=[]))
        self.assertEqual(clicks, [action.HIF_DESELECT_POS])
        self.assertIsNone(action._hif_selection_index)
        self.assertEqual(len(action._hif_hand_geometry), 4)
        self.assertEqual(action._hif_detail_keys[1], "オーバードライブ+")

    def test_clear_selection_does_not_click_when_nothing_selected(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_selection_index = 0
        action._hif_frame_boxes = lambda *_a: boxes
        action._hif_has_select = lambda *_a: False
        action._hif_panel_top = lambda *_a: None
        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action._hif_clear_selection(context))
        self.assertEqual(clicks, [])
        self.assertIsNone(action._hif_selection_index)

    def test_clear_selection_never_taps_card_and_reports_failure(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([100, 858, 180, 250], 0.9)]
        action._hif_frame_boxes = lambda *_a: boxes
        action._hif_has_select = lambda *_a: True
        action._hif_panel_top = lambda *_a: 584
        clock = iter(range(0, 1000))
        with patch.object(COMMON.time, "sleep"), patch.object(PRODUCE._hif_recovery, "now", side_effect=lambda: next(clock)):
            self.assertFalse(action._hif_clear_selection(context))
        self.assertEqual(clicks, [action.HIF_DESELECT_POS] * action.HIF_CARD_CLICK_ATTEMPTS)

    def test_unclear_selection_does_not_click(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_frame_boxes = lambda *_a: boxes
        action._hif_selected_index = lambda *_a: -2
        self.assertIsNone(action._hif_select_card(context, image, 0))
        self.assertEqual(clicks, [])

    def test_stale_selection_hint_clears_only_after_two_complete_unselected_frames(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([19, 884, 178, 250], 0.95), ([184, 884, 176, 250], 0.95),
                 ([349, 884, 174, 250], 0.95), ([513, 884, 158, 250], 0.95)]
        action._hif_bind_hand(boxes)
        action._hif_selection_index = 0
        action._hif_has_select = lambda *_a: False
        action._hif_panel_top = lambda *_a: None
        self.assertEqual(action._hif_selected_index(context, image, boxes), -2)
        self.assertEqual(action._hif_selected_index(context, image, boxes), -1)
        self.assertIsNone(action._hif_selection_index)
        self.assertEqual(clicks, [])

    def test_missing_select_ocr_does_not_clear_hint_when_panel_or_raised_card_remains(self):
        for panel, top in ((584, 884), (None, 858)):
            with self.subTest(panel=panel, top=top):
                action = self.action()
                context, _, image = self.controller_context()
                boxes = [([100, top, 180, 250], 0.9)]
                action._hif_bind_hand(boxes)
                action._hif_selection_index = 0
                action._hif_has_select = lambda *_a: False
                action._hif_panel_top = lambda *_a: panel
                for _ in range(3):
                    self.assertEqual(action._hif_selected_index(context, image, boxes), -2)
                self.assertEqual(action._hif_selection_index, 0)

    def test_preplay_transient_missing_box_preserves_detail_progress(self):
        action = self.action()
        context, clicks, _ = self.controller_context()
        boxes = [([100, 884, 180, 250], 0.9), ([320, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_detail_keys[0] = "アドリブ+"
        action._hif_detail_attempted.add(0)
        action._hif_probe_started_at = 100.0
        action._hif_frame_boxes = lambda *_a: boxes[:1]
        self.assertFalse(action._play_hif_card(context, boxes[1][0]))
        self.assertEqual(action._hif_detail_keys, {0: "アドリブ+"})
        self.assertEqual(action._hif_detail_attempted, {0})
        self.assertEqual(action._hif_probe_started_at, 100.0)
        self.assertEqual(clicks, [])

    def test_empty_detection_frame_preserves_detail_until_empty_hand_is_confirmed(self):
        action = self.action()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_detail_keys[0] = "アドリブ+"
        action._hif_detail_attempted.add(0)
        action._hif_log_detection = lambda *_a: None
        context = SimpleNamespace(run_recognition=lambda *_a: SimpleNamespace(hit=False))
        self.assertFalse(action._hif_no_playable_hand(context, None, []))
        self.assertEqual(action._hif_detail_keys, {0: "アドリブ+"})
        self.assertEqual(action._hif_detail_attempted, {0})

    def test_play_selected_card_commits_once_and_unselected_selects_first(self):
        for already_selected, expected_clicks in ((True, 1), (False, 2)):
            with self.subTest(already_selected=already_selected):
                action = self.action()
                context, clicks, _ = self.controller_context()
                boxes = [([100, 858, 180, 250], 0.9)]
                action._hif_bind_hand(boxes)
                action._hif_frame_boxes = lambda *_a: boxes
                action._hif_selected_index = lambda *_a: 0 if already_selected else -1
                selected = lambda: len(clicks) == (0 if already_selected else 1)
                action._hif_has_select = lambda *_a: selected()
                action._hif_panel_top = lambda *_a: 584 if selected() else None
                # 确认出牌点击后模拟真实过场 SKIP 隐去，通过 P0-8 三级仲裁确认出牌。
                context.run_recognition = lambda name, *_a, **_k: SimpleNamespace(
                    hit=not (name == "ProduceHIF__ProduceRecognitionSkipRound" and len(clicks) >= expected_clicks),
                )
                action._wait_until_playable = lambda *_a, **_k: True
                with patch.object(COMMON.time, "sleep", return_value=None):
                    self.assertTrue(action._play_hif_card(context, boxes[0][0]))
                self.assertEqual(len(clicks), expected_clicks)

    def test_selected_trouble_card_with_missing_detection_commits_once(self):
        action = self.action()
        context, clicks, _ = self.controller_context()
        boxes = [([270, 886, 182, 246], 0.95)]
        action._hif_bind_hand(boxes)
        # 最新眠気日志：点击前有框，选中后模型只识别到上方详情面板。
        action._hif_frame_boxes = lambda *_a: boxes if not clicks else []
        action._hif_selected_index = lambda *_a: -1
        action._hif_has_select = lambda *_a: len(clicks) == 1
        action._hif_panel_top = lambda *_a: 584 if len(clicks) == 1 else None
        action._wait_until_playable = lambda *_a, **_k: True
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action._play_hif_card(context, boxes[0][0]))
        self.assertEqual(clicks, [(361, 1009), (361, 1009)])

    def test_missing_target_fallback_requires_current_selection_evidence(self):
        action = self.action()
        context, _, image = self.controller_context()
        boxes = [([270, 886, 182, 246], 0.95)]
        action._hif_bind_hand(boxes)
        for hint, panel, selected, detected in (
                (None, 584, True, []), (0, None, True, []), (0, 584, False, []),
                (0, 584, True, [([500, 858, 180, 250], 0.95)])):
            with self.subTest(hint=hint, panel=panel, selected=selected, detected=detected):
                action._hif_selection_index = hint
                action._hif_panel_top = lambda *_a: panel
                action._hif_has_select = lambda *_a: selected
                self.assertIsNone(action._hif_preview_box(detected, 0, context=context, image=image))

    def test_selection_waits_through_unconfirmed_missing_frame(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([270, 886, 182, 246], 0.95)]
        action._hif_bind_hand(boxes)
        frames = iter([boxes, [], boxes, boxes])
        action._hif_frame_boxes = lambda *_a: next(frames)
        action._hif_selected_index = lambda *_a: -1
        action._hif_panel_top = lambda *_a: 584
        action._hif_has_select = lambda *_a: len(clicks) == 1
        # 第一帧漏框时连 SELECT 也暂不可读，后两帧恢复。
        selected = iter([False, True, True])
        action._hif_has_select = lambda *_a: next(selected)
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertIsNotNone(action._hif_select_card(context, image, 0))
        self.assertEqual(len(clicks), 1)

    def test_rechecking_selected_card_without_click_does_not_report_missed_click(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_frame_boxes = lambda *_a: boxes
        action._hif_selected_index = lambda *_a, pending=True: 0 if pending else -1
        action._hif_has_select = lambda *_a: False
        action._hif_panel_top = lambda *_a: None
        tick, debug_logs, info, warnings = [0.0], [], [], []
        def clock():
            tick[0] += 0.25
            return tick[0]
        with patch.object(COMMON.time, "sleep", return_value=None), patch.object(PRODUCE._hif_recovery, "now", clock), \
                hif_patch("logger", SimpleNamespace(debug=debug_logs.append, info=info.append, warning=warnings.append)):
            self.assertIsNone(action._hif_select_card(context, image, 0))
        self.assertEqual(clicks, [])
        self.assertEqual(info, [])
        self.assertTrue(any("原选中状态已消失（本次未点击）" in line for line in debug_logs))
        self.assertFalse(any("重试" in line or "点击未命中" in line for line in warnings))

    def test_failed_controller_click_does_not_enter_selected_state_wait_or_retry(self):
        action = self.action()
        context, clicks, image = self.controller_context()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_frame_boxes = lambda *_a: boxes
        action._hif_selected_index = lambda *_a, **_k: -1
        action._hif_has_select = lambda *_a: self.fail("点击执行失败不进入点击后的画面判断")
        context.tasker.controller.post_click = lambda x,y: clicks.append((x,y)) or SimpleNamespace(
            wait=lambda: None, job_id=333, succeeded=False)
        warnings = []
        with hif_patch("logger", SimpleNamespace(info=lambda _line: None, warning=warnings.append)):
            self.assertIsNone(action._hif_select_card(context, image, 0))
        self.assertEqual(clicks, [(190, 1009)])
        self.assertTrue(any("第1张" in line and "未成功" in line for line in warnings), warnings)
        self.assertFalse(any("重试" in line for line in warnings))

    def test_waiting_after_click_does_not_log_stale_preclick_hint(self):
        action = self.action()
        context, _, image = self.controller_context()
        boxes = [([100, 884, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_selection_index = 0
        action._hif_has_select = lambda *_a: False
        action._hif_panel_top = lambda *_a: None
        info = []
        with hif_patch("cv2", object()), \
                hif_patch("logger", SimpleNamespace(info=info.append)):
            self.assertEqual(action._hif_selected_index(context, image, boxes, pending=False), -1)
            self.assertEqual(action._hif_selected_index(context, image, boxes, pending=False), -1)
            self.assertEqual(action._hif_selection_index, 0)
            self.assertEqual(info, [])

    def test_missed_selection_diagnostic_respects_debug_switch(self):
        for enabled in (False, True):
            action = self.action()
            context, clicks, image = self.controller_context()
            action._hif_debug_enabled = enabled
            boxes = [([100, 884, 180, 250], 0.9)]
            action._hif_bind_hand(boxes)
            action._hif_frame_boxes = lambda *_a: boxes
            action._hif_selected_index = lambda *_a, **_k: -1
            action._hif_has_select = lambda *_a: len(clicks) >= 2
            action._hif_panel_top = lambda *_a: 584 if len(clicks) >= 2 else None
            diagnostics = []
            action._hif_log_selection_pair = lambda *args: diagnostics.append(args) if action._hif_debug_enabled else None
            context.run_recognition = lambda *_a, **_k: SimpleNamespace(hit=True, all_results=[])
            tick = [0.0]
            def clock():
                tick[0] += 0.25
                return tick[0]
            with patch.object(COMMON.time, "sleep", return_value=None), patch.object(PRODUCE._hif_recovery, "now", clock):
                self.assertIsNotNone(action._hif_select_card(context, image, 0))
            self.assertEqual(len(clicks), 2)
            self.assertEqual(len(diagnostics), int(enabled))

    def test_missed_selection_and_missed_commit_retry_only_after_state_confirmation(self):
        for missed_phase, expected_clicks in (("select", 3), ("commit", 2)):
            with self.subTest(missed_phase=missed_phase):
                action = self.action()
                context, clicks, _ = self.controller_context()
                boxes = [([100, 858, 180, 250], 0.9)]
                action._hif_bind_hand(boxes)
                # 确认出牌点击后模拟牌已打出移出手牌，通过 P0-8 几何变化确认。
                action._hif_frame_boxes = lambda *_a: boxes if len(clicks) < expected_clicks else []
                if missed_phase == "select":
                    selected = lambda: len(clicks) == 2
                    action._hif_selected_index = lambda *_a, **_k: -1
                else:
                    selected = lambda: len(clicks) <= 1
                    action._hif_selected_index = lambda *_a, **_k: 0
                action._hif_has_select = lambda *_a: selected()
                action._hif_panel_top = lambda *_a: 584 if selected() else None
                action._wait_until_playable = lambda *_a, **_k: True
                tick = [0.0]
                def clock():
                    tick[0] += 0.25
                    return tick[0]
                with patch.object(COMMON.time, "sleep", return_value=None), patch.object(PRODUCE._hif_recovery, "now", clock):
                    self.assertTrue(action._play_hif_card(context, boxes[0][0]))
                self.assertEqual(len(clicks), expected_clicks)

    def test_unclear_commit_state_does_not_retry_click(self):
        action = self.action()
        context, clicks, _ = self.controller_context()
        boxes = [([100, 858, 180, 250], 0.9)]
        action._hif_bind_hand(boxes)
        action._hif_frame_boxes = lambda *_a: boxes
        action._hif_selected_index = lambda *_a, **_k: 0
        action._hif_has_select = lambda *_a: not clicks
        action._hif_panel_top = lambda *_a: 584
        tick = [0.0]
        def clock():
            tick[0] += 0.25
            return tick[0]
        with patch.object(COMMON.time, "sleep", return_value=None), patch.object(PRODUCE._hif_recovery, "now", clock):
            self.assertFalse(action._play_hif_card(context, boxes[0][0]))
        self.assertEqual(len(clicks), 1)

    def test_hif_run_probes_suggestion_card_before_decision(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        context, _, image = self.controller_context()
        context.get_node_data = lambda name: {"enabled": True} if name == "ProduceHIF__ProduceHIFDebug" else {}
        result = SimpleNamespace(label="suggestions", box=[100, 884, 180, 250], score=0.95)
        neighbor = SimpleNamespace(label="cards", box=[320, 884, 180, 250], score=0.95)
        context.run_recognition = lambda name, *_a, **_k: (
            SimpleNamespace(hit=True, all_results=[result, neighbor]) if name == "ProduceHIF__ProduceRecognitionCards"
            else SimpleNamespace(hit=name == "ProduceHIF__ProduceRecognitionSkipRound"))
        action._wait_until_playable = lambda *_a, **_k: True
        action._load_hif_battle_drink_policy = lambda: None
        action._detect_battle_number = lambda *_a: 1
        action._read_turn_count = lambda *_a: 9
        action._is_battle_end = lambda *_a, **_k: False
        action._handle_move_cards = lambda *_a: False
        action._process_battle_drink_timing = lambda *_a, **_k: False
        identity_reads = []
        def identify(_context, _image, box, label_right=None):
            identity_reads.append((box, label_right))
            key = "存在感+" if box[0] == 320 and len(identity_reads) <= 4 else None
            return key, 0.0
        action._identify_card = identify
        action._hif_log_detection = lambda *_a: None
        action._hif_select_card = lambda *_a: image
        action._hif_has_select = lambda *_a: False
        action._hif_panel_top = lambda *_a: None
        decisions = []
        decide = action._decide
        action._decide = lambda ctx, cards: decisions.append([c["key"] for c in cards]) or decide(ctx, cards)
        def play(*_args):
            context.tasker.stopping = True
            return True
        action._play_a_card = play
        with patch.object(action, "_hif_read_detail", return_value=("落ち着きの基本+", "落ち着きの基本++")) as detail, \
                patch.object(COMMON.time, "sleep", return_value=None):
            self.assertTrue(action.run(context, SimpleNamespace(node_name="ProduceHIF__ProduceHIFCardsFlag")))
        self.assertEqual(detail.call_count, 1)
        self.assertTrue(action._hif_debug_enabled)
        self.assertEqual(len(identity_reads), 4)  # 选中后邻牌漏识别不再引发额外补认。
        self.assertEqual(decisions, [["落ち着きの基本+", "存在感+"]])



class DeleteCardPriorityTest(unittest.TestCase):
    def exercise(self, names, targets, allow_basic=True, reread=None, title_visible=True, confirm_button=True, from_consult=False, slots=None):
        action = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto()
        action.CARD_GRID = [(i, 1) for i in range(len(names))]
        if slots is not None:
            action._selectable_slots = lambda image: slots
        selected, confirmed, cancelled = [], [], []
        def click(x, y):
            selected.append(x)
            return SimpleNamespace(wait=lambda: None)
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(post_click=click)))
        action.wait_for_delete_page = lambda ctx: True
        reads = []
        def read(ctx):
            reads.append(selected[-1])
            name = reread if reread is not None and len(reads) > len(names) else names[selected[-1]]
            return object(), name
        action._wait_stable_card_name = read
        def click_delete(ctx, *args):
            if confirmed and not confirm_button:
                return False
            confirmed.append(names[selected[-1]])
            return True
        action._click_required_ocr = click_delete
        action._wait_for_text = lambda ctx, *args: object() if title_visible else None
        action._wait_for_state = lambda ctx, states: 'consult'
        action._recover_delete = lambda ctx, from_consult: cancelled.append(True) or True
        action._wait_event_closed = lambda ctx: True
        with patch.object(COMMON.time, 'sleep', return_value=None),                 patch.object(COMMON, '_hif_nonbattle_screencap', return_value=object()):
            result = action._delete_matching_card(context, targets, allow_basic, from_consult=from_consult)
        self.selected = selected
        return result, confirmed, cancelled

    def test_missing_confirmation_title_still_clicks_delete_once(self):
        for from_consult in (False, True):
            with self.subTest(from_consult=from_consult):
                result, confirmed, cancelled = self.exercise(
                    ['目标卡'], ['目标卡'], title_visible=False, from_consult=from_consult)
                self.assertTrue(result)
                self.assertEqual(confirmed, ['目标卡'] * 2)
                self.assertFalse(cancelled)

    def test_missing_confirmation_title_and_button_does_not_blind_click(self):
        result, confirmed, cancelled = self.exercise(
            ['目标卡'], ['目标卡'], title_visible=False, confirm_button=False)
        self.assertFalse(result)
        self.assertEqual(confirmed, ['目标卡'])
        self.assertTrue(cancelled)

    def test_list_order_beats_grid_order_and_basic(self):
        result, confirmed, cancelled = self.exercise(['基本卡+', '低优先卡+', '首选卡+'], ['首选卡', '低优先卡'])
        self.assertTrue(result)
        self.assertEqual(confirmed, ['首选卡+', '首选卡+'])
        self.assertFalse(cancelled)

    def test_basic_is_used_only_when_no_list_card_matches(self):
        self.assertEqual(self.exercise(['其他卡', '表現の基本+'], ['不存在卡'])[1], ['表現の基本+'] * 2)
        self.assertEqual(self.exercise(['表現の基本+'], [])[1], ['表現の基本+'] * 2)

    def test_no_match_deletes_first_card(self):
        result, confirmed, cancelled = self.exercise(['其他卡', '另一张卡'], ['不存在卡'])
        self.assertTrue(result)
        self.assertEqual(confirmed, ['其他卡'] * 2)
        self.assertFalse(cancelled)

    def test_unreadable_first_card_cancels_without_confirmation(self):
        result, confirmed, cancelled = self.exercise([''], ['不存在卡'])
        self.assertFalse(result)
        self.assertFalse(confirmed)
        self.assertTrue(cancelled)

    def test_recorded_b_does_not_fall_back_to_basic(self):
        result, confirmed, cancelled = self.exercise(['表現の基本+'], ['记录卡b'], allow_basic=False)
        self.assertFalse(result)
        self.assertFalse(confirmed)
        self.assertTrue(cancelled)

    def test_changed_selection_cancels_without_confirmation(self):
        result, confirmed, cancelled = self.exercise(['基本卡', '名单卡'], ['名单卡'], reread='其他卡')
        self.assertFalse(result)
        self.assertFalse(confirmed)
        self.assertTrue(cancelled)

    def test_event_entry_ignores_consult_switch_and_recorded_b(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto()
        context = object()
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        with patch.object(swap, '_delete_card_enabled', side_effect=AssertionError('event must not read consult switch')), \
                patch.object(swap, '_delete_card_b', '记录卡b'), \
                patch.object(swap, '_delete_card_delete_attempted', True), \
                patch.object(PRODUCE.ProduceHIF__ProduceHIFExchangeAuto, '_replacement_targets', return_value=['名单卡', '基本']) as targets, \
                patch.object(action, '_delete_matching_card', return_value=True) as delete, \
                patch.object(action, 'wait_for_consult', side_effect=AssertionError('event must not wait for shop')):
            self.assertTrue(action.run(context, None))
        targets.assert_called_once_with(context, include_recorded_a=False)
        delete.assert_called_once_with(context, ['名单卡'], allow_basic=True)

    def test_consult_entry_only_uses_recorded_b(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto()
        context = object()
        with patch.object(action, '_delete_matching_card', return_value=True) as delete:
            self.assertTrue(action.delete_remembered_card(context, '记录卡b'))
        delete.assert_called_once_with(context, ['记录卡b'], from_consult=True)

    def test_event_completion_waits_for_page_disappearance(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto()
        context = SimpleNamespace(
            tasker=SimpleNamespace(controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())))),
            run_recognition=lambda *args: SimpleNamespace(hit=False),
        )
        with patch.object(action, '_detect_state', side_effect=['confirm', None, None]), \
                patch.object(action, 'wait_for_consult', side_effect=AssertionError('event must not wait for shop')), \
                patch.object(COMMON.time, 'sleep', return_value=None):
            self.assertTrue(action._wait_event_closed(context))

    def test_event_recovery_cancels_only_confirmation(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto()
        image = object()
        context = SimpleNamespace(tasker=SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: image)))))
        for state, count in [('confirm', 1), ('delete', 0)]:
            with self.subTest(state=state), patch.object(action, '_detect_state', return_value=state), \
                    patch.object(action, '_click_cancel') as cancel, \
                    patch.object(action, '_cancel_to_consult', side_effect=AssertionError('event must not return to shop')):
                self.assertFalse(action._recover_delete(context, False))
                self.assertEqual(cancel.call_count, count)

    def test_wait_for_consult_passes_context(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardDeleteAuto()
        context = object()
        with patch.object(action, '_wait_for_state', return_value='consult') as wait:
            self.assertTrue(action.wait_for_consult(context))
        wait.assert_called_once_with(context, ('consult',))

    def test_disabled_mode_excludes_recorded_a_and_uses_profession_list(self):
        swap = PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto
        config = {'swap_out_priority_profiles': {'集中': ['名单卡+', '次选卡']}}
        with patch.object(swap, '_delete_card_exchange_count', 1), patch.object(swap, '_delete_card_a', '旧记录卡'), \
                patch.object(swap, '_delete_card_swap_active', True), \
                patch.object(swap, '_delete_card_swap_task_id', None), \
                patch.object(swap, '_tracked_swap_enabled', return_value=True), \
                patch.object(PRODUCE.ProduceHIF__ProduceCardsAuto, '_load_hif_profession', return_value='集中'), \
                patch('builtins.open', mock_open(read_data=json.dumps(config))):
            targets = PRODUCE.ProduceHIF__ProduceHIFExchangeAuto()._replacement_targets(object(), include_recorded_a=False)
        self.assertEqual(targets, ['名单卡+', '次选卡', '基本'])


class CopyCardEventTest(unittest.TestCase):
    def exercise(self, names, targets, slots=None):
        with patch.object(PRODUCE, 'ProduceHIF__ProduceHIFCardDeleteAuto', PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto):
            return DeleteCardPriorityTest.exercise(self, names, targets, slots=slots)

    def test_dimmed_cards_are_not_opened_or_copied(self):
        result, confirmed, _ = self.exercise(['首选卡+', '其他卡', '另一张卡'], ['首选卡'], slots=[1, 2])
        self.assertTrue(result)
        self.assertNotIn(0, self.selected)
        self.assertEqual(confirmed, ['其他卡'] * 2)

    def test_no_copyable_card_cancels_without_clicking(self):
        result, confirmed, cancelled = self.exercise(['首选卡+'], ['首选卡'], slots=[])
        self.assertFalse(result)
        self.assertEqual(self.selected, [])
        self.assertFalse(confirmed)
        self.assertTrue(cancelled)

    def test_selectable_slots_skip_dimmed_and_empty_cells(self):
        import cv2 as real_cv2
        import numpy as real_np

        action = PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto()
        bright = {action.CARD_GRID[index] for index in (0, 2, 5)}
        dimmed = {action.CARD_GRID[index] for index in (1, 3)}
        image = real_np.full((1280, 720, 3), 25, dtype=real_np.uint8)
        for cx, cy in bright:
            image[cy - 50:cy + 50, cx - 50:cx + 50] = (240, 220, 200)
            image[cy - 50:cy + 50:2, cx - 50:cx + 50:2] = (80, 120, 230)
        for cx, cy in dimmed:
            image[cy - 50:cy + 50, cx - 50:cx + 50] = (75, 78, 82)
            image[cy - 36:cy + 36, cx - 36:cx + 36] = (128, 130, 132)
        with hif_patch("cv2", real_cv2), hif_patch("np", real_np):
            self.assertEqual(action._selectable_slots(image), [0, 2, 5])
            self.assertEqual(action._selectable_slots(object()), list(range(len(action.CARD_GRID))))

    def test_wanted_list_order_beats_grid_order(self):
        self.assertEqual(self.exercise(['基本卡+', '低优先卡+', '首选卡+'], ['首选卡', '低优先卡'])[1], ['首选卡+'] * 2)

    def test_unmatched_list_copies_first_non_basic_card(self):
        self.assertEqual(self.exercise(['表現の基本+', '其他卡', '另一张卡'], ['不存在卡'])[1], ['其他卡'] * 2)

    def test_only_basic_cards_copies_first_card(self):
        self.assertEqual(self.exercise(['表現の基本+', '基本卡'], [])[1], ['表現の基本+'] * 2)

    def test_unreadable_first_card_cancels_without_confirmation(self):
        result, confirmed, cancelled = self.exercise([''], ['不存在卡'])
        self.assertFalse(result)
        self.assertFalse(confirmed)
        self.assertTrue(cancelled)

    def test_missing_confirmation_title_finishes_only_when_copy_page_closed(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto()
        context = SimpleNamespace(run_recognition=lambda *args: SimpleNamespace(hit=False))
        with patch.object(COMMON, '_hif_nonbattle_screencap', return_value=object()),                 patch.object(action, '_wait_event_closed', return_value=True) as closed:
            self.assertTrue(action._confirm_title_missing(context))
            closed.assert_called_once_with(context)
            context.run_recognition = lambda *args: SimpleNamespace(hit=True)
            self.assertIsNone(action._confirm_title_missing(context))

    def test_event_entry_uses_wanted_list(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto()
        context = object()
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFCardSwapAuto, '_load_swap_want',
                          return_value=[{'name': '获取卡'}, {'name': None}]),                 patch.object(action, '_delete_matching_card', return_value=True) as copy:
            self.assertTrue(action.run(context, None))
        copy.assert_called_once_with(context, ['获取卡'], allow_basic=True)

    def test_event_completion_uses_copy_flag(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCopyAuto()
        nodes = []
        context = SimpleNamespace(run_recognition=lambda node, image: nodes.append(node) or SimpleNamespace(hit=False))
        with patch.object(COMMON, '_hif_nonbattle_screencap', return_value=object()),                 patch.object(action, '_detect_state', return_value=None),                 patch.object(COMMON.time, 'sleep', return_value=None):
            self.assertTrue(action._wait_event_closed(context))
        self.assertEqual(set(nodes), {'ProduceHIF__ProduceHIFCardCopyFlag'})


class CustomSelectionStabilityTest(unittest.TestCase):
    def test_grid_centers_and_visible_slot_numbers_match(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        self.assertEqual(action.CARD_GRID, action.SELECT_CELL_CENTERS)
        self.assertEqual(action.CARD_GRID[8:], [(140, 917), (286, 917), (433, 917), (580, 917)])
        self.assertEqual(action._slot_label(6), "第7格（第2行第3列）")
        self.assertEqual(action._slot_label(11), "第12格（第3行第4列）")

    def test_selected_complete_name_does_not_require_card_art(self):
        frame = {"slot": 1, "fresh": False, "name": "気まぐれハート+"}
        action, context, clock, clicks, reads = self.fixture(frame)
        action._selected_detail_matches = lambda *_args: self.fail("Card art must not be compared")
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._wait_selected_card(context, frame), ("ready", "気まぐれハート+"))
        self.assertEqual(reads, ["気まぐれハート+", "気まぐれハート+"])
        self.assertEqual(clicks, [])

    def fixture(self, first, following=()):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._queue = ["新卡+"]
        action._cur_card = "新卡+"
        action._card_selected = True
        action._try_idx = 1
        clock = [0.0]
        frames = iter(following)
        last = [first]
        clicks, reads = [], []
        def screenshot():
            last[0] = next(frames, last[0])
            return SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: last[0]))
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(post_screencap=screenshot)))
        action._selected_card_slot = lambda image, index: image["slot"] == index
        def read(_context, image):
            reads.append(image["name"])
            return image["name"]
        action._match_card_name = read
        action._save_unconfirmed_slot = lambda *_args: None
        action._click = lambda _context, pos, **_kwargs: clicks.append(pos)
        return action, context, clock, clicks, reads

    def advance(self, clock, seconds):
        clock[0] += seconds

    def test_other_slot_highlight_and_unstable_names_cannot_customize(self):
        old = {"slot": 0, "fresh": True, "name": "旧卡+"}
        stale = {"slot": 1, "fresh": False, "name": "旧卡+"}
        new = {"slot": 1, "fresh": True, "name": "新卡+"}
        action, context, clock, clicks, reads = self.fixture(old, [old, stale, new, new])
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._handle_select(context, old), "detail")
        self.assertEqual(reads, ["旧卡+", "新卡+", "新卡+"])
        self.assertEqual(clicks, [action.DO_CUSTOMIZE_POS])

    def test_selected_slot_waits_for_complete_name_without_reclicking(self):
        stale = {"slot": 1, "fresh": False, "name": None}
        new = {"slot": 1, "fresh": True, "name": "新卡+"}
        action, context, clock, clicks, reads = self.fixture(stale)
        context.tasker.controller.post_screencap = lambda: SimpleNamespace(wait=lambda: SimpleNamespace(
            get=lambda: new if clock[0] >= 5.5 else stale))
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._handle_select(context, stale), "detail")
        self.assertEqual(clicks, [action.DO_CUSTOMIZE_POS])
        self.assertEqual(reads[-2:], ["新卡+", "新卡+"])
        self.assertTrue(all(name is None for name in reads[:-2]))

    def test_confirmed_unselected_slot_receives_only_one_retry(self):
        old = {"slot": 0, "fresh": True, "name": "旧卡+"}
        new = {"slot": 1, "fresh": True, "name": "新卡+"}
        action, context, clock, clicks, reads = self.fixture(old)
        context.tasker.controller.post_screencap = lambda: SimpleNamespace(wait=lambda: SimpleNamespace(
            get=lambda: new if clicks else old))
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._handle_select(context, old), "detail")
        self.assertEqual(clicks, [action.CARD_GRID[1], action.DO_CUSTOMIZE_POS])
        self.assertEqual(reads, ["新卡+", "新卡+"])

    def test_unknown_selection_never_receives_retry_click(self):
        frame = {"slot": None, "fresh": False, "name": None}
        action, context, clock, clicks, reads = self.fixture(frame)
        context.run_recognition = lambda *_a, **_kw: SimpleNamespace(hit=False)
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._wait_selected_card(context, frame), ("failed", None))
        self.assertEqual(clicks, [])
        self.assertEqual(reads, [])

    def test_target_becomes_selected_during_retry_check_is_not_clicked_again(self):
        old = {"slot": 0, "fresh": True, "name": "旧卡+"}
        new = {"slot": 1, "fresh": True, "name": "新卡+"}
        action, context, clock, clicks, reads = self.fixture(old)
        context.tasker.controller.post_screencap = lambda: SimpleNamespace(wait=lambda: SimpleNamespace(
            get=lambda: new if clock[0] > 5 else old))
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._wait_selected_card(context, old), ("ready", "新卡+"))
        self.assertEqual(clicks, [])

    def test_two_timeouts_skip_only_current_slot_and_preserve_pending_targets(self):
        stale = {"slot": 1, "fresh": False, "name": None}
        action, context, clock, clicks, reads = self.fixture(stale)
        action._queue.append("另一个目标+")
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._handle_select(context, stale), "pick")
        self.assertEqual(clicks, [action.CARD_GRID[2]])
        self.assertTrue(reads)
        self.assertTrue(all(name is None for name in reads))
        self.assertEqual(action._unconfirmed_slots, [1])
        self.assertEqual(action.skipped_cards, {})
        self.assertEqual(action._queue, ["新卡+", "另一个目标+"])
        self.assertEqual(action.done_cards, set())

    def test_name_must_be_identical_in_two_consecutive_confirmed_frames(self):
        def frame(name): return {"slot": 1, "fresh": True, "name": name}
        action, context, clock, _clicks, reads = self.fixture(frame("新卡+"), [frame("旧卡+"), frame("新卡+"), frame("新卡+")])
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._wait_selected_card(context, frame("新卡+")), ("ready", "新卡+"))
        self.assertEqual(reads, ["新卡+", "旧卡+", "新卡+", "新卡+"])

    def test_stop_during_wait_or_after_retry_prevents_further_clicks(self):
        stale = {"slot": 0, "fresh": False, "name": "旧卡+"}
        action, context, clock, clicks, _reads = self.fixture(stale)
        with patch.object(COMMON.time, "sleep", side_effect=lambda _seconds: setattr(context.tasker, "stopping", True)):
            self.assertEqual(action._handle_select(context, stale), "stopped")
        self.assertEqual(clicks, [])
        self.assertEqual(action.skipped_cards, {})
        action, context, clock, clicks, _reads = self.fixture(stale)
        def stop_on_retry(_context, pos, **_kwargs):
            clicks.append(pos)
            context.tasker.stopping = True
        action._click = stop_on_retry
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._handle_select(context, stale), "stopped")
        self.assertEqual(clicks, [action.CARD_GRID[1]])

    def test_unreadable_name_skips_slot_after_retry_without_customizing(self):
        unreadable = {"slot": 1, "fresh": True, "name": None}
        action, context, clock, clicks, reads = self.fixture(unreadable)
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._handle_select(context, unreadable), "pick")
        self.assertEqual(clicks, [action.CARD_GRID[2]])
        self.assertTrue(reads)
        self.assertTrue(all(name is None for name in reads))

    def test_last_unconfirmed_slot_returns_normally_with_incomplete_reason(self):
        stale = {"slot": 10, "fresh": False, "name": "旧卡+"}
        action, context, clock, clicks, _reads = self.fixture(stale)
        action._try_idx = 11
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(COMMON.time, "sleep", side_effect=lambda seconds: self.advance(clock, seconds)):
            self.assertEqual(action._handle_select(context, stale), "back")
        self.assertEqual(clicks, [action.CARD_GRID[11], action.BACK_POS])
        self.assertEqual(action._unconfirmed_slots, [11])
        self.assertIn("有界复核后仍未确认", action.skipped_cards["新卡+"])
        self.assertTrue(action._done_all)
        self.assertEqual(action.done_cards, set())


class CustomCardNameMatchTest(unittest.TestCase):
    def action(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action.custom_cards = {"スポットライト+": {}}
        action._catalog_card_names = {}
        action._match_card_face = lambda *_args: None
        return action

    def context(self, action, text):
        def recognize(node, _image, pipeline_override):
            self.assertEqual(pipeline_override[node]["roi"], action.NAME_ROI)
            self.assertEqual(pipeline_override[node]["expected"], action.OCR_ALL)
            return SimpleNamespace(hit=bool(text), filtered_results=[SimpleNamespace(text=text)])
        return SimpleNamespace(run_recognition=recognize)

    def test_complete_name_normalizes_spaces_width_and_preserves_upgrade_suffix(self):
        for text in ("スポットライト+", " ス ポ ッ ト ラ イ ト ＋ ", "ｽﾎﾟｯﾄﾗｲﾄ+"):
            action = self.action()
            action._match_card_face = lambda *_args: self.fail("Exact OCR must not need card art")
            logs = []
            with self.subTest(text=text), patch.object(COMMON.logger, "debug", side_effect=logs.append):
                self.assertEqual(action._match_card_name(self.context(action, text), object()), "スポットライト+")
                self.assertEqual(logs, [f"HIF技能卡定制: 卡名区域OCR读出=[{text}]"])
                self.assertFalse(any("子串命中" in line for line in logs))

    def test_substrings_extra_text_similar_names_and_effect_markers_are_not_names(self):
        for text in ("新スポットライト+", "スポットライト+追加", "カード名スポットライト+",
                     "スポットライト+集中+2", "スポットライ", "スポットライフ+", "スポットライト++",
                     "メンタルスキルカード+6+1", "スポットライト", ""):
            action = self.action()
            with self.subTest(text=text):
                self.assertIsNone(action._match_card_name(self.context(action, text), object()))

    def test_short_name_cannot_steal_long_name_or_known_non_target(self):
        action = self.action()
        action.custom_cards = {"カード+": {}, "新カード+": {}}
        self.assertEqual(action._match_card_name(self.context(action, "新カード+"), object()), "新カード+")
        action.custom_cards = {"カード+": {}}
        self.assertIsNone(action._match_card_name(self.context(action, "新カード+"), object()))
        action._catalog_card_names = {"新カード+": "新カード+"}
        action._match_card_face = lambda *_args: self.fail("Known non-target must not match a selected card's art")
        self.assertEqual(action._match_card_name(self.context(action, "新カード+"), object()), "新カード+")

    def test_partial_name_never_falls_back_to_card_art(self):
        action = self.action()
        images = []
        action._match_card_face = lambda _context, image: images.append(image) or "スポットライト+"
        image = object()
        self.assertIsNone(action._match_card_name(self.context(action, "スポットライ"), image))
        self.assertEqual(images, [])


class CustomTargetCountsTest(unittest.TestCase):
    def make_action(self, targets=(2, 1), existing=(1, 0), total=3):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._cur_card = "目标卡+"
        action._queue = [action._cur_card]
        action.custom_cards = {action._cur_card: {"menu": [
            {"id": index + 1, "name": f"项目{index + 1}", "index": index,
             "pos": action.MENU_ITEMS[index], "max": 3, "target": target}
            for index, target in enumerate(targets)
        ]}}
        action._option_counts = {index + 1: count for index, count in enumerate(existing)}
        action._read_custom_counts = lambda *_args: dict(action._option_counts)
        action._read_total = lambda *_args: total
        action._confirm_completed = lambda *_args: False
        clicks = []
        action._click = lambda _context, pos, **_kwargs: clicks.append(pos)
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object()))
        )))
        return action, context, clicks

    def test_targets_ignore_legacy_arrays_and_reject_invalid_values(self):
        normalize = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto._custom_targets
        options = [{"id": 73, "max": 3}, {"id": 43, "max": 1}]
        self.assertEqual(normalize([73, 43], options), {})
        self.assertEqual(normalize({"73": 2, "43": 0}, options), {73: 2, 43: 0})
        self.assertEqual(normalize({}, options), {})
        for invalid in ({"73": -1}, {"73": 4}, {"73": 1.5}, {"73": True}, {"999": 1}, None):
            with self.subTest(invalid=invalid), self.assertRaises((ValueError, TypeError)):
                normalize(invalid, options)

    def test_targets_map_v261015_temporary_option_ids(self):
        # 天使の微笑み+（902）旧目录项目 -9021/-9022/-9023 依次为官方 22/55/7。
        normalize = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto._custom_targets
        options = [{"id": 22, "max": 1}, {"id": 55, "max": 2}, {"id": 7, "max": 1}]
        self.assertEqual(normalize({"-9022": 2, "-9023": 1}, options, 902), {55: 2, 7: 1})
        for invalid in ({"-9024": 1}, {"-9042": 1}, {"-9022": 3}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize(invalid, options, 902)

    def test_version_two_loader_is_profession_scoped(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "temp") as directory:
            config = pathlib.Path(directory) / "config/hif"
            catalog = pathlib.Path(directory) / "catalog"
            config.mkdir(parents=True)
            catalog.mkdir()
            (catalog / "hif_customization_catalog.json").write_text(
                (ROOT / "extensions/hif/catalog/hif_customization_catalog.json").read_text(encoding="utf-8"),
                encoding="utf-8")
            saved = {"version": 2, "cards": {"547": [73]}, "profiles": {
                "全力": {"547": {"73": 2, "43": 0}, "906": {"57": 2, "45": 1, "43": 0}},
                "集中": {"547": {}}}}
            path = config / "hif_custom_card_selection.json"
            path.write_text(json.dumps(saved), encoding="utf-8")
            with hif_patch("BASE_DIR", directory), hif_patch("EXT_DIR", directory):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                self.assertEqual(action.custom_cards, {})
                action._load_custom_cards("全力")
                menu = action.custom_cards["セッティング+"]["menu"]
                self.assertEqual([(item["id"], item["index"], item["max"], item["target"]) for item in menu],
                                 [(73, 0, 3, 2)])
                official_menu = action.custom_cards["ラッシュ+"]["menu"]
                self.assertEqual([(item["id"], item["index"], item["max"], item["target"]) for item in official_menu],
                                 [(57, 0, 2, 2), (45, 1, 1, 1)])
                action._load_custom_cards("元気")
                self.assertEqual(action.custom_cards, {})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), saved)

    def test_existing_one_only_adds_one_to_target_two(self):
        action, context, clicks = self.make_action(targets=(2,), existing=(1,))
        self.assertEqual(action._handle_detail_execute(context, object()), "confirm")
        self.assertEqual(action._option_counts, {1: 1})  # 点击不是成功。
        action._read_total = lambda *_args: 2
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(action._handle_execution_confirmation(context, object()), "execute")
        self.assertEqual(action._option_counts, {1: 2})
        action._confirm_pending_option()  # 重复确认不得再计数。
        self.assertEqual(action._option_counts, {1: 2})
        self.assertEqual(action._handle_detail_execute(context, object()), "list")
        self.assertEqual(clicks, [action.MENU_ITEMS[0], action.EXEC_POS, action.BACK_TO_LIST_POS])
        self.assertEqual(action.done_cards, {"目标卡+"})

    def test_satisfied_option_is_skipped_and_total_exhaustion_reports_shortfall(self):
        action, context, clicks = self.make_action(targets=(2, 2), existing=(2, 0), total=1)
        self.assertEqual(action._handle_detail_execute(context, object()), "confirm")
        self.assertEqual(clicks[:2], [action.MENU_ITEMS[1], action.EXEC_POS])
        action._read_total = lambda *_args: 0
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(action._handle_execution_confirmation(context, object()), "list")
        self.assertEqual(action.done_cards, set())
        self.assertIn("项目2=1/2", action.skipped_cards["目标卡+"])

    def test_already_satisfied_never_submits_even_with_total_remaining(self):
        action, context, clicks = self.make_action(existing=(2, 1))
        self.assertEqual(action._handle_detail_execute(context, object()), "list")
        self.assertEqual(clicks, [action.BACK_TO_LIST_POS])
        self.assertEqual(action.done_cards, {"目标卡+"})

    def test_unknown_counts_skip_without_submission_and_stop_does_not_cleanup(self):
        action, context, clicks = self.make_action()
        action._read_custom_counts = lambda *_args: None
        self.assertEqual(action._handle_detail_execute(context, object()), "list")
        self.assertEqual(clicks, [action.BACK_TO_LIST_POS])
        self.assertIsNone(action._pending_option)
        self.assertIn("未确认", action.skipped_cards["目标卡+"])
        action, context, clicks = self.make_action()
        context.tasker.stopping = True
        self.assertEqual(action._handle_detail_execute(context, object()), "stopped")
        self.assertEqual(clicks, [])
        self.assertEqual(action._option_counts, {1: 1, 2: 0})

    def test_per_option_ocr_distinguishes_unknown_limit_and_remaining(self):
        action, _context, _clicks = self.make_action()
        for text, expected in (("", None), ("カスタマイズ上限", 0), ("あと ２ 回", 2), ("あと0回", 0)):
            context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(
                hit=bool(text), filtered_results=[SimpleNamespace(text=text)]))
            with self.subTest(text=text):
                self.assertEqual(action._menu_available(context, object(), 0), expected)

    def test_counts_require_stability_and_do_not_regress_after_confirmed_success(self):
        action, context, _clicks = self.make_action(targets=(2,), existing=(2,))
        del action._read_custom_counts
        frames = iter([None, 2, 2])
        reads = []
        def remaining(*_args):
            value = next(frames)
            reads.append(value)
            return value
        action._menu_available = remaining
        with patch.object(COMMON.time, "sleep", return_value=None):
            self.assertEqual(action._read_custom_counts(context, object()), {1: 2})
        self.assertEqual(reads, [None, 2, 2])
        action._menu_available = lambda *_args: None
        with patch.object(COMMON.time, "monotonic", side_effect=[0, 6]):
            self.assertIsNone(action._read_custom_counts(context, object()))

    def test_menu_ocr_covers_real_mumu_badges_in_all_three_columns(self):
        # Native OCR boxes from the user's 2026-10-11 screenshots, including 成長痛+.
        boxes = [(98, 875, 83, 24), (316, 875, 83, 22), (536, 875, 82, 24)]
        action, _context, _clicks = self.make_action()
        for index, (bx, by, bw, bh) in enumerate(boxes):
            def recognize(node, _image, pipeline_override):
                x, y, width, height = pipeline_override[node]["roi"]
                covered = x <= bx and y <= by and x + width >= bx + bw and y + height >= by + bh
                return SimpleNamespace(hit=covered, filtered_results=[SimpleNamespace(text="あと1回")] if covered else [])
            with self.subTest(column=index):
                self.assertEqual(action._menu_available(SimpleNamespace(run_recognition=recognize), object(), index), 1)

    def test_menu_limit_reads_below_button_and_does_not_turn_missing_ocr_into_zero(self):
        action, _context, _clicks = self.make_action()
        rois = []
        def recognize(node, _image, pipeline_override):
            roi = pipeline_override[node]["roi"]
            rois.append(roi)
            x, y, width, height = roi
            # Explicit limit label on the third button in MuMu-20261011-043800-928.png.
            covered = x <= 490 and y <= 985 and x + width >= 665 and y + height >= 1008
            return SimpleNamespace(hit=covered, filtered_results=[SimpleNamespace(text="カスタマイズ上限")] if covered else [])
        self.assertEqual(action._menu_available(SimpleNamespace(run_recognition=recognize), object(), 2), 0)
        self.assertEqual(len(rois), 2)
        context = SimpleNamespace(run_recognition=lambda *_args, **_kwargs: SimpleNamespace(hit=False, filtered_results=[]))
        self.assertIsNone(action._menu_available(context, object(), 2))

    def test_failed_submission_and_stop_do_not_advance_counts(self):
        action, context, _clicks = self.make_action(targets=(2,), existing=(1,))
        action._handle_detail_execute(context, object())
        clock = [0.0]
        with patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(COMMON.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)):
            self.assertEqual(action._handle_execution_confirmation(context, object()), "failed")
        self.assertEqual(action.done_cards, set())
        self.assertIsNotNone(action._pending_option)
        action, context, _clicks = self.make_action(targets=(2,), existing=(1,))
        action._handle_detail_execute(context, object())
        context.tasker.stopping = True
        self.assertEqual(action._handle_execution_confirmation(context, object()), "stopped")
        self.assertEqual(action._option_counts, {1: 1})


class CustomReturnPageTest(unittest.TestCase):
    def test_return_waits_for_list_controls_including_selected_card_details(self):
        for target, frames, expected in (
            ("select", ["popup", "execute", "select", "select", "select"], True),
            ("select", ["popup"], False),
            ("select", ["selected_detail"], True),
            ("select", ["execute"], False),
            ("main", ["select", "shop", "shop", "shop"], True),
            ("main", ["select"], False),
            ("main", ["heal"], False),
        ):
            with self.subTest(target=target, frames=frames):
                action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
                action._heal_dialog_visible = lambda _c, frame: frame == "heal"
                action._read_left = lambda _c, frame, _roi: 0 if frame in ("select", "selected_detail", "popup", "execute") else None
                action._read_total = lambda *_a: self.fail("选卡页枚数可能落入合計 ROI，不能用它排除列表")
                context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
                def recognize(name, frame, **_kw):
                    return SimpleNamespace(hit=(frame in ("shop", "heal") if name.endswith("CardCustomFlag")
                                                else frame in ("select", "selected_detail")))
                context.run_recognition = recognize
                clock, remaining = [0.0], iter(frames)
                with hif_patch("_hif_nonbattle_screencap", side_effect=lambda _c: next(remaining, frames[-1])), \
                        patch.object(COMMON.time, "monotonic", side_effect=lambda: clock[0]), \
                        patch.object(COMMON.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                        hif_patch("_hif_failure", return_value=False) as failure:
                    self.assertEqual(action._wait_custom_page(context, target), expected)
                failure.assert_not_called()  # 只观察；未确认时由调用方走超时宽限
                self.assertLessEqual(clock[0], 10)

    def test_unconfirmed_return_does_not_enter_next_stage(self):
        for returning, submitted in (("main", False), ("select", False), ("select", True)):
            action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
            action.custom_cards = {"届いて！+": {"menu": []}}
            action._load_custom_cards = lambda *_a: None
            action._heal_before_customization = lambda *_a: True
            action._customization_enabled = lambda *_a: True
            context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
            with hif_patch("_hif_nonbattle_screencap", return_value=object()), \
                    patch.object(action, "_handle_main", return_value="enter") as main, \
                    patch.object(action, "_handle_select", return_value="back" if returning == "main" else "detail") as select, \
                    patch.object(action, "_handle_detail_execute", return_value="confirm" if submitted else "list") as execute, \
                    patch.object(action, "_handle_execution_confirmation", return_value="list") as confirm, \
                    patch.object(action, "_wait_custom_page", return_value=False) as verify, \
                    hif_patch("_hif_timeout", return_value=False) as timeout:
                self.assertFalse(action._run_inner(context, None))
            verify.assert_called_once_with(context, returning)
            timeout.assert_called_once()
            self.assertEqual(main.call_count, 1)
            self.assertEqual(select.call_count, 1)
            self.assertEqual(execute.call_count, int(returning == "select"))
            self.assertEqual(confirm.call_count, int(submitted))

    def test_stop_during_return_wait_has_no_cleanup_click(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        def stop(_context, _predicate):
            context.tasker.stopping = True
            return False
        with hif_patch("_hif_observe_result", side_effect=stop), \
                hif_patch("_hif_failure") as failure, \
                patch.object(action, "_click") as click:
            self.assertFalse(action._wait_custom_page(context, "select"))
        failure.assert_not_called()
        click.assert_not_called()

    def test_done_queue_cannot_purchase_or_exit_outside_shop(self):
        action = PRODUCE.ProduceHIF__ProduceHIFCardCustomAuto()
        action._done_all = True
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=False),
                                  run_recognition=lambda *_a: SimpleNamespace(hit=False))
        with patch.object(PRODUCE.ProduceHIF__ProduceHIFConsultAuto, "buy_custom_end_drinks") as buy, \
                patch.object(action, "_click") as click:
            self.assertEqual(action._handle_main(context, object()), "unknown")
        buy.assert_not_called()
        click.assert_not_called()


class HifWaveCBattleRegressionTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(hif_patch("STRATEGY_V2_CONFIG_PATH", str(_ABSENT_V2_PATH)))
        PRODUCE._hif_recovery.reset(None)

    @staticmethod
    def _draw_title_frame(boxes_patterns, *, bg: int = 235, fg: int = 30):
        import numpy as real_np
        from extensions.hif import battle_vision as bv

        frame = real_np.full((1280, 720, 3), 120, dtype=real_np.uint8)
        for box, pattern in boxes_patterns:
            roi = bv.title_strip_roi(box)
            x, y, w, h = roi
            frame[y:y + h, x:x + w] = bg
            ix, iy, iw, ih = bv.title_inner_roi(roi)
            if pattern == "alpha":
                for col in range(0, iw, 8):
                    frame[iy + 2:iy + ih - 2, ix + col:ix + min(col + 3, iw)] = fg
            elif pattern == "beta":
                for row in range(0, ih, 4):
                    frame[iy + row:iy + min(row + 2, ih), ix + 4:ix + iw - 4] = fg
            else:
                for col in range(0, iw, 6):
                    frame[iy + 3:iy + ih - 3, ix + col:ix + min(col + 2, iw)] = fg
        return frame

    def test_wait_until_playable_never_clicks_produce_button_and_requires_two_battle_end_frames(self):
        # P0-1：结果页首帧严禁抢点 ProduceHIF__ProduceButton，必须连稳 2 帧 _is_battle_end 才退出。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action.TIME_OUT = 10.0
        frames = ["end1", "gap", "end2", "end3"]
        idx = {"n": -1}
        clicks, tasks, end_rois = [], [], []

        def screencap():
            idx["n"] += 1
            return frames[min(idx["n"], len(frames) - 1)]

        def reco(node, img, pipeline_override=None):
            if node == "ProduceHIF__ProduceRecognitionBattleEnd":
                if pipeline_override and node in pipeline_override:
                    end_rois.append(list(pipeline_override[node]["roi"]))
                return SimpleNamespace(hit=str(img).startswith("end"), best_result=None)
            return SimpleNamespace(hit=False, best_result=None)

        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=screencap)),
                post_click=lambda x, y: clicks.append((x, y)) or SimpleNamespace(wait=lambda: None),
            )),
            run_recognition=reco,
            run_task=tasks.append,
        )
        with patch.object(COMMON.time, "sleep"), hif_patch("_hif_retry_network", return_value=False):
            self.assertFalse(action._wait_until_playable(ctx, confirmation_count=3))
        self.assertEqual(idx["n"], 3)
        self.assertEqual(tasks, [])
        self.assertEqual(clicks, [])
        self.assertTrue(end_rois and all(roi == [180, 1030, 400, 180] for roi in end_rois))

    def test_play_hif_card_three_tier_arbitration_deselect_duplicate_and_draw_replace(self):
        # P0-8：skip.hit==True 且手牌/标题不变判误取消选中返 False；[A,A] 打一留一与抽牌换槽返 True。
        from extensions.hif.followups import Followups

        box0 = [100, 884, 180, 250]
        box1 = [320, 884, 180, 250]
        frame_a = self._draw_title_frame([(box0, "alpha")])
        frame_b = self._draw_title_frame([(box0, "beta")])

        # 1) 误取消选中：skip.hit 恒 True、几何与标题均不变 → 返 False，不增计数也不推进 combo。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        clicks = []
        ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_click=lambda x, y: clicks.append((x, y)) or SimpleNamespace(wait=lambda: None, job_id=1, succeeded=True),
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame_a)),
            )),
            run_recognition=lambda name, *_a, **_k: SimpleNamespace(hit=name == "ProduceHIF__ProduceRecognitionSkipRound"),
        )
        action._hif_bind_hand([(box0, 0.95)])
        action._hif_frame_boxes = lambda *_a: [(box0, 0.95)]
        action._hif_selected_index = lambda *_a, **_k: 0
        action._hif_has_select = lambda *_a: not clicks
        action._hif_panel_top = lambda *_a: 584 if not clicks else None
        action._followups = Followups({"国民的アイドル+": {
            "targets": ["脚光+"], "wait_turns": 2, "wait_after_success": False, "target_policy": "normal",
        }})
        with patch.object(COMMON.time, "sleep"):
            self.assertFalse(action._play_a_card(ctx, box0))
        self.assertEqual(len(clicks), 1)
        self.assertIsNone(action._hif_selection_index)
        self.assertEqual(action._battle_confirmed_plays, 0)
        self.assertEqual(sum(action._card_played_counts.values()), 0)
        self.assertIsNone(action._followups.active)

        # 主循环联调：_play_hif_card 误取消选中返 False 时，不增 _card_played_counts 也不推进 _followups。
        loop_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        loop_clicks, loop_plays = [], []
        loop_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_click=lambda x, y: loop_clicks.append((x, y)) or SimpleNamespace(wait=lambda: None, job_id=1, succeeded=True),
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame_a)),
            )),
            run_recognition=lambda name, *_a, **_k: (
                SimpleNamespace(hit=True, all_results=[SimpleNamespace(label="cards", box=box0, score=0.95)])
                if name == "ProduceHIF__ProduceRecognitionCards"
                else SimpleNamespace(hit=name == "ProduceHIF__ProduceRecognitionSkipRound")
            ),
            get_node_data=lambda _name: None,
        )
        loop_action._load_config = lambda *_a: None
        loop_action._load_hif_battle_drink_policy = lambda: None
        loop_action._load_hif_sequences = lambda: None
        loop_action._wait_until_playable = lambda *_a, **_k: True
        loop_action._load_hif_battle_skip = lambda *_a: False
        loop_action._is_battle_end = lambda *_a, **_k: False
        loop_action._handle_move_cards = lambda *_a, **_k: False
        loop_action._is_drink_detail_open = lambda *_a, **_k: False
        loop_action._read_turn_count = lambda *_a: 5
        loop_action._process_battle_drink_timing = lambda *_a, **_k: False
        loop_action._identify_card_cached = lambda *_a: ("国民的アイドル+", 0.0)
        loop_action._hif_selected_index = lambda *_a, **_k: 0 if not loop_clicks else -1
        loop_action._hif_has_select = lambda *_a: not loop_clicks
        loop_action._hif_panel_top = lambda *_a: 584 if not loop_clicks else None
        loop_action._decide = lambda *_a: {"type": "play", "box": box0, "key": "国民的アイドル+", "followup_role": "start"}
        loop_followups = Followups({"国民的アイドル+": {
            "targets": ["脚光+"], "wait_turns": 2, "wait_after_success": False, "target_policy": "normal",
        }})

        def fake_loop_detect(*_a, **_k):
            loop_action._last_turn_count = 5
            loop_action._followups = loop_followups
            return 1

        loop_action._detect_battle_number = fake_loop_detect
        orig_play_card = loop_action._play_a_card

        def tracked_play(c, b):
            res = orig_play_card(c, b)
            loop_plays.append(res)
            loop_ctx.tasker.stopping = True
            return res

        loop_action._play_a_card = tracked_play
        with patch.object(COMMON, "_hif_nonbattle_screencap", lambda _c, **_k: frame_a), \
                patch.object(COMMON, "get_task_battle_session", return_value=None), \
                patch.object(COMMON.time, "sleep"):
            loop_action._run_battle(loop_ctx, SimpleNamespace(node_name="ProduceHIF__ProduceCardsAuto"))
        self.assertEqual(loop_plays, [False])
        self.assertEqual(loop_action._battle_confirmed_plays, 0)
        self.assertEqual(dict(loop_action._card_played_counts), {})
        self.assertIsNone(loop_followups.active)

        # 2) [A, A] 双同名卡打一留一：几何变化（2张→1张），即使 skip.hit 恒 True 仍通过级 1 返 True。
        frame_aa = self._draw_title_frame([(box0, "alpha"), (box1, "alpha")])
        action_dup = PRODUCE.ProduceHIF__ProduceCardsAuto()
        dup_clicks = []
        dup_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_click=lambda x, y: dup_clicks.append((x, y)) or SimpleNamespace(wait=lambda: None, job_id=1, succeeded=True),
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame_aa)),
            )),
            run_recognition=lambda name, *_a, **_k: SimpleNamespace(hit=name == "ProduceHIF__ProduceRecognitionSkipRound"),
        )
        action_dup._hif_bind_hand([(box0, 0.95), (box1, 0.95)])
        action_dup._hif_frame_boxes = lambda *_a: [(box0, 0.95), (box1, 0.95)] if not dup_clicks else [(box1, 0.95)]
        action_dup._hif_selected_index = lambda *_a, **_k: 0
        action_dup._hif_has_select = lambda *_a: not dup_clicks
        action_dup._hif_panel_top = lambda *_a: 584 if not dup_clicks else None
        action_dup._wait_until_playable = lambda *_a, **_k: True
        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action_dup._play_a_card(dup_ctx, box0))
        self.assertEqual(action_dup._battle_confirmed_plays, 1)

        # 3) 抽牌换入同槽位：几何不变且 skip.hit 恒 True，标题字形变化（alpha→beta）触发级 2 返 True。
        action_swap = PRODUCE.ProduceHIF__ProduceCardsAuto()
        swap_clicks = []
        swap_ctx = SimpleNamespace(
            tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(
                post_click=lambda x, y: swap_clicks.append((x, y)) or SimpleNamespace(wait=lambda: None, job_id=1, succeeded=True),
                post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame_a if not swap_clicks else frame_b)),
            )),
            run_recognition=lambda name, *_a, **_k: SimpleNamespace(hit=name == "ProduceHIF__ProduceRecognitionSkipRound"),
        )
        action_swap._hif_bind_hand([(box0, 0.95)])
        action_swap._hif_frame_boxes = lambda *_a: [(box0, 0.95)]
        action_swap._hif_selected_index = lambda *_a, **_k: 0
        action_swap._hif_has_select = lambda *_a: not swap_clicks
        action_swap._hif_panel_top = lambda *_a: 584 if not swap_clicks else None
        action_swap._wait_until_playable = lambda *_a, **_k: True
        with patch.object(COMMON.time, "sleep"):
            self.assertTrue(action_swap._play_a_card(swap_ctx, box0))
        self.assertEqual(action_swap._battle_confirmed_plays, 1)

    def test_unselected_suggestion_box_verifies_target_and_detail_backfill_handles_1px_jitter(self):
        import numpy as real_np
        from extensions.hif import battle_vision as bv

        # 1) 未选中 suggestions 光晕框（y=870, y+h=1152）不再被误判抬起而跳过 _hif_verify_play_target。
        suggestion_box = [100, 870, 180, 282]
        raised_box = [100, 858, 180, 250]
        self.assertFalse(PRODUCE.ProduceHIF__ProduceCardsAuto._is_raised_box(suggestion_box))
        self.assertTrue(PRODUCE.ProduceHIF__ProduceCardsAuto._is_raised_box(raised_box))

        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._last_turn_count = 5
        action._hif_name_index = {"存在感": ["存在感+"], "覚悟": ["覚悟+"]}
        action._hif_bind_hand([(suggestion_box, 0.95)])
        frame_a = self._draw_title_frame([(suggestion_box, "alpha")])
        frame_b = self._draw_title_frame([(suggestion_box, "beta")])
        roi = bv.title_strip_roi(suggestion_box)
        action._hif_last_title_cache[0] = (190, roi, "存在感+", True, frame_a, False)
        action._hif_title_cache_turns[0] = 5
        swap_ocr_ctx = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
            hit=True, filtered_results=[SimpleNamespace(text="覚悟+", box=roi)],
        ))
        self.assertFalse(action._hif_verify_play_target(swap_ocr_ctx, frame_b, [(suggestion_box, 0.95)], 0))

        # 2) 详情补认槽稳定两帧后回填 _hif_last_title_cache(from_detail=True)，0.97 / 1px 抖动放行不死循环。
        box0 = [100, 884, 180, 250]
        detail_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        detail_action._last_turn_count = 5
        detail_action._hif_bind_hand([(box0, 0.95)])
        detail_action._hif_detail_keys = {0: "オーバードライブ+"}
        detail_action._hif_detail_upgraded = {0: True}
        detail_action._hif_selection_index = None
        base_frame = self._draw_title_frame([(box0, "alpha")])
        identified = [{"box": box0, "key": "オーバードライブ+", "upgraded": True, "conf": 0.95}]
        self.assertEqual(detail_action._confirm_card_hand(identified, image=base_frame), "wait")
        self.assertEqual(detail_action._confirm_card_hand(identified, image=base_frame), "stable")
        entry = detail_action._hif_last_title_cache[0]
        self.assertTrue(entry[5])
        self.assertEqual(detail_action._hif_title_cache_turns[0], 5)

        # 1px 横向抖动（未对齐 NCC 跌破 0.99，OCR 未命中，对齐 NCC >= 0.92）→ 直接放行，无死循环。
        roi0 = bv.title_strip_roi(box0)
        ix, iy, iw, ih = bv.title_inner_roi(roi0)
        jittered = real_np.full((1280, 720, 3), 120, dtype=real_np.uint8)
        jittered[roi0[1]:roi0[1] + roi0[3], roi0[0]:roi0[0] + roi0[2]] = 235
        jittered[iy:iy + ih, ix + 1:ix + 1 + iw] = base_frame[iy:iy + ih, ix:ix + iw]
        empty_ctx = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(hit=False, filtered_results=[]))
        self.assertFalse(bv.title_glyph_unchanged(base_frame, jittered, roi0))
        self.assertTrue(detail_action._hif_verify_play_target(empty_ctx, jittered, [(box0, 0.95)], 0))
        with patch.object(bv, "title_glyph_unchanged", return_value=False), \
                patch.object(bv, "title_ncc_aligned", return_value=0.97):
            self.assertTrue(detail_action._hif_verify_play_target(empty_ctx, jittered, [(box0, 0.95)], 0))

        # 真实换卡（aligned < 0.90）与换回合均必须拒点。
        swapped_frame = self._draw_title_frame([(box0, "beta")])
        self.assertFalse(detail_action._hif_verify_play_target(empty_ctx, swapped_frame, [(box0, 0.95)], 0))
        detail_action._last_turn_count = 4
        self.assertFalse(detail_action._hif_verify_play_target(empty_ctx, base_frame, [(box0, 0.95)], 0, pre_turn=5))

    def test_identify_by_name_clamps_roi1_filters_right_neighbor_and_tolerant_preserves_plus(self):
        # 1) 深度遮挡时 rois[1] 限宽 <= label_right 且过滤 r.box[0] >= label_right，防串读右邻卡名。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        action._hif_name_index = {
            "脚光": ["脚光+"],
            "存在感": ["存在感+"],
            "オーバードライブ": ["オーバードライブ+"],
            "微熱ノスタルジー": ["微熱ノスタルジー+"],
            "微熱ノスタルジー♡": ["微熱ノスタルジー♡+"],
            "いつかあなたの隣で": ["いつかあなたの隣で+"],
            "いつもあなたの隣で": ["いつもあなたの隣で+"],
        }
        box = [20, 884, 190, 250]
        label_right = 110
        queried_rois = []

        def occluded_ocr(node, _img, pipeline_override=None):
            roi = list(pipeline_override[node]["roi"])
            queried_rois.append(roi)
            if len(queried_rois) == 1:
                return SimpleNamespace(hit=False, filtered_results=[])
            return SimpleNamespace(hit=True, filtered_results=[
                SimpleNamespace(text="脚光+", box=[24, 1090, 60, 26], score=0.95),
                SimpleNamespace(text="存在感+", box=[115, 1090, 60, 26], score=0.95),
            ])

        ctx = SimpleNamespace(run_recognition=occluded_ocr)
        self.assertEqual(action._identify_by_name(ctx, object(), box, label_right=label_right), "脚光+")
        self.assertTrue(action._hif_last_upgraded)
        self.assertEqual(len(queried_rois), 2)
        self.assertEqual(queried_rois[0][2], 88)
        self.assertEqual(queried_rois[1][2], 88)
        self.assertLessEqual(queried_rois[1][1] + queried_rois[1][3], 1280)

        # 可见宽度 < 36 直接返 None，不发 OCR 请求。
        self.assertIsNone(action._identify_by_name(
            SimpleNamespace(run_recognition=lambda *_a, **_k: self.fail("可见宽度<36不应调用OCR")),
            object(), box, label_right=50,
        ))

        # 2) 489 卡容错恢复 1 字误读并保留末尾 +，同时拦截姐妹卡歧义。
        typo_ctx = SimpleNamespace(run_recognition=lambda *_a, **_k: SimpleNamespace(
            hit=True, filtered_results=[SimpleNamespace(text="オーパードライブ+", box=[30, 1102, 140, 26], score=0.90)],
        ))
        self.assertEqual(action._identify_by_name(typo_ctx, object(), box), "オーバードライブ+")
        self.assertTrue(action._hif_last_upgraded)

        for ambiguous_text in ("いつきあなたの隣で+", "微熱ノスタルジー★+"):
            amb_ctx = SimpleNamespace(run_recognition=lambda *_a, t=ambiguous_text, **_k: SimpleNamespace(
                hit=True, filtered_results=[SimpleNamespace(text=t, box=[30, 1102, 140, 26], score=0.90)],
            ))
            self.assertIsNone(action._identify_by_name(amb_ctx, object(), box), ambiguous_text)

    def test_hif_card_boxes_high_useless_suppresses_ghost_and_halo_never_kills_real_card(self):
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        # 高分 useless(0.90) 排斥同槽低分幽灵 cards(0.55)，且 _hif_no_playable_hand 同步视为全不可用。
        ghost_results = [
            SimpleNamespace(label="useless", box=[100, 884, 180, 250], score=0.90),
            SimpleNamespace(label="cards", box=[102, 886, 178, 248], score=0.55),
        ]
        self.assertEqual(action._hif_card_boxes(ghost_results), [])
        action._hif_log_detection = lambda *_a: None
        action._is_drink_detail_open = lambda *_a: False
        ctx = SimpleNamespace(run_recognition=lambda name, *_a: SimpleNamespace(hit=name.endswith("SkipRound")))
        self.assertFalse(action._hif_no_playable_hand(ctx, None, ghost_results, current_turn=5))
        self.assertTrue(action._hif_no_playable_hand(ctx, None, ghost_results, current_turn=5))
        self.assertEqual(action._hif_skip_reason, "游戏内不可用")

        # 0.59 低分 useless 与更大面积 0.59 光晕建议框绝不误杀 0.94 真卡；0.90 useless 亦不误杀 0.92 真卡。
        real_box = [100, 884, 180, 250]
        halo_results = [
            SimpleNamespace(label="useless", box=real_box, score=0.59),
            SimpleNamespace(label="suggestions", box=[92, 870, 198, 280], score=0.59),
            SimpleNamespace(label="cards", box=real_box, score=0.94),
        ]
        kept = action._hif_card_boxes(halo_results)
        self.assertEqual(kept, [(real_box, 0.94)])

        strong_pair = [
            SimpleNamespace(label="useless", box=real_box, score=0.90),
            SimpleNamespace(label="cards", box=real_box, score=0.92),
        ]
        self.assertEqual(action._hif_card_boxes(strong_pair), [(real_box, 0.92)])

    def test_missing_cards_hand_change_clears_ghost_raised_dx24_fills_and_rightmost_strip_selected(self):
        # 1) _hif_missing_cards 换手立即清空，防旧槽幽灵身份污染新卡。
        action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        hand4 = [([19 + i * 124, 884, 140, 250], 0.95) for i in range(4)]
        action._hif_bind_hand(hand4)
        action._hif_detail_keys = {0: "始まりの合図+", 1: "脚光+", 2: "精神統一+", 3: "存在感+"}
        action._hif_bind_hand([hand4[0], hand4[2], hand4[3]])
        self.assertEqual(len(action._hif_missing_cards), 1)
        self.assertEqual(len(action._hif_missing_cards[0]), 6)
        self.assertEqual(action._hif_missing_cards[0][1], "脚光+")
        shifted = [([75 + i * 165, 884, 140, 250], 0.95) for i in range(3)]
        action._hif_bind_hand(shifted)
        self.assertEqual(action._hif_missing_cards, [])
        action._hif_bind_hand(hand4)
        self.assertNotIn(1, action._hif_detail_keys)

        # 2) 抬起邻牌宽度扩展 Δcx=+24px（左缘不动）仍识别为原地，正确补回被遮挡邻牌。
        fill_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        fill_action._hif_bind_hand(hand4)
        fill_action._hif_detail_keys = {0: "始まりの合図+", 1: "脚光+", 2: "精神統一+", 3: "存在感+"}
        raised0 = [19, 858, 188, 248]  # old_cx=89 -> new_cx=113 (Δcx=+24px), |dx_left|=0
        self.assertTrue(fill_action._hif_slot_in_place(raised0, hand4[0][0]))
        kept = [(raised0, 0.95), hand4[2], hand4[3]]
        filled = fill_action._hif_fill_occluded(kept, [])
        self.assertEqual(len(filled), 4)
        self.assertEqual(filled[1][0], hand4[1][0])

        # 3) 最右窄条中心偏移 47px > 45px，凭一对一 _hif_duplicate_box 回退命中槽 4。
        sel_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        hand5 = [([19 + i * 124, 884, 140, 250], 0.95) for i in range(4)] + [([513, 884, 180, 250], 0.95)]
        sel_action._hif_bind_hand(hand5)
        narrow_right = ([605, 884, 90, 250], 0.85)  # old_cx=603 -> new_cx=650 (Δcx=+47px)
        frame_boxes = hand5[:4] + [narrow_right]
        sel_action._hif_has_select = lambda _c, _i, b: b == narrow_right[0]
        self.assertEqual(sel_action._hif_selected_index(SimpleNamespace(), object(), frame_boxes), 4)

    def test_fatal_error_bypasses_grace_while_recoverable_grace_preserves_session(self):
        # P0-4：A 级 HifBattleFatalError 直走 _hif_failure 不重入；B 级宽限补记 pending 用饮并保留会话。
        fatal_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
        fatal_action._run_battle = lambda *_a: (_ for _ in ()).throw(COMMON.HifBattleFatalError("30秒状态恢复仍无业务进展"))
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        argv = SimpleNamespace(node_name="ProduceHIF__ProduceCardsAuto", task_detail=SimpleNamespace(task_id=900))
        with hif_patch("_hif_timeout") as timeout, hif_patch("_hif_failure", return_value=False) as failure:
            self.assertFalse(fatal_action.run(ctx, argv))
        timeout.assert_not_called()
        failure.assert_called_once()

        # 120s 停滞先执行只读复位，150s 抛 A 级 HifBattleFatalError。
        stall = PRODUCE.ProduceHIF__ProduceCardsAuto()
        stall._last_turn_count = 5
        stall._hif_selection_index = 2
        stall._battle_progress_at = 0.0
        stall._battle_progress_signature = None
        stall._battle_recovery_deadline = None
        with hif_patch("_hif_retry_network", return_value=False), \
                patch.object(PRODUCE._hif_recovery, "now", return_value=0.0):
            self.assertFalse(stall._check_battle_progress(ctx, object()))
        with hif_patch("_hif_retry_network", return_value=False), \
                patch.object(PRODUCE._hif_recovery, "now", return_value=120.0):
            self.assertFalse(stall._check_battle_progress(ctx, object()))
        self.assertIsNone(stall._hif_selection_index)
        self.assertEqual(stall._battle_recovery_deadline, 150.0)
        with hif_patch("_hif_retry_network", return_value=False), \
                patch.object(PRODUCE._hif_recovery, "now", return_value=150.0):
            with self.assertRaises(COMMON.HifBattleFatalError):
                stall._check_battle_progress(ctx, object())

        # B 级宽限交回：确认 pending 用饮已离页后补记 +1 并持久化，重入 _reconcile_battle_session 恢复会话。
        task_id = 901
        COMMON.clear_task_battle_session(task_id=task_id)
        try:
            grace_action = PRODUCE.ProduceHIF__ProduceCardsAuto()
            grace_argv = SimpleNamespace(node_name="ProduceHIF__ProduceCardsAuto", task_detail=SimpleNamespace(task_id=task_id))

            def raise_recoverable(_c, _a):
                grace_action.hif_battle_number = 1
                grace_action._last_turn_count = 8
                grace_action._drink_used_counts = {"プロテイン": 1}
                grace_action._battle_session_active = True
                PRODUCE._hif_recovery.pending = "用饮:ブーストエキス"
                raise PRODUCE.HifDrinkFlowError("用饮后未确认")

            grace_action._run_battle = raise_recoverable
            still_there_seen = []

            def fake_timeout(_c, _n, _s, _r, still_there=None):
                still_there_seen.append(callable(still_there))
                PRODUCE._hif_recovery.pending = None
                return True

            with hif_patch("_hif_timeout", side_effect=fake_timeout), hif_patch("_hif_failure") as failure:
                self.assertTrue(grace_action.run(ctx, grace_argv))
            failure.assert_not_called()
            self.assertEqual(still_there_seen, [True])
            saved = COMMON.get_task_battle_session(task_id=task_id)
            self.assertIsNotNone(saved)
            self.assertEqual(saved["drink_used_counts"], {"プロテイン": 1, "ブーストエキス": 1})

            reentered = PRODUCE.ProduceHIF__ProduceCardsAuto()
            reentered._last_turn_count = 8
            self.assertTrue(reentered._reconcile_battle_session(1, saved))
            self.assertEqual(reentered._drink_used_counts, {"プロテイン": 1, "ブーストエキス": 1})
        finally:
            COMMON.clear_task_battle_session(task_id=task_id)


if __name__ == "__main__":
    unittest.main()
