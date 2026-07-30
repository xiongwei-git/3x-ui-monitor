from dataclasses import dataclass, field


@dataclass(frozen=True)
class NodeSnapshot:
    node_key: str
    name: str
    is_local: bool
    status: str
    xray_state: str
    panel_version: str = ""
    xray_version: str = ""
    cpu_percent: float = 0
    memory_percent: float = 0
    disk_percent: float = 0
    latency_ms: int = 0
    last_heartbeat: int = 0
    config_dirty: bool = False


@dataclass(frozen=True)
class ClientSnapshot:
    email: str
    enabled: bool
    online: bool
    up: int
    down: int
    ip_count: int
    last_online: int = 0

    @property
    def traffic_total(self) -> int:
        return self.up + self.down


@dataclass(frozen=True)
class ClientConnectionSnapshot:
    node_key: str
    email: str
    ip_address: str
    observed_at: int
    active: bool


@dataclass(frozen=True)
class PresenceSnapshot:
    clients: list[ClientSnapshot]
    connections: list[ClientConnectionSnapshot]


@dataclass(frozen=True)
class SourceSnapshot:
    nodes: list[NodeSnapshot]
    clients: list[ClientSnapshot]
    warnings: list[str] = field(default_factory=list)
