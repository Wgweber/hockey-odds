"""Turns ESPN's raw JSON into simple objects the rest of the code uses."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from .timeutil import PeriodCalendar, et_date_of_ms

# ESPN hockey lineup slot ids
SLOT_NAMES = {0: "C", 1: "LW", 2: "RW", 3: "F", 4: "D", 5: "G", 6: "Util", 7: "Bench", 8: "IR", 9: "Skater"}
BENCH, IR = 7, 8
INACTIVE_SLOTS = {BENCH, IR}
# ESPN defaultPositionId -> natural slot
POS_TO_SLOT = {1: 0, 2: 1, 3: 2, 4: 4, 5: 5}
FORWARD_SLOTS = {0, 1, 2}
GOALIE = 5

# Stat ids used for game-by-game bookkeeping
STAT_GOALIE_STARTS = "0"
STAT_WINS, STAT_LOSSES, STAT_SHOTS_AGAINST, STAT_GOALS_AGAINST = "1", "2", "3", "4"
STAT_SAVES, STAT_SHUTOUTS, STAT_OT_LOSSES = "6", "7", "9"
STAT_GOALIE_GP, STAT_SKATER_GP = "30", "34"


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

class Scoring:
    """The league's points-per-stat settings."""

    def __init__(self, scoring_items: list):
        self.items = []
        for it in scoring_items or []:
            sid = str(it.get("statId"))
            overrides = {str(k): float(v) for k, v in (it.get("pointsOverrides") or {}).items()}
            self.items.append((sid, float(it.get("points", 0.0)), overrides))

    def weight(self, stat_id: str, pos_slot: int) -> float:
        for sid, pts, overrides in self.items:
            if sid == stat_id:
                return self._pts(pts, overrides, pos_slot)
        return 0.0

    @staticmethod
    def _pts(pts: float, overrides: dict, pos_slot: int) -> float:
        if overrides:
            if str(pos_slot) in overrides:
                return overrides[str(pos_slot)]
            if pos_slot in FORWARD_SLOTS and "3" in overrides:  # "F" slot
                return overrides["3"]
        return pts

    def points(self, stats: dict, pos_slot: int) -> float:
        if not stats:
            return 0.0
        total = 0.0
        for sid, pts, overrides in self.items:
            v = stats.get(sid)
            if v:
                total += float(v) * self._pts(pts, overrides, pos_slot)
        return total


# ---------------------------------------------------------------------------
# Objects
# ---------------------------------------------------------------------------

@dataclass
class Player:
    id: int
    name: str
    pos: int                 # natural slot: 0 C, 1 LW, 2 RW, 4 D, 5 G
    eligible: tuple          # lineup slots ESPN allows
    pro_team: int
    injury: str = "ACTIVE"
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def is_goalie(self) -> bool:
        return self.pos == GOALIE

    @property
    def group(self) -> str:
        return "G" if self.pos == GOALIE else ("D" if self.pos == 4 else "F")


@dataclass
class RosterSpot:
    player_id: int
    slot: int
    locked: bool = False


@dataclass
class Team:
    id: int
    name: str
    abbrev: str
    roster: list = field(default_factory=list)


@dataclass
class Matchup:
    id: int
    period: int
    home: int
    away: Optional[int]
    home_score: float = 0.0
    away_score: float = 0.0
    winner: str = "UNDECIDED"
    tier: str = "NONE"
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def key(self) -> str:
        return f"{self.period}:{self.home}:{self.away}"


@dataclass
class ProGame:
    id: str
    sp: int
    home: int
    away: int
    start_ms: int
    official: bool = False


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def team_name(t: dict) -> str:
    name = (t.get("name") or "").strip()
    if not name:
        name = f"{t.get('location', '')} {t.get('nickname', '')}".strip()
    return name or t.get("abbrev") or f"Team {t.get('id')}"


def parse_player(p: dict, injury_override: Optional[str] = None) -> Player:
    pos = POS_TO_SLOT.get(p.get("defaultPositionId"), 0)
    return Player(
        id=int(p["id"]),
        name=p.get("fullName") or f"Player {p.get('id')}",
        pos=pos,
        eligible=tuple(p.get("eligibleSlots") or (pos,)),
        pro_team=int(p.get("proTeamId") or 0),
        injury=(injury_override or p.get("injuryStatus") or "ACTIVE"),
        raw=p,
    )


