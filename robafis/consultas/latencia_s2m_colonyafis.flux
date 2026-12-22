// ColonyAFIS S2M Latency Report (Simulador -> MiddTS)
// Standalone Flux query (HTTP 200 ready against /api/v2/query; no Grafana template vars)

simulator = from(bucket: "iot_data")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "device_data")
  |> filter(fn: (r) => r["source"] == "simulator")
  |> filter(fn: (r) => r._field == "sent_timestamp")
  |> map(fn: (r) => ({
    r with
    sent_timestamp: r._value,
    link_profile: if exists r.link_profile then r.link_profile else "nominal"
  }))
  |> keep(columns: ["_time", "sensor", "link_profile", "sent_timestamp"])

middts = from(bucket: "iot_data")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "device_data")
  |> filter(fn: (r) => r["source"] == "middts")
  |> filter(fn: (r) => r._field == "received_timestamp")
  |> map(fn: (r) => ({ r with received_timestamp: r._value }))
  |> keep(columns: ["_time", "sensor", "received_timestamp"])

joined = join(tables: {s: simulator, m: middts}, on: ["sensor"])
  |> map(fn: (r) => ({
    _time: r._time_m,
    sensor: r.sensor,
    link_profile: r.link_profile,
    sent_timestamp: r.sent_timestamp,
    received_timestamp: r.received_timestamp,
    latency_ms: float(v: (r.received_timestamp - r.sent_timestamp)),
    time_diff_ns: int(v: r._time_m) - int(v: r._time_s)
  }))
  |> filter(fn: (r) => exists r.sent_timestamp and exists r.received_timestamp)
  |> filter(fn: (r) => r.latency_ms >= 0.0 and r.latency_ms < 5000.0)
  |> filter(fn: (r) => r.time_diff_ns >= 0 and r.time_diff_ns < 30000000000)

per_event = joined
  |> group(columns: ["sensor", "link_profile", "sent_timestamp"])
  |> min(column: "latency_ms")
  |> group()

per_event
  |> yield(name: "s2m_events")

per_event
  |> group(columns: ["link_profile"])
  |> mean(column: "latency_ms")
  |> yield(name: "s2m_mean_by_profile")

per_event
  |> group(columns: ["link_profile"])
  |> quantile(column: "latency_ms", q: 0.95)
  |> yield(name: "s2m_p95_by_profile")

per_event
  |> group(columns: ["link_profile"])
  |> max(column: "latency_ms")
  |> yield(name: "s2m_max_by_profile")

per_event
  |> group(columns: ["link_profile"])
  |> count(column: "latency_ms")
  |> yield(name: "s2m_count_by_profile")
