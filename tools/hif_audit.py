"""Audit the pending source set and optional single-layer release ZIP before publication."""
import re
import sys
import json
import hashlib
import zipfile
import argparse
import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from hif_app import read, write  # noqa: E402
from hif_update import AUTOBUILD_PACKAGE, AUTOBUILD_TAG, LAYOUT_VERSION  # noqa: E402
from extensions.hif import strategy_v2  # noqa: E402

LEGACY_DEFAULT_FILES = ('cards_priority.json', 'hif_drink_profiles.json', 'hif_custom_card_selection.json')


def verify_defaults(defaults_dir):
    defaults_dir = Path(defaults_dir)
    json_files = sorted(p.name for p in defaults_dir.glob('*.json'))
    assert json_files == ['strategy_v2.json'], f'Unexpected files in defaults/: {json_files}'
    data = read(defaults_dir / 'strategy_v2.json')
    errors = strategy_v2.validate_strategy_v2(data)
    assert not errors, f'Invalid defaults/strategy_v2.json: {errors}'
    professions = data['professions']
    assert professions['集中']['battle']['priority_card_ids'], '集中 battle priority_card_ids must not be empty'
    assert professions['集中']['drinks']['preferred_drink_ids'], '集中 drinks preferred_drink_ids must not be empty'
    for profession, cfg in professions.items():
        if profession == '集中':
            continue
        for section, fields in (
            ('battle', ('priority_card_ids', 'card_rules', 'play_sequences', 'no_extra_turn_card_ids', 'hold_priority_card_ids')),
            ('acquisition', ('preferred_card_ids', 'swap_out_card_ids', 'swap_out_options', 'customizations')),
            ('drinks', ('preferred_drink_ids', 'keep_drink_ids', 'shop_buy_drink_ids', 'disabled_drink_ids', 'battle_rules')),
        ):
            for field in fields:
                assert not cfg[section][field], (profession, section, field)


def audit_single_layer_source(root=ROOT):
    root = Path(root)
    release = read(root / 'hif-release.json')
    assert re.fullmatch(r'v\d{6}\.\d+', release['version']), release['version']
    assert release.get('layout_version') == LAYOUT_VERSION, release.get('layout_version')
    assert 'upstream_commit' not in release, 'upstream_commit must be removed in layout_version 2'
    assert not (root / 'upstream').exists(), 'upstream/ must not exist'
    assert not (root / 'assets/data').exists(), 'assets/data must be removed'
    assert not (root / 'assets/resource/zh_CN').exists(), 'assets/resource/zh_CN must be removed'
    assert not (root / 'assets/resource/base/model/detect/choose.onnx').exists(), 'choose.onnx must be removed'
    for forbidden in ('resource', 'tasks', 'lang', 'resource-variants.json'):
        assert not (root / 'extensions/hif' / forbidden).exists(), 'legacy dual-layer path exists: ' + forbidden
    assert (root / 'assets/interface.json').is_file(), 'missing assets/interface.json'
    assert (root / 'assets/tasks/produce_hif.json').is_file(), 'missing assets/tasks/produce_hif.json'
    assert (root / 'extensions/hif/defaults/strategy_v2.json').is_file(), 'missing defaults/strategy_v2.json'
    for legacy in LEGACY_DEFAULT_FILES:
        assert not (root / 'extensions/hif/defaults' / legacy).exists(), 'legacy v1 default exists: ' + legacy


