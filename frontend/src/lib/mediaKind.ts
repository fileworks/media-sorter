/** What a file is, by its extension: the coarse answer filters and breakdowns need. */

export type MediaKind = "photo" | "video" | "other";

const VIDEO = new Set(
  "mp4 mov m4v avi mkv mts m2ts 3gp 3g2 mpg mpeg wmv webm flv ts vob".split(" "),
);
const PHOTO = new Set(
  (
    "jpg jpeg jpe png heic heif gif webp tif tiff bmp avif jxl " +
    "raw dng cr2 cr3 nef nrw arw srf sr2 orf rw2 raf pef srw x3f"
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
