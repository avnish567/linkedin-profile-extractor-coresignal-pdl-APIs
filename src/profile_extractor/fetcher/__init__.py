"""API fetcher protocol and offline test fetcher."""

from collections.abc import Mapping
from typing import Protocol

from profile_extractor.models import FetchResult, Meta, Profile, ProfileDocument, Reason, Status
from profile_extractor.urls import extract_slug


class Fetcher(Protocol):
    """Protocol defining the interface for fetching LinkedIn profiles."""

    def fetch(self, url: str) -> FetchResult:
        """Look up the profile at the given canonical profile URL."""
        ...

    def close(self) -> None:
        """Release underlying resources (e.g. browser context, session)."""
        ...


class FakeFetcher:
    """Configurable test fetcher that returns pre-arranged outcomes or raises exceptions."""

    def __init__(
        self,
        outcomes: Mapping[str, FetchResult | Exception] | None = None,
        default_status: Status = Status.OK,
    ) -> None:
        self.outcomes: Mapping[str, FetchResult | Exception] = outcomes or {}
        self.default_status = default_status
        self.fetched_urls: list[str] = []
        self.is_closed = False

    def fetch(self, url: str) -> FetchResult:
        """Simulate fetching by looking up configured outcome for slug."""
        self.fetched_urls.append(url)
        slug = extract_slug(url)

        if slug in self.outcomes:
            outcome = self.outcomes[slug]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        if self.default_status == Status.OK:
            return FetchResult(
                url=url,
                status=Status.OK,
                document=ProfileDocument(
                    meta=Meta(source_url=url, slug=slug, status=Status.OK),
                    profile=Profile(name=slug),
                ),
            )

        return FetchResult(
            url=url,
            status=Status.UNREACHABLE,
            reason=Reason.NOT_FOUND,
            detail=f"Fake not found for {slug}",
        )

    def close(self) -> None:
        """Mark fetcher as closed."""
        self.is_closed = True


__all__ = [
    "FakeFetcher",
    "FetchResult",
    "Fetcher",
]
