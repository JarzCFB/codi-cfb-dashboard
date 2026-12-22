"""Shared date-window and immutable lock checks for primary and fallback workflows."""
import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")

def lock_window(now):
    local = now.astimezone(CENTRAL)
    # Explicit date-scoped Monday request; routine Tuesday/Saturday windows stay unchanged.
    if local.weekday() == 0 and os.environ.get("V3_MANUAL_EXTRA_LOCK_DATE") == local.date().isoformat():
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        return "monday_manual", start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    late = os.environ.get("V3_MANUAL_LATE_LOCK") == "1"
    recovery = late and local.weekday() in (2, 3, 4)
    if not recovery and (local.weekday() not in (1, 5) or (local.hour < 8 or (local.hour != 8 and not late))):
        raise ValueError("Locks may run only Tuesday or Saturday; scheduled locks require 8 AM Central")
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    if recovery:
        start -= timedelta(days=local.weekday() - 1)
    end = start + timedelta(days=4 if local.weekday() != 5 else 1)
    label = "weekday" if local.weekday() != 5 else "saturday"
    if recovery or (late and local.hour != 8):
        label += "_late_recovered"
    return (label,
            start.astimezone(timezone.utc), end.astimezone(timezone.utc))



def lock_candidates(now, root=Path("locks")):
    """Return all paths that already cover this lock window, including recovery days."""
    label, window_start, _ = lock_window(now)
    local = now.astimezone(CENTRAL)
    start_date = window_start.astimezone(CENTRAL).date()
    base = label.replace("_late_recovered", "")
    paths = [
        Path(root) / str(start_date.year) / f"{start_date.isoformat()}_{base}.csv",
        Path(root) / str(start_date.year) / f"{start_date.isoformat()}_{base}_late_recovered.csv",
        Path(root) / str(local.year) / f"{local.date().isoformat()}_{label}.csv",
    ]
    if label.startswith("weekday"):
        for i in range(1, 4):
            day = start_date + timedelta(days=i)
            paths.append(Path(root) / str(day.year) / f"{day.isoformat()}_weekday_late_recovered.csv")
    return list(dict.fromkeys(paths))


def verified_existing_lock(now, root=Path("locks")):
    """A frozen CSV must have a matching hash. Never replace an existing file."""
    for path in lock_candidates(now, root):
        if path.exists():
            checksum = path.with_suffix(".sha256")
            if not checksum.exists():
                raise RuntimeError(f"Existing lock has no checksum: {path}")
            fields = checksum.read_text(encoding="utf-8").split()
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if not fields or fields[0].lower() != actual:
                raise RuntimeError(f"Existing lock checksum mismatch: {path}")
            return path
    return None


def lock_needed(now, root=Path("locks")):
    try:
        lock_window(now)
    except ValueError:
        return False, "Outside Central lock window"
    path = verified_existing_lock(now, root)
    return (False, f"Verified existing lock: {path}") if path else (True, "Missing lock; fresh pregame capture required")


if __name__ == "__main__":
    needed, reason = lock_needed(datetime.now(timezone.utc))
    print(reason)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"needed={str(needed).lower()}\n")
