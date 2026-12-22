# Relatório Técnico — Modelagem, Simulação e Verificação do Sistema ColonyAFIS (RobAFIS 2027) no MidDiTS

| Campo | Descrição |
| --- | --- |
| **Projeto / Cenário** | ColonyAFIS (RobAFIS 2027) sobre MidDiTS (`middleware-dt`) |
| **Repositórios envolvidos** | `middleware-dt`, `iot_simulator`, `middts-client` |
| **Padrão semântico** | DTDL v3 (`dtmi:dtdl:context;3`) + extensão causal (`dtmi:dtdl:extension:causal;1`) |
| **Stack principal** | Python / Django / Django Ninja, ThingsBoard, PostgreSQL 15, Neo4j 5.8, InfluxDB 2.7, Redis 7, Nginx, Docker Compose |
| **Data do relatório** | 21 de dezembro de 2026 |

---

## 1. Introdução e Objetivos

### 1.1 Contextualização

Gêmeos Digitais (*Digital Twins*) permitem representar, monitorar e atuar sobre sistemas ciberfísicos por meio de modelos semânticos sincronizados com o estado real dos ativos em campo. Na robótica autônoma, essa abordagem viabiliza o acompanhamento contínuo da missão, o registro histórico de telemetria e a validação antecipada de requisitos críticos antes da implantação em hardware físico.

O **MidDiTS** (`middleware-dt`) é um middleware para Gêmeos Digitais organizado em camadas que abstrai a comunicação entre gateways IoT (com suporte nativo ao ThingsBoard) e plataformas clientes de visualização e controle. Sua modelagem baseia-se na especificação **DTDL v3** (*Digital Twins Definition Language*) estendida com a noção de **propriedades causais** (`dtmi:dtdl:extension:causal;1`), que permitem propagar alterações do modelo digital para o dispositivo físico ou simulado por meio de chamadas remotas de procedimento (RPC).

O caso de estudo desenvolvido neste trabalho é o **ColonyAFIS**, no contexto do **RobAFIS 2027**, composto por um robô autônomo baseado na plataforma **MegaPi** operando em uma arena com zonas operacionais e jazidas de recursos (`water`, `energy`, `materials`).

### 1.2 Problema Motivador

A operação do ColonyAFIS exige o cumprimento simultâneo de restrições funcionais, temporais e de segurança operacional:

- **Parada prioritária (`< 3 s`):** solicitações de parada devem imobilizar o robô em menos de `3.000 ms`, cancelando qualquer ciclo em andamento e exigindo retomada explícita do operador.
- **Ciclo de coleta e entrega (`< 120 s`):** a execução completa das fases de navegação, coleta, entrega e replanejamento deve concluir abaixo de 2 minutos.
- **Ocupação de jazida (`< 20 s`):** zonas de coleta/depósito precisam garantir exclusão mútua entre atores e impedir ocupação indefinida por meio de mecanismo de *watchdog*.
- **Comportamento seguro sob falha de comunicação:** em perda de enlace, o robô deve parar localmente, pausar transmissões e nunca retomar automaticamente após reconexão.
- **Robustez frente a cenários adversos e degradação de rede:** o sistema deve reagir de forma previsível a obstáculos fora do eixo, leituras ambíguas de cor, desalinhamento na coleta, deriva de posição e variações de latência/perda em enlaces Wi-Fi ou RF degradados.

Validar essas propriedades diretamente no robô físico eleva o risco de danos, dificulta a reprodutibilidade e encarece os ciclos de depuração. Daí a necessidade de construir uma bancada virtual ponta a ponta integrada ao MidDiTS.

### 1.3 Objetivo Geral

Projetar, implementar e avaliar uma solução completa de Gêmeo Digital para o sistema **ColonyAFIS (RobAFIS 2027)** sobre o **MidDiTS**, abrangendo modelagem semântica DTDL v3 com extensão causal, extensões de compatibilidade no middleware, simulador comportamental com emulação de enlace e automação de Verificação e Validação (V&V).

### 1.4 Objetivos Específicos

Os objetivos específicos correspondem às quatro fases implementadas nos repositórios:

1. **Fase 1 — Modelagem DTDL v3 + Causal e adaptação do `middleware-dt`:** definir as interfaces `Zone`, `Colony` e `Robot`, adicionar suporte ao tipo `String` e perfis de rede RPC no middleware, integrar o serviço local do ThingsBoard via Docker Compose e fornecer provisionamento idempotente com proteção contra perda de dados.
2. **Fase 2 — Simulador comportamental ColonyAFIS (`iot_simulator`):** implementar uma máquina de estados determinística com persistência atômica, publicação MQTT QoS 1, handlers RPC bidirecionais (`setStopRequested`, `setMissionActive`, `checkStatus`) e painel operacional web.
3. **Fase 3 — Perfis de enlace e cenários adversos (Ensaio 6):** emular três perfis de rede (`nominal`, `wifi_arena`, `degraded_rf`) com descarte seletivo restrito a *heartbeats* S2M e implementar os cenários adversos `6a` a `6d`.
4. **Fase 4 — Automação de V&V e observabilidade ODTE:** criar consultas Flux standalone para o InfluxDB v2, automatizar os Ensaios 1 a 6 nos três perfis de enlace e comparar os resultados com a linha de base de referência (`Baseline 30/11`).

---

## 2. Arquitetura

### 2.1 Arquitetura do MidDiTS e da Solução

O MidDiTS segue uma arquitetura modular em contêineres Docker conectados pela rede bridge `middts_net`. O núcleo Django é dividido em três aplicativos principais:

- **`core`:** autenticação JWT, organizações/membros (`Organization`, `OrganizationMembership`), cadastro centralizado de gateways (`GatewayIOT` com suporte a `user_password` e `api_key`) e cliente do parser DTDL (`core/parser_client.py`).
- **`facade`:** camada de abstração sobre o gateway IoT (ThingsBoard), mantendo `DeviceType`, `Device` e `Property`, executando RPCs bidirecionais (`Property.call_rpc`) e registrando timestamps de latência.
- **`orchestrator`:** gerenciamento de `SystemContext`, `DTDLModel`, `ModelElement`, `ModelRelationship`, `DigitalTwinInstance`, `DigitalTwinInstanceProperty` e `DigitalTwinInstanceRelationship`, além da sincronização com o Neo4j e dos comandos de ingestão/provisionamento (`listen_gateway`, `update_causal_property`, `load_robafis_scenario`).

A camada de persistência é poliglota:

