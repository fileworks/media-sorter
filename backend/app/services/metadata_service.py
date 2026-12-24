"""Metadata service — read/write EXIF and video metadata."""

import os
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from app.core.logging_config import get_logger
from app.services.conversion_publication import ConversionPublicationError, promote_no_clobber
from app.services.exif_edit import with_dates, with_keywords
from app.services.safe_rewrite import rewrite
from app.utils.ffmpeg_utils import run_ffprobe_json

logger = get_logger(__name__)

_EXIF_EXTENSIONS = {".jpg", ".jpeg", ".jpe", ".jfif"}


def _change_exif(path: Path, change: Callable[[bytes], bytes]) -> None:
    """Publish a JPEG with *change* applied, read from the version it replaces."""
    with rewrite(path) as new:
        new.candidate.write_bytes(change(path.read_bytes()))
        new.publish()


def _with_new(existing: list[str], keywords: list[str]) -> list[str]:
    """The keywords a file already has, then those it does not have yet."""
    known = {word.strip().casefold() for word in existing}
    return existing + [word for word in keywords if word.casefold() not in known]


class MetadataService:
    def set_creation_date(self, path: Path, dt: datetime) -> bool:
        """Write *dt* as the EXIF DateTimeOriginal / DateTime for supported images.

        Returns True on success, False otherwise (including unsupported formats
        — the caller can record whether the override actually applied).
        """
        if path.suffix.lower() not in _EXIF_EXTENSIONS:
            return False
        try:
            _change_exif(path, lambda data: with_dates(data, dt.strftime("%Y:%m:%d %H:%M:%S")))
            logger.debug("Set creation date", path=str(path), date=dt.isoformat())
            return True

        except Exception as exc:
            logger.warning("Failed to set EXIF date", path=str(path), error=str(exc))
            return False

    def write_keywords(self, path: Path, keywords: list[str]) -> str:
        """Embed *keywords* (tags) into the media file at *path*.

        Strategy by type:
          * JPEG → EXIF ``XPKeywords`` (the Windows Explorer "Tags" field) plus
            ``ImageDescription`` when the photo has no caption yet. Everything
            else in the file stays byte for byte as it was, and keywords it
            already has stay in front of the new ones.
          * Everything else, and a JPEG whose EXIF is damaged → a portable
            ``<file>.xmp`` sidecar with a ``dc:subject`` bag, read by
            digiKam/Lightroom/Apple Photos. A video is never written: rewriting
            its container drops metadata such as an embedded XMP packet.

        Returns ``"embedded"``, ``"sidecar"``, or ``""`` (nothing written). Always
        best-effort: a failure logs a warning and returns ``""`` so the caller
        (sort pipeline) is never aborted by a tagging-metadata write.
        """
        cleaned = [k.strip() for k in keywords if k and k.strip()]
        if not cleaned:
            return ""

        if path.suffix.lower() in _EXIF_EXTENSIONS and self._write_exif_keywords(path, cleaned):
            return "embedded"
        return "sidecar" if self._write_xmp_sidecar(path, cleaned) else ""

    def write_sidecar(self, path: Path, keywords: list[str]) -> bool:
        """Record *keywords* beside the media without touching its bytes.

        This is the Organize Only route for derived tags: a standards-shaped
        ``<file>.xmp`` sidecar for every format, including the JPEGs
        that :meth:`write_keywords` would otherwise rewrite.
        """
        cleaned = [k.strip() for k in keywords if k and k.strip()]
        if not cleaned:
            return False
        return self._write_xmp_sidecar(path, cleaned)

    @staticmethod
    def _write_exif_keywords(path: Path, keywords: list[str]) -> bool:
        """Write keywords to EXIF XPKeywords + ImageDescription (JPEG)."""
        try:
            _change_exif(
                path,
                lambda data: with_keywords(
                    data, lambda existing: _with_new(existing, keywords), ", ".join(keywords)
                ),
            )
            logger.debug("Embedded keywords in EXIF", path=str(path), count=len(keywords))
            return True
        except Exception as exc:
            logger.warning("Failed to embed EXIF keywords", path=str(path), error=str(exc))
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
            import piexif

            with rewrite(path) as new:
                piexif.insert(piexif.dump(exif_dict), str(path), str(new.candidate))
                new.publish()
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
