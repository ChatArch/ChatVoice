"""Voice library: listening samples from the former TTS Lab, served by ChatVoice.

A release (``data.json`` + ``audio/`` + ``licenses/``) is *copied* into the
ChatVoice data root, every clip is hash-checked, and the web app serves only
files the manifest lists. Audio never goes into git or the wheel.

Layout under the library root::

    voice-library/
      library.json            {"current": "<release>", "default_variant": "volc-05", ...}
      <release>/data.json
      <release>/audio/*.mp3|*.wav
      <release>/licenses/*.txt
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import threading
from typing import Any, Iterable

MANIFEST = "data.json"
INDEX = "library.json"
BUNDLE = "tts-listening-samples.zip"  # the Lab's "download all samples" archive
# One sentence per engine; the old site's long research notes are not carried over.
ENGINE_SUMMARIES = {
    "volc": "火山语音合成示例，实际可用性请在设置中检测。",
    "kokoro": "本地中文合成示例，已接入的音色可用于合成。",
    "index": "IndexTTS 合成参考音，仅供试听。",
    "edge": "微软 Edge 在线语音的试听，暂未接入合成。",
}
# Library engine -> TTS provider whose channel can speak its voices.
ENGINE_PROVIDERS = {"volc": "volcengine", "kokoro": "kokoro"}
MEDIA_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".flac": "audio/flac", ".m4a": "audio/mp4"}
DOWNLOAD_TYPES = {".zip": "application/zip"}


class LibraryError(RuntimeError):
    """The release cannot be imported or read safely."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(name: Any) -> str:
    text = str(name or "")
    parts = text.split("/")
    if not text or text.startswith("/") or "\\" in text or any(part in {"", ".", ".."} for part in parts) or parts[0] != "audio":
        raise LibraryError(f"unsafe clip path: {text!r}")
    if Path(text).suffix.lower() not in MEDIA_TYPES:
        raise LibraryError(f"unsupported clip type: {text!r}")
    return text


def _clip_files(manifest: dict[str, Any]) -> dict[str, str]:
    """Relative audio path -> expected sha256, for every preview and original clip."""
    files: dict[str, str] = {}
    for clip in manifest.get("clips") or []:
        for key, digest in (("src", "preview_sha256"), ("original", "original_sha256")):
            if clip.get(key):
                files[_safe_relative(clip[key])] = str(clip.get(digest) or "")
    if not files:
        raise LibraryError("manifest lists no clips")
    return files


def _read_manifest(directory: Path) -> dict[str, Any]:
    try:
        manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LibraryError(f"cannot read {MANIFEST}: {type(exc).__name__}") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("clips"), list) or not isinstance(manifest.get("variants"), list):
        raise LibraryError(f"{MANIFEST} is not a voice library manifest")
    return manifest


def import_release(source: Path, root: Path, *, default_variant: str | None = None) -> dict[str, Any]:
    """Copy one release into ``root`` (the source is left untouched) and switch to it."""
    source = Path(source).resolve()
    root = Path(root)
    manifest = _read_manifest(source)
    files = _clip_files(manifest)
    variants = {item.get("id") for item in manifest["variants"]}
    if default_variant is not None and default_variant not in variants:
        raise LibraryError(f"unknown default voice: {default_variant}")
    target = root / source.name
    if target.exists():
        raise LibraryError(f"release already imported: {target}")
    staging = root / f".{source.name}.importing"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        (staging / "audio").mkdir(parents=True)
        mismatches = []
        for name, expected in files.items():
            origin = source / name
            if not origin.is_file() or origin.is_symlink():
                mismatches.append(name)
                continue
            shutil.copy2(origin, staging / name)
            if not expected or _sha256(staging / name) != expected:
                mismatches.append(name)
        if mismatches:
            raise LibraryError("clip missing or changed: " + ", ".join(sorted(mismatches)[:5]))
        shutil.copy2(source / MANIFEST, staging / MANIFEST)
        if (source / "licenses").is_dir():
            shutil.copytree(source / "licenses", staging / "licenses")
        bundle = None
        if (source / BUNDLE).is_file() and not (source / BUNDLE).is_symlink():
            shutil.copy2(source / BUNDLE, staging / BUNDLE)
            if _sha256(staging / BUNDLE) != _sha256(source / BUNDLE):
                raise LibraryError(f"{BUNDLE} changed while copying")
            bundle = {"bundle": BUNDLE, "bundle_sha256": _sha256(staging / BUNDLE), "bundle_bytes": (staging / BUNDLE).stat().st_size}
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    index = {
        "current": source.name,
        "default_variant": default_variant,
        "imported_at": datetime.now(timezone.utc).isoformat(),
        "source": str(source),
        "clips": len(manifest["clips"]),
        "files": len(files),
        **(bundle or {"bundle": None}),
    }
    _write_index(root, index)
    return {**index, "release_dir": str(target), "mismatches": []}


