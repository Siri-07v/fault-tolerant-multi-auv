# STAGE 2C-4: ASYNCHRONOUS COMPONENT EDMC, MULTI-HOP REACHABILITY & BOUNDED DEADLOCK RECOVERY — FINAL DESIGN SPECIFICATION

**Document Status:** Read-Only Design Revision (Revision 7 Final Corrections Complete; Zero Python, Config, Test, Existing Doc, or Git Changes)  
**Target Branch:** `TAAS`  
**Verified Baseline HEAD:** `d062932fb6946371a96b5dcdd6e04633d768f3cb` (`Stage 2C-3: implement epistemic reachability-gated asynchronous allocation`)  
**Prior Preserved Commits on `TAAS`:**
- Stage 2C-3 (`efd07c9` + `d062932`): Epistemic & Reachability-Gated Asynchronous Allocation (`ERG-AA`)
- Stage 2C-2 (`4ecfe94`, `0a0d88b`): 1-Hop Neighbor Reachability Monitor & Validation Hardening
- Stage 2C-1 (`aa9065d`): Per-AMV Immutable `TaskSpec`, `TaskKnowledge`, and Stage 2C Config Contracts
- Stage 2B (`684d406`, `taas-journal`): Realistic Acoustic Comms (`comms.py`) & Telemetry Pipeline
- Stage 2A (`ccbf03a`): Recording-Level ML Split & Single-Pass CNN Inference  
**Preserved SmartCom Baseline:** `main` and `origin/main` at `cefcc6a334db62f0d76678af076db233bcebe158` (working tree contains only `TAAS_PROGRESS/STAGE_2C_4_AUDIT_AND_DESIGN.md`; nothing committed or pushed).

> **Epistemic Tagging Legend**  
> - **[EXISTING]** — Directly verified in `TAAS` (`d062932`).  
> - **[RECONCILED]** — Verified against actual codebase (`comms.py`, `simulation.py`, `main.py`, `consensus.py`, `cbba.py`, `config.py`) across all audit rounds.  
> - **[PROPOSED FOR STAGE 2C-4]** — Opt-in specification (`False` defaults) awaiting explicit review and authorization prior to implementation.  
> - **[PROPOSED / PROVISIONAL CALIBRATION]** — Bounded analytical parameter requiring experimental sensitivity calibration in Stage 2C-6/2C-7.  
> - **[DEFERRED TO 2C-5 / 2C-6 / 2C-7 / 2D]** — Explicitly excluded from Stage 2C-4.

---

## 1. Stage 2C-4 Scope and Baseline

Stage 2C-3 (`d062932`) established a strictly local 5-layer allocation pipeline (`main.py -> AMV.ingest_coord_envelopes -> MieleConsensus/CBBAAllocator.step_async_for_amv -> _dispatch_coord_outbound -> write-only _sync_ground_truth_completion`) with per-task independent auction settling, explicit withdrawals, recovery epoch barriers, and versioned atomic CBBA snapshots. Stage 2C-4 extends `d062932` strictly incrementally—leaving `comms.py` (`684d406`) **100% untouched** and keeping Stage 2C-5 lease fencing (`CLAIM_LEASE_TTL`, `fenced_up_to_seq`, `SERVING_HARD_TIMEOUT`, and `state_sync`) strictly out of scope.

### 1.1 Verified Existing Baseline Inventory (`d062932`)

| File / Subsystem | Exact Behavior Verified in `TAAS` (`d062932`) | Stage 2C-4 Interaction / Constraint |
| :--- | :--- | :--- |
| **`comms.py` (untouched)** | `self.graph = nx.Graph()` (`L78`), symmetric midpoint range/sound speed (`L389-431`). Directional link budget `_per_link_counts[(sender_id, receiver_id)] >= MAX_MESSAGES_PER_LINK (5)` drops `"congestion"` before retries (`L667-675`). Synchronous channel retries (`L686-715`) execute inside `send_message()`: `K_phy = MESSAGE_MAX_ATTEMPTS (1)` when `UNIFORM_RETRIES_ENABLED=True`, `2` only when `False` & `ALLOCATOR_MODE in ("auction", "vanilla_auction")` & critical (`"deadlock_alert"`, `"outbid"`, `"edmc"`, or `"message_priority": "critical"`), and `1` under `"cbba"`. `NEGOTIATION_MESSAGE_TYPES` includes `"edmc"`, `"deadlock_alert"`, `"pause_rank"` (`L20-27`); TTL = `10` (`L453`); negotiation delay floor applies to `("auction", "pause_rank", "edmc", "cbba")` (`L519`). | **Zero changes to `comms.py`.** Because `comms.send_message()` returns only local channel admission (`True`/`False`) with no link-layer ACK mechanism back to sender, mandatory dirty updates track per-neighbor channel admission (`_dirty_pending_neighbors`) and explicitly classify multi-hop delivery as **best-effort**, gated safely by receiver `contrib_mask` completeness (`Sec 9.2`). |
| **`config.py` (Stage 2C-1..2C-3)** | Defines `PARTITION_STARTUP_GRACE_STEPS=12`, `REACHABILITY_SUSPECT_STEPS=8`, `REACHABILITY_UNREACHABLE_STEPS=18`, `REACHABILITY_MIN_RESIDENCE_STEPS=3`, `REACHABILITY_RECOVERY_STREAK=4`, `EDMC_*`, `DEADLOCK_*`, `MAX_RECOVERY_ATTEMPTS=3`, `RECOVERY_BACKOFF_BASE=10`, `RECOVERY_BACKOFF_MAX=40`, `MAX_AMV_ID=15`, `MAX_TASK_ID=255` (`L260-315`). `validate_stage2c_config()` (`L515-528`) locks `PARTITION_AWARE_ENABLED` to `{DECENTRALIZED_COORD_ENABLED, LOCAL_TASK_STATE_ENABLED, TELEMETRY_ENABLED, TYPED_INBOX_ENABLED}` (`tests/test_stage2c_foundation.py:170-177`). | Preserve Stage 2C-1..2C-3 validator contracts. Gate Stage 2C-4 behind opt-in `False` flags: `MULTIHOP_REACHABILITY_ENABLED`, `BOUNDED_DEADLOCK_RECOVERY_ENABLED`, `COMPONENT_EDMC_ENABLED` (requiring `MULTIHOP_REACHABILITY_ENABLED` + prerequisites), `LOCAL_BLACKLIST_PARDON_ENABLED` (`Sec 13`). |
| **`simulation.py` (`AMV`)** | Stage 2C-2 `neighbor_reachability` (`L1172-1363`, `startup_isolated = bool(t > 12)` at `L1317`); `receive_telemetry` (`L1075-1168`); Stage 2C-3 `next_coord_seq_tx()` (`L1707-1712`) & `_last_coord_seq_rx[(origin_id, mtype, tid)]` (`L2272-2275`); `ingest_coord_envelopes` (`L2000-2287`); legacy `compute_proposal` (`L973-983` maps `FSM_SERVING -> -1`). | Preserve Stage 2C-2/2C-3 behavior when new flags are `False`. Add inconclusive discovery state, 4-bit per-peer observation ages, `reach_table`, complete 7-state EDMC lifecycle machine, dual 32-bit `(origin_coord_seq, sender_coord_seq)`, self-echo UID handling, 3-part `(avail_q10, amv_id, task_id)` candidates, and hard message-count relay queue bounds. |
| **`consensus.py` & `cbba.py`** | Pure per-AMV `step_async_for_amv` (`consensus.py:761-1095`, `cbba.py:665-1037`), emitting `OutboundMessageDescriptor`s without touching global `tasks`, `amvs`, or `comms.graph`. | Add pure per-AMV `step_async_edmc_for_amv()`, per-neighbor mandatory dirty TX vs periodic retransmission, `execute_bounded_deadlock_recovery()`, and blacklist/safe-hold filtering. |
| **`main.py`** | Step order: decentralized coord (`L524-648`, `deadlock_ticks > 30` at `L581-613`) -> movement/tasks -> Step 12d `_broadcast_telemetry_for_step` (`L1381`) BEFORE `_ingest_telemetry_for_step` (`L1382`) -> Step 12e `step_reachability_monitor` (`L1386`) -> Step 17+ `comms.advance_queue` (`L1531`). `_dispatch_coord_outbound` (`L171-228`) calls `comms.send_message()` and returns/ignores boolean result. | Add opt-in Stage 2C-4 orchestration, `TELEMETRY_REACH_MSG_BITS = 896`, `EDMC_MSG_BITS = PAUSE_RANK_MSG_BITS = 528`, `_coord_descriptor_priority` ordering, per-target `TxAdmissionFeedback` queue onto `amv._tx_admission_feedback_queue`, and skip raw `check_local_deadlock()` when `BOUNDED_DEADLOCK_RECOVERY_ENABLED=True`. |

---

## 2. EDMC Proposal, 32-Bit Epochs, Sequence Width & Component Lifecycle

### 2.1 Normalized Progress Lattice `{-1, 0, +1}` and `FSM_SERVING -> +1`
Preserve legacy `AMV.compute_proposal(mt)` untouched; Stage 2C-4 `AMV.compute_normalized_proposal()` maps `FSM_REACHING -> +1`, `FSM_SERVING -> +1` (**unconditionally immune** to `pause_rank` & deadlock), `FSM_DEADLOCK -> 0`, and `{FSM_ASSIGNMENT, FSM_IDLE, FSM_PATROL, FSM_HOMING} -> -1`.

### 2.2 Semilattice Merge & Complete Candidate Tuple `(avail_q10, amv_id, task_id)`
Candidate identity is the bound 3-tuple $\texttt{cand} = (\texttt{avail\_q10},\; \texttt{amv\_id},\; \texttt{task\_id})$ (`SENTINEL_CAND = (1023, 31, 511)`), ordered lexicographically via `min`. Same-epoch frames fold `(max, |, |, min, |)`.

### 2.3 Exact 32-Bit Lamport Epoch Representation & Overflow Protection
- **`epoch_seq`:** 32-bit unsigned (`0 .. 4,294,967,295`, `MAX_EDMC_EPOCH_SEQ = 0xFFFFFFFF`), paired with `4`-bit `initiator_id` (`0..15`). `_highest_edmc_seq_seen` persists across isolation, recovery, completion, and flaps.
- **Fail-Closed Overflow Policy:** If `max(cur_seq, _highest_edmc_seq_seen) + 1 > MAX_EDMC_EPOCH_SEQ`: AMV transitions to `edmc_lifecycle_state = "OVERFLOW_DISABLED"`, `edmc_epoch_overflowed = True`, `edmc_active = False`, clears all accumulators/`pending_pause_ranks`/`_dirty_pending_neighbors`, logs `edmc_epoch_overflow_drops += 1`, and uses strictly local `DEADLOCK_TIMEOUT = 30` recovery.

