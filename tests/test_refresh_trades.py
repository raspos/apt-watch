import copy
import json
import unittest
from datetime import date
from unittest.mock import patch
from urllib.error import HTTPError
from scripts import refresh_trades as rt


class TradeRefresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = json.loads((rt.ROOT/"site/data.json").read_bytes())

    def test_listing_components_are_immutable(self):
        rt.check_release(self.source,self.source)
        for k in rt.LOCKED:
            change = copy.deepcopy(self.source)
            if isinstance(change[k],dict):
                change[k]["unexpected"]=True
            else:
                change[k].append({})
            with self.assertRaises(ValueError):
                rt.check_release(self.source,change)

    def test_reject_rollback_and_coverage_drop(self):
        for change in (dict(asOf="2020-01-01T00:00:00+09:00"), dict(eligibleTrades=1)):
            with self.assertRaises(ValueError):
                rt.check_release(self.source, {**self.source,**change})

    def test_require_unique_complete_and_fresh_partitions(self):
        t="2019-04-18T10:20:30+09:00"
        rows=[dict(district=d,month=m,count=0,fetched=t) for d in rt.DISTRICTS for m in rt.month_range("201904")]
        meta=dict(running=False,readOnly=True,coverage=rows,asOf=t)
        self.assertEqual(len(rt.read_coverage(meta)[0]),100)
        for bad in (rows[1:], rows+[rows[0]], [{**rows[0],"fetched":"2019-04-01T12:35:21+09:00"}]+rows[1:]):
            with self.assertRaises(ValueError):
                rt.read_coverage({**meta,"coverage":bad})

    def test_ledger_contract_rejects_changed_files(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"months").mkdir()
            path=root/"months"/"2019-01.json.gz"
            path.write_bytes(b"approved")
            files={path.name:rt.digest(path.read_bytes())}
            ledger=dict(source="MOLIT-15126468",run="22",version=1,status="CHANGED",slots=100,count=3,files=files,
                        sha256=rt.digest(json.dumps(files,separators=(",",":")).encode()))
            meta=dict(ledger=ledger,snapshotDate="2019-01-03",coverage=[dict(count=3)])
            self.assertEqual(rt.ledger_contract(root,meta,check_live=False),ledger)
            path.write_bytes(b"altered")
            with self.assertRaises(ValueError):rt.ledger_contract(root,meta,check_live=False)

    def test_never_retry_access_or_quota_errors(self):
        for code in (401,403,404,429):
            with patch.object(rt.urllib.request,"urlopen",side_effect=HTTPError("",code,"",{},None)) as op:
                with self.assertRaises(HTTPError):
                    rt.read_live()
                self.assertEqual(op.call_count,1)
