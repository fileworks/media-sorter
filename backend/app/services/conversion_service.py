"""Conversion service — image and video format conversion via PIL/ffmpeg."""

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.logging_config import get_logger
from app.services.filesystem_service import find_available_filename, open_image

if TYPE_CHECKING:
    from PIL.Image import Exif

logger = get_logger(__name__)

# 1 hour — large/high-resolution video conversions can legitimately take this
# long; anything beyond it is treated as a hang and aborted.
_FFMPEG_TIMEOUT_SECONDS = 3600

_QUALITY_CRF = {"low": 28, "medium": 23, "high": 18}

_IMAGE_TARGETS = {"jpeg", "png", "webp", "tiff"}
_VIDEO_TARGETS = {"mp4", "mkv", "mov", "webm", "avi"}

# Extensions that are already in each target format — no conversion needed.
_IMAGE_FORMAT_EXTS: dict[str, set[str]] = {
    "jpeg": {".jpg", ".jpeg", ".jpe", ".jfif"},
    "png": {".png"},
    "webp": {".webp"},
    "tiff": {".tif", ".tiff"},
}
_VIDEO_FORMAT_EXTS: dict[str, set[str]] = {
    "mp4": {".mp4"},
    "mkv": {".mkv"},
    "mov": {".mov"},
    "webm": {".webm"},
    "avi": {".avi"},
}

# ffmpeg codec arguments per output container.
# video_args may contain the placeholder "{crf}" which is substituted at call time.
_VIDEO_CODECS: dict[str, tuple[list[str], list[str]]] = {
    "mp4": (
        ["-c:v", "libx264", "-crf", "{crf}", "-preset", "fast", "-pix_fmt", "yuv420p"],
        ["-c:a", "aac", "-b:a", "128k"],
    ),
    "mov": (
        ["-c:v", "libx264", "-crf", "{crf}", "-preset", "fast", "-pix_fmt", "yuv420p"],
        ["-c:a", "aac", "-b:a", "128k"],
    ),
    "mkv": (
        ["-c:v", "libx264", "-crf", "{crf}", "-preset", "fast", "-pix_fmt", "yuv420p"],
        ["-c:a", "aac", "-b:a", "128k"],
    ),
    "webm": (
        ["-c:v", "libvpx-vp9", "-crf", "{crf}", "-b:v", "0"],
        ["-c:a", "libopus", "-b:a", "128k"],
    ),
    "avi": (
        ["-c:v", "mpeg4", "-qscale:v", "4"],
        ["-c:a", "libmp3lame", "-q:a", "4"],
    ),
}


def _ext_for(fmt: str) -> str:
    """Return the canonical file extension (no dot) for a normalised target format name."""
    if fmt == "jpeg":
        return "jpg"
    if fmt == "tiff":
        return "tif"
    return fmt


def _candidate_path(source: Path, suffix: str, output_dir: Path | None) -> Path:
    """Where a converted candidate is written, beside the source or staged."""
    if output_dir is None:
        return find_available_filename(source.with_suffix(suffix))
    output_dir.mkdir(parents=True, exist_ok=True)
    return find_available_filename(output_dir / (source.stem + suffix))


def predicted_image_suffix(suffix: str, target_format: str) -> str:
    """Predict the suffix ``convert_image`` would leave a file with — pure.

    Mirrors the no-op rule exactly: a file already in the target format keeps
    its suffix (no re-encode); unknown target formats convert nothing.
    """
    fmt = target_format.lower()
    if fmt not in _IMAGE_TARGETS or suffix.lower() in _IMAGE_FORMAT_EXTS[fmt]:
        return suffix
    return "." + _ext_for(fmt)


def predicted_video_suffix(suffix: str, target_format: str) -> str:
    """Predict the suffix ``convert_video`` would leave a file with — pure."""
    fmt = target_format.lower()
    if fmt not in _VIDEO_TARGETS or suffix.lower() in _VIDEO_FORMAT_EXTS[fmt]:
        return suffix
    return "." + fmt


#: Tags that describe how the source stored its pixels. They are wrong for the
#: converted file, which writes its own.
_LAYOUT_TAGS = frozenset(
    {254, 255, 256, 257, 258, 259, 262, 266, 273, 277, 278, 279, 284, 317, 320, 322, 323, 324}
    | {325, 330, 338, 339, 347, 513, 514, 529, 530, 531, 532, 34675}
)


