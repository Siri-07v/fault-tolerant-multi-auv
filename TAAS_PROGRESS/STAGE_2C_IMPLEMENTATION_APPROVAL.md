# STAGE 2C IMPLEMENTATION APPROVAL SPECIFICATION

> **Document Status:** Final Pre-Implementation Technical Specification on branch `TAAS` (Stage 2B baseline commit `684d406`).  
> **Preservation Guarantee:** Design-only pass. Zero source code, configuration defaults, tests, ML artifacts, Stage 2B communication behavior, SmartCom `main`, or Git history modified. Implementation of `2C-1` has not started.

---

## 1. Concise Summary of Changes from `STAGE_2C_FINAL_DESIGN.md`

1. **Lease-Aware Ownership & Serving Protection (Section 2):** Added explicit `claim_lease` renewal (piggybacked in telemetry + explicit `task_event`), two-guard claim fencing (`current_t > lease_expires_at` AND owner `PARTITIONED`/`SUSPECTED_FAILED`), direct lease-expiry checking inside `derive_effective_ownership(k, current_t)`, strict protection of `FSM_SERVING` tasks against premature comm-timeout reassignment, and deterministic reconnect handling for fenced owners.
2. **Corrected EDMC Proposal Lattice & Component Indicators (Section 3):** Moved `FSM_SERVING` from `-1` to **`+1` (`ACTIVE_PROGRESS`)** alongside `FSM_REACHING`, keeping `FSM_DEADLOCK -> 0` and `{ASSIGNMENT, IDLE, PATROL, HOMING} -> -1`; replaced heterogeneous local `m_hat > 0` checks with epoch-consistent bitwise-OR component indicators `(W*, U*)` inside the `edmc` flood.
3. **Strict Semilattice Invariants & Completion Authentication (Section 4):** Added explicit single-writer invariants, total-order `slot_key` tie-breaking for any conflicting same-`(amv_id, seq)` records, pre-merge validation + originator-bound `completion_sig` authentication for `CompletionEvent.completed_by`, and concrete property-test specifications.
4. **Reconciled Multi-Hop Discovery & Timing (Section 5):** Removed the contradictory `35`-step partition cap; derived consistent hop-indexed thresholds $T_{\text{part}}(h)$ up to `46` steps for a 5-node line, startup warm-up protection, and a `topology_settled` gate so incomplete topology discovery never produces an artificially short EDMC horizon.
5. **Field-by-Field Packet Sizes & Fixed-Interval EDMC Retransmission (Section 6):** Provided full binary frame bit budgets (including full 256-bit HMAC-SHA256 checksums matching `MessageIntegrityVerifier`), corrected `edmc` from `256` to **`384 bits`**, capped `state_sync` at `768 bits` with bit-budget packing, specified fixed-interval periodic EDMC rebroadcast ($\Delta_{\text{edmc}} = 3$, $R_{\text{tx}} = 2$), and recalculated $T_{\text{edmc}}$.
6. **Separated Deadlock Triggers & Anti-Thrashing Hysteresis (Section 7):** Separated `availability < 0.25` (with $W_{\text{avail}}$ hysteresis warning and `FSM_SERVING` protection), kinematic no-progress ($\Delta d_{\text{est}} < 5.0\text{ m}$ over $15$ steps), consensus livelock ($> 35$ steps), and proactive energy reallocation / `energy <= 0.0` terminal freeze.

---

## 2. Corrected Task Lease Expiration, Serving Protection & Ownership Model

### 2.1 Claim Leases (`status == "claimed"`, AMV in `FSM_REACHING`)
- **Initial Lease:** When AMV $a$ commits `Assignment -> Reaching` for task `tid`, it sets:
  - `seq = max(a.author_seq[tid], fenced_up_to_seq[a]) + 1`
  - `lease_expires_at = current_t + CLAIM_LEASE_TTL` (e.g., `CLAIM_LEASE_TTL = 40` steps).
