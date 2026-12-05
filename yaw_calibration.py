"""Measure yaw from background motion with per-frame and temporal consensus."""
from collections import Counter
from dataclasses import dataclass
import logging
import math

import cv2
import numpy as np


LOG = logging.getLogger("snow_hunting.calibration")


@dataclass(frozen=True)
class Measurement:
    angle: float
    confidence: float


def exclusions(shape, original_size, boxes, feet):
    height, width = shape
    mask = np.zeros(shape, np.uint8)
    mask[round(.12 * height):round(.79 * height), round(.09 * width):round(.91 * width)] = 255
    mask[:round(.29 * height), :round(.22 * width)] = 0
    mask[:round(.29 * height), round(.78 * width):] = 0
    # Shift-lock reticle and lower-center avatar. Expand around the calibrated feet.
    mask[round(.46 * height):round(.55 * height), round(.45 * width):round(.55 * width)] = 0
    if feet:
        x = feet[0] * width / original_size[0]
        y = feet[1] * height / original_size[1]
        left, right = max(0, round(x - .12 * width)), min(width, round(x + .12 * width))
        top, bottom = max(0, round(y - .33 * height)), min(height, round(y + .05 * height))
        mask[top:bottom, left:right] = 0
    for left, top, right, bottom in boxes:
        pad = max(8, round(.15 * max((right - left) * width / original_size[0],
                                    (bottom - top) * height / original_size[1])))
        x0 = max(0, math.floor(left * width / original_size[0]) - pad)
        y0 = max(0, math.floor(top * height / original_size[1]) - pad)
        x1 = min(width, math.ceil(right * width / original_size[0]) + pad)
        y1 = min(height, math.ceil(bottom * height / original_size[1]) + pad)
        mask[y0:y1, x0:x1] = 0
    return mask


def prepare(scene):
    width = min(scene.frame.width, 640)
    height = max(1, round(scene.frame.height * width / scene.frame.width))
    if min(width, height) < 100:
        raise ValueError("측정할 화면이 너무 작습니다.")
    image = np.asarray(scene.frame.convert("L").resize((width, height)))
    image = cv2.createCLAHE(clipLimit=2., tileGridSize=(8, 8)).apply(image)
    return image, exclusions(image.shape, scene.frame.size, scene.monster_boxes, scene.feet)


def feature_points(image, mask):
    height, width = image.shape
    points = []
    for row in range(4):
        for col in range(5):
            x, right = col * width // 5, (col + 1) * width // 5
            y, bottom = row * height // 4, (row + 1) * height // 4
            region = np.s_[y:bottom, x:right]
            found = cv2.goodFeaturesToTrack(image[region], 32, .009, 5, mask=mask[region])
            if found is not None:
                found += (x, y)
                points.append(found)
    if not points or sum(map(len, points)) < 15:
        raise ValueError("몬스터·아바타·UI를 제외한 배경 특징점 부족")
    return np.concatenate(points)


def stationary_points(reference, other, points):
    image, _ = reference
    comparison, mask = other
    if image.shape != comparison.shape:
        raise ValueError("보정 기준 화면의 크기가 바뀜")
    moved, status, _ = cv2.calcOpticalFlowPyrLK(image, comparison, points, None)
    if moved is None or status is None:
        raise ValueError("회전 전 배경 특징점을 추적할 수 없음")
    origin, dest = points.reshape(-1, 2), moved.reshape(-1, 2)
    height, width = image.shape
    stable = (status.ravel() != 0) & (np.linalg.norm(dest - origin, axis=1) <= 1.5)
    index = np.flatnonzero(stable)
    pixels = np.rint(dest[index]).astype(int)
    inside = (pixels[:, 0] >= 0) & (pixels[:, 0] < width) & (pixels[:, 1] >= 0) & (pixels[:, 1] < height)
    index, pixels = index[inside], pixels[inside]
    stable_points = points[index[mask[pixels[:, 1], pixels[:, 0]] != 0]]
    if len(stable_points) < 15:
        raise ValueError(f"회전 전 두 화면에서 유지된 배경 특징점 부족 ({len(stable_points)}/{len(points)})")
    return stable_points


def tracked_points(before, points, after):
    first, _ = before
    second, destination_mask = after
    if first.shape != second.shape:
        raise ValueError("보정 중 화면 크기가 바뀜")
    height, width = first.shape
    moved, found, _ = cv2.calcOpticalFlowPyrLK(first, second, points, None)
    if moved is None or not found.any():
        raise ValueError("프레임 간 특징점 추적 실패")
    source = points[found.ravel() != 0]
    moved = moved[found.ravel() != 0]
    back, returned, _ = cv2.calcOpticalFlowPyrLK(second, first, moved, None)
    if back is None:
        raise ValueError("역방향 특징점 검증 실패")
    valid = (returned.ravel() != 0) & (np.linalg.norm((source - back).reshape(-1, 2), axis=1) < 1.6)
    source, dest = source.reshape(-1, 2)[valid], moved.reshape(-1, 2)[valid]
    pixels = np.rint(dest).astype(np.int32)
    inside = ((pixels[:, 0] >= 0) & (pixels[:, 0] < width) &
              (pixels[:, 1] >= 0) & (pixels[:, 1] < height))
    source, dest, pixels = source[inside], dest[inside], pixels[inside]
    keep = destination_mask[pixels[:, 1], pixels[:, 0]] != 0
    source, dest = source[keep], dest[keep]
    if len(source) < 15:
        raise ValueError("왕복 추적과 도착 영역 검사 후 특징점 부족")

    return source, dest


