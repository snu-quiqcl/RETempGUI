from labremote.ui.task_updates import subscribe as subscribe_results
from labremote.ui.change_refresh import ChangeRefresh
"""CW g2 collection and central-window effective HOM overlap analysis."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from PyQt5 import QtCore, QtWidgets as W
from labremote.api.devices import device_api
from labremote.data_paths import tab_data_directory
from labremote.devices.fpga.mapping import bound_methods, settings_path
from labremote.ui.input_restore import bind_restore
from . import config
from .analysis import Accumulator
from .plotting import G2Plot


@bound_methods('g2', editor=True)
class G2Tab(W.QWidget):
    def __init__(self, worker, parent=None):
        super().__init__(parent)
        self.worker, self.host, self.api = worker, parent, device_api(worker)
        self.fields = {}
        self.run_id = None
        self.data = self.data_settings = self.source = None
        self._populating = False
        root = W.QVBoxLayout(self)
        note = W.QLabel('CW g² / continuous HOM · D2 - D1 · 1.25 ns/bin · 광학 조건은 수동 설정')
        note.setWordWrap(True)
        root.addWidget(note)
        split = W.QSplitter()
        root.addWidget(split, 1)
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(340)
        split.addWidget(scroll)
        self.settings_panel = W.QWidget()
        scroll.setWidget(self.settings_panel)
        form = W.QFormLayout(self.settings_panel)
        self.acquisition_panel = W.QGroupBox('수집 설정')
        acquisition = W.QFormLayout(self.acquisition_panel)
        form.addRow(self.acquisition_panel)
        self.name = W.QLineEdit()
        acquisition.addRow('측정 이름', self.name)
        for key, label, lo, hi, step, decimals in [
            ('gate_ns', '검출 창 W (ns)', 100, 10000, 10, 0),
            ('range_ns', '시간차 범위 ± (ns)', 5, 600, 1.25, 2),
            ('trials_per_batch', 'Trials / batch', 1, 60000, 1000, 0),
            ('batches', 'Batches', 1, 100000, 1, 0),
            ('timeout_s', 'Batch timeout (s)', .1, 3600, 1, 2),
        ]:
            self.add_field(acquisition, key, label, lo, hi, step, decimals)
        from labremote.ui.experiment_mapping import MappingEditor
        self.mapping = MappingEditor(worker, 'g2', config.defaults(), parent=self)
        self.mapping.table.setMaximumHeight(125)
        self.mapping.setMaximumHeight(230)
        acquisition.addRow(self.mapping)
        gate_note = W.QLabel('PMTA = D1, PMTC = D2. 각 창에서 검출기별 첫 이벤트를 수집합니다.\n'
                            '광학 출력과 수동/시퀀서 선택 상태를 유지합니다.')
        gate_note.setWordWrap(True)
        acquisition.addRow(gate_note)
        analysis_box = W.QGroupBox('중앙 분석 · 측정 중 재계산 가능')
        analysis = W.QFormLayout(analysis_box)
        form.addRow(analysis_box)
        for key, label, lo, hi, step, decimals in [
            ('center_ns', '중앙 위치 τ0 (ns)', -600, 600, 1.25, 2),
            ('central_bins', '중앙 bin 수 (홀수)', 1, 401, 2, 0),
            ('antibunching', '단일광원 antibunching a', 0, 1, .01, 4),
            ('baseline_min_ns', '정규화 기준 |τ| ≥ (ns)', 1.25, 600, 1.25, 2),
            ('display_bin_ticks', '표시 bin 병합 수', 1, 16, 1, 0),
        ]:
            self.add_field(analysis, key, label, lo, hi, step, decimals)
            self.fields[key].valueChanged.connect(self.reanalyze)
        self.fields['antibunching'].setToolTip('별도 단일광원 측정의 동일한 중앙 구간 평균 a. 두 광원이 다르면 (a_A+a_B)/2. 오차 계산에서는 고정값으로 취급합니다.')
        self.fields['baseline_min_ns'].setToolTip('상관이 사라진 양쪽 꼬리를 선택하세요. 실제 정규화 구간은 이 값부터 ±시간차 범위 끝까지입니다.')
        self.fields['display_bin_ticks'].setToolTip('그래프만 병합합니다. 중앙 분석은 항상 원래 1.25 ns bin을 사용합니다.')
        model = W.QLabel('μeff = 1 + a - 2gcenter\n균형 입력·50:50 BS의 HOM 모델입니다.\n'
                        'gcenter는 유한 중앙 구간 평균이며, μeff는 시간응답·배경을 포함한 유효값입니다.')
        model.setWordWrap(True)
        analysis.addRow(model)
        self.preset_buttons = []
        for label, fn in [('설정 불러오기', self.load), ('설정 저장', self.save), ('설정 다른 이름으로 저장', self.save_as)]:
            button = W.QPushButton(label)
            button.clicked.connect(fn)
            form.addRow(button)
            self.preset_buttons.append(button)
        right = W.QWidget()
        split.addWidget(right)
        layout = W.QVBoxLayout(right)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.run = W.QPushButton('g2 시작')
        self.stop = W.QPushButton('중단 · 부분 저장')
        self.queue = W.QPushButton('Add to Queue')
        self.open_button = W.QPushButton('결과 열기')
        self.export_button = W.QPushButton('현재 분석 저장')
        for button in (self.run, self.stop, self.queue, self.open_button, self.export_button):
            row.addWidget(button)
        self.run.clicked.connect(self.start)
        self.stop.clicked.connect(self.api.stop_g2)
        self.queue.clicked.connect(self.add_to_queue)
        self.open_button.clicked.connect(self.open_result)
        self.export_button.clicked.connect(self.export_analysis)
        row = W.QHBoxLayout()
        layout.addLayout(row)
        self.directory = W.QLineEdit(str(tab_data_directory(None, 'g2')))
        self.folder_button = W.QPushButton('저장 폴더')
        row.addWidget(self.directory, 1)
        row.addWidget(self.folder_button)
        self.folder_button.clicked.connect(self.choose_folder)
        self.status = W.QLabel('대기 · 검출 입력 두 개를 선택하세요.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.geometry = W.QLabel()
        self.geometry.setWordWrap(True)
        layout.addWidget(self.geometry)
        metrics = W.QHBoxLayout()
        layout.addLayout(metrics)
        self.metric_labels = {}
        for key, title in [('central_g2', '중앙 g²'), ('mu_eff', 'μeff · HOM 가정'), ('antibunching', '입력 a')]:
            group = W.QGroupBox(title)
            box = W.QVBoxLayout(group)
            label = W.QLabel('—')
            label.setStyleSheet('font-size: 23px; font-weight: 600;')
            label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            box.addWidget(label)
            metrics.addWidget(group)
            self.metric_labels[key] = label
        self.details = W.QLabel()
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(self.details)
        self.analysis_status = W.QLabel()
        self.analysis_status.setWordWrap(True)
        layout.addWidget(self.analysis_status)
        self.normalized = W.QCheckBox('정규화 g² 표시 (해제: coincidence counts)')
        self.normalized.setChecked(True)
        self.normalized.toggled.connect(self.reanalyze)
        layout.addWidget(self.normalized)
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg, NavigationToolbar2QT
        self.figure = Figure(figsize=(10, 8))
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.canvas.setMinimumSize(520, 400)
        self.plot = G2Plot(self.figure)
        layout.addWidget(NavigationToolbar2QT(self.canvas, self))
        layout.addWidget(self.canvas, 1)
        split.setSizes([390, 1000])
        try:
            c = config.load()
        except Exception as exc:
            c = config.defaults()
            self.status.setText(str(exc))
        self.populate(c)
        self.render(Accumulator(c).data(), c)
        self.result_updates=subscribe_results(self,worker,self.progress,'G2')
        self.timer = ChangeRefresh(self,tasks=('G2',))
        self.timer.timeout.connect(self.controls)
        self.timer.start(300)
        self.controls()
        from labremote.ui.experiment_sidebar import install_settings_toggle
        self.settings_toggle = install_settings_toggle(split, scroll)

    def add_field(self, form, key, label, lo, hi, step, decimals):
        box = W.QDoubleSpinBox() if decimals else W.QSpinBox()
        if decimals:
            box.setDecimals(decimals)
        box.setRange(lo, hi)
        box.setSingleStep(step)
        box.setKeyboardTracking(False)
        form.addRow(label, box)
        self.fields[key] = box
        bind_restore(box, finished=self.reanalyze)

    def populate(self, c, analysis_only=False):
        c = config.validate(c, mapping=False)
        self._populating = True
        try:
            for key, box in self.fields.items():
                if not analysis_only or key in config.ANALYSIS_KEYS:
                    box.setValue(c[key])
            if not analysis_only:
                self.name.setText(c['name'])
                self.mapping.set_settings(c)
        finally:
            self._populating = False

    def value(self):
        c = dict(config.defaults(), name=self.name.text().strip(), **{k: b.value() for k, b in self.fields.items()})
        return config.validate(self.mapping.apply(c))

    def analysis_settings(self):
        c = deepcopy(self.data_settings)
        c.update({k: self.fields[k].value() for k in config.ANALYSIS_KEYS})
        return config.validate(c, mapping=False)

    def render(self, data, c):
        self.data, self.data_settings = deepcopy(data), deepcopy(c)
        self.reanalyze()

    def reanalyze(self, *_):
        if self._populating or self.data is None:
            return
        try:
            c = self.analysis_settings()
            m = self.plot.update(self.data, c, self.normalized.isChecked())
            self.canvas.draw_idle()
            for key in ('central_g2', 'mu_eff'):
                value, error = m[key], m[key + '_error']
                self.metric_labels[key].setText('—' if value is None else f'{value:.4f}' + (f' ± {error:.4f}' if error is not None else ''))
            self.metric_labels['antibunching'].setText(f"{c['antibunching']:.4f}")
            self.geometry.setText(f"표시 데이터: W={c['gate_ns']:g} ns · 범위 ±{c['range_ns']:g} ns · "
                                  f"중앙 τ0={c['center_ns']:g} ns / 폭 {m['central_width_ns']:g} ns")
            def fmt(v):
                return '—' if v is None else f'{v:.3g}'
            self.details.setText(f"완료 {self.data['completed_batches']:,}/{c['batches']:,} batches · {self.data['trials']:,} trials · "
                f"coincidences {sum(self.data['histogram']):,} · 중앙 {m['central_counts']:,} / 기준 {m['baseline_counts']:,} counts\n"
                f"첫 검출률 D1 / D2: {' / '.join(fmt(v) for v in m['first_hit_rates_hz'])} Hz · "
                f"창 점유율: {' / '.join('—' if v is None else f'{100*v:.2f}%' for v in m['occupancy'])} · "
                f"유효 검출 창 합계 {m['live_time_s']:.3f} s")
            notes = ['±는 a를 고정한 계수 통계 1σ입니다.']
            if m['status'] == 'no_reference_counts':
                notes = ['기준 구간 counts 대기 중: g²와 μeff를 아직 계산할 수 없습니다.']
            elif m['status'] == 'zero_central_counts':
                notes = ['중앙 0 counts: 점추정만 표시합니다. Gaussian 통계 오차는 표시하지 않습니다.']
            if self.data['trials'] and not m['low_occupancy']:
                notes.append('창 점유율 >5%: 첫 이벤트 수집에 따른 왜곡을 확인하세요.')
            if m['mu_eff'] is not None and not 0 <= m['mu_eff'] <= 1:
                notes.append('μeff가 0–1 밖입니다. 원값을 유지하며 a·정규화·통계를 확인하세요.')
            self.analysis_status.setText(' '.join(notes))
        except Exception as exc:
            for label in self.metric_labels.values():
                label.setText('—')
            self.analysis_status.setText('분석 설정 확인: ' + str(exc))

    def start(self):
        try:
            if not self.directory.text().strip():
                raise ValueError('저장 폴더를 선택하세요.')
            handle = self.api.run_g2(settings=self.value(), directory=self.directory.text())
            if handle.done.is_set() and handle.error:
                raise handle.error
            self.status.setText('g2 시작 중')
        except Exception as exc:
            self.status.setText(str(exc))
        self.controls()

    def progress(self, label, state):
        runner = self.worker.g2_runner
        if label != 'G2' or state.get('run_id') != runner.state.get('run_id'):
            return
        if self.run_id != state['run_id']:
            self.run_id = state['run_id']
            self.populate(runner.settings['settings'], analysis_only=True)
        self.source = str(Path(state['folder']) / 'results.json') if state.get('folder') else None
        self.status.setText(f"{state.get('phase', '')} · {state.get('completed_batches', 0)}/{state.get('total', '?')} batches · "
                            f"{state.get('folder', '')}" + (' · ' + state['error'] if state.get('error') else ''))
        if state.get('live') is not None:
            self.render(state['live'], runner.settings['settings'])
        self.controls()

    def controls(self):
        w = self.worker
        running = w.g2_runner.running()
        busy = w.has_requests() or w.waveform_runner.running() or any(t.running() for t in w._background_tasks)
        self.run.setEnabled(w.ps is not None and not w.connection_error and not w._closing)
        self.stop.setEnabled(running)
        self.acquisition_panel.setEnabled(True)
        self.mapping.setEnabled(True)
        for widget in [self.open_button, self.directory, self.folder_button, *self.preset_buttons]:
            widget.setEnabled(True)
        queue = getattr(self.host, 'queue_tab', None)
        self.queue.setEnabled(not (queue and queue.still_running()))
        self.export_button.setEnabled(self.data is not None and self.data['completed_batches'] > 0)

    def load(self):
        path, _ = W.QFileDialog.getOpenFileName(self, 'g2 설정 불러오기', str(config.ROOT), 'JSON (*.json)')
        if path:
            try:
                self.populate(config.load(path))
                self.reanalyze()
                self.status.setText(path)
            except Exception as exc:
                self.status.setText(str(exc))

    def save(self):
        self.save_to(settings_path(config.ROOT / 'g2.json'))

    def save_as(self):
        path, _ = W.QFileDialog.getSaveFileName(self, 'g2 설정 저장', str(settings_path(config.ROOT / 'g2.json')), 'JSON (*.json)')
        if path:
            self.save_to(path)

    def save_to(self, path):
        try:
            config.save(path, self.value())
            self.status.setText(str(path))
        except Exception as exc:
            self.status.setText(str(exc))

    def choose_folder(self):
        path = W.QFileDialog.getExistingDirectory(self, 'g2 저장 폴더', self.directory.text())
        if path:
            self.directory.setText(path)

    def open_result(self):
        path, _ = W.QFileDialog.getOpenFileName(self, 'g2 결과 열기', self.directory.text(), 'g2 result (results.json)')
        if path:
            try:
                from .storage import load_result
                report, c, data = load_result(path)
                self.populate(c, analysis_only=True)
                self.source = path
                self.render(data, c)
                self.status.setText(report['status'] + ' · ' + path)
            except Exception as exc:
                self.status.setText(str(exc))
        self.controls()

    def export_analysis(self):
        path, _ = W.QFileDialog.getSaveFileName(self, '현재 g2 분석 저장',
            str(Path(self.source).parent / ('analysis_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '.json')) if self.source else self.directory.text(), 'JSON (*.json)')
        if path:
            try:
                from .storage import save_analysis
                if Path(path).name.lower() == 'results.json':
                    raise ValueError('원본 results.json과 다른 파일 이름을 선택하세요.')
                save_analysis(path, deepcopy(self.data), self.analysis_settings(), self.source)
                self.status.setText('현재 분석 저장: ' + path)
            except Exception as exc:
                self.status.setText(str(exc))

    def add_to_queue(self):
        try:
            queue = getattr(self.host, 'queue_tab', None)
            if queue is None or queue.still_running():
                raise RuntimeError('메인 앱에서 Queue를 중지한 뒤 추가하세요.')
            from labremote.runtime.experiment_jobs import make_job
            queue.jobs.append(make_job(self, self.worker, 'g2'))
            queue.dirty = True
            queue.refresh(len(queue.jobs) - 1)
            self.status.setText('g2 설정을 Queue에 추가했습니다.')
        except Exception as exc:
            self.status.setText(str(exc))

    def still_running(self):
        return self.worker.g2_runner.running()

    def shutdown(self):
        self.timer.stop()
        self.api._stop_task(self.worker.g2_runner)
