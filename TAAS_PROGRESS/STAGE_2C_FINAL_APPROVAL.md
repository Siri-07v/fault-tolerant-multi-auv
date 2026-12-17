# STAGE 2C FINAL APPROVAL SPECIFICATION

> **Document Status:** Final Pre-Implementation Sign-Off Specification on branch `TAAS` (Stage 2B baseline commit `684d406`).  
> **Preservation Guarantee:** Design-only pass. Zero source code, configuration defaults, tests, ML artifacts, Stage 2B communication code, SmartCom `main`, or Git history modified. Stage 2C-1 implementation has not started.

---

## 1. Summary of Corrections from `STAGE_2C_IMPLEMENTATION_APPROVAL.md`

1. **Ownership & Lease Consistency (Section 2):** Removed the contradiction between Section 2.1 and Section 4.2. `derive_effective_ownership(k)` no longer discards an expired `"claimed"` slot unconditionally; instead, a dedicated local **Lease Watchdog** writes a monotone fence `(tid, a) -> slot.seq` **only when BOTH** `current_t > slot.lease_expires_at` **AND** `peer_link[a].state in ("PARTITIONED", "SUSPECTED_FAILED")` hold. Connected owners are never evicted due to transient renewal delay or loss.
2. **Task-Specific Fencing Keys (Section 3):** Replaced ambiguous per-AMV `fenced_up_to_seq[amv_id]` with strictly task-scoped `TaskKnowledge[tid].fenced_up_to_seq[amv_id]` (keyed by `(tid, amv_id)`), matching `author_seq[(tid, amv_id)]` and isolating tasks owned by the same AMV.
3. **EDMC Epoch Lifecycle (Section 4):** Defined monotone epoch identifiers `(epoch_seq, initiator_id)`, explicit start/invalidation/restart triggers on `local_component` changes, proposal drops (`+1 -> -1` or `0 -> -1`), or work/capacity drops (`1 -> 0`), and stale-epoch rejection—demonstrated via a 5-AMV `REACHING -> SERVING -> IDLE` trace.
4. **Provably Total Semilattice Ordering (Section 5):** Extended `_slot_order_key` to cover every field of `OwnerSlot` with deterministic `canonical_json` as the final injective tie-breaker, guaranteeing strict antisymmetry, associativity, and commutativity regardless of arrival order.
5. **Honest Completion-Event Authentication Boundary (Section 6):** Clarified that Stage 2B's [MessageIntegrityVerifier](../security/message_integrity.py) uses a single fleet-wide `SHARED_KEY = "swarm_shared_acoustic_key"`, which provides **fleet-membership message integrity** across multi-hop relays (`state_sync`) rather than cryptographic per-AUV origin authentication (reserved for Stage 2D's insider-threat scope).
6. **EDMC 36-Step Horizon vs. 30-Step `DEADLOCK_TIMEOUT` (Section 7):** Explicitly reconciled local timeout occurring before 4-hop/unsettled EDMC completion: local timeout releases *only* the timed-out AMV's own task, invalidates/advances the EDMC epoch, and leaves healthy peers undisturbed without causing duplicate assignments.
7. **Complete 10-Case Validation Matrix (Section 8):** Specified setup, expected behavior, and protected invariants for all 10 required verification scenarios.

---

## 2. Claim Expiration, Fencing & Ownership Consistency

### 2.1 Explicit Separation of Release, Lease Expiration & Fencing
1. **Explicit Release:** Authored voluntarily by owner $a$ (`OwnerSlot(amv_id=a, seq=s+1, status="released")`) upon fault, low energy (`< 15%`), outbid, or bounded deadlock recovery.
2. **Lease Expiration:** Time-based condition `current_t > slot.lease_expires_at` (`CLAIM_LEASE_TTL = 40` steps for `"claimed"`, `SERVING_HARD_TIMEOUT = TASK_DWELL_TIME + 22 = 30` steps for `"serving"`). **By itself, lease expiration NEVER makes a task available.**
3. **Fencing (`fenced_up_to_seq`):** Causal invalidation authored by any AMV $i$ inside `TaskKnowledge[tid]` **only when BOTH lease expiration AND peer unreachability hold** in $i$'s local link state. Once written, the fence replicates via `state_sync` as a monotone integer `max`.

