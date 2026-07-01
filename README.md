# Make Me Rich

사용자가 직접 실행하고 자신의 증권사 및 AI API 키를 연결하는 오픈소스 자율 포트폴리오 관리 프로젝트입니다.

AI는 시장 데이터, 뉴스, 공시, 환율, 컨센서스와 계좌 상태를 분석하여 목표 포트폴리오를 제안합니다. 실제 주문은 AI와 분리된 리스크 엔진의 승인을 받은 경우에만 실행됩니다.

## 기본 원칙

- 셀프호스팅을 기본 배포 방식으로 사용합니다.
- 증권사와 AI API 키는 사용자의 실행 환경 밖으로 전송하지 않습니다.
- AI 모델은 증권사 주문 API를 직접 호출할 수 없습니다.
- 모든 분석, 결정, 승인, 주문 및 체결을 감사 로그에 기록합니다.
- 실전투자보다 모의투자와 섀도 모드를 먼저 사용합니다.
- 사용자는 언제든 신규 주문을 중지할 수 있어야 합니다.

## 목표 범위

- 시장: 국내 및 해외 주식
- 증권사: 한국투자증권 KIS Open API
- AI 제공자: OpenAI API (모델명은 설정 가능)
- 운용 방식: 일 단위 포트폴리오 리밸런싱

## 현재 구현

- KIS OAuth 토큰 발급과 로컬 캐시
- 국내 주식 잔고 읽기
- 거래소별 해외 주식 잔고 읽기
- 계좌 스냅샷 SQLite 저장
- 보유 종목과 수집 이력을 보는 로컬 관리 페이지
- OpenAI Responses API 기반 읽기 전용 섀도 분석
- 계좌 스냅샷과 AI 분석의 로컬 감사 로그
- 모의투자와 실전투자 조회 환경 분리
- 실제 API를 호출하지 않는 단위 테스트

주문, 시장·뉴스·공시 데이터 수집과 목표 포트폴리오 계산은 아직 구현하지 않았습니다.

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

국내 및 KIS 지원 해외 시장의 현재 잔고를 하나의 로컬 SQLite 스냅샷에 저장하고 관리 페이지를 실행합니다. 해외 종목은 시장과 거래 통화가 함께 표시됩니다. 환율을 적용하지 않은 단계이므로 상단 평가금액과 평가손익은 국내 잔고만 나타냅니다.

```powershell
python scripts/kis_check.py snapshot
python scripts/kis_check.py serve
```

브라우저에서 `http://127.0.0.1:8000`을 여세요. 페이지는 저장된 데이터만 읽으며 KIS API를 직접 호출하거나 주문을 제출하지 않습니다.

## OpenAI 섀도 분석

`.env`에 `OPENAI_API_KEY`와 필요하면 `OPENAI_MODEL`을 입력한 뒤 최신 스냅샷을 분석합니다.

```powershell
python scripts/kis_check.py analyze
```

분석은 계좌 스냅샷만 사용하며 주문을 생성하지 않습니다. 기본적으로 30분보다 오래된 스냅샷은 거부합니다. 시장 데이터와 뉴스가 아직 연결되지 않았으므로 자료가 부족하면 `hold`로 기록합니다.

계좌 스냅샷 수집과 섀도 분석을 한 번에 실행하려면 다음 명령을 사용합니다. 이때 보유 종목의 KIS 현재가, 전일 대비, 거래량과 수집 시각을 분석 입력에 추가합니다.

```powershell
python scripts/kis_check.py shadow-run
```

이 명령도 읽기 전용이며 KIS 주문 API를 호출하지 않습니다.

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

기본 정책은 `config/risk-policy.example.toml`이며 위반이 있으면 종료 코드 2와 위반 목록을 반환합니다. 계획, 정책 해시와 검사 결과는 SQLite 감사 로그에 저장됩니다. 이 명령은 증권사나 OpenAI API를 호출하지 않습니다.

## 연구 컨텍스트

뉴스, 환율, 컨센서스, 공시와 시장 요약은 출처 URL과 기준 시각을 포함하는 공통 JSON 형식으로 적재합니다.

```powershell
python scripts/kis_check.py context-import --context-file config/research-context.example.json
```

허용 카테고리는 `market`, `news`, `fx`, `consensus`, `filing`이며 출처나 시간대가 없는 항목은 저장하지 않습니다.
최신 컨텍스트가 있으면 `analyze`와 `shadow-run` 입력에 포함되며 기본 120분보다 오래된 데이터는 분석 전에 거부합니다.

## 권장 실행 주기

| 작업 | 초기 기본값 |
| --- | --- |
| 계좌 및 주문 상태 확인 | 1분 |
| 가격 감시 | 1분 |
| 뉴스 수집 | 10분 |
| 전체 포트폴리오 판단 | 거래일 1회 |
| 정규 리밸런싱 | 거래일 최대 1회 |
| 리스크 검사 | 모든 주문 직전 및 1분마다 |

## 개발 단계

1. 데이터 수집과 읽기 전용 계좌 연동
2. 결정 근거 및 포트폴리오 대시보드
3. 과거 데이터 백테스트
4. 주문 없는 섀도 운용
5. 모의투자 자동 주문
6. 소액 실전투자
7. 운용 안정화와 데이터 소스 확장

## 안전 및 법적 고지

이 프로젝트는 투자 권유, 투자 자문 또는 수익을 보장하는 서비스가 아닙니다. 소프트웨어 사용과 주문 결과에 대한 책임은 실행하는 사용자에게 있습니다. 오픈소스 공개가 금융 관련 법률, 증권사 약관 또는 데이터 라이선스 의무를 자동으로 면제하지는 않습니다.

실전투자 기능은 기본적으로 비활성화하며 사용자가 명시적으로 활성화해야 합니다.

자세한 시스템 설계는 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)를 참고하세요.
