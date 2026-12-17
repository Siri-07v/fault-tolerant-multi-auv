# STAGE 2C-3: EPISTEMIC & REACHABILITY-GATED DECENTRALIZED TASK ALLOCATION — REVISED ARCHITECTURE AUDIT AND DESIGN SPECIFICATION

**Document Status:** Revised Architecture Audit and Pre-Implementation Design Specification (Design-Only Pass — Zero Source, Test, Config, or Git Changes)  
**Target Branch:** `TAAS`  
**Verified Current HEAD:** `0a0d88b82a6ef2d4b3e0e04e5582ea633372ee4c` (`docs: synchronize stage 2c-2 verification report`)  
**Prior Stage Commits on `TAAS`:**
- Stage 2C-2 implementation & test hardening: `4ecfe94e3e7ba0e3d90bf6ee7b4a9590d46762c0`
- Stage 2C-1 local task-state foundation: `aa9065dac574aa796da198136d82e0f970c82f5d`
- Stage 2B realistic communication & telemetry infrastructure: `684d406ead6d7eb7d003e266cd7380469d0c4684`
- Stage 2A ML split & single-pass CNN correction: `ccbf03a`
**SmartCom Preserved Baselines:** `main` (`f7f4b94d4920af73d39443293273c22ae5fef2d5`) and `origin/main` (`cefcc6a334db62f0d76678af076db233bcebe158`) untouched; nothing pushed (`origin/TAAS` at `684d406ead6d7eb7d003e266cd7380469d0c4684`).

> **Epistemic Tagging Legend**  
> - **[EXISTING]** — Directly verified in the committed `TAAS` (`0a0d88b`) repository.  
> - **[DESIGNED-ONLY]** — Specified in earlier Stage 2C docs (`STAGE_2C_FINAL_DESIGN.md`, `STAGE_2C_FINAL_APPROVAL_V2.md`) and not yet implemented in Python.  
> - **[REVISED FOR STAGE 2C-3]** — Revised Stage 2C-3 architecture specified in this document after resolving Issues A–E and Sections 4–8.  
> - **[DEFERRED]** — Explicitly assigned to Stage 2C-4 (`EDMC` + bounded deadlock recovery), Stage 2C-5 (`CLAIM_LEASE_TTL` fencing + multi-hop `state_sync`), Stage 2C-6/2C-7 (stress scenarios & statistical sweeps), or Stage 2D (decentralized adversarial security).

---

## 1. Executive Summary

This revision addresses all technical issues identified in the initial Stage 2C-3 design review against the verified `TAAS` (`0a0d88b`) codebase. While Stages 2C-1 and 2C-2 implemented isolated per-AMV `TaskKnowledge` structures and an oracle-free 1-hop `NeighborReachabilityRecord` monitor (`REACHABLE` / `SUSPECT` / `UNREACHABLE` and 4-state `local_connectivity_state`), downstream coordination (`consensus.py`, `cbba.py`, `symbolic_rules.py`, `simulation.py`, and `main.py`) remains globally coupled, synchronous within a single timestep, and oblivious to neighbor reachability and telemetry freshness.

**Summary of Revisions Made in This Final Pre-Implementation Pass:**
1. **Issue A — Strict Allocator/Transport Separation (Section 4):** Removed `comms_mesh` from allocator step signatures (`MieleConsensus.step_async_for_amv`, `CBBAAllocator.step_async_for_amv`). `main.py` owns `comms.deliver_envelopes` and `comms.send_message`, `AMV` owns validation/filtering into `local_coord_inbox`, and allocators operate strictly on local state + validated inbound messages and return `OutboundMessageDescriptor`s. Added an explicit **4-tier physical execution & ground-truth boundary** (`TaskSpec` geometry, `local_active_tid` + `local_task_table`, write-only physical simulator truth, local `CompletionEvent` generation) so movement, arrival, serving, and completion never read mutable global `Task.status`.
2. **Issue B — Honest `task_event` Transport Analysis (Section 5):** Audited `comms.py` (`L20–27`, `436–455`, `519–559`, `611–984`). Verified `"task_event"` traverses `CommsMesh` and `_ready_inbox` (`deliver_envelopes`) cleanly without modifying `comms.py`, while explicitly documenting that `"task_event"` is absent from `NEGOTIATION_MESSAGE_TYPES` (counted in aggregate transport stats, not `negotiation_stats`) and uses physical `raw_steps` latency rather than `MIN_DELIVERY_DELAY_STEPS`.
3. **Issue C & Point 1 — Direct-Only Verification for BOTH Miele Auction AND CBBA Indirect Winners (Sections 7 & 9):** Restricted Stage 2C-3 `"auction"`, `"outbid"`, and `"task_event"` to **1-hop direct links (`env.sender_id == payload_origin_id`)**, AND restricted Stage 2C-3 CBBA adoption strictly to **directly verifiable 1-hop information (`z_k_j in {None, i, k}`)**. Indirect third-party winners (`z_k_j == m_winner` where `m_winner not in {None, i, k}`) are explicitly **rejected/deferred** because `recovery_barrier_ts[m_winner]` may not exist for undiscovered peers and 1-hop connection to `k` cannot verify third-party freshness.
4. **Issue D & Point 4 — Startup-Uncontacted vs. Confirmed Isolation Terminology (Sections 6 & 8):** Separated absent `UNKNOWN` peers from `UNREACHABLE`, treated `STALE` strictly as a cached-payload freshness modifier, and explicitly distinguished **startup-uncontacted (`NO_PEERS_DISCOVERED` past `PARTITION_STARTUP_GRACE_STEPS`, zero-peer liveness policy — NOT confirmed partition)** from **confirmed local isolation (`ISOLATED`, all previously discovered peers `UNREACHABLE`)**, using `T_settle = 0` strictly under those two distinct conditions while preventing `t <= 12` startup stampedes.
5. **Issue E & Point 3 — Independent Per-Task Settling + Explicit Provisional Bid Withdrawal & Bounded Expiry (Section 8):** Added independent per-`(amv_id, tid)` `TaskAuctionState` records (`candidate_owner`, `candidate_price`, `candidate_coord_seq`, `candidate_expires_at`, `last_meaningful_change_ts`) **plus** explicit `"auction"(action="withdraw")` emission when switching/aborting a provisional bid and bounded soft-state provisional expiry (`PROVISIONAL_BID_TTL_STEPS = 20 > ASYNC_SETTLE_MAX_STEPS = 16`).
6. **Point 2 & Sections 4–8 — Honest Probabilistic Claim Reduction, FSM/Trust Contract, & Validator Preservation (Sections 10–15):** Removed unsupported intra-component exclusion guarantees (characterizing connected duplicate reduction as probabilistic under delay/loss with post-delivery convergence), protected `FSM_SERVING` and separated 5 duplicate categories, preserved `trust_score` from reachability/staleness, and kept all Stage 2C-1/2C-2 validator contracts intact behind `REACHABILITY_COORD_ENABLED = False`.
7. **Sequence-Number Tracking Scope Correction (Sections 7.3, 8, 9, 15):** Replaced `(origin_id, mtype)` with independent **`(origin_id, message_type, task_id)`** tracking for task-scoped messages (`"auction"`, `"outbid"`, `"task_event"`)—with `"auction"` bids and withdrawals for the same `task_id` sharing one monotonic `("auction", task_id)` TX stream—so out-of-order arrivals for Task A cannot be suppressed by unrelated Task B sequences. Explicitly defined `"cbba"` as a **complete sparse per-origin snapshot** tracked by **`(origin_id, "cbba", -1)`** snapshot sequence.
8. **CBBA Snapshot Sizing, `outbid` Origin Verification, & Confirmed Interim Decisions (Sections 7.3, 8.3, 9.1, 11.1, 15, 17):** Audited worst-case complete sparse CBBA snapshots (`1,136` bits at nominal `N=5, M=15` with widened 8b+8b chunk headers; `1,876` bits at `N=10, M=30`), proved `CBBA_MAX_BUNDLE = 5` does not guarantee fitting inside `768` bits, widened `chunk_idx`/`num_chunks` from 4 to 8 bits (`MAX_CBBA_CHUNKS = 255`, `MAX_CBBA_CHUNK_IDX = 254`) to prevent chunk-count overflow up to `N_TASKS <= 256`, raised default `CBBA_MSG_BITS = 1152`, added `CBBA_TTL_STEPS = 14` and `CBBA_CHUNK_BUFFER_TTL_STEPS = 14` after auditing strict `>` TTL expiry at Scenario 7 jitter, enforced all representable field/capacity/TTL bounds in Tier B config validation, specified bounded atomic chunk assembly + cleanup, verified `winner_id == env.sender_id` and `target_amv_id` across `consensus.py:336-351` and `main.py:387-401`, and formally recorded Decisions A, B, and C.

---

## 2. Repository State and Verification

Verified directly via read-only inspection (`git branch -vv`, `git status --short`, `git log --oneline -5`, `git rev-parse HEAD main origin/main origin/TAAS`):

- **Current Branch:** `TAAS` (`[origin/TAAS: ahead 3]`)
- **Current HEAD:** `0a0d88b82a6ef2d4b3e0e04e5582ea633372ee4c` (`docs: synchronize stage 2c-2 verification report`)
- **Ancestor Stage Commits Verified on `TAAS`:**
  - `4ecfe94e3e7ba0e3d90bf6ee7b4a9590d46762c0` — `test: harden stage 2c-2 reachability validation`
  - `aa9065dac574aa796da198136d82e0f970c82f5d` — `Stage 2C-1: add decentralized local task state foundation`
  - `684d406ead6d7eb7d003e266cd7380469d0c4684` — `Stage 2B: implement realistic communication and telemetry infrastructure`
  - `ccbf03a` — `Stage 2A: correct ML data leakage and consolidate CNN inference`
- **Preserved Reference Branches:**
  - `main`: `f7f4b94d4920af73d39443293273c22ae5fef2d5` (`[origin/main: behind 9]`)
  - `origin/main` (SmartCom baseline): `cefcc6a334db62f0d76678af076db233bcebe158`
  - `origin/TAAS`: `684d406ead6d7eb7d003e266cd7380469d0c4684` (unpushed)
- **Working Tree:** Zero modified tracked files (`git diff --stat` empty). Untracked files exist only in `TAAS_PROGRESS/` (`STAGE_2C_AUDIT_REPORT.md`, `STAGE_2C_DESIGN_REVIEW.md`, `STAGE_2C_FINAL_DESIGN.md`, `STAGE_2C_IMPLEMENTATION_APPROVAL.md`, `STAGE_2C_FINAL_APPROVAL.md`, `STAGE_2C_FINAL_APPROVAL_V2.md`, `STAGE_2C_2_AUDIT_AND_DESIGN.md`, plus this revised `STAGE_2C_3_AUDIT_AND_DESIGN.md`).

---

## 3. Existing Architecture Findings

All findings below were verified directly against `config.py`, `comms.py`, `simulation.py`, `consensus.py`, `cbba.py`, `symbolic_rules.py`, `main.py`, `physics.py`, `metrics.py`, `security/`, `tests/test_stage2c_foundation.py`, `tests/test_stage2c_reachability.py`, `tests/test_comms_model.py`, and `tests/test_comms_metrics.py`.

### 3.1 Implemented vs. Designed-Only vs. Broken Summary

| Subsystem | Current Implemented Status (`0a0d88b`) | What Is Missing or Coupled |
| :--- | :--- | :--- |
| **Stage 2B Transport (`comms.py`)** | `MessageEnvelope`, depth-aware range (`OceanEnvironment`), normalized PLP, prop/ser/proc/jitter latency, `MessageIntegrityVerifier` HMAC-SHA256, TTL expiry, typed `_ready_inbox`, `deliver_envelopes`. | Single-hop `graph.has_edge` TX gate; `NEGOTIATION_MESSAGE_TYPES` omits `"task_event"`/`"state_sync"`. |
| **Stage 2C-1 Local Task Store (`simulation.py`)** | `TaskSpec`, `CompletionEvent`, `OwnerSlot`, `TaskKnowledge`, `build_mission_manifest`, `init_local_task_knowledge`, `record_local_{claim,serving,release,completion}`, `next_task_author_seq`. | No allocator or FSM reads `local_task_table`; `derive_*` projection, slot validation, and `task_event` ingestion are not implemented yet. |
| **Stage 2C-2 Reachability (`simulation.py`)** | Strictly local 1-hop `NeighborReachabilityRecord` (`REACHABLE`, `SUSPECT`, `UNREACHABLE`), 4-state `local_connectivity_state` (`NO_PEERS_DISCOVERED`, `CONNECTED`, `DEGRADED`, `ISOLATED`), sequence continuity, EWMA, uniform 3-step residence, zero `comms.graph`/sibling access. | Downstream consumers (`consensus.py`, `cbba.py`, `symbolic_rules.py`, `main.py`) never read `neighbor_reachability`. Multi-hop `reach_vector` (`STAGE_2C_FINAL_DESIGN.md`) is `[DESIGNED-ONLY]`. |
| **Allocators (`consensus.py`, `cbba.py`)** | Legacy synchronous Miele Auction (`run_auction_round`) & CBBA (`run_cbba_round`). | Reads live global `tasks` & `amvs`; runs 6/10 same-step iterations calling `deliver_messages(t)`; circular `from main import SymbolicRuleEngine` (`cbba.py:318`); inverted CBBA loop order (`deliver -> bundle -> send`). |
| **Neuro-Symbolic Engine (`symbolic_rules.py`)** | Rules R1–R8 (`SymbolicRuleEngine`). | `main.py:334` uses **one shared singleton** with mutable `fleet_audit_strikes` and `rule_log`; R5 reads `all_amvs`; R6 reads global `amvs`/`task.waiting_time`; R7 reads true `fault_state` past `declared_fault_state`. |
| **Deadlock & Fault Overrides (`main.py`, `consensus.py`, `simulation.py`)** | Synchronous `n`-round `run_edmc`, global `[FAST PATH]` & `[IMMEDIATE RESET]` (`main.py:670-715`), greedy central `Fix 3` (`main.py:892-923`). | `compute_proposal` (`simulation.py:780-790`) maps `FSM_SERVING -> -1`; `[IMMEDIATE RESET]` renders `DEADLOCK_TIMEOUT=30` dead code; `move_toward_task` lacks an `energy <= 0.0` stop guard. |
| **Trust Monitoring (`security/trust.py`)** | `TrustScoreTracker` (`L21-98`) flags speed mismatch over `K=10` steps. | Reads global `trajectory_log`, `fsm_history`, `task_pos_history` (`main.py:1007-1010`), and mutates shared `Task.status`/`assigned_to` directly (`L80-86`). |

### 3.2 Concrete Global-State & Sync-Loop Shortcuts Requiring Decoupling

