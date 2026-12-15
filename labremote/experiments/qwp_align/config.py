"""Isolated QWP settings. Timings in settings use integer 10 ns clocks."""
from copy import deepcopy
import math
from pathlib import Path

from labremote.configuration.experiment_settings import read
from labremote.configuration.paths import CONFIG_ROOT
from labremote.devices.fpga import mapping, routing
from labremote.experiments.decay import config as decay
from labremote.experiments.characterization.rabi import model as rabi

MODES = {'mw_decay': 'MW Decay', 'readout': 'Decay Readout'}
ROOT = CONFIG_ROOT / 'operations' / 'qwp_align'
BIN_NS = 1.25
MAX_EVENTS = 500
MAX_PAIRED_EVENTS = 499  # 2 rows per event plus trailers within 1,000 FIFO rows


def dual_event(c):
    return c.get('decay_pmt_count', 1) == 2 or c.get('readout_pmt_count', 1) == 2


def max_events(c):
    return MAX_PAIRED_EVENTS if dual_event(c) else MAX_EVENTS


def detector_options(mode):
    options = {'decay_pmt_count': 'PMT2'}
    if mode == 'readout':
        options['readout_pmt_count'] = 'READOUT2'
    return options


TIMES = {**decay.TIME_LABELS, 'T_MW': 'MW pulse (µs)', 'T_DET': 'Detection (µs)'}
TIMES['TIME_INIT'] = 'Initialization (µs)'
TIMES['waiting_time_for_AOM_on'] = 'AOM on wait (µs)'
COMMON = (
    ('angle_deg', 'QWP 각도 기록 (°)', -360., 360., 0.),
    ('batch_trials', '배치당 최대 펄스 / 조건', 1, 65535, 10000),
    ('wo_cooling_number', '냉각 그룹당 펄스', 1, 65535, 10),
    ('TIME_COOL', 'Cooling', 0, 65535, 500),
    ('TIME_INIT', 'Initialization', 5, 65535, 100),
    ('waiting_time_for_AOM_off', 'AOM off', 3, 65535, 100),
    ('waiting_time_for_AOM_on', 'AOM on', 3, 65535, 100),
    ('waiting_time_for_stopwatch', 'Stopwatch', 4, 65535, 20),
    ('MAX_TIME_DIFFERENCE', 'Histogram bins (3의 배수)', 3, 510, 102),
    ('SIGNAL_THRESHOLD', '수집 시작 (bin)', 0, 509, 70),
    ('DECAY_THRESHOLD', 'Decay 시작 (bin)', 0, 509, 70),
    ('timeout_s', '배치 timeout (s)', 0.1, 3600., 120.),
)
AUX_PHASES = {
    'mw_decay': {'start': '시작', 'end': '종료'},
    'readout': {'start': '시작', 'detection': 'Detection', 'end': '종료'},
}
SPECIFIC = {
    'mw_decay': (
        ('shots', '조건별 광펄스 수', 1, 100000000, 50000),
        ('block_size', '교대 단위 (0 = ON 후 OFF)', 0, 100000000, 1000),
        ('target_mf', '목표 mF 기록', -1, 1, 1),
        ('T_MW', 'MW pulse', 7, 65535, 8000),
    ),
    'readout': (
        ('goal', '목표 판독 수', 1, 10000000, 1000),
        ('max_attempts', '최대 광펄스 수', 1, 1000000000, 2000000),
        ('T_DET', 'Detection', 1, 65535, 6000),
        ('N_threshold', 'Bright (counts ≥)', 0, 131070, 2),
    ),
}


def fields(mode):
    aux = tuple((f'aux{i}_{phase}', f'AUX{i} {label}', 0, 1, 1)
                for i in (1, 2) for phase, label in AUX_PHASES[mode].items())
    ordered = COMMON[:1] + SPECIFIC[mode] + COMMON[1:] + aux
    # Readout never acquires the earlier prompt window.
    return tuple(f for f in ordered if mode != 'readout' or f[0] != 'SIGNAL_THRESHOLD')


def to_clocks(key, us):
    clocks = us * 100
    if not math.isfinite(clocks) or not math.isclose(clocks, round(clocks), abs_tol=1e-8, rel_tol=0):
        raise ValueError(f'{key}: 0.01 µs 단위로 입력하세요.')
    return round(clocks)


def identity(chamber, mode):
    if chamber not in ('EA', 'EC') or mode not in MODES:
        raise ValueError('Invalid QWP Align chamber or mode')
    return dict(schema_version=1, experiment='qwp_align', chamber=chamber, mode=mode)


def path(chamber, mode):
    identity(chamber, mode)
    return mapping.settings_path(ROOT / f'{chamber}_{mode}.json')


