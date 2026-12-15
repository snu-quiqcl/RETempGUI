"""Cumulative statistics from complete, validated QWP batches only."""
from math import sqrt
from . import decay_reference


def mw_arrays(c):
    return ('histogram', 'pmt1', 'pmt2', 'both_min') if c['decay_pmt_count'] == 2 else ('histogram',)


def empty(c):
    if c['mode'] == 'mw_decay':
        return {name: dict(attempts=0, valid_sync=0, **{k:[0]*c['MAX_TIME_DIFFERENCE'] for k in mw_arrays(c)})
                for name in ('on', 'off')}
    data = dict(attempts=0, valid_sync=0, readouts=0, histogram={})
    if c['decay_pmt_count'] == 2:
        data['heralds'] = dict(pmt1_only=0, pmt2_only=0, both=0)
    if c['readout_pmt_count'] == 2:
        data.update(readout1={}, readout2={})
    return data


def event_parts(event):
    if len(event) == 3:
        shot, dt, photons = event
        return shot, dt, None, photons, 0
    return event


def _increment(histogram, count):
    key = str(count)
    histogram[key] = histogram.get(key, 0) + 1


def accumulate(data, batch):
    if 'decay_histograms' in data:
        data.update(batch)  # The reference is exactly one complete batch.
    elif 'channels' in batch:
        for name, channel in batch['channels'].items():
            result = data[name]
            result['attempts'] += channel['attempts']
            result['valid_sync'] += channel['valid_sync']
            for key in ('histogram', 'pmt1', 'pmt2', 'both_min'):
                if key in result:
                    for i, count in enumerate(channel[key]):
                        result[key][i] += count
    else:
        data['attempts'] += batch['attempts']
        data['valid_sync'] += batch['valid_sync']
        data['readouts'] += len(batch['events'])
        for event in batch['events']:
            _, dt1, dt2, first, second = event_parts(event)
            if 'heralds' in data:
                source = 'pmt1_only' if dt2 is None else 'pmt2_only' if dt1 is None else 'both'
                data['heralds'][source] += 1
            if 'readout1' in data:
                _increment(data['readout1'], first)
                _increment(data['readout2'], second)
            _increment(data['histogram'], first + second)


def channel_view(data, source):
    """Select a histogram for live/offline analysis without altering the snapshot."""
    if not source or 'decay_histograms' in data:
        return data
    if 'on' in data:
        return {name: dict(attempts=row['attempts'], valid_sync=row['valid_sync'], histogram=row[source])
                for name,row in data.items()}
    return {**{k:v for k,v in data.items() if k not in ('readout1','readout2')}, 'histogram':data[source]}


def summarize(data, threshold):
    if 'decay_histograms' in data:
        return decay_reference.summarize(data, threshold)
    if 'on' in data:
        result = dict(decay_start_bin=threshold)
        for name in ('on', 'off'):
            row = data[name]
            counts = sum(row['histogram'][threshold:])
            s = result[name] = {}
            if 'both_min' in row:
                s.update(pmt1=sum(row['pmt1'][threshold:]), pmt2=sum(row['pmt2'][threshold:]),
                         both=sum(row['both_min'][threshold:]), photons=counts)
                counts -= s['both']
            s.update(counts=counts, rate=counts/row['attempts'] if row['attempts'] else None)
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
    if 'readout1' in data:
        result['per_channel'] = {key:summarize(channel_view(data,key), threshold)
                                 for key in ('readout1','readout2')}
    if n:
        p = bright/n
        z = 1.95996398454
        denom = 1 + z*z/n
        center = (p + z*z/(2*n))/denom
        radius = z*sqrt(p*(1-p)/n + z*z/(4*n*n))/denom
        result.update(p0=(n-bright)/n, p1=p, delta_from_half=p-.5,
                      wilson95=[max(0., center-radius), min(1., center+radius)])
    return result


def threshold_key(c, data=None):
    if c['mode'] == 'mw_decay' or (data is not None and 'decay_histograms' in data):
        return 'DECAY_THRESHOLD'
    return 'N_threshold'


def validate_mw_histogram(c, row):
    for key in mw_arrays(c):
        values = row.get(key)
        if (not isinstance(values, list) or len(values) != c['MAX_TIME_DIFFERENCE'] or
                any(type(n) is not int or n < 0 for n in values) or any(values[:c['SIGNAL_THRESHOLD']])):
            raise ValueError('Invalid MW histogram')
    if c['decay_pmt_count'] == 1:
        if 'both_min' in row or sum(row['histogram']) > row['valid_sync']:
            raise ValueError('Inconsistent MW totals')
        return
    # At every possible cut, both <= either channel and union <= valid SYNC.
    first = second = both = 0
    for i in reversed(range(c['SIGNAL_THRESHOLD'], c['MAX_TIME_DIFFERENCE'])):
        a, b, common = row['pmt1'][i], row['pmt2'][i], row['both_min'][i]
        first += a
        second += b
        both += common
        if (row['histogram'][i] != a+b or common > a+b or both > min(first, second) or
                first+second-both > row['valid_sync']):
            raise ValueError('Inconsistent two-PMT MW histogram')


