"""The pictures of single rows and numbers: `row_pictures` and `close_ups` for the AI, `one_number` and `whole_rows` for people."""
import cv2
import numpy as np

from app.workers.images import Image, clean
from app.workers.ink import PITCH, Ink, Span, around_number, dark_parts, pieces
from app.workers.layout import COUNTS, Block, upright_lines


def row_pictures(page: Image, b: Block, shift: float) -> dict[str, Image]:
    """The printed label beside its number, for each row. The number is cut wide on the right, because corrections are
    often written beside a crossed-out number."""
    shift = max(0.0, shift)
    out = {}
    for field, c in zip(b.fields, b.centers, strict=True):
        label = page[max(0, int(c - 0.75 * b.pitch)): int(c + 0.65 * b.pitch), b.label[0]: b.label[1]]
        number = page[max(0, int(c + shift - 0.7 * b.pitch)): int(c + shift + 0.8 * b.pitch), b.number[0]: b.right]
        h = max(label.shape[0], number.shape[0])
        out[field] = np.hstack([pad(label, h), np.full((h, 14, 3), 255, np.uint8), pad(number, h)])
    return out


def one_number(page: Image, b: Block, seen: Ink) -> dict[str, Image]:
    """One small picture per number for people, like a captcha: the pen marks with room around them, wherever they are in
    the row. If no number is found, only its box. The rows above and below are paler. Nothing is erased: digits spill
    over the lines, and a 3 without its lower curve reads as a 2.
    A small picture that may be wrong is worse than a large one: when writing of the row is outside the picture, people
    see the whole row, and when the rows or the column may be wrong, the whole table."""
    out = {}
    cleaned = clean(page, 0.85)
    text_end = b.text_end if seen.left else None
    centers = [c + max(0.0, seen.shift) for c in b.centers]
    places = [around_number(page, b, center, text_end) for center in centers]
    unsure = unsure_rows(page, cleaned, b, seen, places)
    crossed = crossed_rows(cleaned, b)
    for i, (field, c, center, found, doubt) in enumerate(zip(b.fields, b.centers, centers, places, unsure, strict=True)):
        written, _ = pieces(cleaned, b, center)
        if doubt:
            out[field] = whole_table(page, b, center)
        elif crossed[i]:
            out[field] = along_the_line(page, b, crossed, i)
        elif found is None and inside(written, b, found):
            out[field] = empty_box(page, b, c, text_end)
        elif found and inside(written, b, found) and field not in seen.empty and any(
                x < found[1] and end > found[0] for x, end, _ in written):
            ours = min((x for x, end, _ in written if end > found[0]), default=found[0])
            left = min(after_name(b, found[0]), max(found[0], int(ours - 0.1 * b.pitch)))  # a whole number comes first
            out[field] = only_row(page, center, b.pitch, left, found[1])
        else:
            out[field] = wide_picture(page, b, center, written)
    return out


def column_fits(page: Image, b: Block) -> bool:
    """No printed border stands between the labels and the box, and the box of a count is not as wide as another table's."""
    lines = upright_lines(page, b.centers[0] - 0.4 * b.pitch, b.centers[-1] + 0.4 * b.pitch, b.pitch, 2.3, 0.8)
    missed = any(b.label[0] + 3.2 * b.pitch < x < b.number[0] - 0.3 * b.pitch for x in lines)
    return not missed and (b.fields != COUNTS or b.number[1] - b.number[0] < 8.5 * b.pitch)


