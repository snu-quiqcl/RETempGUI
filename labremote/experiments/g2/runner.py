"""Exclusive FPGA workflow with raw FIFO, batch journal and atomic snapshots."""
import csv
import hashlib
import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from labremote.api.devices import DeviceAPI
from labremote.data_paths import tab_data_directory
from labremote.devices.fpga.mapping import bound_methods, write_snapshot
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.json_storage import save_json
from labremote.runtime.queue_archive import active as queue_archive_active
from labremote.runtime.storage_paths import compact_run_folder
from labremote.runtime.workflow_runner import WorkflowTask, _TASK_LOCK
from . import config
from .analysis import Accumulator, evaluate
from .storage import save_histogram


@bound_methods('g2')
class G2Runner(WorkflowTask):
    def __init__(self, worker):
        super().__init__(worker, 'G2')
        self.exclusive_fpga = True
        self.result = None

    def start(self, *, settings=None, settings_file=None, directory=None, parent=None):
        from labremote.runtime.characterization_guard import join_completed
        join_completed((self.worker,))
        if settings is not None and settings_file is not None:
            raise ValueError('Choose settings or settings_file')
        c = config.load(settings_file) if settings is None else config.validate(settings)
        with _TASK_LOCK:
            return self.launch(self._execute, (self.worker,),
                               dict(settings=c, directory=str(tab_data_directory(directory, 'g2'))), parent)

    def _execute(self):
        from labremote.devices.fpga.adapter import Cancellation
        from .acquisition import run
        clock = time.monotonic()
        c = self.settings['settings']
        folder = Path(self.settings['directory']) / (datetime.now().strftime('%Y%m%d_%H%M%S') + '_g2_' + self.handle.request_id[:8])
        folder = compact_run_folder(folder)
        folder.mkdir(parents=True, exist_ok=queue_archive_active())
        write_snapshot(folder)
        source = folder / 'source'
        source.mkdir(exist_ok=True)
        files = {p.name: p for p in Path(__file__).parent.glob('*.py')}
        vendor = Path(config.hd.__file__).parent
        for name in ('HardwareDefinition_v4_05.py', 'SequencerProgram_v1_09.py', 'SequencerUtility_v1_04.py'):
            files[name] = vendor / name
        files['hardware_definition.py'] = Path(config.hd.__file__)
        hashes = {}
        for name, path in files.items():
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            shutil.copyfile(path, source / name)
        metadata = dict(settings=c, fpga=self.worker.name, source_sha256=hashes,
                        stopwatch_bin_ns=config.TICK_NS, sequencer_clock_ns=config.CLOCK_NS,
                        timestamp_gate_origin_ns=config.GATE_ORIGIN_TICKS * config.TICK_NS,
                        acquisition='Simultaneous first-hit stopwatches; equal timestamp windows; external outputs and mode preserved.',
                        normalization='Gate overlap 1-|tau|/W, then sideband mean. Requires low per-gate occupancy and uncorrelated sidebands.',
                        central_model='mu_eff = 1 + a - 2*g_center; equal flux, ideal 50:50 splitter; a fixed. Finite-bin/window effective overlap, not deconvolved indistinguishability.',
                        uncertainty='Independent Poisson central/reference counts; includes reference statistics; excludes a, balance, background and timing-response systematics.')
        report = dict(schema_version=1, document_type='measurement', experiment='g2',
                      run_id=self.handle.request_id, folder=str(folder), name=c['name'],
                      started_at=datetime.now().astimezone().isoformat(), finished_at=None,
                      status='running', error='', cleanup_status='unknown',
                      completed_batches=0, expected_batches=c['batches'], elapsed_s=0.)
        acc = Accumulator(c)
        error = None
        last_checkpoint = 0.

        def checkpoint():
            nonlocal last_checkpoint
            data = acc.data()
            report.update(completed_batches=acc.completed, elapsed_s=time.monotonic() - clock)
            save_json(folder / 'results.json', dict(report, configuration=metadata, data=data, analysis=evaluate(data, c)))
            last_checkpoint = time.monotonic()
            self.publish(phase=report['status'], folder=str(folder), total=c['batches'],
                         completed_batches=acc.completed, live=data, error=report['error'])

        def cleaned(status):
            report['cleanup_status'] = status

        checkpoint()
        try:
            with (folder / 'raw_fifo.csv').open('w', newline='', encoding='utf-8') as raw, \
                 (folder / 'batches.jsonl').open('w', encoding='utf-8') as journal:
                writer = csv.writer(raw)
                writer.writerow(['batch', 'received_at', 'raw_record'])

                def rows(batch, values):
                    # Preserve even malformed/incomplete frames for diagnosis.
                    writer.writerow([batch, datetime.now().astimezone().isoformat(), repr(values)])
                    raw.flush()

                def received(batch):
                    acc.add(batch)
                    journal.write(json.dumps(dict(batch, run_id=self.handle.request_id), allow_nan=False) + '\n')
                    journal.flush()
                    if time.monotonic() - last_checkpoint >= .8 or acc.completed == c['batches']:
                        os.fsync(raw.fileno())
                        os.fsync(journal.fileno())
                        checkpoint()

                self.call(DeviceAPI(self.worker, group=self.group)._submit('G2_ACQUIRE',
                    lambda w: run(w.raw_device.controller, c, Cancellation(), rows, received, cleaned)))
        except Exception as exc:
            error = exc
        if self.handle.cancelled() and error is None:
            error = OperationCancelled('g2 cancelled')
        # Persist the measurement before optional figure/CSV exports.
        report.update(status='cancelled' if isinstance(error, OperationCancelled) else 'failed' if error else 'completed',
                      error=f'{type(error).__name__}: {error}' if error else '',
                      finished_at=datetime.now().astimezone().isoformat())
        checkpoint()
        try:
            save_histogram(folder / 'histogram.csv', acc.data(), c)
            from matplotlib.figure import Figure
            from matplotlib.backends.backend_agg import FigureCanvasAgg
            from .plotting import G2Plot
            fig = Figure(figsize=(10, 8))
            FigureCanvasAgg(fig)
            G2Plot(fig).update(acc.data(), c)
            fig.savefig(folder / 'g2.png', dpi=150)
        except Exception as exc:
            error = error or exc
            report.update(status='cancelled' if isinstance(error, OperationCancelled) else 'failed',
                          error=f'{type(error).__name__}: {error}')
            checkpoint()
        self.result = dict(report=report, data=acc.data(), settings=c)
        self.publish(result=report)
        if error:
            raise error
        return report
