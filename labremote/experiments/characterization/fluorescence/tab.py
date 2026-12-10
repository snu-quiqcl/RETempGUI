from labremote.ui.responsive import FlowLayout
from labremote.ui.pin_selector import PinSelector
from labremote.devices.fpga.mapping import settings_path
from labremote.devices.fpga.mapping import bound_methods
"""Daily experiment views share the existing FPGA worker and workflow API."""
from pathlib import Path
from labremote.data_paths import characterization_directory
import numpy as np
from PyQt5 import QtCore, QtWidgets
from labremote.api.devices import device_api
from labremote.experiments.characterization.shared import config
from labremote.experiments.characterization.fluorescence.model import draw,count_histogram,all_counts_histogram
from .bands import DEFAULT_BANDS, archive_bands, selected_batch, export_csv
from .widgets import BandEditor


@bound_methods('fluorescence', editor=True)
class FluorescenceTab(QtWidgets.QWidget):
    def __init__(self,worker,chamber,parent=None):
        super().__init__(parent);self.worker=worker;self.chamber=chamber;self.api=device_api(worker);self.fields={};self.run_id=None;self.rendered_id=None
        self.result_data=None;self.result_report=None;self._display_run_id=None
        root=QtWidgets.QVBoxLayout(self)
        split=QtWidgets.QSplitter(QtCore.Qt.Horizontal);split.setChildrenCollapsible(False);root.addWidget(split,1)
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);scroll.setMinimumWidth(330);split.addWidget(scroll)
        self.settings_panel=QtWidgets.QWidget();scroll.setWidget(self.settings_panel);left=QtWidgets.QVBoxLayout(self.settings_panel)
        from labremote.ui.experiment_mapping import MappingEditor
        self.mapping=MappingEditor(worker,'fluorescence',dict(roles={}),parent=self);left.addWidget(self.mapping)
        self.roles={'PMT':self.mapping.choices[('roles','PMT')]}
        self.mapping_label=QtWidgets.QLabel();self.mapping_label.setWordWrap(True);left.addWidget(self.mapping_label)
        parameters=QtWidgets.QGroupBox('변수 설정');left.addWidget(parameters)
        row=QtWidgets.QFormLayout(parameters);row.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
        for key,title,lo,hi in (('exposure_ms','Exposure (ms)',.1,6000),('num_average','Samples / batch',1,65535),('num_repeat','Batches',1,65535),('timeout_s','Timeout / batch (s)',.1,3600)):
            field=QtWidgets.QDoubleSpinBox() if key in ('exposure_ms','timeout_s') else QtWidgets.QSpinBox()
            if isinstance(field,QtWidgets.QDoubleSpinBox):field.setDecimals(1);field.setSingleStep(.1)
            field.setRange(lo,hi);self.fields[key]=field;row.addRow(title,field)
        self.fixed_mode=QtWidgets.QCheckBox('Fixed sample interval (µs)')
        self.sample_interval=QtWidgets.QDoubleSpinBox();self.sample_interval.setDecimals(2)
        self.sample_interval.setRange(10,655.35);self.sample_interval.setValue(10)
        self.sample_interval.setToolTip('Full sample period, including counter/FIFO/branch instructions. 10 µs → Nyquist 50 kHz.')
        row.addRow(self.fixed_mode,self.sample_interval)
        self.band_editor=BandEditor();left.addWidget(self.band_editor)
        self.analysis_note=QtWidgets.QLabel();self.analysis_note.setWordWrap(True);left.addWidget(self.analysis_note)
        self.fixed_mode.toggled.connect(self.update_analysis_note)
        self.sample_interval.valueChanged.connect(self.update_analysis_note)
        for key in ('exposure_ms','num_average','num_repeat'):self.fields[key].valueChanged.connect(self.update_analysis_note)
        self.band_editor.changed.connect(self.update_analysis_note)
        row=FlowLayout();left.addLayout(row);self.config_buttons=[]
        for title,callback in (('변수 불러오기',self.load),('변수 저장',self.save),('다른 이름으로 저장',self.save_as)):
            button=QtWidgets.QPushButton(title);row.addWidget(button);button.clicked.connect(callback);self.config_buttons.append(button)
        left.addStretch()
        result=QtWidgets.QWidget();right=QtWidgets.QVBoxLayout(result);split.addWidget(result)
        split.setStretchFactor(0,0);split.setStretchFactor(1,1);split.setSizes([390,850])
        right.addWidget(QtWidgets.QLabel(chamber+' Fluorescence · 실험 결과'))
        row=FlowLayout();right.addLayout(row)
        self.start_button=QtWidgets.QPushButton('Run '+chamber+' Fluorescence');self.stop_button=QtWidgets.QPushButton('Stop / save partial')
        row.addWidget(self.start_button);row.addWidget(self.stop_button);self.start_button.clicked.connect(self.start);self.stop_button.clicked.connect(self.api.stop_fluorescence)
        self.directory=QtWidgets.QLineEdit(str(characterization_directory(None, chamber, 'fluorescence')));right.addWidget(self.directory)
        row=FlowLayout();right.addLayout(row)
        folder=QtWidgets.QPushButton('결과 저장 폴더');folder.clicked.connect(self.choose_folder);row.addWidget(folder)
        load_result=QtWidgets.QPushButton('이전 결과 열기');load_result.clicked.connect(self.load_result);row.addWidget(load_result)
        self.status=QtWidgets.QLabel('대기 중');self.status.setWordWrap(True);right.addWidget(self.status)
        self.summary=QtWidgets.QLabel();self.summary.setWordWrap(True);right.addWidget(self.summary)
        batch_row=QtWidgets.QHBoxLayout();right.addLayout(batch_row)
        batch_row.addWidget(QtWidgets.QLabel('Selected batch'))
        self.batch_selector=QtWidgets.QSpinBox();self.batch_selector.setRange(1,1);self.batch_selector.setEnabled(False)
        batch_row.addWidget(self.batch_selector)
        self.follow_latest=QtWidgets.QCheckBox('Follow latest');self.follow_latest.setChecked(True);batch_row.addWidget(self.follow_latest)
        self.view_mode=QtWidgets.QComboBox();self.view_mode.addItems(['Band power + 전체 Histogram','선택 배치 Histogram / Poisson','전체 Histogram / Poisson']);batch_row.addWidget(self.view_mode)
        self.view_mode.setToolTip('전체 히스토그램은 이 실행에서 수집한 모든 유효 카운트를 합산합니다. 배치 선택과 무관합니다.')
        batch_row.addStretch()
        self.export_button=QtWidgets.QPushButton('Export batch CSV');self.export_button.setEnabled(False);batch_row.addWidget(self.export_button)
        self.export_button.clicked.connect(self.export_batches)
        self.batch_selector.valueChanged.connect(self.batch_changed)
        self.follow_latest.toggled.connect(self.follow_changed)
        self.view_mode.currentIndexChanged.connect(self.render_selected)
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        self.figure=Figure(figsize=(10,7));self.canvas=FigureCanvasQTAgg(self.figure);right.addWidget(self.canvas,1)
        from matplotlib.backends.backend_qt5agg import NavigationToolbar2QT
        right.addWidget(NavigationToolbar2QT(self.canvas,self))
        self.batch_table=QtWidgets.QTableWidget(0,0);self.batch_table.setMaximumHeight(190)
        self.batch_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.batch_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.batch_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.batch_table.cellClicked.connect(self.table_selected);right.addWidget(self.batch_table)
        note=QtWidgets.QLabel('PSD: 배치별 평균 제거 + Hann · 적분값 counts² · 완료된 배치만 분석 · 배치 간 공백 제외\n전체 히스토그램: 이 실행의 모든 유효 샘플 합산 · 중단된 배치의 수집값도 포함')
        note.setWordWrap(True);right.addWidget(note)
        from labremote.ui.experiment_sidebar import install_settings_toggle
        self.settings_toggle=install_settings_toggle(split,scroll)
        self.settings_toggle.expanded_width=440
        self.settings_toggle.setChecked(True)
        self.config_valid=False
        try:self.populate(config.load_settings(chamber),default_fixed=True);self.config_valid=True
        except Exception as exc:self.status.setText(str(exc))
        worker.task_progress.connect(self.progress)
        self.timer=QtCore.QTimer(self);self.timer.setInterval(300);self.timer.timeout.connect(self.controls);self.timer.start();self.controls()

    def populate(self,value,default_fixed=False):
        for key,field in self.fields.items():field.setValue(value[key])
        self.fixed_mode.setChecked('sample_interval_us' in value or default_fixed)
        self.sample_interval.setValue(value.get('sample_interval_us',10))
        bands=value.get('frequency_bands')
        if bands is None:
            from copy import deepcopy
            bands=deepcopy(DEFAULT_BANDS)
            nyquist=500000/self.sample_interval.value() if self.fixed_mode.isChecked() else 500/value['exposure_ms']
            for band in bands:band['enabled']=band['high_hz']<=nyquist
        self.band_editor.populate(bands)
        route=value.get('roles') or config.load_roles()['routes'][self.chamber]
        self.mapping.set_settings(dict(value,roles=route))
        self.update_analysis_note()

    def value(self):
        value=dict(schema_version=1,chamber=self.chamber,frequency_bands=self.band_editor.value(),**{key:field.value() for key,field in self.fields.items()})
        if self.fixed_mode.isChecked():value['sample_interval_us']=self.sample_interval.value()
        return config.validate_settings(self.mapping.apply(value))

    def update_analysis_note(self,*args):
        fixed=self.fixed_mode.isChecked()
        active=self.worker.fluorescence_runner.running()
        self.fields['exposure_ms'].setEnabled(not fixed and not active)
        self.sample_interval.setEnabled(fixed and not active)
        dt_us=self.sample_interval.value() if fixed else self.fields['exposure_ms'].value()*1000
        n=self.fields['num_average'].value();df=1e6/dt_us/n;nyquist=500000/dt_us
        text=f"Sample interval: {dt_us:g} µs · Nyquist: {nyquist:g} Hz\nBatch: {n*dt_us/1000:g} ms · FFT spacing: {df:g} Hz"
        if fixed:text+='\nFixed mode: 최대 1024 samples/batch · gate = interval − 0.06 µs'
        else:text+='\nLegacy exposure: 명목상 노출 간격 사용'
        narrow=[b['name'] for b in self.band_editor.value() if b['enabled'] and b['high_hz']-b['low_hz']<2*df]
        if narrow:text+='\n분해능 주의: '+', '.join(narrow)+' 구간 폭이 FFT 간격의 2배보다 좁습니다.'
        try:self.value()
        except ValueError as exc:text+='\n설정 확인: '+str(exc)
        self.analysis_note.setText(text)

    def load(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Load fluorescence settings',str(config.ROOT),'JSON (*.json)')
        if path:
            try:self.populate(config.load_settings(self.chamber,path));self.config_valid=True;self.status.setText('불러옴: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def save(self):
        try:
            path=settings_path(config.ROOT/f'fluorescence_{self.chamber}.json');config.save(path,self.value());self.config_valid=True;self.status.setText('저장됨: '+str(path))
        except Exception as exc:self.status.setText(str(exc))

    def save_as(self):
        path,_=QtWidgets.QFileDialog.getSaveFileName(self,'Save fluorescence settings',str(settings_path(config.ROOT/f'fluorescence_{self.chamber}.json')),'JSON (*.json)')
        if path:
            try:config.save(path,self.value());self.status.setText('저장됨: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def choose_folder(self):
        path=QtWidgets.QFileDialog.getExistingDirectory(self,'Result folder',self.directory.text())
        if path:self.directory.setText(path)

    def start(self):
        try:
            if not self.directory.text().strip():raise ValueError('결과 저장 폴더를 지정하세요.')
            handle=self.api.run_fluorescence(self.chamber,settings=self.value(),directory=self.directory.text())
            self.run_id=handle.request_id;self.rendered_id=None;self.result_data=None;self.result_report=None;self._display_run_id=None
            self.batch_table.setRowCount(0);self.export_button.setEnabled(False);self.batch_selector.setEnabled(False)
            self.figure.clear();self.canvas.draw_idle();self.summary.setText('수집 중 · 완료된 배치의 PSD 적분값과 평균 count를 갱신합니다.');self.status.setText('Starting · '+self.run_id)
            if handle.done.is_set() and handle.error:self.status.setText(str(handle.error))
        except Exception as exc:self.status.setText(str(exc))
        self.controls()

    def controls(self):
        for box in self.roles.values():box.refresh()
        runner=self.worker.fluorescence_runner;active=runner.running()
        ready=self.worker.ps is not None and not self.worker.connection_error and not self.worker._closing
        self.start_button.setEnabled(self.config_valid and ready and not active and not self.worker.has_requests() and not self.worker.waveform_runner.running() and not any(t.running() for t in self.worker._background_tasks))
        self.stop_button.setEnabled(active and runner.settings['settings']['chamber']==self.chamber)
        for field in (*self.fields.values(),*self.roles.values(),*self.config_buttons):field.setEnabled(not active)
        self.fixed_mode.setEnabled(not active);self.band_editor.setEnabled(not active)
        self.sample_interval.setEnabled(not active and self.fixed_mode.isChecked())
        self.fields['exposure_ms'].setEnabled(not active and not self.fixed_mode.isChecked())
        try:
            route={r:b.currentText() for r,b in self.roles.items()}
            self.mapping_label.setText(f"{self.chamber} Fluorescence · PMT={route['PMT']} · 선택한 입력 핀으로 계수합니다.")
        except Exception as exc:self.mapping_label.setText(str(exc));self.start_button.setEnabled(False)

    def progress(self,label,state):
        if label!='FLUORESCENCE' or state.get('chamber')!=self.chamber:return
        if state.get('run_id')!=self.worker.fluorescence_runner.state.get('run_id'):return
        if self.run_id!=state['run_id']:
            self.rendered_id=None;self.result_data=None;self.result_report=None;self._display_run_id=None
            self.batch_table.setRowCount(0);self.batch_selector.setEnabled(False);self.export_button.setEnabled(False)
            self.figure.clear();self.canvas.draw_idle();self.summary.setText('새 실행 · 수집 중')
        self.run_id=state['run_id']
        self.status.setText(f"{state.get('phase','')} · {state.get('samples',0)}/{state.get('total','?')} samples · {state.get('folder','')}"+(' · '+state['error'] if state.get('error') else ''))
        revision=(self.run_id,state.get('batches',0),state.get('phase'))
        if state.get('analysis') is not None and self.rendered_id!=revision:
            self.show_result(state['analysis'],state['result']);self.rendered_id=revision

    def show_result(self,data,report):
        # Old batch archives have raw counts but no cached cumulative distribution.
        if not all(key in data for key in ('histogram_x','histogram','poisson')):
            distribution=count_histogram(data['counts'])
            data=dict(data,**{key:distribution[key] for key in ('histogram_x','histogram','poisson')})
        new_run=self._display_run_id!=report.get('run_id')
        self._display_run_id=report.get('run_id');self.result_data=data;self.result_report=report
        if 'batch_numbers' not in data:
            self.batch_table.setRowCount(0);self.export_button.setEnabled(False);self.batch_selector.setEnabled(False)
            self.render_selected()
            return
        count=len(data['batch_numbers'])
        with QtCore.QSignalBlocker(self.batch_selector):
            self.batch_selector.setRange(1,max(1,count))
            if self.follow_latest.isChecked() or new_run:self.batch_selector.setValue(max(1,count))
        self.batch_selector.setEnabled(bool(count));self.export_button.setEnabled(bool(count))
        bands=archive_bands(data);enabled=[i for i,b in enumerate(bands) if b['enabled']]
        self.batch_table.setColumnCount(3+len(enabled));self.batch_table.setRowCount(count)
        self.batch_table.setHorizontalHeaderLabels(['Batch','Completed (s)','Mean count']+[
            f"{bands[i]['name']} {bands[i]['low_hz']:g}–{bands[i]['high_hz']:g} Hz\n(counts²)" for i in enabled])
        for row,number in enumerate(data['batch_numbers']):
            values=[str(number),f"{data['batch_elapsed_s'][row]:.3f}",f"{data['batch_mean_count'][row]:.6g}"]+[
                f"{data['batch_band_power'][row,i]:.6g}" for i in enabled]
            for column,value in enumerate(values):self.batch_table.setItem(row,column,QtWidgets.QTableWidgetItem(value))
        self.render_selected()
        if self.follow_latest.isChecked():self.batch_table.scrollToBottom()

    def render_selected(self,*args):
        data=self.result_data;report=self.result_report
        if data is None:return
        all_counts=self.view_mode.currentIndex()==2
        if 'batch_numbers' not in data:
            draw(self.figure,data,histogram='all' if all_counts else False);self.canvas.draw_idle()
            s=all_counts_histogram(data)['summary']
            self.summary.setText(f"{report['chamber']} · {report['status']} · Legacy cumulative result · N={s['samples']} · mean={s['mean_count']:.5g}")
            return
        index=self.batch_selector.value()-1
        draw(self.figure,data,index,'all' if all_counts else self.view_mode.currentIndex()==1);self.canvas.draw_idle()
        current=None if all_counts else selected_batch(data,index);summary=report['summary']
        text=f"{report['chamber']} · {report['status']} · {len(data['batch_numbers'])} completed batches"
        if all_counts:
            s=all_counts_histogram(data)['summary']
            text+=f" · All counts · N={s['samples']:,}"
            if s['samples']:text+=f" · mean={s['mean_count']:.6g} · std={s['std_count']:.6g} counts/sample"
        if current is not None:
            text+=f" · Batch {data['batch_numbers'][index]} · N={len(current['counts'])} · mean={current['summary']['mean_count']:.6g} counts/sample"
            self.batch_table.selectRow(index)
        partial=summary.get('incomplete_samples',0)
        if partial:text+=f' · incomplete {partial} samples (전체 Histogram 포함 / PSD 제외)'
        self.summary.setText(text)

    def follow_changed(self,checked):
        if checked and self.result_data is not None and len(self.result_data.get('batch_numbers',[])):
            self.batch_selector.setValue(len(self.result_data['batch_numbers']))

    def batch_changed(self,number):
        if self.result_data is not None and number<len(self.result_data.get('batch_numbers',[])):
            self.follow_latest.setChecked(False)
        self.render_selected()

    def table_selected(self,row,column):
        self.follow_latest.setChecked(False);self.batch_selector.setValue(row+1)

    def export_batches(self):
        if self.result_data is None or 'batch_numbers' not in self.result_data:return
        path,_=QtWidgets.QFileDialog.getSaveFileName(self,'Export batch results',str(Path(self.directory.text())/'batch_results.csv'),'CSV (*.csv)')
        if path:
            try:export_csv(path,self.result_data);self.status.setText('저장됨: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def load_result(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Open fluorescence result',self.directory.text(),'Result (result.json)')
        if path:
            try:
                report=config.read(path)
                if report['chamber']!=self.chamber:raise ValueError('Result chamber differs from this tab')
                with np.load(Path(path).parent/'analysis.npz',allow_pickle=False) as archive:data={key:archive[key] for key in archive.files}
                data['summary']=report['summary'];self.show_result(data,report);self.status.setText(str(path))
            except Exception as exc:self.status.setText(str(exc))

