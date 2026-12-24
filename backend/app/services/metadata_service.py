"""Metadata service — read/write EXIF and video metadata."""

import os
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from app.core.logging_config import get_logger
from app.services.conversion_publication import ConversionPublicationError, promote_no_clobber
from app.services.safe_rewrite import rewrite
from app.utils.ffmpeg_utils import run_ffprobe_json, stream_inventory
from app.utils.media_utils import is_video

logger = get_logger(__name__)

# piexif can only WRITE EXIF into JPEG; it reads TIFF but refuses to insert there
_EXIF_EXTENSIONS = {".jpg", ".jpeg", ".jpe", ".jfif"}

# MP4/MOV-family containers need ``-movflags use_metadata_tags`` for ffmpeg to
# write a non-standard ``keywords`` tag; other containers (mkv/webm/avi) accept
# arbitrary metadata keys directly.
_MOV_LIKE_EXTENSIONS = {".mp4", ".mov", ".m4v", ".m4a"}


def _change_exif(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    """Apply *change* to the EXIF data of a JPEG, read from the version it replaces.

    EXIF that cannot be read raises: writing a fresh block would delete it.
    """
    import piexif

    with rewrite(path) as new:
        exif_dict: dict[str, Any] = piexif.load(str(path))
        for section in ("0th", "Exif"):
            exif_dict.setdefault(section, {})
        change(exif_dict)
        piexif.insert(piexif.dump(exif_dict), str(path), str(new.candidate))
        new.publish()


def _with_new(existing: list[str], keywords: list[str]) -> list[str]:
    """The keywords a file already has, then those it does not have yet."""
    known = {word.strip().casefold() for word in existing}
    return existing + [word for word in keywords if word.casefold() not in known]


def _video_keywords(path: Path) -> str | None:
    """The ``keywords`` tag of a video, empty without one, None when unreadable."""
    data = run_ffprobe_json(path, "format_tags", timeout=30)
    if data is None:
        return None
    tags = (data.get("format") or {}).get("tags") or {}
    return next((str(value) for name, value in tags.items() if name.lower() == "keywords"), "")


class MetadataService:
    def set_creation_date(self, path: Path, dt: datetime) -> bool:
        """Write *dt* as the EXIF DateTimeOriginal / DateTime for supported images.

        Returns True on success, False otherwise (including unsupported formats
        — the caller can record whether the override actually applied).
        """
        if path.suffix.lower() not in _EXIF_EXTENSIONS:
            return False
        try:
            import piexif

            date_str = dt.strftime("%Y:%m:%d %H:%M:%S").encode()

            def change(exif_dict: dict[str, Any]) -> None:
                exif_dict["Exif"][piexif.ExifIFD.DateTimeOriginal] = date_str
                exif_dict["Exif"][piexif.ExifIFD.DateTimeDigitized] = date_str
                exif_dict["0th"][piexif.ImageIFD.DateTime] = date_str

            _change_exif(path, change)
            logger.debug("Set creation date", path=str(path), date=dt.isoformat())
            return True

        except Exception as exc:
            logger.warning("Failed to set EXIF date", path=str(path), error=str(exc))
            return False

    def write_keywords(self, path: Path, keywords: list[str]) -> str:
        """Embed *keywords* (tags) into the media file at *path*.

        Strategy by type:
          * JPEG → EXIF ``XPKeywords`` (the Windows Explorer "Tags" field)
            plus ``ImageDescription`` when the photo has no caption yet, merged
            into existing EXIF via piexif.
          * Video (mp4/mov/mkv/…) → an ffmpeg stream-copy remux that writes a
            ``keywords`` metadata tag (no re-encode).
          Keywords the file already has stay in front of the new ones.
          * Everything else (PNG/HEIC/TIFF/RAW) → a portable ``<file>.xmp`` sidecar
            with a ``dc:subject`` bag, read by digiKam/Lightroom/Apple Photos.

        Returns ``"embedded"``, ``"sidecar"``, or ``""`` (nothing written). Always
        best-effort: a failure logs a warning and returns ``""`` so the caller
        (sort pipeline) is never aborted by a tagging-metadata write.
        """
        cleaned = [k.strip() for k in keywords if k and k.strip()]
        if not cleaned:
            return ""

        suffix = path.suffix.lower()
        if suffix in _EXIF_EXTENSIONS:
            return "embedded" if self._write_exif_keywords(path, cleaned) else ""
        if is_video(path) and self._write_video_keywords(path, cleaned):
            return "embedded"
        return "sidecar" if self._write_xmp_sidecar(path, cleaned) else ""

    def write_sidecar(self, path: Path, keywords: list[str]) -> bool:
        """Record *keywords* beside the media without touching its bytes.

        This is the Organize Only route for derived tags: a standards-shaped
        ``<file>.xmp`` sidecar for every format, including the JPEG/TIFF and
        video files that :meth:`write_keywords` would otherwise rewrite.
        """
        cleaned = [k.strip() for k in keywords if k and k.strip()]
        if not cleaned:
            return False
        return self._write_xmp_sidecar(path, cleaned)

    @staticmethod
    def _write_exif_keywords(path: Path, keywords: list[str]) -> bool:
        """Write keywords to EXIF XPKeywords + ImageDescription (JPEG)."""
        try:
            import piexif

            # ImageDescription is ASCII-typed; keep it broadly readable.
            desc = ", ".join(keywords).encode("ascii", "ignore")

            def change(exif_dict: dict[str, Any]) -> None:
                main = exif_dict["0th"]
                # XPKeywords: UCS-2 (UTF-16LE), semicolon-separated, NUL-terminated —
                # this is the field Windows Explorer surfaces as "Tags".
                raw = bytes(main.get(piexif.ImageIFD.XPKeywords, b"")).decode("utf-16le")
                existing = [word for word in raw.rstrip("\x00").split(";") if word.strip()]
                merged = ";".join(_with_new(existing, keywords))
                main[piexif.ImageIFD.XPKeywords] = merged.encode("utf-16le") + b"\x00\x00"
                if not main.get(piexif.ImageIFD.ImageDescription, b"").strip(b"\x00 "):
                    main[piexif.ImageIFD.ImageDescription] = desc

            _change_exif(path, change)
            logger.debug("Embedded keywords in EXIF", path=str(path), count=len(keywords))
            return True
        except Exception as exc:
            logger.warning("Failed to embed EXIF keywords", path=str(path), error=str(exc))
            return False

    @staticmethod
    def _write_video_keywords(path: Path, keywords: list[str]) -> bool:
        """Write a ``keywords`` metadata tag to a video via an ffmpeg remux."""
        try:
            present = _video_keywords(path)
            if present is None:
                logger.warning("Existing video keywords are unreadable", path=str(path))
                return False
            joined = ",".join(_with_new(present.split(",") if present else [], keywords))
            with rewrite(path) as new:
                tmp = new.candidate
                cmd = ["ffmpeg", "-v", "error", "-i", str(path)]
                # Without a map ffmpeg keeps one stream of each kind and drops the rest.
                cmd += ["-map", "0", "-copy_unknown", "-map_metadata", "0", "-c", "copy"]
                if path.suffix.lower() in _MOV_LIKE_EXTENSIONS:
                    cmd += ["-movflags", "use_metadata_tags"]
                cmd += ["-metadata", f"keywords={joined}", "-y", str(tmp)]
                result = subprocess.run(cmd, capture_output=True, timeout=120)
                if result.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
                    logger.warning(
                        "Failed to embed video keywords",
                        path=str(path),
                        stderr=result.stderr[:200].decode("utf-8", "replace"),
                    )
                    return False
                before, after = stream_inventory(path), stream_inventory(tmp)
                if before is None or after is None or before - after:
                    logger.warning("Video keywords would lose a stream", path=str(path))
                    return False
                if _video_keywords(tmp) != joined:
                    # AVI and MPEG-TS accept the option and drop the tag.
                    logger.info("This video format cannot hold keywords", path=str(path))
                    return False
                new.publish()
            logger.debug("Embedded keywords in video", path=str(path), count=len(keywords))
            return True
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("Failed to embed video keywords", path=str(path), error=str(exc))
            return False

    @staticmethod
    def _write_xmp_sidecar(path: Path, keywords: list[str]) -> bool:
        """Write a portable ``<file>.<ext>.xmp`` sidecar with a dc:subject bag.

        The double-extension convention (``IMG_1.png.xmp``) keeps sidecars
        unique per file — ``with_suffix`` would make ``IMG_1.png`` and
        ``IMG_1.heic`` silently overwrite each other's tags.
        """
        sidecar = path.with_name(path.name + ".xmp")
        items = "\n".join(f"     <rdf:li>{escape(k)}</rdf:li>" for k in keywords)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"\n'
            '          xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
            '  <rdf:Description rdf:about="">\n'
            "   <dc:subject>\n"
            "    <rdf:Bag>\n"
            f"{items}\n"
            "    </rdf:Bag>\n"
            "   </dc:subject>\n"
            "  </rdf:Description>\n"
            " </rdf:RDF>\n"
            "</x:xmpmeta>\n"
        )
        try:
            # Existing XMP may contain irreplaceable edits or point into a
            # reference folder. Publish a complete candidate without replacing
            # either; callers retain the derived tags in the report on failure.
            with tempfile.TemporaryDirectory(prefix=".mediasort-tags-", dir=path.parent) as stage:
                candidate = Path(stage) / sidecar.name
                with candidate.open("x", encoding="utf-8") as writer:
                    writer.write(xml)
                    writer.flush()
                    os.fsync(writer.fileno())
                promote_no_clobber(candidate, sidecar)
            logger.debug("Wrote XMP sidecar", path=str(sidecar), count=len(keywords))
            return True
        except (OSError, ConversionPublicationError) as exc:
            logger.warning("Failed to write XMP sidecar", path=str(sidecar), error=str(exc))
            return False

    @staticmethod
    def write_exif(path: Path, exif_dict: dict[str, Any]) -> bool:
        """Write a full piexif-formatted *exif_dict* to *path*.

        Returns True on success. Only works for JPEG.
        """
        try:

            def change(current: dict[str, Any]) -> None:
                current.clear()
                current.update(exif_dict)

            _change_exif(path, change)
            logger.debug("Wrote EXIF", path=str(path))
            return True
        except Exception as exc:
            logger.warning("Failed to write EXIF", path=str(path), error=str(exc))
            return False

    @staticmethod
    def read_video_metadata(path: Path) -> dict[str, Any]:
        """Return ffprobe format metadata for *path* (creation_time, duration, etc.)."""
        try:
            data = run_ffprobe_json(path, "format_tags=creation_time:format=duration", timeout=10)
            if data is not None:
                fmt = data.get("format", {})
                return fmt if isinstance(fmt, dict) else {}
        except Exception as exc:
            logger.debug("ffprobe failed", path=str(path), error=str(exc))
        return {}
