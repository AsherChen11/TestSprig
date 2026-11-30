import os

from testsprig import llm_client


def test_loads_project_dotenv_without_overriding_environment(tmp_path, monkeypatch):
    package = tmp_path / "testsprig"
    package.mkdir()
    (tmp_path / ".env").write_text(
        'TESTSPRIG_MODEL="gpt-4.1-mini"\n'
        'OPENAI_API_KEY=file-key\n'
        'OPENAI_BASE_URL=https://example.test/v1\n', encoding="utf-8",
    )
    monkeypatch.setattr(llm_client, "__file__", str(package / "llm_client.py"))
    monkeypatch.delenv("TESTSPRIG_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("TESTSPRIG_MODEL_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "environment-key")

    config = llm_client.load_model_config()

    assert config.model == "gpt-4.1-mini"
    assert config.base_url == "https://example.test/v1"
    assert os.environ["OPENAI_API_KEY"] == "environment-key"
