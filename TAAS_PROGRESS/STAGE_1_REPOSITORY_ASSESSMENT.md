# Stage 1 Repository Assessment — ACM TAAS Journal Extension

**Branch:** `taas-journal` (branched from untouched baseline `main` at `cefcc6a334db62f0d76678af076db233bcebe158`)  
**Scope:** Read-only repository inspection, test baseline verification, and Stage 2 readiness assessment (zero core simulation/ML/security source edits made in Stage 1).

---

## 1. Current Repository Architecture

### 1.1 Module Map
| Module | Lines | Responsibility |
|---|---:|---|
| `config.py` | 201 | Central hyperparameters: dataset, CNN training, sim physics, comms, auction/EDMC, DVL, stress, security, open-set |
| `preprocess.py` | 130 | Loads 980 CSVs (`Dataset/Dataset/train`), segments `(50, 7)` windows (`stride=10`), splits 70/15/15, fits z-score scaler |
| `model.py` | 52 | `FaultClassifier` 1D-CNN (`Conv1d 7->64->128` + GAP 128-dim features + `FC 128->64->5`) |
| `train.py` | 155 | Class-weighted CrossEntropy training, Adam, early stopping; outputs `fault_classifier_best.pt` and `scaler.pkl` |
| `openset.py` | 208 | `OpenSetDetector` (per-class 128-dim Mahalanobis distance, $\epsilon=10^{-4}I$) + `generate_synthetic_compound_faults` |
| `physics.py` | 118 | `OceanEnvironment`: sigmoid thermocline (`80 m`), hydrostatic pressure, Mackenzie (1981) sound speed, buoyancy, random-walk current drag, pressure fault multiplier, depth-dependent acoustic range |
| `comms.py` | 296 | `CommsMesh`: 3D range graph, logistic PLP + thermocline penalty, per-link cap (`5`/step), HMAC verification, priority/latency queueing, $\lambda_2$ algebraic connectivity |
| `simulation.py` | 628 | `Task` and `AMV`: 7-state LFSM (`Homing, Assignment, Reaching, Serving, Idle, Deadlock, Patrol`), 3-phase dive profile, DVL drift & surface GPS reset, CSV sensor replay, CNN inference, movement, serving dwell, local deadlock & reallocation checks |
| `consensus.py` | 600 | `compute_benefit` (Eq. 20) + `MieleConsensus`: Jacobi-style price auction, dummy tasks, unilateral local pausing, EDMC max-consensus, gossip alerts, reallocation |
| `cbba.py` | 520 | `CBBAAllocator`: path-dependent benefit, bundle construction (`len <= 15`), Choi et al. (2009) deconfliction, active-task locking at `1e9` |
| `symbolic_rules.py` | 430 | `SymbolicRuleEngine`: 8 deterministic rules (R1 speed cap, R2 depth veto, R3 energy floor, R4 confidence/Mahalanobis gate, R5 collision radius, R6 priority override, R7 fleet audit, R8 escalation) |
| `security/byzantine.py` | 57 | `ByzantineContext`: mutates `amv.fault_state`/`availability` (`mask_fault_state`) or `task.priority_weight` (`inflate_priority`, `SPOOFED_TASK_ID`) during `compute_benefit` |
| `security/message_integrity.py` | 39 | `MessageIntegrityVerifier`: HMAC-SHA256 using global `SHARED_KEY = "swarm_shared_acoustic_key"` |
| `security/trust.py` | 99 | `TrustScoreTracker`: compares 10-step `Reaching` observed speed vs `IMPLIED_SPEED_CAPS[declared_fault_state]`; decays after >2 consecutive violations; strips task at `< 0.4` |
| `security/scenarios.py` | 20 | Adversarial sweep presets |
| `metrics.py` | 172 | 13 post-run KPI calculators + formatted report |
| `main.py` | 1346 | Monolithic simulation driver, stress injection, double CNN/open-set pass, safety screening, logging, plotting, archiving |
| `visualize.py` | 1922 | 19 Matplotlib/Seaborn static & animated plot generators |
| `live3d.py` | 144 | Real-time 3D space-time Matplotlib viewer |
| `run_archiver.py` | 176 | Archives plots and run metadata JSONs to `dashboard_runs/` |
| `dashboard/` | 4 files | Static HTML/CSS/JS dashboard (`index.html`, `app.js`, `style.css`) + `serve.py` HTTP server |
| Sweep & diagnostic scripts | 7 root + 67 `scratch/` | `run_three_way_comparison.py`, `run_cbba_comparison*.py`, `run_recovery_optimization_sweep.py`, `run_openset_experiment.py`, `run_adversarial_test.py`, `diff_logs.py`, plus `scratch/*` |

