"""Numerical, acquisition, archive and UI checks without a connected FPGA."""
import csv
import json
import tempfile
import unittest
import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import numpy as np
from PyQt5 import QtCore, QtWidgets
from labremote.devices.fpga import mapping
from labremote.experiments.characterization.shared import config
from labremote.experiments.characterization.fluorescence import bands, timing
from labremote.experiments.characterization.fluorescence.model import analyze

APP=QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
PROFILE=mapping.Profile(mapping.default_document('fpga_local'))
PMT_A='signal:'+PROFILE.document()['pins']['ja_4']


def settings(**changes):
    return dict(dict(schema_version=1,chamber='EA',exposure_ms=.5,num_average=500,
                     num_repeat=2,timeout_s=60,roles={'PMT':PMT_A}),**changes)


def pump(predicate,timeout=5):
    deadline=time.monotonic()+timeout
    while not predicate():
        if time.monotonic()>deadline:raise AssertionError('Timed out waiting for mock acquisition')
        APP.processEvents();time.sleep(.01)
    APP.processEvents()


class FakeDevice:
    def __init__(self):
        self.rows=[];self.batch=0;self.hold=False;self.started=threading.Event();self.timing_word=5;self.tag=10
    def load_prog(self,address,code):
        if code[0]==6 and code[3]==1:self.timing_word=(code[4]*256+code[5]) or 5
        if code[0]==9:self.tag=code[4]*256+code[5]
    def auto_mode(self):pass
    def start_sequencer(self):
        self.batch+=1;self.rows=[[i,self.timing_word,i%5,self.tag] for i in range(500)];self.started.set()
    def sequencer_running_status(self):return 'running' if self.rows or self.hold else 'stopped'
    def fifo_data_length(self):return len(self.rows)
    def read_fifo_data(self,n):result=self.rows[:n];self.rows=self.rows[n:];return result
    def stop_sequencer(self):self.hold=False;self.rows=[]
    def close(self):pass


