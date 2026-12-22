import json
from pathlib import Path

from django.test import SimpleTestCase

from orchestrator.models import ModelElement


ROOT = Path(__file__).resolve().parents[1]
ROBAFIS_MODEL_DIR = ROOT / "robafis" / "modelos"
MAPPINGS_PATH = ROOT / "orchestrator" / "config" / "device_type_mappings.json"


class RobAFISDTDLModelsTests(SimpleTestCase):
    EXPECTED_CONTEXT = ["dtmi:dtdl:context;3", "dtmi:dtdl:extension:causal;1"]

    def _load(self, filename):
        return json.loads((ROBAFIS_MODEL_DIR / filename).read_text(encoding="utf-8"))

    def test_zone_model_schema(self):
        spec = self._load("Zone.json")
        self.assertEqual(spec["@context"], self.EXPECTED_CONTEXT)
        self.assertEqual(spec["@id"], "dtmi:robafis:colonyafis:Zone;1")
        props = {c["name"]: c["schema"] for c in spec["contents"] if c["@type"] == "Property"}
        self.assertEqual(
            props,
            {
                "zoneState": "string",
                "occupiedBy": "string",
                "occupancyDurationMs": "double",
            },
        )

    def test_colony_model_schema(self):
        spec = self._load("Colony.json")
        self.assertEqual(spec["@context"], self.EXPECTED_CONTEXT)
        self.assertEqual(spec["@id"], "dtmi:robafis:colonyafis:Colony;1")
        rels = {c["name"]: c["target"] for c in spec["contents"] if c["@type"] == "Relationship"}
        self.assertEqual(rels, {"hasZone": "dtmi:robafis:colonyafis:Zone;1"})

    def test_robot_model_schema_and_causal_properties(self):
        spec = self._load("Robot.json")
        self.assertEqual(spec["@context"], self.EXPECTED_CONTEXT)
        self.assertEqual(spec["@id"], "dtmi:robafis:colonyafis:Robot;1")
        props = {}
        causal = set()
        rels = {}
        for item in spec["contents"]:
            if item["@type"] == "Relationship":
                rels[item["name"]] = item["target"]
            else:
                types = item["@type"] if isinstance(item["@type"], list) else [item["@type"]]
                props[item["name"]] = item["schema"]
                if "Causal" in types:
                    causal.add(item["name"])
        self.assertEqual(len(props), 9)
        self.assertEqual(causal, {"stopRequested", "missionActive"})
        self.assertEqual(rels, {"belongsTo": "dtmi:robafis:colonyafis:Colony;1"})

    def test_device_type_mappings_cover_all_12_properties(self):
        mappings = json.loads(MAPPINGS_PATH.read_text(encoding="utf-8"))
        for key in ("LightBulb", "AirConditioner", "Pump", "Irrigation", "Pool"):
            self.assertIn(key, mappings)
        for robot_key in ("ColonyRobot", "Robot"):
            by_name = {entry["name"]: entry for entry in mappings[robot_key]}
            self.assertEqual(len(by_name), 9)
            self.assertEqual(by_name["stopRequested"]["rpc_write_method"], "setStopRequested")
            self.assertEqual(by_name["missionActive"]["rpc_write_method"], "setMissionActive")
        for zone_key in ("ColonyZone", "Zone"):
            by_name = {entry["name"]: entry for entry in mappings[zone_key]}
            self.assertEqual(set(by_name.keys()), {"zoneState", "occupiedBy", "occupancyDurationMs"})

    def test_model_element_is_causal(self):
        causal_el = ModelElement(
            element_id="1",
            element_type="Property",
            name="stopRequested",
            supplement_types=["dtmi:dtdl:extension:causal:v1:Causal"],
        )
        normal_el = ModelElement(
            element_id="2",
            element_type="Property",
            name="missionState",
            supplement_types=[],
        )
        self.assertTrue(causal_el.isCausal())
        self.assertFalse(normal_el.isCausal())


class RobAFISPhase4ArtifactsTests(SimpleTestCase):
    def test_flux_queries_are_standalone_and_valid(self):
        consultas_dir = ROOT / "robafis" / "consultas"
        expected = [
            "latencia_s2m_colonyafis.flux",
            "latencia_m2s_colonyafis.flux",
            "resumo_telemetria_colonyafis.flux",
        ]
        for filename in expected:
            path = consultas_dir / filename
            self.assertTrue(path.exists(), f"Missing Flux query: {path}")
            body = path.read_text(encoding="utf-8")
            self.assertIn('from(bucket: "iot_data")', body)
            self.assertNotIn("v.timeRangeStart", body)
            self.assertNotIn("v.timeRangeStop", body)
            self.assertIn("yield(", body)

        self.assertIn("device_data", (consultas_dir / "latencia_s2m_colonyafis.flux").read_text(encoding="utf-8"))
        self.assertIn("latency_measurement", (consultas_dir / "latencia_m2s_colonyafis.flux").read_text(encoding="utf-8"))

    def test_phase4_scripts_exist_and_compare_runs_works(self):
        import sys

        robafis_dir = ROOT / "robafis"
        self.assertTrue((robafis_dir / "executar_medicoes.py").exists())
        self.assertTrue((robafis_dir / "comparar_baseline.py").exists())

        if str(robafis_dir) not in sys.path:
            sys.path.insert(0, str(robafis_dir))
        from comparar_baseline import compare_runs

        comp = compare_runs({"profiles": {}})
        self.assertFalse(comp["all_passed"])
        self.assertEqual(len(comp["matrix"]), 9)
