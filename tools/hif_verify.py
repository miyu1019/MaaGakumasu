"""Verify a built single-layer runtime using fixtures; never run the game or touch user installs."""
import os
import sys
import json
import shutil
import hashlib
import argparse
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from hif_app import digest_tree, python_executable, read, write  # noqa: E402
from hif_build import frontend_fingerprint  # noqa: E402
from hif_update import LAYOUT_VERSION  # noqa: E402


def run(command, cwd=ROOT, env=None):
    subprocess.run([str(x) for x in command], cwd=cwd, check=True, env=env)


# 耗时长的测试模块先启动；同一组在一个进程里依次运行：两个更新测试都会改动运行目录的 temp/，
# 完整包更新测试会在运行目录下临时运行一个名为 MaaGakumasu.exe 的进程，导出设置检测到它会拒绝导出。
SLOW_TEST_GROUPS = [
    ('test_full_update.py', 'test_fork_update.py', 'test_export_settings.py'),
    ('test_hif_keep_drink.py',),
    ('test_clear_logs.py',),
    ('test_hif_behavior.py',),
]
RUN_TEST_FILES = (
    'import sys, unittest; sys.path.insert(0, "."); suite = unittest.TestSuite('
    'unittest.defaultTestLoader.discover("tests", pattern=name) for name in sys.argv[1:]); '
    'sys.exit(not unittest.TextTestRunner(verbosity=0).run(suite).wasSuccessful())'
)

PANEL_QA_MODES = (
    'build-version', 'first-run', 'panels', 'sequences', 'priority-share', 'custom-counts', 'drink-limits',
    'panel-help', 'strategy-page', 'default-strategy-diff', 'running-strategy-edit', 'legacy-v1-archive',
    'hud-failsafe', 'custom-rules-ui', 'cross-lang-vectors', 'history-view',
    'dashboard-maximize', 'task-description', 'task-list-layout', 'produce-count',
    'instance-layout', 'live-view-off', 'keep-alive-page',
)
PANEL_QA_AGENT_MODES = ('agent-cleanup', 'agent-demand', 'repair', 'full-update-policy', 'swap-out-options')


