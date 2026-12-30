"""Thread-safe local reservations for Google's monthly video scan allowance."""

from datetime import datetime, timezone
from contextlib import contextmanager
import math
from pathlib import Path
import sqlite3
import uuid

import Global_Config


def _database():
    path = Path(Global_Config.VIDEO_INTELLIGENCE_UTILIZATION_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.execute(
        """CREATE TABLE IF NOT EXISTS video_scans (
            reservation_id TEXT PRIMARY KEY,
            month TEXT NOT NULL,
            video_name TEXT NOT NULL,
            billed_minutes INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('reserved', 'submitted')),
            created_at TEXT NOT NULL
        )"""
    )
    return connection


@contextmanager
def _transaction():
    connection = _database()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _current_month():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def reserve(video_name, duration_seconds):
    """Atomically hold rounded-up minutes before uploading or submitting a scan."""
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError("Video duration must be a finite positive number")
    billed_minutes = math.ceil(duration_seconds / 60)
    month = _current_month()
    reservation_id = uuid.uuid4().hex
    limit = int(Global_Config.MAX_MONTHLY_VIDEO_INTELLIGENCE_MINUTES)
    if limit < 0:
        raise ValueError("Monthly Video Intelligence limit cannot be negative")

    with _transaction() as connection:
        connection.execute("BEGIN IMMEDIATE")
        used = connection.execute(
            "SELECT COALESCE(SUM(billed_minutes), 0) FROM video_scans WHERE month = ?",
            (month,),
        ).fetchone()[0]
        if used + billed_minutes > limit:
            raise ValueError(
                f"Google Video Intelligence monthly limit would be exceeded. "
                f"CleanVid has reserved or submitted {used} minutes this month, "
                f"this video requires {billed_minutes} rounded-up minutes, and "
                f"the configured limit is {limit}. No video scan was submitted."
            )
        connection.execute(
            """INSERT INTO video_scans
               (reservation_id, month, video_name, billed_minutes, status, created_at)
               VALUES (?, ?, ?, ?, 'reserved', ?)""",
            (reservation_id, month, Path(video_name).name, billed_minutes,
             datetime.now(timezone.utc).isoformat()),
        )
    return reservation_id, billed_minutes


def mark_submitted(reservation_id):
    """Keep a reservation permanently after Google accepts an annotation request."""
    with _transaction() as connection:
        result = connection.execute(
            "UPDATE video_scans SET status = 'submitted' WHERE reservation_id = ? AND status = 'reserved'",
            (reservation_id,),
        )
        if result.rowcount != 1:
            raise ValueError("Video scan reservation could not be finalized")


def release(reservation_id):
    """Release a reservation when upload fails before a Google request is attempted."""
    with _transaction() as connection:
        connection.execute(
            "DELETE FROM video_scans WHERE reservation_id = ? AND status = 'reserved'",
            (reservation_id,),
        )


def monthly_usage():
    """Return this month's conservatively rounded video scan minutes and cap."""
    with _transaction() as connection:
        used = connection.execute(
            "SELECT COALESCE(SUM(billed_minutes), 0) FROM video_scans WHERE month = ?",
            (_current_month(),),
        ).fetchone()[0]
    return used, int(Global_Config.MAX_MONTHLY_VIDEO_INTELLIGENCE_MINUTES)
