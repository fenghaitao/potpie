Feature Name
- source_pcode_config

Feature Description
- This cluster implements the persistent configuration and strap/boot-time configuration accessors used by the platform pcode. It provides:
  - Persistent-memory initialization routines for cold and warm resets that validate and set magic/version information for platform configuration storage.
  - Typed accessors and mutators for hardware strap fields (module disable mask, BIOS/boot straps such as FLEX_RATIO, ADR_RESUME, SST_PP_LEVEL, etc.).
  - Small helpers for global socket/die identification and IP enable/resolve interfaces.
- The feature centralizes boot-time configuration state and exposes get/set primitives used during early firmware/pcode initialization and module enablement/disablement logic.

Key Classes and Functions
- persistent_mem::init_at_cold_reset (source/pcode/config/persistent_mem.cpp:15)
  - Cold-reset initialization for persistent memory: verifies configuration region and initializes magic numbers and base state.
- persistent_mem::init_at_warm_reset (source/pcode/config/persistent_mem.cpp:41)
  - Warm-reset initialization: checks post-reset magic numbers and ensures persistent region sanity after a warm reboot.
- persistent_mem::init_at_cold_reset (declaration) (source/pcode/config/persistent_mem.h:68)
  - Header declaration of cold-reset init routine.
- persistent_mem::init_at_warm_reset (declaration) (source/pcode/config/persistent_mem.h:69)
  - Header declaration of warm-reset init routine.
- SSVDMXY_IA_MODULE_DISABLE::get_MODULE_DISABLE_MASK (source/pcode/config/straps.h:101)
  - Getter for the module-disable mask strap field; reads the appropriate bit field.
- SSVDMXY_IA_MODULE_DISABLE::set_MODULE_DISABLE_MASK (source/pcode/config/straps.h:104)
  - Setter for the module-disable mask strap field; writes the appropriate bit field.
- Example strap accessors (selected)
  - get_BMC_INIT (source/pcode/config/straps.h:50) — getter for BMC_INIT strap bit.
  - get_LEGACY (source/pcode/config/straps.h:19) — getter for LEGACY strap bit.
  - get_FRMAGENT (source/pcode/config/straps.h:22) — getter for FRMAGENT strap bit.
  - set_MLC_SET_HASH (source/pcode/config/straps.h:68) — setter for MLC_SET_HASH flag.
  - set_FLEX_RATIO (source/pcode/config/straps.h:74) — setter for FLEX_RATIO field (currently asserts / placeholder).
  - get_ADR_RESUME (source/pcode/config/straps.h:84) — getter for ADR_RESUME flag.
  - set_SST_PP_LEVEL (source/pcode/config/straps.h:94) — setter for SST_PP_LEVEL field.
- global_config::get_DIE_ID (source/pcode/config/global_config.h:74)
  - Returns the die identifier used by socket/die selection logic.
- ip::resolve_is_enabled (source/pcode/config/ip.h:25)
  - Virtual interface each IP implements to finalize enabled/disabled state at resolution time.

Local Interactions
- The cluster’s call graph concentrates on two hotspots:
  - get_SOCKET_ID acts as a consumer of multiple strap fields / identification utilities (it calls/getters such as get_DIE_ID, get_CBBISBSP, and itself).
  - set_MODULE_DISABLE_MASK is the central mutator that consults and updates many strap fields; it calls getters and setters for multiple strap fields and queries socket identity.
