"""EA 171 Decay comparison with a measured stopwatch SYNC total."""
from labremote.experiments.decay import config as decay_config
from .sequence import READOUT_TAG


def trials(c):
    # The 171 loops can only execute complete cooling groups.
    limit = min(c['batch_trials'], c['max_attempts'])
    return limit - limit % c['wo_cooling_number']


def settings(c):
    if (c['chamber'], c['mode']) != ('EA', 'readout'):
        raise ValueError('기존 Decay 비교는 EA Decay Readout에서만 가능합니다.')
    if not trials(c):
        raise ValueError('배치당 최대 펄스와 최대 광펄스 수가 각각 냉각 그룹 1개 이상이어야 합니다.')
    mode = '171_dual' if c['decay_pmt_count'] == 2 else '171_single'
    ref = decay_config.defaults('EA', mode)
    ref.update({key: c[key] for key in ref.keys() & c.keys() if key not in ('mode', 'roles')})
    # Keep the entire time window so a prompt peak below the readout cut is visible.
    ref.update(SIGNAL_THRESHOLD=0, run_number=trials(c)//c['wo_cooling_number'],
               outer_loop_in_fpga=1, outer_loop=1,
               roles={k: v for k, v in c['roles'].items() if k in decay_config.CHOICES})
    return decay_config.validate(ref)


def empty(c):
    return dict(attempts=0, valid_sync=None,
                decay_histograms=[[0]*c['MAX_TIME_DIFFERENCE'] for _ in range(c['decay_pmt_count'])])


def validate(c, data):
    n = data['attempts']
    # Old comparison archives contained only histograms, never a SYNC total.
    sync = data['valid_sync']
    hist = data['decay_histograms']
    if ((c['chamber'], c['mode']) != ('EA', 'readout') or not trials(c)
            or type(n) is not int or n not in (0, trials(c))
            or (sync is not None and (type(sync) is not int or not 0 <= sync <= n))
            or not isinstance(hist, list) or len(hist) != c['decay_pmt_count']
            or any(not isinstance(row, list) or len(row) != c['MAX_TIME_DIFFERENCE']
                   or any(type(v) is not int or v < 0 for v in row)
                   or sum(row) > (n if sync is None else sync) for row in hist)):
        raise ValueError('Invalid EA Decay reference histogram or trial count')


def decode(c, rows):
    bins = c['MAX_TIME_DIFFERENCE']
    if (len(rows) != 1 + c['decay_pmt_count']*bins//3
            or any(not isinstance(r, (list, tuple)) or len(r) != 4
                   or any(type(v) is not int or not 0 <= v <= 65535 for v in r) for r in rows)):
        raise ValueError('Invalid EA Decay reference FIFO length, value or tag')
    attempts, hits, sync, tag = rows[0]
    if (tag != READOUT_TAG or hits != 0 or attempts != trials(c)
            or any(row[3] != 100 for row in rows[1:])):
        raise ValueError('Invalid EA Decay reference totals or histogram tag')
    flat = [v for r in rows[1:] for v in r[:3]]
    data = dict(attempts=attempts, valid_sync=sync,
                decay_histograms=[flat[i:i+bins] for i in range(0, len(flat), bins)])
    validate(c, data)
    return data


def summarize(data, cut):
    hist = data['decay_histograms']
    return dict(decay_start_bin=cut, decay_channels=[sum(row[cut:]) for row in hist],
                prompt_channels=[sum(row[:cut]) for row in hist],
                fifo_counts=sum(map(sum, hist)))


def sync_text(data):
    n, sync = data['attempts'], data['valid_sync']
    if not n:
        return 'SYNC · 완료된 배치 없음'
    if sync is None:
        return 'SYNC · 이전 결과에 검출 횟수 기록 없음'
    return f'SYNC 검출 {sync:,} / {n:,}회 ({sync/n:.2%}) · 미검출 {n-sync:,}회'


def summary_text(data, stats):
    lines = [f"기존 Decay · {data['attempts']:,}회 시도 · FIFO 합계 {stats['fifo_counts']:,} counts",
             sync_text(data)]
    for i, (prompt, decay) in enumerate(zip(stats['prompt_channels'], stats['decay_channels']), 1):
        lines.append(f'PMT{i}   시작 bin 미만 {prompt:,}   ·   Decay {decay:,}')
    return '\n'.join(lines)
