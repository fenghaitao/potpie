# `cbb_punit_wb_m4` Device Model

## **Introduction**

The `cbb_punit_wb_m4` Simics Device Model represents a critical hardware component for modeling the functional behavior and interactions of the P-Unit Write-Back Manager (codenamed `M4`) in a Compute Baseboard (CBB) platform. This device facilitates power management, communication between subsystems, and firmware functionalities essential to the system’s operation. It embodies complex state machines, control signal management, register banks, and a variety of hardware protocols, making it a core component in simulated environments for power delivery and control scenarios.

---

## **System Architecture Diagram**

```mermaid
flowchart TD

DEVICE["`cbb_punit_wb_m4`"] 

subgraph REGISTER_BANKS
  RB1["ip_reset_fsm"]
  RB2["boot_fsm_state"]
  RB3["ccf_pma_adapter"]
  RB4["core_pma_adapter"]
  RB5["d2d_adapter"]
  RB6["msg_MCHBAR"]
end

subgraph INTERFACES
  I1["PORT: CPUPWRGD"]
  I2["PORT: DIE_ENABLE"]
  I3["CONNECT: pm_side_rst_b"]
  I4["CONNECT: side_rst_b"]
  I5["CONNECT: vcc_inf_pwrgood"]
end

subgraph EVENTS
  E1["_fsm_event"]
  E2["reset_entry_timer"]
end

subgraph EXTENDED_TEMPLATES
  T1["crashlog_agent"]
  T2["iosf_sb_device"]
  T3["fuse_puller"]
  T4["providing_cdb_legacy_reset"]
end

DEVICE --> RB1
DEVICE --> RB2
DEVICE --> RB3
DEVICE --> RB4
DEVICE --> RB5
DEVICE --> RB6

DEVICE --> I1
DEVICE --> I2
DEVICE --> I3
DEVICE --> I4
DEVICE --> I5

DEVICE --> E1
DEVICE --> E2

DEVICE --> T1
DEVICE --> T2
DEVICE --> T3
DEVICE --> T4
```

---

## **Register Banks**

These register banks implement key control mechanisms and state transitions for the device. Each bank serves a dedicated functional purpose:

1. **ip_reset_fsm**: Implements reset finite state machine logic to handle IP-level resets. *Sources: [punit-wb-reset-fsm-template.dml:189]()*
2. **boot_fsm_state**: Manages the boot finite state machine state for initializing subsystems. *Sources: [punit-wb-bootfsm.dml:315]()*
3. **ccf_pma_adapter**: Coordinates power management adapter functionality for core power controls. *Sources: [punit-wb-gvfsm.dml:554]()*
4. **core_pma_adapter**: Enables power adapter functionalities specific to core system power domains. *Sources: [punit-wb-gvfsm.dml:393]()*
5. **d2d_adapter**: Facilitates die-to-die communication at the protocol's low level. *Sources: [punit-wb-gvfsm.dml:650]()*
6. **msg_MCHBAR**: Houses memory-mapped control registers used across interconnect configurations. *Sources: [dmr_cbb_b0_punit_m4_cr_regs.dml:34163]()*

---

## **Interfaces**

### **Input Interfaces (PORTS)**

1. **CPUPWRGD**: General purpose power-good indication port. *Sources: [punit-wb-bootfsm.dml:182]()*
2. **DIE_ENABLE**: Implements `p_pin_in_base`, enabling die-specific interactions. *Sources: [punit-wb-bootfsm.dml:264]()*
3. **PLTRST**: Initiates platform resets during initialization. *Sources: [punit-wb-bootfsm.dml:228]()*

...and many more as listed in the device specification.

### **Output Interfaces (CONNECTS)**

1. **pm_side_rst_b**: A power-management-side reset signal implementing `signal_conn`. *Sources: [punit-wb-sideband.dml:73]()*
2. **side_rst_b**: A broader system-side reset signal for subsystem resets. *Sources: [punit-wb.dml:180]()*
3. **vcc_inf_pwrgood**: Interfaces with `c_pin_out_base` for power-good status. *Sources: [punit-wb-reset-fsm.dml:14]()*

---

## **Implemented Features**

- Support for **P-Unit reset state machines** via templates like `providing_cdb_legacy_reset`.
- **Firmware download orchestration** (`fw_dl_fsm`) to facilitate subsystem firmware updates.
- **Power domain management** with key finite state machines for core power adapters (`ccf_pma_adapter`, `core_pma_adapter`).
- **Die-to-die communication** management (e.g., `d2d_adapter` bank) using low-level signaling techniques.
- **Crash and telemetry monitoring**, with the `crashlog_agent` providing robust diagnostics.
- **Multi-channel communication** integrating both primary and secondary communication interfaces, such as `gpsb` and `pmsb` ports.

---

## **Component Overview Table**

| **Component**                | **Type**       | **Description**                                                      |
|-------------------------------|----------------|----------------------------------------------------------------------|
| `cbb_punit_wb_m4`            | Device         | Core Simics model for a P-Unit write-back interface.                |
| `ip_reset_fsm`               | Register Bank  | FSM handling IP-level reset operations.                             |
| `ccf_pma_adapter`            | Register Bank  | Adapter for managing core power domains.                           |
| `CPUPWRGD`                   | Input PORT     | Port indicating CPU power good status.                              |
| `pm_side_rst_b`              | Output CONNECT | Power side reset signal.                                            |

---

## **Source File Map**

| **File**                                                      | **Role**                                                                 |
|---------------------------------------------------------------|---------------------------------------------------------------------------|
| `punit-wb-reset-fsm-template.dml`                             | Implements FSM for IP reset sequences.                                   |
| `punit-wb-bootfsm.dml`                                        | Contains FSM managing boot sequence for the device.                      |
| `punit-wb-gvfsm.dml`                                          | Logic for power management adapters.                                     |
| `dmr_cbb_b0_punit_m4_cr_regs.dml`                             | Definitions for memory-mapped control registers specific to M4 CBB.      |
| `punit-wb-sideband.dml`                                       | Implements sideband communication mechanisms.                            |

---

## **Summary**

The `cbb_punit_wb_m4` Simics Device Model serves as a sophisticated representation of the P-Unit Write-Back Manager (M4). It encapsulates reset state machines, power control, die-to-die communication, and telemetry features. Beyond its capacity for managing power domains, this model plays an integral role in subsystem resets and simulation of complex hardware interactions, providing critical data for debugging and hardware-software co-design evaluations. Each component and register is carefully integrated into the system architecture, making the `cbb_punit_wb_m4` essential for improving platform reliability and power efficiency.