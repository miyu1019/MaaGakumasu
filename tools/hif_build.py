"""Build the single-layer Windows x64 HIF release from pinned public inputs."""
import os
import sys
import json
import time
import shutil
import hashlib
import zipfile
import argparse
import subprocess
import urllib.request
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from hif_app import extract_package, https_context, initialize_defaults, python_executable, read, sync_interface_version, write  # noqa: E402

LOCK = read(ROOT / 'hif-release.json')
BUILD = ROOT / 'build'
PLATFORM = 'win-x64'
FRONTEND = ROOT / 'frontend'

RUNTIME_TOOLS = (
    'agent_entry.py', 'convert_legacy_config.py', 'hif_app.py', 'hif_update.py', 'validate.py',
    'clear_logs.ps1', 'export_settings.ps1', 'import_settings.ps1', 'hif_update_runner.ps1',
)
ROOT_FILES = (
    'README.md', 'LICENSE', 'logo.ico', 'hif-release.json', 'requirements-hif.txt',
    'clear_logs_清除日志.bat', 'convert_legacy_config_转换旧版配置.bat',
    'export_settings_导出设置.bat', 'import_settings_导入设置.bat', 'recover_update_恢复更新.bat',
)
FORBIDDEN_EXTENSION_ENTRIES = ('resource', 'tasks', 'lang', 'resource-variants.json')
LEGACY_DEFAULT_FILES = ('cards_priority.json', 'hif_drink_profiles.json', 'hif_custom_card_selection.json')


def run(command, cwd=ROOT):
    subprocess.run([str(x) for x in command], cwd=cwd, check=True)


def download(name):
    spec = LOCK['downloads'][name]
    extension = '.tar.gz' if name == 'frontend' or spec['url'].endswith('.tar.gz') else '.zip'
    filename = name
    if name == 'framework':
        filename += '-' + LOCK['framework_version']
    path = BUILD / 'downloads' / (filename + extension)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        print('Downloading pinned ' + name, flush=True)
        request = urllib.request.Request(spec['url'], headers={'User-Agent': 'MaaGakumasu-HIF-build'})
        temporary = path.with_suffix(path.suffix + '.tmp')
        with urllib.request.urlopen(request, timeout=90, context=https_context()) as response, temporary.open('wb') as target:
            shutil.copyfileobj(response, target)
        os.replace(temporary, path)
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != spec['sha256']:
        raise ValueError('Pinned ' + name + ' hash mismatch: ' + actual)
    return path


def prepare_frontend():
    for name in ('MFAAvalonia.Desktop/MFAAvalonia.Desktop.csproj', 'LICENSE'):
        if not (FRONTEND / name).is_file():
            raise ValueError('Missing tracked frontend source: ' + name)


def frontend_fingerprint():
    """Identify source changes without including generated build/IDE output."""
    prepare_frontend()
    files = {}
    ignored = {'.git', '.vs', '.idea', '.dotnet', '.dotnet-cli', '.avalonia-build-tasks',
               'bin', 'obj', 'artifacts', 'packages', 'logs', 'config', '__pycache__'}
    for directory, folders, names in os.walk(FRONTEND):
        folders[:] = [name for name in folders if name not in ignored]
        for name in names:
            if name.endswith(('.user', '.log', '.bak', '.pyc')) or name.startswith('.tmp_'):
                continue
            path = Path(directory) / name
            data = path.read_bytes()
            if b'\0' not in data:
                data = data.replace(b'\r\n', b'\n')
            files[path.relative_to(FRONTEND).as_posix()] = hashlib.sha256(data).hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


PUBLISH_ARGS = ['-c', 'Release', '-r', PLATFORM, '--self-contained', 'false', '--disable-build-servers', '-m:1',
                '-p:UseSharedCompilation=false', '-p:NuGetAudit=false', '-p:RestoreIgnoreFailedSources=true', '--nologo', '-v:quiet']


def frontend_publish_identity():
    """前台源码指纹、SDK 版本与发布参数都相同时，发布结果相同，可直接复用。"""
    sdk = subprocess.check_output(['dotnet', '--version'], text=True, env={**os.environ, 'DOTNET_NOLOGO': '1'}).strip().splitlines()[-1]
    return {'frontend_source_sha256': frontend_fingerprint(), 'sdk': sdk, 'publish_args': PUBLISH_ARGS}


def frontend_build():
    prepare_frontend()
    output = BUILD / 'frontend-publish'
    marker = BUILD / 'frontend-publish.json'
    identity = frontend_publish_identity()
    reuse = output.is_dir() and marker.is_file() and read(marker) == identity
    if reuse:
        print('Reusing frontend publish (source and SDK ' + identity['sdk'] + ' unchanged)', flush=True)
    else:
        # dotnet publish 不删除输出目录里的旧文件；从空目录发布，避免旧发布的残留被当作前台打进运行包。
        marker.unlink(missing_ok=True)
        if output.exists():
            shutil.rmtree(output)
        run(['dotnet', 'publish', FRONTEND / 'MFAAvalonia.Desktop/MFAAvalonia.Desktop.csproj', '-o', output, *PUBLISH_ARGS])
    # ADB 控制器只用 libs/MaaAgentBinary；根目录副本会被前台启动时删除，不应进入运行包和文件清单。
    if (output / 'MaaAgentBinary').exists():
        raise ValueError('前台发布目录根下出现 MaaAgentBinary/：frontend 中引用 Maa.AgentBinary 的项目须设置 '
                         'MaaAgentBinaryPath 为 libs/MaaAgentBinary。')
    # 通过检查后才标记可复用。
    if not reuse:
        write(marker, identity)
    return output


