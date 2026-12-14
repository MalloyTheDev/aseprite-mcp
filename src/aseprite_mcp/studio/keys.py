"""Where the API key comes from, and the one place it is ever written.

An app opened from an icon has no terminal to read `ANTHROPIC_API_KEY` from, so the
studio can keep the key itself. It hands it to the operating system keychain (Windows
Credential Manager, the macOS Keychain, the Secret Service on Linux) and writes it
nowhere of its own: not to a config file, not to the workspace, not to a log, and no
route ever sends it back to the page.

What the keychain does and does not do is worth being exact about, because the page and
the docs repeat it. It keeps the key from other accounts on the machine and from web
pages. It does not keep it from programs running as the same person: any of them can
ask the keychain for it, exactly as the studio does. Nothing an app stores locally can
do better than that, which is why the studio also caps what a session may spend and
tells people to use a key made for it with a low limit.

A key in the environment wins over a stored one, so a terminal launch behaves as it
always did and a stored key can be overridden for one run without being forgotten.
"""

from __future__ import annotations

import logging
import os
import re

SERVICE = "aseprite-studio"
ACCOUNT = "anthropic-api-key"
# Where a key the studio holds is sent, and the only place. Given to the client outright,
# so a stray ANTHROPIC_BASE_URL in the environment cannot redirect a stored key to some
# other server. The client and the key check both read it from here.
API_URL = "https://api.anthropic.com"
NO_KEYCHAIN = ("This machine has no keychain the studio can use. Set ANTHROPIC_API_KEY in "
                "the terminal that starts the studio instead.")
_ENVIRONMENT = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

# Printable ASCII with no spaces. A key with a stray carriage return or a trailing space
# is not merely wrong: the HTTP layer rejects the header it ends up in and quotes the
# whole value in the error, which is how a key gets into a pasted log.
_SHAPE = re.compile(r"[\x21-\x7e]{20,512}")
_KEY_LIKE = re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}")
_HIDDEN = "sk-ant-[hidden]"

# Backends that are a real keychain. keyring will also happily use a plain file if one
# is installed or configured, and "kept in your keychain" would then be false.
_KEYCHAINS = (
    "keyring.backends.Windows", "keyring.backends.macOS", "keyring.backends.SecretService",
    "keyring.backends.libsecret", "keyring.backends.kwallet",
)


def looks_like_key(text: str) -> bool:
    """Whether `text` contains something shaped like an Anthropic key."""
    return bool(_KEY_LIKE.search(text))


def redact(text: str) -> str:
    """`text` with anything shaped like a key, and the keys in use, taken out."""
    for name in _ENVIRONMENT:
        value = os.environ.get(name, "").strip()
        if len(value) >= 12:
            text = text.replace(value, _HIDDEN)
    return _KEY_LIKE.sub(_HIDDEN, text)


