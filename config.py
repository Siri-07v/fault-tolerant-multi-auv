"""
config.py — Central configuration for the AUV swarm simulation project.
All tunable constants are defined here; no hardcoded values elsewhere.
"""
import math
import os

# ─── Dataset ───────────────────────────────────────────────────────────────────
DATASET_PATH = os.path.join("Dataset", "Dataset", "train")
DATASET_TEST_PATH = os.path.join("Dataset", "Dataset", "test")
SCALER_PATH = "scaler.pkl"
MODEL_PATH = "fault_classifier_best.pt"

# ─── TAAS Corrected ML Pipeline Artifacts (preserve SmartCom files untouched) ──
ML_SPLIT_MODE = "recording"     # "recording" (leakage-free) | "window_legacy"
ML_SPLIT_SEED = 42
TAAS_ARTIFACTS_DIR = os.path.join("artifacts", "taas")
TAAS_SCALER_PATH = os.path.join(TAAS_ARTIFACTS_DIR, "scaler_taas.pkl")
TAAS_MODEL_PATH = os.path.join(TAAS_ARTIFACTS_DIR, "fault_classifier_taas.pt")
TAAS_SPLIT_METADATA_PATH = os.path.join(TAAS_ARTIFACTS_DIR, "split_metadata.json")
TAAS_EVAL_LOG_PATH = os.path.join(TAAS_ARTIFACTS_DIR, "cnn_eval_log.json")
USE_TAAS_MODEL = False          # Keep False until Stage 2F refits open-set params on TAAS CNN

FAULT_LABEL_MAP = {
    "Normal": ("normal", 0),
    "AddWeight": ("load_fault", 1),
    "PressureGain_constant": ("sensor_failure", 2),
    "PropellerDamage_bad": ("actuator_degraded_severe", 3),
    "PropellerDamage_slight": ("actuator_degraded_mild", 4),
}

INDEX_TO_LABEL = {v[1]: v[0] for v in FAULT_LABEL_MAP.values()}
LABEL_NAMES = [INDEX_TO_LABEL[i] for i in range(5)]

SENSOR_COLUMNS = ["depth", "w_row", "w_pitch", "w_yaw", "a_x", "a_y", "a_z"]

# ─── Preprocessing ─────────────────────────────────────────────────────────────
WINDOW_SIZE = 50
STRIDE = 10
TRAIN_SPLIT = 0.70
VAL_SPLIT = 0.15
TEST_SPLIT = 0.15

# ─── Training ──────────────────────────────────────────────────────────────────
BATCH_SIZE = 64
LEARNING_RATE = 1e-3
MAX_EPOCHS = 100
EARLY_STOPPING_PATIENCE = 10
LR_SCHEDULER_PATIENCE = 5

# ─── Simulation ────────────────────────────────────────────────────────────────
N_AMVS = 5
N_TASKS = 15
MISSION_SPACE = 1000          # meters
SIMULATION_TIMESTEPS = 500
FAULT_UPDATE_INTERVAL = 10    # timesteps
TASK_COMPLETION_RADIUS = 15.0  # meters
ENERGY_INIT_MIN = 80
ENERGY_INIT_MAX = 100
ENERGY_MOVE_COST = 0.1
ENERGY_TASK_COST = 0.5
ENERGY_REALLOC_THRESHOLD = 15

# Speed per fault state (m/timestep)
SPEED = {
    "normal": 5.0,
    "actuator_degraded_mild": 3.0,
    "actuator_degraded_severe": 1.5,
    "sensor_failure": 1.5,
    "load_fault": 4.0,
}

# Availability per fault state
AVAILABILITY = {
    "normal": 1.0,
    "actuator_degraded_mild": 0.65,
    "actuator_degraded_severe": 0.25,
    "sensor_failure": 0.1,
    "load_fault": 0.5,
}

# ─── Comms ──────────────────────────────────────────────────────────────────────
# Communication latency scheduling convention:
#   - Physical acoustic latency (propagation + serialization + processing + jitter)
#     is computed in milliseconds (ms).
#   - Discrete delivery scheduling (sent_at, delivery_at, ttl) uses integer
#     simulation timesteps, where TIMESTEP_DURATION_MS (100 ms) is the configured
#     communication scheduling conversion interval:
#         delay_steps = ceil(latency_ms / TIMESTEP_DURATION_MS)
#   - Scope limit: TIMESTEP_DURATION_MS defines ONLY the acoustic latency
#     scheduling quantum. It does NOT establish a validated global physical-time
#     duration per simulation iteration (AMV movement SPEED in m/timestep, dwell
#     times, fault update intervals, energy drain, and 1-row/step sensor replay
#     remain discrete timestep-indexed parameters without unified wall-clock
#     calibration).
ACOUSTIC_RANGE = 3000         # meters (fallback when depth-aware OceanEnvironment is absent)
SOUND_SPEED = 1500            # m/s (fallback when OceanEnvironment is absent)
TIMESTEP_DURATION_MS = 100    # configured conversion interval (ms) for comms latency scheduling
GRAPH_REBUILD_INTERVAL = 10   # timesteps

# ─── Bidding weights ───────────────────────────────────────────────────────────
BID_W1 = 0.4   # distance
BID_W2 = 0.3   # energy
BID_W3 = 0.3   # availability
BID_AVAILABILITY_THRESHOLD = 0.25
PRIORITY_WEIGHT_MIN = 0.5
PRIORITY_WEIGHT_MAX = 1.5

# ─── CBBA (legacy, kept for reference) ──────────────────────────────────────────
MAX_CONSENSUS_ITERATIONS = 10
ALLOCATOR_MODE = "auction"  # "auction" | "cbba" | "vanilla_auction"
SAVE_PLOTS = True



