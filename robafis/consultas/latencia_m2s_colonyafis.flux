// ColonyAFIS M2S RPC Latency Report (MiddTS -> Simulador)
// Standalone Flux query (HTTP 200 ready against /api/v2/query; no Grafana template vars)

middts_sent = from(bucket: "iot_data")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "latency_measurement")
  |> filter(fn: (r) => r["source"] == "middts")
  |> filter(fn: (r) => r._field == "sent_timestamp")
  |> map(fn: (r) => ({ r with sent_timestamp: r._value }))
  |> keep(columns: ["_time", "sensor", "sent_timestamp"])

simulator_received = from(bucket: "iot_data")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "latency_measurement")
  |> filter(fn: (r) => r["source"] == "simulator")
  |> filter(fn: (r) => r._field == "received_timestamp")
  |> map(fn: (r) => ({ r with received_timestamp: r._value }))
  |> keep(columns: ["_time", "sensor", "received_timestamp"])

joined = join(tables: {s: middts_sent, r: simulator_received}, on: ["sensor"])
  |> map(fn: (r) => ({
    _time: r._time_r,
    sensor: r.sensor,
    sent_timestamp: r.sent_timestamp,
    received_timestamp: r.received_timestamp,
    latency_ms: float(v: (r.received_timestamp - r.sent_timestamp)),
    time_diff_ns: int(v: r._time_r) - int(v: r._time_s)
  }))
  |> filter(fn: (r) => exists r.sent_timestamp and exists r.received_timestamp)
  |> filter(fn: (r) => r.latency_ms >= 0.0 and r.latency_ms < 5000.0)
  |> filter(fn: (r) => r.time_diff_ns >= 0 and r.time_diff_ns < 30000000000)

per_event = joined
  |> group(columns: ["sensor", "sent_timestamp"])
  |> min(column: "latency_ms")
  |> group()

per_event
  |> yield(name: "m2s_events")

per_event
  |> mean(column: "latency_ms")
  |> yield(name: "m2s_mean_global")

per_event
  |> quantile(column: "latency_ms", q: 0.95)
  |> yield(name: "m2s_p95_global")

per_event
  |> max(column: "latency_ms")
  |> yield(name: "m2s_max_global")

per_event
  |> count(column: "latency_ms")
  |> yield(name: "m2s_count_global")
