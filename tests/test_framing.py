"""The framed photo folder: drawing, pairing, order, changes and tidying."""

import io
import os
import random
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
    MOUNT_AUTO,
    MOUNT_COLORS,
    MOUNT_CUSTOM,
    MOUNT_NONE,
    MOUNT_OPTIONS,
    TRIO_BORDER,
    TRIO_SIZE,
    FolderFramer,
    FrameSettings,
    FramingError,
    Photo,
    crop_to,
    pair_by_date,
    parse_hex,
    render,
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


@pytest.fixture
def settled():
    """Treat newly written files as a finished copy."""
    with patch("custom_components.samsung_frame_art_director.framing.SETTLE_SECONDS", -1):
        yield


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "photos").mkdir()
    return tmp_path / "photos"


def framer(folder):
    return FolderFramer(str(folder), str(folder.parent / "state" / "order.json"))


def opened(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def flat(picture):
    """Average a patch of mount, ignoring its paper grain."""
    return picture.crop((120, 1000, 180, 1060)).resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))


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
    assert near(picture.getpixel((1150, 1080)), (220, 20, 20))
    assert near(picture.getpixel((2690, 1080)), (20, 20, 220))
    assert near(picture.getpixel((1920, 1080)), parse_hex("#efece4"))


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
def test_pairing_matches_the_slow_exact_answer():
    rng = random.Random(4)
    for count in range(1, 12):
        for _ in range(60):
            photos = [Photo(str(i), "", 0, 0, 0, True, rng.randrange(500)) for i in range(count)]
            pairs, spare = pair_by_date(photos)
            assert sorted([p.rel for pair in pairs for p in pair] + [p.rel for p in spare]) == sorted(p.rel for p in photos)
            cost = sum(b.taken - a.taken for a, b in pairs)
            times = sorted(p.taken for p in photos)
            options = [times] if count % 2 == 0 else [times[:i] + times[i + 1 :] for i in range(count)]
            assert cost == min(sum(o[i + 1] - o[i] for i in range(0, len(o), 2)) for o in options)


def test_pairs_stay_together_as_photos_come_and_go(folder, settled):
    for index, day in enumerate((1, 2, 20, 21)):
        photo(str(folder / f"p{index}.jpg"), taken=f"2026:05:{day:02} 10:00:00")
    photo(str(folder / "wide.jpg"), (400, 300))
    keys = {item.key for item in framer(folder).plan(FRAMED)}
    assert keys == {"p0.jpg|p1.jpg", "p2.jpg|p3.jpg", "wide.jpg"}
    # A better match for p1 arrives: nothing is reshuffled, even after a restart.
    photo(str(folder / "sub" / "new.jpg"), taken="2026:05:02 10:01:00")
    keys = {item.key for item in framer(folder).plan(FRAMED)}
    assert keys == {"p0.jpg|p1.jpg", "p2.jpg|p3.jpg", "sub/new.jpg", "wide.jpg"}
    # Removing one of a pair frees the other, which joins the spare one.
    (folder / "p3.jpg").unlink()
    keys = {item.key for item in framer(folder).plan(FRAMED)}
    assert keys == {"p0.jpg|p1.jpg", "sub/new.jpg|p2.jpg", "wide.jpg"}


def test_pairing_waits_for_a_copy_to_finish_and_can_be_off(folder):
    photo(str(folder / "a.jpg"))
    photo(str(folder / "b.jpg"))
    assert {item.key for item in framer(folder).plan(FRAMED)} == {"a.jpg", "b.jpg"}
    with patch("custom_components.samsung_frame_art_director.framing.SETTLE_SECONDS", -1):
        assert {item.key for item in framer(folder).plan(FrameSettings(together=1))} == {"a.jpg", "b.jpg"}
        assert {item.key for item in framer(folder).plan(FRAMED)} == {"a.jpg|b.jpg"}


def test_folder_ignores_what_is_not_a_photo(folder):
    photo(str(folder / "ok.jpg"))
    photo(str(folder / "@eaDir" / "thumb.jpg"))
    photo(str(folder / ".hidden" / "x.jpg"))
    photo(str(folder / "._ok.jpg"))
    (folder / "clip.mov").write_bytes(b"x")
    (folder / "bad.jpg").write_bytes(b"x")
    assert [found.rel for found in framer(folder).scan()] == ["ok.jpg"]


