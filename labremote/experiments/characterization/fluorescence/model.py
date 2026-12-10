"""Original PMT sample sequence and analysis, without serial ownership or GUI."""
import numpy as np
from scipy.stats import poisson
from labremote.devices.fpga.controller import hd
from labremote.devices.fpga.vendor.SequencerProgram_v1_09 import SequencerProgram, reg


def build_program(settings,route):
    from labremote.experiments.characterization.shared.config import sequence_hardware
    mapped=sequence_hardware(route,include_output=False);s=SequencerProgram()
    from .timing import fixed_clocks, FIXED_TAG
    clocks=fixed_clocks(settings)
    if clocks is not None:
        s.load_immediate(reg[0],0)
        s.load_immediate(reg[1],clocks)
        s.repeat_measurement=s.trigger_out([mapped.PMT_counter_reset])
        s.set_output_port(hd.counter_control_port,[(mapped.PMT_counter_enable,1)])
        s.wait_n_clocks(clocks-10)
        s.set_output_port(hd.counter_control_port,[(mapped.PMT_counter_enable,0)])
        s.read_counter(reg[2],mapped.PMT_counter_result)
        s.write_to_fifo(reg[0],reg[1],reg[2],FIXED_TAG)
        s.add(reg[0],reg[0],1)
        s.branch_if_less_than('repeat_measurement',reg[0],settings['num_average']);s.stop()
        return s
    s.load_immediate(reg[0],0)
    s.repeat_measurement=s.trigger_out([mapped.PMT_counter_reset])
    s.set_output_port(hd.counter_control_port,[(mapped.PMT_counter_enable,1)])
    s.load_immediate(reg[1],0)
    s.wait_exposure=s.wait_n_clocks(10000-3-2)
    s.add(reg[1],reg[1],1)
    s.branch_if_less_than('wait_exposure',reg[1],round(settings['exposure_ms']*10))
    s.set_output_port(hd.counter_control_port,[(mapped.PMT_counter_enable,0)])
    s.read_counter(reg[2],mapped.PMT_counter_result)
    s.write_to_fifo(reg[0],reg[1],reg[2],10)
    s.add(reg[0],reg[0],1)
    s.branch_if_less_than('repeat_measurement',reg[0],settings['num_average']);s.stop()
    return s


def count_histogram(counts):
    """Pool raw samples without computing an FFT across batch boundaries."""
    counts=np.asarray(counts,dtype=np.int64);n=len(counts)
    if not n:
        return dict(histogram_x=np.array([],dtype=np.int64),histogram=np.array([],dtype=np.int64),
                    poisson=np.array([],dtype=float),summary=dict(samples=0,mean_count=None,std_count=None))
    mean=float(counts.mean());x=np.arange(int(counts.max())+1)
    return dict(histogram_x=x,histogram=np.bincount(counts,minlength=len(x)),poisson=poisson.pmf(x,mean)*n,
                summary=dict(samples=n,mean_count=mean,std_count=float(counts.std())))


def all_counts_histogram(data):
    """Use the stored cumulative histogram; older archives still contain raw counts."""
    keys=('histogram_x','histogram','poisson')
    if not all(key in data for key in keys):return count_histogram(data['counts'])
    x,hist=data['histogram_x'],data['histogram'];n=int(np.sum(hist))
    mean=float(np.dot(x,hist)/n) if n else None
    std=float(np.sqrt(np.dot((x-mean)**2,hist)/n)) if n else None
    return dict(**{key:data[key] for key in keys},summary=dict(samples=n,mean_count=mean,std_count=std))


def analyze(counts,exposure_ms):
    counts=np.asarray(counts,dtype=np.int64);n=len(counts)
    if not n:raise ValueError('No valid samples to analyze')
    distribution=count_histogram(counts);mean=distribution['summary']['mean_count']
    dt=exposure_ms/1000;frequency=np.array([]);power=np.array([]);peak=None
    if n>=3:
        window=np.hanning(n);spectrum=np.fft.rfft((counts-mean)*window)
        frequency=np.fft.rfftfreq(n,d=dt)
        power=abs(spectrum)**2/((1/dt)*np.sum(window**2))
        # Odd lengths have no Nyquist bin: their last positive bin also doubles.
        power[1:-1 if n%2==0 else None]*=2
        if np.any(power[1:]>0):peak=float(frequency[np.argmax(power[1:])+1])
    distribution.update(time_ms=np.arange(n)*exposure_ms,counts=counts,frequency_hz=frequency,power=power)
    distribution['summary'].update(peak_hz=peak,nominal_sample_interval_ms=exposure_ms,
                                   fft_timebase='Nominal exposure spacing; inter-batch host gaps excluded')
    return distribution


def draw_histogram(ax,data,title):
    summary=data['summary'];n=summary['samples']
    ax.set(title=title,xlabel='Counts / sample',ylabel='Occurrences')
    if not n:
        ax.text(.5,.5,'No valid samples',ha='center',transform=ax.transAxes);return
    x,hist=data['histogram_x'],data['histogram'];mean=summary['mean_count']
    # Avoid thousands of zero-height artists for a sparse high-count distribution.
    if len(x)>1024:ax.stairs(hist,np.r_[x-.5,x[-1]+.5],fill=True,alpha=.8,label='Measured')
    else:ax.bar(x,hist,width=.9,label='Measured',color='#399bc5')
    ax.plot(x,data['poisson'],color='#e78350',lw=1.5,label=f'Poisson (lambda={mean:.3g})')
    ax.axvline(mean,ls='--',lw=1,color='gray',label=f'Mean {mean:.4g}')
    ax.text(.015,.96,f"N={n:,} · std={summary['std_count']:.4g} · 1 count/bin",va='top',
            transform=ax.transAxes,fontsize='small')
    ax.legend(fontsize='small',loc='upper right');ax.grid(alpha=.25)


