from labremote.ui.responsive import ScrollTabs
"""Read-only queue outcomes and metrics, independent of hardware polling."""
import json
from copy import deepcopy
import math
from pathlib import Path
from PyQt5 import QtCore,QtGui,QtWidgets
from labremote.runtime.workflow_queue import read
from labremote.runtime.workflow_result import display_status

class ManifestReader(QtCore.QThread):
    loaded=QtCore.pyqtSignal(object)
    failed=QtCore.pyqtSignal(str)
    def __init__(self,path,parent=None):super().__init__(parent);self.path=path
    def run(self):
        try:
            data=read(self.path)
            if not isinstance(data,dict) or data.get('schema_version')!=1 or not isinstance(data.get('steps'),list) or not isinstance(data.get('status'),str):raise ValueError('Not a workflow Queue manifest')
            for step in data['steps']:
                if not isinstance(step,dict) or not all(k in step for k in ('step_id','name','iteration','job_repeat','status')):raise ValueError('Invalid Queue step')
                if 'elapsed_s' in step and not isinstance(step['elapsed_s'],(int,float)):raise ValueError('Invalid step duration')
                result=step.get('result',{})
                if not isinstance(result,dict) or not isinstance(result.get('metrics',{}),dict):raise ValueError('Invalid step result')
            data['folder']=str(Path(self.path).resolve().parent);self.loaded.emit(data)
        except Exception as exc:self.failed.emit(str(exc))

