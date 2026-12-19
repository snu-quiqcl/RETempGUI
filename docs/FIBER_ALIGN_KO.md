# Fiber Align

실험 창에서 **Fiber Align → EA Fiber Align** 또는 **EC Fiber Align**을 선택하고 해당 FPGA를 지정합니다. Doppler scan으로 대략 정렬한 현재 위치에서 시작합니다. Z축은 움직이지 않습니다.

## 설정

- Collection은 해당 챔버의 px, py를, Excitation은 sx, sy를 사용합니다. 두 그룹을 선택하면 Collection X → Y, Excitation X → Y 순으로 동작합니다. 두 그룹은 축별 이동 간격을 공유합니다.
- Target count ratio는 선택한 PMT의 Decay threshold 이상 bin에 쌓인 counts를 설정된 총 pulse trials로 나눈 백분율입니다. 예를 들어 500,000회 중 1,200 counts는 0.240%입니다. 실제로 검출한 SYNC 횟수로 정규화하지 않습니다.
- Change threshold는 직전 측정값 대비 상대 변화율입니다. 예를 들어 0.200%에서 0.220%로 오르면 +10%입니다.
- 첫 사용 시 선택한 FPGA와 챔버의 Decay 설정을 가져옵니다. 초기 모드는 171 Interferometer이고 위치당 PC batches만 1로 시작합니다. Reload Decay profile은 그 모드의 저장된 Decay 설정과 매핑을 다시 읽으며 현재 PC batches는 유지합니다. 기존 Decay 탭에 변경 사항을 쓰지 않습니다.
- Timing & detection의 시간은 µs이며 히스토그램 1 bin은 1.25 ns입니다. FPGA mapping & AUX에서 기존 Decay와 같은 닉네임을 지정합니다. 미지정된 역할이 있으면 연결을 확인한 뒤 선택합니다.
- Fiber Align 설정은 FPGA별 operations/fpga/<device>/fiber_align/EA.json 또는 EC.json에 저장됩니다. Load preset과 Save preset으로 별도 파일을 사용할 수 있습니다.

## 동작과 종료

1. 시작 위치에서 한 번 측정합니다. 목표 이상이면 움직이지 않고 한 번 더 측정합니다. 두 값이 모두 목표 이상이면 즉시 성공합니다.
2. 각 Trial의 각 축은 양의 방향으로 시작합니다. 한 번 이동하고 설정한 시간만큼 기다린 후 한 번 측정합니다. 다음 축은 직전 측정값을 재사용합니다.
3. 변화율의 절댓값이 기준 미만이면 그 위치에서 해당 축을 마칩니다. 기준 이상 상승하면 같은 방향으로 계속 갑니다. 첫 이동에서 기준 이상 하락하면 반대로 탐색합니다. 상승 후 하락하면 한 칸 복귀해 측정한 뒤 해당 축을 마칩니다. 과거 최고값에 도달할 때까지 반복하지 않습니다.
4. Steps per axis는 Trial당 해당 축의 이동 횟수 상한이며 복귀도 한 번으로 셉니다. 전체 실행 동안 각 축의 초기 위치에서 이 수만큼의 step 거리 밖으로 움직이지 않습니다. 예를 들어 5회와 0.2 µm라면 축별 한계는 ±1 µm입니다. 장비 이동 범위도 별도로 검사합니다.
5. 선택한 축을 모두 마치면 마지막 측정값으로 목표를 판정합니다. 목표 이상일 때만 같은 위치에서 한 번 추가 측정합니다. 확인에 실패하면 새 측정값으로 다음 Trial을 시작합니다. Max trials까지 확인되지 않으면 실패합니다. 0 count, 장비 오류, 불완전한 배치는 탐색 중단 사유입니다.
6. Stop은 실행 중인 동작과 정리를 마친 뒤 중지합니다. 자동으로 시작 위치에 복귀하지 않습니다. Queue로 시작한 작업은 Queue에서 중단합니다.

## Queue와 기록

각 하위 탭의 Queue 버튼으로 EA와 EC를 개별 작업으로 추가합니다. 등록 시점의 조건과 FPGA 매핑을 복사하므로 나중에 탭을 바꾸어도 기존 작업은 유지됩니다. Queue 항목 편집에서 실험 조건과 FPGA 매핑을 별도로 변경할 수 있습니다. 목표 미달도 Queue의 실패 정책을 따릅니다.

History는 X/Y별 검출 확률을 보여 줍니다. Position은 축별 시작 위치에 대한 모터 readback 차이를, Histogram은 마지막 완료 지점의 PMT별 시간 분포를 보여 줍니다. 단독 실행은 labremote/data/fiber_align/<chamber> 아래에, Queue 실행은 해당 항목의 결과 폴더에 저장합니다. results.json에는 시작 및 측정 좌표, counts, 분모, 상대 변화율과 판단이 기록됩니다. batches.jsonl에는 위치별 배치와 히스토그램이 남습니다.
