"""What one run of the facts command found."""

from dataclasses import dataclass, field

MAX_REJECTED_RATIO = 0.5


@dataclass
class FactsSummary:
    """Counts over every readable PDF of the source, including those read in earlier runs."""

    source: str
    model: str | None = None
    documents: int = 0
    read_now: int = 0
    asked: int = 0
    found: int = 0
    not_stated: int = 0
    rejected: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def broken(self) -> list[str]:
        """Facts rejected in most documents: the documents changed, not one odd PDF."""
        names = [name for _, name, _ in self.rejected]
        return [
            name
            for name in dict.fromkeys(names)
            if names.count(name) / self.documents > MAX_REJECTED_RATIO
        ]

    @property
    def succeeded(self) -> bool:
        return not self.broken
