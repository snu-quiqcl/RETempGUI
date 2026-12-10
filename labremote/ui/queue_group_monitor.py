from labremote.ui.responsive import ScrollTabs
"""Group/workflow dashboard fed only by Queue manifests and saved result files."""
from copy import deepcopy
import json
from pathlib import Path
import numpy as np
from labremote.runtime.monitor_config import is_ent
from PyQt5 import QtCore,QtWidgets
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from labremote.runtime.queue_monitor_data import ResultStore,group_key,pool_spam,pool_ent,settings_key


class SnapshotReader(QtCore.QThread):
    loaded=QtCore.pyqtSignal(object)
    failed=QtCore.pyqtSignal(str)
    def __init__(self,store,state,parent=None):super().__init__(parent);self.store=store;self.state=state
    def run(self):
        try:
            snapshot=self.store.snapshot(self.state)
            self.watch_paths=[str(p) for p in (*self.store.directories,*self.store.cache) if Path(p).exists()]
            self.loaded.emit(snapshot)
        except Exception as exc:self.failed.emit(str(exc))


def chart(parent,height):
    figure=Figure(figsize=(7,3));canvas=FigureCanvasQTAgg(figure);canvas.setMinimumHeight(height)
    canvas.setMaximumHeight(height+10)
    parent.addWidget(canvas);return figure,canvas


