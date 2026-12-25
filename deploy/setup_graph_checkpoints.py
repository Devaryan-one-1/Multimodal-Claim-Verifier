"""Install the private LangGraph tables on the configured database."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from backend.storage.cloud_graph import setup


if __name__ == "__main__":
    try:
        setup()
    except Exception:
        raise SystemExit("LangGraph checkpoint setup failed. Check the database URL, role and schema permissions.") from None
    print("Private LangGraph checkpoint schema is ready.")
