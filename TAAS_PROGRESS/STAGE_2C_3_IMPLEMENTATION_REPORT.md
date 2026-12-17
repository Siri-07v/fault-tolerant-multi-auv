# STAGE 2C-3 IMPLEMENTATION REPORT: ERG-AA (EPISTEMIC & REACHABILITY-GATED ASYNCHRONOUS ALLOCATION)

- **Branch:** `TAAS`
- **Base Commit:** `efd07c94bee319032aeefe3260bda069007cf5fa` (`2C_3 changes`, fast-forwarded atop `0a0d88b82a6ef2d4b3e0e04e5582ea633372ee4c`, `4ecfe94e3e7ba0e3d90bf6ee7b4a9590d46762c0`, `aa9065dac574aa796da198136d82e0f970c82f5d`, `684d406ead6d7eb7d003e266cd7380469d0c4684`, and `ccbf03a25ab1355679df0e1e30d48a4b0536ad8f`), plus uncommitted Stage 2C-3 hardening and gap-closing test additions in the working tree. Not committed or pushed.
- **Design Baseline:** [`STAGE_2C_3_AUDIT_AND_DESIGN.md`](STAGE_2C_3_AUDIT_AND_DESIGN.md)
- **Preserved Baselines (`main`, `origin/main`, `comms.py`, SmartCom ML Artifacts):**
  - `main` & `origin/main` untouched at `cefcc6a334db62f0d76678af076db233bcebe158` (`git diff cefcc6a main` empty).
  - `comms.py` untouched (`git diff 684d406..HEAD -- comms.py` and `git diff -- comms.py` empty).
  - Original SmartCom artifacts untouched (`fault_classifier_best.pt`: `51362A9C341314A00C09700A4F641FEC18B062B0DD01FC029CCAFA6A2A2A1BFD`; `scaler.pkl`: `96E3F261436178ABD3CA6741EBF210556292B0FDDAB71B164D94D3DD03300062`; `openset_params.pkl`: `C993339745CC29B4890D26B22533D4CE3400BAAA02C27A6F786E3521B024C31C`).

---

## 1. Files Modified / Created Across Stage 2C-3

*(Combined `0a0d88b..efd07c9` commit plus working-tree fixes and test additions on top of `efd07c9`; zero modifications to `comms.py`.)*

