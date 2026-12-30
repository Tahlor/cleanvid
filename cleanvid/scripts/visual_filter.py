"""Local visual detection with reusable scores and reviewed timecodes."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


FFMPEG = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror"]
NUDITY_CLASSES = {
    "explicit": {"ANUS_EXPOSED", "FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED"},
    "exposed": {"FEMALE_BREAST_EXPOSED", "BUTTOCKS_EXPOSED"},
    "sensitive": {"FEMALE_BREAST_COVERED", "BUTTOCKS_COVERED", "FEMALE_GENITALIA_COVERED"},
}
NUDITY_LEVELS = tuple(NUDITY_CLASSES)
VIOLENCE_LEVELS = ("graphic", "moderate", "mild")
VIOLENCE_MODEL_SHA256 = "8c28c49d9075f3ad15ebdc2961f02d5b3f99be944815b848b49c9f0e6f3fb689"
SCAN_VERSION = 1


@dataclass(frozen=True)
class Media:
    duration: float
    video: dict
    streams: list
    chapters: list


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-show_chapters", "-of", "json", "-protocol_whitelist", "file", str(path)],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    data = json.loads(result.stdout)
    duration = float(data.get("format", {}).get("duration", "nan"))
    videos = [stream for stream in data.get("streams", [])
              if stream["codec_type"] == "video" and not stream["disposition"].get("attached_pic")]
    if not math.isfinite(duration) or duration <= 0 or len(videos) != 1:
        raise ValueError("Expected a finite-duration file with one playable video track")
    return Media(duration, videos[0], data["streams"], data.get("chapters", []))


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def local_path(value):
    path = Path(value).resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"Expected a local file: {path}")
    return path


def publish(staged, destination):
    # Reserve this name exclusively so concurrent renders cannot overwrite each other.
    with destination.open("xb"):
        pass
    try:
        os.replace(staged, destination)
    except OSError:
        destination.unlink()
        raise


def scan(video, media, fps, violence_model):
    try:
        import cv2
        import numpy as np
        import onnxruntime as ort
        from nudenet import NudeDetector
    except ImportError as exc:
        raise ValueError("Install requirements-visual.txt to run local scans") from exc

    nude_detector = NudeDetector()
    gore_detector = None
    if violence_model is not None:
        if digest(local_path(violence_model)) != VIOLENCE_MODEL_SHA256:
            raise ValueError("Unexpected violence model; use the pinned ONNX file in the README")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        gore_detector = ort.InferenceSession(
            str(violence_model), sess_options=options, providers=["CPUExecutionProvider"]
        )

    side = 480
    frame_size = side * side * 3
    filters = (
        f"fps={fps}:start_time=0:eof_action=pass,"
        f"scale={side}:{side}:force_original_aspect_ratio=decrease,"
        f"pad={side}:{side}:(ow-iw)/2:(oh-ih)/2"
    )
    command = FFMPEG + [
        "-protocol_whitelist", "file,pipe", "-i", str(video), "-map", f"0:{media.video['index']}", "-vf", filters,
        "-pix_fmt", "rgb24", "-f", "rawvideo", "-threads:v", "1", "-",
    ]
    frames = []
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        try:
            for chunk in iter(lambda: process.stdout.read(frame_size), b""):
                if len(chunk) != frame_size:
                    raise ValueError("FFmpeg produced a partial video frame")
                rgb = np.frombuffer(chunk, dtype=np.uint8).reshape(side, side, 3)
                bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                scores = {}
                for detection in nude_detector.detect(bgr):
                    label = detection["class"]
                    scores[label] = max(scores.get(label, 0.0), float(detection["score"]))
                gore = None
                if gore_detector is not None:
                    resized = cv2.resize(rgb, (224, 224), interpolation=cv2.INTER_LINEAR)
                    pixels = resized.astype(np.float32).transpose(2, 0, 1)[None]
                    gore = float(gore_detector.run(None, {"image": pixels})[0][0][0])
                frames.append([scores, gore])
            if process.wait() != 0 or not frames:
                raise ValueError("Local scan failed to decode the video")
        finally:
            if process.poll() is None:
                process.kill()
    return frames


def number(value, label, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be numeric")
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be between {minimum:g} and {maximum:g}")
    return value


def accepted_levels(levels, threshold):
    if threshold == "off":
        return ()
    return levels[:levels.index(threshold) + 1]


def scan_ranges(report, video, args):
    if report.get("version") != SCAN_VERSION or report.get("sha256") != digest(video):
        raise ValueError("Scan report does not match this exact file; rescan the input")
    fps = number(report["fps"], "scan fps", 0.25, 30)
    frames = report["frames"]
    if not isinstance(frames, list) or not frames:
        raise ValueError("Scan report has no frame scores")
    if args.violence != "off" and not report["scan_violence"]:
        raise ValueError("This report lacks a violence scan; rescan or use --violence off")
    nude_labels = set().union(*(NUDITY_CLASSES[level] for level in accepted_levels(NUDITY_LEVELS, args.nudity)))
    for index, (labels, gore) in enumerate(frames):
        nude = any(number(score, label, 0, 1) >= args.nudity_confidence
                   for label, score in labels.items() if label in nude_labels)
        violent = args.violence != "off" and number(gore, "gore score", 0, 1) >= args.violence_confidence
        if nude or violent:
            # Cover both sides of a sample and pad for uncertain scene boundaries.
            yield ((index - 0.5) / fps - args.pad, (index + 0.5) / fps + args.pad)


def time_seconds(value, label, minimum, maximum):
    if isinstance(value, str):
        match = re.fullmatch(r"(?:(\d+):)?(\d+):([0-5]\d(?:\.\d+)?)", value)
        if not match or (match[1] is not None and int(match[2]) >= 60):
            raise ValueError(f"{label} must be seconds or MM:SS[.fff] or HH:MM:SS[.fff]")
        value = (int(match[1] or 0) * 60 + int(match[2])) * 60 + float(match[3])
    return number(value, label, minimum, maximum)


def timecode_ranges(document, media, args):
    duration = time_seconds(document["duration"], "timecode duration", 0.001, math.inf)
    if abs(duration - media.duration) > 0.5:
        raise ValueError(f"Timecode duration {duration:g}s differs from video {media.duration:g}s")
    scenes = document["scenes"]
    if not isinstance(scenes, list):
        raise ValueError("The timecode file must contain a scenes array")
    for scene in scenes:
        category = scene["category"]
        if category not in ("nudity", "violence"):
            raise ValueError(f"Unsupported scene category: {category}")
        levels, threshold = ((NUDITY_LEVELS, args.nudity) if category == "nudity"
                             else (VIOLENCE_LEVELS, args.violence))
        severity = scene["severity"]
        if severity not in levels:
            raise ValueError(f"Unsupported {category} severity: {severity}")
        start = time_seconds(scene["start"], "scene start", 0, min(duration, media.duration))
        end = time_seconds(scene["end"], "scene end", start, duration)
        if end <= start:
            raise ValueError("Scene end must be after its start")
        if severity in accepted_levels(levels, threshold):
            yield start, end


def merge_ranges(ranges, duration):
    merged = []
    for start, end in sorted(ranges):
        start, end = max(0, start), min(duration, end)
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def keep_ranges(ranges, duration):
    cursor = 0
    for start, end in ranges:
        if cursor < start:
            yield cursor, start
        cursor = end
    if cursor < duration:
        yield cursor, duration


def range_condition(ranges):
    return "+".join(f"gte(t,{start:.9f})*lt(t,{end:.9f})" for start, end in ranges)


def make_cut_graph(streams, ranges, keeps, duration):
    # Retain each frame's sub-frame offset instead of letting a concat filter
    # estimate each video segment's duration and add rounding error at every cut.
    removed = "+".join(f"gte(PTS*TB,{end:.9f})*{end - start:.9f}" for start, end in ranges)
    parts = [f"[0:{streams[0]['index']}]select='not({range_condition(ranges)})',setpts='PTS-({removed})/TB'[out0]"]
    for track, stream in enumerate(streams[1:], 1):
        # Normalize delayed audio to the video timeline before trimming by sample.
        audio = f"[0:{stream['index']}]aresample=async=1:first_pts=0,apad=whole_dur={duration:.9f}"
        if len(keeps) == 1:
            start, end = keeps[0]
            parts.append(f"{audio},atrim=start={start:.9f}:end={end:.9f},asetpts=PTS-STARTPTS[out{track}]")
            continue
        inputs = "".join(f"[source{part}_{track}]" for part in range(len(keeps)))
        parts.append(f"{audio},asplit={len(keeps)}{inputs}")
        outputs = []
        for part, (start, end) in enumerate(keeps):
            segment = f"[part{part}_{track}]"
            parts.append(f"[source{part}_{track}]atrim=start={start:.9f}:end={end:.9f},asetpts=PTS-STARTPTS{segment}")
            outputs.append(segment)
        parts.append(f"{''.join(outputs)}concat=n={len(keeps)}:v=0:a=1[out{track}]")
    return ";\n".join(parts)


def stream_metadata(stream, output_index):
    source_index = stream["index"]
    tags = {name.lower(): value for name, value in stream.get("tags", {}).items()}
    flags = "+".join(key for key, value in stream["disposition"].items() if value) or "0"
    options = [f"-map_metadata:s:{output_index}", f"0:s:{source_index}", f"-disposition:{output_index}", flags]
    # Keep CleanVid's displayed track names when MP4 handler metadata becomes MKV title.
    if stream["codec_type"] == "audio" and "title" not in tags and tags.get("handler_name"):
        options += [f"-metadata:s:{output_index}", f"title={tags['handler_name']}"]
    return options


def render(video, media, output, ranges, args):
    if output.suffix.lower() != video.suffix.lower():
        raise ValueError("Use the source container extension for the output")
    if output.exists():
        raise ValueError(f"Output already exists: {output}")
    if ranges and (media.video.get("color_transfer") in ("smpte2084", "arib-std-b67")
                   or any("DOVI" in side.get("side_data_type", "")
                          for side in media.video.get("side_data_list", []))):
        raise ValueError("HDR/Dolby Vision rendering is unsupported; the scan and preview remain available")
    encoder = ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]
    with tempfile.TemporaryDirectory(prefix=".cleanvid-", dir=output.parent) as temp:
        staged = Path(temp) / output.name
        if not ranges:
            shutil.copyfile(video, staged)
            publish(staged, output)
            return

        script = Path(temp) / "edit.txt"
        command = FFMPEG + ["-protocol_whitelist", "file,pipe", "-i", str(video)]
        if args.mode == "black":
            condition = range_condition(ranges)
            script.write_text(f"drawbox=color=black:t=fill:enable='{condition}'", encoding="ascii")
            video_tracks = [stream["index"] for stream in media.streams if stream["codec_type"] == "video"]
            index = video_tracks.index(media.video["index"])
            selected_encoder = [f"-c:v:{index}", *encoder[1:]]
            command += ["-map", "0", "-map_chapters", "0", "-c", "copy",
                        f"-filter_script:v:{index}", str(script), *selected_encoder,
                        "-vsync", "0", f"-enc_time_base:v:{index}", "-1"]
            expected_streams = media.streams
            expected_duration = media.duration
        else:
            audio = [stream for stream in media.streams if stream["codec_type"] == "audio"]
            expected_streams = [media.video, *audio]
            if (len(expected_streams) != len(media.streams) or media.chapters) and not args.drop_timed_metadata:
                raise ValueError("Cut mode requires --drop-timed-metadata for files with subtitles, chapters or extra streams")
            keeps = list(keep_ranges(ranges, media.duration))
            if not keeps:
                raise ValueError("Selected edits would remove the entire video")
            expected_duration = sum(end - start for start, end in keeps)
            script.write_text(make_cut_graph(expected_streams, ranges, keeps, media.duration), encoding="ascii")
            command += ["-filter_complex_script", str(script), "-map_metadata", "0", "-map_chapters", "-1"]
            for track, stream in enumerate(expected_streams):
                command += ["-map", f"[out{track}]", *stream_metadata(stream, track)]
            command += [*encoder, "-c:a", "aac", "-b:a", "320k", "-vsync", "vfr", "-enc_time_base:v", "-1"]
        subprocess.run(command + ["-avoid_negative_ts", "disabled", "-n", str(staged)], check=True)
        result = probe(staged)
        if abs(result.duration - expected_duration) > 0.35:
            raise ValueError(f"Output duration {result.duration:g}s differs from expected {expected_duration:g}s")
        if sorted(s["codec_type"] for s in result.streams) != sorted(s["codec_type"] for s in expected_streams):
            raise ValueError("Unexpected output stream count or types")
        if args.mode == "black" and len(result.chapters) != len(media.chapters):
            raise ValueError("Output chapter count changed")
        expected_audio = [s for s in expected_streams if s["codec_type"] == "audio"]
        actual_audio = [s for s in result.streams if s["codec_type"] == "audio"]
        for original, rendered in zip(expected_audio, actual_audio):
            if (original["channels"] != rendered["channels"]
                or original["disposition"]["default"] != rendered["disposition"]["default"]):
                raise ValueError("Output audio channels or default audio track changed")
        publish(staged, output)


def read_json(path):
    document = json.loads(local_path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(document, dict):
        raise ValueError("Expected a JSON object")
    return document


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scan and edit nudity and violence locally. Uses zero Google minutes.")
    commands = parser.add_subparsers(dest="command", required=True)
    scanner = commands.add_parser("scan", help="Save both kinds of frame scores for later review")
    scanner.add_argument("video", type=Path)
    scanner.add_argument("--report", required=True, type=Path)
    scanner.add_argument("--fps", type=float, default=2, help="Samples per second, default 2")
    scanner.add_argument("--violence-model", type=Path, default=Path("image-safety-classifier-xs.onnx"))
    scanner.add_argument("--no-violence", action="store_true", help="Scan nudity only")
    renderer = commands.add_parser("render", help="Preview or apply selected edits from a scan or timecodes")
    renderer.add_argument("video", type=Path)
    renderer.add_argument("--scan-report", type=Path)
    renderer.add_argument("--timecodes", type=Path)
    renderer.add_argument("--output", type=Path)
    renderer.add_argument("--preview", action="store_true")
    renderer.add_argument("--mode", choices=("black", "cut"), default="black")
    renderer.add_argument("--nudity", choices=("off", *NUDITY_LEVELS), default="exposed")
    renderer.add_argument("--violence", choices=("off", *VIOLENCE_LEVELS), default="graphic",
                          help="Minimum timecode severity; automatic detection covers visible gore")
    renderer.add_argument("--nudity-confidence", type=float, default=0.55)
    renderer.add_argument("--violence-confidence", type=float, default=0.65)
    renderer.add_argument("--pad", type=float, default=0.5, help="Seconds of padding per side for automated hits")
    renderer.add_argument("--drop-timed-metadata", action="store_true",
                          help="Allow cut mode to omit subtitles, chapters and extra non-A/V streams")

    args = parser.parse_args(argv)
    try:
        video = local_path(args.video)
        media = probe(video)
        if args.command == "scan":
            if args.report.exists():
                raise ValueError(f"Report already exists: {args.report}")
            fps = number(args.fps, "fps", 0.25, 30)
            model = None if args.no_violence else args.violence_model
            source_digest = digest(video)
            frames = scan(video, media, fps, model)
            if source_digest != digest(video):
                raise ValueError("The video changed during the scan")
            with tempfile.TemporaryDirectory(prefix=".cleanvid-", dir=args.report.parent) as temp:
                staged = Path(temp) / "scan.json"
                doc = {"version": SCAN_VERSION, "sha256": source_digest, "fps": fps,
                       "scan_violence": model is not None, "frames": frames}
                staged.write_text(json.dumps(doc, separators=(",", ":"), allow_nan=False), encoding="utf-8")
                publish(staged, args.report)
            print(f"Saved {len(frames)} local frame samples to {args.report}")
            return 0

        if not (args.scan_report or args.timecodes) or not (args.preview or args.output):
            parser.error("render requires a scan report or timecodes, and a preview or output path")
        number(args.nudity_confidence, "nudity confidence", 0, 1)
        number(args.violence_confidence, "violence confidence", 0, 1)
        number(args.pad, "padding", 0, math.inf)
        ranges = []
        if args.scan_report:
            ranges.extend(scan_ranges(read_json(args.scan_report), video, args))
        if args.timecodes:
            ranges.extend(timecode_ranges(read_json(args.timecodes), media, args))
        merged = merge_ranges(ranges, media.duration)
        if args.preview:
            print(json.dumps({"mode": args.mode, "ranges": merged}, indent=2))
        else:
            render(video, media, args.output, merged, args)
            print(f"Saved {args.output} with {len(merged)} edited ranges")
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"Media tool failed with status {exc.returncode}: {exc.stderr or exc.cmd[0]}", file=sys.stderr)
    except (ValueError, TypeError, OSError, KeyError, RuntimeError) as exc:
        print(f"Visual filtering failed: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
