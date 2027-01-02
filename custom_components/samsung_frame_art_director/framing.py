"""Frame folders of photos for the TV: mounts, portrait pairs and a fair shuffle.

Pure Pillow and file-system code with no Home Assistant imports, so it can be
tested alone and merged easily with upstream changes. Every method blocks and
must be called from a worker thread. Original photos are only ever read.
"""

from __future__ import annotations

import colorsys
import hashlib
import heapq
import io
import itertools
import json
import logging
import math
import os
import random
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

_LOGGER = logging.getLogger(__name__)

SCREEN = (3840, 2160)
# Bump when the drawing changes, so pictures already on the TV are replaced.
RENDER_VERSION = 2

MOUNT_NONE = "No mount"
MOUNT_AUTO = "Auto (match photo)"
MOUNT_CUSTOM = "Custom"
DEFAULT_MOUNT = "Off-white"
MOUNT_COLORS: dict[str, str] = {
    "Off-white": "#efece4",
    "White": "#fafaf7",
    "Cream": "#f3e9d2",
    "Grey": "#b9bab8",
    "Charcoal": "#3a3b3d",
    "Black": "#161616",
    "Navy": "#1f2d44",
    "Sage": "#a9b5a0",
    "Forest green": "#2f4236",
    "Dusty blue": "#9fb1c1",
    "Blush": "#e6cfc7",
    "Terracotta": "#b5694a",
    "Burgundy": "#5a2430",
    "Taupe": "#8f8377",
}
MOUNT_OPTIONS = [*MOUNT_COLORS, MOUNT_AUTO, MOUNT_CUSTOM, MOUNT_NONE]

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
# A photo at least this much taller than wide is a portrait.
PORTRAIT_RATIO = 0.95
# Wait for a copy to finish before choosing lasting portrait partners.
SETTLE_SECONDS = 60

# One even border, all round and between photos.
BORDER = 150
ROW_HEIGHT = SCREEN[1] - 2 * BORDER
# Never keep less than this much of a photo's width or height.
MIN_KEEP = 0.6
# The least width to keep. No search finds everyone, so never trim the sides by more.
MIN_WIDTH = 0.75
# Share of a photo that rounding may shave off the space kept for people.
CROP_SLACK = 0.005
# Photos at least this wide fill the screen well enough alone.
WIDE_RATIO = 1.6
# How many photos to consider, nearest in date first, when choosing company.
NEAREST = 12
EVERYTHING = (0.0, 0.0, 1.0, 1.0)
# Photos in a folder with this name are never cropped.
WHOLE_FOLDER = "whole"
# Photos searched for people in one go, so a showing never waits long.
SEARCH_BATCH = 8
# The search for people is slower. Its version makes better ones look again.
PEOPLE_BATCH = 2
PEOPLE_VERSION = 2
# Photos taken no more than this far apart belong to one event, such as a holiday.
EVENT_DAYS = 3
# When only some photos are used each day, this many of one event come together.
DAY_BUNCH = 12
EVENT_KM = 300
SAME_PLACE_KM = 50
# What mixing events costs, on the scale of look_distance.
OTHER_EVENT = 60.0
OTHER_TIME_SAME_PLACE = 25.0
# Photos weighed up against each other when matching, which keeps big folders quick.
MATCH_WINDOW = 600
MATCH_TRIES = 40000
BEVEL = 16

_HEX = re.compile(r"#?([0-9a-fA-F]{6})")


class FramingError(Exception):
    """A photo could not be read or drawn."""


def parse_hex(value: str | None) -> tuple[int, int, int] | None:
    """Return RGB for ``#rrggbb`` (the # is optional), or None if invalid."""
    match = _HEX.fullmatch((value or "").strip())
    if not match:
        return None
    digits = match.group(1)
    return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)


@dataclass(frozen=True, slots=True)
class FrameSettings:
    """Everything that changes how a picture is drawn."""

    mount: str = DEFAULT_MOUNT
    custom: str = ""
    together: int = 3
    resize: str = "crop"
    daily: int = 0  # how many photos take part each day; 0 is all of them
    day: str = ""

    @property
    def framed(self) -> bool:
        return self.mount != MOUNT_NONE

    @property
    def key(self) -> str:
        """Identify the look; settings that make no difference are left out."""
        if not self.framed:
            return f"none:{self.resize}"
        if self.mount == MOUNT_CUSTOM:
            return f"custom:{parse_hex(self.custom) or DEFAULT_MOUNT}"
        return self.mount


@dataclass(frozen=True, slots=True)
class Photo:
    """One readable photo in the folder."""

    rel: str
    path: str
    size: int
    mtime_ns: int
    changed: float
    portrait: bool
    taken: float
    shape: float = 0.75
    # The area holding everyone, as fractions: left, top, right, bottom.
    people: tuple[float, float, float, float] | None = None
    # How it looks overall: lightness, strength of colour, green-red, blue-yellow.
    look: tuple[float, float, float, float] | None = None
    # Where it was taken (latitude, longitude), and the event it belongs to.
    place: tuple[float, float] | None = None
    event: int | None = None


