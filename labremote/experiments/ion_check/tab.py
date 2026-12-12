from labremote.ui.task_updates import subscribe as subscribe_results
from labremote.ui.change_refresh import ChangeRefresh
from labremote.devices.fpga.mapping import settings_path
from labremote.devices.fpga.mapping import bound_methods
from pathlib import Path
from PyQt5 import QtCore, QtWidgets
from labremote.api.devices import device_api
from labremote.data_paths import tab_data_directory
from labremote.experiments.ion_check import config


@bound_methods('ion_check', editor=True)
class IonCheckTab(QtWidgets.QWidget):
    def __init__(self,worker,parent=None):
        super().__init__(parent);self.worker=worker;self.host=parent;self.api=device_api(worker)
        self.run_id=None;self.samples=[];self.run_settings=None;self.fields={};self.mapping_fields={};self.latest_result=None
        root=QtWidgets.QVBoxLayout(self)
        self.note=QtWidgets.QLabel('');self.note.setWordWrap(True);root.addWidget(self.note)
        split=QtWidgets.QSplitter();root.addWidget(split,1)
        left_scroll=QtWidgets.QScrollArea();left_scroll.setWidgetResizable(True);left_scroll.setMinimumWidth(290);split.addWidget(left_scroll)
        self.settings_panel=QtWidgets.QWidget();left_scroll.setWidget(self.settings_panel);left=QtWidgets.QVBoxLayout(self.settings_panel)
        group=QtWidgets.QGroupBox('측정 설정');form=QtWidgets.QFormLayout(group);measurement_form=form;left.addWidget(group)
        self.fpga=QtWidgets.QLabel(worker.name);form.addRow('FPGA',self.fpga)
        buttons=QtWidgets.QHBoxLayout()
        for label,callback in [('불러오기',self.load),('저장',self.save)]:
            button=QtWidgets.QPushButton(label);button.clicked.connect(callback);buttons.addWidget(button)
        form.addRow(buttons)
        from labremote.ui.experiment_mapping import MappingEditor
        self.mapping_editor=MappingEditor(worker,'ion_check',config.defaults(),parent=self);left.addWidget(self.mapping_editor)
        self.mapping_editor.changed.connect(self.mapping_changed)
        form=measurement_form
        for key,label,lo,hi,value in [('exposure_us','노출 시간 (µs)',1,10000,1000),('settle_us','안정화 대기 (µs)',1,10000,100),
                                    ('threshold_a','Laser A threshold',0,65535,0),('threshold_b','Laser B threshold',0,65535,0),('threshold_c','Laser C threshold',0,65535,0)]:
            box=QtWidgets.QSpinBox();box.setRange(lo,hi);box.setValue(value)
            if key.startswith('threshold'):box.setSpecialValueText('미설정')
            box.setKeyboardTracking(False);self.fields[key]=box;form.addRow(label,box)
        text=QtWidgets.QLabel('밝음: count ≥ threshold\nSwap 해제 시 1회 측정은 threshold 없이도 가능합니다.');text.setWordWrap(True);form.addRow(text)
        group=QtWidgets.QGroupBox('자동 재확인 조건');form=QtWidgets.QFormLayout(group);left.addWidget(group)
        n=QtWidgets.QSpinBox();n.setRange(0,10000);n.setValue(1);self.fields['max_rechecks']=n;form.addRow('최대 재확인 횟수 N',n)
        for key,label,lo,hi,value in [('retry_delay_s','재측정 간격 (s)',0,3600,.1),('timeout_s','측정 timeout (s)',.1,600,5)]:
            box=QtWidgets.QDoubleSpinBox();box.setRange(lo,hi);box.setDecimals(2);box.setValue(value);box.setSingleStep(.1);box.setKeyboardTracking(False)
            self.fields[key]=box;(measurement_form if key=='timeout_s' else form).addRow(label,box)
        text=QtWidgets.QLabel('최초 측정 → 최대 N회 (필요한 swap → 재측정).\n정상 확인 시 즉시 종료합니다. N=0은 최초 측정만 합니다.');text.setWordWrap(True);form.addRow(text)
        from .swap_settings import SwapSettings
        self.swap_settings=SwapSettings(getattr(self.host,'_bindings',None),self);left.addWidget(self.swap_settings)
        self.directory=QtWidgets.QLineEdit(str(tab_data_directory(None,'ion_check')));left.addWidget(QtWidgets.QLabel('결과 저장 폴더'));left.addWidget(self.directory)
        choose=QtWidgets.QPushButton('폴더 선택');choose.clicked.connect(self.choose_folder);left.addWidget(choose);left.addStretch()
        right=QtWidgets.QWidget();split.addWidget(right);layout=QtWidgets.QVBoxLayout(right)
        row=QtWidgets.QHBoxLayout();layout.addLayout(row)
        self.once_button=QtWidgets.QPushButton('1회 확인');self.test_button=QtWidgets.QPushButton('최대 N회 재확인');self.stop_button=QtWidgets.QPushButton('중단')
        self.once_button.setToolTip('Swap 사용: 최초 측정 + 최대 1회 swap/재측정. Swap 해제: 최초 측정만.')
        for button in (self.once_button,self.test_button,self.stop_button):row.addWidget(button)
        self.once_button.clicked.connect(lambda:self.start('once'));self.test_button.clicked.connect(lambda:self.start('workflow'))
        self.stop_button.clicked.connect(self.stop)
        self.measurement=QtWidgets.QLabel('통신·측정: 대기 중');self.decision=QtWidgets.QLabel('이온 판정: —');self.dac=QtWidgets.QLabel('DAC swap: 대기 중')
        for label in (self.measurement,self.decision,self.dac):label.setWordWrap(True);layout.addWidget(label)
        self.count_labels={};self.state_labels={};self.count_groups={};row=QtWidgets.QHBoxLayout();layout.addLayout(row)
        for key,title in [('a','369A · EA 확인'),('b','369B · 170 확인'),('c','369C · EC 확인')]:
            group=QtWidgets.QGroupBox(title);box=QtWidgets.QVBoxLayout(group)
            count=QtWidgets.QLabel('— count');font=count.font();font.setPointSize(20);count.setFont(font)
            state=QtWidgets.QLabel('threshold 미설정');box.addWidget(count);box.addWidget(state);row.addWidget(group)
            self.count_labels[key]=count;self.state_labels[key]=state;self.count_groups[key]=group
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        self.figure=Figure(figsize=(7,2.7));self.axis=self.figure.subplots();self.canvas=FigureCanvasQTAgg(self.figure);layout.addWidget(self.canvas,1)
        self.history=QtWidgets.QTableWidget(0,7);self.history.setHorizontalHeaderLabels(['회차','시각','A','B','C','이온 판정','DAC'])
        self.history.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers);self.history.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents);self.history.horizontalHeader().setStretchLastSection(True)
        self.history.setMaximumHeight(230);layout.addWidget(self.history)
        self.status=QtWidgets.QLabel('시작·종료·정리 시 A/B/C·7GA/7GC ON, 2G·MW OFF');self.status.setWordWrap(True);layout.addWidget(self.status)
        split.setSizes([310,850])
        try:self.populate(config.load())
        except Exception as exc:self.populate(config.defaults());self.status.setText('설정 파일 확인: '+str(exc))
        self.result_updates=subscribe_results(self,worker,self.progress,'ION_CHECK')
        self.timer=ChangeRefresh(self,tasks=('ION_CHECK',), connections=('dac',));self.timer.timeout.connect(self.controls);self.timer.start(200)
        self.draw();self.controls()
        from labremote.ui.experiment_sidebar import install_settings_toggle
        self.settings_toggle=install_settings_toggle(split,left_scroll)

    def populate(self,c):
        c=config.validate(c)
        for key,box in self.fields.items():box.setValue(c[key] if c[key] is not None else 0)
        self.mapping_editor.set_settings(c)
        self.swap_settings.populate(c['swap'])
        self.mapping_changed()

    def mapping_changed(self,*_):
        mapping=self.mapping_editor.apply({})['mapping']
        text=' + '.join(str(mapping[k]) for k in ('pmt_1','pmt_2') if mapping[k])
        self.note.setText(f'측정 설정: {text} · A={mapping["laser_a"]}, B={mapping["laser_b"]}, C={mapping["laser_c"]}\n전체 냉각 ON → B → A+7GA → C+7GC → 전체 냉각 ON · 냉각: A/B/C·7GA/7GC ON, 2G·MW OFF')
        if hasattr(self,'axis'):self.draw()

    def value(self,require_thresholds=False):
        c=self.mapping_editor.apply(dict(schema_version=3,swap=self.swap_settings.value(),**{k:box.value() for k,box in self.fields.items()}))
        for key in ('threshold_a','threshold_b','threshold_c'):
            if c[key]==0:c[key]=None
        return config.validate(c,require_thresholds)

    def load(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Ion Check 설정 불러오기',str(config.ROOT),'JSON (*.json)')
        if path:
            try:self.populate(config.load(path));self.status.setText('설정 불러옴: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def save(self):
        path,_=QtWidgets.QFileDialog.getSaveFileName(self,'Ion Check 설정 저장',str(settings_path(config.ROOT/'ion_check.json')),'JSON (*.json)')
        if path:
            try:config.save(path,self.value());self.status.setText('설정 저장: '+path)
            except Exception as exc:self.status.setText(str(exc))

    def choose_folder(self):
        path=QtWidgets.QFileDialog.getExistingDirectory(self,'Ion Check 저장 폴더',self.directory.text())
        if path:self.directory.setText(path)

    def external_busy(self):
        return getattr(self.worker,'_fpga_owner',None) is not None

    def start(self,mode):
        try:
            guard=getattr(self.host,'_assert_workflow_ready',None)
            if guard is not None:guard()
            if not self.directory.text().strip():raise ValueError('저장 폴더를 선택하세요.')
            c=self.value(require_thresholds=mode=='workflow')
            from .swap_settings import workers_from_bindings
            handle=self.api.run_ion_check(settings=c,mode=mode,directory=self.directory.text(),workers=workers_from_bindings(getattr(self.host,'_bindings',None)))
            if handle.done.is_set() and handle.error:raise handle.error
            self.status.setText('Ion Check 시작 · '+('DAC swap 사용' if c['swap']['enabled'] else 'DAC swap 해제'))
        except Exception as exc:self.status.setText(str(exc))
        self.controls()

    def stop(self):
        self.api._stop_task(self.worker.ion_check_runner);self.status.setText('중단 중 · 출력 정리 완료를 기다립니다.')

    def progress(self,label,state):
        if label!='ION_CHECK':return
        if state.get('run_id')!=self.worker.ion_check_runner.state.get('run_id'):return
        redraw=False
        if self.run_id!=state['run_id']:
            self.run_id=state['run_id'];self.samples=[];self.history.setRowCount(0);self.latest_result=None
            self.run_settings=state.get('settings');self.measurement.setText('통신·측정: 실행 중');self.decision.setText('이온 판정: —')
            self.dac.setText('DAC swap: 준비 중' if (self.run_settings or {}).get('swap',{}).get('enabled') else 'DAC swap: 해제')
            for key in 'abc':self.count_labels[key].setText('— count');self.state_labels[key].setText('측정 대기')
            redraw=True
        if state.get('settings'):self.run_settings=state['settings']
        incoming=state.get('_display_samples')
        if incoming is None:
            result=state.get('result')
            incoming=result.get('samples') if result else None
        if incoming is None:
            sample=state.get('sample')
            incoming=[*self.samples,sample] if sample and (not self.samples or sample['attempt']>self.samples[-1]['attempt']) else self.samples
        if incoming and list(incoming)!=self.samples:
            self.samples=list(incoming);sample=self.samples[-1]
            self.measurement.setText('통신·측정: 측정값 수신 완료')
            self.decision.setText('이온 판정: '+config.LABELS[sample['decision']])
            for key in 'abc':
                self.count_labels[key].setText(str(sample['counts'][key])+' count')
                bright=sample['bright'][key];threshold=self.run_settings['threshold_'+key]
                self.state_labels[key].setText(('미판정' if bright is None else '밝음' if bright else '어두움')+f' · threshold {threshold if threshold is not None else "미설정"}')
            self.history.setRowCount(len(self.samples))
            for row,sample in enumerate(self.samples):
                values=[sample['attempt'],sample['measured_at'].split('T')[-1],*[sample['counts'][k] for k in 'abc'],config.LABELS[sample['decision']],' → '.join(sample.get('dac',[])) or '미실행']
                for col,value in enumerate(values):self.history.setItem(row,col,QtWidgets.QTableWidgetItem(str(value)))
            self.history.scrollToBottom();redraw=True
        result=state.get('result')
        event=state.get('dac_event')
        if event:self.dac.setText(f"DAC: {str(event['round'])+'회 · ' if event['round'] is not None else ''}{event['chamber']} · {event['status']}")
        if result:
            self.latest_result=result
            self.measurement.setText('통신·측정: '+('정상 완료' if result['measurement_status']=='completed' else '중단' if result['status']=='cancelled' else '오류'))
            self.status.setText(f"{result['status']} · {result['reason']} · 출력 정리: {result['cleanup_status']}\n{result['folder']}")
            dac=result['dac'];restored=dac['restoration']
            self.dac.setText('DAC: '+('swap 해제' if not dac['enabled'] else
                ' / '.join(ch+' 시작 전 전압 복원 '+v['status'] for ch,v in restored.items()) if restored else
                'swap 완료 · 최종 전압 유지' if dac['events'] else 'swap 미실행'))
        elif state.get('error'):
            self.measurement.setText('통신·측정: 오류');self.status.setText(state['error'])
        if redraw:self.draw()

    def draw(self):
        self.axis.clear()
        c=self.run_settings or self.mapping_editor.apply({})
        mapping=c.get('mapping',config.default_mapping())
        for key,color in [('a','#2874bd'),('b','#c58020'),('c','#8762ba')]:
            self.count_groups[key].setTitle(f'Laser {key.upper()} · {mapping["laser_"+key]}')
            self.axis.plot([s['attempt'] for s in self.samples],[s['counts'][key] for s in self.samples],'.-',color=color,label=key.upper()+': '+str(mapping['laser_'+key]))
            threshold=(self.run_settings or {}).get('threshold_'+key)
            if threshold is not None:self.axis.axhline(threshold,color=color,linestyle='--',alpha=.6)
        self.axis.set(xlabel='Measurement',ylabel=' + '.join(config.pmt_names(c))+' counts');self.axis.grid(alpha=.2);self.axis.legend(loc='upper right');self.figure.tight_layout();self.canvas.draw_idle()

    def controls(self):
        worker=self.worker;running=self.still_running()
        busy=worker.has_requests() or worker.waveform_runner.running() or any(t.running() for t in worker._background_tasks)
        ready=worker.ps is not None and not worker.connection_error and not getattr(worker,'_closing',False)
        self.once_button.setEnabled(ready);self.test_button.setEnabled(ready);self.stop_button.setEnabled(running)
        self.settings_panel.setEnabled(True)

    def still_running(self):return self.worker.ion_check_runner.running()
    def shutdown(self):self.timer.stop();self.api._stop_task(self.worker.ion_check_runner)
