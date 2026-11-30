"""Validation and analysis shared by the Decay Scan UI, runner and Queue."""
from copy import deepcopy
import math
from pathlib import Path
import numpy as np
from labremote.configuration.roles import scan_roles
from labremote.configuration.paths import CONFIG_ROOT
from labremote.devices.fpga.mapping import settings_path
from labremote.experiments.decay import config as decay_config
from labremote.experiments.motor_scan.model import axis_points

ROLES = scan_roles()
MAX_HISTOGRAM_VALUES = 8_000_000
SCAN_FIELDS = tuple(a+'_'+s for a in 'xyz' for s in ('start_um','stop_um','step_um','um_per_unit'))


def role(number):
    if type(number) is not int or not 1 <= number <= 4:
        raise ValueError('Decay Scan number must be 1..4')
    return ROLES[number-1]


def chamber(number):
    return role(number)['axes'][0].split('_')[0]


def path(number):
    role(number)
    return settings_path(CONFIG_ROOT/'operations/decay_scan'/f'scan_{number}.json')


def directory(number, value=None):
    from labremote.data_paths import tab_data_directory, SCAN_FOLDERS
    role(number)
    return tab_data_directory(value, 'decay_scan', SCAN_FOLDERS[number-1])


def defaults(number, worker_name='fpga_local'):
    from labremote.configuration.device_config import load_device_config
    c=load_device_config('fpga',worker_name)['scan_defaults']
    return dict(schema_version=1, scan=number, **{key:c[key] for key in SCAN_FIELDS},
                settle_ms=c['settle_ms'], z_enabled=False, directory=str(directory(number)),
                decay=decay_config.defaults(chamber(number),'171_single'))


def axes(c):
    values={a:axis_points(*(c[a+'_'+key] for key in ('start_um','stop_um','step_um')))
            for a in ('xyz' if c['z_enabled'] else 'xy')}
    return values


def validate(c, number=None):
    if not isinstance(c,dict) or c.get('schema_version') != 1:
        raise ValueError('Invalid Decay Scan settings')
    role(c.get('scan'))
    if number is not None and c['scan'] != number:
        raise ValueError('Settings belong to another Decay Scan tab')
    expected={'schema_version','scan','settle_ms','z_enabled','directory','decay',*SCAN_FIELDS}
    if set(c) != expected:raise ValueError('Invalid Decay Scan fields')
    if type(c['z_enabled']) is not bool:raise ValueError('Invalid Z scan switch')
    for key in (*SCAN_FIELDS,'settle_ms'):
        v=c[key]
        if isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v):
            raise ValueError('Invalid '+key)
        if key.endswith(('step_um','um_per_unit')):
            if v<=0:raise ValueError(key+' must be positive')
        elif not 0<=v<=(60000 if key=='settle_ms' else 12000):
            raise ValueError('Out of range: '+key)
    if not isinstance(c['directory'],str) or not c['directory'].strip():raise ValueError('Choose a save folder')
    decay=decay_config.validate(c['decay'])
    if decay['chamber']!=chamber(c['scan']):raise ValueError('Decay chamber does not match the motor scan')
    points=math.prod(len(v) for v in axes(c).values())
    channels=2 if decay['mode'].endswith('dual') else 1
    if points>100000 or points*channels*decay['MAX_TIME_DIFFERENCE']>MAX_HISTOGRAM_VALUES:
        raise ValueError('Scan is too large; reduce positions or histogram bins (8 million stored bin values maximum)')
    return deepcopy(c)


def load(number, worker_name='fpga_local', filename=None):
    from labremote.configuration.experiment_settings import read
    source=Path(filename) if filename else path(number)
    return validate(read(source) if source.exists() else defaults(number,worker_name),number)


def counts(histograms, threshold, channel='sum', complete=None):
    """Time gate is inclusive; a missing/partial point is never a measured zero."""
    h=np.asarray(histograms)
    if h.ndim<2 or type(threshold) is not int or not 0<=threshold<h.shape[-1]:
        raise ValueError('Invalid histogram or threshold')
    if channel=='sum':values=h[...,threshold:].sum(axis=(-1,-2),dtype=np.float64)
    elif type(channel) is int and 0<=channel<h.shape[-2]:values=h[...,channel,threshold:].sum(axis=-1,dtype=np.float64)
    else:raise ValueError('Select a measured PMT channel')
    return np.where(complete,values,np.nan) if complete is not None else values


def load_result(filename):
    from labremote.runtime.json_storage import read_json
    filename=Path(filename);report=read_json(filename)
    if report.get('experiment')!='decay_scan' or report.get('schema_version')!=1:
        raise ValueError('Not a Decay Scan result')
    c=report['configuration'];role(c['scan'])
    with np.load(filename.parent/'histograms.npz',allow_pickle=False) as saved:
        data={key:saved[key].copy() for key in ('x_um','y_um','z_um','histograms','complete','programmed_trials')}
    channels=2 if c['decay']['mode'].endswith('dual') else 1
    shape=(len(data['z_um']),len(data['y_um']),len(data['x_um']))
    if (data['histograms'].shape!=(*shape,channels,c['decay']['MAX_TIME_DIFFERENCE']) or
            data['complete'].shape!=shape or data['programmed_trials'].shape!=shape):
        raise ValueError('Stored Decay Scan dimensions do not match settings')
    if report.get('status')=='running':report['status']='interrupted'
    return report,data
