# STAGE 2C FINAL APPROVAL SPECIFICATION (V2)

> **Document Status:** Final Pre-Implementation Sign-Off Specification (V2) on branch `TAAS` (Stage 2B baseline commit `684d406`).  
> **Preservation Guarantee:** Design-only pass. Zero source code, configuration defaults, tests, ML artifacts, Stage 2B communication code, SmartCom `main`, or Git history modified. Stage 2C-1 has not started.

---

## 1. Summary of Resolutions from `STAGE_2C_FINAL_APPROVAL.md`

1. **EDMC Simultaneous Epoch Initiation & Adoption (Section 2):** Added a complete `adopt_edmc_epoch()` procedure requiring accumulator reset, local `(p_i, w_i, u_i)` reinitialization, forced contribution broadcast under the winning epoch, two-phase convergence horizon ($2 \cdot T_{\text{hop-wave}}(\hat{D}_{\text{safe}})$), strict stale-epoch drop, and a full 5-AMV trace with simultaneous initiators `(2, 0)` and `(2, 1)`.
2. **Partition Ownership Guarantees vs. Global Uniqueness (Section 3):** Explicitly separated **component-local ownership** during partitions (where two disconnected components may temporarily claim/execute the same task due to local fencing vs. unseen renewals) from **post-reconciliation convergence** (`join_task_knowledge` + `derive_effective_ownership` + `completions` G-Set + duplicate physical execution reporting).
3. **Canonical `OwnerSlot` Float Normalization (Section 4):** Added `normalize_float()` (`-0.0 -> +0.0`, `round(f, 12)`), explicit `math.isfinite` rejection of `NaN`/`+inf`/`-inf`, `json.dumps(..., allow_nan=False)`, and corresponding property tests.
4. **Expanded Validation Matrix (Section 5):** Added all newly requested simultaneous-epoch, partition split-brain, duplicate physical completion, and float-normalization tests (`T11–T17`) alongside `T1–T10`.

---

## 2. EDMC Simultaneous Epoch Initiation, Adoption & Convergence

### 2.1 Deterministic Epoch Order & Two-Phase Horizon
Every EDMC message carries `epoch = (epoch_seq: int, initiator_id: int)` and `epoch_started_at: int`:
- **Total Order:** `(s1, i1) > (s2, i2) <=> (s1 > s2) or (s1 == s2 and i1 > i2)`. Thus `(2, 1) > (2, 0)` deterministically at every node.
- **Stale Epoch Guard:** Any received `edmc` envelope with `msg.epoch < amv.current_edmc_epoch` is **unconditionally discarded** before inspecting its payload.
- **Two-Phase Dissemination + Aggregation Horizon:**
  If initiator $b$ starts a winning epoch at $t_0 = \texttt{epoch\_started\_at}$, its announcement takes up to $T_{\text{wave}}(\hat{D}_{\text{safe}}) = \hat{D}_{\text{safe}} \cdot (L_{\max,1}^{\text{edmc}} + (R_{\text{tx}}-1)\Delta_{\text{edmc}})$ steps to reach the farthest adopter $a$, and adopter $a$'s reinitialized contribution takes up to $T_{\text{wave}}(\hat{D}_{\text{safe}})$ steps to propagate back across the component. Therefore, AMV $i$ evaluates epoch completion at:
  $$t \ge \texttt{edmc\_epoch\_started\_at} + 2 \cdot T_{\text{wave}}(\hat{D}_{\text{safe},i})$$
  (With $L_{\max,1}^{\text{edmc}}=6, R_{\text{tx}}=2, \Delta_{\text{edmc}}=3 \implies T_{\text{wave}}(\hat{D}) = 9\hat{D}$: `18` steps for 1-hop clique, `< DEADLOCK_TIMEOUT = 30`; for $\hat{D}\ge 2$, `36–72` steps where local `DEADLOCK_TIMEOUT=30` remains safely bounded for individual recovery per `STAGE_2C_FINAL_APPROVAL.md` Section 7.)

