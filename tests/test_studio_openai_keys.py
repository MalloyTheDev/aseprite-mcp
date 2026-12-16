"""Studio OpenAI credentials, isolated from real keychains and API calls."""

import pytest

from aseprite_mcp.studio import keys, openai_keys

pytestmark = pytest.mark.pure

_PROJECT = "sk-proj-" + "A" * 43
_SERVICE = "sk-svcacct-" + "B" * 60
_LEGACY = "sk-" + "C" * 28
_ADMIN = "sk-admin-" + "D" * 55
_OTHER = "sk-ant-" + "E" * 43


class _MemoryBackend:
    def __init__(self):
        self.items = {(keys.SERVICE, keys.ACCOUNT): _OTHER}
        self.persist = "domain"

    def get_password(self, service, account):
        return self.items.get((service, account))

    def set_password(self, service, account, key):
        self.items[service, account] = key

    def delete_password(self, service, account):
        del self.items[service, account]


@pytest.fixture(autouse=True)
def _unset_key(monkeypatch):
    monkeypatch.delenv(openai_keys.ENVIRONMENT, raising=False)


@pytest.fixture
def storage(monkeypatch):
    backend = _MemoryBackend()
    store = openai_keys.OpenAIKeyStore()
    monkeypatch.setattr(store, "_backend", lambda: backend)
    return store, backend


@pytest.mark.parametrize("value", [_PROJECT, _SERVICE, _LEGACY])
def test_supported_key_shapes(value):
    assert openai_keys.check_shape(value) == value


@pytest.mark.parametrize(
    "value", [None, "", "abc", _OTHER, _ADMIN, _PROJECT + "\n", " " + _PROJECT, _PROJECT + "💡"]
)
def test_bad_credential_is_never_echoed(value):
    with pytest.raises(ValueError) as exc:
        openai_keys.check_shape(value)
    assert "sk-" not in str(exc.value)


def test_disjoint_keychain_account_and_environment_override(storage, monkeypatch):
    store, backend = storage
    assert store.can_store()
    assert store.source() is None
    store.save(_PROJECT)
    assert store.source() == "keychain"
    assert store.for_client() == _PROJECT
    assert backend.persist == "local machine"

    monkeypatch.setenv(openai_keys.ENVIRONMENT, _SERVICE)
    assert store.source() == "environment"
    assert store.for_client() == _SERVICE
    assert store.stored() == _PROJECT

    store.forget()
    store.forget()
    assert store.stored() is None
    assert store.for_client() == _SERVICE
    assert backend.items == {(keys.SERVICE, keys.ACCOUNT): _OTHER}


def test_malformed_environment_override_does_not_silently_use_stored_key(storage, monkeypatch):
    store, _ = storage
    store.save(_PROJECT)
    monkeypatch.setenv(openai_keys.ENVIRONMENT, _OTHER)
    assert store.source() == "environment"
    with pytest.raises(ValueError):
        store.for_client()
    assert store.stored() == _PROJECT


def test_no_plaintext_fallback(monkeypatch):
    store = openai_keys.OpenAIKeyStore()
    monkeypatch.setattr(store, "_backend", lambda: None)
    assert not store.can_store()
    assert store.for_client() is None
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        store.save(_PROJECT)


def test_keychain_errors_do_not_echo_credentials(storage, monkeypatch):
    store, backend = storage
    store.save(_PROJECT)

    def refuse(*_):
        raise RuntimeError(_PROJECT)

    monkeypatch.setattr(backend, "set_password", refuse)
    monkeypatch.setattr(backend, "delete_password", refuse)
    for operate in (lambda: store.save(_PROJECT), store.forget):
        with pytest.raises(ValueError, match="The keychain could not") as exc:
            operate()
        assert _PROJECT not in str(exc.value)
        assert exc.value.__suppress_context__


@pytest.mark.parametrize("value", [_PROJECT, _SERVICE, _LEGACY, _ADMIN])
def test_key_guard_and_redaction(value):
    text = f"this is a bearer value ({value})"
    assert openai_keys.looks_like_key(text)
    assert openai_keys.redact(text) == "this is a bearer value (sk-[hidden])"


def test_key_guard_redacts_malformed_configured_value(monkeypatch):
    value = "a malformed local credential"
    monkeypatch.setenv(openai_keys.ENVIRONMENT, value)
    assert openai_keys.looks_like_key(f"got {value} in configuration")
    assert openai_keys.redact(f"got {value} in configuration") == "got sk-[hidden] in configuration"
    assert not openai_keys.looks_like_key("draw a blue dot and show the preview")
    assert not openai_keys.looks_like_key(_OTHER)
