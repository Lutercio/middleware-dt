#!/usr/bin/env python3
"""
Script standalone de provisionamento do cenário ColonyAFIS (RobAFIS 2027)
via API REST remota do MiddTS (somente stdlib + requests).

Exemplos:
    python robafis/provisionar.py --base-url http://localhost:8000 --with-instances
    python robafis/provisionar.py --base-url http://localhost:8000 --gateway-id 1 --discover --with-instances --bind-devices
    python robafis/provisionar.py --base-url http://localhost:8000 --dry-run
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

import requests

MODEL_ORDER = ["Zone.json", "Colony.json", "Robot.json"]
MODEL_DIR = Path(__file__).resolve().parent / "modelos"

SYSTEM_NAME = "ColonyAFIS RobAFIS 2027"
SYSTEM_DESCRIPTION = (
    "Cenário ColonyAFIS (RobAFIS 2027) — modelos DTDL v3 com extensão causal "
    "(Robot, Colony, Zone) e 12 propriedades operacionais/causais."
)

RELATIONSHIP_SPECS = [
    {"relationship_name": "hasZone", "source_model": "Colony", "target_model": "Zone"},
    {"relationship_name": "belongsTo", "source_model": "Robot", "target_model": "Colony"},
]

ROBOT_DEVICE_TYPES = {"colonyrobot", "robot"}
ZONE_DEVICE_TYPES = {"colonyzone", "zone"}


def build_session(base_url: str, username: str, password: str) -> requests.Session:
    session = requests.Session()
    resp = session.post(
        f"{base_url}/api/core/token/",
        params={"username": username, "password": password},
        timeout=15,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Falha na autenticação JWT: HTTP {resp.status_code} — {resp.text}")
    token = resp.json().get("access")
    if not token:
        raise RuntimeError("Resposta de /api/core/token/ não retornou 'access'.")
    session.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    return session


def get_or_create_system(
    session: requests.Session, base_url: str, name: str, dry_run: bool
) -> Optional[int]:
    resp = session.get(f"{base_url}/api/orchestrator/systems/", timeout=15)
    resp.raise_for_status()
    matches = [s for s in resp.json() if s.get("name") == name]
    if matches:
        print(f"→ Sistema '{name}' já existe (id={matches[0]['id']}).")
        return matches[0]["id"]
    if dry_run:
        print(f"[dry-run] Criaria SystemContext '{name}'.")
        return None
    resp = session.post(
        f"{base_url}/api/orchestrator/systems/",
        json={"name": name, "description": SYSTEM_DESCRIPTION},
        timeout=15,
    )
    resp.raise_for_status()
    system = resp.json()
    print(f"✓ Sistema '{system['name']}' criado (id={system['id']}).")
    return system["id"]


def ensure_models(
    session: requests.Session, base_url: str, system_id: Optional[int], dry_run: bool
) -> Dict[str, int]:
    existing: Dict[str, int] = {}
    if system_id is not None:
        resp = session.get(f"{base_url}/api/orchestrator/systems/{system_id}/dtdlmodels/", timeout=15)
        resp.raise_for_status()
        for m in resp.json():
            existing[m.get("dtdl_id")] = m["id"]

    model_ids: Dict[str, int] = {}
    for filename in MODEL_ORDER:
        path = MODEL_DIR / filename
        if not path.exists():
            raise FileNotFoundError(f"Modelo não encontrado: {path}")
        spec = json.loads(path.read_text(encoding="utf-8"))
        display_name = spec.get("displayName", filename)
        dtdl_id = spec.get("@id")
        if dtdl_id in existing:
            print(f"→ Modelo '{display_name}' já existe (id={existing[dtdl_id]}).")
            model_ids[display_name] = existing[dtdl_id]
            continue
        if dry_run:
            print(f"[dry-run] Criaria modelo DTDL '{display_name}' ({dtdl_id}).")
            continue
        resp = session.post(
            f"{base_url}/api/orchestrator/systems/{system_id}/dtdlmodels/",
            json={"name": display_name, "specification": spec},
            timeout=30,
        )
        resp.raise_for_status()
        created = resp.json()
        print(f"✓ Modelo '{display_name}' criado (id={created['id']}).")
        model_ids[display_name] = created["id"]
    return model_ids


def discover_devices(
    session: requests.Session, base_url: str, gateway_id: int, dry_run: bool
) -> None:
    if dry_run:
        print(f"[dry-run] Executaria descoberta no gateway {gateway_id}.")
        return
    resp = session.get(
        f"{base_url}/api/facade/gatewaysiot/{gateway_id}/discover-devices/",
        params={"pageSize": 200, "page": 0},
        timeout=30,
    )
    resp.raise_for_status()
    print(f"✓ Descoberta executada no gateway {gateway_id}: {resp.json()}")


def ensure_instances(
    session: requests.Session,
    base_url: str,
    system_id: int,
    model_ids: Dict[str, int],
    dry_run: bool,
) -> Dict[str, int]:
    model_id_to_name = {v: k for k, v in model_ids.items()}
    resp = session.get(f"{base_url}/api/orchestrator/systems/{system_id}/instances/", timeout=15)
    resp.raise_for_status()
    instance_map: Dict[str, int] = {}
    for inst in resp.json():
        model_name = model_id_to_name.get(inst.get("model"))
        if model_name and model_name not in instance_map:
            instance_map[model_name] = inst["id"]

    for model_name in ("Zone", "Colony", "Robot"):
        if model_name in instance_map:
            print(f"→ Instância de '{model_name}' já existe (id={instance_map[model_name]}).")
            continue
        model_id = model_ids.get(model_name)
        if not model_id:
            continue
        if dry_run:
            print(f"[dry-run] Criaria instância de '{model_name}'.")
            continue
        resp = session.post(
            f"{base_url}/api/orchestrator/systems/{system_id}/instances/",
            json={"dtdl_model_id": model_id},
            timeout=15,
        )
        resp.raise_for_status()
        inst_id = resp.json()["id"]
        print(f"✓ Instância de '{model_name}' criada (id={inst_id}).")
        instance_map[model_name] = inst_id
    return instance_map


def ensure_relationships(
    session: requests.Session,
    base_url: str,
    system_id: int,
    instance_map: Dict[str, int],
    dry_run: bool,
) -> None:
    payload: List[dict] = []
    for rel in RELATIONSHIP_SPECS:
        src = instance_map.get(rel["source_model"])
        tgt = instance_map.get(rel["target_model"])
        if src and tgt:
            payload.append(
                {
                    "relationship_name": rel["relationship_name"],
                    "source_instance_id": src,
                    "target_instance_id": tgt,
                }
            )
    if not payload:
        print("⚠ Nenhum relacionamento pronto para criação.")
        return
    if dry_run:
        print(f"[dry-run] Criaria relacionamentos: {payload}")
        return
    resp = session.post(
        f"{base_url}/api/orchestrator/systems/{system_id}/instances/relationships/",
        json=payload,
        timeout=15,
    )
    resp.raise_for_status()
    for rel in payload:
        print(
            f"✓ Relacionamento {rel['source_instance_id']} "
            f"--{rel['relationship_name']}--> {rel['target_instance_id']}"
        )


def _match_device(devices: List[dict], explicit: str, types: set, tokens: tuple) -> Optional[dict]:
    if explicit:
        return next((d for d in devices if d.get("name") == explicit), None)
    for d in devices:
        if (d.get("type_name") or "").strip().lower() in types:
            return d
    for d in devices:
        name = (d.get("name") or "").strip().lower()
        if any(tok in name for tok in tokens):
            return d
    return None


def bind_devices(
    session: requests.Session,
    base_url: str,
    system_id: int,
    instance_map: Dict[str, int],
    robot_device: str,
    zone_device: str,
    dry_run: bool,
) -> None:
    resp = session.get(f"{base_url}/api/facade/devices/", timeout=15)
    resp.raise_for_status()
    devices = resp.json()
    if not devices:
        print("⚠ Nenhum device encontrado em /api/facade/devices/. Pulando bindings.")
        return

    targets = [
        ("Robot", robot_device, ROBOT_DEVICE_TYPES, ("robot", "megapi", "colonyrobot")),
        ("Zone", zone_device, ZONE_DEVICE_TYPES, ("zone", "habitat", "arena", "colonyzone")),
    ]
    for model_name, explicit, types, tokens in targets:
        inst_id = instance_map.get(model_name)
        if not inst_id:
            continue
        device = _match_device(devices, explicit, types, tokens)
        if not device:
            print(f"⚠ Nenhum device compatível com '{model_name}'. Pulando bindings.")
            continue

        dev_props = {p["name"]: p["id"] for p in (device.get("properties") or [])}
        inst_resp = session.get(
            f"{base_url}/api/orchestrator/systems/{system_id}/instances/{inst_id}",
            timeout=15,
        )
        inst_resp.raise_for_status()
        for dt_prop in inst_resp.json().get("digitaltwininstanceproperty_set") or []:
            pname = dt_prop.get("name")
            dp_id = dev_props.get(pname)
            if dp_id is None:
                print(f"  ⚠ Propriedade '{pname}' ausente em '{device['name']}'.")
                continue
            if dt_prop.get("device_property") == dp_id:
                print(f"  → {model_name}.{pname} já vinculada.")
                continue
            if dry_run:
                print(f"  [dry-run] Vincularia {model_name}.{pname} -> {device['name']}.{pname}")
                continue
            cresp = session.post(
                f"{base_url}/api/orchestrator/systems/{system_id}/instances/{inst_id}/properties/{dt_prop['id']}/connect/",
                json={"property_id": dt_prop["id"], "device_property_id": dp_id},
                timeout=15,
            )
            cresp.raise_for_status()
            print(f"  ✓ {model_name}.{pname} -> {device['name']}.{pname}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Provisiona o cenário ColonyAFIS no MiddTS.")
    parser.add_argument("--base-url", default="http://localhost:8000", help="URL base do MiddTS.")
    parser.add_argument("--username", default="middts", help="Usuário JWT do MiddTS.")
    parser.add_argument("--password", default="middts123", help="Senha JWT do MiddTS.")
    parser.add_argument("--system-name", default=SYSTEM_NAME, help="Nome do SystemContext.")
    parser.add_argument("--gateway-id", type=int, default=None, help="ID do gateway para descoberta.")
    parser.add_argument("--discover", action="store_true", help="Executa discover-devices antes do bind.")
    parser.add_argument("--with-instances", action="store_true", help="Cria 3 instâncias e 2 relacionamentos.")
    parser.add_argument("--bind-devices", action="store_true", help="Vincula as 12 propriedades aos devices.")
    parser.add_argument("--robot-device", default="", help="Nome exato do device do robô.")
    parser.add_argument("--zone-device", default="", help="Nome exato do device da zona.")
    parser.add_argument("--dry-run", action="store_true", help="Simula sem gravar alterações.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    base_url = args.base_url.rstrip("/")
    session = build_session(base_url, args.username, args.password)

    system_id = get_or_create_system(session, base_url, args.system_name, args.dry_run)
    model_ids = ensure_models(session, base_url, system_id, args.dry_run)

    if args.discover:
        if args.gateway_id is None:
            raise ValueError("--discover requer --gateway-id.")
        discover_devices(session, base_url, args.gateway_id, args.dry_run)

    if args.with_instances or args.bind_devices:
        if system_id is None:
            print("[dry-run] Sem system_id; pulando criação de instâncias/relacionamentos/bindings.")
            return 0
        instance_map = ensure_instances(session, base_url, system_id, model_ids, args.dry_run)
        ensure_relationships(session, base_url, system_id, instance_map, args.dry_run)
        if args.bind_devices:
            bind_devices(
                session,
                base_url,
                system_id,
                instance_map,
                robot_device=args.robot_device,
                zone_device=args.zone_device,
                dry_run=args.dry_run,
            )

    print("\nProvisionamento ColonyAFIS concluído.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
