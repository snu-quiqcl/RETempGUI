"""Ion Check correction rounds and initial DAC snapshots; each correction uses a separate device request."""
from copy import deepcopy
import threading
import time

from labremote.api.devices import DeviceAPI, device_api
from labremote.runtime.jobs import WorkflowGroup
from labremote.configuration.dac import DeviceConfig
from labremote.devices.dac.model import VoltageSet
from labremote.devices.dac.sequence import VoltageSequence
from labremote.operation.dac.timing import ManualTiming,SequenceOptions

TARGETS={'swap_ea':('EA',),'swap_ec':('EC',),'swap_ea_then_ec':('EA','EC')}


def resolve(swap,workers):
    if not swap['enabled']:return {}
    selected={}
    for chamber in ('EA','EC'):
        name=swap[chamber]['device']
        matches=[w for (family,key),w in (workers or {}).items()
                 if family=='dac' and key.casefold()==name.casefold()]
        if len(matches)!=1:raise ValueError(f'{chamber}: DAC {name!r} 연결을 확인하세요.')
        selected[chamber]=matches[0]
    if selected['EA'] is selected['EC']:raise ValueError('EA와 EC는 서로 다른 DAC가 필요합니다.')
    return selected


def run_rounds(measure,swap,wait,check,*,rounds,enabled):
    """Initial measurement + at most N (EA, EC, remeasurement) rounds."""
    check();decision=measure(0,())
    for number in range(1,rounds+1):
        if decision in ('normal','unconfigured'):break
        check();targets=TARGETS.get(decision,()) if enabled else ()
        for chamber in targets:
            check();swap(chamber,number)
        wait();check();decision=measure(number,targets)
    return decision


class Recovery:
    def __init__(self,runner,settings,workers):
        self.runner=runner;self.settings=settings;self.workers=workers
        self.reserved=[];self.leases={};self.snapshots={};self.touched=[];self.events=[]
        self.restoration={};self.release_errors={};self.error=None
        self.locks={ch:threading.RLock() for ch in workers}
        self.stop=threading.Event();self.thread=None

    def _independent(self,worker,label,callback):
        # A cancelled measurement must not cancel voltage restoration or lease release.
        group=WorkflowGroup();group.owner=self.runner.group.owner;group.owns_execution=False
        group.critical_cleanup=True
        return DeviceAPI(worker,group=group)._submit(label,callback).wait()

    def prepare(self):
        for ch,worker in self.workers.items():
            self.runner.check()
            def snapshot(w, chamber=ch):
                status=w.synchronize()
                cfg=DeviceConfig.from_dict(status['configuration'],chamber)
                VoltageSequence.from_dict(self.settings[chamber]['sequence'],cfg)
                self.snapshots[chamber]=deepcopy(VoltageSet.from_values(cfg,status['last_sent']).by_id)
            self.runner.call(DeviceAPI(worker,group=self.runner.group)._submit('ION_DAC_PREPARE',snapshot))
        self.check()

    def check(self):
        if self.error is not None:raise RuntimeError('DAC control lease failed: '+str(self.error)) from self.error
        self.runner.check()

    def swap(self,ch,number):
        self.check()
        event=dict(round=number,chamber=ch,device=self.workers[ch].name,status='running')
        self.events.append(event)
        self.runner.publish(phase='swapping',dac_event=deepcopy(event))
        with self.locks[ch]:
            if ch not in self.touched:self.touched.append(ch)  # Includes partially sent sequences.
            try:
                entry=self.settings[ch]
                def execute(w):
                    try:
                        return w.run_remote('sequence',dict(sequence=entry['sequence'],sequence_options=entry['sequence_options']))
                    except BaseException:
                        # Restore before this DAC operation releases its place in the FIFO.
                        try:
                            self._restore_in_worker(w,ch)
                            self.restoration[ch]=dict(status='completed')
                        except Exception as restore_error:
                            self.restoration[ch]=dict(status='failed',error=str(restore_error))
                            raise ConnectionError('Ion Check DAC restoration failed: '+str(restore_error)) from restore_error
                        raise
                self.restoration.pop(ch,None)
                result=self.runner.call(DeviceAPI(self.workers[ch],group=self.runner.group)._submit('ION_DAC_SWAP',execute))
                event.update(status='completed',result=result)
            except Exception as exc:
                event.update(status='failed',error=str(exc));raise
            finally:self.runner.publish(dac_event=deepcopy(event))

    def _restore(self,ch):
        self.runner.publish(phase='restoring',dac_event=dict(round=None,chamber=ch,status='restoring'))
        try:
            self._independent(self.workers[ch],'ION_DAC_RESTORE',lambda w:self._restore_in_worker(w,ch))
            self.restoration[ch]=dict(status='completed')
        except Exception as exc:self.restoration[ch]=dict(status='failed',error=str(exc))
        self.runner.publish(dac_event=dict(round=None,chamber=ch,status='restored' if self.restoration[ch]['status']=='completed' else 'restore_failed'))

    def _restore_in_worker(self,w,ch):
        w.synchronize()
        state=VoltageSet.from_values(w.config,self.snapshots[ch])
        entry=self.settings[ch];options=SequenceOptions.from_dict(entry['sequence_options'])
        try:
            return w._apply(state,entry['sequence'].get('use_ldac',True),ManualTiming(0,options.pre_ldac_ms,0))
        except Exception as exc:
            raise ConnectionError('DAC initial voltage restoration unconfirmed: '+str(exc)) from exc

    def finish(self,success):
        success=success and self.error is None and not self.runner.handle.cancelled()
        if not success:
            for ch in self.touched:
                if ch not in self.restoration:self._restore(ch)
        return self.report()

    def report(self):
        return dict(enabled=self.settings['enabled'],initial_voltages=deepcopy(self.snapshots),
                    events=deepcopy(self.events),restoration=deepcopy(self.restoration),
                    release_errors=dict(self.release_errors),lease_error=str(self.error) if self.error else None,
                    cleanup_status='failed' if self.release_errors or any(v['status']=='failed' for v in self.restoration.values()) else 'completed')
