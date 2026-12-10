"""A fake ESPN league for testing, shaped like ESPN's real responses.

The response shapes mirror what ESPN actually returns for fantasy hockey
(checked against live ESPN data): pro schedules keyed by scoring period,
per-game stat entries with statSplitTypeId 5 and empty stats for games a
player sat out, starterStatusByProGame for goalies, and so on.
"""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

SEASON = 2027
LEAGUE_ID = 973227994
DAY1 = date(2026, 9, 29)          # ESPN scoring period 1
TODAY_SP = 71                     # Tue Dec 8 2026
MP = 10                           # matchup period with days 70..76
PRO_TEAMS = [(1, "BOS"), (2, "BUF"), (3, "CGY"), (4, "CHI"), (5, "DET"), (6, "EDM"), (7, "CAR"), (8, "LA"),
             (9, "DAL"), (10, "MTL"), (11, "NJ"), (12, "NYI"), (13, "NYR"), (14, "OTT"), (15, "PHI"),
             (16, "PIT"), (17, "COL"), (18, "SJ"), (19, "STL"), (20, "TB"), (21, "TOR"), (22, "VAN"),
             (23, "WSH"), (25, "ANA"), (26, "FLA"), (27, "NSH"), (28, "WPG"), (29, "CBJ"), (30, "MIN"),
             (37, "VGK"), (124292, "SEA"), (129764, "UTA")]
SCORING = [(13, 2.0), (14, 1.0), (15, 0.5), (38, 0.5), (39, 0.5), (29, 0.1), (31, 0.1), (32, 0.5),
           (1, 4.0), (4, -2.0), (6, 0.2), (7, 3.0), (9, 1.0)]
SLOTS = {"0": 2, "1": 2, "2": 2, "3": 0, "4": 4, "5": 2, "6": 1, "7": 5, "8": 2, "9": 0}
ELIGIBLE = {1: [0, 3, 6, 7, 8], 2: [1, 3, 6, 7, 8], 3: [2, 3, 6, 7, 8], 4: [4, 6, 7, 8], 5: [5, 7, 8]}


def sp_date(sp):
    return DAY1 + timedelta(days=sp - 1)


def ms(dt):
    return int(dt.timestamp() * 1000)


