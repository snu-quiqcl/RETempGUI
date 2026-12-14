"""One nickname-only mapping table for standalone experiments and Queue."""
from copy import deepcopy
from PyQt5 import QtCore, QtWidgets as W
from labremote.devices.fpga import routing
from labremote.devices.fpga.mapping import PINS, capability
from .pin_selector import PinSelector
from labremote.devices.fpga.auxiliary import EXPERIMENTS as AUX_EXPERIMENTS

class MappingEditor(W.QGroupBox):
    """Own one selector per route until this editor is destroyed.

    Experiment views may retain selectors in roles/channel/phase lists. Reloads
    update those same objects; optional routes hide their rows instead of
    destroying widgets. ``choices`` contains only currently active routes.
    """
    changed=QtCore.pyqtSignal()
    def __init__(self,worker,experiment,c=None,mode=None,parent=None):
        super().__init__('이 실험의 FPGA 역할 매핑',parent)
        self.worker,self.experiment,self.mode=worker,experiment,mode
        self._settings={};self.choices={};self._loading=False
        self._selectors={};self._rows={}
        root=W.QVBoxLayout(self)
        self.options=W.QHBoxLayout();root.addLayout(self.options)
        self.optional={}
        self.auxiliary_panel=None
        self.qwp_counts={}
        if experiment=='qwp_align':
            detectors=W.QFormLayout()
            root.insertLayout(0,detectors)
            for key,role,title in [('decay_pmt_count','PMT2','Decay PMT'),
                                   ('readout_pmt_count','READOUT2','형광 판독 PMT')]:
                if role=='READOUT2' and (c or {}).get('mode',mode)!='readout':continue
                box=W.QComboBox()
                box.addItem('1개',1)
                box.addItem('2개 · 하나 이상 검출' if role=='PMT2' else '2개 · 동시 판독 및 합산',2)
                box.setProperty('persistInput',False)
                self.qwp_counts[key]=(box,('roles',role))
                detectors.addRow(title,box)
                box.currentIndexChanged.connect(self.qwp_detectors_changed)
        if experiment in ('rabi','spam'):
            self.detector_count=W.QComboBox()
            self.detector_count.addItem('PMT 1개',1);self.detector_count.addItem('PMT 2개',2)
            self.detector_count.setProperty('persistInput',False)
            self.options.addWidget(W.QLabel('검출기'));self.options.addWidget(self.detector_count)
            self.detector_count.currentIndexChanged.connect(self.detectors_changed)
        optional = ([('PMT2',('mapping','pmt_2'))] if experiment=='ion_check' else
                    [('AUX1',('roles','AUX1')),('AUX2',('roles','AUX2'))] if experiment in ('decay','qwp_align') else [])
        if experiment in AUX_EXPERIMENTS:
            optional.append(('AUX',('fpga_mapping' if experiment.startswith('entanglement') else 'roles','AUX')))
        for role,path in optional:
            box=W.QCheckBox(role+' 사용');box.setProperty('persistInput',False)
            self.optional[role]=(box,path);self.options.addWidget(box)
            box.toggled.connect(lambda enabled,role=role:self.option_changed(role,enabled))
        self.table=W.QTableWidget(0,5)
        self.table.setProperty('persistInput',False)
        self.table.setHorizontalHeaderLabels(['시퀀서 역할','UI 닉네임','물리 핀','기능','사용 단계'])
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        for i in range(5):self.table.horizontalHeader().setSectionResizeMode(i,W.QHeaderView.Stretch if i==1 else W.QHeaderView.ResizeToContents)
        root.addWidget(self.table)
        if 'AUX' in self.optional:
            self.auxiliary_panel=W.QGroupBox('AUX 제어')
            self.auxiliary_layout=W.QVBoxLayout(self.auxiliary_panel)
            checkbox,_=self.optional['AUX']
            self.options.removeWidget(checkbox);self.auxiliary_layout.addWidget(checkbox)
            self.aux_off=W.QComboBox();self.aux_off.setProperty('persistInput',False)
            for label,value in [('MW + Detection OFF','both'),('MW 구간만 OFF','mw'),('Detection 구간만 OFF','detection')]:self.aux_off.addItem(label,value)
            self.auxiliary_layout.addWidget(self.aux_off)
            self.aux_off.currentIndexChanged.connect(lambda *_:self.changed.emit() if not self._loading else None)
            description=W.QLabel('선택 구간만 OFF / 냉각·초기화 및 종료·중단 시 ON\n'
                                 'Ramsey MW: 첫 π/2 → 자유진화 → 두 번째 π/2\n'
                                 'RE Detection: state readout + 시작·종료 Ion Check')
            description.setWordWrap(True);self.auxiliary_layout.addWidget(description)
            root.addWidget(self.auxiliary_panel)
        note=W.QLabel('물리 핀은 FPGA 공통 설정에서 관리합니다. 이 표는 역할과 UI 닉네임의 연결만 저장합니다.')
        note.setWordWrap(True);root.addWidget(note)
        if c is not None:self.set_settings(c)

    def detectors_changed(self):
        if self._loading:return
        c=self.apply(self._settings)
        routing.put(c,('roles','PMT2'),self._selectors[('roles','PMT2')].route())
        self.set_settings(c);self.changed.emit()

    def qwp_detectors_changed(self):
        if self._loading:return
        c=self.apply(self._settings)
        for _,path in self.qwp_counts.values():
            routing.put(c,path,self._selectors[path].route())
        self.set_settings(c)
        self.changed.emit()

    def option_changed(self,role,enabled):
        if self._loading:return
        c=self.apply(self._settings);path=self.optional[role][1]
        if not enabled:routing.put(c,path,None)
        self.set_settings(c,options={role:enabled});self.changed.emit()

    def set_settings(self,c,*,mode=None,options=None):
        if mode is not None:self.mode=mode
        self._loading=True
        try:
            self._settings=routing.normalize(c,self.experiment,self.mode,self.worker.profile)
            for key,(box,_) in self.qwp_counts.items():
                with QtCore.QSignalBlocker(box):
                    box.setCurrentIndex(box.findData(c.get(key,1)))
            if self.auxiliary_panel is not None:
                from labremote.devices.fpga.auxiliary import off_mode
                with QtCore.QSignalBlocker(self.aux_off):self.aux_off.setCurrentIndex(self.aux_off.findData(off_mode(c)))
            if self.experiment in ('rabi','spam'):
                with QtCore.QSignalBlocker(self.detector_count):
                    self.detector_count.setCurrentIndex(self.detector_count.findData(c.get('detector_count',1)))
            for role,(box,path) in self.optional.items():
                active=routing.get(c,path) is not None if role=='AUX' else bool(routing.get(c,path))
                with QtCore.QSignalBlocker(box):box.setChecked((options or {}).get(role,active))
            if self.auxiliary_panel is not None:self.aux_off.setEnabled(self.optional['AUX'][0].isChecked())
            specs=routing.routes(self.experiment,self._settings,self.mode,all_fields=True)
            selected=routing.routes(self.experiment,self._settings,self.mode)
            for r in specs:
                if r.role in self.optional and self.optional[r.role][0].isChecked() and r.path not in [x.path for x in selected]:selected.append(r)
            for spec in specs:
                box=self._selectors.get(spec.path)
                if spec.role=='AUX':
                    if box is None:
                        box=PinSelector(self.worker,self.experiment,input_pin=False,feature='output')
                        self._selectors[spec.path]=box
                        self.auxiliary_layout.addWidget(box)
                        box.routeChanged.connect(lambda path=spec.path:self._route_changed(path))
                    with QtCore.QSignalBlocker(box):
                        box.worker=self.worker;box.refresh()
                        box.setCurrentText(routing.get(self._settings,spec.path))
                    box.setEnabled(self.optional['AUX'][0].isChecked())
                    continue
                if box is None:
                    row=self.table.rowCount();self.table.insertRow(row)
                    box=PinSelector(self.worker,self.experiment,input_pin='output' not in spec.feature,
                                    feature=spec.feature,raw_names=self.experiment in ('phase_shifter','scan'))
                    self._selectors[spec.path]=box;self._rows[spec.path]=row
                    self.table.setCellWidget(row,1,box)
                    for col in (0,2,3,4):self.table.setItem(row,col,W.QTableWidgetItem())
                    box.routeChanged.connect(lambda path=spec.path:self._route_changed(path))
                row=self._rows[spec.path]
                # No signals escape while a settings document is being applied.
                with QtCore.QSignalBlocker(box):
                    box.worker=self.worker
                    box.feature=spec.feature;box.input_pin='output' not in spec.feature
                    box.refresh()
                    box.setCurrentText(routing.get(self._settings,spec.path))
                self.table.item(row,0).setText('PMT1' if self.experiment in ('rabi','spam') and spec.role=='PMT' else spec.role)
                if self.experiment=='qwp_align' and spec.role=='READOUT':
                    self.table.item(row,0).setText('READOUT1')
                if self.experiment=='entanglement' and spec.role in ('PMTFA','PMTFC'):
                    self.table.item(row,0).setText('EA readout PMT' if spec.role=='PMTFA' else 'EC readout PMT')
                if self.experiment=='entanglement_no_mirror' and spec.role in ('PMTFA','PMTFC'):
                    self.table.item(row,0).setText('Readout PMT 1' if spec.role=='PMTFA' else 'Readout PMT 2')
                self.table.item(row,4).setText(spec.use)
                self._route_changed(spec.path)
            self.choices.clear()
            self.choices.update((spec.path,self._selectors[spec.path]) for spec in selected)
            for path,row in self._rows.items():self.table.setRowHidden(row,path not in self.choices)
            self.table.setMinimumHeight(min(500,max(100,len(selected)*34+36)))
        finally:self._loading=False

    def _route_changed(self,path):
        if path not in self._rows:
            if not self._loading and path in self.choices:self.changed.emit()
            return
        row=self._rows[path];pin=self._selectors[path].currentData()
        self.table.item(row,2).setText(pin if pin in PINS else '미지정')
        self.table.item(row,3).setText(capability(pin) if pin in PINS else '')
        if not self._loading and path in self.choices:self.changed.emit()

    def apply(self,c):
        result=deepcopy(c)
        if self.auxiliary_panel is not None:result['aux_off']=self.aux_off.currentData()
        # Inactive selections survive a mode/option change but are not validated.
        for spec in routing.routes(self.experiment,self._settings,self.mode,all_fields=True):
            routing.put(result,spec.path,routing.get(self._settings,spec.path))
        for path,box in self.choices.items():routing.put(result,path,box.route())
        for key,(box,path) in self.qwp_counts.items():
            result[key]=box.currentData()
            if result[key]==1:routing.put(result,path,None)
        if self.experiment in ('rabi','spam'):
            result['detector_count']=self.detector_count.currentData()
            # Keep the hidden selector alive, but an inactive PMT is never run.
            if result['detector_count']==1:routing.put(result,('roles','PMT2'),None)
        for role,(box,path) in self.optional.items():
            if not box.isChecked():routing.put(result,path,None)
            elif role=='AUX' and not routing.get(result,path):routing.put(result,path,'')
        return result

    def validate(self,c):
        routing.validate(self.apply(c),self.experiment,self.mode)
