"""Offline CoreSignal transport and output isolation tests."""

import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest

from profile_extractor import cli
from profile_extractor.fetcher import coresignal_fetcher as core
from profile_extractor.fetcher.pdl_fetcher import PDLFetcher
from profile_extractor.models import Reason


def test_collect_request(monkeypatch):
    monkeypatch.setenv("CORESIGNAL_API_KEY", "sample-key")
    conn = MagicMock()
    monkeypatch.setattr(core, "HTTPSConnection", conn)
    response = conn.return_value.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"full_name":"Sample","experience":[{"title":"Analyst","company_name":"Example","date_to":"Present"}]}'
    result = core.CoreSignalFetcher().fetch("https://www.linkedin.com/in/sam%20example/")
    conn.return_value.request.assert_called_once_with(
        "GET",
        "/cdapi/v2/employee_base/collect/sam%20example",
        headers={"apikey": "sample-key", "Accept": "application/json"},
    )
    conn.return_value.close.assert_called_once()
    assert result.document.profile.name == "Sample"
    assert result.document.profile.job_title == "Analyst"
    assert result.document.profile.experience[0].company == "Example"


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, Reason.PROVIDER_ACCESS),
        (403, Reason.PROVIDER_ACCESS),
        (402, Reason.CREDITS_EXHAUSTED),
        (404, Reason.NO_PROVIDER_MATCH),
        (429, Reason.RATE_LIMITED),
        (500, Reason.PROVIDER_ERROR),
        (200, Reason.PROVIDER_ERROR),
    ],
)
def test_provider_errors(monkeypatch, status, reason):
    monkeypatch.setenv("CORESIGNAL_API_KEY", "test")
    client = core.CoreSignalFetcher()
    wait = MagicMock(return_value=False)
    monkeypatch.setattr(client._stopped, "wait", wait)
    monkeypatch.setattr(client, "_request", lambda slug: (status, b"{}"))
    assert client.fetch("https://www.linkedin.com/in/example/").reason == reason
    assert wait.call_count == (3 if status == 500 else 0)


