# Output Interfaces (Connects)

## Overview

CONNECT nodes represent the outbound connections from this device to external devices or buses. They define the device's dependencies on the external world, including processors, memory buses, reset signals, and other hardware components. Through these interfaces, the device communicates, sends signals, and interacts with other subsystems in the overall architecture. Each `CONNECT` node specifies the type of connection and the interaction method it facilitates, forming the backbone of the device's external communication.

This documentation provides:
1. A summary table of all `CONNECT` nodes.
2. Detailed specifications for each `CONNECT`.
3. A visual representation of system connectivity using a flowchart.

---

## Connection Summary Table

| **Connect Name**           | **Target Interface**                                    | **Purpose**                                                                              |
|----------------------------|--------------------------------------------------------|-----------------------------------------------------------------------------------------|
| `DISABLE`                  | `(none)`                                               | Disables the Xtensa Microcontroller Unit (uC).                                         |
| `pm_side_rst_b`            | `signal`                                               | Reset signal for subsystem components.                                                 |
| `restore`                  | `signal`                                               | Restore signal for reset state.                                                        |
| `side_rst_b`               | `signal`                                               | Another reset signal for system-side components.                                       |
| `vcc_inf_pwrgood`          | `c_pin_out`, `c_pin_out_base`, `c_pin_out_hap`         | Power-good signal verification.                                                        |
| `tsc_sync`                 | `tsc_download`                                         | Synchronizes time-stamp clock logic.                                                   |
| `cpu`                      | `processor_info_v2`, `stall`                           | Connects the processor system for input/output ports.                                  |
| `agent_done`               | `signal`                                               | Signals when crash log agent processing is complete.                                   |
| `crashlog_telem_ram`       | `ram`                                                  | Interfaces with crash log and telemetry SRAM.                                          |
| `fuse2rb_router`           | Multiple iOSB and signaling interfaces                 | Manages communication with fuse-sideband routers.                                      |
| `irq_dev`                  | `signal`                                               | Hooks up interrupts to the CPU.                                                        |
| `phys_mem`                 | `memory_space`                                         | Provides access to physical memory for write operations.                               |
| `ram`                      | `ram`                                                  | Connects to IRAM and DRAM banks; facilitates memory interaction.                       |
| `sb_router`                | Multiple iOSB and signaling interfaces                 | Handles communication with sideband routers.                                           |
| `ucie_infra_rst_b`         | `signal_conn`                                          | Acts as a signal connection for unified computing infrastructure element resets.       |

---

## Per-Connect Details

### CONNECT `DISABLE`
- **Purpose**: Used to disable the Xtensa Microcontroller Unit (uC). 
- **Target System**: *(none found)*
- **Methods**:
  - **`raise`**: Raises the signal, possibly disabling the uC.
  - **`clear`**: Clears the signal, potentially re-enabling functionality.

---

### CONNECT `pm_side_rst_b`
- **Purpose**: Serves as a reset signal for subsystem components. 
- **Target System**: *(none found)*
- **Methods**: None defined.

---

### CONNECT `restore`
- **Purpose**: Provides a signal to restore reset states.
- **Target System**: *(none found)*
- **Methods**: None defined.

---

### CONNECT `side_rst_b`
- **Purpose**: Acts as another reset signal for side components of the system.
- **Target System**: *(none found)*
- **Methods**: None defined.

---

### CONNECT `vcc_inf_pwrgood`
- **Purpose**: Ensures power-good verification for connected interfaces.
- **Target System**: Interfaces include `c_pin_out`, `c_pin_out_base`, `c_pin_out_hap`.
- **Methods**: None defined.

---

### CONNECT `tsc_sync`
- **Purpose**: Synchronizes time-stamp clock processes.
- **Target System**: Includes the `tsc_download` interface.
- **Methods**: None defined.

---

### CONNECT `cpu`
- **Purpose**: Connects the Xtensa processor's input/output ports and allows processor control.
- **Target System**: Processor or microcontroller subsystems.
- **Methods**: None defined.

---

### CONNECT `agent_done`
- **Purpose**: Signals when the crash log handling process is completed.
- **Target System**: *(none found)*.
- **Methods**: None defined.

---

### CONNECT `crashlog_telem_ram`
- **Purpose**: Enables communication with the crash log and telemetry SRAM.
- **Target System**: Connected to SRAM memory.
- **Methods**: None defined.

---

### CONNECT `fuse2rb_router`
- **Purpose**: Supports routing messages to the fuse-router interface.
- **Target System**: Multiple interfaces, including `iosb_sb_router_connect`.
- **Methods**: None defined.

---

### CONNECT `irq_dev`
- **Purpose**: Links interrupt signals to the CPU.
- **Target System**: CPU or processor.
- **Methods**: None defined.

---

### CONNECT `phys_mem`
- **Purpose**: Offers access to physical memory for writing operations.
- **Target System**: *(none found)*.
- **Methods**: 
  - **`write`**: Writes data to a physical memory address.

---

### CONNECT `ram`
- **Purpose**: Establishes access to both IRAM and DRAM banks for regular memory operations.
- **Target System**: Memory banks for code/data storage.
- **Methods**: None defined.

---

### CONNECT `sb_router`
- **Purpose**: Facilitates communication via sideband routers.
- **Target System**: Sideband components using multiple iOSB and routing functionalities.
- **Methods**:
  - **`make_eh_sairs`**: Constructs SAI register configuration values.

---

### CONNECT `ucie_infra_rst_b`
- **Purpose**: Implements active-low reset signaling for the unified computing infrastructure system.
- **Target System**: Uses `signal_conn` interface.
- **Methods**: None defined.

---

## System Connectivity Diagram

```mermaid
flowchart TD
    Device[cbb_punit_wb_m4] --> DISABLE
    Device --> pm_side_rst_b
    Device --> restore
    Device --> side_rst_b
    Device --> vcc_inf_pwrgood
    Device --> tsc_sync
    Device --> cpu
    Device --> agent_done
    Device --> crashlog_telem_ram
    Device --> irq_dev
    Device --> phys_mem
    Device --> ram
    Device --> sb_router
    Device --> fuse2rb_router
    Device --> ucie_infra_rst_b
```
