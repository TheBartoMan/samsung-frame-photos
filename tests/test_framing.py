"""The framed photo folder: drawing, pairing, order, changes and tidying."""

import io
import itertools
import os
import random
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.util import dt as dt_util
from PIL import Image, ImageCms
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.samsung_frame_art_director import (
    _async_change_photo,
    _reload_change_times,
    _watch_art_mode,
    async_update_options,
    framing,
)
from custom_components.samsung_frame_art_director.api import SamsungFrameClient
from custom_components.samsung_frame_art_director.compat import create_entry_coordinator
from custom_components.samsung_frame_art_director.const import (
    CONF_CHANGE_TIMES,
    CONF_LIBRARY_DIR,
    CONF_MOUNT_COLOR,
    CONF_NEW_PHOTO_ON_ART_MODE,
    DOMAIN,
    parse_change_times,
)
from custom_components.samsung_frame_art_director.folder_show import FolderShow
from custom_components.samsung_frame_art_director.framing import (
    BORDER,
    MOUNT_AUTO,
    MOUNT_COLORS,
    MOUNT_CUSTOM,
    MOUNT_NONE,
    MOUNT_OPTIONS,
    ROW_HEIGHT,
    FolderFramer,
    FrameSettings,
    FramingError,
    Photo,
    crop_to,
    match_photos,
    measure_look,
    parse_hex,
    render,
    row_widths,
    with_events,
)
from custom_components.samsung_frame_art_director.runtime import SamsungFrameRuntimeData

FRAMED = FrameSettings(together=2)
THREES = FrameSettings(together=3)


