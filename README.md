# APT WATCH · 서울 아파트 시장심리지수

[databrew APT WATCH](https://apt.databrew.co.kr/) · [최신 운영 기록](https://apt.databrew.co.kr/observation.json) · [원천·차단·복구 가이드](docs/INFRASTRUCTURE.md)

**2026-12-14 운영 확인(KST)**

| 데이터 | 실제 관측 범위 | 운영 상태 |
|---|---|---|
| 실거래 | 12월 14일 13:38:45 기준 454,984건 중 437,139건 분석. 서울 25개 구 × 96개월 | [Pages 배포 49223932864](https://github.com/raspos/apt-watch/actions/runs/49223932864)에서 운영 파일 대조 완료 |
| 호가 | 12월 7일 고정 110개 중 109개 단지, 11,424건 | 네이버 HTTP 429 반복으로 자동 수집 보류. 원천의 이용 허가와 운영자의 명시적 재개 전까지 마지막 관측값 유지 |

실거래는 매일 10:37 GitHub Actions에서 기존 서울 아파트 실거래 공개본을 검사한다. 호가 수집은 09:00 Windows 작업으로 분리했다. 예약 시각과 실제 관측일을 구별한다. 실거래가 바뀌어도 호가 기반 지표의 기준일은 그대로 유지한다.

```powershell
python scripts/naver_rate_limit.py status
python -m unittest discover -s tests -p "test_refresh_trades.py" -v
```

위 명령은 제한 상태 확인과 로컬 테스트 용도다. 차단 중에는 과거 수집기를 직접 실행하지 않는다.

## 1. 단지 모집단과 관측 표본

| 분류 | 단지 수 | 의미 |
|---|---:|---|
| 매핑 목록 | 5,821 | 주소·단지명과 공급자 단지 ID를 연결한 과거 조사 목록 |
| 핵심 후보 | 375 | 25개 구에서 각 15개를 선정한 설계 표본 |
| 순환 후보 | 5,446 | 매핑 목록에서 핵심 후보를 제외한 잔여 단지 |
| 고정 비교 표본 | 110 | 실제 호가 관측률의 분모. 위 모집단에 더하지 않는다. |

## 2. 3대 핵심 지표 체계

1. **가격괴리지수 (Price Divergence Index)**
   - **정의**: 동일 단지·전용면적·층 구간(저/중/고)의 관측일의 네이버 호가와 최근 90일 국토교통부 실거래 기준가격의 차이율(%).
   - **구분 배지**:
     - `90일 실거래`: 최근 90일 내 동일 그룹 국토부 실거래 3건 이상 확보 (엄격 실측치)
     - `180일 실거래`: 180일 내 실거래 기준 산출 (장기 실측 참고치)
     - `비교자료 부족`: 12개월 내 비교 거래 부재 시 산출 유보
   - **원칙**: 자치구별 표본이 부족한 초기 단계에서는 단일 서울 대표지수로 과장하지 않고 관측한 자치구와 실제 기준일을 분리해 표시한다.

2. **호가조정지수 (Asking Adjustment Index)**
   - **정의**: 매일 연속 관측된 동일 매물 고유 ID를 추적하여 매도인의 가격 인상·인하 행동 비율 측정.
   - **원칙**: 고정 표본과 순환 표본을 혼합하지 않으며, 서로 다른 실제 관측일(Day 1 < Day 2)에 동일 ID가 재관측된 매물만으로 순호가조정률 산출.

3. **거래활력지수 (Transaction Vitality Index)**
   - **정의**: 최근 30일 계약 건수 대비 일평균 관측 매물 수의 비율로 매물 소화력 측정.

---

<details>
<summary>2026년 11월 12일 당시 벤치마크·구성 기록 (폐기된 운영 절차, 실행 금지)</summary>

아래 06시 일정과 실행 명령은 과거 설계 기록이다. 현행 09시 호가 제한과 10시 37분 실거래 경로는 [운영 가이드](docs/INFRASTRUCTURE.md)를 따른다.

## 3. 수집시간 실측 벤치마크

Playwright 헤드리스 브라우저 환경에서 서울 아파트 단지 호가 수집 시간을 실측한 결과는 다음과 같습니다.

* **단지 규모별 실측 소요시간**:
  - 소형 단지 (매물 10건 미만): **6.2초 ~ 7.1초** (평균 6.85초)
  - 중형 단지 (매물 10~50건): **10초 ~ 15초**
  - 대형 랜드마크 단지 (매물 100건 이상): **30초 ~ 35초** (카드 확장 및 다중 그룹 렌더링 대기)
* **모집단 전체 평균 실측치**: **단지당 약 20.1초 ~ 20.3초**
* **순환 주기 계산**:
  - 375개 핵심 단지: 단일 프로세스 실행 시 약 45분~75분 소요 (매일 06:00 KST 고정 실행)
  - 5,446개 순환 단지: 일일 300~500단지 순환 수집 시 **약 11일 ~ 18일 주기**로 서울 전역 1회 완전 순환 관측.

---

## 4. 단일 운영 자동화 아키텍처

로컬 수집부터 외부 사이트 배포까지의 운영 경로는 단 하나의 견고한 파이프라인으로 확정되었습니다.

```mermaid
flowchart LR
    A["Windows 작업 스케줄러<br>(매일 06:00 KST)"] --> B["scripts/daily_operation.py"]
    B --> C["supervise_naver.py<br>(호가 수집 & 원본 스냅샷)"]
    C --> D["SQLite DB 적재<br>(data/history.sqlite3)"]
    D --> E["3대 지표 엔진 계산<br>(apt_watch.py / market_metrics.py)"]
    E --> F["공개 집계 파일 갱신<br>(site/data.json)"]
    F --> G["16개 단위테스트 검증<br>(python -m unittest)"]
    G --> H["Git Auto Commit & Push<br>(origin main)"]
    H --> I["GitHub Actions<br>(deploy.yml)"]
    I --> J["공개 GitHub Pages 배포<br>(raspos.github.io/apt-watch)"]
```

* **보안 및 무결성**:
  - 원시 매물 상세 데이터와 개인 SQLite DB(`history.sqlite3`), 스냅샷은 로컬에만 보존 (`.gitignore` 적용).
  - 외부 깃허브에는 검증된 집계 결과인 `site/data.json`만 안전하게 배포.

---

## 5. 주요 실행 명령어

* **일일 정기 운영 (375개 핵심 단지 수집 + 지표 산출 + Git 푸시)**:
  ```powershell
  python scripts/daily_operation.py
  ```

* **전수 순환 수집기 (5,821개 단지 관리)**:
  ```powershell
  # 핵심 375개 단지 수집
  python scripts/full_universe_runner.py --mode core

  # 미관측 단지 우선 50개 순환 수집
  python scripts/full_universe_runner.py --mode rolling --limit 50

  # 특정 권역 수집 (예: 도심권)
  python scripts/full_universe_runner.py --zone 도심권

  # 특정 자치구 전수 수집 (예: 강남구 11680)
  python scripts/full_universe_runner.py --district 11680
  ```

* **사후 분석 및 대시보드 데이터 재생성**:
  ```powershell
  python scripts/run_post_collection_pipeline.py
  ```

* **단위 테스트 실행**:
  ```powershell
  python -m unittest discover -s tests -v
  ```

</details>
