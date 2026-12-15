"""QWP run snapshots and raw records, independent of the legacy experiments."""
import csv
from datetime import datetime
import json
from pathlib import Path
from contextlib import ExitStack
import time

from labremote.api.devices import DeviceAPI
from labremote.data_paths import tab_data_directory
from labremote.devices.fpga.adapter import Cancellation
from labremote.devices.fpga.mapping import bound_methods, write_snapshot
from labremote.runtime.characterization_guard import join_completed
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.json_storage import save_json
from labremote.runtime.queue_archive import active as queue_active
from labremote.runtime.storage_paths import compact_run_folder
from labremote.runtime.workflow_runner import WorkflowTask
from . import acquisition, analysis, config, decay_reference as reference


def now():
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


@bound_methods('qwp_align')
class QWPAlignRunner(WorkflowTask):
    def __init__(self, worker):
        super().__init__(worker, 'QWP_ALIGN')
        self.exclusive_fpga = True
        self.results = {}

    def start(self, chamber, mode, *, settings=None, settings_file=None, directory=None, parent=None,
              decay_reference=False):
        if settings is not None and settings_file is not None:
            raise ValueError('Choose settings or settings_file')
        c = (config.load(chamber, mode, settings_file) if settings is None
             else config.validate(settings, chamber, mode))
        ref = reference.settings(c) if decay_reference else None
        join_completed((self.worker,))
        dest = tab_data_directory(directory, 'qwp_align', chamber, mode)
        return self.launch(self._execute, (self.worker,), dict(settings=c, directory=str(dest), reference=ref), parent)

    def _execute(self):
        c = self.settings['settings']
        chamber, mode = c['chamber'], c['mode']
        run_id = self.handle.request_id
        ref = self.settings['reference']
        kind = 'decay_reference' if ref is not None else mode
        name = f"{datetime.now():%Y%m%d_%H%M%S}_QWP_{chamber}_{kind}_{run_id}"
        folder = compact_run_folder(Path(self.settings['directory']) / name)
        folder.mkdir(parents=True, exist_ok=queue_active())
        write_snapshot(folder)
        data = reference.empty(c) if ref is not None else analysis.empty(c)
        started = time.monotonic()
        report = dict(schema_version=1, experiment='qwp_align', run_id=run_id, chamber=chamber, mode=mode,
                      status='running', fpga=self.worker.name, folder=str(folder), started_at=now(),
                      clock_ns=10, bin_ns=config.BIN_NS, microwave_control='external frequency and power',
                      angle_deg=c['angle_deg'], completed_batches=0, error='')
        if ref is not None:
            report['decay_reference'] = ref
        threshold = c[analysis.threshold_key(c, data)]

        def checkpoint():
            done, total = analysis.progress(c, data)
            report.update(completed=done, target=total, goal_reached=done == total,
                          elapsed_s=time.monotonic()-started, summary=analysis.summarize(data, threshold))
            if (chamber, mode) == ('EA', 'readout'):
                n, sync = data['attempts'], data['valid_sync']
                report['summary'].update(valid_sync=sync, missed_sync=n-sync if n else None,
                                         sync_fraction=sync/n if n else None)
            save_json(folder/'results.json', dict(report, settings=c, data=data))

        self.publish(chamber=chamber, mode=mode, settings=c, phase='Starting', folder=str(folder), live=data)
        checkpoint()
        error = None
        try:
            with ExitStack() as stack:
                def stream(filename):
                    return stack.enter_context((folder/filename).open('w', encoding='utf-8', newline=''))

                raw_file = stream('raw_fifo.csv')
                raw = csv.writer(raw_file)
                raw.writerow(['batch','row','word0','word1','word2','tag','malformed'])
                batches = stream('batches.jsonl')
                if mode == 'readout' and ref is None:
                    event_file = stream('events.csv')
                    events = csv.writer(event_file)
                    if config.dual_event(c):
                        events.writerow(['batch','pulse_1based','dt1_bin','dt1_ns','dt2_bin','dt2_ns',
                                         'readout1','readout2','photons','bright'])
                    else:
                        events.writerow(['batch','pulse_1based','dt_bin','dt_ns','photons','bright'])

                def on_raw(index, offset, packet):
                    for i, row in enumerate(packet if isinstance(packet, list) else [packet], offset):
                        if isinstance(row, (list, tuple)) and len(row) == 4:
                            raw.writerow([index, i, *row, ''])
                        else:
                            raw.writerow([index, i, '', '', '', '', repr(row)])
                    raw_file.flush()

                def on_batch(index, batch, elapsed):
                    if mode == 'readout' and ref is None:
                        for event in batch['events']:
                            shot, dt1, dt2, first, second = analysis.event_parts(event)
                            count = first + second
                            row = [index, data['attempts'] + shot, dt1, None if dt1 is None else dt1*config.BIN_NS]
                            if config.dual_event(c):
                                row.extend([dt2, None if dt2 is None else dt2*config.BIN_NS,
                                            first, second if c['readout_pmt_count'] == 2 else None])
                            events.writerow([*row, count, int(count >= threshold)])
                        event_file.flush()
                    batches.write(json.dumps(dict(batch=index, elapsed_s=elapsed, **batch))+'\n')
                    batches.flush()
                    analysis.accumulate(data, batch)
                    report['completed_batches'] += 1
                    checkpoint()
                    self.publish(phase='Measuring', live=data, completed_batches=index+1)

                self.call(DeviceAPI(self.worker, group=self.group)._submit(
                    'QWP_ALIGN_ACQUIRE', lambda w: acquisition.run(
                        w.raw_device.controller, c, Cancellation(), on_raw, on_batch, reference=ref)))
        except Exception as exc:
            error = exc
        try:
            from matplotlib.figure import Figure
            from matplotlib.backends.backend_agg import FigureCanvasAgg
            from .plotting import draw
            figure = Figure(figsize=(9, 6))
            FigureCanvasAgg(figure)
            draw(figure, c, data, threshold)
            figure.savefig(folder/'qwp.png', dpi=130)
        except Exception as exc:
            report['plot_error'] = str(exc)
            error = error or exc
        if not error and self.handle.cancelled():
            error = OperationCancelled('QWP Align cancelled')
        status = 'cancelled' if isinstance(error, OperationCancelled) else 'failed' if error else 'completed'
        phase = 'limit_reached' if not error and not report['goal_reached'] else status
        report.update(status=status, outcome=phase, finished_at=now(), error=str(error) if error else '')
        checkpoint()
        self.results[chamber, mode] = dict(report=report, settings=c, data=data)
        self.publish(phase=phase, result=report, live=data)
        if error:
            raise error
        return report
