"""Video library scanner, clean title formatter, metadata & thumbnail cache."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from .constants import (
    DEFAULT_WALLPAPER_DIR,
    META_CACHE_FILE,
    THUMBS_DIR,
    VIDEO_EXTENSIONS,
)

logger = logging.getLogger("livewall.library")

_HEX_PREFIX_RE = re.compile(r"^[0-9a-f]{8,12}[_-]+", re.IGNORECASE)
_STRIP_SUFFIX_PATTERNS = (
    re.compile(r"[-_\s]*wallsflow[-_\s]*com$", re.IGNORECASE),
    re.compile(r"[-_\s]*moewalls[-_\s]*com$", re.IGNORECASE),
    re.compile(r"[-_\s]*mylivewallpapers[-_\s]*com$", re.IGNORECASE),
    re.compile(r"[-_\s]*motionbgs[-_\s]*com$", re.IGNORECASE),
    re.compile(r"[-_\s]*animated[-_\s]*desktop[-_\s]*wallpaper$", re.IGNORECASE),
    re.compile(r"[-_\s]*desktop[-_\s]*wallpaper$", re.IGNORECASE),
    re.compile(r"[-_\s]*live[-_\s]*wallpaper$", re.IGNORECASE),
    re.compile(r"[-_\s]*wallpaper$", re.IGNORECASE),
    re.compile(r"[-_\s]*free$", re.IGNORECASE),
    re.compile(r"[-_\s]*live$", re.IGNORECASE),
)
_PRESERVE_UPPER = {
    "4k": "4K",
    "2k": "2K",
    "8k": "8K",
    "hd": "HD",
    "uhd": "UHD",
    "hud": "HUD",
    "gr": "GR",
    "ai": "AI",
    "ui": "UI",
    "fps": "FPS",
}
_SMALL_WORDS = {"of", "in", "the", "a", "an", "and", "to", "for", "on", "at"}
_THUMB_NAME_RE = re.compile(r"^[0-9a-f]{40}\.jpg$")


def format_display_title(filename: str) -> str:
    """Turn a raw wallpaper filename into a clean Studio-grade title."""
    stem = Path(filename).stem
    cleaned = _HEX_PREFIX_RE.sub("", stem)
    # Iteratively strip trailing site/tag suffixes (e.g. ...-live-wallpaper-wallsflow-com)
    changed = True
    while changed and cleaned:
        changed = False
        for pat in _STRIP_SUFFIX_PATTERNS:
            nxt = pat.sub("", cleaned).strip(" -_.")
            if nxt != cleaned and nxt:
                cleaned = nxt
                changed = True

    cleaned = re.sub(r"[-_]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = stem

    words = cleaned.split(" ")
    out: list[str] = []
    for idx, word in enumerate(words):
        low = word.lower()
        if low in _PRESERVE_UPPER:
            out.append(_PRESERVE_UPPER[low])
        elif idx > 0 and low in _SMALL_WORDS:
            out.append(low)
        else:
            out.append(word[:1].upper() + word[1:].lower() if word.isupper() else word[:1].upper() + word[1:])
    return " ".join(out)


def cache_key_for_file(path: str, mtime_ns: int, size_bytes: int) -> str:
    """Stable SHA-1 key incorporating path, mtime, and file size."""
    payload = f"{path}:{mtime_ns}:{size_bytes}".encode("utf-8", errors="surrogateescape")
    return hashlib.sha1(payload).hexdigest()


def resolve_safe_thumb_path(thumb_name: str, thumbs_dir: Path | None = None) -> Path | None:
    """Strictly validate thumbnail filename against traversal and regex."""
    base = (thumbs_dir or THUMBS_DIR).resolve()
    if not _THUMB_NAME_RE.match(thumb_name):
        return None
    candidate = (base / thumb_name).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _has_audible_audio(path: str) -> bool:
    """Return True only if an audio stream contains real non-silent sound (peak > -60 dB)."""
    if not shutil.which("gst-launch-1.0"):
        return True
    try:
        res = subprocess.run(
            [
                "timeout",
                "3",
                "gst-launch-1.0",
                "-m",
                "filesrc",
                f"location={path}",
                "!",
                "decodebin",
                "!",
                "audioconvert",
                "!",
                "level",
                "interval=500000000",
                "post-messages=true",
                "!",
                "fakesink",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        peaks = [float(x) for x in re.findall(r"peak=\(GValueArray\)<\s*([-0-9.]+)", res.stdout or "")]
        if not peaks:
            return False
        return max(peaks) > -60.0
    except Exception as exc:
        logger.debug("audio loudness check failed for %s: %s", path, exc)
        return False


def _probe_video_metadata(path: str) -> dict[str, Any]:
    """Probe resolution, fps, duration, codec, and audible audio presence."""
    meta: dict[str, Any] = {
        "width": 0,
        "height": 0,
        "fps": 0.0,
        "duration": 0.0,
        "codec": "",
        "has_audio": False,
        "audio_checked": True,
    }
    if not shutil.which("gst-discoverer-1.0"):
        return meta
    try:
        res = subprocess.run(
            ["gst-discoverer-1.0", "-v", path],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        out = res.stdout or ""
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.debug("gst-discoverer failed for %s: %s", path, exc)
        return meta

    m_wh = re.search(r"Width:\s*(\d+)\s+Height:\s*(\d+)", out)
    if m_wh:
        meta["width"] = int(m_wh.group(1))
        meta["height"] = int(m_wh.group(2))

    m_fps = re.search(r"Frame rate:\s*(\d+)/(\d+)", out)
    if m_fps:
        num, den = int(m_fps.group(1)), int(m_fps.group(2))
        if den > 0:
            meta["fps"] = round(num / den, 2)

    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+)(?:\.(\d+))?", out)
    if m_dur:
        h, m, s = int(m_dur.group(1)), int(m_dur.group(2)), int(m_dur.group(3))
        frac = float("0." + m_dur.group(4)) if m_dur.group(4) else 0.0
        meta["duration"] = round(h * 3600 + m * 60 + s + frac, 2)

    m_fmt = re.search(r"format=\(string\)([^,\)\n]+)", out)
    if m_fmt:
        raw_fmt = m_fmt.group(1).strip().lower()
        codec_map = {
            "avc": "H.264",
            "avc1": "H.264",
            "hvc1": "HEVC",
            "hev1": "HEVC",
            "h265": "HEVC",
            "vp9": "VP9",
            "vp8": "VP8",
            "av01": "AV1",
        }
        meta["codec"] = codec_map.get(raw_fmt, raw_fmt.upper())
    elif re.search(r"video/x-h265", out):
        meta["codec"] = "HEVC"
    elif re.search(r"video/x-h264", out):
        meta["codec"] = "H.264"
    elif re.search(r"video/x-vp9", out):
        meta["codec"] = "VP9"
    elif re.search(r"video/x-av1", out):
        meta["codec"] = "AV1"

    has_track = bool(re.search(r"audio/", out))
    meta["has_audio"] = _has_audible_audio(path) if has_track else False
    meta["audio_checked"] = True
    return meta


def generate_thumbnail(video_path: str, dest_path: Path, size: int = 640) -> bool:
    """Create a crisp JPEG thumbnail with ffmpegthumbnailer."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if not shutil.which("ffmpegthumbnailer"):
        return False
    tmp = dest_path.with_suffix(".tmp.jpg")
    try:
        res = subprocess.run(
            [
                "ffmpegthumbnailer",
                "-i",
                video_path,
                "-o",
                str(tmp),
                "-s",
                str(size),
                "-t",
                "15%",
                "-q",
                "8",
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
        if res.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, dest_path)
            return True
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.debug("ffmpegthumbnailer failed for %s: %s", video_path, exc)
    if tmp.exists():
        try:
            tmp.unlink()
        except OSError:
            pass
    return False


class LibraryManager:
    """Manages watched wallpaper folders, metadata cache, thumbnails, import & trash."""

    def __init__(
        self,
        thumbs_dir: Path | None = None,
        meta_cache_file: Path | None = None,
        on_item_updated: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.thumbs_dir = thumbs_dir or THUMBS_DIR
        self.meta_cache_file = meta_cache_file or META_CACHE_FILE
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._meta_cache: dict[str, dict[str, Any]] = self._load_meta_cache()
        self._items: list[dict[str, Any]] = []
        self._on_item_updated = on_item_updated
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=3, thread_name_prefix="livewall-probe"
        )
        self._inflight: set[str] = set()
        self._dirty_cache = False

    def shutdown(self) -> None:
        self._save_meta_cache()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _load_meta_cache(self) -> dict[str, dict[str, Any]]:
        if not self.meta_cache_file.exists():
            return {}
        try:
            with self.meta_cache_file.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            logger.debug("Failed to load meta cache: %s", exc)
            return {}

    def _save_meta_cache(self) -> None:
        with self._lock:
            if not self._dirty_cache:
                return
            self.meta_cache_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                prefix=".meta-", suffix=".json", dir=str(self.meta_cache_file.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self._meta_cache, fh, indent=2)
                os.replace(tmp, self.meta_cache_file)
                self._dirty_cache = False
            except Exception as exc:
                logger.debug("Failed to save meta cache: %s", exc)
                if os.path.exists(tmp):
                    os.unlink(tmp)

    def scan(self, folders: list[str], favorites: list[str] | None = None, background_enrich: bool = True) -> list[dict[str, Any]]:
        """Scan watched folders for video files and trigger async thumbnail/meta generation."""
        fav_set = {os.path.realpath(p) for p in (favorites or [])}
        seen_real: set[str] = set()
        items: list[dict[str, Any]] = []
        to_enrich: list[tuple[str, str, int, int]] = []

        for folder in folders:
            folder_path = Path(os.path.expanduser(folder))
            if not folder_path.is_dir():
                continue
            try:
                entries = sorted(folder_path.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for entry in entries:
                if not entry.is_file():
                    continue
                if entry.suffix.lower() not in VIDEO_EXTENSIONS:
                    continue
                real = os.path.realpath(entry)
                if real in seen_real:
                    continue
                seen_real.add(real)
                try:
                    st = entry.stat()
                except OSError:
                    continue

                key = cache_key_for_file(real, st.st_mtime_ns, st.st_size)
                thumb_name = f"{key}.jpg"
                thumb_file = self.thumbs_dir / thumb_name
                has_thumb = thumb_file.is_file() and thumb_file.stat().st_size > 0

                with self._lock:
                    cached = self._meta_cache.get(key)

                item: dict[str, Any] = {
                    "id": key,
                    "path": real,
                    "filename": entry.name,
                    "folder": str(entry.parent),
                    "title": format_display_title(entry.name),
                    "size_bytes": st.st_size,
                    "mtime": st.st_mtime,
                    "favorite": real in fav_set,
                    "thumb": thumb_name if has_thumb else None,
                    "width": cached.get("width", 0) if cached else 0,
                    "height": cached.get("height", 0) if cached else 0,
                    "fps": cached.get("fps", 0.0) if cached else 0.0,
                    "duration": cached.get("duration", 0.0) if cached else 0.0,
                    "codec": cached.get("codec", "") if cached else "",
                    "has_audio": cached.get("has_audio", False) if cached else False,
                    "probed": cached is not None,
                }
                items.append(item)
                needs_probe = cached is None or not cached.get("audio_checked")
                if background_enrich and (not has_thumb or needs_probe):
                    to_enrich.append((key, real, st.st_mtime_ns, st.st_size))

        with self._lock:
            self._items = items
            for key, real, mtime_ns, size_bytes in to_enrich:
                if key not in self._inflight:
                    self._inflight.add(key)
                    self._executor.submit(self._enrich_worker, key, real)

        return self.get_items(favorites=favorites)

    def _enrich_worker(self, key: str, path: str) -> None:
        try:
            thumb_name = f"{key}.jpg"
            thumb_file = self.thumbs_dir / thumb_name
            thumb_ok = thumb_file.is_file() and thumb_file.stat().st_size > 0
            if not thumb_ok:
                thumb_ok = generate_thumbnail(path, thumb_file, size=640)

            with self._lock:
                meta = self._meta_cache.get(key)
            if meta is None or not meta.get("audio_checked"):
                meta = _probe_video_metadata(path)
                with self._lock:
                    self._meta_cache[key] = meta
                    self._dirty_cache = True
                self._save_meta_cache()

            updated: dict[str, Any] | None = None
            with self._lock:
                for it in self._items:
                    if it["id"] == key:
                        it["thumb"] = thumb_name if thumb_ok else None
                        it["width"] = meta.get("width", 0)
                        it["height"] = meta.get("height", 0)
                        it["fps"] = meta.get("fps", 0.0)
                        it["duration"] = meta.get("duration", 0.0)
                        it["codec"] = meta.get("codec", "")
                        it["has_audio"] = meta.get("has_audio", False)
                        it["probed"] = True
                        updated = dict(it)
                        break

            if updated and self._on_item_updated:
                self._on_item_updated(updated)
        except Exception as exc:
            logger.debug("Enrich failed for %s: %s", path, exc)
        finally:
            with self._lock:
                self._inflight.discard(key)

    def get_items(self, favorites: list[str] | None = None) -> list[dict[str, Any]]:
        fav_set = {os.path.realpath(p) for p in favorites} if favorites is not None else None
        with self._lock:
            out: list[dict[str, Any]] = []
            for it in self._items:
                copy_it = dict(it)
                if fav_set is not None:
                    copy_it["favorite"] = copy_it["path"] in fav_set
                out.append(copy_it)
            return out

    def get_item(self, path: str) -> dict[str, Any] | None:
        real = os.path.realpath(path)
        with self._lock:
            for it in self._items:
                if it["path"] == real:
                    return dict(it)
        return None

    def ensure_thumbnail_sync(self, path: str) -> Path | None:
        """Synchronously return/create a thumbnail for a specific video."""
        real = os.path.realpath(path)
        if not os.path.isfile(real):
            return None
        st = os.stat(real)
        key = cache_key_for_file(real, st.st_mtime_ns, st.st_size)
        thumb_file = self.thumbs_dir / f"{key}.jpg"
        if thumb_file.is_file() and thumb_file.stat().st_size > 0:
            return thumb_file
        return thumb_file if generate_thumbnail(real, thumb_file, size=640) else None

    def import_files(self, src_paths: list[str], dest_folder: str | None = None) -> list[str]:
        """Copy valid video files into dest_folder (never overwrites existing files)."""
        target = Path(os.path.expanduser(dest_folder or str(DEFAULT_WALLPAPER_DIR)))
        target.mkdir(parents=True, exist_ok=True)
        imported: list[str] = []
        for raw in src_paths:
            src = Path(os.path.expanduser(raw))
            if not src.is_file() or src.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            dst = target / src.name
            if os.path.realpath(src) == os.path.realpath(dst):
                imported.append(os.path.realpath(dst))
                continue
            if dst.exists():
                stem, suffix = dst.stem, dst.suffix
                idx = 1
                while (target / f"{stem} ({idx}){suffix}").exists():
                    idx += 1
                dst = target / f"{stem} ({idx}){suffix}"
            try:
                shutil.copy2(src, dst)
                imported.append(os.path.realpath(dst))
            except OSError as exc:
                logger.warning("Failed to import %s: %s", src, exc)
        return imported

    def is_within_watched_folders(self, path: str, folders: list[str]) -> bool:
        real = Path(os.path.realpath(path))
        for folder in folders:
            base = Path(os.path.realpath(os.path.expanduser(folder)))
            try:
                real.relative_to(base)
                return True
            except ValueError:
                continue
        return False

    def trash_wallpaper(self, path: str, folders: list[str]) -> bool:
        """Move a library video to the desktop Trash using gio trash."""
        if not self.is_within_watched_folders(path, folders):
            raise PermissionError("Path is outside watched wallpaper folders")
        real = os.path.realpath(path)
        if not os.path.isfile(real):
            return False
        if shutil.which("gio"):
            res = subprocess.run(["gio", "trash", real], capture_output=True, text=True, check=False)
            if res.returncode == 0:
                return True
            logger.warning("gio trash failed: %s", res.stderr.strip())
            return False
        return False
