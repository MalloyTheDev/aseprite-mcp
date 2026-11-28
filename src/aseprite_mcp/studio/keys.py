"""Where the API key comes from, and the one place it is ever written.

An app opened from an icon has no terminal to read `ANTHROPIC_API_KEY` from, so the
studio can keep the key itself. It keeps it in the operating system keychain (Windows
Credential Manager, the macOS Keychain, the Secret Service on Linux) and nowhere else:
not in a config file, not in the workspace, not in a log, and no route ever sends it
back to the page.

A key in the environment wins over a stored one, so a terminal launch behaves as it
always did and a stored key can be overridden for one run without being forgotten.
"""

from __future__ import annotations

import os

SERVICE = "aseprite-studio"
ACCOUNT = "anthropic-api-key"
_ENVIRONMENT = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class KeyStore:
    """The keychain, behind the three things the studio does with it."""

    def _keyring(self):
        try:
            import keyring
        except ImportError:
            return None
        return keyring

    def can_store(self) -> bool:
        """Whether there is a real keychain to write to on this machine."""
        keyring = self._keyring()
        if keyring is None:
            return False
        try:
            # The placeholder backend a system with no keychain gets has priority 0.
            return keyring.get_keyring().priority > 0
        except Exception:
            return False

    def stored(self) -> str | None:
        keyring = self._keyring()
        if keyring is None:
            return None
        try:
            return keyring.get_password(SERVICE, ACCOUNT) or None
        except Exception:
            return None

    def source(self) -> str | None:
        """`environment`, `keychain`, or None when the studio knows of no key."""
        if any(os.environ.get(name) for name in _ENVIRONMENT):
            return "environment"
        return "keychain" if self.stored() else None

    def for_client(self) -> str | None:
        """The key to hand the SDK, or None to let the SDK find its own credentials."""
        if any(os.environ.get(name) for name in _ENVIRONMENT):
            return None
        return self.stored()

    def save(self, key: object) -> None:
        if not isinstance(key, str):
            raise ValueError("The key has to be text.")
        key = key.strip()
        if len(key) < 20 or any(ch.isspace() for ch in key) or not key.isascii():
            raise ValueError(
                "That does not look like an API key. Paste the whole key, with no spaces "
                "or line breaks."
            )
        if not self.can_store():
            raise ValueError(
                "This machine has no keychain the studio can use. Set ANTHROPIC_API_KEY in "
                "the terminal that starts the studio instead."
            )
        self._keyring().set_password(SERVICE, ACCOUNT, key)

    def forget(self) -> None:
        keyring = self._keyring()
        if keyring is None or not self.stored():
            return
        keyring.delete_password(SERVICE, ACCOUNT)
