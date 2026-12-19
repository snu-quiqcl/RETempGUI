from labremote.devices.fpga.mapping import editing_settings
from labremote.ui.responsive import ScrollTabs
"""Queue-only parameter editor. Editing never connects to an instrument."""
import json
from copy import deepcopy
from pathlib import Path
from PyQt5 import QtCore, QtWidgets
from labremote.experiments.entanglement import config
from labremote.runtime.workflow_queue import freeze_job, validate_plan


class EntanglementParameters(QtWidgets.QWidget):
    @editing_settings()
    def __init__(self, parent=None, config_module=config):
        super().__init__(parent)
        self.config_module=config_module
        layout=QtWidgets.QVBoxLayout(self)
        bar=QtWidgets.QHBoxLayout();layout.addLayout(bar)
        self.load_button=QtWidgets.QPushButton('설정 파일 불러오기…')
        self.saved_button=QtWidgets.QPushButton('저장된 실험 설정 불러오기')
        bar.addWidget(self.load_button);bar.addWidget(self.saved_button);bar.addStretch()
        self.info=QtWidgets.QLabel('이 항목에 설정 사본을 저장합니다. 다른 Queue 항목에는 영향을 주지 않습니다.')
        self.info.setWordWrap(True);layout.addWidget(self.info)
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);layout.addWidget(scroll,1)
        body=QtWidgets.QWidget();scroll.setWidget(body);grid=QtWidgets.QGridLayout(body)
        form=QtWidgets.QFormLayout();grid.addLayout(form,0,0)
        self.fpga=QtWidgets.QLineEdit('fpga_local');form.addRow('FPGA 장비',self.fpga)
        from labremote.experiments.entanglement.parameters import add_fields,readout_note
        self.basis,self.fields,self.ion_check,self.readout_order=add_fields(form,self.config_module)
        experiment='entanglement_no_mirror' if self.config_module.__name__.endswith('entanglement_no_mirror.config') else 'entanglement'
        note=QtWidgets.QLabel(readout_note(experiment));note.setWordWrap(True);layout.addWidget(note)
        self.summary=QtWidgets.QLabel();self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.basis.currentIndexChanged.connect(self.update_summary)
        self.ion_check.changed.connect(self.update_summary)
        for field in self.fields.values():field.valueChanged.connect(self.update_summary)
        self.populate({'fpga':'fpga_local','settings':self.config_module.defaults()})

    @editing_settings()
    def populate(self,parameters):
        if not isinstance(parameters,dict):raise ValueError('Parameters must be a JSON object')
        settings=self.config_module.validate(parameters['settings'])
        name=parameters.get('fpga','fpga_local')
        if not isinstance(name,str) or not name.strip():raise ValueError('FPGA 장비 이름을 입력하세요.')
        self.fpga.setText(name)
        self.ion_check.populate(settings['ion_check'])
        if self.readout_order is not None:
            self.readout_order.setCurrentIndex(self.config_module.READOUT_ORDERS.index(tuple(settings['readout_order'])))
        blockers=[QtCore.QSignalBlocker(field) for field in self.fields.values()]
        blockers.append(QtCore.QSignalBlocker(self.basis))
        for key,field in self.fields.items():field.setValue(settings[key])
        self.basis.setCurrentIndex(self.basis.findData(settings['basis']))
        del blockers
        self.update_summary()

    @editing_settings()
    def parameters(self,base,validate=True):
        value=deepcopy(base)
        value['fpga']=self.fpga.text().strip()
        settings=dict(schema_version=1,basis=self.basis.currentData(),
                      ion_check=self.ion_check.value(),
                      **{key:field.value() for key,field in self.fields.items()})
        if self.readout_order is not None:
            settings['experiment']='entanglement_no_mirror'
            settings['readout_order']=self.readout_order.currentData()
        if 'fpga_mapping' in base.get('settings',{}):settings['fpga_mapping']=deepcopy(base['settings']['fpga_mapping'])
        if validate:
            if not value['fpga']:raise ValueError('FPGA 장비 이름을 입력하세요.')
            settings=self.config_module.validate(settings)
        value['settings']=settings
        return value

    @editing_settings()
    def update_summary(self,*_):
        mw=self.basis.currentData()=='mw_detuned'
        for key in ('detuning_hz','phase_magnitude_deg','pi_ea_us','pi_ec_us'):self.fields[key].setEnabled(mw)
        try:
            c=self.parameters({},validate=True)['settings']
            note=f"Workflow 1회 = {c['batches']:,} batches · 최대 {self.config_module.nominal_trials(c):,} attempts / batch"
            if mw:
                p=self.config_module.phase_values(c)
                note+=f"\n펄스 시작 시간차 {p['start_gap_us']:.2f} µs · 상대 위상 변화 {p['drive_phase_deg']:.3f}°"
            else:note+='\nZZ: 분석 MW 펄스를 사용하지 않습니다.'
            self.summary.setText(note+'\nRF/MW 주파수·출력은 별도 설정합니다. 그룹 반복 N과 batches는 별개입니다.')
        except Exception as exc:self.summary.setText('설정 확인: '+str(exc))


