"""Vision and selection rules for the HIF checkbox drink-cap page."""
from collections import Counter
import time
from pathlib import Path

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover - 依赖缺失时的降级分支
    cv2 = None

from extensions.hif import drink_policy, drink_vision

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
    shape = getattr(image, 'shape', None)
    if not isinstance(shape, tuple) or len(shape) != 3 or shape[0] <= 0 or shape[1] <= 0 or shape[2] != 3:
        return image
    height, width = int(shape[0]), int(shape[1])
    if width == 720 and height == 1280:
        return image
    if abs(width / height - 720 / 1280) <= 0.005 and cv2 is not None and hasattr(cv2, 'resize'):
        return cv2.resize(image, (720, 1280))
    return image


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
    """判定是否为全黑/极暗平坦过渡帧（ptp <= 20 且最亮像素 < 220），防误判弹窗已关。"""
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] < 3 or image.size == 0:
        return False
    rgb = image[:, :, :3]
    return int(np.ptp(rgb)) <= 20 and int(rgb.max()) < 220


def page_rows(image):
    """Read only complete rows; a white tick inside a gray box is unselected."""
    if not _has_cv2() or image is None:
        return []
    image = _normalize_frame(image)
    x0, y0, x1, y1 = VIEW
    strip = image[y0:y1, 608:650].astype(np.int16)
    b, g, r = strip[..., 0], strip[..., 1], strip[..., 2]
    orange = (r > 230) & (g > 65) & (g < 195) & (b < 90)
    # 兼容模拟器灰复选框微色差（如 RGB(198,203,206) 等偏冷/暖灰），并排除 247+ 浅灰行底色。
    ch_max = strip.max(axis=2)
    ch_min = strip.min(axis=2)
    gray = (ch_max - ch_min <= 26) & (ch_min >= 140) & (ch_max <= 232)
    colored = orange | gray
    background = np.median(image[y0:y1, 653:658], axis=1)
    filled = background.min(axis=1) < 251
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
        area = int(colored[start:end, x:x + w].sum())
        if not (14 <= w <= 38 and area >= max(100, int(0.35 * w * h))):
            continue
        cy = (start + end) // 2
        top, bottom = cy, cy + 1
        while top > 0 and filled[top - 1]:
            top -= 1
        while bottom < len(filled) and filled[bottom]:
            bottom += 1
        if bottom - top < 70 or top < 2 or bottom >= len(filled) - 2:
            continue
        # Locate the colored square icon inside this row, including tall effect rows.
        icon_band = image[y0 + top:y0 + bottom, 59:144].astype(np.int16)
        # 黄色长行的圆角边缘是白色，不能逐像素当作该行背景。
        row_background = np.median(image[y0 + top:y0 + bottom, 653:658], axis=(0, 1))
        colored_icon = np.abs(icon_band - row_background).max(axis=2) > 30
        ys = np.flatnonzero(colored_icon.sum(axis=1) > 35)
        icon = None
        if len(ys):
            icon_top, icon_bottom = y0 + top + int(ys[0]), y0 + top + int(ys[-1]) + 1
            if 55 <= icon_bottom - icon_top <= 105:
                row_y = y0 + cy
                sq_top, sq_bottom = row_y - 36, row_y + 36
                if 0 <= sq_top and sq_bottom <= image.shape[0] and image.shape[1] >= 137:
                    icon = image[sq_top:sq_bottom, 65:137].copy()
        box = [608 + int(x), y0 + int(y), int(w), int(h)]
        selected = bool(orange[y:y + h, x:x + w].sum() > area / 2)
        info = None
        if INFO_GLYPH is not None:
            badge = cv2.cvtColor(image[y0 + top:y0 + bottom, 120:151], cv2.COLOR_BGR2GRAY)
            scores = cv2.matchTemplate((badge > 235).astype(np.uint8) * 255, INFO_GLYPH, cv2.TM_CCOEFF_NORMED)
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
    strip = image[VIEW[1]:VIEW[3], 676:684].astype(np.int16)
    mask = ((strip.max(axis=2) - strip.min(axis=2) < 40)
            & (strip[..., 2] > 65) & (strip[..., 2] < 205))
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    bars = [s for s in stats[1:count] if s[2] >= 2 and s[3] >= 25]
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
    if isinstance(norm, np.ndarray) and norm.ndim == 3 and norm.shape[0] >= VIEW[3] and norm.shape[1] >= 686:
        strip = norm[VIEW[1]:VIEW[3], 676:686, :3].astype(np.int16)
        track_mask = (strip.max(axis=2) - strip.min(axis=2) < 40) & (strip[..., 2] > 65) & (strip[..., 2] < 245)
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
    x0, y0, x1, y1 = VIEW
    a, b = first[y0:y1, x0:x1], second[y0:y1, x0:x1]
    return a.shape == b.shape and np.abs(a.astype(np.int16) - b.astype(np.int16)).mean() <= 2.5


