from datetime import date

import pandas as pd

from ml.calendar import build_calendar, synthetic_calendar
from ml.features import calendar_features


def test_synthetic_calendar_has_one_row_per_day_numbered_from_one() -> None:
    cal = synthetic_calendar(date(2026, 3, 1), 5)
    assert list(cal["d"]) == ["d_1", "d_2", "d_3", "d_4", "d_5"]
    assert cal["date"].iloc[0] == pd.Timestamp("2026-03-01")
    assert cal["date"].iloc[-1] == pd.Timestamp("2026-03-05")
    assert (cal[["snap_CA", "snap_TX", "snap_WI"]] == 0).all().all()


def test_synthetic_calendar_marks_fixed_date_holidays() -> None:
    cal = synthetic_calendar(date(2026, 12, 23), 4).set_index("d")
    assert pd.isna(cal.loc["d_1", "event_type_1"])
    assert cal.loc["d_2", "event_type_1"] == "Religious"  # Christmas Eve
    assert cal.loc["d_3", "event_type_1"] == "National"  # Christmas


def test_build_calendar_without_a_file_is_the_synthetic_calendar(tmp_path) -> None:
    built = build_calendar(date(2026, 1, 1), 10, tmp_path / "missing.parquet")
    pd.testing.assert_frame_equal(built, synthetic_calendar(date(2026, 1, 1), 10))


def test_build_calendar_prefers_the_files_values_where_it_has_them(tmp_path) -> None:
    m5 = pd.DataFrame(
        {
            "d": ["d_1", "d_2"],
            "date": pd.to_datetime(["2016-06-18", "2016-06-19"]),
            "event_type_1": [None, "Sporting"],
            "snap_CA": [1, 0],
            "snap_TX": [0, 1],
            "snap_WI": [1, 1],
        }
    )
    path = tmp_path / "calendar.parquet"
    m5.to_parquet(path)

    # Starts inside the file's range and runs past its end.
    built = build_calendar(date(2016, 6, 18), 4, path).set_index("d")
    assert built.loc["d_1", "snap_CA"] == 1
    assert built.loc["d_2", "event_type_1"] == "Sporting"
    assert built.loc["d_2", "snap_TX"] == 1
    # Past the file's end: built from the date alone.
    assert built.loc["d_3", "snap_CA"] == 0
    assert built.loc["d_4", "date"] == pd.Timestamp("2016-06-21")


def test_event_codes_do_not_depend_on_which_events_are_in_range() -> None:
    # A model trained on one window and asked about another must see the
    # same code for the same kind of event.
    only_christmas = calendar_features(synthetic_calendar(date(2026, 12, 25), 1))
    only_halloween = calendar_features(synthetic_calendar(date(2026, 10, 31), 1))
    national = calendar_features(synthetic_calendar(date(2026, 7, 4), 1))
    assert only_christmas.loc[1, "event"] == national.loc[1, "event"]
    assert only_halloween.loc[1, "event"] != only_christmas.loc[1, "event"]