| File | Purpose of Stage 2C-3 Changes (Commit `efd07c9` + Working Tree Hardening) |
| :--- | :--- |
| `config.py` | Added opt-in `REACHABILITY_COORD_ENABLED = False`, adaptive settling parameters (`ASYNC_SETTLE_*`, `PROVISIONAL_BID_TTL_STEPS`, `COORD_EWMA_FLOOR`, `COORD_RECOVERY_BARRIER_ENABLED`), wire-budget/TTL constants (`AUCTION_MSG_BITS`, `TASK_EVENT_MSG_BITS`, `CBBA_MSG_BITS = 1152`, `CBBA_TTL_STEPS = 14`, `CBBA_CHUNK_BUFFER_TTL_STEPS = 14`, 4-bit AMV / 8-bit task / 8-bit chunk limits), `_compute_ocean_1hop_delay_bound_for_bits()`, `_compute_ocean_1hop_neg_bound()`, and Tier A/B Stage 2C-3 checks in `validate_stage2c_config()` preserving all Stage 2C-1/2C-2 contracts. |
| `simulation.py` | Added `LocalTaskView`, `derive_local_task_view()`, `build_local_epistemic_peer_view()`, local waiting/view accessors, task-scoped (`(origin, mtype, tid)`) & CBBA (`(origin, "cbba", -1)`) TX/RX sequence watermarks, `recovery_barrier_ts` updates on `UNREACHABLE` recovery, 7-step `ingest_coord_envelopes()` (working tree: gated Step 6 recovery barrier on `REACHABILITY_COORD_ENABLED and COORD_RECOVERY_BARRIER_ENABLED`), `ingest_task_event()`, bounded `_pending_cbba_snapshot` atomic chunk assembly & `cleanup_expired_cbba_buffers()`, `TaskSpec`/`local_task_table`-only patrol/move/arrival/serving/completion, `energy <= 0.0` stop guards, `FSM_SERVING` `should_reallocate()` protection, per-AMV `rule_engine` ownership, and decentralized `AMV.__repr__()` isolation (working tree). |
| `symbolic_rules.py` | Added local neuro-symbolic evaluation (`check_collision_radius_local()`, `check_priority_override_local()`, `run_fleet_audit_local()`, `evaluate_fleet_local()`, `evaluate_pre_assignment_local()`, `is_assignment_safe_local()`) using strictly `local_task_table` and `LIVE_FRESH` peers (`STALE`/`SUSPECT`/`UNREACHABLE`/`UNKNOWN` excluded), leaving legacy interfaces untouched. |
| `consensus.py` | Added `OutboundMessageDescriptor`, `TaskAuctionState`, `compute_benefit_local()`, `compute_adaptive_settle_steps()`, and pure local `MieleConsensus.step_async_for_amv(amv, validated_msgs, current_timestep)` with independent per-task settling, provisional bid withdrawal (`action="withdraw"`), bounded `PROVISIONAL_BID_TTL_STEPS` expiry, `FSM_SERVING` protection, and deterministic preemption. Working tree added `c_seq >= candidate_coord_seq` guard on withdrawals and Step 3b provisional withdrawal on pause / low energy / low availability inside `FSM_ASSIGNMENT`. |
| `cbba.py` | Removed circular `from main import SymbolicRuleEngine` (`L10` imports from `symbolic_rules`), implemented `measure_cbba_wire_bits()`, `encode_cbba_chunks()` (non-truncating 8b+8b chunk framing), `compute_cbba_benefit_local()`, `compute_path_score_local()`, and pure local `CBBAAllocator.step_async_for_amv(amv, validated_msgs, current_timestep)` with corrected Phase A/B/C/D order, direct-only `z_k_j in (None, i, k)` adoption, throttled complete snapshots (`CBBA_TTL_STEPS = 14`), and working-tree Step A chunk-buffer cleanup + cooldown/ineligible bundle purging. |
| `main.py` | Integrated typed per-AMV `deliver_envelopes -> ingest_coord_envelopes -> drain_coord_inbox -> step_async_for_amv -> _dispatch_coord_outbound()` loop and write-only `_sync_ground_truth_completion()` sink under `DECENTRALIZED_COORD_ENABLED=True`; skipped untyped `deliver_messages(t)`; disabled legacy `[FAST PATH]`, global `run_edmc`, `[IMMEDIATE RESET]`, and `Fix 3`; added unilateral `DEADLOCK_TIMEOUT = 30` recovery + `RECOVERY_BACKOFF_BASE = 10` cooldown; routed local rule audit; working tree guarded Steps `4b`/`4c` (`enter_patrol`) against moving `energy <= 0.0` AMVs. |
| `security/trust.py` | Updated `TrustScoreTracker.update_trust_scores()` under `DECENTRALIZED_COORD_ENABLED=True` to release local tasks via `amv.release_current_task_local()` and queue `"task_event"` descriptors rather than mutating shared global `Task` objects. |
| `tests/test_stage2c_allocation.py` | Implemented `T1–T13`, `T8b`, plus Stage 2C-3 gap-closing tests: `T2` active `comms.graph` / NetworkX runtime spy, `T3b` untyped `deliver_messages()` spy, `T7(d)` pause withdrawal, `T10b` connected `B3-Async` vs `B4-2C3` delay+loss comparison, `T11b` end-to-end 30-step unilateral deadlock timeout + 10-step cooldown + CBBA purge, and `T13` `required_chunks > MAX_CBBA_CHUNKS` Tier B rejection + all 6 baseline smoke runs (`B1-Legacy`, `B2-Oracle`, `B3-Async-Auction`, `B3-Async-CBBA`, `B4-2C3-Auction`, `B4-2C3-CBBA`). |
| `TAAS_PROGRESS/STAGE_2C_3_IMPLEMENTATION_REPORT.md` | Created this implementation and verification report. |

