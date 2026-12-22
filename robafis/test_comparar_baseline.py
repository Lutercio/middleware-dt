#!/usr/bin/env python3
"""Unit tests for robafis/executar_medicoes.py and robafis/comparar_baseline.py."""
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from comparar_baseline import compare_runs, render_comparison_markdown, safety_margin_pct
from executar_medicoes import compute_stats


def _make_profile_payload(s2m_mean, m2s_mean, stop_max, cyc_max, cyc6c_max, dep_max, all_ok=True):
    return {
        "s2m_ms": {"n": 56, "mean": s2m_mean, "p95": s2m_mean + 40.0, "max": s2m_mean + 50.0},
        "m2s_ms": {"n": 10, "mean": m2s_mean, "p95": m2s_mean + 10.0, "max": m2s_mean + 15.0},
        "hb_drops_s2m": 0,
        "ensaios": {
            "e1_comunicacao": {"passed": all_ok, "bindings": 12, "instances": 3},
            "e2_coleta_entrega": {
                "passed": all_ok,
                "ok": 5 if all_ok else 4,
                "total": 5,
                "cycle_ms": {"n": 5, "mean": cyc_max - 15.0, "p95": cyc_max - 2.0, "max": cyc_max},
            },
            "e3_parada_retomada": {
                "passed": all_ok,
                "ok": 10 if all_ok else 9,
                "total": 10,
                "stop_ms": {"n": 10, "mean": stop_max - 100.0, "p95": stop_max - 10.0, "max": stop_max},
            },
            "e4_perda_comm": {"passed": all_ok, "ok": 3 if all_ok else 2, "total": 3},
            "e5_limites_jazida": {
                "passed": all_ok,
                "ok": 3 if all_ok else 2,
                "total": 3,
                "deposit_ms": {"n": 3, "mean": dep_max - 15.0, "p95": dep_max - 2.0, "max": dep_max},
            },
            "e6a_obstaculo_fora_eixo": {"passed": all_ok, "ok": 3, "total": 3},
            "e6b_cor_ambigua": {"passed": all_ok, "ok": 3, "total": 3},
            "e6c_desalinhamento": {
                "passed": all_ok,
                "ok": 3,
                "total": 3,
                "cycle_ms": {"n": 3, "mean": cyc6c_max - 20.0, "p95": cyc6c_max - 5.0, "max": cyc6c_max},
            },
            "e6d_deriva_posicao": {"passed": all_ok, "ok": 3, "total": 3},
        },
    }


class RobAFISPhase4ComparisonTests(unittest.TestCase):
    def test_stats_and_margin_calculations(self):
        empty = compute_stats([])
        self.assertEqual(empty["n"], 0)
        self.assertIsNone(empty["mean"])

        stats = compute_stats([10.0, 20.0, 30.0, 40.0, 50.0])
        self.assertEqual(stats["n"], 5)
        self.assertEqual(stats["min"], 10.0)
        self.assertEqual(stats["mean"], 30.0)
        self.assertEqual(stats["p50"], 30.0)
        self.assertEqual(stats["p95"], 48.0)
        self.assertEqual(stats["max"], 50.0)

        self.assertAlmostEqual(safety_margin_pct(959.0, 3000.0), 68.03, places=2)
        self.assertAlmostEqual(safety_margin_pct(1309.0, 3000.0), 56.37, places=2)

    def test_compare_runs_and_markdown_matrix(self):
        sample = {
            "profiles": {
                "nominal": _make_profile_payload(78.6, 39.3, 632.0, 7142.0, 7980.0, 629.0),
                "wifi_arena": _make_profile_payload(120.4, 118.2, 959.0, 7148.0, 8010.0, 634.0),
                "degraded_rf": _make_profile_payload(185.1, 255.3, 1309.0, 7150.0, 8046.0, 636.0),
            }
        }
        comp = compare_runs(sample)
        self.assertTrue(comp["all_passed"])
        self.assertAlmostEqual(comp["reproducibility"]["s2m_mean_delta_ms"], 4.35, places=2)
        self.assertAlmostEqual(comp["reproducibility"]["m2s_mean_delta_ms"], 0.4, places=2)
        self.assertGreater(comp["margins"]["degraded_rf"]["stop_margin_pct"], 50.0)
        self.assertGreater(comp["margins"]["degraded_rf"]["cycle_margin_pct"], 90.0)
        self.assertGreater(comp["margins"]["degraded_rf"]["deposit_margin_pct"], 90.0)
        self.assertEqual(len(comp["matrix"]), 9)

        md = render_comparison_markdown(comp)
        for prefix in (
            "1. Comunicacao e gemeo",
            "2. Coleta e entrega",
            "3. Parada (< 3 s)",
            "4. Perda de comunicacao",
            "5. Limites, obstaculos e jazida",
            "6a. Obstaculo fora do eixo",
            "6b. Cor ambigua",
            "6c. Desalinhamento coleta",
            "6d. Deriva de posicao",
        ):
            self.assertIn(prefix, md)

    def test_compare_runs_flags_failure_on_limit_violation(self):
        bad = {
            "profiles": {
                "nominal": _make_profile_payload(78.6, 39.3, 632.0, 7142.0, 7980.0, 629.0),
                "wifi_arena": _make_profile_payload(120.4, 118.2, 3200.0, 7148.0, 8010.0, 634.0),
                "degraded_rf": _make_profile_payload(185.1, 255.3, 1309.0, 7150.0, 8046.0, 636.0),
            }
        }
        comp = compare_runs(bad)
        self.assertFalse(comp["all_passed"])


if __name__ == "__main__":
    unittest.main()
