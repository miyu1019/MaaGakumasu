"""HIF 饮料：按职业面板读取饮料名单，P饮料领取页与所持上限保留页。"""
import re
import sys
import json
import time
import inspect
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


def _log_debug(message: str) -> None:
    """安全写入 DEBUG 日志，兼容仅提供 info/warning 的精简测试桩。"""
    debug_fn = getattr(logger, "debug", None)
    if callable(debug_fn):
        debug_fn(message)


def _drink_bar_slot_centers() -> tuple[tuple[int, int], ...]:
    """从 drink_vision 派生左下饮料栏 4 槽中心；stub numpy 环境安全降级防污染 sys.modules。"""
    mod = sys.modules.get("numpy")
    if mod is not None and not hasattr(mod, "ndarray"):
        return ((62, 1213), (146, 1213), (232, 1213), (317, 1213))
    from extensions.hif import drink_vision
    return drink_vision.BAR_SLOT_CENTERS


def _accepts_kwarg(fn, name: str) -> bool:
    """判断可调用对象是否接受指定关键字参数（兼容旧单测 lambda *_ 桩函数）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    param = sig.parameters.get(name)
    if param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ):
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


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
        _log_debug(f"HIF饮料配置读取失败详情: {exc!r}")
        logger.warning(f"HIF饮料配置读取失败：{exc}，本次不按策略名单选择")
        return []
    names_by_id = {item.get("id"): item.get("name") for item in drinks if isinstance(item, dict)}
    entries = profiles.get(profession, []) if isinstance(profiles, dict) else []
    if not isinstance(entries, list):
        logger.warning(f"HIF饮料配置无效: 职业「{profession}」的饮料名单格式无效")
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
    _catalog_names_cache = None
    POLL_INTERVAL = 0.2

    @staticmethod
    def _screencap(context: Context):
        return common._hif_nonbattle_screencap(context)

    @staticmethod
    def _swipe(context: Context, x1: int, y1: int, x2: int, y2: int, duration: int = 650) -> bool:
        return common.swipe_running(context, x1, y1, x2, y2, duration, end_hold=350)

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

    @staticmethod
    def _log_direct(level: str, message: str) -> None:
        log_fn = getattr(logger, level, None)
        if callable(log_fn):
            log_fn(message)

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
            _log_debug(f"HIF饮料持有上限页: 读取剩余可选数量异常详情 {e!r}")
            logger.warning(f"HIF饮料持有上限页: 读取剩余可选数量异常：{e}")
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
            _log_debug(f"HIF饮料持有上限页: 检查页面状态异常详情 {e!r}")
            logger.warning(f"HIF饮料持有上限页: 检查页面状态异常：{e}")
            return True

    @staticmethod
    def _keep_button_enabled(image) -> bool:
        from extensions.hif import drink_vision, ui_vision
        frame = ui_vision.normalize_720p(image)
        if frame is None:
            return False
        return drink_vision.is_drink_use_button_active(frame, [260, 1125, 85, 60])



    def _page_headers(self, context, image):
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {'recognition': 'OCR',
                'roi': [40, 275, 620, 790], 'expected': '受け取った.*ドリンク|手持ち.*ドリンク'}})
        headers = {}
        for result in self._results(reco):
            box = common.coerce_box4(getattr(result, "box", None), require_positive=True)
            if box is None:
                continue
            text = common._hif_drink_name_key(result.text)
            if '受け取った' in text:
                headers['received'] = box[1] + box[3]
            elif '手持ち' in text:
                headers['held'] = box[1] + box[3]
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
            logger.debug(
                f'HIF饮料持有上限页: 「{name}」图标未匹配（0.82且领先0.04，或0.72且领先0.20），本瓶得分={own}，排名={rank}，'
                f'前3={[(n, round(s, 3)) for s, n in scores[:3]]}'
            )
            if row.get('icon') is None:
                return
            folder = Path(common.BASE_DIR) / 'debug' / 'custom' / 'hif_drink_icons'
            folder.mkdir(parents=True, exist_ok=True)
            drink_id = next((d['id'] for d in catalog if d['name'] == name), 'unknown')
            path = folder / f'{time.time_ns()}-{drink_id}.png'
            ok, encoded = cv2.imencode('.png', row['icon'])
            if ok and encoded is not None:
                path.write_bytes(encoded.tobytes())
                logger.debug(f'HIF饮料持有上限页: 未匹配图标裁图 {path}')
        except Exception as error:  # pylint: disable=broad-except
            # 诊断失败不能影响勾选流程。
            logger.debug(f'HIF饮料持有上限页: 保存未匹配图标失败 {error!r}')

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
                lambda img, roi: ui_ops.read_ocr_results(context, img, roi, expected="青汁", log_label="HIF饮料持有上限页"),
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
            raise KeepPageError('信息按钮点击前无法确认剩余可选数量')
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
            close = next(
                (
                    list(b)
                    for r in results
                    if '閉じる' in r.text
                    and (b := common.coerce_box4(getattr(r, 'box', None), require_positive=True)) is not None
                    and b[1] > 1050
                ),
                None,
            )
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
            raise KeepPageError('饮料详情弹窗未能稳定打开')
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
                    raise KeepPageError('信息按钮操作改变了剩余可选数量')
                if name:
                    self._log_unmatched_icon(row, name, catalog)
                return name
            close = next(
                (
                    list(b)
                    for r in results
                    if '閉じる' in r.text
                    and (b := common.coerce_box4(getattr(r, 'box', None), require_positive=True)) is not None
                    and b[1] > 1050
                ),
                None,
            )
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

    @classmethod
    def _keep_catalog_names(cls) -> dict[str, str]:
        path = Path(common.HIF_DRINK_CATALOG_PATH)
        path_str = str(path)
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = -1
        cached = cls._catalog_names_cache
        if cached is not None and cached[0] == path_str and cached[1] == mtime_ns:
            return cached[2]
        with open(path, encoding='utf-8') as file:
            names = {common._hif_drink_name_key(d['name']): d['name'] for d in json.load(file)['drinks']}
        cls._catalog_names_cache = (path_str, mtime_ns, names)
        return names

    def _keep_after_submit_state(self, context, image):
        from extensions.hif import drink_keep
        if drink_keep._is_black_transition_frame(image):
            return 'unknown', None
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {'recognition': 'OCR',
                'roi': [0, 0, 720, 1280], 'expected': r'[^\n]+'}})
        results = [
            (r, b)
            for r in self._results(reco)
            if (b := common.coerce_box4(getattr(r, 'box', None), require_positive=True)) is not None
        ]
        if any(b[0] >= 500 and b[1] >= 1200 and 'CONNECTING' in (r.text or '').upper() for r, b in results):
            return 'connecting', None
        if any('Pドリンク所持上限' in common._hif_drink_name_key(r.text) and b[1] < 240 for r, b in results):
            return 'cap', None
        # 普通领取页的瓶身也有饮料名（如初星水），须先认领取提示与底部按钮。
        # 提示已出现而按钮仍在过渡时只等待，不能继续当领取动画点击。
        receive_prompt = any(
            420 <= b[1] < 800 and '受け取るPドリンクを選' in common._hif_drink_name_key(r.text)
            for r, b in results
        )
        if receive_prompt:
            ready = any(b[1] >= 1000 and common._hif_drink_name_key(r.text) == '受け取る' for r, b in results)
            return ('page' if ready else 'unknown'), None
        # 优先匹配具体饮料名，再兜底顶部 SP 横幅（消除顶部常驻横幅遮蔽饮料名与抖动）。
        names = self._keep_catalog_names()
        for result, box in results:
            if box[0] >= 170 and box[1] >= 740 and box[3] >= 20:
                text = common._hif_drink_name_key(result.text)
                # 领取横幅的饮料图标可能被 OCR 合并为名称前的一两个字符。
                # 只容忍完整目录名称前的短前缀，不模糊匹配名称或效果文案。
                matches = [name for key, name in names.items()
                           if text.endswith(key) and len(text) - len(key) <= 2]
                if len(matches) == 1:
                    return 'reward', matches[0]
        banner = [common._hif_drink_name_key(r.text) for r, b in results if 420 <= b[1] <= 560]
        if (any(re.fullmatch(r'(?:ダンス|ボーカル|ビジュアル)SPレッスン終了時[、,]?', text) for text in banner)
                and any(re.fullmatch(r'ランダムなPドリンクを[12１２]つ獲得', text) for text in banner)):
            return 'reward', 'SPレッスン追加飲料'
        # 已渲染就绪的下游 UI（剧情 / 已出字卡片结果浮层 / 本战），供 departed 后免 view_stable 快速交接。
        bottom_upper = [common._hif_drink_name_key(r.text).upper() for r, b in results if b[1] >= 1100]
        if any('SKIP' in t for t in bottom_upper) and any(('早送り' in t or 'AUTO' in t) for t in bottom_upper):
            return 'ready', 'story'
        if any(
            re.search(
                r'を(?:強化|削除|獲得)(?:しました|されました)|にチェンジしました|タップして次へ',
                common._hif_drink_name_key(r.text),
            )
            for r, _ in results
        ):
            return 'ready', 'overlay'
        if any(b[1] < 240 and '残りターン' in common._hif_drink_name_key(r.text) for r, b in results):
            return 'ready', 'battle'
        # 效果文案中的「レッスン」不能证明领取动画退出，只认标题或完整操作项。
        if any(re.fullmatch(r'(?:受け取る|差し入れ|相談|(?:SP)?授業|公開トレーニング|最終試験|おでかけ|休む|次へ)',
                           common._hif_drink_name_key(r.text)) for r, _ in results):
            return 'page', None
        if any(b[1] >= 740 and re.search(r'レッスン|ターン|体力|スキルカード|パラメータ|好印象|元気', r.text) for r, b in results):
            # 名称暂时漏识别时，不能把领取效果后面的主页标题当成可操作主页。
            return 'unknown', None
        if any(b[1] < 180 and 'HIF本戦' in common._hif_drink_name_key(r.text).upper().replace('.', '') for r, b in results):
            return 'page', None
        if any(b[1] >= 1000 and 'NOWLOADING' in common._hif_drink_name_key(r.text).upper() for r, b in results):
            return 'loading', None
        return 'unknown', None

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        from extensions.hif.drink_keep import KeepDrinkFlow, KeepPageError
        common.check_stop(context)
        image = self._screencap(context)
        common.check_stop(context)
        if not self._window_open(context, image):
            logger.warning('HIF饮料持有上限页: 未识别到持有上限弹窗，暂不操作')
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
        if enabled:
            limits_hint = f"（已设{len(max_counts)}种持有上限）" if max_counts else ""
            _log_debug(f"HIF饮料持有上限页: 按优先级保留饮料{limits_hint}")
        else:
            _log_debug("HIF饮料持有上限页: 未开启优先级保留，仅补齐空缺位")
        try:
            return KeepDrinkFlow(
                self, context, priority, disabled, profession=profession, max_counts=max_counts,
            ).run()
        except (KeepPageError, ValueError, OSError) as error:
            common.check_stop(context)
            logger.warning(f"HIF饮料持有上限页: {error}，转入等待恢复")
            # 上限页仍在时交回入口会重新扫描；离开后出现其他已知场景即继续。
            return common._hif_timeout(context, 'ProduceHIFDrinkFullKeepFlag', '持有上限页', str(error))


class _InventoryHandedBack(BaseException):
    """满栏换饮料超时后已宽限确认已知场景，结束本动作并交回入口；不能被流程内的 except Exception 吞掉。"""


class _VisualDiscardMismatch(Exception):
    """视觉预判的待舍弃槽位与详情弹窗实测名称不符，供满栏流程透明回退全 4 槽 OCR。"""

    def __init__(self, actual_name: str):
        super().__init__(actual_name)
        self.actual_name = actual_name


@AgentServer.custom_action("ProduceHIF__ProduceHIFDrinkAuto")
@_hif_date_interrupt
class ProduceHIF__ProduceHIFDrinkAuto(CustomAction):
    """HIF「受け取るPドリンク」领取：读完三瓶按名单择优；满4瓶有目标时舍弃最低优先非购买保护饮料后复选领取，否则拒领。"""

    CLICK_DELAY = 1.0
    _BAR_SLOT_CENTERS = _drink_bar_slot_centers()
    BAR_SLOT_X = [c[0] for c in _BAR_SLOT_CENTERS]  # 饮料栏4槽中心 x（对齐 drink_vision.BAR_SLOT_CENTERS）
    BAR_SLOT_Y = _BAR_SLOT_CENTERS[0][1]
    BAR_STABLE_TIMEOUT = 3.0
    BAR_STABLE_COUNT = 2
    BAR_STABLE_POLL_INTERVAL = 0.2
    RECEIVE_POS = (359, 1094)         # 底部「受け取る」按钮（实测坐标，OCR 失败时回退用）
    # 饮料领取页（3瓶）选项及选中后详情 OCR 区。
    SUPPLY_DRINK_SLOTS = [(220, 885), (360, 885), (500, 885)]
    SUPPLY_DRINK_NAME_ROI = [110, 480, 500, 70]
    RECEIVE_PROMPT_ROI = [80, 530, 560, 200]
    RECEIVE_PROMPT_EXPECTED = "受け取るPドリンク"
    RECEIVE_CAP_BANNER_ROI = [200, 1020, 320, 170]
    RECEIVE_CAP_BANNER_EXPECTED = "Pドリンク所持上限"
    OCR_ALL = r"[^\n]+"
    CARD_FIRST_POS = (221, 885)       # 无名单命中时选待领取第1瓶
    BUTTON_ROI = [200, 1030, 320, 140]  # 底部「受け取る」按钮 OCR 定位区
    BUTTON_EXPECTED = "受け取る"
    RECEIVE_BUTTON_COLOR_ROI = [285, 1075, 150, 40]  # 对齐上游 3342aca 领取按钮色彩判定区
    RECEIVE_BUTTON_READY_MIN_FRAC = 0.30
    RECEIVE_BUTTON_DIMMED_MIN_FRAC = 0.30
    RECEIVE_BUTTON_TIMEOUT = 5.0
    RECEIVE_BUTTON_STABLE_COUNT = 2
    RECEIVE_BUTTON_POLL_INTERVAL = 0.2
    HELD_DETAIL_ROI = [20, 440, 680, 810]
    INVENTORY_ACTION_TIMEOUT = 8.0
    # 满栏无可换入目标时拒领：OCR「受け取らない」选项与确认文案。
    DECLINE_OPTION_ROI = [180, 960, 350, 95]
    DECLINE_ROI = [0, 560, 720, 120]
    DECLINE_EXPECTED = "受け取らない"   # 前缀宽松: OCR 常把"受け取らないで"末端"で"读丢(饮料描述文字多/长时尤甚)
    DECLINE_OFFSET_Y = 466
    _RECEIVE_BTN_STATE_LABELS = {
        "ready": "亮橙可用",
        "dimmed": "暗橙不可用",
        "gray": "灰显不可用",
        "inactive": "未就绪",
        "unknown": "未知",
    }

    @staticmethod
    def _bar_full(image) -> bool:
        """逐槽检测内碟彩色饱和度判断是否已满4瓶（避开弹窗模态遮罩压暗背景）。"""
        return ProduceHIF__ProduceHIFDrinkAuto._bar_filled_count(image) >= 4

    @staticmethod
    def _bar_filled_count(image) -> int:
        """返回左下饮料栏已显示的饮料槽数（9:16 非 720p 自动归一化至 720×1280）。"""
        from extensions.hif import ui_vision
        frame = ui_vision.normalize_720p(image)
        if frame is None:
            return 0
        filled = 0
        for sx in ProduceHIF__ProduceHIFDrinkAuto.BAR_SLOT_X:
            if ProduceHIF__ProduceHIFDrinkAuto._slot_has_drink(
                frame, sx, ProduceHIF__ProduceHIFDrinkAuto.BAR_SLOT_Y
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
        logger.warning(f"HIF饮料领取页: 饮料栏状态未稳定，按当前识别的{filled}瓶继续")
        return image, filled

    @staticmethod
    def _slot_has_drink(
        image, cx: int, cy: int,
        radius: int = 20, sat_thresh: int = 60, frac_thresh: float = 0.10,
    ) -> bool:
        """委托 drink_vision.slot_has_drink：严格校验 ndarray、归一化 720p 并防彩底空杯误判。"""
        from extensions.hif import drink_vision
        return drink_vision.slot_has_drink(
            image,
            cx,
            cy,
            radius=radius,
            sat_thresh=sat_thresh,
            frac_thresh=frac_thresh,
        )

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
            _log_debug(f"HIF饮料领取页: 名称区域OCR异常 roi={roi} {e!r}")
            logger.warning(f"HIF饮料领取页: 识别待领取饮料名称异常：{e}")
            return ""
        if not (reco and reco.hit and reco.filtered_results):
            return ""
        names = [
            (result, box)
            for result in reco.filtered_results
            if (box := common.coerce_box4(getattr(result, "box", None), require_positive=True)) is not None
            and box[0] >= 160
            and box[3] >= 20
        ]
        return max(names, key=lambda item: item[1][3])[0].text if names else ""

    @staticmethod
    def _make_aojiru_ocr_fn(context: Context):
        if context is None or not callable(getattr(context, "run_recognition", None)):
            return None

        def _ocr_fn(tile, roi):
            return ui_ops.read_ocr_results(
                context, tile, roi, expected="青汁", log_label="HIF饮料领取页",
            )

        return _ocr_fn

    def _identify_supply_slots(self, context: Context, image) -> Optional[list[dict]]:
        """零点击视觉预筛 3 选 1 待领取候选瓶（接口不可用或异常时返回 None 优雅回退）。"""
        if image is None:
            return None
        try:
            from extensions.hif import drink_vision
        except Exception:  # pylint: disable=broad-except
            return None
        identify_fn = getattr(drink_vision, "identify_supply_drink_slots", None)
        if not callable(identify_fn):
            return None
        ocr_fn = self._make_aojiru_ocr_fn(context)
        try:
            slots = identify_fn(image, ocr_fn=ocr_fn)
        except Exception as exc:  # pylint: disable=broad-except
            _log_debug(f"HIF饮料领取页: 候选饮料图标识别异常详情 {exc!r}")
            logger.warning(f"HIF饮料领取页: 候选饮料图标识别异常，改为逐瓶查看：{exc}")
            return None
        if not isinstance(slots, (list, tuple)) or len(slots) != len(self.SUPPLY_DRINK_SLOTS):
            return None
        return list(slots)

    def _identify_held_bar_slots(self, context: Context, image) -> Optional[list[dict]]:
        """零点击逐槽识别左下饮料栏 4 瓶（接口不可用或异常时返回 None 优雅回退）。"""
        if image is None:
            return None
        try:
            from extensions.hif import drink_vision
        except Exception:  # pylint: disable=broad-except
            return None
        identify_fn = getattr(drink_vision, "identify_held_bar_drinks", None)
        if not callable(identify_fn):
            return None
        ocr_fn = self._make_aojiru_ocr_fn(context)
        slot_y = getattr(drink_vision, "NONBATTLE_BAR_SLOT_Y", 1178)
        try:
            slots = identify_fn(image, slot_y=slot_y, ocr_fn=ocr_fn)
        except Exception as exc:  # pylint: disable=broad-except
            _log_debug(f"HIF满栏换饮料: 当前持有饮料图标识别异常详情 {exc!r}")
            logger.warning(f"HIF满栏换饮料: 当前持有饮料图标识别异常，改为逐瓶查看：{exc}")
            return None
        if not isinstance(slots, (list, tuple)) or len(slots) != len(self.BAR_SLOT_X):
            return None
        return list(slots)

    def _count_held_bar_drinks(self, context: Context, image) -> tuple[Counter[str], int]:
        """零点击统计非战斗左下饮料栏明确持有计数与未知槽数（非真图安全降级）。"""
        try:
            from extensions.hif import drink_vision
        except Exception:  # pylint: disable=broad-except
            return Counter(), 0
        ocr_fn = self._make_aojiru_ocr_fn(context)
        slot_y = getattr(drink_vision, "NONBATTLE_BAR_SLOT_Y", 1178)
        try:
            counts, unknown = drink_vision.count_held_bar_drinks(
                image,
                slot_y=slot_y,
                ocr_fn=ocr_fn,
            )
        except Exception as exc:  # pylint: disable=broad-except
            _log_debug(f"HIF饮料领取页: 统计当前持有饮料异常详情 {exc!r}")
            logger.warning(f"HIF饮料领取页: 统计当前持有饮料异常，本次暂不校验持有上限：{exc}")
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
        first_image=None,
        bar_full: bool = False,
    ):
        """优先 0 点击图标预筛 3 选 1，仅对低置信槽或胜出槽做 OCR 核对；失配时透明补齐 3 槽 OCR 重选。"""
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
        self._supply_fallback_already_selected = False
        self._supply_target_name = None
        self._supply_no_target_reason = None
        self._supply_at_cap_summary = ""
        self._supply_decline_logged = False
        self._last_supply_select_image = first_image if first_image is not None else None

        slot_count = len(self.SUPPLY_DRINK_SLOTS)
        slot_names: list[str] = [""] * slot_count
        slot_source: list[Optional[str]] = [None] * slot_count
        last_clicked_index: Optional[int] = None

        vision_slots = self._identify_supply_slots(context, first_image)
        if vision_slots is not None:
            for i, item in enumerate(vision_slots):
                if not isinstance(item, dict):
                    continue
                logger.debug(
                    f"HIF饮料领取页: 第{i + 1}瓶视觉预筛 occupied={item.get('occupied')} "
                    f"name={item.get('matched_name')} score={item.get('score')} margin={item.get('margin')} "
                    f"second={item.get('second_name')}({item.get('second_score')}) "
                    f"collision={item.get('collision_ambiguous')} confident={item.get('confident')} "
                    f"reason={item.get('reason')}"
                )
                matched = item.get("matched_name")
                if (
                    item.get("occupied") is not False
                    and item.get("confident") is True
                    and isinstance(matched, str)
                    and matched.strip()
                ):
                    slot_names[i] = matched
                    slot_source[i] = "vision"

        vision_hit_count = sum(1 for src in slot_source if src == "vision")
        has_vision_hit = vision_hit_count > 0

        def _scan_slot_ocr(index: int) -> str:
            nonlocal last_clicked_index
            pos = self.SUPPLY_DRINK_SLOTS[index]
            common.check_stop(context)
            self._click(context, pos)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            self._last_supply_select_image = image
            name = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
            logger.debug(f"HIF饮料领取页: 第{index + 1}瓶 名称=[{name}]")
            slot_names[index] = name
            slot_source[index] = "ocr"
            last_clicked_index = index
            return name

        def _complete_remaining_ocr() -> None:
            for j in range(slot_count):
                if slot_source[j] != "ocr":
                    _scan_slot_ocr(j)

        for i in range(slot_count):
            if slot_source[i] is None:
                _scan_slot_ocr(i)

        def _format_at_cap(entries) -> str:
            labels = []
            for item in entries:
                entry_name = item[-1]
                k = common._hif_drink_name_key(entry_name)
                labels.append(f"{entry_name} {held_by_key.get(k, 0)}/{cap_by_key[k]}")
            return "、".join(dict.fromkeys(labels))

        def _choose_fallback(entries) -> tuple[int, object, str]:
            if profession:
                pick = drink_policy.choose_fallback_drink(
                    [entry_name for _, _, entry_name in entries],
                    profession,
                    disabled_names=disabled_names,
                )
                if pick is not None:
                    return entries[pick]
            return entries[0]

        def _classify_slots():
            uncapped_priority = []
            at_cap_priority = []
            uncapped_named_fallback = []
            at_cap_fallback = []
            unnamed_fallback = []
            for index, pos in enumerate(self.SUPPLY_DRINK_SLOTS):
                name = slot_names[index]
                key = common._hif_drink_name_key(name)
                if key in disabled:
                    logger.debug(f"HIF饮料领取页: 第{index + 1}瓶「{name}」已设为不使用（禁用），跳过")
                    continue
                if not key and disabled:
                    logger.warning(f"HIF饮料领取页: 第{index + 1}瓶名称未识别，为避免误领已设为不使用（禁用）的饮料，已跳过")
                    continue
                cap = cap_by_key.get(key)
                at_cap = cap is not None and held_by_key.get(key, 0) >= cap
                rank = priority.get(key)
                if rank is not None:
                    (at_cap_priority if at_cap else uncapped_priority).append((rank, index, pos, name))
                elif key:
                    (at_cap_fallback if at_cap else uncapped_named_fallback).append((index, pos, name))
                else:
                    unnamed_fallback.append((index, pos))
            fallback_order = [
                *(pos for _, _, pos, _ in sorted(uncapped_priority)),
                *(pos for _, pos, _ in uncapped_named_fallback),
                *(pos for _, pos in unnamed_fallback),
                *(pos for _, _, pos, _ in sorted(at_cap_priority)),
                *(pos for _, pos, _ in at_cap_fallback),
            ]
            return (
                uncapped_priority,
                at_cap_priority,
                uncapped_named_fallback,
                at_cap_fallback,
                unnamed_fallback,
                fallback_order,
            )

        def _confirm_ocr_priority(index: int, pos, name: str, log_msg: str, fallback_pool: list):
            nonlocal last_clicked_index
            logger.info(log_msg)
            self._click(context, pos)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            self._last_supply_select_image = image
            last_clicked_index = index
            confirmed = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
            if common._hif_drink_name_key(confirmed) == common._hif_drink_name_key(name):
                self._supply_target_name = name
                return pos
            self._supply_fallback_pos = next((other for other in fallback_pool if other != pos), None)
            self._supply_fallback_already_selected = False
            self._supply_no_target_reason = "confirm_failed"
            fallback_action = "改选备选饮料" if self._supply_fallback_pos is not None else "无其他备选饮料"
            logger.warning(
                f"HIF饮料领取页: 选中第{index + 1}瓶后读到「{confirmed or '未识别'}」，与目标不符，{fallback_action}"
            )
            return None

        # 最多两轮：首轮含视觉预筛槽位；一旦出现视觉与实测 OCR 不符，补齐全 3 槽 OCR 后必在次轮收敛。
        for attempt in range(2):
            (
                uncapped_priority,
                at_cap_priority,
                uncapped_named_fallback,
                at_cap_fallback,
                unnamed_fallback,
                fallback_order,
            ) = _classify_slots()

            def _try_priority(is_uncapped: bool):
                pool = uncapped_priority if is_uncapped else at_cap_priority
                rank, index, pos, name = min(pool)
                if is_uncapped:
                    demoted = [item for item in at_cap_priority if item[0] < rank]
                    if demoted:
                        base_msg = (
                            f"HIF饮料领取页: 已达持有上限延后（{_format_at_cap(demoted)}），"
                            f"改选第{index + 1}瓶「{name}」（名单第{rank + 1}位）"
                        )
                    elif has_vision_hit and attempt == 0:
                        names_text = "、".join(n or "未识别" for n in slot_names)
                        base_msg = (
                            f"HIF饮料领取页: 识别3瓶（{names_text}），"
                            f"选择第{index + 1}瓶「{name}」（名单第{rank + 1}位）"
                        )
                    else:
                        base_msg = f"HIF饮料领取页: 三瓶比较后选择第{index + 1}瓶「{name}」（名单第{rank + 1}位）"
                else:
                    base_msg = (
                        f"HIF饮料领取页: 可选候选均已达持有上限（{_format_at_cap(at_cap_priority)}），"
                        f"仍按优先级选择第{index + 1}瓶「{name}」（名单第{rank + 1}位）"
                    )

                if slot_source[index] == "vision":
                    confirmed = _scan_slot_ocr(index)
                    if common._hif_drink_name_key(confirmed) == common._hif_drink_name_key(name):
                        logger.info(base_msg)
                        self._supply_target_name = name
                        return True, pos
                    logger.warning(
                        f"HIF饮料领取页: 第{index + 1}瓶图标识别为「{name}」，"
                        f"点开核对实际为「{confirmed or '未识别'}」，改为逐瓶核对重选"
                    )
                    _complete_remaining_ocr()
                    return False, None

                if has_vision_hit and slot_source[index] == "ocr" and index == last_clicked_index:
                    logger.info(base_msg)
                    self._supply_target_name = name
                    return True, pos
                return True, _confirm_ocr_priority(index, pos, name, base_msg, fallback_order)

            def _try_fallback(is_uncapped: bool):
                pool = uncapped_named_fallback if is_uncapped else at_cap_fallback
                chosen_index, chosen_pos, chosen_name = _choose_fallback(pool)
                if at_cap_priority:
                    self._supply_no_target_reason = "at_cap"
                    self._supply_at_cap_summary = _format_at_cap(at_cap_priority)
                else:
                    self._supply_no_target_reason = "not_in_priority"

                if is_uncapped:
                    demoted_all = [*at_cap_priority, *at_cap_fallback]
                    if demoted_all:
                        fb_msg = (
                            f"HIF饮料领取页: 已达持有上限延后（{_format_at_cap(demoted_all)}），"
                            f"改选未满上限备选「{chosen_name}」"
                        )
                    elif has_vision_hit and attempt == 0:
                        names_text = "、".join(n or "未识别" for n in slot_names)
                        if profession:
                            fb_msg = (
                                f"HIF饮料领取页: 识别3瓶（{names_text}），未命中名单，"
                                f"按流派效果评分选择第{chosen_index + 1}瓶「{chosen_name}」"
                            )
                        else:
                            fb_msg = (
                                f"HIF饮料领取页: 识别3瓶（{names_text}），未命中名单，"
                                f"选择第{chosen_index + 1}瓶「{chosen_name}」"
                            )
                    elif profession:
                        fb_msg = f"HIF饮料领取页: 三瓶均未命中当前职业名单，按流派效果评分默认选择「{chosen_name}」"
                    else:
                        fb_msg = f"HIF饮料领取页: 三瓶均未命中当前职业名单，改选第{chosen_index + 1}瓶「{chosen_name}」"
                else:
                    order_label = "流派效果评分" if profession else "默认顺序"
                    fb_msg = (
                        f"HIF饮料领取页: 可选候选均已达持有上限（{_format_at_cap(at_cap_fallback)}），"
                        f"仍按{order_label}选择「{chosen_name}」"
                    )

                if slot_source[chosen_index] == "vision":
                    confirmed = _scan_slot_ocr(chosen_index)
                    if common._hif_drink_name_key(confirmed) == common._hif_drink_name_key(chosen_name):
                        self._supply_fallback_pos = chosen_pos
                        self._supply_fallback_already_selected = True
                        if bar_full:
                            _log_debug(fb_msg)
                        else:
                            logger.info(fb_msg)
                        return True
                    logger.warning(
                        f"HIF饮料领取页: 第{chosen_index + 1}瓶图标识别为「{chosen_name}」，"
                        f"点开核对实际为「{confirmed or '未识别'}」，改为逐瓶核对重选"
                    )
                    _complete_remaining_ocr()
                    return False

                self._supply_fallback_pos = chosen_pos
                self._supply_fallback_already_selected = (
                    has_vision_hit and slot_source[chosen_index] == "ocr" and chosen_index == last_clicked_index
                )
                if bar_full:
                    _log_debug(fb_msg)
                else:
                    logger.info(fb_msg)
                return True

            if uncapped_priority:
                done, chosen = _try_priority(True)
                if done:
                    return chosen
                continue

            if uncapped_named_fallback:
                if _try_fallback(True):
                    return None
                continue

            if at_cap_priority:
                done, chosen = _try_priority(False)
                if done:
                    return chosen
                continue

            if at_cap_fallback:
                if _try_fallback(False):
                    return None
                continue

            if unnamed_fallback:
                idx, pos = unnamed_fallback[0]
                self._supply_fallback_pos = pos
                self._supply_no_target_reason = "unnamed"
                if bar_full:
                    _log_debug(f"HIF饮料领取页: 三瓶名称均未识别，满栏不领取（候选第{idx + 1}瓶）")
                else:
                    logger.info(f"HIF饮料领取页: 三瓶名称均未识别，默认尝试第{idx + 1}瓶")
            else:
                self._supply_decline_logged = True
                if any(common._hif_drink_name_key(n) in disabled for n in slot_names if n):
                    logger.info("HIF饮料领取页: 三瓶均为已设为不使用（禁用）或未识别饮料，将改为拒领")
                else:
                    logger.info("HIF饮料领取页: 三瓶均无法确认可领取，将改为拒领")
            return None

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
            _log_debug(f"HIF饮料领取页: 持有上限提示识别异常详情 {e!r}")
            logger.warning(f"HIF饮料领取页: 持有上限提示识别异常：{e}")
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
            _log_debug(f"HIF饮料领取页: 领取页识别异常详情 {e!r}")
            logger.warning(f"HIF饮料领取页: 领取页识别异常：{e}")
            return False

    def _log_full_bar_no_target_decline(self) -> None:
        reason = getattr(self, "_supply_no_target_reason", None)
        if reason == "at_cap":
            cap_summary = getattr(self, "_supply_at_cap_summary", "")
            detail = f"（{cap_summary}）" if cap_summary else ""
            logger.info(f"HIF满栏换饮料: 名单内候选饮料均已达持有上限{detail}，保留当前持有饮料并拒领")
        elif reason == "confirm_failed":
            logger.info("HIF满栏换饮料: 优先饮料选中复核失败，保留当前持有饮料并拒领")
        elif reason == "unnamed":
            logger.info("HIF满栏换饮料: 待领取饮料名称均未识别，保留当前持有饮料并拒领")
        else:
            logger.info("HIF满栏换饮料: 待领取饮料均不在优先名单中，保留当前持有饮料并拒领")

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        self._inventory_failure_reported = False
        try:
            return self._run_receive(context, argv)
        except _InventoryHandedBack:
            return True
        except HifDrinkFlowError as error:
            if context is not None and getattr(context.tasker, 'stopping', False):
                logger.info('HIF饮料领取页: 任务已停止，取消后续操作')
            elif getattr(self, "_inventory_failure_reported", False):
                _log_debug(f"HIF饮料领取页: 异常已由安全停止链路记录，省略重复错误日志：{error}")
            else:
                err_detail = re.sub(r"^(?:HIF饮料领取页|HIF满栏换饮料)[:：]\s*", "", str(error).strip())
                suffix = "" if "停止" in err_detail or "中止" in err_detail else "，已中止本次操作"
                logger.error(f"HIF饮料领取页: {err_detail}{suffix}")
            return False
        finally:
            self._inventory_failure_reported = False

    def _run_receive(self, context: Context, argv: CustomAction.RunArg) -> bool:
        common.check_stop(context)
        first_image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        self._receive_cap_banner_hit = False
        if not self._is_receive_drink_screen(context, first_image):
            logger.warning("HIF饮料领取页: 未识别到饮料领取页，暂不操作")
            return False
        first_image, filled = self._wait_for_bar_stable(context, first_image)
        common.check_stop(context)
        cap_banner = bool(getattr(self, "_receive_cap_banner_hit", False))
        if filled < 4 and not cap_banner:
            cap_banner = self._has_receive_cap_banner(context, first_image)
        bar_full = filled >= 4 or cap_banner
        logger.debug(f"HIF饮料领取页: 饮料栏稳定，已识别{filled}瓶{'（含上限标签）' if cap_banner else ''}")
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
                logger.debug(f"HIF饮料领取页: 左下栏视觉统计=[{summary}]{unknown_part}")
        self._receive_profession = profession
        self._receive_held_counts = held_bar_counts
        self._receive_max_counts = max_counts
        self._last_supply_select_image = None
        self._supply_fallback_already_selected = False
        self._supply_no_target_reason = None
        self._supply_at_cap_summary = ""
        self._supply_decline_logged = False
        made_room = False
        try:
            select_kwargs = {}
            if _accepts_kwarg(self._select_priority_supply_drink, "first_image"):
                select_kwargs["first_image"] = first_image
            if _accepts_kwarg(self._select_priority_supply_drink, "bar_full"):
                select_kwargs["bar_full"] = bar_full
            target_pos = self._select_priority_supply_drink(
                context, priority_names, disabled_names, **select_kwargs,
            )
            self._receive_profession = None
            self._receive_held_counts = None
            common.check_stop(context)
            target_selected = target_pos is not None
            if not target_selected and self._supply_fallback_pos is None:
                if not getattr(self, "_supply_decline_logged", False):
                    logger.warning("HIF饮料领取页: 三瓶均无法确认可领取，尝试拒领")
                return self._try_decline(context)

            room_bar_image = first_image
            if not bar_full:
                post_select_image = self._last_supply_select_image
                if post_select_image is None:
                    post_select_image = common._hif_nonbattle_screencap(context)
                    common.check_stop(context)
                post_frame = common.normalized_image(post_select_image)
                if self._has_receive_cap_banner(context, post_select_image):
                    bar_full = True
                    room_bar_image = post_select_image
                    logger.debug("HIF饮料领取页: 选瓶后复查命中持有上限提示，转入满栏处理")
                elif post_frame is not None and self._bar_filled_count(post_frame) >= 4:
                    bar_full = True
                    room_bar_image = post_select_image
                    logger.debug("HIF饮料领取页: 选瓶后复查确认饮料栏已满4瓶，转入满栏处理")

            if bar_full:
                if not target_selected:
                    self._log_full_bar_no_target_decline()
                    return self._try_decline(context)
                incoming = self._supply_target_name
                if _accepts_kwarg(self._make_inventory_room, "bar_image"):
                    room_ok = bool(incoming) and self._make_inventory_room(
                        context, incoming, priority_names, disabled_names, bar_image=room_bar_image,
                    )
                else:
                    room_ok = bool(incoming) and self._make_inventory_room(
                        context, incoming, priority_names, disabled_names,
                    )
                if not room_ok:
                    common.check_stop(context)
                    logger.debug('HIF满栏换饮料: 未执行腾空位，保留当前持有饮料并拒领')
                    return self._try_decline(context)
                made_room = True
                # 舍弃会清空待领取栏的选中态；必须复选原目标并重新核对名称。
                self._click(context, target_pos)
                image = common._hif_nonbattle_screencap(context)
                common.check_stop(context)
                confirmed = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
                if common._hif_drink_name_key(confirmed) != common._hif_drink_name_key(incoming):
                    self._stop_inventory_flow(context, '舍弃后复选的新饮料名称未确认')
                logger.debug(f'HIF满栏换饮料: 已重新选中并确认待领取「{incoming}」')

            if not target_selected:
                if not getattr(self, "_supply_fallback_already_selected", False):
                    self._click(context, self._supply_fallback_pos)
                    image = common._hif_nonbattle_screencap(context)
                    common.check_stop(context)
                    fallback_name = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
                    disabled_keys = {common._hif_drink_name_key(name) for name in disabled_names}
                    fallback_key = common._hif_drink_name_key(fallback_name)
                    if fallback_key in disabled_keys:
                        logger.warning(f"HIF饮料领取页: 备选饮料「{fallback_name}」已设为不使用（禁用），改为拒领")
                        return self._try_decline(context)
                    if not fallback_key and disabled_keys:
                        logger.warning("HIF饮料领取页: 备选饮料名称未识别，无法确认未被禁用，改为拒领")
                        return self._try_decline(context)
                    fb_frame = common.normalized_image(image)
                    if self._has_receive_cap_banner(context, image) or (
                        fb_frame is not None and self._bar_filled_count(fb_frame) >= 4
                    ):
                        self._log_full_bar_no_target_decline()
                        return self._try_decline(context)

            # 等待领取按钮连续稳定且为亮橙可用态，避开过渡帧与满栏压暗态。
            box = self._wait_for_receive_button(context)
            common.check_stop(context)
            if box is not None:
                x = box[0] + box[2] // 2
                y = box[1] + box[3] // 2
                logger.debug(f"HIF饮料领取页: 点击受け取る @ ({x}, {y})")
                self._click(context, (x, y))
                return True
            return self._recover_unready_receive_button(
                context,
                target_selected=target_selected,
                target_pos=target_pos,
                priority_names=priority_names,
                disabled_names=disabled_names,
                made_room=made_room,
            )
        finally:
            self._receive_profession = None
            self._receive_held_counts = None
            self._receive_max_counts = _UNSET
            self._last_supply_select_image = None
            self._supply_fallback_already_selected = False
            self._supply_no_target_reason = None
            self._supply_at_cap_summary = ""
            self._supply_decline_logged = False

    def _inventory_popup_results(self, context, image):
        reco = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
            pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                'recognition': 'OCR', 'roi': self.HELD_DETAIL_ROI, 'expected': self.OCR_ALL}})
        return reco.filtered_results if reco and reco.hit else []

    @staticmethod
    def _inventory_actions(results):
        actions = {}
        for r in results:
            box = common.coerce_box4(getattr(r, "box", None), require_positive=True)
            if box is None:
                continue
            text = common._hif_drink_name_key(r.text)
            if 'キャンセル' in text or 'キヤンセル' in text:
                actions['cancel'] = list(box)
            elif text == '捨てる' and box[0] >= 480:
                actions['discard'] = list(box)
            elif text == '使う' and box[0] >= 350:
                actions['use'] = list(box)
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
                    logger.warning('HIF满栏换饮料: 饮料详情页状态异常，停止关闭重试')
                    return False
                identity = name
                box = current['cancel']
                logger.debug(f'HIF满栏换饮料: 点击キャンセル，尝试{attempts + 1}/3 @ {box}')
                self._click(context, (box[0] + box[2] // 2, box[1] + box[3] // 2), delay=0.2)
                attempts, last_click, button_stable = attempts + 1, _hif_recovery.now(), 0
                # 按钮稳定识别与点击后的关闭确认分别计时。
                deadline = last_click + self.INVENTORY_ACTION_TIMEOUT
                if attempts == 2:
                    logger.warning('HIF满栏换饮料: 关闭详情未生效，等待10秒后再次确认')
                    deadline = last_click + 10.0 + self.INVENTORY_ACTION_TIMEOUT
            if not common.wait_running(context, 0.2):
                return False
        if common._hif_observe_result(context, lambda frame: self._inventory_returned(
                context, frame, self._inventory_popup_results(context, frame)), timeout=self.INVENTORY_ACTION_TIMEOUT):
            logger.debug('HIF满栏换饮料: 超时复核确认详情已关闭，返回领取页')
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
        self._inventory_failure_reported = False
        timeout_fn = common._hif_timeout
        real_timeout = (
            callable(timeout_fn)
            and getattr(timeout_fn, "__name__", None) == "_hif_timeout"
            and getattr(timeout_fn, "__module__", "").endswith(".common")
        )
        if timeout_fn(
            context, 'ProduceHIFDrinkFullFlag', '满栏饮料操作', message, still_there=still_there,
        ):
            raise _InventoryHandedBack(message)
        if real_timeout:
            self._inventory_failure_reported = True
        raise HifDrinkFlowError(message)

    def _discard_inventory_drink(
        self,
        context: Context,
        pos,
        expected_name: str,
        *,
        allow_mismatch_fallback: bool = False,
    ) -> bool:
        detail = self._inventory_detail(context, pos)
        if allow_mismatch_fallback and detail and detail.get('name') and detail.get('name') != expected_name:
            actual_name = detail['name']
            common.check_stop(context)
            if not self._cancel_inventory_detail(context):
                common.check_stop(context)
                self._stop_inventory_flow(
                    context,
                    '持有饮料详情未关闭',
                    still_there=lambda img: bool(self._inventory_actions(self._inventory_popup_results(context, img))),
                )
            raise _VisualDiscardMismatch(actual_name)
        if not detail or detail['name'] != expected_name or not detail.get('discard'):
            self._stop_inventory_flow(
                context,
                '无法复核待舍弃饮料及「捨てる」按钮',
                still_there=lambda img: bool(self._inventory_actions(self._inventory_popup_results(context, img))),
            )
        box = detail['discard']
        _hif_recovery.pending = f'舍弃饮料:{expected_name}'
        logger.debug(f'HIF满栏换饮料: 确认舍弃「{expected_name}」@ {pos}')
        logger.info(f'HIF满栏换饮料: 确认舍弃「{expected_name}」')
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
            boxed_results = [
                (r, b)
                for r in results
                if (b := common.coerce_box4(getattr(r, 'box', None), require_positive=True)) is not None
            ]
            questions = [
                (r, b)
                for r, b in boxed_results
                if re.search(r'捨て.*(?:ますか|[?？])', r.text or '')
                and common._hif_drink_name_key(expected_name) in common._hif_drink_name_key(r.text)
            ]
            question_bottom = max((b[1] + b[3] for _, b in questions), default=1280)
            buttons = {
                common._hif_drink_name_key(r.text): list(b)
                for r, b in boxed_results
                if common._hif_drink_name_key(r.text) in ('はい', 'いいえ') and b[1] > question_bottom
            }
            current = {'question': list(questions[0][1]), **buttons} if questions and 'はい' in buttons and 'いいえ' in buttons else {}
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
                            logger.warning('HIF满栏换饮料: 舍弃确认未生效，已取消且保留4瓶，本次拒领并继续任务')
                            _hif_recovery.pending = None
                            return False
                    break
            if not common.wait_running(context, 0.2):
                return False
        if common._hif_observe_result(context, lambda frame: self._bar_filled_count(frame) == 3
                and self._inventory_returned(context, frame, self._inventory_popup_results(context, frame))):
            _hif_recovery.pending = None
            logger.info('HIF满栏换饮料: 舍弃延迟生效，已确认腾出空位（4→3瓶）')
            return True
        self._stop_inventory_flow(context, '舍弃后未确认数量减少，为避免重复舍弃暂停处理')

    def _scan_held_slot_ocr(self, context, slot_index: int) -> Optional[str]:
        """点开单个持有槽位读取详情名称并关闭弹窗；失败返回 None。"""
        common.check_stop(context)
        detail = self._inventory_detail(context, (self.BAR_SLOT_X[slot_index], self.BAR_SLOT_Y))
        common.check_stop(context)
        if not self._cancel_inventory_detail(context):
            common.check_stop(context)
            self._stop_inventory_flow(
                context,
                '持有饮料详情未关闭',
                still_there=lambda img: bool(self._inventory_actions(self._inventory_popup_results(context, img))),
            )
        if not detail:
            logger.warning(f'HIF满栏换饮料: 第{slot_index + 1}瓶名称未确认，保留全部当前持有饮料')
            return None
        return detail['name']

    def _scan_held_slots_ocr(self, context) -> Optional[list[str]]:
        """传统全 4 槽逐瓶点开 OCR 扫描持有饮料；任意槽位未确认时返回 None。"""
        held: list[str] = []
        for i in range(len(self.BAR_SLOT_X)):
            name = self._scan_held_slot_ocr(context, i)
            if name is None:
                return None
            held.append(name)
        return held

    def _make_inventory_room(
        self,
        context,
        incoming: str,
        priority_names: list[str],
        disabled_names=(),
        *,
        max_counts: Optional[dict[str, int]] = None,
        bar_image=None,
    ) -> bool:
        held: Optional[list[str]] = None
        visual_slots: set[int] = set()
        bar_slots = self._identify_held_bar_slots(context, bar_image)
        if bar_slots is not None:
            for i, item in enumerate(bar_slots):
                if isinstance(item, dict):
                    logger.debug(
                        f"HIF满栏换饮料: 第{i + 1}瓶视觉识别 occupied={item.get('occupied')} "
                        f"name={item.get('matched_name')} score={item.get('score')} margin={item.get('margin')} "
                        f"second={item.get('second_name')}({item.get('second_score')}) "
                        f"collision={item.get('collision_ambiguous')} confident={item.get('confident')} "
                        f"reason={item.get('reason')}"
                    )
            if all(isinstance(item, dict) and item.get("occupied") is True for item in bar_slots):
                assembled: list[str] = []
                for i, item in enumerate(bar_slots):
                    matched = item.get("matched_name")
                    if item.get("confident") is True and isinstance(matched, str) and matched.strip():
                        assembled.append(matched)
                        visual_slots.add(i)
                    else:
                        scanned = self._scan_held_slot_ocr(context, i)
                        if scanned is None:
                            return False
                        assembled.append(scanned)
                held = assembled
                held_text = "、".join(held)
                if len(visual_slots) == len(self.BAR_SLOT_X):
                    logger.debug(f"HIF满栏换饮料: 图标识别持有={held_text}，跳过逐瓶点开")
                elif visual_slots:
                    ocr_slots_text = "、".join(
                        str(i + 1) for i in range(len(self.BAR_SLOT_X)) if i not in visual_slots
                    )
                    logger.debug(
                        f"HIF满栏换饮料: 图标识别{len(visual_slots)}瓶，仅点开第{ocr_slots_text}瓶核对，当前持有：{held_text}"
                    )
            else:
                logger.debug("HIF满栏换饮料: 视觉未确认满4瓶占位，回退传统4槽逐瓶核对")

        if held is None:
            held = self._scan_held_slots_ocr(context)
            if held is None:
                return False

        resolved_max_counts = max_counts
        if resolved_max_counts is None:
            cached_caps = getattr(self, "_receive_max_counts", _UNSET)
            resolved_max_counts = _hif_drink_max_counts(context) if cached_caps is _UNSET else cached_caps
        cap_by_key = _normalize_drink_cap_map(resolved_max_counts)
        incoming_key = common._hif_drink_name_key(incoming)
        incoming_cap = cap_by_key.get(incoming_key)
        protected_names = None

        def _decide_and_discard(current_held: list[str], current_visual: set[int]) -> tuple[Optional[int], bool]:
            nonlocal protected_names
            held_counts = Counter(common._hif_drink_name_key(name) for name in current_held)
            if incoming_cap is not None and held_counts[incoming_key] >= incoming_cap:
                logger.info(
                    f"HIF满栏换饮料: 待领取「{incoming}」已达持有上限（{held_counts[incoming_key]}/{incoming_cap}），拒领不换"
                )
                return None, False
            if protected_names is None:
                protected_names = _hif_drink_priority_names(context, purchase_only=True, include_disabled=False)
            index = self._replacement_slot(
                current_held,
                incoming,
                priority_names,
                disabled_names,
                protected_names,
                max_counts=resolved_max_counts,
            )
            over_cap_tag = ""
            if index is not None:
                chosen_key = common._hif_drink_name_key(current_held[index])
                chosen_cap = cap_by_key.get(chosen_key)
                if chosen_cap is not None and held_counts[chosen_key] > chosen_cap:
                    over_cap_tag = f"（超上限副本 {held_counts[chosen_key]}/{chosen_cap}）"
            held_summary = "、".join(current_held)
            if index is not None:
                logger.info(
                    f"HIF满栏换饮料: 当前持有 {held_summary}；"
                    f"准备舍弃第{index + 1}瓶「{current_held[index]}」{over_cap_tag}，换入「{incoming}」"
                )
            else:
                protected_keys = {common._hif_drink_name_key(n) for n in (protected_names or ()) if n}
                all_protected = bool(current_held) and all(
                    common._hif_drink_name_key(n) in protected_keys for n in current_held
                )
                if all_protected:
                    logger.info(
                        f"HIF满栏换饮料: 当前持有 {held_summary}；"
                        f"当前持有{len(current_held)}瓶均受商店购买保护且未超持有上限，保留当前持有饮料并拒领「{incoming}」"
                    )
                else:
                    logger.info(
                        f"HIF满栏换饮料: 当前持有 {held_summary}；"
                        f"没有可替换的饮料，保留当前持有饮料并拒领「{incoming}」"
                    )
            if index is None:
                return None, False
            pos = (self.BAR_SLOT_X[index], self.BAR_SLOT_Y)
            if _accepts_kwarg(self._discard_inventory_drink, "allow_mismatch_fallback"):
                discarded = self._discard_inventory_drink(
                    context, pos, current_held[index], allow_mismatch_fallback=(index in current_visual),
                )
            else:
                discarded = self._discard_inventory_drink(context, pos, current_held[index])
            return index, discarded

        try:
            _, result = _decide_and_discard(held, visual_slots)
            return result
        except _VisualDiscardMismatch as mismatch:
            logger.warning(
                f"HIF满栏换饮料: 视觉预判待舍弃饮料与实测详情「{mismatch.actual_name}」不符，"
                "已关闭弹窗并改为4瓶逐瓶核对"
            )
            full_ocr_held = self._scan_held_slots_ocr(context)
            if full_ocr_held is None:
                return False
            _, fallback_result = _decide_and_discard(full_ocr_held, set())
            return fallback_result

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
            _log_debug(f"HIF饮料领取页: 拒领按钮识别异常详情 {e!r}")
            logger.warning(f"HIF饮料领取页: 拒领按钮识别异常：{e}")
            return False
        if not (reco_detail and reco_detail.hit and reco_detail.filtered_results):
            # 领取满栏页先切换「受け取らない」，随后才出现拒领确认文字。
            option = context.run_recognition('ProduceHIF__ProduceRecognitionScore', image,
                pipeline_override={'ProduceHIF__ProduceRecognitionScore': {
                    'recognition': 'OCR', 'roi': self.DECLINE_OPTION_ROI, 'expected': '受け取らない'}})
            if not (option and option.hit and option.filtered_results):
                return False
            box = common.coerce_box4(getattr(option.filtered_results[0], 'box', None), require_positive=True)
            if box is None:
                return False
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
                logger.warning('HIF饮料领取页: 点击拒领后未确认弹窗文案变化，取消操作')
                return False
        valid_boxes = [
            box
            for r in reco_detail.filtered_results
            if (box := common.coerce_box4(getattr(r, 'box', None), require_positive=True)) is not None
        ]
        if not valid_boxes:
            return False
        box = sorted(valid_boxes, key=lambda b: b[0])[0]
        x = box[0] + box[2] // 2
        y = box[1] + box[3] // 2 + self.DECLINE_OFFSET_Y
        logger.debug(f"HIF饮料领取页: 点击受け取らないで @ ({x}, {y})")
        logger.info("HIF饮料领取页: 已选择拒领（「受け取らないで」）")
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
            _log_debug(f"HIF饮料领取页: 领取按钮识别异常详情 {e!r}")
            logger.warning(f"HIF饮料领取页: 领取按钮识别异常：{e}")
            return None
        if reco_detail and reco_detail.hit and reco_detail.filtered_results:
            valid_boxes = [
                box
                for r in reco_detail.filtered_results
                if (box := common.coerce_box4(getattr(r, "box", None), require_positive=True)) is not None
            ]
            if valid_boxes:
                return list(sorted(valid_boxes, key=lambda b: b[0])[0])
        return None

    @classmethod
    def _receive_button_color_roi(cls, box=None) -> list[int]:
        parsed = common.coerce_box4(box, require_positive=True)
        if parsed is not None:
            bx, by, bw, bh = parsed
            cx = bx + bw // 2
            cy = by + bh // 2
            w = max(bw, cls.RECEIVE_BUTTON_COLOR_ROI[2])
            h = max(bh, cls.RECEIVE_BUTTON_COLOR_ROI[3])
            return [cx - w // 2, cy - h // 2, w, h]
        return list(cls.RECEIVE_BUTTON_COLOR_ROI)

    @classmethod
    def _classify_receive_button_color(cls, image, box=None) -> str:
        """判定底部「受け取る」按钮颜色状态：委托 ui_vision 统一 720p 亮橙/压暗橙/灰显门禁。"""
        from extensions.hif import ui_vision
        roi = cls._receive_button_color_roi(box)
        return ui_vision.classify_orange_button_state(
            image,
            roi,
            inset=True,
            min_active_frac=cls.RECEIVE_BUTTON_READY_MIN_FRAC,
            min_dimmed_frac=cls.RECEIVE_BUTTON_DIMMED_MIN_FRAC,
        )

    @classmethod
    def _is_receive_button_ready(cls, image, box=None) -> bool:
        """校验「受け取る」按钮为亮橙可用态（非数组测试桩回退允许文字定位单独判定）。"""
        return cls._classify_receive_button_color(image, box) in ("ready", "unknown")

    def _has_decline_option(self, context: Context, image) -> bool:
        """识别自选饮料页的「受け取らない」选项或拒领确认文案。"""
        run_reco = getattr(context, "run_recognition", None)
        if not callable(run_reco):
            return False
        for roi, expected in (
            (self.DECLINE_OPTION_ROI, "受け取らない"),
            (self.DECLINE_ROI, self.DECLINE_EXPECTED),
        ):
            try:
                reco = run_reco(
                    "ProduceHIF__ProduceRecognitionScore",
                    image,
                    pipeline_override={
                        "ProduceHIF__ProduceRecognitionScore": {
                            "recognition": "OCR",
                            "roi": roi,
                            "expected": expected,
                        }
                    },
                )
                if reco and reco.hit:
                    return True
            except Exception as e:  # pylint: disable=broad-except
                _log_debug(f"HIF饮料领取页: 拒领选项识别异常详情 {e!r}")
                logger.warning(f"HIF饮料领取页: 拒领选项识别异常：{e}")
        return False

    def _recover_unready_receive_button(
        self,
        context: Context,
        *,
        target_selected: bool,
        target_pos,
        priority_names: list[str],
        disabled_names,
        made_room: bool,
    ) -> bool:
        """「受け取る」等待超时后复查页面状态，严禁盲点固定坐标假成功。"""
        common.check_stop(context)
        recheck_image = common._hif_nonbattle_screencap(context)
        common.check_stop(context)
        recheck_box = self._ocr_receive_button(context, recheck_image)
        btn_state = self._classify_receive_button_color(recheck_image, recheck_box)
        state_label = self._RECEIVE_BTN_STATE_LABELS.get(btn_state, "未就绪")
        if recheck_box is not None and btn_state == "ready":
            x = recheck_box[0] + recheck_box[2] // 2
            y = recheck_box[1] + recheck_box[3] // 2
            logger.debug(f"HIF饮料领取页: 超时复查确认「受け取る」恢复可用 @ ({x}, {y})")
            logger.info("HIF饮料领取页: 复查确认「受け取る」恢复可用，继续领取")
            self._click(context, (x, y))
            return True

        recheck_frame = common.normalized_image(recheck_image)
        cap_now = self._has_receive_cap_banner(context, recheck_image)
        bar_full_now = recheck_frame is not None and self._bar_filled_count(recheck_frame) >= 4
        decline_visible = self._has_decline_option(context, recheck_image)
        btn_disabled = btn_state in ("dimmed", "gray")
        full_or_blocked = cap_now or bar_full_now or (decline_visible and btn_disabled)

        if full_or_blocked:
            if target_selected and not made_room:
                incoming = self._supply_target_name
                logger.info(
                    f"HIF满栏换饮料: 「受け取る」仍为{state_label}，尝试舍弃低优饮料换入"
                )
                if _accepts_kwarg(self._make_inventory_room, "bar_image"):
                    room_ok = bool(incoming) and self._make_inventory_room(
                        context, incoming, priority_names, disabled_names, bar_image=recheck_image,
                    )
                else:
                    room_ok = bool(incoming) and self._make_inventory_room(
                        context, incoming, priority_names, disabled_names,
                    )
                if not room_ok:
                    common.check_stop(context)
                    logger.debug("HIF满栏换饮料: 未执行腾空位，保留当前持有饮料并拒领")
                    return self._try_decline(context)
                self._click(context, target_pos)
                image = common._hif_nonbattle_screencap(context)
                common.check_stop(context)
                confirmed = self._read_supply_drink_ocr(context, image, self.SUPPLY_DRINK_NAME_ROI)
                if common._hif_drink_name_key(confirmed) != common._hif_drink_name_key(incoming):
                    self._stop_inventory_flow(
                        context,
                        "舍弃后复选的新饮料名称未确认",
                    )
                box_after = self._wait_for_receive_button(context)
                common.check_stop(context)
                if box_after is not None:
                    x = box_after[0] + box_after[2] // 2
                    y = box_after[1] + box_after[3] // 2
                    logger.debug(f"HIF饮料领取页: 腾空位后点击受け取る @ ({x}, {y})")
                    self._click(context, (x, y))
                    return True
                logger.warning("HIF饮料领取页: 换饮腾位后「受け取る」仍不可用，改为拒领")
                if self._try_decline(context):
                    return True
                self._stop_inventory_flow(
                    context,
                    "腾空位后「受け取る」仍不可用且拒领未确认",
                    still_there=lambda img: self._is_receive_drink_screen(context, img),
                )
            logger.info(f"HIF饮料领取页: 「受け取る」持续为{state_label}，改为拒领")
            if self._try_decline(context):
                return True
            self._stop_inventory_flow(
                context,
                "「受け取る」持续不可用且拒领未确认",
                still_there=lambda img: self._is_receive_drink_screen(context, img),
            )

        self._stop_inventory_flow(
            context,
            f"等待「受け取る」可用超时（{state_label}），不盲点领取",
            still_there=lambda img: self._is_receive_drink_screen(context, img),
        )
        return False

    def _wait_for_receive_button(self, context):
        deadline = _hif_recovery.now() + self.RECEIVE_BUTTON_TIMEOUT
        stable = 0
        box = None
        while _hif_recovery.now() < deadline:
            common.check_stop(context)
            image = common._hif_nonbattle_screencap(context)
            common.check_stop(context)
            current = self._ocr_receive_button(context, image)
            color_state = self._classify_receive_button_color(image, current)
            ready = current is not None and color_state in ("ready", "unknown")
            if not ready and color_state in ("dimmed", "gray") and self._has_receive_cap_banner(context, image):
                logger.debug("HIF饮料领取页: 等待期间检测到持有上限提示且领取按钮不可用，提前结束等待")
                return None
            cur_box = common.coerce_box4(current, require_positive=True)
            prev_box = common.coerce_box4(box, require_positive=True)
            if (
                ready
                and cur_box is not None
                and prev_box is not None
                and max(abs(a - b) for a, b in zip(cur_box, prev_box)) <= 3
            ):
                stable += 1
                if stable >= self.RECEIVE_BUTTON_STABLE_COUNT:
                    return current
            else:
                box = current if ready else None
                stable = 1 if ready else 0
            if not common.wait_running(context, self.RECEIVE_BUTTON_POLL_INTERVAL):
                raise common.HifTaskStopped()
        return None