@dataclass(frozen=True, slots=True)
class Item:
    """One picture for the TV: a single photo, or portraits side by side."""

    photos: tuple[Photo, ...]

    @property
    def key(self) -> str:
        return "|".join(photo.rel for photo in self.photos)


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------
def _register_heif() -> None:
    try:
        from pillow_heif import register_heif_opener
    except ImportError:
        _LOGGER.debug("pillow-heif is not installed; HEIC photos are skipped")
        return
    register_heif_opener()


def _open(path: str):
    from PIL import Image

    _register_heif()
    return Image.open(path)


def upright_rgb(image):
    """Return an upright sRGB copy (iPhones store rotation and wide colour)."""
    from PIL import Image, ImageOps

    profile = image.info.get("icc_profile")
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(canvas, rgba)
    if profile and image.mode == "RGB":
        try:
            from PIL import ImageCms

            return ImageCms.profileToProfile(
                image,
                ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                ImageCms.createProfile("sRGB"),
                outputMode="RGB",
            )
        except Exception:  # noqa: BLE001 - a broken profile must not lose the photo
            _LOGGER.debug("Ignoring an unusable colour profile", exc_info=True)
    return image.convert("RGB")


def load_photo(path: str):
    """Read a photo upright, in sRGB."""
    with _open(path) as image:
        # Decode large JPEGs at a reduced size; harmless for other formats.
        image.draft("RGB", SCREEN)
        return upright_rgb(image)


def _auto_color(images: Iterable[Any]) -> tuple[int, int, int]:
    """Pick a soft, pale shade of the photos' most prominent hue."""
    buckets = [[0.0, 0.0, 0.0, 0.0] for _ in range(24)]
    for image in images:
        small = image.resize((48, 48)).tobytes()
        for index in range(0, len(small), 3):
            red, green, blue = (value / 255 for value in small[index : index + 3])
            hue, light, sat = colorsys.rgb_to_hls(red, green, blue)
            weight = sat * (1 - abs(2 * light - 1))
            bucket = buckets[int(hue * 24) % 24]
            for slot, value in enumerate((red, green, blue)):
                bucket[slot] += value * weight
            bucket[3] += weight
    best = max(buckets, key=lambda bucket: bucket[3])
    if best[3] < 40:  # close to black and white: stay neutral
        return parse_hex(MOUNT_COLORS[DEFAULT_MOUNT])
    hue, _, sat = colorsys.rgb_to_hls(*(value / best[3] for value in best[:3]))
    return tuple(round(value * 255) for value in colorsys.hls_to_rgb(hue, 0.84, min(sat, 0.28)))


def mount_rgb(settings: FrameSettings, images: Iterable[Any]) -> tuple[int, int, int]:
    """Resolve the chosen mount colour."""
    fallback = parse_hex(MOUNT_COLORS[DEFAULT_MOUNT])
    if settings.mount == MOUNT_AUTO:
        return _auto_color(images)
    if settings.mount == MOUNT_CUSTOM:
        return parse_hex(settings.custom) or fallback
    return parse_hex(MOUNT_COLORS.get(settings.mount)) or fallback


def _shade(canvas, box: tuple[int, int, int, int], strength: float, *, down: bool) -> None:
    """Darken a box, fading out downwards or to the right."""
    from PIL import Image

    width, height = box[2] - box[0], box[3] - box[1]
    fade = Image.linear_gradient("L")  # black at the top, white at the bottom
    fade = fade.rotate(180) if down else fade.rotate(-90)
    mask = fade.resize((width, height)).point(lambda value: round(value * strength))
    canvas.paste((0, 0, 0), box[:2] + box[2:], mask)


def crop_to(
    width: float, height: float, shape: float, people: tuple[float, float, float, float] | None
) -> tuple[float, float, float, float] | None:
    """Trim a photo to ``shape`` without zooming in, or return None.

    Only two opposite edges are trimmed, so the photo stays as large as it can
    be. The middle is kept, moved just far enough to leave everyone in. None
    means the people are too spread out for that.
    """
    crop_width, crop_height = min(width, height * shape), min(height, width / shape)
    left, top = (width - crop_width) / 2, (height - crop_height) / 2
    if people:
        x0, y0, x1, y1 = people[0] * width, people[1] * height, people[2] * width, people[3] * height
        # Sizes are rounded to whole pixels on screen, so allow for a sliver.
        if x1 - x0 > crop_width + width * CROP_SLACK or y1 - y0 > crop_height + height * CROP_SLACK:
            return None
        left = min(max(left, x1 - crop_width), x0)
        top = min(max(top, y1 - crop_height), y0)
    return left, top, left + crop_width, top + crop_height


