"""Motor operations use the same InstrumentServer transport as RF devices."""
from PyQt5 import QtCore
from labremote.runtime.parameters import LIBRARY
from labremote.runtime.device_worker import DeviceWorker
from labremote.runtime.io import acquire
from labremote.runtime.network import configure_client_timeout
from labremote.configuration.device_config import load_device_config


class MotorWorker(DeviceWorker):
    family = 'motors'
    identity_warning = QtCore.pyqtSignal(str)

    def enqueue(self, handle):
        # Keep the actuator still between a fiber move and the photon sample.
        # Reads remain available. A manual STOP also cancels the search.
        if handle.action not in ('MOVE', 'MOVE_RELATIVE', 'HOME', 'OPEN', 'CLOSE', 'BACKLASH_SET', 'STOP'):
            return super().enqueue(handle)
        with self._lock:
            for task in self._background_tasks:
                if (getattr(task, 'label', None) != 'FIBER_ALIGN' or handle.group is task.group
                        or task.handle.done.is_set()):
                    continue
                if handle.action == 'STOP':
                    if handle.group is None or handle.group is not getattr(task, 'cleanup_group', None):
                        task.handle.request_cancel()
                else:
                    handle.finish(RuntimeError('Stop Fiber Align before moving this motor'))
                    return handle
            return super().enqueue(handle)

    def execute(self, handle):
        super().execute(handle)
        state = LIBRARY.read((self._execution_device, 'status'))
        value = state.observed if state.quality == 'valid' else None
        if not isinstance(value, dict):return
        warning = value.get('identity_warning')
        warning_id = value.get('identity_warning_id')
        if warning and warning_id and warning_id != getattr(self, '_last_identity_warning', None):
            self._last_identity_warning = warning_id
            self.identity_warning.emit(warning)

    def make_monitor(self):
        from .monitor import Monitor
        return Monitor(self)

    def identify(self):
        # Home/full travel can take longer than other instruments' requests.
        timeout = load_device_config(self.family, self.name)['connection']['timeout_s']
        configure_client_timeout(self.cli, timeout)
        return acquire(self.ps.status)
