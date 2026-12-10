"""Operation-scoped device ownership only; no threads, execution or cancellation."""
from contextvars import ContextVar
import threading

CURRENT_OWNER = ContextVar('device_owner', default=None)


def device_id(host, port, name):
    host = str(host).strip().lower().rstrip('.')
    if host in ('localhost', '::1', '[::1]'): host = '127.0.0.1'
    return (host, int(port), str(name).strip())


class DeviceLease:
    def __init__(self, manager, devices):
        self.manager, self.devices = manager, devices

    def release(self):
        with self.manager._changed:
            for device in self.devices:
                if self.manager._owners.get(device) is self:
                    del self.manager._owners[device]
            self.manager._changed.notify_all()


class OwnershipManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._owners = {}
        self._waiting = []
        self._faults = {}

    def fail(self,device,message):
        with self._changed:self._faults.setdefault(self._key(device),str(message))

    def recovered(self,device):
        with self._changed:self._faults.pop(self._key(device),None)

    def check_available(self,device):
        with self._changed:message=self._faults.get(self._key(device))
        if message:raise ConnectionError('Device state unconfirmed; reconnect explicitly: '+message)

    def owner(self, device):
        with self._lock: return self._owners.get(self._key(device))

    @staticmethod
    def _key(device):
        if device[0]=='serial':return ('serial',str(device[1]).strip().upper())
        try:return device_id(*device)
        except (TypeError,ValueError):return tuple(device)

    def reserve(self,devices):
        """Record submission order, including clients sharing a physical device."""
        from types import SimpleNamespace
        request=SimpleNamespace(devices=frozenset(self._key(d) for d in devices))
        with self._changed:self._waiting.append(request)
        return request

    def withdraw(self,request):
        with self._changed:
            self._waiting[:]=[r for r in self._waiting if r is not request]
            self._changed.notify_all()

    def acquire(self, devices, *, request=None, check_cancelled=None):
        devices = frozenset(self._key(device) for device in devices)
        if request is None:request=self.reserve(devices)
        try:
            with self._changed:
                request.devices=devices
                while True:
                    if check_cancelled is not None:check_cancelled()
                    earlier=[]
                    for waiting in self._waiting:
                        if waiting is request:break
                        earlier.append(waiting)
                    if not any(d in self._owners for d in devices) and not any(devices.intersection(r.devices) for r in earlier):
                        lease=DeviceLease(self,devices)
                        for device in devices:self._owners[device]=lease
                        return lease
                    self._changed.wait(.05)
        finally:self.withdraw(request)


DEFAULT_MANAGER = OwnershipManager()