def _reference(relative, fallback, experiment):
    # Only read an existing profile. settings_path would migrate/write another tab.
    state = mapping.CURRENT.get()
    if state is None:
        return fallback
    profile = state[0]
    existing = ROOT.parent / 'fpga' / profile.device_id / relative
    source = read(existing) if existing.exists() else fallback
    return routing.normalize(source, experiment, profile=profile)


def defaults(chamber, mode):
    c = identity(chamber, mode)
    d = _reference(f'decay/{chamber}_171_single.json', decay.defaults(chamber, '171_single'), 'decay')
    r = _reference(f'characterization/rabi_{chamber}.json', rabi.defaults(chamber), 'rabi')
    for key, _, _, _, default in fields(mode):
        c[key] = d.get(key, default)
    roles = d['roles']
    c['roles'] = {k: roles.get(k) for k in ('PMT1','SYNC','AOM','TRIG','EOM_7G1','EOM_7G2','EOM_2G','AUX1','AUX2')}
    c['roles']['MW'] = r['roles'].get('MW')
    if mode == 'readout':
        c.update(T_DET=r['T_det'], N_threshold=r['N_threshold'], batch_trials=50000)
        for i in (1, 2):
            c[f'aux{i}_detection'] = c[f'aux{i}_start']
        c['roles']['READOUT'] = r['roles'].get('PMT')
    for key, role in detector_options(mode).items():
        c[key] = 1
        c['roles'][role] = None
    return c


def validate(c, chamber=None, mode=None, *, editing=False):
    if not isinstance(c, dict):
        raise ValueError('Expected QWP settings')
    base = identity(chamber or c.get('chamber'), mode or c.get('mode'))
    specs = fields(base['mode'])
    c = deepcopy(c)
    options = detector_options(base['mode'])
    if not isinstance(c.get('roles'), dict):
        raise ValueError('Invalid QWP pin roles')
    if base['mode'] == 'readout':
        # Older presets, queue entries and archives held AUX at its start level.
        for i in (1, 2):
            c.setdefault(f'aux{i}_detection', c.get(f'aux{i}_start'))
    for key, role in options.items():
        # Existing single-PMT settings, queued jobs and results lack these fields.
        count = c.setdefault(key, 1)
        if type(count) is not int or count not in (1, 2):
            raise ValueError(f'{key}: PMT 수는 1 또는 2입니다.')
        if count == 1:
            c['roles'][role] = None
    if (any(c.get(k) != v for k, v in base.items()) or
            set(c) != set(base) | {f[0] for f in specs} | {'roles'} | set(options)):
        raise ValueError('QWP 탭과 설정의 종류·챔버·필드가 일치하지 않습니다.')
    for key, label, lo, hi, default in specs:
        value = c[key]
        numeric = type(value) in (float, int) if isinstance(default, float) else type(value) is int
        if not numeric or not lo <= value <= hi or not math.isfinite(value):
            raise ValueError(f'{label}: {lo} … {hi}')
    if c['MAX_TIME_DIFFERENCE'] % 3 or not (c.get('SIGNAL_THRESHOLD',0) <= c['DECAY_THRESHOLD'] < c['MAX_TIME_DIFFERENCE']):
        raise ValueError('Decay 시작은 수집 범위 안에 있어야 하고 histogram bins는 3의 배수여야 합니다.')
    if c['mode'] == 'readout' and c['N_threshold'] > 65535*c['readout_pmt_count']:
        raise ValueError('형광 판독 PMT 1개의 Bright 기준은 65,535 이하입니다.')
    roles = c['roles']
    routes = routing.routes('qwp_align', c, all_fields=True)
    if set(roles) != {r.role for r in routes}:
        raise ValueError('Invalid QWP pin roles')
    if any(t is not None and not isinstance(t, str) for t in roles.values()):
        raise ValueError('Invalid FPGA signal nickname')
    if not editing:
        routing.validate(c, 'qwp_align')
        pins = {role: mapping.resolve_signal(token) for role, token in roles.items() if token}
        # Stopwatch times are latched before fluorescence counters are reset.
        for inactive in (('READOUT','READOUT2'), ('PMT1','PMT2')):
            active = {}
            for role, pin in pins.items():
                if role in inactive:
                    continue
                if pin in active:
                    first = active[pin]
                    raise ValueError(f'{first}와 {role}에 같은 핀({pin})이 지정됐습니다. 서로 다른 핀을 선택하세요.')
                active[pin] = role
    return c


def load(chamber, mode, filename=None, *, editing=False):
    selected = Path(filename) if filename is not None else path(chamber, mode)
    c = read(selected) if filename is not None or selected.exists() else defaults(chamber, mode)
    return validate(c, chamber, mode, editing=editing)
