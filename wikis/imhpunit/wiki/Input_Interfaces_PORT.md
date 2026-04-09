# Input Interfaces

This document details the **Input Interfaces** of the device, as implemented using **PORT nodes**. These input interfaces serve as critical interaction points through which software and other devices can communicate with or manipulate the device, facilitating input handling, signal-based communication, and state management.
The device's input interfaces are defined using **DML (Device Modeling Language)** constructs. Each PORT node exposes specific methods and behaviors essential to the device's functioning within a system.

---

## Overview

### Purpose of Input Interfaces in DML
Input interfaces, defined as **PORT nodes**, enable the device to handle communication and control signals through well-defined methods. These interfaces:
- Ensure proper interaction with external components like peripheral devices, system buses, or signals.
- Encapsulate hardware functionality by exposing only required methods to the software layers or other hardware devices.
- Allow asynchronous or synchronous triggers to modify device behavior using mechanisms like **signal_raise**, **signal_lower**, and **on_input** handler methods.

By adhering to these paradigms, the PORT nodes formalize how the internal hardware-software layers interact, providing extensibility, clear signal handling, and maintainability.

---

## Interface Summary Table

| **Port Name**                    | **Implemented Interface** | **Key Methods**                          |
|-----------------------------------|---------------------------|-------------------------------------------|
| `ERI_RD`                         | `xtensa_tie_lookup`       | `data`                                    |
| `ERI_WR`                         | `xtensa_tie_lookup`       | `data`                                    |
| `FTPmaxDetectXXnnnH`             | `signal_input`            | `on_signal_raise`, `on_signal_lower`      |
| `PM_TIE_CRRW_IFC`                | `xtensa_tie_lookup`       | `data`                                    |
| `PM_TIE_IOREGRW_Q`               | `xtensa_tie_input_queue`  | `empty`, `data`                           |
| `i_cfc_idle`                     | `p_pin_in`                | `on_input`                                |
| `i_local_ups_wake`               | `p_pin_in`                | `on_input`                                |
| `gpio_memhot_out`                | `signal_input`            | *(no methods)*                            |
| `uc_rst_b`                       | `signal`                  | `signal_raise`, `signal_lower`            |
| `vinf_powergood_rst_b`           | *(none)*                  | `deassert_action`                         |

*For a detailed per-port description, continue to the `Per-Port Details` section.*

---

## Per-Port Details

### PORT: `ERI_RD`
#### Purpose and Role
The `ERI_RD` port allows external devices/software to read data by performing lookups via the **xtensa_tie_lookup** implementation. It is a direct input interface for retrieving contextual data from the device.  

#### Implemented Interface Description
Implements: **xtensa_tie_lookup**  
This interface specifies that the `ERI_RD` port must provide a `data` method to facilitate lookup operations based on given inputs.

#### Method Descriptions
- **`data`**
  - **Inputs:**
    - `out_width` (uint32): Specifies the output data width.
    - `out_data` (const uint32*): Points to the output data.
    - `in_width` (uint32): Specifies the input data width.
    - `in_data` (uint32*): Points to the input data.
  - **Outputs:** None (data is passed back via pointers).
  - **Side Effects:** Internally calls the `tie_lookup_cb` to fetch and assemble the data.  
  - Example Flow:
    - The software provides the input/output data pointers for a lookup call.
    - The method performs necessary computation and updates the data in place.

#### Sequence Diagram  
**Interaction Flow for `data()`**:  
1. Software triggers a read via `data()` call.   
2. `ERI_RD` invokes `tie_lookup_cb` with provided pointers.   
3. Data is fetched and written to the `in_data` pointer.  

---

### PORT: `ERI_WR`
#### Purpose and Role
The `ERI_WR` interface facilitates writing data from external devices/software to internal components, complementing the read capability provided by `ERI_RD`.

#### Implemented Interface Description  
Implements: **xtensa_tie_lookup**  
This interface mandates a method to handle input data and ensures alignment with device-side write protocols.

#### Method Descriptions
- **`data`** *(same signature as `ERI_RD`)*:
  - Handles the data (write-oriented callback).  

---

### PORT: `config_done`
#### Purpose and Role
The `config_done` port signals the completion of a configuration sequence for the device. It plays a vital role in state management during setup operations.

#### Implemented Interface Description  
Implements: `(server_signal_port, port_state_notifier)`  
This interface allows the port to notify associated modules about state changes and manage signal transitions.

#### Method Descriptions
- **`signal_raise`**
  - **Inputs:** None.
  - **Outputs:** None.
  - **Side Effects:** Initiates device start, resets state trackers, and logs progression.  
  - **Software Usage Scenario**: Called post-configuration to enable main device operations.

- **`signal_lower`**
  - Resets flags and indicates that the configuration is incomplete.  

---

### PORT: `gpio_memhot_out`
#### Purpose and Role
This port is specifically designed as a passive input interface where external GPIO signals representing memory "hotness" (e.g., potential overheating) are fed. It primarily acts as an event trigger.

#### Implemented Interface Description  
This port does not implement any specific interfaces or methods. It operates as a pure input channel.  

---

### PORT: `uc_rst_b`
#### Purpose and Role
Manages the assertion/deassertion of a microcontroller (uC) reset, essential in power-on reset sequences or debugging.

#### Implemented Interface Description  
Implements: **Signal**  

#### Method Descriptions
- **`signal_raise`**
  - Sets internal control flags, logs information, and updates relevant components that the uC has been reset.

- **`signal_lower`**
  - Handles reset assertion workflows, ensuring downstream components are aware of the changes.  

---

## Software Usage Patterns

The software consuming these interfaces must adhere to several fundamental interaction patterns based on the implemented methods:

1. **Signal Ports**:  
   Software modules or peripheral drivers can raise or lower signals using `signal_raise` or `signal_lower` methods. For example:
   - Using `config_done.signal_raise()` to notify the device that the configuration is complete.
   - Triggering `ERI_RD.data()` to fetch data from the device.

2. **State Transitions**:  
   Ports like `config_done` and `uc_rst_b` notify state changes. Software can hook into these transitions to log events, handle dependencies, or conditionally trigger follow-up functions.

3. **Polling Queues**:  
   For ports implementing `xtensa_tie_input_queue` (e.g., `PM_TIE_IOREGRW_Q`), typical operations involve:
   - Checking queue status via `empty()`.
   - Reading data with `data()` when queue elements are present.

4. **Error Handling**:  
   System-level event propagation (e.g., via `gpio_memhot_out` or `signal_lower` on reset ports) ensures peripheral signals are broadcast to other devices or software layers.

5. **Asynchronous Behavior**:  
   Ports that trigger interrupts or handle state asynchronously (e.g., `on_signal_raise/lower`) are connected to external triggers or handlers that software constantly monitors.

---

This document emphasizes the systematic definition and usage of each port, ensuring seamless integration into broader system-level workflows. The breakdown of each interface demonstrates how the hardware-software layers interact effectively to handle input signals and device states.