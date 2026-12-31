import logging
import platform
import shutil
import subprocess

logger = logging.getLogger(__name__)


def _ps_escape(value: str) -> str:
    return value.replace("'", "''").replace("\r", " ").replace("\n", " ")


def send_desktop_notification(title: str, message: str) -> tuple[bool, str | None]:
    """Send a native desktop notification on Linux (notify-send) or Windows (PowerShell toast).

    Uses subprocess argument lists (shell=False) so item names can never inject commands.
    Returns (success, error_message).
    """
    safe_title = str(title).replace("\r", " ").replace("\n", " ").strip()[:120]
    safe_body = str(message).replace("\r", " ").replace("\n", " ").strip()[:400]
    system = platform.system()

    if system == "Linux":
        notify_bin = shutil.which("notify-send")
        if not notify_bin:
            return False, "notify-send is not installed (install libnotify-bin)."
        try:
            res = subprocess.run(
                [notify_bin, "--app-name=Warranty Keeper", safe_title, safe_body],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if res.returncode == 0:
                return True, None
            err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
            return False, err[:200]
        except Exception as exc:
            logger.warning("Linux desktop notification failed: %s", exc)
            return False, str(exc)[:200]

    if system == "Windows":
        ps_bin = shutil.which("powershell") or shutil.which("pwsh")
        if not ps_bin:
            return False, "PowerShell is not available for Windows toast notifications."
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
            "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
            "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$text = $template.GetElementsByTagName('text'); "
            f"$text.Item(0).AppendChild($template.CreateTextNode('{_ps_escape(safe_title)}')) > $null; "
            f"$text.Item(1).AppendChild($template.CreateTextNode('{_ps_escape(safe_body)}')) > $null; "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Warranty Keeper').Show($toast)"
        )
        try:
            res = subprocess.run(
                [ps_bin, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if res.returncode == 0:
                return True, None
            err = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
            return False, err[:200]
        except Exception as exc:
            logger.warning("Windows desktop notification failed: %s", exc)
            return False, str(exc)[:200]

    return False, f"Desktop notifications are not configured for {system}."