# ─── Miele et al. benefit function parameters ──────────────────────────────────
BENEFIT_A = 0.15            # sigmoid steepness (shallower = more bidding competition)
BENEFIT_B = 300.0           # sigmoid midpoint (meters, scaled for 1000m space)
BENEFIT_EPSILON_A = 0.001   # auction price increment — slower conflict resolution
BENEFIT_TW = 40             # max waiting time before priority term activates (timesteps)
TASK_DWELL_TIME = 8         # timesteps AMV spends serving before task completes
MAX_AUCTION_ITERATIONS = 6  # fewer iterations, more unresolved conflicts
EDMC_RESET_ON_ASSIGNMENT = True
DEADLOCK_TIMEOUT = 30

# ─── FSM state names ───────────────────────────────────────────────────────────
FSM_HOMING = "Homing"
FSM_ASSIGNMENT = "Assignment"
FSM_REACHING = "Reaching"
FSM_SERVING = "Serving"
FSM_IDLE = "Idle"
FSM_DEADLOCK = "Deadlock"

# ─── Physics / Ocean Environment ───────────────────────────────────────────────
DEPTH_MIN = 10.0              # meters — shallowest operating depth
DEPTH_MAX = 150.0             # meters — deepest operating depth
AMV_VOLUME = 0.05             # m³ — vehicle displaced volume
AMV_MASS = 52.0               # kg — vehicle dry mass
THERMOCLINE_DEPTH = 80.0      # meters — centre of thermocline transition
THERMOCLINE_WIDTH = 20.0      # meters — sigmoid transition width
SURFACE_TEMP = 28.0           # °C
DEEP_TEMP = 4.0               # °C
SALINITY = 35.0               # PSU (practical salinity units)
DRAG_INFLUENCE = 0.05         # fraction of current added to movement
DEPTH_FAULT_ESCALATION_PROB = 0.008  # per-timestep chance at high pressure

# ─── Depth-aware Communications ────────────────────────────────────────────────
ACOUSTIC_RANGE_SURFACE = 600   # meters at surface
ACOUSTIC_RANGE_DEEP = 400      # meters at 150m depth
THERMOCLINE_PENALTY = 0.15     # extra packet loss across thermocline
EPSILON_LAMBDA = 0.05          # algebraic connectivity threshold

# ─── Stage 2B: Communication Model Extensions (SmartCom defaults preserved) ────
LEGACY_COMMS_MODE = True            # True preserves SmartCom comms behavior by default

# Normalized logistic packet-loss model: plp(d, R) = 1 / (1 + exp(-(d/R - u0) / s))
PLP_NORMALIZED_ENABLED = False      # False keeps legacy 300m scale; True normalizes by range R
PLP_MIDPOINT_FRACTION = 0.70        # Normalized range midpoint u0 (50% loss at 0.70 * R)
PLP_SLOPE_FRACTION = 0.10           # Normalized scale s (matches legacy 300m / 3000m ratio)
PLP_LEGACY_SCALE_M = 300.0          # Legacy fixed denominator (meters) when legacy mode is active
PLP_MAX_PROB = 1.0                  # Upper clamp after adding THERMOCLINE_PENALTY

# Latency, serialization & retry fairness (ms, bits, bps)
NEGOTIATION_DELAY_ENABLED = False   # False preserves zero-delay negotiation; True enforces latency
MIN_DELIVERY_DELAY_STEPS = 1        # Floor (timesteps) when realistic negotiation delay is enabled
TX_SERIALIZATION_DELAY_ENABLED = False  # False omits tx/proc delay; True adds bits/bps + proc
ACOUSTIC_BITRATE_BPS = 2400.0       # Nominal underwater acoustic modem bitrate (bits/sec)
DEFAULT_MSG_BITS = 512              # Nominal control/negotiation message size (bits)
TELEMETRY_MSG_BITS = 512            # Nominal neighbor telemetry snapshot size (bits)
COMM_PROCESSING_DELAY_MS = 10.0     # Fixed per-hop framing and verification delay (ms)
COMM_JITTER_MS = 0.0                # Upper bound on bounded latency jitter (ms)
UNIFORM_RETRIES_ENABLED = False     # False preserves auction vs CBBA retry asymmetry
MESSAGE_MAX_ATTEMPTS = 1            # Uniform Bernoulli attempts when UNIFORM_RETRIES_ENABLED=True

# Queueing, TTL expiration & telemetry transport (timesteps)
TYPED_INBOX_ENABLED = False         # False preserves legacy pop-all; True keeps per-type inbox
MESSAGE_TTL_ENABLED = False         # False disables envelope expiration; True drops expired packets
DEFAULT_MESSAGE_TTL_STEPS = 10      # Default envelope TTL (discrete simulation timesteps)
NEGOTIATION_TTL_STEPS = 10          # TTL for auction, outbid, edmc, deadlock_alert, cbba, pause_rank
TELEMETRY_TTL_STEPS = 10            # TTL for neighbor telemetry packets
TELEMETRY_ENABLED = False           # False disables acoustic telemetry broadcast
TELEMETRY_INTERVAL_STEPS = 1        # Timesteps between telemetry broadcasts when enabled
TELEMETRY_STALENESS_WINDOW = 10     # Age (timesteps) after which cached telemetry is stale

# ─── Live 3D Visualization ─────────────────────────────────────────────────────
LIVE_VIZ_ENABLED = True

# ─── Idle Energy Drain ────────────────────────────────────────────────────────
IDLE_ENERGY_DRAIN = 0.01       # percent per timestep for onboard systems

# ─── Patrol Behavior ─────────────────────────────────────────────────────────
FSM_PATROL = "Patrol"
PATROL_SPEED_FRACTION = 0.4    # fraction of normal speed in patrol mode
PATROL_RADIUS = 50.0           # meters — orbit radius if all tasks complete

# ─── Dynamic Task Respawn ─────────────────────────────────────────────────────
DYNAMIC_TASK_RESPAWN = False
N_RESPAWN_TASKS = 5            # number of new tasks to spawn per batch

