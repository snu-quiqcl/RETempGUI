"""Shared operation lifecycle runner. Invoked only on the owning worker thread."""
from labremote.runtime.jobs import CURRENT_JOB
from labremote.runtime.ownership import DEFAULT_MANAGER, CURRENT_OWNER
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.parameters import DeviceProxy

class OperationRunner:
    @staticmethod
    def submit(worker, handle):
        if handle.group is not None: handle.group.add(handle)
        return worker.enqueue(handle)

    @staticmethod
    def execute(worker, handle):
        self = worker
        from labremote.configuration.device_config import operation_config
        error = None
        result = None
        session = None
        record = None
        token = CURRENT_JOB.set(handle)
        runner_token = None
        record_token = None
        self.busy_changed.emit(True)
        ramp = handle.action in ('OUTPUT', 'SET_POWER')
        if ramp: self.ramp_active.emit(True)
        try:
            handle.check_cancelled()
            if getattr(handle, 'automatic_monitor', False):
                from .auto_monitor import AUTO_MONITOR
                if not AUTO_MONITOR.permitted(self): return
            if handle.action not in ('CONNECT', 'DISCONNECT') and (self.connection_error or self.ps is None):
                raise ConnectionError('Device connection unavailable; connect explicitly')
            with operation_config():
                if not handle.action.startswith('MONITOR'):
                    from labremote.runtime.recording import RunRecord, CURRENT_RECORD, log_value
                    from labremote.configuration.device_config import load_device_config
                    record = RunRecord(handle.action, {'request_id':handle.request_id, 'device':str(self._execution_device), 'config':load_device_config(self.family, self.name or ''), 'parameters':log_value(handle.arguments)})
                    record_token = CURRENT_RECORD.set((record, lambda message: self.failure.emit('LOG', message)))
                identity = getattr(handle,'operation_device',None) or self._execution_device or ('unconnected', id(self))
                session = DEFAULT_MANAGER.acquire({identity},request=getattr(handle,'device_ticket',None),check_cancelled=handle.check_cancelled)
                session.worker = worker
                runner_token = CURRENT_OWNER.set(session)
                if handle.action not in ('CONNECT','DISCONNECT'):DEFAULT_MANAGER.check_available(identity)
                import time
                handle.started_at=time.monotonic()
                handle.status='running';handle.notify();self.handle_changed.emit(handle)
                if self.raw_device is not None:
                    self.ps = DeviceProxy(self.raw_device, self._execution_device, self.family)
                with self.operation_scope(handle):
                    result = handle.callback(self)
                handle.check_cancelled()
                self._timed_out = False
                if handle.action == 'CONNECT':
                    if self._execution_device:DEFAULT_MANAGER.recovered(self._execution_device)
                    from .auto_monitor import AUTO_MONITOR
                    AUTO_MONITOR.reconnected(self)
        except Exception as exc:
            if self.family=='fpga':
                import serial
                cause=exc;seen=set()
                while cause is not None and id(cause) not in seen:
                    seen.add(id(cause))
                    if isinstance(cause,serial.SerialException):
                        original=exc
                        exc=ConnectionError('USB/serial fault; sequencer STOP and output cleanup unconfirmed: '+str(original))
                        exc.__cause__=original
                        break
                    cause=cause.__cause__ or cause.__context__
            if getattr(handle,'critical_cleanup',False) and not isinstance(exc,(ConnectionError,OperationCancelled)):
                original=exc
                exc=ConnectionError('Restoration unconfirmed: '+str(original))
                exc.__cause__=original
            error = exc
            if handle.group is not None: handle.group.stop.set()
            timeout = isinstance(exc, TimeoutError) or 'Server did not reply before timeout' in str(exc)
            if timeout:
                from .auto_monitor import AUTO_MONITOR
                AUTO_MONITOR.timed_out(self)
                handle.auto_monitor_timeout_latched = True
                # The client already rebuilt the socket, without retrying the request.
                if self._execution_device:DEFAULT_MANAGER.fail(self._execution_device,exc)
                self.connection_error = True
                self._disconnect()
                self.disconnected.emit('Transport timeout: device state unconfirmed; reconnect explicitly')
                self._timed_out = True
            elif isinstance(exc, ConnectionError):
                if self._execution_device:DEFAULT_MANAGER.fail(self._execution_device,exc)
                self.connection_error = True
                self._disconnect()
                self.disconnected.emit(str(exc))
            if handle.action == 'CONNECT': self.connection_error = True
        finally:
            ticket=getattr(handle,'device_ticket',None)
            if ticket is not None:DEFAULT_MANAGER.withdraw(ticket)
            if runner_token is not None: CURRENT_OWNER.reset(runner_token)
            CURRENT_JOB.reset(token)
            if record_token is not None: CURRENT_RECORD.reset(record_token)
            if record is not None:
                try: record.finish(error=error)
                except Exception as logging_error:
                    self.failure.emit('LOG', str(logging_error))
            previous_error = error
            def finalized(final_error):
                if final_error is not None and handle.group is not None: handle.group.stop.set()
                if session: session.release()
                if record is not None and final_error is not previous_error:
                    try: record.finish(error=final_error)
                    except Exception as logging_error: self.failure.emit('LOG', str(logging_error))
            # Retire deduplication before completion observers can schedule another scan.
            # Do not discard it later in the worker loop: a new request may own the same key.
            with self._lock:
                self._monitor_pending.discard(handle.monitor_key)
            error = handle.finish(error, before_publish=finalized, result=result)
            self.handle_changed.emit(handle)
            if error:
                self.failure.emit(handle.action, f'{type(error).__name__}: {error}\nAcquire affected values to confirm. Request: {handle.request_id}')
            else: self.completed.emit(handle.action)
            if ramp: self.ramp_active.emit(False)
            self.busy_changed.emit(False)

