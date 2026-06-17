Feature Name
- MCTP → PECI packet handling and MMIO command translation (source_pcode_flows_mctp)

Feature Description
- This feature implements the p-code layer for receiving, parsing and responding to MCTP (Management Component Transport Protocol) messages that carry PECI/MMIO and MSR-style commands. It converts raw MCTP packet payloads read from hardware MMIO into internal PECI command structures, validates MMIO/MMIO-like fields, issues PECI mailbox calls, and writes MCTP-formatted responses back to hardware registers. The feature also provides packet I/O primitives (consume/write) for reading/writing 64-bit payload chunks from IO_MCTP_MESSAGE_PAYLOAD registers and supports handlers for normal transmission, non-atomic MSR access, and recovery flows.

Key Classes and Functions
(Each entry lists the symbol and its primary source location; descriptions are intentionally compact.)

- packet2cmd (source/pcode/flows/mctp/mctp.cpp:188)  
  Converts an MCTP packet payload into the internal PECI command structure based on opcode. Supports Read/Write IA MSR, Endpoint Config, Crashdump, MMIO-like commands, performs detailed validation of parameters and sets up the command structure for execution.

- packet2cmd_mmio_common_fields (source/pcode/flows/mctp/mctp.cpp:149)  
  Helper that parses and validates common MMIO fields out of a packet to populate the command structure (address offsets, base addresses, device IDs, lengths, pad/dword counts). Checks for illegal values against PECI/MMIO constraints and sets packet-related control fields (NUM_DWORDS, PADLEN, EIDs).

- run_peci_cmd (source/pcode/flows/mctp/mctp.cpp:132)  
  Orchestrates execution of a prepared PECI command: calls packet2cmd to decode, invokes the external mailbox/PECi interface, and then converts results back into the MCTP/packet wire format (via cmd2packet or equivalent). Handles illegal-data/error paths.

- prepare_and_send_mctp_peci_response (source/pcode/flows/mctp/mctp.cpp:29)  
  Finalizes and transmits an MCTP PECI response: swaps EIDs, computes padding and DWORD counts, clears control bits and writes response dwords to the message payload registers.

- mctp_fp_handler_tx (source/pcode/flows/mctp/mctp.cpp:90)  
  Fast-path event handler invoked on incoming MCTP messages. Detects and ignores spurious events, ensures single-message processing, consumes the packet, resolves opcode and delegates command handling (e.g., to run_peci_cmd or MSR handlers). Responsible for initial per-message bookkeeping.

- mctp_read_write_msr_non_atomic_handler (source/pcode/flows/mctp/mctp.cpp:66)  
  Handles non-atomic MSR read/write operations received via MCTP: consumes packet, executes PECI MSR action, and sends the response or triggers a recovery/timer if needed.

- register_transactions (source/pcode/flows/mctp/mctp.h:101)  
  Declarations related to registering fast event handlers and transaction lifecycle functions used to wire the MCTP handlers into the firmware’s event subsystem.

- post_fw_update_init (source/pcode/flows/mctp/mctp.h:102)  
  Declarations for post-firmware-update initialization routines used to (re-)register handlers or perform recovery / re-synchronization of MCTP state.

- mctp_fp_handler_tx (declaration) (source/pcode/flows/mctp/mctp.h:103)  
  Header declaration for the fast-path transmit handler.

- mctp_recovery_fp_handler_tx (source/pcode/flows/mctp/mctp.h:104)  
  Declaration for the recovery fast-path handler used when commands span long-running operations or require timed retries.

- mctp_read_write_msr_non_atomic_handler (declaration) (source/pcode/flows/mctp/mctp.h:105)  
  Header declaration for the non-atomic MSR handler.

- global_mctp_read_write_msr_non_atomic_handler (source/pcode/flows/mctp/mctp.h:106)  
  Declaration for a global variant of the MSR non-atomic handler (used across multiple transaction contexts).

- prepare_and_send_mctp_peci_response (declaration) (source/pcode/flows/mctp/mctp.h:107)  
  Header-level interface for sending PECI responses over MCTP.

- MCTPpacket (constructor & class) (source/pcode/flows/mctp/mctp.h:122)  
  Class representing an in-memory view of an MCTP message. Encapsulates a small packet buffer and provides methods to read (consume) and write payload dwords to/from the IO_MCTP_MESSAGE_PAYLOAD registers.

- consume (MCTPpacket::consume) (source/pcode/flows/mctp/mctp.h:124)  
  Implementation that pulls 64-bit chunks from the hardware payload registers into the packet buffer for processing.

- write (MCTPpacket::write) (source/pcode/flows/mctp/mctp.h:124)  
  Writes packet dwords back to hardware payload registers when preparing a response.

