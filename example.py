"""Generate two small dumps without connecting to an existing database."""

from pathlib import Path

from pg_restore_check import temporary_cluster


def generate(directory):
    with temporary_cluster() as db:
        db.run("psql", "-c", """
            CREATE SEQUENCE order_ids;
            CREATE TABLE orders (id integer PRIMARY KEY, paid boolean NOT NULL);
            INSERT INTO orders VALUES (41, true), (42, true);
        """)
        for filename in ("paid.dump", "stale.dump"):
            with (directory / filename).open("xb") as file:
                file.write(db.run("pg_dump", "-Fc"))
            db.run("psql", "-c", "UPDATE orders SET paid = false WHERE id = 42")


if __name__ == "__main__":
    generate(Path.cwd())
