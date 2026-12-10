# Ion Check

GUI 재시작 후 FPGA 실험 창의 **Ion Check** 탭에서 사용합니다. 단독 실행과 Queue는 같은 API와 측정·복원 경로를 사용합니다.

- **PMT 입력 1/2**: 두 입력을 합산하거나 입력 1만 사용합니다. 같은 물리 입력을 중복 선택할 수 없습니다.
- **Laser A/B/C**: 각 역할의 AOM 출력을 선택합니다. 기존 7GA/7GC, 2G 및 MW 매핑을 유지합니다.
- **1회 측정**: 자동 swap OFF이면 형광 측정 한 번입니다. ON이면 최초 측정 후 필요할 때 최대 한 번의 swap/재확인을 수행합니다. 즉 `측정 → (swap → 측정)`이며 ion loss는 DAC 명령 없이 재측정합니다.
- **최대 N회 재확인**: 최초 측정에 더해 최대 N회의 재확인을 수행합니다. 정상 판정이면 즉시 끝냅니다. 재확인마다 EA/EC swap 후보를 선택하고 해당 DAC sequence 완료 후 형광을 다시 측정합니다. 둘 다 후보이면 EA → EC → 재측정을 한 회로 셉니다.
- **자동 DAC swap**: EA/EC별 DAC와 sequence 파일을 지정합니다. 선택한 sequence의 사본을 실행 설정에 보존하므로 DAC 창에 현재 열린 sequence나 원본 파일의 이후 편집에 의존하지 않습니다. Queue 항목 편집에서도 같은 설정을 사용합니다.

밝음은 `count >= threshold`입니다. 판정 테스트와 자동 swap은 A/B/C threshold가 모두 필요합니다. 단순 측정은 threshold 없이도 가능합니다. B가 어둡고 A/C가 밝아야 정상 판정이며, 통신 성공만으로 실험이 정상 판정되는 것은 아닙니다.

측정 시퀀스의 처음과 마지막에는 선택한 A/B/C 레이저와 7GA/7GC를 켜고, 2G/MW 및 PMT counter를 끕니다. 검출은 B → A+7GA → C+7GC 순서이며 해당 단계의 출력 조합만 사용합니다. 종료·중단·오류 정리도 B를 포함한 같은 냉각 상태를 요청합니다. 선택하지 않은 AOM에는 명령을 보내지 않습니다. 정리 완료는 시퀀서 실행 완료이며 물리 출력 readback을 뜻하지 않습니다.

DAC 전압은 Ion Check 실행 시작 시 snapshot을 읽습니다. 전체 실험 동안 DAC를 예약하지 않고, snapshot 읽기·swap sequence·실패 복원 각각을 해당 DAC의 FIFO 요청으로 처리합니다. 서버 제어권은 해당 요청 실행 중에만 유지하며 sequence hold 중 갱신은 백엔드가 담당합니다. UI 갱신이나 heartbeat는 swap 실행 조건이 아닙니다.

실패·중단·최종 비정상 판정이면 실제로 변경한 DAC를 시작 snapshot의 전압으로 한 번에 apply합니다. DAC sequence 안에서 실패하면 같은 요청 안에서 복원을 먼저 시도한 뒤 다음 대기 요청으로 넘어갑니다. 복원이나 통신 상태가 불명확하면 해당 장비의 다음 요청을 차단하고 명시적 재연결을 요구합니다. 자세한 공통 정책은 [장비 FIFO 안내](DEVICE_FIFO_AND_CONTINUOUS_ACQUISITION_KO.md)를 참고합니다.

각 실행 폴더에 configuration.json, samples.json, result.json, dac.json과 실행 소스 정보를 보존합니다. 결과에는 최초 측정·재확인 횟수, 판정, 사용 sequence, DAC 시작값 및 복원 결과를 기록합니다. PMT 합계의 16-bit 덧셈 overflow는 오류로 처리하지만 개별 PMT counter 자체의 wrap은 검출하지 않습니다.

설정 schema_version=3을 사용하며 v1/v2 설정도 읽습니다. 이전 max_attempts는 최초 측정을 포함하므로 max_rechecks=max_attempts-1로 이전하고 자동 swap은 기본 OFF입니다. 기존 공통 API를 호출하는 저장된 Queue Python 소스는 다시 불러오지 않아도 새 실행부를 사용합니다. 자체 측정 구현이 내장된 별도 구형 소스는 자동 교체되지 않습니다. 탭 설정 변경은 이미 저장한 Queue 설정 사본을 바꾸지 않습니다.

자동 테스트는 모의 FPGA/DAC로 수행합니다. 실제 장비 연결 및 전기적 출력 검증은 별도입니다.
