"""Rabi scan settings and fit summaries, independent of device I/O."""
from copy import deepcopy
from decimal import Decimal
from labremote.experiments.characterization.rabi import model as rabi
from labremote.experiments.characterization.spam_scan import model as rf


def validate(value):
    c = deepcopy(value)
    if set(c) != {'schema_version', 'experiment', 'rabi', 'mw', 'detector', 'restore'}:
        raise ValueError('Invalid Rabi scan settings')
    if c['schema_version'] != 1 or c['experiment'] != 'rabi_scan':
        raise ValueError('Unsupported Rabi scan schema')
    c['rabi'] = rabi.validate(c['rabi'])
    if c['mw']['family'] not in ('windfreak', 'sg384', 'anapico', 'dds4') or c['mw']['parameter'] != 'frequency':
        raise ValueError('Rabi scan에는 MW 장비의 주파수 축을 선택하세요.')
    if rf.is_dds_frequency(c['mw']) and 'dds_clock_hz' not in c['mw']:
        raise ValueError('DDS system clock을 지정하세요.')
    for row in rf.axis_plan(c['mw']):
        rabi.validate_frequency(row['applied']*1e6)
    if c['detector'] not in rabi.comparison_roles(c['rabi']):
        raise ValueError('Fit 검출값은 활성 PMT 또는 PMT1+PMT2 합산을 선택하세요.')
    if type(c['restore']) is not bool:
        raise ValueError('restore must be boolean')
    return c


def points_from_step(start, stop, step):
    """Require an exact inclusive grid; never silently change the stop value."""
    for name, value in [('Start', start), ('Stop', stop), ('Step', step)]:
        rf.number(value, name)
    a, b, d = map(lambda x: Decimal(str(x)), (start, stop, step))
    if d <= 0 or b <= a:
        raise ValueError('Start < Stop, Step > 0으로 지정하세요.')
    intervals = (b-a)/d
    nearest = round(intervals)
    if abs(intervals-nearest) > Decimal('0.000000001'):
        raise ValueError('(Stop − Start)가 Step의 정수 배수가 되어야 합니다.')
    n = int(nearest)+1
    if not 2 <= n <= 501:
        raise ValueError('주파수 점 개수는 2–501이어야 합니다.')
    return n


def fit_metrics(data, detector):
    curve = next((c for c in (data or {}).get('curves', []) if c.get('detector', 'PMT') == detector), None)
    fit = curve['fit'] if curve is not None else {'valid': False, 'reason': 'No Rabi curve'}
    valid = bool(fit.get('valid'))
    return dict(valid=valid, reason='' if valid else fit.get('reason', 'Fit unavailable'),
                rabi_frequency_hz=fit.get('frequency_hz') if valid else None,
                amplitude=fit.get('amplitude') if valid else None,
                pi_time_us=fit.get('pi_time_us') if valid else None,
                fit=deepcopy(fit))


def draw(figure, records, detector, selected=None, analysis=None):
    import numpy as np
    figure.clear()
    freq_ax, amp_ax, curve_ax = figure.subplots(3, 1)
    xs = [p.get('frequency_mhz') if p.get('frequency_mhz') is not None else p['planned_mhz'] for p in records]
    for ax, key, ylabel in ((freq_ax, 'rabi_frequency_hz', 'Rabi frequency (kHz)'), (amp_ax, 'amplitude', 'Fit amplitude A')):
        values = [p.get('metrics', {}).get(key) for p in records]
        ys = [np.nan if v is None else v/1000 if key == 'rabi_frequency_hz' else v for v in values]
        ax.plot(xs, ys, 'o-'); ax.set(xlabel='MW frequency (MHz)', ylabel=ylabel); ax.grid(alpha=.3)
    curve = next((c for c in (analysis or {}).get('curves', []) if c.get('detector', 'PMT') == detector), None)
    if curve is not None:
        t = np.asarray(curve['time_us']); y = curve['population']
        curve_ax.errorbar(t, y, yerr=curve.get('population_sem'), fmt='o', label=rabi.detector_label(detector))
        f = curve['fit']
        if f.get('valid') and len(t):
            xx = np.linspace(float(t.min()), float(t.max()), 700)
            curve_ax.plot(xx, f['offset'] + f['amplitude'] * np.sin(np.pi*f['frequency_hz']*xx*1e-6)**2, label='Fit')
        curve_ax.legend()
    elif selected is not None:
        curve_ax.text(.5, .5, 'Rabi data unavailable', ha='center', transform=curve_ax.transAxes)
    curve_ax.set(xlabel='MW pulse time (us)', ylabel='Bright population', ylim=(-.05, 1.05))
    curve_ax.grid(alpha=.3)
    if selected is not None and selected < len(records):
        p = records[selected]
        curve_ax.set_title(f"{xs[selected]:.10g} MHz · {p.get('status', '')} · {p.get('metrics', {}).get('reason', '')}")
    figure.tight_layout()


def draw_runs(figure, runs):
    """Keep repeats distinct; fitted parameters are not pooled photon counts."""
    import numpy as np
    figure.clear(); axes=figure.subplots(2,1)
    for i,run in enumerate(runs):
        records=run['points'];label=f"Run {i+1}"+(f" · cycle {run['cycle']}" if 'cycle' in run else '')
        xs=[p['frequency_mhz'] if p.get('frequency_mhz') is not None else p['planned_mhz'] for p in records]
        for ax,key,scale in ((axes[0],'rabi_frequency_hz',1000),(axes[1],'amplitude',1)):
            ys=[p.get('metrics',{}).get(key) for p in records]
            ax.plot(xs,[v/scale if v is not None else np.nan for v in ys],'o-',label=label)
    for ax,ylabel in zip(axes,('Rabi frequency (kHz)','Fit amplitude A')):
        ax.set(xlabel='MW frequency (MHz)',ylabel=ylabel);ax.grid(alpha=.3)
        if runs:ax.legend(fontsize=8)
    figure.tight_layout()
