"""CPU-only hotbar inspection. Originals stay untouched; all variants are transient."""
from dataclasses import dataclass
from functools import lru_cache
from time import perf_counter

import cv2
import numpy as np
from PIL import Image, ImageDraw

from weapon_catalog import USER_SLOTS

FULL_HOTBAR = (1, 2, *USER_SLOTS)
TRAP_HOTBAR = (1, *USER_SLOTS)
HOTBAR_LAYOUTS = (FULL_HOTBAR, TRAP_HOTBAR)
REFINE_BUDGET = .055
REFINE_LIMIT = 3
REFINE_MAX_AGE = 1.8  # Up to one round at 5 Hz with eight candidates.


@dataclass(frozen=True)
class Slot:
    number: int
    box: tuple[int, int, int, int]
    direct: bool = True


@dataclass(frozen=True)
class Match:
    identifier: str
    score: float
    slot: int | None
    present: bool | None
    candidate_slot: int | None = None


class RefinementQueue:
    """Check the least recently examined candidates on each valid capture."""
    def __init__(self):
        self.samples = {}
        self.attempts = {}
        self.checked = {}

    def clear(self):
        self.samples.clear()
        self.attempts.clear()
        self.checked.clear()

    def inspect(self, names, crops, threshold, captured, started, matcher, *, max_age=REFINE_MAX_AGE):
        # A coarse match makes previous native evidence about that weapon moot.
        self.samples = {name: sample for name, sample in self.samples.items() if name in names}
        order = sorted(names, key=lambda name: self.attempts.get(name, -1.))
        for index, name in enumerate(order[:REFINE_LIMIT]):
            if index and perf_counter()-started >= REFINE_BUDGET:
                break
            poses = {}
            scores = matcher.native_scores(name, crops, poses=poses)
            self.samples[name] = (captured, scores, poses)
            self.attempts[name] = captured

        scores, self.checked = {}, {}
        for name, (stamp, previous, poses) in self.samples.items():
            if captured-stamp > max_age or not crops.keys() <= previous.keys():
                continue
            row = {slot: previous[slot] for slot in crops}
            if stamp != captured:
                prior_hits = [slot for slot, score in row.items() if score >= threshold]
                if prior_hits:
                    # Confirm cached positive geometry against current pixels.
                    # If the icon moved, defer it to the full search instead of
                    # promoting a failed single-pose comparison to an absence.
                    row = {slot: matcher.native_at(name, crops[slot], poses[slot]) for slot in prior_hits}
                    row = {slot: score for slot, score in row.items() if score >= threshold}
                    if not row:
                        continue
            scores[name] = row
            self.checked[name] = stamp
        return scores


def assign(scores, threshold):
    """Find distinct qualified slots, giving displaced weapons another valid choice."""
    edges = {name: sorted(((score, number) for number, score in row.items()
                           if threshold is None or score >= threshold), reverse=True)
             for name, row in scores.items()}
    owners = {}

    def place(name, visited):
        for score, number in edges[name]:
            if number in visited:
                continue
            visited.add(number)
            if number not in owners or place(owners[number][0], visited):
                owners[number] = (name, score)
                return True
        return False

    # High-confidence matches get first choice. Only a conflicting qualified
    # match can move them to another qualified slot.
    for name in sorted(edges, key=lambda name: (-max((s for s, _ in edges[name]), default=-1.), name)):
        free = next(((score, number) for score, number in edges[name] if number not in owners), None)
        if free:
            score, number = free
            owners[number] = (name, score)
        else:
            place(name, set())
    return {name: (float(score), number) for number, (name, score) in owners.items()}