1. **Benefit Functions (`consensus.py:13-70`, `cbba.py:38-88`):** Read live global `t.status != "completed"`, `t.waiting_time` across `all_tasks`, and live `a.tasks_done` across `amvs`.
2. **Miele Auction Global Loops (`consensus.py:126-384`):** Clears `local_prices` / `local_assignments` globally from `tasks` (`L132-148`); sizes dummy tasks from `len(amvs)` (`L169`); writes `1e9` Serving locks into all peers (`L202-207`); calls `comms_mesh.graph.neighbors` inside `consensus.py` (`L265`); checks global price equality `consensus_converged` (`L306-312`); reads `other_assign` across `local_assignments` (`L339`); double-assigns shared `Task`s when `not consensus_converged` (`L364-370`).
3. **CBBA Global Loops (`cbba.py:109-444`):** Global completion/lock prep (`L118-137`); Phase 2 before Phase 1 before Phase C (`L147-395`) inside 1 timestep; circular `main` import (`L318`); global `z_snapshot` convergence check (`L398-404`); central `Task` mutation (`L409-444`).
4. **Central Dispatchers & Oracles in `main.py`:** Untyped `deliver_messages(t)` flushes non-telemetry queues (`L381, L575`); `[FAST PATH]` (`L670-692`) inspects `a.energy <= 0.0` globally; `run_edmc` + `[IMMEDIATE RESET]` (`L693-712`) bypasses `DEADLOCK_TIMEOUT`; `Fix 3` (`L892-923`) force-assigns nearest global unassigned `Task` without messages; `L836-843` computes global `consensus.mt`; `L810-819, L859-868, L944-953` screen against global `all_amvs`.
5. **AMV Global `Task` Reads (`simulation.py`):** `enter_patrol` (`L321-338`) and `_move_patrol` (`L639-661`) read global `t.status == "unassigned"`; `move_toward_task` (`L598`) and `check_task_reached` (`L701`) check `self.assigned_task.status == "completed"`; `enter_serving` (`L315`) and `tick_serving` (`L737-754`) mutate global `Task` attributes directly.

---

## 4. Revised Architecture and Component Responsibilities (Issue A Resolved)

### 4.1 Five-Stage Decoupled Coordination Pipeline

**Problem:** The prior Stage 2C-3 proposal passed `comms_mesh` into `MieleConsensus.step_async_auction_for_amv(self, amv, comms_mesh, ...)`, letting allocators pull transport envelopes directly and risking `comms_mesh.graph` coupling inside allocation code.

**Proposed Solution:** Enforce a strict unidirectional dataflow across five explicit layers inside each timestep `t`:

```mermaid
flowchart LR
    subgraph L1["1. Transport Orchestrator (main.py)"]
        DELIV["comms.deliver_envelopes(t, receiver_ids=[i], message_types=...)"]
        TX["Priority TX Dispatch (comms.graph.neighbors + comms.send_message)"]
    end

    subgraph L2["2. Per-AMV Validation & Buffer (simulation.py)"]
        INGEST["amv.ingest_coord_envelopes(envelopes, t)<br/>Check receiver, non-self, HMAC, TTL, schema, coord_seq, recovery_barrier"]
        INBOX["amv.local_coord_inbox"]
        STATE["amv.local_task_table / neighbor_reachability / neighbor_telemetry / rule_engine"]
    end

    subgraph L3["3. Pure Local Allocator Step (consensus.py / cbba.py)"]
        STEP["allocator.step_async_for_amv(amv, validated_msgs, t)<br/>ZERO comms_mesh, ZERO global tasks, ZERO sibling AMVs"]
        OUT["Return OutboundMessageDescriptor list"]
    end

    DELIV -->|"Only envelopes for AMV i"| INGEST
    INGEST --> INBOX
    INBOX -->|"validated_msgs"| STEP
    STATE <-->|"Local state only"| STEP
    STEP -->|"Descriptors (sender_id, target_id, message_type, payload, size_bits, ttl_steps)"| OUT
    OUT --> TX
```

### 4.2 Exact Interfaces and Responsibilities

1. **`main.py` (Transport & Physics Orchestrator Only):**
   - **Delivery step:** For each live `amv` (`amv.energy > 0.0`), calls `comms.deliver_envelopes(t, receiver_ids=[amv.amv_id], message_types=coord_types)`. Passes *only* `env_list` to `amv.ingest_coord_envelopes(env_list, t)`. Never calls untyped `comms.deliver_messages(t)` when `DECENTRALIZED_COORD_ENABLED=True`.
   - **Allocator invocation:** Calls `outbound = consensus.step_async_for_amv(amv, amv.drain_coord_inbox(), t)` per AMV (zero `comms`, zero `amvs`, zero `tasks` passed to allocator!).
   - **Transmission step:** `_dispatch_coord_outbound(comms, outbound_by_amv, t)` sorts outbound descriptors per `(sender_id, receiver_id)` strictly by priority (`task_event(completed)` > `task_event(serving)` > `outbid` > `task_event(released/claimed)` > `auction` > `cbba`), resolves 1-hop physical neighbors via `sorted(comms.graph.neighbors(sender_id))` when `target_id is None`, and invokes `comms.send_message(...)`.
   - **Physical Ground-Truth Tracking:** `main.py` keeps the initial `tasks` list exclusively for physics stepping (`amv.check_task_reached` arrival against target task, `amv.tick_serving` physical dwell completion), visualization, and post-hoc `metrics.py` reporting.
2. **`AMV` (`simulation.py`):**
   - **Validation & Filtering (`ingest_coord_envelopes(envelopes, t)`):** Enforces envelope receiver match (`env.receiver_id == self.amv_id`), `sender_id != self.amv_id`, HMAC integrity, TTL expiration, duplicate `message_id`, schema check, per-origin `coord_seq`, and `recovery_barrier_ts` (Section 7). Returns/stores strictly `validated_msgs`.
   - **Local Task State Mutation:** Only `AMV` mutates `self.local_task_table` (`ingest_task_event`, `commit_local_claim`, `record_local_serving`, `release_current_task_local`, `record_local_completion`), computes `build_local_epistemic_peer_view(t)`, and owns private `self.rule_engine = SymbolicRuleEngine()`.
3. **`MieleConsensus` & `CBBAAllocator` (`consensus.py`, `cbba.py`):**
   - Zero references to `comms_mesh`, `comms_mesh.graph`, global `tasks`, or peer `AMV` objects inside `step_async_for_amv`.
   - Reads/writes strictly `amv` local views and allocator index `amv.amv_id` (`local_prices[i]`, `task_auction_states[i]`, `bundles[i]`, `paths[i]`, `y[i]`, `z[i]`, `s[i]`), returning pure `OutboundMessageDescriptor` dicts:
     ```python
     @dataclass(frozen=True)
     class OutboundMessageDescriptor:
         sender_id: int
         target_id: Optional[int]  # None => 1-hop broadcast via main.py; int => unicast to target_id
         message_type: str         # "auction" | "outbid" | "task_event" | "cbba"
         payload: dict
         size_bits: int
         ttl_steps: int
     ```

**Why Appropriate:** Guarantees clean dependency inversion matching `STAGE_2C_2` AMV isolation; lets unit tests drive `step_async_for_amv` directly with synthetic messages and makes Oracle-trap (`T2`) verification airtight.  
**Limitations:** Requires `main.py` to sort `outbound` deterministically by `(amv_id, priority, message_type)` so seed reproducibility is preserved.  
**Files Affected in Future Implementation:** `main.py`, `simulation.py`, `consensus.py`, `cbba.py`, `symbolic_rules.py`.

### 4.3 Physical Execution and Local Task-State Boundary (Zero Movement/Completion Shortcuts)

**Problem:** In legacy `simulation.py`, `AMV.assigned_task` holds a direct Python pointer to a mutable global `Task` object. `move_toward_task` (`L598`) and `check_task_reached` (`L701`) read `self.assigned_task.status == "completed"`, `enter_patrol` / `_move_patrol` (`L329, L652`) read `t.status == "unassigned"`, and `enter_serving` / `tick_serving` (`L315, L738-754`) mutate global `Task` state. Leaving `self.assigned_task` in control paths would reintroduce global ownership shortcuts even if `consensus.py` avoided `tasks`.

**Proposed Four-Layer Execution Separation (When `DECENTRALIZED_COORD_ENABLED=True`):**
1. **Immutable Mission/Task Geometry (`self.task_specs: dict[int, TaskSpec]`):** Initialized once at `t=0` from `build_mission_manifest(tasks)`. Provides **static read-only geometry and metadata ONLY** (`spec.task_id`, `spec.position`, `spec.priority_weight`, `spec.arrival_order`). All kinematics (`move_toward_task`, `check_task_reached`, `_move_patrol`, `enter_patrol`) read coordinates strictly from `self.task_specs[tid].position`.
2. **Per-AMV Local Task State & Target Handle (`self.local_active_tid` + `self.local_task_table`):** AMV movement, patrol target selection, and arrival checks read **solely** `self.local_active_tid: Optional[int]` and `derive_local_task_view(self.local_task_table[tid])`. `move_toward_task` and `check_task_reached` abort or stop if `bool(self.local_task_table[tid].completions)` becomes `True` locally—**never** inspecting `Task.status`, `Task.assigned_to`, or `Task.waiting_time` on shared `Task` objects!
3. **Physical Simulation Ground Truth (`tasks` in `main.py` — Write-Only Simulator Sink):** Inside decentralized runs, the global `tasks` list acts strictly as a simulator physical record for `metrics.py` and visualization. `amv.assigned_task` is NOT read by any decentralized AMV decision/movement method (for UI/telemetry log compatibility, `main.py` updates legacy display mirrors strictly from `amv.local_active_tid` inside its own post-step logger at `L1136`/`L1173`, while ground-truth `Task[tid]` becomes `"completed"` only when a vehicle physically finishes dwell). Crucially, marking ground-truth `Task[tid].status = "completed"` in `main.py` **never mutates any other AMV's `local_task_table[tid]`**!
4. **Local Physical Arrival & `CompletionEvent` Generation (`check_task_reached` -> `tick_serving`):**
   - `check_task_reached(t)` computes Euclidean/DVL distance against `np.asarray(self.task_specs[self.local_active_tid].position)`. On arrival, it transitions `FSM_REACHING -> FSM_SERVING`, calls `self.record_local_serving(tid, t)`, records `self._serving_fault_flag = (self.fault_state != "normal")` strictly on `self` (no mutation of shared `Task`), and queues `"task_event"(status="serving")`.
   - `tick_serving(t)` decrements `self.dwell_timer` (updating `self._serving_fault_flag |= (self.fault_state != "normal")`). At `0`, it deducts energy, determines quality from `self._serving_fault_flag`, appends `tid` to `self.tasks_completed`, calls `ev = self.record_local_completion(tid, t, quality=..., completion_sig=...)` into `self.local_task_table[tid]`, clears `self.local_active_tid = None`, transitions `FSM_SERVING -> FSM_ASSIGNMENT`, queues `"task_event"(status="completed")`, and returns the completed `(tid, ev)` pair so `main.py` updates simulator physical completion logs (counting unique `tid`s once and flagging duplicate physical executions in `physical_completion_events` if another partitioned AMV already completed `tid` earlier!).

**Why Appropriate:** Closes every remaining global-Task side-channel in kinematics, patrol, serving, and completion without breaking simulator physics or post-hoc KPI accounting.  
**Files Affected:** `simulation.py`, `main.py`.

---

## 5. Message Transport Compatibility Findings (Issue B Resolved)

**Problem:** Earlier audit notes flagged that `NEGOTIATION_MESSAGE_TYPES` in `comms.py` excludes `"task_event"` and `"state_sync"`, while proposing zero edits to `comms.py`. We audited every code path in `comms.py` (`L20-27`, `436-455`, `519-559`, `611-984`) and tests (`tests/test_comms_model.py:475-505`, `tests/test_comms_metrics.py:478-525`) to verify compatibility factually.

### 5.1 Direct Answers From `comms.py` Code Inspection

1. **Can `"task_event"` currently travel through `CommsMesh` (`send_message` -> `_message_queue` -> `_ready_inbox`)?**
   - **YES.** `CommsMesh.send_message(sender_id, receiver_id, payload, current_timestep, size_bits=..., ttl_steps=..., message_type="task_event")` (`L611-814`) accepts *any* non-empty `str` for `message_type` (`L648-649`). `CommsMesh.validate_envelope` (`L532-559`) validates only that `envelope.message_type` is a non-empty `str` (`L538`) and `payload is not None` (`L555`).
2. **Does the current typed inbox accept `"task_event"`?**
   - **YES.** `self._ready_inbox` (`L80`) is `defaultdict(lambda: defaultdict(list))` keyed dynamically by `item.message_type` (`L897`). Calling `deliver_envelopes(t, message_types=("task_event", "outbid", "auction"), receiver_ids=[i])` (`L906-984`) delivers only matching types for `i` while leaving all other types buffered!
   - **Important Trap Prevented:** Untyped `deliver_messages(t)` (`message_types=None`, `L941-943`) pops ALL non-`"telemetry"` messages (`mtype != "telemetry"`), which **would swallow buffered `"task_event"`, `"auction"`, and `"cbba"` packets**. Therefore, `main.py` (`L381, L575`) MUST NOT call `deliver_messages(t)` with `message_types=None` when `DECENTRALIZED_COORD_ENABLED=True`.
3. **Are payloads validated or rejected anywhere along `comms.py`?**
   - `comms.py` checks `MessageIntegrityVerifier.verify_checksum(item.payload)` (`L877`, which supports any `dict` payload) and `item.expires_at` (`L866-869`, defaulting `_resolve_ttl_steps("task_event")` to `DEFAULT_MESSAGE_TTL_STEPS = 10` at `L455` unless `ttl_steps=config.NEGOTIATION_TTL_STEPS` is passed). `comms.py` does NOT inspect payload semantics—receiver-side schema validation in `AMV` is therefore mandatory.
4. **Would Stage 2C-3 require changing `comms.py`, or what happens if `comms.py` stays untouched?**
   - **Functional transport (`send_message`, `MessageEnvelope`, HMAC, TTL, typed `deliver_envelopes`) works WITHOUT editing `comms.py`.**
   - **However, `comms.py` exhibits four exact type-coupled behaviors for `"task_event"` if `comms.py` remains untouched:**
     1. *Statistics bucket (`L20-27`, `L632-637`):* `NEGOTIATION_MESSAGE_TYPES = frozenset({"auction", "outbid", "edmc", "deadlock_alert", "cbba", "pause_rank"})`. Because `"task_event"` is NOT in this set, `"task_event"` counts in aggregate `messages_offered` / `messages_received` / `messages_consumed` / `offered_bits` / `drop_reasons`, **NOT** inside `comms.negotiation_stats` (`negotiation_delivery` in `metrics.py`).
     2. *Latency clamping (`L519-529`):* `compute_delivery_timestep` applies `NEGOTIATION_DELAY_ENABLED=False -> 0 delay` and `MIN_DELIVERY_DELAY_STEPS` ONLY to `("auction", "pause_rank", "edmc", "cbba")` (verified by `tests/test_comms_model.py:484-495`!). `"task_event"` ALWAYS receives physical `raw_steps = ceil(total_latency_ms / TIMESTEP_DURATION_MS)` (identical to `"outbid"` and `"deadlock_alert"`!).
     3. *Priority & Legacy Retry (`L689-696`, `L822-829`):* Only `("deadlock_alert", "outbid", "edmc")` or `payload.get("message_priority") == "critical"` receive `priority_rank = 0` sorting and legacy 2-attempt retry (`UNIFORM_RETRIES_ENABLED=False`). Setting `message_priority="critical"` on `"task_event"` (or leaving it unset when `UNIFORM_RETRIES_ENABLED=True`) controls retry parity explicitly.
     4. *Size & TTL Defaults (`L436-455`):* Always pass explicit `size_bits=config.TASK_EVENT_MSG_BITS` (`512`) and `ttl_steps=config.NEGOTIATION_TTL_STEPS` (`10`) at the call site.
5. **Decision (Preserving Stage 2B `comms.py` Untouched vs. Updating `NEGOTIATION_MESSAGE_TYPES`):**
   - **Keep `comms.py` 100% untouched in Stage 2C-3** (preserving all Stage 2B baselines and `tests/test_comms_*.py`), passing `message_type="task_event"`, `size_bits=config.TASK_EVENT_MSG_BITS`, and `ttl_steps=config.NEGOTIATION_TTL_STEPS` explicitly. Document openly in metrics that `"task_event"` overhead is measured via `CommsMesh` aggregate bit/count stats (and Stage 2C per-type breakdown in `main.py` dispatch counters), while Stage 2C-6/2C-7 (`metrics.py` extension) can optionally add `"task_event"`/`"state_sync"` dedicated telemetry/sync sub-counters if desired without altering Stage 2B transport mechanics. *(Alternative rejected: reusing `"outbid"` to smuggle `"claimed"`/`"serving"`/`"completed"` would overload `"outbid"` semantics and force legacy 2-attempt retry asymmetry even on routine claims.)*

