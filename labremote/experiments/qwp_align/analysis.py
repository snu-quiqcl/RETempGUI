"""Cumulative statistics from complete, validated QWP batches only."""
from math import sqrt


def empty(c):
    if c['mode'] == 'mw_decay':
        return {name: dict(attempts=0, valid_sync=0, histogram=[0]*c['MAX_TIME_DIFFERENCE'])
                for name in ('on', 'off')}
    return dict(attempts=0, valid_sync=0, readouts=0, histogram={})


def accumulate(data, batch):
    if 'channels' in batch:
        for name, channel in batch['channels'].items():
            result = data[name]
            result['attempts'] += channel['attempts']
            result['valid_sync'] += channel['valid_sync']
            for i, count in enumerate(channel['histogram']):
                result['histogram'][i] += count
    else:
        data['attempts'] += batch['attempts']
        data['valid_sync'] += batch['valid_sync']
        data['readouts'] += len(batch['events'])
        for _, _, count in batch['events']:
            key = str(count)
            data['histogram'][key] = data['histogram'].get(key, 0) + 1


def summarize(data, threshold):
    if 'on' in data:
        result = dict(decay_start_bin=threshold)
        for name in ('on', 'off'):
            row = data[name]
            counts = sum(row['histogram'][threshold:])
            result[name] = dict(counts=counts, rate=counts/row['attempts'] if row['attempts'] else None)
        a, b = result['on']['rate'], result['off']['rate']
        result['ratio'] = a/b if a is not None and b else None
        result['difference'] = a-b if a is not None and b is not None else None
        return result

    n = data['readouts']
    bright = sum(v for k,v in data['histogram'].items() if int(k) >= threshold)
    if sum(data['histogram'].values()) != n:
        raise ValueError('Readout histogram does not match the number of events')
    result = dict(bright_threshold=threshold, dark=n-bright, bright=bright, p0=None, p1=None,
                  delta_from_half=None, wilson95=None)
    if n:
        p = bright/n
        z = 1.95996398454
        denom = 1 + z*z/n
        center = (p + z*z/(2*n))/denom
        radius = z*sqrt(p*(1-p)/n + z*z/(4*n*n))/denom
        result.update(p0=(n-bright)/n, p1=p, delta_from_half=p-.5,
                      wilson95=[max(0., center-radius), min(1., center+radius)])
    return result


def threshold_key(c):
    return 'DECAY_THRESHOLD' if c['mode'] == 'mw_decay' else 'N_threshold'


def validate_result(c, data):
    """Reject incomplete or mismatched saved arrays before scheduling Qt draws."""
    def between(n, high):
        return type(n) is int and 0 <= n <= high

    if c['mode'] == 'mw_decay':
        for name in ('on','off'):
            row = data[name]
            values = row['histogram']
            if (not isinstance(values, list) or len(values) != c['MAX_TIME_DIFFERENCE'] or
                    not between(row['attempts'],c['shots']) or not between(row['valid_sync'],row['attempts']) or
                    any(not between(n, row['valid_sync']) for n in values) or sum(values) > row['valid_sync']):
                raise ValueError('Invalid MW histogram or totals')
    else:
        if (not between(data['attempts'],c['max_attempts']) or
                not between(data['valid_sync'],data['attempts']) or
                not between(data['readouts'],min(c['goal'],data['valid_sync'])) or
                any(not between(int(k),65535) or k != str(int(k)) or not between(n,data['readouts'])
                    for k,n in data['histogram'].items())):
            raise ValueError('Invalid readout histogram or totals')
    summarize(data,c[threshold_key(c)])


def progress(c, data):
    if c['mode'] == 'mw_decay':
        return data['on']['attempts']+data['off']['attempts'], 2*c['shots']
    return data['readouts'], c['goal']


def summary_text(data, stats):
    if 'on' in data:
        lines = []
        for name in ('on', 'off'):
            d, s = data[name], stats[name]
            rate = '—' if s['rate'] is None else f"{s['rate']:.4%}"
            lines.append(f"MW {name.upper()}   {s['counts']:,} counts / {d['attempts']:,} pulses"
                         f"   ·   {rate}   ·   SYNC {d['valid_sync']:,}")
        ratio = '—' if stats['ratio'] is None else f"{stats['ratio']:.3f}×"
        diff = '—' if stats['difference'] is None else f"{100*stats['difference']:+.4f}%p"
        lines.append(f"검출률 ON / OFF   {ratio}   ·   차이 {diff}")
        return '\n'.join(lines)
    line = (f"광펄스 {data['attempts']:,}회   ·   SYNC {data['valid_sync']:,}회"
            f"   ·   유효 판독 {data['readouts']:,}회")
    if not data['readouts']:
        return line + '\n판독 데이터 없음 · P(0), P(1) 미정'
    lo, hi = stats['wilson95']
    return (line + f"\n|0> Dark   {stats['dark']:,}회  {stats['p0']:.2%}"
            f"     |1> Bright   {stats['bright']:,}회  {stats['p1']:.2%}"
            f"\nP(1) - 50%   {100*stats['delta_from_half']:+.2f}%p   ·   95% 신뢰구간 {lo:.2%} – {hi:.2%}")
