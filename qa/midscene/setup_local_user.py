"""Create the disposable local account used by the Midscene cases."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import django

# 允许直接 `python qa/midscene/setup_local_user.py` 运行：
# 把项目根加入 sys.path 并显式 setup，否则 get_user_model() 会抛 AppRegistryNotReady。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
django.setup()

from django.contrib.auth import get_user_model  # noqa: E402


def main() -> None:
    user_model = get_user_model()
    email = os.environ.get("QA_MIDSCENE_EMAIL", "qa-midscene@example.invalid")
    password = os.environ.get("QA_MIDSCENE_PASSWORD", "QaLocal2026!")
    user = user_model.objects.filter(email=email).first()
    if user is None:
        user = user_model.objects.create_user(username=email.split("@", 1)[0], email=email)
    user.set_password(password)
    user.save(update_fields=["password"])
    print(f"Midscene local account ready: {email}")


if __name__ == "__main__":
    main()