def row_widths(shapes: list[float], people: list[tuple[float, float, float, float] | None]) -> list[int] | None:
    """Share out the screen so photos side by side leave one even border.

    Photos too wide for the space lose some width; if they are too narrow,
    they lose some height instead. None means somebody would be cut out.
    """
    space = SCREEN[0] - (len(shapes) + 1) * BORDER
    full = [ROW_HEIGHT * shape for shape in shapes]
    boxes = [box or (0.5, 0.5, 0.5, 0.5) for box in people]
    if sum(full) < space:
        kept = sum(full) / space
        if kept < max(MIN_KEEP, *(box[3] - box[1] for box in boxes)) - 1e-6:
            return None
        widths = [width / kept for width in full]
    else:
        needs = [
            width * max(MIN_WIDTH, box[2] - box[0]) for width, box in zip(full, boxes, strict=True)
        ]
        even = space / len(shapes)
        if all(need <= even <= width for need, width in zip(needs, full, strict=True)):
            widths = [even] * len(shapes)
        elif sum(needs) > space:
            return None
        else:
            # Trim all alike, except those that must keep more for the people.
            fixed: set[int] = set()
            while True:
                rest = [index for index in range(len(full)) if index not in fixed]
                left = space - sum(needs[index] for index in fixed)
                share = left / sum(full[index] for index in rest) if rest else 0
                short = {index for index in rest if needs[index] > full[index] * share + 1e-6}
                if not short:
                    break
                fixed |= short
            widths = [needs[index] if index in fixed else full[index] * share for index in range(len(full))]
    edges = [round(sum(widths[:index])) for index in range(len(widths))] + [space]
    return [edges[index + 1] - edges[index] for index in range(len(widths))]


def _draw_mount(images: list[Any], settings: FrameSettings, people: list[Any]):
    from PIL import Image, ImageChops, ImageDraw

    width, height = SCREEN
    canvas = Image.new("RGB", SCREEN, mount_rgb(settings, images))

    # A trace of paper grain stops large flat areas looking like plastic.
    tile = Image.effect_noise((256, 256), 3).convert("RGB")
    grain = Image.new("RGB", SCREEN)
    for left in range(0, width, 256):
        for top in range(0, height, 256):
            grain.paste(tile, (left, top))
    canvas = ImageChops.add(canvas, grain, 1, -128)

    # Shadow cast by the TV's own frame.
    _shade(canvas, (0, 0, width, 90), 0.22, down=True)
    _shade(canvas, (0, 0, 70, height), 0.14, down=False)

    shapes = [image.width / image.height for image in images]
    gaps = BORDER * (len(images) - 1)
    widths = row_widths(shapes, people) if len(images) > 1 else None
    photo_height = ROW_HEIGHT
    crops = [
        crop_to(image.width, image.height, photo_width / ROW_HEIGHT, box)
        for image, photo_width, box in zip(images, widths or [], people if widths else [], strict=bool(widths))
    ]
    if crops and all(crops):
        images = [image.crop(tuple(round(edge) for edge in crop)) for image, crop in zip(images, crops, strict=True)]
    else:
        # Nothing may be trimmed: show everything whole, as large as it will go.
        photo_height = round(min(ROW_HEIGHT, (width - 2 * BORDER - gaps) / sum(shapes)))
        widths = [max(1, round(photo_height * shape)) for shape in shapes]
    left = (width - sum(widths) - gaps) // 2
    top = (height - photo_height) // 2
    draw = ImageDraw.Draw(canvas)
    for image, photo_width in zip(images, widths, strict=True):
        right, bottom = left + photo_width, top + photo_height
        outer = [
            (left - BEVEL, top - BEVEL),
            (right + BEVEL - 1, top - BEVEL),
            (right + BEVEL - 1, bottom + BEVEL - 1),
            (left - BEVEL, bottom + BEVEL - 1),
        ]
        inner = [(left, top), (right - 1, top), (right - 1, bottom - 1), (left, bottom - 1)]
        # The cut edge of a mount shows its pale core, lit from the top left.
        for side, color in enumerate(("#c9c5bb", "#f8f6f1", "#ffffff", "#d8d4ca")):
            after = (side + 1) % 4
            draw.polygon([outer[side], outer[after], inner[after], inner[side]], fill=color)
        canvas.paste(image.resize((photo_width, photo_height), Image.Resampling.LANCZOS), (left, top))
        _shade(canvas, (left, top, right, min(bottom, top + 44)), 0.38, down=True)
        _shade(canvas, (left, top, min(right, left + 34), bottom), 0.26, down=False)
        left = right + BORDER
    return canvas


