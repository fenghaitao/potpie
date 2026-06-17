Feature Name
- MSGC register container and fabric access simulation (verif_foxcode_fox2_source_fox2sim_regs)

Feature Description
- This cluster implements the MSGC (message fabric / interconnect) register container used by the Fox2 simulator. It models register access semantics, multicast mappings, power/clock gating constraints, timing, and simple message posting/decoding. The feature solves these problems:
  - Provide a software model of hardware register behavior for MSGC and related fabrics (PMSB/CBB), including posted vs non-posted transactions and simulated response timing.
  - Validate firmware accesses against fabric/chop/power/clock gating rules and enforce per-port access restrictions.
  - Support multicast mapping (one-to-many register writes) and helpers to initialize hardware-specific multicast groups.
  - Support utilities to post and decode simple messages via the MSGC fabric registers and to convert register address/ID encodings into software-visible values for testbench use.

Key Classes and Functions
- init (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:168)
  - Initializes the MSGC register container: registers the agent, port IDs, multicast mappings, and spawns fiber instances (msgc_fiber) configured with hardware register paths for MSGC or PMSB fabrics.

- config_fabric_timing (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:138)
  - Configures timing and gating expressions for ports, updating worst-case timings, merging power/clock gate expressions, and recording clock names. Handles invalid port IDs with error reporting.

- msgc_fiber (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:301)
  - Main fiber loop that processes MSGC register transactions. It waits for run/busy assertions, handles posted and non-posted transactions with simulated delays, generates responses, and manages message decode/path processing.

- address_key (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:458)
  - Processes firmware access requests by validating address keys, enforcing CBO power-state restrictions, filtering certain opcodes (e.g., WRONCE), and performing 32-bit/64-bit register read/write operations as appropriate.

- get_set_reg_and_print (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:737)
  - Core helper for reading or writing a register value given an address. Locates affected registers, supports multicast writes, validates access rights, performs read/modify/write with byte-enable semantics, and optionally prints debug info.

- msgc_post_simple_message (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:893)
  - Posts a "simple message" into the MSGC fabric by writing header/payload/extended destination registers, validating access to the target port ID, and strobbing the send signal to trigger fabric message handling.

- decode_simple_message (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:268)
  - Decodes a simple message from hardware message header/payload registers, validating opcode and destination and reconstructing the 64-bit payload/destination used by the simulator.

- init_multicast_mapping (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:561)
  - Initialize multicast mappings across fabrics (CBB and PMSB). Maps multicast groups to physical components (NC events, Santa units, CBO slices, IA/Atom CCPs) based on hardware metadata.

- one_multicast_mapping (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:605)
  - Helper to add a single mapping entry from a source port ID to a target port ID into the MSGCRegContainer’s multicast mapping lists. Performs parsing and validation of port IDs.

- check_firmware_access_to_port_id (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:662)
  - Validates if firmware can access a given port ID. Checks whether the target is chopped, power-gated, or clock-gated and returns simulated access timing if requested.

- msgc_access_fw (verif/foxcode/fox2/source/fox2sim/regs/msgc_delegate.h:19)
  - Backend entrypoint overridden by platform-specific implementations (Fox2/Simics). Implements the logic for message passing through register containers (header/payload semantics) used by high-level helpers such as msgc_post_simple_message.

- expand_port_ids_list (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:57)
  - Parses comma-separated port-id lists from configuration, resolves names to integer IDs via metadata, validates ranges, and returns a unique sorted list.

- FOREACH_BIT (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:581)
  - Iterates through physical CCP masks to complete multicast mapping initialization for the PMSB fabric (used by init_multicast_mapping).

- run (verif/foxcode/fox2/source/fox2sim/regs/reg_fsms.h:32) (inferred role)
  - Small FSM: monitors a bit register and clears it after a randomized delay; used to simulate transient hardware signals.

- get_xh (verif/foxcode/fox2/source/fox2sim/regs/reg_fsms.h:215)
  - Periodically updates a register with an incrementing value derived from an expression (used in some timing/heartbeat simulations).

