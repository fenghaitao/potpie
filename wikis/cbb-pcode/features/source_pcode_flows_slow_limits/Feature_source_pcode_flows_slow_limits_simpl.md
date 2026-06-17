Feature Name
- SIMPL (Simplified Idle Maximum Power Limit) Policy Manager

Feature Description
- This module implements management of SIMPL policies used to control slow (long-timescale) power limits for CCPs and ring frequencies. It:
  - Loads fuse-provisioned frequency/ratio limits per SIMPL policy and per CDyn level.
  - Validates limits against minimum ratios and zeroizes unused policy entries.
  - Receives and validates HPM/SIMPL messages requesting guardband or policy changes.
  - Coordinates policy changes through timers, in-flight state tracking, and hardware-commit checks.
  - Applies verified limits to hardware via the slow-limit write path and acknowledges TPM/HPM clients.
- Problem solved: provides safe, auditable transitions between predefined long-timescale power/frequency limit sets while preventing concurrent conflicting updates and ensuring hardware limits come only from validated policies (fuse-backed or vetted via HPM).

Key Classes and Functions
- Simpl::register_transactions (source/pcode/flows/slow_limits/simpl/simpl.h:54)
  - Register transaction handlers and event hooks used by the flow (fast events, timers, etc.).
- Simpl::init (header) (source/pcode/flows/slow_limits/simpl/simpl.h:56)
  - Declaration of initialization entrypoints and members.
- Simpl::init (implementation) (source/pcode/flows/slow_limits/simpl/simpl.cpp:23)
  - Loads CCP and ring frequency limits from hardware fuses for each SIMPL policy and CDyn level; validates against minimums and zeroizes unused policy slots.
- Simpl::post_reset_init (source/pcode/flows/slow_limits/simpl/simpl.h:58)
  - Handles SIMPL state recovery and re-application after a platform reset.
- Simpl::post_fw_update_init (source/pcode/flows/slow_limits/simpl/simpl.h:60)
  - Handles post-firmware-update reinitialization for SIMPL policies and ensures state consistency with firmware-provided expectations.
- Simpl::handle_hpm_simpl_msg (declaration) (source/pcode/flows/slow_limits/simpl/simpl.h:63)
  - Declaration for HPM message processing entrypoint.
- Simpl::handle_hpm_simpl_msg (implementation) (source/pcode/flows/slow_limits/simpl/simpl.cpp:80)
  - Processes incoming HPM/SIMPL messages, validates guardband/policy requests, enforces single-operation-in-flight policy and returns appropriate acknowledgements for invalid inputs.
- Simpl::get_next_simpl_policy (source/pcode/flows/slow_limits/simpl/simpl.h:65)
  - Accessor for the next/pending SIMPL policy and helper for coordinating state transitions.
- Simpl::get_ccp_simpl_limit (source/pcode/flows/slow_limits/simpl/simpl.h:67)
  - Returns stored CCP limit values for a given policy/CDyn; used by callers that need per-CCP limits.
- Simpl::get_ring_simpl_limit (source/pcode/flows/slow_limits/simpl/simpl.h:69)
  - Returns ring limit values for a given policy/CDyn.
- Simpl::get_actual_num_simpl_policies (source/pcode/flows/slow_limits/simpl/simpl.h:71)
  - Reports the actual (fuse-provided / validated) number of SIMPL policies present.
- Simpl::process_change_policy_tx (source/pcode/flows/slow_limits/simpl/simpl.h:76)
  - Transactional handler that drives a policy change: arm timers, stage limit writes, and coordinate commit/rollback semantics.
- Simpl::process_change_policy (source/pcode/flows/slow_limits/simpl/simpl.h:80)
  - Backend logic that executes the actual policy change steps when a transaction is ready to commit.
- Simpl::send_simpl_ack (source/pcode/flows/slow_limits/simpl/simpl.h:83)
  - Sends acknowledgement responses for received HPM/SIMPL messages (success/failure).
- Simpl::check_simpl_policy_applied (source/pcode/flows/slow_limits/simpl/simpl.h:86)
  - Verifies that hardware accepted/configured the requested SIMPL limits and updates internal state accordingly.

Local Interactions
- update_tpmi_simpl_status (internal status handler) is the central coordinator for applying and reporting SIMPL changes and interacts with many internal routines:
  - update_tpmi_simpl_status → process_change_policy_tx (coordinates transactional change) (inferred from call edges)
  - update_tpmi_simpl_status → process_change_policy (executes change when ready) (inferred)
  - update_tpmi_simpl_status → send_simpl_ack (acknowledges HPM clients) (inferred)
  - update_tpmi_simpl_status → check_simpl_policy_applied (verifies hardware commit) (inferred)
  - update_tpmi_simpl_status → update_tpmi_simpl_status (self-invocation for state loops) (observed)
  - update_tpmi_simpl_status → in_progress (queries whether an operation is active) (observed)
  - update_tpmi_simpl_status → is_incr_gb (checks whether the requested change is an increasing guardband) (observed)
