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
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import sync_hif_customization_catalog as custom_sync  # noqa: E402
from extensions.hif.card_semantics import (  # noqa: E402
    CARD_SEMANTICS_FILENAME,
    CARD_TRAIT_KEYS,
    CUSTOMIZATION_TRAIT_KEYS,
    SEMANTICS_SCHEMA_VERSION,
    VALID_COMPRESSION_TIERS,
    extract_card_traits,
    extract_customization_traits,
)
from hif_app import https_context, read, write  # noqa: E402

GAKUMAS_TOOLS_REPO = 'gakumas-tools/gakumas-tools'
GK_IMG_REPO = 'gakumas-tools/gk-img'
GAKUMASU_DIFF_REPO = 'vertesan/gakumasu-diff'

GAKUMAS_TOOLS_REVISION = custom_sync.REVISION
GK_IMG_REVISION = 'd967a99d1a7bb70e6ae2e5b968bfb068eb5614f2'

VALID_RARITIES = {'L', 'LR', 'SSR', 'SR', 'R', 'N'}
VALID_SEMANTICS_RARITIES = VALID_RARITIES | {'T'}
VALID_PLANS = {'sense', 'logic', 'anomaly', 'free'}
VALID_TYPES = {'active', 'mental', 'trouble'}
VALID_SOURCE_TYPES = {'pIdol', 'support', 'produce', 'default'}
VALID_STANCE_VALUES = {None, 'strong', 'preservation', 'full_power', 'leisure'}
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
WINDOWS_DRIVE_RE = re.compile(r'[A-Za-z]:\\')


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

    semantics_path = catalog_dir / CARD_SEMANTICS_FILENAME
    semantics_doc = None
    if not semantics_path.is_file():
        errors.append(f'Missing semantics catalog file: {semantics_path}')
    else:
        raw_semantics_text = semantics_path.read_text(encoding='utf-8-sig')
        try:
            semantics_doc = json.loads(raw_semantics_text)
        except json.JSONDecodeError as err:
            errors.append(f'{CARD_SEMANTICS_FILENAME} is not valid JSON: {err}')
        else:
            errors.extend(
                validate_card_semantics(
                    semantics_doc,
                    target,
                    priority,
                    images,
                    custom_doc,
                    expected_revision=custom_doc.get('customizationRevision', GAKUMAS_TOOLS_REVISION),
                    raw_text=raw_semantics_text,
                )
            )

    if errors:
        raise ValueError('\n'.join(errors))
    return {
        'target_cards': len(target),
        'priority_cards': len(priority),
        'card_icons': len(icons_map),
        'customization_cards': len(custom_cards),
        'drinks': len(drinks),
        'semantics_cards': len(semantics_doc['cards']) if isinstance(semantics_doc, dict) else 0,
        'semantics_customizations': len(semantics_doc['customizations']) if isinstance(semantics_doc, dict) else 0,
        'gakumas_tools_revision': custom_doc['customizationRevision'],
        'gk_img_revision': sources_doc['revision'],
    }


def _parse_bool_field(raw):
    if type(raw) is bool:
        return raw
    if isinstance(raw, str):
        return raw.strip().upper() == 'TRUE'
    return bool(raw)


def _parse_optional_int_field(raw):
    if raw in ('', None):
        return None
    if type(raw) is int:
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if re.fullmatch(r'-?\d+', stripped):
            return int(stripped)
    raise ValueError(f'Expected integer or empty value, got {raw!r}')


def _parse_int_list_field(raw):
    if raw in ('', None):
        return []
    if type(raw) is int:
        return [raw]
    if isinstance(raw, list):
        return [int(item) for item in raw]
    if isinstance(raw, str):
        return [int(part.strip()) for part in raw.split(',') if part.strip()]
    raise ValueError(f'Expected integer list field, got {raw!r}')


def _row_dsl(row, *, include_custom_fields=False):
    dsl = {
        'conditions': str(row.get('conditions') or ''),
        'cost': str(row.get('cost') or ''),
        'actions': str(row.get('actions') or ''),
        'effects': str(row.get('effects') or ''),
    }
    if include_custom_fields:
        dsl['limit'] = _parse_optional_int_field(row.get('limit'))
        dsl['forceInitialHand'] = _parse_bool_field(row.get('forceInitialHand'))
    return dsl