---

## 2. Architecture & Design Compliance

1. **Five-Layer Decoupled Coordination Pipeline:** `main.py` owns `CommsMesh` (`deliver_envelopes`, `graph.neighbors`, `send_message`); `AMV` owns ingress validation (`ingest_coord_envelopes`, `local_task_table`, `neighbor_reachability`, `neighbor_telemetry`, `rule_engine`); `MieleConsensus` and `CBBAAllocator` expose pure `step_async_for_amv(amv, validated_msgs, current_timestep)` returning `OutboundMessageDescriptor` dicts with zero access to `comms_mesh`, global `tasks`, or sibling `AMV` objects.
2. **Epistemic Peer Model (`LIVE_FRESH` vs. `LIVE_STALE` / `SUSPECT` / `UNREACHABLE` / `UNKNOWN`):** `UNKNOWN` peers never inflate partition detection or `T_settle = 0` during startup grace (`t <= PARTITION_STARTUP_GRACE_STEPS`). `NO_PEERS_DISCOVERED` past grace sets `startup_isolated = True` (`T_settle = 0` liveness policy, distinct from `ISOLATED`). `REACHABLE + STALE` peers preserve existing `OwnerSlot` claims while being excluded from `compute_benefit_local`, `R6`, and `R7`.
3. **Recovery Barriers & Monotone Completion:** Reconnection (`UNREACHABLE -> SUSPECT/REACHABLE`) sets `recovery_barrier_ts[sid] = recv_t`. When `REACHABILITY_COORD_ENABLED=True` and `COORD_RECOVERY_BARRIER_ENABLED=True`, pre-barrier `"auction"`, `"outbid"`, `"cbba"`, and non-completed `"task_event"` frames are dropped (`stale_pre_recovery_drops`), while `"task_event(status='completed')"` bypasses the barrier cleanly. When `REACHABILITY_COORD_ENABLED=False` (`B3-Async`), Step 6 barrier gating stays inactive.
4. **Independent Per-Task Settling, Withdrawal & Bounded Expiry:** `TaskAuctionState` tracks each `(amv_id, tid)` independently so bursts on Task `B` do not reset Task `A`'s settling clock. Switching targets, exiting `FSM_ASSIGNMENT`, pausing, or losing availability/energy emits `"auction"(action='withdraw')` on the shared `("auction", tid)` monotonic sequence stream, backed up by `PROVISIONAL_BID_TTL_STEPS = 20`.
5. **Complete Versioned Sparse CBBA Snapshots & Atomic Assembly:** `encode_cbba_chunks()` encodes exact `396 + 16*N_AMVS + 44*entry_count` bits (`1,136 <= 1,152` bits at nominal `N=5, M=15` in `1` chunk with `CBBA_TTL_STEPS = 14`) and splits without truncation into up to `255` chunks when larger budgets require fragmentation. Receivers buffer at most `1` pending snapshot per peer inside `_pending_cbba_snapshot` (TTL `CBBA_CHUNK_BUFFER_TTL_STEPS = 14`), never mutating `(y, z, s)` or `_last_coord_seq_rx[(origin, "cbba", -1)]` until all chunks arrive. Only 1-hop direct claims (`z_k_j in (None, i, k)`) are adopted.
6. **Physical Execution & Deadlock/Trust Safety:** Movement, patrol, arrival, and serving use `TaskSpec` + `local_task_table` only; `_sync_ground_truth_completion()` updates global `tasks` strictly as a write-only reporting sink. `FSM_SERVING` is protected from outbids, auction preemptions, `should_reallocate()`, and deadlock timeout (aborted only on peer `CompletionEvent` or `energy <= 0.0`). Deadlock timeout (`DEADLOCK_TIMEOUT = 30`) releases only the deadlocked AMV's own task with `RECOVERY_BACKOFF_BASE = 10` step cooldown, preserving healthy peers and keeping `trust_score` independent of link reachability.

