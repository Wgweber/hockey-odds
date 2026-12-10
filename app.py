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
from odds import engine, espn, history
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
    return {"lock": threading.Lock(), "runs": {}}


def store_result(season, result, source):
    store = live_store()
    with store["lock"]:
        store["runs"][(season, result["period"], result["key"])] = {
            "result": result, "at": now_et(), "source": source}


def stored(season, period, key):
    return live_store()["runs"].get((season, period, key))


@st.cache_data(show_spinner=False)
def _history_at(mtime: float):
    return history.load()


def load_history():
    try:
        mtime = history.HISTORY_PATH.stat().st_mtime
    except FileNotFoundError:
        mtime = 0.0
    return _history_at(mtime)


def run_matchups(keys, source):
    state = fresh_state()
    done = 0
    for m in state.matchups:
        if m.key in keys:
            store_result(state.season, engine.run_matchup(state, m, n=SIMULATIONS), source)
            done += 1
    return done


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
    return {"start": "start-of-day save", "end": "end-of-day save", "button": "button press",
            "all": "run all"}.get(src, src)


def latest_for(hist, season, period, key):
    """The newest result for a matchup: a saved snapshot or a button press."""
    series = history.matchup_series(hist, season, period, key)
    best = None
    if series:
        last = series[-1]
        taken = last["t"]
        best = {"result": last["result"], "at": taken, "source": last["kind"]}
    run = stored(season, period, key)
    if run and (best is None or run["at"] >= best["at"] - timedelta(minutes=1)):
        best = run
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


def chance_chart(series, latest, week):
    """Line graph of the first-listed team's win chance across the week."""
    rows = []
    for pt in series:
        r = pt["result"]
        start_kind = pt["kind"] == "start"
        rows.append({"t": pt["t"], "win": 100 * r["home_win"], "kind": "Start of day" if start_kind else "End of day",
                     "label": f"{'Start' if start_kind else 'End'} of {datetime.fromisoformat(pt['date']).strftime('%a %b %d')}",
                     "score": f"{pts(r['home']['score'])} – {pts(r['away']['score'])}"})
    if latest and latest.get("source") in ("button", "all") and (not series or latest["at"] > series[-1]["t"]):
        r = latest["result"]
        rows.append({"t": latest["at"], "win": 100 * r["home_win"], "kind": "Latest run",
                     "label": f"Run at {latest['at'].strftime('%a')} {fmt_time(latest['at'])}",
                     "score": f"{pts(r['home']['score'])} – {pts(r['away']['score'])}"})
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
    kinds = [k for k in ("Start of day", "End of day", "Latest run") if k in set(df["kind"])]
    shape_of = {"Start of day": "circle", "End of day": "square", "Latest run": "diamond"}
    fill_of = {"Start of day": "#000", "End of day": "#000", "Latest run": "#fff"}
    half = alt.Chart(pd.DataFrame({"win": [50]})).mark_rule(color="#000", strokeDash=[3, 3], strokeWidth=1).encode(y="win:Q")
    line = alt.Chart(df).mark_line(color="#000", strokeWidth=2).encode(x=x, y=y)
    dots = alt.Chart(df).mark_point(size=70, stroke="#000", strokeWidth=1.5, opacity=1).encode(
        x=x, y=y, tooltip=tooltip,
        shape=alt.Shape("kind:N", scale=alt.Scale(domain=kinds, range=[shape_of[k] for k in kinds]), legend=None),
        fill=alt.Fill("kind:N", scale=alt.Scale(domain=kinds, range=[fill_of[k] for k in kinds]), legend=None))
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
            head = f"{name}: lineup looks good"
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


def matchup_card(season, period, key, week, hist, is_current, names):
    latest, series = latest_for(hist, season, period, key)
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
                        run_matchups({key}, "button")
                    except espn.ESPNError as exc:
                        st.error(f"Couldn't read ESPN just now: {exc}")
                st.rerun(scope="fragment")
        if latest is not None and not latest["result"].get("bye"):
            chart = chance_chart(series, latest, week)
            if chart is not None:
                st.markdown(f"<div class='small'><b>{latest['result']['home']['name']}</b> win chance through the week"
                            " &nbsp;·&nbsp; ● start of day &nbsp;■ end of day &nbsp;◇ latest run</div>",
                            unsafe_allow_html=True)
                st.altair_chart(chart, width="stretch")
            if is_current and not latest["result"].get("final"):
                lineup_block(latest["result"], f"{latest['at'].strftime('%a')} {fmt_time(latest['at'])}")


@st.fragment(run_every=timedelta(seconds=60))
def matchups_section(season, period, week, keys, names, is_current):
    hist = load_history()
    for key in keys:
        matchup_card(season, period, key, week, hist, is_current, names.get(key, {}))


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

def week_label(week):
    a, b = datetime.fromisoformat(week["first"]), datetime.fromisoformat(week["last"])
    return f"{a.strftime('%b')} {a.day} – {b.strftime('%b')} {b.day}"


def main():
    hist = load_history()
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
        snaps = hist.get("snapshots") or []
        if not snaps:
            st.title("Matchup odds")
            st.error(problem)
            return
        last = snaps[-1]
        season, period, week = last["season"], last["period"], last["week"]
        league_name = last.get("league_name", "Matchup odds")
        keys = [r["key"] for r in last["matchups"]]
        names = {r["key"]: {"home": r["home"]["name"], "away": (r.get("away") or {}).get("name", "bye")}
                 for r in last["matchups"]}

    st.title(league_name)
    weeks = history.weeks(hist, season)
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
                    run_matchups(set(keys), "all")
                except espn.ESPNError as exc:
                    st.error(f"Couldn't read ESPN just now: {exc}")
    if problem:
        st.warning(problem + " Showing the last saved odds.")

    if is_current:
        have_any = any(latest_for(hist, season, period, k)[0] for k in keys)
        if not have_any:
            with st.spinner("Running this week's first simulations (about a minute)…"):
                try:
                    run_matchups(set(keys), "all")
                except espn.ESPNError as exc:
                    st.error(f"Couldn't read ESPN just now: {exc}")
        matchups_section(season, period, week, keys, names, True)
    else:
        snap = history.latest_snapshot(hist, season, chosen)
        past_keys = [r["key"] for r in (snap or {}).get("matchups", [])]
        past_names = {r["key"]: {"home": r["home"]["name"], "away": (r.get("away") or {}).get("name", "bye")}
                      for r in (snap or {}).get("matchups", [])}
        matchups_section(season, chosen, weeks[chosen], past_keys, past_names, False)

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
- **Saved odds:** taken every day at about 10 AM (start of day) and 2:30 AM (end of day) Eastern.
  **Run simulation** reruns a matchup with the latest ESPN data; everyone viewing the page sees the new result.
- **Read-only:** this site only reads ESPN's public league data. It never logs in and can't change anything
  in the league.
""")


main()
