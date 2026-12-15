"""One unmodified 171 Decay batch through the EA QWP transport and display."""
from labremote.experiments.decay import config as decay_config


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
    hist = data['decay_histograms']
    if ((c['chamber'], c['mode']) != ('EA', 'readout') or not trials(c)
            or type(n) is not int or n not in (0, trials(c)) or data['valid_sync'] is not None
            or not isinstance(hist, list) or len(hist) != c['decay_pmt_count']
            or any(not isinstance(row, list) or len(row) != c['MAX_TIME_DIFFERENCE']
                   or any(type(v) is not int or v < 0 for v in row) or sum(row) > n for row in hist)):
        raise ValueError('Invalid EA Decay reference histogram or trial count')


def decode(c, rows):
    bins = c['MAX_TIME_DIFFERENCE']
    if (len(rows) != c['decay_pmt_count']*bins//3
            or any(not isinstance(r, (list, tuple)) or len(r) != 4 or r[3] != 100
                   or any(type(v) is not int or not 0 <= v <= 65535 for v in r) for r in rows)):
        raise ValueError('Invalid EA Decay reference FIFO length, value or tag')
    flat = [v for r in rows for v in r[:3]]
    data = dict(attempts=trials(c), valid_sync=None,
                decay_histograms=[flat[i:i+bins] for i in range(0, len(flat), bins)])
    validate(c, data)
    return data


def summarize(data, cut):
    hist = data['decay_histograms']
    return dict(decay_start_bin=cut, decay_channels=[sum(row[cut:]) for row in hist],
                prompt_channels=[sum(row[:cut]) for row in hist],
                fifo_counts=sum(map(sum, hist)))


def summary_text(data, stats):
    lines = [f"기존 Decay · {data['attempts']:,}회 시도 · FIFO 합계 {stats['fifo_counts']:,} counts"]
    for i, (prompt, decay) in enumerate(zip(stats['prompt_channels'], stats['decay_channels']), 1):
        lines.append(f'PMT{i}   시작 bin 미만 {prompt:,}   ·   Decay {decay:,}')
    if not data['attempts']:
        lines.append('완료된 배치 없음')
    elif stats['fifo_counts']:
        lines.append('SYNC 검출 확인 · 원본 Decay는 SYNC 총횟수를 전송하지 않습니다.')
    else:
        lines.append('유효한 PMT − SYNC 기록 없음 · SYNC 수신 여부 미확인')
    return '\n'.join(lines)
