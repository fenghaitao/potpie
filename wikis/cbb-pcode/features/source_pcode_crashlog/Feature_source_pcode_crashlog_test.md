Feature: source_pcode_crashlog_test
===================================

Feature Name
------------
CrashLogAgent test harness and dummy transactors (module::source/pcode/crashlog/test)

Feature Description
-------------------
This cluster contains unit-test scaffolding and a set of dummy transactors used to exercise the CrashLogAgent collection logic. The code provides small, deterministic implementations of platform/service hooks (time, firmware version, agent id, recipe I/O and preconditions) and multiple transactor stubs (MMIO, Stream, CoreArch, Host, IOSF Sideband, and a configurable DummyTransactor). The test verifies that the CrashLogAgent collection path completes successfully with a minimal recipe and that calls into expected transactor paths and utility hooks are exercised.

This code is not production functionality — it is a test driver and set of fakes used to validate agent logic during development.

Key Classes and Functions
-------------------------
- CrashLogAgent_GetTimeStamp (source/pcode/crashlog/test/crashlog_agent_test.cpp:7)  
  Returns a constant timestamp (0) for deterministic testing.

- CrashLogAgent_GetFirmwareVersion (source/pcode/crashlog/test/crashlog_agent_test.cpp:13)  
  Returns a fixed firmware version (0xA5A5A5A5) for tests.

- CrashLogAgent_GetAgentId (source/pcode/crashlog/test/crashlog_agent_test.cpp:19)  
  Returns agent id 0 (test stub).

- CrashLogAgent_GetPreconditionRevision (source/pcode/crashlog/test/crashlog_agent_test.cpp:26)  
  Placeholder for retrieving precondition revision; currently marked unused/asserts if called.

- CrashLogAgent_ReadRecipe (source/pcode/crashlog/test/crashlog_agent_test.cpp:35)  
  Test stub that reads a recipe from storage; returns 0 (no-op / placeholder).

- CrashLogAgent_WriteStorage (source/pcode/crashlog/test/crashlog_agent_test.cpp:42)  
  Test stub for writing data to storage; performs no operation.

- CrashLogAgent_Precondition (source/pcode/crashlog/test/crashlog_agent_test.cpp:49)  
  Stub for evaluating preconditions; currently returns undefined (placeholder).

- CrashLogAgent_IOSFSideBandTransactor (source/pcode/crashlog/test/crashlog_agent_test.cpp:113)  
  IOSF sideband transactor placeholder — returns a fixed dummy value for test transactions.

- CrashLogAgent_MMIOTransactor (source/pcode/crashlog/test/crashlog_agent_test.cpp:128)  
  MMIO transactor placeholder — echoes the element address as the returned data.

- CrashLogAgent_StreamTransactor (source/pcode/crashlog/test/crashlog_agent_test.cpp:143)  
  Stream transactor placeholder — echoes element address as data.

- CrashLogAgent_CoreArchTransactor (source/pcode/crashlog/test/crashlog_agent_test.cpp:158)  
  Core architecture transactor placeholder — echoes element address as data.

- CrashLogAgent_HostTransactor (source/pcode/crashlog/test/crashlog_agent_test.cpp:173)  
  Host transactor placeholder — echoes element address as data.

- CrashLogAgent_DummyTransactor (source/pcode/crashlog/test/crashlog_agent_test.cpp:77)  
  Configurable dummy transactor used by tests. Supports different behaviors:
  - echo: returns element address as data
  - silent: simulates a timeout / no response
  - completion/state return: can return completed/failed states or configurable payloads
  This is the primary transactor used to simulate multiple transaction outcomes.

- CrashLogAgent_GetTrackerTransactionFrame (source/pcode/crashlog/test/crashlog_agent_test.cpp:188)  
  Wrapper that delegates tracker transaction frame retrieval to the dummy transaction frame implementation.

- TEST (unit test) (source/pcode/crashlog/test/crashlog_agent_test.cpp:208)  
  Unit test case that exercises CrashLogAgent_Collect with a minimal recipe and asserts successful completion. The test invokes the small set of stubs and transactors above to validate collection logic.

Local Interactions
------------------
This cluster is primarily a single unit test invoking many of the stubs and dummy transactors. The following call relationships are present in the test driver:

