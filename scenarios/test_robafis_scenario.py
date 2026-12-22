"""SQLite-only verification checks for the ColonyAFIS (RobAFIS 2027) scenario.

Run inside the middleware container or any Python env with Django installed:
    python scenarios/test_robafis_scenario.py
"""
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from django.conf import settings

if not settings.configured:
    settings.configure(
        SECRET_KEY="test",
        USE_NEO4J=False,
        USE_INFLUX_TO_EVALUATE=False,
        INFLUXDB_HOST="unused",
        INFLUXDB_PORT=8086,
        INFLUXDB_BUCKET="unused",
        INFLUXDB_ORGANIZATION="unused",
        INFLUXDB_TOKEN="unused",
        INSTALLED_APPS=[
            "django.contrib.auth",
            "django.contrib.contenttypes",
            "core",
            "facade",
            "orchestrator",
        ],
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        DEFAULT_AUTO_FIELD="django.db.models.AutoField",
    )

import django

django.setup()

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management.base import CommandError
from django.db import connection, models, transaction

from facade.models import Property
from orchestrator.models import DTDLModel, DigitalTwinInstance, ModelElement, SystemContext


MODEL_DIR = ROOT / "robafis" / "modelos"
MAPPINGS_PATH = ROOT / "orchestrator" / "config" / "device_type_mappings.json"
COMMAND_PATH = ROOT / "orchestrator" / "management" / "commands" / "load_robafis_scenario.py"


def setup_schema():
    with connection.schema_editor() as editor:
        for model in apps.get_models():
            for field in model._meta.local_fields:
                if isinstance(field, models.CharField) and field.max_length is None:
                    field.max_length = 255
            editor.create_model(model)


def test_dtdl_models():
    expected_context = ["dtmi:dtdl:context;3", "dtmi:dtdl:extension:causal;1"]
    specs = {}
    for filename in ("Zone.json", "Colony.json", "Robot.json"):
        path = MODEL_DIR / filename
        assert path.exists(), f"Missing model file: {path}"
        spec = json.loads(path.read_text(encoding="utf-8"))
        assert spec["@context"] == expected_context, f"Unexpected @context in {filename}"
        assert spec["@type"] == "Interface"
        specs[filename] = spec

    zone_props = {c["name"]: c["schema"] for c in specs["Zone.json"]["contents"] if c["@type"] == "Property"}
    assert zone_props == {
        "zoneState": "string",
        "occupiedBy": "string",
        "occupancyDurationMs": "double",
    }

    colony_rels = {
        c["name"]: c["target"] for c in specs["Colony.json"]["contents"] if c["@type"] == "Relationship"
    }
    assert colony_rels == {"hasZone": "dtmi:robafis:colonyafis:Zone;1"}

    robot_contents = specs["Robot.json"]["contents"]
    robot_props = {}
    robot_causal = set()
    robot_rels = {}
    for item in robot_contents:
        itype = item["@type"]
        if itype == "Relationship":
            robot_rels[item["name"]] = item["target"]
        else:
            types = itype if isinstance(itype, list) else [itype]
            assert "Property" in types
            robot_props[item["name"]] = item["schema"]
            if "Causal" in types:
                robot_causal.add(item["name"])

    assert robot_props == {
        "missionState": "string",
        "resourceType": "string",
        "targetZone": "string",
        "environmentState": "string",
        "motionState": "string",
        "faultReason": "string",
        "resumeRequired": "boolean",
        "stopRequested": "boolean",
        "missionActive": "boolean",
    }
    assert robot_causal == {"stopRequested", "missionActive"}
    assert robot_rels == {"belongsTo": "dtmi:robafis:colonyafis:Colony;1"}


def test_device_type_mappings():
    mappings = json.loads(MAPPINGS_PATH.read_text(encoding="utf-8"))
    for house_key in ("LightBulb", "Pump", "Irrigation", "Temperature Sensor", "Soil Humidity Sensor", "AirConditioner", "Pool"):
        assert house_key in mappings, f"House 2.0 mapping removed: {house_key}"

    for robot_key in ("ColonyRobot", "Robot"):
        assert robot_key in mappings
        by_name = {entry["name"]: entry for entry in mappings[robot_key]}
        assert len(by_name) == 9
        assert by_name["stopRequested"]["rpc_write_method"] == "setStopRequested"
        assert by_name["missionActive"]["rpc_write_method"] == "setMissionActive"
        assert by_name["missionState"]["type"] == "String"
        assert by_name["resumeRequired"]["type"] == "Boolean"

    for zone_key in ("ColonyZone", "Zone"):
        assert zone_key in mappings
        by_name = {entry["name"]: entry for entry in mappings[zone_key]}
        assert set(by_name.keys()) == {"zoneState", "occupiedBy", "occupancyDurationMs"}
        assert by_name["occupancyDurationMs"]["type"] == "Double"