class IonCheckParameters(QtWidgets.QWidget):
    """Queue settings using the same channel choices and validation as IonCheckTab."""
    @editing_settings()
    def __init__(self,bindings_provider=None):
        super().__init__()
        from labremote.experiments.ion_check import config as ion
        self.fields={};self.mapping_fields={}
        layout=QtWidgets.QVBoxLayout(self);bar=QtWidgets.QHBoxLayout();layout.addLayout(bar)
        self.load_button=QtWidgets.QPushButton('설정 파일 불러오기…');self.saved_button=QtWidgets.QPushButton('저장된 Ion Check 설정 불러오기')
        bar.addWidget(self.load_button);bar.addWidget(self.saved_button);bar.addStretch()
        self.info=QtWidgets.QLabel('이 Queue 항목에 설정 사본을 저장합니다. Ion Check 탭의 저장 설정은 변경하지 않습니다.');self.info.setWordWrap(True);layout.addWidget(self.info)
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);layout.addWidget(scroll)
        body=QtWidgets.QWidget();scroll.setWidget(body);form=QtWidgets.QFormLayout(body)
        self.fpga=QtWidgets.QLineEdit('fpga_local',self);self.fpga.hide()
        for key,label,lo,hi in [('exposure_us','노출 시간 (µs)',1,10000),('settle_us','안정화 대기 (µs)',1,10000),('threshold_a','Laser A threshold',0,65535),('threshold_b','Laser B threshold',0,65535),('threshold_c','Laser C threshold',0,65535),('max_rechecks','최대 재확인 횟수 N (최초 제외)',0,10000),('retry_delay_s','재측정 간격 (s)',0,3600),('timeout_s','측정 timeout (s)',.1,600)]:
            box=QtWidgets.QDoubleSpinBox() if key.endswith('_s') else QtWidgets.QSpinBox();box.setRange(lo,hi);box.setKeyboardTracking(False)
            if key.endswith('_s'):box.setDecimals(2);box.setSingleStep(.1)
            if key.startswith('threshold'):box.setSpecialValueText('미설정')
            self.fields[key]=box;form.addRow(label,box)
        note=QtWidgets.QLabel('최초 측정 → 최대 N회 (필요한 swap → 재측정). 정상 확인 시 즉시 종료합니다.\n이전 설정은 총 측정 횟수를 유지하도록 N을 변환합니다.\n시작·종료·정리: 선택한 A/B/C 및 7GA/7GC ON, 2G·MW OFF.');note.setWordWrap(True);form.addRow(note)
        from labremote.experiments.ion_check.swap_settings import SwapSettings
        self.swap_settings=SwapSettings(bindings_provider,self);form.addRow(self.swap_settings)
        self.populate({'settings':ion.defaults()})

    @editing_settings()
    def populate(self,parameters):
        from labremote.experiments.ion_check import config as ion
        c=ion.validate(parameters['settings']);name=parameters.get('fpga','fpga_local')
        if not isinstance(name,str) or not name.strip():raise ValueError('FPGA 장비 이름을 입력하세요.')
        self.fpga.setText(name)
        for key,box in self.fields.items():box.setValue(c[key] if c[key] is not None else 0)
        self.route_values=deepcopy(c['mapping']);self.fixed_routes=deepcopy(c.get('fpga_mapping',{}))
        self.swap_settings.populate(c['swap'])

    @editing_settings()
    def parameters(self,base,validate=True):
        from labremote.experiments.ion_check import config as ion
        value=deepcopy(base);value['fpga']=self.fpga.text().strip()
        c=dict(schema_version=3,swap=self.swap_settings.value(require_sequences=validate),mapping=deepcopy(self.route_values),**{k:b.value() for k,b in self.fields.items()})
        if self.fixed_routes:c['fpga_mapping']=deepcopy(self.fixed_routes)
        for k in ('threshold_a','threshold_b','threshold_c'):
            if c[k]==0:c[k]=None
        if validate:
            if not value['fpga']:raise ValueError('FPGA 장비 이름을 입력하세요.')
            c=ion.validate(c,require_thresholds=True)
        value['settings']=c;return value