def measure_pair(before, points, after, pitch, fov):
    source, dest = tracked_points(before, points, after)
    height, width = before[0].shape
    focal = height / (2 * math.tan(math.radians(fov) / 2))
    pitch = math.radians(pitch)

    def bearings(coords):
        x, y = (coords - (width / 2, height / 2)).T / focal
        forward = math.cos(pitch) - y * math.sin(pitch)
        down = math.sin(pitch) + y * math.cos(pitch)
        return np.degrees(np.arctan2(x, forward)), np.degrees(np.arctan2(down, np.hypot(x, forward)))

    yaw1, elevation1 = bearings(source)
    yaw2, elevation2 = bearings(dest)
    angles = yaw1 - yaw2
    elevation_ok = np.abs(elevation1 - elevation2) <= 1.4
    tiles = (source[:, 0] * 5 / width).astype(int) + 5 * (source[:, 1] * 4 / height).astype(int)
    # Cap any cell's vote, without granting an isolated moving feature a full cell's weight.
    weights = 1. / np.maximum(5, np.bincount(tiles)[tiles])

    # One match proposes a yaw-only model. Score every hypothesis by spatially
    # balanced consensus so a moving object in one tile cannot dominate it.
    models = (np.abs(angles[:, None] - angles[None, :]) <= .7) & elevation_ok
    support = np.where(elevation_ok, (models * weights).sum(axis=1), 0.)
    winner = int(np.argmax(support))
    inliers = models[winner]
    count, coverage = int(inliers.sum()), len(set(tiles[inliers]))
    ratio = float(weights[inliers].sum() / weights.sum())
    quality = f"지지점 {count}/{len(source)}, 구역 {coverage}, 가중 지지도 {ratio:.0%}"
    if count < 12 or coverage < 3 or ratio < .30 or np.ptp(source[inliers, 0]) < .14 * width:
        raise ValueError(f"수평 회전 합의 부족 ({quality})")
    angle = float(np.median(angles[inliers]))
    if not .4 <= abs(angle) <= 18:
        raise ValueError(f"측정 범위 초과 또는 회전 없음 ({angle:+.2f}°, {quality})")
    rivals = support[np.abs(angles - angle) > 1.5]
    if rivals.size and rivals.max() > .88 * support[winner]:
        raise ValueError(f"서로 다른 움직임이 비슷한 지지를 받음 ({quality})")
    return Measurement(angle, ratio)


def measure_pass(baselines, samples, name):
    """Keep at most one vote per post-movement frame."""
    references, failures, votes = [], Counter(), []
    prepared_baselines = [prepare(scene) for scene in baselines]
    if len(prepared_baselines) < 2:
        raise ValueError("회전 전 기준 프레임 부족")
    for index, prepared in enumerate(prepared_baselines):
        try:
            points = feature_points(*prepared)
            stable = stationary_points(prepared, prepared_baselines[1 - index], points)
            references.append((prepared, stable))
            LOG.info("%s 기준 배경 특징점 %d/%d", name, len(stable), len(points))
        except ValueError as exc:
            failures[str(exc)] += 1
    for scene in samples:
        if not references:
            break
        try:
            prepare_after = prepare(scene)
        except ValueError as exc:
            failures[str(exc)] += 1
            continue
        accepted = []
        for before, points in references:
            try:
                accepted.append(measure_pair(before, points, prepare_after, *scene.optics))
            except ValueError as exc:
                failures[str(exc)] += 1
        if accepted:
            angles = [value.angle for value in accepted]
            if max(angles) - min(angles) <= 1.0:
                votes.append(Measurement(float(np.median(angles)),
                                         float(np.median([value.confidence for value in accepted]))))
            else:
                failures["기준 프레임별 회전값 불일치"] += 1
    angles = np.array([vote.angle for vote in votes])
    if len(angles):
        median = np.median(angles)
        stable = np.abs(angles - median) <= max(.6, abs(median) * .18)
    else:
        stable = np.zeros(0, dtype=bool)
    count = int(stable.sum())
    if count < 3:
        LOG.warning("%s: valid frames %d/%d, stable %d. %s", name, len(votes), len(samples), count, dict(failures))
        reason = failures.most_common(1)[0][0] if failures else "프레임별 회전값 편차가 큼"
        raise ValueError(f"{name}: 안정 프레임 {count}/{len(samples)} · {reason}")
    angle = float(np.median(angles[stable]))
    confidence = count / len(samples) * float(np.median([v.confidence for v, keep in zip(votes, stable) if keep]))
    LOG.info("%s: yaw %+.2f deg, score %.0f%%, stable %d/%d. Excluded: %s",
             name, angle, confidence * 100, count, len(samples), dict(failures))
    return Measurement(angle, confidence)


def measure_sensitivity(outward, backward, counts):
    measurements, errors = [], []
    for frames, name in ((outward, "+ΔX"), (backward, "−ΔX")):
        try:
            measurements.append(measure_pass(*frames, name))
        except ValueError as exc:
            errors.append(str(exc))
        except cv2.error as exc:
            LOG.exception("%s OpenCV 추적 오류", name)
            errors.append(f"{name}: OpenCV 추적 오류 ({exc.code})")
    if errors:
        raise ValueError(" / ".join(errors))
    first, second = measurements
    values = f"+ΔX {first.angle:+.2f}°, −ΔX {second.angle:+.2f}°"
    confidence = min(first.confidence, second.confidence)
    values += f" · 지지도 {confidence:.0%}"
    if confidence < .25:
        raise ValueError(f"두 방향 중 낮은 쪽의 지지도가 25% 미만 · {values}")
    if first.angle * second.angle >= 0:
        raise ValueError(f"양방향 회전 부호 불일치 · {values}")
    if abs(abs(first.angle) - abs(second.angle)) > .35 * max(abs(first.angle), abs(second.angle)):
        raise ValueError(f"양방향 회전 크기 불일치 · {values}")
    return (first.angle - second.angle) / (2 * counts), confidence, values