### 2.2 Local Peer-Link State Participation via Lease Watchdog
Each timestep `t`, after updating `peer_link` and `local_task_table`, AMV $i$ executes `evaluate_lease_fences(amv, current_t)`:
- **Own tasks (`a == amv.amv_id`):** In `FSM_REACHING`, when `lease_expires_at - current_t <= CLAIM_LEASE_TTL // 2` (`20` steps), AMV $i$ renews its claim (`seq += 1`, `lease_expires_at = current_t + CLAIM_LEASE_TTL`, broadcast in telemetry + `task_event`). In `FSM_SERVING`, telemetry keeps `lease_expires_at` updated above `TASK_DWELL_TIME`. AMV $i$ never fences itself while alive.
- **Peer tasks (`a != amv.amv_id`):**
  - If `slot.status == "claimed"` and `slot.seq > k.fenced_up_to_seq[a]`:
    - If `peer_link[a].state in ("CONNECTED", "DEGRADED")`: **DO NOT FENCE** (even if `current_t > slot.lease_expires_at` due to delayed/dropped renewal!). Raise local `lease_overdue_warning` only.
    - If `peer_link[a].state in ("PARTITIONED", "SUSPECTED_FAILED")` **AND** `current_t > slot.lease_expires_at`: set `k.fenced_up_to_seq[a] = max(k.fenced_up_to_seq[a], slot.seq)` and mark `tid` dirty for `state_sync`.
  - If `slot.status == "serving"` and `slot.seq > k.fenced_up_to_seq[a]`:
    - **NEVER** fence merely because `CLAIM_LEASE_TTL` expired or peer is `PARTITIONED`.
    - Fence **only** if `peer_link[a].state == "SUSPECTED_FAILED"` **AND** `current_t > slot.serving_started_at + SERVING_HARD_TIMEOUT` (`30` steps).

### 2.3 Pure `derive_effective_ownership(k)` (Consistent Across All Nodes)
Because `evaluate_lease_fences` translates qualified expirations into monotone entries in `k.fenced_up_to_seq`, `derive_effective_ownership(k)` remains a pure, order-independent function of the replicated `TaskKnowledge[tid]` semilattice:
```python
def derive_effective_ownership(k: TaskKnowledge):
    if k.completions:
        canon = min(k.completions, key=lambda e: (e.completed_at, e.completed_by, e.event_id))
        return ("completed", canon.completed_by, canon)

    active = [
        slot for a, slot in k.claims_by_amv.items()
        if slot is not None
        and slot.status in ("claimed", "serving")
        and slot.seq > k.fenced_up_to_seq.get(a, 0)
    ]
    if not active:
        return ("unassigned", None, None)

    serving = [s for s in active if s.status == "serving"]
    if serving:
        w = min(serving, key=lambda s: (s.serving_started_at, s.remaining_dwell_est, s.amv_id))
        return ("serving", w.amv_id, w)

    w = min(active, key=lambda s: (-s.bid_value, s.claimed_at, s.amv_id))
    return ("claimed", w.amv_id, w)
```
**Why this preserves both safety and consistency:** A `CONNECTED`/`DEGRADED` owner's task can **never** be marked `unassigned` just because a renewal packet was delayed past `lease_expires_at`. Conversely, once a partitioned peer's lease expires and any component member fences it, that fence propagates deterministically through `state_sync` so every merged node agrees.

---

## 3. Task-Specific Fencing Sequence (`(tid, amv_id)`)

- **Structure:** Both author sequence counters and fences are strictly scoped per `(tid, amv_id)`:
  - Author $a$ maintains `author_seq[(tid, a)]` (strictly monotonic per `(tid, a)`).
  - Each `TaskKnowledge[tid]` instance stores `fenced_up_to_seq: dict[int, int]`, so `local_task_table[tid].fenced_up_to_seq[a]` applies **exclusively to `(tid, a)`**.
