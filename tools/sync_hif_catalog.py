"""Unified three-source pinned-SHA validator and sync helper for HIF card/drink/customization catalogs.

Sources (all pinned to full 40-char lowercase Git commit SHAs, never floating branches):
1. gakumas-tools/gakumas-tools: packages/gakumas-data/csv/skill_cards.csv & customizations.csv
2. gakumas-tools/gk-img: docs/skill_cards/icons/<id>.webp (or <id>_8.webp when plain source is absent)
3. vertesan/gakumasu-diff: ProduceCustomizeItem.yaml (optional third-source cross-check for customization limits)
"""
import re
import sys
import json
import hashlib
import argparse
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import sync_hif_customization_catalog as custom_sync  # noqa: E402
from hif_app import https_context, read, write  # noqa: E402

GAKUMAS_TOOLS_REPO = 'gakumas-tools/gakumas-tools'
GK_IMG_REPO = 'gakumas-tools/gk-img'
GAKUMASU_DIFF_REPO = 'vertesan/gakumasu-diff'

GAKUMAS_TOOLS_REVISION = custom_sync.REVISION
GK_IMG_REVISION = '3774fc13c07fc54b71fb68ee342610cbce1117e6'

VALID_RARITIES = {'L', 'LR', 'SSR', 'SR', 'R', 'N'}
VALID_PLANS = {'sense', 'logic', 'anomaly', 'free'}
VALID_TYPES = {'active', 'mental', 'trouble'}
VALID_SOURCE_TYPES = {'pIdol', 'support', 'produce', 'default'}
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
SHA256_RE = re.compile(r'^[0-9a-f]{64}$')


def require_full_sha(revision, label='revision'):
    if not isinstance(revision, str) or not SHA_RE.fullmatch(revision):
        raise ValueError(f'{label} must be a full 40-char lowercase Git commit SHA: {revision!r}')
    return revision


def verify_bytes_sha256(data, expected_sha256, label='payload'):
    actual = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not SHA256_RE.fullmatch(expected_sha256.lower()):
            raise ValueError(f'Invalid expected SHA-256 for {label}: {expected_sha256!r}')
        if actual != expected_sha256.lower():
            raise ValueError(f'SHA-256 mismatch for {label}: expected {expected_sha256.lower()}, got {actual}')
    return actual


def resolve_hif_image_dir(root, subdir):
    root = Path(root)
    for candidate in (
        root / 'resource/base/image/hif' / subdir,
        root / 'assets/resource/base/image/hif' / subdir,
        root / 'extensions/hif/resource/base/image/hif' / subdir,
    ):
        if candidate.is_dir():
            return candidate
    return root / 'assets/resource/base/image/hif' / subdir


def fetch_raw_pinned(repo, revision, rel_path, *, expected_sha256=None, timeout=30):
    require_full_sha(revision, repo)
    url = f'https://raw.githubusercontent.com/{repo}/{revision}/{rel_path.lstrip("/")}'
    request = urllib.request.Request(url, headers={'User-Agent': 'MaaGakumasu-HIF-catalog-sync'})
    with urllib.request.urlopen(request, timeout=timeout, context=https_context()) as response:
        data = response.read()
    digest = verify_bytes_sha256(data, expected_sha256, f'{repo}@{revision[:7]}:{rel_path}')
    return data, digest


def parse_produce_customize_items(text):
    """Lightweight stdlib-only parser for top-level records in gakumasu-diff ProduceCustomizeItem.yaml."""
    records = []
    current = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line or line.lstrip().startswith('#'):
            continue
        if line.startswith('- '):
            if current:
                records.append(current)
            current = {}
            rest = line[2:].strip()
            if ':' in rest:
                key, value = rest.split(':', 1)
                current[key.strip()] = _parse_yaml_scalar(value.strip())
        elif current is not None and line.startswith('  ') and not line.startswith('   ') and ':' in line:
            key, value = line.strip().split(':', 1)
            current[key.strip()] = _parse_yaml_scalar(value.strip())
    if current:
        records.append(current)
    return records


def _parse_yaml_scalar(raw):
    if not raw or raw in ('null', '~'):
        return None
    if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
        return raw[1:-1]
    if raw in ('true', 'True', 'TRUE'):
        return True
    if raw in ('false', 'False', 'FALSE'):
        return False
    if re.fullmatch(r'-?\d+', raw):
        return int(raw)
    return raw