def build_card_semantics(root, skill_rows, custom_rows, *, revision=GAKUMAS_TOOLS_REVISION):
    """Compile deterministic `hif_card_semantics.json` from pinned gakumas-tools CSV records."""
    require_full_sha(revision, 'sourceRevision')
    catalog_dir = Path(root) / 'extensions/hif/catalog'
    target = read(catalog_dir / 'hif_target_card_catalog.json')
    images = read(catalog_dir / 'hif_priority_card_images.json')

    skill_by_id = {}
    for row in skill_rows:
        cid = _parse_optional_int_field(row.get('id'))
        if cid is not None:
            skill_by_id[cid] = row

    custom_by_id = {}
    for row in custom_rows:
        oid = _parse_optional_int_field(row.get('id'))
        if oid is not None:
            custom_by_id[oid] = row

    canonical_ids = sorted({int(card['id']) for card in target} | {int(cid) for cid in images.values()})
    cards_out = {}
    for cid in canonical_ids:
        row = skill_by_id.get(cid)
        if row is None:
            raise ValueError(f'Canonical card {cid} missing from pinned skill_cards.csv')
        upgraded = _parse_bool_field(row.get('upgraded'))
        if upgraded:
            unupgraded_id = cid - 1
            unupgraded_row = skill_by_id.get(unupgraded_id)
            if unupgraded_row is None or _parse_bool_field(unupgraded_row.get('upgraded')):
                raise ValueError(f'Upgraded card {cid} missing valid unupgraded twin {unupgraded_id}')
            unupgraded_dsl = _row_dsl(unupgraded_row)
        else:
            unupgraded_id = None
            unupgraded_dsl = None

        limit = _parse_optional_int_field(row.get('limit'))
        unique = _parse_bool_field(row.get('unique'))
        force_initial_hand = _parse_bool_field(row.get('forceInitialHand'))
        available_customs = _parse_int_list_field(row.get('availableCustomizations'))
        dsl = _row_dsl(row)
        rarity = str(row.get('rarity') or '')
        card_type = str(row.get('type') or '')
        traits = extract_card_traits(
            dsl,
            rarity=rarity,
            limit=limit,
            unique=unique,
            force_initial_hand=force_initial_hand,
            card_type=card_type,
        )
        cards_out[str(cid)] = {
            'id': cid,
            'unupgraded_id': unupgraded_id,
            'name': str(row.get('name') or ''),
            'rarity': rarity,
            'plan': str(row.get('plan') or ''),
            'type': card_type,
            'sourceType': str(row.get('sourceType') or ''),
            'limit': limit,
            'unique': unique,
            'forceInitialHand': force_initial_hand,
            'availableCustomizations': available_customs,
            'dsl': dsl,
            'unupgraded_dsl': unupgraded_dsl,
            'traits': traits,
        }

    customizations_out = {}
    for oid in sorted(custom_by_id):
        row = custom_by_id[oid]
        name = str(row.get('name') or '')
        ctype = str(row.get('type') or '')
        maximum = _parse_optional_int_field(row.get('max'))
        prices = _parse_int_list_field(row.get('price'))
        dsl = _row_dsl(row, include_custom_fields=True)
        traits = extract_customization_traits(dsl, name=name, ctype=ctype)
        customizations_out[str(oid)] = {
            'id': oid,
            'name': name,
            'type': ctype,
            'max': maximum,
            'prices': prices,
            'dsl': dsl,
            'traits': traits,
        }

    return {
        'schema_version': SEMANTICS_SCHEMA_VERSION,
        'sourceRevision': revision,
        'cards': cards_out,
        'customizations': customizations_out,
    }


def format_card_semantics_json(semantics_doc):
    """Render deterministic, compact, line-diffable JSON (one line per card/customization)."""
    def _dump_section(mapping):
        items = list(mapping.items())
        if not items:
            return '{}'
        lines = ['{']
        for idx, (key, value) in enumerate(items):
            comma = ',' if idx + 1 < len(items) else ''
            encoded_key = json.dumps(key, ensure_ascii=False)
            encoded_val = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
            lines.append(f'    {encoded_key}: {encoded_val}{comma}')
        lines.append('  }')
        return '\n'.join(lines)

    schema_ver = json.dumps(semantics_doc['schema_version'], ensure_ascii=False)
    revision = json.dumps(semantics_doc['sourceRevision'], ensure_ascii=False)
    cards_block = _dump_section(semantics_doc['cards'])
    customs_block = _dump_section(semantics_doc['customizations'])
    return (
        '{\n'
        f'  "schema_version": {schema_ver},\n'
        f'  "sourceRevision": {revision},\n'
        f'  "cards": {cards_block},\n'
        f'  "customizations": {customs_block}\n'
        '}\n'
    )


