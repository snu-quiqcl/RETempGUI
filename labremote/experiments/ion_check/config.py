from labremote.devices.fpga.mapping import settings_path
from copy import deepcopy
import math
from labremote.configuration.paths import CONFIG_ROOT
from labremote.experiments.characterization.shared.config import read, save
from labremote.devices.fpga.controller import hd, OUTPUTS

ROOT=CONFIG_ROOT/'operations/ion_check'
from labremote.devices.fpga.mapping import ROLE_KINDS, EDITING, RouteChoices
PMT_CHOICES=RouteChoices(tuple(n for n in ROLE_KINDS if n.startswith('PMT')),'counter')
LASER_CHOICES=RouteChoices(tuple(n for n in ROLE_KINDS if n.startswith('AOM')),'output')

def default_mapping():
    return dict(pmt_1='PMTA',pmt_2='PMTC',laser_a='AOMA',laser_b='AOMB',laser_c='AOMC')

def validate_mapping(value):
    if not isinstance(value,dict) or set(value)!=set(default_mapping()):raise ValueError('Invalid Ion Check channel mapping')
    if EDITING.get():return deepcopy(value)
    if value['pmt_1'] not in PMT_CHOICES or (value['pmt_2'] is not None and value['pmt_2'] not in PMT_CHOICES):raise ValueError('Select supported PMT inputs')
    if value['pmt_1']==value['pmt_2']:raise ValueError('PMT 1과 PMT 2는 서로 다른 입력을 선택하세요.')
    if not EDITING.get() and value['pmt_2'] is not None and getattr(hd,value['pmt_1']+'_counter_result') == getattr(hd,value['pmt_2']+'_counter_result'):
        raise ValueError('PMT roles resolve to the same physical input')
    lasers=[value['laser_'+k] for k in 'abc']
    if any(v not in LASER_CHOICES for v in lasers) or len(set(lasers))!=3:raise ValueError('Laser A/B/C는 서로 다른 AOM 출력을 선택하세요.')
    if not EDITING.get() and len({OUTPUTS[name][1:] for name in lasers}) != 3:raise ValueError('Laser roles resolve to duplicate physical outputs')
    return deepcopy(value)

def pmt_names(c):return [c.get('mapping',default_mapping())[key] for key in ('pmt_1','pmt_2') if c.get('mapping',default_mapping())[key] is not None]

def output_levels(c,a=1,b=1,d=1):
    mapping=c.get('mapping',default_mapping())
    levels={mapping['laser_a']:a,mapping['laser_b']:b,mapping['laser_c']:d}
    fixed={'EOM_7GA1':a,'EOM_7GA2':a,'EOM_7GC1':d,'EOM_7GC2':d,
           'EOM_2GA':0,'EOM_2GC':0,'MW_A':0,'MW_C':0}
    levels.update({c.get('fpga_mapping',{}).get(role,role):level for role,level in fixed.items()})
    return levels


def defaults():
    from labremote.configuration.default_profiles import read_default
    return migrate(read_default('ion_check'))

def swap_defaults():
    return dict(enabled=False, **{ch:dict(device='dac_'+ch.lower(),sequence=None,
                source_path='',sequence_options={}) for ch in ('EA','EC')})

def migrate(value):
    value=deepcopy(value)
    if isinstance(value,dict) and type(value.get('schema_version')) is int:
        if value['schema_version']==1:
            value.update(schema_version=2,mapping=default_mapping())
        if value['schema_version']==2:
            attempts=value.pop('max_attempts',None)
            if type(attempts) is not int or not 1<=attempts<=10000:
                raise ValueError('max_attempts must be 1..10000')
            value.update(schema_version=3,max_rechecks=attempts-1,swap=swap_defaults())
    return value

