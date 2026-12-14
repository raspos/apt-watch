"""Collect rendered Naver sale cards for verified Seoul complex mappings."""
import argparse
import json
import re
import sys
import time
from pathlib import Path

from apt_watch import ROOT, now, read_trades, store
from seoul_feed import import_delivery

from naver_compat import price_manwon
from scripts.naver_rate_limit import EXIT_RATE_LIMITED, ORIGIN, SourceLimit


COMPLEX_URL = 'https://fin.land.naver.com/complexes/{complex_no}'


def _rendered_articles_with_fallback(page):
    """Return one record per exact /articles/<number> link in rendered cards with dong and sub-item price fallback."""
    # Naver's CSS-module class names change (ArticleCard-module -> _4rknnG_item on 2026-11-26), so cards are found
    # by structure: a list item holding an /articles/ link whose text carries an exclusive area ("전용").
    # Ad / other-complex carousels have no "전용" text and are skipped.
    return page.locator('li:has(a[href^="/articles/"])').evaluate_all(r"""
    (cards) => {
      const result = [];
      const seen = new Set();
      for (const card of cards) {
        const header = card.innerText || '';
        if (!/전용\s*[0-9.]+/.test(header)) continue;
        const area = header.match(/전용\s*([0-9.]+)/);
        const supply = header.match(/([0-9.]+)[A-Za-z]*\s*㎡\s*\(전용/);
        const floor = header.match(/(저|중|고|[0-9]+)\/([0-9]+)층/);
        const direction = header.match(/(남동향|남서향|북동향|북서향|남향|북향|동향|서향)/);
        const buildingMatch = header.match(/\n\s*([^\n]+?\s+[0-9]+동)\s*\n/) || header.match(/([0-9]+동)/);
        const building = buildingMatch ? buildingMatch[1].trim().split(/\s+/).pop() : null;

        for (const link of card.querySelectorAll('a[href^="/articles/"]')) {
          const match = (link.getAttribute('href') || '').match(/^\/articles\/(\d+)$/);
          if (!match || seen.has(match[1])) continue;
          seen.add(match[1]);

          const item = link.closest('li[class*="ArticleCardSub-module"]') || link.closest('li') || link.closest('div[class*="area-data"]') || card;
          const text = item.innerText || '';

          // Match sale price from item text first, then fallback to card header
          let priceMatch = text.match(/매매\s+([0-9억천만,\s]+)/) || header.match(/매매\s+([0-9억천만,\s]+)/);
          if (!priceMatch) {
            continue;
          }

          const confirmed = text.match(/(?:확인매물|등록)\s+([0-9]{4}\.[0-9]{2}\.[0-9]{2})/);
          const description = text.match(/\"\s*([^\"]+)\s*\"/);

          result.push({
            articleNo: match[1],
            realEstateTypeCode: 'APT',
            tradeTypeCode: 'A1',
            area2: area ? area[1] : null,
            area1: supply ? supply[1] : null,
            floorInfo: floor ? `${floor[1]}/${floor[2]}` : null,
            direction: direction ? direction[1] : null,
            buildingName: building,
            dealOrWarrantPrc: priceMatch ? priceMatch[1].trim() : null,
            articleConfirmDate: confirmed ? confirmed[1].replaceAll('.', '-') : null,
            articleDescription: description ? description[1].trim() : null
          });
        }
      }
      return result;
    }
    """)


ZERO_CONFIRMED = 'ZERO_CONFIRMED: empty-state message on page'
BLOCK_BACKOFF_SEC = (60, 180, 300)   # existing handling for HTTP 403
COMPLEX_BUDGET_SEC = 300


