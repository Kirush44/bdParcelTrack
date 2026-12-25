import argparse
import csv
import json
import os
import re
import sqlite3
import statistics
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

try:
    import psycopg
    from psycopg import sql as pg_sql
except ImportError:
    psycopg = None
    pg_sql = None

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
    def for_scale(cls, scale: str) -> "PostgresConfig":
        default_db = "parceltrack"
        return cls(
            host=os.getenv("PGHOST", "localhost"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", default_db),
            user=os.getenv("PGUSER", "postgres"),
            password=os.getenv("PGPASSWORD", ""),
        )




@dataclass
class BenchmarkSettings:
    scales: tuple[str, ...] = ("small", "large")
    qids: tuple[str, ...] = ("Q1", "Q2", "Q3", "Q4")
    warmup_runs: int = 2
    measured_runs: int = 7
    data_dir: Path = Path("data")
    db_dir: Path = Path("db")
    queries_file: Path = Path("sql/queries.sql")
    indexes_file: Path = Path("sql/indexes.sql")
    results_dir: Path = Path("results")


class SqlRepository:
    def __init__(self, queries_file: Path, indexes_file: Path):
        self.queries = self._parse_queries(queries_file.read_text(encoding="utf-8"))
        self.index_statements = self._parse_statements(indexes_file.read_text(encoding="utf-8"))

    @staticmethod
    def _parse_queries(text: str) -> dict[str, str]:
        pattern = re.compile(r"--\s*(Q[1-8])\b[^\n]*\n(.*?)(?=(?:\n--\s*Q[1-8]\b)|\Z)", re.DOTALL)
        parsed = {m.group(1): m.group(2).strip().rstrip(";") for m in pattern.finditer(text)}
        if not parsed:
            raise ValueError("Не найдены запросы вида '-- Q1' в sql/queries.sql")
        return parsed

    @staticmethod
    def _parse_statements(text: str) -> list[str]:
        cleaned = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("--")
        )
        return [stmt.strip() for stmt in cleaned.split(";") if stmt.strip()]

    def query_for(self, engine: str, qid: str) -> str:
        raw = self.queries[qid]
        return raw.replace(":parcel_id", "?" if engine == "sqlite" else "%s")
class DbSession(ABC):
    engine_name: str

    @abstractmethod
    def connect(self) -> None:
        ...

    @abstractmethod
    def close(self) -> None:
        ...

    @abstractmethod
    def measure_select(self, query: str, params: tuple) -> float:
        ...

    @abstractmethod
    def execute_ddl(self, statement: str) -> float:
        ...

    @abstractmethod
    def analyze(self) -> None:
        ...

class SqliteSession(DbSession):
    engine_name = "sqlite"

    def __init__(self, config: SqliteConfig) -> None:
        self.config = config
        self.conn: sqlite3.Connection | None = None

    def connect(self) -> None:
        self.conn = sqlite3.connect(self.config.db_path)
        self.conn.execute("PRAGMA foreign_keys = ON;")

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def measure_select(self, query: str, params: tuple) -> float:
        assert self.conn is not None
        t0 = time.perf_counter()
        cur = self.conn.execute(query, params)
        _ = cur.fetchall()
        t1 = time.perf_counter()
        return (t1 - t0) * 1000.0

    def execute_ddl(self, statement: str) -> float:
        assert self.conn is not None
        t0 = time.perf_counter()
        self.conn.execute(statement)
        self.conn.commit()
        t1 = time.perf_counter()
        return (t1 - t0) * 1000.0

    def analyze(self) -> None:
        assert self.conn is not None
        self.conn.execute("ANALYZE;")
        self.conn.commit()

class PostgresSession(DbSession):
    engine_name = "postgres"

    def __init__(self, config: PostgresConfig) -> None:
        self.config = config
        self.conn: psycopg.Connection | None = None #type:ignore

    def connect(self) -> None:
        conninfo = (
            f"host={self.config.host} port={self.config.port} "
            f"dbname={self.config.dbname} user={self.config.user} password={self.config.password}"
        )
        self.conn = psycopg.connect(conninfo) #type:ignore

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def measure_select(self, query: str, params: tuple) -> float:
        assert self.conn is not None and pg_sql is not None
        stmt = pg_sql.SQL(query)  # type: ignore[arg-type]
        t0 = time.perf_counter()
        with self.conn.cursor() as cur:
            cur.execute(stmt, params)
            _ = cur.fetchall()
        t1 = time.perf_counter()
        return (t1 - t0) * 1000.0

    def execute_ddl(self, statement: str) -> float:
        assert self.conn is not None and pg_sql is not None
        stmt = pg_sql.SQL(statement)  # type: ignore[arg-type]
        t0 = time.perf_counter()
        with self.conn.cursor() as cur:
            cur.execute(stmt)
        self.conn.commit()
        t1 = time.perf_counter()
        return (t1 - t0) * 1000.0

    def analyze(self) -> None:
        assert self.conn is not None
        prev = self.conn.autocommit
        self.conn.autocommit = True
        try:
            with self.conn.cursor() as cur:
                cur.execute("ANALYZE;")
        finally:
            self.conn.autocommit = prev




