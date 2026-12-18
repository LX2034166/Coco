"""No network, real credentials, device access or persistent configuration."""
import json
import secrets
import tkinter as tk
from unittest.mock import patch

import pytest

from butler import model_client
from butler import onboarding as setup
from butler.preferences import ModelPreferences, read_settings, update_settings, validate_endpoint


@pytest.fixture
def prefs(tmp_path):
    return ModelPreferences(tmp_path / "settings.json")


def local():
    return setup.connection("Ollama · 本机", "example", "http://127.0.0.1:11434/v1", "")


def test_empty_no_implicit_import(prefs):
    assert not setup.configured(prefs)
    prefs.initialize(dict(model="ignored", base_url="https://example.test/v1"))
    prefs.initialize_phase2()
    s = read_settings(prefs.path)
    assert not prefs.active() and not prefs.profiles()
    assert not s["computer_enabled"] and not s["proactive"]["enabled"]


def test_first_save_and_return(prefs):
    update_settings({"other": [1, 2, 3]}, prefs.path)
    identifier = prefs.save(local(), activate=True)
    assert prefs.active() == identifier
    assert setup.configured(prefs)
    with patch.object(tk, "Tk", side_effect=AssertionError):
        assert setup.ensure_setup(preferences=ModelPreferences(prefs.path))
    assert prefs.apply({})["model"] == "example"
    assert read_settings(prefs.path)["other"] == [1, 2, 3]
    assert [p.name for p in prefs.path.parent.iterdir()] == ["settings.json"]


def test_local_key_is_never_in_public_profile(prefs):
    sample = secrets.token_hex(20)
    key = prefs.save(local(), api_key=sample, activate=True)
    assert "api_key" not in prefs.public_profiles()[key]
    with pytest.raises(ValueError):
        prefs.save(dict(local(), base_url="https://example.test/v1"), key)
    assert prefs.apply({})["base_url"] == local()["base_url"]


def test_failed_replace_keeps_profile(prefs):
    prefs.save(local(), activate=True)
    with patch("butler.preferences.os.replace", side_effect=PermissionError):
        with pytest.raises(PermissionError):
            prefs.save(dict(local(), model="different"), activate=True)
    assert prefs.apply({})["model"] == "example"
    assert len(list(prefs.path.parent.iterdir())) == 1


def test_invalid_settings_are_preserved(prefs):
    prefs.path.write_text("{", encoding="utf-8")
    with patch.object(setup.messagebox, "showerror") as error:
        assert not setup.ensure_setup(preferences=prefs)
        error.assert_called_once()
    assert prefs.path.read_text(encoding="utf-8") == "{"


@pytest.mark.parametrize("address", [
    "http://example.test", "http://192.168.1.10/v1", "https://u@example.test/v1",
    "https://example.test:99999", "https://example.test/bad path", "https://example.test?x=1",
    "https://example.test/#part", "file:///x", "https://example.test/v1/messages",
    "https://example.test/v1/chat/completions", "http://localhost.example.test",
])
def test_reject_unsafe_or_duplicate_routes(address):
    with pytest.raises(ValueError):
        validate_endpoint(address)


def test_remote_key_required_and_preset_locked():
    _, url, models = setup.PRESETS["DeepSeek"]
    with pytest.raises(ValueError):
        setup.connection("DeepSeek", models[0], url, "")
    with pytest.raises(ValueError):
        setup.connection("DeepSeek", models[0], "https://other.test", secrets.token_hex(16))
    with pytest.raises(ValueError):
        setup.connection("自定义 · OpenAI 兼容", "", url, secrets.token_hex(16))


@pytest.mark.parametrize("native", [False, True])
def test_stream_probe_routes_and_no_history(native):
    from contextlib import nullcontext
    frames = [
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "OK"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
        {"type": "message_stop"},
    ] if native else [{"choices": [{"delta": {"content": "OK"}, "finish_reason": "stop"}]}]
    body = [("data: " + json.dumps(frame)).encode() for frame in frames] + [b"data: [DONE]"]
    cfg = dict(local(), protocol="anthropic" if native else "openai")
    with patch.object(model_client, "open_request", return_value=nullcontext(body)) as send:
        assert setup.probe(cfg)[0]
        _, route, payload = send.call_args.args
        assert route == ("/messages" if native else "/chat/completions")
        assert len(payload["messages"]) == 1
        assert not payload.get("tools")


def test_provider_error_never_shown():
    with patch.object(model_client, "stream_chat", side_effect=RuntimeError("PRIVATE_RESPONSE")):
        ok, message = setup.probe(local())
        assert not ok and "PRIVATE_RESPONSE" not in message


def test_tk_provider_switch_cancel_and_save(prefs):
    for save in (False, True):
        root = tk.Tk()
        with patch.object(root, "deiconify"), patch.object(model_client, "open_request") as network:
            window = setup.SetupWindow(root, prefs)
            assert window.secret.cget("show")
            window.key.set(secrets.token_hex(12))
            window.provider.set("自定义 · OpenAI 兼容")
            assert not window.key.get()
            window.key.set(secrets.token_hex(12))
            window.endpoint.set("https://example.test/v1")
            assert not window.key.get()
            window.provider.set("Ollama · 本机")
            if save:
                window.save_button.invoke()
            else:
                window.close()
            assert setup.configured(prefs) == save
            assert prefs.path.exists() == save
            network.assert_not_called()
