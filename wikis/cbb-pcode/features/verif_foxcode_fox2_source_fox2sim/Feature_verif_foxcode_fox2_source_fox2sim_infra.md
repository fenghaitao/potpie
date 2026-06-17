Feature: verif_foxcode_fox2_source_fox2sim_infra
=================================================

Feature Name
------------
Fox2 simulation infrastructure — Xint 4‑value integer arithmetic, lightweight fiber scheduler, and run‑time command handling.

Feature Description
-------------------
This cluster implements core run‑time infrastructure used by the Fox2 simulator:

- A 4‑state integer type (Xint) that models hardware-style bit vectors with per‑bit validity (0/1/X/Z semantics collapsed into a valid mask). Xint supports bitwise ops, shifts, arithmetic, and safe conversions (e.g., producing zeros or ones for invalid bits).
- A small cooperative fiber scheduler and per‑fiber identity/time utilities used to drive simulation tasks and delays.
- Command/CONFIG handling and run‑time helpers (backtrace printing and debug signaling) used by the simulator command parser and execution environment.

Together these components let the simulator model hardware values with undefined-bit propagation and schedule/coordinate time‑driven simulation fibers and configuration commands.

Key Classes and Functions
-------------------------
Each entry shows the function or method and source reference (file:path:start_line). Short descriptions summarize responsibilities.

- valid_mask (verif/foxcode/fox2/source/fox2sim/infra/xint.h:33)  
  Implements the core valid‑mask access/manipulation for the Xint class; used to track which bits are defined.

- invalidate (verif/foxcode/fox2/source/fox2sim/infra/xint.h:49)  
  Methods to mark bits as invalid/X, update valid masks, and propagate invalid states through operations.

- setValue (verif/foxcode/fox2/source/fox2sim/infra/xint.h:59)  
  Set Xint contents from integer/scalar sources while maintaining/initializing the valid mask.

- handle_CONFIG (verif/foxcode/fox2/source/fox2sim/infra/do_parser.cpp:914)  
  Handler for CONFIG commands parsed at run time. Manages locks, component configuration, fuses, die/fabric settings, thermal/voltage models, and dynamic modules.

- hasValue (verif/foxcode/fox2/source/fox2sim/infra/xint.h:71)  
  Query and helper routines to check individual bit or whole‑value validity, and to safely retrieve values.

- getValidMask (verif/foxcode/fox2/source/fox2sim/infra/xint.h:81)  
  Accessor for the Xint valid mask; used internally in bitwise and arithmetic operations to propagate Xs.

- getValue (verif/foxcode/fox2/source/fox2sim/infra/xint.h:88)  
  Retrieve the raw integer payload of an Xint (without masking/validation) or in a safe, masked form.

- _new_lambda_method (verif/foxcode/fox2/source/fox2sim/infra/fiber_lib.h:86)  
  Create a new fiber using a lambda/callback; part of the cooperative fiber runtime.

- curr_fiber (verif/foxcode/fox2/source/fox2sim/infra/fiber_lib.h:93)  
  Return the current executing fiber handle/context.

- curr_fiber_identity (verif/foxcode/fox2/source/fox2sim/infra/fiber_lib.h:98)  
  Return the identity (ID) of the current fiber.

- set_curr_fiber_identity (verif/foxcode/fox2/source/fox2sim/infra/fiber_lib.h:103)  
  Update the identity of the current fiber (used during fiber setup/hand‑off).

- getSafeValueZeros (verif/foxcode/fox2/source/fox2sim/infra/xint.h:102)  
  Convert an Xint into a safe integer with invalid bits treated as zeros.

- getSafeValueOnes (verif/foxcode/fox2/source/fox2sim/infra/xint.h:105)  
  Convert an Xint into a safe integer with invalid bits treated as ones.

- currtime (verif/foxcode/fox2/source/fox2sim/infra/fiber_lib.h:108)  
  Return simulation current time (used by fibers and timed waits).

- wait_time (verif/foxcode/fox2/source/fox2sim/infra/fiber_lib.h:113)  
  Cooperative wait/sleep primitive that suspends a fiber for a specified simulation time.

Local Interactions
------------------
This cluster is split between two logical subsystems that interact: Xint/value utilities and the fiber/command runtime. The call edges discovered in the intra‑cluster graph show how bit/shift operations and runtime helpers depend on Xint utilities and how diagnostic helpers interact.

Approximate call graph (mermaid sequence diagram; relationships are per the provided edges — some calls are inferred/unverified):

(approximate call graph)
sequenceDiagram
    participant USR as unsigned_shift_right (inferred location)
    participant ASSERT
    participant VM as valid_mask (xint.h:33)
    participant INV as invalidate (xint.h:49)
    participant SV as setValue (xint.h:59)
    participant HV as hasValue (xint.h:71)
    participant GM as getValidMask (xint.h:81)
    participant GV as getValue (xint.h:88)
    participant ZS as getSafeValueZeros (xint.h:102)
    participant OS as getSafeValueOnes (xint.h:105)
    participant GB as getBit (inferred, xint.h)
    participant SB as setBit (inferred, xint.h)

    USR->>ASSERT: calls
    USR->>VM: calls valid_mask
    USR->>INV: calls invalidate
    USR->>SV: calls setValue
    USR->>HV: calls hasValue
    USR->>GM: calls getValidMask
    USR->>GV: calls getValue
    USR->>ZS: calls getSafeValueZeros
    USR->>OS: calls getSafeValueOnes
    USR->>GB: calls getBit (inferred)
    USR->>SB: calls setBit (inferred)

Other intra‑cluster interactions (selected):
- sim_print_backtrace → signal, setup_signal_handler_with_backtrace, setup_sim_debugger, sim_external_debugger, inform  
  (sim_print_backtrace repeatedly calls several diagnostic/handler functions; listed edges indicate multiple calls to the same helpers.)
- handle_WAIT_UNTIL_TX_FULLY_COMPLETED → agent_do_command, configure, Component, get_context, has_column, gets, file_name  
  (parser/command continuation code invokes configuration/agent helpers — inferred from edges and naming.)

Notes:
- The unsigned_shift_right element is a focal consumer of many Xint operations (shift semantics must consult mask/value helpers).
- Many helper operations in xint.h are used together: shifting, extracting bits, and producing safe numeric representations.

External Dependencies
---------------------
External callers into this cluster
- cold_reset
- create_reg64_from_hi_and_lo
- simtime_t_to_string
- is_null
- sensitivity_list
- get_extid_by_clusterid
- get_bit
- delayed_signal
- setup_signal_handler_with_backtrace
- show_components

External calls made by this cluster
- config_fabric_chopped
- now (simulation time source)
- rhs (expression evaluation)
- wait_instructions_blocking
- get_registered_agents
- sensitivity_list
- get_exe_dir
- get_bit
- parse_expression
- value

Cross‑cutting flows
- This cluster is visited by the allocate_fiber_handle flow (fibers and fiber identity APIs are central to allocating/managing fibers during simulation).

Practical implications for maintainers
- Xint is the canonical place to change bit‑valid ("X") semantics: any change to valid_mask, invalidate, or getSafeValue* will affect arithmetic, shifts and extraction across the simulator.
- Fiber APIs (_new_lambda_method, curr_fiber*, wait_time, currtime) are lightweight and used by multiple subsystems — careful coordination is required when changing scheduling or identity semantics.
- handle_CONFIG is a complex entrypoint; it interacts with configuration and component logic and must be updated cautiously when adding new CONFIG keys or moving runtime state.

If you need a focused summary (e.g., only Xint API or only fiber scheduler), say which subsection to expand and I will provide a concise API reference and usage examples.