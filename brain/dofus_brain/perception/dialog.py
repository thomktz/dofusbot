"""Dialog reader: OCR of the NPC dialog box; options are lines starting with 'N.' or 'N)'."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

import numpy as np
from PIL import Image, ImageDraw

from ..game.state import Dialog, DialogOption
from ..ocr.backends import OcrBackend
from .regions import Regions
from .allowed_area import contains, polygon_points
from ..textnorm import norm, tokens

OPTION_RE = re.compile(r"^\s*(\d{1,2})\s*[.)\-:]\s*(.+)$")
MIN_REPLY_SCORE = .73


def locate_reply_text(ocr: OcrBackend, regions: Regions, img: np.ndarray, scale: float,
                      expected: str, seen: list[dict[str, object]] | None = None,
                      reply_area: object = None, enlargement: int = 2,
                      high_contrast: bool = False, grayscale: bool = False,
                      competing: tuple[str, ...] = ()) -> tuple[float, float, str, float] | None:
    """Find a network-confirmed reply's *visible* label with OCR.

    The reply ID is authoritative for what may be selected; OCR is only used
    to find where that option is currently painted.  Click the centre of the
    exact OCR bounding box: Dofus dialogue rows are not reliably clickable at
    the panel centre on every dialogue layout.
    """
    wanted = norm(expected)
    if not wanted:
        return None
    expected_labels = [(norm(label), tokens(label)) for label in (expected, *competing) if norm(label)]
    # The two-click calibration is deliberately the *only* permitted OCR
    # area.  There are no guessed dialogue subregions or screen-wide fallbacks:
    # those can match the same words in NPC prose and click the wrong place.
    if reply_area is None:
        return None
    height, width = img.shape[:2]
    polygon = polygon_points(reply_area)
    if polygon:
        left, top = min(p[0] for p in polygon), min(p[1] for p in polygon)
        right, bottom = max(p[0] for p in polygon), max(p[1] for p in polygon)
        x, y, w, h = left, top, right - left, bottom - top
    else:
        x, y, w, h = reply_area
    reply_x0, reply_y0 = int(width * x), int(height * y)
    reply_x1, reply_y1 = int(width * (x + w)), int(height * (y + h))
    crop = img[reply_y0:reply_y1, reply_x0:reply_x1]
    if polygon and crop.size:
        # Rasterize in the crop, with the original window's exact pixel
        # vertices. This preserves the saved polygon without a full-frame copy.
        mask = Image.new("L", (crop.shape[1], crop.shape[0]), 0)
        ImageDraw.Draw(mask).polygon([
            (round(px * (width - 1)) - reply_x0, round(py * (height - 1)) - reply_y0)
            for px, py in polygon
        ], fill=255)
        crop = crop.copy()
        crop[np.asarray(mask) == 0] = 0
    candidates = [(f"configured_dialogue_area_{enlargement}x", crop,
                   reply_x0, reply_y0, enlargement)]

    # Keep every credible candidate rather than returning the first/best OCR
    # string.  A reply label often also occurs in dialogue prose.  Actual
    # option buttons are drawn below the prose; among otherwise equivalent
    # text matches, their OCR baseline is therefore the safe tie-breaker.
    matches: list[tuple[float, object, int, int]] = []
    for region_name, crop, ox, oy, enlargement in candidates:
        if crop.size == 0:
            continue
        source = crop if enlargement == 1 else np.repeat(np.repeat(crop, enlargement, axis=0), enlargement, axis=1)
        if grayscale:
            source = np.asarray(Image.fromarray(source[..., :3]).convert("L"))
            region_name += "_grayscale"
        if high_contrast:
            # Enhance light text across the entire user-selected area; never
            # introduce an extra guessed dialogue rectangle.
            gray = np.asarray(source[..., :3], dtype=np.float32).mean(axis=2)
            binary = np.where(gray > 160, 255, 0).astype(np.uint8)
            source = np.repeat(binary[:, :, None], 3, axis=2)
            region_name += "_high_contrast"
        recognized_lines = ocr.recognize(source)
        # OCR can split one wrapped reply into multiple lines.  Keep the
        # individual lines too, but join neighbouring, left-aligned lines.
        combined = list(recognized_lines)
        for first, second in zip(recognized_lines, recognized_lines[1:]):
            ax0, ay0, ax1, ay1 = first.box
            bx0, by0, bx1, by1 = second.box
            height1, height2 = ay1 - ay0, by1 - by0
            line_height = min(height1, height2)
            if (line_height > 0 and max(height1, height2) <= line_height * 1.6
                    and 0 <= by0 - ay1 <= line_height * .8 and abs(ax0 - bx0) <= line_height * 1.5):
                joined = f"{first.text} {second.text}"
                similarity = SequenceMatcher(None, wanted, norm(joined)).ratio()
                if similarity <= max(SequenceMatcher(None, wanted, norm(part.text)).ratio()
                                     for part in (first, second)) + .025:
                    continue
                combined.append(type(first)(joined,
                    (min(ax0, bx0), ay0, max(ax1, bx1), by1), min(first.conf, second.conf)))
        for recognized in combined:
            if enlargement == 1:
                line = recognized
            else:
                x0, y0, x1, y1 = recognized.box
                line = type(recognized)(recognized.text,
                                        (x0 / enlargement, y0 / enlargement, x1 / enlargement, y1 / enlargement),
                                        recognized.conf)
            if polygon and not contains(polygon, (ox + (line.box[0] + line.box[2]) / 2) / width,
                                        (oy + (line.box[1] + line.box[3]) / 2) / height):
                continue
            if seen is not None:
                seen.append({"region": region_name, "text": line.text, "confidence": round(float(line.conf), 3)})
            actual = norm(line.text)
            if not actual:
                continue
            actual_tokens = tokens(line.text)
            scores = []
            for label, label_tokens in expected_labels:
                overlap = len(label_tokens & actual_tokens) / max(1, len(label_tokens | actual_tokens))
                sequence = SequenceMatcher(None, label, actual).ratio()
                text_contains = label in actual or (actual in label and len(actual) >= max(8, len(label) * .6))
                scores.append(max(sequence,
                    overlap + (0.18 if label_tokens and label_tokens <= actual_tokens else 0.0),
                    1.0 if text_contains else 0.0))
            text_score = scores[0]
            if len(scores) > 1 and text_score <= max(scores[1:]) + .07:
                continue
            # Vision's confidence is useful as a tiebreaker, but it should
            # never turn an exact French option label into a rejection.
            score = 0.85 * text_score + 0.15 * max(0.0, min(1.0, float(line.conf)))
            if score >= MIN_REPLY_SCORE:
                matches.append((score, line, ox, oy))
    if not matches:
        return None
    best_score = max(match[0] for match in matches)
    # Retain only text matches that are genuinely comparable with the best
    # one, then select the lowest visible line.  This avoids a copy of the
    # reply in the NPC paragraph stealing the click, without making a
    # different reply button win merely because it is lower on screen.
    comparable = [match for match in matches if match[0] >= best_score - 0.07]
    best = max(comparable, key=lambda match: (
        match[3] + (match[1].box[1] + match[1].box[3]) / 2,  # type: ignore[union-attr]
        match[0],
    ))
    score, line, ox, oy = best
    x0, y0, x1, y1 = line.box  # type: ignore[union-attr]
    return ((ox + (x0 + x1) / 2) / scale, (oy + (y0 + y1) / 2) / scale,
            str(line.text), round(float(score), 3))

def parse_options(lines: list[str]) -> list[DialogOption]:
    out = []
    for ln in lines:
        m = OPTION_RE.match(ln)
        if m:
            out.append(DialogOption(int(m.group(1)), m.group(2).strip()))
    return out


class DialogReader:
    def __init__(self, ocr: OcrBackend, regions: Regions):
        self.ocr = ocr
        self.r = regions

    def read(self, img: np.ndarray, scale: float = 1.0) -> Dialog:
        npc_lines = self.ocr.recognize(self.r.crop(img, "dialog_npc"))
        text_lines = self.ocr.recognize(self.r.crop(img, "dialog_text"))
        # Reply text/positions must never be inferred from this legacy fixed
        # rectangle. Native reply clicks use ``locate_reply_text`` with the
        # one user-saved two-click area instead. Returning no fixed-crop
        # options also prevents an older screen-planner path from clicking a
        # region the operator did not explicitly choose.
        options, points = [], {}
        npc = " ".join(l.text for l in npc_lines).strip() or None
        text = " ".join(l.text for l in text_lines).strip()
        return Dialog(npc=npc, text=text, options=options, option_points=points)