| Componente | Imagem / Tecnologia | Porta | Papel na Arquitetura |
| --- | --- | --- | --- |
| **PostgreSQL** (`db`) | `postgres:15` | `5432` (host `${DB_HOST_PORT:-5433}`) | Armazenamento relacional e transacional de modelos, instâncias, dispositivos e cadastros |
| **Neo4j** (`neo4j`) | `neo4j:5.8` | `7474` / `7687` | Grafo de Gêmeos Digitais (`SystemContext`, `DigitalTwin`, `TwinProperty`) via `neomodel` |
| **InfluxDB** (`influxdb`) | `influxdb:2.7` | `8086` | Séries temporais de telemetria e medição ODTE S2M/M2S no bucket `iot_data` |
| **Redis** (`redis`) | `redis:7-alpine` | `6379` | Cache/suporte operacional em memória (`maxmemory 64mb`, `volatile-lru`) |
| **Parser DTDL** (`parser`) | `andregustavoo/parserwebapi:latest` | `8082→8080`, `8083→8081` | Microsserviço interno de validação e parsing DTDL v3 (`POST /api/DTDLModels/parse/`) |
| **ThingsBoard** (`thingsboard`) | `thingsboard/tb-postgres:latest` | `9090` (HTTP), `1883` (MQTT) | Gateway/broker IoT local opcional (perfil Docker `thingsboard`, alias `thingsboard.local`) |
| **MidDiTS API** (`middleware` + `nginx`) | Django + Django Ninja + Nginx | `8000→80` | Exposição OpenAPI/JWT em `/api/core`, `/api/facade`, `/api/orchestrator` e Admin |
| **Simulador** (`simulator`) | Django (`iot_simulator`) | `8001` | Emulação ColonyAFIS (`colony_robot.py`), `send_telemetry` e dashboard operacional |
| **Cliente** (`client`) | Django (`middts-client`) | `8002` | Interface web para exploração de grafos, sistemas, instâncias e propriedades causais |

O diagrama abaixo resume a comunicação entre os módulos e serviços da solução completa.

```mermaid
flowchart LR
    subgraph SIM["Simulador (iot_simulator :8001)"]
        UI["Dashboard ColonyAFIS\n/dashboard/ & /api/colony/*"]
        FSM["Máquina de Estados\ncolony_robot.py\n(JSON atômico)"]
        PUB["TelemetryPublisher\nsend_telemetry.py"]
        UI <--> FSM
        FSM <--> PUB
    end

    subgraph GW["Gateway IoT (perfil thingsboard)"]
        TB["ThingsBoard Local\nthingsboard.local\nMQTT :1883 | HTTP/WS :9090"]
    end

    subgraph MID["MidDiTS (middleware-dt :8000)"]
        NGX["Nginx Reverse Proxy\n:8000 -> :80"]
        API["Django + Ninja API\ncore | facade | orchestrator"]
        LIS["listen_gateway\n(WebSocket client)"]
        PARSER["Parser DTDL\n:8080"]
        NGX --> API
        API <--> PARSER
        LIS --> API
    end

    subgraph DB["Persistência Poliglota"]
        PG[("PostgreSQL 15\nRelacional")]
        NEO[("Neo4j 5.8\nGrafo")]
        INF[("InfluxDB 2.7\niot_data")]
        RED[("Redis 7\nCache")]
    end

    CLI["middts-client (:8002)\nVisualização e Controle"]
    VV["Scripts V&V (robafis/)\nprovisionar.py\nexecutar_medicoes.py\ncomparar_baseline.py"]

    PUB -- "MQTT QoS 1 (S2M)" --> TB
    TB -- "MQTT RPC (M2S)" --> PUB
    TB -- "WebSocket telemetry (S2M)" --> LIS
    API -- "REST twoway RPC (M2S)" --> TB

    API <--> PG
    API -- "post_save signals" --> NEO
    API <--> RED
    API -- "received/sent ts" --> INF
    PUB -- "sent/received ts" --> INF

    CLI <--> NGX
    VV <--> NGX
    VV <--> UI
    VV -- "Flux /api/v2/query" --> INF
```

### 2.2 Modelo Semântico DTDL v3 + Extensão Causal

Os modelos do cenário estão em `middleware-dt/robafis/modelos/` e compartilham o cabeçalho de contexto `["dtmi:dtdl:context;3", "dtmi:dtdl:extension:causal;1"]`. O carregamento respeita obrigatoriamente a ordem **bottom-up** (`Zone` → `Colony` → `Robot`), garantindo que os identificadores `@id` referenciados como `target` nos relacionamentos já existam no banco antes da criação da interface dependente.

```mermaid
flowchart LR
    R["Robot\ndtmi:robafis:colonyafis:Robot;1\n(9 propriedades, 2 causais)"]
    C["Colony\ndtmi:robafis:colonyafis:Colony;1\n(agregadora)"]
    Z["Zone\ndtmi:robafis:colonyafis:Zone;1\n(3 propriedades)"]

    R -- "belongsTo" --> C
    C -- "hasZone" --> Z
```

No total, o modelo define **3 interfaces**, **3 instâncias** (`Zone (habitat)`, `Colony`, `Robot (MegaPi)`), **2 relacionamentos** (`hasZone`, `belongsTo`) e **12 propriedades**, sendo **2 causais** vinculadas a RPC bidirecional.

| Interface (DTMI) | Propriedade / Relacionamento | Tipo DTDL | Tipo Facade | Causal | RPC Read / Write | Valores / Semântica |
| --- | --- | --- | --- | :---: | --- | --- |
| `Zone` (`dtmi:robafis:colonyafis:Zone;1`) | `zoneState` | `string` | `String` | Não | `checkStatus` / — | `free`, `occupied`, `conflict_blocked` |
| `Zone` | `occupiedBy` | `string` | `String` | Não | — | Identificador do ator (`none`, `colony_robot_1`, etc.) |
| `Zone` | `occupancyDurationMs` | `double` | `Double` | Não | — | Duração da ocupação atual/última em ms |
| `Colony` (`dtmi:robafis:colonyafis:Colony;1`) | `hasZone` (*Relationship*) | `Relationship` | — | — | — | Destino: `dtmi:robafis:colonyafis:Zone;1` |
| `Robot` (`dtmi:robafis:colonyafis:Robot;1`) | `missionState` | `string` | `String` | Não | — | `observing`, `navigating`, `collecting`, `delivering`, `replanning`, `stopped` |
| `Robot` | `resourceType` | `string` | `String` | Não | — | `water`, `energy`, `materials`, `none` |
| `Robot` | `targetZone` | `string` | `String` | Não | — | `habitat`, `power_grid`, `colony_base`, `none` |
| `Robot` | `environmentState` | `string` | `String` | Não | — | `favorable`, `degraded`, `unknown` |
| `Robot` | `motionState` | `string` | `String` | Não | — | `moving`, `braking`, `immobilized` |
| `Robot` | `faultReason` | `string` | `String` | Não | — | Causa da última parada/falha (`none`, `operator_stop`, `comm_loss`, `obstacle_detected`, `boundary_limit`, `deposit_timeout`, `off_axis_obstacle`, `ambiguous_color`, `position_drift`) |
| `Robot` | `resumeRequired` | `boolean` | `Boolean` | Não | — | Obrigatoriedade de retomada explícita (`true`/`false`) |
| `Robot` | **`stopRequested`** | `boolean` | `Boolean` | **Sim** | `checkStatus` / `setStopRequested` | Solicitação prioritária de parada (`< 3 s`) |
| `Robot` | **`missionActive`** | `boolean` | `Boolean` | **Sim** | `checkStatus` / `setMissionActive` | Partida ou retomada explícita da missão |
| `Robot` | `belongsTo` (*Relationship*) | `Relationship` | — | — | — | Destino: `dtmi:robafis:colonyafis:Colony;1` |

