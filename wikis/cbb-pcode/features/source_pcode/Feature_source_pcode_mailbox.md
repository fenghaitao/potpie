Feature Name
- source_pcode_mailbox — Pcode Mailbox Interface and Crashdump Support

Feature Description
- Implements a hardware mailbox abstraction used by pcode (microcode/firmware) to receive commands and return responses, and provides higher-level adapters and command handlers (including crashdump handling) that translate between host-side protocols (BIOS/HPM/B2P) and the mailbox register interface.
- Solves the problem of safely issuing pcode/HPM commands, converting return codes between different domains (BIOS mailbox ↔ B2P), marshaling command/response data to MMIO/IO registers, and exposing a crashdump retrieval path that queries pcode agents and reads crashlog frames or TorDump data from registers.

Key Classes and Functions
- Mailbox (source/pcode/mailbox/mailbox.h:53)
  - Implements the Mailbox class constructors and the CommandHandler functor. Initializes hardware register mappings and defines the interface used for command execution and response handling.
- CommandHandler::operator(...) / mailbox constructors (source/pcode/mailbox/mailbox.h:55)
  - Implements the CommandHandler functor and the core Mailbox constructor logic. Sets up register interfaces and provides binding to physical address ranges for mailbox operations.
- data0_reg (source/pcode/mailbox/mailbox.h:74)
  - Hardware register accessor wrapper for mailbox DATA0 register. Part of the low-level HAL for reading/writing mailbox payload words.
- data1_reg (source/pcode/mailbox/mailbox.h:75)
  - Hardware register accessor wrapper for mailbox DATA1 register (if present). Used to support larger payloads when available.
- data1_exists (source/pcode/mailbox/mailbox.h:76)
  - Query helper to detect whether the DATA1 register/interface exists for a given mailbox instance.
- per_ccp_instances (source/pcode/mailbox/mailbox.h:77)
  - Tracks mailbox instances per CCP (core control plane) or per hardware instance to allow per-CCP mailbox addressing and locking.
- restore_interface_reg (source/pcode/mailbox/mailbox.h:78)
  - Utility used to restore mailbox interface registers to a known state (called both internally and by external flows).
- ptpcbclk_io_header (source/pcode/mailbox/mailbox.h:79)
  - Backend C++ class that models the mailbox register layout and supports command dispatch and lock/status queries.
- B2P mailbox adapter group (source/pcode/mailbox/b2p_mbx_adapter.h:20–34)
  - get_OPCODE (source/pcode/mailbox/b2p_mbx_adapter.h:20)
  - set_OPCODE (source/pcode/mailbox/b2p_mbx_adapter.h:21)
  - get_PARAMETER (source/pcode/mailbox/b2p_mbx_adapter.h:25)
  - set_PARAMETER (source/pcode/mailbox/b2p_mbx_adapter.h:26)
  - get_RUN_BUSY / set_RUN_BUSY (source/pcode/mailbox/b2p_mbx_adapter.h:32, :34)
  - These functions implement the B2P adapter: translate HPM/Bios mailbox return codes into B2P completion codes and issue translated commands to the underlying mailbox interface.
- crashdump_cmd (source/pcode/mailbox/peci_mbx.cpp:607)
  - Handles crashdump-related commands. Supports discovery queries (feature/agent support, trusted agent IDs), retrieval of crashlog data frames and TorDump data, and orchestration of mailbox commands required to obtain crashdump contents. Calls into mailbox command execution helpers and many support routines to validate/convert instance IDs, align MMIO offsets, and read IA MSRs / fake MSR accessors.

