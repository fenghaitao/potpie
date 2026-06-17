Feature Name
- source_pcode_flows_promote_demote

Feature Description
- This feature implements promote/demote flow logic used by the platform microcode (pcode) layer to make runtime decisions about core C-state demotion (C6) and L2 cache flush policies. It collects wakeup statistics, computes exponential moving averages (EMAs) of wake events, and applies calibrated thresholds to:
  - Control when to disallow L2 flushes on per-Atom (cluster / CCP) basis to avoid excessive cache churn from frequently-waking units.
  - Drive a system-wide C6 demotion policy by tracking aggregated C-state wakeups and modifying C1D policies and global performance/power hints.
- The feature is used to trade off power savings vs. wakeup/latency impact: when wakeup rates are high, the logic will relax deep-C-state demotion and/or disallow L2 flushes to keep latency/power in an acceptable region; when wakeups are low, more aggressive power savings are allowed.

Key Classes and Functions
- promote_demote_atom_l2_flush_disallow_tx (source/pcode/flows/promote_demote/promote_demote.cpp:18)
  - Calculates Atom cluster wakeup statistics, maintains per-CCP exponential moving averages for wakeups, and applies per-CCP L2 flush disallow policies. Uses thresholds/EMAs to flip per-cluster l2_flush_disallow flags to avoid frequent cache flushing for noisy clusters.
- soc_c6_demotion_policy_tx (source/pcode/flows/promote_demote/promote_demote.cpp:72)
  - Aggregates system-level C-state wakeup counts (C6-related), tracks cumulative/EMA metrics and adjusts the system C1D policy and a global C1D hint to steer platform-wide demotion behavior. Uses calibrated thresholds to favor performance or power modes.
- register_transactions (source/pcode/flows/promote_demote/promote_demote.h:37)
  - Registers transaction handlers with the pcode event/slow flow framework. In particular, installs soc_c6_demotion_policy_tx onto the slow_flows_run event. Explicitly excludes legacy Atom-only handlers while enabling system-level C6 demotion policy execution.
- get_l2_flush_disallow (source/pcode/flows/promote_demote/promote_demote.h:26)
  - Accessor: bool get_l2_flush_disallow(unsigned int ccp_id) const { return l2_flush_disallow[ccp_id]; }
- get_per_core_c6_demotion (source/pcode/flows/promote_demote/promote_demote.h:27)
  - Accessor: bool get_per_core_c6_demotion(unsigned int ccp_id) const { return per_core_c6_demotion[ccp_id]; }
- get_c1d_policy (source/pcode/flows/promote_demote/promote_demote.h:30)
  - Accessor: bool get_c1d_policy() const {return c1d_policy; }
- get_c1d_global_hint (source/pcode/flows/promote_demote/promote_demote.h:31)
  - Accessor: bool get_c1d_global_hint() const {return c1d_global_hint; }
- promote_demote_atom_l2_flush_disallow_tx (declaration) (source/pcode/flows/promote_demote/promote_demote.h:48)
  - Declaration for the Atom-cluster L2-flush disallow transaction.
- soc_c6_demotion_policy_tx (declaration) (source/pcode/flows/promote_demote/promote_demote.h:46)
  - Declaration for the system-level C6 demotion policy transaction.
- per_core_c6_demotion_tx (declaration) (source/pcode/flows/promote_demote/promote_demote.h:49)
  - Per-core/per-CCP transaction entry that coordinates per-core C6 demotion checks and forwards/aggregates to the soc-level policy.
- init (source/pcode/flows/promote_demote/promote_demote.h:35)
  - Module init hook (no-op in header: void init() override {};). Initialization of runtime state is performed elsewhere or deferred.

