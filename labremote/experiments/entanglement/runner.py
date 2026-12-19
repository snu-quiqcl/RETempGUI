from labremote.runtime.queue_archive import active as queue_archive_active
from labremote.runtime.storage_paths import compact_run_folder
from labremote.devices.fpga.mapping import write_snapshot
from labremote.devices.fpga.mapping import bound_methods
import csv
import hashlib
import os
import time
import shutil
from datetime import datetime
from pathlib import Path
from labremote.data_paths import tab_data_directory
from labremote.runtime.workflow_runner import WorkflowTask, _TASK_LOCK
from labremote.runtime.errors import OperationCancelled
from labremote.api.devices import DeviceAPI
from labremote.experiments.entanglement import config
from labremote.experiments.entanglement.fifo import FIFO_PROTOCOL, SYNC_TAG, TRAILER_TAG
from labremote.experiments.entanglement.plotting import Accumulator, EntanglementPlot
from labremote.experiments.entanglement.storage import measurement


@bound_methods('entanglement')
class EntanglementRunner(WorkflowTask):
    config_module=config
    experiment='entanglement'
    mapping_experiment='entanglement'

    def __init__(self,worker):
        super().__init__(worker,self.experiment.upper()); self.exclusive_fpga=True; self.result=None

    def start(self,*,settings=None,settings_file=None,directory=None,parent=None):
        from labremote.runtime.characterization_guard import join_completed
        join_completed((self.worker,))
        if settings is not None and settings_file is not None:raise ValueError('Choose settings or settings_file')
        config=self.config_module
        c=config.load(settings_file) if settings is None else config.validate(settings)
        with _TASK_LOCK:
            return self.launch(self._execute,(self.worker,),dict(settings=c,directory=str(tab_data_directory(directory,self.experiment))),parent)

    def _execute(self):
        from labremote.devices.fpga.adapter import Cancellation
        from importlib import import_module
        config=self.config_module
        run=import_module(config.__package__+'.acquisition').run
        started_at=datetime.now().astimezone().isoformat(timespec='milliseconds'); run_clock=time.perf_counter()
        c=self.settings['settings']; folder=Path(self.settings['directory'])/(datetime.now().strftime('%Y%m%d_%H%M%S')+'_Entanglement_'+self.handle.request_id[:8])
        folder=compact_run_folder(folder); folder.mkdir(parents=True,exist_ok=queue_archive_active()); write_snapshot(folder); source=folder if queue_archive_active() else folder/'source'
        if not queue_archive_active():source.mkdir()
        files={p.name:p for p in (Path(__file__).with_name(name) for name in ["__init__.py","acquisition.py","config.py","fifo.py","ion_guard.py","plotting.py","runner.py","sequence.py","storage.py"])}
        files['entanglement_tab.py']=Path(__file__).with_name('tab.py')
        from labremote.devices.fpga import auxiliary
        files['auxiliary.py']=Path(auxiliary.__file__)
        if self.experiment!='entanglement':
            files.update({'no_mirror_'+p.name:p for p in Path(config.__file__).parent.glob('*.py')})
        # Queue archives its own workflow.py; standalone must not require that wrapper.
        files['detector_comparison.py']=Path(__file__).resolve().parents[1]/'detector_comparison.py'
        files['decay_fit_source.py']=Path(__file__).resolve().parents[1]/'decay/plotting.py'
        files['hardware_definition.py']=Path(config.hd.__file__)
        files['HardwareDefinition_v4_05.py']=Path(config.hd.__file__).with_name('HardwareDefinition_v4_05.py')
        files['SequencerProgram_v1_09.py']=Path(config.hd.__file__).with_name('SequencerProgram_v1_09.py')
        files['SequencerUtility_v1_04.py']=Path(config.hd.__file__).with_name('SequencerUtility_v1_04.py')
        hashes={}
        for name,path in files.items():
            hashes[name]=hashlib.sha256(path.read_bytes()).hexdigest()
            if not queue_archive_active():shutil.copyfile(path,source/name)
        metadata=dict(settings=c,resolved_outputs=config.resolved_outputs(c),resolved_inputs=dict(config.hd.input_mapping),phase=config.phase_values(c),cleanup_outputs=config.CLEANUP_LEVELS,mw_source_control="external workflow/manual; no generator commands",run_id=self.handle.request_id,fpga=self.worker.name,source_sha256=hashes,sequencer_clock_ns=10,stopwatch_bin_ns=1.25,
            fifo_protocol=FIFO_PROTOCOL,
            sync_note=f'FIFO tag {SYNC_TAG} stores missing SYNC as three 16-bit words, low first. '
                'Missing SYNC counts as an attempt but is excluded from arrival and coincidence processing.',
            arrival_histogram_scope='All SYNC-valid stopwatch arrivals in [0,120) bins, including before cutoff and the heralded pair.',
            herald_decay_bins_note='Only heralded measurements include herald_decay_bins.pmta and .pmtc, zero-based bins relative to SYNC. '
                f'FIFO tag {TRAILER_TAG} contains overflow, PMTA bin, PMTC bin + 120. Both bin words are zero on exhaustion.',
            normalization='Decay counts integrate each channel from its own cutoff through bin 119, divided by actual attempted trials. Herald probability = successes / all completed-batch attempts, including exhausted batches. Aborted/failed batches excluded. Bright iff counts > configured per-ion threshold. Geometric distribution uses attempt counts and logarithmic bins, not PC wall time.',
            timing_note='Timezone-aware PC timestamps; durations use a monotonic clock. Communication timings measure host API calls including software/driver overhead (upload includes encoding); not pure wire latency or FPGA photon event timestamps.')
        if c.get('fpga_mapping',{}).get('AUX') is not None:
            metadata['cleanup_outputs']=dict(config.CLEANUP_LEVELS,AUX=1)
        if self.experiment=='entanglement_no_mirror':
            metadata.update(readout_order=c['readout_order'],
                state_words_order='PMT1/2 in readout order. State labels always EA, EC.',
                readout_rule='PMT1 + PMT2 > per-ion threshold',ccd_control='untouched')
        metadata['ion_check']=dict(settings=c['ion_check'],counter_roles=['PMTFA','PMTFC'],
            rule='PMT1 + PMT2 > threshold',fifo_tags=[102,103,104],protocol_version=1,
            end_fifo_tags=[105,106,107],stages=['start','end'],end_check_includes_exhausted=True,
            timestamp_note='ion_check_received_at / ion_check_end_received_at are PC receipt times, not FPGA detection times')
        acc=Accumulator(c); error=None; cleanup_status='unknown'; batch_records=[]; fits={}; termination=None
        report=dict(schema_version=2,experiment=self.experiment,run_id=self.handle.request_id,folder=str(folder),
            started_at=started_at,finished_at=None,elapsed_s=0.,status='running',error='',
            completed_batches=0,expected_batches=c['batches'],batch_in_progress=None,aborted_batches=0,
            discarded_batches=0,skipped_batches=0,terminated_early=False,
            cleanup_status='unknown',continue_allowed=False)
        def checkpoint():
            data=acc.data()
            report.update(completed_batches=len(acc.batches),elapsed_s=time.perf_counter()-run_clock,
                metrics=data['metrics'],cleanup_status=cleanup_status,aborted_batches=sum(b['status']=='aborted' for b in batch_records),
                discarded_batches=sum(bool(b.get('data_discarded')) for b in batch_records))
            final=measurement(data,c)
            final.update(completed_batches=len(acc.batches))
            if fits:final['decay_fit']=fits
            config.save(folder/'results.json',dict(report,configuration=metadata,
                axes=dict(decay_time_ns=[i*1.25 for i in range(120)],
                          coincidence_delay_ns=[(i-120)*1.25 for i in range(240)]),
                batches=batch_records,final=final))
        def cleaned(status):
            nonlocal cleanup_status
            cleanup_status=status
        self.publish(phase='Starting',folder=str(folder),total=c['batches'],live=acc.data())
        checkpoint()
        try:
            with (folder/'raw_fifo.csv').open('w',newline='',encoding='utf-8') as raw:
                writer=csv.writer(raw); writer.writerow(['run_id','batch','row_index','received_at','word0','word1','word2','tag','structurally_valid','raw_record'])
                raw.flush(); row_indices={}
                def rows(batch,values,valid):
                    received_at=datetime.now().astimezone().isoformat(timespec='milliseconds')
                    for row in values if isinstance(values,list) else [values]:
                        index=row_indices.get(batch,0); row_indices[batch]=index+1
                        shaped=isinstance(row,(tuple,list)) and len(row)==4
                        writer.writerow([self.handle.request_id,batch,index,received_at,*(list(row) if shaped else ['']*4),int(valid),'' if shaped else repr(row)])
                    raw.flush()
                def received(b):
                    acc.add(b);single=Accumulator(c);single.add(b)
                    summary=measurement(single.data(),c)
                    batch_records[-1].update(measurement=b,decay_fit=summary['decay_fit'],histogram=summary['histogram'],decay_counts=summary['decay_counts'],probabilities=summary['metrics'],
                        actual_trials=summary['actual_trials'],decay_counts_per_actual_trial=summary['decay_counts_per_actual_trial'],
                        decay_reference=summary['decay_reference'],state_readout_histograms=summary['state_readout_histograms'])
                    self.publish(phase='Measuring',live=acc.data(),completed_batches=len(acc.batches))
                def batch_event(event):
                    event=dict(event,run_id=self.handle.request_id); kind=event.pop('event')
                    if kind=='started':
                        batch_records.append(event); report['batch_in_progress']=event['batch']
                    else:
                        batch_records[-1].update(event)
                        if kind=='finished':report['batch_in_progress']=None
                    raw.flush(); os.fsync(raw.fileno()); checkpoint()
                    self.publish(aborted_batches=report['aborted_batches'],batch_in_progress=report['batch_in_progress'])
                termination=self.call(DeviceAPI(self.worker,group=self.group)._submit(self.experiment.upper()+'_ACQUIRE',
                    lambda w:run(w.raw_device.controller,c,Cancellation(),rows,received,cleaned,on_event=batch_event)))
        except Exception as exc:
            error=exc
        data=acc.data()
        try:
            if not queue_archive_active():
                from matplotlib.figure import Figure
                from matplotlib.backends.backend_agg import FigureCanvasAgg
                fig=Figure(figsize=(14,15)); FigureCanvasAgg(fig); plot=EntanglementPlot(fig,c); plot.update(data)
                fits=plot.fits; fig.savefig(folder/'entanglement.png',dpi=150)
        except Exception as exc:error=error or exc
        if self.handle.cancelled() and error is None:error=OperationCancelled('ENTANGLEMENT cancelled')
        if termination:report.update(termination)
        else:report.update(outcome='completed' if error is None else 'error',terminated_early=False)
        report.update(status='cancelled' if isinstance(error,OperationCancelled) else 'failed' if error else 'completed',
            error=f'{type(error).__name__}: {error}' if error else '',finished_at=datetime.now().astimezone().isoformat(timespec='milliseconds'),
            continue_allowed=cleanup_status=='completed' and not isinstance(error,(ConnectionError,TimeoutError)))
        checkpoint(); self.result=dict(report=report,data=data,settings=c)
        phase=report['reason'] if termination and error is None else report['status']
        self.publish(phase=phase,result=report,live=data,aborted_batches=report['aborted_batches'])
        if error:raise error
        return report
