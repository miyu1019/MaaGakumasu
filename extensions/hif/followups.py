"""HIF 出牌编排：规则校验与本战组合状态，不依赖识别与界面。"""
import copy


POLICIES = ('normal', 'reserve_first', 'combo_only')
DRINK_SLOTS = ('before', 'after', 'waiting')


def _drink_list(value, known_drinks, label):
    if (not isinstance(value, list)
            or any(not isinstance(name, str) or name not in known_drinks for name in value)
            or len(set(value)) != len(value)):
        raise ValueError(f'无效饮料: {label}')
    return list(value)


def validate_sequences(rules, known_cards, known_drinks):
    """校验并规范化单职业出牌编排（含后续候选与前后/等待用饮），无效抛 ValueError。"""
    if not isinstance(rules, dict):
        raise ValueError('出牌编排配置不是对象')
    result = {}
    for source, rule in rules.items():
        if source not in known_cards or not isinstance(rule, dict):
            raise ValueError(f'无效起始卡: {source}')
        targets = rule.get('targets')
        if (not isinstance(targets, list)
                or any(not isinstance(key, str) or key not in known_cards or key == source for key in targets)
                or len(set(targets)) != len(targets)):
            raise ValueError(f'无效后续卡: {source}')
        turns = rule.get('wait_turns')
        if type(turns) is not int or not 0 <= turns <= 6:
            raise ValueError(f'无效等待回合: {source}')
        if type(rule.get('wait_after_success')) is not bool:
            raise ValueError(f'无效组合开关: {source}')
        if rule.get('target_policy') not in POLICIES:
            raise ValueError(f'无效后续卡使用方式: {source}')
        drinks = rule.get('drinks', {})
        if not isinstance(drinks, dict) or set(drinks) - {*DRINK_SLOTS, 'targets'}:
            raise ValueError(f'无效编排饮料: {source}')
        slots = {slot: _drink_list(drinks.get(slot, []), known_drinks, f'{source}/{slot}') for slot in DRINK_SLOTS}
        per_target = drinks.get('targets', {})
        if not isinstance(per_target, dict) or set(per_target) - set(targets):
            raise ValueError(f'无效后续卡饮料: {source}')
        target_drinks = {}
        for target in targets:
            entry = per_target.get(target, {})
            if not isinstance(entry, dict) or set(entry) - {'before', 'after'}:
                raise ValueError(f'无效后续卡饮料: {source}/{target}')
            target_drinks[target] = {slot: _drink_list(entry.get(slot, []), known_drinks, f'{source}/{target}/{slot}')
                                     for slot in ('before', 'after')}
        if not targets and slots['waiting']:
            raise ValueError(f'没有后续卡的编排不能设置等待用饮: {source}')
        if not targets and not slots['before'] and not slots['after']:
            raise ValueError(f'空的出牌编排: {source}')
        result[source] = {
            'targets': list(targets), 'wait_turns': turns, 'wait_after_success': rule['wait_after_success'],
            'target_policy': rule['target_policy'], 'drinks': {**slots, 'targets': target_drinks},
        }
    visited, visiting = set(), set()

    def visit(source):
        if source in visiting:
            raise ValueError('组合不能形成循环')
        if source in visited:
            return
        visiting.add(source)
        for target in result.get(source, {}).get('targets', []):
            visit(target)
        visiting.remove(source)
        visited.add(source)
    for source in result:
        visit(source)
    return result


class Followups:
    """本战组合衔接状态；只接收有后续候选的编排。"""

    def __init__(self, rules, *, source_allowed=None):
        self.rules = copy.deepcopy(rules)
        self.source_allowed = source_allowed
        self.active = None
        self.successful = set()
        self.released = set()
        self.bypassed = set()
        self.skips = 0
        self.waiting_attempted = False
        self.full_wait = False

    def ordinary_allowed(self, key, *, source_allowed=None, confirmed_final_turn: bool = False):
        check = source_allowed if source_allowed is not None else self.source_allowed
        # Unknown cards cannot bypass an exclusive/reserved target restriction.
        if key is None:
            return not any(
                self._reserved(source, rule, source_allowed=check, confirmed_final_turn=confirmed_final_turn)
                for source, rule in self.rules.items()
            )
        return not any(
            key in rule['targets']
            and self._reserved(source, rule, source_allowed=check, confirmed_final_turn=confirmed_final_turn)
            for source, rule in self.rules.items()
        )

    def _reserved(self, source, rule, *, source_allowed=None, confirmed_final_turn: bool = False):
        if confirmed_final_turn:
            return False
        check = source_allowed if source_allowed is not None else self.source_allowed
        if callable(check) and not check(source):
            return False
        policy = rule.get('target_policy')
        if policy == 'combo_only':
            return source not in self.bypassed
        return (
            policy == 'reserve_first'
            and source not in self.successful
            and source not in self.released
            and source not in self.bypassed
        )

    def committed(self, key, role):
        if role == 'target':
            self.successful.add(self.active)
            self.released.add(self.active)
            self.active = None
        elif role in ('start', 'repeat'):
            if role == 'start':
                self.active = key
                self.waiting_attempted = False
            self.bypassed.discard(key)
            self.skips = 0
            rule = self.rules[key]
            self.full_wait = key not in self.successful or rule['wait_after_success']
        elif role is None and key in self.rules:
            self.released.add(key)
            self.bypassed.add(key)

    def release(self):
        if self.active:
            self.released.add(self.active)
        self.active = None

    def skipped(self):
        if self.active:
            self.skips += 1
            if self.skips >= self.rules[self.active]['wait_turns']:
                self.release()


def validate_sequences_v2(play_sequences, *, catalog=None):
    """校验 Schema v2 整数主键 play_sequences，并投影为按正式卡名索引的编排规则字典。"""
    from extensions.hif import strategy_v2

    cat = catalog if catalog is not None else strategy_v2.load_catalog()
    errors = strategy_v2._validate_play_sequences(play_sequences, cat, path="battle.play_sequences")
    if errors:
        raise ValueError("; ".join(errors))
    projected = strategy_v2._project_sequences_to_followups(play_sequences, cat)
    base_rules = {
        source: {
            "targets": rule["targets"],
            "wait_turns": rule["wait_turns"],
            "wait_after_success": rule["wait_after_success"],
            "target_policy": rule["target_policy"],
            "drinks": rule["drinks"],
        }
        for source, rule in projected.items()
    }
    validated = validate_sequences(base_rules, set(cat.card_name_to_id), set(cat.drink_name_to_id))
    for source, rule in validated.items():
        rule["id"] = projected[source].get("id", "")
        rule["name"] = projected[source].get("name", "")
        rule["conditions"] = copy.deepcopy(projected[source].get("conditions", []))
    return validated


def followups_from_v2(play_sequences, *, catalog=None):
    """从 Schema v2 play_sequences 构造 (全部编排规则, 含后续候选的 Followups 实例)。"""
    all_rules = validate_sequences_v2(play_sequences, catalog=catalog)
    active_rules = {source: rule for source, rule in all_rules.items() if rule.get("targets")}
    return all_rules, Followups(active_rules)
