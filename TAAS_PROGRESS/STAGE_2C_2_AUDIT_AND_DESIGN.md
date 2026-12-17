# STAGE 2C-2: PARTITION DETECTION AND NEIGHBOUR REACHABILITY — FINALIZED DESIGN SPECIFICATION

**Document Status:** Read-Only Design Revision and Finalization (No Source, Test, Config, or Git Changes)  
**Target Branch:** `TAAS` (above Stage 2C-1 commit `aa9065dac574aa796da198136d82e0f970c82f5d`)  
**Stage 2B Baseline:** `684d406ead6d7eb7d003e266cd7380469d0c4684`  
**SmartCom Baseline:** `cefcc6a334db62f0d76678af076db233bcebe158` (`main` / `origin/main` preserved)  

> **Epistemic Tagging Legend**  
> Throughout this document, every claim and specification is explicitly labelled:
> - **[EXISTING]** — Directly verified in the committed `TAAS` (`aa9065d`) codebase.
> - **[PROPOSED]** — Finalized Stage 2C-2 design specification for implementation review.
> - **[ASSUMPTION / LIMITATION]** — Simulator model abstraction or operating envelope assumption documented explicitly for Stage 2C-2/2C-7.

---

## 1. Current Architecture Findings and Physical Graph Boundary

All findings below were verified directly against `config.py`, `comms.py`, `simulation.py`, `main.py`, `physics.py`, `metrics.py`, `security/message_integrity.py`, `consensus.py`, and `cbba.py` on `TAAS` (`aa9065d`).

### 1.1 Physical Simulation Loop and Communication Mechanics

- **[EXISTING]** **Discrete loop start (`main.py:359`):** `for t in range(1, config.SIMULATION_TIMESTEPS + 1):` starts at `t = 1` (never `t = 0`).
- **[EXISTING]** **Time-unit convention (`config.py:82-98`):** `TIMESTEP_DURATION_MS = 100` is **strictly** the acoustic latency scheduling conversion interval (`delay_steps = ceil(latency_ms / TIMESTEP_DURATION_MS)`). It does **not** establish a unified physical wall-clock duration for kinematics, dwell timers, energy drain, or sensor replay. All Stage 2C-2 thresholds are therefore specified and validated strictly in discrete simulation **timesteps**.
- **[EXISTING]** **Physical graph rebuild cadence (`main.py:567,641-643,748`):** `comms.rebuild_graph(...)` is called when `t % config.FAULT_UPDATE_INTERVAL == 0` (`FAULT_UPDATE_INTERVAL = 10`) and at `t == config.STRESS_END_TIMESTEP + 1`. `config.GRAPH_REBUILD_INTERVAL` (`10`) is validated in `config.py:388` but unused in `main.py`. **Stage 2C-2 preserves this existing physical graph rebuild cadence unchanged.**
- **[EXISTING]** **Telemetry broadcast (`main.py:101-118`, `L1010-1013`):** `_broadcast_telemetry_for_step()` runs at Step 12d when `TELEMETRY_ENABLED=True` and `timestep % TELEMETRY_INTERVAL_STEPS == 0`. It skips transmitters with `amv.energy <= 0.0` (`L107`), generates a per-AMV snapshot (`amv.generate_telemetry(timestep)`), and iterates `list(comms.graph.neighbors(amv.amv_id))` (`L111`) inside the simulator loop solely to determine which physical receivers lie in acoustic range for `comms.send_message(..., message_type="telemetry")`.
- **[EXISTING]** **Transport gating, queueing & integrity (`comms.py:458-529`, `L611-905`):**
  - `CommsMesh.send_message()` (`L611-814`):
    1. Drops `malformed`, then `out_of_range` (`not self.graph.has_edge(sender_id, receiver_id)`, `L662`).
    2. Enforces per-link bandwidth guard (`MAX_MESSAGES_PER_LINK = 5`, `L669-674`) as an **immediate per-timestep count drop** (`"congestion"`)—there is **no shared FIFO TX serialization queue delaying packets across steps**. `_per_link_counts` resets once per timestep inside `_advance_ready_queue()` (`L842-844`).
    - *In-flight teardown semantics:* `comms.graph.has_edge(sender_id, receiver_id)` (`comms.py:662`) is evaluated at **TX submission time only**, not re-checked mid-flight inside `_advance_ready_queue()` (`L851-904`). Consequently, severing a link in `comms.graph` (either manually or at a `FAULT_UPDATE_INTERVAL = 10` rebuild) blocks *new* transmissions immediately, while frames already in `_message_queue` continue arriving for up to $D_{\text{bound}}$ steps unless dropped by TTL/checksum. Silence timers always measure from `last_msg_received_timestep`.
    3. Evaluates Bernoulli channel loss (`_packet_loss_prob`, `L264-299`; `compute_link_packet_loss`, `L311-326`), returning `bool` (`True` if queued in `_message_queue`, `False` if dropped). No link-layer ACK/NACK is returned to the sender.
    4. Assigns mesh-global `self._next_msg_seq` to `envelope.sequence_num` and `msg_id = f"msg-{sender_id}-{receiver_id}-{current_timestep}-{seq_num:06d}"` (`L727-729`), schedules `delivery_at = current_timestep + ceil(total_latency_ms / TIMESTEP_DURATION_MS)` (`L504-529`), sets `expires_at = current_timestep + TELEMETRY_TTL_STEPS` if `MESSAGE_TTL_ENABLED=True` (`L739-741`), and computes HMAC-SHA256 `payload["checksum"]` via `MessageIntegrityVerifier.generate_checksum()` (`security/message_integrity.py:13-26`).
  - `CommsMesh._advance_ready_queue()` (`L835-904`): Invoked automatically by `deliver_envelopes(current_timestep, ...)` (`L923`) as well as at end-of-step `comms.advance_queue(t)` (`main.py:1140`). Enforces in order: (1) `validate_envelope()`, (2) mesh deduplication (`message_id in self._received_message_ids`), (3) TTL expiration (`current_timestep > item.expires_at` when `MESSAGE_TTL_ENABLED=True`), (4) `item.delivery_at <= current_timestep`, and (5) `MessageIntegrityVerifier.verify_checksum(item.payload)`. Drops (`malformed`, `expired`, `checksum_invalid`) never enter `_ready_inbox`.
- **[EXISTING]** **Telemetry generation & receiver cache (`simulation.py:771-930`):**
  - `generate_telemetry(current_timestep)` (`L771-800`) increments per-sender `self._telemetry_seq += 1` (`>= 1`) and writes `"seq_num": int(self._telemetry_seq)`, `"timestamp": int(current_timestep)`.
  - `receive_telemetry(payload, received_timestep, message_id, staleness_window)` (`L835-887`) checks payload validity, self-exclusion, `_seen_telemetry_ids`, `(msg_seq, msg_ts)` against `self.neighbor_telemetry.get(sender_id)`, and `age = max(0, received_timestep - msg_ts) > window` (default `TELEMETRY_STALENESS_WINDOW = 10`). When `age > window`, it currently returns `{"accepted": False, "reason": "stale", ...}` without notifying any link-liveness tracker.
  - `is_neighbor_telemetry_stale()` (`L899-918`) returns `True` both for never-heard peers and aged-out peers.

### 1.2 Physical Graph Access Boundary (Strict Isolation)

| Module / Component | Ground-Truth Access Allowed? | Role & Boundary Rule |
| :--- | :--- | :--- |
| **`comms.py` (`CommsMesh`)** | **Yes** (`self.graph`, `algebraic_connectivity`) | Physical medium & transport simulator (`rebuild_graph`, 1-hop range gating, acoustic latency, Bernoulli packet loss). |
| **`main.py` TX orchestrator (`_broadcast_telemetry_for_step` `L111`, Step 6 `L567/643`, Step 15/16 logging)** | **Yes** | Legitimate medium modeling (determining physical acoustic receivers) and post-step connectivity evaluation logging (`connectivity_log`, `all_graph_snapshots`). Must never pass `comms.graph` or sibling `AMV` objects into AMV decision/reachability methods. |
| **`metrics.py` & `tests/` post-hoc evaluators** | **Yes** | Compares per-step AMV reachability/connectivity outputs against ground-truth `comms.graph` strictly after decision logic completes. |
| **`AMV` reachability & local partition logic (`simulation.py`)** | **NEVER** | **Strictly prohibited.** Never imports, receives, or queries `comms`, `comms.graph`, global connected components, sibling `AMV` objects, or simulator partition flags. Uses solely local `amv_id`, `current_timestep`, and validated telemetry envelopes delivered to its own inbox. |
| **`consensus.py` / `cbba.py`** | **Untouched in Stage 2C-2** | Preserved as-is; existing global-state shortcuts are deferred to Stage 2C-3/2C-4. |

