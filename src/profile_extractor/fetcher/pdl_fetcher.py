"""People Data Labs Person Enrichment client and response mapping."""

import json
import math
import os
import ssl
import sys
import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from typing import Any
from urllib.parse import urlencode

if sys.platform == "win32":
    import truststore

from profile_extractor.models import (
    CertificationItem,
    ContactInfo,
    EducationItem,
    ExperienceItem,
    FetchResult,
    LanguageItem,
    Meta,
    Profile,
    ProfileDocument,
    Reason,
    Status,
)
from profile_extractor.urls import extract_slug


def _text(value: object) -> str | None:
    # Free plans can return boolean availability flags in place of actual values.
    if isinstance(value, str):
        return value.strip() or None
    return None


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [s for item in value if (s := _text(item))]


def _records(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _name(value: object) -> str | None:
    return _text(value.get("name")) if isinstance(value, dict) else _text(value)


def _dates(item: dict[str, Any], *, current: bool = False) -> str | None:
    start, end = _text(item.get("start_date")), _text(item.get("end_date"))
    if current:
        return f"{start} - Present" if start else "Present"
    if start and end:
        return f"{start} - {end}"
    if end:
        return f"Until {end}"
    if start:
        return f"From {start}"
    return None


def _current_experience(
    rows: list[dict[str, Any]], company: str | None, title: str | None, start: str | None
) -> dict[str, Any] | None:
    """Use a primary role only when it agrees with the current-job fields."""
    primary = []
    matches = []
    for row in rows:
        if _text(row.get("end_date")):
            continue
        if row.get("is_primary") is False:
            continue
        row_company = _name(row.get("company"))
        row_title = _name(row.get("title"))
        if company and row_company and company.casefold() != row_company.casefold():
            continue
        if title and row_title and title.casefold() != row_title.casefold():
            continue
        row_start = _text(row.get("start_date"))
        if start and row_start and start != row_start:
            continue
        if row.get("is_primary") is True:
            primary.append(row)
        elif company and row_company:
            matches.append(row)
    if primary:
        return primary[0] if len(primary) == 1 else None
    return matches[0] if len(matches) == 1 else None


def _experience(data: dict[str, Any]) -> tuple[list[ExperienceItem], str | None]:
    rows = _records(data.get("experience"))
    company = _text(data.get("job_company_name"))
    title = _text(data.get("job_title"))
    start = _text(data.get("job_start_date"))
    current = _current_experience(rows, company, title, start)
    if current is not None or company or title:
        rows = [row for row in rows if row is not current]
        current = dict(current or {})
        current["company"] = company or _name(current.get("company"))
        title = title or _name(current.get("title"))
        current["title"] = title
        current["start_date"] = start or _text(current.get("start_date"))
        current["summary"] = _text(current.get("summary")) or _text(data.get("job_summary"))
        rows.insert(0, current)

    experience = []
    for row in rows:
        role = ExperienceItem(
            title=_name(row.get("title")),
            company=_name(row.get("company")),
            dates=_dates(row, current=row is current),
            location=", ".join(_strings(row.get("location_names"))) or None,
            description=_text(row.get("summary")),
        )
        if role.model_dump(exclude_defaults=True):
            experience.append(role)
    return experience, title


def _profile(data: dict[str, Any]) -> Profile:
    experience, job_title = _experience(data)
    city = _text(data.get("location_locality"))
    state = _text(data.get("location_region"))
    country = _text(data.get("location_country"))
    location = _text(data.get("location_name")) or ", ".join(
        part for part in (city, state, country) if part
    )

    education = []
    for row in _records(data.get("education")):
        qualifications = _strings(row.get("degrees")) + _strings(row.get("majors"))
        grade = row.get("gpa")
        entry = EducationItem(
            school=_name(row.get("school")),
            degree=", ".join(qualifications) or None,
            dates=_dates(row),
            grade=str(grade) if type(grade) in (float, int) else _text(grade),
        )
        if entry.model_dump(exclude_defaults=True):
            education.append(entry)

    certifications = [
        CertificationItem(
            name=name,
            issuer=_name(row.get("organization")),
            issue_date=_text(row.get("start_date")),
            expiration_date=_text(row.get("end_date")),
        )
        for row in _records(data.get("certifications"))
        if (name := _text(row.get("name")))
    ]
    languages = [
        LanguageItem(name=name, proficiency=_text(row.get("proficiency")))
        for row in _records(data.get("languages"))
        if (name := _text(row.get("name")))
    ]
    email = _text(data.get("work_email")) or _text(data.get("recommended_personal_email"))
    if not email:
        email = next(
            (v for r in _records(data.get("emails")) if (v := _text(r.get("address")))), None
        )
    phone = _text(data.get("mobile_phone")) or next(iter(_strings(data.get("phone_numbers"))), None)
    contact = ContactInfo(email=email, phone=phone) if email or phone else None
    return Profile(
        name=_text(data.get("full_name")),
        headline=_text(data.get("headline")),
        job_title=job_title,
        location=location or None,
        city=city,
        state=state,
        country=country,
        about=_text(data.get("summary")),
        experience=experience or None,
        education=education or None,
        skills=_strings(data.get("skills")) or None,
        certifications=certifications or None,
        languages=languages or None,
        contact_info=contact,
    )


def _retry_delay(headers: dict[str, str]) -> float:
    now = datetime.now(UTC)
    retry = headers.get("retry-after", "")
    if retry.isdecimal():
        return int(retry)
    if retry:
        try:
            return max(0, (parsedate_to_datetime(retry) - now).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    try:
        reset = datetime.fromisoformat(headers.get("x-ratelimit-reset", ""))
        return max(0, math.ceil((reset - now).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return 2


PDL_OUTPUT_DIR = "output_via_PDL_API"


class ProviderRunStopped(Exception):
    """Another worker stopped this run before this request could be made."""


class PDLFetcher:
    """Look up a canonical profile URL. Workers share account limits and cooldowns."""

    profile_suffix = "_PDL_API"

    def __init__(self, timeout_seconds: float = 30.0, *, api_key: str | None = None) -> None:
        self._key = (api_key if api_key is not None else os.environ.get("PDL_API_KEY", "")).strip()
        if not self._key:
            raise ValueError("Set PDL_API_KEY before starting People Data Labs extraction.")
        if not self._key.isascii() or not self._key.isprintable() or " " in self._key:
            raise ValueError("PDL_API_KEY contains invalid characters. Check the configured key.")
        self._timeout = timeout_seconds
        self._tls_context = (
            truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT) if sys.platform == "win32" else None
        )
        self._lock = threading.Lock()
        self._resume_at = 0.0
        self._stopped = threading.Event()

    def _request(self, url: str) -> tuple[int, dict[str, str], bytes]:
        connection = HTTPSConnection(
            "api.peopledatalabs.com", timeout=self._timeout, context=self._tls_context
        )
        try:
            connection.request(
                "GET",
                "/v5/person/enrich?" + urlencode({"profile": url}),
                headers={"X-Api-Key": self._key, "Accept": "application/json"},
            )
            response = connection.getresponse()
            headers = {k.lower(): v for k, v in response.getheaders()}
            return response.status, headers, response.read() if response.status == 200 else b""
        finally:
            connection.close()

    def fetch(self, url: str) -> FetchResult:
        def failed(reason: Reason, detail: str) -> FetchResult:
            return FetchResult(url=url, status=Status.UNREACHABLE, reason=reason, detail=detail)

        retried = False
        while True:
            while True:
                with self._lock:
                    if self._stopped.is_set():
                        raise ProviderRunStopped
                    delay = self._resume_at - time.monotonic()
                if delay <= 0:
                    break
                self._stopped.wait(delay)
            try:
                status, headers, body = self._request(url)
            except TimeoutError:
                return failed(Reason.TIMEOUT, "People Data Labs request timed out.")
            except ssl.SSLCertVerificationError as exc:
                detail = getattr(exc, "verify_message", None) or str(exc)
                return failed(
                    Reason.PROVIDER_ERROR,
                    f"Could not verify the HTTPS certificate for api.peopledatalabs.com: {detail}",
                )
            except (OSError, HTTPException):
                return failed(
                    Reason.PROVIDER_ERROR, "Could not complete the People Data Labs request."
                )

            if status == 200:
                try:
                    envelope = json.loads(body)
                except (ValueError, UnicodeError):
                    return failed(Reason.PROVIDER_ERROR, "PDL returned invalid JSON.")
                data = envelope.get("data") if isinstance(envelope, dict) else None
                if not isinstance(data, dict) or envelope.get("status") != 200:
                    return failed(
                        Reason.PROVIDER_ERROR, "PDL returned an invalid enrichment record."
                    )
                profile = _profile(data)
                if not profile.model_dump(exclude_none=True):
                    return failed(Reason.PROVIDER_ERROR, "PDL returned no usable profile fields.")
                document = ProfileDocument(
                    meta=Meta(source_url=url, slug=extract_slug(url), status=Status.OK),
                    profile=profile,
                )
                return FetchResult(url=url, status=Status.OK, document=document)
            if status == 404:
                return failed(Reason.NO_PROVIDER_MATCH, "No matching record in People Data Labs.")
            if status == 429:
                delay = _retry_delay(headers)
                if not retried and delay <= 60:
                    retried = True
                    with self._lock:
                        self._resume_at = max(self._resume_at, time.monotonic() + delay)
                    continue
                reason, detail = Reason.RATE_LIMITED, "PDL rate limit reached. Try again later."
            elif status in (401, 403):
                reason, detail = (
                    Reason.PROVIDER_ACCESS,
                    "Check PDL_API_KEY and Person Enrichment access.",
                )
            elif status == 402:
                reason, detail = Reason.CREDITS_EXHAUSTED, "PDL enrichment credits are exhausted."
            else:
                return failed(Reason.PROVIDER_ERROR, f"People Data Labs returned HTTP {status}.")
            self._stopped.set()
            return failed(reason, detail)

    def close(self) -> None:
        """Each request closes its own connection."""