---

## 3. Configuration Parameters (`config.py`)

- `REACHABILITY_COORD_ENABLED = False` (Tier B requires `DECENTRALIZED_COORD_ENABLED=True`, `LOCAL_TASK_STATE_ENABLED=True`, `NEIGHBOR_REACHABILITY_ENABLED=True`)
- `ASYNC_SETTLE_MARGIN_STEPS = 2`, `ASYNC_SETTLE_SUSPECT_BONUS_STEPS = 4`, `ASYNC_SETTLE_MAX_STEPS = 16`, `PROVISIONAL_BID_TTL_STEPS = 20`, `COORD_EWMA_FLOOR = 0.40`, `COORD_RECOVERY_BARRIER_ENABLED = True`
- `AUCTION_MSG_BITS = 512`, `TASK_EVENT_MSG_BITS = 512`, `CBBA_MSG_BITS = 1152`, `CBBA_TTL_STEPS = 14`, `CBBA_CHUNK_BUFFER_TTL_STEPS = 14`
- Wire limits enforced in Tier B (`REACHABILITY_COORD_ENABLED=True`): `MAX_AMV_ID = 15` (`N_AMVS <= 16`), `MAX_TASK_ID = 255` (`N_TASKS <= 256`), `MAX_CBBA_CHUNKS = 255`, `MAX_CBBA_CHUNK_IDX = 254`, `CBBA_WIRE_FIXED_BASE_BITS = 396`, `CBBA_ENTRY_BITS = 44`, `required_chunks <= 255`, plus TTL latency-margin checks under `MESSAGE_TTL_ENABLED=True`.

---

## 4. Complete Test Coverage & Exact Regression Results

All verification commands below were executed after all code and test edits (`-B` / `PYTHONDONTWRITEBYTECODE=1`, with test-generated `byz_simulation_run.log` and tracked `.pyc` files restored cleanly afterward):

1. **Syntax Compilation:**
   - Command: `$env:PYTHONDONTWRITEBYTECODE='1'; python -B -m py_compile config.py simulation.py symbolic_rules.py consensus.py cbba.py main.py comms.py metrics.py physics.py security/trust.py tests/test_stage2c_allocation.py`
   - Result: Exit code `0`.

2. **Full Pytest Regression Suite (`tests/`):**
   - Command: `python -B -m pytest tests/ -v`
   - Result: **`166 passed in 37.59s`** (`0` failed, `0` skipped, `0` deselected):
     - `tests/test_stage2c_allocation.py`: **`16` passed** (`T1`–`T13`, `T8b`, `T2` `comms.graph`/NetworkX runtime spy, `T3b` untyped `deliver_messages` runtime spy, `T7(d)` pause withdrawal, `T10b` connected `B3-Async` vs `B4-2C3` delay+loss comparison, `T11b` 30-step unilateral deadlock timeout + 10-step cooldown + CBBA purge, `T13` `MAX_CBBA_CHUNKS` rejection & `B1`/`B2`/`B3-Async`/`B4-2C3` baseline smoke runs)
     - `tests/test_stage2c_foundation.py`: **`34` passed** (Stage 2C-1 preserved)
     - `tests/test_stage2c_reachability.py`: **`37` passed** (Stage 2C-2 preserved)
     - `tests/test_comms_config.py`: **`14` passed** (Stage 2B config preserved)
     - `tests/test_comms_model.py`: **`28` passed** (Stage 2B comms preserved)
     - `tests/test_telemetry_pipeline.py`: **`13` passed** (Stage 2B telemetry preserved)
     - `tests/test_comms_metrics.py`: **`17` passed** (Stage 2B metrics preserved)
     - `tests/test_ml_split.py`: **`7` passed** (Stage 2A ML split & single-pass inference preserved)