def check_catalogs(root=ROOT, *, pending_icon_ids=()):
    """Offline integrity, metadata, sorting, rename, and SHA-256 verification across all HIF catalogs."""
    root = Path(root)
    catalog_dir = root / 'extensions/hif/catalog'
    card_icons = resolve_hif_image_dir(root, 'hif_card_icons')
    drink_icons = resolve_hif_image_dir(root, 'hif_drink_icons')

    target = read(catalog_dir / 'hif_target_card_catalog.json')
    priority = read(catalog_dir / 'hif_priority_card_catalog.json')
    images = read(catalog_dir / 'hif_priority_card_images.json')
    sources_doc = read(catalog_dir / 'hif_card_icon_sources.json')
    custom_doc = read(catalog_dir / 'hif_customization_catalog.json')
    renames = read(catalog_dir / 'hif_card_renames.json')
    drinks_doc = read(catalog_dir / 'hif_drink_catalog.json')

    errors = []
    # 1. Target card catalog: unique IDs/names, valid fields, ascending ID order.
    if not isinstance(target, list) or not target:
        errors.append('hif_target_card_catalog.json must be a non-empty list')
        target = []
    target_ids = [card.get('id') for card in target]
    if target_ids != sorted(x for x in target_ids if isinstance(x, int)):
        errors.append('hif_target_card_catalog.json must be sorted by ascending integer id')
    by_id = {}
    by_name = {}
    for card in target:
        cid = card.get('id')
        name = card.get('name')
        if type(cid) is not int or cid <= 0:
            errors.append(f'Invalid target card id: {cid!r}')
            continue
        if cid in by_id:
            errors.append(f'Duplicate target card id: {cid}')
        by_id[cid] = card
        if not isinstance(name, str) or not name:
            errors.append(f'Card {cid}: missing name')
        elif name in by_name:
            errors.append(f'Duplicate target card name: {name}')
        else:
            by_name[name] = card
        if card.get('rarity') not in VALID_RARITIES:
            errors.append(f'Card {cid} ({name}): invalid rarity {card.get("rarity")!r}')
        if card.get('plan') not in VALID_PLANS:
            errors.append(f'Card {cid} ({name}): invalid plan {card.get("plan")!r}')
        if card.get('type') not in VALID_TYPES:
            errors.append(f'Card {cid} ({name}): invalid type {card.get("type")!r}')
        if card.get('sourceType') not in VALID_SOURCE_TYPES:
            errors.append(f'Card {cid} ({name}): invalid sourceType {card.get("sourceType")!r}')
        if type(card.get('upgraded')) is not bool:
            errors.append(f'Card {cid} ({name}): upgraded must be bool')

    # 2. Priority catalog, image mapping, and icon source SHA-256 verification.
    expected_priority_names = set(by_name) | {'眠気'}
    if set(priority) != expected_priority_names:
        missing = sorted(expected_priority_names - set(priority))
        extra = sorted(set(priority) - expected_priority_names)
        errors.append(f'hif_priority_card_catalog.json mismatch: missing={missing[:5]}, extra={extra[:5]}')
    for name, entry in priority.items():
        if not isinstance(entry, dict) or not isinstance(entry.get('name'), str) or not entry['name']:
            errors.append(f'Invalid priority entry OCR name for {name}')
        if 'template' in entry and not isinstance(entry['template'], str):
            errors.append(f'Invalid template field for {name}')

    pending_ids = set(pending_icon_ids)
    pending_names = {card['name'] for card in target if card.get('id') in pending_ids}
    if set(priority) - set(images) != pending_names:
        errors.append(f'hif_priority_card_images.json differs from priority minus pending icons: {sorted(set(priority) ^ set(images))[:5]}')
    if len(set(images.values())) != len(images):
        errors.append('hif_priority_card_images.json contains duplicate card IDs')

    try:
        icon_rev = require_full_sha(sources_doc.get('revision'), 'hif_card_icon_sources.revision')
        if icon_rev != GK_IMG_REVISION:
            errors.append(f'hif_card_icon_sources revision {icon_rev} != GK_IMG_REVISION {GK_IMG_REVISION}')
    except ValueError as err:
        errors.append(str(err))

    icons_map = sources_doc.get('icons', {})
    icon_int_keys = [int(k) for k in icons_map if k.isdigit()]
    if len(icon_int_keys) != len(icons_map) or icon_int_keys != sorted(icon_int_keys):
        errors.append('hif_card_icon_sources.json icons must be sorted by ascending integer id key')
    if {str(cid) for cid in images.values()} != set(icons_map):
        errors.append('hif_priority_card_images.json IDs do not match hif_card_icon_sources.json keys')
    for cid_str, meta in icons_map.items():
        src = meta.get('source')
        if src not in (f'{cid_str}.webp', f'{cid_str}_8.webp'):
            errors.append(f'Card icon {cid_str}: unsupported source {src!r}')
        icon_file = card_icons / f'{cid_str}.webp'
        if not icon_file.is_file():
            errors.append(f'Missing card icon file: {icon_file}')
        else:
            try:
                verify_bytes_sha256(icon_file.read_bytes(), meta.get('sha256'), f'card icon {cid_str}')
            except ValueError as err:
                errors.append(str(err))

    # 3. Customization catalog: revisions, sorting, metadata parity with target, option maxima consistency.
    for key in ('sourceRevision', 'customizationRevision'):
        try:
            require_full_sha(custom_doc.get(key), f'hif_customization_catalog.{key}')
        except ValueError as err:
            errors.append(str(err))
    if custom_doc.get('customizationRevision') != GAKUMAS_TOOLS_REVISION:
        errors.append(f'hif_customization_catalog customizationRevision != {GAKUMAS_TOOLS_REVISION}')
    custom_cards = custom_doc.get('cards', [])
    custom_ids = [c.get('id') for c in custom_cards]
    if custom_ids != sorted(x for x in custom_ids if isinstance(x, int)):
        errors.append('hif_customization_catalog.json cards must be sorted by ascending integer id')
    option_maxima = {}
    for card in custom_cards:
        cid = card.get('id')
        ref = by_id.get(cid)
        if not ref:
            errors.append(f'Customization card {cid} missing from hif_target_card_catalog.json')
        else:
            if not ref.get('upgraded'):
                errors.append(f'Customization card {cid} ({card.get("name")}) is not upgraded')
            for field in ('name', 'rarity', 'plan', 'type', 'sourceType'):
                if card.get(field) != ref.get(field):
                    errors.append(f'Customization card {cid} field {field} mismatch: {card.get(field)!r} != {ref.get(field)!r}')
        opts = card.get('options', [])
        if len(opts) not in (2, 3):
            errors.append(f'Customization card {cid}: expected 2-3 options, got {len(opts)}')
        seen_opt_ids = set()
        for opt in opts:
            oid, omax = opt.get('id'), opt.get('max')
            if oid in seen_opt_ids:
                errors.append(f'Customization card {cid}: duplicate option id {oid}')
            seen_opt_ids.add(oid)
            if type(omax) is not int or omax < 1:
                errors.append(f'Customization card {cid} option {oid}: invalid max {omax!r}')
            elif option_maxima.setdefault(oid, omax) != omax:
                errors.append(f'Customization option {oid} has inconsistent maxima: {option_maxima[oid]} vs {omax}')

    # 4. Card renames: old names absent from priority, target names present in priority.
    for old_name, new_name in renames.items():
        if old_name in priority:
            errors.append(f'hif_card_renames.json old name still present in priority catalog: {old_name}')
        if new_name not in priority:
            errors.append(f'hif_card_renames.json target name missing from priority catalog: {new_name}')

    # 5. Drink catalog & icon SHA-256 verification.
    drinks = drinks_doc.get('drinks', [])
    if len({d.get('id') for d in drinks}) != len(drinks):
        errors.append('hif_drink_catalog.json contains duplicate drink IDs')
    for drink in drinks:
        did = drink.get('id')
        icon_file = drink_icons / f'{did}.webp'
        if not icon_file.is_file():
            errors.append(f'Missing drink icon file: {icon_file}')
        else:
            try:
                verify_bytes_sha256(icon_file.read_bytes(), drink.get('icon_sha256'), f'drink icon {did}')
            except ValueError as err:
                errors.append(str(err))

    if errors:
        raise ValueError('\n'.join(errors))
    return {
        'target_cards': len(target),
        'priority_cards': len(priority),
        'card_icons': len(icons_map),
        'customization_cards': len(custom_cards),
        'drinks': len(drinks),
        'gakumas_tools_revision': custom_doc['customizationRevision'],
        'gk_img_revision': sources_doc['revision'],
    }