# ─── DVL Navigation Drift ─────────────────────────────────────────────────────
DVL_DRIFT_RATE = 0.12          # meters of drift per meter traveled (12% DVL error)
DVL_FAULT_DRIFT_MULTIPLIER = 8.0  # drift multiplier when sensor_failure active
DVL_RESET_ON_SURFACE = True    # drift resets at <10m depth (simulated GPS fix)

# ─── Misclassification Injection ──────────────────────────────────────────
INJECT_MISCLASSIFICATION = False
MISCLASSIFICATION_TARGET_AMV = 1

# ─── Stress Testing ──────────────────────────────────────────────────────
STRESS_SCENARIO = 'none'       # options: 'none', 'amv_loss', 'comm_blackout', 'mass_fault', 'serving_fault_injection'
STRESS_START_TIMESTEP = 150
STRESS_END_TIMESTEP = 300

# Serving-State Fault Injection Stress Test Settings (timed shortly before dwell expiration)
SERVING_FAULT_AMV = 0                  # Target AMV ID to inject fault while in Serving state
SERVING_FAULT_DWELL_TRIGGER = 3        # Injected when dwell_timer countdown reaches this value
SERVING_FAULT_TARGET_STATE = "actuator_degraded_severe"  # Injected fault class
SERVING_FAULT_START_TIMESTEP = 0       # Earliest timestep to activate serving fault trigger

# ─── Acoustic Bandwidth Constraint ───────────────────────────────────────
MAX_MESSAGES_PER_LINK = 5

# ─── Fixed Seed (set to None for time-based, or an int for deterministic) ─
FIXED_SEED = None

# ─── Telemetry Logging ──────────────────────────────────────────────────
TELEMETRY_LOG_PATH = None

# ─── Sensor Package Assumption Note ───────────────────────────────────────
# The 7-channel sensor set (depth, w_row, w_pitch, w_yaw, a_x, a_y, a_z) is a general,
# platform-agnostic IMU + depth sensor suite utilized for the 1D-CNN fault classification pipeline.
# Additional sensor payloads (e.g. optical cameras, sidescan sonar, acoustic modems) are AMV-hardware
# dependent and outside the scope of the onboard kinematic fault classifier.

# ─── Security / Adversarial Settings ───────────────────────────────────────
COMPROMISED_AMVS = []  # List of AMV IDs that are compromised
BYZANTINE_MODE = None  # Options: None, "inflate_priority", "mask_fault_state"

# TrustScore Settings
TRUST_UPDATE_INTERVAL = 10
TRUST_DECAY_RATE = 0.3
TRUST_THRESHOLD = 0.4
TRUST_TOLERANCE = 0.30  # ±30% speed deviation tolerance

# Message Integrity Spoofing / Tampering
SPOOF_MESSAGES = []  # List of message types (e.g. ["auction"]) or link tuples (e.g. [(1, 2)]) to spoof
SPOOF_MODE = None  # None | "corrupt_payload" | "bypass_checksum"
SPOOFED_TASK_ID = None  # Optional task ID to force in spoofed auction bids

# GPS Spoofing / Tampering at Surface
GPS_SPOOF_ENABLED = False
GPS_SPOOF_OFFSET = (0.0, 0.0)  # (dx, dy) in meters
GPS_SANITY_THRESHOLD = 30.0    # maximum allowed discrepancy between GPS and DVL estimate (meters)

# ─── Open-Set Fault Detection Settings ────────────────────────────────────
OPENSET_PARAMS_PATH = "openset_params.pkl"
OPENSET_THRESHOLD = 15.00      # Mahalanobis distance threshold (tuned on validation split)
OPENSET_DETECTOR_ENABLED = True

# ─── Stage 2C: Partition-Aware Decentralized Coordination (opt-in, defaults False) ──
DECENTRALIZED_COORD_ENABLED = False  # Master opt-in for decentralized decision path
LOCAL_TASK_STATE_ENABLED = False     # Opt-in to initialize per-AMV local task knowledge
PARTITION_AWARE_ENABLED = False      # Opt-in for partition detection & reachability view
STATE_SYNC_ENABLED = False           # Opt-in for multi-hop state_sync reconciliation
NEIGHBOR_REACHABILITY_ENABLED = False  # Opt-in Stage 2C-2 local neighbor reachability observer

# Stage 2C-2: Neighbor reachability hysteresis & startup grace (discrete timesteps)
REACHABILITY_SUSPECT_STEPS = 8         # Silence steps before REACHABLE -> SUSPECT
REACHABILITY_UNREACHABLE_STEPS = 18    # Silence steps before SUSPECT -> UNREACHABLE
REACHABILITY_MIN_RESIDENCE_STEPS = 3   # Uniform minimum residence before any transition
REACHABILITY_RECOVERY_STREAK = 4       # Consecutive contiguous sequences required for SUSPECT -> REACHABLE
LINK_QUALITY_EWMA_ALPHA = 0.20         # EWMA smoothing factor for interval delivery quality
LINK_QUALITY_RECOVER_THRESHOLD = 0.55  # Minimum EWMA required alongside recovery streak
PARTITION_STARTUP_GRACE_STEPS = 12     # Startup grace window before startup_isolated flag activates

