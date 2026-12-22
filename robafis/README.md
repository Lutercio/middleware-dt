# ColonyAFIS (RobAFIS 2027) no MiddTS — Fase 1

Esta pasta concentra a modelagem semântica **DTDL v3 + extensão causal**, o template de ambiente local com **ThingsBoard em Docker** e os scripts de provisionamento do robô **ColonyAFIS** no repositório `middleware-dt`.

## Modelo semântico (DTDL v3 + Causal)

Os arquivos em [`modelos/`](modelos/) seguem a ordem de dependência bottom-up (`Zone` → `Colony` → `Robot`):

| Interface | DTMI | Relacionamento | Propriedades |
| --- | --- | --- | --- |
| `Zone` | `dtmi:robafis:colonyafis:Zone;1` | — | `zoneState` (`string`), `occupiedBy` (`string`), `occupancyDurationMs` (`double`) |
| `Colony` | `dtmi:robafis:colonyafis:Colony;1` | `hasZone` → `Zone;1` | — |
| `Robot` | `dtmi:robafis:colonyafis:Robot;1` | `belongsTo` → `Colony;1` | `missionState`, `resourceType`, `targetZone`, `environmentState`, `motionState`, `faultReason` (`string`), `resumeRequired` (`boolean`), **`stopRequested`** (`boolean`, `Causal`), **`missionActive`** (`boolean`, `Causal`) |

Total: **3 interfaces**, **3 instâncias**, **2 relacionamentos** e **12 propriedades** (2 causais mapeadas para RPC bidirecional).

## Ajustes feitos no `middleware-dt`

- `facade/models.py` e `facade/migrations/0006_alter_property_type_add_string.py`: suporte explícito ao tipo `String` em `Property.TYPE_CHOICES` e `Property.get_value()`, além de conversão case-insensitive para `Boolean`.
- `facade/models.py` (`Property.call_rpc`): perfis `wifi_arena` (`0.80 s`, 2 retries) e `degraded_rf` (`1.50 s`, 3 retries) e overrides opcionais `M2S_RPC_TIMEOUT_S` / `M2S_RPC_RETRIES`.
- `orchestrator/config/device_type_mappings.json`: mapeamentos `ColonyRobot`/`Robot` e `ColonyZone`/`Zone` preservando os tipos do cenário House 2.0.
- `docker-compose.yml`: serviço opcional `thingsboard` no perfil `thingsboard` (`:9090` HTTP e `:1883` MQTT) e encaminhamento das variáveis `NETWORK_PROFILE`, `M2S_RPC_TIMEOUT_S` e `M2S_RPC_RETRIES`.

## Subindo o ambiente local

1. Copie o template de ambiente na raiz do `middleware-dt`:
   ```bash
   cp robafis/.env.robafis.example .env
   ```
2. Garanta que os repositórios irmãos `iot_simulator` e `middts-client` estejam acessíveis (use `SIMULATOR_CONTEXT=../iot_simulator` e `CLIENT_CONTEXT=../middts-client` se estiverem fora de `middleware-dt/`).
3. Suba a stack com ThingsBoard local:
   ```bash
   make up-robafis
   ```
4. Aplique as migrations e carregue o cenário ColonyAFIS:
   ```bash
   make migrate
   make seed-robafis
   ```
   (Para simular sem gravar: `make seed-robafis ARGS="--dry-run"`; para reset protegido apenas dos modelos originais sem instâncias: `make reset-robafis`.)

## Provisionamento remoto (standalone)

Também é possível provisionar a partir de fora do container contra a API REST do MiddTS:

```bash
python robafis/provisionar.py --base-url http://localhost:8000 --with-instances
python robafis/provisionar.py --base-url http://localhost:8000 --gateway-id 1 --discover --with-instances --bind-devices
```

## Testes da Fase 1

Com o container `middleware` em execução:

```bash
docker compose exec -T middleware python manage.py migrate
docker compose exec -T middleware python manage.py test facade orchestrator
docker compose exec -T middleware python scenarios/test_robafis_scenario.py
```

## Fase 2 — Simulador ColonyAFIS (`:8001`)

