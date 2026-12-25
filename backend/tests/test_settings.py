"""Settings API: masking, persistence, env precedence, live re-apply."""

import tomllib

from fastapi.testclient import TestClient

from mnemosyne.api.app import create_app
from mnemosyne.config import Settings, load_settings, save_settings


def test_get_settings_masks_secrets(client, ctx):
    ctx.settings.hf_token = "hf_secret"
    body = client.get("/api/settings").json()
    assert body["values"]["hf_token"] == ""
    assert body["secrets_set"]["hf_token"] is True
    assert body["secrets_set"]["openai_api_key"] is False
    assert body["values"]["whisper_model_size"] == "medium.en"
    assert body["env_overrides"] == []
    assert body["config_file"].endswith("config.toml")


def test_put_persists_and_applies(client, ctx, tmp_path):
    resp = client.put(
        "/api/settings",
        json={"ollama_url": "http://gpu-box:11434", "whisper_model_size": "large-v3"},
    )
    assert resp.status_code == 200
    assert resp.json()["values"]["ollama_url"] == "http://gpu-box:11434"

    # applied live
    assert ctx.settings.ollama_url == "http://gpu-box:11434"
    assert ctx.summarizer.providers["ollama"].base_url == "http://gpu-box:11434"
    assert ctx.models.settings.whisper_model_size == "large-v3"

    # persisted
    data = tomllib.loads((tmp_path / "config.toml").read_text())
    assert data["ollama_url"] == "http://gpu-box:11434"
    assert (tmp_path / "config.toml").stat().st_mode & 0o777 == 0o600

    # a fresh load picks it up
    assert Settings().ollama_url == "http://gpu-box:11434"


def test_secret_semantics(client, ctx):
    client.put("/api/settings", json={"hf_token": "abc"})
    assert ctx.settings.hf_token == "abc"
    client.put("/api/settings", json={"hf_token": ""})  # keep
    assert ctx.settings.hf_token == "abc"
    client.put("/api/settings", json={"hf_token": None})  # clear
    assert ctx.settings.hf_token == ""


def test_env_overrides_reported(client, monkeypatch, tmp_path):
    monkeypatch.setenv("OLLAMA_URL", "http://from-env:1")
    s = Settings(data_dir=tmp_path / "d")
    assert s.ollama_url == "http://from-env:1"
    assert "ollama_url" in s.env_overrides()


def test_desktop_language_does_not_lock_or_replace_transcription_language(client, monkeypatch):
    monkeypatch.setenv("LANGUAGE", "en_GB")
    assert Settings().language == ""
    assert "language" not in client.get("/api/settings").json()["env_overrides"]

    saved = client.put("/api/settings", json={"language": "ru"})
    assert saved.status_code == 200
    assert saved.json()["values"]["language"] == "ru"
    assert Settings().language == "ru"


def test_spoken_language_override_is_temporary(settings, keystore, monkeypatch):
    settings.language = "ru"
    save_settings(settings)
    monkeypatch.setenv("MNEMOSYNE_LANGUAGE", "de")
    with TestClient(create_app(Settings(), keystore=keystore)) as client:
        initial = client.get("/api/settings").json()
        assert initial["values"]["language"] == "de"
        assert "language" in initial["env_overrides"]
        saved = client.put("/api/settings", json={"whisper_batch_size": 4})
        assert saved.json()["values"]["language"] == "de"
        changed = client.put("/api/settings", json={"language": "en"})
        assert changed.json()["values"]["language"] == "de"
        assert client.get("/api/settings").json()["values"]["language"] == "de"

    monkeypatch.delenv("MNEMOSYNE_LANGUAGE")
    restored = load_settings()
    assert restored.language == "ru"
    assert restored.whisper_batch_size == 4


def test_first_save_does_not_store_language_override(monkeypatch):
    monkeypatch.setenv("MNEMOSYNE_LANGUAGE", "de")
    save_settings(Settings())
    monkeypatch.delenv("MNEMOSYNE_LANGUAGE")
    assert Settings().language == ""


def test_language_override_is_not_written_during_config_migration(tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text('language = "ru"\n')
    monkeypatch.setenv("MNEMOSYNE_LANGUAGE", "de")
    assert load_settings().language == "de"
    monkeypatch.delenv("MNEMOSYNE_LANGUAGE")
    assert load_settings().language == "ru"


def test_changing_whisper_settings_unloads_engine(client, ctx, fake_engine):
    fake_engine.loaded = True
    client.put("/api/settings", json={"whisper_batch_size": 4})
    assert ctx.models._engine is None  # dropped, will be rebuilt with new config


def test_invalid_value_is_422(client):
    resp = client.put("/api/settings", json={"whisper_batch_size": "lots"})
    assert resp.status_code == 422
