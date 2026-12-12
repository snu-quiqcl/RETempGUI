"""Original Rabi timing/order, explicit experiment-local hardware aliases."""
from labremote.devices.fpga.vendor.SequencerProgram_v1_09 import SequencerProgram, reg
from labremote.devices.fpga.auxiliary import set_level, off_mode

def setup_rabi_program(qubit_control_index, config, hd, *, sweep=False):
    mode=off_mode(config);aux=config['roles'].get('AUX')
    T_cool = config['T_cool']
    T_cool_repeat = config['T_cool_repeat']
    WAIT_AOM = config['WAIT_AOM']
    T_init = config['T_init']
    T_det = config['T_det']
    T_mw_step = config['T_mw_step']
    N_average = config['N_average']
    MW_12G = hd.MW_out
    EOM_14G_1 = hd.EOM_7G_1_out
    EOM_14G_2 = hd.EOM_7G_2_out
    EOM_2G = hd.EOM_2G_out
    AOM = hd.AOM_out
    MAX_DATA_MEMORY = 1024
    MAX_REG = 32
    dual = config.get('detector_count',1)==2
    MAX_DATA = N_average * (2 if dual else 1)
    if not sweep and MAX_DATA > MAX_DATA_MEMORY:raise ValueError('Rabi batch exceeds FPGA data memory')
    temp_R = reg[0]
    memory_pointer_R = reg[1]
    AOM_cooling_R = reg[2]
    qubit_control_time_R = reg[4]
    count_microwave_R = reg[5]
    count_measured_PMT_R = reg[6]
    count_measured_PMT2_R = reg[7]
    run_counter_R = reg[8]
    transfer1_R = reg[12]
    transfer2_R = reg[13]
    resets = [hd.PMT_counter_reset]+([hd.PMT2_counter_reset] if dual else [])
    enables = [hd.PMT_counter_enable]+([hd.PMT2_counter_enable] if dual else [])
    s = SequencerProgram()
    s.set_output_port(hd.MW_port, [(MW_12G, 0)])
    set_level(s, config['roles'].get('AUX'), 1)
    s.set_output_port(hd.external_control_port, [(EOM_14G_1, 1), (EOM_14G_2, 1), (AOM, 1)], 'laser setup')
    if sweep:
        s.load_immediate(qubit_control_time_R,0)
    else:
        s.load_immediate(temp_R, 0)
        s.load_immediate(memory_pointer_R, 0)
        s.load_immediate(temp_R, 0)
        s.load_immediate(memory_pointer_R, 0)
        s.load_immediate(qubit_control_time_R, qubit_control_index)
        s.memory_initialization = s.store_word_to_memory(memory_pointer_R, temp_R)
        s.add(memory_pointer_R, memory_pointer_R, 1)
        s.branch_if_less_than('memory_initialization', memory_pointer_R, MAX_DATA)
    s.load_immediate(run_counter_R, 0, 'reg[0] will be used for run number')
    s.load_immediate(memory_pointer_R, 0)
    s.trial = s.load_immediate(count_microwave_R, 0, 'reg[0] will be used for run number')
    s.load_immediate(AOM_cooling_R, 0)
    s.cooling = s.set_output_port(hd.external_control_port, [(EOM_14G_1, 1), (EOM_14G_2, 1), (AOM, 1)], 'Start Cooling')
    s.wait_n_clocks(T_cool, '1US=')
    s.add(AOM_cooling_R, AOM_cooling_R, 1, 'count_cooling_R++')
    s.branch_if_less_than('cooling', AOM_cooling_R, T_cool_repeat, 'Wait for 1ms')
    s.set_output_port(hd.external_control_port, [(EOM_14G_1, 0), (EOM_14G_2, 0), (EOM_2G, 1)], 'Start Initialization')
    s.wait_n_clocks(T_init, 'Initialization for 50000 * 10 ns = 0.5 ms')
    s.set_output_port(hd.external_control_port, [(AOM, 0)], 'End Initialization')
    s.wait_n_clocks(WAIT_AOM, 'Wait for the AOM completely off')
    s.set_output_port(hd.external_control_port, [(EOM_2G, 0)], 'End Initialization')
    if mode=='both':set_level(s,aux,0)
    s.branch_if_equal('start_detection', qubit_control_time_R, 0, 'Microwave is off when reg[6] is 0')
    if mode=='mw':set_level(s,aux,0)
    s.set_output_port(hd.MW_port, [(MW_12G, 1)], 'Start pi pulse')
    s.repeat_microwave = s.wait_n_clocks(T_mw_step - 7, '1US=')
    s.add(count_microwave_R, count_microwave_R, 1, 'count_microwave_R++')
    s.branch_if_less_than('repeat_microwave', count_microwave_R, qubit_control_time_R, 'Repeat until microwave is on for wanted time')
    s.set_output_port(hd.MW_port, [(MW_12G, 0)], 'Stop pi pulse')
    if mode=='mw':set_level(s,aux,1)
    first=set_level(s,aux,0) if mode=='detection' else None
    reset=s.trigger_out(resets, 'Reset counters')
    s.start_detection=reset if first is None else first
    s.set_output_port(hd.counter_control_port, [(bit, 1) for bit in enables], 'Start counters')
    s.set_output_port(hd.external_control_port, [(EOM_14G_1, 0), (EOM_14G_2, 0), (AOM, 1)], 'Start Detection')
    s.wait_n_clocks(T_det, 'Detecting')
    s.set_output_port(hd.counter_control_port, [(bit, 0) for bit in enables], 'Stop counters')
    set_level(s, config['roles'].get('AUX'), 1)
    s.read_counter(count_measured_PMT_R, hd.PMT_counter_result)
    if dual:s.read_counter(count_measured_PMT2_R,hd.PMT2_counter_result)
    s.set_output_port(hd.external_control_port, [(EOM_14G_1, 1), (EOM_14G_2, 1), (AOM, 1)], 'Start Detection')
    if sweep:
        # One paired row per shot. Point identity is explicit even on partial reads.
        if dual:s.write_to_fifo(qubit_control_time_R,count_measured_PMT_R,count_measured_PMT2_R,13)
        else:s.write_to_fifo(run_counter_R,qubit_control_time_R,count_measured_PMT_R,12)
        s.add(run_counter_R,run_counter_R,1)
        s.branch_if_less_than('trial',run_counter_R,N_average)
        s.load_immediate(run_counter_R,0)
        s.add(qubit_control_time_R,qubit_control_time_R,1)
        s.branch_if_less_than('trial',qubit_control_time_R,config['N_qubit_control'])
        s.stop()
        return s
    s.store_data = s.store_word_to_memory(memory_pointer_R, count_measured_PMT_R, 'store count')
    s.add(memory_pointer_R, memory_pointer_R, 1, 'go to next frame')
    if dual:
        s.store_word_to_memory(memory_pointer_R,count_measured_PMT2_R,'store PMT 2 count')
        s.add(memory_pointer_R,memory_pointer_R,1)
    s.decide_repeat = s.add(run_counter_R, run_counter_R, 1, 'run_counter_R++')
    s.branch_if_less_than('trial', run_counter_R, N_average)
    s.load_immediate(memory_pointer_R, 0, 'memory_pointer_R is used as address pointer and counter')
    if dual:s.load_immediate(run_counter_R,0)
    s.transfer_repeat = s.load_word_from_memory(transfer1_R, memory_pointer_R)
    if dual:
        s.add(memory_pointer_R,memory_pointer_R,1)
        s.load_word_from_memory(transfer2_R,memory_pointer_R)
        # One FIFO row contains both counts from the same shot.
        s.write_to_fifo(run_counter_R,transfer1_R,transfer2_R,11)
        s.add(run_counter_R,run_counter_R,1)
    else:s.write_to_fifo(memory_pointer_R, qubit_control_time_R, transfer1_R, 10)
    s.add(memory_pointer_R, memory_pointer_R, 1)
    s.branch_if_less_than('transfer_repeat', memory_pointer_R, MAX_DATA)
    s.stop()
    return s


def build_sweep_program(config,hd):
    return setup_rabi_program(0,config,hd,sweep=True)
