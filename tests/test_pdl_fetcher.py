"""Offline tests for PDL transport, field mapping, and run accounting."""

import json
import ssl
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from openpyxl import Workbook, load_workbook

from profile_extractor import cli
from profile_extractor.fetcher import pdl_fetcher
from profile_extractor.fetcher.pdl_fetcher import PDLFetcher
from profile_extractor.models import Reason


@pytest.fixture
def pdl(monkeypatch):
    """Serve scripted responses at the HTTPS boundary, recording outbound requests."""
    monkeypatch.setenv("PDL_API_KEY", "fixture-key")
    responses = []
    requests = []

    class Connection:
        def __init__(self, host, timeout, *, context):
            assert host == "api.peopledatalabs.com"
            assert timeout > 0
            if sys.platform == "win32":
                import truststore

                assert isinstance(context, truststore.SSLContext)
                assert context.verify_mode == ssl.CERT_REQUIRED
                assert context.check_hostname
            else:
                assert context is None

        def request(self, method, path, headers):
            assert method == "GET"
            assert headers["X-Api-Key"] == "fixture-key"
            assert "fixture-key" not in path
            parts = urlsplit(path)
            assert parts.path == "/v5/person/enrich"
            requests.append(parse_qs(parts.query)["profile"][0])

        def getresponse(self):
            status, headers, data = responses.pop(0)
            return SimpleNamespace(status=status, getheaders=headers.items, read=lambda: data)

        def close(self):
            pass

    monkeypatch.setattr(pdl_fetcher, "HTTPSConnection", Connection)
    return responses, requests