def local_build_identity():
    """本地同步使用本次检出的提交作为更新基准，单独标记尚未提交的工作区改动。"""
    git = ['git', '--no-optional-locks', '-C', str(ROOT)]
    commit = subprocess.check_output([*git, 'rev-parse', '--verify', 'HEAD'], text=True).strip()
    branch = subprocess.check_output([*git, 'branch', '--show-current'], encoding='utf-8').strip()
    stable = branch == 'hif-independent' or (not branch and bool(subprocess.check_output(
        [*git, 'tag', '--points-at', commit, '--list', LOCK['version']])))
    dirty = bool(subprocess.check_output([*git, 'status', '--porcelain=v1', '--untracked-files=normal']))
    return {'build_channel': 'stable' if stable else 'autobuild', 'source_commit': commit, 'source_dirty': dirty,
            'built_at': datetime.now().astimezone().isoformat(sep=' ', timespec='seconds')}


def assert_single_layer_source(root=ROOT):
    root = Path(root)
    for name in FORBIDDEN_EXTENSION_ENTRIES:
        if (root / 'extensions/hif' / name).exists():
            raise ValueError('单层布局下不允许残留旧双层路径：extensions/hif/' + name)
    if (root / 'assets/data').exists():
        raise ValueError('单层布局下不允许保留 assets/data')
    if (root / 'assets/resource/zh_CN').exists():
        raise ValueError('单层布局下不允许保留 assets/resource/zh_CN')
    if (root / 'assets/resource/base/model/detect/choose.onnx').exists():
        raise ValueError('单层布局下不允许保留未使用的 choose.onnx')
    if not (root / 'assets/tasks/produce_hif.json').is_file():
        raise ValueError('缺少单层任务文件：assets/tasks/produce_hif.json')
    if not (root / 'extensions/hif/defaults/strategy_v2.json').is_file():
        raise ValueError('缺少 Schema v2 默认策略模板：extensions/hif/defaults/strategy_v2.json')
    for legacy in LEGACY_DEFAULT_FILES:
        if (root / 'extensions/hif/defaults' / legacy).exists():
            raise ValueError('不允许残留已废弃的 v1 默认模板：extensions/hif/defaults/' + legacy)


def replace_native_dlls(native, bin_dir):
    """Clear stale native DLLs before copying pinned engine DLLs, preserving native/plugins/."""
    native = Path(native)
    native.mkdir(parents=True, exist_ok=True)
    for stale in native.glob('*.dll'):
        stale.unlink()
    (native / 'plugins').mkdir(exist_ok=True)
    for path in Path(bin_dir).glob('*.dll'):
        shutil.copy2(path, native / path.name)


