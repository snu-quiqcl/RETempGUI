# RE batch 시작 전 Ion Check

RE with flip mirror / RE without flip mirror의 실험 탭과 Queue 항목 편집에서
`매 batch 시작 전 Ion Check`를 사용할 수 있다. 사용 체크와 EA/EC별 검사시간(µs),
threshold를 설정한다. 이 값은 herald 후 qubit state detection 조건과 독립적이다.
기존 설정·저장 Queue에는 이 옵션이 없으므로 기본적으로 비활성 상태로 읽는다.
사용자가 검사값을 입력하기 전에는 활성 상태로 실행하거나 저장할 수 없다.
기존 Queue의 항목 편집에서 옵션과 값을 넣으면 된다. 표준 RE wrapper의 Python
소스를 다시 불러올 필요는 없지만 실행 중인 앱에는 변경된 Python 코드가 로드되어야 한다.

각 batch의 기존 메모리·레지스터 초기화 이후, RE excitation 이전에 FPGA 내부에서 수행한다.

1. EA: 369A와 7GA1/7GA2 ON, 369B/369C/7GC1/7GC2 OFF.
2. EA 합산값이 threshold를 **초과**하면 EC 검사로 진행한다. 같으면 미통과다.
3. EC: 369C와 7GC1/7GC2 ON, 369A/369B/7GA1/7GA2 OFF.
4. EC도 통과하면 기존 cooling/collection 경로를 복원하고 RE를 실행한다.

두 검사는 기존 형광 검출 역할 **PMTFA/PMTFC**에 연결된 PMT 두 개를 함께 세고 합산한다.
검사 중과 검사 사이에는 MW, 2G, AOMM, 지정된 AUX를 OFF로 유지한다.
채널 전환 후 기존 `AOM OFF wait`를 적용한다. AUX 전용 안정화 시간은 추가하지 않는다.
with mirror는 검사 전에 기존 fluorescence 위치(CCD_EC=1/CCD_EA=0)로 전환하고
기존 mirror settling만큼 기다린다. 통과 후에는 기존 collection 위치와 대기를 적용한다.
without mirror는 CCD 출력을 변경하지 않는다. baud rate와 FPGA 펌웨어는 바꾸지 않는다.

어느 검사든 미통과하면 FPGA에서 즉시 기존 cleanup 출력을 적용하고 종료한다.
EA 미통과 시 EC는 측정하지 않는다. 이후 호스트의 기존 최종 cleanup 확인도 수행한다.
해당 RE 실행의 나머지 batch를 시작하지 않고 Queue의 다음 항목으로 넘어간다.
예: Batches=10에서 세 번째 batch의 검사가 미통과하면 1·2번 데이터는 보존하고,
3번은 검사 기록만 남기며, 4~10번은 실행하지 않는다. Queue 그룹의 이후 반복은 유지한다.
여기서는 swap이나 재검사를 수행하지 않으며 후속 별도 Ion Check 항목이 담당한다.

이 동작은 예상된 조기 종료이므로 새로운 Queue 실패정책을 추가하지 않는다.
정리가 확인된 실행 결과는 `status=completed`, `outcome=ion_check_failed`,
`terminated_early=true`와 명시적인 `reason`을 남겨 기존 stop/skip_iteration 정책에서도
다음 항목을 실행한다. `completed`는 실행과 정리가 끝났다는 뜻이며 검사 통과를 뜻하지 않는다.
통신 오류, 비정상 FIFO, 사용자 중단, cleanup 실패는 기존 오류/중단 정책을 따른다.
특히 cleanup 실패나 확인되지 않은 통신 상태에서 다음 항목을 자동 실행하지 않는다.

`results.json`에는 설정과 실제 매핑, batch별 `ion_check.measurements.EA/EC`의 PMT1/2,
합산 count, 검사시간, threshold, 통과 여부 및 실패 챔버를 저장한다. 미측정 EC는 null이다.
`ion_check_received_at`은 시간대가 포함된 PC 수신 시각이며 정확한 FPGA 검출 시각은 아니다.
파일의 batch 번호는 기존처럼 0부터, 화면의 이유 문구는 1부터 표시한다.
미통과 batch는 `status=ion_check_failed`, `actual_trials=0`이며 RE 통계에 포함하지 않는다.
이전 완료 batch의 원자료·분석은 보존하고 Queue Monitor에도 조기 종료 이유를 표시한다.

검사를 켰을 때만 기존 RE FIFO 앞에 세 행을 추가한다.
`[EA PMT1, EA PMT2, EA 판정, 102]`, `[EC PMT1, EC PMT2, EC 판정, 103]`,
`[버전 1, 미통과 코드, 0, 104]` 순서다. 판정은 0=미측정/1=통과/2=미통과,
코드는 0=모두 통과/1=EA/2=EC다. 미통과 시에는 이 세 행만 전송한다.
통과 시 기존 with mirror 163행 / without mirror 164행이 이어진다.
호스트는 합산값·판정·행 개수를 검증한다. 검사 비활성 상태의 opcode와 기존 FIFO는 유지한다.
합산 비교는 두 16비트 counter의 합(최대 131070)을 유지한다.

검증: FPGA bytecode 모의 실행, 실제 acquisition·standalone API·저장 Queue 실행 경로에
모의 장비를 연결한 테스트를 사용한다. 실제 광학 경로, 전압, TTL 타이밍은 장비에서 확인해야 한다.
