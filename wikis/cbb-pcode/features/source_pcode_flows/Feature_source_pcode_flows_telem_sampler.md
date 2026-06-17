Feature Name
- Telemetry Sampler (source_pcode_flows_telem_sampler)

Feature Description
- This feature implements the firmware-side telemetry sampling subsystem used to collect, aggregate and ship selected telemetry registers from on-chip SRAM/aggregator memory into a data buffer on a configured cadence or on-demand. It:
  - Accepts and validates sample requests (one-shot or periodic).
  - Builds per-sampler index/mask lists that determine which telemetry registers are sampled.
  - Copies selected 64-bit registers into a linear data buffer.
  - Manages sampler timers (arm/disarm/timeout) and one-shot vs periodic behavior.
  - Ensures masks are trimmed to the actual number of enabled channels and calculates absolute addresses for buffer/aggregator access.

- Problem solved: provides a compact, configurable mechanism for collecting multiple telemetry registers on a timed or requested basis while offloading the selection, indexing and address math out of higher-level firmware components.

Key Classes and Functions
- sampler_get_request (source/pcode/flows/telem_sampler/telem_sampler.cpp:29)
  - Entry point that processes an incoming sampling request: reads control registers, validates the sampling mode (one-shot or periodic), computes timeout values, disarms existing timers, and initializes index tracking for the requested operation.

- sampler_update_indexes (source/pcode/flows/telem_sampler/telem_sampler.cpp:61)
  - Reads the hardware/software enable masks and select registers and produces the runtime list of register indices that must be sampled. Copies mask words, tracks how many register indices were requested and enforces the configured maximum.

- sampler_clear_request_and_arm_timer (source/pcode/flows/telem_sampler/telem_sampler.cpp:95)
  - Clears pending request flags, resets timestamps, and (if enabled) arms the timer that will trigger the data collection cycle.

- sampler_loop_finalize (source/pcode/flows/telem_sampler/telem_sampler.cpp:135)
  - Finalizes a sampling loop iteration: updates timestamps, disarms timers for one-shot mode, or re-arms timers for periodic modes.

- clear_exceeding_bits (source/pcode/flows/telem_sampler/telem_sampler.cpp:157)
  - Utility that clears unused bits in the last-used mask word and zeroes all subsequent mask words so that only the intended telemetry channels remain enabled.

- copy_register (source/pcode/flows/telem_sampler/telem_sampler.cpp:175)
  - Copies a single 64-bit telemetry register from a source SRAM/aggregator index into the destination index inside the configured data buffer.

- calculate_data_buffer_base_addr (source/pcode/flows/telem_sampler/telem_sampler.cpp:192)
  - Computes the absolute base address of the data buffer used to assemble sampled telemetry, supporting both absolute and relative addressing modes.

- calculate_aggregator_base_offset (source/pcode/flows/telem_sampler/telem_sampler.cpp:222)
  - Computes the absolute base offset for aggregator access and orchestrates per-bit/index processing (uses FOREACH_BIT_64, clear_exceeding_bits and copy_register to populate the buffer).

- register_transactions (source/pcode/flows/telem_sampler/telem_samplers_manager.cpp:6)
  - Registers the slow-event transaction handlers for the telemetry sampler(s). Maps events such as telemetry requests and timer timeouts to their associated handler functions for sampler 0, and optionally sampler 1 depending on hardware configuration.

- Header declarations (method group) (source/pcode/flows/telem_sampler/telem_sampler.h:109-114)
  - init (source/pcode/flows/telem_sampler/telem_sampler.h:109)
  - sync_timer (source/pcode/flows/telem_sampler/telem_sampler.h:110)
  - sampler_get_request (declaration) (source/pcode/flows/telem_sampler/telem_sampler.h:111)
  - sampler_update_indexes (declaration) (source/pcode/flows/telem_sampler/telem_sampler.h:112)
  - sampler_clear_request_and_arm_timer (declaration) (source/pcode/flows/telem_sampler/telem_sampler.h:113)
  - sampler_mark_if_ready_to_collect_data (declaration) (source/pcode/flows/telem_sampler/telem_sampler.h:114)

Local Interactions
- High-level flow (requests → build indexes → collect → finalize):
  1. An incoming telemetry request is delivered to sampler_get_request (telem_sampler.cpp:29).
  2. sampler_get_request disarms timers (external disarm), validates modes and initializes per-sampler tracking structures.
  3. sampler_update_indexes (telem_sampler.cpp:61) reads enable/select registers and constructs runtime masks / index lists that determine which registers are sampled.
  4. When collection is due (timer or immediate), the collection logic uses calculate_aggregator_base_offset (telem_sampler.cpp:222) which:
     - Iterates enabled bits (FOREACH_BIT_64) (call edge observed).
     - Calls clear_exceeding_bits (telem_sampler.cpp:157) to trim mask words.
     - Calls copy_register (telem_sampler.cpp:175) to move 64-bit words into the data buffer.
     - Calls calculate_data_buffer_base_addr (telem_sampler.cpp:192) to resolve the data buffer address for writes.
  5. After copying is complete, sampler_loop_finalize (telem_sampler.cpp:135) updates timestamps and either stops the sampler or re-arms the timer.
  6. sampler_clear_request_and_arm_timer (telem_sampler.cpp:95) may be invoked to clear request flags and arm the next cycle.

