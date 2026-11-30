"""Offline Decay Scan integration checks. Run against an isolated config copy."""
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import numpy as np
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PyQt5 import QtWidgets as W
from labremote.devices.fpga import mapping
from labremote.configuration import experiment_settings
from labremote.experiments.decay_scan import model
from labremote.experiments.decay_scan.runner import DecayScanRunner
from labremote.runtime.errors import OperationCancelled
APP=W.QApplication.instance() or W.QApplication([])


class Signal:
    def __init__(self):self.callbacks=[]
    def connect(self,callback):self.callbacks.append(callback)
    def emit(self,*args):
        for callback in self.callbacks:callback(*args)


def worker():
    w=SimpleNamespace(name='fpga_local',family='fpga',profile=mapping.load_profile('fpga_local'),
                      ps=None,connection_error=None,_closing=False,_fpga_owner=None,_background_tasks=set(),
                      task_progress=Signal(),task_changed=Signal(),has_requests=lambda:False)
    w.decay_scan_runners={n:SimpleNamespace(running=lambda:False,handle=None) for n in range(1,5)}
    return w


def settings(number=1):
    with mapping.scope(mapping.load_profile('fpga_local'),'decay'),mapping.editing_settings():
        c=model.defaults(number)
        for a in 'xyz':c.update({a+'_start_um':0.,a+'_stop_um':2.,a+'_step_um':1.})
        c['settle_ms']=0;c['decay']['outer_loop']=2
        return c


