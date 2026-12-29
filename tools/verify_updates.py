"""Explicit offline single-layer update and rollback QA using real assets, native validation, and the PS1 installer."""
import os
import sys
import json
import shutil
import hashlib
import zipfile
import subprocess
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hif_update as updater  # noqa: E402
from hif_app import ROOT, digest_tree, read, sync_interface_version, write  # noqa: E402


def _make_package(candidate, version_name, archive_path):
    manifest = updater.package_manifest(candidate, version_name)
    included = sorted(set(manifest['files']) | set(manifest['defaults']) | {updater.MANIFEST})
    with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr('MaaGakumasu-HIF/runtimes/win-x64/native/plugins/', '')
        archive.writestr('MaaGakumasu-HIF/data/', '')
        for name in included:
            archive.write(candidate / name, 'MaaGakumasu-HIF/' + name)
    checksum = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    archive_path.with_suffix('.zip.sha256').write_text(f'{checksum}  {archive_path.name}\n', encoding='utf-8')
    return archive_path


def _bump_version(current_version):
    prefix, seq = current_version.rsplit('.', 1)
    return f'{prefix}.{int(seq) + 1}'


def main():
    qa_root = ROOT / 'temp/update-qa'
    if qa_root.exists():
        raise SystemExit('Update QA fixture already exists; use its evidence or choose a fresh fixture.')
    qa_root.mkdir(parents=True)
    installed = qa_root / 'installed'
    installed.mkdir()

    # Copy real single-layer runtime assets, scripts, configs, and tools into the isolated installed tree.
    for name in ('agent', 'extensions', 'config', 'resource', 'tasks', 'lang', 'tools'):
        if (ROOT / name).is_dir():
            shutil.copytree(ROOT / name, installed / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name in ('interface.json', 'hif-release.json', 'hif-build-info.json', 'MFAAvalonia.runtimeconfig.json'):
        shutil.copy2(ROOT / name, installed / name)
    # Stand-in executable avoids opening a real GUI window while still letting the PS1 runner spawn and monitor a process.
    standin_exe = Path(os.environ['SystemRoot']) / 'System32/where.exe'
    shutil.copy2(standin_exe, installed / 'MaaGakumasu.exe')
    (installed / 'runtimes/win-x64/native/plugins').mkdir(parents=True, exist_ok=True)
    (installed / 'runtimes/win-x64/native/obsolete_driver.dll').write_bytes(b'obsolete native')
    (installed / 'python/Lib/site-packages/maafw-5.14.2.dist-info').mkdir(parents=True, exist_ok=True)
    (installed / 'python/Lib/site-packages/maafw-5.16.1.dist-info').mkdir(parents=True, exist_ok=True)
    (installed / 'python/Lib/site-packages/maafw-5.16.1.dist-info/METADATA').write_text('Name: maafw\nVersion: 5.16.1\n', encoding='utf-8')
    (installed / 'python/python.exe').write_bytes(b'embedded python placeholder')
    (installed / 'resource/base/image/qa_obsolete/old.png').parent.mkdir(parents=True, exist_ok=True)
    (installed / 'resource/base/image/qa_obsolete/old.png').write_bytes(b'obsolete image')
    (installed / 'data/hif').mkdir(parents=True, exist_ok=True)
    (installed / 'data/hif/run_history.jsonl').write_text('{"run": 1, "score": 12345}\n', encoding='utf-8')
    write(installed / 'config/hif/qa-personal.json', {'keep': 'exact'})
    default_strategy_bytes = (ROOT / 'extensions/hif/defaults/strategy_v2.json').read_bytes()
    user_strategy = read(installed / 'config/hif/strategy_v2.json')
    user_strategy['professions']['集中']['schedule']['custom_shop']['heal_reserve'] = 99
    write(installed / 'config/hif/strategy_v2.json', user_strategy)

    current_release = read(installed / 'hif-release.json')
    current_version = current_release['version']
    updater.package_manifest(installed, current_version)

    # Build candidate v+1 without obsolete files and with an updated single-layer task + pipeline node.
    next_version = _bump_version(current_version)
    candidate = qa_root / 'candidate-v1'
    shutil.copytree(installed, candidate, ignore=shutil.ignore_patterns('data', 'qa_obsolete', 'obsolete_driver.dll', 'maafw-5.14.2.dist-info'))
    (candidate / 'config/hif/qa-personal.json').unlink()
    (candidate / 'config/hif/strategy_v2.json').write_bytes(default_strategy_bytes)
    next_release = {**current_release, 'version': next_version}
    next_info = {**read(installed / 'hif-build-info.json'), 'version': next_version}
    next_info.pop('build_channel', None)
    next_info.pop('source_commit', None)
    next_info.pop('source_dirty', None)
    write(candidate / 'hif-release.json', next_release)
    write(candidate / 'hif-build-info.json', next_info)
    write(candidate / 'resource/base/pipeline/QAUpdateAdded.json', {'QAUpdateAddedNode': {'recognition': 'DirectHit'}})
    hif_task_path = candidate / 'tasks/produce_hif.json'
    hif_task = read(hif_task_path)
    hif_task['option']['HIF.QA单层更新项'] = {'type': 'select', 'cases': [{'name': '关闭'}, {'name': '开启'}], 'default_case': '开启'}
    hif_task['task'][0]['option'].append('HIF.QA单层更新项')
    write(hif_task_path, hif_task)
    sync_interface_version(candidate)
    pkg_v1 = _make_package(candidate, next_version, qa_root / f'MaaGakumasu-HIF-win-x64-{next_version}.zip')

    # Exercise real native validate.py (with real embedded python) + real runtime_prerequisites (.NET + VC++).
    real_run = subprocess.run

    def validate_with_real_python(command, **kwargs):
        if len(command) >= 2 and str(command[1]).endswith('validate.py'):
            return real_run([sys.executable, *command[1:]], **kwargs)
        return real_run(command, **kwargs)

    history_before = (installed / 'data/hif/run_history.jsonl').read_bytes()
    personal_before = (installed / 'config/hif/qa-personal.json').read_bytes()
    strategy_before = (installed / 'config/hif/strategy_v2.json').read_bytes()
    assert strategy_before != default_strategy_bytes, 'Test fixture must customize strategy_v2.json'
    layout_before = (installed / 'resource/mfa_layout.json').read_bytes()

    with patch.object(updater.subprocess, 'run', side_effect=validate_with_real_python):
        prepared = updater.prepare_update(installed, pkg_v1)
    assert prepared['state'] == 'prepared', prepared
    op_path = Path(prepared['operation'])
    op = read(op_path)
    stage = Path(op['stage'])
    (stage / 'startup.ok').write_text(f"{op['id']}:{op['version']}", encoding='utf-8')
    completed = real_run(
        ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
         str(stage / 'hif_update_runner.ps1'), '-OperationPath', str(op_path)],
        capture_output=True, text=True, errors='replace', timeout=120,
    )
    after = read(op_path)
    assert completed.returncode == 0 and after['state'] == 'complete', completed.stdout + completed.stderr + json.dumps(after)
    assert read(installed / 'hif-release.json')['version'] == next_version
    assert (installed / 'resource/base/pipeline/QAUpdateAdded.json').is_file()
    assert not (installed / 'resource/base/image/qa_obsolete').exists(), 'Empty managed parent dir was not pruned'
    assert not (installed / 'runtimes/win-x64/native/obsolete_driver.dll').exists()
    assert (installed / 'runtimes/win-x64/native/plugins').is_dir(), 'native/plugins/ whitelist dir was removed'
    assert not (installed / 'python/Lib/site-packages/maafw-5.14.2.dist-info').exists(), 'Empty .dist-info was not swept'
    assert (installed / 'python/Lib/site-packages/maafw-5.16.1.dist-info/METADATA').is_file()
    assert (installed / 'data/hif/run_history.jsonl').read_bytes() == history_before
    assert (installed / 'config/hif/qa-personal.json').read_bytes() == personal_before
    assert (installed / 'config/hif/strategy_v2.json').read_bytes() == strategy_before
    assert (installed / 'resource/mfa_layout.json').read_bytes() == layout_before

    # Exercise rollback when the new frontend fails to acknowledge startup.
    rollback_version = _bump_version(next_version)
    candidate_rb = qa_root / 'candidate-rollback'
    shutil.copytree(candidate, candidate_rb)
    write(candidate_rb / 'hif-release.json', {**next_release, 'version': rollback_version})
    write(candidate_rb / 'hif-build-info.json', {**next_info, 'version': rollback_version})
    write(candidate_rb / 'resource/base/pipeline/QARollbackOnly.json', {'QARollbackOnlyNode': {'recognition': 'DirectHit'}})
    sync_interface_version(candidate_rb)
    pkg_rb = _make_package(candidate_rb, rollback_version, qa_root / f'MaaGakumasu-HIF-win-x64-{rollback_version}.zip')

    before_rb = digest_tree(installed / 'resource')
    with patch.object(updater.subprocess, 'run', side_effect=validate_with_real_python):
        prepared_rb = updater.prepare_update(installed, pkg_rb)
    op_rb_path = Path(prepared_rb['operation'])
    stage_rb = op_rb_path.parent
    failed = real_run(
        ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
         str(stage_rb / 'hif_update_runner.ps1'), '-OperationPath', str(op_rb_path),
         '-StartupTimeoutSeconds', '2', '-NoRestart'],
        capture_output=True, text=True, errors='replace', timeout=120,
    )
    after_rb = read(op_rb_path)
    assert failed.returncode != 0 and after_rb['state'] == 'rolled_back', failed.stdout + failed.stderr + json.dumps(after_rb)
    assert read(installed / 'hif-release.json')['version'] == next_version
    assert not (installed / 'resource/base/pipeline/QARollbackOnly.json').exists()
    assert digest_tree(installed / 'resource') == before_rb
    assert (installed / 'runtimes/win-x64/native/plugins').is_dir()
    assert (installed / 'data/hif/run_history.jsonl').read_bytes() == history_before
    assert (installed / 'config/hif/qa-personal.json').read_bytes() == personal_before
    assert (installed / 'config/hif/strategy_v2.json').read_bytes() == strategy_before

    # Verify incompatible layout_version=1 package is rejected before touching installed files.
    bad_candidate = qa_root / 'candidate-v1-legacy'
    shutil.copytree(candidate_rb, bad_candidate)
    legacy_release = {**next_release, 'version': rollback_version, 'layout_version': 1}
    write(bad_candidate / 'hif-release.json', legacy_release)
    write(bad_candidate / 'hif-build-info.json', {**next_info, 'version': rollback_version, 'layout_version': 1})
    pkg_bad = _make_package(bad_candidate, rollback_version, qa_root / f'MaaGakumasu-HIF-win-x64-{rollback_version}-bad.zip')
    pkg_bad_named = qa_root / 'bad-pkg' / f'MaaGakumasu-HIF-win-x64-{rollback_version}.zip'
    pkg_bad_named.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(pkg_bad), str(pkg_bad_named))
    pkg_bad.with_suffix('.zip.sha256').unlink(missing_ok=True)
    pkg_bad_named.with_suffix('.zip.sha256').write_text(
        f'{hashlib.sha256(pkg_bad_named.read_bytes()).hexdigest()}  {pkg_bad_named.name}\n', encoding='utf-8'
    )
    try:
        updater.prepare_update(installed, pkg_bad_named)
    except ValueError as error:
        assert '布局版本' in str(error), error
    else:
        raise AssertionError('Incompatible layout_version=1 package was accepted')

    result = {
        'single_layer_update': True,
        'empty_dir_and_dist_info_pruned': True,
        'native_plugins_preserved': True,
        'data_dir_preserved': True,
        'strategy_v2_preserved': True,
        'rollback_native': True,
        'incompatible_rejected': True,
    }
    write(ROOT / 'debug/update-qa-result.json', result)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