---

## 2. Configuration Contract (`NEIGHBOR_REACHABILITY_ENABLED`)

### 2.1 Preserving `PARTITION_AWARE_ENABLED` and Stage 2C-1 Contracts

- **[EXISTING]** `config.py:336-349` enforces that `PARTITION_AWARE_ENABLED=True` requires `DECENTRALIZED_COORD_ENABLED=True`, `LOCAL_TASK_STATE_ENABLED=True`, `TELEMETRY_ENABLED=True`, and `TYPED_INBOX_ENABLED=True`.
- **Mandatory Preservation Rule:** Stage 2C-2 **does not modify** `PARTITION_AWARE_ENABLED`, its dependencies in `validate_stage2c_config()`, or `tests/test_stage2c_foundation.py`.
- **[PROPOSED] Separate Opt-In Flag (`NEIGHBOR_REACHABILITY_ENABLED = False`):**
  - **Dependencies:** `TELEMETRY_ENABLED = True` and `TYPED_INBOX_ENABLED = True`.
  - **Independent of:** `DECENTRALIZED_COORD_ENABLED`, `LOCAL_TASK_STATE_ENABLED`, and `PARTITION_AWARE_ENABLED`.
  - **Architectural Role:** Enables standalone connectivity observation, link hysteresis, and local partition inference in Stage 2C-2 while keeping legacy mission execution, auction/CBBA/EDMC, and FSM behavior 100% invariant. Also preserves a clean Stage 2C-7 ablation baseline ("passive reachability observer without decentralized coordination").

### 2.2 Supported 1-Hop Delay Bound and Validation Rules (No Silent Auto-Scaling)

Let $I = \text{TELEMETRY\_INTERVAL\_STEPS}$. In Stage 2B's primary ocean deployment (`OceanEnvironment` active, `main.py` / `physics.py`):
- Max range is bounded by `ACOUSTIC_RANGE_SURFACE` (`600 m` default) and conservative sound-speed minimum $\min(1467.0, \text{SOUND\_SPEED})$ (`1467.0 m/s`), yielding $\tau_{\text{prop,max}}^{\text{ocean}} = \frac{\text{ACOUSTIC\_RANGE\_SURFACE}}{\min(1467.0, \text{SOUND\_SPEED})} \times 1000 \approx 409.0\text{ ms}$.
- Serialization + processing delay: $\tau_{\text{ser}} = \frac{\text{TELEMETRY\_MSG\_BITS}}{\text{ACOUSTIC\_BITRATE\_BPS}} \times 1000$ and $\tau_{\text{proc}} = \text{COMM\_PROCESSING\_DELAY\_MS}$ when `TX_SERIALIZATION_DELAY_ENABLED=True` (both `0.0` when `False`).
- Maximum jitter: $\tau_{\text{jit,max}} = \text{COMM\_JITTER\_MS}$.
- Configured 1-hop ocean latency bound in timesteps:
  $$D_{\text{ocean}} = \left\lceil \frac{\tau_{\text{prop,max}}^{\text{ocean}} + \tau_{\text{ser}} + \tau_{\text{proc}} + \text{COMM\_JITTER\_MS}}{\text{TIMESTEP\_DURATION\_MS}} \right\rceil$$
  - Defaults (`ser=False, jit=0`): $D_{\text{ocean}} = \lceil 409.0/100 \rceil = 5$ steps.
  - With `TX_SERIALIZATION_DELAY_ENABLED=True` (`512 b / 2400 bps`, `10 ms` proc, `jit=0`): $D_{\text{ocean}} = \lceil 632.33/100 \rceil = 7$ steps.
  - With `TX_SERIALIZATION_DELAY_ENABLED=True` + `COMM_JITTER_MS = 250 ms`: $D_{\text{ocean}} = \lceil 882.33/100 \rceil = 9$ steps.
- When `MESSAGE_TTL_ENABLED=True`, packets delayed beyond `TELEMETRY_TTL_STEPS` are dropped `"expired"` before delivery, so deliverable flight is bounded by:
  $$D_{\text{bound}} = \min(D_{\text{ocean}}, \text{TELEMETRY\_TTL\_STEPS}) \quad \text{if } \text{MESSAGE\_TTL\_ENABLED} \text{ else } D_{\text{ocean}}$$

**[ASSUMPTION / LIMITATION — Direct Non-Ocean Fallback]:** If `CommsMesh` is instantiated in unit tests *without* `OceanEnvironment`, range falls back to `ACOUSTIC_RANGE = 3000 m` ($\tau_{\text{prop}} = 2000\text{ ms} = 20\text{ steps}$). Stage 2C-2 defaults explicitly target the `OceanEnvironment` operating envelope (`ACOUSTIC_RANGE_SURFACE <= 600 m`); multi-kilometer non-ocean setups must override timeout and startup-grace parameters explicitly.

- **[PROPOSED] Two-Tier `validate_stage2c_config()` Contract (Feature-Disabled Protection):**
  To avoid invalidating existing Stage 2B/2C-1 or legacy test configurations that override telemetry intervals, jitter, or reachability constants while Stage 2C-2 is disabled:
  - **Tier A — General Sanity Checks (always run, regardless of `NEIGHBOR_REACHABILITY_ENABLED`):** Validate `isinstance(NEIGHBOR_REACHABILITY_ENABLED, bool)`, positive/non-negative integer type bounds on Stage 2C-2 constants (`REACHABILITY_SUSPECT_STEPS >= 1`, `REACHABILITY_UNREACHABLE_STEPS >= 1`, `REACHABILITY_RECOVERY_STREAK >= 1`, `REACHABILITY_MIN_RESIDENCE_STEPS >= 0`, `PARTITION_STARTUP_GRACE_STEPS >= 0`, `not bool`), and finite float ranges on `LINK_QUALITY_EWMA_ALPHA` and `LINK_QUALITY_RECOVER_THRESHOLD` in `(0.0, 1.0]`. Do **not** run cross-parameter Stage 2B/2C-2 coupling checks in Tier A. *(All existing Stage 2C-1 checks on `DECENTRALIZED_COORD_ENABLED`, `PARTITION_AWARE_ENABLED`, `STATE_SYNC_ENABLED`, leases, deadlines, and backoff remain untouched.)*
  - **Tier B — Reachability-Active Dependency & Timing Checks (run ONLY when `NEIGHBOR_REACHABILITY_ENABLED=True`):** Enforce `TELEMETRY_ENABLED=True`, `TYPED_INBOX_ENABLED=True`, internal reachability hysteresis relationships, `TELEMETRY_INTERVAL_STEPS` multiples, $D_{\text{bound}}$ delay bounds, TTL consistency, recovery-vs-residence alignment, and startup grace bounds. When `NEIGHBOR_REACHABILITY_ENABLED=False`, configurations with e.g. `TELEMETRY_INTERVAL_STEPS=5` and `REACHABILITY_SUSPECT_STEPS=8` or `COMM_JITTER_MS=600` remain completely valid.

