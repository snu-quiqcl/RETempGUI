"""Optional pulse/readout AUX output. None means no instruction or pin access."""
from .mapping import EDITING, OUTPUTS


EXPERIMENTS = ('rabi', 'ramsey', 'spam', 'entanglement', 'entanglement_no_mirror')


def resolve(token):
    if token is None:
        return None
    if not isinstance(token, str) or not token:
        raise ValueError('AUX 사용 시 출력 핀을 선택하세요.')
    try:
        pin, port, bit = OUTPUTS[token]
    except (ValueError, AttributeError, KeyError) as exc:
        raise ValueError('AUX 출력 핀을 확인하세요: ' + token) from exc
    if pin is None:
        raise ValueError('AUX 출력 핀을 선택하세요.')
    return pin, port, bit


def validate(token, used):
    if token is None or EDITING.get():
        return
    _, port, bit = resolve(token)
    if (port, bit) in used:
        raise ValueError('AUX must use a distinct physical output pin')


def set_level(program, token, level):
    output = resolve(token)
    if output is not None:
        _, port, bit = output
        return program.set_output_port(port, [(bit, level)], 'AUX ON' if level else 'AUX OFF')
