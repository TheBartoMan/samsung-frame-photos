"""Find faces in pictures sent over stdin. Runs as its own process.

Kept apart from Home Assistant on purpose: if the detector cannot run on this
computer's processor, only this small process stops. Protocol, per picture:
a JSON line with width, height and channels, then the pixels. Each answer is
one JSON line listing [left, top, right, bottom] boxes.

Grey pictures go to dlib's quick detector, which sees small faces looking at the
camera. Colour ones go to its neural network, which also finds faces that are
turned, partly hidden or behind sunglasses.
"""

import json
import os
import sys

MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mmod_human_face_detector.dat")
# The network searches a big picture in overlapping tiles, to need less memory.
TILE, OVERLAP = 700, 160


def starts(length: int) -> list[int]:
    """Return where tiles begin so that they cover the length evenly."""
    if length <= TILE:
        return [0]
    count = -(-(length - OVERLAP) // (TILE - OVERLAP))
    return [round(index * (length - TILE) / (count - 1)) for index in range(count)]


def main() -> None:
    import dlib
    import numpy

    if hasattr(os, "nice"):
        os.nice(10)  # everything else in the house goes first
    quick = dlib.get_frontal_face_detector()
    network = None
    while header := sys.stdin.buffer.readline():
        size = json.loads(header)
        width, height, channels = size["width"], size["height"], size["channels"]
        data = sys.stdin.buffer.read(width * height * channels)
        pixels = numpy.frombuffer(data, numpy.uint8).reshape(height, width, *([channels] if channels > 1 else []))
        if channels == 1:
            found = [[face.left(), face.top(), face.right(), face.bottom()] for face in quick(pixels, 0)]
        else:
            network = network or dlib.cnn_face_detection_model_v1(MODEL)
            found = []
            for top in starts(height):
                for left in starts(width):
                    tile = numpy.ascontiguousarray(pixels[top : top + TILE, left : left + TILE])
                    for face in network(tile, 0):
                        box = face.rect
                        found.append([left + box.left(), top + box.top(), left + box.right(), top + box.bottom()])
        sys.stdout.write(json.dumps(found) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
