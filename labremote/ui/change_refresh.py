"""Coalesced, event-driven replacements for UI state polling timers."""
from PyQt5 import QtCore
from weakref import WeakSet
import logging


class Events(QtCore.QObject):
    changed = QtCore.pyqtSignal(object, str)

    def __init__(self):
        super().__init__();self.listeners=WeakSet()
        self.changed.connect(self.notify)

    def notify(self,worker,kind,payload=()):
        for listener in tuple(self.listeners):
            try:
                if listener.accepts(worker,kind,payload):listener.request()
            except Exception:logging.exception('UI change notification failed: %s',kind)


EVENTS = None


def events():
    global EVENTS
    if EVENTS is None:EVENTS = Events()
    return EVENTS


def watch_worker(worker):
    bus = events()
    for name in ('connected','disconnected','snapshot','handle_changed','task_changed','busy_changed','waveform_changed','failure','finished'):
        signal = getattr(worker,name,None)
        if signal is not None:
            signal.connect(lambda *args, w=worker, kind=name:bus.notify(w,kind,args))


class ChangeRefresh(QtCore.QObject):
    timeout = QtCore.pyqtSignal()

    def __init__(self,parent,*,kinds=None,families=None,tasks=None,connections=(),workers=None,visible_only=True,predicate=None):
        super().__init__(parent)
        self.active=False;self.pending=False;self.dirty=False
        self.tasks=set(tasks) if tasks is not None else None
        self.kinds=set(kinds or (('connected','disconnected','task_changed') if tasks is not None else
                       ('connected','disconnected','snapshot','handle_changed','task_changed','busy_changed','waveform_changed','failure','finished')))
        self.families=set(families) if families is not None else None
        self.connections=set(connections);self.visible_only=visible_only;self.predicate=predicate
        self.workers=workers
        bus=events();bus.listeners.add(self)
        parent.destroyed.connect(lambda:bus.listeners.discard(self))
        self.timer=QtCore.QTimer(self);self.timer.setSingleShot(True);self.timer.timeout.connect(self.deliver)
        parent.installEventFilter(self)

    def setInterval(self, milliseconds):
        pass

    def start(self, milliseconds=None):
        self.active=True;self.request()

    def stop(self):self.active=False;self.timer.stop();self.pending=False
    def isActive(self):return self.active

    def accepts(self,worker,kind,payload=()):
        if not self.active or (self.visible_only and not self.parent().isVisible()):return False
        if kind not in self.kinds:return False
        if kind=='task_changed' and self.tasks is not None and (not payload or payload[0] not in self.tasks):return False
        family=getattr(worker,'family',None)
        if self.families is not None and family not in self.families:return False
        own=getattr(self.parent(),'worker',None)
        if own is not None and own is not worker and not (kind in ('connected','disconnected') and family in self.connections):
            related=self.workers() if callable(self.workers) else self.workers or ()
            if worker not in related:return False
        return self.predicate is None or self.predicate(worker,kind,payload)

    def changed(self,worker,kind):
        if self.accepts(worker,kind):self.request()

    def request(self):
        self.dirty=True
        if self.active and not self.pending and (not self.visible_only or self.parent().isVisible()):
            self.pending=True;self.timer.start(0)

    def deliver(self):
        self.pending=False
        if self.active and (not self.visible_only or self.parent().isVisible()):
            self.dirty=False;self.timeout.emit()

    def eventFilter(self,obj,event):
        if event.type()==QtCore.QEvent.Show:self.request()
        elif event.type()==QtCore.QEvent.Hide and self.visible_only:
            self.timer.stop();self.pending=False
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
