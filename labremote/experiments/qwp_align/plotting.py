"""QWP live display and saved overview share the same classification."""
from matplotlib.ticker import MaxNLocator
from .analysis import channel_view, summarize
from .config import BIN_NS

BLUE, ORANGE = '#2676c6', '#d67a22'


def draw(figure, c, data, threshold, source=None):
    data = channel_view(data, source)
    stats = summarize(data, threshold)
    figure.clear()
    inputs = 'Decay PMT1' if c['decay_pmt_count'] == 1 else 'Decay PMT1 or PMT2'
    if 'decay_histograms' in data:
        ax = figure.add_subplot(111)
        edges = [k*BIN_NS for k in range(c['MAX_TIME_DIFFERENCE']+1)]
        for i, hist in enumerate(data['decay_histograms']):
            ax.stairs(hist, edges, baseline=None, color=(BLUE, ORANGE)[i], lw=1.7,
                      label=f"PMT{i+1}   {stats['decay_channels'][i]:,} decay counts")
        ax.axvline(threshold*BIN_NS, ls=':', color='0.3', label=f'Decay ≥ {threshold*BIN_NS:g} ns')
        ax.set(xlim=(0, edges[-1]), xlabel='PMT − SYNC (ns)', ylabel='Counts / 1.25 ns bin',
               title=f"{c['chamber']}   |   171 Decay reference   |   {data['attempts']:,} trials")
        ax.set_ylim(bottom=0, top=max(1, ax.get_ylim()[1]))
        ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax.grid(axis='y', alpha=.22)
        ax.legend()
        figure.tight_layout()
        return
    if c['mode'] == 'mw_decay':
        if c['decay_pmt_count'] == 2:
            inputs = 'Decay ' + (source.upper() if source else 'PMT1 + PMT2 (photons)')
    else:
        readout = 'READOUT1 + READOUT2' if c['readout_pmt_count'] == 2 else 'READOUT1'
        inputs += '   |   ' + (source.upper() if source else readout)
    figure.suptitle(f"{c['chamber']}   |   QWP {c['angle_deg']:g}°   |   {inputs}")
    if c['mode'] == 'mw_decay':
        ax = figure.add_subplot(111)
        lo, hi = c['SIGNAL_THRESHOLD'], c['MAX_TIME_DIFFERENCE']
        edges = [k*BIN_NS for k in range(lo, hi+1)]
        for name, color, ls in [('on', BLUE, '-'), ('off', ORANGE, '--')]:
            s = stats[name]
            total = f"{s['photons']:,} photons / {s['counts']:,} hits" if 'both' in s else f"{s['counts']:,} counts"
            ax.stairs(data[name]['histogram'][lo:], edges, baseline=None, color=color,
                      lw=1.8, linestyle=ls, label=f"MW {name.upper()}   {total}")
        if threshold > lo:
            ax.axvspan(lo*BIN_NS, threshold*BIN_NS, color='0.55', alpha=.18)
        ax.axvline(threshold*BIN_NS, ls=':', color='0.3', label=f'Decay ≥ {threshold*BIN_NS:g} ns')
        ax.set(xlim=(edges[0], edges[-1]), xlabel='PMT − SYNC (ns)', ylabel='Counts / 1.25 ns bin',
               title=f"MW {c['T_MW']*.01:g} µs   ·   target mF = {c['target_mf']:+d}")
        ax.legend()
    else:
        ax, prob = figure.subplots(2, 1, gridspec_kw={'height_ratios': [3, 1.45]})
        x = sorted(map(int, data['histogram']))
        ax.bar(x, [data['histogram'][str(i)] for i in x], width=.9,
               color=[ORANGE if i >= threshold else BLUE for i in x])
        ax.axvline(threshold-.5, ls='--', color='0.3', label=f'Bright ≥ {threshold}')
        ax.set(xlim=(-.65, max(10, max(x, default=0)+1, threshold+2)),
               xlabel='Fluorescence photons / readout', ylabel='Readouts',
               title=f"Decay [{c['DECAY_THRESHOLD']*BIN_NS:g}, {c['MAX_TIME_DIFFERENCE']*BIN_NS:g}) ns"
                     f"   ·   Detection {c['T_DET']*.01:g} µs")
        ax.legend()
        ax.xaxis.set_major_locator(MaxNLocator(integer=True))
        if data['readouts']:
            for y, p, color in [(1,stats['p0'],BLUE), (0,stats['p1'],ORANGE)]:
                prob.barh(y, p*100, color=color, height=.55)
                prob.text(102, y, f'{p:.2%}', va='center')
        prob.axvline(50, ls=':', color='0.25')
        prob.set(yticks=[0,1], yticklabels=['|1⟩ Bright','|0⟩ Dark'], xlim=(0,122), ylim=(-.55,1.55),
                 xticks=[0,25,50,75,100], xlabel='Probability given a decay click (%)')
    ax.set_ylim(bottom=0, top=max(1, ax.get_ylim()[1]))
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.grid(axis='y', alpha=.22)
    ax.set_axisbelow(True)
    figure.tight_layout()