### 2.2 Complete Epoch Adoption Procedure
When AMV $i$ receives an `edmc` envelope with `msg.epoch > amv.current_edmc_epoch` (e.g., AMV 0 on `(2, 0)` receives `(2, 1)` from AMV 1):

```python
def adopt_edmc_epoch(amv, msg, current_t):
    # 1. Reset ALL accumulators and tx counters from the superseded epoch
    amv.current_edmc_epoch = tuple(msg["epoch"])
    amv.edmc_epoch_started_at = int(msg["epoch_started_at"])
    amv.edmc_adopted_at = current_t
    amv.edmc_tx_count = 0
    amv.edmc_last_tx_ts = -1
    amv.edmc_received_deadlock_alert = False

    # 2. Reinitialize contribution strictly from AMV i's CURRENT local state
    p_i = 1 if amv.fsm_state in (FSM_REACHING, FSM_SERVING) else (0 if amv.fsm_state == FSM_DEADLOCK else -1)
    w_i = 1 if amv.has_uncompleted_work_local() else 0
    u_i = 1 if (amv.energy > 0.0 and (amv.availability >= config.BID_AVAILABILITY_THRESHOLD
                                      or (amv.fsm_state == FSM_DEADLOCK and not amv.bidding_disabled))) else 0

    # 3. Merge winning-epoch payload onto fresh local contribution
    amv.edmc_M = max(p_i, int(msg["proposal_code"]))
    amv.edmc_W = w_i | int(msg["has_uncompleted_work"])
    amv.edmc_U = u_i | int(msg["has_usable_capacity"])
    if msg.get("deadlock_alert") or amv.fsm_state == FSM_DEADLOCK:
        amv.edmc_received_deadlock_alert = True

    # 4. MANDATORY: Force broadcast of merged contribution under the winning epoch
    #    (Required even if msg["proposal_code"] >= p_i, so peers receive i's fresh
    #     (p_i, w_i, u_i) and overwrite any older simultaneous epoch such as (2, 0).)
    amv.edmc_pending_broadcast = True
```

### 2.3 Five-AMV Simultaneous Epoch Trace (`(2, 0)` vs. `(2, 1)`)
Consider a connected 1-hop clique of AMVs `{0, 1, 2, 3, 4}` ($\hat{D}_{\text{safe}} = 1 \implies T_{\text{eval}} = 18$ steps), where prior epoch was `(1, 0)`:
1. **`t = 40` (Simultaneous Initiation):**
   - **AMV 0** (in `FSM_DEADLOCK`, $p_0=0, w_0=1, u_0=1$) initiates **`(2, 0)`** (`epoch_started_at = 40`) and broadcasts `(epoch=(2,0), M=0, W=1, U=1, alert=True)`.
   - **AMV 1** (just dropped `SERVING -> IDLE`, $p_1=-1, w_1=1, u_1=1$) independently initiates **`(2, 1)`** (`epoch_started_at = 40`) and broadcasts `(epoch=(2,1), M=-1, W=1, U=1, alert=False)`.
   - **AMVs 2, 3, 4** are `FSM_IDLE` (`p=-1, w=1, u=1`) still on `(1, 0)`.
2. **`t = 44` (Arrival & Deterministic Adoption):**
   - **AMV 0** receives `(2, 1)` from AMV 1. Because `(2, 1) > (2, 0)`, AMV 0 calls `adopt_edmc_epoch`: discards `(2, 0)`, resets from its current state `(p_0=0, w_0=1, u_0=1)`, merges AMV 1's `(-1, 1, 1)` $\to$ `(M=0, W=1, U=1, alert=True)`, and **broadcasts `(epoch=(2,1), M=0, W=1, U=1, alert=True)`** at `t=44`.
   - **AMV 1** receives `(2, 0)` from AMV 0. Because `(2, 0) < (2, 1)`, AMV 1 **drops `(2, 0)`** without touching `(2, 1)`.
   - **AMVs 2, 3, 4** receive `(2, 1)` (from AMV 1 at `t=44` or AMV 0 at `t=48`), adopt `(2, 1)`, inject their own `(-1, 1, 1)`, and broadcast under `(2, 1)`. Any delayed `(2, 0)` arriving at AMVs 2, 3, 4 after adopting `(2, 1)` is dropped as stale.
