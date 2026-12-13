"""Net worth and value history from sparse dated values. Pure functions, no I/O.

Every account (and holding) has values on the days they were observed: a Plaid
sync, a manual valuation. Between observations the last value carries forward;
before the first one the account counts as 0; after an account is closed it
counts as 0. Liabilities count negative.
"""
from datetime import date, timedelta

GRANULARITIES = ('daily', 'weekly', 'monthly', 'annual')


def days_between(start, end):
    n = (end - start).days
    return [start + timedelta(days=i) for i in range(n + 1)]


def carry_forward(observations, days, closed_at=None):
    """observations: [(day, value)] sorted by day. Returns one value per day."""
    out, i, current = [], 0, 0.0
    for d in days:
        while i < len(observations) and observations[i][0] <= d:
            current = float(observations[i][1])
            i += 1
        out.append(0.0 if closed_at and d > closed_at else current)
    return out


def grouped_daily(entities, observations, days, key):
    """Sum carry-forward series per group.

    entities: {id: {'sign': 1|-1, 'closed_at': date|None, ...}}
    observations: {id: [(day, value)]} sorted by day
    key: entity dict -> group name
    Returns {group: [value per day]}.
    """
    groups = {}
    for eid, ent in entities.items():
        series = carry_forward(observations.get(eid, []), days, ent.get('closed_at'))
        sign = ent.get('sign', 1)
        target = groups.setdefault(key(ent), [0.0] * len(days))
        for i, v in enumerate(series):
            target[i] += sign * v
    return {g: [round(v, 2) for v in vals] for g, vals in groups.items()}


def period_key(d, granularity):
    if granularity == 'daily':
        return d.isoformat()
    if granularity == 'weekly':
        monday = d - timedelta(days=d.weekday())
        return monday.isoformat()
    if granularity == 'monthly':
        return f'{d.year:04d}-{d.month:02d}'
    return f'{d.year:04d}'


def resample_index(days, granularity):
    """Indexes into `days` of the last day of each period (the period's closing value)."""
    picks, last_key = [], None
    for i, d in enumerate(days):
        k = period_key(d, granularity)
        if k != last_key:
            picks.append(i)
            last_key = k
        else:
            picks[-1] = i
    return picks


def with_changes(values):
    """[(value)] -> [(change, pct)] relative to the previous point."""
    out, prev = [], None
    for v in values:
        if prev is None:
            out.append((None, None))
        else:
            change = round(v - prev, 2)
            out.append((change, None if not prev else round(change / abs(prev) * 100, 2)))
        prev = v
    return out


def first_day(observations):
    days = [obs[0][0] for obs in observations.values() if obs]
    return min(days) if days else None


def range_start(preset, today, earliest):
    """Start date for a range preset: 1M 3M 6M YTD 1Y 3Y 5Y ALL."""
    preset = (preset or 'ALL').upper()
    months = {'1M': 1, '3M': 3, '6M': 6, '1Y': 12, '3Y': 36, '5Y': 60}
    if preset == 'YTD':
        start = date(today.year, 1, 1)
    elif preset in months:
        m = today.month - months[preset]
        y = today.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        start = date(y, m, min(today.day, 28))
    else:
        start = earliest or today
    if earliest and start < earliest:
        start = earliest
    return min(start, today)


def flows_by_period(days, totals, flows, granularity, opened=None):
    """Each period's change in value, apart from accounts added or closed (their
    value appearing or leaving is not a gain), split into net deposits and market
    movement (the rest).

    totals: net worth per day (aligned with days); flows: {day: net deposit};
    opened: {day: value of accounts that appeared (or, negative, closed)}.
    Returns [{period, start, end, change, deposits, accounts, market}]:
    end - start = change + accounts; change = deposits + market.
    """
    opened = opened or {}
    picks = resample_index(days, granularity)
    out, prev_idx = [], None
    for idx in picks:
        key = period_key(days[idx], granularity)
        lo = 1 if prev_idx is None else prev_idx + 1
        start_value = totals[0] if prev_idx is None else totals[prev_idx]
        end_value = totals[idx]
        deposits = round(sum(flows.get(days[j], 0.0) for j in range(lo, idx + 1)), 2)
        added = round(sum(opened.get(days[j], 0.0) for j in range(lo, idx + 1)), 2)
        # An account added or closed moves net worth without a gain or loss.
        change = round(end_value - start_value - added, 2)
        out.append({'period': key, 'start': round(start_value, 2), 'end': round(end_value, 2),
                    'change': change, 'deposits': deposits, 'accounts': added,
                    'market': round(change - deposits, 2)})
        prev_idx = idx
    return out