| Config Name | Proposed Default | Tier | Explicit Validation Constraint (`validate_stage2c_config()`, No Silent Auto-Scaling) |
| :--- | :--- | :--- | :--- |
| `NEIGHBOR_REACHABILITY_ENABLED` | `False` | Tier A + B | Tier A: `bool`. Tier B (`True`): requires `TELEMETRY_ENABLED=True` and `TYPED_INBOX_ENABLED=True`; independent of `DECENTRALIZED_COORD_ENABLED`, `LOCAL_TASK_STATE_ENABLED`, and `PARTITION_AWARE_ENABLED`. |
| `PARTITION_AWARE_ENABLED` *(existing)* | `False` | Unchanged | Stage 2C-1 contract preserved verbatim (`config.py:336-349`). |
| `REACHABILITY_SUSPECT_STEPS` | `8` | Tier A + B | Tier A: non-bool `int >= 1`. Tier B: `>= max(2 * TELEMETRY_INTERVAL_STEPS, 4)`, `>= REACHABILITY_MIN_RESIDENCE_STEPS`, `< REACHABILITY_UNREACHABLE_STEPS`. |
| `REACHABILITY_UNREACHABLE_STEPS` | `18` | Tier A + B | Tier A: non-bool `int >= 1`. Tier B: `>= REACHABILITY_SUSPECT_STEPS + max(2 * TELEMETRY_INTERVAL_STEPS, REACHABILITY_MIN_RESIDENCE_STEPS + 1, 4)`, strictly `> D_bound`, and `> TELEMETRY_TTL_STEPS` when `MESSAGE_TTL_ENABLED=True`. |
| `REACHABILITY_MIN_RESIDENCE_STEPS` | `3` | Tier A + B | Tier A: non-bool `int >= 0`. Tier B: `<= REACHABILITY_SUSPECT_STEPS`. Enforced uniformly on **all** transitions (including `UNREACHABLE -> SUSPECT`). |
| `REACHABILITY_RECOVERY_STREAK` | `4` | Tier A + B | Tier A: non-bool `int >= 1`. Tier B: when `> 1`, must satisfy `(REACHABILITY_RECOVERY_STREAK - 1) * TELEMETRY_INTERVAL_STEPS >= REACHABILITY_MIN_RESIDENCE_STEPS`. |
| `LINK_QUALITY_EWMA_ALPHA` | `0.20` | Tier A | Tier A: finite `int`/`float` (`not bool`) in `(0.0, 1.0]`. |
| `LINK_QUALITY_RECOVER_THRESHOLD` | `0.55` | Tier A | Tier A: finite `int`/`float` (`not bool`) in `(0.0, 1.0]`. |
| `PARTITION_STARTUP_GRACE_STEPS` | `12` | Tier A + B | Tier A: non-bool `int >= 0`. Tier B: `>= TELEMETRY_INTERVAL_STEPS + D_bound` (first TX at `t = I` plus worst-case OceanEnvironment 1-hop $D_{\text{bound}}$). Raises `ValueError` outside supported configs. |

*(Removed `LINK_QUALITY_SUSPECT_THRESHOLD`: eliminated to resolve the EWMA-vs-silence threshold contradiction—see Section 5.2.)*

---

## 3. Proposed Local Neighbour-State Model and State Transitions

**[PROPOSED]** Each AMV maintains `self.neighbor_reachability: dict[int, NeighborReachabilityRecord]` and `self._rx_this_step: set[int]`.

### 3.1 Record Fields (`NeighborReachabilityRecord`)

| Field | Type | Required? | Role |
| :--- | :--- | :--- | :--- |
| `neighbor_id` | `int` | **Necessary** | Sender AMV ID. |
| `state` | `str` | **Necessary** | Local communication-observation state: `"REACHABLE"`, `"SUSPECT"`, or `"UNREACHABLE"`. Absence means undiscovered (`UNKNOWN`). |
| `first_heard_timestep` | `int` | **Necessary** | Timestep when first valid monotonic telemetry arrived from peer. |
| `last_msg_received_timestep` | `int` | **Necessary** | Timestep when receiver accepted the newest monotonic transmission (`seq_num > last_seq_num`). |
| `last_telemetry_timestamp` | `int` | **Necessary** | Sender TX `timestamp` of highest observed valid telemetry sequence (retained cleanly even if cache rejected payload as stale). |
| `last_seq_num` | `int` | **Necessary** | Highest sender telemetry `seq_num` validated so far (per-sender monotonic watermark). |
| `missed_intervals` | `int` | **Necessary** | Consecutive expected telemetry intervals (`silence_age // TELEMETRY_INTERVAL_STEPS` checked relative to `last_msg_received_timestep`, avoiding phase mismatch when `I > 1`). |
| `consecutive_recent_receipts` | `int` | **Necessary** | Count of **contiguous** monotonic telemetry sequences received (`msg_seq == prev_last_seq_num + 1`) across distinct timesteps without intervening missed intervals or sequence gaps. Resets to `0` on missed expected interval and resets to `1` when a valid packet arrives with a sequence gap (`msg_seq > prev_last_seq_num + 1`). |
| `last_state_change_timestep` | `int` | **Necessary** | Timestep of last `state` transition; uniformly enforces `REACHABILITY_MIN_RESIDENCE_STEPS` on every edge. |
| `link_quality_ewma` | `float` | **Necessary (Supporting & Recovery)** | Bounded EWMA in `[0.0, 1.0]` (`alpha = 0.20`) reporting interval delivery quality AND gating recovery hysteresis (`>= LINK_QUALITY_RECOVER_THRESHOLD = 0.55`). |

### 3.2 Exact Neighbour State-Transition Table

Let $T_{\text{susp}} = \text{REACHABILITY\_SUSPECT\_STEPS} = 8$, $T_{\text{unreach}} = \text{REACHABILITY\_UNREACHABLE\_STEPS} = 18$, $T_{\text{res}} = \text{REACHABILITY\_MIN\_RESIDENCE\_STEPS} = 3$, $K_{\text{rec}} = \text{REACHABILITY\_RECOVERY\_STREAK} = 4$, $Q_{\text{rec}} = \text{LINK\_QUALITY\_RECOVER\_THRESHOLD} = 0.55$, $I = \text{TELEMETRY\_INTERVAL\_STEPS}$, and $\Delta_{\text{silence}} = t - r.\text{last\_msg\_received\_timestep}$.

**Phase-Aligned Interval Check (Safe for Any $I \ge 1$):** At step-end (`step_reachability_monitor`), when `nid not in _rx_this_step` and $\Delta_{\text{silence}} > 0$ and $\Delta_{\text{silence}} \bmod I == 0$, one full expected telemetry interval has elapsed relative to the peer's last arrival without a fresher packet: increment `missed_intervals += 1`, reset `consecutive_recent_receipts = 0`, and decay `ewma *= (1 - alpha)`. Measuring modulo `I` on `silence_age` rather than global `t % I == 0` guarantees that steady delayed links (e.g., `I = 5`, propagation delay `3` -> arrivals at `t = 8, 13, 18, 23`) are **never** falsely wiped between receptions at `t = 10, 15, 20`!

