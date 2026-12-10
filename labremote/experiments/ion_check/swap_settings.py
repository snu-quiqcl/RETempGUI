"""Shared standalone / Queue editor; files are loaded only on explicit selection."""
from copy import deepcopy
from pathlib import Path
from PyQt5 import QtWidgets as W
from .config import swap_defaults,validate_swap


def workers_from_bindings(provider):
    return {(family,bridge.worker.name):bridge.worker for family,bridge in (provider() if provider else {}).values()}


class SwapSettings(W.QGroupBox):
    def __init__(self,bindings_provider=None,parent=None):
        super().__init__('DAC swap',parent)
        self.provider=bindings_provider;self.entries={};self.snapshots={}
        root=W.QVBoxLayout(self)
        self.enabled=W.QCheckBox('Swap 후보 판정 시 DAC sequence 실행');root.addWidget(self.enabled)
        self.body=W.QWidget();root.addWidget(self.body);layout=W.QVBoxLayout(self.body)
        for ch in ('EA','EC'):
            box=W.QGroupBox(ch);form=W.QFormLayout(box);layout.addWidget(box)
            device=W.QComboBox();device.setEditable(True);device.addItem('dac_'+ch.lower())
            for (family,name),worker in workers_from_bindings(self.provider).items():
                if family=='dac' and device.findText(name)<0:device.addItem(name)
            form.addRow('실행 DAC',device)
            choose=W.QPushButton('Sequence 선택…');choose.clicked.connect(lambda _,ch=ch:self.choose(ch));form.addRow(choose)
            info=W.QLabel();info.setWordWrap(True);info.setTextInteractionFlags(info.textInteractionFlags()|1);form.addRow(info)
            ldac=W.QCheckBox('LDAC 사용');ldac.setChecked(True);form.addRow(ldac)
            from labremote.operation.dac.timing import SequenceOptions
            options=SequenceOptions()
            delay=W.QDoubleSpinBox();delay.setRange(0,1000);delay.setDecimals(3);delay.setValue(options.pre_ldac_ms)
            form.addRow('Sequence LDAC 대기 (ms)',delay)
            reuse=W.QCheckBox('SPI 설정 재사용');reuse.setChecked(True);form.addRow(reuse)
            self.entries[ch]=dict(device=device,info=info,ldac=ldac,delay=delay,reuse=reuse)
        note=W.QLabel('선택한 sequence 내용을 이 설정에 저장합니다. 원본 파일이나 DAC 창의 sequence가 바뀌어도 유지됩니다.\n'
                      'EA·EC 모두 후보: EA → EC → 재측정. 실패·중단: 변경한 DAC를 Ion Check 시작 전 전압으로 1회 Apply합니다.')
        note.setWordWrap(True);root.addWidget(note)
        self.enabled.toggled.connect(self.body.setEnabled)
        self.populate(swap_defaults())

    def populate(self,value):
        value=validate_swap(value)
        self.enabled.setChecked(value['enabled']);self.body.setEnabled(value['enabled'])
        for ch,fields in self.entries.items():
            entry=value[ch];self.snapshots[ch]=deepcopy(entry)
            fields['device'].setCurrentText(entry['device'])
            fields['ldac'].setChecked(entry['sequence'].get('use_ldac',True) if entry['sequence'] else True)
            from labremote.operation.dac.timing import SequenceOptions
            options=SequenceOptions.from_dict(entry['sequence_options'])
            fields['delay'].setValue(options.pre_ldac_ms);fields['reuse'].setChecked(options.reuse_spi_config)
            self.describe(ch)

    def describe(self,ch):
        entry=self.snapshots[ch];seq=entry['sequence']
        self.entries[ch]['info'].setText((f"{seq['name']} · {len(seq['rows'])} rows · {sum(row['hold_s'] for row in seq['rows']):g} s hold\n"
            +str(entry['source_path'] or '저장된 사본')) if seq else 'Sequence 미선택')

    def load_sequence(self,ch,path):
        from labremote.configuration.dac import DeviceConfig,load_config,DEFAULT_CONFIG_DIR
        from labremote.devices.dac.sequence import load_sequence
        name=self.entries[ch]['device'].currentText().strip()
        worker=next((w for (family,key),w in workers_from_bindings(self.provider).items()
                     if family=='dac' and key.casefold()==name.casefold()),None)
        description=getattr(worker,'description',None) or {}
        cfg=DeviceConfig.from_dict(description['configuration'],ch) if description.get('configuration') else load_config(DEFAULT_CONFIG_DIR/(ch+'.json'))
        seq=load_sequence(path,cfg,use_ldac=self.entries[ch]['ldac'].isChecked()).as_dict()
        self.snapshots[ch].update(sequence=seq,source_path=str(Path(path).resolve()))
        self.entries[ch]['ldac'].setChecked(seq['use_ldac']);self.describe(ch)

    def choose(self,ch):
        path,_=W.QFileDialog.getOpenFileName(self,ch+' swap sequence 선택',self.snapshots[ch]['source_path'],'DAC sequence (*.csv *.json)')
        if path:
            try:self.load_sequence(ch,path)
            except Exception as exc:W.QMessageBox.warning(self,'Sequence 확인',str(exc))

    def value(self,require_sequences=False):
        value=dict(enabled=self.enabled.isChecked())
        for ch,fields in self.entries.items():
            entry=deepcopy(self.snapshots[ch]);entry['device']=fields['device'].currentText().strip()
            entry['sequence_options']=dict(reuse_spi_config=fields['reuse'].isChecked(),pre_ldac_ms=fields['delay'].value())
            if entry['sequence'] is not None:entry['sequence']['use_ldac']=fields['ldac'].isChecked()
            value[ch]=entry
        return validate_swap(value,require_sequences=require_sequences)
