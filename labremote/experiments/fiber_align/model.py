"""Position limits and the measurement-by-measurement fiber alignment policy."""
from copy import deepcopy
import math

from labremote.configuration.paths import CONFIG_ROOT
from labremote.configuration.roles import scan_roles
from labremote.devices.fpga.mapping import settings_path
from labremote.experiments.decay import config as decay

GROUPS = ('collection', 'excitation')
ROLES = scan_roles()
# Label, minimum, maximum, decimals, default
FIELDS = {
    'target_pct': ('Target count ratio (%)', 0.000001, 100., 6, 0.240),
    'change_pct': ('Change threshold (%)', 0.01, 100., 2, 10.),
    'max_trials': ('Max trials', 1, 100, 0, 3),
    'max_steps': ('Steps per axis', 1, 100, 0, 5),
    'settle_ms': ('Settle (ms)', 0., 60000., 2, 100.),
    'x_step_um': ('Shared X step (µm)', 0.001, 12000., 3, 0.2),
    'y_step_um': ('Shared Y step (µm)', 0.001, 12000., 3, 0.2),
}


def path(chamber):
    return settings_path(CONFIG_ROOT / 'operations' / 'fiber_align' / f'{chamber}.json')


def decay_profile(chamber, mode):
    """Seed a new mode from this FPGA's Decay profile; one PC batch per position."""
    saved = settings_path(decay.ROOT / f'{chamber}_{mode}.json')
    d = decay.load(chamber, mode) if saved.exists() else decay.defaults(chamber, mode)
    d['outer_loop'] = 1
    return d


def defaults(chamber):
    return dict(schema_version=1, experiment='fiber_align', chamber=chamber,
                collection=True, excitation=True, signal='sum',
                decay=decay_profile(chamber, '171_dual'),
                **{key: spec[-1] for key, spec in FIELDS.items()})


def axes(c, chamber):
    if chamber not in ('EA', 'EC') or c.get('chamber') != chamber:
        raise ValueError('Fiber Align chamber mismatch')
    base = 0 if chamber == 'EA' else 2
    for index, group in enumerate(GROUPS):
        if c[group]:
            for axis, name in zip('xy', ROLES[base + index]['axes']):
                if not name.startswith(chamber + '_'):
                    raise ValueError('Scan motor belongs to another chamber: ' + name)
                yield group, axis, name


def motors_for(c, chamber):
    names = [name for _, _, name in axes(c, chamber)]
    if not names or len(names) != len(set(names)):
        raise ValueError('Select at least one group with distinct X/Y motors')
    return names


def validate(c, chamber):
    expected = {'schema_version', 'experiment', 'chamber', 'decay', 'signal', *GROUPS, *FIELDS}
    if (not isinstance(c, dict) or set(c) != expected or c['schema_version'] != 1
            or c['experiment'] != 'fiber_align' or any(type(c[g]) is not bool for g in GROUPS)):
        raise ValueError('Invalid Fiber Align settings')
    motors_for(c, chamber)
    for key, (label, low, high, decimals, _) in FIELDS.items():
        v = c[key]
        if (type(v) not in (float, int) or not math.isfinite(v) or not low <= v <= high
                or not decimals and type(v) is not int):
            raise ValueError('Invalid ' + label)
    d = decay.validate(c['decay'])
    if d['chamber'] != chamber:
        raise ValueError('Decay and Fiber Align chamber mismatch')
    if c['signal'] not in ('sum', 'PMT1', 'PMT2') or (c['signal'] == 'PMT2' and d['mode'].endswith('single')):
        raise ValueError('Select a measured PMT channel')
    return deepcopy(c)


def trials(d):
    return d['outer_loop'] * d['outer_loop_in_fpga'] * d['run_number'] * d['wo_cooling_number']


def align(c, measure, record):
    """One new observation per move. Only confirmation remeasures a stationary point.

    measure(trial, motor, signed_step, kind) returns a fresh measurement dict.
    record(point) commits it once the decision for that point is known.
    """
    current = None
    offsets = dict.fromkeys(motors_for(c, c['chamber']), 0)
    limit = c['max_steps']
    threshold = c['change_pct']

    def sample(trial, group='', axis='', motor='', step=0, kind='move'):
        nonlocal current
        p = measure(trial, motor, step, kind)
        previous = current
        current = p['ratio_pct']
        p.update(trial=trial, group=group, axis=axis, motor=motor, step=step, kind=kind,
                 change_pct=None if previous is None else 100 * (current / previous - 1))
        if not math.isfinite(current) or current <= 0:
            record(dict(p, action='No signal'))
            raise ValueError('No decay signal. Check ion, gate and PMT before moving.')
        return p

    def confirmed(p):
        if current < c['target_pct']:
            return False
        confirm = sample(p['trial'], p['group'], p['axis'], p['motor'], kind='confirm')
        passed = current >= c['target_pct']
        record(dict(confirm, action='Verified' if passed else 'Unconfirmed'))
        return passed

    p = sample(0, kind='initial')
    record(dict(p, action='Initial'))
    if confirmed(p):
        return True

    for trial in range(1, c['max_trials'] + 1):
        for group, axis, name in axes(c, c['chamber']):
            direction, rising, returning = 1, False, False
            for n in range(limit):
                # The search envelope stays anchored at the pre-run position.
                if abs(offsets[name] + direction) > limit:
                    break
                offsets[name] += direction
                p = sample(trial, group, axis, name, direction, 'return' if returning else 'move')
                change = p['change_pct']
                if returning:
                    action = 'Returned'
                elif abs(change) + 1e-10 < threshold:
                    action = 'Plateau'
                elif change > 0:
                    rising = True
                    action = 'Continue'
                else:
                    # First probe downhill: explore the negative side. After
                    # climbing, undo one downhill step and finish this axis.
                    returning = rising or direction < 0
                    direction *= -1
                    action = 'Return' if returning else 'Reverse'
                if action in ('Continue', 'Return', 'Reverse') and (
                        n + 1 == limit or abs(offsets[name] + direction) > limit):
                    action = 'Step limit'
                record(dict(p, action=action))
                if action in ('Plateau', 'Returned', 'Step limit'):
                    break
        if confirmed(p):
            return True
    return False
