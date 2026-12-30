"""Offline regressions for visual selection and the two FFmpeg render modes."""

import argparse
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from scripts import visual_filter


class VisualSelectionTests(unittest.TestCase):
    def test_cached_scores_can_be_reselected(self):
        with tempfile.TemporaryDirectory() as name:
            source = Path(name) / "placeholder"
            source.write_bytes(b"media identity")
            report = {
                "version": 1, "sha256": visual_filter.digest(source), "fps": 2,
                "scan_violence": True,
                "frames": [[{"FEMALE_BREAST_EXPOSED": 0.65}, 0.10], [{}, 0.80]],
            }
            policy = argparse.Namespace(
                nudity="explicit", violence="graphic", nudity_confidence=0.55,
                violence_confidence=0.65, pad=0,
            )
            ranges = list(visual_filter.scan_ranges(report, source, policy))
            self.assertEqual(ranges, [(0.25, 0.75)])
            policy.nudity = "exposed"
            ranges = visual_filter.scan_ranges(report, source, policy)
            self.assertEqual(visual_filter.merge_ranges(ranges, 1), [(0, 0.75)])
            source.write_bytes(b"different cut")
            with self.assertRaisesRegex(ValueError, "exact file"):
                list(visual_filter.scan_ranges(report, source, policy))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class VisualRenderTests(unittest.TestCase):
    def run_ffmpeg(self, *args, capture=False):
        return subprocess.run(visual_filter.FFMPEG + list(args), check=True, capture_output=capture).stdout

    def test_blacks_out_only_selected_frames_and_cuts_multiple_ranges(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            source, black, cut = (folder / f"{name}.mkv" for name in ("source", "black", "cut"))
            subtitle = folder / "source.srt"
            subtitle.write_text("1\n00:00:00,500 --> 00:00:02,000\nHello\n", encoding="ascii")
            self.run_ffmpeg(
                "-f", "lavfi", "-i", "color=red:s=96x64:r=25:d=4",
                "-f", "lavfi", "-i", "sine=duration=4",
                "-f", "lavfi", "-i", "sine=frequency=650:duration=4",
                "-i", str(subtitle), "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s",
                "-vf", "drawbox=color=lime:t=fill:enable='between(t,1.10,2.42)+between(t,3.10,3.42)'",
                "-c:v", "libx264", "-c:a", "aac", "-c:s", "srt",
                "-metadata:s:a:1", "title=English (Clean)",
                "-disposition:a:0", "0", "-disposition:a:1", "default", str(source),
            )
            sidecar = folder / "reviewed.json"
            media = visual_filter.probe(source)
            sidecar.write_text(json.dumps({
                "duration": media.duration,
                "scenes": [
                    {"start": 1, "end": 2, "category": "nudity", "severity": "exposed"},
                    {"start": "0:01.8", "end": "00:00:02.5", "category": "violence", "severity": "graphic"},
                    {"start": 3, "end": 3.5, "category": "violence", "severity": "mild"},
                ],
            }), encoding="utf-8")
            cli = ["render", str(source), "--timecodes", str(sidecar)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(visual_filter.main([*cli, "--output", str(black)]), 0)

            def pixel(at):
                rgb = self.run_ffmpeg(
                    "-ss", str(at), "-i", str(black), "-an", "-sn", "-frames:v", "1",
                    "-pix_fmt", "rgb24", "-f", "rawvideo", "-", capture=True,
                )
                self.assertGreaterEqual(len(rgb), 3)
                return rgb[:3]

            self.assertGreater(pixel(0.5)[0], 200)
            self.assertLess(max(pixel(1.5)), 10)
            self.assertGreater(pixel(3.2)[1], 200)
            black_media = visual_filter.probe(black)
            self.assertAlmostEqual(black_media.duration, media.duration, delta=0.08)
            self.assertEqual([s["codec_type"] for s in black_media.streams], ["video", "audio", "audio", "subtitle"])

            cut_cli = [*cli, "--mode", "cut", "--violence", "mild", "--output", str(cut)]
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(visual_filter.main(cut_cli), 1)
            self.assertFalse(cut.exists())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(visual_filter.main([*cut_cli, "--drop-timed-metadata"]), 0)
            cut_pixels = self.run_ffmpeg(
                "-i", str(cut), "-an", "-vf", "scale=2:2",
                "-pix_fmt", "rgb24", "-f", "rawvideo", "-", capture=True,
            )
            self.assertGreater(len(cut_pixels), 12)
            self.assertLess(max(cut_pixels[1::3]), 30)
            cut_media = visual_filter.probe(cut)
            self.assertAlmostEqual(cut_media.duration, media.duration - 2, delta=0.08)
            self.assertEqual([s["codec_type"] for s in cut_media.streams], ["video", "audio", "audio"])
            self.assertEqual(cut_media.streams[2]["tags"]["title"], "English (Clean)")
            self.assertEqual(cut_media.streams[2]["disposition"]["default"], 1)


if __name__ == "__main__":
    unittest.main()
