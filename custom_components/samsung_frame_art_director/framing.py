"""Frame folders of photos for the TV: mounts, portrait pairs and a fair shuffle.

Pure Pillow and file-system code with no Home Assistant imports, so it can be
tested alone and merged easily with upstream changes. Every method blocks and
must be called from a worker thread. Original photos are only ever read.
"""

from __future__ import annotations

import colorsys
import hashlib
import io
import json
import logging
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
RENDER_VERSION = 1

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
}
MOUNT_OPTIONS = [*MOUNT_COLORS, MOUNT_AUTO, MOUNT_CUSTOM, MOUNT_NONE]

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
# A photo at least this much taller than wide is a portrait.
PORTRAIT_RATIO = 0.95
# Wait for a copy to finish before choosing lasting portrait partners.
SETTLE_SECONDS = 60

MARGIN_X = 300
MARGIN_Y = 230
PAIR_GAP = 260
# Three together: one even border all round and between the photos.
TRIO_BORDER = 150
TRIO_SIZE = ((SCREEN[0] - 4 * TRIO_BORDER) // 3, SCREEN[1] - 2 * TRIO_BORDER)
# Photos in a folder with this name are never cropped.
WHOLE_FOLDER = "whole"
# Photos searched for people in one go, so a showing never waits long.
SEARCH_BATCH = 8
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
        if x1 - x0 > crop_width or y1 - y0 > crop_height:
            return None
        left = min(max(left, x1 - crop_width), x0)
        top = min(max(top, y1 - crop_height), y0)
    return left, top, left + crop_width, top + crop_height


def _crop_trio(image, people):
    shape = TRIO_SIZE[0] / TRIO_SIZE[1]
    box = crop_to(image.width, image.height, shape, people) or crop_to(image.width, image.height, shape, None)
    return image.crop(tuple(round(edge) for edge in box))


def _draw_mount(images: list[Any], settings: FrameSettings):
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

    trio = len(images) == 3
    gap = TRIO_BORDER if trio else PAIR_GAP
    ratios = [image.width / image.height for image in images]
    gaps = gap * (len(images) - 1)
    photo_height = min(height - 2 * MARGIN_Y, (width - 2 * MARGIN_X - gaps) / sum(ratios))
    photo_height = max(1, round(photo_height))
    widths = [max(1, round(photo_height * ratio)) for ratio in ratios]
    if trio:
        widths, photo_height = [TRIO_SIZE[0]] * 3, TRIO_SIZE[1]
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
        left = right + gap
    return canvas


def render(paths: list[str], settings: FrameSettings, people: list[Any] | None = None) -> bytes:
    """Draw one picture, ready for the TV, as JPEG bytes.

    ``people`` gives the area to keep in each of three photos shown together.
    """
    from PIL import Image, ImageOps

    try:
        images = [load_photo(path) for path in paths]
        if len(images) == 3:
            images = [_crop_trio(image, keep) for image, keep in zip(images, people or [None] * 3, strict=True)]
        if settings.framed:
            result = _draw_mount(images, settings)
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


def pair_by_date(photos: list[Photo]) -> tuple[list[tuple[Photo, Photo]], list[Photo]]:
    """Pair neighbours in date order, leaving out the one that fits worst."""
    ordered = sorted(photos, key=lambda photo: (photo.taken, photo.rel))
    spare: list[Photo] = []
    if len(ordered) % 2:
        # Leaving out an even position changes which neighbours pair up. The
        # running totals keep this fast for folders with thousands of photos.
        before = 0.0
        after = sum(ordered[i + 1].taken - ordered[i].taken for i in range(1, len(ordered) - 1, 2))
        best, best_cost = 0, after
        for skip in range(2, len(ordered), 2):
            before += ordered[skip - 1].taken - ordered[skip - 2].taken
            after -= ordered[skip].taken - ordered[skip - 1].taken
            if before + after < best_cost - 1e-6:
                best, best_cost = skip, before + after
        spare = [ordered.pop(best)]
    pairs = [(ordered[i], ordered[i + 1]) for i in range(0, len(ordered), 2)]
    return pairs, spare


def group_by_date(photos: list[Photo]) -> tuple[list[tuple[Photo, ...]], list[Photo]]:
    """Put photos in threes in date order; the newest one or two wait."""
    ordered = sorted(photos, key=lambda photo: (photo.taken, photo.rel))
    whole = len(ordered) // 3 * 3
    return [tuple(ordered[i : i + 3]) for i in range(0, whole, 3)], ordered[whole:]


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
        self.pending = 0
        self._lock = threading.RLock()
        # rel -> (size, mtime_ns, portrait, taken, shape); None marks an unreadable file
        self._seen: dict[str, tuple[int, int, bool | None, float, float]] = {}
        self._state = self._read_state()

    # -- saved state -------------------------------------------------------
    def _read_state(self) -> dict[str, Any]:
        empty: dict[str, Any] = {"groups": {}, "people": {}, "shown": [], "last": None}
        try:
            with open(self._state_path, encoding="utf-8") as handle:
                saved = json.load(handle)
            groups = saved.get("groups") or {"2": saved.get("pairs", [])}
            return {
                "groups": {str(kind): [[str(rel) for rel in group] for group in found] for kind, found in groups.items()},
                "people": dict(saved.get("people", {})),
                "shown": [str(key) for key in saved["shown"]],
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
                photos.append(Photo(rel, path, known[0], known[1], changed, known[2], known[3], known[4]))
        self._seen = {rel: value for rel, value in self._seen.items() if rel in present}
        return sorted(photos, key=lambda photo: photo.rel)

    @staticmethod
    def _probe(path: str, modified: float) -> tuple[bool | None, float, float]:
        """Read only the header: is it a portrait, and when was it taken?"""
        try:
            with _open(path) as image:
                width, height = image.size
                if image.getexif().get(0x0112) in (5, 6, 7, 8):
                    width, height = height, width
                return width / height < PORTRAIT_RATIO, _taken(image, modified), width / height
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Skipping %s: it could not be read (%s)", os.path.basename(path), err)
            return None, modified, 1.0

    # -- planning ----------------------------------------------------------
    def plan(self, settings: FrameSettings) -> list[Item]:
        """Return every picture to show. Existing groups always stay together."""
        with self._lock:
            photos = self.scan()
            if not photos:
                # Empty, or a network folder that is offline: forget nothing.
                return []
            if not settings.framed or settings.together < 2:
                return [Item((photo,)) for photo in photos]
            before = json.dumps(self._state, sort_keys=True)
            portraits = [photo for photo in photos if photo.portrait]
            settled = time.time() - max((photo.changed for photo in portraits), default=0) >= SETTLE_SECONDS
            if settings.together == 2:
                items = self._pairs("2", portraits, settled)
            else:
                items = self._threes(portraits, settled)
            if json.dumps(self._state, sort_keys=True) != before:
                self._write_state()
            used = {photo.rel for item in items for photo in item.photos}
            return items + [Item((photo,)) for photo in photos if photo.rel not in used]

    def _kept(self, kind: str, size: int, photos: list[Photo]) -> tuple[list[tuple[Photo, ...]], list[Photo]]:
        """Return saved groups that are still complete, and the other photos."""
        by_rel = {photo.rel: photo for photo in photos}
        groups: list[tuple[Photo, ...]] = []
        for saved in self._state["groups"].get(kind, []):
            if len(saved) == size and len(set(saved)) == size and all(rel in by_rel for rel in saved):
                groups.append(tuple(by_rel.pop(rel) for rel in saved))
        return groups, list(by_rel.values())

    def _save_groups(self, kind: str, groups: list[tuple[Photo, ...]]) -> None:
        self._state["groups"][kind] = [[photo.rel for photo in group] for group in groups]

    def _pairs(self, kind: str, photos: list[Photo], settled: bool) -> list[Item]:
        groups, loose = self._kept(kind, 2, photos)
        if settled and len(loose) > 1:
            groups += pair_by_date(loose)[0]
        self._save_groups(kind, groups)
        return [Item(group) for group in groups]

    def _threes(self, photos: list[Photo], settled: bool) -> list[Item]:
        """Group photos that can be trimmed in threes, and pair the others."""
        photos = self._with_people(photos)
        shape = TRIO_SIZE[0] / TRIO_SIZE[1]
        searched = self._state["people"]
        trim: list[Photo] = []
        whole: list[Photo] = []
        for photo in photos:
            if WHOLE_FOLDER in photo.rel.lower().split("/")[:-1]:
                whole.append(photo)
            elif photo.rel in searched:
                fits = crop_to(photo.shape, 1, shape, photo.people) is not None
                (trim if fits else whole).append(photo)
            elif not self.pending:
                whole.append(photo)  # nothing can look for people here
        groups, loose = self._kept("3", 3, trim)
        spare: list[Photo] = loose
        if settled and not self.pending:
            new, spare = group_by_date(loose)
            groups += new
        self._save_groups("3", groups)
        items = [Item(group) for group in groups]
        # Two left over share a screen until a third arrives.
        if settled and not self.pending and len(spare) == 2:
            items.append(Item(tuple(spare)))
        return items + self._pairs("whole", whole, settled and not self.pending)

    def _with_people(self, photos: list[Photo]) -> list[Photo]:
        """Add where the people are, searching a few new photos each time."""
        known = self._state["people"]
        for photo in photos:
            if photo.rel in known and known[photo.rel][:2] != [photo.size, photo.mtime_ns]:
                del known[photo.rel]
        for rel in set(known) - {photo.rel for photo in photos}:
            del known[rel]
        missing = [photo for photo in photos if photo.rel not in known]
        if missing and self._find_people:
            batch, missing = missing[:SEARCH_BATCH], missing[SEARCH_BATCH:]
            try:
                found = self._find_people([photo.path for photo in batch])
            except Exception as err:  # noqa: BLE001 - never risk cutting people out
                _LOGGER.warning("Showing portraits in pairs, as people cannot be found in photos here: %s", err)
                self._find_people = None
            else:
                for photo, people in zip(batch, found, strict=True):
                    known[photo.rel] = [photo.size, photo.mtime_ns, list(people) if people else None]
        self.pending = len(missing) if self._find_people else 0
        return [
            replace(photo, people=tuple(known[photo.rel][2]) if known.get(photo.rel, [0, 0, None])[2] else None)
            for photo in photos
        ]

    def next_item(self, settings: FrameSettings) -> Item | None:
        """Pick at random from the pictures not yet shown this time round."""
        with self._lock:
            items = self.plan(settings)
            if not items:
                return None
            shown = set(self._state["shown"])
            waiting = [item for item in items if item.key not in shown]
            if not waiting:
                self._state["shown"] = []
                waiting = [item for item in items if item.key != self._state["last"]] or items
            return random.choice(waiting)

    def last_item(self, settings: FrameSettings) -> Item | None:
        """Return the picture shown most recently, if it still exists."""
        return next((item for item in self.plan(settings) if item.key == self._state["last"]), None)

    def mark_shown(self, item: Item, settings: FrameSettings) -> None:
        """Remember a picture the TV accepted."""
        with self._lock:
            keys = {other.key for other in self.plan(settings)}
            shown = [key for key in self._state["shown"] if key in keys and key != item.key]
            self._state["shown"] = [*shown, item.key]
            self._state["last"] = item.key
            self._write_state()

    def mark_unreadable(self, item: Item) -> None:
        """Leave out photos that fail to draw until their file changes."""
        with self._lock:
            for photo in item.photos:
                try:
                    load_photo(photo.path)
                except Exception:  # noqa: BLE001
                    self._seen[photo.rel] = (photo.size, photo.mtime_ns, None, photo.taken, photo.shape)
                    _LOGGER.warning("Skipping %s: it could not be read", photo.rel)

    # -- identity ----------------------------------------------------------
    @property
    def identity_root(self) -> str:
        """Marker folder used in identities. It is never created on disk."""
        return os.path.join(self.folder, ".framed") + os.sep

    def identity(self, item: Item, settings: FrameSettings) -> str:
        """Name this exact picture, so a changed photo or colour is a new one."""
        facts = [RENDER_VERSION, settings.key, [[p.rel, p.size, p.mtime_ns] for p in item.photos]]
        if len(item.photos) == 3:
            facts.append([p.people for p in item.photos])
        digest = hashlib.sha256(json.dumps(facts).encode()).hexdigest()[:32]
        return f"{self.identity_root}{digest}.jpg"
