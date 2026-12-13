"""Calendar for any date range, with or without the M5 calendar file.

The nightly job and the explain endpoint used to read
data/processed/calendar.parquet directly. That file comes from the M5
download, is gitignored, and is not in the API image, so in production
both failed. Even with the file present, it only covers 2011-01-29 to
2016-06-19, so a shop selling today could never be forecast.

build_calendar() always returns a calendar in M5's own column layout for
exactly the requested days. Where the M5 file exists and covers a date, its
real event and SNAP values are used; any other date gets its day of week
and month from the date itself, a handful of fixed-date holidays as events,
and no SNAP days (SNAP is a US benefit schedule that only M5 records).
"""

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

# (month, day) -> M5 event type, for holidays that fall on the same date
# every year. Moving holidays (Easter, Thanksgiving, ...) are left out
# rather than approximated.
FIXED_DATE_EVENTS: dict[tuple[int, int], str] = {
    (1, 1): "National",  # New Year's Day
    (2, 14): "Cultural",  # Valentine's Day
    (7, 4): "National",  # Independence Day
    (10, 31): "Cultural",  # Halloween
    (12, 24): "Religious",  # Christmas Eve
    (12, 25): "National",  # Christmas
    (12, 31): "National",  # New Year's Eve
}

CALENDAR_COLUMNS = ["event_type_1", "snap_CA", "snap_TX", "snap_WI"]


def synthetic_calendar(first_day: date, n_days: int) -> pd.DataFrame:
    """M5-shaped calendar for n_days starting at first_day, built from dates alone."""
    if n_days < 1:
        raise ValueError("n_days must be at least 1")
    dates = [first_day + timedelta(days=i) for i in range(n_days)]
    return pd.DataFrame(
        {
            "d": [f"d_{i + 1}" for i in range(n_days)],
            "date": pd.to_datetime(dates),
            "event_type_1": [FIXED_DATE_EVENTS.get((d.month, d.day)) for d in dates],
            "snap_CA": 0,
            "snap_TX": 0,
            "snap_WI": 0,
        }
    )


def build_calendar(first_day: date, n_days: int, calendar_path: Path | None = None) -> pd.DataFrame:
    """Calendar rows d_1..d_n for first_day onwards.

    Real M5 values replace the synthetic ones on every date the file covers,
    so the M5 backtest path behaves exactly as before.
    """
    cal = synthetic_calendar(first_day, n_days)
    if calendar_path is None or not Path(calendar_path).exists():
        return cal

    m5 = pd.read_parquet(calendar_path)
    m5 = m5.assign(date=pd.to_datetime(m5["date"]))[["date", *CALENDAR_COLUMNS]]
    merged = cal.merge(m5, on="date", how="left", suffixes=("", "_m5"))
    covered = merged["snap_CA_m5"].notna()
    for column in CALENDAR_COLUMNS:
        merged.loc[covered, column] = merged.loc[covered, f"{column}_m5"]
    merged = merged.drop(columns=[f"{column}_m5" for column in CALENDAR_COLUMNS])
    for column in ("snap_CA", "snap_TX", "snap_WI"):
        merged[column] = merged[column].astype(int)
    return merged
