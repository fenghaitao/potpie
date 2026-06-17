Feature Name
- IMH: In-band Message Handler and Power Management Helper (verif_foxcode_fox2_source_fox2sim_imh)

Feature Description
- This cluster implements the IMH (In-band Message Handler) subsystem used by the fox2 simulator to:
  - Listen for and decode HPM messages arriving over the PMSB, dispatch them to waiting "do-files"/agents, and store message fields for later retrieval.
  - Manage a package-level power/PKGC state machine (PkgcFSM) including safe respawn on resets.
  - Extract and propagate compute-module power configuration (SST PP level and Max LP enable) from strap registers or software overrides into compute module objects.
  - Expose agent-facing APIs for sending HPM messages, querying incoming message fields, registering agents and writable registers, and controlling the PKGC FSM.

- The feature solves two related problems:
  1. Reliable reception and dispatch of HPM messages to testbench agents (blocking wait, subcommand handling, and message field access).
  2. Centralized extraction and distribution of platform-level power configuration and resilient PKGC FSM lifecycle management (respawn on reset).

Key Classes and Functions
- pmsb_hpm_msgs_fiber (verif/foxcode/fox2/source/fox2sim/imh/imh.cpp:69)
  - Fiber that continuously listens on the PMSB for HPM messages, decodes them (including handling of subcommands), stores message contents, and signals/awakes do-files that are waiting for messages.
- ccp_sst_pp_level_fiber (verif/foxcode/fox2/source/fox2sim/imh/imh.cpp:181)
  - Fiber that monitors HW register signals and configures SST PP (power-performance) level for all compute modules, honoring strap values or software overrides.
- ccp_max_lp_enable_fiber (verif/foxcode/fox2/source/fox2sim/imh/imh.cpp:239)
  - Fiber that monitors HW register signals and configures Max LP (low-power) enable for all compute modules based on straps or overrides.
- kill_respawn_pkgc_fsm_fiber_on_reset (verif/foxcode/fox2/source/fox2sim/imh/imh.cpp:292)
  - Monitors a reset-control register and, when a reset occurs, cancels and respawns the PKGC FSM fiber to ensure a clean/consistent FSM start.
- init (verif/foxcode/fox2/source/fox2sim/imh/imh.cpp:28)
  - Module initializer: registers the IMH as an agent, starts primary fibers (HPM listener, PKGC FSM management, power-propagation fibers), and performs initial wiring.
- get_instance (verif/foxcode/fox2/source/fox2sim/imh/imh.h:11)
  - Public accessor to the singleton/instance of the IMH backend class. Declares members used by agents and internal fibers.
- send_hpm_message (verif/foxcode/fox2/source/fox2sim/imh/imh.h:19)
  - Public API to enqueue/send an HPM message (used by testbench components to inject messages onto the simulated PMSB).
- do_file_wait_hpm_msg_blocking (verif/foxcode/fox2/source/fox2sim/imh/imh.h:20)
  - Backend class / API used by do-files to block/wait for HPM messages; implements the waiting semantics and unblocking behavior when pmsb_hpm_msgs_fiber signals arrival.
- get_incoming_hpm_msg_field (verif/foxcode/fox2/source/fox2sim/imh/imh.h:21)
  - Returns stored fields from the most recently received HPM message (used by agents/do-files to read message contents).
- init (verif/foxcode/fox2/source/fox2sim/imh/imh.h:22)
  - Declaration of initialization routine (see implementation at imh.cpp:28).
- get_pkgc_fsm (verif/foxcode/fox2/source/fox2sim/imh/imh.h:24)
  - Accessor for the PKGC state machine object (PkgcFSM) so agents or internal fibers can query/control package-level power FSM.
- agent_do_command (verif/foxcode/fox2/source/fox2sim/imh/imh.h:29)
  - Agent command interface: handles commands from agents that interact with IMH functionality (e.g., trigger message sends, resets, overrides).
- agent_reg (verif/foxcode/fox2/source/fox2sim/imh/imh.h:30)
  - Declaration for agent-facing read-only register access / registration hooks (part of hardware register interaction).
- agent_writable_reg (verif/foxcode/fox2/source/fox2sim/imh/imh.h:31)
  - Declaration for agent-facing writable register interface (overrides for straps, control bits, etc.).
- set_next_state (verif/foxcode/fox2/source/fox2sim/imh/pkgc_fsm.h:33)
  - PkgcFSM method used to transition the package power FSM to the next state and trigger flows.

Local Interactions
- The cluster is fiber- and agent-driven. The main runtime fibers (pmsb_hpm_msgs_fiber, ccp_sst_pp_level_fiber, ccp_max_lp_enable_fiber) run continuously once init() spawns them.
- kill_respawn_pkgc_fsm_fiber_on_reset is a supervisory fiber that watches reset-control registers; on reset it cancels and respawns the PKGC FSM fiber to guarantee deterministic FSM recovery. It calls into multiple IMH APIs to perform cancellation, recreation and to notify waiting do-files.
- agent_do_command is an entry point used by external agents; it can interact with the HPM listener fiber, trigger stored-message signaling, affect SST/Max LP propagation, and request the PKGC FSM be killed/resawn.

