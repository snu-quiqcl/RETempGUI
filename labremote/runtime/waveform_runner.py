"""Repeating acquisitions submit individual requests to the device FIFO."""
import math
from labremote.runtime.workflow_runner import WorkflowTask


class WaveformRunner(WorkflowTask):
    def __init__(self,worker,method='read_waveforms'):
        super().__init__(worker,'WAVEFORM' if method=='read_waveforms' else 'TELEMETRY_LOOP')
        self.method=method
        self.suspended=False

    def start(self,channels,interval_s,parent=None):
        if self.worker.waveform_runner.suspended:
            raise ConnectionError('Connect the device before starting waveform capture')
        if isinstance(interval_s,bool) or not isinstance(interval_s,(int,float)) or not math.isfinite(interval_s) or interval_s<0:
            raise ValueError('Waveform interval must be a finite nonnegative number')
        channels=(channels,) if isinstance(channels,str) else tuple(channels)
        handle=self.launch(self._repeat,(self.worker,),dict(channels=channels,interval_s=interval_s),parent)
        handle.subscribe(lambda h:self.worker.waveform_changed.emit(h))
        return handle

    def suspend(self):
        self.suspended=True
        if self._execution_instance:self.cancel()
        else:
            for run in tuple(self._executions):run.cancel()

    def _repeat(self):
        from labremote.api.devices import device_api
        self.group.waveform_run_id=self.handle.request_id
        api=device_api(self.worker,group=self.group)
        while True:
            self.check()
            self.call(getattr(api,self.method)(self.settings['channels']))
            self.wait(self.settings['interval_s'])
