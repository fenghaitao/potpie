# MSI-X Interrupt Engine Feature Wiki

---

## **Feature Overview**

The **MSI-X Interrupt Engine** provides advanced interrupt handling capabilities for hardware devices, supporting multiple interrupt vectors. This hardware feature is crucial for efficiently managing system resources in scenarios with multiple event sources or high-throughput applications. By enabling devices to assign unique vectors to different interrupt sources, MSI-X allows finer-grain control over interrupt processing. This reduces interrupt latency and improves the performance of multi-core or multi-threaded systems.

Key roles of this feature in the system include:
- Handling parallel interrupts through separate vectors.
- Supporting advanced power management by reducing overhead from polling-based mechanisms.
- Offering compatibility with legacy interrupt models while improving scalability in modern architectures.

---

## **Implementation Summary**

The MSI-X Interrupt Engine is implemented using the following **DML nodes**:

1. **BANKS:**
   - `io_regs`: Responsible for managing core hardware-writable interrupt control registers.
   - `sb_cr_gpsb_15`: Contains registers for tracking and managing outbound interrupt logs at the bridge/power unit level.
   - `scu_gpsb_cr`: Provides additional hardware support for interrupt handling, including thermal and power-related interrupts.

2. **REGISTERS:**
   - Key registers include `HWP_INTERRUPT`, `THERM_INTERRUPT`, and `PACKAGE_THERM_INTERRUPT`, which enable fine-grain software control over interrupt generation and handling.
   - Specific thermal event handling is supported via the `THERM_EVENT_FFM` register.

3. **EVENTS/PORTS:**
   - The interrupt engine coordinates its activity by capturing internal signals from various events (e.g., power, thermal, state changes) and directing them to the system appropriately.

The registers collaborate to control state transitions, handle specific thermal or power event interrupts, and concretely implement either edge-triggered or level-triggered mechanisms, depending on configuration and firmware control.

---

## **Register / Interface Map**

| **Name**                   | **Type**  | **Purpose**                                                                 |
|----------------------------|-----------|-----------------------------------------------------------------------------|
| `IO_HWP_INTERRUPT`         | Register  | Controls generation of native interrupts and associated configurations.    |
| `IO_C_STATE_LATENCY_CONTROL` | Register  | Manages latency for coordinated low-power states.                          |
| `IO_PACKAGE_THERM_INTERRUPT` | Register  | Handles thermal interrupt control for package-level thermal monitoring.    |
| `THERM_INTERRUPT`          | Register  | Enables and disables interrupt generation on temperature excursions.       |
| `HWP_INTERRUPT`            | Register  | A bridge-level native interrupt control, collaborating with the IO banks.  |
| `SB_BRIDGE_STS_3`          | Register  | Logs outbound legacy interrupts for debugging or traceability purposes.    |
| `DRAM_RAPL_RSVD6`          | Register  | DRAM RAPL Interrupt Register—used for power management and power leakage metrics-related interrupts.                 | 
| `PLATFORM_RAPL_RSVD4`      | Register  | Tracks platform-level energy parameters and interruptions.                  |

---

## **Behaviour Description**

The MSI-X Interrupt Engine operates in the following sequence:

1. **Initialization:**
   - Configuration registers such as `IO_HWP_INTERRUPT` and `IO_C_STATE_LATENCY_CONTROL` are initialized via firmware or system driver at boot.
   - Interrupt vectors are allocated to corresponding interrupt sources.

2. **Interrupt Arming:**
   - Specific event triggers (e.g., thermal, power, or low-power state changes) are setup using configuration registers.
   - Firmware enables related interrupt masks and thresholds using fields in registers like `PACKAGE_THERM_INTERRUPT` or `THERM_INTERRUPT`.

3. **Interrupt Triggering:**
   - When a monitored condition is reached (e.g., temperature exceeding a threshold), the appropriate hardware mechanism signals an interrupt.
   - MSI-X vectors associated with these events are fired to assigned ISRs (Interrupt Service Routines).

4. **Vector Delivery:**
   - The interrupt signal is routed to the target CPU core via the APIC architecture or equivalent.
   - Hardware ensures the delivery of the unique interrupt vector to the appropriate ISR.

5. **Interrupt Processing:**
   - The ISR runs specific tasks such as updating logs, alerting software/hardware components, or resetting flags.

---

## **Sequence Diagram**

```mermaid
sequenceDiagram
    participant SW as Software (Driver)
    participant HW as MSI-X Interrupt Engine
    participant Core as CPU Core
    SW->>HW: Configure BASE_ADDRESS, MASK, and VECTOR registers
    HW->>SW: Acknowledge settings
    SW->>HW: Enable `THERM_INTERRUPT` and `HWP_INTERRUPT`
    HW-->>Core: Interrupt Vector Delivery (e.g., TEMP_ALERT_VECTOR)
    Core->>SW: ISR Execution
    SW->>HW: Clear Interrupt Status
```

---

## **Software Programming Guide**

To use the MSI-X Interrupt Engine:

1. **Hardware Initialization:**
   - Map and configure registers in `io_regs`, `sb_cr_gpsb_15`, and `scu_gpsb_cr` banks.
   - Set up BASE_ADDRESS pointers and initialize vector tables using appropriate system services.

2. **Interrupt Configuration:**
   - Enable interrupt generation in control registers such as `THERM_INTERRUPT` for temperature and power monitoring.
   - Assign unique vectors to specific events as required by the application.

3. **Runtime Operation:**
   - Continuously poll or handle interrupts in the configured ISRs.
   - Log interrupt metrics, especially for diagnostics and debugging.

4. **Cleanup:**
   - Disable all interrupts, unmask vectors, and clear status registers.
   - Reset vector allocation to avoid overlapping when unloading modules or rebooting the system.

---

## **Notes / Limitations**

- **Legacy Compatibility:** While MSI-X supports backward compatibility with legacy interrupt mechanisms, concurrent usage of both modes may lead to incongruent behavior.
- **Simulation-Specific Behavior:** When simulating this feature, certain states for unimplemented registers are stubbed. These must be validated in future hardware revisions.
- **Multi-Core Considerations:** Interrupt vectors must be carefully assigned to distribution-friendly cores to avoid bottlenecks.
- **Thermal Dependency:** Configuring thermal interrupts requires accurate sensor calibration; ensure sensor readings are reliable.
