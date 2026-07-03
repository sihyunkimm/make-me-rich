# Make Me Rich

사용자가 직접 실행하고 자신의 증권사 계정과 로컬 AI를 연결하는 오픈소스 자율 포트폴리오 관리 프로젝트입니다.

AI는 시장 데이터, 뉴스, 공시, 환율, 컨센서스와 계좌 상태를 분석하여 목표 포트폴리오를 제안합니다. 실제 주문은 AI와 분리된 리스크 엔진 검사와 사용자의 명시적 승인을 모두 통과한 경우에만 실행하는 것을 원칙으로 합니다.

## 기본 원칙

- 셀프호스팅을 기본 배포 방식으로 사용합니다.
- 증권사 인증 정보와 분석 입력은 사용자의 실행 환경 밖으로 전송하지 않습니다.
- AI 모델은 증권사 주문 API를 직접 호출할 수 없습니다.
- AI 제안은 사용자의 명시적 승인 없이 주문으로 변환되지 않습니다.
- 모든 분석, 결정, 승인, 주문 및 체결을 감사 로그에 기록합니다.
- 실전투자보다 모의투자와 섀도 모드를 먼저 사용합니다.
- 사용자는 언제든 신규 주문을 중지할 수 있어야 합니다.

## 목표 범위

- 시장: 국내 및 해외 주식
- 증권사: 한국투자증권 KIS Open API
- AI 제공자: 로컬 Ollama (`qwen3:8b`, 모델명은 설정 가능)
- 운용 방식: 일 단위 포트폴리오 리밸런싱

## 현재 구현

- KIS OAuth 토큰 발급과 로컬 캐시
- 국내 주식 잔고 읽기
- 거래소별 해외 주식 잔고 읽기
- 계좌 스냅샷 SQLite 저장
- 보유 종목과 수집 이력을 보는 로컬 관리 페이지
- Ollama 구조화 출력 기반 읽기 전용 섀도 분석
- 출처가 확인된 연구 컨텍스트 적재와 AI 입력 연결
- 한국은행 ECOS·금융감독원 OpenDART·미국 SEC EDGAR 공식 데이터 수집
- 현재 보유 종목과 설정된 후보군 범위의 출처 기반 목표 포트폴리오 제안
- 목표 제안의 집중도·현금·시세 신선도 사전 리스크 검사
- 섀도 실행 성공·실패 단계 기록과 평일 예약 실행
- 계좌 스냅샷과 AI 분석의 로컬 감사 로그
- 모의투자와 실전투자 조회 환경 분리
- 실제 API를 호출하지 않는 단위 테스트

신규 투자 종목은 사용자가 설정한 후보군으로 제한합니다. 승인된 제안의 모의주문 제출과 국내·해외 체결 대조를 지원하며, 실계좌 주문은 아직 지원하지 않습니다.

## KIS 연결 확인

요구 사항은 Python 3.11 이상입니다. 아래 테스트는 토큰 발급과 국내 주식 잔고 조회만 수행하며 주문을 제출하지 않습니다.

```powershell
Copy-Item .env.example .env
# .env에 KIS 모의투자 앱 키, 앱 시크릿, 계좌번호 앞 8자리를 입력
python scripts/kis_check.py token
python scripts/kis_check.py balance
python scripts/kis_check.py overseas-balance --exchange NASD --currency USD
```

기본값은 모의투자(`KIS_ENV=paper`)입니다. 실전 계좌의 읽기 전용 연결을 확인할 때만 `KIS_ENV=live`와 실전용 키를 사용하세요. 토큰은 재발급 제한을 피하기 위해 `.cache/kis_token_*.json`에 저장되며 Git에서 제외됩니다.

해외 잔고는 KIS 거래소 코드와 거래 통화를 지정합니다. 미국 모의투자는 `NASD`, `NYSE`, `AMEX`를 각각 조회해야 합니다.

## 계좌 스냅샷과 관리 페이지

국내 및 KIS 지원 해외 시장의 현재 잔고를 하나의 로컬 SQLite 스냅샷에 저장하고 관리 페이지를 실행합니다. 해외 종목은 시장과 거래 통화가 함께 표시됩니다. 상단 평가금액과 평가손익은 KIS 해외 체결기준현재잔고의 원화 요약을 사용해 국내·해외를 합산하며, 국내·해외 금액도 스냅샷에 별도로 보존합니다.