### 1.2 AST-Verified Internal Module Dependencies
- **Leaves (`config` / none):** `config`, `model`, `security/__init__`, `security/scenarios`, `dashboard/serve`
- **Core physics / ML / comms / security:** `preprocess`, `openset`, `physics`, `simulation`, `symbolic_rules`, `metrics`, `visualize`, `live3d`, `security/byzantine`, `security/message_integrity`, `security/trust` -> depend only on `config`
- **Coordination & comms:**
  - `comms.py` -> `config`, `security.message_integrity`
  - `consensus.py` -> `config`, `security.byzantine`, `simulation` (dynamic import `Task` at `consensus.py:113`)
  - `cbba.py` -> `config`, `security.byzantine`, `consensus` (dynamic `compute_benefit` at `cbba.py:514`), and **`main` (circular import `from main import SymbolicRuleEngine` at `cbba.py:315`)**
- **Orchestration:** `main.py` -> imports all core, comms, consensus, CBBA, security, visualization, and archiver modules.

---

## 2. Existing Functionality & Per-Timestep Execution Flow

At `t=0` (`main.py:77-265`), `main.py` loads `fault_classifier_best.pt`, `scaler.pkl`, and `openset_params.pkl`, initializes 15 tasks and 5 AMVs across $1000\times 1000\text{ m}^2$ (depth $[10, 150]\text{ m}$, initial energy $[80, 100]\%$), constructs `CommsMesh`, and executes an initial auction (`t=0`). For each timestep `t = 1..500` (`main.py:270-1042`):
1. Deliver queued messages (`comms.deliver_messages(t)`), gossip-retransmit `pending_deadlock_alerts` (`auction` only), handle `"outbid"` and `"deadlock_alert"` messages (`278-320`).
2. Increment `deadlock_ticks` and check `DEADLOCK_TIMEOUT` (`322-336`); release completed tasks (`339-348`).
3. Push 1 sensor sample per AMV, increment `waiting_time` on unassigned tasks, apply depth-scaled `IDLE_ENERGY_DRAIN` (`351-359`).
4. Move AMVs (`move_toward_task`) and apply post-hoc speed-cap pull-back (`362-376`), check task arrival (`check_task_reached`), tick serving dwell (`tick_serving`), handle task completions + re-auction (`379-425`), transition idle/stuck AMVs to `Patrol` (`428-463`).
5. Deliver messages again (`466`).
6. Every `FAULT_UPDATE_INTERVAL = 10` steps (`469-609`): run CNN inference **twice** (`amv.update_fault_state` at `478` and explicit `classifier` + `extract_features` + `OpenSetDetector` at `495-505`), update availability, switch CSV class (`maybe_switch_csv`), evaluate R1/R2 and R7/R8, rebuild comms graph, check `check_local_deadlock()`, run EDMC (`auction`) or `run_auction_round` (`cbba`), and **immediately reset `alerted_amvs`** (`593-605`).
7. Apply stress scenarios (`amv_loss`, `comm_blackout`, `mass_fault` at `611-675`), run `should_reallocate()` + R2-R6 screened auction (`688-727`), periodic `t % 5 == 0` auction (`739-782`), centralized `Fix 3` nearest-task force assignment every `t % 10 == 0` (`785-816`), and `TrustScoreTracker` every 10 steps (`900-903`).
8. Log KPIs, telemetry, connectivity $\lambda_2$, and archive plots/JSON via `run_archiver.py`.

---

## 3. Existing Bugs and Technical Limitations