O simulador `iot_simulator` agora inclui:
- Template [`colonyafis.json`](../../iot_simulator/colonyafis.json) (`ColonyRobot` + `ColonyZone`) com metadados RPC em `SHARED_SCOPE`.
- Máquina de estados `devices/colony_robot.py` persistida atomicamente em `runtime/colony_robot_state.json`, com parada prioritária (`< 3 s`), ciclo coleta/entrega (`< 2 min`), exclusão mútua e watchdog de jazida (`< 20 s`), perda de comunicação sem auto-retomada, deduplicação de comandos e bloqueio de retomada implícita.
- Publicação MQTT **QoS 1** e handlers RPC bidirecionais (`setStopRequested`, `setMissionActive`, `checkStatus`) em `send_telemetry.py` e `rpc_handlers.py`, com formatação segura de strings no InfluxDB.
- Painel interativo **COLONYAFIS — MEGAPI & AMBIENTE** em `http://localhost:8001/dashboard/` (endpoints `GET /api/colony/status/` e `POST /api/colony/action/`, incluindo opção **Enviar parada/retomada via MiddTS RPC**).

Fluxo completo após `make up-robafis` e `make migrate`:

```bash
make seed-robafis-devices
make discover-devices
make seed-robafis
```

Testes do simulador:

```bash
docker compose --profile simulator exec -T simulator python manage.py test devices
docker compose --profile simulator exec -T simulator python test_colony_robot.py
```

## Fase 3 — Perfis de enlace e cenários adversos (Ensaio 6)

O simulador `iot_simulator` foi estendido com:
- **3 perfis de enlace emulados** (selecionáveis na dashboard `:8001` e preservados em `reset_robot()`):
  - `nominal`: `0 ± 0 ms`, `0%` perda de heartbeat S2M, freio `350 ms`.
  - `wifi_arena`: `80 ± 40 ms`, `2%` perda de heartbeat S2M, freio `550 ms`.
  - `degraded_rf`: `220 ± 90 ms`, `8%` perda de heartbeat S2M, freio `750 ms`.
  - Somente heartbeats periódicos (`is_heartbeat=True`) sofrem descarte; transições de estado e respostas RPC são sempre transmitidas (com atraso/jitter e tag `link_profile` no InfluxDB).
- **4 cenários adversos do Ensaio 6** (grade 4×4 de 16 botões na dashboard):
  - `6a` (`inject_off_axis_obstacle`): obstáculo fora do eixo → parada imediata sem contato.
  - `6b` (`inject_ambiguous_color`): cor ambígua → `environmentState="unknown"`.
  - `6c` (`inject_collection_misalignment`): desalinhamento na coleta → realinhamento automático e retomada do ciclo (~8 s).
  - `6d` (`inject_position_drift`): deriva de posição → parada segura imediata.

## Fase 4 — Automação V&V, consultas Flux e comparação com a linha de base

Esta fase entrega a rastreabilidade completa dos **Ensaios 1 a 6** sob os 3 perfis de enlace (`nominal`, `wifi_arena`, `degraded_rf`):

- **Consultas Flux standalone** em [`consultas/`](consultas/) (sem variáveis de template do Grafana, prontas para `POST /api/v2/query?org=middts`):
  - `latencia_s2m_colonyafis.flux` (média, P95, máx e contagem por `link_profile`);
  - `latencia_m2s_colonyafis.flux` (latência RPC M2S global);
  - `resumo_telemetria_colonyafis.flux` (últimos 100 pontos de auditoria).
- **[`executar_medicoes.py`](executar_medicoes.py)**: executa automaticamente os Ensaios 1–5 e 6a–6d contra `:8001` e `:8000`, valida as consultas Flux (`--check-flux`) e grava `medicoes_brutas.json` + `resumo_medicoes.md` em `robafis/resultados/`.
- **[`comparar_baseline.py`](comparar_baseline.py)**: compara a execução atual com a **Baseline 30/11**, calcula deltas de reprodutibilidade, margens de segurança (`< 3 s`, `< 120 s`, `< 20 s`), gera a matriz V&V consolidada (9 linhas) em `comparacao_baseline.md`/`comparacao_baseline.json` e gráficos PNG opcionais (quando `matplotlib` estiver instalado).
- **[`test_comparar_baseline.py`](test_comparar_baseline.py)**: testes unitários standalone em stdlib.

### Execução ponta a ponta

```bash
make up-robafis
make migrate
make seed-robafis-devices
make discover-devices
make seed-robafis
make vv-test
make vv-medicoes
make vv-comparar ARGS="--current robafis/resultados/<pasta_execucao>/medicoes_brutas.json"
```

*(Para o ensaio no robô físico real MegaPi, basta manter o mesmo contrato MQTT QoS 1 / RPC das 12 propriedades e executar a mesma matriz V&V comparando com a linha de base virtual.)*
