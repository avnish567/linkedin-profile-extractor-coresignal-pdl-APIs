"""CoreSignal lookups."""

import json
import os
import socket
import ssl
import sys
import threading
from datetime import UTC, datetime
from http.client import HTTPException, HTTPSConnection, IncompleteRead
from urllib.parse import quote

from profile_extractor.fetcher.coresignal_skills import enrich_skills
from profile_extractor.fetcher.pdl_fetcher import ProviderRunStopped
from profile_extractor.logging_setup import get_logger
from profile_extractor.models import (
    PROVIDER_STOP_REASONS,
    CertificationItem,
    EducationItem,
    ExperienceItem,
    FetchResult,
    LanguageItem,
    Meta,
    Profile,
    ProfileDocument,
    ProjectItem,
    Reason,
    Status,
    TestScoreItem,
)
from profile_extractor.urls import extract_slug

OUTPUT_DIR = "Output_Via_CoreSignal_API"


def _text(row: dict, *keys: str) -> str | None:
    for key in keys:
        value = row.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            value = str(value).strip()
            if value:
                return value
    return None


def _skills(values: object) -> list[str] | None:
    if isinstance(values, str):
        values = values.split(",")
    unique = {}
    if isinstance(values, list):
        for item in values:
            if isinstance(item, dict):
                item = _text(item, "skill", "name", "skill_name", "title")
            if isinstance(item, str) and item.strip():
                unique.setdefault(" ".join(item.split()).casefold(), item.strip())
    return list(unique.values()) or None


def _current(job: dict) -> bool:
    marker = job.get("is_current")
    if marker is not None:
        return str(marker).strip().lower() in {"1", "true", "yes"}
    return (_text(job, "date_to", "end_date") or "").lower() in {"present", "current", "now"}


def _dates(row: dict, current: bool = False) -> str | None:
    start = _text(row, "date_from", "start_date")
    end = "Present" if current else _text(row, "date_to", "end_date")
    return " - ".join(v for v in (start, end) if v) or None


def _distinct(items):
    # Compare the complete mapped record, including descriptions and credential IDs.
    unique = {}
    for item in items:
        unique.setdefault(item.model_dump_json(exclude_none=True), item)
    return list(unique.values()) or None


def _deletion_status(row: dict) -> bool | None:
    """An explicit active flag takes precedence over an old deletion timestamp."""
    flag = str(row.get("deleted")).strip().lower()
    if flag in {"0", "false"}:
        return False
    if flag in {"1", "true"} or _text(row, "deleted_at"):
        return True
    return None


def _profile_order(row: object) -> int:
    order = _text(row, "order_in_profile") if isinstance(row, dict) else None
    return int(order) if order and order.isdecimal() and len(order) < 10 else 10**10


def _score_date(row: dict) -> str | None:
    date = _text(row, "date", "test_date")
    if date:
        return date
    year = _text(row, "date_year")
    month = _text(row, "date_month")
    day = _text(row, "date_day")
    if not year or not month:
        return year
    return f"{year}-{month.zfill(2)}" + (f"-{day.zfill(2)}" if day else "")