def expand_listing_groups(page, deadline):
    timeout_message = 'Timeout: complex time budget exhausted while expanding listing groups'
    # Locator.all() returns live nth() locators. As expanded buttons disappear,
    # their indices shift, so later clicks can skip groups or wait on missing nodes.
    buttons = page.locator('button[class*="button-expand"]').element_handles()
    print(f'{now()} expanding {len(buttons)} listing groups', flush=True)
    for index, button in enumerate(buttons, 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(timeout_message)
        try:
            if button.is_visible() and button.is_enabled():
                button.click(timeout=max(1, min(5000, int(remaining * 1000))))
                page.wait_for_timeout(120)
        except Exception:
            if time.monotonic() >= deadline:
                raise TimeoutError(timeout_message)
        if index % 10 == 0:
            print(f'{now()} expanded group attempts {index}/{len(buttons)}', flush=True)
    if time.monotonic() >= deadline:
        raise TimeoutError(timeout_message)


def _empty_state(body_txt):
    # The page initially renders "매물 0개 / 로딩중" before its article request
    # completes. A count of zero alone is never evidence of an empty result.
    return not re.search(r'로딩\s*중', body_txt) and bool(re.search(r'매물이\s*없습니다', body_txt))


def wait_for_listing_result(page, deadline):
    remaining_ms = min(60000, int((deadline - time.monotonic()) * 1000))
    if remaining_ms <= 0:
        raise TimeoutError('Timeout: complex time budget exhausted before listing results')
    page.wait_for_function(r"""() => {
      const body = document.body?.innerText || '';
      const cards = [...document.querySelectorAll('li:has(a[href^="/articles/"])')];
      return cards.some(c => /전용\s*[0-9.]+/.test(c.innerText || '')) ||
        (!/로딩\s*중/.test(body) && /매물이\s*없습니다/.test(body));
    }""", timeout=remaining_ms, polling=250)


def zero_sale_note(raw, links, body):
    if re.search(r'로딩\s*중', body):
        raise RuntimeError('ZERO_UNCONFIRMED: listing result is still loading')
    if raw:
        raise RuntimeError('ZERO_UNCONFIRMED: sale cards lack required price/area/floor fields')
    if links:
        return f'ZERO_CONFIRMED: {links} listing link(s) rendered, none for sale'
    raise RuntimeError('ZERO_UNCONFIRMED: no complete sale card rendered')


def collect(page, target):
    deadline = time.monotonic() + COMPLEX_BUDGET_SEC
    blocked = []
    def observe(response):
        if response.status == 403 and response.url.startswith(
            ('https://fin.land.naver.com/', 'https://m.land.naver.com/')
        ) and response.request.resource_type in ('document', 'fetch', 'xhr'):
            blocked.append(response.status)

    page.on('response', observe)
    try:
        url = COMPLEX_URL.format(complex_no=target['complex'])
        page.goto(url, wait_until='domcontentloaded', timeout=30000)
        try:
            tab = page.get_by_role('tab', name='매물').first
            tab.wait_for(timeout=12000)
            tab.click()
        except Exception:
            heading_name = target.get('naver_name', target['name'])
            try:
                page.get_by_role('heading', name=heading_name).first.wait_for(timeout=5000)
            except Exception:
                pass
            try:
                page.get_by_role('tab', name='매물').first.click(timeout=10000)
            except Exception as e_tab:
                body_txt = page.inner_text('body')
                if _empty_state(body_txt):
                    return [], 0, ZERO_CONFIRMED
                raise e_tab

        # Wait for article links to render if listings exist
        # (an ad / nearby-listing carousel also holds /articles/ links and renders first, so wait for a real card)
        wait_for_listing_result(page, deadline)

        # Check total count from tab or body text
        expected = 0
        count_elem = page.locator(r'text=/매물\s*[\d,]+\s*개/').first
        if not count_elem.count():
            # In new UI: "매물\n3\n개"
            m = re.search(r'매물\s*(\d+)\s*개', page.inner_text('body'))
            if m:
                expected = int(m.group(1))
        else:
            m = re.search(r'\d+', count_elem.inner_text().replace(',', ''))
            if m:
                expected = int(m.group())

        # Expand all listing groups
        expand_listing_groups(page, deadline)

        raw = _rendered_articles_with_fallback(page)
        cards = page.locator('li[class*="ArticleCard-module"]')
        represented = len(raw)

        if expected == 0 and not raw:
            # A real empty complex shows an explicit empty-state message. A page that rendered neither
            # listings nor that message is a failed read (it used to be stored as a successful 0).
            if _empty_state(page.inner_text('body')):
                return [], 0, ZERO_CONFIRMED
            raise RuntimeError('ZERO_UNCONFIRMED: page shows neither listings nor an empty-state message')

        if expected > 0 and len(raw) < expected:
            # If partially represented, still accept parsed listings rather than discarding
            pass

        rows = []
        for row in raw:
            price = price_manwon(row['dealOrWarrantPrc'])
            if not price or not row['area2'] or not row['floorInfo']:
                continue
            floor, total = row['floorInfo'].split('/')
            rows.append(dict(article_no=row['articleNo'], asking_price_manwon=price,
                             exclusive_area_m2=float(row['area2']), floor=int(floor) if floor.isdigit() else floor,
                             total_floor=int(total), supply_area_m2=float(row['area1']) if row['area1'] else None,
                             building_name=row['buildingName'], article_confirm_date=row['articleConfirmDate'],
                             dong=target.get('dong'), source='NAVER_BROWSER',
                             article_url='https://fin.land.naver.com/articles/' + row['articleNo']))
        if not rows:
            # Listing cards rendered but none carries a sale (매매) price -> a real zero for sale listings.
            # (The card parser skips non-sale cards, so count the rendered article links directly.)
            links = page.locator('a[href^="/articles/"]').count()
            return [], expected, zero_sale_note(raw, links, page.inner_text('body'))
        return rows, expected, None
    finally:
        page.remove_listener('response', observe)
        if blocked:
            raise PermissionError(f'Naver HTTP {blocked[0]}')


def trade_roster(tracker, mappings):
    _, trades = read_trades(tracker)
    keys = ('district', 'dong', 'jibun', 'name')
    roster = {tuple(row.get(key) for key in keys) for row in trades}
    mapped = {tuple(row.get(key) for key in keys): row for row in mappings}
    if len(mapped) != len(mappings) or not mapped.keys() <= roster:
        raise ValueError('Mappings must match unique trade addresses')
    return [dict(zip(keys, key)) | mapped.get(key, {}) for key in sorted(roster, key=str)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--store', type=Path, default=ROOT / 'data/history.sqlite3')
    parser.add_argument('--district')
    parser.add_argument('--tracker', type=Path)
    parser.add_argument('--write-roster', type=Path)
    parser.add_argument('--channel', default='chrome')
    parser.add_argument('--day', default=now()[:10], help='Observation day (YYYY-MM-DD)')
    parser.add_argument('--resume', action='store_true', help='Skip complexes already successfully collected on the target day')
    parser.add_argument('--source-run')
    parser.add_argument('--pool-worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding='utf-8-sig'))
    if args.write_roster:
        roster = trade_roster(args.tracker, manifest)
        args.write_roster.write_text(json.dumps(roster, ensure_ascii=False), encoding='utf-8')
        print(json.dumps(dict(tradeComplexes=len(roster), mapped=len(manifest),
                              districts=len({row['district'] for row in roster}))))
        return
    from datetime import datetime
    from zoneinfo import ZoneInfo

    day = args.day
    today_kst = datetime.now(ZoneInfo('Asia/Seoul')).date().isoformat()
    if day != today_kst:
        raise ValueError(f"Live observation day must be today ({today_kst}), got {day}")
    limit = SourceLimit(args.source_run)
    if limit.active():
        return EXIT_RATE_LIMITED

    with limit.collection_slot(child=args.pool_worker) as acquired:
        if not acquired:
            print('A Naver collector is already active or the worker is detached.', flush=True)
            return 4
        if limit.active():
            return EXIT_RATE_LIMITED
        try:
            return _run_browser(limit, args, manifest, day)
        finally:
            limit.flush_counts()


def _run_browser(limit, args, manifest, day):
    from datetime import datetime, timezone
    from playwright.sync_api import Error as BrowserError, sync_playwright

    print(f'{now()} starting Playwright driver for day {day}', flush=True)
    with store(args.store) as db, sync_playwright() as playwright:
        print(f'{now()} Playwright driver ready', flush=True)
        import_delivery(db, manifest, [], day, args.district)
        launch_args = ['--no-sandbox']
        browser = None
        for launch_try in range(1, 4):
            try:
                browser = playwright.chromium.launch(channel=args.channel, headless=True, timeout=60000, args=launch_args)
                break
            except Exception as e:
                print(f'{now()} {args.channel} launch failed (try {launch_try}/3): {type(e).__name__}: {str(e)[:300]}', flush=True)
                time.sleep(10 * launch_try)
        if browser is None:
            browser = playwright.chromium.launch(headless=True, timeout=60000, args=launch_args)
        print(f'{now()} browser ready', flush=True)
        try:
            context = browser.new_context(viewport={'width': 1440, 'height': 900}, service_workers='block')
            context.route(ORIGIN, limit.guard_request)
            context.on('response', limit.observe)
            page = context.new_page()
            try:
                page.goto('https://fin.land.naver.com/', wait_until='domcontentloaded', timeout=15000)
                page.wait_for_timeout(1000)
            except Exception:
                pass
            for target in manifest:
                if limit.active():
                    return EXIT_RATE_LIMITED
                if args.district and args.district != target['district']:
                    continue
                key = str(target['complex'])
                if args.resume:
                    existing = db.execute('SELECT success FROM batches WHERE day=? AND complex=?', (day, key)).fetchone()
                    if existing and existing[0] == 1:
                        print(f'{day} skipping already collected complex {key} ({target.get("name")})', flush=True)
                        continue
                observed_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                print(f'{observed_utc} opening complex {key} ({target.get("name")})', flush=True)
                t_start = time.monotonic()
                err_msg = None
                rows, groups, success = [], None, False
                blocked_waits = 0
                attempt = 0
                while attempt < 2:
                    if limit.active():
                        return EXIT_RATE_LIMITED
                    try:
                        rows, groups, err_msg = collect(page, target)   # err_msg = ZERO_CONFIRMED note or None
                        success = True
                        break
                    except PermissionError as error:
                        if limit.active():
                            return EXIT_RATE_LIMITED
                        if blocked_waits < len(BLOCK_BACKOFF_SEC):
                            wait_s = BLOCK_BACKOFF_SEC[blocked_waits]
                            blocked_waits += 1
                            print(f"{now()} {error} on complex {key}; backing off {wait_s}s ({blocked_waits}/{len(BLOCK_BACKOFF_SEC)})", flush=True)
                            page.wait_for_timeout(wait_s * 1000)
                            continue
                        err_msg = str(error)
                        duration_sec = round(time.monotonic() - t_start, 2)
                        import_delivery(db, manifest, [dict(complex=key, observed=observed_utc,
                                        success=False, rows=[])], day, args.district)
                        db.execute('''
                            CREATE TABLE IF NOT EXISTS collection_telemetry (
                                day TEXT, complex TEXT, district TEXT, name TEXT,
                                started_at TEXT, duration_sec REAL, listings_count INTEGER,
                                expected_count INTEGER, success INTEGER, error_message TEXT,
                                PRIMARY KEY(day, complex)
                            )
                        ''')
                        db.execute('INSERT OR REPLACE INTO collection_telemetry VALUES (?,?,?,?,?,?,?,?,?,?)',
                                   (day, key, target.get('district'), target.get('name'), observed_utc, duration_sec, 0, 0, 0, err_msg))
                        print(json.dumps(dict(complex=key, error=str(error))), flush=True)
                        return 75
                    except (ValueError, RuntimeError, TimeoutError, BrowserError) as error:
                        if limit.active():
                            return EXIT_RATE_LIMITED
                        attempt += 1
                        if attempt == 1:
                            print(f"{now()} Retrying complex {key} ({target.get('name')}) after transient error: {error}", flush=True)
                            page.wait_for_timeout(3000)
                            continue
                        rows, groups, success = [], None, False
                        err_msg = str(error)
                        print(json.dumps(dict(complex=key, error=str(error))), flush=True)
                
                if limit.active():
                    return EXIT_RATE_LIMITED
                duration_sec = round(time.monotonic() - t_start, 2)
                batch = dict(complex=key, observed=observed_utc, success=success, rows=rows,
                             expectedCount=len(rows))
                result = import_delivery(db, manifest, [batch], day, args.district)
                
                try:
                    db.execute('''
                        CREATE TABLE IF NOT EXISTS collection_telemetry (
                            day TEXT, complex TEXT, district TEXT, name TEXT,
                            started_at TEXT, duration_sec REAL, listings_count INTEGER,
                            expected_count INTEGER, success INTEGER, error_message TEXT,
                            PRIMARY KEY(day, complex)
                        )
                    ''')
                    db.execute('INSERT OR REPLACE INTO collection_telemetry VALUES (?,?,?,?,?,?,?,?,?,?)',
                               (day, key, target.get('district'), target.get('name'), observed_utc, duration_sec, len(rows), groups or 0, 1 if success else 0, err_msg))
                except Exception as db_err:
                    pass

                print(json.dumps(dict(complex=key, groups=groups, fetched=len(rows),
                                      duration_sec=duration_sec, success=success, **{'coverage': result})), flush=True)
                time.sleep(1)
        finally:
            browser.close()


if __name__ == '__main__':
    raise SystemExit(main())