```powershell
python scripts/kis_check.py snapshot
python scripts/kis_check.py serve
```

브라우저에서 `http://127.0.0.1:8000`을 여세요. `화면 새로고침`은 저장된 데이터만 다시 읽고, `계좌 동기화`는 KIS 국내·해외 잔고를 읽어 새 스냅샷으로 저장합니다. 두 기능 모두 주문을 제출하지 않습니다.

## Ollama 섀도 분석

먼저 [Ollama](https://ollama.com/download)를 설치하고 로컬 모델을 한 번 내려받습니다. 기본 모델은 8GB VRAM 환경을 고려한 `qwen3:8b`이며 API 키나 사용료가 없습니다.

```powershell
ollama pull qwen3:8b
```

Ollama가 실행 중인 상태에서 최신 스냅샷을 분석합니다. 기본 로컬 주소와 모델을 바꾸려면 `.env`의 `OLLAMA_BASE_URL`, `OLLAMA_MODEL`을 수정할 수 있으며, 보안을 위해 로컬 HTTP 주소만 허용합니다.

```powershell
python scripts/kis_check.py analyze
```

분석은 계좌 스냅샷과 저장된 연구 컨텍스트를 사용하며 주문을 생성하지 않습니다. 기본적으로 30분보다 오래된 스냅샷은 거부합니다. 자료가 부족하면 `hold`로 기록하고, 근거가 충분할 때만 현재 보유 종목 또는 설정된 후보군 범위에서 목표 비중을 제안합니다.

보유 주식이 없는 현금 100% 계좌는 최초 포트폴리오 구성 대상으로 처리합니다. `config/universe.toml`이 있으면 `analyze`가 최초 1회 전체 섀도 수집으로 전환해 후보 종목의 KIS 시세와 공식 연구 자료를 갱신합니다. AI는 리스크 정책의 종목·국가·통화·현금·일일 회전율 한도 안에서 첫 목표 비중을 제안하며, 보유 종목이 없다는 이유만으로 `hold`하지 않습니다. 후보별 시세나 출처가 부족할 때만 현금 유지 결정을 내립니다.

리스크 검사를 통과한 목표 포트폴리오를 관리 페이지에서 승인하면 제안이 불변 기록으로 고정되고 지정가 주문 초안이 생성됩니다. 해외 주문 수량은 KIS 현지가격과 구조화된 ECOS 원화 환율을 결합해 계산합니다. 해당 통화의 환율 설정이 없으면 환율을 추측하지 않고 초안을 `BLOCKED`로 기록합니다.

주문 초안은 거래일 누적 주문 수와 회전율, 당일 손실, 전체 스냅샷 고점 대비 낙폭, 지정가 여부를 다시 검사합니다. 이 검사를 통과한 최신 초안만 관리 페이지에서 별도로 `주문 실행 승인`할 수 있습니다. 실행 승인 시 중복 방지 키가 고정된 내부 주문 레코드를 `RISK_APPROVED` 상태로 생성하고 타임라인에 표시합니다. 브로커 주문번호와 제출 시각은 비어 있으며 KIS 주문 API를 호출하지 않습니다.

실행 승인된 내부 주문을 KIS 모의계좌에 제출하려면 다음 명령을 사용합니다. `KIS_ENV=paper`에서만 동작하며 지정가 주문만 제출합니다. 전송 전 `SUBMITTING`, 성공 시 `SUBMITTED`, 응답이 불확실하면 재시도하지 않고 `UNKNOWN`으로 기록합니다.

관리 페이지 상단의 `신규 주문` 스위치를 끄면 새 실행 승인과 `paper-submit`이 모두 차단됩니다. 체결 대조 같은 읽기 전용 작업은 계속 가능하며, 스위치 변경은 감사 로그에 남습니다.

제출 도중 프로세스가 중단되어 `SUBMITTING` 상태가 5분 이상 지속되면 다음 체결 대조에서 `UNKNOWN`으로 격리합니다. `SUBMITTING` 또는 `UNKNOWN` 주문이 남아 있는 동안에는 중복 주문 위험을 막기 위해 추가 실행 승인과 제출을 거부합니다.

```powershell
python scripts/kis_check.py paper-submit
```

제출된 모의주문의 체결 상태를 KIS와 대조하려면 다음 명령을 사용합니다. 국내는 주문번호 조회를 사용하고, 주문번호 필터를 지원하지 않는 해외 모의계좌는 조회 결과에서 주문번호와 종목을 함께 대조합니다. 일치하지 않는 주문은 추측해 갱신하지 않으며 자동 재주문도 하지 않습니다.

```powershell
python scripts/kis_check.py paper-reconcile
```

같은 읽기 전용 체결 대조는 관리 페이지의 `체결 동기화` 버튼으로도 실행할 수 있습니다. 대조할 제출 주문이 없으면 KIS 주문내역 API를 호출하지 않습니다.

계좌 스냅샷 수집과 섀도 분석을 한 번에 실행하려면 다음 명령을 사용합니다. 이때 보유 종목의 KIS 현재가, 전일 대비, 거래량과 수집 시각을 분석 입력에 추가합니다.

```powershell
python scripts/kis_check.py shadow-run
```

이 명령도 읽기 전용이며 KIS 주문 API를 호출하지 않습니다.

AI가 검토할 종목은 `config/universe.example.toml` 형식으로 `config/universe.toml`에 설정합니다. 후보군의 KIS 현재가와 ECOS 원화 환산을 주문 없이 확인하려면 다음 명령을 사용합니다.

```powershell
python scripts/kis_check.py universe-check
```

후보군에 없는 신규 종목은 AI 응답 검증 단계에서 거부됩니다.
목표 비중 제안이 있으면 독립 리스크 엔진이 종목·국가·통화 집중도, 현금 비중, 시세 신선도와 출처를 자동 검사합니다. 이 결과는 주문 승인이 아니라 주문 계획 전 단계의 사전 검사입니다.

## 섀도 스케줄러

평일 지정 시각에 `shadow-run`을 자동 실행하려면 예시 설정을 복사한 뒤 스케줄러를 실행합니다. 기본 예시는 `Asia/Seoul` 기준 평일 09:10 하루 1회이며 주문을 제출하지 않습니다.

```powershell
Copy-Item config/schedule.example.toml config/schedule.toml
python scripts/kis_check.py schedule
```

`schedule` 프로세스가 실행 중일 때만 예약 작업이 동작합니다. 관리 페이지는 설정된 실행 시각과 다음 예정 시각, 각 실행의 성공·실패 단계를 표시합니다. 동일한 스케줄러 프로세스에서는 같은 예약 분에 한 번만 실행합니다.

단위 테스트는 실제 API를 호출하지 않습니다.

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

## 계획된 의사결정 파이프라인

```text
시장/뉴스/공시 수집
        |
        v
AI 분석 및 투자 가설 생성
        |
        v
목표 포트폴리오 계산
        |
        v
독립 리스크 엔진 검증
        |
        v
주문 계획 생성 및 실행
        |
        v
체결 대조 및 감사 로그
```

## 리스크 정책 검사

AI와 분리된 결정론적 리스크 엔진은 목표 비중, 현금, 국가·통화 집중도, 회전율, 손실, 시세 신선도와 주문 유형을 검사합니다.

```powershell
python scripts/kis_check.py risk-check --plan config/risk-plan.example.json
```

기본 정책은 `config/risk-policy.example.toml`이며 위반이 있으면 종료 코드 2와 위반 목록을 반환합니다. 계획, 정책 해시와 검사 결과는 SQLite 감사 로그에 저장됩니다. 이 명령은 증권사나 Ollama API를 호출하지 않습니다.

## 연구 컨텍스트

뉴스, 환율, 컨센서스, 공시와 시장 요약은 출처 URL과 기준 시각을 포함하는 공통 JSON 형식으로 적재합니다.

```powershell
python scripts/kis_check.py context-import --context-file config/research-context.example.json
```

허용 카테고리는 `market`, `news`, `fx`, `consensus`, `filing`이며 출처나 시간대가 없는 항목은 저장하지 않습니다.
최신 컨텍스트가 있으면 `analyze`와 `shadow-run` 입력에 포함되며 기본 120분보다 오래된 데이터는 분석 전에 거부합니다.

### 공식 데이터 자동 수집

기사 본문 스크래핑이나 불명확한 뉴스 집계를 사용하지 않고 기관이 제공하는 공식 API의 경제통계와 공시 사실만 수집합니다.

1. [한국은행 ECOS](https://ecos.bok.or.kr/)에서 인증키를 발급받아 `.env`의 `ECOS_API_KEY`에 입력합니다.
2. [금융감독원 OpenDART](https://opendart.fss.or.kr/)에서 인증키를 발급받아 `.env`의 `DART_API_KEY`에 입력합니다.
3. SEC는 API 키가 없지만 공식 호출 정책에 따라 `.env`의 `SEC_USER_AGENT`를 `프로젝트명 연락이메일` 형식으로 설정합니다. 본명이 아니라 요청 주체를 식별할 프로젝트 또는 조직 이름을 사용합니다.
4. 예시 설정을 복사하고 추적할 통계·회사만 남긴 뒤 수집합니다.

```powershell
Copy-Item config/official-research.example.toml config/official-research.toml
python scripts/kis_check.py official-collect
```

`config/official-research.toml`이 있으면 `shadow-run`과 스케줄러가 분석 전에 자동 수집합니다. ECOS 통계·항목 코드는 ECOS 통계검색에서 확인해야 하며, 환율 시계열에는 `currency`, `base_currency`, `quote_unit`을 함께 설정해야 주문 수량 계산에 사용할 수 있습니다. 국내 종목은 OpenDART 고유번호, 미국 종목은 SEC CIK가 필요합니다. 로컬 설정 파일과 API 키는 Git에서 제외됩니다.

저장하는 내용은 짧은 사실 요약, 기준 시각, 종목 코드와 공식 원문 링크입니다. 공시 본문을 복제하지 않으며 무료 공식 출처가 아닌 뉴스 기사와 증권사 컨센서스는 포함하지 않습니다. 각 API의 약관과 호출 제한은 사용자가 발급 시 동의한 최신 조건을 따릅니다.

외부로 전송되는 데이터, 호출 제한 및 자동 주문 경계에 대한 검토 결과는 [외부 API 정책](docs/EXTERNAL_API_POLICY.md)에 정리되어 있습니다.

## 권장 실행 주기

| 작업 | 초기 기본값 |
| --- | --- |
| 계좌 및 주문 상태 확인 | 1분 |
| 가격 감시 | 1분 |
| 뉴스 수집 | 10분 |
| 전체 포트폴리오 판단 | 거래일 1회 |
| 정규 리밸런싱 | 거래일 최대 1회 |
| 리스크 검사 | 모든 주문 직전 및 1분마다 |

AI 분석과 무관하게 계좌 스냅샷과 모의주문 체결 상태만 60초마다 확인하려면 모니터를 실행합니다. 각 사이클은 운용 기록에 남고 주문을 제출하지 않습니다.

```powershell
python scripts/kis_check.py monitor
```

설정과 연결을 한 번만 검증하려면 `--once`를 사용합니다.

```powershell
python scripts/kis_check.py monitor --once
```

## 개발 단계

1. 데이터 수집과 읽기 전용 계좌 연동
2. 결정 근거 및 포트폴리오 대시보드
3. 과거 데이터 백테스트
4. 주문 없는 섀도 운용
5. 사용자 승인 기반 모의투자 주문
6. 소액 실전투자
7. 운용 안정화와 데이터 소스 확장

## 안전 및 법적 고지

이 프로젝트는 투자 권유, 투자 자문 또는 수익을 보장하는 서비스가 아닙니다. 소프트웨어 사용과 주문 결과에 대한 책임은 실행하는 사용자에게 있습니다. 오픈소스 공개가 금융 관련 법률, 증권사 약관 또는 데이터 라이선스 의무를 자동으로 면제하지는 않습니다.

실전투자 기능은 기본적으로 비활성화하며 사용자가 명시적으로 활성화해야 합니다.

자세한 시스템 설계는 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)를 참고하세요.
