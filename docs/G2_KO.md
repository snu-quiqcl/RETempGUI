# g2: CW correlation / continuous HOM

실험 → **g2**에서 연결된 FPGA와 검출 입력 두 개를 선택합니다.
공통 FPGA 닉네임 `PMTA` 역할은 D1, `PMTC` 역할은 D2입니다.
두 역할에는 서로 다른 stopwatch 입력을 지정해야 합니다.
새 탭의 입력은 처음에 미지정이며, 물리 핀을 자동 추측하지 않습니다.

이 탭은 AOM, 편광, 레이저 출력 설정을 포함하지 않습니다.
실행·중단 시 기존 출력 레지스터와 수동/시퀀서 모드 선택을 유지합니다.
광학 조건은 사용자가 구성하고, 같은 수집 방식으로 단일광원 g² 또는
continuous HOM coincidence 분포를 측정합니다.

## 수집 흐름

1. 고정된 시퀀서를 한 번 업로드합니다.
2. 배치 시작마다 레지스터와 histogram 메모리를 초기화합니다.
3. D1/D2 stopwatch를 함께 reset하고 같은 명령에서 start합니다.
4. 검출 창이 지난 뒤 완료 플래그와 두 timestamp를 읽습니다.
5. 두 검출이 모두 유효하면 `t(D2) - t(D1)`을 1.25 ns bin에 누적합니다.
6. 무검출 trial도 포함해 지정한 trial 수를 채우고 histogram과 계수를 전송합니다.
7. PC에서 배치 검증·누적·저장을 반복합니다.

sequencer clock은 10 ns, stopwatch bin은 1.25 ns입니다.
수용 timestamp 범위는 두 검출기에 동일하게 `[10 ns, 10 ns + W)`를 사용합니다.
앞의 10 ns는 arm 직후 구간을 제외하는 guard이며 W에 포함되지 않습니다.
완료 플래그가 없거나 이 범위 밖인 이벤트는 유효 검출로 세지 않습니다.
허용되는 시간차 bin 중심은 `-range`부터 `+range`까지 양 끝을 포함합니다.

현재 FPGA stopwatch 방식은 각 창의 **첫 이벤트**를 읽습니다.
모든 photon을 time-tag하는 연속 수집은 아니며 trial 사이와 FIFO 전송 사이에는
dead time이 있습니다. `유효 검출 창 합계 = 완료 trials × W`는 실제 벽시계 시간이
아닙니다. 표시한 첫 검출률은 유효 occupied gates / 검출 창 합계입니다.
한 창 안의 여러 검출은 분리하지 않습니다.

배치당 최대 60,000 trials로 16-bit FPGA 계수의 overflow를 방지하고,
PC에서는 배치를 더해 더 큰 총계수를 보존합니다. 무검출로 인해
측정이 끝나지 않는 상황을 피하도록 coincidence 수 대신 trial 수로 종료합니다.

## 정규화와 중앙 분석

동일한 유한 gate에서 무상관 coincidence의 기대 분포는
`E(τ) = 1 - |τ| / W`에 비례합니다. 이 보정은 낮은 gate 점유율의
근사이며 first-hit pileup을 제거하지 않습니다. D1/D2 점유율 중 하나라도
5%를 넘으면 UI에 확인 메시지가 표시됩니다. 5%는 정밀도 보증이 아닙니다.

사용자가 정한 `baseline_min_ns ≤ |τ| ≤ range_ns`를 기준 구간으로 씁니다.
그 구간에서 실제 상관이 충분히 사라졌는지 실험 조건에 맞게 선택해야 합니다.
기준 counts를 B, 해당 bin들의 E 합을 EB라 하면 `N = B / EB`입니다.
각 bin의 정규화 값은 `counts(τ) / (N E(τ))`입니다.

중앙 위치는 τ₀, 중앙 폭은 홀수 bin 수 × 1.25 ns입니다.
중앙 counts C, 중앙 E 합 EC에 대해 `gcenter = C / (N EC)`를 표시합니다.
이는 유한 구간의 overlap 가중 평균이며 무한히 좁은 τ=0 값을 뜻하지 않습니다.
그래프 표시 bin을 병합해도 중앙 분석은 원래 bin으로 계산합니다.

