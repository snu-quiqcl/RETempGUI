"""Offline bytecode, acquisition, saved Queue and settings tests for RE guards."""
import json
import threading
import unittest
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from checks import test_continuous_characterization as continuous
from checks.test_measurement_aux import PROFILE, AUX, APP, settings, build, simulate, level, m
from labremote.experiments.entanglement import ion_guard

EXPERIMENTS=('entanglement','entanglement_no_mirror')
PASS=((7,7),(7,7))
EA_FAIL=((5,5),(7,7))
EC_FAIL=((7,7),(5,5))


def configuration(exp):
    c=settings(exp,AUX)
    c['ion_check']=dict(enabled=True,ea_us=1000.,ec_us=2000.,threshold_ea=10,threshold_ec=10)
    return c


def upload(exp, counts, *, malformed=False, herald=2, alter=None):
    """Upload real compiled instructions to the mock controller, simulate FIFO."""
    iterator=iter(counts)
    def prepare(c):
        program=build(exp,c);_,rows=simulate(program,guard_counts=next(iterator),herald=herald)
        if malformed:rows[2][0]=99
        if alter is not None:rows=alter(rows)
        class Upload:
            def program(self,show,target):
                program.program(show=show,target=target)
                target.rows=deepcopy(rows);target.stopped=True
        return Upload()
    return patch('labremote.experiments.'+exp+'.acquisition.build_program',side_effect=prepare)