def test_switching_providers_preserves_outputs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pdl_dir = tmp_path / "output_via_PDL_API"
    core_dir = tmp_path / core.OUTPUT_DIR
    monkeypatch.setattr(
        PDLFetcher,
        "_request",
        lambda self, url: (200, {}, b'{"status":200,"data":{"full_name":"PDL sample"}}'),
    )
    monkeypatch.setattr(
        core.CoreSignalFetcher,
        "_request",
        lambda self, slug: (200, b'{"full_name":"CoreSignal sample"}'),
    )

    answers = iter(["", "invalid", "1", "2", "PDL"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    def run(slug, *args):
        Path("input.csv").write_text(f"LinkedIn URL\nhttps://www.linkedin.com/in/{slug}/\n")
        assert cli.main(["run", "--input", "input.csv", "--no-open", *args]) == 0

    def snapshot(folder):
        return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    monkeypatch.setenv("PDL_API_KEY", "pdl-test")
    monkeypatch.delenv("CORESIGNAL_API_KEY", raising=False)
    run("first", "--output", str(pdl_dir))
    original = snapshot(pdl_dir)
    pdl_meta = json.loads(original[Path("profiles/first_PDL_API.json")])["meta"]
    assert {"data_age_days", "freshness_status"}.isdisjoint(pdl_meta)
    assert Path("run_summary.json") in original

    monkeypatch.delenv("PDL_API_KEY")
    monkeypatch.setenv("CORESIGNAL_API_KEY", "core-test")
    run("second")
    assert snapshot(pdl_dir) == original
    assert "last_output" not in json.loads(Path(".run_state.json").read_text())
    second = snapshot(core_dir)
    base = json.loads(second[Path("profiles/second_CoreSignal_API.json")])
    assert base["meta"]["freshness_status"] == "Unknown"
    assert "data_age_days" not in base["meta"]
    assert "about" not in base["meta"]["missing_fields"]
    assert Path("profiles/second_CoreSignal_API.json") in second
    assert Path("run_summary.json") in second

    monkeypatch.setenv("PDL_API_KEY", "pdl-test")
    run("third", "--provider", "pdl")
    assert (pdl_dir / "profiles/third_PDL_API.json").is_file()
    assert snapshot(core_dir) == second


def test_same_dates_preserve_distinct_titles_and_schools():
    job = {"company_name": "Example", "date_from": "2020", "date_to": "2022"}
    degree = {"program": "BSc", "date_from": "2015", "date_to": "2019"}
    result = core._profile(
        {
            "experience": [{**job, "title": title} for title in ("First", "Second", "Third")]
            + [{**job, "date_to": "2023", "title": "Later"}],
            "education": [
                {**degree, "institution_name": school} for school in ("First", "Second", "Third")
            ]
            + [{**degree, "date_from": "2016", "institution_name": "Later"}],
        }
    )
    assert [item.title for item in result.experience] == ["First", "Second", "Third", "Later"]
    assert [item.school for item in result.education] == ["First", "Second", "Third", "Later"]


def test_complete_mapping_and_precise_deduplication(monkeypatch):
    job = {
        "title": "Team lead",
        "company_name": "Company",
        "is_current": 1,
        "description": "Leads projects",
        "location": "Remote",
        "duration": "1 year",
        "date_from": "2025",
        "skills": ["C++", "SQL"],
        "order_in_profile": 1,
    }
    school = {
        "institution": "College",
        "program": "BSc",
        "field_of_study": "Math",
        "activities_and_societies": "Chess",
        "grade": "A",
        "description": "Honors",
        "date_from": "2016",
        "date_to": "2019",
    }
    cert = {
        "name": "ABC",
        "issuer": "Institute",
        "date_from": "2020",
        "date_to": "2027",
        "certificate_url": "https://example.org/cert",
        "credential_id": 123,
    }
    project = {
        "name": "Demo",
        "description": "Sample",
        "date_from": "2024",
        "date_to": "2025",
        "project_url": "https://example.org",
        "skills": ["C++"],
    }
    record = {
        "title": "Former role",
        "updated_at": "2026-01-02",
        "collected_at": "2026-01-01",
        "skills": [" SQL ", {"skill": "sql"}, {"name": "C++"}, {"skill_name": "R"}, None],
        "historical_skills": ["C"],
        "inferred_skills": ["Python", "python"],
        "languages": ["English", {"language": "French", "proficiency": "Native"}],
        "experience": [{"title": "Other", "is_current": True, "order_in_profile": 2}, job, job],
        "education": [school, school, {**school, "field_of_study": "Biology"}],
        "projects": [project, project],
        "certifications": [cert, cert],
    }
    client = core.CoreSignalFetcher(api_key="test")
    monkeypatch.setattr(client, "_request", lambda url: (200, json.dumps(record).encode()))
    result = client.fetch("https://www.linkedin.com/in/sample/")
    data = result.document.to_serializable_dict()
    assert data["meta"]["provider_updated_at"] == "2026-01-02"
    assert data["meta"]["provider_collected_at"] == "2026-01-01"
    profile = data["profile"]
    assert profile["skills"] == ["SQL", "C++", "R"]
    assert profile["historical_skills"] == ["C"]
    assert profile["inferred_skills"] == ["Python"]
    assert profile["languages"][1]["proficiency"] == "Native"
    assert profile["job_title"] == "Team lead"
    assert len(profile["experience"]) == 2
    role = profile["experience"][0]
    assert role["title"] == "Team lead"
    assert role["description"] == "Leads projects"
    assert role["skills_preview"] == "C++, SQL"
    assert role["duration"] == "1 year"
    assert [s["field_of_study"] for s in profile["education"]] == ["Math", "Biology"]
    assert profile["education"][0]["school"] == "College"
    assert profile["education"][0]["activities"] == "Chess"
    assert len(profile["projects"]) == len(profile["certifications"]) == 1
    assert profile["projects"][0]["dates"] == "2024 - 2025"
    assert profile["projects"][0]["skills"] == ["C++"]
    assert profile["certifications"][0]["credential_id"] == "123"
    assert profile["certifications"][0]["expiration_date"] == "2027"


def test_base_does_not_prompt_for_raw_storage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.credentials, "SUPPORTED", False)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "key-for-test")
    answers = iter(["2"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    raw = b'{ "full_name":"Sample", "unmapped": [1, 2] }\r\n'
    request = MagicMock(return_value=(200, raw))
    monkeypatch.setattr(core.CoreSignalFetcher, "_request", request)
    Path("input.csv").write_text("LinkedIn URL\nhttps://www.linkedin.com/in/sample/\n")
    assert cli.main(["run", "--input", "input.csv", "--no-open"]) == 0
    request.assert_called_once()
    output = Path(core.OUTPUT_DIR)
    doc = json.loads((output / "profiles/sample_CoreSignal_API.json").read_text())
    assert "unmapped" not in doc["profile"]
    assert "raw_data" not in doc
    assert not (output / "raw_api_responses").exists()


def test_base_does_not_create_raw_sidecar_for_unmapped_json(monkeypatch):
    client = core.CoreSignalFetcher(api_key="key")
    raw = b'{"new_field":"unmapped"}'
    monkeypatch.setattr(client, "_request", lambda url: (200, raw))
    result = client.fetch("https://www.linkedin.com/in/sample/")
    assert result.document is None
    assert "raw_response" not in result.model_dump()
    assert "unmapped" not in repr(result)


def test_base_filters_deleted_entries_before_ordering_and_mapping(monkeypatch):
    old = {"title": "Old", "deleted": "1", "is_current": 1, "order_in_profile": 1}
    previous = {"title": "Previous", "deleted": 0, "is_current": 0, "order_in_profile": "10"}
    current = {"title": "Current", "deleted": False, "is_current": 1, "order_in_profile": 2}
    record = {
        "title": "Old",
        "experience": [old, previous, current, previous],
        "education": [
            {"institution": "Removed", "deleted_at": "2025-06-01"},
            {"institution": "Active", "deleted": "0", "deleted_at": "2024-01-01"},
        ],
        "projects": [
            {"name": "Removed", "deleted": True},
            {"name": "Keep", "skills": [{"name": "Removed", "deleted": 1}, "SQL"]},
        ],
        "certifications": [{"name": "Removed", "deleted": "true"}],
        "languages": [{"language": "Removed", "deleted": 1}, {"language": "English", "deleted": 0}],
        "skills": [{"skill": "Removed", "deleted": 1}, {"skill": "Python", "deleted": 0}],
        "inferred_skills": ["Analytics"],
        "historical_skills": ["SQL"],
    }
    body = json.dumps(record).encode()
    client = core.CoreSignalFetcher(api_key="test")
    monkeypatch.setattr(client, "_request", lambda url: (200, body))
    result = client.fetch("https://www.linkedin.com/in/sample/")
    assert "raw_data" not in result.document.to_serializable_dict()
    doc = result.document.to_serializable_dict()
    assert any("projects:" in warning for warning in doc["meta"]["parse_warnings"])
    profile = doc["profile"]
    assert "Removed" not in json.dumps(profile)
    assert profile["job_title"] == "Current"
    assert [r["title"] for r in profile["experience"]] == ["Current", "Previous"]
    assert profile["education"][0]["school"] == "Active"
    assert profile["projects"][0]["skills"] == ["SQL"]
    assert "certifications" not in profile
    assert profile["languages"][0]["name"] == "English"
    assert "skill_evidence" not in profile
    assert "skills_description" in profile and "inferred_skills_description" in profile
    assert profile["listed_skills"] == ["Python"]
    assert profile["skills"] == ["Python", "SQL"]


def test_base_does_not_reuse_deleted_job_title():
    record = {"title": "Old", "experience": [{"title": "Old", "deleted": 1, "is_current": 1}]}
    assert core._profile(record).job_title is None


def test_base_rejects_deleted_profile(monkeypatch):
    client = core.CoreSignalFetcher(api_key="test")
    monkeypatch.setattr(client, "_request", lambda url: (200, b'{"deleted":1,"full_name":"Gone"}'))
    result = client.fetch("https://www.linkedin.com/in/sample/")
    assert result.reason == Reason.NO_PROVIDER_MATCH
    assert result.document is None


def test_base_omits_about_and_keeps_listed_skills_and_language_order():
    about = "\n  First paragraph \u2014 text.\r\n\r\nSecond paragraph.\n"
    warnings = []
    profile = core._profile(
        {
            "summary": "First...",
            "about": about,
            "skills": [
                {"skill": "SQL", "deleted": 0, "order_in_profile": 2},
                {"skill": "Gone", "deleted": 1},
            ],
            "explicit_skills": [{"name": "C++", "order_in_profile": 1, "deleted": 0}, "sql"],
            "inferred_skills": ["Guessed"],
            "projects": [{"name": "Example", "skills": ["Separate"]}],
            "languages": [
                {"language_name": "French", "proficiency_level": "Native", "order_in_profile": 2},
                {"language": "Deleted", "deleted": 1},
                {"language": "English", "proficiency": "Professional", "order_in_profile": 1},
            ],
        },
        warnings=warnings,
    )
    assert profile.about is None
    assert profile.listed_skills == ["C++", "SQL"]
    assert profile.skills == ["C++", "SQL", "Separate"]
    assert profile.projects[0].skills == ["Separate"]
    assert [(v.name, v.proficiency) for v in profile.languages] == [
        ("English", "Professional"),
        ("French", "Native"),
    ]
    assert not any(w.startswith(("about:", "skills: CoreSignal")) for w in warnings)


@pytest.mark.parametrize("ending", ["...", "\u2026"])
def test_base_flags_provider_gaps(ending):
    warnings = []
    summary = "Intro" + ending + "\n"
    profile = core._profile({"summary": summary, "inferred_skills": ["SQL"]}, warnings=warnings)
    assert profile.about is None
    assert profile.skills is None and profile.inferred_skills == ["SQL"]
    assert not any("truncated" in w for w in warnings)
    assert any("no explicitly listed" in w for w in warnings)


def test_base_scores_preserve_values_order_and_filter_deletions():
    score = {
        "title": "Exam",
        "score": 0,
        "date_year": 2023,
        "date_month": 3,
        "date_day": 1,
        "order_in_profile": 2,
        "deleted": 0,
    }
    record = {
        "full_name": "Example",
        "test_scores": [
            score,
            score,
            {**score, "deleted": 1, "score": 8},
            {
                "title": "Exam",
                "score": "A+",
                "date": "Feb 2024",
                "description": "Details",
                "order_in_profile": 1,
                "deleted": 0,
            },
        ],
    }
    profile = core._profile(record)
    assert [s.model_dump(exclude_none=True) for s in profile.test_scores] == [
        {"title": "Exam", "score": "A+", "date": "Feb 2024", "description": "Details"},
        {"title": "Exam", "score": "0", "date": "2023-03-01"},
    ]


def test_about_omitted_only_in_processed_base_output(monkeypatch):
    raw = b'{"full_name":"Sample","summary":"About text..."}'
    client = core.CoreSignalFetcher(api_key="test")
    monkeypatch.setattr(client, "_request", lambda url: (200, raw))
    result = client.fetch("https://www.linkedin.com/in/sample/")
    data = result.document.to_serializable_dict()
    assert "about" not in data["profile"]
    assert not any(w.startswith("about:") for w in data["meta"].get("parse_warnings", []))


def test_base_skill_sources_are_independent_and_uncapped():
    skills = [f"Skill {i}" for i in range(300)]
    profile = core._profile(
        {
            "inferred_skills": [*skills, " skill  1 ", "", None],
            "historical_skills": [" Skill 1 ", "SKILL 1", "  ", "SQL"],
        }
    )
    assert profile.inferred_skills == skills
    assert profile.historical_skills == ["Skill 1", "SQL"]
    assert profile.skills is None


def test_base_clean_fields_without_changing_source(monkeypatch):
    source = {
        "full_name": "Sample",
        "summary": "Full text",
        "experience": [
            {"title": "Analyst", "company_url": "https://example.org", "raw": "a"},
            {"title": "Old", "deleted": 1},
        ],
        "education": [{"institution": "College", "institution_url": "https://example.edu"}],
        "certifications": [{"title": "Cert", "certificate_url": "https://example.org/cert"}],
        "projects": [{"name": "Demo", "project_url": "https://example.org/demo"}],
        "languages": ["French"],
        "extra": {"raw": None, "institute_url": "test"},
    }
    client = core.CoreSignalFetcher(api_key="test")
    monkeypatch.setattr(client, "_request", lambda url: (200, json.dumps(source).encode()))
    result = client.fetch("https://www.linkedin.com/in/sample/")
    doc = result.document.to_serializable_dict()
    profile = doc["profile"]
    for section in ("experience", "education", "certifications", "projects", "languages"):
        assert "raw" not in profile[section][0]
    assert "company_url" not in profile["experience"][0]
    assert "institution_url" not in profile["education"][0]
    assert profile["projects"][0]["url"] == "https://example.org/demo"
    assert profile["certifications"][0]["credential_url"] == "https://example.org/cert"
    assert len(profile["experience"]) == 1
    assert "raw_data" not in result.model_dump()["document"]
    assert "raw_data" not in doc


def test_skill_descriptions_and_recency():
    profile = core._profile(
        {
            "headline": "Analytics with Tableau",
            "education": [{"institution": "School", "description": "Tableau and Kotlin"}],
            "experience": [
                {"description": "Amazon Web Services, AWS and C++", "date_to": "June 2019"},
                {"title": "Developer", "description": "Python and PYTHON", "is_current": 1},
                {"deleted": 1, "description": "Rust"},
            ],
            "projects": [{"title": "PowerBI", "date_to": "2025-05"}],
            "certifications": [{"name": "Docker", "date_from": "2022"}],
            "historical_skills": ["Golang"],
            "inferred_skills": ["across", "Developer", "AWS", "amazon web services", "SQL"],
        }
    )
    assert profile.skills[:2] == ["Python", "Power BI"]
    assert set(profile.skills) == {"Python", "Power BI", "Docker", "AWS", "C++", "Tableau"}
    assert profile.inferred_skills == ["AWS", "SQL"]
    assert profile.historical_skills == ["Golang"]
    result = profile.model_dump(exclude_none=True)
    assert "skill_evidence" not in result
    assert result["skills_description"].startswith("Skills identified")
    assert "inferred by CoreSignal" in result["inferred_skills_description"]


def test_skills_preserve_boundaries_and_provider_provenance():
    profile = core._profile(
        {
            "experience": [{"description": "JavaScript, C#, C++, PostgreSQL and .NET Framework"}],
            "inferred_skills": ["C", "Java", "SQL"],
        }
    )
    assert profile.skills == ["JavaScript", "C#", "C++", "PostgreSQL", ".NET Framework"]
    assert profile.listed_skills is None
    assert profile.inferred_skills == ["C", "Java", "SQL"]


def test_skill_descriptions_only_accompany_populated_lists():
    inferred = core._profile({"inferred_skills": ["Python"]}).model_dump(exclude_none=True)
    assert "skills_description" not in inferred
    assert "inferred_skills_description" in inferred
    listed = core._profile({"skills": ["Python"]}).model_dump(exclude_none=True)
    assert "skills_description" in listed
    assert "inferred_skills_description" not in listed


def test_retry_temporary_errors_then_succeed(monkeypatch):
    client = core.CoreSignalFetcher(api_key="test")
    request = MagicMock(
        side_effect=[
            ConnectionResetError(),
            TimeoutError(),
            (503, b""),
            (200, b'{"full_name":"Sample"}'),
        ]
    )
    wait = MagicMock(return_value=False)
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(client._stopped, "wait", wait)
    result = client.fetch("https://www.linkedin.com/in/example/")
    assert result.document.profile.name == "Sample"
    assert wait.call_args_list == [call(2), call(4), call(8)]


def test_no_retry_bad_certificate(monkeypatch):
    client = core.CoreSignalFetcher(api_key="test")
    request = MagicMock(side_effect=core.ssl.SSLCertVerificationError("private"))
    monkeypatch.setattr(client, "_request", request)
    result = client.fetch("https://www.linkedin.com/in/example/")
    assert result.reason == Reason.NETWORK_ERROR
    assert "certificate" in result.detail and "private" not in result.detail
    request.assert_called_once()


def test_failed_refresh_keeps_previous_profile(tmp_path, monkeypatch):
    from openpyxl import load_workbook

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CORESIGNAL_API_KEY", "test")
    monkeypatch.setattr(cli, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    Path("input.csv").write_text("LinkedIn URL\nhttps://www.linkedin.com/in/example/\n")
    args = ["run", "--input", "input.csv", "--provider", "coresignal", "--no-open"]
    request = MagicMock(return_value=(200, b'{"full_name":"Sample"}'))
    monkeypatch.setattr(core.CoreSignalFetcher, "_request", request)
    assert cli.main(args) == 0
    folder = Path(core.OUTPUT_DIR)
    file = folder / "profiles/example_CoreSignal_API.json"
    previous = file.read_bytes()
    request.side_effect = ConnectionResetError(10054, "private")
    monkeypatch.setattr(core, "_RETRY_DELAYS", (0, 0, 0))
    cli.main(args)
    assert request.call_count == 5
    assert file.read_bytes() == previous
    summary = json.loads((folder / "run_summary.json").read_bytes())
    assert summary["unreachable_by_reason"] == {"network_error": 1}
    assert summary["genuinely_missing_count"] == summary["ok_count"] == 0
    book = load_workbook(folder / "unreachable_profiles.xlsx")
    detail = book.active["E2"].value
    book.close()
    assert "10054" in detail and "private" not in detail
    assert "4 attempts" in detail and "retained" in detail


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (0, "Fresh"),
        (30, "Fresh"),
        (31, "Moderately recent"),
        (60, "Moderately recent"),
        (61, "Potentially outdated"),
        (90, "Potentially outdated"),
        (91, "Stale"),
        (-1, "Unknown"),
    ],
)
def test_record_freshness(days, expected):
    today = date(2026, 12, 17)
    stamp = f"{today - timedelta(days=days)} 23:15:00"
    meta = core.Meta(
        source_url="test",
        slug="test",
        status=core.Status.OK,
        fetched_at="2026-12-17T00:15:00Z",
        provider_updated_at=stamp,
    )
    core._set_freshness(meta)
    assert meta.provider_updated_at == stamp
    assert meta.freshness_status == expected
    assert meta.data_age_days == (days if days >= 0 else None)
    assert bool(meta.parse_warnings) == (days > 60)


@pytest.mark.parametrize(
    ("stamp", "age"),
    [
        (None, None),
        ("invalid", None),
        ("2026-02-30", None),
        ("2026-12-17T01:00:00+03:00", 1),
    ],
)
def test_freshness_dates(stamp, age):
    meta = core.Meta(
        source_url="test",
        slug="test",
        status=core.Status.OK,
        fetched_at="2026-12-17T00:15:00Z",
        provider_updated_at=stamp,
    )
    core._set_freshness(meta)
    assert meta.data_age_days == age
    assert meta.freshness_status == ("Unknown" if age is None else "Fresh")
