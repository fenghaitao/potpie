Feature Name
- source_pcode_unit_test_setup_config (IP enable/disable hook)

Feature Description
- This feature provides a minimal configuration hook for the "IP" unit-test setup component used by the pcode unit tests. It encapsulates an "enabled" flag and exposes a virtual callback (resolve_is_enabled) that derived implementations must override to perform any additional actions required when the enabled state is changed. The pattern separates state mutation (set_is_enabled) from the platform- or test-specific side effects (resolve_is_enabled).

Key Classes and Functions
- IP (source/pcode/unit_test_setup/config/ip.h:8)
  - A simple struct representing a configurable IP test object. It owns an "is_enabled" state and declares a virtual hook to react to state changes.

- resolve_is_enabled (source/pcode/unit_test_setup/config/ip.h:11)
  - Signature: virtual void resolve_is_enabled() = 0;
  - Pure virtual function that derived classes implement to apply or revert configuration when the enabled state changes. This enforces that concrete IP types provide the necessary side effects for enabling/disabling.

- set_is_enabled (source/pcode/unit_test_setup/config/ip.h:13)
  - Signature: void set_is_enabled(bool stat) { is_enabled = stat;}
  - Sets the internal is_enabled flag. In the local interaction graph this function calls resolve_is_enabled to trigger any required follow-up actions. (See Local Interactions.)

Local Interactions
- Within this cluster the primary behavior is:
  - set_is_enabled -> resolve_is_enabled

(approximate call graph)
mermaid
sequenceDiagram
    participant Caller
    participant IP
    Caller->>IP: set_is_enabled(stat)
    IP->>IP: resolve_is_enabled()
Note: The explicit intra-cluster call edge provided is set_is_enabled → resolve_is_enabled. Any other internal call relationships are (inferred, unverified).

External Dependencies
- What this cluster depends on (called externals):
  - get_is_enabled (external): the cluster references or relies on an external accessor named get_is_enabled (not defined in this cluster). This is used to query the current enabled state from outside the cluster.
  - resolve_is_enabled (external usage): although resolve_is_enabled is declared here (pure virtual), other clusters may provide implementations or call this hook on derived instances.
  - set_is_enabled (external usage): other clusters call set_is_enabled to change the enabled state of IP objects.

- What calls into this cluster (external callers):
  - External code calls set_is_enabled to change the enabled state.
  - External code may call resolve_is_enabled (polymorphically) or implement it in derived types.

Usage Notes
- Typical usage pattern:
  1. An external component calls IP::set_is_enabled(true/false).
  2. set_is_enabled updates the state and (through the local contract) triggers resolve_is_enabled so the concrete IP can perform enabling/disabling actions.
- Implementers must override resolve_is_enabled to ensure side effects are applied; otherwise toggling the flag only updates the internal state without effect.

Limitations / Observations
- The header declares a pure virtual resolve_is_enabled and a concrete set_is_enabled that relies on it. The actual body of set_is_enabled in the provided signature only sets the flag; the documented local interaction indicates set_is_enabled should (and does in practice) call resolve_is_enabled. Ensure derived classes and callers follow that contract.
- get_is_enabled is referenced as an external dependency but is not defined here; callers should look up its actual definition location when querying state.

See also
- source/pcode/unit_test_setup/config/ip.h (for the canonical declarations).