def _write_index(root: Path, index: dict[str, Any]) -> None:
    temporary = root / (INDEX + ".tmp")
    temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(root / INDEX)


def add_bundle(source: Path, root: Path) -> dict[str, Any]:
    """Copy the release's download-all zip into an already imported library (idempotent)."""
    source, root = Path(source).resolve(), Path(root)
    index = json.loads((root / INDEX).read_text(encoding="utf-8"))
    directory = root / str(index["current"])
    target = directory / BUNDLE
    if index.get("bundle") == BUNDLE and target.is_file():
        return {"bundle": BUNDLE, "already_present": True, "byte_identical": _sha256(target) == index.get("bundle_sha256")}
    origin = source / BUNDLE
    if not origin.is_file() or origin.is_symlink():
        raise LibraryError(f"{BUNDLE} not found in {source}")
    temporary = directory / (BUNDLE + ".importing")
    shutil.copy2(origin, temporary)
    digest = _sha256(temporary)
    if digest != _sha256(origin):
        temporary.unlink()
        raise LibraryError(f"{BUNDLE} changed while copying")
    temporary.rename(target)
    index.update(bundle=BUNDLE, bundle_sha256=digest, bundle_bytes=target.stat().st_size)
    _write_index(root, index)
    return {"bundle": BUNDLE, "already_present": False, "byte_identical": True, "bundle_sha256": digest, "bundle_bytes": index["bundle_bytes"]}


@dataclass
class Library:
    release: str
    directory: Path
    manifest: dict[str, Any]
    default_variant: str | None = None
    files: dict[str, str] = field(default_factory=dict)
    bundle: str | None = None
    bundle_bytes: int | None = None

    def resolve(self, name: str) -> Path | None:
        """Only files the manifest lists (plus the download-all zip), inside this release, are served."""
        if name not in self.files and not (self.bundle and name == self.bundle):
            return None
        path = (self.directory / name).resolve()
        if not path.is_relative_to(self.directory.resolve()) or not path.is_file():
            return None
        return path

    def _clip_model(self, variant: str) -> str | None:
        return next((str(clip.get("model")) for clip in self.manifest["clips"] if clip.get("variant") == variant and clip.get("model")), None)

    def synth_voices(self, *, provider: str | None, model: str | None) -> list[tuple[str, str, str]]:
        """(voice id, label, variant) for voices the given TTS channel can speak."""
        voices = []
        for variant in self.manifest["variants"]:
            engine_provider = ENGINE_PROVIDERS.get(str(variant.get("engine")))
            if not engine_provider or engine_provider != provider or not variant.get("voice"):
                continue
            if model and self._clip_model(str(variant.get("id"))) == model:
                voices.append((str(variant["voice"]), str(variant.get("label") or variant["voice"]), str(variant["id"])))
        return voices

    def default_voice(self, synth_voice_ids: Iterable[str]) -> str | None:
        allowed = set(synth_voice_ids)
        variant = next((item for item in self.manifest["variants"] if item.get("id") == self.default_variant), None)
        voice = str(variant.get("voice")) if variant else None
        return voice if voice in allowed else None

    def payload(self, *, synth_voice_ids: Iterable[str], default_voice_id: str | None, audio_base: str,
                synth_channels: dict[str, str] | None = None) -> dict[str, Any]:
        allowed = set(synth_voice_ids)
        texts = [{"id": str(item.get("id")), "title": str(item.get("title") or item.get("id")), "text": str(item.get("text") or ""),
                  "source": str(item.get("source") or ""), "focus": str(item.get("focus") or "")}
                 for item in self.manifest.get("corpus") or []]
        order = {item["id"]: index for index, item in enumerate(texts)}
        engines = []
        for engine in self.manifest.get("engines") or []:
            engine_id = str(engine.get("id"))
            engines.append({"id": engine_id, "name": str(engine.get("name") or engine_id), "kind": str(engine.get("type") or ""),
                            "summary": ENGINE_SUMMARIES.get(engine_id) or str(engine.get("description") or "").split("。")[0][:38]})
        voices = []
        for variant in self.manifest["variants"]:
            variant_id = str(variant.get("id"))
            clips = sorted((clip for clip in self.manifest["clips"] if clip.get("variant") == variant_id),
                           key=lambda clip: order.get(clip.get("text_id"), 99))
            voice_id = str(variant.get("voice") or "")
            synth = voice_id if (voice_id in allowed and ENGINE_PROVIDERS.get(str(variant.get("engine")))
                                 and (synth_channels is None or variant_id in synth_channels)) else None
            voices.append({
                "id": variant_id, "engine": str(variant.get("engine")), "label": str(variant.get("label") or variant_id),
                "synth_voice": synth, "default": bool(synth and variant_id == self.default_variant and synth == default_voice_id),
                "synth_channel": synth_channels.get(variant_id) if synth and synth_channels is not None else None,
                "clips": [{
                    "text_id": str(clip.get("text_id")),
                    "url": f"{audio_base}/{clip['src']}",
                    "download_url": f"{audio_base}/{clip['src']}?download=1",
                    "original_url": f"{audio_base}/{clip['original']}" if clip.get("original") in self.files else None,
                    "original_download_url": f"{audio_base}/{clip['original']}?download=1" if clip.get("original") in self.files else None,
                    "original_ext": str(clip.get("original_extension") or Path(str(clip.get("original") or "")).suffix.lstrip(".") or "") or None,
                    "duration_seconds": _number(clip.get("duration_seconds")),
                    "elapsed_seconds": _number(clip.get("elapsed_seconds")),
                    "sample_rate": int(_number(clip.get("source_sample_rate")) or 0) or None,
                } for clip in clips if clip.get("src") in self.files],
            })
        return {"available": True, "release": self.release, "engines": engines, "texts": texts, "voices": voices,
                "counts": {"engines": len(engines), "voices": len(voices), "clips": sum(len(v["clips"]) for v in voices)},
                "default_voice": default_voice_id if synth_channels is None or self.default_variant in synth_channels else None,
                "bundle_url": f"{audio_base}/{self.bundle}?download=1" if self.bundle else None,
                "bundle_bytes": self.bundle_bytes if self.bundle else None}


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number or None


