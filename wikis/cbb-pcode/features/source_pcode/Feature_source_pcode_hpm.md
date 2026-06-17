Feature Name
- HPM (Hierarchical Power Management) Pcode interface — source_pcode_hpm

Feature Description
- This cluster implements the p-code side of Hierarchical Power Management (HPM) messaging. It provides data structures and helpers to build, validate, consume, and send HPM messages, supports extended payloads and credit-return mechanics, exposes field accessors/mutators for message fields (OPCODE, AGENT_ID, RR, PARAMETER, PAYLOADs), and hooks opcode-specific handlers into the system. The code is used to reliably marshal/unmarshal HPM frames inside p-code, manage flow-control (credits), and dispatch incoming messages to the correct per-opcode handler.

Key Classes and Functions
- init_blocking (source/pcode/hpm/hpm_api.h:201)
  - Entry code that lays out the HPM_MSG base class and the HPM_MSG_CREDIT_RTN_t derived helper used when a message must return credits. Establishes blocking/consumption semantics for messages.
- __attribute__ (source/pcode/hpm/hpm_api.h:230)
  - Implements attribute-style declarations/behaviors tied to HPM_MSG — used to attach metadata and behavior for message objects (consumption, sending, validation). (Name originates from code-level attribute handling in the header.)
- has_ext_payload (source/pcode/hpm/hpm_api.h:232)
  - Utility that detects whether a message contains an extended payload (more than the standard inline payload words).
- container (source/pcode/hpm/hpm_api.h:233)
  - Helper to access enclosing message/container structures from a member pointer (typical C idiom used in these message wrappers).
- consume (source/pcode/hpm/hpm_api.h:347)
  - Marks or processes a message as consumed; central to handling message lifecycle and deciding when credits can be returned.
- set_consumed (source/pcode/hpm/hpm_api.h:356)
  - Low-level setter to flag a message as consumed; used by message handlers and the credit-return helper.
- temp_data (source/pcode/hpm/hpm_api.h:426)
  - Backend accessor/manipulator for the temporary representation of HPM payload data. Used by higher-level getters/setters.
- is_valid (source/pcode/hpm/hpm_api.h:450)
  - Validates basic integrity of an HPM_MSG (lengths, opcode presence, basic framing), used before dispatching or consuming a message.
- is_data_valid (source/pcode/hpm/hpm_api.h:470)
  - More fine-grained validation of payload contents (e.g., payload length vs declared length).
- wait_till_valid (source/pcode/hpm/hpm_api.h:479)
  - Blocking/wait helper used when code must wait until incoming data is fully populated and validated before proceeding.
- get_OPCODE (source/pcode/hpm/hpm_api.h:501)
  - Reads the OPCODE field from an HPM message (used to select the handler).
- get_AGENT_ID (source/pcode/hpm/hpm_api.h:510)
  - Reads AGENT_ID field for routing/identification.
- get_RR (source/pcode/hpm/hpm_api.h:522)
  - Reads the RR (Return/Reply?) field from the HPM frame.
- get_PARAMETER (source/pcode/hpm/hpm_api.h:535)
  - Fetches the PARAMETER word from the HPM message header.
- get_PAYLOAD0 (source/pcode/hpm/hpm_api.h:552)
  - Accessor for the first payload word. Similar accessor patterns exist for PAYLOAD1, PAYLOAD2, ... and for extended payloads.
- HPM_MSG_CREDIT_RTN_t (implemented across the same header; referenced implicitly)
  - Helper object that encapsulates logic for sending credit-return frames when message processing is complete (especially important for flow-control in HPM).

