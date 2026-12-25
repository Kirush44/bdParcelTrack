import argparse
import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

try:
    import psycopg
except ImportError:
    psycopg = None


@dataclass
class SqliteConfig:
    db_path: Path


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


class QueryRepository:
    def __init__(self, sql_file: Path) -> None:
        self.queries = self._parse(sql_file.read_text(encoding="utf-8"))

    @staticmethod
    def _parse(text: str) -> dict[str, str]:
        pattern = re.compile(r"--\s*(Q[1-8])\b[^\n]*\n(.*?)(?=(?:\n--\s*Q[1-8]\b)|\Z)", re.DOTALL)
        result: dict[str, str] = {}
        for match in pattern.finditer(text):
            qid = match.group(1)
            sql = match.group(2).strip().rstrip(";")
            result[qid] = sql
        if not result:
            raise ValueError("Не найдены блоки вида '-- Q1', '-- Q2' в sql/queries.sql")
        return result

    def for_sqlite(self, qid: str) -> str:
        return self.queries[qid].replace(":parcel_id", "?")

    def for_postgres(self, qid: str) -> str:
        return self.queries[qid].replace(":parcel_id", "%s")


class ResultNormalizer:
    @staticmethod
    def normalize_cell(value) -> str:
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        return str(value)

    @classmethod
    def normalize_rows(cls, rows: list[tuple], unordered: bool = False) -> list[tuple[str, ...]]:
        normalized = [tuple(cls.normalize_cell(c) for c in row) for row in rows]
        if unordered:
            normalized.sort()
        return normalized

    @staticmethod
    def checksum(rows: list[tuple[str, ...]]) -> str:
        payload = json.dumps(rows, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


class QueryRunner:
    def __init__(self, pg_cfg: PostgresConfig, sqlite_cfg: SqliteConfig) -> None:
        if psycopg is None:
            raise RuntimeError("Установи psycopg: pip install 'psycopg[binary]'")
        self.pg_cfg = pg_cfg
        self.sqlite_cfg = sqlite_cfg

    def fetch_sqlite(self, sql: str, params: tuple) -> list[tuple]:
        with sqlite3.connect(self.sqlite_cfg.db_path) as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            return conn.execute(sql, params).fetchall()

    def fetch_postgres(self, sql: str, params: tuple) -> list[tuple]:
        conninfo = (
            f"host={self.pg_cfg.host} port={self.pg_cfg.port} "
            f"dbname={self.pg_cfg.dbname} user={self.pg_cfg.user} password={self.pg_cfg.password}"
        )
        with psycopg.connect(conninfo) as conn, conn.cursor() as cur: #type: ignore
            cur.execute(sql, params) #type: ignore
            return cur.fetchall()


class Verifier:
    def __init__(self, repo: QueryRepository, runner: QueryRunner, heavy_parcel_id: int) -> None:
        self.repo = repo
        self.runner = runner
        self.heavy_parcel_id = heavy_parcel_id

    def verify_all(self, qids: list[str]) -> None:
        all_ok = True
        for qid in qids:
            params = (self.heavy_parcel_id,) if ":parcel_id" in self.repo.queries[qid] else ()
            unordered = qid == "Q2"

            pg_raw = self.runner.fetch_postgres(self.repo.for_postgres(qid), params)
            sq_raw = self.runner.fetch_sqlite(self.repo.for_sqlite(qid), params)

            pg_norm = ResultNormalizer.normalize_rows(pg_raw, unordered=unordered)
            sq_norm = ResultNormalizer.normalize_rows(sq_raw, unordered=unordered)

            pg_hash = ResultNormalizer.checksum(pg_norm)
            sq_hash = ResultNormalizer.checksum(sq_norm)
            matched = pg_norm == sq_norm

            status = "OK" if matched else "MISMATCH"
            print(f"[{status}] {qid}: rows={len(pg_norm)}, sha256={pg_hash[:12]}")
            if not matched:
                all_ok = False
                print(f"  PG hash: {pg_hash} (rows={len(pg_norm)})")
                print(f"  SQ hash: {sq_hash} (rows={len(sq_norm)})")

        if not all_ok:
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=["small", "large"], required=True)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--db-dir", type=Path, default=Path("db"))
    parser.add_argument("--queries", type=Path, default=Path("sql/queries.sql"))
    args = parser.parse_args()

    meta = json.loads((args.data_dir / args.scale / "meta.json").read_text(encoding="utf-8"))
    repo = QueryRepository(args.queries)
    runner = QueryRunner(
        PostgresConfig.from_env(),
        SqliteConfig(args.db_dir / f"{args.scale}.sqlite3"),
    )
    Verifier(repo, runner, meta["heavy_parcel_id"]).verify_all(["Q1", "Q2", "Q3", "Q4"])