class DecayScanTests(unittest.TestCase):
    def setUp(self):
        from labremote.ui import mapping_persistence
        self.settings_dir=tempfile.TemporaryDirectory();self.addCleanup(self.settings_dir.cleanup)
        original=mapping_persistence.destination
        def destination(view):
            return Path(self.settings_dir.name)/f'scan_{view.number}.json' if type(view).__name__=='DecayScanTab' else original(view)
        for stub in (patch.object(model,'path',side_effect=lambda n:Path(self.settings_dir.name)/f'scan_{n}.json'),
                     patch.object(mapping_persistence,'destination',side_effect=destination)):
            stub.start();self.addCleanup(stub.stop)

    def test_inclusive_threshold_channels_and_missing_mask(self):
        h=np.zeros((2,2,100),dtype=np.int64);h[0,0,79:82]=[3,5,7];h[0,1,80]=11
        np.testing.assert_equal(model.counts(h,80,0,[True,False]),[12,np.nan])
        np.testing.assert_equal(model.counts(h,80,'sum',[True,False]),[23,np.nan])
        self.assertEqual(model.counts(h,81,'sum')[0],7)

    def test_four_roles_and_nested_settings_roundtrip(self):
        self.assertEqual([model.role(n)['axes'][:2] for n in range(1,5)],
                         [['EA_px','EA_py'],['EA_sx','EA_sy'],['EC_px','EC_py'],['EC_sx','EC_sy']])
        profile=mapping.load_profile('fpga_local')
        with mapping.scope(profile,'decay'),mapping.editing_settings():
            c=settings();c['decay']=__import__('labremote.devices.fpga.routing',fromlist=['normalize']).normalize(c['decay'],'decay')
            packed=experiment_settings.pack(c)
            self.assertIn('fpga_mapping',packed['decay']);self.assertNotIn('roles',packed['decay'])
            restored=experiment_settings.unpack(packed)
            self.assertEqual(experiment_settings.pack(restored),packed)
            model.validate(restored)
            with self.assertRaises(ValueError):model.validate(dict(restored,scan=3))
            paths=[model.path(n) for n in range(1,5)];self.assertEqual(len(set(paths)),4)

    def test_four_ui_tabs_settings_mode_and_queue(self):
        from labremote.experiments.decay_scan.tab import DecayScanTab
        from labremote.runtime.experiment_jobs import make_job
        from labremote.ui.queue_experiment_parameters import ExperimentParameters
        from labremote.ui.queue_fpga import QueueFPGASettings
        w=worker();views=[]
        try:
            for n in range(1,5):
                view=DecayScanTab(w,lambda:{},n);views.append(view);view.populate(settings(n))
                view.decay_fields['DECAY_THRESHOLD'].setValue(80+n)
            self.assertEqual([v.value()['decay']['DECAY_THRESHOLD'] for v in views],[81,82,83,84])
            self.assertEqual([v.value()['decay']['chamber'] for v in views],['EA','EA','EC','EC'])
            v=views[0];v.mode.setCurrentIndex(v.mode.findData('174_dual'))
            self.assertIn(('roles','PMT2'),v.mapping.choices);self.assertNotIn(('roles','EOM_7G1'),v.mapping.choices)
            v.mode.setCurrentIndex(v.mode.findData('171_single'))
            self.assertNotIn(('roles','PMT2'),v.mapping.choices);self.assertIn(('roles','EOM_7G1'),v.mapping.choices)
            with patch.object(v,'request',return_value=(SimpleNamespace(worker=SimpleNamespace(name='EA_px')),SimpleNamespace(worker=SimpleNamespace(name='EA_py')),v.value(),None)):
                job=make_job(v,w,'test')
            self.assertEqual(job['parameters']['kind'],'DecayScanTab')
            params=ExperimentParameters(job['parameters']);params.fields['decay.DECAY_THRESHOLD'].setText('90')
            edited=params.parameters(job['parameters']);self.assertEqual(edited['settings']['decay']['DECAY_THRESHOLD'],90)
            q=SimpleNamespace(parameters=edited,kind=None,experiment_name=lambda:'decay')
            self.assertEqual(QueueFPGASettings.groups(q)[0][0],('settings','decay'))
            c=v.value();v.initialize_result(c,[0,1,2],[0,1,2],[])
            v.data['complete'][0,1,1]=True;v.data['histograms'][0,1,1,0,85]=20
            v.controls();self.assertTrue(v.maximum.isEnabled());self.assertTrue(v.image_btn.isEnabled())
            v.select_maximum();self.assertEqual(tuple(v.selected),(0,1,1))
            v.view_threshold.setValue(86);self.assertIn('0 counts',v.selected_summary.text())
            for view in views:
                view.save_settings()
                with mapping.scope(w.profile,'decay'),mapping.editing_settings():
                    self.assertEqual(model.load(view.number)['decay']['DECAY_THRESHOLD'],view.decay_fields['DECAY_THRESHOLD'].value())
            params.deleteLater()
        finally:
            for view in views:view.shutdown();view.deleteLater()

    def exercise_runner(self,c,folder,cancel=False,limits=None):
        calls=[];published=[];w=worker();r=DecayScanRunner(w,c['scan'])
        r.group=SimpleNamespace(stop=threading.Event(),owner=object());r.handle=SimpleNamespace(cancelled=lambda:False)
        r.check=lambda:None;r.wait=lambda seconds:None;r.publish=lambda **state:published.append(state)
        r.call=lambda handle:handle.wait();r.save_plot=lambda *args:None
        class API:
            def __init__(self,name):self.name=name
            def status(self):return SimpleNamespace(wait=lambda:dict(online=True,status='standby',position=0.))
            def move(self,target,**kwargs):calls.append(('move',self.name,target));return self.status()
            def stop(self):calls.append(('stop',self.name));return SimpleNamespace(wait=lambda:None)
        acquisitions=[]
        def acquire(d,rows,received,batch):
            acquisitions.append(d)
            for b in range(d['outer_loop']):
                channels=2 if d['mode'].endswith('dual') else 1
                h=np.zeros((channels,d['MAX_TIME_DIFFERENCE']),dtype=int);h[0,80]=b+1
                if channels==2:h[1,80]=10*(b+1)
                received(dict(batch=b,histograms=h.tolist(),trials=100))
                if cancel and len(acquisitions)==2:raise OperationCancelled('test cancel')
        r.acquire=acquire
        motors=[SimpleNamespace(name=name) for name in model.role(c['scan'])['axes'][:3 if c['z_enabled'] else 2]]
        from labremote.configuration import device_config
        original=device_config.load_device_config
        def config(family,name):
            if family=='motors':return dict(limits=limits or dict(min_position=0,max_position=12))
            return original(family,name)
        c=dict(c,directory=folder)
        with patch('labremote.experiments.decay_scan.runner.device_api',side_effect=lambda m,group=None:API(m.name)),patch('labremote.configuration.device_config.load_device_config',side_effect=config):
            if cancel:
                with self.assertRaises(OperationCancelled):r.run_scan(c,motors)
                report=next(p['result'] for p in reversed(published) if 'result' in p)
            elif limits:
                with self.assertRaises(ValueError):r.run_scan(c,motors)
                return calls,None,None
            else:report=r.run_scan(c,motors)
        loaded,data=model.load_result(Path(report['folder'])/'results.json')
        return calls,loaded,data

    def test_raster_order_and_position_histograms(self):
        with tempfile.TemporaryDirectory() as folder:
            c=settings();c['decay']['DECAY_THRESHOLD']=80
            calls,report,data=self.exercise_runner(c,folder)
            self.assertEqual(report['status'],'completed');self.assertEqual(report['points_completed'],9)
            self.assertTrue(data['complete'].all());self.assertTrue((data['histograms'][...,0,80]==3).all())
            self.assertTrue((data['programmed_trials']==200).all())
            moves=[v for v in calls if v[0]=='move']
            self.assertEqual([v[2] for v in moves if v[1]=='EA_px'],[0,.001,.002]*3)
            self.assertEqual([v[2] for v in moves if v[1]=='EA_py'],[0,.001,.002])

    def test_cancel_retains_partial_histogram_but_masks_point(self):
        with tempfile.TemporaryDirectory() as folder:
            calls,report,data=self.exercise_runner(settings(),folder,cancel=True)
            self.assertEqual(report['status'],'cancelled');self.assertEqual(report['points_completed'],1)
            self.assertEqual(data['histograms'][0,0,1,0,80],1)
            self.assertFalse(data['complete'][0,0,1]);self.assertEqual(data['programmed_trials'][0,0,1],100)
            self.assertEqual(len([v for v in calls if v[0]=='stop']),2)

    def test_xyz_dual_channel_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            c=settings();c['z_enabled']=True;c['decay']['mode']='171_dual'
            calls,report,data=self.exercise_runner(c,folder)
            self.assertEqual(report['points_completed'],27)
            self.assertEqual(data['histograms'].shape,(3,3,3,2,c['decay']['MAX_TIME_DIFFERENCE']))
            self.assertTrue((model.counts(data['histograms'],80,'sum',data['complete'])==33).all())
            self.assertEqual([v[2] for v in calls if v[:2]==('move','EA_pz')],[0,.001,.002])

    def test_workspace_registers_four_decay_scan_tabs(self):
        from labremote.ui.experiment_workspace import ExperimentWorkspace
        host=SimpleNamespace(family_tabs={'fpga':{}},_bindings=lambda:{},queue_tab=SimpleNamespace(still_running=lambda:False))
        view=ExperimentWorkspace(host)
        try:
            names=[view.tabText(i) for i in range(view.count())]
            tabs=view.widget(names.index('Decay Scan'))
            self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],[r['title'] for r in model.ROLES])
            self.assertEqual(len({tabs.widget(i).settings_id for i in range(tabs.count())}),4)
        finally:view.shutdown();view.deleteLater()

    def test_travel_preflight_rejects_before_any_motion(self):
        with tempfile.TemporaryDirectory() as folder:
            calls,_,_=self.exercise_runner(settings(),folder,limits=dict(min_position=0,max_position=.0005))
            self.assertEqual(calls,[])

    def test_existing_motor_scan_detects_decay_scan_conflict(self):
        from labremote.runtime.workflow_runner import conflicting_scan
        motor=SimpleNamespace(family='motors',_execution_device=('test','motor'),_background_tasks=set())
        task=type('Task',(),{'label':'DECAY_SCAN','running':lambda self:True})()
        task.participants=(motor,);motor._background_tasks.add(task)
        self.assertTrue(conflicting_scan((motor,)))


if __name__=='__main__':unittest.main()