class FakeLeague:
    def __init__(self, seed=7, live_mode="mixed", with_total_live=True):
        self.rng = random.Random(seed)
        self.live_mode = live_mode
        self.with_total_live = with_total_live
        self._make_schedule()
        self._make_players()
        self._make_fantasy()

    # -- NHL schedule ------------------------------------------------------
    def _make_schedule(self):
        rng = self.rng
        self.games = {}  # sp -> list of game dicts
        gid = 401890000
        for sp in range(8, 195):
            teams = [t for t, _ in PRO_TEAMS]
            rng.shuffle(teams)
            n_games = rng.choice([4, 6, 8, 10, 12]) if sp != TODAY_SP else 10
            day_games = []
            for i in range(n_games):
                home, away = teams[2 * i], teams[2 * i + 1]
                d = sp_date(sp)
                start = datetime(d.year, d.month, d.day, 19 + (i % 3), 0, tzinfo=timezone(timedelta(hours=-5)))
                day_games.append({"awayProTeamId": away, "homeProTeamId": home, "id": gid, "date": ms(start),
                                  "scoringPeriodId": sp, "startTimeTBD": False,
                                  "statsOfficial": sp < TODAY_SP, "validForLocking": True})
                gid += 1
            self.games[sp] = day_games
        self.team_games = {}
        for sp, gs in self.games.items():
            for g in gs:
                self.team_games[(g["homeProTeamId"], sp)] = g
                self.team_games[(g["awayProTeamId"], sp)] = g

    def pro_schedule(self):
        teams = []
        for tid, ab in PRO_TEAMS:
            by_sp = {}
            for (team, sp), g in self.team_games.items():
                if team == tid:
                    by_sp[str(sp)] = [g]
            teams.append({"abbrev": ab, "byeWeek": 0, "id": tid, "location": ab, "name": ab,
                          "proGamesByScoringPeriod": by_sp, "universeId": 0})
        teams.append({"abbrev": "FA", "byeWeek": 0, "id": 0, "location": "FA", "name": "FA",
                      "proGamesByScoringPeriod": {}, "universeId": 0})
        return {"display": True, "settings": {"proTeams": teams}}

    # -- Players --------------------------------------------------------------
    def _game_stats(self, p, rng, frac=1.0):
        if p["pos"] == 5:
            sa = rng.randint(18, 40)
            ga = min(sa, int(rng.expovariate(1 / 2.8)))
            r = rng.random()
            w = 1 if r < 0.52 else 0
            otl = 1 if (not w and r < 0.64) else 0
            return {"0": 1, "1": w, "2": int(not w and not otl), "3": sa, "4": ga, "6": sa - ga,
                    "7": int(w and ga == 0), "8": 3600, "9": otl, "30": 1}
        q = p["quality"]
        g = sum(rng.random() < 0.10 * q * frac for _ in range(4))
        a = sum(rng.random() < 0.13 * q * frac for _ in range(5))
        return {"13": g, "14": a, "15": rng.choice([-2, -1, 0, 0, 0, 1, 1, 2]), "16": g + a, "17": rng.choice([0, 0, 0, 2]),
                "29": int(rng.random() * 6 * q * frac), "31": int(rng.random() * 4 * frac), "32": int(rng.random() * 3 * frac),
                "34": 1, "38": int(rng.random() < 0.15 * q * frac), "39": 0, "26": int(1000 * frac)}

    def _make_players(self):
        rng = self.rng
        self.players = {}
        pid = 4000000
        names = iter(f"Player{i:03d}" for i in range(1000))
        for tid, _ in PRO_TEAMS:
            for pos, k in ((1, 4), (2, 4), (3, 4), (4, 7), (5, 3)):
                for _ in range(k):
                    pid += 1
                    self.players[pid] = {"id": pid, "pos": pos, "pro": tid, "name": next(names),
                                         "quality": rng.uniform(0.5, 1.8), "injury": "ACTIVE", "log": []}
        for p in self.players.values():
            team_starter = None
            for sp in range(8, TODAY_SP):
                g = self.team_games.get((p["pro"], sp))
                if not g:
                    continue
                if p["pos"] == 5:
                    goalies = sorted(q["id"] for q in self.players.values() if q["pro"] == p["pro"] and q["pos"] == 5)
                    starter = goalies[0] if rng.random() < 0.65 else goalies[1 + (sp % 2)]
                    played = starter == p["id"]
                else:
                    played = rng.random() < 0.93
                stats = self._game_stats(p, rng) if played else {}
                p["log"].append({"externalId": str(g["id"]), "id": f"05{g['id']}", "proTeamId": p["pro"],
                                 "scoringPeriodId": sp, "seasonId": SEASON, "statSourceId": 0,
                                 "statSplitTypeId": 5, "stats": stats})
            for k in range(40):  # last season
                stats = self._game_stats(p, rng)
                p["log"].append({"externalId": str(300000000 + k), "id": f"05{300000000 + k}", "proTeamId": p["pro"],
                                 "scoringPeriodId": 100 + k, "seasonId": SEASON - 1, "statSourceId": 0,
                                 "statSplitTypeId": 5, "stats": stats})

    def player_json(self, p, top_n=60, totals=True, include_today=True):
        played = [e for e in p["log"] if e["seasonId"] == SEASON]
        prev = [e for e in p["log"] if e["seasonId"] == SEASON - 1]
        entries = sorted(played, key=lambda e: -e["scoringPeriodId"]) + prev
        if include_today and p["id"] in self.today_stats:
            g = self.team_games[(p["pro"], TODAY_SP)]
            entries = [{"externalId": str(g["id"]), "id": f"05{g['id']}", "proTeamId": p["pro"],
                        "scoringPeriodId": TODAY_SP, "seasonId": SEASON, "statSourceId": 0,
                        "statSplitTypeId": 5, "stats": self.today_stats[p["id"]]}] + entries
        stats = entries[:top_n]
        if totals:
            gp = sum(1 for e in played if e["stats"])
            stats += [
                {"id": f"00{SEASON}", "seasonId": SEASON, "scoringPeriodId": 0, "statSourceId": 0, "statSplitTypeId": 0,
                 "stats": {"34": gp, "0": gp if p["pos"] == 5 else 0}},
                {"id": f"10{SEASON}", "seasonId": SEASON, "scoringPeriodId": 0, "statSourceId": 1, "statSplitTypeId": 0,
                 "stats": ({"0": 50, "1": 27, "4": 140, "6": 1300, "7": 3, "9": 6, "30": 50} if p["pos"] == 5 else
                           {"13": 20 * p["quality"], "14": 28 * p["quality"], "29": 180 * p["quality"],
                            "31": 60, "32": 40, "38": 15 * p["quality"], "34": 80})},
            ]
        out = {"id": p["id"], "fullName": p["name"], "defaultPositionId": p["pos"], "eligibleSlots": ELIGIBLE[p["pos"]],
               "proTeamId": p["pro"], "injuryStatus": p["injury"], "injured": p["injury"] != "ACTIVE", "stats": stats}
        if p["pos"] == 5:
            out["starterStatusByProGame"] = self.starter_status.get(p["id"], {})
        return out

    # -- The fantasy league ----------------------------------------------------
    def _make_fantasy(self):
        rng = self.rng
        pool = sorted(self.players.values(), key=lambda p: -p["quality"])
        by_pos = {pos: [p for p in pool if p["pos"] == pos] for pos in (1, 2, 3, 4, 5)}
        self.rosters = {t: [] for t in range(1, 15)}
        need = {1: 3, 2: 3, 3: 3, 4: 6, 5: 3}
        for pos, k in need.items():
            for r in range(k):
                order = list(range(1, 15)) if r % 2 == 0 else list(range(14, 0, -1))
                for t in order:
                    self.rosters[t].append(by_pos[pos].pop(0)["id"])
        # injuries
        team1 = self.rosters[1]
        self.players[team1[0]]["injury"] = "OUT"            # a starter who's out (in an active slot)
        self.players[self.rosters[2][9]]["injury"] = "DAY_TO_DAY"

        # today's games: who's live, final, not started
        today_games = self.games[TODAY_SP]
        self.game_state = {}
        for i, g in enumerate(today_games):
            if self.live_mode == "pre":
                st = ("pre", 0, 0)
            elif self.live_mode == "post":
                st = ("post", 3, 0)
            else:
                st = [("post", 3, 0), ("post", 3, 0), ("in", 2, 600), ("in", 3, 300), ("in", 1, 1100)][i] if i < 5 else ("pre", 0, 0)
            self.game_state[g["id"]] = st

        # goalie starters for today's games
        self.starter_status = {}
        for g in today_games:
            for team in (g["homeProTeamId"], g["awayProTeamId"]):
                goalies = sorted(p["id"] for p in self.players.values() if p["pro"] == team and p["pos"] == 5)
                self.starter_status.setdefault(goalies[0], {})[str(g["id"])] = "CONFIRMED" if g["id"] % 2 else "EXPECTED"

        # today's stats for players in started games
        self.today_stats = {}
        for p in self.players.values():
            g = self.team_games.get((p["pro"], TODAY_SP))
            if not g:
                continue
            state, period, clock = self.game_state[g["id"]]
            if state == "pre":
                continue
            frac = 1.0 if state == "post" else ((period - 1) * 1200 + (1200 - clock)) / 3600
            if p["pos"] == 5:
                if self.starter_status.get(p["id"], {}).get(str(g["id"])):
                    s = self._game_stats(p, rng)
                    if state == "in":
                        s.update({"1": 0, "2": 0, "9": 0, "7": 0, "4": 1, "3": int(29 * frac), "6": int(29 * frac) - 1})
                    self.today_stats[p["id"]] = s
            elif p["injury"] == "ACTIVE" and rng.random() < 0.95:
                self.today_stats[p["id"]] = self._game_stats(p, rng, frac)

        # lineups as set today: best players by quality, ignoring who plays today
        self.lineup = {}
        for t, ids in self.rosters.items():
            ps = sorted((self.players[i] for i in ids), key=lambda p: -p["quality"])
            slots = {}
            counts = {k: v for k, v in SLOTS.items() if k not in ("7", "8")}
            for p in ps:
                placed = None
                for s in [str(x) for x in ELIGIBLE[p["pos"]] if x not in (7, 8)]:
                    if counts.get(s, 0) > 0:
                        counts[s] -= 1
                        placed = int(s)
                        break
                slots[p["id"]] = placed if placed is not None else 7
            self.lineup[t] = slots
        # Plant problems on team 1: bench a forward who plays today and put one in who doesn't
        t1 = self.lineup[1]
        playing = lambda pid: (self.players[pid]["pro"], TODAY_SP) in self.team_games
        idle_active = [pid for pid, s in t1.items() if s in (0, 1, 2) and not playing(pid) and self.players[pid]["injury"] == "ACTIVE"]
        bench_playing = [pid for pid, s in t1.items() if s == 7 and playing(pid) and self.players[pid]["pos"] in (1, 2, 3)]
        self.planted = {"idle_active": idle_active, "bench_playing": bench_playing,
                        "out_active": [pid for pid, s in t1.items() if s not in (7, 8) and self.players[pid]["injury"] == "OUT"]}
        # team 2: leave a D slot empty
        t2 = self.lineup[2]
        d_active = [pid for pid, s in t2.items() if s == 4]
        if d_active:
            t2[d_active[-1]] = 7
            self.planted["empty_d_team2"] = d_active[-1]
        # one player on IR for team 3
        ir = self.rosters[3][-1]
        self.lineup[3][ir] = 8
        self.players[ir]["injury"] = "INJURY_RESERVE"

        # matchups: rotating pairings, two periods (9 final, 10 in progress)
        self.schedule = []
        mid = 100
        for period in (MP - 1, MP):
            teams = list(range(1, 15))
            shift = period % 13
            teams = [teams[0]] + teams[1:][shift:] + teams[1:][:shift]
            for i in range(7):
                home, away = teams[i], teams[13 - i]
                days = range(63, 70) if period == MP - 1 else range(70, TODAY_SP + 1)
                hp = {str(d): round(rng.uniform(15, 45), 1) for d in days}
                ap = {str(d): round(rng.uniform(15, 45), 1) for d in days}
                if period == MP:
                    hp[str(TODAY_SP)] = round(self.team_live(home), 1)
                    ap[str(TODAY_SP)] = round(self.team_live(away), 1)
                hs = {"teamId": home, "totalPoints": round(sum(v for k, v in hp.items() if int(k) < TODAY_SP or period < MP), 1),
                      "pointsByScoringPeriod": hp}
                aw = {"teamId": away, "totalPoints": round(sum(v for k, v in ap.items() if int(k) < TODAY_SP or period < MP), 1),
                      "pointsByScoringPeriod": ap}
                if period == MP and self.with_total_live:
                    hs["totalPointsLive"] = round(sum(hp.values()), 1)
                    aw["totalPointsLive"] = round(sum(ap.values()), 1)
                winner = "UNDECIDED"
                if period < MP:
                    winner = "HOME" if hs["totalPoints"] > aw["totalPoints"] else "AWAY"
                self.schedule.append({"id": mid, "matchupPeriodId": period, "home": hs, "away": aw,
                                      "winner": winner, "playoffTierType": "NONE"})
                mid += 1

    def team_live(self, t):
        from odds.league import Scoring
        sc = Scoring([{"statId": s, "points": p} for s, p in SCORING])
        total = 0.0
        for pid, slot in self.lineup[t].items():
            if slot not in (7, 8) and pid in self.today_stats:
                total += sc.points(self.today_stats[pid], {1: 0, 2: 1, 3: 2, 4: 4, 5: 5}[self.players[pid]["pos"]])
        return total

    def league_json(self, views, sp):
        out = {"gameId": 4, "id": LEAGUE_ID, "scoringPeriodId": TODAY_SP, "seasonId": SEASON, "segmentId": 0,
               "status": {"currentMatchupPeriod": MP, "finalScoringPeriod": 194, "firstScoringPeriod": 1,
                          "latestScoringPeriod": TODAY_SP, "isActive": True}}
        if "mSettings" in views:
            out["settings"] = {
                "name": "Test Hockey League",
                "rosterSettings": {"lineupSlotCounts": SLOTS, "lineupLocktimeType": "INDIVIDUAL_GAME"},
                "scheduleSettings": {"matchupPeriods": {str(k): [k] for k in range(1, 23)}, "matchupPeriodCount": 22},
                "scoringSettings": {"scoringType": "H2H_POINTS", "scoringItems": [
                    {"statId": s, "points": p, "isReverseItem": False, "leagueRanking": 0, "leagueTotal": 0}
                    for s, p in SCORING]}}
        if "mTeam" in views or "mRoster" in views:
            teams = []
            for t in range(1, 15):
                team = {"id": t, "abbrev": f"T{t}", "location": f"Team", "nickname": f"Number {t}", "name": f"Team Number {t}"}
                if "mRoster" in views:
                    entries = []
                    for pid in self.rosters[t]:
                        p = self.players[pid]
                        g = self.team_games.get((p["pro"], TODAY_SP))
                        locked = bool(g and self.game_state[g["id"]][0] != "pre")
                        entries.append({"injuryStatus": p["injury"], "lineupSlotId": self.lineup[t][pid], "playerId": pid,
                                        "playerPoolEntry": {"id": pid, "lineupLocked": locked, "onTeamId": t,
                                                            "player": self.player_json(p, top_n=1, totals=False)}})
                    team["roster"] = {"entries": entries}
                teams.append(team)
            out["teams"] = teams
        if "mMatchupScore" in views:
            out["schedule"] = self.schedule
        return out

    def scoreboard(self):
        events = []
        for g in self.games[TODAY_SP]:
            st, period, clock = self.game_state[g["id"]]
            hg, ag = (self.rng.randint(0, 4), self.rng.randint(0, 4)) if st != "pre" else (0, 0)
            events.append({"id": str(g["id"]), "date": "", "status": {
                "clock": float(clock), "displayClock": f"{clock // 60}:{clock % 60:02d}", "period": period,
                "type": {"state": st, "completed": st == "post", "shortDetail": st}},
                "competitions": [{"competitors": [
                    {"homeAway": "home", "id": str(g["homeProTeamId"]), "score": str(hg)},
                    {"homeAway": "away", "id": str(g["awayProTeamId"]), "score": str(ag)}]}]})
        return {"events": events}

    # -- Transport: answers the same URLs the real code requests ---------------
    def transport(self, url, params, headers):
        parts = urlsplit(url)
        params = dict(params or [])
        flt = json.loads(headers.get("x-fantasy-filter", "null") or "null")
        path = parts.path
        if parts.hostname == "site.api.espn.com":
            return self.scoreboard()
        if path.endswith("/seasons"):
            return [{"id": SEASON, "startDate": ms(datetime(2026, 7, 7, tzinfo=timezone.utc)), "active": True,
                     "currentScoringPeriod": {"id": TODAY_SP}},
                    {"id": SEASON - 1, "startDate": ms(datetime(2025, 7, 7, tzinfo=timezone.utc)), "active": True}]
        if path.endswith(f"/seasons/{SEASON}"):
            return self.pro_schedule()
        if "/leaguedefaults/" in path:
            pf = (flt or {}).get("players", {})
            top = (pf.get("filterStatsForTopScoringPeriodIds") or {}).get("value", 60)
            totals = bool((pf.get("filterStatsForTopScoringPeriodIds") or {}).get("additionalValue"))
            if "filterIds" in pf:
                ids = pf["filterIds"]["value"]
                return {"players": [{"id": i, "player": self.player_json(self.players[i], top, totals)} for i in ids if i in self.players]}
            if "filterSlotIds" not in pf and "limit" in pf:
                ps = sorted(self.players.values(), key=lambda p: -p["quality"])[:pf["limit"]]
                return {"players": [{"id": p["id"], "player": self.player_json(p, 1, totals)} for p in ps]}
            if "filterSlotIds" in pf:
                return {"players": [{"id": p["id"], "player": self.player_json(p, 1, totals)}
                                    for p in self.players.values() if p["pos"] == 5]}
        if f"/leagues/{LEAGUE_ID}" in path:
            return self.league_json(set(self.last_views), params.get("scoringPeriodId"))
        raise AssertionError(f"unexpected URL {url}")


def url_params(params):
    return list(params.items()) if isinstance(params, dict) else list(params or [])


def install(fake: FakeLeague):
    """Route odds.espn reads to the fake league."""
    from odds import espn

    def transport(url, params, headers):
        plist = url_params(params) if not isinstance(params, list) else params
        fake.last_views = [v for k, v in plist if k == "view"]
        return fake.transport(url, dict(plist), headers)
    espn.set_transport(transport)