def stage(output, frontend, identity=None):
    destination = Path(output).resolve()
    if destination.exists():
        raise ValueError('Refusing to overwrite an existing runtime directory: ' + str(destination))
    assert_single_layer_source(ROOT)
    output = BUILD / ('stage-' + str(time.time_ns()))
    output.mkdir(parents=True)
    shutil.copytree(frontend, output, dirs_exist_ok=True, ignore=shutil.ignore_patterns('*.pdb', '*.log'))
    os.replace(output / 'MFAAvalonia.exe', output / 'MaaGakumasu.exe')
    # Replace NuGet-bundled native DLLs with the pinned MaaFramework engine; clear stale DLLs first
    # (e.g. extra DLLs from a newer NuGet binding) while always keeping the plugins/ directory intact.
    framework = BUILD / ('framework-' + LOCK['framework_version'])
    if not framework.exists():
        framework.mkdir()
        extract_package(download('framework'), framework)
    bin_dir = next(p.parent for p in framework.rglob('MaaFramework.dll'))
    replace_native_dlls(output / 'runtimes' / PLATFORM / 'native', bin_dir)
    agent_binary = next(p for p in framework.rglob('MaaAgentBinary') if p.is_dir())
    shutil.copytree(agent_binary, output / 'libs/MaaAgentBinary', dirs_exist_ok=True)
    (output / 'licenses').mkdir(exist_ok=True)
    shutil.copy2(framework / 'LICENSE.md', output / 'licenses/MaaFramework.LICENSE.md')
    shutil.copy2(FRONTEND / 'LICENSE', output / 'licenses/MFAAvalonia.LICENSE')
    # Do not ship a second older engine that a loader might find first.
    for path in (output / 'libs').glob('Maa*.dll'):
        replacement = bin_dir / path.name
        if replacement.exists():
            shutil.copy2(replacement, path)

    python = output / 'python'
    python.mkdir()
    extract_package(download('python'), python)
    (python / 'python312._pth').write_text('python312.zip\n.\nLib/site-packages\nimport site\n', encoding='utf-8')
    run([sys.executable, '-m', 'pip', 'install', '--only-binary=:all:', '--no-compile',
         '--python-version', LOCK['python_version'], '--platform', 'win_amd64',
         '--implementation', 'cp', '--abi', 'cp' + ''.join(LOCK['python_version'].split('.')[:2]),
         '--target', python / 'Lib/site-packages', '-r', ROOT / 'requirements-hif.txt'])

    def ignore_extensions(directory, names):
        ignored = {'__pycache__', 'debug'} | {name for name in names if name.endswith(('.pyc', '.log'))}
        rel = Path(directory).resolve().relative_to((ROOT / 'extensions').resolve()).as_posix()
        if rel == 'hif':
            ignored |= {'first-run', 'namespace.json'}
        return ignored

    # Single-layer copy: assets/* directly at runtime root, agent/ at agent/, extensions/hif/ without removed layers.
    shutil.copytree(ROOT / 'assets', output, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(ROOT / 'agent', output / 'agent', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(ROOT / 'extensions', output / 'extensions', ignore=ignore_extensions)
    (output / 'tools').mkdir(exist_ok=True)
    for name in RUNTIME_TOOLS:
        shutil.copy2(ROOT / 'tools' / name, output / 'tools' / name)
    for name in ROOT_FILES:
        shutil.copy2(ROOT / name, output / name)
    shutil.copytree(ROOT / 'docs', output / 'docs', dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('node_modules', '.temp', '__pycache__'))
    (output / 'data').mkdir(exist_ok=True)
    (output / 'debug').mkdir(exist_ok=True)
    (output / 'temp').mkdir(exist_ok=True)
    # Only a fresh runtime receives the public UI/instance/layout templates. Updates keep config/ and mfa_layout.json intact.
    for directory in ('config', 'resource'):
        shutil.copytree(ROOT / 'extensions/hif/first-run' / directory, output / directory, dirs_exist_ok=True)
    initialize_defaults(output)
    info = {key: LOCK[key] for key in
            ('version', 'layout_version', 'frontend_commit', 'frontend_version', 'framework_version', 'python_version')}
    info.update(platform=PLATFORM, frontend_source_sha256=frontend_fingerprint())
    info.update(identity or {})
    write(output / 'hif-build-info.json', info)
    sync_interface_version(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(output, destination)
    return destination


def package(output, archive_path=None):
    output = Path(output).resolve()
    from hif_update import package_manifest
    manifest = package_manifest(output, LOCK['version'])
    path = Path(archive_path).resolve() if archive_path else ROOT / 'dist' / ('MaaGakumasu-HIF-' + PLATFORM + '-' + LOCK['version'] + '.zip')
    path.parent.mkdir(parents=True, exist_ok=True)
    included_names = set(manifest['files']) | set(manifest['defaults']) | {'hif-package-manifest.json'}

    def included(item):
        relative = item.relative_to(output)
        if relative.as_posix() not in included_names:
            return False
        return (relative.parts[0] not in ('data', 'debug', 'logs', 'temp', 'backup', 'tests', 'upstream')
                and '__pycache__' not in relative.parts and item.suffix.lower() not in ('.pdb', '.log', '.pyc', '.bak')
                and relative.as_posix() != 'config/maa_option.json')

    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        # Native plugin discovery requires an existing plugins/ directory, and data/ is reserved for user runtime data.
        archive.writestr('MaaGakumasu-HIF/runtimes/win-x64/native/plugins/', '')
        archive.writestr('MaaGakumasu-HIF/data/', '')
        for item in sorted(output.rglob('*')):
            if item.is_file() and included(item):
                archive.write(item, 'MaaGakumasu-HIF/' + item.relative_to(output).as_posix())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    Path(str(path) + '.sha256').write_text(digest + '  ' + path.name + '\n', encoding='utf-8')
    print('PACKAGED ' + str(path), flush=True)
    return path


def main():
    global BUILD
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['frontend', 'build', 'package'])
    parser.add_argument('--output')
    parser.add_argument('--build-dir', type=Path, default=BUILD)
    parser.add_argument('--local-sync', action='store_true', help='构建本地同步包时记录当前提交和工作区状态')
    parser.add_argument('--archive', type=Path, help='打包到指定的 ZIP 路径')
    args = parser.parse_args()
    BUILD = args.build_dir.resolve()
    args.output = args.output or str(BUILD / 'MaaGakumasu-HIF')
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / 'temp').mkdir(exist_ok=True)
    os.environ['TEMP'] = os.environ['TMP'] = str(BUILD / 'temp')
    os.environ['DOTNET_CLI_HOME'] = str(BUILD / 'dotnet')
    os.environ['DOTNET_CLI_TELEMETRY_OPTOUT'] = '1'
    if args.command == 'frontend':
        frontend_build()
    elif args.command == 'build':
        identity = local_build_identity() if args.local_sync else None
        output = stage(args.output, frontend_build(), identity)
        run([python_executable(output), output / 'tools/validate.py', '--native'], output)
    else:
        package(args.output, args.archive)


if __name__ == '__main__':
    main()
