# Decay Scan

실험 창의 `Decay Scan`에 기존 Scan과 같은 네 페이지가 있습니다.

| 탭 | X / Y / Z 모터 |
|---|---|
| Scan EA collection | EA_px / EA_py / EA_pz |
| Scan EA excitation | EA_sx / EA_sy / EA_sz |
| Scan EC collection | EC_px / EC_py / EC_pz |
| Scan EC excitation | EC_sx / EC_sy / EC_sz |

각 페이지에서 연결된 FPGA를 선택합니다. 모터 축은 기존 `scan_roles.json`을 공유합니다.
XY 또는 Z scan 범위·간격·Settle 시간을 지정한 뒤, Decay의 171/174 및 single/interferometer 모드와 역할 매핑을 설정합니다.
모터가 목표 위치에 도착하고 Settle 시간이 지난 뒤 기존 Decay 수집 시퀀스를 실행합니다.
위치마다 동일한 반복 횟수를 사용합니다. 일반 Scan의 Exposure/Average 대신 Decay의 PC batches, FPGA outer loops, Cooling groups, Pulse trials 설정을 사용합니다.

`Start decay scan`으로 시작하고 `Stop / save partial`로 중단합니다.
실행 중에는 FPGA를 독점하며, 같은 모터를 사용하는 다른 Scan 실행을 거부합니다.
모든 축의 목표 좌표와 모터 상태를 첫 이동 전에 확인합니다. 종료 후 자동 원위치 복귀는 없습니다.
사용하지 않는 Z축은 이동하지 않습니다. Z scan을 켜면 Z → Y → X 순서로 진행합니다.

## Heatmap과 histogram

- Heatmap 값은 `DECAY_THRESHOLD` bin부터 histogram 끝까지의 count 합계이며 경계 bin을 포함합니다.
- Histogram bin은 1.25 ns이고, Cooling 등 시퀀서 시간은 별도의 µs 입력입니다.
- 측정 중 또는 측정 후 `View threshold (bin)`을 바꾸면 수집된 범위 내에서 다시 합산합니다. 저장된 원본이나 다음 실행 설정은 변경하지 않습니다.
- PMT1, PMT2 또는 두 PMT 합계를 선택할 수 있습니다. Single 모드에서는 PMT1만 표시합니다.
- Heatmap 클릭 또는 X/Y 좌표 선택으로 해당 위치의 histogram을 확인합니다. `Select maximum`은 측정된 최대 위치를 화면에서 선택하며 모터를 이동시키지 않습니다.
- `Follow latest point`를 켜면 마지막 완료 위치를 따라갑니다. Z scan에서는 평면 선택이 가능합니다.
- 미측정 위치와 반복이 끝나지 않은 위치는 빈칸으로 유지합니다. 완료 위치의 실제 0 count와 구분합니다.
- `Save view image`는 현재 threshold·채널·선택 위치의 그림을 저장합니다.

## 설정과 저장

설정은 FPGA별 `labremote/config/operations/fpga/<device>/decay_scan/scan_1.json`부터 `scan_4.json`에 독립적으로 저장합니다.
기존 Scan 및 Decay 설정 파일과 분리됩니다. `Save settings`와 `Load settings`로 조건을 저장하거나 불러올 수 있습니다.
첫 설정은 이 PC의 Scan 범위/단위와 Decay 기본 프로필에서 가져옵니다.

기본 데이터 폴더는 `labremote/data/decay_scan/<EA_collection 등>/<날짜>/<FPGA 별명>/<실행>`입니다.

| 파일 | 내용 |
|---|---|
| results.json | 전체 설정, 모터 이름·시작 위치, 실행 상태·시간, 완료 위치 수, 저장/정지 오류 |
| configuration.json | 실행 당시 Scan 및 Decay 설정 |
| histograms.npz | X/Y/Z 좌표, 위치별 채널 histogram, 완료 마스크, programmed trials |
| points.csv | 완료 위치의 좌표·실제 모터 readback·채널별 decay 합계 |
| batches.jsonl | 위치·배치별 시작/종료 기록과 수신 완료 배치 histogram |
| raw_fifo.csv | 위치·배치별 원시 수신 word와 검증 결과 |
| heatmap.png / heatmap_z_*.png | 실행 시 기본 threshold의 PMT 합계 지도 |

정상 Stop/오류 종료 시 수신 완료된 배치를 보존합니다. 부분 측정 위치의 histogram도 NPZ에 저장하되 완료 마스크는 false입니다.
FPGA 내부에 남아 아직 수신하지 못한 histogram은 복구하지 못합니다. Programmed trials는 설정된 시행 횟수이며 실제 유효 SYNC 수가 아닙니다.
`Open result`에서 같은 탭의 results.json을 선택하면 histogram과 완료 마스크를 다시 엽니다. 동반 파일을 함께 보관하세요.
메모리 사용량을 제한하기 위해 한 실행은 최대 100,000개 위치이면서 총 histogram 값 8,000,000개 이내여야 합니다.

## Workflow / Queue

실험 페이지의 `현재 조건으로 Queue에 추가`를 사용하면 모터·FPGA·매핑·조건을 해당 항목에 저장합니다.
Queue의 조건 편집에서 `decay.*`는 Decay 설정이며, 핀은 FPGA 매핑 편집기를 사용합니다.

```python
def main(devices):
    from labremote.experiments.decay_scan import model
    from labremote.devices.fpga.mapping import scope
    fpga = devices.fpga('fpga_local')
    with scope(fpga.worker.profile, 'decay'):
        settings = model.load(1, fpga.worker.name)
    settings['directory'] = devices.run_directory or settings['directory']
    return fpga.run_decay_scan(
        devices.motor('EA_px'), devices.motor('EA_py'), settings,
        z_motor=devices.motor('EA_pz') if settings['z_enabled'] else None,
    ).wait()
```

설정과 단위·신호 매핑은 실행 전에 확인해야 합니다. FPGA 시퀀스/펌웨어나 모터 서버 드라이버 변경은 없습니다.
검증은 모의 장비 및 Qt offscreen 환경에서 수행하며 실제 장비 동작은 별도로 확인해야 합니다.
