"""Settings you might want to change."""

import os

# Your ESPN league. It must be viewable to the public (League Settings >
# Basic Settings > "Make League Viewable to Public"). No login is ever used.
LEAGUE_ID = int(os.environ.get("LEAGUE_ID", "973227994"))

# How many times each matchup's remaining week is played out. More is
# steadier but slower; 20,000 takes a second or two per matchup.
SIMULATIONS = int(os.environ.get("SIMULATIONS", "20000"))

# How long the site reuses data it just read from ESPN, so a burst of button
# presses doesn't hit ESPN over and over (seconds).
LIVE_DATA_SECONDS = 60

# The GitHub repository that holds the saved odds (on its "odds-data" branch).
GITHUB_REPO = os.environ.get("ODDS_REPO", "Wgweber/hockey-odds")
