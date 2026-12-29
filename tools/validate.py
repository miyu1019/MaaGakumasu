"""Validate the single-layer task graph, assets, and unified Agent registrations without a device."""
import re
import ast
import sys
import json
import argparse
import subprocess
from pathlib import Path

FORBIDDEN_INTERFACE_KEYS = ('github', 'mirrorchyan_rid', 'mirrorchyan_multiplatform', 'update', 'url')
FORBIDDEN_HIF_OPTIONS = {'HIF.培育偶像', 'HIF.培育偶像-zh_CN', 'HIF.培育难度', 'HIF.跳过选择偶像'}
FORBIDDEN_EXTENSION_ENTRIES = ('resource', 'tasks', 'lang', 'resource-variants.json')
LEGACY_DEFAULT_FILES = ('cards_priority.json', 'hif_drink_profiles.json', 'hif_custom_card_selection.json')


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _resolve_content_root(root):
    root = Path(root)
    return root if (root / 'interface.json').is_file() else root / 'assets'


def _collect_callbacks(folder):
    names = set()
    duplicates = set()
    if not folder.is_dir():
        return names, duplicates
    for path in sorted(folder.rglob('*.py')):
        if '__pycache__' in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ('custom_action', 'custom_recognition')
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                name = node.args[0].value
                if name in names:
                    duplicates.add(name)
                names.add(name)
    return names, duplicates


def _collect_anchors(obj, anchors):
    if isinstance(obj, dict):
        anchor = obj.get('anchor')
        if isinstance(anchor, str) and anchor:
            anchors.add(anchor)
        elif isinstance(anchor, list):
            for entry in anchor:
                if isinstance(entry, str) and entry:
                    anchors.add(entry)
        for value in obj.values():
            _collect_anchors(value, anchors)
    elif isinstance(obj, list):
        for item in obj:
            _collect_anchors(item, anchors)


def _model_exists(model_root, name):
    candidates = (model_root / name, model_root / 'detect' / name, model_root / 'ocr' / name)
    return any(path.is_file() for path in candidates)


def _iter_option_refs(option_def):
    if not isinstance(option_def, dict):
        return
    for case in option_def.get('cases', []):
        if isinstance(case, dict):
            for child in case.get('option', []):
                if isinstance(child, str):
                    yield child


