Feature Name
- P-unit GVFSM (DVFS Finite State Machines for punit-fox2)

Feature Description
- This cluster implements a family of DVFS (Dynamic Voltage and Frequency Scaling) finite‑state machines that drive P-unit (punit-fox2) voltage/frequency transitions and the associated hardware register operations. The FSMs encapsulate transition phases (prepare, increment/decrement Gv/GB, write‑points download, unprepare, and completion checks), track phase responses, and perform the register reads/writes and waits required to safely change voltage/frequency states in silicon models in the Simics verification environment. The feature provides reusable base behavior and derived specializations to coordinate the complex handshake and timing sequences required by DVFS hardware.

Key Classes and Functions
- spawn_fsm_fiber (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:107)
  - Entry-point that instantiates/runs an FSM fiber (lightweight thread) for DVFS sequences. Defines common FSM lifecycle behavior and the fiber spawn mechanism.
- cpath (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:110)
  - Helper used to build register/field access paths for the DVFS register programming logic (used for reg_by_path lookups and writes).
- copy_rv_to_tv (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:114)
  - Copies runtime (RV) values into target (TV) structures used by the FSM to decide transitions.
- copy_tv_to_tv_ip (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:115)
  - Copies target values into in-progress (IP) target structures; used when preparing multi-stage transitions or issuing intermediate programming steps.
- req_wait_pmax (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:116)
  - Request/wait helper used when transitioning to Pmax conditions; integrates register programming with required waits.
- req_wait_wc_pmax_vid_up (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:117)
  - Variant of request/wait logic for worst‑case Pmax VID up transitions; encapsulates special handling for worst‑case handshake sequences.
- send_wp_download (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:118)
  - Issues a write-point (WP) download sequence to the hardware registers; orchestrates the WP staging and triggers the device-side acknowledgment.
- wait_wp_download_ack (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:119)
  - Blocks the FSM until the device acknowledges a WP download. Implements polling/timeout semantics used during the handshake.
- go_prep (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:120)
  - Drives the FSM into the prepare phase (set up target registers, assert preparation bits); an important phase before voltage changes.
- check_prep_done (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:121)
  - Polls/validates that the prepare phase has completed on hardware (reads status bits, compares expected responses).
- go_incgb (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:122)
  - Initiates a voltage/frequency increment (GB increment) phase; performs register updates and signals the hardware to step the voltage up.
- check_incgb_done (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:123)
  - Checks completion of the increment GB phase by reading status/phase response registers and deciding whether further steps are needed.
- check_stage_done (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:124)
  - Generic stage–completion checker used by multiple phases to decide progression and error handling.
- req_wait_ss_pmax_vid_up (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:125)
  - A request/wait helper specialized for steady‑state Pmax VID up transitions.
- wait_svid_decgb_done (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:126)
  - Wait helper that specifically waits for SVID (voltage tracking interface) decrement/decGB completion signals.

Notes on design and behavior:
- The file defines a base DVFSFSM class (and multiple derived flavors such as IaDvfsFsm, SaDvfsFsm — see the header comments) that centralize common state transition logic (prep, inc/dec GB, WP download, unpreparation) and expose hooks for register paths, field mappings, and phase response decoding.
- The FSMs maintain per-transition target structures (TV, IP) and provide copy helpers to safely move values between them prior to making hardware writes.
- Phase responses are tracked and cleared via small helpers (num_phase_response, clear_phase_response, phase_command — referenced via local interactions) so the FSM can detect partial completions, retries, or extended waits.

Local Interactions
- This cluster is heavily centered around the driver function is_gv_trigger which orchestrates whether and which DVFS actions should be taken. The following call relationships are present (approximate, from the intra-cluster call graph):
  - is_gv_trigger → go_wp_download
  - is_gv_trigger → go_incgb
  - is_gv_trigger → go_decgb
  - is_gv_trigger → need_to_wait_incgb_done
  - is_gv_trigger → need_to_wait_decgb_done
  - is_gv_trigger → add_dvfs_wp_regs
  - is_gv_trigger → phase_command
  - is_gv_trigger → num_phase_response
  - is_gv_trigger → clear_phase_response
  - is_gv_trigger → go_unprep
  - is_gv_trigger → go_prep
  - is_gv_trigger → need_to_wait_prep_done
  - is_gv_trigger → need_to_wait_unprep_done
  - is_gv_trigger → GTDriver (inferred, unverified)
  - is_gv_trigger → send_target_wp1 (inferred, unverified)
  - is_gv_trigger → send_target_gt1 (inferred, unverified)
  - is_gv_trigger → calculate_ebb_trim (inferred, unverified)
  - is_gv_trigger → send_target_gt2 (inferred, unverified)
  - is_gv_trigger → send_target_gt2 (appears multiple times in traces)
  - is_gv_trigger → go_incgb (appears multiple times)