class QueueMonitor(QtWidgets.QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.latest=None;self.current=None;self.follow=True;self.reader=None
        self.pending_view=None;self.closed=False
        self.update_timer=QtCore.QTimer(self);self.update_timer.setSingleShot(True)
        self.update_timer.setInterval(50);self.update_timer.timeout.connect(self.flush_view)
        root=QtWidgets.QVBoxLayout(self)
        self.views=ScrollTabs();root.addWidget(self.views)
        from .queue_group_monitor import GroupDashboard
        self.dashboard=GroupDashboard(self);self.views.addTab(self.dashboard,'그룹별 모니터')
        overview=QtWidgets.QWidget();self.views.addTab(overview,'전체 실행 목록')
        toolbar=QtWidgets.QHBoxLayout();root.insertLayout(0,toolbar)
        layout=QtWidgets.QVBoxLayout(overview);row=toolbar
        for title,fn in [('현재 Queue 보기',self.show_current),('저장된 Queue 열기',self.open_manifest),('결과 폴더 열기',self.open_folder)]:
            button=QtWidgets.QPushButton(title);button.clicked.connect(fn);row.addWidget(button)
        row.addStretch();self.metric=QtWidgets.QComboBox();self.metric.addItem('실행 시간 (s)','elapsed_s');row.addWidget(self.metric);self.metric.currentIndexChanged.connect(self.draw)
        self.status=QtWidgets.QLabel('Queue 실행 결과를 기다립니다.');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.table=QtWidgets.QTableWidget(0,9);self.table.setHorizontalHeaderLabels(['Step','Workflow','전체 반복','작업 반복','상태','시간(s)','종료 사유','그룹','그룹 반복'])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers);self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows);self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents);self.table.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.table,2)
        self.table.itemSelectionChanged.connect(self.selection)
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        self.figure=Figure(figsize=(8,2));self.axis=self.figure.subplots();self.canvas=FigureCanvasQTAgg(self.figure);layout.addWidget(self.canvas,1)
        self.details=QtWidgets.QPlainTextEdit();self.details.setReadOnly(True);self.details.setMaximumHeight(170);layout.addWidget(self.details)
        self.overview_dirty=False;self.row_values=[];self.metric_keys=None;self.details_value=None;self.plot_values=None
        self.line,=self.axis.plot([],[],'o-')
        self.axis.grid(True,alpha=.3);self.figure.subplots_adjust(left=.12,right=.97,bottom=.25,top=.95)
        self.views.currentChanged.connect(self.view_changed)
    def accept_live(self,state):
        if getattr(self.parent(),'_closing',False):self.shutdown();return
        self.latest=state
        if self.follow:self.queue_view('state',state)
    def accept_plan(self,plan):
        if not self.follow or (self.latest and self.latest.get('status') in ('running','paused')):return
        self.queue_view('plan',deepcopy(plan))
    def queue_view(self,kind,value):
        if self.closed:return
        # Coalesce bursts; hidden monitors retain only the newest requested view.
        self.pending_view=(kind,value)
        if self.isVisible() and not self.update_timer.isActive():self.update_timer.start(50)
    def flush_view(self):
        if self.closed or not self.isVisible() or self.pending_view is None:return
        kind,value=self.pending_view;self.pending_view=None
        try:
            if kind=='plan':
                from labremote.runtime.queue_monitor_data import preview
                value=preview(value)
            self.show_manifest(value)
        except Exception as exc:self.dashboard.heading.setText('Queue 구성 확인: '+str(exc))
    def showEvent(self,event):
        super().showEvent(event)
        if self.pending_view is not None and not self.closed:self.update_timer.start(0)
        if self.views.currentIndex()==1:self.refresh_overview()
    def hideEvent(self,event):
        self.update_timer.stop()
        super().hideEvent(event)
    def show_current(self):
        self.follow=True
        if self.latest:
            self.dashboard.full_refresh=True;self.show_manifest(self.latest)
    def show_saved(self,state):
        # An explicit reopen is a full validation, even for the same Queue.
        self.dashboard.full_refresh=True;self.show_manifest(state)
    def show_manifest(self,state):
        self.pending_view=None;self.update_timer.stop()
        self.dashboard.accept(state)
        self.current=state;self.overview_dirty=True
        if self.views.currentIndex()==1 and self.isVisible():self.refresh_overview()
    def view_changed(self,index):
        if index==1:self.refresh_overview()
    def refresh_overview(self):
        if not self.current or not self.overview_dirty:return
        self.overview_dirty=False;state=self.current;steps=state['steps']
        from collections import Counter
        counts=Counter(display_status(p['status'],p.get('result')) for p in steps)
        self.status.setText(f"{state['status']} · 성공 {counts['completed']} / 조기 종료 {counts['조기 종료']} / 실패 {counts['failed']} / 취소 {counts['cancelled']} / 건너뜀 {counts['skipped']} / 실행 {counts['running']} / 대기 {counts['pending']} · {state.get('folder','')}"+(' · '+state['error'] if state.get('error') else ''))
        selected=self.table.currentRow();self.table.setRowCount(len(steps))
        rows=[]
        for i,p in enumerate(steps):
            values=tuple(map(str,[p['step_id'],p['name'],p['iteration'],p['job_repeat'],display_status(p['status'],p.get('result')),f"{p['elapsed_s']:.3f}" if 'elapsed_s' in p else '',p.get('result',{}).get('reason',p.get('reason','')),p.get('group_name',''),f"{p['group_iteration']}/{p['group_repeat']}" if 'group_iteration' in p else '']))
            rows.append(values)
            if i<len(self.row_values) and self.row_values[i]==values:continue
            for j,v in enumerate(values):
                old=self.table.item(i,j);text=str(v)
                if old is None:self.table.setItem(i,j,QtWidgets.QTableWidgetItem(text))
                elif old.text()!=text:old.setText(text)
        self.row_values=rows
        keys=sorted({k for p in steps for k,v in p.get('result',{}).get('metrics',{}).items() if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)})
        if keys!=self.metric_keys:
            self.metric_keys=keys;choice=self.metric.currentData()
            with QtCore.QSignalBlocker(self.metric):
                self.metric.clear();self.metric.addItem('실행 시간 (s)','elapsed_s')
                for k in keys:self.metric.addItem(k,'metric:'+k)
                index=self.metric.findData(choice);self.metric.setCurrentIndex(max(0,index))
        if 0<=selected<len(steps):self.table.selectRow(selected)
        self.selection();self.draw()
    def draw(self):
        if not self.current:return
        if self.views.currentIndex()!=1:
            self.overview_dirty=True;return
        key=self.metric.currentData();x=[];y=[]
        for i,p in enumerate(self.current['steps']):
            v=p.get('elapsed_s') if key=='elapsed_s' else p.get('result',{}).get('metrics',{}).get((key or '')[7:])
            if isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v):x.append(i+1);y.append(v)
        values=(key,x,y)
        if values==self.plot_values:return
        self.plot_values=values;self.line.set_data(x,y);self.axis.relim();self.axis.autoscale_view()
        self.axis.set(xlabel='Execution step',ylabel=self.metric.currentText());self.canvas.draw_idle()
    def selection(self):
        i=self.table.currentRow()
        value=self.current['steps'][i] if self.current and 0<=i<len(self.current['steps']) else None
        if value!=self.details_value:
            self.details_value=deepcopy(value)
            self.details.setPlainText(json.dumps(value,ensure_ascii=False,indent=2)[:50000] if value is not None else '')
    def open_manifest(self):
        if self.reader is not None and self.reader.isRunning():return
        path,_=QtWidgets.QFileDialog.getOpenFileName(self,'Open Queue manifest','','Queue (queue_manifest.json)')
        if path:
            self.follow=False;self.pending_view=None;self.update_timer.stop();self.reader=ManifestReader(path,self);self.reader.loaded.connect(self.show_saved);self.reader.failed.connect(self.status.setText);self.reader.start()
    def open_folder(self):
        if not self.current:return
        if not self.current.get('folder'):return
        if self.views.currentIndex()==0:
            dashboard=self.dashboard;i=dashboard.table.currentRow();path=Path(self.current['folder'])
            if hasattr(dashboard,'group') and 0<=i<len(dashboard.group['steps']):path=path/dashboard.group['steps'][i].get('directory','')
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path)));return
        i=self.table.currentRow();path=Path(self.current.get('folder',''))
        if 0<=i<len(self.current['steps']):path=path/self.current['steps'][i].get('directory','')
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path)))
    def still_running(self):return self.update_timer.isActive() or (self.reader is not None and self.reader.isRunning()) or self.dashboard.still_running()
    def shutdown(self):
        self.closed=True;self.pending_view=None;self.update_timer.stop();self.dashboard.shutdown()
    def closeEvent(self,event):
        self.shutdown()
        if self.dashboard.reader:self.dashboard.reader.wait()
        if self.reader:self.reader.wait()
        super().closeEvent(event)
