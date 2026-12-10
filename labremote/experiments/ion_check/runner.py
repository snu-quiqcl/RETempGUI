from labremote.runtime.queue_archive import active as queue_archive_active
from labremote.runtime.storage_paths import compact_run_folder
from labremote.devices.fpga.mapping import write_snapshot
from labremote.devices.fpga.mapping import bound_methods
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import hashlib
from labremote.api.devices import DeviceAPI
from labremote.runtime.workflow_runner import WorkflowTask, _TASK_LOCK
from labremote.runtime.errors import OperationCancelled
from labremote.data_paths import tab_data_directory
from labremote.experiments.ion_check import config

@bound_methods('ion_check')
class IonCheckRunner(WorkflowTask):
    def __init__(self,worker):
        super().__init__(worker,'ION_CHECK');self.exclusive_fpga=True;self.result=None

    def start(self,*,settings=None,mode='workflow',directory=None,workers=None,parent=None):
        from labremote.runtime.characterization_guard import join_completed
        from .recovery import resolve
        if mode not in ('once','workflow'):raise ValueError('Unknown Ion Check mode')
        c=config.validate(config.load() if settings is None else settings,require_thresholds=mode=='workflow')
        if c['swap']['enabled']:
            c=config.validate(c,require_thresholds=True)
            config.validate_swap(c['swap'],require_sequences=True)
        selected=resolve(c['swap'],workers)
        join_completed((self.worker,*selected.values()))
        with _TASK_LOCK:
            if self.running():raise RuntimeError('Ion Check is already running or stopping')
            self.dac_workers=selected
            return self.launch(self._execute,(self.worker,*selected.values()),dict(settings=c,mode=mode,
                directory=str(tab_data_directory(directory,'ion_check'))),parent)

    def _execute(self):
        from labremote.devices.fpga.adapter import Cancellation
        from labremote.experiments.ion_check.acquisition import run
        from .recovery import Recovery,run_rounds
        from labremote.devices.fpga.controller import hd
        c=self.settings['settings'];mode=self.settings['mode']
        folder=Path(self.settings['directory'])/(datetime.now().strftime('%Y%m%d_%H%M%S')+'_ion_check_'+self.handle.request_id[:8])
        folder=compact_run_folder(folder); folder.mkdir(parents=True,exist_ok=queue_archive_active()); write_snapshot(folder)
        source=folder if queue_archive_active() else folder/'source'
        if not queue_archive_active():source.mkdir()
        hashes={}
        for path in [*(Path(__file__).with_name(name) for name in ["__init__.py","acquisition.py","config.py","runner.py","sequence.py","recovery.py"]),Path(hd.__file__)]:
            raw=path.read_bytes();hashes[path.name]=hashlib.sha256(raw).hexdigest()
            if not queue_archive_active():(source/path.name).write_bytes(raw)
        config.save(folder/'configuration.json',dict(experiment='ion_check',settings=c,mode=mode,fpga=self.worker.name,
                    dac=c['swap'],cleanup_outputs=config.output_levels(c),source_sha256=hashes))
        samples=[];error=None;decision='unmeasured';cleanup_status='unknown'
        enabled=c['swap']['enabled']
        rounds=(1 if enabled else 0) if mode=='once' else c['max_rechecks']
        recovery=Recovery(self,c['swap'],self.dac_workers)
        self.publish(phase='preparing',mode=mode,total=rounds+1,settings=c,folder=str(folder),sample=None,result=None)
        def cleaned(value):
            nonlocal cleanup_status
            cleanup_status=value
        sequence_path=Path(__file__).with_name('sequence.py') if queue_archive_active() else source/'sequence.py'
        def measure(number,targets):
            def sample(value):
                value.update(attempt=number+1,round=number,dac=list(targets))
                samples.append(deepcopy(value));config.save(folder/'samples.json',samples)
                self.publish(phase='measuring',sample=value,completed=len(samples))
            recovery.check()
            return self.call(DeviceAPI(self.worker,group=self.group)._submit('ION_CHECK_ACQUIRE',
                lambda w:run(w.raw_device.controller,c,'once',sequence_path,Cancellation(),sample,cleaned)))
        try:
            recovery.prepare()
            # Persist the execution-start snapshot before the first fluorescence or DAC write.
            config.save(folder/'dac.json',recovery.report())
            decision=run_rounds(measure,recovery.swap,lambda:self.wait(c['retry_delay_s']),recovery.check,
                                rounds=rounds,enabled=enabled)
        except Exception as exc:error=exc
        finally:
            dac=recovery.finish(error is None and decision=='normal' and cleanup_status=='completed')
        if recovery.error is not None:error=RuntimeError('DAC control lease failed: '+str(recovery.error))
        if dac['cleanup_status']=='failed':
            details=[ch+': '+v['error'] for ch,v in dac['restoration'].items() if v['status']=='failed']
            details += [ch+': '+msg for ch,msg in dac['release_errors'].items()]
            error=RuntimeError((str(error)+'; ' if error else '')+'DAC restoration/control release failed: '+'; '.join(details))
        config.save(folder/'dac.json',dac)
        if error is None and self.handle.cancelled():error=OperationCancelled('Ion Check cancelled')
        if samples:decision=samples[-1]['decision']
        status='cancelled' if isinstance(error,OperationCancelled) else 'failed' if error or ((mode=='workflow' or enabled) and decision!='normal') else 'completed'
        reason=str(error) if error else ('Ion check passed' if decision=='normal' else config.LABELS.get(decision,decision))
        report=dict(status=status,reason=reason,mode=mode,folder=str(folder),result_paths=[str(folder)],
                    continue_allowed=status=='completed' and decision=='normal' and cleanup_status=='completed' and dac['cleanup_status']=='completed',
                    cleanup_status='failed' if dac['cleanup_status']=='failed' else cleanup_status,
                    metrics=dict(attempts_used=len(samples),rechecks_used=max(0,len(samples)-1),max_rechecks=rounds,decision=decision),
                    settings=c,samples=samples,measurement_status='failed' if error else 'completed',dac=dac)
        config.save(folder/'result.json',report);self.result=report
        self.publish(phase=status,result=report)
        if error is not None:raise error
        return report
