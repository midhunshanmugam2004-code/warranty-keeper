import hashlib
import logging
import os
from pathlib import Path

import keyring
from keyring.errors import KeyringError, NoKeyringError, PasswordDeleteError

from app.config import get_settings

logger = logging.getLogger(__name__)

KEYRING_SERVICE = "warranty-keeper"


def _account_key(user_id: str) -> str:
    return f"smtp-app-password:{str(user_id)}"


def _is_native_os_backend(backend) -> bool:
    cls_mod = f"{type(backend).__module__}.{type(backend).__name__}".lower()
    if "chainer" in cls_mod:
        return any(_is_native_os_backend(child) for child in getattr(backend, "backends", ()))
    return any(tag in cls_mod for tag in ("secretservice", "kwallet", "winvault", "macos", "libsecret"))


def _use_cryptfile_directly() -> bool:
    """Return True when no native OS keyring is active (e.g. headless Docker).

    keyrings.cryptfile auto-registers itself inside ChainerBackend when installed,
    and calling it unconfigured would block on getpass(). Route straight to our configured
    CryptFileKeyring whenever no real OS keyring backend is present.
    """
    get_kr = getattr(keyring, "get_keyring", None)
    if not callable(get_kr):
        # Unit-test fake keyring object
        return False
    return not _is_native_os_backend(get_kr())


def _cryptfile_backend():
    """Return an encrypted file-backed keyring backend for headless Docker environments.

    Secrets are encrypted on disk inside KEYRING_DIR (dedicated volume shared by web & worker),
    never in MongoDB, source code, or logs.
    """
    from keyrings.cryptfile.cryptfile import CryptFileKeyring

    settings = get_settings()
    kr_dir = Path(settings.keyring_dir)
    kr_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(kr_dir, 0o700)
    except OSError:
        pass

    kr = CryptFileKeyring()
    kr.file_path = str(kr_dir / "crypted_pass.cfg")
    kr.keyring_key = hashlib.sha256(b"wk-keyring-v1:" + settings.secret_key.encode("utf-8")).hexdigest()
    return kr


def _ensure_file_mode() -> None:
    try:
        fp = Path(get_settings().keyring_dir) / "crypted_pass.cfg"
        if fp.is_file():
            os.chmod(fp, 0o600)
    except OSError:
        pass


def get_smtp_app_password(user_id: str) -> str:
    """Read the user's SMTP app password via OS keyring (or encrypted CryptFileKeyring in Docker)."""
    account = _account_key(user_id)
    if _use_cryptfile_directly():
        try:
            return _cryptfile_backend().get_password(KEYRING_SERVICE, account) or ""
        except Exception as exc:
            logger.warning("Encrypted keyring read failed for user %s: %s", user_id, type(exc).__name__)
            return ""
    try:
        return keyring.get_password(KEYRING_SERVICE, account) or ""
    except NoKeyringError:
        try:
            return _cryptfile_backend().get_password(KEYRING_SERVICE, account) or ""
        except Exception as exc:
            logger.warning("Encrypted keyring read failed for user %s: %s", user_id, type(exc).__name__)
            return ""
    except KeyringError as exc:
        logger.warning("Keyring read failed for user %s: %s", user_id, type(exc).__name__)
        return ""


def set_smtp_app_password(user_id: str, password: str) -> None:
    """Store the user's SMTP app password via OS keyring (or encrypted CryptFileKeyring in Docker)."""
    account = _account_key(user_id)
    if _use_cryptfile_directly():
        _cryptfile_backend().set_password(KEYRING_SERVICE, account, password)
        _ensure_file_mode()
        return
    try:
        keyring.set_password(KEYRING_SERVICE, account, password)
    except NoKeyringError:
        _cryptfile_backend().set_password(KEYRING_SERVICE, account, password)
        _ensure_file_mode()


def delete_smtp_app_password(user_id: str) -> None:
    """Remove the user's SMTP app password from the keyring."""
    account = _account_key(user_id)
    if _use_cryptfile_directly():
        try:
            _cryptfile_backend().delete_password(KEYRING_SERVICE, account)
        except PasswordDeleteError:
            pass
        except Exception as exc:
            logger.warning("Encrypted keyring delete failed for user %s: %s", user_id, type(exc).__name__)
        return
    try:
        keyring.delete_password(KEYRING_SERVICE, account)
    except PasswordDeleteError:
        pass
    except NoKeyringError:
        try:
            _cryptfile_backend().delete_password(KEYRING_SERVICE, account)
        except PasswordDeleteError:
            pass
        except Exception as exc:
            logger.warning("Encrypted keyring delete failed for user %s: %s", user_id, type(exc).__name__)
    except KeyringError as exc:
        logger.warning("Keyring delete failed for user %s: %s", user_id, type(exc).__name__)


def has_smtp_app_password(user_id: str) -> bool:
    return bool(get_smtp_app_password(user_id))
