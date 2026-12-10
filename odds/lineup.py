"""Best possible daily lineup, and the lineup check shown on the site."""

from __future__ import annotations

from .league import BENCH, INACTIVE_SLOTS, IR, SLOT_NAMES

_BIG = 1e6


def hungarian(cost: list) -> list:
    """Minimum-cost assignment of rows to columns (rows <= columns).

    Returns the column chosen for each row.
    """
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0])
    inf = float("inf")
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            row = cost[i0 - 1]
            for j in range(1, m + 1):
                if not used[j]:
                    cur = row[j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    ans = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            ans[p[j] - 1] = j - 1
    return ans


def active_slot_counts(slot_counts: dict) -> dict:
    return {int(s): int(c) for s, c in slot_counts.items() if int(s) not in INACTIVE_SLOTS and int(c) > 0}


def best_lineup(candidates: list, slot_counts: dict) -> dict:
    """Pick the lineup with the most expected points.

    candidates: dicts with pid, eligible (slot ids), value (expected points),
    current (slot id now), locked (can't be moved).
    Returns {pid: slot}. Players on IR stay on IR.
    """
    remaining = active_slot_counts(slot_counts)
    result = {}
    movable = []
    for c in candidates:
        if c["current"] == IR:
            result[c["pid"]] = IR
        elif c["locked"]:
            result[c["pid"]] = c["current"]
            if c["current"] in remaining:
                remaining[c["current"]] -= 1
        else:
            movable.append(c)
    cols = [s for s, k in sorted(remaining.items()) for _ in range(max(0, k))]
    cols += [BENCH] * len(movable)
    if not movable:
        return result
    cost = []
    for c in movable:
        row = []
        for s in cols:
            if s == BENCH:
                val = 0.0 + (1e-6 if c["current"] == BENCH else 0.0)
            elif s in c["eligible"]:
                val = c["value"] + (1e-6 if c["current"] == s else 0.0)
            else:
                row.append(_BIG)
                continue
            row.append(-val)
        cost.append(row)
    for c, j in zip(movable, hungarian(cost)):
        result[c["pid"]] = cols[j] if j >= 0 else BENCH
    return result


def empty_slots(lineup: dict, slot_counts: dict) -> list:
    used = {}
    for slot in lineup.values():
        used[slot] = used.get(slot, 0) + 1
    out = []
    for s, k in active_slot_counts(slot_counts).items():
        out += [s] * max(0, k - used.get(s, 0))
    return out


def slot_name(slot: int) -> str:
    return SLOT_NAMES.get(slot, f"slot {slot}")