3. **`t = 48..50` (Aggregation Complete) & `t = 58` (Valid Decision):**
   - AMV 1 receives AMV 0's `(2, 1)` contribution `(M=0, W=1, U=1, alert=True)` by `t=48..50` and raises `edmc_M` from `-1` to `0`.
   - At `t = 40 + 18 = 58`, all 5 AMVs (`0..4`) have received all 5 contributions under `(2, 1)` and hold `(M*=0, W*=1, U*=1)`, **confirming component deadlock validity** under Conditions C1–C4 (stable connectivity, no epoch invalidation/supersession during `[40, 58]`, spanning delivery succeeded).

---

## 3. Ownership Guarantees: During Partitions vs. After Reconciliation

Stage 2C explicitly rejects the false claim that local fencing guarantees globally unique task ownership across disconnected components:

| Property | Within a Connected Component (During Partition) | Across Disconnected Components (During Partition) | After Reconnection & `state_sync` Convergence |
|---|---|---|---|
| **What a component may believe locally** | Any `TaskKnowledge[tid]` state derived from its own executions, peer updates inside $C_i$, and local two-guard lease fences (`PARTITIONED`/`SUSPECTED_FAILED` + expired lease). | Component $A$ may fence AMV $0$'s expired claim and reassign `T1` to AMV $1$, while Component $B$ (containing AMV $0$) continues believing AMV $0$ owns `T1` (and AMV $0$ may renew or complete `T1`). | Both components exchange `TaskKnowledge[tid]` (`completions`, `claims_by_amv`, `fenced_up_to_seq`) and converge via `join_task_knowledge`. |
| **Global uniqueness guarantee** | **Component-local uniqueness** (convergent inside $C_i$ after $T_{\text{settle}}$ and delivery). | **NOT GUARANTEED.** Both $A$ and $B$ can temporarily claim—and physically execute—the same task `tid`. | **Restored deterministically:** Either `completions` dominates (`completed`), or `derive_effective_ownership` picks a unique single winner (`serving > claimed`, then `(-bid, claimed_at, amv_id)`), and the loser aborts immediately. |
| **Why fencing alone cannot ensure global uniqueness** | — | Because a partition prevents $B$ from seeing $A$'s fence and prevents $A$ from seeing $B$'s lease renewals or physical progress (fundamental FLP/CAP partition behavior). | If AMV $0$ renewed `seq=2 > fenced=1`, `0`'s `seq=2` and `1`'s `seq=1` are both active after merge and resolved deterministically by `derive_effective_ownership`; if $0$ did not renew (`seq=1 <= fenced=1`), $0$ yields to $1$. |
| **Duplicate physical execution handling** | Prevented unless extreme delay/loss exceeds $T_{\text{settle}}$. | Possible when $A$ and $B$ both reach & serve `tid` before merging. | **Detected & reported:** `TaskKnowledge[tid].completions` (G-Set) retains all distinct `CompletionEvent`s (`len(completions) > 1` flags duplicate physical completion; aborts on reconnect log wasted `Reaching`/`Serving` steps). Mission completion counts unique `tid`s **once**. |

---

## 4. Canonical `OwnerSlot` Normalization & Validation Rules

### 4.1 Normalization & Pre-Merge Rejection
Every `OwnerSlot` is validated and normalized **before** entering `join_task_knowledge` or `_slot_order_key`:
1. **Strict Type & Finiteness Checks:**
   - Reject if `bid_value` is `bool`, not `(int, float)`, or `not math.isfinite(float(bid_value))` (**explicitly rejecting `NaN`, `+inf`, `-inf`**).
   - Reject if `amv_id` not in `0..N_AMVS-1`, `seq < 1`, `status not in {"released", "claimed", "serving"}`, or any timestamp/dwell integer is `bool`, non-int, or `< 0` (`serving_started_at` allowed `None` or `>= 0`), or `lease_expires_at < claimed_at` (when `status != "released"`).
