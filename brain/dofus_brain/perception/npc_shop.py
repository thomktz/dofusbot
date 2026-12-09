"""Verify exact inventory targets in the NPC shop before committing a purchase."""
from __future__ import annotations

import re
import shutil
import subprocess
from io import BytesIO
import numpy as np
from PIL import Image, ImageOps
from ..textnorm import norm
from ..ocr.backends import OcrLine

SHOP_READER_VERSION = 3


class NpcPurchaseUnavailable(ValueError):
    """The shop cannot be verified and no purchase has been submitted."""


def _read_crop(image: np.ndarray, *, digits: bool = False) -> str:
    exe = shutil.which("tesseract")
    if not exe or not image.size:
        return ""
    gray = ImageOps.invert(ImageOps.autocontrast(Image.fromarray(image).convert("L")))
    gray = ImageOps.expand(gray.resize((gray.width * 4, gray.height * 4)), 18, fill=255)
    with BytesIO() as data:
        gray.save(data, format="PNG")
        try:
            whitelist = ["-c", "tessedit_char_whitelist=0123456789"] if digits else []
            result = subprocess.run([exe, "stdin", "stdout", "--psm", "7", *whitelist],
                                    input=data.getvalue(), capture_output=True, timeout=4, check=True)
        except (OSError, subprocess.SubprocessError):
            return ""
    return result.stdout.decode().strip()


def _read_number(image: np.ndarray) -> int | None:
    label = _read_crop(image, digits=True).replace(" ", "")
    return int(label) if label.isdecimal() else None


def _point(line: OcrLine) -> tuple[float, float]:
    x0, y0, x1, y1 = line.box
    return (x0 + x1) / 2, (y0 + y1) / 2


def shop_item(lines: list[OcrLine], name: str) -> tuple[float, float] | None:
    labels = [norm(line.text) for line in lines]
    if not any(label.startswith(("boutique", "marchand", "shop")) for label in labels):
        return None
    matches = [line for line, label in zip(lines, labels) if label == norm(name)]
    return _point(matches[0]) if len(matches) == 1 else None


def shop_buy_row(lines: list[OcrLine], image: np.ndarray, name: str) -> tuple[tuple[float, float], int, int] | None:
    """Locate a Magasin row and read the row's CTA, quantity and price as one unit."""
    buy_tabs = [line for line in lines if norm(line.text) in {"acheter", "buy"}]
    sell_tabs = [line for line in lines if norm(line.text) in {"vendre", "sell"}]
    tabs = [(a, b) for a in buy_tabs for b in sell_tabs
            if abs(_point(a)[1] - _point(b)[1]) <= max(6, a.box[3] - a.box[1])
            and 0 < _point(b)[0] - _point(a)[0] < image.shape[1] / 5]
    if len(tabs) != 1:
        return None
    buy, sell = tabs[0]
    ax, ay = _point(buy)
    bx, _ = _point(sell)
    rows = [line for line in lines if re.sub(r"^[^\w]+", "", norm(line.text)) == norm(name) and _point(line)[1] > ay
            and ax - 3 * (bx - ax) < _point(line)[0] < ax]
    if len(rows) != 1:
        return None
    name_line = rows[0]
    cy = round(_point(name_line)[1])
    start = round(bx)
    stop = min(image.shape[1], round(bx + 3.25 * (bx - ax)))
    pad = max(4, round((buy.box[3] - buy.box[1]) * .72))
    strip = image[max(0, cy - pad):cy + pad, start:stop, :3].astype(np.int16)
    if not strip.size:
        return None
    red, green, blue = np.moveaxis(strip, -1, 0)
    highlights = np.where(((green > 95) & (red >= .65 * green) & (green > 1.9 * blue)).mean(axis=0) > .58)[0]
    segments = [part for part in np.split(highlights, np.where(np.diff(highlights) > pad)[0] + 1)
                if part.size >= pad * 4]
    if len(segments) != 1:
        return None
    left = start + segments[0][0]
    width = segments[0][-1] - segments[0][0] + 1
    # Align to the green row CTA in the current layout. The quantity field
    # and price sit before the two stepper buttons on the same row.
    y0, y1 = max(0, cy - pad - 3), cy + pad + 3
    quantities = image[y0:y1, round(left - 1.64 * width):round(left - 1.28 * width)]
    prices = image[y0:y1, round(left - 3.46 * width):round(left - 2.46 * width)]
    quantity, price = _read_number(quantities), _read_number(prices)
    if quantity is None or price is None:
        return None
    return ((float(left + width / 2), float(cy)), quantity, price)


