"""Client-local geometry for the inventory shown above the ten-slot hotbar."""
from dataclasses import dataclass, replace

import cv2
import numpy as np

from weapon_detection import FULL_HOTBAR, TRAP_HOTBAR


def center(box):
    x, y, r, b = box
    return (x+r)//2, (y+b)//2


@dataclass(frozen=True)
class InventoryLayout:
    panel: tuple[int, int, int, int]
    search: tuple[int, int, int, int]
    side: float

    @property
    def search_point(self):
        x, y, r, b = self.search
        return round(x+.35*(r-x)), (y+b)//2

    @property
    def clear_point(self):
        _, y, r, b = self.search
        return round(r-.24*self.side), (y+b)//2

    def storage_point(self, slot_x, retry):
        x, _, r, b = self.panel
        inset = round(self.side)
        return min(max(slot_x, x+inset), r-inset), round(b-(1.7 if retry else 1.35)*self.side)

    @property
    def park_point(self):
        x, y, r, _ = self.panel
        return (x+r)//2, round(y+.39*self.side)

    def has_query(self, frame):
        x, y, r, b = self.search
        region = frame.crop((round(r-.36*self.side), y+round(.10*self.side),
                             r-round(.12*self.side), b-round(.10*self.side))).convert("L")
        # The clear glyph appears at the right of the field only with a query.
        pixels = np.asarray(region)
        return float(np.mean(pixels > 175)) >= .09

    def results(self, frame):
        """Locate fully visible result tiles from their four darkened edges."""
        x, y, r, b = self.panel
        scale = self.side
        gray = np.asarray(frame.crop(self.panel).convert("L"), dtype=np.int16)
        width = r-x
        side, pitch = round(1.55*scale), 1.75*scale
        step = max(2, round(.06*scale))
        margin = round(.20*scale)
        boxes = []
        top = round(.92*scale)
        while top+side+step < b-y:
            # The results in a row are centered and keep their normal tile pitch.
            for count in range(1, 7):
                left = (width-side-(count-1)*pitch)/2
                for i in range(count):
                    a = round(left+i*pitch)
                    if a < step or a+side+step >= width:
                        continue
                    c, d = a+side, top+side
                    vertical = slice(top+margin, d-margin)
                    horizontal = slice(a+margin, c-margin)
                    edges = (
                        np.median(gray[vertical, a-step:a])-np.median(gray[vertical, a+step:a+2*step]),
                        np.median(gray[vertical, c:c+step])-np.median(gray[vertical, c-2*step:c-step]),
                        np.median(gray[top-step:top, horizontal])-np.median(gray[top+step:top+2*step, horizontal]),
                        np.median(gray[d+1:d+step+1, horizontal])-np.median(gray[d-2*step:d-step, horizontal]),
                    )
                    if min(edges) >= 7:
                        boxes.append((x+a, y+top, x+c, y+d))
            top += round(pitch)
        return tuple(dict.fromkeys(boxes))


def inspect_inventory(frame, slots):
    """Return (closed/open/uncertain, layout) from edges anchored at the visible hotbar."""
    numbers = tuple(slot.number for slot in slots)
    if numbers not in (FULL_HOTBAR, TRAP_HOTBAR):
        return "uncertain", None
    left, bar_top, _, bar_bottom = slots[0].box
    right = slots[-1].box[2]
    side = float(np.median([s.box[2]-s.box[0] for s in slots]))
    if not .85*side <= bar_bottom-bar_top <= 1.15*side:
        return "uncertain", None
    extension = (slots[-1].box[0]-left)/16 if numbers == TRAP_HOTBAR else 0
    x0, x1 = round(left-extension-.09*side), round(right+extension+.07*side)
    y0, y1 = round(bar_top-5.42*side), round(bar_top-.08*side)
    dx, dy = max(2, round(.10*side)), max(2, round(.18*side))
    if x0-dx < 1 or y0-dy < 1 or x1+dx >= frame.width or y1+dy >= frame.height:
        return "uncertain", None
    gray = np.asarray(frame.crop((x0-dx-1, y0-dy-1, x1+dx+1, y1+dy+1)).convert("L"), dtype=np.int16)
    ox, oy = x0-dx-1, y0-dy-1
    ys = slice(round(y0+side)-oy, round(y1-.45*side)-oy)
    xs = slice(round(x0+.35*side)-ox, round(x1-.35*side)-ox)

    def edge(predicted, radius, lines, direction):
        return max((float(np.median((lines[:, i]-lines[:, i-1])*direction)), i)
                   for i in range(predicted-radius, predicted+radius+1))

    l, x = edge(x0-ox, dx, gray[ys, :], -1)
    r, right = edge(x1-ox, dx, gray[ys, :], 1)
    t, y = edge(y0-oy, dy, gray[:, xs].T, -1)
    b, bottom = edge(y1-oy, dy, gray[:, xs].T, 1)
    if min(l, r, t, b) < 8:
        state = "uncertain" if (l >= 8 and r >= 8) or (t >= 15 and b >= 15) else "closed"
        return state, None
    if numbers == TRAP_HOTBAR:
        return "uncertain", None
    x, y, right, bottom = x+ox, y+oy, right+ox, bottom+oy
    search = (round(right-2.30*side), round(y+.13*side),
              round(right-.20*side), round(y+.63*side))
    return "open", InventoryLayout((x, y, right, bottom), search, side)


