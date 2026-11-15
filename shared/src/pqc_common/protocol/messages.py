"""Message types and reason codes.

Every fallback, failed handshake and closed session carries a reason code from here.
That is what lets the dashboard tell an expected fallback from a suspicious one.
"""
from __future__ import annotations

PROTOCOL_VERSION = 1

# Handshake, in the order they travel.
CLIENT_HELLO = "client_hello"
SERVER_HELLO = "server_hello"
HANDSHAKE_REJECT = "handshake_reject"
KEY_SHARE = "key_share"
KEY_CONFIRM = "key_confirm"
CLIENT_FINISH = "client_finish"
HANDSHAKE_ABORT = "handshake_abort"

# Encrypted record envelope.
RECORD = "record"

# Payloads inside a record.
CONFIRM = "confirm"
READINGS = "readings"
HEARTBEAT = "heartbeat"
DEVICE_STATUS = "device_status"
COMMAND = "command"
COMMAND_ACK = "command_ack"
REKEY_INIT = "rekey_init"
REKEY_CONFIRM = "rekey_confirm"
GOODBYE = "goodbye"

# Gateway to cloud.
GATEWAY_HELLO = "gateway_hello"
BATCH = "batch"
BATCH_ACK = "batch_ack"
POLICY = "policy"


class Reason:
    """Reason codes. Keep the strings stable: the dashboard groups on them."""

    # Policy and negotiation
    POLICY_REJECTED_MODE = "policy_rejected_mode"
    POLICY_REQUIRES_PQ = "policy_requires_pq"
    CLASSICAL_NOT_ALLOWED = "classical_not_allowed"
    NO_SHARED_MODE = "no_shared_mode"
    DOWNGRADE_DETECTED = "downgrade_detected"

    # Cryptography and identity
    MLKEM_HANDSHAKE_FAILED = "mlkem_handshake_failed"
    SIMULATED_MLKEM_FAILURE = "simulated_mlkem_failure"
    KEM_DECAPSULATION_FAILED = "kem_decapsulation_failed"
    SIGNATURE_INVALID = "signature_invalid"
    CERTIFICATE_INVALID = "certificate_invalid"
    TRANSCRIPT_MISMATCH = "transcript_mismatch"
    RECORD_AUTHENTICATION_FAILED = "record_authentication_failed"
    COUNTER_OUT_OF_ORDER = "counter_out_of_order"

    # Links and lifecycle
    TIMEOUT = "timeout"
    LINK_DOWN = "link_down"
    PEER_REJECTED = "peer_rejected"
    PROTOCOL_ERROR = "protocol_error"
    MIGRATION = "migration"
    OPERATOR_ROLLBACK = "operator_rollback"
    METER_STOPPED = "meter_stopped"
    SIMULATED_OUTAGE = "simulated_outage"
    KEY_RENEWAL = "key_renewal"
    GATEWAY_SHUTDOWN = "gateway_shutdown"

    # Reading validation
    VALUE_OUT_OF_RANGE = "value_out_of_range"
    TIMESTAMP_OUT_OF_RANGE = "timestamp_out_of_range"
    DUPLICATE_READING = "duplicate_reading"
    WRONG_SENSOR_ID = "wrong_sensor_id"


# Simulator and protocol commands, as the two groups the spec names.
PROTOCOL_COMMANDS = frozenset({"request_migration", "set_policy", "renew_keys"})
SIMULATOR_COMMANDS = frozenset({"start", "stop", "force_legacy", "simulate_outage", "simulate_mlkem_failure"})
ALL_COMMANDS = PROTOCOL_COMMANDS | SIMULATOR_COMMANDS
