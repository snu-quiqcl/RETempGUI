"""Frozen, portable Queue entries for built-in experiment views."""
from copy import deepcopy
import hashlib
from uuid import uuid4


def source_job(source,filename,name,parameters,profile):
    from .workflow_loader import validate_workflow
    validate_workflow(source,filename)
    job=dict(id=uuid4().hex,name=name,filename=filename,source=source,
                sha256=hashlib.sha256(source.encode()).hexdigest(),repeat=1,on_failure='stop',
                parameters=deepcopy(parameters))
    if profile is not None:job.update(fpga_id=profile.device_id,fpga_profiles={profile.device_id:profile.document()})
    return job


def make_job(view,worker,title):
    from labremote.ui.workflow_tab import WorkflowTab
    if isinstance(view,WorkflowTab):
        if view.re_experiment():return view.current_job()
        return source_job(view.source.toPlainText(),view.filename or 'workflow.py',title,{},worker.profile)
    # Composite pages share one FPGA selection but freeze the active sub-page.
    if type(view).__name__ in ('MicromotionTab','EtcTab'):view=view.currentWidget()
    kind=type(view).__name__
    if kind=='QWPAlignTab':title=f'QWP {view.chamber} {title}'
    parameters=dict(fpga=worker.name,kind=kind)
    if kind in ('MotorScanTab','DecayScanTab'):
        x,y,c,z=view.request()
        parameters.update(settings=c,x=x.worker.name,y=y.worker.name,z=z.worker.name if z else None)
    elif kind=='PhaseHoldTab':
        parameters.update(settings=dict(phase_angle_deg=view.angle.value(),phase_outputs=view.names(),calibration=view.calibration.active()))
    else:
        parameters['settings']=view.value()
        for key in ('chamber','mode','kind'):
            value=getattr(view,key,None)
            if isinstance(value,str):parameters['experiment_'+key]=value
        if kind in ('MicromotionPage','TwoRFCompensationPage'):
            parameters['mode']=view.experiment_mode
            dac=view._dac_workers.get(view.dac.currentData())
            parameters['dac']=dac.name if dac else None
    source="def main(devices):\n    from labremote.runtime.experiment_jobs import execute\n    return execute(devices)\n"
    return source_job(source,'builtin_experiment.py',title+' · '+worker.profile.alias,parameters,worker.profile)


def execute(devices):
    p=devices.parameters;api=devices.fpga(p['fpga']);kind=p['kind'];c=p['settings']
    directory=devices.run_directory
    if kind=='FiberAlignTab':
        return api.run_fiber_align(p['experiment_chamber'],settings=c,directory=directory).wait()
    if kind=='QWPAlignTab':
        return api.run_qwp_align(p['experiment_chamber'],p['experiment_mode'],settings=c,directory=directory).wait()
    if kind=='TwoRFCompensationPage':
        from labremote.workflow.two_rf_compensation import main
        return main(devices)
    if kind=='SpamScanTab':
        return api.run_spam_scan(settings=c,workers=devices._workers,directory=directory).wait()
    if kind=='RabiScanTab':
        return api.run_rabi_scan(settings=c,workers=devices._workers,directory=directory).wait()
    if kind=='MotorScanTab':
        c=dict(c,directory=directory)
        return api.start_scan(devices.motor(p['x']),devices.motor(p['y']),c,z_motor=devices.motor(p['z']) if p.get('z') else None).wait()
    if kind=='DecayScanTab':
        c=dict(c,directory=directory or c['directory'])
        return api.run_decay_scan(devices.motor(p['x']),devices.motor(p['y']),c,z_motor=devices.motor(p['z']) if p.get('z') else None).wait()
    if kind=='SecularScanPage':
        name=c.get('afg_name')
        if not name:raise ValueError('Select an AFG2105 for the secular scan')
        return api.run_secular_scan(settings=c,afg=devices.afg2105(name).worker,directory=directory).wait()
    if kind=='MicromotionPage':
        return api.run_micromotion(settings=c,mode=p['mode'],dac=devices.dac(p['dac']) if p.get('dac') else None,directory=directory).wait()
    if kind=='PhaseShifterTab':return api.run_phase_shifter(settings=c,directory=directory).wait()
    if kind=='HalfPiRamseyTab':return api.run_phase_shifter(settings=c,directory=directory).wait()
    if kind=='PhaseRabiTab':return api.run_phase_rabi(settings=c,directory=directory).wait()
    if kind=='PhaseHoldTab':return api.hold_phase(**c).wait()
    methods={'G2Tab':'run_g2','HOMTab':'run_hom','EntanglementTab':'run_entanglement','EntanglementNoMirrorTab':'run_entanglement_no_mirror','IonCheckTab':'run_ion_check',
            'FluorescenceTab':'run_fluorescence','RabiTab':'run_rabi','DecayExperimentTab':'run_decay',
            'PulseExperimentTab':'run_'+p.get('experiment_kind','ramsey')}
    if kind not in methods:raise ValueError('Unsupported Queue experiment: '+str(kind))
    method=methods[kind]
    args=[]
    if kind in ('FluorescenceTab','RabiTab','PulseExperimentTab','DecayExperimentTab'):args.append(p['experiment_chamber'])
    if kind=='DecayExperimentTab':args.append(p['experiment_mode'])
    return getattr(api,method)(*args,settings=c,directory=directory).wait()
