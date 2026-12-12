"""
comms.py — Depth-aware underwater acoustic communication mesh.
Physics-based: depth-dependent range, propagation/serialization/processing/jitter
latency, normalized or legacy logistic packet loss, structured message envelopes,
thermocline packet loss penalty, and deterministic delivery scheduling.
"""
from collections import defaultdict
import copy
from dataclasses import dataclass
import math
import random
from typing import Any, Optional
import networkx as nx
import numpy as np

import config

RAW_CONGESTION_DROPS = 0

NEGOTIATION_MESSAGE_TYPES = frozenset({
    "auction",
    "outbid",
    "edmc",
    "deadlock_alert",
    "cbba",
    "pause_rank",
})


def reset_global_counters():
    """Reset module-level legacy communication counters."""
    global RAW_CONGESTION_DROPS
    RAW_CONGESTION_DROPS = 0


@dataclass
class MessageEnvelope:
    """Structured acoustic message envelope separating metadata from payload."""

    message_id: str
    message_type: str
    sender_id: int
    receiver_id: int
    created_at: int
    sent_at: int
    delivery_at: int
    expires_at: Optional[int]
    payload: Any
    size_bits: int
    checksum: Optional[str] = None
    propagation_ms: float = 0.0
    serialization_ms: float = 0.0
    processing_ms: float = 0.0
    jitter_ms: float = 0.0
    total_latency_ms: float = 0.0
    sequence_num: int = 0
    attempt_count: int = 1
    thermocline_cross: bool = False


