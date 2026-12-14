"""Rebuild only the existing monthly series from the same tracker export.

The public checkout is never copied into site/. No network request to a
listing provider, no ingestion into trade_versions and no change to vintages.
"""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from apt_watch import DISTRICTS, month_range, now, price_indices, withhold_recent_seoul
from price_models import apply_validated_model

KST = ZoneInfo("Asia/Seoul")
BASE = "https://apt.databrew.co.kr/"
LOCKED = ("asking", "market", "observability", "negoIndex", "dataChangeLog")
INPUTS = "district dong jibun name area floor price day cancelled".split()


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def moment(v):
    dt = datetime.fromisoformat(v)
    require(dt.tzinfo and dt <= datetime.now(KST) + timedelta(minutes=3), "invalid source timestamp")
    return dt.astimezone(KST)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(d):
    return digest(json.dumps([d[k] for k in LOCKED], sort_keys=True, allow_nan=False).encode())


def read_coverage(meta):
    require(meta["running"] is False and meta["readOnly"] is True, "incomplete tracker export")
    coverage = {}
    for x in meta["coverage"]:
        pair = x["district"], x["month"]
        require(pair not in coverage and pair[0] in DISTRICTS and re.fullmatch(r"20\d{2}(0[1-9]|1[012])", pair[1]),
                "unknown or duplicate district-month")
        require(type(x["count"]) is int and x["count"] >= 0, "invalid source count")
        stamp = moment(x["fetched"])
        coverage[pair] = (stamp.isoformat(), x["count"])
    latest = moment(meta["asOf"])
    today = latest.date()
    months = list(month_range(today.strftime("%Y%m")))
    require(set(coverage) == {(d, m) for d in DISTRICTS for m in months}, "missing Seoul partition")
    require(max(v[0] for v in coverage.values()) == latest.isoformat(), "source timestamp mismatch")
    # Require all refreshed partitions, even when the delayed feed has zero trades.
    for district in DISTRICTS:
        for m in months[-4:]:
            require(latest - moment(coverage[district, m][0]) <= timedelta(hours=6), "partial recent source window")
    return coverage, months


def read_rows(root, coverage, months):
    for month in months:
        path = root / "months" / (month[:4] + "-" + month[4:] + ".json.gz")
        require(not path.is_symlink() and path.resolve().is_relative_to(root.resolve()), "unexpected input")
        with gzip.open(path) as f:
            rows = json.load(f)
        counts = Counter()
        for r in rows:
            district = r["district"]
            require(type(r["cancelled"]) is bool and district in DISTRICTS and
                    date.fromisoformat(r["day"]).strftime("%Y%m") == month, "unexpected trade schema")
            counts[district] += 1
            yield {k:r[k] for k in INPUTS}
        require(all(counts[d] == coverage[d, month][1] for d in DISTRICTS), "incomplete district month " + month)


def check_site(doc):
    require(doc["version"] == "stratum-month-fixed-effects-v1" and
            doc["publicationRule"] == "provisional-seoul-min-100-v1", "model mismatch")
    require(0 < doc["eligibleTrades"] <= doc["raw"] and set(doc["series"]) == {"all", *DISTRICTS}, "invalid totals")
    require(all(len(v)*25 == doc["districtMonths"] for v in doc["series"].values()), "missing series")
    require(doc["asking"]["successes"] > 0 and doc["asking"]["listings"] > 0, "missing listing snapshot")
    day = moment(doc["asking"]["lastSuccess"]).date().isoformat()
    require(day == doc["market"]["day"] == doc["observability"]["asOf"], "mixed listing dates")
    return day


def check_release(source, release):
    before = check_site(source)
    require(check_site(release) == before and fingerprint(source) == fingerprint(release), "listing series changed")
    require(moment(release["asOf"]) >= moment(source["asOf"]), "trade rollback")
    require(release["districtMonths"] >= source["districtMonths"] and
            release["eligibleTrades"] >= source["eligibleTrades"] * .98, "unexpected coverage drop")
    for district, series in release["series"].items():
        previous = source["series"][district]
        for old, new in zip(previous, series):
            require(old["month"] == new["month"], "shifted series")
            if old["index"] is not None and not old["provisional"]:
                require(new["index"] is not None, "lost confirmed estimate")
    return before


