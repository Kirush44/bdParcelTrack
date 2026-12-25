import argparse
import csv
import os
import sqlite3
from abc import ABC
from dataclasses import dataclass
from pathlib import Path

try:
    import psycopg
except ImportError:
    psycopg = None


@dataclass
class SqliteConfig:
    db_path: Path

    def to_dict(self) -> dict:
        return {"db_path": str(self.db_path)}


@dataclass
class PostgresConfig:
    host: str
    port: int
    dbname: str
    user: str
    password: str

    @classmethod
    def from_env(cls) -> "PostgresConfig":
        return cls(
            host=os.getenv("PGHOST", "localhost"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "parceltrack"),
            user=os.getenv("PGUSER", "postgres"),
            password=os.getenv("PGPASSWORD", ""),
        )


class SchemaSql(ABC):
    SQLITE_DDL = """
    PRAGMA foreign_keys = ON;

    DROP TABLE IF EXISTS tracking_events;
    DROP TABLE IF EXISTS parcels;
    DROP TABLE IF EXISTS warehouses;
    DROP TABLE IF EXISTS customers;

    CREATE TABLE customers (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL
    );

    CREATE TABLE warehouses (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        city TEXT NOT NULL
    );

    CREATE TABLE parcels (
        id INTEGER PRIMARY KEY,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        status TEXT NOT NULL,
        weight_g INTEGER NOT NULL CHECK (weight_g > 0)
    );

    CREATE TABLE tracking_events (
        id INTEGER PRIMARY KEY,
        parcel_id INTEGER NOT NULL REFERENCES parcels(id),
        warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
        event_type TEXT NOT NULL,
        event_time TEXT NOT NULL
    );
    """

    POSTGRES_DDL = """
    DROP TABLE IF EXISTS tracking_events CASCADE;
    DROP TABLE IF EXISTS parcels CASCADE;
    DROP TABLE IF EXISTS warehouses CASCADE;
    DROP TABLE IF EXISTS customers CASCADE;

    CREATE TABLE customers (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL
    );

    CREATE TABLE warehouses (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        city TEXT NOT NULL
    );

    CREATE TABLE parcels (
        id INTEGER PRIMARY KEY,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        status TEXT NOT NULL,
        weight_g INTEGER NOT NULL CHECK (weight_g > 0)
    );

    CREATE TABLE tracking_events (
        id INTEGER PRIMARY KEY,
        parcel_id INTEGER NOT NULL REFERENCES parcels(id),
        warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
        event_type TEXT NOT NULL,
        event_time TIMESTAMP WITHOUT TIME ZONE NOT NULL
    );
    """


class CsvReader:
    @staticmethod
    def read_rows(csv_path: Path, converters: tuple) -> list[tuple]:
        rows: list[tuple] = []
        with csv_path.open("r", newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)  # пропуск заголовка
            for raw in reader:
                rows.append(tuple(fn(val) for fn, val in zip(converters, raw)))
        return rows


class SqliteLoader:
    def __init__(self, config: SqliteConfig, data_dir: Path) -> None:
        self.config = config
        self.data_dir = data_dir

    def load(self) -> None:
        self.config.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.config.db_path)
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.executescript(SchemaSql.SQLITE_DDL)

            tables = [
                ("customers.csv", "INSERT INTO customers VALUES (?, ?)", (int, str)),
                ("warehouses.csv", "INSERT INTO warehouses VALUES (?, ?, ?)", (int, str, str)),
                ("parcels.csv", "INSERT INTO parcels VALUES (?, ?, ?, ?)", (int, int, str, int)),
                (
                    "tracking_events.csv",
                    "INSERT INTO tracking_events VALUES (?, ?, ?, ?, ?)",
                    (int, int, int, str, str),
                ),
            ]

            for filename, sql, converters in tables:
                rows = CsvReader.read_rows(self.data_dir / filename, converters)
                conn.executemany(sql, rows)

            conn.commit()
            conn.execute("ANALYZE;")
            conn.commit()
        finally:
            conn.close()


class PostgresLoader:
    def __init__(self, config: PostgresConfig, data_dir: Path) -> None:
        self.config = config
        self.data_dir = data_dir

    def load(self) -> None:
        if psycopg is None:
            raise RuntimeError("СРОЧНО psycopg: pip install 'psycopg[binary]'")

        conninfo = (
            f"host={self.config.host} port={self.config.port} "
            f"dbname={self.config.dbname} user={self.config.user} password={self.config.password}"
        )
        with psycopg.connect(conninfo) as conn:
            with conn.cursor() as cur:
                cur.execute(SchemaSql.POSTGRES_DDL)

                tables = [
                    ("customers.csv", "COPY customers (id, name) FROM STDIN WITH (FORMAT csv, HEADER true)"),
                    ("warehouses.csv", "COPY warehouses (id, name, city) FROM STDIN WITH (FORMAT csv, HEADER true)"),
                    (
                        "parcels.csv",
                        "COPY parcels (id, customer_id, status, weight_g) FROM STDIN WITH (FORMAT csv, HEADER true)",
                    ),
                    (
                        "tracking_events.csv",
                        "COPY tracking_events (id, parcel_id, warehouse_id, event_type, event_time) "
                        "FROM STDIN WITH (FORMAT csv, HEADER true)",
                    ),
                ]

                for filename, copy_sql in tables:
                    csv_path = self.data_dir / filename
                    with cur.copy(copy_sql) as copy: #type: ignore[arg-type] для откоючения анализатора
                        with csv_path.open("r", encoding="utf-8") as f:
                            while chunk := f.read(65536):
                                copy.write(chunk)

                conn.commit()

            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("ANALYZE;")


class LoaderFactory:
    @staticmethod
    def create(target: str, data_dir: Path, db_dir: Path):
        match target:
            case "sqlite":
                return SqliteLoader(SqliteConfig(db_dir / f"{data_dir.name}.sqlite3"), data_dir)
            case "postgres":
                return PostgresLoader(PostgresConfig.from_env(), data_dir)
            case _:
                raise ValueError(f"Unknown target: {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["sqlite", "postgres", "both"], default="both")
    parser.add_argument("--scale", choices=["small", "large"], required=True)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--db-dir", type=Path, default=Path("db"))
    args = parser.parse_args()

    source_dir = args.data_dir / args.scale
    targets = ["sqlite", "postgres"] if args.target == "both" else [args.target]

    for target in targets:
        loader = LoaderFactory.create(target, source_dir, args.db_dir)
        loader.load()
        print(f"Loaded {args.scale} into {target}")