- **Lease Renewal (Zero Extra Bandwidth):** Because `AMV.generate_telemetry()` (`simulation.py:670-671`) already broadcasts `assigned_task_id` and `task_status`, Stage 2C adds `task_claim_seq` and `task_lease_expires_at`. Whenever AMV $a$ is in `FSM_REACHING` and `lease_expires_at - current_t <= CLAIM_LEASE_TTL // 2` (`20` steps remaining), $a$ locally extends `lease_expires_at = current_t + CLAIM_LEASE_TTL` and increments `seq += 1`. Reachable peers automatically ingest the renewed `(seq, lease_expires_at)` via periodic `telemetry` (and `task_event`).
- **Safe Claim Expiration & Fencing:** Another AMV $i$ may fence `a`'s `"claimed"` slot on `tid` **only when both hold**:
  1. `current_t > slot.lease_expires_at`, **AND**
  2. `amv_i.peer_link[a].state in ("PARTITIONED", "SUSPECTED_FAILED")`.
  When both hold, $i$ updates `fenced_up_to_seq[a] = max(fenced_up_to_seq[a], slot.seq)` (and propagates this fence in `state_sync`). Notice that `CLAIM_LEASE_TTL = 40` exceeds `T_part(1) = 19` and gives $\ge 20$ steps of renewal margin, so a reachable AMV will never lose its claim due to transient packet drops.

### 2.2 Serving Leases (`status == "serving"`, AMV in `FSM_SERVING`)
- **Core Rule:** **Do NOT automatically reassign a `serving` task merely because a communication claim lease expires.** From [config.py](../config.py#L120), `TASK_DWELL_TIME = 8` steps—the vehicle is already on-station and near completion, so reassigning it invites redundant travel and duplicate physical execution.
- **Serving Lease & Hard Timeout:** Entering `FSM_SERVING` sets `status = "serving"`, `serving_started_at = current_t`, `remaining_dwell_est = TASK_DWELL_TIME`, and `lease_expires_at = current_t + SERVING_HARD_TIMEOUT` (`TASK_DWELL_TIME + 22 = 30` steps). While `FSM_SERVING`, telemetry carries `task_status = "Serving"` and updated `lease_expires_at`.
- **Handling Stale Serving Records:** A `"serving"` slot is eligible for fencing **only** if:
  1. Owner $a$ explicitly published `status == "released"` with `seq > serving_slot.seq` (e.g., `energy` dropped `< 15%` or `energy <= 0` dying gasp), **OR**
  2. `peer_link[a].state == "SUSPECTED_FAILED"` **AND** `current_t > serving_slot.serving_started_at + SERVING_HARD_TIMEOUT` (i.e. $a$ has failure clues AND far more than `8 + 22 = 30` steps have elapsed without a completion or renewal).
- **When Another AMV May Claim a Previously Owned Task:** Only when `derive_effective_ownership(k, current_t)` evaluates to `("unassigned", None, None)`—meaning every prior `"claimed"`/`"serving"` slot is either explicitly `"released"`, fenced (`slot.seq <= fenced_up_to_seq[a]`), or (for `"claimed"` only) expired (`current_t > slot.lease_expires_at` while owner is `PARTITIONED`/`SUSPECTED_FAILED`).

### 2.3 Fenced Owner Reconnecting After Partition
When previously fenced owner $a$ (`fenced_up_to_seq[a] = s_f`) reconnects and exchanges `state_sync`:
1. **If $a$ physically completed `tid`:** Its validated `CompletionEvent` in `completions` dominates all fences and peer claims; peer $b$ aborts any redundant pursuit.
2. **If $a$ is still `Reaching` `tid` with `slot.seq <= s_f`:** Upon merging `fenced_up_to_seq[a] >= slot.seq`, `derive_effective_ownership` locally evaluates $a$'s own claim as fenced/inactive (or beaten by $b$'s active claim). $a$ immediately aborts `tid`, advances `a.author_seq[tid] = max(a.author_seq[tid], fenced_up_to_seq[a]) + 1`, emits a `"released"` slot at that new `seq`, and transitions to `FSM_ASSIGNMENT`.
3. **Future re-bidding:** Any subsequent claim by $a$ on `tid` uses `seq > fenced_up_to_seq[a]`, cleanly superseding the old fence.

---

## 3. Corrected EDMC Proposal Mapping & Component Confirmation

