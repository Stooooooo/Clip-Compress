"""Per-frame preview cache and prioritized workers. The Tk thread owns the queue."""

from dataclasses import dataclass, field
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from threading import Thread
import zlib

from media import CODECS, PRESETS, Cancelled, Job, Preview, Settings


CACHE_LIMIT = 600_000_000


@dataclass
class FrameCache:
    media: object
    at: float
    folder: TemporaryDirectory
    entries: dict = field(default_factory=dict)
    originals: dict = field(default_factory=dict)
    completed: set = field(default_factory=set)
    failed: dict = field(default_factory=dict)
    bytes: int = 0


@dataclass
class Running:
    job: Job
    cache: FrameCache
    key: tuple


def store_bitmap(source, target):
    target.write_bytes(zlib.compress(source.read_bytes(), 1))
    return target


class PreviewQueue:
    def __init__(self, base, engine, events):
        self.base, self.engine, self.events = Path(base), engine, events
        self.frame = None
        self.running = {}
        self.number = 0
        self.paused = True

    def set_frame(self, media, seconds):
        if self.frame and self.frame.media is media and self.frame.at == seconds:
            return self.frame
        old = self.frame
        self.pause()
        self.frame = FrameCache(media, seconds, TemporaryDirectory(prefix='frame-', dir=self.base))
        if old is not None:
            self.release(old)
        return self.frame

    def release(self, cache):
        if cache is not self.frame and not any(run.cache is cache for run in self.running.values()):
            cache.folder.cleanup()

    def pause(self):
        self.paused = True
        for run in self.running.values():
            run.job.cancel()

    def dispose(self):
        self.pause()
        if self.frame is not None:
            old, self.frame = self.frame, None
            self.release(old)

    @staticmethod
    def choices(settings, rate):
        qualities = sorted(range(len(PRESETS)), key=lambda quality: abs(quality-settings.quality))
        return [(Settings(settings.codec, quality, settings.resolution), rate) for quality in qualities]

    def cancel_other_choices(self, choices):
        for run in self.running.values():
            if run.cache is self.frame and run.key not in choices:
                run.job.cancel()

    def gpu_proven(self, key):
        nvenc = CODECS[key[0].codec].nvenc
        return nvenc in self.engine.hardware_ready and nvenc not in self.engine.hardware_failed

    def pump(self, choices, priority, requested_capacity):
        cache = self.frame
        if cache is None or self.paused or not choices:
            return
        capacity = requested_capacity if self.engine.hardware_ready - self.engine.hardware_failed else 1
        live = [run for run in self.running.values() if not run.job.cancelled.is_set()]
        live.sort(key=lambda run: run.key != priority)
        for run in reversed(live[capacity:]):
            run.job.cancel()
        in_flight = {run.key for run in self.running.values() if run.cache is cache}
        needed = (priority is not None and priority not in cache.entries and priority not in cache.failed
                  and priority not in in_flight)
        if needed and len(self.running) >= capacity:
            if not any(run.job.cancelled.is_set() for run in self.running.values()):
                lower = next((run for run in reversed(live) if run.key != priority), None)
                if lower:
                    lower.job.cancel()
            return
        for key in choices:
            if len(self.running) >= capacity:
                break
            if key in in_flight or key in cache.failed:
                continue
            if key in cache.completed and (key != priority or key in cache.entries):
                continue
            if not self.gpu_proven(key):
                software = next((run for run in self.running.values() if not self.gpu_proven(run.key)), None)
                if software is not None:
                    if key == priority:
                        software.job.cancel()
                        return
                    continue
            self.launch(cache, key)
            in_flight.add(key)

    def launch(self, cache, key):
        self.number += 1
        identifier = self.number
        settings, rate = key
        job = Job(background=True)
        self.running[identifier] = Running(job, cache, key)
        shared = cache.originals.get(rate)

        def encode():
            target = Path(cache.folder.name) / f'preview-{identifier}'
            payload = None
            error = None
            try:
                with TemporaryDirectory(prefix='encoding-', dir=cache.folder.name) as raw:
                    result = self.engine.preview(job, cache.media, settings, rate, cache.at, Path(raw),
                                                 lambda _: None, shared)
                    job.check()
                    target.mkdir()
                    after = store_bitmap(result.after, target / 'encoded.zbm')
                    before = shared or store_bitmap(result.before, target / 'original.zbm')
                    job.check()
                    payload = Preview(before, after, result.bitrate)
            except Cancelled:
                pass
            except Exception as exc:
                error = str(exc)
            if payload is None:
                rmtree(target, ignore_errors=True)
            self.events.put(('queued-preview', (identifier, payload, error)))

        Thread(target=encode, daemon=True).start()

    def finish(self, identifier, preview, error, priority):
        run = self.running.pop(identifier)
        cache = run.cache
        if cache is not self.frame:
            self.release(cache)
            return None
        if preview is None:
            if run.job.cancelled.is_set():
                return None
            if error is not None:
                cache.failed[run.key] = error
            return run.key
        _, rate = run.key
        original = cache.originals.setdefault(rate, preview.before)
        if original != preview.before:
            preview.before.unlink(missing_ok=True)
        cache.entries[run.key] = Preview(original, preview.after, preview.bitrate)
        cache.completed.add(run.key)
        cache.bytes += preview.after.stat().st_size
        while cache.bytes > CACHE_LIMIT and len(cache.entries) > 1:
            key = next((candidate for candidate in cache.entries if candidate not in (run.key, priority)), None)
            if key is None:
                break
            evicted = cache.entries.pop(key).after
            cache.bytes -= evicted.stat().st_size
            evicted.unlink(missing_ok=True)
        return run.key
