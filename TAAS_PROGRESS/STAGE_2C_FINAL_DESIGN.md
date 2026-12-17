# STAGE 2C FINAL DESIGN: Partition-Aware Decentralized Coordination and Recovery

> **Document Status:** Final Architecture & Technical Specification (Design-Only Pass on branch `TAAS`, Stage 2B baseline commit `684d406`).  
> **Preservation Guarantee:** Zero edits made to source code, `config.py` defaults, tests, Stage 2A ML artifacts, Stage 2B communication code, or SmartCom `main`. No Stage 2C-1 code has been started.

---

## 1. Final Architecture

Stage 2C transforms the coordination layer from a synchronous, globally-coupled dispatcher into a **message-gated, partition-aware decentralized architecture** built strictly atop Stage 2B's `CommsMesh` transport (`MessageEnvelope`, normalized packet loss, physical propagation + serialization + processing + jitter latency, HMAC verification, TTL expiry, typed inboxes) and `AMV` telemetry cache (`neighbor_telemetry`).

```
+-----------------------------------------------------------------------------------+
| Simulation Orchestrator (main.py, comms.py, physics.py)                           |
| - Steps physics & DVL drift    - Rebuilds ground-truth CommsMesh.graph            |
| - Advances CommsMesh queue     - Tracks physical Task completion & post-hoc KPIs  |
+-----------------------------------------------------------------------------------+
                                        |  ONLY via 1-hop CommsMesh envelopes
                                        v  (no cross-AMV reads in decision path)
+-----------------------------------------------------------------------------------+
| Per-AMV Decentralized Runtime (independent per AMV i)                             |
|                                                                                   |
|  1. Link & Component Discovery (Distance-Vector Reachability + 5-State Link FSM)  |
|     -> Maintains peer_link[j] & local_component C_i(t)                            |
|                                                                                   |
|  2. Task Ownership Semilattice (local_task_table[tid])                            |
|     -> Completion G-Map + Per-Author Causal OwnerSlots + Lease Fences             |
|                                                                                   |
|  3. Primary Coordinator: Async Miele Auction + Component-Local EDMC               |
|     -> Per-step ingest, adaptive T_settle, normalized {-1,0,+1} EDMC              |
|     (Fair Baseline Variant: Async CBBA w/o custom reconciliation)                 |
|                                                                                   |
|  4. Local Deadlock & Bounded Recovery                                             |
|     -> Availability + delta_d progress + livelock -> K_rec=3 & exp backoff        |
|                                                                                   |
|  5. Multi-Hop Anti-Entropy Reconciliation (state_sync)                            |
|     -> Digest diff trigger, sync_id dedup, prioritized 5-slot/link scheduler      |
+-----------------------------------------------------------------------------------+
```

### Key Architectural Separation
- **Simulator Ground Truth vs. AMV Local Beliefs:** `Task` positions and priorities (`TaskSpec`) are shared at `t=0` as the static mission manifest. Runtime task status (`unassigned`, `claimed`, `serving`, `completed`) is tracked **independently** inside each AMV's `local_task_table`, updated only by local execution or delivered `CommsMesh` messages. Ground-truth `tasks` is updated by physical arrival/dwell (`tick_serving`) strictly for simulator physics and post-hoc evaluation (`metrics.py`), never read by any AMV decision function when `DECENTRALIZED_COORD_ENABLED=True`.
- **Recommended Scope Boundary (Justified in Section 9.4):**
  - **Primary Proposed System:** Asynchronous Miele Auction + Component-Local Normalized EDMC + Distance-Vector Partition Detection + Bounded Deadlock Recovery + `state_sync` Reconciliation.
  - **CBBA Baseline Scope:** Adapt [cbba.py](../cbba.py) to run legally as a **message-gated asynchronous baseline** (fixing its Phase 3->2 order, circular `main` import, and `local_task_table` isolation) **without** building a bespoke partition-aware bundle reconciliation protocol—deferring multi-task bundle merge extensions to future work.

---

## 2. Assumptions and Limitations