class SequenceTests(unittest.TestCase):
    def test_checks_gate_real_re_and_leave_cleanup_outputs(self):
        for exp in EXPERIMENTS:
            for basis in ('zz','mw_detuned'):
                for counts,failed in ((PASS,None),(EA_FAIL,'EA'),(EC_FAIL,'EC')):
                    with self.subTest(exp=exp,basis=basis,failed=failed),m.scope(PROFILE,exp):
                        c=configuration(exp);c['basis']=basis
                        p=build(exp,c);events,rows=simulate(p,guard_counts=counts)
                        result=ion_guard.decode(rows[:3],c)
                        self.assertEqual(result['failed_chamber'],failed)
                        on=[e for e in events if e[1]<p.label_dict['ion_check_passed'] and
                            e[4]==m.hd.counter_control_port and e[5]&(1<<m.hd.PMTFA_counter_enable)]
                        self.assertEqual(len(on),1 if failed=='EA' else 2)
                        for event,chamber in zip(on,('EA','EC')):
                            expected=dict(AOMA=int(chamber=='EA'),AOMC=int(chamber=='EC'),
                                EOM_7GA1=int(chamber=='EA'),EOM_7GA2=int(chamber=='EA'),
                                EOM_7GC1=int(chamber=='EC'),EOM_7GC2=int(chamber=='EC'),
                                AOMB=0,AOMM=0,MW_A=0,MW_C=0,EOM_2GA=0,EOM_2GC=0,TRIG=0)
                            for role,value in expected.items():self.assertEqual(level(event,m.OUTPUTS[role]),value,role)
                        for event in events:
                            if on[0][0]<=event[0]<=on[-1][0]:self.assertEqual(level(event,m.OUTPUTS[AUX]),0)
                            if exp.endswith('no_mirror'):
                                for role in ('CCD_EA','CCD_EC'):
                                    _,port,bit=m.OUTPUTS[role]
                                    self.assertFalse(event[4]==port and event[6]&(1<<bit))
                        if failed:
                            self.assertEqual(len(rows),3)
                            self.assertFalse(any(level(e,m.OUTPUTS['TRIG']) for e in events))
                            cfg=import_module('labremote.experiments.'+exp+'.config')
                            for role,value in cfg.CLEANUP_LEVELS.items():self.assertEqual(level(events[-1],m.OUTPUTS[role]),value)
                            self.assertEqual(level(events[-1],m.OUTPUTS[AUX]),1)
                            if failed=='EA':self.assertIsNone(result['measurements']['EC'])
                        else:
                            old=deepcopy(c);old.pop('ion_check')
                            self.assertTrue(ion_guard.decode(rows[3:6],c,stage='end')['passed'])
                            self.assertEqual(rows[6:],simulate(build(exp,old))[1])
                            decode=import_module('labremote.experiments.'+exp+'.acquisition').decode
                            self.assertTrue(decode(rows[6:],c)['heralded'])

    def test_end_check_gates_herald_and_exhausted_payload_and_cleans_outputs(self):
        for exp in EXPERIMENTS:
            for herald in (2,3,None):
                for counts,failed in ((((111,222),(333,444)),None),(EA_FAIL,'EA'),(EC_FAIL,'EC')):
                    with self.subTest(exp=exp,herald=herald,failed=failed),m.scope(PROFILE,exp):
                        c=configuration(exp);p=build(exp,c)
                        events,rows=simulate(p,herald=herald,guard_counts=dict(start=PASS,end=counts))
                        result=ion_guard.decode(rows[3:6],c,stage='end')
                        self.assertEqual(result['failed_chamber'],failed)
                        after=[e for e in events if e[1]>=p.label_dict['transfer_statistics']]
                        on=[e for e in after if e[4]==m.hd.counter_control_port and
                            e[5]&(1<<m.hd.PMTFA_counter_enable)]
                        self.assertEqual(len(on),1 if failed=='EA' else 2)
                        for event,chamber in zip(on,('EA','EC')):
                            for role in ('AOMB','AOMM','MW_A','MW_C','EOM_2GA','EOM_2GC','TRIG',AUX):
                                self.assertEqual(level(event,m.OUTPUTS[role]),0,role)
                            for role in ('AOMA','EOM_7GA1','EOM_7GA2'):self.assertEqual(level(event,m.OUTPUTS[role]),int(chamber=='EA'))
                            for role in ('AOMC','EOM_7GC1','EOM_7GC2'):self.assertEqual(level(event,m.OUTPUTS[role]),int(chamber=='EC'))
                            if exp=='entanglement':
                                self.assertEqual(level(event,m.OUTPUTS['CCD_EC']),1)
                                self.assertEqual(level(event,m.OUTPUTS['CCD_EA']),0)
                        transitions=[e for e in after if e[3]=='Ion Check fluorescence path']
                        self.assertEqual(len(transitions),int(exp=='entanglement' and herald is None))
                        if exp.endswith('no_mirror'):
                            for event in after:
                                for role in ('CCD_EA','CCD_EC'):
                                    _,port,bit=m.OUTPUTS[role]
                                    self.assertFalse(event[4]==port and event[6]&(1<<bit))
                        if failed:
                            self.assertEqual([r[3] for r in rows],[102,103,104,105,106,107])
                            cfg=import_module('labremote.experiments.'+exp+'.config')
                            for role,value in cfg.CLEANUP_LEVELS.items():self.assertEqual(level(events[-1],m.OUTPUTS[role]),value)
                            self.assertEqual(level(events[-1],m.OUTPUTS[AUX]),1)
                        else:
                            old=deepcopy(c);old.pop('ion_check')
                            self.assertEqual(rows[6:],simulate(build(exp,old),herald=herald)[1])
                            self.assertEqual(len(rows),170 if exp=='entanglement' else 171)
                            decoded=import_module('labremote.experiments.'+exp+'.acquisition').decode(rows[6:],c)
                            self.assertEqual(decoded['heralded'],herald is not None)

    def test_strict_sum_comparison_across_16_bit_carry(self):
        cases=[((0,0),0,False),((1,0),0,True),((32767,32768),65535,False),
               ((32768,32768),65535,True),((32768,32768),65536,False),
               ((32768,32769),65536,True),((65535,65535),131069,True),
               ((65535,65535),131070,False),((65535,1),70000,False)]
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                for pair,threshold,passed in cases:
                    c=configuration(exp);c['ion_check'].update(threshold_ea=threshold,threshold_ec=threshold)
                    _,rows=simulate(build(exp,c),guard_counts=(pair,pair))
                    self.assertEqual(ion_guard.decode(rows[:3],c)['passed'],passed,(pair,threshold))

    def test_guard_decoder_rejects_corrupt_or_inconsistent_data(self):
        c=configuration('entanglement');valid=[[7,7,1,102],[7,7,1,103],[1,0,0,104]]
        bad=[]
        for i,j,value in [(0,3,100),(2,0,2),(2,1,9),(2,2,1),(0,0,0),(0,2,0)]:
            rows=deepcopy(valid);rows[i][j]=value;bad.append(rows)
        bad.extend([valid[:2],valid+[valid[0]]])
        for rows in bad:
            with self.assertRaises(ValueError):ion_guard.decode(rows,c)