| Current State | Event / Guard Condition | Next State | Field Mutations |
| :--- | :--- | :--- | :--- |
| **Absent (`UNKNOWN`)** | Validated, integrity-verified, non-TTL-expired, non-duplicate, non-self telemetry packet (`seq_num >= 1`) arrives at step $t$ | **`REACHABLE`** | Init record: `first_heard=t`, `last_msg_rx=t`, `last_tel_ts=msg_ts`, `last_seq=seq`, `missed=0`, `consec_rx=1`, `last_change=t`, `ewma=1.0`; mark `_rx_this_step`. |
| **`REACHABLE`** | Valid, fresher telemetry packet (`seq_num > prev_seq`) | **`REACHABLE`** | Update `last_msg_rx=t`, `last_seq=seq`, `last_tel_ts=max(...)`, `missed=0`. If `seq != prev_seq + 1` (gap): reset `consec_rx = 1`; else if `nid not in _rx_this_step`: `consec_rx += 1`. If `nid not in _rx_this_step`: update `ewma`. |
| **`REACHABLE`** | Duplicate `message_id` OR `seq_num <= last_seq_num` (older out-of-order) | **`REACHABLE`** | **No-op on liveness.** Timers, EWMA, `consec_rx`, and `missed_intervals` unchanged. |
| **`REACHABLE`** | Step-end without fresher RX: update missed/EWMA on `silence_age % I == 0`; (`Δ_silence < T_susp`) OR (`t - last_change < T_res`) | **`REACHABLE`** | Counters/EWMA updated; stays `REACHABLE` strictly until silence reaches `T_susp` AND residence holds. |
| **`REACHABLE`** | Step-end without fresher RX: `Δ_silence >= T_susp` AND `missed_intervals >= (T_susp // I)` AND `t - last_change >= T_res` | **`SUSPECT`** | `state="SUSPECT"`, `last_change=t`. *(Triggered strictly by silence duration, never by EWMA.)* |
| **`SUSPECT`** | Valid, fresher telemetry (`seq_num > prev_seq`) -> update streak (`consec_rx = 1` on gap `seq != prev_seq + 1`; else `+= 1` if first RX this step) + EWMA; (`consec_rx < K_rec` OR `ewma < Q_rec` OR `t - last_change < T_res`) | **`SUSPECT`** | Refresh `last_msg_rx=t`, `last_seq`, `missed=0`, streak (`1` on gap, `+1` if contiguous), and `ewma`. Gaps reset streak and prevent premature promotion. |
| **`SUSPECT`** | Valid, fresher telemetry (`seq_num == prev_seq + 1`, or `K_rec==1` post-gap) AND `consec_rx >= K_rec` AND `ewma >= Q_rec` AND `t - last_change >= T_res` | **`REACHABLE`** | Refresh counters/EWMA + `state="REACHABLE"`, `last_change=t`. |
| **`SUSPECT`** | Step-end without fresher RX: `Δ_silence >= T_unreach` AND `missed_intervals >= (T_unreach // I)` AND `t - last_change >= T_res` | **`UNREACHABLE`** | `state="UNREACHABLE"`, `last_change=t`, `consec_rx=0`. |
| **`UNREACHABLE`** | Valid, fresher telemetry (`seq_num > prev_seq`) AND `t - last_change < T_res` *(early arrival inside 3-step `UNREACHABLE` residence hold)* | **`UNREACHABLE`** | **Still update watermark, timestamp & streak rules:** `last_msg_rx=t`, `last_seq=seq`, `last_tel_ts=max(...)`, `missed=0`; `consec_rx = 1` on gap (`seq != prev_seq + 1`), else `+= 1` if first RX this step; update `ewma`. Hold `state="UNREACHABLE"` & `last_change` until `res >= T_res`. |
| **`UNREACHABLE`** | Valid, fresher telemetry (`seq_num > prev_seq`) AND `t - last_change >= T_res` (with $K_{\text{rec}} = 4 > 1$) | **`SUSPECT`** | Refresh `last_msg_rx=t`, `last_seq`, `missed=0`; apply contiguous/gap rule (`consec_rx = 1` on gap `seq != prev_seq + 1`, else `+= 1` once/step); update `ewma`; **`state="SUSPECT"`, `last_change=t`**. |
| **`UNREACHABLE`** | Valid, fresher telemetry (`seq_num > prev_seq`) AND `t - last_change >= T_res`, ONLY if overridden `K_rec == 1` AND `consec_rx >= 1` AND `ewma >= Q_rec` | **`REACHABLE`** | Refresh counters/EWMA + `state="REACHABLE"`, `last_change=t`. *(Disabled under default `K_rec = 4`.)* |
| **`UNREACHABLE`** | Step-end without fresher RX (or receiving duplicate / `seq_num <= last_seq_num`) | **`UNREACHABLE`** | On `silence_age % I == 0`: `missed += 1`, `consec_rx = 0`, `ewma *= (1-alpha)`. |

---

## 4. Heartbeat Sequence Semantics and Stale-Telemetry Distinction

### 4.1 Sequence Watermark & Envelope Validation Pipeline (`comms.py` + `simulation.py`)

- **[EXISTING]** `AMV.generate_telemetry()` (`simulation.py:775`) increments a per-sender monotonic counter `self._telemetry_seq` by exactly `+1` on every telemetry emission (`1, 2, 3, ...`, regardless of `TELEMETRY_INTERVAL_STEPS = 1` or `I > 1`), halted only on permanent energy death (`amv.energy <= 0.0`, `main.py:107`). Stage 2C-2 uses `payload["seq_num"]` exclusively (never mesh-global `CommsMesh._next_msg_seq`).
- **Distinction Between Monotonic Acceptance and Consecutive Sequence Recovery:**
  - **Liveness acceptance (`msg_seq > prev_seq`):** Any valid, integrity-verified, non-TTL-expired, non-duplicate monotonic packet proves a newer telemetry transmission arrived cleanly; it updates `last_seq_num`, `last_telemetry_timestamp`, `last_msg_received_timestep`, resets `missed_intervals = 0`, and updates `link_quality_ewma` (at most once per timestep via `_rx_this_step`).
  - **Consecutive recovery streak (`consecutive_recent_receipts`):** Requires **contiguous** emitted sequence continuity: only when `msg_seq == prev_seq + 1` (with `sender_id not in _rx_this_step`) does `consecutive_recent_receipts` increment by `+1`. If `msg_seq > prev_seq + 1` (a sequence gap, e.g. `101, 102, 105`), missed transmissions occurred, so `consecutive_recent_receipts` **resets to `1`** (starting a fresh recovery streak from the arriving packet), even if another packet from the same peer already arrived earlier in the same timestep. Multiple packets in the same timestep (`_rx_this_step`) never increment `consecutive_recent_receipts` or `link_quality_ewma` more than once per timestep. For both `I = 1` and `I > 1`, telemetry transmissions advance `seq_num` by `+1` per scheduled interval, so sequence continuity `msg_seq == prev_seq + 1` holds uniformly across all supported `TELEMETRY_INTERVAL_STEPS`.
- **Mandatory Acceptance Order Before Liveness Refresh:**
  1. **Transport checks (`comms.py:851-904`):** `validate_envelope()` -> `_received_message_ids` dedup -> TTL expiration (`current_timestep > expires_at` when `MESSAGE_TTL_ENABLED=True`) -> `delivery_at <= current_timestep` -> `MessageIntegrityVerifier.verify_checksum(payload)`.
  2. **Receiver checks (`simulation.py:835-875`):** `_validate_telemetry_payload(payload)` -> `sender_id != self.amv_id` -> `_seen_telemetry_ids` dedup -> monotonic watermark check against `max(neighbor_telemetry_seq, reachability_rec.last_seq_num)`.
  3. **Only if (1) and (2) succeed AND `seq_num > reachability_rec.last_seq_num`:** call `on_valid_telemetry_liveness(...)`. *(Explicit `checksum_valid` and `expires_at` guards also live inside `on_valid_telemetry_liveness()` as defense-in-depth for unit-level invocation.)*
  4. **Telemetry cache freshness gate (`simulation.py:873-875`):** After updating `_seen_telemetry_ids` and liveness, apply `if age > TELEMETRY_STALENESS_WINDOW: return {"accepted": False, "reason": "stale", ...}`.
- **Summary of Cases:**
  - **Valid, newer envelope with stale payload (`age > 10`, TTL disabled):** Refreshes link liveness (`seq_num > last_seq_num`), preserves `neighbor_telemetry` unmutated (`"stale"` rejected for kinematic cache).
  - **Duplicate / Out-of-order (`seq_num <= rec.last_seq_num`) / Invalid / Expired / Bad Checksum:** Rejected strictly before liveness update; never refreshes `last_msg_received_timestep` or `consec_rx`.

### 4.2 Meaning of `REACHABLE` and Downstream Stale-State Semantics

**CRITICAL DEFINITION:** `REACHABLE` is strictly a **local communication-observation state** indicating that a valid monotonic transmission from the peer arrived recently at the local receiver within configured silence hysteresis bounds. It **does not** prove the sender is currently operational at timestep `t` or that its cached kinematic/fault state is up to date.

Downstream Stage 2C-3 / 2C-4 / 2C-5 / 2C-6 consumers MUST distinguish four local epistemic situations:

| Observed Local Evidence | Epistemic Meaning | Mandatory Rule for Future Coordination Stages |
| :--- | :--- | :--- |
| **`REACHABLE` + fresh `neighbor_telemetry` (`is_stale == False`)** | Link recently delivered a frame AND cached position/fault/energy/task data is $\le 10$ steps old. | Normal local knowledge; safe for bidding estimation, utility evaluation, and local coordination. |
| **`REACHABLE` + stale/missing `neighbor_telemetry` (`is_stale == True`, e.g., delayed `age > 10`)** | Proves a valid transmission was delivered at the receiver recently, **NOT** that sender is alive *now* or that old state reflects current position/energy/task! | Consumers MUST NOT trust stale kinematic/fault/availability fields as live state; treat peer state conservatively (exclude from optimistic assumption or wait for fresh snapshot / `state_sync`). |
| **Sustained Silence (`SUSPECT` / `UNREACHABLE`)** | Recent communication has paused beyond expected threshold. | Cannot distinguish acoustic fade/obstruction, geometric partition, or dead peer; `SUSPECT` avoids premature lease fencing, while `UNREACHABLE` permits partition-aware local fallback without claiming peer physical destruction. |
| **Peer Energy Depletion or Hardware Crash** | `main.py:107` halts telemetry when `energy <= 0.0`. Observed silence at receivers is **indistinguishable** from network partitioning. | Stages 2C-5/2C-6 must enforce ownership leases/epochs safely against the possibility that a silent `UNREACHABLE` peer is merely partitioned and may later reconnect. |