2. **Floating-Point Normalization (`normalize_float`):**
   ```python
   def normalize_float(val) -> float:
       if isinstance(val, bool) or not isinstance(val, (int, float)):
           raise ValueError(f"Non-numeric float: {val!r}")
       f = float(val)
       if not math.isfinite(f):
           raise ValueError(f"Non-finite float rejected: {val!r}")
       if f == 0.0:
           return 0.0  # Canonicalizes both -0.0 and +0.0 to +0.0
       return round(f, 12)
   ```
3. **Deterministic Canonical Serialization (`allow_nan=False`):**
   `_slot_order_key(s)` applies `normalize_float(s.bid_value)` and encodes all 9 fields using `json.dumps(..., sort_keys=True, separators=(",", ":"), allow_nan=False)`.
   - Thus `-0.0` and `0.0` produce identical normalized floats (`0.0`) and identical JSON (`"bid_value":0.0`), while any `NaN`/`Inf` raises `ValueError` and is rejected cleanly at ingestion.
   - Total order and antisymmetry (`_slot_order_key(a) == _slot_order_key(b) <=> normalize(a) == normalize(b)`) guarantee **strict order-independence** across any merge permutation.

---

## 5. Complete Stage 2C Validation Test Matrix (`T1–T17`)

*(Preserves `T1–T10` from `STAGE_2C_FINAL_APPROVAL.md` and adds `T11–T17` for V2.)*