def save_all_histogram(path,data):
    total=all_counts_histogram(data)
    np.savetxt(path,np.column_stack((total['histogram_x'],total['histogram'],total['poisson'])),
               delimiter=',',header='count,occurrences,poisson_expected',comments='',fmt=['%d','%d','%.12g'])


def draw(figure,data,selected=-1,histogram=False):
    if histogram=='all':
        figure.clear();draw_histogram(figure.subplots(),all_counts_histogram(data),'All acquired counts · Histogram / Poisson')
        figure.tight_layout();return
    if 'batch_numbers' in data:
        return draw_batches(figure,data,selected,histogram)
    figure.clear();axes=figure.subplots(3,1)
    axes[0].plot(data['time_ms'],data['counts'],lw=.8);axes[0].set(xlabel='Time (ms)',ylabel='PMT Counts')
    axes[1].bar(data['histogram_x'],data['histogram'],label='Measured',color='skyblue')
    axes[1].plot(data['histogram_x'],data['poisson'],'r.-',label=f"Poisson (lambda={data['summary']['mean_count']:.2f})")
    axes[1].axvline(data['summary']['mean_count'],linestyle=':',color='r')
    axes[1].set(xlabel='PMT Counts',ylabel='Counts');axes[1].legend()
    axes[2].plot(data['frequency_hz'],data['power']);axes[2].set(xlabel='Frequency (Hz)',ylabel='Normalized Power')
    for ax in axes:ax.grid(alpha=.3)
    figure.tight_layout()


def draw_batches(figure,data,selected=-1,histogram=False):
    from .bands import archive_bands, selected_batch
    figure.clear()
    current=selected_batch(data,selected)
    if histogram:
        ax=figure.subplots()
        if current is not None:
            ax.bar(current['histogram_x'],current['histogram'],label='Measured')
            ax.plot(current['histogram_x'],current['poisson'],label='Poisson')
            ax.legend();ax.set(xlabel='Counts / sample',ylabel='Occurrences',title='Selected batch · Histogram')
        else:ax.text(.5,.5,'No completed batch',ha='center',transform=ax.transAxes)
        figure.tight_layout();return
    grid=figure.add_gridspec(3,2,height_ratios=[1,1,1.15])
    axes=[figure.add_subplot(grid[row,col]) for row in range(2) for col in range(2)]
    trace,spectrum,trend,mean=axes
    total=figure.add_subplot(grid[2,:])
    bands=archive_bands(data);numbers=data['batch_numbers']
    colors=['#69dccb','#f3c46b','#d6a2f3','#76baff','#ff8fa3','#8ddce8']
    if current is not None:
        trace.plot(current['time_ms'],current['counts'],lw=.7)
        trace.axhline(current['summary']['mean_count'],ls='--',lw=.8,label=f"Mean {current['summary']['mean_count']:.4g}")
        trace.legend(fontsize='small')
        f,p=current['frequency_hz'],current['power'];spectrum.plot(f,p,lw=.8)
        for i,b in enumerate(bands):
            if not b['enabled']:continue
            color=colors[i%len(colors)];lo,hi=b['low_hz'],b['high_hz']
            x=np.r_[lo,f[(f>lo)&(f<hi)],hi]
            spectrum.fill_between(x,np.interp(x,f,p),color=color,alpha=.35)
            spectrum.axvspan(lo,hi,color=color,alpha=.08)
        selected_number=numbers[selected%len(numbers)]
        for ax in (trend,mean):ax.axvline(selected_number,color='gray',alpha=.35,lw=.8)
    else:trace.text(.5,.5,'Waiting for a completed batch',ha='center',transform=trace.transAxes)
    for i,b in enumerate(bands):
        if b['enabled']:
            trend.plot(numbers,data['batch_band_power'][:,i],'.-',color=colors[i%len(colors)],
                       label=f"{b['name']} {b['low_hz']:g}–{b['high_hz']:g} Hz")
    if any(b['enabled'] for b in bands):trend.legend(fontsize='small')
    mean.plot(numbers,data['batch_mean_count'],'.-',color='#76baff')
    trace.set(title='Selected batch · PMT counts',xlabel='Time within batch (ms)',ylabel='Counts / sample')
    spectrum.set(title='Selected batch · PSD',xlabel='Frequency (Hz)',ylabel='PSD (counts²/Hz)',xlim=(0,500/float(data['sample_interval_ms'])))
    trend.set(title='Integrated PSD by batch',xlabel='Batch',ylabel='Band power (counts²)')
    mean.set(title='Mean count by batch',xlabel='Batch',ylabel='Counts / sample')
    from matplotlib.ticker import MaxNLocator
    for ax in (trend,mean):ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    for ax in axes:ax.grid(alpha=.25)
    draw_histogram(total,all_counts_histogram(data),'All acquired counts · Histogram / Poisson')
    figure.tight_layout(h_pad=2.5,w_pad=2.4)
