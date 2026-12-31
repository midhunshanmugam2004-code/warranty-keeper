import logging

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

logger = logging.getLogger(__name__)

KEYRING_SERVICE = "warranty-keeper"


def _account_key(user_id: str) -> str:
    return f"smtp-app-password:{str(user_id)}"


def get_smtp_app_password(user_id: str) -> str:
    """Read the user's SMTP app password exclusively from the OS keyring (never DB/code/logs)."""
    try:
        value = keyring.get_password(KEYRING_SERVICE, _account_key(user_id))
        return value or ""
    except KeyringError as exc:
        logger.warning("Keyring read failed for user %s: %s", user_id, type(exc).__name__)
        return ""


def set_smtp_app_password(user_id: str, password: str) -> None:
    """Store the user's SMTP app password in the OS keyring (raises KeyringError if unavailable)."""
    keyring.set_password(KEYRING_SERVICE, _account_key(user_id), password)


def delete_smtp_app_password(user_id: str) -> None:
    """Remove the user's SMTP app password from the OS keyring."""
    try:
        keyring.delete_password(KEYRING_SERVICE, _account_key(user_id))
    except PasswordDeleteError:
        pass
    except KeyringError as exc:
        logger.warning("Keyring delete failed for user %s: %s", user_id, type(exc).__name__)


def has_smtp_app_password(user_id: str) -> bool:
    return bool(get_smtp_app_password(user_id))
