Feature Name
- PUnit Sideband Receiver (verif_simics_ext_ptl-punit-fox2_punit-sideband)

Feature Description
- Implements the PUnit-sideband message receiver for the Fox2 platform inside the SIMICS-based verification environment. It receives system-bus (SB) / sideband messages from the simulator, canonicalizes Fox2 MSGC/segment addresses, services memory/register read-writes, and routes special opcodes (power/reset/firmware/QoS/virtual-wire/strap operations) to dedicated handlers. This cluster solves the problem of converting simulator sideband traffic into the PUnit-visible register/strap updates and event signals used during modeled platform verification.

Key Classes and Functions
(Each entry cites the source file and approximate start line)

- sb_from_simics (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:53)  
  Entry-point called by SIMICS glue to deliver an SB message. Builds an internal message object and routes read/write memory operations to the receiver.

- process_msg_common (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:102)  
  Determines receiver type (GPSB vs PMSB), initializes receiver state from the message header/flags, and dispatches processing.

- verify_extended_id (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:129)  
  Validates and decodes the extended core ID (FID + cluster ID) from a message; logs a critical error if the ID is unknown.

- process (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:183)  
  High-level dispatcher for an incoming sideband message. Validates the message and attempts special-opcode handling or a memory operation; reports unsupported opcodes.

- handle_memop (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:219)  
  Implements MSGC memory/register accesses: parses addresses, switches on opcode, performs read/write to the fabric registers map, builds responses for read operations.

- get_fox2_canonize_address (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:347)  
  Constructs and canonicalizes an address key for Fox2 MSGC register space by extracting header/payload/segment/FID info from the current message.

- get_reg (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:393)  
  Reads a 32-bit register value from the fabric registers map using a canonized address key; honors byte-enable masking for partial byte reads.

- set_reg (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:423)  
  Writes a 32-bit payload to a register identified by a MSGC address. Iterates matching descriptors, applies byte-enable masks for partial writes, and updates the registers map; emits logs.

- memory_bar_access (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver.cpp:453)  
  Handles accesses that target BAR-mapped regions (e.g., MCHBAR). Applies address masking per-BAR and reports unimplemented BAR handlers.

Special-opcode / event handlers (in punit-sb-receiver-special-opcodes.cpp)

- handle_special_opcodes (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver-special-opcodes.cpp:48)  
  Top-level router for non-standard opcodes. Routes power/reset, firmware update, QoS, virtual-wire, strap, FLR and other platform control messages to specific handlers.

- handle_qos_dmd (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver-special-opcodes.cpp:227)  
  Routes QoS demand messages to source-specific handlers and generates response messages when required.

- handle_qos_dmd_ipu_pb (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver-special-opcodes.cpp:252)  
  QoS handler for IPU_PB source: parses resource vectors (memory/core/clock/fabric flags) and programs LTR (local thermal reporting) or NDE message MSRs/registers depending on flags.

- handle_qos_dmd_pmc (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver-special-opcodes.cpp:290)  
  QoS handler for PMC source: extracts memory/core resource flags and updates PMC-visible control registers for LTR/NDE message types.

- handle_virtual_wire_msg (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver-special-opcodes.cpp:206)  
  Handles virtual-wire messages (completion/handshake signals) by setting register flags corresponding to the source port to indicate completion of state-machine steps.

- set_strap_set (verif/simics_ext/ptl-punit-fox2/punit-sideband/punit-sb-receiver-special-opcodes.cpp:322)  
  Writes strap/configuration registers based on an incoming message payload and marks strap-data-available via a misc-bit indicator.

Local Interactions
- The cluster is organized as a small receive/dispatch pipeline:
  - sb_from_simics -> process_msg_common -> process  
    (sb_from_simics constructs the message and hands it off; process_msg_common chooses GPSB/PMSB semantics and process performs opcode handling).
  - process attempts to handle special opcodes first via handle_special_opcodes; if not handled, it calls handle_memop to perform memory/register operations.
  - handle_memop uses get_fox2_canonize_address to create canonical address keys, then calls get_reg or set_reg depending on operation type; memory BAR accesses go through memory_bar_access.
  - handle_special_opcodes dispatches to handlers such as handle_qos_dmd, handle_virtual_wire_msg, set_strap_set, and other FLR-related handlers.
  - handle_qos_dmd routes based on source-id to handle_qos_dmd_ipu_pb or handle_qos_dmd_pmc.
  - mask_mch_bar (utility referenced in the call graph) is used by address/handler paths to mask addresses before processing (appears to feed into both special-opcode and memop paths).