1. **ML Overlapping-Window Data Leakage (`preprocess.py:84-96`, Critical):**
   - `_apply_sliding_window()` (`WINDOW_SIZE=50`, `STRIDE=10`, 80% overlap) runs **before** `train_test_split`, placing `901/901` test recordings (`88.25%` of test windows directly adjacent to a training window from the same CSV) in `train`.
   - Re-evaluating `fault_classifier_best.pt` on the leaked split yields `97.69%` (`2,161/2,212`, paper claims `97.97%`), whereas a **true recording-level 70/15/15 split (`686/147/147` CSVs)** yields **`77.88%`** (`1,725/2,215`, macro F1 `0.7750`), and the saved checkpoint scores **`82.35%`** (`3,042/3,694`) on the untouched `Dataset/Dataset/test` folder (`245` CSVs, `0` MD5 duplicates).
2. **Open-Set Performance & Transition False Alarms (`openset.py:141-208`, High):**
   - Mahalanobis AUROC (`0.8204`) vs MSP (`0.7983`) achieves only **`18.52%` recall** at $\tau=15.00$ (`3.30%` test FPR), while sliding windows straddling fault transitions (25+25 samples) trigger **`6.60%–15.80%` false alarms**.
3. **Packet-Loss Sigmoid Scaling Bug (`comms.py:45-49`, High):**
   - `_packet_loss_prob` uses `-(distance - 0.7 * rng) / 300.0` (a `300.0` denominator leftover from `ACOUSTIC_RANGE=3000` while actual `eff_range` is `400–600 m` in `physics.py:113-118`). This produces **19.8% packet loss at 0 m (`z=0`) and 28.2% at 0 m (`z=150`)**, violating its docstring (`"near 0 below 70% range"`).
   - Also: `physics.py:115` docstring (`3000 -> 1800 m`) and `config.py:146` (`<10 m` vs `simulation.py:183` `<16.0 m`) are out of sync; `simulation.py:412-454` never prevents `energy <= 0` vehicles from moving; `symbolic_rules.py:131` hardcodes `CONFIDENCE_THRESHOLD = 0.60` vs `0.40` in the paper.
4. **Zero-Delay Negotiation & Missing Telemetry Transport (`comms.py:164-167`, High):**
   - `"auction"`, `"edmc"`, `"cbba"` messages set `delivery_ts = current_timestep` (0 latency); **zero telemetry packets** are ever transmitted via `comms.send_message()`.
5. **Global-State Cross-AUV Shortcuts (`AUDIT_REPORT.md` §4, Critical):**
   - `consensus.py:466-479` (EDMC global `all_equal` oracle + centralized `has_alert`), `consensus.py:131-148, 201-207, 303-310, 333-348, 495-505` (direct `local_prices`/`local_assignments` writes and fleet-wide alert queueing), `symbolic_rules.py:186-210, 231-236, 256-265` (R5/R6/R7 iterating `all_amvs`), `consensus.py:49-60` & `cbba.py:69-78` (`a.tasks_done`), `main.py:563-585` (`[FAST PATH]`), `main.py:785-816` (`Fix 3` centralized dispatcher), and `security/trust.py:21-98` (global `trajectory_log` & `fsm_history`).
6. **CBBA Fairness & Baseline Reproducibility (`cbba.py:147, 315, 329`, `comms.py:140-160, 234-240`, High):**
   - `cbba.py:147` calls `deliver_messages` *before* Phase 3 broadcast (`cbba.py:382-392`); bundle length is unbounded (`15`); `comms.py` grants 2 retries + priority queue sorting to `auction`/`vanilla_auction` but only 1 retry to `cbba`; `cbba.py:315` imports `SymbolicRuleEngine` from `main` (circular).
   - SmartCom Table 1 (`CBBA = 35.7–40.8%`, `25` seeds) has no script/CSV in `cefcc6a` and is not reproduced (`cefcc6a` gives `CBBA = 86.7–91.1%`, `Vanilla = 95.6–100.0%`, `Proposed = 75.6–91.1%` across 3 seeds).
7. **Dead Timeout Mechanism (`main.py:593-605`, `consensus.py:429`, High):**
   - `run_edmc` sets `has_alert = (fsm_state == FSM_DEADLOCK)` and `main.py:593-605` resets `alerted_amvs` on the same `t % 10 == 0` step, ensuring `deadlock_timeout_fires == 0` across all 300 runs in `recovery_optimization_results.csv`.
