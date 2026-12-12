"""Coalesce live plots; numerical fitting never runs on the GUI thread."""
from concurrent.futures import ThreadPoolExecutor
from PyQt5 import QtCore
from labremote.experiments.entanglement.plotting import decay_fits, EntanglementPlot

_pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='decay-fit')

def prepare(data,settings):
    last=data.get('latest') or dict(a=[0]*120,c=[0]*120)
    return dict(accumulated=decay_fits(data,settings),latest_batch=decay_fits(last,settings))

class EntanglementView(QtCore.QObject):
    finished=QtCore.pyqtSignal()
    def __init__(self,widget,figure,canvas,on_error):
        super().__init__(widget)
        self.widget,self.figure,self.canvas,self.on_error=widget,figure,canvas,on_error
        self.pending=None;self.active=None;self.future=None;self.plot=None
        self.last_submission=None
        self.timer=QtCore.QTimer(self);self.timer.setInterval(1000)
        self.timer.setSingleShot(True);self.timer.timeout.connect(self.tick)
        self.finished.connect(self.tick);widget.installEventFilter(self);self.stopped=False

    def submit(self,data,settings):
        if self.last_submission is not None and self.last_submission[0] is data and self.last_submission[1]==settings:return
        self.last_submission=(data,settings)
        self.pending=(data,settings)
        if self.widget.isVisible() and not self.timer.isActive() and self.future is None:self.timer.start()

    def eventFilter(self,obj,event):
        if event.type()==QtCore.QEvent.Show and not self.stopped:self.timer.start(0)
        return False

    def notify_finished(self,future):
        try:self.finished.emit()
        except RuntimeError:pass

    def tick(self):
        if self.stopped or not self.widget.isVisible():return
        if self.future is not None:
            if not self.future.done():return
            data,settings=self.active
            try:
                fits=self.future.result()
                # A completed fit may belong to an older update hidden by a
                # newer batch. Only the latest requested result is displayed.
                if self.pending is None:
                    if self.plot is None or self.plot.config!=settings:
                        self.plot=EntanglementPlot(self.figure,settings,reuse_artists=True)
                    self.plot.update(data,prepared_fits=fits);self.canvas.draw_idle()
            except Exception as exc:self.on_error('결과 표시 오류: '+str(exc))
            self.future=None;self.active=None
        if self.pending is not None:
            self.active=self.pending;self.pending=None
            self.future=_pool.submit(prepare,*self.active)
            self.future.add_done_callback(self.notify_finished)

    def stop(self):
        self.stopped=True;self.timer.stop();self.pending=None
        if self.future is not None:self.future.cancel()