def snapshot_series(snapshots, days):
    """Values from whole-position snapshots: on each day, the latest snapshot on
    or before it (a position missing from that snapshot was sold: 0).

    snapshots: {day: {key: value}}. Returns {key: [value per day]}.
    """
    snap_days = sorted(snapshots)
    keys = sorted({k for snap in snapshots.values() for k in snap}, key=str)
    out = {k: [0.0] * len(days) for k in keys}
    j, current = 0, None
    for i, d in enumerate(days):
        while j < len(snap_days) and snap_days[j] <= d:
            current = snapshots[snap_days[j]]
            j += 1
        if current:
            for k, v in current.items():
                out[k][i] = float(v)
    return out


def latest_snapshot(snapshots, d):
    """The latest snapshot on or before d, or None."""
    best = None
    for day in snapshots:
        if day <= d and (best is None or day > best):
            best = day
    return None if best is None else snapshots[best]


def price_on(prices, d):
    """The last close on or before d from [(day, close)] sorted by day; None if none."""
    lo, hi = 0, len(prices)
    while lo < hi:
        mid = (lo + hi) // 2
        if prices[mid][0] <= d:
            lo = mid + 1
        else:
            hi = mid
    return None if lo == 0 else prices[lo - 1]


def tracked_observations(observations, prices, ref_day, through):
    """Index tracking: from the latest recorded value's day through `through`, the
    value follows the ticker: recorded value x close(day) / close(ref_day).
    Earlier recorded values are kept as they are. Unchanged when there is no
    close on or before ref_day.

    observations: [(day, value)] sorted; prices: [(day, close)] sorted.
    """
    if not observations:
        return observations
    ref = price_on(prices, ref_day)
    if not ref:
        return observations
    base_day, base_value = observations[-1]
    out = list(observations[:-1])
    for d in days_between(base_day, max(base_day, through)):
        p = price_on(prices, d)
        out.append((d, round(float(base_value) * (p[1] if p else ref[1]) / ref[1], 2)))
    return out


# ── Real changes: an account (or position) appearing or leaving is not a gain ──
# A gain over a period is, for each account that existed at the start, its value
# at the end less its value at the start; for one added during the period, its
# value at the end less its value when added; for one closed during it, its
# value when closed less its value at the start. Equivalently: the change in the
# total less the "moves" (an account's first value on the day it appears, and
# minus its last value on the day after it closes) inside the period.

def account_moves(observations, closed_at=None, through=None):
    """{day: value} for one account: +first value on its first day; -last value on
    the day after it closes (when that day is on or before `through`)."""
    moves = {}
    if not observations:
        return moves
    moves[observations[0][0]] = float(observations[0][1])
    if closed_at and (through is None or closed_at < through):
        last = [v for d, v in observations if d <= closed_at]
        if last:
            day = closed_at + timedelta(days=1)
            moves[day] = moves.get(day, 0.0) - float(last[-1])
    return moves


def moves_in(moves, start, end):
    """Sum of moves dated after `start`, up to and including `end`."""
    return sum(v for d, v in moves.items() if start < d <= end)


def real_change(series, moves, days, lo, hi):
    """series[hi] - series[lo] less the moves between days[lo] (excluded) and days[hi]."""
    return round(series[hi] - series[lo] - moves_in(moves, days[lo], days[hi]), 2)


def merge_moves(*maps, sign=1):
    out = {}
    for m in maps:
        for d, v in m.items():
            out[d] = out.get(d, 0.0) + sign * v
    return out


def snapshot_moves(snapshots, days):
    """Moves for positions in whole-position snapshots, over `days`: a position
    appearing in a snapshot after days[0] moves by its value; one missing from a
    later snapshot (sold) moves by minus its last value. {key: {day: value}}."""
    snap_days = sorted(snapshots)
    out = {}
    j, current, held = 0, None, {}
    for i, d in enumerate(days):
        changed = False
        while j < len(snap_days) and snap_days[j] <= d:
            current = snapshots[snap_days[j]]
            j += 1
            changed = True
        if not changed and i:
            continue
        now = {k: float(v) for k, v in (current or {}).items()}
        if i:
            for k, v in now.items():
                if k not in held:
                    out.setdefault(k, {})[d] = out.get(k, {}).get(d, 0.0) + v
            for k, v in held.items():
                if k not in now:
                    out.setdefault(k, {})[d] = out.get(k, {}).get(d, 0.0) - v
        held = now
    return out
