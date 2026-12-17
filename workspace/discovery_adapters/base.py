from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class DiscoveryBatch:
    items: list[dict]
    next_cursor: str = ""
    diagnostics: dict = field(default_factory=dict)
    not_modified: bool = False
    etag: str = ""
    last_modified: str = ""


class DiscoveryAdapter(ABC):
    """Bounded, read-only source adapter contract."""

    key = ""

    @abstractmethod
    def discover(self, config, cursor, limit):
        """Return only source-backed items and non-sensitive diagnostics."""

