"""One chamber per experiment slot, with the standard Decay routing editor."""
from copy import deepcopy
from pathlib import Path

from PyQt5 import QtCore, QtWidgets as W

from labremote.api.devices import Devices, device_api
from labremote.configuration import experiment_settings
from labremote.devices.fpga.mapping import bound_methods
from labremote.experiments.decay import config as decay
from labremote.ui.change_refresh import ChangeRefresh
from labremote.ui.experiment_mapping import MappingEditor
from labremote.ui.experiment_sidebar import install_settings_toggle
from labremote.ui.input_restore import bind_restore
from labremote.ui.task_updates import subscribe
from . import model
from .plots import AlignPlots


def section(layout, label, expanded):
    toggle = W.QToolButton()
    toggle.setText(label.replace('&', '&&'))
    toggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
    toggle.setCheckable(True)
    toggle.setProperty('persistInput', False)
    toggle.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
    toggle.setStyleSheet('QToolButton { color:#69dccb; text-align:left; font-weight:bold; padding:5px; }')
    layout.addWidget(toggle)
    body = W.QWidget()
    layout.addWidget(body)
    form = W.QFormLayout(body)
    form.setContentsMargins(4, 2, 4, 5)
    form.setRowWrapPolicy(W.QFormLayout.WrapLongRows)
    form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)

    def reveal(opened):
        body.setVisible(opened)
        toggle.setArrowType(QtCore.Qt.DownArrow if opened else QtCore.Qt.RightArrow)

    toggle.toggled.connect(reveal)
    toggle.setChecked(expanded)
    reveal(expanded)
    return form


def number(key, low, high, decimals=0):
    box = W.QDoubleSpinBox() if decimals else W.QSpinBox()
    box.setObjectName(key)
    if decimals:
        box.setDecimals(decimals)
        box.setSingleStep(10 ** -min(decimals, 2))
    box.setRange(low, high)
    box.setKeyboardTracking(False)
    box.setMinimumWidth(100)
    return box