def run_python_tests(python, fixture, workers=4):
    """按模块分进程并行运行 tests/，任一组失败即报错并输出该组日志。"""
    from concurrent.futures import ThreadPoolExecutor
    grouped = {name for group in SLOW_TEST_GROUPS for name in group}
    groups = list(SLOW_TEST_GROUPS) + [(p.name,) for p in sorted((fixture / 'tests').glob('test_*.py')) if p.name not in grouped]
    missing = [name for group in SLOW_TEST_GROUPS for name in group if not (fixture / 'tests' / name).is_file()]
    assert not missing, '测试分组里的模块不存在：' + '、'.join(missing)

    def execute(group):
        return group, subprocess.run([str(python), '-c', RUN_TEST_FILES, *group], cwd=fixture, capture_output=True,
                                     text=True, encoding='utf-8', errors='replace', env={**os.environ, 'PYTHONUTF8': '1'})

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(execute, groups))
    ran = 0
    failed = []
    for group, result in results:
        for line in result.stderr.splitlines():
            if line.startswith('Ran ') and ' test' in line:
                ran += int(line.split()[1])
        if result.returncode:
            failed.append(group)
            print(result.stdout + result.stderr, flush=True)
    print(f'Python tests: {ran} tests in {len(groups)} processes', flush=True)
    if failed:
        raise SystemExit('Python 测试失败：' + '、'.join(name for group in failed for name in group))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--runtime', default=str(ROOT / 'build/MaaGakumasu-HIF'))
    parser.add_argument('--fixture', default=str(ROOT / 'build/verification-runtime'))
    parser.add_argument('--frontend-publish', type=Path, default=None)
    args = parser.parse_args()
    runtime = Path(args.runtime).resolve()
    release = read(runtime / 'hif-release.json')
    info = read(runtime / 'hif-build-info.json')
    assert info.get('frontend_source_sha256') == frontend_fingerprint(), \
        'Runtime frontend source identity differs from repository source'
    assert release.get('layout_version') == LAYOUT_VERSION and info.get('layout_version') == LAYOUT_VERSION, \
        'Runtime layout_version must be 2'
    assert 'upstream_commit' not in release and 'upstream_commit' not in info, \
        'Runtime metadata must not contain upstream_commit'
    assert not (runtime / 'upstream').exists() and not (runtime / 'upstream-provenance.json').exists(), \
        'Single-layer runtime must not contain upstream/ or upstream-provenance.json'
    assert not (runtime / 'resource/zh_CN').exists(), 'Single-layer runtime must not contain resource/zh_CN'
    assert not (runtime / 'resource/base/model/detect/choose.onnx').exists(), 'choose.onnx must not be packaged'
    assert not (runtime / 'logo.png').exists(), 'logo.png must not be packaged in runtime root'
    assert not (runtime / 'extensions/hif/first-run').exists(), 'extensions/hif/first-run must not be packaged'
    assert not (runtime / 'extensions/hif/namespace.json').exists(), 'extensions/hif/namespace.json must not be packaged'
    assert not (runtime / 'tools/run_hif_smoke.py').exists(), 'run_hif_smoke.py must not be packaged'
    assert not (runtime / 'tools/run_full_update_smoke.py').exists(), 'run_full_update_smoke.py must not be packaged'
    assert not (runtime / 'tools/verify_updates.py').exists(), 'verify_updates.py must not be packaged'
    assert (runtime / 'runtimes/win-x64/native/plugins').is_dir(), 'runtimes/win-x64/native/plugins/ must exist'
    assert (runtime / 'data').is_dir(), 'data/ must exist'
    assert (runtime / 'config/hif/strategy_v2.json').is_file(), 'config/hif/strategy_v2.json must be initialized'
    for legacy in ('cards_priority.json', 'hif_drink_profiles.json', 'hif_custom_card_selection.json'):
        assert not (runtime / 'config/hif' / legacy).exists(), 'legacy v1 default must not be packaged: ' + legacy

    tracked = ('agent', 'extensions', 'config', 'resource', 'tasks', 'lang', 'python', 'libs', 'runtimes')
    before = {name: digest_tree(runtime / name) for name in tracked}
    fixture = Path(args.fixture).resolve()
    if not fixture.is_relative_to(ROOT / 'build'):
        raise SystemExit('Verification fixture must stay inside this repository build directory.')
    if fixture.exists():
        raise SystemExit('Verification fixture already exists; preserve it and use a fresh build for the next run.')
    fixture.mkdir()
    for name in ('agent', 'extensions', 'config', 'resource', 'tasks', 'lang', 'data', 'python', 'libs', 'runtimes', 'tools'):
        if (runtime / name).is_dir():
            shutil.copytree(runtime / name, fixture / name, ignore=shutil.ignore_patterns('__pycache__'))
    for name in ('interface.json', 'hif-release.json', 'hif-build-info.json', 'MFAAvalonia.runtimeconfig.json',
                 'requirements-hif.txt', 'README.md', 'clear_logs_清除日志.bat',
                 'convert_legacy_config_转换旧版配置.bat', 'export_settings_导出设置.bat',
                 'import_settings_导入设置.bat', 'recover_update_恢复更新.bat'):
        shutil.copy2(runtime / name, fixture / name)
    shutil.copytree(runtime / 'docs', fixture / 'docs')
    (fixture / 'temp').mkdir()
    (fixture / 'debug').mkdir()
    (fixture / 'build').mkdir()
    shutil.copytree(ROOT / 'tests', fixture / 'tests', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(ROOT / 'extensions/hif/first-run', fixture / 'extensions/hif/first-run',
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(ROOT / 'frontend', fixture / 'frontend',
                    ignore=shutil.ignore_patterns('bin', 'obj', '.avalonia-build-tasks', '__pycache__'))
    for name in ('hif_audit.py', 'hif_build.py', 'hif_local_control.py', 'hif_vision_bench.py',
                 'verify_updates.py', 'run_full_update_smoke.py',
                 'sync_runtime_prepare.py', 'run_sync_installer.py', 'sync_runtime.ps1',
                 'sync_hif_customization_catalog.py', 'sync_hif_catalog.py'):
        shutil.copy2(ROOT / 'tools' / name, fixture / 'tools' / name)
    shutil.copy2(ROOT / 'sync_runtime_同步运行包.bat', fixture)
    python = python_executable(fixture)
    run([python, fixture / 'tools/validate.py', '--native'], fixture)
    run_python_tests(python, fixture)
    run([python, ROOT / 'tools/verify_hif_completion.py', '--root', fixture], fixture)
    run([python, fixture / 'tools/verify_updates.py'], fixture)
    env = os.environ.copy()
    env['TEMP'] = env['TMP'] = str(ROOT / 'build/temp')
    env['DOTNET_CLI_HOME'] = str(ROOT / 'build/dotnet')
    env['DOTNET_CLI_TELEMETRY_OPTOUT'] = '1'
    project = ROOT / 'tools/PanelQa/PanelQa.csproj'
    run(['dotnet', 'build', project, '--disable-build-servers', '-m:1', '-p:UseSharedCompilation=false',
         '-p:NuGetAudit=false', '-p:RuntimeRoot=' + str(runtime), '--nologo', '-v:quiet'], env=env)
    assembly = ROOT / 'tools/PanelQa/bin/Debug/net10.0/PanelQa.dll'
    run(['dotnet', assembly, fixture, '--modes', ','.join(PANEL_QA_MODES)])
    run(['dotnet', assembly, fixture, '--modes', ','.join(PANEL_QA_AGENT_MODES)], env=env)
    assert before == {name: digest_tree(runtime / name) for name in before}, 'Verification modified packaged settings'
    run(['git', 'diff', '--check'])
    frontend_publish = args.frontend_publish or ROOT / 'build/frontend-publish'
    frontend_dll = frontend_publish / 'libs/MFAAvalonia.Core.dll'
    installed_dll = runtime / 'libs/MFAAvalonia.Core.dll'
    assert frontend_dll.read_bytes() == installed_dll.read_bytes()
    result = {
        'frontend_source_identity': True,
        'single_layer_layout': True,
        'layout_version': LAYOUT_VERSION,
        'native_layers': True,
        'python_tests': True,
        'five_panels_save_reopen': True,
        'native_play_sequences_and_save_reopen': True,
        'native_drink_limits_and_panel_help': True,
        'native_strategy_page': True,
        'native_legacy_v1_archive_banner': True,
        'native_hud_failsafe': True,
        'native_history_view': True,
        'panel_qa_modes_count': len(PANEL_QA_MODES) + len(PANEL_QA_AGENT_MODES),
        'native_task_description_settings': True,
        'native_produce_count_control': True,
        'native_task_list_small_window_layout': True,
        'native_instance_layouts_and_global_panel_switches': True,
        'native_agent_cleanup': True,
        'agent_demand_loading': True,
        'native_finite_count_completion': True,
        'native_first_run_instance_options_layout': True,
        'native_full_update_policy': True,
        'single_layer_update_and_rollback': read(fixture / 'debug/update-qa-result.json'),
        'packaged_user_settings_unchanged': True,
        'frontend_sha256': hashlib.sha256(installed_dll.read_bytes()).hexdigest(),
        'new_build_game_test': False,
        'remote_uploaded': False,
    }
    write(ROOT / 'build/verification-result.json', result)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