- **Two-Task Isolation Example:**
  1. AMV `0` claimed **Task `T1`** at `t=10` (`author_seq[(T1, 0)] = 4`, `lease_expires_at = 50`).
  2. AMV `0` becomes partitioned at `t=20` (its `T1` release was dropped, or in multi-task/CBBA mode AMV `0` also holds an active claim on **Task `T2`** with `author_seq[(T2, 0)] = 1`, `lease_expires_at = 110`).
  3. At `t=55`, AMV `1` sees `peer_link[0] == PARTITIONED` and `55 > 50` on `T1`, so AMV `1` sets `local_task_table[T1].fenced_up_to_seq[0] = 4`.
  4. Because `fenced_up_to_seq` is scoped to `T1`, `local_task_table[T2].fenced_up_to_seq[0]` remains **`0`**. When AMV `0` reconnects at `t=60`, AMV `0` yields `T1` (`4 <= 4`), while its active claim on `T2` (`1 > 0`) remains **100% valid and unaffected**.

---

## 4. EDMC Epoch Lifecycle & 5-AMV State-Transition Trace

### 4.1 Epoch Framing & Invalidation Rules
Because `max` over `{-1, 0, +1}` and bitwise `OR` over `{0, 1}` cannot erase latched `+1` or `1` values within an epoch, every EDMC flood is scoped to a totally ordered **`edmc_epoch = (epoch_seq: int, initiator_id: int)`**:
- **Start:** Any AMV $i$ in `FSM_DEADLOCK` without an active valid epoch (or after cooldown from an unresolved prior epoch) starts `(current_seq + 1, amv_id)` with local accumulator `(M_i, W_i, U_i) = (p_i, w_i, u_i)`.
- **Invalidation & Restart:** An active epoch `E = (s, init)` is **immediately invalidated** at AMV $i$ if any of the following occur:
  1. `local_component` $C_i(t)$ changes (split or merge invalidates prior component membership).
  2. AMV $i$'s own proposal drops (`+1 -> -1` e.g. `SERVING -> IDLE`, or `0 -> -1` e.g. `DEADLOCK -> IDLE/PATROL`).
  3. AMV $i$'s `w_i` or `u_i` drops (`1 -> 0`, e.g., final task completed or `energy` depleted).
  4. AMV $i$ receives an `edmc` envelope with `msg.epoch > amv.current_edmc_epoch`.
  When (1)–(3) occur while an active deadlock epoch `E` is running (`amv.edmc_active == True`), AMV $i$ advances to `E_new = (E.epoch_seq + 1, amv_i.amv_id)`, resets `(M_i, W_i, U_i) = (p_i(t), w_i(t), u_i(t))`, and broadcasts `E_new` so peers purge stale `E` latches (rate-limited to at most 1 self-initiated advance per `EDMC_MIN_EPOCH_INTERVAL = 3` steps unless `p_i` dropped).
- **Stale Message Rejection:** Any received `edmc` envelope with `msg.epoch < amv.current_edmc_epoch` is **unconditionally dropped**.

### 4.2 Five-AMV Trace (`REACHING -> SERVING -> IDLE`)
Consider connected AMVs `{0, 1, 2, 3, 4}` (1-hop clique, $\hat{D}_{\text{safe}} = 1$, $T_{\text{edmc}} = 9$ steps):
1. **`t=40`:** AMV 0 enters `FSM_DEADLOCK` ($p_0=0, w_0=1, u_0=1$); AMV 1 is `FSM_REACHING` ($p_1=+1$); AMVs 2,3,4 are `FSM_IDLE` ($p_{2,3,4}=-1$). AMV 0 starts **Epoch `(1, 0)`**.
2. **`t=40..49`:** AMV 1 injects `+1` into Epoch `(1, 0)`. By `t=49`, all 5 AMVs hold `(M=+1, W=1, U=1)` in Epoch `(1, 0)` $\implies$ **No component deadlock** (AMV 1 is progressing).
3. **`t=50`:** AMV 1 arrives at its task (`REACHING -> SERVING`). Under Section 3's corrected mapping (`SERVING -> +1`), $p_1$ stays **`+1`**, so Epoch `(1, 0)` remains valid (`M=+1`, no false deadlock).
4. **`t=58`:** AMV 1 completes the task (`SERVING -> ASSIGNMENT -> IDLE`, no other unassigned tasks locally), so $p_1$ drops **`+1 -> -1`**. Because $p_1$ decreased while Epoch `(1, 0)` was active, AMV 1 **invalidates `(1, 0)`** and starts **Epoch `(2, 1)`** with `(-1, w_1, u_1)`.
5. **`t=59..67`:** All AMVs receiving `(2, 1) > (1, 0)` wipe their latched `+1` from Epoch `(1, 0)` and drop any late packets tagged `(1, 0)`. AMV 0 injects `(0, 1, 1)` into Epoch `(2, 1)`; AMVs 1..4 contribute `(-1, w_j, u_j)`. At `t=67`, Epoch `(2, 1)` converges to `(M*=0, W*=1, U*=1)` $\implies$ **component deadlock cleanly confirmed**, with zero leaked `+1` state from AMV 1's earlier `REACHING`/`SERVING` phases.

