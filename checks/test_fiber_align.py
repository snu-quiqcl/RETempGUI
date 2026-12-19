"""Offline Fiber Align tests. No connected hardware or production presets required."""
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5 import QtCore, QtWidgets as W

from labremote.api.devices import Devices
from labremote.configuration import experiment_settings
from labremote.devices.fpga import mapping
from labremote.devices.fpga.worker import FPGAWorker
from labremote.devices.motors.worker import MotorWorker
from labremote.experiments.decay import config
from labremote.experiments.fiber_align import model
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.parameters import DeviceProxy
from labremote.runtime.workflow_queue import QueueRunner
from labremote.ui.experiment_workspace import ExperimentWorkspace
from labremote.ui.workflow_parameters import WorkflowJobDialog

APP = W.QApplication.instance() or W.QApplication([])


def simulated_board(name='fiber_test'):
    doc = mapping.default_document(name)
    doc['pins']['ja_7'] = 'SimTrigger'
    return mapping.Profile(doc)


def profile(chamber, mode='171_dual'):
    d = config.defaults(chamber, mode)
    d['roles'] = {k: 'signal:' + v if v else None for k, v in d['roles'].items()}
    d['roles']['TRIG'] = 'signal:SimTrigger'
    d.update(outer_loop=1, run_number=1000, outer_loop_in_fpga=1, wo_cooling_number=10)
    return d


def settings(chamber='EA', **kw):
    with patch.object(model, 'decay_profile', profile):
        c = model.defaults(chamber)
    c.update(settle_ms=0., max_trials=1, target_pct=1., excitation=False)
    c.update(kw)
    return c


