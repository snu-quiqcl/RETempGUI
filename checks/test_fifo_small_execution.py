"""FIFO rate exemptions use one complete FPGA execution, never Queue totals."""
import threading
import unittest
from copy import deepcopy
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock,patch
from checks import test_continuous_characterization as continuous
from checks.test_measurement_aux import PROFILE,m,rabi,simulate
from labremote.experiments.characterization.shared.streaming import preflight
from labremote.runtime.errors import AcquisitionTimeout

KINDS=('spam','rabi','ramsey')


def configuration(kind,*,large=False,dual=False):
    c=continuous.configuration(kind,dual)
    c.update(T_cool=0,T_cool_repeat=1,T_det=0)
    if kind=='spam':c.update(N_repeat=1,N_average=501 if large else 500)
    else:
        c['N_qubit_control' if kind=='rabi' else 'max_precession_count']=7 if large else 4
        c['N_average']=143 if large else 250
    return c


def acquire(kind):
    module=import_module('labremote.experiments.characterization.shared.'+
                         ('pulse_acquisition' if kind=='ramsey' else 'streaming'))
    return module.run


class BoundaryTests(unittest.TestCase):
    def test_1000_rows_bypass_speed_and_next_representable_size_requires_it(self):
        for kind in KINDS:
            for dual in ((False,) if kind=='ramsey' else (False,True)):
                with self.subTest(kind=kind,dual=dual),m.scope(PROFILE,kind):
                    c=configuration(kind,dual=dual);original=deepcopy(c)
                    preflight(kind,c);self.assertEqual(c,original)
                    module=import_module('labremote.experiments.characterization.'+kind+'.sequence')
                    builder=module.build_program if kind=='ramsey' else module.build_sweep_program
                    # Execute the actual loop/branch instructions: one row per shot,
                    # including both SPAM states and paired PMT values.
                    _,rows=simulate(builder(c,rabi.hardware(c['roles'])))
                    self.assertEqual(len(rows),1000)
                    c=configuration(kind,large=True,dual=dual)
                    with self.assertRaisesRegex(ValueError,'1,002' if kind=='spam' else '1,001'):
                        preflight(kind,c)
                    c.update(T_cool=50000,T_cool_repeat=6,T_det=50000)
                    preflight(kind,c)
                    c['T_det']-=1
                    with self.assertRaisesRegex(ValueError,r'cooling \+ detection.*3\.5'):preflight(kind,c)
                    controller=Mock()
                    with self.assertRaises(ValueError):acquire(kind)(controller,kind,c,threading.Event(),Mock(),Mock())
                    self.assertEqual(controller.mock_calls,[])

    def test_spam_internal_repeats_are_part_of_one_execution(self):
        c=configuration('spam');preflight('spam',c)
        c['N_repeat']=2
        with self.assertRaisesRegex(ValueError,'2,000 FIFO rows'):preflight('spam',c)

    def test_ramsey_detection_repeats_extend_time_but_emit_one_row(self):
        c=configuration('ramsey',large=True)
        c.update(T_cool=50000,T_cool_repeat=6,T_det=25000,T_det_repeat=2)
        preflight('ramsey',c)
        c['T_det']-=1
        with self.assertRaisesRegex(ValueError,'3.5'):preflight('ramsey',c)
        c['T_det']+=1;c['T_det_repeat']=1
        with self.assertRaisesRegex(ValueError,'3.5'):preflight('ramsey',c)
        # Long free evolution and MW pulses do not replace the chosen simple check.
        c.update(precession_time=1000000000,half_pi_time=65535)
        with self.assertRaisesRegex(ValueError,'3.5'):preflight('ramsey',c)
        c=configuration('ramsey');c['T_det_repeat']=2
        preflight('ramsey',c)  # Still 1,000 rows, not 2,000.

    def test_runtime_deadline_still_applies_when_small_run_finishes_late(self):
        for kind in KINDS:
            with self.subTest(kind=kind),m.scope(PROFILE,kind):
                c=configuration(kind);controller=continuous.Controller();clock=[0.]
                def running():
                    clock[0]+=c['timeout_s']+1
                    return 'running'
                controller.device.sequencer_running_status=running
                with continuous.upload_builder(kind,controller,partial=0,running=True), \
                     patch('time.monotonic',side_effect=lambda:clock[0]):
                    with self.assertRaises(AcquisitionTimeout):
                        acquire(kind)(controller,kind,c,threading.Event(),Mock(),Mock())
                self.assertEqual(controller.cleanups,2)
                self.assertTrue(controller.device.stopped)


class EntryPointTests(unittest.TestCase):
    setUp=continuous.EntryPointTests.setUp
    finish=continuous.EntryPointTests.finish

    def test_standalone_and_repeated_saved_queue_accept_1000_fast_rows(self):
        from labremote.api.devices import device_api
        from labremote.runtime.experiment_jobs import source_job
        from labremote.runtime.workflow_queue import QueueRunner,save,read
        for kind in KINDS:
            with self.subTest(kind=kind),m.scope(PROFILE,kind):
                c=configuration(kind,dual=kind!='ramsey')
                start=self.controller.device.starts
                with continuous.upload_builder(kind,self.controller):
                    report=getattr(device_api(self.worker),'run_'+kind)('EA',settings=c,directory=self.path).wait(30)
                self.assertEqual(report['status'],'completed')
                self.assertEqual(self.controller.device.starts-start,1)
                source="def main(devices):\n    return devices.fpga(devices.parameters['fpga']).run_"+kind+"('EA',settings=devices.parameters['settings'],directory=devices.run_directory).wait()\n"
                job=source_job(source,'saved_'+kind+'.py',kind,dict(fpga=self.worker.name,settings=c),PROFILE)
                job['repeat']=2
                path=self.path/(kind+'_queue.json')
                save(path,dict(schema_version=1,repeat=1,jobs=[job]))
                bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker))}
                start=self.controller.device.starts
                with continuous.upload_builder(kind,self.controller):
                    result=QueueRunner(bindings,read(path),self.path/'queue').run()
                self.assertEqual([s['status'] for s in result['steps']],['completed','completed'],result['steps'])
                self.assertEqual(self.controller.device.starts-start,2)

    def test_small_run_nominal_timeout_is_checked_in_standalone_and_workflow(self):
        from labremote.api.devices import device_api
        from labremote.runtime.workflow_runner import run_workflow
        for kind in KINDS:
            with self.subTest(kind=kind),m.scope(PROFILE,kind):
                c=configuration(kind)
                c.update(T_cool=50000,T_cool_repeat=6,T_det=50000,timeout_s=.1)
                with self.assertRaisesRegex(ValueError,'Timeout'):
                    getattr(device_api(self.worker),'run_'+kind)('EA',settings=c,directory=self.path)
                bindings={self.worker.name:('fpga',SimpleNamespace(worker=self.worker))}
                with self.assertRaisesRegex(ValueError,'Timeout'):
                    run_workflow(bindings,lambda devices:getattr(devices.fpga(self.worker.name),'run_'+kind)(
                        'EA',settings=c,directory=self.path).wait(),fpga_id=self.worker.name)
        self.assertEqual(self.controller.device.starts,0);self.assertEqual(self.controller.cleanups,0)


if __name__=='__main__':unittest.main()
