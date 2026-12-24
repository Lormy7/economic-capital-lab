"""Independent arithmetic, source files, invariants and integration boundaries."""

import copy
import io
import json
import math
import random
import tempfile
import unittest
from pathlib import Path
from capital import analytics, curves, data, generator, store
from capital.engine import engine

ROOT = Path(__file__).resolve().parents[1]
FIXINGS = [{"date": "2024-01-01", "rate": 0.08}, {"date": "2026-01-01", "rate": 0.99}]


def trade(**patch):
    return data.normalize(
        {
            "deal_id": "A",
            "report_dttm": "2025-01-01",
            "currency_id": "RUB",
            "deal_dttm": "2025-01-01",
            "maturity_dttm": "2026-01-01",
            "discriminator": "SIMPLE",
            "current_principal_amt": 1000000,
            "rate_type_cd": "FIXED",
            "interest_rate": 0.10,
            "day_convention_cd": "ACT/365",
            **patch,
        }
    )


def curve(rate=0.1):
    return {
        "date": "2025-01-01",
        "nodes": [{"tenor": 0.01, "rate": rate}, {"tenor": 30, "rate": rate}],
        "source": "Независимый тест",
    }


def evaluate(trades=None, date="2025-01-01", settings=None, **extra):
    return engine.evaluate(
        {"date": date, "trades": trades or [trade()], **extra},
        curves.scenarios(curve()),
        FIXINGS,
        settings,
        detail=True,
    )


