"""Monte Carlo: play out the rest of a matchup thousands of times."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

import numpy as np

from .league import STAT_GOALS_AGAINST, STAT_LOSSES, STAT_OT_LOSSES, STAT_SAVES, STAT_SHOTS_AGAINST, STAT_SHUTOUTS, STAT_WINS

GOALS_PER_TEAM_GAME = 3.0
SHOTS_PER_TEAM_GAME = 29.0
SHARE_OF_OT_LOSSES_WITH_GOAL = 0.6   # the rest are shootout losses


@dataclass
class Contribution:
    """One player's (rest of a) game still to come."""
    pid: int
    sp: int
    p: float                 # chance he plays (starts, for goalies)
    frac: float = 1.0        # share of the game left
    goalie_live: Optional[dict] = None   # goalie mid-game: score and goals against so far
    floor_zero: bool = False  # a goalie whose start is still up to the manager: a bad game counts as 0


def _rng(seed: int, pid: int, sp: int) -> np.random.Generator:
    return np.random.default_rng([seed & 0xFFFFFFFF, pid & 0xFFFFFFFF, sp & 0xFFFF])


def sample_contribution(c: Contribution, model, n: int, seed: int, goalie_weights: dict) -> np.ndarray:
    """Fantasy points from this player-game in each of n simulated worlds.

    The random numbers depend only on (seed, player, day), so two lineups that
    share a player see the same outcome for him. That keeps "as set" vs
    "best lineup" comparisons fair.
    """
    rng = _rng(seed, c.pid, c.sp)
    if c.goalie_live is not None:
        # The game script is generic (any two teams); add back how much better or
        # worse this goalie usually does than that, for the share of game left.
        edge = model.mu - _typical_full_game(tuple(sorted(goalie_weights.items())))
        return _goalie_rest_of_game(c, n, rng, goalie_weights) + c.frac * edge
    if len(model.resid):
        vals = model.mu + model.resid[rng.integers(0, len(model.resid), n)]
    else:
        vals = np.full(n, model.mu)
    if c.p < 1.0:
        vals = np.where(rng.random(n) < c.p, vals, 0.0)
    if c.floor_zero:
        # Perfect goalie decisions: a start that would score negative is
        # assumed to be benched instead, so it adds 0.
        vals = np.maximum(vals, 0.0)
    return vals * c.frac


def _goalie_rest_of_game(c: Contribution, n: int, rng: np.random.Generator, w: dict) -> np.ndarray:
    """A goalie who is in a game right now: play out the rest of that game."""
    g = c.goalie_live
    if g.get("in_ot"):
        win = rng.random(n) < 0.5
        otl = ~win
        loss = np.zeros(n, dtype=bool)
        ga = (otl & (rng.random(n) < SHARE_OF_OT_LOSSES_WITH_GOAL)).astype(int)
    else:
        lam = GOALS_PER_TEAM_GAME * c.frac
        team = g["team_goals"] + rng.poisson(lam, n)
        opp_more = rng.poisson(lam, n)
        opp = g["opp_goals"] + opp_more
        tie = team == opp
        ot_win = tie & (rng.random(n) < 0.5)
        win = (team > opp) | ot_win
        otl = tie & ~ot_win
        loss = team < opp
        ga = opp_more + (otl & (rng.random(n) < SHARE_OF_OT_LOSSES_WITH_GOAL)).astype(int)
    shots = np.maximum(rng.poisson(SHOTS_PER_TEAM_GAME * c.frac, n), ga)
    saves = shots - ga
    shutout = win & (ga == 0) & (g.get("ga_so_far", 0) == 0)
    return (w.get(STAT_WINS, 0.0) * win + w.get(STAT_LOSSES, 0.0) * loss + w.get(STAT_OT_LOSSES, 0.0) * otl
            + w.get(STAT_GOALS_AGAINST, 0.0) * ga + w.get(STAT_SHOTS_AGAINST, 0.0) * shots
            + w.get(STAT_SAVES, 0.0) * saves + w.get(STAT_SHUTOUTS, 0.0) * shutout)


@lru_cache(maxsize=32)
def _typical_full_game(weights: tuple) -> float:
    """Average points for a goalie in a full, even game under the generic script."""
    start = Contribution(0, 0, 1.0, 1.0, goalie_live={"team_goals": 0, "opp_goals": 0, "ga_so_far": 0, "in_ot": False})
    vals = _goalie_rest_of_game(start, 50000, np.random.default_rng(12345), dict(weights))
    return float(vals.mean())


def simulate_team(contribs: list, models: dict, n: int, seed: int, goalie_weights: dict) -> np.ndarray:
    total = np.zeros(n)
    for c in contribs:
        if c.p <= 0 or c.frac <= 0:
            continue
        total += sample_contribution(c, models[c.pid], n, seed, goalie_weights)
    return total


def summarize(home_final: np.ndarray, away_final: np.ndarray) -> dict:
    diff = np.round(home_final - away_final, 2)
    return {
        "home_win": float(np.mean(diff > 0)),
        "away_win": float(np.mean(diff < 0)),
        "tie": float(np.mean(diff == 0)),
        "home_proj": float(np.mean(home_final)),
        "away_proj": float(np.mean(away_final)),
        "home_p10": float(np.percentile(home_final, 10)),
        "home_p90": float(np.percentile(home_final, 90)),
        "away_p10": float(np.percentile(away_final, 10)),
        "away_p90": float(np.percentile(away_final, 90)),
    }
