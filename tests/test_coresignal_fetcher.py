"""Offline CoreSignal transport and output isolation tests."""

import json
from pathlib import Path
from unittest.mock import MagicMock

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
        "GET", "/cdapi/v2/employee_base/collect/sam%20example",
        headers={"apikey": "sample-key", "Accept": "application/json"},
    )
    conn.return_value.close.assert_called_once()
    assert result.document.profile.name == "Sample"
    assert result.document.profile.job_title == "Analyst"
    assert result.document.profile.experience[0].company == "Example"


@pytest.mark.parametrize(("status", "reason"), [
    (401, Reason.PROVIDER_ACCESS), (403, Reason.PROVIDER_ACCESS),
    (402, Reason.CREDITS_EXHAUSTED), (404, Reason.NO_PROVIDER_MATCH),
    (429, Reason.RATE_LIMITED), (500, Reason.PROVIDER_ERROR), (200, Reason.PROVIDER_ERROR),
])
def test_provider_errors(monkeypatch, status, reason):
    monkeypatch.setenv("CORESIGNAL_API_KEY", "test")
    client = core.CoreSignalFetcher()
    monkeypatch.setattr(client, "_request", lambda slug: (status, b"{}"))
    assert client.fetch("https://www.linkedin.com/in/example/").reason == reason


def test_switching_providers_preserves_outputs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pdl_dir = tmp_path / "My_PDL_Results"
    core_dir = tmp_path / core.OUTPUT_DIR
    monkeypatch.setattr(PDLFetcher, "_request", lambda self, url: (
        200, {}, b'{"status":200,"data":{"full_name":"PDL sample"}}'
    ))
    monkeypatch.setattr(core.CoreSignalFetcher, "_request", lambda self, slug: (
        200, b'{"full_name":"CoreSignal sample"}'
    ))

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
    assert Path("profiles/first_PDL_API.json") in original
    assert Path("run_summary.json") in original

    monkeypatch.delenv("PDL_API_KEY")
    monkeypatch.setenv("CORESIGNAL_API_KEY", "core-test")
    run("second")
    assert snapshot(pdl_dir) == original
    assert json.loads(Path(".run_state.json").read_text())["last_output"] == str(pdl_dir)
    second = snapshot(core_dir)
    assert Path("profiles/second_CoreSignal_API.json") in second
    assert Path("run_summary.json") in second

    monkeypatch.setenv("PDL_API_KEY", "pdl-test")
    run("third", "--provider", "pdl")
    assert (pdl_dir / "profiles/third_PDL_API.json").is_file()
    assert snapshot(core_dir) == second


def test_duplicate_periods_keep_first_record():
    job = {"company_name": "Example", "date_from": "2020", "date_to": "2022"}
    degree = {"program": "BSc", "date_from": "2015", "date_to": "2019"}
    result = core._profile({
        "experience": [
            {**job, "title": title} for title in ("First", "Second", "Third")
        ] + [{**job, "date_to": "2023", "title": "Later"}],
        "education": [
            {**degree, "institution_name": school} for school in ("First", "Second", "Third")
        ] + [{**degree, "date_from": "2016", "institution_name": "Later"}],
    })
    assert [item.title for item in result.experience] == ["First", "Later"]
    assert [item.school for item in result.education] == ["First"]