def grid_candidates(frame, fraction):
    width, height = frame.size
    top = max(0, round(height*(1-fraction)))
    gray = cv2.cvtColor(np.asarray(frame.crop((0, top, width, height))), cv2.COLOR_RGB2GRAY)
    small = cv2.resize(gray, (max(1,width//2), max(1,gray.shape[0]//2)))
    sx, sy = width/small.shape[1], gray.shape[0]/small.shape[0]
    boxes = []
    masks = [cv2.Canny(small, 30, 90)]
    masks += [cv2.inRange(small, 15, high) for high in (95, 135, 175)]
    for mask in masks:
        for c in cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x,y,w,h = cv2.boundingRect(c)
            x,y,w,h = x*sx,top+y*sy,w*sx,h*sy
            if not (16 <= w <= width/8 and .75 <= w/h <= 1.3): continue
            if y+h < height-height*fraction*.7: continue
            if cv2.contourArea(c)*sx*sy < w*h*.45: continue
            if any(abs(x-q[0])+abs(y-q[1])+abs(w-q[2])+abs(h-q[3]) < 10 for q in boxes): continue
            boxes.append((x,y,w,h))
    return np.asarray(boxes, float).reshape(-1,4)


def locate_grid(frame, diagnostics=None):
    width = frame.width
    for fraction in (.25, .45):
        boxes = grid_candidates(frame, fraction)
        if diagnostics is not None:
            diagnostics[str(fraction)] = len(boxes)
        best = {}
        for seed in boxes:
            x, y, w, h = seed
            peers = boxes[(abs(boxes[:, 1]-y) < h*.18) & (abs(boxes[:, 2]-w) < w*.22) & (abs(boxes[:, 3]-h) < h*.22)]
            if len(peers) < 3:
                continue
            distances = abs(peers[:, 0]-x)
            pitches = np.unique(distances[(distances > w*.98) & (distances < w*1.5)])
            for pitch in pitches:
                for numbers in HOTBAR_LAYOUTS:
                    count = len(numbers)
                    span = (count-1)*pitch+w
                    # The two centered layouts have edges half a pitch apart.
                    # Only the closest start for each count can satisfy this bound.
                    index = round((x-(width-span)/2)/pitch)
                    start = x-index*pitch
                    offset = abs(start+span/2-width/2)/pitch
                    if not 0 <= index < count or start < 0 or start+span > width or offset >= .36:
                        continue
                    positions = np.arange(count)
                    errors = abs(peers[:, 0, None]-(start+positions*pitch))
                    nearest = errors.argmin(axis=0)
                    residual = errors[nearest, positions]
                    direct = residual < w*.16
                    if direct.sum() < 3 or np.ptp(positions[direct]) < 2:
                        continue
                    score = float(direct.sum()-residual[direct].mean()/w-2*offset*pitch/width)
                    if numbers not in best or score > best[numbers][0]:
                        best[numbers] = (score, positions[direct], peers[nearest[direct]], direct)
        for numbers, model in sorted(best.items(), key=lambda item: item[1][0], reverse=True):
            slots = refine_grid(frame, numbers, model)
            validator = SlotLocator()
            validator.slots = slots
            if validator.valid(frame):
                return slots, min(1., model[0]/len(numbers))
    return (),0.


def refine_grid(frame, numbers, model):
    _, indices, peers, direct = model
    pitch, start = np.polyfit(indices, peers[:, 0], 1)
    y, width, height = np.median(peers[:, 1:], axis=0)
    count = len(numbers)
    top = max(0, round(y)-7)
    stop = min(frame.height, round(y+height)+7)
    gray = np.asarray(frame.crop((0, top, frame.width, stop)).convert('L'), dtype=np.int16)
    left, right = max(0, int(start)), min(frame.width, int(start+(count-1)*pitch+width))
    row_strength = np.pad(np.abs(np.diff(gray[:, left:right], axis=0)).mean(axis=1), (1, 0))

    def strongest_row(guesses):
        rows = [row for row in guesses if top < row < stop]
        return max(rows, key=lambda row: row_strength[row-top])

    row, bottom = round(y), round(y+height)
    top_edge = strongest_row(range(row-4, row+5))
    bottom_edge = strongest_row(range(bottom-5, bottom+4))
    side = bottom_edge-top_edge
    if side < 16 or not .76*width <= side <= 1.24*width:
        return ()
    trim = max(2, round(height*.13))
    strip = gray[max(0, row+trim-top):min(stop, bottom-trim)-top]
    projection = np.pad(abs(np.median(np.diff(strip, axis=1), axis=0)), (1, 0))
    radius = max(5, round(side*.2))
    positions = np.arange(count)-(count-1)/2
    ref_center = start+(count-1)*pitch/2
    centers, pitches = np.meshgrid(ref_center+np.arange(-radius, radius+1), pitch+np.arange(-.75, 1., .25))
    edges = np.rint(centers.ravel()[:, None]+pitches.ravel()[:, None]*positions).astype(int)
    choices = []
    for candidate_width in range(max(16, side-2), side+3):
        fit = (edges[:, 0] >= 1) & (edges[:, -1]+candidate_width < frame.width)
        if not fit.any():
            continue
        chosen = edges[fit]
        strengths = (projection[chosen]+projection[chosen+candidate_width]).sum(axis=1)
        index = int(strengths.argmax())
        choices.append((strengths[index], candidate_width, chosen[index]))
    if not choices:
        return ()
    _, width, positions = max(choices, key=lambda choice: choice[0])
    return tuple(Slot(number, (int(x), top_edge, int(x+width), bottom_edge), bool(found))
                 for number, x, found in zip(numbers, positions, direct))


def hotbar_slots(frame):
    slots,_=locate_grid(frame)
    return slots, (slots[0].box[0],slots[0].box[1],slots[-1].box[2],slots[0].box[3]) if slots else None


def label_pixels(frame, slot):
    x, y, right, bottom = slot.box
    width, height = right-x, bottom-y
    box = (x+round(.04*width), y+round(.04*height), x+round(.30*width), y+round(.29*height))
    return np.asarray(frame.crop(box).convert("L"))


def label_shape(frame, slot, brightness=175):
    gray = label_pixels(frame, slot).astype(np.float32)
    detail = gray-cv2.GaussianBlur(gray, (0, 0), 1.)
    return (gray >= brightness) & (detail > 22)


class SlotLocator:
    """Client-local geometry cache. Missing borders never mean missing weapons."""
    def __init__(self):
        self.key = None
        self.slots = self.visibility = ()
        self.confidence = self.retry = 0.
        self.cached = False
        self.reason = '아직 검사하지 않음'
        self.labels = {}
        self.layout_conflict = False
        self.faint = False

    def valid(self, frame):
        self.visibility = ()
        self.layout_conflict = False
        if not self.slots:
            return False
        boxes = np.asarray([slot.box for slot in self.slots])
        x, y, r, b = boxes.T
        width = float(np.median(r-x))
        pitch = float(np.median(np.diff(x)))
        center = (x[0]+r[-1])/2
        if (not .98*width <= pitch <= 1.45*width or abs(center-frame.width/2) >= .36*pitch
                or x[0] < 3 or r[-1]+2 >= frame.width or min(y) < 3 or max(b)+2 >= frame.height):
            return False
        top, bottom = min(y)-3, max(b)+3
        gray = np.asarray(frame.crop((0, top, frame.width, bottom)).convert('L'), dtype=np.int16)
        margin = max(2, round(width*.08))
        # Median signed contrast requires a consistent border through the slot.
        # The shared horizontal row alone cannot validate a recentered layout.
        interior = gray[max(y)+margin-top:min(b)-margin-top]
        vertical = np.pad(abs(np.median(np.diff(interior, axis=1), axis=0)), (1, 0))
        offsets = np.arange(-2, 3)
        positions = boxes[:, (0, 2)]
        strengths = vertical[positions[:, :, None]+offsets].max(axis=2)
        sides = (strengths > 7).sum(axis=1)
        row_edges = abs(np.diff(gray, axis=0))
        horizontal = [sum(row_edges[edge-top-1+offsets, a+margin:c-margin].mean(axis=1).max() > 7
                          for edge in (first, last)) for a, first, c, last in boxes]
        self.visibility = tuple((sides > 0) & (sides+horizontal >= 2))
        # Compare with the other centered grid using the same narrow strip.
        # This prevents strong item artwork at old edges from preserving a cache.
        other = len(TRAP_HOTBAR if len(boxes) == len(FULL_HOTBAR) else FULL_HOTBAR)
        left = np.rint(center-((other-1)*pitch+width)/2+np.arange(other)*pitch).astype(int)
        right = left+round(width)
        if left[0] >= 3 and right[-1]+2 < frame.width:
            alternate = vertical[np.stack((left, right), axis=1)[:, :, None]+offsets].max(axis=2)
            if (np.count_nonzero((alternate > 7).all(axis=1)) >= other-2
                    and np.median(alternate.min(axis=1)) >= .75*np.median(strengths.min(axis=1))):
                self.layout_conflict = True
                return False
        return sum(self.visibility) >= len(boxes)-2 and np.count_nonzero(sides == 2) >= len(boxes)-2

    def visible(self, numbers):
        visible = {slot.number for slot, valid in zip(self.slots, self.visibility) if valid}
        return set(numbers) <= visible

    def required(self, active_slots):
        return tuple(slot.number for slot in self.slots if slot.number in (1, 2, *active_slots))

    def validate_monitor(self, frame, active_slots):
        """Reuse exact geometry when the cached labels verify its alignment."""
        required = self.required(active_slots)
        self.faint = False
        if self.valid(frame) and self.visible(required):
            return True
        if self.layout_conflict or not self.labels:
            return False
        self.visibility = tuple(self.label_matches(frame, slot) for slot in self.slots)
        self.faint = self.visible(required)
        return self.faint

    def label_matches(self, frame, slot, brightness=175):
        reference = self.labels.get(slot.number)
        if reference is None:
            return False
        shape = label_shape(frame, slot, brightness)
        return np.count_nonzero(shape & reference) >= .55*max(shape.sum(), reference.sum())

    def inspect(self, frame, key=None, *, active_slots=None):
        key = (key, frame.size)
        self.cached = self.faint = False
        changed = self.key != key
        if changed:
            self.key = key
            self.slots, self.visibility = (), ()
            self.labels.clear()
            self.layout_conflict = False
            self.retry = 0.
        elif (self.valid(frame) if active_slots is None else self.validate_monitor(frame, active_slots)):
            self.cached = True
            self.reason = '번호 형상으로 캐시 좌표 검증 통과' if self.faint else '캐시 검증 통과'
            return self.slots

        now = perf_counter()
        strict_recheck = active_slots is None and bool(self.slots)
        if now < self.retry and not (self.layout_conflict or strict_recheck):
            self.reason = '하단 슬롯 확인 불가 · 재검색 대기'
            return ()
        slots, confidence = locate_grid(frame)
        self.retry = now+.6
        if not slots:
            if active_slots is None:
                self.slots, self.visibility = (), ()
                self.labels.clear()
            # Keep the last known geometry for this client. An occluded or
            # low-contrast frame cannot establish that the UI moved.
            self.reason = '하단 9/10칸 경계 또는 반복 간격 확인 실패'
            return ()
        self.slots, self.confidence = slots, confidence
        self.valid(frame)
        self.labels = {slot.number: shape for slot, visible in zip(slots, self.visibility)
                       if visible and (shape := label_shape(frame, slot)).sum() >= 3}
        self.reason = f'하단 {len(slots)}칸 격자 재검출'
        return slots


class WeaponMatcher:
    def __init__(self, weapons):
        self.weapons = {w.identifier: w for w in weapons}
        self.templates = {}
        self.locator = SlotLocator()
        self.context = None
        self.diagnostics = ""
        for weapon in weapons:
            with Image.open(weapon.template) as original:
                rgba = original.convert("RGBA")
                bounds = rgba.getchannel("A").getbbox()
                if bounds:
                    self.templates[weapon.identifier] = np.array(rgba.crop(bounds))

    @lru_cache(maxsize=4)
    def bank(self, selected, size=32):
        # Fixed-size CPU descriptors; do not touch the source PNG or YOLO input.
        masks, colors, identifiers = [], [], []
        for identifier in selected:
            original = self.templates.get(identifier)
            if original is None:
                continue
            for fraction in (.62, .72, .82, .92):
                scale = size*fraction/max(original.shape[:2])
                shape = tuple(max(4, round(v*scale)) for v in original.shape[1::-1])
                rgba = cv2.resize(original, shape, interpolation=cv2.INTER_AREA)
                for dx, dy in ((0, 0), (-2, 0), (2, 0), (0, -2), (0, 2)):
                    canvas = np.zeros((size, size, 4), np.uint8)
                    x, y = (size-shape[0])//2+dx, (size-shape[1])//2+dy
                    x0, y0, x1, y1 = max(0, x), max(0, y), min(size, x+shape[0]), min(size, y+shape[1])
                    canvas[y0:y1, x0:x1] = rgba[y0-y:y1-y, x0-x:x1-x]
                    mask = (canvas[:, :, 3] >= 225).astype(np.float32)
                    # Exact overlay exclusion: borders, number and lower-right quantity never vote.
                    mask[:2] = mask[-2:] = 0
                    mask[:, :2] = mask[:, -2:] = 0
                    mask[:7, :7] = 0
                    mask[-6:, -12:] = 0
                    if mask.sum() < 12:
                        continue
                    masks.append(mask.reshape(-1))
                    colors.append(canvas[:, :, :3].transpose(2, 0, 1).reshape(3, -1)/255.)
                    identifiers.append(identifier)
        if not masks:
            return (), None, None, None, None
        masks = np.asarray(masks, np.float32)
        colors = np.asarray(colors, np.float32)
        count = masks.sum(axis=1)
        mean = (colors*masks[:, None, :]).sum(axis=2)/count[:, None]
        centered = colors-mean[:, :, None]
        weights = centered*masks[:, None, :]
        variance = (centered*weights).sum(axis=(1, 2))
        return tuple(identifiers), masks, count, weights, variance

    def coarse_scores(self, crops, selected):
        size = 32
        identifiers, masks, count, weights, variance = self.bank(tuple(sorted(selected)), size)
        if not crops or not identifiers:
            return {name: {} for name in selected}
        tiles = np.asarray([np.asarray(crop.resize((size, size), Image.Resampling.BILINEAR))
                            .transpose(2, 0, 1).reshape(3, -1) for crop in crops.values()], np.float32)/255.
        # Small C loops avoid BLAS thread pools competing with inference/control.
        numerator = np.einsum("scp,vcp->sv", tiles, weights, optimize=False)
        sums = np.einsum("scp,vp->svc", tiles, masks, optimize=False)
        square = np.einsum("sp,vp->sv", (tiles*tiles).sum(axis=1), masks, optimize=False)
        image_variance = np.maximum(0., square-(sums*sums).sum(axis=2)/count[None, :])
        denominator = np.sqrt(image_variance*variance[None, :])
        scores = np.divide(numerator, denominator, out=np.full_like(numerator, -1), where=denominator > 1e-7)
        scores = np.clip(scores, -1., 1.)
        result = {}
        for name in selected:
            indices = [i for i, identifier in enumerate(identifiers) if identifier == name]
            result[name] = dict(zip(crops, scores[:, indices].max(axis=1))) if indices else {}
        return result

    @lru_cache(maxsize=512)
    def native_variant(self, name, size, longest):
        original = self.templates[name]
        width, height = size
        scale = longest/max(original.shape[:2])
        w, h = (max(4, round(d*scale)) for d in original.shape[1::-1])
        rgba = cv2.resize(original, (w, h), interpolation=cv2.INTER_AREA)
        x, y = (width-w)//2, (height-h)//2
        dx = min(6, round(width*.075), x)
        dy = min(6, round(height*.075), y)
        # A template pixel can vote only if it stays outside borders, the
        # slot number and the quantity overlay throughout its search region.
        yy, xx = np.ogrid[y:y+h, x:x+w]
        edge_x, edge_y = round(width*2/32), round(height*2/32)
        inside = ((xx-dx >= edge_x) & (xx+dx < width-edge_x)
                  & (yy-dy >= edge_y) & (yy+dy < height-edge_y))
        number = (xx-dx < round(width*7/32)) & (yy-dy < round(height*7/32))
        quantity = (xx+dx >= width-round(width*12/32)) & (yy+dy >= height-round(height*6/32))
        opaque = (rgba[:, :, 3] >= 225) & inside & ~number & ~quantity
        if opaque.sum() < 12:
            return None
        py, px = np.nonzero(opaque)
        indices = (py+y)*width+px+x
        offsets = (np.arange(-dy, dy+1)[:, None]*width+np.arange(-dx, dx+1)).ravel()
        if len(py) > 1800:
            pixels = np.linspace(0, len(py)-1, 1800, dtype=int)
            py, px, indices = py[pixels], px[pixels], indices[pixels]
        colors = rgba[py, px, :3].T.astype(np.float32)
        weights = colors-colors.mean(axis=1, keepdims=True)
        sparse = (py%3 == 0) & (px%3 == 0)
        samples = np.flatnonzero(sparse) if sparse.sum() >= 24 else np.arange(len(indices))[::2]
        if len(samples) > 96:
            samples = samples[np.linspace(0, len(samples)-1, 96, dtype=int)]
        coarse = colors[:, samples]
        coarse -= coarse.mean(axis=1, keepdims=True)
        return indices, offsets, weights, indices[samples], coarse

    def native_scores(self, name, crops, *, poses=None):
        if name not in self.templates:
            return {}
        by_size = {}
        for number, crop in crops.items():
            by_size.setdefault(crop.size, {})[number] = crop
        best = {}
        for size, group in by_size.items():
            tiles = np.asarray([np.asarray(crop).reshape(-1, 3).T for crop in group.values()], np.float32)
            side = min(size)
            minimum, maximum = round(side*.50), round(side*.98)
            step = max(2, round(side/32))
            rankings = []
            for longest in range(minimum, maximum+1, step):
                variant = self.native_variant(name, size, longest)
                if variant is None:
                    continue
                _, offsets, _, indices, weights = variant
                values = self.native_zncc(np.take(tiles, indices+offsets[:, None], axis=-1), weights)
                winners = values.argmax(axis=1)
                rankings.append((longest, offsets[winners], values[np.arange(len(group)), winners]))
            for i, number in enumerate(group):
                # Confirm geometry with the full alpha mask. Check neighboring
                # widths and all one-pixel offsets, including diagonals.
                winner = None
                neighbors = (np.arange(-1, 2)[:, None]*size[0]+np.arange(-1, 2)).ravel()
                search = {}
                closest = min(2, step-1)
                for longest, offsets, _ in sorted(rankings, key=lambda row: row[2][i], reverse=True)[:4]:
                    for length in range(max(minimum, longest-closest), min(maximum, longest+closest)+1):
                        search.setdefault(length, set()).update(offsets[i]+neighbors)
                for longest, near in search.items():
                    variant = self.native_variant(name, size, longest)
                    if variant is None:
                        continue
                    indices, legal, weights, _, _ = variant
                    shifts = np.intersect1d(legal, list(near))
                    if shifts.size:
                        values = self.native_zncc(np.take(tiles[i], indices+shifts[:, None], axis=-1), weights)
                        peak = int(values.argmax())
                        if winner is None or values[peak] > winner[0]:
                            winner = values[peak], longest, int(shifts[peak])
                if winner is not None:
                    score, longest, shift = winner
                    best[number] = float(np.clip(score, -1., 1.))
                    if poses is not None:
                        poses[number] = size, longest, shift
        return best

    def native_at(self, name, crop, pose):
        size, longest, shift = pose
        if crop.size != size:
            return -1.
        indices, _, weights, _, _ = self.native_variant(name, size, longest)
        pixels = np.asarray(crop, dtype=np.float32).reshape(-1, 3).T[:, indices+shift]
        return float(np.clip(self.native_zncc(pixels[:, None, :], weights)[0], -1., 1.))

    @staticmethod
    def native_zncc(pixels, weights):
        sums = pixels.sum(axis=-1)
        variance = np.maximum(0., np.einsum("...cop,...cop->...o", pixels, pixels)
                              - (sums*sums).sum(axis=-2)/weights.shape[-1])
        denominator = np.sqrt(variance*np.einsum("cp,cp->", weights, weights))
        numerator = np.einsum("...cop,cp->...o", pixels, weights)
        return np.divide(numerator, denominator, out=np.full_like(numerator, -1.), where=denominator > 1e-5)

    def match(self, crops, selected, threshold, refine=None):
        coarse = self.coarse_scores(crops, selected)
        assigned = assign(coarse, threshold)
        free = {n: crop for n, crop in crops.items() if n not in {number for _, number in assigned.values()}}
        missing = [name for name in selected if name not in assigned and coarse[name]]
        precise = {}
        if threshold is not None:
            precise = (refine or self.refine)(missing, free, threshold) if free else dict.fromkeys(missing, {})
        assigned.update(assign(precise, threshold))
        matches = []
        for name in selected:
            pending = (not coarse[name] or (name in missing and name not in assigned
                       and (name not in precise or set(precise[name]) != set(free))))
            scores = {**coarse[name], **precise.get(name, {})}
            candidate = max(scores, key=scores.get, default=None)
            score, number = assigned.get(name, (scores.get(candidate, -1.), candidate))
            present = None if threshold is None or pending else name in assigned
            matches.append(Match(name, float(score), number if present else None, present, number))
        return tuple(matches)

    def refine(self, names, crops, threshold):
        return {name: self.native_scores(name, crops) for name in names}

    def inspect(self, frame, selected, threshold, *, refine=None, stable_only=False, active_slots=None):
        monitored = USER_SLOTS if active_slots is None else active_slots
        slots = self.locator.inspect(frame, self.context, active_slots=monitored)
        self.diagnostics = f"클라이언트 {frame.width}×{frame.height} · 캐시 {self.locator.cached} · 신뢰도 {self.locator.confidence:.2f} · {self.locator.reason}"
        if not slots:
            return (), (), None, self.diagnostics
        required = tuple(slot.number for slot in slots if active_slots is None or slot.number in (1, 2, *active_slots))
        if not self.locator.visible(required):
            return (), (), None, self.diagnostics + " · 일부 슬롯 경계 확인 불가"
        if stable_only and not self.locator.cached:
            return (), slots, None, self.diagnostics
        bounds = (slots[0].box[0], slots[0].box[1], slots[-1].box[2], slots[0].box[3])
        side = slots[0].box[2]-slots[0].box[0]
        self.diagnostics += f" · {len(slots)}칸 · 슬롯 {side}px · 간격 {slots[1].box[0]-slots[0].box[0]}px"
        crops = {slot.number: frame.crop(slot.box) for slot in slots if slot.number in (USER_SLOTS if active_slots is None else active_slots)}
        matches = self.match(crops, selected, threshold, refine)
        preview=frame.crop(bounds)
        draw=ImageDraw.Draw(preview)
        for slot in slots:
            x,y,r,b=slot.box; x-=bounds[0]; r-=bounds[0]; y-=bounds[1]; b-=bounds[1]
            draw.rectangle((x,y,r-1,b-1),outline="lime" if slot.direct else "orange",width=2)
            values=[m.score for m in matches if m.candidate_slot==slot.number]
            label=str(slot.number)+(f" {max(values):.2f}" if values else "")
            draw.text((x+2,y+2),label,fill="white",stroke_width=1,stroke_fill="black")
        return matches, slots, preview, self.diagnostics
