"""Vision and selection rules for the HIF checkbox drink-cap page."""
from collections import Counter
import time
from pathlib import Path

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from extensions.hif import drink_policy, drink_vision, ui_vision

VIEW = (53, 273, 667, 1067)
_EXT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _EXT_DIR.parent.parent


def _has_cv2() -> bool:
    return cv2 is not None and hasattr(cv2, 'matchTemplate') and hasattr(cv2, 'connectedComponentsWithStats')


def _resolve_resource_root() -> Path:
    runtime = _REPO_ROOT / 'resource' / 'base'
    if runtime.is_dir():
        return runtime
    single = _REPO_ROOT / 'assets' / 'resource' / 'base'
    legacy = _EXT_DIR / 'resource' / 'base'
    if (single / 'image' / 'hif').is_dir() or not legacy.is_dir():
        return single
    return legacy


def _load_info_glyph():
    path = _resolve_resource_root() / 'image' / 'hif' / 'produce' / 'hif_drink_info.png'
    if not path.is_file() or cv2 is None or not hasattr(cv2, 'imread'):
        return None
    return cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)


def _normalize_frame(image):
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.size == 0 or image.shape[2] < 3:
        return None
    height, width = int(image.shape[0]), int(image.shape[1])
    if width == 720 and height == 1280:
        return image[:, :, :3]
    if cv2 is None or not hasattr(cv2, 'resize'):
        return None
    return ui_vision.normalize_720p(image)


INFO_GLYPH = _load_info_glyph()


def _runs(mask, gap=0):
    ends = np.flatnonzero(np.diff(np.r_[False, np.asarray(mask, dtype=bool), False]))
    result = []
    for a, b in zip(ends[::2], ends[1::2]):
        if result and int(a) - result[-1][1] <= gap:
            result[-1] = (result[-1][0], int(b))
        else:
            result.append((int(a), int(b)))
    return result


def _is_black_transition_frame(image) -> bool:
    """判定是否为全黑/全白/纯色平坦过渡帧（委托 ui_vision.is_flat_transition_frame），防误判弹窗已关。"""
    return ui_vision.is_flat_transition_frame(image, max_span=20)


