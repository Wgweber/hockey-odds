"""Where each NHL game stands right now (not started, in progress, final)."""

from __future__ import annotations

from dataclasses import dataclass

REGULATION_SECONDS = 3600.0


@dataclass
class GameLive:
    state: str          # "pre", "in" or "post"
    frac_left: float    # share of regulation still to play (1.0 before puck drop)
    home_goals: int = 0
    away_goals: int = 0
    period: int = 0
    detail: str = ""

    @property
    def in_overtime(self) -> bool:
        return self.state == "in" and self.period >= 4


def _clock_seconds(status: dict) -> float:
    clock = status.get("clock")
    if isinstance(clock, (int, float)):
        return float(clock)
    disp = str(status.get("displayClock") or "0:00")
    try:
        mins, secs = disp.split(":")
        return int(mins) * 60 + float(secs)
    except ValueError:
        return 0.0


def frac_left(period: int, clock_seconds: float) -> float:
    if period <= 0:
        return 1.0
    if period >= 4:          # overtime or shootout: nearly done
        return 0.03 if period == 4 else 0.01
    elapsed = (period - 1) * 1200.0 + (1200.0 - min(1200.0, max(0.0, clock_seconds)))
    return max(0.0, (REGULATION_SECONDS - elapsed) / REGULATION_SECONDS)


def parse_scoreboard(sb: dict) -> dict:
    """ESPN NHL scoreboard JSON -> {game id: GameLive}."""
    out = {}
    for ev in (sb or {}).get("events", []):
        status = ev.get("status") or {}
        stype = status.get("type") or {}
        state = stype.get("state", "pre")
        period = int(status.get("period") or 0)
        comp = (ev.get("competitions") or [{}])[0]
        goals = {"home": 0, "away": 0}
        for c in comp.get("competitors", []):
            try:
                goals[c.get("homeAway", "home")] = int(c.get("score") or 0)
            except (TypeError, ValueError):
                pass
        if state == "post" or stype.get("completed"):
            fl, state = 0.0, "post"
        elif state == "in":
            fl = max(0.005, frac_left(period, _clock_seconds(status)))
        else:
            fl = 1.0
        out[str(ev.get("id"))] = GameLive(state, fl, goals["home"], goals["away"], period,
                                          stype.get("shortDetail") or stype.get("detail") or "")
    return out


def guess_from_clock(start_ms: int, official: bool, now_ms: int) -> GameLive:
    """Fallback when the scoreboard isn't available: judge by start time."""
    if official:
        return GameLive("post", 0.0)
    if not start_ms or now_ms < start_ms:
        return GameLive("pre", 1.0)
    elapsed = now_ms - start_ms
    if elapsed > 3.25 * 3600 * 1000:
        return GameLive("post", 0.0)
    return GameLive("in", max(0.02, 1.0 - elapsed / (2.6 * 3600 * 1000)))