- TEST → CrashLogAgent_GetTimeStamp  
- TEST → CrashLogAgent_GetFirmwareVersion  
- TEST → CrashLogAgent_GetAgentId  
- TEST → CrashLogAgent_GetPreconditionRevision  
- TEST → CrashLogAgent_ReadRecipe  
- TEST → CrashLogAgent_WriteStorage  
- TEST → CrashLogAgent_Precondition  
- TEST → CrashLogAgent_GetStaticConfigRevision (inferred, unverified)  
- TEST → CrashLogAgent_GetDieID (inferred, unverified)  
- TEST → CrashLogAgent_GetSocketID (inferred, unverified)  
- TEST → CrashLogAgent_SetVariable (inferred, unverified)  
- TEST → CrashLogAgent_DummyTransactor  
- TEST → CrashLogAgent_IOSFSideBandTransactor  
- TEST → CrashLogAgent_MMIOTransactor  
- TEST → CrashLogAgent_StreamTransactor  
- TEST → CrashLogAgent_CoreArchTransactor  
- TEST → CrashLogAgent_HostTransactor  
- TEST → CrashLogAgent_GetTrackerTransactionFrame

(approximate call graph)
Note: the graph below reflects the test's calls into the local stubs/transactors based on the recorded local interaction edges.

sequenceDiagram
    participant TEST
    participant GetTimeStamp
    participant GetFirmwareVersion
    participant GetAgentId
    participant GetPreconditionRevision
    participant ReadRecipe
    participant WriteStorage
    participant Precondition
    participant DummyTransactor
    participant IOSFSideBandTransactor
    participant MMIOTransactor
    participant StreamTransactor
    participant CoreArchTransactor
    participant HostTransactor
    participant GetTrackerTransactionFrame

    TEST->>GetTimeStamp: call
    TEST->>GetFirmwareVersion: call
    TEST->>GetAgentId: call
    TEST->>GetPreconditionRevision: call
    TEST->>ReadRecipe: call
    TEST->>WriteStorage: call
    TEST->>Precondition: call
    TEST->>DummyTransactor: call
    TEST->>IOSFSideBandTransactor: call
    TEST->>MMIOTransactor: call
    TEST->>StreamTransactor: call
    TEST->>CoreArchTransactor: call
    TEST->>HostTransactor: call
    TEST->>GetTrackerTransactionFrame: call

External Dependencies
---------------------
Incoming (callers into this cluster)
- External code under test harnesses or other tests may call into the stubs:
  - CrashLogAgent_Precondition
  - CrashLogAgent_GetTimeStamp
  - CrashLogAgent_GetSocketID
  - CrashLogAgent_GetDieID
  - CrashLogAgent_MMIOTransactor
  - CrashLogAgent_HostTransactor
  - CrashLogAgent_GetAgentId
  - CrashLogAgent_WriteStorage
  - CrashLogAgent_IOSFSideBandTransactor
  - CrashLogAgent_CoreArchTransactor

Outgoing (this cluster calls externally)
- The test driver expects or delegates to a small set of external helpers / production hooks (some are faked here):
  - init (inferred, unverified)
  - CrashLogAgent_ReadRecipe (external implementation may be used in non-test contexts)
  - CrashLogAgent_GetTrackerDummyTransactionFrame (external)
  - CrashLogAgent_MMIOTransactor (can also be external / production)
  - CrashLogAgent_HostTransactor (can also be external / production)
  - CrashLogAgent_GetAgentId (production hook)
  - value (inferred, unverified)
  - CrashLogAgent_GetFirmwareVersion (production hook)
  - CrashLogAgent_GetTrackerTransactionFrame (delegation target)
  - e (inferred, unverified)

Notes and Testing Purpose
-------------------------
- The files in this cluster are specifically intended to be used during unit testing. They implement deterministic behavior so that CrashLogAgent collection, recipe parsing, and transaction handling can be validated without relying on real hardware or complex external services.
- Many functions are placeholders and either return fixed values or assert if used in unexpected ways; they are not intended for production use.
- The DummyTransactor is the most featureful test helper and is used to simulate a variety of hardware/transaction responses (success, timeout, state returns), making it useful for exercising the agent's error handling and timeout logic.