class SettingsTests(unittest.TestCase):
    def test_timeout_includes_both_checks_and_disabled_adds_nothing(self):
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                c=configuration(exp)
                expected=2*(1000+2000+2*c['aom_off_us'])/1e6+c.get('mirror_wait_ms',0)/1000
                self.assertAlmostEqual(ion_guard.extra_time_s(c),expected)
                c['ion_check']['enabled']=False;self.assertEqual(ion_guard.extra_time_s(c),0.)
        c=configuration('entanglement');c['mirror_wait_ms']=500.
        c['ion_check'].update(ea_us=10000.,ec_us=10000.)
        # Between the old one-check minimum and the new two-check minimum.
        c['timeout_s']=2.53
        with m.scope(PROFILE,'entanglement'),self.assertRaisesRegex(ValueError,'Timeout'):
            import_module('labremote.experiments.entanglement.config').validate(c)

    def test_existing_queue_item_can_enable_guard_without_reloading_source(self):
        from labremote.runtime.workflow_queue import freeze_job
        from labremote.ui.workflow_parameters import WorkflowJobDialog
        root=Path(__file__).resolve().parents[1]
        for exp in EXPERIMENTS:
            c=configuration(exp);legacy=deepcopy(c);legacy.pop('ion_check')
            job=freeze_job(root/('labremote/experiments/'+exp+'/workflow.py'),
                           parameters=dict(fpga=PROFILE.device_id,settings=legacy))
            job['fpga_profiles']={PROFILE.device_id:PROFILE.document()}
            dialog=WorkflowJobDialog(job)
            try:
                self.assertEqual(dialog.error.text(),'')
                if exp=='entanglement_no_mirror':
                    dialog.editor.readout_order.setCurrentIndex(1)
                panel=dialog.editor.ion_check
                for key,box in panel.fields.items():box.setValue(c['ion_check'][key])
                panel.enabled.setChecked(True)
                dialog.tabs.setCurrentIndex(dialog.json_index);dialog.tabs.setCurrentIndex(0)
                self.assertFalse(dialog.reload.isChecked());dialog.accept()
                self.assertEqual(dialog.result(),dialog.Accepted,dialog.error.text())
                self.assertEqual(dialog.job['source'],job['source'])
                self.assertEqual(dialog.job['parameters']['settings']['ion_check'],c['ion_check'])
                reopened=WorkflowJobDialog(dialog.job)
                try:
                    self.assertEqual(reopened.editor.ion_check.value(),c['ion_check'])
                    if exp=='entanglement_no_mirror':
                        self.assertEqual(reopened.editor.readout_order.currentData(),['ec','ea'])
                finally:reopened.close();reopened.deleteLater()
            finally:dialog.close();dialog.deleteLater();APP.processEvents()

    def test_old_settings_and_shared_queue_controls_roundtrip(self):
        from labremote.ui.workflow_parameters import EntanglementParameters
        from labremote.configuration.experiment_settings import pack,unpack
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                cfg=import_module('labremote.experiments.'+exp+'.config')
                c=configuration(exp);legacy=deepcopy(c);legacy.pop('ion_check')
                normalized=cfg.validate(legacy)
                self.assertFalse(normalized.pop('ion_check')['enabled']);self.assertEqual(normalized,legacy)
                self.assertEqual(unpack(pack(c)),c)
                panel=EntanglementParameters(config_module=cfg)
                panel.populate(dict(fpga=PROFILE.device_id,settings=c))
                self.assertEqual(panel.parameters({'settings':c})['settings'],c)
                panel.populate(dict(settings=legacy))
                panel.ion_check.enabled.setChecked(True)
                with self.assertRaisesRegex(ValueError,'configure'):panel.parameters({})
                panel.close();panel.deleteLater();APP.processEvents()