#: How a phone marks a brightness, depth or cut-out map inside its photo.
_AUXILIARY_MARKS = (
    b"HDRGainMap",
    b"hdrgm:",
    b"urn:iso:std:iso:ts:21496",
    b"AuxiliaryImageType",
)


def _only_auxiliary_frames(path: Path, image: Any) -> bool:
    """Whether everything behind the first picture of a phone photo (MPO) is a helper.

    A brightness or depth map and an embedded preview are not worth keeping without
    the photo. Anything else, such as the second half of a 3D photo, is a picture.
    """
    entries = getattr(image, "mpinfo", {}).get(0xB002)
    if image.format != "MPO" or not entries or len(entries) != image.n_frames:
        return False
    with path.open("rb") as stream:
        # Offsets count from the start of the block that lists the pictures.
        base = stream.read(1024 * 1024).find(b"MPF\x00") + 4
        for entry in entries[1:]:
            if str(entry["Attribute"]["MPType"]).startswith("Large Thumbnail"):
                continue
            stream.seek(base + entry["DataOffset"])
            head = stream.read(min(entry["Size"], 256 * 1024))
            if not any(mark in head for mark in _AUXILIARY_MARKS):
                return False
    return True


def _portable_exif(exif: dict[str, Any]) -> "Exif | None":
    """Return *exif* as a Pillow object without the source's pixel layout."""
    import piexif
    from PIL import Image

    kept = {
        "0th": {tag: value for tag, value in exif["0th"].items() if tag not in _LAYOUT_TAGS},
        "Exif": dict(exif.get("Exif") or {}),
        "GPS": dict(exif.get("GPS") or {}),
    }
    try:
        result = Image.Exif()
        result.load(piexif.dump(kept))
        for pointer in (piexif.ImageIFD.ExifTag, piexif.ImageIFD.GPSTag):
            result.get_ifd(pointer)
        return result
    except Exception as exc:
        logger.warning("Could not carry the photo details over", error=str(exc))
        return None