class FinanceTests(unittest.TestCase):
    def test_native_bullet_and_signs(self):
        result = evaluate()
        self.assertEqual(result["engine"], "Rust")
        self.assertAlmostEqual(result["npv"], 1100000 * math.exp(-0.1), places=7)
        self.assertAlmostEqual(result["nii"], 100000, places=7)
        self.assertAlmostEqual(
            result["ec"], 1100000 * (math.exp(-0.1) - math.exp(-0.14)), places=7
        )
        self.assertAlmostEqual(result["worst_dnpv"], -result["ec"], places=9)
        self.assertEqual(result["worst"], "up")

    def test_portfolio_nets_before_worst(self):
        r = evaluate([trade(), trade(deal_id="B", current_principal_amt=-1000000)])
        self.assertAlmostEqual(r["ec"], 0, places=8)
        self.assertAlmostEqual(r["npv"], 0, places=8)
        self.assertAlmostEqual(r["nii"], 0, places=8)

    def test_day_counts_leap_and_cross_year(self):
        for basis, denominator in [
            ("ACT/360", 360),
            ("ACT/365", 365),
            ("ACT/ACT ISDA", 366),
        ]:
            t = trade(
                deal_dttm="2028-01-01",
                maturity_dttm="2028-01-31",
                day_convention_cd=basis,
            )
            f = evaluate([t], "2028-01-01")["deals"][0]["flows"][0]
            self.assertAlmostEqual(
                f["interest"], round(100000 * 30 / denominator, 2), places=2
            )
        t = trade(
            deal_dttm="2027-12-20",
            maturity_dttm="2028-01-10",
            day_convention_cd="ACT/ACT ISDA",
        )
        r = evaluate([t], "2027-12-20")
        self.assertAlmostEqual(
            r["deals"][0]["flows"][0]["interest"],
            round(100000 * (12 / 365 + 9 / 366), 2),
            places=2,
        )

    def test_explicit_accrual_including_zero(self):
        t = trade(
            deal_dttm="2024-12-01", maturity_dttm="2025-02-01", accrued_interest=0
        )
        self.assertEqual(evaluate([t])["deals"][0]["flows"][0]["interest"], 8493.15)
        t["accrued_interest"] = 1000
        self.assertEqual(evaluate([t])["deals"][0]["flows"][0]["interest"], 9493.15)

    def test_regular_schedules_conserve_principal(self):
        for typ in ["ANN", "RGM", "SIMPLE"]:
            t = trade(
                discriminator=typ,
                regular_payment_rule_start_dttm="2025-01-01",
                regular_payment_rule_period_cd="1M",
                interest_payment_rule_start_dttm="2025-01-01",
                interest_payment_rule_period_cd="1M",
            )
            fs = evaluate([t])["deals"][0]["flows"]
            self.assertAlmostEqual(
                sum(f["principal"] + f["prepayment"] for f in fs), 1000000, places=2
            )
            self.assertEqual(fs[-1]["balance"], 0)
            self.assertTrue(all(f["balance"] >= 0 for f in fs))

    def test_irregular_maturity_not_extra_instalment(self):
        t = trade(
            discriminator="RGM",
            maturity_dttm="2025-04-30",
            regular_payment_rule_start_dttm="2025-01-01",
            regular_payment_rule_period_cd="1M",
            regular_payment_rule_day_num=20,
        )
        fs = evaluate([t])["deals"][0]["flows"]
        self.assertEqual([f["principal"] for f in fs if f["principal"]], [250000] * 4)

    def test_explicit_principal_and_capitalization(self):
        t = trade(principal_payment="2025-04-01,200000 2025-07-01,300000")
        fs = evaluate([t])["deals"][0]["flows"]
        self.assertEqual([f["principal"] for f in fs], [200000, 300000, 500000])
        t = trade(
            capitalization_flg=1,
            interest_payment_rule_start_dttm="2025-01-01",
            interest_payment_rule_period_cd="1M",
        )
        fs = evaluate([t])["deals"][0]["flows"]
        self.assertEqual(fs[0]["total"], 0)
        self.assertGreater(fs[0]["balance"], 1000000)
        self.assertAlmostEqual(sum(f["principal"] for f in fs), 1000000, places=2)

    def test_prepayment_and_future_subsidy(self):
        fs = evaluate([trade(cpr=0.2)])["deals"][0]["flows"]
        self.assertGreater(sum(f["prepayment"] for f in fs), 0)
        self.assertAlmostEqual(
            sum(f["principal"] + f["prepayment"] for f in fs), 1000000, places=2
        )
        t = trade(
            sub_rate_type_cd="FIXED",
            sub_interest_rate=0.03,
            sub_payment_rule_start_dttm="2025-10-01",
            sub_payment_rule_period_cd="1M",
        )
        self.assertAlmostEqual(
            evaluate([t])["nii"], 100000 + 1000000 * 0.03 * 92 / 365, places=7
        )

    def test_prepayment_month_end_does_not_drift(self):
        t = trade(deal_dttm="2025-01-31", maturity_dttm="2025-06-30", cpr=0.2)
        fs = evaluate([t], "2025-01-31")["deals"][0]["flows"]
        self.assertEqual(
            [f["date"] for f in fs if f["kind"] == "prepayment"],
            ["2025-02-28", "2025-03-31", "2025-04-30", "2025-05-31"],
        )

    def test_floating_no_future_lookahead_and_policy(self):
        t = trade(
            rate_type_cd="FLOAT",
            interest_rate=0.02,
            repricing_rule_start_dttm="2025-01-01",
            repricing_rule_period_cd="1M",
        )
        r = evaluate([t])
        self.assertEqual(r["deals"][0]["flows"][0]["rate"], 0.1)
        self.assertAlmostEqual(
            r["ec"], 0, places=7
        )  # instructor's unshifted discount convention
        self.assertGreater(
            evaluate([t], settings={"floating_discount": "scenario"})["ec"], 0
        )
        with self.assertRaisesRegex(ValueError, "индикатора"):
            evaluate([t], settings={"projection": "indicator_curve"})

    def test_supplied_small_payment_rejected(self):
        t = trade(
            discriminator="ANN",
            payment=1,
            regular_payment_rule_start_dttm="2025-01-01",
            regular_payment_rule_period_cd="1M",
            interest_payment_rule_start_dttm="2025-01-01",
            interest_payment_rule_period_cd="1M",
        )
        with self.assertRaisesRegex(ValueError, "меньше процентов"):
            evaluate([t])

    def test_teacher_first_annuity(self):
        p = data.preview((ROOT / "samples/teacher/input.csv").read_bytes(), "input.csv")
        t = next(t for t in p["trades"] if t["deal_id"] == "1")
        f = evaluate([t], "2022-08-31")["deals"][0]["flows"][0]
        self.assertEqual(f["date"], "2022-09-11")
        self.assertEqual(f["interest"], 13502.26)
        self.assertEqual(f["principal"], 31643.29)