def validate_card_semantics(
    semantics_doc,
    target,
    priority,
    images,
    custom_doc,
    *,
    expected_revision=GAKUMAS_TOOLS_REVISION,
    raw_text=None,
):
    """Validate `hif_card_semantics.json` schema, revision SHA, and catalog menu-order parity."""
    errors = []
    if raw_text is not None and WINDOWS_DRIVE_RE.search(raw_text):
        errors.append(f'{CARD_SEMANTICS_FILENAME} contains hardcoded Windows drive path')
    if not isinstance(semantics_doc, dict):
        return errors + [f'{CARD_SEMANTICS_FILENAME} must be a JSON object']

    if type(semantics_doc.get('schema_version')) is not int or semantics_doc.get('schema_version') != SEMANTICS_SCHEMA_VERSION:
        errors.append(f'{CARD_SEMANTICS_FILENAME} schema_version must be {SEMANTICS_SCHEMA_VERSION}')

    try:
        sem_rev = require_full_sha(semantics_doc.get('sourceRevision'), f'{CARD_SEMANTICS_FILENAME}.sourceRevision')
        if expected_revision and sem_rev != expected_revision:
            errors.append(f'{CARD_SEMANTICS_FILENAME} sourceRevision {sem_rev} != {expected_revision}')
    except ValueError as err:
        errors.append(str(err))

    cards = semantics_doc.get('cards')
    customizations = semantics_doc.get('customizations')
    if not isinstance(cards, dict) or not cards:
        errors.append(f'{CARD_SEMANTICS_FILENAME} cards must be a non-empty object')
        cards = {}
    if not isinstance(customizations, dict) or not customizations:
        errors.append(f'{CARD_SEMANTICS_FILENAME} customizations must be a non-empty object')
        customizations = {}

    card_keys = list(cards)
    if not all(isinstance(k, str) and k.isascii() and k.isdigit() and str(int(k)) == k for k in card_keys):
        errors.append(f'{CARD_SEMANTICS_FILENAME} cards keys must be canonical positive integer strings')
    else:
        card_int_keys = [int(k) for k in card_keys]
        if card_int_keys != sorted(card_int_keys):
            errors.append(f'{CARD_SEMANTICS_FILENAME} cards keys must be sorted by ascending integer id')

    custom_keys = list(customizations)
    if not all(isinstance(k, str) and k.isascii() and k.isdigit() and str(int(k)) == k for k in custom_keys):
        errors.append(f'{CARD_SEMANTICS_FILENAME} customizations keys must be canonical positive integer strings')
    else:
        custom_int_keys = [int(k) for k in custom_keys]
        if custom_int_keys != sorted(custom_int_keys):
            errors.append(f'{CARD_SEMANTICS_FILENAME} customizations keys must be sorted by ascending integer id')

    valid_option_ids = {int(k) for k in custom_keys if k.isascii() and k.isdigit()}
    target_by_id = {card['id']: card for card in target if isinstance(card, dict) and type(card.get('id')) is int}
    expected_ids = set(target_by_id) | {cid for cid in images.values() if type(cid) is int}
    actual_ids = {int(k) for k in card_keys if k.isascii() and k.isdigit()}
    if actual_ids != expected_ids:
        missing = sorted(expected_ids - actual_ids)
        extra = sorted(actual_ids - expected_ids)
        errors.append(f'{CARD_SEMANTICS_FILENAME} card IDs mismatch: missing={missing[:5]}, extra={extra[:5]}')

    def _check_dsl_obj(dsl_obj, label, *, is_custom=False):
        if not isinstance(dsl_obj, dict):
            errors.append(f'{label}: must be an object')
            return
        for field in ('conditions', 'cost', 'actions', 'effects'):
            if not isinstance(dsl_obj.get(field), str):
                errors.append(f'{label}.{field}: must be string')
        if is_custom:
            lim = dsl_obj.get('limit')
            if lim is not None and (type(lim) is not int or lim < 0):
                errors.append(f'{label}.limit: must be non-negative int or null')
            if type(dsl_obj.get('forceInitialHand')) is not bool:
                errors.append(f'{label}.forceInitialHand: must be bool')

    for k, entry in cards.items():
        if not isinstance(entry, dict):
            errors.append(f'Semantics card {k}: must be an object')
            continue
        cid = int(k) if k.isascii() and k.isdigit() else None
        if entry.get('id') != cid:
            errors.append(f'Semantics card {k}: id field mismatch ({entry.get("id")!r})')
        ref = target_by_id.get(cid)
        if ref is not None:
            for field in ('name', 'rarity', 'plan', 'type', 'sourceType'):
                if entry.get(field) != ref.get(field):
                    errors.append(f'Semantics card {k}: {field} mismatch {entry.get(field)!r} != {ref.get(field)!r}')
            if ref.get('upgraded'):
                if entry.get('unupgraded_id') != cid - 1:
                    errors.append(f'Semantics card {k}: upgraded card must have unupgraded_id == {cid - 1}')
                _check_dsl_obj(entry.get('unupgraded_dsl'), f'Semantics card {k}.unupgraded_dsl')
            else:
                if entry.get('unupgraded_id') is not None or entry.get('unupgraded_dsl') is not None:
                    errors.append(f'Semantics card {k}: non-upgraded card must have null unupgraded_id/unupgraded_dsl')
        else:
            if entry.get('name') not in priority:
                errors.append(f'Semantics card {k}: non-target card name {entry.get("name")!r} missing from priority catalog')
            if entry.get('rarity') not in VALID_SEMANTICS_RARITIES:
                errors.append(f'Semantics card {k}: invalid rarity {entry.get("rarity")!r}')
            if entry.get('unupgraded_id') is not None or entry.get('unupgraded_dsl') is not None:
                errors.append(f'Semantics card {k}: non-target card must have null unupgraded_id/unupgraded_dsl')

        lim = entry.get('limit')
        if lim is not None and (type(lim) is not int or lim < 1):
            errors.append(f'Semantics card {k}: invalid limit {lim!r}')
        for bfield in ('unique', 'forceInitialHand'):
            if type(entry.get(bfield)) is not bool:
                errors.append(f'Semantics card {k}: {bfield} must be bool')
        avail = entry.get('availableCustomizations')
        if not isinstance(avail, list) or any(type(oid) is not int or oid not in valid_option_ids for oid in avail):
            errors.append(f'Semantics card {k}: invalid availableCustomizations {avail!r}')
        elif len(set(avail)) != len(avail):
            errors.append(f'Semantics card {k}: duplicate availableCustomizations {avail!r}')
        _check_dsl_obj(entry.get('dsl'), f'Semantics card {k}.dsl')

        traits = entry.get('traits')
        if not isinstance(traits, dict):
            errors.append(f'Semantics card {k}: traits must be an object')
        else:
            for tkey in CARD_TRAIT_KEYS:
                if tkey not in traits:
                    errors.append(f'Semantics card {k}.traits: missing {tkey}')
                elif tkey == 'stance_change':
                    if traits[tkey] not in VALID_STANCE_VALUES:
                        errors.append(f'Semantics card {k}.traits.stance_change: invalid {traits[tkey]!r}')
                elif tkey == 'compression_tier':
                    if traits[tkey] not in VALID_COMPRESSION_TIERS:
                        errors.append(f'Semantics card {k}.traits.compression_tier: invalid {traits[tkey]!r}')
                elif tkey in ('direct_stamina_cost_value', 'base_cost_value'):
                    if type(traits[tkey]) is not int or traits[tkey] < 0:
                        errors.append(f'Semantics card {k}.traits.{tkey}: must be non-negative int')
                elif type(traits[tkey]) is not bool:
                    errors.append(f'Semantics card {k}.traits.{tkey}: must be bool')

    custom_cards_by_id = {
        card['id']: [opt['id'] for opt in card.get('options', [])]
        for card in custom_doc.get('cards', [])
        if isinstance(card, dict) and type(card.get('id')) is int
    }
    semantics_customizable_ids = {
        int(k)
        for k, entry in cards.items()
        if k.isascii() and k.isdigit() and isinstance(entry, dict) and entry.get('availableCustomizations')
    }
    if semantics_customizable_ids != set(custom_cards_by_id):
        missing_cust = sorted(set(custom_cards_by_id) - semantics_customizable_ids)
        extra_cust = sorted(semantics_customizable_ids - set(custom_cards_by_id))
        errors.append(
            f'{CARD_SEMANTICS_FILENAME} customizable card set mismatch: missing={missing_cust[:5]}, extra={extra_cust[:5]}'
        )
    for cid, expected_menu in custom_cards_by_id.items():
        entry = cards.get(str(cid))
        if isinstance(entry, dict) and entry.get('availableCustomizations') != expected_menu:
            errors.append(
                f'Semantics card {cid} availableCustomizations order mismatch: '
                f'{entry.get("availableCustomizations")} != {expected_menu}'
            )

    for k, entry in customizations.items():
        if not isinstance(entry, dict):
            errors.append(f'Semantics customization {k}: must be an object')
            continue
        oid = int(k) if k.isascii() and k.isdigit() else None
        if entry.get('id') != oid:
            errors.append(f'Semantics customization {k}: id field mismatch ({entry.get("id")!r})')
        if not isinstance(entry.get('name'), str) or not entry['name']:
            errors.append(f'Semantics customization {k}: missing name')
        if not isinstance(entry.get('type'), str) or not entry['type']:
            errors.append(f'Semantics customization {k}: missing type')
        if type(entry.get('max')) is not int or entry['max'] < 1:
            errors.append(f'Semantics customization {k}: invalid max {entry.get("max")!r}')
        prices = entry.get('prices')
        if not isinstance(prices, list) or not prices or any(type(p) is not int or p < 0 for p in prices):
            errors.append(f'Semantics customization {k}: invalid prices {prices!r}')
        _check_dsl_obj(entry.get('dsl'), f'Semantics customization {k}.dsl', is_custom=True)
        traits = entry.get('traits')
        if not isinstance(traits, dict):
            errors.append(f'Semantics customization {k}: traits must be an object')
        else:
            for tkey in CUSTOMIZATION_TRAIT_KEYS:
                if tkey not in traits:
                    errors.append(f'Semantics customization {k}.traits: missing {tkey}')
                elif tkey == 'stance_mod':
                    if traits[tkey] not in VALID_STANCE_VALUES:
                        errors.append(f'Semantics customization {k}.traits.stance_mod: invalid {traits[tkey]!r}')
                elif tkey == 'cost_delta':
                    if type(traits[tkey]) is not int:
                        errors.append(f'Semantics customization {k}.traits.cost_delta: must be int')
                elif type(traits[tkey]) is not bool:
                    errors.append(f'Semantics customization {k}.traits.{tkey}: must be bool')

    for card in custom_doc.get('cards', []):
        for opt in card.get('options', []):
            oid = opt.get('id')
            sem_opt = customizations.get(str(oid))
            if not isinstance(sem_opt, dict):
                errors.append(f'Customization catalog option {oid} missing from {CARD_SEMANTICS_FILENAME}')
            elif sem_opt.get('max') != opt.get('max'):
                errors.append(
                    f'Semantics customization {oid} max mismatch: {sem_opt.get("max")} != {opt.get("max")}'
                )
    return errors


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
    parser.add_argument(
        '--build-semantics', action='store_true',
        help='Compile extensions/hif/catalog/hif_card_semantics.json from pinned skill_cards.csv and customizations.csv',
    )
    parser.add_argument('--report-ocr-conflicts', action='store_true', help='Include OCR prefix conflict count in output')
    args = parser.parse_args()

    root = args.root.resolve()
    require_full_sha(args.gakumas_tools_rev, '--gakumas-tools-rev')
    require_full_sha(args.gk_img_rev, '--gk-img-rev')
    if args.gakumasu_diff_rev:
        require_full_sha(args.gakumasu_diff_rev, '--gakumasu-diff-rev')

    summary = {}
    has_action = bool(
        args.skill_cards or args.customizations or args.customize_item_yaml
        or args.fetch or args.sync_maxima or args.build_semantics
    )
    if (args.check and not args.build_semantics) or not has_action:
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

    if args.build_semantics:
        if skill_rows is None or custom_rows is None:
            raise SystemExit('--build-semantics requires --skill-cards and --customizations (or --fetch)')
        semantics_doc = build_card_semantics(root, skill_rows, custom_rows, revision=args.gakumas_tools_rev)
        rendered = format_card_semantics_json(semantics_doc)
        validation_errors = validate_card_semantics(
            semantics_doc,
            read(catalog_dir / 'hif_target_card_catalog.json'),
            read(catalog_dir / 'hif_priority_card_catalog.json'),
            read(catalog_dir / 'hif_priority_card_images.json'),
            read(catalog_dir / 'hif_customization_catalog.json'),
            expected_revision=args.gakumas_tools_rev,
            raw_text=rendered,
        )
        if validation_errors:
            raise SystemExit('Compiled HIF card semantics failed validation:\n' + '\n'.join(validation_errors))
        semantics_path = catalog_dir / CARD_SEMANTICS_FILENAME
        if args.check:
            if not semantics_path.is_file() or semantics_path.read_text(encoding='utf-8') != rendered:
                raise SystemExit('HIF card semantics differ from pinned upstream data')
            summary['check'] = check_catalogs(root)
        else:
            tmp_path = semantics_path.with_suffix(semantics_path.suffix + '.tmp')
            tmp_path.write_text(rendered, encoding='utf-8', newline='\n')
            tmp_path.replace(semantics_path)
        summary['semantics_built'] = {
            'cards': len(semantics_doc['cards']),
            'customizations': len(semantics_doc['customizations']),
            'bytes': len(rendered.encode('utf-8')),
        }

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
