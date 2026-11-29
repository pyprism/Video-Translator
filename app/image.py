"""Image translation: OCR -> translate -> erase original text -> draw translated text."""
import re
import threading
import warnings
from pathlib import Path

import cv2
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, features

from . import config, glossary, pipeline
from .languages import Lang

# Harmless noise from EasyOCR's use of torch on CPU / Apple silicon
warnings.filterwarnings("ignore", message=r"torch\.quantize_per_tensor")
warnings.filterwarnings("ignore", message=r"'pin_memory' argument is set as true")

NUMBERED = re.compile(r"^\s*(\d+)\s*[.)\]:-]\s*(.*)$")

# a block made only of web addresses, e-mail addresses and @handles is never translated
ADDRESS = (r"(?:https?://\S+|www\.\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|@\w+"
           r"|(?:[a-z0-9-]+\.)+(?:com|org|net|io|co|bd|info|edu|gov|app|dev)(?:/\S*)?)")
ADDRESSES_ONLY = re.compile(rf"\s*(?:{ADDRESS}[\s,;|]*)+", re.IGNORECASE)
NAME_WORDS = 3          # an unchanged result this short is taken to be a brand or personal name

MIN_FONT = 8
LINE_GAP = 1.4          # Indic and Arabic marks need taller lines than Latin
DIFF_THRESH = 40        # colour distance from background that counts as "text"
BOX_PAD = 3


class Ocr:
    """Lazy, thread-safe EasyOCR reader (CPU)."""
    _lock = threading.Lock()
    _reader = None

    @classmethod
    def read(cls, img: np.ndarray) -> list[tuple[list, str]]:
        with cls._lock:
            if cls._reader is None:
                import easyocr
                cls._reader = easyocr.Reader(config.OCR_LANGS, gpu=False, verbose=False)
            # paragraph=True merges nearby lines into one block -> better translation context
            return [(box, text) for box, text in cls._reader.readtext(img, paragraph=True)]


def font_path(lang: Lang) -> str:
    """FONT_PATH override, else a cached/downloaded Noto font (includes Latin), else a system one."""
    if config.FONT_PATH:
        return config.FONT_PATH
    local = config.DATA_DIR / "fonts" / f"{lang.font}.ttf"
    if local.exists():
        return str(local)
    url = (f"https://github.com/google/fonts/raw/main/ofl/{lang.font.lower()}/"
           f"{lang.font}%5Bwdth%2Cwght%5D.ttf")
    try:
        r = httpx.get(url, follow_redirects=True, timeout=60)
        r.raise_for_status()
        local.parent.mkdir(parents=True, exist_ok=True)
        tmp = local.with_suffix(".part")
        tmp.write_bytes(r.content)
        tmp.replace(local)
        return str(local)
    except (httpx.HTTPError, OSError):
        system = Path(f"/usr/share/fonts/truetype/noto/{lang.font}-Regular.ttf")
        if system.exists():
            return str(system)
    raise RuntimeError(f"No font for {lang.name}. Set FONT_PATH to a suitable .ttf file")


def translate_blocks(texts: list[str], lang: Lang) -> list[tuple[str | None, bool]]:
    """One Ollama call for all blocks (shared context), then single calls for the ones that failed.

    Returns (translation, failed) per block. A translation of None means "leave the original as it is".
    """
    out: list[tuple[str | None, bool]] = [(None, False)] * len(texts)
    wanted = [i for i, t in enumerate(texts) if not ADDRESSES_ONLY.fullmatch(t)]
    if not wanted:
        return out
    def ask(batch: list[str]) -> dict[int, str]:
        listing = "\n".join(f"{n + 1}. {t}" for n, t in enumerate(batch))
        prompt = (f"Translate each numbered text from an image into natural, fluent {lang.name}, written in "
                  "its native script. Keep it concise since it must fit in the same space. Keep numerals as "
                  "digits, and keep brand names, URLs and emails unchanged. Output exactly one line per item "
                  "in the form 'N. translation', same numbering, nothing else. "
                  + glossary.hint(listing, lang) + "\n\n" + listing)
        return {int(m[1]) - 1: m[2].strip()
                for line in pipeline.ollama_chat(prompt).splitlines() if (m := NUMBERED.match(line))}

    def unchanged(source: str, result: str) -> bool:
        return result.casefold() == source.casefold()

    def may_be_name(source: str) -> bool:
        # a glossary word is an ordinary word we know the translation of
        return len(source.split()) <= NAME_WORDS and not glossary.hint(source, lang)

    found = ask([texts[i] for i in wanted])
    context = " ".join(texts)
    for n, i in enumerate(wanted):
        source, result = texts[i], found.get(n, "")
        if unchanged(source, result):
            if lang.matches(source):        # already in the target language
                continue
            if may_be_name(source):
                # a short label can be echoed by mistake, so ask once more on its own
                result = ask([source]).get(0, "")
                if unchanged(source, result):
                    continue
        if not lang.matches(result) or unchanged(source, result):
            result = pipeline.translate(source, context, lang)
            if unchanged(source, result) and (may_be_name(source) or lang.matches(source)):
                continue
        ok = lang.matches(result) and not unchanged(source, result)
        out[i] = (result, False) if ok else (None, True)
    return out