### 2.4 Coordination Sequence (`coord_seq`) Audit & Exact Before/After Arithmetic
Inspecting Stage 2C-3 (`simulation.py:1751-1886, 2068`) vs Stage 2C-4:
- **Stage 2C-3 Baseline Sequence Field:** One `16`-bit payload field (`coord_seq: 16 bits`), shared by 1-hop `origin == env.sender_id` (`hop_count == 0`).
- **Stage 2C-4 Dual Sequence Fields:** Replaces that `16`-bit `coord_seq` with two independent 32-bit unsigned fields (`1 .. 4,294,967,295`): immutable `origin_coord_seq` (`32 bits`) and per-hop `sender_coord_seq` (`32 bits`):
  $$\text{Net sequence bit-width increase} = (32 + 32) - 16 = \mathbf{+48\text{ bits}}$$
  *(+16 bits to widen origin stream `16 -> 32`, plus +32 bits for the dedicated per-hop `sender_coord_seq` stream; common `MessageEnvelope (64b)` + HMAC (`256b`) handle hop `sender_id`, hop TX `created_at`, and `expires_at` with zero duplication, while payload carries immutable `origin_id (4b)` + `origin_created_at (12b)`.)* Both 32-bit sequence counters persist and fail closed into `"OVERFLOW_DISABLED"` at `2^32 - 1` (`Sec 6`). Stage 2C-3 message types remain 100% untouched.

### 2.5 Explicit Component Membership Lifecycle (`edmc_lifecycle_state`)

**[REVISION CLOSING CORRECTION 1]:** `amv._prev_edmc_component` is owned and mutated **exclusively** inside Section 10.1 Step 1 **only AFTER** `prev_comp` is captured and `comp_changed`, `joined`, and `left` are completely evaluated.

**Closed 7-State Component Lifecycle Model (Every Status Defined Here Matches Section 10.1 Verbatim):**

| Lifecycle State (`edmc_lifecycle_state`) | Invariant on State Entry / Residence | Valid Outgoing Transitions & Trigger Conditions |
| :--- | :--- | :--- |
| **`1. IDLE_INACTIVE`** *(initial state at `t=0`)* | `edmc_active = False`, empty component history or settled `\|C\| >= 2` with no active round, empty `_dirty_pending_neighbors`, empty `pending_pause_ranks`. | -> `CLOSED_INELIGIBLE` if `len(cur_comp) < 2`; -> `ACTIVE` if `len(cur_comp) >= 2` and (`local_start` in `FSM_DEADLOCK` after cooldown, OR valid external `e_msg > current_edmc_epoch` adopted). |
| **`2. ACTIVE`** *(epoch running)* | `edmc_active = True`, `len(cur_comp) >= 2`, `current_edmc_epoch > (0, -1)`, accumulators track `cur_comp`. | -> `INVALIDATED_PENDING_REINIT` on `cur_comp != prev_comp` with `len(cur_comp) >= 2` and empty `joined`; -> `MERGE_COOLDOWN_ELIGIBLE` if `cur_comp != prev_comp` has non-empty `joined` & `len(cur_comp) >= 2`; -> `CLOSED_INELIGIBLE` if `len(cur_comp) < 2`; -> `IDLE_INACTIVE` on local recovery exit (`DEADLOCK_TIMEOUT=30`/victim/complete); -> `OVERFLOW_DISABLED` on 32b overflow. **Higher valid same-mask epoch `can_adopt_edmc_epoch` replaces active round via `adopt_edmc_epoch`.** |
| **`3. INVALIDATED_PENDING_REINIT`** *(pure shrink remaining eligible, e.g. `3 -> 2`)* | Entry clears old `edmc_M/W/U/cand`, `contrib_mask = 0`, `edmc_pause_sent`, `edmc_periodic_tx_rounds = 0`, `_dirty_pending_neighbors.clear()`, `_tx_admission_feedback_queue.clear()`, `_pending_edmc_relay_queue.clear()`, **`pending_pause_ranks.clear()`**, bumps `_dirty_gen += 1`, updates `last_component_loss_ts` if `left` non-empty, sets `edmc_status = "invalidated_comp_change"`, `edmc_active = False`, `topology_settled = False`, and bumps `_bump_edmc_epoch_floor()`. **Inbound epoch adoption is `False` before cleanup finishes.** | Immediately transitions to **`REINIT_ELIGIBLE`** once cleanup completes in Step 1 of the same timestep. |
| **`4. REINIT_ELIGIBLE`** *(clean `>=2`-node shrink ready for fresh epoch)* | `edmc_active = False`, `len(cur_comp) >= 2`, old state wiped, epoch floor bumped, `topology_settled = False`. | -> **`ACTIVE`** immediately if `fsm_state == FSM_DEADLOCK` (opens fresh epoch, marks dirty); OR -> **`ACTIVE`** in Step 3 without originating a competing epoch if `can_adopt_edmc_epoch == True` (exact shrunk mask & `epoch_started_at >= last_component_loss_ts`). |
| **`5. MERGE_COOLDOWN_ELIGIBLE`** *(growth/merge `1 -> 2` or join `2 -> 3`)* | Same complete wipe & floor bump (`last_component_loss_ts` also updated if `left` non-empty), `edmc_last_closed_ts = t` anti-flap timestamp recorded. | -> **`ACTIVE`** for local origination only once `(t - edmc_last_closed_ts) >= EDMC_MIN_EPOCH_INTERVAL (3)` & `fsm_state == FSM_DEADLOCK`; OR -> **`ACTIVE`** in Step 3 on valid post-merge peer epoch passing `can_adopt_edmc_epoch` (matching merged `epoch_comp_mask`, `>= last_component_loss_ts`, avoiding competing epochs). |
| **`6. CLOSED_INELIGIBLE`** (`\|cur_comp\| < 2`, e.g. `2 -> 1`)* | Same complete wipe (`_dirty_pending_neighbors`, `_tx_admission_feedback_queue`, `pending_pause_ranks`, relays, floor bump, `last_component_loss_ts`), `edmc_active = False`, `edmc_last_closed_ts = t`, `edmc_status = "closed_ineligible"`. Applies regardless of `get_discovery_isolation_state(t)`. **`can_adopt_edmc_epoch` unconditionally returns `False`.** | Transitions to **`MERGE_COOLDOWN_ELIGIBLE`** ONLY after fresh 1-hop reciprocal discovery (`obs_age <= 4`, `4`-streak + `EWMA >= 0.55`) grows `len(cur_comp) >= 2` — never via inbound `"edmc"`. |
| *(Terminal)* **`7. OVERFLOW_DISABLED`** | `32b` epoch or `coord_seq` overflow reached; `edmc_active = False`, `edmc_status = "overflow_disabled"`, all queues cleared. | Absorbing (`local DEADLOCK_TIMEOUT=30` only). |

---

## 3. Multi-Hop Origin Identity, Role Separation, Self-Echo Handling & Message UID

- **Three Strictly Distinct Protocol Identities (`NEVER Interchangeable`):**
  1. **`epoch_initiator_id` (`4b`, immutable payload field):** The AMV that opened the active EDMC epoch `(epoch_seq, epoch_initiator_id)` at `epoch_started_at` (`12b`) for component bitmask **`epoch_comp_mask` (`16b`)**. Relays and adopting participants preserve `(epoch_seq, epoch_initiator_id, epoch_started_at, epoch_comp_mask)` unchanged; no relay may impersonate or overwrite `epoch_initiator_id`.
  2. **`origin_id` (`4b`, immutable payload field):** The AMV whose local state snapshot `(p, w, u, cand)` is carried in this message, created at `origin_created_at` (`12b`) with sequence `origin_coord_seq` (`32b`). Each participant originates its own state (`origin_id == sender_id`, `hop_count == 0`) under the shared `epoch_initiator_id`.
  3. **`MessageEnvelope.sender_id` (`4b`, hop-mutable envelope field):** Immediate 1-hop transmitter forwarding the frame (`created_at` hop TX timestep, per-hop `sender_coord_seq` `32b`, `hop_count` `4b`). Validated strictly against `local_component_1hop_fresh()` and link sequence watermark `_last_sender_seq_rx[(sender_id, mtype)]`.
- **Additional Field for Pre-Shrink/Pre-Merge Component Guard:** **`epoch_comp_mask` (`16b` unsigned bitmask, bits `0..MAX_AMV_ID`)** is carried in both `"edmc"` and `"pause_rank"` payloads alongside `(epoch_seq, epoch_initiator_id, epoch_started_at)` so a `1`-step-skewed neighbor operating on a pre-shrink or pre-merge component cannot hijack a peer's updated component (`Sec 10.2`).
- **UID Scope & Self-Echo (`AMV 0 -> 1 -> 2 -> 0`):** Composite `msg_uid = (mtype, origin_id, origin_coord_seq, epoch_seq, epoch_initiator_id)` is recorded in `_seen_logical_coord_uids` immediately upon origin descriptor creation (`make_*_origin_descriptor` / `make_pause_rank_descriptor`).
  - `_last_sender_seq_rx[(sender_id, mtype)]` is validated cleanly on every fresh reciprocal hop so cyclic echoes never desync neighbor link watermarks.
  - `origin_id < 0 or >= N_AMVS` -> `schema_invalid_drops += 1`. `origin_id == self and hop_count == 0` -> `invalid_ownership_drops += 1`.
  - `origin_id == self and hop_count >= 1`: if `msg_epoch < current_edmc_epoch` -> `edmc_stale_epoch_drops += 1`; else if `msg_uid in _seen_logical_coord_uids` -> **`self_echo_suppressed += 1`** (suppresses re-merge, **never** forwards again, **never** marks schema-invalid!); else -> `anomalous_self_origin_drops += 1`.
  - `origin_id != self` unseen `msg_uid` executes `can_adopt_edmc_epoch()` / `merge_edmc_message()` (`Sec 10.2`), updates watermarks strictly after validation passes, and pushes relays (`Sec 9.2`).

---

## 4–6. Discovery, Fresh Reciprocity, Path Masks & Exact Packet Budgets