# Lease, EDMC epoch, bounded recovery, sync & baseline tuning constants
CLAIM_LEASE_TTL = 40                 # Timesteps before an unrenewed claim expires
LEASE_RENEWAL_INTERVAL = 15          # Timesteps between claim lease renewals in Reaching
SERVING_HARD_TIMEOUT = 30            # Hard timeout for Serving tasks (TASK_DWELL_TIME + 22)
EDMC_REBROADCAST_INTERVAL = 3        # Fixed interval (steps) between EDMC re-floods
EDMC_REBROADCAST_ATTEMPTS = 2        # Max flood transmissions per update per hop
EDMC_MIN_EPOCH_INTERVAL = 3          # Minimum steps between self-initiated epoch advances
DEADLOCK_AVAIL_HYSTERESIS = 10       # Sustained low-availability steps before deadlock trigger
DEADLOCK_PROGRESS_WINDOW = 15        # Kinematic stall measurement window (steps)
DEADLOCK_MIN_PROGRESS_M = 5.0        # Minimum distance reduction over stall window (meters)
DEADLOCK_ASSIGN_TIMEOUT = 35         # Assignment livelock threshold (> 2 * T_settle_max)
MAX_RECOVERY_ATTEMPTS = 3            # Per-(amv, task) bounded recovery retry cap (K_rec)
RECOVERY_BACKOFF_BASE = 10           # Exponential backoff base duration (steps)
RECOVERY_BACKOFF_MAX = 40            # Exponential backoff cap (steps)
STATE_SYNC_MAX_BITS = 768            # Bit budget per state_sync envelope
STATE_SYNC_COOLDOWN = 16             # Cooldown (steps) between per-peer sync triggers
CBBA_MAX_BUNDLE = 5                  # Bundle cap for baseline CBBA comparisons
CBBA_KEEPALIVE_INTERVAL = 3          # Keepalive interval (steps) for throttled CBBA

# ─── Stage 2C-3: ERG-AA Epistemic & Reachability-Gated Coordination (opt-in) ───
REACHABILITY_COORD_ENABLED = False   # Opt-in Stage 2C-3 epistemic & reachability-gated allocation
ASYNC_SETTLE_MARGIN_STEPS = 2        # Nominal margin above 1-hop delay bound for auction settling
ASYNC_SETTLE_SUSPECT_BONUS_STEPS = 4 # Additional settle window when any local peer is SUSPECT
ASYNC_SETTLE_MAX_STEPS = 16          # Hard cap on per-task settling duration (2 * 16 < 35)
PROVISIONAL_BID_TTL_STEPS = 20       # Soft-state provisional bid TTL (> ASYNC_SETTLE_MAX_STEPS)
COORD_EWMA_FLOOR = 0.40              # Floor applied to peer EWMA quality when scaling settling
COORD_RECOVERY_BARRIER_ENABLED = True  # Drop stale pre-recovery frames upon peer reconnection
AUCTION_MSG_BITS = 512               # Serialized auction/outbid frame size (bits)
TASK_EVENT_MSG_BITS = 512            # Serialized task_event frame size (bits)
CBBA_MSG_BITS = 1152                 # Serialized complete sparse CBBA snapshot budget (bits)
CBBA_TTL_STEPS = 14                  # Explicit CBBA envelope TTL (steps; +3 slack over Scenario 7)
CBBA_CHUNK_BUFFER_TTL_STEPS = 14     # Incomplete CBBA chunk assembly expiration (steps)

# Representable CBBA binary wire limits (widened 8b+8b chunk headers; 4b AMV ID; 8b task ID)
MAX_AMV_ID = 15                      # Max representable 4-bit AMV / winner identifier (N_AMVS <= 16)
MAX_TASK_ID = 255                    # Max representable 8-bit task identifier (N_TASKS <= 256)
MAX_CBBA_CHUNKS = 255                # Max representable 8-bit chunk count (1..255)
MAX_CBBA_CHUNK_IDX = 254             # Max representable 0-based chunk index (< MAX_CBBA_CHUNKS)
CBBA_WIRE_FIXED_BASE_BITS = 396      # 64 env + 4 amv + 16 ts + 16 created + 16 seq + 16 chunk + 8 cnt + 256 hmac
CBBA_ENTRY_BITS = 44                 # Per active (tid, y, z) entry: 8 tid + 32 float32 + 4 winner_id


def _compute_ocean_1hop_delay_bound_for_bits(
    msg_bits: int,
    ttl_steps: int | None = None,
    cap_at_ttl: bool = True,
) -> int:
    """Compute worst-case 1-hop OceanEnvironment delivery bound (timesteps) for msg_bits."""
    quantum_ms = float(TIMESTEP_DURATION_MS)
    if isinstance(TIMESTEP_DURATION_MS, bool) or not math.isfinite(quantum_ms) or quantum_ms <= 0.0:
        raise ValueError(f"TIMESTEP_DURATION_MS must be finite and > 0, got {TIMESTEP_DURATION_MS!r}")
    max_range_m = float(ACOUSTIC_RANGE_SURFACE)
    min_sound_speed = min(1467.0, float(SOUND_SPEED))
    if max_range_m <= 0.0 or min_sound_speed <= 0.0:
        raise ValueError("ACOUSTIC_RANGE_SURFACE and SOUND_SPEED must be > 0")
    prop_ms = (max_range_m / min_sound_speed) * 1000.0
    if bool(TX_SERIALIZATION_DELAY_ENABLED):
        bitrate = float(ACOUSTIC_BITRATE_BPS)
        bits_f = float(msg_bits)
        proc_ms = float(COMM_PROCESSING_DELAY_MS)
        if bitrate <= 0.0 or bits_f <= 0.0 or proc_ms < 0.0:
            raise ValueError("Invalid bitrate/message-bits/processing-delay configuration")
        ser_ms = (bits_f / bitrate) * 1000.0
    else:
        ser_ms = 0.0
        proc_ms = 0.0
    jitter_ms = float(COMM_JITTER_MS)
    if jitter_ms < 0.0 or not math.isfinite(jitter_ms):
        raise ValueError(f"COMM_JITTER_MS must be finite and >= 0, got {COMM_JITTER_MS!r}")
    d_ocean = int(math.ceil((prop_ms + ser_ms + proc_ms + jitter_ms) / quantum_ms))
    if cap_at_ttl and bool(MESSAGE_TTL_ENABLED) and ttl_steps is not None:
        ttl_i = int(ttl_steps)
        if ttl_i < 1:
            raise ValueError(f"ttl_steps must be >= 1, got {ttl_steps!r}")
        return min(d_ocean, ttl_i)
    return d_ocean


