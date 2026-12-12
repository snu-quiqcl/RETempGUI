"""Run archive loading/reanalysis off the GUI thread; deliver only the latest request."""
from concurrent.futures import ThreadPoolExecutor
from PyQt5 import QtCore

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='result-read')


class ResultLoader(QtCore.QObject):
    finished = QtCore.pyqtSignal(object)
    def __init__(self, parent):
        super().__init__(parent)
        self.future = None
        self.finished.connect(self.complete)
        parent.installEventFilter(self)

    def start(self, read, ready, failed):
        self.cancel()
        self.ready, self.failed = ready, failed
        self.future = _pool.submit(read)
        self.future.add_done_callback(self.notify_finished)

    def notify_finished(self,future):
        try:self.finished.emit(future)
        except RuntimeError:pass  # The view was destroyed while its file was loading.

    def cancel(self):
        if self.future is not None:
            self.future.cancel()
        self.future = None

    def poll(self):
        if self.future is None or not self.future.done():
            return
        self.complete(self.future)

    @QtCore.pyqtSlot(object)
    def complete(self,future):
        if future is not self.future:return
        if not self.parent().isVisible():return
        self.future = None
        try:
            value = future.result()
            self.ready(value)
        except Exception as exc:
            self.failed(str(exc))

    def eventFilter(self,obj,event):
        if event.type()==QtCore.QEvent.Show and self.future is not None and self.future.done():
            QtCore.QTimer.singleShot(0,self.poll)
        return False
