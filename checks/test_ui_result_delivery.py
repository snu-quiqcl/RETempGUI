"""Real Qt delivery: scoped notifications and latest results without hidden drawing."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import threading
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock,patch
from PyQt5 import QtCore,QtWidgets as W
from labremote.ui.task_updates import subscribe
from labremote.ui.change_refresh import ChangeRefresh,watch_worker
from labremote.ui.result_loader import ResultLoader

APP=W.QApplication.instance() or W.QApplication([])


def pump():
    for _ in range(4):APP.processEvents()


class Worker(QtCore.QObject):
    task_progress=QtCore.pyqtSignal(str,object)
    task_changed=QtCore.pyqtSignal(str,object)
    connected=QtCore.pyqtSignal(object)
    disconnected=QtCore.pyqtSignal(str)
    snapshot=QtCore.pyqtSignal(object,str)
    busy_changed=QtCore.pyqtSignal(bool)
    handle_changed=QtCore.pyqtSignal(object)
    def __init__(self,family='fpga'):
        super().__init__();self.family=family;self._execution_device=('offline',id(self))
        self._lock=threading.RLock();self.ps=object();self._snapshot=None
        watch_worker(self)


class DeliveryTests(unittest.TestCase):
    def widget(self,worker=None):
        widget=W.QWidget()
        if worker is not None:widget.worker=worker
        self.addCleanup(widget.deleteLater)
        return widget

    def tearDown(self):
        pump();QtCore.QCoreApplication.sendPostedEvents(None,QtCore.QEvent.DeferredDelete)

    def test_only_matching_experiment_and_chamber_receives_latest(self):
        worker=Worker();ea=self.widget(worker);ec=self.widget(worker);spam=self.widget(worker)
        seen=[Mock(),Mock(),Mock()]
        subscriptions=[subscribe(ea,worker,seen[0],'RABI',chamber='EA'),
                       subscribe(ec,worker,seen[1],'RABI',chamber='EC'),
                       subscribe(spam,worker,seen[2],'SPAM',chamber='EA')]
        self.assertEqual(worker.receivers(worker.task_progress),1)
        ec.show();spam.show();pump()
        for i in range(100):
            latest=dict(run_id='EA-1',chamber='EA',live={'revision':i})
            worker.task_progress.emit('RABI',latest)
        pump()
        for callback in seen:callback.assert_not_called()
        self.assertIs(subscriptions[0].pending[1],latest)
        self.assertIsNone(subscriptions[1].pending);self.assertIsNone(subscriptions[2].pending)
        ea.show();pump();seen[0].assert_called_once_with('RABI',latest)
        seen[0].reset_mock()
        for i in range(20):worker.task_progress.emit('RABI',dict(latest,points=i))
        pump();self.assertEqual(seen[0].call_count,1);self.assertEqual(seen[0].call_args.args[1]['points'],19)
        ea.hide();worker.task_progress.emit('RABI',dict(latest,status='failed',error='offline failure'))
        pump();self.assertEqual(seen[0].call_count,1)
        ea.show();pump();self.assertEqual(seen[0].call_args.args[1]['error'],'offline failure')

    def test_deltas_become_one_complete_scan_display_after_show(self):
        for label in ('MOTOR_SCAN','DECAY_SCAN'):
            worker=Worker();widget=self.widget(worker);seen=Mock();sub=subscribe(widget,worker,seen,label,scan=2)
            for i in range(5):
                point=[i,0,float(i)] if label=='MOTOR_SCAN' else dict(index=[0,0,i],histogram=[[i]*4],trials=10)
                worker.task_progress.emit(label,dict(run_id='a',scan=2,iz=0,point=point))
            worker.task_progress.emit(label,dict(run_id='a',scan=2,point=None,status='completed'))
            pump();seen.assert_not_called();widget.show();pump()
            self.assertEqual(len(seen.call_args.args[1]['_display_points']),5)
            self.assertEqual(seen.call_args.args[1]['status'],'completed')
            self.assertEqual(len(sub.points),5)
            widget.hide()
            worker.task_progress.emit(label,dict(run_id='b',scan=2,point=None,status='running'))
            widget.show();pump();self.assertEqual(len(seen.call_args.args[1]['_display_points']),0)

    def test_ion_samples_preserve_all_attempts_and_final_dac_annotations(self):
        worker=Worker();widget=self.widget(worker);seen=Mock();subscribe(widget,worker,seen,'ION_CHECK')
        samples=[dict(attempt=i,counts={'a':i,'b':0,'c':i},dac=[]) for i in range(3)]
        for sample in samples:worker.task_progress.emit('ION_CHECK',dict(run_id='ion',sample=sample))
        final=[dict(s,dac=['EA','EC']) for s in samples]
        worker.task_progress.emit('ION_CHECK',dict(run_id='ion',result={'samples':final}))
        widget.show();pump()
        self.assertEqual(seen.call_count,1);self.assertEqual(list(seen.call_args.args[1]['_display_samples']),final)
        self.assertEqual(samples[0]['dac'],[])

    def test_control_refresh_is_scoped_visible_and_not_result_driven(self):
        own,other,rf=Worker(),Worker(),Worker('sg384');panel=self.widget(own);seen=Mock()
        refresh=ChangeRefresh(panel,tasks=('RABI',),connections=('sg384',));refresh.timeout.connect(seen);refresh.start()
        panel.show();pump();seen.reset_mock()
        for _ in range(20):
            other.task_changed.emit('RABI',object());own.task_changed.emit('SPAM',object())
            own.task_progress.emit('RABI',{'chamber':'EA'});own.snapshot.emit({},'MONITOR')
        pump();seen.assert_not_called()
        own.task_changed.emit('RABI',object());pump();self.assertEqual(seen.call_count,1)
        rf.connected.emit({});pump();self.assertEqual(seen.call_count,2)
        panel.hide();seen.reset_mock();own.task_changed.emit('RABI',object());pump();seen.assert_not_called()
        panel.show();pump();seen.assert_called_once()
        seen.reset_mock();pump();seen.assert_not_called()

    def test_destroyed_views_unsubscribe(self):
        worker=Worker();widget=W.QWidget();seen=Mock();subscribe(widget,worker,seen,'RABI')
        refresh=ChangeRefresh(widget);refresh.start()
        widget.deleteLater();QtCore.QCoreApplication.sendPostedEvents(None,QtCore.QEvent.DeferredDelete)
        worker.task_progress.emit('RABI',dict(run_id='later'));worker.connected.emit({});pump()
        self.assertEqual(len(worker._task_updates.subscribers['RABI']),0);seen.assert_not_called()

    def test_async_archive_result_is_delivered_only_when_shown(self):
        widget=self.widget();loader=ResultLoader(widget);ready=Mock();failed=Mock()
        future=Future();loader.future=future;loader.ready=ready;loader.failed=failed
        future.set_result({'latest':1});loader.complete(future);ready.assert_not_called()
        widget.show();pump();ready.assert_called_once_with({'latest':1});failed.assert_not_called()

    def test_library_notifications_filter_before_qt_and_coalesce(self):
        from labremote.ui.library_updates import LibraryUpdates
        own,other=Worker(),Worker();pa=Mock();pb=Mock()
        own.snapshot.connect(pa);other.snapshot.connect(pb)
        state=SimpleNamespace(quality='valid',observed=12,last_valid=12,verification='observed',error=None)
        with patch('labremote.ui.library_updates.LIBRARY') as library:
            library.subscribe.return_value=lambda:None
            library.snapshot.return_value={(own._execution_device,'value'):state}
            a,b=LibraryUpdates(own),LibraryUpdates(other)
            for _ in range(100):
                a.receive((own._execution_device,'value'),state);b.receive((own._execution_device,'value'),state)
            pump();self.assertEqual(pa.call_count,1);pb.assert_not_called()
            self.assertEqual(library.snapshot.call_count,1);self.assertEqual(own._snapshot['value'],12)


from checks import test_continuous_characterization as continuous
from checks import test_measurement_aux as aux


class ExperimentTabTests(unittest.TestCase):
    setUp=continuous.EntryPointTests.setUp
    finish=continuous.EntryPointTests.finish

    def tab(self, factory, name):
        with patch('labremote.ui.mapping_persistence.destination',return_value=self.path/(name+'.json')):
            tab=factory()
        def close():
            tab.close();tab.deleteLater()
            QtCore.QCoreApplication.sendPostedEvents(None,QtCore.QEvent.DeferredDelete);pump()
        self.addCleanup(close)
        return tab

    def test_daily_tabs_keep_latest_and_do_not_render_unrelated_results(self):
        from labremote.experiments.characterization.rabi.tab import RabiTab
        from labremote.experiments.characterization.shared.pulse_tab import PulseExperimentTab
        from labremote.experiments.characterization.fluorescence.tab import FluorescenceTab
        factories=[('RABI',lambda:RabiTab(self.worker,'EA',lambda:{})),
                   ('SPAM',lambda:PulseExperimentTab(self.worker,'spam','EA',lambda:{})),
                   ('RAMSEY',lambda:PulseExperimentTab(self.worker,'ramsey','EA',lambda:{})),
                   ('FLUORESCENCE',lambda:FluorescenceTab(self.worker,'EA'))]
        for label,factory in factories:
            with self.subTest(label=label):
                tab=self.tab(factory,label)
                with patch.object(tab,'show_result') as render:
                    for i in range(10):
                        state=dict(run_id=label,chamber='EA',analysis={'latest':i},result={'latest':i},batches=i)
                        self.worker.task_progress.emit(label,state)
                    # A newer EC run must not erase the cached EA result.
                    getattr(self.worker,label.lower()+'_runner').state={'run_id':'EC-next'}
                    self.worker.task_progress.emit(label,dict(state,run_id='EC-next',chamber='EC',analysis={'latest':999}))
                    pump();render.assert_not_called()
                    tab.show();pump();render.assert_called_once_with({'latest':9},{'latest':9})
                    tab.hide();pump()

    def test_re_and_hom_do_not_submit_fits_while_hidden(self):
        from labremote.experiments.entanglement.tab import EntanglementTab
        from labremote.experiments.entanglement_no_mirror.tab import EntanglementNoMirrorTab
        from labremote.experiments.hom.tab import HOMTab
        for kind,cls in [('entanglement',EntanglementTab),('entanglement_no_mirror',EntanglementNoMirrorTab),('hom',HOMTab)]:
            with self.subTest(kind=kind):
                tab=self.tab(lambda:cls(self.worker),kind)
                runner=getattr(self.worker,kind+'_runner');runner.state={'run_id':kind};runner.settings={'settings':{}}
                with patch.object(tab,'render') as render:
                    for i in range(10):self.worker.task_progress.emit(kind.upper(),dict(run_id=kind,live={'batches':[{}]*i}))
                    pump();render.assert_not_called()
                    tab.show();pump();self.assertEqual(render.call_count,1)
                    self.assertEqual(len(render.call_args.args[0]['batches']),9)
                    tab.hide();pump()

    def test_ion_check_table_has_all_samples_after_hidden_run(self):
        from labremote.experiments.ion_check.tab import IonCheckTab
        tab=self.tab(lambda:IonCheckTab(self.worker),'ion')
        self.worker.ion_check_runner.state={'run_id':'ion'}
        c={'threshold_a':5,'threshold_b':5,'threshold_c':5}
        with patch.object(tab,'draw') as draw:
            for i in range(3):
                sample=dict(attempt=i+1,counts=dict(a=i,b=i,c=i),bright=dict(a=False,b=False,c=False),
                            decision='normal',measured_at='2026-12-12T12:00:00',dac=['EA'] if i else [])
                self.worker.task_progress.emit('ION_CHECK',dict(run_id='ion',settings=c,sample=sample))
            pump();draw.assert_not_called();self.assertEqual(tab.history.rowCount(),0)
            tab.show();pump();draw.assert_called_once();self.assertEqual(tab.history.rowCount(),3)
            self.assertEqual(tab.history.item(2,6).text(),'EA')


if __name__=='__main__':unittest.main()
