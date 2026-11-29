"""Run every test against a throw-away data directory, never the real one."""
import os
import tempfile

os.environ["DATA_ROOT"] = tempfile.mkdtemp(prefix="finance-tests-")
os.environ.setdefault("ADMIN_EMAIL", "admin@test.local")
os.environ.setdefault("ADMIN_PASSWORD", "AdminPassw0rd")
os.environ.setdefault("JWT_SECRET", "test-secret-" + "x" * 40)
os.environ.pop("SLM_ENDPOINT", None)
os.environ.pop("AI_ENDPOINT", None)
