"""Remote DAC lease lifetime equals one local FIFO operation."""
from contextlib import contextmanager


@contextmanager
def control_session(worker):
    if worker.control_token is not None:
        yield
        return
    status = worker.synchronize()
    if status.get('shared_control_version', 0) < 1:
        raise ValueError('DAC shared control API required')
    token = worker.raw_device.acquire_control(worker.configuration_id)
    worker.control_token = token
    try:
        yield
    finally:
        worker.control_token = None
        try:
            worker.raw_device.release_control(token)
        except Exception as exc:
            worker.connection_error = True
            raise ConnectionError('DAC control release unconfirmed; reconnect before further requests: '+str(exc)) from exc