def verified_buy_button(lines: list[OcrLine], name: str, quantity: int,
                        max_unit_price: int) -> tuple[tuple[float, float], int] | None:
    """Require the purchase panel to state the item, quantity, and total."""
    titles = [line for line in lines if norm(line.text).startswith((
        "confirmer l'achat", "confirmation d'achat", "confirm purchase"))]
    if len(titles) != 1:
        return None
    title_x, title_y = _point(titles[0])
    panel = [line for line in lines if abs(_point(line)[0] - title_x) < 280
             and 0 < _point(line)[1] - title_y < 290]
    labels = [norm(line.text) for line in panel]
    target = norm(name)
    if not any(label == target or re.fullmatch(re.escape(target) + r"\s+[x×]\s*\d+", label) for label in labels):
        return None
    quantities = {int(match[1]) for label in labels for match in
                  re.finditer(r"(?:[x×]|quantite\s*:)\s*(\d+)\b", label)}
    prices = {int(match[1].replace(" ", "")) for label in labels if
              (match := re.fullmatch(r"(?:prix\s+total|total)\s*:\s*([\d ]+)\s*(?:kamas|k)?", label))}
    if quantities != {quantity} or len(prices) != 1 or not 0 < next(iter(prices)) <= max_unit_price * quantity:
        return None
    buttons = [line for line, label in zip(panel, labels) if label in {"acheter", "valider", "buy", "confirm"}]
    return (_point(buttons[0]), next(iter(prices))) if len(buttons) == 1 else None


def shop_confirmation(lines: list[OcrLine], image: np.ndarray, name: str, quantity: int,
                      unit_price: int) -> tuple[float, float] | None:
    """Verify the Magasin modal's separate item, count, and unit-price fields."""
    labels = [line for line in lines if norm(line.text).strip(": ") in {"prix unitaire", "unit price"}]
    if len(labels) != 1:
        return None
    x, y, _, bottom = labels[0].box
    scale = bottom - y

    def crop(left, top, right, bottom):
        x0, x1 = round(x + left * scale), round(x + right * scale)
        y0, y1 = round(y + top * scale), round(y + bottom * scale)
        return image[max(0, y0):y1, max(0, x0):x1]

    title = re.sub(r"[^a-z ]+", " ", norm(_read_crop(crop(4.4, -7.9, 22.5, -5.8))))
    if " ".join(title.split()) not in {"confirmation d achat", "confirmation achat", "confirm purchase"}:
        return None
    if norm(_read_crop(crop(2.8, -4.25, 16, -1.9))) != norm(name):
        return None
    if _read_number(crop(24.1, -4.25, 26.4, -1.9)) != quantity:
        return None
    if _read_number(crop(24.2, -.25, 25.9, 1.24)) != unit_price:
        return None
    return _confirmation_button(crop(13.5, 3, 26.5, 5.4), round(x + 13.5 * scale), round(y + 3 * scale))


def shop_confirmation_candidate(lines: list[OcrLine], image: np.ndarray):
    """Return one live modal candidate for semantic verification when OCR fields are incomplete."""
    labels = [line for line in lines if norm(line.text).strip(": ") in {"prix unitaire", "unit price"}]
    if len(labels) != 1:
        return None
    x, y, _, bottom = labels[0].box
    scale = bottom - y
    x0, y0 = round(x + 13.5 * scale), round(y + 3 * scale)
    point = _confirmation_button(image[y0:round(y + 5.4 * scale), x0:round(x + 26.5 * scale)], x0, y0)
    if point is None:
        return None
    panel = image[max(0, round(y - 8.5 * scale)):round(y + 6.4 * scale),
                  max(0, round(x - 1.7 * scale)):round(x + 28.5 * scale)]
    return point, panel


def _confirmation_button(button: np.ndarray, x0: int, y0: int) -> tuple[float, float] | None:
    if not button.size:
        return None
    red, green, blue = np.moveaxis(button[..., :3].astype(np.int16), -1, 0)
    ys, xs = np.where((green > 95) & (red >= .65 * green) & (green > 1.9 * blue))
    if len(xs) < button.shape[0] * button.shape[1] / 3:
        return None
    return (x0 + (xs.min() + xs.max()) / 2, y0 + (ys.min() + ys.max()) / 2)