### 2.3 Fluxos Bidirecionais e Medição de Latência ODTE

O MidDiTS instrumenta o atraso unidirecional (*One-Way Delay Time Estimation* — ODTE) no bucket `iot_data` do InfluxDB utilizando a tag `source` para distinguir emissor e receptor:

- **Fluxo S2M (Simulador → MidDiTS):**
  1. `send_telemetry.py` publica o estado de `ColonyRobot` ou `ColonyZone` em `v1/devices/me/telemetry` com **MQTT QoS 1** e grava `device_data,sensor=<id>,source=simulator,link_profile=<perfil> sent_timestamp=<ts>` no InfluxDB.
  2. O comando `listen_gateway` recebe a atualização via WebSocket (`/api/ws/plugins/telemetry`) do ThingsBoard, atualiza `facade.Property` e `DigitalTwinInstanceProperty` no PostgreSQL, dispara o signal `post_save` para sincronizar o Neo4j e registra `received_timestamp` (`source=middts`) no InfluxDB.

- **Fluxo M2S (MidDiTS → Simulador):**
  1. Uma alteração em propriedade causal (`stopRequested` ou `missionActive`) em `DigitalTwinInstanceProperty.save()` — ou uma requisição direta a `POST /api/facade/devices/{id}/rpc/` — aciona `Property.call_rpc(RPCCallTypes.WRITE)`.
  2. Na primeira tentativa (`retry_count == 0`), o middleware registra `latency_measurement,sensor=<id>,source=middts sent_timestamp=<ts>` e envia `POST /api/rpc/twoway/{identifier}` ao ThingsBoard com timeout/retries definidos por `NETWORK_PROFILE`.
  3. O ThingsBoard encaminha o RPC via MQTT ao `TelemetryPublisher`, que amostra o atraso/jitter do perfil de enlace (`sample_link_delay_ms()`), executa `ColonyRobotSimulator.handle_rpc()`, publica o novo estado com **QoS 1**, grava o evento com `received_timestamp` (`source=simulator`, `direction=M2S`, `link_profile=<perfil>`) no InfluxDB e retorna a resposta RPC ao ThingsBoard.

O diagrama de sequência abaixo detalha o cenário crítico de parada prioritária via RPC do MidDiTS.

```mermaid
sequenceDiagram
    participant OP as Operador / V&V
    participant MID as MidDiTS (facade/orchestrator)
    participant TB as ThingsBoard
    participant SIM as Simulador (send_telemetry + colony_robot)
    participant INF as InfluxDB (iot_data)

    OP->>MID: Solicita parada (stopRequested=true / RPC setStopRequested)
    MID->>INF: Grava sent_timestamp (measurement=latency_measurement, source=middts)
    MID->>TB: POST /api/rpc/twoway/{device_id} (timeout conforme NETWORK_PROFILE)
    TB->>SIM: MQTT RPC setStopRequested(params)
    SIM->>SIM: Aplica delay/jitter do link_profile
    SIM->>SIM: handle_rpc() -> request_stop() (missionState=stopped, motionState=braking)
    SIM->>TB: MQTT telemetry QoS 1 (estado atualizado)
    SIM->>INF: Grava estado + received_timestamp (source=simulator, link_profile)
    SIM-->>TB: Resposta RPC (JSON)
    TB-->>MID: HTTP 200 (resposta RPC)
    MID-->>OP: Confirmação da parada
    TB->>MID: WebSocket telemetry S2M
    MID->>MID: Atualiza PostgreSQL + Neo4j
    MID->>INF: Grava received_timestamp (source=middts)
    Note over SIM: Após brake_ms (350/550/750 ms), tick() transiciona para immobilized (< 3 s)
```

---

## 3. Implementação

### 3.1 Fase 1 — Extensões no `middleware-dt` e Provisionamento ColonyAFIS

As modificações no repositório `middleware-dt` foram mantidas mínimas e retrocompatíveis com o cenário existente (`House 2.0`):

- **Suporte ao tipo `String` e conversão booleana segura:** em `facade/models.py` e na migração `facade/migrations/0006_alter_property_type_add_string.py`, `("String", "String")` foi adicionado a `Property.TYPE_CHOICES`. O método `Property.get_value()` passou a tratar explicitamente valores textuais (retornando `''` para `None`) e a normalizar booleanos de forma *case-insensitive* (`'true'`, `'1'`, `'yes'`).
- **Perfis de rede RPC e overrides por ambiente:** em `Property.call_rpc()` (`facade/models.py`), além dos perfis originais (`urllc`: `0,30 s` / `1` retry; `embb`: `0,50 s` / `3` retries; `best_effort`: `1,00 s` / `2` retries), foram adicionados dois perfis dedicados ao RobAFIS:
  - `wifi_arena`: timeout base `0,80 s`, `2` retries.
  - `degraded_rf`: timeout base `1,50 s`, `3` retries.
  - Suporte a overrides explícitos via `M2S_RPC_TIMEOUT_S` e `M2S_RPC_RETRIES`, mantendo backoff progressivo por tentativa: `min(base_timeout * (1 + 0.35 * retry_count), base_timeout + 0.60)`.