---

## 5. Mathematical Resolution of Recovery Streak, Residence Time, and EWMA

### 5.1 Resolving Contradiction #1: Uniform 3-Step Residence Across Every Transition

- **Policy Chosen:** Retain **`REACHABILITY_MIN_RESIDENCE_STEPS = 3` uniformly on EVERY state transition** (zero exceptions, including `UNREACHABLE -> SUSPECT`), paired with **`REACHABILITY_RECOVERY_STREAK = 4`** and **`LINK_QUALITY_RECOVER_THRESHOLD = 0.55`**.
- **Rule for Early Packets Inside `UNREACHABLE` Residence (`res_elapsed < 3`) and Recovery Sequence Continuity:**
  Every valid fresher packet (`seq_num > prev_seq`) **always** refreshes `last_seq_num`, `last_telemetry_timestamp`, `last_msg_received_timestep`, resets `missed_intervals = 0`, rewards `link_quality_ewma` (once per timestep), and updates `consecutive_recent_receipts` strictly by continuity (`+= 1` only if `seq_num == prev_seq + 1` on a new timestep, else reset to `1` on sequence gap `seq_num > prev_seq + 1`), **even while held in `UNREACHABLE`** during `res_elapsed < 3`. State transitions remain suppressed until `t - last_state_change_timestep >= 3`. Subsequent `SUSPECT -> REACHABLE` promotion requires `consec_rx >= 4` (four consecutive sequence numbers without gaps or intervening missed intervals), `ewma >= 0.55`, AND `res_elapsed >= 3`.
- **Three Exact Packet-by-Packet Recovery Traces (`I = 1`, `alpha = 0.20`, `ewma_0 = 0.018` after 18 silent steps, `t_u = 28`, `prev_seq = 100`):**
  - **Trace A — Post-Residence Recovery Without Gaps (`t_r = 35`, `res_elapsed = 7 >= 3`, post-outage `seq = 119, 120, 121, 122`):**
    - `t=35` (`seq=119`, gap across outage): `consec_rx=1`, `ewma=0.214`, `res=7 >= 3` $\to$ **`UNREACHABLE -> SUSPECT`** (`last_change=35`).
    - `t=36` (`seq=120 == 119+1`): `consec_rx=2`, `ewma=0.372`, `res=1 < 3` $\to$ stays `SUSPECT`.
    - `t=37` (`seq=121 == 120+1`): `consec_rx=3`, `ewma=0.497`, `res=2 < 3` $\to$ stays `SUSPECT`.
    - `t=38` (`seq=122 == 121+1`): **`consec_rx=4 >= 4`, `ewma=0.598 >= 0.55`, `res=3 >= 3`** $\to$ **`SUSPECT -> REACHABLE`** (`last_change=38`).
  - **Trace B — Early Contiguous Arrival 1 Step After Entering `UNREACHABLE` (`t_1 = 29`, `t_u = 28`, `seq = 101..106`):**
    - `t=29` (`seq=101`): `consec_rx=1`, `ewma=0.214`, `res=1 < 3` $\to$ stays **`UNREACHABLE`** (`last_change=28`).
    - `t=30` (`seq=102`): `consec_rx=2`, `ewma=0.372`, `res=2 < 3` $\to$ stays **`UNREACHABLE`** (`last_change=28`).
    - `t=31` (`seq=103`): `consec_rx=3`, `ewma=0.497`, **`res=3 >= 3`** $\to$ **`UNREACHABLE -> SUSPECT`** (`last_change=31`).
    - `t=32` (`seq=104`): `consec_rx=4`, `ewma=0.598`, `res=1 < 3` $\to$ stays **`SUSPECT`**.
    - `t=33` (`seq=105`): `consec_rx=5`, `ewma=0.678`, `res=2 < 3` $\to$ stays **`SUSPECT`**.
    - `t=34` (`seq=106`): **`consec_rx=6 >= 4`, `ewma=0.743 >= 0.55`, `res=3 >= 3`** $\to$ **`SUSPECT -> REACHABLE`** (`last_change=34`).
  - **Trace C — Sequence Gap During Recovery (`seq = 101, 102, 105, 106` then `107, 108` from `UNREACHABLE` at `t_r = 35`, `prev_seq = 90`):**
    - `t=35` (`seq=101`): gap from `90` $\to$ `consec_rx=1`, `UNREACHABLE -> SUSPECT` (`last_change=35`, `ewma=0.214`).
    - `t=36` (`seq=102 == 101+1`): `consec_rx=2`, `ewma=0.372` $\to$ stays `SUSPECT`.
    - `t=37` (`seq=105 != 102+1`): gap skipping `103, 104` $\to$ liveness & `last_seq=105` update, EWMA advances (`0.497`), **streak resets to `consec_rx = 1`** $\to$ stays `SUSPECT`.
    - `t=38` (`seq=106 == 105+1`): `consec_rx=2 < 4` (even though `ewma=0.598 >= 0.55` and `res=3 >= 3`) $\to$ **blocks recovery**, stays **`SUSPECT`**!
    - `t=39..40` (`seq=107, 108`): `consec_rx=3` then **`4 >= 4`** (`seq=105, 106, 107, 108`), `ewma >= 0.55`, `res >= 3` $\to$ restores **`REACHABLE`** (`t=40`). *(And if another gap occurs before `107`, streak resets at `107` and recovers only at `110`.)*

### 5.2 Resolving Contradiction #2: Silence-Only Suspect Trigger + Supporting/Recovery EWMA

- **Policy Chosen:** **`silence_age` (with phase-aligned `missed_intervals`) exclusively controls `REACHABLE -> SUSPECT` (`T_suspect = 8`) and `SUSPECT -> UNREACHABLE` (`T_unreach = 18`).** `link_quality_ewma` does **not** trigger `REACHABLE -> SUSPECT`; it serves cleanly as (a) continuous supporting link-quality telemetry for consumers/metrics, and (b) a mandatory stability gate (`ewma >= 0.55`) alongside `K_recover = 4` for `SUSPECT -> REACHABLE` recovery.
- **Exact Decay Table from Healthy (`ewma = 1.0`, `ALPHA = 0.20`) at `I = 1`:**
  - Miss 1–7 (`ewma = 0.800, 0.640, 0.512, 0.410, 0.328, 0.262, 0.210`): Stays **`REACHABLE`** deterministically across every isolated or <8-step packet drop; no premature flip at Miss 5!
  - Miss 8 (`ewma = 0.168`, `silence_age = 8 >= 8`, `missed_intervals = 8`): Transitions cleanly to **`SUSPECT`** at exact step `8`.
  - Miss 18 (`ewma = 0.018`, `silence_age = 18 >= 18`, `missed_intervals = 18`, `res = 10 >= 3`): Escalates to **`UNREACHABLE`** at exact step `18`.
- **Behavior Across Loss Regimes:**
  - *Isolated loss (`1..7` drops):* Stays `REACHABLE`; exact suspect boundary `T_suspect = 8` holds universally independent of prior EWMA history.
  - *Sustained loss (`8..17` steps):* Enters `SUSPECT` (`DEGRADED`) deterministically at step `8`, avoiding `UNREACHABLE` below `18`.
  - *Intermittent loss (`1` delivered, `5` dropped):* (a) Once in `SUSPECT` (after an 8-step fade or prior outage), `consec_rx` peaks at `1 < 4` and steady-state `ewma` oscillates in `[0.089, 0.271] < 0.55`, pinning the link safely in `SUSPECT` (`DEGRADED`) with zero recovery-crash flapping; (b) if gaps remain `< 8` from healthy start, state stays `REACHABLE` per exact `T_suspect = 8` contract while `link_quality_ewma` drops visibly below `0.30` as supporting quality indicator.
  - *Outage Recovery:* Requires `4` consecutive monotonic receipts + `res_elapsed >= 3` + `ewma >= 0.55`, preventing single stray packets from restoring `REACHABLE`.

