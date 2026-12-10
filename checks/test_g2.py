"""Run: python -m unittest discover -s checks -p test_g2.py -v

No physical FPGA, user presets or light outputs are accessed.
"""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import json
import math
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import numpy as np
from PyQt5.QtWidgets import QApplication, QComboBox
from labremote.devices.fpga import mapping
from labremote.experiments.g2 import config
from labremote.experiments.g2.sequence import build_program
from labremote.experiments.g2.acquisition import decode, run, CleanupError
from labremote.experiments.g2.analysis import Accumulator, evaluate
from labremote.experiments.g2.storage import load_result
from labremote.runtime.errors import OperationCancelled, AcquisitionTimeout
from labremote.runtime.json_storage import read_json, save_json

APP = QApplication.instance() or QApplication([])
PROFILE = mapping.Profile(mapping.default_document('fpga_g2_test'))


def settings(**changes):
    pins = [p for p in mapping.PINS if 'stopwatch' in mapping.capability(p)]
    names = PROFILE.document()['pins']
    return dict(config.defaults(), inputs=dict(PMTA='signal:' + names[pins[0]], PMTC='signal:' + names[pins[1]]),
                **dict(dict(gate_ns=100, range_ns=5., baseline_min_ns=3.75,
                            trials_per_batch=10, batches=2), **changes))


def event(c, a=16, b=16, first=True, second=True):
    h = config.hardware(c)
    flags = (int(first) << h.PMTA_stopwatch_stopped_TLI) | (int(second) << h.PMTC_stopwatch_stopped_TLI)
    return flags, a, b


def emulate(c, events, dirty=True):
    """Execute vendor IR, including unsigned arithmetic/branch encoding."""
    s = build_program(c)
    s.program(show=False, target=Mock())
    regs = [65535 if dirty else 0] * 32
    memory = [65535 if dirty else 0] * 1024
    pc, rows, reads = 0, [], {}
    events = iter(events)
    h = config.hardware(c)
    for step in range(4000000):
        _, op, a, b, d, u, v, _ = s.program_list[pc]
        pc += 1
        if op == 'loadi': regs[d] = u
        elif op == 'addi': regs[d] = (regs[a] + u) & 65535
        elif op == 'sub': regs[d] = (regs[a] - regs[b]) & 65535
        elif op == 'load_word': regs[d] = memory[regs[a]]
        elif op == 'store_word': memory[regs[a]] = regs[d]
        elif op == 'blti':
            if regs[a] < 256 * b + d: pc = s._get_raw_address(v)
        elif op == 'beqi':
            if regs[a] & u == (256 * b + d) & u: pc = s._get_raw_address(v)
        elif op == 'jump': pc = s._get_raw_address(v)
        elif op == 'trigger_out':
            if u & (1 << h.PMTA_stopwatch_start):
                assert u & (1 << h.PMTC_stopwatch_start), 'Starts must be simultaneous'
                flags, ta, tc = next(events)
                reads = {h.Trigger_level: flags, h.PMTA_stopwatch_result: ta, h.PMTC_stopwatch_result: tc}
        elif op == 'read': regs[d] = reads[u]
        elif op == 'write': rows.append([regs[a], regs[b], regs[d], u])
        elif op == 'stop': return rows
        elif op not in ('nop', 'waiti'): raise AssertionError('Unexpected instruction (including external writes): ' + op)
    raise AssertionError('Nonterminating sequencer')


class ScopedTests(unittest.TestCase):
    def setUp(self):
        self.context = mapping.scope(PROFILE, 'g2')
        self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)


