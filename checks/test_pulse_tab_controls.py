"""Daily pulse tabs must coexist with chamber-free Queue SPAM runs."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import unittest
from unittest.mock import patch
from PyQt5 import QtCore,QtWidgets
from labremote.devices.fpga import mapping
from labremote.devices.fpga.worker import FPGAWorker
from labremote.experiments.characterization.shared import pulse_model as model
from labremote.experiments.characterization.shared.pulse_tab import PulseExperimentTab
from labremote.runtime.jobs import ExecutionHandle

APP=QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class PulseControlsTests(unittest.TestCase):
    def setUp(self):
        profile=mapping.Profile(mapping.default_document('pulse_ui_test'))
        with patch.object(mapping,'load_profile',return_value=profile):self.worker=FPGAWorker('pulse_ui_test')
        self.tabs=[]

    def tearDown(self):
        for tab in self.tabs:
            tab.timer.stop();tab.close();tab.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None,QtCore.QEvent.DeferredDelete);APP.processEvents()

    def tab(self,kind,chamber):
        with patch.object(model,'load',return_value=model.defaults(kind,chamber)):
            tab=PulseExperimentTab(self.worker,kind,chamber,{})
        tab.timer.stop();self.tabs.append(tab);return tab

    def test_queue_spam_without_chamber_updates_both_daily_tabs(self):
        tabs=[self.tab('spam',ch) for ch in ('EA','EC')]
        runner=self.worker.spam_runner
        self.worker.ps=object()
        settings=model.defaults('spam','EA');settings.pop('chamber')
        runner.settings={'settings':settings};self.worker._background_tasks.add(runner)
        with patch.object(runner,'running',return_value=True):
            for tab in tabs:
                for _ in range(3):tab.controls()
                self.assertFalse(tab.stop_button.isEnabled())
                self.assertTrue(tab.start_button.isEnabled())
                self.assertTrue(tab.mapping.isEnabled())
                self.assertTrue(tab.fields['N_average'].isEnabled())

    def test_chamber_scoped_runs_keep_stop_on_the_matching_tab(self):
        for kind in ('spam','ramsey','initialization','spin_echo'):
            tabs=[self.tab(kind,ch) for ch in ('EA','EC')];runner=getattr(self.worker,kind+'_runner')
            with patch.object(runner,'running',return_value=True):
                for chamber in ('EA','EC'):
                    runner.settings={'settings':model.defaults(kind,chamber)}
                    for tab in tabs:
                        tab.api._task_handles[runner]=[ExecutionHandle(kind,None)] if tab.chamber==chamber else []
                        tab.controls();self.assertEqual(tab.stop_button.isEnabled(),tab.chamber==chamber)
            for tab in tabs:
                tab.api._task_handles.clear()
                tab.controls();self.assertFalse(tab.stop_button.isEnabled());self.assertTrue(tab.mapping.isEnabled())


if __name__=='__main__':unittest.main()
