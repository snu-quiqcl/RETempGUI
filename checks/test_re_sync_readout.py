"""Exercise SYNC and the two physical readout orders in the FPGA simulator."""
import threading
import unittest
from importlib import import_module
from unittest.mock import Mock

from checks.test_measurement_aux import PROFILE, build, level, m, settings, simulate
from checks.test_re_ion_guard import EXPERIMENTS, PASS, configuration, continuous, upload
from labremote.experiments.entanglement.plotting import Accumulator, sync_text
from labremote.experiments.entanglement_no_mirror import config
from labremote.runtime.queue_monitor_data import EntPool


def acquisition(exp):
    return import_module('labremote.experiments.' + exp + '.acquisition')


class SyncTests(unittest.TestCase):
    def test_skip_both_hits_and_singles_then_accept_winning_pair(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp), m.scope(PROFILE, exp):
                c = configuration(exp)
                c.update(decay_lower_a=85, decay_lower_c=85, coincidence_half_window_bins=10)
                p = build(exp, c)
                arrivals = {1:(0, 96, 96), 2:(0, None, 97), 3:(0, 98, None), 4:(5, 104, 105)}
                events, rows = simulate(p, guard_counts=PASS, arrivals=arrivals, missing_sync={1, 2, 3})
                self.assertEqual(sum(e[1] == p.label_dict['cooling'] for e in events), 2)
                self.assertEqual(rows[-2], [3, 0, 0, 109])
                b = acquisition(exp).decode(rows[6:], c)
                self.assertEqual((b['attempts'], b['valid_sync'], b['missing_sync']), (4, 1, 3))
                self.assertEqual([sum(b[key]) for key in ('a','c','coincidence')], [1, 1, 1])
                self.assertEqual(b['herald_decay_bins'], dict(pmta=99, pmtc=100))
                self.assertEqual(b['indices'], dict(group=1, fpga_loop=0, inner_trial=1))
                b.update(batch=0, elapsed_s=1.)
                record = dict(settings=c, batches=[b])
                pool = EntPool()
                _, d = pool.update([record])
                self.assertEqual(d['metrics']['p_herald'], .25)
                self.assertEqual(d['metrics']['p_pmta'], .25)
                self.assertEqual(d['metrics']['sync_fraction'], .25)
                _, d = pool.update([record,record])
                self.assertEqual(sync_text(d), 'SYNC 통과 2 / 8 (25.00000%) · 누락 6')

    def test_all_missing_exhausted_and_legacy_not_assumed_valid(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp), m.scope(PROFILE, exp):
                c = settings(exp)
                c.update(fpga_loops=2, inner_trials=1)
                _, rows = simulate(build(exp, c), missing_sync={1,2,3,4})
                decode = acquisition(exp).decode
                b = decode(rows, c)
                self.assertFalse(b['heralded'])
                self.assertEqual((b['valid_sync'], b['missing_sync']), (0,4))
                self.assertFalse(any(b['a'] + b['c'] + b['coincidence']))
                acc = Accumulator(c)
                acc.add(dict(b, batch=0, elapsed_s=1.))
                self.assertEqual(acc.data()['metrics']['sync_fraction'], 0)
                rows.pop(-2)
                acc.add(dict(decode(rows,c), batch=1, elapsed_s=1.))
                self.assertEqual(sync_text(acc.data()), 'SYNC 기록 없음')

    def test_low_and_middle_word_wrap_and_framing(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp), m.scope(PROFILE, exp):
                c = settings(exp)
                p = build(exp, c)
                # Seed the counter immediately before 2**32 to exercise both carries.
                for word in p.program_list:
                    if word[1] == 'loadi' and word[4] in (1,17):
                        word[5] = 65535
                _, rows = simulate(p, missing_sync={1}, herald=None)
                self.assertEqual(rows[-2], [0,0,1,109])
                decode = acquisition(exp).decode
                with self.assertRaisesRegex(ValueError, 'SYNC'):
                    decode(rows, c)
                wide = dict(c, groups_per_loop=65535, inner_trials=65535)
                rows[-2] = [0,1,0,109]
                self.assertEqual(decode(rows, wide)['missing_sync'], 65536)
                rows[-2][-1] = 108
                with self.assertRaisesRegex(ValueError, 'SYNC'):
                    decode(rows, c)

    def test_live_acquisition_rejects_lost_sync_row(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp), m.scope(PROFILE, exp):
                received = Mock()
                with upload(exp, [PASS], alter=lambda r:r[:-2]+r[-1:]), self.assertRaisesRegex(ValueError, 'Incomplete'):
                    acquisition(exp).run(continuous.Controller(),configuration(exp),threading.Event(),Mock(),received)
                received.assert_not_called()


class ReadoutTests(unittest.TestCase):
    def test_legacy_default_and_validation(self):
        exp = 'entanglement_no_mirror'
        with m.scope(PROFILE, exp):
            c = settings(exp)
            c.pop('readout_order')
            self.assertEqual(config.validate(c)['readout_order'], ['ea','ec'])
            for bad in ([], ['ec','ec'], 'ec', ['ec','ea','ec']):
                with self.assertRaises(ValueError):
                    config.validate(dict(c,readout_order=bad))

    def test_order_swaps_only_detection_and_preserves_physical_counts(self):
        exp = 'entanglement_no_mirror'
        with m.scope(PROFILE, exp):
            c = configuration(exp)
            c.update(detection_ea_us=300.,detection_ec_us=400.,threshold_ea=5,threshold_ec=8)
            # Exercise strict threshold equality for EA, and a bright EC.
            counts = {'ea':(2,3), 'ec':(4,5)}
            for basis in ('zz','mw_detuned'):
                reference = None
                for order in (['ea','ec'], ['ec','ea']):
                    c.update(basis=basis,readout_order=order)
                    raw = [v for ion in order for v in counts[ion]]
                    p = build(exp, c)
                    events, rows = simulate(p, guard_counts=PASS, readout_counts=raw)
                    start, stop = p.label_dict['detect'], p.label_dict['decide_init']
                    gates = [e for e in events if start <= e[1] < stop and e[4] == m.hd.counter_control_port]
                    self.assertEqual(len(gates),4)
                    for i,ion in enumerate(order):
                        on,off = gates[2*i:2*i+2]
                        self.assertEqual(level(on,m.OUTPUTS['AOMA']), int(ion=='ea'))
                        self.assertEqual(level(on,m.OUTPUTS['AOMC']), int(ion=='ec'))
                        self.assertEqual(off[0]-on[0], 100*c['detection_'+ion+'_us']+3)
                    other = [e for e in events if not start <= e[1] < stop]
                    if reference is not None:
                        self.assertEqual(other, reference)
                    reference = other
                    b = acquisition(exp).decode(rows[6:],c)
                    self.assertEqual(b['readout_order'],order)
                    self.assertEqual(b['state_words'][:4],raw)
                    self.assertEqual(b['state_counts_by_pmt']['ea'],dict(PMT1=2,PMT2=3))
                    self.assertEqual(b['state_counts_by_pmt']['ec'],dict(PMT1=4,PMT2=5))
                    self.assertEqual(b['state_counts'],dict(ea=5,ec=9))
                    self.assertEqual(b['state_label'],'01')
