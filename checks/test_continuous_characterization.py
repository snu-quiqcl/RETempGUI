"""Offline sequencer simulation and real standalone/Queue execution paths."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import threading
import tempfile
import unittest
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from importlib import import_module
from checks.test_measurement_aux import PROFILE,AUX,settings,simulate,edges,level,m,rabi
from labremote.experiments.characterization.shared.streaming import Decoder,preflight,run
from labremote.runtime.errors import OperationCancelled,AcquisitionTimeout


def configuration(kind,dual=False):
    c=settings(kind,AUX)
    # Both entry paths must accept 3.0 ms cooling + 0.5 ms detection.
    c.update(T_cool=50000,T_cool_repeat=6,T_det=50000,N_average=3,timeout_s=60.)
    if kind=='spam':c.update(N_repeat=2)
    if kind=='ramsey':c.update(T_det_repeat=1,precession_time=4)
    if dual:c['detector_count']=2;c['roles']['PMT2']='signal:PMTFC'
    return c


class ProgramTests(unittest.TestCase):
    def test_complete_sweep_order_paired_rows_and_unchanged_pulse_widths(self):
        for kind in ('rabi','spam'):
            for dual in (False,True):
                with self.subTest(kind=kind,dual=dual),m.scope(PROFILE,kind):
                    c=configuration(kind,dual);h=rabi.hardware(c['roles'])
                    module=import_module('labremote.experiments.characterization.'+kind+'.sequence')
                    program=module.build_sweep_program(c,h);events,rows=simulate(program)
                    planned=c['N_qubit_control'] if kind=='rabi' else 2*c['N_repeat']
                    self.assertEqual(len(rows),planned*c['N_average'])
                    self.assertFalse(any(line[1] in ('load_word','store_word') for line in program.program_list))
                    records={};wire=[]
                    decoder=Decoder(kind,c,lambda *args:wire.append(args),lambda r:records.update({r['index']:r}))
                    for offset in range(0,len(rows),4):decoder.accept(rows[offset:offset+4])
                    self.assertEqual(len(records),planned);self.assertEqual(decoder.received,decoder.total)
                    for record in records.values():
                        self.assertTrue(record['complete'])
                        self.assertEqual(record['counts'],{'PMT':[7]*3,'PMT2':[7]*3} if dual else [7]*3)
                    mw=m.OUTPUTS[c['roles']['MW']]
                    def widths(es,port,bit):
                        transitions=edges(es,port,bit)
                        return [end[0]-start[0] for start,end in zip(transitions[::2],transitions[1::2])]
                    expected_mw=[];expected_detection=[]
                    for i in range(planned):
                        old=module.setup_rabi_program(i,c,h) if kind=='rabi' else module.build_program(i%2,c,h)
                        oldevents,_=simulate(old)
                        expected_mw+=widths(oldevents,mw[1],mw[2])
                        expected_detection+=widths(oldevents,h.counter_control_port,h.PMT_counter_enable)
                    self.assertEqual(widths(events,mw[1],mw[2]),expected_mw)
                    self.assertEqual(widths(events,h.counter_control_port,h.PMT_counter_enable),expected_detection)
                    aux=m.OUTPUTS[AUX]
                    for event in events:
                        if level(event,mw) or event[2].get(h.counter_control_port,0)&(1<<h.PMT_counter_enable):
                            self.assertEqual(level(event,aux),0)
                    self.assertEqual(level(events[-1],aux),1)

    def test_boundary_and_timeout_are_checked_before_hardware(self):
        for kind in ('rabi','spam'):
            c=configuration(kind);c.update(T_cool_repeat=7,T_det=0,N_average=501);preflight(kind,c)
            c['T_cool']=49999
            with self.assertRaisesRegex(ValueError,'3.5'):preflight(kind,c)
            with self.assertRaises(ValueError):run(Mock(),kind,c,threading.Event(),Mock(),Mock())
            c=configuration(kind);c['timeout_s']=.001
            with self.assertRaisesRegex(ValueError,'entire run'):preflight(kind,c)
        # Other experiments keep their own capacity/timeout checks.
        preflight('spin_echo',{'T_cool':0})

    def test_detection_is_added_once_per_row_for_one_or_two_pmts(self):
        for kind in ('rabi','spam'):
            for dual in (False,True):
                with self.subTest(kind=kind,dual=dual):
                    c=configuration(kind,dual);c['N_average']=501;original=deepcopy(c)
                    preflight(kind,c)  # 300000 + 50000 = 350000 clocks, exactly 3.5 ms.
                    self.assertEqual(c,original)
                    c['T_det']-=1
                    with self.assertRaisesRegex(ValueError,r'cooling \+ detection.*3\.5'):
                        preflight(kind,c)
                    controller=Mock()
                    with self.assertRaises(ValueError):run(controller,kind,c,threading.Event(),Mock(),Mock())
                    self.assertEqual(controller.mock_calls,[])
                    c['T_det']+=2;preflight(kind,c)

    def test_malformed_chunk_preserves_valid_prefix_and_invalid_tail(self):
        c=configuration('rabi');wire=[];records=[]
        decoder=Decoder('rabi',c,lambda *args:wire.append(args),records.append)
        rows=[[0,0,10,12],[1,0,11,12],[99,0,12,12],[2,0,13,12]]
        with self.assertRaisesRegex(RuntimeError,'FIFO'):decoder.accept(rows)
        self.assertEqual(records[-1]['counts'],[10,11]);self.assertFalse(records[-1]['complete'])
        self.assertEqual(wire[0][2],rows[:2]);self.assertEqual(wire[1][2],rows[2:])
        self.assertFalse(wire[1][3])

    def test_live_coalescing_accumulates_every_completed_batch(self):
        from labremote.experiments.characterization.shared.live_pulse import LiveSummary
        summary=LiveSummary('spam',{'N_threshold':5})
        for i in range(4):
            result=summary.add(dict(index=i,complete=True,condition=i%2,counts=[1,6,7],
                                    attempts=3,successes=3),snapshot=i==3)
            if i<3:self.assertIsNone(result)
        self.assertEqual(result['revision'],4)
        for state in result['states']:
            self.assertEqual(state['received'],6)
            self.assertEqual(state['histogram'][7],2)
            self.assertEqual(state['bright'],4)


class Device:
    def __init__(self):
        self.rows=[];self.starts=0;self.uploads=0;self.stopped=True;self.stop_after_read=None
    def load_prog(self,addr,data):
        if addr==0:self.uploads+=1
    def auto_mode(self):pass
    def start_sequencer(self):self.starts+=1
    def sequencer_running_status(self):return 'stopped' if self.stopped else 'running'
    def fifo_data_length(self):return len(self.rows)
    def read_fifo_data(self,n):
        result=self.rows[:n];del self.rows[:n]
        if self.stop_after_read:self.stop_after_read.set()
        return result
    def stop_sequencer(self):self.stopped=True


class Controller:
    def __init__(self):self.device=Device();self.cleanups=0
    def _idle(self):pass
    def states(self):return {}
    def _run(self,*args):self.cleanups+=1;self.device.stop_sequencer()
    def disconnect(self):pass


def upload_builder(kind,controller,*,partial=None,running=False):
    module=import_module('labremote.experiments.characterization.'+kind+'.sequence')
    name='build_program' if kind=='ramsey' else 'build_sweep_program'
    actual=getattr(module,name)
    def build(c,h):
        program=actual(c,h);_,rows=simulate(program)
        class Upload:
            def program(self,show,target):
                program.program(show=show,target=target)
                target.rows=rows if partial is None else rows[:partial]
                target.stopped=not running
        return Upload()
    return patch.object(module,name,side_effect=build)


class AcquisitionTests(unittest.TestCase):
    def test_one_upload_for_all_points_and_chunks(self):
        for kind in ('rabi','spam'):
            with self.subTest(kind=kind),m.scope(PROFILE,kind):
                c=configuration(kind);controller=Controller();records=[]
                with upload_builder(kind,controller):
                    run(controller,kind,c,threading.Event(),Mock(),records.append)
                self.assertEqual(controller.device.starts,1);self.assertEqual(controller.device.uploads,1)
                self.assertEqual(controller.cleanups,2);self.assertTrue(records[-1]['complete'])

    def test_cancel_keeps_incomplete_point_and_cleans_before_return(self):
        with m.scope(PROFILE,'rabi'):
            c=configuration('rabi');controller=Controller();records={};stop=threading.Event()
            controller.device.stop_after_read=stop
            with upload_builder('rabi',controller,partial=5,running=True):
                with self.assertRaises(OperationCancelled):
                    run(controller,'rabi',c,stop,Mock(),lambda r:records.update({r['index']:r}))
            self.assertTrue(records[0]['complete']);self.assertFalse(records[1]['complete'])
            self.assertEqual(records[1]['counts'],[7,7]);self.assertTrue(controller.device.stopped)
            self.assertEqual(controller.cleanups,2)

    def test_cleanup_failure_is_connection_fault(self):
        with m.scope(PROFILE,'spam'):
            controller=Controller()
            controller._run=Mock(side_effect=RuntimeError('STOP unconfirmed'))
            with self.assertRaisesRegex(ConnectionError,'cleanup'):
                run(controller,'spam',configuration('spam'),threading.Event(),Mock(),Mock())


class EntryPointTests(unittest.TestCase):
    def setUp(self):
        from labremote.devices.fpga.worker import FPGAWorker
        from labremote.devices.fpga.adapter import FPGAAdapter
        from labremote.runtime.parameters import DeviceProxy
        self.temp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup);self.path=Path(self.temp.name).resolve()
        self.records=patch('labremote.runtime.recording.RunRecord');self.records.start();self.addCleanup(self.records.stop)
        self.data=patch('labremote.data_paths.DATA_ROOT',self.path/'data');self.data.start();self.addCleanup(self.data.stop)
        with patch.object(m,'load_profile',return_value=PROFILE):self.worker=FPGAWorker(PROFILE.device_id)
        self.controller=Controller();raw=FPGAAdapter(self.controller)
        self.worker.raw_device=self.worker.cli=raw
        self.worker._execution_device=('serial','OFFLINE_CONTINUOUS')
        self.worker.ps=DeviceProxy(raw,self.worker._execution_device,'fpga');self.worker.start()
        self.addCleanup(self.finish)

    def finish(self):
        self.worker.shutdown();self.assertTrue(self.worker.wait(5000))
        from checks.test_measurement_aux import APP
        APP.processEvents()

    def test_standalone_and_queue_share_single_upload_and_legacy_result_shapes(self):
        from labremote.api.devices import device_api
        from labremote.runtime.workflow_runner import run_workflow
        from labremote.runtime.workflow_result import WorkflowResult
        for kind in ('rabi','spam'):
            for queued in (False,True):
                with self.subTest(kind=kind,queued=queued),m.scope(PROFILE,kind):
                    c=configuration(kind,True)
                    if queued and kind=='spam':c.pop('chamber')
                    def execute(api):
                        kwargs=dict(settings=c,directory=str(self.path))
                        return getattr(api,'run_'+kind)(**kwargs).wait(10) if 'chamber' not in c else getattr(api,'run_'+kind)('EA',**kwargs).wait(10)
                    start=self.controller.device.starts
                    with upload_builder(kind,self.controller):
                        if queued:
                            bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker))}
                            def workflow(devices):
                                report=execute(devices.fpga(self.worker.name))
                                return WorkflowResult(result_paths=[report['folder']],value=report)
                            result=run_workflow(bindings,workflow,fpga_id=self.worker.name)
                            report=result.value
                        else:report=execute(device_api(self.worker))
                    self.assertEqual(self.controller.device.starts-start,1)
                    self.assertEqual(report['status'],'completed')
                    points=json.loads((Path(report['folder'])/'points.json').read_text(encoding='utf-8'))
                    self.assertTrue(all(p['complete'] for p in points))
                    self.assertEqual(points[0]['counts'],{'PMT':[7]*3,'PMT2':[7]*3})
                    self.assertTrue((Path(report['folder'])/'analysis.json').exists())

    def test_saved_queue_settings_can_be_loaded_but_unsafe_start_is_rejected(self):
        from labremote.api.devices import device_api
        from labremote.experiments.characterization.shared import pulse_model
        from labremote.runtime.workflow_runner import run_workflow
        for kind in ('rabi','spam','ramsey'):
            with self.subTest(kind=kind),m.scope(PROFILE,kind):
                c=configuration(kind);c.update(T_cool=50000,T_cool_repeat=2,N_average=501)
                (rabi.validate(c) if kind=='rabi' else pulse_model.validate(kind,c))
                api=device_api(self.worker)
                with self.assertRaisesRegex(ValueError,'3.5'):
                    getattr(api,'run_'+kind)('EA',settings=c,directory=self.path)
                bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker))}
                with self.assertRaisesRegex(ValueError,'3.5'):
                    run_workflow(bindings,lambda devices:getattr(devices.fpga(self.worker.name),'run_'+kind)('EA',settings=c,directory=self.path).wait(),fpga_id=self.worker.name)
        self.assertEqual(self.controller.device.starts,0);self.assertEqual(self.controller.cleanups,0)

    def test_spam_2d_checks_combined_cooling_detection_at_all_corners(self):
        axis=lambda parameter,a,b:dict(family='spam',device='',channel='',parameter=parameter,start=a,stop=b,points=2,settle_s=0)
        with m.scope(PROFILE,'spam'):
            c=dict(schema_version=1,experiment='spam_2d',spam=configuration('spam'),
                   x=axis('T_cool',500,550),y=axis('T_det',500,600),restore=False)
            c['spam']['N_average']=501
            runner=self.worker.spam_scan_runner
            with patch.object(type(runner),'launch') as launch:
                runner.start(c,{},directory=self.path)
                launch.assert_called_once()
            c['y']['start']=499.99
            with patch.object(type(runner),'launch') as launch:
                with self.assertRaisesRegex(ValueError,r'cooling \+ detection.*3\.5'):
                    runner.start(c,{},directory=self.path)
                launch.assert_not_called()
            c['spam']['N_average']=250  # 1,000 rows per coordinate, regardless of grid size.
            with patch.object(type(runner),'launch') as launch:
                runner.start(c,{},directory=self.path)
                launch.assert_called_once()
            self.assertEqual(self.controller.device.starts,0);self.assertEqual(self.controller.cleanups,0)

    def test_waiting_for_fpga_does_not_consume_acquisition_timeout(self):
        from labremote.api.devices import device_api
        import time
        with m.scope(PROFILE,'rabi'):
            api=device_api(self.worker);entered=threading.Event();release=threading.Event()
            first=api._submit('EARLIER',lambda _:(entered.set(),release.wait(3)))
            self.assertTrue(entered.wait(2))
            c=configuration('rabi');c['timeout_s']=.1
            with upload_builder('rabi',self.controller):
                h=api.run_rabi('EA',settings=c,directory=self.path)
                time.sleep(.2);release.set();first.wait(2)
                self.assertEqual(h.wait(10)['status'],'completed')

    def test_saved_python_wrapper_runs_through_the_actual_queue(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner,save,read
        for kind in ('rabi','spam'):
            with self.subTest(kind=kind),m.scope(PROFILE,kind):
                source=("def main(devices):\n    return devices.fpga(devices.parameters['fpga']).run_"+kind+
                        "('EA',settings=devices.parameters['settings'],directory=devices.run_directory).wait()\n")
                job=source_job(source,'saved_'+kind+'.py',kind,
                               dict(fpga=self.worker.name,settings=configuration(kind)),PROFILE)
                path=self.path/(kind+'_queue.json')
                save(path,dict(schema_version=1,repeat=1,jobs=[job]))
                bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker))}
                before=self.controller.device.starts
                with upload_builder(kind,self.controller):
                    result=QueueRunner(bindings,read(path),self.path/'queue').run()
                self.assertEqual(result['steps'][0]['status'],'completed',result['steps'][0])
                self.assertEqual(self.controller.device.starts-before,1)

    def test_count_requests_keep_their_csv_logs_separate(self):
        import csv,time
        from labremote.ui.fpga_count_tab import FPGACountTab
        from checks.test_measurement_aux import APP
        panel=FPGACountTab(self.worker);panel.on_connected()
        panel.logging.setChecked(True);panel.directory.setText(str(self.path/'counts'))
        entered=threading.Event();release=threading.Event()
        def measure(ps,channel,ms,average):
            if ms==100:entered.set();release.wait(3)
            return dict(monotonic_s=time.monotonic(),time_utc='test',channel=channel,ms=ms,
                        average=average,count=ms,total_count=ms)
        with patch('labremote.operation.fpga.measure_counts.measure_counts',side_effect=measure):
            panel.begin(False);first=panel.once_handle;first_path=panel.log_path
            self.assertTrue(entered.wait(2))
            panel.exposure.setValue(200);panel.begin(False);second=panel.once_handle;second_path=panel.log_path
            release.set();first.wait(3);second.wait(3);APP.processEvents()
            for path,count in ((first_path,100),(second_path,200)):
                with path.open(encoding='utf-8') as stream:rows=list(csv.DictReader(stream))
                self.assertEqual(len(rows),1);self.assertEqual(float(rows[0]['mean_count']),count)
            self.assertEqual(panel.samples[-1][1],200)
        panel.close();panel.deleteLater();APP.processEvents()

    def test_repeat_requests_cancel_independently_and_restart_after_device_stop(self):
        from labremote.api.devices import device_api
        import time
        first_seen=threading.Event();second_seen=threading.Event();new_seen=threading.Event()
        def measure(ps,channel,ms,average):
            {100:first_seen,200:second_seen,300:new_seen}[ms].set()
            return dict(count=1)
        a_api,b_api=device_api(self.worker),device_api(self.worker)
        with patch('labremote.operation.fpga.measure_counts.measure_counts',side_effect=measure):
            a=a_api.start_count_tracking(0,100,interval_s=.05)
            b=b_api.start_count_tracking(0,200,interval_s=.05)
            self.assertTrue(first_seen.wait(2));self.assertTrue(second_seen.wait(2))
            a_api.stop_measurement()
            with self.assertRaises(OperationCancelled):a.wait(2)
            self.assertFalse(b.done.is_set())
            b_api.cancel()
            with self.assertRaises(OperationCancelled):b.wait(2)
            c=a_api.start_count_tracking(0,300,interval_s=.05)
            self.assertTrue(new_seen.wait(2));a_api.stop_measurement()
            with self.assertRaises(OperationCancelled):c.wait(2)


if __name__=='__main__':unittest.main()