---

## 6. Revised Peer Epistemic Model (Issue D Resolved)

**Problem:** The initial proposal loosely grouped `(or Absent)` into `LOCAL_PARTITIONED` / `UNREACHABLE` and risked treating `NO_PEERS_DISCOVERED` as solo-commit at `t = 1` before initial telemetry flights could arrive.

### 6.1 Exact Five-Concept Classification Model

Verified directly against Stage 2C-2 (`simulation.py:997-1155`): a peer `j` **only** enters `self.neighbor_reachability` upon delivery of at least one valid monotonic telemetry packet (`seq_num >= 1`, `on_valid_telemetry_liveness`, `L998`), and once discovered is retained permanently in `neighbor_reachability`. Therefore:

| Local State / Modifier | Entry & Exact Predicate | Epistemic Meaning | Coordination & Safety Rule in Stage 2C-3 |
| :--- | :--- | :--- | :--- |
| **`UNKNOWN / UNDISCOVERED`** | `j not in self.neighbor_reachability` | AMV has **never** received valid telemetry from `j`. Could be out-of-range, delayed in initial transit (`t <= PARTITION_STARTUP_GRACE_STEPS`), or absent from mission area. | **Cannot** be classified `UNREACHABLE` or `LOCAL_PARTITIONED`. Does **not** enter `local_component_est`, balance averages, `R5`/`R6`/`R7`, or claim preemption. |
| **`REACHABLE` + `FRESH` (`LIVE_FRESH`)** | `reach[j].state == "REACHABLE"` AND `tel[j]` present AND `age <= TELEMETRY_STALENESS_WINDOW` | Direct link recently delivered a packet **and** cached kinematics/availability/fault are recent ($\le 10$ steps old). | Full participation: included in `local_component_est`, workload balance (`tasks_done`), `R6` yield check, `R7` local health audit, `R5` collision check, and minimum EWMA scaling. |
| **`REACHABLE` + `STALE` (`LIVE_STALE`)** | `reach[j].state == "REACHABLE"` AND (`tel[j]` missing OR `age > TELEMETRY_STALENESS_WINDOW`) | **Modifier on `REACHABLE`, NOT a separate link state.** A valid packet arrived recently (`liveness` refreshed), **but** its payload timestamp exceeded `10` steps (`age > 10`) so kinematic cache was preserved un-overwritten. | Included in `local_component_est` (peers are reachable); existing `OwnerSlot` claims stay protected; **excluded** from `compute_benefit` workload average, `R6`, and `R7` so stale telemetry never misleads bidding/safety! |
| **`SUSPECT` (`DEGRADED_UNCERTAIN`)** | `reach[j].state == "SUSPECT"` (`8..17` silent steps) | Previously discovered link experiencing bursty packet loss or temporary obstruction. **Never implies failure or malice.** | Remains inside `local_component_est`; triggers `+ASYNC_SETTLE_SUSPECT_BONUS_STEPS` cautious settling expansion; existing `OwnerSlot`s remain **protected**; excluded from optimistic `R6`/`R7`/balance. |
| **`UNREACHABLE` (`LOCAL_PARTITIONED`)** | `reach[j].state == "UNREACHABLE"` (`>= 18` silent steps) | Previously discovered peer silent beyond `REACHABILITY_UNREACHABLE_STEPS`. Local partition inference only—**not** proof of vehicle death or global partition. | Excluded from `local_component_est`, active `T_settle` waiting, `R6`, `R7`, and balance. Peer's *existing* `OwnerSlot` claims in `local_task_table` remain undisturbed until Stage 2C-5 adds lease fencing; locally unassigned tasks stay bid-eligible! |

### 6.2 Startup Isolation Terminology and Unknown-Peer Policy

1. **When does a peer enter/leave the known-peer set?** Enters solely on first accepted telemetry packet (`on_valid_telemetry_liveness`); retained for mission lifetime so "lost contact" (`UNREACHABLE`) is never confused with "never heard" (`UNKNOWN`).
2. **How does local partition detection handle `UNKNOWN` peers?** Both `is_locally_partitioned()` (`any(r.state == "UNREACHABLE")`) and `is_locally_isolated()` (`local_connectivity_state == "ISOLATED"`) ignore `UNKNOWN` peers cleanly (`simulation.py:1107-1155`).
3. **Strict Distinction Between Startup-Uncontacted vs. Partitioned vs. Confirmed Isolated:**
   - **`NO_PEERS_DISCOVERED` within startup grace (`t <= PARTITION_STARTUP_GRACE_STEPS`, `startup_isolated == False`):** Initial discovery window; peer telemetry may still be in flight (`4–8` steps). **Not isolated, not partitioned.** Setting `T_settle = 0` here would cause simultaneous `t=1` blind commits; therefore, conservative initial `base_settle` is enforced.
   - **`NO_PEERS_DISCOVERED` past startup grace (`t > PARTITION_STARTUP_GRACE_STEPS`, `startup_isolated == True`):** **Startup-uncontacted (zero-peer) mode.** The AMV has *never* observed any peer telemetry since startup (`is_locally_partitioned() == False`, `is_locally_isolated() == False`). **Must NEVER be described as having a confirmed network partition**, because no prior peer relationship existed to disconnect! Stage 2C-3 allows `T_settle = 0` here strictly as a bounded-startup liveness policy for initially orphaned/solo deployments.
   - **Previously discovered peers with some `UNREACHABLE` and some `REACHABLE`/`SUSPECT` (`DEGRADED`, `is_locally_partitioned() == True`, `is_locally_isolated() == False`):** Partial local disconnection inferred. Because active neighbors remain reachable, **`T_settle > 0` MUST remain active** (`0` is prohibited!) to avoid intra-component contention.
   - **All previously discovered peers `UNREACHABLE` (`ISOLATED`, `is_locally_isolated() == True`):** **Confirmed local isolation** (locally inferred full partition from all known teammates beyond `REACHABILITY_UNREACHABLE_STEPS = 18`). Only in this state does `T_settle = 0` activate due to observed loss of prior fleet connectivity—still qualified honestly as a local observation heuristic over silence thresholds rather than global graph proof.

---

## 7. Revised Recovery and Message Freshness Model (Issue C Resolved)

### 7.1 Problem With Unqualified Relayed Recovery Barriers
Suppose AMV-0 sends bid $B_0$ at $t = 10$, moves out of AMV-2's range, AMV-1 relays $B_0$ at $t = 45$ after link `(1, 2)` heals (`recovery_barrier_ts[1] = 44`) while `(0, 2)` has never healed (or AMV-0 died long ago). Because Stage 2C-2 only tracks **1-hop** `neighbor_reachability` (zero multi-hop `path_mask` / `origin_ts` distance vector), AMV-2 has **no way to know** whether AMV-0 is alive 2 hops away or partitioned, and AMV-1's recovery timestamp (`44`) does **not** prove AMV-0's bid $B_0$ (`created_at = 10`) is current! Moreover, under `TX_SERIALIZATION_DELAY_ENABLED=True` at `600 m` (`L_max,1 = 7..8` steps), a 2-hop relay spans `14–16` steps, violating `NEGOTIATION_TTL_STEPS = 10` if original creation age is checked.

### 7.2 Architectural Decision: Strictly 1-Hop Direct Coordination in Stage 2C-3 (Defer Multi-Hop Relaying to 2C-4/2C-5)

- **Proposed Decision:** In Stage 2C-3, **`"auction"`, `"outbid"`, and `"task_event"` operate strictly over 1-hop direct links (`env.sender_id == payload_origin_id`, zero multi-hop relay forwarding).** Bounded multi-hop relaying and distance-vector component discovery (`reach_vector` + `origin_ts` + `state_sync` pagination) remain explicitly deferred to Stages 2C-4 / 2C-5 where multi-hop topology freshness is defined.
- **Why This Solution Is Appropriate:**
  1. Guarantees `origin_id == env.sender_id` unconditionally for `"auction"`, `"outbid"`, and `"task_event"`, making `recovery_barrier_ts[origin_id]` mathematically exact: the sender recovering at step `t_rec` *is* the originator recovering!
  2. Guarantees worst-case latency (`L_max,1 <= 7..8`) stays cleanly inside `NEGOTIATION_TTL_STEPS = 10`.
  3. Prevents `MAX_MESSAGES_PER_LINK = 5` forwarding storms when `N = 5..10`.
  4. Keeps Stage 2C-3 sharply focused and testable as a clean unit before Stage 2C-4/2C-5 add multi-hop propagation.
- **Limitation Accepted:** In a multi-hop topology (e.g., `0 - 1 - 2` where `0` and `2` are > `600 m` apart), AMV-0 and AMV-2 behave toward each other as disconnected across `"auction"`/`"task_event"` in Stage 2C-3 until within 1-hop range or until Stage 2C-4/2C-5 adds multi-hop `reach_vector` / `state_sync` forwarding. (For the `CBBAAllocator` baseline, direct 1-hop CBBA exchange similarly restricts adoption strictly to directly verifiable neighbor information—see Step 7 and Section 9.)

### 7.3 Exact 7-Step Validation & Recovery Barrier Specification (`AMV.ingest_coord_envelopes`)

Every envelope `env` arriving at `AMV i` (`receiver_ids=[i]`) must pass ALL steps in exact order before entering `self.local_coord_inbox`:

1. **Envelope Ownership & Non-Self Check:** Require `env.receiver_id == self.amv_id`, `isinstance(env.payload, dict)`, `payload.get("type") == env.message_type`, and `env.sender_id != self.amv_id`.
2. **Envelope Integrity & TTL Expiration:** Verify `MessageIntegrityVerifier.verify_checksum(payload)` (`True`) and when `MESSAGE_TTL_ENABLED=True` verify `env.expires_at is None or current_t <= env.expires_at`.
3. **Envelope Message-ID Deduplication:** Reject if `env.message_id in self._seen_coord_message_ids`; otherwise record upon acceptance.
4. **Origin Identity, `outbid` Schema Verification, & No-Relay Check (`"auction"`, `"outbid"`, `"task_event"`, `"cbba"`):**
   - **Verified Legacy & Stage 2C-3 `"outbid"` Origin Semantics (`consensus.py:336-351`, `main.py:387-401`, `tests/test_comms_*.py`):**
     - **Transmitting AMV:** In `consensus.py:336-346`, the winning challenger `amv` (`bid > other_bid`) directly constructs the `"outbid"` dict and calls `comms_mesh.send_message(amv.amv_id, existing_assigned_amv_id, payload, current_timestep)`. Thus, the transmitting vehicle `env.sender_id` is always the winning challenger `amv.amv_id`.
     - **What `winner_id` represents & invariant check:** `payload["winner_id"]` is always set to `amv.amv_id` (the winning challenger). Across every production path (`consensus.py:338-343`) and communication test (`test_comms_metrics.py`, `test_comms_model.py`, `test_telemetry_pipeline.py`), `winner_id == env.sender_id` holds unconditionally; third-party `"outbid"` forwarding never occurs.
     - **What `target_amv_id` represents:** Legacy `consensus.py:338-343` payloads (`{"type": "outbid", "task_id": tid, "winner_id": amv.amv_id, "bid_value": bid}`) omit `"target_amv_id"` and rely on `env.receiver_id == existing_assigned_amv_id` (`main.py:387-401`). Stage 2C-3 outbound `"outbid"` descriptors explicitly add `"target_amv_id": existing_owner_id`, `"coord_seq": ...`, `"created_at": current_t`. On receive, Step 1 enforces `env.receiver_id == self.amv_id`, Step 4 enforces **`origin_id = payload.get("winner_id") == env.sender_id`**, and schema/handler checks enforce `payload.get("target_amv_id") in (None, self.amv_id)` so both explicit-target Stage 2C-3 frames and target-free legacy schema frames validate cleanly without allowing misrouted cancellation.
   - Identify origin: `origin_id = payload.get("winner_id") if mtype == "outbid" else payload.get("amv_id")`.
   - Enforce direct-neighbor origin match: reject (`"relayed_not_permitted_stage2c3"`) if `origin_id is None` or `origin_id != env.sender_id` or `payload.get("hop_count", 0) != 0` or `origin_id == self.amv_id`.
   - For `"outbid"`, also require finite `bid_value` (`float`), valid `task_id`, and `payload.get("target_amv_id") in (None, self.amv_id)`.
