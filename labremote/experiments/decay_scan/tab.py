from labremote.ui.task_updates import subscribe as subscribe_results
from labremote.ui.change_refresh import ChangeRefresh
"""Four independent motor/Decay pages, using the existing experiment workspace."""
from copy import deepcopy
from pathlib import Path
import numpy as np
from PyQt5 import QtCore, QtWidgets as W
from labremote.api.devices import Devices, device_api
from labremote.devices.fpga.mapping import bound_methods
from labremote.experiments.decay import config as decay_config
from labremote.experiments.decay_scan import model
from labremote.ui.experiment_mapping import MappingEditor
from labremote.ui.input_restore import bind_restore


@bound_methods('decay', editor=True)
class DecayScanTab(W.QWidget):
    def __init__(self,worker,bindings,number,parent=None):
        super().__init__(parent)
        self.worker=worker;self.bindings=bindings;self.number=number;self.api=device_api(worker)
        self.title=model.role(number)['title'];self.chamber=model.chamber(number)
        self.motor_names=tuple(model.role(number)['axes']);self.fields={};self.decay_fields={}
        self.run_id=None;self.data=None;self.run_config=None;self.selected=(0,0,0);self._loading=False
        c=model.defaults(number,worker.name)
        root=W.QVBoxLayout(self);split=W.QSplitter();root.addWidget(split)
        scroll=W.QScrollArea();scroll.setWidgetResizable(True);scroll.setMinimumWidth(370)
        self.settings_panel=W.QWidget();settings=W.QVBoxLayout(self.settings_panel)
        scroll.setWidget(self.settings_panel);split.addWidget(scroll)
        motor=W.QGroupBox('Motor scan');mf=W.QFormLayout(motor);settings.addWidget(motor)
        mf.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.z_enabled=W.QCheckBox('Z scan');mf.addRow(self.z_enabled)
        for a,name in zip('xyz',self.motor_names):
            mf.addRow(a.upper()+' motor',W.QLabel(name))
            for suffix,label in [('start_um','Start (µm)'),('stop_um','End (µm)'),('step_um','Step (µm)')]:
                key=a+'_'+suffix;box=W.QDoubleSpinBox();box.setDecimals(3)
                box.setRange(.001 if suffix=='step_um' else 0,12000)
                box.setObjectName(key);box.setValue(c[key]);self.fields[key]=box;mf.addRow(a.upper()+' '+label,box)
            self.fields[a+'_step_um'].valueChanged.connect(lambda value,a=a:self.step_changed(a,value))
            bind_restore(self.fields[a+'_step_um'],changed=lambda a=a:self.step_changed(a,self.fields[a+'_step_um'].value()))
            self.step_changed(a,c[a+'_step_um'])
        self.scales={a+'_um_per_unit':c[a+'_um_per_unit'] for a in 'xyz'}
        settle=W.QDoubleSpinBox();settle.setRange(0,60000);settle.setValue(c['settle_ms']);settle.setObjectName('settle_ms')
        self.fields['settle_ms']=settle;mf.addRow('Settle (ms)',settle)
        self.point_summary=W.QLabel();self.point_summary.setWordWrap(True);mf.addRow(self.point_summary)
        note=W.QLabel('Absolute coordinates · X ascending / Y flyback\nNo automatic return');note.setWordWrap(True);mf.addRow(note)
        acquisition=W.QGroupBox('Decay acquisition');af=W.QFormLayout(acquisition);settings.addWidget(acquisition)
        af.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        self.mode=W.QComboBox();self.mode.setObjectName('decay_mode')
        for name in decay_config.MODES:self.mode.addItem(decay_config.LABELS[name],name)
        af.addRow('Mode',self.mode)
        for key,label,low,high in decay_config.FIELDS:
            if key=='reference_tau_ns':continue
            time_setting=key in decay_config.TIME_LABELS
            box=W.QDoubleSpinBox() if time_setting or key=='timeout_s' else W.QSpinBox()
            if isinstance(box,W.QDoubleSpinBox):box.setDecimals(2)
            box.setRange(decay_config.time_to_display(key,low),decay_config.time_to_display(key,high))
            if time_setting:box.setSingleStep(.01);label=decay_config.TIME_LABELS[key]
            if key=='DECAY_THRESHOLD':label='Default decay threshold (bin)'
            box.setObjectName('decay_'+key);self.decay_fields[key]=box;af.addRow(label,box)
        self.trial_summary=W.QLabel();self.trial_summary.setWordWrap(True);af.addRow(self.trial_summary)
        self.mapping=MappingEditor(worker,'decay',c['decay'],parent=self);settings.addWidget(self.mapping)
        buttons=W.QHBoxLayout();settings.addLayout(buttons)
        self.load_btn=W.QPushButton('Load settings');self.save_btn=W.QPushButton('Save settings')
        buttons.addWidget(self.load_btn);buttons.addWidget(self.save_btn)
        self.load_btn.clicked.connect(self.load_settings);self.save_btn.clicked.connect(self.save_settings)
        settings.addStretch()
        result=W.QWidget();right=W.QVBoxLayout(result);split.addWidget(result);split.setSizes([390,1000])
        heading=W.QLabel('Decay '+self.title+' · 결과');right.addWidget(heading)
        from labremote.ui.responsive import FlowLayout
        actions=FlowLayout();right.addLayout(actions)
        self.start_btn=W.QPushButton('Start decay scan');self.stop_btn=W.QPushButton('Stop / save partial')
        self.open_btn=W.QPushButton('Open result');self.image_btn=W.QPushButton('Save view image')
        for button in (self.start_btn,self.stop_btn,self.open_btn,self.image_btn):actions.addWidget(button)
        self.start_btn.clicked.connect(self.start);self.stop_btn.clicked.connect(lambda:self.api.stop_decay_scan(self.number))
        self.open_btn.clicked.connect(self.open_result);self.image_btn.clicked.connect(self.save_image)
        folder_row=W.QHBoxLayout();right.addLayout(folder_row)
        self.directory=W.QLineEdit(c['directory']);folder_row.addWidget(self.directory)
        self.folder_btn=W.QPushButton('Save folder');folder_row.addWidget(self.folder_btn);self.folder_btn.clicked.connect(self.browse)
        self.status=W.QLabel('Connect FPGA and the scan motors first.');self.status.setWordWrap(True);right.addWidget(self.status)
        self.progress_bar=W.QProgressBar();right.addWidget(self.progress_bar)
        view=FlowLayout();right.addLayout(view)
        self.view_threshold=W.QSpinBox();self.view_threshold.setObjectName('view_threshold');self.view_threshold.setProperty('persistInput',False)
        self.view_threshold.setRange(0,509);self.threshold_ns=W.QLabel()
        self.view_channel=W.QComboBox();self.view_channel.setProperty('persistInput',False);self.view_channel.addItem('PMT1',0)
        self.view_z=W.QComboBox();self.view_z.setProperty('persistInput',False)
        self.follow=W.QCheckBox('Follow latest point');self.follow.setChecked(True)
        self.maximum=W.QPushButton('Select maximum')
        for widget in (W.QLabel('View threshold (bin)'),self.view_threshold,self.threshold_ns,self.view_channel,W.QLabel('Z plane'),self.view_z,self.follow,self.maximum):view.addWidget(widget)
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        self.figure=Figure(figsize=(8,8));self.canvas=FigureCanvasQTAgg(self.figure);self.canvas.setMinimumHeight(540);right.addWidget(self.canvas,1)
        grid=self.figure.add_gridspec(2,1,height_ratios=[1.35,1])
        self.map_ax=self.figure.add_subplot(grid[0]);self.hist_ax=self.figure.add_subplot(grid[1])
        self.image=None;self.colorbar=None;self.marker=None
        self.canvas.mpl_connect('button_press_event',self.select_point)
        selection=W.QHBoxLayout();right.addLayout(selection)
        self.view_x=W.QComboBox();self.view_y=W.QComboBox()
        for box in (self.view_x,self.view_y):box.setProperty('persistInput',False)
        self.selected_summary=W.QLabel();self.selected_summary.setWordWrap(True)
        for widget in (W.QLabel('X (µm)'),self.view_x,W.QLabel('Y (µm)'),self.view_y,self.selected_summary):selection.addWidget(widget)
        self.view_threshold.valueChanged.connect(self.render);self.view_channel.currentIndexChanged.connect(self.render)
        self.view_z.currentIndexChanged.connect(self.choose_coordinates)
        self.view_x.currentIndexChanged.connect(self.choose_coordinates);self.view_y.currentIndexChanged.connect(self.choose_coordinates)
        self.maximum.clicked.connect(self.select_maximum)
        self.mode.currentIndexChanged.connect(self.mode_changed);bind_restore(self.mode,changed=self.mode_changed)
        self.z_enabled.toggled.connect(self.controls)
        for box in (*self.fields.values(),*self.decay_fields.values()):box.valueChanged.connect(self.summaries)
        self._decay=deepcopy(c['decay'])
        try:self.populate(model.load(number,worker.name))
        except Exception as exc:self.populate(c);self.status.setText('Settings load: '+str(exc))
        self.view_threshold.setValue(self._decay['DECAY_THRESHOLD'])
        self.result_updates=subscribe_results(self,worker,self.progress,'DECAY_SCAN', scan=number)
        self.timer=ChangeRefresh(self,tasks=('DECAY_SCAN',), connections=('motors',));self.timer.timeout.connect(self.controls);self.timer.start(500)
        from labremote.ui.experiment_sidebar import install_settings_toggle
        self.settings_toggle=install_settings_toggle(split,scroll)
        self.settings_toggle.setChecked(True)
        self.render();self.controls()

    def step_changed(self,axis,value):
        for suffix in ('start_um','stop_um'):self.fields[axis+'_'+suffix].setSingleStep(value)

    def decay_value(self):
        c=dict(self._decay,mode=self.mode.currentData())
        c.update({key:decay_config.time_from_display(key,box.value()) for key,box in self.decay_fields.items()})
        return self.mapping.apply(c)

    def value(self):
        return model.validate(dict(schema_version=1,scan=self.number,**self.scales,
            **{key:box.value() for key,box in self.fields.items()},z_enabled=self.z_enabled.isChecked(),
            directory=self.directory.text(),decay=self.decay_value()),self.number)

    def populate(self,c):
        c=model.validate(c,self.number);self._loading=True
        try:
            for key,box in self.fields.items():box.setValue(c[key])
            self.scales={a+'_um_per_unit':c[a+'_um_per_unit'] for a in 'xyz'}
            self.z_enabled.setChecked(c['z_enabled']);self.directory.setText(c['directory'])
            self.mode.setCurrentIndex(self.mode.findData(c['decay']['mode']))
            self._decay=deepcopy(c['decay'])
            for key,box in self.decay_fields.items():box.setValue(decay_config.time_to_display(key,self._decay[key]))
            self.mapping.set_settings(self._decay)
        finally:self._loading=False
        self.summaries()

    def mode_changed(self):
        if self._loading or not hasattr(self,'_decay'):return
        current=self.decay_value();current['mode']=self.mode.currentData()
        self._decay=current;self.mapping.set_settings(current);self.summaries()

    def summaries(self):
        if self._loading or not hasattr(self,'_decay'):return
        try:
            c=self.decay_value()
            trials=c['outer_loop']*c['run_number']*c['outer_loop_in_fpga']*c['wo_cooling_number']
            self.trial_summary.setText(f'Programmed trials / point: {trials:,}\n1 histogram bin = 1.25 ns')
            values={**self.scales,**{k:b.value() for k,b in self.fields.items()},'z_enabled':self.z_enabled.isChecked()}
            axes=model.axes(values);self.point_summary.setText(' × '.join(str(len(v)) for v in axes.values())+f' = {np.prod([len(v) for v in axes.values()]):,} positions')
        except Exception as exc:self.point_summary.setText(str(exc))

    def motor_api(self,axis):
        try:return Devices(self.bindings()).motor(self.motor_names['xyz'.index(axis)])
        except KeyError:return None

    def request(self):
        c=self.value();motors=[self.motor_api(a) for a in ('xyz' if c['z_enabled'] else 'xy')]
        if any(m is None for m in motors):raise ValueError('Connect the scan motors')
        return motors[0],motors[1],c,motors[2] if len(motors)==3 else None

    def start(self):
        try:
            x,y,c,z=self.request()
            handle=self.api.run_decay_scan(x,y,c,z_motor=z)
            if handle.error:raise handle.error
            self.status.setText('Starting Decay Scan…')
        except Exception as exc:self.status.setText(str(exc))
        self.controls()

    def controls(self):
        r=self.worker.decay_scan_runners[self.number];running=r.running()
        busy=(getattr(self.worker,'_fpga_owner',None) is not None or self.worker.has_requests() or any(t.running() for t in tuple(self.worker._background_tasks)))
        motors=[self.motor_api(a) for a in ('xyz' if self.z_enabled.isChecked() else 'xy')]
        ready=all(m is not None and m.worker.ps is not None and not m.worker.connection_error and not m.worker._closing and not any(t.running() for t in tuple(m.worker._background_tasks)) for m in motors)
        self.start_btn.setEnabled(ready and self.worker.ps is not None and not self.worker.connection_error)
        self.stop_btn.setEnabled(running);self.open_btn.setEnabled(True)
        for widget in (self.settings_panel,self.directory,self.folder_btn):widget.setEnabled(True)
        for key,box in self.fields.items():
            if key.startswith('z_'):box.setEnabled(self.z_enabled.isChecked())
        self.maximum.setEnabled(self.data is not None and bool(self.data['complete'].any()))
        self.image_btn.setEnabled(self.data is not None)

    def changed(self,label,handle):
        if label=='DECAY_SCAN' and handle.arguments.get('scan')==self.number and handle.error:self.status.setText(str(handle.error))
        self.controls()

    def initialize_result(self,c,xs,ys,zs):
        self.run_config=deepcopy(c);d=c['decay'];channels=2 if d['mode'].endswith('dual') else 1
        xs=np.asarray(xs);ys=np.asarray(ys);zs=np.asarray(zs if len(zs) else [0.]);shape=(len(zs),len(ys),len(xs))
        self.data=dict(x_um=xs,y_um=ys,z_um=zs,histograms=np.zeros((*shape,channels,d['MAX_TIME_DIFFERENCE']),dtype=np.int64),complete=np.zeros(shape,dtype=bool))
        self.selected=(0,0,0);self._loading=True
        try:
            for box,values in ((self.view_x,xs),(self.view_y,ys),(self.view_z,zs)):
                box.clear();box.addItems([f'{v:g}' for v in values])
            self.view_z.setEnabled(c['z_enabled']);self.view_channel.clear()
            for i in range(channels):self.view_channel.addItem(f'PMT{i+1} · {d["roles"]["PMT"+str(i+1)]}',i)
            if channels==2:self.view_channel.addItem('PMT1 + PMT2','sum')
            self.view_threshold.setRange(d['SIGNAL_THRESHOLD'],d['MAX_TIME_DIFFERENCE']-1)
            self.view_threshold.setValue(d['DECAY_THRESHOLD'])
        finally:self._loading=False
        if self.colorbar is not None:self.colorbar.remove();self.colorbar=None
        self.map_ax.clear();self.image=None;self.marker=None
        self.progress_bar.setRange(0,int(np.prod(shape)))

    def progress(self,label,state):
        if label!='DECAY_SCAN' or state.get('scan')!=self.number:return
        runner=self.worker.decay_scan_runners[self.number]
        if runner.handle is None or state.get('run_id')!=runner.handle.request_id:return
        if self.run_id!=state['run_id'] and 'configuration' in state:
            self.run_id=state['run_id'];self.initialize_result(state['configuration'],state['xs'],state['ys'],state['zs'])
        if self.data is not None:
            updates=state.get('_display_points', [state['point']] if state.get('point') is not None else [])
            for p in updates:
                index=tuple(p['index'])
                self.data['histograms'][index]=p['histogram'];self.data['complete'][index]=True
                if self.follow.isChecked():self.selected=index
        self.progress_bar.setValue(state.get('points',0))
        self.status.setText(f'{state.get("phase","")} · {state.get("points",0)}/{state.get("total",0)}\n{state.get("folder","")}'+(' · '+state['error'] if state.get('error') else ''))
        self.render();self.controls()

    def choose_coordinates(self):
        if self._loading or self.data is None:return
        self.selected=tuple(max(0,b.currentIndex()) for b in (self.view_z,self.view_y,self.view_x))
        self.follow.setChecked(False);self.render()

    def select_point(self,event):
        if self.data is None or event.inaxes is not self.map_ax or event.xdata is None or event.ydata is None:return
        self.selected=(self.selected[0],int(np.argmin(abs(self.data['y_um']-event.ydata))),int(np.argmin(abs(self.data['x_um']-event.xdata))))
        self.follow.setChecked(False);self.render()

    def select_maximum(self):
        if self.data is None or not self.data['complete'].any():return
        values=model.counts(self.data['histograms'],self.view_threshold.value(),self.view_channel.currentData(),self.data['complete'])
        self.selected=np.unravel_index(np.nanargmax(values),values.shape);self.follow.setChecked(False);self.render()

    def render(self):
        if self._loading:return
        threshold=self.view_threshold.value();self.threshold_ns.setText(f'≥ {threshold*1.25:g} ns')
        if self.data is None:
            self.map_ax.set(xlabel='X position (µm)',ylabel='Y position (µm)',title='Decay count heatmap')
            self.hist_ax.set(xlabel='PMT - SYNC (ns)',ylabel='Counts / bin',title='Select a measured position')
            self.figure.tight_layout();self.canvas.draw_idle();return
        d=self.data;iz,iy,ix=self.selected;xs=d['x_um'];ys=d['y_um'];channel=self.view_channel.currentData()
        values=model.counts(d['histograms'],threshold,channel,d['complete']);plane=values[iz]
        if self.image is None:
            dx=(xs[1]-xs[0])/2;dy=(ys[1]-ys[0])/2
            self.image=self.map_ax.imshow(np.ma.masked_invalid(plane),origin='lower',aspect='equal',extent=[xs[0]-dx,xs[-1]+dx,ys[0]-dy,ys[-1]+dy])
            self.colorbar=self.figure.colorbar(self.image,ax=self.map_ax,label='Decay counts')
            self.map_ax.set_anchor('C')
            self.marker=self.map_ax.plot([],[],'s',markersize=9,markerfacecolor='none',markeredgecolor='white')[0]
        self.image.set_data(np.ma.masked_invalid(plane));finite=plane[np.isfinite(plane)]
        self.image.set_clim(0,max(1,float(finite.max())) if finite.size else 1)
        self.marker.set_data([xs[ix]],[ys[iy]])
        z=f' · Z {d["z_um"][iz]:g} µm' if self.run_config['z_enabled'] else ''
        self.map_ax.set(xlabel='X position (µm)',ylabel='Y position (µm)',title=f'Decay ≥ {threshold*1.25:g} ns{z}')
        self.hist_ax.clear();self.hist_ax.set(xlabel='PMT - SYNC (ns)',ylabel='Counts / bin',title=f'X {xs[ix]:g} · Y {ys[iy]:g} µm{z}')
        if d['complete'][self.selected]:
            h=d['histograms'][self.selected];h=h.sum(axis=0) if channel=='sum' else h[channel]
            lower=self.run_config['decay']['SIGNAL_THRESHOLD'];t=np.arange(len(h))*1.25
            self.hist_ax.step(t[lower:],h[lower:],where='mid',color='#92a5bd')
            self.hist_ax.fill_between(t[threshold:],h[threshold:],step='mid',color='#69dccb',alpha=.55)
            self.hist_ax.axvline(threshold*1.25,color='#f3c46b',linestyle='--')
            self.selected_summary.setText(f'Decay: {values[self.selected]:,.0f} counts')
        else:self.selected_summary.setText('Not measured / incomplete point')
        for box,index in zip((self.view_z,self.view_y,self.view_x),self.selected):
            with QtCore.QSignalBlocker(box):box.setCurrentIndex(int(index))
        self.figure.tight_layout();self.canvas.draw_idle()

    def browse(self):
        path=W.QFileDialog.getExistingDirectory(self,'Decay Scan folder',self.directory.text())
        if path:self.directory.setText(path)

    def save_settings(self):
        try:
            from labremote.ui.mapping_persistence import persist
            persist(self);self.status.setText('Settings saved: '+str(model.path(self.number)))
        except Exception as exc:self.status.setText(str(exc))

    def load_settings(self):
        path,_=W.QFileDialog.getOpenFileName(self,'Load Decay Scan settings',str(model.path(self.number).parent),'JSON (*.json)')
        if path:
            try:self.populate(model.load(self.number,self.worker.name,path))
            except Exception as exc:self.status.setText(str(exc))

    def open_result(self):
        path,_=W.QFileDialog.getOpenFileName(self,'Open Decay Scan result',self.directory.text(),'Decay Scan (results.json)')
        if not path:return
        try:
            report,data=model.load_result(path);c=report['configuration']
            if c['scan']!=self.number:raise ValueError('Result belongs to another Decay Scan tab')
            self.run_id=None;self.initialize_result(c,data['x_um'],data['y_um'],data['z_um']);self.data=data
            self.progress_bar.setValue(int(data['complete'].sum()));self.status.setText(report['status']+' · '+str(Path(path).parent))
            self.render();self.controls()
        except Exception as exc:self.status.setText(str(exc))

    def save_image(self):
        path,_=W.QFileDialog.getSaveFileName(self,'Save current Decay Scan view',str(Path(self.directory.text())/'decay_scan_view.png'),'PNG (*.png)')
        if path:
            try:self.figure.savefig(path,dpi=160)
            except Exception as exc:self.status.setText(str(exc))

    def shutdown(self):
        for timer in self.findChildren(QtCore.QTimer):timer.stop()
