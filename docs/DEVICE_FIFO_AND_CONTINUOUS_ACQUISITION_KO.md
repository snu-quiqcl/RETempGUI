# 장비별 요청 큐와 연속 Rabi·SPAM — 2026-12-11

## 실행과 장비 사용

실험 탭, Workflow, 저장된 Queue는 같은 DeviceAPI와 장비 worker FIFO를 사용한다.
같은 장비의 다음 요청은 앞 요청이 끝날 때까지 기다린다. 서로 다른 장비는 독립적으로 실행한다.
같은 물리 장비를 가리키는 별도 worker도 공통 요청 순서를 지킨다.
실험 전체를 예약하는 별도의 공통 실험 큐는 추가하지 않는다.

- FPGA 한 요청: 업로드 → 시퀀서 실행 → FIFO 수집 → 출력 정리.
- DAC 한 요청: 전압 적용 또는 선택한 sequence의 모든 행과 hold → 제어권 해제.
- RF/모터 한 요청: 기존 설정·이동 절차와 해당 readback까지.
- Ion Check: 초기 전압 기록 → 형광 측정 → 필요할 때 EA, EC 순서로 DAC swap → 형광 재측정.
  형광 측정 중에는 DAC를 보유하지 않는다. 실패 시 기존 기준인 실행 시작 전 전압으로 복원한다.
- SPAM 2D와 micromotion: 축 설정, 측정, 복원을 각각 해당 장비에 요청한다.

대기 요청의 조건은 실행별로 보관한다. 같은 종류의 실험을 다시 시작해도 앞 실행의 설정·결과·취소 토큰을 덮어쓰지 않는다.
실험의 Stop은 그 호출자가 시작한 실행을 취소한다. 장비 Cancel/Disconnect는 그 장비의 진행·대기 요청을 취소한다.
이미 전송된 통신은 반환을 기다린다. 시퀀스 내부 정리·실패 복원은 다음 장비 요청 전에 수행한다.
후속 형광 판정에서 실패하여 요청하는 전압 복원은 별도 DAC 요청이다.

정리가 확인된 측정 deadline 초과와 장비 통신 timeout을 구분한다.
정리가 확인되면 독립된 다음 요청을 처리할 수 있다. 통신 단절·응답 불명·복원 실패는 해당 장비를 오류 상태로 두고
대기 요청을 실행하지 않는다. 명시적으로 재연결해야 한다. 장비별 측정 timeout에는 FIFO 대기시간을 포함하지 않는다.
여러 실험이 단계 사이에 같은 장비의 조건을 바꾸는 문제는 사용자 실험 순서로 관리한다.

오븐 자동 포획의 CCD 연동·단일 실행 interlock과 실제 하드웨어 fault/미연결 검사는 유지한다.
물리 핀 이름 변경이나 연결 대상 교체 등 실행 중 객체 자체를 바꾸는 관리 작업도 일반 명령과 구분한다.

## Rabi·SPAM 연속 실행

Rabi는 모든 pulse 시간점과 shots, SPAM은 상태 0 shots → 상태 1 shots를 모든 반복에 걸쳐
FPGA 내부 루프로 실행한다. 측정 프로그램 업로드·시작은 한 번이며 준비·종료 정리 프로그램은 별도다.
냉각·초기화·MW·형광 검출 순서, MW/검출 펄스 폭, AUX 동작은 유지한다.
Ramsey 시퀀서, UART baud rate, FPGA 펌웨어는 변경하지 않는다.

실행 전 검사(단독 실행·Queue 공통, Rabi·SPAM·Ramsey):

시퀀서 1회 실행의 FIFO 행 수가 **1,000행 이하이면 속도 검사만 생략**한다.
1,000행을 초과하면 아래의 냉각+검출 시간 검사를 적용한다. 출력 FIFO 1,024행에 대한 여유를 둔 기준이다.

| 실험 | 시퀀서 1회 실행의 FIFO 행 수 |
| --- | --- |
| Rabi | `N_qubit_control × N_average` |
| SPAM | `2 × N_repeat × N_average` |
| Ramsey | `max_precession_count × N_average` |

    Rabi·SPAM: (T_cool × T_cool_repeat + T_det) × 10 ns >= 3.5 ms × 1행/shot
    Ramsey: (T_cool × T_cool_repeat + T_det × T_det_repeat) × 10 ns >= 3.5 ms × 1행/shot

