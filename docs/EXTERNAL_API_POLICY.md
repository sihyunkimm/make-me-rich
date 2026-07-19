# 외부 API 정책

마지막 확인일: 2026-07-04

이 문서는 프로젝트가 사용하는 외부 API의 데이터 경계와 호출 정책을 기록합니다. 제공자의 정책은 변경될 수 있으므로 실전 운용 전 공식 문서를 다시 확인해야 합니다.

## 공통 원칙

- API 키, 계좌번호 및 토큰은 `.env`와 `.cache`에만 두고 Git에 포함하지 않습니다.
- 오류 메시지, 연구 컨텍스트 및 감사 로그에 API 키나 접근 토큰을 저장하지 않습니다.
- 공식 API만 호출하며 기사 본문이나 웹페이지를 스크래핑하지 않습니다.
- 동일 계정의 수집 프로세스는 하나만 실행합니다. 여러 프로세스의 요청은 제공자별 계정 단위 제한에 합산될 수 있습니다.

## 한국투자증권 KIS Open API

- 사용자의 App Key, App Secret 및 계좌로 공식 REST API를 호출합니다.
- 모의투자는 요청 시작 간격을 최소 1.05초, 실전투자는 최소 0.12초로 제한합니다. 토큰은 로컬에서 재사용해 불필요한 재발급을 피합니다.
- 계좌 및 시세 데이터는 로컬 SQLite와 로컬 Ollama 분석 입력에만 사용합니다. KIS 원천 데이터를 제3자에게 재배포하는 서비스는 프로젝트 범위가 아닙니다.
- 공식 기준: [KIS 호출 유량 안내](https://apiportal.koreainvestment.com/community/10000000-0000-0011-0000-000000000001/post/d0d1a83f-6f8d-4437-9700-6d26702fd989)

## Ollama 로컬 API

- 계좌 스냅샷, 보유 종목, 평가금액 및 연구 컨텍스트는 `localhost`의 Ollama API에만 전달하며 외부 AI 제공자에게 전송하지 않습니다.
- 프로젝트 설정은 `http`와 `127.0.0.1`, `localhost`, `::1` 조합만 허용합니다. 원격 Ollama 서버는 지원하지 않습니다.
- 기본 모델 `qwen3:8b`는 로컬 컴퓨터에서 실행하며 API 키나 사용량 기반 요금이 없습니다.
- 금융 활동의 고위험 결정을 사람 검토 없이 자동화하지 않습니다. AI는 목표 수량과 허용 가격 변동률을 제안할 수 있지만 주문 후보 확정에는 사용자의 최종 승인 버튼 입력이 필요합니다.
- 사용자는 관리 페이지의 신규 주문 스위치로 실행 승인과 주문 제출을 즉시 중지할 수 있습니다.
- 공식 기준: [Ollama API](https://docs.ollama.com/api/introduction), [Ollama 인증](https://docs.ollama.com/api/authentication), [qwen3:8b 모델](https://ollama.com/library/qwen3:8b)

## 한국은행 ECOS

- 발급받은 인증키를 공식 `StatisticSearch` URL 형식에 따라 전송합니다.
- 인증키가 포함된 요청 URL은 로그나 연구 출처 URL로 저장하지 않습니다.
- 설정된 소수의 통계만 예약 실행 시 한 번씩 조회합니다. 발급 화면에 표시되는 최신 허용량이 더 낮다면 설정 항목 수와 실행 주기를 줄여야 합니다.
- 공식 기준: [한국은행 ECOS](https://ecos.bok.or.kr/)

## 금융감독원 OpenDART

- 개인 또는 기업에 발급된 인증키를 제3자와 공유하지 않습니다.
- 인증키가 포함된 API URL은 저장하지 않고 결과에는 공식 공시 뷰어 링크만 남깁니다.
- 기본 허용량은 일반적으로 일 20,000건이지만 제공자가 별도로 조정할 수 있습니다. 현재 설계는 추적 회사별 예약 실행 1회만 사용합니다.
- 공식 기준: [OpenDART 이용약관](https://opendart.fss.or.kr/intro/terms.do), [개발 가이드](https://opendart.fss.or.kr/guide/main.do)

## 미국 SEC EDGAR

- API 키나 계정 없이 `data.sec.gov`의 공개 Submissions API를 사용합니다.
- `User-Agent`는 `make-me-rich 연락이메일`처럼 프로젝트 또는 조직 이름과 실제 연락 가능한 이메일로 구성합니다. 본명을 요구하는 형식이 아닙니다.
- 요청 시작 간격을 최소 0.11초로 제한해 초당 10건 미만을 유지합니다.
- 정부 작성 콘텐츠와 공개 EDGAR 공시는 접근 및 재사용이 가능하며, 프로젝트에는 짧은 사실 요약과 공식 원문 링크만 저장합니다.
- 공식 기준: [EDGAR API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces), [개발자 리소스](https://www.sec.gov/about/developer-resources), [Webmaster FAQ](https://www.sec.gov/about/webmaster-frequently-asked-questions)