def _base_record(record: dict, warnings: list[str]) -> dict:
    """Filter a copy so raw responses remain available for comparison."""

    def active(values: object, section: str) -> object:
        if not isinstance(values, list):
            return values
        kept = []
        unknown = 0
        for value in values:
            if isinstance(value, dict):
                status = _deletion_status(value)
                if status:
                    continue
                if status is None:
                    unknown += 1
                if "skills" in value:
                    value = {**value, "skills": active(value["skills"], section + ".skills")}
            elif isinstance(value, str) and value.strip():
                unknown += 1
            kept.append(value)
        if unknown:
            warnings.append(f"{section}: retained {unknown} entries with unknown deletion status.")
        return sorted(kept, key=_profile_order)

    result = record.copy()
    # Keep job/project skills in their own sections, separate from listed profile skills.
    listed = []
    for key in ("skills", "explicit_skills", "listed_skills", "profile_skills", "member_skills"):
        values = active(record.get(key), key)
        if isinstance(values, list):
            listed.extend(values)
        elif isinstance(values, str):
            listed.extend(values.split(","))
    result["skills"] = _skills(sorted(listed, key=_profile_order))
    if not result["skills"]:
        warnings.append("skills: CoreSignal provided no explicitly listed profile skills.")
    for section in (
        "experience",
        "education",
        "projects",
        "certifications",
        "languages",
        "test_scores",
    ):
        if section in record:
            result[section] = active(record[section], section)

    languages = result.get("languages")
    if isinstance(languages, list):
        result["languages"] = [
            {
                "language": _text(item, "language", "name", "language_name"),
                "proficiency": _text(item, "proficiency", "level", "proficiency_level"),
            }
            if isinstance(item, dict)
            else item
            for item in languages
        ]

    # A summary title from a removed role must not become the fallback current job.
    title = _text(record, "title", "job_title")
    if title and isinstance(record.get("experience"), list):
        for job in record["experience"]:
            if not isinstance(job, dict):
                continue
            name = _text(job, "title", "job_title")
            if name and name.casefold() == title.casefold() and _deletion_status(job):
                result.pop("title", None)
                result.pop("job_title", None)
                break
    return result


def _profile(record: dict, *, warnings: list[str] | None = None) -> Profile:
    record = _base_record(record, warnings if warnings is not None else [])

    def rows(section: str) -> list[dict]:
        values = record.get(section)
        return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []

    experience = rows("experience")
    jobs = _distinct(
        ExperienceItem(
            title=_text(r, "title", "job_title"),
            company=_text(r, "company_name", "company"),
            company_url=_text(r, "company_url"),
            duration=_text(r, "duration"),
            description=_text(r, "description"),
            location=_text(r, "location"),
            dates=_dates(r, _current(r)),
            skills_preview=", ".join(_skills(r.get("skills")) or []) or None,
        )
        for r in experience
        if _text(r, "title", "job_title", "company_name", "company", "description")
    )
    current_roles = [r for r in experience if _current(r) and _text(r, "title", "job_title")]

    def rank(r: dict) -> tuple[bool, int]:
        order = _text(r, "order_in_profile") or ""
        return r.get("is_current") is None, int(order) if order.isdecimal() and len(
            order
        ) < 10 else 999999

    primary = min(current_roles, key=rank, default={})
    schools = _distinct(
        EducationItem(
            school=_text(r, "institution_name", "institution", "school"),
            degree=_text(r, "degree", "program"),
            field_of_study=_text(r, "field_of_study", "specialization", "major")
            or (_text(r, "program") if _text(r, "degree") else None),
            description=_text(r, "description"),
            grade=_text(r, "grade"),
            activities=_text(r, "activities_and_societies", "activities"),
            institution_url=_text(r, "institution_url"),
            dates=_dates(r),
        )
        for r in rows("education")
        if _text(
            r,
            "institution_name",
            "institution",
            "school",
            "degree",
            "program",
            "field_of_study",
            "specialization",
            "major",
        )
    )
    projects = _distinct(
        ProjectItem(
            title=_text(r, "name", "title"),
            description=_text(r, "description"),
            dates=_dates(r),
            url=_text(r, "project_url", "url"),
            skills=_skills(r.get("skills")),
        )
        for r in rows("projects")
        if _text(r, "name", "title", "description", "project_url", "url")
    )
    certificates = _distinct(
        CertificationItem(
            name=_text(r, "title", "name"),
            issuer=_text(r, "issuer", "issuing_organization"),
            issue_date=_text(r, "date_from", "issue_date"),
            expiration_date=_text(r, "date_to", "expiration_date"),
            credential_id=_text(r, "credential_id"),
            credential_url=_text(r, "certificate_url", "credential_url", "url"),
        )
        for r in rows("certifications")
        if _text(r, "name", "title", "credential_id", "certificate_url", "credential_url")
    )
    languages = record.get("languages")
    spoken = []
    if isinstance(languages, list):
        for value in languages:
            row = {"language": value} if isinstance(value, str) else value
            if isinstance(row, dict) and (name := _text(row, "language", "name")):
                spoken.append(
                    LanguageItem(name=name, proficiency=_text(row, "proficiency", "level"))
                )
    scores = _distinct(
        TestScoreItem(
            title=_text(row, "title", "name", "test_name"),
            score=_text(row, "score", "value"),
            date=_score_date(row),
            description=_text(row, "description"),
        )
        for row in rows("test_scores")
        if _text(row, "title", "name", "test_name", "score", "value")
    )
    profile = Profile(
        test_scores=scores,
        name=_text(record, "full_name"),
        headline=_text(record, "headline"),
        job_title=_text(primary, "title", "job_title") or _text(record, "title", "job_title"),
        location=_text(record, "location"),
        country=_text(record, "country"),
        skills=_skills(record.get("skills")),
        inferred_skills=_skills(record.get("inferred_skills")),
        historical_skills=_skills(record.get("historical_skills")),
        experience=jobs,
        education=schools,
        projects=projects,
        certifications=certificates,
        languages=_distinct(spoken),
    )
    enrich_skills(profile)
    return profile


