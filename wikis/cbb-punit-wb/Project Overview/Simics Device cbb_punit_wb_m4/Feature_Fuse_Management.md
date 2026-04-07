# Hardware Feature Wiki: Fuse Management

## 1. **Feature Overview**

The **Fuse Management** feature models a subsystem for reading, writing, and managing hardware fuses, including programming and verification. Fuses are non-volatile memory elements that hold critical device configuration or security data, such as encryption keys or device identifiers. This feature abstracts the hardware mechanisms required to manipulate these fuses while ensuring integrity and consistency.

Its primary role is to facilitate the management of hardware fuses by securely programming and verifying them. This functionality is essential for system configurations, secure boot processes, and ensuring that critical security policies are enforced.

---

## 2. **Implementation Summary**

The **Fuse Management** feature leverages several DML templates to implement its functionality. The key implementations include:

1. **`_bar_bank` & `_bar_bank_io`:**
   - `_bar_bank` serves as a parameterized template that models banks of hardware fuses and provides methods for matching banks based on `fid` (Fuse Identifier) and `bar_number`.
   - `_bar_bank_io` handles memory access for read/write operations, ensuring the correct mapping between logical transactions and physical fuses.

2. **`_fsm_delayed_event`:**
   - This template introduces delayed events in the state machine (`fsm`). It helps manage timed operations such as delayed verification or multi-step programming of the fuses.

3. **`_fsm_qualname`:**
   - Provides a way to uniquely identify and manage state machines associated with fuse operations. This ensures a robust lifecycle for the elements interacting with the subsystem.

4. **`_log_dst`:**
   - Implements logging capabilities for fuse-related events, capturing key transitions (e.g., setting a fuse bit from 0 to 1) and allowing debugging or auditing during fuse programming.

These components work together to create a cohesive fuse management system, enabling robust, modular, and maintainable hardware configuration.

---

## 3. **Register / Interface Map**

| **Name**           | **Type**    | **Purpose**                                                                 |
|---------------------|-------------|-----------------------------------------------------------------------------|
| `bank_matches`      | Method      | Matches a specific fuse bank based on the parameters `fid` and `bar_number`. |
| `io_memory_access`  | Method      | Facilitates fuse read/write operations through a memory-mapped interface.    |
| `event`             | Method      | Triggers and handles state machine events related to fuse delays.            |
| `log_value`         | Method      | Captures logging data whenever fuse state changes occur.                     |

---

## 4. **Behavior Description**

The **Fuse Management** subsystem operates across the following steps:

1. **Fuse Selection Phase:**
   - A specific fuse bank is identified using the `bank_matches` method based on logical parameters like `fid`.
   - The selection ensures conformity with the requested fuse ID, and the system defaults to wildcard matches if `-1` is passed.

2. **Programming Phase:**
   - Fuse data is written via the `io_memory_access` method, which abstracts memory-mapped transactions to access fuse banks.

3. **Verification Phase:**
   - Post-programming, a state machine event (`event`) is triggered via `_fsm_delayed_event` to verify the success of the operation, which may involve multi-step conditional logic.

4. **Logging Phase:**
   - Any changes in fuse states are logged using the `log_value` method, capturing transitions for debugging or compliance purposes.

This sequence enforces correctness, integrity, and logging during fuse operations.

---

## 5. **Sequence Diagram**

```mermaid
sequenceDiagram
    autonumber
    participant Driver
    participant FuseManagement
    participant Bank
    participant Logger

    Driver->>+FuseManagement: Initialize Fuse Subsystem
    FuseManagement->>+Bank: Select Fuse `fid` using `bank_matches`
    Bank-->>FuseManagement: Match Successful
    Driver->>+FuseManagement: Program Fuse `fid`
    FuseManagement->>Bank: Write Data via `io_memory_access`
    Bank-->>FuseManagement: Write Complete
    FuseManagement->>Logger: Log Fuse Programming Event
    Logger-->>FuseManagement: Event Logged
    FuseManagement->>+FuseManagement: Trigger Verification Event (`_fsm_delayed_event`)
    FuseManagement-->>Driver: Programming & Verification Complete
```

---

## 6. **Software Programming Guide**

To utilize the **Fuse Management** feature, software developers should follow these steps:

1. **Initialization:**
   - Initialize the fuse subsystem by setting the `fid` and `bar_number` parameters for the fuse bank. Use `fid = -1` or `bar_number = -1` for wildcard matches.

2. **Fuse Programming:**
   - Utilize the `io_memory_access` method to program fuse values. This process requires memory-mapped access within the driver.

3. **Fuse Verification:**
   - Trigger the verification state using `_fsm_delayed_event` to ensure that the fuse has been programmed correctly.

4. **Logging:**
   - Use the `log_value` method to capture fuse state transitions for debugging or audit trails.

5. **Error Handling:**
   - Implement error-handling mechanisms around the `io_memory_access` method to handle transaction failures or invalid fuse writes.

6. **Cleanup:**
   - On shutdown, ensure that all fuse operations are halted and state machines (`fsm`) are correctly terminated to avoid memory leaks.

---

## 7. **Notes / Limitations**

- **Simulation-Specific Behavior:**
  - In simulated environments, fuse writes may be reversible, which is not reflective of real hardware behaviors where fuses are typically one-time programmable (OTP).
  
- **Unimplemented Stubs:**
  - Certain safety features (e.g., anti-glitch mechanisms during fuse programming) are marked for future implementation.

- **Memory Considerations:**
  - The `_fsm_qualname` template currently has a known memory leak. Avoid destroying devices with active state machines to mitigate simulation instability.

- **Logging Defaults:**
  - If `log_bit` is not defined, no logging will occur. This can affect debugging in production-like environments.

This documentation is subject to change as new features are added or existing limitations are addressed.