5. **Monotonic Sequence Tracking Scope (`coord_seq`) & Schema Validation:**
   - **Data Structures (`AMV` in `simulation.py`):**
     - **TX side:** `self._coord_seq_tx: dict[tuple[str, int], int]` keyed by `(msg_type, task_id)` for task-scoped messages, and `("cbba", -1)` for CBBA snapshots (`next_coord_seq_tx(msg_type, tid_or_minus1)` increments by `+1`).
     - **RX side:** `self._last_coord_seq_rx: dict[tuple[int, str, int], int]` keyed by `(origin_id, msg_type, task_id_or_minus1)`.
   - **Task-Scoped Messages (`"auction"`, `"outbid"`, `"task_event"`):**
     - Require `coord_seq` int `>= 1`, finite numeric fields (`normalize_float` on `bid_value`), `created_at` int in `[0, current_t]`, and `task_id in self.local_task_table`.
     - **Shared Bid/Withdraw Stream per Task:** Both `"auction"(action="bid", task_id=tid)` AND `"auction"(action="withdraw", task_id=tid)` MUST draw from the same AMV TX counter `next_coord_seq_tx("auction", tid)` so bids and withdrawals on `tid` form a single strict total order.
     - **Independent Per-Task RX Watermark:** Compare strictly against `key = (origin_id, mtype, tid)`: reject (`"out_of_order_coord_seq"`) if `coord_seq <= self._last_coord_seq_rx.get((origin_id, mtype, tid), 0)`. **Prevents cross-task suppression:** Task B (`coord_seq=2` on `(0, mtype, B)`) arriving before Task A (`coord_seq=1` on `(0, mtype, A)`) leaves `(0, mtype, A)` at `0`, so Task A's bid or `task_event(completed)` (`seq=1`) is cleanly accepted!
     - Same-task ordering stays strict: if an AMV receives `"auction"(action="withdraw", task_id=A, coord_seq=2)` and later receives delayed `"auction"(action="bid", task_id=A, coord_seq=1)` (or receives `"withdraw", coord_seq=2` after a newer `"bid", coord_seq=3`), the older frame is rejected immediately at Step 5.
     - Update `self._last_coord_seq_rx[key] = coord_seq` ONLY after Steps 6–7 also succeed (so a `"stale_pre_recovery"` frame dropped in Step 6 never pollutes the sequence watermark, except where invalid frames are already rejected).
   - **Fleet-Wide CBBA Snapshots (`"cbba"` — Complete Versioned Sparse Snapshot, Field Limits, TTL Margin, & Atomic Chunk Assembly):**
     - Each `"cbba"` transmission is defined strictly as a **complete versioned snapshot** of origin `k`'s current allocation vectors `(y[k], z[k], s[k])` at creation time (sparse serialization of all active `(tid, y_k, z_k)` entries where `z_k[tid] is not None`, plus `s[k]`; any non-completed task omitted from `z_recv` represents `(z_k[tid]=None, y_k[tid]=0.0)` in snapshot `coord_seq`—**not** a partial incremental patch).
     - **Field-Level Bit Budget, Overflow Analysis & Widening (`config.py:292`, `cbba.py`):**
       - *Prior 4-bit chunk header limitation:* `4`-bit `num_chunks` (`max = 15`) and `4`-bit `chunk_idx` (`0..14`) can silently overflow across intended fleet/task ranges—for instance, even at `CBBA_MSG_BITS = 1152`, `N_AMVS = 16` allows only `11` entries/chunk ($15 \times 11 = 165 < 256$ tasks expressible by `8`-bit `task_id`), and `N_AMVS = 5` allows $15 \times 15 = 225 < 256$. **Therefore, widen `chunk_idx` and `num_chunks` from 4 bits each to `8` bits each (`16`-bit `chunk_meta`: `MAX_CBBA_CHUNKS = 255`, `MAX_CBBA_CHUNK_IDX = 254`).**
       - *Widened envelope & fixed CBBA framing overhead (per packet):* `64` bits `MessageEnvelope` wire header (`type` 4b, `src` 4b, `dst` 4b, `env_seq` 20b, `sent_at` 16b, `ttl` 8b, `flags` 8b) + `4` bits `amv_id` (`0..15`) + `16` bits `timestamp` + `16` bits `created_at` + `16` bits `snapshot_seq` (`coord_seq`) + **`16` bits `chunk_meta` (`chunk_idx` 8b + `num_chunks` 8b)** + `8` bits `entry_count` + `16 * N_AMVS` bits `s[k]` array + `256` bits SHA-256 HMAC = **`396 + 16 * N_AMVS` bits fixed** (**`476` bits** at `N_AMVS = 5`; **`556` bits** at `N_AMVS = 10`; **`652` bits** at `N_AMVS = 16`).
       - *Per active `(tid, y_k[tid], z_k[tid])` entry cost:* `8` bits `task_id` (`0..255`) + `32` bits `float32 bid` + `4` bits `winner_id` (`0..15`, `N_AMVS <= 16`) = **`44` bits/entry**.
       - *Why `CBBA_MAX_BUNDLE = 5` does NOT bound snapshot size:* `CBBA_MAX_BUNDLE = 5` caps only `k`'s *own* bundle (`z_k[tid] == k`), NOT peer winning entries inside `(y[k], z[k])`. Fleet-wide active entries reach up to $\min(N_{\text{TASKS}}, N_{\text{AMVS}} \times \text{CBBA\_MAX\_BUNDLE})$: **`15` entries** at `N=5, M=15` $\rightarrow$ **`476 + 15 * 44 = 1,136` bits**, and **`30` entries** at `N=10, M=30` $\rightarrow$ **`556 + 30 * 44 = 1,876` bits**. Legacy `768` bits fits only `(768 - 476) // 44 = 6` entries at `N=5` and `4` entries at `N=10`—violating complete-snapshot framing!
       - *Representable field limits (enforced in Tier B `validate_stage2c_config()` and serializer assertions — zero wrap-around):*
         1. Max chunk count: `255` (`1 <= num_chunks <= 255`).
         2. Max chunk index: `254` (`0 <= chunk_idx < num_chunks <= 255`; 8-bit unsigned max `255`).
         3. Max AMV ID (`4`-bit `amv_id` & `winner_id`): `15` (`1 <= N_AMVS <= 16`).
         4. Max Task ID (`8`-bit `task_id`): `255` (`1 <= N_TASKS <= 256`; if `DYNAMIC_TASK_RESPAWN=True`, runtime/config must keep cumulative spawned `task_id <= 255`, or raise explicit `ValueError` rather than overflowing).
         5. Max supported fleet/task capacity under `CBBA_MSG_BITS`: `entries_per_chunk = (CBBA_MSG_BITS - (396 + 16 * N_AMVS)) // 44 >= 1`, and worst-case `required_chunks = ceil(min(N_TASKS, N_AMVS * CBBA_MAX_BUNDLE) / entries_per_chunk) <= 255` (at `N=16, CBBA_MSG_BITS=1152`, `entries_per_chunk = 11`, covering `255 * 11 = 2,805 >> 256` tasks).
     - **TTL Boundary Semantics Audit & Safe CBBA TTL (`comms.py:739-741, 865-875`, `CBBA_TTL_STEPS = 14`):**
       - *Exact Stage 2B behavior:* `CommsMesh.send_message` (`L739-741`) sets `expires_at = current_timestep + resolved_ttl` (`NEGOTIATION_TTL_STEPS = 10` at `L454` unless `ttl_steps` is passed at `L446-450`). `CommsMesh._advance_ready_queue` (`L868`) expires packets strictly when **`current_timestep > item.expires_at`**, and `ingest_coord_envelopes` Step 2 accepts `current_t <= env.expires_at`. Therefore, a packet arriving in **exactly `10` steps (`delivery_at == expires_at == t_0 + 10`) IS accepted** if delivered and consumed on step `t_0 + 10`.
       - *Why `NEGOTIATION_TTL_STEPS = 10` is nevertheless unsafe for `1152`-bit CBBA:* Using Stage 2B's exact 1-hop ocean delay bound (`config.py:301-319`: `600 m / min(1467.0, 1500.0) = 408.998 ms` prop + `1152/2400 = 480.0 ms` ser + `10.0 ms` proc = `898.998 ms` $\rightarrow 9$ steps at `0` jitter), **`COMM_JITTER_MS = 100` reaches `10` steps (`0` slack: a 1-step scheduling delay expires it)**, and **Scenario 7's `COMM_JITTER_MS = 200 ms` reaches `1098.998 ms` = `11` steps (`> 10` $\rightarrow$ guaranteed `"expired"` drop)!**
       - *Safe adjustment (zero `comms.py` or Stage 2B default change):* Add **`CBBA_TTL_STEPS = 14`** and pass `ttl_steps=config.CBBA_TTL_STEPS` via `_dispatch_coord_outbound` (using existing `comms.py:446-450`). Leaves `+3` steps safety margin even at Scenario 7 (`11 < 14`), stays `< ASYNC_SETTLE_MAX_STEPS = 16`, and Tier B validates **`CBBA_TTL_STEPS >= L_cbba_1hop_bound + 1`** when `MESSAGE_TTL_ENABLED=True` (similarly checking `NEGOTIATION_TTL_STEPS >= L_1hop_bound(AUCTION_MSG_BITS) + 1`, where `512` bits @ `200 ms` jitter = `9 < 10`).
     - **Prohibited vs. Non-Truncating Atomic Chunk Assembly (`_pending_cbba_snapshot`):**
       - **Never silently truncate** a snapshot while interpreting omitted tasks as `(z=None, y=0.0)`. Under default `CBBA_MSG_BITS = 1152`, nominal `N=5, M=15` (`1,136 <= 1,152` bits) transmits as **`num_chunks = 1` atomic packet**. Whenever `encoded_bits > CBBA_MSG_BITS`, segment into `num_chunks` frames carrying `(snapshot_seq=coord_seq, chunk_idx in 0..num_chunks-1, num_chunks)` (`chunk_idx == 0` includes `s[k]`; all chunks carry `created_at` and `snapshot_seq`).
       - **Strict Atomic Receiver Invariant:** `self._pending_cbba_snapshot[origin_id]` stores **at most 1 pending incomplete `snapshot_seq` dict per `origin_id`** (`{snapshot_seq, created_at, num_chunks, first_rx_ts, max_expires_at, chunks, s_vec}`), bounding memory strictly to $\le N_{\text{AMVS}} \le 16$ incomplete snapshots total. Every chunk must pass Steps 1–6 *independently* before touching the buffer, and **received `y[i], z[i], s[i]` plus `_last_coord_seq_rx[(origin_id, "cbba", -1)]` are NEVER modified until ALL `0..num_chunks-1` chunks of the same `snapshot_seq` arrive.**
       - *Edge-case rules:*
         - **(a) Duplicate chunk:** Same `(snapshot_seq, chunk_idx)` already in `pending.chunks` $\rightarrow$ ignore cleanly (`cbba_duplicate_chunk_ignored += 1`); reject if `num_chunks != pending.num_chunks`.
         - **(b) Out-of-order chunks:** Chunks arriving as e.g. `2, 0, 1` buffer in `pending.chunks[idx]` cleanly; commit triggers only when `len(pending.chunks) == num_chunks`.
         - **(c) Newer snapshot while older incomplete:** First valid chunk of `snapshot_seq > pending.snapshot_seq` immediately discards the incomplete older buffer (`cbba_incomplete_superseded_count += 1`), starts `pending` for `snapshot_seq`, and leaves previously accepted `(y, z, s)` + watermark intact until the newer snapshot completes.
         - **(d) Missing / expired chunks & cleanup:** At the start of every `ingest_coord_envelopes` / `step_async_for_amv` call, purge any `pending` entry where `(current_t - pending.first_rx_ts) > config.CBBA_CHUNK_BUFFER_TTL_STEPS` (`14`), OR `(pending.max_expires_at is not None and current_t > pending.max_expires_at)`, OR `neighbor_reachability[origin_id].state == "UNREACHABLE"`, OR `recovery_barrier_ts[origin_id] > pending.created_at` (`cbba_incomplete_expired_count += 1`). Accepted state and `(origin_id, "cbba", -1)` watermark stay untouched so subsequent snapshots (`snapshot_seq' > last_accepted_seq`) recover cleanly!
         - **(e) Completion commit:** Once `len(pending.chunks) == pending.num_chunks`, pop `pending`, reassemble all entries in ascending `chunk_idx`, commit atomically (treating omitted non-completed tasks as `(z=None, y=0.0)`), and advance `self._last_coord_seq_rx[(origin_id, "cbba", -1)] = snapshot_seq`. *(Partial delta CBBA updates remain NOT permitted in Stage 2C-3.)*
6. **Per-Origin Recovery Barrier (`COORD_RECOVERY_BARRIER_ENABLED=True`):**
   - Whenever Stage 2C-2 transitions peer `p` out of `"UNREACHABLE"` (`UNREACHABLE -> SUSPECT` or `UNREACHABLE -> REACHABLE` on `K_rec == 1`, inside `on_valid_telemetry_liveness`), update `self.recovery_barrier_ts[p] = recv_t`.
   - For `"auction"`, `"outbid"`, `"cbba"`, and `"task_event"` where `status in ("claimed", "serving", "released")`: reject as `"stale_pre_recovery"` if `payload["created_at"] < self.recovery_barrier_ts.get(origin_id, 0)`.
   - **Monotone Completion Exception:** `"task_event"` with `status == "completed"` **bypasses** Step 6 so disconnected task completions always propagate and abort redundant work immediately upon link restoration!
   - **Direct `"UNREACHABLE"` Peer Guard:** If `rec = self.neighbor_reachability.get(origin_id)` exists and `rec.state == "UNREACHABLE"` while non-telemetry `"auction"`/`"cbba"` arrives on step `t`: remember `step_reachability_monitor(t)` runs at Step 12e *after* Step 12d telemetry; `on_valid_telemetry_liveness` is telemetry-driven, so non-telemetry arrivals never unilaterally resurrect telemetry reachability. Blocking pre-barrier frames (`created_at < rec.last_state_change_timestep` while `UNREACHABLE`) prevents late buffered pre-partition bids from acting before telemetry confirms link recovery!
7. **CBBA Direct-Only Verification Rule (`cbba` Only, Inside `CBBAAllocator.step_async_for_amv`):**
   - **No Indirect Third-Party Adoption in Stage 2C-3:** A direct link to immediate sender `k` (`k == env.sender_id == origin_id`) does **NOT** prove that third-party claims `z_k_j = m_winner` (`m_winner not in (None, i, k)`) inside `k`'s CBBA payload are fresh; furthermore, `recovery_barrier_ts[m_winner]` may not even exist at `i` if `m_winner` has never been a directly discovered neighbor.
   - **What IS Accepted:** Directly verifiable 1-hop entries where **`z_k_j in (None, i, k)`** (meaning `k` asserting itself `z_k_j == k`, acknowledging `z_k_j == i`, or resetting its own prior claim `z_k_j is None` when `z_i_j == k`) after passing `k`'s own `coord_seq` and `recovery_barrier_ts[k]` checks, provided `tid` is not locally `"completed"` in `amv.local_task_table`.
   - **What MUST BE REJECTED:** Any indirect third-party adoption `z_k_j == m_winner` where `m_winner not in (None, i, k)` MUST NOT overwrite `z[i][tid]` or `y[i][tid]` in Stage 2C-3 (`cbba_indirect_ignored_count += 1`), and must wait until Stage 2C-4/2C-5 introduces verifiable multi-hop provenance (`origin_ts` / signed `state_sync`).

---

## 8. Revised Asynchronous Auction Design (Issue E Resolved)

**Problem:** The prior shared `price_or_owner_changed` boolean caused bids on Task B to reset Task A's settling timer, risking starvation under active multi-task traffic.

### 8.1 Independent Per-Task Settling Data Model (`TaskAuctionState`)

Inside `MieleConsensus.__init__`: maintain `self.task_auction_states[amv_id][tid]` and `self.provisional_target_tid[amv_id]` independently per AMV `amv_id` and per task `tid`:

```python
@dataclass
class TaskAuctionState:
    tid: int
    candidate_owner: Optional[int] = None      # AMV id holding highest known valid bid for tid
    candidate_price: float = 0.0               # Current highest valid price known locally for tid
    candidate_coord_seq: int = 0               # Origin's coord_seq of current winning provisional bid
    pre_bid_floor_price: float = 0.0           # Local external floor price before own provisional bid
    last_meaningful_change_ts: int = 0         # Timestep when candidate_owner or candidate_price meaningfully updated
    settle_deadline_ts: Optional[int] = None   # Cached advisory settling deadline for logging/inspection
    candidate_expires_at: Optional[int] = None # Soft-state provisional bid TTL (current_t + PROVISIONAL_BID_TTL_STEPS)
```

### 8.2 Exact Timer Reset, Withdrawal, Bounded Expiry, Switch, and Termination Rules

1. **What resets `state[tid].last_meaningful_change_ts = current_t`?**
   - **Rule R-Up:** Inbound `"auction"` (`action="bid"`) for `tid` raises `bid_val > state[tid].candidate_price + 1e-12`, OR equals `candidate_price` within `1e-12` with lower deterministic tie-breaker `origin_id < state[tid].candidate_owner`. Updates `candidate_owner = origin_id`, `candidate_price = bid_val`, `candidate_coord_seq = msg["coord_seq"]`, `candidate_expires_at = current_t + PROVISIONAL_BID_TTL_STEPS`, `last_meaningful_change_ts = current_t`.
   - **Rule R-Bid:** Local AMV `i` selects `tid` as its new `provisional_target_tid[i]` and issues a new `"auction"` (`action="bid"`). Saves `pre_bid_floor_price = state[tid].candidate_price`, updates `candidate_owner = i`, `candidate_price = new_bid`, `candidate_coord_seq = own_coord_seq`, `candidate_expires_at = current_t + PROVISIONAL_BID_TTL_STEPS`, `last_meaningful_change_ts = current_t`.
   - **Rule R-Rel:** Inbound `"task_event(released)"` reopens a previously peer-claimed/serving `tid` back to `"unassigned"`, clearing `candidate_owner = None`, `candidate_expires_at = None`, resetting price floor cleanly, and setting `last_meaningful_change_ts = current_t`.
2. **What MUST NOT reset `state[A].last_meaningful_change_ts`?**
   - Any `"auction"`, `"outbid"`, or `"task_event"` update on unrelated task `B != A`!
   - Non-improving / duplicate / equal-loser bids on `A` (`bid_val <= state[A].candidate_price` without winning tie-break).
   - Step-by-step re-scoring inside `FSM_ASSIGNMENT` while `provisional_target_tid[i] == A` remains the top net-value task (`candidate_owner == i`, `candidate_price` unchanged): `A`'s clock advances undisturbed!