def parse_teams(league_json: dict) -> tuple[dict, dict]:
    """Teams with today's lineup, plus every rostered player."""
    teams, players = {}, {}
    for t in league_json.get("teams", []):
        team = Team(id=int(t["id"]), name=team_name(t), abbrev=t.get("abbrev", ""))
        for e in (t.get("roster") or {}).get("entries", []):
            ppe = e.get("playerPoolEntry") or {}
            p = ppe.get("player") or e.get("player")
            if not p:
                continue
            player = parse_player(p, p.get("injuryStatus") or e.get("injuryStatus"))
            players[player.id] = player
            team.roster.append(RosterSpot(player.id, int(e.get("lineupSlotId", BENCH)),
                                          bool(ppe.get("lineupLocked", False))))
        teams[team.id] = team
    return teams, players


def parse_matchups(league_json: dict) -> list:
    out = []
    for m in league_json.get("schedule", []):
        home = m.get("home") or {}
        away = m.get("away") or {}
        if "teamId" not in home and "teamId" in away:
            home, away = away, {}
        if "teamId" not in home:
            continue
        out.append(Matchup(
            id=int(m.get("id", 0)), period=int(m.get("matchupPeriodId", 0)),
            home=int(home["teamId"]), away=int(away["teamId"]) if "teamId" in away else None,
            home_score=float(home.get("totalPoints") or 0.0), away_score=float(away.get("totalPoints") or 0.0),
            winner=m.get("winner", "UNDECIDED"), tier=m.get("playoffTierType", "NONE"), raw=m))
    return out


def parse_pro_games(pro_json: dict, season: int) -> tuple[dict, dict]:
    """NHL games keyed by ESPN day, and a (pro team, day) -> game lookup."""
    by_sp, by_team_sp = {}, {}
    seen = set()
    for t in (pro_json.get("settings") or {}).get("proTeams", []):
        for sp, games in (t.get("proGamesByScoringPeriod") or {}).items():
            for g in games or []:
                gid = str(g.get("id"))
                game = ProGame(id=gid, sp=int(g.get("scoringPeriodId", sp)),
                               home=int(g.get("homeProTeamId", 0)), away=int(g.get("awayProTeamId", 0)),
                               start_ms=int(g.get("date", 0)), official=bool(g.get("statsOfficial", False)))
                if gid not in seen:
                    seen.add(gid)
                    by_sp.setdefault(game.sp, []).append(game)
                by_team_sp[(game.home, game.sp)] = game
                by_team_sp[(game.away, game.sp)] = game
    return by_sp, by_team_sp


def build_calendar(games_by_sp: dict) -> PeriodCalendar:
    sp_dates = {}
    for sp, games in games_by_sp.items():
        starts = sorted(g.start_ms for g in games if g.start_ms)
        if starts:
            sp_dates[sp] = et_date_of_ms(starts[0])
    return PeriodCalendar(sp_dates)


def points_by_day(side: dict) -> dict:
    return {int(k): float(v or 0.0) for k, v in (side.get("pointsByScoringPeriod") or {}).items()}


def matchup_days(league_json: dict, matchups: list, period: int, today_sp: int,
                 cal: PeriodCalendar) -> list:
    """Which ESPN days (scoring periods) belong to a matchup period.

    ESPN's settings list how many calendar weeks each matchup spans; weeks run
    Monday to Sunday. The days already played show up in the scores.
    """
    def seen_days(mp):
        days = set()
        for m in matchups:
            if m.period == mp:
                for side in ("home", "away"):
                    days |= set(points_by_day(m.raw.get(side) or {}))
        return days

    seen = seen_days(period)
    if seen:
        start = min(seen)
    else:
        prev = seen_days(period - 1)
        # no scores yet: assume the matchup started on the Monday of this week
        start = (max(prev) + 1) if prev else today_sp - cal.date_of(today_sp).weekday()
    weeks = (((league_json.get("settings") or {}).get("scheduleSettings") or {})
             .get("matchupPeriods") or {}).get(str(period)) or [period]
    start_date = cal.date_of(start)
    end_date = start_date + timedelta(days=(6 - start_date.weekday()) + 7 * (max(1, len(weeks)) - 1))
    end = cal.sp_of(end_date)
    if seen:
        end = max(end, max(seen))
    final_sp = (league_json.get("status") or {}).get("finalScoringPeriod")
    if final_sp:
        end = min(end, int(final_sp))
    return list(range(start, end + 1))


def score_so_far(side: dict, today_sp: int, today_live_points: Optional[float]) -> float:
    """A team's matchup score right now, as ESPN reports it."""
    if side.get("totalPointsLive") is not None:
        return float(side["totalPointsLive"])
    pbd = points_by_day(side)
    if pbd:
        past = sum(v for sp, v in pbd.items() if sp < today_sp)
        today = pbd.get(today_sp)
        if today is None or (today == 0 and today_live_points):
            today = today_live_points or 0.0
        return past + today
    return float(side.get("totalPoints") or 0.0) + (today_live_points or 0.0)