*(Preserved 100% consistent with prior revisions + `+16b` `epoch_comp_mask` budget update:)*
- **`get_discovery_isolation_state(t)`:** `NO_PEERS_DISCOVERED_IN_GRACE (<=12)`, `DISCOVERY_INCONCLUSIVE (>12, shortcut solo exit FORBIDDEN <30)`, `COMPONENT_PEER_KNOWN`, `POST_DISCOVERY_COMM_ISOLATED`.
- **Fresh Reciprocity:** `telemetry` carries `fresh_heard_mask (16b)` (`REACHABLE` `< 8` silence only) + `fresh_obs_age (16x4b = 64b)`. Requires `REACHABLE`, `inbound_silence < 8`, `obs_age_sender <= 4`, `carrier_age <= 12/14`, and `effective_obs_age = carrier_age + obs_age_sender <= 13/15` (`t=10->17->18` rejected). `SUSPECT` stays diagnostic-only.
- **3-Hop Path Mask:** `0b1100 -> 0b1110 -> 0b1111`; receiver checks `(wire_mask & (1<<self)) == 0` before setting own bit.
- **Exact Serialized Budgets (Zero Envelope Duplication; `EDMC_MSG_BITS = PAUSE_RANK_MSG_BITS = 528`):**
  - `"telemetry"` ext: `320b (Env+HMAC) + 160b + 120b (mask/64b-ages/36b-epoch/ctrl) + 260b (5x52b)` = **`860b <= TELEMETRY_REACH_MSG_BITS = 896b`** (`t_ser = 373.33 ms`, `t_prop = 409.00 ms`, `t_proc = 10.00 ms` -> $L_{\text{tel}} = \lceil 792.33/100 \rceil = \mathbf{8}$ @ `J=0`, $\lceil 992.33/100 \rceil = \mathbf{10}$ @ `J=200 <= TTL=10`).
  - `"edmc"`: `320b + 177b payload (incl. +48b seq delta) + 16b (epoch_comp_mask)` = **`513b <= EDMC_MSG_BITS = 528b`** (`t_ser(528b) = 220.00 ms`, base `639.00 ms` -> $L_{\text{ctrl}} = \mathbf{7}$ @ `J=0`, $\mathbf{9}$ @ `J=200 < TTL=10`; zero change to $L_{\text{ctrl}}$!).
  - `"pause_rank"`: `320b + 163b payload (incl. +48b seq delta) + 16b (epoch_comp_mask)` = **`499b <= PAUSE_RANK_MSG_BITS = 528b`** ($L_{\text{ctrl}} = \mathbf{7}$ @ `J=0`, $\mathbf{9}$ @ `J=200 < TTL=10`).

---

## 7. Reconciled Discovery & Settling Timelines, `DEADLOCK_TIMEOUT` Interaction & Timing Matrix

**[REVISION 7 BLOCKER A — Exact From-Code Derivation With Zero Overlap]:**

### 7.1 From-Code Causal Reconstruction & Disjoint Definitions (`T_discover_recip` vs `T_settle_dwell` vs `T_topology_settled`)

Inspecting `config.py:182,268,375-394`, `main.py:516,580-624,1380-1388`, `simulation.py:1003,1200-1215`, and `comms.py:504-529`:
- **Simulation loop causality within timestep $t \ge 1$ (`main.py:516-1531`):**
  1. Top of step $t$: EDMC & decentralized coordination (`L620`) + `_dispatch_coord_outbound` (`L623`) + `deadlock_ticks` increment/timeout (`L581-613`).
  2. End of step $t$: `Step 12d` runs `_broadcast_telemetry_for_step(t)` (`L1381`, `TELEMETRY_INTERVAL_STEPS = 1`) **before** `_ingest_telemetry_for_step(t)` (`L1382`), followed by `Step 12e` `step_reachability_monitor(t)` (`L1386`).
  - Because broadcast precedes ingest at `12d`, telemetry generated at step `1` arrives at `12d` of $1 + L_{\text{tel}}$; a 1-hop receiver (`state="REACHABLE"` immediately on first receipt at `simulation.py:1204`) waits `1` step to rebroadcast its updated `fresh_heard_mask` at $2 + L_{\text{tel}}$, which arrives back at $t_{\text{1hop, recip}} = 2 + 2 L_{\text{tel}}$ (`18` @ `J=0, L_tel=8`; `22` @ `J=200, L_tel=10`).
  - Each subsequent hop adds $1_{\text{gen-before-ingest}} + (Q_{\text{RR}}(N) - 1)\Delta_{\text{tel}} + L_{\text{tel}}$ where $Q_{\text{RR}}(N) = \lceil (N-1)/5 \rceil$ is the `5`-entry RR export cycle (`Delta_tel = 1`). Furthermore, updates computed during `Step 12d/e` of step $t$ first become visible to `step_async_edmc_for_amv` at the **top of timestep $t + 1$**.

**Two Unambiguous, Non-Overlapping Quantities (Zero Double-Counting):**
1. **`T_discover_recip(N, J)` — Worst-Case Reciprocal Discovery Horizon (`Dwell NOT Included`):**
   $$T_{\text{discover\_recip}}(N, J) = \big(2 + 2L_{\text{tel}}(J)\big) + (N - 2)\Big(1 + \big(\lceil (N-1)/5 \rceil - 1\big)\Delta_{\text{tel}} + L_{\text{tel}}(J)\Big)$$
   *(Assumptions: static component connected from `t=1`, $d \le 600\text{ m}$, $c \ge 1467\text{ m/s}$, 0 telemetry loss/congestion; if late joins or drops delay discovery beyond this horizon, `last_topology_instability_ts` resets dynamically to `t_actual_discovery`.)*
   - **`J = 0 ms` (`L_tel = 8`):** `N=5` ($Q_{\text{RR}}=1$) = **`45`**; `N=10` ($Q_{\text{RR}}=2$) = **`98`**; `N=16` ($Q_{\text{RR}}=3$) = **`172`**.
   - **`J = 200 ms` (`L_tel = 10`):** `N=5` = **`55`**; `N=10` = **`118`**; `N=16` = **`204`**.
   *(Special 1-hop clique note: first pairwise 1-hop reciprocal evidence in $K_5$ finishes at `t = 18` [`J=0`] / `22` [`J=200`], while conservative predicate `C1` enforces the deployment floor `T_discover_recip(N_AMVS)` before starting the qualifying dwell.)*
2. **`T_settle_dwell(N)` — Pure Uninterrupted Stability Dwell (`Disjoint From Discovery`):**
   $$T_{\text{settle\_dwell}}(N) = \texttt{REACHABILITY\_SUSPECT\_STEPS}(8) + \lceil (N-1)/5 \rceil \cdot \Delta_{\text{tel}}(1) + L_{\text{tel, max}}(10) = \mathbf{19}\;(N=5),\;\mathbf{20}\;(N=10),\;\mathbf{21}\;(N=16)$$
3. **`T_topology_settled(N, J)` — Earliest `topology_settled = True` (`Step 12e`, Includes Non-Overlapping Dwell):**
   Because `C1` starts the qualifying `T_settle_dwell` clock strictly **after** `T_discover_recip(N, J)` (no overlap `[18..45]`!):
   $$T_{\text{topology\_settled}}(N, J) = T_{\text{discover\_recip}}(N, J) + T_{\text{settle\_dwell}}(N), \qquad t_{\text{EDMC\_settled\_ready}}(N, J) = T_{\text{topology\_settled}}(N, J) + 1$$
   At `t_enter >= t_EDMC_settled_ready`, EDMC receives the **full 30-step deadlock budget** with settled $\hat{D}_{\text{safe}, i}$. Before `t_EDMC_settled_ready`, `topology_settled == False` enforces conservative fallback $\hat{D}_{\text{safe}, i} = N - 1$, and **`deadlock_ticks` increments uninterruptedly from exact `FSM_DEADLOCK` entry (`main.py:581-613`)** (`timeout` fires at `deadlock_ticks == 31`).

**Explicit Discovery-to-Settling Event Timelines (`J = 0 ms` / `J = 200 ms`):**

| Deployment Size ($N$) | First Possible Reciprocal Evidence (1-Hop vs Worst-Case `N-1`-Hop `T_discover_recip`) | Start of Uninterrupted `T_settle_dwell` (`0` overlap) | `T_settle_dwell(N)` (steps) | Earliest `topology_settled = True` (`Step 12e`) `T_topology_settled` | Earliest Deadlock Entry `t_enter` With Full `30`-Step EDMC Budget |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **`N = 5`** | `t = 18` (`K_5` 1-hop) / **`45`** (`T_discover_recip`, `J=0`) — [`22` / **`55`** @ `J=200`] | **`45`** / [`55`] | **`19`** | **`64`** (`45+19`) / [`74` (`55+19`)] | **`t_enter = 65`** / [`75`] |
| **`N = 10`** | `t = 18` (1-hop) / **`98`** (`T_discover_recip`, `J=0`) — [`22` / **`118`** @ `J=200`] | **`98`** / [`118`] | **`20`** | **`118`** (`98+20`) / [`138` (`118+20`)] | **`t_enter = 119`** / [`139`] |
| **`N = 16`** | `t = 18` (1-hop) / **`172`** (`T_discover_recip`, `J=0`) — [`22` / **`204`** @ `J=200`] | **`172`** / [`204`] | **`21`** | **`193`** (`172+21`) / [`225` (`204+21`)] | **`t_enter = 194`** / [`226`] |

### 7.2 Re-Evaluated Scenario Outcomes (Including Exact Early-Deadlock & Partial-Budget Examples)

