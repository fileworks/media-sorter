/** What a file is, by its extension: the coarse answer filters and breakdowns need. */

export type MediaKind = "photo" | "video" | "other";

/** The engine's own lists, in `backend/app/utils/media_utils.py`; a test compares them. */
const VIDEO = new Set(
  (
    "mp4 m4v mov avi mkv wmv flv f4v webm qt mpg mpeg mpe m2v m2ts mts ts 3gp 3g2 " +
    "asf divx dv mxf ogv rm rmvb vob xvid"
  ).split(" "),
);
const PHOTO = new Set(
  (
    "jpg jpeg jpe jfif png tif tiff bmp gif heic heif ico jp2 j2k jpf jpx psd svg tga webp avif " +
    "jxl raw arw cr2 cr3 crw dng erf kdc mef mrw nef nrw orf pef ptx r3d raf rw2 rwl sr2 srf " +
    "srw x3f"
  ).split(" "),
);

/** `IMG_1.JPG` → `jpeg`; one name per format, however the camera spelled it. */
export function fileFormat(path: string): string {
  const name = path.split(/[\\/]/).pop() ?? path;
  const dot = name.lastIndexOf(".");
  const extension = dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
  return extension === "jpg" || extension === "jpe" ? "jpeg" : extension;
}

export function mediaKind(path: string): MediaKind {
  const format = fileFormat(path);
  return VIDEO.has(format) ? "video" : PHOTO.has(format) ? "photo" : "other";
}
