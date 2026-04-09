# PCIe Configuration Space - Hardware Feature Wiki Page

## Feature Overview
The *PCIe Configuration Space* provides a configuration interface for PCIe devices. This hardware feature enables enumeration, initialization, and management of PCIe devices by exposing configuration registers to software. These registers allow software to configure system-level features such as power management, interrupt settings, and device-specific configurations. The PCIe Configuration Space is critical to achieving reliable PCIe functionality in hardware platforms, ensuring compatibility across a wide range of devices.

## Implementation Summary
The **PCIe Configuration Space** is implemented through a collection of registers distributed across different hardware banks. These registers expose fields for configuring various subsystems, including power management, memory access, and performance optimization.

### Core Components:
1. **Banks and Registers:**
   - Key registers, such as `IO_PCODE_CONFIG` and `IO_MICROCONTROLLER_CONFIGURATION`, provide control over system-level configurations.
   - The `imh2_punit_fmod_m4.io_regs` bank offers active register access for `IO_MICROCONTROLLER_CONFIGURATION`.
2. **DML Nodes:**
   - Significant DML methods, such as `soft_reset_action` and `write_action`, interact with state machines and signals to manage hardware states during runtime.
3. **Memory Address Mapping:**
   - Registers are mapped within specific address ranges in the `io_regs` and `sb_mem_*` banks. For instance, `IO_MICROCONTROLLER_CONFIGURATION` is located at `0x3b67c`.
4. **Event and Signal Interaction:**
   - Signals, such as `vector_sel.signal`, are used to propagate changes to connected components dynamically.

## Register / Interface Map
| Name                              | Type    | Purpose                                                                 |
|-----------------------------------|---------|-------------------------------------------------------------------------|
| `IO_MICROCONTROLLER_CONFIGURATION` | Register | Provides microcontroller-specific configuration.                        |
| `IO_PCODE_CONFIG`                 | Register | Contains PCode-specific configuration data.                            |
| `IO_PCU_BIOS_SPARE2_CFG`          | Register | Handles miscellaneous BIOS configuration bits.                         |
| `ADR_CONFIG`                      | Register | Manages hardware behavior for ADR (Asynchronous DRAM Refresh).         |
| `DISPATCHER_CONFIG`               | Register | Controls dispatcher configuration, influenced by fuses.                |
| `DFX_TSC_SHADOW_COUNTER`          | Register | Continuously samples the TSC for debug/test purposes.                  |

## Behaviour Description
The PCIe Configuration Space operates as follows:
1. **System Boot-up:**
   - During the boot process, the host system accesses the PCIe configuration space to enumerate PCIe devices.
   - The BIOS or firmware writes to initialization registers such as `IO_MICROCONTROLLER_CONFIGURATION`.
2. **Configuration Programming:**
   - Registers like `IO_PCODE_CONFIG` are programmed with settings for power management or interrupt handling. Invalid configurations may generate log messages (`vector_sel` logging in some cases).
3. **Runtime Adjustments:**
   - During runtime, `write_action` methods handle register updates. For example, when a software write occurs, relevant signals are adjusted based on the methods implemented in the DML nodes.
4. **Reset or Interrupt:**
   - The `soft_reset_action` method handles specific cases where a software reset is triggered, ensuring hardware defaults are restored and signals are lowered or raised accordingly.

## Sequence Diagram
```mermaid
sequenceDiagram
    autonumber
    participant BIOS as BIOS/Firmware
    participant PCIe as PCIe Configuration Space
    participant Reg as Registers (e.g., IO_MICROCONTROLLER_CONFIGURATION)

    BIOS->>PCIe: Read Device Enumeration Data
    PCIe->>BIOS: Enumerated Data Response
    BIOS->>Reg: Write Initialization Configuration
    Reg->>PCIe: Update Signals (e.g., vector_sel.signal_raise)
    PCIe->>BIOS: Acknowledge Configuration
    Note over BIOS,PCIe: System Ready for PCIe Communication
```

## Software Programming Guide
1. **Initialization:**
   - Detect all PCIe devices by scanning the configuration space.
   - Program the required initialization registers, including `IO_MICROCONTROLLER_CONFIGURATION` and `IO_PCODE_CONFIG`, with desired values.
2. **Runtime Management:**
   - For device-specific features, dynamically update configuration registers via write operations. Use `soft_reset_action` if a configuration reset is required.
   - Monitor critical configuration changes and ensure that dependent signals (like `vector_sel`) are properly set up in the DML environment.
3. **System Shutdown:**
   - Clear or disable configuration features by zeroing registers, such as `ADR_CONFIG`, before system power-down or reset.

## Notes / Limitations
- **Simulation-Specific Behavior:**
  - Under simulated environments, some registers, such as `IO_MICROCONTROLLER_CONFIGURATION`, may lack complete functionality.
  - DML logging (e.g., "vector_sel not connected") may only occur in a simulation environment as an indication of missing connections.
- **Unimplemented Stubs:**
  - Certain registers or fields may not be fully operational in early firmware versions, requiring overrides or default values.
- **Hardware-Specific Constraints:**
  - Hardware behavior for handling invalid PCIe transactions is not fully implemented in registers like `DISPATCHER_CONFIG`.