Local Interactions
- The cluster wires opcode handlers into the HPM opcode dispatch table. The primary cross-cutting flow that visits this cluster is ADD_HPM_OPCODE_HANDLER which calls into the code below to register handlers and interact with message APIs.
- Observed intra-cluster call relationships (from static call edges):
  - ADD_HPM_OPCODE_HANDLER → __attribute__
  - ADD_HPM_OPCODE_HANDLER → process_hpm_fp_req_tx (inferred use during registration)
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_pmax_freq_limit_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_prochot_freq_limit_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_pmax_inst_pwr_controlled_freq_limit_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_p_state_stack_peci_inputs_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_reset_prep_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_cbb_ccf_frequency_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_adr_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_memclos_msg_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_b2p_exchange_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_rapl_perf_limit_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_dns_event_delivery_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_socket_thermal_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_sapm_output_epb
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_pmreq_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_hgs_update_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_in_simpl_handler
  - ADD_HPM_OPCODE_HANDLER → hpm_msg_compute_clos_config_handler
  - ADD_HPM_OPCODE_HANDLER → init
  - ADD_HPM_OPCODE_HANDLER → register_transactions (inferred)
  - ADD_HPM_OPCODE_HANDLER → process_hpm_fp_req_tx
  - ADD_HPM_OPCODE_HANDLER → hpm_opcode_default_handler
  - (Some edges above are registration-time connections; label where inference is used.)
- (approximate call graph)
  - Note: The diagram below is a simplified view showing the registration flow where opcode handlers are bound into the HPM dispatch layer and how message helpers are used. Edges reflect the provided intra-cluster calls; non-explicit flows are marked inferred.

  graph LR
    ADD_HPM_OPCODE_HANDLER --> __attribute__
    ADD_HPM_OPCODE_HANDLER --> init
    ADD_HPM_OPCODE_HANDLER --> hpm_opcode_default_handler
    ADD_HPM_OPCODE_HANDLER --> hpm_msg_pmax_freq_limit_handler
    ADD_HPM_OPCODE_HANDLER --> hpm_msg_prochot_freq_limit_handler
    ADD_HPM_OPCODE_HANDLER --> hpm_msg_in_p_state_stack_peci_inputs_handler
    ADD_HPM_OPCODE_HANDLER --> hpm_msg_in_reset_prep_handler
    ADD_HPM_OPCODE_HANDLER --> hpm_msg_in_adr_handler
    ADD_HPM_OPCODE_HANDLER --> hpm_msg_in_memclos_msg_handler
    ADD_HPM_OPCODE_HANDLER --> hpm_msg_in_rapl_perf_limit_handler
    ADD_HPM_OPCODE_HANDLER --> process_hpm_fp_req_tx
    %% Note: other handler edges present in cluster; omitted for compactness

External Dependencies
- Calls from outside this cluster (external callers into this cluster)
  - init_blocking, operator, data_high, get_data64, init, get_data_high, get_PAYLOAD2, write_data, read_data, clear_bit
  - These are the external entry points observed to call into the HPM pcode helper/handlers.
- Calls this cluster makes to external code (what this cluster depends on)
  - operator, _flow, parse_hpm_rapl_perf_limit, data_high, get_data64, init, get_data_high, get_PAYLOAD2, get_hpm_rapl_perf_limit_fivr_input_voltage, REGISTER_FAST_EVENT_HANDLER
  - The HPM code depends on utility helpers for data access, parsing helpers for certain payloads (e.g., RAPL perf limits), and event/registration APIs to bind handlers into the system.
- Cross-cutting flows
  - ADD_HPM_OPCODE_HANDLER visits this cluster to register opcode handlers and to compose the dispatch runtime for HPM messages. The HPM_MSG and HPM_MSG_CREDIT_RTN_t helpers are core to how handlers mark messages consumed and trigger credit returns.

Notes and Operational Semantics
- Message lifecycle: incoming HPM frames are validated (is_valid / is_data_valid / wait_till_valid), the opcode is read (get_OPCODE) and routed to a registered handler. Handlers call consume / set_consumed to indicate completion; credit-return objects (HPM_MSG_CREDIT_RTN_t) ensure flow-control frames are generated when required.
- Extended payloads: has_ext_payload and the PAYLOAD accessors abstract whether payload words fit directly in the canonical header vs. in external storage.
- Registration: ADD_HPM_OPCODE_HANDLER is the primary mechanism used to bind concrete opcode handlers into this HPM layer; the cluster exposes init and related helpers so registrations occur at the proper startup time.

If you need, I can expand any of the function descriptions with example call patterns or a more detailed sequence for message receive → validation → dispatch → credit return.