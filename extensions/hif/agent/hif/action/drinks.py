"""HIF 饮料：按职业面板读取饮料名单，P饮料领取页与所持上限保留页。"""
import re
import json
import time
from typing import Optional
from pathlib import Path
from collections import Counter

from utils import logger
from maa.context import Context
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from extensions.hif import strategy_v2, drink_policy
from extensions.hif.recovery import state as _hif_recovery

from . import common, ui_ops
from .battle import ProduceHIF__ProduceCardsAuto
from .common import HifDrinkFlowError, _hif_date_interrupt

_UNSET = object()


def _normalize_drink_cap_map(max_counts: Optional[dict]) -> dict[str, int]:
    """将 {饮料名: cap} 规范化为按 _hif_drink_name_key 索引的有效非负整数上限表。"""
    cap_by_key: dict[str, int] = {}
    if isinstance(max_counts, dict):
        for raw_name, raw_cap in max_counts.items():
            if isinstance(raw_name, str) and type(raw_cap) is int and raw_cap >= 0:
                key = common._hif_drink_name_key(raw_name)
                if key:
                    cap_by_key[key] = raw_cap
    return cap_by_key


def _normalize_drink_count_map(held_counts: Optional[dict]) -> Counter[str]:
    """将 {饮料名: 持有数} 聚合为按 _hif_drink_name_key 索引的正整数计数表。"""
    counts: Counter[str] = Counter()
    if isinstance(held_counts, dict):
        for raw_name, raw_cnt in held_counts.items():
            if isinstance(raw_name, str) and type(raw_cnt) is int and raw_cnt > 0:
                key = common._hif_drink_name_key(raw_name)
                if key:
                    counts[key] += raw_cnt
    return counts


def _extract_drink_max_counts(
    view_or_drinks: Optional[dict],
    *,
    is_pre_battle2: bool = False,
) -> Optional[dict[str, int]]:
    """从职业视图提取生效持有上限 {饮料名: cap}；仅含有效整数上限，无配置返回 None。"""
    if not isinstance(view_or_drinks, dict):
        return None
    drinks_cfg = (
        view_or_drinks["drinks"]
        if isinstance(view_or_drinks.get("drinks"), dict)
        else view_or_drinks
    )
    if not isinstance(drinks_cfg, dict):
        return None
    names: list[str] = []
    by_name = drinks_cfg.get("drink_limits_by_name")
    if isinstance(by_name, dict) and by_name:
        names.extend(name for name in by_name if isinstance(name, str) and name)
    else:
        raw_ids: list[int] = []
        by_id = drinks_cfg.get("drink_limits_by_id")
        raw_limits = drinks_cfg.get("drink_limits")
        if isinstance(by_id, dict):
            raw_ids.extend(did for did in by_id if type(did) is int and did > 0)
        elif isinstance(raw_limits, dict):
            for raw_key in raw_limits:
                if (
                    isinstance(raw_key, str)
                    and raw_key.isascii()
                    and raw_key.isdigit()
                    and raw_key[0] != "0"
                ):
                    raw_ids.append(int(raw_key))
        if raw_ids:
            try:
                catalog = common.load_strategy_catalog()
            except Exception:  # pylint: disable=broad-except
                catalog = None
            if catalog is not None:
                for did in raw_ids:
                    name = catalog.drink_name(did)
                    if name:
                        names.append(name)
    max_counts: dict[str, int] = {}
    for name in dict.fromkeys(names):
        cap = strategy_v2.resolve_drink_owned_limit(
            drinks_cfg, name, is_pre_battle2=is_pre_battle2,
        )
        if type(cap) is int and cap >= 0:
            max_counts[name] = cap
    return max_counts or None


def _hif_drink_max_counts(
    context: Context,
    *,
    profession: Optional[str] = None,
    is_pre_battle2: bool = False,
) -> Optional[dict[str, int]]:
    """按当前职业读取 Schema v2 生效持有上限；未配置或非 v2 环境返回 None。"""
    resolved_profession = profession
    if not resolved_profession:
        try:
            resolved_profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        except Exception:  # pylint: disable=broad-except
            resolved_profession = None
    view = common._safe_profession_view(
        resolved_profession,
        legacy_path=common.HIF_DRINK_PROFILES_PATH,
        default_legacy_name="hif_drink_profiles.json",
    )
    return _extract_drink_max_counts(view, is_pre_battle2=is_pre_battle2)


def _v2_effective_disabled_drink_names(drinks_cfg: dict) -> list[str]:
    """合并显式禁用与 battle_rules 中双战全关的饮料名（同一饮料任一规则开启一/二战则不禁用）。"""
    disabled_names = [
        name for name in drinks_cfg.get("disabled_drink_names", [])
        if isinstance(name, str) and name
    ]
    rules = drinks_cfg.get("battle_rules")
    if not isinstance(rules, list) or not rules:
        return list(dict.fromkeys(disabled_names))
    by_drink: dict[object, list[tuple[str, bool]]] = {}
    catalog = None
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        name = rule.get("drink_name")
        did = rule.get("drink_id")
        if (not isinstance(name, str) or not name) and isinstance(did, int) and not isinstance(did, bool):
            if catalog is None:
                try:
                    catalog = common.load_strategy_catalog()
                except Exception:  # pylint: disable=broad-except
                    catalog = False
            if catalog:
                name = catalog.drink_name(did)
        if not isinstance(name, str) or not name:
            continue
        group_key = did if isinstance(did, int) and not isinstance(did, bool) else common._hif_drink_name_key(name)
        both_off = (
            rule.get("first_battle_enabled", True) is False
            and rule.get("second_battle_enabled", True) is False
        )
        by_drink.setdefault(group_key, []).append((name, both_off))
    for entries in by_drink.values():
        if entries and all(both_off for _, both_off in entries):
            disabled_names.append(entries[0][0])
    return list(dict.fromkeys(disabled_names))


def _hif_drink_priority_names(
    context: Context, purchase_only: bool = False, disabled_only: bool = False, include_disabled: bool = False,
) -> list[str]:
    """按当前职业读取饮料名单；优先消费 Schema v2 整数 drink_id，未启用时兼容 v1；购买保护可包含不使用项。"""
    profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
    view = common._safe_profession_view(
        profession,
        legacy_path=common.HIF_DRINK_PROFILES_PATH,
        default_legacy_name="hif_drink_profiles.json",
    )
    if view is not None:
        drinks_cfg = view["drinks"]
        disabled_names = _v2_effective_disabled_drink_names(drinks_cfg)
        disabled_set = set(disabled_names)
        if disabled_only:
            if purchase_only:
                return [name for name in drinks_cfg.get("shop_buy_drink_names", []) if name in disabled_set]
            return disabled_names
        if purchase_only:
            base_names = list(drinks_cfg.get("shop_buy_drink_names", []))
            return base_names if include_disabled else [name for name in base_names if name not in disabled_set]
        base_names = list(drinks_cfg.get("preferred_drink_names", []))
        if include_disabled:
            return list(dict.fromkeys([*base_names, *disabled_names]))
        return [name for name in base_names if name not in disabled_set]

    try:
        with open(common.HIF_DRINK_PROFILES_PATH, encoding="utf-8") as file:
            profiles = json.load(file).get("profiles", {})
        with open(common.HIF_DRINK_CATALOG_PATH, encoding="utf-8") as file:
            drinks = json.load(file).get("drinks", [])
    except (OSError, ValueError, TypeError) as exc:
        logger.warning(f"HIF饮料配置读取失败: {exc!r}，本次不按面板选择")
        return []
    names_by_id = {item.get("id"): item.get("name") for item in drinks if isinstance(item, dict)}
    entries = profiles.get(profession, []) if isinstance(profiles, dict) else []
    if not isinstance(entries, list):
        logger.warning(f"HIF饮料配置无效: 职业={profession}的名单不是数组")
        return []
    names = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if "disabled" in entry and ("first_battle_enabled" not in entry or "second_battle_enabled" not in entry):
            common._hif_note_incompatible("饮料")
        disabled = (entry.get("first_battle_enabled", True) is False
                    and entry.get("second_battle_enabled", True) is False)
        if not include_disabled and disabled != disabled_only:
            continue
        if purchase_only and entry.get("purchase_enabled") is not True:
            continue
        name = names_by_id.get(entry.get("id"))
        if isinstance(name, str) and name and name not in names:
            names.append(name)
    return names


