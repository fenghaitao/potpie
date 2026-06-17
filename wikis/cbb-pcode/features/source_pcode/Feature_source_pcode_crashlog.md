Feature: source_pcode_crashlog
==============================

Cluster: module::source/pcode/crashlog

Feature Description
-------------------
The crashlog feature provides the Crash Log Agent running on PCODE that is responsible for detecting a trigger event (watchdog, machine check, explicit request, etc.), collecting a pre-defined set of telemetry and state ("recipe"), validating tracker entries, sanitizing sensitive addresses, and writing the consolidated crash record into persistent storage. It implements multiple "transactors" to read from different hardware fabrics (Host, IOSF/Sideband, MMIO, core architecture/MSR, streaming sources, Table-of-Records) and a tracker subsystem to handle repeating frame collections (for example TOR/CBO trackers). The feature includes fault-tolerance and timeouts for collection, and prevents leaking secure-region memory.

Why this exists
- Automates and standardizes system-state capture for post-mortem debugging.
- Supports heterogeneous data sources (host, sideband, MMIO, streaming) under one recipe-driven collection model.
- Protects sensitive memory by validating/ sanitizing physical addresses and applying tracker validity rules.

Key Classes and Functions
-------------------------
Each function is listed with the source file and approximate start line.

- ExecuteInstr (source/pcode/crashlog/crashlog_agent.cpp:1001)  
  Main instruction execution loop for the Crash Log Agent p-code interpreter. Decodes opcodes in the agent's script/recipe and performs actions such as starting/ending records, invoking register-collection, configuring transactors, branching, and handling control flow related to collection sequences.

- trigger_crashlog (source/pcode/crashlog/crashlog.cpp:242)  
  Entry-point trigger function that validates that the agent and environment are in a suitable state, then collects data according to a recipe and updates crashlog status registers. Handles top-level orchestration when a crashlog event is requested.

- CollectRegisters (source/pcode/crashlog/crashlog_agent.cpp:878)  
  Collects register frames/elements by iterating recipe elements, requesting data via the active transactor, coping with faults/timeouts, and writing the returned data into storage. Implements per-element retries and completion semantics.

- GetTrackerTypeInfo (source/pcode/crashlog/crashlog_agent_tracker.cpp:126)  
  Returns tracker-specific configuration such as allowed position limits and frame sizes for tracker IDs (examples: CBO_TOR, SCA_TOR, HAMVF, DUMMY). Used to size buffers and validate tracker state.

- crashlog_req_handler_tx (source/pcode/crashlog/crashlog.cpp:144)  
  Transaction handler that processes incoming crashlog requests, determines/normalizes the trigger reason, and initiates the crashlog collection flow (calls into trigger_crashlog or associated dispatch).

- IsCurrentTrackerEntryValid (source/pcode/crashlog/crashlog_agent_tracker.cpp:439)  
  Validates whether the current tracker entry should be considered for collection. Supports evaluation before or after collection and uses configurable masks/logic (AND / OR) to decide validity based on set/unset bits in frames.

- get_tordump_data_blocking (source/pcode/crashlog/crashlog_agent_glue.cpp:314)  
  Blocking reader for CBO TOR mailbox entries. Handles mapping from TOR indices to physical addresses, validates chunk metadata, and sanitizes addresses to prevent exposing protected regions.

- CrashLogAgent_StreamTransactor (source/pcode/crashlog/crashlog_agent_glue.cpp:628)  
  Stream transactor that reads from streaming sources (eg Core mailbox streams). Implements flow-control, chunked reads, and timeout behavior so recipes can consume stream-style frames.

- Control_TrackerTransactor (source/pcode/crashlog/crashlog_agent.cpp:465)  
  Handles control operations for the tracker subsystem. Supports operations such as resetting tracker state, flipping validity bits, and adding/removing fields per control request IDs.

- CrashLogAgent_CoreArchTransactor (source/pcode/crashlog/crashlog_agent_glue.cpp:713)  
  Transactor used to read core-architecture resources (MSRs) via a P2U mailbox. Validates CCP/PCODE state, issues mailbox commands, and waits for completion before returning data to the agent.

- handle_watcher (source/pcode/crashlog/crashlog.cpp:669)  
  Processing logic for the crashlog watcher interface — incoming commands or periodic watchers invoked by BIOS or debug probes are parsed and forwarded into the crashlog request path.

- CrashLogAgent_IOSFSideBandTransactor (source/pcode/crashlog/crashlog_agent_glue.cpp:521)  
  Implements register reads over IOSF sideband fabrics (GPSB/PMSB). Builds sideband headers, supports extended addressing, and returns register payloads to the agent.

- CrashLogAgent_HostTransactor (source/pcode/crashlog/crashlog_agent_glue.cpp:797)  
  Host-facing transactor to collect telemetry from ARC/PCODE host interfaces. Handles host-specific data types (ILINK/BLINK, FHM status, etc.), coordinates with higher-level helper functions to read recipes, write storage, and sanitize tracker entries.

- CrashLogAgent_GetTrackerDummyTransactionFrame (source/pcode/crashlog/crashlog_agent_tracker.cpp:850)  
  Dummy tracker frame provider used for testing / debug. Simulates different transaction outcomes (success, fault, timeout, skip) and sets valid bits according to debug configuration.