Local Interactions
- The core runtime coordination in this cluster is centered on the per_core_c6_demotion_tx entry point, which delegates to system policy routines and consults local policy getters.
- Observed intra-cluster call relationships:
  - per_core_c6_demotion_tx → soc_c6_demotion_policy_tx
  - per_core_c6_demotion_tx → get_c1d_policy
  - per_core_c6_demotion_tx → get_c1d_global_hint
  - per_core_c6_demotion_tx → init
  - per_core_c6_demotion_tx → register_transactions
  - per_core_c6_demotion_tx → soc_c6_demotion_policy_tx (duplicate in call graph listing)
- (approximate call graph)
  - Mermaid sequence diagram (approximate call graph):

    sequenceDiagram
      participant PerCore as per_core_c6_demotion_tx
      participant Soc as soc_c6_demotion_policy_tx
      participant GetC1D as get_c1d_policy
      participant GetHint as get_c1d_global_hint
      participant Init as init
      participant Reg as register_transactions

      PerCore->>Soc: call (aggregate/forward)
      PerCore->>GetC1D: consult current C1D policy
      PerCore->>GetHint: consult global hint
      PerCore->>Init: ensure init/ready (inferred, unverified)
      PerCore->>Reg: ensure transactions registered (inferred, unverified)
      Note right of Soc: soc-level decisions update global hint / C1D policy

- promote_demote_atom_l2_flush_disallow_tx is a parallel transaction that maintains per-Atom/CCP L2 flush disallow flags; it operates on EMAs of wakeups and sets l2_flush_disallow[ccp] accordingly. It is logically related to the soc-level policy but scoped to Atom clusters.

External Dependencies
- Functions/capabilities this cluster calls externally:
  - get_cml_cstate_wake_count_per_sec — used to read per-core or per-cluster wakeup rates (source external).
  - get_time_delta_save_last_tsc — timekeeping helper used to compute deltas between calls (external).
  - exp_moving_avg — utility to update exponential moving averages used by both Atom L2 and soc-level wake statistics.
  - get_global_ee_policy — used to read the global energy-efficiency/performance mode to select threshold sets.
  - REGISTER_SLOW_EVENT_HANDLER — framework macro / API used to register soc_c6_demotion_policy_tx with the slow_flows_run event.
  - register_transactions — module-level wiring hook that callers use to register the feature’s transaction handlers.
- External callers into this cluster:
  - register_transactions — called by the pcode registration sequence to install policy transactions.
  - init — module init path may call into this cluster (no-op in header but provided as a registration entry).
- Data exposed to other clusters:
  - get_l2_flush_disallow(unsigned int ccp_id) — other code may read per-CCP L2 flush disallow flags.
  - get_per_core_c6_demotion(unsigned int ccp_id) — other code may query whether per-core C6 demotion is currently enabled.
  - get_c1d_policy(), get_c1d_global_hint() — allow other components to observe current policy/hint state resulting from the soc-level demotion policy.

Notes, Behavior and Operational Details
- Statistics and thresholds
  - Both promote_demote_atom_l2_flush_disallow_tx and soc_c6_demotion_policy_tx maintain EMAs of wakeups so decisions are smoothed over time; the exp_moving_avg helper is used for this smoothing.
  - Thresholds and calibration values are used to decide when to disallow L2 flushes or inhibit C6 demotion. Those thresholds are selected to prefer either power savings or reduced wake latency depending on global EE policy and runtime observations.
- Registration behavior
  - register_transactions installs the system C6 demotion transaction onto the slow_flows_run path while explicitly excluding legacy/Atom-only handlers in favor of system-level handling.
- Concurrency and scope
  - L2 flush disallow decisions are per-Atom/CCP (fine-grained).
  - C6 demotion policy decisions are tracked and applied at the system level (coarse-grained) but can influence per-core/per-CCP behavior via the provided getters.

When to look at this feature
- Modify this cluster when changing how wakeup statistics are collected or smoothed (EMA logic), when retuning thresholds for power/performance trade-offs, or when altering how C-state demotion hints are propagated system-wide (C1D policy, global hints, per-CCP L2 flush controls).