---

## 6. Physical Bandwidth Abstraction vs. Threshold Reality (Stage 2B Model Analysis)

At Stage 2B defaults (`TELEMETRY_MSG_BITS = 512`, `ACOUSTIC_BITRATE_BPS = 2400.0`, `TIMESTEP_DURATION_MS = 100`, `TELEMETRY_INTERVAL_STEPS = 1`):
- **Single-packet serialization time:** $\tau_{\text{ser}} = 512 / 2400 = 213.33\text{ ms}$.
- **Offered telemetry rate per directional neighbour link at `I = 1`:** $512\text{ bits} / 0.1\text{ s} = 5,120\text{ bps} > 2,400\text{ bps}$ ($2.13\times$ physical modem line rate per neighbour, before multiplying by neighbour degree or negotiation traffic).
- **Critical Simulator Abstraction (`comms.py:477-529, 666-675`):** Stage 2B does **not** implement a shared serial TX buffer that accumulates queueing delay across consecutive timesteps when offered load exceeds `2,400 bps`. Instead, `CommsMesh` computes per-message `serialization_ms = 213.33` + `propagation_ms` ($\le 409\text{ ms}$ in 600 m OceanEnvironment) + `processing_ms = 10` + `jitter_ms` independently per packet, while enforcing congestion as an immediate per-link count cap (`MAX_MESSAGES_PER_LINK = 5` messages/link/step, dropping excess instantaneously).
- **Consequence for Observer Thresholds:**
  1. Proposed timeouts (`8` / `18` steps) are derived strictly against **Stage 2B's per-message latency-offset + immediate-count-drop channel model**, **not** a continuous finite-bitrate shared-channel serialization queue. Do **not** claim physical 2,400 bps multi-packet saturation validation from `213.33 ms` per-packet latency arithmetic.
  2. Under `CommsMesh`, over-subscribing links manifests either as immediate `"congestion"` drops (above `5` msgs/link/step—extending receiver silence by $+I$ per dropped frame) or Bernoulli `packet_loss` (`_packet_loss_prob`), both captured directly by `T_suspect = 8` / `T_unreach = 18` via missed arrivals.
  3. **Telemetry Interval & Bandwidth Limitation (Stage 2C-7 Experimental Guidance):** Setting `TELEMETRY_INTERVAL_STEPS >= 3` brings per-link telemetry-only offered load below `2,400 bps` ($512 / 0.3\text{ s} = 1,707\text{ bps}$ at `I = 3`; $1,024\text{ bps}$ at `I = 5`). **However**, this does **not** guarantee that aggregate traffic (multi-neighbour broadcasts plus `auction`, `outbid`, `edmc`, `cbba`, `deadlock_alert`, or `state_sync` messages sharing the acoustic medium) stays below `2,400 bps`, because Stage 2B does **not** implement cumulative shared TX serialization queueing across steps. `I >= 3` is therefore proposed strictly as a practical **experimental starting point** for Stage 2C-7 channel-load sweeps, not a physically validated aggregate capacity guarantee.

---

## 7. Local Connectivity Classifications & Updated Pseudocode

**[PROPOSED]** Four strictly local states (zero global graph knowledge):
- **`NO_PEERS_DISCOVERED`**: `len(neighbor_reachability) == 0`. Distinct from losing discovered peers; sets `startup_isolated = (current_timestep > PARTITION_STARTUP_GRACE_STEPS)`.
- **`CONNECTED`**: `|known_peers| >= 1` and `|reachable_peers| == |known_peers|`.
- **`DEGRADED`**: `|known_peers| >= 1`, `(|reachable_peers| + |suspect_peers|) >= 1`, and `(|suspect_peers| + |unreachable_peers|) >= 1`.
- **`ISOLATED`**: `|known_peers| >= 1`, `|reachable_peers| == 0`, and `|suspect_peers| == 0` (every known peer is `UNREACHABLE`).
- **`is_locally_partitioned() -> bool`**: `len(unreachable_peers) >= 1` (local inference that $\ge 1$ previously discovered peer is unreachable beyond `T_unreach`; covers `ISOLATED` and `DEGRADED`-with-unreachable-peer; **not** global partition proof).
- **`is_locally_isolated() -> bool`**: `local_connectivity_state == "ISOLATED"`.

```python
# Inside AMV (simulation.py) — ZERO access to comms, comms.graph, or sibling AMVs.
def on_valid_telemetry_liveness(
    self,
    sender_id: int,
    received_timestep: int,
    msg_seq: int,
    msg_ts: int,
    expires_at: Optional[int] = None,
    checksum_valid: bool = True,
) -> bool:
    if not getattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False):
        return False
    if not checksum_valid:
        return False
    if expires_at is not None and getattr(config, "MESSAGE_TTL_ENABLED", False) and received_timestep > expires_at:
        return False
    if sender_id == self.amv_id or msg_seq < 1:
        return False

    rec = self.neighbor_reachability.get(sender_id)
    if rec is None:
        self.neighbor_reachability[sender_id] = NeighborReachabilityRecord(
            neighbor_id=sender_id,
            state="REACHABLE",
            first_heard_timestep=received_timestep,
            last_msg_received_timestep=received_timestep,
            last_telemetry_timestamp=msg_ts,
            last_seq_num=msg_seq,
            missed_intervals=0,
            consecutive_recent_receipts=1,
            last_state_change_timestep=received_timestep,
            link_quality_ewma=1.0,
        )
        self._rx_this_step.add(sender_id)
        return True

    if msg_seq <= rec.last_seq_num:
        return False

    prev_seq = rec.last_seq_num
    rec.last_seq_num = msg_seq
    if msg_ts > rec.last_telemetry_timestamp:
        rec.last_telemetry_timestamp = msg_ts
    rec.last_msg_received_timestep = received_timestep
    rec.missed_intervals = 0

    is_contiguous = (msg_seq == prev_seq + 1)
    if not is_contiguous:
        # Sequence gap detected (e.g. missed emissions): restart recovery streak from this packet.
        rec.consecutive_recent_receipts = 1

    if sender_id not in self._rx_this_step:
        if is_contiguous:
            rec.consecutive_recent_receipts += 1
        alpha = config.LINK_QUALITY_EWMA_ALPHA
        rec.link_quality_ewma = alpha * 1.0 + (1.0 - alpha) * rec.link_quality_ewma
        self._rx_this_step.add(sender_id)

    res_elapsed = received_timestep - rec.last_state_change_timestep
    if rec.state == "UNREACHABLE":
        if res_elapsed >= config.REACHABILITY_MIN_RESIDENCE_STEPS:
            if (
                config.REACHABILITY_RECOVERY_STREAK == 1
                and rec.link_quality_ewma >= config.LINK_QUALITY_RECOVER_THRESHOLD
            ):
                rec.state = "REACHABLE"
            else:
                rec.state = "SUSPECT"
            rec.last_state_change_timestep = received_timestep
    elif rec.state == "SUSPECT":
        if (
            rec.consecutive_recent_receipts >= config.REACHABILITY_RECOVERY_STREAK
            and rec.link_quality_ewma >= config.LINK_QUALITY_RECOVER_THRESHOLD
            and res_elapsed >= config.REACHABILITY_MIN_RESIDENCE_STEPS
        ):
            rec.state = "REACHABLE"
            rec.last_state_change_timestep = received_timestep
    return True


def step_reachability_monitor(self, current_timestep: int):
    if not getattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False):
        return
    interval = max(1, int(config.TELEMETRY_INTERVAL_STEPS))

    for nid in sorted(self.neighbor_reachability.keys()):
        rec = self.neighbor_reachability[nid]
        if nid not in self._rx_this_step:
            silence_age = max(0, current_timestep - rec.last_msg_received_timestep)
            if silence_age > 0 and silence_age % interval == 0:
                rec.missed_intervals += 1
                rec.consecutive_recent_receipts = 0
                rec.link_quality_ewma = (1.0 - config.LINK_QUALITY_EWMA_ALPHA) * rec.link_quality_ewma

            res_elapsed = current_timestep - rec.last_state_change_timestep
            if rec.state == "REACHABLE":
                if (
                    silence_age >= config.REACHABILITY_SUSPECT_STEPS
                    and rec.missed_intervals >= (config.REACHABILITY_SUSPECT_STEPS // interval)
                    and res_elapsed >= config.REACHABILITY_MIN_RESIDENCE_STEPS
                ):
                    rec.state = "SUSPECT"
                    rec.last_state_change_timestep = current_timestep
            elif rec.state == "SUSPECT":
                if (
                    silence_age >= config.REACHABILITY_UNREACHABLE_STEPS
                    and rec.missed_intervals >= (config.REACHABILITY_UNREACHABLE_STEPS // interval)
                    and res_elapsed >= config.REACHABILITY_MIN_RESIDENCE_STEPS
                ):
                    rec.state = "UNREACHABLE"
                    rec.last_state_change_timestep = current_timestep

    self._rx_this_step.clear()
    self._update_local_connectivity_state(current_timestep)
```

