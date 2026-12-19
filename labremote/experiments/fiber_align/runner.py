"""Fiber alignment using the motor FIFO and the normal, cancellable Decay sequence."""
from contextlib import ExitStack
from datetime import datetime
import json
import math
import time

import numpy as np

from labremote.api.devices import DeviceAPI, device_api
from labremote.configuration.device_config import load_device_config
from labremote.data_paths import tab_data_directory
from labremote.devices.fpga.mapping import bound_methods, write_snapshot
from labremote.experiments.decay import acquisition
from labremote.experiments.decay_scan.model import counts
from labremote.experiments.decay_scan.runner import DecayScanRunner
from labremote.runtime.characterization_guard import join_completed
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.jobs import WorkflowGroup
from labremote.runtime.json_storage import save_json
from labremote.runtime.queue_archive import active as queue_active
from labremote.runtime.storage_paths import compact_run_folder
from labremote.runtime.workflow_runner import WorkflowTask, _TASK_LOCK, motor_identity
from . import model


def timestamp():
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


@bound_methods('decay')
class FiberAlignRunner(WorkflowTask):
    def __init__(self, worker, chamber):
        super().__init__(worker, 'FIBER_ALIGN')
        self.chamber = chamber
        self.exclusive_fpga = True

    def start(self, motors, settings, *, directory=None, parent=None):
        c = model.validate(settings, self.chamber)
        workers = [m.worker for m in motors]
        if [w.name for w in workers] != model.motors_for(c, self.chamber):
            raise ValueError('Fiber Align motor names do not match the selected chamber and groups')
        if any(w.family != 'motors' for w in workers) or len(set(map(motor_identity, workers))) != len(workers):
            raise ValueError('Select distinct fiber motors')
        participants = (self.worker, *workers)
        join_completed(participants)
        # Check the device FIFOs and register the task atomically with respect
        # to manual commands. Release the locks before any device I/O.
        with _TASK_LOCK, ExitStack() as locks:
            for w in participants:
                locks.enter_context(w._lock)
            for w in participants:
                if any(t.running() for t in w._background_tasks) or w.has_foreground_requests():
                    raise RuntimeError(f'{w.name} is busy')
            return self.launch(lambda: self.run_align(c, workers, directory), participants, c, parent)

    def acquire(self, d, rows, received, batch):
        from labremote.devices.fpga.adapter import Cancellation
        api = DeviceAPI(self.worker, group=self.group)
        return self.call(api._submit('FIBER_ALIGN_ACQUIRE', lambda w: acquisition.run(
            w.raw_device.controller, d, Cancellation(), rows, received, batch)))

    def run_align(self, c, workers, directory):
        d = c['decay']
        apis = {w.name: device_api(w, group=self.group) for w in workers}
        axes = {name: axis for _, axis, name in model.axes(c, self.chamber)}
        steps = {m: c[a + '_step_um'] for m, a in axes.items()}
        start = time.monotonic()
        folder = compact_run_folder(tab_data_directory(directory, 'fiber_align', self.chamber) /
                                    (datetime.now().strftime('%Y%m%d_%H%M%S_') + self.handle.request_id[:8]))
        folder.mkdir(parents=True, exist_ok=queue_active())
        write_snapshot(folder)
        history, positions, origins, scales, limits = [], {}, {}, {}, {}
        offsets = dict.fromkeys(apis, 0)
        report = dict(schema_version=1, experiment='fiber_align', chamber=self.chamber,
                      fpga=self.worker.name, configuration=c, folder=str(folder),
                      status='running', started_at=timestamp(), error='', stop_errors=[],
                      origin_um=origins, position_um=positions, measurements=history,
                      normalization='gated counts / programmed pulse trials × 100', bin_ns=1.25)
        self.publish(chamber=self.chamber, phase='Checking motors', configuration=c,
                     folder=str(folder), history=[], histogram=None)

        def checkpoint():
            report['elapsed_s'] = time.monotonic() - start
            save_json(folder / 'results.json', report)

        def prepare():
            for name, api in apis.items():
                self.check()
                cfg = load_device_config('motors', name)
                scale = cfg['connection']['um_per_server_unit']
                if not math.isfinite(scale) or scale <= 0:
                    raise ValueError('Invalid motor scale: ' + name)
                scales[name] = scale
                limits[name] = tuple(cfg['limits'][key] * scale for key in ('min_position', 'max_position'))
                native = DecayScanRunner.position(self.call(api.status()))
                origins[name] = positions[name] = native * scale
                if not limits[name][0] <= positions[name] <= limits[name][1]:
                    raise ValueError('Motor outside travel range: ' + name)

        def move(name, direction):
            offsets[name] += direction
            target = origins[name] + steps[name] * offsets[name]
            lo, hi = limits[name]
            if abs(offsets[name]) > c['max_steps'] or not lo <= target <= hi:
                raise ValueError(f'{name} target {target:g} µm outside alignment or travel limits')
            self.publish(phase=f'Moving {name} to {target:.3f} µm')
            scale = scales[name]
            tolerance = min(.001, steps[name] / scale / 4)
            self.check()
            state = self.call(apis[name].move(target / scale, tolerance=tolerance))
            positions[name] = DecayScanRunner.position(state) * scale
            if abs(positions[name] - target) > tolerance * scale:
                raise RuntimeError(f'{name} readback outside tolerance')
            self.wait(c['settle_ms'] / 1000)
            return target

        def measure(trial, name, direction, kind):
            self.check()
            index = len(history) + 1
            target = move(name, direction) if direction else positions.get(name)
            self.check()
            channel_count = 2 if d['mode'].endswith('dual') else 1
            histogram = np.zeros((channel_count, d['MAX_TIME_DIFFERENCE']), dtype=np.int64)
            total = batches = 0

            def log(event):
                raw.write(json.dumps(dict(point=index, **event), ensure_ascii=False) + '\n')
                raw.flush()

            def rows(batch, chunk, values, valid):
                if not valid:
                    log(dict(event='invalid_fifo', batch=batch, values=repr(values)))

            def received(chunk):
                nonlocal total, batches
                hist = np.asarray(chunk['histograms'], dtype=np.int64)
                if hist.shape != histogram.shape or not chunk['batch_complete'] or chunk['batch'] != batches:
                    raise ValueError('Incomplete Fiber Align histogram')
                log(dict(event='histogram', **chunk))
                histogram[:] += hist
                total += chunk['trials']
                batches += 1

            def batch(event):
                log(event)
                if event['event'] == 'started':
                    self.publish(phase=f'{name or self.chamber} · {kind} · batch {batches + 1}/{d["outer_loop"]}',
                                 trial=trial, positions=dict(positions))

            log(dict(event='position', timestamp=timestamp(), motor=name, trial=trial, kind=kind,
                     step=direction, target_um=target, positions_um=dict(positions)))
            self.acquire(d, rows, received, batch)
            if batches != d['outer_loop'] or total != model.trials(d):
                raise ValueError('Incomplete Fiber Align acquisition')
            channel = {'sum': 'sum', 'PMT1': 0, 'PMT2': 1}[c['signal']]
            gated = int(counts(histogram, d['DECAY_THRESHOLD'], channel))
            self.last_histogram = histogram.tolist()
            return dict(index=index, timestamp=timestamp(), positions_um=dict(positions),
                        target_um=target, counts=gated, programmed_trials=total, ratio_pct=100 * gated / total)

        def record(p):
            history.append(p)
            checkpoint()
            self.publish(history=history, histogram=self.last_histogram, trial=p['trial'],
                         phase=(p['motor'] + ' ' + p['action']).strip(), elapsed_s=report['elapsed_s'])

        error = None
        try:
            prepare()
            checkpoint()
            with (folder / 'batches.jsonl').open('w', encoding='utf-8') as raw:
                passed = model.align(c, measure, record)
            self.check()
            report.update(status='completed' if passed else 'failed',
                          outcome='verified' if passed else 'target_not_met',
                          reason='' if passed else 'Target not confirmed within the trial limit')
        except Exception as exc:
            error = exc
            report.update(status='cancelled' if isinstance(exc, OperationCancelled) else 'failed',
                          error=str(exc), continue_allowed=False)
            self.group.stop.set()
            cleanup = WorkflowGroup()
            cleanup.owner = self.group.owner
            cleanup.owns_execution = False
            self.cleanup_group = cleanup
            for w in workers:
                if w.name not in origins:
                    continue
                try:
                    device_api(w, group=cleanup).stop().wait()
                except Exception as stop_error:
                    report['stop_errors'].append(w.name + ': ' + str(stop_error))
        finally:
            report['finished_at'] = timestamp()
            report['metrics'] = dict(points=len(history), ratio_pct=history[-1]['ratio_pct'] if history else None)
            checkpoint()
            self.publish(phase=report['status'], outcome=report.get('outcome', ''),
                         reason=report.get('reason', ''), positions=dict(positions), elapsed_s=report['elapsed_s'])
        if error is not None:
            raise error
        return report
