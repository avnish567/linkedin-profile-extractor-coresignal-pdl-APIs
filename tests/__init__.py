"""Test suite for profile_extractor."""

from profile_extractor.models import FetchResult, Meta, Profile, ProfileDocument, Status
from profile_extractor.urls import extract_slug


def successful_lookup(url: str, **fields: str) -> FetchResult:
    return FetchResult(
        url=url,
        status=Status.OK,
        document=ProfileDocument(
            meta=Meta(source_url=url, slug=extract_slug(url), status=Status.OK),
            profile=Profile(**fields),
        ),
    )
