"""FFmpeg probe, compression plan and safe output handling. No GUI dependencies."""
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts", ".m2ts", ".mts",
              ".flv", ".wmv", ".3gp", ".mpg", ".mpeg", ".m4v", ".vob", ".ogv")
PRESETS = ("slow", "medium", "veryfast")
LEVELS = (15, 50, 90)
FPS_LIMITS = (0, 60, 30, 24)
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def tool(name):
    exe = name + (".exe" if os.name == "nt" else "")
    custom = os.getenv("VC_FFMPEG_DIR")
    if custom:
        return str(Path(custom).resolve() / exe)
    for folder in (ROOT / "ffmpeg", ROOT, ROOT.parent / "ffmpeg"):
        if (folder / exe).is_file():
            return str(folder / exe)
    if os.name != "nt":
        return shutil.which(exe) or exe
    return str(ROOT / "ffmpeg" / exe)


FFMPEG, FFPROBE = tool("ffmpeg"), tool("ffprobe")


class Cancelled(Exception):
    pass


class MediaError(Exception):
    def __init__(self, key, details=""):
        super().__init__(details)
        self.key = key


class Job:
    """One user action. A cancel request covers both sides of the Popen race."""
    def __init__(self):
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.process = None

    def check(self):
        if self.stopped.is_set():
            raise Cancelled()

    def cancel(self):
        self.stopped.set()
        with self.lock:
            self._stop()

    def _stop(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.kill()
            except OSError:
                pass

    def launch(self, argv, stderr):
        self.check()
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=stderr, creationflags=FLAGS)
        except FileNotFoundError as e:
            raise MediaError("missing", str(e)) from e
        with self.lock:
            self.process = proc
            if self.stopped.is_set():
                self._stop()
        return proc

    def release(self, proc):
        with self.lock:
            if self.process is proc:
                self._stop()
                self.process = None
        proc.wait()
        proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    def capture(self, argv, timeout):
        proc = self.launch(argv, subprocess.PIPE)
        try:
            out, errors = proc.communicate(timeout=timeout)
            self.check()
            if proc.returncode:
                raise MediaError("bad_file", errors.decode("utf-8", "replace")[-1200:])
            return out
        except subprocess.TimeoutExpired as e:
            raise MediaError("timeout") from e
        finally:
            self.release(proc)


def number(value, default=0.0):
    try:
        n = float(value)
        return n if math.isfinite(n) and n > 0 else default
    except (ValueError, TypeError, OverflowError):
        return default


def rate(value):
    a, _, b = str(value).partition("/")
    denom = number(b or 1)
    return number(a) / denom if denom else 0.0


@dataclass(frozen=True)
class VideoInfo:
    path: Path
    size: int
    width: int
    height: int
    duration: float
    fps: float
    video_kbps: float
    video_index: int
    audio_index: int = -1
    audio_kbps: float = 0.0
    channels: int = 0
    audio_codec: str = ""

    @property
    def has_audio(self):
        return self.audio_index >= 0

    @property
    def bitrate(self):
        return self.size * 8 / (1000 * self.duration) if self.duration else self.video_kbps + self.audio_kbps


def parse_info(path, data):
    path = Path(path)
    streams = data.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")
              and number(s.get("width")) and number(s.get("height"))]
    if not videos:
        raise MediaError("no_video")
    def priority(s):
        return bool(s.get("disposition", {}).get("default"))
    v = max(videos, key=lambda s: (priority(s), int(s["width"]) * int(s["height"])))
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    a = max(audio, key=priority, default={})
    fmt = data.get("format", {})
    fps = rate(v.get("avg_frame_rate")) or rate(v.get("r_frame_rate"))
    duration = number(fmt.get("duration")) or number(v.get("duration"))
    if not duration and fps:
        duration = number(v.get("nb_frames")) / fps
    size = path.stat().st_size
    kbps = (size * 8 / (1000 * duration) if duration else number(fmt.get("bit_rate")) / 1000)
    abr = number(a.get("bit_rate")) / 1000
    vbr = number(v.get("bit_rate")) / 1000
    if not vbr and kbps:
        audio_sum = sum(number(s.get("bit_rate")) / 1000 for s in audio)
        if a and not audio_sum:
            audio_sum = min(128.0, kbps * 0.18)
        vbr = max(kbps * 0.1, kbps - audio_sum)
    elif vbr and kbps:
        vbr = min(vbr, kbps)
    w, h = int(v["width"]), int(v["height"])
    rotate = next((s["rotation"] for s in v.get("side_data_list", []) if "rotation" in s),
                  v.get("tags", {}).get("rotate", 0))
    try:
        if round(float(rotate)) % 180 == 90:
            w, h = h, w
    except (TypeError, ValueError, OverflowError):
        pass
    return VideoInfo(path, size, w, h, duration, fps, vbr, int(v["index"]),
                     int(a.get("index", -1)), abr, int(number(a.get("channels"), 2)) if a else 0,
                     a.get("codec_name", ""))