# -- three together -----------------------------------------------------------
def test_three_have_one_even_border(tmp_path):
    paths = []
    for index, color in enumerate(((220, 20, 20), (20, 180, 20), (20, 20, 220))):
        paths.append(str(tmp_path / f"{index}.jpg"))
        photo(paths[-1], (600, 800), color)
    picture = opened(render(paths, FrameSettings("White")))
    row = [max(picture.getpixel((x, 1080))) - min(picture.getpixel((x, 1080))) > 90 for x in range(3840)]
    edges = [x for x in range(1, 3840) if row[x] != row[x - 1]]
    column = [max(picture.getpixel((1920, y))) - min(picture.getpixel((1920, y))) > 90 for y in range(2160)]
    top, bottom = column.index(True), 2160 - column[::-1].index(True)
    spaces = [edges[0], edges[2] - edges[1], edges[4] - edges[3], 3840 - edges[5], top, 2160 - bottom]
    assert all(abs(space - TRIO_BORDER) <= 3 for space in spaces), spaces
    assert TRIO_SIZE[0] * 3 + TRIO_BORDER * 4 == 3840


def test_crop_never_zooms_and_moves_only_as_far_as_needed():
    shape = TRIO_SIZE[0] / TRIO_SIZE[1]
    width = 800 * shape
    middle = crop_to(600, 800, shape, None)
    assert middle == pytest.approx(((600 - width) / 2, 0, (600 + width) / 2, 800))
    assert crop_to(600, 800, shape, (0.4, 0.1, 0.6, 0.3)) == middle  # already safe: not moved
    for people in ((0.0, 0.2, 0.3, 0.4), (0.7, 0.2, 1.0, 0.4), (0.05, 0.0, 0.8, 0.9)):
        left, top, right, bottom = crop_to(600, 800, shape, people)
        assert (top, bottom) == (0, 800) and right - left == pytest.approx(width)
        assert left <= people[0] * 600 + 1e-6 and right >= people[2] * 600 - 1e-6
    assert crop_to(600, 800, shape, (0.02, 0.2, 0.98, 0.4)) is None
    tall = crop_to(450, 1000, shape, (0.3, 0.0, 0.6, 0.1))
    assert tall[1] == 0 and tall[2] - tall[0] == 450


def people_from(answers):
    return lambda paths: [answers.get(os.path.basename(path)) for path in paths]


def test_people_at_the_edge_stay_in_the_picture(folder, settled):
    for index in range(3):
        path = folder / f"{index}.jpg"
        image = Image.new("RGB", (600, 800), (90, 90, 90))
        image.paste((250, 0, 0), (0, 300, 60, 400))  # someone at the far left
        image.save(path, quality=95, subsampling=0)
    show = FolderFramer(str(folder), str(folder / ".s"), None, people_from({"1.jpg": [0.0, 0.3, 0.2, 0.6]}))
    (item,) = show.plan(THREES)
    picture = opened(render([p.path for p in item.photos], THREES, [p.people for p in item.photos]))

    def red_columns(slot):
        left = TRIO_BORDER + slot * (TRIO_SIZE[0] + TRIO_BORDER)
        pixels = (picture.getpixel((left + x, TRIO_BORDER + 810)) for x in range(TRIO_SIZE[0]))
        return sum(red > 150 and green < 80 for red, green, _ in pixels)

    assert red_columns(1) > 90  # all of them, minus the shadow at the edge
    assert red_columns(0) == red_columns(2) == 0  # the same crop without a face


def test_threes_spread_people_and_whole_folder(folder, settled):
    for index in range(5):
        photo(str(folder / f"{index}.jpg"), taken=f"2026:05:0{index + 1} 10:00:00")
    photo(str(folder / "Whole" / "w.jpg"))
    photo(str(folder / "wide.jpg"), (400, 300))
    find = people_from({"1.jpg": [0.01, 0.2, 0.99, 0.5]})
    show = FolderFramer(str(folder), str(folder.parent / "s.json"), None, find)
    assert {item.key for item in show.plan(THREES)} == {"0.jpg|2.jpg|3.jpg", "1.jpg|Whole/w.jpg", "4.jpg", "wide.jpg"}
    # A sixth and seventh: the spare becomes a pair, then a three.
    photo(str(folder / "5.jpg"), taken="2026:05:06 10:00:00")
    assert "4.jpg|5.jpg" in {item.key for item in show.plan(THREES)}
    photo(str(folder / "6.jpg"), taken="2026:05:07 10:00:00")
    again = FolderFramer(str(folder), str(folder.parent / "s.json"), None, find)
    assert {"0.jpg|2.jpg|3.jpg", "4.jpg|5.jpg|6.jpg"} <= {item.key for item in again.plan(THREES)}
    # Trying two together and going back changes nothing.
    again.plan(FRAMED)
    assert "0.jpg|2.jpg|3.jpg" in {item.key for item in again.plan(THREES)}


