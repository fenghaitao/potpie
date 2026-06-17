Feature Name
- CCP demote slow-limits flow (source_pcode_flows_slow_limits_ccp_demote)

Feature Description
- Implements a slow-flows transaction that enforces "demote" behavior for CCPs (Client or Compute/Carrier Processing Points). The flow inspects the current undemoted CCP mask and, for each CCP, either applies a minimum ratio throttle or removes an applied limit. This lets the system temporarily throttle selected CCPs down to a configured minimum share while leaving others unaffected. A debug flag allows the demote flow to be disabled for testing.

Key Classes and Functions
- CcpDemote::register_transactions (source/pcode/flows/slow_limits/ccp_demote/ccp_demote.cpp:15)
  - Registers the demote transaction handler so it will run on the slow-flows event (uses REGISTER_SLOW_EVENT_HANDLER). This ties the implementation into the slow_flows_run execution path.
- ccp_demote_tx (source/pcode/flows/slow_limits/ccp_demote/ccp_demote.cpp:22)
  - Implements the runtime transaction that enforces minimum-ratio throttles on demoted CCPs. Iterates CCPs and calls the slow-limits interface to set or remove CCP limits based on the undemoted mask.
- FOREACH_BIT (source/pcode/flows/slow_limits/ccp_demote/ccp_demote.cpp:35)
  - Contained loop/macro logic used by the transaction to iterate CCP bitmasks. Applies per-CCP throttling (set minimum ratio) for CCPs marked for demotion and removes limits for CCPs not demoted.
- CcpDemote::register_transactions (declaration) (source/pcode/flows/slow_limits/ccp_demote/ccp_demote.h:39)
  - Declaration of the registration method; part of the CcpDemote class interface.
- ccp_demote_tx (declaration) (source/pcode/flows/slow_limits/ccp_demote/ccp_demote.h:44)
  - Declaration of the main transaction and the debug feature flag that can disable the demote flow.

Behavior / Implementation notes
- The transaction reads the current resolved module mask and/or "undemoted" CCP mask and compares it with all CCPs to determine which must be demoted.
- For CCPs to be demoted, it enforces their minimum ratio (throttle) via the slow-limits API (set_ccp_limit).
- For CCPs not to be demoted, it removes any previously set limits so they can consume their normal share.
- A debug flag inside the CcpDemote class can disable the demotion behavior (useful for testing and debug runs).
- The flow is registered to run on the slow_flows_run event path so it executes alongside other slow-limit flows.

Local Interactions
- Calls inside this cluster (approximate, based on available edges):
  - ccp_demote_tx → register_transactions
  - ccp_demote_tx → ccp_demote_tx
  - FOREACH_BIT → ccp_demote_tx
- (approximate call graph)
  - Note: only relationships present in the supplied call edges are asserted here; any other interactions are inferred and not asserted.

(approximate call graph)
sequenceDiagram
    participant FOREACH_BIT
    participant ccp_demote_tx
    participant register_transactions

    FOREACH_BIT->>ccp_demote_tx: calls (see call edges)
    ccp_demote_tx->>register_transactions: calls (see call edges)
    ccp_demote_tx->>ccp_demote_tx: self-call (see call edges)

External Dependencies
- Functions and interfaces this cluster relies on:
  - set_ccp_limit — slow-limits interface used to apply or remove per-CCP ratio limits.
  - get_pcps_ratios — queries configured/target ratios for CCPs (used to determine min).
  - get_all_ccp_mask — enumerates all CCP identifiers as a mask.
  - get_sst_resolved_module_mask — used to discover current module/undemoted masks (resolution of which CCPs are undemoted).
  - min — standard utility used to compute minimum ratios.
  - REGISTER_SLOW_EVENT_HANDLER — registration macro/mechanism used in register_transactions to hook into slow_flows_run.
  - FOREACH_BIT — iteration helper (listed also as local; used to loop CCP bitmasks).
- External callers into this cluster:
  - register_transactions (external initialization / registration code registers the flow)
  - FOREACH_BIT (used locally and may be referenced externally for iteration helpers)

Notes and Caveats
- The supplied intra-cluster call edges show ccp_demote_tx referencing register_transactions and a self-call; the exact control-flow inside the implementation (recursion, scheduling, or re-entrancy) should be confirmed by inspecting the implementation in source/pcode/flows/slow_limits/ccp_demote/ccp_demote.cpp.
- The demote flow directly manipulates slow-limits via set_ccp_limit; callers should ensure the slow-limits subsystem is initialized before this transaction runs.