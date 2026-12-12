"""FFmpeg operations shared by the preview and the export."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import tarfile
from threading import Event, Lock


class MediaError(Exception):
    pass


class Cancelled(Exception):
    pass


BUNDLED_TOOLS = 'ffmpeg-162ad61486.tar.xz'
_bundle_lock = Lock()


def bundled_binary(archive, name):
    cache_base = Path(os.getenv('LOCALAPPDATA') or tempfile.gettempdir())
    cache = cache_base / 'Clip Compress' / 'ffmpeg-162ad61486'
    files = ('ffmpeg.exe', 'ffprobe.exe')
    with _bundle_lock:
        if not all((cache / filename).is_file() for filename in files):
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=cache.parent) as stage:
                    with tarfile.open(archive, 'r|xz') as compressed:
                        for member in compressed:
                            if member.name in files and member.isfile():
                                with compressed.extractfile(member) as source, (Path(stage) / member.name).open('wb') as dest:
                                    shutil.copyfileobj(source, dest)
                    if not all((Path(stage) / filename).is_file() for filename in files):
                        raise MediaError('The FFmpeg bundle is incomplete. Get a fresh copy of Clip Compress.')
                    cache.mkdir(exist_ok=True)
                    for filename in files:
                        target = cache / filename
                        if not target.is_file():
                            try:
                                (Path(stage) / filename).rename(target)
                            except FileExistsError:
                                pass
            except (OSError, tarfile.TarError) as error:
                raise MediaError(f'Could not unpack the bundled FFmpeg tools. {error}') from error
    return str(cache / f'{name}.exe')


def binary(name):
    app_folder = Path(sys.executable).parent
    resources = Path(getattr(sys, '_MEIPASS', app_folder))
    for folder in dict.fromkeys((resources, app_folder)):
        archive = folder / BUNDLED_TOOLS
        if archive.is_file():
            return bundled_binary(archive, name)
    roots = (Path(sys.executable).parent, Path(r'C:\Program Files\ffmpeg\bin'))
    for root in roots:
        candidate = root / (name + '.exe')
        if candidate.is_file():
            return str(candidate)
    path = shutil.which(name)
    if path:
        return path
    raise MediaError('FFmpeg was not found. Put ffmpeg.exe and ffprobe.exe beside Clip Compress, or add FFmpeg to PATH.')


class Job:
    def __init__(self, background=False):
        self.cancelled = Event()
        self.lock = Lock()
        self.process = None
        self.flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        if background:
            self.flags |= getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def run(self, tool, args, progress=None):
        self.check()
        command = [binary(tool), *map(str, args)]
        with tempfile.TemporaryFile() as errors:
            with self.lock:
                self.check()
                self.process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=errors, creationflags=self.flags,
                )
            process = self.process
            try:
                if progress is None:
                    output, _ = process.communicate()
                else:
                    output = b''
                    with process.stdout:
                        for line in process.stdout:
                            key, _, value = line.decode('utf-8', 'replace').strip().partition('=')
                            if key == 'out_time_us' and value.lstrip('-').isdigit():
                                progress(int(value) / 1_000_000)
                    process.wait()
            finally:
                with self.lock:
                    self.process = None
            self.check()
            if process.returncode:
                errors.seek(max(0, errors.tell() - 4500))
                detail = errors.read().decode('utf-8', 'replace').strip()
                raise MediaError(detail or f'{tool} exited with code {process.returncode}.')
        return output


def fraction(value):
    try:
        result = Fraction(str(value).replace(':', '/'))
        return result if result > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def first_positive(*values):
    return next((parsed for value in values if (parsed := fraction(value))), None)


@dataclass(frozen=True)
class Media:
    path: Path
    stream: int
    width: int
    height: int
    display_width: int
    display_height: int
    fps: Fraction | None
    duration: float
    bytes: int
    codec: str
    audio_tracks: int
    hdr: bool
    rotation: float


def probe(job, path):
    raw = job.run('ffprobe', ['-v', 'error', '-show_streams', '-show_format', '-of', 'json', path])
    info = json.loads(raw)
    streams = info.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'
                  and not s.get('disposition', {}).get('attached_pic')
                  and s.get('width') and s.get('height')), None)
    if video is None:
        raise MediaError('This file has no video stream.')
    width, height = video['width'], video['height']
    sar = fraction(video.get('sample_aspect_ratio')) or Fraction(1)
    display_width, display_height = max(1, round(width * sar)), height
    rotation = float(next((side['rotation'] for side in video.get('side_data_list', [])
                           if 'rotation' in side), video.get('tags', {}).get('rotate', 0)))
    if round(rotation / 90) % 2:
        width, height = height, width
        display_width, display_height = display_height, display_width
    count = first_positive(video.get('nb_frames'))
    video_duration = first_positive(video.get('duration'))
    measured = count / video_duration if count and video_duration else None
    fps = first_positive(video.get('avg_frame_rate'), measured, video.get('r_frame_rate'))
    duration = float(video_duration or first_positive(info.get('format', {}).get('duration')) or 0)
    return Media(path, video['index'], width, height, display_width, display_height, fps,
                 duration, path.stat().st_size, video.get('codec_name', 'video').upper(),
                 sum(s.get('codec_type') == 'audio' for s in streams),
                 video.get('color_transfer') in ('smpte2084', 'arib-std-b67'), rotation)


def available_rate(source, target):
    if source and source >= target:
        return Fraction(target)
    # Allow the familiar fractional rates, while the actual export stays below the source rate.
    fractional = Fraction(target * 1000, 1001)
    if source and source >= fractional - Fraction(1, 200):
        return fractional if source >= fractional else Fraction(source * 10000 // 1, 10000)
    return None


EXPORT_FRAME_RATES = (15, 30, 60, 120)
COMMON_FRAME_RATES = (1, 2, 5, 10, 12, 15, 20, 24, 25, 30, 40, 48, 50, 60, 72, 75, 90, 100,
                      120, 144, 165, 180, 200, 240, 300, 360, 480, 600, 960, 1000)


def common_frame_rate(rate):
    return min(COMMON_FRAME_RATES, key=lambda common: (abs(common-rate), -common)) if rate else None


def frame_rate_options(source):
    rates = {target: rate for target in EXPORT_FRAME_RATES if (rate := available_rate(source, target))}
    common = common_frame_rate(source)
    original = common if common in EXPORT_FRAME_RATES else None
    rates[original] = None  # The Original option always keeps the source cadence.
    return rates, original


def rate_label(rate):
    return str(common_frame_rate(rate) or 'Unknown')


def reported_rate_label(rate):
    return (f'{float(rate):.6f}'.rstrip('0').rstrip('.') or '0') if rate else 'Unknown'


def ff_rate(rate):
    return f'{rate.numerator}/{rate.denominator}'


def clock(seconds):
    tenths = int(max(0, seconds) * 10 + .5)
    minutes, remainder = divmod(tenths, 600)
    hours, minutes = divmod(minutes, 60)
    prefix = f'{hours}:' if hours else ''
    return f'{prefix}{minutes:02d}:{remainder / 10:04.1f}'


@dataclass(frozen=True)
class Preset:
    label: str
    tip: str
    h264: tuple
    hevc: tuple
    av1: tuple


PRESETS = (
    Preset('Very high', 'Keeps the most fine detail in fast motion. This is the largest of the seven presets.',
           (15, 1.75), (16, 1.75), (17, 1.78)),
    Preset('High', 'Keeps more fine texture in motion, such as particles and foliage.',
           (17, 1.43), (18, 1.43), (19, 1.43)),
    Preset('Detailed', 'Trims less visible detail while keeping extra bitrate for fast movement.',
           (18, 1.20), (20, 1.2), (21, 1.20)),
    Preset('Balanced', 'Reduces detail that is harder to see at normal speed. Fast camera pans or fine textures may look a little softer.',
           (20, 1.0), (22, 1.0), (23, 1.0)),
    Preset('Compact', 'Cuts the bitrate further. Busy textures and moving edges can look smoother.',
           (23, .79), (25, .79), (26, .79)),
    Preset('Small', 'Uses fewer bits in busy scenes. Fine textures, gradients, and particles can visibly soften.',
           (26, .61), (28, .61), (29, .61)),
    Preset('Smallest', 'Uses the lowest bitrate. Expect some loss of detail and visible artifacts in fast or noisy scenes.',
           (30, .44), (32, .44), (33, .44)),
)

DEFAULT_QUALITY = 3
RESOLUTIONS = {720: '720p', 1080: '1080p', 1440: '2K', 2160: '4K'}
LOW_RESOLUTIONS = {360: '360p', 480: '480p'}
WIDE_WIDTHS = {360: 860, 480: 1148, 720: 1720, 1080: 2560, 1440: 3440, 2160: 5120}


@dataclass(frozen=True)
class Codec:
    nvenc: str
    cpu: str
    source_names: tuple
    target: float
    tip: str


CODECS = {
    'H.264': Codec('h264_nvenc', 'libx264', ('H264', 'AVC'), 12,
                   'Works in the widest range of apps and devices. Uses more space at similar quality.'),
    'H.265': Codec('hevc_nvenc', 'libx265', ('HEVC', 'H265'), 8.6,
                   'HEVC uses less space than H.264 at similar quality. Playback requires HEVC support.'),
    'AV1': Codec('av1_nvenc', 'libsvtav1', ('AV1',), 7.2,
                 'Prioritizes smaller files at similar quality. Playback requires an AV1-capable player.'),
}


@dataclass(frozen=True)
class Settings:
    codec: str
    quality: int
    resolution: int | None


def even_size(width, height):
    return max(2, round(width / 2) * 2), max(2, round(height / 2) * 2)


def resolution_size(media, resolution):
    width, height = media.display_width, media.display_height
    if resolution is None:
        return even_size(width, height)
    aspect = max(width, height) / min(width, height)
    long_edge = WIDE_WIDTHS[resolution] if 2.25 <= aspect <= 2.55 else resolution * aspect
    return even_size(long_edge, resolution) if width >= height else even_size(resolution, long_edge)


def resolution_options(media, include_lower=False):
    result = {}
    original = resolution_size(media, None)
    levels = {**LOW_RESOLUTIONS, **RESOLUTIONS} if include_lower else RESOLUTIONS
    for level in levels:
        dimensions = resolution_size(media, level)
        if all(desired <= source for desired, source in zip(dimensions, original)):
            result[level] = dimensions
    if original not in result.values():
        result[None] = original
    return result


def shape(media, settings):
    return resolution_size(media, settings.resolution)


def quality_parameters(media, settings, rate):
    width, height = shape(media, settings)
    fps = float(rate or media.fps or 30)
    preset = PRESETS[settings.quality]
    quality, multiplier = {'H.264': preset.h264, 'H.265': preset.hevc, 'AV1': preset.av1}[settings.codec]
    limit = CODECS[settings.codec].target * multiplier * (width*height / 2_764_800)**.75 * (fps/60)**.62
    return quality, max(.2, limit)


def estimated_size(media, settings, rate, sample_mbps=None):
    if not media.duration:
        return None
    _, limit = quality_parameters(media, settings, rate)
    audio = .256 * media.audio_tracks
    if sample_mbps is not None:
        average = min(limit, sample_mbps)
        return (average + audio) * media.duration / 8
    return tuple((limit * fraction + audio) * media.duration / 8 for fraction in (.6, 1.03))


def ranked_size_choices(media, resolutions, rates):
    if not media.duration:
        return []
    choices = []
    for codec in CODECS:
        for resolution in resolutions:
            for quality in range(len(PRESETS)):
                settings = Settings(codec, quality, resolution)
                for rate_key, rate in rates.items():
                    low, high = estimated_size(media, settings, rate)
                    choices.append(((low + high) / 2, settings, rate_key))
    return sorted(choices, key=lambda choice: choice[0], reverse=True)


def tone_map(media):
    if not media.hdr:
        return []
    return ['zscale=t=linear:npl=100', 'format=gbrpf32le', 'tonemap=hable:desat=2',
            'zscale=p=bt709:t=bt709:m=bt709:r=tv']


def scale_filters(media, settings, accelerated=False):
    width, height = shape(media, settings)
    factor = min(1, width / media.display_width, height / media.display_height)
    inner_w = max(2, round(media.display_width * factor / 2) * 2)
    inner_h = max(2, round(media.display_height * factor / 2) * 2)
    if accelerated:
        resize = [f'scale_cuda={inner_w}:{inner_h}:format=nv12:interp_algo=lanczos', 'hwdownload', 'format=nv12']
    else:
        resize = tone_map(media) + [f'scale={inner_w}:{inner_h}:flags=lanczos']
    return resize + [f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2', 'setsar=1', 'format=yuv420p']


def encoder_options(media, settings, rate, hardware, software_av1):
    fps = float(rate or media.fps or 30)
    codec = CODECS[settings.codec]
    quality, rate_limit = quality_parameters(media, settings, rate)
    args = ['-g', max(1, round(fps * 4)), '-pix_fmt', 'yuv420p',
            '-maxrate', f'{rate_limit:.3f}M', '-bufsize', f'{rate_limit * 2:.3f}M']
    if hardware:
        args += ['-c:v', codec.nvenc, '-preset', 'p5',
                 '-tune', 'hq', '-rc', 'vbr', '-cq', quality, '-b:v', 0,
                 '-rc-lookahead', 20, '-spatial-aq', 1, '-temporal-aq', 1, '-multipass', 'qres']
    elif settings.codec == 'AV1':
        args += ['-c:v', software_av1, '-crf', quality]
        if software_av1 == 'libsvtav1':
            args += ['-b:v', 0, '-preset', 8]
        else:
            args += ['-b:v', f'{rate_limit*.8:.3f}M', '-cpu-used', 6, '-row-mt', 1]
    else:
        args += ['-c:v', codec.cpu, '-preset', 'fast', '-crf', quality]
    if settings.codec == 'H.265':
        args += ['-tag:v', 'hvc1']
    if media.hdr:
        args += ['-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv']
    return args


@dataclass(frozen=True)
class Preview:
    before: Path
    after: Path
    bitrate: float


@dataclass(frozen=True)
class ScrubProxy:
    path: Path
    width: int
    height: int
    cadence: Fraction

    @classmethod
    def create(cls, media, path):
        factor = min(1., 352/media.display_width, 224/media.display_height)
        width = max(4, round(media.display_width * factor / 4) * 4)
        height = max(2, round(media.display_height * factor / 2) * 2)
        cadence = Fraction(min(8., 720/max(1., media.duration))).limit_denominator(10000)
        return cls(path, width, height, cadence)

    def read(self, seconds):
        # A preceding cache frame is available without waiting for a seek or loading the whole proxy.
        index = max(0, int(seconds*self.cadence))
        frame_bytes = self.width*self.height*3
        try:
            with self.path.open('rb') as data:
                data.seek(index*frame_bytes)
                pixels = data.read(frame_bytes)
        except OSError:
            return None
        return (index, pixels) if len(pixels) == frame_bytes else None


def busy_samples(job, path, width, height, cadence, start):
    frame_bytes = width * height
    previous = None
    scores = []
    with path.open('rb') as raw:
        while len(frame := raw.read(frame_bytes)) == frame_bytes:
            job.check()
            horizontal = sum(abs(left-right) for left, right in zip(frame, frame[1:]))
            vertical = sum(abs(top-bottom) for top, bottom in zip(frame, frame[width:]))
            texture = (horizontal+vertical) / (2*frame_bytes)
            motion = 0.
            if previous is not None:
                # Ignore a uniform change in brightness, such as a fade or flash.
                shift = round((sum(frame)-sum(previous)) / frame_bytes)
                motion = sum(abs(a-b-shift) for a, b in zip(frame, previous)) / frame_bytes
            scores.append((motion, texture))
            previous = frame
    if not scores:
        return []
    if len(scores) < 7:
        return [(0., start+(len(scores)-1)/(2*cadence))]
    candidates = []
    for index in range(3, len(scores)-3):
        neighbours = scores[index-3:index+4]
        # A median across more than a second avoids ranking hard cuts or one-frame flashes first.
        motion = median(item[0] for item in neighbours)
        texture = median(item[1] for item in neighbours)
        score = motion * (8+texture) + .4 * texture
        # Prefer a nearby actual motion frame over the instant of a cut inside that window.
        if scores[index][0] > max(18, motion*2.7):
            score *= .6
        candidates.append((score, start+index/cadence))
    return candidates


class Engine:
    def __init__(self):
        self.encoders = None
        self.hardware_failed = set()
        self.hardware_ready = set()

    @staticmethod
    def can_decode_on_gpu(media):
        return (not media.hdr and media.rotation % 360 == 0 and media.codec in ('H264', 'HEVC', 'AV1') and
                (media.width, media.height) == (media.display_width, media.display_height))

    @staticmethod
    def cuda_input():
        return ['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda', '-noautorotate']

    def encode(self, job, media, settings, run, temporary_paths, status, use_gpu_scaling=False):
        if self.encoders is None:
            self.encoders = job.run('ffmpeg', ['-hide_banner', '-encoders']).decode('utf-8', 'replace')
        nvenc = CODECS[settings.codec].nvenc
        hardware = nvenc in self.encoders and nvenc not in self.hardware_failed
        software_av1 = 'libsvtav1' if 'libsvtav1' in self.encoders else 'libaom-av1'
        if hardware and use_gpu_scaling and self.can_decode_on_gpu(media):
            try:
                result = run(True, software_av1, True)
                self.hardware_ready.add(nvenc)
                return result
            except MediaError:
                job.check()
                for path in temporary_paths:
                    path.unlink(missing_ok=True)
        try:
            result = run(hardware, software_av1, False)
            if hardware:
                self.hardware_ready.add(nvenc)
            return result
        except MediaError as error:
            if not hardware or not any(word in str(error).lower() for word in ('nvenc', 'nvidia', 'cuda')):
                raise
            job.check()
            self.hardware_failed.add(nvenc)
            for path in temporary_paths:
                path.unlink(missing_ok=True)
            status('NVIDIA encoding unavailable for this file. Trying CPU encoding…')
            return run(False, software_av1, False)

    def still(self, job, media, timestamp, out):
        filters = tone_map(media) + [f'scale={media.display_width}:{media.display_height}', 'setsar=1']

        def decode(gpu):
            decode_args = self.cuda_input() if gpu else []
            transform = ['hwdownload', 'format=nv12', 'setsar=1'] if gpu else filters
            job.run('ffmpeg', ['-hide_banner', '-nostdin', '-v', 'error', '-y', '-ss', f'{timestamp:.5f}',
                              '-threads', 2, *decode_args, '-i', media.path, '-map', f'0:{media.stream}',
                              '-vf', ','.join(transform), '-frames:v', 1, '-pix_fmt', 'bgr24', '-threads', 1, '-update', 1, out])

        if self.can_decode_on_gpu(media):
            try:
                decode(True)
            except MediaError:
                decode(False)
        else:
            decode(False)
        if not out.is_file():
            raise MediaError('No frame was available at this position.')
        return out

    def create_scrub_proxy(self, job, media, proxy):
        def decode(gpu):
            if gpu:
                resize = [f'scale_cuda={proxy.width}:{proxy.height}:format=nv12:interp_algo=bilinear',
                          'hwdownload', 'format=nv12']
            else:
                resize = tone_map(media) + [f'scale={proxy.width}:{proxy.height}:flags=area']
            filters = [f'fps={ff_rate(proxy.cadence)}:start_time=0', *resize, 'format=bgr24']
            job.run('ffmpeg', ['-hide_banner', '-nostdin', '-v', 'error', '-y', '-threads', 2,
                              *(self.cuda_input() if gpu else []), '-i', media.path, '-map', f'0:{media.stream}',
                              '-an', '-filter_threads', 2, '-vf', ','.join(filters), '-threads:v', 1,
                              '-flush_packets', 1, '-f', 'rawvideo', proxy.path])

        if self.can_decode_on_gpu(media):
            try:
                decode(True)
                return
            except MediaError:
                proxy.path.unlink(missing_ok=True)
        decode(False)

    def find_busy_frames(self, job, media, progress):
        if not media.duration:
            raise MediaError('This video has no known duration to scan.')
        width, height, cadence = 128, 72, 5
        if media.duration <= 360:
            ranges = [(0., media.duration)]
        else:
            length = min(3., media.duration)
            ranges = [((media.duration-length)*index/13, length) for index in range(14)]
        accelerated = (media.codec in ('H264', 'HEVC', 'AV1') and not media.hdr and media.rotation % 360 == 0)
        scores = []
        with tempfile.TemporaryDirectory(prefix='clip-motion-') as folder:
            output = Path(folder) / 'motion.gray'
            for index, (start, length) in enumerate(ranges):
                job.check()

                def report(seconds):
                    progress((index + min(1., max(0., seconds/length))) / len(ranges))

                def decode(gpu):
                    hardware = ['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda', '-noautorotate'] if gpu else []
                    resize = (f'scale_cuda={width}:{height}:format=nv12:interp_algo=bilinear,hwdownload,format=nv12'
                              if gpu else f'scale={width}:{height}:flags=area')
                    filters = f'fps={cadence}:start_time=0,{resize},format=gray'
                    job.run('ffmpeg', ['-hide_banner', '-nostdin', '-v', 'error', '-y', '-threads', 4,
                                      *hardware, '-ss', f'{start:.5f}', '-t', f'{length:.5f}', '-i', media.path,
                                      '-map', f'0:{media.stream}', '-an', '-filter_threads', 3,
                                      '-vf', filters, '-pix_fmt', 'gray', '-threads:v', 1,
                                      '-progress', 'pipe:1', '-stats_period', '0.5', '-f', 'rawvideo', output], report)

                try:
                    decode(accelerated)
                except MediaError:
                    if not accelerated:
                        raise
                    accelerated = False
                    decode(False)
                scores.extend(busy_samples(job, output, width, height, cadence, start))
        midpoint = media.duration / 2
        if not scores:
            return (midpoint,)
        scores.sort(key=lambda row: (row[0], -abs(midpoint-row[1])), reverse=True)
        separation = min(15., media.duration/6)
        last_frame = max(0., media.duration-.12)
        timestamps = []
        for score, timestamp in scores:
            if timestamps and score <= 0:
                break
            timestamp = min(timestamp, last_frame)
            if all(abs(timestamp-other) >= separation for other in timestamps):
                timestamps.append(timestamp)
        return tuple(timestamps)

    def preview(self, job, media, settings, rate, timestamp, folder, status, shared_original=None):
        before, sample, after = (folder / name for name in ('original.bmp', 'sample.mp4', 'encoded.bmp'))
        capture_original = shared_original is None
        cadence = rate or media.fps
        seek = max(0, timestamp - 1.5) if cadence else timestamp
        length = min(3.2, media.duration - seek) if media.duration else 3.2
        index = min(round((timestamp - seek) * float(cadence)), max(0, int(length * float(cadence)) - 2)) if cadence else 0
        time_filters = [f'fps={ff_rate(cadence)}:start_time=0'] if cadence else []
        timing = ','.join(['setpts=PTS-STARTPTS', *time_filters])
        if not capture_original:
            before = shared_original

        def encode(hardware, software, _accelerated):
            scaling = ','.join(scale_filters(media, settings))
            if capture_original:
                still_filters = [f'select=eq(n\\,{index})']
                still_filters += tone_map(media) + [f'scale={media.display_width}:{media.display_height}']
                still_filters += ['setsar=1']
                graph = (f'[0:{media.stream}]{timing},split=2[original][encode];'
                         f'[original]{",".join(still_filters)}[before];[encode]{scaling}[output]')
                original_args = ['-map', '[before]', '-frames:v', 1, '-pix_fmt', 'bgr24', '-threads', 1, '-update', 1, before]
            else:
                graph = f'[0:{media.stream}]{timing},{scaling}[output]'
                original_args = []
            job.run('ffmpeg', ['-hide_banner', '-nostdin', '-v', 'error', '-y', '-ss', f'{seek:.5f}',
                              '-t', f'{max(.12, length):.5f}', '-threads', 2, '-i', media.path,
                              '-filter_complex_threads', 3, '-filter_complex', graph,
                              *original_args,
                              '-map', '[output]', '-an', '-threads:v', 4,
                              *encoder_options(media, settings, cadence, hardware, software), sample])

        self.encode(job, media, settings, encode, (before, sample) if capture_original else (sample,), status)
        actual = probe(job, sample)
        bitrate = sample.stat().st_size * 8 / (1e6 * max(.05, actual.duration or length))
        job.run('ffmpeg', ['-hide_banner', '-nostdin', '-v', 'error', '-y', '-threads', 4, '-i', sample,
                          '-vf', f'select=eq(n\\,{index})', '-frames:v', 1, '-pix_fmt', 'bgr24',
                          '-threads', 1, '-update', 1, after])
        if not before.is_file() or not after.is_file():
            raise MediaError('There are not enough frames at this position. Try an earlier frame.')
        sample.unlink()
        return Preview(before, after, bitrate)

    def export(self, job, media, settings, rate, folder, progress, status, *, fps_label=None):
        with tempfile.TemporaryDirectory(prefix='.clip-compress-', dir=folder) as directory:
            path = Path(directory) / 'video.mp4'

            def encode(hardware, software, accelerated):
                filters = scale_filters(media, settings, accelerated)
                if rate:
                    filters.append(f'fps={ff_rate(rate)}:start_time=0')
                graph = f'[0:{media.stream}]{",".join(filters)}[video]'
                decode = ['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda', '-noautorotate'] if accelerated else []
                args = ['-hide_banner', '-nostdin', '-v', 'error', '-n', '-threads', 4,
                        *decode, '-i', media.path, '-filter_complex_threads', 4, '-filter_complex', graph,
                        '-progress', 'pipe:1', '-stats_period', '0.4',
                        '-map', '[video]', '-map', '0:a?', '-map_chapters', '-1',
                        '-map_metadata', '-1', '-fps_mode', 'passthrough',
                        *encoder_options(media, settings, rate, hardware, software),
                        '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', path]
                job.run('ffmpeg', args, progress)

            self.encode(job, media, settings, encode, (path,), status, use_gpu_scaling=True)
            job.check()
            if not path.is_file() or not path.stat().st_size:
                raise MediaError('FFmpeg did not produce a video.')
            width, height = shape(media, settings)
            codec = settings.codec.replace('.', '')
            source = '_'.join(media.path.stem.split()).encode('utf-16-le')
            prefix = 'ClipComp_'
            fps = f'{fps_label or rate_label(rate or media.fps)}fps' if rate or media.fps else 'sourcefps'
            number = 1
            while True:
                version = '' if number == 1 else f'_{number}'
                suffix = f'_{width}x{height}_{fps}_{codec}{version}.mp4'
                max_source_length = 255 - len(prefix) - len(suffix)
                stem = source[:2 * max_source_length].decode('utf-16-le', errors='ignore')
                destination = folder / f'{prefix}{stem}{suffix}'
                try:
                    path.rename(destination)
                except FileExistsError:
                    number += 1
                except OSError as error:
                    raise MediaError(f'Could not save an export in the chosen folder. {error}') from error
                else:
                    return destination


def dnd_directory():
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS) / 'tkdnd'
    return Path(__file__).parent / 'tkdnd'
