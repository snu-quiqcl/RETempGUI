"""Edit built-in Queue experiment conditions without touching their pin routes."""
from copy import deepcopy
import math
from PyQt5 import QtWidgets as W


class ExperimentParameters(W.QWidget):
    def __init__(self,parameters):
        super().__init__();self.fields={};self.types={};self.paths={}
        root=W.QVBoxLayout(self)
        note=W.QLabel('현재 Queue 항목의 실험 조건입니다. 입력·출력은 FPGA · 핀 설정 탭에서 지정합니다.')
        note.setWordWrap(True);root.addWidget(note)
        scroll=W.QScrollArea();scroll.setWidgetResizable(True);root.addWidget(scroll)
        body=W.QWidget();scroll.setWidget(body);form=W.QFormLayout(body)
        excluded={'aux_off','detector_count','schema_version','fpga_mapping','roles','mapping','phase_outputs','outputs','detector_nickname','trg_pin','pmt_pin','counter_pin','pmt','hardware_definition_module'}
        entries=[(key,(key,),value) for key,value in parameters.get('settings',{}).items()]
        labels={}
        self.clock_fields=set()
        if parameters.get('kind')=='QWPAlignTab':
            from labremote.experiments.qwp_align.config import fields,TIMES
            labels={key:TIMES.get(key,title) for key,title,*_ in fields(parameters['settings']['mode'])}
            self.clock_fields=set(TIMES)
            excluded.update(('experiment','chamber','mode','decay_pmt_count','readout_pmt_count'))
        if parameters.get('kind') in ('DecayScanTab','FiberAlignTab'):
            entries += [('decay.'+key,('decay',key),value) for key,value in parameters['settings']['decay'].items()]
        if parameters.get('kind')=='FiberAlignTab':
            from labremote.experiments.fiber_align.model import FIELDS
            from labremote.experiments.decay import config
            excluded.update(('experiment','chamber','mode','reference_tau_ns'))
            labels.update({key:spec[0] for key,spec in FIELDS.items()})
            labels.update({'decay.'+key:config.TIME_LABELS.get(key,title) for key,title,*_ in config.FIELDS})
            self.clock_fields={'decay.'+key for key in config.TIME_LABELS}
            c=parameters['settings']
            form.addRow(W.QLabel(c['chamber']+' Fiber Align · '+config.LABELS[c['decay']['mode']]))
        for key,path,value in entries:
            if path[-1] in excluded or type(value) not in (str,int,float,bool):continue
            widget=W.QCheckBox() if type(value) is bool else W.QLineEdit()
            self.fields[key]=widget;self.types[key]=type(value);self.paths[key]=path;form.addRow(labels.get(key,key),widget)
        self.populate(parameters)

    def populate(self,parameters):
        for key,widget in self.fields.items():
            value=parameters['settings']
            for part in self.paths[key]:value=value[part]
            if key in self.clock_fields:widget.setText(f'{value/100:.2f}')
            elif self.types[key] is bool:widget.setChecked(value)
            else:widget.setText(str(value))

    def parameters(self,base,validate=True):
        result=deepcopy(base)
        for key,widget in self.fields.items():
            kind=self.types[key]
            if key in self.clock_fields:
                if key.startswith('decay.'):
                    from labremote.experiments.decay.config import time_from_display
                    result['settings']['decay'][self.paths[key][-1]]=time_from_display(self.paths[key][-1],float(widget.text()))
                    continue
                from labremote.experiments.qwp_align.config import to_clocks
                result['settings'][key]=to_clocks(key,float(widget.text()))
                continue
            try:value=widget.isChecked() if kind is bool else kind(widget.text())
            except (ValueError,TypeError):raise ValueError(key+': 올바른 값을 입력하세요.')
            if kind is float and not math.isfinite(value):raise ValueError(key+': 유한한 숫자를 입력하세요.')
            target=result['settings']
            for part in self.paths[key][:-1]:target=target[part]
            target[self.paths[key][-1]]=value
        return result