def probe_video(path, job=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise MediaError("bad_file")
    job = job or Job()
    data = job.capture([FFPROBE, "-v", "error", "-show_format", "-show_streams",
                        "-of", "json", str(path)], 45)
    try:
        return parse_info(path, json.loads(data.decode("utf-8", "replace")))
    except (KeyError, ValueError, TypeError, AttributeError) as e:
        raise MediaError("bad_file", str(e)) from e


def thumbnail(info, job):
    # A missing preview must never prevent loading a readable source.
    try:
        return job.capture([FFMPEG, "-hide_banner", "-nostdin", "-v", "error",
                            "-ss", f"{min(1.0, info.duration / 8):.3f}", "-i", str(info.path),
                            "-map", f"0:{info.video_index}", "-frames:v", "1",
                            "-vf", "scale=320:200:force_original_aspect_ratio=decrease",
                            "-an", "-f", "image2pipe", "-vcodec", "png", "pipe:1"], 6)
    except (MediaError, OSError):
        return b""


@dataclass(frozen=True)
class Plan:
    strength: int
    preset: str
    crf: int
    maxrate: int
    audio_rate: int
    copy_audio: bool
    fps_cap: int
    estimate: int


def plan(info, strength=50, speed=1, fps_limit=0):
    """Moving right increases CRF and tightens the video and audio ceilings."""
    strength = max(0, min(100, round(strength)))
    x = strength / 100
    crf = round(17 + 19 * x)
    cap = fps_limit if fps_limit in FPS_LIMITS and 0 < fps_limit < info.fps - 0.01 else 0
    fps = cap or info.fps or 30
    pixels_per_sec = info.width * info.height * min(240, fps)
    # Constrained CRF prevents simple clips consuming the entire bitrate budget.
    # The source-relative cap also applies to sources already encoded efficiently.
    fraction = 0.88 * (0.16 ** x)
    limit = pixels_per_sec * (0.32 * 2 ** (-19 * x / 6)) / 1000
    if info.video_kbps:
        limit = min(limit, info.video_kbps * fraction)
    maxrate = max(16, round(limit))
    abr, copy_audio = 0, False
    if info.has_audio:
        target = (160 - 96 * x) * (0.65 if info.channels == 1 else min(3, info.channels / 2))
        copy_audio = info.audio_codec == "aac" and 0 < info.audio_kbps <= target and info.channels <= 6
        if info.audio_kbps:
            target = min(target, info.audio_kbps)
        abr = max(1 if copy_audio else 24, round(target))
    # Approximation only. Actual CRF bitrate depends on scene complexity.
    typical = pixels_per_sec * (0.18 * 2 ** (-19 * x / 6)) / 1000
    predicted_rate = min(maxrate, typical) + abr
    estimate = round((predicted_rate * 1000 / 8 + 240 + 6 * fps) * info.duration + 1400) if info.duration else 0
    return Plan(strength, PRESETS[max(0, min(2, int(speed)))], crf, maxrate,
                abr, copy_audio, cap, estimate)


def command(info, settings, part):
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-nostats",
            "-progress", "pipe:1", "-y", "-i", str(info.path), "-map", f"0:{info.video_index}"]
    if info.has_audio:
        args += ["-map", f"0:{info.audio_index}"]
    filters = []
    if settings.fps_cap:
        filters.append(f"fps={settings.fps_cap}")
    if info.width % 2 or info.height % 2:
        filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
    if filters:
        args += ["-vf", ",".join(filters)]
    args += ["-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf),
             "-maxrate", f"{settings.maxrate}k", "-bufsize", f"{max(8, round(settings.maxrate * min(1.25, max(0.25, info.duration / 5))))}k",
             "-pix_fmt", "yuv420p", "-fps_mode", "vfr"]
    if not info.has_audio:
        args += ["-an"]
    elif settings.copy_audio:
        args += ["-c:a", "copy"]
    else:
        args += ["-c:a", "aac", "-b:a", f"{settings.audio_rate}k"]
        if info.channels > 6:
            args += ["-ac", "2"]
    return args + ["-movflags", "+faststart", "-f", "mp4", str(part)]


def output_path(info, folder):
    stem = info.path.stem[:150]
    i = 0
    while True:
        suffix = f"_{i}" if i else ""
        path = Path(folder) / f"{stem}_compressed{suffix}.mp4"
        if not os.path.lexists(path):
            return path
        i += 1


def publish(info, folder, part, job):
    """Commit a complete result only. Never replace an existing destination."""
    while True:
        job.check()
        dest = output_path(info, folder)
        try:
            if os.name == "nt":
                os.rename(part, dest)  # On Windows rename fails if dest already exists.
            else:
                try:
                    os.link(part, dest)
                except FileExistsError:
                    raise
                except OSError:
                    with dest.open("xb") as target:
                        try:
                            with part.open("rb") as source:
                                shutil.copyfileobj(source, target)
                            job.check()
                        except BaseException:
                            dest.unlink(missing_ok=True)
                            raise
            return dest
        except FileExistsError:
            continue


def encode(info, settings, folder, job=None, progress=None):
    job = job or Job()
    job.check()
    folder = Path(folder).resolve()
    if not folder.is_dir():
        raise MediaError("bad_dir")
    # FFmpeg only writes to a private, uniquely created temporary name.
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".nebula-", suffix=".part.mp4",
                                     delete=False) as handle:
        part = Path(handle.name)
    try:
        with tempfile.TemporaryFile() as log:
            proc = job.launch(command(info, settings, part), log)
            elapsed, speed = 0.0, 0.0
            try:
                for raw in proc.stdout:
                    job.check()
                    key, _, value = raw.decode("ascii", "replace").strip().partition("=")
                    if key == "out_time_us":
                        elapsed = max(elapsed, number(value) / 1_000_000)
                    elif key == "speed":
                        speed = number(value.rstrip("x"))
                    elif key == "progress" and progress:
                        progress(elapsed, speed)
                code = proc.wait()
            finally:
                job.release(proc)
            job.check()
            if code != 0 or part.stat().st_size == 0:
                log.seek(max(0, log.tell() - 1500))
                raise MediaError("encode_error", log.read().decode("utf-8", "replace").strip()
                                 or f"FFmpeg ({code})")
        job.check()
        check = probe_video(part, job)
        if info.has_audio and not check.has_audio:
            raise MediaError("audio_error")
        return publish(info, folder, part, job)
    finally:
        part.unlink(missing_ok=True)