3. **Adversarial & Byzantine Regression Suite:**
   - Command: `python -B run_adversarial_test.py`
   - Result: Exit code `0` (`Byzantine Run (Seed 42)`: `10/15`, Mean Task Delay `34.87`; `Clean Run (Seed 42)`: `11/15`, Mean Task Delay `32.80`).

4. **Measured Matched-Seed Benchmarks Observed Inside `T10b` & `T11b`:**
   - `T10b` (80 steps, `NEGOTIATION_DELAY_ENABLED=True`, `TX_SERIALIZATION_DELAY_ENABLED=True`, `COMM_JITTER_MS=150.0`):
     - Nominal packet loss (`FIXED_SEED=42`, `STRESS_SCENARIO="none"`): `B3-Async` `(tasks_completed=6, connected_duplicate_claim_steps=3, duplicate_physical_execution_count=0)` vs. `B4-2C3` `(tasks_completed=4, connected_duplicate_claim_steps=0, duplicate_physical_execution_count=0)`.
     - Intermittent fade (`FIXED_SEED=7`, `STRESS_SCENARIO="comm_blackout"`, `t=10..25`): `B3-Async` `(tasks_completed=4, connected_duplicate_claim_steps=24, duplicate_physical_execution_count=0)` vs. `B4-2C3` `(tasks_completed=5, connected_duplicate_claim_steps=0, duplicate_physical_execution_count=0)`.
   - `T11b` (75 steps, `STRESS_SCENARIO="mass_fault"`, `STRESS_START_TIMESTEP=12`, `AVAILABILITY["actuator_degraded_severe"]=0.20`, `FIXED_SEED=42`): `deadlock_timeout_fires=3` (`AMV0`, `AMV1`, `AMV2`), `mt_before == mt_after`, and `rebid_cooldown_until = {tid: t_release + 10}` enforced cleanly.

---

## 5. Known Limitations & Intentionally Deferred Work

1. **1-Hop Coordination Scope:** `"auction"`, `"outbid"`, `"task_event"`, and directly verifiable `"cbba"` claims (`z_k_j in (None, i, k)`) operate strictly across 1-hop direct links. Multi-hop `reach_vector`, signed relay provenance, and indirect third-party bundle propagation are deferred to Stages 2C-4 / 2C-5.
2. **Pre-Partition Orphaned Claims:** Tasks claimed just prior to permanent peer energy depletion or long partition stay `"claimed"` in survivor `local_task_table` structures until Stage 2C-5 introduces `CLAIM_LEASE_TTL` lease expiration and `(tid, amv_id)` sequence fencing (`fenced_up_to_seq`).
3. **Anti-Entropy Reconciliation (`state_sync`):** Silent multi-hop reconnects and diverged CBBA `(y, z, s)` states without fresh `"task_event"` transmissions await Stage 2C-5 `join_task_knowledge()` + `state_sync`.
4. **Component EDMC & `K_rec = 3` Blacklist:** Stage 2C-3 uses unilateral per-AMV `DEADLOCK_TIMEOUT = 30` recovery + 10-step cooldown (`DEADLOCK_TIMEOUT` threshold triggers at `deadlock_ticks > 30`, i.e., 31st consecutive `FSM_DEADLOCK` step). Normalized component EDMC and exponential recovery blacklisting belong to Stage 2C-4.
5. **Decentralized Peer Trust Evaluation:** Replacing `main.py`'s legacy `trajectory_log` reader in `TrustScoreTracker` belongs to Stage 2C-4+/2D.
6. **Large-Scale Statistical Sweeps:** Smoke runs (`20` steps) and 2-seed comparisons (`75–80` steps) establish correctness and mechanism behavior; 25-seed factorial statistical evaluations belong to Stages 2C-6 / 2C-7.
