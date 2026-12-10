from labremote.runtime.device_worker import DeviceWorker
from labremote.runtime.io import acquire


class AFG2105Worker(DeviceWorker):
    family = 'afg2105'
    _scan_owner = None

    def reserve_scan(self, owner):
        if self.ps is None or self.connection_error or self._closing:
            raise ConnectionError('Connect AFG2105 first')

    def release_scan(self, owner):
        pass

    def make_monitor(self):
        from .monitor import AFG2105Monitor
        return AFG2105Monitor(self)

    def identify(self):
        identity = acquire(self.ps.IDN)
        if not isinstance(identity, dict) or str(identity.get('model','')).upper() != 'AFG-2105':
            raise ConnectionError('Expected AFG-2105: '+str(identity))
        if str(getattr(self.raw_device.amplitude,'unit','')).lower() != 'vpp':
            raise ConnectionError('AFG driver 0.4.0+ required: amplitude RPC unit must be Vpp; update server and reconnect')
        return {'idn': identity, 'family': self.family}
