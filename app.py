"""The website: live win chances for every matchup in the league.

Run locally with:  streamlit run app.py
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from config import LEAGUE_ID, LIVE_DATA_SECONDS, SIMULATIONS
from odds import engine, espn
from odds.store import INDEX, StoreError, save_point, store_from_env, week_path
from odds.timeutil import ET, fmt_time, now_et

st.set_page_config(page_title="Matchup odds", layout="centered")

st.markdown("""
<style>
html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] { background: #fff; color: #000; }
#MainMenu, footer, [data-testid="stToolbar"], [data-testid="stDecoration"], [data-testid="stStatusWidget"] { display: none !important; }
.block-container { padding-top: 2rem; max-width: 760px; }
h1, h2, h3, p, li, span, label, div { color: #000; }
a { color: #000; text-decoration: underline; }
.stButton > button { background: #fff; color: #000; border: 1px solid #000; border-radius: 0; box-shadow: none; }
.stButton > button:hover, .stButton > button:focus, .stButton > button:active { background: #000; color: #fff; border-color: #000; }
.stButton > button:hover p, .stButton > button:focus p, .stButton > button:active p { color: #fff; }
[class*="st-key-card-"] { border: 1px solid #000 !important; border-radius: 0 !important; }
[data-testid="stSelectbox"] * { border-radius: 0 !important; }
[data-testid="stSelectbox"] div, [data-testid="stExpander"] * { border-color: #000 !important; }
table.mu, table.mu tr, table.mu td, table.mu th { border: none !important; background: #fff !important; }
[data-testid="stExpander"] details { border: 1px solid #000 !important; border-radius: 0 !important; }
[data-testid="stAlert"] { background: #fff !important; border: 1px solid #000 !important; border-radius: 0 !important; color: #000 !important; }
[data-testid="stAlert"] svg { fill: #000 !important; color: #000 !important; }
div[data-baseweb="select"] > div { border-radius: 0 !important; border-color: #000 !important; background: #fff !important; }
table.mu { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; margin: 0 0 .4rem 0; }
table.mu th { font-weight: 400; font-size: .8rem; text-align: right; border-bottom: 1px solid #000 !important; padding: 2px 6px; }
table.mu th:first-child, table.mu td:first-child { text-align: left; padding-left: 0; }
table.mu td { text-align: right; padding: 4px 6px; font-size: 1rem; }
table.mu td.win { font-weight: 700; font-size: 1.15rem; }
table.mu tr.lead td.name { font-weight: 700; }
.small { font-size: .85rem; }
.check-team { font-weight: 700; margin-top: .4rem; }
ul.check { margin: .1rem 0 .3rem 1.1rem; padding: 0; }
ul.check li { margin: 0; font-size: .92rem; }
ul.check.minor li { font-size: .85rem; }
.lbwrap { display: flex; gap: 1.2rem; margin: .2rem 0 1rem 0; }
table.lb { flex: 1 1 0; min-width: 0; border-collapse: collapse; font-size: .85rem; font-variant-numeric: tabular-nums; }
table.lb, table.lb tr, table.lb td, table.lb th { border: none !important; background: #fff !important; }
table.lb th { font-weight: 400; text-align: right; border-bottom: 1px solid #000 !important; padding: 1px 4px; }
table.lb td { text-align: right; padding: 1px 4px; }
table.lb td.rk { width: 1.6em; padding-left: 0; }
table.lb td.nm, table.lb th:nth-child(2) { text-align: left; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 0; width: 100%; }
@media (max-width: 600px) { .rng { display: none; } table.mu td { font-size: .95rem; padding: 4px 3px; } }
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Reading from ESPN (read-only, cached so a burst of clicks doesn't hit ESPN)
# ---------------------------------------------------------------------------

@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _season():
    return espn.current_season()


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _pro(season):
    return espn.pro_schedule(season)


@st.cache_data(ttl=LIVE_DATA_SECONDS, show_spinner=False)
def _league(season, league_id, views, sp, flt):
    return espn.league(season, league_id, list(views), sp, flt)


@st.cache_data(ttl=3 * 3600, show_spinner=False, max_entries=3)
def _players(season, ids, sp):
    return espn.players(season, list(ids), sp)


@st.cache_data(ttl=LIVE_DATA_SECONDS, show_spinner=False)
def _players_live(season, ids, sp):
    return espn.players_live(season, list(ids), sp)


@st.cache_data(ttl=600, show_spinner=False)
def _goalies(season, sp):
    return espn.goalies(season, sp)


@st.cache_data(ttl=LIVE_DATA_SECONDS, show_spinner=False)
def _scoreboard(day):
    return espn.scoreboard(day)


_CALLS = {"current_season": _season, "pro_schedule": _pro, "league": _league, "players": _players,
          "players_live": _players_live, "goalies": _goalies, "scoreboard": _scoreboard}


def _cached_call(name, *args):
    return _CALLS[name](*args)


def fresh_state() -> engine.State:
    return engine.build_state(engine.fetch_raw(LEAGUE_ID, _cached_call))


@st.cache_resource(ttl=LIVE_DATA_SECONDS, show_spinner=False)
def _state_for_minute(_minute: int):
    return fresh_state()


def current_state():
    """The league right now, or (None, message) if ESPN can't be read."""
    try:
        return _state_for_minute(int(time.time() // LIVE_DATA_SECONDS)), None
    except espn.LeagueNotPublic:
        return None, ("ESPN isn't letting anyone outside the league view it. The league manager can fix "
                      "this in ESPN: League > Settings > Basic Settings > Make League Viewable to Public > Yes.")
    except espn.ESPNError as exc:
        return None, f"Couldn't read the league from ESPN just now ({exc}). Try again in a minute."


# ---------------------------------------------------------------------------
# Results shared by everyone looking at the site
# ---------------------------------------------------------------------------

@st.cache_resource
def live_store():
    """Runs made on this server since it started (shown right away, even
    before they're saved to GitHub)."""
    return {"lock": threading.Lock(), "runs": {}, "version": 0}


def _secrets():
    try:
        return {k: st.secrets[k] for k in ("GITHUB_TOKEN", "GITHUB_REPO") if k in st.secrets}
    except Exception:
        return {}


@st.cache_resource
def _store_for(token, repo):
    return store_from_env({k: v for k, v in (("GITHUB_TOKEN", token), ("GITHUB_REPO", repo)) if v})


def data_store():
    # keyed by the secrets, so a key added or changed in Streamlit is used right away
    sec = _secrets()
    return _store_for(sec.get("GITHUB_TOKEN"), sec.get("GITHUB_REPO"))


@st.cache_data(ttl=30, show_spinner=False)
def _read(path, version):
    try:
        return data_store().read(path)
    except (StoreError, Exception):
        return None


def read_week(season, period):
    return _read(week_path(season, period), live_store()["version"]) or {}


def read_index():
    return _read(INDEX, live_store()["version"]) or {"weeks": {}}


def stored(season, period, key):
    return live_store()["runs"].get((season, period, key))


def run_matchups(keys, source="run"):
    """Run the chosen matchups, show them at once, and save them as a graph point."""
    state = fresh_state()
    results = [engine.run_matchup(state, m, n=SIMULATIONS) for m in state.matchups if m.key in keys]
    now = now_et()
    store = live_store()
    with store["lock"]:
        for r in results:
            store["runs"][(state.season, r["period"], r["key"])] = {"result": r, "at": now, "source": source,
                                                                    "saved": False}
    ds = data_store()
    if ds.can_write and results:
        try:
            save_point(ds, state.season, state.mp, engine.week_info(state), state.name, source,
                       now.isoformat(timespec="seconds"), results)
            with store["lock"]:
                for r in results:
                    store["runs"][(state.season, r["period"], r["key"])]["saved"] = True
                store["version"] += 1
        except StoreError as exc:
            st.warning(f"This run couldn't be saved to the graph ({exc}).")
    return len(results)


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def pct(p, final=False):
    if p is None:
        return "–"
    if final:
        return f"{p:.0%}"
    if p >= 0.995 and p < 1:
        return ">99%"
    if 0 < p <= 0.005:
        return "<1%"
    return f"{p:.0%}"


def pts(x):
    return f"{x:,.1f}"


def source_label(src):
    return {"start": "start-of-day save", "end": "end-of-day save", "hourly": "hourly save",
            "run": "simulation run"}.get(src, src)


def _at(iso):
    return datetime.fromisoformat(iso).astimezone(ET)


def latest_for(week_data, season, period, key):
    """The newest full result for a matchup, and its graph points."""
    series = []
    for p in week_data.get("points", []):
        v = (p.get("m") or {}).get(key)
        if v:
            series.append({"t": _at(p["t"]), "kind": p.get("kind", "run"), "date": p.get("date"),
                           "hw": v[0], "aw": v[1], "tie": v[2], "hs": v[3], "as": v[4]})
    best = None
    saved = (week_data.get("latest") or {}).get(key)
    if saved:
        best = {"result": saved["result"], "at": _at(saved["at"]), "source": saved.get("kind", "run")}
    run = stored(season, period, key)
    if run and (best is None or run["at"] >= best["at"]):
        best = run
        if not run.get("saved") or not any(abs((pt["t"] - run["at"]).total_seconds()) < 1 for pt in series):
            r = run["result"]
            series.append({"t": run["at"], "kind": "run", "date": None, "hw": r["home_win"], "aw": r["away_win"],
                           "tie": r.get("tie", 0), "hs": r["home"]["score"], "as": r["away"]["score"]})
    series.sort(key=lambda x: x["t"])
    return best, series


# ---------------------------------------------------------------------------
# Pieces of the page
# ---------------------------------------------------------------------------

def scoreboard_table(r):
    final = r.get("final")
    rows = []
    for side, opp in (("home", "away"), ("away", "home")):
        t = r[side]
        win = r[f"{side}_win"]
        lead = win > r[f"{opp}_win"]
        proj = r.get(f"{side}_proj", t["score"])
        rng = ""
        if not final:
            rng = f" <span class='small rng'>({pts(r[f'{side}_p10'])}–{pts(r[f'{side}_p90'])})</span>"
        rows.append(
            f"<tr class='{'lead' if lead else ''}'><td class='name'>{t['name']}</td>"
            f"<td>{pts(t['score'])}</td><td>{pts(proj)}{rng}</td><td class='win'>{pct(win, final)}</td></tr>")
    head = ("<tr><th>Team</th><th>Score</th><th>" + ("Final" if final else "Projected <span class='rng'>(likely range)</span>")
            + "</th><th>" + ("Result" if final else "Win chance") + "</th></tr>")
    return f"<table class='mu'>{head}{''.join(rows)}</table>"


KINDS = {"start": "Start of day", "hourly": "Hourly", "end": "End of day", "run": "Simulation run"}
SHAPES = {"Start of day": ("circle", "#000"), "Hourly": ("circle", "#fff"),
          "End of day": ("square", "#000"), "Simulation run": ("diamond", "#fff")}


def chance_chart(series, week):
    """Line graph of the first-listed team's win chance across the week."""
    rows = []
    for pt in series:
        kind = KINDS.get(pt["kind"], "Simulation run")
        when = (f"End of {datetime.fromisoformat(pt['date']).strftime('%a %b %d')}" if pt["kind"] == "end" and pt.get("date")
                else f"{kind}, {pt['t'].strftime('%a')} {fmt_time(pt['t'])}")
        rows.append({"t": pt["t"], "win": 100 * pt["hw"], "kind": kind, "label": when,
                     "score": f"{pts(pt['hs'])} – {pts(pt['as'])}"})
    if not rows:
        return None
    df = pd.DataFrame(rows)
    df["t"] = pd.to_datetime(df["t"].apply(lambda d: d.astimezone(ET).replace(tzinfo=None)))
    start = datetime.fromisoformat(week["first"])
    end = datetime.fromisoformat(week["last"]) + timedelta(hours=23, minutes=59)
    x = alt.X("t:T", title=None, scale=alt.Scale(domain=[start, end]),
              axis=alt.Axis(format="%a", tickCount={"interval": "day", "step": 1}, labelColor="#000",
                            domainColor="#000", tickColor="#000", grid=False, labelAlign="left", labelFontSize=12))
    y = alt.Y("win:Q", title=None, scale=alt.Scale(domain=[0, 100]),
              axis=alt.Axis(values=[0, 25, 50, 75, 100], labelColor="#000", domainColor="#000",
                            tickColor="#000", grid=False, labelExpr="datum.value + '%'", labelFontSize=12))
    tooltip = [alt.Tooltip("label:N", title="When"), alt.Tooltip("win:Q", title="Win chance (%)", format=".0f"),
               alt.Tooltip("score:N", title="Score")]
    kinds = [k for k in SHAPES if k in set(df["kind"])]
    half = alt.Chart(pd.DataFrame({"win": [50]})).mark_rule(color="#000", strokeDash=[3, 3], strokeWidth=1).encode(y="win:Q")
    line = alt.Chart(df).mark_line(color="#000", strokeWidth=2).encode(x=x, y=y)
    dots = alt.Chart(df).mark_point(size=60, stroke="#000", strokeWidth=1.5, opacity=1).encode(
        x=x, y=y, tooltip=tooltip,
        shape=alt.Shape("kind:N", scale=alt.Scale(domain=kinds, range=[SHAPES[k][0] for k in kinds]), legend=None),
        fill=alt.Fill("kind:N", scale=alt.Scale(domain=kinds, range=[SHAPES[k][1] for k in kinds]), legend=None))
    hit = alt.Chart(df).mark_point(size=600, opacity=0).encode(x=x, y=y, tooltip=tooltip)
    return (half + line + dots + hit).properties(height=170).configure_view(stroke=None).configure(
        background="#fff", font="sans-serif")


def lineup_block(r, as_of):
    chk = r.get("lineup") or {}
    if not chk:
        return
    st.markdown(f"<div class='small'><b>Lineup check for today</b> · as of {as_of}</div>", unsafe_allow_html=True)
    for side in ("home", "away"):
        c = chk.get(side)
        if not c:
            continue
        name = r[side]["name"]
        problems, minor, info = c.get("problems") or [], c.get("minor") or [], c.get("info") or []
        if problems:
            head = f"{name}: {len(problems)} problem{'s' if len(problems) != 1 else ''}"
        else:
            head = f"{name}: nothing to fix" if (minor or info) else f"{name}: lineup looks good"
        if c.get("as_set") is not None and c.get("fixed") is not None and (problems or minor):
            head += f" · {pct(c['as_set'])} to win as set, {pct(c['fixed'])} with the best lineup"
        html = f"<div class='check-team small'>{head}</div>"
        if problems:
            html += "<ul class='check'>" + "".join(f"<li>{p}</li>" for p in problems) + "</ul>"
        if minor:
            html += "<ul class='check minor'>" + "".join(f"<li>{p}</li>" for p in minor) + "</ul>"
        if info:
            html += "<ul class='check minor'>" + "".join(f"<li>{p}</li>" for p in info) + "</ul>"
        st.markdown(html, unsafe_allow_html=True)


def matchup_card(season, period, key, week, week_data, is_current, names):
    latest, series = latest_for(week_data, season, period, key)
    with st.container(border=True, key=f"card-{period}-{key.replace(':', '-')}"):
        if latest is None:
            st.markdown(f"**{names.get('home', '?')} vs {names.get('away', '?')}**")
            st.markdown("<div class='small'>No odds yet. Press the button to run them.</div>", unsafe_allow_html=True)
        else:
            r = latest["result"]
            if r.get("bye"):
                st.markdown(f"**{r['home']['name']}** has a bye this week.")
                return
            st.markdown(scoreboard_table(r), unsafe_allow_html=True)
            at = latest["at"]
            bits = [f"As of {at.strftime('%a')} {fmt_time(at)} ET ({source_label(latest['source'])})"]
            if r.get("tie", 0) >= 0.001 and not r.get("final"):
                bits.append(f"tie {r['tie']:.1%}")
            left = r.get("left") or {}
            if is_current and not r.get("final") and left:
                h, a = left.get("home", {}), left.get("away", {})
                bits.append(f"games left {h.get('games_left', 0)} vs {a.get('games_left', 0)}"
                            f" (today {h.get('games_today', 0)} vs {a.get('games_today', 0)})")
            st.markdown(f"<div class='small'>{' · '.join(bits)}</div>", unsafe_allow_html=True)
        if is_current:
            if st.button("Run simulation", key=f"run-{key}"):
                with st.spinner("Reading ESPN and playing out the rest of the week…"):
                    try:
                        run_matchups({key})
                    except espn.ESPNError as exc:
                        st.error(f"Couldn't read ESPN just now: {exc}")
                st.rerun()
        if latest is not None and not latest["result"].get("bye"):
            chart = chance_chart(series, week)
            if chart is not None:
                st.markdown(f"<div class='small'><b>{latest['result']['home']['name']}</b> win chance through the week"
                            " &nbsp;·&nbsp; ● start of day &nbsp;○ hourly &nbsp;■ end of day &nbsp;◇ simulation run</div>",
                            unsafe_allow_html=True)
                st.altair_chart(chart, width="stretch")
            if is_current and not latest["result"].get("final"):
                lineup_block(latest["result"], f"{latest['at'].strftime('%a')} {fmt_time(latest['at'])}")


@st.fragment(run_every=timedelta(seconds=60))
def leaderboard(week_data, season, period, keys):
    """All teams ranked by projected points for the week: 1-7 left, 8-14 right."""
    rows = []
    for key in keys:
        latest, _ = latest_for(week_data, season, period, key)
        if not latest:
            continue
        r = latest["result"]
        for side in ("home", "away"):
            t = r.get(side)
            if t:
                rows.append((r.get(f"{side}_proj", t["score"]), t["name"], t["score"]))
    if not rows:
        return
    rows.sort(key=lambda x: -x[0])
    half = (len(rows) + 1) // 2

    def table(chunk, start):
        body = "".join(f"<tr><td class='rk'>{start + i}</td><td class='nm'>{name}</td><td>{pts(proj)}</td></tr>"
                       for i, (proj, name, _) in enumerate(chunk))
        return f"<table class='lb'><tr><th></th><th>Team</th><th>Proj.</th></tr>{body}</table>"
    st.markdown("<div class='small'><b>Projected points this week</b></div>"
                f"<div class='lbwrap'>{table(rows[:half], 1)}{table(rows[half:], half + 1)}</div>",
                unsafe_allow_html=True)


def matchups_section(season, period, week, keys, names, is_current):
    week_data = read_week(season, period)
    leaderboard(week_data, season, period, keys)
    for key in keys:
        matchup_card(season, period, key, week, week_data, is_current, names.get(key, {}))


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

def week_label(week):
    a, b = datetime.fromisoformat(week["first"]), datetime.fromisoformat(week["last"])
    return f"{a.strftime('%b')} {a.day} – {b.strftime('%b')} {b.day}"


def _names(results):
    return {k: {"home": r["result"]["home"]["name"], "away": (r["result"].get("away") or {}).get("name", "bye")}
            for k, r in results.items()}


def main():
    index = read_index()
    state, problem = current_state()

    if state is not None:
        season, period = state.season, state.mp
        week = engine.week_info(state)
        league_name = state.name
        keys = [m.key for m in state.matchups]
        names = {m.key: {"home": state.teams[m.home].name if m.home in state.teams else "?",
                         "away": state.teams[m.away].name if m.away in state.teams else "bye"}
                 for m in state.matchups}
    else:
        if not index.get("weeks"):
            st.title("Matchup odds")
            st.error(problem)
            return
        last_key = max(index["weeks"])
        season, period = int(last_key.split("-")[0]), int(last_key.split("-")[1])
        week = index["weeks"][last_key]
        league_name = index.get("league_name", "Matchup odds")
        latest = read_week(season, period).get("latest") or {}
        keys, names = sorted(latest), _names(latest)

    st.title(league_name)
    weeks = {int(k.split("-")[1]): w for k, w in index.get("weeks", {}).items() if k.startswith(f"{season}-")}
    weeks[period] = week
    choices = sorted(weeks, reverse=True)
    labels = {p: f"Matchup {p} · {week_label(weeks[p])}" + (" (this week)" if p == period else "") for p in choices}
    top = st.columns([3, 2])
    with top[0]:
        chosen = st.selectbox("Week", choices, format_func=lambda p: labels[p], label_visibility="collapsed") \
            if len(choices) > 1 else period
        if len(choices) == 1:
            st.markdown(f"**{labels[period]}**")
    is_current = chosen == period and state is not None
    with top[1]:
        if is_current and st.button("Run all matchups", width="stretch"):
            with st.spinner("Reading ESPN and playing out every matchup…"):
                try:
                    run_matchups(set(keys))
                except espn.ESPNError as exc:
                    st.error(f"Couldn't read ESPN just now: {exc}")
    if problem:
        st.warning(problem + " Showing the last saved odds.")

    if is_current:
        week_data = read_week(season, period)
        if not any(latest_for(week_data, season, period, k)[0] for k in keys):
            with st.spinner("Running this week's first simulations…"):
                try:
                    run_matchups(set(keys))
                except espn.ESPNError as exc:
                    st.error(f"Couldn't read ESPN just now: {exc}")
        matchups_section(season, period, week, keys, names, True)
    else:
        latest = read_week(season, chosen).get("latest") or {}
        matchups_section(season, chosen, weeks[chosen], sorted(latest), _names(latest), False)

    with st.expander("How these odds work"):
        st.markdown(f"""
- **Win chance** comes from playing out the rest of the week {SIMULATIONS:,} times. In each run, every player
  in a lineup slot gets a game's worth of fantasy points picked at random from his own games this season,
  scored with this league's settings. His average is blended with ESPN's preseason projection while the
  season is young.
- **Who plays:** only players in active lineup slots on days their NHL team plays. Today uses each team's
  lineup exactly as set on ESPN. Later days assume each manager sets their best lineup that day.
- **Goalies** count only if they start. ESPN's confirmed or expected starters are used when available,
  otherwise how often the goalie has started this season.
- **Injuries:** players listed as out score nothing today; day-to-day players get a reduced chance to play.
- **Games in progress:** points so far count, and the rest of the game is played out. A goalie in net
  right now has the rest of his game simulated from the current score.
- **Graph points:** saved at about 10 AM (start of day), every hour while games are on, and about 2:30 AM
  (end of day) Eastern. Every **Run simulation** or **Run all matchups** press is saved as a point too, and
  everyone viewing the page sees the new result.
- **Read-only:** this site only reads ESPN's public league data. It never logs in and can't change anything
  in the league.
""")


main()
