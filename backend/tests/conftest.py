import os
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="nd_test_")
os.environ["DATA_DIR"] = _tmp
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 't.db').as_posix()}"
os.environ["SECRET_KEY"] = "test-secret"
# Tests must never reach a real service: point at a missing file so every connector defaults to the free fake.
os.environ["CONNECTORS_FILE"] = str(Path(_tmp, "no_connectors.yaml"))

import pytest  # noqa: E402

from app.connectors import registry  # noqa: E402
from app.db import base  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    base.reset_engine()
    from app.core.config import get_settings
    get_settings.cache_clear()
    p = Path(_tmp, "t.db")
    for f in (p, Path(str(p) + "-wal"), Path(str(p) + "-shm")):
        if f.exists():
            try:
                f.unlink()
            except OSError:
                pass
    base.init_db()
    registry.reset()
    yield
    base.reset_engine()