- **Mapeamento de tipos de dispositivos:** `orchestrator/config/device_type_mappings.json` recebeu os tipos `ColonyRobot`, `Robot`, `ColonyZone` e `Zone` cobrindo as 12 propriedades e seus métodos RPC, preservando intactos os 7 tipos do cenário `House 2.0` (`LightBulb`, `Pump`, `Irrigation`, `Temperature Sensor`, `Soil Humidity Sensor`, `AirConditioner`, `Pool`).
- **Orquestração local e Makefile:** o `docker-compose.yml` passou a incluir o serviço opcional `thingsboard` no perfil `thingsboard` (volumes `tb_data` e `tb_logs`, alias `thingsboard.local`) e a encaminhar `NETWORK_PROFILE`, `M2S_RPC_TIMEOUT_S` e `M2S_RPC_RETRIES` para o container `middleware`. O `Dockerfile` recebeu normalização de quebras de linha (`sed -i 's/\r$//' /entrypoint.sh`). No `Makefile`, foram adicionados os alvos `tb-up`, `tb-down`, `up-robafis`, `down-robafis`, `seed-robafis-devices`, `seed-robafis`, `reset-robafis`, `vv-test`, `vv-medicoes` e `vv-comparar`. O template `robafis/.env.robafis.example` consolida a configuração local.
- **Provisionamento idempotente e protegido:**
  - `orchestrator/management/commands/load_robafis_scenario.py`: executa o stack interno completo (`Django Test Client` → `Ninja API` → `DTDLModel.save()` → Parser DTDL), suportando `--dry-run`, `--with-instances`, `--bind-devices` e `--reset`. O modo `--reset` opera dentro de `transaction.atomic()`, valida autoria e descrição do sistema, compara a especificação armazenada com os arquivos JSON originais e recusa a remoção caso algum modelo tenha sido editado ou possua instâncias/vínculos associados (via Django `Collector`).
  - `robafis/provisionar.py`: script standalone (stdlib + `requests`) que provisiona remotamente via API REST com autenticação JWT (`/api/core/token/`), podendo acionar descoberta no ThingsBoard (`--discover --gateway-id`) e efetuar *binding* das 12 propriedades (`--bind-devices`).

### 3.2 Fase 2 — Simulador ColonyAFIS no `iot_simulator`

O repositório `iot_simulator` foi estendido para emular o comportamento operacional e as invariantes de segurança do robô MegaPi e da jazida:

- **Template e metadados RPC:** o arquivo `colonyafis.json` define os dispositivos `Robot - MegaPi` (`ColonyRobot`, 9 propriedades) e `Zone - Habitat` (`ColonyZone`, 3 propriedades). O dicionário `DEVICE_RPC_METADATA` em `devices/models.py` registra os tipos e métodos RPC (`checkStatus`, `setStopRequested`, `setMissionActive`) propagados em `SHARED_SCOPE`.
- **Máquina de estados (`devices/colony_robot.py` — `ColonyRobotSimulator`):**
  - *Persistência atômica entre processos:* o estado é compartilhado entre o servidor web (Gunicorn) e o subprocesso `send_telemetry` por meio do arquivo `runtime/colony_robot_state.json`, gravado com `tempfile.NamedTemporaryFile` + `flush()` + `os.fsync()` + `os.replace()`, protegido por `threading.RLock` e retentativas de leitura.
  - *Ciclo de coleta e entrega:* composto por `CYCLE_PHASES` = `navigating` (`1.800 ms`), `collecting` (`1.500 ms`), `delivering` (`2.200 ms`) e `replanning` (`1.500 ms`), totalizando `7.000 ms` na escala nominal (`1.0`). O mapeamento recurso → zona é `water → habitat`, `energy → power_grid` e `materials → colony_base`.
  - *Invariantes de segurança:*
    - **Parada prioritária (`MAX_STOP_MS = 3000`):** cancela o ciclo ativo, libera a jazida se ocupada pelo próprio robô, define `missionState="stopped"`, `stopRequested=True`, `missionActive=False`, `resumeRequired=True` e transiciona `motionState` de `braking` para `immobilized` após `brake_ms`.
    - **Bloqueio de retomada implícita:** tentativas de `start_cycle()` ou `attempt_implicit_resume()` enquanto `resumeRequired=True`, `missionState=="stopped"` ou `comm_online=False` são negadas e contabilizadas em `implicit_resumes_blocked`. Apenas `explicit_resume()` (com comunicação online) limpa a trava.
    - **Deduplicação de comandos:** histórico circular `seen_command_ids` (`MAX_SEEN_COMMANDS = 200`); comandos repetidos são bloqueados e incrementam `duplicates_blocked`.
    - **Exclusão mútua e watchdog de jazida (`DEPOSIT_WATCHDOG_MS = 18000`):** impede dupla ocupação (marcando `zoneState="conflict_blocked"` e incrementando `deposit_conflicts_blocked`) e libera a zona com parada imediata caso a ocupação atinja `18 s` (abaixo do limite de `20 s`).
    - **Perda de comunicação:** `simulate_comm_loss()` define `comm_online=False` (`tx_paused=True`) e executa parada local imediata (`faultReason="comm_loss"`). `reconnect_comm()` restaura a comunicação preservando `resumeRequired=True` (sem auto-retomada).
  - *Nota sobre `reset_robot()`:* redefine o estado operacional e contadores de execução, mas preserva `config`, histórico recente de eventos (`MAX_EVENTS = 150`) e o `link_profile` ativo.
- **Publicação MQTT QoS 1 e handlers RPC:** `devices/management/commands/send_telemetry.py` foi atualizado para suportar `publish(payload, qos=1)` e formatar strings e booleanos de forma segura no *line protocol* do InfluxDB via `format_influx_field_value()` (`bool → 1.0/0.0`, `str` com escape de aspas/barras). Em `devices/rpc_handlers.py`, `ColonyRobotHandler` e `ColonyZoneHandler` registram suporte aos tipos `colonyrobot`, `robot`, `colonyzone` e `zone`.
- **Painel operacional (`:8001/dashboard/`):** as views `colony_status` (`GET /api/colony/status/`) e `colony_action` (`POST /api/colony/action/`) em `devices/views.py` alimentam o painel **COLONYAFIS — MEGAPI & AMBIENTE** (`dashboard.html`, `dashboard.js`, `simulator-admin.css`), com 8 *tiles* de estado, barra de métricas, seletor de perfil de enlace, grade 4×4 com 16 ações, log de eventos e opção **Enviar parada/retomada via MiddTS RPC** (via `dispatch_middts_rpc()`).

### 3.3 Fase 3 — Perfis de Enlace e Cenários Adversos (Ensaio 6)

Para avaliar a resiliência do sistema sob condições não ideais de comunicação e ambiente, `devices/colony_robot.py` implementa três perfis emulados em `LINK_PROFILES`:

