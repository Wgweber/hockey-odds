"""Read-only access to ESPN's public fantasy hockey data.

EVERY request this project makes goes through get_json() below, and that
function can only do one thing: an HTTP GET (a read) to one of ESPN's
read-only data addresses. It sends no login, no cookies and no account
details, and it refuses any other address. Nothing in this project can
change anything in your league.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import requests

# The only places this project will ever request data from.
READ_ONLY_HOSTS = frozenset({
    "lm-api-reads.fantasy.espn.com",  # ESPN fantasy data (read-only mirror)
    "site.api.espn.com",              # ESPN's public NHL scoreboard
})

FANTASY = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fhl"
SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard"

_HEADERS = {"Accept": "application/json", "User-Agent": "hockey-matchup-odds/1.0 (read-only)"}

# Tests can swap in a function that returns saved responses instead of
# calling ESPN. It receives (url, params, headers) and returns parsed JSON.
_transport: Optional[Callable[[str, Any, dict], Any]] = None


class ESPNError(RuntimeError):
    """ESPN could not be reached or returned an error."""


class LeagueNotPublic(ESPNError):
    """ESPN refused to show the league without a login."""


def set_transport(fn: Optional[Callable[[str, Any, dict], Any]]) -> None:
    global _transport
    _transport = fn


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in READ_ONLY_HOSTS:
        raise ValueError(f"Blocked: {url} is not one of ESPN's read-only data addresses.")


def get_json(url: str, params: Any = None, fantasy_filter: Optional[dict] = None,
             timeout: float = 30, retries: int = 2) -> Any:
    """Read JSON from ESPN with a plain GET. No cookies, no login, no writes."""
    _check_url(url)
    headers = dict(_HEADERS)
    if fantasy_filter is not None:
        headers["x-fantasy-filter"] = json.dumps(fantasy_filter, separators=(",", ":"))
    if _transport is not None:
        return _transport(url, params, headers)

    last_error = None
    for attempt in range(retries + 1):
        try:
            # requests.get: a one-off read with no session, so no cookies are
            # ever stored or sent. Redirects are not followed, so the request
            # can't be bounced to some other site.
            resp = requests.get(url, params=params, headers=headers, timeout=timeout,
                                allow_redirects=False)
        except requests.RequestException as exc:  # network trouble
            last_error = exc
        else:
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 401:
                raise LeagueNotPublic(
                    "ESPN says this league isn't viewable to the public. The league "
                    "manager can turn on League Settings > Basic Settings > "
                    "'Make League Viewable to Public'.")
            if resp.status_code == 404:
                raise ESPNError(f"ESPN couldn't find {url} (HTTP 404). Check the league ID.")
            last_error = ESPNError(f"ESPN returned HTTP {resp.status_code}")
            if resp.status_code not in (429, 500, 502, 503, 504):
                break
        if attempt < retries:
            time.sleep(2.0 * (attempt + 1))
    raise ESPNError(f"Couldn't read data from ESPN: {last_error}")


# ---------------------------------------------------------------------------
# The specific reads the site needs
# ---------------------------------------------------------------------------

def seasons() -> list:
    return get_json(f"{FANTASY}/seasons")


def current_season(now_ms: Optional[int] = None) -> int:
    """ESPN names a hockey season by the year it ends (2026-27 -> 2027)."""
    now_ms = now_ms or int(time.time() * 1000)
    started = [s for s in seasons() if s.get("startDate", 0) <= now_ms]
    if not started:
        raise ESPNError("ESPN didn't list a current fantasy hockey season.")
    return max(int(s["id"]) for s in started)


def league(season: int, league_id: int, views: list, scoring_period: Optional[int] = None,
           fantasy_filter: Optional[dict] = None) -> dict:
    params = [("view", v) for v in views]
    if scoring_period is not None:
        params.append(("scoringPeriodId", scoring_period))
    url = f"{FANTASY}/seasons/{season}/segments/0/leagues/{league_id}"
    return get_json(url, params=params, fantasy_filter=fantasy_filter)


def pro_schedule(season: int) -> dict:
    """Every NHL team's games, grouped by ESPN scoring period (one per day)."""
    return get_json(f"{FANTASY}/seasons/{season}", params=[("view", "proTeamSchedules_wl")])


def players(season: int, player_ids: list, scoring_period: int, recent_games: int = 60,
            batch: int = 100, with_totals: bool = True) -> list:
    """Game-by-game stats for specific players (public player data, no league needed)."""
    url = f"{FANTASY}/seasons/{season}/segments/0/leaguedefaults/1"
    out = []
    ids = sorted({int(i) for i in player_ids})
    for start in range(0, len(ids), batch):
        chunk = ids[start:start + batch]
        flt = {"players": {
            "filterIds": {"value": chunk},
            "limit": len(chunk),
            "sortPercOwned": {"sortPriority": 1, "sortAsc": False},  # ESPN requires a sort with a limit
            "filterStatsForTopScoringPeriodIds": {
                "value": recent_games,
                "additionalValue": [f"00{season}", f"10{season}", f"00{season - 1}"] if with_totals else [],
            },
        }}
        data = get_json(url, params=[("view", "kona_player_info"), ("scoringPeriodId", scoring_period)],
                        fantasy_filter=flt)
        out.extend(data.get("players", []))
    return out


def players_live(season: int, player_ids: list, scoring_period: int) -> list:
    """Just each player's latest game (today's, while it's being played)."""
    return players(season, player_ids, scoring_period, recent_games=1, with_totals=False)


def goalies(season: int, scoring_period: int) -> list:
    """All NHL goalies, for ESPN's confirmed/expected starter info."""
    url = f"{FANTASY}/seasons/{season}/segments/0/leaguedefaults/1"
    flt = {"players": {
        "filterSlotIds": {"value": [5]},
        "limit": 250,
        "sortPercOwned": {"sortPriority": 1, "sortAsc": False},
        "filterStatsForTopScoringPeriodIds": {"value": 1, "additionalValue": [f"00{season}"]},
    }}
    data = get_json(url, params=[("view", "kona_player_info"), ("scoringPeriodId", scoring_period)],
                    fantasy_filter=flt)
    return data.get("players", [])


def scoreboard(yyyymmdd: str) -> dict:
    """Live status of each NHL game on a date (US Eastern date)."""
    return get_json(SCOREBOARD, params=[("dates", yyyymmdd)])
