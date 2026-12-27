import unittest
from unittest.mock import patch

from simharbor import host
from simharbor import media_check as media
from simharbor.common import encode
from tests.base import Case

FIXTURE = host.ROOT / "examples/Cutleaf/Media/Coast.mp4"


def movie(color=False, still=False):
    def frame(n):
        pixels = []
        for i in range(media.SIDE):
            level = 240 if i % 2 or i == n else 40
            pixels.extend([level, 0 if color else level, level])
        return bytes(pixels) * media.SIDE

    return b"".join(frame(n if not still else 0) for n in range(media.SAMPLES))


class MediaTests(Case):
    info = {
        "width": 720,
        "height": 720,
        "video": "h264",
        "duration": 3.75,
        "containerDuration": 3.75,
        "videoStart": 0,
        "audio": "aac",
        "audioDuration": 3.74,
        "audioStart": 0,
    }

    def test_negative_controls_for_false_greens(self):
        with (
            patch.object(media, "probe", return_value=dict(self.info)),
            patch.object(media, "frames", return_value=movie()) as frames,
            patch.object(media, "sound", return_value={"audioRms": 420, "decodedAudioDuration": 3.74}) as sound,
        ):
            options = {"duration": 3.75, "ratio": "1:1", "mono": True, "audio": True, "motion": True}
            self.assertTrue(media.check("film", **options)["passed"])
            frames.return_value = movie(color=True)
            self.assertFalse(media.check("film", **options)["checks"]["monochrome"])
            frames.return_value = movie(still=True)
            self.assertFalse(media.check("film", **options)["checks"]["motion"])
            frames.return_value = movie()
            sound.return_value = {"audioRms": 0, "decodedAudioDuration": 1.0}
            result = media.check("film", **options)["checks"]
            self.assertFalse(result["sync"] or result["audible"])
            self.assertFalse(media.check("film", duration=4.2, ratio="9:16", silent=True)["passed"])
            self.raises("INVALID_ARGUMENT", media.check, "film", duration=float("nan"))
            self.raises("INVALID_ARGUMENT", media.check, "film", ratio="0:0")
            self.raises("INVALID_ARGUMENT", media.check, "film", audio=True, silent=True)

    def test_packet_span_and_container_edit_must_each_match_their_reference(self):
        info = {**self.info, "duration": 23.5, "containerDuration": 23.533333, "audio": None}
        with patch.object(media, "probe", return_value=info), patch.object(media, "frames", return_value=movie()):
            options = {"duration": 23.5, "container_duration": 23.533333, "tolerance": 0.01}
            self.assertTrue(media.check("silent", **options)["passed"])
            self.assertFalse(media.check("silent", duration=23.5, tolerance=0.01)["checks"]["duration"])
            self.assertFalse(media.check("silent", duration=23.533333, tolerance=0.01)["checks"]["duration"])
            self.assertFalse(media.check("silent", **{**options, "duration": 23.533333})["checks"]["duration"])
            self.assertFalse(
                media.check("silent", **{**options, "container_duration": 23.5})["checks"]["duration"]
            )
            self.raises("INVALID_ARGUMENT", media.check, "silent", container_duration=23.5)
            self.raises("INVALID_ARGUMENT", media.check, "silent", duration=23.5, container_duration=float("nan"))

    def test_display_dimensions_follow_rotation(self):
        track = {"codec_type": "video", "codec_name": "h264", "duration": "3.75", "width": 1280, "height": 720}
        for extra in ({"tags": {"rotate": "90"}}, {"side_data_list": [{"rotation": -90}]}):
            data = {"format": {"duration": "3.75"}, "streams": [{**track, **extra}]}
            with patch.object(media, "run", return_value=encode(data)):
                info = media.probe(FIXTURE)
                self.assertEqual((info["width"], info["height"]), (720, 1280))
        with patch.object(media, "run", return_value=encode({"streams": []})):
            self.raises("NO_VIDEO", media.probe, FIXTURE)

    @unittest.skipUnless(media.available(), "optional FFmpeg tools not installed")
    def test_decode_real_fixture_and_reject_incorrect_edit(self):
        data = media.check(
            FIXTURE, duration=8, ratio="16:9", motion=True, color=True, audio=True, reference=FIXTURE
        )
        self.assertTrue(data["passed"], data)
        wrong = media.check(FIXTURE, duration=3.75, ratio="1:1", mono=True)
        self.assertFalse(wrong["passed"])
        self.assertFalse(any(wrong["checks"][key] for key in ("duration", "ratio", "monochrome")))
