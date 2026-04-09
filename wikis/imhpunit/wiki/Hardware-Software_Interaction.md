# Hardware-Software Interaction Workflows

## Overview

This documentation provides a detailed view of the hardware-software interaction for the device, focusing on software interaction with device registers and their side effects. Firmware and driver developers primarily interact with this device through **Memory-Mapped I/O (MMIO)**, **port I/O**, and **internal signaling mechanisms**. 

### Interaction Model

1. **MMIO Registers**: Software can read/write directly to device registers via mapped memory. Reads may trigger internal state updates, while writes can trigger hardware operations or signals.
2. **Ports**: The device exposes several "port-like" interfaces for interaction with external hardware components or firmware. These ports involve callback-based interactions (e.g., signaling or data transfer).
3. **Interrupts/Events**: Predominantly used for notifying software of state changes or asynchronous hardware events. Interrupt handling requires careful state management to process only intended events.
4. **Initialization**: Most registers are configured during system startup, some requiring direct values, others tied to their default synthesized state. Initialization ensures the device is ready for operational control.

---

## Register Side-Effect Catalogue

### IO_CORE_A2P_REQUEST_AGGREGATOR
- **Trigger:** SW READS `Core_Mask` field (indexed per bit via `get_bit` method)
- **Side Effect:** Internally, `PMA_VIRTUAL_SIG[idx].A2p.val` is retrieved.
- **Observable:** The software sees a 1-bit value corresponding to whether an A2P request was received for a core.

### IO_CORE_ACODE_READY
- **Trigger:** SW READS `Core_Acode_Ready_Vec` field (via `get_bit`).
- **Side Effect:** The method accesses the virtual signal `PMA_VIRTUAL_SIG[idx].Acode_Ready.val`.
- **Observable:** Software observes the readiness of hardware A-code through the bit vector.

---

### IO_FASTPATH_GLOBAL
- **Trigger:** SW READS the register (`read_register` callback).
- **Side Effect:** Resets multiple Fast Path indicators (like `Ubp_Dfx_ReqX`, `Bulk_Cr_Fsm_Done`) to 0, maintaining invariant conditions.
- **Observable:** Returns readable bits indicating which fast path conditions are active in this clock boundary.

- **Diagram**:
sequenceDiagram
    participant SW as Software
    participant Device as Device
    SW->>Device: Read IO_FASTPATH_GLOBAL
    Device->>Device: Automatically clear triggered indicators
    Device-->>SW: Register Value with bits cleared

### IO_CRASHLOG_DISC_0_LOW
- **Trigger:** SW WRITES `Crash_Log_Cleared` (field: `write_action` callback).
- **Side Effect:** Sets `Crash_Log_Complete.val` to `0`.
- **Observable:** The software observes the field being cleared, indicating that the crashlog dump is reset and ready for new data.

---

### IO_HPM_CREDIT_REQ
- **Trigger:** SW WRITES `Req` field (`write_action` and `write_action_post`).
- **Side Effect:** On each bit transition from 0 to 1, calls the `process_agent_credit_req` method for the respective agent.
- **Observable:** Hardware maintains state for each request, which can be monitored via corresponding status registers.

---

## PORT Interface Interactions

### ERI_RD

- **Description:** Accesses a register or memory target for external components.
- **Callback:** `data` method retrieves requested fields.
    - Reads the register at the specified address range.
    - Software receives the requested data.

### PM_WAITI_RECIPIENT

- **Description:** Manages power state transitions by signaling sleep modes.
- **Callback:**
    - `signal_raise`: Transition to idle/sleep mode.
    - `signal_lower`: Exit idle mode.

### TAP_MAILBOX_INTERFACE

- **Description:** Firmware sends requests via a mailbox structure for coordination.
- **Callback:** 
    - On `RUN_BUSY` write, invokes hardware-level commands to handle requests stored in the `COMMAND` field.

---

## Interrupt / Event Workflows

### Interrupt Handling

1. **Conditions**:
    - Examples include hardware fault indications, task completions, or state changes (e.g., `Crash_Log_Done` raised after a crashlog dump).
    - Triggered by field changes or callbacks like `write_action_post`.

2. **Contract**:
    - The software should:
      1. Acknowledge the interrupt source via a register field (`write-1-to-clear` semantics).
      2. Poll any implicated status registers or Fast Path mechanisms for root cause logging.
      3. Re-enable the interrupt if needed.

---

## Initialization Sequence

| Step | Register                             | Value            | Purpose                                  |
|------|--------------------------------------|------------------|------------------------------------------|
| 1    | `IO_GLOBAL_RESET`                   | Set `Safe_Mode`  | Bring the device into a known-safe state.|
| 2    | `IO_DISPATCHER_INIT`                | `Force_Tv_Cv_Copy` if needed | Synchronize data vectors for sequencers. |
| 3    | `IO_CLASSIFIER_TELE_CONFIG_HW_ONLY` | Initialize fields | Enable telemetry-blocked configuration.  |
| 4    | `IO_FIRMWARE_MCA_COMMAND`           | Program MCA trigger | Assign triggers needed on startup.      |
| N    | `IO_GLOBAL_PCH_CTRL` & others       | Values TBD       | Ready the Fast Path/Telemetry features.  |

---

## Common Programming Model

1. **Initialize**: Write initial configuration to key registers (see above table).
2. **Configure**: Set up telemetry, performance requests, or other operational constraints.
3. **Enable**: Activate Fast Path registers or task handlers as workload begins.
4. **Operate**: Poll registers for state updates; handle asynchronous interrupt conditions.
5. **Handle Interrupts**: Respond to hardware-generated interrupts via defined workflows (e.g., crashlog.
6. **Shutdown**: Clear any temporary configurations; reset Fast Path indicators.

---

## Pitfalls and Side-Effect Notes

- **Write-1-to-Clear (W1C):** Certain fields require explicitly writing `1` to clear their state. Failing this may leave the device in an indeterminate condition.
- **Ordering Constraints:** Some registers depend on sequential writes (e.g., `Dispatch_Init` before enabling sequencers).
- **Sticky Bits:** Registers such as `IO_CRASHLOG_DISC_0_LOW` may retain values across resets unless explicitly cleared.
- **Fast Path Semantics:** Certain registers (`IO_FASTPATH_GLOBAL`) may exhibit spurious activations that don't guarantee event delivery.