위 식의 시간 설정은 FPGA clock 단위다. UI의 µs 값으로는 두 실험 모두 `Cooling × Cooling repeats + Detection >= 3500 µs`이다.
1개 PMT와 2개 PMT 모두 shot당 FIFO 1행이다. Rabi·SPAM 모두 냉각시간과 검출시간을 합산하며, 검출시간은 shot당 한 번만 더한다.
Ramsey의 검출 반복은 시간을 늘리지만 FIFO 행 수를 늘리지 않는다. 초기화·MW·자유진화 시간은 합산하지 않는다.
예를 들어 냉각 500 µs × 6회 + 검출 500 µs이면 정확히 3.5ms로 통과한다.
1,000행 초과이며 시간 기준에 미달하면 장비에 명령을 보내기 전에 오류를 반환한다.
SPAM 2D는 축 범위의 네 모서리 조건을 먼저 검사하며, 행 수는 각 좌표의 시퀀서 실행별로 계산한다.
Queue 반복도 별도 실행마다 판단한다. SPAM의 내부 N_repeat는 한 시퀀서 실행 안에 있으므로 합산한다.
Ramsey에는 기존에 없던 속도 검사가 추가되므로 1,000행 초과의 짧은 조건은 실행이 차단될 수 있다.
행 수와 무관하게 기존 nominal timeout 검사와 실행 중 수집 deadline을 유지한다.
Rabi·SPAM의 전체 timeout은 최소 냉각 소요시간보다도 길어야 한다.
1,000행 이하라도 FIFO 수신 시간은 필요하며 timeout을 자동으로 늘리지 않는다.
3.5ms는 현재 통신 조건의 사전 추정 기준이며
PC 장시간 정지나 통신 장애까지 FIFO 무손실을 보장하는 실측 결과는 아니다.
다른 실험의 유한 histogram/buffer 결과에 이 속도 검사를 일괄 적용하지 않는다.

timeout_s는 Rabi·SPAM 모두 전체 acquisition 제한이다. 실제 장비 요청 실행이 시작되어야 시간을 센다.
저장된 Queue와 설정은 계속 열고 편집할 수 있다. 기존 냉각시간·timeout은 자동으로 늘리지 않으므로
실행 전 오류가 나면 해당 항목의 냉각시간·반복 수·검출시간과 전체 timeout을 직접 조정한다.
기본 프로필 파일과 사용자 로컬 설정은 이 변경에서 덮어쓰지 않는다.
공통 run_rabi/run_spam/run_ramsey API를 호출하는 기존 Queue 소스는 다시 만들거나 Python 소스를 다시 불러올 필요가 없다.
직접 옛 시퀀서 구현을 포함하는 사용자 Python 소스는 별도 검토 대상이다. 실행 중인 GUI는 종료 후 재시작한다.

## 데이터와 표시

points.json, analysis.json, 결과 보고서와 Queue 분석 경로는 기존 형태를 유지한다.
중단 시 수신된 원자료와 미완성 point/batch를 보존한다. 완료 여부와 수신 행 수를 별도로 기록한다.
연속 수집 raw_fifo.csv는 configuration.json의 fifo_format=continuous-v1로 식별한다.

| 측정 | PMT 수 | 원시 FIFO 행 |
| --- | --- | --- |
| Rabi | 1 | shot, point, count, 12 |
| Rabi | 2 | point, count1, count2, 13 |
| SPAM | 1 | batch, shot, count, 14+condition |
| SPAM | 2 | batch, count1, count2, 18+condition |

UI 상태·장비 목록·핀 선택은 연결, 요청, 결과, 표시 전환 알림으로 갱신한다.
짧은 시간의 표시 요청은 합치며, Rabi·SPAM live 집계는 모든 완료 데이터를 반영하되 화면 전달을 최대 약 10회/초로 제한한다.
이 제한은 원자료 수집·저장 횟수를 줄이지 않는다.
결과 파일 읽기와 RE fitting은 작업 완료 신호로 반환하고, Queue 결과 파일은 파일 변경 알림으로 다시 읽는다.
입력 자동 저장은 편집 후 debounce 방식이다.
실제 장비 상태 조회는 공통 백그라운드 AutoMonitor가 담당한다. CCD 영상 수신, PID, DAC lease 갱신,
실제 측정 같은 목적상 반복이 필요한 동작은 유지한다.

## 검증 범위

checks의 오프라인 테스트에서 실제 시퀀서 명령 분기와 펄스 폭, 단일/이중 PMT 행 순서,
단독·Queue 공통 실행, 사전 차단, 부분 데이터, 장비 FIFO·취소·복원, UI 이벤트 갱신을 확인한다.
실제 장비 연결, UART 전송률 실측, 전기적 출력 검증은 이 변경 검증에 포함하지 않는다.

2026-12-11 검증 결과: checks 전체 129개 통과. 실제 로컬 설정으로 장비 패널 29개와 실험 슬롯 37개를
offscreen 생성·종료했고, Qt 예외 및 장비 I/O 접수는 0건이었다. 변경한 Python 파일의 구문 검사와
git diff --check도 통과했다. Ramsey sequence, vendor/firmware, config/data 파일은 변경하지 않았다.
