"""Single-ion QWP workspace pages. Analysis controls never modify a running shot."""
from pathlib import Path

from PyQt5 import QtCore, QtWidgets as W
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg

from labremote.api.devices import device_api
from labremote.configuration.experiment_settings import save
from labremote.data_paths import tab_data_directory
from labremote.devices.fpga.mapping import bound_methods
from labremote.runtime.json_storage import read_json
from labremote.ui.change_refresh import ChangeRefresh
from labremote.ui.experiment_mapping import MappingEditor
from labremote.ui.experiment_sidebar import install_settings_toggle
from labremote.ui.responsive import FlowLayout
from labremote.ui.task_updates import subscribe
from . import analysis, config, decay_reference, plotting


def label(text=''):
    widget = W.QLabel(text)
    widget.setWordWrap(True)
    widget.setTextFormat(QtCore.Qt.PlainText)
    widget.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
    return widget


@bound_methods('qwp_align')
class QWPAlignTab(W.QWidget):
    def __init__(self, worker, chamber, mode, parent=None):
        super().__init__(parent)
        self.worker, self.chamber, self.mode = worker, chamber, mode
        self.api = device_api(worker)
        self.mw = mode == 'mw_decay'
        self.fields = {}
        self.own_handle = self.run_id = self.display = None
        root = W.QVBoxLayout(self)
        split = W.QSplitter()
        root.addWidget(split)
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(365)
        split.addWidget(scroll)
        self.settings_panel = W.QWidget()
        scroll.setWidget(self.settings_panel)
        left = W.QVBoxLayout(self.settings_panel)
        self.options = W.QTabWidget()
        self.options.setProperty('persistInput', False)
        left.addWidget(self.options)
        conditions = W.QWidget()
        self.options.addTab(conditions, '실험 조건')
        form = W.QFormLayout(conditions)
        form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.mapping = MappingEditor(worker, 'qwp_align', mode=mode, parent=self)
        self.options.addTab(self.mapping, 'FPGA 핀 매핑')
        sections = {'angle_deg': 'QWP Align · 171', 'wo_cooling_number': 'Cooling / Initialization',
                    'waiting_time_for_stopwatch': 'Decay window · 1.25 ns/bin', 'aux1_start': '선택한 AUX 출력'}
        for key, title, low, high, default in config.fields(mode):
            if key in sections:
                heading = label(sections[key])
                font = heading.font()
                font.setBold(True)
                heading.setFont(font)
                form.addRow(heading)
            if not self.mw and key.startswith('aux'):
                if key == 'aux1_start':
                    self.add_readout_aux(form)
                continue
            timed = key in config.TIMES
            if timed or isinstance(default, float):
                field = W.QDoubleSpinBox()
                field.setDecimals(2)
                field.setSingleStep(.01 if timed else .1)
            else:
                field = W.QSpinBox()
            if timed:
                low, high = low/100, high/100
                title = config.TIMES[key]
            field.setRange(low, high)
            field.setKeyboardTracking(False)
            field.setGroupSeparatorShown(True)
            self.fields[key] = field
            form.addRow(title, field)
            field.valueChanged.connect(self.update_plan)
            field.editingFinished.connect(self.schedule_save)
        self.mapping.changed.connect(self.update_plan)
        buttons = FlowLayout()
        left.addLayout(buttons)
        for text, action in [('조건·핀 불러오기', self.load), ('조건·핀 저장', self.save),
                             ('다른 이름으로 저장', self.save_as)]:
            button = W.QPushButton(text)
            button.clicked.connect(action)
            buttons.addWidget(button)
        left.addStretch()

        result = W.QWidget()
        split.addWidget(result)
        right = W.QVBoxLayout(result)
        self.plan = label()
        right.addWidget(self.plan)
        if self.mw:
            note = '각도와 mF는 기록용입니다. MW 주파수·출력은 외부에서 설정하세요. OFF도 동일 시간 대기합니다.'
        else:
            note = ('Run · MW OFF · 유효 Decay만 재냉각 전 형광 판독 · Dark = 0, Bright = 1\n'
                    '기존 Decay · 형광 판독 없이 PMT별 시간 히스토그램과 SYNC 검출 수 측정')
        right.addWidget(label(note))
        row = FlowLayout()
        right.addLayout(row)
        self.run = W.QPushButton(f'Run {chamber} {config.MODES[mode]}')
        row.addWidget(self.run)
        self.run.clicked.connect(self.start)
        self.reference_button = None
        self._sync_results = {}
        self._comparison = ''
        if mode == 'readout':
            self.reference_button = W.QPushButton('기존 Decay 1배치')
            self.reference_button.setToolTip(
                '현재 Decay PMT와 타이밍으로 기존 171 Decay 시퀀서를 실행합니다.\n'
                '완전한 냉각 그룹만 실행하고 0번 bin부터 수집합니다. SYNC 횟수는 Run과 같은 방식으로 집계합니다.')
            self.reference_button.clicked.connect(self.start_reference)
            row.addWidget(self.reference_button)
        self.stop = W.QPushButton('Stop / save partial')
        self.open_button = W.QPushButton('결과 열기')
        choose = W.QPushButton('저장 폴더')
        for btn, action in [(self.stop,self.cancel), (self.open_button,self.open_result), (choose,self.choose_folder)]:
            row.addWidget(btn)
            btn.clicked.connect(action)
        self.directory = W.QLineEdit(str(tab_data_directory(None, 'qwp_align', chamber, mode)))
        right.addWidget(self.directory)
        self.status = label('Idle')
        right.addWidget(self.status)
        self.progress_bar = W.QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        right.addWidget(self.progress_bar)
        self.summary = label('측정 결과 대기 중')
        self.summary.setMargin(6)
        self.summary.setFrameShape(W.QFrame.StyledPanel)
        right.addWidget(self.summary)
        self.figure = Figure(figsize=(8, 5))
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.canvas.setMinimumSize(440, 355)
        plot_scroll = W.QScrollArea()
        plot_scroll.setWidgetResizable(True)
        plot_scroll.setWidget(self.canvas)
        right.addWidget(plot_scroll, 1)
        line = W.QHBoxLayout()
        right.addLayout(line)
        self.source = W.QComboBox()
        self.source.setProperty('persistInput', False)
        self.source.addItem('두 PMT · 전체' if self.mw else '형광 합산', None)
        for key in (('pmt1','pmt2') if self.mw else ('readout1','readout2')):
            self.source.addItem(key.upper(), key)
        self.source.setToolTip('현재 그래프와 통계에 적용합니다. 원본과 실행 설정은 유지됩니다.')
        self.source.hide()
        self.source.currentIndexChanged.connect(self.redraw)
        line.addWidget(self.source)
        self.cut_label = W.QLabel('분석 · Decay 시작 bin' if self.mw else '분석 · Bright ≥')
        line.addWidget(self.cut_label)
        self.slider = W.QSlider(QtCore.Qt.Horizontal)
        self.cut = W.QSpinBox()
        for control in (self.slider, self.cut):
            control.setProperty('persistInput', False)
            control.setEnabled(False)
            line.addWidget(control)
        self.slider.valueChanged.connect(self.cut.setValue)
        self.cut.valueChanged.connect(self.redraw)
        self.cut_note = label()
        line.addWidget(self.cut_note)
        self.redraw_timer = QtCore.QTimer(self)
        self.redraw_timer.setSingleShot(True)
        self.redraw_timer.timeout.connect(self.render_plot)
        self.settings_toggle = install_settings_toggle(split, scroll)
        self.settings_toggle.setChecked(True)
        try:
            self.populate(config.load(chamber, mode, editing=True))
        except (ValueError, OSError, KeyError) as exc:
            self.populate(config.defaults(chamber, mode))
            self.status.setText(f'설정 확인 필요 · {exc}')
        self.result_updates = subscribe(self, worker, self.progress, 'QWP_ALIGN', chamber=chamber, mode=mode)
        self.timer = ChangeRefresh(self, tasks=('QWP_ALIGN',), connections=('fpga',))
        self.timer.timeout.connect(self.controls)
        self.timer.start(300)
        self.controls()

    def add_readout_aux(self, form):
        grid = W.QGridLayout()
        phases = config.AUX_PHASES['readout']
        for col, title in enumerate(phases.values(), 1):
            grid.addWidget(W.QLabel(title), 0, col, QtCore.Qt.AlignCenter)
            grid.setColumnStretch(col, 1)
        for i in (1, 2):
            grid.addWidget(W.QLabel(f'AUX{i}'), i, 0)
            for col, (phase, title) in enumerate(phases.items(), 1):
                box = W.QComboBox()
                box.addItems(['0 LOW', '1 HIGH'])
                box.setAccessibleName(f'AUX{i} {title}')
                box.currentIndexChanged.connect(self.schedule_save)
                grid.addWidget(box, i, col)
                self.fields[f'aux{i}_{phase}'] = box
        form.addRow(grid)
        form.addRow(label('Detection은 유효 Decay의 형광 판독에만 적용합니다. 판독 후 시작값으로 복구합니다.'))

    def populate(self, c):
        for key, field in self.fields.items():
            with QtCore.QSignalBlocker(field):
                if isinstance(field, W.QComboBox):
                    field.setCurrentIndex(c[key])
                    continue
                if key == 'N_threshold':
                    field.setMaximum(65535*c['readout_pmt_count'])
                field.setValue(c[key]/100 if key in config.TIMES else c[key])
        self.mapping.set_settings(c)
        self.update_plan()

    def schedule_save(self):
        if getattr(self, '_mapping_ready', False):
            self._mapping_timer.start()

    def update_plan(self):
        get = lambda key: self.fields[key].value()
        for i in (1, 2):
            active = self.mapping.optional['AUX'+str(i)][0].isChecked()
            for suffix in config.AUX_PHASES[self.mode]:
                self.fields[f'aux{i}_{suffix}'].setEnabled(active)
        if self.mw:
            block = get('block_size')
            order = f'{block:,}회씩 교대' if block and block < get('shots') else 'ON 후 OFF'
            text = f"ON / OFF 각 {get('shots'):,}회 · 총 {get('shots')*2:,}회 · {order}"
        else:
            text = f"목표 {get('goal'):,}회 · 최대 {get('max_attempts'):,}회 시도"
            if self.reference_button is not None:
                pulses = decay_reference.trials({k: get(k) for k in ('max_attempts','batch_trials','wo_cooling_number')})
                self.reference_button.setText(f'기존 Decay 1배치 ({pulses:,}회)')
        counts = self.mapping.qwp_counts
        detectors = 'Decay PMT 1개'
        if counts['decay_pmt_count'][0].currentData() == 2:
            detectors = 'Decay PMT 2개 · 동시 검출도 1회 집계'
        if not self.mw:
            n = counts['readout_pmt_count'][0].currentData()
            self.fields['N_threshold'].setMaximum(65535*n)
            detectors += ' / 형광 PMT 2개 합산' if n == 2 else ' / 형광 PMT 1개'
        self.plan.setText(f"{self.chamber} · {text}\n{detectors}   ·   {get('DECAY_THRESHOLD')*config.BIN_NS:g} ≤ PMT - SYNC"
                          f" < {get('MAX_TIME_DIFFERENCE')*config.BIN_NS:g} ns")

    def value(self):
        settings = config.identity(self.chamber, self.mode)
        for key, field in self.fields.items():
            value = field.currentIndex() if isinstance(field, W.QComboBox) else field.value()
            settings[key] = config.to_clocks(key, value) if key in config.TIMES else value
        return config.validate(self.mapping.apply(settings), editing=True)

    def load(self):
        filename, _ = W.QFileDialog.getOpenFileName(self, 'QWP settings', str(config.path(self.chamber,self.mode).parent), 'JSON (*.json)')
        if filename:
            try:
                self.populate(config.load(self.chamber, self.mode, filename, editing=True))
                self.status.setText(filename)
            except Exception as exc:
                self.status.setText(str(exc))

    def save(self):
        try:
            from labremote.ui.mapping_persistence import persist
            path = config.path(self.chamber, self.mode)
            self._mapping_last_snapshot = None
            persist(self)
            self.status.setText(f'저장 완료 · {path}')
        except Exception as exc:
            self.status.setText(str(exc))

    def save_as(self):
        filename, _ = W.QFileDialog.getSaveFileName(self, 'QWP settings', str(config.path(self.chamber,self.mode)), 'JSON (*.json)')
        if filename:
            try:
                if Path(filename) == config.path(self.chamber, self.mode):
                    self.save()
                    return
                save(filename, self.value())
                self.status.setText(filename)
            except Exception as exc:
                self.status.setText(str(exc))

    def choose_folder(self):
        name = W.QFileDialog.getExistingDirectory(self, 'QWP results', self.directory.text())
        if name:
            self.directory.setText(name)

    def controls(self):
        w = self.worker
        running = self.own_handle is not None and not self.own_handle.done.is_set()
        self.run.setEnabled(not running and w.ps is not None and not w.connection_error and not w._closing
                            and not getattr(w, '_disconnecting', False))
        if self.reference_button is not None:
            self.reference_button.setEnabled(self.run.isEnabled())
        self.stop.setEnabled(running)
        self.settings_panel.setEnabled(not running)
        self.directory.setEnabled(not running)
        self.open_button.setEnabled(not running)

    def start(self):
        self._start(False)

    def start_reference(self):
        self._start(True)

    def _start(self, reference):
        try:
            if not self.directory.text().strip():
                raise ValueError('저장 폴더를 선택하세요.')
            c = config.validate(self.value())
            handle = self.api.run_qwp_align(self.chamber, self.mode, settings=c, directory=self.directory.text(),
                                            decay_reference=reference)
            if handle.done.is_set() and handle.error:
                raise handle.error
            self.own_handle = handle
            data = decay_reference.empty(c) if reference else analysis.empty(c)
            self.show_data(handle.request_id, c, data, 'Starting')
        except Exception as exc:
            self.status.setText(str(exc))
        self.controls()

    def cancel(self):
        if self.own_handle is not None and not self.own_handle.done.is_set():
            self.own_handle.request_cancel()
            self.status.setText('중단 요청 · 출력 복구 중')

    def progress(self, label, state):
        if 'settings' in state:
            c = state['settings']
            phase = state.get('phase', '')
            if phase == 'limit_reached':
                phase = '최대 시도 도달 · 목표 판독 수 미달'
            self.show_data(state['run_id'], c, state.get('live') or analysis.empty(c),
                           phase + ' · ' + state.get('folder', ''))
        if state.get('error'):
            self.status.setText(str(state['error']))
        self.controls()

    def show_data(self, run_id, c, data, status, *, archive=False):
        self._comparison = ''
        if self.reference_button is not None and not archive:
            reference = 'decay_histograms' in data
            prior = self._sync_results.get(not reference)
            if prior and prior[0] == c and prior[1] == self.worker.profile:
                name = 'Run' if reference else '기존 Decay'
                self._comparison = f'직전 {name} · {prior[2]}'
            if data['attempts'] and data['valid_sync'] is not None:
                self._sync_results[reference] = (c, self.worker.profile, decay_reference.sync_text(data))
        if run_id != self.run_id:
            self.run_id = run_id
            reference = 'decay_histograms' in data
            key = analysis.threshold_key(c, data)
            self.cut_label.setText('분석 · Decay 시작 bin' if self.mw or reference else '분석 · Bright ≥')
            with QtCore.QSignalBlocker(self.source):
                self.source.setCurrentIndex(0)
                self.source.setVisible(not reference and c['decay_pmt_count' if self.mw else 'readout_pmt_count'] == 2)
            low, high = ((c.get('SIGNAL_THRESHOLD',0), c['MAX_TIME_DIFFERENCE']-1) if self.mw or reference
                         else (0,65535*c['readout_pmt_count']))
            for widget in (self.slider, self.cut):
                with QtCore.QSignalBlocker(widget):
                    widget.setRange(low, high)
                    widget.setValue(c[key])
                    widget.setEnabled(True)
        self.display = c, data
        done, total = analysis.progress(c, data)
        self.progress_bar.setValue(int(1000*done/total))
        self.progress_bar.setFormat(f'{done:,} / {total:,}   (%p%)')
        self.status.setText(status)
        self.redraw()

    def redraw(self):
        if not self.display:
            return
        c, data = self.display
        decay = self.mw or 'decay_histograms' in data
        data = analysis.channel_view(data, self.source.currentData())
        cut = self.cut.value()
        text = analysis.summary_text(data, analysis.summarize(data, cut), chamber=c['chamber'])
        self.summary.setText(text + ('\n' + self._comparison if self._comparison else ''))
        with QtCore.QSignalBlocker(self.slider):
            if not decay:
                peak = max(map(int, data['histogram']), default=0)
                self.slider.setMaximum(min(self.cut.maximum(), max(12, peak+2, c['N_threshold'], cut)))
            self.slider.setValue(cut)
        self.cut_note.setText((f'{cut*config.BIN_NS:g} ns · ' if decay else '') +
                              f"원 설정 {c[analysis.threshold_key(c, data)]}")
        if not self.redraw_timer.isActive():
            self.redraw_timer.start(75)

    def render_plot(self):
        if self.display:
            plotting.draw(self.figure, *self.display, self.cut.value(), self.source.currentData())
            self.canvas.draw_idle()

    def open_result(self):
        filename, _ = W.QFileDialog.getOpenFileName(self, 'QWP results', self.directory.text(), 'QWP (results.json)')
        if not filename:
            return
        try:
            result = read_json(filename)
            if result['experiment'] != 'qwp_align' or result['schema_version'] != 1:
                raise ValueError('Invalid QWP result')
            c = config.validate(result['settings'], self.chamber, self.mode, editing=True)
            data = result['data']
            analysis.validate_result(c, data)
            self.run_id = None
            state = result.get('outcome', result['status'])
            self.show_data(result['run_id'], c, data, state+' · '+filename, archive=True)
        except Exception as exc:
            self.status.setText(str(exc))