Local Interactions
- The cluster centers on the Mailbox abstraction and its use by higher-level handlers (notably crashdump_cmd).
- Notable call relationships (derived from the intra-cluster call graph):
  - crashdump_cmd → Mailbox
  - crashdump_cmd → run_mailbox_command (issues mailbox commands and waits for completion)
  - crashdump_cmd → init_handler_data (prepare per-command handler state)
  - crashdump_cmd → convert_return_code (translate mailbox/Bios return codes)
  - crashdump_cmd → drop_all_inflight_messages (clear inflight queues before crashdump operations)
  - crashdump_cmd → peci_handle_pcode_ucode_queue (process the pcode/ucode queue as part of PECI flows)
  - crashdump_cmd → peci_read_write_fp_handler_tx (PECi read/write front-end helper for TX path)
  - crashdump_cmd → peci_cross_pkgc_checker (cross-package consistency checks)
  - crashdump_cmd → is_agent_id_trusted, check_and_convert_cbo_port_id, get_cbo_accessor (agent/port validation and accessor resolution)
  - crashdump_cmd → is_fake_msr_legal_instance_id, is_scoped_cr_legal_instance_id, get_fake_accessor (fake accessor validation)
  - crashdump_cmd → resolve_msr_type, is_instance_id_valid, resolve_fid_for_msr, handle_read_msr_no_pending (MSR resolution and read handlers)
  - crashdump_cmd → align_mmio_offset_and_byte_enable, align_mmio_data_out (MMIO data alignment helpers)
  - crashdump_cmd → check_core_in_reset, read_ia_msr_cmd (core reset checks and IA MSR reads)
  - crashdump_cmd → set_read_write_msr_thread_id, port_id_is_uclk (additional helpers)
  - crashdump_cmd → drop_all_inflight_messages, peci_handle_pcode_ucode_queue (repeated—used in multiple phases)

(approximate call graph)
sequenceDiagram
  participant Crash as crashdump_cmd
  participant MB as Mailbox
  participant Run as run_mailbox_command
  participant Init as init_handler_data
  participant Conv as convert_return_code
  participant Drop as drop_all_inflight_messages
  participant PECI as peci_handle_pcode_ucode_queue
  Crash->>Init: init_handler_data
  Crash->>Drop: drop_all_inflight_messages
  Crash->>MB: Mailbox (construct / access)
  Crash->>Run: run_mailbox_command
  Run->>Conv: convert_return_code
  Crash->>PECI: peci_handle_pcode_ucode_queue
  Note over Crash,MB: Many validation/accessor helpers invoked (is_agent_id_trusted, get_cbo_accessor, resolve_msr_type, etc.)

(Above relationships are taken from the provided intra-cluster call edges. Any other links are inferred and labeled as such.)

External Dependencies
- Functions / facilities this cluster calls externally (selected):
  - is_ccp_exist — check CCP presence before binding mailbox instances
  - read_dword, read_io_32b_direct — low-level register/IO read helpers used by mailbox register accessors
  - peci_block_unblock_cbbc — PECI flow coordination utilities invoked by handlers
  - is_in_hold_ring_fast_c3 — platform/power-state checks used by command preconditions
  - restore_interface_reg — used both internally and via external callers to reset mailbox interface state
  - TO_64 — utility for 64-bit conversions used in MMIO/data assembly
  - get_coremask_by_ccp_id — per-CCP coremask resolution used by instance mapping
  - tstb, get_next_table_data — table parsing utilities used for crashdump/frame iteration
- External callers into this cluster (entry points):
  - operator (constructors / CommandHandler usage)
  - zero_cmd, init — command initialization entry points that bind into mailbox handling code
  - restore_interface_reg — external requests to reset the interface
  - complete_with_status — completion path used by other clusters to observe mailbox command results
  - REGISTER_SLOW_EVENT_HANDLER — this cluster is visited by the REGISTER_SLOW_EVENT_HANDLER cross-cutting flow
  - FOREACH_BIT / FOREACH_BIT_64 — iteration helpers that enumerate mailbox/CCP instances
  - data_reg, pega_handle_pcode_ucode_queue — other subsystems that reach into Mailbox behavior

Key Working Flows (brief)
- Command Issue Flow
  - Higher-level adapter (B2P or HPM translator) translates incoming request → mailbox command layout → uses Mailbox/run_mailbox_command to write registers and start execution → converts mailbox return code to protocol-specific completion code and returns response.
- Crashdump Flow
  - crashdump_cmd validates caller/agent/instance → drops inflight messages and processes pcode ucode queue as needed → issues mailbox reads for crashlog/TorDump frames (via run_mailbox_command + Mailbox) → performs necessary MSR/MMIO alignment and reads → returns assembled crashdump frames to caller.

Notes / Implementation Risks
- Hardware register presence is conditional (DATA1 may not exist). Handlers must branch based on data1_exists to avoid overrun or invalid MMIO access.
- Conversion between BIOS mailbox return codes and B2P/HPM codes is centralized in the b2p_mbx_adapter module; any change to mailbox return semantics should update conversion tables.
- crashdump_cmd touches many validation and accessor helpers — correctness depends on consistent instance-id/scoped-CR/MSR resolution across accessor layers.

If you need diagrams expanded (per-function sequence traces) or a mapping of mailbox registers to concrete MMIO offsets, tell me which part you want next.