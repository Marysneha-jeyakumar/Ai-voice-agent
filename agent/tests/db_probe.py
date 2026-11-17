"""Look at, or empty, the PostgreSQL TEST database for the live tests.

The agent's own environment has no database driver (the agent never talks to the
database), so the live tests run this with the BACKEND's Python:

    uv run --project backend python agent/tests/db_probe.py leads
    uv run --project backend python agent/tests/db_probe.py reset

It reads TEST_DATABASE_URL from the environment and refuses any database whose name
does not end in "test". "leads" prints every saved lead with its customer as JSON;
"counts" prints how many customers and leads exist; "reset" empties both tables.
"""

import json
import os
import sys

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

QUERY = """
    SELECT c.full_name, c.email, c.phone, c.company_name, c.preferred_language,
           c.contact_consent, l.enquiry_type, l.interested_service, l.enquiry_notes,
           l.demo_requested, l.follow_up_requested, l.status, l.source,
           l.consent_recorded_at IS NOT NULL AS has_consent_time
    FROM leads l JOIN customers c ON c.id = l.customer_id
    ORDER BY l.created_at
"""


def main() -> int:
    url = os.environ.get("TEST_DATABASE_URL", "")
    name = conninfo_to_dict(url).get("dbname", "") if url else ""

    if not name.endswith("test"):
        print("refusing: TEST_DATABASE_URL must name a database ending in 'test'", file=sys.stderr)
        return 2

    command = sys.argv[1] if len(sys.argv) > 1 else ""

    with psycopg.connect(url, row_factory=dict_row, connect_timeout=5) as connection:
        if command == "leads":
            rows = connection.execute(QUERY).fetchall()
            print(json.dumps(rows, default=str, ensure_ascii=True))
        elif command == "counts":
            row = connection.execute(
                "SELECT (SELECT count(*) FROM customers) AS customers, "
                "(SELECT count(*) FROM leads) AS leads"
            ).fetchone()
            print(json.dumps(row))
        elif command == "reset":
            connection.execute("TRUNCATE leads, customers CASCADE")
            print("[]")
        else:
            print("usage: db_probe.py leads|counts|reset", file=sys.stderr)
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
