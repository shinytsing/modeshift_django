"""测试专用 settings：从项目 base 继承，只覆盖「会让测试不可重复」的部分。

设计原则：
1. 只 import base，不 import production / aliyun / docker_production。
2. 数据库强制 sqlite 内存库 —— 任何情况下都不连远端 PostgreSQL。
3. 缓存强制 locmem —— 不连 Redis。
4. Celery 强制 eager —— 不依赖 broker。
5. 外部服务打桩交给 tests/conftest.py 的 autouse fixture，这里不 import 业务代码。

注意：base.py 里 DATABASES 用的是 django_db_connection_pool 后端（项目依赖里没有它），
所以这里必须整体替换 DATABASES，而不是只改 NAME。

本包故意命名为 qafw_config 而不是 config：项目根目录已经有一个 config 包，
两个同名的常规包放在 sys.path 上会互相遮蔽，行为取决于路径顺序，很难排查。
"""

from config.settings.base import *  # noqa: F401,F403

DEBUG = False
TESTING = True

# --- BASE_DIR：指向临时目录，冻结 import 期副作用 ---------------------------------
# 证据：apps/tools/services/clash_service.py:40 在 import 阶段对 BASE_DIR/clash_embedded
# 执行 mkdir，apps/tools/services/cookie_manager.py:25 对相对路径 "cookies" 执行 mkdir。
# 这些副作用与用例内容无关，却会让「同一份代码在不同机器上红绿不一」。
# 这里把 BASE_DIR 指到临时目录，让副作用落在可丢弃的路径上，被测代码一行不改。
# 注意：必须在 import base 之后覆盖，且 MEMORY/STATIC 等路径同步指向临时目录。
import tempfile as _tempfile  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

BASE_DIR = _Path(_tempfile.mkdtemp(prefix="qafw-base-"))

# --- 数据库：强制本地 sqlite 内存库，禁止任何远端连接 -------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
        "TEST": {"NAME": ":memory:"},
    }
}

# --- 缓存：locmem，避免依赖 Redis -------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "qafw-default",
    },
    "session": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "qafw-session",
    },
}
SESSION_ENGINE = "django.contrib.sessions.backends.cache"
SESSION_CACHE_ALIAS = "session"

# --- 认证：用最快的 hasher，测试不用来验证哈希强度 ---------------------------
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# --- 邮件：内存后端 ---------------------------------------------------------
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# --- Celery：同步执行，异常直接抛 -------------------------------------------
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

# --- 文件：写临时目录，不落项目 media ---------------------------------------
MEDIA_ROOT = "/tmp/qafw_media"

# --- 关闭限流 / 爬虫风控这类会影响确定性的中间件行为 --------------------------
RATELIMIT_ENABLE = False

# --- 日志：测试期间降噪 -----------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"null": {"class": "logging.NullHandler"}},
    "root": {"handlers": ["null"], "level": "CRITICAL"},
}
