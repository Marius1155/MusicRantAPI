"""Validate FCM credentials and (optionally) send a real test push.

Usage (from the project root, with the venv active):
    python scripts/test_push.py                  # validate Firebase init only, no token
    python scripts/test_push.py <FCM_TOKEN>      # send a test notification
    python scripts/test_push.py <FCM_TOKEN> --dry-run   # validate without delivering

<FCM_TOKEN> is an FCM registration token from the Firebase SDK on the device, not
the phone's hardware ID. You get it from the mobile client.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.config import settings
from app.integrations import fcm


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry_run = "--dry-run" in sys.argv

    # 1) init: proves the service-account JSON + project ID are valid
    try:
        ok = fcm._ensure_app()
    except ModuleNotFoundError:
        print("✗ firebase-admin isn't installed. Run: pip install -r requirements.txt")
        sys.exit(1)
    except Exception as exc:  # bad JSON, wrong project, etc.
        print(f"✗ Firebase failed to initialise: {exc}")
        sys.exit(1)

    if not ok:
        print("✗ FCM not configured: set FCM_PROJECT_ID and FCM_CREDENTIALS_JSON "
              "(or FCM_CREDENTIALS_PATH) in .env")
        sys.exit(1)
    print(f"✓ Firebase initialised for project '{settings.FCM_PROJECT_ID}'. Credentials are valid.")

    # 2) no token: validation done
    if not args:
        print("No FCM token supplied, validation only. "
              "Pass a device's FCM registration token to send a real push.")
        return

    token = args[0]

    if dry_run:
        from firebase_admin import messaging
        messaging.send(
            messaging.Message(
                token=token,
                notification=messaging.Notification(title="MusicRant test", body="Dry run"),
            ),
            dry_run=True,
        )
        print("✓ Dry run accepted by FCM (token + payload valid; nothing delivered).")
        return

    dead = fcm.send_to_tokens(
        [token], "MusicRant test 🎵", "If you see this, push notifications work!"
    )
    if dead:
        print(f"✗ FCM rejected the token as unregistered/invalid: {dead}")
    else:
        print("✓ Push sent. Check the device.")


if __name__ == "__main__":
    main()
