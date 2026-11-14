"""Python versions of the Postgres enum types. Member names equal the database labels."""
from enum import Enum

class CryptoMode(str, Enum):
    classical = "classical"
    hybrid = "hybrid"
    pq_only = "pq_only"


class DeviceStatus(str, Enum):
    online = "online"
    migrating = "migrating"
    offline = "offline"


class FallbackType(str, Enum):
    automatic = "automatic"
    simulated = "simulated"
    deliberate_rollback = "deliberate_rollback"


class RenewalTrigger(str, Enum):
    scheduled = "scheduled"
    operator = "operator"