def load_image(src: Path) -> np.ndarray:
    """BGR pixels. Transparent pictures are flattened onto a background their content shows up on."""
    with Image.open(src) as probe:
        transparent = probe.has_transparency_data
    if not transparent:
        arr = cv2.imdecode(np.fromfile(src, np.uint8), cv2.IMREAD_COLOR)      # applies EXIF rotation
        if arr is None:
            raise RuntimeError("Could not decode image")
        return arr
    with Image.open(src) as img:
        rgba = ImageOps.exif_transpose(img).convert("RGBA")
    pixels = np.asarray(rgba)
    visible = pixels[..., 3] > 128
    light = visible.any() and float((pixels[..., :3][visible] @ [0.299, 0.587, 0.114]).mean()) > 170
    background = Image.new("RGBA", rgba.size, (32, 32, 32, 255) if light else (255, 255, 255, 255))
    return cv2.cvtColor(np.asarray(Image.alpha_composite(background, rgba).convert("RGB")), cv2.COLOR_RGB2BGR)


def _bbox(box: list, w: int, h: int) -> tuple[int, int, int, int]:
    xs, ys = [p[0] for p in box], [p[1] for p in box]
    return (max(0, int(min(xs))), max(0, int(min(ys))), min(w, int(max(xs)) + 1), min(h, int(max(ys)) + 1))


def erase_text(img: np.ndarray, boxes: list[tuple[int, int, int, int]]) -> tuple[np.ndarray, list[tuple]]:
    """Inpaint text pixels inside each box. Returns (cleaned image, text colour per box)."""
    h, w = img.shape[:2]
    mask = np.zeros((h, w), np.uint8)
    colors = []
    for x0, y0, x1, y1 in boxes:
        ox0, oy0, ox1, oy1 = max(0, x0 - BOX_PAD), max(0, y0 - BOX_PAD), min(w, x1 + BOX_PAD), min(h, y1 + BOX_PAD)
        region = img[oy0:oy1, ox0:ox1].astype(np.int16)
        ring = np.ones(region.shape[:2], bool)
        ring[y0 - oy0:y1 - oy0, x0 - ox0:x1 - ox0] = False
        # background = median of pixels just outside the box (fallback: whole padded region)
        bg = np.median(region[ring], axis=0) if ring.any() else np.median(region.reshape(-1, 3), axis=0)
        dist = np.linalg.norm(region - bg, axis=2)
        text_px = (dist > DIFF_THRESH) & ~ring
        if text_px.any():
            color = tuple(int(c) for c in np.median(region[text_px], axis=0))[::-1]  # BGR -> RGB
        else:
            lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
            color = (0, 0, 0) if lum > 128 else (255, 255, 255)
        colors.append(color)
        mask[oy0:oy1, ox0:ox1][text_px] = 255
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8), iterations=2)
    return cv2.inpaint(img, mask, 3, cv2.INPAINT_TELEA), colors


def wrap(text: str, font: ImageFont.FreeTypeFont, max_w: float) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and font.getlength(trial) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def fit_text(text: str, path: str, w: int, h: int) -> tuple[ImageFont.FreeTypeFont, list[str], int]:
    """Largest font size whose wrapped text fits in w x h (falls back to MIN_FONT, may overflow)."""
    for size in range(max(MIN_FONT, min(h, 120)), MIN_FONT - 1, -1):
        font = ImageFont.truetype(path, size)
        lines = wrap(text, font, w)
        lh = int(size * LINE_GAP)
        if len(lines) * lh <= h and all(font.getlength(line) <= w for line in lines):
            return font, lines, lh
    font = ImageFont.truetype(path, MIN_FONT)
    return font, wrap(text, font, w), int(MIN_FONT * LINE_GAP)


def draw_text(img: Image.Image, items: list[tuple[tuple, str, tuple]], path: str) -> None:
    d = ImageDraw.Draw(img)
    for (x0, y0, x1, y1), text, color in items:
        font, lines, lh = fit_text(text, path, x1 - x0, y1 - y0)
        y = y0 + ((y1 - y0) - len(lines) * lh) / 2
        for line in lines:
            x = x0 + ((x1 - x0) - font.getlength(line)) / 2
            d.text((x, y), line, font=font, fill=color)
            y += lh


def translate_image(src: Path, out: Path, lang: Lang, update) -> list[dict]:
    """Write a PNG with translated text to `out`. Returns regions [{text, translated}]."""
    if not features.check("raqm"):
        raise RuntimeError("Pillow built without libraqm: complex scripts would render wrongly. "
                           "Install libraqm/libfribidi or reinstall Pillow from a wheel")
    update("Reading text", 0.1)
    arr = load_image(src)
    h, w = arr.shape[:2]

    found = [(_bbox(box, w, h), text.strip()) for box, text in Ocr.read(arr)]
    found = [(b, t) for b, t in found
             if any(c.isalpha() for c in t) and b[2] - b[0] > 4 and b[3] - b[1] > 4]
    if not found:
        raise RuntimeError("No text found in the image")

    boxes, texts = [b for b, _ in found], [t for _, t in found]
    update("Translating", 0.5)
    results = translate_blocks(texts, lang)
    if all(failed for _, failed in results):
        raise RuntimeError(f"Translation produced no {lang.name} text")
    path = font_path(lang)

    update("Drawing", 0.9)
    replaced = [(box, result) for box, (result, _) in zip(boxes, results) if result is not None]
    clean, colors = erase_text(arr, [box for box, _ in replaced]) if replaced else (arr, [])
    img = Image.fromarray(cv2.cvtColor(clean, cv2.COLOR_BGR2RGB))
    draw_text(img, [(box, text, color) for (box, text), color in zip(replaced, colors)], path)
    img.save(out, "PNG")
    return [{"text": t, "translated": t if result is None else result, "skipped": failed}
            for t, (result, failed) in zip(texts, results)]