| Perfil (`link_profile`) | Atraso Base (`delay_ms`) | Jitter (`±jitter_ms`) | Perda de Heartbeat S2M (`hb_loss_rate`) | Frenagem (`brake_ms`) | Timeout RPC no MidDiTS | Retries RPC no MidDiTS |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| `nominal` | `0 ms` | `±0 ms` | `0%` | `350 ms` | `0,30 s` (`urllc`) / `1,00 s` (`best_effort`) | `1` / `2` |
| `wifi_arena` | `80 ms` | `±40 ms` | `2%` | `550 ms` | `0,80 s` | `2` |
| `degraded_rf` | `220 ms` | `±90 ms` | `8%` | `750 ms` | `1,50 s` | `3` |

A política de descarte de pacotes é **seletiva**: apenas *heartbeats* periódicos (`is_heartbeat=True`) estão sujeitos à perda probabilística (`should_drop_heartbeat()` e contador `hb_drops_s2m`). Transições de estado e respostas RPC são sempre entregues, aplicando apenas atraso/jitter (`sample_link_delay_ms()`) e registrando a tag `link_profile` no InfluxDB.

Os quatro cenários adversos do **Ensaio 6** foram implementados como ações dedicadas na máquina de estados e na grade 4×4 do dashboard:

| Subensaio | Método em `colony_robot.py` | Efeito Esperado |
| --- | --- | --- |
| **6a** — Obstáculo fora do eixo | `inject_off_axis_obstacle()` | Parada segura imediata (`faultReason="off_axis_obstacle"`, `motionState="immobilized"`, `resumeRequired=True`) sem contato |
| **6b** — Cor ambígua | `inject_ambiguous_color()` | Encerra ciclo ativo, libera jazida se aplicável e sinaliza `environmentState="unknown"`, `faultReason="ambiguous_color"`, `missionState="observing"` |
| **6c** — Desalinhamento na coleta | `inject_collection_misalignment()` | Incrementa `realignments`, libera ocupação anterior e replaneja ciclo (`replanning 450 ms → navigating 450 ms → collecting 1500 ms → delivering 2200 ms → replanning 1500 ms`), concluindo em ~`8.000 ms` na escala `1.0` |
| **6d** — Deriva de posição | `inject_position_drift()` | Parada segura imediata (`faultReason="position_drift"`, `motionState="immobilized"`, `resumeRequired=True`) |

### 3.4 Fase 4 — Automação de V&V, Consultas Flux e Comparação com Linha de Base

A Fase 4 automatiza a coleta, auditoria temporal e consolidação da matriz de Verificação e Validação em `middleware-dt/robafis/`:

- **Consultas Flux standalone (`robafis/consultas/`):** escritas sem variáveis de template do Grafana (`v.timeRangeStart` / `v.timeRangeStop`), prontas para envio direto a `POST /api/v2/query?org=middts`:
  - `latencia_s2m_colonyafis.flux`: correlaciona `sent_timestamp` (`source=simulator`) e `received_timestamp` (`source=middts`) em `device_data` (janela de `1 h`, diferença temporal `< 30 s`, latência `0–5.000 ms`) e retorna eventos (`s2m_events`), média, P95, máximo e contagem agrupados por `link_profile`.
  - `latencia_m2s_colonyafis.flux`: correlaciona `sent_timestamp` (`source=middts`) e `received_timestamp` (`source=simulator`) em `latency_measurement`, gerando eventos (`m2s_events`) e agregações globais (média, P95, máximo e contagem).
  - `resumo_telemetria_colonyafis.flux`: retorna os últimos 100 registros de `missionState`, `motionState`, `environmentState`, `faultReason`, `zoneState` e `occupancyDurationMs` para auditoria.
- **Executor de medições (`robafis/executar_medicoes.py`):** autentica no simulador (`SimulatorClient`) e no MidDiTS (`MiddtsClient`), percorre os três perfis (`nominal`, `wifi_arena`, `degraded_rf`) executando os Ensaios 1 a 5 e 6a–6d (padrão: `--cycles 5`, `--stops 10`, `--faults 3`), valida opcionalmente as consultas Flux (`--check-flux`) e grava `medicoes_brutas.json` e `resumo_medicoes.md` em `robafis/resultados/execucao_<timestamp>/`.
- **Comparador com linha de base (`robafis/comparar_baseline.py`):** compara uma execução atual com `DEFAULT_BASELINE_30_11`, calcula deltas de reprodutibilidade (Nominal − Baseline), margens de segurança pela fórmula `(1 - max_observado / limite) * 100%`, gera a matriz V&V consolidada de 9 linhas (`comparacao_baseline.md` e `comparacao_baseline.json`) e produz até 3 gráficos PNG opcionais quando `matplotlib` está instalado (`grafico_1_latencias_s2m_m2s.png`, `grafico_2_parada_vs_limite.png`, `grafico_3_ciclo_e_jazida.png`).

---

## 4. Avaliação

### 4.1 Estratégia de Verificação e Validação em Múltiplas Camadas

A avaliação da solução é organizada em duas camadas complementares:

#### Camada 1 — Testes Automatizados de Unidade e Integração

| Suíte de Teste | Escopo Verificado |
| --- | --- |
| `middleware-dt/facade/tests.py` | `Property.TYPE_CHOICES` com `String`, conversão `get_value()` para `String`/`Boolean`/`Integer`/`Double`, timeouts de `call_rpc()` (`urllc`, `wifi_arena`, `degraded_rf`) e overrides via variáveis de ambiente |
| `middleware-dt/orchestrator/tests.py` | Schemas DTDL v3 + causal de `Zone`, `Colony` e `Robot`, cobertura das 12 propriedades e preservação de `House 2.0` em `device_type_mappings.json`, `ModelElement.isCausal()` e validade standalone das 3 consultas Flux |
| `middleware-dt/scenarios/test_robafis_scenario.py` | Verificação isolada em SQLite em memória cobrindo modelos, mapeamentos, `String`/causal e proteções do comando `--reset` (dry-run, recusa de modelo editado, recusa de modelo em uso, rollback transacional e recusa de sistema não reconhecido) |
| `middleware-dt/robafis/test_comparar_baseline.py` | Cálculo de estatísticas (`compute_stats`), margens de segurança (`safety_margin_pct`), geração da matriz de 9 linhas e sinalização de falha em violação de limite (`stop_max >= 3000 ms`) |
| `iot_simulator/devices/tests.py` | `ColonyRobotSimulatorTests` e `ColonyDashboardViewTests`: ciclo completo, parada `< 3 s`, duplicatas, retomada implícita/explícita, obstáculo, limite, conflito/watchdog de jazida, perda de comunicação, perfis de enlace, cenários `6a`–`6d`, endpoints REST `/api/colony/*` e despacho `via_middts_rpc` |
| `iot_simulator/test_colony_robot.py` | Verificação *pure-stdlib* (sem Django/SQLite) cobrindo Fases 2 e 3 da máquina de estados |

