"""Where saved odds live: JSON files on the repo's "odds-data" branch.

Keeping them on their own branch means saving a point never restarts the
website (Streamlit only watches the main branch). Each matchup week has one
file holding every saved point for that week plus each matchup's latest full
result. Writes go through GitHub's API and retry if someone else (the hourly
job, another button press) saved at the same moment.

The only GitHub address this writes to is api.github.com, and only files
under data/ on the odds-data branch of this one repository.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

import requests

BRANCH = "odds-data"
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
_ALLOWED = {"api.github.com", "raw.githubusercontent.com"}
_lock = threading.Lock()


class StoreError(RuntimeError):
    pass


def week_path(season: int, period: int) -> str:
    return f"data/{season}-{int(period):02d}.json"


INDEX = "data/index.json"


class Store:
    """Reads and writes the saved-odds files.

    repo: "owner/name". token: a GitHub token that can write this repo's
    contents (without one the store is read-only). local_dir: keep the files
    in a local folder instead (tests, running on your own computer).
    """

    def __init__(self, repo: str = "", token: Optional[str] = None, local_dir: Optional[str] = None):
        self.repo, self.token = repo, token
        self.local = Path(local_dir) if local_dir else None

    @property
    def can_write(self) -> bool:
        return bool(self.local or (self.repo and self.token))

    # -- low level ------------------------------------------------------------
    def _http(self, method: str, url: str, **kw):
        if urlsplit(url).hostname not in _ALLOWED:
            raise ValueError(f"Blocked: {url}")
        headers = kw.pop("headers", {})
        headers.setdefault("Accept", "application/vnd.github+json")
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return requests.request(method, url, headers=headers, timeout=20, **kw)

    def _get(self, path: str):
        """(data or None, sha or None)."""
        if self.local:
            f = self.local / path
            return (json.loads(f.read_text()), None) if f.exists() else (None, None)
        if not self.token:
            r = self._http("GET", f"{RAW}/{self.repo}/{BRANCH}/{path}", headers={"Accept": "*/*"})
            if r.status_code == 404:
                return None, None
            if r.status_code != 200:
                raise StoreError(f"GitHub returned {r.status_code} reading {path}")
            return r.json(), None
        r = self._http("GET", f"{API}/repos/{self.repo}/contents/{path}", params={"ref": BRANCH})
        if r.status_code == 404:
            return None, None
        if r.status_code != 200:
            raise StoreError(f"GitHub returned {r.status_code} reading {path}")
        body = r.json()
        return json.loads(base64.b64decode(body["content"]).decode("utf-8")), body["sha"]

    def _ensure_branch(self):
        r = self._http("GET", f"{API}/repos/{self.repo}/git/ref/heads/{BRANCH}")
        if r.status_code == 200:
            return
        main = self._http("GET", f"{API}/repos/{self.repo}")
        default = main.json().get("default_branch", "main")
        ref = self._http("GET", f"{API}/repos/{self.repo}/git/ref/heads/{default}")
        if ref.status_code != 200:
            raise StoreError(f"Couldn't find the {default} branch ({ref.status_code})")
        made = self._http("POST", f"{API}/repos/{self.repo}/git/refs",
                          json={"ref": f"refs/heads/{BRANCH}", "sha": ref.json()["object"]["sha"]})
        if made.status_code not in (201, 422):     # 422: someone else just made it
            raise StoreError(f"Couldn't create the {BRANCH} branch ({made.status_code})")

    def _put(self, path: str, data, sha: Optional[str], message: str) -> int:
        text = json.dumps(data, separators=(",", ":"), sort_keys=True)
        if self.local:
            f = self.local / path
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(text)
            os.replace(tmp, f)
            return 200
        body = {"message": message, "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
                "branch": BRANCH}
        if sha:
            body["sha"] = sha
        return self._http("PUT", f"{API}/repos/{self.repo}/contents/{path}", json=body).status_code

    # -- public ---------------------------------------------------------------
    def read(self, path: str):
        return self._get(path)[0]

    def update(self, path: str, change: Callable, message: str):
        """Read a file, apply change(data) -> new data, write it back.
        Retries when another writer got there first."""
        if not self.can_write:
            raise StoreError("Saving needs a GitHub token (see README).")
        with _lock:
            for attempt in range(6):
                data, sha = self._get(path)
                new = change(data)
                if new is None:
                    return data
                status = self._put(path, new, sha, message)
                if status in (200, 201):
                    return new
                if status == 404 and not self.local:
                    self._ensure_branch()
                    continue
                if status in (409, 422):      # file changed underneath us
                    time.sleep(0.5 + attempt)
                    continue
                raise StoreError(f"GitHub returned {status} saving {path}")
        raise StoreError(f"Couldn't save {path} after several tries")


def compact(result: dict) -> list:
    """The few numbers a graph point needs."""
    return [round(result.get("home_win", 0), 4), round(result.get("away_win", 0), 4), round(result.get("tie", 0), 4),
            round(result["home"]["score"], 1), round((result.get("away") or {}).get("score", 0), 1)]


def _ts(iso: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(iso).timestamp()


def save_point(store: Store, season: int, period: int, week: dict, league_name: str, kind: str,
               when_iso: str, results: list, date: Optional[str] = None,
               run_iso: Optional[str] = None) -> None:
    """Add one point (any number of matchups) to the week's file, and keep each
    matchup's newest full result.

    when_iso is where the point sits on the graph; run_iso is when the odds
    were actually worked out (an end-of-day point is drawn at 11:59 PM but may
    have been worked out the next morning). "Newest" always goes by run_iso."""
    run_iso = run_iso or when_iso
    results = [r for r in results if not r.get("bye")]
    path = week_path(season, period)

    def change(data):
        data = data or {"season": season, "period": period, "points": [], "latest": {}}
        data["week"], data["league_name"] = week, league_name
        point = {"t": when_iso, "kind": kind, "m": {r["key"]: compact(r) for r in results}}
        if date:
            point["date"] = date
        data["points"].append(point)
        data["points"].sort(key=lambda p: p["t"])
        for r in results:
            old = data["latest"].get(r["key"])
            if old is None or _ts(old["at"]) <= _ts(run_iso):
                data["latest"][r["key"]] = {"at": run_iso, "kind": kind, "result": r}
        return data

    store.update(path, change, f"Save {kind} odds")

    week_brief = {k: v for k, v in week.items() if k != "today"}

    def index_change(idx):
        idx = idx or {"weeks": {}}
        key = f"{season}-{int(period):02d}"
        if idx["weeks"].get(key) == week_brief and idx.get("league_name") == league_name:
            return None
        idx["weeks"][key] = week_brief
        idx["league_name"] = league_name
        return idx

    store.update(INDEX, index_change, "Update week list")


def store_from_env(secrets: Optional[dict] = None) -> Store:
    secrets = secrets or {}
    local = os.environ.get("ODDS_LOCAL_STORE")
    if local:
        return Store(local_dir=local)
    repo = secrets.get("GITHUB_REPO") or os.environ.get("GITHUB_REPOSITORY") or os.environ.get("ODDS_REPO", "")
    token = secrets.get("GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    from config import GITHUB_REPO
    return Store(repo or GITHUB_REPO, token)