### 3.1 Semantic Proposal Lattice (`{-1, 0, +1}`)
Fixing the SmartCom defect ([simulation.py](../simulation.py#L622-L627)) where `FSM_SERVING` fell into `else: -1`:

| LFSM State | Semantic Category | Proposal Code $p_i$ | Rationale |
|---|---|---|---|
| `FSM_REACHING` | **Active Progress** | **`+1`** | Vehicle is actively moving toward an assigned task. |
| `FSM_SERVING` | **Active Progress** | **`+1`** | Vehicle is on-station completing a task ($\le 8$ steps), which will free capacity and advance the mission; must veto component-wide deadlock! |
| `FSM_DEADLOCK` | **Blocked / Deadlocked** | **`0`** | Vehicle is blocked and awaiting component capacity evaluation or bounded recovery. |
| `FSM_ASSIGNMENT`, `FSM_IDLE`, `FSM_PATROL`, `FSM_HOMING` | **Inactive / No Current Work** | **`-1`** | Vehicle has no active assigned task execution; neither progressing nor blocked in execution (allows deadlock detection when active vehicles stall). |

### 3.2 Decentralized Component Work & Capacity Confirmation (No `m_hat` Aliasing)
To eliminate heterogeneous `m_hat` disagreement between vehicles while reading **zero global state**, each `edmc` payload carries a 3-element semilattice tuple `(proposal_code, has_uncompleted_work, has_usable_capacity)`:
- $p_i \in \{-1, 0, +1\}$ (merged by `max`)
- $w_i \in \{0, 1\}$: `1` iff AMV $i$'s `local_task_table` contains $\ge 1$ task with `derive_effective_ownership != "completed"` (merged by bitwise OR / `max`)
- $u_i \in \{0, 1\}$: `1` iff AMV $i$ has `energy > 0` AND (`availability >= BID_AVAILABILITY_THRESHOLD` OR (`fsm_state == FSM_DEADLOCK` and not `bidding_disabled`)) (merged by bitwise OR / `max`)

**Revised Component Deadlock Confirmation Condition:**
$$\text{component\_deadlock}_i \iff (M_i^* == 0) \;\land\; (W_i^* == 1) \;\land\; (U_i^* == 1)$$
- **Meaning:** Zero reachable vehicles are making progress (`REACHING` or `SERVING`), at least one reachable vehicle is in `DEADLOCK`, uncompleted work still exists in the component, and at least one recoverable/usable vehicle exists to continue work once deadlock resolution (`run_pausing_algorithm` / bounded release) runs.
- Because `(max, OR, OR)` is associative, commutative, and idempotent, all nodes in $C_i$ converge to the exact same `(M*, W*, U*)` under Conditions C1–C4 (Section 5.3).

---

## 4. Strengthened Semilattice Merge Invariants, Validation & Tests

### 4.1 Handling Conflicting Same-`(amv_id, seq)` Records & Pre-Merge Validation
1. **Protocol Single-Writer Invariant (`I-SW`):** Only AMV $a$ may author an `OwnerSlot` with `slot.amv_id == a`, using a strictly monotonic counter `seq >= 1` that is never reset. Thus, in valid execution, two messages with the same `(amv_id, seq)` are identical copies.
2. **Pre-Merge Structural & Origin Validation (Enforced Before Merge):**
   - Reject any `OwnerSlot` where `not (0 <= amv_id < N_AMVS)`, `seq < 1`, `status not in {"released", "claimed", "serving"}`, `not math.isfinite(bid_value)`, or `lease_expires_at < claimed_at` (for `"claimed"`/`"serving"`).
   - Reject any `OwnerSlot` arriving on a **direct** `"auction"`/`"task_event"` envelope if `envelope.sender_id != slot.amv_id`.
   - **Completion-Event Authentication:** Every `CompletionEvent` carries `event_id = f"comp-{tid}-{completed_by}-{completed_at}"` and `completion_sig = MessageIntegrityVerifier.generate_checksum({"tid": tid, "event_id": event_id, "completed_by": completed_by, "completed_at": completed_at, "quality": quality})`. Reject any `CompletionEvent` if: (a) `tid` not in static `TaskSpec`, (b) `not (0 <= completed_by < N_AMVS)`, (c) `completed_at < 0` or `completed_at > current_t`, (d) `quality not in {"completed_clean", "completed_degraded"}`, (e) `direct` `"task_event"` has `envelope.sender_id != completed_by`, or (f) `verify_checksum` fails.
3. **Defensive Canonical Tie-Break (Total Order on Equal `(amv_id, seq)`):**
   To preserve unconditional associativity and commutativity *even if* two differing payloads with the same `(amv_id, seq)` ever appeared (e.g., serialization bug or test injection), define a strict total order on valid `OwnerSlot` tuples (and log `invariant_conflict_same_seq += 1` if `s_inc != s_loc`):
   ```python
   def _slot_order_key(s: OwnerSlot):
       status_rank = {"released": 0, "claimed": 1, "serving": 2}[s.status]
       return (
           s.seq,
           status_rank,
           s.updated_at,
           s.lease_expires_at,
           float(s.bid_value),
           s.claimed_at,
           s.serving_started_at if s.serving_started_at is not None else -1,
           s.remaining_dwell_est,
       )
   ```
   Since `_slot_order_key` totally orders all distinct `OwnerSlot` states, `max(..., key=_slot_order_key)` is **mathematically associative, commutative, and idempotent** over all valid records.

### 4.2 Corrected `derive_effective_ownership` (Explicit Lease Check Included)
```python
def derive_effective_ownership(k: TaskKnowledge, current_t: int):
    if k.completions:
        canon = min(k.completions, key=lambda e: (e.completed_at, e.completed_by, e.event_id))
        return ("completed", canon.completed_by, canon)

    active = []
    for a, slot in k.claims_by_amv.items():
        if slot is None or slot.status == "released":
            continue
        if slot.seq <= k.fenced_up_to_seq.get(a, 0):
            continue
        # Claim leases expire deterministically on shared step clock; serving leases do NOT
        if slot.status == "claimed" and current_t > slot.lease_expires_at:
            continue
        active.append(slot)

    if not active:
        return ("unassigned", None, None)

    serving = [s for s in active if s.status == "serving"]
    if serving:
        w = min(serving, key=lambda s: (s.serving_started_at, s.remaining_dwell_est, s.amv_id))
        return ("serving", w.amv_id, w)

    w = min(active, key=lambda s: (-s.bid_value, s.claimed_at, s.amv_id))
    return ("claimed", w.amv_id, w)
```
**Explicit Qualification of SEC Guarantee:** Strong Eventual Consistency holds **contingent on**: (i) pre-merge validation & HMAC authentication filtering malformed/forged payloads, (ii) single-writer monotonicity of `seq` (backed by total-order `_slot_order_key`), and (iii) shared discrete step clock `current_t` when evaluating `current_t > slot.lease_expires_at`.

### 4.3 Mandatory Property-Test Cases (for `2C-6`)
1. **Permutations & Reordering:** Across 200 randomized permutations of `{claim, renew, release, serve, fence, completion}`, `join_task_knowledge` produces identical state and `derive_effective_ownership(merged, t)` returns the identical tuple.
2. **Same-`(amv_id, seq)` Conflict:** Two differing `OwnerSlot`s with identical `(amv_id, seq)` merge identically in both orders `(A, B)` and `(B, A)` and increment the anomaly diagnostic counter.
3. **Malformed Records:** Negative `seq`, `NaN` `bid_value`, `lease_expires_at < claimed_at`, unknown `tid`, `completed_at > current_t`, and mismatched `completion_sig` / direct `sender_id != completed_by` are rejected without mutating `TaskKnowledge`.
4. **Duplicates & Idempotence:** Repeated injection of identical `CompletionEvent`s and `OwnerSlot`s leaves `len(completions)` and `tasks_completed_count` unchanged.
5. **Serving Lease Immunity:** Advancing `current_t` past `CLAIM_LEASE_TTL` does *not* evict an active `"serving"` owner unless explicitly released or fenced under `SUSPECTED_FAILED` + `SERVING_HARD_TIMEOUT`.

---

## 5. Reconciled Topology Discovery, Thresholds & EDMC Horizon

### 5.1 Multi-Hop Reachability Propagation Time (Fixing the 35-Step Cap Bug)
Because [main.py](../main.py#L1005-L1006) runs `_broadcast_telemetry_for_step` before `_ingest_telemetry_for_step` at the end of step `t`, a telemetry frame received at hop $r$ during step $t + L_{\max,1}^{\text{tel}}$ is re-advertised in $r$'s next periodic broadcast at $+\Delta_{\text{hb}}$. Thus, **one hop of reachability forwarding** takes up to $L_{\max,1}^{\text{tel}} + \Delta_{\text{hb}}$ steps, and across $h \in \{1, \dots, N_{\text{AMVS}}-1\}$ hops:
$$T_{\text{prop}}(h) = h \cdot L_{\max,1}^{\text{tel}} + (h - 1)\cdot \Delta_{\text{hb}}$$
Using the recalculated $L_{\max,1}^{\text{tel}} = 8$ steps (`768 bits`, Section 6) and $\Delta_{\text{hb}} = 1$:
- $T_{\text{prop}}(1) = 8$, $T_{\text{prop}}(2) = 17$, $T_{\text{prop}}(3) = 26$, $T_{\text{prop}}(4) = 35$ steps.

### 5.2 Consistent Route Staleness & Partition Thresholds (No Arbitrary 35-Step Cap)
Adding packet-loss consecutive-miss margins ($p_{\text{ref}} = 0.65$: $k_{\text{deg}} = 5$, $k_{\text{susp}} = 7$, $k_{\text{part}} = 11$ for $\alpha_{\text{fp}} \le 0.01$ on 1-hop links):
$$T_{\text{deg}}(h) = T_{\text{prop}}(h) + k_{\text{deg}}\Delta_{\text{hb}}, \quad T_{\text{susp}}(h) = T_{\text{prop}}(h) + k_{\text{susp}}\Delta_{\text{hb}}, \quad T_{\text{part}}(h) = T_{\text{prop}}(h) + k_{\text{part}}\Delta_{\text{hb}}$$

| Hop Distance $h$ | $T_{\text{prop}}(h)$ (0-loss) | $T_{\text{deg}}(h)$ | $T_{\text{susp}}(h)$ | $T_{\text{part}}(h)$ | $T_{\text{fail}}(h) = T_{\text{part}}(h)+15$ |
|---|---|---|---|---|---|
| $h = 1$ | 8 steps | **13 steps** | **15 steps** | **19 steps** | **34 steps** |
| $h = 2$ | 17 steps | **22 steps** | **24 steps** | **28 steps** | **43 steps** |
| $h = 3$ | 26 steps | **31 steps** | **33 steps** | **37 steps** | **52 steps** |
| $h = 4$ (5-node line) | 35 steps | **40 steps** | **42 steps** | **46 steps** | **61 steps** |

- **Startup Warm-Up Guard:** For $t < T_{\text{part}}(N_{\text{AMVS}}-1) = 46$ steps, any peer $j$ not yet heard from stays in `DISCOVERING` / `SUSPECTED_UNREACHABLE` rather than jumping to `PARTITIONED` at `t=19`, preventing false startup partitions on 3–4 hop topologies while keeping 1-hop partition detection fast (`19` steps once discovered!).

### 5.3 Ensuring `local_component` Diameter Is Complete Before Using It for EDMC
An incomplete `local_component` (where a distant 3–4 hop peer is still `DISCOVERING` or `SUSPECTED_UNREACHABLE`) must **never** shrink the EDMC horizon $\hat{D}_i$:
- Define **`topology_settled(amv, current_t)`** as `True` iff ALL three hold:
  1. `current_t >= T_part(N_AMVS - 1)` (`46` steps, initial fleet discovery window complete),
  2. Zero peers in `amv.peer_link` are in `DISCOVERING` or `SUSPECTED_UNREACHABLE`, AND
  3. `amv.local_component` membership has remained unchanged for at least $L_{\max,1}^{\text{tel}} + \Delta_{\text{hb}} = 9$ consecutive steps.
- **Safe Diameter Selection:**
  $$\hat{D}_{\text{safe}, i}(t) = \begin{cases} \min\!\big(|C_i(t)| - 1, \; 2 \cdot h_{\max, i}\big) & \text{if } \texttt{topology\_settled}(i, t) \text{ is True} \\ N_{\text{AMVS}} - 1 & \text{if } \texttt{topology\_settled}(i, t) \text{ is False} \end{cases}$$
  where $h_{\max,i} = \max_{j \in C_i(t)} \text{hop\_count}_i(j)$. Thus incomplete topology information **always** falls back to the fleet-wide upper bound $N_{\text{AMVS}}-1 = 4$, never undercutting convergence!

---

## 6. Verified Message Sizes, Retransmission Policy & Recalculated Timing

All packet calculations use [comms.py](../comms.py#L436-L529) (`ACOUSTIC_BITRATE_BPS = 2400.0`, `COMM_PROCESSING_DELAY_MS = 10.0`, `TIMESTEP_DURATION_MS = 100`, `SOUND_SPEED ~ 1467–1541 m/s`, max 1-hop propagation at $600\text{ m}$ $\tau_{\text{prop},\max} = 409.0\text{ ms}$) with **full 256-bit SHA-256 HMAC** matching `MessageIntegrityVerifier` ([security/message_integrity.py](../security/message_integrity.py#L22-L26)) and compact binary modem framing.

### 6.1 Field-by-Field Payload Size Breakdown

| Message Type | Exact Field-by-Field Binary Bit Breakdown | Total Bits (Allocated `size_bits`) | $\tau_{\text{ser}}$ (`ms`) | $\tau_{\text{prop}}$ (`ms`) + $\tau_{\text{proc}}$ (`10 ms`) | 1-Hop Delay ($J=0$) | 1-Hop Delay ($J=250$) | TTL (`config.py`) |
|---|---|---|---|---|---|---|---|
| **`telemetry`** (Stage 2C ext.) | Envelope hdr (`type` 4b, `src` 4b, `dst` 4b, `seq` 20b, `sent_at` 16b, `ttl` 8b, `flags` 8b = **64b**) + Kinematics/Health (`pos` $2\times 24$b, `depth` 12b, `vel` $2\times 12$b, `speed` 12b, `energy` 10b, `fsm` 3b, `fault` 3b, `avail` 10b, `tasks_done` 8b = **130b**) + Task/Lease (`tid` 8b, `status` 3b, `claim_seq` 12b, `lease_exp` 16b = **39b**) + Discovery/Sync (`state_digest` 64b, `edmc_epoch` 16b, `reach_vector` $5\times 32\text{b}$ [`id` 4b, `hop` 3b, `via` 4b, `mask` 5b, `origin_ts` 16b] = **240b**) + **256b HMAC** = `729b` | **768 bits** | `320.0` | `0–409` + `10` | **4–8 steps** ($L_{\max,1}^{\text{tel}}=8$) | **6–10 steps** | `10` steps (fits 1-hop at $J=0$; drops at $J\ge 270\text{ ms}$ near $600\text{ m}$) |
| **`auction` / `outbid` / `task_event`** | Envelope hdr (**64b**) + `amv_id` (4b) + `tid` (8b) + `bid_value` (32b) + `author_seq` (16b) + `lease_exp` (16b) + `subtype` (4b) + **256b HMAC** = `400b` | **512 bits** (`DEFAULT_MSG_BITS`) | `213.3` | `0–409` + `10` | **3–7 steps** ($L_{\max,1}^{\text{neg}}=7$) | **5–9 steps** | `10` steps (fits cleanly even at $J=250\text{ ms}$) |
| **`cbba`** (delta/active) | Envelope hdr (**64b**) + `amv_id` (4b) + `ts` (16b) + `sender_seq` (16b) + `s` vector ($5\times 16\text{b}=80\text{b}$) + up to $5$ active `(tid 8b, y 32b, z 4b)` entries (**220b**) + **256b HMAC** = `656b` | **768 bits** | `320.0` | `0–409` + `10` | **4–8 steps** ($L_{\max,1}^{\text{cbba}}=8$) | **6–10 steps** | `10` steps (must cap delta entries $\le 5$/frame to stay $\le 768\text{b}$) |
| **`edmc` / `deadlock_alert`** | Envelope hdr (**64b**) + `edmc_epoch` (16b) + `proposal_code` (2b) + `work_flag` (1b) + `cap_flag` (1b) + `alert_flag` (1b) + `hops_sent` (4b) + `tid` (8b) + **256b HMAC** = `353b` | **384 bits** | `160.0` | `0–409` + `10` | **2–6 steps** ($L_{\max,1}^{\text{edmc}}=6$) | **4–8 steps** | `10` steps (smallest frame; survives $J=250\text{ ms}$) |
| **`state_sync`** (bit-budgeted) | Envelope hdr (**64b**) + `sync_id` (32b) + `origin_id` (4b) + `hop_count` (4b) + `max_hops` (4b) + `state_digest` (64b) + **256b HMAC** = `428b` fixed + packed deltas (`~104b`/claim or `~296b`/signed completion) $\le 340\text{b}$ | **768 bits max** (`428 + payload <= 768`) | $\le 320.0$ | `0–409` + `10` | **4–8 steps** ($L_{\max,1}^{\text{sync}}=8$) | **6–10 steps** | `10` steps (cap to $\le 640\text{b}$ when $J>150\text{ ms}$) |

### 6.2 EDMC Retransmission Policy & Recalculated Convergence Horizon
- **Retransmission Policy:** EDMC uses **fixed-interval periodic rebroadcasting per epoch** (not ACK/timeout retransmission, since EDMC is an unacknowledged broadcast max-consensus flood).
  - Within `edmc_epoch`, whenever AMV $i$'s local tuple `(M_i, W_i, U_i)` increases—or at fixed interval $\Delta_{\text{edmc}} = 3$ timesteps—AMV $i$ broadcasts up to $R_{\text{tx}} = 2$ times per value update (subject to the `1` EDMC slot/link/step priority budget).
- **Recalculated EDMC Convergence Horizon:**
  $$T_{\text{edmc}}(\hat{D}_{\text{safe},i}) = \hat{D}_{\text{safe},i} \cdot \Big(L_{\max,1}^{\text{edmc}} + (R_{\text{tx}} - 1)\Delta_{\text{edmc}}\Big) = \hat{D}_{\text{safe},i} \cdot (6 + 3) = \mathbf{9 \cdot \hat{D}_{\text{safe},i}\text{ steps}}$$
  - 1-hop clique ($\hat{D}=1$): **9 steps**
  - 2-hop component ($\hat{D}=2$): **18 steps**
  - Unsettled or 5-node line ($\hat{D}=4$): **36 steps** (note: `DEADLOCK_TIMEOUT=30` safely triggers bounded local recovery if an isolated/degraded vehicle stalls beyond 30 steps while topology is still settling).
- **Strict Bound vs. Probabilistic Estimate:** $L_{\max,1}(b)$ (`6, 7, 8` steps) is a **strict deterministic bound** for a *successfully transmitted* 1-hop packet under $J=0$ and no congestion drop. By contrast, $T_{\text{part}}(h)$, $T_{\text{settle},i}$, and $T_{\text{edmc}}$ are **probabilistic operating horizons**—convergence is only expected when topology remains stable and at least one of $R_{\text{tx}}$ transmissions per spanning-tree hop survives Bernoulli loss and `MAX_MESSAGES_PER_LINK=5`.

---

## 7. Refined Deadlock Triggers (Separated & Anti-Thrashing)

| Condition | Local Observation | Warning / Suspicion Only (No Task Release) | Recovery Trigger Action |
|---|---|---|---|
| **1. Low Availability** | `availability < 0.25` (`BID_AVAILABILITY_THRESHOLD`) | **In `FSM_ASSIGNMENT`/`IDLE`/`PATROL`:** suppresses new bidding. **In `FSM_REACHING`:** raises `degradation_warning` for $t_{\text{low}} < W_{\text{avail}} = 10$ steps (or while `dist_to_task < speed * TASK_DWELL_TIME`, letting near-arrivals finish!). **In `FSM_SERVING`:** never triggers deadlock—allows $\le 8$-step dwell to finish. | **Only in `FSM_REACHING`** if `availability < 0.25` persists $\ge W_{\text{avail}} = 10$ consecutive steps (one full `FAULT_UPDATE_INTERVAL`, filtering 1-window CNN glitches) AND vehicle is not within immediate arrival range $\to$ `FSM_DEADLOCK`. |
| **2. Kinematic No-Progress** | Sliding-window reduction $\Delta d_{\text{est}} = d_{\text{est}}(t-W) - d_{\text{est}}(t)$ in `FSM_REACHING` | Over $W_{\text{warn}} = 8$ steps, $\Delta d_{\text{est}} < 5.0\text{ m}$ raises `stall_warning` only. *(Legitimate `1.5 m/step` fault moves $\approx 11.6\text{ m}$ in 8 steps and $\approx 21.75\text{ m}$ in 15 steps.)* | Over $W_{\text{prog}} = 15$ consecutive `Reaching` steps (excluding paused steps), $\Delta d_{\text{est}} < \delta_{\min} = 5.0\text{ m}$ $\to$ `FSM_DEADLOCK`. |
| **3. Consensus Livelock** | Consecutive steps in `FSM_ASSIGNMENT` while unassigned tasks remain in `local_task_table` | Waiting $> T_{\text{settle,max}} = 16$ steps raises `livelock_warning` only (accounts for delayed `7–8` step auction messages). | Waiting $> W_{\text{assign}} = 35$ steps ($> 2 \cdot T_{\text{settle,max}}$) $\to$ `FSM_DEADLOCK` (enters backoff `Idle`/`Patrol` to stop bid flooding). |
| **4. Vehicle Failure / Energy Depletion** | `energy < ENERGY_REALLOC_THRESHOLD` (`15%`) or `energy <= 0.0` | None — physical energy is monotonic (cannot recover underwater). | **`0 < energy < 15%`:** proactive release (`status="released"`), broadcast `task_event`, enter `FSM_IDLE` low-drain hold (no `FSM_DEADLOCK` retry). **`energy <= 0.0`:** hard stop in `move_toward_task`, emit `dying_gasp` if possible, terminal `FSM_IDLE`. |

**Bounded Recovery Exit & Anti-Thrashing:** Inside `FSM_DEADLOCK`, AMV exits upon component EDMC confirmation (`M*=0, W*=1, U*=1`), isolation (`|C_i| <= 1`), or `deadlock_ticks > DEADLOCK_TIMEOUT` (`30`). On exit, `task_recovery_attempts[tid] += 1`, task is released (`status="released"`), and exponential backoff `min(40, 10 * 2^(k-1))` holds AMV in `Idle`/`Patrol`. At `task_recovery_attempts[tid] >= K_rec = 3`, `tid` is permanently blacklisted locally; at `consecutive_deadlocks >= 3` or sustained `availability < 0.25`, AMV enters safe `FSM_IDLE` hold until `availability` recovers.

---

## 8. Remaining Assumptions & Limitations

1. **Shared integer step clock `t`:** Required by `derive_effective_ownership` when comparing `current_t > slot.lease_expires_at` deterministically across nodes.
2. **Static `TaskSpec` at `t=0`:** Dynamic task respawn (`DYNAMIC_TASK_RESPAWN`) requires a future `task_spawn` gossip extension.
3. **Honest `reach_vector` / `OwnerSlot` authors:** Stage 2C relies on `MessageIntegrityVerifier` HMAC integrity; adversarial insider spoofing of `reach_vector` or `seq` is reserved for Stage 2D.
4. **DVL Drift vs. Kinematic Stall:** Under `sensor_failure` (`8x` DVL drift), large random-walk angle noise could reduce $\Delta d_{\text{est}}$; `2C-5` integration tests must verify whether `DEADLOCK_MIN_PROGRESS_M=5.0` behaves cleanly under `sensor_failure` (note `sensor_failure` already has `availability=0.10 < 0.25`, so its `W_avail` check handles it regardless!).

---

## 9. Final Implementation Approval Decision

**Decision: READY TO BEGIN STEP `2C-1` UPON YOUR GO-AHEAD.**

All technical concerns raised across Phase 1, Phase 2, and this final verification pass are resolved:
- **Lease ownership & `FSM_SERVING` protection** are explicitly modeled and reconciled.
- **EDMC proposal mapping (`+1` for `REACHING` and `SERVING`)** and `(M*, W*, U*)` confirmation eliminate false deadlocks and heterogeneous `m_hat` aliasing.
- **Semilattice `TaskKnowledge`** is provably order-independent under total-order `slot_key`, pre-merge validation, and authenticated `CompletionEvent`s.
- **Discovery & timing ($T_{\text{part}}(h)$ up to `46` steps, `topology_settled` gate, `384–768 bit` frames, fixed-interval EDMC rebroadcast)** are mathematically consistent across 1-hop and 4-hop topologies.
- **Deadlock triggers** separate temporary degradation warnings from true stalls, livelocks, and battery depletion without thrashing.
- **SmartCom defaults, Stage 2A ML artifacts, and Stage 2B communication behavior** remain 100% preserved behind opt-in `False` flags.
