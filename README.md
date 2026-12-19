# Make Me Rich

한국투자증권 KIS Open API와 로컬 AI(Ollama)를 연결해 목표 포트폴리오를 제안받고, 사용자가 승인한 주문만 모의투자 계좌에 내는 셀프호스팅 포트폴리오 관리 도구입니다.

> **AI 개발 실험 프로젝트입니다.**
> 이 저장소는 "AI 코딩 에이전트만으로 실제로 동작하는 프로그램을 어디까지 만들 수 있는가"를 확인하려고 진행한 개인 프로젝트입니다. 코드, 테스트, 문서는 **100% AI가 작성했습니다.** 사람은 요구사항과 방향을 정하고 결과를 확인하는 역할만 맡았고, 코드를 직접 고치지 않았습니다. 에이전트에게 준 작업 규칙은 [CLAUDE.md](CLAUDE.md)에 남아 있습니다.
>
> - 개발 기간: 2026-06 ~ 2026-08
> - 규모: Python 약 1만 2천 줄, 웹 대시보드(순수 JS·CSS) 약 3천 8백 줄, `unittest` 테스트 616개
> - 상태: **개발을 마쳤으며 더 이상 유지보수하지 않습니다.**

## 기본 원칙

- 셀프호스팅이 기본입니다. 증권사 인증 정보와 분석 입력은 사용자의 실행 환경 밖으로 나가지 않습니다.
- AI 모델은 증권사 주문 API를 직접 호출할 수 없습니다.
- AI 제안은 AI와 분리된 리스크 엔진 검사와 사용자의 명시적 승인을 모두 통과해야 주문이 됩니다.
- 모든 분석, 결정, 승인, 주문 및 체결을 로컬 감사 로그에 기록합니다.
- 주문 제출은 KIS **모의투자**에서만 동작합니다. 실계좌(`KIS_ENV=live`)는 잔고 조회만 허용하고 주문·취소는 코드에서 차단합니다.
- 사용자는 언제든 신규 주문을 중지할 수 있습니다.

## 주요 기능

- KIS OAuth 토큰 발급과 로컬 캐시, 국내·해외 주식 잔고 조회
- 계좌 스냅샷 SQLite 저장, 통화별 원액과 원화 환산을 함께 보여주는 로컬 관리 페이지
- Ollama 구조화 출력 기반 목표 포트폴리오 제안(현재 보유 종목과 KRX 후보군 범위)
- 한국은행 ECOS 공식 경제통계 수집과 출처가 확인된 연구 컨텍스트의 AI 입력 연결
- 종목·국가·통화 집중도, 현금 비중, 회전율, 시세 신선도를 검사하는 결정론적 리스크 엔진
- 승인 → 주문 초안 → 리스크 재검사 → 정규장 모의주문 제출 → 체결 대조로 이어지는 주문 흐름
- 실제 API를 호출하지 않는 단위 테스트

신규 매수 후보는 모두 KRX 종목이며, 해외 자산은 KRX에 상장된 해외 지수·채권 ETF로 담습니다. 해외 주문은 제출하지 않습니다. 자세한 이유와 동작은 [동작 상세](docs/OPERATIONS.md)에 있습니다.

## 의사결정 파이프라인

```text
시장·환율·경제지표 수집
        |
        v
AI 분석과 목표 수량 제안 (Ollama)
        |
        v
독립 리스크 엔진 검증  --(위반 시 사유를 AI에 되돌려 최대 8회 수정)
        |
        v
사용자 승인 → 주문 초안 → 리스크 재검사
        |
        v
정규장 모의주문 제출 (제출 직전 가격 범위 재확인)
        |
        v
체결 대조와 감사 로그
```

## 저장소 구조