(approximate call graph)
- Mermaid flowchart (approximate):
  - Note: this diagram shows only the direct/recorded call edges; some nodes/edges are inferred from the traces and labeled as such.
  - flowchart:
    is_gv_trigger --> go_wp_download
    is_gv_trigger --> go_incgb
    is_gv_trigger --> go_decgb
    is_gv_trigger --> need_to_wait_incgb_done
    is_gv_trigger --> need_to_wait_decgb_done
    is_gv_trigger --> add_dvfs_wp_regs
    is_gv_trigger --> phase_command
    is_gv_trigger --> num_phase_response
    is_gv_trigger --> clear_phase_response
    is_gv_trigger --> go_unprep
    is_gv_trigger --> go_prep
    is_gv_trigger --> need_to_wait_prep_done
    is_gv_trigger --> need_to_wait_unprep_done
    is_gv_trigger --> GTDriver[(inferred)]
    is_gv_trigger --> send_target_wp1[(inferred)]
    is_gv_trigger --> send_target_gt1[(inferred)]
    is_gv_trigger --> calculate_ebb_trim[(inferred)]
    is_gv_trigger --> send_target_gt2[(inferred)]

- Internal coordination patterns:
  - The FSMs typically sequence: go_prep → check_prep_done → (go_incgb/check_incgb_done or go_decgb/wait_svid_decgb_done) → send_wp_download → wait_wp_download_ack → go_unprep → final checks. The "need_to_wait_*" helpers are used to decide whether to block on in‑progress operations or proceed.
  - Phase-response helpers (num_phase_response, phase_command, clear_phase_response) are repeatedly consulted after issuing commands and while awaiting hardware acknowledgements.

External Dependencies
- Calls into this cluster (external callers that start DVFS work or interact with FSMs):
  - phase_ack (external) → cluster
  - create_instances → cluster
  - init → cluster
  - add_instance → cluster
  - reset_type → cluster
  - copy_tv_to_tv_ip → cluster (entry shown externally)
  - go_prep → cluster (externally callable)
  - run_busy_handle_fiber → cluster
  - cpath → cluster (also used externally)
- Calls from this cluster to external services or helpers:
  - signal_event (used to signal other simulation components)
  - init (external init hooks)
  - clear_bit (bit manipulation helper in the register abstraction)
  - wait_value_match_blocking (blocking wait helper for register values)
  - reg_by_path (register read/write lookup by path)
  - get_bit (read a bit field)
  - wait_time (time/simulation delay helper)
  - voltage (voltage model helpers)
  - add_instance (registers/objects into external registries)
  - value (generic value helper)
- Hardware/register model interactions:
  - The FSMs rely on reg_by_path/get_bit/clear_bit to read and write specific hardware register bits and to poll status fields as transitions proceed.
  - wait_value_match_blocking and wait_time implement the time and polling semantics required to model hardware response times and timeouts.

Summary / How to read the code
- Start at spawn_fsm_fiber to see how an FSM fiber is created and scheduled.
- Inspect the go_* and check_* functions (go_prep, check_prep_done, go_incgb, check_incgb_done, etc.) to understand phase sequencing and completion criteria.
- Look at send_wp_download / wait_wp_download_ack for the WP staging and acknowledgment handshake with the hardware model.
- Phase response helpers and path helpers (cpath, phase_command, num_phase_response) are central for decoding device-side responses and determining retry or continuation logic.

If you need links to specific definitions or a focused diagram for a particular transition (e.g., prep → incGB → WP download), tell me which transition and I will produce a short step‑by‑step flow mapped to the specific functions and register interactions.