"""Coalesced, event-driven replacements for UI state polling timers."""
from PyQt5 import QtCore


class Events(QtCore.QObject):
    changed = QtCore.pyqtSignal(object, str)


EVENTS = None


def events():
    global EVENTS
    if EVENTS is None:EVENTS = Events()
    return EVENTS


def watch_worker(worker):
    bus = events()
    for name in ('connected','disconnected','snapshot','handle_changed','task_changed','task_progress','busy_changed','waveform_changed','failure','finished'):
        signal = getattr(worker,name,None)
        if signal is not None:
            signal.connect(lambda *args, w=worker, kind=name:bus.changed.emit(w,kind))


class ChangeRefresh(QtCore.QObject):
    timeout = QtCore.pyqtSignal()

    def __init__(self,parent):
        super().__init__(parent)
        self.active=False;self.pending=False
        events().changed.connect(self.changed)
        parent.installEventFilter(self)

    def setInterval(self, milliseconds):
        pass

    def start(self, milliseconds=None):
        self.active=True;self.request()

    def stop(self):self.active=False
    def isActive(self):return self.active

    @QtCore.pyqtSlot(object,str)
    def changed(self,worker,kind):
        if kind=='task_progress' and not self.parent().isVisible():return
        own=getattr(self.parent(),'worker',None)
        if own is None or own is worker or kind in ('connected','disconnected'):
            self.request()

    def request(self):
        if self.active and not self.pending:
            self.pending=True
            QtCore.QTimer.singleShot(0,self.deliver)

    def deliver(self):
        self.pending=False
        if self.active:self.timeout.emit()

    def eventFilter(self,obj,event):
        if event.type() in (QtCore.QEvent.Show,QtCore.QEvent.FocusIn):self.request()
        return False


class OnConnected(QtCore.QObject):
    """Register backend monitoring once on connection, without a GUI polling clock."""
    timeout=QtCore.pyqtSignal()

    def __init__(self,parent):
        super().__init__(parent)
        self.active=False
        parent.worker.connected.connect(self.changed)

    def setInterval(self,milliseconds):pass
    def start(self):
        self.active=True
        if self.parent().worker.ps is not None:QtCore.QTimer.singleShot(0,self.changed)
    def stop(self):self.active=False
    def changed(self,*args):
        if self.active:self.timeout.emit()