class WorkflowPanel(QtWidgets.QGroupBox):
    def __init__(self,slot,parent=None):
        super().__init__(parent);self.kind=slot['kind'];self.slot=slot;self.dialogs=[];self.signature=None
        self.setTitle(slot['name']);self.layout_=QtWidgets.QVBoxLayout(self)
        self.summary=QtWidgets.QLabel();self.summary.setWordWrap(True);self.layout_.addWidget(self.summary)
        self.mode=QtWidgets.QComboBox();self.cycle=QtWidgets.QComboBox()
        row=QtWidgets.QHBoxLayout();self.layout_.addLayout(row)
        self.mode.addItems(['그룹 누적','최신 회차','회차 선택']);row.addWidget(self.mode);row.addWidget(self.cycle);row.addStretch()
        self.mode.setCurrentIndex(1 if slot.get('monitor',{}).get('view')=='latest' else 0)
        self.mode.currentIndexChanged.connect(self.draw);self.cycle.currentIndexChanged.connect(self.draw)
        self.figure,self.canvas=chart(self.layout_,1150 if is_ent(self.kind) else 400)
        self.draw_pending=False
        if is_ent(self.kind):
            from labremote.experiments.entanglement.view import EntanglementView
            self.live_view=EntanglementView(self,self.figure,self.canvas,self.summary.setText)
        if is_ent(self.kind):self.canvas.setMinimumWidth(950)
        self.update_slot(slot)

    def update_slot(self,slot):
        if slot.get('monitor',{}).get('view')!=self.slot.get('monitor',{}).get('view'):
            with QtCore.QSignalBlocker(self.mode):self.mode.setCurrentIndex(1 if slot.get('monitor',{}).get('view')=='latest' else 0)
        self.slot=slot
        self.setTitle(slot['name']+(' · 설정 '+slot['profile'][:6] if slot.get('variant') else ''))
        self.setToolTip(json.dumps(slot['records'][0]['settings'],ensure_ascii=False,indent=2) if slot['records'] else '')
        # Do not redraw plots for unrelated Queue transitions.
        signature=slot.get('_signature')
        if signature is None:signature=json.dumps(slot,sort_keys=True,ensure_ascii=False)
        if signature==self.signature:return
        self.signature=signature
        if is_ent(self.kind) or self.kind in ('ion','spam'):
            selected=self.cycle.currentData()
            with QtCore.QSignalBlocker(self.cycle):
                self.cycle.clear()
                for n in sorted({r['cycle'] for r in slot['records']}):self.cycle.addItem(f'{n}회차',n)
                self.cycle.setCurrentIndex(max(0,self.cycle.findData(selected)))
        self.draw()

    def selected_records(self):
        records=self.slot['records'];mode=self.mode.currentIndex()
        if mode and records:
            cycle=max(r['cycle'] for r in records) if mode==1 else self.cycle.currentData()
            records=[r for r in records if r['cycle']==cycle]
        return records

    def ent_data(self):
        views=self.slot.get('_ent_views')
        if views is not None:
            mode=self.mode.currentIndex();cycle=None
            if mode and self.slot['records']:
                cycle=max(r['cycle'] for r in self.slot['records']) if mode==1 else self.cycle.currentData()
            return views.get(cycle,(None,None))
        return pool_ent(self.selected_records())

    def draw(self):
        if self.kind=='generic':return
        if not self.isVisible():self.draw_pending=True;return
        self.draw_pending=False
        try:
            self.cycle.setEnabled(self.mode.currentIndex()==2)
            if not is_ent(self.kind):self.figure.clear()
            if self.kind=='ion':self.draw_ion()
            elif self.kind=='spam':self.draw_spam()
            else:self.draw_ent()
            if not is_ent(self.kind):self.figure.tight_layout(pad=1.5)
            if not is_ent(self.kind):self.canvas.draw_idle()
        except Exception as exc:self.summary.setText('결과 표시 오류: '+str(exc))

    def showEvent(self,event):
        super().showEvent(event)
        if self.draw_pending:self.draw()

    def draw_ion(self):
        from labremote.experiments.ion_check.config import LABELS, pmt_names, default_mapping
        ax=self.figure.subplots();records=self.selected_records()
        settings=records[0]['settings'] if records else {}
        mapping=settings.get('mapping',default_mapping())
        for key,color in zip('abc',('#176eb5','#e68a2e','#8762ba')):
            # All retries remain visible; each cycle's final measurement forms its trend.
            x=[];y=[]
            for r in records:
                if not r['samples']:continue
                x.append(r['cycle']);y.append(r['samples'][-1]['counts'][key])
                ax.scatter([r['cycle']]*len(r['samples']),[s['counts'][key] for s in r['samples']],color=color,alpha=.28,s=15)
            ax.plot(x,y,'o-',color=color,label=key.upper()+': '+mapping['laser_'+key],ms=4)
            threshold=records[0]['settings'].get('threshold_'+key) if records else None
            if threshold is not None:ax.axhline(threshold,ls='--',lw=.8,color=color,alpha=.5)
        ax.set(xlabel='Group cycle (faint dots: retries)',ylabel=' + '.join(pmt_names(settings))+' counts');ax.grid(alpha=.2);ax.legend(fontsize=8)
        samples=[s for r in records for s in r['samples']]
        normal=sum(bool(r['samples']) and r['samples'][-1]['decision']=='normal' for r in records)
        last=LABELS.get(samples[-1]['decision'],samples[-1]['decision']) if samples else '대기'
        self.summary.setText(f'정상 {normal}/{len(records)} 실행 · 최근 판정: {last} · 총 측정 {len(samples)} · 재측정 {sum(max(0,len(r["samples"])-1) for r in records)}\n흐린 점: 모든 측정 / 선: 실행별 마지막 측정 · DAC 연결 상태는 개별 결과 참조')

    def draw_spam(self):
        ax=self.figure.subplots();profiles={}
        for r in self.selected_records():
            # Completed chamber runs only; interrupted SPAM is explicitly excluded.
            profiles.setdefault((r['chamber'],settings_key(r['settings'])),[]).append(r)
        summaries=[]
        for i,((chamber,profile),records) in enumerate(profiles.items()):
            valid=[r for r in records if r['status']=='completed']
            label=(chamber or self.slot['name'])+(' · '+profile[:4] if sum(k[0]==chamber for k in profiles)>1 else '')
            from labremote.experiments.characterization.shared.pulse_model import detector_data
            from labremote.experiments.characterization.rabi.model import detector_label
            pooled=detector_data(pool_spam([r['analysis'] for r in valid]))
            for role,channel in pooled.items():
                named=label+(' · '+detector_label(role) if len(pooled)>1 else '')
                values=[detector_data(r['analysis']).get(role,{}).get('spam_fidelity') for r in valid]
                ax.plot([r['cycle'] for r in valid],[100*v if v is not None else np.nan for v in values],'o-',label=named,ms=4)
                f=channel['spam_fidelity'];summaries.append(named+' '+(f'{f:.2%}' if f is not None else '—'))
        excluded=sum(r['status']!='completed' for r in self.selected_records())
        self.summary.setText('누적 fidelity: '+(' / '.join(summaries) or '대기')+f'\n상태별 오류/수신 수 합산 후 두 상태 동일 가중 · 미완료 실행 제외 {excluded}')
        ax.set(xlabel='Group cycle',ylabel='SPAM fidelity (%)');ax.grid(alpha=.2)
        if profiles:ax.legend(fontsize=8)

    def draw_ent(self):
        from labremote.experiments.entanglement.plotting import EntanglementPlot, Accumulator
        from labremote.experiments.entanglement.config import defaults
        c,d=self.ent_data()
        if d is None:
            from labremote.runtime.re_workflows import model
            experiment='entanglement_no_mirror' if self.kind=='ent_without_mirror' else 'entanglement'
            c=self.slot.get('preview_settings') or model(experiment).defaults();d=Accumulator(c).data()
            self.summary.setText('얽힘 결과 대기 · 완료된 FPGA batch만 누적')
        else:
            basis='ZZ' if c['basis']=='zz' else f"MW detuned · phase {c['phase_magnitude_deg']:g}°"
            self.summary.setText(f"{basis} · 완료 FPGA batch {len(d['batches'])} · 실제 trial {d['attempts']:,} · herald {d['heralds']:,}\n선택 그룹/회차의 완료 batch 누적 · population 오차: ±1σ binomial standard error")
        self.live_view.submit(d,c)

    def open_full(self):
        from labremote.experiments.entanglement.plotting import EntanglementPlot
        c,d=self.ent_data()
        if d is None:return
        dialog=QtWidgets.QDialog(self);dialog.setWindowTitle(self.title()+' · '+self.mode.currentText());dialog.resize(1150,850)
        layout=QtWidgets.QVBoxLayout(dialog);scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);layout.addWidget(scroll)
        figure=Figure(figsize=(12,14));canvas=FigureCanvasQTAgg(figure);canvas.setMinimumSize(950,1150);scroll.setWidget(canvas)
        EntanglementPlot(figure,c).update(d);canvas.draw_idle();self.dialogs.append(dialog);dialog.show()


