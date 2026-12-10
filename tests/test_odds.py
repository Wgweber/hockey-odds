"""Run with:  python -m pytest -q tests"""

import itertools
import json
import random
import re
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from odds import engine, espn, history  # noqa: E402
from odds.lineup import best_lineup, hungarian  # noqa: E402
from odds.sim import Contribution, sample_contribution  # noqa: E402
from tests.fake_espn import LEAGUE_ID, FakeLeague, install  # noqa: E402


def make_state(**kw):
    fake = FakeLeague(**kw)
    install(fake)
    return fake, engine.build_state(engine.fetch_raw(LEAGUE_ID))


# --- Read-only guarantees -----------------------------------------------------

def test_only_espn_read_hosts_allowed():
    espn.set_transport(lambda *a: {})
    for bad in ["https://fantasy.espn.com/apis/v3/games/fhl/seasons/2027/segments/0/leagues/1/transactions",
                "http://lm-api-reads.fantasy.espn.com/x", "https://example.com/", "https://lm-api-reads.fantasy.espn.com.evil.com/"]:
        with pytest.raises(ValueError):
            espn.get_json(bad)
    espn.get_json("https://lm-api-reads.fantasy.espn.com/apis/v3/games/fhl/seasons")
    espn.set_transport(None)


def test_code_never_writes_to_espn():
    """No POST/PUT/PATCH/DELETE, no sessions or cookies, anywhere in the code."""
    for path in list((ROOT / "odds").glob("*.py")) + [ROOT / "app.py", ROOT / "snapshot.py"]:
        src = path.read_text()
        assert not re.search(r"requests\.(post|put|patch|delete|Session|request)\b", src), path
        assert "cookies" not in src.replace("no cookies", "").replace("No cookies", "").replace("login cookies", ""), path
        assert "espn_s2" not in src and "SWID" not in src, path


# --- Parsing ---------------------------------------------------------------------

def test_state_basics():
    fake, state = make_state()
    assert state.today_sp == 71 and str(state.today) == "2026-12-08"
    assert state.days == list(range(70, 77))
    assert state.prev_days == list(range(63, 70))
    assert len(state.matchups) == 7 and len(state.teams) == 14
    assert all(m.mu > 0 for m in state.models.values())


def test_matchup_days_from_settings_when_no_scores_yet():
    fake, _ = make_state(live_mode="pre")
    for m in fake.schedule:
        if m["matchupPeriodId"] == 10:
            for side in ("home", "away"):
                m[side].pop("pointsByScoringPeriod")
                m[side].pop("totalPointsLive", None)
    state = engine.build_state(engine.fetch_raw(LEAGUE_ID))
    assert state.days == list(range(70, 77))


# --- Simulation ----------------------------------------------------------------

def test_probabilities_add_up():
    _, state = make_state()
    for r in engine.run_all(state, n=4000, seed=3):
        assert abs(r["home_win"] + r["away_win"] + r["tie"] - 1) < 1e-9
        assert r["home_p10"] <= r["home_proj"] <= r["home_p90"]


def test_same_seed_same_answer():
    _, state = make_state()
    m = state.matchups[0]
    a = engine.run_matchup(state, m, n=3000, seed=11)
    b = engine.run_matchup(state, m, n=3000, seed=11)
    assert a["home_win"] == b["home_win"]


def test_huge_lead_is_nearly_certain():
    fake, _ = make_state()
    for m in fake.schedule:
        if m["matchupPeriodId"] == 10:
            m["home"]["totalPointsLive"] += 600
    state = engine.build_state(engine.fetch_raw(LEAGUE_ID))
    r = engine.run_matchup(state, state.matchups[0], n=4000, seed=1, with_lineup_check=False)
    assert r["home_win"] > 0.999


def test_score_without_live_total_uses_daily_points():
    fake, with_live = make_state(with_total_live=True)
    _, without = make_state(with_total_live=False)
    for a, b in zip(with_live.matchups, without.matchups):
        assert engine._so_far(with_live, a, "home", a.home) == pytest.approx(engine._so_far(without, b, "home", b.home), abs=0.11)


def test_finished_week_is_final():
    fake, _ = make_state(live_mode="post")
    import tests.fake_espn as fe
    state = engine.build_state(engine.fetch_raw(LEAGUE_ID))
    for m in state.prev_matchups:
        r = engine.final_result(state, m)
        assert r["final"] and r["home_win"] + r["away_win"] + r["tie"] == 1


def test_end_of_day_has_nothing_left_today():
    _, state = make_state(live_mode="post")
    for m in state.matchups:
        for tid in (m.home, m.away):
            team = state.teams[tid]
            today = [c for c in engine.team_contributions(state, team, engine.today_lineup(state, team)) if c.sp == state.today_sp]
            assert today == []