def between_lines(cleaned: Image, b: Block, c: float, found: tuple[int, int] | None) -> bool:
    """Whether the printed lines above and below the row are where they should be, near the number. Lines too pale to be
    seen say nothing."""
    fit = wrong = 0
    width = b.number[1] - b.number[0]
    top = max(0, int(c - 1.1 * b.pitch))
    for i in range(8):
        x = b.number[0] + i * width // 8
        if found and not found[1] - 3 * b.pitch <= x <= found[1]:
            continue
        end = min(b.number[1], max(x + int(1.6 * b.pitch), b.number[0] + (i + 1) * width // 8))
        dark = cv2.dilate(dark_parts(cleaned[top: int(c + 1.1 * b.pitch), x:end]), np.ones((3, 1), np.uint8))
        line = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, int(max(8, 0.8 * b.pitch))), np.uint8)) > 0
        at = (np.flatnonzero(line.mean(1) > 0.5) + top - c) / b.pitch
        above, below = bool((np.abs(at + 0.5) < 0.26).any()), bool((np.abs(at - 0.5) < 0.26).any())
        fit += above and below
        wrong += not above and not below and bool((np.abs(at) < 0.9).any())
    return wrong <= fit


def inside(written: list[Span], b: Block, found: tuple[int, int] | None) -> bool:
    """Whether all writing of the row is inside the small picture, and none of it is cut by its left or right edge."""
    room = 0.03 * b.pitch
    if found is None:
        digits = sum(end - x for x, end, h in written if 0.3 * PITCH < h < 0.7 * PITCH and end - x < b.pitch)
        beside = any(end < b.number[0] - 0.2 * b.pitch or end > b.number[1] + 0.1 * b.pitch for x, end, _ in written)
        return not beside and digits <= 0.6 * b.pitch
    left, right = found
    return right - left <= 7.5 * b.pitch and not any(
        x < left - room or end > right + room or (x < right - 0.1 * b.pitch and end >= right - 1) for x, end, _ in written)


def empty_box(page: Image, b: Block, center: float, text_end: int | None) -> Image:
    """The box between its printed lines with a small edge, for a row without a number of its own. The digits of the rows
    around it nearly vanish: they would look like part of the answer. A very wide box gets a higher edge, so that a phone
    does not shrink it to a thread."""
    x0 = after_name(b, max(b.label[0], (b.number[0] if text_end is None else text_end) - 0.3 * b.pitch))
    x1 = min(b.right, int(b.number[1] + 0.3 * b.pitch))
    column = dark_parts(clean(page, 0.85)[:, b.number[0]: b.number[1]])
    line = cv2.morphologyEx(column, cv2.MORPH_OPEN, np.ones((1, int(1.5 * b.pitch)), np.uint8)).astype(bool).mean(1)
    borders = []
    for side in (-0.5, 0.5):
        low = max(0, int(center + (side - 0.2) * b.pitch))
        near = line[low: int(center + (side + 0.2) * b.pitch)]
        borders.append(low + int(near.argmax()) if near.size and near.max() > 0.3 else int(center + side * b.pitch))
    half = max(0.62 * b.pitch, min((x1 - x0) / 10, 2.5 * b.pitch))
    top = max(0, int(sum(borders) / 2 - half))
    cut = page[top: int(sum(borders) / 2 + half), x0:x1].astype(np.float32)
    y = np.arange(cut.shape[0]) + top
    away = np.maximum(borders[0] - y, y - borders[1])  # beyond the printed lines
    clear = np.clip(1.5 - away / (0.06 * b.pitch), 0.08, 1)[:, None, None].astype(np.float32)
    return (255 - (255 - cut) * clear).astype(np.uint8)


def only_row(page: Image, c: float, pitch: float, x0: int, x1: int) -> Image:
    top = max(0, int(c - 0.85 * pitch))
    cut = page[top: int(c + 0.85 * pitch), x0:x1].astype(np.float32)
    away = np.abs(np.arange(cut.shape[0]) + top - c)
    clear = np.clip((0.65 * pitch - away) / (0.1 * pitch), 0, 1)[:, None, None].astype(np.float32)
    return (cut * clear + (255 - (255 - cut) * 0.5) * (1 - clear)).astype(np.uint8)


def after_name(b: Block, x: float) -> int:
    """Volunteers must not see whose votes they read. The counts have no names, only what is counted."""
    return int(x) if b.fields == COUNTS else max(int(x), min(b.text_end, b.number[0]))