class DataAndCurveTests(unittest.TestCase):
    def test_original_teacher_import_and_roundtrip(self):
        p = data.preview((ROOT / "samples/teacher/input.csv").read_bytes(), "input.csv")
        self.assertEqual(p["count"], 59)
        self.assertEqual(len(p["errors"]), 1)
        self.assertEqual(p["errors"][0]["deal_id"], "50")
        self.assertEqual(p["dates"], ["2022-08-31"])
        q = data.preview(data.csv_text(p["trades"]).encode(), "roundtrip.csv")
        self.assertEqual(q["trades"], p["trades"])

    def test_excel_description_and_unknown_source_field(self):
        from openpyxl import Workbook

        w = Workbook()
        s = w.active
        t = trade(custom_feature="segment-A")
        fields = list(t)
        s.append(fields)
        s.append(["Номер сделки" if k == "deal_id" else "Пояснение" for k in fields])
        s.append(list(t.values()))
        b = io.BytesIO()
        w.save(b)
        p = data.preview(b.getvalue(), "input.xlsx")
        self.assertEqual(p["skipped_description_rows"], [2])
        self.assertFalse(p["errors"])
        self.assertEqual(p["trades"][0]["custom_feature"], "segment-A")

    def test_bucket_df_not_rate_interpolation(self):
        c = curves.import_curves(
            b"date;tenor;df;bucket_end;scenario\n2025-01-01;0.5;0.97;1;base\n2025-01-01;2;0.8;5;base\n",
            "c.csv",
        )[0]
        r = engine.evaluate(
            {"date": "2025-01-01", "trades": [trade()]},
            curves.scenarios(c)[:1],
            FIXINGS,
        )
        self.assertAlmostEqual(r["npv"], 1100000 * 0.97, places=7)

    def test_import_scenario_nodes_are_individual_factors(self):
        a = {"date": "2025-01-01", "trades": [trade()]}
        b = {**a, "date": "2025-02-01"}
        ca = curve()
        ca["scenarios"] = curves.scenarios(ca)[:2]
        cb = copy.deepcopy(ca)
        cb["scenarios"][0]["nodes"][0]["rate"] += 0.001
        cb["scenarios"][1]["nodes"][1]["rate"] += 0.002
        defs = analytics.factor_definitions(a, b, ca, cb)
        self.assertEqual(sum(f["kind"] == "curve_path" for f in defs), 2)
        _, out = analytics.hybrid(a, b, ca, cb, defs, (1 << len(defs)) - 1)
        self.assertEqual(out["scenarios"], cb["scenarios"])

    def test_malformed_contracts_fail_before_compute(self):
        for changes in [
            {"day_convention_cd": "AST"},
            {"currency_id": "USD"},
            {"cpr": 2},
            {"floor_limit_interest_rate": 0.03, "cap_limit_interest_rate": 0},
        ]:
            with self.assertRaises(ValueError):
                trade(**changes)