def test_goalie_rest_of_game():
    class M:
        mu, resid = 3.0, np.array([0.0])
    w = {"1": 4.0, "4": -2.0, "6": 0.2, "7": 3.0, "9": 1.0}
    lead = Contribution(1, 71, 1.0, 0.05, goalie_live={"team_goals": 5, "opp_goals": 0, "ga_so_far": 0, "in_ot": False})
    trail = Contribution(2, 71, 1.0, 0.05, goalie_live={"team_goals": 0, "opp_goals": 4, "ga_so_far": 4, "in_ot": False})
    a = sample_contribution(lead, M, 20000, 5, w)
    b = sample_contribution(trail, M, 20000, 5, w)
    assert a.mean() > 4.0 + 2.0      # the win (and very likely the shutout)
    assert b.mean() < 1.0
    # at puck drop, a goalie's expected rest-of-game equals his usual average
    class Star:
        mu, resid = 5.0, np.array([0.0])
    start = Contribution(3, 71, 1.0, 1.0, goalie_live={"team_goals": 0, "opp_goals": 0, "ga_so_far": 0, "in_ot": False})
    assert sample_contribution(start, Star, 40000, 9, w).mean() == pytest.approx(5.0, abs=0.15)


# --- Lineups ---------------------------------------------------------------------

def test_hungarian_matches_brute_force():
    rnd = random.Random(0)
    for _ in range(60):
        n, m = rnd.randint(1, 5), rnd.randint(5, 7)
        cost = [[rnd.uniform(-5, 5) for _ in range(m)] for _ in range(n)]
        best = min(sum(cost[i][p[i]] for i in range(n)) for p in itertools.permutations(range(m), n))
        got = hungarian(cost)
        assert len(set(got)) == n
        assert sum(cost[i][got[i]] for i in range(n)) == pytest.approx(best)


def test_best_lineup_respects_eligibility_and_locks():
    slots = {"0": 1, "4": 1, "6": 1, "7": 3, "8": 1}
    cands = [
        {"pid": 1, "eligible": {0, 6, 7}, "value": 3.0, "current": 7, "locked": False},
        {"pid": 2, "eligible": {0, 6, 7}, "value": 0.0, "current": 0, "locked": False},
        {"pid": 3, "eligible": {4, 6, 7}, "value": 2.0, "current": 7, "locked": False},
        {"pid": 4, "eligible": {4, 6, 7}, "value": 5.0, "current": 7, "locked": True},   # game started on the bench
        {"pid": 5, "eligible": {0, 6, 7}, "value": 1.0, "current": 6, "locked": False},
        {"pid": 6, "eligible": {0, 6, 7, 8}, "value": 9.0, "current": 8, "locked": False},  # on IR
    ]
    lineup = best_lineup(cands, slots)
    assert lineup[1] == 0 and lineup[3] == 4 and lineup[4] == 7 and lineup[6] == 8
    assert lineup[5] == 6 and lineup[2] == 7


def test_lineup_check_flags_benched_and_idle_players():
    fake, state = make_state(live_mode="pre")
    m = next(m for m in state.matchups if 1 in (m.home, m.away))
    chk = engine.lineup_check(state, m, 1, 3000, 1)
    text = " ".join(chk["problems"] + chk["minor"])
    names = lambda ids: [state.players[i].name for i in ids]
    for n in names(fake.planted["out_active"]):
        assert n in text and "out (injured)" in text
    for n in names(fake.planted["bench_playing"]) + names(fake.planted["idle_active"]):
        assert n in " ".join(chk["problems"])
    assert chk["fixed"] >= chk["as_set"]
    m2 = next(m for m in state.matchups if 2 in (m.home, m.away))
    assert any("D slot is empty" in p for p in engine.lineup_check(state, m2, 2, 2000, 1)["problems"])


def test_locked_players_are_not_moved_after_games_start():
    fake, state = make_state(live_mode="mixed")
    for team in state.teams.values():
        best = engine.best_lineup_for_day(state, team, state.today_sp)
        for spot in team.roster:
            if engine._is_locked_today(state, spot):
                in_best = spot.player_id in best
                assert in_best == (spot.slot not in (7, 8)), state.players[spot.player_id].name


# --- History ------------------------------------------------------------------------

def test_snapshot_history_roundtrip(tmp_path, monkeypatch):
    _, state = make_state(live_mode="pre")
    results = engine.run_all(state, n=2000, seed=2)
    hist = history.empty(LEAGUE_ID)
    for kind, day, taken in (("start", "2026-12-07", "2026-12-07T10:01:00-05:00"),
                             ("end", "2026-12-07", "2026-12-08T02:31:00-05:00"),
                             ("start", "2026-12-08", "2026-12-08T10:02:00-05:00")):
        history.add_snapshot(hist, {"season": 2027, "kind": kind, "date": day, "taken_at": taken, "period": 10,
                                    "week": engine.week_info(state), "matchups": [history.trim_result(r) for r in results]})
    history.add_snapshot(hist, {"season": 2027, "kind": "start", "date": "2026-12-08", "taken_at": "2026-12-08T10:30:00-05:00",
                                "period": 10, "week": engine.week_info(state), "matchups": [history.trim_result(r) for r in results]})
    p = tmp_path / "h.json"
    history.save(hist, p)
    back = history.load(p)
    assert len(back["snapshots"]) == 3            # the re-run replaced the earlier 12/8 start
    series = history.matchup_series(back, 2027, 10, results[0]["key"])
    assert [s["kind"] for s in series] == ["start", "end", "start"]
    assert series[1]["t"].hour == 23               # end-of-day sits at the end of the day it closes
    json.dumps(back)