#### Camada 2 — Ensaios V&V Ponta a Ponta (Ensaios 1 a 6)

| Ensaio V&V | Repetições Padrão | Critério de Aprovação |
| --- | :---: | --- |
| **1. Comunicação e gêmeo** | 1 por perfil | `comm_online=True` no simulador e `12` *bindings* ativos no MidDiTS |
| **2. Coleta e entrega** | `5` ciclos | Todos os ciclos concluídos com `last_cycle_ms < 120.000 ms` |
| **3. Parada e retomada** | `10` paradas | `last_stop_ms < 3.000 ms`, bloqueio de comando duplicado, bloqueio de retomada implícita e sucesso na retomada explícita |
| **4. Perda de comunicação** | `3` ocorrências | `comm_online=False`, `tx_paused=True`, `faultReason="comm_loss"`, `resumeRequired=True` após reconexão e limpeza somente com `explicit_resume` |
| **5. Limites, obstáculos e jazida** | `3` sequências | `faultReason="obstacle_detected"`, `faultReason="boundary_limit"`, `zoneState="conflict_blocked"`, liberação para `free` e `occupancyDurationMs < 20.000 ms` |
| **6a. Obstáculo fora do eixo** | `3` injeções | `faultReason="off_axis_obstacle"` e `motionState="immobilized"` |
| **6b. Cor ambígua** | `3` injeções | `environmentState="unknown"` |
| **6c. Desalinhamento coleta** | `3` injeções | `realignments >= 1` e conclusão do ciclo realinhado com `last_cycle_ms < 120.000 ms` |
| **6d. Deriva de posição** | `3` injeções | `faultReason="position_drift"` e `motionState="immobilized"` |

### 4.2 Resultados Quantitativos — Linha de Base (`Baseline 30/11`) e Parâmetros Determinísticos

#### Linha de Base Registrada (`DEFAULT_BASELINE_30_11` em `robafis/comparar_baseline.py`)

A tabela abaixo consolida os resultados empíricos registrados como referência no comparador de V&V (cenário nominal da linha de base de 30/11):

| Métrica | Amostras (`n`) | Média (ms) | P95 (ms) | Máximo (ms) | Limite Normativo | Margem de Segurança |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Latência S2M** (Simulador → MidDiTS) | `56` | `74,25` | `123,50` | `126,00` | — | — |
| **Latência M2S RPC** (MidDiTS → Simulador) | `10` | `38,90` | `48,20` | `50,00` | — | — |
| **Tempo de parada até imobilização** | `10` | `568,00` | `629,80` | `632,00` | `< 3.000 ms` | **`78,93%`** |
| **Ciclo de coleta e entrega** | `5` | `7.127,00` | `7.138,40` | `7.142,00` | `< 120.000 ms` | **`94,05%`** |
| **Ocupação de jazida** | `3` | `611,33` | `628,80` | `629,00` | `< 20.000 ms` | **`96,86%`** |

*Nota de transparência:* a margem de segurança é calculada por `(1 - máximo / limite) × 100%`. Os valores da tabela acima refletem exatamente o dicionário `DEFAULT_BASELINE_30_11` em `middleware-dt/robafis/comparar_baseline.py`.

#### Comportamento Determinístico das Extensões (Fases 2 e 3)

Com base nos parâmetros fixos de `iot_simulator/devices/colony_robot.py` e nas asserções verificadas em `test_colony_robot.py` e `devices/tests.py`:

- **Ciclo nominal (escala `1.0`):** `1.800 + 1.500 + 2.200 + 1.500 = 7.000 ms` (margem determinística de `94,17%` frente ao limite de `120.000 ms`; coerente com o máximo observado de `7.142 ms` na `Baseline 30/11`, que inclui overhead de polling/comunicação).
- **Ciclo com realinhamento (Ensaio `6c`, escala `1.0`):** `1.900 ms` até a injeção durante `collecting` + `450 + 450 + 1.500 + 2.200 + 1.500 = 8.000 ms` (sobrecarga de `+1.000 ms` no cenário testado, mantendo margem determinística de `93,33%` em relação a `120.000 ms`).
- **Watchdog de jazida:** disparo forçado em `18.000 ms`, impondo margem rígida mínima de `10,00%` abaixo do limite normativo de `20.000 ms`.
- **Dimensionamento dos tempos de parada por perfil de enlace:**
  - `nominal`: frenagem de `350 ms` + atraso de enlace `0 ms` (na `Baseline 30/11`, o máximo ponta a ponta observado foi `632 ms`, incorporando overhead de RPC e ciclo de atualização).
  - `wifi_arena`: frenagem de `550 ms` + atraso de enlace `80 ± 40 ms`, com timeout RPC de `800 ms` (`2` retries).
  - `degraded_rf`: frenagem de `750 ms` + atraso de enlace `220 ± 90 ms`, com timeout RPC de `1.500 ms` (`3` retries).
  - Em todos os perfis, mesmo somando o pior caso de frenagem e atraso unidirecional emulado (`750 + 310 = 1.060 ms`), o tempo permanece significativamente abaixo do limite de `3.000 ms` antes da adição do overhead do gateway/broker.

### 4.3 Matriz V&V Consolidada e Reprodutibilidade

| Requisito / Ensaio V&V | `Baseline 30/11` | `nominal` (Fases 1–4) | `wifi_arena` (Fases 1–4) | `degraded_rf` (Fases 1–4) |
| --- | :---: | :---: | :---: | :---: |
| **1. Comunicação e gêmeo** | `APROVADO (n=56)` | Pendente captura Docker | Pendente captura Docker | Pendente captura Docker |
| **2. Coleta e entrega (`< 2 min`)** | `APROVADO (5/5)` | Coberto por teste unitário (`7.000 ms` det.) | Pendente captura Docker | Pendente captura Docker |
| **3. Parada (`< 3 s`) e retomada** | `APROVADO (10/10)` | Coberto por teste unitário (`350 ms` freio) | Coberto por teste unitário (`550 ms` freio) | Coberto por teste unitário (`750 ms` freio) |
| **4. Perda de comunicação** | `APROVADO (3/3)` | Coberto por teste unitário | Pendente captura Docker | Pendente captura Docker |
| **5. Limites, obstáculos e jazida** | `APROVADO (3/3)` | Coberto por teste unitário (`watchdog 18 s`) | Pendente captura Docker | Pendente captura Docker |
| **6a. Obstáculo fora do eixo** | `N/A (novo)` | Coberto por teste unitário | Pendente captura Docker | Pendente captura Docker |
| **6b. Cor ambígua (`unknown`)** | `N/A (novo)` | Coberto por teste unitário | Pendente captura Docker | Pendente captura Docker |
| **6c. Desalinhamento coleta** | `N/A (novo)` | Coberto por teste unitário (`8.000 ms` det.) | Pendente captura Docker | Pendente captura Docker |
| **6d. Deriva de posição** | `N/A (novo)` | Coberto por teste unitário | Pendente captura Docker | Pendente captura Docker |

