import random
import struct
import unittest
from pathlib import Path
from unittest.mock import patch

from simharbor import cloud_audio, media_check
from simharbor.errors import Failure

SOURCE = Path(__file__).resolve().parents[1] / "examples/Cutleaf/Media/Coast.mp4"
MOVIE = Path("Cutleaf.mp4")


class AudioTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(42)
        levels = [rng.randrange(100, 1000) for _ in range(375)]
        # Each 20 ms reference block becomes 10 ms with changed gain and frequency.
        self.source = b"".join(struct.pack("<hh", 2 * v, -2 * v) * 160 for v in levels)
        self.movie = b"".join(struct.pack("<hhhh", v, v, -v, -v) * 40 for v in levels)

    def compare(self, movie):
        with patch.object(
            media_check, "decode", side_effect=lambda path, *_: self.source if path == SOURCE else movie
        ):
            return cloud_audio.analyze(MOVIE, SOURCE)

    def test_signed_delay_with_different_waveforms(self):
        block = 160 * 2
        for lag in (-30, -7, 0, 17, 30):
            with self.subTest(lag=lag):
                offset = -lag * block
                result = self.compare(self.movie[offset:] + self.movie[:offset])
                self.assertEqual(result["audioLagMs"], lag * 10)
                self.assertEqual(result["envelopeCorrelation"], 1.0)
                self.assertEqual(result["longestSilenceMs"], 0)

    def test_distinguishes_initial_padding_from_a_longer_interior_dropout(self):
        movie = bytearray(self.movie)
        movie[: 44 * 32] = bytes(44 * 32)
        movie[1000 * 32 : 1132 * 32] = struct.pack("<h", 40) * (132 * 16)
        result = self.compare(bytes(movie))
        self.assertEqual(result["leadingSilenceMs"], 44)
        self.assertEqual(result["longestSilenceMs"], 132)
        self.assertEqual(result["audioLagMs"], 0)

    def test_no_alignment_claim_on_silence_or_short_audio(self):
        result = self.compare(bytes(len(self.movie)))
        self.assertEqual(result["audioLagMs"], 0)
        self.assertEqual(result["envelopeCorrelation"], 0)
        self.assertEqual(result["leadingSilenceMs"], 3750)
        with self.assertRaises(Failure) as error:
            self.compare(b"")
        self.assertEqual(error.exception.code, "SHORT_AUDIO")

    @unittest.skipUnless(media_check.available(), "optional FFmpeg tools not installed")
    def test_stock_wave_envelope_survives_double_speed_resampling(self):
        decode = media_check.decode

        def sped_up(path, *options):
            if path == MOVIE:
                return decode(SOURCE, "-af", "asetrate=96000", *options)
            return decode(path, *options)

        with patch.object(media_check, "decode", side_effect=sped_up):
            result = cloud_audio.analyze(MOVIE, SOURCE)
        self.assertLessEqual(abs(result["audioLagMs"]), 10)
        self.assertGreater(result["envelopeCorrelation"], 0.98)
