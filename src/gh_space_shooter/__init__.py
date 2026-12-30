"""GitHub contribution graph gamification tool."""

from typing import TYPE_CHECKING, Any

from .contributions import ContributionData, ContributionDay, ContributionWeek
from .output import resolve_output_provider

if TYPE_CHECKING:
    from .github_client import GitHubAPIError, GitHubClient

__version__ = "0.1.0"

__all__ = [
    "GitHubClient",
    "GitHubAPIError",
    "ContributionData",
    "ContributionDay",
    "ContributionWeek",
    "resolve_output_provider",
]


def __getattr__(name: str) -> Any:
    """Load the API client on first use, so rendering needs no network libraries."""
    if name in ("GitHubClient", "GitHubAPIError"):
        from . import github_client

        return getattr(github_client, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