def validate_result(c, data):
    """Reject incomplete or mismatched saved arrays before scheduling Qt draws."""
    if 'decay_histograms' in data:
        return decay_reference.validate(c, data)

    def between(n, high):
        return type(n) is int and 0 <= n <= high

    if c['mode'] == 'mw_decay':
        for name in ('on','off'):
            row = data[name]
            if not between(row['attempts'],c['shots']) or not between(row['valid_sync'],row['attempts']):
                raise ValueError('Invalid MW histogram or totals')
            validate_mw_histogram(c, row)
    else:
        if (not between(data['attempts'],c['max_attempts']) or
                not between(data['valid_sync'],data['attempts']) or
                not between(data['readouts'],min(c['goal'],data['valid_sync']))):
            raise ValueError('Invalid readout histogram or totals')
        expected = empty(c)
        for key in ('histogram','readout1','readout2','heralds'):
            if key not in expected:
                if key in data:
                    raise ValueError('Unexpected PMT histogram')
                continue
            hist = data.get(key)
            if (not isinstance(hist, dict) or any(not between(n,data['readouts']) for n in hist.values())
                    or sum(hist.values()) != data['readouts']):
                raise ValueError('Invalid readout totals')
            if key == 'heralds':
                if hist.keys() != expected[key].keys():
                    raise ValueError('Invalid decay sources')
            else:
                high = 65535*(c['readout_pmt_count'] if key == 'histogram' else 1)
                if any(not between(int(k),high) or k != str(int(k)) for k in hist):
                    raise ValueError('Invalid fluorescence bin')
        if c['readout_pmt_count'] == 2:
            def photons(key):
                return sum(int(k)*n for k,n in data[key].items())

            if photons('readout1') + photons('readout2') != photons('histogram'):
                raise ValueError('Fluorescence sum does not match the two PMTs')
    summarize(data,c[threshold_key(c)])


def progress(c, data):
    if 'decay_histograms' in data:
        return data['attempts'], decay_reference.trials(c)
    if c['mode'] == 'mw_decay':
        return data['on']['attempts']+data['off']['attempts'], 2*c['shots']
    return data['readouts'], c['goal']


def summary_text(data, stats, *, ea_readout=False):
    if 'decay_histograms' in data:
        return decay_reference.summary_text(data, stats)
    if 'on' in data:
        lines = []
        for name in ('on', 'off'):
            d, s = data[name], stats[name]
            rate = '—' if s['rate'] is None else f"{s['rate']:.4%}"
            unit = 'hits' if 'both' in s else 'counts'
            line = (f"MW {name.upper()}   {s['counts']:,} {unit} / {d['attempts']:,} pulses"
                    f"   ·   {rate}   ·   SYNC {d['valid_sync']:,}")
            if 'both' in s:
                line += f"   ·   PMT1 {s['pmt1']:,} / PMT2 {s['pmt2']:,} / 동시 {s['both']:,}"
            lines.append(line)
        ratio = '—' if stats['ratio'] is None else f"{stats['ratio']:.3f}×"
        diff = '—' if stats['difference'] is None else f"{100*stats['difference']:+.4f}%p"
        lines.append(f"검출률 ON / OFF   {ratio}   ·   차이 {diff}")
        return '\n'.join(lines)
    line = (f"광펄스 {data['attempts']:,}회   ·   SYNC {data['valid_sync']:,}회"
            f"   ·   유효 판독 {data['readouts']:,}회")
    if ea_readout:
        line = f"EA Readout · 유효 판독 {data['readouts']:,}회\n{decay_reference.sync_text(data)}"
    if 'heralds' in data:
        h = data['heralds']
        line += f"\nDecay   PMT1만 {h['pmt1_only']:,}   ·   PMT2만 {h['pmt2_only']:,}   ·   동시 {h['both']:,}"
    if not data['readouts']:
        return line + '\n판독 데이터 없음 · P(0), P(1) 미정'
    lo, hi = stats['wilson95']
    prefix = ''
    if 'per_channel' in stats:
        channels = stats['per_channel']
        line += (f"\n개별 P(1)   READOUT1 {channels['readout1']['p1']:.2%}"
                 f"   ·   READOUT2 {channels['readout2']['p1']:.2%}")
        prefix = '형광 합산   '
    return (line + f"\n{prefix}|0> Dark   {stats['dark']:,}회  {stats['p0']:.2%}"
            f"     |1> Bright   {stats['bright']:,}회  {stats['p1']:.2%}"
            f"\nP(1) - 50%   {100*stats['delta_from_half']:+.2f}%p   ·   95% 신뢰구간 {lo:.2%} – {hi:.2%}")
