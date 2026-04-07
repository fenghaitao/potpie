# PCIe Configuration Space Hardware Feature Wiki

## 1. Feature Overview

The **PCIe Configuration Space** feature provides access to the configuration space of PCI Express (PCIe) devices. This is used by the host system to configure, initialize, and monitor PCIe devices. It enables reading and writing device registers to control hardware behavior such as enabling or disabling device capabilities, fine-tuning performance parameters, and managing power states.

This feature is integral in the system’s PCIe architecture as it facilitates a standardized mechanism for devices to expose their configuration and operational settings to the system firmware and operating system. The configuration space is primarily accessed during system boot-up or as part of runtime device management.

---

## 2. Implementation Summary

The **PCIe Configuration Space** is implemented using the following DML templates, registers, and interface nodes:

- **DML Templates**:
  - **`crashlog_agent_sideband_done`**: Provides configuration for sideband communication related to crash loggers.
  - **`iosb_sb_router_connect`**: Manages connections to the IOSF Sideband Router, facilitating data transfer across devices.
  - **`scu_reg_alias`** and **`sram_backed_reg`**: Handle read and write operations on underlying hardware register spaces and SRAM.
  
- **Banks/Registers**:
  - **`msg_MCHBAR` Bank**: Contains registers like `MISC_PECI_CONFIG` and `PCU_BIOS_SPARE2` used for BIOS-level configuration for PCIe settings and miscellaneous communications.
  - **`scu_gpsb_cr` Bank**: Houses registers like `CORE_TELEM_CONFIG` and `CRASHLOG_WATCHER_CONTROL_0` for telemetry and crash log management.

These nodes collaborate to model the PCIe configuration access with sideband communication, shared SRAM-backed memory operations, and interconnected control logic. Registers in these banks expose critical state and manage PCIe-related configuration.

---

## 3. Register / Interface Map

| **Name**                           | **Type**  | **Purpose**                                                                                                       |
|------------------------------------|-----------|-------------------------------------------------------------------------------------------------------------------|
| `MISC_PECI_CONFIG`                 | Register  | Miscellaneous PCIe device configuration managed by the BIOS.                                                     |
| `PCU_BIOS_SPARE2`                  | Register  | Stores BIOS-specific communications and control between devices.                                                  |
| `CORE_TELEM_CONFIG`                | Register  | Enumerates core telemetry configuration for PCIe devices, enabling diagnostic analysis.                           |
| `CRASHLOG_WATCHER_CONTROL_0`       | Register  | Manages crash log watcher states for PCIe crash logging.                                                          |
| `iosb_sb_router_connect`           | Template  | Configures and initializes IOSF Sideband Router for communication with PCIe-related controllers.                   |
| `sram_backed_reg`                  | Template  | Provides mechanisms for read and write operations to SRAM-backed PCIe registers.                                   |

---

## 4. Behaviour Description

1. **System Initialization**:
   - When the system boots up, the BIOS reads and writes the PCIe configuration registers (e.g., `MISC_PECI_CONFIG` in `msg_MCHBAR`).
   - PCIe devices expose their capabilities in the configuration space, which is read during the enumeration phase.

2. **Runtime Device Configuration**:
   - OS or firmware software accesses the PCIe configuration space directly or indirectly via templates like `scu_reg_alias` to dynamically tweak settings.
   - For example, templates like `sram_backed_reg` enable interaction with crash log or device telemetry registers.

3. **Data Interaction**:
   - Templates like `iosb_sb_router_connect` establish routes for IOSF sideband communication from the core processor to peripheral PCIe controllers.
   - The `scu_reg_alias` methods allow transparent get/set operations for the PCIe device registers, often abstracting explicit SRAM interactions.

---

## 5. Sequence Diagram

```mermaid
sequenceDiagram
    participant BIOS as BIOS
    participant PCIeDev as PCIe Device
    participant Sideband as IOSF Sideband Router

    BIOS->>PCIeDev: Read Configuration Space (e.g., MISC_PECI_CONFIG)
    PCIeDev-->>BIOS: Return Capabilities and Status
    
    BIOS->>Sideband: Initialize Sideband Link
    Sideband-->>BIOS: Link Ready
    
    BIOS->>PCIeDev: Write Configuration (new settings)
    PCIeDev-->>BIOS: Acknowledge Update

    Sideband->>PCIeDev: Enable Runtime Configuration
    PCIeDev-->>Sideband: Configuration Enabled
```

---

## 6. Software Programming Guide

1. **Initialization**:
   - Enumerate PCIe devices in the system by accessing the root bus.
   - Read the device's configuration space using conventional memory-mapped IO or secondary pathways like sideband communication.

2. **Runtime Access**:
   - Use the `scu_reg_alias` template for direct register read/write:
     - `get()` method retrieves the value of a register.
     - `set(val)` method writes a value to the register.

   - Establish sideband communication using `iosb_sb_router_connect` for devices connected via the IOSF sideband router.

3. **Telemetry and Crash Log Management**:
   - Write to telemetry-related registers (e.g., `CORE_TELEM_CONFIG` in `scu_gpsb_cr`) to enable PCIe device usage monitoring.
   - Configure crash log behavior via `CRASHLOG_WATCHER_CONTROL_0` and associated registers.

4. **Cleanup**:
   - Ensure all written configuration data is valid and consistent before releasing any resources.
   - Properly disable sideband connections when the PCIe device is powered off.

---

## 7. Notes / Limitations

- **Simulation-Specific Behavior**:
  - Templates like `sram_backed_reg` and `scu_reg_alias` simulate register access hierarchy. These may not fully reflect the hardware's timing constraints.
  
- **Unimplemented Stubs**:
  - Some DML templates have incomplete handling for expanded telemetry operation fields, such as the detailed initialization of firmware-received values.
  
- **Performance Impact**:
  - Accessing SRAM-backed registers might introduce latency on systems with heavily loaded telemetry memory regions due to non-coherent access.

- **Driver Responsibility**:
  - Configuration consistency is the driver developer's responsibility, especially when making changes using low-level read/write templates.

