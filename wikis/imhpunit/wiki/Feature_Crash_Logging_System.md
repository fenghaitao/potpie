# Crash Logging System

---

## Feature Overview
The **Crash Logging System** is a hardware feature designed to capture and store critical crash information to assist in system diagnostics and debugging. The system plays a critical role in improving device reliability and operational insights by enabling fault data retrieval after a crash event.

This feature includes mechanisms for detecting unrecoverable errors (UC_ERR), logging relevant state information, and signaling fault conditions to other system components. The intended outcomes are to ensure reliable post-mortem analysis and to support automated or manual recovery processes.

---

## Implementation Summary
The **Crash Logging System** is realized through a set of dedicated device registers distributed across the `io_regs` and `scu_gpsb_cr` banks:

1. The **`IO_UC_ERR_CTRL` register** in the `io_regs` bank serves as a control interface for enabling crash detection, logging options, and signaling mechanisms.
2. The **`PCU_MISC_LOG` register** in the `scu_gpsb_cr` bank logs core crash-related metadata with high survivability during critical failures.
3. The **`UC_ERR_CTRL` register** in the `scu_gpsb_cr` bank controls signaling and detection of similar unrecoverable errors, working in conjunction with higher-level fault escalation processes.

Together, these registers ensure robust error handling, fine-grained configuration for error reporting, and lightweight survivable crash metadata storage for further analysis.

---

## Register / Interface Map

| Name           | Type       | Purpose                                                                 |
|----------------|------------|-------------------------------------------------------------------------|
| `IO_UC_ERR_CTRL` | Control    | Enables and configures crash detection, logging, and interrupt signaling. |
| `PCU_MISC_LOG`   | Logging    | Stores metadata and diagnostics data after crash events, ensuring survivability. |
| `UC_ERR_CTRL`    | Control    | Configures signaling and coordination for unrecoverable error scenarios. |

---

## Behavior Description
The **Crash Logging System** operates via the following functional sequence:

1. **Initialization**:
   - The software configures the `IO_UC_ERR_CTRL` register to enable crash detection and logging functions.
   - Any signaling modes (e.g., interrupts, alerts) are set as required via `UC_ERR_CTRL`.

2. **Monitoring**:
   - The hardware continuously monitors the system for unrecoverable errors (UC_ERR).
   - Upon detecting an error, relevant crash metadata is stored into the `PCU_MISC_LOG` register.
   - The system may also propagate interrupts or other signals based on the configuration.

3. **Crash Detection**:
   - When a UC_ERR condition is captured, the hardware logs error information and system-specific diagnostics to ensure post-mortem traceability.
   - The `IO_UC_ERR_CTRL` register facilitates the sub-configuring of error types to log and how the fault signaling is executed.

4. **Signal Propagation**:
   - If signaling is enabled, the system raises attention (e.g., via interrupts, external GPIOs, etc.) to indicate a crash condition has occurred.
   - Software can opt for external recovery or diagnostic processes.

5. **Post-Crash Analysis**:
   - After a crash, the system maintains logged data within the `PCU_MISC_LOG` register to ensure it is retrievable for diagnostics.
   - Upon a reset, the stored data is still accessible to assist initial recovery protocols.

---

## Sequence Diagram

```mermaid
sequenceDiagram
    participant SW as Software Driver
    participant HW as Crash Logging System
    participant MEM as Log Memory Bank

    SW->>HW: Write to IO_UC_ERR_CTRL (Enable logging)
    HW-->>SW: Acknowledge configuration

    HW-->>HW: Monitor for unrecoverable errors (UC_ERR)
    HW->>MEM: Write crash metadata to PCU_MISC_LOG
    HW->>SW: Trigger interrupt/error signal

    SW->>HW: Read PCU_MISC_LOG for analysis
    SW-->>MEM: Fetch diagnostic data for post-crash processing
    SW-->>HW: Reset control via UC_ERR_CTRL
```

---

## Software Programming Guide
To make use of the **Crash Logging System**, follow the recommended steps:

1. **Initialization**:
   - Write to the `IO_UC_ERR_CTRL` register to enable crash logging and set desired options for detection and signaling.

2. **Runtime Monitoring**:
   - Periodically poll or set up an interrupt handler to monitor events signaled by crash conditions.
   - The software can inspect the `UC_ERR_CTRL` register to verify current control status.

3. **Post-Crash Handling**:
   - After detecting a crash event, read the diagnostic logs stored in the `PCU_MISC_LOG` register.
   - Use the retrieved metadata for post-mortem analysis or state recovery.
   - Issue a reset or cleanup sequence via the `UC_ERR_CTRL` register for subsequent reuse.

4. **Cleanup**:
   - On controlled shutdown or system state update, ensure `PCU_MISC_LOG` data is cleared or archived as necessary to prevent overwrites.

---

## Notes / Limitations
1. **Survivability Scope**:
   - The diagnostic survivability feature is limited to the capabilities of the `PCU_MISC_LOG` register. Extreme temperature or power conditions may compromise log integrity.
2. **Interrupt Scalability**:
   - Interrupt-driven workflows are heavily dependent on the system's ability to handle and prioritize signals under high load. Default interrupt handlers should be carefully implemented.
3. **Simulation Artifacts**:
   - In simulation environments, the signaling mechanism might not fully replicate hardware-level fault propagation. Logged data may differ slightly.
4. **Fallback Behavior**:
   - If `UC_ERR_CTRL` is misconfigured, errors may not propagate to the software layer, necessitating fail-safes in boot procedures.

--- 

