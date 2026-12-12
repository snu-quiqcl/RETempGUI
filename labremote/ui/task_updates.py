"""Route results by experiment; keep one display state while a view is hidden.

These are UI projections only. Execution handles, raw data and saved results
never depend on a subscriber or on whether its widget is visible.
"""
import logging
from collections import defaultdict
from weakref import WeakSet
from PyQt5 import QtCore


class TaskUpdates(QtCore.QObject):
    def __init__(self, worker):
        super().__init__(worker if isinstance(worker, QtCore.QObject) else None)
        self.subscribers = defaultdict(WeakSet)
        worker.task_progress.connect(self.dispatch)

    @QtCore.pyqtSlot(str, object)
    def dispatch(self, label, state):
        for target in tuple(self.subscribers.get(label, ())):
            if target.matches(state):target.receive(label, state)


def subscribe(widget, worker, callback, label, *, accept=None, **criteria):
    router = getattr(worker, '_task_updates', None)
    if router is None:
        router = worker._task_updates = TaskUpdates(worker)
    target = TaskSubscription(widget, callback, criteria, accept)
    router.subscribers[label].add(target)
    widget.destroyed.connect(lambda:router.subscribers[label].discard(target))
    return target


class TaskSubscription(QtCore.QObject):
    def __init__(self, widget, callback, criteria, accept):
        super().__init__(widget)
        self.widget, self.callback, self.criteria, self.accept = widget, callback, criteria, accept
        self.pending = None; self.run_id = None; self.points = {}; self.changed_points = {}; self.samples = {}
        self.full = False
        self.timer = QtCore.QTimer(self);self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.flush)
        widget.installEventFilter(self)

    def matches(self, state):
        own=getattr(self.widget,'own_handle',None)
        if own is not None and not own.done.is_set() and state.get('run_id')!=own.request_id:return False
        return (all(state.get(key)==value for key,value in self.criteria.items())
                and (self.accept is None or self.accept(state)))

    def receive(self, label, state):
        run_id = state.get('run_id')
        if run_id != self.run_id:
            self.points.clear();self.changed_points.clear();self.samples.clear();self.full=True
            self.run_id=run_id
        # Some older producers publish a single completed point. Fold those
        # deltas into the current result, never queue every intermediate event.
        point=state.get('point')
        if label=='MOTOR_SCAN' and point is not None:
            ix,iy,value=point;key=(state.get('iz',0),iy,ix)
            self.points[key]=self.changed_points[key]=dict(index=key,value=value)
        elif label=='DECAY_SCAN' and point is not None:
            key=tuple(point['index']);self.points[key]=self.changed_points[key]=point
        elif label=='ION_CHECK':
            result=state.get('result')
            if result is not None:
                self.samples={s['attempt']:s for s in result['samples']}
            elif state.get('sample') is not None:
                sample=state['sample'];self.samples[sample['attempt']]=sample
        self.pending=(label,state)
        if self.widget.isVisible() and not self.timer.isActive():self.timer.start(0)

    def flush(self):
        if not self.widget.isVisible() or self.pending is None:return
        label,state=self.pending;self.pending=None
        if label in ('MOTOR_SCAN','DECAY_SCAN'):
            state=dict(state,_display_points=tuple((self.points if self.full else self.changed_points).values()))
        elif label=='ION_CHECK':
            state=dict(state,_display_samples=tuple(self.samples.values()))
        self.full=False;self.changed_points.clear()
        try:self.callback(label,state)
        except Exception:
            # A display error must not escape into acquisition/control logic.
            logging.exception('Experiment result display failed: %s',label)

    def eventFilter(self, obj, event):
        if event.type()==QtCore.QEvent.Hide:self.timer.stop()
        elif event.type()==QtCore.QEvent.Show:
            self.full=True
            if self.pending is not None:self.timer.start(0)
        return False