_RETRY_DELAYS = (2, 4, 8)
_TRANSIENT_HTTP = {408, 500, 502, 503, 504}


def _connection_detail(exc: OSError | HTTPException) -> str:
    # Never log response fragments, request headers or arbitrary exception text.
    if isinstance(exc, ssl.SSLCertVerificationError):
        problem = "TLS certificate verification failed"
    elif isinstance(exc, socket.gaierror):
        problem = "DNS lookup failed"
    elif isinstance(exc, TimeoutError):
        problem = "HTTPS request timed out"
    elif isinstance(exc, IncompleteRead):
        problem = "incomplete HTTPS response"
    else:
        problem = "HTTPS connection failed"
    code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    label = type(exc).__name__
    return f"{problem} ({label}, code {code})" if code is not None else f"{problem} ({label})"


def _set_freshness(meta: Meta) -> None:
    """Compare UTC calendar dates, treating unzoned provider timestamps as UTC."""
    meta.freshness_status = "Unknown"
    if not meta.provider_updated_at:
        return
    try:
        updated = datetime.fromisoformat(meta.provider_updated_at)
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=UTC)
        observed = updated.astimezone(UTC).date()
    except (ValueError, OverflowError):
        return
    age = (datetime.fromisoformat(meta.fetched_at).date() - observed).days
    if age < 0:
        return
    meta.data_age_days = age
    if age <= 30:
        meta.freshness_status = "Fresh"
    elif age <= 60:
        meta.freshness_status = "Moderately recent"
    else:
        meta.freshness_status = "Potentially outdated" if age <= 90 else "Stale"
        meta.parse_warnings.append(
            f"CoreSignal record last updated {age} days ago ({meta.freshness_status})."
        )