def test_property_string_and_causal():
    choices = dict(Property.TYPE_CHOICES)
    assert "String" in choices
    prop_str = Property(name="missionState", type="String", value="collecting")
    assert prop_str.get_value() == "collecting"
    prop_bool_true = Property(name="resumeRequired", type="Boolean", value="1")
    assert prop_bool_true.get_value() is True
    prop_bool_false = Property(name="resumeRequired", type="Boolean", value="false")
    assert prop_bool_false.get_value() is False

    causal_elem = ModelElement(
        element_id="1",
        element_type="Property",
        name="stopRequested",
        supplement_types=["dtmi:dtdl:extension:causal:v1:Causal"],
    )
    state_elem = ModelElement(
        element_id="2",
        element_type="Property",
        name="missionState",
        supplement_types=[],
    )
    assert causal_elem.isCausal() is True
    assert state_elem.isCausal() is False


def test_reset_protections():
    ns = {"__file__": str(COMMAND_PATH), "__name__": "isolated_robafis_command"}
    exec(compile(COMMAND_PATH.read_text(encoding="utf-8"), ns["__file__"], "exec"), ns)
    command = ns["Command"](stdout=io.StringIO())
    assert ns["MODEL_ORDER"] == ["Zone.json", "Colony.json", "Robot.json"]

    user = get_user_model().objects.create(username="tester")
    system = SystemContext.objects.create(
        name=ns["SYSTEM_NAME"], description=ns["SYSTEM_DESCRIPTION"], created_by=user
    )
    spec = json.loads((ns["SCENARIOS_DIR"] / ns["MODEL_ORDER"][0]).read_text(encoding="utf-8"))

    def add_model(target_sys, specification):
        model = DTDLModel(
            system=target_sys,
            name="Test",
            dtdl_id=specification["@id"],
            specification=specification,
        )
        DTDLModel.objects.bulk_create([model])
        return model

    def reset(dry_run=False):
        with transaction.atomic():
            command._reset_example_models(system.pk, "tester", dry_run)

    original = add_model(system, spec)
    custom = add_model(system, {"@id": "dtmi:custom:model;1"})
    other = SystemContext.objects.create(name="Other", description="User system", created_by=user)
    other_model = add_model(other, spec)

    reset(dry_run=True)
    assert DTDLModel.objects.filter(pk=original.pk).exists()

    # Edited model must be refused
    DTDLModel.objects.filter(pk=original.pk).update(specification={**spec, "displayName": "Edited"})
    try:
        reset()
    except CommandError:
        pass
    else:
        raise AssertionError("Edited model was deleted")

    DTDLModel.objects.filter(pk=original.pk).update(specification=spec)

    # Model with instances must be refused
    inst = DigitalTwinInstance(model=original, name="Zone (habitat)")
    DigitalTwinInstance.objects.bulk_create([inst])
    try:
        reset()
    except CommandError:
        pass
    else:
        raise AssertionError("In-use model was deleted")
    DigitalTwinInstance.objects.filter(pk=inst.pk).delete()

    # Simulated failure inside transaction must roll back deletion
    try:
        with transaction.atomic():
            reset()
            raise RuntimeError("Simulated parser failure")
    except RuntimeError:
        pass
    assert DTDLModel.objects.filter(pk=original.pk).exists()

    # Clean reset removes only original ColonyAFIS models
    reset()
    assert not DTDLModel.objects.filter(pk=original.pk).exists()
    assert DTDLModel.objects.filter(pk__in=[custom.pk, other_model.pk]).count() == 2

    # Unrecognized system description must be refused
    system.description = "Modified by user"
    system.save()
    try:
        reset()
    except CommandError:
        pass
    else:
        raise AssertionError("Unrecognized system accepted")


if __name__ == "__main__":
    setup_schema()
    test_dtdl_models()
    test_device_type_mappings()
    test_property_string_and_causal()
    test_reset_protections()
    print("PASS: ColonyAFIS DTDL v3 models, mappings, String/Causal support, and protected reset verified")