- address_is_in_secure_region (source/pcode/crashlog/crashlog_agent_glue.cpp:244)  
  Utility that checks whether a given physical address falls within a secure region (PRMRR, SEAMRR, MKTME or TDX-protected ranges). Used by readers to decide whether an address must be sanitized/zeroed to avoid leaking protected contents.

Local Interactions (approximate)
-------------------------------
This cluster is organized around a small set of transactors and tracker utilities. Most cross-calls originate from the Host transactor which is a central adapter that can call many helpers. The list below uses the observed intra-cluster call edges.

Primary intra-cluster relationships (observed):
- CrashLogAgent_HostTransactor → read_recipe (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_ReadRecipe (observed)
- CrashLogAgent_HostTransactor → write_storage / CrashLogAgent_WriteStorage (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_ReadStorage (observed)
- CrashLogAgent_HostTransactor → sb_response_to_crashlog (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_GetTimeStamp (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_GetFirmwareVersion (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_GetAgentId (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_GetStaticConfigRevision (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_GetDieID / CrashLogAgent_GetSocketID (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_Precondition / CrashLogAgent_SetVariable (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_GetTrackerTransactionFrame (observed)
- CrashLogAgent_HostTransactor → address_is_in_secure_region (observed)
- CrashLogAgent_HostTransactor → get_tordump_data_blocking (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_TrackerSanitizeEntry (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_DummyTransactor (observed)
- CrashLogAgent_HostTransactor → handle_fbe_register_read (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_IOSFSideBandTransactor (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_MMIOTransactor (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_StreamTransactor (observed)
- CrashLogAgent_HostTransactor → CrashLogAgent_CoreArchTransactor (observed)

Other local relations noted in the cluster:
- ExecuteInstr drives collection sequences and will invoke CollectRegisters and transactor control functions (inferred, unverified in the provided edge list).
- CollectRegisters calls into the active transactor implementations (inferred, unverified).

(approximate call graph)
Note: only observed call edges are asserted above. The following mermaid-style sequence diagram depicts the main flow conceptually (labels "->" indicate calls; some edges are inferred from architecture and marked):

sequenceDiagram
    participant Request as crashlog_req_handler_tx
    participant Agent as ExecuteInstr
    participant Trigger as trigger_crashlog
    participant Collect as CollectRegisters
    participant Host as CrashLogAgent_HostTransactor
    participant Core as CrashLogAgent_CoreArchTransactor
    participant Stream as CrashLogAgent_StreamTransactor
    participant IOSF as CrashLogAgent_IOSFSideBandTransactor
    participant Tracker as IsCurrentTrackerEntryValid
    Request->>Trigger: start trigger (observed)
    Trigger->>Agent: run recipe / p-code (inferred, unverified)
    Agent->>Collect: collect registers (inferred, unverified)
    Collect->>Host: use active transactor (inferred, unverified)
    Host->>Core: core MSR reads (observed)
    Host->>Stream: stream reads (observed)
    Host->>IOSF: sideband reads (observed)
    Host->>Tracker: tracker frame handling (observed)
    Host->>CrashLogAgent_WriteStorage: write results (observed)

External Dependencies
---------------------
External callers into this cluster:
- CrashLogAgent_ReadRecipe
- CrashLogAgent_GetTrackerDummyTransactionFrame
- reset_reg
- consume
- CrashLogAgent_MMIOTransactor
- CrashLogAgent_HostTransactor
- CrashLogAgent_GetAgentId
- store_secure_config
- reg
- CrashLogAgent_GetFirmwareVersion

External functions / systems this cluster calls:
- write_portid_override_no_mca
- tstb
- get_cbo_logical_mask
- read_io_32b_direct
- in_progress
- set_data64
- value (register helpers)
- reg (register helpers)
- CrashLogAgent_GetSocketID
- is_ring_idle_on_c0

Security and robustness notes
-----------------------------
- Reads that yield physical addresses are sanitized by address_is_in_secure_region and by tracker sanitize helpers to avoid exposing PRMRR/SEAMRR/MKTME/TDX-protected memory.
- Tracker subsystem supports pre/post validation logic and multiple validity masks to avoid recording partial or corrupted entries.
- Transactors implement timeouts and transactional statuses (success, fault, timeout, skip) so CollectRegisters can proceed without stalling the platform.

Key Working Flows
-----------------
- ADD_HPM_OPCODE_HANDLER cross-cutting flow: the crashlog agent is visited by opcode handler registration flows that extend instruction semantics for high-priority collection scenarios.
- Recipe-driven collection: request -> trigger_crashlog -> ExecuteInstr interprets the recipe -> CollectRegisters drives transactors -> write storage.
- Tracker dump (TOR/CBO): get_tordump_data_blocking reads mailbox TOR entries; tracker logic (GetTrackerTypeInfo, IsCurrentTrackerEntryValid) decides whether frames should be included.

If you need, I can expand any section (for example, describe the p-code opcode family supported by ExecuteInstr, or produce a more detailed sequence diagram limited to a particular transactor).