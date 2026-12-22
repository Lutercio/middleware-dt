#!/usr/bin/env python3
"""Compares ColonyAFIS V&V measurements against Baseline 30/11/2026.

Generates:
  - comparacao_baseline.md  (reproducibility, safety margins, 9-row V&V matrix)
  - comparacao_baseline.json
  - optional PNG charts when matplotlib is installed

Example:
    python robafis/comparar_baseline.py \
      --current robafis/resultados/execucao_2026-12-21/medicoes_brutas.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional


STOP_LIMIT_MS = 3000.0
CYCLE_LIMIT_MS = 120000.0
DEPOSIT_LIMIT_MS = 20000.0
PROFILES_ORDER = ["nominal", "wifi_arena", "degraded_rf"]

DEFAULT_BASELINE_30_11: Dict[str, Any] = {
    "label": "Baseline 30/11",
    "s2m_ms": {"n": 56, "mean": 74.25, "p95": 123.5, "max": 126.0},
    "m2s_ms": {"n": 10, "mean": 38.9, "p95": 48.2, "max": 50.0},
    "stop_ms": {"n": 10, "mean": 568.0, "p95": 629.8, "max": 632.0},
    "cycle_ms": {"n": 5, "mean": 7127.0, "p95": 7138.4, "max": 7142.0},
    "deposit_ms": {"n": 3, "mean": 611.33, "p95": 628.8, "max": 629.0},
    "matrix": {
        "e1_comunicacao": "APROVADO (n=56)",
        "e2_coleta_entrega": "APROVADO (5/5)",
        "e3_parada_retomada": "APROVADO (10/10)",
        "e4_perda_comm": "APROVADO (3/3)",
        "e5_limites_jazida": "APROVADO (3/3)",
        "e6a_obstaculo_fora_eixo": "N/A (novo)",
        "e6b_cor_ambigua": "N/A (novo)",
        "e6c_desalinhamento": "N/A (novo)",
        "e6d_deriva_posicao": "N/A (novo)",
    },
}

MATRIX_ROWS = [
    ("e1_comunicacao", "1. Comunicacao e gemeo"),
    ("e2_coleta_entrega", "2. Coleta e entrega (< 2 min)"),
    ("e3_parada_retomada", "3. Parada (< 3 s) e retomada"),
    ("e4_perda_comm", "4. Perda de comunicacao"),
    ("e5_limites_jazida", "5. Limites, obstaculos e jazida"),
    ("e6a_obstaculo_fora_eixo", "6a. Obstaculo fora do eixo"),
    ("e6b_cor_ambigua", "6b. Cor ambigua (unknown)"),
    ("e6c_desalinhamento", "6c. Desalinhamento coleta"),
    ("e6d_deriva_posicao", "6d. Deriva de posicao"),
]


def safety_margin_pct(observed_max: Optional[float], limit_ms: float) -> Optional[float]:
    if observed_max is None or limit_ms <= 0:
        return None
    return round((1.0 - float(observed_max) / float(limit_ms)) * 100.0, 2)


def _cell_status(key: str, entry: Optional[Dict[str, Any]], s2m_n: int = 0) -> tuple[str, bool]:
    if not entry:
        return "AUSENTE", False
    passed = bool(entry.get("passed", False))
    label = "APROVADO" if passed else "REPROVADO"
    if key == "e1_comunicacao":
        n_val = s2m_n if s2m_n > 0 else entry.get("bindings", 0)
        return f"{label} (n={n_val})", passed
    ok = entry.get("ok", 0)
    total = entry.get("total", 0)
    return f"{label} ({ok}/{total})", passed


def _delta(curr: Optional[float], base: Optional[float]) -> Optional[float]:
    if curr is None or base is None:
        return None
    return round(float(curr) - float(base), 2)


def compare_runs(
    current_data: Dict[str, Any],
    baseline_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    base = baseline_data or DEFAULT_BASELINE_30_11
    profiles = current_data.get("profiles") or {}

    nominal = profiles.get("nominal") or {}
    nom_ens = nominal.get("ensaios") or {}
    reproducibility = {
        "s2m_mean_delta_ms": _delta((nominal.get("s2m_ms") or {}).get("mean"), (base.get("s2m_ms") or {}).get("mean")),
        "m2s_mean_delta_ms": _delta((nominal.get("m2s_ms") or {}).get("mean"), (base.get("m2s_ms") or {}).get("mean")),
        "stop_mean_delta_ms": _delta(
            ((nom_ens.get("e3_parada_retomada") or {}).get("stop_ms") or {}).get("mean"),
            (base.get("stop_ms") or {}).get("mean"),
        ),
        "cycle_mean_delta_ms": _delta(
            ((nom_ens.get("e2_coleta_entrega") or {}).get("cycle_ms") or {}).get("mean"),
            (base.get("cycle_ms") or {}).get("mean"),
        ),
        "deposit_mean_delta_ms": _delta(
            ((nom_ens.get("e5_limites_jazida") or {}).get("deposit_ms") or {}).get("mean"),
            (base.get("deposit_ms") or {}).get("mean"),
        ),
    }

    margins: Dict[str, Dict[str, Any]] = {}
    all_passed = bool(profiles)

    for prof in PROFILES_ORDER:
        pdata = profiles.get(prof)
        if not pdata:
            continue
        ens = pdata.get("ensaios") or {}
        stop_max = ((ens.get("e3_parada_retomada") or {}).get("stop_ms") or {}).get("max")
        cyc_max = ((ens.get("e2_coleta_entrega") or {}).get("cycle_ms") or {}).get("max")
        cyc6c_max = ((ens.get("e6c_desalinhamento") or {}).get("cycle_ms") or {}).get("max")
        dep_max = ((ens.get("e5_limites_jazida") or {}).get("deposit_ms") or {}).get("max")

        margins[prof] = {
            "stop_max_ms": stop_max,
            "stop_margin_pct": safety_margin_pct(stop_max, STOP_LIMIT_MS),
            "cycle_max_ms": cyc_max,
            "cycle_margin_pct": safety_margin_pct(cyc_max, CYCLE_LIMIT_MS),
            "cycle_6c_max_ms": cyc6c_max,
            "cycle_6c_margin_pct": safety_margin_pct(cyc6c_max, CYCLE_LIMIT_MS),
            "deposit_max_ms": dep_max,
            "deposit_margin_pct": safety_margin_pct(dep_max, DEPOSIT_LIMIT_MS),
            "s2m_mean_ms": (pdata.get("s2m_ms") or {}).get("mean"),
            "m2s_mean_ms": (pdata.get("m2s_ms") or {}).get("mean"),
            "hb_drops_s2m": pdata.get("hb_drops_s2m", 0),
        }

        if stop_max is not None and stop_max >= STOP_LIMIT_MS:
            all_passed = False
        if cyc_max is not None and cyc_max >= CYCLE_LIMIT_MS:
            all_passed = False
        if cyc6c_max is not None and cyc6c_max >= CYCLE_LIMIT_MS:
            all_passed = False
        if dep_max is not None and dep_max >= DEPOSIT_LIMIT_MS:
            all_passed = False

    matrix_rows: List[Dict[str, str]] = []
    base_matrix = base.get("matrix") or {}
    for key, label in MATRIX_ROWS:
        row: Dict[str, str] = {
            "key": key,
            "label": label,
            "baseline": base_matrix.get(key, "N/A"),
        }
        for prof in PROFILES_ORDER:
            pdata = profiles.get(prof)
            if not pdata:
                row[prof] = "AUSENTE"
                continue
            entry = (pdata.get("ensaios") or {}).get(key)
            s2m_n = int((pdata.get("s2m_ms") or {}).get("n") or 0)
            text, ok = _cell_status(key, entry, s2m_n=s2m_n)
            row[prof] = text
            if not ok:
                all_passed = False
        matrix_rows.append(row)

    return {
        "baseline_label": base.get("label", "Baseline 30/11"),
        "reproducibility": reproducibility,
        "margins": margins,
        "matrix": matrix_rows,
        "all_passed": all_passed,
    }


def _fmt_num(val: Optional[float], unit: str = " ms") -> str:
    return f"{val:.2f}{unit}" if val is not None else "—"


def render_comparison_markdown(comparison: Dict[str, Any]) -> str:
    verdict = "APROVADO (100%)" if comparison["all_passed"] else "PENDÊNCIAS/FALHAS"
    lines = [
        "# Comparação V&V — ColonyAFIS vs. Linha de Base",
        "",
        f"- **Baseline de referência:** {comparison['baseline_label']}",
        f"- **Resultado consolidado:** **{verdict}**",
        "",
        "## 1. Reprodutibilidade (Nominal vs. Baseline)",
        "",
        "| Métrica | Delta (Nominal − Baseline) |",
        "| --- | --- |",
    ]
    rep = comparison["reproducibility"]
    lines.extend(
        [
            f"| Latência S2M (média) | {_fmt_num(rep['s2m_mean_delta_ms'])} |",
            f"| Latência M2S RPC (média) | {_fmt_num(rep['m2s_mean_delta_ms'])} |",
            f"| Parada (média) | {_fmt_num(rep['stop_mean_delta_ms'])} |",
            f"| Ciclo coleta/entrega (média) | {_fmt_num(rep['cycle_mean_delta_ms'])} |",
            f"| Ocupação de jazida (média) | {_fmt_num(rep['deposit_mean_delta_ms'])} |",
            "",
            "## 2. Margens de Segurança por Perfil de Enlace",
            "",
            "| Perfil | Parada máx (< 3 s) | Margem | Ciclo máx (< 120 s) | Margem | Ciclo 6c máx | Margem | Jazida máx (< 20 s) | Margem |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for prof, m in comparison["margins"].items():
        lines.append(
            f"| `{prof}` "
            f"| {_fmt_num(m['stop_max_ms'])} | {_fmt_num(m['stop_margin_pct'], '%')} "
            f"| {_fmt_num(m['cycle_max_ms'])} | {_fmt_num(m['cycle_margin_pct'], '%')} "
            f"| {_fmt_num(m['cycle_6c_max_ms'])} | {_fmt_num(m['cycle_6c_margin_pct'], '%')} "
            f"| {_fmt_num(m['deposit_max_ms'])} | {_fmt_num(m['deposit_margin_pct'], '%')} |"
        )
    lines.extend(
        [
            "",
            "## 3. Matriz de Verificação e Validação (V&V) — Ensaios 1 a 6",
            "",
            f"| Requisito / Ensaio V&V | {comparison['baseline_label']} | Nominal | Wi-Fi Arena | RF Degradado |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for row in comparison["matrix"]:
        lines.append(
            f"| {row['label']} | {row['baseline']} | {row['nominal']} | {row['wifi_arena']} | {row['degraded_rf']} |"
        )
    lines.append("")
    return "\n".join(lines)


def generate_charts(comparison: Dict[str, Any], output_dir: Path) -> List[str]:
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        return []

    output_dir.mkdir(parents=True, exist_ok=True)
    created: List[str] = []
    profiles = [p for p in PROFILES_ORDER if p in comparison["margins"]]
    if not profiles:
        return created

    # Gráfico 1: Latências médias S2M e M2S
    fig, ax = plt.subplots(figsize=(8, 4))
    s2m = [comparison["margins"][p]["s2m_mean_ms"] or 0.0 for p in profiles]
    m2s = [comparison["margins"][p]["m2s_mean_ms"] or 0.0 for p in profiles]
    x = list(range(len(profiles)))
    w = 0.35
    ax.bar([i - w / 2 for i in x], s2m, width=w, label="S2M (média ms)")
    ax.bar([i + w / 2 for i in x], m2s, width=w, label="M2S RPC (média ms)")
    ax.set_xticks(x)
    ax.set_xticklabels(profiles)
    ax.set_ylabel("Latência (ms)")
    ax.set_title("Latências S2M e M2S por Perfil de Enlace")
    ax.legend()
    g1 = output_dir / "grafico_1_latencias_s2m_m2s.png"
    fig.tight_layout()
    fig.savefig(g1, dpi=150)
    plt.close(fig)
    created.append(str(g1))

    # Gráfico 2: Parada máxima vs limite 3000 ms
    fig, ax = plt.subplots(figsize=(8, 4))
    stops = [comparison["margins"][p]["stop_max_ms"] or 0.0 for p in profiles]
    ax.bar(profiles, stops, color="#1d4ed8", label="Parada máx (ms)")
    ax.axhline(STOP_LIMIT_MS, color="#dc2626", linestyle="--", label="Limite (3000 ms)")
    ax.set_ylabel("Tempo (ms)")
    ax.set_title("Parada até Imobilização vs. Limite (< 3 s)")
    ax.legend()
    g2 = output_dir / "grafico_2_parada_vs_limite.png"
    fig.tight_layout()
    fig.savefig(g2, dpi=150)
    plt.close(fig)
    created.append(str(g2))

    # Gráfico 3: Ciclo nominal, Ciclo 6c e Ocupação de jazida
    fig, ax = plt.subplots(figsize=(8, 4))
    cyc = [comparison["margins"][p]["cycle_max_ms"] or 0.0 for p in profiles]
    cyc6c = [comparison["margins"][p]["cycle_6c_max_ms"] or 0.0 for p in profiles]
    dep = [comparison["margins"][p]["deposit_max_ms"] or 0.0 for p in profiles]
    w = 0.25
    ax.bar([i - w for i in x], cyc, width=w, label="Ciclo E2 máx (ms)")
    ax.bar(x, cyc6c, width=w, label="Ciclo 6c máx (ms)")
    ax.bar([i + w for i in x], dep, width=w, label="Jazida E5 máx (ms)")
    ax.set_xticks(x)
    ax.set_xticklabels(profiles)
    ax.set_ylabel("Tempo (ms)")
    ax.set_title("Ciclo de Coleta/Entrega, Realinhamento 6c e Ocupação de Jazida")
    ax.legend()
    g3 = output_dir / "grafico_3_ciclo_e_jazida.png"
    fig.tight_layout()
    fig.savefig(g3, dpi=150)
    plt.close(fig)
    created.append(str(g3))

    return created


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compara medições V&V com a baseline 30/11.")
    parser.add_argument("--current", required=True, help="Caminho para medicoes_brutas.json atual.")
    parser.add_argument("--baseline", default="", help="JSON alternativo de baseline (opcional).")
    parser.add_argument("--output-dir", default="", help="Diretório de saída (padrão: mesmo de --current).")
    parser.add_argument("--no-charts", action="store_true", help="Não gera gráficos PNG.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    current_path = Path(args.current)
    current_data = json.loads(current_path.read_text(encoding="utf-8"))
    baseline_data = None
    if args.baseline:
        baseline_data = json.loads(Path(args.baseline).read_text(encoding="utf-8"))

    out_dir = Path(args.output_dir) if args.output_dir else current_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    comparison = compare_runs(current_data, baseline_data)
    md_path = out_dir / "comparacao_baseline.md"
    json_path = out_dir / "comparacao_baseline.json"
    json_path.write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_comparison_markdown(comparison), encoding="utf-8")

    charts = [] if args.no_charts else generate_charts(comparison, out_dir)
    print(f"Comparação concluída:\n  - {md_path}\n  - {json_path}")
    if charts:
        print(f"  - Gráficos gerados: {', '.join(charts)}")
    elif not args.no_charts:
        print("  - (matplotlib não instalado; gráficos PNG pulados)")
    return 0 if comparison["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
