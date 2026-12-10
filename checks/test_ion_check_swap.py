"""Offline execution of actual Ion Check, serial DAC workers, and Queue paths."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from PyQt5 import QtWidgets as W
from labremote.api.devices import device_api
from labremote.configuration.dac import load_config,DEFAULT_CONFIG_DIR
from labremote.devices.dac.worker import DACWorker
from labremote.devices.dac.model import VoltageSet
from labremote.devices.dac.sequence import VoltageSequence,SequenceRow,save_sequence
from labremote.devices.fpga import mapping as m,routing
from labremote.devices.fpga.worker import FPGAWorker
from labremote.devices.fpga.adapter import FPGAAdapter
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.parameters import DeviceProxy
from labremote.experiments.ion_check import config

APP=W.QApplication.instance() or W.QApplication([])


class Fluorescence:
    def __init__(self,events):
        self.events=events;self.device=Mock();self.responses=[[100,0,100,16]]
        self.calls=0;self.cleanups=0;self.block_at=None;self.started=threading.Event()
    def _idle(self):pass
    def states(self):return {}
    def _run(self,*args):self.cleanups+=1
    def run_sequence_file(self,request,cancelled):
        self.calls+=1;self.events.append('measure')
        if self.calls==self.block_at:
            self.started.set()
            while not cancelled.is_set():time.sleep(.005)
            raise OperationCancelled('cancel measurement')
        result=self.responses[min(self.calls-1,len(self.responses)-1)]
        if isinstance(result,Exception):raise result
        return dict(rows=[result],stopped=True,sha256='fake')
    def disconnect(self):pass


class DAC:
    def __init__(self,cfg,events):
        self.cfg=cfg;self.events=events;self.token=None;self.writes=[];self.write_options=[];self.renewals=0
        self.matrix=[[.25]*16,[.25]*16];self.fail_at=None;self.fail_restore=False
        self.sent=threading.Event();self.fail_renew=False
    def get_status(self):
        return dict(protocol=2,ready=True,configuration_id='cfg',shared_control_version=1,
                    calibration_offsets=[list(row) for row in self.cfg.offsets],
                    last_requested_voltages=deepcopy(self.matrix),faulted=False)
    def acquire_control(self,config_id):
        if self.token:raise ValueError('already owned')
        self.token='lease';return self.token
    def renew_control(self,token):
        if self.fail_renew:raise ValueError('renew failed')
        if token!=self.token:raise ValueError('wrong lease')
        self.renewals+=1
    def release_control(self,token):
        if token!=self.token:raise ValueError('wrong lease')
        self.token=None
    def set_voltages(self,updates,config_id,**kw):
        if kw.get('control_token')!=self.token:raise ValueError('missing lease')
        restored=all(v==.25 for _,_,v in updates)
        self.events.append(('restore_' if restored else 'swap_')+self.cfg.device)
        self.writes.append(deepcopy(updates));self.write_options.append(dict(kw));self.sent.set()
        # Simulate a partial transmit before an exception.
        chip,channel,v=updates[0];self.matrix[chip][channel]=v
        if self.fail_at==len(self.writes) or (self.fail_restore and restored):raise ValueError('injected write failure')
        for chip,channel,v in updates:self.matrix[chip][channel]=v
        return self.get_status()
    def disconnect(self):pass


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=Path(__file__).parent);self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name).resolve();self.events=[]
        self.record=patch('labremote.runtime.recording.RunRecord');self.record.start();self.addCleanup(self.record.stop)
        self.data=patch('labremote.data_paths.DATA_ROOT',self.path/'test_data')
        self.data.start();self.addCleanup(self.data.stop)
        doc=m.default_document('ion_swap_test');doc['role_bindings']={'ion_check':{
            role:doc['pins'][pin] for role,pin in dict(m.DEFAULT_ROLES,MW_A='jc_0',MW_C='jc_2').items() if pin}}
        self.profile=m.Profile(doc)
        with patch('labremote.devices.fpga.mapping.load_profile',return_value=self.profile):self.fpga=FPGAWorker('ion_swap_test')
        self.ctrl=Fluorescence(self.events);raw=FPGAAdapter(self.ctrl)
        self.fpga.raw_device=self.fpga.cli=raw;self.fpga._execution_device=('fake','fpga',id(self))
        self.fpga.ps=DeviceProxy(raw,self.fpga._execution_device,'fpga');self.fpga.start()
        self.workers={};self.servers={}
        self.c=config.defaults();self.c.update(threshold_a=30,threshold_b=20,threshold_c=30,retry_delay_s=0,max_rechecks=1)
        self.c=routing.normalize(self.c,'ion_check',profile=self.profile);self.c['swap']['enabled']=True
        for ch in ('EA','EC'):
            cfg=load_config(DEFAULT_CONFIG_DIR/(ch+'.json'));server=DAC(cfg,self.events)
            worker=DACWorker();worker.name='dac_'+ch.lower();worker.config=cfg;worker.configuration_id='cfg'
            worker.raw_device=worker.cli=server;worker._execution_device=('fake',ch,id(self))
            worker.ps=DeviceProxy(server,worker._execution_device,'dac');worker.refresh();worker.start()
            self.workers['dac',worker.name]=worker;self.servers[ch]=server
            seq=VoltageSequence(cfg,(SequenceRow(VoltageSet(cfg,tuple([1.0]*len(cfg.electrodes))),0),))
            self.c['swap'][ch]['sequence']=seq.as_dict()
        self.api=device_api(self.fpga)

    def tearDown(self):
        self.fpga.ion_check_runner.cancel();self.fpga.ion_check_runner.join()
        for worker in (*self.workers.values(),self.fpga):worker.shutdown();self.assertTrue(worker.wait(5000))
        APP.processEvents()

    def run_check(self,mode='workflow',workers=True):
        for w in self.workers.values():w.ui_alive=time.monotonic()
        return self.api.run_ion_check(settings=self.c,mode=mode,directory=self.path,workers=self.workers if workers else None)

    def bindings(self):
        return {w.name:(w.family,SimpleNamespace(worker=w)) for w in (self.fpga,*self.workers.values())}


class ExecutionTests(Fixture):
    def test_decision_is_recomputed_between_rounds(self):
        self.c['max_rechecks']=2
        self.ctrl.responses=[[0,100,100,16],[100,100,0,16],[100,0,100,16]]
        self.assertTrue(self.run_check().wait(15)['continue_allowed'])
        self.assertEqual(self.events,['measure','swap_EA','measure','swap_EC','measure'])

    def test_missing_sequence_is_rejected_before_any_hardware(self):
        self.c['swap']['EC']['sequence']=None
        with self.assertRaisesRegex(ValueError,'EC'):self.run_check()
        self.assertFalse(self.events)
        self.assertTrue(all(s.token is None for s in self.servers.values()))

    def test_wrong_chamber_is_rejected_before_measurement(self):
        self.workers['dac','dac_ec'].config=self.workers['dac','dac_ea'].config
        with self.assertRaises(ValueError):self.run_check().wait(15)
        self.assertFalse(self.events)
        self.assertTrue(all(s.token is None for s in self.servers.values()))
        self.assertTrue(all(w._ion_check_owner is None for w in self.workers.values()))

    def test_dual_swap_is_one_round(self):
        self.ctrl.responses=[[0,100,0,16],[100,0,100,16]]
        r=self.run_check('once').wait(15)
        self.assertEqual(self.events,['measure','swap_EA','swap_EC','measure'])
        self.assertEqual(r['metrics']['rechecks_used'],1);self.assertTrue(r['continue_allowed'])
        self.assertFalse(r['dac']['restoration'])
        for w in self.workers.values():self.assertIsNone(w._ion_check_owner);self.assertIsNone(w.control_token)

    def test_two_rounds_restore_original_not_intermediate(self):
        self.c['max_rechecks']=2;self.ctrl.responses=[[0,100,100,16]]
        r=self.run_check().wait(15)
        self.assertEqual(self.events,['measure','swap_EA','measure','swap_EA','measure','restore_EA'])
        self.assertEqual(r['status'],'failed');self.assertFalse(r['continue_allowed'])
        self.assertEqual(r['dac']['restoration'],{'EA':{'status':'completed'}})
        self.assertTrue(all(v==.25 for _,_,v in self.servers['EA'].writes[-1]))

    def test_restore_preserves_selected_ldac_mode(self):
        self.ctrl.responses=[[0,100,100,16]]
        self.c['swap']['EA']['sequence']['use_ldac']=False
        self.c['swap']['EA']['sequence_options']=dict(pre_ldac_ms=2.5,reuse_spi_config=True)
        self.run_check().wait(15)
        self.assertEqual(len(self.servers['EA'].writes),2)
        self.assertFalse(self.servers['EA'].write_options[-1]['use_ldac'])
        self.assertEqual(self.servers['EA'].write_options[-1]['pre_ldac_ms'],2.5)

    def test_loss_remeasures_without_writes(self):
        self.ctrl.responses=[[0,0,0,16],[100,0,100,16]]
        r=self.run_check('once').wait(15)
        self.assertEqual(self.events,['measure','measure']);self.assertTrue(r['continue_allowed'])

    def test_normal_stops_immediately(self):
        self.assertTrue(self.run_check().wait(15)['continue_allowed']);self.assertEqual(self.events,['measure'])

    def test_disabled_needs_no_dac(self):
        self.c['swap']=config.swap_defaults();self.ctrl.responses=[[0,100,0,16],[100,0,100,16]]
        r=self.run_check(workers=False).wait(15)
        self.assertEqual(self.events,['measure','measure']);self.assertTrue(r['continue_allowed'])
        self.assertFalse(r['dac']['initial_voltages'])

    def test_ec_partial_failure_restores_both(self):
        self.ctrl.responses=[[0,100,0,16]];self.servers['EC'].fail_at=1
        with self.assertRaisesRegex(ValueError,'injected'):self.run_check().wait(15)
        self.assertEqual(self.events,['measure','swap_EA','swap_EC','restore_EC','restore_EA'])
        self.assertEqual(set(self.fpga.ion_check_runner.result['dac']['restoration']),{'EA','EC'})

    def test_cancel_during_remeasurement_restores(self):
        self.ctrl.responses=[[0,100,100,16]];self.ctrl.block_at=2
        handle=self.run_check();self.assertTrue(self.ctrl.started.wait(10));handle.request_cancel()
        with self.assertRaises(OperationCancelled):handle.wait(15)
        self.assertEqual(self.events,['measure','swap_EA','measure','restore_EA'])

    def test_cancel_during_sequence_drains_then_restores(self):
        self.ctrl.responses=[[0,100,0,16]]
        self.c['swap']['EA']['sequence']['rows'][0]['hold_s']=10
        handle=self.run_check();self.assertTrue(self.servers['EA'].sent.wait(10));handle.request_cancel()
        with self.assertRaises(OperationCancelled):handle.wait(15)
        self.assertEqual(self.events,['measure','swap_EA','restore_EA'])
        self.assertIsNone(self.servers['EA'].token)

    def test_only_executing_dac_lease_renews_during_long_sequence(self):
        self.ctrl.responses=[[0,100,0,16],[100,0,100,16]]
        self.c['swap']['EA']['sequence']['rows'][0]['hold_s']=3.2
        # Queue execution must not depend on painting/polling the DAC tab.
        self.assertTrue(self.run_check().wait(15)['continue_allowed'])
        self.assertGreaterEqual(self.servers['EA'].renewals,2)
        self.assertEqual(self.servers['EC'].renewals,1)

    def test_manual_dac_does_not_require_ui_heartbeat(self):
        ea=self.workers['dac','dac_ea'];ea.ui_alive=time.monotonic()-10
        device_api(ea).run_sequence(self.c['swap']['EA']['sequence']).wait(10)
        self.assertEqual(len(self.servers['EA'].writes),1)
        self.assertIsNone(self.servers['EA'].token)

    def test_no_dac_lease_is_held_during_fluorescence(self):
        self.ctrl.responses=[[0,100,100,16],[100,0,100,16]]
        original=self.ctrl.run_sequence_file;tokens=[]
        def measure(*args):
            tokens.append(tuple(self.servers[ch].token for ch in ('EA','EC')))
            return original(*args)
        self.ctrl.run_sequence_file=measure
        self.assertTrue(self.run_check().wait(15)['continue_allowed'])
        self.assertEqual(tokens,[(None,None),(None,None)])
        self.assertEqual(self.events,['measure','swap_EA','measure'])

    def test_lease_failure_during_swap_restores_before_ending_request(self):
        self.ctrl.responses=[[0,100,100,16]]
        self.c['swap']['EA']['sequence']['rows'][0]['hold_s']=10
        handle=self.run_check();self.assertTrue(self.servers['EA'].sent.wait(10))
        self.servers['EA'].fail_renew=True
        with self.assertRaisesRegex(ValueError,'renew failed'):handle.wait(15)
        self.assertEqual(self.events,['measure','swap_EA','restore_EA'])
        self.assertIsNone(self.servers['EA'].token)

    def test_restore_failure_is_explicit(self):
        self.ctrl.responses=[[0,100,100,16]];self.servers['EA'].fail_restore=True
        with self.assertRaisesRegex(RuntimeError,'restoration'):self.run_check().wait(15)
        r=self.fpga.ion_check_runner.result
        self.assertEqual(r['cleanup_status'],'failed');self.assertFalse(r['continue_allowed'])
        self.assertEqual(r['dac']['restoration']['EA']['status'],'failed')

    def test_manual_dac_request_runs_while_ion_check_measures(self):
        self.ctrl.block_at=1;handle=self.run_check();self.assertTrue(self.ctrl.started.wait(10))
        ea=self.workers['dac','dac_ea']
        device_api(ea).apply(self.c['swap']['EA']['sequence']['rows'][0]['voltages']).wait(2)
        self.assertTrue(all(server.token is None for server in self.servers.values()))
        self.assertEqual(self.servers['EC'].renewals,0)
        handle.request_cancel()
        with self.assertRaises(OperationCancelled):handle.wait(15)
        self.assertEqual(len(self.servers['EA'].writes),1)

    def test_manual_dac_request_waits_for_active_swap_cleanup(self):
        self.ctrl.responses=[[0,100,100,16]]
        self.c['swap']['EA']['sequence']['rows'][0]['hold_s']=10
        handle=self.run_check();self.assertTrue(self.servers['EA'].sent.wait(10))
        ea=self.workers['dac','dac_ea']
        manual=device_api(ea).apply(self.c['swap']['EA']['sequence']['rows'][0]['voltages'])
        self.assertEqual(manual.status,'queued');self.assertFalse(manual.done.is_set())
        handle.request_cancel()
        with self.assertRaises(OperationCancelled):handle.wait(15)
        manual.wait(5)
        self.assertEqual(self.events,['measure','swap_EA','restore_EA','swap_EA'])

    def test_restore_fault_blocks_already_queued_dac_request(self):
        self.ctrl.responses=[[0,100,100,16]]
        self.c['swap']['EA']['sequence']['rows'][0]['hold_s']=10
        self.servers['EA'].fail_restore=True
        handle=self.run_check();self.assertTrue(self.servers['EA'].sent.wait(10))
        ea=self.workers['dac','dac_ea']
        manual=device_api(ea).apply(self.c['swap']['EA']['sequence']['rows'][0]['voltages'])
        handle.request_cancel()
        with self.assertRaisesRegex(RuntimeError,'restoration'):handle.wait(15)
        with self.assertRaises(ConnectionError):manual.wait(5)
        self.assertTrue(ea.connection_error)
        self.assertEqual(self.events,['measure','swap_EA','restore_EA'])

    def test_queue_snapshot_executes_and_failure_stops_skip_policy(self):
        from labremote.runtime.workflow_queue import QueueRunner,freeze_job,save,read
        self.ctrl.responses=[[0,100,0,16]]
        with m.scope(self.profile,'ion_check'):
            job=freeze_job('labremote/workflow/ion_checks.py',repeat=2,on_failure='skip',parameters=dict(fpga=self.fpga.name,settings=self.c))
        plan=dict(schema_version=1,repeat=1,jobs=[job]);save(self.path/'queue.json',plan)
        saved=read(self.path/'queue.json')
        r=QueueRunner(self.bindings(),saved,self.path/'queue').run()
        self.assertEqual([s['status'] for s in r['steps']],['failed','cancelled'])
        self.assertEqual(self.events,['measure','swap_EA','swap_EC','measure','restore_EA','restore_EC'])

    def test_queue_swap_with_stale_dac_ui_heartbeat(self):
        from labremote.runtime.workflow_queue import QueueRunner,freeze_job
        self.ctrl.responses=[[0,133,112,16],[100,0,100,16]]
        for worker in self.workers.values():worker.ui_alive=time.monotonic()-10
        with m.scope(self.profile,'ion_check'):
            job=freeze_job('labremote/workflow/ion_checks.py',parameters=dict(fpga=self.fpga.name,settings=self.c))
        r=QueueRunner(self.bindings(),dict(schema_version=1,repeat=1,jobs=[job]),self.path/'queue').run()
        self.assertEqual(r['steps'][0]['status'],'completed',r['steps'][0].get('result'))
        self.assertEqual(self.events,['measure','swap_EA','measure'])
        self.assertFalse(self.fpga.ion_check_runner.result['dac']['restoration'])

    def test_frozen_shared_wrapper_needs_no_python_reload(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner
        source="def main(devices):\n    return devices.fpga(devices.parameters['fpga']).run_ion_check(settings=devices.parameters['settings'],directory=devices.run_directory).wait()\n"
        job=source_job(source,'old_ion_checks.py','saved ion',dict(fpga=self.fpga.name,settings=self.c),self.profile)
        self.ctrl.responses=[[0,100,0,16],[100,0,100,16]]
        r=QueueRunner(self.bindings(),dict(schema_version=1,repeat=1,jobs=[job]),self.path/'queue').run()
        self.assertEqual(r['steps'][0]['status'],'completed')
        self.assertEqual(self.events,['measure','swap_EA','swap_EC','measure'])

    def test_queue_live_monitor_reads_new_checkpoint(self):
        from labremote.runtime.queue_monitor_data import ResultStore
        self.ctrl.responses=[[0,100,100,16]];self.ctrl.block_at=2
        handle=self.run_check();self.assertTrue(self.ctrl.started.wait(10))
        folder=Path(self.fpga.ion_check_runner.state['folder']);warnings=[]
        records=ResultStore().records(dict(folder=str(self.path)),dict(directory=str(folder.relative_to(self.path)),step_id='1'),warnings)
        self.assertFalse(warnings);self.assertEqual(len(records),1);self.assertEqual(records[0]['kind'],'ion')
        handle.request_cancel()
        with self.assertRaises(OperationCancelled):handle.wait(15)
        self.assertEqual(self.events,['measure','swap_EA','measure','restore_EA'])

    def test_queue_exception_also_stops_skip_policy(self):
        from labremote.runtime.workflow_queue import QueueRunner,freeze_job
        self.ctrl.responses=[[0,100,0,16]];self.servers['EC'].fail_at=1
        with m.scope(self.profile,'ion_check'):
            job=freeze_job('labremote/workflow/queue_ion_check.py',repeat=2,on_failure='skip',parameters=dict(fpga=self.fpga.name,settings=self.c))
        r=QueueRunner(self.bindings(),dict(schema_version=1,repeat=1,jobs=[job]),self.path/'queue').run()
        self.assertEqual([s['status'] for s in r['steps']],['failed','cancelled'])
        self.assertEqual(self.events,['measure','swap_EA','swap_EC','restore_EC','restore_EA'])


class EditorTests(Fixture):
    def test_standalone_and_queue_keep_sequence_snapshot(self):
        from labremote.experiments.ion_check.tab import IonCheckTab
        from labremote.ui.workflow_parameters import IonCheckParameters
        host=W.QWidget();host._bindings=self.bindings
        tab=IonCheckTab(self.fpga,host);editor=IonCheckParameters(self.bindings)
        try:
            tab.populate(self.c);snapshot=tab.value();editor.populate(dict(settings=snapshot))
            self.assertEqual(editor.parameters({})['settings']['swap'],snapshot['swap'])
            ea=self.workers['dac','dac_ea'];path=self.path/'selected.csv'
            save_sequence(path,VoltageSequence.from_dict(self.c['swap']['EA']['sequence'],ea.config))
            tab.swap_settings.load_sequence('EA',path);path.write_text('changed file',encoding='utf-8')
            self.assertEqual(tab.value()['swap']['EA']['sequence']['rows'],self.c['swap']['EA']['sequence']['rows'])
        finally:tab.shutdown();tab.close();editor.close();host.close()

    def test_legacy_settings_keep_total_measurements(self):
        legacy=deepcopy(self.c);legacy['schema_version']=2;legacy['max_attempts']=3
        legacy.pop('max_rechecks');legacy.pop('swap')
        with m.editing_settings():modern=config.validate(legacy)
        self.assertEqual(modern['max_rechecks'],2);self.assertFalse(modern['swap']['enabled'])

    def test_old_queue_editor_migrates_source_and_preserves_snapshot(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.ui.workflow_parameters import WorkflowJobDialog
        old=source_job('def main(devices):\n    return None\n','ion_check_workflow.py','Ion check',
                      dict(fpga=self.fpga.name,threshold_a=30,threshold_b=20,threshold_c=30,max_attempts=3),self.profile)
        dialog=WorkflowJobDialog(old,bindings_provider=self.bindings)
        try:
            self.assertEqual(dialog.kind,'ion');self.assertEqual(dialog.editor.fields['max_rechecks'].value(),2)
            dialog.editor.swap_settings.populate(self.c['swap']);dialog.accept()
            self.assertEqual(dialog.result(),W.QDialog.Accepted,dialog.error.text())
            self.assertIn('run_ion_check',dialog.job['source'])
            self.assertEqual(dialog.job['parameters']['settings']['swap']['EA']['sequence'],self.c['swap']['EA']['sequence'])
            self.assertTrue(dialog.job['parameters']['settings']['swap']['enabled'])
            self.assertNotIn('run_ion_check',old['source'])
        finally:dialog.close()


if __name__=='__main__':unittest.main()