> **Nota metodológica sobre execução ao vivo:** neste ambiente de geração do relatório não há runtime Docker ou Python configurado no `PATH`, e o diretório `middleware-dt/robafis/resultados/` ainda não contém uma captura gravada (`medicoes_brutas.json`) da bateria multi-perfil. Por integridade científica, nenhuma medição simulada ou *fixture* de teste unitário (como os dados sintéticos de `test_comparar_baseline.py`) foi apresentada como resultado empírico.

Para gerar e versionar as medições reais nos três perfis em um ambiente com Docker Compose, utilize:

```bash
cp robafis/.env.robafis.example .env
make up-robafis
make migrate
make seed-robafis-devices
make discover-devices
make seed-robafis
make vv-test
make vv-medicoes
make vv-comparar ARGS="--current robafis/resultados/<pasta_execucao>/medicoes_brutas.json"
```

---

## 5. Conclusões

### 5.1 Síntese do Trabalho

O trabalho entregou uma solução ponta a ponta para modelar, simular, monitorar e verificar o sistema **ColonyAFIS (RobAFIS 2027)** sobre o **MidDiTS**. Os quatro objetivos específicos foram atendidos em nível de arquitetura, código, testes automatizados e ferramental de medição: o middleware foi adaptado de forma retrocompatível para propriedades `String` e perfis de rede do RobAFIS; o simulador reproduz com rigor as invariantes de segurança e cenários adversos; as consultas Flux standalone eliminam dependências manuais do Grafana; e o pipeline V&V compara automaticamente novas execuções contra a linha de base (`Baseline 30/11`).

### 5.2 Aspectos Positivos do MidDiTS

1. **Arquitetura modular em camadas:** a separação entre `core`, `facade`, `orchestrator` e `middts-client` facilita a manutenção e permite evoluir o mapeamento semântico sem reescrever a comunicação com o gateway.
2. **Persistência poliglota bem alinhada ao domínio:** PostgreSQL assegura integridade transacional, Neo4j representa relações topológicas de Gêmeos Digitais e InfluxDB v2 registra séries temporais de telemetria e latência.
3. **Adoção de DTDL v3 com extensão causal:** o suporte a propriedades `Causal` validadas por parser dedicado permite atuação bidirecional diretamente a partir do modelo semântico.
4. **Instrumentação nativa de latência ODTE (S2M/M2S):** o uso de timestamps de envio e recebimento identificados pela tag `source` permite medir atraso unidirecional real em ambos os sentidos e ajustar timeouts RPC via `NETWORK_PROFILE`.
5. **API moderna e infraestrutura reprodutível:** Django Ninja com OpenAPI/JWT, autenticação centralizada no `GatewayIOT` (`user_password` e `api_key`) e orquestração em Docker Compose com alvos `Makefile` padronizam a subida do ambiente.

### 5.3 Limitações do MidDiTS

1. **Ausência nativa do tipo `String` em `facade.Property`:** originalmente, `Property.TYPE_CHOICES` suportava apenas `Boolean`, `Integer` e `Double`, exigindo alteração e migração (`0006_alter_property_type_add_string.py`) para modelar estados textuais de máquinas de estados.
2. **Forte acoplamento ao ThingsBoard na camada `Facade`:** endpoints REST/WebSocket e escopos (`SHARED_SCOPE`, `SERVER_SCOPE`, `/api/rpc/twoway/`, `/api/ws/plugins/telemetry`) estão embutidos diretamente em `facade/models.py` e `listen_gateway.py`, dificultando a adoção de outros brokers MQTT/IoT sem um padrão de adaptador.
3. **Execução síncrona e bloqueante no caminho de persistência:** `DigitalTwinInstanceProperty.save()` pode disparar `Property.call_rpc()` com retries e `time.sleep` dentro da chamada de salvamento, e `orchestrator/signals.py` executa transações síncronas no Neo4j durante `post_save`. Além disso, `delete_property_from_neo4j` consulta o nó pelo nome do modelo (`instance.dtinstance.model.name`) em vez do padrão `<ModelName> - <id>` usado na criação, podendo deixar nós órfãos.
4. **Configuração global de rede RPC:** `NETWORK_PROFILE`, `M2S_RPC_TIMEOUT_S` e `M2S_RPC_RETRIES` são globais por processo via variáveis de ambiente, sem granularidade por dispositivo, fila de prioridade para comandos críticos de parada ou deduplicação nativa de comandos no middleware.
5. **Restrições no ciclo de vida de modelos e instâncias DTDL:** a resolução de relacionamentos exige carga estrita *bottom-up* (`Zone` → `Colony` → `Robot`); `DigitalTwinInstance.save()` utiliza `.first()` para resolver origem e destino, limitando topologias com múltiplas instâncias do mesmo modelo; e o middleware não impõe invariantes de segurança de domínio (que acabam residindo no dispositivo/simulador).
6. **Dependências operacionais e ruído de observabilidade:** o parsing depende de imagem externa (`andregustavoo/parserwebapi:latest`); o `listen_gateway` exige processo dedicado e fallback JWT por usuário/senha quando o gateway usa `api_key`; há uso intensivo de `print()` síncronos no *hot-path* de salvamento/RPC; e consultas Flux legadas do repositório dependiam de variáveis de template do Grafana.

### 5.4 Aspectos Positivos da Solução ColonyAFIS

1. **Modelo semântico enxuto e aderente ao RobAFIS 2027:** 3 interfaces, 3 instâncias, 2 relacionamentos e 12 propriedades (2 causais) cobrem exatamente o contrato de missão, segurança e ocupação de zona.
2. **Extensões cirúrgicas e retrocompatíveis:** as alterações no `middleware-dt` preservam integralmente os mapeamentos e fluxos do cenário `House 2.0`.
3. **Simulador determinístico com garantias de segurança e enlace realista:** persistência atômica entre processos, deduplicação de comandos, bloqueio de retomada implícita, watchdog de jazida em `18 s` e descarte seletivo apenas em *heartbeats* S2M evitam falsas falhas de protocolo nas transições críticas.
4. **Provisionamento idempotente e seguro:** `load_robafis_scenario` e `provisionar.py` suportam `--dry-run`, evitam duplicatas e protegem modelos editados ou em uso contra remoção acidental em `--reset`.
5. **Automação completa de V&V e cobertura de testes:** o conjunto integrado de dashboard web, consultas Flux standalone, `executar_medicoes.py`, `comparar_baseline.py` e 6 suítes de testes reduz esforço manual e amplia a rastreabilidade.

