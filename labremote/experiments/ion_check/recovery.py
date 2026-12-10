"""Ion Check correction rounds and DAC state held for one complete Ion Check run."""
from copy import deepcopy
import threading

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
        return DeviceAPI(worker,group=group)._submit(label,callback).wait()

    def prepare(self):
        for worker in self.workers.values():
            worker.reserve_ion_check(self.runner.group.owner);self.reserved.append(worker)
        if self.workers:
            self.thread=threading.Thread(target=self._keepalive,name='IonCheck-DAC-lease',daemon=True)
            self.thread.start()
        for ch,worker in self.workers.items():
            self.runner.check()
            with self.locks[ch]:
                def acquire(w):
                    status=w.synchronize()
                    cfg=DeviceConfig.from_dict(status['configuration'],ch)
                    VoltageSequence.from_dict(self.settings[ch]['sequence'],cfg)
                    if status.get('shared_control_version',0)<1:
                        raise ValueError('DAC shared control 지원 서버가 필요합니다.')
                    token=w.raw_device.acquire_control(w.configuration_id)
                    w.control_token=token;self.leases[ch]=token
                    # Capture after acquisition so another client cannot change this state.
                    status=w.synchronize()
                    state=VoltageSet.from_values(cfg,status['last_sent'])
                    self.snapshots[ch]=deepcopy(state.by_id)
                    return status
                self._independent(worker,'ION_DAC_PREPARE',acquire)
        self.check()

    def _keepalive(self):
        while not self.stop.wait(2):
            for ch,worker in self.workers.items():
                # Running sequences renew their own lease; keep renewing the other DAC.
                if not self.locks[ch].acquire(blocking=False):continue
                try:
                    token=self.leases.get(ch)
                    if token is not None:
                        self._independent(worker,'ION_DAC_RENEW',lambda w,t=token:w.raw_device.renew_control(t))
                except Exception as exc:
                    self.error=exc;self.runner.group.stop.set();return
                finally:self.locks[ch].release()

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
                result=self.runner.call(device_api(self.workers[ch],group=self.runner.group).run_sequence(
                    entry['sequence'],sequence_options=entry['sequence_options']))
                event.update(status='completed',result=result)
            except Exception as exc:
                event.update(status='failed',error=str(exc));raise
            finally:self.runner.publish(dac_event=deepcopy(event))

    def _restore(self,ch):
        self.runner.publish(phase='restoring',dac_event=dict(round=None,chamber=ch,status='restoring'))
        try:
            def restore(w):
                w.synchronize()
                state=VoltageSet.from_values(w.config,self.snapshots[ch])
                # One full Apply using this DAC's selected LDAC mode; no reverse sequence.
                entry=self.settings[ch];options=SequenceOptions.from_dict(entry['sequence_options'])
                return w._apply(state,entry['sequence'].get('use_ldac',True),ManualTiming(0,options.pre_ldac_ms,0))
            self._independent(self.workers[ch],'ION_DAC_RESTORE',restore)
            self.restoration[ch]=dict(status='completed')
        except Exception as exc:self.restoration[ch]=dict(status='failed',error=str(exc))
        self.runner.publish(dac_event=dict(round=None,chamber=ch,status='restored' if self.restoration[ch]['status']=='completed' else 'restore_failed'))

    def finish(self,success):
        self.stop.set()
        if self.thread is not None:self.thread.join()
        success=success and self.error is None and not self.runner.handle.cancelled()
        try:
            if not success:
                for ch in self.touched:self._restore(ch)
            for ch,token in tuple(self.leases.items()):
                worker=self.workers[ch]
                try:
                    self._independent(worker,'ION_DAC_RELEASE',lambda w,t=token:w.raw_device.release_control(t))
                except Exception as exc:
                    self.release_errors[ch]=str(exc)
                    # A failed finalization also attempts restoration while still reserved.
                    if success:
                        for target in self.touched:
                            if target not in self.restoration:self._restore(target)
                        success=False
                finally:worker.control_token=None
        finally:
            for worker in self.reserved:worker.release_ion_check(self.runner.group.owner)
        return self.report()

    def report(self):
        return dict(enabled=self.settings['enabled'],initial_voltages=deepcopy(self.snapshots),
                    events=deepcopy(self.events),restoration=deepcopy(self.restoration),
                    release_errors=dict(self.release_errors),lease_error=str(self.error) if self.error else None,
                    cleanup_status='failed' if self.release_errors or any(v['status']=='failed' for v in self.restoration.values()) else 'completed')
