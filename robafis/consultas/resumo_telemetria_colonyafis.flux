// ColonyAFIS Recent Telemetry Audit Report
// Standalone Flux query (HTTP 200 ready against /api/v2/query; no Grafana template vars)

from(bucket: "iot_data")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "device_data")
  |> filter(fn: (r) =>
    r._field == "missionState" or
    r._field == "motionState" or
    r._field == "environmentState" or
    r._field == "faultReason" or
    r._field == "zoneState" or
    r._field == "occupancyDurationMs"
  )
  |> sort(columns: ["_time"], desc: true)
  |> limit(n: 100)
  |> yield(name: "colonyafis_telemetry_recent")
