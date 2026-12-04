"""
Initialize Atlas tables in Render PostgreSQL from infra/schema.sql.
"""
from pathlib import Path
import os
import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
SCHEMA = ROOT / "infra" / "schema.sql"
REQUIRED_TABLES = (
    "documents",
    "feedback",
    "audit_events",
    "approvals",
    "chat_messages"
)


def main():
    url = os.getenv("DATABASE_URL")

    if not url:
        print("ERROR: DATABASE_URL missing in .env")
        return 1

    try:
        with psycopg.connect(url, connect_timeout=15) as conn:

            # Execute schema
            conn.execute(SCHEMA.read_text(encoding="utf-8"))

            # Verify tables
            for table in REQUIRED_TABLES:
                result = conn.execute(
                    "SELECT to_regclass(%s)",
                    (f"public.{table}",)
                ).fetchone()

                if result[0] is None:
                    raise RuntimeError(f"Missing table: {table}")

        print("SUCCESS: Database initialized!")
        print(f"Verified {len(REQUIRED_TABLES)} tables.")
        return 0

    except Exception as e:
        print(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    main()
