"""Persistent model worker; session tickets invalidate in-flight work across stop/restart."""
from collections import Counter
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from queue import Empty
from time import perf_counter

from PIL import Image
from runtime_session import Phase
from tracking import Scene, ResultCadence


@dataclass(frozen=True)
class DetectionPacket:
    images: object
    info: str
    hardware: str
    generation: int
    metrics: object = None


def run(api, stop, enabled, output, options, latest_scene, armed, popup_pause, entry_status,
        capture_health=None, model_ready=None, runtime=None, feed_holder=None, probe=None):
    def publish(images, info, hardware, ticket=None, metrics=None):
        generation = ticket.generation if ticket else runtime.generation if runtime else 0
        if ticket and runtime:
            with runtime.lock:
                if not runtime.current(ticket):
                    runtime.discarded += 1
                    return
        try:
            output.get_nowait()
        except Empty:
            pass
        output.put_nowait(DetectionPacket(images, info, hardware, generation, metrics))

    try:
        api.physical_pixels()
        model = api.Detector(api.ROOT / "runs/v2/weights/best.pt")
        def template_path(name):
            return next((folder / name for folder in (api.ROOT, api.ROOT.parent) if (folder / name).is_file()), None)
        popups = api.PopupDetector(template_path)
        entry = api.EntryDetector(template_path("caved.png"), template_path("portaled.png"))
        if model_ready:
            model_ready.set()
        publish(None, "모델 준비 완료 · 대기 중에는 캡처와 추론을 실행하지 않습니다.", model.hardware)
        previous_publish = None
        last_preview = 0.
        cadence = ResultCadence()
        epoch = None
        owned_feed = feed_holder[0] if feed_holder else None
        with (nullcontext(owned_feed) if owned_feed else api.CaptureFeed(enabled, latest_scene, capture_health, runtime)) as feed, ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="screen-guard") as checks:
            if feed_holder is not None:
                feed_holder[0] = feed

            def valid(ticket):
                return not stop.is_set() and (runtime is None or
                                              (runtime.current(ticket) and runtime.phase != Phase.RECOVERY))

            def inspect_entry(frame, captured, ticket):
                reason = entry.detect(frame)
                if runtime:
                    with runtime.lock:
                        if valid(ticket):
                            entry_status[0] = entry_status[0].observe(reason, captured)
                elif valid(ticket):
                    entry_status[0] = entry_status[0].observe(reason, captured)
                return reason

            def inspect_popup(raw, ticket):
                popup = popups.detect(raw.frame)
                if runtime:
                    with runtime.lock:
                        if not valid(ticket):
                            return None
                        popup_pause.set() if popup else popup_pause.clear()
                elif valid(ticket):
                    popup_pause.set() if popup else popup_pause.clear()
                if popup and valid(ticket):
                    previous = latest_scene[0]
                    if not previous or not previous.popup:
                        feed.commit(replace(raw, frame=None, inference_pending=True))
                return popup

            while not stop.is_set():
                if probe and probe[0].is_set() and (runtime is None or runtime.phase == Phase.IDLE):
                    probe[0].clear()
                    try:
                        model.predict(Image.new("RGB", (960, 640), "gray"), .4, 640)
                        print("BUNDLE_INFERENCE_OK", model.hardware, flush=True)
                    except Exception as exc:
                        probe[2].append(str(exc))
                    finally:
                        probe[1].set()
                if not enabled.wait(.1):
                    continue
                if stop.is_set():
                    break
                ticket = runtime.ticket() if runtime else None
                raw = feed.take()
                if raw is None or not valid(ticket) or (runtime and raw.generation != ticket.generation):
                    continue
                current_epoch = (raw.generation, feed.barrier)
                if epoch != current_epoch:
                    previous_publish, cadence, epoch = None, ResultCadence(), current_epoch
                frame, captured = raw.frame, raw.captured
                if frame is None:
                    publish(None, raw.capture_status, model.hardware, ticket)
                    continue
                thresholds, size, anchor = options[0]
                if runtime and ticket.kind in ("anchor", "reference", "equipment", "pitch"):
                    feet, _ = anchor.locate(frame) if anchor else (None, "")
                    origin = api.ground(feet, frame.size, anchor.pitch, anchor.fov) if feet else None
                    endpoint = api.forward_endpoint(origin, frame.size, anchor.pitch, anchor.fov) if origin else None
                    scene = replace(raw, anchor_valid=origin is not None, feet=feet,
                                    optics=(anchor.pitch, anchor.fov) if anchor else ())
                    if feed.commit(scene):
                        message = "무기 검사 · 캡처 재사용 · YOLO·자동 입력 없음" if ticket.kind == "equipment" else "보정 화면 · 캡처만 실행 중"
                        publish((frame, (feet, endpoint, []) if feet else None), message, model.hardware, ticket)
                    continue
                hazards_checked = ticket.kind in ("hunt", "sensitivity") if runtime else armed.is_set()
                entry_check = popup_check = None
                if entry_status[0].visible:
                    reason = inspect_entry(frame, captured, ticket)
                    if reason:
                        if feed.commit(raw):
                            publish((frame, None), reason, model.hardware, ticket)
                        continue
                elif hazards_checked and (entry.cave is not None or entry.portal is not None):
                    entry_check = checks.submit(inspect_entry, frame, captured, ticket)
                if hazards_checked or popup_pause.is_set():
                    popup_check = checks.submit(inspect_popup, raw, ticket)
                confidence = min(min(thresholds), api.HAZARD_CONFIDENCE) if hazards_checked else min(thresholds)
                if runtime and not runtime.begin_inference(ticket):
                    continue
                infer_begin = perf_counter()
                try:
                    result = model.predict(frame, confidence, size)
                except (RuntimeError, OSError) as exc:
                    if entry_check:
                        entry_check.result()
                    if popup_check:
                        popup_check.result()
                    if valid(ticket):
                        feed.commit(replace(raw, frame=None, inference_pending=True))
                        publish(None, f"추론 실패 · {type(exc).__name__}", model.hardware, ticket)
                    stop.wait(.25)
                    continue
                finally:
                    if runtime:
                        runtime.finish_inference()
                inference_ms = (perf_counter() - infer_begin) * 1000
                popup = popup_check.result() if popup_check else None
                reason = entry_check.result() if entry_check else None
                if not valid(ticket):
                    if runtime:
                        runtime.discarded += 1
                    continue
                if reason:
                    if feed.commit(raw):
                        publish((frame, None), reason, model.hardware, ticket)
                    continue
                post_start = perf_counter()
                overlay, counts, pose, monsters, anchor_valid, hazards, monster_boxes, feet = api.analyze(frame, result, thresholds, anchor)
                obstructed = hazards_checked and not popup and api.view_obstructed(frame)
                published_at = perf_counter()
                elapsed = published_at - captured
                interval = published_at - previous_publish if previous_publish is not None else None
                previous_publish = published_at
                scene = Scene(captured, raw.hwnd, monsters, anchor_valid, hazards, frame,
                              (anchor.pitch, anchor.fov) if anchor else (), hazards_checked,
                              monster_boxes, feet, obstructed, popup=popup, processing_time=elapsed,
                              publish_interval=interval, control_age=cadence.deadline_age(elapsed, interval),
                              capture_seconds=raw.capture_seconds, generation=raw.generation)
                if not feed.commit(scene):
                    continue
                info = f"{frame.width} × {frame.height} · 입력 크기 {size} · 위치 {pose}"
                info += "\n" + " · ".join(f"{name} {counts[i]}" for i, name in enumerate(api.CLASS_NAMES))
                metrics = dict(inference=inference_ms, fps=1/interval if interval else 0,
                               capture=raw.capture_seconds*1000, latency=elapsed*1000,
                               post=(published_at-post_start)*1000, counts=tuple(counts[i] for i in range(5)))
                if enabled.is_set() and published_at - last_preview >= .08:
                    last_preview = published_at
                    publish((frame, overlay), info, model.hardware, ticket, metrics)
    except Exception as exc:
        latest_scene[0] = None
        publish(None, f"오류 · {exc}", "중지 후 프로그램을 재실행하세요.")