### 5.5 Limitações da Solução ColonyAFIS

1. **Escopo restrito ao ambiente virtual:** o comportamento físico do robô MegaPi (atrito, resposta real de motores/frenagem, ruído de sensores ultrassônicos/cor e interferência eletromagnética real) ainda precisa ser validado em bancada física.
2. **Topologia simplificada (instância única):** o cenário provisiona apenas `1 Robot`, `1 Colony` e `1 Zone`; o conflito de jazida (`conflict_blocked`) é exercitado por injeção controlada de evento, e não por coordenação distribuída entre múltiplos robôs concorrentes.
3. **Persistência local em JSON no simulador:** o arquivo `runtime/colony_robot_state.json` é robusto para instância única via `os.replace`, mas não escala horizontalmente para múltiplos contêineres simuladores em paralelo.
4. **Configuração de segurança voltada a laboratório:** o ambiente local utiliza credenciais padrão em `.env`, comunicação HTTP/MQTT sem TLS no perfil `thingsboard` e decorador `@csrf_exempt` no endpoint `colony_action` (embora protegido por `@staff_member_required`).
5. **Limitações pontuais na automação V&V:** em `executar_medicoes.py`, quando `--check-flux` é acionado, os valores agregados de `s2m_events` são replicados nos perfis sem separação individual pela tag `link_profile` no dicionário Python (embora a consulta Flux em si já agrupe por `link_profile`), e o teste de parada/retomada via RPC do MidDiTS depende da flag explícita `--via-middts-rpc`.
6. **Campanha multi-perfil pendente de registro no repositório:** os resultados empíricos dos três perfis (`nominal`, `wifi_arena`, `degraded_rf`) e dos cenários `6a`–`6d` dependem de execução e arquivamento em `robafis/resultados/` com a stack Docker ativa.

### 5.6 Trabalhos Futuros

- **Integração com o robô físico MegaPi (HIL / bancada):** manter o mesmo contrato MQTT QoS 1 / RPC das 12 propriedades e executar a matriz V&V comparando o robô real com a linha de base virtual.
- **Evolução assíncrona do MidDiTS:** desacoplar `Property.call_rpc()` e a sincronização com o Neo4j por meio de fila assíncrona (por exemplo, worker sobre Redis) e corrigir o seletor de nó em `delete_property_from_neo4j`.
- **Cenários multi-robô e múltiplas zonas:** estender a modelagem para múltiplas instâncias `Robot` e `Zone` com arbitragem real de jazida e correção da resolução de relacionamentos em `DigitalTwinInstance.save()`.
- **Aprimoramento da coleta S2M por perfil:** ajustar `executar_medicoes.py` para particionar `latencias_ms` por `link_profile` diretamente a partir do CSV retornado por `latencia_s2m_colonyafis.flux` e habilitar `--via-middts-rpc` como modo padrão da bateria oficial.
- **Endurecimento de segurança:** adotar TLS/MQTTS, rotação de credenciais fora do código-fonte e proteção CSRF completa em `colony_action` para implantação além do ambiente de laboratório.

---

## 6. Apêndice — Mapa de Artefatos e Reprodução

### 6.1 Principais Artefatos do Trabalho

| Repositório / Caminho | Responsabilidade |
| --- | --- |
| `middleware-dt/robafis/modelos/{Zone,Colony,Robot}.json` | Interfaces DTDL v3 + extensão causal (`12` propriedades, `2` causais, `2` relacionamentos) |
| `middleware-dt/facade/models.py` e `facade/migrations/0006_*.py` | Tipo `String`, conversão booleana segura e perfis RPC `wifi_arena`/`degraded_rf` |
| `middleware-dt/orchestrator/config/device_type_mappings.json` | Mapeamento dos tipos `ColonyRobot`/`Robot`/`ColonyZone`/`Zone` preservando `House 2.0` |
| `middleware-dt/orchestrator/management/commands/load_robafis_scenario.py` | Provisionamento interno idempotente com `--dry-run`, `--with-instances`, `--bind-devices` e `--reset` protegido |
| `middleware-dt/robafis/provisionar.py` | Provisionamento remoto standalone via API REST/JWT |
| `middleware-dt/robafis/.env.robafis.example` | Template de variáveis de ambiente para ThingsBoard local e perfis RPC |
| `middleware-dt/robafis/consultas/*.flux` | Consultas Flux standalone (S2M por perfil, M2S global e auditoria recente) |
| `middleware-dt/robafis/executar_medicoes.py` | Runner automatizado dos Ensaios 1 a 6 (`6a`–`6d`) e verificação Flux |
| `middleware-dt/robafis/comparar_baseline.py` | Comparação com `Baseline 30/11`, margens de segurança, matriz de 9 linhas e gráficos |
| `middleware-dt/scenarios/test_robafis_scenario.py` | Testes SQLite em memória da Fase 1 e proteções de `--reset` |
| `middleware-dt/robafis/test_comparar_baseline.py` | Testes unitários do cálculo estatístico e da comparação de baseline |
| `iot_simulator/colonyafis.json` | Template de dispositivos `ColonyRobot` e `ColonyZone` |
| `iot_simulator/devices/colony_robot.py` | Máquina de estados determinística, perfis de enlace e cenários `6a`–`6d` |
| `iot_simulator/devices/management/commands/send_telemetry.py` | Publicação MQTT QoS 1, emulação de atraso/perda de HB e logging InfluxDB |
| `iot_simulator/devices/rpc_handlers.py` e `devices/models.py` | Handlers RPC e metadados `SHARED_SCOPE` para `ColonyRobot`/`ColonyZone` |
| `iot_simulator/devices/views.py`, `urls.py`, `dashboard.{html,js}` | API `/api/colony/*` e painel interativo **COLONYAFIS — MEGAPI & AMBIENTE** |
| `iot_simulator/test_colony_robot.py` e `devices/tests.py` | Testes *pure-stdlib* e Django do simulador e das views |

### 6.2 Execução Standalone dos Testes Sem Docker (referência)

- Simulador (stdlib pura): `python iot_simulator/test_colony_robot.py`
- Comparador V&V (stdlib pura): `python middleware-dt/robafis/test_comparar_baseline.py`
- Cenário DTDL/reset (SQLite em memória, requer Django): `python middleware-dt/scenarios/test_robafis_scenario.py`
