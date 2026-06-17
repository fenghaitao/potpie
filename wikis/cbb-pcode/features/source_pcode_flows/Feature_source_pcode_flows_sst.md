Feature Name
- SST (Speed Select Technology) P-code Manager — PP/CP/BF/TF configuration flows

Feature Description
- This cluster implements the P-code-side control and runtime maintenance for Intel Speed Select Technology (SST) features. It:
  - Initializes SST state from platform straps and fuses.
  - Computes and enforces allowed Performance Profile (PP) level masks.
  - Manages enabling/disabling and locking of BF (Base Frequency) and TF (Turbo Frequency) features.
  - Handles Cooperative Power (CP) configuration and priority policy changes.
  - Updates resolved module masks per active PP level and writes required control registers.
  - Orchestrates end-of-BIOS and post-reset configuration updates to bring firmware and hardware into a consistent SST state.
- The implementation validates user/control requests against fuse masks and hardware capability, preserves lock semantics, and coordinates multi-step updates (PP, CP, PP-misc) to avoid inconsistent transient states.

Key Classes and Functions
(Each entry lists the symbol and where it is implemented)

- init (source/pcode/flows/sst/sst_manager.cpp:11)
  - Read strap and fuse values; set up initial PP level, lock status, and capability masks; program hardware registers with the initial SST state.
- post_reset_init (source/pcode/flows/sst/sst_manager.cpp:55)
  - Called after reset sequence to refresh the resolved module mask and any state that depends on reset-time information.
- update_cfgs (source/pcode/flows/sst/sst_manager.cpp:60)
  - Recomputes SST configuration masks based on hardware capabilities, fuse states and HWP status. Determines the allowed PP-level mask and disables unsupported features.
- update_sst_config_tx (source/pcode/flows/sst/sst_manager.cpp:133)
  - High-level orchestrator used after BIOS completed phase 3: ensures one-time init and then performs CP, PP, and PP-misc updates in the correct order.
- update_sst_cp_config (source/pcode/flows/sst/sst_manager.cpp:152)
  - Handles Cooperative Power (CP) enable/disable requests: validates them against fuses/HWP, updates priority type, and manages excursion/priorities as required.
- update_sst_pp_config (source/pcode/flows/sst/sst_manager.cpp:196)
  - Manages SST Performance Profile (PP) configuration: validates requested PP level transitions against allowed masks and hardware support, updates BF/TF feature state, and enforces PP locking.
- update_sst_pp_misc_config (source/pcode/flows/sst/sst_manager.cpp:327)
  - Manages miscellaneous PP-related settings (e.g., Module Turbo feature). Checks capabilities and updates internal state / hardware registers per control requests.
  - Internally invokes the other update paths to reconcile global SST settings.
- update_sst_resolved_module_mask (source/pcode/flows/sst/sst_manager.cpp:322)
  - Refreshes the current resolved module mask for the active PP level by reading the precomputed configuration array.
- get_init_sst_pp_level (declaration: source/pcode/flows/sst/sst_manager.h:18; implementation: source/pcode/flows/sst/sst_manager.cpp:312)
  - Returns the initial PP level from global configuration, validating it against fuse-enabled masks and defaulting to the lowest supported level if necessary.
- Accessors (source/pcode/flows/sst/sst_manager.h):
  - get_sst_tf_enabled (source/pcode/flows/sst/sst_manager.h:23)
  - get_sst_bf_enabled (source/pcode/flows/sst/sst_manager.h:27)
  - get_sst_resolved_module_mask (source/pcode/flows/sst/sst_manager.h:35)
  - init (override) (source/pcode/flows/sst/sst_manager.h:39)
  - update_sst_pp_config (prototype) (source/pcode/flows/sst/sst_manager.h:53)
  - These provide external access to SST state and entry points.

Local Interactions
- The cluster decomposes into three primary update paths that must be coordinated:
  - CP update (update_sst_cp_config)
  - PP update (update_sst_pp_config)
  - PP-misc update (update_sst_pp_misc_config)
- update_sst_pp_misc_config is the most central routine and invokes almost all other local functions to reconcile changes:
  - update_sst_pp_misc_config → update_cfgs
  - update_sst_pp_misc_config → update_sst_cp_config
  - update_sst_pp_misc_config → update_sst_pp_config
  - update_sst_pp_misc_config → get_init_sst_pp_level
  - update_sst_pp_misc_config → update_sst_resolved_module_mask
  - (Several of the calls above appear multiple times in the call graph because the misc update flow iterates validation and commit steps.)
- init and post_reset_init are static-checked to ensure API coverage (static_assert references). Several helper getters are used by update flows to read current state and limits.

(approximate call graph)
sequenceDiagram
    autonumber
    participant Misc as update_sst_pp_misc_config
    participant Cfg as update_cfgs
    participant CP as update_sst_cp_config
    participant PP as update_sst_pp_config
    participant InitPP as get_init_sst_pp_level
    participant Mask as update_sst_resolved_module_mask
    Misc->>Cfg: recalc masks, capabilities
    Misc->>CP: validate/commit CP changes
    Misc->>PP: validate/commit PP changes, BF/TF/lock
    Misc->>InitPP: read initial PP/defaults
    Misc->>Mask: refresh resolved module mask
    Note right of Misc: misc flow may call the others multiple times as it reconciles state

External Dependencies
- Callers into this cluster (external entry points):
  - get_sst_pp_level (external caller)
  - get_sst_resolved_module_mask
  - init (module initialization entry)
  - get_init_sst_pp_level
  - REGISTER_SLOW_EVENT_HANDLER (registered handler / cross-cutting flow)
  - get_sst_tf_enabled
  - get_sst_bf_enabled
  - get_module_turbo_enabled_changed
  - register_transactions
  - post_reset_init
- External services / functions this cluster invokes:
  - reset (platform reset facility)
  - write (hardware register write helper)
  - init (other modules' init)
  - get_SST_PP_LEVEL (read current SST PP level from platform/hardware)
  - REGISTER_SLOW_EVENT_HANDLER (for integration with event handling)
  - tstb (test/trace helpers)
  - assign_bit (bit handling utilities)
  - get_hard_turbo_disable (query BIOS/hardware hard-turbo disable fuse)
  - in_progress (transaction/progress checker)
  - set_SST_PP_LEVEL (commit PP level to hardware)
- Cross-cutting flow(s) of note:
  - REGISTER_SLOW_EVENT_HANDLER — this cluster participates in a slow-event handling flow used across the firmware to apply or replay SST configuration after certain platform events (e.g., end of BIOS, thermal events). The update_sst_config_tx routine is the primary orchestrator invoked in that lifecycle.

Notes and Implementation Considerations
- Validation vs. commit: update functions separate validation (checking fuses, masks, HWP state) from commit (writing registers, changing hardware PP level). This reduces the chance of transient inconsistent states.
- Locking semantics: PP-level locks and feature locks are honored; a request that violates a lock or fuse mask will be rejected or coerced to the supported subset.
- Defaults and resilience: get_init_sst_pp_level will fall back to the lowest fuse-supported PP level if a configured initial level is not allowed by fuses.
- Ordering: update_sst_config_tx enforces the order CP → PP → PP-misc to ensure power policy, performance level, then module-specific settings are applied consistently.

If you need a sequence of typical runtime steps (example: end-of-BIOS update, CP/PP change request, or post-reset refresh), I can provide a concise sequence showing which functions are invoked and what checks are performed at each stage.