(approximate call graph)
Note: arrows represent observed call edges taken from the cluster call graph. Some edges in the system are inferred from context and are labeled as such.

mermaid
sequenceDiagram
  participant K as kill_respawn_pkgc_fsm_fiber_on_reset
  participant I as init
  participant P as pmsb_hpm_msgs_fiber
  participant S as send_hpm_message
  participant D as do_file_wait_hpm_msg_blocking
  participant G as get_incoming_hpm_msg_field
  participant C1 as ccp_sst_pp_level_fiber
  participant C2 as ccp_max_lp_enable_fiber
  participant A as agent_do_command
  participant STORE as store_msg_data_signal_dofile (inferred, unverified)

  K->>I: calls/init (observed)
  K->>S: calls/send_hpm_message (observed)
  K->>P: calls/pmsb_hpm_msgs_fiber (observed)
  K->>D: calls/do_file_wait_hpm_msg_blocking (observed)
  K->>G: calls/get_incoming_hpm_msg_field (observed)
  K->>C1: calls/ccp_sst_pp_level_fiber (observed)
  K->>C2: calls/ccp_max_lp_enable_fiber (observed)
  K->>A: calls/agent_do_command (observed)
  K->>STORE: calls/store_msg_data_signal_dofile (inferred, unverified)

  A->>P: interacts/requests HPM processing (observed)
  A->>STORE: signals stored message availability (observed)
  A->>C1: may trigger/configure SST propagation (observed)
  A->>C2: may trigger/configure Max LP propagation (observed)
  A->>K: may request PKGC FSM kill/respawn (observed)

- The diagram highlights that kill_respawn_pkgc_fsm_fiber_on_reset is a central supervisory actor calling many subsystems. pmsb_hpm_msgs_fiber is the canonical producer of message arrival events; do-file blocking and message field retrieval are consumers of the stored message state.
- Additional interactions such as PKGC FSM run-state control (run_state, set_next_state) and PkgcFSM lifecycle are part of the cluster but are invoked through get_pkgc_fsm / related flows (inferred from method roles).

External Dependencies
Inbound (external callers into this cluster)
- get_incoming_hpm_msg_field — agents/do-files call to read stored HPM message fields.
- do_file_wait_hpm_msg_blocking — do-files use this blocking API to wait for incoming HPM messages.
- init — environment/testbench calls module initializer at simulation startup.
- agent_do_command — runtime agents send commands into IMH (HPM send, overrides, FSM controls).
- agent_writable_reg — external testbench components may register writable register overrides to drive strap/override behavior.
- send_hpm_message — external components inject HPM messages programmatically.
- run_state, set_next_state, agent_reg, get_instance — control & registration entry points used by external components to manipulate or query IMH and PKGC FSM.

Outbound (what this cluster calls externally)
- operator (C++ operator overloads used by fibers and agents; typical usage in the codebase for object interactions).
- ComputeModule — the cluster configures per-compute-module properties (set_sst_pp_level, set_max_lp_enable via ComputeModule interfaces).
- wait_for_signal, wait_value_match_blocking — used by fibers to block on hardware register signal changes.
- init (calls into other modules to initialize interdependent components).
- set_sst_pp_level — applied on ComputeModule objects to update performance level.
- _name — logging/identification helpers for registered agents/objects.
- reg_by_path, sub_register — register access helpers used for strap / override register monitoring.
- cancel_fiber — used by kill_respawn_pkgc_fsm_fiber_on_reset to cancel the PKGC FSM fiber when resetting.

Notes and Operational Details
- HPM message handling:
  - pmsb_hpm_msgs_fiber decodes message headers and subcommands and stores fields in an in-memory map accessible through get_incoming_hpm_msg_field.
  - Waiting do-files are signaled via store_msg_data_signal_dofile (internal wake/signal mechanism) and unblocked by do_file_wait_hpm_msg_blocking.
- Power configuration propagation:
  - Two dedicated fibers (ccp_sst_pp_level_fiber and ccp_max_lp_enable_fiber) continuously watch register values or overrides and propagate the computed configuration to all ComputeModule instances.
- PKGC FSM lifecycle:
  - The PkgcFSM runs in its own fiber; kill_respawn_pkgc_fsm_fiber_on_reset ensures a deterministic FSM restart on platform resets by canceling and respawning the FSM fiber.
- Agent interface:
  - IMH exposes registration hooks and command handlers (agent_reg, agent_writable_reg, agent_do_command) for testbench agents to integrate with HPM messaging and power control.

This feature is central to coordinated message-driven test scenarios and to keeping compute-module power configuration consistent with platform straps and software overrides while ensuring the package FSM remains in a valid state across resets.