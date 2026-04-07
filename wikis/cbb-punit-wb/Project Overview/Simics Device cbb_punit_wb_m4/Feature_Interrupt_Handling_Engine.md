# Interrupt Handling Engine (Feature Wiki)  

## Feature Overview  
The Interrupt Handling Engine (IHE) is a hardware subsystem responsible for managing, routing, and prioritizing interrupts within the system. It ensures efficient and predictable handling of interrupt requests, enabling quick responses to events from device peripherals, sensors, and other hardware subsystems. The IHE centralizes interrupt management to offload this complexity from the central processor, leading to improved system performance and reduced latency.  

The engine supports state machine-based interrupt processing, allowing system designers to customize interrupt-handling sequences and timing requirements. This modularity makes it suitable for complex embedded systems with stringent real-time constraints.  

---

## Implementation Summary  
The feature leverages the following components in the Device Model Language (DML):  

1. **Template: `fsm`**  
   - The `fsm` template forms the foundational building block of the hardware state machine for interrupt handling.  
   - Attributes such as `fsm_latency` define the conditional delays between the triggering and processing of events, ensuring customization for timing-critical applications.  
   - State data (`saved fsm_state current_state`) tracks the current state of the interrupt processing pipeline.  

2. **Events and Groups**  
   - Events for triggering, delaying, and completing interrupt service routines (ISR) are encapsulated within event groups.  
   - `fsm_event_trigger` abstracts each possible interrupt event to decouple event types from their specific actions, facilitating flexibility when defining new event-handling logic.  

3. **Parameters and Configurations**  
   - Parameters such as `_fsm_event_triggers` dynamically aggregate events, making the engine scalable for multiple interrupt sources.  

The collaborative interaction between `fsm`, event groups, and state management ensures modularity and reusability across diverse applications.  

---

## Register / Interface Map  

| Name                | Type          | Purpose                                                                                   |  
|---------------------|---------------|-------------------------------------------------------------------------------------------|  
| `FSM_LATENCY`       | Parameter     | Configures the delay between interrupt trigger and ISR execution. Default is 0.0 seconds. |  
| `CURRENT_STATE`     | Saved Field   | Tracks the current state of the interrupt state machine.                                  |  
| `FSM_EVENT_TRIGGER` | Event         | Represents interrupt events that trigger state transitions.                               |  

---

## Behaviour Description  

The Interrupt Handling Engine (IHE) operates as follows:  

1. **Initial Setup**  
   - The engine initializes the `fsm` template and configures the `fsm_latency` for timing-specific applications.  
   - Upon power-on or reset, the `CURRENT_STATE` parameter is set to the `init` state.  

2. **Interrupt Trigger Detection**  
   - When a hardware interrupt is received, an event is fired within the `fsm_event_trigger` group. The specific interrupt event is translated into an actionable task.  

3. **State Transition**  
   - The state machine processes the event based on the current state and transitions to a new state, as defined in the FSM design.  
   - State transitions are executed with respect to the `fsm_latency` configuration.  

4. **Interrupt Service Routine Execution**  
   - The designated interrupt service routine (ISR) is invoked once the state machine reaches a stable state.  

5. **Post-Event Recovery**  
   - After processing the interrupt, the state machine transitions back to `post_init` or prepares for the next event trigger.  

---

## Sequence Diagram  

sequenceDiagram  
    participant CPU as Processor Logic  
    participant IHE as Interrupt Handling Engine  
    participant PERI as Peripheral Device  
    PERI->>IHE: Trigger Interrupt Request  
    IHE->>IHE: Add Event to `fsm_event_trigger`  
    IHE->>IHE: State Transition (init -> handler_start)  
    Note right of IHE: Debounce or Apply `fsm_latency`  
    IHE->CPU: Forward Interrupt to CPU  
    CPU->>CPU: Execute ISR (Interrupt Service Routine)  
    CPU->>IHE: Interrupt Handled Acknowledge  
    IHE->>IHE: State Transition (post_init)  

---

## Software Programming Guide  

To leverage the Interrupt Handling Engine (IHE), follow these guidelines:  

1. **Initialization**  
   - Configure the `fsm_latency` parameter to an appropriate value. This latency ensures proper timing alignment between trigger detection and servicing.  
   - Load the state machine logic with valid interrupt states and their transitions.  

2. **Enabling Interrupts**  
   - Map hardware interrupt signals from the peripheral device(s) to the `fsm_event_trigger` group.  

3. **Interrupt Servicing**  
   - Implement ISRs in software for each potential interrupt source.  
   - Acknowledge processed interrupts by notifying the IHE, causing a state transition back to an idle/recovery state.  

4. **Runtime Monitoring**  
   - Use the `CURRENT_STATE` parameter to track the status of the interrupt handling pipeline.  

5. **Cleanup**  
   - Shutdown and clear the state machine configuration during system power-off or module deactivation.  

---

## Notes / Limitations  

1. **Simulation-Specific Behavior**  
   - In simulation environments, the `fsm_latency` parameter may not exhibit exact real-time behavior due to event-processing delays.  

2. **Unimplemented Stubs**  
   - Advanced features for dynamic interrupt prioritization are not currently supported but can be integrated with firmware or hardware logic extensions.  

3. **Error Handling**  
   - Requires additional protection for handling invalid interrupt triggers or system overload conditions to avoid deadlock states.  

4. **Deprecated Version Support**  
   - Systems reliant on DML 1.2 or earlier may have compatibility issues with inline group definitions, as this requires modern templating.  

5. **Hardware-Specific Requirements**  
   - The feature assumes the availability of a performant routing layer between the peripheral devices and the IHE.  

---  

This documentation defines the Interrupt Handling Engine with clarity, highlighting its internal architecture, behavioral sequence, and software integration guidance. Design teams are encouraged to customize per their application domain, ensuring tight coupling between hardware capabilities and software logic.