def whole_row(page: Image, b: Block, c: float, written: list[Span]) -> Image:
    """The whole box and the paper beside it, with everything written there, but without the printed name."""
    first = min([x - 0.5 * b.pitch for x, _, _ in written if x < b.number[0]], default=b.number[0])
    return only_row(page, c, b.pitch, after_name(b, max(b.label[0], min(first, b.number[0] - 0.3 * b.pitch))), b.right)


def wide_picture(page: Image, b: Block, c: float, written: list[Span]) -> Image:
    """The right part of the row, if all writing is in it: a phone shows it at once. A longer picture slides there, and
    then the first digit may be out of sight."""
    left = int(b.right - 8.3 * b.pitch)
    if not written or min(x for x, _, _ in written) - 0.5 * b.pitch < left:
        return whole_row(page, b, c, written)
    return only_row(page, c, b.pitch, after_name(b, max(b.label[0], left)), b.right)


def whole_rows(page: Image, b: Block, seen: Ink) -> dict[str, Image]:
    """What a volunteer gets who asks for the whole row. (`close_ups` have the printed names; they are for the AI.)"""
    cleaned = clean(page, 0.85)
    centers = [c + max(0.0, seen.shift) for c in b.centers]
    unsure = unsure_rows(page, cleaned, b, seen, [None] * len(centers))
    crossed = crossed_rows(cleaned, b)
    return {f: whole_table(page, b, centers[i]) if unsure[i] else along_the_line(page, b, crossed, i) if crossed[i]
            else whole_row(page, b, centers[i], pieces(cleaned, b, centers[i])[0]) for i, f in enumerate(b.fields)}


def straight(xs: np.ndarray, ys: np.ndarray) -> bool:
    """Whether the points are on one line, about as thick as a pen's."""
    if len(xs) < 20:
        return False
    across = np.linalg.svd(np.stack([xs - xs.mean(), ys - ys.mean()]), compute_uv=False)[1] / len(xs) ** 0.5
    return bool(across < 0.045 * PITCH)


def only_long_lines(cleaned: Image, b: Block, c: float, others: int = 0) -> bool:
    """Whether all that is written in a box is a slanting line that goes on into the row above or below. It may cross out
    several boxes, or lead to a number written elsewhere. `others`: how many other marks there may be."""
    f = PITCH / b.pitch
    row = cleaned[max(0, int(c - 0.6 * b.pitch)): int(c + 0.6 * b.pitch), b.number[0]: b.number[1]]
    dark = dark_parts(cv2.resize(row, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC))
    inner = dark[int(0.25 * PITCH): -int(0.25 * PITCH), int(0.12 * PITCH): -int(0.12 * PITCH)]  # between the printed lines
    _, label, stats, _ = cv2.connectedComponentsWithStats(inner)
    crossing, other = False, 0
    for n, (x, _, w, h, area) in enumerate(stats[1:], 1):
        if h < 0.25 * PITCH or area < 60 or (w < 0.15 * PITCH and min(x, inner.shape[1] - x - w) < 0.25 * PITCH):
            continue  # a dash, a speck, a border
        ys, xs = np.nonzero(label == n)
        tip = xs[np.argmin(ys)]  # two lines may meet in the box
        arms = [(xs, ys)] if straight(xs, ys) else [(xs[side], ys[side]) for side in (xs <= tip, xs >= tip)]
        if not all(straight(x_, y_) and np.ptp(x_) > 0.3 * np.ptp(y_) > 0.15 * PITCH for x_, y_ in arms):
            other += 1
        else:
            crossing |= h > 0.9 * inner.shape[0]
    return crossing and other <= others


def crossed_rows(cleaned: Image, b: Block) -> list[bool]:
    sure = [only_long_lines(cleaned, b, c) for c in b.centers]
    beside = [any(sure[max(0, i - 1): i + 2]) for i in range(len(sure))]  # the same line goes on, maybe with a stray stroke
    return [s or (near and only_long_lines(cleaned, b, c, 1)) for s, near, c in zip(sure, beside, b.centers, strict=True)]


