"""The same Rabi scan conditions form for standalone and saved Queue entries."""
from copy import deepcopy
from PyQt5 import QtCore, QtWidgets as W
from . import model


class ScanConditions(W.QWidget):
    def __init__(self, bindings=None, parent=None):
        super().__init__(parent)
        self.bindings = bindings; self.base_rabi = {}; self.fields = {}
        root = W.QVBoxLayout(self)
        group = W.QGroupBox('MW 주파수 Scan'); form = W.QFormLayout(group); root.addWidget(group)
        self.family = W.QComboBox()
        self.family.addItem('장비 종류 선택', None)
        for family, label in [('windfreak','Windfreak'),('sg384','SG384'),('anapico','AnaPico'),('dds4','DDS4')]:
            self.family.addItem(label, family)
        self.device = W.QComboBox(); self.channel = W.QComboBox()
        for title, widget in [('MW 장비 종류',self.family),('MW 장비',self.device),('MW 채널 / 출력',self.channel)]:
            form.addRow(title, widget)
        self.frequency_start = W.QLineEdit(); self.frequency_stop = W.QLineEdit(); self.step = W.QLineEdit()
        self.settle = W.QLineEdit(); self.clock = W.QLineEdit()
        for title, widget in [('Start (MHz)',self.frequency_start),('Stop (MHz)',self.frequency_stop),('Step (MHz)',self.step),
                              ('주파수 변경 후 대기 (ms)',self.settle),('DDS system clock (MHz)',self.clock)]:
            widget.setPlaceholderText('값 지정 필요'); form.addRow(title,widget)
        self.clock_label = form.labelForField(self.clock)
        self.preview = W.QLabel('주파수 범위를 지정하세요.'); self.preview.setWordWrap(True); form.addRow(self.preview)
        self.detector = W.QComboBox()
        for role in ('PMT','PMT2','SUM'):self.detector.addItem(model.rabi.detector_label(role),role)
        form.addRow('Rabi 피팅 검출값',self.detector)
        self.restore = W.QComboBox(); self.restore.addItem('완료·중단·오류 시 시작 전 주파수 복원',True); self.restore.addItem('마지막 적용 주파수 유지',False)
        form.addRow('종료 후 주파수',self.restore)
        note = W.QLabel('MW 출력 세기는 변경하지 않습니다. SG384 주파수는 N/BNC 공통입니다. Amplitude는 Rabi 피팅의 sin² 계수 A입니다.')
        note.setWordWrap(True);form.addRow(note)
        fixed = W.QGroupBox('주파수별 Rabi 조건'); fixed_form = W.QFormLayout(fixed); root.addWidget(fixed)
        self.chamber_label=W.QLabel();fixed_form.addRow('Chamber',self.chamber_label)
        for key,title,lo,hi,dec,step in model.rabi.FIELDS:
            field = W.QDoubleSpinBox() if dec else W.QSpinBox()
            if dec:field.setDecimals(dec)
            field.setRange(lo,hi);field.setSingleStep(step);field.setKeyboardTracking(False)
            self.fields[key] = field;fixed_form.addRow(title,field)
        self.family.currentIndexChanged.connect(self.rebuild)
        self.device.currentIndexChanged.connect(self.update_preview);self.channel.currentIndexChanged.connect(self.update_preview)
        for field in (self.frequency_start,self.frequency_stop,self.step,self.settle,self.clock):field.textChanged.connect(self.update_preview)
        self.rebuild()
        from labremote.ui.input_restore import bind_restore
        bind_restore(self.family,changed=self.rebuild)
        for field in (self.device,self.channel):bind_restore(field,after=(self.family,))
        for field in (self.family,self.device,self.channel,self.frequency_start,self.frequency_stop,self.step,self.settle,self.clock):
            bind_restore(field,finished=self.update_preview)

    def workers(self):
        return {(f,b.worker.name):b.worker for f,b in self.bindings().values()} if self.bindings else {}

    def refresh_devices(self):
        old = self.device.currentText(); family = self.family.currentData()
        names = sorted(n for f,n in self.workers() if f==family)
        if old and old not in names:names.append(old)
        if names != [self.device.itemText(i) for i in range(self.device.count())]:
            with QtCore.QSignalBlocker(self.device):
                self.device.clear(); self.device.addItems(names)
                if old:self.device.setCurrentText(old)

    def rebuild(self):
        with QtCore.QSignalBlocker(self.device):self.device.clear()
        self.refresh_devices()
        with QtCore.QSignalBlocker(self.channel):
            self.channel.clear()
            for channel in model.rf.CHANNELS.get(self.family.currentData(),()):self.channel.addItem(str(channel) or '단일 출력',channel)
        dds = self.family.currentData()=='dds4'
        self.clock.setVisible(dds);self.clock_label.setVisible(dds);self.update_preview()

    def axis(self):
        def number(field, name):
            try:value=float(field.text().strip())
            except ValueError:raise ValueError(name+' 값을 지정하세요.') from None
            return model.rf.number(value,name)
        a=number(self.frequency_start,'Start'); b=number(self.frequency_stop,'Stop'); d=number(self.step,'Step')
        axis=dict(family=self.family.currentData(),device=self.device.currentText(),channel=self.channel.currentData(),
                  parameter='frequency',start=a,stop=b,points=model.points_from_step(a,b,d),settle_s=number(self.settle,'대기 시간')/1000)
        if axis['family']=='dds4':axis['dds_clock_hz']=number(self.clock,'DDS clock')*1e6
        model.rf.axis_plan(axis)
        return axis

    def update_preview(self):
        try:
            axis=self.axis();self.preview.setText(f"{axis['points']} frequency points · "+model.rf.resolution_note(axis))
        except (KeyError,TypeError,ValueError) as exc:self.preview.setText(str(exc))

    def populate_rabi(self, c):
        self.base_rabi=deepcopy(c)
        self.chamber_label.setText(c['chamber'])
        for key,field in self.fields.items():field.setValue(c[key]*.01 if key in model.rabi.TIMES else c[key])
        if c.get('detector_count',1)==2:self.detector.setCurrentIndex(self.detector.findData('SUM'))
        else:self.detector.setCurrentIndex(self.detector.findData('PMT'))

    def populate(self, c):
        self.populate_rabi(c['rabi']);axis=c['mw']
        self.family.setCurrentIndex(self.family.findData(axis['family']))
        if self.device.findText(axis['device'])<0:self.device.addItem(axis['device'])
        self.device.setCurrentText(axis['device']);self.channel.setCurrentIndex(self.channel.findData(axis['channel']))
        for field,value in ((self.frequency_start,axis['start']),(self.frequency_stop,axis['stop']),
                            (self.step,(axis['stop']-axis['start'])/(axis['points']-1)),(self.settle,axis['settle_s']*1000)):
            field.setText(format(value,'.15g'))
        if axis['family']=='dds4':self.clock.setText(format(axis['dds_clock_hz']/1e6,'.15g'))
        self.detector.setCurrentIndex(self.detector.findData(c['detector']));self.restore.setCurrentIndex(self.restore.findData(c['restore']))
        self.update_preview()

    def value(self):
        c=deepcopy(self.base_rabi)
        if not c:raise ValueError('Rabi 조건·매핑을 먼저 불러오세요.')
        c.update({k:round(f.value()*100) if k in model.rabi.TIMES else f.value() for k,f in self.fields.items()})
        return dict(schema_version=1,experiment='rabi_scan',rabi=c,mw=self.axis(),detector=self.detector.currentData(),restore=self.restore.currentData())


class RabiScanParameters(ScanConditions):
    def parameters(self, base, validate=True):
        result=deepcopy(base);result['settings']=self.value();return result

    def populate(self, parameters):
        super().populate(parameters['settings'])
