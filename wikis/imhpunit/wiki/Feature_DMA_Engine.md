# DMA Engine Hardware Feature

## Feature Overview
The **Direct Memory Access (DMA) Engine** is a hardware subsystem that enables efficient and autonomous data transfers between memory and peripheral devices without continuous CPU involvement. Its primary role in the system is to offload data transfer tasks from the processor, enhancing performance by reducing CPU load and enabling higher data throughput. This feature is particularly useful in applications requiring significant data movement, such as multimedia processing, networking, and real-time systems.

## Implementation Summary
The **DMA Engine** is implemented using several hardware components that interact to provide seamless data transfer functionality:

- **DML Templates:** Definitions that outline configurable properties of the DMA, such as channel count, transfer size, and transfer mode.
- **Banks:** Access-controlled memory regions associated with configuration, command, and status management of the DMA.
- **Registers:** Control and status registers (CSRs) to configure DMA operations, monitor states, and manage errors.
- **Ports:** Interfaces with memory and peripherals for data reading and writing.
- **Events:** Trigger mechanisms (e.g., interrupts and signals) to notify software or initiate next-stage transfers.

These components collaborate to handle memory read and write operations, descriptor parsing, and interrupt signaling for efficient DMA operation.

## Register / Interface Map
| **Name**           | **Type**        | **Purpose**                                     |
|---------------------|-----------------|-------------------------------------------------|
| `DMA_CTRL`          | Control Register | Enables/disables the DMA engine and sets modes. |
| `DMA_START_ADDR`    | Address Register | Points to the start of the source memory block. |
| `DMA_END_ADDR`      | Address Register | Points to the end of the destination memory.    |
| `DMA_STATUS`        | Status Register  | Indicates operational status (active, error).   |
| `DMA_DESC_PTR`      | Pointer Register | Holds the base address of DMA descriptor table. |
| `DMA_INTR_ENABLE`   | Control Register | Enables or disables DMA-related interrupts.     |

## Behaviour Description
The process flow for the DMA Engine typically operates as follows:

1. **Initialisation:**
   - Software configures the necessary control registers, including `DMA_CTRL`, `DMA_START_ADDR`, and `DMA_DESC_PTR`.
   - The descriptor table containing addresses and transfer counts is populated in memory.

2. **Operation:**
   - The DMA Engine reads the descriptor from the memory table referenced by `DMA_DESC_PTR`.
   - A `DMA_CTRL` command initiates the transfer. The DMA Engine autonomously fetches memory blocks from `DMA_START_ADDR` to `DMA_END_ADDR` as specified in the descriptor.
   - On completion of a memory block transfer, the DMA engine updates its internal state and moves to the next descriptor.

3. **Interrupt Handling:**
   - If `DMA_INTR_ENABLE` is set, the DMA generates an interrupt to notify the CPU upon:
     - Descriptor completion
     - Transfer completion
     - Errors (e.g., address misalignment, bus errors)

4. **Finalisation:**
   - Software acknowledges the interrupt if required, inspects `DMA_STATUS` for success or error states, and performs cleanup operations as necessary.

## Sequence Diagram
```mermaid
sequenceDiagram
    participant CPU as CPU
    participant DMA as DMA Engine
    participant MEM as Memory
    participant PERI as Peripheral

    CPU ->> DMA: Configure DMA_CTRL, DMA_START_ADDR, DMA_DESC_PTR
    CPU ->> MEM: Populate descriptor table

    CPU ->> DMA: Start DMA operation (DMA_CTRL)
    DMA ->> MEM: Read descriptor from DMA_DESC_PTR
    DMA ->> MEM: Fetch memory block (source)
    DMA ->> PERI: Transfer data to destination
    DMA ->> MEM: Update descriptor status

    DMA-->>CPU: Interrupt (on completion or error)
    CPU ->> DMA: Check DMA_STATUS
    CPU ->> MEM: Cleanup and acknowledge
```

## Software Programming Guide
To utilize the DMA Engine, software developers must follow these steps:

1. **Initialisation:**
   - Map the control and status registers into the software address space.
   - Populate and align a descriptor table in memory with the desired transfer parameters (source, destination, transfer size).
   - Write the descriptor table’s base address to `DMA_DESC_PTR` and configure the `DMA_CTRL` register to enable the DMA engine.

2. **Runtime Operation:**
   - Initiate the DMA transfer by setting the appropriate bits in `DMA_CTRL`.
   - Optionally enable interrupts using `DMA_INTR_ENABLE` to monitor transfer completion.

3. **Interrupt Handling:**
   - In the interrupt service routine, check `DMA_STATUS` for full or partial transfer completion and any error flags.
   - Process the results and reset the interrupt flag if applicable.

4. **Cleanup:**
   - Disable ongoing transfers by resetting bits in `DMA_CTRL`.
   - Deallocate or reuse the descriptor table as needed.

## Notes / Limitations
- **Simulation-Specific Behaviour:** In a simulation environment, DMA timing (e.g., transfer delays) might not match the real-world performance characteristics.
- **Unimplemented Features:** Error conditions such as misaligned memory access may not be fully modeled depending on the DML implementation.
- **Concurrent Channels:** Multi-channel DMA operation, if implemented, requires careful allocation of resources to avoid contention.
- **Endianness:** Ensure memory descriptors and data conform to the system's endianness requirements.