- (approximate call graph)
  Note: Only relationships that appear in the cluster call edges are asserted below; other relationships are marked "(inferred, unverified)".
  sequenceDiagram
    participant REQ as sampler_get_request
    participant UPD as sampler_update_indexes
    participant CLR_REQ as sampler_clear_request_and_arm_timer
    participant COPY as copy_register
    participant CLR_BITS as clear_exceeding_bits
    participant DATA_ADDR as calculate_data_buffer_base_addr
    participant AGG as calculate_aggregator_base_offset
    participant FINAL as sampler_loop_finalize
    participant REG as register_transactions

    REG->>REQ: register event handler (observed)
    REQ->>UPD: initialize and build index lists (observed)
    UPD->>AGG: produce masks/indices (inferred, unverified)
    AGG->>CLR_BITS: trim masks (observed)
    AGG->>COPY: copy 64-bit word into buffer (observed)
    AGG->>DATA_ADDR: compute buffer base (observed)
    FINAL->>CLR_REQ: finalize loop and clear/arm (observed)
    FINAL->>REQ: (may chain next cycle) (inferred, unverified)

- Additional observed calls (within cluster and to helpers)
  - calculate_aggregator_base_offset → FOREACH_BIT_64 (observed)
  - calculate_aggregator_base_offset → clear_exceeding_bits (observed)
  - calculate_aggregator_base_offset → copy_register (observed)
  - calculate_aggregator_base_offset → calculate_data_buffer_base_addr (observed)
  - sampler_1_loop_finalize_tx (an internal transaction handler name referenced in call graph) calls many of the sampler functions including init, sync_timer, sampler_get_request, sampler_update_indexes, sampler_clear_request_and_arm_timer, sampler_mark_if_ready_to_collect_data, sampler_collect_data, sampler_loop_finalize and specific per-sampler request/update TX routines (sampler_0_get_request_tx, sampler_1_get_request_tx, sampler_0_update_indexes_tx) — these call edges are present in the cluster trace (observed).

External Dependencies
- What this cluster calls (external services/APIs):
  - disarm(...) — to disarm existing timers before reconfiguring.
  - arm_delta_tsc(...) — to arm a timer for the next sampling interval.
  - get_due_time_tsc(...) / now() / sample_tsc(...) — to compute/track timing and timestamps.
  - write(...) / get_data64(...) — low-level register and SRAM read/write helpers used by copy_register and mask setup.
  - REGISTER_SLOW_EVENT_HANDLER (or equivalent) — used by register_transactions to bind handlers to slow event types.
  - FOREACH_BIT_64 — bit-iteration helper used by aggregator/index traversal.
  - init(...) — external init function for manager-level or platform-level initialization.

- Who calls into this cluster:
  - post_fw_update_init — post-firmware-update initialization entry point may register/init samplers (observed).
  - init — higher-level initialization sequences call sampler init routines (observed).
  - FOREACH_BIT_64 — used both as a helper and may be invoked as part of aggregator calculations (observed).
  - register_transactions (telem_samplers_manager.cpp:6) — registers sampler event handlers into the system (observed).
  - post_reset_init — reset-time initialization path that may reconfigure samplers (observed).

Notes and Implementation Considerations
- Addressing modes: both the data buffer and aggregator base may be specified as absolute addresses or relative offsets. The compute helpers normalize these to absolute addresses before doing memory/register copies.
- Mask trimming: when the number of enabled channels does not align to 64-bit mask boundaries, clear_exceeding_bits ensures hardware is not left with stale high-bit enables.
- Timers: sampler supports one-shot and periodic modes; timer re-arm and disarm behavior is centralized in the finalize/clear helpers and relies on external time utilities (sample_tsc/now/get_due_time_tsc/arm_delta_tsc).
- Extensibility: register_transactions centralizes event binding so adding additional samplers or alternate handler hooks for new hardware is localized to the transaction manager.

If you want, I can:
- Extract a sequence of exact register accesses and mask layouts used by sampler_update_indexes so you can verify hardware register mapping.
- Produce a state-machine diagram for sampler lifecycle (Idle → Requested → Index-Build → Waiting → Collecting → Finalize).