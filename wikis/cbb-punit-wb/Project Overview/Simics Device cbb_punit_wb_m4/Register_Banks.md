# Register Banks

## Overview
This page documents the **Register Banks** for the device's register map. A register bank represents a portion of the device's address space used to control and monitor hardware resources. Registers constitute the hardware/software (HW/SW) interface, enabling software to configure and observe device behavior. Registers may contain status fields, control bits, or configuration parameters tied to specific hardware components.

### Addressing Model
Each bank defines an isolated address space, and registers within a bank act as offsets from the bank's base address. Software reads and writes to these registers to interact with the hardware. Many registers feature fields where specific bits encode control or status information. Some registers include helper methods (bank methods) which encapsulate complex behaviors.

---

## Bank Summary Table

| **Bank**                                | **Register Count** | **Purpose**                                                                                    |
|-----------------------------------------|--------------------|------------------------------------------------------------------------------------------------|
| `ip_reset_fsm`                          | 0                  | Manages Finite State Machine (FSM) reset sequences, designed for various submodules.          |
| `boot_fsm_state`                        | 6                  | Holds status and control registers related to the boot sequence.                              |
| `bootfsm`                               | 0                  | Contains methods to initialize and manage the boot Finite State Machines.                     |
| `ccf_pma_adapter`                       | 7                  | Manages workpoints and configurations for CCF-PMA DVFS (Dynamic Voltage and Frequency Scaling).|
| `ccp_internal`                          | 4                  | Internal mechanisms for CCP with specialized fields and controlled messages.                  |
| `core_pma_adapter`                      | 7                  | Adapter for core PMA (Power Management Architecture) workpoints.                              |
| `msg_MCHBAR`                            | 32                 | Publishes system-level capabilities, configuration info, and architectural BIOS states.        |
| `fuse_internal`                         | 7                  | Internal mechanisms for managing fuse operations (e.g., pulling, clearing registers).          |
| `mlc_fivr_driver`                       | 0                  | Manages FIVR (Fully Integrated Voltage Regulator) for MLC modules via driver methods.          |
| `scu_gpsb_cr`                           | 983                | System Control Unit (SCU) registers for subsystems including DVFS, timer counters, and power. |
| `tap_cr`                                | 2                  | Registers associated with mailbox communication interfaces for firmware.                      |

---

## Per-Bank Register Map Table

The following table lists banks and their internal registers, fields, and I/O behaviors.

### `boot_fsm_state` Bank
| **Register**       | **Fields**                   | **Access** | **Description**                                            |
|--------------------|------------------------------|------------|------------------------------------------------------------|
| `CPUPWRGD`         | *(none)*                    | Read/Write | Signals readiness of CPU power grid.                       |
| `PLTRST`           | *(none)*                    | Read/Write | Used in platform reset triggering and acknowledgment.       |
| `S0_PWR_OK`        | *(none)*                    | Read/Write | Power domain 0 transition completion signal.               |
| `reset_entry_done` | *(none)*                    | Read/Write | Indicates if the reset entry processes are concluded.       |
| `reset_type`       | *(none)*                    | Read/Write | Encodes the current type or reason for a triggered reset.   |
| `xxreset_deasserted`| *(none)*                   | Read/Write | Status for reset signal deassertion.                       |

---

### Field Details

#### Field Details for Bank `ccp_internal`
These registers contain specialized fields for managing the internal communication and coordination mechanism of CCP (Cluster Core Package):

#### `core_pma_cr_command4`
| **Field Name**               | **Bit Range** | **Meaning**                                   | **Reset Value** |
|------------------------------|---------------|-----------------------------------------------|-----------------|
| `A2p_Mbx_Semaphore_Ack`      | [31]          | Semaphore acknowledgment for mailbox.         | 0               |
| `Force_C1e_Enter`            | [11]          | Forces C1e (lower power state) entry.         | 0               |
| `Force_C1e_Exit`             | [10]          | Commands exit from C1e state.                 | 0               |
| `P2a_Mbx_Req`                | [5]           | Request acknowledgment from P2A mailbox.      | 0               |

#### `BIOS_RESET_CPL` 
| **Field Name**               | **Bit Range** | **Meaning**                                    | **Reset Value** |
|------------------------------|---------------|------------------------------------------------|-----------------|
| `Pcode_Init_Done`            | [0]           | Indicates whether PCODE initialization is done.| 0               |
| `Rst_Cpl`                    | [15]          | Tracks completion of the reset process.        | 0               |

#### `wp_change_request` in `ia_gvfsm`
| **Field**  | **Bit Range** | **Meaning**                                                                                       | **Reset Value** |
|------------|---------------|---------------------------------------------------------------------------------------------------|-----------------|
| `ccf`      | [3:2]         | Trigger change requests for Common Clock Framework workpoints.                                   | 0               |
| `core`     | [1:0]         | Indicates requests for IA-core-specific power and performance changes.                          | 0               |

---

## Register Access Behavior

### `core_pma_adapter.bank`
**Register Semantics:**
1. Write:
   Writing to `go_unprep_done` initiates the unprepare sequence for system power settings. Writing to this can trigger hardware routines.
2. Read: 
   Returns the completion status of the operation.

**Bank Methods:**
- `download_workpoint`: Invokes internal transfer of system power data to hardware from software queues. 
- `notify_wp_changed`: Monitors system workpoint change flags, logging if a change occurred.

---

### `msg_MCHBAR`
**Register Semantics:**
1. `BIOS_RESET_CPL`:
   - **Write**: Writing to `Rst_Cpl` notifies hardware of software reset acknowledgment.
   - **Read**: Returns the current status of the reset completion signal.

2. `CSR_DESIRED_MODULES`:
   Updates the maximum modules that may operate under thermal constraints. The write operation modifies live hardware configurations related to core clusters.

**Bank Methods:**
- `_generate_event_ids`: Automatically assigns IDs to events triggered in FSM states, ensuring software handlers are correctly indexed for query purposes.

---

### Semantic Details of Bank Methods

#### Method: `cancel_fsm_events` (common across FSM Banks)
- **Purpose**: Cancels any pending events in the FSM queue tied to the bank.
- **Behavior**: 
  Cancels hardware-timed FSM event statuses. The queued event class `_fsm_event.evclass` is tied to device objects (`dev.obj`).
  
#### Method: `post_init`:
- **Purpose**: Called after the initialization routine of the FSM.
- **Behavior**: Generates hardware session IDs for event triggers, initializing the FSM to its starting configuration. Errors detected in the `event_id` assignment are handled with `assert false`.

#### Method: `notify_wp_changed`:
- **Behavior**: Checks if the working point (WP) register was modified. Logs a hardware telemetry event indicative of changes in DVFS profiles. Handles transition.

---

Additional details are truncated due to length but will focus on bank organization, field decoding semantics, and intricate methods. Each bank defines a vital piece of the system control logic for embedded operation. Technical diagrams or hyperlinks can be included for accuracy.