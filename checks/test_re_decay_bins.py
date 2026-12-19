"""Exercise both RE sequencers and decoders without a connected FPGA."""
from importlib import import_module
import unittest

from checks.test_measurement_aux import PROFILE, build, m, settings, simulate
from checks.test_re_ion_guard import EXPERIMENTS, PASS, configuration


def decoder(exp):
    return import_module('labremote.experiments.' + exp + '.acquisition').decode


class HeraldDecayBinTests(unittest.TestCase):
    def test_winning_pair_only_with_nonzero_sync_and_earlier_hits(self):
        # First pair fails the cutoff, second sits on the excluded +10 edge,
        # third is a single, fourth is accepted at the inclusive -10 edge.
        arrivals = {1: (15, 99, 103), 2: (9, 99, 109),
                    3: (8, None, 101), 4: (12, 131, 121)}
        for exp in EXPERIMENTS:
            for basis in ('zz', 'mw_detuned'):
                with self.subTest(exp=exp, basis=basis), m.scope(PROFILE, exp):
                    c = configuration(exp)
                    c.update(basis=basis, decay_lower_a=85, decay_lower_c=85,
                             coincidence_half_window_bins=10)
                    _, rows = simulate(build(exp, c), arrivals=arrivals, guard_counts=PASS)
                    self.assertEqual(rows[-1], [0, 119, 229, 108])
                    data = decoder(exp)(rows[6:], c)
                    self.assertEqual(data['attempts'], 4)
                    self.assertEqual(data['herald_decay_bins'], dict(pmta=119, pmtc=109))
                    self.assertEqual([data['a'][i] for i in (84, 90, 119)], [1, 1, 1])
                    self.assertEqual([data['c'][i] for i in (88, 100, 93, 109)], [1, 1, 1, 1])
                    self.assertEqual([data['coincidence'][i] for i in (110, 130)], [1, 1])

    def test_exhaustion_masks_stale_registers_and_zero_bin_is_valid(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp), m.scope(PROFILE, exp):
                c = settings(exp)
                c.update(decay_lower_a=0, decay_lower_c=0, coincidence_half_window_bins=10)
                decode = decoder(exp)
                for pair in ((0, 0), (0, 9), (110, 119)):
                    _, rows = simulate(build(exp, c), arrivals={1: (0, *pair)})
                    data = decode(rows, c)
                    self.assertEqual(data['herald_decay_bins'], dict(pmta=pair[0], pmtc=pair[1]))
                _, rows = simulate(build(exp, c), arrivals={3: (1, 91, None), 4: (1, None, 93)})
                self.assertEqual(rows[-1], [0, 0, 0, 108])
                data = decode(rows, c)
                self.assertFalse(data['heralded'])
                self.assertNotIn('herald_decay_bins', data)
                rows[-1] = [0, 90, 212, 108]
                with self.assertRaises(ValueError):
                    decode(rows, c)

    def test_legacy_payloads_have_identical_counts_and_no_inferred_bins(self):
        for exp, version in (('entanglement', 2), ('entanglement_no_mirror', 3)):
            with self.subTest(exp=exp), m.scope(PROFILE, exp):
                c = settings(exp)
                decode = decoder(exp)
                for herald in (2, None):
                    clocks = []
                    _, rows = simulate(build(exp, c), herald, transfer_clocks=clocks)
                    # Last histogram write, loop branch, SYNC count, branch, trailer, stop.
                    last = clocks[-4][1]
                    self.assertEqual(clocks[-3:], [('write', last + 3), ('write', last + 6), ('stop', last + 7)])
                    data = decode(rows, c)
                    self.assertEqual(rows.pop(-2), [0, 0, 0, 109])
                    self.assertEqual(data.pop('missing_sync'), 0)
                    self.assertEqual(data.pop('valid_sync'), data['attempts'])
                    self.assertEqual(decode(rows, c), data)  # v4
                    data.pop('herald_decay_bins', None)
                    rows[-1] = [0, version, 0, 101]
                    self.assertEqual(decode(rows, c), data)
                    rows[-1][1] = 5 - version
                    with self.assertRaisesRegex(ValueError, 'version'):
                        decode(rows, c)

    def test_rejects_invalid_bins_inconsistent_histograms_and_overflow(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp), m.scope(PROFILE, exp):
                c = settings(exp)
                c.update(decay_lower_a=85, decay_lower_c=85, coincidence_half_window_bins=10)
                decode = decoder(exp)
                _, rows = simulate(build(exp, c), arrivals={1: (0, 92, None), 2: (0, 97, 95)})
                for a, address_c in ((0, 0), (97, 95), (97, 240), (84, 215),
                                     (97, 227), (96, 214), (92, 215)):
                    rows[-1] = [0, a, address_c, 108]
                    with self.assertRaises(ValueError):
                        decode(rows, c)
                rows[-1] = [1, 97, 215, 108]
                with self.assertRaises(OverflowError):
                    decode(rows, c)
