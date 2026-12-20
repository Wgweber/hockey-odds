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

from odds import engine, espn  # noqa: E402
from odds import store as store_mod  # noqa: E402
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
    """No POST/PUT/PATCH/DELETE, no sessions or cookies, outside the GitHub odds store."""
    for path in list((ROOT / "odds").glob("*.py")) + [ROOT / "app.py", ROOT / "snapshot.py"]:
        if path.name == "store.py":
            src = path.read_text()
            assert "espn" not in src.lower().replace("espn's", "")
            continue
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


# --- Saved points ---------------------------------------------------------------

def test_save_points_local(tmp_path):
    _, state = make_state(live_mode="pre")
    results = engine.run_all(state, n=2000, seed=2)
    st_ = store_mod.Store(local_dir=str(tmp_path))
    wk = engine.week_info(state)
    store_mod.save_point(st_, 2027, 10, wk, state.name, "start", "2026-12-08T10:05:00-05:00", results, date="2026-12-08")
    store_mod.save_point(st_, 2027, 10, wk, state.name, "run", "2026-12-08T19:40:00-05:00", results[:1])
    store_mod.save_point(st_, 2027, 10, wk, state.name, "hourly", "2026-12-08T19:00:00-05:00", results)
    data = st_.read(store_mod.week_path(2027, 10))
    assert [p["kind"] for p in data["points"]] == ["start", "hourly", "run"]
    k0, k1 = results[0]["key"], results[1]["key"]
    assert data["latest"][k0]["kind"] == "run" and data["latest"][k1]["kind"] == "hourly"
    assert st_.read(store_mod.INDEX)["weeks"]["2027-10"]["first"] == wk["first"]
    json.dumps(data)


class FakeGitHub:
    """Enough of GitHub's contents API to test saving, including a write
    clash with another saver."""

    def __init__(self, clash_once=True):
        self.files, self.branch, self.clash = {}, False, clash_once

    def __call__(self, method, url, **kw):
        import base64, hashlib

        class R:
            def __init__(s, code, body=None):
                s.status_code, s._b = code, body or {}

            def json(s):
                return s._b
        if "/git/ref/heads/odds-data" in url:
            return R(200 if self.branch else 404)
        if url.endswith("/repos/o/r"):
            return R(200, {"default_branch": "main"})
        if "/git/ref/heads/main" in url:
            return R(200, {"object": {"sha": "abc"}})
        if url.endswith("/git/refs"):
            self.branch = True
            return R(201)
        path = url.split("/contents/")[1]
        if method == "GET":
            if path not in self.files:
                return R(404)
            text = self.files[path]
            return R(200, {"content": base64.b64encode(text.encode()).decode(), "sha": hashlib.sha1(text.encode()).hexdigest()})
        if method == "PUT":
            if not self.branch:
                return R(404)
            body = kw["json"]
            cur = self.files.get(path)
            if cur is not None and body.get("sha") != hashlib.sha1(cur.encode()).hexdigest():
                return R(409)
            if self.clash and cur is not None:      # someone else saves first
                self.clash = False
                d = json.loads(cur)
                d["points"].append({"t": "2026-12-08T19:00:00-05:00", "kind": "hourly", "m": {}})
                self.files[path] = json.dumps(d)
                return R(409)
            self.files[path] = base64.b64decode(body["content"]).decode()
            return R(201)


def test_save_points_github_api_handles_new_branch_and_clash(monkeypatch):
    gh = FakeGitHub()
    st_ = store_mod.Store("o/r", "token")
    monkeypatch.setattr(st_, "_http", gh)
    monkeypatch.setattr(store_mod.time, "sleep", lambda s: None)
    r = {"key": "10:1:2", "home": {"score": 1.0}, "away": {"score": 2.0}, "home_win": 0.4, "away_win": 0.6, "tie": 0}
    store_mod.save_point(st_, 2027, 10, {"first": "2026-12-07"}, "L", "start", "2026-12-08T10:00:00-05:00", [r])
    store_mod.save_point(st_, 2027, 10, {"first": "2026-12-07"}, "L", "run", "2026-12-08T20:00:00-05:00", [r])
    data = json.loads(gh.files["data/2027-10.json"])
    assert [p["kind"] for p in data["points"]] == ["start", "hourly", "run"]   # the other saver's point kept
    assert data["latest"]["10:1:2"]["kind"] == "run"


def test_store_only_talks_to_github():
    st_ = store_mod.Store("o/r", "t")
    with pytest.raises(ValueError):
        st_._http("GET", "https://lm-api-reads.fantasy.espn.com/x")