class CoreSignalFetcher:
    profile_suffix = "_CoreSignal_API"

    def __init__(
        self,
        timeout_seconds: float = 30,
        *,
        api_key: str | None = None,
    ) -> None:
        self._key = (
            api_key if api_key is not None else os.environ.get("CORESIGNAL_API_KEY", "")
        ).strip()
        if (
            not self._key
            or not self._key.isascii()
            or not self._key.isprintable()
            or " " in self._key
        ):
            raise ValueError(
                "Set a valid CORESIGNAL_API_KEY before starting CoreSignal extraction."
            )
        self._timeout = timeout_seconds
        self._context = None
        if sys.platform == "win32":
            import truststore

            self._context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._stopped = threading.Event()

    def _request(self, url: str) -> tuple[int, bytes]:
        conn = HTTPSConnection("api.coresignal.com", timeout=self._timeout, context=self._context)
        try:
            headers = {"apikey": self._key, "Accept": "application/json"}
            conn.request(
                "GET",
                "/cdapi/v2/employee_base/collect/" + quote(extract_slug(url), safe=""),
                headers=headers,
            )
            response = conn.getresponse()
            return response.status, response.read() if response.status == 200 else b""
        finally:
            conn.close()

    def fetch(self, url: str) -> FetchResult:
        if self._stopped.is_set():
            raise ProviderRunStopped
        slug = extract_slug(url)
        for attempt in range(1, len(_RETRY_DELAYS) + 2):
            try:
                status, body = self._request(url)
            except (OSError, HTTPException) as exc:
                problem = _connection_detail(exc)
                retryable = isinstance(exc, (OSError, IncompleteRead)) and not isinstance(
                    exc, (ssl.SSLCertVerificationError, PermissionError)
                )
                if not retryable or attempt > len(_RETRY_DELAYS):
                    suffix = "attempt" if attempt == 1 else "attempts"
                    detail = f"CoreSignal {problem} after {attempt} {suffix}."
                    get_logger().warning("%s", detail)
                    return FetchResult(
                        url=url,
                        status=Status.UNREACHABLE,
                        reason=Reason.TIMEOUT
                        if isinstance(exc, TimeoutError)
                        else Reason.NETWORK_ERROR,
                        detail=detail,
                    )
            else:
                if status not in _TRANSIENT_HTTP or attempt > len(_RETRY_DELAYS):
                    break
                problem = f"HTTP {status}"
            delay = _RETRY_DELAYS[attempt - 1]
            get_logger().warning(
                "CoreSignal %s. Retry %d of %d in %ds.", problem, attempt, len(_RETRY_DELAYS), delay
            )
            if self._stopped.wait(delay):
                raise ProviderRunStopped

        try:
            if status == 200:
                record = json.loads(body)
                if not isinstance(record, dict):
                    raise ValueError
                # Numeric handles can be interpreted as Coresignal record IDs.
                if _deletion_status(record):
                    reason, detail = (
                        Reason.NO_PROVIDER_MATCH,
                        "CoreSignal reports a deleted profile.",
                    )
                elif slug.isdecimal() and record.get("shorthand_name") != slug:
                    reason, detail = (
                        Reason.NO_PROVIDER_MATCH,
                        "Numeric profile handle did not match.",
                    )
                else:
                    meta = Meta(source_url=url, slug=slug, status=Status.OK)
                    profile = _profile(record, warnings=meta.parse_warnings)
                    if not profile.model_dump(exclude_none=True):
                        raise ValueError
                    meta.api_type = "coresignal_base"
                    meta.provider_updated_at = _text(
                        record, "updated_at", "last_updated_at", "last_updated"
                    )
                    meta.provider_collected_at = _text(record, "collected_at", "last_collected_at")
                    _set_freshness(meta)
                    document = ProfileDocument(meta=meta, profile=profile)
                    return FetchResult(url=url, status=Status.OK, document=document)
            else:
                reason, detail = {
                    401: (Reason.PROVIDER_ACCESS, "Check CORESIGNAL_API_KEY."),
                    403: (
                        Reason.PROVIDER_ACCESS,
                        "Check CoreSignal API access.",
                    ),
                    408: (Reason.TIMEOUT, "CoreSignal timed out. Retry this profile later."),
                    402: (Reason.CREDITS_EXHAUSTED, "CoreSignal credits exhausted."),
                    404: (Reason.NO_PROVIDER_MATCH, "No matching CoreSignal profile."),
                    422: (
                        Reason.PROVIDER_ERROR,
                        "CoreSignal rejected the profile URL or request parameters.",
                    ),
                    454: (
                        Reason.NO_PROVIDER_MATCH,
                        "CoreSignal reports a missing, removed or private profile.",
                    ),
                    429: (Reason.RATE_LIMITED, "CoreSignal rate limit reached."),
                }.get(status, (Reason.PROVIDER_ERROR, f"CoreSignal returned HTTP {status}."))
            if status in _TRANSIENT_HTTP:
                detail = f"CoreSignal HTTP {status} after {attempt} attempts."
                get_logger().warning("%s", detail)
        except (ValueError, TypeError):
            reason, detail = (
                Reason.PROVIDER_ERROR,
                "CoreSignal returned an invalid employee record.",
            )
        if reason in PROVIDER_STOP_REASONS:
            self._stopped.set()
        return FetchResult(url=url, status=Status.UNREACHABLE, reason=reason, detail=detail)

    def close(self) -> None:
        """Each request closes its own connection."""