3. **Explicit Provisional Bid Withdrawal (`action="withdraw"`):**
   - Whenever AMV `i` holds an uncommitted `provisional_target_tid[i] == old_tid` AND **abandons `old_tid`** before calling `commit_local_claim`—whether because: (a) AMV `i` switches to a strictly preferred `best_tid != old_tid`, (b) no eligible tasks remain (`FSM_ASSIGNMENT -> FSM_IDLE`), or (c) AMV `i` becomes unavailable/paused/low-energy—AMV `i`:
     1. Immediately clears its local provisional hold (`states[old_tid].candidate_owner = None`, `candidate_price = pre_bid_floor_price`, `candidate_expires_at = None`, `last_meaningful_change_ts = current_t`, `provisional_target_tid[i] = None`).
     2. Broadcasts `"auction"` with **`"action": "withdraw"`**, `task_id=old_tid`, `pre_withdraw_floor=pre_bid_floor_price`, **`coord_seq=self.next_coord_seq_tx("auction", old_tid)`** (sharing the same monotonic per-task stream as `"bid"`), `created_at=current_t`.
   - **Receiver Withdrawal & Stale Rejection:** Receiving AMV `j` validates `"withdraw"` through Step 5 (`(origin, "auction", old_tid)` watermark) and Step 6 (`recovery_barrier_ts[origin]`). If accepted (`coord_seq` strictly exceeds `(origin, "auction", old_tid)`'s last accepted seq) and `st.candidate_owner == origin`: `j` clears `st.candidate_owner = None`, sets `st.candidate_price = float(msg.get("pre_withdraw_floor", 0.0))` (unless overwritten later by another peer's higher active slot in `local_task_table`), sets `st.candidate_expires_at = None`, `st.candidate_coord_seq = msg["coord_seq"]`, and resets `st.last_meaningful_change_ts = current_t` so peers can immediately re-bid on `old_tid`. Because bids and withdrawals share one monotonic `(origin, "auction", old_tid)` stream, any older `"bid"` arriving after `"withdraw"` (`seq_bid < seq_withdraw`) **and** any older `"withdraw"` arriving after a newer `"bid"` (`seq_withdraw < seq_bid`) are both rejected cleanly by Step 5 before reaching Section 8 logic!
4. **Bounded Soft-State Provisional Expiry (`PROVISIONAL_BID_TTL_STEPS`, Packet-Loss Backstop):**
   - Because `"withdraw"` packets can be dropped by acoustic `packet_loss` or lost if AMV-0 disconnects before transmitting, **every provisional `TaskAuctionState` bid carries a finite expiry `candidate_expires_at = bid_rx_t + PROVISIONAL_BID_TTL_STEPS`** (`20` steps, strictly exceeding `ASYNC_SETTLE_MAX_STEPS = 16`).
   - Before evaluating candidates each step, if `st.candidate_owner is not None`, `st.candidate_expires_at is not None`, `current_timestep > st.candidate_expires_at`, AND `derive_local_task_view(amv.local_task_table[tid])[0] == "unassigned"` (meaning `candidate_owner` never committed via `"task_event(claimed)"`), AMV `i` **expires the orphan provisional bid** (`candidate_owner = None`, `candidate_price = 0.0`, `candidate_expires_at = None`, `last_meaningful_change_ts = current_timestep`). Abandoned provisional bids can never permanently poison task prices!
5. **Behavior When Candidate Owner Changes or Task Completes:**
   - If another AMV `j != i` wins `A`'s local auction slot while `provisional_target_tid[i] == A`: `provisional_target_tid[i]` resets to `None` so AMV `i` is immediately free to select another task (setting that new task's timer without touching unrelated tasks).
   - Via `derive_local_task_view(amv.local_task_table[A])`: if `"completed"` -> lock `A` out of bidding, clear `candidate_expires_at = None`, clear `provisional_target_tid` if `== A`; if `"serving"` -> set `candidate_owner = eff_owner`, `candidate_price = max(candidate_price, 1e9)`, `candidate_expires_at = None`; if `"claimed"` by `owner != i` -> update `candidate_owner = owner`, `candidate_price = max(candidate_price, slot.bid_value)`, `candidate_expires_at = None`, clear `provisional_target_tid` if `== A` (or preempt `FSM_REACHING` if `owner != i` beats `i` deterministically!).

### 8.3 Adaptive Settling Function & Complete Per-AMV Step Pseudocode

```python
def compute_adaptive_settle_steps(amv, peer_view: dict, current_t: int) -> int:
    reach_active = bool(getattr(config, "REACHABILITY_COORD_ENABLED", False))
    neg_delayed = bool(getattr(config, "NEGOTIATION_DELAY_ENABLED", False))

    conn_state = amv.get_local_connectivity_state() if reach_active else "CONNECTED"
    # Issue D / Point 4: Distinguish confirmed local isolation (all discovered peers UNREACHABLE)
    # from startup-uncontacted liveness past PARTITION_STARTUP_GRACE_STEPS (NO_PEERS_DISCOVERED, NOT partitioned).
    confirmed_isolated = bool(amv.is_locally_isolated())
    startup_uncontacted_past_grace = (
        conn_state == "NO_PEERS_DISCOVERED" and bool(getattr(amv, "startup_isolated", False))
    )
    permit_zero_settle = confirmed_isolated or startup_uncontacted_past_grace

    if not neg_delayed:
        if reach_active and permit_zero_settle:
            return 0
        return 2 if (reach_active and bool(peer_view["suspect_peers"])) else 1

    l_neg = config._compute_ocean_1hop_neg_bound()  # 7 w/ ser=True, 5 w/o, or capped at TTL
    if not reach_active:
        # B3-Async ablation: fixed unscaled margin regardless of reachability or solo status
        return min(int(config.ASYNC_SETTLE_MAX_STEPS), l_neg + int(config.ASYNC_SETTLE_MARGIN_STEPS))

    if permit_zero_settle:
        return 0  # Confirmed local isolation OR startup-uncontacted zero-peer mode past grace -> immediate commit

    base = l_neg + int(config.ASYNC_SETTLE_MARGIN_STEPS)  # nominal 7 + 2 = 9 steps
    q_eff = max(float(config.COORD_EWMA_FLOOR), float(peer_view["min_active_ewma"]))
    scaled = int(math.ceil(base / q_eff))
    if peer_view["suspect_peers"]:
        scaled += int(config.ASYNC_SETTLE_SUSPECT_BONUS_STEPS)
    return min(int(config.ASYNC_SETTLE_MAX_STEPS), scaled)
```

```python
def step_async_for_amv(self, amv, validated_msgs: list, current_timestep: int) -> list:
    """
    MieleConsensus pure local per-AMV timestep execution.
    ZERO comms_mesh, ZERO global tasks, ZERO sibling AMV access.
    """
    outbound = []
    amv_id = amv.amv_id
    peer_view = amv.build_local_epistemic_peer_view(current_timestep)
    amv.tick_local_waiting_times()
    states = self.task_auction_states[amv_id]

    # 0. Expire orphaned soft-state provisional bids whose owners never committed a durable Claim
    for tid_k, st_k in states.items():
        if (
            st_k.candidate_owner is not None
            and st_k.candidate_expires_at is not None
            and current_timestep > st_k.candidate_expires_at
            and derive_local_task_view(amv.local_task_table[tid_k])[0] == "unassigned"
        ):
            st_k.candidate_owner = None
            st_k.candidate_price = 0.0
            st_k.candidate_expires_at = None
            st_k.last_meaningful_change_ts = current_timestep
            if self.provisional_target_tid[amv_id] == tid_k:
                self.provisional_target_tid[amv_id] = None

    # 1. Process validated inbound coordination messages (1-hop direct only)
    for msg in validated_msgs:
        mtype = msg["type"]
        tid = int(msg["task_id"])
        st = states[tid]

        if mtype == "task_event":
            changed, preemption_needed = amv.ingest_task_event(msg, current_timestep)
            if msg["status"] == "serving":
                st.candidate_owner = int(msg["amv_id"])
                st.candidate_price = max(st.candidate_price, 1e9)
                st.candidate_expires_at = None
                st.last_meaningful_change_ts = current_timestep
                if self.provisional_target_tid[amv_id] == tid:
                    self.provisional_target_tid[amv_id] = None
            elif msg["status"] == "completed":
                st.candidate_owner = int(msg["amv_id"])
                st.candidate_expires_at = None
                st.last_meaningful_change_ts = current_timestep
                if self.provisional_target_tid[amv_id] == tid:
                    self.provisional_target_tid[amv_id] = None
            elif msg["status"] == "released" and changed:
                eff_st, eff_own, eff_slot = derive_local_task_view(amv.local_task_table[tid])
                if eff_st == "unassigned":
                    st.candidate_owner = None
                    st.candidate_price = float(msg.get("release_floor_price", 0.0))
                    st.candidate_expires_at = None
                    st.last_meaningful_change_ts = current_timestep
            elif msg["status"] == "claimed" and changed:
                bid_c = float(msg["slot_dict"]["bid_value"])
                if bid_c > st.candidate_price or st.candidate_owner != int(msg["amv_id"]):
                    st.candidate_owner = int(msg["amv_id"])
                    st.candidate_price = max(st.candidate_price, bid_c)
                    st.candidate_expires_at = None
                    st.last_meaningful_change_ts = current_timestep
                if self.provisional_target_tid[amv_id] == tid and int(msg["amv_id"]) != amv_id:
                    self.provisional_target_tid[amv_id] = None

            if preemption_needed and amv.fsm_state == config.FSM_REACHING:
                lost_tid = amv.local_active_tid
                rel_slot = amv.release_current_task_local(
                    current_timestep, reason=f"preempted_by_task_event_T{tid}"
                )
                if rel_slot is not None and lost_tid is not None:
                    outbound.append(amv.make_task_event_descriptor(lost_tid, rel_slot, current_timestep))

        elif mtype == "auction":
            origin = int(msg["amv_id"])
            c_seq = int(msg["coord_seq"])
            action = msg.get("action", "bid")
            if action == "withdraw":
                if st.candidate_owner == origin and c_seq >= st.candidate_coord_seq:
                    st.candidate_owner = None
                    st.candidate_price = float(msg.get("pre_withdraw_floor", 0.0))
                    st.candidate_coord_seq = c_seq
                    st.candidate_expires_at = None
                    st.last_meaningful_change_ts = current_timestep
                continue

            bid_val = float(msg["bid_value"])
            strictly_better = (bid_val > st.candidate_price + 1e-12) or (
                abs(bid_val - st.candidate_price) <= 1e-12
                and (st.candidate_owner is None or origin < st.candidate_owner)
            )
            if strictly_better:
                st.candidate_owner = origin
                st.candidate_price = bid_val
                st.candidate_coord_seq = c_seq
                st.candidate_expires_at = current_timestep + int(config.PROVISIONAL_BID_TTL_STEPS)
                st.last_meaningful_change_ts = current_timestep
                if self.provisional_target_tid[amv_id] == tid and origin != amv_id:
                    self.provisional_target_tid[amv_id] = None
                if (
                    amv.fsm_state == config.FSM_REACHING
                    and amv.local_active_tid == tid
                    and (bid_val > amv.local_current_bid + 1e-12
                         or (abs(bid_val - amv.local_current_bid) <= 1e-12 and origin < amv_id))
                ):
                    rel_slot = amv.release_current_task_local(current_timestep, reason=f"outbid_in_reaching_T{tid}")
                    if rel_slot is not None:
                        outbound.append(amv.make_task_event_descriptor(tid, rel_slot, current_timestep))

        elif mtype == "outbid":
            origin_bid = float(msg["bid_value"])
            target_id = msg.get("target_amv_id")
            beats_local = (origin_bid > amv.local_current_bid + 1e-12) or (
                abs(origin_bid - amv.local_current_bid) <= 1e-12 and origin < amv_id
            )
            if (target_id is None or int(target_id) == amv_id) and amv.local_active_tid == tid and beats_local:
                if amv.fsm_state == config.FSM_REACHING:
                    rel_slot = amv.release_current_task_local(current_timestep, reason=f"direct_outbid_T{tid}")
                    if rel_slot is not None:
                        outbound.append(amv.make_task_event_descriptor(tid, rel_slot, current_timestep))

    # 2. Local ownership consistency (never touch FSM_SERVING unless completed)
    if amv.local_active_tid is not None:
        tk = amv.local_task_table[amv.local_active_tid]
        eff_st, eff_own, _ = derive_local_task_view(tk)
        if eff_st == "completed" and amv.fsm_state in (config.FSM_REACHING, config.FSM_SERVING):
            lost_tid = amv.local_active_tid
            rel_slot = amv.release_current_task_local(current_timestep, reason=f"aborted_already_completed_T{lost_tid}")
            if rel_slot is not None:
                outbound.append(amv.make_task_event_descriptor(lost_tid, rel_slot, current_timestep))
        elif eff_st in ("claimed", "serving") and eff_own != amv_id and amv.fsm_state == config.FSM_REACHING:
            lost_tid = amv.local_active_tid
            rel_slot = amv.release_current_task_local(current_timestep, reason=f"preempted_by_slot_winner_AMV{eff_own}")
            if rel_slot is not None:
                outbound.append(amv.make_task_event_descriptor(lost_tid, rel_slot, current_timestep))

    # 3. Wake Idle/Patrol -> Assignment if healthy & unpaused
    if getattr(amv, "paused_until_timestep", 0) <= current_timestep:
        if amv.local_active_tid is None and amv.fsm_state in (config.FSM_IDLE, config.FSM_PATROL):
            if amv.energy > config.ENERGY_REALLOC_THRESHOLD and amv.availability >= config.BID_AVAILABILITY_THRESHOLD:
                amv.enter_assignment(reason="async_auction_seek", timestep=current_timestep)

    # 3b. Abort/withdraw uncommitted provisional bid if AMV exited FSM_ASSIGNMENT cleanly (e.g. pause/fault/energy)
    prov_tid = self.provisional_target_tid[amv_id]
    if prov_tid is not None and (amv.fsm_state != config.FSM_ASSIGNMENT or amv.local_active_tid is not None):
        st_old = states[prov_tid]
        if st_old.candidate_owner == amv_id and derive_local_task_view(amv.local_task_table[prov_tid])[0] == "unassigned":
            floor = st_old.pre_bid_floor_price
            st_old.candidate_owner = None
            st_old.candidate_price = floor
            st_old.candidate_expires_at = None
            st_old.last_meaningful_change_ts = current_timestep
            outbound.append(amv.make_auction_withdraw_descriptor(prov_tid, floor, current_timestep))
        self.provisional_target_tid[amv_id] = None

    # 4. Bid, withdraw-on-switch, & per-task settle check in FSM_ASSIGNMENT
    if amv.fsm_state == config.FSM_ASSIGNMENT and amv.local_active_tid is None:
        candidates = amv.get_local_unassigned_task_views(current_timestep=current_timestep)  # respects rebid_cooldown_until
        remaining_count = amv.get_local_remaining_task_count()

        best_net, best_tid, best_benefit = -float("inf"), None, 0.0
        for tk_view in candidates:
            if not amv.rule_engine.is_assignment_safe_local(amv, tk_view, peer_view, remaining_count):
                continue
            benefit = compute_benefit_local(amv, tk_view, candidates, peer_view)
            # If AMV is already holding provisional lead on tk_view.tid, evaluate vs its own pre-bid price!
            st = states[tk_view.tid]
            ref_price = st.pre_bid_floor_price if st.candidate_owner == amv_id else st.candidate_price
            net_val = benefit - ref_price
            if net_val > best_net:
                best_net, best_tid, best_benefit = net_val, tk_view.tid, benefit

        t_settle = compute_adaptive_settle_steps(amv, peer_view, current_timestep)
        prov_tid = self.provisional_target_tid[amv_id]

        # If abandoning prior provisional task A (switching to B or finding None), emit explicit withdrawal!
        if prov_tid is not None and (best_tid != prov_tid or best_benefit <= 0.0):
            st_old = states[prov_tid]
            if st_old.candidate_owner == amv_id:
                floor = st_old.pre_bid_floor_price
                st_old.candidate_owner = None
                st_old.candidate_price = floor
                st_old.candidate_expires_at = None
                st_old.last_meaningful_change_ts = current_timestep
                outbound.append(amv.make_auction_withdraw_descriptor(prov_tid, floor, current_timestep))
            self.provisional_target_tid[amv_id] = None

        if best_tid is not None and best_benefit > 0.0:
            st = states[best_tid]
            if self.provisional_target_tid[amv_id] != best_tid or st.candidate_owner != amv_id:
                st.pre_bid_floor_price = st.candidate_price
                new_bid = st.candidate_price + config.BENEFIT_EPSILON_A
                bid_desc = amv.make_auction_descriptor(best_tid, new_bid, current_timestep)
                st.candidate_owner = amv_id
                st.candidate_price = new_bid
                st.candidate_coord_seq = int(bid_desc["payload"]["coord_seq"])
                st.candidate_expires_at = current_timestep + int(config.PROVISIONAL_BID_TTL_STEPS)
                st.last_meaningful_change_ts = current_timestep
                st.settle_deadline_ts = current_timestep + t_settle
                self.provisional_target_tid[amv_id] = best_tid
                outbound.append(bid_desc)

            # Re-check independent settling timer on best_tid (same-step immediate commit works for T_settle == 0)
            if self.provisional_target_tid[amv_id] == best_tid and st.candidate_owner == amv_id:
                if (current_timestep - st.last_meaningful_change_ts) >= t_settle:
                    slot = amv.commit_local_claim(best_tid, st.candidate_price, current_timestep)
                    st.candidate_expires_at = None
                    self.provisional_target_tid[amv_id] = None
                    outbound.append(amv.make_task_event_descriptor(best_tid, slot, current_timestep))
        else:
            if amv.fsm_state == config.FSM_ASSIGNMENT:
                amv.enter_idle(reason="no_eligible_local_tasks", timestep=current_timestep)

    return outbound
```