def validate(root, native=False):
    root = Path(root).resolve()
    content = _resolve_content_root(root)
    if (root / 'upstream').exists() or (root / 'upstream-provenance.json').exists():
        raise ValueError('单层布局下不应存在 upstream/ 或 upstream-provenance.json。')
    for forbidden in FORBIDDEN_EXTENSION_ENTRIES:
        if (root / 'extensions/hif' / forbidden).exists():
            raise ValueError('单层布局下不应残留旧双层路径：extensions/hif/' + forbidden)
    interface_path = content / 'interface.json'
    if not interface_path.is_file():
        raise ValueError('缺少 interface.json：' + str(interface_path))
    interface = read(interface_path)
    if interface.get('interface_version') != 2:
        raise ValueError('Only interface_version 2 is supported.')
    leaked = [key for key in FORBIDDEN_INTERFACE_KEYS if key in interface]
    if leaked:
        raise ValueError('interface.json 不得包含原版更新/镜像字段：' + ', '.join(leaked))
    agent_cfg = interface.get('agent') or {}
    agent_args = agent_cfg.get('child_args') if isinstance(agent_cfg, dict) else None
    if isinstance(agent_args, list) and '--hif-only' in agent_args:
        raise ValueError('单层布局下 interface.json 不得包含 --hif-only 参数。')

    resources = interface.get('resource') or []
    if not resources:
        raise ValueError('interface.json 缺少 resource 定义。')
    resource_names = set()
    layer_dirs = []
    seen_layers = set()
    for resource in resources:
        rname = resource.get('name', '')
        if not rname or '汉化' in rname:
            raise ValueError('不支持的资源定义：' + str(rname))
        resource_names.add(rname)
        for rel in resource.get('path', []):
            norm = str(rel).replace('\\', '/')
            if 'upstream/' in norm or 'zh_CN' in norm:
                raise ValueError('单层布局下不允许引用 upstream 或 zh_CN 资源路径：' + norm)
            layer_path = (content / norm).resolve()
            if not layer_path.is_relative_to(content.resolve()) or not layer_path.is_dir():
                raise ValueError('资源目录不存在或越界：' + norm)
            if layer_path not in seen_layers:
                seen_layers.add(layer_path)
                layer_dirs.append(layer_path)
    if (content / 'resource/zh_CN').exists():
        raise ValueError('单层布局下不允许保留 resource/zh_CN。')
    if (content / 'resource/base/model/detect/choose.onnx').exists():
        raise ValueError('单层布局下不允许保留未使用的 choose.onnx。')

    # Validate languages: HIF branch exposes Simplified Chinese (zh-CN) only
    languages = interface.get('languages')
    if not isinstance(languages, dict) or not languages:
        raise ValueError('interface.json 缺少 languages 定义，必须仅暴露 zh-CN。')
    extra_langs = sorted(key for key in languages if key != 'zh-CN')
    if extra_langs:
        raise ValueError('HIF 分支仅暴露简体中文 zh-CN，interface.json 不得包含其他语言：' + ', '.join(extra_langs))
    cn_rel = languages['zh-CN']
    if not isinstance(cn_rel, str) or not cn_rel:
        raise ValueError('interface.json 中 zh-CN 语言路径无效。')
    cn_path = (content / cn_rel).resolve()
    if not cn_path.is_relative_to(content.resolve()) or not cn_path.is_file():
        raise ValueError(f'语言文件不存在：zh-CN -> {cn_rel}')
    cn_data = read(cn_path)
    if not isinstance(cn_data, dict):
        raise ValueError(f'语言文件格式无效（需为 JSON 对象）：zh-CN -> {cn_rel}')
    lang_dir = content / 'lang'
    if (lang_dir / 'zh-Hant.json').exists() or (
        lang_dir.is_dir() and any(p.name.lower() == 'zh-hant.json' for p in lang_dir.iterdir())
    ):
        raise ValueError('HIF 分支已移除繁体中文支持，不得残留 lang/zh-Hant.json。')

    # Validate Schema v2 public defaults when present
    defaults_dir = root / 'extensions/hif/defaults'
    if (defaults_dir / 'strategy_v2.json').is_file():
        leftover_legacy = [name for name in LEGACY_DEFAULT_FILES if (defaults_dir / name).exists()]
        if leftover_legacy:
            raise ValueError('extensions/hif/defaults/ 不得残留废弃 v1 模板：' + ', '.join(leftover_legacy))
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from extensions.hif import strategy_v2
        catalog_dir = root / 'extensions/hif/catalog'
        v2_errors = strategy_v2.validate_strategy_v2(
            read(defaults_dir / 'strategy_v2.json'),
            catalog_root=catalog_dir if catalog_dir.is_dir() else None,
        )
        if v2_errors:
            raise ValueError('defaults/strategy_v2.json 校验失败：' + '; '.join(v2_errors))

    # Validate imports, tasks, and options
    all_tasks = list(interface.get('task', []))
    all_options = dict(interface.get('option', {}))
    imported_docs = []
    hif_doc = None
    for rel in interface.get('import', []):
        norm = str(rel).replace('\\', '/')
        if 'upstream/' in norm or 'extensions/' in norm:
            raise ValueError('单层布局下 import 必须位于 tasks/ 目录下：' + norm)
        task_path = (content / norm).resolve()
        if not task_path.is_relative_to(content.resolve()) or not task_path.is_file():
            raise ValueError('缺失的任务导入文件：' + norm)
        doc = read(task_path)
        imported_docs.append((norm, doc))
        all_tasks.extend(doc.get('task', []))
        all_options.update(doc.get('option', {}))
        if task_path.name == 'produce_hif.json':
            hif_doc = doc
    if hif_doc is None:
        raise ValueError('interface.json 未导入 tasks/produce_hif.json。')

    seen_task_names = set()
    for task in all_tasks:
        name = task.get('name', '')
        if not name or name in seen_task_names:
            raise ValueError('任务名缺失或重复：' + str(name))
        seen_task_names.add(name)
        for rname in task.get('resource', []):
            if rname not in resource_names:
                raise ValueError(f'任务 {name} 引用了未声明资源：{rname}')
        for opt in task.get('option', []):
            if opt not in all_options:
                raise ValueError(f'任务 {name} 引用了未定义选项：{opt}')
    for opt_name, opt_def in all_options.items():
        for child in _iter_option_refs(opt_def):
            if child not in all_options:
                raise ValueError(f'选项 {opt_name} 引用了未定义子选项：{child}')

    hif_tasks = hif_doc.get('task', [])
    if len(hif_tasks) != 1 or hif_tasks[0].get('entry') != 'ProduceHIF':
        raise ValueError('tasks/produce_hif.json 必须仅定义入口为 ProduceHIF 的主任务。')
    hif_options = hif_tasks[0].get('option', [])
    if not all(str(x).startswith('HIF.') for x in hif_options):
        raise ValueError('HIF本战任务选项必须全部以 HIF. 开头。')
    if FORBIDDEN_HIF_OPTIONS & set(hif_options):
        raise ValueError('HIF本战任务包含已废弃的旧选项。')

    # Validate callbacks across agent/ and extensions/hif/agent/
    daily_cbs, daily_dups = _collect_callbacks(root / 'agent')
    hif_cbs, hif_dups = _collect_callbacks(root / 'extensions/hif/agent')
    if daily_dups:
        raise ValueError('agent/ 内存在重名回调：' + ', '.join(sorted(daily_dups)))
    if hif_dups:
        raise ValueError('extensions/hif/agent/ 内存在重名回调：' + ', '.join(sorted(hif_dups)))
    if daily_cbs & hif_cbs:
        raise ValueError('agent/ 与 extensions/hif/agent/ 回调重名：' + ', '.join(sorted(daily_cbs & hif_cbs)))
    callbacks = daily_cbs | hif_cbs

    # Load pipelines (base + overlays)
    base_dir = (content / 'resource/base').resolve()
    if not (base_dir / 'pipeline').is_dir():
        raise ValueError('缺少基础流水线目录：' + str(base_dir / 'pipeline'))
    nodes = {}
    for path in sorted((base_dir / 'pipeline').glob('*.json')):
        data = read(path)
        overlap = set(nodes) & set(data)
        if overlap:
            raise ValueError(f'基础流水线存在重名节点（{path.name}）：' + ', '.join(sorted(overlap)))
        nodes.update(data)
    overlays = []
    all_node_names = set(nodes)
    for layer in layer_dirs:
        if layer == base_dir:
            continue
        pipeline_dir = layer / 'pipeline'
        if not pipeline_dir.is_dir():
            continue
        layer_nodes = {}
        for path in sorted(pipeline_dir.glob('*.json')):
            layer_nodes.update(read(path))
        overlays.append((layer.name, layer_nodes))
        all_node_names.update(layer_nodes)

    anchors = set()
    _collect_anchors(nodes, anchors)
    for _, layer_nodes in overlays:
        _collect_anchors(layer_nodes, anchors)
    _collect_anchors(interface, anchors)
    for _, doc in imported_docs:
        _collect_anchors(doc, anchors)

    image_dirs = [layer / 'image' for layer in layer_dirs if (layer / 'image').is_dir()]
    model_root = base_dir / 'model'
    errors = []

    def check(value, owner='', extra_nodes=frozenset()):
        if isinstance(value, dict):
            valid_nodes = all_node_names | extra_nodes if extra_nodes else all_node_names
            for key, item in value.items():
                if key == 'pipeline_override' and isinstance(item, dict):
                    check(item, owner, extra_nodes | set(item.keys()))
                    continue
                if key in ('next', 'on_error', 'interrupt', 'timeout_next'):
                    for target in item if isinstance(item, list) else [item]:
                        is_anchor = False
                        if isinstance(target, dict):
                            is_anchor = bool(target.get('anchor'))
                            target = target.get('name', '')
                        if not isinstance(target, str) or not target:
                            continue
                        if '[Anchor]' in target:
                            is_anchor = True
                        clean = re.sub(r'^(\[[^]]+\])+', '', target)
                        if not clean:
                            continue
                        if is_anchor:
                            if clean not in anchors and clean not in valid_nodes:
                                errors.append(f'{owner}: missing anchor/node {clean}')
                        elif clean not in valid_nodes:
                            errors.append(f'{owner}: missing node {clean}')
                elif key in ('custom_action', 'custom_recognition'):
                    if isinstance(item, str) and item and item not in callbacks:
                        errors.append(f'{owner}: missing callback {item}')
                elif key == 'template':
                    for image in item if isinstance(item, list) else [item]:
                        if not isinstance(image, str) or not image:
                            continue
                        if not any((image_dir / image).is_file() for image_dir in image_dirs):
                            errors.append(f'{owner}: missing image {image}')
                elif key == 'model' and isinstance(item, str) and item.endswith('.onnx'):
                    if not _model_exists(model_root, item):
                        errors.append(f'{owner}: missing model {item}')
                check(item, owner, extra_nodes)
        elif isinstance(value, list):
            for item in value:
                check(item, owner, extra_nodes)

    for name, node in nodes.items():
        check(node, name)
    for layer_name, layer_nodes in overlays:
        for name, node in layer_nodes.items():
            check(node, f'{layer_name}:{name}')
    check(interface, 'interface')
    for norm, doc in imported_docs:
        check(doc, norm)
    for task in all_tasks:
        entry = task.get('entry', '')
        if entry not in all_node_names:
            errors.append(f'task:{task.get("name")}: missing entry node {entry}')
    if errors:
        raise ValueError('\n'.join(sorted(set(errors))))

    if native:
        # AgentServer and MaaFramework native resource checks run in separate processes.
        code = (
            'import sys; '
            f'sys.path.insert(0, {str(root)!r}); '
            f'sys.path.insert(0, {str(root / "agent")!r}); '
            f'sys.path.insert(0, {str(root / "extensions/hif/agent")!r}); '
            'import custom, hif'
        )
        subprocess.run([sys.executable, '-c', code], check=True, cwd=root)
        from maa.resource import Resource
        from maa.toolkit import Toolkit
        Toolkit.init_option(str(root))
        for resource in resources:
            bundle = Resource()
            for rel in resource['path']:
                path = (content / rel).resolve()
                if not bundle.post_bundle(path).wait().succeeded:
                    raise ValueError('Native resource load failed: ' + rel)

    return {'nodes': len(nodes), 'callbacks': len(callbacks), 'tasks': len(all_tasks)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument('--native', action='store_true')
    args = parser.parse_args()
    print(json.dumps(validate(args.root, native=args.native), ensure_ascii=False))


if __name__ == '__main__':
    main()