### 4.3 Component-Wide Validity Conditions
A component-wide confirmation `(M*=0, W*=1, U*=1)` at AMV $i$ is **valid** iff: (i) `current_edmc_epoch` was not invalidated or superseded during `[t_epoch_start, t_epoch_start + T_edmc(D_safe)]`, (ii) the component remained connected (C1) with unchanged proposals during that window, and (iii) spanning-tree delivery succeeded within $T_{\text{edmc}}(\hat{D}_{\text{safe}})$ (C2–C4).

---

## 5. Semilattice Canonical Total Ordering & Property Tests

### 5.1 Genuine Total Order Over Every Valid `OwnerSlot`
`OwnerSlot` has 9 exact fields: `(amv_id, seq, status, bid_value, claimed_at, lease_expires_at, serving_started_at, remaining_dwell_est, updated_at)`.
```python
def _slot_order_key(s: OwnerSlot):
    status_rank = {"released": 0, "claimed": 1, "serving": 2}[s.status]
    canonical_bytes = json.dumps(
        {
            "amv_id": int(s.amv_id),
            "seq": int(s.seq),
            "status": str(s.status),
            "bid_value": float(s.bid_value),
            "claimed_at": int(s.claimed_at),
            "lease_expires_at": int(s.lease_expires_at),
            "serving_started_at": -1 if s.serving_started_at is None else int(s.serving_started_at),
            "remaining_dwell_est": int(s.remaining_dwell_est),
            "updated_at": int(s.updated_at),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return (
        int(s.seq),
        status_rank,
        int(s.updated_at),
        int(s.lease_expires_at),
        float(s.bid_value),
        int(s.claimed_at),
        -1 if s.serving_started_at is None else int(s.serving_started_at),
        int(s.remaining_dwell_est),
        int(s.amv_id),
        canonical_bytes,
    )
```
- **Why merge order cannot affect the result:** Because `canonical_bytes` serializes every field of `OwnerSlot` deterministically, `_slot_order_key(s1) == _slot_order_key(s2) <=> s1 == s2` (strict antisymmetry). Thus `max(..., key=_slot_order_key)` is a **strict total-order join**, which is unconditionally commutative, associative, and idempotent across all valid `OwnerSlot` inputs. (If `s_inc.seq == s_loc.seq` and `s_inc != s_loc`, the merge also increments `slot_same_seq_conflict_count` for diagnostics while preserving exact convergence.)
- **New Property-Test Specification:** Add `test_same_seq_identical_primary_fields_different_tail`: construct `sA` and `sB` with identical `(amv_id, seq, status="serving", updated_at, lease_expires_at, bid_value, claimed_at)` differing **only** in `serving_started_at` or `remaining_dwell_est` (and another pair differing only in `canonical_bytes` tail), verify `join(A, B) == join(B, A)`, `join(join(A, B), C) == join(A, join(B, C))`, and `same_seq_conflict_count > 0`.

---

## 6. Completion-Event Integrity vs. Origin Authentication

