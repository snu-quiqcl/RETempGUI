from labremote.ui.change_refresh import ChangeRefresh
from labremote.ui.responsive import FlowLayout
from labremote.ui.pin_selector import PinSelector
from labremote.devices.fpga.mapping import settings_path
from labremote.devices.fpga.mapping import bound_methods
from pathlib import Path
from labremote.data_paths import characterization_directory
from PyQt5 import QtCore, QtWidgets
from labremote.api.devices import device_api
from labremote.experiments.characterization.shared import config; from labremote.experiments.characterization.rabi import model as rabi

@bound_methods('rabi', editor=True)
class RabiTab(QtWidgets.QWidget):
    def __init__(self,worker,chamber,bindings,parent=None):
        super().__init__(parent);self.worker=worker;self.chamber=chamber;self.bindings=bindings;self.api=device_api(worker)
        self.fields={};self.run_id=None;self.rendered_id=None;self.live={};self.live_axis=None;self.live_lines={};self.config_buttons=[]
        self.live_plot=None;self.live_revision=0
        from labremote.ui.result_loader import ResultLoader
        self.result_loader=ResultLoader(self)
        root=QtWidgets.QVBoxLayout(self)
        note=QtWidgets.QLabel(worker.name+' · '+chamber+' microwave Rabi · MW 주파수·출력은 외부 설정 · 종료/중단: FPGA MW gate LOW, 선택 광로 cooling 상태 복귀');note.setWordWrap(True);root.addWidget(note)
        split=QtWidgets.QSplitter();root.addWidget(split,1)
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);scroll.setMinimumWidth(330);split.addWidget(scroll)
        settings=self.settings_panel=QtWidgets.QWidget();scroll.setWidget(settings);left=QtWidgets.QVBoxLayout(settings)
        from labremote.ui.experiment_mapping import MappingEditor
        self.mapping=MappingEditor(worker,'rabi',dict(roles={}),parent=settings);left.addWidget(self.mapping)
        form=QtWidgets.QFormLayout();left.addLayout(form)
        for key,title,lo,hi,dec,step in [
            ('T_cool','Cooling time (us)',0,655.35,2,1),('T_cool_repeat','Cooling repeats',1,65535,0,1),
            ('WAIT_AOM','AOM wait (us)',0,655.35,2,.1),('T_init','Initialization (us)',0,655.35,2,1),('T_det','Detection (us)',0,655.35,2,1),
            ('T_mw_step','Pulse time step (us)',.07,655.35,2,1),('N_qubit_control','Pulse points (from 0)',3,65535,0,1),
            ('N_average','Shots / point',1,1024,0,1),('N_threshold','Shared bright threshold (>=)',0,65535,0,1),
            ('timeout_s','Timeout / entire run (s)',.1,3600,1,1)]:
            field=QtWidgets.QDoubleSpinBox() if dec else QtWidgets.QSpinBox()
            if dec:field.setDecimals(dec)
            field.setRange(lo,hi);field.setSingleStep(step);self.fields[key]=field;form.addRow(title,field)
        for title,callback in [('조건·매핑 불러오기',self.load),('조건·매핑 저장',self.save),('다른 이름으로 저장',self.save_as)]:
            button=QtWidgets.QPushButton(title);button.clicked.connect(callback);left.addWidget(button);self.config_buttons.append(button)
        left.addStretch()
        result=QtWidgets.QWidget();right=QtWidgets.QVBoxLayout(result);split.addWidget(result);split.setSizes([350,750])
        row=FlowLayout();right.addLayout(row)
        self.start_button=QtWidgets.QPushButton('Run '+chamber+' Rabi');self.stop_button=QtWidgets.QPushButton('Stop / save partial')
        self.start_button.clicked.connect(self.start);self.stop_button.clicked.connect(self.api.stop_rabi);row.addWidget(self.start_button);row.addWidget(self.stop_button)
        self.directory=QtWidgets.QLineEdit(str(characterization_directory(None, chamber, 'rabi')));right.addWidget(self.directory)
        row=QtWidgets.QHBoxLayout();right.addLayout(row)
        for title,callback in [('저장 폴더',self.choose_folder),('이전 결과 열기',self.load_result)]:
            button=QtWidgets.QPushButton(title);button.clicked.connect(callback);row.addWidget(button)
        self.status=QtWidgets.QLabel('대기 중');self.status.setWordWrap(True);right.addWidget(self.status)
        self.summary=QtWidgets.QLabel();self.summary.setWordWrap(True);right.addWidget(self.summary)
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        self.figure=Figure(figsize=(8,9));self.canvas=FigureCanvasQTAgg(self.figure);right.addWidget(self.canvas,1)
        from labremote.ui.experiment_sidebar import install_settings_toggle
        self.settings_toggle=install_settings_toggle(split,scroll)
        self.config_valid=False
        try:self.populate(rabi.load(chamber));self.config_valid=True
        except Exception as exc:self.status.setText(str(exc))
        self.timer=ChangeRefresh(self);self.timer.setInterval(500);self.timer.timeout.connect(self.controls);self.timer.start()
        worker.task_progress.connect(self.progress);self.controls()

    @property
    def roles(self):
        return {path[-1]:box for path,box in self.mapping.choices.items()}

    def populate(self,value):
        value=rabi.validate(value)
        for key,field in self.fields.items():field.setValue(value[key]*.01 if key in rabi.TIMES else value[key])
        self.mapping.set_settings(value)

    def value(self):
        values={k:round(f.value()*100) if k in rabi.TIMES else f.value() for k,f in self.fields.items()}
        return rabi.validate(self.mapping.apply(dict(schema_version=3,chamber=self.chamber,**values)))

    def load(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Load Rabi settings',str(config.ROOT),'JSON (*.json)')
        if path:
            try:self.populate(rabi.load(self.chamber,path));self.config_valid=True;self.status.setText('불러옴: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def save(self):
        try:
            path=settings_path(config.ROOT/f'rabi_{self.chamber}.json');config.save(path,self.value());self.config_valid=True;self.status.setText('저장됨: '+str(path))
        except Exception as exc:self.status.setText(str(exc))

    def save_as(self):
        path,_=QtWidgets.QFileDialog.getSaveFileName(self,'Save Rabi settings',str(settings_path(config.ROOT/f'rabi_{self.chamber}.json')),'JSON (*.json)')
        if path:
            try:config.save(path,self.value());self.status.setText('저장됨: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def choose_folder(self):
        path=QtWidgets.QFileDialog.getExistingDirectory(self,'Result folder',self.directory.text())
        if path:self.directory.setText(path)

    def start(self):
        self.result_loader.cancel()
        try:
            c=self.value()
            if not self.directory.text().strip():raise ValueError('결과 저장 폴더를 지정하세요.')
            handle=self.api.run_rabi(self.chamber,settings=c,directory=self.directory.text())
            if handle.done.is_set() and handle.error:raise handle.error
            self.live_plot=None;self.live_revision=0
            self.own_handle=handle
            self.run_id=handle.request_id;self.rendered_id=None;self.live={};self.live_axis=None;self.live_lines={};self.figure.clear();self.canvas.draw_idle();self.summary.setText('매 측정점 완료 시 갱신 · 피팅은 수집 종료 후');self.status.setText('Starting · '+self.run_id)
        except Exception as exc:self.status.setText(str(exc))
        self.controls()

    def controls(self):
        for box in self.roles.values():box.refresh()
        runner=self.worker.rabi_runner;run=runner.execution(chamber=self.chamber);active=run is not None and not run.handle.done.is_set()
        busy=self.worker.has_requests() or self.worker.waveform_runner.running() or any(t.running() for t in self.worker._background_tasks)
        self.start_button.setEnabled(self.config_valid and self.worker.ps is not None and not self.worker.connection_error and not self.worker._closing)
        self.stop_button.setEnabled(any(not h.done.is_set() for h in self.api._task_handles.get(runner,[])))
        for field in (*self.fields.values(),self.mapping,*self.config_buttons):field.setEnabled(True)

    def progress(self,label,state):
        if label!='RABI' or state.get('chamber')!=self.chamber:return
        own=getattr(self,'own_handle',None)
        if own is not None and not own.done.is_set() and state.get('run_id')!=own.request_id:return
        if self.run_id!=state['run_id']:
            self.result_loader.cancel()
            self.live_plot=None;self.live_revision=0
            self.live={};self.live_axis=None;self.live_lines={};self.rendered_id=None;self.summary.clear()
        self.run_id=state['run_id'];self.status.setText(f"{state.get('phase','')} · {state.get('points',0)}/{state.get('total','?')} · {state.get('folder','')}"+(' · '+state['error'] if state.get('error') else ''))
        if state.get('analysis') is not None and self.rendered_id!=self.run_id:
            self.show_result(state['analysis'],state['result']);self.rendered_id=self.run_id
        elif state.get('live') is not None and self.rendered_id!=self.run_id:
            data=state['live']
            if data['revision']>self.live_revision:
                from labremote.experiments.characterization.rabi.live import LivePlot
                if self.live_plot is None:self.live_plot=LivePlot(self.figure,data)
                self.live_plot.update(data);self.canvas.draw_idle();self.live_revision=data['revision']
                self.summary.setText(f"{self.chamber} · {data['revision']}/{state.get('total','?')} 측정점 완료 · 매 측정점 갱신 · 피팅은 수집 종료 후")
        elif state.get('latest_point') and self.rendered_id!=self.run_id:
            p=state['latest_point'];self.live[p['frequency_hz'],p['time_us']]=p['population']
            if self.live_axis is None:
                self.figure.clear();self.live_axis=self.figure.add_subplot(111)
                self.live_axis.set(xlabel='Nominal microwave pulse time (us)',ylabel='Bright population',ylim=(-.05,1.05))
            self.live_axis.grid(True,which='both',alpha=.3)
            ax=self.live_axis
            for frequency in sorted({k[0] for k in self.live}):
                rows=sorted((t,v) for (f,t),v in self.live.items() if f==frequency)
                if frequency not in self.live_lines:self.live_lines[frequency],=ax.plot([],[],'o-',label=(f'{frequency/1e9:.9f} GHz (metadata)' if frequency is not None else 'External microwave'));ax.legend()
                self.live_lines[frequency].set_data([p[0] for p in rows],[p[1] for p in rows])
            ax.relim();ax.autoscale_view(scalex=True,scaley=False);self.canvas.draw_idle()

    def show_result(self,data,report):
        self.live_plot=None;self.live_revision=0
        rabi.draw(self.figure,data);self.canvas.draw_idle()
        lines=[f"{report['chamber']} · {report['status']} · {report['completed_points']} points"]
        for curve in data['curves']:
            f=curve['fit'];lines.append((rabi.detector_label(curve['detector'])+' · ' if curve.get('detector') else '')+(f"{curve['frequency_hz']/1e9:.9f} GHz (metadata): " if curve.get('frequency_hz') is not None else "External microwave: ")+(f"Rabi {f['frequency_hz']/1000:.4g} kHz, π time {f['pi_time_us']:.4g} us" if f['valid'] else 'Fit unavailable: '+f['reason']))
        self.summary.setText('\n'.join(lines))

    def load_result(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Open Rabi result',self.directory.text(),'Result (result.json)')
        if path:
            try:
                report=config.read(path)
                if report['chamber']!=self.chamber:raise ValueError('Result chamber differs from tab')
                self.status.setText('합산 결과 계산 중…')
                def ready(data):self.show_result(data,report);self.status.setText(path)
                self.result_loader.start(lambda:rabi.load_analysis(Path(path).parent),ready,self.status.setText)
            except Exception as exc:self.status.setText(str(exc))
