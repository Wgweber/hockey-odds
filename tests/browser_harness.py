"""Runs the real code inside a browser (Pyodide) against real ESPN data.

The browser does the reads (GET only, no cookies); whenever the code needs a
response it doesn't have yet it raises NeedFetch, the page fetches that URL,
stores it, and runs again. Optionally the league itself is synthetic (made of
real NHL players) for leagues that aren't viewable yet.
"""
import json
import random
import sys
import types

if "requests" not in sys.modules:
    _req = types.ModuleType("requests")

    class RequestException(Exception):
        pass
    _req.RequestException = RequestException
    sys.modules["requests"] = _req

from odds import engine, espn  # noqa: E402

CACHE = {}
SYNTH = {"on": False}


class NeedFetch(Exception):
    pass


def store(key, status, text):
    CACHE[key] = (int(status), text)


def _key(url, params, headers):
    return json.dumps([url, [list(p) for p in (params or [])], headers.get("x-fantasy-filter")])


def transport(url, params, headers):
    params = [tuple(p) for p in (params.items() if isinstance(params, dict) else (params or []))]
    if "/leagues/" in url and SYNTH["on"]:
        return synth_league([v for k, v in params if k == "view"])
    k = _key(url, params, headers)
    if k not in CACHE:
        raise NeedFetch(json.dumps({"key": k, "url": url, "params": params, "filter": headers.get("x-fantasy-filter")}))
    status, text = CACHE[k]
    if status == 401:
        raise espn.LeagueNotPublic("401")
    if status != 200:
        raise espn.ESPNError(f"HTTP {status}")
    return json.loads(text)


espn.set_transport(transport)

# ---- synthetic league made of real players (only while the real one is private) ----
SCORING = [(13, 2.0), (14, 1.0), (15, 0.5), (38, 0.5), (39, 0.5), (29, 0.1), (31, 0.1), (32, 0.5),
           (1, 4.0), (4, -2.0), (6, 0.2), (7, 3.0), (9, 1.0)]
SLOTS = {"0": 2, "1": 2, "2": 2, "3": 0, "4": 4, "5": 2, "6": 1, "7": 5, "8": 2, "9": 0}
_S = {}


def make_synth(season, today_sp, mp, days):
    pool = espn.get_json(f"{espn.FANTASY}/seasons/{season}/segments/0/leaguedefaults/1",
                         params=[("view", "kona_player_info"), ("scoringPeriodId", today_sp)],
                         fantasy_filter={"players": {"limit": 300, "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
                                                     "filterStatsForTopScoringPeriodIds": {"value": 1, "additionalValue": []}}})
    pro = espn.pro_schedule(season)
    games, _ = engine.parse_pro_games(pro, season)
    playing = {g.home for g in games.get(today_sp, [])} | {g.away for g in games.get(today_sp, [])}
    rng = random.Random(4)
    by_pos = {}
    for e in pool["players"]:
        p = e["player"]
        by_pos.setdefault(p["defaultPositionId"], []).append(p)
    rosters = {t: [] for t in range(1, 15)}
    for pos, k in {1: 3, 2: 3, 3: 3, 4: 6, 5: 3}.items():
        for r in range(k):
            for t in (range(1, 15) if r % 2 == 0 else range(14, 0, -1)):
                if by_pos.get(pos):
                    rosters[t].append(by_pos[pos].pop(0))
    teams = []
    for t, ps in rosters.items():
        careful = rng.random() < 0.7          # most managers set lineups around games
        order = sorted(ps, key=lambda p: (-(p["proTeamId"] in playing) if careful else 0, rng.random()))
        counts = {k: v for k, v in SLOTS.items() if k not in ("7", "8")}
        ir = 2
        entries = []
        for p in order:
            slot = 7
            if p.get("injuryStatus") in ("INJURY_RESERVE", "OUT") and ir and 8 in p.get("eligibleSlots", []):
                slot, ir = 8, ir - 1
            else:
                for s in p.get("eligibleSlots", []):
                    if s not in (7, 8) and counts.get(str(s), 0) > 0:
                        counts[str(s)] -= 1
                        slot = s
                        break
            entries.append({"injuryStatus": p.get("injuryStatus", "ACTIVE"), "lineupSlotId": slot, "playerId": p["id"],
                            "playerPoolEntry": {"id": p["id"], "lineupLocked": False, "onTeamId": t, "player": p}})
        teams.append({"id": t, "abbrev": f"T{t}", "name": f"Synthetic {t}", "roster": {"entries": entries}})
    schedule = []
    for period in (mp - 1, mp):
        ts = list(range(1, 15))
        for i in range(7):
            sides = []
            for tid in (ts[i], ts[13 - i]):
                if period == mp:
                    pbd = {str(d): round(rng.uniform(15, 50), 1) for d in days if d < today_sp}
                else:
                    pbd = {str(d): round(rng.uniform(15, 50), 1) for d in range(days[0] - 7, days[0])}
                sides.append({"teamId": tid, "totalPoints": round(sum(pbd.values()), 1), "pointsByScoringPeriod": pbd})
            schedule.append({"id": len(schedule) + 1, "matchupPeriodId": period, "home": sides[0], "away": sides[1],
                             "winner": "UNDECIDED" if period == mp else ("HOME" if sides[0]["totalPoints"] > sides[1]["totalPoints"] else "AWAY")})
    _S.update(season=season, today_sp=today_sp, mp=mp, teams=teams, schedule=schedule)


