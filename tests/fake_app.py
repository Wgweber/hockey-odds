"""Run the site against the fake league:  streamlit run tests/fake_app.py"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from tests.fake_espn import FakeLeague, install  # noqa: E402


@st.cache_resource
def _fake():
    return FakeLeague(live_mode=os.environ.get("FAKE_MODE", "mixed"))


install(_fake())
exec(compile((ROOT / "app.py").read_text(), str(ROOT / "app.py"), "exec"))