| # | Test Case | Setup & Stimulus | Expected Behavior | Protected Invariant |
|---|---|---|---|---|
| **T1** | Expired lease while owner connected | AMV 0 claims `T1` (`lease=40`), `peer_link[0] == CONNECTED/DEGRADED`, `t=45` without renewal. | Overdue warning only; NO fence; `T1` remains owned by AMV 0. | Connected owner never evicted by lease expiry alone. |
| **T2** | Expired lease while owner partitioned | AMV 0 claims `T1` (`lease=40`), `peer_link[0] == PARTITIONED` at `t=45`. | AMV 1 fences `(T1, 0)`; `derive_effective_ownership` returns `unassigned`; AMV 1 claims `T1`. | Partitioned expired claims are safely reclaimed. |
| **T3** | Task-specific fence isolation | AMV 0 owns `T1` (`seq=4`, fenced) and `T2` (`seq=1`, valid). | `T1.fenced[0]=4`, `T2.fenced[0]=0`; AMV 0 retains `T2`. | Fencing `(T1, a)` never affects `(T2, a)`. |
| **T4** | Serving owner unreachable then reconnects | AMV 0 in `SERVING` (`T1`), partitioned `< 30` steps, completes `T1`, reconnects. | Peers do not reassign `T1`; `CompletionEvent` wins on reconnect. | Serving tasks protected from comm-loss duplication. |
| **T5** | EDMC state changes across epochs | 5-AMV clique (`0` in `DEADLOCK`, `1` moves `REACHING -> SERVING -> IDLE`). | Epoch 1 stays `+1` on `SERVING`; `SERVING -> IDLE` triggers Epoch 2 -> `(0,1,1)`. | `SERVING` vetoes deadlock; old `+1` cannot leak. |
| **T6** | Stale EDMC message after epoch change | Delayed `(1, 0)` packet with `+1` arrives during Epoch `(2, 1)`. | Dropped immediately (`(1,0) < (2,1)`). | Stale epochs cannot contaminate new aggregation. |
| **T7** | Same-seq conflicting `OwnerSlot`s | Equal `(amv_id, seq)` and primary fields, differing `remaining_dwell_est` / `serving_started_at`. | `join(A,B) == join(B,A)` via `_slot_order_key`; anomaly logged. | Strict total-order merge associativity/commutativity. |
| **T8** | Multi-hop completion forwarding | AMV 0 completes `T3`; relayed `0 -> 1 -> 2` via `state_sync` while `2` is `REACHING` `T3`. | `2` verifies integrity sig, retains `completed_by=0`, aborts `T3`, counts once. | Multi-hop integrity, provenance, and idempotence. |
| **T9** | 5-node line w/ loss & delayed discovery | `0-1-2-3-4` at `350 m` spacing, normalized PLP, telemetry active. | Warm-up (`46` steps) prevents false startup partition; unsettled $\hat{D}_{\text{safe}}=4$. | Incomplete discovery never shortens EDMC horizon. |
| **T10** | `DEADLOCK_TIMEOUT` before 36-step EDMC | 4-hop line (`T_edmc=36 > 30`); AMV 0 deadlocks while AMV 4 is `REACHING`. | AMV 0 releases only own task at `31` ticks & advances epoch; AMV 4 undisturbed. | Bounded local liveness without peer disruption. |
| **T11** | **Simultaneous EDMC epoch initiation** | AMV 0 starts `(2, 0)` (`M=0`); AMV 1 simultaneously starts `(2, 1)` (`M=-1`) in 5-AMV clique. | AMV 0 adopts `(2, 1)`, resets accumulators, reinjects `(0,1,1)` & broadcasts; AMV 1 drops `(2, 0)`. | Winning epoch `(2, 1)` resolves tie deterministically. |
| **T12** | **Adoption & reinjection of all 5 states** | Following `T11`, AMVs `{0..4}` run until `t_start + 18`. | All 5 contributions (`0,-1,-1,-1,-1`) included in `(2, 1)` $\implies$ `(M*=0, W*=1, U*=1)`. | No adopter's state is lost during epoch switch. |
| **T13** | **Delayed old-epoch packets post-adoption** | Packets from `(2, 0)` (with `+1` or `0`) arrive at AMVs `0..4` at `t=47` after `(2, 1)` adoption. | All `(2, 0)` packets rejected (`epoch < current_edmc_epoch`). | Delayed superseded epochs never corrupt `(2, 1)`. |
| **T14** | **Two partitions independently claim `T1`** | Group A (`{1,2}`) fences `0` & claims `T1`; Group B (`{0,3}`) keeps `0` claiming/renewing `T1`. | Both components operate safely during partition without deadlock or global oracle. | Continuous local progress under network partition. |
| **T15** | **Reconnection claim conflict reconciliation** | Groups A & B from `T14` reconnect and exchange `state_sync`. | Both converge to identical winner (`derive_effective_ownership`); loser aborts `T1` -> `Assignment`. | Post-reconnection single-owner consistency. |
| **T16** | **Duplicate physical completion detection** | AMV 0 (Group B) and AMV 1 (Group A) both finish `T1` before reconnecting. | `T1.completions` holds both events (`len == 2`); `duplicate_physical_execution` flagged; `mission_completion` counts `T1` **once**. | Honest physical duplicate reporting & metric idempotence. |
| **T17** | **Canonical float edge cases (`-0.0`, `0.0`, `NaN`, `Inf`)** | Compare slots with `bid=-0.0` vs `0.0`; inject `NaN`, `+inf`, `-inf` slots. | `-0.0` and `0.0` normalize identically (`_slot_order_key` equal); `NaN`/`Inf` rejected pre-merge. | Deterministic canonical ordering & NaN/Inf safety. |

---

## Final Decision

**DECISION: `READY FOR STAGE 2C-1`**

All distributed-state invariants, epoch-adoption mechanics, partition-vs-reconciliation ownership semantics, canonical float normalization, multi-hop timing bounds, and 17 validation test specifications (`T1–T17`) are verified and internally consistent. Stage 2A, Stage 2B, and the SmartCom `main` baseline remain completely preserved behind opt-in `False` flags.