class AnalyticsTests(unittest.TestCase):
    def test_shapley_endpoints_and_chain(self):
        a = {"date": "2025-01-01", "trades": [trade()]}
        b = {"date": "2025-02-01", "trades": [trade(interest_rate=0.12)]}
        ca, cb = curve(), curve(0.11)
        r = analytics.analyze(a, b, ca, cb, FIXINGS, target="npv")
        direct = engine.evaluate(b, curves.scenarios(cb), FIXINGS)
        self.assertAlmostEqual(r["after"], direct["npv"], places=7)
        self.assertAlmostEqual(
            sum(f["value"] for f in r["factors"]), r["delta"], places=7
        )
        self.assertAlmostEqual(
            sum(f["value"] for f in r["chain_baseline"]), r["delta"], places=7
        )
        self.assertTrue(any(f["key"] == "interest_rate" for f in r["factors"]))
        self.assertFalse(any(f["name"] == "Портфель" for f in r["factors"]))

    def test_indicator_curve_preserved_in_hybrids(self):
        a = {
            "date": "2025-01-01",
            "trades": [trade()],
            "indicator_curve": curve(0.08)["nodes"],
        }
        b = {**a, "date": "2025-02-01", "indicator_curve": curve(0.09)["nodes"]}
        defs = analytics.factor_definitions(a, b, curve(), curve())
        out, _ = analytics.hybrid(a, b, curve(), curve(), defs, (1 << len(defs)) - 1)
        self.assertEqual(out["indicator_curve"], b["indicator_curve"])

    def test_generator_linked_reproducible_and_cohorts(self):
        p = {
            "count": 12,
            "periods": 3,
            "seed": 555,
            "floating": 0,
            "growth": 25,
            "subsidized": 0,
            "liabilities": 100,
            "cpr": 50,
        }
        a = generator.generate(p, FIXINGS)
        b = generator.generate(p, FIXINGS)
        self.assertEqual(a, b)
        self.assertEqual([len(s["trades"]) for s in a], [12, 15, 18])
        self.assertTrue(
            all(
                t["cpr"] == 0 and "sub_interest_rate" not in t
                for s in a
                for t in s["trades"]
            )
        )
        original = {t["deal_id"] for t in a[0]["trades"]}
        self.assertTrue(original.issubset({t["deal_id"] for t in a[1]["trades"]}))

    def test_generic_nonlinear_validation_and_local_reconciliation(self):
        rand = random.Random(222)
        rows = []
        for i in range(240):
            x = rand.uniform(-3, 3)
            z = rand.choice(["A", "B"])
            rows.append(
                {
                    "deal_id": str(i),
                    "x": x,
                    "segment": z,
                    "target": 10 * x * x + (5 if z == "A" else -5) * x,
                }
            )
        r = analytics.research(rows, "target")
        self.assertTrue(r["available"])
        self.assertLess(r["mae"], r["linear_mae"])
        self.assertTrue(r["interactions"])
        self.assertTrue(r["responses"])
        for row in r["local"]:
            self.assertAlmostEqual(
                row["baseline"] + sum(x["value"] for x in row["effects"]),
                row["prediction"],
                places=6,
            )
            self.assertAlmostEqual(
                row["prediction"] + row["error"], row["actual"], places=6
            )
        self.assertFalse(analytics.research(rows[:5], "target")["available"])


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB
        store.DB = Path(self.temp.name) / "test.sqlite3"
        store.init()

    def tearDown(self):
        store.DB = self.original
        self.temp.cleanup()

    def test_immutable_inputs_and_readonly_sql(self):
        s = {
            "date": "2025-01-01",
            "source": "test",
            "name": "test",
            "trades": [trade()],
        }
        store.save_snapshots([s])
        ident = store.snapshots()[0]["id"]
        s = store.snapshot(ident)
        store.save_run("test", {"delta": 1}, {"inputs": s})
        s["trades"][0]["interest_rate"] = 0.9
        store.save_snapshots([s])
        self.assertEqual(
            store.run_input("test")["inputs"]["trades"][0]["interest_rate"], 0.1
        )
        self.assertEqual(store.query("SELECT count(*) FROM portfolio")["rows"][0][0], 1)
        for sql in [
            "DELETE FROM portfolio",
            "SELECT * FROM settings",
            "SELECT load_extension('x')",
        ]:
            with self.assertRaises(Exception):
                store.query(sql)


if __name__ == "__main__":
    unittest.main(verbosity=2)