def along_the_line(page: Image, b: Block, crossed: list[bool], i: int) -> Image:
    """All rows a long line runs through, and one more at each end. The row asked for is in full colour between two
    brackets on added paper; the others are a little paler, and can still be read."""
    first = next((k + 1 for k in range(i, -1, -1) if not crossed[k]), 0)
    last = next((k - 1 for k in range(i, len(b.centers)) if not crossed[k]), len(b.centers) - 1)
    top = max(0, int(b.centers[first] - 1.6 * b.pitch))
    left = after_name(b, max(b.label[0], b.number[0] - 0.3 * b.pitch))
    cut = page[top: int(b.centers[last] + 1.6 * b.pitch), left: min(b.right, int(b.number[1] + 0.5 * b.pitch))].astype(np.float32)
    away = np.abs(np.arange(cut.shape[0]) + top - b.centers[i])
    clear = np.clip((0.65 * b.pitch - away) / (0.1 * b.pitch), 0, 1)[:, None, None].astype(np.float32)
    paler = (cut * clear + (255 - (255 - cut) * 0.65) * (1 - clear)).astype(np.uint8)
    side, y, half = int(0.45 * b.pitch), int(b.centers[i]) - top, int(0.5 * b.pitch)
    out = cv2.copyMakeBorder(paler, 0, 0, side, side, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    for edge, inwards in ((int(0.2 * side), 1), (out.shape[1] - 1 - int(0.2 * side), -1)):
        points = [(edge + inwards * int(0.6 * side), y - half), (edge, y - half), (edge, y + half), (edge + inwards * int(0.6 * side), y + half)]
        cv2.polylines(out, [np.array(points, np.int32)], False, (200, 80, 0), max(3, int(0.09 * b.pitch)))
    return out


def whole_table(page: Image, b: Block, center: float) -> Image:
    """All rows, for when it is not sure which lines belong to the row. An arrow on added paper points at the row."""
    top = max(0, int(b.centers[0] - 1.5 * b.pitch))
    cut = page[top: int(b.centers[-1] + 1.5 * b.pitch), after_name(b, b.label[0]): b.right]
    side, y = int(0.7 * b.pitch), int(center) - top
    out = cv2.copyMakeBorder(cut, 0, 0, side, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    arrow = np.array([(int(0.1 * side), y - side // 3), (int(0.9 * side), y), (int(0.1 * side), y + side // 3)], np.int32)
    return cv2.fillPoly(out, [arrow], (200, 80, 0))


def unsure_rows(page: Image, cleaned: Image, b: Block, seen: Ink, places: list[tuple[int, int] | None]) -> list[bool]:
    """The rows that may not be where we think. Many of them, or a wrong column, and none can be trusted."""
    off = [not between_lines(cleaned, b, c, found) for c, found in zip(b.centers, places, strict=True)]
    if sum(off) >= 0.3 * len(off) or not column_fits(page, b):
        return [True] * len(off)
    if seen.shift > 0.3 * b.pitch:
        off = [o or pieces(cleaned, b, c + seen.shift)[1] > 60 for o, c in zip(off, b.centers, strict=True)]
    return off


def close_ups(page: Image, b: Block, shift: float) -> dict[str, Image]:
    """Each row in one piece and at full size, from the printed label to beyond the column, moved to where the writing
    really sits. Never cut to the digits we found: the ones we missed would be lost."""
    return {f: page[max(0, int(c + min(shift, 0) - 0.75 * b.pitch)): int(c + max(shift, 0) + 0.75 * b.pitch), b.label[0]: b.right]
            for f, c in zip(b.fields, b.centers, strict=True)}


def pad(image: Image, h: int) -> Image:
    above = (h - image.shape[0]) // 2
    return cv2.copyMakeBorder(image, above, h - image.shape[0] - above, 0, 0, cv2.BORDER_CONSTANT, value=(255, 255, 255))