class GroupDashboard(QtWidgets.QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.state=None;self.snapshot=None;self.reader=None;self.store=ResultStore();self.pending=None;self.closed=False;self.panels={};self.selected=None;self.rendered_group=None;self.generation=0
        root=QtWidgets.QVBoxLayout(self);row=QtWidgets.QHBoxLayout();root.addLayout(row)
        self.heading=QtWidgets.QLabel('Queue를 설정하면 그룹별 모니터가 자동으로 구성됩니다.');self.heading.setWordWrap(True);row.addWidget(self.heading,1)
        self.follow=QtWidgets.QCheckBox('실행 중 그룹 따라가기');self.follow.setChecked(True);row.addWidget(self.follow)
        self.follow.toggled.connect(lambda _:self.show_snapshot() if self.snapshot else None)
        split=QtWidgets.QSplitter();root.addWidget(split,1);self.groups=QtWidgets.QListWidget();self.groups.setMinimumWidth(190);self.groups.setMaximumWidth(300);split.addWidget(self.groups)
        self.groups.currentRowChanged.connect(self.select_group);self.groups.itemClicked.connect(lambda _:self.follow.setChecked(False))
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);split.addWidget(scroll);body=QtWidgets.QWidget();scroll.setWidget(body);self.body=QtWidgets.QVBoxLayout(body)
        self.group_title=QtWidgets.QLabel();self.group_title.setWordWrap(True);self.body.addWidget(self.group_title)
        self.progress=QtWidgets.QProgressBar();self.body.addWidget(self.progress)
        self.monitor_tabs=ScrollTabs();self.body.addWidget(self.monitor_tabs,1)
        self.table=QtWidgets.QTableWidget(0,6);self.table.setHorizontalHeaderLabels(['회차','Workflow','작업 반복','상태','측정 요약','시간(s)'])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers);self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Interactive);self.table.horizontalHeader().setStretchLastSection(True);self.table.setMinimumHeight(190);self.body.addWidget(self.table)
        self.details=QtWidgets.QPlainTextEdit();self.details.setReadOnly(True);self.details.setMaximumHeight(120);self.body.addWidget(self.details);self.table.itemSelectionChanged.connect(self.show_details)
        self.table.setMaximumHeight(210);self.details.setMaximumHeight(85)
        self.warning=QtWidgets.QLabel();self.warning.setWordWrap(True);root.addWidget(self.warning)
        self.timer=QtCore.QTimer(self);self.timer.setSingleShot(True);self.timer.setInterval(1200);self.timer.timeout.connect(self.poll)
        self.watcher=QtCore.QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(self.files_changed);self.watcher.directoryChanged.connect(self.files_changed)
        self.dirty=False

    def files_changed(self,*args):
        self.dirty=True
        if self.isVisible() and not self.timer.isActive():self.timer.start()

    def showEvent(self,event):
        super().showEvent(event)
        if self.dirty:self.timer.start(0)

    def accept(self,state):
        if self.closed:return
        identity=(state.get('queue_id'),state.get('folder'))
        if self.state is None or identity!=(self.state.get('queue_id'),self.state.get('folder')):
            self.generation+=1;self.selected=None;self.snapshot=None;self.rendered_group=None;self.store=ResultStore()
        self.state=deepcopy(state);self.pending=(self.generation,self.state)
        self.heading.setText(f"Queue · {state['status']} · 그룹별 독립 누적")
        self.launch()

    def poll(self):
        if not self.isVisible():return
        if self.state and self.dirty and not self.pending:
            self.dirty=False
            self.pending=(self.generation,self.state);self.launch()

    def launch(self):
        if self.closed or self.pending is None or self.still_running():return
        generation,state=self.pending;self.pending=None
        self.reader=SnapshotReader(self.store,state,self)
        self.reader.loaded.connect(lambda snapshot,g=generation:self.loaded(g,snapshot))
        reader=self.reader
        self.reader.failed.connect(self.warning.setText);self.reader.finished.connect(lambda:self.reader_finished(reader));self.reader.start()

    def reader_finished(self,reader):
        if not self.closed:
            current=set(self.watcher.directories()+self.watcher.files())
            target=set(getattr(reader,'watch_paths',()))
            if current-target:self.watcher.removePaths(sorted(current-target))
            if target-current:self.watcher.addPaths(sorted(target-current))
        if self.reader is reader:self.reader=None
        reader.deleteLater();self.launch()

    def loaded(self,generation,snapshot):
        if self.closed or generation!=self.generation:return
        self.snapshot=snapshot;self.show_snapshot()

    def show_snapshot(self):
        groups=self.snapshot['groups'];state=self.snapshot['state']
        if self.follow.isChecked():
            active=next((group_key(s) for s in state['steps'] if s['status']=='running'),None)
            if active:self.selected=active
        keys=[g['key'] for g in groups]
        if self.selected not in keys:self.selected=keys[0] if keys else None
        with QtCore.QSignalBlocker(self.groups):
            while self.groups.count()>len(groups):self.groups.takeItem(self.groups.count()-1)
            for index,g in enumerate(groups):
                cycles={s.get('group_iteration',s['job_repeat']) for s in g['steps']}
                done=sum(all(s['status']=='completed' for s in g['steps'] if s.get('group_iteration',s['job_repeat'])==c) for c in cycles)
                status='실행 중' if any(s['status']=='running' for s in g['steps']) else '실패' if any(s['status']=='failed' for s in g['steps']) else '완료' if done==len(cycles) else '대기/중단'
                text=f"{g['name']}\n전체 반복 {g['iteration']} · {status} · {done}/{len(cycles)}회 완료"
                if index>=self.groups.count():self.groups.addItem(text)
                elif self.groups.item(index).text()!=text:self.groups.item(index).setText(text)
            self.groups.setCurrentRow(keys.index(self.selected) if self.selected in keys else -1)
        self.warning.setText('\n'.join(self.snapshot['warnings'][:4]));self.render_group()

    def select_group(self,index):
        if self.snapshot and 0<=index<len(self.snapshot['groups']):
            self.selected=self.snapshot['groups'][index]['key'];self.render_group()

    def render_group(self):
        group=next((g for g in self.snapshot['groups'] if g['key']==self.selected),None) if self.snapshot else None
        if group is None:
            self.clear_panels()
            self.panels={};self.group_title.clear();self.table.setRowCount(0);self.details.clear();self.progress.setValue(0);return
        identity=(self.generation,self.selected)
        slots=group['slots'];keys=[(s['job_id'],s['kind'],s['profile']) for s in slots]
        if self.rendered_group!=identity or set(keys)!=set(self.panels):
            previous=self.monitor_tabs.currentIndex()
            preferences={k:(v.mode.currentIndex(),v.cycle.currentData()) for k,v in self.panels.items()}
            self.clear_panels();self.panels={}
            for slot in slots:
                key=slot['job_id'],slot['kind'],slot['profile'];panel=WorkflowPanel(slot);self.panels[key]=panel
                if key in preferences:
                    mode,cycle=preferences[key];panel.mode.setCurrentIndex(mode)
                    panel.cycle.setCurrentIndex(max(0,panel.cycle.findData(cycle)))
                page=QtWidgets.QScrollArea();page.setWidgetResizable(True);page.setWidget(panel)
                label=panel.title()
                self.monitor_tabs.addTab(page,label)
                self.monitor_tabs.setTabToolTip(self.monitor_tabs.count()-1,'Queue item: '+slot['job_id'])
            self.monitor_tabs.setCurrentIndex(max(0,min(previous,self.monitor_tabs.count()-1)))
            self.rendered_group=identity
        else:
            for slot,key in zip(slots,keys):self.panels[key].update_slot(slot)
        for i,panel in enumerate(self.panels.values()):
            label=panel.title()
            if sum(p.title()==label for p in self.panels.values())>1:label+=' · '+panel.slot['job_id'][:6]
            self.monitor_tabs.setTabText(i,label)
        self.group_title.setText(f"{group['name']} · 전체 반복 {group['iteration']}\n그룹/Queue 항목별 누적 · 설정이 달라진 결과는 별도로 표시합니다.")
        cycles={s.get('group_iteration',s['job_repeat']) for s in group['steps']}
        done=sum(all(s['status']=='completed' for s in group['steps'] if s.get('group_iteration',s['job_repeat'])==c) for c in cycles)
        active=next((s['name'] for s in group['steps'] if s['status']=='running'),'')
        self.progress.setRange(0,len(cycles));self.progress.setValue(done);self.progress.setFormat(f'{done}/{len(cycles)}회 완료'+(' · '+active if active else ''))
        self.group=group;selected=self.table.currentRow();self.table.setRowCount(len(group['steps']))
        records_by_step={}
        for slot in slots:
            for record in slot['records']:records_by_step.setdefault(record['step_id'],[]).append(record)
        for i,s in enumerate(group['steps']):
            records=records_by_step.get(s['step_id'],[]);parts=[]
            for r in records:
                if r['kind']=='ion' and r['samples']:parts.append(r['samples'][-1]['decision']+f" ({len(r['samples'])} measurements)")
                elif r['kind']=='spam':
                    f=r['analysis'].get('spam_fidelity');parts.append((r['chamber'] or s['name'])+' '+(f'{f:.2%}' if f is not None else '—'))
                elif is_ent(r['kind']):parts.append(r['_summary'] if '_summary' in r else f"{sum(b['heralded'] for b in r['batches'])} herald / {sum(b['attempts'] for b in r['batches']):,} trials")
            if not parts:parts=[s.get('result',{}).get('reason',s.get('reason',''))]
            values=[s.get('group_iteration',s['job_repeat']),s['name'],s['job_repeat'],s['status'],' · '.join(parts),f"{s['elapsed_s']:.2f}" if 'elapsed_s' in s else '']
            for col,v in enumerate(values):
                old=self.table.item(i,col);text=str(v)
                if old is None:self.table.setItem(i,col,QtWidgets.QTableWidgetItem(text))
                elif old.text()!=text:old.setText(text)
        if 0<=selected<self.table.rowCount():self.table.selectRow(selected)
        self.show_details()

    def clear_panels(self):
        while self.monitor_tabs.count():
            widget=self.monitor_tabs.widget(0);self.monitor_tabs.removeTab(0);widget.deleteLater()

    def show_details(self):
        i=self.table.currentRow()
        self.details.setPlainText(json.dumps(self.group['steps'][i],ensure_ascii=False,indent=2)[:30000] if hasattr(self,'group') and 0<=i<len(self.group['steps']) else '')

    def still_running(self):return self.reader is not None and self.reader.isRunning()
    def shutdown(self):
        self.closed=True;self.pending=None;self.timer.stop()
        paths=self.watcher.directories()+self.watcher.files()
        if paths:self.watcher.removePaths(paths)
    def closeEvent(self,event):
        self.shutdown()
        if self.reader:self.reader.wait()
        super().closeEvent(event)
