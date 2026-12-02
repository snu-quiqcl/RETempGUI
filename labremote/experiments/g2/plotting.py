"""Measured counts / normalized correlation, with a native-bin central ROI."""
import numpy as np
from . import config
from .analysis import evaluate


class G2Plot:
    def __init__(self, figure):
        self.figure = figure
        self.axes = figure.subplots(2, 1)
        figure.subplots_adjust(left=.1, right=.97, bottom=.1, top=.93, hspace=.45)

    def update(self, data, c, normalized=True):
        m = evaluate(data, c)
        x = np.asarray(m['delay_ns'])
        counts = np.asarray(m['counts'])
        overlap = np.asarray(m['overlap'])
        normalized = normalized and m['normalization'] is not None
        step = c['display_bin_ticks']
        starts = np.arange(0, len(x), step)
        widths = np.minimum(step, len(x) - starts)
        xx = np.add.reduceat(x, starts) / widths
        yy = np.add.reduceat(counts, starts).astype(float)
        if normalized:
            yy /= m['normalization'] * np.add.reduceat(overlap, starts)
        half = c['central_bins'] * config.TICK_NS / 2
        zoom = max(10., half * 3)
        for ax in self.axes:
            ax.clear()
            ax.step(xx, yy, where='mid', color='#2563eb', linewidth=1.25)
            ax.plot(xx, yy, '.', color='#2563eb', markersize=3)
            ax.axvspan(c['center_ns'] - half, c['center_ns'] + half, color='#f59e0b', alpha=.2)
            ax.axvline(c['center_ns'], color='#d97706', linestyle=':', linewidth=1)
            for lo, hi in [(-c['range_ns'] - .625, -c['baseline_min_ns'] + .625),
                           (c['baseline_min_ns'] - .625, c['range_ns'] + .625)]:
                ax.axvspan(lo, hi, color='#64748b', alpha=.12)
            if normalized:
                ax.axhline(1., color='#64748b', linestyle='--', linewidth=1)
            ax.set_ylabel('g²(τ)' if normalized else 'Coincidences / display bin')
            ax.set_xlabel('τ = t(D2) - t(D1) [ns]')
            ax.grid(alpha=.15)
            ax.set_ylim(bottom=0)
        self.axes[0].set_xlim(-c['range_ns'] - .625, c['range_ns'] + .625)
        self.axes[0].set_title('CW correlation · shaded: central ROI / normalization sidebands')
        self.axes[1].set_xlim(max(-c['range_ns'] - .625, c['center_ns'] - zoom),
                              min(c['range_ns'] + .625, c['center_ns'] + zoom))
        self.axes[1].set_title('Central ROI · analysis always uses native 1.25 ns bins')
        if m['normalization'] is None:
            self.axes[0].text(.02, .92, 'Waiting for reference counts · showing raw counts',
                              transform=self.axes[0].transAxes, fontsize=9)
        return m