8. **Incompatible Metrics & Unvetted Harm (`main.py:945-992`, `metrics.py:17-21, 60-66`, High):**
   - `stalled_amv_timesteps` counts `FSM_DEADLOCK` only for `auction` (always `0`) vs broader fault/conflict stalls for `vanilla_auction` & `cbba`; `mean_task_completion_time` has survivorship bias; `task_active_delay` ignores `"unassigned"` waiting; unconstrained allocators pay zero physical harm for energy depletion or deep `sensor_failure` dives.
9. **Dashboard Synchronization Bugs (`dashboard/index.html:721-771`, `dashboard/app.js:1720-1721`, Low-Medium):**
   - Parameters tab displays obsolete values (MLP, 300 m range, 100 m thermocline, +35% penalty, K=15); Benchmark Suite JS filters `"blackout"`/`"byzantine"`/`"baseline"` instead of CSV values `"comm_blackout"`/`"mass_fault"`/`"vanilla_auction"`.

---

## 4. Missing Research Contributions (vs. TAAS Goals)

| Target Contribution | Existing Coverage | Missing for TAAS |
|---|---|---|
| **Contribution 1: Partition-Aware Decentralized Coordination** | Basic `CommsMesh` (`400–600 m` range), `local_prices` dict, `FSM_DEADLOCK`, `run_edmc`, `DEADLOCK_TIMEOUT` config | Neighbor heartbeat & staleness detection; local connected-component estimation; per-component EDMC without global `all_equal`; reachable timeout fallback; post-reconnection state reconciliation; propagation-delayed negotiation; single-AMV comm-loss stress mode |
| **Contribution 2: Insider-Resilient Security & Trust** | Shared-key `MessageIntegrityVerifier` (`HMAC-SHA256`), single-indicator speed `TrustScoreTracker`, surface `30 m` GPS guard, `ByzantineContext` in-memory swap | Per-AUV / per-fleet identity keys (`fleet_auth`), sequence numbers & replay protection, cross-fleet attack test, authority-signed mission task manifests, bid/priority validation, multi-indicator decentralized trust (kinematics + bid-benefit plausibility + message-rate anomaly), adversarial network-payload simulation |
| **Stage 5 Optional Candidates** | Basic DVL drift + static 30 m GPS guard; Mahalanobis OOD | Drift-aware nav integrity monitor; comm/energy-aware allocation utility; $k$-of-$m$ open-set temporal hysteresis; harm model & harm-aware / greedy / Hungarian baselines |
| **Stage 7 Dashboard Extension** | 7-tab telemetry UI (`dashboard/`) | **Mission Simulation & Test Cases** tab showing live/replayed partitions, deadlocks, auth failures, trust decays, and reconnection recovery |

---

## 5. Dependencies & Implementation Order

1. **Stage 2 (Correctness, Reproducibility & Decentralization):** Must come first — fixes ML leakage (`preprocess.py`, `train.py`), `comms.py` PLP/delay/telemetry transport, per-AUV neighbor belief tables (removing all global-state reads), `cbba.py` fairness, unified metrics + harm model, timeout reachability, and open-set hysteresis (`openset.py`). All later contributions depend on genuine message-gated neighbor beliefs and fair metrics.
2. **Stage 3 (Partition-Aware Coordination):** Builds on Stage 2's message-gated `comms.py` + `consensus.py` neighbor beliefs to implement heartbeats, component-local EDMC, working `DEADLOCK_TIMEOUT`, and merge reconciliation.
3. **Stage 4 (Insider-Resilient Security & Trust):** Builds on Stage 2/3 delivered messages to add per-AUV/fleet auth, anti-replay, signed task manifests, and multi-indicator neighbor trust.
4. **Stage 5 (Conditional Improvements):** Evaluates comm/energy-aware allocation and drift-aware nav integrity strictly via ablation against Stage 2–4 baselines.
5. **Stage 6 (25+ Seed Experimental Validation)** -> **Stage 7 (Dashboard Test-Case Tab & Research Docs)**.

---

## 6. Existing Tests and Current Verification Status

**Repository cleanliness before edits:** `HEAD` is `cefcc6a334db62f0d76678af076db233bcebe158`; `main` is unmodified. `tests/` contains **no `.py` test files** (only stale `__pycache__/conftest.*.pyc` and `test_fleet_auth.*.pyc` from an uncommitted Nov 21 session). Running Python updated tracked `*.pyc` files in `__pycache__/`, `scratch/__pycache__/`, and `security/__pycache__/`; zero `.py` files were modified.

