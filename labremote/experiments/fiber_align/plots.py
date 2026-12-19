"""UI projections of the active or most recently completed Fiber Align job."""
import numpy as np
from PyQt5 import QtWidgets as W
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator


class AlignPlots(W.QWidget):
    def __init__(self):
        super().__init__()
        self.state = {}
        root = W.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.tabs = W.QTabBar()
        self.tabs.setExpanding(False)
        for title in ('History', 'Position', 'Histogram'):
            self.tabs.addTab(title)
        root.addWidget(self.tabs)
        self.figure = Figure(figsize=(7, 5), facecolor='#101827')
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.canvas.setMinimumSize(250, 250)
        self.canvas.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Ignored)
        root.addWidget(self.canvas, 1)
        self.note = W.QLabel()
        self.note.setWordWrap(True)
        root.addWidget(self.note)
        self.tabs.currentChanged.connect(self.draw)
        self.draw()

    def show_data(self, state):
        self.state = state
        self.draw()

    def draw(self):
        self.figure.clear()
        page = self.tabs.currentIndex()
        history = self.state.get('history', [])
        c = self.state.get('configuration', {})
        if page == 2:
            ax = self.figure.add_subplot(111)
            self.style(ax, 'Last Decay histogram', 'PMT − SYNC (ns)', 'Counts / bin')
            hist = self.state.get('histogram')
            if hist is not None:
                for i, values in enumerate(hist):
                    ax.step(np.arange(len(values)) * 1.25, values, where='mid', label=f'PMT{i+1}',
                            color=('#69dccb', '#61baff')[i])
                ax.axvline(c['decay']['DECAY_THRESHOLD'] * 1.25, ls='--', color='#f3c46b', label='Decay gate')
                ax.legend(facecolor='#18273a', labelcolor='#e1e8f4', fontsize=8)
        else:
            for index, axis in enumerate('xy'):
                ax = self.figure.add_subplot(2, 1, index + 1)
                title = axis.upper() + ('-axis history' if page == 0 else '-axis position')
                self.style(ax, title, 'Measurement' if page == 0 else 'Offset from start (µm)', 'Count ratio (%)')
                if page == 0:
                    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
                if history:
                    target = c['target_pct']
                    ax.axhline(target, color='#f3c46b', ls='--', lw=1.2, label=f'Target {target:g}%')
                    # An already aligned fiber can finish without an axis move.
                    # Show both stationary readings, including a rejected spike.
                    initial = [p for p in history if not p['axis']]
                    if len(initial) > 1 or not any(p['axis'] == axis for p in history):
                        ax.plot([p['index'] if page == 0 else 0 for p in initial],
                                [p['ratio_pct'] for p in initial], 'o:', color='#bccce0', ms=4, label='Initial check')
                    for group, color in (('collection', '#69dccb'), ('excitation', '#61baff')):
                        samples = [p for p in history if p['axis'] == axis and p['group'] == group]
                        if not samples:
                            continue
                        # Include the value reused at the start of each axis,
                        # without treating it as another measurement.
                        x, y = [], []
                        last_trial = None
                        for p in samples:
                            name = p['motor']
                            if last_trial != p['trial']:
                                prev = history[p['index'] - 2]
                                if x:
                                    x.append(np.nan)
                                    y.append(np.nan)
                                x.append(self.coordinate(page, prev, name, history[0]))
                                y.append(prev['ratio_pct'])
                                last_trial = p['trial']
                            x.append(self.coordinate(page, p, name, history[0]))
                            y.append(p['ratio_pct'])
                        ax.plot(x, y, 'o-', color=color, lw=1.4, ms=4, label=group.title())
                    ax.legend(loc='best', fontsize=8, facecolor='#18273a', labelcolor='#e1e8f4')
        note = 'Count ratio = gated counts / programmed pulse trials × 100'
        if history:
            last = history[-1]
            positions = '   '.join(f'{k} {v:.3f}' for k, v in last['positions_um'].items())
            note += f"   ·   {last['counts']:,} / {last['programmed_trials']:,}\n{positions} µm"
        self.note.setText(note)
        self.figure.subplots_adjust(left=.15, right=.96, top=.91, bottom=.12, hspace=.64)
        self.canvas.draw_idle()

    @staticmethod
    def coordinate(page, p, name, first):
        if page == 0:
            return p['index']
        return p['positions_um'][name] - first['positions_um'][name]

    @staticmethod
    def style(ax, title, xlabel, ylabel):
        ax.set_facecolor('#101827')
        ax.set_title(title, loc='left', fontsize=11, color='#e1e8f4')
        ax.set_xlabel(xlabel, fontsize=9, color='#e1e8f4')
        ax.set_ylabel(ylabel, fontsize=9, color='#e1e8f4')
        ax.tick_params(colors='#aebfd3', labelsize=8)
        ax.grid(color='#35455d', lw=.6)
        for spine in ax.spines.values():
            spine.set_color('#647995')