(approximate call graph)
Note: only relationships present in the provided intra-cluster call edges are asserted below; any additional linking is labeled "(inferred, unverified)".

mermaid
sequenceDiagram
    participant SIMICS as sb_from_simics (punit-sb-receiver.cpp:53)
    participant COMMON as process_msg_common (punit-sb-receiver.cpp:102)
    participant PROC as process (punit-sb-receiver.cpp:183)
    participant SPECIAL as handle_special_opcodes (punit-sb-receiver-special-opcodes.cpp:48)
    participant MEMOP as handle_memop (punit-sb-receiver.cpp:219)
    participant CANON as get_fox2_canonize_address (punit-sb-receiver.cpp:347)
    participant GET as get_reg (punit-sb-receiver.cpp:393)
    participant SET as set_reg (punit-sb-receiver.cpp:423)
    participant BAR as memory_bar_access (punit-sb-receiver.cpp:453)
    participant QOS as handle_qos_dmd (punit-sb-receiver-special-opcodes.cpp:227)
    participant QIPU as handle_qos_dmd_ipu_pb (punit-sb-receiver-special-opcodes.cpp:252)
    participant QPMC as handle_qos_dmd_pmc (punit-sb-receiver-special-opcodes.cpp:290)
    participant VW as handle_virtual_wire_msg (punit-sb-receiver-special-opcodes.cpp:206)
    participant STRAP as set_strap_set (punit-sb-receiver-special-opcodes.cpp:322)
    participant MASK as mask_mch_bar (utility) (inferred)

    SIMICS->>COMMON: deliver message
    COMMON->>PROC: init and dispatch
    PROC->>SPECIAL: try special opcode handling
    alt special opcode handled
        SPECIAL->>QOS: route QoS (handle_qos_dmd)
        QOS->>QIPU: route to IPU_PB (handle_qos_dmd_ipu_pb)
        QOS->>QPMC: route to PMC (handle_qos_dmd_pmc)
        SPECIAL->>VW: handle virtual-wire
        SPECIAL->>STRAP: write strap registers
    else not handled
        PROC->>MEMOP: handle_memop
        MEMOP->>CANON: build canonical address
        CANON->>GET: read registers (get_reg) (for reads)
        CANON->>SET: write registers (set_reg) (for writes)
        MEMOP->>BAR: memory_bar_access (if BAR-target)
    end
    MASK->>SPECIAL: mask addresses for special handlers (inferred, unverified)
    MASK->>MEMOP: mask addresses for memop path (inferred, unverified)

External Dependencies
- The cluster depends on several external services/helpers (calls out from this cluster):
  - signal_event — used to raise simulator/platform events after processing.
  - address_key — helper used to build canonical keys (address canonicalization).
  - get_tsc — time-stamp counter reads for event timing/logging.
  - get_msgc_descriptors_map — obtains descriptors that describe register maps / matching keys for set_reg/get_reg.
  - with_be — utility to apply byte-enable masking on read/writes.
  - check / wait_time / TSTB / phase_ack — testbench/synchronization helpers used by some handlers to coordinate delays, acknowledgements and timing.
  - port_id_segment — helper used in address/header parsing.

- External callers into this cluster:
  - log_message — generic logging calls into this cluster (entry point for debug/log extracts).
  - get_reg — besides internal usage, get_reg is also listed as an external entry point (other clusters may request reads via this API).

Notes, Limitations, and Implementation Details
- Byte-enable (BE) handling: get_reg and set_reg honor partial-byte accesses by applying BE masks to 32-bit payloads.
- Canonical addressing: get_fox2_canonize_address centralizes MSGC/FID/segment decoding so multiple handlers operate on a normalized key into the registers map.
- QoS handling: QoS demand messages are split by source (IPU_PB vs PMC) and may manipulate LTR / NDE style control registers depending on memory/clock/fabric flags.
- BAR handling: memory_bar_access applies type-specific masking (MCHBAR and related); unimplemented BARs produce error logs.
- The local call graph includes several utility interactions (mask_mch_bar) that are treated as inferred based on the provided call edges — consult actual source for exact control-flow order and error paths.

Where to look in the repo
- punit-sb-receiver.cpp — core receiver, canonicalization, memop, reg access, and entry routines (lines shown above).
- punit-sb-receiver-special-opcodes.cpp — special opcode handlers (QoS, virtual-wire, strap, FLR-related handling).

This page summarizes the PUnit sideband receiver feature and how the major functions coordinate to convert simulator-sideband messages into PUnit-visible register updates and platform events.