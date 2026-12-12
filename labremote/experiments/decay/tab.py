from labremote.ui.task_updates import subscribe as subscribe_results
from labremote.ui.change_refresh import ChangeRefresh
from labremote.ui.responsive import FlowLayout
from labremote.ui.responsive import ScrollTabs
from labremote.devices.fpga.mapping import settings_path
from labremote.devices.fpga.mapping import bound_methods
from pathlib import Path
from labremote.data_paths import decay_directory
from PyQt5 import QtCore, QtWidgets
from labremote.ui.input_restore import bind_restore
from labremote.api.devices import device_api
from labremote.experiments.decay import config
from labremote.experiments.decay.plotting import DecayPlot

@bound_methods('decay', editor=True)
class DecayExperimentTab(QtWidgets.QWidget):
    def __init__(self,worker,chamber,mode,parent=None):
        super().__init__(parent);self.worker=worker;self.api=device_api(worker);self.chamber=chamber;self.mode=mode;self.fields={};self.roles={};self.run_id=None;self.plot=None;self.revision=-1
        root=QtWidgets.QVBoxLayout(self)
        note=QtWidgets.QLabel('171: initialization before pulse · 174: no EOM initialization · PMT − SYNC: 1.25 ns/bin · dashed: fitted decay · pulse preview: +5 bins (6.25 ns) · probability: counts / received trials');note.setWordWrap(True);root.addWidget(note)
        split=QtWidgets.QSplitter();root.addWidget(split,1);scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);scroll.setMinimumWidth(370);split.addWidget(scroll)
        left=self.settings_panel=QtWidgets.QWidget();scroll.setWidget(left);form=QtWidgets.QFormLayout(left)
        for key,label,lo,hi in config.FIELDS:
            is_time=key in config.TIME_LABELS
            box=QtWidgets.QDoubleSpinBox() if is_time or key in ('timeout_s','reference_tau_ns') else QtWidgets.QSpinBox()
            if isinstance(box,QtWidgets.QDoubleSpinBox):box.setDecimals(2)
            box.setRange(config.time_to_display(key,lo),config.time_to_display(key,hi))
            if is_time:
                label=config.TIME_LABELS[key];box.setSingleStep(config.SEQUENCER_CLOCK_US)
                box.setToolTip('Input: µs. 0.01 µs = 1 sequencer clock (10 ns). Saved settings retain integer clocks. Stopwatch histogram bins are separately 1.25 ns.')
            box.setKeyboardTracking(False)
            self.fields[key]=box
            if key=='reference_tau_ns':box.hide()  # Keep old profiles readable; no fixed-lifetime curve.
            else:form.addRow(label,box)
        from labremote.ui.experiment_mapping import MappingEditor
        self.mapping=MappingEditor(worker,'decay',dict(mode=mode,roles={}),parent=self)
        form.addRow(self.mapping)
        self.profile_buttons=[]
        for text,fn in [('Load settings / mapping',self.load),('Save settings / mapping',self.save),('Save as',self.save_as)]:
            b=QtWidgets.QPushButton(text);b.clicked.connect(fn);form.addRow(b);self.profile_buttons.append(b)
        right=QtWidgets.QWidget();split.addWidget(right);layout=QtWidgets.QVBoxLayout(right);row=FlowLayout();layout.addLayout(row)
        self.run=QtWidgets.QPushButton('Run '+chamber+' '+config.LABELS[mode]);self.stop=QtWidgets.QPushButton('Stop / save partial');row.addWidget(self.run);row.addWidget(self.stop)
        self.run.clicked.connect(self.start);self.stop.clicked.connect(self.api.stop_decay)
        self.directory=QtWidgets.QLineEdit(str(decay_directory(None, chamber, mode)));layout.addWidget(self.directory)
        row=QtWidgets.QHBoxLayout();layout.addLayout(row)
        for text,fn in [('Save folder',self.choose_folder),('Open result',self.load_result)]:
            b=QtWidgets.QPushButton(text);b.clicked.connect(fn);row.addWidget(b)
        self.status=QtWidgets.QLabel('Idle');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.profile_note=QtWidgets.QLabel();self.profile_note.setWordWrap(True);layout.addWidget(self.profile_note)
        for key in ('SIGNAL_THRESHOLD','DECAY_THRESHOLD'):self.fields[key].valueChanged.connect(self.update_profile_note)
        for key in ('SIGNAL_THRESHOLD','DECAY_THRESHOLD'):bind_restore(self.fields[key], finished=self.update_profile_note)
        self.mapping.changed.connect(self.update_profile_note)
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        self.figure=Figure(figsize=(14,12));self.canvas=FigureCanvasQTAgg(self.figure);self.canvas.setMinimumSize(900,850);plot_scroll=QtWidgets.QScrollArea();plot_scroll.setWidgetResizable(True);plot_scroll.setWidget(self.canvas);layout.addWidget(plot_scroll,1);split.setSizes([420,900])
        try:self.populate(config.load(chamber,mode))
        except Exception as exc:self.populate(config.defaults(chamber,mode));self.status.setText(str(exc))
        self.result_updates=subscribe_results(self,worker,self.progress,'DECAY', chamber=chamber, mode=mode);self.timer=ChangeRefresh(self,tasks=('DECAY',));self.timer.timeout.connect(self.controls);self.timer.start(300);self.controls()
        from labremote.ui.experiment_sidebar import install_settings_toggle
        self.settings_toggle=install_settings_toggle(split,scroll)
    def populate(self,c):
        for k,b in self.fields.items():b.setValue(config.time_to_display(k,c[k]))
        self.mapping.set_settings(c)
        self.update_profile_note()

    def update_profile_note(self):
        lower=self.fields['SIGNAL_THRESHOLD'].value();start=self.fields['DECAY_THRESHOLD'].value()
        routes=self.mapping.apply({}).get('roles',{})
        channels=[str(routes.get('PMT1'))]+([str(routes.get('PMT2'))] if self.mode.endswith('dual') else [])
        self.profile_note.setText(f"{self.chamber} · {self.mode} · Inputs: {', '.join(channels)} · "
            f"Communication {lower} bin = {lower*1.25:g} ns · Decay {start} bin = {start*1.25:g} ns")
    def value(self):return config.validate(self.mapping.apply(dict(schema_version=1,chamber=self.chamber,mode=self.mode,**{k:config.time_from_display(k,b.value()) for k,b in self.fields.items()})))
    def load(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Load decay settings',str(config.ROOT),'JSON (*.json)')
        if path:
            try:self.populate(config.load(self.chamber,self.mode,path));self.status.setText(path)
            except Exception as exc:self.status.setText(str(exc))
    def save(self):
        try:
            path=settings_path(config.ROOT/f'{self.chamber}_{self.mode}.json');config.save(path,self.value());self.status.setText(str(path))
        except Exception as exc:self.status.setText(str(exc))
    def save_as(self):
        path,_=QtWidgets.QFileDialog.getSaveFileName(self,'Save decay settings',str(settings_path(config.ROOT/f'{self.chamber}_{self.mode}.json')),'JSON (*.json)')
        if path:
            try:config.save(path,self.value());self.status.setText(path)
            except Exception as exc:self.status.setText(str(exc))
    def choose_folder(self):
        path=QtWidgets.QFileDialog.getExistingDirectory(self,'Save folder',self.directory.text())
        if path:self.directory.setText(path)
    def start(self):
        try:
            if not self.directory.text().strip():raise ValueError('Choose a save folder')
            h=self.api.run_decay(self.chamber,self.mode,settings=self.value(),directory=self.directory.text())
            if h.done.is_set() and h.error:raise h.error
            self.plot=None;self.revision=-1;self.run_id=h.request_id;self.figure.clear();self.canvas.draw_idle();self.status.setText('Starting')
        except Exception as exc:self.status.setText(str(exc))
        self.controls()
    def controls(self):
        w=self.worker;r=w.decay_runner;busy=w.has_requests() or w.waveform_runner.running() or any(t.running() for t in w._background_tasks)
        self.run.setEnabled(w.ps is not None and not w.connection_error and not w._closing)
        self.stop.setEnabled(r.running() and (r.settings['settings']['chamber'],r.settings['settings']['mode'])==(self.chamber,self.mode))
        for b in (*self.fields.values(),*self.roles.values(),*self.profile_buttons):b.setEnabled(not r.running())
        self.mapping.setEnabled(not r.running())
        self.fields['waiting_time_for_AOM_on'].setEnabled(not r.running() and self.mode.endswith('single'))
    def progress(self,label,state):
        r=self.worker.decay_runner
        if label!='DECAY' or (state.get('chamber'),state.get('mode'))!=(self.chamber,self.mode):return
        if self.run_id!=state['run_id']:self.run_id=state['run_id'];self.plot=None;self.revision=-1
        self.status.setText(f"{state.get('phase','')} · {state.get('completed_batches',0)}/{state.get('total','?')} batches · {state.get('folder','')}"+(' · '+state['error'] if state.get('error') else ''))
        data=state.get('live')
        if data is not None and data['chunks']!=self.revision:
            try:
                if self.plot is None:self.plot=DecayPlot(self.figure,state.get('settings') or r.settings['settings'])
                self.plot.update(data);self.canvas.draw_idle();self.revision=data['chunks']
            except Exception as exc:self.status.setText('Display: '+str(exc))
    def load_result(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Open decay result',self.directory.text(),'Decay results (results.json result.json)')
        if path:
            try:
                from labremote.experiments.decay.storage import load_result
                report,c,data=load_result(path)
                if report.get('experiment')!='decay' or (report['chamber'],report['mode'])!=(self.chamber,self.mode):raise ValueError('Result differs from tab')
                self.plot=DecayPlot(self.figure,c);self.plot.update(data);self.canvas.draw_idle();self.status.setText(report['status']+' · '+path)
            except Exception as exc:self.status.setText(str(exc))

@bound_methods('decay', editor=False)
class DecayTab(ScrollTabs):
    def __init__(self,worker,parent=None):
        super().__init__(parent);self.experiments={}
        for chamber in ('EA','EC'):
            tabs=ScrollTabs();self.addTab(tabs,chamber)
            for mode in config.MODES:
                panel=DecayExperimentTab(worker,chamber,mode,tabs);self.experiments[chamber,mode]=panel;tabs.addTab(panel,config.LABELS[mode])
    def shutdown(self):
        for panel in self.experiments.values():panel.timer.stop()
