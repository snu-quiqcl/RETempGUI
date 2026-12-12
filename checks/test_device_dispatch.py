"""Offline FIFO, request ownership, cancellation, and UI notification contracts."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import threading
import time
import unittest
from unittest.mock import Mock,patch
from PyQt5 import QtWidgets,QtCore
from labremote.api.devices import DeviceAPI
from labremote.runtime.device_worker import DeviceWorker
from labremote.runtime.monitor import ParameterMonitor
from labremote.runtime.workflow_runner import WorkflowTask
from labremote.runtime.errors import OperationCancelled,AcquisitionTimeout
from labremote.ui.change_refresh import ChangeRefresh

APP=QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class Worker(DeviceWorker):
    family='motors'
    def make_monitor(self):return ParameterMonitor(self,())


class Task(WorkflowTask):
    def __init__(self,worker):super().__init__(worker,'DISPATCH_TEST')
    def start(self,settings,gate=None,entered=None,parent=None):
        def execute():
            def request(worker):
                if entered is not None:entered.set()
                if gate is not None:gate.wait(5)
                return dict(self.settings)
            return self.call(DeviceAPI(self.worker,group=self.group)._submit('TEST',request))
        return self.launch(execute,(self.worker,),settings,parent)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.workers=[];self.gates=[]
        self.records=patch('labremote.runtime.recording.RunRecord')
        self.records.start();self.addCleanup(self.records.stop)

    def worker(self,name):
        w=Worker();w.name=name;w.ps=w.raw_device=Mock()
        w._execution_device=('test',1234,name);w.start();self.workers.append(w);return w

    def tearDown(self):
        for gate in self.gates:gate.set()
        for w in self.workers:w.shutdown()
        for w in self.workers:self.assertTrue(w.wait(5000))
        from labremote.runtime.ownership import DEFAULT_MANAGER
        for w in self.workers:DEFAULT_MANAGER.recovered(w._execution_device)
        APP.processEvents()

    def gate(self):
        gate=threading.Event();self.gates.append(gate);return gate

    def test_same_device_fifo_other_device_independent_and_wait_not_running(self):
        w=self.worker('one');other=self.worker('two');order=[]
        started=self.gate();release=self.gate()
        def first(_):
            started.set();release.wait(5);order.append(1)
        a=DeviceAPI(w)._submit('FIRST',first)
        self.assertTrue(started.wait(2))
        b=DeviceAPI(w)._submit('SECOND',lambda _:order.append(2))
        DeviceAPI(other)._submit('OTHER',lambda _:order.append('other')).wait(2)
        self.assertEqual(order,['other']);self.assertEqual(b.status,'queued');self.assertEqual(b.started_at,0)
        release.set();a.wait(2);b.wait(2)
        self.assertEqual(order,['other',1,2]);self.assertGreaterEqual(b.started_at,a.finished_at)

    def test_shared_physical_identity_uses_submission_order(self):
        w=self.worker('shared');alias=self.worker('shared');order=[]
        entered=self.gate();release=self.gate()
        a=DeviceAPI(w)._submit('FIRST',lambda _:(entered.set(),release.wait(5),order.append(1)))
        self.assertTrue(entered.wait(2))
        b=DeviceAPI(w)._submit('SECOND',lambda _:order.append(2))
        c=DeviceAPI(alias)._submit('THIRD',lambda _:order.append(3))
        time.sleep(.03);self.assertFalse(c.done.is_set())
        release.set();a.wait(2);b.wait(2);c.wait(2)
        self.assertEqual(order,[1,2,3])

    def test_same_experiment_runs_keep_settings_and_cancellation_separate(self):
        w=self.worker('task');runner=Task(w);a_api=DeviceAPI(w);b_api=DeviceAPI(w)
        entered=self.gate();release=self.gate()
        settings={'value':1}
        a=a_api._start_task(runner,settings,release,entered)
        self.assertTrue(entered.wait(2));settings['value']=100
        b=b_api._start_task(runner,{'value':2})
        self.assertIsNot(a.execution,b.execution)
        a_api._stop_task(runner);release.set()
        with self.assertRaises(OperationCancelled):a.wait(2)
        self.assertEqual(b.wait(2),{'value':2})
        self.assertEqual(a.execution.settings,{'value':1})

    def test_rejected_start_keeps_previous_execution(self):
        w=self.worker('start');runner=Task(w)
        h=runner.start({'value':1});h.wait(2)
        with self.assertRaises(TypeError):runner.start()
        self.assertIs(runner.handle,h)

    def test_cancelled_pending_request_does_not_execute_or_cancel_next(self):
        w=self.worker('cancel');entered=self.gate();release=self.gate();called=[]
        a=DeviceAPI(w)._submit('ACTIVE',lambda _:(entered.set(),release.wait(5)))
        self.assertTrue(entered.wait(2))
        b=DeviceAPI(w)._submit('CANCEL',lambda _:called.append('wrong'))
        c=DeviceAPI(w)._submit('NEXT',lambda _:called.append('next'))
        b.request_cancel();release.set();a.wait(2)
        with self.assertRaises(OperationCancelled):b.wait(2)
        c.wait(2);self.assertEqual(called,['next'])

    def test_device_stop_cancels_active_and_pending(self):
        w=self.worker('stop');entered=self.gate();release=self.gate();called=[]
        a=DeviceAPI(w)._submit('ACTIVE',lambda _:(entered.set(),release.wait(5)))
        self.assertTrue(entered.wait(2))
        b=DeviceAPI(w)._submit('PENDING',lambda _:called.append(1))
        DeviceAPI(w).cancel();release.set()
        for h in (a,b):
            with self.assertRaises(OperationCancelled):h.wait(2)
        self.assertEqual(called,[])
        DeviceAPI(w)._submit('AFTER_STOP',lambda _:called.append(2)).wait(2)
        self.assertEqual(called,[2])

    def test_clean_acquisition_timeout_allows_next_but_connection_fault_blocks(self):
        w=self.worker('fault');called=[]
        def clean(_):raise AcquisitionTimeout('measurement stopped and cleaned')
        a=DeviceAPI(w)._submit('CLEAN_TIMEOUT',clean)
        with self.assertRaises(AcquisitionTimeout):a.wait(2)
        DeviceAPI(w)._submit('NEXT',lambda _:called.append(1)).wait(2)
        def fault(_):raise ConnectionError('cleanup unconfirmed')
        b=DeviceAPI(w)._submit('FAULT',fault)
        c=DeviceAPI(w)._submit('BLOCKED',lambda _:called.append(2))
        for h in (b,c):
            with self.assertRaises(ConnectionError):h.wait(2)
        self.assertEqual(called,[1]);self.assertTrue(w.connection_error)

    def test_ui_refresh_is_event_driven_and_coalesced(self):
        w=self.worker('ui');panel=QtWidgets.QWidget();panel.worker=w
        refresh=ChangeRefresh(panel);paint=Mock();refresh.timeout.connect(paint)
        panel.show();refresh.start();APP.processEvents();paint.reset_mock()
        until=time.monotonic()+.08
        while time.monotonic()<until:APP.processEvents()
        paint.assert_not_called()
        for _ in range(10):w.busy_changed.emit(True)
        APP.processEvents()
        self.assertEqual(paint.call_count,1)
        refresh.stop();panel.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None,QtCore.QEvent.DeferredDelete)

    def test_transport_fault_also_blocks_an_alias_of_the_same_device(self):
        w=self.worker('shared_fault');alias=self.worker('shared_fault')
        entered=self.gate();release=self.gate();called=[]
        def fault(_):
            entered.set();release.wait(5);raise TimeoutError('RPC reply missing')
        a=DeviceAPI(w)._submit('FAULT',fault);self.assertTrue(entered.wait(2))
        b=DeviceAPI(alias)._submit('BLOCKED',lambda _:called.append(1))
        release.set()
        with self.assertRaises(TimeoutError):a.wait(2)
        with self.assertRaises(ConnectionError):b.wait(2)
        self.assertEqual(called,[])

    def test_result_loader_delivers_on_completion_without_a_polling_timer(self):
        from labremote.ui.result_loader import ResultLoader
        panel=QtWidgets.QWidget();panel.show();loader=ResultLoader(panel);ready=Mock();failed=Mock()
        gate=self.gate()
        loader.start(lambda:(gate.wait(2),'old')[1],ready,failed)
        loader.start(lambda:'new',ready,failed)
        gate.set();deadline=time.monotonic()+2
        while not ready.called and time.monotonic()<deadline:APP.processEvents();time.sleep(.001)
        ready.assert_called_once_with('new');failed.assert_not_called()
        self.assertFalse(loader.findChildren(QtCore.QTimer))
        loader.cancel();panel.deleteLater();APP.processEvents()

    def test_failed_restoration_blocks_the_next_request(self):
        from labremote.runtime.jobs import WorkflowGroup
        w=self.worker('restore');group=WorkflowGroup();group.critical_cleanup=True
        entered=self.gate();release=self.gate();called=[]
        def restore(_):
            entered.set();release.wait(5);raise ValueError('Voltage readback mismatch')
        failed=DeviceAPI(w,group=group)._submit('RESTORE',restore)
        self.assertTrue(entered.wait(2))
        pending=DeviceAPI(w)._submit('NEXT',lambda _:called.append(1));release.set()
        for handle in (failed,pending):
            with self.assertRaises(ConnectionError):handle.wait(2)
        self.assertEqual(called,[])

    def test_monitor_registration_survives_fresh_cache_and_runs_off_gui_thread(self):
        from labremote.runtime.auto_monitor import AutoMonitor
        w=self.worker('monitor');seen=threading.Event();threads=[]
        w.monitor.scan=Mock(side_effect=lambda **kwargs:(threads.append(threading.current_thread()),seen.set(),[])[-1])
        monitor=AutoMonitor();monitor.request(w)
        self.assertTrue(seen.wait(2))
        self.assertIsNot(threads[0],threading.current_thread())
        with monitor.lock:self.assertIn(w,monitor.pending)
        with monitor.lock:monitor.pending.clear()
        monitor.wake.set()

    def test_input_autosave_follows_edits_and_is_idle_without_changes(self):
        import tempfile,json
        from pathlib import Path
        from labremote.ui.input_state import InputState
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            root=QtWidgets.QWidget();root.number=QtWidgets.QSpinBox(root);root.number.setRange(0,999)
            state=InputState(root,path=Path(folder)/'input.json',defaults_path=Path(folder)/'defaults.json')
            state.restore()
            self.assertTrue(state.autosave.isSingleShot());self.assertFalse(state.autosave.isActive())
            state.autosave.setInterval(0);root.number.setValue(123)
            APP.processEvents()
            saved=json.loads((Path(folder)/'input.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['inputs']['main/number'],{'kind':'number','value':123})
            self.assertFalse(state.autosave.isActive())
            state.stop();root.deleteLater();APP.processEvents()

    def test_queue_monitor_refreshes_on_file_change_without_idle_polling(self):
        import tempfile
        from pathlib import Path
        from labremote.ui.queue_group_monitor import GroupDashboard
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            path=Path(folder)/'result.json';path.write_text('{}',encoding='utf-8')
            panel=GroupDashboard();panel.state={'status':'running'};panel.launch=Mock()
            panel.watcher.addPath(str(path));panel.timer.setInterval(0);panel.show();APP.processEvents()
            self.assertFalse(panel.timer.isActive())
            path.write_text('{"changed":true}',encoding='utf-8')
            deadline=time.monotonic()+2
            while not panel.launch.called and time.monotonic()<deadline:APP.processEvents();time.sleep(.005)
            panel.launch.assert_called_once()
            self.assertFalse(panel.timer.isActive())
            panel.shutdown();panel.close();panel.deleteLater();APP.processEvents()


if __name__=='__main__':unittest.main()
