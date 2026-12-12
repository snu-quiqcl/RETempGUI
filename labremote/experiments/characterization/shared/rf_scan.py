"""RF scan operations shared by Rabi frequency and SPAM 2D scans."""
import math
from labremote.api.devices import device_api
from labremote.experiments.characterization.spam_scan import model


class RFScanOperations:
    def validate_device(self, axis):
        from labremote.runtime.parameters import registry
        from labremote.configuration.device_config import load_rf_device_config, optional_number, sg_power_cap_dbm
        p = model.spec(axis)
        policy = registry().get(axis['family'], model.path(axis))
        for row in model.axis_plan(axis):
            policy.validate(row['command'], request=True)
        if axis['parameter'] == 'power':
            cfg = load_rf_device_config(axis['family'], axis['device'])
            cap = (optional_number(cfg, 'channels', axis['channel'], 'limits', 'max_power_dbm')
                   if axis['family'] == 'windfreak' else sg_power_cap_dbm(cfg, axis['channel']))
            if cap is not None and max(model.axis_values(axis)) > cap:
                raise ValueError(f"{axis['device']} power exceeds configured limit {cap} dBm")

    def axis_api(self, key, group=None):
        axis = self.settings['settings'][key]
        return device_api(self.axis_workers[key], channel=axis['channel'], group=group or self.group)

    def apply_axis(self, key, value, group=None, native=False):
        p = model.spec(self.settings['settings'][key])
        api = self.axis_api(key, group)
        target = value if native else value * p.scale
        if p.decimals == 0:
            target = int(target)
        return self.call(getattr(api, p.method)(target))

    def read_axis(self, key, planned, point=None):
        axis = self.settings['settings'][key]
        p = model.spec(axis)
        native = self.call(self.axis_api(key).acquire(model.path(axis)))
        model.number(native, 'Readback ' + key)
        if point is not None: point['readback_'+key] = float(native)/p.scale
        from labremote.runtime.parameters import registry
        policy = registry().get(axis['family'], model.path(axis))
        policy.validate(native, request=True)
        # Existing readback policies allow finite transport/calibration error;
        # record the returned setting, never relabel the request as readback.
        tolerance = max(policy.abs_tolerance,abs(planned*p.scale)*policy.rel_tolerance,
                        4*math.ulp(float(planned*p.scale)))
        if model.is_dds_frequency(axis):
            tolerance = max(float(model.resolution(axis))*p.scale/2,4*math.ulp(float(native)))
        if abs(native-planned*p.scale) > tolerance:
            raise ValueError('축 readback 불일치: ' + key + ' (장비 분해능 / DDS clock을 확인하세요.)')
        return int(native) if p.decimals==0 else float(native)/p.scale

    def accept_coordinate(self, values, index, actual):
        previous = values[index]
        if previous is not None and actual != previous:
            raise ValueError('같은 축 지점의 readback이 이전 측정과 다릅니다.')
        for i, value in enumerate(values):
            if value is None or i==index: continue
            if (i<index and value>=actual) or (i>index and value<=actual):
                raise ValueError('장비 readback 후 중복된 축 값 또는 역전된 값이 있습니다.')