class CommsMesh:
    """Dynamic acoustic communication graph and transport engine for AMV swarm."""

    def __init__(
        self,
        amv_positions: dict,
        amv_depths: dict = None,
        ocean_env=None,
        rng_seed: Optional[int] = None,
    ):
        """
        Args:
            amv_positions: {amv_id: (x, y)}
            amv_depths:    {amv_id: depth_m}  — optional, default 0
            ocean_env:     OceanEnvironment instance — optional
            rng_seed:      Optional deterministic seed for bounded latency jitter
        """
        self.graph = nx.Graph()
        self._message_queue = []  # list of MessageEnvelope (in-transit queue)
        self._ready_inbox = defaultdict(lambda: defaultdict(list))  # {receiver_id: {msg_type: [MessageEnvelope]}}
        self._ocean_env = ocean_env
        self._amv_depths = amv_depths or {}
        self._rng_seed = rng_seed if rng_seed is not None else getattr(config, "FIXED_SEED", None)
        self._per_link_counts = {}     # {(sender, receiver): count} per timestep
        self._last_reset_timestep = -1
        self.last_delivered_envelopes = {}
        self._init_metrics()

        self.rebuild_graph(amv_positions, amv_depths)

    def _init_metrics(self):
        """Initialize all per-instance transport and telemetry metrics."""
        self._total_sent = 0
        self.messages_offered = 0
        self.transmission_attempts = 0
        self.successful_channel_transmissions = 0
        self.attempt_failures = 0
        self.messages_received = 0
        self.messages_consumed = 0
        self._total_dropped = 0
        self.final_message_drops = 0
        self.duplicate_attempts_suppressed = 0
        self._thermocline_messages = 0     # messages subject to thermocline penalty
        self._next_msg_seq = 0
        self.congestion_drops = 0      # total messages dropped due to bandwidth
        self.offered_bits = 0
        self.transmitted_bits = 0
        self.received_bits = 0
        self.consumed_bits = 0
        self._received_latency_ms = []
        self._received_delay_steps = []
        self._queue_length_samples = []
        self.max_queue_length = 0
        self._last_queue_sample_timestep = -1
        self._received_message_ids = set()
        self._consumed_message_ids = set()
        self._queued_or_ready_ids = set()
        self.drop_reasons = {
            "out_of_range": 0,
            "congestion": 0,
            "packet_loss": 0,
            "checksum_invalid": 0,
            "malformed": 0,
            "expired": 0,
        }
        self.negotiation_stats = {
            "offered": 0,
            "transmission_attempts": 0,
            "successful_transmissions": 0,
            "received": 0,
            "consumed": 0,
            "dropped": 0,
        }
        self.telemetry_stats = {
            "offered": 0,
            "tx_attempts": 0,
            "channel_attempts": 0,
            "successful_transmissions": 0,
            "queued": 0,
            "received": 0,
            "consumed": 0,
            "delivered": 0,
            "out_of_range_drops": 0,
            "congestion_drops": 0,
            "packet_loss_drops": 0,
            "expired_drops": 0,
            "checksum_invalid_drops": 0,
            "malformed_drops": 0,
            "duplicate_suppressed": 0,
            "queued_bits": 0,
            "transmitted_bits": 0,
            "received_bits": 0,
            "consumed_bits": 0,
            "delivered_bits": 0,
        }

    def reset_metrics(self, clear_queues: bool = False, reset_global: bool = False):
        """Reset all per-instance communication metrics (and optionally queues/globals)."""
        self._init_metrics()
        self._per_link_counts = {}
        self._last_reset_timestep = -1
        self.last_delivered_envelopes = {}
        if clear_queues:
            self._message_queue.clear()
            self._ready_inbox.clear()
        if reset_global:
            reset_global_counters()

    # ── Feature Flag Helpers ────────────────────────────────────────────────

    @staticmethod
    def _is_legacy_mode() -> bool:
        return bool(getattr(config, "LEGACY_COMMS_MODE", True))

    @staticmethod
    def _use_normalized_plp() -> bool:
        return bool(getattr(config, "PLP_NORMALIZED_ENABLED", False))

    @staticmethod
    def _use_negotiation_delay() -> bool:
        return bool(getattr(config, "NEGOTIATION_DELAY_ENABLED", False))

    @staticmethod
    def _use_serialization_delay() -> bool:
        return bool(getattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False))

    @staticmethod
    def _use_uniform_retries() -> bool:
        return bool(getattr(config, "UNIFORM_RETRIES_ENABLED", False))

    @staticmethod
    def _record_ttl_metadata() -> bool:
        return bool(getattr(config, "MESSAGE_TTL_ENABLED", False))

    @staticmethod
    def _use_typed_inbox() -> bool:
        return bool(getattr(config, "TYPED_INBOX_ENABLED", False))

    def _record_drop(self, reason: str, is_telemetry: bool = False, is_negotiation: bool = False):
        if reason in self.drop_reasons:
            self.drop_reasons[reason] += 1
        self._total_dropped += 1
        self.final_message_drops += 1
        if is_telemetry:
            key = f"{reason}_drops"
            if key in self.telemetry_stats:
                self.telemetry_stats[key] += 1
        if is_negotiation:
            self.negotiation_stats["dropped"] += 1

    def _record_duplicate_suppression(self, is_telemetry: bool = False):
        self.duplicate_attempts_suppressed += 1
        if is_telemetry:
            self.telemetry_stats["duplicate_suppressed"] += 1

    def _current_inbox_length(self) -> int:
        return sum(
            len(items)
            for by_type in self._ready_inbox.values()
            for items in by_type.values()
        )

    def _current_total_queue_length(self) -> int:
        return len(self._message_queue) + self._current_inbox_length()

    def _update_max_queue_length(self):
        qlen = self._current_total_queue_length()
        if qlen > self.max_queue_length:
            self.max_queue_length = qlen

    def record_queue_sample(self, timestep: Optional[int] = None):
        """Record a queue-depth sample once per timestep (or unconditionally if None)."""
        if timestep is not None:
            if getattr(self, "_last_queue_sample_timestep", -1) == timestep:
                return
            self._last_queue_sample_timestep = timestep
        qlen = self._current_total_queue_length()
        self._queue_length_samples.append(qlen)
        if qlen > self.max_queue_length:
            self.max_queue_length = qlen

    # ── Packet Loss & Physical Channel Helpers ──────────────────────────────

    @staticmethod
    def _is_valid_number(value, allow_zero=True) -> bool:
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if not math.isfinite(float(value)):
            return False
        return float(value) >= 0.0 if allow_zero else float(value) > 0.0

    @staticmethod
    def _stable_sigmoid(z: float) -> float:
        """
        Evaluate 1 / (1 + exp(-z)) safely across extreme exponents while
        matching standard IEEE-754 float division inside normal numeric range.
        """
        neg_z = -z
        if -700.0 <= neg_z <= 700.0:
            return 1.0 / (1.0 + math.exp(neg_z))
        return 1.0 if z > 0.0 else 0.0

    @staticmethod
    def _packet_loss_prob(distance, effective_range=None):
        """
        Logistic packet loss probability P_loss(d, R).

        - Legacy mode: uses fixed scale denominator config.PLP_LEGACY_SCALE_M (300.0 m).
        - Normalized mode: uses dimensionless normalized distance d / R with
          midpoint config.PLP_MIDPOINT_FRACTION and slope config.PLP_SLOPE_FRACTION.
        """
        if not CommsMesh._is_valid_number(distance, allow_zero=True):
            raise ValueError(f"distance must be finite and >= 0, got {distance!r}")
        d = float(distance)

        if effective_range is None:
            rng_raw = getattr(config, "ACOUSTIC_RANGE", 3000)
        else:
            rng_raw = effective_range

        if not CommsMesh._is_valid_number(rng_raw, allow_zero=False):
            raise ValueError(f"effective_range must be finite and > 0, got {rng_raw!r}")
        rng = float(rng_raw)

        if CommsMesh._use_normalized_plp():
            u0 = float(getattr(config, "PLP_MIDPOINT_FRACTION", 0.70))
            s = float(getattr(config, "PLP_SLOPE_FRACTION", 0.10))
            if not CommsMesh._is_valid_number(s, allow_zero=False):
                raise ValueError(f"PLP_SLOPE_FRACTION must be finite and > 0, got {s!r}")
            z = ((d / rng) - u0) / s
            max_prob = float(getattr(config, "PLP_MAX_PROB", 1.0))
            prob = CommsMesh._stable_sigmoid(z)
            return max(0.0, min(max_prob, prob))

        scale_m = float(getattr(config, "PLP_LEGACY_SCALE_M", 300.0))
        if not CommsMesh._is_valid_number(scale_m, allow_zero=False):
            raise ValueError(f"PLP_LEGACY_SCALE_M must be finite and > 0, got {scale_m!r}")
        z = (d - 0.7 * rng) / scale_m
        return CommsMesh._stable_sigmoid(z)

    @staticmethod
    def is_link_in_range(distance, effective_range) -> bool:
        """Return True iff link distance falls strictly below effective acoustic range."""
        if not CommsMesh._is_valid_number(distance, allow_zero=True):
            raise ValueError(f"distance must be finite and >= 0, got {distance!r}")
        if not CommsMesh._is_valid_number(effective_range, allow_zero=False):
            raise ValueError(f"effective_range must be finite and > 0, got {effective_range!r}")
        return float(distance) < float(effective_range)

    @staticmethod
    def compute_link_packet_loss(distance, effective_range, thermocline_cross: bool = False):
        """
        Evaluate link reachability and packet-loss probability cleanly.

        Returns (in_range: bool, packet_loss_prob: Optional[float]).
        Out-of-range links return (False, None) instead of a probabilistic drop rate.
        """
        if not CommsMesh.is_link_in_range(distance, effective_range):
            return False, None

        plp = CommsMesh._packet_loss_prob(distance, effective_range)
        if thermocline_cross:
            plp += float(getattr(config, "THERMOCLINE_PENALTY", 0.15))
        max_prob = float(getattr(config, "PLP_MAX_PROB", 1.0))
        plp = max(0.0, min(max_prob, plp))
        return True, plp

    def _effective_sound_speed(self, sender_depth: float = 0.0, receiver_depth: float = None) -> float:
        """
        Determine acoustic sound speed (m/s) using the depth-aware ocean model
        when present, falling back to config.SOUND_SPEED.

        When sender and receiver are at different depths, the path midpoint depth
        avg_depth = (sender_depth + receiver_depth) / 2.0 is used because it reflects
        the average temperature/pressure regime along the straight-line ray and
        preserves symmetric bidirectional latency.
        """
        if not CommsMesh._is_valid_number(sender_depth, allow_zero=True):
            raise ValueError(f"sender_depth must be finite and >= 0, got {sender_depth!r}")
        if receiver_depth is None:
            avg_depth = float(sender_depth)
        else:
            if not CommsMesh._is_valid_number(receiver_depth, allow_zero=True):
                raise ValueError(f"receiver_depth must be finite and >= 0, got {receiver_depth!r}")
            avg_depth = (float(sender_depth) + float(receiver_depth)) / 2.0

        if self._ocean_env is not None:
            ss = float(self._ocean_env.sound_speed(avg_depth))
        else:
            ss = float(getattr(config, "SOUND_SPEED", 1500))

        if not CommsMesh._is_valid_number(ss, allow_zero=False):
            raise ValueError(f"sound_speed must be finite and > 0, got {ss!r}")
        return ss

    def compute_propagation_latency_ms(
        self,
        distance_3d: float,
        avg_depth: float = 0.0,
        sender_depth: float = None,
        receiver_depth: float = None,
    ) -> float:
        """Compute physical one-way acoustic propagation latency in milliseconds."""
        if not CommsMesh._is_valid_number(distance_3d, allow_zero=True):
            raise ValueError(f"distance_3d must be finite and >= 0, got {distance_3d!r}")
        d = float(distance_3d)
        if d == 0.0:
            return 0.0

        if sender_depth is not None or receiver_depth is not None:
            da = avg_depth if sender_depth is None else sender_depth
            db = avg_depth if receiver_depth is None else receiver_depth
            ss = self._effective_sound_speed(da, db)
        else:
            ss = self._effective_sound_speed(avg_depth)

        return (d / ss) * 1000.0

    def _latency_ms(self, distance_3d, avg_depth=0.0):
        """Legacy helper: propagation latency from 3D distance / depth-dependent sound speed."""
        return self.compute_propagation_latency_ms(distance_3d, avg_depth=avg_depth)

    def _effective_range(self, avg_depth):
        """Interpolated acoustic range: surface -> deep."""
        if self._ocean_env is not None:
            return self._ocean_env.effective_acoustic_range(avg_depth)
        return config.ACOUSTIC_RANGE

    def rebuild_graph(self, amv_positions: dict, amv_depths: dict = None):
        """Rebuild the full communication graph from current AMV positions."""
        self.graph.clear()
        if amv_depths is not None:
            self._amv_depths = amv_depths
        ids = list(amv_positions.keys())
        for aid in ids:
            self.graph.add_node(aid, pos=amv_positions[aid])

        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = ids[i], ids[j]
                pa = np.array(amv_positions[a])
                pb = np.array(amv_positions[b])
                dist_2d = float(np.linalg.norm(pa - pb))

                # 3D distance including depth
                da = self._amv_depths.get(a, 0.0)
                db = self._amv_depths.get(b, 0.0)
                dist_3d = math.sqrt(dist_2d**2 + (da - db)**2)
                avg_depth = (da + db) / 2.0

                eff_range = self._effective_range(avg_depth)
                if self.is_link_in_range(dist_3d, eff_range):
                    # Spatially variable thermocline
                    if self._ocean_env is not None:
                        thermo = self._ocean_env.local_thermocline(
                            (pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0)
                    else:
                        thermo = config.THERMOCLINE_DEPTH
                    thermocline_cross = (da < thermo and db > thermo) or (da > thermo and db < thermo)
                    _, plp = self.compute_link_packet_loss(dist_3d, eff_range, thermocline_cross=thermocline_cross)

                    self.graph.add_edge(
                        a, b,
                        distance=dist_3d,
                        latency_ms=self.compute_propagation_latency_ms(
                            dist_3d, sender_depth=da, receiver_depth=db
                        ),
                        packet_loss_prob=plp,
                        thermocline_cross=((da < thermo) != (db < thermo)),
                        weight=1.0 - plp,
                    )

    # ── Delay, Jitter & Envelope Helpers ────────────────────────────────────

    @staticmethod
    def _resolve_message_size_bits(msg_type: Optional[str], size_bits: Optional[int] = None) -> int:
        if size_bits is not None:
            if isinstance(size_bits, bool) or not isinstance(size_bits, int) or size_bits <= 0:
                raise ValueError(f"size_bits must be a positive int, got {size_bits!r}")
            return size_bits
        if msg_type == "telemetry":
            return int(getattr(config, "TELEMETRY_MSG_BITS", 512))
        return int(getattr(config, "DEFAULT_MSG_BITS", 512))

    @staticmethod
    def _resolve_ttl_steps(msg_type: Optional[str], ttl_steps: Optional[int] = None) -> Optional[int]:
        if ttl_steps is not None:
            if isinstance(ttl_steps, bool) or not isinstance(ttl_steps, int) or ttl_steps < 1:
                raise ValueError(f"ttl_steps must be an int >= 1, got {ttl_steps!r}")
            return ttl_steps
        if msg_type == "telemetry":
            return int(getattr(config, "TELEMETRY_TTL_STEPS", 10))
        if msg_type in ("auction", "outbid", "edmc", "deadlock_alert", "cbba", "pause_rank"):
            return int(getattr(config, "NEGOTIATION_TTL_STEPS", 10))
        return int(getattr(config, "DEFAULT_MESSAGE_TTL_STEPS", 10))

    @staticmethod
    def compute_serialization_delay_ms(size_bits: int) -> float:
        """Compute serialization delay (ms) from size_bits and config.ACOUSTIC_BITRATE_BPS."""
        if isinstance(size_bits, bool) or not isinstance(size_bits, (int, float)) or size_bits <= 0:
            raise ValueError(f"size_bits must be > 0, got {size_bits!r}")
        bitrate = float(getattr(config, "ACOUSTIC_BITRATE_BPS", 2400.0))
        if not CommsMesh._is_valid_number(bitrate, allow_zero=False):
            raise ValueError(f"ACOUSTIC_BITRATE_BPS must be > 0, got {bitrate!r}")
        return (float(size_bits) / bitrate) * 1000.0

    def _compute_jitter_ms(self, seq_num: int) -> float:
        max_jitter = float(getattr(config, "COMM_JITTER_MS", 0.0))
        if not CommsMesh._is_valid_number(max_jitter, allow_zero=True):
            raise ValueError(f"COMM_JITTER_MS must be finite and >= 0, got {max_jitter!r}")
        if max_jitter <= 0.0:
            return 0.0
        base_seed = 0 if self._rng_seed is None else self._rng_seed
        local_rng = random.Random(f"{base_seed}:{seq_num}")
        return local_rng.uniform(0.0, max_jitter)

    def compute_latency_breakdown(
        self,
        propagation_ms: float,
        size_bits: int,
        seq_num: int,
    ) -> dict:
        """Compute physical latency components in ms and non-negative total latency."""
        prop_ms = max(0.0, float(propagation_ms))
        if self._use_serialization_delay():
            ser_ms = self.compute_serialization_delay_ms(size_bits)
            proc_ms = float(getattr(config, "COMM_PROCESSING_DELAY_MS", 10.0))
            if not CommsMesh._is_valid_number(proc_ms, allow_zero=True):
                raise ValueError(f"COMM_PROCESSING_DELAY_MS must be >= 0, got {proc_ms!r}")
        else:
            ser_ms = 0.0
            proc_ms = 0.0

        jitter_ms = self._compute_jitter_ms(seq_num)
        total_ms = max(0.0, prop_ms + ser_ms + proc_ms + jitter_ms)
        return {
            "propagation_ms": prop_ms,
            "serialization_ms": ser_ms,
            "processing_ms": proc_ms,
            "jitter_ms": jitter_ms,
            "total_latency_ms": total_ms,
        }

    def compute_delivery_timestep(
        self,
        current_timestep: int,
        msg_type: Optional[str],
        total_latency_ms: float,
    ) -> int:
        """
        Convert physical latency (ms) into scheduled discrete delivery timestep
        using config.TIMESTEP_DURATION_MS while preserving SmartCom zero-delay
        negotiation semantics in legacy mode.
        """
        quantum_ms = float(getattr(config, "TIMESTEP_DURATION_MS", 100))
        if not CommsMesh._is_valid_number(quantum_ms, allow_zero=False):
            raise ValueError(f"TIMESTEP_DURATION_MS must be finite and > 0, got {quantum_ms!r}")

        is_negotiation = msg_type in ("auction", "pause_rank", "edmc", "cbba")
        if is_negotiation and not self._use_negotiation_delay():
            return int(current_timestep)

        raw_steps = math.ceil(max(0.0, float(total_latency_ms)) / quantum_ms)
        if is_negotiation and self._use_negotiation_delay():
            min_delay = int(getattr(config, "MIN_DELIVERY_DELAY_STEPS", 1))
            delay_steps = max(min_delay, raw_steps)
        else:
            delay_steps = raw_steps
        return int(current_timestep) + delay_steps

    @staticmethod
    def validate_envelope(envelope: Any) -> bool:
        """Validate required fields and types on a MessageEnvelope instance."""
        if not isinstance(envelope, MessageEnvelope):
            return False
        if not isinstance(envelope.message_id, str) or not envelope.message_id.strip():
            return False
        if not isinstance(envelope.message_type, str) or not envelope.message_type.strip():
            return False
        for id_val in (envelope.sender_id, envelope.receiver_id):
            if isinstance(id_val, bool) or not isinstance(id_val, int):
                return False
        for ts_val in (envelope.created_at, envelope.sent_at, envelope.delivery_at):
            if isinstance(ts_val, bool) or not isinstance(ts_val, int) or ts_val < 0:
                return False
        if envelope.delivery_at < envelope.created_at or envelope.sent_at < envelope.created_at:
            return False
        if envelope.expires_at is not None:
            if isinstance(envelope.expires_at, bool) or not isinstance(envelope.expires_at, int):
                return False
            if envelope.expires_at < envelope.sent_at:
                return False
        if isinstance(envelope.size_bits, bool) or not isinstance(envelope.size_bits, int) or envelope.size_bits <= 0:
            return False
        if envelope.payload is None:
            return False
        if not CommsMesh._is_valid_number(envelope.total_latency_ms, allow_zero=True):
            return False
        return True

    def enqueue_envelope(self, envelope: MessageEnvelope, count_as_transmission_attempt: bool = False) -> bool:
        """
        Validate and append an externally constructed envelope into the transit queue.

        If `envelope.message_id` has already been received or is already queued/buffered,
        it is treated as a suppressed duplicate attempt of an existing logical message
        (never incrementing `messages_offered`, `messages_received`, or `final_message_drops`).
        """
        is_tel = isinstance(envelope, MessageEnvelope) and envelope.message_type == "telemetry"
        is_neg = isinstance(envelope, MessageEnvelope) and envelope.message_type in NEGOTIATION_MESSAGE_TYPES

        if (
            isinstance(envelope, MessageEnvelope)
            and isinstance(envelope.message_id, str)
            and (envelope.message_id in self._received_message_ids or envelope.message_id in self._queued_or_ready_ids)
        ):
            self._record_duplicate_suppression(is_telemetry=is_tel)
            if count_as_transmission_attempt:
                self.transmission_attempts += 1
                self.transmitted_bits += max(0, int(envelope.size_bits)) if isinstance(envelope.size_bits, int) else 0
                if is_tel:
                    self.telemetry_stats["channel_attempts"] += 1
                    self.telemetry_stats["transmitted_bits"] += max(0, int(envelope.size_bits)) if isinstance(envelope.size_bits, int) else 0
                if is_neg:
                    self.negotiation_stats["transmission_attempts"] += 1
            return False

        self._total_sent += 1
        self.messages_offered += 1
        if is_tel:
            self.telemetry_stats["offered"] += 1
            self.telemetry_stats["tx_attempts"] += 1
        if is_neg:
            self.negotiation_stats["offered"] += 1

        if not self.validate_envelope(envelope):
            self._record_drop("malformed", is_telemetry=is_tel, is_negotiation=is_neg)
            return False

        self.offered_bits += envelope.size_bits
        self._queued_or_ready_ids.add(envelope.message_id)
        self._message_queue.append(envelope)
        self._update_max_queue_length()
        if is_tel:
            self.telemetry_stats["queued"] += 1
            self.telemetry_stats["queued_bits"] += envelope.size_bits
        return True

    # ── Messaging ───────────────────────────────────────────────────────────

    def send_message(
        self,
        sender_id,
        receiver_id,
        payload,
        current_timestep,
        size_bits: Optional[int] = None,
        ttl_steps: Optional[int] = None,
        message_type: Optional[str] = None,
    ):
        """
        Attempt to send a message. Returns True if queued, False if dropped.
        """
        self._total_sent += 1
        self.messages_offered += 1
        msg_type_hint = (
            message_type
            if message_type is not None
            else (payload.get("type") if isinstance(payload, dict) else "generic")
        )
        is_telemetry = msg_type_hint == "telemetry"
        is_negotiation = isinstance(msg_type_hint, str) and msg_type_hint in NEGOTIATION_MESSAGE_TYPES
        if is_telemetry:
            self.telemetry_stats["offered"] += 1
            self.telemetry_stats["tx_attempts"] += 1
        if is_negotiation:
            self.negotiation_stats["offered"] += 1

        if (
            isinstance(sender_id, bool)
            or isinstance(receiver_id, bool)
            or not isinstance(sender_id, int)
            or not isinstance(receiver_id, int)
            or isinstance(current_timestep, bool)
            or not isinstance(current_timestep, int)
            or current_timestep < 0
            or payload is None
            or not isinstance(msg_type_hint, str)
            or not msg_type_hint.strip()
        ):
            self._record_drop("malformed", is_telemetry=is_telemetry, is_negotiation=is_negotiation)
            return False

        try:
            resolved_bits = self._resolve_message_size_bits(msg_type_hint, size_bits=size_bits)
        except ValueError:
            self._record_drop("malformed", is_telemetry=is_telemetry, is_negotiation=is_negotiation)
            return False

        self.offered_bits += resolved_bits

        if not self.graph.has_edge(sender_id, receiver_id):
            self._record_drop("out_of_range", is_telemetry=is_telemetry, is_negotiation=is_negotiation)
            return False

        # Acoustic bandwidth constraint — per-link message budget
        link_key = (sender_id, receiver_id)
        current_count = self._per_link_counts.get(link_key, 0)
        if current_count >= config.MAX_MESSAGES_PER_LINK:
            global RAW_CONGESTION_DROPS
            RAW_CONGESTION_DROPS += 1
            self.congestion_drops += 1
            self._record_drop("congestion", is_telemetry=is_telemetry, is_negotiation=is_negotiation)
            return False
        self._per_link_counts[link_key] = current_count + 1

        edge = self.graph.edges[sender_id, receiver_id]
        plp = edge["packet_loss_prob"]

        # Track thermocline crossings
        thermocline_cross = bool(edge.get("thermocline_cross", False))
        if thermocline_cross:
            self._thermocline_messages += 1

        # Bernoulli: success with prob (1 - plp)
        if self._use_uniform_retries():
            attempts = int(getattr(config, "MESSAGE_MAX_ATTEMPTS", 1))
        elif config.ALLOCATOR_MODE in ("auction", "vanilla_auction"):
            is_critical = (
                isinstance(payload, dict)
                and (
                    payload.get("type") in ("deadlock_alert", "outbid", "edmc")
                    or payload.get("message_priority") == "critical"
                )
            )
            attempts = 2 if is_critical else 1
        else:
            attempts = 1

        delivered_prob = False
        used_attempts = 0
        for _ in range(max(1, attempts)):
            used_attempts += 1
            self.transmission_attempts += 1
            self.transmitted_bits += resolved_bits
            if is_telemetry:
                self.telemetry_stats["channel_attempts"] += 1
                self.telemetry_stats["transmitted_bits"] += resolved_bits
            if is_negotiation:
                self.negotiation_stats["transmission_attempts"] += 1
            if random.random() >= plp:
                delivered_prob = True
                break
            self.attempt_failures += 1

        if delivered_prob:
            self.successful_channel_transmissions += 1
            if is_telemetry:
                self.telemetry_stats["successful_transmissions"] += 1
            if is_negotiation:
                self.negotiation_stats["successful_transmissions"] += 1
        else:
            self._record_drop("packet_loss", is_telemetry=is_telemetry, is_negotiation=is_negotiation)
            return False

        msg_type = msg_type_hint
        self._next_msg_seq += 1
        seq_num = self._next_msg_seq
        msg_id = f"msg-{sender_id}-{receiver_id}-{current_timestep}-{seq_num:06d}"

        try:
            latency_info = self.compute_latency_breakdown(
                edge["latency_ms"], size_bits=resolved_bits, seq_num=seq_num
            )
            delivery_ts = self.compute_delivery_timestep(
                current_timestep, msg_type, latency_info["total_latency_ms"]
            )
            expires_at = None
            if self._record_ttl_metadata():
                resolved_ttl = self._resolve_ttl_steps(msg_type, ttl_steps=ttl_steps)
                expires_at = int(current_timestep) + resolved_ttl
        except ValueError:
            self._record_drop("malformed", is_telemetry=is_telemetry, is_negotiation=is_negotiation)
            return False

        # Never mutate caller's payload in place
        payload_copy = copy.deepcopy(payload)
        checksum = None

        # Checksum / Tampering Logic
        if isinstance(payload_copy, dict):
            should_spoof = False
            spoof_messages = getattr(config, "SPOOF_MESSAGES", [])
            if msg_type in spoof_messages:
                should_spoof = True
            elif (sender_id, receiver_id) in spoof_messages or (receiver_id, sender_id) in spoof_messages:
                should_spoof = True

            from security.message_integrity import MessageIntegrityVerifier
            if should_spoof:
                spoof_mode = getattr(config, "SPOOF_MODE", None)
                if spoof_mode == "corrupt_payload":
                    if payload_copy.get("type") == "auction" and sender_id == 1:
                        payload_copy["bid_value"] = 999.0
                        spoofed_tid = getattr(config, "SPOOFED_TASK_ID", None)
                        if spoofed_tid is not None:
                            payload_copy["task_id"] = spoofed_tid
                    checksum = MessageIntegrityVerifier.generate_checksum(payload_copy)
                    payload_copy["checksum"] = checksum
                elif spoof_mode == "bypass_checksum":
                    checksum = MessageIntegrityVerifier.generate_checksum(payload_copy)
                    payload_copy["checksum"] = checksum
                    if payload_copy.get("type") == "auction" and sender_id == 1:
                        payload_copy["bid_value"] = 999.0
                        spoofed_tid = getattr(config, "SPOOFED_TASK_ID", None)
                        if spoofed_tid is not None:
                            payload_copy["task_id"] = spoofed_tid
            else:
                checksum = MessageIntegrityVerifier.generate_checksum(payload_copy)
                payload_copy["checksum"] = checksum

        envelope = MessageEnvelope(
            message_id=msg_id,
            message_type=msg_type,
            sender_id=sender_id,
            receiver_id=receiver_id,
            created_at=current_timestep,
            sent_at=current_timestep,
            delivery_at=delivery_ts,
            expires_at=expires_at,
            payload=payload_copy,
            size_bits=resolved_bits,
            checksum=checksum,
            propagation_ms=latency_info["propagation_ms"],
            serialization_ms=latency_info["serialization_ms"],
            processing_ms=latency_info["processing_ms"],
            jitter_ms=latency_info["jitter_ms"],
            total_latency_ms=latency_info["total_latency_ms"],
            sequence_num=seq_num,
            attempt_count=used_attempts,
            thermocline_cross=thermocline_cross,
        )

        if not self.validate_envelope(envelope):
            self._record_drop("malformed", is_telemetry=is_telemetry, is_negotiation=is_negotiation)
            return False

        self._queued_or_ready_ids.add(envelope.message_id)
        self._message_queue.append(envelope)
        self._update_max_queue_length()
        if is_telemetry:
            self.telemetry_stats["queued"] += 1
            self.telemetry_stats["queued_bits"] += envelope.size_bits
        return True

    def _delivery_sort_key(self, envelope: MessageEnvelope):
        """
        Deterministic tie-breaking key for messages sharing a delivery step.
        When auction/vanilla_auction priority ordering is active, critical types sort
        first, then earliest delivery_at, monotonic sequence_num, and message_id.
        """
        priority_rank = 1
        if config.ALLOCATOR_MODE in ("auction", "vanilla_auction") and isinstance(envelope.payload, dict):
            if (
                envelope.payload.get("type") in ("deadlock_alert", "outbid", "edmc")
                or envelope.payload.get("message_priority") == "critical"
            ):
                priority_rank = 0
        return (priority_rank, envelope.delivery_at, envelope.sequence_num, envelope.message_id)

    def advance_queue(self, current_timestep: int):
        """Advance transport queue to `current_timestep` without consuming messages."""
        self._advance_ready_queue(current_timestep)

    def _advance_ready_queue(self, current_timestep: int):
        """
        Reset per-link bandwidth budget once per timestep and promote envelopes
        into receiver inboxes at transport receipt (`delivery_at <= current_timestep`),
        enforcing validation, TTL expiry (when enabled), deduplication, and HMAC checks.
        End-to-end transport latency is recorded here upon inbox acceptance.
        """
        if getattr(self, "_last_reset_timestep", -1) != current_timestep:
            self._per_link_counts = {}
            self._last_reset_timestep = current_timestep

        self.record_queue_sample(timestep=current_timestep)

        remaining = []
        from security.message_integrity import MessageIntegrityVerifier

        for item in self._message_queue:
            is_tel = isinstance(item, MessageEnvelope) and item.message_type == "telemetry"
            is_neg = isinstance(item, MessageEnvelope) and item.message_type in NEGOTIATION_MESSAGE_TYPES
            if not self.validate_envelope(item):
                if isinstance(item, MessageEnvelope):
                    self._queued_or_ready_ids.discard(item.message_id)
                self._record_drop("malformed", is_telemetry=is_tel, is_negotiation=is_neg)
                continue

            if item.message_id in self._received_message_ids:
                self._queued_or_ready_ids.discard(item.message_id)
                self._record_duplicate_suppression(is_telemetry=is_tel)
                continue

            if (
                self._record_ttl_metadata()
                and item.expires_at is not None
                and current_timestep > item.expires_at
            ):
                self._queued_or_ready_ids.discard(item.message_id)
                self._record_drop("expired", is_telemetry=is_tel, is_negotiation=is_neg)
                continue

            if item.delivery_at <= current_timestep:
                is_valid = True
                if isinstance(item.payload, dict):
                    is_valid = MessageIntegrityVerifier.verify_checksum(item.payload)
                    if not is_valid:
                        print(
                            f"  [CHECKSUM FAILURE] t={current_timestep}: Message from AMV{item.sender_id} "
                            f"to AMV{item.receiver_id} failed integrity verification! Dropping payload: {item.payload}"
                        )

                if is_valid:
                    self._received_message_ids.add(item.message_id)
                    self.messages_received += 1
                    self.received_bits += item.size_bits
                    self._received_latency_ms.append(float(item.total_latency_ms))
                    self._received_delay_steps.append(max(0, int(item.delivery_at) - int(item.sent_at)))
                    if is_tel:
                        self.telemetry_stats["received"] += 1
                        self.telemetry_stats["delivered"] += 1
                        self.telemetry_stats["received_bits"] += item.size_bits
                        self.telemetry_stats["delivered_bits"] += item.size_bits
                    if is_neg:
                        self.negotiation_stats["received"] += 1
                    self._ready_inbox[item.receiver_id][item.message_type].append(item)
                else:
                    self._queued_or_ready_ids.discard(item.message_id)
                    self._record_drop("checksum_invalid", is_telemetry=is_tel, is_negotiation=is_neg)
            else:
                remaining.append(item)

        self._message_queue = remaining

    def deliver_envelopes(
        self,
        current_timestep,
        message_types=None,
        receiver_ids=None,
        peek: bool = False,
    ):
        """
        Return {receiver_id: [MessageEnvelope, ...]} for ready messages matching
        optional `message_types` and `receiver_ids`.

        When `message_types` or `receiver_ids` are supplied (typed retrieval),
        unmatched messages remain safely buffered in `self._ready_inbox` inside
        this CommsMesh for their intended consumers. Untyped calls
        (`message_types=None`) retrieve non-telemetry messages only so legacy
        consensus/CBBA consumers never pop or discard `"telemetry"` envelopes.
        """
        self._advance_ready_queue(current_timestep)

        if message_types is None:
            type_filter = None
        elif isinstance(message_types, str):
            type_filter = {message_types}
        else:
            type_filter = set(message_types)

        recv_filter = None if receiver_ids is None else set(receiver_ids)

        ready_envelopes = defaultdict(list)
        empty_receivers = []

        for receiver_id, by_type in list(self._ready_inbox.items()):
            if recv_filter is not None and receiver_id not in recv_filter:
                continue

            matched_types = (
                [mtype for mtype in list(by_type.keys()) if mtype != "telemetry"]
                if type_filter is None
                else [mtype for mtype in list(by_type.keys()) if mtype in type_filter]
            )

            for mtype in matched_types:
                items = by_type[mtype]
                if not items:
                    continue
                if not peek:
                    for env in items:
                        is_tel = env.message_type == "telemetry"
                        is_neg = env.message_type in NEGOTIATION_MESSAGE_TYPES
                        if env.message_id in self._consumed_message_ids:
                            self._queued_or_ready_ids.discard(env.message_id)
                            self._record_duplicate_suppression(is_telemetry=is_tel)
                            continue
                        self._consumed_message_ids.add(env.message_id)
                        self._queued_or_ready_ids.discard(env.message_id)
                        self.messages_consumed += 1
                        self.consumed_bits += env.size_bits
                        if is_tel:
                            self.telemetry_stats["consumed"] += 1
                            self.telemetry_stats["consumed_bits"] += env.size_bits
                        if is_neg:
                            self.negotiation_stats["consumed"] += 1
                        ready_envelopes[receiver_id].append(env)
                    del by_type[mtype]
                else:
                    ready_envelopes[receiver_id].extend(items)

            if not peek and not by_type:
                empty_receivers.append(receiver_id)

        for rid in empty_receivers:
            del self._ready_inbox[rid]

        for receiver_id in ready_envelopes:
            ready_envelopes[receiver_id].sort(key=self._delivery_sort_key)

        result = dict(ready_envelopes)
        self.last_delivered_envelopes = result
        return result

    def deliver_messages(
        self,
        current_timestep,
        message_types=None,
        receiver_ids=None,
        peek: bool = False,
    ):
        """
        Return {receiver_id: [payloads]} for ready messages matching optional filters.
        Preserves legacy return structure over validated MessageEnvelopes.
        """
        envelopes_by_receiver = self.deliver_envelopes(
            current_timestep,
            message_types=message_types,
            receiver_ids=receiver_ids,
            peek=peek,
        )
        return {
            receiver_id: [env.payload for env in env_list]
            for receiver_id, env_list in envelopes_by_receiver.items()
        }

    def get_ready_inbox_counts(self) -> dict:
        """Return count of unconsumed ready envelopes grouped by message_type."""
        counts = defaultdict(int)
        for by_type in self._ready_inbox.values():
            for mtype, items in by_type.items():
                if items:
                    counts[mtype] += len(items)
        return dict(counts)

    def get_telemetry_metrics(self) -> dict:
        """Return unambiguous telemetry transport statistics."""
        stats = dict(self.telemetry_stats)
        stats["expired_or_invalid_drops"] = (
            stats["expired_drops"]
            + stats["checksum_invalid_drops"]
            + stats["malformed_drops"]
        )
        return stats

    def get_graph_snapshot(self):
        """Return a copy of the current graph for visualization."""
        return self.graph.copy()

    def log_packet_stats(self):
        """Return total sent, total dropped, drop rate, thermocline count, and congestion."""
        drop_rate = self._total_dropped / max(self._total_sent, 1)
        return {
            "total_sent": self._total_sent,
            "total_dropped": self._total_dropped,
            "drop_rate": drop_rate,
            "thermocline_messages": self._thermocline_messages,
            "congestion_drops": self.congestion_drops,
        }

    def get_transport_stats(self):
        """Return extended per-instance transport counters, latencies, and queue stats."""
        stats = self.log_packet_stats()
        stats["messages_offered"] = self.messages_offered
        stats["transmission_attempts"] = self.transmission_attempts
        stats["successful_channel_transmissions"] = self.successful_channel_transmissions
        stats["attempt_failures"] = self.attempt_failures
        stats["messages_received"] = self.messages_received
        stats["messages_consumed"] = self.messages_consumed
        stats["messages_delivered"] = self.messages_received
        stats["final_message_drops"] = self.final_message_drops
        stats["duplicate_attempts_suppressed"] = self.duplicate_attempts_suppressed
        stats["drop_reasons"] = dict(self.drop_reasons)
        stats["offered_bits"] = self.offered_bits
        stats["transmitted_bits"] = self.transmitted_bits
        stats["received_bits"] = self.received_bits
        stats["consumed_bits"] = self.consumed_bits
        stats["delivered_bits"] = self.received_bits
        stats["latency_ms_samples"] = list(self._received_latency_ms)
        stats["delay_step_samples"] = list(self._received_delay_steps)
        stats["queue_length_samples"] = list(self._queue_length_samples)
        stats["max_queue_length"] = self.max_queue_length
        stats["messages_in_transit"] = len(self._message_queue)
        stats["messages_waiting_in_inbox"] = self._current_inbox_length()
        stats["messages_in_transit_or_inbox"] = self._current_total_queue_length()
        stats["queued_count"] = self._current_total_queue_length()
        stats["ready_inbox_counts"] = self.get_ready_inbox_counts()
        stats["negotiation_stats"] = dict(self.negotiation_stats)
        stats["telemetry_stats"] = self.get_telemetry_metrics()
        return stats

    def algebraic_connectivity(self):
        """Estimate algebraic connectivity (λ₂) of the current graph."""
        if self.graph.number_of_nodes() < 2:
            return 0.0
        
        # Create a filtered copy of the graph keeping only reliable links
        reliable_graph = nx.Graph()
        reliable_graph.add_nodes_from(self.graph.nodes())
        for u, v, d in self.graph.edges(data=True):
            w = d.get('weight', 1.0)
            # Link is reliable if packet loss probability is below 85%
            if w >= 0.15:
                reliable_graph.add_edge(u, v, weight=w)
                
        if not nx.is_connected(reliable_graph):
            return 0.0
        try:
            # Construct dense Laplacian manually for speed
            nodes = sorted(list(reliable_graph.nodes()))
            n = len(nodes)
            node_to_idx = {node: idx for idx, node in enumerate(nodes)}
            L = np.zeros((n, n))
            for u, v, d in reliable_graph.edges(data=True):
                w = d.get('weight', 1.0)
                ui = node_to_idx[u]
                vi = node_to_idx[v]
                L[ui, vi] = -w
                L[vi, ui] = -w
                L[ui, ui] += w
                L[vi, vi] += w
            
            # Compute eigenvalues (sorted ascending)
            eigenvalues = np.linalg.eigvalsh(L)
            if len(eigenvalues) >= 2:
                return float(eigenvalues[1])
            return 0.0
        except Exception:
            return 0.0