@AgentServer.custom_action("ProduceHIF__ProduceHIFKeepDrinkAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFKeepDrinkAuto(CustomAction):
    """处理所持上限页的现有补选与确认。"""

    WINDOW_TITLE_ROI = [0, 60, 720, 180]
    WINDOW_TITLE_EXPECTED = "Pドリンク所持上限"
    SELECTION_COUNT_ROI = [250, 1180, 220, 80]
    SELECTION_COUNT_EXPECTED = r"(?:あと)?[0-9]+個選択"
    KEEP_POS = (360, 1158)
    LOG_INTERVAL = 30.0
    _log_times = {}
    _unmatched_icons_saved = set()
    POLL_INTERVAL = 0.2

    @staticmethod
    def _screencap(context: Context):
        return common._hif_nonbattle_screencap(context)

    @staticmethod
    def _results(reco):
        return reco.filtered_results if reco and reco.hit else []

    @classmethod
    def _log_throttled(cls, key: str, level: str, message: str) -> None:
        now = time.time()
        if now - cls._log_times.get(key, -cls.LOG_INTERVAL) < cls.LOG_INTERVAL:
            return
        getattr(logger, level)(message)
        cls._log_times[key] = now

    def _selection_remaining(self, context: Context, image) -> Optional[int]:
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.SELECTION_COUNT_ROI,
                        "expected": self.SELECTION_COUNT_EXPECTED,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料所持上限页: 读取剩余选择数异常 {e!r}")
            return None
        text = "".join(getattr(result, "text", "") for result in self._results(reco))
        values = re.findall(r"[0-9]+", text)
        return int(values[0]) if values else None

    def _window_open(self, context: Context, image) -> bool:
        from extensions.hif import drink_keep
        if drink_keep._is_black_transition_frame(image):
            return False
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.WINDOW_TITLE_ROI,
                        "expected": self.WINDOW_TITLE_EXPECTED,
                    }
                },
            )
            return bool(reco and reco.hit)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料所持上限页: 检查窗口是否关闭异常 {e!r}")
            return True

    @staticmethod
    def _keep_button_enabled(image) -> bool:
        frame = common.normalized_image(image)
        if frame is None:
            return False
        from extensions.hif import drink_vision
        return drink_vision.is_drink_use_button_active(frame, [260, 1125, 85, 60])



    def _page_headers(self, context, image):
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {'recognition': 'OCR',
                'roi': [40, 275, 620, 790], 'expected': '受け取った.*ドリンク|手持ち.*ドリンク'}})
        headers = {}
        for result in self._results(reco):
            text = common._hif_drink_name_key(result.text)
            if '受け取った' in text:
                headers['received'] = result.box[1] + result.box[3]
            elif '手持ち' in text:
                headers['held'] = result.box[1] + result.box[3]
        return headers

    def _priority_enabled(self, context):
        try:
            profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        except Exception:  # pylint: disable=broad-except
            profession = None
        view = common._safe_profession_view(
            profession,
            legacy_path=common.HIF_DRINK_PROFILES_PATH,
            default_legacy_name="hif_drink_profiles.json",
        )
        if view is not None:
            return bool(view["schedule"].get("custom_shop", {}).get("keep_drink_by_priority", False))
        try:
            node = context.get_node_data('ProduceHIF__ProduceHIFKeepDrinkPriority')
            if node and node.get('enabled') is True:
                return True
        except (AttributeError, RuntimeError):
            pass
        return False

    @staticmethod
    def _keep_catalog():
        try:
            with open(common.HIF_DRINK_CATALOG_PATH, encoding='utf-8') as file:
                return json.load(file)['drinks']
        except (OSError, ValueError, KeyError):
            return None

    def _keep_icon_name(self, row):
        """只比对已截取的图标，不点击、不滑动。"""
        from extensions.hif.drink_keep import icon_name
        catalog = self._keep_catalog()
        if catalog is None:
            return None
        return icon_name(row.get('icon'), catalog, common.hif_resource_root() / 'image' / 'hif' / 'hif_drink_icons')

    def _log_unmatched_icon(self, row, name, catalog):
        """详情确认名称后记录图标得分并保存裁图，供核对模板；每种饮料每次启动只存一次。"""
        if name in self._unmatched_icons_saved:
            return
        self._unmatched_icons_saved.add(name)
        try:
            from extensions.hif.drink_keep import icon_scores
            import cv2
            scores = icon_scores(row.get('icon'), catalog, common.hif_resource_root() / 'image' / 'hif' / 'hif_drink_icons')
            rank = next((i + 1 for i, (_, n) in enumerate(scores) if n == name), None)
            own = next((round(s, 3) for s, n in scores if n == name), None)
            logger.info(f'HIF饮料所持上限页: 「{name}」图标未匹配（0.82且领先0.04，或0.72且领先0.20），本瓶得分={own}，排名={rank}，'
                        f'前3={[(n, round(s, 3)) for s, n in scores[:3]]}')
            if row.get('icon') is None:
                return
            folder = Path(common.BASE_DIR) / 'debug' / 'custom' / 'hif_drink_icons'
            folder.mkdir(parents=True, exist_ok=True)
            drink_id = next((d['id'] for d in catalog if d['name'] == name), 'unknown')
            path = folder / f'{time.time_ns()}-{drink_id}.png'
            ok, encoded = cv2.imencode('.png', row['icon'])
            if ok and encoded is not None:
                path.write_bytes(encoded.tobytes())
                logger.info(f'HIF饮料所持上限页: 未匹配图标裁图 {path}')
        except Exception as error:  # pylint: disable=broad-except
            # 诊断失败不能影响勾选流程。
            logger.warning(f'HIF饮料所持上限页: 保存未匹配图标失败 {error!r}')

    def _resolve_keep_name(self, context, row):
        from extensions.hif.drink_keep import KeepPageError
        catalog = self._keep_catalog()
        if catalog is None:
            return None
        name = self._keep_icon_name(row)
        if name:
            return name
        if row.get('icon') is not None and callable(getattr(context, 'run_recognition', None)):
            from extensions.hif import drink_vision
            aojiru = drink_vision.read_juice_label_crop(
                row['icon'],
                lambda img, roi: ui_ops.read_ocr_results(context, img, roi, expected="青汁", log_label="HIF饮料所持上限页"),
                catalog=catalog,
            )
            if aojiru:
                return aojiru
        if row.get('info') is None:
            return None
        if common._hif_stopping(context):
            raise KeepPageError('任务停止，取消读取信息详情')
        # 只点击识别到的白色 i，不用图标边角的估算坐标，避免切换整行。
        before = self._selection_remaining(context, self._screencap(context))
        if before is None:
            raise KeepPageError('信息按钮点击前无法确认选择数')
        if not common.click_running(context, row['info'][0], row['info'][1]):
            raise KeepPageError('任务停止，取消读取信息详情')
        by_key = {common._hif_drink_name_key(d['name']): d['name'] for d in catalog}
        deadline, stable, previous = _hif_recovery.now() + 8, 0, None
        name, close = None, None
        while _hif_recovery.now() < deadline:
            if common._hif_stopping(context):
                raise KeepPageError('任务停止，取消读取信息详情')
            image = self._screencap(context)
            results = self._keep_info_results(context, image)
            name, raw = ProduceHIF__ProduceCardsAuto._battle_drink_identity_from_results(results, by_key)
            close = next((list(r.box) for r in results if '閉じる' in r.text and r.box[1] > 1050), None)
            title = any('ドリンク詳細' in common._hif_drink_name_key(r.text) for r in results)
            key = (name, raw, close)
            ready = title and close is not None
            same = previous and key[:2] == previous[:2] and close and previous[2] and all(abs(a-b) <= 6 for a,b in zip(close, previous[2]))
            stable = stable + 1 if ready and same else (1 if ready else 0)
            previous = key
            if stable >= 3:
                break
            if not common.wait_running(context, 0.2):
                raise KeepPageError('任务停止，取消读取信息详情')
        else:
            # 未打开详情且未改变选择，可以安全降级；已打开却不稳定则停止。
            if not title and self._window_open(context, image) and self._selection_remaining(context, image) == before:
                return None
            raise KeepPageError('信息详情名称区域或关闭按钮未稳定确认')
        deadline, returned, attempts, last_click = _hif_recovery.now() + 8, 0, 0, None
        stable, previous = 0, None
        while _hif_recovery.now() < deadline:
            if common._hif_stopping(context):
                raise KeepPageError('任务停止，取消关闭信息详情')
            image = self._screencap(context)
            results = self._keep_info_results(context, image)
            title = any('ドリンク詳細' in common._hif_drink_name_key(r.text) for r in results)
            back = not title and self._window_open(context, image)
            returned = returned + 1 if back else 0
            if returned >= 3:
                if self._selection_remaining(context, image) != before:
                    raise KeepPageError('信息按钮操作改变了选择数，停止后续调整')
                if name:
                    self._log_unmatched_icon(row, name, catalog)
                return name
            close = next((list(r.box) for r in results if '閉じる' in r.text and r.box[1] > 1050), None)
            stable = stable + 1 if close and previous and all(abs(a-b) <= 6 for a,b in zip(close, previous)) else (1 if close else 0)
            previous = close
            if stable >= 3 and attempts < 2 and (last_click is None or _hif_recovery.now() - last_click >= 1):
                if not common.click_running(context, close[0] + close[2] // 2, close[1] + close[3] // 2):
                    raise KeepPageError('任务停止，取消关闭信息详情')
                attempts, last_click, stable = attempts + 1, _hif_recovery.now(), 0
            if not common.wait_running(context, 0.2):
                raise KeepPageError('任务停止，取消关闭信息详情')
        raise KeepPageError('信息详情未确认关闭，不检查下一瓶')

    def _keep_info_results(self, context, image):
        # 名称位于标题下方、图标右侧；包含 y≈230，不能从效果区 y=350 开始。
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {'recognition': 'OCR',
                'roi': [20, 80, 680, 1160], 'expected': r'[^\n]+'}})
        return self._results(reco)

    def _keep_after_submit_state(self, context, image):
        from extensions.hif import drink_keep
        if drink_keep._is_black_transition_frame(image):
            return 'unknown', None
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {'recognition': 'OCR',
                'roi': [0, 0, 720, 1280], 'expected': r'[^\n]+'}})
        results = self._results(reco)
        if any(r.box[0] >= 500 and r.box[1] >= 1200 and 'CONNECTING' in (r.text or '').upper() for r in results):
            return 'connecting', None
        if any('Pドリンク所持上限' in common._hif_drink_name_key(r.text) and r.box[1] < 240 for r in results):
            return 'cap', None
        # 普通领取页的瓶身也有饮料名（如初星水），须先认领取提示与底部按钮。
        # 提示已出现而按钮仍在过渡时只等待，不能继续当领取动画点击。
        receive_prompt = any(420 <= r.box[1] < 800 and '受け取るPドリンクを選' in common._hif_drink_name_key(r.text)
                             for r in results)
        if receive_prompt:
            ready = any(r.box[1] >= 1000 and common._hif_drink_name_key(r.text) == '受け取る' for r in results)
            return ('page' if ready else 'unknown'), None
        banner = [common._hif_drink_name_key(r.text) for r in results if 420 <= r.box[1] <= 560]
        if (any(re.fullmatch(r'(?:ダンス|ボーカル|ビジュアル)SPレッスン終了時[、,]?', text) for text in banner)
                and any(re.fullmatch(r'ランダムなPドリンクを[12１２]つ獲得', text) for text in banner)):
            return 'reward', 'SPレッスン追加飲料'
        with open(common.HIF_DRINK_CATALOG_PATH, encoding='utf-8') as file:
            names = {common._hif_drink_name_key(d['name']): d['name'] for d in json.load(file)['drinks']}
        for result in results:
            if result.box[0] >= 170 and result.box[1] >= 740 and result.box[3] >= 20:
                text = common._hif_drink_name_key(result.text)
                # 领取横幅的饮料图标可能被 OCR 合并为名称前的一两个字符。
                # 只容忍完整目录名称前的短前缀，不模糊匹配名称或效果文案。
                matches = [name for key, name in names.items()
                           if text.endswith(key) and len(text) - len(key) <= 2]
                if len(matches) == 1:
                    return 'reward', matches[0]
        # 效果文案中的「レッスン」不能证明领取动画退出，只认标题或完整操作项。
        if any(re.fullmatch(r'(?:受け取る|差し入れ|相談|(?:SP)?授業|公開トレーニング|最終試験|おでかけ|休む|次へ)',
                           common._hif_drink_name_key(r.text)) for r in results):
            return 'page', None
        if any(r.box[1] >= 740 and re.search(r'レッスン|ターン|体力|スキルカード|パラメータ|好印象|元気', r.text) for r in results):
            # 名称暂时漏识别时，不能把领取效果后面的主页标题当成可操作主页。
            return 'unknown', None
        if any(r.box[1] < 180 and 'HIF本戦' in common._hif_drink_name_key(r.text).upper().replace('.', '') for r in results):
            return 'page', None
        return 'unknown', None

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from extensions.hif.drink_keep import KeepDrinkFlow, KeepPageError
        common.check_stop(context)
        image = self._screencap(context)
        common.check_stop(context)
        if not self._window_open(context, image):
            logger.warning('HIF饮料所持上限页: 未识别到窗口，不执行列表操作')
            return False
        enabled = self._priority_enabled(context)
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context) if enabled else ''
        if enabled:
            view = common._safe_profession_view(
                profession,
                legacy_path=common.HIF_DRINK_PROFILES_PATH,
                default_legacy_name="hif_drink_profiles.json",
            )
            if view is not None:
                drinks_cfg = view["drinks"]
                disabled = _v2_effective_disabled_drink_names(drinks_cfg)
                disabled_set = set(disabled)
                raw_priority = list(drinks_cfg.get("keep_drink_names") or drinks_cfg.get("preferred_drink_names") or [])
                priority = [name for name in raw_priority if name not in disabled_set]
                max_counts = _extract_drink_max_counts(drinks_cfg, is_pre_battle2=False)
            else:
                priority = _hif_drink_priority_names(context)
                disabled = _hif_drink_priority_names(context, disabled_only=True)
                max_counts = None
        else:
            priority = None
            disabled = ()
            max_counts = None
        limits_hint = f"，持有上限={len(max_counts)}种" if max_counts else ""
        logger.info(f'HIF饮料所持上限页: 优先级保留={enabled}{limits_hint}，关闭时仅补缺位')
        try:
            return KeepDrinkFlow(
                self, context, priority, disabled, profession=profession, max_counts=max_counts,
            ).run()
        except (KeepPageError, ValueError, OSError) as error:
            common.check_stop(context)
            logger.error(f'HIF饮料所持上限页: {error}；停止本次操作，不再补点')
            # 上限页仍在时交回入口会重新扫描；离开后出现其他已知场景即继续。
            return common._hif_timeout(context, 'ProduceHIFDrinkFullKeepFlag', '所持上限页', str(error))