class AcquisitionTests(unittest.TestCase):
    def test_end_rejection_keeps_three_valid_batches_and_excludes_discarded_exhaustion(self):
        from labremote.experiments.entanglement.plotting import Accumulator
        for exp in EXPERIMENTS:
            for herald in (2,None):
                with self.subTest(exp=exp,herald=herald),m.scope(PROFILE,exp):
                    c=configuration(exp);c['batches']=10
                    controller=continuous.Controller();acc=Accumulator(c);events=[];wire=[]
                    run=import_module('labremote.experiments.'+exp+'.acquisition').run
                    with upload(exp,[PASS,PASS,PASS,dict(start=PASS,end=EC_FAIL)],herald=herald):
                        result=run(controller,c,threading.Event(),lambda b,r,v:wire.append((b,r)),acc.add,on_event=events.append)
                    self.assertEqual(controller.device.starts,4);self.assertEqual(controller.cleanups,2)
                    self.assertEqual(len(acc.batches),3);self.assertEqual(result['skipped_batches'],6)
                    self.assertEqual(result['discarded_batches'],1);self.assertEqual(result['ion_check_stage'],'end')
                    self.assertEqual(events[-1]['status'],'post_ion_check_failed')
                    self.assertIsNone(events[-1]['actual_trials'])
                    self.assertEqual([r[3] for b,rows in wire if b==3 for r in rows],[102,103,104,105,106,107])
                    self.assertEqual(acc.data()['metrics']['exhausted_batches'],3 if herald is None else 0)

    def test_missing_corrupt_or_extra_end_frames_are_errors_not_controlled_rejection(self):
        mutations=[lambda r:r[:3],lambda r:r[:3]+r[6:],lambda r:r[:5],
                   lambda r:r[:5]+[[2,0,0,107]]+r[6:],lambda r:r+[[0,0,0,100]]]
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                run=import_module('labremote.experiments.'+exp+'.acquisition').run
                for alter in mutations:
                    controller=continuous.Controller();received=Mock()
                    with upload(exp,[dict(start=PASS,end=EA_FAIL)],alter=alter),self.assertRaises(ValueError):
                        run(controller,configuration(exp),threading.Event(),Mock(),received)
                    received.assert_not_called();self.assertEqual(controller.cleanups,2)

    def test_guards_are_decoded_across_fifo_chunks(self):
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                c=configuration(exp);controller=continuous.Controller();d=controller.device
                d.fifo_data_length=lambda:min(2,len(d.rows))
                d.sequencer_running_status=lambda:'running' if len(d.rows)>2 else 'stopped'
                events=[];received=Mock()
                run=import_module('labremote.experiments.'+exp+'.acquisition').run
                with upload(exp,[dict(start=PASS,end=EA_FAIL)]):
                    result=run(controller,c,threading.Event(),Mock(),received,on_event=events.append)
                self.assertTrue(result['terminated_early']);received.assert_not_called()
                self.assertEqual(events[-1]['received_fifo_rows'],6)
                self.assertTrue(events[-1]['ion_check_end_received_at'])

    def test_third_batch_rejection_stops_remaining_seven_and_preserves_first_two(self):
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                c=configuration(exp);c['batches']=10
                controller=continuous.Controller();received=[];events=[];cleaned=[]
                run=import_module('labremote.experiments.'+exp+'.acquisition').run
                with upload(exp,[PASS,PASS,EC_FAIL]):
                    result=run(controller,c,threading.Event(),Mock(),received.append,cleaned.append,events.append)
                self.assertEqual(controller.device.starts,3);self.assertEqual(controller.cleanups,2)
                self.assertEqual(len(received),2);self.assertEqual(result['skipped_batches'],7)
                self.assertEqual(result['failed_batch'],2);self.assertEqual(cleaned,['completed'])
                self.assertEqual(events[-1]['status'],'ion_check_failed')
                self.assertEqual(events[-1]['actual_trials'],0)
                self.assertTrue(all(e['ion_check_received_at'] for e in events if e['event']=='ion_check'))

    def test_cleanup_failure_and_bad_fifo_remain_real_errors(self):
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                run=import_module('labremote.experiments.'+exp+'.acquisition').run
                controller=continuous.Controller()
                controller._run=Mock(side_effect=[None,RuntimeError('cleanup unconfirmed')])
                with upload(exp,[EA_FAIL]),self.assertRaisesRegex(ConnectionError,'cleanup'):
                    run(controller,configuration(exp),threading.Event(),Mock(),Mock())
                controller=continuous.Controller()
                with upload(exp,[EA_FAIL],malformed=True),self.assertRaisesRegex(ValueError,'version'):
                    run(controller,configuration(exp),threading.Event(),Mock(),Mock())
                self.assertEqual(controller.cleanups,2)


