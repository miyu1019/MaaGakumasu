"""HIF 出牌决策 mixin（纯逻辑，不依赖 maa，可单独测试）。"""
from __future__ import annotations

import os
import json
import math
import pathlib
import unicodedata
from typing import TYPE_CHECKING, Optional
from collections import Counter

from utils import logger

if TYPE_CHECKING:
    from maa.context import Context

from extensions.hif import hud_vision
from extensions.hif.recovery import state as _hif_recovery
from extensions.hif.followups import Followups, validate_sequences

from . import common
from .common import HifConfigError


class BattleDecisionMixin:
    """HIF 出牌决策：按职业计算优先级、条件规则、使用限制与组合衔接（零 maa 依赖）。"""

    PROFESSION_NODE = "ProduceHIF__ProduceHIFProfessionFlag"
    PROFESSION_BY_MAX_HIT = {
        1: "好调", 2: "集中", 3: "好印象", 4: "元気", 5: "全力", 6: "強気",
    }
    DEFAULT_PROFESSION = "集中"
    _hud_snapshot = None
    _hud_required_metrics = None
    card_hud_rules = None
    _card_played_counts = None
    _sequence_conditions = None
    _card_id_to_key = None
    _followup_skip_epoch = None
    _followup_last_epoch = None

    def _current_hud_snapshot(self) -> hud_vision.BattleHudSnapshot:
        """返回本回合 HUD 快照；独立单测未采样时由已有标量状态即时构造。"""
        snap = getattr(self, "_hud_snapshot", None)
        if isinstance(snap, hud_vision.BattleHudSnapshot):
            return snap
        if snap is not None and (isinstance(snap, dict) or hasattr(snap, "to_dict")):
            return hud_vision.BattleHudSnapshot.from_dict(snap)
        extra_confirmed = bool(getattr(self, "_extra_turn_read_confirmed", False))
        return hud_vision.BattleHudSnapshot(
            remaining_turns=getattr(self, "_last_turn_count", None),
            pointer_state=getattr(self, "_active_pointer_state", None),
            full_power=getattr(self, "_full_power_value", None),
            extra_turn=getattr(self, "_pending_extra_turns", None) if extra_confirmed else None,
            additional_card_uses=getattr(snap, "additional_card_uses", None) if snap is not None else None,
            double_card_effect=getattr(snap, "double_card_effect", None) if snap is not None else None,
        )

    def _card_key_from_id(self, card_id) -> Optional[str]:
        if not isinstance(card_id, int) or isinstance(card_id, bool):
            return None
        mapping = getattr(self, "_card_id_to_key", None) or {}
        return mapping.get(card_id)

    @staticmethod
    def _load_card_id_map() -> dict[int, str]:
        """加载 489 张卡牌的整数 card_id -> 日文正式卡名映射（优先复用 strategy_v2 目录，否则读 hif_priority_card_images.json）。"""
        catalog_loader = getattr(common, "load_strategy_catalog", None)
        if callable(catalog_loader):
            try:
                cat = catalog_loader()
                id_to_name = getattr(cat, "card_id_to_name", None)
                if isinstance(id_to_name, dict) and id_to_name:
                    return {
                        int(cid): str(name)
                        for cid, name in id_to_name.items()
                        if isinstance(cid, int) and not isinstance(cid, bool) and isinstance(name, str) and name
                    }
            except (OSError, ValueError, TypeError) as exc:
                logger.warning(f"HIF strategy_v2 卡牌ID目录读取失败，回退本地映射: {exc!r}")
        images_path = pathlib.Path(common.EXT_DIR) / "catalog" / "hif_priority_card_images.json"
        try:
            data = json.loads(images_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(f"HIF卡牌ID映射读取失败: {exc!r}")
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            int(cid): key
            for key, cid in data.items()
            if isinstance(key, str) and key and isinstance(cid, int) and not isinstance(cid, bool)
        }

    def _sequence_hud_allowed(self, start_key: Optional[str]) -> bool:
        """判断起始卡对应出牌编排的 HUD 触发条件是否满足（无条件时默认放行）。"""
        if not start_key:
            return True
        conds = (getattr(self, "_sequence_conditions", None) or {}).get(start_key)
        if not conds:
            return True
        return hud_vision.evaluate_conditions(conds, self._current_hud_snapshot(), mode="all")

    def _final_turn_extra_confirmed_clear(self) -> bool:
        """确认无待兑现额外回合（与 BattleDrinkMixin 语义对齐，支持纯决策单测独立运行）。"""
        if getattr(self, "_extra_rollover_reserve", None):
            return False
        if getattr(self, "_extra_rollover_seen", None):
            return False
        pending = getattr(self, "_pending_extra_turns", None)
        if pending is not None and not isinstance(pending, bool) and pending > 0:
            return False
        if getattr(self, "_extra_turn_read_confirmed", False):
            return pending == 0 and not isinstance(pending, bool)
        extra_state_active = (
            getattr(self, "_extra_turn_state_active", False)
            or getattr(self, "_extra_turn_ever_checked", False)
            or getattr(self, "_last_turn_count", None) is not None
            or pending is not None
            or self._current_rollover_epoch() > 0
        )
        return not extra_state_active

    def _is_confirmed_final_turn(self) -> bool:
        """剩余 1 回合且已确认无额外回合（已无下一回合）。"""
        turn = getattr(self, "_last_turn_count", None)
        return type(turn) is int and turn == 1 and bool(self._final_turn_extra_confirmed_clear())

    def _sequence_reserve_allowed(self, start_key: Optional[str]) -> bool:
        """判断编排当前是否应锁留后续目标卡：末回合无额外回合时解除 reserve_first；有条件编排在未满足或起始卡空打后不锁卡。"""
        if not start_key:
            return True
        state = getattr(self, "_followups", None)
        if (
            self._is_confirmed_final_turn()
            and state is not None
            and isinstance(state.rules.get(start_key), dict)
            and state.rules[start_key].get("target_policy") == "reserve_first"
        ):
            return False
        conds = (getattr(self, "_sequence_conditions", None) or {}).get(start_key)
        if not conds:
            return True
        if not hud_vision.evaluate_conditions(conds, self._current_hud_snapshot(), mode="all"):
            return False
        if state is not None:
            if start_key in getattr(state, "bypassed", ()):
                return False
            played = int((getattr(self, "_card_played_counts", None) or {}).get(start_key, 0))
            if (
                played > 0
                and state.active != start_key
                and start_key not in state.successful
                and start_key not in state.released
            ):
                return False
        return True

    def _load_v2_profession_view(
        self,
        profession: str,
        *,
        legacy_path: str,
        default_legacy_name: str,
    ) -> Optional[dict]:
        """懒接 common.load_profession_view；未启用或单测重定向旧路径时返回 None。"""
        loader = getattr(common, "load_profession_view", None)
        if not callable(loader):
            return None
        return loader(
            profession,
            legacy_path=legacy_path,
            default_legacy_name=default_legacy_name,
        )

    @staticmethod
    def _parse_priority_number(raw_val) -> Optional[int | float]:
        if (
            isinstance(raw_val, (int, float))
            and not isinstance(raw_val, bool)
            and math.isfinite(float(raw_val))
            and raw_val >= 0
        ):
            if type(raw_val) is int:
                return raw_val
            fv = float(raw_val)
            rounded = round(fv)
            return int(rounded) if abs(fv - rounded) <= 1e-9 else fv
        return None

    def _apply_strategy_v2_battle(
        self,
        battle_cfg: dict,
        *,
        card_id_to_key: Optional[dict[int, str]] = None,
    ) -> None:
        """应用 strategy_v2 的 battle 配置或投影视图（支持 card_name/card_id、priority_values、priority_boost/override 与编排条件）。"""
        if not isinstance(battle_cfg, dict):
            raise HifConfigError("HIF strategy_v2 战斗策略不是对象")
        id_map = card_id_to_key if card_id_to_key is not None else (getattr(self, "_card_id_to_key", None) or {})
        if card_id_to_key is not None:
            self._card_id_to_key = dict(card_id_to_key)

        if isinstance(battle_cfg.get("priority_entries"), list):
            new_priority = {}
            for idx, entry in enumerate(battle_cfg["priority_entries"]):
                if not isinstance(entry, dict):
                    continue
                key = entry.get("key") or entry.get("card_name") or id_map.get(entry.get("card_id"))
                if key and key not in new_priority:
                    pr = self._parse_priority_number(entry.get("priority"))
                    new_priority[key] = pr if pr is not None else idx
            self.priority_index = new_priority
        elif isinstance(battle_cfg.get("priority_card_names"), list):
            self.priority_index = {
                key: idx
                for idx, key in enumerate(dict.fromkeys(k for k in battle_cfg["priority_card_names"] if isinstance(k, str) and k))
            }
        elif "priority_card_ids" in battle_cfg:
            raw_ids = battle_cfg["priority_card_ids"]
            if not isinstance(raw_ids, list):
                raise HifConfigError("HIF strategy_v2 priority_card_ids 必须为数组")
            raw_pvals = battle_cfg.get("priority_values")
            pvals = raw_pvals if isinstance(raw_pvals, dict) else {}
            new_priority = {}
            for idx, cid in enumerate(raw_ids):
                key = id_map.get(cid) if isinstance(cid, int) and not isinstance(cid, bool) else None
                if key and key not in new_priority:
                    pr = self._parse_priority_number(pvals.get(str(cid)))
                    new_priority[key] = pr if pr is not None else idx
            self.priority_index = new_priority

        default_unknown = 8 if self.profession == "全力" else 11
        if "unknown_priority" in battle_cfg:
            unknown = battle_cfg["unknown_priority"]
            if isinstance(unknown, (int, float)) and not isinstance(unknown, bool) and math.isfinite(float(unknown)) and unknown >= 0:
                self.unknown_priority = unknown
            else:
                self.unknown_priority = default_unknown

        pref = battle_cfg.get("unconfigured_card_preference")
        valid_pref = (
            isinstance(pref, dict)
            and pref.get("mode", "none") in ("none", "mental", "active", "remaining_turns")
            and pref.get("early", "mental") in ("none", "mental", "active")
            and pref.get("late", "active") in ("none", "mental", "active")
            and type(pref.get("remaining_turns_lte", 3)) is int
            and 1 <= pref.get("remaining_turns_lte", 3) <= 99
            and type(pref.get("prefer_upgraded", False)) is bool
            and not set(pref) - {"mode", "early", "late", "remaining_turns_lte", "prefer_upgraded"}
        )
        resolved_pref = dict(pref) if valid_pref else None
        policy = battle_cfg.get("unconfigured_card_policy")
        if policy == "smart":
            policy = "default"
        if isinstance(policy, str) and policy in ("default", "none", "mental", "active", "remaining_turns"):
            policy_mode = "none" if policy in ("default", "none") else policy
            if resolved_pref is None:
                resolved_pref = {"mode": policy_mode}
            elif policy_mode != "none":
                resolved_pref["mode"] = policy_mode
        if resolved_pref is not None:
            self.unconfigured_card_preference = resolved_pref

        if isinstance(battle_cfg.get("no_extra_turn_names"), list):
            self.no_extra_turn_keys = {k for k in battle_cfg["no_extra_turn_names"] if isinstance(k, str) and k}
        elif isinstance(battle_cfg.get("no_extra_turn_card_ids"), list):
            self.no_extra_turn_keys = {
                key
                for cid in battle_cfg["no_extra_turn_card_ids"]
                if isinstance(cid, int) and not isinstance(cid, bool) and (key := id_map.get(cid))
            }

        if self.profession in ("全力", "強気"):
            if isinstance(battle_cfg.get("hold_priority_names"), list):
                self.hold_priority_keys = list(
                    dict.fromkeys(k for k in battle_cfg["hold_priority_names"] if isinstance(k, str) and k.strip())
                )
            elif isinstance(battle_cfg.get("hold_priority_card_ids"), list):
                self.hold_priority_keys = list(
                    dict.fromkeys(
                        key
                        for cid in battle_cfg["hold_priority_card_ids"]
                        if isinstance(cid, int) and not isinstance(cid, bool) and (key := id_map.get(cid))
                    )
                )
            if isinstance(battle_cfg.get("hold_priority_ordered"), bool):
                self.hold_priority_ordered = battle_cfg["hold_priority_ordered"]
        else:
            self.hold_priority_keys, self.hold_priority_ordered = [], False

        parsed_rules: dict[str, list[dict]] = {}
        raw_rules = battle_cfg.get("card_rules") or []
        if not isinstance(raw_rules, list):
            raise HifConfigError("HIF strategy_v2 card_rules 必须为数组")
        for idx, rule in enumerate(raw_rules):
            if not isinstance(rule, dict):
                raise HifConfigError(f"HIF card_rules 第{idx + 1}条不是对象")
            key = rule.get("card_name") or rule.get("key")
            if not isinstance(key, str) or not key:
                key = id_map.get(rule.get("card_id"))
            if not key:
                continue
            raw_boost = rule.get("priority_boost")
            boost = 0 if raw_boost is None else raw_boost
            if not isinstance(boost, (int, float)) or isinstance(boost, bool):
                raise HifConfigError(f"HIF card_rules「{key}」priority_boost 无效: {raw_boost!r}")
            override = rule.get("priority_override")
            if override is not None and (
                not isinstance(override, (int, float)) or isinstance(override, bool) or override < 0
            ):
                raise HifConfigError(f"HIF card_rules「{key}」priority_override 无效: {override!r}")
            max_uses = rule.get("max_uses_per_battle")
            if max_uses is not None and (not isinstance(max_uses, int) or isinstance(max_uses, bool) or max_uses < 1):
                raise HifConfigError(f"HIF card_rules「{key}」max_uses_per_battle 无效: {max_uses!r}")
            raw_gate = rule.get("gate")
            if raw_gate is not None and not isinstance(raw_gate, bool):
                raise HifConfigError(f"HIF card_rules「{key}」gate 无效: {raw_gate!r}")
            conds = rule.get("conditions") or []
            errors = hud_vision.validate_hud_conditions(conds)
            if errors:
                raise HifConfigError(f"HIF card_rules「{key}」HUD条件无效: {'; '.join(errors)}")
            parsed_rules.setdefault(key, []).append({
                "key": key,
                "card_id": rule.get("card_id"),
                "priority_boost": boost,
                "priority_override": override,
                "max_uses_per_battle": max_uses,
                "conditions": list(conds),
                "gate": raw_gate if isinstance(raw_gate, bool) else None,
            })
        self.card_hud_rules = parsed_rules

        seq_conds = dict(getattr(self, "_sequence_conditions", None) or {})
        raw_followups = battle_cfg.get("followup_rules")
        if isinstance(raw_followups, dict):
            for start_key, rule in raw_followups.items():
                if not isinstance(rule, dict):
                    continue
                conds = rule.get("conditions") or []
                if not conds:
                    continue
                errors = hud_vision.validate_hud_conditions(conds)
                if errors:
                    raise HifConfigError(f"HIF followup_rules「{start_key}」HUD条件无效: {'; '.join(errors)}")
                seq_conds[start_key] = list(conds)
        raw_seqs = battle_cfg.get("play_sequences") or []
        if isinstance(raw_seqs, list):
            for seq in raw_seqs:
                if not isinstance(seq, dict):
                    continue
                conds = seq.get("conditions") or []
                if not conds:
                    continue
                errors = hud_vision.validate_hud_conditions(conds)
                if errors:
                    raise HifConfigError(f"HIF play_sequences「{seq.get('id', '?')}」HUD条件无效: {'; '.join(errors)}")
                start_key = seq.get("start_key") or id_map.get(seq.get("source_card_id"))
                if not start_key:
                    for step in seq.get("steps") or ():
                        if isinstance(step, dict) and step.get("kind") == "card":
                            start_key = step.get("card_name") or step.get("key") or id_map.get(step.get("card_id"))
                            if start_key:
                                break
                if start_key:
                    seq_conds[start_key] = list(conds)
        self._sequence_conditions = seq_conds
        self._hud_required_metrics = None

    def _load_hif_sequences(self) -> None:
        """读取当前职业的出牌编排：优先接入 strategy_v2 职业视图，未启用时兼容旧版配置。"""
        self._sequence_conditions = {}
        self._hud_required_metrics = None
        self._followup_skip_epoch = None
        self._followup_last_epoch = None
        try:
            v2_view = self._load_v2_profession_view(
                self.profession,
                legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
                default_legacy_name="cards_priority.json",
            )
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(f'HIF出牌编排: strategy_v2 读取失败，本战不按编排衔接和用饮；原因={exc}')
            self._sequences = {}
            self._followups = Followups({})
            return

        try:
            # 保持 v1 路径下「个人配置 → 卡目录 → 饮料目录」的原始读取顺序，兼容旧单测文件流打桩。
            config = None if v2_view is not None else common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
            with open(common.HIF_PRIORITY_CATALOG_PATH, encoding='utf-8') as file:
                catalog = json.load(file)
            with open(common.HIF_DRINK_CATALOG_PATH, encoding='utf-8') as file:
                drinks = {item['name'] for item in json.load(file)['drinks']}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HifConfigError(f'HIF出牌编排配置读取失败: {exc}') from exc

        if v2_view is not None:
            raw_prof = (v2_view.get("battle") or {}).get("followup_rules") or {}
        else:
            if 'followup_profiles' in config:
                common._hif_note_incompatible('后续卡')
            profiles = config.get('play_sequence_profiles', {})
            if not isinstance(profiles, dict):
                logger.warning('HIF出牌编排: 本职业配置无效，本战不按编排衔接和用饮，出牌优先级与使用限制照常；原因=出牌编排配置不是对象')
                self._sequences = {}
                self._followups = Followups({})
                return
            raw_prof = profiles.get(self.profession, {})

        try:
            cleaned_prof = raw_prof
            if isinstance(raw_prof, dict):
                cleaned_prof = {}
                for start_key, rule in raw_prof.items():
                    if isinstance(rule, dict):
                        if 'conditions' in rule:
                            conds = rule['conditions']
                            errors = hud_vision.validate_hud_conditions(conds)
                            if errors:
                                raise ValueError(f'编排「{start_key}」HUD条件无效: {"; ".join(errors)}')
                            if conds:
                                self._sequence_conditions[start_key] = list(conds)
                        cleaned_prof[start_key] = {
                            k: v for k, v in rule.items() if k not in ('conditions', 'id', 'name')
                        }
                    else:
                        cleaned_prof[start_key] = rule
            sequences = validate_sequences(cleaned_prof, catalog, drinks)
        except ValueError as exc:
            logger.warning(f'HIF出牌编排: 本职业配置无效，本战不按编排衔接和用饮，出牌优先级与使用限制照常；原因={exc}')
            sequences = {}
            self._sequence_conditions = {}
        self._sequences = sequences
        self._followups = Followups(
            {key: rule for key, rule in sequences.items() if rule['targets']},
            source_allowed=self._sequence_reserve_allowed,
        )

    def _current_rollover_epoch(self) -> int:
        epoch = getattr(self, "_rollover_epoch", None)
        if isinstance(epoch, int) and not isinstance(epoch, bool):
            return epoch
        turn_epoch = getattr(self, "_turn_epoch", None)
        if isinstance(turn_epoch, int) and not isinstance(turn_epoch, bool):
            return turn_epoch
        return 0

    def _observe_followup_turn(self, turn) -> None:
        current_epoch = self._current_rollover_epoch()
        if self._followups is None or self._followup_skip_turn is None:
            self._followup_skip_epoch = None
            self._followup_last_epoch = current_epoch
            return
        if turn is None:
            return
        skip_epoch = self._followup_skip_epoch
        if skip_epoch is None:
            last_epoch = self._followup_last_epoch
            skip_epoch = last_epoch if last_epoch is not None else current_epoch
            self._followup_skip_epoch = skip_epoch
        rollover_advanced = current_epoch > skip_epoch
        if turn < self._followup_skip_turn or getattr(self, "_extra_turn_transition", False) or rollover_advanced:
            source = self._followups.active
            self._followups.skipped()
            logger.info(f'HIF组合: {source} 已确认空过，等待计数={self._followups.skips}')
            self._followup_skip_turn = None
            self._followup_skip_deadline = None
            self._followup_skip_epoch = None
            self._followup_last_epoch = current_epoch

    @classmethod
    def _load_hif_profession(cls, context: Context) -> str:
        """读取前台角色职业；无效或缺失时使用现有的集中职业。"""
        try:
            node = context.get_node_data(cls.PROFESSION_NODE)
            if node and node.get("max_hit") is not None:
                profession = cls.PROFESSION_BY_MAX_HIT.get(int(node["max_hit"]))
                if profession:
                    return profession
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF角色职业读取异常: {e!r}，使用{cls.DEFAULT_PROFESSION}")
        return cls.DEFAULT_PROFESSION

    def _load_config(self, profession: str = DEFAULT_PROFESSION) -> None:
        """按当前职业加载卡名、模板和出牌优先级；优先接入 strategy_v2 职业视图，未启用时兼容旧版配置。"""
        try:
            v2_view = self._load_v2_profession_view(
                profession,
                legacy_path=common.CARDS_PRIORITY_CONFIG_PATH,
                default_legacy_name="cards_priority.json",
            )
        except (OSError, ValueError, TypeError) as exc:
            raise HifConfigError(f"HIF strategy_v2 配置读取失败: {exc}") from exc

        if v2_view is not None:
            self.profession = profession
            self.fallback = "suggestion"
            self.unconfigured_card_preference = {}
            self.conditional_priority_rules = {}
            self.use_conditions = {}
            self.no_extra_turn_keys = set()
            self.hold_priority_keys, self.hold_priority_ordered = [], False
            self.priority_index = {}
            self.unknown_priority = 8 if profession == "全力" else 11
            self._hif_card_types = {}
            try:
                with open(os.path.join(common.EXT_DIR, "catalog", "hif_target_card_catalog.json"), encoding="utf-8") as f:
                    self._hif_card_types = {self._hif_card_name(card["name"]): card["type"] for card in json.load(f)}
            except (OSError, ValueError, KeyError, TypeError) as e:
                logger.warning(f"HIF卡牌类型目录读取失败: {e}，本次不应用类型偏好")
            try:
                with open(common.HIF_PRIORITY_CATALOG_PATH, encoding="utf-8") as f:
                    catalog = json.load(f)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning(f"HIF卡目录读取失败: {e}，使用当前优先级表识别")
                catalog = {}
            self._merge_catalog_card_types(catalog)
            self._card_id_to_key = self._load_card_id_map()
            self.card_hud_rules = {}
            self._sequence_conditions = {}
            battle_view = v2_view.get("battle") or {}
            if isinstance(battle_view.get("fallback"), str):
                self.fallback = battle_view["fallback"]
            self._apply_strategy_v2_battle(battle_view)
            self._hif_name_index = {}
            for key in dict.fromkeys([*self.priority_index, *catalog]):
                if key:
                    self._hif_name_index.setdefault(self._hif_card_name(key), [key])
            return

        try:
            cfg = common._hif_load_personal_config(common.CARDS_PRIORITY_CONFIG_PATH)
        except (OSError, json.JSONDecodeError) as e:
            raise HifConfigError(f'HIF基础出牌策略无法读取: {e}') from e

        if not isinstance(cfg, dict):
            raise HifConfigError('HIF基础出牌策略不是对象')
        self.fallback = cfg.get("fallback", "suggestion")

        profiles = cfg.get("priority_profiles", {}) or {}
        if not isinstance(profiles, dict):
            raise HifConfigError('HIF基础出牌优先级结构无效')
        if "priority" in cfg:
            common._hif_note_incompatible("出牌优先级")
        priority = profiles.get(profession)
        using_default = priority is None
        if using_default:
            priority = profiles.get(self.DEFAULT_PROFESSION, []) or []
        if profession != self.DEFAULT_PROFESSION and using_default:
            logger.warning(f"HIF角色职业={profession}不存在优先级表，沿用{self.DEFAULT_PROFESSION}")
        if not isinstance(priority, list) or any(not isinstance(item, dict) for item in priority):
            raise HifConfigError('HIF基础出牌优先级不是卡牌列表')

        self.profession = profession
        self.unconfigured_card_preference = {}
        preference = (cfg.get("unconfigured_card_preference_profiles") or {}).get(profession, {})
        if isinstance(preference, dict) and (
            preference.get("mode", "none") in ("none", "mental", "active", "remaining_turns")
            and preference.get("early", "mental") in ("none", "mental", "active")
            and preference.get("late", "active") in ("none", "mental", "active")
            and type(preference.get("remaining_turns_lte", 3)) is int
            and 1 <= preference.get("remaining_turns_lte", 3) <= 99
            and type(preference.get("prefer_upgraded", False)) is bool
            and not set(preference) - {"mode", "early", "late", "remaining_turns_lte", "prefer_upgraded"}
        ):
            self.unconfigured_card_preference = preference
        else:
            logger.warning(f"HIF未配置卡偏好无效: {preference!r}，沿用无偏好")
        self._hif_card_types = {}
        try:
            with open(os.path.join(common.EXT_DIR, "catalog", "hif_target_card_catalog.json"), encoding="utf-8") as f:
                self._hif_card_types = {self._hif_card_name(card["name"]): card["type"] for card in json.load(f)}
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.warning(f"HIF卡牌类型目录读取失败: {e}，本次不应用类型偏好")
        default_unknown = 8 if profession == "全力" else 11
        unknown = (cfg.get("unknown_priority_profiles") or {}).get(profession, default_unknown)
        if isinstance(unknown, (int, float)) and not isinstance(unknown, bool) and unknown >= 0:
            self.unknown_priority = unknown
        else:
            logger.warning(f"HIF兜底优先级无效: {unknown!r}，沿用{default_unknown}")
            self.unknown_priority = default_unknown
        rules = (cfg.get("conditional_priority_profiles") or {}).get(profession, {})
        self.conditional_priority_rules = rules if isinstance(rules, dict) else {}
        self.hold_priority_keys, self.hold_priority_ordered = self._parse_hold_priority(cfg, profession)
        excluded = (cfg.get('no_extra_turn_profiles') or {}).get(profession, [])
        self.no_extra_turn_keys = {key for key in excluded if isinstance(key, str) and key} if isinstance(excluded, list) else set()
        conditions = {}
        condition_profiles = cfg.get("use_condition_profiles") or {}
        if not isinstance(condition_profiles, dict):
            raise HifConfigError('HIF职业使用限制不是对象')
        configured = condition_profiles.get(profession, {})
        if not isinstance(configured, dict):
            raise HifConfigError('HIF卡牌使用限制结构无效，不能忽略限制继续')
        for key, clauses in configured.items():
            if not isinstance(clauses, list) or len(clauses) > 3 or any(
                not isinstance(clause, dict)
                or not clause
                or set(clause) - {"state", "remaining_turns_lte", "conditions"}
                or ("state" in clause and (
                    profession not in ("全力", "強気")
                    or clause["state"] not in ("全力", "強気", "温存")
                ))
                or ("remaining_turns_lte" in clause and (
                    not isinstance(clause["remaining_turns_lte"], int)
                    or isinstance(clause["remaining_turns_lte"], bool)
                    or not 1 <= clause["remaining_turns_lte"] <= 99
                ))
                or ("conditions" in clause and (
                    not isinstance(clause["conditions"], list)
                    or not clause["conditions"]
                    or bool(hud_vision.validate_hud_conditions(clause["conditions"]))
                ))
                for clause in clauses
            ):
                logger.warning(f"HIF卡牌使用限制无效: 职业={profession}, 卡牌={key}, 条件={clauses!r}")
                raise HifConfigError(f'HIF卡牌使用限制无效: {key}')
            conditions[key] = clauses
        self.use_conditions = conditions
        self.priority_index = {}
        for i, entry in enumerate(priority):
            key = entry.get("key")
            if not key:
                continue
            self.priority_index[key] = entry.get("priority", i)
        try:
            with open(common.HIF_PRIORITY_CATALOG_PATH, encoding="utf-8") as f:
                catalog = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"HIF卡目录读取失败: {e}，使用当前优先级表识别")
            catalog = {}
        self._merge_catalog_card_types(catalog)
        self._card_id_to_key = self._load_card_id_map()
        self.card_hud_rules = {}
        self._hud_required_metrics = None
        card_rule_profiles = cfg.get("card_rules_profiles")
        if isinstance(card_rule_profiles, dict) and profession in card_rule_profiles:
            self._apply_strategy_v2_battle({"card_rules": card_rule_profiles[profession]})
        self._hif_name_index = {}
        for key in dict.fromkeys([*(entry.get("key") for entry in priority), *catalog]):
            if key:
                self._hif_name_index.setdefault(self._hif_card_name(key), [key])

    @staticmethod
    def _parse_hold_priority(cfg: dict, profession: str) -> tuple[list, bool]:
        """读取全力/強気的「保留」名单与是否按顺序；缺失或无效时为空名单、先找到先保留。"""
        if profession not in ("全力", "強気"):
            return [], False
        rule = (cfg.get("hold_priority_profiles") or {}).get(profession, {})
        cards = rule.get("cards", []) if isinstance(rule, dict) else None
        if not isinstance(cards, list) or not isinstance(rule.get("ordered", False), bool):
            logger.warning(f"HIF保留配置无效: {rule!r}，按空名单处理")
            return [], False
        keys = list(dict.fromkeys(key for key in cards if isinstance(key, str) and key.strip()))
        return keys, rule.get("ordered", False)

    @staticmethod
    def _hif_card_name(text: str) -> str:
        return "".join(unicodedata.normalize("NFKC", text or "").split()).rstrip("+")

    @staticmethod
    def _hif_title_upgraded(text: str, *, complete: bool = False) -> Optional[bool]:
        title = "".join(unicodedata.normalize("NFKC", text or "").split())
        return True if title.endswith("+") else False if title and complete else None

    def _merge_catalog_card_types(self, catalog) -> None:
        """从优先级卡目录补齐目标卡目录缺失的卡种（如 眠気 的 trouble）。"""
        if not isinstance(catalog, dict):
            return
        for key, meta in catalog.items():
            if not isinstance(key, str) or not isinstance(meta, dict):
                continue
            card_type = meta.get("type")
            base = self._hif_card_name(key)
            if base and isinstance(card_type, str) and card_type:
                self._hif_card_types.setdefault(base, card_type)

    def _is_unconfigured_trouble(self, key: Optional[str]) -> bool:
        """未显式配置在 priority_index 中的 trouble 障碍卡（如 眠気）须严格沉底。"""
        if not key or key in self.priority_index:
            return False
        card_types = getattr(self, "_hif_card_types", None) or {}
        return card_types.get(self._hif_card_name(key)) == "trouble"

    @staticmethod
    def _upgraded_sort_rank(upgraded) -> int:
        """强化标记三档排序：明确强化(0) < 未知/遮挡(1) < 明确未强化(2)。"""
        if upgraded is True:
            return 0
        if upgraded is False:
            return 2
        return 1

    @staticmethod
    def _upgraded_log_value(upgraded) -> str:
        if upgraded is True:
            return "True"
        if upgraded is False:
            return "False"
        return "未知"

    def _prefer_unconfigured_card(self, best: dict, candidates: list, remaining_turns: Optional[int]) -> dict:
        """保留卡名优先级；未配置卡应用类型偏好，同名已配置卡可优先强化。"""
        rule = self.unconfigured_card_preference
        upgraded = rule.get("prefer_upgraded", False)
        if best["key"] in self.priority_index:
            if not upgraded:
                return best
            return min(
                (card for card in candidates if card["key"] == best["key"]),
                key=lambda card: (self._upgraded_sort_rank(card.get("upgraded")), -card["conf"]),
            )
        preferred = rule.get("mode", "none")
        if preferred == "remaining_turns":
            preferred = (rule.get("late", "active") if remaining_turns <= rule.get("remaining_turns_lte", 3)
                         else rule.get("early", "mental")) if remaining_turns is not None else "none"
        if preferred == "none" and not upgraded:
            return best
        rank = self._full_power_priority(best, remaining_turns)[1]
        pool = [card for card in candidates if card["key"] not in self.priority_index
                and self._full_power_priority(card, remaining_turns)[1] == rank]

        def preference(card):
            card_type = self._hif_card_types.get(self._hif_card_name(card["key"])) if card["key"] else None
            return (
                1 if self._is_unconfigured_trouble(card["key"]) else 0,
                0 if card["key"] else 1,
                0 if preferred == "none" or card_type == preferred else 1,
                self._upgraded_sort_rank(card.get("upgraded")) if upgraded else 0,
                -card["conf"],
            )

        selected = min(pool, key=preference)
        selected_upgraded = selected.get("upgraded")
        self._hif_log_changed(
            "unconfigured",
            f"HIF未配置卡偏好: 类型={preferred}, 优先强化={upgraded}, 剩余回合={remaining_turns}, "
            f"选择={self._card_label(selected['key'], selected_upgraded)}, 强化={self._upgraded_log_value(selected_upgraded)}",
        )
        return selected

    def _hif_name_key(self, text: str, *, partial: bool = False) -> Optional[str]:
        name = self._hif_card_name(text)
        keys = self._hif_name_index.get(name, [])
        # 强化符号在标题末尾；「アドリブ+」不是「アドリブの基本」的截断前缀。
        complete = "".join(unicodedata.normalize("NFKC", text or "").split()).endswith("+")
        if partial and not complete and (keys or len(name) >= 3):
            keys = [key for base, entries in self._hif_name_index.items()
                    if base.startswith(name) for key in entries]
        return keys[0] if len(keys) == 1 else None

    def _card_label(self, key: Optional[str], upgraded: Optional[bool] = None) -> str:
        if not key:
            return "暂未识别"
        if upgraded is False:
            return key.rstrip("+")
        return key

    def _hif_log_changed(self, slot: str, message: str, signature=None, level: str = "info") -> None:
        """同一来源内容不变时不重复写日志；内容变化时附上期间省略的次数。"""
        cache = self.__dict__.setdefault("_hif_log_last", {})
        signature = message if signature is None else signature
        last = cache.get(slot)
        if last is not None and last[0] == signature:
            last[1] += 1
            return
        if last is not None and last[1]:
            message += f"（上一条重复{last[1]}次已省略）"
        cache[slot] = [signature, 0]
        # loguru 记录调用方位置，而不是本工具函数。
        target = logger.opt(depth=1) if type(logger).__module__.startswith("loguru") else logger
        log_fn = getattr(target, level, None)
        if callable(log_fn):
            log_fn(message)

    def _hif_log_reset(self, *slots: str) -> None:
        """清除去重记录；不传参数时全部清除。"""
        cache = self.__dict__.setdefault("_hif_log_last", {})
        for slot in slots or list(cache):
            cache.pop(slot, None)

    def _hif_priority_source(self, key: Optional[str]) -> str:
        if not key:
            return "兜底（暂未识别）"
        if self._is_unconfigured_trouble(key):
            return "障碍卡沉底"
        return "卡牌配置" if key in self.priority_index else "兜底（未单独配置）"

    def _apply_card_hud_priority_boosts(
        self,
        key: Optional[str],
        effective: int | float,
        reason: str,
        snapshot: hud_vision.BattleHudSnapshot,
    ) -> tuple[int | float, str]:
        """叠加 strategy_v2 card_rules 中的 HUD 条件 priority_boost（正值提权、负值降权）。"""
        if not key:
            return effective, reason
        rules = (getattr(self, "card_hud_rules", None) or {}).get(key)
        if not rules:
            return effective, reason
        applied = []
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            raw_boost = rule.get("priority_boost")
            boost = 0 if raw_boost is None else raw_boost
            override = rule.get("priority_override")
            has_boost = isinstance(boost, (int, float)) and not isinstance(boost, bool) and boost != 0
            has_override = (
                override is not None
                and isinstance(override, (int, float))
                and not isinstance(override, bool)
                and override >= 0
            )
            if not has_boost and not has_override:
                continue
            conds = rule.get("conditions") or []
            if hud_vision.validate_hud_conditions(conds):
                continue
            if hud_vision.evaluate_conditions(conds, snapshot, mode="all"):
                if has_override:
                    effective = override
                    applied.append(f"覆写={override:g}")
                if has_boost:
                    effective -= boost
                    applied.append(f"{boost:+g}")
        if not applied:
            return effective, reason
        boost_note = f"HUD提权({','.join(applied)})"
        return effective, boost_note if reason == "未设置" else f"{reason}; {boost_note}"

    def _full_power_priority(self, card: dict, remaining_turns: Optional[int]) -> tuple:
        """返回基础优先级、生效优先级和条件优先级状态。"""
        key = card["key"]
        if self._is_unconfigured_trouble(key):
            return float("inf"), float("inf"), "未设置"
        base = self.priority_index.get(key, self.unknown_priority) if key else self.unknown_priority
        snapshot = self._current_hud_snapshot()
        if remaining_turns is not None and snapshot.remaining_turns != remaining_turns:
            snapshot = hud_vision.BattleHudSnapshot.from_dict({
                **snapshot.to_dict(),
                "remaining_turns": remaining_turns,
            })
        rule = self.conditional_priority_rules.get(key) if key else None
        if not isinstance(rule, dict):
            effective, reason = self._apply_card_hud_priority_boosts(key, base, "未设置", snapshot)
            return base, effective, reason
        def _invalid_rule():
            effective, summary = self._apply_card_hud_priority_boosts(key, base, "规则无效", snapshot)
            return base, effective, summary

        value = rule.get("priority")
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            return _invalid_rule()
        checks = []
        descriptions = []
        bounds = []
        for field, symbol in (('remaining_turns_gte', '≥'), ('remaining_turns_lte', '≤')):
            if field not in rule:
                continue
            limit = rule[field]
            if type(limit) is not int or limit < 0:
                return _invalid_rule()
            bounds.append((symbol, limit))
        if bounds:
            if len(bounds) == 2 and bounds[0][1] > bounds[1][1]:
                return _invalid_rule()
            checks.append(remaining_turns is not None and all(
                remaining_turns >= limit if symbol == '≥' else remaining_turns <= limit
                for symbol, limit in bounds))
            descriptions.append('且'.join(f'剩余回合{symbol}{limit}' for symbol, limit in bounds))
        power_limit = rule.get("full_power_lt")
        if self.profession in ("全力", "強気") and isinstance(power_limit, int) and not isinstance(power_limit, bool) and power_limit >= 0:
            checks.append(self._full_power_value is not None and self._full_power_value < power_limit)
            descriptions.append(f"全力值<{power_limit}")
        if "pointer_states" in rule and self.profession in ("全力", "強気"):
            states = rule["pointer_states"]
            if (not isinstance(states, list) or not states or len(set(states)) != len(states)
                    or any(state not in ("全力", "強気", "温存") for state in states)):
                return _invalid_rule()
            checks.append(self._active_pointer_state in states)
            descriptions.append(f"指针={'/'.join(states)}")
        if "conditions" in rule:
            conds = rule["conditions"]
            if not isinstance(conds, list) or not conds or hud_vision.validate_hud_conditions(conds):
                return _invalid_rule()
            checks.append(hud_vision.evaluate_conditions(conds, snapshot, mode="all"))
            descriptions.append(f"HUD条件({len(conds)}项)")
        mode = rule.get("mode", "any")
        if not checks or mode not in ("any", "all"):
            return _invalid_rule()
        matched = any(checks) if mode == "any" else all(checks)
        reason = (" 或 " if mode == "any" else " 且 ").join(descriptions)
        hits = "、".join(label for label, hit in zip(descriptions, checks) if hit) or "无"
        status = "已触发" if matched else "未触发"
        effective = value if matched else base
        summary = f"{status}(规则={reason}; 命中={hits})"
        effective, summary = self._apply_card_hud_priority_boosts(key, effective, summary, snapshot)
        return base, effective, summary

    def _decide_full_power(self, identified: list, hand_keys=None) -> dict:
        """全力职业的卡牌优先级及依赖同手牌、剩余回合的使用条件。"""
        usable = [card for card in identified if self._allowed_by_use_conditions(card["key"])]
        keys_in_hand = (
            {key for key in hand_keys if key}
            if hand_keys is not None
            else {card["key"] for card in usable if card["key"]}
        )
        has_habatake = "羽ばたけ！+" in keys_in_hand
        has_wind = "わたしは、風！+" in keys_in_hand
        has_finisher = has_habatake or has_wind
        remaining_turns = self._last_turn_count

        def allowed(card: dict) -> bool:
            key = card["key"]
            if key == "本領発揮+":
                return not (has_habatake and has_wind)
            if key == "アイドルになります+":
                return has_finisher
            return True

        candidates = [card for card in usable if allowed(card)]
        if not candidates:
            self._hif_skip_reason = "使用条件限制" if identified else "策略等待"
            logger.info("HIF出牌决策: 全力有效手牌为空，当前卡牌均未满足使用条件，空过")
            return {"type": "skip"}

        scored = [(card, *self._full_power_priority(card, remaining_turns)) for card in candidates]
        best, base, effective, reason = min(
            scored,
            key=lambda item: (
                1 if self._is_unconfigured_trouble(item[0]["key"]) else 0,
                item[2],
                0 if item[0]["key"] else 1,
                -item[0]["conf"],
            ),
        )
        best = self._prefer_unconfigured_card(best, candidates, remaining_turns)
        base, effective, reason = self._full_power_priority(best, remaining_turns)
        _, use_status = self._use_condition_status(best["key"])
        best_upgraded = best.get("upgraded")
        details = [f"生效优先级={effective}", f"基础优先级={base}"]
        if best["key"] and best_upgraded is None:
            details.append("强化=未知")
        if reason != "未设置":
            details.append(f"条件={reason}")
        if use_status != "未设置":
            details.append(f"限制={use_status}")
        details.extend([
            f"优先级来源={self._hif_priority_source(best['key'])}",
            f"当前状态={self._active_pointer_state or '未识别'}",
            f"剩余回合={remaining_turns if remaining_turns is not None else '未读出'}",
            f"全力值={self._full_power_value if self._full_power_value is not None else '未读出'}",
        ])
        self._hif_log_changed(
            "decide",
            f"HIF出牌决策: 全力候选手牌={[(self._card_label(card['key'], card.get('upgraded')), actual) for card, _, actual, _ in scored]}"
            f" → 按优先级拟出牌={self._card_label(best['key'], best_upgraded)}({', '.join(details)})"
        )
        return {"type": "play", "box": best["box"], "combo": None, "key": best["key"]}

    def _release_paired_card(self, key: Optional[str], *, mark_before_failed: bool = False) -> None:
        self._paired_card = None
        self._paired_deadline = None
        self._paired_unusable_count = 0
        if mark_before_failed and key:
            failed = getattr(self, "_sequence_before_failed", None)
            if isinstance(failed, set):
                failed.add(key)

    def _decide(self, context: Context, identified: list) -> dict:
        decision = self._decide_card(context, identified)
        if self.unconfigured_card_preference.get("prefer_upgraded", False) and decision["type"] == "play":
            matches = [card for card in identified if card["key"] == decision.get("key") and card["key"]]
            if matches:
                best = min(matches, key=lambda card: (self._upgraded_sort_rank(card.get("upgraded")), -card["conf"]))
                decision = {**decision, "box": best["box"]}
        return decision

    def _decide_card(self, context: Context, identified: list) -> dict:
        self._hif_skip_reason = None
        if self._paired_card is not None:
            key = self._paired_card['key']
            if _hif_recovery.now() >= self._paired_deadline:
                self._recover_paired_drink(context)
                return self._decide_card(context, identified)
            key_matches = [card for card in identified if card['key'] == key]
            allowed, status = self._use_condition_status(key)
            if not allowed:
                transient_extra = (
                    not key_matches
                    and key in self.no_extra_turn_keys
                    and not getattr(self, "_extra_turn_read_confirmed", False)
                )
                if not transient_extra:
                    logger.warning(f"HIF出牌编排: 前置用饮后「{key}」不再满足使用条件({status})，解除锁定并重新决策")
                    self._release_paired_card(key, mark_before_failed=True)
                    return self._decide_card(context, identified)
                return {'type': 'retry'}
            if key_matches:
                return {**self._paired_card, 'box': max(key_matches, key=lambda c: c['conf'])['box']}
            return {'type': 'retry'}
        if self._followups is not None:
            return self._decide_followup(context, identified)
        return self._decide_legacy(context, identified)

    def _decide_followup(self, context, identified):
        state = self._followups
        final_turn_clear = self._is_confirmed_final_turn()
        candidates = [card for card in identified if self._allowed_by_use_conditions(card['key'])]
        if self.profession == '全力':
            keys = {card['key'] for card in candidates if card['key']}
            candidates = [card for card in candidates if (
                card['key'] != '本領発揮+' or not {'羽ばたけ！+', 'わたしは、風！+'} <= keys
            ) and (card['key'] != 'アイドルになります+' or keys & {'羽ばたけ！+', 'わたしは、風！+'})]
        restricted_hand = bool(identified) and not candidates
        if restricted_hand:
            self._hif_skip_reason = "使用条件限制"
        if state.active:
            rule = state.rules[state.active]
            for key in rule['targets']:
                matches = [card for card in candidates if card['key'] == key]
                if matches:
                    card = max(matches, key=lambda c: c['conf'])
                    card_upgraded = card.get("upgraded")
                    upgraded_note = "（强化=未知）" if key and card_upgraded is None else ""
                    logger.info(f'HIF组合: {state.active} → {self._card_label(key, card_upgraded)}{upgraded_note}，按候选顺序衔接')
                    return {'type': 'play', 'key': key, 'box': card['box'], 'combo': None,
                            'followup_role': 'target', 'followup_source': state.active}
            if state.full_wait:
                if self._sequence_waiting_drinks(context):
                    return {'type': 'retry'}
                matches = [card for card in candidates if card['key'] == state.active]
                if matches:
                    double_effect = getattr(self._current_hud_snapshot(), "double_card_effect", None)
                    if isinstance(double_effect, int) and not isinstance(double_effect, bool) and double_effect >= 1:
                        self._hif_log_changed(
                            "double_repeat",
                            f"HIF组合: 检出双发效果({double_effect})，抑制重复打出「{state.active}」",
                        )
                    else:
                        card = max(matches, key=lambda c: c['conf'])
                        return {'type': 'play', 'key': state.active, 'box': card['box'], 'combo': None, 'followup_role': 'repeat'}
                if state.skips < rule['wait_turns'] and not final_turn_clear:
                    if self._followup_skip_turn is not None or self._last_turn_count is None:
                        if self._followup_skip_deadline is None:
                            self._followup_skip_deadline = _hif_recovery.now() + self.TIME_OUT
                        if _hif_recovery.now() >= self._followup_skip_deadline:
                            raise common.HifBattleFatalError('HIF组合: 无法确认空过后的回合变化，停止任务')
                        return {'type': 'retry'}
                    self._followup_skip_epoch = self._current_rollover_epoch()
                    return {'type': 'skip'}
            if final_turn_clear and state.full_wait and state.skips < rule['wait_turns']:
                logger.info(f'HIF组合: {state.active} 末回合无额外回合，跳过等待并解除衔接')
                self._followup_skip_turn = None
                self._followup_skip_deadline = None
                self._followup_skip_epoch = None
            else:
                logger.info(f'HIF组合: {state.active} 本次无可用候选，解除衔接')
            state.release()

        def reserve_allowed(src: str) -> bool:
            if final_turn_clear and isinstance(state.rules.get(src), dict) and state.rules[src].get('target_policy') == 'reserve_first':
                return False
            return self._sequence_reserve_allowed(src)

        usable_candidates = candidates
        candidates = [
            card for card in candidates
            if state.ordinary_allowed(card['key'], source_allowed=reserve_allowed)
        ]
        if not candidates:
            self._hif_skip_reason = "使用条件限制" if restricted_hand else "策略等待"
            return {'type': 'skip'}
        if self.profession == '全力':
            effective_keys = {card['key'] for card in candidates if card['key']}
            if (
                'アイドルになります+' in effective_keys
                and not (effective_keys & {'羽ばたけ！+', 'わたしは、風！+'})
                and 'アイドルになります+' in state.rules
                and self._sequence_hud_allowed('アイドルになります+')
            ):
                usable_keys = {card['key'] for card in usable_candidates if card['key']}
                self_targets = set(state.rules['アイドルになります+'].get('targets') or ())
                for finisher in ('羽ばたけ！+', 'わたしは、風！+'):
                    if finisher in usable_keys and finisher in self_targets and state.ordinary_allowed(
                        finisher,
                        source_allowed=lambda src: src != 'アイドルになります+' and reserve_allowed(src),
                    ):
                        effective_keys.add(finisher)
            decision = self._decide_full_power(candidates, effective_keys)
        else:
            decision = self._decide_legacy(context, candidates)
        if decision['type'] == 'play' and decision.get('key') in state.rules and self._sequence_hud_allowed(decision.get('key')):
            decision['followup_role'] = 'start'
        return decision

    def _decide_legacy(self, context: Context, identified: list) -> dict:
        """按职业优先级决定本回合出牌、兜底或空过。"""
        if self.profession == "全力":
            return self._decide_full_power(identified)

        restricted = [card for card in identified if not self._allowed_by_use_conditions(card["key"])]
        identified = [card for card in identified if card not in restricted]
        if restricted and not identified:
            self._hif_skip_reason = "使用条件限制"
            logger.info("HIF出牌决策: 手牌均未满足使用限制，本回合不使用受限卡")
            return {"type": "skip"}

        candidates = identified

        def _pr(c) -> int | float:
            return self._full_power_priority(c, self._last_turn_count)[1]

        if candidates:
            best = min(
                candidates,
                key=lambda c: (
                    1 if self._is_unconfigured_trouble(c["key"]) else 0,
                    _pr(c),
                    0 if c["key"] else 1,
                    -c["conf"],
                ),
            )
            best = self._prefer_unconfigured_card(best, candidates, self._last_turn_count)
            pr = _pr(best)
            _, use_status = self._use_condition_status(best["key"])
            _, _, reason = self._full_power_priority(best, self._last_turn_count)
            best_upgraded = best.get("upgraded")
            pointer = f", 当前状态={self._active_pointer_state or '未识别'}" if self.profession == "強気" else ""
            details = [f"优先级={pr}"]
            if best["key"] and best_upgraded is None:
                details.append("强化=未知")
            if reason != "未设置":
                details.append(f"条件={reason}")
            if use_status != "未设置":
                details.append(f"限制={use_status}")
            details.append(f"优先级来源={self._hif_priority_source(best['key'])}")
            self._hif_log_changed(
                "decide",
                f"HIF出牌决策: 候选手牌={[(self._card_label(c['key'], c.get('upgraded')), _pr(c)) for c in candidates]}"
                f" → 按优先级拟出牌={self._card_label(best['key'], best_upgraded)}({', '.join(details)}{pointer})",
                signature=(
                    self._last_turn_count,
                    [(c["key"], c.get("upgraded")) for c in candidates],
                    best["key"],
                    best_upgraded,
                    pointer,
                ),
            )
            return {"type": "play", "box": best["box"], "combo": None, "key": best["key"]}

        logger.info("HIF出牌决策: 无可打牌，走兜底")
        return {"type": "fallback"}

    def _use_condition_status(self, key: Optional[str]) -> tuple[bool, str]:
        """返回当前卡是否满足使用限制，以及便于排查的命中组说明。"""
        if key in self.no_extra_turn_keys and (not self._extra_turn_read_confirmed or self._pending_extra_turns != 0):
            status = (
                f'尚有+{self._pending_extra_turns}额外回合'
                if self._extra_turn_read_confirmed and self._pending_extra_turns is not None
                else '额外回合标记未确认'
            )
            return False, f'有额外回合时不使用({status})'
        snapshot = self._current_hud_snapshot()
        card_rules = (getattr(self, "card_hud_rules", None) or {}).get(key) if key else None
        if card_rules:
            played_counts = getattr(self, "_card_played_counts", None) or {}
            used = int(played_counts.get(key, 0))
            gate_results = []
            for rule in card_rules:
                if not isinstance(rule, dict):
                    continue
                conds = rule.get("conditions") or []
                conds_matched = (
                    True
                    if not conds
                    else (
                        not hud_vision.validate_hud_conditions(conds)
                        and hud_vision.evaluate_conditions(conds, snapshot, mode="all")
                    )
                )
                limit = rule.get("max_uses_per_battle")
                if (
                    isinstance(limit, int)
                    and not isinstance(limit, bool)
                    and limit >= 0
                    and conds_matched
                    and used >= limit
                ):
                    return False, f"已达本场使用上限({used}/{limit})"
                raw_boost = rule.get("priority_boost")
                boost = 0 if raw_boost is None else raw_boost
                override = rule.get("priority_override")
                gate_flag = rule.get("gate")
                is_gate = gate_flag if isinstance(gate_flag, bool) else (boost == 0 and override is None)
                if conds and is_gate:
                    gate_results.append(conds_matched)
            if gate_results and not any(gate_results):
                return False, "未满足HUD使用条件"
        clauses = self.use_conditions.get(key) if key else None
        if not clauses:
            return True, "未设置"
        groups = []
        for index, clause in enumerate(clauses, 1):
            checks = []
            labels = []
            if "state" in clause:
                labels.append(f"状态={clause['state']}")
                checks.append(clause["state"] == self._active_pointer_state)
            if "remaining_turns_lte" in clause:
                labels.append(f"剩余≤{clause['remaining_turns_lte']}回合")
                checks.append(
                    self._last_turn_count is not None
                    and self._last_turn_count <= clause["remaining_turns_lte"]
                )
            if "conditions" in clause:
                conds = clause["conditions"]
                labels.append(f"HUD({len(conds) if isinstance(conds, list) else 0}项)")
                checks.append(
                    isinstance(conds, list)
                    and bool(conds)
                    and not hud_vision.validate_hud_conditions(conds)
                    and hud_vision.evaluate_conditions(conds, snapshot, mode="all")
                )
            description = "且".join(labels)
            groups.append(description)
            if checks and all(checks):
                return True, f"第{index}组已满足({description})"
        return False, f"未满足({' 或 '.join(groups)})"

    def _allowed_by_use_conditions(self, key: Optional[str]) -> bool:
        """组内同时满足、组间满足任一；无法确认状态或回合时不猜测。"""
        allowed, status = self._use_condition_status(key)
        if allowed:
            return True
        self._hif_log_changed(
            f"use:{key}",
            f"HIF卡牌使用限制: 「{key}」{status}，"
            f"当前状态={self._active_pointer_state or '未识别'}, "
            f"剩余回合={self._last_turn_count if self._last_turn_count is not None else '未读出'}，本次不选"
        )
        return False

    @staticmethod
    def _get_card_info(results: list, *, y_min: int = 840, y_max: int = 1000):
        """统计手牌有效 Y 范围内各类框数量并返回最高分建议/可用牌框。"""
        label_counts = Counter()
        suggestions_box = [0, 0, 1, 1]
        best_box = [0, 0, 1, 1]
        suggestions_score = -1.0
        best_score = -1.0
        for result in results or ():
            box = getattr(result, "box", None)
            if not box or len(box) < 4 or not (y_min <= box[1] <= y_max):
                continue
            label_counts[result.label] += 1
            score = getattr(result, "score", 0.0) or 0.0
            if result.label == "suggestions" and score > suggestions_score:
                suggestions_score = score
                suggestions_box = box
            elif result.label == "cards" and score > best_score:
                best_score = score
                best_box = box
        suggestions = label_counts["suggestions"]
        useless = label_counts["useless"]
        cards = label_counts["cards"]
        return suggestions, useless, cards, suggestions_box, best_box