- mctp_fp_handler_tx (declaration/implementation overlap) (source/pcode/flows/mctp/mctp.h:103 / mctp.cpp:90)  
  Note: both declaration and implementation are part of the module and coordinate event handling and payload IO through MCTPpacket.

Local Interactions
- High-level: The central packet parsing/translation routine in this cluster is packet2cmd_mmio_common_fields which surfaces commonly-used MMIO and packet control fields to the rest of the flow (it is referenced by packet2cmd and run_peci_cmd and multiple handlers).
- mctp_fp_handler_tx is the entry point for an incoming message event: it consumes the packet (MCTPpacket::consume), reads the opcode (get_MCTP_OPCODE), and delegates to an appropriate handler:
  - For general PECI commands: run_peci_cmd → packet2cmd → packet2cmd_mmio_common_fields (to populate the command) → mailbox/PECi execution → prepare_and_send_mctp_peci_response (to emit the response).
  - For non-atomic MSR flows: mctp_read_write_msr_non_atomic_handler and its global variant handle consumption, execution, and follow-up (including arming/disarming timers and recovery handlers as required).
- The MCTPpacket class is used by handlers to move 64-bit dwords between IO_MCTP_MESSAGE_PAYLOAD registers and the local packet buffer via consume/write.
- packet2cmd_mmio_common_fields directly interacts with (or sets) packet-level helpers and fields: set_NUM_DWORDS, set_PADLEN, get_MCTP_OPCODE, get_DESTINATION_EID, get_SOURCE_EID, get_TO, get_RQ, set_DESTINATION_EID, set_SOURCE_EID (these are used to interpret and normalize packet header/metadata).

(approximate call graph)
Note: arrows reflect call relationships present in the source-call edges derived from the cluster. Labelled "(inferred, unverified)" where the exact source-to-target mapping is suggested by the call graph but not individually enumerated in the provided edge list.

sequenceDiagram (approximate call graph)
    participant Event as mctp_fp_handler_tx
    participant Packet as MCTPpacket
    participant Parser as packet2cmd_mmio_common_fields
    participant Decode as packet2cmd
    participant Run as run_peci_cmd
    participant Prep as prepare_and_send_mctp_peci_response
    participant MSRHandler as mctp_read_write_msr_non_atomic_handler
    participant Recovery as mctp_recovery_fp_handler_tx
    participant Reg as register_transactions

    Event->>+Packet: consume payload (MCTPpacket::consume)
    Event->>+Decode: identify opcode (get_MCTP_OPCODE)
    Decode->>+Parser: parse MMIO/common fields
    Parser->>+Reg: (calls/uses) register_transactions (per declarations)
    Decode->>+Run: hand-off prepared command
    Run->>+Prep: prepare_and_send_mctp_peci_response
    Event->>MSRHandler: (non-atomic opcode) handle MSR flow
    MSRHandler->>Recovery: (may trigger) recovery handler / timers (inferred, unverified)
    Note right of Parser: Parser also calls/sets packet header helpers (set_NUM_DWORDS, set_PADLEN, EIDs) and may call cmd2packet (inferred, unverified)

External Dependencies
- This cluster calls external platform/firmware primitives:
  - get_data64 / set_data64 (reading/writing 64-bit data to/from shared buffers)
  - write (IO register write primitive)
  - getHalf (bit/byte extraction helpers)
  - insert_bits (bitfield insertion helper)
  - sample_tsc / arm_timer / disarm_timer (timing and timer management used for recovery/non-atomic flows)
  - REGISTER_FAST_EVENT_HANDLER (to register the mctp_fp_handler_tx and recovery handlers)
  - consume (used both as MCTPpacket::consume and externally in other modules)
- External callers into this cluster (entry points used by other modules/initialization):
  - post_fw_update_init (used during firmware update or boot to initialize MCTP handlers)
  - register_transactions (initial registration of handlers)
  - mctp_fp_handler_tx (registered as a fast event handler: invoked by the event dispatch system)
  - consume / write (MCTPpacket methods are called when other flows need to read/write message payloads)

Notes and Implementation Observations
- packet2cmd_mmio_common_fields acts as the “sanitizer/validator” for packet-derived MMIO parameters; most illegal-data checks are centralized here to avoid duplicating validation logic across opcodes.
- The MCTPpacket consume/write primitives operate on 64-bit chunks mapped to IO_MCTP_MESSAGE_PAYLOAD registers; handlers rely on these primitives to assemble the in-memory packet before parsing and to write results back.
- Handlers provide both immediate (fast-path) response logic and support for long-running/non-atomic flows via recovery handlers and timers; the firmware coordinates these via register_transactions and post_fw_update_init during initialization.

If you want, I can:
- Expand any of the function descriptions with parameter-level details and expected wire-layouts (NUM_DWORDS/PADLEN interpretation).
- Produce a more granular sequence diagram for a specific opcode (e.g., MMIO read vs MSR write).