class _InventoryHandedBack(BaseException):
    """满栏换饮料超时后已宽限确认已知场景，结束本动作并交回入口；不能被流程内的 except Exception 吞掉。"""


@AgentServer.custom_action("ProduceHIF__ProduceHIFDrinkAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFDrinkAuto(CustomAction):
    """HIF「受け取るPドリンク」领取：读完三瓶按名单择优；满4瓶有目标时舍弃最低优先非购买保护饮料后复选领取，否则拒领。"""

    CLICK_DELAY = 1.0
    BAR_SLOT_X = [62, 146, 230, 314]  # 饮料栏4槽中心 x（y=BAR_SLOT_Y）
    BAR_SLOT_Y = 1210
    BAR_STABLE_TIMEOUT = 3.0
    BAR_STABLE_COUNT = 2
    BAR_STABLE_POLL_INTERVAL = 0.2
    RECEIVE_POS = (359, 1094)         # 底部「受け取る」按钮（实测坐标，OCR 失败时回退用）
    # 饮料领取页（3瓶）选项及选中后详情 OCR 区。
    SUPPLY_DRINK_SLOTS = [(220, 885), (360, 885), (500, 885)]
    SUPPLY_DRINK_NAME_ROI = [110, 480, 500, 70]
    RECEIVE_PROMPT_ROI = [80, 530, 560, 200]
    RECEIVE_PROMPT_EXPECTED = "受け取るPドリンク"
    RECEIVE_CAP_BANNER_ROI = [200, 1090, 320, 100]
    RECEIVE_CAP_BANNER_EXPECTED = "Pドリンク所持上限"
    OCR_ALL = r"[^\n]+"
    CARD_FIRST_POS = (221, 885)       # 无名单命中时选待领取第1瓶
    BUTTON_ROI = [200, 1030, 320, 140]  # 底部「受け取る」按钮 OCR 定位区
    BUTTON_EXPECTED = "受け取る"
    RECEIVE_BUTTON_TIMEOUT = 4.0
    RECEIVE_BUTTON_STABLE_COUNT = 2
    RECEIVE_BUTTON_POLL_INTERVAL = 0.2
    HELD_DETAIL_ROI = [20, 440, 680, 810]
    INVENTORY_ACTION_TIMEOUT = 8.0
    # 满栏无可换入目标时拒领：OCR「受け取らないで」及其下方确认按钮。
    DECLINE_ROI = [0, 560, 720, 120]
    DECLINE_EXPECTED = "受け取らない"   # 前缀宽松: OCR 常把"受け取らないで"末端"で"读丢(饮料描述文字多/长时尤甚)
    DECLINE_OFFSET_Y = 466

    @staticmethod
    def _bar_full(image) -> bool:
        """逐槽检测内碟彩色饱和度判断是否已满4瓶（避开弹窗模态遮罩压暗背景）。"""
        return ProduceHIF__ProduceHIFDrinkAuto._bar_filled_count(image) >= 4

    @staticmethod
    def _bar_filled_count(image) -> int:
        """返回左下饮料栏已显示的饮料槽数。"""
        filled = 0
        for sx in ProduceHIF__ProduceHIFDrinkAuto.BAR_SLOT_X:
            if ProduceHIF__ProduceHIFDrinkAuto._slot_has_drink(
                image, sx, ProduceHIF__ProduceHIFDrinkAuto.BAR_SLOT_Y
            ):
                filled += 1
        return filled

    def _wait_for_bar_stable(self, context: Context, image):
        """领取页动画会压暗/补位饮料栏；连续两帧槽数相同后才判断是否满栏。"""
        deadline = _hif_recovery.now() + self.BAR_STABLE_TIMEOUT
        previous = None
        stable = 0
        filled = 0
        while _hif_recovery.now() < deadline:
            common.check_stop(context)
            filled = self._bar_filled_count(image)
            if filled == previous:
                stable += 1
                if stable >= self.BAR_STABLE_COUNT:
                    return image, filled
            else:
                previous = filled
                stable = 1
            if not common.wait_running(context, self.BAR_STABLE_POLL_INTERVAL):
                raise common.HifTaskStopped()
            image = common._hif_nonbattle_screencap(context)
        logger.warning(f"HIF饮料领取页: 饮料栏未稳定，按最后识别的{filled}瓶处理")
        return image, filled

    @staticmethod
    def _slot_has_drink(
        image, cx: int, cy: int,
        radius: int = 20, sat_thresh: int = 80, frac_thresh: float = 0.10,
    ) -> bool:
        """槽 (cx, cy) 内碟饱和像素占比 > frac_thresh 时判为有饮料（空槽为灰杯占位，采样避开外圈光环）。"""
        h, w = image.shape[:2]
        cnt = strong = 0
        for dy in range(-radius, radius + 1, 2):
            y = cy + dy
            if y < 0 or y >= h:
                continue
            for dx in range(-radius, radius + 1, 2):
                x = cx + dx
                if x < 0 or x >= w:
                    continue
                b, g, r = image[y, x]
                cnt += 1
                if (max(r, g, b) - min(r, g, b)) > sat_thresh:
                    strong += 1
        return cnt > 0 and (strong / cnt) > frac_thresh

    def _click(self, context: Context, pos, delay=None):
        common.check_stop(context)
        delay_s = delay if delay is not None else self.CLICK_DELAY
        common.click_running(context, pos[0], pos[1], delay=delay_s)
        common.check_stop(context)

    def _read_supply_drink_ocr(self, context: Context, image, roi: list) -> str:
        """读取待领取饮料名称行，忽略同一 ROI 内的小图标或背景字。"""
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR", "roi": roi, "expected": self.OCR_ALL,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料领取页: OCR异常 roi={roi} {e!r}")
            return ""
        if not (reco and reco.hit and reco.filtered_results):
            return ""
        names = [
            result for result in reco.filtered_results
            if result.box[0] >= 160 and result.box[3] >= 20
        ]
        return max(names, key=lambda result: result.box[3]).text if names else ""

    def _count_held_bar_drinks(self, context: Context, image) -> tuple[Counter[str], int]:
        """零点击统计非战斗左下饮料栏明确持有计数与未知槽数（非真图安全降级）。"""
        try:
            from extensions.hif import drink_vision
        except Exception:  # pylint: disable=broad-except
            return Counter(), 0
        ocr_fn = None
        if context is not None and callable(getattr(context, "run_recognition", None)):
            def ocr_fn(tile, roi):
                return ui_ops.read_ocr_results(
                    context, tile, roi, expected="青汁", log_label="HIF饮料领取页",
                )
        slot_y = getattr(drink_vision, "NONBATTLE_BAR_SLOT_Y", 1178)
        try:
            counts, unknown = drink_vision.count_held_bar_drinks(
                image,
                slot_y=slot_y,
                ocr_fn=ocr_fn,
            )
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料领取页: 左下饮料栏视觉统计异常，降级忽略持有上限 {exc!r}")
            return Counter(), 0
        return Counter(counts), int(unknown or 0)

    def _select_priority_supply_drink(
        self,
        context: Context,
        priority_names: list[str],
        disabled_names=(),
        *,
        profession: Optional[str] = None,
        held_counts: Optional[dict[str, int]] = None,
        max_counts: Optional[dict[str, int]] = None,
    ):
        """读完三瓶后择优；禁用不参与兜底；已达持有上限的候选降权至未满上限优先与流派兜底之后。"""
        priority = {common._hif_drink_name_key(name): rank for rank, name in enumerate(priority_names)}
        disabled = {common._hif_drink_name_key(name) for name in disabled_names}
        if profession is None:
            profession = getattr(self, "_receive_profession", None)
        if held_counts is None:
            held_counts = getattr(self, "_receive_held_counts", None)
        if max_counts is None:
            cached_caps = getattr(self, "_receive_max_counts", _UNSET)
            max_counts = None if cached_caps is _UNSET else cached_caps
        held_by_key = _normalize_drink_count_map(held_counts)
        cap_by_key = _normalize_drink_cap_map(max_counts)

        self._supply_fallback_pos = None
        self._supply_target_name = None
        uncapped_priority = []
        at_cap_priority = []
        uncapped_named_fallback = []
        at_cap_fallback = []
        unnamed_fallback = []
        for index, pos in enumerate(self.SUPPLY_DRINK_SLOTS):
            common.check_stop(context)
            self._click(context, pos)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            name = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
            logger.debug(f"HIF饮料领取页: 第{index + 1}瓶 名称=[{name}]")
            key = common._hif_drink_name_key(name)
            if key in disabled:
                logger.debug(f"HIF饮料领取页: 第{index + 1}瓶「{name}」已勾选不使用，跳过")
                continue
            if not key and disabled:
                logger.warning(f"HIF饮料领取页: 第{index + 1}瓶名称不明，不能排除不使用，跳过")
                continue
            cap = cap_by_key.get(key)
            at_cap = cap is not None and held_by_key.get(key, 0) >= cap
            rank = priority.get(key)
            if rank is not None:
                (at_cap_priority if at_cap else uncapped_priority).append((rank, index, pos, name))
            elif key:
                (at_cap_fallback if at_cap else uncapped_named_fallback).append((pos, name))
            else:
                unnamed_fallback.append(pos)

        def _format_at_cap(entries) -> str:
            labels = []
            for item in entries:
                entry_name = item[-1]
                k = common._hif_drink_name_key(entry_name)
                labels.append(f"{entry_name}({held_by_key.get(k, 0)}/{cap_by_key[k]})")
            return ", ".join(dict.fromkeys(labels))

        def _choose_fallback(entries) -> tuple[object, str]:
            if profession:
                pick = drink_policy.choose_fallback_drink(
                    [entry_name for _, entry_name in entries],
                    profession,
                    disabled_names=disabled_names,
                )
                if pick is not None:
                    return entries[pick]
            return entries[0]

        def _confirm_priority(index: int, pos, name: str, log_msg: str, fallback_pool: list):
            logger.info(log_msg)
            self._click(context, pos)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            confirmed = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
            if common._hif_drink_name_key(confirmed) == common._hif_drink_name_key(name):
                self._supply_target_name = name
                return pos
            self._supply_fallback_pos = next((other for other in fallback_pool if other != pos), None)
            logger.warning(f"HIF饮料领取页: 复选第{index + 1}瓶后名称=[{confirmed}]，未确认目标，改用可选兜底")
            return None

        fallback_order = [
            *(pos for _, _, pos, _ in sorted(uncapped_priority)),
            *(pos for pos, _ in uncapped_named_fallback),
            *unnamed_fallback,
            *(pos for _, _, pos, _ in sorted(at_cap_priority)),
            *(pos for pos, _ in at_cap_fallback),
        ]

        if uncapped_priority:
            rank, index, pos, name = min(uncapped_priority)
            demoted = [item for item in at_cap_priority if item[0] < rank]
            if demoted:
                msg = (
                    f"HIF饮料领取页: 持有上限降权[{_format_at_cap(demoted)}]，"
                    f"改选第{index + 1}瓶「{name}」(名单第{rank + 1}位)"
                )
            else:
                msg = f"HIF饮料领取页: 三瓶比较后选择第{index + 1}瓶「{name}」(名单第{rank + 1}位)"
            return _confirm_priority(index, pos, name, msg, fallback_order)

        if uncapped_named_fallback:
            chosen_pos, chosen_name = _choose_fallback(uncapped_named_fallback)
            self._supply_fallback_pos = chosen_pos
            demoted_all = [*at_cap_priority, *at_cap_fallback]
            if demoted_all:
                logger.info(
                    f"HIF饮料领取页: 持有上限降权[{_format_at_cap(demoted_all)}]，"
                    f"改选未满上限兜底「{chosen_name}」"
                )
            elif profession:
                logger.info(f"HIF饮料领取页: 三瓶均未命中当前职业名单，按流派效果评分兜底「{chosen_name}」")
            else:
                logger.info("HIF饮料领取页: 三瓶均未命中当前职业名单，改选首个未禁用候选")
            return None

        if at_cap_priority:
            rank, index, pos, name = min(at_cap_priority)
            msg = (
                f"HIF饮料领取页: 可选候选均已达持有上限[{_format_at_cap(at_cap_priority)}]，"
                f"仍按优先级选择第{index + 1}瓶「{name}」(名单第{rank + 1}位)"
            )
            return _confirm_priority(index, pos, name, msg, fallback_order)

        if at_cap_fallback:
            chosen_pos, chosen_name = _choose_fallback(at_cap_fallback)
            self._supply_fallback_pos = chosen_pos
            logger.info(
                f"HIF饮料领取页: 可选候选均已达持有上限[{_format_at_cap(at_cap_fallback)}]，"
                f"仍按兜底选择「{chosen_name}」"
            )
            return None

        if unnamed_fallback:
            self._supply_fallback_pos = unnamed_fallback[0]
        logger.info("HIF饮料领取页: 三瓶均未命中当前职业名单，改选首个未禁用候选")
        return None

    def _has_receive_cap_banner(self, context: Context, image) -> bool:
        """识别满栏领取页底部的红色「Pドリンク所持上限」标签（勾选式上限弹窗标题不在此区域）。"""
        run_reco = getattr(context, "run_recognition", None)
        if not callable(run_reco):
            return False
        try:
            full = run_reco(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.RECEIVE_CAP_BANNER_ROI,
                        "expected": self.RECEIVE_CAP_BANNER_EXPECTED,
                    }
                },
            )
            return bool(full and full.hit)
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料领取页: 所持上限标签 OCR 异常 {e!r}")
            return False

    def _is_receive_drink_screen(self, context: Context, image) -> bool:
        """确认当前为普通的「受け取るPドリンク」选择页。"""
        self._receive_cap_banner_hit = False
        try:
            reco = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.RECEIVE_PROMPT_ROI,
                        "expected": self.RECEIVE_PROMPT_EXPECTED,
                    }
                },
            )
            if reco and reco.hit:
                return True
            if self._has_receive_cap_banner(context, image):
                self._receive_cap_banner_hit = True
                return True
            return False
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料领取页: 领取页 OCR 异常 {e!r}")
            return False

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            return self._run_receive(context, argv)
        except _InventoryHandedBack:
            return True
        except HifDrinkFlowError as error:
            if context is not None and getattr(context.tasker, 'stopping', False):
                logger.info('HIF饮料领取页: 任务已停止，取消后续操作')
            else:
                logger.error(f'HIF饮料领取页: {error}；返回任务失败状态，不让异常越过 Agent 回调')
            return False

    def _run_receive(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        first_image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        self._receive_cap_banner_hit = False
        if not self._is_receive_drink_screen(context, first_image):
            logger.warning("HIF饮料领取页: 未识别到受け取るPドリンク，不执行领取逻辑")
            return False
        first_image, filled = self._wait_for_bar_stable(context, first_image)
        common.check_stop(context)
        cap_banner = bool(getattr(self, "_receive_cap_banner_hit", False))
        if filled < 4 and not cap_banner:
            cap_banner = self._has_receive_cap_banner(context, first_image)
        bar_full = filled >= 4 or cap_banner
        logger.info(f"HIF饮料领取页: 饮料栏稳定，已识别{filled}瓶{'（含上限标签）' if cap_banner else ''}")
        profession = ProduceHIF__ProduceCardsAuto._load_hif_profession(context)
        priority_names = _hif_drink_priority_names(context)
        disabled_names = _hif_drink_priority_names(context, disabled_only=True)
        max_counts = _hif_drink_max_counts(context, profession=profession, is_pre_battle2=False)
        held_bar_counts: Counter[str] = Counter()
        if max_counts:
            held_bar_counts, unknown_slots = self._count_held_bar_drinks(context, first_image)
            if held_bar_counts or unknown_slots:
                summary = ", ".join(f"{name}×{cnt}" for name, cnt in held_bar_counts.items()) or "无"
                unknown_part = f"，未知槽={unknown_slots}" if unknown_slots else ""
                logger.info(f"HIF饮料领取页: 左下栏视觉统计=[{summary}]{unknown_part}")
        self._receive_profession = profession
        self._receive_held_counts = held_bar_counts
        self._receive_max_counts = max_counts
        try:
            target_pos = self._select_priority_supply_drink(
                context, priority_names, disabled_names,
            )
            self._receive_profession = None
            self._receive_held_counts = None
            common.check_stop(context)
            target_selected = target_pos is not None
            if not target_selected and self._supply_fallback_pos is None:
                logger.warning("HIF饮料领取页: 三瓶均不可确认可领，尝试拒领后停止")
                return self._try_decline(context)

            if bar_full:
                if not target_selected:
                    logger.info('HIF满栏换饮料: 待领取栏没有已确认的面板目标，不舍弃手持饮料')
                    return self._try_decline(context)
                incoming = self._supply_target_name
                if not incoming or not self._make_inventory_room(context, incoming, priority_names, disabled_names):
                    common.check_stop(context)
                    logger.info('HIF满栏换饮料: 未执行腾位，保留手持并拒领')
                    return self._try_decline(context)
                # 舍弃会清空待领取栏的选中态；必须复选原目标并重新核对名称。
                self._click(context, target_pos)
                image = common._hif_nonbattle_screencap(context)
                common.check_stop(context)
                confirmed = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
                if common._hif_drink_name_key(confirmed) != common._hif_drink_name_key(incoming):
                    self._stop_inventory_flow(context, 'HIF满栏换饮料: 舍弃后复选的新饮料名称未确认，停止领取')
                logger.debug(f'HIF满栏换饮料: 已重新选中并确认待领取「{incoming}」')
        finally:
            self._receive_profession = None
            self._receive_held_counts = None
            self._receive_max_counts = _UNSET

        if not target_selected:
            self._click(context, self._supply_fallback_pos)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            fallback_name = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
            disabled_keys = {common._hif_drink_name_key(name) for name in disabled_names}
            fallback_key = common._hif_drink_name_key(fallback_name)
            if fallback_key in disabled_keys or (not fallback_key and disabled_keys):
                logger.warning(f"HIF饮料领取页: 兜底复选名称=[{fallback_name}]不可确认未禁用，停止领取")
                return self._try_decline(context)

        # 等待领取按钮 OCR 连续稳定，避开舍去/勾选后的过渡帧。
        box = self._wait_for_receive_button(context)
        common.check_stop(context)
        if box is not None:
            x = box[0] + box[2] // 2
            y = box[1] + box[3] // 2
            logger.debug(f"HIF饮料领取页: 点击受け取る @ ({x}, {y})")
            self._click(context, (x, y))
        else:
            logger.info(f"HIF饮料领取页: 未识别到受け取る，回退 @ {self.RECEIVE_POS}")
            self._click(context, self.RECEIVE_POS)
        return True

    def _inventory_popup_results(self, context, image):
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                'recognition': 'OCR', 'roi': self.HELD_DETAIL_ROI, 'expected': self.OCR_ALL}})
        return reco.filtered_results if reco and reco.hit else []

    @staticmethod
    def _inventory_actions(results):
        actions = {}
        for r in results:
            text = common._hif_drink_name_key(r.text)
            if 'キャンセル' in text or 'キヤンセル' in text:
                actions['cancel'] = list(r.box)
            elif text == '捨てる' and r.box[0] >= 480:
                actions['discard'] = list(r.box)
            elif text == '使う' and r.box[0] >= 350:
                actions['use'] = list(r.box)
        return actions

    @staticmethod
    def _inventory_boxes_stable(current, previous):
        # OCR 左边界不可靠（键前 × 图标时而并入文字框，左移约 30px），横向只比右边界；
        # 保留纵向约束，避免把弹窗滑入动画当成稳定。
        return bool(current and previous and current.keys() == previous.keys() and all(
            abs((box[0] + box[2]) - (previous[key][0] + previous[key][2])) <= 10
            and abs((box[1] + box[3] / 2) - (previous[key][1] + previous[key][3] / 2)) <= 6
            for key, box in current.items()))

    def _inventory_returned(self, context, image, results):
        # 动画中按钮暂时移出底部 ROI，不代表详情关闭。
        return (not self._inventory_actions(results)
                and not any('ドリンク詳細' in common._hif_drink_name_key(r.text) for r in results)
                and not any(re.search(r'捨て.*(?:ますか|[?？])', r.text or '') for r in results)
                and self._is_receive_drink_screen(context, image))

    def _inventory_detail(self, context: Context, pos) -> Optional[dict]:
        """展开普通持有饮料，连续读到同一完整名称后才允许比较或舍弃。"""
        with open(common.HIF_DRINK_CATALOG_PATH, encoding='utf-8') as file:
            catalog = {common._hif_drink_name_key(d['name']): d['name'] for d in json.load(file)['drinks']}
        self._click(context, pos, delay=0.2)
        previous_name, previous_actions, stable = None, None, 0
        deadline = _hif_recovery.now() + self.INVENTORY_ACTION_TIMEOUT
        while _hif_recovery.now() < deadline:
            if getattr(context.tasker, 'stopping', False):
                return None
            image = common._hif_nonbattle_screencap(context)
            results = self._inventory_popup_results(context, image)
            name, _ = ProduceHIF__ProduceCardsAuto._battle_drink_identity_from_results(results, catalog)
            actions = self._inventory_actions(results)
            ready = bool(name and 'cancel' in actions and 'discard' in actions)
            same = ready and name == previous_name and self._inventory_boxes_stable(actions, previous_actions)
            stable = stable + 1 if same else (1 if ready else 0)
            previous_name, previous_actions = name, actions
            if stable >= 3:
                logger.debug(f'HIF满栏换饮料: 详情名称及按钮位置已稳定「{name}」')
                return {'name': name, 'discard': actions['discard']}
            if not common.wait_running(context, 0.2):
                return None
        return None

    def _cancel_inventory_detail(self, context: Context) -> bool:
        deadline, stable = _hif_recovery.now() + self.INVENTORY_ACTION_TIMEOUT, 0
        previous, button_stable, attempts, last_click = None, 0, 0, None
        identity = None
        while _hif_recovery.now() < deadline:
            if getattr(context.tasker, 'stopping', False):
                return False
            image = common._hif_nonbattle_screencap(context)
            results = self._inventory_popup_results(context, image)
            closed = self._inventory_returned(context, image, results)
            stable = stable + 1 if closed else 0
            if stable >= 3:
                logger.debug('HIF满栏换饮料: 详情已关闭，领取页连续稳定，允许检查下一瓶')
                return True
            actions = self._inventory_actions(results)
            current = {'cancel': actions['cancel']} if 'cancel' in actions else {}
            button_stable = button_stable + 1 if self._inventory_boxes_stable(current, previous) else (1 if current else 0)
            previous = current
            retry_delay = 10.0 if attempts == 2 else 1.0
            if button_stable >= 3 and attempts < 3 and (last_click is None or _hif_recovery.now() - last_click >= retry_delay):
                with open(common.HIF_DRINK_CATALOG_PATH, encoding='utf-8') as file:
                    catalog = {common._hif_drink_name_key(d['name']): d['name'] for d in json.load(file)['drinks']}
                name, _ = ProduceHIF__ProduceCardsAuto._battle_drink_identity_from_results(results, catalog)
                if not name or identity is not None and name != identity:
                    logger.warning('HIF满栏换饮料: 无法确认同一详情，取消退出补点')
                    return False
                identity = name
                box = current['cancel']
                logger.debug(f'HIF满栏换饮料: 点击キャンセル，尝试{attempts + 1}/3 @ {box}')
                self._click(context, (box[0] + box[2] // 2, box[1] + box[3] // 2), delay=0.2)
                attempts, last_click, button_stable = attempts + 1, _hif_recovery.now(), 0
                # 按钮稳定识别与点击后的关闭确认分别计时。
                deadline = last_click + self.INVENTORY_ACTION_TIMEOUT
                if attempts == 2:
                    logger.warning('HIF满栏换饮料: 两次取消后继续观察10秒，再复核并最后重试')
                    deadline = last_click + 10.0 + self.INVENTORY_ACTION_TIMEOUT
            if not common.wait_running(context, 0.2):
                return False
        if common._hif_observe_result(context, lambda frame: self._inventory_returned(
                context, frame, self._inventory_popup_results(context, frame)), timeout=self.INVENTORY_ACTION_TIMEOUT):
            logger.info('HIF满栏换饮料: 超时复核确认详情已关闭，返回领取页')
            return True
        return False

    @staticmethod
    def _replacement_slot(
        held: list[str],
        incoming: str,
        priority_names: list[str],
        disabled_names=(),
        protected_names=(),
        *,
        max_counts: Optional[dict[str, int]] = None,
    ) -> Optional[int]:
        ranks = {common._hif_drink_name_key(name): i for i, name in enumerate(priority_names)}
        disabled = {common._hif_drink_name_key(name) for name in disabled_names}
        protected = {common._hif_drink_name_key(name) for name in protected_names}
        if not incoming or not held or any(not name for name in held):
            return None
        incoming_key = common._hif_drink_name_key(incoming)
        if incoming_key not in ranks:
            return None
        cap_by_key = _normalize_drink_cap_map(max_counts)
        held_counts = Counter(common._hif_drink_name_key(name) for name in held)
        incoming_cap = cap_by_key.get(incoming_key)
        if incoming_cap is not None and held_counts[incoming_key] >= incoming_cap:
            return None

        def rank(name):
            key = common._hif_drink_name_key(name)
            return len(ranks) + 1 if key in disabled else ranks.get(key, len(ranks))

        # 优先淘汰手持中超自身上限的多余副本（即使勾选购买保护）；同类按优先级从低到高/末槽淘汰。
        over_cap_candidates = [
            i for i, name in enumerate(held)
            if (held_cap := cap_by_key.get(common._hif_drink_name_key(name))) is not None
            and held_counts[common._hif_drink_name_key(name)] > held_cap
        ]
        if over_cap_candidates:
            return max(over_cap_candidates, key=lambda i: (rank(held[i]), i))
        # 无超上限副本时只保护勾选购买的饮料；其余取最低优先级，同级时取最右一瓶。
        candidates = [i for i, name in enumerate(held) if common._hif_drink_name_key(name) not in protected]
        if not candidates:
            return None
        return max(candidates, key=lambda i: (rank(held[i]), i))

    def _stop_inventory_flow(self, context: Context, message: str, *, still_there=None):
        if getattr(context.tasker, 'stopping', False):
            raise HifDrinkFlowError('任务已停止，取消后续饮料操作')
        # 舍弃待确认时 _hif_timeout 直接停止，避免重复舍弃；其余情况宽限观察后交回入口。
        if common._hif_timeout(
            context, 'ProduceHIFDrinkFullFlag', '满栏饮料操作', message, still_there=still_there,
        ):
            raise _InventoryHandedBack(message)
        raise HifDrinkFlowError(message)

    def _discard_inventory_drink(self, context: Context, pos, expected_name: str) -> bool:
        detail = self._inventory_detail(context, pos)
        if not detail or detail['name'] != expected_name or not detail['discard']:
            self._stop_inventory_flow(
                context,
                'HIF满栏换饮料: 无法复核待舍弃饮料及捨てる按钮，停止',
                still_there=lambda img: bool(self._inventory_actions(self._inventory_popup_results(context, img))),
            )
        box = detail['discard']
        _hif_recovery.pending = f'舍弃饮料:{expected_name}'
        logger.info(f'HIF满栏换饮料: 确认舍弃「{expected_name}」@ {pos}')
        self._click(context, (box[0] + box[2] // 2, box[1] + box[3] // 2), delay=0.2)
        deadline, stable = _hif_recovery.now() + self.INVENTORY_ACTION_TIMEOUT, 0
        previous, button_stable, attempts, last_click = None, 0, 0, None
        while _hif_recovery.now() < deadline:
            if getattr(context.tasker, 'stopping', False):
                return False
            image = common._hif_nonbattle_screencap(context)
            results = self._inventory_popup_results(context, image)
            ready = (self._bar_filled_count(image) == 3
                     and self._inventory_returned(context, image, results))
            stable = stable + 1 if ready else 0
            if stable >= 3:
                logger.debug('HIF满栏换饮料: 已确认4→3瓶，返回领取页')
                _hif_recovery.pending = None
                return True
            questions = [r for r in results if re.search(r'捨て.*(?:ますか|[?？])', r.text or '')
                         and common._hif_drink_name_key(expected_name) in common._hif_drink_name_key(r.text)]
            question_bottom = max((r.box[1] + r.box[3] for r in questions), default=1280)
            buttons = {common._hif_drink_name_key(r.text): r.box for r in results
                       if common._hif_drink_name_key(r.text) in ('はい', 'いいえ') and r.box[1] > question_bottom}
            current = {'question': questions[0].box, **buttons} if questions and 'はい' in buttons and 'いいえ' in buttons else {}
            button_stable = button_stable + 1 if self._inventory_boxes_stable(current, previous) else (1 if current else 0)
            previous = current
            if button_stable >= 3 and (last_click is None or _hif_recovery.now() - last_click >= 1):
                if attempts < 2:
                    box = buttons['はい']
                    logger.debug(f'HIF满栏换饮料: 同名废弃确认及按钮位置已稳定，点击はい，尝试{attempts + 1}/2')
                    self._click(context, (box[0] + box[2] // 2, box[1] + box[3] // 2), delay=0.2)
                    attempts, last_click, button_stable = attempts + 1, _hif_recovery.now(), 0
                else:
                    # 同一确认窗仍存在，明确没有执行舍弃；取消并拒领即可继续培育。
                    box = buttons['いいえ']
                    self._click(context, (box[0] + box[2] // 2, box[1] + box[3] // 2), delay=0.5)
                    if self._cancel_inventory_detail(context):
                        image = common._hif_nonbattle_screencap(context)
                        if self._bar_filled_count(image) == 4:
                            logger.warning('HIF满栏换饮料: 确认未生效，已取消且保留4瓶，本次拒领并继续任务')
                            _hif_recovery.pending = None
                            return False
                    break
            if not common.wait_running(context, 0.2):
                return False
        if common._hif_observe_result(context, lambda frame: self._bar_filled_count(frame) == 3
                and self._inventory_returned(context, frame, self._inventory_popup_results(context, frame))):
            _hif_recovery.pending = None
            logger.info('HIF结果复核: 舍弃延迟生效，已确认4→3瓶，不重复舍弃')
            return True
        self._stop_inventory_flow(context, 'HIF满栏换饮料: 舍弃后未确认数量减少，停止，避免重复舍弃')

    def _make_inventory_room(
        self,
        context,
        incoming: str,
        priority_names: list[str],
        disabled_names=(),
        *,
        max_counts: Optional[dict[str, int]] = None,
    ) -> bool:
        held = []
        for i, x in enumerate(self.BAR_SLOT_X):
            common.check_stop(context)
            detail = self._inventory_detail(context, (x, self.BAR_SLOT_Y))
            common.check_stop(context)
            if not self._cancel_inventory_detail(context):
                common.check_stop(context)
                self._stop_inventory_flow(
                    context,
                    'HIF满栏换饮料: 持有饮料详情未关闭，停止',
                    still_there=lambda img: bool(self._inventory_actions(self._inventory_popup_results(context, img))),
                )
            if not detail:
                logger.warning(f'HIF满栏换饮料: 第{i + 1}瓶名称未确认，保留全部手持饮料')
                return False
            held.append(detail['name'])
        resolved_max_counts = max_counts
        if resolved_max_counts is None:
            cached_caps = getattr(self, "_receive_max_counts", _UNSET)
            resolved_max_counts = _hif_drink_max_counts(context) if cached_caps is _UNSET else cached_caps
        cap_by_key = _normalize_drink_cap_map(resolved_max_counts)
        held_counts = Counter(common._hif_drink_name_key(name) for name in held)
        incoming_key = common._hif_drink_name_key(incoming)
        incoming_cap = cap_by_key.get(incoming_key)
        if incoming_cap is not None and held_counts[incoming_key] >= incoming_cap:
            logger.info(
                f'HIF满栏换饮料: 待领取「{incoming}」已达通用持有上限({held_counts[incoming_key]}/{incoming_cap})，拒领不换'
            )
            return False
        protected_names = _hif_drink_priority_names(context, purchase_only=True, include_disabled=False)
        index = self._replacement_slot(
            held,
            incoming,
            priority_names,
            disabled_names,
            protected_names,
            max_counts=resolved_max_counts,
        )
        over_cap_tag = ""
        if index is not None:
            chosen_key = common._hif_drink_name_key(held[index])
            chosen_cap = cap_by_key.get(chosen_key)
            if chosen_cap is not None and held_counts[chosen_key] > chosen_cap:
                over_cap_tag = f"（超上限副本 {held_counts[chosen_key]}/{chosen_cap}）"
        logger.info(
            f'HIF满栏换饮料: 持有={held}，新饮料={incoming}，'
            f'待舍弃槽={index + 1 if index is not None else "无"}{over_cap_tag}'
        )
        if index is None:
            return False
        return self._discard_inventory_drink(context, (self.BAR_SLOT_X[index], self.BAR_SLOT_Y), held[index])

    def _try_decline(self, context) -> bool:
        """满栏拒领：OCR「受け取らないで」文本，点击其下方按钮。成功返回 True。"""
        common.check_stop(context)
        image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        try:
            reco_detail = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.DECLINE_ROI,
                        "expected": self.DECLINE_EXPECTED,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料领取页: 受け取らないで OCR 异常 {e!r}")
            return False
        if not (reco_detail and reco_detail.hit and reco_detail.filtered_results):
            # 领取满栏页先切换「受け取らない」，随后才出现拒领确认文字。
            option = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
                pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                    'recognition': 'OCR', 'roi': [180, 960, 350, 95], 'expected': '受け取らない'}})
            if not (option and option.hit and option.filtered_results):
                return False
            box = option.filtered_results[0].box
            self._click(context, (box[0] + box[2] // 2, box[1] + box[3] // 2), delay=0.2)
            deadline = _hif_recovery.now() + self.RECEIVE_BUTTON_TIMEOUT
            while _hif_recovery.now() < deadline:
                common.check_stop(context)
                image = common._hif_nonbattle_screencap(context)
                common.check_stop(context)
                reco_detail = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
                    pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                        'recognition': 'OCR', 'roi': self.DECLINE_ROI, 'expected': self.DECLINE_EXPECTED}})
                if reco_detail and reco_detail.hit and reco_detail.filtered_results:
                    break
                if not common.wait_running(context, 0.2):
                    raise common.HifTaskStopped()
            else:
                logger.warning('HIF饮料领取页: 拒领选项点击后未确认文字变化，不点领取')
                return False
        res = sorted(reco_detail.filtered_results, key=lambda r: r.box[0])[0]
        box = res.box
        x = box[0] + box[2] // 2
        y = box[1] + box[3] // 2 + self.DECLINE_OFFSET_Y
        logger.info(f"HIF饮料领取页: 点击受け取らないで @ ({x}, {y})")
        self._click(context, (x, y))
        return True

    def _ocr_receive_button(self, context, image):
        """OCR 定位底部「受け取る」，返回 [x,y,w,h]；识别不到返回 None。"""
        try:
            reco_detail = context.run_recognition(
                "ProduceHIF__ProduceRecognitionScore",
                image,
                pipeline_override={
                    "ProduceHIF__ProduceRecognitionScore": {
                        "recognition": "OCR",
                        "roi": self.BUTTON_ROI,
                        "expected": self.BUTTON_EXPECTED,
                    }
                },
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(f"HIF饮料领取页: 受け取る OCR 异常 {e!r}")
            return None
        if reco_detail and reco_detail.hit and reco_detail.filtered_results:
            res = sorted(reco_detail.filtered_results, key=lambda r: r.box[0])[0]
            return list(res.box)
        return None

    def _wait_for_receive_button(self, context):
        deadline = _hif_recovery.now() + self.RECEIVE_BUTTON_TIMEOUT
        stable = 0
        box = None
        while _hif_recovery.now() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            current = self._ocr_receive_button(context, image)
            if (
                current is not None
                and box is not None
                and len(current) >= 4
                and len(box) >= 4
                and max(abs(a - b) for a, b in zip(current[:4], box[:4])) <= 3
            ):
                stable += 1
                if stable >= self.RECEIVE_BUTTON_STABLE_COUNT:
                    return current
            else:
                box = current
                stable = 1 if current is not None else 0
            if not common.wait_running(context, self.RECEIVE_BUTTON_POLL_INTERVAL):
                raise common.HifTaskStopped()
        return None