| Scenario (Exact `t_enter`, `J=0` unless noted) | `topology_settled` & $\hat{D}_{\text{safe}, i}$ at `t_enter` | Exact Timeout Step (`deadlock_ticks == 31`) | Budget Left Once Settled vs EDMC Need | Can EDMC Finish Before Timeout? | Governing Outcome |
| :--- | :--- | :---: | :--- | :---: | :--- |
| **1a. `N=5` Clique $K_5$ (`t_enter >= 65`, pre-settled)** | `True` at `t=64`; EDMC sees `D_hat = 1` at `t=65`. | `t_enter + 31` (`t=96` for `65`) | **Full `30` steps** vs `21..30` (`J=0`) or `27` (`J=200 @ t>=75`). | **Yes** (strictly if `k_blk <= 9` @ `J=0`, or `<=3` @ `J=200`). | EDMC victim pause or release if `<=30`; else self-only timeout. |
| **1b. `N=5` $K_5$ Early (`t_enter = 5`, during grace)** | `False` (`<45` & `<64`), `D_hat = 4`. | **`t = 36`** | `0` steps (`t=36` occurs **before** `T_discover=45` & `T_settled=64`!). | **NO** | `DEADLOCK_TIMEOUT=30` fires at `t=36` -> unilateral release. |
| **1c. `N=5` $K_5$ Early (`t_enter = 20`)** | `False`, `D_hat = 4` (`T_EDMC >= 84`). | **`t = 51`** | `0` steps (`t=51 < T_settled=64`!). | **NO** | `DEADLOCK_TIMEOUT=30` fires at `t=51` before settling! |
| **1d. `N=5` $K_5$ Partial (`t_enter = 45` at `T_disc`)** | `False` until Step `12e` of `64`; EDMC sees settled `D_hat=1` at `t=65` (`deadlock_ticks=20` already spent!). | **`t = 76`** | Only **`11` steps remain** (`[65..76)`) << `21` steps needed! | **NO** | **Partial budget exhausted** -> `DEADLOCK_TIMEOUT=30` at `t=76`. |
| **1e. `N=5` $K_5$ Partial Marginal (`t_enter = 56`, `J=0`)** | Sees `D_hat=1` at `t=65` (`deadlock_ticks=9`). | **`t = 87`** | **`22` steps remain (`[65..87)`)** >= `21` (`k_blk=0, 0 retries`). | **Yes (`k_blk <= 1` only)**; any `>=2` fails! | Completes only under near-ideal channel; else timeout `t=87`. |
| **2. `N=5` Star $S_5$ / Line $P_5$ (`t_enter >= 65` or early)** | Pre-settled (`>=65`): Center `2`, Leaf/Line `4` (`fallback 4`). | `t_enter + 31` | Full `30` (if `>=65`) << `42..120` needed. | **NO** | `DEADLOCK_TIMEOUT=30` always supersedes -> self-only release. |
| **3. `N=10` Dual-$K_5$ (`t_enter = 80 < 118` vs `t_enter >= 119`)** | `t=80`: `False` (`D_hat=9`, timeout **`t=111 < 118`**); `t>=119`: `D_hat=4/6` (`84..180`). | `111` / `t_enter + 31` | `0` (at `80`) / Full `30` (`>=119`) << `84..180`. | **NO** | `DEADLOCK_TIMEOUT=30` always supersedes -> self-only release. |
| **4. `N=16` $4\times 4$ Grid (`t_enter = 150 < 193` vs `t_enter >= 194`)** | `t=150`: `False` (`D_hat=15`, timeout **`t=181 < 193`**); `t>=194`: `D_hat=8/10/12` (`168..360`). | `181` / `t_enter + 31` | `0` (at `150`) / Full `30` (`>=194`) << `168..360`. | **NO** | `DEADLOCK_TIMEOUT=30` always supersedes -> self-only release. |
| **5. Solo / Never-Discovering AMV (`t_enter >= 1`)** | `NO_PEERS_DISCOVERED_IN_GRACE` (`<=12`) -> `DISCOVERY_INCONCLUSIVE` (`>12`), `|C|=1`, `CLOSED_INELIGIBLE`. | `t_enter + 31` | EDMC disabled (`<2` peers). | **NO** | Shortcuts forbidden `<30`; exits at `deadlock_ticks==31`. |
| **6. Known Peers Turn `UNREACHABLE` During Discovery** | `COMPONENT_PEER_KNOWN` -> `POST_DISCOVERY_COMM_ISOLATED` or shrink (`topology_settled=False`). | `t_enter + 31` | Resets `last_topology_instability_ts = t` (`D_hat=N-1`). | **NO** | Isolation exit (`|C|<2`) or `DEADLOCK_TIMEOUT=30`. |

### 7.3 Explicit Retry-Mechanism Separation & Exact Timing Equations (`528b` EDMC & Pause-Rank)

Stage 2C-4 separates **three strictly distinct TX mechanisms** (`NEVER` conflated):
1. **Mandatory Dirty Unicast TX (`_dirty_pending_neighbors`, `Sec 9.2`):** Initial wait = `0` steps (first TX step `t` w/ `edmc_last_tx_ts < t`); retry cadence on blocked admission (`TxAdmissionFeedback.accepted == False`) = **`1` step** (`L_ctrl + 3` **never** applies here); unbounded attempt count stopping on 5 exact rules (`Sec 9.2`). Each blocked admission step adds `+1` (`+k_blk` cumulative); sustained congestion `>=5` or sustained TX rejection has **no finite completion guarantee** and exits via `DEADLOCK_TIMEOUT = 30`.
2. **Periodic EDMC Retransmission (`R_tx_actual = 2, Delta = 3`):** Executes **only** when `_dirty_pending_neighbors` is empty (`Sec 10.1 Step 4`). Only this mechanism adds `Delta = +3` steps when backup #1 at `t + 3` lands after in-flight loss (`S_hop_per = L_ctrl + 3`).
3. **Bounded Multi-Hop Relay Forwarding (`_pending_edmc_relay_queue`, `maxlen = 32` msgs):** Single-shot **best-effort** (`0` artificial delay up to `MAX_EDMC_RELAYS_PER_STEP = max(4, N)` per step; zero dirty retries, zero periodic rebroadcasts). Relays dropped by congestion `>=5`, queue eviction (`32`), TTL expiry, or Bernoulli loss are never retransmitted and never complete `contrib_mask`.

- **Channel Baseline (`comms.py:328-529`, `528b`, `600m`, `1467m/s`, `2400bps`, `TIMESTEP_DURATION_MS = 100`):** $t_{\text{prop}}^{\max} = 409.00\text{ ms}$, $t_{\text{ser}}(528b) = 220.00\text{ ms}$, $t_{\text{proc}} = 10.00\text{ ms}$ -> base `639.00 ms`. **$L_{\text{ctrl}}(0) = \mathbf{7}$ steps**; **$L_{\text{ctrl}}(200) = \mathbf{9}$ steps** (`TTL = 10`; link `K_phy` synchronous `0` steps).
- **Regime Equations ($\hat{D} = \hat{D}_{\text{safe}, i}(t)$):**
  - *Ideal Nominal:* $T_{\text{EDMC, nom}} = 3\hat{D} L_{\text{ctrl}}$ (`K_5 @ J=0: 21`; `J=200: 27`).
  - *Mandatory Dirty `1`-Step TX Retries ($k_{\text{blk}} \ge 1$):* $T_{\text{EDMC, dirty}}(k_{\text{blk}}) = 3\hat{D} L_{\text{ctrl}} + k_{\text{blk}}$.
  - *Periodic Backup ($S_{\text{hop, per}} = L_{\text{ctrl}} + 3$):* $T_{\text{EDMC, mixed}} = 2\hat{D}(L_{\text{ctrl}}+3) + \hat{D}L_{\text{ctrl}}$, $T_{\text{EDMC, full\_per}} = 3\hat{D}(L_{\text{ctrl}}+3)$.
  - *Sustained Loss / Congestion `>=5` / Relay Eviction:* **Strictly best-effort (no finite guarantee)**; `DEADLOCK_TIMEOUT = 30` provides bounded self-release.

### 7.4 Fully Recalculated Timing Matrix (`t_enter >= T_topology_settled + 1` for Full Budget; `J=0: L=7, S_per=10`; `J=200: L=9, S_per=12`)

| Graph & Role (Pre-Settled `t_enter >= t_EDMC_settled_ready`) | Earliest `t_enter` (`J=0` / `200`) | Offline $D_{\text{graph}}$ | Local $e_i$ | $\hat{D}_{\text{safe}, i}$ | $J$ (ms) | $T_{\text{EDMC, nom}}$ | $T_{\text{EDMC, dirty}}$ (`+k_blk`) | $T_{\text{EDMC, periodic}}$ (mixed / full) | Outcome vs `DEADLOCK_TIMEOUT=30` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`N=5` Clique $K_5$** | `65` / `75` | `1` | `1` | **`1`** *(verified)* | `0` | **`21`** (`14+7`) | **`21+k_blk`** (`22` @ `1`, `30` @ `9`) | **`27` / `30`** | **Completes `<= 30` iff `k_blk <= 9` (or per. <=30); else timeout `30`!** |
| **`N=5` Clique $K_5$** | `65` / `75` | `1` | `1` | **`1`** *(verified)* | `200` | **`27`** (`18+9`) | **`27+k_blk`** (`30` @ `3`, `>30` if `>=4`) | **`33` / `36`** (`>30`) | Nominal `27` (or `k_blk<=3`) `<=30`; **periodic / `k_blk>=4` hits timeout `30`!** |
| **`N=5` Star $S_5$ — Center** | `65` / `75` | `2` | `1` | **`2`** *(fallback `4`)* | `0` / `200` | **`42`** / `54` | **`42+k`** / `54+k` | **`54/60`** / `66/72` | **`>= 42 > 30` -> always exits via `DEADLOCK_TIMEOUT=30`!** |
| **`N=5` Star $S_5$ — Leaf / Line $P_5$** | `65` / `75` | `2 / 4` | `2..4` | **`4`** | `0` / `200` | **`84`** / `108` | **`84+k`** / `108+k` | **`108/120`** / `132/144` | **`>> 30` -> `DEADLOCK_TIMEOUT=30` always supersedes!** |
| **`N=10` Dual-$K_5$ + Bridge** | `119` / `139` | `3` | `2 / 3` | **`4 / 6`** *(fallback `9`)* | `0` | **`84` / `126`** | **`84+k` / `126+k`** | **`108..180`** | **`>> 30` -> `DEADLOCK_TIMEOUT=30` always supersedes!** |
| **`N=16` $4\times 4$ Grid** | `194` / `226` | `6` | `4..6` | **`8 / 10 / 12`** *(fallback `15`)* | `0` | **`168..252`** | **`168+k..252+k`** | **`216..360`** | **`>> 30` -> `DEADLOCK_TIMEOUT=30` always supersedes!** |

---

## 8. Topology Settling (`topology_settled = True`) and Local Completeness Evidence

**[REVISION 6 CORRECTION 3 — Explicit Answers to Q1–Q10 without Global-Completeness Overclaiming]:**

### 8.1 Exact Runtime Information Available vs. Fundamental Completeness Limit (Q1–Q2)
1. **What AMV `i` actually sees locally (`reach_table` + `telemetry`):**
   - `neighbor_reachability[j]` (`simulation.py:1172-1363`): 1-hop `state` (`REACHABLE` / `SUSPECT` / `UNREACHABLE`), `inbound_silence`, `quality_ewma`, `recovery_streak`.
   - Accepted `telemetry` frames: sender's 1-hop `fresh_heard_mask (16b)` + `fresh_obs_age (16x4b)` (strictly 1-hop neighbors directly heard *by* sender) and up to **`5` RR-scheduled `reach_vector` entries** `(dest_id, hop_count, path_mask, origin_ts, origin_seq)`.
   - Local `reach_table[dest]`: one loop-free discovered path per reachable `dest_id`. **AMV `i` has ZERO visibility into absent links, global `N_AMVS` live health, or silent out-of-range/blackout nodes.**
2. **Fundamental Limit — Can telemetry locally prove zero undiscovered peers exist in the true connected component?**
   - **Verified Full Clique ($K_m$ over `C_coord`) -> Pairwise adjacency inside `C_coord` IS locally verifiable (`is_verified_clique = True`):** AMV `i` directly observes every `j in C_coord \ {i}` as `1`-hop `"REACHABLE"` (`obs_age <= 4`) AND receives fresh `fresh_heard_mask` from EVERY `j in C_coord \ {i}` showing bits for all `C_coord \ {j}` and zero external bits `not in C_coord`. Still, this **cannot prove global absence of completely silent or out-of-range peers** whose packets never reached any member of `C_coord`.
   - **General Multi-Hop Topology ($S_5, P_5, N=10, N=16$) -> NO:** Because `reach_vector` transmits at most `5` RR entries per frame, hides non-shortest paths, and loses packets stochastically, **Stage 2C-4 telemetry CANNOT locally prove membership completeness in arbitrary multi-hop graphs.** `topology_settled = True` MUST NOT be equated with "proven full component membership"; outside a verified clique it means strictly **local observation quiescence & bounded frontier consistency**.