### 2.1 Explicit System Assumptions
1. **Shared Discrete Simulation Clock ($t$):** All AMVs share the integer simulation timestep index `t` for `msg_timestamp`, `lease_expires_at`, and `completed_at`. Clock drift/skew is not modeled; if physical clock skew is introduced later, timestamps in leases must switch to relative elapsed age (`receive_age`) and Lamport clocks.
2. **Static Initial Mission Manifest (`t=0`):** Every AMV begins with identical immutable `(task_id, position, priority_weight, arrival_order)` for the `N_TASKS=15` initial tasks. (`DYNAMIC_TASK_RESPAWN` is out of scope unless a `task_spawn` gossip message is added.)
3. **Symmetric Physical Link Model:** `CommsMesh.rebuild_graph` (`comms.py:389-431`) creates undirected edges using midpoint depth $\bar{z} = (z_a + z_b)/2$.
4. **Honest-But-Partitioned Scope for Stage 2C:** Stage 2C assumes `MessageIntegrityVerifier` HMAC checks prevent external tampering; adversarial Byzantine insider spoofing of `state_sync` or `reach_vector` is deferred to Stage 2D.
5. **Graph Rebuild Cadence:** Currently [main.py](../main.py#L637) calls `comms.rebuild_graph()` every `FAULT_UPDATE_INTERVAL=10` steps (while `config.GRAPH_REBUILD_INTERVAL=10` is unused). Under Stage 2C, `main.py` should rebuild `comms.graph` every `GRAPH_REBUILD_INTERVAL` (and optionally `1` step in high-resolution partition experiments) while **post-hoc evaluation** computes true geometric connectivity directly from AMV `(x, y, depth)` at every timestep `t`.

### 2.2 Explicit Limitations
- **Physical Duplicate Work Cannot Be Undone:** If two disconnected AMVs physically travel to and serve the same task before reconnecting, reconciliation prevents further duplication and keeps completion counts accurate, but cannot refund already-consumed battery energy or travel timesteps.
- **Silence vs. Failure Indistinguishability (FLP Constraint):** Under arbitrary packet loss or long partitions, a silent peer cannot be proven dead from silence alone; `SUSPECTED_FAILED` is a reversible heuristic state, not an irreversible tombstone.
- **No Guaranteed Convergence Under Perpetual Churn:** Both EDMC and `state_sync` require bounded periods of topology stability and successful message delivery (formalized in Sections 5 and 9).

---

## 3. Formal Protocol Descriptions

### 3.1 Complete Multi-Hop Local-Component Discovery (Distance-Vector Reachability)
In the previous draft, advertising only `known_1hop_alive` limited discovery to 2 hops—meaning in a 5-node line $0-1-2-3-4$, node $0$ would never learn of nodes $3$ or $4$ and would falsely declare a partition.

**Solution: Loop-Free Bounded Distance-Vector Reachability Inside Telemetry.**  
Each AMV $i$ maintains a local reachability table `reach_table[j]` for every $j \in \{0, \dots, N_{\text{AMVS}}-1\}$:
- `hop_count`: `0` for self, `1` for direct neighbor, `h + 1` via relay $k$ (valid only if $1 \le h+1 \le N_{\text{AMVS}}-1$).
- `next_hop`: `j` (if 1-hop) or `k` (if relayed).
- `path_mask`: $N_{\text{AMVS}}$-bit bitmask of nodes on the advertised path (for $N=5$, just 5 bits—prevents routing loops and count-to-infinity completely; AMV $i$ drops any advertisement where bit $i$ is already set).
- `origin_ts`: **Immutable timestamp stamped solely by node $j$ when $j$ generated its heartbeat.** Intermediate relays NEVER refresh `origin_ts`!
- `origin_seq`: Monotonic telemetry `seq_num` generated by $j$.

**How Expiration, Topology Invalidation, Splits, and Merges Work:**
1. **End-to-end age check:** At any AMV $i$, the age of peer $j$'s reachability is $t - \text{reach\_table}[j].\text{origin\_ts}$. Because intermediate nodes never overwrite `origin_ts`, stale multi-hop paths expire automatically once $j$ stops transmitting or becomes disconnected, without count-to-infinity.
2. **Immediate link-down invalidation:** When 1-hop neighbor $k$ transitions to `SUSPECTED_UNREACHABLE` or `PARTITIONED`, AMV $i$ immediately marks all entries with `next_hop == k` as invalid (falling back only to an alternate route whose `origin_ts` is still fresh).
3. **Local view qualification:** `local_component` $C_i(t) = \{i\} \cup \{j : \text{peer\_link}[j].\text{state} \in \{\texttt{CONNECTED}, \texttt{DEGRADED}\}\}$ is a **conservative local reachability view**, NOT an oracle of `CommsMesh.graph`. Under stable connectivity lasting $\ge (N_{\text{AMVS}}-1)\cdot \Delta_{\text{hb}} + (N_{\text{AMVS}}-1)\cdot L_{\max,1}$ steps with non-zero delivery along at least one simple path, $C_i(t)$ converges to the exact connected component $C_{\text{true}}(i,t)$. During transient loss or mid-propagation, $C_i(t) \subseteq C_{\text{true}}(i,t)$.
4. **Split & Merge detection:**
   - *Split:* Detected locally when $|C_i(t)| < |C_i(t-1)|$ (a peer's freshest `origin_ts` across all loop-free paths exceeds $T_{\text{part}}(h)$).
   - *Merge:* Detected locally when a peer $j \notin C_i(t-1)$ delivers a direct valid packet OR appears in a neighbor's `reach_vector` with $t - \text{origin\_ts}_j \le T_{\text{susp}}(h)$ and bit $i$ clear in `path_mask`.

### 3.2 Five-State Per-Peer Link & Failure Suspicion FSM
Each AMV $i$ classifies every peer $j \neq i$ using:
- `direct_silence` = $t - \text{last\_direct\_msg\_ts}[j]$ (from any valid direct envelope from $j$)
- `best_route_age` = $t - \text{reach\_table}[j].\text{origin\_ts}$ (via `CONNECTED`/`DEGRADED` 1-hop relay $k$, $h = \text{hop\_count} \ge 2$)
- `ewma_pdr`: $\hat{r}_{ij} \leftarrow 0.8\,\hat{r}_{ij} + 0.2\,\mathbf{1}[\text{direct rx within } L_{\max,1}^{\text{tel}}]$

| State | Entry Condition | Exit Condition | Hysteresis / Purpose |
|---|---|---|---|
| `CONNECTED` | Init (`t=0`), or from `DEGRADED` after $\ge 2$ direct packets and $\hat{r}_{ij} \ge 0.55$ | -> `DEGRADED` if `direct_silence > T_deg` OR $\hat{r}_{ij} < 0.50$ OR reachable only indirectly ($h \ge 2$) | $\theta_{\text{rec}}=0.55 > \theta_{\text{deg}}=0.50$ prevents oscillation on $0.70 R$ links |
| `DEGRADED` | Lossy direct link, or `direct_silence in (T_deg, T_susp]`, or fresh multi-hop route `best_route_age <= T_susp(h)` | -> `CONNECTED` (above) or -> `SUSPECTED_UNREACHABLE` if `direct_silence > T_susp(1)` AND no fresh indirect route (`best_route_age > T_susp(h)`) | Peer stays in `local_component` $C_i(t)$; prevents premature partition on multi-hop or lossy links |
| `SUSPECTED_UNREACHABLE` | Both direct and multi-hop evidence absent past `T_susp` | -> `DEGRADED`/`CONNECTED` on any fresh direct/indirect evidence; -> `PARTITIONED` once `silence > T_part(h_last)` | **Zero-action buffer:** absorbs bursty $p_{\text{loss}}=0.65$ without triggering partition or task release |
| `PARTITIONED` | Silence exceeds $T_{\text{part}}(h_{\text{last}})$ across all routes | -> `DEGRADED`/`CONNECTED` on **1** fresh direct/indirect sighting (triggers `state_sync`); -> `SUSPECTED_FAILED` if `T_fail` & failure clue met | Removes $j$ from $C_i(t)$; allows $j$'s expired task leases to be fenced after `lease_ttl` |
| `SUSPECTED_FAILED` | `PARTITIONED` for $\ge T_{\text{fail}} = T_{\text{part}}(h_{\text{last}}) + T_{\text{grace}}$ AND clue: (`dying_gasp` OR projected $E_j \le 0$ OR proximity probe within $200\text{ m}$ silent for $L_{\max,1}+3\Delta_{\text{hb}}$) | **Reversible:** **1** valid direct/indirect packet returns $j \to$ `DEGRADED` and triggers `state_sync` | Distinguishes likely dead AUV from distant partition without global `a.energy` oracle |

### 3.3 Asynchronous Miele Auction (Primary Allocator)
1. **Per-step Ingest:** Drain `"auction"`, `"outbid"`, `"task_event"` from `comms_mesh.deliver_envelopes(t, receiver_ids=[i], message_types=...)`. Reject duplicates and stale sender sequences (`sender_seq <= last_seq[sender_id]`). Update `local_prices[tid]` and `claims_by_amv` (Section 4). If AMV $i$'s provisional or `Reaching` task is beaten by deterministic projection `derive_effective_ownership`, release locally (`status="released"`, incrementing own `seq`) and return to `FSM_ASSIGNMENT`.
2. **Adaptive Settling & Commitment:** In `FSM_ASSIGNMENT` (outside cooldown), if provisional bid `tid` is uncontested for `settle_timer` steps ($T_{\text{settle},i}(t)$ derived in Section 6.3, `0` when $|C_i(t)|=1$), transition `Assignment -> Reaching`, increment `seq`, update `claims_by_amv[i]` (`status="claimed"`, `lease_expires_at = t + lease_ttl`), and broadcast `task_event`.
3. **Preemption Safety:** Because `Reaching` does not lock at $10^9$, any higher bid or `outbid` arriving after `T_settle` (due to delay or partition healing) still preempts cleanly. Entering `FSM_SERVING` updates `claims_by_amv[i]` to `status="serving"` and broadcasts `task_event`.

### 3.4 Multi-Hop `state_sync` Anti-Entropy Protocol
1. **Triggers:** (a) Peer $j$ transitions `PARTITIONED`/`SUSPECTED_FAILED -> DEGRADED/CONNECTED`; (b) received `telemetry` has `peer.state_digest != self.state_digest`; or (c) local table mutated—each rate-limited by `sync_cooldown[j]` (`>= 2 * L_max1_sync`).
2. **Payload & Bounded Relay:** `state_sync` carries `sync_id`, `origin_id`, `sender_id`, `hop_count`, `max_hops = N_AMVS - 1`, `state_digest`, `completions` (delta/all), and up to `4` dirty `(tid, OwnerSlot / fenced_seq)` records per packet (`size_bits <= 768`, paginated round-robin if more dirty tasks exist). Receivers deduplicate by `sync_id`, apply semilattice `merge_task_knowledge`, and relay if `hop_count < max_hops` and table changed.
3. **Per-Link Priority Budget (`MAX_MESSAGES_PER_LINK = 5`):** Outbound per-neighbor slots are allocated strictly in order: (1) `telemetry` (1 slot), (2) `edmc`/`deadlock_alert` (1 slot), (3) `auction`/`outbid`/`task_event` (2 slots), (4) `state_sync` (remaining 1–2 slots).

### 3.5 Bounded Deadlock Detection & Recovery
- **Local triggers (every step `t`, zero global reads):**
  1. *Availability deadlock:* `FSM_REACHING` and `availability < BID_AVAILABILITY_THRESHOLD` (`0.25`).
  2. *Kinematic no-progress stall:* `FSM_REACHING` and sliding-window reduction $\Delta d_{\text{est}}(t - W_{\text{prog}}, t) < \delta_{\min} = 5.0\text{ m}$ over $W_{\text{prog}} = 15$ steps (since slowest valid fault speed `1.5 m/step` moves $\approx 21.75\text{ m}$ in 15 steps, avoiding false stalls on slow vehicles).
  3. *Consensus livelock:* `FSM_ASSIGNMENT` with uncompleted unassigned tasks in `local_task_table` for $> W_{\text{assign}} = 35$ steps ($> 2 \cdot T_{\text{settle,max}}$, preventing false triggers under acoustic delay).
- **Recovery & Termination Bound:** Entering `FSM_DEADLOCK` broadcasts `deadlock_alert` and runs component EDMC. Exit occurs via: (a) component EDMC confirmation / ranked pause, (b) isolated (`|C_i| <= 1`), or (c) `deadlock_ticks > DEADLOCK_TIMEOUT` (now reachable!). On exit, task is released (`status="released"`), `task_recovery_attempts[tid]` increments, and exponential backoff `min(40, 10 * 2^(k-1))` puts AMV in `Idle`/`Patrol`. If `task_recovery_attempts[tid] >= K_rec` (`3`), `tid` is permanently added to `blacklisted_tasks`; if `consecutive_deadlocks >= K_rec` or `availability < 0.25` persists, AMV enters terminal safe `FSM_IDLE` hold until availability recovers—strictly bounding reallocations.

---

## 4. Task Ownership and Reconciliation Rules

### 4.1 Why the Previous Single-Slot Register Was Not Associative
In `STAGE_2C_DESIGN_REVIEW.md`, storing a single `(owner_id, epoch)` slot failed associativity when combining `{A claims (bid 0.6), A releases, B claims (bid 0.5)}`: $\text{merge}(\text{merge}(A_{\text{claim}}, A_{\text{rel}}), B_{\text{claim}}) = B_{\text{claim}}$, whereas $\text{merge}(\text{merge}(A_{\text{claim}}, B_{\text{claim}}), A_{\text{rel}}) = A_{\text{rel}}$ (`unassigned`) because $B_{\text{claim}}$ was discarded before $A_{\text{rel}}$ arrived!

### 4.2 Semilattice Data Structure (Provably Order-Independent)
For each task `tid`, every AMV $i$ maintains a `TaskKnowledge` object composed of three **monotone join-semilattices**:

1. **`completions: set[CompletionEvent]`** — Grow-Only Set (G-Set) of validated events:
   `CompletionEvent = (event_id: str, completed_by: int, completed_at: int, quality: str)`.
   - *Validation:* Accepted only if `tid` exists in static `TaskSpec`, `0 <= completed_by < N_AMVS`, `0 <= completed_at <= current_t`, and `CommsMesh` HMAC verification succeeded.
   - *Idempotency:* Set union `|` deduplicates identical `event_id`s; mission completion counts distinct `tid`s with `len(completions) > 0` (at most `1` per task), while `len(completions) > 1` records physical duplicate execution for metrics.

2. **`claims_by_amv: dict[int, OwnerSlot]`** — One slot per AMV $a \in \{0, \dots, N_{\text{AMVS}}-1\}$, **written exclusively by AMV $a$ itself** (`single-writer` causal counter `seq`):
   ```python
   OwnerSlot(
       amv_id: int,
       seq: int,                     # strictly increasing per-author counter for tid
       status: str,                  # "released" | "claimed" | "serving"
       bid_value: float,
       claimed_at: int,
       lease_expires_at: int,
       serving_started_at: Optional[int],
       remaining_dwell_est: int,
   )
   ```

3. **`fenced_up_to_seq: dict[int, int]`** — Integer max-register per AMV $a$ (`0` initially). When peer $a$ is `PARTITIONED` or `SUSPECTED_FAILED` in $i$'s local view and `current_t > slot.lease_expires_at` (for `claimed`, or `SUSPECTED_FAILED` for `serving`), $i$ sets `fenced_up_to_seq[a] = max(fenced_up_to_seq[a], slot.seq)`. If $a$ later wakes up and bids again, $a$ sets its new `seq = max(a.seq, fenced_up_to_seq[a]) + 1`, cleanly out-versioning the fence.

### 4.3 Merge Operator & Deterministic Ownership Projection
```python
def join_task_knowledge(local: TaskKnowledge, incoming: TaskKnowledge) -> TaskKnowledge:
    merged = TaskKnowledge(tid=local.tid)
    # 1. G-Set union for completions
    merged.completions = local.completions | incoming.completions
    # 2. Pointwise max by single-writer seq for per-AMV slots
    for a in range(config.N_AMVS):
        s_loc = local.claims_by_amv.get(a)
        s_inc = incoming.claims_by_amv.get(a)
        if s_loc is None:
            merged.claims_by_amv[a] = s_inc
        elif s_inc is None:
            merged.claims_by_amv[a] = s_loc
        else:
            merged.claims_by_amv[a] = s_inc if s_inc.seq > s_loc.seq else s_loc
        # 3. Pointwise integer max for lease fences
        merged.fenced_up_to_seq[a] = max(
            local.fenced_up_to_seq.get(a, 0),
            incoming.fenced_up_to_seq.get(a, 0),
        )
    return merged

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
**Proof of Order-Independence (SEC / Strong Eventual Consistency):**  
`join_task_knowledge` is the Cartesian product of Set Union ($\cup$) and pointwise integer `max` over single-writer sequence numbers (`seq` is unique per `(a, tid)` because only AMV $a$ creates `OwnerSlot(amv_id=a, seq=...)`). Both $\cup$ and $\max$ are **commutative, associative, and idempotent**. Because `derive_effective_ownership` is a pure deterministic function of `TaskKnowledge`, any two AUVs that have ingested the same set of updates—regardless of arrival order, duplicates, or reordered paths—derive the **exact same** `(exec_status, owner_id)`!

---

## 5. EDMC Convergence Conditions

### 5.1 Normalized Lattice & Local Diameter Estimate
- Each AMV $i$ maps its FSM state to $p_i \in \{-1, 0, +1\}$ (`Reaching -> +1`, `Deadlock -> 0`, `Other -> -1`). This eliminates integer aliasing when disconnected AMVs hold different local capacity estimates $\hat{m}_{t,i}$.
- Using its Distance-Vector `reach_table` (Section 3.1), AMV $i$ computes its local eccentricity bound $h_{\max,i} = \max_{j \in C_i(t)} \text{hop\_count}_i(j)$ and local diameter estimate $\hat{D}_i = \min(|C_i(t)| - 1, 2 \cdot h_{\max,i})$ (requiring zero access to `CommsMesh.graph`).

### 5.2 Formal Convergence Theorem & Explicit Qualifications
For component $C$ over an epoch window $[t_0, t_0 + T_{\text{edmc}}]$:
- **Condition C1 (Stable Connected Subgraph & Quiescent Proposals):** The subgraph induced by $C$ remains connected with diameter $D(C) \le \hat{D}_i$ and no node in $C$ transitions into/out of `Reaching`/`Deadlock` during $[t_0, t_0 + T_{\text{edmc}}]$.
- **Condition C2 (Spanning Delivery Opportunity):** For the maximum-proposing node(s) $i^* \in \arg\max_{k \in C} p_k$ and every $j \in C$, there exists at least one simple path $(i^* = v_0, v_1, \dots, v_h = j)$ ($h \le D(C)$) on which at least one forwarded `edmc` transmission succeeds at each hop $(v_{r-1}, v_r)$ within $[t_0, t_0 + T_{\text{edmc}}]$ before `NEGOTIATION_TTL_STEPS` expiry.
- **Condition C3 (Epoch Synchronization):** All $k \in C$ share `edmc_epoch` (any node observing a higher epoch resets its local max to $\max(p_k, \text{incoming})$ and joins the epoch).
- **Condition C4 (Hop Latency & Retransmission Horizon):** Distinguish **hop distance** $h \le D(C)$ from **transmissions per hop** $R_{\text{tx}} \ge 1$. Under Bernoulli link loss $p_{\text{loss}}$, a single flood attempt fails across $h$ hops with probability $1 - (1-p_{\text{loss}})^h$. Therefore, each node holding a new epoch max retransmits up to $R_{\text{tx}}$ times spaced by $\Delta_{\text{retx}}$ steps (e.g., $R_{\text{tx}} = 2$, $\Delta_{\text{retx}} = 2$), giving convergence horizon:
  $$T_{\text{edmc}}(\hat{D}_i) = \hat{D}_i \cdot \Big(L_{\max,1}^{\text{edmc}} + (R_{\text{tx}} - 1)\Delta_{\text{retx}}\Big)$$

**Guarantee vs. Failure Modes:**
- **Under C1–C4:** By associativity, commutativity, and idempotence of $\max$, delayed and out-of-order packets within the same `edmc_epoch` cannot corrupt $M_j$, and every $j \in C$ converges to $M^* = \max_{k \in C} p_k$ by $t_0 + T_{\text{edmc}}$. Deadlock is confirmed iff $M^* == 0$ and $\hat{m}_{t,j} > 0$.
- **When C1–C4 do NOT hold (arbitrary packet loss or topology churn):** Convergence is **not guaranteed**.
  - *Split mid-epoch:* `local_component` change triggers a new `edmc_epoch`, discarding prior-epoch packets.
  - *Merge mid-epoch:* Reconnection triggers `state_sync` and advances `edmc_epoch`, preventing stale deadlock actions.
  - *Unresolved loss of a `+1` (`Reaching`) message:* A `Deadlock` node may prematurely observe $M_i = 0$ and conservatively release its own task—which remains safe via `DEADLOCK_TIMEOUT` and bounded `K_rec=3` recovery.

---

## 6. Communication Timing Calculations

From [comms.py](../comms.py#L436-L529), [physics.py](../physics.py#L47-L58, L113-L119), and [config.py](../config.py#L165-L182):
- `ACOUSTIC_BITRATE_BPS = 2400.0` ($2.4\text{ bits/ms}$), `COMM_PROCESSING_DELAY_MS = 10.0`, `TIMESTEP_DURATION_MS = 100`.
- Worst-case 1-hop propagation at $R_{\max} = 600\text{ m}$, $c_{\min} = 1467\text{ m/s}$: $\tau_{\text{prop},\max} = 409.0\text{ ms}$.
- **Strict Bound vs. Estimate:** For a single *successfully transmitted* 1-hop packet, $L_{\max,1}(b, J_{\max}) = \lceil (\tau_{\text{prop},\max} + \tau_{\text{ser}}(b) + \tau_{\text{proc}} + J_{\max}) / 100 \rceil$ is a **strict upper bound** on 1-hop delivery steps. However, end-to-end protocol windows ($T_{\text{part}}, T_{\text{settle}}, T_{\text{edmc}}$) remain **stochastic design horizons** because Bernoulli packet loss and `MAX_MESSAGES_PER_LINK=5` queueing can drop packets.

### 6.1 Per-Message-Type Timing Breakdown (Nominal $J_{\max} = 0$, High-Jitter $J_{\max} = 250\text{ ms}$)

| Message Type | Payload Contents & Compact Size (`bits`) | $\tau_{\text{ser}}$ (`ms`) | $\tau_{\text{prop}}$ (`ms`, 0–600 m) | $\tau_{\text{proc}}$ (`ms`) | 1-Hop Delay ($J=0$) | 1-Hop Delay ($J=250$) | Configured TTL (`config.py`) & Implication |
|---|---|---|---|---|---|---|---|
| `telemetry` (Stage 2C ext.) | Base telemetry + 64b `state_digest` + 16b `edmc_epoch` + $5\times 32\text{b}$ `reach_table` = **768 bits** | `320.0` | `0.0–409.0` | `10.0` | **4–8 steps** ($L_{\max,1}^{\text{tel}}=8$) | **6–10 steps** | `TELEMETRY_TTL_STEPS=10`: Fits 1-hop cleanly at $J=0$; at $J\ge 270\text{ ms}$ near $600\text{ m}$, `expires_at` drops may occur (expected physical expiry). |
| `auction`, `outbid`, `task_event` | Header + `tid` + `bid` + `seq` + `epoch` + HMAC = **512 bits** (`DEFAULT_MSG_BITS`) | `213.3` | `0.0–409.0` | `10.0` | **3–7 steps** ($L_{\max,1}^{\text{neg}}=7$) | **5–9 steps** | `NEGOTIATION_TTL_STEPS=10`: Fits 1-hop even at $J=250\text{ ms}$; 2-hop requires fresh hop re-creation (`sent_at` updated on relay). |
| `cbba` (delta/active) | Header + active `(y, z)` entries + `s` vector + HMAC $\le$ **768 bits** | `320.0` | `0.0–409.0` | `10.0` | **4–8 steps** ($L_{\max,1}^{\text{cbba}}=8$) | **6–10 steps** | `NEGOTIATION_TTL_STEPS=10`: Must cap active bundle/delta entries so frame stays $\le 768\text{ bits}$. |
| `edmc`, `deadlock_alert` | `epoch` + 2b `proposal_code` + flags + HMAC = **256 bits** | `106.7` | `0.0–409.0` | `10.0` | **2–6 steps** ($L_{\max,1}^{\text{edmc}}=6$) | **4–8 steps** | `NEGOTIATION_TTL_STEPS=10`: Smallest frame; comfortably survives $J=250\text{ ms}$ across 1 hop. |
| `state_sync` (batched) | Header + `sync_id` + `digest` + $\le 4$ task deltas ($\sim 128\text{b}$ ea) $\le$ **768 bits** | `320.0` | `0.0–409.0` | `10.0` | **4–8 steps** ($L_{\max,1}^{\text{sync}}=8$) | **6–10 steps** | `DEFAULT_MESSAGE_TTL_STEPS=10`: Batch cap $\le 4$ records (or $\le 3 \Rightarrow 640\text{ bits}$ under high jitter) prevents TTL expiry. |

*(Note: When `TX_SERIALIZATION_DELAY_ENABLED=False`, $\tau_{\text{ser}}=\tau_{\text{proc}}=0$, reducing every $L_{\max,1}$ above by `2–3` steps; when `NEGOTIATION_DELAY_ENABLED=False`, `auction`/`edmc`/`cbba` deliver in `0` steps per Stage 2B.)*

### 6.2 Recalculated Protocol Thresholds ($\Delta_{\text{hb}}=1, p_{\text{ref}}=0.65$)
- **1-hop Partition FSM ($L_{\max,1}^{\text{tel}} = 8$ steps):**
  - $T_{\text{deg}}(1) = 8 + 5(1) = \mathbf{13}$ steps ($\alpha=0.15$)
  - $T_{\text{susp}}(1) = 8 + 7(1) = \mathbf{15}$ steps ($\alpha=0.05$)
  - $T_{\text{part}}(1) = 8 + 11(1) = \mathbf{19}$ steps ($\alpha=0.01$)
  - $T_{\text{fail}}(1) = 19 + 15 = \mathbf{34}$ steps (plus failure clue!)
- **Multi-hop Route Staleness ($h \in \{2, \dots, N-1\}$):**
  $$T_{\text{susp}}(h) = h \cdot L_{\max,1}^{\text{tel}} + k_{\text{susp}}\Delta_{\text{hb}}, \qquad T_{\text{part}}(h) = \min\!\big(T_{\text{part,cap}}, \; h \cdot L_{\max,1}^{\text{tel}} + k_{\text{part}}\Delta_{\text{hb}}\big)$$
  (e.g., for $h=2$: $T_{\text{susp}}(2) = 23$, $T_{\text{part}}(2) = 27$; $T_{\text{part,cap}} = 35$ steps for $h \ge 3$).
- **Adaptive Auction/CBBA Settling ($T_{\text{settle},i}$):**
  - $|C_i(t)| == 1$: **`0` steps** (immediate commit).
  - $|C_i(t)| > 1$: $T_{\text{settle},i}(t) = \min\!\big(16, \; 2 \cdot \hat{D}_{\text{auc},i}(t) \cdot L_{\max,\text{local}}^{\text{neg}}(t) + 1\big)$, where $L_{\max,\text{local}}^{\text{neg}}$ uses max distance to `CONNECTED`/`DEGRADED` 1-hop peers (e.g., $\le 200\text{ m} \implies L=4 \implies T_{\text{settle}}=9$ steps; $600\text{ m} \implies L=7 \implies T_{\text{settle}}=15$ steps).
- **EDMC Horizon ($T_{\text{edmc}}$):** With $L_{\max,1}^{\text{edmc}} = 6$, $R_{\text{tx}} = 2$, $\Delta_{\text{retx}} = 2$: $T_{\text{edmc}}(\hat{D}_i) = \hat{D}_i \cdot 8$ steps (`8` steps for 1-hop clique, `16` for diameter-2, `32` max for 5-node line).

---

## 7. Final Implementation Sequence (Opt-In Flags, SmartCom & 2A/2B Preserved)

All Stage 2C changes remain gated behind `DECENTRALIZED_COORD_ENABLED=False`, `PARTITION_AWARE_ENABLED=False`, `STATE_SYNC_ENABLED=False` (default `False` in `config.py`).

1. **`2C-1` — Per-AMV Local Mission & Task-Belief State:**
   - *Files:* `config.py`, `simulation.py`, `main.py`
   - *Changes:* Add Stage 2C flags + derived timing helpers + `validate_comms_config()`; introduce immutable `TaskSpec` and per-AMV `TaskKnowledge` (`completions`, `claims_by_amv`, `fenced_up_to_seq`); add `energy <= 0.0` movement guard in `AMV.move_toward_task`.
2. **`2C-2` — Distance-Vector Reachability & 5-State Partition Detector:**
   - *Files:* `simulation.py`, `comms.py` (explicit `size_bits` accounting), `main.py`
   - *Changes:* Extend `generate_telemetry` / `receive_telemetry` with `reach_vector` + `state_digest` (`size_bits=768`); implement loop-free distance-vector update (`path_mask`, immutable `origin_ts`) and 5-state `update_peer_link_states`.
3. **`2C-3` — Remove Global-State Decision Shortcuts:**
   - *Files:* `consensus.py`, `cbba.py`, `symbolic_rules.py`, `simulation.py`, `main.py`
   - *Changes:* Gate `[FAST PATH]`, `Fix 3`, global `local_prices` writes, global `mt`, and `all_amvs`/`all_tasks` reads behind `not DECENTRALIZED_COORD_ENABLED`; feed `compute_benefit`, R3/R5/R6/R7, and `enter_patrol` strictly from `local_task_table` + `neighbor_telemetry`; break circular `from main import SymbolicRuleEngine` in `cbba.py`.
4. **`2C-4` — Asynchronous Coordination Substeps:**
   - **`2C-4a` (Miele Auction):** `consensus.py`, `main.py` — `step_async_auction`, adaptive $T_{\text{settle}}$, `seq` filtering, preemption in `Reaching`.
   - **`2C-4b` (CBBA Baseline):** `cbba.py`, `main.py` — fix Phase 3->2 order, cap bundle, throttled async broadcast (`B3-CBBA` baseline).
   - **`2C-4c` (Component EDMC):** `consensus.py`, `simulation.py`, `main.py` — normalized `{-1, 0, +1}` epoch-tagged flood using $\hat{D}_i$ and $R_{\text{tx}}$.
5. **`2C-5` — Local Deadlock Detection & Bounded Recovery:**
   - *Files:* `simulation.py`, `consensus.py`, `main.py`
   - *Changes:* Per-step availability + $\delta_{\min}=5\text{ m}$/15-step progress + livelock triggers; reachable `DEADLOCK_TIMEOUT`; exponential backoff (`10, 20, 40`); `K_rec=3` blacklist + safe hold.
6. **`2C-6` — Multi-Hop `state_sync` & Semilattice Reconciliation:**
   - *Files:* `simulation.py`, `comms.py`, `consensus.py`, `main.py`
   - *Changes:* Implement `join_task_knowledge`, `derive_effective_ownership`, `sync_id` dedup, bounded-hop relay, `4`-record batching (`<= 768` bits), and 5-slot/link priority scheduler.
7. **`2C-7` — Partition Stress Scenarios, Formal Metrics & Statistical Sweeps:**
   - *Files:* `config.py`, `metrics.py`, `main.py`, new sweep script
   - *Changes:* Add `network_partition`, `multi_partition`, `flapping_partition` stress scenarios; add Stage 2C metrics (incl. conditional convergence & partial agreement); run pilot + powered multi-seed sweeps.

---

## 8. Unit and Integration Test Requirements

| Step | Mandatory Unit Tests | Mandatory Integration Tests | Acceptance Criteria (Conditional Where Applicable) |
|---|---|---|---|
| `2C-1` | Default flags `False`; `validate_comms_config()` bounds; `TaskKnowledge` isolation across AMVs; `energy==0` stops movement. | Existing Stage 2A & 2B tests + SmartCom 25-step parity run. | 100% pass on all existing tests; zero SmartCom behavioral change. |
| `2C-2` | 3-hop & 4-hop distance-vector propagation; cycle rejection via `path_mask`; `origin_ts` expiration on intermediate link drop; 5-state hysteresis under $p=0.65$; reversible `SUSPECTED_FAILED`. | 5-node line partition/merge + `comm_blackout` (`plp=0.90`) simulation without global `CommsMesh.graph` reads. | Near-zero false partition events under $p=0.65$ connected links (within theoretical $\alpha_{\text{fp}} \approx 0.01$ bound); multi-hop peers discovered within $(N-1) L_{\max,1}^{\text{tel}}$ under reliable links. |
| `2C-3` | `compute_benefit` & R5–R7 invariant to mutations on unreachable AMVs; `cbba.py` imports cleanly standalone. | Two disconnected groups complete/fault independently for 50 steps with zero cross-contamination until linked. | Zero cross-partition state leaks detected by state-isolation assertions. |
| `2C-4a/b/c` | `T_settle == 0` when isolated & scales with distance; stale `seq` rejected; CBBA Phase 2->1->3 ordering; EDMC normalized `{-1,0,+1}` invariant to heterogeneous $\hat{m}_{t,i}$. | End-to-end delayed runs (`NEGOTIATION_DELAY_ENABLED=True`, `TX_SERIALIZATION_DELAY_ENABLED=True`) for Auction+EDMC and CBBA. | Both allocators make mission progress under realistic delays; EDMC converges to exact component max whenever Conditions C1–C4 hold. |
| `2C-5` | `1.5 m/step` severe fault does NOT trigger false stall; `0 m/step` blocked AMV triggers stall at `W_prog=15`; `DEADLOCK_TIMEOUT` reachable; `K_rec=3` prevents >3 attempts. | `mass_fault` & `serving_fault_injection` during `network_partition`. | Zero unbounded reallocation loops; `deadlock_timeout_fires > 0` when partitioned/alerts lost. |
| `2C-6` | Associativity/commutativity/idempotence property test over random permutations of `(claim, release, serve, fence, completion)` updates across 8 edge cases. | 5-node staggered reconnection & simultaneous merge under `MAX_MESSAGES_PER_LINK=5` + `COMM_JITTER_MS=250`. | All permutations produce identical `derive_effective_ownership`; under restored stable connectivity ($T_{\text{conv}}$ satisfied), all merged live AMVs reach identical `state_digest`; duplicate completions counted once. |
| `2C-7` | Exact numerator/denominator checks for all Stage 2C metrics; `network_partition` graph cut verification. | Pilot 10-seed run + full powered sweep (`B1–B4`, `A1–A4`). | Accounting & metric identities hold; partial convergence reported accurately when connectivity stays intermittent. |

---

## 9. Experimental Methodology and Baselines

### 9.1 Metrics & Conditional Convergence Reporting
All metrics are computed post-hoc from logged ground truth (`G_true(t)` evaluated from AMV `(x, y, depth)` every step):
- **Partition Detection Latency & False Partition Rate:** Mean/p95 steps $(t_{\text{det}} - t_{\text{split}})$; both *event-level* false partition rate (`PARTITIONED` transitions while `nx.has_path(G_true(t), i, j)`) and *pair-step* false partition ratio.
- **False Failure Suspicion Rate:** `SUSPECTED_FAILED` transitions where `amv_j.energy > 0` divided by total `SUSPECTED_FAILED` transitions.
- **Neighbour Availability:** Fraction of truly connected live pair-timesteps tracked as `CONNECTED`/`DEGRADED`.
- **Disconnected Task Completion Share:** Tasks completed while $|C_{\text{true}}(i,t)| < N_{\text{live}}(t)$.
- **Duplicate Claim Rate vs. Duplicate Physical Execution Rate:** Explicitly separated! Claim rate tracks simultaneous `Reaching`/`Serving` intent overlap (`claimers_t(k) > 1`), whereas physical execution rate tracks redundant completions (`len(completions) > 1`) and wasted `Reaching`/`Serving` timesteps on aborted/duplicate tasks.
- **Conditional Convergence & Partial Agreement:**
  - **Conditional State Convergence Rate:** Measured *strictly* over reconnection windows satisfying $T_{\text{conv}}(C)$ stability after merge (`100%` expected only when stable window + delivery opportunities hold).
  - **Partial State Agreement Ratio:** Mean fraction of `N_TASKS` whose `derive_effective_ownership` matches the merged component majority/reference at window end or simulation end—explicitly reported whenever intermittent links or flapping prevent full convergence.
- **Deadlock & Recovery Metrics:** Deadlock detection latency, recovery success rate, recovery attempts per episode ($\le K_{\text{rec}}$), reallocation frequency per 100 steps.
- **Overhead & Mission KPIs:** Stage 2C control bits (`telemetry` ext + `state_sync` + `edmc` + `deadlock_alert`) / total bits; `task_completion_rate`; unbiased mean completion time (uncompleted tasks censored at `SIMULATION_TIMESTEPS`).

### 9.2 Scenarios, Baselines, Ablations & Power-Driven Sample Size
- **10 Scenarios (`E1–E10`):** Nominal (`E1`), `comm_blackout` (`E2`), constant high loss `plp=0.65` (`E3`), 2-group `network_partition` (`E4`), 3-group staggered `multi_partition` (`E5`), `amv_loss` in partition (`E6`), `mass_fault`+partition (`E7`), `COMM_JITTER_MS=250` + `1200 bps` (`E8`), forced split-brain conflict (`E9`), and 30-step flapping partition (`E10`).
- **Baselines (`B1–B4`) & Ablations (`A1–A4`):**
  - `B1`: Legacy SmartCom (`LEGACY_COMMS_MODE=True`).
  - `B2`: Centralized/Oracle Upper Bound (Stage 2B comms + `[FAST PATH]`, `Fix 3`, global `mt`).
  - `B3-Auction` & `B3-CBBA`: Naive Decentralized (Stage 2B comms, no partition detection, no `state_sync` reconciliation).
  - `B4`: Proposed Stage 2C (Async Miele Auction + Component EDMC + Partition Detection + Bounded Recovery + `state_sync`).
  - `A1–A4`: Ablations removing hysteresis (`A1`), `K_rec`/backoff (`A2`), `state_sync` (`A3`), and adaptive `T_settle` (`A4`).
- **Statistical Power Protocol:** An initial estimate of $N = 30$ matched seeds corresponds to $\approx 80\%$ power for a paired standardized shift $d_z = 0.65$ under Holm-Bonferroni $\alpha' = 0.0125$; however, **the final seed count $N$ will be verified after a 10-seed pilot** by computing empirical paired-difference variance $\hat{\sigma}_{\Delta}$ on primary endpoints (`task_completion_rate`, `duplicate_physical_execution_rate`, `partial_agreement_ratio`) and running a formal Wilcoxon power check. Report mean $\pm$ SD, median [IQR], 95% BCa CIs, Holm-Bonferroni $p$-values, and Cliff's $\delta$ / $\hat{A}_{12}$.

---

## 10. Remaining Risks

1. **`MAX_MESSAGES_PER_LINK = 5` Contention During Multi-Hop Floods:** Under `TELEMETRY_INTERVAL_STEPS=1`, `edmc` ($R_{\text{tx}}=2$), `auction`, and `state_sync` simultaneously, 5 messages/link/step can still throttle `state_sync` convergence speed. Mitigation: priority-slot scheduler + `TELEMETRY_INTERVAL_STEPS` sensitivity test in `2C-7`.
2. **DVL Drift vs. Kinematic Stall Threshold:** Under `sensor_failure` (`8x` DVL drift multiplier), `estimated_position` can rotate unpredictably (`simulation.py:215`), potentially reducing $\Delta d_{\text{est}}$ even while moving. Needs verification in `2C-5` unit/integration tests.
3. **Intermittent Flapping Under Short Partitions:** If partition duration $< T_{\text{part}}(1) = 19$ steps, AMVs stay in `SUSPECTED_UNREACHABLE` and do not trigger `state_sync` on reconnect—except `state_digest` mismatch in `telemetry` still catches divergent tasks passively!

---

## Decision Report: Implementation Readiness

**Verdict: READY FOR INCREMENTAL IMPLEMENTATION (`2C-1`), with zero unresolved architectural blockers.**

Every major technical defect from earlier passes has been resolved:
1. Multi-hop component discovery now uses loop-free bounded **Distance-Vector Reachability** (`path_mask` + immutable `origin_ts`), resolving the 2-hop blindness flaw.
2. Task reconciliation now uses a **provably associative, commutative, idempotent semilattice** (G-Set `completions` + single-writer `claims_by_amv[a]` + max-int `fenced_up_to_seq[a]`), eliminating the order-dependence bug found in single-slot registers.
3. Asynchronous EDMC uses **normalized `{-1, 0, +1}` proposals**, local eccentricity diameter $\hat{D}_i$, explicit delivery-opportunity qualification, and multi-transmission horizon $T_{\text{edmc}}$.
4. All communication timeouts ($L_{\max,1} \in \{6,7,8,9\}$, $T_{\text{deg}}=13$, $T_{\text{susp}}=15$, $T_{\text{part}}=19$, $T_{\text{settle}}$) are recalculated from actual serialized frame sizes (`256–768 bits` at `2400 bps`) and explicitly marked as strict 1-hop bounds vs. stochastic operating estimates.
5. Research scope cleanly focuses the primary contribution on **Partition-Aware Miele Auction + EDMC + Recovery + `state_sync`**, while keeping CBBA as a fair delay-aware decentralized baseline (`B3-CBBA`).

**Remaining Non-Blocking Confirmations Before Starting `2C-1`:**
- Confirm whether `comms.rebuild_graph()` in `main.py` should use `GRAPH_REBUILD_INTERVAL` (or `1` step) when `PARTITION_AWARE_ENABLED=True`.
- Confirm moving ahead with Step `2C-1` (`config.py`, `simulation.py`, `main.py` behind opt-in `False` defaults).
