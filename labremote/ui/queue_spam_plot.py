"""Persistent artists for prepared Queue SPAM views (no raw-data analysis)."""
import numpy as np


class SpamPlot:
    def __init__(self, figure, canvas):
        self.figure=figure;self.canvas=canvas;self.keys=None;self.artists={};self.values={}

    def update(self, profiles):
        keys=tuple(p['key'] for p in profiles)
        if keys!=self.keys:
            self.keys=keys;self.figure.clear();self.artists={};self.values={}
            columns=max(1,len(profiles))
            axes=self.figure.subplots(2,columns,squeeze=False)
            for i,p in enumerate(profiles):
                top,bottom=axes[:,i]
                lines=[top.plot([],[],'o-',ms=4,color=color,label=label)[0]
                       for color,label in (('#158579','Overall'),('#2469b3','State 0'),('#d17b20','State 1'))]
                hist=[bottom.stairs([0],[-.5,.5],color=color,label=label,lw=1.6)
                      for color,label in (('#2469b3','State 0'),('#d17b20','State 1'))]
                threshold=bottom.axvline(0,color='#777777',ls='--',lw=1,label='Threshold')
                note=bottom.text(.5,.5,'',ha='center',va='center',transform=bottom.transAxes)
                top.set(xlabel='Group cycle',ylabel='Fidelity (%)')
                bottom.set_ylim(.5,2)
                bottom.set(xlabel=p['basis']+' photon count',ylabel='Shots',yscale='log')
                for ax in (top,bottom):ax.grid(alpha=.2);ax.legend(fontsize=8)
                self.artists[p['key']]=(top,bottom,lines,hist,threshold,note)
            if not profiles:
                axes[0,0].text(.5,.5,'Waiting for SPAM results',ha='center',transform=axes[0,0].transAxes)
            self.figure.subplots_adjust(left=.09,right=.97,bottom=.09,top=.91,hspace=.48,wspace=.32)
            self.canvas.setMinimumWidth(550*columns)
        for p in profiles:
            if self.values.get(p['key']) is p:continue
            self.values[p['key']]=p
            top,bottom,lines,hist,threshold,note=self.artists[p['key']]
            label=p['chamber'] or 'SPAM'
            if sum(q['chamber']==p['chamber'] for q in profiles)>1:label+=' · '+p['profile'][:6]
            top.set_title(label+' · '+p['basis'])
            for i,line in enumerate(lines):
                line.set_data([c for c,_ in p['trend']],
                              [100*v[i] if v[i] is not None else np.nan for _,v in p['trend']])
            top.relim();top.autoscale_view()
            maximum=1;bins=1
            for artist,values in zip(hist,p['histograms']):
                artist.set_visible(values is not None and bool(values))
                if values:
                    artist.set_data(values,np.arange(len(values)+1)-.5)
                    maximum=max(maximum,max(values));bins=max(bins,len(values))
            threshold.set_visible(p['threshold'] is not None)
            if p['threshold'] is not None:threshold.set_xdata([p['threshold']-.5]*2)
            bottom.set_xlim(-.5,max(bins-.5,(p['threshold'] or 0)+.5))
            bottom.set_ylim(.5,maximum*1.8)
            bottom.set_title('All shots in selected range · N0={:,}, N1={:,}'.format(*p['received']),fontsize=9)
            note.set_text('Histogram unavailable' if any(v is None for v in p['histograms'])
                          else 'No completed shots' if not sum(p['received']) else '')
