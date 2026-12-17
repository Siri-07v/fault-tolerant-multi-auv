# STAGE 2C DESIGN REVIEW: Partition-Aware Decentralized Coordination and Recovery

> **Review Scope & Preservation Status:** Audit and architectural design only on branch `TAAS` (commit `684d406` baseline). No source code, Stage 2A ML artifacts, Stage 2B communication code, SmartCom `main` branch, or `config.py` defaults modified.  
> **Note on `JOURNAL_PLAN.md`:** A search across the workspace found no file named `JOURNAL_PLAN.md` (existing progress documents in `TAAS_PROGRESS/` are `STAGE_1_REPOSITORY_ASSESSMENT.md`, `STAGE_2A_ML_CORRECTION.md`, `STAGE_2A_FINAL_VERIFICATION.md`, and `STAGE_2C_AUDIT_REPORT.md`). All verification below therefore uses the actual repository source code and `STAGE_2C_AUDIT_REPORT.md` as ground truth.

---

## A. Summary of the Original Audit Findings

Cross-checking [STAGE_2C_AUDIT_REPORT.md](./STAGE_2C_AUDIT_REPORT.md) against the live codebase confirms all major architectural findings and reveals several deeper mathematical/timing defects that must be resolved before implementation:

### A.1 Verified Existing Functionality vs. Gaps
1. **Stage 2B Transport & Telemetry (Existing):** [comms.py](../comms.py) implements `MessageEnvelope`, depth-aware range (`400–600 m` via [physics.py](../physics.py#L113-L119)), normalized logistic packet loss (`PLP_NORMALIZED_ENABLED`), physical propagation + serialization (`2400 bps`) + processing (`10 ms`) + deterministic jitter delays (`TIMESTEP_DURATION_MS=100`), HMAC-SHA256 verification, TTL expiration (`MESSAGE_TTL_ENABLED`), typed non-destructive inboxes (`TYPED_INBOX_ENABLED`), and per-link bandwidth cap (`MAX_MESSAGES_PER_LINK=5`). [simulation.py](../simulation.py#L646-L814) implements `generate_telemetry`, `receive_telemetry`, and `neighbor_telemetry` staleness tracking (`TELEMETRY_STALENESS_WINDOW=10`). **All Stage 2B extensions are opt-in (`False` by default)**, and `neighbor_telemetry` is currently observational only.
2. **Global-State Decision Shortcuts (Verified in Code):**
   - `compute_benefit` ([consensus.py](../consensus.py#L32-L60)) and `compute_cbba_benefit` ([cbba.py](../cbba.py#L54-L78)) read live global `all_tasks` (`status`, `waiting_time`) and global `amvs` (`a.tasks_done`).
   - `MieleConsensus.run_auction_round` ([consensus.py](../consensus.py#L126-L384)) reads global `completed` tasks, clears `local_prices`/`local_assignments` for all AMVs, writes `1e9` locks into every AMV's `local_prices` for `Serving` vehicles, uses a global `consensus_converged` price-equality oracle, and when `consensus_converged=False` assigns tasks anyway without conflict resolution ([consensus.py](../consensus.py#L364-L370)).
   - `MieleConsensus.run_edmc` ([consensus.py](../consensus.py#L413-L487)) reads global `self.mt`, checks `[a for a in amvs if a.energy > 0]`, requires global `all_equal`, and centrally propagates `has_alert`.
   - `CBBAAllocator.run_cbba_round` ([cbba.py](../cbba.py#L109-L444)) globally clears completed tasks, calls `deliver_messages` *before* `send_message` in each iteration, has a circular `from main import SymbolicRuleEngine` import (`L318`), checks global `z[i]` convergence, and mutates shared `Task` objects centrally.
   - [main.py](../main.py) contains `[FAST PATH]` lost-AMV global price clearing (`L653-L674`), `[IMMEDIATE RESET]` clearing `FSM_DEADLOCK` on the same `t % 10 == 0` step (`L683-L695`, rendering `DEADLOCK_TIMEOUT=30` at `L408-L422` unreachable), centralized `Fix 3` nearest-task dispatching (`L875-L906`), global `consensus.mt` maintenance (`L393, L820-L826`), and centralized `TrustScoreTracker` (`L990-L993`).
   - `SymbolicRuleEngine` ([symbolic_rules.py](../symbolic_rules.py#L170-L286)) reads global `all_amvs` in R5 (`check_collision_radius`), R6 (`check_priority_override`), and R7 (`run_fleet_audit`, bypassing `declared_fault_state`).
   - `AMV.enter_patrol` / `_move_patrol` ([simulation.py](../simulation.py#L159-L175, L488-L508)) reads live `t.status == 'unassigned'` on global `tasks`, and `AMV.move_toward_task` (`L417-L475`) lacks an `energy <= 0.0` stop guard.
3. **Additional Deficiencies Uncovered During Deep Review:**
   - **Arbitrary thresholds in initial report:** `6-8` / `18-20` steps for partition detection and `T_settle = 6-8` were not derived from Stage 2B's 2400 bps serialization + propagation equations (`L_max_1 = 7` steps at 600 m, making 2-hop RTT `28` steps and `TELEMETRY_TTL_STEPS=10` insufficient for raw 2-hop telemetry relay).
   - **EDMC mathematical flaw in initial proposal:** Replacing global `mt` with heterogeneous local `m_hat` in `max(m_p_j) == m_hat - 1` breaks scalar max-consensus when two connected AMVs hold different `m_hat` values!
   - **Non-monotonic task state flaw in initial proposal:** `completed > serving > claimed > unassigned` cannot represent task releases (`claimed -> unassigned`) or lease expirations, requiring an epoch-versioned register paired with a monotone completion set.
   - **Graph rebuild cadence:** [main.py](../main.py#L561, L637) rebuilds `comms.graph` every `FAULT_UPDATE_INTERVAL=10` steps (ignoring `config.GRAPH_REBUILD_INTERVAL=10`, which is currently unreferenced outside `config.py`).

---

## B. Revised Partition-Detection State Model (Concern A)

### B.1 Analytical Derivation of Thresholds from Stage 2B Communication Physics
From [config.py](../config.py), [physics.py](../physics.py), and [comms.py](../comms.py):
- **Acoustic range:** $R(z) \in [400, 600]\text{ m}$ (`ACOUSTIC_RANGE_DEEP=400`, `ACOUSTIC_RANGE_SURFACE=600`).
- **Sound speed:** Mackenzie (1981) yields $c(\bar{z}) \in [1467, 1541]\text{ m/s}$ across $T \in [4, 28]^\circ\text{C}$, $z \in [10, 150]\text{ m}$ (fallback `SOUND_SPEED=1500`).
- **One-way 1-hop latency ceiling $L_{\max,1}$ (in timesteps of $Q = \texttt{TIMESTEP\_DURATION\_MS} = 100\text{ ms}$):**
  $$\tau_{\max,1}(b) = \frac{R_{\max}}{c_{\min}}\cdot 1000 + \mathbf{1}_{\text{ser}}\left(\frac{b}{R_{\text{bps}}}\cdot 1000 + \tau_{\text{proc}}\right) + J_{\max}$$
  $$L_{\max,1}(b) = \left\lceil \frac{\tau_{\max,1}(b)}{Q} \right\rceil$$
  For $R_{\max}=600\text{ m}$, $c_{\min}=1467\text{ m/s}$ ($\tau_{\text{prop}}\le 409\text{ ms}$), `ACOUSTIC_BITRATE_BPS=2400`, `COMM_PROCESSING_DELAY_MS=10`, `COMM_JITTER_MS=0`:
  - With `TX_SERIALIZATION_DELAY_ENABLED=True` and $b = 512\text{ bits}$ ($\tau_{\text{ser}} = 213.33\text{ ms}$): $L_{\max,1} = \lceil 632.33 / 100 \rceil = \mathbf{7}$ **steps** (min 1-hop delay at $d \to 0^+$ is $L_{\min,1} = 3$ steps).
  - With `TX_SERIALIZATION_DELAY_ENABLED=False`: $L_{\max,1} = \lceil 409 / 100 \rceil = \mathbf{5}$ **steps** ($L_{\min,1} = 1$ step).
- **Why 2-hop raw telemetry fails Stage 2B's `TELEMETRY_TTL_STEPS=10`:** A 2-hop relayed packet takes up to $2 \times 7 = 14 > 10$ steps and would be dropped as `expired` (`comms.py:865-872`) or rejected as `stale` (`simulation.py:749-750`). **Design rule:** Multi-hop reachability must be inferred from **1-hop neighbor reachability vectors** embedded inside 1-hop telemetry (whose packet age $\le L_{\max,1} \le 7 \le \texttt{TELEMETRY\_TTL\_STEPS}$), never by forwarding raw telemetry packets across multiple hops.
- **Packet-loss consecutive-drop bound:** Under `PLP_NORMALIZED_ENABLED=True` ($u_0=0.70, s=0.10$), at $d = 0.70 R$ crossing the thermocline (`+0.15`), $p_{\text{loss}} = 0.65$. For heartbeat interval $\Delta_{\text{hb}} = \texttt{TELEMETRY\_INTERVAL\_STEPS}$ and target single-link false-partition probability $\alpha_{\text{fp}}$ at reference loss $p_{\text{ref}}$:
  $$k_{\text{miss}}(\alpha_{\text{fp}}, p_{\text{ref}}) = \left\lceil \frac{\ln \alpha_{\text{fp}}}{\ln p_{\text{ref}}} \right\rceil$$
  For $p_{\text{ref}} = 0.65$:
  - $\alpha = 0.15 \implies k_{\text{deg}} = \lceil \ln(0.15)/\ln(0.65) \rceil = 5$ misses (early degradation warning).
  - $\alpha = 0.05 \implies k_{\text{susp}} = \lceil \ln(0.05)/\ln(0.65) \rceil = 7$ misses (suspicion hysteresis buffer).
  - $\alpha = 0.01 \implies k_{\text{part}} = \lceil \ln(0.01)/\ln(0.65) \rceil = 11$ misses (partition declaration).
- **Message-age clock (`age_msg`) vs. receive-silence (`receive_age`):** Using `silence_steps = t - last_valid_msg_ts` (where `last_valid_msg_ts` is the sender's `msg_timestamp` of the freshest valid packet accepted from peer $j$, *any* valid control or telemetry packet, not just telemetry!) automatically absorbs in-flight latency up to $L_{\max,1}$:
  $$T_{\text{deg}} = L_{\max,1} + k_{\text{deg}}\Delta_{\text{hb}}, \quad T_{\text{susp}} = L_{\max,1} + k_{\text{susp}}\Delta_{\text{hb}}, \quad T_{\text{part}} = L_{\max,1} + k_{\text{part}}\Delta_{\text{hb}}$$
  With $\Delta_{\text{hb}}=1, L_{\max,1}=7$: $T_{\text{deg}} = 12$, $T_{\text{susp}} = 14$, $T_{\text{part}} = 18$ steps (and scales automatically if $\Delta_{\text{hb}}$, bitrate, or `COMM_JITTER_MS` changes!). Note that `TELEMETRY_STALENESS_WINDOW` (`10`) remains unchanged for telemetry field freshness (`get_neighbor_telemetry`), while link-state hysteresis uses the derived $T_{\text{susp}}$ and $T_{\text{part}}$.

### B.2 Five-State Per-Peer Link & Failure Suspicion Model (Local Only)
Each AMV $i$ maintains `peer_link_state[j]` for every peer $j \in \text{known\_fleet} \setminus \{i\}$ using **only** locally received envelopes and `known_1hop_neighbors` advertised in neighbors' telemetry:

| State | Observations Used | Entry Condition | Exit Condition | Timers / Hysteresis |
|---|---|---|---|---|
| **`CONNECTED`** | Direct packets (`telemetry` or control) + EWMA PDR $\hat{r}_{ij}$ | Initial state at `t=0` (or upon receiving $\ge m_{\text{recover}}=2$ valid direct packets within $W_{\text{rec}}$ after `DEGRADED`, or $1$ fresh direct packet from `PARTITIONED`/`SUSPECTED_FAILED` if $\hat{r}_{ij} \ge \theta_{\text{deg}}$; otherwise enters `DEGRADED`). | Enter `DEGRADED` if `silence_steps > T_deg` OR $\hat{r}_{ij} < \theta_{\text{deg}}$ (`0.50`) OR only **indirect** reachability exists (`indirect_fresh == True` within $T_{\text{ind}} = 2 L_{\max,1} + 2\Delta_{\text{hb}}$). | $\hat{r}_{ij} \leftarrow (1-\gamma)\hat{r}_{ij} + \gamma \cdot \mathbf{1}_{\text{rx}}$ ($\gamma = 0.2$). Prevents single-packet jitter from flapping state. |
| **`DEGRADED`** | Direct `silence_steps`, $\hat{r}_{ij}$, indirect 1-hop reports | Direct link lossy ($\hat{r}_{ij} < 0.50$) or `T_deg < silence_steps <= T_susp`, OR peer is reachable only via a `CONNECTED`/`DEGRADED` relay (`indirect_fresh`). | To `CONNECTED`: $m_{\text{recover}}=2$ consecutive/recent direct packets with $\hat{r}_{ij} \ge 0.55$. To `SUSPECTED_UNREACHABLE`: `silence_steps > T_susp` AND `not indirect_fresh`. | Hysteresis gap $\theta_{\text{rec}} = 0.55 > \theta_{\text{deg}} = 0.50$ prevents chattering near $0.70 R$. |
| **`SUSPECTED_UNREACHABLE`** | `silence_steps`, `indirect_fresh` | `silence_steps > T_susp` AND `not indirect_fresh`. | To `CONNECTED`/`DEGRADED`: any valid direct packet or fresh indirect sighting. To `PARTITIONED`: `suspicion_ticks >= T_part - T_susp` (i.e., `silence_steps > T_part` with zero direct/indirect evidence). | **Buffer state:** AMV does *not* declare a partition or expire peer task leases yet; blocks false partitions caused by bursty $p_{\text{loss}}=0.65$ or queue congestion. |
| **`PARTITIONED`** | `silence_steps`, `indirect_fresh`, last-known kinematics | `silence_steps > T_part` AND `not indirect_fresh`. | To `DEGRADED`/`CONNECTED`: **1** valid direct packet or fresh indirect report (triggers immediate `state_sync` reconciliation). To `SUSPECTED_FAILED`: meets failure-evidence rule below. | Perceived component $C_i(t)$ excludes `PARTITIONED` peers. Task leases of `PARTITIONED` peers may expire after `lease_ttl` (Section C). |
| **`SUSPECTED_FAILED`** | Last-known `energy`, `fault_state`, `dying_gasp`, proximity probe | `PARTITIONED` for $\ge T_{\text{fail}} = T_{\text{part}} + T_{\text{grace}}$ **AND** at least one corroborating clue: (a) `dying_gasp` received; (b) projected remaining energy $\hat{E}_j(t) = E_{j,\text{last}} - \dot{E}_{\min}(t - t_{\text{last}}) \le 0$ (or $E_{j,\text{last}} \le \texttt{ENERGY\_REALLOC\_THRESHOLD}$ with severe fault); or (c) $i$ moved within $0.5 R_{\text{deep}} = 200\text{ m}$ of $j$'s last-known/extrapolated position and got zero reply for $L_{\max,1} + 3\Delta_{\text{hb}}$ steps. | **Reversible!** Any valid packet from $j$ (or fresh indirect sighting) transitions $j \to$ `DEGRADED`/`CONNECTED` and triggers `state_sync`. | Never uses global `a.energy <= 0`. Distinguishes healthy distant partition from likely battery depletion without false-failing reachable-but-silent nodes. |

### B.3 State-Transition Diagram
```mermaid
stateDiagram-v2
    [*] --> CONNECTED : t=0 init
    CONNECTED --> DEGRADED : "silence > T_deg OR ewma_pdr < 0.50 OR indirect_only"
    DEGRADED --> CONNECTED : "direct rx >= 2 AND ewma_pdr >= 0.55"
    DEGRADED --> SUSPECTED_UNREACHABLE : "silence > T_susp AND not indirect_fresh"
    SUSPECTED_UNREACHABLE --> DEGRADED : "direct rx OR indirect_fresh"
    SUSPECTED_UNREACHABLE --> PARTITIONED : "silence > T_part AND not indirect_fresh"
    PARTITIONED --> DEGRADED : "direct rx OR indirect_fresh (trigger state_sync)"
    PARTITIONED --> SUSPECTED_FAILED : "silence >= T_fail AND failure_clue"
    SUSPECTED_FAILED --> DEGRADED : "direct rx OR indirect_fresh (trigger state_sync)"
```

### B.4 Pseudocode (Per-AMV Partition Detector — Zero Global Oracle)
```python
def update_peer_link_states(amv, current_t, comms_params):
    L_max1 = derive_max_1hop_delay(comms_params)          # e.g. 7 steps w/ ser, 5 w/o
    dt_hb  = comms_params.telemetry_interval              # e.g. 1 step
    T_deg  = L_max1 + k_deg * dt_hb
    T_susp = L_max1 + k_susp * dt_hb
    T_part = L_max1 + k_part * dt_hb
    T_ind  = 2 * L_max1 + 2 * dt_hb
    T_fail = T_part + T_grace

    newly_reconnected = []
    for j in amv.known_fleet_ids:
        if j == amv.amv_id:
            continue
        rec = amv.peer_link[j]
        silence = current_t - rec.last_valid_msg_ts       # -inf -> current_t if never heard
        direct_fresh = (silence <= T_susp)

        # Indirect reachability: any CONNECTED/DEGRADED 1-hop neighbor reports j recently
        indirect_fresh = any(
            (current_t - n_rec.last_valid_msg_ts <= T_deg)
            and (j in n_rec.reported_1hop_alive)
            and (current_t - n_rec.reported_1hop_alive[j] <= T_ind)
            for nid, n_rec in amv.peer_link.items()
            if nid != j and n_rec.state in ("CONNECTED", "DEGRADED")
        )

        # Update EWMA PDR once per heartbeat interval
        if current_t % dt_hb == 0:
            got_recent = 1.0 if (current_t - rec.last_rx_step) <= L_max1 else 0.0
            rec.ewma_pdr = 0.8 * rec.ewma_pdr + 0.2 * got_recent

        prev_state = rec.state
        if (current_t - rec.last_rx_step) == 0:  # received packet this step
            rec.recovery_hits += 1
            if prev_state in ("PARTITIONED", "SUSPECTED_FAILED"):
                rec.state = "CONNECTED" if rec.ewma_pdr >= 0.55 else "DEGRADED"
                newly_reconnected.append(j)
            elif prev_state == "DEGRADED" and rec.recovery_hits >= 2 and rec.ewma_pdr >= 0.55:
                rec.state = "CONNECTED"
            elif prev_state == "SUSPECTED_UNREACHABLE":
                rec.state = "CONNECTED" if rec.ewma_pdr >= 0.55 else "DEGRADED"
        else:
            if silence <= T_deg and rec.ewma_pdr >= 0.50:
                pass  # stay CONNECTED
            elif silence <= T_susp or indirect_fresh:
                if rec.state == "CONNECTED":
                    rec.state = "DEGRADED"
                    rec.recovery_hits = 0
                elif rec.state in ("PARTITIONED", "SUSPECTED_FAILED") and indirect_fresh:
                    rec.state = "DEGRADED"
                    newly_reconnected.append(j)
            elif silence <= T_part:
                rec.state = "SUSPECTED_UNREACHABLE"
                rec.recovery_hits = 0
            else:
                if prev_state != "SUSPECTED_FAILED":
                    rec.state = "PARTITIONED"
                if silence >= T_fail and has_failure_clue(amv, rec, current_t, L_max1, dt_hb):
                    rec.state = "SUSPECTED_FAILED"

    amv.local_component = {amv.amv_id} | {
        j for j, r in amv.peer_link.items() if r.state in ("CONNECTED", "DEGRADED")
    }
    return newly_reconnected
```

---

## C. Task Ownership and Reconciliation Model (Concern B)

### C.1 Why `completed > serving > claimed > unassigned` Alone Is Insufficient
1. **Non-monotonic releases:** When a vehicle faults, pauses, or loses an auction after claiming (`claimed -> unassigned` or `serving -> unassigned`), a pure status-order lattice ignores the release and lets stale `claimed` records from a third party overwrite `"unassigned"`.
2. **Expired leases:** If AMV $A$ claims `T1`, partitions, and dies, `T1` remains stuck in `"claimed"` unless lease expiration can override a stale claim.
3. **Stale `serving`:** If AMV $A$ starts `serving` `T1`, gets `amv_loss` or severe fault before dwell finishes, a stale `"serving"` record must be demotable via causal release or `SUSPECTED_FAILED` lease expiry.

### C.2 CRDT Evaluation & Hybrid Model Choice
- **Completion Records (`completed`):** An exact **Monotone Grow-Only Map (G-Map)** (`task_id -> CompletionRecord`) forms a valid join-semilattice under deterministic tie-break `min_by(completed_at, completed_by, completion_event_id)` plus set-union of `witness_completers`. It is associative, commutative, and idempotent.
- **Active Ownership (`unassigned`, `claimed`, `serving`):** **Not** a pure CRDT because ownership releases/expirations are non-monotonic. Instead, use a **Hybrid Completion G-Map + Causal Epoch-Versioned Lease Register** per task `tid`:
  - `exec_status`: `"unassigned" | "claimed" | "serving" | "completed"`
  - `owner_id`: `Optional[int]`
  - `ownership_epoch`: `(epoch_counter: int, author_id: int)` — incremented strictly by the authoring AMV on claim, release, or lease-reclaim.
  - `lease_created_at: int`, `lease_expires_at: int` (discrete simulation timestep; note reliance on shared integer step clock `t` is documented in Section K).
  - `bid_value: float`, `serving_started_at: Optional[int]`, `remaining_dwell_est: int`
  - `completion_event_id: Optional[str]` (e.g., `f"comp-{tid}-{amv_id}-{t}"`), `completed_by: Optional[int]`, `completed_at: Optional[int]`, `completion_quality: Optional[str]`, `duplicate_completers: set[tuple[int, int, str]]`
  - `last_update_ts: int`, `update_seq: int`

### C.3 Handling All 8 Reconciliation Edge Cases
1. **Two AUVs claim same task during partition:** Both enter `Reaching` with independent `claimed` records. Upon reconnection, both run identical `merge_task_record`: higher `(bid_value, -lease_created_at, -owner_id)` wins deterministically; the loser immediately aborts `assigned_task` -> `FSM_ASSIGNMENT` (zero extra round-trips needed).
2. **One AUV completes task while disconnected:** Sets `exec_status="completed"` with `completion_event_id`. Monotone completion dominates all non-completed states on merge; any disconnected peer still `Reaching`/`Serving` aborts immediately.
3. **AUV holds an expired claim:** `lease_ttl` is set strictly above worst-case travel/auction horizon or refreshed via heartbeat while `CONNECTED`. If `owner_id` is `PARTITIONED`/`SUSPECTED_FAILED` in the local component AND `t > lease_expires_at` (for `claimed`, or `SUSPECTED_FAILED` for `serving`), the component reclaims the task (`exec_status="unassigned"`, `ownership_epoch = (max_epoch + 1, self.amv_id)`). If the old owner reconnects later with its expired `claimed` record, the newer epoch / active higher-bid claim wins.
4. **Stale AUV reconnecting with outdated assignment:** `state_sync` delivers `completed` or higher-epoch `claimed`/`serving`; the stale AUV sees itself lose in `merge_task_record` and transitions `Reaching/Serving -> Assignment`.
5. **Conflicting `serving` states:** Deterministic total order: `(earlier serving_started_at, smaller remaining_dwell_est, lower owner_id)`. Loser aborts `Serving` without completing the task.
6. **Duplicate completion messages:** `seen_completion_events` + `exec_status == "completed"` check makes ingestion **strictly idempotent**—metrics count distinct completed `task_id`s once, while `duplicate_completers` logs any redundant physical completions separately.
7. **Delayed auction / outbid messages:** Envelopes carry `(sender_id, created_at, sender_seq, task_epoch)`. Expired envelopes drop in `CommsMesh` (`MESSAGE_TTL_ENABLED=True`), and receiver rejects messages with `sender_seq <= last_seen_seq[sender_id]` or `task_epoch < local.ownership_epoch` (when same owner).
8. **Task physically completed by two AUVs before reconnection:** Reconciliation **cannot undo physical travel or dwell already spent**, and does not pretend to; instead, it merges both proofs under `duplicate_completers`, keeps mission completion count at `1` for that `task_id`, aborts any 3rd AUV still heading there, and prevents further wasted work.

### C.4 Task-State Merge Pseudocode
```python
def merge_task_record(amv, tid, local, incoming, current_t):
    # 1. Monotone Completion G-Map always dominates non-completed states
    if local.exec_status == "completed" or incoming.exec_status == "completed":
        candidates = [r for r in (local, incoming) if r.exec_status == "completed"]
        winner = min(candidates, key=lambda r: (r.completed_at, r.completed_by, r.completion_event_id))
        merged = copy_record(winner)
        merged.duplicate_completers = local.duplicate_completers | incoming.duplicate_completers
        for r in candidates:
            merged.duplicate_completers.add((r.completed_by, r.completed_at, r.completion_event_id))
        if amv.assigned_task_id == tid and amv.fsm_state in (FSM_REACHING, FSM_SERVING):
            if local.exec_status != "completed":
                amv.abort_assigned_task(reason="reconciled_already_completed", timestep=current_t)
        return merged

    # 2. Same-author causal lineage: newer (ownership_epoch, update_seq, last_update_ts) wins
    if local.owner_id == incoming.owner_id and local.owner_id is not None:
        return incoming if (incoming.ownership_epoch, incoming.update_seq, incoming.last_update_ts) > \
                           (local.ownership_epoch, local.update_seq, local.last_update_ts) else local

    # 3. Causal release from previous owner (e.g., incoming is unassigned with higher epoch from local.owner_id)
    if incoming.exec_status == "unassigned" and local.owner_id is not None:
        if incoming.released_by == local.owner_id and incoming.ownership_epoch > local.ownership_epoch:
            if amv.assigned_task_id == tid and local.owner_id == amv.amv_id:
                amv.abort_assigned_task(reason="reconciled_epoch_superseded", timestep=current_t)
            return incoming
    if local.exec_status == "unassigned" and incoming.owner_id is not None:
        if local.released_by == incoming.owner_id and local.ownership_epoch > incoming.ownership_epoch:
            return local

    # 4. If one is unassigned (and not a newer causal release), active claim/serving wins (unless expired)
    if local.exec_status == "unassigned":
        return incoming
    if incoming.exec_status == "unassigned":
        return local

    # 5. Both non-completed, different owners: Serving > Claimed
    if local.exec_status == "serving" and incoming.exec_status != "serving":
        return local
    if incoming.exec_status == "serving" and local.exec_status != "serving":
        if amv.assigned_task_id == tid:
            amv.abort_assigned_task(reason="reconciled_peer_serving", timestep=current_t)
        return incoming

    # 6. Both Serving: deterministic total order
    if local.exec_status == "serving" and incoming.exec_status == "serving":
        l_key = (local.serving_started_at, local.remaining_dwell_est, local.owner_id)
        i_key = (incoming.serving_started_at, incoming.remaining_dwell_est, incoming.owner_id)
        winner = local if l_key <= i_key else incoming
    else:
        # 7. Both Claimed: higher bid, earlier claim, lower owner_id
        l_key = (-local.bid_value, local.lease_created_at, local.owner_id)
        i_key = (-incoming.bid_value, incoming.lease_created_at, incoming.owner_id)
        winner = local if l_key <= i_key else incoming

    if amv.assigned_task_id == tid and winner.owner_id != amv.amv_id:
        amv.abort_assigned_task(reason=f"reconciled_lost_to_AMV{winner.owner_id}", timestep=current_t)
    return winner
```

---

## D. Mathematically Justified Asynchronous EDMC Design (Concern C)

### D.1 Analysis of Existing EDMC Formulation
In the existing implementation ([simulation.py](../simulation.py#L618-L628), [consensus.py](../consensus.py#L93, L413-L487)):
- **Global concurrency cap:** $m_t \in \{0, \dots, \min(n, m)\}$ is the maximum number of simultaneously servable tasks.
- **Proposal rule:** $m_{p,i} = m_t$ if $\text{fsm}_i = \texttt{Reaching}$; $m_{p,i} = m_t - 1$ if $\text{fsm}_i = \texttt{Deadlock}$; $-1$ otherwise.
- **Max-consensus update:** Over $l = 1 \dots n$ iterations, $m_{b,i}^{(l)} = \max_{j \in \mathcal{N}_i \cup \{i\}} m_{b,j}^{(l-1)}$ with $m_{b,i}^{(0)} = m_{p,i}$.
- **Existing deadlock predicate (`consensus.py:477-481`):** `all_equal` across `active_amvs` (`energy > 0`) AND $m_{b,i}^{(n)} = m_t - 1$ with $m_t > 0$.
- **Why global `all_equal` fails under partitions:** In a partitioned graph $G = C_1 \sqcup C_2$, no message crosses between $C_1$ and $C_2$. Even if $C_1$ is completely deadlocked, `all_equal` across $C_1 \cup C_2$ fails if $C_2$ has a `Reaching` AMV or a different max value, or if an isolated node has no edges.
- **Why the initial report's `m_hat - 1` fails mathematically:** Suppose $i, j \in C_1$ hold **different** local estimates $\hat{m}_{t,i} = 3$ and $\hat{m}_{t,j} = 2$ (e.g. before state views sync). If $j$ is **healthy and actively `Reaching`**, $j$ proposes $m_{p,j} = \hat{m}_{t,j} = 2$. Meanwhile $2 = \hat{m}_{t,i} - 1$! Thus AMV $i$ observes $\max(m_{p,i}, m_{p,j}) = 2 = \hat{m}_{t,i} - 1$ and **falsely concludes component deadlock** even though $j$ is actively `Reaching`! Comparing raw integer proposals against heterogeneous local $\hat{m}_{t,i}$ is **mathematically unsound**.

### D.2 Mathematically Correct Component-Local Asynchronous EDMC
Notice that in Miele et al.'s formulation, for any fixed common reference $m_t > 0$, the values $\{-1, m_t - 1, m_t\}$ are **order-isomorphic** to the canonical discrete lattice:
$$p_i \in \{-1, \; 0, \; +1\} \quad \text{where } p_i = \begin{cases} +1 & \text{if } \text{fsm}_i = \texttt{Reaching} \\ 0 & \text{if } \text{fsm}_i = \texttt{Deadlock} \\ -1 & \text{otherwise} \end{cases}$$
Mapping proposals to $p_i \in \{-1, 0, +1\}$ **eliminates scalar aliasing completely** regardless of local $\hat{m}_{t,i}$ differences!

- **Local capacity maintenance:** Each AMV $i$ estimates component concurrency cap $\hat{m}_{t,i}(t) = \min(|C_i^{\text{healthy}}(t)|, \hat{m}_i^{\text{rem}}(t))$ from `local_component` and `local_task_table`, clamped on deadlock decrement ($\text{mt\_cap}_i \leftarrow \max(0, \text{mt\_cap}_i - 1)$) until task completion or component merge resets the cap.
- **Asynchronous Monotonic Flood Max-Consensus over Component $C_i(t)$:**
  - Triggered locally whenever an AMV in $C_i$ is in `FSM_DEADLOCK` (or at `FAULT_UPDATE_INTERVAL` when any local `Deadlock` exists), tagged with `(edmc_epoch, component_sig)`:
    - Let $K_{\text{edmc}} = \max(1, |C_i(t)| - 1)$ be the upper bound on component diameter.
    - Because $\max$ is associative, commutative, and idempotent, an AMV does **not** need lockstep barriers between rounds: whenever $M_i$ increases for `edmc_epoch`, AMV $i$ immediately forwards the new maximum to its 1-hop neighbors (`hops_sent < K_edmc`), and evaluates convergence after waiting $T_{\text{edmc}} = K_{\text{edmc}} \cdot L_{\max,1}$ steps from epoch start.
  - **Component-local convergence theorem:** If $C_i$ remains connected for $T_{\text{edmc}}$ steps and at least one path of length $\le K_{\text{edmc}}$ delivers messages without dropping every attempt, then by monotonicity and idempotence of $\max$:
    $$M_i(t_0 + T_{\text{edmc}}) = \max_{j \in C_i} p_j$$
    - **Component-wide deadlock confirmed iff:** $M_i^* == 0$ (no reachable peer is `Reaching`, and $\ge 1$ is in `Deadlock`) AND $\hat{m}_{t,i} > 0$.
    - **Split / Merge / Delay / OOO behavior:**
      - *Component split:* Removing an edge can only drop a `Reaching` ($+1$) peer, resolved on the next `edmc_epoch` (new `component_sig` resets $M_i \leftarrow p_i$).
      - *Component merge:* New peer triggers `state_sync` and increments `edmc_epoch`, invalidating prior-epoch `edmc` envelopes (`msg.epoch < local_epoch` rejected).
      - *Delayed / OOO / Duplicate messages:* Because $\max$ is idempotent and commutative, OOO and duplicate messages within the same `edmc_epoch` do **not** corrupt $M_i$; stale-epoch messages are rejected via `msg.epoch != current_epoch` and `MESSAGE_TTL_ENABLED`.

### D.3 Asynchronous EDMC Pseudocode
```python
def step_async_edmc(amv, current_t, comms_mesh, L_max1):
    # 1. Ingest arrived "edmc" envelopes
    for env in comms_mesh.deliver_envelopes(current_t, message_types=("edmc",), receiver_ids=[amv.amv_id]).get(amv.amv_id, []):
        msg = env.payload
        if msg["epoch"] < amv.edmc_epoch:
            continue  # stale epoch
        if msg["epoch"] > amv.edmc_epoch:
            amv.reset_edmc_epoch(msg["epoch"], current_t)
        amv.edmc_max = max(amv.edmc_max, msg["proposal_code"])
        if msg.get("deadlock_alert"):
            amv.received_peer_deadlock_alert = True

    # 2. Local proposal code p_i in {-1, 0, +1}
    p_i = 1 if amv.fsm_state == FSM_REACHING else (0 if amv.fsm_state == FSM_DEADLOCK else -1)
    if p_i > amv.edmc_max:
        amv.edmc_max = p_i
        amv.edmc_dirty = True

    # 3. Start or broadcast if needed (rate-limited)
    if amv.edmc_dirty and amv.edmc_hops_sent < max(1, len(amv.local_component) - 1):
        broadcast_to_1hop(amv, {"type": "edmc", "epoch": amv.edmc_epoch, "proposal_code": amv.edmc_max,
                                "deadlock_alert": (amv.fsm_state == FSM_DEADLOCK)}, current_t, comms_mesh)
        amv.edmc_dirty = False
        amv.edmc_hops_sent += 1

    # 4. Evaluate convergence after diameter-scaled propagation horizon
    K_edmc = max(0, len(amv.local_component) - 1)
    if (current_t - amv.edmc_epoch_start) >= K_edmc * L_max1:
        if amv.edmc_max == 0 and amv.local_mt_cap > 0:
            amv.local_mt_cap = max(0, amv.local_mt_cap - 1)
            return True   # Component-wide EDMC deadlock confirmed
    return False
```

---

## E. Asynchronous Miele Auction Design (Concern D)

### E.1 Per-Timestep Lifecycle & Adaptive Settling Window
1. **Settling Policy Derivation (Replacing `T_settle = 6-8`):**
   - Let $\hat{D}_i(t)$ be the estimated hop radius of $C_i(t)$ ($\hat{D}_i = 0$ if $|C_i| = 1$; $\hat{D}_i = 1$ if all members of $C_i$ are 1-hop; else $\min(|C_i|-1, 2)$).
   - Let $L_{\max,\text{local}}$ be the maximum expected 1-hop delay to currently `CONNECTED`/`DEGRADED` neighbors using their last-known distance/depth from `neighbor_telemetry` (or $L_{\max,1}$ if unknown, $0$ if `NEGOTIATION_DELAY_ENABLED=False`).
   - Then 1 round-trip bid + counter-bid takes:
     $$T_{\text{settle}, i}(t) = \begin{cases} 0 & \text{if } |C_i(t)| == 1 \\ \min\!\Big(T_{\text{settle,max}}, \; 2 \cdot \hat{D}_i(t) \cdot L_{\max,\text{local}} + \delta_{\text{margin}}\Big) & \text{if } |C_i(t)| > 1 \end{cases}$$
     where $\delta_{\text{margin}} = 1$ (if `NEGOTIATION_DELAY_ENABLED=True` else $0$) and $T_{\text{settle,max}}$ (e.g., $\max(\texttt{NEGOTIATION\_TTL\_STEPS}, 14)$) prevents unbounded stalls under multi-hop topologies.
   - **Why adaptive $T_{\text{settle}}$ works and why fixed timeout is *not* enough alone:** Fixed `6–8` steps fails when serialized 1-hop RTT is `14` steps ($600\text{ m}, 2400\text{ bps}$) and stalls isolated AMVs (`|C_i|=1`) unnecessarily. **Crucially**, `T_settle` is only a *pre-commitment stabilization window*—if a higher bid or `outbid` arrives *after* `T_settle` while in `Reaching` (due to packet loss, retries, or healing partition), the AMV **still honors deterministic preemption**, preserving safety even when messages exceed $T_{\text{settle}}$!

2. **Per-Timestep Processing:**
   - **Ingest:** Drain `"auction"`, `"outbid"`, `"task_event"` envelopes for `amv_id`. Reject stale (`sender_seq <= last_seq[sender]` or `msg_task_epoch < local.ownership_epoch`) and expired messages (`CommsMesh`).
   - **Price & Winner Update:** If `msg.bid_value > local_prices[tid]` (or equal bid with lower `msg.amv_id`), update `local_prices[tid]` and `local_task_table[tid]` (if higher epoch/bid). If `amv` had provisional or `Reaching` claim on `tid` and loses tie-break, clear `assigned_task` and re-enter `FSM_ASSIGNMENT`.
   - **Bidding (`FSM_ASSIGNMENT`):** Select best feasible task in `local_task_table` (`exec_status == "unassigned"`, passing local `SymbolicRuleEngine` R2–R5). Set `new_bid = local_prices[tid] + BENEFIT_EPSILON_A`, start `settle_timer = T_settle_i(t)`, broadcast `"auction"` envelope (`amv_id, tid, new_bid, task_epoch, sender_seq, created_at`).
   - **Commitment:** When `settle_timer <= 0` and provisional `tid` was not outbid, transition `FSM_ASSIGNMENT -> FSM_REACHING` and update `local_task_table[tid]` (`exec_status="claimed"`, `lease_expires_at = t + lease_ttl`).
   - **Partition during active auction:** If peers disconnect mid-auction, `settle_timer` expires normally and the AMV commits locally; any split-brain conflict is reconciled on reconnection (Section C).

### E.2 Asynchronous Miele Auction Pseudocode
```python
def step_async_miele_auction(amv, current_t, comms_mesh, rule_engine):
    # 1. Ingest delivered auction/outbid/task_event messages for this AMV
    envs = comms_mesh.deliver_envelopes(
        current_t, message_types=("auction", "outbid", "task_event"), receiver_ids=[amv.amv_id]
    ).get(amv.amv_id, [])

    outbid_this_step = False
    for env in envs:
        msg = env.payload
        if not amv.accept_seq(msg["sender_id"], msg.get("sender_seq", 0)):
            continue
        if msg["type"] == "auction":
            tid, bid, bidder = msg["task_id"], msg["bid_value"], msg["amv_id"]
            if bid > amv.local_prices.get(tid, 0.0):
                amv.local_prices[tid] = bid
                amv.update_peer_claim(tid, bidder, bid, msg["task_epoch"], current_t)
                if amv.provisional_task_id == tid or (amv.assigned_task_id == tid and amv.fsm_state == FSM_REACHING):
                    if (bid, -bidder) > (amv.my_bid, -amv.amv_id):
                        amv.release_local_claim(tid, reason=f"outbid_by_AMV{bidder}", current_t=current_t)
                        outbid_this_step = True
        elif msg["type"] == "outbid":
            tid = msg["task_id"]
            if amv.assigned_task_id == tid and amv.fsm_state == FSM_REACHING:
                amv.release_local_claim(tid, reason=f"outbid_msg_AMV{msg['winner_id']}", current_t=current_t)
                outbid_this_step = True
        elif msg["type"] == "task_event":
            amv.apply_task_event(msg, current_t)

    # 2. Only Assignment AMVs (not in cooldown/paused) bid or count down settle_timer
    if amv.fsm_state != FSM_ASSIGNMENT or current_t < amv.cooldown_until_ts or amv.energy <= 0:
        return

    if amv.provisional_task_id is not None and not outbid_this_step:
        amv.settle_timer -= 1
        if amv.settle_timer <= 0:
            amv.commit_task_to_reaching(amv.provisional_task_id, amv.my_bid, current_t)
            broadcast_task_event(amv, amv.provisional_task_id, "claimed", current_t, comms_mesh)
            amv.provisional_task_id = None
        return

    # 3. Pick best feasible local task and broadcast bid
    best_task, best_benefit = select_best_local_task(amv, rule_engine, current_t)
    if best_task is None or best_benefit <= 0:
        if amv.no_unassigned_tasks_local():
            amv.enter_idle(reason="no_feasible_local_tasks", timestep=current_t)
        return

    new_bid = amv.local_prices.get(best_task.task_id, 0.0) + config.BENEFIT_EPSILON_A
    amv.local_prices[best_task.task_id] = new_bid
    amv.provisional_task_id = best_task.task_id
    amv.my_bid = new_bid
    amv.settle_timer = compute_adaptive_t_settle(amv)
    broadcast_to_1hop(amv, {
        "type": "auction", "sender_id": amv.amv_id, "amv_id": amv.amv_id,
        "task_id": best_task.task_id, "bid_value": new_bid,
        "task_epoch": amv.next_epoch(best_task.task_id), "sender_seq": amv.next_seq()
    }, current_t, comms_mesh)
```

---

## F. Asynchronous CBBA Design (Concern D)

1. **Fixes Required:** Fix Phase 3 -> Phase 2 inverted ordering ([cbba.py](../cbba.py#L148-L395)), remove circular `from main import SymbolicRuleEngine` (`L318`), replace global `all_tasks` / `amvs` / `z_snapshot` convergence checks, and cap bundle length `L_bundle` (e.g., `min(MAX_CBBA_BUNDLE, remaining_tasks)` where `MAX_CBBA_BUNDLE = 3–5`, keeping CBBA payload compact).
2. **Per-Timestep Lifecycle:**
   - **Ingest:** Drain `"cbba"` envelopes addressed to `amv_id`, update `s[i]` timestamp table using `sender_id` and `msg.timestamp`, apply Choi et al. (2009) deconfliction rules (respecting `completed` dominance in `local_task_table` and local `FSM_SERVING` lock), and truncate `bundles[i]`/`paths[i]` at first lost task.
   - **Bundle Build:** Greedily append feasible tasks from `local_task_table` up to `L_bundle` using local `SymbolicRuleEngine` checks and local `neighbor_telemetry`.
   - **Task Commitment:** Track `head_stable_steps` on `paths[i][0]`. Commit `Assignment -> Reaching` once `head_stable_steps >= T_settle_i(t)` (immediate if `|C_i| == 1`). If `paths[i][0]` is outbid while in `Reaching`, yield cleanly back to `Assignment`.
   - **Throttled Broadcast:** Broadcast `"cbba"` envelope to 1-hop neighbors when `(y[i], z[i])` changed OR `cbba_keepalive_timer == 0` (every `TELEMETRY_INTERVAL_STEPS * 3`), preventing link congestion (`MAX_MESSAGES_PER_LINK=5`).

```python
def step_async_cbba(amv, allocator, current_t, comms_mesh, rule_engine):
    i = amv.amv_id
    prev_head = allocator.paths[i][0] if allocator.paths[i] else None
    z_before = dict(allocator.z[i])

    # 1. Sync local completion / serving locks from AMV local_task_table
    allocator.sync_from_local_table(i, amv.local_task_table, amv.assigned_task_id, amv.fsm_state)

    # 2. Ingest arrived "cbba" envelopes (Phase 2)
    envs = comms_mesh.deliver_envelopes(current_t, message_types=("cbba",), receiver_ids=[i]).get(i, [])
    for env in envs:
        msg = env.payload
        if not amv.accept_seq(msg["amv_id"], msg.get("sender_seq", 0)):
            continue
        allocator.apply_cbba_deconfliction(i, msg, amv.local_task_table, amv.fsm_state, amv.assigned_task_id)
    allocator.truncate_bundle_on_loss(i)

    # 3. Local Bundle Construction (Phase 1)
    if amv.energy > 0 and amv.availability >= config.BID_AVAILABILITY_THRESHOLD and current_t >= amv.cooldown_until_ts:
        allocator.build_local_bundle(i, amv, rule_engine, max_len=config.CBBA_MAX_BUNDLE)

    # 4. Commitment / Preemption on paths[i][0]
    new_head = allocator.paths[i][0] if allocator.paths[i] else None
    if new_head is None:
        amv.cbba_stable_steps = 0
        if amv.fsm_state == FSM_REACHING:
            amv.release_local_claim(amv.assigned_task_id, "cbba_outbid", current_t)
        elif amv.fsm_state == FSM_ASSIGNMENT and amv.no_unassigned_tasks_local():
            amv.enter_idle("cbba_empty_bundle", current_t)
    elif new_head != prev_head:
        amv.cbba_stable_steps = 0
        if amv.fsm_state == FSM_REACHING and amv.assigned_task_id != new_head:
            amv.release_local_claim(amv.assigned_task_id, "cbba_head_changed", current_t)
    else:
        amv.cbba_stable_steps += 1
        if amv.fsm_state == FSM_ASSIGNMENT and amv.cbba_stable_steps >= compute_adaptive_t_settle(amv):
            amv.commit_task_to_reaching(new_head, allocator.y[i].get(new_head, 0.0), current_t)

    # 5. Broadcast on state change or periodic keepalive
    if allocator.z[i] != z_before or (current_t % config.CBBA_KEEPALIVE_INTERVAL == 0):
        broadcast_to_1hop(amv, {
            "type": "cbba", "amv_id": i, "y": dict(allocator.y[i]), "z": dict(allocator.z[i]),
            "s": dict(allocator.s[i]), "timestamp": current_t, "sender_seq": amv.next_seq()
        }, current_t, comms_mesh)
```

---

## G. Multi-Hop Reconnection and State Propagation Protocol (Concern E)

Because `CommsMesh.send_message` strictly rejects non-edges (`out_of_range` at [comms.py](../comms.py#L662-L664)), multi-hop state propagation uses **1-hop epidemic anti-entropy + bounded-hop forwarding** purely through `CommsMesh`:

1. **Message Formats & Bandwidth Accounting:**
   - **Telemetry piggyback:** Add `state_digest: str` (64-bit hex hash of sorted `(tid, exec_status, owner_id, ownership_epoch)`), `known_1hop_alive: dict[int, int]` (`{peer_id: last_valid_msg_ts}`), and `edmc_epoch: int` to `generate_telemetry()`.
   - **`state_sync` envelope (`message_type="state_sync"`):**
     ```json
     {
       "type": "state_sync",
       "sync_id": "sync-2-000042",
       "origin_id": 2,
       "sender_id": 1,
       "hop_count": 1,
       "max_hops": 4,
       "created_at": 261,
       "state_digest": "a3f9c012",
       "task_records": { "3": {...}, "7": {...} }
     }
     ```
   - **Accurate `size_bits`:** Pass `size_bits = 256 + 160 * len(task_records)` (capped at `<= 5` records per packet, so `size_bits <= 1056` bits $\implies \tau_{\text{ser}} \le 440\text{ ms}$, ensuring delivery within `DEFAULT_MESSAGE_TTL_STEPS = 10` even at $600\text{ m}$). Larger tables paginate across consecutive timesteps (`round-robin` dirty tasks).
2. **Multi-Hop Forwarding, Deduplication & Congestion Protection:**
   - `seen_sync_ids` (`set` of `sync_id`s) prevents forwarding loops across cycles.
   - Hop limit `hop_count < max_hops` (`max_hops = N_AMVS - 1 = 4`) and `MESSAGE_TTL_ENABLED=True` bound packet lifetime.
   - **Per-Link Priority Scheduler (Respecting `MAX_MESSAGES_PER_LINK = 5`):** Before calling `comms_mesh.send_message` each timestep on a 1-hop link `(i, j)`, AMV $i$ budgets its `5` slots as: (1) `telemetry` (max 1), (2) `edmc`/`deadlock_alert` (max 1), (3) `auction`/`outbid`/`cbba` (max 2), (4) `state_sync` (remaining slots, max 1–2 per peer per step).
   - **Cooldowns under simultaneous / flapping reconnection:** When 5 AUVs reconnect at once or a borderline link flaps, per-peer `sync_cooldown[j] = 2 * L_max_1` (or `5` steps) prevents N-squared `state_sync` floods; anti-entropy only fires when `peer.state_digest != self.state_digest`.
3. **Convergence & Partial/Intermittent Reconnection:**
   - If component $A$ and $B$ connect while $C$ remains isolated, $A$ and $B$ converge via `state_sync` to shared digest $D_{AB}$; when $C$ later touches $B$, $B$ sees $D_C \neq D_{AB}$ and propagates the full merged knowledge to $C$ (and vice versa).
   - Under intermittent links, partial updates still merge monotonically for `completed` and epoch-strictly for active claims—no all-or-nothing barrier is required.

```python
def step_state_reconciliation(amv, newly_reconnected, current_t, comms_mesh):
    # 1. Ingest arrived state_sync envelopes
    envs = comms_mesh.deliver_envelopes(current_t, message_types=("state_sync",), receiver_ids=[amv.amv_id]).get(amv.amv_id, [])
    table_changed = False
    for env in envs:
        msg = env.payload
        sid = msg["sync_id"]
        if sid in amv.seen_sync_ids:
            continue
        amv.seen_sync_ids.add(sid)
        for tid_str, inc_rec in msg["task_records"].items():
            tid = int(tid_str)
            merged = merge_task_record(amv, tid, amv.local_task_table[tid], inc_rec, current_t)
            if merged != amv.local_task_table[tid]:
                amv.local_task_table[tid] = merged
                table_changed = True
        # Multi-hop relay if hop_count < max_hops and sender's neighbors might lack update
        if msg["hop_count"] < msg["max_hops"]:
            amv.queue_sync_relay(msg, exclude_peer=msg["sender_id"])

    if table_changed:
        amv.recompute_state_digest()

    # 2. Trigger anti-entropy sync on reconnection or digest mismatch (cooldown-gated)
    for j, lrec in amv.peer_link.items():
        if lrec.state not in ("CONNECTED", "DEGRADED"):
            continue
        digest_diff = (lrec.last_state_digest is not None and lrec.last_state_digest != amv.state_digest)
        if (j in newly_reconnected or digest_diff or table_changed) and current_t >= lrec.sync_cooldown_until:
            batch = select_sync_delta_batch(amv, max_records=5)
            bits = 256 + 160 * len(batch)
            send_prioritized(amv, j, {
                "type": "state_sync", "sync_id": f"sync-{amv.amv_id}-{amv.next_sync_seq()}",
                "origin_id": amv.amv_id, "sender_id": amv.amv_id, "hop_count": 0,
                "max_hops": config.N_AMVS - 1, "created_at": current_t,
                "state_digest": amv.state_digest, "task_records": batch
            }, current_t, comms_mesh, size_bits=bits)
            lrec.sync_cooldown_until = current_t + config.STATE_SYNC_COOLDOWN
```

---

## H. Bounded Deadlock Detection and Recovery Design (Concern F)

Addressing all 10 requirements using **zero global fleet state**:

1. **What constitutes a deadlock:** (a) `FSM_REACHING` with `availability < BID_AVAILABILITY_THRESHOLD`; (b) `FSM_REACHING` kinematic stall (no progress); or (c) `FSM_ASSIGNMENT` consensus livelock.
2. **Measuring local no-progress:** Track a sliding window of length $W_{\text{prog}} = 15$ timesteps (paused whenever `fsm_state != FSM_REACHING` or `paused`). Progress is $\Delta d_i = d_{\text{est}}(t - W_{\text{prog}}) - d_{\text{est}}(t)$ toward `assigned_task`. If $\Delta d_i < \delta_{\min} = 5.0\text{ m}$ over $W_{\text{prog}}$ steps, declare local stall.
3. **Distinguishing legitimate slow movement:** Slowest valid speed in [config.py](../config.py#L64-L70) is `1.5 m/step` (`actuator_degraded_severe`/`sensor_failure`), yielding $\approx 15 \times (1.5 - 0.05) = 21.75\text{ m}$ over $15$ steps—over $4\times$ larger than $\delta_{\min} = 5.0\text{ m}$. Only true blocks (e.g., R2 `depth_entry_veto`, severe DVL drift trap, or energy exhaustion) yield $\Delta d_i < 5.0\text{ m}$.
4. **Accounting for communication delays:** Consensus livelock window $W_{\text{assign}}$ must exceed $2 \cdot T_{\text{settle,max}} + L_{\max,1}$ (e.g. $W_{\text{assign}} = 35$ steps) so normal delayed bidding never triggers false deadlock.
5. **Neighbour assistance vs. unilateral recovery:**
   - Upon local deadlock trigger -> enter `FSM_DEADLOCK`, broadcast `deadlock_alert` + run component EDMC (`D.3`).
   - **Neighbour-assisted exit:** If `edmc` confirms component deadlock ($M_i^* == 0$) OR ranked pausing (using `neighbor_telemetry` availability) selects $i$ to pause OR a peer claims the task, release task (`task_released`), increment attempt counter, apply backoff.
   - **Unilateral recovery:** If `|C_i| == 1` (isolated) OR `deadlock_ticks > DEADLOCK_TIMEOUT` (now genuinely reachable because `[IMMEDIATE RESET]` is removed in decentralized mode!), unilaterally release task, broadcast `task_released`, and apply backoff.
6. **Bounding recovery & exponential backoff:**
   - Track `task_recovery_attempts[tid]` and `consecutive_deadlocks`.
   - Backoff duration: $\text{backoff}(k) = \min(B_{\max}, B_0 \cdot 2^{k-1})$ with $B_0 = 10, B_{\max} = 40$ steps (`10, 20, 40`). During backoff (`t < cooldown_until_ts`), AMV stays in `FSM_IDLE` (if degraded) or `FSM_PATROL` (if healthy) without bidding.
7. **Maximum attempts reached (`K_rec = 3`):**
   - If `task_recovery_attempts[tid] >= K_rec`, add `tid` to `local_task_blacklist[tid]` (AMV will never re-bid on `tid`).
   - If `consecutive_deadlocks >= K_rec` across tasks or `availability < BID_AVAILABILITY_THRESHOLD` persists, AMV enters **terminal safe hold** (`FSM_IDLE`, `bidding_disabled=True` until `availability >= BID_AVAILABILITY_THRESHOLD` recovers). This mathematically guarantees $\le K_{\text{rec}}$ reallocations per `(amv, task)` pair and eliminates infinite thrashing.
8. **Safe resumption of previous task:** Allowed **only if** `t >= cooldown_until_ts`, `task_recovery_attempts[tid] < K_rec`, `availability >= BID_AVAILABILITY_THRESHOLD`, local `SymbolicRuleEngine` rules (R2, R3, R4) pass, and `local_task_table[tid].exec_status == "unassigned"`.

```python
def step_local_deadlock_and_recovery(amv, current_t, comms_mesh, edmc_confirmed):
    # 1. Local detection (runs every step, zero global access)
    if amv.energy <= 0.0:
        if amv.assigned_task is not None:
            amv.release_local_claim(amv.assigned_task.task_id, "energy_depleted", current_t)
        amv.enter_idle("energy_zero", timestep=current_t)
        return

    if amv.fsm_state == FSM_REACHING:
        amv.update_progress_window(current_t)
        avail_deadlock = (amv.availability < config.BID_AVAILABILITY_THRESHOLD)
        stall_deadlock = (amv.progress_window_len >= config.DEADLOCK_PROGRESS_WINDOW and
                          amv.progress_delta < config.DEADLOCK_MIN_PROGRESS_M)
        if avail_deadlock or stall_deadlock:
            amv.enter_deadlock("avail_low" if avail_deadlock else "kinematic_stall", timestep=current_t)
            amv.deadlock_ticks = 0

    elif amv.fsm_state == FSM_ASSIGNMENT and not amv.no_unassigned_tasks_local():
        amv.assign_stall_ticks += 1
        if amv.assign_stall_ticks > config.DEADLOCK_ASSIGN_TIMEOUT:
            amv.enter_deadlock("consensus_livelock", timestep=current_t)
            amv.deadlock_ticks = 0
    else:
        amv.assign_stall_ticks = 0

    # 2. Bounded recovery inside FSM_DEADLOCK
    if amv.fsm_state == FSM_DEADLOCK:
        amv.deadlock_ticks += 1
        isolated = (len(amv.local_component) <= 1)
        timed_out = (amv.deadlock_ticks > config.DEADLOCK_TIMEOUT)
        if edmc_confirmed or isolated or timed_out:
            tid = amv.assigned_task.task_id if amv.assigned_task else None
            if tid is not None:
                amv.task_recovery_attempts[tid] = amv.task_recovery_attempts.get(tid, 0) + 1
                if amv.task_recovery_attempts[tid] >= config.MAX_RECOVERY_ATTEMPTS:
                    amv.blacklisted_tasks.add(tid)
                amv.release_local_claim(tid, "deadlock_bounded_release", current_t)
                broadcast_task_event(amv, tid, "unassigned", current_t, comms_mesh)
            amv.consecutive_deadlocks += 1
            backoff = min(config.RECOVERY_BACKOFF_MAX, config.RECOVERY_BACKOFF_BASE * (2 ** (amv.consecutive_deadlocks - 1)))
            amv.cooldown_until_ts = current_t + backoff
            if amv.availability < config.BID_AVAILABILITY_THRESHOLD or amv.consecutive_deadlocks >= config.MAX_RECOVERY_ATTEMPTS:
                amv.enter_idle("deadlock_bounded_hold", timestep=current_t)
            else:
                amv.enter_patrol(reason="deadlock_cooldown_patrol", timestep=current_t)
```

---

## I. Metrics and Controlled Experimental Methodology (Concern G)

### I.1 Formal Stage 2C Metrics (Post-Hoc Only — Ground-Truth Graph Used Strictly for Evaluation)

| Metric | Mathematical Definition | Numerator | Denominator | Measurement Point | Aggregation Level |
|---|---|---|---|---|---|
| **Partition Detection Latency** | $\text{mean}/\text{p95}(t_{\text{det}} - t_{\text{true}})$ | Sum of $(t_{\text{det}}(i,j) - t_{\text{split}}(i,j))$ for matched detections | Count of true $(i,j)$ partition events detected | Ground-truth `nx.connected_components` vs `amv.peer_link[j].state` | Per partition event / Run |
| **False Partition Detection Rate** | $N_{\text{false\_part}} / N_{\text{part\_decl}}$ | Local `-> PARTITIONED` events where `nx.has_path(G, i, j) == True` | Total local `-> PARTITIONED` events (alt: connected pair-steps) | At each `PARTITIONED` transition in `amv.peer_link` | Per pair / Run |
| **False Failure Suspicion Rate** | $N_{\text{false\_fail}} / N_{\text{fail\_decl}}$ | `-> SUSPECTED_FAILED` events where `amv_j.energy > 0` | Total local `-> SUSPECTED_FAILED` events | At each `SUSPECTED_FAILED` transition | Per pair / Run |
| **Neighbour Availability** | $\frac{\sum_{t,i\neq j} \mathbf{1}[\text{reach}_{i,t}(j) \land \text{true\_conn}_t(i,j)]}{\sum_{t,i\neq j} \mathbf{1}[\text{true\_conn}_t(i,j)]}$ | Pair-steps where truly reachable live peer is `CONNECTED`/`DEGRADED` | Total truly connected live AMV-pair-timesteps | End of each timestep $t$ | Per AMV / Run |
| **Task Completion During Partition** | $C_{\text{part}} / C_{\text{total}}$ | Physical completions occurring while $\|C_{\text{true}}(i,t)\| < N_{\text{live}}(t)$ | Total unique tasks completed (alt: `N_TASKS`) | Inside physical completion logger | Per mission / Run |
| **Duplicate Task Claim Rate** | $\frac{\sum_t \sum_{k} \mathbf{1}[\text{claimers}_t(k) > 1]}{\sum_t \sum_k \mathbf{1}[\text{claimers}_t(k) \ge 1]}$ | Task-timesteps with $\ge 2$ live AMVs in `Reaching`/`Serving` on $k$ | Total task-active timesteps (alt: `N_TASKS`) | End of each timestep $t$ | Per mission / Run |
| **Duplicate Physical Execution Rate** | $C_{\text{dup}} / N_{\text{TASKS}}$ (and wasted steps ratio) | Tasks physically completed $>1$ time (and wasted `Reaching`/`Serving` steps on aborted/dup tasks) | `N_TASKS` (and total `Reaching`+`Serving` steps) | Physical `tick_serving` completion + abort logs | Per task / Run |
| **Task Ownership Conflict Rate** | $N_{\text{conflicts}} / N_{\text{sync\_events}}$ | Non-trivial conflicting claims/servings resolved by `state_sync` | Total reconnection/sync events (or `N_TASKS`) | Inside `merge_task_record` | Per reconnection / Run |
| **Reallocation Frequency** | $N_{\text{realloc}} / (T_{\text{actual}} / 100)$ | Count of fault/energy/deadlock/reconciliation task releases | `actual_timesteps / 100` | Every `release_local_claim` event | Per AMV / Run |
| **Deadlock Detection Latency** | $\text{mean}(t_{\text{dl\_fsm}} - t_{\text{onset}})$ | Steps from onset (`avail < 0.25` or stall onset) to `FSM_DEADLOCK` | Number of detected deadlock episodes | Per-step state monitor | Per episode / Run |
| **Recovery Success Rate** | $N_{\text{rec\_ok}} / N_{\text{dl\_episodes}}$ | Deadlock episodes exiting to productive `Reaching`/`Serving`/`Patrol` (or clean bounded `Idle`) without thrashing | Total deadlock episodes | Episode close (`FSM_DEADLOCK` exit) | Per episode / Run |
| **Recovery Attempts per Episode** | $\text{mean}(K_{\text{used}})$ | Sum of `task_recovery_attempts` across deadlock episodes | Total deadlock episodes | Episode close | Per episode / Run |
| **Reconnection Reconciliation Latency** | $\text{mean}(t_{\text{digest\_eq}} - t_{\text{merge}})$ | Steps from graph merge ($C_A, C_B$ connected) to identical `state_digest` across merged live AMVs | Number of component merge events | Graph merge vs digest comparison | Per reconnection / Run |
| **State Convergence Rate** | $N_{\text{converged\_merges}} / N_{\text{merges}}$ | Reconnections reaching identical `state_digest` before next split or mission end | Total component merge events | Reconnection window close | Per mission / Run |
| **Communication Overhead** | $B_{\text{2C}} / B_{\text{total}}$ (and bits/reconnection) | Transmitted/offered bits for `state_sync`, `deadlock_alert`, `edmc`, extended telemetry | Total transmitted/offered bits (or `1` per sync) | `CommsMesh.get_transport_stats()` | Per run |
| **Mission Completion Rate** | $|\{\text{unique } k : \text{completed}(k)\}| / N_{\text{TASKS}}$ | Distinct real tasks physically completed ($\ge 1$ time) | `N_TASKS` | End of run | Per run |
| **Mission Completion Time (Unbiased)** | $\frac{1}{N_{\text{TASKS}}} \sum_{k=1}^{N_{\text{TASKS}}} t_{\text{comp}}(k)$ | Sum of first physical completion timestep per task (censoring uncompleted tasks at $T_{\max} = \texttt{SIMULATION\_TIMESTEPS}$) | `N_TASKS` | End of run | Per run |

### I.2 Controlled Experiments, Baselines, Ablations & Statistical Justification
Run all Stage 2C configurations with Stage 2B realistic comms enabled (`PLP_NORMALIZED_ENABLED=True`, `NEGOTIATION_DELAY_ENABLED=True`, `TX_SERIALIZATION_DELAY_ENABLED=True`, `TYPED_INBOX_ENABLED=True`, `MESSAGE_TTL_ENABLED=True`, `TELEMETRY_ENABLED=True`):
1. **Scenarios (10 controlled conditions):**
   - `E1`: Normal comms (`STRESS_SCENARIO='none'`, depth range `400–600 m`).
   - `E2`: Degraded acoustic link (`comm_blackout`, `plp=0.90`, `t=150..300`) — false-partition test.
   - `E3`: High packet loss without full disconnect (`plp_override=0.65` fleet-wide) — hysteresis validation.
   - `E4`: Single two-group `network_partition` (`t=120..260`) + reconnection at `t=261`.
   - `E5`: `multi_partition` (3 groups: `{0,1}`, `{2,3}`, `{4}` with staggered reconnection at `t=210, 280`).
   - `E6`: `amv_loss` inside a partitioned group (`t=140`) — failure suspicion + lease recovery without `[FAST PATH]`.
   - `E7`: `mass_fault` / `serving_fault_injection` overlapping `network_partition` — deadlock + bounded recovery.
   - `E8`: High delay & OOO (`COMM_JITTER_MS=250.0`, `ACOUSTIC_BITRATE_BPS=1200.0`) — stale message rejection & adaptive `T_settle`.
   - `E9`: Split-brain forced conflict & reconnection (`state_sync` validation).
   - `E10`: Repeated flapping partition (alternating 30-step split / 25-step connected cycles) — anti-thrashing test.
2. **Baselines & Ablations:**
   - **B1 — Legacy SmartCom Behavior:** Default flags (`LEGACY_COMMS_MODE=True`, zero-delay, `[FAST PATH]`, `Fix 3`).
   - **B2 — Stage 2B Centralized/Oracle Upper Bound:** Stage 2B comms enabled + existing global shortcuts (`[FAST PATH]`, `Fix 3`, global `mt`/`local_prices`) — quantifies the theoretical ceiling and oracle gap.
   - **B3 — Naive Decentralized (No Partition Awareness / No Reconciliation):** Async message-gated auction/CBBA with Stage 2B comms, *without* partition detection, lease expiry, or `state_sync`.
   - **B4 — Proposed Stage 2C (Auction+EDMC & CBBA variants).**
   - **Ablations on B4:** `A1` (no hysteresis: $T_{\text{part}}=T_{\text{deg}}$), `A2` (unbounded recovery: $K_{\text{rec}}=\infty$, no backoff), `A3` (no `state_sync` reconciliation), `A4` (fixed `T_settle=6` vs adaptive).
3. **Sample Size & Statistical Reporting (Why $N_{\text{seeds}}$ Must Be Derived, Not Guessed):**
   - **Justification:** Because matched seeds across `{B2, B3, B4, A1..A4}` enable **paired Wilcoxon signed-rank tests**, for a two-sided $\alpha = 0.05$ with Holm-Bonferroni correction across $m=4$ primary pairwise comparisons ($\alpha' = 0.0125$), achieving $80\%$ power for a medium-to-large standardized paired shift ($d_z = 0.65$) requires $N \approx \left(\frac{(z_{1-\alpha'/2} + z_{0.80})}{d_z}\right)^2 + \frac{z_{1-\alpha'/2}^2}{2} \approx \left(\frac{2.50 + 0.84}{0.65}\right)^2 + 3.1 \approx \mathbf{29.5 \approx 30\text{ seeds}}$ (whereas $N=15$ only powers $d_z \ge 0.95$, and $N=25$ powers $d_z \ge 0.72$).
   - **Protocol:** Run a 10-seed pilot to verify variance $\hat{\sigma}_{\Delta}$, confirm $N \ge 25\text{--}30$ matched seeds provides $\ge 80\%$ power, and report **mean $\pm$ SD**, **median [IQR]**, **95% BCa bootstrap CIs**, **Holm-Bonferroni adjusted Wilcoxon $p$-values**, and **Cliff's $\delta$ / $\hat{A}_{12}$ effect sizes** without claiming superiority ahead of data.

---

## J. Revised Seven-Step Implementation Plan (Independently Committable)

All new behavior is gated behind explicit opt-in flags in `config.py` (`DECENTRALIZED_COORD_ENABLED=False`, `PARTITION_AWARE_ENABLED=False`, `STATE_SYNC_ENABLED=False`, etc.) so **SmartCom defaults and Stage 2A/2B tests remain 100% preserved**.

| Step | Exact Files | Exact Functions / Classes | Functional Objective | Deps | Unit Tests | Integration Tests | Acceptance Criteria | Regression Risks & SmartCom Impact |
|---|---|---|---|---|---|---|---|---|
| **2C-1** | `config.py`, `simulation.py`, `main.py` | `config.validate_comms_config()`, `TaskSpec`, `AMV.__init__`, `AMV.local_task_table`, `AMV.move_toward_task` | Add Stage 2C config flags (`False` by default) + derived validation; initialize per-AMV `local_task_table` from `TaskSpec` manifest; decouple physical ground-truth `Task` registry; add `if self.energy <= 0.0: return` guard (gated or safe). | None | Config flag defaults & invalid bounds; `local_task_table` isolation; dead AMV stationary check. | Full Stage 2A/2B test suite + legacy 25-step `main()` parity run. | Zero change to SmartCom defaults; Stage 2B tests pass verbatim. | **Low:** `move_toward_task` energy guard only affects `energy==0` vehicles (none in nominal SmartCom). SmartCom behavior **unchanged**. |
| **2C-2** | `simulation.py`, `comms.py`, `main.py` | `AMV.generate_telemetry`, `AMV.receive_telemetry`, `AMV.update_peer_link_states`, `CommsMesh` size/bits helpers | Add `known_1hop_alive` + `state_digest` to telemetry (w/ accurate `size_bits`); implement 5-state link/suspicion FSM (`CONNECTED`, `DEGRADED`, `SUSPECTED_UNREACHABLE`, `PARTITIONED`, `SUSPECTED_FAILED`) with Stage 2B-derived thresholds. | 2C-1 | Threshold derivation math (`L_max1`, $T_{\text{part}}$); hysteresis prevents false partition under $p=0.65$; failure clue required for `SUSPECTED_FAILED`; reversible on packet arrival. | 2-group & 3-group partition + `comm_blackout` telemetry simulation without global graph oracle. | False partition rate $\approx 0$ on noisy connected links; true partition detected within bounded steps. | **Low:** Telemetry only enabled when `TELEMETRY_ENABLED=True` & `PARTITION_AWARE_ENABLED=True`. SmartCom **unchanged**. |
| **2C-3** | `consensus.py`, `cbba.py`, `symbolic_rules.py`, `simulation.py`, `main.py` | `compute_benefit`, `compute_cbba_benefit`, `SymbolicRuleEngine` (`check_collision_radius`, `check_priority_override`, `run_fleet_audit`), `AMV.enter_patrol`/`_move_patrol`, `main.py` (`Fix 3`, `[FAST PATH]`) | Gate `[FAST PATH]`, `Fix 3`, global `local_prices` broadcast, global `mt`, and `all_amvs`/`all_tasks` reads behind `not DECENTRALIZED_COORD_ENABLED`; feed benefit & symbolic rules from `local_task_table` + `neighbor_telemetry`; break circular `main` import in `cbba.py`. | 2C-1, 2C-2 | `compute_benefit` & R5–R7 produce identical results regardless of unreachable AMVs' state; `cbba.py` imports standalone without `main`. | Disconnected-group isolation test: Group A task completion/fault cannot alter Group B decisions until delivered via `CommsMesh`. | Zero cross-partition state leaks verified by instrumentation/unit test. | **Medium:** `SymbolicRuleEngine` optional kwargs must remain backward-compatible with `scratch/` & Stage 1 scripts. SmartCom **unchanged**. |
| **2C-4a** *(Miele Auction)* | `consensus.py`, `main.py` | `MieleConsensus.step_async_auction`, `compute_adaptive_t_settle`, `main.py` loop | Per-timestep async Miele auction with `deliver_envelopes`, adaptive $T_{\text{settle}}$, stale/dup seq filtering, and deterministic preemption in `Reaching`. | 2C-2, 2C-3 | Adaptive $T_{\text{settle}}$ calculation (0 when isolated, RTT-scaled when connected); delayed outbid & stale seq rejection. | Multi-AMV delayed auction (`NEGOTIATION_DELAY_ENABLED=True`, `TX_SERIALIZATION_DELAY_ENABLED=True`) converges without central oracle. | Mission completion under realistic Stage 2B delays without `consensus_converged` oracle. | **Medium:** Timing mismatch if `NEGOTIATION_TTL_STEPS < T_settle`; keep legacy `run_auction_round` intact for SmartCom. |
| **2C-4b** *(CBBA)* | `cbba.py`, `main.py` | `CBBAAllocator.step_async_cbba`, `build_local_bundle`, `apply_cbba_deconfliction` | Per-timestep async CBBA fixing Phase 3->2 order, capped bundles, adaptive commitment, and change/keepalive broadcast throttling. | 2C-2, 2C-3 | Phase 2->1->3 ordering under 3-step delay; bundle cap respected; throttled broadcast stays below `MAX_MESSAGES_PER_LINK=5`. | End-to-end async CBBA run under Stage 2B delay & packet loss. | Async CBBA completes tasks cleanly without global `z_snapshot` check. | **Low-Medium:** Legacy `run_cbba_round` preserved when `DECENTRALIZED_COORD_ENABLED=False`. |
| **2C-4c** *(Component EDMC)* | `consensus.py`, `simulation.py`, `main.py` | `MieleConsensus.step_async_edmc`, `AMV.compute_proposal` | Normalized $\{-1,0,+1\}$ epoch-tagged component max-consensus over $C_i(t)$ with diameter-scaled horizon and local $\hat{m}_{t,i}$. | 2C-2, 2C-3 | Zero aliasing when two connected AMVs hold different $\hat{m}_{t,i}$; OOO/duplicate packets within epoch do not corrupt max. | Split/merge EDMC test across 2 components with delayed `edmc` envelopes. | Component deadlock confirmed iff no peer `Reaching` & $\ge 1$ `Deadlock` in $C_i$. | **Low:** Legacy `run_edmc` untouched for SmartCom. |
| **2C-5** | `simulation.py`, `consensus.py`, `main.py` | `AMV.step_local_deadlock_and_recovery`, `AMV.update_progress_window`, `MieleConsensus.run_pausing_algorithm` | Per-step local deadlock triggers (avail + $\delta_{\min}=5\text{ m}$/15-step progress + livelock), reachable `DEADLOCK_TIMEOUT`, exponential backoff, `K_rec=3` cap, blacklist, and safe task resumption. | 2C-4a, 2C-4c | Severe degraded AMV (`1.5 m/step`) not falsely flagged; stuck AMV triggers deadlock; `DEADLOCK_TIMEOUT` fires; backoff & `K_rec` cap stop thrashing. | `mass_fault` & `serving_fault_injection` under partition/blackout verify bounded reallocations. | Zero infinite reallocation loops; `deadlock_timeout_fires > 0` when partitioned/alert-dropped. | **Medium:** Calibration of `DEADLOCK_MIN_PROGRESS_M` if drag increases; SmartCom **unchanged**. |
| **2C-6** | `simulation.py`, `comms.py`, `consensus.py`, `cbba.py`, `main.py` | `merge_task_record`, `AMV.step_state_reconciliation`, `CommsMesh` (`state_sync` metrics) | Hybrid Completion G-Map + Causal Epoch Lease Register; `state_sync` 1-hop epidemic forwarding with `sync_id` dedup, hop limits, explicit `size_bits`, link priority budget, and idempotent completion merging. | 2C-2, 2C-4, 2C-5 | All 8 merge edge cases (dual claim, dual serving, causal release, expired lease, dup completion, stale bid). | Forced split-brain partition & multi-hop staggered reconnection across 5 AMVs under `MAX_MESSAGES_PER_LINK=5`. | 100% digest convergence post-merge; zero double-counted completions; deterministic tie-breaking. | **Medium:** Congestion under simultaneous 5-node merge — mitigated via priority slots & `sync_cooldown`. SmartCom **unchanged**. |
| **2C-7** | `config.py`, `metrics.py`, `main.py`, new sweep script | `main.py` stress scenarios (`network_partition`, `multi_partition`), `metrics.py` 17 Stage 2C metrics | Implement partition/flapping stress scenarios, post-hoc Stage 2C metrics, and run 25–30 seed comparative sweeps & ablations (`B1–B4`, `A1–A4`). | 2C-1..2C-6 | Metric unit tests (numerator/denominator/idempotency); `network_partition` creates exact graph cuts. | Full 30-seed experimental matrix + statistical report generation. | All tests pass; metrics mathematically consistent; ablations clearly isolate each component's effect. | **Low:** Stress scenarios opt-in; existing `run_three_way_comparison.py` & SmartCom baselines **unchanged**. |

---

## K. Risks, Unresolved Questions, and Technical Assumptions

1. **Assumptions Requiring Validation:**
   - **Shared discrete timestep index ($t$):** Ownership leases (`lease_expires_at`), `msg_timestamp`, and `completed_at` assume AMVs share a common integer simulation clock $t$ (no clock drift). If physical clock skew is later modeled, `lease_expires_at` must switch to relative elapsed age (`receive_age`) or Lamport-only bounds.
   - **Shared initial `TaskSpec` manifest (`t=0`):** Assumes all AMVs know the initial mission task list `(task_id, position, priority)` at deployment. Dynamic task respawn (`DYNAMIC_TASK_RESPAWN=True`) would require an explicit `task_spawn` gossip message.
   - **`GRAPH_REBUILD_INTERVAL` vs. `FAULT_UPDATE_INTERVAL`:** Currently `comms.rebuild_graph()` in [main.py](../main.py#L561, L637) runs every `FAULT_UPDATE_INTERVAL=10` steps rather than `GRAPH_REBUILD_INTERVAL=10` (or every step). For accurate continuous-mobility partition entry/exit timestamps in Stage 2C experiments, we should verify whether `comms.rebuild_graph()` should run every `min(GRAPH_REBUILD_INTERVAL, 1)` step or remain at `10` steps for comparability.
2. **Unresolved Questions / Further Investigation Needed:**
   - **Missing `JOURNAL_PLAN.md`:** Confirm whether Stage 2C should also integrate with Stage 2D (Byzantine/spoofing resilience on `state_sync` & `edmc` payloads) later, or keep security boundaries strictly out of Stage 2C except preserving existing `MessageIntegrityVerifier` HMAC checks on `CommsMesh`.
   - **`MAX_MESSAGES_PER_LINK = 5` tightness:** Under `TELEMETRY_INTERVAL_STEPS = 1` + `edmc` + `auction` + `state_sync` during reconnection, 5 messages/link/step is tight; pilot runs in `2C-7` should test whether `TELEMETRY_INTERVAL_STEPS` (`2` vs `1`) + priority scheduling eliminates congestion drops without hurting partition latency.
   - **DVL drift during `check_task_reached`:** Under `sensor_failure`, `AMV.estimated_position` can diverge substantially from true `position`; verify interaction with `DEADLOCK_MIN_PROGRESS_M` when `dvl_drift_error` rotates randomly (`simulation.py:215`).
3. **Research Hypotheses to Test Experimentally (Not Claimed Ahead of Data):**
   - *H1:* Two-stage hysteresis ($T_{\text{susp}}, T_{\text{part}}$) derived from $L_{\max,1}$ and $k_{\text{miss}}$ reduces false partition declarations under degraded links (`plp=0.65`, `comm_blackout`) compared to fixed short timeouts without delaying true partition detection beyond mission-recovery horizons.
   - *H2:* Hybrid Completion G-Map + Epoch Lease `state_sync` reduces duplicate physical task execution and achieves faster post-reconnection state convergence than naive decentralized coordination (`B3`).
   - *H3:* Bounded recovery (`K_rec=3`, exponential backoff) eliminates reallocation thrashing while preserving mission completion under concurrent faults and partitions (`E7`).

---

## L. Final Recommendation

**Verdict: READY FOR STEP-BY-STEP IMPLEMENTATION (starting at `2C-1`), contingent on explicit approval of two design decisions:**
1. **Confirm opt-in flag boundary:** Gate all Stage 2C behavior behind `DECENTRALIZED_COORD_ENABLED`, `PARTITION_AWARE_ENABLED`, and `STATE_SYNC_ENABLED` (default `False`) so Stage 2A/2B and SmartCom baselines remain byte-for-byte reproducible.
2. **Confirm `comms.rebuild_graph` cadence & `MAX_MESSAGES_PER_LINK` budget:** Decide whether Stage 2C decentralized experiments rebuild `comms.graph` every step (or every `GRAPH_REBUILD_INTERVAL`) and adopt the `TELEMETRY_INTERVAL_STEPS` + priority-slot scheduler so `state_sync` does not starve telemetry under `MAX_MESSAGES_PER_LINK = 5`.

Once approved, `2C-1` through `2C-7` (with `2C-4a/b/c`) provide a mathematically sound, genuinely decentralized, message-gated architecture ready for incremental implementation and TAAS-grade empirical validation.