Local Interactions
- The central operation for posting and handling messages is msgc_post_simple_message. According to the intra-cluster call graph, msgc_post_simple_message directly calls:
  - msgc_access_fw (verif/foxcode/fox2/source/fox2sim/regs/msgc_delegate.h:19)
  - addr_to_string (inferred, unverified)
  - size (inferred, unverified)
  - MSGCRegContainer (constructor/manager) (inferred entry)
  - config_fabric_chopped (external entry, see External Dependencies)
  - decode_simple_message (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:268)
  - check_firmware_access_to_port_id (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:662)
  - get_set_reg_and_print (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:737)
  - get_fabric_prefix (inferred, unverified)
  - expand_port_ids_list (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:57)
  - register_port_ids / dump_registered_port_ids (inferred, unverified)
  - combine_fabric_expr (inferred, unverified)
  - register/agent writable helpers: agent_reg / agent_writable_reg (inferred, unverified)
  - address / msgc_fiber (interaction via container/fibers) (inferred, unverified)
  - address_key (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:458)
  - init / init_multicast_mapping / FOREACH_BIT (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:{168,561,581})

- msgc_fiber consumes accesses produced by register writes/reads and uses:
  - decode_simple_message (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:268) (for message payload decoding)
  - get_set_reg_and_print (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:737) (to execute register R/W)
  - address_key (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:458) (to validate/interpret accesses)
  - check_firmware_access_to_port_id (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:662) (to validate accessability)
  - msgc_post_simple_message (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:893) (interaction loop when posting messages)

(approximate call graph)
- Note: the diagram below only asserts call relationships listed explicitly in the provided call edges. Other links referenced above are marked "(inferred, unverified)".

sequenceDiagram
    participant Testbench as TB (external)
    participant MSGC as msgc_post_simple_message
    participant AccessFW as msgc_access_fw
    participant AddrKey as address_key
    participant GetSet as get_set_reg_and_print
    participant Decode as decode_simple_message
    participant CheckFW as check_firmware_access_to_port_id
    participant Init as init
    participant Fiber as msgc_fiber

    TB->>MSGC: invoke post simple message
    MSGC->>AccessFW: msgc_access_fw
    MSGC->>CheckFW: check_firmware_access_to_port_id
    MSGC->>GetSet: get_set_reg_and_print
    MSGC->>Decode: decode_simple_message
    MSGC->>Init: init (inferred, unverified)
    Fiber->>AddrKey: address_key
    Fiber->>GetSet: get_set_reg_and_print
    Fiber->>Decode: decode_simple_message

External Dependencies
- Calls into this cluster (external entry points):
  - address_key (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:458)
  - config_fabric_chopped (external config helper)
  - init (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:168)
  - cold_reset_all_regs / warm_reset_all_regs (reset infrastructure)
  - FOREACH_BIT (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:581) (used during init_multicast_mapping)
  - MSGCRegContainer (container/object used by external setup)
  - watch, dump_to_file (test harness/debug utilities)
  - config_fabric_timing (verif/foxcode/fox2/source/fox2sim/regs/reg_containers_msgc.cpp:138)

- What this cluster calls externally:
  - cold_reset (reset helper)
  - TO_64 (64-bit conversion helper)
  - set_curr_fiber_identity (fiber scheduling/tracking)
  - value, reg_size, str (register meta/formatting helpers)
  - wait_changed_blocking (synchronization primitive)
  - rnd / random / e (random/timing helpers and error logging)
  - platform-specific msgc_access_fw override implementations (e.g., Fox2 vs Simics backends through msgc_delegate.h)
  - config and metadata queries (to resolve port ID names, clock/power gating expressions, etc.)

Notes and Implementation Concerns
- Access validation is conservative: before any register R/W the code checks chop/power/clock gating via check_firmware_access_to_port_id and rejects or simulates latency for invalid accesses.
- Multicast writes are supported: get_set_reg_and_print locates all targets for a given source port’s multicast list and applies writes using byte-enable semantics.
- Timing modeling is best-effort: config_fabric_timing and associated functions collect worst-case delays and msgc_fiber injects randomized response timing to approximate hardware behavior.
- The codebase exposes hooks (msgc_access_fw via msgc_delegate.h) so that platform-specific backends can implement delivery semantics (Fox2 vs Simics).

If you want, I can:
- Produce a concise sequence chart focused on a specific scenario (e.g., posted write -> response),
- Extract a minimal call tree for a single public API (msgc_post_simple_message or address_key),
- Or create a table mapping port ID names to multicast target sets as parsed by expand_port_ids_list.