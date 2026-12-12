# AUX 구간 선택과 Rabi frequency scan

## AUX

Rabi, Ramsey, SPAM, SPAM 2D Scan, RE with/without flip mirror의 실험 조건 및 Queue 항목 편집에서 AUX 핀과 OFF 구간을 설정합니다.

| 선택 | MW 구간 | 형광 검출 구간 |
| --- | --- | --- |
| MW + Detection OFF | OFF | OFF |
| MW 구간만 OFF | OFF | ON |
| Detection 구간만 OFF | ON | OFF |

냉각·초기화와 종료 정리에서는 AUX ON입니다. AUX 사용을 해제하면 해당 핀에 명령을 넣지 않습니다. 기존 조건 및 Queue에 `aux_off`가 없으면 `both`로 해석하므로 기존 동작이 유지됩니다. 활성 레벨은 기존과 같이 OFF=0 / ON=1이며 추가 안정화 시간은 없습니다.

- Ramsey의 MW 구간은 첫 π/2부터 자유진화 및 두 번째 π/2까지 연속된 구간입니다. 기존 Ramsey 반복 구조·MW 펄스 폭·자유진화 시간은 유지합니다.
- Rabi의 0시간 점과 SPAM의 MW 없는 조건에서는 ‘MW 구간만 OFF’가 AUX를 끄지 않습니다.
- RE에서는 분석용 MW π/2에 MW 설정을 적용합니다. 형광 readout과 시작·종료 Ion Check는 Detection 설정을 따릅니다. ZZ에서 MW 펄스가 없으면 MW 설정으로 AUX가 꺼지지 않습니다.
- SPAM 2D 및 Rabi Scan은 내부 SPAM/Rabi 조건의 같은 설정을 모든 좌표에 사용합니다.

## Rabi Scan 사용

`Experiments → Daily characterization → EA 또는 EC → Rabi Scan`에서 조건을 설정합니다.

1. MW 장비 종류·장비 이름·채널을 선택합니다. Windfreak A/B, SG384 N/BNC, AnaPico 단일 출력, DDS4 1–4 채널을 지원합니다. **SG384 주파수는 N/BNC 공통**입니다.
2. Start/Stop/Step(MHz), 주파수 변경 후 대기 시간(ms)을 입력합니다. 양 끝을 포함한 2–501개 점이며 `(Stop−Start)/Step`은 정수여야 합니다. 장비 분해능으로 반올림된 점이 중복되면 실행을 거절합니다. DDS는 서버와 같은 system clock을 직접 입력합니다.
3. Rabi 조건·핀·AUX와 피팅에 사용할 검출값을 지정합니다. PMT 하나를 쓰면 PMT1, 두 개를 쓰면 PMT1/PMT2/합산을 선택할 수 있습니다. 하나의 bright threshold를 선택된 검출값에도 적용하는 기존 Rabi 분석입니다.
4. 종료 후 시작 전 주파수로 복원할지, 마지막 적용 주파수를 유지할지 선택합니다. 기본 선택은 복원입니다. MW 출력 세기 및 RF 출력 ON/OFF는 변경하지 않습니다.
5. 단독 Start 또는 기존 실험 화면의 **Queue에 추가**를 사용합니다. 저장된 Queue 항목 편집에서도 같은 MW 장비·채널·조건 폼을 사용합니다.

각 주파수에서 `주파수 설정 완료 → 지정 대기 → 설정값 readback → Rabi 전체 acquisition → 피팅` 순서로 처리합니다. 장비별 기존 명령 큐를 사용하며 장비를 scan 전체 동안 예약하지 않습니다. DDS readback은 기존 장비 API의 마지막 전송값이며 별도 측정값이 아닙니다.

Rabi 1회 실행의 FIFO 행 수가 1,000 이하이면 속도 검사를 생략하고, 초과하면 냉각+검출 시간으로 3.5 ms/행 검사합니다. Timeout은 각 주파수의 전체 Rabi acquisition 기준이며 실제 FPGA 요청 실행 시점부터 적용합니다. 사전 검사는 MW 주파수를 바꾸기 전에 수행합니다. Baud rate와 FPGA 펌웨어는 변경하지 않습니다.

## 결과와 중단

- 위 그래프는 MW 주파수에 따른 Rabi frequency와 fit amplitude **A**입니다. A는 `offset + A·sin²(π f_R t)`의 계수이며 MW 출력 세기가 아닙니다.
- 아래 그래프에서 선택한 주파수의 원래 Rabi 측정·피팅을 확인합니다. Fit 실패 지점은 두 상단 그래프에서 빈 구간이며 원시 측정은 저장하고 다음 주파수를 계속합니다.
- Queue Monitor는 회차별 Rabi frequency/amplitude 곡선을 표시합니다. 누적 보기에서도 각 실행의 fit을 별도 곡선으로 유지하며 평균으로 합치지 않습니다.
- `configuration.json`: 전체 조건, MW 선택, 계획 주파수 및 분해능. `points.json`/`scan.csv`: 요청·실제 적용 주파수, fit, 상태, 지점별 폴더. `result.json`: 전체 상태 및 복원 결과. 각 `pNNN` 하위 경로에 기존 Rabi raw FIFO, counts, analysis 및 결과를 저장합니다. 단독 실행은 `scan.png`, Queue는 그룹 결과 그림도 저장합니다.
- Stop/측정 오류 시 완료 지점 및 수집된 부분 데이터를 보관합니다. 복원 선택 시 별도의 취소되지 않은 장비 요청으로 시작 전 주파수 복원을 시도합니다. 복원 실패는 통신 오류로 보고하며 후속 Queue를 진행하지 않습니다.
- 새 탭은 변화 알림으로 갱신하고, 숨겨져 있으면 최신 상태만 보관한 뒤 표시할 때 그래프를 그립니다.

오프라인 검사는 실제 시퀀서 명령 시뮬레이션과 모의 FPGA/RF 장비의 기존 단독·Queue 실행 경로를 사용합니다. 실장비의 배선·RF 주파수 변경 및 측정은 이 검사에 포함되지 않습니다.
