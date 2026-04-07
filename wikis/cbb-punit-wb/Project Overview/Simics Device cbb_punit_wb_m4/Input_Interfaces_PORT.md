# Input Interfaces

## Overview

This section describes the input interfaces of the device, referred to as **PORT nodes**, which enable communication with external devices or software via signals, messages, or structured interfaces. These interfaces are implemented in the DML language and encapsulate various contracts that the device complies with while interacting with the embedded hardware subsystems. Each input interface signals state changes, processes specific method calls, or tracks resource access/ownership. This documentation provides an exhaustive look into the supported interfaces, their behavior, and programming contracts for interfacing with them.

---

## Interface Summary Table

| **Port Name**          | **Implemented Interface**                                         | **Key Methods**                     |
|-------------------------|-------------------------------------------------------------------|--------------------------------------|
| `CPUPWRGD`             | *(none)*                                                        | `signal_raise()`, `signal_lower()`  |
| `DIE_ENABLE`           | `p_pin_in_base`                                                 | `on_input()`                        |
| `PLTRST`               | *(none)*                                                        | `signal_raise()`, `signal_lower()`  |
| `PM_SIDE_POK`          | *(none)*                                                        | *(no methods)*                      |
| `PM_TIE_CRRW_IFC`      | *(none)*                                                        | `data()`                            |
| `S0_PWR_OK`            | *(none)*                                                        | `signal_raise()`, `signal_lower()`  |
| `hwsync_ack`           | `p_pin_in_level`                                               | `on_input()`                        |
| `i_cbb_prochot`        | `signal_input`                                                 | `on_signal_raise()`, `on_signal_lower()`, `on_signal_change()` |
| `pkgc_qch`             | `t_qchannel_device`, `t_qchannel_logic`, `t_qchannel_port`     | `on_qreqn_change()`, `qchannel_connected()` |
| `punit_fw_download_req`| `p_pin_in_base`                                                | `on_input()`                        |
| `punit_ip_ready`       | *(none)*                                                        | `signal_raise()`, `signal_lower()`  |
| `ese_side_pok`         | `p_pin_in_base`                                                | `on_input()`                        |

---

## Per-Port Details

### PORT: `CPUPWRGD`
- **Purpose:**  
  Signals the readiness of the CPU power domain. Used during the device boot sequence to manage reset conditions.
- **Implemented Interface:**  
  *(none)* – Direct signal implementation.
- **Key Method Descriptions:**
  - `signal_raise()`:  
    - **Purpose:** Marks the CPU power-good signal as high.  
    - **Input:** None.  
    - **Side-effects:** Initiates boot-related methods (`cold_reset_exit`, assert/deassert signals).
    - **Output:** Logs power-good status change.  
    - **Error Handling:** Logs an error if the signal is already high.
    - **Sequence:**
      ```
      [CPU Ready Detected] → [Raise CPUPWRGD] → [Deassert PG and Reset Signals]
      ```
  - `signal_lower()`:  
    - **Purpose:** Marks the CPU power-good signal as low.  
    - **Sequence:** Reverse state changes initiated by `signal_raise()`.

---

### PORT: `DIE_ENABLE`
- **Purpose:**  
  Toggles the enablement of a particular subsystem representing the computing die.
- **Implemented Interface:**  
  Implements `p_pin_in_base`. Provides signal-level interactions to toggle status.
- **Key Method Descriptions:**
  - `on_input(bool raise)`:
    - **Input:** `raise` (boolean) – `true` to enable, `false` to disable.
    - **Side-effects:** Updates `cbb_enabled` status flag and logs the change.
    - **Purpose:** Dynamically enables or disables the subsystem.

---

### PORT: `PLTRST`
- **Purpose:**  
  Resets logic at the platform level, typically invoked during initialization or power cycle events.
- **Implemented Interface:**  
  *(none)* – Implements direct `signal_raise` and `signal_lower` methods.
- **Key Method Descriptions:**
  - `signal_raise()`:  
    - **Purpose:** Asserts the platform reset signal.  
    - **Side-effects:** Sets reset-related flags (`xxreset_deasserted`) and log messages.
    - **Sequence:** Clear global reset registers → Signal platform readiness → Log progress.

---

### PORT: `PM_SIDE_POK`
- **Purpose:**  
  Represents platform power-maintenance signals to assert power-ok status between host and embedded systems.  
- **Implemented Interface:** *(none)*  

---

### PORT: `i_cbb_prochot`
- **Purpose:**  
  Handles processor state throttling via hardware signals. Typically used for thermal management.
- **Implemented Interface:** `signal_input`
- **Key Method Descriptions:**
  - `on_signal_raise()`:  
    - **Input:** None. Signal is asserted by external control.  
    - **Effect:** Enables prochot status.
  - `on_signal_lower()`:  
    - **Effect:** Clears prochot state, communicating with status registers.
  - `on_signal_change()`:  
    - **Effect:** Logs state changes and triggers related handlers.

---

### PORT: `pkgc_qch`
- **Purpose:**  
  Implements Q-channel protocol interaction for low-latency power state transitions.  
- **Interface:** `t_qchannel_device`, `t_qchannel_logic`, `t_qchannel_port`
- **Key Methods:**
  - `on_qreqn_change(bool raise)`:  
    Adjusts Q-channel handshake signals.  

---

### PORT: `punit_fw_download_req`
- **Purpose:**  
  Enables firmware download requests for embedded subsystems.  
- **Interface:** `p_pin_in_base`
- **Method:**
  - `on_input(bool raise)`:  
    Triggers a firmware-related finite state machine.

---

### PORT: `punit_ip_ready`
- **Purpose:**  
  Signals availability of the PUnit processing logic.
- **Key Method Descriptions:**  
  - `signal_raise()` invokes event handlers such as `bootfsm`.

---

### PORT: `ese_side_pok`
- **Purpose:**  
  Informs platform-side power signals (Platform-maintenance acknowledgment system).  
- **Implemented Interface:** `p_pin_in_base`
- **Method:**  
  - `on_input(bool raise)`: Updates `SIDE_POK_STATUS` register based on the input.

---

## Software Usage Patterns

Input ports are often called from the device firmware, system-level drivers, or hardware peripherals.  

- **Event-driven mechanism:** Input methods such as `signal_raise()` or `on_input()` are called when certain events occur, such as a signal change.
- **Register updates:** Many ports directly update control or status registers (`scu_gpsb_cr`) to reflect current conditions when invoked. For example, `i_cbb_prochot` updates thermal throttle status.
- **Inter-component communication:** Hardware-side requests (`punit_fw_download_req`) or processor readiness flags (`ip_ready`) synchronize multiple subsystems.
- **Sequence management:** State machines like `bootfsm` use ports as triggers for specific activities.

For better integration:
1. Drivers should adhere to contract-based definitions (e.g., `p_pin_in_base` for input ports).
2. Overloading methods (e.g., `update_resource_own_req`) enables flexibility in handling resource-based priorities.
3. Sequence diagrams for processor-subsystem communication ensure deterministic behavior.