_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple[int, ...], Library]] = {}


def load_library(root: Path) -> Library | None:
    """The current release under ``root``, or None when nothing was imported."""
    root = Path(root)
    index_path = root / INDEX
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        release = str(index["current"])
        directory = root / release
        if "/" in release or release.startswith(".") or not directory.is_dir():
            return None
        # mtime alone can repeat within one clock tick; an atomic replace always changes the inode.
        index_stat, manifest_stat = index_path.stat(), (directory / MANIFEST).stat()
        stamp = (index_stat.st_mtime_ns, index_stat.st_ino, index_stat.st_size, manifest_stat.st_mtime_ns, manifest_stat.st_ino)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    key = str(root.resolve())
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and cached[0] == stamp and cached[1].release == release:
            return cached[1]
    try:
        manifest = _read_manifest(directory)
        bundle = index.get("bundle") if index.get("bundle") == BUNDLE and (directory / BUNDLE).is_file() else None
        library = Library(release=release, directory=directory, manifest=manifest,
                          default_variant=index.get("default_variant"), files=_clip_files(manifest),
                          bundle=bundle, bundle_bytes=(directory / BUNDLE).stat().st_size if bundle else None)
    except LibraryError:
        return None
    with _CACHE_LOCK:
        _CACHE[key] = (stamp, library)
    return library


def verify_library(library: Library) -> dict[str, Any]:
    """Re-hash every listed clip file of an imported release."""
    mismatches = [name for name, expected in sorted(library.files.items())
                  if not (library.directory / name).is_file() or _sha256(library.directory / name) != expected]
    return {"release": library.release, "clips": len(library.manifest["clips"]), "files": len(library.files), "mismatches": mismatches}


def media_type(path: Path) -> str:
    return MEDIA_TYPES.get(path.suffix.lower()) or DOWNLOAD_TYPES.get(path.suffix.lower(), "application/octet-stream")


__all__ = ["BUNDLE", "ENGINE_SUMMARIES", "Library", "LibraryError", "add_bundle", "import_release", "load_library", "media_type", "verify_library"]
