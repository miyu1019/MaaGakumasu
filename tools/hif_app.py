"""Shared single-layer HIF runtime utilities and update CLI entrypoint."""
import os
import ssl
import sys
import json
import shutil
import hashlib
import tarfile
import zipfile
import argparse
import urllib.request
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def digest_tree(directory):
    return {p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in Path(directory).rglob('*') if p.is_file() and '__pycache__' not in p.parts}


def runtime_platform(root=ROOT):
    info = Path(root) / 'hif-build-info.json'
    return read(info).get('platform', 'win-x64') if info.exists() else 'win-x64'


def python_executable(root=ROOT):
    return Path(root) / 'python/python.exe'


def assets_root(root=ROOT):
    """Return built runtime root when interface.json sits at root, otherwise repo assets/."""
    root = Path(root)
    return root if (root / 'interface.json').is_file() else root / 'assets'


def resource_root(root=ROOT):
    root = Path(root)
    return root / 'resource' if (root / 'resource/base').is_dir() else root / 'assets/resource'


def tasks_root(root=ROOT):
    root = Path(root)
    return root / 'tasks' if (root / 'tasks/produce_hif.json').is_file() else root / 'assets/tasks'


def lang_root(root=ROOT):
    root = Path(root)
    return root / 'lang' if (root / 'lang').is_dir() else root / 'assets/lang'


def sync_interface_version(root=ROOT):
    """Align built interface.json version with hif-release.json."""
    root = Path(root)
    interface_path = assets_root(root) / 'interface.json'
    release_path = root / 'hif-release.json'
    if not interface_path.is_file() or not release_path.is_file():
        return
    interface = read(interface_path)
    version = read(release_path)['version']
    if interface.get('version') != version:
        interface['version'] = version
        write(interface_path, interface)


def initialize_defaults(root=ROOT):
    """Install public templates only when the user's file does not exist."""
    root = Path(root)
    for source in (root / 'extensions/hif/defaults').glob('*.json'):
        target = root / 'config/hif' / source.name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


_HTTPS_CONTEXT = None


def https_context():
    """HTTPS 校验上下文：Windows 上只信任系统「受信任的根证书颁发机构」。

    默认上下文还会加载「中级证书颁发机构」。其中若缓存了交叉签名的根（如由 AAA Certificate Services
    签发的 USERTrust ECC），内置 Python 3.12 的 OpenSSL 3.0 会沿它找到不在库中的上级而报
    CERTIFICATE_VERIFY_FAILED（unable to get issuer certificate）。中间证书由服务器随握手发送，不需要该库。
    """
    global _HTTPS_CONTEXT
    if _HTTPS_CONTEXT is None:
        context = None
        if sys.platform == 'win32':
            roots = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            for cert, encoding, trust in ssl.enum_certificates('ROOT'):
                if encoding == 'x509_asn' and (trust is True or '1.3.6.1.5.5.7.3.1' in trust):
                    try:
                        roots.load_verify_locations(cadata=cert)
                    except ssl.SSLError:
                        pass
            if roots.cert_store_stats()['x509_ca']:
                context = roots
        _HTTPS_CONTEXT = context or ssl.create_default_context()
    return _HTTPS_CONTEXT


def download(url, target):
    request = urllib.request.Request(url, headers={'User-Agent': 'MaaGakumasu-HIF-manual-update'})
    with urllib.request.urlopen(request, timeout=40, context=https_context()) as response:
        with open(target, 'wb') as output:
            shutil.copyfileobj(response, output)


def extract_package(package, target):
    """Validate archive members before extracting; reject traversal paths and links."""
    def safe(name):
        name = name.replace('\\', '/')
        parts = PurePosixPath(name)
        if parts.is_absolute() or '..' in parts.parts or ':' in name:
            raise ValueError('Unsafe archive path: ' + name)

    if zipfile.is_zipfile(package):
        with zipfile.ZipFile(package) as archive:
            for item in archive.infolist():
                safe(item.filename)
                if (item.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError('Archive symlinks are not allowed.')
            archive.extractall(target)
    else:
        with tarfile.open(package) as archive:
            for item in archive.getmembers():
                safe(item.name)
                if item.issym() or item.islnk() or not (item.isfile() or item.isdir()):
                    raise ValueError('Archive links and special files are not allowed.')
            archive.extractall(target, filter='data')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['init-defaults', 'check', 'prepare-update'])
    parser.add_argument('--package')
    parser.add_argument('--expected-version')
    parser.add_argument('--channel', choices=['stable', 'autobuild'], default='stable')
    parser.add_argument('--reinstall', action='store_true', help='重新安装不低于当前版本的最新包，修复缺失或被改动的程序文件')
    args = parser.parse_args()
    if args.command == 'init-defaults':
        initialize_defaults()
        return
    # Embedded Python's _pth excludes the script directory.
    sys.path.insert(0, str(ROOT / 'tools'))
    from hif_update import check, prepare_update
    if args.command == 'prepare-update':
        result = prepare_update(package=args.package, expected_version=args.expected_version, channel=args.channel,
                                reinstall=args.reinstall)
    else:
        result = check(channel=args.channel)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
