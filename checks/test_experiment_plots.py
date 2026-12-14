"""Offline plotting checks with synthetic bins and no FPGA connection."""
import unittest

import numpy as np
from matplotlib.figure import Figure

from labremote.experiments.entanglement import plotting as ent
from labremote.experiments.g2 import config as g2_config
from labremote.experiments.g2.plotting import G2Plot
from labremote.experiments.hom import plotting as hom


class ExperimentPlotTests(unittest.TestCase):
    def test_hom_log_limits_and_sync_alignment(self):
        cfg = dict(MAX_TIME_DIFFERENCE=6, THRESHOLD_A=1, THRESHOLD_C=1,
                   run_number=500, inner_loop_number=2, outer_loop_in_fpga=10)
        acc = hom.Accumulator(cfg)
        plot = hom.HOMPlot(Figure(), cfg)
        plot.update(acc.data())
        self.assertGreater(plot.axes[1].get_ylim()[0], 0)
        self.assertTrue(np.isfinite(plot.probability_axis.get_ylim()).all())

        for i, n in enumerate((10000, 5000)):
            acc.add(dict(batch=i, trials=n, missing_sync=10000-n, elapsed_s=1,
                         a=[0, 400, 200, 100, 0, 0], c=[0, 200, 100, 0, 0, 0],
                         hom=[0]*6 + [1] + [0]*5))
            plot.update(acc.data())

        coincidence, accumulated, latest, counts = plot.axes
        for axis in (coincidence, accumulated, latest):
            self.assertTrue(all(line.get_drawstyle() == 'default' for line in axis.lines))
        self.assertEqual(coincidence.lines[1].get_linestyle(), '--')
        self.assertEqual(accumulated.get_yscale(), 'log')
        low, high = accumulated.get_ylim()
        self.assertTrue(100 < low < 200 and 1200 < high < 1500)
        self.assertTrue(np.isnan(accumulated.lines[0].get_ydata()[0]))
        rates = plot.probability_axis
        np.testing.assert_allclose(rates.get_ylim(), np.array(counts.get_ylim()) * .01)
        np.testing.assert_allclose(rates.get_yticks(), counts.get_yticks() * .01)
        np.testing.assert_allclose(counts.lines[2].get_ydata(), [1000, 1000])
        np.testing.assert_allclose(rates.lines[2].get_ydata(), [10, 20])
        self.assertGreater(rates.get_ylim()[1], 20)
        self.assertEqual(rates.lines[2].get_linestyle(), ':')

    def test_entanglement_only_changes_coincidence_trace(self):
        cfg = dict(decay_lower_a=0, decay_lower_c=0, coincidence_half_window_bins=2,
                   groups_per_loop=10, inner_trials=2, fpga_loops=1, basis='zz',
                   threshold_ea=2, threshold_ec=2, detection_us=100)
        acc = ent.Accumulator(cfg)
        acc.add(dict(batch=0, trials=10, attempts=10, elapsed_s=1, heralded=True,
                     a=[1]+[0]*119, c=[1]+[0]*119, coincidence=[0]*120+[1]+[0]*119,
                     state_label='01', state_counts=dict(ea=0, ec=4)))
        plot = ent.EntanglementPlot(Figure(), cfg, reuse_artists=True)
        for _ in range(2):
            plot.update(acc.data())
            self.assertEqual(plot.axes[2].lines[0].get_drawstyle(), 'default')
            self.assertEqual(plot.axes[0].lines[0].get_drawstyle(), 'steps-mid')
            for axis in plot.axes[6:]:
                self.assertEqual([bar.get_height() for bar in axis.patches], [1])

    def test_g2_connects_rebinned_centers_with_markers(self):
        cfg = dict(g2_config.defaults(), range_ns=5., baseline_min_ns=3.75, display_bin_ticks=4)
        data = dict(histogram=list(range(9)), trials=1000, singles=[100, 100])
        plot = G2Plot(Figure())
        plot.update(data, cfg, normalized=False)
        for ax in plot.axes:
            measured = ax.lines[0]
            self.assertEqual(measured.get_drawstyle(), 'default')
            self.assertEqual(measured.get_marker(), '.')
            np.testing.assert_allclose(measured.get_xdata(), [-3.125, 1.875, 5.])
            np.testing.assert_allclose(measured.get_ydata(), [6, 22, 8])
