"""Find faces in grey pictures sent over stdin. Runs as its own process.

Kept apart from Home Assistant on purpose: if the detector cannot run on this
computer's processor, only this small process stops. Protocol, per picture:
a JSON line with width and height, then that many bytes. Each answer is one
JSON line listing [left, top, right, bottom] boxes.
"""

import json
import sys


def main() -> None:
    import dlib
    import numpy

    detector = dlib.get_frontal_face_detector()
    while header := sys.stdin.buffer.readline():
        size = json.loads(header)
        data = sys.stdin.buffer.read(size["width"] * size["height"])
        pixels = numpy.frombuffer(data, numpy.uint8).reshape(size["height"], size["width"])
        found = [[face.left(), face.top(), face.right(), face.bottom()] for face in detector(pixels, 0)]
        sys.stdout.write(json.dumps(found) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
