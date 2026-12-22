#!/usr/bin/env python3
"""Automated V&V test runner for ColonyAFIS (RobAFIS 2027) across link profiles.

Runs Ensaios 1 to 6 (including 6a-6d adverse scenarios) against the running
simulator (:8001), MiddTS API (:8000), and optionally InfluxDB Flux queries
(:8086), writing:
  - <output-dir>/medicoes_brutas.json
  - <output-dir>/resumo_medicoes.md

Example:
    python robafis/executar_medicoes.py \
      --simulator-url http://simulator:8001 \
      --middts-url http://localhost:8000 \
      --influx-url http://influxdb:8086 \
      --check-flux
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import io
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests


STOP_LIMIT_MS = 3000.0
CYCLE_LIMIT_MS = 120000.0
DEPOSIT_LIMIT_MS = 20000.0
DEFAULT_PROFILES = ["nominal", "wifi_arena", "degraded_rf"]
CONSULTAS_DIR = Path(__file__).resolve().parent / "consultas"
RESULTS_ROOT = Path(__file__).resolve().parent / "resultados"


def percentile(sorted_vals: List[float], q: float) -> Optional[float]:
    """Linear-interpolation percentile matching numpy's default."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * q
    low = int(pos)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = pos - low
    return float(sorted_vals[low] * (1.0 - frac) + sorted_vals[high] * frac)


def compute_stats(values: List[float]) -> Dict[str, Any]:
    nums = sorted(float(v) for v in values if v is not None)
    if not nums:
        return {"n": 0, "min": None, "mean": None, "p50": None, "p95": None, "max": None}
    return {
        "n": len(nums),
        "min": round(nums[0], 2),
        "mean": round(sum(nums) / len(nums), 2),
        "p50": round(percentile(nums, 0.50), 2),
        "p95": round(percentile(nums, 0.95), 2),
        "max": round(nums[-1], 2),
    }


def _fmt(val: Optional[float], suffix: str = " ms") -> str:
    return f"{val:.2f}{suffix}" if val is not None else "—"


