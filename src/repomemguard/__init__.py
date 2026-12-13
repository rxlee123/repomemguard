"""RepoMemGuard: cross-session engineering memory for coding agents, built on Meko."""
__version__ = "1.0.2"

from .engine import RepoMemGuard  # noqa: E402
from .records import KINDS, MemoryRecord  # noqa: E402
from .redact import redact  # noqa: E402

__all__ = ["RepoMemGuard", "MemoryRecord", "KINDS", "redact", "__version__"]
