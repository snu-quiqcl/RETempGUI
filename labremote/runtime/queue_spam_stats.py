"""Worker-side SPAM summaries; keep photon arrays out of GUI aggregation."""
from collections import defaultdict


def prepare(analysis):
    from labremote.experiments.characterization.shared.pulse_model import detector_data
    channels = detector_data(analysis)
    dual = analysis.get('detector_count', 1) == 2 or 'PMT2' in channels
    channel = channels.get('SUM' if dual else 'PMT')
    states = []
    for condition in (0, 1):
        row = next((s for s in (channel or {}).get('states', []) if s['condition'] == condition), None)
        if row is None:
            states.append(None)
            continue
        histogram = row.get('histogram')
        if histogram is None and 'counts' in row:
            import numpy as np
            histogram = np.bincount(np.asarray(row['counts'], dtype=np.int64)).tolist()
        states.append(dict(n=row['N_received'], errors=row['N_error'],
                           histogram=None if histogram is None else list(histogram)))
    return dict(basis='PMT1+PMT2' if dual else 'PMT1', states=states,
                threshold=(channel or {}).get('threshold'))


def fidelities(states):
    values = [1-s['errors']/s['n'] if s and s['n'] else None for s in states]
    return [sum(values)/2 if all(v is not None for v in values) else None, *values]


class Totals:
    def __init__(self):
        self.count = self.excluded = self.unavailable = 0
        self.states = [dict(n=0, errors=0, histogram=[], missing=0) for _ in (0, 1)]

    def add(self, record, sign):
        self.count += sign
        if record['status'] != 'completed':
            self.excluded += sign
            return
        states = record['_spam']['states']
        if any(s is None for s in states):
            self.unavailable += sign
            return
        for total, state in zip(self.states, states):
            total['n'] += sign*state['n']
            total['errors'] += sign*state['errors']
            histogram = state['histogram']
            if histogram is None:
                total['missing'] += sign
            else:
                values = total['histogram']
                values.extend([0]*max(0, len(histogram)-len(values)))
                for i, n in enumerate(histogram):
                    values[i] += sign*n

    def value(self):
        return dict(fidelities=fidelities(self.states),
                    received=[s['n'] for s in self.states],
                    histograms=[None if s['missing'] else list(s['histogram']) for s in self.states],
                    excluded=self.excluded, unavailable=self.unavailable)


class SpamPool:
    """Replace contributions by result revision; never count a rewritten file twice."""
    def __init__(self):
        self.records = {}
        self.totals = defaultdict(Totals)
        self.views = {}

    @staticmethod
    def profile(record):
        return record.get('chamber'), record['_profile'], record['_spam']['basis']

    def update(self, records):
        current = {(r['step_id'], r['path']): r for r in records}
        changed = set();affected = set()
        for key in self.records.keys() | current.keys():
            old, new = self.records.get(key), current.get(key)
            if old is not None and new is not None and (
                old['_revision'], old['cycle'], old['status'], self.profile(old)
            ) == (new['_revision'], new['cycle'], new['status'], self.profile(new)):
                continue
            for record, sign in ((old, -1), (new, 1)):
                if record is None:
                    continue
                profile = self.profile(record)
                for cycle in (None, record['cycle']):
                    self.totals[cycle, profile].add(record, sign)
                    changed.add(cycle)
                    affected.add((cycle,profile))
        self.records = current
        if not changed and self.views:
            return self.views
        self.totals = defaultdict(Totals, {k: v for k, v in self.totals.items() if v.count})
        profiles = {}
        for record in records:
            profiles[self.profile(record)] = record
        cycles = sorted({r['cycle'] for r in records})
        views = {k: v for k, v in self.views.items() if k is None or k in cycles}
        for cycle in changed | {None}:
            if cycle is not None and cycle not in cycles:
                continue
            rows = []
            previous={row['key']:row for row in self.views.get(cycle,[])}
            for profile, record in profiles.items():
                total = self.totals.get((cycle, profile))
                if total is None:
                    continue
                if (cycle,profile) not in affected and profile in previous:
                    rows.append(previous[profile]);continue
                points = cycles if cycle is None else [cycle]
                trend = [(c, fidelities(self.totals[c, profile].states))
                         for c in points if (c, profile) in self.totals]
                rows.append(dict(key=profile, chamber=profile[0], profile=profile[1], basis=profile[2],
                                 threshold=record['_spam']['threshold'] if record['_spam']['threshold'] is not None
                                 else record['settings'].get('N_threshold'),
                                 trend=trend, **total.value()))
            views[cycle] = rows
        self.views = views
        return views
