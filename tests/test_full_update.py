import io
import os
import sys
import json
import time
import uuid
import errno
import shutil
import hashlib
import zipfile
import tempfile
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import hif_update as updater  # noqa: E402
import sync_runtime_prepare as sync  # noqa: E402
from hif_app import digest_tree, write  # noqa: E402


@unittest.skipUnless(os.name == 'nt', 'Full-package installation is Windows x64 only')
class FullUpdateTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'build').mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=ROOT / 'build')
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.root = self.base / '旧版 with spaces [2] !'
        self.root.mkdir()
        self.current = {
            'version': 'v261008.2', 'repository': updater.REPOSITORY, 'layout_version': updater.LAYOUT_VERSION,
            **{k: 'old' for k in updater.COMPONENTS},
        }
        self.incoming = {
            **self.current, 'version': 'v261009.1',
            **{k: 'new' for k in updater.COMPONENTS},
        }
        write(self.root / 'hif-release.json', self.current)
        write(self.root / 'config/config.json', {'theme': 'personal'})
        write(self.root / 'config/hif/strategy_v2.json', {'schema_version': 2, 'professions': {'集中': {'custom': 'user'}}})
        write(self.root / 'appsettings.json', {'Instances.List': 'personal', 'Timer.Timer1.Schedule': 'daily'})
        write(self.root / 'resource/mfa_layout.json', {'layout': 'personal'})
        (self.root / 'data/hif').mkdir(parents=True, exist_ok=True)
        (self.root / 'data/hif/run_history.jsonl').write_text('{"run": 1}\n', encoding='utf-8')
        (self.root / 'runtimes/win-x64/native/plugins').mkdir(parents=True, exist_ok=True)
        for name in ('hif_update_runner.ps1', 'export_settings.ps1', 'import_settings.ps1'):
            (self.root / 'tools').mkdir(exist_ok=True)
            shutil.copy2(ROOT / 'tools' / name, self.root / 'tools' / name)
        self.candidate = self.base / 'candidate'
        self.candidate.mkdir()
        for name in ('MaaGakumasu.exe', 'python/python.exe', 'tools/validate.py', 'interface.json',
                     'tasks/produce_hif.json', 'resource/base/pipeline/HIF.json'):
            path = self.candidate / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'new program')
        for name in ('hif_update_runner.ps1', 'export_settings.ps1', 'import_settings.ps1'):
            shutil.copy2(ROOT / 'tools' / name, self.candidate / 'tools' / name)
        write(self.candidate / 'hif-release.json', self.incoming)
        write(self.candidate / 'hif-build-info.json', self.incoming)
        write(self.candidate / 'MFAAvalonia.runtimeconfig.json',
              {'runtimeOptions': {'framework': {'name': 'Microsoft.NETCore.App', 'version': '10.0.0'}}})
        write(self.candidate / 'config/config.json', {'theme': 'public'})
        write(self.candidate / 'config/hif/strategy_v2.json', {'schema_version': 2, 'professions': {'集中': {'custom': 'default'}}})
        write(self.candidate / 'config/new-feature.json', {'new': True})
        updater.package_manifest(self.candidate, self.incoming['version'])

    def package(self):
        path = self.base / ('MaaGakumasu-HIF-win-x64-' + self.incoming['version'] + '.zip')
        with zipfile.ZipFile(path, 'w') as archive:
            for file in self.candidate.rglob('*'):
                if file.is_file():
                    archive.write(file, 'MaaGakumasu-HIF/' + file.relative_to(self.candidate).as_posix())
        path.with_suffix('.zip.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name)
        return path

    def prepare(self):
        with patch.object(updater, 'runtime_prerequisites'), \
                patch.object(updater.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            return updater.prepare_update(self.root, self.package())

    def test_preparation_accepts_frontend_runtime_changes_and_preserves_personal_bytes(self):
        before = digest_tree(self.root)
        result = self.prepare()
        self.assertEqual(result['state'], 'prepared')
        operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
        self.assertEqual(operation['version'], 'v261009.1')
        self.assertIn('python/python.exe', operation['files'])
        self.assertIn('resource/base/pipeline/HIF.json', operation['files'])
        self.assertIn('tasks/produce_hif.json', operation['files'])
        self.assertIn('config/hif/strategy_v2.json', operation['defaults'])
        self.assertIn('config/new-feature.json', operation['defaults'])
        self.assertNotIn('config/config.json', operation['files'])
        self.assertNotIn('config/hif/strategy_v2.json', operation['files'])
        self.assertNotIn('resource/mfa_layout.json', operation['files'])
        self.assertFalse(any(name.startswith('data/') for name in operation['files']))
        for name, digest in before.items():
            self.assertEqual(hashlib.sha256((self.root / name).read_bytes()).hexdigest(), digest)
        self.assertTrue((Path(operation['stage']) / 'hif_update_runner.ps1').is_file())
        self.assertFalse((self.root / 'backup').exists())

    def test_private_data_and_mfa_layout_excluded_from_managed_while_resource_base_is_managed(self):
        self.assertTrue(updater.managed_file('resource/base/pipeline/HIF.json'))
        self.assertTrue(updater.managed_file('resource/DMM/pipeline/StartUp.json'))
        self.assertTrue(updater.managed_file('tasks/produce_hif.json'))
        self.assertFalse(updater.managed_file('resource/mfa_layout.json'))
        self.assertFalse(updater.managed_file('data/hif/run_history.jsonl'))
        self.assertFalse(updater.managed_file('config/hif/strategy_v2.json'))
        self.assertFalse(updater.managed_file('appsettings.json'))
        write(self.candidate / 'resource/mfa_layout.json', {'layout': 'public'})
        (self.candidate / 'data/hif').mkdir(parents=True, exist_ok=True)
        (self.candidate / 'data/hif/should-not-package.jsonl').write_text('x', encoding='utf-8')
        manifest = updater.package_manifest(self.candidate, self.incoming['version'])
        self.assertIn('resource/base/pipeline/HIF.json', manifest['files'])
        self.assertNotIn('resource/mfa_layout.json', manifest['files'])
        self.assertIn('resource/mfa_layout.json', manifest['defaults'])
        self.assertFalse(any(name.startswith('data/') for name in manifest['files']))
        self.assertFalse(any(name.startswith('data/') for name in manifest['defaults']))

    def test_single_layer_layout_rejects_v1_or_upstream_packages(self):
        # Missing / wrong layout_version is rejected cleanly.
        legacy = {**self.incoming, 'layout_version': 1}
        write(self.candidate / 'hif-release.json', legacy)
        write(self.candidate / 'hif-build-info.json', legacy)
        updater.package_manifest(self.candidate, legacy['version'])
        with self.assertRaisesRegex(ValueError, '布局版本'):
            self.prepare()

        # Package carrying deprecated upstream/ files is rejected even with layout_version=2.
        write(self.candidate / 'hif-release.json', self.incoming)
        write(self.candidate / 'hif-build-info.json', self.incoming)
        write(self.candidate / 'upstream/interface.json', {'interface_version': 2})
        updater.package_manifest(self.candidate, self.incoming['version'])
        with self.assertRaisesRegex(ValueError, 'upstream'):
            self.prepare()

    def test_vc_runtime_prerequisite_detects_missing_atomic_wait_dll(self):
        empty_win = self.base / 'fake-windows'
        (empty_win / 'System32').mkdir(parents=True)
        with patch.dict(os.environ, {'SystemRoot': str(empty_win), 'WINDIR': str(empty_win)}), \
                patch('ctypes.WinDLL', side_effect=OSError('missing dll')):
            with self.assertRaisesRegex(ValueError, r'MSVCP140_ATOMIC_WAIT\.dll.*vc_redist\.x64\.exe'):
                updater.check_vc_runtime(self.candidate)
        (empty_win / 'System32' / updater.REQUIRED_VC_DLL).write_bytes(b'dll')
        with patch.dict(os.environ, {'SystemRoot': str(empty_win), 'WINDIR': str(empty_win)}):
            updater.check_vc_runtime(self.candidate)

    def test_changed_release_requires_another_confirmation_before_downloading(self):
        with patch.object(updater, 'latest_release', return_value={'tag_name': 'v261009.3'}), \
                patch.object(updater.urllib.request, 'urlopen') as fetch:
            with self.assertRaisesRegex(ValueError, '发布版本已变化'):
                updater.prepare_update(self.root, expected_version='v261009.2')
        fetch.assert_not_called()
        self.assertFalse((self.root / 'temp/hif-update-pending.json').exists())

    def test_manifest_rejects_private_paths_duplicates_and_tampering(self):
        path = self.candidate / updater.MANIFEST
        manifest = json.loads(path.read_text(encoding='utf-8'))
        for private_path in ('config/config.json', 'data/hif/run_history.jsonl', 'resource/mfa_layout.json'):
            tampered = json.loads(json.dumps(manifest))
            tampered['files'][private_path] = manifest['defaults']['config/config.json']
            write(path, tampered)
            with self.subTest(private_path=private_path), self.assertRaisesRegex(ValueError, '个人文件'):
                updater.verify_manifest(self.candidate)
        manifest['files']['maaGakumasu.exe'] = manifest['files']['MaaGakumasu.exe']
        write(path, manifest)
        with self.assertRaisesRegex(ValueError, '重复'):
            updater.verify_manifest(self.candidate)
        manifest['files'].pop('maaGakumasu.exe')
        write(path, manifest)
        (self.candidate / 'MaaGakumasu.exe').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '校验失败'):
            updater.verify_manifest(self.candidate)

    def test_bad_checksum_unlisted_file_and_insufficient_space_abort_before_backup(self):
        package = self.package()
        package.with_suffix('.zip.sha256').write_text('0' * 64 + '  ' + package.name)
        with self.assertRaisesRegex(ValueError, '校验失败'):
            updater.prepare_update(self.root, package)
        (self.candidate / 'secret.txt').write_bytes(b'not in manifest')
        with self.assertRaisesRegex(ValueError, '清单外'):
            updater.prepare_update(self.root, self.package())
        (self.candidate / 'secret.txt').unlink()
        with patch.object(updater.shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(1, 1, 0)):
            with self.assertRaisesRegex(ValueError, '磁盘空间不足'):
                updater.prepare_update(self.root, self.package())
        self.assertFalse((self.root / 'backup').exists())

    def test_autobuild_channel_prepares_autobuild_package_by_source_commit(self):
        commit = 'e' * 40
        write(self.candidate / 'hif-build-info.json', {**self.incoming, 'build_channel': 'autobuild', 'source_commit': commit})
        updater.package_manifest(self.candidate, self.incoming['version'])
        built = self.package()
        package = built.with_name('MaaGakumasu-HIF-win-x64-autobuild.zip')
        built.rename(package)
        checksum = hashlib.sha256(package.read_bytes()).hexdigest() + '  ' + package.name
        release = {'tag_name': 'autobuild', 'version': self.incoming['version'], 'commit': commit, 'body': '- 测试版说明',
                   'assets': [{'name': n, 'browser_download_url': 'https://example.invalid/' + n} for n in (package.name, package.name + '.sha256')]}
        payloads = {package.name: package.read_bytes(), package.name + '.sha256': checksum.encode('utf-8')}

        def response(request, **kwargs):
            stream = io.BytesIO(payloads[request.full_url.rsplit('/', 1)[-1]])
            stream.headers = {}
            return stream
        identity = self.incoming['version'] + ' · AutoBuild · eeeeeee'
        with patch.object(updater, 'latest_release', return_value=release), patch.object(updater.urllib.request, 'urlopen', side_effect=response), \
                patch.object(updater, 'runtime_prerequisites'), patch.object(updater.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            result = updater.prepare_update(self.root, expected_version=identity, channel='autobuild')
        operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
        self.assertEqual((operation['version'], operation['display_version']), (self.incoming['version'], identity))
        write(self.root / 'hif-build-info.json', {**self.current, 'build_channel': 'autobuild', 'source_commit': commit})
        with patch.object(updater, 'latest_release', return_value=release):
            self.assertTrue(updater.prepare_update(self.root, channel='autobuild')['skipped'])
        (self.root / 'hif-build-info.json').unlink()
        with patch.object(updater, 'latest_release', return_value={**release, 'commit': 'f' * 40}), \
                patch.object(updater.urllib.request, 'urlopen', side_effect=response):
            with self.assertRaisesRegex(ValueError, '源码提交不一致'):
                updater.prepare_update(self.root, channel='autobuild')

    def test_local_autobuild_package_and_reinstall_compare_the_source_commit(self):
        commit = 'e' * 40
        same = {**self.incoming, 'version': self.current['version']}
        write(self.candidate / 'hif-release.json', same)
        write(self.candidate / 'hif-build-info.json', {**same, 'build_channel': 'autobuild', 'source_commit': commit})
        updater.package_manifest(self.candidate, same['version'])
        package = self.package().rename(self.base / updater.AUTOBUILD_PACKAGE)
        package.with_suffix('.zip.sha256').write_text(hashlib.sha256(package.read_bytes()).hexdigest() + '  ' + package.name)

        def prepare(**options):
            with patch.object(updater, 'runtime_prerequisites'), \
                    patch.object(updater.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
                return updater.prepare_update(self.root, package, **options)
        operation = json.loads(Path(prepare()['operation']).read_text(encoding='utf-8'))
        self.assertEqual(operation['display_version'], same['version'] + ' · AutoBuild · eeeeeee')
        write(self.root / 'hif-build-info.json', {**self.current, 'build_channel': 'autobuild', 'source_commit': commit})
        self.assertTrue(prepare()['skipped'])
        self.assertEqual(prepare(reinstall=True)['state'], 'prepared')
        package = package.rename(self.base / ('MaaGakumasu-HIF-win-x64-' + same['version'] + '.zip'))
        package.with_suffix('.zip.sha256').write_text(hashlib.sha256(package.read_bytes()).hexdigest() + '  ' + package.name)
        with self.assertRaisesRegex(ValueError, '名称与版本不一致'):
            prepare(reinstall=True)
        package.with_suffix('.zip.sha256').unlink()
        with self.assertRaisesRegex(ValueError, '缺少同名 SHA-256'):
            prepare(reinstall=True)

    def test_local_sync_prepares_this_builds_zip_even_for_the_same_commit(self):
        self.incoming = self.current
        commit = 'e' * 40
        info = {**self.current, 'build_channel': 'autobuild', 'source_commit': commit, 'frontend_source_sha256': 'test'}
        write(self.root / 'hif-build-info.json', info)
        write(self.candidate / 'hif-build-info.json', {**info, 'source_dirty': True})
        write(self.candidate / 'hif-release.json', self.current)
        updater.package_manifest(self.candidate, self.current['version'])
        archive = self.package().rename(self.base / updater.AUTOBUILD_PACKAGE)
        checksum = archive.with_suffix('.zip.sha256')
        checksum.write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name, encoding='utf-8')
        with patch.object(sync, 'frontend_fingerprint', return_value='test'), patch.object(updater, 'runtime_prerequisites'), \
                patch.object(updater.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            result = sync.prepare_sync(self.candidate, self.root, archive)
            operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
            prepared = Path(operation['candidate'])
            personal_before = json.loads((Path(result['operation']).parent / 'personal-before.json').read_text(encoding='utf-8'))
            self.assertIn('data/hif/run_history.jsonl', personal_before)
            self.assertEqual(operation['download']['mode'], 'full')
            self.assertEqual(operation['display_version'], self.current['version'] + ' · AutoBuild · eeeeeee（含本地修改）')
            self.assertIn('未提交', operation['release_notes'])
            self.assertEqual(updater.installed_identity(prepared, self.current['version']), operation['display_version'])
            published = {'tag_name': 'autobuild', 'version': self.current['version'], 'commit': commit}
            with patch.object(updater, 'latest_release', return_value=published):
                self.assertFalse(updater.check(prepared, 'autobuild')['update_available'])

            (self.candidate / 'extra-card.webp').write_bytes(b'new image')
            updater.package_manifest(self.candidate, self.current['version'])
            with self.assertRaisesRegex(ValueError, '清单与本次构建不一致'):
                sync.prepare_sync(self.candidate, self.root, archive)
            checksum.write_text('0' * 64 + '  ' + archive.name, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'SHA-256 校验失败'):
                sync.prepare_sync(self.candidate, self.root, archive)

    def test_local_sync_release_policy(self):
        newer = {**self.current, 'version': self.incoming['version']}
        sync.check_release(self.current, self.current)
        with self.assertRaisesRegex(ValueError, 'AllowUpgrade'):
            sync.check_release(self.current, newer)
        sync.check_release(self.current, newer, allow_upgrade=True)
        with self.assertRaisesRegex(ValueError, 'AllowReleaseChange'):
            sync.check_release(self.current, self.incoming, allow_upgrade=True)
        sync.check_release(self.current, self.incoming, allow_release_change=True)
        with self.assertRaisesRegex(ValueError, '降级'):
            sync.check_release(self.incoming, self.current, allow_upgrade=True, allow_release_change=True)

    def test_local_sync_batch_propagates_a_failed_preflight(self):
        checkout = self.base / '同步脚本 with spaces'
        (checkout / 'tools').mkdir(parents=True)
        launcher = 'sync_runtime_同步运行包.bat'
        shutil.copy2(ROOT / launcher, checkout)
        shutil.copy2(ROOT / 'tools/sync_runtime.ps1', checkout / 'tools')
        write(checkout / 'hif-release.json', self.current)
        result = subprocess.run([os.environ['ComSpec'], '/d', '/c', launcher], cwd=checkout,
                                input=b'\r\n', capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        log, = (checkout / 'build').glob('sync-*/sync.log')
        self.assertIn('找不到运行包', log.read_text(encoding='utf-8-sig'))

    def test_local_sync_runner_returns_while_the_new_process_is_open(self):
        operation = self.root / 'operation.json'
        write(operation, {})
        (self.root / 'wait.ps1').write_text("""
$deadline = [DateTime]::UtcNow.AddSeconds(30)
while (-not [IO.File]::Exists((Join-Path $PSScriptRoot 'finish')) -and [DateTime]::UtcNow -lt $deadline) { Start-Sleep -Milliseconds 100 }
[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'closed'), 'ok')
""", encoding='utf-8')
        (self.root / 'hif_update_runner.ps1').write_text("""
param([string]$OperationPath)
if ($OperationPath -ne (Join-Path $PSScriptRoot 'operation.json')) { exit 9 }
$start = [Diagnostics.ProcessStartInfo]::new((Join-Path $PSHOME 'powershell.exe'), '-NoProfile -File wait.ps1')
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$null = [Diagnostics.Process]::Start($start)
[Console]::WriteLine('started')
[Console]::Error.WriteLine('diagnostic')
exit 7
""", encoding='utf-8')
        try:
            result = subprocess.run([sys.executable, str(ROOT / 'tools/run_sync_installer.py'), '--powershell', shutil.which('powershell.exe'),
                                     '--operation', str(operation)], capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 7)
            self.assertIn(b'started', (self.root / 'install.stdout.log').read_bytes())
            self.assertIn(b'diagnostic', (self.root / 'install.stderr.log').read_bytes())
            self.assertFalse((self.root / 'closed').exists())
        finally:
            (self.root / 'finish').touch()
            deadline = time.monotonic() + 10
            while not (self.root / 'closed').exists() and time.monotonic() < deadline:
                time.sleep(.1)
            # wait.ps1 writes 'closed' just before process exit; wait briefly for its inherited stderr handle to close.
            stderr_log = self.root / 'install.stderr.log'
            while stderr_log.exists() and time.monotonic() < deadline:
                try:
                    stderr_log.unlink()
                    break
                except PermissionError:
                    time.sleep(.05)
        self.assertTrue((self.root / 'closed').is_file())

    def test_latest_release_and_existing_dependencies(self):
        with patch.object(updater, 'latest_release', return_value={'tag_name': 'v261008.2'}):
            self.assertTrue(updater.prepare_update(self.root)['skipped'])
        with patch.object(updater, 'check_vc_runtime'), \
                patch.object(updater.subprocess, 'check_output', return_value='Microsoft.NETCore.App 10.0.12 [cached]\n'):
            updater.runtime_prerequisites(self.candidate)
        with patch.object(updater, 'check_vc_runtime'), \
                patch.object(updater.subprocess, 'check_output', return_value='Microsoft.NETCore.App 8.0.12 [cached]\n'):
            with self.assertRaisesRegex(ValueError, '请先安装'):
                updater.runtime_prerequisites(self.candidate)

    def test_streamed_download_and_cancellation_preserve_installed_settings(self):
        package = self.package()
        release = {'tag_name': self.incoming['version'], 'assets': [
            {'name': name, 'browser_download_url': 'https://example.invalid/' + name}
            for name in (package.name, package.name + '.sha256')]}
        payloads = {package.name: package.read_bytes(), package.name + '.sha256': package.with_suffix('.zip.sha256').read_bytes()}
        requests = []

        def response(request, **kwargs):
            name = request.full_url.rsplit('/', 1)[-1]
            requests.append(name)
            stream = io.BytesIO(payloads[name])
            stream.headers = {'Content-Length': str(len(payloads[name]))}
            return stream
        with patch.object(updater, 'latest_release', return_value=release), \
                patch.object(updater.urllib.request, 'urlopen', side_effect=response), \
                patch.object(updater, 'runtime_prerequisites'), \
                patch.object(updater.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run_mock:
            result = updater.prepare_update(self.root)
        self.assertEqual(result['state'], 'prepared')
        self.assertEqual(run_mock.call_args.kwargs.get('creationflags'), subprocess.CREATE_NO_WINDOW)
        # 先尝试分段下载；这里的模拟响应不是 206，于是改为下载并校验完整包。
        self.assertEqual(requests, [package.name, package.name, package.name + '.sha256'])
        self.assertEqual(result['download']['mode'], 'full')
        self.assertIn('不支持分段', result['download']['incremental_error'])
        original = (self.root / 'config/config.json').read_bytes()
        (self.root / 'temp/hif-update-pending.json').unlink()
        cancelled_stages = []

        class CancelResponse(io.BytesIO):
            headers = {'Content-Length': '100'}

            def read(inner, size):
                pointer = json.loads((self.root / 'temp/hif-update-pending.json').read_text(encoding='utf-8'))
                stage_dir = Path(pointer['operation']).parent
                cancelled_stages.append(stage_dir)
                (stage_dir / 'cancel').write_bytes(b'cancel')
                return b'partial download'
        with patch.object(updater, 'latest_release', return_value=release), \
                patch.object(updater.urllib.request, 'urlopen', side_effect=lambda *args, **kwargs: CancelResponse(b'partial')):
            with self.assertRaises(InterruptedError):
                updater.prepare_update(self.root)
        self.assertEqual((self.root / 'config/config.json').read_bytes(), original)
        self.assertFalse((self.root / 'backup').exists())
        self.assertFalse((self.root / 'temp/hif-update-pending.json').exists())
        self.assertTrue(cancelled_stages)
        self.assertFalse((cancelled_stages[0] / package.name).exists())

    def test_skipped_preparation_removes_its_extraction_and_preparing_pointer(self):
        self.incoming = {**self.incoming, 'version': self.current['version']}
        write(self.candidate / 'hif-release.json', self.incoming)
        write(self.candidate / 'hif-build-info.json', self.incoming)
        updater.package_manifest(self.candidate, self.incoming['version'])
        self.assertTrue(self.prepare()['skipped'])
        self.assertFalse((self.root / 'temp/hif-update-pending.json').exists())
        stage, = (self.root / 'temp/hif-updates').iterdir()
        self.assertFalse((stage / 'extracted').exists())
        self.assertEqual(json.loads((stage / 'progress.json').read_text(encoding='utf-8'))['state'], 'skipped')

    def test_check_dotnet_prefers_x64_program_files_over_path(self):
        pf64 = self.base / 'ProgramFiles64'
        pf86 = self.base / 'ProgramFiles86'
        dotnet64 = pf64 / 'dotnet/dotnet.exe'
        dotnet86 = pf86 / 'dotnet/dotnet.exe'
        dotnet64.parent.mkdir(parents=True)
        dotnet86.parent.mkdir(parents=True)
        dotnet64.write_bytes(b'x64')
        dotnet86.write_bytes(b'x86')
        with patch.dict(os.environ, {'ProgramFiles': str(pf64), 'ProgramW6432': str(pf64)}), \
                patch.object(updater.shutil, 'which', return_value=str(dotnet86)), \
                patch.object(updater.subprocess, 'check_output', return_value='Microsoft.NETCore.App 10.0.12 [cached]\n') as check_out:
            updater.check_dotnet(self.candidate)
        self.assertEqual(check_out.call_args.args[0][0], str(dotnet64))
        self.assertEqual(check_out.call_args.kwargs.get('creationflags'), subprocess.CREATE_NO_WINDOW)

        dotnet64.unlink()
        with patch.dict(os.environ, {'ProgramFiles': str(pf64), 'ProgramW6432': str(pf64)}), \
                patch.object(updater.shutil, 'which', return_value=str(dotnet86)), \
                patch.object(updater.subprocess, 'check_output', return_value='Microsoft.NETCore.App 10.0.12 [cached]\n') as check_out:
            updater.check_dotnet(self.candidate)
        self.assertEqual(check_out.call_args.args[0][0], str(dotnet86))

    def test_incremental_disk_space_error_aborts_without_full_package_fallback(self):
        package = self.package()
        release = {'tag_name': self.incoming['version'], 'assets': [
            {'name': name, 'browser_download_url': 'https://example.invalid/' + name}
            for name in (package.name, package.name + '.sha256')]}
        for exc in (updater.DiskSpaceError('磁盘空间不足，当前程序未退出。'), OSError(errno.ENOSPC, 'No space left on device')):
            with self.subTest(exc=type(exc).__name__), \
                    patch.object(updater, 'latest_release', return_value=release), \
                    patch.object(updater, 'incremental_candidate', side_effect=exc), \
                    patch.object(updater, 'open_url') as fetch_mock:
                with self.assertRaisesRegex(updater.DiskSpaceError, '磁盘空间不足'):
                    updater.prepare_update(self.root)
                fetch_mock.assert_not_called()
                self.assertFalse((self.root / 'temp/hif-update-pending.json').exists())

    def test_prepare_update_preserves_existing_valid_prepared_and_installing_pointers(self):
        first = self.prepare()
        pointer_path = self.root / 'temp/hif-update-pending.json'
        first_pointer = json.loads(pointer_path.read_text(encoding='utf-8'))
        self.assertEqual(first_pointer, {'operation': first['operation'], 'state': 'prepared'})

        # Failed / skipped preparation must not overwrite or remove an existing valid prepared pointer.
        bad_package = self.package()
        bad_package.with_suffix('.zip.sha256').write_text('0' * 64 + '  ' + bad_package.name)
        with self.assertRaisesRegex(ValueError, '校验失败'):
            updater.prepare_update(self.root, bad_package)
        self.assertEqual(json.loads(pointer_path.read_text(encoding='utf-8')), first_pointer)

        # An active installing pointer must never be overwritten even if another prepare_update succeeds.
        op = json.loads(Path(first['operation']).read_text(encoding='utf-8'))
        op['state'] = 'installing'
        write(Path(first['operation']), op)
        installing_pointer = {'operation': first['operation'], 'state': 'installing'}
        write(pointer_path, installing_pointer)
        second = self.prepare()
        self.assertEqual(second['state'], 'prepared')
        self.assertEqual(json.loads(pointer_path.read_text(encoding='utf-8')), installing_pointer)

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_progress_window_displays_file_counts_and_startup_wait(self):
        # Load only UI functions, without running an installer or showing a desktop window.
        script = r'''
param($Runner)
$ErrorActionPreference = 'Stop'
$text = [System.IO.File]::ReadAllText($Runner)
$start = $text.IndexOf('$ui = $null')
$end = $text.IndexOf('function Commit-File')
if ($start -lt 0 -or $end -le $start) { throw 'Progress UI block not found' }
. ([scriptblock]::Create($text.Substring($start, $end - $start).Replace('$form.Show()', '$form.CreateControl()')))
$ShowProgress = $true
$Recover = $false
$op = [pscustomobject]@{ id = 'a' * 32; from_version = 'v261105.1'; version = 'v261111.1' }
Open-ProgressWindow
try {
    if ($ui.form.ControlBox -or $ui.close.Visible) { throw 'Installer can be closed during replacement' }
    if ($ui.version.Text -notlike '*v261105.1*v261111.1*') { throw 'Version change missing' }
    Show-UpdateProgress replace '正在替换文件' '3 / 10，5 个未变已跳过' 3 10 'frontend/a.dll'
    if ($ui.step -ne 2 -or $ui.percent -ne 59 -or $ui.percentText.Text -ne '59%') { throw "Overall progress wrong: $($ui.step) $($ui.percent)" }
    if ($ui.detail.Text -notlike '*3 / 10*' -or $ui.file.Text -ne 'frontend/a.dll') { throw 'File progress missing' }
    Show-UpdateProgress start '正在启动新版' '文件已替换，等待新版启动确认。'
    if ($ui.step -ne 3 -or $ui.percent -lt 92 -or $ui.percent -ge 100 -or $ui.action.Text -notlike '*启动新版*') { throw 'Startup verification appears complete' }
    Show-UpdateProgress restore '正在还原程序文件' '1 / 4' 1 4 'frontend/a.dll'
    if (-not $ui.failed -or $ui.step -ne 3 -or $ui.percent -ne 25 -or $ui.title.Text -notlike '*恢复*') { throw 'Restore progress missing' }
} finally { $ui.form.Dispose() }

# AutoBuild same base version upgrade / channel switch must not show reinstall wording.
$op = [pscustomobject]@{
    id = 'b' * 32; from_version = 'v261228.1'; from_display_version = 'v261228.1 · AutoBuild · aaaaaaa'
    version = 'v261228.1'; display_version = 'v261228.1 · AutoBuild · bbbbbbb'
    changed_files = 4; unchanged_files = 5; replaced_files = 2; removed_files = 1; added_default_files = 1
}
Open-ProgressWindow
try {
    if ($ui.title.Text -ne '正在更新 HIF') { throw "AutoBuild upgrade mislabeled: $($ui.title.Text)" }
    if ($ui.version.Text -notlike '*aaaaaaa*bbbbbbb*') { throw "AutoBuild display_version missing: $($ui.version.Text)" }
    $summary = Format-UpdateSummary $op
    if ($summary -ne '替换 2 个文件，删除 1 个旧文件，补充 1 个默认文件，5 个未变已跳过。') { throw "Summary wrong: $summary" }
} finally { $ui.form.Dispose() }

$op = [pscustomobject]@{
    id = 'c' * 32; from_version = 'v261228.1'; from_display_version = 'v261228.1 · AutoBuild · aaaaaaa'
    version = 'v261228.1'; display_version = 'v261228.1'
}
Open-ProgressWindow
try {
    if ($ui.title.Text -ne '正在更新 HIF') { throw "Channel switch mislabeled: $($ui.title.Text)" }
} finally { $ui.form.Dispose() }

$op = [pscustomobject]@{
    id = 'd' * 32; from_version = 'v261228.1'; from_display_version = 'v261228.1'
    version = 'v261228.1'; display_version = 'v261228.1'
}
Open-ProgressWindow
try {
    if ($ui.title.Text -ne '正在重新安装 HIF') { throw "Reinstall mislabeled: $($ui.title.Text)" }
} finally { $ui.form.Dispose() }
'''
        check = self.base / 'progress-check.ps1'
        check.write_text(script, encoding='utf-8-sig')
        completed = subprocess.run(['powershell.exe', '-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File',
                                    str(check), str(ROOT / 'tools/hif_update_runner.ps1')],
                                   capture_output=True, text=True, errors='replace', timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_atomic_copy_retries_briefly_locked_target_and_names_file(self):
        # A handle without delete sharing (e.g. antivirus scanning) makes File.Replace fail until it is closed.
        script = r'''
param($Runner, $Directory)
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Commit-File', 'Atomic-Copy')) {
    Invoke-Expression $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true).Extent.Text
}
$source = Join-Path $Directory 'source.txt'; $target = Join-Path $Directory 'target.txt'
[System.IO.File]::WriteAllText($source, 'new'); [System.IO.File]::WriteAllText($target, 'old')
$lock = [System.IO.File]::Open($target, 'Open', 'Read', 'Read')
$timer = [System.Timers.Timer]::new(400); $timer.AutoReset = $false
Register-ObjectEvent $timer Elapsed -MessageData $lock -Action { $Event.MessageData.Dispose() } | Out-Null
$timer.Start()
Atomic-Copy $source $target
if ([System.IO.File]::ReadAllText($target) -ne 'new') { throw 'Transient lock was not retried' }
$lock = [System.IO.File]::Open($target, 'Open', 'Read', 'Read')
try { Atomic-Copy $source $target; throw 'Permanent lock did not fail' }
catch { if ($_.Exception.Message -notlike "*$target*") { throw "File name missing: $($_.Exception.Message)" } }
finally { $lock.Dispose() }
if ([System.IO.File]::ReadAllText($target) -ne 'new' -or @(Get-ChildItem -LiteralPath $Directory -Filter '*.tmp').Count) { throw 'Target damaged or temporary file left' }
'''
        check = self.base / 'atomic-copy-check.ps1'
        check.write_text(script, encoding='utf-8-sig')
        work = self.base / 'atomic-copy'
        work.mkdir()
        completed = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                                    str(check), str(ROOT / 'tools/hif_update_runner.ps1'), str(work)],
                                   capture_output=True, text=True, errors='replace', timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_runner_refuses_tampered_plan_and_candidate_before_backing_up(self):
        result = self.prepare()
        operation_path = Path(result['operation'])
        operation = json.loads(operation_path.read_text(encoding='utf-8'))
        (Path(operation['candidate']) / 'MaaGakumasu.exe').write_bytes(b'tampered')
        command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                   str(Path(operation['stage']) / 'hif_update_runner.ps1'), '-OperationPath', str(operation_path)]
        result = subprocess.run(command, capture_output=True, text=True, errors='replace', timeout=30)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('verification failed', result.stderr)
        self.assertFalse((self.root / 'backup').exists())

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_installer_replaces_only_changed_files_and_prunes_finished_updates_and_empty_dirs(self):
        where = Path(os.environ['SystemRoot']) / 'System32/where.exe'
        for directory in (self.root, self.candidate):
            shutil.copy2(where, directory / 'MaaGakumasu.exe')
        (self.root / 'python').mkdir()
        (self.root / 'python/python.exe').write_bytes(b'new program')
        (self.root / 'tools/validate.py').write_bytes(b'old validator')
        (self.root / 'old-only.txt').write_bytes(b'removed in the new version')
        (self.root / 'resource/base/image/old_group/gone.png').parent.mkdir(parents=True, exist_ok=True)
        (self.root / 'resource/base/image/old_group/gone.png').write_bytes(b'obsolete')
        (self.root / 'runtimes/win-x64/native/obsolete.dll').write_bytes(b'old dll')
        (self.root / 'python/Lib/site-packages/maafw-5.14.2.dist-info').mkdir(parents=True, exist_ok=True)
        (self.root / 'python/Lib/site-packages/maafw-5.16.1.dist-info').mkdir(parents=True, exist_ok=True)
        (self.root / 'python/Lib/site-packages/maafw-5.16.1.dist-info/METADATA').write_text('Version: 5.16.1\n', encoding='utf-8')
        (self.root / 'unlisted-personal-plugin.txt').write_bytes(b'personal plugin')
        updater.package_manifest(self.candidate, self.incoming['version'])
        # The installed manifest is only a list of owned files; hashes come from the installed files themselves.
        owned = ('MaaGakumasu.exe', 'python/python.exe', 'tools/validate.py', 'old-only.txt',
                 'resource/base/image/old_group/gone.png', 'runtimes/win-x64/native/obsolete.dll')
        write(self.root / updater.MANIFEST, {'format': 1, 'version': self.current['version'], 'repository': updater.REPOSITORY,
                                             'files': {name: '0' * 64 for name in owned}, 'defaults': {}})
        stamp = 1_600_000_000
        os.utime(self.root / 'python/python.exe', (stamp, stamp))
        result = self.prepare()
        operation_path = Path(result['operation'])
        operation = json.loads(operation_path.read_text(encoding='utf-8'))
        stage = Path(operation['stage'])
        # A real frontend acknowledges startup; the stand-in executable cannot, so the acknowledgement is written in advance.
        (stage / 'startup.ok').write_text(operation['id'] + ':' + operation['version'], encoding='utf-8')
        updates, backups = self.root / 'temp/hif-updates', self.root / 'backup'

        def earlier_operation(state, age, backup=True):
            identity = uuid.uuid4().hex
            (updates / identity / 'extracted').mkdir(parents=True)
            (updates / identity / 'extracted/leftover.bin').write_bytes(b'x' * 1024)
            if state:
                write(updates / identity / 'operation.json', {'format': 1, 'id': identity, 'state': state})
                os.utime(updates / identity / 'operation.json', (stamp + age, stamp + age))
            if backup:
                (backups / ('hif-update-' + identity) / 'old').mkdir(parents=True)
            return identity
        earlier_operation('complete', 1)
        newer = earlier_operation('complete', 2)
        earlier_operation('rolled_back', 3)
        needs_recovery = earlier_operation('rollback_failed', 4)
        earlier_operation('prepared', 5, backup=False)
        earlier_operation(None, 6, backup=False)
        (backups / ('hif-update-' + uuid.uuid4().hex)).mkdir()
        (backups / 'manual-keep').mkdir()

        completed = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                                    str(stage / 'hif_update_runner.ps1'), '-OperationPath', str(operation_path)],
                                   capture_output=True, text=True, errors='replace', timeout=120)
        after = json.loads(operation_path.read_text(encoding='utf-8-sig'))
        self.assertEqual(after['state'], 'complete', completed.stdout + completed.stderr)
        backup = Path(after['backup'])
        journal = [json.loads(line)['name'] for line in (backup / 'changes.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
        unchanged = ('MaaGakumasu.exe', 'python/python.exe', 'tools/hif_update_runner.ps1', 'tools/export_settings.ps1', 'tools/import_settings.ps1')
        for name in unchanged:
            self.assertNotIn(name, journal)
            self.assertFalse((backup / 'old' / name).exists(), name)
        self.assertEqual(os.stat(self.root / 'python/python.exe').st_mtime, stamp)
        self.assertEqual((after['changed_files'], after['unchanged_files']), (len(journal), 5))
        self.assertEqual(after['replaced_files'] + after['removed_files'] + after['added_default_files'], after['changed_files'])
        self.assertEqual((after['removed_files'], after['added_default_files']), (3, 1))
        self.assertEqual((self.root / 'tools/validate.py').read_bytes(), b'new program')
        self.assertEqual((self.root / 'resource/base/pipeline/HIF.json').read_bytes(), b'new program')
        self.assertEqual((backup / 'old/tools/validate.py').read_bytes(), b'old validator')
        self.assertFalse((self.root / 'old-only.txt').exists())
        self.assertFalse((self.root / 'resource/base/image/old_group').exists())
        self.assertFalse((self.root / 'runtimes/win-x64/native/obsolete.dll').exists())
        self.assertTrue((self.root / 'runtimes/win-x64/native/plugins').is_dir())
        self.assertFalse((self.root / 'python/Lib/site-packages/maafw-5.14.2.dist-info').exists())
        self.assertTrue((self.root / 'python/Lib/site-packages/maafw-5.16.1.dist-info/METADATA').is_file())
        self.assertEqual((self.root / 'data/hif/run_history.jsonl').read_text(encoding='utf-8'), '{"run": 1}\n')
        self.assertEqual(json.loads((self.root / 'resource/mfa_layout.json').read_text(encoding='utf-8-sig')), {'layout': 'personal'})
        self.assertEqual((backup / 'old/old-only.txt').read_bytes(), b'removed in the new version')
        self.assertEqual((self.root / 'unlisted-personal-plugin.txt').read_bytes(), b'personal plugin')
        self.assertEqual(json.loads((self.root / 'config/config.json').read_text(encoding='utf-8-sig')), {'theme': 'personal'})
        self.assertEqual(json.loads((self.root / 'config/hif/strategy_v2.json').read_text(encoding='utf-8-sig')),
                         {'schema_version': 2, 'professions': {'集中': {'custom': 'user'}}})
        self.assertTrue((self.root / 'config/new-feature.json').is_file())
        # Updates that may need recovery and the newest completed one stay; the rest, with their downloads, are removed.
        self.assertEqual({p.name for p in updates.iterdir()}, {operation['id'], newer, needs_recovery})
        self.assertEqual({p.name for p in backups.iterdir() if p.is_dir()},
                         {'hif-update-' + i for i in (operation['id'], newer, needs_recovery)} | {'manual-keep'})
        self.assertEqual(after['cleaned_operations'], 7)
        self.assertFalse((self.root / 'temp/hif-update-pending.json').exists())

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_installation_aborted_before_changes_reopens_the_old_frontend(self):
        # A copy of ping.exe stands in for the frontend: it runs for a moment as the parent, then exits as for installation.
        shutil.copy2(Path(os.environ['SystemRoot']) / 'System32/PING.EXE', self.root / 'MaaGakumasu.exe')
        result = self.prepare()
        operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
        stage = Path(operation['stage'])
        (Path(operation['candidate']) / 'tools/validate.py').write_bytes(b'tampered after preparation')
        for restart in (True, False):
            with self.subTest(restart=restart):
                operation['state'] = 'prepared'
                write(Path(result['operation']), operation)
                (stage / 'commit.ready').write_text(operation['id'], encoding='utf-8')
                (stage / 'runner.ready').unlink(missing_ok=True)
                # 父进程一直运行到安装器核对完身份（写出 runner.ready）再结束，不受机器快慢影响。
                parent = subprocess.Popen([str(self.root / 'MaaGakumasu.exe'), '-n', '120', '127.0.0.1'],
                                          stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
                try:
                    ticks = subprocess.check_output(['powershell.exe', '-NoProfile', '-Command',
                                                     f'(Get-Process -Id {parent.pid}).StartTime.ToUniversalTime().Ticks'], text=True).strip()
                    command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(stage / 'hif_update_runner.ps1'),
                               '-OperationPath', result['operation'], '-ParentId', str(parent.pid), '-ParentStartTicks', ticks]
                    runner = subprocess.Popen(command + ([] if restart else ['-NoRestart']),
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors='replace')
                    deadline = time.monotonic() + 60
                    while not (stage / 'runner.ready').exists() and runner.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.1)
                    parent.kill()
                    stdout, stderr = runner.communicate(timeout=120)
                    completed = subprocess.CompletedProcess(command, runner.returncode, stdout, stderr)
                finally:
                    parent.kill()
                    parent.wait(timeout=30)
                self.assertNotEqual(completed.returncode, 0)
                after = json.loads(Path(result['operation']).read_text(encoding='utf-8-sig'))
                self.assertEqual(after['state'], 'failed', completed.stdout + completed.stderr)
                self.assertIn('verification failed', after['error'])
                self.assertEqual('restored_pid' in after, restart)
                self.assertFalse((self.root / 'backup').exists())

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_late_file_lock_rolls_back_programs_defaults_and_settings(self):
        shutil.copy2(Path(os.environ['SystemRoot']) / 'System32/where.exe', self.root / 'MaaGakumasu.exe')
        (self.root / 'zz-locked.txt').write_bytes(b'old locked file')
        (self.root / 'unlisted-personal-plugin.txt').write_bytes(b'personal plugin')
        (self.candidate / 'zz-locked.txt').write_bytes(b'new version')
        updater.package_manifest(self.candidate, self.incoming['version'])
        before = digest_tree(self.root)
        result = self.prepare()
        operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
        quote = "'" + str(self.root / 'zz-locked.txt').replace("'", "''") + "'"
        locker = subprocess.Popen(['powershell.exe', '-NoProfile', '-Command',
                    '$s=[System.IO.File]::Open(' + quote + ',[System.IO.FileMode]::Open,[System.IO.FileAccess]::Read,[System.IO.FileShare]::Read); '
                    "[Console]::WriteLine('READY'); [Console]::ReadLine() | Out-Null; $s.Dispose()"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(locker.stdout.readline().strip(), 'READY')
            completed = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                    str(Path(operation['stage']) / 'hif_update_runner.ps1'), '-OperationPath', result['operation'], '-NoRestart'],
                    capture_output=True, text=True, errors='replace', timeout=60)
            self.assertNotEqual(completed.returncode, 0)
            after = json.loads(Path(result['operation']).read_text(encoding='utf-8-sig'))
            self.assertEqual(after['state'], 'rolled_back', completed.stdout + completed.stderr)
            for name, digest in before.items():
                self.assertEqual(hashlib.sha256((self.root / name).read_bytes()).hexdigest(), digest, name)
            self.assertFalse((self.root / 'config/new-feature.json').exists())
            self.assertFalse((self.root / updater.MANIFEST).exists())
            self.assertTrue((self.root / 'runtimes/win-x64/native/plugins').is_dir())
            self.assertEqual((self.root / 'data/hif/run_history.jsonl').read_text(encoding='utf-8'), '{"run": 1}\n')
            self.assertTrue(Path(after['settings_backup']).is_file())
        finally:
            locker.communicate('\n', timeout=10)

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_recovery_restores_interrupted_transaction_and_ignores_uncommitted_tail(self):
        shutil.copy2(Path(os.environ['SystemRoot']) / 'System32/where.exe', self.root / 'MaaGakumasu.exe')
        original = (self.root / 'hif-release.json').read_bytes()
        result = self.prepare()
        operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
        backup = Path(operation['backup'])
        backup.mkdir(parents=True)
        export = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                    str(Path(operation['stage']) / 'export_settings.ps1'), '-Root', str(self.root),
                    '-OutputDirectory', str(backup), '-PassThru'], capture_output=True, timeout=30)
        self.assertEqual(export.returncode, 0)
        operation['settings_backup'] = str(next(backup.glob('*.zip')))
        (backup / 'old').mkdir()
        (backup / 'old/hif-release.json').write_bytes(original)
        (backup / 'changes.jsonl').write_text('{"name":"hif-release.json","existed":true}\n{"name":"not-flushed', encoding='utf-8')
        write(self.root / 'hif-release.json', self.incoming)
        write(self.root / 'config/created-during-startup.json', {'new': True})
        operation['state'] = 'installing'
        write(result['operation'], operation)
        completed = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                    str(Path(operation['stage']) / 'hif_update_runner.ps1'), '-OperationPath', result['operation'], '-Recover', '-NoRestart'],
                    capture_output=True, text=True, errors='replace', timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual((self.root / 'hif-release.json').read_bytes(), original)
        self.assertFalse((self.root / 'config/created-during-startup.json').exists())
        self.assertEqual((self.root / 'data/hif/run_history.jsonl').read_text(encoding='utf-8'), '{"run": 1}\n')

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_runner_blocks_when_embedded_python_agent_under_root_is_running(self):
        (self.root / 'python').mkdir(exist_ok=True)
        agent_exe = self.root / 'python/python.exe'
        shutil.copy2(Path(os.environ['SystemRoot']) / 'System32/PING.EXE', agent_exe)
        result = self.prepare()
        operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
        agent = subprocess.Popen([str(agent_exe), '-n', '120', '127.0.0.1'],
                                 stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            completed = subprocess.run(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                 str(Path(operation['stage']) / 'hif_update_runner.ps1'), '-OperationPath', result['operation'], '-NoRestart'],
                capture_output=True, text=True, errors='replace', timeout=60,
            )
            self.assertNotEqual(completed.returncode, 0)
            after = json.loads(Path(result['operation']).read_text(encoding='utf-8-sig'))
            self.assertEqual(after['state'], 'failed', completed.stdout + completed.stderr)
            self.assertIn('python.exe', after['error'].lower())
            self.assertFalse((self.root / 'backup').exists())
        finally:
            agent.kill()
            agent.wait(timeout=30)

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_recover_batch_falls_back_to_pending_pointer_when_last_missing_or_corrupt(self):
        shutil.copy2(Path(os.environ['SystemRoot']) / 'System32/where.exe', self.root / 'MaaGakumasu.exe')
        shutil.copy2(ROOT / 'recover_update_恢复更新.bat', self.root / 'recover_update_恢复更新.bat')
        original = (self.root / 'hif-release.json').read_bytes()
        result = self.prepare()
        operation = json.loads(Path(result['operation']).read_text(encoding='utf-8'))
        backup = Path(operation['backup'])
        backup.mkdir(parents=True)
        export = subprocess.run(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
             str(Path(operation['stage']) / 'export_settings.ps1'), '-Root', str(self.root),
             '-OutputDirectory', str(backup), '-PassThru'],
            capture_output=True, timeout=30,
        )
        self.assertEqual(export.returncode, 0)
        operation['settings_backup'] = str(next(backup.glob('*.zip')))
        (backup / 'old').mkdir()
        (backup / 'old/hif-release.json').write_bytes(original)
        (backup / 'changes.jsonl').write_text('{"name":"hif-release.json","existed":true}\n', encoding='utf-8')
        last_pointer = self.root / 'backup/hif-update-last.json'

        for mode in ('missing', 'corrupt'):
            with self.subTest(mode=mode):
                write(self.root / 'hif-release.json', self.incoming)
                operation['state'] = 'installing'
                write(result['operation'], operation)
                write(self.root / 'temp/hif-update-pending.json', {'operation': result['operation'], 'state': 'installing'})
                if mode == 'missing':
                    last_pointer.unlink(missing_ok=True)
                else:
                    last_pointer.write_text('{corrupt json', encoding='utf-8')
                completed = subprocess.run(
                    ['cmd.exe', '/d', '/c', str(self.root / 'recover_update_恢复更新.bat'), '--no-pause', '--no-restart'],
                    cwd=self.root, capture_output=True, text=True, errors='replace', timeout=60,
                )
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertEqual((self.root / 'hif-release.json').read_bytes(), original)
                after = json.loads(Path(result['operation']).read_text(encoding='utf-8-sig'))
                self.assertEqual(after['state'], 'rolled_back')

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows required')
    def test_stop_runtime_process_tree_terminates_only_processes_under_root(self):
        (self.root / 'python').mkdir(exist_ok=True)
        agent_exe = self.root / 'python/python.exe'
        outside_exe = self.base / 'outside-ping.exe'
        ping_src = Path(os.environ['SystemRoot']) / 'System32/PING.EXE'
        shutil.copy2(ping_src, agent_exe)
        shutil.copy2(ping_src, outside_exe)
        agent = subprocess.Popen([str(agent_exe), '-n', '120', '127.0.0.1'],
                                 stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        outside = subprocess.Popen([str(outside_exe), '-n', '120', '127.0.0.1'],
                                   stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        script = r'''
param($Runner, $RootDir)
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath($RootDir).TrimEnd('\')
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Runtime-Processes', 'Stop-RuntimeProcessTree')) {
    $fn = $ast.Find({
        param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    Invoke-Expression $fn.Extent.Text
}
Stop-RuntimeProcessTree $null
'''
        check = self.base / 'stop-tree-check.ps1'
        check.write_text(script, encoding='utf-8-sig')
        try:
            completed = subprocess.run(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                 str(check), str(ROOT / 'tools/hif_update_runner.ps1'), str(self.root)],
                capture_output=True, text=True, errors='replace', timeout=30,
            )
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertIsNotNone(agent.wait(timeout=10))
            self.assertIsNone(outside.poll())
        finally:
            for proc in (agent, outside):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=10)

    def test_build_download_uses_https_context_and_smoke_bumps_version(self):
        import hif_build
        import run_full_update_smoke as smoke

        self.assertEqual(smoke._bump_version('v261228.1'), 'v261228.2')
        self.assertEqual(smoke._bump_version('v261228.99'), 'v261228.100')

        payload = b'pinned-download-bytes'
        digest = hashlib.sha256(payload).hexdigest()
        sentinel_ctx = object()
        fake_lock = {'framework_version': '5.16.1', 'downloads': {
            'python': {'url': 'https://example.invalid/python.zip', 'sha256': digest},
        }}
        with patch.object(hif_build, 'BUILD', self.base / 'build-dl'), \
                patch.object(hif_build, 'LOCK', fake_lock), \
                patch.object(hif_build, 'https_context', return_value=sentinel_ctx), \
                patch.object(hif_build.urllib.request, 'urlopen', return_value=io.BytesIO(payload)) as urlopen_mock:
            downloaded = hif_build.download('python')
        self.assertTrue(downloaded.is_file())
        self.assertIs(urlopen_mock.call_args.kwargs.get('context'), sentinel_ctx)


if __name__ == '__main__':
    unittest.main()
