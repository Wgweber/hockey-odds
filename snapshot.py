"""Save every matchup's odds as a point on the graph.

Run by GitHub Actions (see .github/workflows/snapshots.yml):

    python snapshot.py start     # about 10 AM Eastern, before any games
    python snapshot.py hourly    # every hour; only saves while games are on
    python snapshot.py end       # about 2:30 AM Eastern, after the late games

"hourly" saves from the first puck drop of the day until the last game is
final: with games at 5, 7 and 10 it saves at 5:00, 6:00, 7:00 ... until done.
Add --force to save regardless of the time checks.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta

from config import LEAGUE_ID
from odds import engine, espn
from odds.store import StoreError, save_point, store_from_env, week_path
from odds.timeutil import ET, now_et

START_EARLIEST_HOUR = 10   # Eastern
END_EARLIEST_HOUR = 2      # Eastern, the night after
EARLY_MINUTES = 15         # an hourly run this close before puck drop counts


def games_on_now(now: datetime) -> bool:
    """True from just before the day's first game until its last game is final.
    Checks yesterday too, for late games that run past midnight."""
    for d in {now.date(), (now - timedelta(hours=6)).date()}:
        try:
            sb = espn.scoreboard(d.strftime("%Y%m%d"))
        except espn.ESPNError:
            continue
        events = sb.get("events") or []
        if not events:
            continue
        starts = []
        for ev in events:
            try:
                starts.append(datetime.fromisoformat(ev["date"].replace("Z", "+00:00")))
            except (KeyError, ValueError):
                pass
        states = [((ev.get("status") or {}).get("type") or {}).get("state", "pre") for ev in events]
        if all(s == "post" for s in states):
            continue
        if "in" in states or (starts and now >= min(starts) - timedelta(minutes=EARLY_MINUTES)):
            return True
    return False


def todays_games_started(now: datetime) -> bool:
    try:
        sb = espn.scoreboard(now.strftime("%Y%m%d"))
    except espn.ESPNError:
        return False
    return any(((ev.get("status") or {}).get("type") or {}).get("state", "pre") != "pre"
               for ev in sb.get("events") or [])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["start", "hourly", "end", "check"])
    ap.add_argument("--force", action="store_true", help="ignore the time-of-day checks")
    ap.add_argument("--sims", type=int, default=engine.DEFAULT_SIMS)
    args = ap.parse_args()

    now = now_et()
    if args.kind == "check":   # just confirm saving works (Actions > Save odds > Run workflow > check)
        try:
            store_from_env().update("data/_check.json", lambda d: {"last_check": now.isoformat(timespec="seconds")},
                                    "Check that saving works")
        except StoreError as exc:
            print(f"ERROR: {exc}")
            return 1
        print("Saving works: wrote data/_check.json on the odds-data branch.")
        return 0
    # GitHub often starts these hours late, so go by what has happened, not the
    # clock: an end-of-day save closes out yesterday and only counts until
    # today's first game starts; a start-of-day save only counts until then too.
    day = now.date() - timedelta(days=1) if args.kind == "end" else now.date()
    if not args.force:
        if args.kind == "start" and now.hour < START_EARLIEST_HOUR:
            print(f"Skipping: {now:%H:%M} ET is before the start-of-day save.")
            return 0
        if args.kind == "end" and now.hour < END_EARLIEST_HOUR:
            print(f"Skipping: {now:%H:%M} ET is too early for the end-of-day save.")
            return 0
        if args.kind in ("start", "end") and todays_games_started(now):
            print(f"Skipping: today's games have already started, too late for a {args.kind}-of-day save.")
            return 0
        if args.kind == "hourly" and not games_on_now(now):
            print(f"Skipping: no games on at {now:%H:%M} ET.")
            return 0

    store = store_from_env()
    try:
        state = engine.build_state(engine.fetch_raw(LEAGUE_ID))
    except espn.LeagueNotPublic as exc:
        print(f"ERROR: {exc}")
        return 1

    if args.kind in ("start", "end") and not args.force:
        data = store.read(week_path(state.season, state.mp)) or {}
        prev = store.read(week_path(state.season, state.mp - 1)) or {}
        for d in (data, prev):
            if any(p.get("kind") == args.kind and p.get("date") == day.isoformat() for p in d.get("points", [])):
                print(f"Skipping: the {args.kind}-of-day odds for {day} are already saved.")
                return 0

    target_sp = state.cal.sp_of(day)
    if args.kind == "end" and state.prev_days and target_sp in state.prev_days:
        # ESPN has already moved on to the next matchup: that week is over.
        results = [engine.final_result(state, m) for m in state.prev_matchups if m.away is not None]
        week, period = engine.week_info(state, previous=True), state.mp - 1
    else:
        results = engine.run_all(state, n=args.sims)
        week, period = engine.week_info(state), state.mp

    when = now
    if args.kind == "end":   # plot it at the end of the day it closes
        when = datetime.combine(day, datetime.min.time(), tzinfo=ET) + timedelta(hours=23, minutes=59)
    try:
        save_point(store, state.season, period, week, state.name, args.kind,
                   when.isoformat(timespec="seconds"), results, date=day.isoformat(),
                   run_iso=now.isoformat(timespec="seconds"))
    except StoreError as exc:
        print(f"ERROR: {exc}")
        return 1
    print(f"Saved {args.kind} odds at {now:%a %H:%M} ET (matchup period {period}, {len(results)} matchups).")
    for r in results:
        if not r.get("bye"):
            print(f"  {r['home']['name']} {r['home_win']:.0%}  vs  {r['away']['name']} {r['away_win']:.0%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