class MonitorSettings(QtWidgets.QWidget):
    def __init__(self,job):
        super().__init__()
        from labremote.runtime.monitor_config import settings
        value=settings(job);form=QtWidgets.QFormLayout(self)
        self.kind=QtWidgets.QComboBox()
        from labremote.runtime.monitor_config import LABELS
        for key,label in LABELS.items():
            if key!='ent' or value['kind']=='ent':self.kind.addItem(label,key)
        self.kind.setCurrentIndex(self.kind.findData(value['kind']))
        self.title=QtWidgets.QLineEdit(value['title']);self.title.setPlaceholderText('비워 두면 Workflow 이름 사용')
        self.view=QtWidgets.QComboBox();self.view.addItem('그룹 누적','cumulative');self.view.addItem('최신 회차','latest')
        self.view.setCurrentIndex(self.view.findData(value['view']))
        form.addRow('모니터 종류',self.kind);form.addRow('탭 이름',self.title);form.addRow('기본 표시',self.view)
        note=QtWidgets.QLabel('Queue 항목별로 독립된 탭을 만듭니다. 선택한 그룹 안에서 누적하며, 서로 다른 RE 설정은 분리합니다. 모니터 설정은 실험 실행 조건을 바꾸지 않습니다.')
        note.setWordWrap(True);form.addRow(note)

    def value(self):
        from labremote.runtime.monitor_config import validate
        return validate(dict(kind=self.kind.currentData(),title=self.title.text().strip(),view=self.view.currentData()))


