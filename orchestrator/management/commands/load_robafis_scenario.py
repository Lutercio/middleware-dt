"""
Management command: load_robafis_scenario
=========================================
Carrega o cenario ColonyAFIS (RobAFIS 2027) no middleware-dt chamando os
endpoints REST da propria API, exercitando o stack completo:

  Django views -> Ninja API -> DTDLModel.save() -> parser microservice

Uso:
    python manage.py load_robafis_scenario
    python manage.py load_robafis_scenario --with-instances
    python manage.py load_robafis_scenario --with-instances --bind-devices
    python manage.py load_robafis_scenario --reset
    python manage.py load_robafis_scenario --dry-run

Equivalente via Make (dentro do container middleware):
    make seed-robafis
"""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import requests
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models.deletion import Collector
from django.test import Client

# Ordem bottom-up garante que os modelos alvo existam antes dos relacionamentos:
# Zone <- Colony <- Robot
MODEL_ORDER = [
    "Zone.json",
    "Colony.json",
    "Robot.json",
]

INSTANCE_SPECS = [
    {"model_name": "Zone", "name": "Zone (habitat)"},
    {"model_name": "Colony", "name": "Colony"},
    {"model_name": "Robot", "name": "Robot (MegaPi)"},
]

RELATIONSHIP_SPECS = [
    {
        "relationship_name": "hasZone",
        "source_model": "Colony",
        "target_model": "Zone",
    },
    {
        "relationship_name": "belongsTo",
        "source_model": "Robot",
        "target_model": "Colony",
    },
]

# commands/ -> management/ -> orchestrator/ -> <project_root>
SCENARIOS_DIR = Path(__file__).resolve().parents[3] / "robafis" / "modelos"

SYSTEM_NAME = "ColonyAFIS RobAFIS 2027"
SYSTEM_DESCRIPTION = (
    "Cenário ColonyAFIS (RobAFIS 2027) — modelos DTDL v3 com extensão causal "
    "(Robot, Colony, Zone) e 12 propriedades operacionais/causais."
)

ROBOT_DEVICE_TYPES = {"colonyrobot", "robot"}
ZONE_DEVICE_TYPES = {"colonyzone", "zone"}


class _DjangoClientSession:
    def __init__(self, client):
        self.client = client

    def _path(self, url):
        parsed = urlsplit(url)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        return path

    def get(self, url, timeout=None):
        return _DjangoClientResponse(self.client.get(self._path(url)))

    def post(self, url, json=None, timeout=None):
        return _DjangoClientResponse(
            self.client.post(
                self._path(url),
                data=__import__("json").dumps(json if json is not None else {}),
                content_type="application/json",
            )
        )


class _DjangoClientResponse:
    def __init__(self, response):
        self._response = response
        self.status_code = response.status_code
        self.text = response.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text or "null")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}: {self.text}")