**Notice one critical edge check verified in step 4 above:** Saving `st.pre_bid_floor_price` before placing AMV `i`'s provisional bid (`st.candidate_price += BENEFIT_EPSILON_A`) both prevents AMV `i` from outbidding itself during re-scoring and restores peers cleanly to the pre-bid price floor on `"withdraw"`.

---

## 9. CBBA Integration Considerations

**Problem:** Legacy `CBBAAllocator` (`cbba.py:109-444`) executes a broken 10-iteration zero-delay inner loop inside 1 timestep with Phase 2 before Phase 1 before Phase C, imports `SymbolicRuleEngine` circularly from `main.py` (`L318`), accesses global `tasks` & `amvs`, and lacks reachability/barrier protections.

### 9.1 Proposed Stage 2C-3 Asynchronous CBBA Solution (`CBBAAllocator.step_async_for_amv`)

1. **Break Circular Import (`cbba.py:318`):** Remove `from main import SymbolicRuleEngine` permanently; import `SymbolicRuleEngine` cleanly from `symbolic_rules` (used only for legacy fallback) and use `amv.rule_engine` in decentralized mode.
2. **Same Pure Signature as Miele:** `step_async_for_amv(self, amv, validated_msgs: list, current_timestep: int) -> list` (returns `OutboundMessageDescriptor`s; zero `comms_mesh` parameter).
3. **Correct Asynchronous Iteration Ordering Inside Timestep `t`:**
   - **Step A (Clean Completed from Local Table):** Purge `tid` from `bundles[i]`, `paths[i]`, and clear `y[i][tid] = 0.0, z[i][tid] = None` ONLY when `derive_local_task_view(amv.local_task_table[tid])[0] == "completed"`.
   - **Step B (Process Direct `"task_event"` & Directly Verifiable 1-Hop `"cbba"` Deconfliction):**
     - Ingest validated `"task_event"` updates into `amv.local_task_table` first (`completed` / `serving` / `released` / `claimed`).
     - Process validated `"cbba"` messages from immediate neighbors `k` (`k == env.sender_id == origin_id`, post-`recovery_barrier_ts[k]`):
       - **Directly Verifiable Entries Accepted (`z_k_j in (None, i, k)`):** Standard Choi-Brunet-How consensus updates are evaluated **ONLY** for entries asserting `k` directly (`z_k_j == k`), acknowledging `i` (`z_k_j == i`), or clearing `k`'s own claim (`z_k_j is None` when `z_i_j == k`)—provided `tid` is NOT locally `"completed"` in `amv.local_task_table` and `tid` is NOT `AMV i`'s active `FSM_SERVING` lock.
       - **Indirect Third-Party Entries Strictly Rejected (`z_k_j == m_winner`, `m_winner not in (None, i, k)`):** Because Stage 2C-3 lacks multi-hop `reach_vector` freshness (`origin_ts`) and `amv.recovery_barrier_ts[m_winner]` may not exist if `m_winner` has never been a 1-hop neighbor, **AMV `i` MUST reject adopting third-party `m_winner` claims (and third-party `s_km`-based resets of another direct claim)**, incrementing `cbba_indirect_ignored_count` diagnostics cleanly! Multi-hop CBBA bundle provenance stays deferred past Stage 2C-3.
       - Protect `FSM_REACHING` against truncation ONLY if `REACHABILITY_COORD_ENABLED=True` indicates `k` is contradicting an *already-serving* local slot; normal CBBA truncation updates `bundles[i]`/`paths[i]` cleanly and emits `task_event(released)` if `amv.local_active_tid` drops out of `paths[i][0]`.
   - **Step C (Phase 1 Local Bundle Construction up to `CBBA_MAX_BUNDLE = 5`):**
     - Score `paths[i]` insertions strictly via `compute_cbba_benefit_local(amv, tk_view, local_candidates, peer_view, start_pos)` and `amv.rule_engine.is_assignment_safe_local(...)` (no global `tasks`, no global `amvs`).
     - Update target `paths[i][0]` via local settling parity (`compute_adaptive_settle_steps` on `paths[i][0]` before entering `FSM_REACHING` + emitting `"task_event(claimed)"`).
   - **Step D (Throttled Complete-Snapshot Phase 3 Broadcast):** Each `"cbba"` transmission is a **complete versioned sparse snapshot** of AMV `i`'s allocation state (`coord_seq = amv.next_coord_seq_tx("cbba", -1)`, carrying all active `(tid, y[i][tid], z[i][tid])` where `z[i][tid] is not None`, plus `s[i]`; omitted non-completed tasks denote `(z=None, y=0.0)`), dispatched with explicit `size_bits=config.CBBA_MSG_BITS` (`1152`) and **`ttl_steps=config.CBBA_TTL_STEPS` (`14`)**. At nominal `N=5, M=15` (`1,136 <= 1,152` with widened `8b+8b` chunk header), the complete snapshot fits in `num_chunks = 1` packet; whenever `encoded_bits > CBBA_MSG_BITS` (e.g., `N=10, M=30`), emit non-truncating atomic chunks `(snapshot_seq=coord_seq, chunk_idx, num_chunks)` (`<= 255`) instead of truncating entries. Broadcast ONLY if `(y[i], z[i])` mutated OR `current_timestep % CBBA_KEEPALIVE_INTERVAL == 0`, AND `NOT permit_zero_settle` (saves bandwidth when confirmed isolated or startup-uncontacted!). Receivers apply Step 5 bounded atomic assembly (`_pending_cbba_snapshot`) + monotonic watermark `(k, "cbba", -1)` so missing/expired/duplicate/out-of-order chunks or older snapshots never mutate local `y, z, s`.
4. **Effect on Stage 2C-3 CBBA Baseline & Limitations:** Converts `CBBAAllocator` into a clean, delay-tolerant **1-hop direct-neighbor asynchronous CBBA baseline** (`B3-Async-CBBA` vs. `B4-2C3-CBBA`) without trusting unverified third-party hearsay (`z_k_j = m`). **Explicit Limitations Deferred:** Indirect multi-hop CBBA propagation and multi-task partition-merge reconciliation of diverged `(y, z, s)` bundles remain scoped out until multi-hop provenance (`2C-4`) and `state_sync` (`2C-5`) arrive; merge convergence focuses on our primary ERG-AA Miele Auction.

---

## 10. FSM, Task Ownership, and Trust Safety Contract (Sections 4 & 5)

### 10.1 Five-Category Split-Brain & Duplicate Execution Taxonomy

Stage 2C-3 does **NOT** guarantee globally unique task ownership **or** strict zero-duplicate intra-component exclusion under arbitrary message delay and packet loss. Under asynchronous delayed messaging, Bernoulli `packet_loss` (`PLP`), and finite TTL drops, simultaneous bids or lost `"task_event"` frames can still cause temporary overlapping claims even inside a connected component; Stage 2C-3 provides **expected duplicate-claim reduction** (via adaptive per-task settling and `SUSPECT` widening) plus **post-delivery conflict resolution** (`FSM_REACHING` deterministic preemption, `FSM_SERVING` priority yield, and G-Set completion deduplication). We explicitly separate five distinct phenomena and their post-hoc metrics:

| Category | Status Inside Connected Component (`2C-3`) | Status Across Disconnected Partition (`2C-3`) | Post-Merge Convergence (`2C-3` vs `2C-5`) | Dedicated Metric |
| :--- | :--- | :--- | :--- | :--- |
| **1. Duplicate Claims Within Connected Component** | **Probabilistically Reduced & Post-Delivery Preempted (Not Guaranteed Exclusive):** Reduced by independent per-task `T_settle` + `SUSPECT`/EWMA widening; residual concurrent or loss-induced overlaps resolve via `FSM_REACHING` preemption once `"task_event"` / `"auction"` delivers. | N/A | N/A | `connected_duplicate_claim_steps`, `connected_duplicate_claim_episodes` |
| **2. Duplicate Claims During Partition** | N/A | **Permitted & Expected:** Group A and B independently claim locally unassigned `tid` so progress never stalls. | Direct 1-hop reconnect converges via `"task_event"`; 2+ hop/silent persistence awaits `2C-5` `state_sync`. | `partition_duplicate_claim_steps`, `partition_duplicate_claim_episodes` |
| **3. Duplicate Physical Execution (`>= 2` completions / concurrent dwell)** | **Significantly Reduced, Not Formally Impossible:** `FSM_SERVING` yield aborts approaching contenders once `"task_event(serving)"` arrives; simultaneous physical arrival under lost/delayed `"serving"` frames remains possible in principle. | **Possible** if both clusters reach & finish dwelling on `tid` before reconnecting. | Physical energy spent cannot be undone; unique task completion counted **once**. | `duplicate_physical_execution_count` + `wasted_duplicate_steps` |
| **4. Duplicate Completion Events** | **100% Deduplicated** by `TaskKnowledge.completions` G-Set (`event_id`). | Identical completer reports ignored once ingested. | Reconnection with distinct `event_id` retains both proofs while counting `tid` **once**. | `unique_tasks_completed` vs `raw_completion_events` |
| **5. Post-Recovery Persistent Duplicate Claims** | Resolves upon `"task_event"` delivery & `coord_seq` acceptance. | Resolves on direct 1-hop `"task_event"` encounter (`2C-3`). | Multi-hop & silent/un-broadcast claim divergence awaits Stage 2C-5 `state_sync`. | `post_recovery_unresolved_claim_steps` |

**Local Conflict Projection Behavior:** Whenever AMV `i` holds both its own claim and a peer's conflicting `"claimed"`/`"serving"` slot inside `local_task_table[tid]`, `derive_local_task_view()` deterministically evaluates `completed > serving > claimed` (`serving` tie-broken by `(serving_started_at, remaining_dwell_est, amv_id)`; `claimed` by `(-bid_value, claimed_at, amv_id)`). Note: **if peer `j` wins `derive_local_task_view` while AMV `i` is `FSM_REACHING` `tid`, AMV `i` preempts cleanly; if AMV `i` is `FSM_SERVING` `tid`, AMV `i` finishes its $\le 8$-step dwell (except on peer `CompletionEvent`), protecting near-complete physical work.**

### 10.2 Complete FSM, Deadlock, Energy Depletion & Trust Safety Contract

| Subsystem | Stage 2C-3 Contract (Exact Rules) | Reason Code Required |
| :--- | :--- | :--- |
| **`FSM_SERVING`** | **Protected State:** Never preempted by `"auction"`, `"outbid"`, `"task_event(claimed/serving)"`, `should_reallocate()` low availability (`availability < 0.25`), or local deadlock timeout. Only transitions on: (1) dwell `== 0` completion (`tick_serving`), (2) `energy <= 0.0` physical stop, or (3) validated `CompletionEvent` arriving from another completer (`tid` already physically completed). | `"task_{tid}_completed"`, `"energy_depleted_halt"`, `"aborted_already_completed_T{tid}"` |
| **`FSM_REACHING`** | Preempted/released ONLY on 5 explicit triggers: (1) incoming `"completed"` for `tid`, (2) deterministic winning peer slot (`serving`, or higher-priority `claimed` on reconnect), (3) direct winning `"outbid"` / higher `"auction"`, (4) self energy `< ENERGY_REALLOC_THRESHOLD` (`15%`) / `<= 0.0`, or (5) self `FSM_DEADLOCK` exceeding unilateral `DEADLOCK_TIMEOUT` (`30`). | `"preempted_by_*"`, `"outbid_in_reaching_T{tid}"`, `"self_low_energy_release_T{tid}"`, `"unilateral_deadlock_timeout_T{tid}"` |
| **Deadlock & `DEADLOCK_TIMEOUT`** | Under `DECENTRALIZED_COORD_ENABLED=True`, **disable** `[FAST PATH]` (`main.py:670-692`), legacy global `run_edmc` (`L693-697`), and `[IMMEDIATE RESET]` (`L700-712`). AMV enters `FSM_DEADLOCK` via local `check_local_deadlock()` (`FSM_REACHING` + `availability < 0.25`); `deadlock_ticks` advances cleanly and at `> DEADLOCK_TIMEOUT` (`30`) AMV **unilaterally releases ONLY its own task** (`record_local_release` + `"task_event(released)"`) and sets temporary per-task backoff `rebid_cooldown_until[tid] = t + RECOVERY_BACKOFF_BASE` (`10` steps). Healthy peers are **never** paused or reset by legacy `handle_global_deadlock`. Full normalized EDMC & `K_rec=3` blacklist follow in Stage 2C-4. | `"deadlock_availability_below_threshold"`, `"unilateral_deadlock_timeout_T{tid}"` |
| **Repeated Failure Guard** | Any fault/deadlock release of `tid` populates `amv.rebid_cooldown_until[tid] = t + RECOVERY_BACKOFF_BASE`, preventing single-step `Assignment -> Reaching -> Deadlock` spinning within the same 10-step window. Full `MAX_RECOVERY_ATTEMPTS = 3` exponential backoff + permanent blacklist stays deferred to Stage 2C-4. | Logged in `reallocation_log` |
| **Energy Depletion (`energy <= 0.0`)** | Gated strictly inside `DECENTRALIZED_COORD_ENABLED=True`: `AMV.move_toward_task` returns immediately when `energy <= 0.0`. If `0 < energy < ENERGY_REALLOC_THRESHOLD`, alive AMV emits `"task_event(released)"` and transitions to low-power `FSM_IDLE`. Once `energy <= 0.0`, transmissions stop (`main.py` TX guard) and peers treat silence purely via Stage 2C-2 reachability (`UNREACHABLE` != proved dead). | `"energy_depleted_halt"`, `"self_low_energy_release_T{tid}"` |
| **Trust vs. Reachability (`security/trust.py`)** | **Strict Epistemic Separation:** `SUSPECT`, `UNREACHABLE`, or `STALE` telemetry MUST **NEVER** decrement `trust_score`, increment `consecutive_trust_violations`, or trigger malicious flags (link drops are physical/environmental, not Byzantine). Furthermore, **full decentralized peer-to-peer TrustScore replacement of `main.py:1007-1010`'s global `trajectory_log` reader is explicitly DEFERRED to Stage 2C-4+/2D.** If an experiment runs `TrustScoreTracker` with `DECENTRALIZED_COORD_ENABLED=True`, any trust-decay release routes through the target AMV's `release_current_task_local()` + `"task_event"` descriptor rather than mutating global `Task` directly. | `"trust_decay_released_task_{tid}"` |

