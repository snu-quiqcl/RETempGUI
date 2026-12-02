"""CW acquisition settings; no light-output routes or mode changes."""
from copy import deepcopy
import math
from pathlib import Path
from types import SimpleNamespace

from labremote.configuration.paths import CONFIG_ROOT
from labremote.configuration.experiment_settings import read, save
from labremote.devices.fpga.mapping import hd, EDITING, RouteChoices, ROLE_KINDS, settings_path

ROOT = CONFIG_ROOT / 'operations/g2'
TICK_NS = 1.25
CLOCK_NS = 10
# Accept equal timestamp intervals after the arm transient. This also avoids
# treating the stopwatch's two-stage stop synchronizer as a zero-time photon.
GATE_ORIGIN_TICKS = 8
INPUTS = RouteChoices(tuple(k for k, v in ROLE_KINDS.items() if v == 'input'), 'stopwatch')
ANALYSIS_KEYS = ('center_ns', 'central_bins', 'antibunching', 'baseline_min_ns', 'display_bin_ticks')


def defaults():
    return dict(schema_version=1, experiment='g2', gate_ns=1000, range_ns=60.,
                trials_per_batch=50000, batches=20000, timeout_s=10.,
                center_ns=0., central_bins=1, antibunching=0., baseline_min_ns=40.,
                display_bin_ticks=1, name='CW_g2', inputs=dict(PMTA=None, PMTC=None))


def integer_ticks(value, unit, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(name + ': 유한한 숫자를 입력하세요.')
    ticks = round(value / unit)
    if not math.isclose(value, ticks * unit, abs_tol=1e-8, rel_tol=0):
        raise ValueError(f'{name}: {unit:g} ns 단위로 입력하세요.')
    return ticks


def radius(c):
    return integer_ticks(c['range_ns'], TICK_NS, '시간차 범위')


def bin_count(c):
    return 2 * radius(c) + 1


def padded_words(c):
    return 3 * ((bin_count(c) + 2) // 3)


def validate(c, *, mapping=True):
    if not isinstance(c, dict) or set(c) != set(defaults()) or type(c['schema_version']) is not int or c['schema_version'] != 1 or c['experiment'] != 'g2':
        raise ValueError('Invalid g2 settings schema')
    for key, low, high in [('gate_ns', 100, 10000), ('range_ns', 5, 600),
                           ('timeout_s', .1, 3600), ('center_ns', -600, 600),
                           ('antibunching', 0, 1), ('baseline_min_ns', 1.25, 600)]:
        value = c[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError('Invalid ' + key)
    integer_ticks(c['gate_ns'], CLOCK_NS, '검출 창')
    for key in ('range_ns', 'center_ns', 'baseline_min_ns'):
        integer_ticks(c[key], TICK_NS, key)
    for key, low, high in [('trials_per_batch', 1, 60000), ('batches', 1, 100000),
                           ('central_bins', 1, 401), ('display_bin_ticks', 1, 16)]:
        if type(c[key]) is not int or not low <= c[key] <= high:
            raise ValueError('Invalid ' + key)
    if c['central_bins'] % 2 != 1:
        raise ValueError('중앙 집계 bin 수는 홀수여야 합니다.')
    half_centers = (c['central_bins'] - 1) * TICK_NS / 2
    if abs(c['center_ns']) + half_centers >= c['baseline_min_ns'] or c['baseline_min_ns'] > c['range_ns']:
        raise ValueError('중앙 집계 구간과 정규화 기준 구간은 겹치지 않아야 합니다.')
    if c['range_ns'] + TICK_NS >= c['gate_ns'] or padded_words(c) > 1024:
        raise ValueError('시간차 범위는 검출 창보다 작고 FPGA 메모리 범위 안이어야 합니다.')
    if c['timeout_s'] <= c['trials_per_batch'] * (c['gate_ns'] + 1000) * 1e-9:
        raise ValueError('배치 timeout을 예상 FPGA 실행시간보다 크게 설정하세요.')
    if not isinstance(c['name'], str) or not c['name'].strip() or len(c['name']) > 100:
        raise ValueError('측정 이름은 1~100자로 입력하세요.')
    inputs = c['inputs']
    if not isinstance(inputs, dict) or set(inputs) != {'PMTA', 'PMTC'}:
        raise ValueError('Select two detector inputs')
    if mapping and not EDITING.get():
        if any(name not in INPUTS for name in inputs.values()):
            raise ValueError('D1, D2에 stopwatch 입력을 선택하세요.')
        if len({getattr(hd, n + '_stopwatch_result') for n in inputs.values()}) != 2:
            raise ValueError('D1과 D2는 서로 다른 물리 입력이어야 합니다.')
    return deepcopy(c)


def hardware(c):
    result = SimpleNamespace(Trigger_level=hd.Trigger_level)
    for role, name in c['inputs'].items():
        for suffix in ('stopwatch_result', 'stopwatch_reset', 'stopwatch_start', 'stopwatch_stopped_TLI'):
            setattr(result, role + '_' + suffix, getattr(hd, name + '_' + suffix))
    return result


def load(path=None):
    path = Path(path or settings_path(ROOT / 'g2.json'))
    return validate(read(path)) if path.exists() else validate(defaults())
