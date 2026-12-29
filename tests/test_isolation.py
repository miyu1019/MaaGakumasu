"""Single-layer architecture, asset deduplication, and boundary contract tests."""
import sys
import json
import zipfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from extensions.hif import strategy_v2  # noqa: E402
from hif_app import assets_root, extract_package, read, resource_root, tasks_root, write  # noqa: E402
from hif_audit import audit_zip  # noqa: E402
from hif_build import assert_single_layer_source, replace_native_dlls  # noqa: E402
from validate import validate  # noqa: E402


def _has_single_layer_assets(root=ROOT):
    return (root / 'tasks/produce_hif.json').is_file() or (root / 'assets/tasks/produce_hif.json').is_file()


class SingleLayerArchitectureTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'temp').mkdir(exist_ok=True)

    def _build_fixture(self, root, *, built_layout=True):
        content = root if built_layout else root / 'assets'
        interface = {
            'interface_version': 2,
            'name': 'MaaGakumasu-HIF',
            'version': 'v261228.1',
            'agent': {'child_exec': './python/python.exe', 'child_args': ['-u', './tools/agent_entry.py']},
            'import': ['./tasks/produce_hif.json', './tasks/idol_road.json'],
            'resource': [
                {'name': '官服', 'path': ['./resource/base']},
                {'name': 'DMM', 'path': ['./resource/base', './resource/DMM']},
            ],
            'languages': {'zh-CN': './lang/zh-CN.json'},
            'task': [{'name': '启动游戏', 'entry': 'StartUp', 'option': []}],
        }
        write(content / 'interface.json', interface)
        write(content / 'lang/zh-CN.json', {'HIF本战': 'HIF本战'})
        write(content / 'tasks/produce_hif.json', {
            'task': [{'name': 'HIF本战', 'entry': 'ProduceHIF', 'resource': ['官服', 'DMM'], 'option': ['HIF.培育次数']}],
            'option': {'HIF.培育次数': {'type': 'select', 'cases': [{
                'name': '1',
                'pipeline_override': {
                    'ProduceHIF': {'next': ['DynamicOverrideNode']},
                    'DynamicOverrideNode': {'recognition': 'DirectHit', 'action': 'DoNothing'},
                },
            }]}},
        })
        write(content / 'tasks/idol_road.json', {
            'task': [{'name': '偶像之路', 'entry': 'IdolRoad', 'resource': ['官服', 'DMM']}],
        })
        write(content / 'resource/base/pipeline/StartUp.json', {
            'StartUp': {'recognition': 'DirectHit', 'action': 'DoNothing'},
            'StartUpStartGame': {'recognition': 'DirectHit', 'action': 'DoNothing'},
        })
        write(content / 'resource/base/pipeline/IdolRoad.json', {
            'IdolRoad': {
                'recognition': {'type': 'Custom', 'param': {'custom_recognition': 'ProduceCardsFlagAuto'}},
                'action': {'type': 'Custom', 'param': {'custom_action': 'ProduceCardsAuto'}},
                'next': ['ProduceRecognitionCards'],
            },
            'ProduceRecognitionCards': {
                'recognition': {'type': 'NeuralNetworkDetect', 'param': {'model': 'cards.onnx'}},
                'action': 'DoNothing',
            },
        })
        write(content / 'resource/base/pipeline/HIF.json', {
            'ProduceHIF': {
                'recognition': {'type': 'TemplateMatch', 'param': {'template': 'hif/home.png'}},
                'action': {'type': 'Custom', 'param': {'custom_action': 'ProduceHIF__ProduceCardsAuto'}},
                'next': [],
            },
        })
        write(content / 'resource/DMM/pipeline/StartUp.json', {
            'StartUpStartGame': {'recognition': 'DirectHit', 'action': 'DoNothing'},
        })
        (content / 'resource/base/image/hif/home.png').parent.mkdir(parents=True, exist_ok=True)
        (content / 'resource/base/image/hif/home.png').write_bytes(b'png')
        (content / 'resource/base/model/detect/cards.onnx').parent.mkdir(parents=True, exist_ok=True)
        (content / 'resource/base/model/detect/cards.onnx').write_bytes(b'onnx')
        (root / 'agent/custom/action').mkdir(parents=True, exist_ok=True)
        (root / 'agent/custom/action/idol_road.py').write_text(
            '@AgentServer.custom_action("ProduceCardsAuto")\nclass A: pass\n'
            '@AgentServer.custom_recognition("ProduceCardsFlagAuto")\nclass R: pass\n',
            encoding='utf-8',
        )
        (root / 'extensions/hif/agent/hif/action').mkdir(parents=True, exist_ok=True)
        (root / 'extensions/hif/agent/hif/action/battle.py').write_text(
            '@AgentServer.custom_action("ProduceHIF__ProduceCardsAuto")\nclass H: pass\n',
            encoding='utf-8',
        )
        write(root / 'extensions/hif/defaults/strategy_v2.json', strategy_v2.blank_strategy_v2())
        return content

    def test_release_metadata_and_unified_agent_entry(self):
        release = read(ROOT / 'hif-release.json')
        self.assertEqual(release.get('layout_version'), 2)
        self.assertNotIn('upstream_commit', release)
        self.assertEqual(release.get('framework_version'), '5.16.1')
        bootstrap = (ROOT / 'tools/agent_entry.py').read_text(encoding='utf-8')
        self.assertNotIn('--hif-only', bootstrap)
        self.assertNotIn('upstream/agent', bootstrap)
        self.assertIn('import custom', bootstrap)
        self.assertIn('import hif', bootstrap)
        self.assertFalse((ROOT / 'tools/sync_upstream.py').exists())

    def test_validate_accepts_clean_single_layer_source_and_built_layouts(self):
        for built_layout in (True, False):
            with self.subTest(built_layout=built_layout), tempfile.TemporaryDirectory(dir=ROOT / 'temp') as d:
                root = Path(d)
                self._build_fixture(root, built_layout=built_layout)
                result = validate(root)
                self.assertEqual(result['tasks'], 3)
                self.assertEqual(result['callbacks'], 3)
                self.assertEqual(result['nodes'], 5)
                if not built_layout:
                    assert_single_layer_source(root)
                    (root / 'assets/data').mkdir()
                    with self.assertRaisesRegex(ValueError, 'assets/data'):
                        assert_single_layer_source(root)

    def test_validate_rejects_legacy_dual_layer_artifacts_and_collisions(self):
        cases = [
            ('upstream_dir', lambda root, content: (root / 'upstream').mkdir(), 'upstream'),
            ('choose_onnx', lambda root, content: (content / 'resource/base/model/detect/choose.onnx').write_bytes(b'x'), 'choose.onnx'),
            ('zh_cn_dir', lambda root, content: (content / 'resource/zh_CN').mkdir(), 'zh_CN'),
            ('legacy_ext_dir', lambda root, content: (root / 'extensions/hif/resource').mkdir(parents=True), 'extensions/hif/resource'),
            ('dup_callback', lambda root, content: (root / 'extensions/hif/agent/hif/action/dup.py').write_text(
                '@AgentServer.custom_action("ProduceCardsAuto")\nclass Dup: pass\n', encoding='utf-8'), '回调重名'),
            ('dup_node', lambda root, content: write(
                content / 'resource/base/pipeline/Extra.json', {'StartUp': {'recognition': 'DirectHit'}}), '重名节点'),
            ('missing_image', lambda root, content: (content / 'resource/base/image/hif/home.png').unlink(), 'missing image'),
            ('leaked_github', lambda root, content: write(
                content / 'interface.json', {**read(content / 'interface.json'), 'github': 'https://example.invalid'}), '原版更新'),
            ('hif_only_arg', lambda root, content: write(
                content / 'interface.json',
                {**read(content / 'interface.json'), 'agent': {'child_exec': './python/python.exe', 'child_args': ['--hif-only']}}),
             '--hif-only'),
            ('leftover_zh_hant_file', lambda root, content: write(
                content / 'lang/zh-Hant.json', {'HIF本战': 'HIF本戰'}),
             'zh-Hant.json'),
            ('interface_zh_hant', lambda root, content: write(
                content / 'interface.json',
                {**read(content / 'interface.json'), 'languages': {'zh-CN': './lang/zh-CN.json', 'zh-Hant': './lang/zh-Hant.json'}}),
             'zh-Hant'),
            ('interface_extra_lang', lambda root, content: write(
                content / 'interface.json',
                {**read(content / 'interface.json'), 'languages': {'zh-CN': './lang/zh-CN.json', 'en-US': './lang/en-US.json'}}),
             'en-US'),
            ('interface_empty_languages', lambda root, content: write(
                content / 'interface.json',
                {**read(content / 'interface.json'), 'languages': {}}),
             'zh-CN'),
            ('legacy_default', lambda root, content: write(
                root / 'extensions/hif/defaults/cards_priority.json', {}),
             '废弃 v1 模板'),
        ]
        for label, mutate, pattern in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory(dir=ROOT / 'temp') as d:
                root = Path(d)
                content = self._build_fixture(root, built_layout=True)
                mutate(root, content)
                with self.assertRaisesRegex(ValueError, pattern):
                    validate(root)

    def test_replace_native_dlls_clears_stale_dlls_and_preserves_plugins_dir(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as d:
            root = Path(d)
            native = root / 'runtimes/win-x64/native'
            (native / 'plugins').mkdir(parents=True)
            (native / 'MaaControlUnit.dll').write_bytes(b'stale 6.0 dll')
            (native / 'MaaFramework.dll').write_bytes(b'old dll')
            bin_dir = root / 'framework/bin'
            bin_dir.mkdir(parents=True)
            (bin_dir / 'MaaFramework.dll').write_bytes(b'pinned 5.16.1 dll')
            (bin_dir / 'webgpu_dawn_maa.dll').write_bytes(b'pinned dawn dll')
            replace_native_dlls(native, bin_dir)
            self.assertFalse((native / 'MaaControlUnit.dll').exists())
            self.assertEqual((native / 'MaaFramework.dll').read_bytes(), b'pinned 5.16.1 dll')
            self.assertEqual((native / 'webgpu_dawn_maa.dll').read_bytes(), b'pinned dawn dll')
            self.assertTrue((native / 'plugins').is_dir())

    def test_audit_zip_enforces_single_layer_layout_and_empty_private_dirs(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as d:
            root = Path(d)
            release = {'version': 'v261228.1', 'layout_version': 2, 'framework_version': '5.16.1'}
            write(root / 'hif-release.json', release)
            write(root / 'extensions/hif/first-run/config/config.json', {'a': 1})
            write(root / 'extensions/hif/first-run/config/instances/hif.json', {'InstanceName': '一键培育'})
            write(root / 'extensions/hif/first-run/resource/mfa_layout.json', {'rows': 1})
            write(root / 'extensions/hif/defaults/strategy_v2.json', strategy_v2.blank_strategy_v2())
            fw_bin = root / 'build/framework-5.16.1/bin'
            fw_bin.mkdir(parents=True)
            (fw_bin / 'MaaFramework.dll').write_bytes(b'pinned-fw')

            def make_zip(extra=()):
                pkg = root / 'MaaGakumasu-HIF-win-x64-v261228.1.zip'
                with zipfile.ZipFile(pkg, 'w') as zf:
                    zf.writestr('MaaGakumasu-HIF/runtimes/win-x64/native/plugins/', '')
                    zf.writestr('MaaGakumasu-HIF/data/', '')
                    zf.writestr('MaaGakumasu-HIF/config/config.json', (root / 'extensions/hif/first-run/config/config.json').read_bytes())
                    zf.writestr('MaaGakumasu-HIF/config/instances/hif.json',
                                (root / 'extensions/hif/first-run/config/instances/hif.json').read_bytes())
                    zf.writestr('MaaGakumasu-HIF/config/hif/strategy_v2.json',
                                (root / 'extensions/hif/defaults/strategy_v2.json').read_bytes())
                    zf.writestr('MaaGakumasu-HIF/resource/mfa_layout.json',
                                (root / 'extensions/hif/first-run/resource/mfa_layout.json').read_bytes())
                    zf.writestr('MaaGakumasu-HIF/interface.json', '{}')
                    zf.writestr('MaaGakumasu-HIF/tasks/produce_hif.json', '{}')
                    zf.writestr('MaaGakumasu-HIF/resource/base/model/detect/cards.onnx', b'onnx')
                    zf.writestr('MaaGakumasu-HIF/hif-release.json', json.dumps(release))
                    zf.writestr('MaaGakumasu-HIF/hif-build-info.json', json.dumps(release))
                    zf.writestr('MaaGakumasu-HIF/runtimes/win-x64/native/MaaFramework.dll', b'pinned-fw')
                    zf.writestr('MaaGakumasu-HIF/libs/MFAAvalonia.Core.dll', b'x' * 2048)
                    for name, payload in extra:
                        zf.writestr(name, payload)
                return pkg

            self.assertTrue(audit_zip(make_zip(), root)['zip_clean'])
            for bad_entry in (
                ('MaaGakumasu-HIF/upstream/interface.json', '{}'),
                ('MaaGakumasu-HIF/resource/base/model/detect/choose.onnx', b'x'),
                ('MaaGakumasu-HIF/resource/zh_CN/pipeline/a.json', '{}'),
                ('MaaGakumasu-HIF/data/leaked.jsonl', '{}'),
                ('MaaGakumasu-HIF/logo.png', b'png'),
                ('MaaGakumasu-HIF/extensions/hif/first-run/config/config.json', '{}'),
                ('MaaGakumasu-HIF/extensions/hif/namespace.json', '{}'),
                ('MaaGakumasu-HIF/tools/run_hif_smoke.py', b'x'),
                ('MaaGakumasu-HIF/tools/verify_updates.py', b'x'),
            ):
                with self.subTest(bad_entry=bad_entry[0]), self.assertRaises(AssertionError):
                    audit_zip(make_zip([bad_entry]), root)

    def test_archive_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'temp') as d:
            root = Path(d)
            package = root / 'bad.zip'
            with zipfile.ZipFile(package, 'w') as archive:
                archive.writestr('../config/hif/cards_priority.json', '{}')
            with self.assertRaises(ValueError):
                extract_package(package, root / 'extract')

    def test_actual_single_layer_graph_and_boundaries(self):
        if not _has_single_layer_assets(ROOT):
            self.skipTest('Single-layer assets/ merge from w1-assets not yet present in this isolated worktree')
        result = validate(ROOT)
        self.assertGreaterEqual(result['tasks'], 2)
        self.assertGreater(result['nodes'], 0)
        self.assertGreater(result['callbacks'], 0)
        self.assertFalse((ROOT / 'upstream').exists())
        self.assertFalse((ROOT / 'upstream-provenance.json').exists())
        for forbidden in ('resource', 'tasks', 'lang', 'resource-variants.json'):
            self.assertFalse((ROOT / 'extensions/hif' / forbidden).exists(), forbidden)
        res = resource_root(ROOT)
        self.assertFalse((res / 'zh_CN').exists())
        self.assertFalse((res / 'base/model/detect/choose.onnx').exists())
        self.assertTrue((res / 'base/model/detect/cards.onnx').is_file())
        # Verify zero duplicate ONNX models across runtime/source tree (excluding build/temp/backup).
        onnx_files = [
            p for p in ROOT.rglob('*.onnx')
            if not set(p.relative_to(ROOT).parts).intersection({'build', 'temp', 'backup', 'dist', 'python'})
        ]
        self.assertEqual(len({p.name for p in onnx_files}), len(onnx_files), [p.as_posix() for p in onnx_files])
        self.assertNotIn('choose.onnx', {p.name for p in onnx_files})
        # Verify IdolRoad remains intact alongside HIF.
        self.assertTrue((res / 'base/pipeline/IdolRoad.json').is_file())
        self.assertTrue((tasks_root(ROOT) / 'produce_hif.json').is_file())
        # Verify zh-CN only language exposure and zero leftover zh-Hant.json.
        content = assets_root(ROOT)
        self.assertEqual(read(content / 'interface.json').get('languages'), {'zh-CN': './lang/zh-CN.json'})
        self.assertTrue((content / 'lang/zh-CN.json').is_file())
        self.assertFalse((content / 'lang/zh-Hant.json').exists())
        # Verify frontend no longer forks a separate --hif-only Agent process once merged.
        processor = ROOT / 'frontend/MFAAvalonia/Extensions/MaaFW/MaaProcessor.cs'
        if processor.is_file():
            code = processor.read_text(encoding='utf-8')
            self.assertNotIn('--hif-only', code)
            self.assertNotIn('RunIndependentHifTaskAsync', code)


if __name__ == '__main__':
    unittest.main()