def test_people_are_looked_for_once_and_in_small_batches(folder, settled):
    calls = []

    def find(paths):
        calls.append(len(paths))
        return [None] * len(paths)

    for index in range(20):
        photo(str(folder / f"{index:02}.jpg"))
    show = FolderFramer(str(folder), str(folder.parent / "s.json"), None, find)
    items = show.plan(THREES)
    assert show.pending == 12 and all(len(item.photos) == 1 for item in items)
    while show.pending:
        items = show.plan(THREES)
    assert sorted(len(item.photos) for item in items) == [2] + [3] * 6
    assert sum(calls) == 20
    FolderFramer(str(folder), str(folder.parent / "s.json"), None, find).plan(THREES)
    assert sum(calls) == 20


def test_without_a_working_detector_nothing_is_cropped(folder, settled):
    def broken(_paths):
        raise RuntimeError("illegal instruction")

    for index in range(4):
        photo(str(folder / f"{index}.jpg"))
    show = FolderFramer(str(folder), str(folder.parent / "s.json"), None, broken)
    assert [len(item.photos) for item in show.plan(THREES)] == [2, 2]


def test_detector_process(tmp_path):
    from custom_components.samsung_frame_art_director import faces

    assert faces.keep_box([[100, 100, 200, 200], [700, 150, 800, 250]], 1000, 1000) == (0.04, 0.03, 0.86, 0.3)
    photo(str(tmp_path / "a.jpg"))
    (tmp_path / "bad.jpg").write_bytes(b"x")
    worker = tmp_path / "face_worker.py"
    worker.write_text(
        "import json,sys\n"
        "while line := sys.stdin.buffer.readline():\n"
        "    size = json.loads(line); sys.stdin.buffer.read(size['width'] * size['height'])\n"
        "    print(json.dumps([[30, 40, 60, 80]]))\n"
    )
    with patch.object(faces, "__file__", str(tmp_path / "faces.py")):
        found = faces.find_people([str(tmp_path / "bad.jpg"), str(tmp_path / "a.jpg")])
        assert found[0] is None and found[1] == (0.04, 0.03, 0.26, 0.25)
        worker.write_text("import os; os.abort()")
        with pytest.raises(faces.FacesUnavailable):
            faces.find_people([str(tmp_path / "a.jpg")])


def test_pairs_saved_by_the_first_version_are_kept(folder, settled):
    for name in "abcd":
        photo(str(folder / f"{name}.jpg"))
    saved = folder.parent / "s.json"
    saved.write_text('{"pairs": [["a.jpg", "d.jpg"]], "shown": ["a.jpg|d.jpg"], "last": "a.jpg|d.jpg"}')
    show = FolderFramer(str(folder), str(saved))
    assert {item.key for item in show.plan(FRAMED)} == {"a.jpg|d.jpg", "b.jpg|c.jpg"}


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
            show.mark_shown(item, FRAMED)
            assert item.key != last
            last = item.key
            keys.append(last)
        assert len(set(keys)) == 7


def test_offline_folder_forgets_nothing(folder, settled):
    photo(str(folder / "a.jpg"))
    photo(str(folder / "b.jpg"))
    show = framer(folder)
    show.mark_shown(show.next_item(FRAMED), FRAMED)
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


async def test_deleted_replaced_and_recoloured_photos_leave_the_tv(hass, folder, show, tv):
    for name in "abc":
        photo(str(folder / f"{name}.jpg"), (400, 300))
    for _ in range(3):
        await _async_change_photo(hass, show.entry)
    assert len(mine(tv)) == 3
    (folder / "a.jpg").unlink()
    photo(str(folder / "b.jpg"), (500, 300))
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
