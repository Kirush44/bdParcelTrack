import argparse
import json
import os
import re
import sqlite3
from dataclasses import dataclass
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
        return {m.group(1): m.group(2).strip().rstrip(";") for m in pattern.finditer(text)}


class PlanCollector:
    def __init__(self, pg_cfg: PostgresConfig, sqlite_cfg: SqliteConfig, out_dir: Path) -> None:
        if psycopg is None:
            raise RuntimeError("Установи psycopg: pip install 'psycopg[binary]'")
        self.pg_cfg = pg_cfg
        self.sqlite_cfg = sqlite_cfg
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def collect_sqlite(self, qid: str, sql: str, params: tuple, stage: str) -> None:
        explain_sql = f"EXPLAIN QUERY PLAN {sql.replace(':parcel_id', '?')}"
        with sqlite3.connect(self.sqlite_cfg.db_path) as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            rows = conn.execute(explain_sql, params).fetchall()
        lines = [f"{r[0]}|{r[1]}|{r[2]}|{r[3]}" for r in rows]
        target = self.out_dir / f"sqlite_{stage}_{qid}.txt"
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def collect_postgres(self, qid: str, sql: str, params: tuple, stage: str) -> None:
        explain_sql = f"EXPLAIN (ANALYZE, BUFFERS) {sql.replace(':parcel_id', '%s')}"
        conninfo = (
            f"host={self.pg_cfg.host} port={self.pg_cfg.port} "
            f"dbname={self.pg_cfg.dbname} user={self.pg_cfg.user} password={self.pg_cfg.password}"
        )
        with psycopg.connect(conninfo) as conn: #type: ignore
            with conn.cursor() as cur:
                cur.execute(explain_sql, params) #type: ignore
                lines = [row[0] for row in cur.fetchall()]
        target = self.out_dir / f"postgres_{stage}_{qid}.txt"
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def run(self, repo: QueryRepository, qids: list[str], heavy_parcel_id: int, stage: str) -> None:
        for qid in qids:
            sql = repo.queries[qid]
            params = (heavy_parcel_id,) if ":parcel_id" in sql else ()
            self.collect_postgres(qid, sql, params, stage)
            self.collect_sqlite(qid, sql, params, stage)
            print(f"Saved plans for {qid} ({stage})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=["before", "after"], required=True)
    parser.add_argument("--scale", choices=["small", "large"], default="large")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--db-dir", type=Path, default=Path("db"))
    parser.add_argument("--queries", type=Path, default=Path("sql/queries.sql"))
    parser.add_argument("--out", type=Path, default=Path("plans"))
    args = parser.parse_args()

    meta = json.loads((args.data_dir / args.scale / "meta.json").read_text(encoding="utf-8"))
    repo = QueryRepository(args.queries)
    collector = PlanCollector(
        PostgresConfig.from_env(),
        SqliteConfig(args.db_dir / f"{args.scale}.sqlite3"),
        args.out,
    )
    collector.run(repo, ["Q1", "Q2", "Q3", "Q4"], meta["heavy_parcel_id"], args.stage)