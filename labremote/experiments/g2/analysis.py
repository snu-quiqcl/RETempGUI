"""Gate-overlap correction, sideband normalization and central-bin statistics."""
import math
import numpy as np
from . import config


class Accumulator:
    def __init__(self, settings):
        self.settings = config.validate(settings, mapping=False)
        self.histogram = [0] * config.bin_count(settings)
        self.trials = self.pairs = self.completed = 0
        self.singles = [0, 0]

    def add(self, batch):
        if batch['batch'] != self.completed:
            raise ValueError('Duplicate or missing g2 batch')
        h, n, singles = batch['histogram'], batch['trials'], batch['singles']
        if len(h) != len(self.histogram) or type(n) is not int or n != self.settings['trials_per_batch'] or any(type(x) is not int or x < 0 for x in [*h, *singles, batch['pairs']]) or len(singles) != 2:
            raise ValueError('Invalid g2 batch')
        if not sum(h) <= batch['pairs'] <= min(singles) <= max(singles) <= n:
            raise ValueError('Inconsistent g2 batch counts')
        self.histogram = [a + b for a, b in zip(self.histogram, h)]
        self.trials += n
        self.singles = [a + b for a, b in zip(self.singles, singles)]
        self.pairs += batch['pairs']
        self.completed += 1

    def data(self):
        return dict(histogram=list(self.histogram), trials=self.trials, singles=list(self.singles),
                    pairs=self.pairs, completed_batches=self.completed)


def evaluate(data, settings):
    c = config.validate(settings, mapping=False)
    lag = np.arange(-config.radius(c), config.radius(c) + 1) * config.TICK_NS
    counts = np.asarray(data['histogram'], dtype=float)
    if counts.shape != lag.shape or np.any(~np.isfinite(counts)) or np.any(counts < 0):
        raise ValueError('Invalid g2 histogram')
    # For discrete same-width accepted timestamps, the number of random pairs
    # at lag k is proportional to gate_ticks - |k|. First-hit pileup is not
    # removed by this correction; rates below are occupied-gate estimates.
    overlap = 1. - np.abs(lag) / c['gate_ns']
    reference = np.abs(lag) >= c['baseline_min_ns'] - 1e-9
    central = np.abs(lag - c['center_ns']) <= (c['central_bins'] - 1) * config.TICK_NS / 2 + 1e-9
    b, eb = float(counts[reference].sum()), float(overlap[reference].sum())
    n, en = float(counts[central].sum()), float(overlap[central].sum())
    normalization = b / eb if b > 0 else None
    g = counts / (normalization * overlap) if normalization is not None else None
    center = n / (normalization * en) if normalization is not None else None
    mu = 1 + c['antibunching'] - 2 * center if center is not None else None
    # Independent Poisson central/sideband counts; a is treated as fixed.
    error = center * math.sqrt(1 / n + 1 / b) if n > 0 and b > 0 else None
    trials = data['trials']
    live_s = trials * c['gate_ns'] * 1e-9
    occupancy = [v / trials if trials else None for v in data['singles']]
    return dict(delay_ns=lag.tolist(), counts=[int(x) for x in counts],
                overlap=overlap.tolist(), g2=g.tolist() if g is not None else None,
                central_g2=center, central_g2_error=error, mu_eff=mu,
                mu_eff_error=2 * error if error is not None else None,
                central_counts=int(n), baseline_counts=int(b), normalization=normalization,
                central_width_ns=c['central_bins'] * config.TICK_NS,
                live_time_s=live_s, occupancy=occupancy,
                first_hit_rates_hz=[v / live_s if live_s else None for v in data['singles']],
                low_occupancy=all(v is not None and v <= .05 for v in occupancy),
                status='no_reference_counts' if normalization is None else 'zero_central_counts' if n == 0 else 'available')
