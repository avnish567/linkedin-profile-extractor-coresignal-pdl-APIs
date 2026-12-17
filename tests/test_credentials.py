import pytest

from profile_extractor import cli, credentials


@pytest.fixture
def vault(monkeypatch):
    keys = {}
    monkeypatch.setattr(credentials, "SUPPORTED", True)
    monkeypatch.setattr(credentials, "read", keys.get)
    monkeypatch.setattr(credentials, "save", keys.__setitem__)
    monkeypatch.setattr(credentials, "remove", lambda provider: bool(keys.pop(provider, None)))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    for variable in ("PDL_API_KEY", "CORESIGNAL_API_KEY", "PROFILE_EXTRACTOR_GUI_PROMPT"):
        monkeypatch.delenv(variable, raising=False)
    return keys


def test_key_lifecycle(vault, monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    prompts = iter(["first-test-secret", "second-test-secret", "third-test-secret"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: next(prompts))
    assert cli._run_key("pdl") == "first-test-secret"
    assert cli._run_key("coresignal") == "second-test-secret"
    assert cli._run_key("pdl") == "first-test-secret"
    monkeypatch.setattr("builtins.input", lambda _: "1")
    assert cli.main(["update-key"]) == 0
    assert cli._run_key("pdl") == "third-test-secret"
    assert cli.main(["login"]) == 0
    assert cli.main(["reset"]) == 0
    assert cli.main(["remove-key"]) == 0
    assert cli.main(["remove-key"]) == 0
    assert cli.main(["login"]) == 1
    assert vault == {"coresignal": "second-test-secret"}
    assert not list(tmp_path.iterdir())
    out, err = capsys.readouterr()
    assert "test-secret" not in out + err


def test_environment_key_is_not_copied(vault, monkeypatch):
    monkeypatch.setenv("PDL_API_KEY", "env-test")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "")
    assert cli._run_key("pdl") == "env-test"
    assert not vault
    vault["pdl"] = "stored-test"
    assert cli._run_key("pdl") == "stored-test"
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli._run_key("pdl") == "env-test"


@pytest.mark.parametrize("value", ["", "bad key", "bad\nkey"])
def test_invalid_update_preserves_key(vault, monkeypatch, value):
    vault["coresignal"] = "old-key"
    monkeypatch.setattr("builtins.input", lambda _: "2")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: value)
    assert cli.main(["update-key"]) == 1
    assert vault["coresignal"] == "old-key"


@pytest.mark.parametrize("method", ["read", "save"])
def test_store_failure_is_private(vault, monkeypatch, capsys, method):
    def blocked(*args):
        raise OSError("private-test-error")

    monkeypatch.setattr(credentials, method, blocked)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "secret-test-value")
    assert cli._run_key("coresignal") == "secret-test-value"
    assert not vault
    out, err = capsys.readouterr()
    assert "this run only" in err
    assert "secret-test-value" not in out + err
    assert "private-test-error" not in out + err