---

## 8. Final Reconciled Testing Matrix (`tests/test_stage2c_reachability.py`)

All AMV-decision tests below assert zero access to `comms.graph`, global `amvs`, or sibling `AMV` objects.

| # | Scenario | Setup | Expected Neighbour State | Expected Connectivity & Flags | Counters, EWMA & Watermarks | Oracle Guard |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Never-discovered neighbours** | Out-of-range solo AMV (`t=1..20`). | Empty `{}`. | `NO_PEERS_DISCOVERED`, `is_locally_partitioned=False`, `is_locally_isolated=False`; `startup_isolated=True` when `t > 12`. | Zero records, zero transitions. | **No** |
| 2 | **Discovered neighbours -> unreachable** | 3-AUV clique runs within `200 m` for `t = 1..10`; at `t = 10` (`FAULT_UPDATE_INTERVAL`), move AMV 0 > `600 m` out of range (and test second subcase manually severing `comms.graph` edges after `t = 10`). Note: frames already queued at `sent_at <= 10` remain in `_message_queue` and may still arrive up to `10 + D_bound` (`t_last <= 15` under `5`-step default ocean delay). | Silence transitions are measured strictly from `t_last` (last accepted valid receipt at AMV 0): `{1, 2}` stay `REACHABLE` for `t <= t_last + 7`, move to **`SUSPECT`** at exact `t = t_last + 8` (`last_change = t_last + 8`), and move to **`UNREACHABLE`** at exact `t = t_last + 18` (`res = 10 >= 3`). | `CONNECTED -> DEGRADED -> ISOLATED`; `is_locally_partitioned=True`, `is_locally_isolated=True` at `t_last + 18`. | `missed_intervals = 18` (`t_last + 18`); `ewma = 0.018`. Confirms in-flight frames are NOT cut mid-flight by graph teardown. | **No** |
| 3 | **One lost packet** | Drop 1 packet (`t=11`), resume `t=12`. | Stays `REACHABLE` (`1 < 8`). | `CONNECTED`, `is_locally_partitioned=False`. | `missed: 0->1->0`, `ewma: 1.0->0.80->0.84`. | **No** |
| 4 | **Consecutive lost packets** | (a) Drop `7` packets (<8); (b) Drop `9` packets (>=8, <18); (c) Drop `20` packets (>=18). | (a) Stays `REACHABLE` (proves EWMA `0.210` does NOT trigger early at miss 5!); (b) Enters `SUSPECT` at Miss 8; (c) Enters `UNREACHABLE` at Miss 18. | (a) `CONNECTED`; (b) `DEGRADED` (`is_locally_partitioned=False`); (c) `ISOLATED` (`True`). | Transitions strictly match exact step counts `8` and `18`. | **No** |
| 5 | **High propagation delay** | Pair near `580 m` (`TX_SERIALIZATION_DELAY_ENABLED=True`, `JITTER=250ms`, `L1 <= 9`, `MESSAGE_TTL_ENABLED=False`). | Stays `REACHABLE` in steady delayed flow; transient gap $< 8$ stays `REACHABLE`. | `CONNECTED`, `is_locally_partitioned=False`. | `last_msg_rx` tracks delayed arrivals (`age <= 9`). | **No** |
| 6 | **Queue congestion** | Flood non-telemetry msgs hitting `MAX_MESSAGES_PER_LINK=5` over `6` steps (<8), then clear link. | Stays `REACHABLE` (`missed = 6 < 8`) while EWMA dips supporting quality (`0.262`); recovers smoothly. | `CONNECTED`, `is_locally_partitioned=False`. | `comms.congestion_drops > 0`; `missed` resets to `0`. | **No** |
| 7 | **Temporary packet loss** | (a) `50%` loss burst with max silent gap `5` steps; (b) `10`-step loss burst (`8..17` window), then clean recovery. | (a) Stays `REACHABLE`, EWMA reports quality dip; (b) Enters `SUSPECT` at Miss 8, never `UNREACHABLE`, recovers on 4 clean packets. | (a) `CONNECTED`; (b) `DEGRADED -> CONNECTED` (`is_locally_partitioned=False` throughout). | Never crosses `UNREACHABLE`; `ewma` accurately tracks burst loss. | **No** |
| 8 | **Delayed newer packet (> cache staleness window)** | `MESSAGE_TTL_ENABLED=False`, valid packet with `seq_num = last + 5` and `age = 13 > 10`. | Refreshes liveness (`last_msg_rx=t`, `last_seq_num+=5`), keeps `neighbor_telemetry` unmutated (`reason="stale"`). Doc invariant: `REACHABLE` is comms status only! | Prevents `DEGRADED -> ISOLATED`. | `rec.last_seq_num` advances while cached `neighbor_telemetry` stays stale. | **No** |
| 9 | **Scenario D — Duplicate & out-of-order delayed delivery** | Replay same `message_id`/`seq_num`; also deliver newer `seq=105` followed by older delayed `seq=103` (including when `seq=105` was stale-rejected from cache!). | Delayed/duplicate packet strictly rejected (`msg_seq <= last_seq_num`): neither refreshes `last_msg_rx`, nor modifies `ewma`, nor increments `consec_rx`; silence escalation keeps running from `seq=105`. | Escalates to `SUSPECT`/`UNREACHABLE` on schedule. | `last_seq_num` stays `105`; `consec_rx` & `missed_intervals` unaffected. | **No** |
| 10 | **TTL expiration** | `MESSAGE_TTL_ENABLED=True`, `TELEMETRY_TTL_STEPS=10`, injected latency `12 > 10` (`CommsMesh`), plus unit `expires_at` check. | Evicted `"expired"` before inbox; direct call rejects `t > expires_at`. Proceeds to `UNREACHABLE`. | `ISOLATED` (`is_locally_partitioned=True`). | `comms.drop_reasons["expired"] > 0`. | **No** |
| 11 | **Invalid checksum** | `SPOOF_MODE="bypass_checksum"` on `"telemetry"`, plus direct `checksum_valid=False`. | Evicted `"checksum_invalid"`; zero record creation or liveness refresh. | `NO_PEERS_DISCOVERED` or unarrested silence escalation. | `comms.drop_reasons["checksum_invalid"] > 0`. | **No** |
| 12 | **Scenario A / Early Arrival — Continuous recovery after outage** | **(a) Scenario A (Continuous post-residence `res >= 3`, `t_u=28, t_r=35`, `ewma=0.018`):** deliver 4 consecutive sequences (`119, 120, 121, 122`) at `t=35..38`; **(b) Early contiguous arrival 1 step after `UNREACHABLE` (`t_u=28`, `101..106` at `t=29..34`):** | **(a)** `119` (`t=35`)->`SUSPECT` (`consec=1`); `120, 121` (`t=36,37`)->`SUSPECT` (`consec=2,3`); `122` (`t=38`, `consec=4, ewma=0.598, res=3`)->**`REACHABLE`**. **(b)** `101, 102` (`t=29,30`) stay **`UNREACHABLE`** (`res=1,2 < 3`) while updating `last_seq/last_msg_rx/consec/ewma`; `103` (`t=31`, `res=3`)->**`SUSPECT`** (`last_change=31`); `104, 105` stay `SUSPECT` (`res=1,2 < 3`); `106` (`t=34`, `res=3, consec=6, ewma=0.743`)->**`REACHABLE`**. Also subcheck same-step `[101, 102]` does not inflate `consec` past `1`. | (a) `ISOLATED -> DEGRADED -> CONNECTED` at `t=38`; (b) `ISOLATED` until `t=31`, `DEGRADED` until `t=34`, then `CONNECTED`. | Enforces uniform 3-step residence + true sequence continuity + same-step non-inflation! | **No** |
| 12b | **Scenario B & C — Sequence gap during recovery & post-gap recovery** | **(B) Gap during recovery:** From `UNREACHABLE` (`res>=3`), deliver `101, 102, 105, 106` across `t=35..38` (missing `103, 104`); **(C) Post-gap recovery:** follow Scenario B either continuously with `107, 108` OR after another gap/reset with `107, 108, 109, 110`. | **(B)** `101`->`SUSPECT` (`consec=1`), `102` (`consec=2`), `105` (gap -> **resets `consec=1`**), `106` (`consec=2 < 4`, even with `ewma=0.598, res=3`) -> **stays `SUSPECT`**! **(C)** Reaches `consec=4` at `108` (continuous `105..108`) or at `110` (post-reset `107..110`) ONLY once full 4-sequence continuity + `ewma >= 0.55` + `res >= 3` hold. | **(B)** Stays `DEGRADED` (`101,102,105,106` does NOT restore `CONNECTED`); **(C)** Transitions `DEGRADED -> CONNECTED` on exact 4th contiguous sequence. | `last_seq_num` advances cleanly on all valid msgs (`105..110`), while `consec` strictly tracks uninterrupted `prev+1` continuity. | **No** |
| 13 | **Intermittent communication** | (a) Post-outage repeating `1` delivered, `5` dropped; (b) From `REACHABLE`, steady `1` delivered, `5` dropped (`gap=6 < 8`). | (a) Stays pinned in **`SUSPECT`** (`consec` resets at 1 < 4, `ewma <= 0.271 < 0.55`, `silence <= 6 < 18`); zero oscillation! (b) Stays `REACHABLE` (`6 < 8`) while `ewma < 0.30` exposes poor quality. | (a) Stable `DEGRADED` (`is_locally_partitioned=False`); (b) `CONNECTED` with low diagnostic EWMA. | Zero `UNREACHABLE <-> REACHABLE` flapping. | **No** |
| 14 | **Multi-group subset split (local inference)** | 4 AUVs `{0,1,2,3}` split `{0,1}` vs `{2,3}` at rebuild step. | On AMV 0: `1`=`REACHABLE`, `{2,3}`=`UNREACHABLE`. | **`DEGRADED`** (`is_locally_partitioned=True`, `is_locally_isolated=False`). | `reachable_peers={1}`, `unreachable_peers={2,3}`. | **No** |
| 15 | **Telemetry disabled** | `NEIGHBOR_REACHABILITY_ENABLED=True`, `TELEMETRY_ENABLED=False`, `TYPED_INBOX_ENABLED=True`. | `validate_stage2c_config()` raises `ValueError`. | N/A | Fail-fast validation. | N/A |
| 16 | **Typed inbox disabled** | `NEIGHBOR_REACHABILITY_ENABLED=True`, `TELEMETRY_ENABLED=True`, `TYPED_INBOX_ENABLED=False`. | `validate_stage2c_config()` raises `ValueError`. | N/A | Fail-fast validation. | N/A |
| 17 | **Interval, delay bound, grace & feature-disabled validation** | Parameterized tests: **(a) Active (`NEIGHBOR_REACHABILITY_ENABLED=True`):** `(I=5, GRACE=12)`; `(JITTER=600, GRACE=12)`; `(I=5, SUSPECT=8)`; `(K_rec=3, T_res=3, I=1)`; `(UNREACH <= D_bound)`; valid `I=5` with `(GRACE=15, SUSPECT=12, UNREACH=24)`; **(b) Disabled (`NEIGHBOR_REACHABILITY_ENABLED=False`):** exact failing combos `(I=5, SUSPECT=8, GRACE=12, JITTER=600)` must STILL PASS `validate_stage2c_config()`. | Active invalid combos raise `ValueError`; active scaled `I=5` passes cleanly; **feature-disabled runs never fail reachability timing/dependency checks**. | N/A | Protects existing Stage 2B/2C-1/legacy configs cleanly (`Tier A` vs `Tier B`). | N/A |
| 18 | **Flags disabled & Standalone non-interference** | (a) Stage 2C-1 check: `PARTITION_AWARE_ENABLED=True, DECENTRALIZED_COORD_ENABLED=False` STILL raises `ValueError`; (b) `(NEIGHBOR_REACHABILITY_ENABLED=True, DECENTRALIZED_COORD_ENABLED=False)` vs all `False` fixed-seed run. | (b) `neighbor_reachability` populates cleanly while tasks, FSM transitions, energy, positions, and `CommsMesh` counters match **bit-for-bit**. | Non-interference & Stage 2C-1 preservation verified. | Identical simulation traces. | **No** |
| 19 | **Legacy communication mode** | `LEGACY_COMMS_MODE=True`, all Stage 2C flags `False`. | Untouched (`{}`). | Untouched. | Exact SmartCom legacy parity. | N/A |
| 20 | **Stage 2B & Stage 2C-1 regressions** | Full existing `tests/test_comms_*.py`, `test_telemetry_pipeline.py`, `test_stage2c_foundation.py`. | Unchanged. | Unchanged. | 100% pass without modifying existing test files. | N/A |
| 21 | **Zero-oracle / Sibling-AMV isolation** | Poison `comms.graph` access & sibling `AMV` attributes outside RX delivery during full multi-AUV run. | Zero oracle/sibling accesses attempted. | Deterministic exact match to unpoisoned run. | Enforced by explicit trap assertions. | **Trapped** |

