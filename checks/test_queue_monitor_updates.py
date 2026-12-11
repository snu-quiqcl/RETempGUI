"""Offline Queue monitor notification, aggregation and rendering regressions."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from PyQt5 import QtWidgets
from labremote.runtime.json_storage import save_json
from labremote.runtime.queue_monitor_data import ResultStore
from labremote.runtime.queue_spam_stats import prepare,SpamPool
from labremote.ui.queue_group_monitor import GroupDashboard,WorkflowPanel
from labremote.ui.queue_monitor import QueueMonitor

APP=QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def analysis(n0=100,e0=10,n1=10,e1=4):
    def channel(errors):
        return dict(threshold=2,states=[dict(condition=i,N_received=n,N_error=e,
                    histogram=[n-e,0,e] if i==0 else [e,0,n-e])
                    for i,(n,e) in enumerate(zip((n0,n1),errors))])
    return dict(detector_count=2,detectors={'PMT':channel((0,0)),
                'PMT2':channel((0,0)),'SUM':channel((e0,e1))})


def fixture(root,count=3):
    jobs=[dict(id='spam',name='SPAM',monitor=dict(kind='spam',title='',view='cumulative'))]
    steps=[]
    for i in range(count):
        folder=root/str(i)/'spam'/'EA'
        save_json(folder/'result.json',dict(experiment='spam',chamber='EA',status='completed'))
        save_json(folder/'configuration.json',dict(settings=dict(chamber='EA',N_threshold=2,detector_count=2)))
        save_json(folder/'analysis.json',analysis())
        steps.append(dict(step_id=str(i),job_id='spam',name='SPAM',iteration=1,job_repeat=1,
                          group_id='g',group_name='Group',group_iteration=i+1,group_repeat=count,
                          directory=str(i),status='completed',elapsed_s=1.))
    return dict(queue_id='test',status='completed',folder=str(root),plan=dict(jobs=jobs),steps=steps)


def drain(predicate,timeout=5):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        APP.processEvents()
        if predicate():return
        time.sleep(.005)
    raise AssertionError('UI did not settle')


class DataTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.state=fixture(self.root);self.store=ResultStore()

    def view(self,snapshot,cycle=None):
        return snapshot['groups'][0]['slots'][0]['_spam_views'][cycle][0]

    def test_warm_notification_uses_no_filesystem_and_reuses_group(self):
        first=self.store.snapshot(self.state)
        with patch.object(Path,'stat',side_effect=AssertionError('unexpected stat')), \
             patch.object(self.store,'build_groups',side_effect=AssertionError('rebuild')):
            second=self.store.snapshot(deepcopy(self.state),changed_paths=set())
        self.assertIs(first['groups'][0],second['groups'][0])

    def test_one_changed_file_does_not_touch_other_steps(self):
        first=self.store.snapshot(self.state)
        path=self.root/'1/spam/EA/analysis.json';save_json(path,analysis(e0=20))
        original=Path.stat;calls=[]
        def stat(path,*args,**kwargs):
            calls.append(path)
            if self.root/'0' in path.parents or self.root/'2' in path.parents:raise AssertionError('unrelated stat')
            return original(path,*args,**kwargs)
        with patch.object(Path,'stat',stat):second=self.store.snapshot(self.state,{str(path)})
        self.assertTrue(calls)
        value=self.view(second);self.assertAlmostEqual(value['fidelities'][1],1-40/300)
        self.assertEqual(value['received'],[300,30])
        self.assertEqual(value['histograms'][0],[260,0,40])
        self.assertIs(first['groups'][0]['slots'][0]['_spam_views'][1],second['groups'][0]['slots'][0]['_spam_views'][1])
        self.assertEqual(self.view(first)['histograms'][0],[270,0,30])

    def test_full_api_still_detects_external_changes_and_replacements(self):
        self.store.snapshot(self.state)
        path=self.root/'0/spam/EA/analysis.json';save_json(path,analysis(e0=20))
        self.assertEqual(self.view(self.store.snapshot(self.state))['histograms'][0],[260,0,40])
        self.assertEqual(self.view(self.store.snapshot(self.state))['received'],[300,30])

    def test_nested_result_and_status_change(self):
        self.store.snapshot(self.state)
        folder=self.root/'0/new/deep/EC'
        save_json(folder/'result.json',dict(experiment='spam',chamber='EC',status='completed'))
        save_json(folder/'configuration.json',dict(settings=dict(chamber='EC',N_threshold=2)))
        save_json(folder/'analysis.json',analysis())
        self.state['steps'][0]['status']='failed'
        snap=self.store.snapshot(self.state,{str(self.root/'0')})
        self.assertEqual(len(snap['groups'][0]['slots'][0]['_spam_views'][None]),2)
        self.assertEqual(snap['groups'][0]['_progress'][0],2)
        self.assertEqual(snap['groups'][0]['_rows'][0][3],'failed')

    def test_new_directory_under_previously_missing_root(self):
        step=self.state['steps'][0];step['directory']='new';step['status']='running'
        self.store.snapshot(self.state)
        self.assertIn(str(self.root),self.store.watch_paths)
        (self.root/'0').rename(self.root/'new')
        snap=self.store.snapshot(self.state,{str(self.root)})
        self.assertEqual(self.view(snap)['received'],[300,30])

    def test_external_result_file_sidecar_and_parent_notification(self):
        folder=self.root/'outside';(self.root/'0/spam/EA').rename(folder)
        self.state['steps'][0]['result']={'result_paths':[str(folder/'result.json')]}
        self.store.snapshot(self.state)
        save_json(folder/'analysis.json',analysis(e0=22))
        snap=self.store.snapshot(self.state,{str(folder/'analysis.json')})
        self.assertEqual(self.view(snap)['histograms'][0][-1],42)
        save_json(folder/'analysis.json',analysis(e0=33))
        snap=self.store.snapshot(self.state,{str(folder)})
        self.assertEqual(self.view(snap)['histograms'][0][-1],53)

    def test_settings_profiles_exclusion_and_missing_histogram(self):
        folder=self.root/'0/spam/EA'
        save_json(folder/'configuration.json',dict(settings=dict(chamber='EA',N_threshold=8)))
        save_json(self.root/'1/spam/EA/result.json',dict(experiment='spam',chamber='EA',status='aborted'))
        a=analysis();del a['detectors']['SUM']['states'][1]['histogram']
        save_json(self.root/'2/spam/EA/analysis.json',a)
        views=self.store.snapshot(self.state)['groups'][0]['slots'][0]['_spam_views'][None]
        self.assertEqual(len(views),2)
        self.assertEqual(sum(v['excluded'] for v in views),1)
        self.assertEqual([v['received'] for v in views],[[100,10],[100,10]])
        self.assertIsNone(views[1]['histograms'][1])

    def test_ion_checkpoint_replaced_by_final_result(self):
        self.state['plan']['jobs'][0]['monitor']['kind']='ion'
        step=self.state['steps'][0];step['directory']='ion';step['status']='running'
        folder=self.root/'ion';samples=[dict(counts=dict(a=100,b=0,c=100),decision='normal')]
        save_json(folder/'configuration.json',dict(experiment='ion_check',settings={}))
        save_json(folder/'samples.json',samples)
        first=self.store.snapshot(self.state)
        self.assertEqual(first['groups'][0]['slots'][0]['records'][0]['status'],'running')
        save_json(folder/'result.json',dict(settings={},samples=samples*2,dac={},status='completed'))
        second=self.store.snapshot(self.state,{str(folder)})
        records=second['groups'][0]['slots'][0]['records']
        self.assertEqual(len(records),1);self.assertEqual(len(records[0]['samples']),2)
        self.assertEqual(records[0]['status'],'completed')

    def test_re_pool_is_reused_on_unrelated_spam_change(self):
        from labremote.experiments.entanglement.config import defaults
        from labremote.experiments.entanglement.plotting import Accumulator
        self.state['plan']['jobs'].append(dict(id='re',name='RE',monitor=dict(kind='ent_with_mirror',title='',view='cumulative')))
        step=dict(self.state['steps'][0],step_id='re',job_id='re',directory='re',name='RE')
        self.state['steps'].append(step)
        measurement=dict(a=[0]*120,c=[0]*120,coincidence=[0]*240,batch=0,attempts=10,heralded=True,
                         state_label='01',state_counts={'ea':1,'ec':9},elapsed_s=2.,outcome='heralded')
        path=self.root/'re/results.json'
        save_json(path,dict(experiment='entanglement',configuration=dict(settings=dict(defaults(),basis='zz'),fpga='offline'),
                            status='completed',batches=[dict(status='completed',measurement=measurement)]))
        first=self.store.snapshot(self.state)
        previous=next(s for s in first['groups'][0]['slots'] if s['job_id']=='re')
        self.assertEqual(previous['_ent_views'][None][1]['attempts'],10)
        spam_path=self.root/'0/spam/EA/analysis.json';save_json(spam_path,analysis(e0=20))
        with patch.object(Accumulator,'add',side_effect=AssertionError('unrelated RE accumulation')):
            second=self.store.snapshot(self.state,{str(spam_path)})
        self.assertIs(previous,next(s for s in second['groups'][0]['slots'] if s['job_id']=='re'))


class StatisticsTests(unittest.TestCase):
    def record(self,a,**kwargs):
        return dict(step_id='s',path='r',cycle=1,status='completed',settings={},chamber='EA',
                    _profile='p',_revision=1,_spam=prepare(a),**kwargs)

    def test_sum_and_equal_state_weights_not_pmt_fidelity_or_shot_weight(self):
        pool=SpamPool();view=pool.update([self.record(analysis())])[None][0]
        self.assertEqual(view['fidelities'],[.75,.9,.6])
        self.assertEqual(view['histograms'],[[90,0,10],[4,0,6]])
        self.assertEqual(view['basis'],'PMT1+PMT2')

    def test_legacy_pair_counts_and_overflow_bins(self):
        a=dict(detector_count=2,detectors={role:dict(threshold=2,states=[
            dict(condition=0,N_received=2,N_error=0,counts=[0,30]),
            dict(condition=1,N_received=2,N_error=0,counts=[1,2])]) for role in ('PMT','PMT2')})
        summary=prepare(a)
        self.assertEqual(summary['states'][0]['histogram'][60],1)
        self.assertEqual(summary['states'][0]['errors'],1)
        pool=SpamPool();r=self.record(a);first=pool.update([r])
        with patch('labremote.runtime.queue_spam_stats.prepare',side_effect=AssertionError('reanalysis')):
            self.assertIs(first,pool.update([r]))

    def test_missing_sum_never_falls_back_to_pmt1(self):
        a=analysis();del a['detectors']['SUM']
        view=SpamPool().update([self.record(a)])[None][0]
        self.assertEqual(view['fidelities'],[None,None,None]);self.assertEqual(view['unavailable'],1)

    def test_remove_replace_and_single_detector(self):
        pool=SpamPool();r=self.record(analysis()['detectors']['SUM'])
        first=pool.update([r]);self.assertEqual(first[None][0]['basis'],'PMT1')
        new=dict(r,_revision=2,_spam=prepare(analysis(e0=0)['detectors']['SUM']))
        view=pool.update([new])[None][0]
        self.assertEqual(view['histograms'][0],[100,0,0]);self.assertEqual(view['received'],[100,10])
        self.assertEqual(pool.update([]),{None:[]})


class UITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.state=fixture(self.root)

    def test_spam_artists_reused_and_cycles_match_histogram(self):
        slot=ResultStore().snapshot(self.state)['groups'][0]['slots'][0]
        panel=WorkflowPanel(slot);self.addCleanup(panel.close);panel.show();APP.processEvents()
        self.assertNotIn('표시 오류',panel.summary.text())
        self.assertIn('전체 75.00%',panel.summary.text());self.assertIn('상태 0 90.00%',panel.summary.text())
        self.assertIn('상태 1 60.00%',panel.summary.text())
        key=next(iter(panel.spam_plot.artists));artists=panel.spam_plot.artists[key]
        panel.mode.setCurrentIndex(1)
        self.assertIs(artists,panel.spam_plot.artists[key])
        self.assertEqual(list(artists[2][0].get_xdata()),[3])
        self.assertEqual(list(artists[3][0].get_data().values),[90,0,10])
        panel.mode.setCurrentIndex(2);panel.cycle.setCurrentIndex(0)
        self.assertEqual(list(artists[2][0].get_xdata()),[1])
        panel.canvas.draw()

    def test_hidden_overview_deferred_and_unchanged_graph_not_redrawn(self):
        monitor=QueueMonitor();self.addCleanup(monitor.close);monitor.show();APP.processEvents()
        with patch.object(monitor,'draw',wraps=monitor.draw) as draw:
            monitor.show_manifest(self.state);self.assertEqual(draw.call_count,0)
            monitor.views.setCurrentIndex(1);self.assertEqual(draw.call_count,1)
        self.assertEqual(monitor.table.rowCount(),3)
        line=monitor.line
        with patch.object(monitor.canvas,'draw_idle') as redraw:
            monitor.show_manifest(deepcopy(self.state));redraw.assert_not_called()
        self.assertIs(line,monitor.line)
        changed=deepcopy(self.state);changed['steps'][0]['result']={'metrics':{'value':7}}
        monitor.show_manifest(changed);monitor.views.setCurrentIndex(0)
        monitor.metric.setCurrentIndex(monitor.metric.findData('metric:value'))
        monitor.views.setCurrentIndex(1)
        self.assertEqual(monitor.axis.get_ylabel(),'value');self.assertEqual(list(line.get_ydata()),[7])
        drain(lambda:monitor.dashboard.reader is None)

    def test_notifications_during_read_coalesce_without_losing_paths(self):
        panel=GroupDashboard();self.addCleanup(panel.close);panel.show();APP.processEvents()
        panel.accept(self.state);drain(lambda:panel.reader is None)
        # Test the real single reader while file notifications arrive in a burst.
        entered=threading.Event();release=threading.Event();calls=[];original=panel.store.snapshot
        def snapshot(state,changed_paths=None):
            calls.append(changed_paths)
            if len(calls)==1:entered.set();release.wait(3)
            return original(state,changed_paths)
        with patch.object(panel.store,'snapshot',snapshot):
            panel.accept(self.state);self.assertTrue(entered.wait(2))
            p=self.root/'0/spam/EA/analysis.json';q=self.root/'1/spam/EA/analysis.json'
            save_json(p,analysis(e0=20));save_json(q,analysis(e0=30))
            panel.files_changed(str(p));panel.poll();panel.files_changed(str(q));panel.poll()
            release.set();drain(lambda:panel.reader is None and panel.pending is None)
        self.assertEqual(len(calls),2);self.assertTrue({str(p),str(q)}<=calls[1])
        view=panel.snapshot['groups'][0]['slots'][0]['_spam_views'][None][0]
        self.assertEqual(view['histograms'][0],[240,0,60])
        self.assertEqual(panel.timer.interval(),1200)

    def test_atomic_file_notifications_rearm_watch_and_no_idle_poll(self):
        panel=GroupDashboard();self.addCleanup(panel.close);panel.show();APP.processEvents()
        panel.timer.setInterval(0);panel.accept(self.state);drain(lambda:panel.reader is None)
        path=self.root/'0/spam/EA/analysis.json'
        def value():return panel.snapshot['groups'][0]['slots'][0]['_spam_views'][None][0]['histograms'][0][-1]
        for error in (20,30):
            save_json(path,analysis(e0=error));drain(lambda:value()==error+20 and panel.reader is None)
            self.assertIn(str(path),panel.watcher.files())
        drain(lambda:not panel.timer.isActive() and panel.reader is None and panel.pending is None)
        with patch.object(panel,'launch') as launch:
            for _ in range(5):APP.processEvents()
            launch.assert_not_called()

    def test_save_between_initial_read_and_watch_registration_is_observed(self):
        panel=GroupDashboard();self.addCleanup(panel.close);panel.show();APP.processEvents()
        panel.timer.setInterval(0);original=panel.watcher.addPaths;calls=[]
        path=self.root/'0/spam/EA/analysis.json'
        def add(paths):
            if not calls:save_json(path,analysis(e0=33))
            calls.append(paths);return original(paths)
        with patch.object(panel.watcher,'addPaths',add):
            panel.accept(self.state)
            drain(lambda:panel.snapshot is not None and
                  panel.snapshot['groups'][0]['slots'][0]['_spam_views'][None][0]['histograms'][0][-1]==53
                  and panel.reader is None and not panel.timer.isActive())

    def test_explicit_reopen_validates_same_queue_again(self):
        monitor=QueueMonitor();self.addCleanup(monitor.close)
        monitor.show_saved(self.state);drain(lambda:monitor.dashboard.reader is None)
        path=self.root/'0/spam/EA/analysis.json';save_json(path,analysis(e0=33))
        monitor.show_saved(self.state);drain(lambda:monitor.dashboard.reader is None)
        view=monitor.dashboard.snapshot['groups'][0]['slots'][0]['_spam_views'][None][0]
        self.assertEqual(view['histograms'][0][-1],53)


if __name__=='__main__':unittest.main()
