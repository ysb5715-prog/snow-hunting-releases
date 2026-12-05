"""Schedule number-key weapon selection alongside movement."""
import logging
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from queue import Queue, SimpleQueue
from threading import Event, Lock, Thread
from time import sleep

from weapon_scheduler import AttackProgress, WeaponScheduler


class LocalTraceHandler(QueueHandler):
    def prepare(self, record):
        # The consumer lives in the same process and formats these immutable arguments.
        return record


def open_input_log(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    sink = RotatingFileHandler(path, maxBytes=4 * 1024 * 1024, backupCount=2, encoding="utf-8")
    sink.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    queue = SimpleQueue()
    listener = QueueListener(queue, sink)
    logger = logging.Logger("snow-input", logging.INFO)
    logger.addHandler(LocalTraceHandler(queue))
    listener.start()
    return logger.info, listener, sink


class AttackInput:
    def __init__(self, dispatch, active, gate):
        self.dispatch, self.active, self.gate = dispatch, active, gate
        self.held = None

    def press(self, key):
        with self.gate:
            if not self.active():
                return False
            self.dispatch(key, True)
            self.held = key
            return True

    def release(self, key):
        if self.held == key:
            self.dispatch(key, False)
            self.held = None


class WeaponSwap:
    def __init__(self, io, shutdown, popup_pause=None, entry_status=None, trace=None):
        self.io = io
        self.shutdown = shutdown
        self.popup_pause = popup_pause if popup_pause is not None else Event()
        self.entry_status = entry_status
        self.scheduler = WeaponScheduler()
        self.progress = AttackProgress()
        self.trace = trace
        self.gate = Lock()
        self.cancelled = Event()
        self.errors = Queue()
        self.thread = None

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def reset_sequence(self):
        self.progress = AttackProgress()

    def start(self, hwnd, settings):
        if self.running:
            return False
        self.cancelled.clear()
        self.thread = Thread(target=self.run, args=(hwnd, settings, self.progress), name="snow-weapon-swap")
        self.thread.start()
        return True

    def cancel(self, reason=None):
        with self.gate:
            if reason and self.trace and self.running and not self.cancelled.is_set():
                self.trace("weapon pause: %s", reason)
            self.cancelled.set()

    def close(self):
        self.cancel()
        if self.thread:
            self.thread.join()

    def run(self, hwnd, settings, progress):
        def active():
            return (not self.cancelled.is_set() and not self.shutdown.is_set()
                    and not (self.entry_status and self.entry_status[0].visible)
                    and not self.popup_pause.is_set() and self.io.focused(hwnd))

        keyboard = AttackInput(lambda key, down: self.io.key(hwnd, key, down), active, self.gate)
        def switched(event):
            self.trace("weapon switch slot=%d total=%d interval_ms=%.6f actual_ms=%s slot_actual_ms=%s cooldown_ms=%.6f",
                       event["slot"], event["count"], settings.target_interval*1000,
                       event["gap_ms"], event["slot_gap_ms"], settings.cooldown_ms)
        try:
            self.scheduler.run_swap_only(settings.count, keyboard, active, cooldown_ms=settings.cooldown_ms,
                                         progress=progress,
                                         on_switch=switched if self.trace else None)
        except Exception as exc:
            if active() or keyboard.held is not None:
                self.errors.put(str(exc))
        finally:
            while keyboard.held is not None:
                try:
                    keyboard.release(keyboard.held)
                except OSError:
                    sleep(.025)
