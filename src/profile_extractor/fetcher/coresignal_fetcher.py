"""Coresignal Base Employee lookups by LinkedIn profile shorthand."""

import json
import os
import ssl
import sys
import threading
from http.client import HTTPException, HTTPSConnection
from urllib.parse import quote

from profile_extractor.fetcher.pdl_fetcher import ProviderRunStopped
from profile_extractor.models import (
    PROVIDER_STOP_REASONS,
    EducationItem,
    ExperienceItem,
    FetchResult,
    Meta,
    Profile,
    ProfileDocument,
    Reason,
    Status,
)
from profile_extractor.urls import extract_slug

OUTPUT_DIR = "Output_Via_CoreSignal_API"


def _profile(record: dict) -> Profile:
    def rows(key: str) -> list[dict]:
        values = record.get(key)
        return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []

    def dates(row: dict) -> str | None:
        return " - ".join(str(row[k]) for k in ("date_from", "date_to") if row.get(k)) or None

    def distinct_rows(section: str, field: str, *, match_dates: bool) -> list[dict]:
        seen = set()
        result = []
        for row in rows(section):
            name, start, end = (
                str(row.get(k) or "").strip().casefold() for k in (field, "date_from", "date_to")
            )
            if name and (not match_dates or start or end):
                key = (name, start, end) if match_dates else (name,)
                if key in seen:
                    continue
                seen.add(key)
            result.append(row)
        return result

    experience = distinct_rows("experience", "company_name", match_dates=True)
    jobs = [
        ExperienceItem(title=r.get("title"), company=r.get("company_name"),
                       description=r.get("description"), location=r.get("location"), dates=dates(r))
        for r in experience if r.get("title") or r.get("company_name")
    ]
    schools = [
        EducationItem(school=r.get("institution_name"), degree=r.get("program"), dates=dates(r))
        for r in distinct_rows("education", "program", match_dates=False) if r.get("institution_name") or r.get("program")
    ]
    skills = record.get("skills") or []
    names = [v.get("skill") if isinstance(v, dict) else v for v in skills] if isinstance(skills, list) else []
    return Profile(
        name=record.get("full_name"), headline=record.get("headline"),
        job_title=record.get("title") or next(
            (r["title"] for r in experience if r.get("title") and r.get("date_to") == "Present"), None
        ),
        location=record.get("location"), country=record.get("country"), about=record.get("summary"),
        skills=[v for v in names if isinstance(v, str) and v.strip()] or None,
        experience=jobs or None, education=schools or None,
    )


class CoreSignalFetcher:
    profile_suffix = "_CoreSignal_API"

    def __init__(self, timeout_seconds: float = 30, *, api_key: str | None = None) -> None:
        self._key = (api_key if api_key is not None else os.environ.get("CORESIGNAL_API_KEY", "")).strip()
        if not self._key or not self._key.isascii() or not self._key.isprintable() or " " in self._key:
            raise ValueError("Set a valid CORESIGNAL_API_KEY before starting CoreSignal extraction.")
        self._timeout = timeout_seconds
        self._context = None
        if sys.platform == "win32":
            import truststore
            self._context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._stopped = threading.Event()

    def _request(self, slug: str) -> tuple[int, bytes]:
        conn = HTTPSConnection("api.coresignal.com", timeout=self._timeout, context=self._context)
        try:
            conn.request("GET", "/cdapi/v2/employee_base/collect/" + quote(slug, safe=""),
                         headers={"apikey": self._key, "Accept": "application/json"})
            response = conn.getresponse()
            return response.status, response.read() if response.status == 200 else b""
        finally:
            conn.close()

    def fetch(self, url: str) -> FetchResult:
        if self._stopped.is_set():
            raise ProviderRunStopped
        slug = extract_slug(url)
        try:
            status, body = self._request(slug)
            if status == 200:
                record = json.loads(body)
                if not isinstance(record, dict):
                    raise ValueError
                # Numeric handles can be interpreted as Coresignal record IDs.
                if slug.isdecimal() and record.get("shorthand_name") != slug:
                    reason, detail = Reason.NO_PROVIDER_MATCH, "Numeric profile handle did not match."
                else:
                    profile = _profile(record)
                    if not profile.model_dump(exclude_none=True):
                        raise ValueError
                    document = ProfileDocument(meta=Meta(source_url=url, slug=slug, status=Status.OK), profile=profile)
                    return FetchResult(url=url, status=Status.OK, document=document)
            else:
                reason, detail = {
                    401: (Reason.PROVIDER_ACCESS, "Check CORESIGNAL_API_KEY."),
                    403: (Reason.PROVIDER_ACCESS, "Check Base Employee API access."),
                    402: (Reason.CREDITS_EXHAUSTED, "CoreSignal credits exhausted."),
                    404: (Reason.NO_PROVIDER_MATCH, "No matching CoreSignal profile."),
                    429: (Reason.RATE_LIMITED, "CoreSignal rate limit reached."),
                }.get(status, (Reason.PROVIDER_ERROR, f"CoreSignal returned HTTP {status}."))
        except TimeoutError:
            reason, detail = Reason.TIMEOUT, "CoreSignal request timed out."
        except (OSError, HTTPException):
            reason, detail = Reason.PROVIDER_ERROR, "Could not complete the CoreSignal HTTPS request."
        except (ValueError, TypeError):
            reason, detail = Reason.PROVIDER_ERROR, "CoreSignal returned an invalid employee record."
        if reason in PROVIDER_STOP_REASONS:
            self._stopped.set()
        return FetchResult(url=url, status=Status.UNREACHABLE, reason=reason, detail=detail)

    def close(self) -> None:
        """Each request closes its own connection."""