def find_ocr_prefix_conflicts(priority_catalog):
    """Return pairs where one card's normalized OCR token is a strict prefix of another's."""
    tokens = [(name, unicodedata.normalize('NFKC', entry['name'])) for name, entry in priority_catalog.items() if entry.get('name')]
    conflicts = []
    for name_a, tok_a in tokens:
        for name_b, tok_b in tokens:
            if name_a != name_b and tok_b.startswith(tok_a) and tok_b != tok_a:
                conflicts.append((name_a, tok_a, name_b, tok_b))
    return conflicts


def diff_skill_cards(target_catalog, upstream_rows):
    """Compare local target card catalog against pinned gakumas-tools skill_cards.csv rows."""
    by_id = {card['id']: card for card in target_catalog}
    upstream_by_id = {row['id']: row for row in upstream_rows if isinstance(row.get('id'), int)}
    upgraded_names = {row['name'] for row in upstream_rows if row.get('upgraded') is True}
    new_candidates = []
    renames = []
    metadata_changes = []
    for row in sorted(upstream_rows, key=lambda r: r.get('id', 0)):
        cid = row.get('id')
        if type(cid) is not int:
            continue
        is_upgraded = row.get('upgraded') is True
        is_unupgraded_lr = row.get('rarity') == 'L' and not is_upgraded and f"{row.get('name', '')}+" not in upgraded_names
        if not (is_upgraded or is_unupgraded_lr):
            continue
        if cid not in by_id:
            new_candidates.append({
                'id': cid,
                'name': row.get('name', ''),
                'rarity': row.get('rarity', ''),
                'plan': row.get('plan', ''),
                'type': row.get('type', ''),
                'sourceType': row.get('sourceType', ''),
                'upgraded': is_upgraded,
            })
            continue
        local = by_id[cid]
        if local['name'] != row.get('name'):
            renames.append({'id': cid, 'old': local['name'], 'new': row.get('name')})
        for field in ('rarity', 'plan', 'type', 'sourceType', 'upgraded'):
            if field in row and local.get(field) != row.get(field):
                metadata_changes.append({'id': cid, 'field': field, 'local': local.get(field), 'upstream': row.get(field)})
    removed = [cid for cid in by_id if cid not in upstream_by_id]
    return {'new_candidates': new_candidates, 'renames': renames, 'metadata_changes': metadata_changes, 'removed_ids': removed}


