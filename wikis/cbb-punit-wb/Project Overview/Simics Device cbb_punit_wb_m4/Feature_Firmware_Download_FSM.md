# Firmware Download FSM - Hardware Feature Wiki Page

## 1. Feature Overview

The **Firmware Download FSM (Finite State Machine)** enables firmware loading and management within the hardware through a defined sequence of states and events. By leveraging the FSM pattern, this feature ensures organized firmware download initiation, tracking, and finalization across the system. It is instrumental for ensuring coordinated firmware updates and synchronization between various system components, such as the PUnit and uncore firmware modules.

This feature plays a vital role in systems requiring robust update mechanisms, ensuring flexible and reliable firmware updates without corrupting the system state or interrupting critical real-time operations.

---

## 2. Implementation Summary

The **Firmware Download FSM** feature is primarily implemented through the following DML templates, banks, and ports:

### Key DML Nodes:
1. **ia_dvfs_adapter**:
   - Represents the FSM managing firmware download events like initiation and tracking completion.
   - Exposes registers (`wp_download_done`, etc.) to signal state transitions.

2. **ia_dvfs_driver**:
   - Acts as the driver/interface layer for triggering firmware download events (`wp_download_trigger`) and handling acknowledgments.

3. **tsc_ctl_reg**:
   - Contains fields and methods that manage firmware download triggers, specifically leveraging timestamps (`Tsc_Dnld_Trigger`) for synchronous interactions.

4. **Banks**:
   - Various hardware banks expose relevant firmware registers:
     - **ccf_pma_adapter, core_pma_adapter**, etc.: Signal the `wp_download_done` status.
     - **scu_gpsb_cr**: Contains registers that track firmware download readiness and update control.
     - **ia_gvfsm**: Tracks download completion states.

5. **Ports**:
   - **punit_fw_download_req**: Provides an input port for the firmware download request. Implements an `on_input` method to trigger FSM events.

These elements collaborate to ensure that firmware downloads occur in sequential and atomic operations, prevent overlaps, and confirm all preconditions are met before finalizing the process.

---

## 3. Register / Interface Map

| **Name**                      | **Type**              | **Purpose**                                                                 |
|-------------------------------|-----------------------|-----------------------------------------------------------------------------|
| `wp_download_done`            | Register             | Signals firmware download completion for various adapters (`core_pma`, etc.).|
| `ACP_FW_DOWNLOAD_READY_STATUS`| Register             | Indicates ACP firmware download readiness.                                  |
| `DOWNLOAD_FW_MASK`            | Register             | Specifies which firmware to download from the ESE source.                  |
| `FUSE_DOWNLOAD_STATUS`        | Register             | Tracks the status of fuse-related firmware pull/download.                  |
| `FW_DL_SURV`                  | Register             | Manages the FW download survivability control.                             |
| `TSC_Dnld_Trigger`            | Field                | Triggers firmware downloads using timestamp synchronization.               |
| `punit_fw_download_req`       | Port (p_pin_in_base) | Accepts firmware download requests, initiating the FSM process.            |
| `fw_dl_init`                  | FSM Event            | FSM event to initialize the firmware download process.                     |

---

## 4. Behaviour Description

### Firmware Download FSM Operation:
1. **Trigger Initiation**:
   - A firmware download starts upon receiving a signal at the `punit_fw_download_req` port.
   - The port's `on_input` method triggers the `fw_dl_init` event in `fw_dl_fsm`.

2. **Event Handling**:
   - The FSM progresses through sequential events (`wp_download_trigger`, `inc_phase_trigger`, etc.) defined in the `ia_dvfs_driver` template.

3. **State Transitions**:
   - States like `idle`, `wp_download_ack`, and device-specific download registers ensure atomic operations per step:
     - `wp_download_trigger` initiates the FSM.
     - Acknowledgment states validate completion before allowing further progress.

4. **Completion**:
   - The download process finalizes once the `wp_download_done` register signals success, as captured in various adapters (e.g., `ccf_pma_adapter`).

5. **Readiness Management**:
   - The `ACP_FW_DOWNLOAD_READY_STATUS` ensures that readiness preconditions are verified before starting the download to avoid conflicts.

---

## 5. Sequence Diagram

```mermaid
sequenceDiagram
    participant PUnit as PUnit FW Request
    participant FSM as Firmware FSM
    participant Adapter as IA DVFS Adapter
    participant Driver as IA DVFS Driver
    participant Register as wp_download_done Register

    PUnit->>+FSM: Trigger fw_dl_fsm (fw_dl_init)
    FSM->>+Driver: Raise wp_download_trigger
    Driver->>+FSM: Acknowledge wp_download_trigger
    FSM->>+Adapter: Initiate wp_download_done write
    Adapter->>+Register: Signal wp_download_done complete
    Register->>-FSM: Confirm wp_download_done transition
    FSM->>-PUnit: Firmware download completed
```

---

## 6. Software Programming Guide

### Initialization:
1. Configure the `punit_fw_download_req` port to accept firmware download requests.
2. Ensure all preconditions for the download (e.g., readiness and fuse status) are met.

### Runtime:
1. Trigger the firmware download process by signaling the `punit_fw_download_req` port.
2. Monitor the state of the `wp_download_done` register across relevant adapters (`core_pma_adapter`, `ccf_pma_adapter`, etc.).
3. Use `ia_dvfs_driver` event groups (e.g., `wp_download_ack`) to ensure each phase is completed before progressing.

### Cleanup:
- Reset the FSM to the `idle` state to prepare for the next firmware download process.

---

## 7. Notes / Limitations

- Certain registers like `FW_DL_SURV` and `FW_RUNTIME_UPDATE` are designed but may remain unused by some pcode implementations.
- Firmware downloads are dependent on accurate timestamp synchronization via `TSC_Dnld_Trigger`. Deviations in uncore behavior must be accounted for during debugging.
- FSM interactions are strictly event-driven; improper event sequencing can result in undefined states.
- Simulation environments may lack robust support for physical layer interactions (e.g., ACP signaling via `DOWNLOAD_FW_MASK`).

