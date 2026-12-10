"""The saved start-of-day and end-of-day odds (data/history.json)."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, time
from pathlib import Path

from .timeutil import ET

HISTORY_PATH = Path(os.environ.get("ODDS_HISTORY_PATH") or Path(__file__).resolve().parent.parent / "data" / "history.json")
END_OF_DAY = time(23, 59)


def empty(league_id: int = 0) -> dict:
    return {"version": 1, "league_id": league_id, "snapshots": []}


def load(path: Path = HISTORY_PATH) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("snapshots", [])
        return data
    except (FileNotFoundError, json.JSONDecodeError):
        return empty()


def save(hist: dict, path: Path = HISTORY_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(hist, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def has_snapshot(hist: dict, season: int, kind: str, day: str) -> bool:
    return any(s.get("season") == season and s.get("kind") == kind and s.get("date") == day
               for s in hist.get("snapshots", []))


def add_snapshot(hist: dict, snap: dict) -> dict:
    hist["snapshots"] = [s for s in hist.get("snapshots", [])
                         if not (s.get("season") == snap["season"] and s.get("kind") == snap["kind"]
                                 and s.get("date") == snap["date"])]
    hist["snapshots"].append(snap)
    hist["snapshots"].sort(key=lambda s: (s.get("season", 0), s.get("date", ""), s.get("kind") != "start"))
    return hist


def trim_result(r: dict) -> dict:
    """Keep what the site shows; drop bulky internals."""
    keep = {k: r[k] for k in ("key", "period", "home", "away", "home_win", "away_win", "tie",
                              "home_proj", "away_proj", "home_p10", "home_p90", "away_p10",
                              "away_p90", "final", "left", "tier", "bye") if k in r}
    lineup = {}
    for side, chk in (r.get("lineup") or {}).items():
        lineup[side] = {k: chk.get(k) for k in ("problems", "minor", "info", "as_set", "fixed", "playing_today")}
    keep["lineup"] = lineup
    for k, v in list(keep.items()):
        if isinstance(v, float):
            keep[k] = round(v, 4)
    return keep


def point_time(snap: dict) -> datetime:
    """Where a snapshot sits on the graph: start-of-day saves at the time
    they were taken, end-of-day saves at the end of the day they close."""
    if snap.get("kind") == "end":
        d = datetime.fromisoformat(snap["date"]).date()
        return datetime.combine(d, END_OF_DAY, tzinfo=ET)
    return datetime.fromisoformat(snap["taken_at"]).astimezone(ET)


def matchup_series(hist: dict, season: int, period: int, key: str) -> list:
    out = []
    for s in hist.get("snapshots", []):
        if s.get("season") != season or s.get("period") != period:
            continue
        for r in s.get("matchups", []):
            if r.get("key") == key and not r.get("bye"):
                out.append({"t": point_time(s), "kind": s["kind"], "date": s["date"], "result": r})
    out.sort(key=lambda x: x["t"])
    return out


def weeks(hist: dict, season: int) -> dict:
    """period -> week info, for every matchup period that has saved odds."""
    out = {}
    for s in hist.get("snapshots", []):
        if s.get("season") == season and s.get("week"):
            out[s["period"]] = s["week"]
    return out


def latest_snapshot(hist: dict, season: int, period: int):
    snaps = [s for s in hist.get("snapshots", []) if s.get("season") == season and s.get("period") == period]
    return max(snaps, key=point_time) if snaps else None