def _compute_ocean_1hop_neg_bound(msg_bits: int | None = None, cap_at_ttl: bool = True) -> int:
    """Compute worst-case 1-hop coordination delivery bound (timesteps) for Stage 2C-3."""
    if msg_bits is None:
        bits = int(max(AUCTION_MSG_BITS, TASK_EVENT_MSG_BITS))
        ttl = int(NEGOTIATION_TTL_STEPS)
    else:
        bits = int(msg_bits)
        ttl = int(CBBA_TTL_STEPS if bits == int(CBBA_MSG_BITS) else NEGOTIATION_TTL_STEPS)
    return _compute_ocean_1hop_delay_bound_for_bits(bits, ttl_steps=ttl, cap_at_ttl=cap_at_ttl)


def _compute_ocean_1hop_delay_bound() -> int:
    """Compute conservative worst-case 1-hop telemetry delivery bound (timesteps) inside OceanEnvironment."""
    quantum_ms = float(TIMESTEP_DURATION_MS)
    if isinstance(TIMESTEP_DURATION_MS, bool) or not math.isfinite(quantum_ms) or quantum_ms <= 0.0:
        raise ValueError(f"TIMESTEP_DURATION_MS must be finite and > 0, got {TIMESTEP_DURATION_MS!r}")
    max_range_m = float(ACOUSTIC_RANGE_SURFACE)
    min_sound_speed = min(1467.0, float(SOUND_SPEED))
    if max_range_m <= 0.0 or min_sound_speed <= 0.0:
        raise ValueError("ACOUSTIC_RANGE_SURFACE and SOUND_SPEED must be > 0")
    prop_ms = (max_range_m / min_sound_speed) * 1000.0
    if bool(TX_SERIALIZATION_DELAY_ENABLED):
        bitrate = float(ACOUSTIC_BITRATE_BPS)
        msg_bits = float(TELEMETRY_MSG_BITS)
        proc_ms = float(COMM_PROCESSING_DELAY_MS)
        if bitrate <= 0.0 or msg_bits <= 0.0 or proc_ms < 0.0:
            raise ValueError("Invalid bitrate/message-bits/processing-delay configuration")
        ser_ms = (msg_bits / bitrate) * 1000.0
    else:
        ser_ms = 0.0
        proc_ms = 0.0
    jitter_ms = float(COMM_JITTER_MS)
    if jitter_ms < 0.0 or not math.isfinite(jitter_ms):
        raise ValueError(f"COMM_JITTER_MS must be finite and >= 0, got {COMM_JITTER_MS!r}")
    d_ocean = int(math.ceil((prop_ms + ser_ms + proc_ms + jitter_ms) / quantum_ms))
    if bool(MESSAGE_TTL_ENABLED):
        ttl_steps = int(TELEMETRY_TTL_STEPS)
        if ttl_steps < 1:
            raise ValueError(f"TELEMETRY_TTL_STEPS must be >= 1, got {TELEMETRY_TTL_STEPS!r}")
        return min(d_ocean, ttl_steps)
    return d_ocean


