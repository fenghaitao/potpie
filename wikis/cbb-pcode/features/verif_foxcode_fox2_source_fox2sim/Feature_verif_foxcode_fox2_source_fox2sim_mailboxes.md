Feature: verif_foxcode_fox2_source_fox2sim_mailboxes
==================================================

Feature Description
-------------------
This cluster implements a mailbox abstraction used by the fox2sim testbench to submit commands to simulated firmware/hardware, wait for firmware responses, and manage the lifecycle of mailbox commands. It handles:

- Enqueuing mailbox commands from clients and providing a blocking wait API for completion.
- Injecting commands into hardware registers and waiting for firmware acknowledgement.
- Retrying or failing commands that exceed configured timeouts.
- QoS/latency monitoring of command response time.
- A background dequeue fiber that drives the mailbox queue and performs clean-up.

This feature solves the problem of safely submitting and synchronously waiting for small command/response transactions to firmware while keeping the hardware register-level sequence and timing concerns encapsulated in the mailbox implementation.

Key Classes and Functions
--------------------------
- Mailbox (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:23)  
  Constructor for the Mailbox class. Initializes internal state (error/data buffers, queue bookkeeping) and spawns the background fibers that dequeue and clean up mailbox commands.

- OneMailboxCommand (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.h:14)  
  Struct representing a single mailbox request/response pair (command fields, identifier, completion flags, result/error storage, QoS meta).

- enqueue_cmd (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:54)  
  Validates that the target core is active, places a command into the mailbox queue, marks the queue non-empty, and returns a unique command identifier (cmd id). Clients call this to submit work.

- wait_cmd_blocking (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:85)  
  Blocks until the specified cmd id has been completed by the mailbox processing, then returns the command result (error code and data payload). This is the synchronous wait API for callers.

- ccp_mbx_run_single_command_blocking (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:96)  
  If the CCP mailbox queue is non-empty, executes a single command in blocking mode and returns true if a command was processed. This function is a convenience for synchronous single-command execution from the CCP path.

- dequeue_fiber (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:108)  
  The long-running fiber that loops, blocking until the mailbox queue becomes non-empty, and then takes commands off the queue and passes them to the handler. Runs in background as part of the Mailbox instance.

- cleanup (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:119)  
  Invoked on shutdown/cleanup to verify there are no pending commands remaining; warns if there are commands left unprocessed. Ensures graceful shutdown of mailbox system.

- handle_command_and_pop_blocking (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:135)  
  Core command processing routine. For the next queued command it performs register injection, triggers firmware processing, implements retry/timeouts, validates the firmware response, records results, and completes the command lifecycle including QoS/time-to-complete monitoring. After processing, it removes the command from the queue.

- inject_command_and_wait_for_firmware (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:203)  
  Low-level routine that writes command fields into the appropriate hardware registers, waits for the firmware to acknowledge/consume the command (with timeout handling), extracts returned status and data, and performs response validation and timing monitoring. Used by the higher-level handler to perform the register-level interaction.

Local Interactions (approximate call graph)
-------------------------------------------
The following call relationships summarize how functions in this cluster interact. Only relationships present in the analyzed call edges are asserted below.

- inject_command_and_wait_for_firmware → Mailbox (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:23)  
- inject_command_and_wait_for_firmware → enqueue_cmd (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:54)  
- inject_command_and_wait_for_firmware → wait_cmd_blocking (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:85)  
- inject_command_and_wait_for_firmware → ccp_mbx_run_single_command_blocking (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:96)  
- inject_command_and_wait_for_firmware → dequeue_fiber (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:108)  
- inject_command_and_wait_for_firmware → cleanup (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:119)  
- inject_command_and_wait_for_firmware → handle_command_and_pop_blocking (verif/foxcode/fox2/source/fox2sim/mailboxes/mailboxs.cpp:135)

(approximate call graph)
sequenceDiagram
    participant Caller
    Caller->>inject_command_and_wait_for_firmware: submit command / coordinate
    inject_command_and_wait_for_firmware->>Mailbox: use instance/state
    inject_command_and_wait_for_firmware->>enqueue_cmd: push command to queue
    enqueue_cmd->>dequeue_fiber: non-empty wakeup (inferred, unverified)
    dequeue_fiber->>handle_command_and_pop_blocking: pop & process
    handle_command_and_pop_blocking->>inject_command_and_wait_for_firmware: perform register-level injection (mutual/coordination)
    handle_command_and_pop_blocking->>cleanup: validate on shutdown (inferred, unverified)
    inject_command_and_wait_for_firmware->>wait_cmd_blocking: block until cmd completes
    inject_command_and_wait_for_firmware->>ccp_mbx_run_single_command_blocking: optional synchronous run

Notes:
- Some edges above are marked "(inferred, unverified)" where the code semantics imply a wakeup or interaction but the explicit call edge was not listed. The primary asserted edges are those that appear in the provided intra-cluster call graph.

External Dependencies
---------------------
This cluster both calls out to and is called by external modules:

Calls made by this cluster to external utilities and register primitives:
- wait_bit_fall_blocking — used to detect firmware acknowledgement signals on hardware register bits.
- wait_value_match_blocking — used to wait for a register value to match an expected response.
- data_reg, set_increment, get_bit — register helpers used to place and read command/data into/from register banks.
- wait_time, t — timing utilities used for timeouts, delays, and QoS measurement.
- Register — register abstraction used for low-level register reads/writes.
- simtime_t_to_pcode_cycles_string — formatting utility used for QoS/logging (convert simulation time to pcode cycles).

External callers that use this mailbox cluster (entry points into this cluster):
- Mailbox constructor — external modules create Mailbox instances to get a working mailbox.
- enqueue_cmd — called by clients to place commands into mailbox queue.
- wait_cmd_blocking — called by clients to wait for command completion synchronously.
- ccp_mbx_run_single_command_blocking — used by CCP path or other synchronous code paths to drive single mailbox commands in blocking mode.
- cleanup — invoked by higher-level shutdown/teardown logic to ensure no pending mailbox work remains.

Behavioral Notes and Operational Details
----------------------------------------
- Concurrency: Mailbox spawns fibers (dequeue_fiber) to process queue entries asynchronously. The public wait API (wait_cmd_blocking) provides synchronous blocking semantics for callers while the actual processing happens on fibers.
- Timeouts and Retries: handle_command_and_pop_blocking and inject_command_and_wait_for_firmware implement timeout detection and retry behavior. QoS/latency of replies is measured and may be logged.
- Validation: Responses from firmware are validated against expected formats/values; error codes and returned data are captured in the OneMailboxCommand result area and reported back to the waiting client.
- Cleanup: cleanup warns if the mailbox queue contains unprocessed commands at shutdown to avoid silent testbench leaks.

When to Inspect This Module
---------------------------
- If mailbox commands are not completing or hang: inspect inject_command_and_wait_for_firmware and wait_cmd_blocking for timeout paths and register waiting logic.
- If mailbox command responses are incorrect: inspect handle_command_and_pop_blocking for post-completion validation and error capture.
- If shutdown warnings report pending commands: inspect enqueue_cmd, dequeue_fiber and cleanup to see where commands remain referenced.
- If QoS latency is important: investigate timing calls and simtime_t_to_pcode_cycles_string usages in inject_command_and_wait_for_firmware / handler.

Contact / Ownership
-------------------
This page documents the mailbox simulation layer at verif/foxcode/fox2/source/fox2sim/mailboxes. For code changes or deeper questions about register semantics and firmware handshakes, consult the owners of fox2sim or the testbench hardware register abstraction.