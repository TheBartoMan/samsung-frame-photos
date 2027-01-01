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
from dataclasses import dataclass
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
    pair: bool = True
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


@dataclass(frozen=True, slots=True)
class Item:
    """One picture for the TV: a single photo or a pair of portraits."""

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


def _load(path: str):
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

    ratios = [image.width / image.height for image in images]
    gaps = PAIR_GAP * (len(images) - 1)
    photo_height = min(height - 2 * MARGIN_Y, (width - 2 * MARGIN_X - gaps) / sum(ratios))
    photo_height = max(1, round(photo_height))
    widths = [max(1, round(photo_height * ratio)) for ratio in ratios]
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
        left = right + PAIR_GAP
    return canvas


def render(paths: list[str], settings: FrameSettings) -> bytes:
    """Draw one picture, ready for the TV, as JPEG bytes."""
    from PIL import Image, ImageOps

    try:
        images = [_load(path) for path in paths]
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


class FolderFramer:
    """Turn a folder of photos into a steady, shuffled set of pictures."""

    def __init__(
        self,
        folder: str,
        state_path: str,
        allowed: Callable[[str], bool] | None = None,
    ) -> None:
        self.folder = os.path.normpath(folder)
        self._state_path = state_path
        self._allowed = allowed or (lambda _path: True)
        self._lock = threading.RLock()
        # rel -> (size, mtime_ns, portrait, taken); None marks an unreadable file
        self._seen: dict[str, tuple[int, int, bool | None, float]] = {}
        self._state = self._read_state()

    # -- saved state -------------------------------------------------------
    def _read_state(self) -> dict[str, Any]:
        empty: dict[str, Any] = {"pairs": [], "shown": [], "last": None}
        try:
            with open(self._state_path, encoding="utf-8") as handle:
                saved = json.load(handle)
            pairs = [[str(a), str(b)] for a, b in saved["pairs"]]
            return {"pairs": pairs, "shown": [str(key) for key in saved["shown"]], "last": saved.get("last")}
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
                photos.append(Photo(rel, path, known[0], known[1], changed, known[2], known[3]))
        self._seen = {rel: value for rel, value in self._seen.items() if rel in present}
        return sorted(photos, key=lambda photo: photo.rel)

    @staticmethod
    def _probe(path: str, modified: float) -> tuple[bool | None, float]:
        """Read only the header: is it a portrait, and when was it taken?"""
        try:
            with _open(path) as image:
                width, height = image.size
                if image.getexif().get(0x0112) in (5, 6, 7, 8):
                    width, height = height, width
                return width / height < PORTRAIT_RATIO, _taken(image, modified)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Skipping %s: it could not be read (%s)", os.path.basename(path), err)
            return None, modified

    # -- planning ----------------------------------------------------------
    def plan(self, settings: FrameSettings) -> list[Item]:
        """Return every picture to show. Existing pairs always stay together."""
        with self._lock:
            photos = self.scan()
            if not photos:
                # Empty, or a network folder that is offline: forget nothing.
                return []
            if not (settings.framed and settings.pair):
                return [Item((photo,)) for photo in photos]
            by_rel = {photo.rel: photo for photo in photos}
            pairs: list[tuple[Photo, Photo]] = []
            used: set[str] = set()
            for first, second in self._state["pairs"]:
                left, right = by_rel.get(first), by_rel.get(second)
                if left and right and left.portrait and right.portrait and not {first, second} & used:
                    pairs.append((left, right))
                    used |= {first, second}
            loose = [photo for photo in photos if photo.portrait and photo.rel not in used]
            if len(loose) > 1 and time.time() - max(photo.changed for photo in loose) >= SETTLE_SECONDS:
                new_pairs, _ = pair_by_date(loose)
                pairs += new_pairs
            saved = [[left.rel, right.rel] for left, right in pairs]
            if saved != self._state["pairs"]:
                self._state["pairs"] = saved
                self._write_state()
            used = {rel for pair in saved for rel in pair}
            return [Item(pair) for pair in pairs] + [Item((photo,)) for photo in photos if photo.rel not in used]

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
                    _load(photo.path)
                except Exception:  # noqa: BLE001
                    self._seen[photo.rel] = (photo.size, photo.mtime_ns, None, photo.taken)
                    _LOGGER.warning("Skipping %s: it could not be read", photo.rel)

    # -- identity ----------------------------------------------------------
    @property
    def identity_root(self) -> str:
        """Marker folder used in identities. It is never created on disk."""
        return os.path.join(self.folder, ".framed") + os.sep

    def identity(self, item: Item, settings: FrameSettings) -> str:
        """Name this exact picture, so a changed photo or colour is a new one."""
        facts = [RENDER_VERSION, settings.key, [[p.rel, p.size, p.mtime_ns] for p in item.photos]]
        digest = hashlib.sha256(json.dumps(facts).encode()).hexdigest()[:32]
        return f"{self.identity_root}{digest}.jpg"