From [security/message_integrity.py](../security/message_integrity.py#L10-L39): `MessageIntegrityVerifier` uses a **single fleet-wide `SHARED_KEY = "swarm_shared_acoustic_key"`**.
- **Integrity vs. Origin Authentication:**
  - A shared-key HMAC proves **fleet membership & payload integrity** (detecting bit corruption, truncation, or non-fleet tampering). It does **NOT** cryptographically prove *which* member inside the fleet originated a relayed payload, because every fleet member shares `SHARED_KEY`.
- **Multi-Hop Stage 2C Validation Rule (Honest-But-Partitioned Scope):**
  1. **Direct 1-hop `"task_event"` (`status="completed"`):** `CommsMesh` simulator delivery guarantees `envelope.sender_id` is the transmitting AMV; reject if `envelope.sender_id != event.completed_by` or `verify_checksum` fails.
  2. **Multi-hop relayed `state_sync` `CompletionEvent`:** Carries `(event_id, tid, completed_by, completed_at, quality, completion_sig)` where `completion_sig` is computed over those fields with `MessageIntegrityVerifier.generate_checksum`. When AMV `1` relays AMV `0`'s completion to AMV `2`, AMV `2` verifies `completion_sig` (`message integrity` across hops), checks bounds (`tid in TaskSpec`, `0 <= completed_by < N_AMVS`, `0 <= completed_at <= current_t`, canonical `event_id`), and retains `completed_by = 0`.
  - **Explicit Scope Boundary:** Stage 2C operates under **honest-but-partitioned** fleet assumptions (relays faithfully preserve `completed_by` and `completion_sig`). Per-AUV cryptographic origin keys preventing malicious insider spoofing belong to **Stage 2D**.

---

## 7. Reconciliation of 36-Step EDMC Horizon vs. 30-Step `DEADLOCK_TIMEOUT`

- **Interaction:** For 1-hop ($\hat{D}=1, T_{\text{edmc}}=9$) and 2-hop ($\hat{D}=2, T_{\text{edmc}}=18$) settled topologies, EDMC completes well before `DEADLOCK_TIMEOUT = 30`. For 3–4 hop lines or unsettled topologies ($\hat{D}_{\text{safe}} = 4 \implies T_{\text{edmc}} = 36 > 30$), `DEADLOCK_TIMEOUT` fires **before** the 36-step EDMC window closes.
- **Intentional Local-First Liveness:** **Yes—local timeout recovery is intentionally allowed before component EDMC completes** so a vehicle on a 4-hop line or degraded link is never trapped in `FSM_DEADLOCK` indefinitely.
- **How Premature Peer Disruption & Ownership Inconsistency Are Prevented:**
  1. **Strictly local blast radius:** Firing `DEADLOCK_TIMEOUT` releases **only** the timed-out AMV's *own* `claims_by_amv[amv_id]` (`status="released"`, `seq += 1`) and transitions *only* that AMV into backoff `Idle`/`Patrol`. **No peer is forced to pause or release its task** without confirmed component EDMC (`M*=0, W*=1, U*=1`).
  2. **No duplicate assignment window:** Because `tid` only transitions to `"unassigned"` at a peer *after* that peer receives AMV $i$'s `"released"` slot (or fences `i` after `CLAIM_LEASE_TTL`), healthy peers never prematurely double-assign `tid` while `i` is timing out.
  3. **Epoch cancellation:** Exiting `FSM_DEADLOCK` at `DEADLOCK_TIMEOUT` drops $p_i: 0 \to -1$, triggering Section 4.1's epoch invalidation/advance `(seq + 1, amv_id)` so the late 36-step old epoch cannot trigger spurious component pausing after AMV $i$ has already recovered.

---

## 8. Mandatory Stage 2C Validation Test Matrix

| # | Test Case | Setup & Stimulus | Expected Behavior | Protected Invariant |
|---|---|---|---|---|
| **T1** | Expired lease while owner connected | AMV 0 claims `T1` (`lease=40`), `peer_link[0] == CONNECTED/DEGRADED`, `t=45` (`>40`) without renewal received. | AMV 1 raises overdue warning **only**; does NOT fence `T1`; `derive_effective_ownership` still returns `("claimed", 0)`. | Connected owner's task cannot become available due to lease expiry alone. |
| **T2** | Expired lease while owner partitioned | AMV 0 claims `T1` (`lease=40`), partitions at `t=20`, `peer_link[0] == PARTITIONED` at `t=45`. | AMV 1 fences `(T1, 0)` at `seq`, `derive_effective_ownership` returns `("unassigned", None)`; AMV 1 claims `T1` cleanly. | Partitioned + expired claims are safely reclaimed without split-brain deadlock. |
| **T3** | Task-specific fence isolation | AMV 0 owns `T1` (`seq=4`, expired+partitioned) and `T2` (`seq=1`, valid lease or reconnected). | Fencing `(T1, 0)` sets `T1.fenced[0]=4` while `T2.fenced[0]=0`; AMV 0 retains ownership of `T2`. | Fencing `(T1, a)` never invalidates `(T2, a)`. |
| **T4** | Serving owner unreachable then reconnects | AMV 0 enters `FSM_SERVING` on `T1` (`t=10`), partitions for `25` steps (`< SERVING_HARD_TIMEOUT=30`), completes `T1` at `t=18`, reconnects at `t=35`. | Peers do NOT reassign `T1` during partition; on reconnect `CompletionEvent` merges via `completions` G-Set; any peer claim aborts. | Serving tasks are protected from transient comm-loss duplicate execution. |
| **T5** | EDMC state changes across epochs | 5-AMV clique (`0` in `DEADLOCK`, `1` moves `REACHING -> SERVING -> IDLE`). | Epoch 1 stays `M=+1` during `SERVING`; `SERVING -> IDLE` invalidates Epoch 1 and starts Epoch 2 (`M*=0, W*=1, U*=1`). | `SERVING` vetoes false deadlock; old `+1` latches never leak into new epochs. |
| **T6** | Stale EDMC message after epoch change | Delayed `(1, 0)` EDMC packet with `proposal=+1` arrives after nodes advanced to `(2, 1)`. | Rejected immediately (`msg.epoch < current_edmc_epoch`); `M_i` in `(2, 1)` remains `0`. | Stale-epoch packets cannot resurrect cleared proposals. |
| **T7** | Same-seq conflicting `OwnerSlot`s | `sA`, `sB` share `(amv_id, seq)` and primary fields, differing only in `remaining_dwell_est` / `serving_started_at`. | `join(A, B) == join(B, A)` via total-order `_slot_order_key`, anomaly counter increments. | Semilattice merge is strictly order-independent on all valid slots. |
| **T8** | Multi-hop completion forwarding | AMV 0 completes `T3`; relayed `0 -> 1 -> 2` via `state_sync` while AMV 2 is `REACHING` `T3`. | AMV 2 verifies `completion_sig`, preserves `completed_by=0`, aborts `T3`, mission count increments once. | Multi-hop integrity, provenance preservation, and completion idempotency. |
| **T9** | 5-node line with loss & delayed discovery | `0-1-2-3-4` at `350 m` spacing, normalized PLP, `TELEMETRY_ENABLED=True`. | Startup warm-up (`46` steps) prevents premature false partition; `topology_settled=False` forces $\hat{D}_{\text{safe}}=4$. | Incomplete discovery never causes false startup partitions or short EDMC horizons. |
| **T10** | `DEADLOCK_TIMEOUT` before 36-step EDMC | 4-hop line (`T_edmc=36 > DEADLOCK_TIMEOUT=30`); AMV 0 deadlocks at `t=50`, AMV 4 is `REACHING`. | AMV 0 recovers locally at `t=81`, releases only its own task, advances epoch; AMV 4 keeps its task undisturbed. | Bounded local liveness without peer disruption or ownership inconsistency. |

---

## Final Implementation Decision

**DECISION: `READY FOR STAGE 2C-1`**

All seven correctness issues identified in `STAGE_2C_IMPLEMENTATION_APPROVAL.md` are fully resolved with zero internal contradictions:
- Pure `derive_effective_ownership` + local two-guard Lease Watchdog + task-specific `(tid, amv_id)` fencing + `FSM_SERVING` immunity are mutually consistent.
- Normalized `{-1, 0, +1}` EDMC (`REACHING` & `SERVING` = `+1`) with `(M*, W*, U*)`, epoch invalidation on drops/splits/merges, `topology_settled` diameter gating, and safe local `DEADLOCK_TIMEOUT` interaction are mathematically sound.
- `_slot_order_key` is a proven strict total order, and Stage 2C's shared-key `completion_sig` boundary is cleanly separated from Stage 2D's cryptographic origin authentication.
- All Stage 2A ML artifacts, Stage 2B communication behavior, and SmartCom `main` defaults remain preserved behind opt-in `False` flags.