class _Redactor(logging.Filter):
    """Takes keys out of log records before any handler formats them."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        record.msg, record.args = redact(message), None
        if record.exc_info and record.exc_info[1] is not None:
            # A traceback is formatted from the exception, which would bring the text
            # back; keep the type and drop the rest.
            record.msg += f" [{type(record.exc_info[1]).__name__}; details withheld]"
            record.exc_info = None
        return True


def quiet_the_logs() -> None:
    """Redact the SDK's and the HTTP stack's own logging, for `ANTHROPIC_LOG=debug`."""
    redactor = _Redactor()
    for name in ("anthropic", "httpx2", "httpcore2", "httpx", "httpcore"):
        logger = logging.getLogger(name)
        if not any(isinstance(existing, _Redactor) for existing in logger.filters):
            logger.addFilter(redactor)


# What `check_key` can say about a key.
KEY_OK = "ok"
KEY_BAD = "bad_key"
KEY_NOT_ALLOWED = "no_permission"
KEY_NEEDS_WORKSPACE = "needs_workspace"
KEY_UNREACHABLE = "no_network"
KEY_UNKNOWN = "unknown"
KEY_NO_CREDIT = "no_credit"

# How an account with no prepaid credit left is told apart, in one place. A 402 is the
# documented billing error (`anthropic.PaymentRequiredError`). An empty prepaid balance
# is widely reported, but not documented, as a 400 `invalid_request_error` whose message
# contains this phrase; it is matched lowered and never passed on. If the wording is
# different, the match fails safe: the answer is KEY_UNKNOWN, as before.
NO_CREDIT_PHRASE = "credit balance"


def redacting_logger(name: str) -> logging.Logger:
    """A logger whose records go through the key redactor before any handler sees them."""
    logger = logging.getLogger(name)
    if not any(isinstance(existing, _Redactor) for existing in logger.filters):
        logger.addFilter(_Redactor())
    return logger


def error_shape(exc: BaseException) -> dict:
    """What an API error is, in the API's fixed vocabulary only: the status, the error's
    `type` and its `error_code`. Never the message, which is free text."""
    shape = {"status": getattr(exc, "status_code", None), "type": getattr(exc, "type", None),
             "code": getattr(exc, "error_code", None)}
    return {name: value for name, value in shape.items()
            if isinstance(value, int) or (isinstance(value, str) and _WORD.fullmatch(value))}


_WORD = re.compile(r"[a-z0-9_]{1,64}")


def check_key(key: str) -> str:
    """Ask Anthropic whether `key` works, with the cheapest request there is.

    Listing one model costs nothing and needs only a working key. One attempt, ten
    seconds, no retries: this runs while the person waits on the Save button. The
    answer is one of the KEY_ names above, never the exception, whose text is not
    passed on anywhere: nothing an error says about a request can then quote the key.
    """
    try:
        import anthropic
    except ImportError:
        return KEY_UNKNOWN
    try:
        client = anthropic.Anthropic(api_key=key, base_url=API_URL, max_retries=0, timeout=10.0)
        client.models.list(limit=1)
    except anthropic.AuthenticationError:
        return KEY_BAD
    except anthropic.PermissionDeniedError:
        return KEY_NOT_ALLOWED
    except anthropic.PaymentRequiredError:
        return KEY_NO_CREDIT
    except anthropic.BadRequestError as exc:
        # A key that is not scoped to one workspace needs a workspace header on every
        # request, which the studio does not send. Matched on the header's name rather
        # than on "workspace" alone, because a workspace spend limit is a 400 as well,
        # and that key is fine.
        said = str(getattr(exc, "message", "") or "").lower()
        if "anthropic-workspace-id" in said or "scoped to a workspace" in said:
            return KEY_NEEDS_WORKSPACE
        if NO_CREDIT_PHRASE in said:
            return KEY_NO_CREDIT
        return KEY_UNKNOWN
    except anthropic.APIConnectionError:
        return KEY_UNREACHABLE      # timeouts included: APITimeoutError is one of these
    except Exception:
        return KEY_UNKNOWN
    return KEY_OK


def check_shape(key: object) -> str:
    """The key, trimmed, or a ValueError that says what is wrong without quoting it."""
    if not isinstance(key, str):
        raise ValueError("The key has to be text.")
    key = key.strip()
    if not _SHAPE.fullmatch(key):
        raise ValueError(
            "That does not look like an API key. Paste the whole key, with no spaces "
            "or line breaks."
        )
    if key.startswith("sk-ant-admin"):
        raise ValueError(
            "That is an Admin key, which can manage your whole organisation. Make an "
            "ordinary API key for the studio instead."
        )
    return key


class KeyStore:
    """The keychain, behind the few things the studio does with it."""

    def _keyring(self):
        try:
            import keyring
        except ImportError:
            return None
        return keyring

    def _backend(self):
        keyring = self._keyring()
        if keyring is None:
            return None
        try:
            backend = keyring.get_keyring()
        except Exception:
            return None
        # A chain of backends is as trustworthy as its least trustworthy member.
        members = getattr(backend, "backends", None) or [backend]
        if not members or not all(type(m).__module__.startswith(_KEYCHAINS) for m in members):
            return None
        return backend

    def can_store(self) -> bool:
        """Whether there is a real keychain to write to on this machine."""
        return self._backend() is not None

    def stored(self) -> str | None:
        backend = self._backend()
        if backend is None:
            return None
        try:
            return backend.get_password(SERVICE, ACCOUNT) or None
        except Exception:
            return None

    def _from_environment(self) -> str | None:
        for name in _ENVIRONMENT:
            value = os.environ.get(name, "").strip()
            if value:
                return value
        return None

    def source(self) -> str | None:
        """`environment`, `keychain`, or None when the studio knows of no key."""
        if self._from_environment():
            return "environment"
        return "keychain" if self.stored() else None

    def for_client(self) -> str | None:
        """The API key to build the client with, checked, or None to let the SDK look.

        The environment's key is read and checked here too, and passed on explicitly,
        so a value with a stray line ending is refused with a plain message here and
        never reaches the HTTP layer. `ANTHROPIC_AUTH_TOKEN` is a different kind of
        credential that the SDK sends in its own way, so with only that set the answer
        is None and the SDK is left to use it.
        """
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not key and os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip():
            return None
        key = key or self.stored()
        return check_shape(key) if key else None

    def save(self, key: object) -> None:
        key = check_shape(key)
        backend = self._backend()
        if backend is None:
            raise ValueError(NO_KEYCHAIN)
        # On Windows the default lets the credential roam to other machines with a
        # domain profile. A key for a desktop app has no reason to leave this one.
        if hasattr(backend, "persist"):
            backend.persist = "local machine"
        backend.set_password(SERVICE, ACCOUNT, key)

    def forget(self) -> None:
        backend = self._backend()
        if backend is None or not self.stored():
            return
        backend.delete_password(SERVICE, ACCOUNT)
