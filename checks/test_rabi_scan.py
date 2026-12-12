"""Offline real device queues, FPGA upload, saved Queue/editor and scan fits."""
import json
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from checks import test_continuous_characterization as continuous
from checks import test_measurement_aux as aux
from labremote.experiments.characterization.rabi_scan import model
from labremote.api.devices import device_api
from labremote.runtime.errors import OperationCancelled


def settings(family='sg384',channel='N'):
    return dict(schema_version=1,experiment='rabi_scan',rabi=continuous.configuration('rabi',True),
                mw=dict(family=family,device='offline_mw',channel=channel,parameter='frequency',start=1999.,stop=2001.,points=3,settle_s=0.),
                detector='SUM',restore=True)


class Parameter:
    def __init__(self):self.value=2.005e9;self.writes=[];self.fail_restore=False
    def get(self):return self.value
    def set(self,value):
        self.writes.append(value)
        if self.fail_restore and value==2.005e9:raise RuntimeError('injected restore fault')
        self.value=value


class ScanTests(unittest.TestCase):
    setUp=continuous.EntryPointTests.setUp
    finish=continuous.EntryPointTests.finish

    def rf(self):
        from labremote.devices.sg384.worker import SG384Worker
        from labremote.runtime.parameters import DeviceProxy
        mw=SG384Worker();mw.name='offline_mw';mw._execution_device=('serial','OFFLINE_MW_'+self.id())
        frequency=Parameter()
        def unchanged(value):
            def reject(_):raise AssertionError('Scan changed RF output/power')
            return SimpleNamespace(get=lambda:value,set=reject)
        raw=SimpleNamespace(frequency=frequency,bnc_output=unchanged(False),n_output=unchanged(True),
                            bnc_power_dbm=unchanged(-20.),n_power_dbm=unchanged(-20.))
        mw.raw_device=raw;mw.cli=raw;mw.ps=DeviceProxy(raw,mw._execution_device,'sg384');mw.start()
        def finish():mw.shutdown();self.assertTrue(mw.wait(5000))
        self.addCleanup(finish)
        return mw,frequency

    def test_standalone_and_saved_queue_same_requests_results_and_monitor(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner,save,read
        from labremote.runtime.queue_monitor_data import ResultStore
        mw,freq=self.rf();workers={('sg384',mw.name):mw}
        bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker)),mw.name:('sg384',SimpleNamespace(worker=mw))}
        with aux.m.scope(aux.PROFILE,'rabi'):
            c=settings();c['rabi']['aux_off']='detection'
            with continuous.upload_builder('rabi',self.controller):
                report=device_api(self.worker).run_rabi_scan(settings=c,workers=workers,directory=self.path/'single').wait(20)
            self.assertEqual(self.controller.device.starts,3)
            self.assertEqual(freq.writes,[1999e6,2000e6,2001e6,2005e6]);self.assertEqual(freq.value,2005e6)
            points=json.loads((Path(report['folder'])/'points.json').read_text())
            self.assertEqual(report['completed_points'],3);self.assertEqual(report['valid_fits'],0)
            self.assertTrue((Path(report['folder'])/'scan.png').is_file())
            configuration=json.loads((Path(report['folder'])/'configuration.json').read_text())
            self.assertEqual(len(configuration['source_sha256']),4)
            self.assertTrue(all(p['status']=='completed' and not p['metrics']['valid'] for p in points))
            for p in points:self.assertTrue((Path(report['folder'])/p['folder']/'raw_fifo.csv').is_file())
            source='def main(devices):\n    from labremote.runtime.experiment_jobs import execute\n    return execute(devices)\n'
            job=source_job(source,'builtin_experiment.py','Rabi scan',dict(kind='RabiScanTab',fpga=self.worker.name,settings=c),aux.PROFILE)
            path=self.path/'plan.json';save(path,dict(schema_version=1,repeat=1,jobs=[job]));plan=read(path)
            self.assertEqual(plan['jobs'][0]['parameters']['settings'],c)
            with continuous.upload_builder('rabi',self.controller):
                result=QueueRunner(bindings,plan,self.path/'queue').run()
            self.assertEqual(result['steps'][0]['status'],'completed',result['steps'][0])
            self.assertEqual(self.controller.device.starts,6)
            store=ResultStore();warnings=[];records=store.records(result,result['steps'][0],warnings)
            self.assertEqual(warnings,[]);self.assertEqual(len(records),1)
            self.assertEqual(records[0]['kind'],'rabi_scan');self.assertEqual(len(records[0]['points']),3)

    def test_preflight_before_mw_or_fpga_and_keep_last_frequency(self):
        mw,freq=self.rf();api=device_api(self.worker)
        with aux.m.scope(aux.PROFILE,'rabi'):
            c=settings();c['rabi'].update(N_average=501,T_cool_repeat=1)
            with self.assertRaisesRegex(ValueError,'3.5'):api.run_rabi_scan(settings=c,workers={('sg384',mw.name):mw},directory=self.path)
            c=settings();c['rabi']['timeout_s']=.1;c['rabi']['N_qubit_control']=100
            with self.assertRaisesRegex(ValueError,'timeout|Timeout'):api.run_rabi_scan(settings=c,workers={('sg384',mw.name):mw},directory=self.path)
            self.assertEqual(freq.writes,[]);self.assertEqual(self.controller.device.starts,0)
            c=settings();c['restore']=False
            with continuous.upload_builder('rabi',self.controller):
                report=api.run_rabi_scan(settings=c,workers={('sg384',mw.name):mw},directory=self.path).wait(20)
            self.assertEqual(freq.writes,[1999e6,2000e6,2001e6]);self.assertEqual(report['restoration'],'not_requested')

    def test_stop_keeps_partial_child_and_restores(self):
        mw,freq=self.rf();api=device_api(self.worker)
        from labremote.experiments.characterization.rabi_scan.runner import RabiScanRunner
        original=RabiScanRunner.publish
        def progress(runner,**changes):
            original(runner,**changes)
            if changes.get('phase')=='Rabi 1/3':self.controller.device.stop_after_read=runner.group.stop
        with aux.m.scope(aux.PROFILE,'rabi'),patch.object(RabiScanRunner,'publish',progress),continuous.upload_builder('rabi',self.controller,partial=5,running=True):
            handle=api.run_rabi_scan(settings=settings(),workers={('sg384',mw.name):mw},directory=self.path)
            with self.assertRaises(OperationCancelled):handle.wait(20)
        report=handle.execution.results['EA']['report'];points=handle.execution.results['EA']['records']
        self.assertEqual(report['status'],'cancelled');self.assertEqual(report['restoration'],'restored')
        self.assertEqual(freq.value,2005e6);self.assertEqual(len(points),1)
        child=Path(report['folder'])/points[0]['folder']
        self.assertTrue((child/'raw_fifo.csv').exists())
        self.assertEqual(points[0]['status'],'cancelled')

    def test_failed_restore_stops_queue_even_with_skip_policy(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner
        mw,freq=self.rf();freq.fail_restore=True
        bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker)),mw.name:('sg384',SimpleNamespace(worker=mw))}
        source='def main(devices):\n    from labremote.runtime.experiment_jobs import execute\n    return execute(devices)\n'
        with aux.m.scope(aux.PROFILE,'rabi'):
            job=source_job(source,'builtin_experiment.py','Scan',dict(kind='RabiScanTab',fpga=self.worker.name,settings=settings()),aux.PROFILE)
            job['on_failure']='skip';job['repeat']=2
            with continuous.upload_builder('rabi',self.controller):
                result=QueueRunner(bindings,dict(schema_version=1,repeat=1,jobs=[job]),self.path/'failed').run()
            self.assertEqual(result['steps'][0]['status'],'failed')
            self.assertNotEqual(result['steps'][1]['status'],'completed');self.assertEqual(self.controller.device.starts,3)

    def test_standalone_ui_roundtrip_and_hidden_plot_deferral(self):
        from labremote.experiments.characterization.rabi_scan.tab import RabiScanTab
        mw,_=self.rf()
        bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker)),mw.name:('sg384',SimpleNamespace(worker=mw))}
        with patch.object(RabiScanTab,'default_path',return_value=self.path/'settings.json'),patch('labremote.ui.mapping_persistence.destination',return_value=self.path/'settings.json'),patch.object(model.rabi,'load',return_value=settings()['rabi']):
            tab=RabiScanTab(self.worker,'EA',lambda:bindings);self.addCleanup(tab.deleteLater)
            tab.populate(settings());self.assertEqual(tab.value(),settings())
            with patch.object(model,'draw') as draw:
                tab.progress('RABI_SCAN',dict(run_id='test',chamber='EA',settings=settings(),records=[],folder=str(self.path),points=0,total=3))
                draw.assert_not_called()
                tab.show();aux.APP.processEvents();draw.assert_called_once()
                tab.hide();aux.APP.processEvents()
            tab.save()
            from labremote.configuration.experiment_settings import read
            self.assertEqual(read(self.path/'settings.json'),settings())
            tab.close();aux.APP.processEvents()