def test_hourly_window(monkeypatch):
    import snapshot
    from datetime import datetime
    from odds.timeutil import ET

    def sb(states, starts):
        return {"events": [{"date": s, "status": {"type": {"state": st}}} for st, s in zip(states, starts)]}
    starts = ["2026-12-08T22:00Z", "2026-12-09T00:00Z", "2026-12-09T03:00Z"]   # 5, 7, 10 PM Eastern
    boards = {}
    monkeypatch.setattr(snapshot.espn, "scoreboard", lambda d: boards.get(d, {"events": []}))
    boards["20261208"] = sb(["pre", "pre", "pre"], starts)
    assert not snapshot.games_on_now(datetime(2026, 12, 8, 16, 0, tzinfo=ET))
    assert snapshot.games_on_now(datetime(2026, 12, 8, 17, 0, tzinfo=ET))     # 5:00 run, puck drop pending
    boards["20261208"] = sb(["post", "pre", "pre"], starts)
    assert snapshot.games_on_now(datetime(2026, 12, 8, 18, 0, tzinfo=ET))     # gap between games
    boards["20261208"] = sb(["post", "post", "in"], starts)
    assert snapshot.games_on_now(datetime(2026, 12, 9, 0, 0, tzinfo=ET))      # past midnight, late game on
    boards["20261208"] = sb(["post", "post", "post"], starts)
    assert not snapshot.games_on_now(datetime(2026, 12, 9, 1, 0, tzinfo=ET))  # all done


def test_best_lineups_until_first_game_then_as_set():
    fake, pre = make_state(live_mode="pre")
    assert not engine.lineups_locked(pre)
    m = next(m for m in pre.matchups if 1 in (m.home, m.away))
    side = "home_win" if m.home == 1 else "away_win"
    chk = engine.lineup_check(pre, m, 1, 4000, 3)
    main = engine.simulate_matchup(pre, m, 4000, 3)[side]
    assert chk["fixed"] > chk["as_set"]
    assert main == pytest.approx(chk["fixed"])      # before lock: odds assume the best lineup
    _, live = make_state(live_mode="mixed")
    assert engine.lineups_locked(live)
    m = next(m for m in live.matchups if 1 in (m.home, m.away))
    t1 = live.teams[1]
    as_set = engine.today_lineup(live, t1)
    assert engine.simulate_matchup(live, m, 3000, 4)[side] == engine.simulate_matchup(live, m, 3000, 4, {1: as_set})[side]


def test_goalie_bad_starts_count_as_zero_until_locked():
    class Bad:
        mu, resid = -1.0, np.array([-6.0, -2.0, 0.0, 3.0, 5.0])
    free = Contribution(9, 72, 1.0, 1.0, floor_zero=True)
    locked = Contribution(9, 72, 1.0, 1.0)
    a = sample_contribution(free, Bad, 20000, 1, {})
    b = sample_contribution(locked, Bad, 20000, 1, {})
    assert a.min() >= 0 and b.min() < 0 and a.mean() > b.mean()
    _, pre = make_state(live_mode="pre")
    goalie_contribs = [c for t in pre.teams.values() for c in engine.team_contributions(pre, t, engine.today_lineup(pre, t))
                       if pre.players[c.pid].pos == 5]
    assert goalie_contribs and all(c.floor_zero for c in goalie_contribs)
    _, live = make_state(live_mode="mixed")
    today = [c for t in live.teams.values() for c in engine.team_contributions(live, t, engine.today_lineup(live, t))
             if live.players[c.pid].pos == 5 and c.sp == live.today_sp]
    assert today and not any(c.floor_zero for c in today)


def test_late_end_of_day_save_closes_yesterday(tmp_path, monkeypatch):
    """GitHub ran the 2:30 AM save at 8:30 AM: it must still be 'end of yesterday',
    drawn at 11:59 PM yesterday, and must not outrank later runs."""
    import os
    import snapshot
    from datetime import datetime
    from odds.timeutil import ET
    monkeypatch.setenv("ODDS_LOCAL_STORE", str(tmp_path))
    fake = FakeLeague(live_mode="pre")
    install(fake)
    monkeypatch.setattr(snapshot, "now_et", lambda: datetime(2026, 12, 9, 8, 30, tzinfo=ET))
    monkeypatch.setattr(sys, "argv", ["snapshot.py", "end", "--sims", "1000"])
    assert snapshot.main() == 0
    st_ = store_mod.Store(local_dir=str(tmp_path))
    data = st_.read(store_mod.week_path(2027, 10))
    end = [p for p in data["points"] if p["kind"] == "end"][0]
    assert end["date"] == "2026-12-08" and end["t"].startswith("2026-12-08T23:59")
    assert all(v["at"].startswith("2026-12-09T08:30") for v in data["latest"].values())
    # a later simulation run is newer than that save
    r = next(iter(data["latest"].values()))["result"]
    store_mod.save_point(st_, 2027, 10, data["week"], "L", "run", "2026-12-09T19:00:00-05:00", [r])
    assert st_.read(store_mod.week_path(2027, 10))["latest"][r["key"]]["kind"] == "run"


def test_start_or_end_save_skipped_once_games_start(monkeypatch):
    import snapshot
    from datetime import datetime
    from odds.timeutil import ET
    install(FakeLeague(live_mode="mixed"))
    monkeypatch.setattr(snapshot, "now_et", lambda: datetime(2026, 12, 8, 21, 0, tzinfo=ET))
    for kind in ("start", "end"):
        monkeypatch.setattr(sys, "argv", ["snapshot.py", kind])
        assert snapshot.main() == 0      # skipped, nothing saved, no error