- Observed (approximate) call relationships (only edges present in the available call graph):
  - get_SOCKET_ID → get_DIE_ID (inferred from call edge)
  - get_SOCKET_ID → get_CBBISBSP (inferred, unverified)
  - get_SOCKET_ID → get_SOCKET_ID (recursive or re-entrant lookup)
  - set_MODULE_DISABLE_MASK → get_SOCKET_ID (multiple times)
  - set_MODULE_DISABLE_MASK → set_SOCKET_ID
  - set_MODULE_DISABLE_MASK → get_LEGACY, set_LEGACY
  - set_MODULE_DISABLE_MASK → get_FRMAGENT, set_FRMAGENT
  - set_MODULE_DISABLE_MASK → get_BIST_ENABLE, set_BIST_ENABLE
  - set_MODULE_DISABLE_MASK → get_SINGLE_DIMM_MODE, set_SINGLE_DIMM_MODE
  - set_MODULE_DISABLE_MASK → get_PARTITION_ID, set_PARTITION_ID
  - set_MODULE_DISABLE_MASK → get_BMC_INIT
  - set_MODULE_DISABLE_MASK → get_MLC_SET_HASH, set_MLC_SET_HASH
  - set_MODULE_DISABLE_MASK → get_FLEX_RATIO, set_FLEX_RATIO
  - set_MODULE_DISABLE_MASK → get_UBR_CREDIT_WA_VALUE
  - set_MODULE_DISABLE_MASK → get_MAX_LP_ENABLE, set_MAX_LP_ENABLE
  - set_MODULE_DISABLE_MASK → get_ADR_RESUME, set_ADR_RESUME
  - set_MODULE_DISABLE_MASK → get_ADR_RESUME_CORE_COUNT, set_ADR_RESUME_CORE_COUNT
  - set_MODULE_DISABLE_MASK → get_SST_PP_LEVEL

(approximate call graph)
- Mermaid sequence diagram (labels are callers/callees; edges reflect the provided call set; some nodes are grouped for readability):

```mermaid
sequenceDiagram
    participant Caller
    participant set_MODULE_DISABLE_MASK
    participant get_SOCKET_ID
    participant get_DIE_ID
    participant strap_getters_setters

    Caller->>set_MODULE_DISABLE_MASK: invoke
    set_MODULE_DISABLE_MASK->>get_SOCKET_ID: query socket id
    get_SOCKET_ID->>get_DIE_ID: query die id
    get_SOCKET_ID->>get_SOCKET_ID: (possible re-entrant)
    set_MODULE_DISABLE_MASK->>strap_getters_setters: get_LEGACY / FRMAGENT / BMC_INIT / ...
    strap_getters_setters-->>set_MODULE_DISABLE_MASK: values
    set_MODULE_DISABLE_MASK->>strap_getters_setters: set_LEGACY / set_FRMAGENT / set_* (update masks)
    strap_getters_setters-->>set_MODULE_DISABLE_MASK: acknowledgements
```

Notes:
- The cluster’s mutators (set_*) often assert or call RASSERT for unimplemented/forbidden writes (see set_FLEX_RATIO which contains RASSERT).
- Many strap accessors are thin wrappers around bit-field reads/writes (get_field / set_field).

External Dependencies
- What this cluster depends on (imports / calls to symbols outside cluster):
  - RASSERT — assertion macro used by strap setters to guard unsupported writes.
  - get_field, set_field — low-level bit-field access primitives for strap/register bit extraction and writes.
  - Register32, Register64 — register wrapper types used by strap classes and persistent storage mapping.
  - __attribute__ — compiler attributes used in declarations (e.g., for packing or alignment).
  - resolve_is_enabled / set_is_enabled — external IP enable-resolution interfaces; this cluster defines the interface (ip::resolve_is_enabled) and expect callers / implementers in other clusters.
- Who calls into this cluster (entry points / external callers):
  - External callers listed as observed entry points: get_BMC_INIT, get_SST_PP_LEVEL, get_MAX_LP_ENABLE, get_SOCKET_ID, get_PARTITION_ID, resolve_is_enabled, init_at_cold_reset, set_SST_PP_LEVEL, init_at_warm_reset, get_DIE_ID.
  - Runtime/pcode initialization paths call init_at_cold_reset / init_at_warm_reset during boot to prepare persistent config memory.
  - Module enablement/disablement and boot policy code call strap getters/setters (e.g., set_MODULE_DISABLE_MASK) to configure which modules are active.

Summary / Operational Impact
- This cluster is critical to boot-time configuration: strap reads determine hardware/firmware behavior (e.g., module disable masks, ADR resume behavior, performance profile), and persistent_mem ensures persistent configuration survives cold/warm resets.
- Changes here affect which modules are enabled, how many cores are active after ADR resume, per-socket identity logic, and persistent configuration validity after resets. Any modification must preserve bit-field definitions and the initialization magic/versioning used by persistent_mem to avoid mismatches on reboot.