def run_sheet(tmp_path, monkeypatch, count):
    monkeypatch.setattr("builtins.input", lambda prompt: "1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "STATE_FILE", tmp_path / "state.json")
    book = Workbook()
    book.active.append(["LinkedIn URL"])
    for idx in range(count):
        book.active.append([f"https://www.linkedin.com/in/person-{idx}/"])
    book.save("input.xlsx")
    Path("config.toml").write_text("delay_seconds_min=0\ndelay_seconds_max=0\n")
    return cli.main(["run", "input.xlsx", "--no-open"])


def response(data):
    return (200, {}, json.dumps({"status": 200, "data": data}).encode())


def test_default_cli_mixed_outcomes(tmp_path, monkeypatch, pdl):
    responses, requests = pdl
    responses.extend(
        [
            response(
                {
                    "full_name": "Example Person",
                    "location_name": "Paris",
                    "location_locality": "Paris",
                    "location_region": "Île-de-France",
                    "location_country": "France",
                    "job_company_name": "Example",
                    "headline": "Engineer",
                    "summary": "Builds tools",
                    "skills": ["SQL"],
                    "experience": [
                        {
                            "title": {"name": "Engineer"},
                            "is_primary": True,
                            "start_date": "2021",
                            "summary": "Builds tools",
                        }
                    ],
                    "education": [
                        {
                            "school": {"name": "Example University"},
                            "degrees": ["BS"],
                            "majors": ["Physics"],
                        }
                    ],
                    "certifications": [{"name": "Safety", "organization": "Example"}],
                    "languages": [{"name": "French", "proficiency": "native"}],
                    "work_email": True,
                    "emails": False,
                    "mobile_phone": True,
                }
            ),
            (404, {}, b""),
        ]
    )
    assert run_sheet(tmp_path, monkeypatch, 2) == 0
    assert len(requests) == 2
    doc = json.loads(
        Path("output_via_PDL_API/profiles/person-0_PDL_API.json").read_text(encoding="utf-8")
    )
    assert doc["profile"]["name"] == "Example Person"
    assert "about" not in doc["profile"]
    assert doc["profile"]["experience"][0]["company"] == "Example"
    assert doc["profile"]["experience"][0]["dates"] == "2021 - Present"
    assert doc["profile"]["job_title"] == "Engineer"
    assert doc["profile"]["location"] == "Paris"
    assert doc["profile"]["city"] == "Paris"
    assert doc["profile"]["state"] == "Île-de-France"
    assert doc["profile"]["country"] == "France"
    assert doc["profile"]["education"][0]["degree"] == "BS"
    assert doc["profile"]["education"][0]["field_of_study"] == "Physics"
    assert doc["profile"]["certifications"][0]["issuer"] == "Example"
    assert doc["profile"]["languages"][0]["name"] == "French"
    assert "contact_info" not in doc["profile"]
    assert doc["meta"]["source_url"] == requests[0]
    assert doc["meta"]["missing_fields"] == []
    assert not Path("output_via_PDL_API/_raw_html").exists()
    summary = json.loads(Path("output_via_PDL_API/run_summary.json").read_text())
    assert summary["ok_count"] == 1
    assert summary["unreachable_by_reason"] == {"no_provider_match": 1}
    assert summary["genuinely_missing_count"] == 0
    report = load_workbook("output_via_PDL_API/unreachable_profiles.xlsx", read_only=True)
    try:
        assert "no_provider_match" in next(report.active.iter_rows(min_row=2, values_only=True))
    finally:
        report.close()


@pytest.mark.parametrize(
    ("code", "reason"),
    [(401, "provider_access"), (403, "provider_access"), (402, "credits_exhausted")],
)
def test_account_failure_after_success(tmp_path, monkeypatch, pdl, code, reason):
    responses, requests = pdl
    responses.extend([response({"full_name": "Example"}), (code, {}, b"")])
    assert run_sheet(tmp_path, monkeypatch, 3) == 1
    assert len(requests) == 2
    summary = json.loads(Path("output_via_PDL_API/run_summary.json").read_text())
    assert summary["ok_count"] == 1
    assert summary["not_processed_count"] == 1
    assert summary["unreachable_by_reason"] == {reason: 1}
    doc = json.loads(Path("output_via_PDL_API/profiles/person-0_PDL_API.json").read_text())
    assert "headline" in doc["meta"]["missing_fields"]


def test_rate_limit_retry_then_match(pdl):
    responses, requests = pdl
    responses.extend(
        [
            (429, {"Retry-After": "0"}, b""),
            response({"full_name": "Example", "work_email": "role@example.org"}),
        ]
    )
    result = PDLFetcher().fetch("https://www.linkedin.com/in/person-0/")
    assert len(requests) == 2
    assert result.document.profile.contact_info.email == "role@example.org"


def test_free_location_and_current_company_without_primary_flag(pdl):
    data = {
        "location_name": True,
        "location_region": False,
        "location_locality": True,
        "location_country": "India",
        "job_company_name": "Acme",
        "job_title": "Engineer",
        "experience": [
            {"company": {"name": "Past Co"}, "start_date": "2020"},
            {"company": {"name": "acme"}, "summary": "Builds tools"},
        ],
    }
    pdl[0].append(response(data))
    doc = PDLFetcher().fetch("https://www.linkedin.com/in/example/").document
    profile = doc.to_serializable_dict()["profile"]
    assert profile["location"] == profile["country"] == "India"
    assert {"city", "state", "headline"}.isdisjoint(profile)
    current, previous = profile["experience"]
    assert current["title"] == profile["job_title"] == "Engineer"
    assert current["description"] == "Builds tools"
    assert current["dates"] == "Present"
    assert previous["dates"] == "From 2020"


@pytest.mark.parametrize("include_current_history", [True, False])
def test_old_primary_cannot_override_reported_current_employer(pdl, include_current_history):
    history = [
        {
            "is_primary": True,
            "company": {"name": "Former Co"},
            "title": {"name": "Engineer"},
            "start_date": "2020",
            "summary": "Previous duties",
        }
    ]
    if include_current_history:
        history.append({"company": {"name": "Current Co"}, "location_names": ["Delhi"]})
    pdl[0].append(
        response(
            {
                "job_company_name": "Current Co",
                "job_title": "Engineer",
                "job_start_date": "2025",
                "job_summary": "Current duties",
                "experience": history,
            }
        )
    )
    doc = PDLFetcher().fetch("https://www.linkedin.com/in/example/").document
    current, former = doc.profile.experience
    assert (current.company, current.title, current.dates) == (
        "Current Co",
        "Engineer",
        "2025 - Present",
    )
    assert current.description == "Current duties"
    assert current.location == ("Delhi" if include_current_history else None)
    assert (former.company, former.dates, former.description) == (
        "Former Co",
        "From 2020",
        "Previous duties",
    )


def test_title_alone_does_not_identify_current_employer(pdl):
    pdl[0].append(
        response(
            {
                "job_title": "Engineer",
                "experience": [{"title": {"name": "Engineer"}, "company": {"name": "Former Co"}}],
            }
        )
    )
    doc = PDLFetcher().fetch("https://www.linkedin.com/in/example/").document
    current, former = doc.profile.experience
    assert current.company is None and current.dates == "Present"
    assert former.company == "Former Co" and former.dates is None


def test_add_current_company_preserves_prior_stint(pdl):
    pdl[0].append(
        response(
            {
                "job_company_name": "Acme",
                "job_title": "Analyst",
                "job_start_date": "2024",
                "experience": [
                    {"company": {"name": "Acme"}, "title": {"name": "Analyst"}, "end_date": "2019"}
                ],
                "location_locality": "Mumbai",
                "location_region": "Maharashtra",
                "location_country": "India",
            }
        )
    )
    doc = PDLFetcher().fetch("https://www.linkedin.com/in/example/").document
    current, past = doc.profile.experience
    assert current.company == "Acme" and current.dates == "2024 - Present"
    assert past.dates == "Until 2019"
    assert doc.profile.location == "Mumbai, Maharashtra, India"


@pytest.mark.parametrize(
    ("responses", "expected_count"),
    [
        ([(429, {"retry-after": "0"}, b"")] * 2, 2),
        ([(429, {"x-ratelimit-reset": "2099-01-01T00:00:00Z"}, b"")], 1),
    ],
)
def test_rate_limit_stops_batch(tmp_path, monkeypatch, pdl, responses, expected_count):
    queued, requests = pdl
    queued.extend(responses)
    assert run_sheet(tmp_path, monkeypatch, 2) == 1
    assert len(requests) == expected_count
    summary = json.loads(Path("output_via_PDL_API/run_summary.json").read_text())
    assert summary["unreachable_by_reason"] == {"rate_limited": 1}
    assert summary["not_processed_count"] == 1


@pytest.mark.parametrize("reply", [(500, {}, b""), (200, {}, b"broken"), response({})])
def test_bad_provider_response(pdl, reply):
    pdl[0].append(reply)
    assert (
        PDLFetcher().fetch("https://www.linkedin.com/in/person-0/").reason == Reason.PROVIDER_ERROR
    )


def test_no_key_fails_before_network(tmp_path, monkeypatch, pdl, capsys):
    monkeypatch.delenv("PDL_API_KEY")
    assert run_sheet(tmp_path, monkeypatch, 1) == 1
    assert "PDL_API_KEY" in capsys.readouterr().err
    assert not pdl[1]


def test_rate_limit_delay_and_worker_stop(pdl, monkeypatch):
    responses, requests = pdl
    responses.extend([(429, {"Retry-After": "4"}, b""), (402, {}, b"")])
    fetcher = PDLFetcher()
    clock = [100.0]

    def wait(seconds):
        assert seconds == 4
        clock[0] += seconds

    monkeypatch.setattr(pdl_fetcher.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(fetcher._stopped, "wait", wait)
    assert fetcher.fetch("https://www.linkedin.com/in/a/").reason == Reason.CREDITS_EXHAUSTED
    with pytest.raises(pdl_fetcher.ProviderRunStopped):
        fetcher.fetch("https://www.linkedin.com/in/b/")
    assert requests == ["https://www.linkedin.com/in/a/"] * 2


def test_timeout(pdl, monkeypatch):
    def timeout(*args):
        raise TimeoutError

    monkeypatch.setattr(PDLFetcher, "_request", timeout)
    assert PDLFetcher().fetch("https://www.linkedin.com/in/a/").reason == Reason.TIMEOUT


def test_certificate_failure_preserves_diagnostic(pdl, monkeypatch):
    def reject_certificate(*args):
        error = ssl.SSLCertVerificationError("certificate verification failed")
        error.verify_message = "certificate has expired"
        raise error

    monkeypatch.setattr(PDLFetcher, "_request", reject_certificate)
    result = PDLFetcher().fetch("https://www.linkedin.com/in/a/")
    assert result.reason == Reason.PROVIDER_ERROR
    assert result.detail == (
        "Could not verify the HTTPS certificate for api.peopledatalabs.com: certificate has expired"
    )


@pytest.mark.parametrize("custom", [[], ["--output", "custom"], ["custom"]])
def test_pdl_fixed_output(tmp_path, monkeypatch, pdl, custom):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: "1")
    Path("input.csv").write_text("LinkedIn URL\nhttps://www.linkedin.com/in/sample/\n")
    Path(".run_state.json").write_text('{"last_output":"remembered"}')
    Path("config.toml").write_text('output_dir = "configured"')
    pdl[0].append((200, {}, b'{"status":200,"data":{"full_name":"Sample"}}'))
    code = cli.main(["run", "input.csv", *custom, "--no-open"])
    assert not any(Path(name).exists() for name in ("custom", "remembered", "configured"))
    if custom:
        assert code == 1
        assert not pdl[1]
    else:
        assert code == 0
        assert Path("output_via_PDL_API/profiles/sample_PDL_API.json").is_file()
        assert Path("output_via_PDL_API/run_summary.json").is_file()


def test_pdl_detailed_history_and_metadata(pdl):
    responses, requests = pdl
    old = {"company": "A", "title": "Intern", "start_date": "2018", "end_date": "2019"}
    job = {"company": "A", "title": "Lead", "start_date": "2023", "is_primary": True}
    cert = {"name": "Safety", "organization": "B", "start_date": "2021", "end_date": "2024"}
    data = {
        "first_name": "Jane",
        "last_name": "Doe",
        "linkedin_url": "linkedin.com/in/JANE",
        "experience": [old, job, old, job, dict(old, title="Engineer", start_date="2019")],
        "skills": ["C", "c", " C++ ", "C#", False],
        "education": [
            {"school": "A", "start_date": "2014"},
            {
                "school": "B",
                "start_date": "2018",
                "minors": ["Math"],
                "summary": "Thesis",
                "gpa": 3.6,
            },
        ],
        "certifications": [cert, cert, dict(cert, start_date="2024", end_date="2027")],
        "languages": [
            {"name": "English", "proficiency": 5},
            {"name": "Hindi", "proficiency": True},
        ],
        "job_last_verified": "2010-01-01",
        "location_last_updated": "2011-02-03",
        "job_last_changed": "2009-01-01",
        "work_email": "a@example.org",
    }
    responses.append((200, {}, json.dumps({"status": 200, "data": data, "likelihood": 9}).encode()))
    doc = PDLFetcher().fetch("https://www.linkedin.com/in/jane/").document.to_serializable_dict()
    assert len(requests) == 1
    profile, meta = doc["profile"], doc["meta"]
    assert profile["name"] == "Jane Doe"
    assert profile["last_known_job_title"] == "Lead"
    assert "job_title" not in profile
    assert [r["title"] for r in profile["experience"]] == ["Lead", "Engineer", "Intern"]
    assert profile["skills"] == ["C", "C++", "C#"]
    assert profile["education"][0] == {
        "school": "B",
        "dates": "From 2018",
        "minors": ["Math"],
        "description": "Thesis",
        "grade": "3.6",
    }
    assert [c["issue_date"] for c in profile["certifications"]] == ["2024", "2021"]
    assert profile["languages"] == [{"name": "English", "proficiency": 5}, {"name": "Hindi"}]
    assert profile["contact_info"] == {"email": "a@example.org"}
    assert '"raw"' not in json.dumps(doc)
    assert meta["likelihood"] == 9
    assert meta["job_last_changed"] == "2009-01-01"
    assert len(meta["parse_warnings"]) == 2
    assert all("90" in warning for warning in meta["parse_warnings"])


def test_pdl_match_warnings():
    meta = pdl_fetcher._metadata(
        "https://www.linkedin.com/in/jane/", {"linkedin_url": "linkedin.com/in/other"}, 4
    )
    assert len(meta.parse_warnings) == 2
    assert meta.likelihood == 4


@pytest.mark.parametrize("days", [0, 90, 91])
def test_pdl_verification_age(pdl, days):
    today = datetime.now(UTC).date()
    stamp = (today - timedelta(days=days)).isoformat()
    pdl[0].append(
        response(
            {
                "job_title": "Engineer",
                "job_start_date": "2020",
                "job_last_verified": stamp,
                "location_last_updated": (today - timedelta(days=100)).isoformat(),
                "experience": [{"title": "Intern", "end_date": "2019"}],
            }
        )
    )
    doc = PDLFetcher().fetch("https://www.linkedin.com/in/a/").document.to_serializable_dict()
    meta, profile = doc["meta"], doc["profile"]
    assert meta["job_verification_age_days"] == days
    assert meta["location_update_age_days"] == 100
    assert len(meta["parse_warnings"]) == (2 if days > 90 else 1)
    current, past = profile["experience"]
    assert past["dates"] == "Until 2019"
    if days > 90:
        assert "job_title" not in profile
        assert profile["last_known_job_title"] == "Engineer"
        assert stamp in current["dates"] and "Present" not in current["dates"]
    else:
        assert profile["job_title"] == "Engineer"
        assert current["dates"] == "2020 - Present"


@pytest.mark.parametrize("stamp", [None, "invalid", "2999-01-01"])
def test_pdl_unknown_age(stamp):
    assert pdl_fetcher._age_days(stamp, datetime.now(UTC).date()) is None
