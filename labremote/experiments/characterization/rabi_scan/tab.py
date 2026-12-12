from labremote.ui.task_updates import subscribe as subscribe_results
"""Rabi frequency scan UI; plot only on relevant changes while visible."""
from pathlib import Path
from PyQt5 import QtCore, QtWidgets as W
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from labremote.api.devices import device_api
from labremote.devices.fpga.mapping import bound_methods, settings_path
from labremote.experiments.characterization.shared import config
from labremote.data_paths import characterization_directory
from labremote.configuration.preset_paths import experiment_preset_path
from .parameters import ScanConditions
from . import model


@bound_methods('rabi', editor=True)
class RabiScanTab(W.QWidget):
    def __init__(self, worker, chamber, bindings, parent=None):
        super().__init__(parent)
        self.worker,self.chamber,self.bindings=worker,chamber,bindings
        self.api=device_api(worker);self.dataset=None;self.own_handle=None;self.revision=None;self.dirty=False
        root=W.QVBoxLayout(self)
        root.addWidget(W.QLabel(f'{chamber} · Rabi frequency scan · 주파수별 Rabi frequency / fit amplitude'))
        split=W.QSplitter();root.addWidget(split,1)
        scroll=W.QScrollArea();scroll.setWidgetResizable(True);scroll.setMinimumWidth(340);split.addWidget(scroll)
        self.settings_panel=W.QWidget();left=W.QVBoxLayout(self.settings_panel);scroll.setWidget(self.settings_panel)
        self.conditions=ScanConditions(bindings);left.addWidget(self.conditions)
        from labremote.ui.experiment_mapping import MappingEditor
        self.mapping=MappingEditor(worker,'rabi',dict(roles={}));left.addWidget(self.mapping)
        for label,callback in [('Rabi 조건·매핑 가져오기',self.load_rabi),('Scan 조건 불러오기',self.load),('Scan 조건 저장',self.save),('다른 이름으로 저장',self.save_as)]:
            button=W.QPushButton(label);button.clicked.connect(callback);left.addWidget(button)
        left.addStretch()
        result=W.QWidget();right=W.QVBoxLayout(result);split.addWidget(result);split.setSizes([360,800])
        bar=W.QHBoxLayout();right.addLayout(bar)
        self.start_button=W.QPushButton('Start Rabi scan');self.stop_button=W.QPushButton('Stop / 부분 데이터 저장')
        self.start_button.clicked.connect(self.start);self.stop_button.clicked.connect(self.api.stop_rabi_scan)
        bar.addWidget(self.start_button);bar.addWidget(self.stop_button)
        self.directory=W.QLineEdit(str(characterization_directory(None,chamber,'rabi_scan')));right.addWidget(self.directory)
        bar=W.QHBoxLayout();right.addLayout(bar)
        for label,callback in [('저장 폴더',self.choose_folder),('이전 결과 열기',self.load_result)]:
            button=W.QPushButton(label);button.clicked.connect(callback);bar.addWidget(button)
        self.status=W.QLabel('대기 중');self.status.setWordWrap(True);right.addWidget(self.status)
        self.progress_bar=W.QProgressBar();right.addWidget(self.progress_bar)
        self.selected=W.QComboBox();self.selected.setProperty('persistInput',False);right.addWidget(self.selected)
        self.selected.currentIndexChanged.connect(self.show_selected)
        self.figure=Figure(figsize=(9,10));self.canvas=FigureCanvasQTAgg(self.figure);right.addWidget(self.canvas,1)
        from labremote.ui.result_loader import ResultLoader
        self.result_loader=ResultLoader(self)
        from labremote.ui.experiment_sidebar import install_settings_toggle
        self.settings_toggle=install_settings_toggle(split,scroll)
        try:
            path=self.default_path()
            if path.exists():self.populate(config.read(path))
            else:
                c=model.rabi.load(chamber);self.conditions.populate_rabi(c);self.mapping.set_settings(c)
        except Exception as exc:self.status.setText(str(exc))
        self.result_updates=subscribe_results(self,worker,self.progress,'RABI_SCAN', chamber=chamber)
        from labremote.ui.change_refresh import ChangeRefresh
        self.device_updates=ChangeRefresh(self,kinds=('connected','disconnected'),connections=('windfreak','sg384','anapico','dds4'))
        self.device_updates.timeout.connect(self.conditions.refresh_devices);self.device_updates.start()
        self.controls()

    def default_path(self):
        return settings_path(config.ROOT/f'rabi_scan_{self.chamber}.json')

    def populate(self,c):
        c=model.validate(c)
        if c['rabi']['chamber']!=self.chamber:raise ValueError('Scan chamber differs from this tab')
        self.conditions.populate(c);self.mapping.set_settings(c['rabi'])

    def value(self):
        c=self.conditions.value();c['rabi']=self.mapping.apply(c['rabi']);return model.validate(c)

    def start(self):
        try:
            if not self.directory.text().strip():raise ValueError('결과 저장 폴더를 지정하세요.')
            self.result_loader.cancel()
            handle=self.api.run_rabi_scan(settings=self.value(),workers=self.conditions.workers(),directory=self.directory.text())
            if handle.done.is_set() and handle.error:raise handle.error
            self.own_handle=handle;self.revision=None;self.status.setText('Starting · '+handle.request_id)
        except Exception as exc:self.status.setText(str(exc))
        self.controls()

    def controls(self):
        self.stop_button.setEnabled(any(not h.done.is_set() for h in self.api._task_handles.get(self.worker.rabi_scan_runner,[])))

    def connection_changed(self,worker,kind):
        if kind in ('connected','disconnected'):self.conditions.refresh_devices()

    def progress(self,label,state):
        if label!='RABI_SCAN' or state.get('chamber')!=self.chamber:return
        if self.own_handle is not None and not self.own_handle.done.is_set() and state.get('run_id')!=self.own_handle.request_id:return
        self.status.setText(f"{state.get('phase','')} · {state.get('points',0)}/{state.get('total',0)} · {state.get('folder','')}"+(' · '+state['error'] if state.get('error') else ''))
        self.progress_bar.setRange(0,state.get('total',1));self.progress_bar.setValue(state.get('points',0))
        revision=(state.get('run_id'),len(state.get('records',[])))
        if 'settings' in state and revision!=self.revision:
            self.revision=revision;self.dataset=dict(settings=state['settings'],records=state.get('records',[]),folder=state.get('folder'))
            self.dirty=True
            if self.isVisible():self.redraw()
        self.controls()

    def showEvent(self,event):
        super().showEvent(event);self.conditions.refresh_devices()
        if self.dirty:self.redraw()

    def hideEvent(self,event):
        self.result_loader.cancel();self.dirty=self.dataset is not None
        super().hideEvent(event)

    def redraw(self):
        if self.dataset is None:return
        self.dirty=False
        old=self.selected.currentData()
        with QtCore.QSignalBlocker(self.selected):
            self.selected.clear()
            for p in self.dataset['records']:
                f=p['frequency_mhz'] if p.get('frequency_mhz') is not None else p['planned_mhz']
                fit=p.get('metrics',{})
                self.selected.addItem(f"{p['index']+1}: {f:.10g} MHz · {p['status']} · "+('Fit OK' if fit.get('valid') else fit.get('reason','')),p['index'])
            self.selected.setCurrentIndex(self.selected.findData(old) if old is not None else self.selected.count()-1)
        self.show_selected()

    def show_selected(self):
        if self.dataset is None or not self.isVisible():return
        dataset=self.dataset;index=self.selected.currentData()
        model.draw(self.figure,dataset['records'],dataset['settings']['detector'],index);self.canvas.draw_idle()
        self.result_loader.cancel()
        if index is None:return
        point=dataset['records'][index]
        if not point.get('folder'):return
        folder=Path(dataset['folder']).resolve();child=(folder/point['folder']).resolve()
        if not child.is_relative_to(folder):self.status.setText('Invalid point folder');return
        def ready(analysis):
            if self.isVisible() and self.dataset is dataset and self.selected.currentData()==index:
                model.draw(self.figure,dataset['records'],dataset['settings']['detector'],index,analysis);self.canvas.draw_idle()
        self.result_loader.start(lambda:config.read(child/'analysis.json'),ready,self.status.setText)

    def load_rabi(self):
        path,_=W.QFileDialog.getOpenFileName(self,'Rabi 조건·매핑 가져오기',str(config.ROOT),'JSON (*.json)')
        if path:
            try:
                c=model.rabi.load(self.chamber,path);self.conditions.populate_rabi(c);self.mapping.set_settings(c)
            except Exception as exc:self.status.setText(str(exc))

    def load(self):
        path,_=W.QFileDialog.getOpenFileName(self,'Load Rabi scan settings',str(self.default_path()),'JSON (*.json)')
        if path:
            try:self.populate(config.read(path));self.status.setText('불러옴: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def save(self):
        try:config.save(self.default_path(),self.value());self.status.setText('저장됨: '+str(self.default_path()))
        except Exception as exc:self.status.setText(str(exc))

    def save_as(self):
        path,_=W.QFileDialog.getSaveFileName(self,'Save Rabi scan settings',str(experiment_preset_path('characterization',f'rabi_scan_{self.chamber}.json')),'JSON (*.json)')
        if path:
            try:config.save(path,self.value());self.status.setText('저장됨: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def choose_folder(self):
        path=W.QFileDialog.getExistingDirectory(self,'Result folder',self.directory.text())
        if path:self.directory.setText(path)

    def load_result(self):
        path,_=W.QFileDialog.getOpenFileName(self,'Open Rabi scan result',self.directory.text(),'Result (result.json)')
        if not path:return
        def read():
            folder=Path(path).parent;report=config.read(path)
            if report.get('experiment')!='rabi_scan' or report['chamber']!=self.chamber:raise ValueError('Rabi scan / chamber mismatch')
            return dict(settings=config.read(folder/'configuration.json')['settings'],records=config.read(folder/'points.json'),folder=str(folder))
        def ready(dataset):
            self.dataset=dataset;self.revision=None;self.dirty=True
            if self.isVisible():self.redraw()
            self.status.setText(path)
        self.result_loader.start(read,ready,self.status.setText)