def scroll_delta(first, second, direction):
    """Measure content displacement from overlapping edges, rejecting ambiguous matches."""
    if not _has_cv2() or first is None or second is None:
        return None
    first = _normalize_frame(first)
    second = _normalize_frame(second)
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

    def log(self, message):
        self.action._log_throttled(message, 'info', 'HIF饮料所持上限页: ' + message)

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
                return image
            self._wait(0.2)
        raise KeepPageError('列表未在8秒内稳定')

    def remaining(self, image):
        value = self.action._selection_remaining(self.context, image)
        if value is None:
            raise KeepPageError('剩余选择数无法确认，不操作复选框')
        return value

    def move(self, direction, before, measure=True):
        self.check_stop()
        start = 945 if direction > 0 else 420
        job = self.context.tasker.controller.post_swipe(430, start, 430, start - direction * self.step, 650).wait()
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
        image = self.stable_image()
        for _ in range(self.MAX_SWIPES):
            geom = scrollbar_geometry(image)
            headers = self.action._page_headers(self.context, image)
            if 'received' in headers and (geom is None or geom[0] - geom[2] <= 4):
                self.offset = 0
                return image
            before = image
            image, _ = self.move(-1, image, measure=False)
            if view_stable(before, image):
                break
        raise KeepPageError('无法确认列表顶部')

    def scan(self):
        for attempt in range(2):
            try:
                image = self.top()
                self.entries, self.headers = [], {}
                initial_remaining = self.remaining(image)
                stationary = 0
                for swipe in range(self.MAX_SWIPES + 1):
                    for group, y in self.action._page_headers(self.context, image).items():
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
                        if self.remaining(image) != initial_remaining:
                            raise KeepPageError('只读扫描期间选择数发生变化')
                        self.capacity = sum(e['selected'] for e in self.entries) + initial_remaining
                        if not 1 <= self.capacity <= 4 or self.capacity > len(self.entries):
                            raise KeepPageError('完整清单与可保留数量不一致')
                        self.log(f'完整扫描{len(self.entries)}瓶，容量={self.capacity}，待补={initial_remaining}')
                        return
                    if swipe == self.MAX_SWIPES:
                        break
                    image, delta = self.move(1, image)
                    stationary = stationary + 1 if delta == 0 else 0
                raise KeepPageError('12次滚动后仍未确认完整列表')
            except (KeepPageError, ValueError):
                if attempt:
                    raise
                self.step //= 2
                self.log('扫描未完整确认，回顶并缩短步长重扫一次')

    def locate(self, entry):
        image = self.stable_image()
        for _ in range(self.MAX_SWIPES + 1):
            for row in page_rows(image):
                if abs(row['y'] + self.offset - entry['position']) <= 12:
                    return image, row
            direction = 1 if entry['position'] - self.offset > (VIEW[1] + VIEW[3]) / 2 else -1
            image, delta = self.move(direction, image)
            if delta == 0:
                break
        raise KeepPageError('滚动后无法重新定位原条目')

    def toggle(self, entry, selected):
        image, row = self.locate(entry)
        before = self.remaining(image)
        if row['selected'] == selected:
            entry['selected'] = selected
            return
        expected_remaining = before - 1 if selected else before + 1
        if expected_remaining < 0:
            raise KeepPageError('名额不足，不能追加勾选')
        deadline, attempts, stable, previous, clicked = time.monotonic() + self.STEP_TIMEOUT, 0, 0, None, -10
        while time.monotonic() < deadline:
            self.check_stop()
            if row is None:
                # 勾选动画的过渡帧可能暂时没有完整框；不据此重复点击。
                stable, previous = 0, None
                self._wait(.2)
                image = self.capture()
                row = next((r for r in page_rows(image) if abs(r['y'] + self.offset - entry['position']) <= 12), None)
                continue
            position = row['box']
            key = (row['selected'], self.remaining(image), position[0], position[1])
            same_key = (
                previous
                and key[:2] == previous[:2]
                and abs(key[2] - previous[2]) <= 6
                and abs(key[3] - previous[3]) <= 6
            )
            stable = stable + 1 if same_key else 1
            previous = key
            if stable >= 3:
                if row['selected'] == selected and key[1] == expected_remaining:
                    entry['selected'] = selected
                    self.log(f'{entry["group"]}条目{entry["position"]}: 已确认勾选={selected}，剩余={expected_remaining}')
                    return
                if row['selected'] != selected and key[1] == before and attempts < 2 and time.monotonic() - clicked >= 1:
                    self.check_stop()
                    self.context.tasker.controller.post_click(position[0] + position[2] // 2, position[1] + position[3] // 2).wait()
                    attempts, clicked, stable = attempts + 1, time.monotonic(), 0
            self._wait(0.2)
            image = self.capture()
            row = next((r for r in page_rows(image) if abs(r['y'] + self.offset - entry['position']) <= 12), None)
        raise KeepPageError('勾选状态或选择数未确认，停止重复切换')

    def basic(self):
        for entry in sorted(self.entries, key=lambda e: (e['group'] != 'held', e['position'])):
            image = self.stable_image()
            if self.remaining(image) == 0:
                return
            if not entry['selected']:
                self.toggle(entry, True)
        if self.remaining(self.stable_image()) != 0:
            raise KeepPageError('手持与收到候选均检查后仍未补足')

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
                            self.top()  # 详情关闭后可能重置列表位置，重新建立坐标起点。
                if not entry['name']:
                    self.log('身份未全部确认，保留初始选择并转基础补选')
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
                self.log('跨区已选组合与目标一致，无需切换复选框直接确认')
                return True
            for selected in (False, True):
                for i, entry in enumerate(self.entries):
                    desired = i in keep
                    if desired == selected and entry['selected'] != desired:
                        changed = True
                        self.toggle(entry, desired)
            return True
        except KeepPageError:
            if not changed:
                raise
            self.log('优先级调整失败，恢复初始选择后转基础补选')
            self.full_verify = True
            for selected in (False, True):
                for entry, desired in zip(self.entries, snapshot):
                    if desired == selected:
                        self.toggle(entry, desired)
            return False

    def verify(self):
        if not self.full_verify:
            # 每次切换都已确认目标行勾选与剩余数；正常路径只核对当前名额，不再完整遍历。
            if sum(e['selected'] for e in self.entries) != self.capacity:
                raise KeepPageError('已选总数与容量不一致')
            if self.remaining(self.stable_image()) != 0:
                raise KeepPageError('提交前剩余选择数不为0')
            return
        expected = {e['position']: e['selected'] for e in self.entries}
        self.scan()
        if len(expected) != len(self.entries) or any(not any(abs(position - e['position']) <= 12 and selected == e['selected']
                for position, selected in expected.items()) for e in self.entries):
            raise KeepPageError('提交前重新遍历的保留集合不一致')
        if sum(e['selected'] for e in self.entries) != self.capacity:
            raise KeepPageError('已选总数与容量不一致')

    def click_keep(self):
        deadline, stable, previous_image = time.monotonic() + self.STEP_TIMEOUT, 0, None
        while time.monotonic() < deadline:
            image = self.capture()
            ready = (self.remaining(image) == 0 and self.action._keep_button_enabled(image)
                     and self.action._window_open(self.context, image))
            stable = stable + 1 if ready and view_stable(previous_image, image) else (1 if ready else 0)
            previous_image = image
            if stable >= 3:
                self.check_stop()
                self.keep_image = image.copy()
                self.context.tasker.controller.post_click(*self.action.KEEP_POS).wait()
                self.keep_clicks += 1
                self.keep_clicked_at = time.monotonic()
                self.log(f'点击残す，第{self.keep_clicks}/{self.MAX_KEEP_ATTEMPTS}次；等待页面结果')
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
            self.log('补点前原提交已延迟生效，停止补点并继续处理动画或下一页')
        return self.wait_after_submit()

    def wait_after_submit(self):
        deadline, limit = time.monotonic() + self.STEP_TIMEOUT, time.monotonic() + 30
        stable, previous, previous_image, departed, gone, taps, last_tap = 0, None, None, False, 0, 0, -10
        image = None
        while time.monotonic() < min(deadline, limit):
            image = self.capture()
            if _is_black_transition_frame(image):
                # 全黑/极暗过渡帧不能证明弹窗已关闭，重置离开计数并等待有效画面。
                gone, stable, previous, previous_image = 0, 0, None, None
                if departed:
                    deadline = limit
                self._wait(0.2)
                continue
            state = self.action._keep_after_submit_state(self.context, image)
            if state[0] == 'connecting':
                self.log('提交后正在连接，等待网络恢复，不重复提交或跳过动画')
                deadline = min(limit, time.monotonic() + self.STEP_TIMEOUT)
                stable, previous = 0, None
                self._wait(0.2)
                continue
            if state != previous:
                stable, deadline = 0, time.monotonic() + self.STEP_TIMEOUT
            steady = state[0] == 'reward' or view_stable(previous_image, image)
            stable = stable + 1 if steady else 1
            gone = gone + 1 if state[0] != 'cap' and not page_rows(image) else 0
            departed = departed or gone >= 3
            if departed and state[0] == 'unknown':
                # 离开上限页后的场景过渡可能长于单步时限，等满总时限。
                deadline = limit
            if stable >= 3:
                if state[0] == 'reward' and time.monotonic() - last_tap >= .6:
                    if taps >= 12:
                        raise KeepPageError('领取动画跳过12次仍未结束，不继续点击')
                    self.check_stop()
                    self.context.tasker.controller.post_click(22, 22).wait()
                    taps, last_tap, stable = taps + 1, time.monotonic(), 0
                    deadline = time.monotonic() + self.STEP_TIMEOUT
                    self.log(f'领取动画「{state[1]}」：点击左上角跳过，第{taps}/12次')
                elif state[0] == 'cap' and departed:
                    # 不把第二个弹窗当作原弹窗提交失败；入口会创建新的页面事务。
                    self.log('上一上限页已退出，出现下一上限页；交回HIF入口重新处理')
                    return True
                elif state[0] == 'cap' and time.monotonic() - self.keep_clicked_at >= 1.5:
                    changed = not view_stable(self.keep_image, image)
                    if changed:
                        self.log('上限页内容已变化；交回HIF入口重新识别当前页，不补点上一页')
                        return True
                    self.log('上限页仍可见，无法断定原页或下一页；重新扫描后决定补点')
                    return False
                elif state[0] == 'page' and departed:
                    self.log('残す提交一次后，领取动画已结束，下一可操作页面已稳定')
                    return True
            previous, previous_image = state, image
            self._wait(0.2)
        if not _is_black_transition_frame(image) and self.action._window_open(self.context, image):
            self.log('提交后页面分类未确定，但上限页仍可识别；重新扫描当前页')
            return False
        if departed:
            self.log('残す提交后已离开上限页，当前页面未分类；不补点，交回HIF入口识别')
            return True
        raise KeepPageError('残す提交后页面无法识别，不盲目补点')

    def prepare(self, force_scan=False):
        image = self.stable_image()
        if not force_scan and self.priority is None and self.remaining(image) == 0 and self.action._keep_button_enabled(image):
            return
        try:
            self.scan()
        except (KeepPageError, ValueError):
            # 没有改过选择，只能确认已有足额选择；不凭截断清单盲目补选。
            image = self.stable_image()
            if self.remaining(image) == 0 and self.action._keep_button_enabled(image):
                return
            raise
        # 扫描已按实测位移记录各条目坐标，定位时从当前位置双向滑动，不必先回顶。
        if self.priority is None or not self.optimize():
            self.basic()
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