def photo(path, size=(300, 400), color=(200, 60, 40), *, taken=None, orientation=None, old=True, **save):
    """Write one test photo; by default it finished copying long ago."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    image = Image.new("RGB", size, color)
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    if taken:
        exif[0x0132] = taken
    image.save(path, exif=exif, **save)
    if old:
        os.utime(path, (time.time() - 9999,) * 2)


@pytest.fixture(autouse=True)
def search_eight_at_once():
    """Most tests are about what is found, not how few photos are searched at a time."""
    with patch("custom_components.samsung_frame_art_director.framing.PEOPLE_BATCH", 8):
        yield


@pytest.fixture
def settled():
    """Treat newly written files as a finished copy."""
    with patch("custom_components.samsung_frame_art_director.framing.SETTLE_SECONDS", -1):
        yield


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "photos").mkdir()
    return tmp_path / "photos"


class Prepared(FolderFramer):
    """Search a few photos with each plan; in real use that goes on in the background."""

    def plan(self, settings, new_round=False):
        if settings.framed and settings.together > 1 and not self._preparing.locked():
            self.prepare()
        return super().plan(settings, new_round)


def framer(folder):
    """A framer that searches for people and finds none."""
    return Prepared(
        str(folder), str(folder.parent / "state" / "order.json"), None, lambda paths: [None] * len(paths)
    )


def arranged(show, settings):
    """Plan until every photo has been searched for people."""
    items = show.plan(settings)
    while show.pending:
        items = show.plan(settings)
    return items


def opened(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def flat(picture):
    """Average a patch of mount, ignoring its paper grain."""
    return picture.crop((80, 1000, 130, 1050)).resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))


def near(actual, expected, tolerance=5):
    return all(abs(a - b) <= tolerance for a, b in zip(actual, expected, strict=True))


# -- drawing ---------------------------------------------------------------
@pytest.mark.parametrize("mount", MOUNT_OPTIONS)
@pytest.mark.parametrize("size", [(300, 400), (400, 300), (400, 225), (300, 300), (2000, 200), (100, 2000)])
def test_every_mount_and_shape_fills_the_screen(tmp_path, mount, size):
    path = str(tmp_path / "a.jpg")
    photo(path, size)
    picture = opened(render([path], FrameSettings(mount, "#123456")))
    assert picture.size == (3840, 2160)
    if mount in MOUNT_COLORS:
        assert near(flat(picture), parse_hex(MOUNT_COLORS[mount]))
    if mount == MOUNT_CUSTOM:
        assert near(flat(picture), (0x12, 0x34, 0x56))
    if mount != MOUNT_NONE:
        assert near(picture.getpixel((1920, 1080)), (200, 60, 40))


def test_pair_sits_side_by_side_whole(tmp_path):
    left, right = str(tmp_path / "l.jpg"), str(tmp_path / "r.jpg")
    photo(left, color=(220, 20, 20))
    photo(right, color=(20, 20, 220))
    picture = opened(render([left, right], FRAMED))
    assert near(picture.getpixel((1000, 1080)), (220, 20, 20))
    assert near(picture.getpixel((2840, 1080)), (20, 20, 220))
    # Averaged, as one speck of the mount's paper grain can stray from its colour.
    mount = picture.crop((1900, 1060, 1940, 1100)).resize((1, 1), Image.Resampling.BOX)
    assert near(mount.getpixel((0, 0)), parse_hex("#efece4"))


@pytest.mark.parametrize("extension", ["jpg", "heic"])
def test_sideways_photos_are_turned_upright(tmp_path, extension):
    from pillow_heif import register_heif_opener

    register_heif_opener()
    path = str(tmp_path / f"a.{extension}")
    image = Image.new("RGB", (400, 300), (0, 0, 255))
    image.paste((255, 0, 0), (0, 0, 200, 300))  # stored left = shown top
    exif = Image.Exif()
    exif[0x0112] = 6
    # As bytes, the HEIC writer stores the turn in the picture like an iPhone.
    image.save(path, exif=exif.tobytes())
    (found,) = framer(tmp_path).scan()
    assert found.portrait
    picture = opened(render([path], FRAMED))
    assert near(picture.getpixel((1920, 500)), (255, 0, 0), 30)
    assert near(picture.getpixel((1920, 1650)), (0, 0, 255), 30)


def test_transparent_and_wide_colour_photos(tmp_path):
    clear = str(tmp_path / "a.png")
    Image.new("RGBA", (400, 300), (0, 0, 0, 0)).save(clear)
    assert near(opened(render([clear], FRAMED)).getpixel((1920, 1080)), (255, 255, 255))
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    tagged = str(tmp_path / "b.jpg")
    photo(tagged, icc_profile=profile)
    assert near(opened(render([tagged], FRAMED)).getpixel((1920, 1080)), (200, 60, 40))
    broken = str(tmp_path / "c.jpg")
    photo(broken, icc_profile=b"rubbish")
    assert render([broken], FRAMED)


def test_auto_follows_the_photo(tmp_path):
    for name, color in (("blue", (40, 90, 220)), ("green", (40, 180, 60))):
        photo(str(tmp_path / f"{name}.jpg"), color=color)
    shades = {
        name: flat(opened(render([str(tmp_path / f"{name}.jpg")], FrameSettings(MOUNT_AUTO))))
        for name in ("blue", "green")
    }
    assert shades["blue"][2] == max(shades["blue"]) and min(shades["blue"]) > 150
    assert shades["green"][1] == max(shades["green"])


def test_unreadable_photo_is_reported(tmp_path):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"not a photo")
    with pytest.raises(FramingError):
        render([str(path)], FRAMED)


# -- pairing ---------------------------------------------------------------
def test_groups_stay_together_as_photos_come_and_go(folder, settled):
    for index, day in enumerate((1, 2, 20, 21)):
        photo(str(folder / f"p{index}.jpg"), taken=f"2026:05:{day:02} 10:00:00")
    keys = {item.key for item in framer(folder).plan(FRAMED)}
    assert keys == {"p0.jpg|p1.jpg", "p2.jpg|p3.jpg"}
    # A better match for p1 arrives: nothing is reshuffled, even after a
    # restart, and the new photo borrows a neighbour instead of sitting alone.
    photo(str(folder / "sub" / "new.jpg"), taken="2026:05:02 10:01:00")
    keys = {item.key for item in framer(folder).plan(FRAMED)}
    assert keys == {"p0.jpg|p1.jpg", "p2.jpg|p3.jpg", "sub/new.jpg|p1.jpg"}
    # Removing one of a pair frees the other, which joins the spare one.
    (folder / "p3.jpg").unlink()
    keys = {item.key for item in framer(folder).plan(FRAMED)}
    assert keys == {"p0.jpg|p1.jpg", "sub/new.jpg|p2.jpg"}


def test_lasting_groups_wait_for_a_copy_to_finish_and_can_be_off(folder):
    photo(str(folder / "a.jpg"))
    photo(str(folder / "b.jpg"))
    show = framer(folder)
    show.plan(FRAMED)
    assert show._state["groups"]["2"] == []
    with patch("custom_components.samsung_frame_art_director.framing.SETTLE_SECONDS", -1):
        assert {item.key for item in framer(folder).plan(FrameSettings(together=1))} == {"a.jpg", "b.jpg"}
        show.plan(FRAMED)
        assert show._state["groups"]["2"] == [["a.jpg", "b.jpg"]]


def test_folder_ignores_what_is_not_a_photo(folder):
    photo(str(folder / "ok.jpg"))
    photo(str(folder / "@eaDir" / "thumb.jpg"))
    photo(str(folder / ".hidden" / "x.jpg"))
    photo(str(folder / "._ok.jpg"))
    (folder / "clip.mov").write_bytes(b"x")
    (folder / "bad.jpg").write_bytes(b"x")
    assert [found.rel for found in framer(folder).scan()] == ["ok.jpg"]


# -- sharing the screen ------------------------------------------------------
def spaces(paths, people=None):
    """Measure every border in a drawn picture of strongly coloured photos."""
    picture = opened(render(paths, FrameSettings("White"), people))
    vivid = [max(p) - min(p) > 90 for p in (picture.getpixel((x, 1080)) for x in range(3840))]
    edges = [x for x in range(1, 3840) if vivid[x] != vivid[x - 1]]
    middle = (edges[0] + edges[1]) // 2
    column = [max(p) - min(p) > 90 for p in (picture.getpixel((middle, y)) for y in range(2160))]
    between = [edges[i + 1] - edges[i] for i in range(1, len(edges) - 1, 2)]
    return [edges[0], *between, 3840 - edges[-1], column.index(True), column[::-1].index(True)]


@pytest.mark.parametrize(
    "sizes",
    [
        [(600, 800)] * 3,
        [(600, 800)] * 2,
        [(800, 600), (600, 800)],
        [(640, 800), (600, 800), (450, 800)],
        [(700, 700), (600, 800)],
    ],
)
def test_every_shared_layout_has_one_even_border(tmp_path, sizes):
    paths = []
    for index, size in enumerate(sizes):
        paths.append(str(tmp_path / f"{index}.jpg"))
        photo(paths[-1], size, ((220, 20, 20), (20, 180, 20), (20, 20, 220))[index])
    found = spaces(paths)
    assert len(found) == len(sizes) + 3 and all(abs(space - BORDER) <= 3 for space in found), found


def test_a_group_that_needs_width_gets_it(tmp_path):
    wide = (0.1, 0.2, 0.9, 0.5)
    widths = row_widths([0.75] * 3, [None, wide, None])
    assert sum(widths) == 3840 - 4 * BORDER
    assert widths[1] >= 0.8 * 0.75 * ROW_HEIGHT - 1 and widths[0] == pytest.approx(widths[2], abs=1)
    assert row_widths([0.75] * 3, [wide, wide, None]) is None
    assert row_widths([0.75] * 2, [(0.1, 0.0, 0.9, 1.0), None]) is None  # head to toe: no height to lose
    assert row_widths([0.75] * 3, [None] * 3) == [1080] * 3


def test_sides_lose_a_quarter_at_most():
    """Somebody the search missed is then still likely to be in the picture."""
    everyone = (0.0, 0.3, 1.0, 1.0)
    assert row_widths([0.75] * 3, [everyone, None, None]) is None
    for shapes in itertools.product((0.5625, 0.667, 0.75, 1.333, 1.5), repeat=2):
        for people in itertools.product((None, (0.4, 0.2, 0.6, 0.4)), repeat=2):
            if widths := row_widths(list(shapes), list(people)):
                assert all(w >= 0.75 * shape * ROW_HEIGHT - 1 for w, shape in zip(widths, shapes, strict=True))


def test_crop_never_zooms_and_moves_only_as_far_as_needed():
    shape = 1080 / ROW_HEIGHT
    width = 800 * shape
    middle = crop_to(600, 800, shape, None)
    assert middle == pytest.approx(((600 - width) / 2, 0, (600 + width) / 2, 800))
    assert crop_to(600, 800, shape, (0.4, 0.1, 0.6, 0.3)) == middle  # already safe: not moved
    for people in ((0.0, 0.2, 0.3, 0.4), (0.7, 0.2, 1.0, 0.4), (0.05, 0.0, 0.8, 0.9)):
        left, top, right, bottom = crop_to(600, 800, shape, people)
        assert (top, bottom) == (0, 800) and right - left == pytest.approx(width)
        assert left <= people[0] * 600 + 1e-6 and right >= people[2] * 600 - 1e-6
    assert crop_to(600, 800, shape, (0.02, 0.2, 0.98, 0.4)) is None


def people_from(answers):
    return lambda paths: [answers.get(os.path.basename(path)) for path in paths]


def finder(folder, find, name="s.json"):
    return Prepared(str(folder), str(folder.parent / name), None, find)


def test_people_at_the_edge_stay_in_the_picture(folder, settled):
    for index in range(3):
        image = Image.new("RGB", (600, 800), (90, 90, 90))
        image.paste((250, 0, 0), (0, 300, 60, 400))  # someone at the far left
        image.save(folder / f"{index}.jpg", quality=95, subsampling=0)
    (item,) = finder(folder, people_from({"1.jpg": [0.0, 0.3, 0.2, 0.6]})).plan(THREES)
    picture = opened(render([p.path for p in item.photos], THREES, [p.people for p in item.photos]))

    def red_columns(slot):
        left = BORDER + slot * (1080 + BORDER)
        pixels = (picture.getpixel((left + x, BORDER + 810)) for x in range(1080))
        return sum(red > 150 and green < 80 for red, green, _ in pixels)

    slots = {photo.rel: index for index, photo in enumerate(item.photos)}
    assert red_columns(slots["1.jpg"]) > 90  # all of them, minus the shadow at the edge
    assert red_columns(slots["0.jpg"]) == red_columns(slots["2.jpg"]) == 0


def test_a_mixed_folder_leaves_nothing_alone(folder, settled):
    """Eleven portraits and two landscapes: threes, and a portrait for each landscape."""
    for index in range(11):
        photo(str(folder / f"p{index:02}.jpg"), taken=f"2026:05:{index + 1:02} 10:00:00")
    for name in "ab":
        photo(str(folder / f"wide_{name}.jpg"), (400, 300), taken="2026:05:30 10:00:00")
    items = arranged(finder(folder, people_from({})), THREES)
    assert sorted(len(item.photos) for item in items) == [2, 2, 3, 3, 3]
    shown = [photo.rel for item in items for photo in item.photos]
    assert len(shown) == len(set(shown)) == 13  # nobody repeated, nobody missing


@pytest.mark.parametrize("portraits", range(1, 12))
@pytest.mark.parametrize("landscapes", [0, 1, 3])
@pytest.mark.parametrize("together", [2, 3])
def test_no_portrait_is_ever_alone_if_it_could_share(folder, settled, portraits, landscapes, together):
    for index in range(portraits):
        photo(str(folder / f"p{index:02}.jpg"), taken=f"2026:05:{index + 1:02} 10:00:00")
    for index in range(landscapes):
        photo(str(folder / f"w{index}.jpg"), (400, 300))
    show = finder(folder, people_from({}))
    items = arranged(show, FrameSettings(together=together))
    assert {photo.rel for item in items for photo in item.photos} == {p.rel for p in show.scan()}
    if portraits + landscapes > 1:
        assert all(len(item.photos) > 1 for item in items)
    if portraits >= 3 and together == 3:
        assert all(len(item.photos) == 3 for item in items if all(p.portrait for p in item.photos))
    assert all(len({photo.rel for photo in item.photos}) == len(item.photos) for item in items)
    assert items == show.plan(FrameSettings(together=together))  # the same each time


def test_panorama_fills_the_screen_alone(folder, settled):
    photo(str(folder / "pano.jpg"), (1600, 500))
    for index in range(3):
        photo(str(folder / f"{index}.jpg"))
    assert "pano.jpg" in {item.key for item in finder(folder, people_from({})).plan(THREES)}


def test_whole_folder_is_never_trimmed(folder, settled):
    photo(str(folder / "Whole" / "w.jpg"))
    for index in range(2):
        photo(str(folder / f"{index}.jpg"))
    item = next(i for i in finder(folder, people_from({})).plan(THREES) if "Whole/w.jpg" in i.key)
    assert len(item.photos) == 2  # with a third there would not be room for all of it
    widths = row_widths([p.shape for p in item.photos], [p.people for p in item.photos])
    if widths:
        kept = {p.rel: width / (p.shape * ROW_HEIGHT) for p, width in zip(item.photos, widths, strict=True)}
        assert kept["Whole/w.jpg"] >= 0.999


def test_people_are_looked_for_once_and_in_small_batches(folder, settled):
    calls = []

    def find(paths):
        calls.append(len(paths))
        return [None] * len(paths)

    for index in range(20):
        photo(str(folder / f"{index:02}.jpg"))
    show = finder(folder, find)
    show.plan(THREES)
    assert show.pending == 12 and show._state["groups"]["3"] == []
    while show.pending:
        items = show.plan(THREES)
    assert [len(item.photos) for item in items] == [3] * 7  # the last borrows one
    assert sum(calls) == 20
    finder(folder, find).plan(THREES)
    assert sum(calls) == 20


def test_new_photos_wait_out_of_sight_until_ready(folder):
    with patch("custom_components.samsung_frame_art_director.framing.SETTLE_SECONDS", -1):
        for index in range(3):
            photo(str(folder / f"{index}.jpg"))
        show = finder(folder, people_from({}))
        show.plan(THREES)
    photo(str(folder / "new.jpg"))
    assert [item.key for item in show.plan(THREES)] == ["0.jpg|1.jpg|2.jpg"]


def test_without_a_working_detector_nothing_is_cropped(folder, settled):
    def broken(_paths):
        raise RuntimeError("illegal instruction")

    for index in range(4):
        photo(str(folder / f"{index}.jpg"))
    items = finder(folder, broken).plan(THREES)
    assert [len(item.photos) for item in items] == [2, 2]
    for item in items:
        assert row_widths([p.shape for p in item.photos], [p.people for p in item.photos]) is None


def test_large_folders_stay_quick(folder, settled):
    photos = [
        Photo(f"{i}", "", 1, 1, 0, i % 4 > 0, i * 50.0, 0.75 if i % 4 else 1.333, None) for i in range(4000)
    ]
    show = finder(folder, people_from({}))
    started = time.perf_counter()
    show._arrange(photos, 3, True)
    assert time.perf_counter() - started < 20
    started = time.perf_counter()
    show._arrange(photos, 3, True)
    assert time.perf_counter() - started < 10


def test_detector_process(tmp_path):
    from custom_components.samsung_frame_art_director import faces

    assert faces.keep_box([[100, 100, 200, 200], [700, 150, 800, 250]], 1000, 1000) == (0.04, 0.03, 0.86, 0.3)
    photo(str(tmp_path / "a.jpg"))
    (tmp_path / "bad.jpg").write_bytes(b"x")
    worker = tmp_path / "face_worker.py"
    worker.write_text(
        "import json,sys\n"
        "while line := sys.stdin.buffer.readline():\n"
        "    size = json.loads(line); sys.stdin.buffer.read(size['width'] * size['height'] * size['channels'])\n"
        "    print(json.dumps([[30, 40, 60, 80]] if size['channels'] == 1 else []))\n"
    )
    with patch.object(faces, "__file__", str(tmp_path / "faces.py")):
        found = faces.find_people([str(tmp_path / "bad.jpg"), str(tmp_path / "a.jpg")])
        assert found[0] is None and found[1] == (0.04, 0.03, 0.26, 0.25)
        worker.write_text("import os; os.abort()")
        with pytest.raises(faces.FacesUnavailable):
            faces.find_people([str(tmp_path / "a.jpg")])


def test_groups_saved_by_earlier_versions_are_matched_afresh_once(folder, settled):
    """Older versions paired by date alone."""
    for name, color in zip("abcd", ((20, 20, 30), (240, 200, 90), (245, 205, 95), (25, 20, 25)), strict=True):
        photo(str(folder / f"{name}.jpg"), color=color)
    saved = folder.parent / "s.json"
    saved.write_text('{"pairs": [["a.jpg", "b.jpg"]], "shown": ["a.jpg|b.jpg"], "last": "a.jpg|b.jpg"}')
    show = finder(folder, people_from({}))
    assert {item.key for item in show.plan(FRAMED)} == {"a.jpg|d.jpg", "b.jpg|c.jpg"}


# -- matching by look ------------------------------------------------------
def test_look_follows_what_is_seen():
    def look(color):
        return measure_look(Image.new("RGB", (30, 40), color))

    assert look((0, 0, 0))[0] == 0 and look((255, 255, 255))[0] == 100
    assert look((128, 128, 128))[1] < 1 < 50 < look((220, 30, 30))[1]
    assert look((200, 160, 90))[3] > 0 > look((90, 120, 200))[3]


DARK, BRIGHT, BLUE = (35, 28, 22), (250, 215, 120), (120, 160, 215)


def near_color(color, step):
    return tuple(min(255, value + step) for value in color)


@pytest.mark.parametrize("extension", ["jpg", "heic"])
def test_bright_goes_with_bright_and_dark_with_dark(folder, settled, extension):
    from pillow_heif import register_heif_opener

    register_heif_opener()
    # Taken in turn, so pairing by date would mix them.
    for index in range(9):
        name, color = (("dark", DARK), ("bright", BRIGHT), ("blue", BLUE))[index % 3]
        photo(
            str(folder / f"{name}{index}.{extension}"), color=near_color(color, index), taken=f"2026:01:{index + 1:02} 10:00:00"
        )
    items = arranged(framer(folder), THREES)
    assert len(items) == 3
    for item in items:
        assert len({p.rel.rstrip(f"0123456789.{extension}") for p in item.photos}) == 1, item.key


def test_landscape_takes_the_portrait_that_suits_it(folder, settled):
    photo(str(folder / "wide.jpg"), (400, 300), color=near_color(DARK, 4))
    for name, color in (("p1", BRIGHT), ("p2", near_color(BRIGHT, 3)), ("p3", near_color(BRIGHT, 5)), ("p4", DARK)):
        photo(str(folder / f"{name}.jpg"), color=color)
    items = arranged(framer(folder), THREES)
    assert {item.key for item in items} == {"wide.jpg|p4.jpg", "p1.jpg|p2.jpg|p3.jpg"}


def test_new_photos_bring_better_matches_at_the_next_round_only(folder, settled):
    for name, color in (("a", DARK), ("b", BRIGHT), ("c", BLUE)):
        photo(str(folder / f"{name}.jpg"), color=color)
    show = framer(folder)
    assert [len(item.photos) for item in arranged(show, THREES)] == [3]
    for step in (1, 2):
        for name, color in (("a", DARK), ("b", BRIGHT), ("c", BLUE)):
            photo(str(folder / f"{name}{step}.jpg"), color=near_color(color, step))
    mixed = {item.key for item in arranged(show, THREES)}
    assert "a.jpg|b.jpg|c.jpg" in mixed
    seen = []
    for _ in range(len(mixed)):
        item = show.next_item(THREES)
        seen += [p.rel for p in item.photos]
        show.mark_shown(item)
    assert len(seen) == len(set(seen)) == 9  # the round is finished with the groups it began with
    first = show.next_item(THREES)
    after = {item.key for item in show.plan(THREES)}
    assert after == {"a.jpg|a1.jpg|a2.jpg", "b.jpg|b1.jpg|b2.jpg", "c.jpg|c1.jpg|c2.jpg"}
    assert first.key in after
    show.mark_shown(first)
    assert {item.key for item in framer(folder).plan(THREES)} == after  # kept over a restart


def test_matching_loses_nobody_and_cuts_nobody_out():
    pick = random.Random(3)
    for count in (2, 3, 10, 40):
        for size in (2, 3):
            photos = [
                Photo(
                    f"{index:03}.jpg", "", 1, 1, 0, True, pick.random(), pick.choice((0.56, 0.75)),
                    pick.choice((None, (0.1, 0.1, 0.9, 0.8), (0.02, 0.0, 0.98, 1.0))),
                    pick.choice((None, (pick.uniform(5, 95), pick.uniform(0, 50), pick.uniform(-20, 20), pick.uniform(-20, 20)))),
                )
                for index in range(count)
            ]
            groups, loose = match_photos(photos, size)
            assert sorted([p.rel for group in groups for p in group] + [p.rel for p in loose]) == [p.rel for p in photos]
            for group in groups:
                assert row_widths([p.shape for p in group], [p.people for p in group]) is not None


# -- order -----------------------------------------------------------------
def test_every_photo_shows_before_any_repeats(folder):
    for index in range(7):
        photo(str(folder / f"{index}.jpg"), (400, 300))
    last = None
    for _ in range(5):
        keys = []
        for _ in range(7):
            show = framer(folder)  # a fresh one each time, like a restart
            item = show.next_item(FRAMED)
            show.mark_shown(item)
            assert item.key != last
            last = item.key
            keys.append(last)
        assert len(set(keys)) == 7


def test_pictures_keep_changing_while_new_photos_are_searched(folder, settled):
    for index in range(6):
        photo(str(folder / f"{index}.jpg"))
    arranged(framer(folder), THREES)
    searching, carry_on = threading.Event(), threading.Event()

    def slow(paths):
        searching.set()
        assert carry_on.wait(30)
        return [None] * len(paths)

    photo(str(folder / "new.jpg"))
    show = FolderFramer(str(folder), str(folder.parent / "state" / "order.json"), None, slow)
    search = threading.Thread(target=show.prepare)
    search.start()
    try:
        assert searching.wait(30)
        turns = []
        worker = threading.Thread(target=lambda: [turns.append(show.next_item(THREES)), show.mark_shown(turns[0])])
        worker.start()
        worker.join(20)
        assert not worker.is_alive() and "new.jpg" not in turns[0].key
        assert show.pending == 1
    finally:
        carry_on.set()
        search.join(30)
    show.plan(THREES)
    assert show.pending == 0
    assert show._state["round"] == turns[0].key.split("|")  # the search did not undo what was shown


def test_a_folder_with_nothing_ready_searches_before_the_first_picture(folder, settled):
    for index in range(6):
        photo(str(folder / f"{index}.jpg"))
    show = FolderFramer(str(folder), str(folder.parent / "state.json"), None, lambda paths: [None] * len(paths))
    assert len(show.next_item(THREES).photos) == 3


def test_recent_photos_stay_away_even_when_all_are_matched_again(folder, settled):
    for index in range(30):
        photo(str(folder / f"{index:02}.jpg"), color=(index * 8, 100, 255 - index * 8))
    show = framer(folder)
    arranged(show, THREES)
    order = []
    for turn in range(40):
        if turn == 13:  # part way through the second round
            for index in range(30, 36):
                photo(str(folder / f"{index}.jpg"), color=(index * 5, 90, 20))
            arranged(show, THREES)
        if turn in (17, 25):
            show = framer(folder)  # a restart
        item = show.next_item(THREES)
        show.mark_shown(item)
        order.append({p.rel for p in item.photos})
    for one, two, three in zip(order, order[1:], order[2:], strict=False):
        assert not one & two and not one & three
    assert len(set().union(*order[:10])) == 30
    assert {f"{index}.jpg" for index in range(30, 36)} <= set().union(*order[13:22])  # the new ones had their turn soon


def test_order_from_an_earlier_version_is_carried_over(folder, settled):
    for index in range(6):
        photo(str(folder / f"{index}.jpg"))
    os.makedirs(folder.parent / "state")
    (folder.parent / "state" / "order.json").write_text(
        '{"groups": {"3": [["0.jpg","1.jpg","2.jpg"],["3.jpg","4.jpg","5.jpg"]]}, "matched": {"3": "x"},'
        ' "shown": ["0.jpg|1.jpg|2.jpg"], "last": "0.jpg|1.jpg|2.jpg"}'
    )
    assert framer(folder).next_item(THREES).key == "3.jpg|4.jpg|5.jpg"


def test_a_large_album_takes_turns_by_the_day(folder, settled):
    for index in range(90):
        photo(str(folder / f"{index:02}.jpg"), taken=f"2026:{index // 30 + 1:02}:01 10:{index % 30:02}:00")
    show, days = framer(folder), []
    for day in range(6):
        settings = FrameSettings(together=3, daily=30, day=f"2027-01-0{day + 1}")
        arranged(show, settings)
        today = set()
        for turn in range(25):
            if turn == 12:
                show = framer(folder)  # a restart keeps the day's choice
            item = show.next_item(settings)
            show.mark_shown(item)
            today |= {p.rel for p in item.photos}
            assert len(item.photos) == 3
        assert len(today) == 30
        days.append(today)
    assert len(set().union(*days[:3])) == 90  # everything once before anything comes round again
    assert len(set().union(*days[3:])) >= 75


def test_photos_added_today_need_not_wait_for_tomorrow(folder, settled):
    for index in range(40):
        photo(str(folder / f"{index:02}.jpg"))
    settings = FrameSettings(together=3, daily=20, day="2027-01-01")
    show = framer(folder)
    arranged(show, settings)
    photo(str(folder / "new.jpg"))
    assert any("new.jpg" in item.key for item in arranged(show, settings))
    for index in range(50, 90):
        photo(str(folder / f"{index}.jpg"))
    used = {p.rel for item in arranged(show, settings) for p in item.photos}
    assert len(used) == 25  # only a few more than usual
    assert len({p.rel for item in arranged(show, THREES) for p in item.photos}) == 81


def test_landscapes_go_on_either_side(folder, settled):
    for index in range(12):
        photo(str(folder / f"wide{index}.jpg"), (400, 300))
        photo(str(folder / f"tall{index}.jpg"))
    items = arranged(framer(folder), THREES)
    mixed = [item for item in items if {p.portrait for p in item.photos} == {True, False}]
    assert len(mixed) == 12 and {item.photos[0].portrait for item in mixed} == {True, False}


def test_offline_folder_forgets_nothing(folder, settled):
    photo(str(folder / "a.jpg"))
    photo(str(folder / "b.jpg"))
    show = framer(folder)
    show.mark_shown(show.next_item(FRAMED))
    os.rename(folder, str(folder) + "-away")
    assert show.next_item(FRAMED) is None
    os.rename(str(folder) + "-away", folder)
    assert [item.key for item in show.plan(FRAMED)] == ["a.jpg|b.jpg"]


def test_replacing_a_photo_or_colour_makes_a_new_picture(folder):
    path = str(folder / "a.jpg")
    photo(path, (400, 300))
    show = framer(folder)
    first = show.identity(show.next_item(FRAMED), FRAMED)
    assert show.identity(show.next_item(FRAMED), FRAMED) == first
    assert show.identity(show.next_item(FRAMED), FrameSettings("Navy")) != first
    photo(path, (420, 300))
    assert show.identity(show.next_item(FRAMED), FRAMED) != first


# -- the show, TV included ---------------------------------------------------
class FakeTV:
    """Just enough of a Frame: holds pictures and shows one."""

    def __init__(self):
        self.pictures, self.current, self.status, self.power, self.count = {"SAM-1": b"", "MY_PHONE": b""}, "SAM-1", "on", "on", 0

    def module(self):
        tv = self

        class Art:
            def supported(self):
                return True

            def get_artmode(self):
                return tv.status

            def get_current(self):
                return {"content_id": tv.current}

            def available(self):
                return [{"content_id": key} for key in tv.pictures]

            def upload(self, data, **_kwargs):
                assert opened(data).size == (3840, 2160)
                tv.count += 1
                tv.pictures[f"MY_F{tv.count}"] = data
                return f"MY_F{tv.count}"

            def select_image(self, content_id, show=True, matte=None):
                assert content_id in tv.pictures and matte is None
                tv.current = content_id

            def delete_list(self, ids):
                for content_id in ids:
                    assert content_id != tv.current
                    del tv.pictures[content_id]

            def close(self):
                pass

        class SamsungTVWS:
            def __init__(self, *_args, **_kwargs):
                self.token = "t"

            def art(self):
                return Art()

            def rest_device_info(self):
                return {"device": {"PowerState": tv.power}}

            def close(self):
                pass

        return SimpleNamespace(SamsungTVWS=SamsungTVWS)


@pytest.fixture
def tv():
    fake = FakeTV()
    with patch.dict("sys.modules", {"samsungtvws": fake.module()}):
        yield fake


@pytest.fixture
def show(hass, folder, tv, tmp_path):
    hass.config.media_dirs = {"local": str(folder)}
    hass.config.config_dir = str(tmp_path / "config")
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "1.2.3.4"}, options={CONF_LIBRARY_DIR: str(folder), "cleanup_max_items": 50})
    entry.add_to_hass(hass)
    client = SamsungFrameClient(hass, "1.2.3.4", token="t")
    client.set_db_path(str(tmp_path / "db" / "art.db"))
    runner = FolderShow(hass, entry, client)
    client.set_show_file(runner.async_show_file)
    entry.runtime_data = SamsungFrameRuntimeData(client=client, show=runner, look=runner.settings.key)
    return SimpleNamespace(entry=entry, client=client, run=runner)


def mine(tv):
    return {key for key in tv.pictures if key.startswith("MY_F")}


async def test_uploads_once_then_reuses(hass, folder, show, tv):
    for name in "ab":
        photo(str(folder / f"{name}.jpg"), (400, 300))
    for _ in range(6):
        assert await _async_change_photo(hass, show.entry)
    assert tv.count == 2 and tv.current in mine(tv)


async def test_a_large_folder_is_copied_to_the_tv_only_once(hass, folder, show, tv):
    """The usual limit leaves room for a whole album, so nothing is deleted and copied again."""
    options = {key: value for key, value in show.entry.options.items() if key != "cleanup_max_items"}
    hass.config_entries.async_update_entry(show.entry, options=options)
    for index in range(60):
        photo(str(folder / f"{index}.jpg"), (400, 300))
    await show.run.async_prepare()
    for _ in range(130):
        assert await _async_change_photo(hass, show.entry)
    assert tv.count == 60 == len(mine(tv))


@pytest.mark.parametrize("moment", ["drawing", "uploading", "reusing"])
async def test_art_never_comes_back_for_somebody_watching_tv(hass, folder, show, tv, moment):
    """Selecting a picture turns Art Mode on, so look again at the last moment."""
    photo(str(folder / "a.jpg"), (400, 300))
    await show.run.async_prepare()
    if moment == "reusing":
        photo(str(folder / "b.jpg"), (400, 300))
        await show.run.async_prepare()
        for _ in range(2):
            assert await _async_change_photo(hass, show.entry)
    before, count = tv.current, tv.count

    def start_watching(real):
        def _wrapped(*args, **kwargs):
            tv.status = "off"
            return real(*args, **kwargs)

        return _wrapped

    target = {
        "drawing": "custom_components.samsung_frame_art_director.folder_show.render",
        "uploading": "tests.test_framing.opened",
        "reusing": "custom_components.samsung_frame_art_director.framing.FolderFramer.next_item",
    }[moment]
    module = {"drawing": render, "uploading": opened, "reusing": FolderFramer.next_item}[moment]
    with patch(target, start_watching(module)):
        assert not await _async_change_photo(hass, show.entry)
    assert tv.current == before
    assert tv.count == count + (moment == "uploading")
    tv.status = "on"
    assert await _async_change_photo(hass, show.entry)
    assert tv.current != before and tv.count <= 2


async def test_deleted_replaced_and_recoloured_photos_leave_the_tv(hass, folder, show, tv):
    for name in "abc":
        photo(str(folder / f"{name}.jpg"), (400, 300))
    for _ in range(3):
        await _async_change_photo(hass, show.entry)
    assert len(mine(tv)) == 3
    (folder / "a.jpg").unlink()
    photo(str(folder / "b.jpg"), (500, 300))
    await show.run.async_prepare()
    for _ in range(4):
        await _async_change_photo(hass, show.entry)
    assert len(mine(tv)) == 2
    hass.config_entries.async_update_entry(show.entry, options={**show.entry.options, CONF_MOUNT_COLOR: "Navy"})
    for _ in range(4):
        await _async_change_photo(hass, show.entry)
    assert len(mine(tv)) == 2
    assert all(near(flat(opened(tv.pictures[key])), (0x1F, 0x2D, 0x44)) for key in mine(tv))
    assert {"SAM-1", "MY_PHONE"} <= set(tv.pictures)  # never the user's own


async def test_offline_folder_never_empties_the_tv(hass, folder, show, tv):
    for name in "ab":
        photo(str(folder / f"{name}.jpg"), (400, 300))
    for _ in range(2):
        await _async_change_photo(hass, show.entry)
    os.rename(folder, str(folder) + "-away")
    await show.run.async_cleanup({"max_items": 50})
    assert len(mine(tv)) == 2


async def test_photos_show_even_if_the_detector_cannot_be_installed(hass, folder, show, tv):
    photo(str(folder / "a.jpg"))
    with patch("homeassistant.requirements.async_process_requirements", side_effect=RuntimeError("offline")):
        assert await _async_change_photo(hass, show.entry)
    assert tv.count == 1


async def test_limit_still_applies(hass, folder, show, tv):
    hass.config_entries.async_update_entry(show.entry, options={**show.entry.options, "cleanup_max_items": 3})
    for index in range(8):
        photo(str(folder / f"{index}.jpg"), (400, 300))
    for _ in range(12):
        await _async_change_photo(hass, show.entry)
    assert len(mine(tv)) <= 4  # three, plus the one on screen


async def test_damaged_photo_is_skipped(hass, folder, show, tv):
    photo(str(folder / "good.jpg"), (400, 300))
    noise = io.BytesIO()
    Image.effect_noise((900, 700), 80).convert("RGB").save(noise, "JPEG")
    (folder / "half.jpg").write_bytes(noise.getvalue()[:20000])  # readable header, missing body
    for _ in range(4):
        assert await _async_change_photo(hass, show.entry)
    assert len(mine(tv)) == 1


@pytest.mark.parametrize(("status", "power"), [("off", "on"), ("on", "standby")])
async def test_never_interrupts_tv_or_wakes_a_sleeping_screen(hass, folder, show, tv, status, power):
    photo(str(folder / "a.jpg"))
    tv.status, tv.power = status, power
    assert not await _async_change_photo(hass, show.entry)
    assert tv.count == 0 and tv.current == "SAM-1"


async def test_gallery_choice_is_framed(folder, show, tv):
    photo(str(folder / "a.jpg"))
    assert await show.run.async_show_file(str(folder / "a.jpg"))
    assert near(flat(opened(tv.pictures[tv.current])), parse_hex("#efece4"))


async def test_new_colour_redraws_the_photo_on_screen(hass, folder, show, tv):
    photo(str(folder / "a.jpg"))
    await _async_change_photo(hass, show.entry)
    hass.config_entries.async_update_entry(show.entry, options={**show.entry.options, CONF_MOUNT_COLOR: "Black"})
    await async_update_options(hass, show.entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert near(flat(opened(tv.pictures[tv.current])), (0x16, 0x16, 0x16))


# -- when photos change -----------------------------------------------------
@pytest.fixture
def watched(hass):
    """A loaded entry with a controllable Art Mode status and a fake show."""
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_artmode_status = AsyncMock(return_value="on")
    client.async_is_awake = AsyncMock(return_value=True)
    run = MagicMock(async_show_next=AsyncMock(return_value=True), async_cleanup=AsyncMock())
    coordinator = create_entry_coordinator(
        hass, MagicMock(), entry, name="t", update_method=AsyncMock(), update_interval=None
    )
    coordinator.data = {"status": "off"}
    entry.runtime_data = SamsungFrameRuntimeData(client=client, show=run, coordinator=coordinator)

    def status(value):
        client.async_get_artmode_status.return_value = value
        coordinator.async_set_updated_data({"status": value})

    yield SimpleNamespace(entry=entry, shown=run.async_show_next, status=status, coordinator=coordinator)
    coordinator._unschedule_refresh()
    while entry.runtime_data.time_unsubs:
        entry.runtime_data.time_unsubs.pop()()


async def later(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_art_mode_start_shows_one_photo(hass, watched):
    _watch_art_mode(hass, watched.entry)
    watched.status("on")
    watched.status("on")
    await later(hass, 15)
    assert watched.shown.await_count == 1
    watched.status("off")
    watched.status("on")
    await later(hass, 40)
    assert watched.shown.await_count == 2


async def test_flicker_restart_and_switch_off_show_nothing(hass, watched):
    _watch_art_mode(hass, watched.entry)
    watched.status("on")
    watched.status("off")
    await later(hass, 15)
    hass.config_entries.async_update_entry(watched.entry, options={CONF_NEW_PHOTO_ON_ART_MODE: False})
    watched.status("on")
    await later(hass, 40)
    assert watched.shown.await_count == 0


async def test_set_time_changes_now_or_when_art_returns(hass, watched, freezer):
    hass.config_entries.async_update_entry(
        watched.entry, options={CONF_NEW_PHOTO_ON_ART_MODE: False, CONF_CHANGE_TIMES: "08:00, 18:00"}
    )
    _reload_change_times(hass, watched.entry)
    _watch_art_mode(hass, watched.entry)

    tomorrow = datetime.now(dt_util.DEFAULT_TIME_ZONE) + timedelta(days=1)

    async def at(hour, minute=0, second=1):
        now = tomorrow.replace(hour=hour, minute=minute, second=second)
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done(wait_background_tasks=True)

    watched.entry.runtime_data.client.async_get_artmode_status.return_value = "off"
    await at(8)
    assert watched.shown.await_count == 0
    watched.status("on")
    await at(8, 1)
    assert watched.shown.await_count == 1
    watched.status("off")
    watched.status("on")
    await at(8, 5)
    assert watched.shown.await_count == 1  # only once for that set time
    await at(18)
    assert watched.shown.await_count == 2


def test_change_times_setting():
    assert parse_change_times(" 18:30 ,8:00,08:00") == [(8, 0), (18, 30)]
    assert parse_change_times("") == parse_change_times("25:00") == parse_change_times("8") == []


async def test_the_whole_app_running_in_home_assistant(hass, folder, tv, tmp_path, hass_client):
    """Load it for real against a fake TV and use it like a person would."""
    from homeassistant.helpers import entity_registry as er

    hass.config.media_dirs = {"local": str(folder)}
    hass.config.config_dir = str(tmp_path / "config")
    for index in range(3):
        photo(str(folder / f"{index}.jpg"))
    os.utime(folder / "0.jpg")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Samsung Frame",
        version=3,
        data={"host": "1.2.3.4", "token": "t"},
        options={CONF_LIBRARY_DIR: str(folder), "enable_art_mode_settings": False, "inbox_dir": str(tmp_path / "config" / "in")},
    )
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("switch", DOMAIN, f"{entry.entry_id}_pair_portraits", config_entry=entry)
    # Typing a colour or times is off by default now; whoever had them before keeps them.
    for typed in ("mount_custom_color", "change_times"):
        er.async_get(hass).async_get_or_create("text", DOMAIN, f"{entry.entry_id}_{typed}", config_entry=entry)
    with patch.object(SamsungFrameClient, "async_connect_and_pair", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    registry = er.async_get(hass)
    ids = {e.unique_id.removeprefix(f"{entry.entry_id}_"): e.entity_id for e in registry.entities.values()}
    assert hass.states.get(ids["mount_color"]).state == "Off-white"
    assert hass.states.get(ids["new_photo_on_art_mode"]).state == "on"
    assert hass.states.get(ids["portraits_together"]).state == "3"
    assert "pair_portraits" not in ids
    player = next(e.entity_id for e in registry.entities.values() if e.domain == "media_player")

    async def rotate():
        await hass.services.async_call(
            DOMAIN, "rotate_art_now", {"source": "folder", "entity_id": player}, blocking=True
        )

    await rotate()
    assert tv.count == 1
    await hass.services.async_call("text", "set_value", {"entity_id": ids["mount_custom_color"], "value": "#335544"}, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ids["mount_color"]).state == "Custom"
    assert near(flat(opened(tv.pictures[tv.current])), (0x33, 0x55, 0x44))
    await rotate()
    assert len(mine(tv)) <= 2
    await hass.services.async_call("text", "set_value", {"entity_id": ids["change_times"], "value": "08:00, 18:00"}, blocking=True)
    await hass.async_block_till_done()
    assert len(entry.runtime_data.time_unsubs) == 2
    with pytest.raises(ValueError):
        await hass.services.async_call("text", "set_value", {"entity_id": ids["change_times"], "value": "8 o'clock"}, blocking=True)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert sorted(os.listdir(folder)) == ["0.jpg", "1.jpg", "2.jpg"]  # originals untouched, nothing added


def test_every_planned_row_can_be_drawn():
    """Rounding to whole pixels must never stop a row that was planned around people."""
    pick = random.Random(7)
    planned = 0
    for _ in range(20000):
        count = pick.choice((2, 3))
        sizes = [(pick.choice((1512, 2268, 3024, 1170, 1536)), pick.choice((2016, 4032, 2532, 2048))) for _ in range(count)]
        people = []
        for _ in range(count):
            left, top = pick.uniform(0, 0.5), pick.uniform(0, 0.5)
            box = (left, top, pick.uniform(left + 0.1, 1), pick.uniform(top + 0.1, 1))
            people.append(pick.choice((None, box, box, box)))
        widths = row_widths([width / height for width, height in sizes], people)
        if widths is None:
            continue
        planned += 1
        for (width, height), photo_width, box in zip(sizes, widths, people, strict=True):
            crop = crop_to(width, height, photo_width / ROW_HEIGHT, box)
            assert crop is not None, (sizes, people)
            assert crop[0] >= 0 and crop[2] <= width + 1e-6 and crop[1] >= 0 and crop[3] <= height + 1e-6
            if box:  # at most a sliver of the space around people is lost
                assert crop[0] <= box[0] * width + 1e-6 and crop[2] >= box[2] * width - width * 0.005 - 1e-6
    assert planned > 2000


def test_a_photo_that_needs_all_its_width_is_still_drawn(tmp_path):
    """The fault seen on a real TV: three portraits, one filled edge to edge by people."""
    paths = []
    for name in ("a", "b", "c"):
        Image.new("RGB", (1512, 2016), "#557799").save(tmp_path / f"{name}.jpg")
        paths.append(str(tmp_path / f"{name}.jpg"))
    for share in (0.7001, 0.7333, 0.77777, 0.8123):
        assert render(paths, FrameSettings(together=3), [(0.0, 0.3, share, 0.6), None, None])


# -- events ----------------------------------------------------------------
DAY = 86400
BEACH, TOWN = (37.0, -8.0), (52.5, 13.4)


def shot(name, day, place=None, look=(50, 10, 0, 0)):
    return Photo(f"{name}.jpg", "", 1, 1, 0, True, day * DAY, look=look, place=place)


def test_events_follow_on_from_each_other():
    photos = [
        shot("h1", 1, BEACH), shot("h2", 3), shot("h3", 6, BEACH),  # a holiday; one photo has no place
        shot("home", 7, TOWN),  # the next day, but an ocean away
        shot("later", 30, TOWN), shot("unknown", 40),
    ]  # fmt: skip
    events = {p.rel[:-4]: p.event for p in with_events(photos)}
    assert events["h1"] == events["h2"] == events["h3"]
    assert len({events[name] for name in ("h1", "home", "later", "unknown")}) == 4


def test_an_event_stays_together_and_is_matched_by_colour_within():
    dark, bright = (20, 10, 0, 0), (80, 30, 5, 20)
    photos = [
        shot(f"{event}{index}", start + index / 10, place, dark if index < 3 else bright)
        for event, start, place in (("holiday", 10, BEACH), ("home", 60, TOWN))
        for index in range(6)
    ]
    groups, loose = match_photos(with_events(photos), 3)
    assert not loose
    assert {"|".join(p.rel[:-4] for p in group) for group in groups} == {
        "holiday0|holiday1|holiday2", "holiday3|holiday4|holiday5", "home0|home1|home2", "home3|home4|home5",
    }  # fmt: skip


@pytest.mark.parametrize("extension", ["jpg", "heic"])
def test_place_is_read_from_the_photo(tmp_path, extension):
    from pillow_heif import register_heif_opener

    register_heif_opener()
    image = Image.new("RGB", (64, 80))
    exif = Image.Exif()
    exif[0x8825] = {1: "N", 2: (37.0, 1.0, 12.0), 3: "W", 4: (8.0, 3.0, 0.0)}
    image.save(tmp_path / f"a.{extension}", exif=exif)
    image.save(tmp_path / f"b.{extension}")
    with Image.open(tmp_path / f"a.{extension}") as placed, Image.open(tmp_path / f"b.{extension}") as without:
        assert framing._place(placed) == (37.02, -8.05)
        assert framing._place(without) is None


def test_a_better_search_looks_again_and_uses_the_old_result_meanwhile(folder, settled):
    for index in range(5):
        photo(str(folder / f"{index}.jpg"))
    arranged(framer(folder), THREES)
    found = []
    with (
        patch("custom_components.samsung_frame_art_director.framing.PEOPLE_VERSION", 99),
        patch("custom_components.samsung_frame_art_director.framing.PEOPLE_BATCH", 2),
    ):
        show = Prepared(
            str(folder), str(folder.parent / "state" / "order.json"), None, lambda p: found.extend(p) or [None] * len(p)
        )
        items = show.plan(THREES)
        assert show.pending == 3 and len(found) == 2
        assert items and all(len(item.photos) > 1 for item in items)
        arranged(show, THREES)
        show.plan(THREES)
    assert len(found) == 5
