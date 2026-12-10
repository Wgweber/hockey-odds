"""Save every matchup's odds at the start or end of the day.

Run by GitHub Actions twice a day (see .github/workflows/snapshots.yml):

    python snapshot.py start    # about 10 AM Eastern, before any games
    python snapshot.py end      # about 2:30 AM Eastern, after the late games

GitHub runs each job at two clock times so it lands on the right Eastern
hour in both standard and daylight time. The script skips a run that is too
early or that's already been saved. Add --force to run regardless.
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta

from config import LEAGUE_ID
from odds import engine, espn, history
from odds.timeutil import now_et

START_EARLIEST_HOUR = 10   # Eastern
END_EARLIEST_HOUR = 2      # Eastern, the night after


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["start", "end"])
    ap.add_argument("--force", action="store_true", help="ignore the time-of-day and already-saved checks")
    ap.add_argument("--sims", type=int, default=engine.DEFAULT_SIMS)
    args = ap.parse_args()

    now = now_et()
    if args.kind == "start":
        day = now.date()
        too_early = now.hour < START_EARLIEST_HOUR
    else:
        day = (now - timedelta(hours=8)).date()   # 2:30 AM closes out yesterday
        too_early = now.hour < END_EARLIEST_HOUR or now.hour >= 12
    hist = history.load()
    if not args.force:
        if too_early:
            print(f"Skipping: {now:%H:%M} ET is outside the {args.kind}-of-day window.")
            return 0
        season_guess = hist.get("snapshots", [{}])[-1].get("season") if hist.get("snapshots") else None
        if season_guess and history.has_snapshot(hist, season_guess, args.kind, day.isoformat()):
            print(f"Skipping: the {args.kind}-of-day odds for {day} are already saved.")
            return 0

    try:
        state = engine.build_state(engine.fetch_raw(LEAGUE_ID))
    except espn.LeagueNotPublic as exc:
        print(f"ERROR: {exc}")
        return 1

    target_sp = state.cal.sp_of(day)
    if args.kind == "end" and state.prev_days and target_sp in state.prev_days:
        # ESPN has already moved on to the next matchup: that week is over.
        results = [engine.final_result(state, m) for m in state.prev_matchups if m.away is not None]
        week = engine.week_info(state, previous=True)
        period = state.mp - 1
    else:
        results = engine.run_all(state, n=args.sims)
        week = engine.week_info(state)
        period = state.mp

    snap = {"season": state.season, "kind": args.kind, "date": day.isoformat(),
            "taken_at": now.isoformat(timespec="seconds"), "period": period, "week": week,
            "league_name": state.name,
            "matchups": [history.trim_result(r) for r in results]}
    hist["league_id"] = LEAGUE_ID
    history.add_snapshot(hist, snap)
    history.save(hist)
    print(f"Saved {args.kind}-of-day odds for {day} (matchup period {period}, {len(results)} matchups).")
    for r in results:
        if r.get("bye"):
            continue
        print(f"  {r['home']['name']} {r['home_win']:.0%}  vs  {r['away']['name']} {r['away_win']:.0%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