def read_live(name="data.json"):
    # Public static artifacts only. Never call the listing provider.
    request = urllib.request.Request(BASE + name, headers={"Cache-Control":"no-cache"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=30) as r:
                require(r.geturl() == BASE + name and r.status == 200, "unexpected publication response")
                return r.read(8_000_000)
        except urllib.error.HTTPError as e:
            if attempt or e.code not in (502, 503, 504) or e.headers.get("Retry-After"):
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt:
                raise
        time.sleep(3)


def ledger_contract(tracker, meta, *, check_live=True):
    ledger = meta.get('ledger')
    require(isinstance(ledger,dict) and ledger.get('version') == 1 and
            ledger.get('source') == 'MOLIT-15126468' and ledger.get('slots') == 100 and
            ledger.get('status') in ('CHANGED','BASELINE') and
            re.fullmatch(r'\d+',str(ledger.get('run'))), "unsupported ledger")
    require(ledger['count']==sum(x['count'] for x in meta['coverage']), "source count mismatch")
    files = {}
    for month in month_range(meta['snapshotDate'][:7].replace('-','')):
        key = month[:4]+'-'+month[4:]+'.json.gz'
        path = tracker/'months'/key
        require(path.is_file() and not path.is_symlink(), "missing month")
        files[key] = digest(path.read_bytes())
    checksum = digest(json.dumps(files,sort_keys=True,separators=(',',':')).encode())
    require(ledger['files'] == files and ledger['sha256'] == checksum, "ledger digest mismatch")
    if check_live:
        url = "https://records.databrew.co.kr/data/meta.json"
        with urllib.request.urlopen(url, timeout=25) as response:
            require(response.status==200 and response.geturl()==url and
                    json.loads(response.read(1000000))==meta,"public tracker has not converged")
    return ledger


def prepare(tracker, site, source_commit, live=None):
    source = json.loads((site/"data.json").read_bytes())
    listing_day = check_site(source)
    meta = json.loads((tracker/"meta.json").read_bytes())
    coverage, months = read_coverage(meta)
    contract = ledger_contract(tracker,meta,check_live=live is not None)
    latest = moment(meta["asOf"])
    require(re.fullmatch("[0-9a-f]{40}",source_commit), "unpinned source")
    if live is not None:
        require(latest >= moment(live["asOf"]) and listing_day >= check_site(live), "public snapshot is newer")
        if listing_day == check_site(live):
            require(fingerprint(source) == fingerprint(live), "different bundle for same listing date")
    require(latest >= moment(source["asOf"]), "tracker behind checked-in source")
    if live is not None and latest == moment(live["asOf"]) and listing_day == check_site(live):
        # Reuse the publicly validated trade projection on UI-only releases.
        check_release(source, live)
        data = live
    elif latest == moment(source["asOf"]):
        data = source
    else:
        rows = list(read_rows(tracker, coverage, months))
        trade = price_indices(coverage, rows)
        trade["calculatedAt"] = now()
        apply_validated_model(trade, rows)
        withhold_recent_seoul(trade)
        data = {**source, **trade}
    check_release(source, data)
    require(data["raw"] == sum(n for _,n in coverage.values()), "ledger count mismatch")
    require(data["districtMonths"] == len(coverage), "rollup mismatch")
    payload = json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
    receipt = dict(schema=1, tradeAsOf=data["asOf"], listingsAsOf=listing_day,
                   listingCount=data["asking"]["listings"], complexes=data["asking"]["successes"],
                   raw=data["raw"], eligible=data["eligibleTrades"], districtMonths=data["districtMonths"],
                   ledgerSha256=contract["sha256"], ledgerVersion=contract["version"],
                   trackerRun=contract["run"], trackerCommit=source_commit, listingDigest=fingerprint(data), sha256=digest(payload),
                   checkedAt=now(), run=os.environ.get("GITHUB_RUN_ID"), commit=os.environ.get("GITHUB_SHA"))
    (site/"data.json").write_bytes(payload)
    (site/"observation.json").write_text(json.dumps(receipt,ensure_ascii=False), encoding="utf8")
    print(json.dumps(receipt))


def verify(site):
    expected = json.loads((site/"observation.json").read_bytes())
    for delay in (0, 12, 30, 60, 120, 240):
        time.sleep(delay)
        # Only cache propagation is polled. Never retry a denied request.
        receipt = json.loads(read_live("observation.json"))
        if receipt == expected and digest(read_live()) == expected["sha256"]:
            print("Verified published receipt and complete data.json", expected["sha256"])
            return
    raise ValueError("Published data did not converge")


if __name__=="__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--tracker",type=Path)
    arg.add_argument("--site",type=Path,default=ROOT/"site")
    arg.add_argument("--ref")
    arg.add_argument("--verify",action="store_true")
    arg.add_argument("--offline",action="store_true")
    args=arg.parse_args()
    if args.verify:
        verify(args.site)
    else:
        if args.offline and args.site.resolve() == (ROOT/"site").resolve():
            raise ValueError("offline builds must use a throwaway output folder")
        live = None if args.offline else json.loads(read_live())
        meta = json.loads((args.tracker/"meta.json").read_bytes())
        if (os.getenv("GITHUB_EVENT_NAME") in ("schedule","workflow_dispatch") and live and
                moment(meta["asOf"]) == moment(live["asOf"]) and os.getenv("GITHUB_OUTPUT") and
                json.loads(read_live("observation.json")).get('ledgerSha256')==meta["ledger"]["sha256"]):
            ledger_contract(args.tracker,meta)
            check_site(live)
            with open(os.environ["GITHUB_OUTPUT"],"a") as out:
                print("publish=false",file=out)
            print("NO_NEW_RELEASE: same trade snapshot, no publication")
        else:
            prepare(args.tracker,args.site,args.ref,live)