def cross_check_customize_items(custom_doc, customize_items):
    """Cross-check customization maxima against vertesan/gakumasu-diff ProduceCustomizeItem.yaml records."""
    by_name = {}
    for row in customize_items:
        name = row.get('name')
        limit = row.get('customizeCountMax') or row.get('max')
        if isinstance(name, str) and type(limit) is int and limit > 0:
            by_name.setdefault(name, set()).add(limit)
    mismatches = []
    for card in custom_doc.get('cards', []):
        for opt in card.get('options', []):
            limits = by_name.get(opt.get('name'))
            if limits and opt.get('max') not in limits:
                mismatches.append({'card_id': card['id'], 'option': opt['name'], 'catalog_max': opt['max'], 'game_limits': sorted(limits)})
    return mismatches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument(
        '--check', action='store_true',
        help='Offline validation of all HIF catalogs, sorting, renames, and icon SHA-256 hashes',
    )
    parser.add_argument('--skill-cards', type=Path, help='Local pinned gakumas-tools skill_cards.csv')
    parser.add_argument('--skill-cards-sha256', help='Expected SHA-256 of skill_cards.csv')
    parser.add_argument('--customizations', type=Path, help='Local pinned gakumas-tools customizations.csv')
    parser.add_argument('--customizations-sha256', help='Expected SHA-256 of customizations.csv')
    parser.add_argument('--customize-item-yaml', type=Path, help='Local pinned gakumasu-diff ProduceCustomizeItem.yaml')
    parser.add_argument('--customize-item-sha256', help='Expected SHA-256 of ProduceCustomizeItem.yaml')
    parser.add_argument('--gakumas-tools-rev', default=GAKUMAS_TOOLS_REVISION, help='Pinned 40-char SHA for gakumas-tools')
    parser.add_argument('--gk-img-rev', default=GK_IMG_REVISION, help='Pinned 40-char SHA for gk-img')
    parser.add_argument('--gakumasu-diff-rev', help='Pinned 40-char SHA for vertesan/gakumasu-diff')
    parser.add_argument('--fetch', action='store_true', help='Fetch pinned upstream files over HTTPS instead of local paths')
    parser.add_argument(
        '--sync-maxima', action='store_true',
        help='Update hif_customization_catalog.json option maxima from customizations.csv',
    )
    parser.add_argument('--report-ocr-conflicts', action='store_true', help='Include OCR prefix conflict count in output')
    args = parser.parse_args()

    root = args.root.resolve()
    require_full_sha(args.gakumas_tools_rev, '--gakumas-tools-rev')
    require_full_sha(args.gk_img_rev, '--gk-img-rev')
    if args.gakumasu_diff_rev:
        require_full_sha(args.gakumasu_diff_rev, '--gakumasu-diff-rev')

    summary = {}
    if args.check or not (args.skill_cards or args.customizations or args.customize_item_yaml or args.fetch or args.sync_maxima):
        summary['check'] = check_catalogs(root)

    catalog_dir = root / 'extensions/hif/catalog'
    if args.report_ocr_conflicts:
        conflicts = find_ocr_prefix_conflicts(read(catalog_dir / 'hif_priority_card_catalog.json'))
        summary['ocr_prefix_conflicts'] = len(conflicts)

    skill_rows = None
    if args.skill_cards:
        raw = args.skill_cards.read_bytes()
        verify_bytes_sha256(raw, args.skill_cards_sha256, str(args.skill_cards))
        skill_rows = custom_sync.parse_csv_records(raw.decode('utf-8-sig'))
    elif args.fetch:
        raw, _ = fetch_raw_pinned(
            GAKUMAS_TOOLS_REPO, args.gakumas_tools_rev, 'packages/gakumas-data/csv/skill_cards.csv',
            expected_sha256=args.skill_cards_sha256,
        )
        skill_rows = custom_sync.parse_csv_records(raw.decode('utf-8-sig'))
    if skill_rows is not None:
        summary['skill_cards_diff'] = diff_skill_cards(read(catalog_dir / 'hif_target_card_catalog.json'), skill_rows)

    custom_rows = None
    if args.customizations:
        raw = args.customizations.read_bytes()
        verify_bytes_sha256(raw, args.customizations_sha256, str(args.customizations))
        custom_rows = custom_sync.parse_csv_records(raw.decode('utf-8-sig'))
    elif args.fetch or args.sync_maxima:
        raw, _ = fetch_raw_pinned(
            GAKUMAS_TOOLS_REPO, args.gakumas_tools_rev, 'packages/gakumas-data/csv/customizations.csv',
            expected_sha256=args.customizations_sha256,
        )
        custom_rows = custom_sync.parse_csv_records(raw.decode('utf-8-sig'))
    if custom_rows is not None and args.sync_maxima:
        custom_path = catalog_dir / 'hif_customization_catalog.json'
        original = custom_path.read_text(encoding='utf-8')
        updated_doc = custom_sync.build_catalog(json.loads(original), custom_rows)
        updated_doc['customizationRevision'] = args.gakumas_tools_rev
        if args.check:
            if json.dumps(updated_doc, ensure_ascii=False, indent=2) + '\n' != original:
                raise SystemExit('HIF customization maxima differ from pinned upstream data')
        else:
            write(custom_path, updated_doc)
        summary['maxima_synced'] = True

    yaml_text = None
    if args.customize_item_yaml:
        raw = args.customize_item_yaml.read_bytes()
        verify_bytes_sha256(raw, args.customize_item_sha256, str(args.customize_item_yaml))
        yaml_text = raw.decode('utf-8-sig')
    elif args.fetch and args.gakumasu_diff_rev:
        raw, _ = fetch_raw_pinned(
            GAKUMASU_DIFF_REPO, args.gakumasu_diff_rev, 'ProduceCustomizeItem.yaml',
            expected_sha256=args.customize_item_sha256,
        )
        yaml_text = raw.decode('utf-8-sig')
    if yaml_text is not None:
        items = parse_produce_customize_items(yaml_text)
        mismatches = cross_check_customize_items(read(catalog_dir / 'hif_customization_catalog.json'), items)
        summary['gakumasu_diff_items'] = len(items)
        summary['gakumasu_diff_mismatches'] = mismatches
        if args.check and mismatches:
            raise SystemExit('ProduceCustomizeItem.yaml limit mismatches detected: ' + json.dumps(mismatches, ensure_ascii=False))

    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
