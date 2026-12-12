import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from repomemguard.engine import RepoMemGuard  # noqa: E402
from repomemguard.store_local import LocalStore  # noqa: E402


def counter_clock(start=1_800_000_000.0, step=1.0):
    state = {"t": start - step}

    def clock():
        state["t"] += step
        return state["t"]
    clock.state = state
    return clock


def engine(agent="agent-a", session="s1", store=None, clock=None):
    return RepoMemGuard(store or LocalStore(), agent_id=agent, session_id=session, clock=clock or counter_clock())