입력 `a`는 별도로 측정한 단일광원의 **동일한 중앙 구간** antibunching 값입니다.
두 광원의 값이 다르면 그 평균을 사용합니다. 균형 입력과 이상적인 50:50 BS를
가정하여 `μeff = 1 + a - 2 gcenter`를 계산합니다.
μ는 간섭항의 overlap 계수이며, 진폭 overlap 정의에서는 그 절댓값의 제곱입니다.
이 식의 물리적 해석은 해당 HOM 광학 구성에서만 적용됩니다.
단순 단일광원 HBT 측정의 μ 숫자를 indistinguishability로 해석하지 않습니다.

μeff는 시간 bin, 검출기 응답, 배경 및 입력 불균형 영향을 포함합니다.
직교편광 reference 측정·응답함수 deconvolution·배경 보정은 구현하지 않습니다.
따라서 intrinsic indistinguishability의 독립적 추출이나 확정적인 visibility와는
구별해서 사용해야 합니다. 0–1 밖의 추정값도 통계·모델 진단을 위해 그대로 표시합니다.

오차 막대는 a를 고정한 독립 Poisson 계수의 근사 1σ입니다.
`σg = gcenter sqrt(1/C + 1/B)`, `σμ = 2 σg`를 사용합니다.
기준 counts가 0이면 g²·μ를 계산하지 않습니다. 중앙 counts만 0이면 점추정은
표시하되 Gaussian 오차를 0으로 표시하지 않습니다. a의 오차와 시스템 오차는
이 통계 오차에 포함되지 않습니다.

## 저장과 중단

- 기본 결과 위치: `labremote/data/g2/날짜/FPGA별명/측정폴더`.
- `results.json`: 수집·분석 설정, 누적 원시 histogram, 계수, 분석 결과, 종료 상태.
- `raw_fifo.csv`: 받은 FIFO frame. 잘못되거나 미완료인 frame도 진단용으로 보존.
- `batches.jsonl`: 검증을 통과한 완료 배치 journal.
- `histogram.csv`, `g2.png`: 최종 분석 표와 그림.
- `fpga_mapping.json`, `source/`: 실제 매핑 snapshot 및 실행 코드 사본과 hash.

중단 버튼은 FPGA STOP을 확인한 뒤 **완료·검증된 배치만** 누적 결과로 저장합니다.
진행 중이던 배치의 일부 FIFO는 원시 파일에 남지만 누적 histogram에 넣지 않습니다.
STOP 확인 실패는 정상 중단으로 보고하지 않습니다.
프로세스 강제 종료 후 `running` 상태의 결과를 열면 journal의 완료 배치를 복구하며
`interrupted`로 표시합니다. 기존 수집을 이어서 실행하는 기능은 없습니다.

수집 중 중앙 분석 설정을 변경해도 자동 저장 결과는 시작 시 고정한 분석 설정을
기록합니다. **현재 분석 저장**으로 화면의 새 분석 설정·데이터·출처를 별도 JSON에
저장합니다. `결과 열기`는 acquisition `results.json`을 읽습니다.
불러온 결과의 입력 매핑은 현재 FPGA의 수집 설정을 덮어쓰지 않습니다.

Queue는 g2 수집 설정과 FPGA 매핑을 동결하여 실행합니다. 개별 실행의 파일과
그림은 저장하며, 서로 다른 Queue 실행을 합산한 g2 그룹 분석은 제공하지 않습니다.

## 검증

`python -m unittest discover -s checks -p test_g2.py -v`

vendor 명령 IR 모의 실행, gate/시간차 경계, 무검출 종료, 60,000 trial overflow,
FIFO 검증, 정규화·μ 오차, 중단·timeout·STOP 실패, 실제 worker 경로의 가상 장치,
저장/복구, Qt UI 및 Queue 매핑을 검사합니다. 물리 FPGA에서의 시간응답·효율과
실제 광학 신호를 사용한 검증은 별도로 필요합니다.