def validate_stage2c_config():
    """Validate Stage 2C feature flags and numeric invariants."""
    bool_flags = (
        "DECENTRALIZED_COORD_ENABLED",
        "LOCAL_TASK_STATE_ENABLED",
        "PARTITION_AWARE_ENABLED",
        "STATE_SYNC_ENABLED",
        "NEIGHBOR_REACHABILITY_ENABLED",
        "REACHABILITY_COORD_ENABLED",
        "COORD_RECOVERY_BARRIER_ENABLED",
    )
    for name in bool_flags:
        if not isinstance(globals()[name], bool):
            raise ValueError(f"{name} must be a bool, got {type(globals()[name]).__name__}")

    positive_ints = (
        "CLAIM_LEASE_TTL",
        "LEASE_RENEWAL_INTERVAL",
        "SERVING_HARD_TIMEOUT",
        "EDMC_REBROADCAST_INTERVAL",
        "EDMC_REBROADCAST_ATTEMPTS",
        "EDMC_MIN_EPOCH_INTERVAL",
        "DEADLOCK_AVAIL_HYSTERESIS",
        "DEADLOCK_PROGRESS_WINDOW",
        "DEADLOCK_ASSIGN_TIMEOUT",
        "MAX_RECOVERY_ATTEMPTS",
        "RECOVERY_BACKOFF_BASE",
        "RECOVERY_BACKOFF_MAX",
        "STATE_SYNC_COOLDOWN",
        "CBBA_MAX_BUNDLE",
        "CBBA_KEEPALIVE_INTERVAL",
    )
    for name in positive_ints:
        val = globals()[name]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise ValueError(f"{name} must be an int >= 1, got {val!r}")

    if LEASE_RENEWAL_INTERVAL >= CLAIM_LEASE_TTL:
        raise ValueError(
            f"LEASE_RENEWAL_INTERVAL ({LEASE_RENEWAL_INTERVAL}) must be strictly less than "
            f"CLAIM_LEASE_TTL ({CLAIM_LEASE_TTL})"
        )
    if SERVING_HARD_TIMEOUT <= TASK_DWELL_TIME:
        raise ValueError("SERVING_HARD_TIMEOUT must exceed TASK_DWELL_TIME")
    if RECOVERY_BACKOFF_MAX < RECOVERY_BACKOFF_BASE:
        raise ValueError("RECOVERY_BACKOFF_MAX must be >= RECOVERY_BACKOFF_BASE")
    if isinstance(DEADLOCK_MIN_PROGRESS_M, bool) or not isinstance(DEADLOCK_MIN_PROGRESS_M, (int, float)) or DEADLOCK_MIN_PROGRESS_M <= 0:
        raise ValueError("DEADLOCK_MIN_PROGRESS_M must be positive")
    if isinstance(STATE_SYNC_MAX_BITS, bool) or not isinstance(STATE_SYNC_MAX_BITS, int) or STATE_SYNC_MAX_BITS < 512:
        raise ValueError("STATE_SYNC_MAX_BITS must be an int >= 512")

    # Stage 2C-2 Tier A: General reachability sanity checks (run regardless of feature flag)
    for name in ("REACHABILITY_SUSPECT_STEPS", "REACHABILITY_UNREACHABLE_STEPS", "REACHABILITY_RECOVERY_STREAK"):
        val = globals()[name]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise ValueError(f"{name} must be an int >= 1, got {val!r}")
    for name in ("REACHABILITY_MIN_RESIDENCE_STEPS", "PARTITION_STARTUP_GRACE_STEPS"):
        val = globals()[name]
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f"{name} must be an int >= 0, got {val!r}")
    for name in ("LINK_QUALITY_EWMA_ALPHA", "LINK_QUALITY_RECOVER_THRESHOLD"):
        val = globals()[name]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or not (0.0 < float(val) <= 1.0):
            raise ValueError(f"{name} must be finite and in (0.0, 1.0], got {val!r}")

    # Stage 2C-2 Tier B: Cross-parameter dependency & timing validation (ONLY when enabled)
    if NEIGHBOR_REACHABILITY_ENABLED:
        missing_tel = [flag for flag in ("TELEMETRY_ENABLED", "TYPED_INBOX_ENABLED") if not globals()[flag]]
        if missing_tel:
            raise ValueError(
                f"NEIGHBOR_REACHABILITY_ENABLED=True requires {', '.join(missing_tel)} to be True"
            )
        interval = TELEMETRY_INTERVAL_STEPS
        if isinstance(interval, bool) or not isinstance(interval, int) or interval < 1:
            raise ValueError(f"TELEMETRY_INTERVAL_STEPS must be an int >= 1, got {interval!r}")
        d_bound = _compute_ocean_1hop_delay_bound()
        if REACHABILITY_MIN_RESIDENCE_STEPS > REACHABILITY_SUSPECT_STEPS:
            raise ValueError(
                f"REACHABILITY_MIN_RESIDENCE_STEPS ({REACHABILITY_MIN_RESIDENCE_STEPS}) must be <= "
                f"REACHABILITY_SUSPECT_STEPS ({REACHABILITY_SUSPECT_STEPS})"
            )
        min_suspect = max(2 * interval, 4)
        if REACHABILITY_SUSPECT_STEPS < min_suspect:
            raise ValueError(
                f"REACHABILITY_SUSPECT_STEPS ({REACHABILITY_SUSPECT_STEPS}) must be >= max(2 * "
                f"TELEMETRY_INTERVAL_STEPS, 4) = {min_suspect}"
            )
        min_unreach = REACHABILITY_SUSPECT_STEPS + max(2 * interval, REACHABILITY_MIN_RESIDENCE_STEPS + 1, 4)
        if REACHABILITY_UNREACHABLE_STEPS < min_unreach:
            raise ValueError(
                f"REACHABILITY_UNREACHABLE_STEPS ({REACHABILITY_UNREACHABLE_STEPS}) must be >= {min_unreach}"
            )
        if REACHABILITY_UNREACHABLE_STEPS <= d_bound:
            raise ValueError(
                f"REACHABILITY_UNREACHABLE_STEPS ({REACHABILITY_UNREACHABLE_STEPS}) must exceed 1-hop delay bound ({d_bound})"
            )
        if MESSAGE_TTL_ENABLED and REACHABILITY_UNREACHABLE_STEPS <= TELEMETRY_TTL_STEPS:
            raise ValueError(
                f"REACHABILITY_UNREACHABLE_STEPS ({REACHABILITY_UNREACHABLE_STEPS}) must exceed "
                f"TELEMETRY_TTL_STEPS ({TELEMETRY_TTL_STEPS}) when MESSAGE_TTL_ENABLED=True"
            )
        if REACHABILITY_RECOVERY_STREAK > 1:
            span = (REACHABILITY_RECOVERY_STREAK - 1) * interval
            if span < REACHABILITY_MIN_RESIDENCE_STEPS:
                raise ValueError(
                    f"(REACHABILITY_RECOVERY_STREAK - 1) * TELEMETRY_INTERVAL_STEPS ({span}) must be >= "
                    f"REACHABILITY_MIN_RESIDENCE_STEPS ({REACHABILITY_MIN_RESIDENCE_STEPS})"
                )
        min_grace = interval + d_bound
        if PARTITION_STARTUP_GRACE_STEPS < min_grace:
            raise ValueError(
                f"PARTITION_STARTUP_GRACE_STEPS ({PARTITION_STARTUP_GRACE_STEPS}) must be >= "
                f"TELEMETRY_INTERVAL_STEPS + d_bound ({min_grace})"
            )

    # Stage 2C cross-flag dependency enforcement (never auto-enable prerequisites)
    if DECENTRALIZED_COORD_ENABLED and not LOCAL_TASK_STATE_ENABLED:
        raise ValueError("DECENTRALIZED_COORD_ENABLED=True requires LOCAL_TASK_STATE_ENABLED=True")
    if PARTITION_AWARE_ENABLED:
        missing = [
            flag for flag in (
                "DECENTRALIZED_COORD_ENABLED",
                "LOCAL_TASK_STATE_ENABLED",
                "TELEMETRY_ENABLED",
                "TYPED_INBOX_ENABLED",
            )
            if not globals()[flag]
        ]
        if missing:
            raise ValueError(
                f"PARTITION_AWARE_ENABLED=True requires {', '.join(missing)} to be True"
            )
    if STATE_SYNC_ENABLED:
        missing = [
            flag for flag in (
                "PARTITION_AWARE_ENABLED",
                "DECENTRALIZED_COORD_ENABLED",
                "LOCAL_TASK_STATE_ENABLED",
                "TELEMETRY_ENABLED",
                "TYPED_INBOX_ENABLED",
            )
            if not globals()[flag]
        ]
        if missing:
            raise ValueError(
                f"STATE_SYNC_ENABLED=True requires {', '.join(missing)} to be True"
            )

    # Stage 2C-3 Tier A: General ergonomic/packet-budget sanity checks (run regardless of flag)
    for name in ("ASYNC_SETTLE_MARGIN_STEPS", "ASYNC_SETTLE_SUSPECT_BONUS_STEPS"):
        val = globals()[name]
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f"{name} must be an int >= 0, got {val!r}")
    for name in (
        "ASYNC_SETTLE_MAX_STEPS",
        "PROVISIONAL_BID_TTL_STEPS",
        "CBBA_TTL_STEPS",
        "CBBA_CHUNK_BUFFER_TTL_STEPS",
    ):
        val = globals()[name]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise ValueError(f"{name} must be an int >= 1, got {val!r}")
    for name in ("AUCTION_MSG_BITS", "TASK_EVENT_MSG_BITS", "CBBA_MSG_BITS"):
        val = globals()[name]
        if isinstance(val, bool) or not isinstance(val, int) or val < 64:
            raise ValueError(f"{name} must be an int >= 64, got {val!r}")
    if (
        isinstance(COORD_EWMA_FLOOR, bool)
        or not isinstance(COORD_EWMA_FLOOR, (int, float))
        or not math.isfinite(float(COORD_EWMA_FLOOR))
        or not (0.0 < float(COORD_EWMA_FLOOR) <= 1.0)
    ):
        raise ValueError(f"COORD_EWMA_FLOOR must be finite and in (0.0, 1.0], got {COORD_EWMA_FLOOR!r}")

    # Stage 2C-3 Tier B: Dependencies, timing margins, & representable bit-width limits
    if REACHABILITY_COORD_ENABLED:
        missing_2c3 = [
            flag for flag in (
                "DECENTRALIZED_COORD_ENABLED",
                "LOCAL_TASK_STATE_ENABLED",
                "NEIGHBOR_REACHABILITY_ENABLED",
            )
            if not globals()[flag]
        ]
        if missing_2c3:
            raise ValueError(
                f"REACHABILITY_COORD_ENABLED=True requires {', '.join(missing_2c3)} to be True"
            )
        if ASYNC_SETTLE_MARGIN_STEPS > ASYNC_SETTLE_MAX_STEPS:
            raise ValueError(
                f"ASYNC_SETTLE_MARGIN_STEPS ({ASYNC_SETTLE_MARGIN_STEPS}) must be <= "
                f"ASYNC_SETTLE_MAX_STEPS ({ASYNC_SETTLE_MAX_STEPS})"
            )
        if ASYNC_SETTLE_SUSPECT_BONUS_STEPS >= ASYNC_SETTLE_MAX_STEPS:
            raise ValueError(
                f"ASYNC_SETTLE_SUSPECT_BONUS_STEPS ({ASYNC_SETTLE_SUSPECT_BONUS_STEPS}) must be < "
                f"ASYNC_SETTLE_MAX_STEPS ({ASYNC_SETTLE_MAX_STEPS})"
            )
        if 2 * ASYNC_SETTLE_MAX_STEPS >= DEADLOCK_ASSIGN_TIMEOUT:
            raise ValueError(
                f"2 * ASYNC_SETTLE_MAX_STEPS ({2 * ASYNC_SETTLE_MAX_STEPS}) must be strictly < "
                f"DEADLOCK_ASSIGN_TIMEOUT ({DEADLOCK_ASSIGN_TIMEOUT})"
            )
        if PROVISIONAL_BID_TTL_STEPS <= ASYNC_SETTLE_MAX_STEPS:
            raise ValueError(
                f"PROVISIONAL_BID_TTL_STEPS ({PROVISIONAL_BID_TTL_STEPS}) must be strictly > "
                f"ASYNC_SETTLE_MAX_STEPS ({ASYNC_SETTLE_MAX_STEPS})"
            )
        if NEGOTIATION_DELAY_ENABLED:
            l_neg = _compute_ocean_1hop_neg_bound()
            if ASYNC_SETTLE_MAX_STEPS < l_neg + ASYNC_SETTLE_MARGIN_STEPS:
                raise ValueError(
                    f"ASYNC_SETTLE_MAX_STEPS ({ASYNC_SETTLE_MAX_STEPS}) must be >= "
                    f"l_neg + ASYNC_SETTLE_MARGIN_STEPS ({l_neg + ASYNC_SETTLE_MARGIN_STEPS})"
                )

        # Representable bit-width & fleet/task CBBA capacity checks
        if isinstance(N_AMVS, bool) or not isinstance(N_AMVS, int) or not (1 <= N_AMVS <= MAX_AMV_ID + 1):
            raise ValueError(
                f"N_AMVS ({N_AMVS!r}) must be in [1, {MAX_AMV_ID + 1}] for 4-bit AMV/winner IDs"
            )
        if isinstance(N_TASKS, bool) or not isinstance(N_TASKS, int) or not (1 <= N_TASKS <= MAX_TASK_ID + 1):
            raise ValueError(
                f"N_TASKS ({N_TASKS!r}) must be in [1, {MAX_TASK_ID + 1}] for 8-bit task IDs"
            )
        fixed_cbba_bits = CBBA_WIRE_FIXED_BASE_BITS + 16 * N_AMVS
        min_cbba_bits = fixed_cbba_bits + CBBA_ENTRY_BITS
        if CBBA_MSG_BITS < min_cbba_bits:
            raise ValueError(
                f"CBBA_MSG_BITS ({CBBA_MSG_BITS}) must be >= {min_cbba_bits} "
                f"(fixed={fixed_cbba_bits} + entry={CBBA_ENTRY_BITS} at N_AMVS={N_AMVS})"
            )
        entries_per_chunk = (CBBA_MSG_BITS - fixed_cbba_bits) // CBBA_ENTRY_BITS
        worst_case_entries = min(N_TASKS, N_AMVS * CBBA_MAX_BUNDLE)
        required_chunks = max(1, math.ceil(worst_case_entries / entries_per_chunk))
        if required_chunks > MAX_CBBA_CHUNKS:
            raise ValueError(
                f"CBBA worst-case snapshot ({worst_case_entries} entries at {entries_per_chunk}/chunk) "
                f"requires {required_chunks} chunks > MAX_CBBA_CHUNKS ({MAX_CBBA_CHUNKS})"
            )
        if CBBA_CHUNK_BUFFER_TTL_STEPS < CBBA_TTL_STEPS:
            raise ValueError(
                f"CBBA_CHUNK_BUFFER_TTL_STEPS ({CBBA_CHUNK_BUFFER_TTL_STEPS}) must be >= "
                f"CBBA_TTL_STEPS ({CBBA_TTL_STEPS})"
            )
        if MESSAGE_TTL_ENABLED:
            for msg_name, msg_bits in (
                ("AUCTION_MSG_BITS", AUCTION_MSG_BITS),
                ("TASK_EVENT_MSG_BITS", TASK_EVENT_MSG_BITS),
            ):
                bound = _compute_ocean_1hop_neg_bound(msg_bits, cap_at_ttl=False)
                if NEGOTIATION_TTL_STEPS < bound + 1:
                    raise ValueError(
                        f"NEGOTIATION_TTL_STEPS ({NEGOTIATION_TTL_STEPS}) must be >= "
                        f"1-hop bound + 1 ({bound + 1}) for {msg_name}={msg_bits}"
                    )
            cbba_bound = _compute_ocean_1hop_neg_bound(CBBA_MSG_BITS, cap_at_ttl=False)
            if CBBA_TTL_STEPS < cbba_bound + 1:
                raise ValueError(
                    f"CBBA_TTL_STEPS ({CBBA_TTL_STEPS}) must be >= "
                    f"1-hop bound + 1 ({cbba_bound + 1}) for CBBA_MSG_BITS={CBBA_MSG_BITS}"
                )
    return True