def synth_league(views):
    out = {"id": 1, "seasonId": _S["season"], "scoringPeriodId": _S["today_sp"],
           "status": {"currentMatchupPeriod": _S["mp"], "finalScoringPeriod": 194, "latestScoringPeriod": _S["today_sp"]}}
    if "mSettings" in views:
        out["settings"] = {"name": "Synthetic league (real players)",
                           "rosterSettings": {"lineupSlotCounts": SLOTS, "lineupLocktimeType": "INDIVIDUAL_GAME"},
                           "scheduleSettings": {"matchupPeriods": {str(k): [k] for k in range(1, 25)}},
                           "scoringSettings": {"scoringItems": [{"statId": s, "points": p} for s, p in SCORING]}}
    if "mTeam" in views or "mRoster" in views:
        out["teams"] = [dict(t) if "mRoster" in views else {k: v for k, v in t.items() if k != "roster"} for t in _S["teams"]]
    if "mMatchupScore" in views:
        out["schedule"] = _S["schedule"]
    return out


def report(state, results):
    import numpy as np
    lines = [f"league={state.name} season={state.season} today_sp={state.today_sp} date={state.today} mp={state.mp} days={state.days}",
             f"players={len(state.players)} models={len(state.models)} today_stats={len(state.today_stats)} live_games={len(state.live)} "
             f"starter_games={sum(1 for g in state.games_by_sp.get(state.today_sp, []) if g.id in state.starters)}/{len(state.games_by_sp.get(state.today_sp, []))}"]
    lines.append("live: " + ", ".join(f"{gid}:{gl.state}/{gl.frac_left:.2f}/{gl.away_goals}-{gl.home_goals}" for gid, gl in list(state.live.items())[:10]))
    sk = sorted(((m.mu, state.players[p].name, m.n_games, round(float(np.std(m.resid)), 2)) for p, m in state.models.items() if state.players[p].pos != 5), reverse=True)
    lines.append("top skaters (mu, name, games, sd): " + "; ".join(f"{a:.2f} {b} {c} {d}" for a, b, c, d in sk[:6]))
    lines.append("low skaters: " + "; ".join(f"{a:.2f} {b} {c} {d}" for a, b, c, d in sk[-3:]))
    gs = sorted(((m.mu, state.players[p].name, m.n_games, round(m.start_share, 2)) for p, m in state.models.items() if state.players[p].pos == 5), reverse=True)
    lines.append("goalies (mu, name, starts, share): " + "; ".join(f"{a:.2f} {b} {c} {d}" for a, b, c, d in gs[:8]))
    live_pts = sorted(((engine.today_points(state, p), state.players[p].name) for p in state.today_stats if p in state.players), reverse=True)
    lines.append("live points today: " + "; ".join(f"{b} {a:.1f}" for a, b in live_pts[:8]))
    for r in results:
        lines.append(f"{r['home']['name']} {r['home']['score']:.1f}->{r['home_proj']:.1f} {r['home_win']:.1%} | {r['away']['name']} {r['away']['score']:.1f}->{r['away_proj']:.1f} {r['away_win']:.1%} | left {r['left']}")
        for side in ("home", "away"):
            c = r["lineup"].get(side) or {}
            for x in (c.get("problems") or [])[:3]:
                lines.append("    ! " + x)
            for x in (c.get("info") or [])[:2]:
                lines.append("    i " + x)
    return "\n".join(lines)


def main(league_id, synthetic, sims=4000):
    if synthetic and not _S:
        season = espn.current_season()
        base_sp = espn.seasons()
        cur = [s for s in base_sp if s["id"] == season][0]["currentScoringPeriod"]["id"]
        pro = espn.pro_schedule(season)
        games, _ = engine.parse_pro_games(pro, season)
        cal = engine.build_calendar(games)
        d = cal.date_of(cur)
        start = cur - d.weekday()
        make_synth(season, cur, 10, list(range(start, start + 7)))
    SYNTH["on"] = bool(synthetic)
    raw = engine.fetch_raw(league_id)
    state = engine.build_state(raw)
    results = engine.run_all(state, n=sims, seed=7)
    return report(state, results)
