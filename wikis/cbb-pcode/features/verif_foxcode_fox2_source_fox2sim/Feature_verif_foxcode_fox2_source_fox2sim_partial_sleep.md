Feature: verif_foxcode_fox2_source_fox2sim_partial_sleep
========================================================

Feature Name
------------
Partial Sleep Finite-State Machine (PS_FSM) for FOX2 simulator

Feature Description
-------------------
This feature implements the Partial Sleep (PS) finite-state machine used inside the FOX2 simulator. It encapsulates the logic for entering and exiting partial-sleep modes for IP blocks (VPU/IPU/etc.), including:

- Monitoring and reacting to pcode "force run" signals.
- Relinquishing and re-acquiring IP resources during PS entry/exit.
- Driving GVFSM and IP reset busy-clear sequences on wake.
- Waiting for wake indications by polling relevant status registers.
- Coordinating state transitions via register writes to the PS FSM control registers.
- Implemented using lightweight fibers to model concurrent hardware-driven behavior (entry and exit fibers).

The PS_FSM removes race conditions between hardware-visible signals and software-driven resource ownership changes, enabling deterministic verification of partial-sleep behavior.

Key Classes and Functions
-------------------------
- PS_FSM (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:26)
  - Class declaration (contains private helpers and member variables such as IP name and register access helpers).
  - get_ip_name (declared) and other member declarations live here.

- ps_entry_fiber (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.cpp:60)
  - Fiber implementation responsible for the PS entry sequence: monitoring force-run transitions, relinquishing IP resources, and asserting idle status on entry into partial sleep.

- ps_exit_fsm_main_fiber (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.cpp:74)
  - Fiber implementation responsible for the PS exit sequence: detecting wake conditions, coordinating busy clears for GVFSM/IP reset, performing hardware resets, and re-acquiring IP resources as needed.

- wait_ps_wake_indication (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.cpp:106)
  - Implementation that polls multiple status registers to detect a wake indication and returns once a wake event is raised.

- get_ip_name (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:26)
  - Declaration for helper obtaining the identifying name of the IP handled by a PS_FSM instance.

- ps_entry_fiber (declaration) (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:31)
  - Declaration of entry fiber and related control functions.

- ps_exit_fsm_main_fiber (declaration) (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:30)
  - Declaration of exit fiber and its helper methods.

- set_ps_fsm_state_reg (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:33)
  - Declaration for routine that writes the PS FSM state register (used to drive the PS state machine in hardware model).

- wait_ps_wake_indication (declaration) (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:34)
  - Declaration for wait helper that blocks until wake status appears.

- trigger_gvfsm_wait_run_busy_clear (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:35)
  - Declaration for the routine that triggers GVFSM busy-clear and waits for the corresponding run/busy handshake.

- trigger_ip_reset_wait_run_busy_clear (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:36)
  - Declaration for the routine that triggers IP-reset busy-clear and waits for handshake.

- ip_resource_relinquish (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:37)
  - Declaration for relinquishing IP ownership (deasserting grant commands, toggling pcode force-run as required).

- ip_resource_own (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:38)
  - Declaration for re-acquiring IP ownership after wake.

- wait_pcode_force_run_fall / wait_pcode_force_run_rise (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm.h:39, :40)
  - Declarations for helpers that wait for pcode force-run signal transitions (falling/rising edges).

- init (verif/foxcode/fox2/source/fox2sim/partial_sleep/ps_fsm_container.cpp:15)
  - Initializes PS_FSM instances for supported IPs (e.g., VPU, IPU); skips setup in certain test modes (Ruby test mode).

Local Interactions
------------------
The cluster organizes PS operation via fibers and helper methods. The key relationships (as derived from the intra-cluster call graph) are:

- init → PS_FSM
  - The container init routine constructs/configures PS_FSM instances.

- deassert_allow_grant_cmd → PS_FSM
  - The deassert_allow_grant_cmd action invokes PS_FSM methods (this appears repeatedly in trace edges and represents the central command that causes many internal transitions).