def page_rows(image):
    """Read only complete rows; a white tick inside a gray box is unselected."""
    if not _has_cv2() or image is None:
        return []
    image = _normalize_frame(image)
    if image is None or ui_vision.is_flat_transition_frame(image):
        return []
    x0, y0, x1, y1 = VIEW
    background = np.median(image[y0:y1, 653:658], axis=1)
    bg_min = background.min(axis=1)
    # 3 个高效果行可使白缝占比 <5%（~28..38px/794px），取 p99 确保仍落在白底行缝而非 247 未选灰行内。
    gap_ref = float(np.percentile(bg_min, 99))
    # 持有上限页底板为白纸（1.0x=255，0.80x=204）；暗背景非上限页直接拒判。
    if gap_ref < 160.0:
        return []
    scale = min(1.0, gap_ref / 255.0)
    gap_margin = max(4.0, min(6.0, gap_ref * 0.024))
    filled = bg_min < (gap_ref - gap_margin)

    strip = image[y0:y1, 608:650].astype(np.int32)
    b, g, r = strip[..., 0], strip[..., 1], strip[..., 2]
    orange = (
        (r >= int(round(215 * scale)))
        & (g >= int(round(65 * scale)))
        & (g <= int(round(195 * scale)))
        & (b <= int(round(95 * scale)))
        & ((r - b) >= int(round(120 * scale)))
    )
    # 兼容模拟器灰复选框微色差（如 RGB(198,203,206) 等偏冷/暖灰）及 0.80x–1.0x 轻暗，排除浅灰行底色。
    ch_max = strip.max(axis=2)
    ch_min = strip.min(axis=2)
    gray = (
        (ch_max - ch_min <= 26)
        & (ch_min >= int(round(140 * scale)))
        & (ch_max <= int(round(232 * scale)))
    )
    colored = orange | gray
    rows = []
    # 白勾斜穿复选框时可打断单行像素，沿行列以 gap=3 合并防复选框分裂。
    for start, end in _runs(colored.sum(axis=1) >= 6, gap=3):
        h = end - start
        if not (14 <= h <= 40):
            continue
        col_runs = _runs(colored[start:end].sum(axis=0) >= 4, gap=3)
        if not col_runs:
            continue
        cx0, cx1 = max(col_runs, key=lambda span: span[1] - span[0])
        x, y, w = cx0, start, cx1 - cx0
        if not (14 <= w <= 38 and 0.65 <= (w / float(h)) <= 1.55):
            continue
        area = int(colored[start:end, x:x + w].sum())
        if area < max(100, int(0.35 * w * h)):
            continue
        cy = (start + end) // 2
        top, bottom = cy, cy + 1
        while top > 0 and filled[top - 1]:
            top -= 1
        while bottom < len(filled) and filled[bottom]:
            bottom += 1
        if bottom - top < 70 or top < 2 or bottom >= len(filled) - 2:
            continue

        # 结构共证：右侧行底带在各通道上空间均匀（排除彩色/纹理非上限页），与复选框存在对比且含白勾高亮像素。
        row_inner_top = y0 + top + 6
        row_inner_bot = y0 + bottom - 6
        row_bg_strip = image[row_inner_top:row_inner_bot, 653:658] if row_inner_bot > row_inner_top else image[y0 + top:y0 + bottom, 653:658]
        if float(row_bg_strip.std(axis=(0, 1)).max()) > 15.0:
            continue
        row_background = np.median(image[y0 + top:y0 + bottom, 653:658], axis=(0, 1))
        row_luma = float(0.114 * row_background[0] + 0.587 * row_background[1] + 0.299 * row_background[2])

        selected = bool(orange[y:y + h, x:x + w].sum() > area / 2)
        chk_patch = strip[y:y + h, x:x + w]
        chk_luma = 0.114 * chk_patch[..., 0] + 0.587 * chk_patch[..., 1] + 0.299 * chk_patch[..., 2]
        chk_mask = orange[y:y + h, x:x + w] if selected else gray[y:y + h, x:x + w]
        if not bool(chk_mask.any()):
            continue
        chk_body_luma = float(np.median(chk_luma[chk_mask]))
        if not selected:
            if row_luma - chk_body_luma < max(14.0, 18.0 * scale):
                continue
        else:
            chk_body_bgr = np.median(chk_patch[chk_mask], axis=0)
            if float(np.max(np.abs(chk_body_bgr - row_background))) < max(32.0, 40.0 * scale):
                continue
        tick_bright = (chk_luma - chk_body_luma) >= max(16.0, 20.0 * scale)
        if float(tick_bright.mean()) < 0.03:
            continue

        # Locate the colored square icon inside this row, including tall effect rows.
        # 纵向上下各内缩 3px 避开选中黄行圆角边缘 1px 抗锯齿白边误触整行宽。
        band_top = y0 + top + 3
        band_bottom = y0 + bottom - 3
        icon = None
        if band_bottom > band_top:
            icon_band = image[band_top:band_bottom, 59:144].astype(np.int16)
            # 黄色长行的圆角边缘是白色，不能逐像素当作该行背景。
            colored_icon = np.abs(icon_band - row_background).max(axis=2) > max(20, int(round(30 * scale)))
            ys = np.flatnonzero(colored_icon.sum(axis=1) > 35)
            if len(ys):
                icon_top, icon_bottom = band_top + int(ys[0]), band_top + int(ys[-1]) + 1
                if 55 <= icon_bottom - icon_top <= 105:
                    row_y = y0 + cy
                    sq_top, sq_bottom = row_y - 36, row_y + 36
                    if 0 <= sq_top and sq_bottom <= image.shape[0] and image.shape[1] >= 137:
                        icon = image[sq_top:sq_bottom, 65:137].copy()
        box = [608 + int(x), y0 + int(y), int(w), int(h)]
        info = None
        if INFO_GLYPH is not None:
            badge = cv2.cvtColor(image[y0 + top:y0 + bottom, 120:151], cv2.COLOR_BGR2GRAY)
            info_thresh = max(140, int(round(gap_ref * (235.0 / 255.0))))
            scores = cv2.matchTemplate((badge > info_thresh).astype(np.uint8) * 255, INFO_GLYPH, cv2.TM_CCOEFF_NORMED)
            _, peak, _, (bx, by) = cv2.minMaxLoc(scores)
            alternatives = scores.copy()
            alternatives[max(0, by - 5):by + 6, :] = -1
            if peak >= .83 and peak - float(alternatives.max()) >= .06:
                info = (120 + bx + INFO_GLYPH.shape[1] // 2, y0 + top + by + INFO_GLYPH.shape[0] // 2)
        rows.append({'y': y0 + cy, 'box': box, 'selected': selected,
                     'bounds': [x0, y0 + top, x1 - x0, bottom - top],
                     'icon': icon,
                     'info': info})
    return sorted(rows, key=lambda item: item['y'])


def scrollbar(image):
    if not _has_cv2() or image is None:
        return None
    image = _normalize_frame(image)
    if image is None or ui_vision.is_flat_transition_frame(image):
        return None
    strip = image[VIEW[1]:VIEW[3], 676:684].astype(np.int32)
    # 720p 弹窗白底右缘止于 x=692，右白边取 685:690（距轨道右缘 x=683 留 2px、距外背景 x>=693 留 3px）。
    margin = image[VIEW[1]:VIEW[3], 685:690].astype(np.int32)
    mg_px_luma = 0.114 * margin[..., 0] + 0.587 * margin[..., 1] + 0.299 * margin[..., 2]
    mg_luma = mg_px_luma.mean(axis=1)
    mg_min_luma = mg_px_luma.min(axis=1)
    mg_sat = (margin.max(axis=2) - margin.min(axis=2)).mean(axis=1)
    th_luma = 0.114 * strip[..., 0] + 0.587 * strip[..., 1] + 0.299 * strip[..., 2]
    th_sat = strip.max(axis=2) - strip.min(axis=2)
    # 相对右侧白边亮度判定滑块：压暗至 0.80x 时仍排斥白边与浅灰轨道，并限制高度 <=750（保留短列表 734px 滑块、拦截 794px 视口误吞）。
    mask = (
        (th_sat < 40)
        & (mg_luma[:, None] >= 165.0)
        & (mg_min_luma[:, None] >= 120.0)
        & (mg_sat[:, None] <= 25.0)
        & (th_luma >= mg_luma[:, None] * 0.22)
        & (th_luma <= mg_luma[:, None] * 0.82)
        & ((mg_luma[:, None] - th_luma) >= 15.0)
    )
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    bars = [s for s in stats[1:count] if s[2] >= 2 and 25 <= s[3] <= 750]
    if not bars:
        return None
    x, y, w, h, _ = max(bars, key=lambda s: s[4])
    return int(y + VIEW[1]), int(y + h + VIEW[1])


def scrollbar_geometry(image):
    """返回 (thumb_start, thumb_end, track_start, track_end) 绝对纵坐标；无滑块时返回 None。"""
    bar = scrollbar(image)
    if bar is None:
        return None
    thumb_start, thumb_end = int(bar[0]), int(bar[1])
    norm = _normalize_frame(image)
    track_start, track_end = VIEW[1], VIEW[3]
    if isinstance(norm, np.ndarray) and norm.ndim == 3 and norm.shape[0] >= VIEW[3] and norm.shape[1] >= 690:
        strip = norm[VIEW[1]:VIEW[3], 676:685, :3].astype(np.int32)
        margin = norm[VIEW[1]:VIEW[3], 685:690, :3].astype(np.int32)
        mg_px_luma = 0.114 * margin[..., 0] + 0.587 * margin[..., 1] + 0.299 * margin[..., 2]
        mg_luma = mg_px_luma.mean(axis=1)
        mg_min_luma = mg_px_luma.min(axis=1)
        mg_sat = (margin.max(axis=2) - margin.min(axis=2)).mean(axis=1)
        tr_luma = 0.114 * strip[..., 0] + 0.587 * strip[..., 1] + 0.299 * strip[..., 2]
        tr_sat = strip.max(axis=2) - strip.min(axis=2)
        track_mask = (
            (tr_sat < 40)
            & (mg_luma[:, None] >= 165.0)
            & (mg_min_luma[:, None] >= 120.0)
            & (mg_sat[:, None] <= 25.0)
            & (tr_luma >= mg_luma[:, None] * 0.22)
            & (tr_luma <= mg_luma[:, None] * 0.96)
            & ((mg_luma[:, None] - tr_luma) >= 10.0)
        )
        rel_start, rel_end = thumb_start - VIEW[1], thumb_end - VIEW[1]
        tracks = [
            (a, b)
            for a, b in _runs(track_mask.sum(axis=1) >= 2, gap=2)
            if a <= rel_start and b >= rel_end and b - a >= rel_end - rel_start
        ]
        if len(tracks) == 1 and (tracks[0][1] - tracks[0][0]) > (rel_end - rel_start) + 4:
            track_start, track_end = VIEW[1] + tracks[0][0], VIEW[1] + tracks[0][1]
    return thumb_start, thumb_end, int(track_start), int(track_end)


def view_stable(first, second):
    if first is None or second is None:
        return False
    first = _normalize_frame(first)
    second = _normalize_frame(second)
    if first is None or second is None:
        return False
    if ui_vision.is_flat_transition_frame(first) or ui_vision.is_flat_transition_frame(second):
        return False
    x0, y0, x1, y1 = VIEW
    a, b = first[y0:y1, x0:x1], second[y0:y1, x0:x1]
    return a.shape == b.shape and np.abs(a.astype(np.int16) - b.astype(np.int16)).mean() <= 2.5


def scroll_delta(first, second, direction):
    """Measure content displacement from overlapping edges, rejecting ambiguous matches."""
    if not _has_cv2() or first is None or second is None:
        return None
    first = _normalize_frame(first)
    second = _normalize_frame(second)
    if first is None or second is None:
        return None
    g1 = scrollbar_geometry(first)
    g2 = scrollbar_geometry(second)
    travel_bound = None
    if g1 is not None and g2 is not None:
        len1, len2 = g1[1] - g1[0], g2[1] - g2[0]
        # 仅当滑块长度与轨道端点均一致（<=2px）时采信滑块行程；回弹压缩时弃用滑块，不提前杀死无歧义视觉匹配。
        if abs(len1 - len2) <= 2 and abs(g1[2] - g2[2]) <= 2 and abs(g1[3] - g2[3]) <= 2 and min(len1, len2) > 0:
            scale = (VIEW[3] - VIEW[1]) / ((len1 + len2) / 2.0)
            travel = ((g2[0] - g2[2]) - (g1[0] - g1[2])) * scale
            travel_bound = (travel, 2.0 * scale + 3.0)
    _, y0, _, y1 = VIEW
    before = cv2.GaussianBlur(cv2.Canny(cv2.cvtColor(first[y0:y1, 58:605], cv2.COLOR_BGR2GRAY), 40, 110), (5, 5), 0)
    after = cv2.GaussianBlur(cv2.Canny(cv2.cvtColor(second[y0:y1, 58:605], cv2.COLOR_BGR2GRAY), 40, 110), (5, 5), 0)
    height = len(before)
    start, end = (height // 3, height - 25) if direction > 0 else (25, 2 * height // 3)
    template = before[start:end]
    if np.count_nonzero(template) < 150:
        return None
    scores = cv2.matchTemplate(after, template, cv2.TM_CCOEFF_NORMED).ravel()
    shifts = start - np.arange(len(scores))
    scores[(shifts * direction < -3) | (np.abs(shifts) > height / 2)] = -1

    # 收集全部 >= 0.80 的非极大抑制局部峰（不按 peak-0.06 截断，供滑块行程仲裁同名多瓶周期峰）。
    peaks = []
    work = scores.copy()
    while True:
        idx = int(np.argmax(work))
        score_val = float(work[idx])
        if score_val < 0.80:
            break
        raw_delta = int(shifts[idx])
        norm_delta = 0 if abs(raw_delta) <= 3 else raw_delta
        if not any(abs(norm_delta - d) <= 8 for d, _, _ in peaks):
            peaks.append((norm_delta, score_val, idx))
        work[max(0, idx - 8):idx + 9] = -1.0
    if not peaks:
        return None

    # 仅在视觉确证静止（view_stable 或零位移真实相关 >= 0.80）时纳入 0 位移竞争，严禁篡改其真实得分。
    zero_band = scores[max(0, start - 3):min(len(scores), start + 4)]
    zero_score = float(zero_band.max()) if zero_band.size else -1.0
    stationary = view_stable(first, second) or zero_score >= 0.80
    if stationary and not any(d == 0 for d, _, _ in peaks):
        peaks.append((0, zero_score, start))

    if travel_bound is not None:
        travel, uncertainty = travel_bound
        in_window = [(d, s, idx) for d, s, idx in peaks if abs(d - travel) <= uncertainty]
        if not in_window:
            return None
        in_window.sort(key=lambda item: item[1], reverse=True)
        delta, score_val, idx = in_window[0]
        if len(in_window) > 1 and score_val - in_window[1][1] < 0.06:
            return None
        if delta == 0 and view_stable(first, second):
            return 0
        window_alts = np.where(np.abs(shifts - travel) <= uncertainty, scores, -1.0)
        window_alts[max(0, idx - 8):idx + 9] = -1.0
        if score_val < 0.80 or score_val - float(window_alts.max()) < 0.06:
            return None
        return delta

    best_delta, best_score, best_idx = peaks[0]
    alternatives = scores.copy()
    alternatives[max(0, best_idx - 8):best_idx + 9] = -1.0
    if best_score < 0.80 or best_score - float(alternatives.max()) < 0.06:
        return None
    if best_delta != 0 and stationary:
        return None
    return best_delta


def merge_rows(entries, rows, offset, headers):
    for row in rows:
        position = row['y'] + offset
        group = 'held' if 'held' in headers and position > headers['held'] else 'received'
        found = next((e for e in entries if abs(e['position'] - position) <= 12), None)
        if found:
            if found['group'] != group or found['selected'] != row['selected']:
                raise ValueError('List changed during read-only scan')
            continue
        entries.append({**row, 'position': position, 'group': group, 'name': None})
    entries.sort(key=lambda e: e['position'])


def keep_indices(entries, capacity, priority, disabled=(), profession='', max_counts=None):
    return drink_policy.rank_keep_drinks(
        entries,
        capacity,
        priority,
        disabled=disabled,
        profession=profession,
        max_counts=max_counts,
    )


_icon_templates = drink_vision._cached_square_templates


def icon_scores(icon, catalog, image_root):
    """按得分从高到低返回 (score, name)；统一委托 drink_vision，缺失 cv2 或图标时为空。"""
    if not _has_cv2():
        return []
    return drink_vision.square_icon_scores(icon, catalog=catalog, image_root=image_root)


_DEFAULT_ICON_SCORES = icon_scores


def icon_name(icon, catalog, image_root):
    """统一委托 drink_vision.match_square_drink_icon 判定方形图标，消除重复视觉匹配漂移。"""
    if icon_scores is _DEFAULT_ICON_SCORES:
        if not _has_cv2():
            return None
        name, _ = drink_vision.match_square_drink_icon(icon, catalog=catalog, image_root=image_root)
        return name
    name, _ = drink_vision.match_square_drink_icon(
        icon, catalog=catalog, image_root=image_root, scores=icon_scores(icon, catalog, image_root),
    )
    return name


class KeepPageError(RuntimeError):
    pass


class KeepDrinkFlow:
    """One page-local transaction; no identities are needed for basic supplementation."""
    STEP_TIMEOUT = 8.0
    MAX_SWIPES = 12
    MAX_KEEP_ATTEMPTS = 6

    def __init__(self, action, context, priority=None, disabled=(), profession='', max_counts=None):
        self.action, self.context = action, context
        self.priority, self.disabled, self.profession = priority, disabled, profession
        self.max_counts = max_counts
        self.entries, self.offset, self.headers = [], 0, {}
        self.capacity = None
        self.step = (VIEW[3] - VIEW[1]) // 6
        self.keep_clicks, self.keep_image, self.keep_clicked_at = 0, None, 0
        self.full_verify = False
        self._current_image = None
        self._current_remaining = None
        self._top_headers = None
        self._instance_log_times = {}

    def log(self, message, level='info', *, throttle_key=None, throttle_interval=30.0):
        if throttle_key is not None:
            now = time.monotonic()
            last = self._instance_log_times.get(throttle_key)
            if last is not None and now - last < throttle_interval:
                return
            self._instance_log_times[throttle_key] = now
        direct = getattr(self.action, '_log_direct', None)
        if callable(direct):
            direct(level, 'HIF饮料持有上限页: ' + message)
            return
        throttled = getattr(self.action, '_log_throttled', None)
        if callable(throttled):
            throttled(message, level, 'HIF饮料持有上限页: ' + message)

    def check_stop(self):
        if getattr(getattr(self.context, 'tasker', None), 'stopping', False):
            raise KeepPageError('任务已停止，取消后续点击')

    def _wait(self, seconds):
        remaining = float(seconds)
        while remaining > 0:
            self.check_stop()
            step = min(remaining, 0.2)
            time.sleep(step)
            remaining -= step
        self.check_stop()

    def capture(self):
        self.check_stop()
        return self.action._screencap(self.context)

    def stable_image(self):
        deadline, previous, stable = time.monotonic() + self.STEP_TIMEOUT, None, 0
        while time.monotonic() < deadline:
            image = self.capture()
            stable = stable + 1 if view_stable(previous, image) else 1
            previous = image
            if stable >= 3:
                if not self.action._window_open(self.context, image):
                    raise KeepPageError('扫描期间已离开所持上限页')
                self._current_image = image
                return image
            self._wait(0.2)
        raise KeepPageError('列表未在8秒内稳定')

    def _ensure_stable_image(self):
        if self._current_image is not None:
            return self._current_image
        return self.stable_image()

    def remaining(self, image):
        value = self.action._selection_remaining(self.context, image)
        if value is None:
            raise KeepPageError('剩余选择数无法确认，不操作复选框')
        return value

    def move(self, direction, before, measure=True):
        self.check_stop()
        start = 945 if direction > 0 else 420
        end = start - direction * self.step
        self._current_image = None
        swipe_fn = getattr(self.action, '_swipe', None)
        if callable(swipe_fn):
            if not swipe_fn(self.context, 430, start, 430, end, 650):
                self.check_stop()
                raise KeepPageError('列表滑动控制器失败')
        else:
            job = self.context.tasker.controller.post_swipe(430, start, 430, end, 650).wait()
            if getattr(job, 'succeeded', True) is False:
                raise KeepPageError('列表滑动控制器失败')
        after = self.stable_image()
        if not measure:
            return after, None
        delta = scroll_delta(before, after, direction)
        if delta is None:
            raise KeepPageError('滚动位移不唯一，无法关联同一瓶饮料')
        self.offset += delta
        return after, delta

    def top(self):
        self._top_headers = None
        image = self._ensure_stable_image()
        stationary = 0
        for _ in range(self.MAX_SWIPES):
            geom = scrollbar_geometry(image)
            headers = self.action._page_headers(self.context, image)
            if 'received' in headers and (geom is None or geom[0] - geom[2] <= 4):
                self.offset = 0
                self._current_image = image
                self._top_headers = headers
                return image
            before = image
            image, _ = self.move(-1, image, measure=False)
            if view_stable(before, image):
                stationary += 1
                if stationary >= 2:
                    if 'received' not in headers:
                        headers = self.action._page_headers(self.context, image)
                    if 'received' in headers and headers['received'] <= VIEW[1] + 80:
                        self.offset = 0
                        self._current_image = image
                        self._top_headers = headers
                        return image
                    break
            else:
                stationary = 0
        raise KeepPageError('无法确认列表顶部')

    def scan(self):
        for attempt in range(2):
            try:
                self._top_headers = None
                image = self.top()
                top_headers = self._top_headers
                self._top_headers = None
                self.entries, self.headers = [], {}
                initial_remaining = self.remaining(image)
                stationary = 0
                for swipe in range(self.MAX_SWIPES + 1):
                    page_headers = (
                        top_headers
                        if swipe == 0 and top_headers is not None
                        else self.action._page_headers(self.context, image)
                    )
                    top_headers = None
                    for group, y in page_headers.items():
                        self.headers[group] = y + self.offset
                    rows = page_rows(image)
                    if not rows:
                        raise KeepPageError('完整条目及复选框未识别')
                    merge_rows(self.entries, rows, self.offset, self.headers)
                    geom = scrollbar_geometry(image)
                    # 滚动条可见且已到底即为列表末尾；未识别到滚动条时再滑一次确认不动。
                    bottom = stationary >= 1 if geom is None else geom[3] - geom[1] <= 4
                    if bottom and rows[-1]['bounds'][1] + rows[-1]['bounds'][3] < VIEW[3] - 2:
                        if 'received' not in self.headers or 'held' not in self.headers:
                            raise KeepPageError('收到／手持分组未完整识别')
                        if swipe > 0 and self.remaining(image) != initial_remaining:
                            raise KeepPageError('只读扫描期间选择数发生变化')
                        self.capacity = sum(e['selected'] for e in self.entries) + initial_remaining
                        if not 1 <= self.capacity <= 4 or self.capacity > len(self.entries):
                            raise KeepPageError('完整清单与可保留数量不一致')
                        self._current_image = image
                        self._current_remaining = initial_remaining
                        self.log(
                            f'完整扫描{len(self.entries)}瓶，容量={self.capacity}，待补={initial_remaining}',
                            level='debug',
                        )
                        return
                    if swipe == self.MAX_SWIPES:
                        break
                    image, delta = self.move(1, image)
                    stationary = stationary + 1 if delta == 0 else 0
                raise KeepPageError('12次滚动后仍未确认完整列表')
            except (KeepPageError, ValueError):
                self._current_image = None
                self._current_remaining = None
                if attempt:
                    raise
                self.step //= 2
                self.log('扫描未完整确认，回顶并缩短步长重扫一次', level='debug')

    def locate(self, entry):
        reused = self._current_image is not None
        image = self._current_image if reused else self.stable_image()
        for _ in range(self.MAX_SWIPES + 1):
            for row in page_rows(image):
                if abs(row['y'] + self.offset - entry['position']) <= 12:
                    self._current_image = image
                    return image, row
            if reused:
                reused = False
                expected_y = entry['position'] - self.offset
                if VIEW[1] - 20 <= expected_y <= VIEW[3] + 20:
                    image = self.stable_image()
                    for row in page_rows(image):
                        if abs(row['y'] + self.offset - entry['position']) <= 12:
                            self._current_image = image
                            return image, row
            direction = 1 if entry['position'] - self.offset > (VIEW[1] + VIEW[3]) / 2 else -1
            image, delta = self.move(direction, image)
            if delta == 0:
                break
        raise KeepPageError('滚动后无法重新定位原条目')

    def toggle(self, entry, selected):
        image, row = self.locate(entry)
        before = self._current_remaining if self._current_remaining is not None else self.remaining(image)
        if row['selected'] == selected:
            entry['selected'] = selected
            self._current_remaining = before
            return
        expected_remaining = before - 1 if selected else before + 1
        if expected_remaining < 0:
            raise KeepPageError('名额不足，不能追加勾选')
        label = f'「{entry["name"]}」' if entry.get('name') else ''
        deadline = time.monotonic() + self.STEP_TIMEOUT
        position = row['box']
        self.check_stop()
        self._current_image = None
        self._current_remaining = None
        self.context.tasker.controller.post_click(position[0] + position[2] // 2, position[1] + position[3] // 2).wait()
        attempts, clicked = 1, time.monotonic()
        confirm, confirm_box = 0, None
        retry_stable, retry_box, prev_image = 0, None, None
        while time.monotonic() < deadline:
            self._wait(0.2)
            image = self.capture()
            row = next((r for r in page_rows(image) if abs(r['y'] + self.offset - entry['position']) <= 12), None)
            if row is None:
                # 勾选动画的过渡帧可能暂时没有完整框；不据此重复点击。
                confirm, confirm_box = 0, None
                retry_stable, retry_box, prev_image = 0, None, None
                continue
            position = row['box']
            if row['selected'] == selected:
                retry_stable, retry_box, prev_image = 0, None, None
                rem = self.remaining(image)
                if rem == expected_remaining:
                    same_box = (
                        confirm_box is not None
                        and abs(position[0] - confirm_box[0]) <= 6
                        and abs(position[1] - confirm_box[1]) <= 6
                    )
                    confirm = confirm + 1 if same_box else 1
                    confirm_box = position
                    if confirm >= 2:
                        entry['selected'] = selected
                        self._current_image = image
                        self._current_remaining = expected_remaining
                        self.log(
                            f'{entry["group"]}{label}@{entry["position"]}: 已确认勾选={selected}，剩余={expected_remaining}',
                            level='debug',
                        )
                        return
                else:
                    # 复选框已翻色但剩余数未同步变化，严禁补点。
                    confirm, confirm_box = 0, None
                continue
            confirm, confirm_box = 0, None
            same_retry = (
                retry_box is not None
                and abs(position[0] - retry_box[0]) <= 6
                and abs(position[1] - retry_box[1]) <= 6
                and view_stable(prev_image, image)
            )
            retry_stable = retry_stable + 1 if same_retry else 1
            retry_box, prev_image = position, image
            if (
                attempts < 2
                and retry_stable >= 2
                and time.monotonic() - clicked >= 1.0
                and self.remaining(image) == before
            ):
                self.check_stop()
                self.context.tasker.controller.post_click(
                    position[0] + position[2] // 2,
                    position[1] + position[3] // 2,
                ).wait()
                attempts, clicked = attempts + 1, time.monotonic()
                retry_stable, retry_box, prev_image = 0, None, None
                self.log(
                    f'{entry["group"]}{label}@{entry["position"]}: 复选框未翻色，第{attempts}次补点',
                    level='warning',
                )
        raise KeepPageError('勾选状态或选择数未确认，停止重复切换')

    def basic(self):
        added = 0
        for entry in sorted(self.entries, key=lambda e: (e['group'] != 'held', e['position'])):
            rem = self._current_remaining
            if rem is None:
                rem = self.remaining(self._ensure_stable_image())
                self._current_remaining = rem
            if rem == 0:
                return added
            if not entry['selected']:
                self.toggle(entry, True)
                added += 1
        rem = self._current_remaining
        if rem is None:
            rem = self.remaining(self._ensure_stable_image())
            self._current_remaining = rem
        if rem != 0:
            raise KeepPageError('手持与收到候选均检查后仍未补足')
        return added

    def _distance_to_view(self, entry):
        screen_y = entry['position'] - self.offset
        if VIEW[1] + 40 <= screen_y <= VIEW[3] - 40:
            return (0, entry['position'])
        view_center = self.offset + (VIEW[1] + VIEW[3]) / 2.0
        return (1, abs(entry['position'] - view_center), entry['position'])

    def _drop_reason(self, idx, kept_counts, priority_keys, disabled_keys, cap_by_key):
        name = self.entries[idx].get('name') or ''
        key = drink_policy._drink_name_key(name)
        if key in disabled_keys:
            return '禁用'
        cap = cap_by_key.get(key)
        if cap is not None and kept_counts.get(key, 0) >= cap:
            return f'超过持有上限({cap})'
        if priority_keys and key not in priority_keys:
            return '未入名单'
        return '顺位较低'

    def _emit_priority_summary(self, final_keep, *, unchanged=False):
        disabled_keys = {drink_policy._drink_name_key(n) for n in (self.disabled or ()) if n}
        priority_keys = {drink_policy._drink_name_key(n) for n in (self.priority or ()) if n}
        cap_by_key = {}
        if isinstance(self.max_counts, dict):
            for raw_name, raw_cap in self.max_counts.items():
                if isinstance(raw_name, str) and type(raw_cap) is int and raw_cap >= 0:
                    key = drink_policy._drink_name_key(raw_name)
                    if key:
                        cap_by_key[key] = raw_cap
        kept_indices = [i for i in range(len(self.entries)) if i in final_keep]
        dropped_indices = [i for i in range(len(self.entries)) if i not in final_keep]
        kept_counts = Counter(
            drink_policy._drink_name_key(self.entries[i].get('name') or '')
            for i in kept_indices
        )
        kept_str = '、'.join(self.entries[i].get('name') or '未知' for i in kept_indices)
        dropped_parts = [
            f'{self.entries[i].get("name") or "未知"}（'
            f'{self._drop_reason(i, kept_counts, priority_keys, disabled_keys, cap_by_key)}）'
            for i in dropped_indices
        ]
        drop_text = f'，放弃「{"、".join(dropped_parts)}」' if dropped_parts else ''
        suffix = '（当前已选已符合，无需切换）' if unchanged else ''
        self.log(
            f'扫描共{len(self.entries)}瓶，按优先级保留「{kept_str}」{drop_text}{suffix}',
            level='info',
        )

    def optimize(self):
        snapshot = [e['selected'] for e in self.entries]
        changed = False
        try:
            # 扫描时已截取各行图标，先离线比对；只对认不出的条目回到该行读取详情。
            for entry in self.entries:
                entry['name'] = self.action._keep_icon_name(entry)
            for entry in [e for e in self.entries if not e['name']]:
                _, row = self.locate(entry)
                entry['name'] = self.action._keep_icon_name(row)
                if not entry['name']:
                    target_row = (
                        row
                        if row.get('icon') is not None or entry.get('icon') is None
                        else {**row, 'icon': entry['icon']}
                    )
                    if target_row.get('info') is not None or target_row.get('icon') is not None:
                        entry['name'] = self.action._resolve_keep_name(self.context, target_row)
                        if target_row.get('info') is not None:
                            self._current_image = None
                            self._current_remaining = None
                            self.top()  # 详情关闭后可能重置列表位置，重新建立坐标起点。
                if not entry['name']:
                    self.log('身份未全部确认，保留初始选择并转基础补选', level='warning')
                    return False
            keep = keep_indices(
                self.entries,
                self.capacity,
                self.priority,
                self.disabled,
                profession=self.profession,
                max_counts=self.max_counts,
            )
            current_counts = Counter(e['name'] for e in self.entries if e['selected'])
            target_counts = Counter(self.entries[i]['name'] for i in keep)
            if current_counts == target_counts:
                current_keep = {i for i, e in enumerate(self.entries) if e['selected']}
                self._emit_priority_summary(current_keep, unchanged=True)
                self.log('跨区已选组合与目标一致，无需切换复选框直接确认', level='debug')
                return True
            # 同名饮最小差集匹配：优先复用已选条目，再优先保留 keep / held / 索引靠前条目。
            final_keep = set()
            for name, needed in target_counts.items():
                candidates = [i for i, e in enumerate(self.entries) if e['name'] == name]
                candidates.sort(
                    key=lambda i: (
                        not self.entries[i]['selected'],
                        i not in keep,
                        self.entries[i]['group'] != 'held',
                        i,
                    )
                )
                final_keep.update(candidates[:needed])
            for selected in (False, True):
                pending = [
                    entry
                    for i, entry in enumerate(self.entries)
                    if (i in final_keep) == selected and entry['selected'] != selected
                ]
                while pending:
                    target = min(pending, key=self._distance_to_view)
                    pending.remove(target)
                    changed = True
                    self.toggle(target, selected)
            self._emit_priority_summary(final_keep, unchanged=False)
            return True
        except KeepPageError:
            if not changed:
                raise
            self.log('优先级调整失败，恢复初始选择后转基础补选', level='warning')
            self.full_verify = True
            self._current_image = None
            self._current_remaining = None
            for selected in (False, True):
                for entry, desired in zip(self.entries, snapshot):
                    if desired == selected:
                        self.toggle(entry, desired)
            return False

    def verify(self):
        if not self.full_verify:
            # 每次切换都已确认目标行勾选与剩余数；正常路径复核名额，避免重复3帧稳帧。
            if sum(e['selected'] for e in self.entries) != self.capacity:
                raise KeepPageError('已选总数与容量不一致')
            rem = self._current_remaining
            if rem is None:
                rem = self.remaining(self._ensure_stable_image())
                self._current_remaining = rem
            if rem != 0:
                raise KeepPageError('提交前剩余选择数不为0')
            return
        expected = {e['position']: e['selected'] for e in self.entries}
        self._current_image = None
        self._current_remaining = None
        self.scan()
        if len(expected) != len(self.entries) or any(
            not any(
                abs(position - e['position']) <= 12 and selected == e['selected']
                for position, selected in expected.items()
            )
            for e in self.entries
        ):
            raise KeepPageError('提交前重新遍历的保留集合不一致')
        if sum(e['selected'] for e in self.entries) != self.capacity:
            raise KeepPageError('已选总数与容量不一致')

    def click_keep(self):
        deadline, stable, previous_image = time.monotonic() + self.STEP_TIMEOUT, 0, None
        if self._current_image is not None:
            cached = self._current_image
            if self.action._keep_button_enabled(cached):
                cached_rem_ok = (
                    self._current_remaining == 0
                    if self._current_remaining is not None
                    else self.remaining(cached) == 0
                )
                if cached_rem_ok and self.action._window_open(self.context, cached):
                    stable, previous_image = 1, cached
        while time.monotonic() < deadline:
            image = self.capture()
            ready = (
                self.action._keep_button_enabled(image)
                and self.remaining(image) == 0
                and self.action._window_open(self.context, image)
            )
            stable = stable + 1 if ready and view_stable(previous_image, image) else (1 if ready else 0)
            previous_image = image
            if stable >= 2:
                self.check_stop()
                self.keep_image = image.copy()
                self._current_image = None
                self._current_remaining = None
                self.context.tasker.controller.post_click(*self.action.KEEP_POS).wait()
                self.keep_clicks += 1
                self.keep_clicked_at = time.monotonic()
                level = 'warning' if self.keep_clicks >= 2 else 'debug'
                self.log(f'点击残す，第{self.keep_clicks}/{self.MAX_KEEP_ATTEMPTS}次；等待页面结果', level=level)
                break
            self._wait(0.2)
        else:
            raise KeepPageError('剩余数为0及残す可用未同时确认')

    def submit(self):
        try:
            self.click_keep()
        except KeepPageError:
            self.check_stop()
            if not self.keep_clicks or self.action._window_open(self.context, self.capture()):
                raise
            self.log('补点前原提交已延迟生效，停止补点并继续处理动画或下一页', level='debug')
        return self.wait_after_submit()

    def wait_after_submit(self):
        deadline, limit = time.monotonic() + self.STEP_TIMEOUT, time.monotonic() + 30
        stable, previous_kind, previous_image, departed, gone, taps, last_tap = 0, None, None, False, 0, 0, -10
        connecting_since, connecting_logged_info = None, False
        image = None
        while time.monotonic() < min(deadline, limit):
            image = self.capture()
            if _is_black_transition_frame(image):
                # 全黑/极暗过渡帧不能证明弹窗已关闭，重置离开计数并等待有效画面。
                gone, stable, previous_kind, previous_image = 0, 0, None, None
                connecting_since = None
                if departed:
                    deadline = limit
                self._wait(0.2)
                continue
            state = self.action._keep_after_submit_state(self.context, image)
            kind = state[0]
            if kind == 'connecting':
                now = time.monotonic()
                if connecting_since is None:
                    connecting_since = now
                    self.log(
                        '提交后正在连接，等待网络恢复，不重复提交或跳过动画',
                        level='debug',
                        throttle_key='connecting',
                    )
                elif not connecting_logged_info and now - connecting_since >= 3.0:
                    connecting_logged_info = True
                    self.log('提交后网络连接中（已等待3秒），继续等待恢复', level='info')
                deadline = min(limit, now + self.STEP_TIMEOUT)
                stable, previous_kind = 0, None
                self._wait(0.2)
                continue
            connecting_since = None
            if kind != previous_kind:
                stable, deadline = 0, time.monotonic() + self.STEP_TIMEOUT
            steady = kind in ('reward', 'ready') or view_stable(previous_image, image)
            stable = stable + 1 if steady else 1
            left_cap = kind in ('page', 'ready') or (kind != 'cap' and not page_rows(image))
            gone = gone + 1 if left_cap else 0
            departed = departed or gone >= 3
            if departed and kind in ('unknown', 'loading'):
                # 离开上限页后的场景过渡可能长于单步时限，等满总时限。
                deadline = limit
            if kind == 'ready' and departed and stable >= 2:
                self.log('领取动画已结束，下一可操作页面已稳定', level='debug')
                return True
            if stable >= 3:
                if kind == 'reward' and time.monotonic() - last_tap >= .6:
                    if taps >= 12:
                        raise KeepPageError('领取动画跳过12次仍未结束，不继续点击')
                    self.check_stop()
                    self.context.tasker.controller.post_click(22, 22).wait()
                    taps, last_tap, stable = taps + 1, time.monotonic(), 0
                    deadline = time.monotonic() + self.STEP_TIMEOUT
                    self.log(f'领取动画「{state[1]}」：点击左上角跳过，第{taps}/12次', level='debug')
                elif kind == 'cap' and departed:
                    # 不把第二个弹窗当作原弹窗提交失败；入口会创建新的页面事务。
                    self.log('上一上限页已退出，出现下一上限页；交回HIF入口重新处理', level='debug')
                    return True
                elif kind == 'cap' and time.monotonic() - self.keep_clicked_at >= 1.5:
                    changed = not view_stable(self.keep_image, image)
                    if changed:
                        self.log('上限页内容已变化；交回HIF入口重新识别当前页，不补点上一页', level='debug')
                        return True
                    self.log('上限页仍可见，无法断定原页或下一页；重新扫描后决定补点', level='warning')
                    return False
                elif kind == 'page' and departed:
                    self.log('领取动画已结束，下一可操作页面已稳定', level='debug')
                    return True
            previous_kind, previous_image = kind, image
            self._wait(0.5 if kind == 'loading' else 0.2)
        if not _is_black_transition_frame(image) and self.action._window_open(self.context, image):
            self.log('提交后页面分类未确定，但上限页仍可识别；重新扫描当前页', level='warning')
            return False
        if departed:
            self.log('残す提交后已离开上限页，当前页面未分类；不补点，交回HIF入口识别', level='debug')
            return True
        raise KeepPageError('残す提交后页面无法识别，不盲目补点')

    def prepare(self, force_scan=False):
        if force_scan:
            self._current_image = None
            self._current_remaining = None
        if not force_scan and self.priority is None:
            image = self._ensure_stable_image()
            rem = self.remaining(image)
            self._current_remaining = rem
            if rem == 0 and self.action._keep_button_enabled(image):
                self.log('未开启优先级保留，当前已选满，直接确认保留', level='info')
                return
        try:
            self.scan()
        except (KeepPageError, ValueError):
            # 仅非优先级模式允许在扫描失败但已满额时直接提交；开启按优先级保留严禁静默按默认提交。
            if self.priority is None:
                self._current_image = None
                self._current_remaining = None
                image = self.stable_image()
                rem = self.remaining(image)
                self._current_remaining = rem
                if rem == 0 and self.action._keep_button_enabled(image):
                    self.log('未开启优先级保留，当前已选满，直接确认保留', level='info')
                    return
            raise
        # 扫描已按实测位移记录各条目坐标，定位时从当前位置双向滑动，不必先回顶。
        if self.priority is None:
            added = self.basic()
            if added:
                self.log(f'未开启优先级保留，扫描共{len(self.entries)}瓶，补选{added}瓶后确认保留', level='info')
            else:
                self.log(
                    f'未开启优先级保留，扫描共{len(self.entries)}瓶，已选满{self.capacity}瓶，直接确认保留',
                    level='info',
                )
        elif not self.optimize():
            added = self.basic()
            if added:
                self.log(f'已按基础模式补选{added}瓶后确认保留', level='info')
            else:
                self.log(f'已按基础模式保持当前{self.capacity}瓶确认保留', level='info')
        self.verify()

    def run(self):
        while self.keep_clicks < self.MAX_KEEP_ATTEMPTS:
            self.check_stop()
            try:
                self.prepare(force_scan=self.keep_clicks > 0)
            except KeepPageError:
                self.check_stop()
                if not self.keep_clicks or self.action._window_open(self.context, self.capture()):
                    raise
                # 上次点击可能延迟生效，重扫时已经出现动画；先推进，不再点击残す。
                if self.wait_after_submit():
                    return True
                continue
            if self.submit():
                return True
        raise KeepPageError('残す累计6次点击后仍未确认页面推进，不再补点')