def recovery_inventory(frame, slots):
    state, layout = inspect_inventory(frame, slots)
    if layout or tuple(slot.number for slot in slots) != FULL_HOTBAR:
        return state, layout, slots
    # An open panel's bottom edge can merge with the hotbar's top in the
    # initial scan. Only adopt narrower boxes when all panel edges confirm them.
    pitch = float(np.median(np.diff([slot.box[0] for slot in slots])))
    width = float(np.median([slot.box[2]-slot.box[0] for slot in slots]))
    if abs(width-pitch) > .035*pitch:
        return state, layout, slots
    side = round(pitch/1.08)
    bottom = slots[0].box[3]
    trim = round(side*.15)
    strip = np.asarray(frame.crop((0, bottom-side+trim, frame.width, bottom-trim)).convert("L"),
                       dtype=np.int16)
    contrast = np.pad(np.median(np.diff(strip, axis=1), axis=0), (1, 0))
    lefts = np.asarray([slot.box[0] for slot in slots])
    radius = round(side*.16)
    shifts = np.arange(max(-radius, 1-lefts[0]), min(radius, frame.width-1-lefts[-1]-side)+1)
    positions = lefts+shifts[:, None]
    # A merged box may include the gap on either side. Locate the shared
    # position where each slot darkens the scene on entry and lightens it on exit.
    scores = np.median(np.minimum(-contrast[positions], contrast[positions+side]), axis=1)
    best = int(scores.argmax())
    shift = int(shifts[best]) if scores[best] >= 7 else 0
    corrected = tuple(replace(slot, box=(x+shift, b-side, x+shift+side, b))
                      for slot in slots for x, _, _, b in (slot.box,))
    candidate_state, candidate = inspect_inventory(frame, corrected)
    if candidate_state == "open":
        return candidate_state, candidate, corrected
    return state, layout, slots


def empty(slot_crop):
    """Check for icon detail inside a translucent hotbar slot."""
    pixels = np.asarray(slot_crop.resize((60, 60)).convert("RGB"), dtype=np.float32)
    body = pixels[11:53, 9:53]
    # The snow and soft floor seams remain visible through an empty slot.
    # Subtract local background variation and keep both dense and thin details.
    detail = np.abs(body-cv2.GaussianBlur(body, (0, 0), 1.45)).max(axis=2)
    dense, fine = np.percentile(detail, (95, 99))
    return dense < 12 and fine < 20


def refine_occupied(queue, names, crops, threshold, captured, started, matcher):
    blank = {number: -1. for number, crop in crops.items() if empty(crop)}
    occupied = {number: crop for number, crop in crops.items() if number not in blank}
    if not occupied:
        return dict.fromkeys(names, blank)
    scores = queue.inspect(names, occupied, threshold, captured, started, matcher, max_age=3.)
    return {name: {**blank, **row} for name, row in scores.items()}


def fixed_signature(slot_crop):
    # The balance overlay can cross the lower edge of slot 1. Use the interior
    # icon's detail and suppress smooth changes from the world behind the bar.
    pixels = np.asarray(slot_crop.resize((60, 60)).convert("RGB"), dtype=np.float32)
    detail = pixels-cv2.GaussianBlur(pixels, (0, 0), 1.4)
    return detail[9:28, 11:50]


def same_fixed_item(previous, current):
    norm = np.linalg.norm(previous)*np.linalg.norm(current)
    return norm > 100 and float(np.sum(previous*current)/norm) >= .66