- deassert_allow_grant_cmd → ps_entry_fiber
- deassert_allow_grant_cmd → ps_exit_fsm_main_fiber
- deassert_allow_grant_cmd → set_ps_fsm_state_reg
- deassert_allow_grant_cmd → wait_ps_wake_indication
- deassert_allow_grant_cmd → trigger_gvfsm_wait_run_busy_clear
- deassert_allow_grant_cmd → trigger_ip_reset_wait_run_busy_clear
- deassert_allow_grant_cmd → ip_resource_relinquish
- deassert_allow_grant_cmd → ip_resource_own
- deassert_allow_grant_cmd → wait_pcode_force_run_fall
- deassert_allow_grant_cmd → wait_pcode_force_run_rise

(approximate call graph)
Note: this diagram reflects the call edges present in the extracted cluster data. Some relationships (e.g., exact ordering inside fibers or conditional branches) are inferred from implementation patterns and are labeled as such when not explicitly provided.

Mermaid sequence (approximate call graph)
sequenceDiagram
    participant Init as init (ps_fsm_container.cpp:15)
    participant FSM as PS_FSM (ps_fsm.h:26)
    participant Deassert as deassert_allow_grant_cmd
    participant Entry as ps_entry_fiber (ps_fsm.cpp:60)
    participant Exit as ps_exit_fsm_main_fiber (ps_fsm.cpp:74)
    participant SetState as set_ps_fsm_state_reg (ps_fsm.h:33)
    participant WaitWake as wait_ps_wake_indication (ps_fsm.cpp:106)
    participant GV as trigger_gvfsm_wait_run_busy_clear (ps_fsm.h:35)
    participant IPReset as trigger_ip_reset_wait_run_busy_clear (ps_fsm.h:36)
    participant Relinquish as ip_resource_relinquish (ps_fsm.h:37)
    participant Own as ip_resource_own (ps_fsm.h:38)
    participant PcodeFall as wait_pcode_force_run_fall (ps_fsm.h:39)
    participant PcodeRise as wait_pcode_force_run_rise (ps_fsm.h:40)

    Init->>FSM: instantiate / init
    Deassert->>FSM: trigger PS handling
    Deassert->>Entry: notify / call
    Deassert->>Exit: notify / call
    Deassert->>SetState: write state reg
    Deassert->>WaitWake: poll wake status
    Deassert->>GV: trigger GVFSM busy-clear
    Deassert->>IPReset: trigger IP reset busy-clear
    Deassert->>Relinquish: release IP
    Deassert->>Own: claim IP
    Deassert->>PcodeFall: wait for force-run fall
    Deassert->>PcodeRise: wait for force-run rise

External Dependencies
---------------------
This cluster depends on a small set of simulator and register-utility primitives (external functions called by the PS_FSM implementation):

- wait_changed_blocking_any_reg
  - Used for polling combinations of registers until a wake condition appears.

- wait_value_match_blocking
  - Used for waiting until a register reaches an expected value.

- signal_at_change
- wait_for_signal
- wait_time
  - Generic synchronization/time primitives used by fibers and waiting helpers.

- Fiber / curr_fiber
  - Fiber primitives used to create/drive the entry and exit concurrent flows.

- Register / field_sub_register / related register helpers
  - The PS_FSM reads/writes hardware-model registers to assert states and observe status bits.

Callers into this cluster (external entry points)
- init
  - The container init routine is the primary external entry point that sets up PS_FSM instances for each relevant IP.

Notes and Implementation Observations
-------------------------------------
- The PS_FSM implementation relies heavily on small, focused helper routines that encapsulate handshake semantics (pcode force-run edges, busy-clear sequences, grant command toggles). This modularization makes verification scenarios straightforward to compose.
- Fibers are used for entry and exit paths to model concurrent hardware/firmware interactions; sequencing and blocking waits are implemented with the external wait primitives listed above.
- The call graph shows deassert_allow_grant_cmd as the central trigger that fans out to many internal routines; the exact control flow and conditional guards are implemented in the fibers themselves (see ps_fsm.cpp implementations).

If you need a deeper mapping (per-line summaries of each implementation function) or a visualization limited to only verified (no inferred) edges, say so and I will generate it.