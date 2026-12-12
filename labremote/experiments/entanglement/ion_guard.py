"""Optional, FPGA-local ion presence guard shared by both RE geometries.

The three tagged rows are separate from the existing entanglement protocol.
No DAC, retry, RF-generator command, or change to the FPGA firmware is involved.
"""
import math
from copy import deepcopy

FIELDS = ('ea_us', 'ec_us', 'threshold_ea', 'threshold_ec')
TAGS = (102, 103, 104)
END_TAGS = (105, 106, 107)


def settings(value=None):
    if value is None:
        return dict(enabled=False, **dict.fromkeys(FIELDS))
    if not isinstance(value, dict) or set(value) != {'enabled', *FIELDS} or type(value['enabled']) is not bool:
        raise ValueError('Invalid RE Ion Check settings')
    for key in FIELDS:
        number = value[key]
        if number is None:
            if value['enabled']:raise ValueError('RE Ion Check: configure '+key)
            continue
        if key.endswith('_us'):
            valid = type(number) in (int, float) and math.isfinite(number) and .01 <= number <= 10000
            valid = valid and math.isclose(number*100, round(number*100), abs_tol=1e-6, rel_tol=0)
        else:
            valid = type(number) is int and 0 <= number <= 131070
        if not valid:raise ValueError('Invalid RE Ion Check '+key)
    return deepcopy(value)


def normalize(c):
    if not isinstance(c, dict):raise ValueError('Expected RE settings object')
    from labremote.devices.fpga.auxiliary import normalize as normalize_aux
    return dict(normalize_aux(deepcopy(c)), ion_check=settings(c.get('ion_check')))


def enabled(c):
    return bool(c.get('ion_check', {}).get('enabled'))


def extra_time_s(c):
    if not enabled(c):return 0.
    g=c['ion_check']
    # Both checks; the original timeout allowance already covers collection and
    # the return to fluorescence (herald readout OR exhausted end check).
    return 2*(g['ea_us']+g['ec_us']+2*c['aom_off_us'])/1e6 + c.get('mirror_wait_ms',0)/1000


