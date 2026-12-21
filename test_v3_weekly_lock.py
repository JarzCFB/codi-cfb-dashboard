import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from v3_weekly_lock import asof_rows, lock_window, save_lock

TUES = datetime(2026, 11, 17, 14, 0, tzinfo=timezone.utc)
SAT = datetime(2026, 11, 14, 14, 0, tzinfo=timezone.utc)


class WeeklyLockTests(unittest.TestCase):
    def test_central_schedule(self):
        self.assertEqual(lock_window(TUES)[0], "weekday")
        self.assertEqual(lock_window(SAT)[0], "saturday")
        with self.assertRaises(ValueError):
            lock_window(datetime(2026, 11, 17, 13, 0, tzinfo=timezone.utc))

    def test_every_game_including_missing_quotes(self):
        games = [{"id": 1, "startDate": "2026-11-18T01:00:00Z",
                  "homeTeam": "Toledo", "awayTeam": "Akron", "seasonType": "regular"},
                 {"id": 2, "startDate": "2026-11-19T01:00:00Z",
                  "homeTeam": "Ohio", "awayTeam": "Miami (OH)", "seasonType": "regular"},
                 {"id": 3, "startDate": "2026-11-21T18:00:00Z",
                  "homeTeam": "Nebraska", "awayTeam": "Iowa", "seasonType": "regular"}]
        rows = asof_rows(TUES, games, [], {})
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["decision"] == "PASS" for r in rows))
        self.assertTrue(all(r["reason"] == "no_live_spread_quote" for r in rows))

    def test_early_game_is_evaluated(self):
        games = [{"id": 42, "startDate": "2026-11-17T18:00:00Z",
                  "homeTeam": "Toledo", "awayTeam": "Akron", "seasonType": "regular"}]
        rows = asof_rows(TUES, games, [], {})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "PASS")
        self.assertEqual(rows[0]["reason"], "no_live_spread_quote")

    def test_stale_quote_fails_closed(self):
        games = [{"id": 43, "startDate": "2026-11-18T01:00:00Z",
                  "homeTeam": "Toledo", "awayTeam": "Akron", "seasonType": "regular"}]
        quote = {"home_team": "Toledo", "away_team": "Akron",
                 "selection": "Toledo", "spread": -2.5, "american_odds": -110,
                 "projected_home_margin": 15, "kickoff_utc": "2026-11-18T01:00:00Z",
                 "captured_at_utc": "2026-11-17T13:00:00Z",
                 "market_last_update_utc": "2026-11-17T13:00:00Z",
                 "bookmaker_last_update_utc": "2026-11-17T13:00:00Z"}
        with patch("v3_weekly_lock.projected_margin", return_value=15):
            rows = asof_rows(TUES, games, [quote], {})
        self.assertEqual(rows[0]["decision"], "PASS")
        self.assertEqual(rows[0]["reason"], "missing_model_or_eligible_quote")

    def test_wrong_kickoff_quote_is_rejected(self):
        games = [{"id": 44, "startDate": "2026-11-18T01:00:00Z",
                  "homeTeam": "Toledo", "awayTeam": "Akron", "seasonType": "regular"}]
        quote = {"home_team": "Toledo", "away_team": "Akron",
                 "kickoff_utc": "2026-11-19T01:00:00Z", "selection": "Toledo",
                 "spread": -2.5, "american_odds": -110,
                 "projected_home_margin": 15, "captured_at_utc": "2026-11-17T14:00:00Z",
                 "market_last_update_utc": "2026-11-17T14:00:00Z",
                 "bookmaker_last_update_utc": "2026-11-17T14:00:00Z"}
        rows = asof_rows(TUES, games, [quote], {})
        self.assertEqual(rows[0]["decision"], "PASS")
        self.assertEqual(rows[0]["reason"], "no_live_spread_quote")

    def test_postseason_midweek_recovery(self):
        now = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
        games = [{"id": 99, "startDate": "2026-12-05T01:00:00Z",
                  "homeTeam": "Toledo", "awayTeam": "Akron", "seasonType": "postseason"}]
        with patch.dict("os.environ", {"V3_MANUAL_LATE_LOCK": "1"}):
            self.assertEqual(lock_window(now)[0], "weekday_late_recovered")
            rows = asof_rows(now, games, [], {})
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["locked_at_utc"], "2026-12-02T14:00:00Z")

    def test_date_scoped_monday_manual_lock(self):
        now = datetime(2026, 12, 21, 15, 30, tzinfo=timezone.utc)
        games = [
            {"id": 90, "startDate": "2026-12-21T15:00:00Z", "homeTeam": "Toledo", "awayTeam": "Akron"},
            {"id": 91, "startDate": "2026-12-21T16:00:00Z", "homeTeam": "Toledo", "awayTeam": "Akron"},
            {"id": 92, "startDate": "2026-12-22T16:00:00Z", "homeTeam": "Ohio", "awayTeam": "Miami (OH)"},
        ]
        with patch.dict("os.environ", {"V3_MANUAL_EXTRA_LOCK_DATE": "2026-12-20", "V3_MANUAL_LATE_LOCK": "1"}):
            with self.assertRaises(ValueError):
                lock_window(now)
        with patch.dict("os.environ", {"V3_MANUAL_EXTRA_LOCK_DATE": "2026-12-21"}):
            self.assertEqual(lock_window(now)[0], "monday_manual")
            rows = asof_rows(now, games, [], {})
            self.assertEqual([r["game_id"] for r in rows], ["91"])
            self.assertEqual(rows[0]["locked_at_utc"], "2026-12-21T15:30:00Z")
            with tempfile.TemporaryDirectory() as d:
                target, digest = save_lock(now, rows, root=Path(d))
                self.assertEqual(target.name, "2026-12-21_monday_manual.csv")
                self.assertEqual(len(digest), 64)
                with self.assertRaises(FileExistsError):
                    save_lock(now, rows, root=Path(d))

    def test_append_only_lock(self):
        rows = [dict(game_id="1", kickoff_utc="2026-11-18T01:00:00Z",
                     decision="PASS")]
        with tempfile.TemporaryDirectory() as d:
            target, digest = save_lock(TUES, rows, root=Path(d))
            self.assertTrue(target.exists())
            self.assertEqual(len(digest), 64)
            with self.assertRaises(FileExistsError):
                save_lock(TUES, rows, root=Path(d))


if __name__ == "__main__":
    unittest.main()