class SequenceTests(ScopedTests):
    def test_signed_lag_both_edges_and_outside_range(self):
        c = settings(trials_per_batch=5)
        d = decode(emulate(c, [event(c, 20, 20), event(c, 20, 16), event(c, 20, 24),
                               event(c, 20, 15), event(c, 20, 25)]), c)
        self.assertEqual(d['histogram'], [1, 0, 0, 0, 1, 0, 0, 0, 1])
        self.assertEqual(d['pairs'], 5)
        self.assertEqual(d['singles'], [5, 5])

    def test_gate_edges_and_missing_stop_flags(self):
        c = settings(trials_per_batch=6)
        lower = config.GATE_ORIGIN_TICKS
        upper = lower + round(c['gate_ns'] / config.TICK_NS)
        d = decode(emulate(c, [event(c, lower, lower), event(c, upper - 1, upper - 1),
            event(c, lower - 1, lower), event(c, upper, upper),
            event(c, first=False), event(c, second=False)]), c)
        self.assertEqual(d['pairs'], 2)
        self.assertEqual(d['singles'], [3, 4])
        self.assertEqual(sum(d['histogram']), 2)

    def test_empty_trials_terminate_and_clear_dirty_memory(self):
        c = settings()
        d = decode(emulate(c, [event(c, first=False, second=False)] * 10), c)
        self.assertEqual(d['trials'], 10)
        self.assertEqual(sum(d['histogram']), 0)

    def test_full_batch_does_not_overflow(self):
        c = settings(trials_per_batch=60000)
        d = decode(emulate(c, [event(c)] * 60000), c)
        self.assertEqual(d['histogram'][4], 60000)
        self.assertEqual(d['trials'], 60000)

    def test_padding_and_maximum_geometry(self):
        for extent in (6.25, 600.):
            c = settings(range_ns=extent, gate_ns=1000)
            rows = emulate(c, [event(c)] * 10)
            self.assertEqual(sum(decode(rows, c)['histogram']), 10)
            if config.padded_words(c) > config.bin_count(c):
                rows[config.padded_words(c) // 3 - 1][2] = 1
                with self.assertRaisesRegex(ValueError, 'padding'): decode(rows, c)

    def test_missing_tags_and_inconsistent_counts_rejected(self):
        c = settings()
        rows = emulate(c, [event(c)] * 10)
        for bad in (rows[:-1], [*rows[:-1], [10, 10, 1, 999]]):
            with self.assertRaises(ValueError): decode(bad, c)
        rows[-2][0] -= 1
        with self.assertRaisesRegex(ValueError, 'counts'): decode(rows, c)

    def test_geometry_and_physical_mapping_validation(self):
        for changes in (dict(gate_ns=101), dict(range_ns=5.1), dict(central_bins=2),
                        dict(central_bins=7), dict(trials_per_batch=65536), dict(center_ns=5)):
            with self.subTest(changes=changes), self.assertRaises(ValueError): config.validate(settings(**changes))
        c = settings()
        c['inputs']['PMTC'] = c['inputs']['PMTA']
        with self.assertRaises(ValueError): config.validate(c)
        with self.assertRaises(ValueError): config.validate(config.defaults())


class AnalysisTests(ScopedTests):
    def reference(self):
        c = settings(trials_per_batch=50000, batches=100)
        k = np.arange(-4, 5)
        # Exactly linear finite-gate triangle, 1,000 counts at zero.
        h = (1000 * (1 - np.abs(k) / 80)).astype(int).tolist()
        h[4] = 200
        data = dict(histogram=h, trials=5000000, singles=[100000, 100000], pairs=sum(h), completed_batches=100)
        return c, data

    def test_gate_correction_and_mu_and_reference_error(self):
        c, data = self.reference()
        c['antibunching'] = .1
        m = evaluate(data, c)
        self.assertAlmostEqual(m['central_g2'], .2, delta=.0002)
        self.assertAlmostEqual(m['mu_eff'], .7, delta=.0004)
        self.assertAlmostEqual(m['mu_eff_error'], 2 * m['central_g2_error'])
        self.assertAlmostEqual(m['central_g2_error'], m['central_g2'] * math.sqrt(1/200 + 1/m['baseline_counts']))
        self.assertTrue(m['low_occupancy'])

    def test_native_roi_independent_of_display_rebin_and_no_clipping(self):
        c, data = self.reference()
        c.update(central_bins=3, antibunching=0.)
        before = evaluate(data, c)
        c['display_bin_ticks'] = 4
        after = evaluate(data, c)
        self.assertEqual(before, after)
        self.assertLess(after['mu_eff'], 0.)
        self.assertEqual(after['central_width_ns'], 3.75)

    def test_absent_reference_or_central_counts_have_no_false_precision(self):
        c = settings()
        data = Accumulator(c).data()
        self.assertIsNone(evaluate(data, c)['central_g2'])
        data['histogram'][0] = 10
        m = evaluate(data, c)
        self.assertEqual(m['central_g2'], 0.)
        self.assertIsNone(m['central_g2_error'])

    def test_batch_identity_and_large_host_accumulation(self):
        c = settings(trials_per_batch=60000)
        acc = Accumulator(c)
        b = dict(decode(emulate(c, [event(c)] * 60000), c), batch=0)
        acc.add(b)
        with self.assertRaises(ValueError): acc.add(b)
        b['batch'] = 1
        acc.add(b)
        self.assertEqual(acc.data()['histogram'][4], 120000)


class FakeDevice:
    def __init__(self, c):
        with mapping.scope(PROFILE, 'g2'):
            self.template = emulate(c, [event(c)] * c['trials_per_batch'])
        self.rows, self.batch, self.stops, self.uploads = [], 0, 0, 0
        self.hold_after = None
        self.corrupt = self.bad_stop = False
        self.active = False
        self.started = threading.Event()
    def load_prog(self, *args): self.uploads += 1
    def start_sequencer(self):
        self.batch += 1
        self.active = True
        self.rows = deepcopy(self.template)
        if self.corrupt: self.rows[-1][-1] = 999
        self.started.set()
    def sequencer_running_status(self):
        if self.active and (self.rows or self.hold_after is not None and self.batch >= self.hold_after): return 'running'
        return 'stopped'
    def fifo_data_length(self): return len(self.rows)
    def read_fifo_data(self, n):
        result, self.rows = self.rows[:n], self.rows[n:]
        return result
    def stop_sequencer(self):
        self.stops += 1
        if not self.bad_stop:
            self.active, self.rows = False, []
    def close(self): pass


class AcquisitionTests(ScopedTests):
    def test_one_upload_multiple_batches_and_no_output_methods(self):
        c = settings()
        device, batches, cleanup = FakeDevice(c), [], []
        controller = SimpleNamespace(device=device, _idle=lambda: None)
        run(controller, c, threading.Event(), lambda *a: None, batches.append, cleanup.append)
        self.assertEqual([b['batch'] for b in batches], [0, 1])
        # load_prog writes one instruction at a time, exactly one whole upload.
        s = build_program(c)
        self.assertEqual(device.uploads, len(s.program_list))
        self.assertEqual(cleanup, ['completed'])
        self.assertEqual(device.stops, 1)

    def test_timeout_stops_and_excludes_uncompleted_batch(self):
        c = settings(timeout_s=.1)
        d = FakeDevice(c)
        d.hold_after = 1
        batch = Mock()
        with self.assertRaises(AcquisitionTimeout):
            run(SimpleNamespace(device=d, _idle=lambda: None), c, threading.Event(), lambda *a: None, batch)
        batch.assert_not_called()
        self.assertEqual(d.sequencer_running_status(), 'stopped')

    def test_stop_failure_is_connection_error_even_when_cancelled(self):
        c = settings()
        d = FakeDevice(c)
        d.hold_after, d.bad_stop = 1, True
        cancelled = threading.Event()
        with self.assertRaises(CleanupError):
            run(SimpleNamespace(device=d, _idle=lambda: None), c, cancelled,
                lambda *a: cancelled.set(), lambda *a: None)


class IntegrationTests(ScopedTests):
    def setUp(self):
        super().setUp()
        # Short, repository-local paths also work in Windows sandbox runners.
        temporary_root = Path(__file__).resolve().parents[1] / '.verification'
        temporary_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=temporary_root)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.c = settings()
        self.record = patch('labremote.runtime.recording.RunRecord')
        self.record.start()
        self.addCleanup(self.record.stop)
        from labremote.devices.fpga.worker import FPGAWorker
        from labremote.devices.fpga.controller import Controller
        from labremote.devices.fpga.adapter import FPGAAdapter
        from labremote.runtime.parameters import DeviceProxy
        from labremote.api.devices import device_api
        with patch.object(mapping, 'load_profile', return_value=PROFILE):
            self.worker = FPGAWorker(PROFILE.device_id)
        self.device = FakeDevice(self.c)
        controller = Controller()
        controller.device = self.device
        raw = FPGAAdapter(controller)
        self.worker.raw_device = self.worker.cli = raw
        self.worker._execution_device = ('serial', 'fake', 'g2')
        self.worker.ps = DeviceProxy(raw, self.worker._execution_device, 'fpga')
        self.worker.start()
        self.api = device_api(self.worker)

    def tearDown(self):
        self.worker.cancel_backgrounds()
        self.worker.g2_runner.join()
        self.worker.shutdown()
        self.assertTrue(self.worker.wait(8000))
        APP.processEvents()

    def start(self):
        return self.api.run_g2(settings=self.c, directory=self.path)

    def test_real_worker_runner_archive_roundtrip(self):
        report = self.start().wait(15)
        self.worker.g2_runner.join()
        folder = Path(report['folder'])
        self.assertEqual(report['status'], 'completed')
        self.assertEqual(report['cleanup_status'], 'completed')
        loaded, c, data = load_result(folder / 'results.json')
        self.assertEqual(c, self.c)
        self.assertEqual(data['trials'], 20)
        self.assertEqual(data['histogram'][4], 20)
        for name in ('raw_fifo.csv', 'batches.jsonl', 'histogram.csv', 'g2.png', 'fpga_mapping.json', 'source/sequence.py'):
            self.assertTrue((folder / name).is_file(), name)
        # Crash recovery replays a journal beyond the last atomic checkpoint.
        doc = read_json(folder / 'results.json')
        doc.update(status='running', completed_batches=0, data=Accumulator(c).data())
        save_json(folder / 'results.json', doc)
        with (folder / 'batches.jsonl').open('a') as stream: stream.write('{"incomplete":')
        recovered, _, again = load_result(folder / 'results.json')
        self.assertEqual(recovered['status'], 'interrupted')
        self.assertEqual(again, data)

    def test_cancel_preserves_completed_batches_and_queued_requests(self):
        self.device.hold_after = 2
        handle = self.start()
        self.assertTrue(self.device.started.wait(5))
        pending = self.api._submit('CONFLICT', lambda w: True)
        self.assertEqual(pending.status,'queued');self.assertFalse(pending.done.is_set())
        # Deterministic hook: wait until the second batch has supplied its rows.
        import time
        deadline = time.monotonic() + 5
        while self.device.batch < 2 and time.monotonic() < deadline: time.sleep(.01)
        self.assertEqual(self.device.batch, 2)
        handle.request_cancel()
        with self.assertRaises(OperationCancelled): handle.wait(15)
        self.assertTrue(pending.wait(5))
        self.worker.g2_runner.join()
        result = self.worker.g2_runner.result
        self.assertEqual(result['data']['completed_batches'], 1)
        self.assertEqual(result['report']['status'], 'cancelled')
        self.assertEqual(result['report']['cleanup_status'], 'completed')
        _, _, data = load_result(Path(result['report']['folder']) / 'results.json')
        self.assertEqual(data['trials'], 10)

    def test_bad_fifo_retained_but_not_accumulated(self):
        self.device.corrupt = True
        with self.assertRaises(ValueError): self.start().wait(15)
        self.worker.g2_runner.join()
        result = self.worker.g2_runner.result
        self.assertEqual(result['data']['trials'], 0)
        self.assertEqual(result['report']['status'], 'failed')
        self.assertIn('999', (Path(result['report']['folder']) / 'raw_fifo.csv').read_text())

    def test_frozen_queue_repeats_use_separate_archives(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner
        source = 'def main(devices):\n    from labremote.runtime.experiment_jobs import execute\n    return execute(devices)\n'
        job = source_job(source, 'builtin_experiment.py', 'g2',
                         dict(kind='G2Tab', fpga=self.worker.name, settings=self.c), PROFILE)
        job['repeat'] = 2
        runner = QueueRunner({self.worker.name: ('fpga', self.worker.operation_bridge)},
                             dict(schema_version=1, repeat=1, jobs=[job]), self.path)
        result = runner.run()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.device.batch, 4)
        files = list(self.path.rglob('results.json'))
        self.assertEqual(len(files), 2)
        for path in files:
            self.assertEqual(load_result(path)[2]['trials'], 20)

    def test_workspace_entry_creates_the_new_tab(self):
        from PyQt5 import QtWidgets as W
        from labremote.ui.experiment_workspace import ExperimentWorkspace
        host = W.QWidget()
        host.family_tabs = {'fpga': {self.worker.name: SimpleNamespace(worker=self.worker)}}
        host.queue_tab = SimpleNamespace(still_running=lambda: False)
        host._bindings = lambda: {self.worker.name: ('fpga', self.worker.operation_bridge)}
        with patch('labremote.ui.mapping_persistence.bind'), patch.object(config, 'load', return_value=self.c):
            workspace = ExperimentWorkspace(host)
            slot = next(s for s in workspace.slots if s.title == 'g2')
            slot.choice.setCurrentIndex(slot.choice.findData(self.worker.name))
        try:
            self.assertIsNone(slot._selection_error)
            self.assertEqual(type(slot.current).__name__, 'G2Tab')
            self.assertEqual(workspace.tabText(workspace.indexOf(slot)), 'g2')
        finally:
            workspace.shutdown()
            workspace.deleteLater()
            host.deleteLater()

    def test_ui_reanalysis_queue_mapping_and_settings_roundtrip(self):
        from labremote.experiments.g2.tab import G2Tab
        from labremote.ui.queue_fpga import QueueFPGASettings
        from labremote.runtime.experiment_jobs import make_job, execute
        from labremote.configuration.experiment_settings import save, read
        # Prevent all writes to the user's actual preset tree.
        with patch('labremote.ui.mapping_persistence.bind'), patch.object(config, 'load', return_value=self.c):
            view = G2Tab(self.worker)
        try:
            self.assertEqual(set(view.mapping.choices), {('inputs', 'PMTA'), ('inputs', 'PMTC')})
            view.render(Accumulator(self.c).data(), self.c)
            view.fields['antibunching'].setValue(.2)
            self.assertEqual(view.analysis_settings()['antibunching'], .2)
            self.assertEqual(view.metric_labels['central_g2'].text(), '—')
            save(self.path / 'preset.json', view.value())
            self.assertEqual(config.validate(read(self.path / 'preset.json')), view.value())
            self.assertEqual(set(read_json(self.path / 'preset.json')['fpga_mapping']['signals']), {'PMTA', 'PMTC'})
            job = make_job(view, self.worker, 'g2')
            target = QComboBox()
            target.addItem(PROFILE.alias, PROFILE.device_id)
            editor = QueueFPGASettings(job, target, None)
            self.assertEqual(len(editor.rows), 2)
            frozen, document = editor.value(job['parameters'])
            self.assertEqual(frozen['settings']['inputs'], self.c['inputs'])
            # Execute the exact built-in Queue adapter through the real worker.
            devices = SimpleNamespace(parameters=job['parameters'], run_directory=str(self.path), fpga=lambda name: self.api)
            result = execute(devices)
            self.worker.g2_runner.join()
            self.assertEqual(result['status'], 'completed')
            view.progress('G2', self.worker.g2_runner.state)
            view.fields['antibunching'].setValue(.4)
            first = float(view.metric_labels['mu_eff'].text().split()[0]) if view.metric_labels['mu_eff'].text() != '—' else None
            self.assertIsNone(first)  # Fake data have no reference counts.
            self.assertEqual(view.analysis_settings()['antibunching'], .4)
            editor.deleteLater()
        finally:
            view.shutdown()
            view.deleteLater()


if __name__ == '__main__':
    unittest.main()