class WorkflowJobDialog(QtWidgets.QDialog):
    @editing_settings()
    def __init__(self,job,parent=None,*,bindings_provider=None):
        super().__init__(parent)
        from .widgets.input_wheel import install_input_wheel_guard
        install_input_wheel_guard()
        # The Queue job owns this draft; global form restoration must not overwrite it.
        self.setProperty('persistInput',False)
        self.job=deepcopy(job);self.base=deepcopy(job['parameters']);self.previous_tab=0
        self.bindings_provider=bindings_provider
        migration_note=''
        if Path(job['filename']).name in ('ion_check_workflow.py','queue_ion_check.py','ion_checks.py','ion_check.py'):
            from labremote.experiments.ion_check.workflow import parameters as ion_parameters
            if self.base:self.base=ion_parameters(self.base)
            if 'run_ion_check' not in job['source']:
                replacement=freeze_job(Path(__file__).resolve().parents[1]/'workflow/ion_checks.py')
                self.job.update(filename=replacement['filename'],source=replacement['source'],sha256=replacement['sha256'])
                job=self.job
                migration_note='이전 Ion Check 실행 코드를 공통 실행부로 갱신합니다. 적용하면 sequence 사본과 함께 저장하며, 취소하면 원본을 유지합니다.'
            self.job['parameters']=deepcopy(self.base);job=self.job
        if Path(job['filename']).name in ('re_setup.py','spam_setup.py'):
            from labremote.runtime.setup_workflow import migrate_legacy
            self.base=migrate_legacy(Path(job['filename']).name,self.base)
            replacement=freeze_job(Path(__file__).resolve().parents[1]/'workflow/setup.py')
            self.job.update(filename=replacement['filename'],source=replacement['source'],sha256=replacement['sha256'])
            job=self.job
            migration_note='기존 설정을 범용 setup으로 변환했습니다. 적용하면 같은 이름의 Queue 항목에 저장합니다. 취소하면 변경하지 않습니다.'
        from labremote.runtime.workflow_ui import editor_kind,spam_uses_chamber_settings
        kind=editor_kind(job['source'])
        # Compatibility for frozen Queue sources created before declarations existed.
        if kind is None:
            kind={'queue_entanglement.py':'entanglement','re.py':'entanglement','ion_checks.py':'ion','ion_check.py':'ion','queue_ion_check.py':'ion','ion_check_workflow.py':'ion','spam.py':'spam'}.get(Path(job['filename']).name)
        if self.base.get('kind')=='PhaseHoldTab':kind='phase_hold'
        if self.base.get('kind')=='IonCheckTab':kind='ion'
        from labremote.runtime.re_workflows import experiment
        kind=experiment(job) or kind
        self.kind=kind
        self.spam_migration=kind=='spam' and spam_uses_chamber_settings(job['source'])
        if self.spam_migration:
            migration_note='이전 SPAM 코드가 저장된 항목입니다. 변수 한 세트와 현재 Python 소스로 갱신해 적용합니다. 항목 이름은 자유롭게 지정하세요. 취소하면 원본은 유지됩니다.'
        profile_error=''
        self.setWindowTitle('Queue 항목 편집');self.resize(1000,860)
        layout=QtWidgets.QVBoxLayout(self);form=QtWidgets.QFormLayout();layout.addLayout(form)
        self.name=QtWidgets.QLineEdit(job['name']);self.repeat=QtWidgets.QSpinBox();self.repeat.setRange(1,10000);self.repeat.setValue(job['repeat'])
        self.policy=QtWidgets.QComboBox();self.policy.addItems(['stop','skip']);self.policy.setCurrentText(job['on_failure'])
        form.addRow('이름',self.name);form.addRow('반복',self.repeat);form.addRow('실패 시',self.policy)
        from labremote.runtime.workflow_queue import target_fpga
        self.original_fpga=target_fpga(job)
        self.fpga_target=QtWidgets.QComboBox();self.fpga_target.addItem('FPGA 미사용',None)
        if bindings_provider is not None:
            for family,bridge in bindings_provider().values():
                if family=='fpga' and bridge.worker.ps is not None and not bridge.worker.connection_error and not bridge.worker._closing:
                    self.fpga_target.addItem(bridge.worker.profile.alias+' · '+bridge.worker.name,bridge.worker.name)
        if self.original_fpga and self.fpga_target.findData(self.original_fpga)<0:
            self.fpga_target.addItem(self.original_fpga+' · 연결 끊김',self.original_fpga)
        self.fpga_target.setCurrentIndex(max(0,self.fpga_target.findData(self.original_fpga)))
        self.refresh_mapping=QtWidgets.QCheckBox('선택한 FPGA의 현재 핀 매핑으로 갱신')
        self.refresh_mapping.setParent(self);self.refresh_mapping.hide()  # Compatibility adapter for the load button.
        filename=QtWidgets.QLabel(job['filename']);filename.setWordWrap(True);form.addRow('Workflow',filename)
        self.tabs=ScrollTabs();layout.addWidget(self.tabs,1)
        if migration_note:
            notice=QtWidgets.QLabel(migration_note);notice.setWordWrap(True);layout.insertWidget(1,notice)
        self.editor=None;self.settings_config=config;self.settings_filename='entanglement.json'
        if kind=='entanglement_no_mirror':
            from labremote.experiments.entanglement_no_mirror import config as no_mirror
            self.settings_config=no_mirror;self.settings_filename='entanglement_no_mirror.json'
        if kind=='phase_hold':
            from labremote.experiments.phase_shifter.hold_parameters import PhaseHoldParameters
            self.editor=PhaseHoldParameters();self.tabs.addTab(self.editor,'실험 조건')
            if not self.base:self.base=self.editor.defaults()
        elif self.base.get('kind')=='RabiScanTab':
            from labremote.experiments.characterization.rabi_scan.parameters import RabiScanParameters
            self.editor=RabiScanParameters(bindings_provider);self.tabs.addTab(self.editor,'실험 조건')
        elif self.base.get('kind') and isinstance(self.base.get('settings'),dict) and kind not in ('ion','entanglement','entanglement_no_mirror'):
            from .queue_experiment_parameters import ExperimentParameters
            self.editor=ExperimentParameters(self.base);self.tabs.addTab(self.editor,'실험 조건')
        elif kind=='setup':
            from .setup_parameters import SetupParameters
            self.editor=SetupParameters(bindings_provider,profiles=job.get('fpga_profiles'));self.tabs.addTab(self.editor,'장비 · 파라미터 설정')
            if not self.base:self.base=self.editor.defaults()
        elif kind in ('entanglement','entanglement_no_mirror'):
            if kind=='entanglement_no_mirror':
                from labremote.experiments.entanglement_no_mirror import config as no_mirror
                self.settings_config=no_mirror;self.settings_filename='entanglement_no_mirror.json'
            self.editor=EntanglementParameters(config_module=self.settings_config);self.tabs.addTab(self.editor,'얽힘 설정 · devices.parameters')
            load_bar=QtWidgets.QHBoxLayout()
            load_bar.addWidget(self.editor.load_button);load_bar.addWidget(self.editor.saved_button);load_bar.addStretch()
            layout.insertLayout(1,load_bar)
        elif kind=='ion':
            from labremote.experiments.ion_check import config as ion
            self.settings_config=ion;self.settings_filename='ion_check.json'
            self.editor=IonCheckParameters(bindings_provider);self.tabs.addTab(self.editor,'Ion Check 설정 · devices.parameters')
        elif kind=='spam':
            from labremote.experiments.characterization.spam.parameters import SpamParameters
            self.editor=SpamParameters();self.tabs.addTab(self.editor,'SPAM 설정 · devices.parameters')
        if not self.base:
            try:
                if kind in ('entanglement','entanglement_no_mirror') and job.get('fpga_profiles',{}).get(self.original_fpga):
                    from labremote.runtime.re_workflows import saved_parameters
                    from labremote.devices.fpga.mapping import Profile
                    self.base=saved_parameters(kind,Profile(job['fpga_profiles'][self.original_fpga]))
                elif kind in ('entanglement','entanglement_no_mirror','ion'):self.base={'fpga':self.original_fpga or 'fpga_local','settings':self.settings_config.load()}
                elif kind=='spam':
                    self.base=self.editor.defaults()
            except Exception as exc:profile_error=str(exc)
        self.json=QtWidgets.QPlainTextEdit();self.json.setPlainText(json.dumps(self.base,ensure_ascii=False,indent=2))
        if self.editor is not None:self.tabs.setTabText(0,'실험 조건')
        self.json_index=self.tabs.addTab(self.json,'실험 조건') if self.editor is None else -1
        from .queue_fpga import QueueFPGASettings
        self.pin_settings=QueueFPGASettings(job,self.fpga_target,bindings_provider,kind)
        self.mapping_index=self.tabs.addTab(self.pin_settings,'FPGA · 핀 설정')
        if self.editor is not None and kind!='setup':
            self.pin_settings.attach_auxiliary_conditions(self.editor.layout())
        if kind=='phase_hold':
            self.pin_settings.target_row.removeWidget(self.fpga_target)
            self.editor.target_form.insertRow(0,'실행 FPGA',self.fpga_target);self.editor.target=self.fpga_target
        elif kind=='setup':
            self.fpga_target.hide()
            self.editor.profiles_provider=lambda:self.pin_settings.documents
        self.monitor=MonitorSettings(job);self.monitor_index=self.tabs.addTab(self.monitor,'Monitor')
        if self.editor is not None and kind!='setup':self.json_index=self.tabs.addTab(self.json,'JSON · 고급 편집')
        if kind=='setup':self.json.setParent(self);self.json.hide()
        self.mapping_preview=self.pin_settings.preview
        if self.editor is not None and hasattr(self.editor,'settings_loaded'):
            from labremote.devices.fpga.mapping import Profile
            self.editor.profile_provider=lambda:Profile(self.pin_settings.documents[self.fpga_target.currentData()])
            def loaded():
                self.base=self.editor.parameters(self.base,validate=False)
                self.pin_settings.set_parameters(self.base,replace_mapping=True)
                self.json.setPlainText(json.dumps(self.base,ensure_ascii=False,indent=2))
            self.editor.settings_loaded.connect(loaded)
        self.reload=QtWidgets.QCheckBox('Python 소스를 현재 파일에서 다시 가져오기');layout.addWidget(self.reload)
        self.reload.setChecked(self.spam_migration)
        self.error=QtWidgets.QLabel();self.error.setWordWrap(True);self.error.setStyleSheet('color: #b42318');layout.addWidget(self.error)
        buttons=QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok|QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setText('Queue 항목에 적용');buttons.button(QtWidgets.QDialogButtonBox.Cancel).setText('취소')
        buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
        populated=False
        if self.editor is not None:
            try:
                if not self.base:
                    self.base=self.editor.defaults() if kind=='spam' else {'fpga':'fpga_local','settings':self.settings_config.load()}
                    self.json.setPlainText(json.dumps(self.base,ensure_ascii=False,indent=2))
                self.editor.populate(self.base);populated=True
            except Exception as exc:
                self.tabs.setCurrentIndex(self.json_index);self.previous_tab=self.json_index
                self.error.setText('기존 설정을 확인하거나 설정 파일을 불러오세요: '+str(exc))
            if hasattr(self.editor,'load_button'):
                self.editor.load_button.clicked.connect(self.load_file)
                self.editor.saved_button.clicked.connect(lambda:self.load_settings(None))
        self.tabs.currentChanged.connect(self.switch_tab)
        if self.original_fpga is None:
            inferred=target_fpga(dict(job,parameters=self.base))
            index=self.fpga_target.findData(inferred) if inferred else -1
            if index>=0:self.fpga_target.setCurrentIndex(index)
        if bindings_provider is not None and hasattr(self.editor,'fpga'):
            self.editor.fpga.setReadOnly(True)
            self.editor.fpga.setToolTip('FPGA · 핀 설정 탭에서 변경하세요.')
        self.fpga_target.currentIndexChanged.connect(self.update_fpga_preview)
        self.refresh_mapping.toggled.connect(lambda checked:self.pin_settings.load_defaults() if checked else None)
        if kind=='spam' and populated and self.editor._pending_legacy is None:
            self.base=self.editor.parameters(self.base,validate=False)
            self.json.setPlainText(json.dumps(self.base,ensure_ascii=False,indent=2))
        self.pin_settings.set_parameters(self.base)
        self.sync_setup_target(self.base)
        self.update_fpga_preview()
        if kind=='setup':
            self.editor.changed.connect(self.sync_setup_editor)
            self.pin_settings.changed.connect(self.editor.refresh_profiles)
        if profile_error:self.error.setText('저장된 측정 설정을 확인하세요: '+profile_error)

    def sync_setup_editor(self):
        try:
            self.base=self.editor.parameters(self.base,validate=False)
            self.sync_setup_target(self.base)
            self.pin_settings.set_parameters(self.base)
            self.error.clear()
        except Exception as exc:self.error.setText(str(exc))

    def sync_setup_target(self,parameters):
        if self.kind!='setup':return
        names={row['device'] for row in parameters.get('steps',[]) if row.get('family')=='fpga'}
        if len(names)>1:raise ValueError('Setup 항목 하나는 FPGA 한 대만 사용할 수 있습니다.')
        name=next(iter(names),None)
        if name and self.fpga_target.findData(name)<0:self.fpga_target.addItem(name+' · 연결 끊김',name)
        self.fpga_target.setCurrentIndex(max(0,self.fpga_target.findData(name)))

    def update_fpga_preview(self,*_):
        target=self.fpga_target.currentData()
        if (self.kind in ('entanglement','entanglement_no_mirror') and 'settings' not in self.job['parameters']
                and target and target!=getattr(self,'_seeded_re_target',None) and target in self.pin_settings.documents):
            try:
                from labremote.runtime.re_workflows import saved_parameters
                from labremote.devices.fpga.mapping import Profile
                self.base=saved_parameters(self.kind,Profile(self.pin_settings.documents[target]))
                self.editor.populate(self.base);self.pin_settings.set_parameters(self.base,replace_mapping=True)
                self.json.setPlainText(json.dumps(self.base,ensure_ascii=False,indent=2));self._seeded_re_target=target
            except Exception as exc:self.error.setText(str(exc))
        from labremote.runtime.workflow_queue import requires_fpga
        self.fpga_target.setItemText(0,'FPGA 선택 필요' if requires_fpga(dict(self.job,parameters=self.base)) else 'FPGA 미사용')
        if self.bindings_provider is not None and hasattr(self.editor,'fpga'):
            self.editor.fpga.setText(target or '')
    def read_json(self):
        value=json.loads(self.json.toPlainText())
        if not isinstance(value,dict):raise ValueError('Parameters must be a JSON object')
        json.dumps(value,allow_nan=False)
        return value

    @editing_settings()
    def switch_tab(self,index):
        if self.editor is None:
            try:self.base=self.read_json();self.pin_settings.set_parameters(self.base,replace_mapping=True);self.previous_tab=index;self.error.clear()
            except Exception as exc:
                with QtCore.QSignalBlocker(self.tabs):self.tabs.setCurrentIndex(self.previous_tab)
                self.error.setText(str(exc))
            return
        try:
            if self.previous_tab==0 and index!=0:
                self.base=self.editor.parameters(self.base,validate=False)
                self.json.setPlainText(json.dumps(self.base,ensure_ascii=False,indent=2))
            elif self.previous_tab==self.json_index:
                value=self.read_json();self.editor.populate(value);self.base=value
                if self.kind=='spam' and self.editor._pending_legacy is None:
                    self.base=self.editor.parameters(self.base,validate=False)
            if self.kind=='spam' and self.bindings_provider is not None:
                # The selector owns the target, including an unfinished selection.
                self.base['fpga']=self.fpga_target.currentData() or ''
            self.sync_setup_target(self.base)
            self.pin_settings.set_parameters(self.base,replace_mapping=self.previous_tab==self.json_index)
            # Conditions now contain the AUX controls owned by the pin editor.
            # Carry their latest values into JSON before allowing a round trip.
            self.base=deepcopy(self.pin_settings.parameters)
            self.json.setPlainText(json.dumps(self.base,ensure_ascii=False,indent=2))
            if self.kind=='spam':
                # Keep the single settings form synchronized with the pin editor.
                self.editor.populate(self.base)
            self.previous_tab=index;self.error.clear()
        except Exception as exc:
            with QtCore.QSignalBlocker(self.tabs):self.tabs.setCurrentIndex(self.previous_tab)
            self.error.setText(str(exc))

    def load_file(self):
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'실험 설정 불러오기',str(self.settings_config.ROOT),'JSON (*.json)')
        if path:self.load_settings(path)

    @editing_settings()
    def load_settings(self,path):
        try:
            from labremote.devices.fpga.mapping import scope,Profile
            document=self.pin_settings.documents.get(self.fpga_target.currentData())
            if document is None:raise ValueError('Select an FPGA configuration first')
            with scope(Profile(document)):settings=self.settings_config.load(path)
            base=self.read_json() if self.tabs.currentIndex()==self.json_index else self.editor.parameters(self.base,validate=False)
            base['settings']=settings;base.setdefault('fpga','fpga_local')
            self.editor.populate(base);self.base=base
            self.pin_settings.set_parameters(base,replace_mapping=True)
            self.json.setPlainText(json.dumps(base,ensure_ascii=False,indent=2))
            origin=path or self.settings_config.ROOT/self.settings_filename
            self.editor.info.setText('불러온 설정: '+str(origin) if Path(origin).exists() else '프로젝트 기본 설정을 불러왔습니다. 저장된 실험 설정 파일은 없습니다.')
            self.error.clear()
        except Exception as exc:self.error.setText(str(exc))

    def accept(self):
        try:
            self.update_fpga_preview()
            from labremote.runtime.workflow_queue import requires_fpga
            if self.kind!='setup' and self.bindings_provider is not None and self.fpga_target.currentData() is None and requires_fpga(dict(self.job,parameters=self.base)):
                raise ValueError('FPGA · 핀 설정 탭에서 사용할 장비를 선택하세요.')
            parameters=self.read_json() if self.editor is None or self.tabs.currentIndex()==self.json_index else self.editor.parameters(self.base,validate=self.kind!='setup')
            if self.kind=='spam':
                if self.bindings_provider is not None:parameters['fpga']=self.fpga_target.currentData() or ''
                parameters=self.editor.validate_parameters(parameters)
            self.sync_setup_target(parameters)
            self.pin_settings.set_parameters(parameters,replace_mapping=self.editor is None or self.tabs.currentIndex()==self.json_index)
            target=self.fpga_target.currentData();snapshot=None
            if target and (self.bindings_provider is not None or target in self.pin_settings.documents):
                parameters,snapshot=self.pin_settings.value(parameters)
            if self.editor is not None:
                if self.kind=='setup':
                    from labremote.runtime.setup_workflow import validate
                    validate(parameters,profiles=self.pin_settings.documents)
                elif self.kind=='spam':parameters=self.editor.validate_parameters(parameters)
                elif isinstance(self.editor,(EntanglementParameters,IonCheckParameters)):
                    # pin_settings.value() already checked the selected FPGA snapshot.
                    with editing_settings():
                        if self.kind=='ion':
                            parameters['settings']=self.settings_config.validate(parameters['settings'],require_thresholds=True)
                            self.settings_config.validate_swap(parameters['settings']['swap'],require_sequences=True)
                        else:self.settings_config.validate(parameters['settings'])
                    if not isinstance(parameters.get('fpga'),str) or not parameters['fpga'].strip():raise ValueError('FPGA 장비 이름을 입력하세요.')
            job=deepcopy(self.job)
            if self.spam_migration and not self.reload.isChecked():
                raise ValueError('이전 SPAM 코드를 변수 한 세트로 실행하려면 Python 소스 갱신을 선택하세요.')
            if self.reload.isChecked():
                fresh=freeze_job(job['filename']);job.update(source=fresh['source'],sha256=fresh['sha256'])
            if self.kind=='spam':
                from labremote.runtime.workflow_ui import spam_uses_chamber_settings
                if spam_uses_chamber_settings(job['source']):
                    raise ValueError('현재 Python 파일도 챔버별 설정을 요구합니다. 공통 SPAM으로 수정된 spam.py로 갱신하세요.')
            job['monitor']=self.monitor.value()
            job.update(name=self.name.text().strip(),repeat=self.repeat.value(),on_failure=self.policy.currentText(),parameters=parameters)
            target=self.fpga_target.currentData()
            if target:
                job['fpga_id']=target
                if 'fpga' in job['parameters']:job['parameters']['fpga']=target
                if snapshot is not None:job['fpga_profiles']={target:snapshot}
            elif self.kind=='setup':
                job.pop('fpga_id',None);job.pop('fpga_profiles',None)
            elif self.original_fpga:
                raise ValueError('FPGA를 사용하는 항목의 실행 장비를 선택하세요.')
            elif self.bindings_provider is not None:
                from labremote.runtime.workflow_queue import requires_fpga
                if requires_fpga(job):raise ValueError('FPGA를 사용하는 항목의 실행 장비를 선택하세요.')
            validate_plan(dict(schema_version=1,repeat=1,jobs=[job]));self.job=job
        except Exception as exc:self.error.setText(str(exc));return
        super().accept()
