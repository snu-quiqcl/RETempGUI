"""Identical RE condition controls in experiment tabs and workflow editors."""
from PyQt5 import QtCore, QtWidgets
from .ion_guard import settings as guard_settings


class IonCheckFields(QtWidgets.QGroupBox):
    changed = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__('매 batch 시작·종료 Ion Check')
        form=QtWidgets.QFormLayout(self)
        self.enabled=QtWidgets.QCheckBox('EA → EC 검사 사용')
        form.addRow(self.enabled);self.fields={}
        for key,label in [('ea_us','EA 검사시간 (µs)'),('threshold_ea','EA threshold: 합산 counts >'),
                          ('ec_us','EC 검사시간 (µs)'),('threshold_ec','EC threshold: 합산 counts >')]:
            duration=key.endswith('_us')
            box=QtWidgets.QDoubleSpinBox() if duration else QtWidgets.QSpinBox()
            if duration:box.setDecimals(2);box.setSingleStep(.01)
            box.setRange(0 if duration else -1,10000 if duration else 131070)
            box.setValue(box.minimum());box.setSpecialValueText('설정 필요')
            box.setKeyboardTracking(False);box.valueChanged.connect(self.changed)
            self.fields[key]=box;form.addRow(label,box)
        note=QtWidgets.QLabel('PMTFA + PMTFC 합산 · 검사 중 MW/AOMM/AUX OFF\n'
            '동일 조건으로 시작·종료 검사 (exhausted 포함) · 종료 미통과 batch 데이터 폐기\n'
            '미통과: 출력 정리 → 현재 RE의 남은 batch 종료 → 다음 Queue 항목\n'
            '이 검사는 swap을 수행하지 않습니다.')
        note.setWordWrap(True);form.addRow(note)
        self.enabled.toggled.connect(self.refresh)
        self.refresh()

    def refresh(self,*_):
        for box in self.fields.values():box.setEnabled(self.enabled.isChecked())
        self.changed.emit()

    def populate(self,value):
        value=guard_settings(value)
        blockers=[QtCore.QSignalBlocker(w) for w in (self,self.enabled,*self.fields.values())]
        for key,box in self.fields.items():box.setValue(box.minimum() if value[key] is None else value[key])
        self.enabled.setChecked(value['enabled']);self.refresh()
        del blockers

    def value(self):
        return dict(enabled=self.enabled.isChecked(),**{
            key:None if box.value()==box.minimum() else box.value() for key,box in self.fields.items()})

def add_fields(form, config_module):
    basis=QtWidgets.QComboBox()
    basis.addItem('ZZ basis','zz');basis.addItem('MW detuned','mw_detuned')
    form.addRow('Measurement basis',basis)
    order=None
    if hasattr(config_module, 'READOUT_ORDERS'):
        order=QtWidgets.QComboBox()
        for pair in config_module.READOUT_ORDERS:
            order.addItem(' → '.join(pair).upper(), list(pair))
        form.addRow('State readout order',order)
    fields={}
    for key,label,lo,hi,decimals in config_module.FIELDS:
        box=QtWidgets.QDoubleSpinBox() if decimals else QtWidgets.QSpinBox()
        if decimals:box.setDecimals(decimals)
        box.setRange(lo,hi);box.setKeyboardTracking(False)
        if key.startswith('pi_'):box.setSingleStep(.02)
        elif key=='mirror_wait_ms':box.setSingleStep(.5)
        elif key.endswith('_us'):box.setSingleStep(.01)
        form.addRow(label,box);fields[key]=box
    ion_check=IonCheckFields();form.addRow(ion_check)
    return basis,fields,ion_check,order

def readout_note(experiment):
    if experiment=='entanglement_no_mirror':
        return ('순차 측정 · 상태 표기는 EA, EC 순서 · 동일한 PMT 2개 사용 · 각 챔버 합산값으로 판정\n'
                'EA/EC detection time·threshold 개별 설정 · CCD 출력 변경 없음')
    return 'EA·EC 동시 측정 · EA 전용 PMT 1개 + EC 전용 PMT 1개 · flip mirror 전환 사용'