---

## 11. Feature Flags and Configuration Dependencies

### 11.1 Proposed Configuration Flags & Constants (`config.py`)

| Flag / Parameter | Default | Tier A Validation (`Always`) | Tier B Validation (`REACHABILITY_COORD_ENABLED=True`) |
| :--- | :--- | :--- | :--- |
| **`REACHABILITY_COORD_ENABLED`** | **`False`** | `isinstance(val, bool)` | **Requires ALL of:** `DECENTRALIZED_COORD_ENABLED=True`, `LOCAL_TASK_STATE_ENABLED=True`, `NEIGHBOR_REACHABILITY_ENABLED=True` (which transitively enforces `TELEMETRY_ENABLED=True`, `TYPED_INBOX_ENABLED=True`, and all Stage 2C-2 Tier B timing bounds). |
| `ASYNC_SETTLE_MARGIN_STEPS` | `2` | non-bool `int >= 0` | `<= ASYNC_SETTLE_MAX_STEPS` |
| `ASYNC_SETTLE_SUSPECT_BONUS_STEPS` | `4` | non-bool `int >= 0` | `< ASYNC_SETTLE_MAX_STEPS` |
| `ASYNC_SETTLE_MAX_STEPS` | `16` | non-bool `int >= 1` | `2 * ASYNC_SETTLE_MAX_STEPS < DEADLOCK_ASSIGN_TIMEOUT` (`32 < 35`), and `>= L_neg_bound + ASYNC_SETTLE_MARGIN_STEPS` when `NEGOTIATION_DELAY_ENABLED=True` |
| `PROVISIONAL_BID_TTL_STEPS` | `20` | non-bool `int >= 1` | Strictly `> ASYNC_SETTLE_MAX_STEPS` (`20 > 16`) so active provisional bids never expire before settling finishes |
| `COORD_EWMA_FLOOR` | `0.40` | finite non-bool float in `(0.0, 1.0]` | — |
| `COORD_RECOVERY_BARRIER_ENABLED` | `True` | `isinstance(val, bool)` | Active gating in `ingest_coord_envelopes` |
| `AUCTION_MSG_BITS` | `512` | non-bool `int >= 64` | When `MESSAGE_TTL_ENABLED=True`, `NEGOTIATION_TTL_STEPS >= _compute_ocean_1hop_neg_bound(AUCTION_MSG_BITS) + 1` (`10 >= 9 + 1`) |
| `TASK_EVENT_MSG_BITS` | `512` | non-bool `int >= 64` | When `MESSAGE_TTL_ENABLED=True`, `NEGOTIATION_TTL_STEPS >= _compute_ocean_1hop_neg_bound(TASK_EVENT_MSG_BITS) + 1` (`10 >= 9 + 1`) |
| `CBBA_MSG_BITS` | `1152` | non-bool `int >= 64` | Must satisfy: (1) `CBBA_MSG_BITS >= 396 + 16*N_AMVS + 44` (`entries_per_chunk >= 1`, covering full nominal `N=5, M=15` `1,136`-bit snapshot in 1 packet), (2) `ceil(min(N_TASKS, N_AMVS*CBBA_MAX_BUNDLE) / entries_per_chunk) <= 255` (`MAX_CBBA_CHUNKS`), and (3) valid fleet/task bit widths (`1 <= N_AMVS <= 16`, `1 <= N_TASKS <= 256`) |
| `CBBA_TTL_STEPS` | `14` | non-bool `int >= 1` | When `MESSAGE_TTL_ENABLED=True`, strictly `>= _compute_ocean_1hop_neg_bound(CBBA_MSG_BITS) + 1` (`+3` slack over Scenario 7 `11`-step bound; `< ASYNC_SETTLE_MAX_STEPS = 16`) |
| `CBBA_CHUNK_BUFFER_TTL_STEPS` | `14` | non-bool `int >= 1` | `>= CBBA_TTL_STEPS` (`14 >= 14`) so incomplete multi-chunk snapshots expire cleanly without unbounded buffering |

*(Representable limits enforced under `REACHABILITY_COORD_ENABLED=True`: `MAX_AMV_ID = 15` / `N_AMVS <= 16`, `MAX_TASK_ID = 255` / `N_TASKS <= 256` (including respawn caps), widened `8`-bit `MAX_CBBA_CHUNKS = 255` and `MAX_CBBA_CHUNK_IDX = 254`, plus per-budget capacity check `required_chunks <= 255`. Removed `COORD_FORWARD_MAX_HOPS` because Issue C resolved to strictly 1-hop direct coordination in Stage 2C-3, deferring multi-hop forwarding to Stages 2C-4/2C-5.)*

### 11.2 Validator Compatibility & Standalone Testability Verification

1. **Zero Existing Validator Changes:** `validate_stage2c_config()` (`config.py:328-473`) MUST **NOT** add `TELEMETRY_ENABLED`, `TYPED_INBOX_ENABLED`, or `NEIGHBOR_REACHABILITY_ENABLED` as prerequisites to `DECENTRALIZED_COORD_ENABLED` or `PARTITION_AWARE_ENABLED`, preserving every passing assertion in `tests/test_stage2c_foundation.py:164-190` and `tests/test_stage2c_reachability.py` unchanged!
2. **Independent Ablation & Unit Testing Modes:**
   - **Legacy parity (`0` change):** All Stage 2C flags `False` (or only `LOCAL_TASK_STATE_ENABLED=True` / `NEIGHBOR_REACHABILITY_ENABLED=True`) -> exact bit-for-bit SmartCom / Stage 2B behavior.
   - **Un-gated Async Baseline (`B3-Async`):** `DECENTRALIZED_COORD_ENABLED=True`, `LOCAL_TASK_STATE_ENABLED=True`, `REACHABILITY_COORD_ENABLED=False` (typically paired with `TELEMETRY_ENABLED=True`, `TYPED_INBOX_ENABLED=True` in Stage 2B channel runs, or tested standalone without telemetry where `live_fresh_peers == {}` and AMVs run blind decentralized auctions cleanly!).
   - **Full Stage 2C-3 (`B4-2C3`):** `REACHABILITY_COORD_ENABLED=True` + its required prerequisites (`DECENTRALIZED_COORD_ENABLED=True`, `LOCAL_TASK_STATE_ENABLED=True`, `NEIGHBOR_REACHABILITY_ENABLED=True`), without needing `STATE_SYNC_ENABLED` or future Stage 2C-4 EDMC flags!

---

## 12. Known Limitations and Deferred Work

Every item below is explicitly acknowledged as an intentional Stage 2C-3 boundary—not hidden:
1. **Tasks Claimed Immediately Prior to Permanent Peer Death or Long Partition:** Because `CLAIM_LEASE_TTL` watchdogs and task-scoped `(tid, amv_id)` fencing (`fenced_up_to_seq`) are deferred to Stage 2C-5, a task `"claimed"` by AMV `0` just before AMV `0` hits `energy <= 0.0` (or partitions permanently) remains `"claimed" by 0` in peer tables until Stage 2C-5 arrives. Remaining unassigned tasks continue allocating normally.
2. **Direct 1-Hop Scope for `"auction"`, `"outbid"`, and `"task_event"`:** Multi-hop relay forwarding (`>1` hop) and multi-hop distance-vector reachability (`reach_vector`, `path_mask`, `origin_ts`) belong to Stages 2C-4/2C-5.
3. **Full Multi-Hop Anti-Entropy Reconciliation (`state_sync`):** Persistent divergent claims across >1-hop encounters or silent reconnects (without fresh `"task_event"` emissions) await Stage 2C-5's digest-triggered `join_task_knowledge()` + `state_sync` protocol.
4. **Component-Wide Deadlock Consensus (EDMC) & Bounded Retry Caps (`K_rec=3`):** Disabled global `[FAST PATH]` / `run_edmc` are replaced in Stage 2C-3 by unilateral self-timeout recovery (`DEADLOCK_TIMEOUT=30`); full normalized `{-1, 0, +1}` EDMC (`FSM_SERVING -> +1`) and ranked healthy-peer pausing belong to Stage 2C-4.
5. **Decentralized Peer-Evaluated Trust:** Replacing `main.py:1007-1010`'s global `trajectory_log` reader belongs to Stage 2C-4+/2D.

---

## 13. Revised ACM TAAS Research Contribution

### 13.1 Honest Separation: Prerequisite Hygiene vs. Research Novelty
- **Prerequisite Systems Engineering (Not Claimed as Novel):** Eliminating global `tasks`/`amvs` shortcuts, breaking circular imports, removing `[FAST PATH]` / `Fix 3`, and converting same-step inner loops into per-timestep message loops establish genuine partial-observability hygiene, not an algorithmic contribution.
- **Core Proposed Journal Contribution (`ERG-AA`: Epistemic & Reachability-Gated Asynchronous Allocation):**
  1. **Local Epistemic Knowledge Filtering ($\mathcal{E}_i$):** Decouples *link liveness* (`REACHABLE`) from *state freshness* (`LIVE_FRESH` vs. `LIVE_STALE`) and *channel uncertainty* (`SUSPECT`) from *topological disconnection* (`UNREACHABLE`), preventing delayed packets from corrupting workload/safety decisions (`R5/R6/R7`) while preventing transient fades from causing false failure inference.
  2. **Reachability Hysteresis + EWMA Link Confidence Modulation:** Feeds Stage 2C-2's non-flapping hysteresis states (`REACHABLE`, `SUSPECT`, `UNREACHABLE`) and `link_quality_ewma` directly into allocation contention windows rather than using brittle binary packet-loss cutoffs.
  3. **Adaptive Per-Task Auction Settling + Soft-State Withdrawal/Expiry:** Independently tracks each task's settling clock (`TaskAuctionState`) scaled dynamically by worst active peer EWMA, `SUSPECT` presence, confirmed isolation (`T_settle=0`), and bounded provisional expiry (`PROVISIONAL_BID_TTL_STEPS`) + explicit `"auction"(action="withdraw")`—reducing connected bid contention and preventing abandoned-bid starvation without claiming hard distributed exclusion under acoustic packet loss.
  4. **Link-Recovery Epoch Barriers (`recovery_barrier_ts`) + Monotone Completion Bypass:** Blocks late pre-partition `"auction"` / `"outbid"` / `"cbba"` frames from regressing reconnected allocations while allowing monotone `CompletionEvent` proofs through deterministically.
  5. **Asynchronous Allocation Under Realistic Channels Across Two Paradigms:** Compares **ERG-AA Miele Auction** and **ERG-AA CBBA** side-by-side against naive un-gated async allocation (`B3-Async`) to quantify the marginal value of epistemic reachability gating independently of oracle elimination.

---

## 14. Experimental Design (Validation Plan — Zero Fabricated Results)

### 14.1 Four Required Baselines (Under Stage 2B Physics: `PLP_NORMALIZED_ENABLED=True`, Delays, Typed Inbox, TTL, Telemetry)
1. **`B1-Legacy`:** `LEGACY_COMMS_MODE=True`, all Stage 2C flags `False` (SmartCom baseline).
2. **`B2-Oracle`:** Stage 2B realistic comms enabled, Stage 2C coordination flags `False` (exposes legacy `[FAST PATH]`/`Fix 3`/global consensus shortcuts).
3. **`B3-Async` (`Auction` & `CBBA`):** `DECENTRALIZED_COORD_ENABLED=True`, `LOCAL_TASK_STATE_ENABLED=True`, `REACHABILITY_COORD_ENABLED=False`, `TELEMETRY_ENABLED=True`, `TYPED_INBOX_ENABLED=True` (un-gated async baseline without epistemic `STALE`/`SUSPECT` filtering, EWMA `T_settle` modulation, or `recovery_barrier_ts`).
4. **`B4-2C3` (`Auction` & `CBBA`):** Full Stage 2C-3 (`REACHABILITY_COORD_ENABLED=True` + prerequisites).

### 14.2 Ten Required Scenarios
1. **Stable communication:** Connected 5-AMV cluster (`< 250 m` inter-AMV separation), nominal `PLP`.
2. **Intermittent communication:** Bursty `8–15` step high-PLP fades (`plp = 0.70–0.85`) triggering `SUSPECT` without hitting `UNREACHABLE`.
3. **Network partition:** Explicit link separation `{0,1}` vs. `{2,3,4}` for `120` steps (`UNREACHABLE` / `ISOLATED`).
4. **Partition recovery:** Healing the cut after `80` steps with remaining tasks and queued late packets.
5. **Stale & out-of-order messages:** Delayed packets arriving past `TELEMETRY_STALENESS_WINDOW=10` and injected lower `coord_seq` / pre-barrier packets.
6. **Duplicate messages:** Retransmitted/duplicated `message_id` and duplicate `"task_event(completed)"` envelopes.
7. **High communication latency:** `TX_SERIALIZATION_DELAY_ENABLED=True` + `COMM_JITTER_MS = 200 ms` across `450–580 m` links.
8. **Unequal AMV energy:** Initializing subset of AMVs near `25–35%` energy while others start at `90–100%` (testing clean low-energy release and `energy <= 0.0` stop).
9. **AMV failure:** Mid-mission `amv_loss` / severe fault injection under both unassigned and `FSM_SERVING` states.
10. **Conflicting local ownership claims:** Simultaneous bids / disconnected claims converging on direct 1-hop reconnection (`Auction` & `CBBA`).

