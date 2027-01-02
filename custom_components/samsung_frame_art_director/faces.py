"""Work out which part of a photo must be kept so nobody is cut out."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from .framing import load_photo

FACE_REQUIREMENT = "dlib-bin==20.0.1.post1"
# The sizes each photo is searched at, as (longest side, colour mode): small faces
# in grey, then close and middling ones with the network (see face_worker.py).
SEARCHES = ((3000, "L"), (700, "RGB"), (1400, "RGB"))
# A small computer can need half a minute or more for each photo.
TIMEOUT_SECONDS = 600

Box = tuple[float, float, float, float]


class FacesUnavailable(Exception):
    """The face detector cannot run on this system."""


def keep_box(faces: list[list[float]], width: float, height: float) -> Box | None:
    """Return the area holding every face with room for hair and shoulders."""
    if not faces:
        return None
    left, top, right, bottom = [], [], [], []
    for x0, y0, x1, y1 in faces:
        face_width, face_height = x1 - x0, y1 - y0
        left.append(x0 - 0.6 * face_width)
        right.append(x1 + 0.6 * face_width)
        top.append(y0 - 0.7 * face_height)
        bottom.append(y1 + 0.5 * face_height)
    return (
        round(max(0.0, min(left) / width), 4),
        round(max(0.0, min(top) / height), 4),
        round(min(1.0, max(right) / width), 4),
        round(min(1.0, max(bottom) / height), 4),
    )


def find_people(paths: list[str]) -> list[Box | None]:
    """Return the area to keep in each photo, or None where no face is found."""
    readable, feed = [], []
    for path in paths:
        try:
            photo = load_photo(path).convert("RGB")
        except Exception:  # noqa: BLE001 - drawing reports unreadable photos
            readable.append(False)
            continue
        readable.append(True)
        for side, mode in SEARCHES:
            image = photo.copy()
            image.thumbnail((side, side))
            image = image.convert(mode)
            header = {"width": image.width, "height": image.height, "channels": len(mode)}
            feed.append((header, json.dumps(header).encode() + b"\n" + image.tobytes()))
    if not feed:
        return [None] * len(paths)
    worker = os.path.join(os.path.dirname(__file__), "face_worker.py")
    try:
        done = subprocess.run(  # noqa: S603 - our own file and interpreter
            [sys.executable, worker],
            input=b"".join(data for _, data in feed),
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=True,
        )
        answers = [json.loads(line) for line in done.stdout.splitlines()]
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        detail = (getattr(err, "stderr", b"") or b"").decode(errors="replace").strip().splitlines()
        raise FacesUnavailable(detail[-1] if detail else str(err)) from err
    if len(answers) != len(feed):
        raise FacesUnavailable("the detector stopped early")
    # As fractions of the photo, so that the searches can be put together.
    remaining = iter(
        [
            [x0 / size["width"], y0 / size["height"], x1 / size["width"], y1 / size["height"]]
            for x0, y0, x1, y1 in found
        ]
        for found, (size, _) in zip(answers, feed, strict=True)
    )
    return [
        keep_box([face for _ in SEARCHES for face in next(remaining)], 1, 1) if opened else None for opened in readable
    ]