class BenchmarkRunner:
    def __init__(self, settings: BenchmarkSettings, repo: SqlRepository) -> None:
        self.settings = settings
        self.repo = repo
        self.raw_rows: list[dict] = []
        self.index_rows: list[dict] = []

    def _build_sessions(self, scale: str) -> list[DbSession]:
        return [
            SqliteSession(SqliteConfig(self.settings.db_dir / f"{scale}.sqlite3")),
            PostgresSession(PostgresConfig.for_scale(scale)),
        ]

    def _load_meta(self, scale: str) -> dict:
        meta_path = self.settings.data_dir / scale / "meta.json"
        return json.loads(meta_path.read_text(encoding="utf-8"))

    def _run_stage(self, session: DbSession, scale: str, meta: dict, stage: str) -> None:
        events_count = meta["counts"]["tracking_events"]
        heavy_id = meta["heavy_parcel_id"]

        for qid in self.settings.qids:
            sql_text = self.repo.query_for(session.engine_name, qid)
            params = (heavy_id,) if ":parcel_id" in self.repo.queries[qid] else ()

            for _ in range(self.settings.warmup_runs):
                session.measure_select(sql_text, params)

            for run_idx in range(1, self.settings.measured_runs + 1):
                elapsed_ms = session.measure_select(sql_text, params)
                self.raw_rows.append(
                    {
                        "engine": session.engine_name,
                        "scale": scale,
                        "events_count": events_count,
                        "stage": stage,
                        "query": qid,
                        "run": run_idx,
                        "elapsed_ms": round(elapsed_ms, 6),
                    }
                )

    def _apply_indexes(self, session: DbSession, scale: str, meta: dict) -> None:
        events_count = meta["counts"]["tracking_events"]
        for idx_num, stmt in enumerate(self.repo.index_statements, start=1):
            elapsed_ms = session.execute_ddl(stmt)
            self.index_rows.append(
                {
                    "engine": session.engine_name,
                    "scale": scale,
                    "events_count": events_count,
                    "index_num": idx_num,
                    "statement": " ".join(stmt.split()),
                    "create_ms": round(elapsed_ms, 4),
                }
            )
        session.analyze()

    def execute_all(self) -> None:
        for scale in self.settings.scales:
            meta = self._load_meta(scale)
            sessions = self._build_sessions(scale)
            for session in sessions:
                session.connect()
                try:
                    print(f"[{scale} | {session.engine_name}] Running stage: before")
                    self._run_stage(session, scale, meta, stage="before")

                    print(f"[{scale} | {session.engine_name}] Creating indexes + ANALYZE")
                    self._apply_indexes(session, scale, meta)

                    print(f"[{scale} | {session.engine_name}] Running stage: after")
                    self._run_stage(session, scale, meta, stage="after")
                finally:
                    session.close()

        self._save_outputs()

    def _save_outputs(self) -> None:
        out = self.settings.results_dir
        out.mkdir(parents=True, exist_ok=True)

        raw_path = out / "raw_measurements.csv"
        with raw_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["engine", "scale", "events_count", "stage", "query", "run", "elapsed_ms"],
            )
            writer.writeheader()
            writer.writerows(self.raw_rows)

        idx_path = out / "index_creation.csv"
        with idx_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["engine", "scale", "events_count", "index_num", "statement", "create_ms"],
            )
            writer.writeheader()
            writer.writerows(self.index_rows)

        self._write_summary(out / "summary.csv")
        print(f"Saved: {raw_path}, {idx_path}, {out / 'summary.csv'}")

    def _write_summary(self, summary_path: Path) -> None:
        grouped: dict[tuple[str, str, int, str, str], list[float]] = {}
        for row in self.raw_rows:
            key = (row["engine"], row["scale"], row["events_count"], row["query"], row["stage"])
            grouped.setdefault(key, []).append(row["elapsed_ms"])

        summary_rows: list[dict] = []
        for scale in self.settings.scales:
            events_count = self._load_meta(scale)["counts"]["tracking_events"]
            for engine in ("postgres", "sqlite"):
                for qid in self.settings.qids:
                    before_vals = grouped[(engine, scale, events_count, qid, "before")]
                    after_vals = grouped[(engine, scale, events_count, qid, "after")]
                    med_before = statistics.median(before_vals)
                    med_after = statistics.median(after_vals)
                    speedup = med_before / med_after if med_after > 0 else 0.0
                    summary_rows.append(
                        {
                            "engine": engine,
                            "scale": scale,
                            "events_count": events_count,
                            "query": qid,
                            "before_median_ms": round(med_before, 4),
                            "before_min_ms": round(min(before_vals), 4),
                            "before_max_ms": round(max(before_vals), 4),
                            "after_median_ms": round(med_after, 4),
                            "after_min_ms": round(min(after_vals), 4),
                            "after_max_ms": round(max(after_vals), 4),
                            "speedup": round(speedup, 3),
                        }
                    )

        with summary_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "engine",
                    "scale",
                    "events_count",
                    "query",
                    "before_median_ms",
                    "before_min_ms",
                    "before_max_ms",
                    "after_median_ms",
                    "after_min_ms",
                    "after_max_ms",
                    "speedup",
                ],
            )
            writer.writeheader()
            writer.writerows(summary_rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=["small", "large"], required=True)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--queries", type=Path, default=Path("sql/queries.sql"))
    parser.add_argument("--indexes", type=Path, default=Path("sql/indexes.sql"))
    parser.add_argument("--results-dir", type=Path, default=Path("results"))
    args = parser.parse_args()

    settings = BenchmarkSettings(
        scales=(args.scale,),
        warmup_runs=args.warmup,
        measured_runs=args.runs,
        queries_file=args.queries,
        indexes_file=args.indexes,
        results_dir=args.results_dir,
    )
    repo = SqlRepository(settings.queries_file, settings.indexes_file)
    BenchmarkRunner(settings, repo).execute_all()