class ConversionService:
    def convert_image(
        self,
        source: Path,
        target_format: str,
        quality: int = 90,
        preserve_exif: bool = True,
        output_dir: Path | None = None,
    ) -> Path:
        """Convert *source* to *target_format* (jpeg/png/webp/tiff), including RAW/HEIC
        sources decoded via ``open_image``.

        Returns a NEW collision-free path on disk (caller is responsible for
        swapping it in place of the original), or *source* unchanged when the
        file is already in the target format (no-op).

        *output_dir* places the candidate somewhere other than beside the
        source. The sort path uses it to stage into a private directory on the
        destination filesystem, so a half-written or rejected candidate is never
        visible in the published tree.

        Raises:
            ValueError  — unknown *target_format*.
            RuntimeError — source cannot be opened or written.
        """
        from PIL import Image

        from app.services.metadata_service import MetadataService

        fmt = target_format.lower()
        if fmt not in _IMAGE_TARGETS:
            raise ValueError(
                f"Unsupported image_format: {target_format!r}. "
                f"Must be one of: {sorted(_IMAGE_TARGETS)}"
            )

        # No-op: already in the target format — skip re-encoding to avoid quality loss.
        if source.suffix.lower() in _IMAGE_FORMAT_EXTS[fmt]:
            return source

        dest = _candidate_path(source, "." + _ext_for(fmt), output_dir)

        # Load the date, camera and place before opening the source image. JPEG gets
        # them back through piexif after saving, PNG and TIFF through Pillow.
        exif_dict = None
        if fmt != "webp" and preserve_exif:
            exif_dict = self._load_exif(source)

        with open_image(source) as img:
            if img is None:
                raise RuntimeError(f"Cannot open image: {source}")
            if getattr(img, "n_frames", 1) > 1 and not _only_auxiliary_frames(source, img):
                raise RuntimeError(f"Not converted: {source} holds more than one picture")

            # For WebP: carry the raw EXIF bytes via Pillow's native exif= kwarg.
            exif_bytes: bytes | None = None
            if preserve_exif and fmt == "webp":
                exif_bytes = img.info.get("exif")

            # Flatten alpha/palette to RGB on white for JPEG output.
            save_img = img
            if fmt == "jpeg" and img.mode in ("RGBA", "LA", "P"):
                background = Image.new("RGB", img.size, (255, 255, 255))
                alpha = img.split()[-1] if img.mode in ("RGBA", "LA") else None
                background.paste(img.convert("RGBA"), mask=alpha)
                save_img = background

            # Build save keyword arguments.
            pil_format = "JPEG" if fmt == "jpeg" else fmt.upper()
            save_kwargs: dict[str, Any] = {"format": pil_format}
            if fmt in ("jpeg", "webp"):
                save_kwargs["quality"] = quality
            if fmt == "webp" and exif_bytes:
                save_kwargs["exif"] = exif_bytes
            if fmt in ("png", "tiff") and exif_dict:
                portable = _portable_exif(exif_dict)
                if portable is not None:
                    save_kwargs["exif"] = portable
            # Pillow drops the colour profile unless it is passed on. Without it a
            # wide-gamut phone photo (Display P3) shows the wrong colours. A profile
            # is only valid for its own colour space, so not after a change of it.
            profile = img.info.get("icc_profile")
            changes_space = (fmt == "jpeg" and img.mode == "LA") or (
                fmt == "webp" and img.mode not in ("RGB", "RGBA", "RGBX", "P")
            )
            if profile and not changes_space:
                save_kwargs["icc_profile"] = profile

            save_img.save(dest, **save_kwargs)

        # JPEG EXIF: write via piexif after the file is fully closed.
        if fmt == "jpeg" and exif_dict and preserve_exif:
            MetadataService.write_exif(dest, exif_dict)

        logger.info("Converted image", source=str(source), dest=str(dest), format=fmt)
        return dest

    def convert_video(
        self,
        source: Path,
        target_format: str,
        quality: str = "medium",
        output_dir: Path | None = None,
    ) -> Path:
        """Transcode *source* to *target_format* container using a sensible codec.

        Returns a NEW collision-free path, or *source* unchanged when the file
        is already in the target container (no-op).

        *quality* is one of ``"low"`` | ``"medium"`` | ``"high"``.

        Raises:
            ValueError   — unknown *target_format*.
            RuntimeError — ffmpeg not found or exited non-zero.
        """
        fmt = target_format.lower()
        if fmt not in _VIDEO_TARGETS:
            raise ValueError(
                f"Unsupported video_format: {target_format!r}. "
                f"Must be one of: {sorted(_VIDEO_TARGETS)}"
            )

        # No-op: already the target container.
        if source.suffix.lower() in _VIDEO_FORMAT_EXTS[fmt]:
            return source

        dest = _candidate_path(source, "." + fmt, output_dir)
        crf = str(_QUALITY_CRF.get(quality, _QUALITY_CRF["medium"]))

        video_args_template, audio_args = _VIDEO_CODECS[fmt]
        video_args = [a.replace("{crf}", crf) for a in video_args_template]

        # Map every stream this product promises to preserve, rather than
        # letting ffmpeg pick one video and one audio track by default and
        # silently drop the rest. The `?` suffix makes each optional, so a file
        # without audio or subtitles still converts. Subtitles are copied
        # through; a container that refuses them fails the conversion, and the
        # caller keeps the original — which is the correct outcome, because the
        # alternative is losing them without saying so.
        stream_map = ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-c:s", "copy"]
        cmd = (
            ["ffmpeg", "-i", str(source)] + stream_map + video_args + audio_args + ["-y", str(dest)]
        )

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=_FFMPEG_TIMEOUT_SECONDS,
            )
            if result.returncode != 0:
                logger.error("ffmpeg conversion failed", source=str(source), stderr=result.stderr)
                raise RuntimeError(f"ffmpeg exited {result.returncode}: {result.stderr[:200]}")

            logger.info("Converted video", source=str(source), dest=str(dest), format=fmt)
            return dest

        except subprocess.TimeoutExpired as exc:
            # Include the configured limit so logs reveal which threshold was hit.
            logger.error(
                "Video conversion timed out",
                source=str(source),
                timeout_seconds=exc.timeout,
            )
            raise
        except FileNotFoundError:
            raise RuntimeError("ffmpeg not found") from None

    @staticmethod
    def _load_exif(path: Path) -> dict[str, Any] | None:
        """Return a piexif-format dict for *path*, or None if unavailable.

        Delegates to the shared ``load_exif_dict`` loader so HEIC/RAW sources
        (whose EXIF lives behind pillow-heif/rawpy rather than in the raw file)
        keep their EXIF through RAW → JPEG and HEIC → JPEG conversions.
        """
        from app.services.filesystem_service import load_exif_dict

        return load_exif_dict(path)