def render(paths: list[str], settings: FrameSettings, people: list[Any] | None = None) -> bytes:
    """Draw one picture, ready for the TV, as JPEG bytes.

    ``people`` gives the area that must be kept in each photo.
    """
    from PIL import Image, ImageOps

    try:
        images = [load_photo(path) for path in paths]
        if settings.framed:
            result = _draw_mount(images, settings, people or [None] * len(images))
        elif settings.resize == "fit":
            result = ImageOps.pad(images[0], SCREEN, Image.Resampling.LANCZOS, color=(0, 0, 0))
        else:
            result = ImageOps.fit(images[0], SCREEN, Image.Resampling.LANCZOS)
        output = io.BytesIO()
        result.save(output, format="JPEG", quality=92, subsampling=0, optimize=True)
        return output.getvalue()
    except Exception as err:  # noqa: BLE001 - one bad photo must not stop the show
        raise FramingError(f"{', '.join(os.path.basename(path) for path in paths)}: {err}") from err


# --------------------------------------------------------------------------
# The folder
# --------------------------------------------------------------------------
def _taken(image, fallback: float) -> float:
    """Return when the photo was taken, or its file time if unknown."""
    try:
        exif = image.getexif()
        value = exif.get_ifd(0x8769).get(0x9003) or exif.get(0x0132)
        return datetime.strptime(str(value)[:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:  # noqa: BLE001 - dates are only a hint for pairing
        return fallback


def _place(image) -> tuple[float, float] | None:
    """Return where the photo was taken, if it says."""
    try:
        gps = image.getexif().get_ifd(0x8825)

        def degrees(value, ref: str) -> float:
            total = sum(float(part) / 60**index for index, part in enumerate(value))
            return round(-total if str(ref).upper()[:1] in ("S", "W") else total, 3)

        place = degrees(gps[2], gps[1]), degrees(gps[4], gps[3])
        return place if place != (0, 0) and abs(place[0]) <= 90 and abs(place[1]) <= 180 else None
    except Exception:  # noqa: BLE001 - many photos carry no place
        return None


def _km(one: tuple[float, float], other: tuple[float, float]) -> float:
    """Return the distance between two places."""
    (lat1, lon1), (lat2, lon2) = ((math.radians(a), math.radians(b)) for a, b in (one, other))
    half = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(min(1.0, math.sqrt(half)))


def with_events(photos: list[Photo]) -> list[Photo]:
    """Sort photos into events: days that follow on from each other, in one part of the world."""
    events: dict[str, int] = {}
    number, before, place = 0, None, None
    for photo in sorted(photos, key=lambda photo: (photo.taken, photo.rel)):
        apart = before is not None and photo.taken - before > EVENT_DAYS * 86400
        moved = place is not None and photo.place is not None and _km(place, photo.place) > EVENT_KM
        if apart or moved:
            number, place = number + 1, None
        events[photo.rel] = number
        before, place = photo.taken, photo.place or place
    return [replace(photo, event=events[photo.rel]) for photo in photos]


def _fits(photos: Iterable[Photo]) -> bool:
    """Say whether photos can share the screen without cutting anyone out."""
    photos = list(photos)
    return row_widths([photo.shape for photo in photos], [photo.people for photo in photos]) is not None


def measure_look(image) -> tuple[float, float, float, float]:
    """Sum up a photo's brightness and colour, in CIELAB so distances match what is seen."""
    small = image.convert("RGB").resize((24, 24), resample=4).tobytes()  # 4: average each area
    totals = [0.0] * 4

    def curve(value: float) -> float:
        return value ** (1 / 3) if value > 0.008856 else 7.787 * value + 16 / 116

    for index in range(0, len(small), 3):
        red, green, blue = (
            value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
            for value in (byte / 255 for byte in small[index : index + 3])
        )
        x = curve((0.4124 * red + 0.3576 * green + 0.1805 * blue) / 0.9505)
        y = curve(0.2126 * red + 0.7152 * green + 0.0722 * blue)
        z = curve((0.0193 * red + 0.1192 * green + 0.9505 * blue) / 1.089)
        tone = 500 * (x - y), 200 * (y - z)
        for slot, value in enumerate((116 * y - 16, math.hypot(*tone), *tone)):
            totals[slot] += value
    return tuple(round(total / (len(small) // 3), 1) for total in totals)


def look_distance(one: Photo, other: Photo) -> float:
    """Say how differently two photos look: under 15 is close, over 40 a clash."""
    if one.look is None or other.look is None:
        return 0.0
    light, strength, red, yellow = (a - b for a, b in zip(one.look, other.look, strict=True))
    return math.sqrt(light**2 + strength**2 + 2 * (red**2 + yellow**2))


def distance(one: Photo, other: Photo) -> float:
    """Say how badly two photos go together: first by event, then by look."""
    look = look_distance(one, other)
    if one.event == other.event or one.event is None or other.event is None:
        return look
    if one.place and other.place and _km(one.place, other.place) <= SAME_PLACE_KM:
        return look + OTHER_TIME_SAME_PLACE
    return look + OTHER_EVENT


def _clash(photos: Iterable[Photo]) -> float:
    """Return how badly the two least suited photos of a group go together."""
    return max((distance(*pair) for pair in itertools.combinations(photos, 2)), default=0.0)


def _company(
    photo: Photo, others: Iterable[Photo], count: int, extra: Callable[[Photo], float] = lambda _photo: 0.0
) -> tuple[Photo, ...] | None:
    """Find the ``count`` photos that go best with this one, and fit beside it.

    Between equally good matches the nearest in date wins. ``extra`` makes a
    photo less welcome, such as one that is already used elsewhere.
    """

    def rank(other: Photo):
        return distance(photo, other) + extra(other), abs(other.taken - photo.taken), other.rel

    near = heapq.nsmallest(NEAREST, others, key=rank)
    choices = sorted(
        itertools.combinations(near, count),
        key=lambda chosen: _clash((photo, *chosen)) + sum(extra(other) for other in chosen),
    )
    return next(((photo, *chosen) for chosen in choices if _fits((photo, *chosen))), None)


def match_photos(photos: list[Photo], size: int) -> tuple[list[tuple[Photo, ...]], list[Photo]]:
    """Group photos of one event that look alike, and return any left over.

    Starts from the darkest, then swaps photos between groups for as long as
    that makes the worst-matched of them better.
    """

    def order(photo: Photo):
        return photo.event or 0, photo.look[0] if photo.look else 0.0, photo.taken, photo.rel

    waiting = sorted(photos, key=order)
    groups: list[list[Photo]] = []
    loose: list[Photo] = []
    while waiting:
        first = waiting.pop(0)
        if group := _company(first, waiting[:MATCH_WINDOW], size - 1):
            groups.append(list(group))
            chosen = {photo.rel for photo in group}
            waiting = [photo for photo in waiting if photo.rel not in chosen]
        else:
            loose.append(first)

    # Every place a photo can be in; those left over can be swapped in too.
    places = [(group, index) for group in groups for index in range(size)]
    places += [(loose, index) for index in range(len(loose))]
    pairs = len(places) * (len(places) - 1) // 2
    chance = random.Random(0)
    tries = 0
    improved = True
    while improved and tries < MATCH_TRIES:
        improved = False
        round_of = (
            itertools.combinations(places, 2)
            if pairs <= MATCH_TRIES
            else (chance.sample(places, 2) for _ in range(MATCH_TRIES))
        )
        for (one, i), (two, j) in round_of:
            tries += 1
            if one is two:
                continue
            touched = [group for group in (one, two) if group is not loose]
            before = sum(_clash(group) ** 2 for group in touched)
            one[i], two[j] = two[j], one[i]
            if sum(_clash(group) ** 2 for group in touched) < before - 1e-6 and all(_fits(group) for group in touched):
                improved = True
            else:
                one[i], two[j] = two[j], one[i]
    return [tuple(sorted(group, key=lambda photo: (photo.taken, photo.rel))) for group in groups], loose


class FolderFramer:
    """Turn a folder of photos into a steady, shuffled set of pictures."""

    def __init__(
        self,
        folder: str,
        state_path: str,
        allowed: Callable[[str], bool] | None = None,
        find_people: Callable[[list[str]], list[Any]] | None = None,
    ) -> None:
        self.folder = os.path.normpath(folder)
        self._state_path = state_path
        self._allowed = allowed or (lambda _path: True)
        self._find_people = find_people
        self.pending = 0  # of the photos in use today
        self.remaining = 0  # of them all
        self._lock = threading.RLock()
        self._preparing = threading.Lock()  # held while searching, which must never hold up a picture
        # rel -> (size, mtime_ns, portrait, taken, shape, place); None marks an unreadable file
        self._seen: dict[str, tuple] = {}
        self._state = self._read_state()

    # -- saved state -------------------------------------------------------
    def _read_state(self) -> dict[str, Any]:
        empty: dict[str, Any] = {"groups": {}, "people": {}, "looks": {}, "matched": {}, "round": [], "seen": {}, "day": {}, "last": None}
        try:
            with open(self._state_path, encoding="utf-8") as handle:
                saved = json.load(handle)
            groups = saved.get("groups") or {"2": saved.get("pairs", [])}
            if "seen" not in saved:  # written before each photo was remembered by itself
                shown = list(dict.fromkeys(rel for key in saved["shown"] for rel in str(key).split("|")))
                saved["round"], saved["seen"] = shown, {rel: turn for turn, rel in enumerate(shown, 1)}
            return {
                "groups": {str(kind): [[str(rel) for rel in group] for group in found] for kind, found in groups.items()},
                "people": dict(saved.get("people", {})),
                "looks": dict(saved.get("looks", {})),
                "matched": dict(saved.get("matched", {})),
                "round": [str(rel) for rel in saved["round"]],
                "seen": {str(rel): int(turn) for rel, turn in saved["seen"].items()},
                "day": dict(saved.get("day", {})),
                "last": saved.get("last"),
            }
        except FileNotFoundError:
            return empty
        except Exception:  # noqa: BLE001 - only the shuffle order is lost
            _LOGGER.warning("Starting a new photo order: the saved one was unreadable")
            return empty

    def _write_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._state_path), exist_ok=True)
            temporary = f"{self._state_path}.tmp"
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(self._state, handle)
            os.replace(temporary, self._state_path)
        except OSError as err:
            _LOGGER.warning("Could not save the photo order: %s", err)

    # -- scanning ----------------------------------------------------------
    def scan(self) -> list[Photo]:
        """Return the readable photos, including those in subfolders."""
        photos: list[Photo] = []
        present: set[str] = set()
        for root, dirs, files in os.walk(self.folder):
            # Skip hidden folders and the ones NAS boxes add (@eaDir, #recycle).
            dirs[:] = sorted(name for name in dirs if name[0] not in ".@#")
            for name in files:
                if name.startswith(".") or os.path.splitext(name)[1].lower() not in PHOTO_EXTENSIONS:
                    continue
                path = os.path.join(root, name)
                rel = os.path.relpath(path, self.folder).replace(os.sep, "/")
                try:
                    stat = os.stat(path)
                    if not self._allowed(path):
                        continue
                except OSError:
                    continue
                present.add(rel)
                known = self._seen.get(rel)
                if known is None or known[:2] != (stat.st_size, stat.st_mtime_ns):
                    known = (stat.st_size, stat.st_mtime_ns, *self._probe(path, stat.st_mtime))
                    self._seen[rel] = known
                if known[2] is None:
                    continue
                changed = max(stat.st_mtime, stat.st_ctime)
                photos.append(Photo(rel, path, known[0], known[1], changed, known[2], known[3], known[4], place=known[5]))
        self._seen = {rel: value for rel, value in self._seen.items() if rel in present}
        return sorted(photos, key=lambda photo: photo.rel)

    @staticmethod
    def _probe(path: str, modified: float) -> tuple[bool | None, float, float, tuple[float, float] | None]:
        """Read only the header: is it a portrait, and when and where was it taken?"""
        try:
            with _open(path) as image:
                width, height = image.size
                if image.getexif().get(0x0112) in (5, 6, 7, 8):
                    width, height = height, width
                return width / height < PORTRAIT_RATIO, _taken(image, modified), width / height, _place(image)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Skipping %s: it could not be read (%s)", os.path.basename(path), err)
            return None, modified, 1.0, None

    # -- planning ----------------------------------------------------------
    def plan(self, settings: FrameSettings, new_round: bool = False) -> list[Item]:
        """Return every picture to show. Groups stay together for at least one round."""
        with self._lock:
            photos = self.scan()
            if not photos:
                # Empty, or a network folder that is offline: forget nothing.
                return []
            before = json.dumps(self._state, sort_keys=True)
            everything = photos
            photos = self._todays(with_events(everything), settings)
            if not settings.framed or settings.together < 2:
                if json.dumps(self._state, sort_keys=True) != before:
                    self._write_state()
                return [Item((photo,)) for photo in photos]
            photos = self._with_findings(photos, everything)
            ready = [photo for photo in photos if photo.rel in self._state["people"] or not self._find_people]
            settled = time.time() - max(photo.changed for photo in photos) >= SETTLE_SECONDS
            items = self._arrange(ready, settings.together, settled and not self.pending, new_round)
            if json.dumps(self._state, sort_keys=True) != before:
                self._write_state()
            # New photos wait until they are prepared, unless there is nothing else.
            return items or [Item((photo,)) for photo in photos]

    def _todays(self, photos: list[Photo], settings: FrameSettings) -> list[Photo]:
        """Return the photos that take part today, those not seen for longest first in line."""
        if not settings.daily:
            self._state["day"] = {}
            return photos
        present, day = {photo.rel for photo in photos}, self._state["day"]
        if (day.get("date"), day.get("limit")) != (settings.day, settings.daily):
            seen = self._state["seen"]
            events: dict[tuple, list[Photo]] = {}
            for photo in sorted(photos, key=lambda p: (seen.get(p.rel, 0), p.taken, p.rel)):
                events.setdefault((photo.event, photo.rel in seen), []).append(photo)
            # A dozen or so from each event, so there are good companions for each photo.
            bunches = [group[i : i + DAY_BUNCH] for group in events.values() for i in range(0, len(group), DAY_BUNCH)]
            random.shuffle(bunches)
            bunches.sort(key=lambda bunch: sum(seen.get(photo.rel, 0) for photo in bunch) / len(bunch))
            chosen = [photo.rel for bunch in bunches for photo in bunch][: settings.daily]
            day = {"date": settings.day, "limit": settings.daily, "photos": chosen, "known": sorted(present)}
            self._state.update(day=day, round=[], matched={})
        elif present - set(day["known"]):
            # Photos added today join in straight away, unless there are very many.
            added = sorted(present - set(day["known"]))
            room = settings.daily + settings.daily // 4 - len(present & set(day["photos"]))
            day["photos"] += added[: max(0, room)]
            day["known"] = sorted({*day["known"], *added})
        today = set(day["photos"])
        return [photo for photo in photos if photo.rel in today]

    def _kept(self, kind: str, size: int, photos: list[Photo]) -> tuple[list[tuple[Photo, ...]], list[Photo]]:
        """Return saved groups that are still complete, and the other photos."""
        by_rel = {photo.rel: photo for photo in photos}
        groups: list[tuple[Photo, ...]] = []
        for saved in self._state["groups"].get(kind, []):
            if len(saved) == size and len(set(saved)) == size and all(rel in by_rel for rel in saved):
                groups.append(tuple(by_rel.pop(rel) for rel in saved))
        return groups, list(by_rel.values())

    def _arrange(self, photos: list[Photo], size: int, final: bool, new_round: bool = False) -> list[Item]:
        """Group photos that look well together; nothing sits alone if it can share."""
        portraits = [photo for photo in photos if photo.portrait]
        others = [photo for photo in photos if not photo.portrait]
        matched = self._state["matched"].get(str(size))
        if final and (matched is None or (new_round and matched != self._contents(photos))):
            # The first time, or a new round after the folder changed: match them all afresh.
            self._state["groups"][str(size)] = []
            self._state["matched"][str(size)] = self._contents(photos)
        groups, loose = self._kept(str(size), size, portraits)
        groups = [group for group in groups if _fits(group)]
        used = {photo.rel for group in groups for photo in group}
        loose = sorted((p for p in portraits if p.rel not in used), key=lambda photo: (photo.taken, photo.rel))
        if final:
            added, loose = match_photos(loose, size)
            groups += added
        self._state["groups"][str(size)] = [[photo.rel for photo in group] for group in groups]
        items = [Item(group) for group in groups]
        if not final and groups:
            return items + [Item((photo,)) for photo in others if photo.shape >= WIDE_RATIO]

        # A landscape shares with a spare portrait, or else borrows one.
        turns = dict.fromkeys((photo.rel for photo in portraits), 0)

        def borrow(photo: Photo, count: int) -> tuple[Photo, ...] | None:
            pool = (other for other in portraits if other.rel != photo.rel)
            # Share the extra showings out, unless another photo matches far better.
            return _company(photo, pool, count, lambda other: 20.0 * turns[other.rel])

        for photo in others:
            group = None
            if photo.shape < WIDE_RATIO:
                group = _company(photo, loose, 1) or borrow(photo, 1)
            if group:
                loose = [other for other in loose if other not in group]
                for other in group[1:]:
                    turns[other.rel] += 1
            # Half of the landscapes go on the right, always the same ones.
            right = group and hashlib.sha256(photo.rel.encode()).digest()[0] % 2
            items.append(Item(group[::-1] if right else group or (photo,)))
        while loose:
            first = loose.pop(0)
            group = None
            for count in range(size - 1, 0, -1):
                spare = _company(first, loose, count)
                group = spare or borrow(first, count)
                if group:
                    break
            if group is None and loose:
                group = (first, loose[0])  # shown whole, side by side
            group = group or (first,)
            loose = [other for other in loose if other not in group]
            for other in group[1:]:
                turns[other.rel] += 1
            items.append(Item(group))
        return items

    @staticmethod
    def _contents(photos: list[Photo]) -> str:
        """Sum up which photos there are, to notice when that changes."""
        facts = ["events", *([p.rel, p.size, p.mtime_ns] for p in photos)]  # the word marks how they are matched
        return hashlib.sha256(json.dumps(facts).encode()).hexdigest()[:16]

    def prepare(self) -> None:
        """Look at a few new photos: who is in them, and their colours. This is slow."""
        with self._preparing:
            with self._lock:
                photos = self.scan()
                today = set(self._state["day"].get("photos", ()))
                photos.sort(key=lambda photo: photo.rel not in today)
                people, looks = self._unsearched(photos)[:PEOPLE_BATCH], self._unmeasured(photos)[:SEARCH_BATCH]
                find_people = self._find_people
            found: dict[str, list[Any]] = {}
            if people and find_people:
                try:
                    areas = find_people([photo.path for photo in people])
                except Exception as err:  # noqa: BLE001 - never risk cutting people out
                    _LOGGER.warning("Photos will not be trimmed, as people cannot be found in them here: %s", err)
                    self._find_people = None
                else:
                    for photo, area in zip(people, areas, strict=True):
                        found[photo.rel] = [photo.size, photo.mtime_ns, list(area) if area else None, PEOPLE_VERSION]
            measured: dict[str, list[Any]] = {}
            for photo in looks:
                try:
                    look = list(measure_look(load_photo(photo.path)))
                except Exception as err:  # noqa: BLE001 - it can still be shown, just not matched
                    _LOGGER.debug("No colours from %s: %s", photo.rel, err)
                    look = None
                measured[photo.rel] = [photo.size, photo.mtime_ns, look]
            if found or measured:
                with self._lock:
                    self._state["people"].update(found)
                    self._state["looks"].update(measured)
                    self._write_state()

    def _unsearched(self, photos: list[Photo]) -> list[Photo]:
        """Return the photos to look for people in, new ones first."""
        known = self._state["people"]
        # What an earlier version found stays in use until this one has looked.
        missing = [p for p in photos if known.get(p.rel, [])[:2] != [p.size, p.mtime_ns] or known[p.rel][3:] != [PEOPLE_VERSION]]
        today = set(self._state["day"].get("photos", ()))
        return sorted(missing, key=lambda p: (p.rel in known, p.rel not in today)) if self._find_people else []

    def _unmeasured(self, photos: list[Photo]) -> list[Photo]:
        known = self._state["looks"]
        return [photo for photo in photos if known.get(photo.rel, [])[:2] != [photo.size, photo.mtime_ns]]

    def _with_findings(self, photos: list[Photo], everything: list[Photo]) -> list[Photo]:
        """Add what is known about each photo, and forget the ones that have gone."""
        sizes = {photo.rel: [photo.size, photo.mtime_ns] for photo in everything}
        for known in (self._state["people"], self._state["looks"]):
            for rel in [rel for rel, value in known.items() if value[:2] != sizes.get(rel)]:
                del known[rel]
        people, looks = self._state["people"], self._state["looks"]
        self.pending = max(len(self._unsearched(photos)), len(self._unmeasured(photos)))
        self.remaining = max(len(self._unsearched(everything)), len(self._unmeasured(everything)))

        def keep(photo: Photo):
            if WHOLE_FOLDER in photo.rel.lower().split("/")[:-1] or photo.rel not in people:
                return EVERYTHING
            area = people[photo.rel][2]
            return tuple(area) if area else None

        def look(photo: Photo):
            found = looks.get(photo.rel, [None])[-1]
            return tuple(found) if found else photo.look

        return [replace(photo, people=keep(photo), look=look(photo)) for photo in photos]

    def _nothing_ready(self, settings: FrameSettings) -> bool:
        with self._lock:
            if not settings.framed or settings.together < 2 or not self._find_people:
                return False
            items = self.plan(settings)
            return bool(items) and not any(p.rel in self._state["people"] for item in items for p in item.photos)

    def next_item(self, settings: FrameSettings) -> Item | None:
        """Pick a picture not yet shown this time round, from those not seen for longest."""
        if self._nothing_ready(settings):
            self.prepare()
        with self._lock:
            items = self.plan(settings)
            if not items:
                return None
            shown, seen = set(self._state["round"]), self._state["seen"]
            waiting = [item for item in items if any(photo.rel not in shown for photo in item.photos)]
            if not waiting:
                # Every photo has had its turn.
                self._state["round"] = []
                items = self.plan(settings, new_round=True) or items
                waiting = [item for item in items if item.key != self._state["last"]] or items
            # Still a surprise, but what was on recently comes late in the round.
            random.shuffle(waiting)
            waiting.sort(key=lambda item: max(seen.get(photo.rel, 0) for photo in item.photos))
            return random.choice(waiting[: (len(waiting) + 1) // 2])

    def last_item(self, settings: FrameSettings) -> Item | None:
        """Return the picture shown most recently, if it still exists."""
        return next((item for item in self.plan(settings) if item.key == self._state["last"]), None)

    def mark_shown(self, item: Item) -> None:
        """Remember a picture the TV accepted."""
        with self._lock:
            rels = [photo.rel for photo in item.photos]
            seen = self._state["seen"]
            turn = max(seen.values(), default=0) + 1
            seen.update(dict.fromkeys(rels, turn))
            self._state["round"] = list(dict.fromkeys([*self._state["round"], *rels]))
            if self._seen:  # not while a network folder is offline
                self._state["seen"] = {rel: when for rel, when in seen.items() if rel in self._seen}
                self._state["round"] = [rel for rel in self._state["round"] if rel in self._seen]
            self._state["last"] = item.key
            self._write_state()

    def mark_unreadable(self, item: Item) -> None:
        """Leave out photos that fail to draw until their file changes."""
        with self._lock:
            for photo in item.photos:
                try:
                    load_photo(photo.path)
                except Exception:  # noqa: BLE001
                    self._seen[photo.rel] = (photo.size, photo.mtime_ns, None, photo.taken, photo.shape, None)
                    _LOGGER.warning("Skipping %s: it could not be read", photo.rel)

    # -- identity ----------------------------------------------------------
    @property
    def identity_root(self) -> str:
        """Marker folder used in identities. It is never created on disk."""
        return os.path.join(self.folder, ".framed") + os.sep

    def identity(self, item: Item, settings: FrameSettings) -> str:
        """Name this exact picture, so a changed photo or colour is a new one."""
        facts = [RENDER_VERSION, settings.key, [[p.rel, p.size, p.mtime_ns] for p in item.photos]]
        if len(item.photos) > 1:
            facts.append([p.people for p in item.photos])
        digest = hashlib.sha256(json.dumps(facts).encode()).hexdigest()[:32]
        return f"{self.identity_root}{digest}.jpg"
