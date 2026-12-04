"""
CleanVid CLI - Pipeline Runner

This script provides command-line access to the 6-step pipeline.
"""

import sys
import argparse
from pathlib import Path

# Add root directory to sys.path
current_dir = Path(__file__).resolve().parent
root_dir = current_dir.parent
sys.path.append(str(root_dir))

from scripts.pipeline import create_pipeline_for_video, StepStatus


def main():
    parser = argparse.ArgumentParser(
        description="CleanVid Pipeline: Clean profanity from videos.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Analyze a video (show status, no execution)
  python run_pipeline.py --video_file "movie.mp4" --analyze
  
  # Run full pipeline unattended (includes any matching subtitle for a new mute list)
  python run_pipeline.py --video_file "movie.mp4" --yes
  
  # Force redo from Step 3 (transcription) onwards
  python run_pipeline.py --video_file "movie.mp4" --force_step 3
  
  # Explicitly re-audit subtitles and regenerate the mute list
  python run_pipeline.py --video_file "movie.mp4" --do_merge
  
  # Run only up to Step 5 (generate mute list, don't create video)
  python run_pipeline.py --video_file "movie.mp4" --stop_after 5
"""
    )
    
    # Input
    parser.add_argument("--video_file", required=True, help="Path to video file")
    parser.add_argument("--responses", default="./data/google_api", help="Response folder")
    
    # Overrides
    parser.add_argument("--subtitle_file", help="Override subtitle file path")
    parser.add_argument("--response_file", help="Override response file path")
    parser.add_argument("--require-subtitles", action="store_true", help="Fail rather than process a new mute list without a matching subtitle")
    parser.add_argument("--download-subtitles", action="store_true", help="Use configured OpenSubs CLI for a missing English subtitle")
    
    # Pipeline Control
    parser.add_argument("--force_step", type=int, choices=[1,2,3,4,5,6], 
                        help="Force redo from this step (cascades forward)")
    parser.add_argument("--stop_after", type=int, choices=[1,2,3,4,5,6],
                        help="Stop after this step")
    parser.add_argument("--do_merge", action="store_true",
                        help="Explicitly cross-check subtitles and regenerate later steps")
    parser.add_argument("--skip_merge", action="store_true", default=False,
                        help="Skip subtitle cross-check even when available")
    
    # Mode
    parser.add_argument("--yes", "-y", action="store_true", help="Run without interactive confirmation")
    parser.add_argument("--analyze", action="store_true",
                        help="Analyze only, don't execute")
    
    args = parser.parse_args()
    
    # Create pipeline
    video_path = Path(args.video_file)
    if not video_path.is_file():
        print(f"Error: Video file not found: {video_path}")
        sys.exit(1)
        
    print(f"Creating pipeline for: {video_path.name}")
    pipeline = create_pipeline_for_video(video_path, Path(args.responses))
    
    # Apply overrides
    for option in ("subtitle_file", "response_file"):
        value = getattr(args, option)
        if value and not Path(value).is_file():
            parser.error(f"--{option} does not exist: {value}")
    if args.subtitle_file:
        pipeline.context.subtitle_path = Path(args.subtitle_file)
    if args.response_file:
        pipeline.context.response_path = Path(args.response_file)
    if args.require_subtitles and args.skip_merge:
        parser.error("--require-subtitles cannot be used with --skip_merge")
    if args.download_subtitles and not pipeline.context.subtitle_path and not args.analyze:
        from scripts.subtitle_audit import download_subtitle
        try:
            download_subtitle(video_path)
            pipeline.context.subtitle_path, pipeline.context.subtitle_match_confidence = pipeline._find_subtitle_file()
        except Exception as exc:
            print(f"Subtitle acquisition failed: {type(exc).__name__}", file=sys.stderr)
            return 1
    if args.require_subtitles and not pipeline.context.subtitle_path:
        parser.error("No matching English subtitle; provide --subtitle_file or --download-subtitles")
    pipeline.detect_status()
        
    # Preserve saved lists by default; make an explicit review cascade.
    if args.do_merge and args.skip_merge:
        parser.error("--do_merge and --skip_merge are mutually exclusive")
    if args.force_step:
        pipeline.apply_force_cascade(args.force_step)
    if args.do_merge:
        pipeline.apply_force_cascade(4)
    elif args.skip_merge or not pipeline.context.subtitle_path:
        pipeline.steps[3].skip = True
    elif args.subtitle_file or args.download_subtitles or (args.force_step and args.force_step <= 4):
        # A fresh mute list gets the subtitle merge automatically. Existing
        # mute lists are not silently replaced or marked newly verified.
        if not pipeline._check_mute_list_exists() or (args.force_step and args.force_step <= 4):
            pipeline.steps[3].skip = False
    if args.require_subtitles and pipeline.steps[3].skip and not pipeline._check_merged():
        parser.error("Saved mute list has no matching subtitle audit; use subtitle_audit.py to review it without discarding existing intervals")
    # An explicit step-6 rebuild must never regenerate saved mute timestamps.
    
    # Apply stop
    if args.stop_after:
        pipeline.apply_stop_after(args.stop_after)
    
    # Show summary
    summary = pipeline.get_summary()
    
    print("\n=== Pipeline Analysis ===")
    print(f"Video: {video_path.name}")
    print(f"Audio tracks: {pipeline.context.audio_track_count}")
    if pipeline.context.audio_track_warning:
        print(f"⚠ WARNING: {pipeline.context.audio_track_warning}")
    print()
    
    print("Steps:")
    for step in pipeline.steps:
        status_char = "✓" if step.status == StepStatus.DONE else "○"
        force_mark = " [FORCE]" if step.force else ""
        skip_mark = " [SKIP]" if step.skip else ""
        print(f"  {step.number}. {status_char} {step.name}{force_mark}{skip_mark}")
    print()
    
    if summary['will_run']:
        print("Will Execute:")
        for num, name in summary['will_run']:
            print(f"  → Step {num}: {name}")
    else:
        print("Nothing to execute (all done or skipped).")
        
    if args.analyze:
        print("\n[Analyze mode - no execution]")
        return
        
    # Confirm and run
    print()
    if not args.yes and summary["will_run"]:
        try:
            response = input("Proceed? [y/N]: ")
        except EOFError:
            parser.error("noninteractive execution requires --yes")
        if response.strip().lower() != "y":
            print("Aborted.")
            return 1
        
    print("\n=== Running Pipeline ===")
    
    def callback(step):
        if step.status == StepStatus.RUNNING:
            print(f"  ⟳ Step {step.number}: {step.name}...")
        elif step.status == StepStatus.DONE:
            print(f"  ✓ Step {step.number}: Done")
        elif step.status == StepStatus.ERROR:
            print(f"  ✗ Step {step.number}: ERROR - {step.error_message}")
            
    pipeline.run(callback=callback)
    
    if any(step.status == StepStatus.ERROR for step in pipeline.steps):
        print("\n=== FAILED ===", file=sys.stderr)
        return 1
    print("\n=== Complete ===")
    if pipeline.context.clean_video_path.is_file():
        print(f"Output: {pipeline.context.clean_video_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
