"""Device-queued MW frequency sweep around the full Rabi acquisition."""
import csv
import hashlib
from datetime import datetime
from pathlib import Path
from labremote.devices.fpga.mapping import bound_methods, write_snapshot
from labremote.data_paths import characterization_directory
from labremote.runtime.workflow_runner import WorkflowTask, _TASK_LOCK
from labremote.runtime.jobs import WorkflowGroup
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.storage_paths import compact_run_folder
from labremote.runtime.queue_archive import active as queue_archive_active
from labremote.experiments.characterization.shared import config
from labremote.experiments.characterization.shared.rf_scan import RFScanOperations
from labremote.experiments.characterization.rabi.runner import RabiRunner
from . import model


@bound_methods('rabi')
class RabiScanRunner(RFScanOperations, WorkflowTask):
    def __init__(self, worker):
        super().__init__(worker, 'RABI_SCAN')
        self.point_runner = RabiRunner(worker)
        self.point_runner.label = 'RABI_SCAN_POINT'
        self.results = {}

    def start(self, settings, workers, *, directory=None, parent=None):
        c = model.validate(settings)
        from labremote.experiments.characterization.shared.streaming import preflight
        preflight('rabi', c['rabi'])  # All points have the same pulse timings.
        axis = c['mw']
        mw = workers.get((axis['family'], axis['device']))
        if mw is None:
            raise ValueError('MW 장비를 찾을 수 없습니다: ' + axis['device'])
        self.validate_device(axis)
        with _TASK_LOCK:
            self.axis_workers = {'mw': mw}
            request = dict(settings=c, directory=str(characterization_directory(directory, c['rabi']['chamber'], 'rabi_scan')))
            return self.launch(self._execute, (self.worker, mw), request, parent)

    def _execute(self):
        c = self.settings['settings']; chamber = c['rabi']['chamber']; axis = c['mw']
        rf = model.rf
        plan = rf.axis_plan(axis)
        folder = compact_run_folder(Path(self.settings['directory']) / (datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+self.handle.request_id[:8]))
        folder.mkdir(parents=True, exist_ok=queue_archive_active()); write_snapshot(folder)
        configuration = dict(**self.settings, fpga=self.worker.name, run_id=self.handle.request_id,
                             axis_plan=plan, resolution=rf.resolution_note(axis), amplitude_definition='A in offset + A * sin(pi * f_R * t)^2')
        from labremote.experiments.characterization.shared import rf_scan
        configuration['source_sha256']={Path(path).relative_to(Path(__file__).parents[1]).as_posix():hashlib.sha256(Path(path).read_bytes()).hexdigest()
                                       for path in (__file__,model.__file__,rf_scan.__file__,rf.__file__)}
        config.save(folder/'configuration.json', configuration)
        points = []; initial = None; touched = False; restoration = 'not_requested'; error = None
        actual_values = [None]*len(plan)
        report = dict(experiment='rabi_scan', chamber=chamber, run_id=self.handle.request_id, folder=str(folder),
                      expected_points=len(plan), completed_points=0, status='running', error='', detector=c['detector'])
        self.publish(chamber=chamber, phase='Starting', settings=c, folder=str(folder), total=len(plan), points=0, records=[])
        config.save(folder/'points.json', points)
        config.save(folder/'result.json', report)
        try:
            if c['restore']:
                initial = self.call(self.axis_api('mw').acquire(rf.path(axis)))
                rf.number(initial, 'Initial MW frequency')
                from labremote.runtime.parameters import registry
                registry().get(axis['family'], rf.path(axis)).validate(initial, request=True)
                restoration = 'pending'
            config.save(folder/'initial_values.json', dict(frequency_hz=initial))
            for index, row in enumerate(plan):
                self.check()
                point = dict(index=index, requested_mhz=row['requested'], planned_mhz=row['applied'], command_hz=row['command'],
                             frequency_mhz=None, readback_source='unconfirmed', status='running', metrics={}, folder=None,
                             started_at=datetime.now().astimezone().isoformat(), error='')
                child_handle = None
                try:
                    self.publish(phase=f'Setting MW {index+1}/{len(plan)}', current=index)
                    touched = True
                    self.apply_axis('mw', row['command'], native=True)
                    self.wait(axis['settle_s'])
                    point['frequency_mhz'] = self.read_axis('mw', row['applied'],point)
                    point['readback_source'] = 'last_transmitted' if axis['family']=='dds4' else 'setpoint_readback'
                    self.accept_coordinate(actual_values, index, point['frequency_mhz'])
                    actual_values[index] = point['frequency_mhz']
                    self.publish(phase=f'Rabi {index+1}/{len(plan)}')
                    child_handle = self.point_runner.start(chamber, settings=c['rabi'], frequency_hz=point['frequency_mhz']*1e6,
                                                           directory=folder/f'p{index:03d}', parent=self.group)
                    result = self.call(child_handle)
                    child_handle.execution.join()
                    data = child_handle.execution.results[chamber]['data']
                    point.update(status='completed', folder=str(Path(result['folder']).relative_to(folder)),
                                 metrics=model.fit_metrics(data, c['detector']))
                except Exception as exc:
                    point.update(status='cancelled' if isinstance(exc, OperationCancelled) else 'failed', error=str(exc))
                    raise
                finally:
                    if child_handle is not None:
                        child_handle.execution.join()
                        child = child_handle.execution.results.get(chamber, {})
                        child_folder = child.get('report', {}).get('folder')
                        if child_folder:
                            point['folder'] = str(Path(child_folder).relative_to(folder))
                    point['finished_at'] = datetime.now().astimezone().isoformat()
                    points.append(point)
                    config.save(folder/'points.json', points)
                    report['completed_points']=sum(p['status']=='completed' for p in points)
                    config.save(folder/'result.json', report)
                    self.publish(records=points, points=sum(p['status']=='completed' for p in points))
        except Exception as exc:
            error = exc
        finally:
            self.publish(phase='Restoring / saving')
            if touched and c['restore']:
                # Stop must not cancel restoration. This is a fresh queued command,
                # with the same execution owner for diagnostics, not a reservation.
                cleanup = WorkflowGroup(); cleanup.owner = self.group.owner
                cleanup.owns_execution = False; cleanup.critical_cleanup = True
                try:
                    restore_value = initial
                    if rf.is_dds_frequency(axis):
                        clock = axis['dds_clock_hz']; word = round(initial*2**48/clock)
                        restore_value = min((word+.25)*clock/2**48, rf.spec(axis).high*1e6, clock/2)
                    self.apply_axis('mw', restore_value, group=cleanup, native=True)
                    restoration = 'restored'
                except Exception as exc:
                    restoration = 'failed: '+str(exc)
                    # A failed restore must win over a prior Stop/measurement error.
                    error = ConnectionError('MW 주파수 복원 실패: '+str(exc)+(f' (original: {error})' if error else ''))
            elif c['restore']:
                restoration = 'not_needed'
            if self.handle.cancelled() and error is None:
                error = OperationCancelled('Rabi scan cancelled')
            report.update(status='cancelled' if isinstance(error, OperationCancelled) else 'failed' if error else 'completed',
                          error=str(error) if error else '', completed_points=sum(p['status']=='completed' for p in points),
                          valid_fits=sum(p['status']=='completed' and p['metrics'].get('valid', False) for p in points),
                          initial_frequency_hz=initial, restoration=restoration, restore_requested=c['restore'])
            config.save(folder/'points.json', points)
            config.save(folder/'result.json', report)
            with (folder/'scan.csv').open('w', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream)
                writer.writerow(['index','requested_mhz','applied_mhz','status','fit_valid','rabi_frequency_hz','amplitude','pi_time_us','fit_reason','folder'])
                for p in points:
                    fit = p['metrics']
                    writer.writerow([p['index'],p['requested_mhz'],p['frequency_mhz'],p['status'],fit.get('valid',False),
                                     fit.get('rabi_frequency_hz'),fit.get('amplitude'),fit.get('pi_time_us'),fit.get('reason',p['error']),p['folder']])
            if not queue_archive_active():
                try:
                    from matplotlib.figure import Figure
                    from matplotlib.backends.backend_agg import FigureCanvasAgg
                    figure=Figure(figsize=(9,8));FigureCanvasAgg(figure)
                    model.draw_runs(figure,[dict(points=points)]);figure.savefig(folder/'scan.png',dpi=130)
                except Exception as exc:
                    error=error or exc;report.update(status='failed',error=str(error),plot_error=str(exc))
                    config.save(folder/'result.json',report)
            self.results[chamber] = dict(report=report, records=points, settings=c)
            self.publish(phase=report['status'], result=report, records=points)
        if error is not None:
            raise error
        return report