class Command(BaseCommand):
    help = "Carrega o cenário ColonyAFIS (RobAFIS 2027) via API REST"

    def add_arguments(self, parser):
        parser.add_argument(
            "--base-url",
            default="http://localhost:8000",
            help="URL base da API (default: http://localhost:8000)",
        )
        parser.add_argument(
            "--system-name",
            default=SYSTEM_NAME,
            help=f"Nome do SystemContext a criar (default: '{SYSTEM_NAME}')",
        )
        parser.add_argument(
            "--with-instances",
            action="store_true",
            help="Cria também as 3 instâncias (Zone, Colony, Robot) e os 2 relacionamentos.",
        )
        parser.add_argument(
            "--bind-devices",
            action="store_true",
            help="Vincula propriedades das instâncias aos Devices descobertos no Facade.",
        )
        parser.add_argument(
            "--robot-device",
            default="",
            help="Nome exato do device de robô em facade.Device (opcional).",
        )
        parser.add_argument(
            "--zone-device",
            default="",
            help="Nome exato do device de zona em facade.Device (opcional).",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Recria apenas modelos originais da demo, recusando modelos editados ou em uso.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Mostra o que seria criado sem fazer chamadas de escrita.",
        )
        parser.add_argument(
            "--username",
            default=os.getenv("DJANGO_SUPERUSER_USERNAME", "middts"),
            help="Usuário Django usado para autenticar as chamadas da API.",
        )

    def handle(self, *args, **options):
        base_url = options["base_url"].rstrip("/")
        system_name = options["system_name"]
        reset = options["reset"]
        with_instances = options["with_instances"] or options["bind_devices"]
        bind_devices = options["bind_devices"]
        robot_device_name = (options["robot_device"] or "").strip()
        zone_device_name = (options["zone_device"] or "").strip()
        dry_run = options["dry_run"]
        username = options["username"]
        session = self._build_authenticated_session(username)

        self.stdout.write(self.style.MIGRATE_HEADING("\n=== load_robafis_scenario ==="))
        self.stdout.write(f"  API base URL : {base_url}")
        self.stdout.write(f"  Sistema      : {system_name}")
        self.stdout.write(f"  Modelos dir  : {SCENARIOS_DIR}")
        self.stdout.write(f"  Instâncias   : {'sim' if with_instances else 'não'}")
        self.stdout.write(f"  Bind devices : {'sim' if bind_devices else 'não'}")
        if dry_run:
            self.stdout.write(self.style.WARNING("  ** DRY RUN — nenhuma escrita será feita **"))
        self.stdout.write("")

        self._check_api(session, base_url)

        system_id = self._get_or_create_system(session, base_url, system_name, dry_run)
        if dry_run and system_id is None:
            system_id = "<dry-run-id>"

        with transaction.atomic():
            if reset and system_id != "<dry-run-id>":
                self._reset_example_models(system_id, username, dry_run)
            results = self._load_models(session, base_url, system_id, dry_run)
            self._print_summary(results, dry_run)

            if with_instances and not dry_run:
                instance_map = self._ensure_instances(session, base_url, system_id, results)
                self._ensure_relationships(session, base_url, system_id, instance_map)
                if bind_devices:
                    self._bind_devices(
                        session,
                        base_url,
                        system_id,
                        instance_map,
                        robot_device_name=robot_device_name,
                        zone_device_name=zone_device_name,
                    )
            elif with_instances and dry_run:
                self.stdout.write(
                    self.style.WARNING(
                        "  [dry-run] Criação de 3 instâncias (Zone, Colony, Robot) e 2 relacionamentos ignorada"
                    )
                )
                if bind_devices:
                    self.stdout.write(
                        self.style.WARNING(
                            "  [dry-run] Binding de 12 propriedades ignorado"
                        )
                    )

    def _reset_example_models(self, system_id, username, dry_run):
        from orchestrator.models import DTDLModel, SystemContext

        system = SystemContext.objects.select_for_update().get(pk=system_id)
        if (
            system.description != SYSTEM_DESCRIPTION
            or not system.created_by
            or system.created_by.username != username
        ):
            raise CommandError(
                "Reset recusado: sistema nao identificado como demo ColonyAFIS criada por este usuario."
            )

        specs = {}
        for filename in MODEL_ORDER:
            path = SCENARIOS_DIR / filename
            if not path.exists():
                raise CommandError("Reset recusado: arquivos originais ColonyAFIS incompletos.")
            spec = json.loads(path.read_text(encoding="utf-8"))
            specs[spec["@id"]] = spec

        models = list(
            DTDLModel.objects.select_for_update().filter(
                system=system, dtdl_id__in=specs
            )
        )
        if any(model.specification != specs[model.dtdl_id] for model in models):
            raise CommandError(
                "Reset recusado: um modelo ColonyAFIS foi editado. Nenhum modelo removido."
            )

        queryset = DTDLModel.objects.filter(pk__in=[model.pk for model in models])
        collector = Collector(using=queryset.db)
        collector.collect(queryset)
        allowed = {
            "orchestrator.dtdlmodel",
            "orchestrator.modelelement",
            "orchestrator.modelrelationship",
        }
        affected = {model._meta.label_lower for model, rows in collector.data.items() if rows}
        affected.update(qs.model._meta.label_lower for qs in collector.fast_deletes if qs.exists())
        if affected - allowed:
            raise CommandError(
                "Reset recusado: modelos possuem instancias ou vinculos. Nenhum modelo removido."
            )

        self.stdout.write(
            f"Reset ColonyAFIS: {len(models)} modelos originais; outros cadastros preservados."
        )
        if not dry_run:
            queryset.delete()

    def _check_api(self, session, base_url):
        url = f"{base_url}/api/orchestrator/systems/"
        self.stdout.write(f"Verificando API em {url} ...")
        try:
            resp = session.get(url, timeout=10)
            resp.raise_for_status()
            self.stdout.write(self.style.SUCCESS(f"  ✓ API acessível (HTTP {resp.status_code})"))
        except requests.ConnectionError as exc:
            raise CommandError(
                f"Não foi possível conectar à API em {base_url}. "
                f"Certifique-se de que o middleware está rodando. Detalhe: {exc}"
            )
        except requests.HTTPError as exc:
            raise CommandError(f"API retornou erro: {exc}")

    def _build_authenticated_session(self, username):
        user = get_user_model().objects.filter(username=username).first()
        if not user:
            raise CommandError(
                f"Usuário '{username}' não encontrado. Ajuste --username ou garanta que o superuser exista."
            )
        client = Client()
        client.force_login(user)
        return _DjangoClientSession(client)

    def _get_or_create_system(self, session, base_url, name, dry_run):
        resp = session.get(f"{base_url}/api/orchestrator/systems/", timeout=10)
        resp.raise_for_status()
        systems = resp.json()

        matches = [s for s in systems if s["name"] == name]
        if len(matches) > 1:
            raise CommandError(
                "Há sistemas com nomes duplicados. Resolva a ambiguidade antes de carregar ou resetar o cenário."
            )
        if matches:
            system_id = matches[0]["id"]
            self.stdout.write(
                self.style.SUCCESS(f"Sistema '{name}' já existe (id={system_id}).")
            )
            return system_id

        self.stdout.write(f"Criando SystemContext '{name}' ...")
        if dry_run:
            self.stdout.write(
                self.style.WARNING("  [dry-run] POST /api/orchestrator/systems/ ignorado")
            )
            return None

        payload = {"name": name, "description": SYSTEM_DESCRIPTION}
        resp = session.post(f"{base_url}/api/orchestrator/systems/", json=payload, timeout=15)
        if resp.status_code not in (200, 201):
            raise CommandError(f"Falha ao criar sistema: HTTP {resp.status_code} — {resp.text}")
        system = resp.json()
        self.stdout.write(
            self.style.SUCCESS(f"  ✓ Sistema criado: {system['name']} (id={system['id']})")
        )
        return system["id"]

    def _load_models(self, session, base_url, system_id, dry_run):
        results = []

        for filename in MODEL_ORDER:
            json_path = SCENARIOS_DIR / filename
            if not json_path.exists():
                self.stdout.write(
                    self.style.WARNING(f"  ⚠ Arquivo não encontrado: {json_path} — pulando")
                )
                results.append({"file": filename, "status": "missing"})
                continue

            spec = json.loads(json_path.read_text(encoding="utf-8"))
            display_name = spec.get("displayName") or spec.get("@id", filename)
            self.stdout.write(f"\nProcessando {filename} ({display_name}) ...")

            if dry_run:
                self.stdout.write(
                    self.style.WARNING(
                        f"  [dry-run] POST /api/orchestrator/systems/{system_id}/dtdlmodels/ ignorado"
                    )
                )
                results.append({"file": filename, "model": display_name, "status": "dry-run"})
                continue

            existing_id = self._find_existing_model(session, base_url, system_id, spec.get("@id"))
            if existing_id is not None:
                self.stdout.write(
                    self.style.SUCCESS(f"  → já existe (id={existing_id}), pulando.")
                )
                results.append(
                    {"file": filename, "model": display_name, "status": "skipped", "id": existing_id}
                )
                continue

            payload = {"name": display_name, "specification": spec}
            url = f"{base_url}/api/orchestrator/systems/{system_id}/dtdlmodels/"
            try:
                resp = session.post(url, json=payload, timeout=30)
            except requests.Timeout:
                self.stdout.write(
                    self.style.ERROR(f"  ✗ Timeout ao processar {filename}. Parser demorou demais?")
                )
                results.append({"file": filename, "model": display_name, "status": "timeout"})
                continue

            if resp.status_code not in (200, 201):
                self.stdout.write(
                    self.style.ERROR(f"  ✗ HTTP {resp.status_code}: {resp.text[:300]}")
                )
                results.append(
                    {
                        "file": filename,
                        "model": display_name,
                        "status": "error",
                        "detail": resp.text[:300],
                    }
                )
                continue

            model = resp.json()
            parsed = model.get("parsed_specification") or {}
            n_elements = len(parsed.get("modelElements", [])) if isinstance(parsed, dict) else "?"
            n_relations = len(parsed.get("modelRelationships", [])) if isinstance(parsed, dict) else "?"
            self.stdout.write(
                self.style.SUCCESS(
                    f"  ✓ {display_name} criado (id={model['id']}) — "
                    f"{n_elements} elements, {n_relations} relationships"
                )
            )
            results.append(
                {"file": filename, "model": display_name, "status": "created", "id": model["id"]}
            )

        return results

    def _find_existing_model(self, session, base_url, system_id, dtdl_id):
        if not dtdl_id:
            return None
        url = f"{base_url}/api/orchestrator/systems/{system_id}/dtdlmodels/"
        try:
            resp = session.get(url, timeout=10)
            resp.raise_for_status()
            for model in resp.json():
                if model.get("dtdl_id") == dtdl_id:
                    return model["id"]
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            raise CommandError(
                "Não foi possível conferir os modelos existentes; carga interrompida para evitar duplicatas."
            ) from exc
        return None

    def _ensure_instances(self, session, base_url, system_id, model_results):
        from orchestrator.models import DigitalTwinInstance

        self.stdout.write(self.style.MIGRATE_HEADING("\n=== Instâncias ColonyAFIS ==="))
        model_ids = {r["model"]: r["id"] for r in model_results if r.get("id")}
        existing_by_model = {}
        for inst in DigitalTwinInstance.objects.filter(model__system_id=system_id).select_related("model"):
            existing_by_model.setdefault(inst.model.name, inst)

        instance_map = {}
        for spec in INSTANCE_SPECS:
            model_name = spec["model_name"]
            desired_name = spec["name"]
            model_id = model_ids.get(model_name)
            if not model_id:
                self.stdout.write(
                    self.style.WARNING(f"  ⚠ Modelo '{model_name}' sem ID — pulando instância")
                )
                continue

            existing = existing_by_model.get(model_name)
            if existing is not None:
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  → {model_name} já possui instância (id={existing.id}, name='{existing.name}')"
                    )
                )
                instance_map[model_name] = existing.id
                continue

            resp = session.post(
                f"{base_url}/api/orchestrator/systems/{system_id}/instances/",
                json={"dtdl_model_id": model_id},
                timeout=15,
            )
            if resp.status_code not in (200, 201):
                raise CommandError(
                    f"Falha ao criar instância '{desired_name}': HTTP {resp.status_code} — {resp.text}"
                )
            inst_id = resp.json()["id"]
            DigitalTwinInstance.objects.filter(pk=inst_id).update(name=desired_name)
            self.stdout.write(
                self.style.SUCCESS(f"  ✓ Instância '{desired_name}' criada (id={inst_id})")
            )
            instance_map[model_name] = inst_id

        return instance_map

    def _ensure_relationships(self, session, base_url, system_id, instance_map):
        self.stdout.write(self.style.MIGRATE_HEADING("\n=== Relacionamentos ColonyAFIS ==="))
        payload = []
        for rel in RELATIONSHIP_SPECS:
            src_id = instance_map.get(rel["source_model"])
            tgt_id = instance_map.get(rel["target_model"])
            if not src_id or not tgt_id:
                self.stdout.write(
                    self.style.WARNING(
                        f"  ⚠ Relacionamento '{rel['relationship_name']}' ignorado (instância ausente)"
                    )
                )
                continue
            payload.append(
                {
                    "relationship_name": rel["relationship_name"],
                    "source_instance_id": src_id,
                    "target_instance_id": tgt_id,
                }
            )

        if not payload:
            return

        resp = session.post(
            f"{base_url}/api/orchestrator/systems/{system_id}/instances/relationships/",
            json=payload,
            timeout=15,
        )
        if resp.status_code not in (200, 201):
            raise CommandError(
                f"Falha ao criar relacionamentos: HTTP {resp.status_code} — {resp.text}"
            )
        for rel in payload:
            self.stdout.write(
                self.style.SUCCESS(
                    f"  ✓ {rel['source_instance_id']} --{rel['relationship_name']}--> {rel['target_instance_id']}"
                )
            )

    def _match_device(self, devices, explicit_name, type_set, name_tokens):
        if explicit_name:
            return next((d for d in devices if d.get("name") == explicit_name), None)
        for d in devices:
            dtype = (d.get("type_name") or "").strip().lower()
            if dtype in type_set:
                return d
        for d in devices:
            name = (d.get("name") or "").strip().lower()
            if any(tok in name for tok in name_tokens):
                return d
        return None

    def _bind_devices(
        self,
        session,
        base_url,
        system_id,
        instance_map,
        robot_device_name="",
        zone_device_name="",
    ):
        self.stdout.write(self.style.MIGRATE_HEADING("\n=== Binding de Propriedades ==="))
        resp = session.get(f"{base_url}/api/facade/devices/", timeout=10)
        if resp.status_code != 200:
            self.stdout.write(
                self.style.WARNING(
                    f"  ⚠ Não foi possível listar devices (HTTP {resp.status_code}); bindings pulados."
                )
            )
            return

        devices = resp.json()
        if not devices:
            self.stdout.write(
                self.style.WARNING(
                    "  ⚠ Nenhum device cadastrado em facade.Device. Descubra os devices no ThingsBoard e reexecute com --bind-devices."
                )
            )
            return

        targets = [
            ("Robot", robot_device_name, ROBOT_DEVICE_TYPES, ("robot", "megapi", "colonyrobot")),
            ("Zone", zone_device_name, ZONE_DEVICE_TYPES, ("zone", "habitat", "arena", "colonyzone")),
        ]
        total_bound = 0
        for model_name, explicit, type_set, tokens in targets:
            inst_id = instance_map.get(model_name)
            if not inst_id:
                continue
            device = self._match_device(devices, explicit, type_set, tokens)
            if not device:
                self.stdout.write(
                    self.style.WARNING(
                        f"  ⚠ Nenhum device encontrado para '{model_name}' — pulando bindings."
                    )
                )
                continue

            dev_props = {p["name"]: p["id"] for p in (device.get("properties") or [])}
            inst_resp = session.get(
                f"{base_url}/api/orchestrator/systems/{system_id}/instances/{inst_id}",
                timeout=10,
            )
            inst_resp.raise_for_status()
            dt_props = inst_resp.json().get("digitaltwininstanceproperty_set") or []

            for dt_prop in dt_props:
                prop_name = dt_prop.get("name")
                dev_prop_id = dev_props.get(prop_name)
                if dev_prop_id is None:
                    self.stdout.write(
                        self.style.WARNING(
                            f"    ⚠ Propriedade '{prop_name}' ausente no device '{device['name']}'"
                        )
                    )
                    continue
                if dt_prop.get("device_property") == dev_prop_id:
                    self.stdout.write(
                        f"    → {model_name}.{prop_name} já vinculada a {device['name']}.{prop_name}"
                    )
                    continue

                connect_url = (
                    f"{base_url}/api/orchestrator/systems/{system_id}"
                    f"/instances/{inst_id}/properties/{dt_prop['id']}/connect/"
                )
                cresp = session.post(
                    connect_url,
                    json={"property_id": dt_prop["id"], "device_property_id": dev_prop_id},
                    timeout=10,
                )
                if cresp.status_code not in (200, 201):
                    self.stdout.write(
                        self.style.ERROR(
                            f"    ✗ Falha ao vincular {model_name}.{prop_name}: HTTP {cresp.status_code} — {cresp.text}"
                        )
                    )
                    continue
                total_bound += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f"    ✓ {model_name}.{prop_name} -> {device['name']}.{prop_name}"
                    )
                )

        self.stdout.write(f"  Novos bindings aplicados: {total_bound}")

    def _print_summary(self, results, dry_run):
        self.stdout.write(self.style.MIGRATE_HEADING("\n=== Sumário ==="))
        counts = {"created": 0, "skipped": 0, "error": 0, "timeout": 0, "missing": 0, "dry-run": 0}
        for r in results:
            status = r["status"]
            counts[status] = counts.get(status, 0) + 1
            icon = {
                "created": "✓",
                "skipped": "→",
                "error": "✗",
                "timeout": "⏱",
                "missing": "⚠",
                "dry-run": "○",
            }.get(status, "?")
            colour = {
                "created": self.style.SUCCESS,
                "skipped": self.style.SUCCESS,
                "error": self.style.ERROR,
                "timeout": self.style.ERROR,
                "missing": self.style.WARNING,
                "dry-run": self.style.WARNING,
            }.get(status, str)
            self.stdout.write(colour(f"  {icon} [{status:8s}] {r.get('model', r['file'])}"))

        self.stdout.write("")
        self.stdout.write(
            f"  Total: {len(results)} modelos | "
            f"criados={counts['created']} skipped={counts['skipped']} "
            f"errors={counts['error'] + counts['timeout'] + counts['missing']}"
        )
        if dry_run:
            self.stdout.write(self.style.WARNING("\n  (dry-run — nenhuma mudança persistida)"))
        elif counts["error"] + counts["timeout"] + counts["missing"] > 0:
            self.stdout.write(
                self.style.ERROR("\n  Atenção: alguns modelos falharam. Verifique os logs acima.")
            )
            sys.exit(1)
        else:
            self.stdout.write(
                self.style.SUCCESS("\n  Modelos ColonyAFIS carregados com sucesso!")
            )
