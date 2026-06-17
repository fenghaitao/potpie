Feature Name
- PCS turbo-ratio slow-limits (source_pcode_flows_slow_limits_pcs_limit)

Feature Description
- This feature reads the platform turbo/ratio limit (from TPMI registers) and enforces that limit as a "slow" power/performance cap on all active CCPs (Core Control Planes). It periodically executes as part of the slow-flow event loop and:
  - Applies a calculated PCS (per-core speed) ratio limit to each active CCP.
  - Removes any slow-limit restriction when the TPMI value indicates a zero limit or a disabled state.
- Problem solved: provides a single centralized enforcement point for turbo/ration caps exposed via TPMI, ensuring all active CCPs observe the same platform-level slow limit and that the cap is removed cleanly when not applicable.

Key Classes and Functions
- register_transactions (source/pcode/flows/slow_limits/pcs_limit/pcs_limit.cpp:14)
  - Registers the PCS limit transaction handler with the slow-flow event loop so the limit logic runs periodically.
- pcs_limit_tx (source/pcode/flows/slow_limits/pcs_limit/pcs_limit.cpp:21)
  - Transaction handler run by the slow-flow loop. Reads the TPMI turbo/ratio value and applies or clears slow limits for each active CCP.
- FOREACH_BIT (source/pcode/flows/slow_limits/pcs_limit/pcs_limit.cpp:39)
  - Iteration helper used to walk the mask of enabled/active CCPs and apply the calculated per-CCP PCS limit.
- register_transactions (source/pcode/flows/slow_limits/pcs_limit/pcs_limit.h:34)
  - Header declaration: void register_transactions() override;
- pcs_limit_tx (source/pcode/flows/slow_limits/pcs_limit/pcs_limit.h:39)
  - Header declaration: void pcs_limit_tx(unsigned int);

Local Interactions
- Primary transaction flow:
  - register_transactions registers the pcs_limit_tx handler with the slow-flow loop via the slow-event registration mechanism.
  - pcs_limit_tx executes periodically; it:
    - reads a TPMI register to obtain the platform turbo/ratio limit,
    - iterates enabled CCPs using FOREACH_BIT,
    - applies or clears the per-CCP PCS limit by calling the slow-limits interface (set_ccp_limit).
- Call relationships (approximate, derived from cluster call edges):
  - pcs_limit_tx → register_transactions
  - pcs_limit_tx → pcs_limit_tx
  - pcs_limit_tx → register_transactions
  - FOREACH_BIT → pcs_limit_tx
  - FOREACH_BIT → pcs_limit_tx
  - Note: the above edges are taken from the provided intra-cluster call graph. Some edges (e.g., self-calls or register/transaction registration paths) may reflect registration, scheduling, or macro-driven invocation patterns rather than direct synchronous function calls.

(approximate call graph)
- The following Mermaid sequence diagram shows the primary interactions and the most important external functions the cluster invokes. Edges marked "(inferred, unverified)" are reasonable connections inferred from typical design but not explicitly listed in the provided call edges.

```mermaid
sequenceDiagram
  participant Register as register_transactions
  participant Tx as pcs_limit_tx
  participant Foreach as FOREACH_BIT
  participant TPMI as read
  participant Limits as set_ccp_limit
  participant SlowReg as REGISTER_SLOW_EVENT_HANDLER
  participant Mask as get_all_ccp_mask

  Register->>SlowReg: register pcs_limit_tx handler (inferred, unverified)
  Note right of Register: (source/pcode/flows/.../pcs_limit.cpp:14)

  SlowReg-->>Register: registration complete (inferred, unverified)

  %% Periodic execution
  SlowReg->>Tx: invoke pcs_limit_tx (inferred, unverified)
  Note right of Tx: (source/pcode/flows/.../pcs_limit.cpp:21)

  Tx->>TPMI: read turbo/ratio value (explicit: read)
  TPMI-->>Tx: turbo limit value

  Tx->>Mask: get_all_ccp_mask (inferred, unverified)
  Mask-->>Tx: active CCP mask

  Foreach->>Tx: iterate mask and call handler (edges in provided call graph)
  Tx->>Limits: set_ccp_limit per-CCP (explicit external call)
  Limits-->>Tx: ack/set result

  %% Removal path
  Tx->>Limits: clear per-CCP limit if value==0 or disabled
```

External Dependencies
- Functions/Interfaces this cluster calls:
  - read — reads TPMI or other platform register containing the turbo/ration limit.
  - set_ccp_limit — slow-limits interface used to set or clear the PCS limit for a CCP.
  - get_all_ccp_mask — returns the mask of active/enabled CCPs for iteration.
  - REGISTER_SLOW_EVENT_HANDLER — slow-flow event registration mechanism used by register_transactions (inferred from registration behavior).
  - FOREACH_BIT — iteration macro/helper used to walk the CCP mask (also listed as an external caller entry point).
  - register_transactions — used as an entry to register the transaction(s) (appears both as an entry and as part of interactions).
- External callers into this cluster:
  - register_transactions — invoked (by higher-level initialization code) to register the PCS-limit transaction with the slow event loop.
  - FOREACH_BIT — used externally (and within) to iterate enabled CCPs; other modules may also invoke this iteration pattern and therefore interact with the same per-CCP limit interface.

Implementation Notes / Behavior Details
- When the TPMI read produces a valid non-zero turbo/ratio limit, pcs_limit_tx computes a corresponding PCS ratio limit and calls set_ccp_limit for each active CCP.
- When the TPMI value indicates zero or that the limit is disabled, the logic removes any slow-limit restriction on the affected CCPs (calls set_ccp_limit with a cleared/disabled value).
- The handler is intended to be lightweight and run at the "slow" cadence (periodic, low-frequency) to reflect infrequently-changing platform policy registers.

See also
- source/pcode/flows/slow_limits/pcs_limit/pcs_limit.cpp
- source/pcode/flows/slow_limits/pcs_limit/pcs_limit.h