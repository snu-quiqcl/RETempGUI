"""Exclusive FPGA Decay acquisition at each settled motor raster position."""
import csv
import json
import math
import os
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
import numpy as np
from labremote.api.devices import DeviceAPI, device_api
from labremote.devices.fpga.mapping import bound_methods, write_snapshot
from labremote.runtime.errors import OperationCancelled
from labremote.runtime.workflow_runner import WorkflowTask, _TASK_LOCK, motor_identity
from labremote.runtime.json_storage import save_json
from labremote.experiments.decay_scan import model


@bound_methods('decay')
class DecayScanRunner(WorkflowTask):
    def __init__(self,worker,number):
        super().__init__(worker,'DECAY_SCAN')
        self.number=number;self.exclusive_fpga=True

    def start(self,x_motor,y_motor,settings,parent=None,*,z_motor=None):
        from labremote.runtime.characterization_guard import join_completed
        c=model.validate(settings,self.number)
        motors=[x_motor,y_motor]+([z_motor] if z_motor is not None else [])
        if c['z_enabled']!=(z_motor is not None):raise ValueError('Select Z motor for a Z scan')
        if any(m.worker.family!='motors' for m in motors):raise ValueError('Select motor APIs')
        if len({motor_identity(m.worker) for m in motors})!=len(motors):raise ValueError('Select distinct motors')
        if [m.worker.name for m in motors]!=model.role(self.number)['axes'][:len(motors)]:
            raise ValueError('Motor names do not match this Decay Scan tab')
        join_completed((self.worker,*(m.worker for m in motors)))
        with _TASK_LOCK:
            if any(t.running() for m in motors for t in tuple(m.worker._background_tasks)):
                raise RuntimeError('A motor belongs to another running task')
            return self.launch(lambda:self.run_scan(c,tuple(m.worker for m in motors)),
                               (self.worker,*(m.worker for m in motors)),c,parent)

    @staticmethod
    def position(state):
        if state.get('online') is False:raise RuntimeError('Open the motor before scanning')
        if state.get('status') not in ('standby','completed'):raise RuntimeError('Motor is not standby')
        value=state.get('position')
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
            raise RuntimeError('Motor position unavailable')
        return value

    def acquire(self,c,on_rows,on_chunk,on_batch):
        from labremote.experiments.decay.acquisition import run
        from labremote.devices.fpga.adapter import Cancellation
        return self.call(DeviceAPI(self.worker,group=self.group)._submit('DECAY_SCAN_ACQUIRE',
            lambda w:run(w.raw_device.controller,c,Cancellation(),on_rows,on_chunk,on_batch)))

    def run_scan(self,c,motor_workers):
        from labremote.configuration.device_config import load_device_config
        from labremote.runtime.storage_paths import compact_run_folder
        from labremote.runtime.queue_archive import active as queue_active
        coordinates=model.axes(c);axes='xyz' if c['z_enabled'] else 'xy'
        apis={a:device_api(w,group=self.group) for a,w in zip(axes,motor_workers)}
        scales={a:c[a+'_um_per_unit'] for a in axes}
        # Check all targets and all device states before the first movement.
        origin={}
        for a,w in zip(axes,motor_workers):
            limits=load_device_config('motors',w.name)['limits']
            targets=coordinates[a]/scales[a]
            if targets.min()<limits['min_position'] or targets.max()>limits['max_position']:
                raise ValueError(a.upper()+' scan is outside motor travel limits')
            origin[a]=self.position(self.call(apis[a].status()))
        d=c['decay'];xs=coordinates['x'];ys=coordinates['y'];zs=coordinates.get('z',np.array([0.]))
        channels=2 if d['mode'].endswith('dual') else 1
        shape=(len(zs),len(ys),len(xs))
        histogram=np.zeros((*shape,channels,d['MAX_TIME_DIFFERENCE']),dtype=np.int64)
        complete=np.zeros(shape,dtype=bool);trials=np.zeros(shape,dtype=np.int64)
        folder=compact_run_folder(model.directory(self.number,c['directory'])/
            (datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_'+uuid4().hex[:6]))
        folder.mkdir(parents=True,exist_ok=queue_active());write_snapshot(folder)
        started=time.monotonic()
        report=dict(schema_version=1,experiment='decay_scan',status='running',configuration=c,
                    folder=str(folder),started_at=datetime.now().astimezone().isoformat(),finished_at=None,
                    points_completed=0,total_points=int(complete.size),initial_position_native=origin,
                    motors=dict(zip(axes,(w.name for w in motor_workers))),stop_errors=[],error='',
                    stopwatch_bin_ns=1.25,coordinate_mode='absolute',scan_order='Z / Y / X ascending with flyback',
                    normalization_basis='programmed trials; no observed valid SYNC count',
                    partial_note='Incomplete points retain received complete batches but are masked in the heatmap.')
        save_json(folder/'configuration.json',c)
        error=None
        def checkpoint():
            report['points_completed']=int(complete.sum());report['elapsed_s']=time.monotonic()-started
            save_json(folder/'results.json',report)
        checkpoint()
        self.publish(phase='STARTING',scan=self.number,folder=str(folder),configuration=c,
                     xs=xs.tolist(),ys=ys.tolist(),zs=zs.tolist() if c['z_enabled'] else [],points=0,total=int(complete.size),point=None)
        try:
            with (folder/'points.csv').open('w',newline='',encoding='utf-8-sig') as points_file, \
                 (folder/'batches.jsonl').open('w',encoding='utf-8') as batches_file, \
                 (folder/'raw_fifo.csv').open('w',newline='',encoding='utf-8') as raw_file:
                points=csv.writer(points_file);raw=csv.writer(raw_file)
                points.writerow(['timestamp','iz','iy','ix','x_um','y_um','z_um','x_actual_native','y_actual_native','z_actual_native','programmed_trials','decay_pmt1','decay_pmt2','decay_total'])
                raw.writerow(['iz','iy','ix','batch','row_index','fifo_0','fifo_1','fifo_2','tag','valid','raw_record'])
                for iz,z in enumerate(zs):
                    self.check();actual={}
                    if 'z' in apis:
                        self.publish(phase='MOVING Z',iz=iz,point=None)
                        actual['z']=self.position(self.call(apis['z'].move(float(z/scales['z']),tolerance=min(.001,c['z_step_um']/scales['z']*.25))))
                    for iy,y in enumerate(ys):
                        self.check();self.publish(phase='MOVING Y',point=None)
                        actual['y']=self.position(self.call(apis['y'].move(float(y/scales['y']),tolerance=min(.001,c['y_step_um']/scales['y']*.25))))
                        for ix,x in enumerate(xs):
                            index=(iz,iy,ix);self.check();self.publish(phase='MOVING X',point=None)
                            actual['x']=self.position(self.call(apis['x'].move(float(x/scales['x']),tolerance=min(.001,c['x_step_um']/scales['x']*.25))))
                            self.wait(c['settle_ms']/1000)
                            row_indices={};batch_count=0
                            def rows(batch,chunk,values,valid):
                                values=values if isinstance(values,list) else [values]
                                for value in values:
                                    row=row_indices.get(batch,0);row_indices[batch]=row+1
                                    shaped=isinstance(value,(list,tuple)) and len(value)==4
                                    raw.writerow([*index,batch,row,*(value if shaped else ['']*4),int(valid),'' if shaped else repr(value)])
                                raw_file.flush()
                            def received(chunk):
                                nonlocal batch_count
                                histogram[index]+=np.asarray(chunk['histograms'],dtype=np.int64)
                                trials[index]+=chunk['trials'];batch_count+=1
                                record=dict(iz=iz,iy=iy,ix=ix,event='histogram',**chunk)
                                batches_file.write(json.dumps(record)+'\n');batches_file.flush();os.fsync(batches_file.fileno())
                                self.publish(phase=f'MEASURING · batch {batch_count}/{d["outer_loop"]}',point=None)
                            def batch(event):
                                batches_file.write(json.dumps(dict(iz=iz,iy=iy,ix=ix,**event))+'\n');batches_file.flush()
                            self.publish(phase='MEASURING',current=[iz,iy,ix],point=None)
                            self.acquire(d,rows,received,batch)
                            if batch_count!=d['outer_loop']:raise RuntimeError('Incomplete Decay point')
                            complete[index]=True
                            sums=histogram[index][:,d['DECAY_THRESHOLD']:].sum(axis=1).tolist()
                            points.writerow([datetime.now().astimezone().isoformat(),*index,float(x),float(y),float(z) if c['z_enabled'] else '',
                                actual['x'],actual['y'],actual.get('z',''),int(trials[index]),sums[0],sums[1] if channels==2 else '',sum(sums)])
                            points_file.flush();checkpoint()
                            self.publish(phase='POINT',points=int(complete.sum()),point=dict(index=list(index),histogram=histogram[index].tolist(),trials=int(trials[index])))
        except Exception as exc:
            error=exc;self.group.stop.set()
            from labremote.runtime.jobs import WorkflowGroup
            cleanup=WorkflowGroup();cleanup.owner=self.group.owner;cleanup.owns_execution=False
            self.cleanup_group=cleanup
            for w in motor_workers:
                try:device_api(w,group=cleanup).stop().wait()
                except Exception as stop_error:report['stop_errors'].append(w.name+': '+str(stop_error))
        finally:
            if error is None and self.handle.cancelled():error=OperationCancelled('Decay Scan cancelled')
            report.update(status='cancelled' if isinstance(error,OperationCancelled) else 'failed' if error else 'completed',
                          error=str(error) if error else '',finished_at=datetime.now().astimezone().isoformat())
            try:
                temporary=folder/'histograms.tmp.npz'
                np.savez_compressed(temporary,x_um=xs,y_um=ys,z_um=zs,histograms=histogram,complete=complete,programmed_trials=trials)
                os.replace(temporary,folder/'histograms.npz')
                if not queue_active():self.save_plot(folder,xs,ys,zs,histogram,complete,d,c['z_enabled'])
            except Exception as exc:
                report['save_error']=str(exc)
                if error is None:error=exc;report.update(status='failed',error=str(exc))
            if error is None and self.handle.cancelled():
                error=OperationCancelled('Decay Scan cancelled during finalization')
                report.update(status='cancelled',error=str(error))
            checkpoint();self.publish(phase=report['status'],result=report,point=None)
        if error is not None:raise error
        return report

    @staticmethod
    def save_plot(folder,xs,ys,zs,histogram,complete,d,z_enabled):
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        values=model.counts(histogram,d['DECAY_THRESHOLD'],'sum',complete)
        for iz,plane in enumerate(values):
            fig=Figure(figsize=(7,6));FigureCanvasAgg(fig);ax=fig.add_subplot(111)
            dx=(xs[1]-xs[0])/2;dy=(ys[1]-ys[0])/2
            image=ax.imshow(np.ma.masked_invalid(plane),origin='lower',aspect='equal',extent=[xs[0]-dx,xs[-1]+dx,ys[0]-dy,ys[-1]+dy])
            ax.set(xlabel='X position (µm)',ylabel='Y position (µm)',title=f'Decay ≥ {d["DECAY_THRESHOLD"]*1.25:g} ns'+(f' · Z {zs[iz]:g} µm' if z_enabled else ''))
            fig.colorbar(image,ax=ax,label='Decay counts (PMT sum)');fig.tight_layout()
            fig.savefig(folder/(f'heatmap_z_{iz:04d}.png' if z_enabled else 'heatmap.png'),dpi=140)