---

## 9. Explicit Acceptance Criteria and Final Decision

### Acceptance Criteria for Future Stage 2C-2 Implementation

1. `NEIGHBOR_REACHABILITY_ENABLED = False` default; Stage 2B defaults and Stage 2C-1 `PARTITION_AWARE_ENABLED` validator contract completely untouched.
2. Only four local classifications (`NO_PEERS_DISCOVERED`, `CONNECTED`, `DEGRADED`, `ISOLATED`); `PARTIALLY_PARTITIONED` removed.
3. Exact mathematical & sequence alignment across all gates: `T_suspect = 8` (sole suspect trigger), `T_unreach = 18`, `T_min_res = 3` (uniform on all edges including `UNREACHABLE -> SUSPECT`), `K_recover = 4` (requiring **contiguous** sequences `msg_seq == prev_seq + 1` on distinct steps, resetting to `1` on sequence gaps), `EWMA_ALPHA = 0.20`, `Q_recover = 0.55`, `STARTUP_GRACE = 12 >= I + D_bound`.
4. Phase-aligned interval tracking (`silence_age % I == 0`) verified for both `I = 1` and `I > 1` with non-zero propagation delay and delayed/out-of-order deliveries.
5. Zero oracle (`comms.graph` / global components) or sibling `AMV` reads inside AMV methods; legacy & standalone non-interference bit-for-bit verified across the entire testing matrix (Scenarios 1–21 including A–D) plus Stage 2B / 2C-1 suites.

### Remaining Limitations (Explicitly Documented)

1. **Stage 2B Serialization-Capacity Abstraction:** `CommsMesh` charges per-packet `serialization_ms = 213.33 ms` latency independently per message with immediate count drops at `MAX_MESSAGES_PER_LINK = 5`, without cumulative serial TX queueing across consecutive timesteps; `TELEMETRY_INTERVAL_STEPS >= 3` keeps per-link telemetry-only load below `2,400 bps` as an experimental starting point for Stage 2C-7, **not** an aggregate telemetry-plus-negotiation capacity guarantee.
2. **Non-Ocean Direct Fallback Envelope:** Default startup-grace/timeout bounds assume Stage 2B's `OceanEnvironment` acoustic range ($\le 600\text{ m}$); multi-kilometer fallback runs (`ACOUSTIC_RANGE = 3000 m`) must supply correspondingly larger thresholds.
3. **FLP Asynchronous Silence Ambiguity & 10-Step Rebuild Quantization:** Local silence cannot distinguish `energy <= 0.0` death or total interference from network partitioning, and ground-truth `comms.rebuild_graph` updates every `FAULT_UPDATE_INTERVAL = 10` steps (`main.py:567,643`).

### Final Recommendation

**READY FOR IMPLEMENTATION**