class Policy(unittest.TestCase):
    def exercise(self, values, **kw):
        samples = iter(values)
        self.records = []
        result = model.align(settings(**kw), lambda *args: dict(ratio_pct=next(samples)), self.records.append)
        self.assertIsNone(next(samples, None))
        return result

    def test_initial_confirmation_and_rejected_spike(self):
        self.assertTrue(self.exercise([1., 1.1]))
        self.assertEqual([p['step'] for p in self.records], [0, 0])
        self.assertFalse(self.exercise([1.6, .6, .62, .61]))
        self.assertEqual([p['action'] for p in self.records], ['Initial', 'Unconfirmed', 'Plateau', 'Plateau'])

    def test_first_decline_and_peak_return(self):
        self.assertTrue(self.exercise([.8, .6, .8, 1., 1.02, 1.3, 1., 1.2, 1.1]))
        self.assertEqual([p['step'] for p in self.records], [0, 1, -1, -1, -1, 1, 1, -1, 0])
        self.assertEqual(self.records[-2]['action'], 'Returned')
        self.assertEqual(self.records[-1]['action'], 'Verified')

    def test_groups_trials_and_bounds(self):
        self.assertFalse(self.exercise([.4] * 9, max_trials=2, excitation=True))
        self.assertEqual([p['motor'] for p in self.records[1:]], ['EA_px','EA_py','EA_sx','EA_sy'] * 2)
        self.assertTrue(all(p['step'] == 1 for p in self.records[1:]))
        self.assertFalse(self.exercise([.1, .11, .15, .20, .30], max_trials=3, max_steps=2))
        self.assertEqual(self.records[1]['action'], 'Continue')
        self.assertEqual(self.records[-1]['action'], 'Step limit')
        with self.assertRaisesRegex(ValueError, 'No decay signal'):
            self.exercise([0])

    def test_invalid_settings(self):
        p = simulated_board()
        with mapping.scope(p, 'decay'):
            c = model.validate(settings(), 'EA')
            for params in ({'chamber':'EC'}, {'collection':False}, {'x_step_um':0},
                           {'change_pct':float('nan')}, {'max_trials':True}, {'signal':'unknown'},
                           {'decay':profile('EC')}, {'signal':'PMT2', 'decay':profile('EA','171_single')}):
                with self.assertRaises(ValueError):
                    model.validate(dict(c, **params), 'EA')

    def test_seed_from_saved_decay_preserves_timing_and_mapping(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(config, 'ROOT', Path(temp)), \
                mapping.scope(simulated_board(), 'decay'):
            path = Path(temp) / 'EC_171_dual.json'
            stored = dict(profile('EC'), outer_loop=37, TIME_COOL=1357)
            experiment_settings.save(path, stored)
            before = path.read_bytes()
            c = model.validate(model.defaults('EC'), 'EC')
            self.assertEqual(c['decay'], dict(stored, outer_loop=1))
            self.assertEqual(path.read_bytes(), before)
            c['decay']['TIME_COOL'] = 1234
            preset = Path(temp) / 'EC.json'
            experiment_settings.save(preset, c)
            self.assertEqual(model.validate(experiment_settings.read(preset), 'EC'), c)
            self.assertEqual(path.read_bytes(), before)


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.bindings = {}
        self.workers = []
        for stub in (patch.object(model, 'decay_profile', profile),
                     patch.object(model, 'path', lambda ch:self.folder/(ch+'.json')),
                     patch('labremote.ui.mapping_persistence.destination', lambda v:model.path(v.chamber)),
                     patch('labremote.runtime.recording.RunRecord')):
            stub.start()
            self.addCleanup(stub.stop)
        self.worker = FPGAWorker('fiber_test')
        self.worker.profile = simulated_board()
        self.add(self.worker, SimpleNamespace(controller=Mock()))
        self.moved = []
        for ch in ('EA','EC'):
            for name in model.motors_for(settings(ch, excitation=True), ch):
                w = MotorWorker()
                w.name = name
                data = dict(position=5.)
                def move(value, data=data, name=name):
                    data['position'] = value
                    self.moved.append((name, value))
                raw = SimpleNamespace(position=SimpleNamespace(get=lambda data=data:data['position'], set=move),
                                      status=SimpleNamespace(get=lambda data=data:dict(data, status='standby', online=True)),
                                      stop_request=Mock())
                self.add(w, raw)
        self.api = Devices(self.bindings).fpga('fiber_test')

    def add(self, w, raw):
        w._execution_device = ('mock', 123, w.name)
        w.raw_device = raw
        w.ps = DeviceProxy(raw, w._execution_device, w.family)
        self.workers.append(w)
        self.bindings[w.name] = (w.family, w.operation_bridge)
        w.start()

    def tearDown(self):
        for w in self.workers:
            w.shutdown()
            self.assertTrue(w.wait(5000))
        APP.processEvents()

    def feed(self, values):
        samples = iter(values)
        def run(controller, d, cancelled, rows, received, event):
            n = next(samples)
            for batch in range(d['outer_loop']):
                event(dict(event='started', batch=batch))
                bins = d['MAX_TIME_DIFFERENCE']
                h = [[0]*bins for _ in range(2 if d['mode'].endswith('dual') else 1)]
                h[0][d['DECAY_THRESHOLD']-1] = 999
                h[0][d['DECAY_THRESHOLD']] = n
                if len(h) == 2:
                    h[1][-1] = 1
                received(dict(histograms=h, batch=batch, batch_complete=True,
                              trials=model.trials(d)//d['outer_loop']))
        return patch('labremote.experiments.decay.acquisition.run', side_effect=run)

    def test_measure_readback_return_and_gate(self):
        c = settings(signal='PMT1')
        c['decay']['outer_loop'] = 2
        with self.feed([80, 110, 80, 106, 107, 109]):
            result = self.api.run_fiber_align('EA', settings=c, directory=self.folder).wait(15)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual([m for m, _ in self.moved], ['EA_px', 'EA_px', 'EA_px', 'EA_py'])
        self.assertAlmostEqual(self.moved[2][1], 5.0002)
        self.assertEqual(result['measurements'][-1]['counts'], 218)
        self.assertEqual(result['metrics']['ratio_pct'], 1.09)
        saved = json.loads((Path(result['folder'])/'results.json').read_text(encoding='utf8'))
        self.assertEqual(saved['outcome'], 'verified')
        self.assertTrue((Path(result['folder'])/'batches.jsonl').exists())

    def test_decay_sequence_and_fifo_at_initial_position(self):
        # Only the hardware is mocked here. Use the production sequencer,
        # FIFO decoder, batch callbacks and cleanup for both measurements.
        c = settings('EC')
        d = c['decay']
        flat = [0] * (2 * d['MAX_TIME_DIFFERENCE'])
        flat[d['DECAY_THRESHOLD'] - 1] = 3000
        flat[d['DECAY_THRESHOLD']] = 80
        flat[-1] = 20
        rows = [flat[i:i + 3] + [100] for i in range(0, len(flat), 3)]
        controller = self.worker.raw_device.controller
        device = controller.device
        device.fifo_data_length.side_effect = [0, len(rows)] * 2
        device.read_fifo_data.return_value = rows
        device.sequencer_running_status.return_value = 'stopped'
        result = self.api.run_fiber_align('EC', settings=c, directory=self.folder).wait(15)
        self.assertEqual(result['outcome'], 'verified')
        self.assertEqual(result['metrics'], dict(points=2, ratio_pct=1.))
        self.assertFalse(self.moved)
        self.assertEqual(device.start_sequencer.call_count, 2)
        self.assertEqual(controller._run.call_count, 4)

    def test_cancel_and_limits(self):
        start = threading.Event()
        def wait(controller, d, cancel, *args):
            start.set()
            while not cancel.is_set():
                QtCore.QThread.msleep(5)
            raise OperationCancelled('Test cancellation')
        with patch('labremote.experiments.decay.acquisition.run', side_effect=wait):
            h = self.api.run_fiber_align('EA', settings=settings(), directory=self.folder)
            try:
                self.assertTrue(start.wait(5), str(h.error))
                with self.assertRaises(RuntimeError):
                    self.api.run_fiber_align('EC', settings=settings('EC'), directory=self.folder)
                with self.assertRaisesRegex(RuntimeError, 'Stop Fiber Align'):
                    Devices(self.bindings).motor('EA_px').move(5.01).wait(2)
                with self.assertRaisesRegex(RuntimeError, 'Stop Fiber Align'):
                    self.api.set_output('SimTrigger', True).wait(2)
            finally:
                h.request_cancel()
            with self.assertRaises(OperationCancelled):
                h.wait(10)
        with self.feed([40]):
            h = self.api.run_fiber_align('EA', settings=settings(x_step_um=8000.), directory=self.folder)
            with self.assertRaisesRegex(ValueError, 'travel limits'):
                h.wait(10)
        self.assertFalse(self.moved)
        statuses = {json.loads(p.read_text(encoding='utf8'))['status'] for p in self.folder.rglob('results.json')}
        self.assertEqual(statuses, {'failed','cancelled'})

    def test_workspace_queue_and_frozen_routes(self):
        host = W.QMainWindow()
        host.family_tabs = {'fpga': {self.worker.name:SimpleNamespace(worker=self.worker)}}
        host.queue_tab = SimpleNamespace(still_running=lambda:False, jobs=[], refresh=lambda *_:None)
        host._bindings = lambda:self.bindings
        ui = ExperimentWorkspace(host)
        self.addCleanup(host.deleteLater)
        self.addCleanup(ui.deleteLater)
        self.addCleanup(ui.shutdown)
        views = []
        for ch in ('EA','EC'):
            slot = next(s for s in ui.slots if s.title == ch+' Fiber Align')
            slot.choice.setCurrentIndex(slot.choice.findData(self.worker.name))
            view = slot.current
            self.assertIsNotNone(view, slot.info.text())
            views.append(view)
            view.mode.setCurrentIndex(view.mode.findData('174_single'))
            self.assertNotIn(('roles','PMT2'), view.mapping.choices)
            self.assertNotIn(('roles','EOM_7G1'), view.mapping.choices)
            view.populate(settings(ch))
            self.assertIn(('roles','PMT2'), view.mapping.choices)
            slot.add_to_queue()
            self.assertIn('Queue', slot.info.text())
            view.fields['target_pct'].setValue(42.)
        plan = dict(schema_version=1, repeat=1, jobs=host.queue_tab.jobs)
        packed = experiment_settings.plan(plan, encode=True)
        self.assertIn('fpga_mapping', packed['jobs'][0]['parameters']['settings']['decay'])
        jobs = experiment_settings.plan(packed, encode=False)['jobs']
        self.assertEqual([j['parameters']['experiment_chamber'] for j in jobs], ['EA','EC'])
        self.assertEqual(jobs[0]['parameters']['settings']['target_pct'], 1.)
        dialog = WorkflowJobDialog(jobs[0], bindings_provider=host._bindings)
        self.addCleanup(dialog.deleteLater)
        self.assertIn(('settings','decay','roles','PMT1'), dialog.pin_settings.rows)
        dialog.editor.fields['decay.TIME_COOL'].setText('12.34')
        dialog.accept()
        self.assertEqual(dialog.result(), W.QDialog.Accepted, dialog.error.text())
        self.assertEqual(dialog.job['parameters']['settings']['decay']['TIME_COOL'], 1234)
        with self.feed([96, 97, 104, 105]*2):
            queue = QueueRunner(self.bindings, dict(plan, jobs=jobs), self.folder)
            state = queue.run()
        self.assertEqual(state['status'], 'completed', [s.get('reason') for s in state['steps']])
        self.assertEqual([name for name,_ in self.moved], ['EA_px','EA_py','EC_px','EC_py'])
        self.assertEqual([v.worker.fiber_align_runners[v.chamber].state['outcome'] for v in views],
                         ['verified', 'verified'])
        with self.feed([67, 68, 69]):
            state = QueueRunner(self.bindings, dict(plan, jobs=jobs[:1]), self.folder).run()
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(views[0].worker.fiber_align_runners['EA'].state['outcome'], 'target_not_met')


if __name__ == '__main__':
    unittest.main()