def emit(program, hd, guard, aux, aom_off_clocks, *, mirror_wait=None, stage='start', herald=None):
    """Emit before RE, or after all RE counters/readout are saved in memory.

    Registers 27..30 hold the two pairs of counts; 19/20 their pass flags.
    24/25/31 are scratch registers; no memory or saturation flag is changed.
    The full 17-bit sum is compared via carry, never truncated to 16 bits.
    """
    guard=settings(guard)
    if not guard['enabled']:return
    if stage not in ('start','end'):raise ValueError('Invalid Ion Check stage')
    prefix='ion_check' if stage=='start' else 'ion_check_end'
    tags=TAGS if stage=='start' else END_TAGS
    from labremote.devices.fpga.vendor.SequencerProgram_v1_09 import reg
    from labremote.devices.fpga.auxiliary import set_level
    from labremote.devices.fpga.mapping import OUTPUTS
    from .config import CLEANUP_LEVELS
    s=program
    ea1,ea2,ec1,ec2=reg[27:31]
    ea_status,ec_status=reg[19],reg[20]
    total,limit=reg[31],reg[25]
    for r in (ea1,ea2,ec1,ec2,ea_status,ec_status):s.load_immediate(r,0)

    def counters(on):
        s.set_output_port(hd.counter_control_port,[(hd.PMTFA_counter_enable,on),(hd.PMTFC_counter_enable,on)])

    def lights(chamber=None):
        a=int(chamber=='EA');c=int(chamber=='EC')
        s.set_output_port(hd.external_control_port,[(hd.AOMA_out,a),(hd.AOMC_out,c),
            (hd.EOM_7GA1_out,a),(hd.EOM_7GA2_out,a),(hd.EOM_7GC1_out,c),(hd.EOM_7GC2_out,c),
            (hd.EOM_2GA_out,0),(hd.EOM_2GC_out,0),(hd.TRIG_out,0)])

    def wait(clocks):
        # Match the nominal integration convention of existing RE detection.
        while clocks:
            part=min(clocks,65535);s.wait_n_clocks(part,'Ion Check integration / settling');clocks-=part

    def rows():
        s.write_to_fifo(ea1,ea2,ea_status,tags[0])
        s.write_to_fifo(ec1,ec2,ec_status,tags[1])
        s.load_immediate(limit,1)  # Guard protocol version.
        s.load_immediate(reg[24],0)  # Explicit reserved zero, independent of RE counters.
        s.write_to_fifo(limit,total,reg[24],tags[2])

    counters(0);lights()
    s.set_output_port(hd.external_slow_port,[(hd.MW_A_out,0),(hd.MW_C_out,0),
                                          (hd.AOMB_out,0),(hd.AOMM_out,0)],'Ion Check: MW/B/M OFF')
    set_level(s,aux,0)
    if mirror_wait is not None:
        # Herald readout already switched and settled the fluorescence path.
        # Exhausted batches still need that transition before the end check.
        if stage=='end':s.branch_if_equal(prefix+'_mirror_ready',herald,1)
        s.set_output_port(hd.external_slow_port,[(hd.CCD_EC_out,1),(hd.CCD_EA_out,0)],'Ion Check fluorescence path')
        mirror_wait(prefix+'_mirror')
        if stage=='end':setattr(s,prefix+'_mirror_ready',s.nop())
    for chamber,first,second,status,code in (('EA',ea1,ea2,ea_status,1),('EC',ec1,ec2,ec_status,2)):
        name=prefix+'_'+chamber.lower();threshold=guard['threshold_'+chamber.lower()]
        lights(chamber);wait(aom_off_clocks)
        s.trigger_out([hd.PMTFA_counter_reset,hd.PMTFC_counter_reset]);s.nop()
        counters(1);wait(round(guard[chamber.lower()+'_us']*100));counters(0)
        lights()
        s.read_counter(first,hd.PMTFA_counter_result);s.read_counter(second,hd.PMTFC_counter_result)
        s.add(total,first,second)
        s.branch_if_less_than(name+'_carry',total,first)
        if threshold<65535:
            s.load_immediate(limit,threshold)
            s.branch_if_less_than(name+'_pass',limit,total)
        s.jump(name+'_fail')
        setattr(s,name+'_carry',s.nop())
        if threshold<65536:s.jump(name+'_pass')
        else:
            s.load_immediate(limit,threshold-65536)
            s.branch_if_less_than(name+'_pass',limit,total)
            s.jump(name+'_fail')
        setattr(s,name+'_fail',s.load_immediate(status,2))
        s.load_immediate(total,code);s.jump(prefix+'_failed')
        setattr(s,name+'_pass',s.load_immediate(status,1))
    s.load_immediate(total,0);s.jump(prefix+'_passed')

    setattr(s,prefix+'_failed',s.nop())
    counters(0)
    ports={}
    for name,level in CLEANUP_LEVELS.items():
        if mirror_wait is None and name.startswith('CCD_'):continue
        _,port,bit=OUTPUTS[name];ports.setdefault(port,[]).append((bit,level))
    for port,values in sorted(ports.items()):s.set_output_port(port,values,'Ion Check failed: output cleanup')
    set_level(s,aux,1)
    rows();s.stop()

    setattr(s,prefix+'_passed',s.nop())
    rows();set_level(s,aux,1)
    # The caller restores cooling/collection before RE, or cooling before transfer.


def decode(rows, c, *, stage='start'):
    if stage not in ('start','end'):raise ValueError('Invalid Ion Check stage')
    tags=TAGS if stage=='start' else END_TAGS
    if len(rows)!=3 or any(not isinstance(r,(list,tuple)) or len(r)!=4 or
                           any(type(v) is not int or not 0<=v<=65535 for v in r) for r in rows):
        raise ValueError('Incomplete RE Ion Check FIFO')
    if [r[3] for r in rows]!=list(tags) or rows[2][0]!=1 or rows[2][2]!=0:
        raise ValueError('Invalid RE Ion Check FIFO tags/version')
    code=rows[2][1]
    flags=[r[2] for r in rows[:2]]
    if (code,flags) not in ((0,[1,1]),(1,[2,0]),(2,[1,2])):
        raise ValueError('Invalid RE Ion Check decision')
    g=c['ion_check'];measurements={}
    for chamber,row in zip(('EA','EC'),rows[:2]):
        if row[2]==0:
            if row[:2]!=[0,0] and tuple(row[:2])!=(0,0):raise ValueError('Unexpected unmeasured Ion Check counts')
            measurements[chamber]=None;continue
        count=row[0]+row[1];threshold=g['threshold_'+chamber.lower()];passed=count>threshold
        if passed!=(row[2]==1):raise ValueError('RE Ion Check count/decision mismatch')
        measurements[chamber]=dict(pmt1=row[0],pmt2=row[1],counts=count,threshold=threshold,
                                   exposure_us=g[chamber.lower()+'_us'],passed=passed)
    return dict(passed=code==0,failed_chamber={0:None,1:'EA',2:'EC'}[code],measurements=measurements,
                count_rule='PMT1 + PMT2 > threshold')