@bound_methods('decay', editor=True)
class FiberAlignTab(W.QWidget):
    def __init__(self, worker, bindings, chamber, parent=None):
        super().__init__(parent)
        self.worker, self.bindings, self.chamber = worker, bindings, chamber
        self.api = device_api(worker)
        self.fields, self.decay_fields, self.groups = {}, {}, {}
        self._loading = True
        self._profiles = {}
        self.own_handle = None
        self._result_key = None
        root = W.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        split = W.QSplitter()
        root.addWidget(split)
        left = W.QWidget()
        split.addWidget(left)
        left.setMinimumWidth(356)
        sidebar = W.QVBoxLayout(left)
        sidebar.setContentsMargins(0, 0, 0, 0)
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        sidebar.addWidget(scroll)
        self.settings_panel = W.QWidget()
        scroll.setWidget(self.settings_panel)
        settings = W.QVBoxLayout(self.settings_panel)
        settings.setContentsMargins(5, 4, 5, 4)
        settings.setSpacing(3)
        align = section(settings, 'Alignment settings', True)
        for key, (label, lo, hi, decimals, default) in model.FIELDS.items():
            if key == 'x_step_um':
                row = W.QHBoxLayout()
                for group in model.GROUPS:
                    check = self.groups[group] = W.QCheckBox(group.title())
                    check.setObjectName(group)
                    check.toggled.connect(self.controls)
                    row.addWidget(check)
                align.addRow(row)
            box = self.fields[key] = number(key, lo, hi, decimals)
            align.addRow(label, box)
        self.fields['target_pct'].setToolTip('Two consecutive measurements ≥ target at the same position')
        self.fields['max_steps'].setToolTip('Moves per axis per trial, including return. Also limits distance from origin in steps.')
        self.fields['change_pct'].setToolTip('Relative change from the preceding measurement, in either direction')
        align.addRow(W.QLabel('First move: +X, +Y  ·  Target requires 2 readings'))

        main = section(settings, 'Decay settings', True)
        self.mode = W.QComboBox()
        for mode in decay.MODES:
            self.mode.addItem(decay.LABELS[mode], mode)
        self.signal = W.QComboBox()
        main.addRow('Mode', self.mode)
        main.addRow('Signal', self.signal)
        timing = section(settings, 'Timing & detection', False)
        routes = section(settings, 'FPGA mapping & AUX', False)
        labels = {'run_number': 'Cooling groups', 'wo_cooling_number': 'Pulses / group',
                  'outer_loop_in_fpga': 'FPGA loops / batch', 'outer_loop': 'PC batches',
                  'DECAY_THRESHOLD': 'Decay threshold (bin)'}
        for key, label, lo, hi in decay.FIELDS:
            if key == 'reference_tau_ns':
                continue
            decimals = 2 if key in decay.TIME_LABELS or key == 'timeout_s' else 0
            box = self.decay_fields[key] = number(key, decay.time_to_display(key, lo),
                                                  decay.time_to_display(key, hi), decimals)
            box.setToolTip(decay.TIME_LABELS.get(key, label))
            form = main if key in labels else routes if key.startswith('aux') else timing
            form.addRow(labels.get(key, decay.TIME_LABELS.get(key, label)), box)
            box.valueChanged.connect(self.summary)
            bind_restore(box, after=(self.mode,), finished=self.summary)
        self.trial_summary = W.QLabel()
        self.trial_summary.setStyleSheet('color:#69dccb; font-weight:bold')
        main.addRow(self.trial_summary)
        self.import_btn = W.QPushButton('Reload Decay profile for this mode')
        self.import_btn.setToolTip('Import the saved Decay settings and mapping. Keep PC batches per point.')
        self.import_btn.clicked.connect(self.reload_decay)
        main.addRow(self.import_btn)
        self.mapping = MappingEditor(worker, 'decay', dict(mode='171_dual', roles={}), parent=self)
        routes.insertRow(0, self.mapping)
        self.mapping_note = W.QLabel()
        self.mapping_note.setWordWrap(True)
        self.mapping_note.setStyleSheet('color:#f3c46b')
        main.addRow(self.mapping_note)
        self.mapping.changed.connect(self.check_routes)
        settings.addStretch()
        self.mode.currentIndexChanged.connect(self.mode_changed)
        bind_restore(self.mode, changed=self.mode_changed)
        bind_restore(self.signal, after=(self.mode,))
        presets = W.QHBoxLayout()
        sidebar.addLayout(presets)
        self.load_btn, self.save_btn = W.QPushButton('Load preset'), W.QPushButton('Save preset')
        for b, fn in ((self.load_btn, self.load_settings), (self.save_btn, self.save_settings)):
            presets.addWidget(b)
            b.clicked.connect(fn)
        self.start_btn = W.QPushButton('▶  Start ' + chamber + ' Fiber Align')
        self.start_btn.setStyleSheet('QPushButton:enabled {background:#69dccb;color:#101827;font-weight:bold;}')
        self.stop_btn = W.QPushButton('Stop')
        self.stop_btn.setStyleSheet('QPushButton:enabled {background:#82394d;color:white;}')
        self.start_btn.clicked.connect(self.start)
        self.stop_btn.clicked.connect(self.stop)
        # Keep Stop reachable even with the entire settings sidebar hidden.
        right = W.QWidget()
        split.addWidget(right)
        results = W.QVBoxLayout(right)
        results.setContentsMargins(2, 0, 2, 2)
        bar = W.QHBoxLayout()
        results.addLayout(bar)
        bar.addWidget(self.start_btn)
        bar.addWidget(self.stop_btn)
        self.status = W.QLabel('Ready')
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(80)
        bar.addWidget(self.status, 1)
        self.plots = AlignPlots()
        results.addWidget(self.plots, 1)
        self.folder = W.QLabel()
        self.folder.setWordWrap(True)
        self.folder.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        results.addWidget(self.folder)
        self.settings_toggle = install_settings_toggle(split, left)
        self.settings_toggle.setChecked(True)
        try:
            path = model.path(chamber)
            self.populate(experiment_settings.read(path) if path.exists() else model.defaults(chamber))
        except Exception as exc:
            self.populate(model.defaults(chamber))
            self.status.setText('Settings load: ' + str(exc))
        self.updates = subscribe(self, worker, self.progress, 'FIBER_ALIGN', chamber=chamber)
        self.timer = ChangeRefresh(self, connections=('motors',), kinds=('connected','disconnected','task_changed'))
        self.timer.timeout.connect(self.controls)
        self.timer.start(400)
        self.controls()

    def populate(self, c):
        c = model.validate(c, self.chamber)
        self._loading = True
        try:
            for key, box in self.fields.items():
                box.setValue(c[key])
            for key, check in self.groups.items():
                check.setChecked(c[key])
            self._profiles.clear()
            self.apply_decay(c['decay'], c['signal'])
        finally:
            self._loading = False
        self.summary()
        self.controls()

    def apply_decay(self, d, signal):
        self._decay = deepcopy(d)
        dual = d['mode'].endswith('dual')
        self.mode.setCurrentIndex(self.mode.findData(d['mode']))
        self.signal.clear()
        self.signal.addItem('PMT1', 'PMT1')
        if dual:
            self.signal.addItem('PMT2', 'PMT2')
            self.signal.addItem('PMT1 + PMT2', 'sum')
        self.signal.setCurrentIndex(max(0, self.signal.findData(signal)))
        for key, box in self.decay_fields.items():
            box.setValue(decay.time_to_display(key, d[key]))
        self.decay_fields['waiting_time_for_AOM_on'].setEnabled(not dual)
        self.mapping.set_settings(d)
        self.check_routes()

    def check_routes(self):
        missing = [path[-1] for path, box in self.mapping.choices.items()
                   if box.currentData() in (None, 'missing')]
        self.mapping_note.setText('Check FPGA mapping: ' + ', '.join(missing) if missing else '')
        self.mapping_note.setVisible(bool(missing))

    def reload_decay(self):
        self._loading = True
        try:
            d = model.decay_profile(self.chamber, self.mode.currentData())
            d['outer_loop'] = self.decay_fields['outer_loop'].value()
            self.apply_decay(d, self.signal.currentData())
            self.status.setText('Decay profile loaded · PC batches unchanged')
        except Exception as exc:
            self.status.setText(str(exc))
        finally:
            self._loading = False
        self.summary()

    def mode_changed(self):
        if self._loading:
            return
        self._loading = True
        old = self._decay['mode']
        mode = self.mode.currentData()
        try:
            self._profiles[old] = (self.decay_value(), self.signal.currentData())
            if mode not in self._profiles:
                self._profiles[mode] = (model.decay_profile(self.chamber, mode), 'sum')
            self.apply_decay(*self._profiles[mode])
        except Exception as exc:
            self.mode.setCurrentIndex(self.mode.findData(old))
            self.status.setText(str(exc))
        finally:
            self._loading = False
        self.summary()

    def summary(self):
        if not self._loading:
            n = model.trials({key: box.value() for key, box in self.decay_fields.items()})
            self.trial_summary.setText(f'{n:,} pulse trials / point')

    def decay_value(self):
        d = deepcopy(self._decay)
        for key, box in self.decay_fields.items():
            d[key] = decay.time_from_display(key, box.value())
        return self.mapping.apply(d)

    def value(self):
        return model.validate(dict(schema_version=1, experiment='fiber_align', chamber=self.chamber,
                                   signal=self.signal.currentData(), decay=self.decay_value(),
                                   **{k: box.value() for k, box in self.fields.items()},
                                   **{k: box.isChecked() for k, box in self.groups.items()}), self.chamber)

    def start(self):
        try:
            c = self.value()
            devices = Devices(self.bindings())
            motors = [devices.motor(name) for name in model.motors_for(c, self.chamber)]
            self.own_handle = self.api.run_fiber_align(self.chamber, settings=c, motors=motors)
            if self.own_handle.error:
                raise self.own_handle.error
            self.status.setText('Starting…')
        except KeyError as exc:
            self.status.setText('Connect motor: ' + str(exc))
        except Exception as exc:
            self.status.setText(str(exc))
        self.controls()

    def stop(self):
        if self.own_handle is not None and not self.own_handle.done.is_set():
            self.own_handle.request_cancel()
            self.status.setText('Stopping…')

    def controls(self):
        if self._loading:
            return
        busy = any(t.running() for t in self.worker._background_tasks)
        ready = self.worker.ps is not None and not self.worker.connection_error
        names = {b.worker.name for f, b in self.bindings().values() if f == 'motors'
                 and b.worker.ps is not None and not b.worker.connection_error and not b.worker._closing}
        selected = {key: box.isChecked() for key, box in self.groups.items()}
        needed = {name for _, _, name in model.axes(dict(selected, chamber=self.chamber), self.chamber)}
        missing = sorted(needed - names)
        self.start_btn.setEnabled(bool(needed) and not missing and ready and not busy)
        self.start_btn.setToolTip('Connect: ' + ', '.join(missing) if missing else 'Start alignment')
        self.stop_btn.setEnabled(self.own_handle is not None and not self.own_handle.done.is_set())
        self.load_btn.setEnabled(not busy)
        self.settings_panel.setEnabled(not busy)

    def progress(self, label, state):
        if state.get('run_id') != getattr(self.worker.fiber_align_runners[self.chamber].handle, 'request_id', None):
            return
        self.controls()
        self.folder.setText(state.get('folder', ''))
        history = state.get('history', [])
        description = state.get('error') or state.get('reason') or state.get('phase', '')
        if state.get('outcome') == 'verified' and not state.get('error'):
            description = '✓ Target verified 2/2'
        if history:
            p = history[-1]
            change = '' if p['change_pct'] is None else f" ({p['change_pct']:+.1f}%)"
            trial = state.get('trial', 0)
            stage = f"Trial {trial} / {state['configuration']['max_trials']}" if trial else 'Initial check'
            description = f"{stage} · #{len(history)} · {p['ratio_pct']:.6f}%{change} · " + description
        self.status.setText(description)
        key = state['run_id'], len(history)
        if self._result_key != key:
            self._result_key = key
            self.plots.show_data(state)

    def save_settings(self):
        try:
            from labremote.ui.mapping_persistence import persist
            c = self.value()
            path, _ = W.QFileDialog.getSaveFileName(self, 'Save Fiber Align preset', str(model.path(self.chamber)), 'JSON (*.json)')
            if path:
                if Path(path) == model.path(self.chamber):
                    persist(self)
                    if not Path(path).exists():
                        experiment_settings.save(path, c)
                else:
                    experiment_settings.save(path, c)
                self.status.setText('Saved ' + path)
        except Exception as exc:
            self.status.setText(str(exc))

    def load_settings(self):
        path, _ = W.QFileDialog.getOpenFileName(self, 'Load Fiber Align preset',
                                               str(model.path(self.chamber).parent), 'JSON (*.json)')
        if path:
            try:
                self.populate(experiment_settings.read(path))
                self.status.setText('Loaded ' + path)
            except Exception as exc:
                self.status.setText(str(exc))

    def shutdown(self):
        self.timer.stop()
        self.updates.timer.stop()