- is_incr_gb is used broadly to gate logic and is referenced by the following (observed/inferred):
  - is_incr_gb → register_transactions
  - is_incr_gb → init (declarations and implementation)
  - is_incr_gb → post_reset_init
  - is_incr_gb → post_fw_update_init
  - is_incr_gb → handle_hpm_simpl_msg
  - is_incr_gb → send_simpl_ack
  - is_incr_gb → process_change_policy_tx
  - is_incr_gb → process_change_policy
  - is_incr_gb → check_simpl_policy_applied
  - is_incr_gb → get_next_simpl_policy
  - is_incr_gb → get_ccp_simpl_limit
  - is_incr_gb → get_ring_simpl_limit
  - is_incr_gb → get_actual_num_simpl_policies
(Each of the above edges is taken from the intra-cluster call graph; some usages are checks/conditions inside the listed functions — labeled (inferred, unverified) where the exact call site is not explicit.)

(approximate call graph)
sequenceDiagram
    participant HPM as HPM/TPMI client
    participant UTS as update_tpmi_simpl_status
    participant IS as is_incr_gb
    participant TX as process_change_policy_tx
    participant CH as process_change_policy
    participant ACK as send_simpl_ack
    participant VERIFY as check_simpl_policy_applied

    HPM->>UTS: submit SIMPL/HPM request
    UTS->>IS: is request an increase? (is_incr_gb)
    UTS->>UTS: check in_progress flag
    UTS->>TX: start transactional change (process_change_policy_tx)
    TX->>CH: commit actions (process_change_policy)
    CH->>VERIFY: validate hardware applied limits
    VERIFY->>ACK: trigger acknowledgement
    ACK->>HPM: reply

- Notes:
  - The diagram is approximate and focuses on the main transactional path. Several helper accessors (get_next_simpl_policy, get_ccp_simpl_limit, get_ring_simpl_limit, get_actual_num_simpl_policies) are frequently used by the above functions to fetch policy data (inferred, unverified in-call sites are present in the call graph).
  - update_tpmi_simpl_status may self-reinvoke for retry/timeout handling as suggested by the observed self-call edge.

External Dependencies
- Calls made by this cluster (external functions it uses):
  - write — hardware write path for slow-limit registers
  - set_simpl_limit — apply SIMPL limits to hardware (slow limit apply)
  - set_dfc_limit — (related slow-limit / DFC write helper)
  - arm_timer — used to schedule/coordinate delayed commits
  - sample_tsc — time-stamp sampling for timeouts or timing checks
  - REGISTER_FAST_EVENT_HANDLER — register fast-path event handlers
  - get_RR — read resource/ring ratios or run-time readings
  - in_progress — helper to query transactional/in-flight state
  - max — utility/helper (math)
- External callers into this cluster:
  - post_fw_update_init — invoked from platform firmware update flow to reinitialize SIMPL state
  - post_reset_init — invoked after system reset to restore SIMPL state
  - init — platform initialization calls into Simpl::init
  - handle_hpm_simpl_msg — invoked by HPM/TPMI message dispatch when a SIMPL message arrives
  - register_transactions — invoked during flow registration/bootstrap
  - get_next_simpl_policy, get_ring_simpl_limit, get_ccp_simpl_limit, get_actual_num_simpl_policies — accessors used by other components that need SIMPL policy data
  - in_progress — external components may query whether the SIMPL flow currently has an outstanding operation

Typical Initialization / Runtime Notes
- Initialization:
  - Simpl::init (implementation) loads fuse-provided CCP and ring limits per policy and per CDyn level, validates them, and prepares internal arrays. Unused policy slots are zeroized.
  - register_transactions hooks timers and fast handlers required for transactional commits and HPM message processing.
- Runtime:
  - Incoming HPM messages are handled by handle_hpm_simpl_msg which validates requests (including guardband direction checks) and triggers transactional changes through process_change_policy_tx and process_change_policy.
  - The flow ensures only one change is in-flight; it uses timers (arm_timer), time sampling (sample_tsc), and check_simpl_policy_applied to verify hardware acceptance. Acknowledgements are sent via send_simpl_ack.

Where to look next in the codebase
- Header declarations: source/pcode/flows/slow_limits/simpl/simpl.h
- Core implementation: source/pcode/flows/slow_limits/simpl/simpl.cpp

This page summarizes responsibilities and interfaces of the SIMPL manager flow to aid navigation, maintenance, and integration testing.