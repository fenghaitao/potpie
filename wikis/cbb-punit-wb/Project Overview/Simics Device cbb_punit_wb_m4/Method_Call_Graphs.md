## Method Call Graphs and Implementation Details

### 1. Overview

The operation of the hardware-software co-design model is heavily reliant on an extensible and modular method dispatch architecture. This design enables key functionalities in device state initialization, event handling, finite state machine (FSM) configuration, and runtime behavior.

The **DML Method Dispatch Model** leverages three core interaction paradigms:

- **Inline Dispatch:** Methods are resolved and executed within the call site, providing simple, direct control with minimal overhead.
- **Default Dispatch:** Utilizes generic, pre-defined method implementations inherited from base classes/templates when no explicit override is provided.
- **Typed Dispatch:** Enables polymorphic behavior (type-specific method execution) based on device or subsystem type, ensuring flexibility across varying hardware or software implementations.

This structure allows for intuitive development while providing the flexibility needed for complex device behavior modeling.

---

### 2. Call Graph Diagram

The following Mermaid diagram illustrates the hierarchy and flow of the most critical calls in the method hierarchy, especially those involving FSM initialization, device event handling, and port method execution.

flowchart TD
    subgraph Initialization
        A(init) --> B[_set_fsm_init_state]
        A -.-> D(post_init)
        D --> C[_generate_event_ids]
    end
    subgraph EventHandling
        E(event_handler) --> F[dispatch_event]
        F --> G[event_callback]
    end
    subgraph PortMethods
        H[read_port] --> I[_decode_port_address]
        I --> J[access_port_resource]
        H -.-> K[write_port]
    end

Key initialization tasks (`init`, `post_init`) configure the FSM (`_set_fsm_init_state`) and register event IDs (`_generate_event_ids`), while event handling ensures correct dispatch methods are applied and ports interact reliably with peripherals.

---

### 3. Key Method Deep-Dives

#### **`init`**
- **Purpose**: Ensures full device initialization, setting default states and loading necessary configurations.
- **Inputs**: Explicit device configurations, optional debug flags.
- **Outputs**: Configured device ready for operation.
- **Side Effects on Device State**:
  - Stores the initial FSM state using `_set_fsm_init_state`.
  - May clear previous states or reset device registers.
- **Called-From Context**: Bootstrapping sequences for devices, invoked after hardware power-on or software reset.

#### **`post_init`**
- **Purpose**: Completes secondary initialization tasks, primarily focused on event ID setup and callbacks for FSM transitions.
- **Inputs**: None (operates over already initialized data).
- **Outputs**: Configured callback table and event map.
- **Side Effects**:
  - Invokes `_generate_event_ids` to prepare event registry.
- **Called-From Context**: Directly invoked from `init`.

#### **`_set_fsm_init_state`**
- **Purpose**: Configures the FSM's initial state for use across device operations.
- **Inputs**: State configuration object (may be hardcoded or specified in the firmware layer).
- **Outputs**: A fully initialized FSM instance.
- **Side Effects**:
  - Alters internal FSM transition tables.
- **Called-From Context**: Triggers within `init`.

#### **`_generate_event_ids`**
- **Purpose**: Registers unique event IDs for device-specific tasks.
- **Inputs**: None.
- **Outputs**: Initialized event ID mappings.
- **Side Effects**:
  - Updates event lookup tables shared by the device subsystems.
- **Called-From Context**: Activated during `post_init`.

#### **`event_handler`**
- **Purpose**: Handles incoming device events by dynamically dispatching them to the correct handlers.
- **Inputs**: Raw event data, event IDs.
- **Outputs**: Handled callback or error state.
- **Side Effects**:
  - Changes FSM transitions based on the handled events.
- **Called-From Context**: Works in conjunction with `dispatch_event`.

#### **`read_port`**
- **Purpose**: Reads from a device port and retrieves the requested data.
- **Inputs**: Port address and optional auxiliary data.
- **Outputs**: Data from the given hardware address.
- **Side Effects**:
  - Triggers port decoding logic in `_decode_port_address`.
  - May invoke `access_port_resource` if additional sub-port access is required.
- **Called-From Context**: Frequently used in memory-mapped I/O operations.

---

### 4. Shared Helper Methods

#### **`_set_fsm_init_state`**
- **Contract**: Ensures any dependent FSM modules start in a known, consistent state.
- **Called From**:
  - `init`.

#### **`_generate_event_ids`**
- **Contract**: Generates unique IDs for event handling, ensuring no collision occurs.
- **Called From**:
  - `post_init`.

#### **`_decode_port_address`**
- **Purpose**: Calculates the specific hardware resource based on a decoded address.
- **Inputs/Outputs**: Accepts a port address and returns the corresponding resource.
- **Called From**:
  - `read_port`.
  - `write_port`.

---

### 5. Method Override Patterns

The co-design workflow permits overriding of default methods when configuring device-specific behavior. Two primary patterns emerge:

#### **FSM Initialization Override**
- **Default Behavior**: Base classes provide `_set_fsm_init_state` which creates a generic FSM model.
- **Override Example**:
  When a device has custom FSM states, this method is overridden to install transitions unique to the hardware device type, enforcing application-specific behavior.

#### **Event Callback Dispatcher**
- **Default Behavior**: A base `dispatch_event` method resolves all incoming events.
- **Override Example**:
  Devices use polymorphic overrides to insert type-specific event handling logic, ensuring correct callback sequencing for customized behavior.

This flexibility allows simplified inheritance structures while avoiding redundancy and enabling fine-tuned control at the device-specific layer.