### 8.2 Exact Boolean Criteria & State Transitions for `topology_settled` (`C1–C5`)
Let $T_{\text{disc}} = T_{\text{discover\_recip}}(N_{\text{AMVS}}, J_{\max})$ (`45 / 98 / 172` @ `J=0`, `55 / 118 / 204` @ `J=200`) and $T_{\text{settle\_dwell}}(N_{\text{AMVS}}) = 19 / 20 / 21$ (explicitly disjoint!).

`topology_settled(i, t) == True` **IFF ALL FIVE predicates hold continuously:**
1. **`C1` (Disjoint Discovery Horizon + Full Dwell):** `t >= T_disc + T_settle_dwell` (`= T_topology_settled`: `64 / 118 / 193` @ `J=0`, `74 / 138 / 225` @ `J=200`) **AND** `(t - max(last_topology_instability_ts, T_disc)) >= T_settle_dwell`.
2. **`C2` (Non-Trivial Reciprocal Component):** `get_discovery_isolation_state(t) == "COMPONENT_PEER_KNOWN"` AND `len(C_coord) >= 2`.
3. **`C3` (Zero Unresolved Link Instability or Stale Transit):** Every 1-hop peer in `C_coord` is `"REACHABLE"` (`inbound_silence < 8`, `effective_obs_age <= RECIPROCAL_EVIDENCE_MAX_AGE`, zero `"SUSPECT"` links!), AND every multi-hop `j in C_coord` uses a `"REACHABLE"` `next_hop` with remaining route freshness `>= TELEMETRY_INTERVAL_STEPS + L_tel_max`.
4. **`C4` (Unexplained-Frontier Closure):** No `"REACHABLE"` 1-hop peer `k in C_coord` advertises a bit `m not in C_coord` in its latest fresh `fresh_heard_mask`.
5. **`C5` (No Active Topology / Hop-Count Churn):** `C_coord`, `is_verified_clique`, and `{hop_count(j) : j in C_coord}` remained unchanged across the qualifying `T_settle_dwell` window.

**Exact Transitions (`False <-> True`):** `False -> True` iff `C1..C5` hold for the full `T_settle_dwell` after `T_disc` (zero streak bypass). **`True -> False` (Uncertain / `comp_changed`):** Resets `last_topology_instability_ts = t`, forces $\hat{D}_{\text{safe}} = N_{\text{AMVS}} - 1$, and aborts any `ACTIVE` optimistic epoch (`Sec 10.1 Step 1b`); recovery requires a fresh uninterrupted `T_settle_dwell`.

### 8.3 Conservative Fallback Guarantee & Topology Examples Audit (`T_topology_settled = 64 / 118 / 193` @ `J=0`)
Fallback **`D_hat_safe = N_AMVS - 1` whenever `topology_settled == False`** guarantees no unsettled node shrinks its confirmation horizon below global worst-case. Revisiting all 4 non-clique topologies confirms safety never rests on unprovable completeness claims:

| Topology Example (`T_disc` / `T_topology_settled` @ `J=0`) | Offline $D_{\text{graph}}$ | Direct 1-Hop vs. Inferred Local View | Can Telemetry Alone Justify "Globally Complete" `topology_settled=True`? | Local $\hat{D}_{\text{safe}, i}$ if Quiescent (`>= T_settled`) vs. Fallback (`N-1`) | Resulting $T_{\text{EDMC, nom}}$ (`J=0`) & Safety Consequence |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **1. Star $S_5$** (`45` / **`64`**) | `2` | **Center:** sees 4 direct peers (`e=1`), leaves lack siblings (`is_verified_clique=False`). **Leaf:** sees `0` (`hop 1`), 3 siblings via `reach_vector` (`hop 2`). | **Quiescent `C1..C5` only — NOT global completeness.** | Center: **`2`** (`N-1 = 4`); Leaf: **`4`** (`N-1 = 4`). | Center **`42` (`fallback 84`) `> 30`**; Leaf **`84` `>> 30`** -> **`DEADLOCK_TIMEOUT=30` supersedes under BOTH bounds!** |
| **2. Line $P_5$** (`45` / **`64`**) | `4` | Inner sees `e=2..3`; end nodes see hops `1..4` (`e=4`). | **Quiescent `C1..C5` only — NOT global completeness.** | **`4`** (fallback `N-1 = 4`). | **`84` `>> 30`** -> **`DEADLOCK_TIMEOUT=30` unconditionally supersedes!** |
| **3. `N=10` Dual-$K_5$ Bridge** (`98` / **`118`**) | `3` | Bridge sees local `K_5` + bridge (`1`) + remote `K_5` (`2`); leaves see remote (`3`). | **Quiescent `C1..C5` only — NOT global completeness.** | Bridge **`4`**, Leaf **`6`** (fallback `N-1 = 9`). | **`84 / 126` (`fallback 189`) `>> 30`** -> **`DEADLOCK_TIMEOUT=30` supersedes!** |
| **4. `N=16` $4\times 4$ Grid** (`172` / **`193`**) | `6` | Center `e=4`, Edge `e=5`, Corner `e=6` via multi-hop `5`-entry RR `reach_vector`. | **Quiescent `C1..C5` only — NOT global completeness.** | **`8 / 10 / 12`** (fallback `N-1 = 15`). | **`168..252` (`fallback 315`) `>> 30`** -> **`DEADLOCK_TIMEOUT=30` supersedes!** |

*(Only verified 1-hop full cliques $K_m$ certify $\hat{D}_{\text{safe}} = 1$ from pairwise mutual `fresh_heard_mask` checks, enabling `21..30`-step EDMC in $K_5$ (`J=0`); all 4 non-clique multi-hop examples above conservatively abort at `DEADLOCK_TIMEOUT = 30` under BOTH quiescent `2*e_local` AND `N-1` fallback, leaving cross-partition ownership fencing strictly to Stage 2C-5.)*

---

## 9–10. Dirty TX State Machine, Relay Queue Policy & EDMC Procedure

### 9.1 Local Candidate & State Transition Table (`(avail_q10, amv_id, task_id)`)
Preserves the complete 12-case transition table (`SENTINEL <-> cand`, `A -> B`, `tid` switch, `±25` avail drift, `u:0<->1`, `w:0<->1`, `p:-1->0/+1`) triggering `mark_mandatory_edmc_dirty` or epoch invalidation.

### 9.2 Complete Dirty-TX Admission Feedback Data Flow, Semantic Boundaries & Relay Queue Policy

**[REVISION 7 BLOCKER B — Complete Dispatcher -> AMV Feedback Contract]:**