class ModelAndEditorTests(unittest.TestCase):
    def test_fit_uses_selected_sum_and_keeps_invalid_as_gaps(self):
        import numpy as np
        times=np.arange(40)*.5;fit=model.rabi.fit(times,.12+.7*np.sin(np.pi*140000*times*1e-6)**2)
        self.assertTrue(fit['valid']);self.assertAlmostEqual(fit['amplitude'],.7,places=5)
        result=model.fit_metrics({'curves':[dict(detector='SUM',fit=fit),dict(detector='PMT',fit={'valid':False})]},'SUM')
        self.assertAlmostEqual(result['rabi_frequency_hz'],140000,places=1)
        self.assertAlmostEqual(result['amplitude'],.7,places=5)
        self.assertIsNone(model.fit_metrics(None,'SUM')['amplitude'])

    def test_channel_precision_step_and_queue_editor_roundtrip(self):
        from labremote.runtime.experiment_jobs import source_job
        from labremote.ui.workflow_parameters import WorkflowJobDialog
        from labremote.configuration.experiment_settings import pack,unpack
        with aux.m.scope(aux.PROFILE,'rabi'):
            for family,channel,start,stop in [('sg384','BNC',1999,2001),('windfreak','B',1999,2001),('anapico','',1999,2001),('dds4',3,70,80)]:
                c=settings(family,channel);c['mw'].update(start=start,stop=stop);c['rabi']['aux_off']='mw'
                if family=='dds4':c['mw']['dds_clock_hz']=1e9
                self.assertEqual(unpack(pack(model.validate(c))),c)
                job=source_job('def main(devices):\n    return None\n','builtin_experiment.py','Scan',dict(kind='RabiScanTab',fpga=aux.PROFILE.device_id,settings=c),aux.PROFILE)
                dialog=WorkflowJobDialog(job);self.addCleanup(dialog.deleteLater)
                self.assertEqual(dialog.error.text(),'')
                self.assertEqual(dialog.editor.channel.currentData(),channel)
                dialog.pin_settings.editors[0][1].aux_off.setCurrentIndex(1)
                dialog.accept();self.assertEqual(dialog.result(),aux.W.QDialog.Accepted,dialog.error.text())
                saved=dialog.job['parameters']['settings'];self.assertEqual(saved,c)
                reopened=WorkflowJobDialog(dialog.job);self.addCleanup(reopened.deleteLater)
                self.assertEqual(reopened.editor.value(),c)
            self.assertEqual(model.points_from_step(100.,100.3,.1),4)
            with self.assertRaises(ValueError):model.points_from_step(100,100.3,.2)
        aux.APP.processEvents()


if __name__=='__main__':unittest.main()