def validate_comms_config():
    """Validate communication and time-unit configuration invariants."""
    bool_flags = (
        "LEGACY_COMMS_MODE",
        "PLP_NORMALIZED_ENABLED",
        "NEGOTIATION_DELAY_ENABLED",
        "TX_SERIALIZATION_DELAY_ENABLED",
        "UNIFORM_RETRIES_ENABLED",
        "TYPED_INBOX_ENABLED",
        "MESSAGE_TTL_ENABLED",
        "TELEMETRY_ENABLED",
    )
    for name in bool_flags:
        if not isinstance(globals()[name], bool):
            raise ValueError(f"{name} must be a bool, got {type(globals()[name]).__name__}")

    if TIMESTEP_DURATION_MS <= 0:
        raise ValueError("TIMESTEP_DURATION_MS must be positive")
    if ACOUSTIC_RANGE <= 0 or SOUND_SPEED <= 0:
        raise ValueError("ACOUSTIC_RANGE and SOUND_SPEED must be positive")
    if GRAPH_REBUILD_INTERVAL < 1 or MAX_MESSAGES_PER_LINK < 1:
        raise ValueError("GRAPH_REBUILD_INTERVAL and MAX_MESSAGES_PER_LINK must be >= 1")
    if ACOUSTIC_RANGE_DEEP <= 0 or ACOUSTIC_RANGE_SURFACE < ACOUSTIC_RANGE_DEEP:
        raise ValueError("Require 0 < ACOUSTIC_RANGE_DEEP <= ACOUSTIC_RANGE_SURFACE")
    if not (0.0 <= THERMOCLINE_PENALTY <= 1.0):
        raise ValueError("THERMOCLINE_PENALTY must be in [0.0, 1.0]")
    if not (0.0 < PLP_MIDPOINT_FRACTION < 1.0):
        raise ValueError("PLP_MIDPOINT_FRACTION must be in (0.0, 1.0)")
    if not (0.0 < PLP_SLOPE_FRACTION <= 1.0):
        raise ValueError("PLP_SLOPE_FRACTION must be in (0.0, 1.0]")
    if PLP_LEGACY_SCALE_M <= 0:
        raise ValueError("PLP_LEGACY_SCALE_M must be positive")
    if not (0.0 < PLP_MAX_PROB <= 1.0):
        raise ValueError("PLP_MAX_PROB must be in (0.0, 1.0]")
    if MIN_DELIVERY_DELAY_STEPS < 0:
        raise ValueError("MIN_DELIVERY_DELAY_STEPS must be >= 0")
    if ACOUSTIC_BITRATE_BPS <= 0 or DEFAULT_MSG_BITS <= 0 or TELEMETRY_MSG_BITS <= 0:
        raise ValueError("ACOUSTIC_BITRATE_BPS, DEFAULT_MSG_BITS, TELEMETRY_MSG_BITS must be > 0")
    if COMM_PROCESSING_DELAY_MS < 0 or COMM_JITTER_MS < 0:
        raise ValueError("COMM_PROCESSING_DELAY_MS and COMM_JITTER_MS must be >= 0")
    if MESSAGE_MAX_ATTEMPTS < 1:
        raise ValueError("MESSAGE_MAX_ATTEMPTS must be >= 1")
    if DEFAULT_MESSAGE_TTL_STEPS < 1 or NEGOTIATION_TTL_STEPS < 1 or TELEMETRY_TTL_STEPS < 1:
        raise ValueError("Message TTL values must be >= 1")
    if TELEMETRY_INTERVAL_STEPS < 1 or TELEMETRY_STALENESS_WINDOW < 1:
        raise ValueError("TELEMETRY_INTERVAL_STEPS and TELEMETRY_STALENESS_WINDOW must be >= 1")
    return True


validate_comms_config()
validate_stage2c_config()
