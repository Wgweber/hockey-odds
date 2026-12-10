# Hockey matchup odds

A small website with live win chances for every matchup in your ESPN fantasy
hockey league (head-to-head points).

- **Win chance for all 7 matchups**, from 20,000 simulations of the rest of the week.
- **Run simulation** button on each matchup (and **Run all matchups**) to rerun it
  with the latest ESPN data, including games in progress. Everyone viewing the
  page sees the new result, and every run is saved as a point on the graph.
- **A graph of each matchup's win chance across the week**, with points saved at
  the start of every day (about 10 AM Eastern), every hour while games are on
  (from the first puck drop until the last game is final, a few minutes past each hour), at the end of every
  day (about 2:30 AM), and on every simulation run.
- **Lineup check**: flags players benched on a day they play, players in the
  lineup with no game or an injury, empty slots, and goalies who aren't starting,
  with each team's win chance as set vs. with its best lineup.
- **Past weeks** stay available from the week menu.
- **Read-only.** It only reads ESPN's public league data. It never logs in and
  can't change anything in the league.

---

## Set it up (about 15 minutes, free)

You need a free GitHub account and a free Streamlit account (you sign in to
Streamlit with GitHub).

### 1. Make the league viewable to the public

ESPN only shares a league's data with outside tools if this is on. This
doesn't let anyone join or change anything.

The league manager opens the league on ESPN → **League** → **Settings** →
**Basic Settings** → **Edit** → **Make League Viewable to Public: Yes** → **Save**.

### 2. Put the code on GitHub

1. On github.com, click **+** (top right) → **New repository**.
2. Name it `hockey-odds`, choose **Public**, and click **Create repository**.
3. On the new repository's page, click **uploading an existing file**.
4. Unzip `hockey-odds.zip` on your computer and drag **everything inside** the
   `hockey-odds` folder onto the upload page, including the two hidden folders
   `.github` and `.streamlit`.
   - On a Mac, hidden folders don't show in Finder until you press
     **Cmd + Shift + .** (period) in the folder.
   - On Windows, turn on **View → Show → Hidden items** in File Explorer.
5. Click **Commit changes**.

Check that the repository now shows `.github/workflows/snapshots.yml`. Without
it, the daily saves won't run.

### 3. Turn on the saves

1. In the repository, open the **Actions** tab. If GitHub asks, click
   **I understand my workflows, go ahead and enable them**.
2. Click **Save odds** on the left → **Run workflow** → choose **check** →
   **Run workflow**. A green check after a minute means saving works.
3. That's it: from now on it saves by itself every morning, every hour while
   games are on, and every night. The saved odds live on the repository's
   `odds-data` branch, so saving never restarts the website.

### 4. Put the site online

1. Go to **share.streamlit.io** and click **Continue with GitHub**.
2. Click **Create app** → **Deploy a public app from GitHub**.
3. Pick your `hockey-odds` repository, branch `main`, main file `app.py`.
   Optionally choose your own web address under **App URL**.
4. Click **Deploy**. The first start takes a few minutes.

Share the web address with your league.

### 5. Let the site save button presses (about 3 minutes)

The site needs its own key to save simulation runs to the graph. Without it
everything else works, but button presses only show until the site restarts.

1. On GitHub: your picture (top right) → **Settings** → **Developer settings**
   (bottom left) → **Personal access tokens** → **Fine-grained tokens** →
   **Generate new token**.
2. Name it `hockey-odds site`, set an expiration (you'll need a new one when it
   expires), and under **Repository access** choose **Only select
   repositories** → `hockey-odds`.
3. Under **Permissions** → **Repository permissions** → **Contents**, choose
   **Read and write**. Leave everything else alone.
4. Click **Generate token** and copy it.
5. On share.streamlit.io, open your app's **⋮** menu → **Settings** →
   **Secrets**, paste this line with your token, and click **Save**:

   ```
   GITHUB_TOKEN = "github_pat_paste_yours_here"
   ```

The key can only change files in this one repository. Don't share it or put it
in any file in the repository.

---

## Using the site

- **Run simulation** reruns one matchup with fresh ESPN data. It takes a few
  seconds. **Run all matchups** does all seven.
- The **graph** shows the first-listed team's win chance through the week as
  one line through every saved point (start of day, hourly during games, end of
  day, and every simulation run). Hover over the line to see each point's time
  and score.
- The **lineup check** is for today. Once a player's game starts, ESPN locks
  him, so the check only lists moves that can still be made.
- The **week menu** at the top shows earlier weeks' saved odds.

## How the odds work

- Each matchup's remaining days are played out 20,000 times.
- In each run, every player in an active lineup slot on a day his NHL team plays
  gets a game's worth of fantasy points, drawn from his own game-by-game results
  this season and scored with your league's scoring settings. Early in the
  season his average is blended with ESPN's preseason projection.
- **Lineups:** until the day's first game starts, the odds assume every team
  sets its best lineup. Once it starts, each team's lineup counts as set on
  ESPN, so a team's chances drop if it left a player on the bench or kept one in
  who isn't playing. **Later days** assume best lineups again.
- **Goalies** never drag a projection below 0 for a start that isn't locked
  in yet: a simulated bad night counts as 0, as if the manager always made the
  right call on starting him. Once lineups lock, real results count, negatives
  included.
- **Goalies** only score if they start: ESPN's confirmed or expected starters
  are used when available, otherwise how often the goalie has started this
  season.
- **Injuries:** players listed as out score nothing today and have a small
  chance of returning later in the week. Day-to-day players get a reduced
  chance to play.
- **Games in progress:** points so far count, and the rest of the game is played
  out. A goalie who is in net right now has the rest of his game simulated from
  the current score, so a big lead in the third period counts toward a likely
  win.
- Ties are possible and shown when they have a real chance of happening.

## Read-only, by design

Every request to ESPN goes through one function, `get_json()` in
`odds/espn.py`. It only makes GET requests (reads), only to ESPN's two
read-only data addresses (`lm-api-reads.fantasy.espn.com` and
`site.api.espn.com`), sends no login or cookies, and refuses anything else.
There is no code anywhere in the project that changes lineups, rosters,
trades or settings. Saved odds are only written to the `odds-data` branch of
your own repository (`odds/store.py`).

## Settings

In `config.py`:

- `LEAGUE_ID`: your ESPN league ID (already set to 973227994).
- `SIMULATIONS`: simulations per matchup (20,000).
- `LIVE_DATA_SECONDS`: how long the site reuses data it just read from ESPN (60).

- `GITHUB_REPO`: the repository that holds the saved odds (Wgweber/hockey-odds).

The save times are in `.github/workflows/snapshots.yml` (GitHub's clock is
UTC) and `snapshot.py`.

## Good to know

- **Sleeping site:** if nobody visits the site for about 12 hours, Streamlit puts
  it to sleep. The next visitor clicks **Yes, get this app back up!** and waits
  about 30 seconds. The daily saves keep running on GitHub either way.
- **Late saves:** GitHub sometimes starts scheduled jobs a few minutes late
  (occasionally much later) when it's busy, so hourly points land "about" on
  the hour.
- **Off-season:** GitHub pauses scheduled jobs in a public repository with no
  activity for 60 days. If the saves stop, open the Actions tab and turn the
  workflow back on.
- **If ESPN changes its data format**, the site will show an error instead of
  odds. ESPN's fantasy data feed isn't official and has changed before.

## Running it on your own computer (optional)

```
pip install -r requirements.txt
streamlit run app.py
```

Tests: `pip install pytest` then `python -m pytest -q tests`.
