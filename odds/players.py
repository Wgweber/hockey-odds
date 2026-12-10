"""What each player is likely to score in one game, and how likely he is to play.

For every rostered player we look at his game-by-game fantasy points this
season (scored with your league's settings). His expected points blend that
average with ESPN's preseason projection, weighted toward this season as
games pile up. The game-to-game spread comes from his own games, so streaky
or boom-or-bust players keep their real shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .league import GOALIE, Player, Scoring, STAT_GOALIE_STARTS, STAT_SKATER_GP, STAT_GOALIE_GP

PRIOR_WEIGHT_GAMES = 12      # ESPN's projection counts like this many games
MIN_OWN_GAMES = 12           # below this, borrow spread from similar players

INJURY_FACTORS = {           # (today, later this week)
    "ACTIVE": (1.0, 1.0),
    "NORMAL": (1.0, 1.0),
    "DAY_TO_DAY": (0.6, 0.85),
    "QUESTIONABLE": (0.6, 0.85),
    "OUT": (0.0, 0.25),
    "INJURY_RESERVE": (0.0, 0.05),
    "SUSPENSION": (0.0, 0.0),
}

STARTER_SURE = {"CONFIRMED"}
STARTER_LIKELY = {"EXPECTED", "PROBABLE", "LIKELY", "PROJECTED"}


@dataclass
class PlayerModel:
    mu: float                       # expected points per game played (per start for goalies)
    resid: np.ndarray               # game-to-game spread around mu
    n_games: int                    # games played this season (starts for goalies)
    base_play: float                # chance he's in the lineup when healthy
    start_share: float = 0.0        # goalies: share of his team's games he starts
    note: str = ""
    recent: list = field(default_factory=list)


def per_game_entries(raw_player: dict, season: int):
    for s in raw_player.get("stats") or []:
        if s.get("statSplitTypeId") == 5 and s.get("statSourceId") == 0:
            yield s


def _season_total(raw_player: dict, stat_id: str) -> Optional[dict]:
    for s in raw_player.get("stats") or []:
        if s.get("id") == stat_id:
            return s.get("stats") or {}
    return None


def played_game(stats: dict, goalie: bool) -> bool:
    if not stats:
        return False
    if goalie:
        return float(stats.get(STAT_GOALIE_STARTS, 0) or 0) >= 1
    if STAT_SKATER_GP in stats:
        return float(stats.get(STAT_SKATER_GP) or 0) >= 1
    return any(float(v or 0) != 0 for v in stats.values())


def injury_factor(status: str, today: bool) -> float:
    f = INJURY_FACTORS.get((status or "ACTIVE").upper(), (0.5, 0.7))
    return f[0] if today else f[1]


def build_models(players: dict, raw_by_id: dict, scoring: Scoring, season: int, today_sp: int,
                 team_games_so_far: dict) -> dict:
    """players: id -> Player (rostered). raw_by_id: id -> ESPN player JSON with game logs."""
    first = {}
    for pid, pl in players.items():
        raw = raw_by_id.get(pid) or pl.raw
        goalie = pl.pos == GOALIE
        cur, prev, flags = [], [], []
        for e in sorted(per_game_entries(raw, season), key=lambda s: (s.get("seasonId", 0), s.get("scoringPeriodId", 0))):
            sid, sp, stats = e.get("seasonId"), e.get("scoringPeriodId", 0), e.get("stats") or {}
            if sid == season and sp >= today_sp:
                continue  # today's game is live, not history
            played = played_game(stats, goalie)
            if sid == season:
                if int(e.get("proTeamId") or 0) in (0, pl.pro_team):
                    flags.append(played)
                if played:
                    cur.append(scoring.points(stats, pl.pos))
            elif sid == season - 1 and played:
                prev.append(scoring.points(stats, pl.pos))

        prior = None
        proj = _season_total(raw, f"10{season}")
        if proj:
            gp = float(proj.get(STAT_GOALIE_STARTS if goalie else STAT_SKATER_GP) or proj.get(STAT_GOALIE_GP) or 0)
            if gp > 0:
                prior = scoring.points(proj, pl.pos) / gp
        if prior is None:
            last = _season_total(raw, f"00{season - 1}")
            if last:
                gp = float(last.get(STAT_GOALIE_STARTS if goalie else STAT_SKATER_GP) or last.get(STAT_GOALIE_GP) or 0)
                if gp >= 10:
                    prior = scoring.points(last, pl.pos) / gp
        if prior is None and len(prev) >= 10:
            prior = float(np.mean(prev))

        gs = 0.0
        tot = _season_total(raw, f"00{season}")
        if goalie:
            gs = float((tot or {}).get(STAT_GOALIE_STARTS) or 0) or float(len(cur))
        first[pid] = dict(cur=np.array(cur), prev=np.array(prev), prior=prior, flags=flags, gs=gs)

    # Group averages and spreads (forwards, defense, goalies) as a fallback
    group_mu, group_norm = {}, {}
    for grp in ("F", "D", "G"):
        means, norms = [], []
        for pid, d in first.items():
            if players[pid].group == grp and len(d["cur"]) >= MIN_OWN_GAMES:
                m = float(d["cur"].mean())
                means.append(m)
                if m > 0.3:
                    norms.extend(((d["cur"] - m) / m).tolist())
        group_mu[grp] = float(np.median(means)) if means else (3.0 if grp == "G" else 1.2)
        group_norm[grp] = np.array(norms) if len(norms) >= 30 else np.array([-0.9, -0.6, -0.3, 0.0, 0.3, 0.8, 1.7])

    models = {}
    for pid, d in first.items():
        pl = players[pid]
        cur, prev = d["cur"], d["prev"]
        n = len(cur)
        prior = d["prior"] if d["prior"] is not None else group_mu[pl.group]
        own_mean = float(cur.mean()) if n else prior
        mu = (n * own_mean + PRIOR_WEIGHT_GAMES * prior) / (n + PRIOR_WEIGHT_GAMES)

        if n >= MIN_OWN_GAMES:
            resid = cur - own_mean
        else:
            pool = list(cur - own_mean) if n >= 3 else []
            if len(prev) >= 5:
                pool += list(prev - prev.mean())
            if len(pool) >= MIN_OWN_GAMES:
                resid = np.array(pool)
            else:
                resid = group_norm[pl.group] * max(mu, 0.2)

        flags = d["flags"]
        if pl.pos == GOALIE:
            base_play = 1.0
        elif not flags:
            base_play = 0.85
        elif flags[-1]:
            base_play = 0.97
        elif any(flags[-3:]):
            base_play = 0.75
        else:
            base_play = 0.45

        start_share = 0.0
        if pl.pos == GOALIE:
            tg = team_games_so_far.get(pl.pro_team, 0)
            start_share = min(0.95, max(0.02, d["gs"] / tg)) if tg > 0 else 0.5

        models[pid] = PlayerModel(mu=float(mu), resid=np.asarray(resid, dtype=float), n_games=n,
                                  base_play=base_play, start_share=start_share,
                                  recent=[round(x, 1) for x in cur[-5:].tolist()])
    return models


def starter_lookup(raw_players: list) -> dict:
    """game id -> {goalie id: (status, pro team)} from ESPN's starter info."""
    out = {}
    for entry in raw_players:
        p = entry.get("player", entry)
        for gid, status in (p.get("starterStatusByProGame") or {}).items():
            out.setdefault(str(gid), {})[int(p["id"])] = (str(status).upper(), int(p.get("proTeamId") or 0))
    return out


def chance_to_play(pl: Player, model: PlayerModel, game_id: str, today: bool, starters: dict) -> tuple:
    """(probability he plays in this game, short reason)."""
    inj = injury_factor(pl.injury, today)
    if pl.pos != GOALIE:
        return model.base_play * inj, ""
    info = starters.get(str(game_id), {})
    mine = info.get(pl.id, (None, 0))[0]
    if mine in STARTER_SURE:
        return 0.97 * inj, "confirmed starter"
    if mine in STARTER_LIKELY:
        return 0.85 * inj, "expected starter"
    others = [st for gid_, (st, team) in info.items() if gid_ != pl.id and team == pl.pro_team]
    if any(st in STARTER_SURE for st in others):
        return 0.02 * inj, "another goalie confirmed"
    if any(st in STARTER_LIKELY for st in others):
        return 0.12 * inj, "another goalie expected"
    return model.start_share * inj, "starts {:.0%} of games".format(model.start_share)