class SpectrumTests(unittest.TestCase):
    def test_known_tone_power_and_independent_batches(self):
        t=np.arange(2000)*.0005
        first=np.rint(100+10*np.sin(2*np.pi*60*t)).astype(int)
        second=np.rint(150+6*np.sin(2*np.pi*120*t)).astype(int)
        history=bands.BatchHistory(.5,bands.DEFAULT_BANDS[:2])
        history.complete(1,first,.5);history.complete(2,second,2.)
        data=history.snapshot(np.r_[first,second,[999,999]])
        np.testing.assert_allclose(data['batch_mean_count'],[100,150],atol=.05)
        self.assertAlmostEqual(data['batch_band_power'][0,0],50,delta=1)
        self.assertLess(data['batch_band_power'][1,0],.1)
        self.assertAlmostEqual(data['batch_band_power'][1,1],18,delta=.6)
        self.assertEqual(data['summary']['incomplete_samples'],2)
        np.testing.assert_array_equal(bands.selected_batch(data,0)['counts'],first)
        np.testing.assert_array_equal(bands.selected_batch(data,1)['counts'],second)

    def test_interpolated_boundaries_and_single_fft_bin_do_not_return_zero(self):
        f=np.array([0,20,40,60,80,100]);p=np.ones(6)*3
        self.assertAlmostEqual(bands.integrate_band(f,p,50,70),60)
        self.assertAlmostEqual(bands.integrate_band(f,p,51,69),54)
        with self.assertRaises(ValueError):bands.integrate_band(f,p,50,101)

    def test_psd_normalization_even_and_odd(self):
        for n in (499,500):
            x=np.random.default_rng(12).poisson(20,n);window=np.hanning(n)
            data=analyze(x,.01)
            expected=np.sum(((x-x.mean())*window)**2)/np.sum(window**2)
            self.assertAlmostEqual(np.sum(data['power'])*(100000/n),expected,places=10)
        zero=analyze(np.ones(500,dtype=int)*23,.01)
        self.assertEqual(bands.powers(zero,bands.DEFAULT_BANDS,.01)[0],0)

    def test_pickle_free_archive_and_csv_roundtrip(self):
        history=bands.BatchHistory(.01,bands.DEFAULT_BANDS)
        history.complete(1,np.arange(500)%5,.8)
        data=history.snapshot(np.arange(500)%5)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            path=Path(folder)/'analysis.npz'
            np.savez_compressed(path,**{k:v for k,v in data.items() if k!='summary'})
            with np.load(path,allow_pickle=False) as saved:loaded={key:saved[key] for key in saved.files}
            self.assertEqual(bands.archive_bands(loaded),bands.DEFAULT_BANDS)
            self.assertEqual(bands.selected_batch(loaded)['frequency_hz'][-1],50000)
            out=Path(folder)/'batch.csv';bands.export_csv(out,loaded)
            with out.open(encoding='utf-8-sig',newline='') as stream:rows=list(csv.reader(stream))
            self.assertEqual(len(rows),2);self.assertEqual(float(rows[1][3]),2)

    def test_settings_validate_ranges_and_fifo_limit_without_changing_legacy(self):
        with mapping.scope(PROFILE,'fluorescence'):
            legacy=settings();self.assertNotIn('sample_interval_us',config.validate_settings(legacy))
            c=settings(sample_interval_us=10,frequency_bands=bands.DEFAULT_BANDS)
            self.assertEqual(timing.interval_ms(config.validate_settings(c)),.01)
            for change in (dict(num_average=1025),dict(sample_interval_us=9),dict(sample_interval_us=10.005),
                           dict(frequency_bands=[dict(name='B',low_hz=49000,high_hz=50001,enabled=True)]),
                           dict(frequency_bands=[dict(name='B',low_hz=70,high_hz=50,enabled=True)])):
                with self.subTest(change=change),self.assertRaises(ValueError):config.validate_settings({**c,**change})


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        from labremote.devices.fpga.worker import FPGAWorker
        from labremote.devices.fpga.controller import Controller
        from labremote.devices.fpga.adapter import FPGAAdapter
        from labremote.runtime.parameters import DeviceProxy
        from labremote.api.devices import device_api
        self.folder=tempfile.TemporaryDirectory(dir=Path(__file__).parent);self.path=Path(self.folder.name)
        self.scope=mapping.scope(PROFILE,'fluorescence');self.scope.__enter__()
        self.record=patch('labremote.runtime.recording.RunRecord');self.record.start()
        self.w=FPGAWorker();self.w.profile=PROFILE;self.device=FakeDevice()
        controller=Controller();controller.device=self.device;controller._run=lambda *args:None
        raw=FPGAAdapter(controller);self.w.raw_device=self.w.cli=raw
        self.w._execution_device=('serial','fake','fpga_local')
        self.w.ps=DeviceProxy(raw,self.w._execution_device,'fpga');self.w.start()
        self.api=device_api(self.w);self.settings=settings()

    def tearDown(self):
        self.w.cancel_backgrounds();self.w.fluorescence_runner.join();self.w.shutdown()
        self.assertTrue(self.w.wait(8000));APP.processEvents()
        self.record.stop();self.folder.cleanup();self.scope.__exit__(None,None,None)

    def run_it(self):
        return self.api.run_fluorescence('EA',settings=self.settings,directory=self.path)

    def test_fixed_mode_saved_psds_and_per_batch_values(self):
        self.settings.update(sample_interval_us=10,frequency_bands=[dict(name='20k',low_hz=18000,high_hz=22000,enabled=True)])
        report=self.run_it().wait(15);self.w.fluorescence_runner.join()
        folder=Path(report['folder'])
        meta=json.loads((folder/'configuration.json').read_text())
        self.assertEqual(meta['timing']['period_clocks'],1000)
        self.assertEqual(meta['timing']['counter_gate_us'],9.94)
        with np.load(folder/'analysis.npz',allow_pickle=False) as data:
            np.testing.assert_allclose(data['batch_mean_count'],[2,2])
            self.assertEqual(data['batch_band_power'].shape,(2,1))
            self.assertEqual(float(data['sample_interval_ms']),.01)
        with (folder/'batch_results.csv').open(encoding='utf-8-sig') as stream:rows=list(csv.reader(stream))
        self.assertEqual(len(rows),3)
        with (folder/'batch_psd.csv').open() as stream:psd=list(csv.DictReader(stream))
        self.assertEqual(max(float(row['frequency_Hz']) for row in psd),50000)
        self.assertEqual({row['batch'] for row in psd},{'1','2'})

    def test_cancelled_incomplete_batch_is_not_a_power_observation(self):
        self.settings.update(sample_interval_us=10,frequency_bands=bands.DEFAULT_BANDS)
        start=self.device.start_sequencer
        def held():start();self.device.hold=True
        self.device.start_sequencer=held
        handle=self.run_it();self.assertTrue(self.device.started.wait(3))
        from labremote.runtime.errors import OperationCancelled
        pump(lambda:not self.device.rows);handle.request_cancel()
        with self.assertRaises(OperationCancelled):handle.wait(10)
        self.w.fluorescence_runner.join()
        result=self.w.fluorescence_runner.results['EA']
        self.assertEqual(result['data']['batch_band_power'].shape,(0,3))
        self.assertEqual(result['report']['summary']['incomplete_samples'],500)
        self.assertEqual(len(result['data']['counts']),500)

    def test_wrong_timing_marker_is_rejected(self):
        self.settings.update(sample_interval_us=10)
        original=self.device.start_sequencer
        def wrong():original();self.device.rows[0][1]=999
        self.device.start_sequencer=wrong
        with self.assertRaisesRegex(RuntimeError,'Unexpected'):self.run_it().wait(10)

    def test_ui_band_edit_selection_export_and_legacy_loading(self):
        from labremote.experiments.characterization.fluorescence.tab import FluorescenceTab
        with patch.object(config,'load_settings',return_value=self.settings):ui=FluorescenceTab(self.w,'EA')
        try:
            ui.resize(1450,1000);ui.show();APP.processEvents()
            self.assertEqual(ui.value()['sample_interval_us'],10)
            self.assertIn('200 Hz',ui.analysis_note.text())
            ui.band_editor.add_band(dict(name='20k',low_hz=18000,high_hz=22000,enabled=True))
            self.assertEqual(len(ui.value()['frequency_bands']),4)
            history=bands.BatchHistory(.01,ui.value()['frequency_bands'])
            history.complete(1,np.arange(500)%5,1);history.complete(2,np.arange(500)%5+10,2)
            data=history.snapshot(np.r_[np.arange(500)%5,np.arange(500)%5+10])
            report=dict(chamber='EA',status='completed',run_id='test',summary=data['summary'])
            ui.show_result(data,report)
            self.assertEqual(ui.batch_selector.value(),2);self.assertEqual(ui.batch_table.rowCount(),2)
            self.assertEqual(ui.figure.axes[1].get_xlim()[1],50000)
            ui.table_selected(0,0);self.assertFalse(ui.follow_latest.isChecked())
            self.assertIn('mean=2 ',ui.summary.text())
            ui.view_mode.setCurrentIndex(1);self.assertEqual(len(ui.figure.axes),1)
            ui.view_mode.setCurrentIndex(0);self.assertEqual(len(ui.figure.axes),4)
            target=self.path/'export.csv'
            with patch('PyQt5.QtWidgets.QFileDialog.getSaveFileName',return_value=(str(target),'')):ui.export_batches()
            self.assertTrue(target.exists())
            legacy=analyze(np.arange(500)%5,.5)
            ui.show_result(legacy,dict(report,summary=legacy['summary']))
            self.assertEqual(len(ui.figure.axes),3);self.assertFalse(ui.export_button.isEnabled())
            ui.populate(self.settings);self.assertNotIn('sample_interval_us',ui.value())
        finally:
            ui.timer.stop();ui.close();ui.deleteLater()
            QtCore.QCoreApplication.sendPostedEvents(None,QtCore.QEvent.DeferredDelete);APP.processEvents()


if __name__=='__main__':unittest.main()