### 14.3 Twelve Quantified Metrics & Hypotheses vs. Validation Gaps
- **Measured Metrics:** (1) `task_completion_rate` (unique `tid`s), (2) `mean_task_completion_time` (censored for uncompleted), (3) `connected_duplicate_claim_steps` vs. `partition_duplicate_claim_steps`, (4) `duplicate_physical_execution_count` & wasted steps, (5) `reallocation_delay` (steps from self-release/preemption to new claim), (6) `message_overhead` (control packets/bits vs total), (7) `communication_latency` (measured mean/p95 delivery steps), (8) `auction_convergence_time` (provisional bid to committed claim), (9) `partition_recovery_time` (reconnect to conflict clearance / `TaskKnowledge` agreement over 1-hop), (10) `allocation_fairness` (Jain's index / variance over `tasks_done`), (11) `energy_consumption` (`total_consumed / unique_completed`), and (12) `safety_violations` (`SymbolicRuleEngine` vetoes ignored or `energy <= 0` motion).
- **Hypotheses Requiring Empirical Validation (Stage 2C-7):** `B4-2C3` is *expected* to reduce connected duplicate claims and thrashing relative to `B3-Async` in Scenarios 2, 4, 5, 7, and 10 while matching/exceeding partitioned progress in Scenario 3; whether `T_settle` expansion trades off convergence latency on clean links or hits `MAX_MESSAGES_PER_LINK=5` saturation under higher task churn must be measured empirically, not assumed!

---

## 15. Revised Test Matrix (`tests/test_stage2c_allocation.py` — Deferred to Coding Pass)

| ID | Category | Test Case | Behavior Verified & Expected Result |
| :--- | :--- | :--- | :--- |
| **T1** | Unit (Boundary) | Zero `comms_mesh` parameter in `step_async_for_amv` | Inspect/call `MieleConsensus.step_async_for_amv` and `CBBAAllocator.step_async_for_amv` with `(amv, msgs, t)` only; verify outbound descriptors returned without touching any mesh object. |
| **T2** | Unit (Oracle Trap) | Strict AMV & allocator isolation | Poison `comms.graph`, `tasks`, and sibling `AMV`s via `__getattribute__` spy; run auction, CBBA, R3/R5/R6/R7, patrol, move; zero `AssertionError`s. |
| **T3** | Unit (Transport) | Valid & invalid `"task_event"` through `CommsMesh` | Valid signed `"task_event"` passes `send_message` -> `deliver_envelopes(t, message_types=("task_event",))`; untyped `deliver_messages` not called in decentralized mode; bad HMAC / expired TTL / malformed schema / invalid `tid` rejected before touching `local_task_table`. |
| **T4** | Unit (Origin/Seq) | Per-`(origin, mtype, tid)` sequence tracking, verified `outbid` origin, & no-relay rejection | (1) AMV-0 `"auction"` bid for Task `B` (`coord_seq=2`) arrives first, followed by Task `A` bid (`coord_seq=1`): **both accepted** (no cross-task suppression). (2) Task `A` `"task_event(completed)"` (`seq=1`) arriving after Task `B` `"task_event(claimed)"` (`seq=2`): **completion accepted** and clears `local_task_table[A]`. (3) Same-task older/equal `(origin, mtype, tid)` `coord_seq` rejected. (4) `"outbid"` verifies `winner_id == env.sender_id` (`target_amv_id in (None, self.amv_id)`) and bid superiority; mismatched `winner_id != env.sender_id` or wrong `target_amv_id` rejected. (5) Relayed frame (`env.sender_id != payload["amv_id"]` or `hop_count > 0`) rejected in Stage 2C-3. |
| **T5** | Unit (Barrier) | Link-recovery barrier blocks stale pre-partition frames | After `UNREACHABLE -> SUSPECT/REACHABLE` at `t=50`, `"auction"`/`"outbid"`/`"cbba"`/`"task_event(claimed)"` with `created_at=18` dropped `"stale_pre_recovery"`; `"task_event(completed)"` with `created_at=18` **accepted** and aborts pursuit. |
| **T6** | Unit (Epistemic) | `UNKNOWN`, `LIVE_FRESH`, `LIVE_STALE`, `SUSPECT`, `UNREACHABLE`, startup-uncontacted vs `ISOLATED` | Undiscovered peers (`not in neighbor_reachability`) are `UNKNOWN`, never `UNREACHABLE`/`ISOLATED`; `NO_PEERS_DISCOVERED` past grace (`startup_isolated=True`) keeps `is_locally_partitioned()==False, is_locally_isolated()==False` while allowing zero-peer `T_settle=0`; `startup_isolated=False` at `t=2` prevents `T_settle=0` startup stampede; `LIVE_STALE` protects claims while excluded from balance/`R6`/`R7`; `SUSPECT` widens `T_settle` and keeps claims protected. |
| **T7** | Unit (Settle/Withdraw) | Independent per-task settling, shared bid/withdraw sequence order, & expiry | AMV `0` settling Task `A` from `t=10` receives Task `B` bursts at `t=12..16`: Task `A` clock unchanged (`last_meaningful_change_ts==10`). Switching `A -> B` emits `"auction"(action="withdraw", task_id=A, coord_seq=s+1)` clearing `A` at peers. Explicitly verify: (a) **older `"bid"` arriving after newer `"withdraw"` for same Task `A` is rejected** (no resurrection), (b) **older `"withdraw"` arriving after newer `"bid"` for same Task `A` is rejected**, and (c) dropped `"withdraw"` expires at `PROVISIONAL_BID_TTL_STEPS`. |
| **T8** | Unit (CBBA Snapshot) | Representable limits, complete snapshot sizing, indirect `z_k_j = m` rejection, & `main` import fix | Fresh subprocess `import cbba` succeeds without `main`. Nominal `15`-entry snapshot (`N=5`, widened `8b+8b` chunk header) encodes in `1,136 <= CBBA_MSG_BITS = 1152` bits as `1` packet with `CBBA_TTL_STEPS = 14`; under smaller budget (`768` bits or `30` entries), emits `num_chunks >= 2` (`<= 255`) with **zero silent truncation**. Verify `(origin_id, "cbba", -1)`: duplicate/lower `coord_seq` rejected; newer snapshot clears tasks omitted by sender `k`; `z_k_j in {None, i, k}` (post-barrier) updates `z[i]`, indirect `z_k_j = m` rejected (`cbba_indirect_ignored_count > 0`), completed tasks shielded. |
| **T8b** | Unit (Chunk Assembly) | Atomic chunk assembly edge cases, expiration, & bounded buffer memory | Explicitly verify ALL 6 atomic cases under multi-chunk snapshots (`num_chunks = 3`): (1) **missing/expired chunk:** `chunk 0` arrives, `chunk 1` dropped/TTL-expired $\rightarrow$ `y, z, s` & `_last_coord_seq_rx` stay 100% unchanged, incomplete buffer expires after `CBBA_CHUNK_BUFFER_TTL_STEPS` (`cbba_incomplete_expired_count == 1`); (2) **out-of-order chunks:** `chunk 2`, then `chunk 0` arrive $\rightarrow$ `y, z, s` unchanged; final `chunk 1` commits atomically; (3) **duplicate chunks:** `chunk 0` delivered twice with `chunk 1` missing $\rightarrow$ `cbba_duplicate_chunk_ignored == 1`, no commit; (4) **newer snapshot supersedes incomplete older:** `seq=5 chunk 0` buffered, then `seq=6 chunk 0 & 1` arrive $\rightarrow$ `seq=5` purged (`cbba_incomplete_superseded_count == 1`), `y, z, s` unchanged until `seq=6` finishes (late `seq=5 chunk 1` rejected at Step 5); (5) **bounded buffer memory:** `len(_pending_cbba_snapshot) <= N_AMVS` and at most `1` pending snapshot per peer across arbitrary churn; (6) **incomplete buffer never erases accepted state:** prior accepted `seq=4` remains intact throughout partial/expired `seq=5` failures. |
| **T9** | Integration (Partition) | Duplicate claims during partition & 1-hop reconnect resolution | Group A (`0`) and Group B (`1`) partitioned both claim `T0` cleanly; after healing to direct range, deterministic winner keeps `T0` and loser calls `release_current_task_local` + enters `FSM_ASSIGNMENT`. |
| **T10** | Integration (Duplicate) | Same-component duplicate reduction, post-delivery preemption & monotone completion | Under `NEGOTIATION_DELAY_ENABLED=True` + moderate PLP, connected `B4-2C3` reduces connected duplicate claim steps vs `B3-Async`; if forced simultaneous bids occur under packet drop, arrival of `"task_event"`/`"auction"` triggers clean `FSM_REACHING` preemption; delayed duplicate `"task_event(completed)"` keeps `tasks_completed_count == 1`. |
| **T11** | Unit (Exec & Safety) | `FSM_SERVING` protection, `energy <= 0.0` stop, & zero global `Task.status` reads in movement/arrival/serving | Serving AMV ignores `"auction"`/`"outbid"`, low availability, and `DEADLOCK_TIMEOUT`; `move_toward_task`, `check_task_reached`, `_move_patrol`, and `tick_serving` read strictly `TaskSpec` geometry + `local_task_table` (`Task.status="completed"` on global `Task` does not abort a partitioned AMV); `energy == 0.0` halts movement cleanly when `DECENTRALIZED_COORD_ENABLED=True`. |
| **T12** | Unit (Trust) | Reachability/staleness separation from `trust_score` | Sustained `SUSPECT`, `UNREACHABLE`, and stale telemetry never reduce `trust_score` or log trust violations; legacy `TrustScoreTracker` release routes via local release in decentralized mode. |
| **T13** | Regression & Config Limits | Stage 2C-1/2C-2/2C-3 validator bounds & legacy bit-for-bit parity | Existing `validate_stage2c_config()` tests + `LOCAL_TASK_STATE_ENABLED=True` parity + `NEIGHBOR_REACHABILITY_ENABLED=True` parity + full 152-test suite pass unchanged. Verify Tier B Stage 2C-3 rejects: `N_AMVS > 16`, `N_TASKS > 256`, `CBBA_MSG_BITS < 396 + 16*N_AMVS + 44`, `required_chunks > 255`, and `MESSAGE_TTL_ENABLED=True` with `CBBA_TTL_STEPS <= L_cbba_1hop_bound` (zero margin / expired under jitter). |

---

## 16. Implementation Sequence and File-Level Change Plan

Once approved, implement in this strict bottom-up order:
1. **`config.py`:** Add `REACHABILITY_COORD_ENABLED = False`, `ASYNC_SETTLE_*`, `PROVISIONAL_BID_TTL_STEPS`, `COORD_EWMA_FLOOR`, `COORD_RECOVERY_BARRIER_ENABLED`, `AUCTION_MSG_BITS`, `TASK_EVENT_MSG_BITS`, `CBBA_MSG_BITS = 1152`, `CBBA_TTL_STEPS = 14`, `CBBA_CHUNK_BUFFER_TTL_STEPS = 14`, `_compute_ocean_1hop_neg_bound(msg_bits=None)`, and Tier A/B Stage 2C-3 representable-limit, TTL-margin, & dependency validation inside `validate_stage2c_config()` (preserving Stage 2C-1/2C-2 contracts).
2. **`simulation.py`:** Implement `derive_local_task_view()`, `local_task_waiting_time` ticks, `build_local_epistemic_peer_view()`, `_coord_seq_*` / `recovery_barrier_ts` hooks inside `on_valid_telemetry_liveness()`, `ingest_coord_envelopes()`, `ingest_task_event()`, local patrol/reach/serve/release mutators, `energy <= 0.0` stop guard under `DECENTRALIZED_COORD_ENABLED`, and per-AMV `rule_engine` ownership.
3. **`symbolic_rules.py`:** Add local `is_assignment_safe_local(amv, tk_view, peer_view, remaining_tasks)` + R3/R5/R6/R7 local helpers using `local_task_table` and `LIVE_FRESH` peers only, keeping legacy signatures intact.
4. **`consensus.py` & `cbba.py`:** Break `cbba.py:318` circular `main` import; add `TaskAuctionState`, `compute_benefit_local`, `compute_cbba_benefit_local`, `compute_adaptive_settle_steps`, `MieleConsensus.step_async_for_amv`, and `CBBAAllocator.step_async_for_amv` returning `OutboundMessageDescriptor` dicts (zero `comms_mesh` argument).
5. **`main.py`:** Gate off `Fix 3`, `[FAST PATH]`, `[IMMEDIATE RESET]`, untyped `deliver_messages(t)`, legacy synchronous `run_auction_round` / `run_edmc`, and global `mt` under `DECENTRALIZED_COORD_ENABLED=True`; add per-AMV typed `deliver_envelopes` -> `amv.ingest_coord_envelopes` -> `step_async_for_amv` -> priority-ordered `_dispatch_coord_outbound` TX loop and unilateral `DEADLOCK_TIMEOUT` local release.
6. **`tests/test_stage2c_allocation.py`:** Implement and verify full Stage 2C-3 test matrix `T1–T13` plus complete `tests/ run_adversarial_test.py` regression (`comms.py` untouched).

---

## 17. Recorded Design Decisions, Scope Boundaries, and Remaining Notes

### 17.1 Recorded Design Decisions (Confirmed Stage 2C-3 Boundaries)

- **Decision A — Pre-Partition Claims Held Until Stage 2C-5 Lease Fencing:** Tasks locally recorded as `"claimed"` before a neighbor dies (energy depletion / fault) or becomes permanently partitioned remain marked `"claimed"` inside survivor `local_task_table` structures throughout Stage 2C-3. Timed claim-lease expiration and `(tid, amv_id)` task-specific fencing (`CLAIM_LEASE_TTL`, lease renewal) remain cleanly scoped to Stage 2C-5 rather than risking premature duplicate physical execution during Stage 2C-3.
- **Decision B — Unilateral Deadlock Recovery & Per-Task Cooldown (No Healthy-Peer Pause/Reset):** Under `DECENTRALIZED_COORD_ENABLED=True`, Stage 2C-3 disables legacy global `[FAST PATH]`, global synchronous `run_edmc`, and global `[IMMEDIATE RESET]`, and replaces global deadlock handling with unilateral `DEADLOCK_TIMEOUT = 30` recovery: only the deadlocked AMV releases its own current task (`record_local_release` + `"task_event(released)"`) and sets a `10`-step per-task `rebid_cooldown_until[tid]` (`RECOVERY_BACKOFF_BASE`). Healthy peers are never globally paused or reset. Normalized component EDMC and `K_rec = 3` blacklisting follow in Stage 2C-4.
- **Decision C — `comms.py` Remains Untouched; Separate `"task_event"` Accounting:** Stage 2C-3 makes zero modifications to `comms.py` (preserving all Stage 2B transport physics and regression tests). Because `"task_event"` is not added to `comms.NEGOTIATION_MESSAGE_TYPES`, `"task_event"` frames are accounted for in `CommsMesh` aggregate transport counters (`messages_offered`, `messages_received`, `messages_consumed`, `offered_bits`, `drop_reasons`) paired with dedicated Stage 2C-3 per-message-type dispatch counters inside `main.py` rather than `comms.negotiation_stats`.

### 17.2 Deferred Scope & Engineering Notes

1. **Direct 1-Hop Scope for Both Auction & CBBA Winners:** `"auction"` / `"outbid"` / `"task_event"` stay 1-hop (`env.sender_id == origin_id`) and `CBBAAllocator` rejects indirect third-party `z_k_j = m` entries; multi-hop `reach_vector`, signed relay provenance, and multi-hop `state_sync` arrive in Stages 2C-4/2C-5.
2. **Legacy `"outbid"` Payload Target Fallback:** Because existing `consensus.py:338-343` `"outbid"` dicts omit `"target_amv_id"` (relying on `env.receiver_id`), receiver-side schema validation accepts `"target_amv_id" in (None, self.amv_id)` alongside Step 1's mandatory `env.receiver_id == self.amv_id` check while all Stage 2C-3 outbound `"outbid"` descriptors set `"target_amv_id"` explicitly.

---

## 18. Final Implementation-Readiness Assessment

**Verdict: `READY FOR IMPLEMENTATION` (upon explicit implementation authorization for Stage 2C-3 coding).**

All technical issues raised across the review passes—Issues A–E, `comms.py` `"task_event"` compatibility (**Decision C**), direct-only CBBA adoption, probabilistic vs. guaranteed duplicate-claim framing, provisional bid withdrawal + bounded expiry, startup-uncontacted vs. confirmed-isolation terminology, the 4-layer physical execution / local task-state boundary, `(origin_id, message_type, task_id)` vs. complete-snapshot `(origin_id, "cbba", -1)` sequence tracking, widened `8b+8b` chunk headers + exact representable limits (`N_AMVS <= 16`, `N_TASKS <= 256`, `MAX_CBBA_CHUNKS = 255`) + `CBBA_MSG_BITS = 1152`, strict `>` TTL margin fix (`CBBA_TTL_STEPS = 14`), bounded atomic chunk assembly (`_pending_cbba_snapshot` + `CBBA_CHUNK_BUFFER_TTL_STEPS = 14`), verified `outbid` origin (`winner_id == env.sender_id`), and recorded Decisions A & B—are resolved and verified against committed `TAAS` (`0a0d88b`) with zero internal contradictions. Implementation will not begin until you explicitly approve proceeding to Stage 2C-3 coding.