```text
make-me-rich/
├── start_make_me_rich.bat      # Windows 원클릭 런처 (.venv 준비 후 앱 실행)
├── .env.example                # KIS·Ollama·ECOS 설정 예시
├── config/                     # 리스크 정책·후보군·공식 자료 설정 예시 (*.example.toml)
├── docs/
│   ├── ARCHITECTURE.md         # 컴포넌트와 주문 상태 머신
│   ├── OPERATIONS.md           # 기능별 동작 상세
│   ├── EXTERNAL_API_POLICY.md  # 외부 API 데이터 경계와 호출 정책
│   └── RELEASE_CHECKLIST.md    # 자동 검증 범위와 정규장 수동 검증 절차
├── scripts/
│   ├── launch_app.py           # 런처가 호출하는 앱 진입점
│   ├── kis_check.py            # KIS 토큰 발급 확인
│   └── windows/ensure_venv.bat
├── src/make_me_rich/
│   ├── cli.py                  # 앱 실행, 계획 생성 흐름
│   ├── dashboard.py            # http.server 기반 관리 페이지 API
│   ├── web/                    # 대시보드 HTML·JS·CSS
│   ├── kis.py                  # KIS Open API 클라이언트
│   ├── ollama_client.py        # 로컬 Ollama 분석
│   ├── risk.py                 # 리스크 엔진
│   ├── execution.py            # 주문 초안·실행 승인
│   ├── order_submission.py     # 모의주문 제출
│   ├── reconciliation.py       # 체결 대조
│   ├── storage.py              # SQLite 저장소와 감사 로그
│   └── ...                     # 시세, 공식 자료, 후보군, 주문 정리, 모니터
└── tests/                      # unittest (외부 호출은 모두 mock)
```

## 시작하기

요구 사항은 Python 3.11 이상입니다. 런타임 의존성이 없어 표준 라이브러리만 사용합니다.

1. 설정 파일을 만들고 KIS **모의투자** 앱 키, 앱 시크릿, 계좌번호 앞 8자리를 입력합니다.

   ```powershell
   Copy-Item .env.example .env
   ```

2. 토큰 발급으로 연결을 확인합니다. 주문은 제출하지 않습니다.

   ```powershell
   python scripts/kis_check.py token
   ```

3. [Ollama](https://ollama.com/download)를 설치하고 기본 모델을 내려받습니다. 기본 모델은 8GB VRAM을 고려한 `qwen3:8b`이며 `.env`의 `OLLAMA_MODEL`로 바꿀 수 있습니다. 보안을 위해 로컬 HTTP 주소만 허용합니다.

   ```powershell
   ollama pull qwen3:8b
   ```

4. (선택) ECOS 경제통계를 쓰려면 [한국은행 ECOS](https://ecos.bok.or.kr/) 인증키를 `.env`의 `ECOS_API_KEY`에 넣고 `config/official-research.example.toml`을 `config/official-research.toml`로 복사합니다.

5. `start_make_me_rich.bat`을 실행합니다. `.venv`가 없으면 만들고, 관리 페이지(`http://127.0.0.1:8765/`)를 브라우저 새 창으로 엽니다. 다른 포트는 `set MMR_PORT=8770`으로 지정합니다. Windows가 아니면 `PYTHONPATH=src python -m make_me_rich run --port 8765`로 실행할 수 있습니다(`--port` 기본값은 8000).

관리 페이지에서 `계좌 동기화` → `새 주문 계획` → 계획 확인 후 승인 순서로 사용합니다. 앱이 실행 중일 때만 주문이 전송되므로, 주문하려는 시장의 정규장 시간에 앱을 켜 두어야 합니다.

`config/risk-policy.toml`, `config/universe.toml`은 없으면 예시 파일에서 만들어지거나 기본값을 쓰며, `.env`, `.cache/`, `data/`의 SQLite DB와 함께 Git에서 제외됩니다.

## 테스트

테스트는 실제 KIS, Ollama, ECOS API를 호출하지 않습니다.

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

## 문서

- [동작 상세](docs/OPERATIONS.md): 계획 생성, 승인, 주문 제출, 체결 대조, 실행 주기
- [아키텍처](docs/ARCHITECTURE.md): 컴포넌트 구성과 주문 상태 머신
- [외부 API 정책](docs/EXTERNAL_API_POLICY.md): 외부로 전송되는 데이터와 호출 제한
- [출시 전 검증 체크리스트](docs/RELEASE_CHECKLIST.md): 자동 검증 범위와 정규장 수동 검증 절차

## 안전 및 법적 고지

이 프로젝트는 투자 권유, 투자 자문 또는 수익을 보장하는 서비스가 아닙니다. 소프트웨어 사용과 주문 결과에 대한 책임은 실행하는 사용자에게 있습니다. 오픈소스 공개가 금융 관련 법률, 증권사 약관 또는 데이터 라이선스 의무를 자동으로 면제하지는 않습니다.

AI가 작성한 코드이며 유지보수되지 않으므로, 실제 자금이 걸린 환경에서 사용하지 마세요. 실계좌 주문 제출과 취소는 지원하지 않으며 코드에서 차단합니다.