def audit_zip(package, root=ROOT):
    root = Path(root)
    package = Path(package)
    platform = 'win-x64'
    defaults = root / 'extensions/hif/defaults'
    first_run = root / 'extensions/hif/first-run'
    release = read(root / 'hif-release.json')
    with zipfile.ZipFile(package) as archive:
        entries = archive.namelist()
        contents = archive.read
        for entry in entries:
            relative = PurePosixPath(entry).parts[1:]
            assert not {'debug', 'logs', 'backup', 'temp', '__pycache__', 'frontend-source', 'upstream'}.intersection(relative), entry
            assert 'appsettings.json' not in relative, entry
            assert 'upstream-provenance.json' not in relative, entry
            assert 'zh_CN' not in relative, entry
            assert not entry.lower().endswith('choose.onnx'), entry
            assert entry != 'MaaGakumasu-HIF/logo.png', entry
            assert not entry.startswith('MaaGakumasu-HIF/extensions/hif/first-run/'), entry
            assert entry != 'MaaGakumasu-HIF/extensions/hif/namespace.json', entry
            assert entry not in (
                'MaaGakumasu-HIF/tools/run_hif_smoke.py',
                'MaaGakumasu-HIF/tools/run_full_update_smoke.py',
                'MaaGakumasu-HIF/tools/verify_updates.py',
            ), entry
            assert not any(part.endswith(('.log', '.bak', '.pdb', '.pyc')) for part in relative), entry
            if relative and relative[0] == 'data':
                assert entry == 'MaaGakumasu-HIF/data/', 'data/ must be packaged empty: ' + entry
        expected_config = {'MaaGakumasu-HIF/config/config.json', 'MaaGakumasu-HIF/config/instances/hif.json',
                           *('MaaGakumasu-HIF/config/hif/' + p.name for p in defaults.glob('*.json'))}
        actual_config = {name for name in entries if name.startswith('MaaGakumasu-HIF/config/') and not name.endswith('/')}
        assert actual_config == expected_config
        for source in (first_run / 'config').rglob('*.json'):
            assert contents('MaaGakumasu-HIF/config/' + source.relative_to(first_run / 'config').as_posix()) == source.read_bytes()
        assert contents('MaaGakumasu-HIF/resource/mfa_layout.json') == (first_run / 'resource/mfa_layout.json').read_bytes()
        for source in defaults.glob('*.json'):
            assert contents('MaaGakumasu-HIF/config/hif/' + source.name) == source.read_bytes()
        assert 'MaaGakumasu-HIF/interface.json' in entries
        assert 'MaaGakumasu-HIF/tasks/produce_hif.json' in entries
        assert 'MaaGakumasu-HIF/resource/base/model/detect/cards.onnx' in entries
        assert 'MaaGakumasu-HIF/runtimes/' + platform + '/native/plugins/' in entries
        assert 'MaaGakumasu-HIF/data/' in entries
        assert not any('验证记录' in name for name in entries)
        expected_version = release['version']
        info = json.loads(contents('MaaGakumasu-HIF/hif-build-info.json'))
        package_names = {'MaaGakumasu-HIF-' + platform + '-' + expected_version + '.zip'}
        if info.get('build_channel') == AUTOBUILD_TAG:
            package_names.add(AUTOBUILD_PACKAGE)
        assert package.name in package_names
        assert info['version'] == expected_version
        assert info.get('layout_version') == LAYOUT_VERSION
        assert 'upstream_commit' not in info
        packaged_release = json.loads(contents('MaaGakumasu-HIF/hif-release.json'))
        assert packaged_release['version'] == expected_version
        assert packaged_release.get('layout_version') == LAYOUT_VERSION
        assert 'upstream_commit' not in packaged_release
        library = 'MaaFramework.dll'
        framework = root / 'build' / ('framework-' + release['framework_version'])
        assert contents('MaaGakumasu-HIF/runtimes/' + platform + '/native/' + library) == (
            framework / 'bin' / library).read_bytes()
        assert len(contents('MaaGakumasu-HIF/libs/MFAAvalonia.Core.dll')) > 1000
    return {
        'zip_files': len(entries),
        'zip_bytes': package.stat().st_size,
        'zip_sha256': hashlib.sha256(package.read_bytes()).hexdigest(),
        'zip_clean': True,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--zip', '--archive', dest='zip')
    args = parser.parse_args()
    changed = subprocess.check_output(['git', 'diff', '--name-only', 'HEAD', '-z'], cwd=ROOT)
    new = subprocess.check_output(['git', 'ls-files', '--others', '--exclude-standard', '-z'], cwd=ROOT)
    new_names = {name.decode('utf-8') for name in new.split(b'\0') if name}
    names = sorted({name.decode('utf-8') for name in (changed + new).split(b'\0') if name})
    denied = {'config', 'debug', 'logs', 'backup', 'temp', 'build', 'dist', 'python', 'libs', 'runtimes', 'frontend-source', 'upstream'}
    private_patterns = re.compile(
        r'(?<![A-Za-z0-9])[A-Za-z]:[\\/]|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'
    )
    for name in names:
        path = ROOT / name
        parts = PurePosixPath(name).parts
        public_template = name in ('extensions/hif/first-run/config/config.json',
                                   'extensions/hif/first-run/config/instances/hif.json')
        assert public_template or not denied.intersection(parts), name
        assert path.suffix.lower() not in {'.dll', '.exe', '.pyd', '.log', '.bak', '.pdb'}, name
        if path.is_file() and path.suffix.lower() in {'.py', '.cs', '.json', '.md', '.txt', '.patch', '.yml', '.csproj'}:
            if name in new_names:
                text = path.read_text(encoding='utf-8-sig')
            else:
                diff = subprocess.check_output(['git', 'diff', '--unified=0', 'HEAD', '--', name], cwd=ROOT).decode('utf-8')
                text = '\n'.join(line[1:] for line in diff.splitlines() if line.startswith('+') and not line.startswith('+++'))
            assert not private_patterns.search(text), 'Private/local value in ' + name
    defaults = ROOT / 'extensions/hif/defaults'
    first_run = ROOT / 'extensions/hif/first-run'
    instance = read(first_run / 'config/instances/hif.json')
    instance_keys = {'InstanceName', 'CurrentControllerName', 'Resource', 'CurrentTasks', 'TaskItems', 'ResourceOptionItems'}
    assert set(instance) in (instance_keys, instance_keys | {'UI.LiveView.EnableLiveView'})
    assert instance.get('UI.LiveView.EnableLiveView', False) is False
    assert instance['InstanceName'] == '一键培育'
    assert len(instance['TaskItems']) == 1 and instance['TaskItems'][0]['entry'] == 'ProduceHIF'
    assert instance['CurrentTasks'] == ['HIF本战<|||>ProduceHIF']
    assert not any('Position' in key or 'Instance.' in key for key in read(first_run / 'config/config.json'))
    verify_defaults(defaults)
    audit_single_layer_source(ROOT)
    result = {'source_files': len(names), 'source_clean': True, 'public_defaults_concentration_only': True,
              'single_layer_layout': True, 'layout_version': LAYOUT_VERSION, 'remote_uploaded': False}
    if args.zip:
        result.update(audit_zip(args.zip, ROOT))
    write(ROOT / 'build/audit-result.json', result)
    print(json.dumps(result))


if __name__ == '__main__':
    main()
