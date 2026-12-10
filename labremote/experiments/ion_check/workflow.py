"""One execution path for standalone and saved Queue Ion Check entries."""
from copy import deepcopy
from labremote.experiments.ion_check import config

WORKFLOW_UI={'editor':'ion'}

def is_ion_job(job):
    from pathlib import Path
    from labremote.runtime.workflow_ui import editor_kind
    try:kind=editor_kind(job.get('source',''))
    except (SyntaxError,ValueError):kind=None
    return (job.get('parameters',{}).get('kind')=='IonCheckTab' or
            kind=='ion' or
            'run_ion_check' in job.get('source','') or
            Path(job.get('filename','')).name in ('ion_checks.py','queue_ion_check.py','ion_check_workflow.py','ion_check.py'))


def parameters(value):
    p=deepcopy(value)
    if 'settings' not in p:
        c=config.defaults()
        for key in c:
            if key in p and key!='schema_version':c[key]=deepcopy(p[key])
        if 'max_attempts' in p:
            n=p['max_attempts']
            if type(n) is not int or not 1<=n<=10000:raise ValueError('max_attempts must be 1..10000')
            c['max_rechecks']=n-1
        p['settings']=c
    p['settings']=config.validate(p['settings'])
    p.setdefault('fpga','fpga_local')
    return p


def main(devices):
    p=parameters(devices.parameters)
    return devices.fpga(p['fpga']).run_ion_check(settings=p['settings'],mode='workflow',
        directory=devices.run_directory or p.get('directory')).wait()
