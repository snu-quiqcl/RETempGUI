"""Rabi/SPAM streaming and shared Rabi/SPAM/Ramsey FIFO preflight."""
import time
from copy import deepcopy
from labremote.runtime.errors import OperationCancelled, AcquisitionTimeout

ROW_BUDGET_MS = 3.5
# The 1,024-row FIFO can hold a whole small execution without concurrent reads.
BUFFERED_ROW_LIMIT = 1000


def preflight(kind, c):
    if kind not in ('rabi','spam','ramsey'):return
    points=(c['N_qubit_control'] if kind=='rabi' else
            c['max_precession_count'] if kind=='ramsey' else 2*c['N_repeat'])
    rows=points*c['N_average']
    cooling_ms=c['T_cool']*c['T_cool_repeat']*1e-5
    # Both PMTs fit in one 64-bit row. No extra metadata rows are emitted.
    # Ramsey holds the counter enabled across detection repeats, then emits one row.
    detection_ticks=c['T_det']*(c['T_det_repeat'] if kind=='ramsey' else 1)
    available_ticks=c['T_cool']*c['T_cool_repeat']+detection_ticks
    if rows>BUFFERED_ROW_LIMIT and available_ticks < round(ROW_BUDGET_MS*100000):
        raise ValueError(f'{kind.upper()}: {rows:,} FIFO rows per sequencer execution. '
            f'Above {BUFFERED_ROW_LIMIT:,} rows, cooling + detection must be >= {ROW_BUDGET_MS:g} ms/row; '
            f'configured {available_ticks*1e-5:g} ms/shot. Increase cooling or detection time, including applicable repeats.')
    # Small requests bypass only the speed check. Preserve the Rabi/SPAM timeout
    # check here; Ramsey's full-scan nominal timeout check remains in pulse_model.
    if kind in ('rabi','spam') and c['timeout_s'] <= rows*cooling_ms/1000:
        raise ValueError(f'{kind.upper()}: Timeout / entire run is shorter than the minimum acquisition duration; update the saved total timeout.')


class Decoder:
    def __init__(self,kind,c,on_rows,on_record):
        self.kind,self.c,self.on_rows,self.on_record=kind,c,on_rows,on_record
        self.dual=c.get('detector_count',1)==2
        self.total=c['N_average']*(c['N_qubit_control'] if kind=='rabi' else 2*c['N_repeat'])
        self.received=0;self.records={}

    def accept(self,rows):
        changed=set();groups={}
        def flush():
            for (batch,condition),part in groups.items():self.on_rows(batch,condition,part,True)
            for index in sorted(changed):self.on_record(deepcopy(self.records[index]))
        for offset,row in enumerate(rows):
            pos=self.received;index,shot=divmod(pos,self.c['N_average'])
            batch,condition=divmod(index,2) if self.kind=='spam' else (index,0)
            valid=isinstance(row,(list,tuple)) and len(row)==4 and all(type(v) is int and 0<=v<=65535 for v in row) and pos<self.total
            if valid:
                if self.kind=='rabi':valid=(row[0]==index and row[3]==13) if self.dual else (row[0]==shot and row[1]==index and row[3]==12)
                else:valid=row[0]==batch and row[3]==(18 if self.dual else 14)+condition and (self.dual or row[1]==shot)
            # Archive the actual wire format; failed rows must remain diagnosable.
            if not valid:
                flush()
                self.on_rows(batch,condition,rows[offset:],False)
                raise RuntimeError('Unexpected continuous FIFO point/condition/shot/tag')
            record=self.records.setdefault(index,dict(index=index,counts={'PMT':[],'PMT2':[]} if self.dual else [],complete=False))
            if self.kind=='spam':record.update(batch=batch,condition=condition,attempts=self.c['N_average'])
            if self.dual:
                record['counts']['PMT'].append(row[1]);record['counts']['PMT2'].append(row[2])
            else:record['counts'].append(row[2])
            record['complete']=shot+1==self.c['N_average']
            record['received_rows']=shot+1
            if self.kind=='spam':record['successes']=shot+1
            self.received+=1;changed.add(index)
            groups.setdefault((batch,condition),[]).append(list(row))
        flush()


def run(controller,kind,c,cancelled,on_rows,on_record):
    from labremote.experiments.characterization.rabi.model import hardware
    from labremote.experiments.characterization.rabi.acquisition import cleanup
    from importlib import import_module
    preflight(kind,c)
    decoder=Decoder(kind,c,on_rows,on_record)
    deadline=time.monotonic()+c['timeout_s']
    controller._idle();device=controller.device
    def check():
        if cancelled.is_set():raise OperationCancelled(kind+' cancelled')
        if time.monotonic()>deadline:raise AcquisitionTimeout(kind+' entire run timeout')
    def length():
        n=device.fifo_data_length()
        if type(n) is not int or not 0<=n<=1024:raise RuntimeError('Invalid FPGA FIFO length')
        return n
    def drain(cancellable=True):
        n=length()
        while n:
            if cancellable:check()
            size=min(n,500);rows=device.read_fifo_data(size)
            if not isinstance(rows,list) or len(rows)!=size:raise RuntimeError('Malformed FPGA FIFO response')
            decoder.accept(rows);n-=size
    started=False
    try:
        check();cleanup(controller,c['roles']);check()
        stale=length()
        while stale:
            check();size=min(stale,500);device.read_fifo_data(size);stale-=size
        builder=import_module('labremote.experiments.characterization.'+kind+'.sequence').build_sweep_program
        builder(c,hardware(c['roles'])).program(show=False,target=device)
        check();device.auto_mode();device.start_sequencer();started=True
        while True:
            check();status=device.sequencer_running_status()
            if status not in ('running','stopped'):raise RuntimeError('Invalid sequencer status')
            drain()
            if status=='stopped':break
            time.sleep(.001)
        if decoder.received!=decoder.total:raise RuntimeError(f'Missing {kind} FIFO rows: {decoder.received}/{decoder.total}')
    except BaseException as original:
        try:
            cleanup(controller,c['roles'])
            # Cleanup emits no data and does not flush FIFO. Preserve final partial shots.
            if started:drain(False)
        except Exception as exc:
            raise ConnectionError(f'{kind} cleanup/readout unconfirmed: {exc}; original: {original}') from exc
        raise
    else:
        try:cleanup(controller,c['roles'])
        except Exception as exc:raise ConnectionError(f'{kind} FPGA cleanup failed: {exc}') from exc
