# APT WATCH · 데이터 원천과 복구

2026-12-14 KST · [운영 사이트](https://apt.databrew.co.kr/) · [배포 기록](https://apt.databrew.co.kr/observation.json) · [운영 데이터](https://apt.databrew.co.kr/data.json)

## 운영 경계

| 경로 | 일정과 실행 | 마지막 확인 |
|---|---|---|
| 실거래 | GitHub Actions [deploy.yml](../.github/workflows/deploy.yml) 매일 10:37 KST(UTC 01:37), 대상 경로의 main push, 수동 실행 | [5e94def의 push 실행 49223932864](https://github.com/raspos/apt-watch/actions/runs/49223932864) 배포 후 공개 파일 일치. 12월 14일 13:38:45 원천 기준 454,984건, 분석 437,139건, 2,400구·월 |
| 매도 호가 | Windows `APT_WATCH_Daily_Collection` 매일 09:00, `scripts/run_daily_unattended.py` | 12월 7일 109/110개 단지(99.1%), 11,424건 유지. 반복 429로 원천 접근 보류 |

이번에 확인한 배포 이벤트는 push다. 이후 예약 실행과 수동 실행은 해당 이벤트의 실제 실행 ID와 운영 기록으로 각각 확인한다. 예약 시각은 시작 보장 시각이 아니다. 실거래 투영·배포는 PC 없이 실행되지만 상류 실거래 공개본의 갱신과 로컬 호가 수집은 별도 의존성이다. 실거래 갱신이 호가 조정·괴리·거래활력의 새 관측을 의미하지 않는다.

## 429 진단과 요청 기록

- 12월 10~14일 첫 단지를 마치기 전에 429가 발생했다. 12월 14일 기록 29행의 서로 다른 관측 시각은 23개다. 한 페이지가 문서·스크립트·하위 요청을 함께 발생시킬 수 있다. 기록 행과 개별 요청 수, 단지 수, 실행 횟수는 서로 다르다. 기존 기록으로 전체 요청량, 공급자의 한도, IP 차단 여부 또는 특정 요청이 원인이었는지는 확정할 수 없다.
- [제한 관리 코드](../scripts/naver_rate_limit.py)는 로컬 `data/logs/naver_rate_limits.sqlite3`에 원천 제한(`limits`), 운영자 확인 이력(`resumptions`), 실행별 요청 집계(`request_counts`)를 분리한다. 요청 집계는 계측을 도입한 실행부터 유효하다. 집계가 없으면 미측정으로 남긴다. 원문 URL, 쿠키, 요청 본문, 인증 정보는 운영 보고서에 남기지 않는다.
- 리소스 종류·메서드별 `allowed`는 통과한 요청, `blocked`는 전송 전 중단, `response429`와 `response403`은 각각 관측한 응답이다. 요청과 응답을 합산하지 않는다. 429가 오면 공유 제한으로 추가 요청을 차단한다. 이미 출발한 요청의 응답이 뒤늦게 들어올 수 있다. 제한 종료 코드 76과 기존 403 코드 75를 구분한다.
- `Retry-After`가 있으면 공급자 시각을 적용한다. 이번처럼 헤더가 없으면 다음 06:00 KST를 로컬 하한으로 기록한다. **12월 15일 06시 자동 해제는 없다.** 서로 다른 실행에서 2회 이상 제한되거나 명시적 해제 후 다시 제한되면 `manualResumeRequired=true`, `nextEligibleAt=null`이다. `retryNotBefore`는 가장 이른 검토 시각이다.

읽기 전용 확인은 저장소 루트에서 한다.

```powershell
python scripts/naver_rate_limit.py status
Get-ScheduledTaskInfo -TaskName APT_WATCH_Daily_Collection
```

집계 테이블이 생성된 이후 로컬 DB를 읽기 전용으로 열어 확인한다.

```sql
SELECT run, kind, method, event, total
FROM request_counts
ORDER BY run, kind, method, event
```

## 표본과 대체 원천 비교

| 단지 수 | 기존 용도 | 대체 시 확인할 점 |
|---:|---|---|
| 5,821 | 지번·단지명·기존 공급자 ID 매핑 목록 | 새 사업자의 단지 ID 대응표와 분할·통합 이력, 서울 전역 제공권을 확인한다. 당일 관측 분모로 쓰지 않는다. |
| 375 | 25개 구 × 15개 핵심 후보 | 구별 누락률과 일일 갱신 가능 범위를 비교한다. 과거 설계를 현행 예약으로 취급하지 않는다. |
| 5,446 | 매핑 목록에서 핵심 후보를 뺀 순환 후보 | 순환 관측의 공백과 일별 동일 매물 추적을 분리한다. 연속 호가 조정률에 합치지 않는다. |
| 110 | `data/fixed-110-panel.json` 고정 비교 표본 | 신규 공급자와 먼저 대조할 대상이다. 단지별 매물 수, 중복 제거 기준, 면적·층·호가, 안정적 매물 ID와 관측 시각을 같은 날 비교한다. |

375 + 5,446 = 5,821이다. 110개를 다시 더하지 않는다. 12월 7일 미확인 한 단지의 매물 수는 결측으로 유지한다. 요청 수와 비용은 페이지 수·하위 요청·과금 단위가 검증되기 전까지 단지 수만으로 환산하지 않는다.

| 원천 | 범위와 갱신 주기 | 조건·비용·적용 판단 |
|---|---|---|
| [국토교통부 아파트 매매 실거래가 상세](https://www.data.go.kr/data/15126468/openapi.do) | 법정동 코드 앞 5자리와 계약월 기준 신고 거래. 포털 표기 실시간, 신고 지연·해제와 정정 존재 | 인증키, 무료, 포털상 이용허락 제한 없음. 개발계정 기본 트래픽 10,000. 실거래에는 기존 공개본을 재사용한다. 현재 매물 수와 매도 호가는 제공하지 않는다. |
| [서울 열린데이터광장 부동산 실거래가](https://data.seoul.go.kr/dataList/OA-21275/A/1/datasetView.do) | 서울 신고 거래·취소 정보. 국토부 연계 자료의 최신 갱신일 확인 필요 | 공개 열람 가능. API 키, 적용 라이선스·호출 한도·갱신 지연은 실제 사용 전 확인한다. 같은 계열 신고 건을 중복 합산하지 않는다. |
| [한국부동산원 부동산 통계](https://www.data.go.kr/data/15134761/openapi.do) | 가격·시장 통계. API 갱신과 개별 조사 통계의 주·월별 발표 시점은 다르다. | 공공 API 무료, 인증키와 통계별 이용 조건 확인. 시장 비교에 한정하며 개별 매물 경로를 복원할 수 없다. |
| [NAVER API HUB](https://api.ncloud-docs.com/docs/naver-api-hub-overview) · [네이버페이 매물 제휴 안내](https://help.pay.naver.com/faq/content.help?faqId=17071) | 공개 API 목록에서 해당 단지별 매물·호가의 외부 제공 API를 확인하지 못했다. 매물 제휴 안내는 플랫폼에 자료를 공급하는 방향이다. | [이용정책](https://policy.naver.com/policy/disclaimer.html)과 [제휴 안내](https://developers.naver.com/products/intro/operation/operation.md)를 확인하고 자동 수집·저장·공개 권리를 별도로 문의한다. 공급 주기·가격 미확인, 현재 보류. |
| [아실](https://asil.kr/asil/index.jsp) 등 민간 집계 | 매물 증감 등 화면상 비교 자료. 단지별 ID와 원시 이력 제공 주기 미확인 | 웹 열람과 외부 자동 연동 권한을 구분한다. 공급 계약, 가격, 보존·재배포 허락 확인 전 사용하지 않는다. |
| [리치고 MCP](https://m.richgo.ai/developers/mcp.html) · [사업자 연동](https://m.richgo.ai/developers) | 면적별 매물 가격 범위 등 조회 후보. 주간 추정 가격과 실제 원매물 변동은 다르다. 원매물별 지속 ID·일별 공급은 미확인 | 무료 대화형 조회 안내를 운영용 대량 공급권으로 확대하지 않는다. 사업자 계약·키·견적과 2차 배포권 확인 필요. |

실거래 자료는 체결 이후의 거래다. 현재 매도 호가, 활성 매물 수, 동일 매물의 가격 조정 이력을 대체할 수 없다. 집계형 대안은 검증 후 별도 출처로 분리한다. 원천 전환 시 비교 표본과 통계 단절일을 공개하고 과거값을 덮어쓰지 않는다.

## 제한 해제 절차

1. 자동화 방식, 대상 단지, 요청 한도·주기, 원자료 보관 기간, 파생 집계 공개에 대한 공급자 허가를 확인해 근거와 유효기간을 비공개 운영 기록에 남긴다. 비용 발생, 계약, 표본 확대, 클라우드 이전에는 별도 운영자 승인이 필요하다.
2. 허가 전에는 제한을 유지한다. 재시도 반복, IP·계정 변경, DB 삭제, 과거 실행기 직접 호출로 우회하지 않는다. PC 작업이 시작되더라도 차단 중에는 매물 원천 요청이 없어야 한다.
3. 허가와 운영자 승인이 모두 있고 대기 시각이 지났으며 실행 중인 수집기가 없을 때만 담당자가 `python scripts/naver_rate_limit.py resume --confirm-source-permission`을 사용한다. 이 명령은 승인 사실을 기록한다. 권한 취득·데이터 수집은 별개다. 이후 상태를 다시 읽는다.
4. 승인 범위 안에서 첫 실행을 관찰한다. 다시 429가 발생하면 즉시 중지한다. 단지별 성공·결측, 표본과 매물 ID, 수집일, 집계 및 운영 반영을 대조한 뒤에만 새 기준일을 인정한다. DB 읽기·쓰기 실패나 제한 기한 불명도 운영자 확인 대상으로 둔다.

## 실거래 배포와 검증

1. [서울 아파트 실거래 공개본](https://records.databrew.co.kr/data/meta.json)과 [원본 저장소](https://github.com/raspos/seoul-apartment-tracker)의 기준일을 비교한다. Actions는 원본 main의 확인된 커밋과 `data/meta.json`, `data/months/*.json.gz`를 사용한다. 이 단계에서 매물 원천이나 국토부 API를 다시 호출하지 않는다.
2. [검증 스크립트](../scripts/refresh_trades.py)는 읽기 전용 완료 상태, 모든 구·월 조합, 최근 4개월 100개 조합의 수집 시각이 최종 시각에서 6시간 이내인지, 파일별 실제 건수와 합계를 확인한다. 공개본보다 오래된 기준일, 동일 호가일의 다른 지문, 확정 지표 유실은 배포하지 않는다. 예약 시 실거래 기준 시각이 같으면 `NO_NEW_RELEASE`로 배포를 건너뛴다.
3. 수동 재확인이 필요하면 진행 중인 실행이 없는지 확인하고 [Actions → Deploy to GitHub Pages](https://github.com/raspos/apt-watch/actions/workflows/deploy.yml)에서 Run workflow → main → Run workflow를 선택한다. 호가 수집이나 별도 저장소 설정이 필요한 과거 백업 경로는 호출하지 않는다.
4. 로컬 회귀 검사 `python -m unittest discover -s tests -p "test_refresh_trades.py" -v` 및 `node --check site/app.js`를 확인한다. 배포 시 `index.html`, `databrew-analytics.js`, `data.json`, 생성된 `observation.json`과 만료되지 않은 단일 Pages 아티팩트를 검사한다.
5. 공개 기록의 `run`, `commit`, `trackerCommit`을 해당 실행과 대조한다. `checkedAt`은 확인 시각, `tradeAsOf`와 `listingsAsOf`는 각 원천 기준일이다. 같은 호가일에는 `listingDigest`와 `listingCount`, `complexes`가 이전과 일치해야 한다. 배포 작업은 공개 기록 전체와 실제 운영 파일 SHA-256을 검사한다. HTTP 200만으로 완료 처리하지 않는다.

공개 정적 파일의 일치 여부를 다시 확인하는 읽기 전용 예시다. 일치하더라도 기대한 실행 ID와 기준일은 별도로 대조한다.

```python
import hashlib, json, urllib.request

def read(name):
    url = "https://apt.databrew.co.kr/" + name
    with urllib.request.urlopen(url, timeout=30) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("unexpected publication response")
        return response.read()

receipt = json.loads(read("observation.json"))
if hashlib.sha256(read("data.json")).hexdigest() != receipt["sha256"]:
    raise ValueError("public file digest mismatch")
print(receipt)
```

## 백업과 복구

- 기존 로컬 백업 `data/backups/pre-infra-20261214-145315/`에 `data`, `site`의 파일 1,445개와 상대경로별 SHA-256을 기록한 `manifest.json`이 있다. 과거 백업 시점과 현재 공개 기준일은 다를 수 있다. 원시 매물·SQLite·인증 정보·백업은 Git 및 Pages에 올리지 않는다.
- 복구 전에 수집·배포가 진행 중인지 확인하고 쓰기를 중단한다. 최신 상태를 별도로 보관하며 열린 SQLite는 일관된 백업 기능을 사용한다. 아래 검증과 별도로 격리된 복사본에서 SQLite `PRAGMA integrity_check` 결과가 `ok`인지, 기준일·단지 수와 거래 건수가 맞는지 확인한다.
- 훼손 범위를 확인한 뒤 승인받은 파일만 복원한다. 현재 제한·재개 기록과 최신 관측값을 과거 사본으로 되돌리지 않는다. 원천 제한 상태가 불명확하면 접근을 계속 중지한다. 과거 호가 자료로 새 날짜를 만들지 않는다.
- 검증 오류가 있으면 마지막 정상 공개본을 유지한다. 배포 후 불일치라면 배포 ID·원천 커밋과 공개 파일을 보존하고 Pages 전파 지연과 원본 오류를 구분한다. 정상 버전으로 코드 수정 후 현재 검증된 데이터로 재배포하고 두 기준일과 지문을 대조한다. 복구 과정에서 예약과 수동 실행을 겹치지 않는다.

아래 코드는 해당 백업을 읽어 검증하며 운영 파일을 변경하지 않는다.

```python
from pathlib import Path
import hashlib, json

root = Path("data/backups/pre-infra-20261214-145315").resolve(strict=True)
manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8-sig"))
if len(manifest) != 1445:
    raise ValueError("backup file count mismatch")
for name, expected in manifest.items():
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(name)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != expected:
        raise ValueError(name)
print(len(manifest), "verified")
```

백업 검증 예시는 Python 3.11 이상에서 실행한다. 파일 무결성 확인과 실제 복원 훈련은 별도로 기록한다.