**Commands executed in Stage 1 on `taas-journal` (`cefcc6a`):**
1. **`python -B -m py_compile ...`** (all 22 core/security/dashboard Python files): **Exit code 0** (all compile cleanly).
2. **`pytest -q -ra --ignore=scratch`**: **`2 passed, 1 warning in 9.89s`** (`run_adversarial_test.py::test_regression` and `test_byzantine`; `PytestReturnNotNoneWarning` on `test_regression`).
3. **`pytest -q -ra scratch/test_trust_fsm_states.py scratch/test_gps_threshold_100.py`**: **`2 passed in 7.16s`**.
4. **`pytest -q -ra`** (full default discovery): **`4 passed, 11 warnings, 1 error in 61.71s`**:
   - Error: `scratch/test_thresholds.py::test_threshold` — `fixture 'thresh' not found` (test helper expects parameter `thresh` and executes 7 full simulations at module import time).
5. **Stage 1 Baseline Timing (measured earlier on `cefcc6a`, headless CPU):** Single 500-step run takes **14.50 s** (`auction`), **5.68 s** (`cbba`), **1.31 s** (`vanilla_auction`); 3-seed × 4-scenario × 3-allocator sweep (`36` runs) took **116.3 s** (`Proposed 75.6–91.1%`, `Vanilla 95.6–100.0%`, `CBBA 86.7–91.1%`).

---

## 7. Risks and Compatibility Concerns

- **SmartCom Preservation:** Existing conference logic must remain runnable/documented; Stage 2+ enhancements must use explicit `config.py` flags (and regression tests) rather than silently breaking compatibility.
- **Tracked `__pycache__/*.pyc` Pollution:** `cefcc6a` tracks binary `.pyc` files despite `.gitignore` containing `*.pyc`. Every Python run dirties `git status`; avoid `git add -A` when committing on `taas-journal` (or untrack `__pycache__` explicitly on `taas-journal` only if approved).
- **Circular Import (`cbba.py:315`):** `from main import SymbolicRuleEngine` creates fragile import coupling when running unit tests without `main`.
- **Single-Process CPU Runtime:** `auction` takes ~`14.5 s/run` (partly due to the duplicate CNN forward pass at `main.py:478` & `495`). Removing the duplicate pass in Stage 2 will speed up 25-seed Stage 6 sweeps significantly.

---

## 8. Recommended Stage 2 Implementation Sequence

1. **Create clean `tests/` suite scaffold & `pytest` config** (ignore `scratch/` or isolate unit tests in `tests/`).
2. **2A — Fix ML recording-level split (`preprocess.py`, `train.py`) & eliminate double CNN pass (`main.py`)**; re-evaluate CNN on val + untouched `Dataset/Dataset/test`; add `tests/test_ml_split.py`.
3. **2F — Harden Open-Set Detector (`openset.py`, `symbolic_rules.py`)** with $k$-of-$m$ temporal hysteresis and aligned confidence threshold (`config.py`); evaluate vs MSP on corrected split.
4. **2B — Fix `comms.py` PLP scaling (`comms.py:48`), sync physics comments/dead-AMV freeze (`simulation.py:412`), and add telemetry message transport + optional propagation-delay flag (`SYNC_NEGOTIATION_DELAY`)**; add `tests/test_comms_physics.py`.
5. **2C — Remove all cross-AUV global reads (`consensus.py`, `symbolic_rules.py`, `main.py`, `cbba.py`, `security/trust.py`)** by introducing per-AUV neighbor belief tables updated strictly from delivered `comms.py` packets and making `Fix 3` / `[FAST PATH]` configurable/off by default; add `tests/test_decentralization.py`.
6. **2D — Fix `cbba.py` Phase 3->2 delivery order, circular import, bundle cap, and `comms.py` retry/queue parity**; add `tests/test_cbba_fairness.py`.
7. **2E — Unify metrics (`stalled_amv_timesteps`, penalized completion, wait+active delay, stress-adjusted energy) + add physical harm counters & Harm-Aware Baseline**; verify `DEADLOCK_TIMEOUT` reachability (`tests/test_metrics_and_timeout.py`).
