# Method Call Graphs and Implementation Details

## 1. Overview

This documentation details the method call relationships, implementation details, and interactions within our hardware-software co-design model. The system employs a Distributed Method Lookup (DML) approach to route method calls effectively between hardware and software. Three dispatch models govern the method interactions:
- **Inline Dispatch**: Direct method calls where the caller and callee are tightly coupled within the same context. Suitable for frequently executed, latency-critical paths like register writes (`write_action`) or immediate event responses (`dispatcher_process`).
- **Default Dispatch**: Middleware intermediaries dynamically map method calls to hardware-agnostic implementations. The event framework, such as `push_hpm_message`, is an example.
- **Typed Dispatch**: Strongly typed method signatures to enforce contract compliance, ensuring consistent behavior when handling cross-domain calls such as crash logging (`crashlog_dump`).

The interactions follow a hierarchy where high-level commands (`pcodefsm`) influence mid-level services (`dispatcher_*`), further cascading down to hardware-critical actions (`write_tele_sram`, `mask_set`).

---

## 2. Call Graph Diagram

The following diagram provides a high-level visual overview of critical method call relationships. It highlights register callbacks (`write_tele_sram`), event handlers (`event`, `push_hpm_message`), and port communications (`recv_hpm_message`, `send_workpoint`).

```mermaid
flowchart TD
  subgraph Dispatchers
    A1[dispatcher_vfsm_up]
    A2[dispatcher_vfsm_down]
    A3[dispatcher_vfsm_run]
    A4[dispatcher_send_vid_req]
    DispatcherStart[dispatcher_process]
  end
  subgraph Events
    B1[event]
    B2[signal_raise]
    B3[request_same_svid_bus_change]
  end
  subgraph Crashlog
    C1[crashlog_dump]
    C2[write_tele_sram]
    C3[prep_crashlog_dump]
    C4[post_crashlog_dump]
    C5[clear_HW_crashlog_buffer]
  end
  subgraph HPM
    D1[handle_hpm_message]
    D2[push_hpm_message]
    D3[event->HPM]
    D4[log_hpm_message]
  end
  A1-->A3
  A2-->A3
  DispatcherStart-->|Handles|B1
  DispatcherStart-.->B3
  A3-->|Executes|C1
  C1-->C2
  C1-->|Updates|C3
  C3-->|Finishes|C4
  C5-.->C1
  B1-->B2
  D3-.->D2
  D2-.->D1
  D1-->D4
```

---

## 3. Key Method Deep-Dives

### 1. **`dispatcher_vfsm_run`**
- **Purpose**: Core responsibility manager for virtual finite state machine (VFSM) execution during power transitions or system state changes.
- **Inputs**: 
  - `vfsm_state` - Current VFSM state.
  - `event_id` - Trigger event identifier.
- **Outputs**: Returns void, changes VFSM registers.
- **Side Effects**:
  - Writes to VFSM configuration registers using `mask_set`.
  - May trigger `send_workpoint` to adjust voltage/frequency.
- **Called From**:
  - `dispatcher_vfsm_up`
  - `dispatcher_vfsm_down`

---

### 2. **`crashlog_dump`**
- **Purpose**: Manages full system crash data collection, storage, and logging.
- **Inputs**:
  - `crash_source` - The root cause of the crash.
- **Outputs**: Writes formatted dumps to memory regions.
- **Side Effects**:
  - Writes to telemetry SRAM via `write_tele_sram`.
  - Prepares, updates, and clears buffers via calls like `prep_crashlog_dump` and `clear_HW_crashlog_buffer`.
- **Called From**: 
  - `signal_raise`
  - `receive_ncu_pcu_msg`

---

### 3. **`send_workpoint`**
- **Purpose**: Adjust voltage-frequency levels for power state optimization.
- **Inputs**:
  - `vf_id` - Virtual frequency identifier.
  - `vid` - Voltage identifier.
- **Outputs**: Triggers hardware register updates.
- **Side Effects**:
  - Invokes `dispatcher_send_vid_req` and `dispatcher_send_psi_req`.
  - Propagates new SVID bus state via `dispatcher_send_svid_allcall`.
- **Called From**: 
  - `dispatcher_vfsm_run`

---

### 4. **`handle_hpm_message`**
- **Purpose**: Parses and processes High Power Mode (HPM) messages from the message bus.
- **Inputs**:
  - `hpm_msg` - Message payload.
- **Outputs**: Updates HPM state based on the message content.
- **Side Effects**:
  - Calls `log_hpm_message` to log activity.
  - Triggers internal processing via `event`.
- **Called From**:
  - `push_hpm_message`

---

### 5. **`signal_raise`**
- **Purpose**: Raised when critical state transitions or errors occur.
- **Inputs**: 
  - `signal_id` - Signal identifier.
- **Outputs**: Notifies downstream subsystems.
- **Side Effects**: Potential for triggering crash dumps via `crashlog_dump`.
- **Called From**:
  - `event`

---

## 4. Shared Helper Methods

### **`mask_set`**
- **Contract**: Writes a bitmask to specified hardware registers.
- **Inputs**: 
  - `register_offset` - Offset of the target register.
  - `mask` - Bitmask value.
- **Outputs**: Updates the specified register.
- **Side Effects**: Alters runtime hardware behavior.
- **Called From**: `vfsm_is_waiting_for_settled`, `request_same_svid_bus_change`, `sent_vid_req`.

### **`write_tele_sram`**
- **Contract**: Writes data chunks to telemetry SRAM regions.
- **Inputs**: 
  - `region` - Memory region.
  - `data` - Data payload.
- **Outputs**: Returns success/failure status.
- **Side Effects**: May overwrite existing telemetry data.
- **Called From**: `crashlog_dump`, `update_crashlog_dump`, `save_Tmp_DISC_REGS`.

---

## 5. Method Override Patterns

### **Template Override in Crash Logging**
- Default `crashlog_dump` manages generic circumstances. 
- Override in platform modules to handle fuses (`handle_fw_mca_command`) or specific hardware telemetry buffer behavior.

### **Custom Dispatch Override**
- High-performance overrides for `send_workpoint` allow direct bus writes over typed dispatch when communicating with external dies.