1. **Exact End-to-End Dirty-TX Feedback Data Flow (Inspector Baseline: `main.py:171-228,615-624`, `consensus.py:15-33`, `comms.py:662-814`):**
   - **Step A (`mark_mandatory_edmc_dirty`):** When an epoch opens/adopts/local tuple changes, AMV increments `amv._dirty_gen += 1`, allocates next `origin_coord_seq`, records `amv._active_dirty_token = (tuple(current_edmc_epoch), int(origin_coord_seq), int(amv._dirty_gen))`, resets `amv._dirty_pending_neighbors = set(amv.local_component_1hop_fresh())`, and resets `amv.edmc_periodic_tx_rounds = 0`.
   - **Step B (`Step 4` Descriptor Emission inside `step_async_edmc_for_amv`):** After pruning `amv._dirty_pending_neighbors &= amv.local_component_1hop_fresh()`, for each remaining `dst in sorted(amv._dirty_pending_neighbors)`, AMV creates an individual unicast `OutboundMessageDescriptor` (`sender_id=amv.amv_id, target_id=dst, message_type="edmc", size_bits=528, ttl_steps=10`) with **local dispatcher token metadata** (`tx_feedback_meta = {"origin_amv_id": amv.amv_id, "target_id": dst, "message_type": "edmc", "epoch": tuple(current_edmc_epoch), "origin_coord_seq": int(seq), "dirty_gen": int(amv._dirty_gen)}`, strictly local to `main.py` -> `0` serialized wire bits!).
   - **Step C (`_dispatch_coord_outbound` at `main.py:623`):** Iterates sorted descriptors. For each dirty `"edmc"` descriptor targeting `dst`:
     - If `not comms.graph.has_edge(sender_id, dst)`: `ok = False` (explicitly produces failed admission feedback — never drops silent!).
     - Otherwise `ok = comms.send_message(sender_id, dst, payload, t, message_type="edmc", size_bits=528, ttl_steps=10)`.
     - Dispatcher constructs `TxAdmissionFeedback(origin_amv_id=sender_id, target_id=dst, message_type="edmc", epoch=epoch, origin_coord_seq=seq, dirty_gen=dirty_gen, accepted=bool(ok), dispatch_timestep=t)` and pushes it into `amv._tx_admission_feedback_queue`.
   - **Step D (`Step 0c` Processing inside `step_async_edmc_for_amv(..., t+1)`, strictly AFTER Step 1/1b invalidations & BEFORE Step 4 emissions!):**
     - `Step 1` (`comp_changed` / shrink / isolation), `Step 1b` (`topology_settled` unstable abort), `DEADLOCK_TIMEOUT=30` (`main.py:583`), and `mark_mandatory_edmc_dirty` ALL increment `amv._dirty_gen += 1`, clear `amv._dirty_pending_neighbors.clear()`, and clear `amv._tx_admission_feedback_queue.clear()`.
     - In `Step 0c` (`process_tx_admission_feedback(t)`), AMV drains `_tx_admission_feedback_queue`:
       - Matches **iff**: `amv.edmc_active`, `fb.origin_amv_id == amv.amv_id`, `fb.message_type == "edmc"`, `fb.epoch == tuple(amv.current_edmc_epoch)`, and `fb.dirty_gen == amv._dirty_gen` (if superseded by newer `dirty_gen` or wrong epoch -> ignored cleanly via `tx_feedback_stale_ignored += 1`, **never clearing a newer dirty update**!).
       - If matched and `fb.accepted == True`: removes **ONLY `fb.target_id`** from `amv._dirty_pending_neighbors` (if empty now, anchors `amv.edmc_last_periodic_tx_ts = fb.dispatch_timestep` so periodic backup #1 waits `Delta=3` -> `L_ctrl + 3`!).
       - If matched and `fb.accepted == False`: leaves `fb.target_id` inside `amv._dirty_pending_neighbors` -> `Step 4` of step `t+1` immediately emits a retry (`1`-step cadence, since `edmc_last_tx_ts (t) < t+1`).

2. **Four-Level Semantic Distinction (`comms.py:662-814`, ZERO False Equivalence):**

| Outcome Level | What `comms.send_message() == True` Establishes | What `send_message() == True` Does **NOT** Establish | How Stage 2C-4 Handles Failure Beyond Admission |
| :--- | :--- | :--- | :--- |
| **1. Local Channel Admission (`send_message == True`)** | Passed `has_edge`, `<5` congestion, `comms.py`'s synchronous 1-hop Bernoulli draw (`L702-725`), HMAC signing, `validate_envelope`, and append to `_message_queue` at `t`. | Does NOT mean recipient received, verified, accepted, or forwarded the packet (even 1-hop Bernoulli loss could fail post-admission in decoupled transports, and `comms.py` can still fail via TTL expiry / tampering / receiver drop). | **Dirty TX does NOT retry after `True`** (`dst` removed from `_dirty_pending_neighbors`); stops retrying at admission boundary. |
| **2. Immediate Neighbor Delivery & Acceptance** | **Not known to sender.** Packet sits in `_message_queue` `7..9+` steps and can expire (`t > expires_at`), fail barrier/epoch checks, hit a newly `SUSPECT` receiver, or suffer `SPOOF_MODE` tampering. | Sender receives zero link-layer ACK back from receiver (`comms.py` untouched). | **Periodic EDMC retransmission (`R_tx_actual=2, Delta=3`)** provides backup after admission (`+3` steps) without inventing link-layer ACKs. |
| **3. Multi-Hop Relay Propagation** | **Not known to origin.** Neighbor `dst` forwards unseen relays via `_pending_edmc_relay_queue` (`maxlen=32`) **single-shot best-effort** (no dirty/periodic relay retries). | Relay hops can drop via `>=5` congestion, Bernoulli loss, queue eviction (`32`), or TTL expiry with zero notification to `origin_id`. | Unreached remote peers do not merge or set their bits; strictly absorbed as missing progress. |
| **4. Component-Wide Contribution / Agreement** | **Not known from TX admission.** `send_message()==True` on all 1-hop links implies nothing about remote state aggregation. | Never authorizes Phase E `pause_rank` on its own. | **Receiver-side `contrib_mask == cur_comp_mask` completeness gate (`Sec 10.2`)** + `DEADLOCK_TIMEOUT=30` prevent unsafe agreement. |

3. **Hard Multi-Hop Relay Queue Policy (`_pending_edmc_relay_queue`, Strictly in Messages):**
   - `MAX_MANDATORY_DIRTY_SNAPSHOTS = 1`; `MAX_EDMC_RELAY_QUEUE_MSGS = 32` msgs; drain limit `MAX_EDMC_RELAYS_PER_STEP = max(4, N_AMVS)` (`16`).
   - Strict priority: **(1) Mandatory dirty (`prio 1`) > (2) Unicast `pause_rank` (`prio 1`) > (3) Periodic EDMC (`prio 2`) > (4) Relay EDMC (`prio 3`) > (5) `auction`/`cbba` (`prio 5/6`)**.
   - Before enqueue and on `comp_changed`/`DEADLOCK_TIMEOUT=30`, purge `msg_epoch < current_edmc_epoch` and `t > expires_at`; newer `origin_coord_seq` supersedes queued older frames for `(origin_id, mtype)`. Full `len==32` evicts ONLY oldest lowest-prio `"edmc"` relays (`edmc_relay_queue_overflow_drops += 1`).

### 10.1 Corrected Complete Pseudocode (`_prev_edmc_component`, Feedback Queue & Guarded Adoption)

```text
PROCEDURE step_async_edmc_for_amv(amv, edmc_msgs, pause_msgs, t):
  outbound = []
  if amv.energy <= 0.0 or amv.edmc_epoch_overflowed or amv.coord_seq_overflowed:
      amv.edmc_lifecycle_state = "OVERFLOW_DISABLED" if (amv.edmc_epoch_overflowed or amv.coord_seq_overflowed) else amv.edmc_lifecycle_state
      amv._tx_admission_feedback_queue.clear()
      return []

  (p_cur, w_cur, u_cur, cand_cur) = amv.compute_edmc_local_tuple(t)   # cand=(q10, id, tid)
  prev_comp = amv._prev_edmc_component                                # CAPTURE BEFORE UPDATE!
  cur_comp = frozenset(amv.local_component)
  comp_changed = (cur_comp != prev_comp)
  joined = cur_comp - prev_comp
  left = prev_comp - cur_comp

  # 1. Component-Change Lifecycle (INVALIDATED_PENDING_REINIT -> REINIT_ELIGIBLE; wipes queue & feedback!)
  if comp_changed:
      was_active = amv.edmc_active
      amv.last_component_change_ts = t
      amv.last_topology_instability_ts = t
      if left:
          amv.last_component_loss_ts = t                              # tracks departures for pre-incarnation guard!
      amv.coord_diagnostics["component_membership_changes"] += 1
      amv.invalidate_edmc_epoch_and_clear(t)   # wipes M/W/U/cand/contrib_mask/pause_sent/periodic_rounds/dirty_neighbors/_tx_feedback_queue/relays/pending_pause_ranks, bumps _dirty_gen & epoch floor
      if len(cur_comp) < 2:
          amv.edmc_active = False
          amv.edmc_last_closed_ts = t
          amv.edmc_status = "closed_ineligible"
          amv.edmc_lifecycle_state = "CLOSED_INELIGIBLE"
      else:
          amv.edmc_active = False
          amv.edmc_status = "invalidated_comp_change"
          if was_active and not joined:
              amv.edmc_lifecycle_state = "INVALIDATED_PENDING_REINIT"
              amv.edmc_lifecycle_state = "REINIT_ELIGIBLE"
          else:
              amv.edmc_last_closed_ts = t
              amv.edmc_lifecycle_state = "MERGE_COOLDOWN_ELIGIBLE"
      amv._prev_edmc_component = cur_comp                             # UPDATED STRICTLY AFTER evaluation!

  # 1b. Topology-Settled Evaluation & Uncertainty Invalidation (Sec 8.2)
  prev_settled = amv.topology_settled
  settled_now = amv.evaluate_topology_settled(t)                      # checks disjoint C1..C5
  if prev_settled and (not settled_now):
      amv.last_topology_instability_ts = t
      if amv.edmc_active and amv.edmc_bound_used < (config.N_AMVS - 1):
          amv.invalidate_edmc_epoch_and_clear(t)
          amv.edmc_status = "invalidated_topology_uncertain"
          amv.edmc_lifecycle_state = "MERGE_COOLDOWN_ELIGIBLE" if len(cur_comp) >= 2 else "CLOSED_INELIGIBLE"

  # 1c. Process Dispatcher TxAdmissionFeedback from Prior Step AFTER Invalidations (Blocker B)
  amv.process_tx_admission_feedback(t)   # matches active epoch & current _dirty_gen; True removes fb.target_id only!

  # 2. Epoch Opening / Local Transitions
  if amv.edmc_active:
      if local_drop_or_cand_invalidated(p_cur, w_cur, u_cur, cand_cur):
          if amv.try_advance_local_edmc_epoch(t, p_cur, w_cur, u_cur, cand_cur):
              amv.mark_mandatory_edmc_dirty(p_cur, w_cur, u_cur, cand_cur, t)
      elif local_monotonic_increase(p_cur, w_cur, u_cur, cand_cur):
          if amv.apply_local_edmc_monotonic_increase(p_cur, w_cur, u_cur, cand_cur, t):
              amv.mark_mandatory_edmc_dirty(p_cur, w_cur, u_cur, cand_cur, t)
  elif len(cur_comp) >= 2 and amv.fsm_state == FSM_DEADLOCK:
      can_open = (
          amv.edmc_lifecycle_state == "REINIT_ELIGIBLE"
          or (amv.edmc_lifecycle_state in ("IDLE_INACTIVE", "MERGE_COOLDOWN_ELIGIBLE")
              and (t - amv.edmc_last_closed_ts) >= EDMC_MIN_EPOCH_INTERVAL)
      )
      if can_open and amv.try_advance_local_edmc_epoch(t, p_cur, w_cur, u_cur, cand_cur):
          amv.edmc_lifecycle_state = "ACTIVE"
          amv.edmc_status = "epoch_opened"
          amv.mark_mandatory_edmc_dirty(p_cur, w_cur, u_cur, cand_cur, t)

  # 3. Inbound EDMC Processing with Hardened Epoch Adoption Guard (Blocker C: Sec 10.2)
  for msg in edmc_msgs:
      if int(msg.get("origin_id", -1)) == amv.amv_id:
          handle_self_origin_echo(amv, msg)   # checks epoch, _seen_logical_coord_uids -> self_echo_suppressed
          continue
      adopt_ok, verdict = can_adopt_edmc_epoch(amv, msg, cur_comp, t)   # read-only 10-step guard!
      if verdict == "stale_epoch":
          amv.coord_diagnostics["edmc_stale_epoch_drops"] += 1; continue
      if verdict in ("same_epoch_valid", "adopt_ok"):
          record_validated_edmc_watermarks(amv, msg)                    # updates _seen_logical_coord_uids & sender/origin seqs
          if verdict == "adopt_ok":
              adopt_edmc_epoch(amv, msg, t)                           # ACTIVE, preserves immutable initiator, wipes old buffers & marks dirty
          elif amv.edmc_active:
              amv.merge_edmc_message(msg, t)
          if amv.edmc_active and len(cur_comp) >= 2 and int(msg["hop_count"]) < (config.N_AMVS - 1):
              amv.enqueue_bounded_edmc_relay(msg, t)
      # else: reject & increment specific verdict diagnostic counter cleanly (no watermark mutation!)

  amv.edmc_last_self_p, amv.edmc_last_self_w, amv.edmc_last_self_u, amv.edmc_last_self_cand = p_cur, w_cur, u_cur, cand_cur

  # 4. Per-Neighbor Mandatory Dirty TX (prio 1) -> Relay Drain (prio 3) -> Periodic TX (prio 2, iff dirty empty!)
  if amv.edmc_active and len(cur_comp) >= 2:
      amv._dirty_pending_neighbors &= amv.local_component_1hop_fresh()   # drop newly SUSPECT/UNREACHABLE dsts
      if amv._dirty_pending_neighbors and amv.edmc_last_tx_ts < t:
          for dst in sorted(amv._dirty_pending_neighbors):
              desc = amv.make_edmc_dirty_unicast_descriptor(dst, t)     # 528b + local tx_feedback_meta (0 wire bits!)
              if desc is not None: outbound.append(desc)
          amv.edmc_last_tx_ts = t
      elif (not amv._dirty_pending_neighbors) and amv.edmc_periodic_tx_rounds < EDMC_REBROADCAST_ATTEMPTS and (t - amv.edmc_last_periodic_tx_ts) >= EDMC_REBROADCAST_INTERVAL:
          desc = amv.make_edmc_origin_descriptor_periodic(t)
          if desc is not None:
              outbound.append(desc); amv.edmc_last_tx_ts = t
              amv.edmc_last_periodic_tx_ts = t; amv.edmc_periodic_tx_rounds += 1
      outbound.extend(amv.drain_bounded_edmc_relays(limit=config.MAX_EDMC_RELAYS_PER_STEP, t=t))

  # 5. Phase E Completion (uses local D_hat_safe_i!) + Target-Side Pause Validation
  evaluate_edmc_phase_e_and_pauses(amv, cur_comp, pause_msgs, outbound, t)
  return outbound
```

### 10.2 Hardened 10-Step Epoch Adoption Guard (`can_adopt_edmc_epoch(amv, msg, cur_comp, t)`)

**[REVISION 7 BLOCKER C — Complete Guard Order & Lifecycle Adoption Table]:**

`can_adopt_edmc_epoch(amv, msg, cur_comp, t)` executes strictly read-only in exact order before any state/watermark update:
1. **Schema, Ranges & Anti-Impersonation (`origin_id`, `sender_id`, `epoch_initiator_id`):** Validate non-bool ints (`origin_id, sender_id, epoch_initiator_id in [0, N_AMVS-1]`, `origin_id != self`, `sender_id != self`, `1 <= origin_coord_seq, sender_coord_seq, epoch_seq <= 0xFFFFFFFF`, `0 <= hop_count < N_AMVS - 1`, `0 <= epoch_started_at <= origin_created_at <= created_at <= t`, `0 <= epoch_comp_mask < (1 << N_AMVS)`). Ownership check: `hop_count == 0 -> origin_id == sender_id`; `hop_count >= 1 -> origin_id != sender_id` & `(wire_mask & (1 << self)) == 0`.
2. **Message Age & TTL Validity:** Check `t <= expires_at` (when `MESSAGE_TTL_ENABLED`), `t - created_at <= NEGOTIATION_TTL_STEPS (10)`, and `t - origin_created_at <= (N_AMVS - 1) * L_ctrl_max`.
3. **Immediate 1-Hop Sender Freshness (`sender_id`):** `sender_id in amv.local_component_1hop_fresh()` (`neighbor_reachability[sender_id].state == "REACHABLE"`, `inbound_silence < 8`, fresh reciprocity). Rejects messages whose sender became `SUSPECT`/`UNREACHABLE` in flight.
4. **Immutable Origin (`origin_id`) & Sequence Watermarks:** Validate `origin_coord_seq > amv._last_origin_seq_rx[(origin_id, "edmc")]`, `sender_coord_seq > amv._last_sender_seq_rx[(sender_id, "edmc")]`, and `msg_uid not in amv._seen_logical_coord_uids` (`duplicate_msg_uid_drops`).
5. **Lifecycle Eligibility Gate (See Table Below):**
   - `OVERFLOW_DISABLED` (`edmc_epoch_overflowed` or `coord_seq_overflowed`) -> **`False` unconditionally**;
   - `CLOSED_INELIGIBLE` or `len(cur_comp) < 2` -> **`False` unconditionally** (must regain `>= 2` via fresh telemetry discovery first!);
   - `INVALIDATED_PENDING_REINIT` -> **`False`** (cleanup must complete first).
6. **Current Component Membership & Exact Mask Match (`epoch_comp_mask`):** Require `sender_id in cur_comp`, `origin_id in cur_comp`, `epoch_initiator_id in cur_comp`, AND **`int(msg["epoch_comp_mask"]) == bitmask(cur_comp)`** (blocks 1-step-skewed pre-shrink and pre-merge epochs!).
7. **Pre-Incarnation / Departed-Component Timestamp Guard:** Require `int(msg["epoch_started_at"]) >= amv.last_component_loss_ts` AND `int(msg["origin_created_at"]) >= amv.last_component_loss_ts` (blocks delayed replay across rapid shrink-then-rejoin with matching masks!).
8. **Three-Identity Recovery Barriers (`COORD_RECOVERY_BARRIER_ENABLED`):** Require `created_at >= recovery_barrier_ts.get(sender_id, 0)` (immediate sender), `origin_created_at >= recovery_barrier_ts.get(origin_id, 0)` (relayed origin), AND `epoch_started_at >= recovery_barrier_ts.get(epoch_initiator_id, 0)` (relayed epoch initiator).
9. **Epoch Tuple Monotonicity (`e_msg = (epoch_seq, epoch_initiator_id)`):**
   - `e_msg < amv.current_edmc_epoch` -> reject `"stale_epoch"`;
   - `e_msg == amv.current_edmc_epoch`: if `amv.edmc_active`, return `(False, "same_epoch_valid")` (merges without adopting); else reject `"inactive_same_epoch"`;
   - `e_msg > amv.current_edmc_epoch` -> return `(True, "adopt_ok")`!
10. **Atomic State & Watermark Application on Adoption (`adopt_edmc_epoch`):** Records `uid` & watermarks, sets `edmc_lifecycle_state = "ACTIVE"`, preserves immutable `(epoch_seq, epoch_initiator_id, epoch_started_at, epoch_comp_mask)`, clears old accumulators/`pending_pause_ranks`, merges `msg` as initial contribution, adds self contribution, and marks mandatory dirty TX.

| Lifecycle State | Adoption Allowed (`e_msg > cur_epoch`)? | Required Preconditions & Post-Adoption Behavior |
| :--- | :---: | :--- |
| **`IDLE_INACTIVE`** *(healthy or post-timeout)* | **Yes** (`adopt_ok`) | Must pass Steps 1–9 (`len(cur_comp) >= 2`). Healthy AMV transitions `-> ACTIVE` and contributes its state without opening a competing epoch. |
| **`ACTIVE`** *(running round)* | **Yes** (`adopt_ok`) | Must pass Steps 1–9; higher epoch preempts cleanly via `adopt_edmc_epoch` (wipes prior round's aggregates & pending pauses). |
| **`INVALIDATED_PENDING_REINIT`** | **No** (`False`) | Cleanup & floor bump must finish before entering `REINIT_ELIGIBLE`. |
| **`REINIT_ELIGIBLE`** *(post-shrink `>=2`)* | **Yes** (`adopt_ok`) | Floor was already bumped above abandoned epoch + old `mask` fails Step 6/7 -> adopts only fresh shrunk-component epochs (`-> ACTIVE`). |
| **`MERGE_COOLDOWN_ELIGIBLE`** *(post-growth/merge)* | **Yes** (`adopt_ok`) | Old `pending_pause_ranks`/aggregates were already wiped in Step 1. Adopts **valid post-merge peer epoch** (`epoch_comp_mask == cur_comp_mask`, `>= last_component_loss_ts`) -> `ACTIVE` without bypassing fresh discovery or creating competing epochs! |
| **`CLOSED_INELIGIBLE`** (`\|cur_comp\| < 2`) | **No** (`False`) | **Unconditionally blocked.** Cannot bypass fresh 1-hop reciprocal discovery (`4`-streak + `EWMA >= 0.55`) or `MERGE_COOLDOWN_ELIGIBLE`. |
| **`OVERFLOW_DISABLED`** | **No** (`False`) | Absorbing terminal state; local `DEADLOCK_TIMEOUT=30` only. |

---

## 11–14. Pause Buffering, Deadlock/Timeout, Config & Failures

Preserves 9-point target validation, triple barriers, bounded `pending_pause_ranks` (`8 msgs`, `10` steps), deadlock triggers (`W_avail=10`, provisional `W_prog=15 / 5.0m`, `W_assign=35`), `K_rec=3` exp backoff + local-only pardon, and `config.py` additions (`EDMC_MSG_BITS = 528`, `PAUSE_RANK_MSG_BITS = 528`, `TELEMETRY_REACH_MSG_BITS = 896`, `MAX_EDMC_RELAY_QUEUE_MSGS = 32`, `MAX_EDMC_RELAYS_PER_STEP = 16`). At `deadlock_ticks > DEADLOCK_TIMEOUT (30)`, AMV aborts/invalidates active EDMC cleanly (`edmc_lifecycle_state = "IDLE_INACTIVE"`), clears `_dirty_pending_neighbors` & `_tx_admission_feedback_queue`, purges pause buffers, and self-releases `local_active_tid` only.

---

## 15. Extended Deterministic Test Matrix (`tests/test_stage2c_deadlock_edmc.py`)

*(Proposed specifications only — NOT yet implemented or executed.)*

| ID | Scenario & Targets | Explicit Graph / Initial State | Trigger / Event Sequence | Expected Transition & Messages | Diagnostics & Safety Invariant |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **T1–T2** | Normalized `FSM_SERVING->+1` & Revised `U*` separation (`T2a–T2e`) | `K_3` & 5 capacity setups under `amvs`/`graph`/`mt` spy. | Step EDMC wave & flag-off check. | `FSM_SERVING` vetoes (`M*=+1`); deadlocked AMVs contribute `0` to `U*`. | Zero global oracle; no false `U*=1`. |
| **T3** | Component lifecycle, duplicate-path topology & self-echo (`T3a–T3l`) | (**T3f**) Explicit diamond+tail **`V={0,1,2,3,4}`**, **`E={(0,1),(1,2),(1,3),(2,4),(3,4)}`**; (**T3h**) 3-node component `{0,1,2}` + `1->2` heal + flap; (**T3i–l**) Triangle `{(0,1),(1,2),(2,0)}`. | (**T3f**) `AMV 4` origin emits `M4_s1`; Path A `4->2->1` (`sender=2, t=27`), Path B `4->3->1` (`sender=3, t=29`), newer `M4_s2` `t=31`. (**T3h**) Shrink **`3->2`** (`INVALIDATED_PENDING_REINIT -> REINIT_ELIGIBLE -> ACTIVE`), shrink **`2->1`** (`1` `SUSPECT`, keeping state `"COMPONENT_PEER_KNOWN"`!), delayed old-comp packets arrive at `t=35`, grow **`1->2`** + rapid flap `t=36..40`. (**T3i–l**) `0->1->0`, `0->1->2->0`, dual-path echo, old-epoch echo, `origin=99`. | (**T3f**) `M4_s1` merges ONCE (`t=27`), `t=29` hits **`duplicate_msg_uid_drops`** (`sender=3` stream intact, `0` 2nd merge), `s2` passes (`t=31`). (**T3h**) **`prev_comp` captured cleanly**: `3->2` wipes old & opens fresh; **`2->1` enters `CLOSED_INELIGIBLE` (`edmc_active=False`, zero stale aggregate/pauses!)** despite `"COMPONENT_PEER_KNOWN"`; delayed `t=35` rejected; `1->2` enters `MERGE_COOLDOWN_ELIGIBLE` obeying cooldown! (**T3i–l**) **`self_echo_suppressed`** / `edmc_stale_epoch_drops` / `schema_invalid_drops`. | `component_membership_changes`, `duplicate_msg_uid_drops`, `self_echo_suppressed` exact; zero stale aggregate or undefined `edmc_lifecycle_state`. |
| **T4–T6** | 32b epoch & `coord_seq` overflow, `+48b` delta, 3-part `(q10, id, tid)` validation & barriers | Near-`2^32` limits, `(16+16=32 vs 32+32=64)` check, `cand` shifts/drift, `barrier[2]=18` relay bypass. | Multi-invalidation in `t=20`, overflow boundary, avail drift `<=25`/`>25`, `A->B`, pre-barrier relay. | Overflow fails closed to `"OVERFLOW_DISABLED"` (`timeout=30` only); net `+48b` exact (`497/483b`); obsolete `cand`/relayed barrier frames rejected. | Unambiguous monotonic 32b streams; triple-barrier integrity; `FSM_SERVING` immunity. |
| **T7** | Per-neighbor mandatory dirty TX (`0` wait, `1`-step retry, 5 stop rules) vs periodic `+3`, relay queue (`32` msgs) & supersession (`T7a–T7n`) | `N=5` star (`AMV 0` w/ `4` neighbors `1..4`, periodic `rounds=2` exhausted): (**a**) `(0,1)` accepts, `(0,2..4)` congested (`>=5`, `False`); (**b**) `3` rapid updates before `(0,2)` unblocks; (**c**) `comp_changed` & **`DEADLOCK_TIMEOUT=30` abort stop dirty retries**; (**d**) `35` relays (`len==32` cap) + congestion/expiry/same-origin supersession + periodic TX suppression (`+3` only on periodic loss). | Emit dirty after `rounds=2`; block `2..4` -> verify `1`-step cadence (`t+1, t+2`) -> unblock `t+3`; push `35` relays + expired/superseded frames; hit `deadlock_ticks=31`. | **`_dirty_pending_neighbors` retains `{2,3,4}`, retries every `1` step (NOT `+3`), stops cleanly on `True` / `SUSPECT` / `timeout=30`**; `3` updates coalesce; **`32`-msg relay cap evicts oldest low-prio relays (`+3` drops), NEVER drops dirty/`pause_rank`**; `+3` holds only for periodic TX. | `1`-step dirty retry vs `+3` periodic strictly separated; exact stop conditions & `497/483/860b` TTL checks. |
| **T8–T9** | Observation-age freshness (`obs_age=7` reject), `SUSPECT` relay ban, mid-RR churn & `topology_settled` `True->False` uncertainty (`T8–T9f`) | `0-1-2-3` & `0<->1` (`t=10->17->18`); `K_5` settled -> `1` peer turns `SUSPECT` or advertises external `fresh_heard_mask` bit `5`. | Stale `obs_age=7` in `1`-step carrier; `SUSPECT` relay; RR churn; settled->uncertain mid-epoch. | `obs_age=7 > 4` rejected; `SUSPECT` banned; **settled->uncertain raises `D_hat_safe` to `N-1`, aborts optimistic `D_hat=1` EDMC epoch, and requires full `T_settle_dwell` on recovery**. | Stale carrier/uncertain diameter never authorizes premature Phase E or pauses. |
| **T10** | Reconciled `T_discover_recip` vs `T_topology_settled`, Partial vs Full `30`-Step Budgets & 4 Non-Clique Completeness Audit (`T10a–T10j`) | (**a**) Pre-settled $K_5$ (`t_enter>=65`, `J=0` / `>=75`, `J=200`); (**b**) Early/partial $K_5$ (`t_enter=5`, `20`, `45`, `56`); (**c–f**) $S_5$ Center/Leaf (`t_enter=65`), $P_5$ (`t_enter=65`), `N=10` Dual-$K_5$ (`t_enter=80 < 118` vs `>=119`), `N=16` Grid (`t_enter=150 < 193` vs `>=194`); (**g–h**) Never-discovering AMV & peer loss (`UNREACHABLE`) `<45`. | Verify exact `T_discover_recip` (`45/98/172`), `T_settle_dwell` (`19/20/21`), `T_topology_settled` (`64/118/193`), `t_enter+31` timeouts, & fallback `N-1`. | (**a**) $K_5$ completes `21..30` at `>=65`; (**b**) `t=5` hits timeout `36`, `t=20` hits `51`, `t=45` has only `11` steps left at `t=65` -> aborts at `76`, `t=56` succeeds iff `k_blk<=1`; (**c–f**) ALL 4 non-clique topologies abort at `30` under BOTH quiescent & `N-1` fallback; (**g–h**) zero premature solo/partition exit. | Zero dwell overlap; `deadlock_ticks` matches Stage 2C-3; exact dirty vs periodic vs timeout separation. |
| **T11–T15** | `W_prog=15`, `W_avail=10`/`W_assign=35`, `K_rec=3`+pardon, `DISCOVERY_INCONCLUSIVE`, Config & Parity | All existing behavioral & `validate_stage2c_config()` bounds (`166` baseline untouched). | Step deterministic triggers & flag combos. | Zero false stalls, zero `<30` solo shortcut exits, `166` baseline & `comms.py` SHA256 preserved. | Complete safety & opt-in compatibility. |
| **T16** | **Blocker B Complete Dirty-TX Feedback Matrix (`T16a–T16j`, Design Specs)** | Unicast dirty queue on star/clique w/ dispatcher `_dispatch_coord_outbound` + `_tx_admission_feedback_queue` (`Step 0c`). | (**a**) Immediate `True`; (**b**) Congestion `False` @ `t` -> `True` @ `t+1`; (**c**) Mixed `{1: True, 2: False}`; (**d**) Newer update (`g+1`) supersedes pending `g`; (**e**) Delayed `True` for `g` arrives after `g+1`; (**f**) `comp_changed` before feedback arrives; (**g**) `dst` turns `SUSPECT`/`UNREACHABLE`; (**h**) `DEADLOCK_TIMEOUT=30` fires; (**i**) `send_message==True` followed by in-flight Bernoulli/TTL loss; (**j**) Multi-hop relay loss. | (**a**) Clears immediately next step; (**b**) `1`-step retry succeeds at `t+2`; (**c**) `{2}` stays pending only; (**d–e**) Delayed `g` rejected (`dirty_gen` mismatch) without clearing `g+1`; (**f,h**) Queue/pending wiped cleanly; (**g**) Pruned safely; (**i–j**) No dirty retry after `True`; periodic `R=2` / missing `contrib_mask` prevents false agreement. | Zero wire-bit leakage; exact 4-level admission vs delivery vs multi-hop semantics. |
| **T17** | **Blocker C Epoch-Adoption Guard & Lifecycle Matrix (`T17a–T17j`, Design Specs)** | Validated inbound frames through `can_adopt_edmc_epoch(amv, msg, cur_comp, t)`. | (**a**) Delayed pre-shrink epoch after `3->2` (`1`-step skewed mask `0b0111 != 0b0011` & timestamp); (**b**) Delayed epoch after `2->1->2` rejoin (`started_at < last_component_loss_ts`); (**c**) Relayed old initiator epoch (`origin != sender`); (**d**) Valid post-merge epoch (`MERGE_COOLDOWN_ELIGIBLE`); (**e**) Non-member `origin_id`; (**f**) `sender` becomes `SUSPECT` mid-flight; (**g**) Recovery barrier rejects old `origin_created_at`/`epoch_started_at`; (**h**) Seq replay & dup UID; (**i**) `OVERFLOW_DISABLED`; (**j**) Healthy `IDLE_INACTIVE` AMV adopts valid epoch. | (**a–c, e–i**) Strictly rejected with exact diagnostic counters & zero reactivation/watermark mutation; (**d**) Activates eligible merge node cleanly w/o competing epoch; (**j**) Transitions `IDLE_INACTIVE -> ACTIVE` & contributes state cleanly. | Zero old-component reactivation; zero `CLOSED_INELIGIBLE` bypass; zero relay initiator impersonation. |

---

## 16–18. Stage 2C-5 Boundaries, Limitations & Final Revision 7 Audit

- **Stage 2C-5 Deferrals:** `CLAIM_LEASE_TTL`, `fenced_up_to_seq`, `SERVING_HARD_TIMEOUT`, full multi-hop `state_sync`/`join_task_knowledge()`, empirical calibration, and Stage 2D origin signatures.
- **Honest Channel & Completeness Limits:** `comms.py` stays untouched and provides no link-layer ACK. `comms.send_message() == True` certifies ONLY local `_message_queue` admission at TX time `t`; immediate receipt, multi-hop relay survival, and component agreement remain bounded/best-effort via periodic `R_tx_actual=2`, `contrib_mask == cur_comp_mask`, and `DEADLOCK_TIMEOUT=30`. Non-clique telemetry cannot globally prove absence of unseen peers (`Sec 8`).

| Final Cross-Section Audit Item (Revision 7) | Verified Across Sections | Status |
| :--- | :--- | :---: |
| **1–2. Disjoint `T_discover_recip`, `T_settle_dwell` & `T_topology_settled`, zero overlap, `deadlock_ticks` parity** | `45/98/172` (`J=0`) + `19/20/21` -> `64/118/193` (EDMC full budget at `65/119/194`; early/partial timeouts exact; `Sec 7, 8.2–8.3, T10`). | **PASS** |
| **3–4. Complete `TxAdmissionFeedback` dispatcher->AMV flow, `dirty_gen` supersession & 4-level TX vs Bernoulli honesty** | Metadata on descriptor (`0` wire bits), `_tx_admission_feedback_queue` (`Step 0c`), invalidation wipe order, post-admission loss semantics (`Sec 1.1, 9.2, 10.1, T16a–j`). | **PASS** |
| **5–6. Hardened 10-step `can_adopt_edmc_epoch`, 3-identity separation & all 7 lifecycle states** | `epoch_comp_mask (16b)`, `last_component_loss_ts`, 3-identity recovery barriers, `IDLE..OVERFLOW` table == pseudocode (`Sec 2.5, 3, 10.1, 10.2, T17a–j`). | **PASS** |
| **7–8. Recalculated packet bit budgets (`513b / 499b <= 528b`, `860b <= 896b`), `L_ctrl = 7/9` invariance, retry separation** | Every new field budgeted without double-counting env/HMAC; `1`-step dirty vs `+3` periodic vs best-effort relay preserved (`Sec 4–6, 7.3–7.4, 11–14`). | **PASS** |
| **9–10. Unique test IDs, opt-in `False` defaults, `comms.py` untouched, Stage 2C-5 deferred** | `T1..T17j` unique & consistent; all prior 2C-1..2C-3 contracts preserved (`Sec 1, 15, 16–18`). | **PASS** |

**FINAL VERDICT: `READY FOR FINAL REVIEW`** *(all three Revision 7 blockers resolved across the design specification; awaiting independent final review prior to implementation authorization).*