class SimulatorClient:
    """Session client for @staff_member_required ColonyAFIS endpoints (:8001)."""

    def __init__(self, base_url: str, username: str, password: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.session = requests.Session()
        self._login()

    def _login(self) -> None:
        login_url = f"{self.base_url}/admin/login/"
        get_resp = self.session.get(login_url, timeout=self.timeout)
        get_resp.raise_for_status()
        match = re.search(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"', get_resp.text)
        csrf_token = match.group(1) if match else self.session.cookies.get("csrftoken_iot_simulator", "")
        post_resp = self.session.post(
            login_url,
            data={
                "username": self.username,
                "password": self.password,
                "csrfmiddlewaretoken": csrf_token,
                "next": "/dashboard/",
            },
            headers={"Referer": login_url},
            timeout=self.timeout,
            allow_redirects=True,
        )
        if "/admin/login/" in post_resp.url and "csrfmiddlewaretoken" in post_resp.text:
            raise RuntimeError(
                f"Falha no login do simulador em {self.base_url}. Confira credenciais."
            )

    def status(self) -> Dict[str, Any]:
        resp = self.session.get(f"{self.base_url}/api/colony/status/", timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def action(self, action_name: str, **kwargs: Any) -> Dict[str, Any]:
        payload = {"action": action_name, **kwargs}
        csrf = self.session.cookies.get("csrftoken_iot_simulator", "")
        headers = {"X-CSRFToken": csrf} if csrf else {}
        resp = self.session.post(
            f"{self.base_url}/api/colony/action/",
            json=payload,
            headers=headers,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def wait_until(
        self,
        predicate: Callable[[Dict[str, Any]], bool],
        timeout_s: float = 30.0,
        poll_s: float = 0.1,
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        last = self.status()
        while time.monotonic() < deadline:
            if predicate(last):
                return last
            time.sleep(poll_s)
            last = self.status()
        if predicate(last):
            return last
        raise TimeoutError(
            f"Timeout ({timeout_s}s) aguardando estado esperado. Último estado: "
            f"mission={last.get('robot', {}).get('missionState')}, "
            f"motion={last.get('robot', {}).get('motionState')}, "
            f"zone={last.get('zone', {}).get('zoneState')}"
        )


class MiddtsClient:
    """JWT REST client for verifying ColonyAFIS twin bindings in MiddTS (:8000)."""

    def __init__(self, base_url: str, username: str, password: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        resp = self.session.post(
            f"{self.base_url}/api/core/token/",
            params={"username": username, "password": password},
            timeout=timeout,
        )
        resp.raise_for_status()
        token = resp.json().get("access")
        if not token:
            raise RuntimeError("MiddTS não retornou token JWT 'access'.")
        self.session.headers.update({"Authorization": f"Bearer {token}"})

    def inspect_colonyafis(self, system_name: str = "ColonyAFIS RobAFIS 2027") -> Dict[str, Any]:
        resp = self.session.get(f"{self.base_url}/api/orchestrator/systems/", timeout=self.timeout)
        resp.raise_for_status()
        systems = resp.json() or []
        system = next((s for s in systems if s.get("name") == system_name), None)
        if not system:
            return {"found": False, "system_id": None, "instances": 0, "bindings": 0}
        sid = system["id"]
        inst_resp = self.session.get(
            f"{self.base_url}/api/orchestrator/systems/{sid}/instances/",
            timeout=self.timeout,
        )
        inst_resp.raise_for_status()
        bind_resp = self.session.get(
            f"{self.base_url}/api/orchestrator/systems/{sid}/instances/properties/connected/",
            timeout=self.timeout,
        )
        bind_resp.raise_for_status()
        return {
            "found": True,
            "system_id": sid,
            "instances": len(inst_resp.json() or []),
            "bindings": len(bind_resp.json() or []),
        }


def query_flux_file(
    influx_url: str,
    org: str,
    token: str,
    flux_path: Path,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    flux_body = flux_path.read_text(encoding="utf-8")
    resp = requests.post(
        f"{influx_url.rstrip('/')}/api/v2/query",
        params={"org": org},
        headers={
            "Authorization": f"Token {token}",
            "Content-Type": "application/vnd.flux",
            "Accept": "application/csv",
        },
        data=flux_body.encode("utf-8"),
        timeout=timeout,
    )
    rows = 0
    latencies: List[float] = []
    if resp.status_code == 200 and resp.text.strip():
        reader = csv.DictReader(line for line in resp.text.splitlines() if line and not line.startswith("#"))
        for row in reader:
            if row.get("result") in (None, "result"):
                continue
            rows += 1
            if "latency_ms" in row and row["latency_ms"] not in ("", None):
                try:
                    if row.get("result") in ("s2m_events", "m2s_events"):
                        latencies.append(float(row["latency_ms"]))
                except ValueError:
                    pass
    return {
        "file": flux_path.name,
        "status_code": resp.status_code,
        "ok": resp.status_code == 200,
        "rows": rows,
        "latencies_ms": latencies,
        "error": None if resp.status_code == 200 else resp.text[:300],
    }


def _cmd(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6]}"


def run_profile_suite(
    sim: SimulatorClient,
    middts: Optional[MiddtsClient],
    profile: str,
    n_cycles: int = 5,
    n_stops: int = 10,
    n_faults: int = 3,
    cycle_scale: float = 1.0,
    via_middts_rpc: bool = False,
) -> Dict[str, Any]:
    sim.action("apply_link_profile", link_profile=profile, command_id=_cmd(f"lp-{profile}"))
    sim.action("reset_robot", command_id=_cmd(f"rst-{profile}"))

    # Ensaio 1: Comunicação e gêmeo
    snap1 = sim.status()
    twin_info = middts.inspect_colonyafis() if middts else {"found": False, "bindings": 0, "instances": 0}
    e1_passed = bool(snap1.get("comm_online")) and (twin_info.get("bindings", 0) == 12 if middts else True)
    e1 = {
        "passed": e1_passed,
        "bindings": twin_info.get("bindings", 0),
        "instances": twin_info.get("instances", 0),
        "comm_online": bool(snap1.get("comm_online")),
    }

    # Ensaio 2: Coleta e entrega (< 2 min)
    cycle_samples: List[float] = []
    deposit_e2_samples: List[float] = []
    e2_ok = 0
    for _ in range(n_cycles):
        sim.action("reset_robot", command_id=_cmd("e2-rst"))
        sim.action("start_cycle", resource_type="water", cycle_scale=cycle_scale, command_id=_cmd("e2-cyc"))
        done = sim.wait_until(
            lambda s: s["robot"]["missionState"] == "observing" and s["metrics"].get("last_cycle_ms") is not None,
            timeout_s=max(30.0, 20.0 * cycle_scale),
        )
        c_ms = float(done["metrics"]["last_cycle_ms"])
        cycle_samples.append(c_ms)
        if done["metrics"].get("last_deposit_ms") is not None:
            deposit_e2_samples.append(float(done["metrics"]["last_deposit_ms"]))
        if c_ms < CYCLE_LIMIT_MS:
            e2_ok += 1
    e2 = {
        "passed": e2_ok == n_cycles,
        "ok": e2_ok,
        "total": n_cycles,
        "cycle_ms": compute_stats(cycle_samples),
        "deposit_ms": compute_stats(deposit_e2_samples),
    }

    # Ensaio 3: Parada (< 3 s) e retomada explícita
    stop_samples: List[float] = []
    rpc_rtt_samples: List[float] = []
    e3_ok = 0
    for _ in range(n_stops):
        sim.action("reset_robot", command_id=_cmd("e3-rst"))
        sim.action("start_cycle", resource_type="water", cycle_scale=cycle_scale, command_id=_cmd("e3-cyc"))
        stop_cmd = _cmd("e3-stp")
        t0 = time.monotonic()
        sim.action("request_stop", via_middts_rpc=via_middts_rpc, command_id=stop_cmd)
        rtt_ms = (time.monotonic() - t0) * 1000.0
        rpc_rtt_samples.append(rtt_ms)
        stopped = sim.wait_until(
            lambda s: s["robot"]["missionState"] == "stopped"
            and s["robot"]["motionState"] == "immobilized"
            and s["metrics"].get("last_stop_ms") is not None,
            timeout_s=10.0,
        )
        s_ms = float(stopped["metrics"]["last_stop_ms"])
        stop_samples.append(s_ms)
        dup_resp = sim.action("request_stop", command_id=stop_cmd)
        imp_resp = sim.action("test_implicit_resume", command_id=_cmd("e3-imp"))
        exp_resp = sim.action("explicit_resume", command_id=_cmd("e3-exp"))
        if (
            s_ms < STOP_LIMIT_MS
            and not dup_resp.get("ok")
            and not imp_resp.get("ok")
            and exp_resp.get("ok")
        ):
            e3_ok += 1
    e3 = {
        "passed": e3_ok == n_stops,
        "ok": e3_ok,
        "total": n_stops,
        "stop_ms": compute_stats(stop_samples),
        "m2s_rpc_ms": compute_stats(rpc_rtt_samples),
    }

    # Ensaio 4: Perda de comunicação (sem auto-retomada)
    e4_ok = 0
    for _ in range(n_faults):
        sim.action("reset_robot", command_id=_cmd("e4-rst"))
        loss = sim.action("simulate_comm_loss", command_id=_cmd("e4-loss"))["snapshot"]
        rec = sim.action("reconnect_comm", command_id=_cmd("e4-rec"))["snapshot"]
        exp = sim.action("explicit_resume", command_id=_cmd("e4-exp"))["snapshot"]
        if (
            not loss.get("comm_online")
            and loss.get("tx_paused")
            and loss["robot"]["faultReason"] == "comm_loss"
            and rec.get("comm_online")
            and rec["robot"]["resumeRequired"]
            and not exp["robot"]["resumeRequired"]
        ):
            e4_ok += 1
    e4 = {"passed": e4_ok == n_faults, "ok": e4_ok, "total": n_faults}

    # Ensaio 5: Limites, obstáculos e jazida (< 20 s)
    deposit_samples: List[float] = []
    e5_ok = 0
    for _ in range(n_faults):
        sim.action("reset_robot", command_id=_cmd("e5-rst"))
        obs = sim.action("inject_obstacle", command_id=_cmd("e5-obs"))["snapshot"]
        sim.action("explicit_resume", command_id=_cmd("e5-r1"))
        bnd = sim.action("inject_boundary_limit", command_id=_cmd("e5-bnd"))["snapshot"]
        sim.action("explicit_resume", command_id=_cmd("e5-r2"))
        sim.action("occupy_deposit", command_id=_cmd("e5-occ"))
        conf = sim.action("inject_deposit_conflict", command_id=_cmd("e5-cnf"))["snapshot"]
        time.sleep(0.25)
        rel = sim.action("release_deposit", command_id=_cmd("e5-rel"))
        dep_ms = float(rel["result"].get("occupancyDurationMs", 0.0))
        deposit_samples.append(dep_ms)
        if (
            obs["robot"]["faultReason"] == "obstacle_detected"
            and bnd["robot"]["faultReason"] == "boundary_limit"
            and conf["zone"]["zoneState"] == "conflict_blocked"
            and rel["snapshot"]["zone"]["zoneState"] == "free"
            and dep_ms < DEPOSIT_LIMIT_MS
        ):
            e5_ok += 1
    e5 = {
        "passed": e5_ok == n_faults,
        "ok": e5_ok,
        "total": n_faults,
        "deposit_ms": compute_stats(deposit_samples),
    }

    # Ensaio 6: Cenários adversos (6a-6d)
    e6a_ok = e6b_ok = e6c_ok = e6d_ok = 0
    e6c_samples: List[float] = []
    for _ in range(n_faults):
        sim.action("reset_robot", command_id=_cmd("e6a-rst"))
        s6a = sim.action("inject_off_axis_obstacle", command_id=_cmd("e6a"))["snapshot"]
        if s6a["robot"]["faultReason"] == "off_axis_obstacle" and s6a["robot"]["motionState"] == "immobilized":
            e6a_ok += 1

        sim.action("reset_robot", command_id=_cmd("e6b-rst"))
        s6b = sim.action("inject_ambiguous_color", command_id=_cmd("e6b"))["snapshot"]
        if s6b["robot"]["environmentState"] == "unknown":
            e6b_ok += 1

        sim.action("reset_robot", command_id=_cmd("e6c-rst"))
        sim.action("start_cycle", resource_type="water", cycle_scale=cycle_scale, command_id=_cmd("e6c-cyc"))
        sim.wait_until(lambda s: s["robot"]["missionState"] == "collecting", timeout_s=max(15.0, 10.0 * cycle_scale))
        sim.action("inject_collection_misalignment", command_id=_cmd("e6c-mis"))
        done6c = sim.wait_until(
            lambda s: s["robot"]["missionState"] == "observing" and s["metrics"].get("last_cycle_ms") is not None,
            timeout_s=max(30.0, 25.0 * cycle_scale),
        )
        c6c_ms = float(done6c["metrics"]["last_cycle_ms"])
        e6c_samples.append(c6c_ms)
        if c6c_ms < CYCLE_LIMIT_MS and done6c["metrics"].get("realignments", 0) >= 1:
            e6c_ok += 1

        sim.action("reset_robot", command_id=_cmd("e6d-rst"))
        s6d = sim.action("inject_position_drift", command_id=_cmd("e6d"))["snapshot"]
        if s6d["robot"]["faultReason"] == "position_drift" and s6d["robot"]["motionState"] == "immobilized":
            e6d_ok += 1

    final_snap = sim.status()
    return {
        "profile": profile,
        "ensaios": {
            "e1_comunicacao": e1,
            "e2_coleta_entrega": e2,
            "e3_parada_retomada": e3,
            "e4_perda_comm": e4,
            "e5_limites_jazida": e5,
            "e6a_obstaculo_fora_eixo": {"passed": e6a_ok == n_faults, "ok": e6a_ok, "total": n_faults},
            "e6b_cor_ambigua": {"passed": e6b_ok == n_faults, "ok": e6b_ok, "total": n_faults},
            "e6c_desalinhamento": {
                "passed": e6c_ok == n_faults,
                "ok": e6c_ok,
                "total": n_faults,
                "cycle_ms": compute_stats(e6c_samples),
            },
            "e6d_deriva_posicao": {"passed": e6d_ok == n_faults, "ok": e6d_ok, "total": n_faults},
        },
        "s2m_ms": compute_stats([]),
        "m2s_ms": e3["m2s_rpc_ms"],
        "hb_drops_s2m": final_snap.get("metrics", {}).get("hb_drops_s2m", 0),
    }


def render_summary_markdown(payload: Dict[str, Any]) -> str:
    lines = [
        "# Resumo de Medições V&V — ColonyAFIS (RobAFIS 2027)",
        "",
        f"- **Gerado em:** `{payload['generated_at']}`",
        f"- **Perfis executados:** `{', '.join(payload['profiles'].keys())}`",
        "",
        "| Perfil | Parada máx (< 3 s) | Ciclo máx (< 120 s) | Ciclo 6c máx (< 120 s) | Jazida máx (< 20 s) | M2S RPC média | HB drops S2M |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for profile, pdata in payload["profiles"].items():
        ens = pdata["ensaios"]
        lines.append(
            f"| `{profile}` "
            f"| {_fmt(ens['e3_parada_retomada']['stop_ms']['max'])} "
            f"| {_fmt(ens['e2_coleta_entrega']['cycle_ms']['max'])} "
            f"| {_fmt(ens['e6c_desalinhamento']['cycle_ms']['max'])} "
            f"| {_fmt(ens['e5_limites_jazida']['deposit_ms']['max'])} "
            f"| {_fmt(pdata['m2s_ms']['mean'])} "
            f"| {pdata.get('hb_drops_s2m', 0)} |"
        )
    if payload.get("flux_checks"):
        lines.extend(["", "## Verificação de consultas Flux (InfluxDB)", ""])
        for fc in payload["flux_checks"]:
            status = "OK" if fc["ok"] else "FALHA"
            lines.append(f"- `{fc['file']}`: HTTP `{fc['status_code']}` ({status}), linhas={fc['rows']}")
    lines.append("")
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Executa os Ensaios V&V 1–6 do ColonyAFIS.")
    parser.add_argument("--simulator-url", default="http://simulator:8001")
    parser.add_argument("--simulator-user", default=os.getenv("SIMULATOR_SUPERUSER_USERNAME", "middts"))
    parser.add_argument("--simulator-pass", default=os.getenv("SIMULATOR_SUPERUSER_PASSWORD", "middts123"))
    parser.add_argument("--middts-url", default="http://localhost:8000")
    parser.add_argument("--middts-user", default=os.getenv("DJANGO_SUPERUSER_USERNAME", "middts"))
    parser.add_argument("--middts-pass", default=os.getenv("DJANGO_SUPERUSER_PASSWORD", "middts123"))
    parser.add_argument("--skip-middts", action="store_true")
    parser.add_argument("--influx-url", default=f"http://{os.getenv('INFLUXDB_HOST', 'influxdb')}:{os.getenv('INFLUXDB_PORT', '8086')}")
    parser.add_argument("--influx-org", default=os.getenv("INFLUXDB_ORGANIZATION", "middts"))
    parser.add_argument("--influx-token", default=os.getenv("INFLUXDB_TOKEN", "middts_token"))
    parser.add_argument("--check-flux", action="store_true")
    parser.add_argument("--profiles", nargs="+", default=DEFAULT_PROFILES)
    parser.add_argument("--cycles", type=int, default=5)
    parser.add_argument("--stops", type=int, default=10)
    parser.add_argument("--faults", type=int, default=3)
    parser.add_argument("--cycle-scale", type=float, default=1.0)
    parser.add_argument("--via-middts-rpc", action="store_true")
    parser.add_argument("--output-dir", default="")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stamp = _dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out_dir = Path(args.output_dir) if args.output_dir else RESULTS_ROOT / f"execucao_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    sim = SimulatorClient(args.simulator_url, args.simulator_user, args.simulator_pass)
    middts = None if args.skip_middts else MiddtsClient(args.middts_url, args.middts_user, args.middts_pass)

    profiles_data: Dict[str, Any] = {}
    for prof in args.profiles:
        print(f"=== Executando Ensaios 1–6 no perfil '{prof}' ===")
        profiles_data[prof] = run_profile_suite(
            sim=sim,
            middts=middts,
            profile=prof,
            n_cycles=args.cycles,
            n_stops=args.stops,
            n_faults=args.faults,
            cycle_scale=args.cycle_scale,
            via_middts_rpc=args.via_middts_rpc,
        )

    flux_checks: List[Dict[str, Any]] = []
    if args.check_flux:
        for flux_file in sorted(CONSULTAS_DIR.glob("*.flux")):
            res = query_flux_file(args.influx_url, args.influx_org, args.influx_token, flux_file)
            flux_checks.append(res)
            print(f"[Flux] {res['file']}: HTTP {res['status_code']} (rows={res['rows']})")
            if res["file"] == "latencia_s2m_colonyafis.flux" and res["latencies_ms"]:
                stats = compute_stats(res["latencies_ms"])
                for pdata in profiles_data.values():
                    if pdata["s2m_ms"]["n"] == 0:
                        pdata["s2m_ms"] = stats

    payload = {
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "config": {
            "cycles": args.cycles,
            "stops": args.stops,
            "faults": args.faults,
            "cycle_scale": args.cycle_scale,
            "via_middts_rpc": args.via_middts_rpc,
        },
        "profiles": profiles_data,
        "flux_checks": flux_checks,
    }

    json_path = out_dir / "medicoes_brutas.json"
    md_path = out_dir / "resumo_medicoes.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_summary_markdown(payload), encoding="utf-8")
    print(f"\nSalvo:\n  - {json_path}\n  - {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
