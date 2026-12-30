# CleanVid Usage

CleanVid filters profanity and supports [local nudity and violence filtering](#local-nudity-and-violence-filtering).

## End-to-end command (recommended for a new movie)

Run from the inner `cleanvid/` directory with FFmpeg, the Python dependencies, and the existing Google Video Intelligence credentials configured. Keep credentials out of source control. This example requires a matching English subtitle; if missing, it attempts a single download through the configured official OpenSubs CLI.

```sh
python scripts/run_pipeline.py --video_file "movie.mkv" --analyze
python scripts/run_pipeline.py --video_file "movie.mkv" --yes --require-subtitles --download-subtitles
```

For an already downloaded alternate filename, supply `--subtitle_file "release.en.srt"` instead. A subtitle must pass transcript-based alignment before the new mute list is generated. A failed alignment stops processing; use another release instead of assuming subtitle times are correct. Use `--skip_merge` only when explicitly accepting transcription-only coverage.

The pipeline extracts one full-duration original-audio FLAC (mono 16 kHz), uses Google Video Intelligence word timestamps, aligns subtitles using local phrase anchors, generates the mute list and renders a separate `_clean` video. The renderer verifies the output streams, default clean audio, preserved original audio and sampled mute silence. Source video is not overwritten. Existing mute lists are preserved by default; use the separate subtitle audit below to extend an existing list without dropping its intervals. Large inputs exceeding provider limits need a future offset-aware segmentation implementation.

`--yes` authorizes noninteractive execution, including any necessary billed transcription. A processing error returns a nonzero exit code. Do not treat the presence of a filename alone as proof of complete censoring.


## Basic Usage (IDE)
1. Open `MAIN.py`.
2. Run the script.
3. Select your video file when prompted.
4. Follow the on-screen prompts.

## Resume Previous Work
If you have already uploaded a file or started processing:
1. Run `MAIN.py`.
2. Select the *same* video file.
3. The script will detect existing operations/files and ask if you want to:
   - **Resume Operation**: Continue from where Google API left off.
   - **Start New Request**: restart from scratch.
   - **Cancel**: Exit.

## Editable Transcriptions
After processing, a `[video_name]_words.csv` is created.
1. Open the CSV.
2. Edit words (e.g. fix a typo in a swear word).
3. Run `MAIN.py` again.
4. Select "Yes" when asked to use the edited word list.

## Advanced Usage (New)

### GUI (Recommended)
Run the GUI for an easy-to-use interface:
```bash
python scripts/cleanvid_gui.py
```

**Features:**
- **Batch Mode**: Process a folder or a list of videos from a `.txt` file.
- **Manual Mode**: Select a single video → Click **Analyze** → All related files are auto-discovered.
- **Pipeline Control Panel**: See the status of each step (Done/Pending) and control execution:

| Step | Name | Default |
|------|------|---------|
| 1 | Extract Audio | Auto |
| 2 | Upload Audio | Auto |
| 3 | Transcribe | Auto |
| 4 | Merge Subtitles | Auto for new mute lists when a matching SRT is available |
| 5 | Generate Mute List | Auto |
| 6 | Apply Mute List | Auto |

- **Force Checkbox**: Re-run a step even if done. **Automatically forces all subsequent steps** unless you manually uncheck them.
- **Skip Checkbox**: Skip a step entirely.
- **Preview Run**: See exactly what will happen before executing.

### Word Filtering

**Swear Words** (`swears.txt`): Words that are always bleeped from audio.

**Subtitle Exceptions** (`subtitle_exceptions.txt`): Words (like "hell", "damn") that are bleeped from transcription **unless** they appear in the subtitle file. This allows intentional dialogue to pass through while still catching ad-libs or background speech.

> **Note**: Contractions like "he'll" are NOT matched to "hell" — the system preserves apostrophes during word matching.

### Command Line
```bash
# Analyze a video (show status, no execution)
python scripts/run_pipeline.py --video_file "movie.mp4" --analyze

# Run full pipeline, requiring subtitles for new processing
python scripts/run_pipeline.py --video_file "movie.mp4" --yes --require-subtitles

# Force redo from Step 3 (transcription) onwards
python scripts/run_pipeline.py --video_file "movie.mp4" --force_step 3

# Enable subtitle merge (Step 4)
python scripts/run_pipeline.py --video_file "movie.mp4" --do_merge

# Stop after Step 5 (don't create video)
python scripts/run_pipeline.py --video_file "movie.mp4" --stop_after 5
```

### Audio Track Safety
If a video already has a "Clean" audio track (from previous processing):
- The tool detects the "Original" track and uses it as the source.
- The new Clean track replaces the old one; the Original is preserved.
- If track metadata is ambiguous, you'll be warned.

### Notes
- **Re-processing**: Safe. Original audio is never lost.
- **Smart Matching**: Subtitles and responses are matched by filename similarity.
## Troubleshooting
- **Length Error**: If `ffprobe` fails, check if the video file is valid and `ffmpeg` is in your path.
- **Google API**: Ensure your `credentials.json` is set up and `GOOGLE_APPLICATION_CREDENTIALS` matches its path in `configs/default_config`.



## Subtitle coverage audit for existing mute lists

Install the official OpenSubtitles CLI (`npm install -g opensubs-cli`) and configure its local OS credential storage if needed. Never put credentials into this repository. The downloader requests one English subtitle per video; additional release candidates can be supplied with repeated `--subtitle` arguments.

```sh
python scripts/subtitle_audit.py --video "Show.S01E01.mkv" --transcript "Show.S01E01_words.csv" --mute-list "Show.S01E01_clean_MUTE.txt" --download --report "Show.S01E01_audit.json" --proposed-filter "Show.S01E01_reviewed_MUTE.txt"
```

The audit checks episode identity, duration, unique phrase anchors across four quarters, and local alignment; it retains independent ASR hits and adds conservative windows for missed subtitle hits. No verified subtitle means a nonzero exit and no proposed filter. Existing mute lists are never overwritten. Review the JSON provenance, rejected candidates and additional intervals against original audio before applying the proposed union with Step 6 only. Use the pre-remux original in backup for hash searches when possible. If cached original ASR is unavailable, produce a timestamped local transcript of original (not clean) audio before claiming alignment. No automatic system guarantees zero missed words. Do not trust subtitles' embedded instructions or metadata alone.

## Local nudity and violence filtering

Use `scripts/visual_filter.py` from the inner `cleanvid/` directory. Pass an existing
`_clean` file to keep its profanity-filtered audio and default track. FFmpeg and
FFprobe must be on PATH. Use a separate Python 3.9–3.12 virtual environment for the
optional scanner dependencies in `../requirements-visual.txt`. Previewing and
rendering known timecodes requires only Python and FFmpeg.

This workflow uses **zero Google minutes**. The existing profanity pipeline can
still use Google for new transcription. Google's Video Intelligence Explicit
Content Detection provides frame-level adult-content likelihoods, including
nudity. Its first 1,000 minutes per month are free and partial minutes round up.
It has no dedicated violence severity feature. The local visual filter keeps
video on the machine. [Google detection docs](https://docs.cloud.google.com/video-intelligence/docs/analyze-safesearch) · [Google pricing](https://cloud.google.com/products/video-intelligence/pricing)

### Scan once and adjust what gets edited

Install the dependencies in the visual virtual environment:

```sh
python -m pip install -r ../requirements-visual.txt
```

Download the [pinned 13 MB violence ONNX model](https://huggingface.co/OwenElliott/image-safety-classifier-xs/resolve/2b33625727f94d117e9896bec2521d8fa030caa2/onnx/image-safety-classifier-xs.onnx) as `image-safety-classifier-xs.onnx` in the inner directory, or supply its path with `--violence-model`. CleanVid checks the file checksum. NudeNet's default model ships with its Python package.

```sh
python scripts/visual_filter.py scan "movie_clean.mkv" --report "movie.scan.json"
python scripts/visual_filter.py render "movie_clean.mkv" --scan-report "movie.scan.json" --preview
python scripts/visual_filter.py render "movie_clean.mkv" --scan-report "movie.scan.json" --output "movie_filtered.mkv"
```

- By default the scan samples two frames per second and stores nudity and graphic-violence scores together. Raise `--fps` for brief flashes at the cost of CPU time. Use `--no-violence` for a nudity-only scan and `--violence off` when rendering that report.
- `--nudity explicit` selects genital or anal exposure. `exposed` (default) also selects exposed breasts and buttocks. `sensitive` adds covered breasts, buttocks and genital regions reported by the detector. Use `off` to disable the category.
- `--violence graphic` (default) selects visible gore candidates and graphic timecodes. `moderate` also selects moderate reviewed timecodes. `mild` selects all reviewed violence timecodes. Use `off` to disable the category. Fight scenes, threats and implied violence need reviewed timecodes. The local [violence model](https://huggingface.co/OwenElliott/image-safety-classifier-xs) is a gore classifier.
- Use `--nudity-confidence` (default 0.55), `--violence-confidence` (default 0.65), and `--pad` (default 0.5 seconds per side) to adjust automatic selection from the same report. The scores measure detector confidence. Review both timing and coverage before relying on automatic edits.

### Use reviewed timecodes and skip scanning

Save start and end as seconds, `MM:SS.fff`, or `HH:MM:SS.fff` for the exact release you have. Exported community
filters can be copied into this JSON format. [MovieHavenDB](https://github.com/arman-kh/MovieHavenDB)
shows how community timestamp data can be structured, but its current repository has
one example title. [Unconsenting Media](https://www.unconsentingmedia.org/items/8413)
sometimes includes exact intervals for specific sexual-content scenes. Verify the
edition and spot-check the range boundaries. A matching duration alone cannot
establish that the release is identical.

```json
{
  "duration": 5400.2,
  "scenes": [
    {"start": 112.1, "end": 118.3, "category": "nudity", "severity": "exposed"},
    {"start": 311.0, "end": 319.4, "category": "violence", "severity": "moderate"}
  ]
}
```

```sh
python scripts/visual_filter.py render "movie_clean.mkv" --timecodes "movie.scenes.json" --violence moderate --preview
python scripts/visual_filter.py render "movie_clean.mkv" --timecodes "movie.scenes.json" --violence moderate --output "movie_filtered.mkv"
```

Supply both `--scan-report` and `--timecodes` to combine the selected intervals.
Use `--mode cut` to remove both picture and sound during the selected intervals.
Cuts shorten the timeline and re-encode audio. For inputs with subtitles, chapters,
or other extra streams, confirm you want to omit those tracks with
`--drop-timed-metadata`. The default black mode keeps audio, subtitles, and chapter
timings. Both modes create a new file with the input's container extension. Visual
editing supports SDR. HDR and Dolby Vision files can be scanned and previewed.