def validate_swap(value,require_sequences=False):
    from labremote.configuration.dac import DeviceConfig
    from labremote.devices.dac.sequence import VoltageSequence
    from labremote.operation.dac.timing import SequenceOptions
    if not isinstance(value,dict) or set(value)!=set(swap_defaults()) or type(value['enabled']) is not bool:
        raise ValueError('Invalid Ion Check DAC swap settings')
    for ch in ('EA','EC'):
        entry=value[ch]
        if not isinstance(entry,dict) or set(entry)!=set(swap_defaults()[ch]):
            raise ValueError(ch+': invalid DAC swap settings')
        if not isinstance(entry['device'],str) or not entry['device'].strip():raise ValueError(ch+': select a DAC')
        if not isinstance(entry['source_path'],str):raise ValueError('Invalid sequence source path')
        if not isinstance(entry['sequence_options'],dict):raise ValueError('Invalid sequence options')
        SequenceOptions.from_dict(entry['sequence_options'])
        seq=entry['sequence']
        if seq is None:
            if value['enabled'] and require_sequences:raise ValueError(ch+': swap sequence를 선택하세요.')
        else:
            if not isinstance(seq,dict):raise ValueError(ch+': invalid sequence snapshot')
            VoltageSequence.from_dict(seq,DeviceConfig.from_dict(seq.get('configuration'),ch))
    if value['enabled'] and value['EA']['device'].casefold()==value['EC']['device'].casefold():
        raise ValueError('EA와 EC는 서로 다른 DAC를 선택하세요.')
    return deepcopy(value)

def validate(value,require_thresholds=False):
    value=migrate(value)
    if not isinstance(value,dict) or set(value)-{'fpga_mapping'}!=set(defaults())-{'fpga_mapping'} or type(value['schema_version']) is not int or value['schema_version']!=3:
        raise ValueError('Invalid Ion Check settings schema')
    value['swap']=validate_swap(value['swap'])
    value['mapping']=validate_mapping(value['mapping'])
    if not EDITING.get() and 'fpga_mapping' in value:
        from labremote.devices.fpga.routing import validate as validate_routing
        validate_routing(value,'ion_check')
    for key in ('exposure_us','settle_us'):
        if type(value[key]) is not int or not 1<=value[key]<=10000:raise ValueError(key+' must be 1..10000')
    if type(value['max_rechecks']) is not int or not 0<=value['max_rechecks']<=10000:raise ValueError('max_rechecks must be 0..10000')
    for key,lo,hi in [('retry_delay_s',0,3600),('timeout_s',.1,600)]:
        v=value[key]
        if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:raise ValueError('Invalid '+key)
    for key in ('threshold_a','threshold_b','threshold_c'):
        v=value[key]
        if v is None and not require_thresholds:continue
        if type(v) is not int or not 1<=v<=65535:raise ValueError(key+'를 1..65535 범위로 입력하세요.')
    if value['timeout_s']<=3*(value['settle_us']+value['exposure_us'])/1e6:
        raise ValueError('Timeout must exceed the sequence exposure/settling duration')
    return deepcopy(value)

def load(path=None):
    path=path or settings_path(ROOT/'ion_check.json')
    from pathlib import Path
    if not Path(path).exists():
        if Path(path)==settings_path(ROOT/'ion_check.json'):return defaults()
        raise FileNotFoundError(path)
    return validate(read(path))

def classify(counts,c):
    thresholds=[c['threshold_'+k] for k in 'abc']
    if any(v is None for v in thresholds):return 'unconfigured',dict.fromkeys('abc')
    a,b,d=[count>=threshold for count,threshold in zip(counts,thresholds)]
    if not b and a and d:decision='normal'
    elif b:decision='swap_ea_then_ec' if not a and not d else 'swap_ea' if not a else 'swap_ec' if not d else 'recheck'
    else:decision='ion_loss_suspected'
    return decision,dict(zip('abc',(a,b,d)))

LABELS={'normal':'정상 · 실험 진행 가능','swap_ea':'EA swap 후보',
        'swap_ec':'EC swap 후보','swap_ea_then_ec':'EA → EC swap 후보',
        'recheck':'불명확 · 재측정 필요','ion_loss_suspected':'Ion loss 의심',
        'unconfigured':'판정 대기 · threshold 미설정'}
