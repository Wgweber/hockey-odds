"""Puts it all together: read the league, then work out each matchup's odds."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable, Optional

import numpy as np

from . import espn
from .league import (BENCH, GOALIE, INACTIVE_SLOTS, IR, Matchup, Player, Scoring, Team,
                     build_calendar, matchup_days, parse_matchups, parse_pro_games, parse_teams,
                     score_so_far)
from .lineup import best_lineup, empty_slots, slot_name
from .live import GameLive, guess_from_clock, parse_scoreboard
from .players import build_models, chance_to_play, played_game, starter_lookup
from .sim import Contribution, simulate_team, summarize
from .timeutil import ET, PeriodCalendar, fmt_stamp, ms_to_et

DEFAULT_SIMS = 20000
LIKELY = 0.5   # counts as a "game left" when the chance of playing is at least this


# ---------------------------------------------------------------------------
# Reading from ESPN
# ---------------------------------------------------------------------------

def _direct(name, *args):
    return getattr(espn, name)(*args)


def fetch_raw(league_id: int, call: Optional[Callable] = None) -> dict:
    """Everything needed from ESPN. call(name, *args) lets the website cache each read."""
    call = call or _direct
    season = call("current_season")
    pro = call("pro_schedule", season)
    base = call("league", season, league_id, ("mSettings", "mTeam"), None, None)
    today_sp = int(base.get("scoringPeriodId") or (base.get("status") or {}).get("latestScoringPeriod"))
    mp = int((base.get("status") or {}).get("currentMatchupPeriod") or 1)
    rosters = call("league", season, league_id, ("mRoster", "mTeam"), today_sp, None)
    scores = call("league", season, league_id, ("mMatchupScore", "mScoreboard"), today_sp,
                  {"schedule": {"filterMatchupPeriodIds": {"value": [mp - 1, mp]}}})

    ids, teams_today = set(), set()
    games_by_sp, team_game = parse_pro_games(pro, season)
    playing_today = {g.home for g in games_by_sp.get(today_sp, [])} | {g.away for g in games_by_sp.get(today_sp, [])}
    for t in rosters.get("teams", []):
        for e in (t.get("roster") or {}).get("entries", []):
            pid = e.get("playerId") or ((e.get("playerPoolEntry") or {}).get("player") or {}).get("id")
            if pid:
                ids.add(int(pid))
                pro_team = ((e.get("playerPoolEntry") or {}).get("player") or {}).get("proTeamId")
                if pro_team in playing_today:
                    teams_today.add(int(pid))
    logs = call("players", season, tuple(sorted(ids)), today_sp)
    live_players = call("players_live", season, tuple(sorted(teams_today)), today_sp) if teams_today else []
    goalies = call("goalies", season, today_sp)
    cal = build_calendar(games_by_sp)
    try:
        sb = call("scoreboard", cal.date_of(today_sp).strftime("%Y%m%d"))
    except espn.ESPNError:
        sb = {}
    return {"league_id": league_id, "season": season, "pro": pro, "base": base, "rosters": rosters,
            "scores": scores, "logs": logs, "live_players": live_players, "goalies": goalies,
            "scoreboard": sb, "fetched_ms": int(time.time() * 1000)}


# ---------------------------------------------------------------------------
# The state of the league right now
# ---------------------------------------------------------------------------

@dataclass
class State:
    league_id: int
    season: int
    name: str
    today_sp: int
    mp: int
    days: list
    cal: PeriodCalendar
    teams: dict
    players: dict
    models: dict
    scoring: Scoring
    slot_counts: dict
    lock_type: str
    matchups: list
    prev_matchups: list
    prev_days: list
    team_game: dict
    games_by_sp: dict
    live: dict
    today_stats: dict
    starters: dict
    pro_abbrev: dict
    fetched_at: datetime
    now_ms: int
    goalie_weights: dict = field(default_factory=dict)

    @property
    def today(self) -> date:
        return self.cal.date_of(self.today_sp)

    def day_label(self, sp: int) -> str:
        d = self.cal.date_of(sp)
        return f"{d.strftime('%a')} {d.month}/{d.day}"

    def game_live(self, game) -> GameLive:
        return self.live.get(game.id) or guess_from_clock(game.start_ms, game.official, self.now_ms)

    def opponent_abbrev(self, pl: Player, game) -> str:
        if game is None:
            return ""
        if game.home == pl.pro_team:
            return "vs " + self.pro_abbrev.get(game.away, "?")
        return "at " + self.pro_abbrev.get(game.home, "?")


def build_state(raw: dict) -> State:
    season = int(raw["season"])
    base, rosters, scores = raw["base"], raw["rosters"], raw["scores"]
    settings = base.get("settings") or {}
    games_by_sp, team_game = parse_pro_games(raw["pro"], season)
    cal = build_calendar(games_by_sp)
    today_sp = int(rosters.get("scoringPeriodId") or base.get("scoringPeriodId"))
    mp = int((base.get("status") or {}).get("currentMatchupPeriod") or 1)
    teams, players = parse_teams(rosters)
    scoring = Scoring((settings.get("scoringSettings") or {}).get("scoringItems") or [])

    logs_by_id = {}
    for entry in raw.get("logs") or []:
        p = entry.get("player") or entry
        logs_by_id[int(p["id"])] = p
    for pid, pl in players.items():          # fresher injury news from the player feed
        lp = logs_by_id.get(pid)
        if lp and lp.get("injuryStatus") and not pl.raw.get("injuryStatus"):
            pl.injury = lp["injuryStatus"]

    team_games_so_far = {}
    for sp, games in games_by_sp.items():
        if sp < today_sp:
            for g in games:
                team_games_so_far[g.home] = team_games_so_far.get(g.home, 0) + 1
                team_games_so_far[g.away] = team_games_so_far.get(g.away, 0) + 1
    models = build_models(players, logs_by_id, scoring, season, today_sp, team_games_so_far)

    # Today's stats so far (live), by player
    today_stats = {}
    for source in (raw.get("logs") or [], raw.get("live_players") or []):
        for entry in source:
            p = entry.get("player") or entry
            for s in p.get("stats") or []:
                if (s.get("statSplitTypeId") == 5 and s.get("statSourceId") == 0
                        and s.get("seasonId") == season and s.get("scoringPeriodId") == today_sp):
                    today_stats[int(p["id"])] = s.get("stats") or {}
    for t in rosters.get("teams", []):        # the league feed may carry them too
        for e in (t.get("roster") or {}).get("entries", []):
            p = ((e.get("playerPoolEntry") or {}).get("player")) or {}
            for s in p.get("stats") or []:
                if (s.get("scoringPeriodId") == today_sp and s.get("statSourceId") == 0
                        and s.get("statSplitTypeId") in (1, 5) and s.get("stats")
                        and int(p.get("id", 0)) not in today_stats):
                    today_stats[int(p["id"])] = s["stats"]

    all_matchups = parse_matchups(scores)
    matchups = [m for m in all_matchups if m.period == mp]
    prev = [m for m in all_matchups if m.period == mp - 1]
    days = matchup_days(base, all_matchups, mp, today_sp, cal)
    prev_days = matchup_days(base, all_matchups, mp - 1, days[0] - 7, cal) if mp > 1 else []

    pro_abbrev = {int(t.get("id", 0)): t.get("abbrev", "") for t in (raw["pro"].get("settings") or {}).get("proTeams", [])}
    goalie_weights = {sid: scoring.weight(sid, GOALIE) for sid, _, _ in scoring.items}
    fetched = ms_to_et(raw.get("fetched_ms") or time.time() * 1000)
    return State(
        league_id=int(raw["league_id"]), season=season, name=settings.get("name") or "Fantasy hockey",
        today_sp=today_sp, mp=mp, days=days, cal=cal, teams=teams, players=players, models=models,
        scoring=scoring, slot_counts=(settings.get("rosterSettings") or {}).get("lineupSlotCounts") or {},
        lock_type=str((settings.get("rosterSettings") or {}).get("lineupLocktimeType") or "INDIVIDUAL_GAME"),
        matchups=matchups, prev_matchups=prev, prev_days=prev_days, team_game=team_game, games_by_sp=games_by_sp,
        live=parse_scoreboard(raw.get("scoreboard") or {}), today_stats=today_stats,
        starters=starter_lookup((raw.get("goalies") or []) + (raw.get("logs") or [])),
        pro_abbrev=pro_abbrev, fetched_at=fetched, now_ms=int(raw.get("fetched_ms") or time.time() * 1000),
        goalie_weights=goalie_weights)


# ---------------------------------------------------------------------------
# Lineups
# ---------------------------------------------------------------------------

def today_lineup(state: State, team: Team) -> dict:
    return {s.player_id: s.slot for s in team.roster if s.slot not in INACTIVE_SLOTS}


def today_points(state: State, pid: int) -> float:
    pl = state.players[pid]
    return state.scoring.points(state.today_stats.get(pid) or {}, pl.pos)


def _is_locked_today(state: State, spot) -> bool:
    if spot.locked:
        return True
    pl = state.players.get(spot.player_id)
    game = state.team_game.get((pl.pro_team, state.today_sp)) if pl else None
    if game is None:
        return False
    if "FIRSTGAME" in state.lock_type and "WEEKLY" not in state.lock_type:
        first = min((g.start_ms for g in state.games_by_sp.get(state.today_sp, []) if g.start_ms), default=0)
        if first and state.now_ms >= first:
            return True
    return state.game_live(game).state != "pre"


def _expected(state: State, pl: Player, sp: int) -> tuple:
    """(expected points, chance to play, game, reason) for a player on a day."""
    game = state.team_game.get((pl.pro_team, sp))
    if game is None:
        return 0.0, 0.0, None, "no game"
    model = state.models[pl.id]
    today = sp == state.today_sp
    if today:
        gl = state.game_live(game)
        if gl.state == "post":
            return 0.0, 0.0, game, "game over"
    p, why = chance_to_play(pl, model, game.id, today, state.starters)
    return p * model.mu, p, game, why


def _candidates(state: State, team: Team, sp: int, use_locks: bool) -> list:
    out = []
    for spot in team.roster:
        pl = state.players[spot.player_id]
        value, p, _, _ = _expected(state, pl, sp)
        if p < 0.1:
            value = 0.0   # not worth a lineup spot (e.g. a goalie who almost surely won't start)
        locked = use_locks and _is_locked_today(state, spot)
        weekly_locked = "WEEKLY" in state.lock_type and spot.locked
        out.append({"pid": pl.id, "eligible": set(pl.eligible), "value": value,
                    "current": spot.slot, "locked": locked or (sp != state.today_sp and weekly_locked)})
    return out


def best_lineup_for_day(state: State, team: Team, sp: int) -> dict:
    lineup = best_lineup(_candidates(state, team, sp, use_locks=(sp == state.today_sp)), state.slot_counts)
    return {pid: s for pid, s in lineup.items() if s not in INACTIVE_SLOTS}


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

def team_contributions(state: State, team: Team, lineup_today: dict) -> list:
    out = []
    for sp in state.days:
        if sp < state.today_sp:
            continue
        lineup = lineup_today if sp == state.today_sp else best_lineup_for_day(state, team, sp)
        for pid in lineup:
            pl = state.players.get(pid)
            if pl is None:
                continue
            game = state.team_game.get((pl.pro_team, sp))
            if game is None:
                continue
            model = state.models[pid]
            if sp == state.today_sp:
                gl = state.game_live(game)
                if gl.state == "post":
                    continue
                if gl.state == "in":
                    stats = state.today_stats.get(pid) or {}
                    is_playing = played_game(stats, pl.pos == GOALIE)
                    if pl.pos == GOALIE:
                        if not is_playing:
                            continue           # the other goalie is in net
                        home = game.home == pl.pro_team
                        out.append(Contribution(pid, sp, 1.0, gl.frac_left, goalie_live={
                            "team_goals": gl.home_goals if home else gl.away_goals,
                            "opp_goals": gl.away_goals if home else gl.home_goals,
                            "ga_so_far": float(stats.get("4", 0) or 0), "in_ot": gl.in_overtime}))
                    else:
                        if is_playing:
                            p = 1.0
                        else:
                            p, _ = chance_to_play(pl, model, game.id, True, state.starters)
                            if gl.frac_left < 0.8:
                                p *= 0.2   # well into the game with no ice time: probably scratched
                        out.append(Contribution(pid, sp, p, gl.frac_left))
                    continue
            p, _ = chance_to_play(pl, model, game.id, sp == state.today_sp, state.starters)
            # Goalie games whose lineup isn't locked yet (later days, or today
            # before the first puck drop) can't count below 0.
            perfect = pl.pos == GOALIE and (sp > state.today_sp or not lineups_locked(state))
            out.append(Contribution(pid, sp, p, 1.0, floor_zero=perfect))
    return out


def _so_far(state: State, m: Matchup, side: str, team_id: int) -> float:
    raw_side = (m.raw.get(side) or {})
    team = state.teams.get(team_id)
    live = sum(today_points(state, pid) for pid in today_lineup(state, team)) if team else 0.0
    return score_so_far(raw_side, state.today_sp, live)


def lineups_locked(state: State) -> bool:
    """Has today's first game started? Until then the odds assume every team
    will set its best lineup; after that, each lineup counts as set."""
    games = state.games_by_sp.get(state.today_sp, [])
    if not games:
        return False
    known = [state.live[g.id] for g in games if g.id in state.live]
    if known:
        return any(gl.state != "pre" for gl in known)
    first = min((g.start_ms for g in games if g.start_ms), default=0)
    return bool(first) and state.now_ms >= first


def default_lineup_today(state: State, team: Team) -> dict:
    if lineups_locked(state):
        return today_lineup(state, team)
    return best_lineup_for_day(state, team, state.today_sp)


def simulate_matchup(state: State, m: Matchup, n: int, seed: int, lineups_today: Optional[dict] = None) -> dict:
    """lineups_today: {team id: lineup} to use today in place of the default
    (best lineup before the first game starts, lineup as set after)."""
    lineups_today = lineups_today or {}
    finals = {}
    left = {}
    for side, tid in (("home", m.home), ("away", m.away)):
        team = state.teams[tid]
        lineup = lineups_today[tid] if tid in lineups_today else default_lineup_today(state, team)
        contribs = team_contributions(state, team, lineup)
        rem = simulate_team(contribs, state.models, n, seed, state.goalie_weights)
        finals[side] = _so_far(state, m, side, tid) + rem
        left[side] = {
            "games_left": int(sum(1 for c in contribs if c.p >= LIKELY)),
            "games_today": int(sum(1 for c in contribs if c.sp == state.today_sp and c.p >= LIKELY)),
        }
    out = summarize(finals["home"], finals["away"])
    out["left"] = left
    return out


# ---------------------------------------------------------------------------
# Lineup check
# ---------------------------------------------------------------------------

INJURY_WORDS = {"OUT": "out (injured)", "INJURY_RESERVE": "on injured reserve", "SUSPENSION": "suspended",
                "DAY_TO_DAY": "day-to-day"}


def lineup_check(state: State, m: Matchup, team_id: int, n: int, seed: int) -> dict:
    """Today's lineup vs the best lineup still possible (players whose games
    have started can't be moved, so they're left where they are)."""
    team = state.teams[team_id]
    as_set = today_lineup(state, team)
    best = best_lineup_for_day(state, team, state.today_sp)
    moved_in = [pid for pid in best if pid not in as_set]
    moved_out = [pid for pid in as_set if pid not in best]
    empties = empty_slots(as_set, state.slot_counts)

    problems, minor, info = [], [], []
    serious_out = 0
    for pid in moved_out:
        pl = state.players[pid]
        _, p, game, why = _expected(state, pl, state.today_sp)
        where = slot_name(as_set[pid])
        if game is None:
            problems.append(f"{pl.name} ({where}) is in the lineup but has no game today.")
            serious_out += 1
        elif pl.injury in ("OUT", "INJURY_RESERVE", "SUSPENSION"):
            problems.append(f"{pl.name} ({where}) is in the lineup but is {INJURY_WORDS[pl.injury]}.")
            serious_out += 1
        elif pl.pos == GOALIE and p < 0.5:
            problems.append(f"{pl.name} (G) is in the lineup but probably isn't starting ({why}).")
            serious_out += 1
        elif pl.injury == "DAY_TO_DAY":
            minor.append(f"{pl.name} ({where}) is day-to-day; a healthy player could take his spot.")
        else:
            minor.append(f"{pl.name} ({where}) is projected for fewer points than a benched player.")

    fills = serious_out + len(empties)
    gain = (sum(_expected(state, state.players[p], state.today_sp)[0] for p in moved_in)
            - sum(_expected(state, state.players[p], state.today_sp)[0] for p in moved_out))
    for i, pid in enumerate(sorted(moved_in, key=lambda q: -_expected(state, state.players[q], state.today_sp)[0])):
        pl = state.players[pid]
        _, p, game, why = _expected(state, pl, state.today_sp)
        if pl.pos == GOALIE and p < 0.5:
            minor.append(f"{pl.name} (G) is on the bench; his team plays today but he's unlikely to start "
                         f"({why}, about {p:.0%}).")
            continue
        if pl.pos == GOALIE:
            text = f"{pl.name} (G) is on the bench but plays today ({why})."
        else:
            text = f"{pl.name} ({slot_name(pl.pos)}) is on the bench but plays today ({state.opponent_abbrev(pl, game)})."
        (problems if (i < fills or gain >= 1.5) else minor).append(text)

    for pid, slot in as_set.items():
        pl = state.players[pid]
        if pid not in moved_out and pl.injury in ("OUT", "INJURY_RESERVE", "SUSPENSION"):
            _, _, game, _ = _expected(state, pl, state.today_sp)
            if game is None or state.game_live(game).state == "pre":
                minor.append(f"{pl.name} ({slot_name(slot)}) is {INJURY_WORDS[pl.injury]} but in the lineup; "
                             f"no one on the bench can take his spot today.")

    for slot in empties:
        if moved_in:
            problems.append(f"The {slot_name(slot)} slot is empty.")
        else:
            minor.append(f"The {slot_name(slot)} slot is empty (no one on the bench can fill it today).")

    for pid in as_set:
        pl = state.players[pid]
        if pl.pos == GOALIE:
            _, p, game, why = _expected(state, pl, state.today_sp)
            if game is not None and state.game_live(game).state == "pre":
                info.append(f"{pl.name} (G): {why}, about {p:.0%} to start.")

    result = {"team_id": team_id, "problems": problems, "minor": minor, "info": info,
              "as_set": None, "fixed": None,
              "playing_today": sum(1 for pid in as_set
                                   if _expected(state, state.players[pid], state.today_sp)[1] >= LIKELY)}
    if set(best) != set(as_set):
        side = "home_win" if team_id == m.home else "away_win"
        result["as_set"] = simulate_matchup(state, m, n, seed, {team_id: as_set})[side]
        result["fixed"] = simulate_matchup(state, m, n, seed, {team_id: best})[side]
    return result


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

def _team_block(state: State, tid: int, score: float) -> dict:
    t = state.teams.get(tid)
    return {"id": tid, "name": t.name if t else f"Team {tid}", "abbrev": t.abbrev if t else "", "score": round(score, 2)}


def final_result(state: State, m: Matchup) -> dict:
    """A finished matchup: no simulation needed."""
    hs, as_ = m.home_score, m.away_score
    if m.winner == "HOME" or (m.winner not in ("AWAY", "TIE") and hs > as_):
        hw, aw, tie = 1.0, 0.0, 0.0
    elif m.winner == "AWAY" or (m.winner != "TIE" and as_ > hs):
        hw, aw, tie = 0.0, 1.0, 0.0
    else:
        hw, aw, tie = 0.0, 0.0, 1.0
    return {"key": m.key, "period": m.period, "home": _team_block(state, m.home, hs),
            "away": _team_block(state, m.away, as_), "home_win": hw, "away_win": aw, "tie": tie,
            "home_proj": hs, "away_proj": as_, "home_p10": hs, "home_p90": hs, "away_p10": as_, "away_p90": as_,
            "final": True, "lineup": {}, "left": {"home": {"games_left": 0, "games_today": 0},
                                                   "away": {"games_left": 0, "games_today": 0}}}


def run_matchup(state: State, m: Matchup, n: int = DEFAULT_SIMS, seed: Optional[int] = None,
                with_lineup_check: bool = True) -> dict:
    if m.away is None:
        return {"key": m.key, "period": m.period, "bye": True, "home": _team_block(state, m.home, m.home_score)}
    if m.period != state.mp or state.today_sp > max(state.days):
        return final_result(state, m)
    seed = int(seed if seed is not None else np.random.SeedSequence().entropy % (2 ** 32))
    sim = simulate_matchup(state, m, n, seed)
    out = {"key": m.key, "period": m.period,
           "home": _team_block(state, m.home, _so_far(state, m, "home", m.home)),
           "away": _team_block(state, m.away, _so_far(state, m, "away", m.away)),
           "final": False, "tier": m.tier, "sims": n, **sim, "lineup": {}}
    if with_lineup_check and state.today_sp in state.days:
        n_check = max(4000, n // 2)
        out["lineup"] = {"home": lineup_check(state, m, m.home, n_check, seed),
                         "away": lineup_check(state, m, m.away, n_check, seed)}
    return out


def week_info(state: State, previous: bool = False) -> dict:
    days = state.prev_days if previous else state.days
    first, last = state.cal.date_of(days[0]), state.cal.date_of(days[-1])
    return {"period": state.mp - 1 if previous else state.mp, "first": first.isoformat(),
            "last": last.isoformat(), "today": state.today.isoformat(),
            "days": [state.cal.date_of(sp).isoformat() for sp in days]}


def run_all(state: State, n: int = DEFAULT_SIMS, seed: Optional[int] = None) -> list:
    return [run_matchup(state, m, n, seed) for m in state.matchups]
