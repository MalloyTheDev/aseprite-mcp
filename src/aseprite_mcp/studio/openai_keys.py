"""OpenAI API credentials for local Studio runs, separate from the Anthropic key."""

from __future__ import annotations

import os
import re

from .keys import SERVICE, KeyStore

ACCOUNT = "openai-api-key"
ENVIRONMENT = "OPENAI_API_KEY"
NO_KEYCHAIN = ("This machine has no keychain the studio can use. Set OPENAI_API_KEY in "
               "the terminal that starts the studio instead.")
# Include project, service account, admin, and legacy keys in the leak guard. A
# credential may need redaction even when it is not allowed for this application.
_KEY_LIKE = re.compile(r"sk-(?!ant-)[A-Za-z0-9_-]{17,}")
_HIDDEN = "sk-[hidden]"


def looks_like_key(text: str) -> bool:
    """Whether text should be kept out of a Studio conversation or log."""
    configured = os.environ.get(ENVIRONMENT, "").strip()
    return bool((len(configured) >= 12 and configured in text) or _KEY_LIKE.search(text))


def redact(text: str) -> str:
    """Redact supported key forms and the environment credential, even if malformed."""
    configured = os.environ.get(ENVIRONMENT, "").strip()
    if len(configured) >= 12:
        text = text.replace(configured, _HIDDEN)
    return _KEY_LIKE.sub(_HIDDEN, text)


def check_shape(value: object) -> str:
    """Reject unusable or elevated credentials without echoing the supplied value."""
    if not isinstance(value, str):
        raise ValueError("The OpenAI API key has to be text.")
    if value.startswith("sk-admin-"):
        raise ValueError("An administrator API key is not allowed. Use a project API key for Studio.")
    if len(value) > 512 or not _KEY_LIKE.fullmatch(value):
        raise ValueError("Paste the whole OpenAI API key, without spaces or line breaks.")
    return value


class OpenAIKeyStore(KeyStore):
    """Use the Studio's OS keychain allowlist with a separate credential account."""

    def stored(self) -> str | None:
        backend = self._backend()
        if backend is None:
            return None
        try:
            return backend.get_password(SERVICE, ACCOUNT) or None
        except Exception:
            return None

    def _from_environment(self) -> str | None:
        return os.environ.get(ENVIRONMENT) or None

    def for_client(self) -> str | None:
        key = self._from_environment() or self.stored()
        return check_shape(key) if key else None

    def save(self, key: object) -> None:
        key = check_shape(key)
        backend = self._backend()
        if backend is None:
            raise ValueError(NO_KEYCHAIN)
        try:
            if hasattr(backend, "persist"):
                backend.persist = "local machine"
            backend.set_password(SERVICE, ACCOUNT, key)
        except Exception:
            raise ValueError("The keychain could not save the OpenAI API key.") from None

    def forget(self) -> None:
        backend = self._backend()
        if backend is None:
            return
        try:
            if backend.get_password(SERVICE, ACCOUNT):
                backend.delete_password(SERVICE, ACCOUNT)
        except Exception:
            raise ValueError("The keychain could not remove the OpenAI API key.") from None