class EntryPointTests(unittest.TestCase):
    def setUp(self):
        continuous.EntryPointTests.setUp(self)
        # A simulated failed cleanup deliberately latches a physical-device fault.
        # Independent tests must represent different mock devices, not reconnect
        # the same faulted identity without the production CONNECT operation.
        from labremote.runtime.parameters import DeviceProxy
        identity=('serial','OFFLINE_RE_'+self.path.name)
        self.worker._execution_device=identity
        self.worker.ps=DeviceProxy(self.worker.raw_device,identity,'fpga')
    finish=continuous.EntryPointTests.finish

    def check_report(self,report,stage='start',herald=True):
        from labremote.experiments.entanglement.storage import load_result
        outcome='post_ion_check_failed' if stage=='end' else 'ion_check_failed'
        key='ion_check_end' if stage=='end' else 'ion_check'
        self.assertEqual(report['status'],'completed');self.assertEqual(report['outcome'],outcome)
        self.assertTrue(report['terminated_early']);self.assertIn('조기 종료',report['reason'])
        self.assertTrue(report['continue_allowed']);self.assertEqual(report['cleanup_status'],'completed')
        saved,c,data=load_result(Path(report['folder'])/'results.json')
        self.assertEqual(saved['completed_batches'],1);self.assertEqual(len(data['batches']),1)
        self.assertEqual(saved['batches'][1]['status'],outcome)
        self.assertEqual(saved['batches'][1][key]['failed_chamber'],'EA')
        self.assertEqual(saved['discarded_batches'],int(stage=='end'))
        self.assertEqual(saved['skipped_batches'],8)
        self.assertEqual(saved['metrics']['exhausted_batches'],int(not herald))
        self.assertIn('ion_guard.py',saved['configuration']['source_sha256'])
        self.assertIn('fifo.py',saved['configuration']['source_sha256'])
        self.assertEqual(saved['configuration']['fifo_protocol'],5)
        measurement=saved['batches'][0]['measurement']
        self.assertEqual(measurement['valid_sync'], measurement['attempts'])
        self.assertEqual(saved['final']['valid_sync'], measurement['attempts'])
        self.assertEqual(saved['final']['missing_sync'], 0)
        self.assertEqual(saved['metrics']['sync_fraction'], 1)
        if c.get('experiment')=='entanglement_no_mirror':
            self.assertEqual(saved['configuration']['readout_order'], c['readout_order'])
            self.assertEqual(measurement['readout_order'], c['readout_order'])
        if herald:
            self.assertEqual(measurement['herald_decay_bins'],dict(pmta=100,pmtc=100))
        else:
            self.assertNotIn('herald_decay_bins',measurement)
        self.assertNotIn('measurement',saved['batches'][1])
        self.assertTrue(saved['batches'][1][key+'_received_at'])

    def test_standalone_end_rejection_retains_prior_exhausted_batch_and_shows_early_exit(self):
        from labremote.api.devices import device_api
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                c=configuration(exp);c['batches']=10
                with upload(exp,[PASS,dict(start=PASS,end=EA_FAIL)],herald=None):
                    report=getattr(device_api(self.worker),'run_'+exp)(settings=c,directory=self.path).wait(30)
                self.check_report(report,stage='end',herald=False)
                module=import_module('labremote.experiments.'+exp+'.tab')
                cls=module.EntanglementTab if exp=='entanglement' else module.EntanglementNoMirrorTab
                panel=cls(self.worker)
                try:
                    panel.progress(exp.upper(),getattr(self.worker,exp+'_runner').state)
                    self.assertIn('SYNC 통과 4 / 4',panel.metrics.text())
                    if exp=='entanglement_no_mirror':
                        panel.readout_order.setCurrentIndex(1)
                        self.assertEqual(panel.value()['readout_order'],['ec','ea'])
                        panel.populate(c)
                        self.assertEqual(panel.value()['readout_order'],['ea','ec'])
                    else:self.assertIsNone(panel.readout_order)
                    self.assertIn('조기 종료',panel.status.text());self.assertIn('1/10 batches',panel.status.text())
                finally:panel.shutdown();panel.close();panel.deleteLater();APP.processEvents()

    def test_standalone_saves_prior_data_and_guard_details(self):
        from labremote.api.devices import device_api
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                c=configuration(exp);c['batches']=10
                with upload(exp,[PASS,EA_FAIL]):
                    report=getattr(device_api(self.worker),'run_'+exp)(settings=c,directory=self.path).wait(30)
                self.check_report(report)

    def test_saved_queue_continues_even_with_stop_and_skip_iteration_policies(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner,save,read,make_group
        for exp in EXPERIMENTS:
            for policy,stage in (('stop','start'),('skip_iteration','start'),('stop','end'),('skip_iteration','end')):
                with self.subTest(exp=exp,policy=policy,stage=stage),m.scope(PROFILE,exp):
                    c=configuration(exp);c['batches']=10
                    if exp=='entanglement_no_mirror':c['readout_order']=['ec','ea']
                    source="def main(devices):\n    return devices.fpga(devices.parameters['fpga']).run_"+exp+"(settings=devices.parameters['settings'],directory=devices.run_directory).wait()\n"
                    job=source_job(source,'saved_re.py','RE',dict(fpga=self.worker.name,settings=c),PROFILE)
                    next_job=source_job("def main(devices):\n    return {'status':'completed','reason':'next item ran'}\n",'next.py','Next',{},PROFILE)
                    path=self.path/(exp+'_'+policy+'.json')
                    save(path,dict(schema_version=2,repeat=1,jobs=[make_group([job,next_job],on_failure=policy)]))
                    bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker))}
                    with upload(exp,[PASS,dict(start=PASS,end=EA_FAIL) if stage=='end' else EA_FAIL]):
                        result=QueueRunner(bindings,read(path),self.path/'queue').run()
                    self.assertEqual([s['status'] for s in result['steps']],['completed','completed'],result['steps'])
                    self.assertIn('Ion Check',result['steps'][0]['result']['reason'])
                    self.assertTrue(result['steps'][0]['result']['terminated_early'])
                    self.assertEqual(result['steps'][0]['result']['outcome'],'post_ion_check_failed' if stage=='end' else 'ion_check_failed')
                    report_paths=list(Path(result['folder']).rglob('results.json'))
                    saved=json.loads(report_paths[0].read_text(encoding='utf-8'));self.check_report(saved,stage=stage)
                    from labremote.runtime.queue_monitor_data import ResultStore
                    store=ResultStore();warnings=[]
                    records=store.records(result,result['steps'][0],warnings)
                    self.assertFalse(warnings,warnings);self.assertEqual(len(records),1)
                    self.assertEqual(len(records[0]['batches']),1);self.assertEqual(records[0]['excluded'],1)
                    self.assertIn('Ion Check',records[0]['_summary'])
                    snapshot=store.snapshot(result)
                    self.assertEqual(snapshot['groups'][0]['_rows'][0][3],'조기 종료')
                    self.assertIn('조기 종료 1건',snapshot['groups'][0]['_progress'][3])
        # The saved manifest carries the outcome even after the bulky value is removed.
        from labremote.ui.queue_monitor import QueueMonitor
        panel=QueueMonitor()
        try:
            panel.current=read(Path(result['folder'])/'queue_manifest.json')
            panel.views.setCurrentIndex(1);panel.overview_dirty=True;panel.refresh_overview()
            self.assertEqual(panel.table.item(0,4).text(),'조기 종료')
            self.assertIn('성공 1 / 조기 종료 1',panel.status.text())
        finally:panel.close();panel.deleteLater();APP.processEvents()

    def test_cleanup_failure_blocks_next_queue_item(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner
        exp='entanglement_no_mirror'
        with m.scope(PROFILE,exp):
            source="def main(devices):\n    return devices.fpga(devices.parameters['fpga']).run_entanglement_no_mirror(settings=devices.parameters['settings'],directory=devices.run_directory).wait()\n"
            job=source_job(source,'re.py','RE',dict(fpga=self.worker.name,settings=configuration(exp)),PROFILE)
            job['on_failure']='skip'
            next_job=source_job("def main(devices):\n    return {'status':'completed'}\n",'next.py','Next',{},PROFILE)
            bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker))}
            self.controller._run=Mock(side_effect=[None,RuntimeError('cleanup unconfirmed')])
            with upload(exp,[dict(start=PASS,end=EA_FAIL)]):
                result=QueueRunner(bindings,dict(schema_version=1,repeat=1,jobs=[job,next_job]),self.path/'queue').run()
            self.assertEqual([s['status'] for s in result['steps']],['failed','cancelled'])
            self.assertFalse(result['steps'][0]['result']['continue_allowed'])

    def test_both_standalone_tabs_retain_guard_inputs(self):
        for exp in EXPERIMENTS:
            with m.scope(PROFILE,exp):
                module=import_module('labremote.experiments.'+exp+'.tab')
                cls=module.EntanglementTab if exp=='entanglement' else module.EntanglementNoMirrorTab
                panel=cls(self.worker);c=configuration(exp)
                try:
                    panel.populate(c);self.assertEqual(panel.value(),c)
                    panel.ion_check.enabled.setChecked(False)
                    disabled=panel.value()['ion_check'];self.assertFalse(disabled['enabled'])
                    self.assertEqual(disabled['ea_us'],1000.)
                    path=self.path/(exp+'_settings.json')
                    panel.config_module.save_settings(path,panel.value())
                    panel.populate(panel.config_module.load(path))
                    self.assertEqual(panel.value()['ion_check'],disabled)
                finally:panel.shutdown();panel.close();panel.deleteLater();APP.processEvents()


if __name__=='__main__':unittest.main()
