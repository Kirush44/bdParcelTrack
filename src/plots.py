import argparse
import csv
import statistics
from dataclasses import dataclass
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np


@dataclass
class PlotConfig:
    raw_csv: Path
    index_csv: Path
    out_dir: Path
    dpi: int = 220

@dataclass
class MetricRecord:
    engine: str
    scale: str
    events_count: int
    query: str
    before_median: float
    after_median: float
    speedup: float

class BenchmarkAggregator:
    @staticmethod
    def load_metrics(raw_csv: Path) -> list[MetricRecord]:
        grouped: dict[tuple[str, str, int, str, str], list[float]] = {}
        with raw_csv.open("r", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    key = (
                    row["engine"],
                    row["scale"],
                    int(row["events_count"]),
                    row["query"],
                    row["stage"],
                )
                    grouped.setdefault(key, []).append(float(row["elapsed_ms"]))

        scales = sorted({k[1] for k in grouped}, key=lambda s: 0 if s == "small" else 1)
        engines = ["postgres", "sqlite"]
        queries = sorted({k[3] for k in grouped})

        records: list[MetricRecord] = []
        for scale in scales:
            events_count = next(k[2] for k in grouped if k[1] == scale)
            for engine in engines:
                for qid in queries:
                    b_vals = grouped.get((engine, scale, events_count, qid, "before"), [])
                    a_vals = grouped.get((engine, scale, events_count, qid, "after"), [])
                    if not b_vals or not a_vals:
                        continue
                    b_med = statistics.median(b_vals)
                    a_med = statistics.median(a_vals)
                    records.append(
                        MetricRecord(
                            engine=engine,
                            scale=scale,
                            events_count=events_count,
                            query=qid,
                            before_median=b_med,
                            after_median=a_med,
                            speedup=(b_med / a_med) if a_med > 0 else 0.0,
                        )
                    )
        return records

    @staticmethod
    def load_index_costs(index_csv: Path) -> list[dict]:
        if not index_csv.exists():
            return []
        with index_csv.open("r", encoding="utf-8") as f:
            return list(csv.DictReader(f))
class PlotBuilder:
    COLORS = {
        "postgres": "#2B5B84",
        "sqlite": "#E07A5F",
        "before": "#8D99AE",
        "after": "#2A9D8F",
    }

    def __init__(self, config: PlotConfig) -> None:
        self.config = config
        self.config.out_dir.mkdir(parents=True, exist_ok=True)
        plt.rcParams.update(
            {
                "font.sans-serif": ["DejaVu Sans", "Arial"],
                "axes.edgecolor": "#CCCCCC",
                "axes.linewidth": 0.8,
                "grid.color": "#E5E5E5",
                "grid.linestyle": "--",
                "grid.linewidth": 0.6,
            }
        )

    @staticmethod
    def _use_log_scale(values: list[float]) -> bool:
        positive = [v for v in values if v > 0]
        return len(positive) >= 2 and (max(positive) / min(positive)) >= 15.0

    @staticmethod
    def _annotate_bars(ax, bars) -> None:
        for bar in bars:
            h = bar.get_height()
            if h <= 0:
                continue
            label = f"{h:.2f}" if h < 10 else f"{h:.1f}"
            ax.annotate(
                label,
                xy=(bar.get_x() + bar.get_width() / 2, h),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=7.5,
                color="#222222",
            )

    def plot_engines_comparison(self, records: list[MetricRecord]) -> Path:
        """Графк 1 Сравнение PostgreSQL vs SQLite по всем обязательным запросам"""
        scales = sorted({r.scale for r in records}, key=lambda s: 0 if s == "small" else 1)
        queries = sorted({r.query for r in records})
        fig, axes = plt.subplots(1, len(scales), figsize=(12, 4.8), squeeze=False)

        for idx, scale in enumerate(scales):
            ax = axes[0][idx]
            sub = [r for r in records if r.scale == scale]
            events_cnt = sub[0].events_count

            pg_after = [next(r.after_median for r in sub if r.engine == "postgres" and r.query == q) for q in queries]
            sq_after = [next(r.after_median for r in sub if r.engine == "sqlite" and r.query == q) for q in queries]

            x = np.arange(len(queries))
            width = 0.36
            b1 = ax.bar(x - width / 2, pg_after, width, label="PostgreSQL (после индексов)", color=self.COLORS["postgres"])
            b2 = ax.bar(x + width / 2, sq_after, width, label="SQLite (после индексов)", color=self.COLORS["sqlite"])

            if self._use_log_scale(pg_after + sq_after):
                ax.set_yscale("log")
                ax.set_ylabel("Медианное время, мс (лог шкала)")
            else:
                ax.set_ylabel("Медианное время, мс")

            ax.set_title(f"Объём: {scale} ({events_cnt:,} событий)".replace(",", " "), fontsize=11, pad=10)
            ax.set_xticks(x)
            ax.set_xticklabels(queries)
            ax.grid(axis="y", zorder=0)
            ax.set_axisbelow(True)
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
            self._annotate_bars(ax, b1)
            self._annotate_bars(ax, b2)

        handles, labels = axes[0][0].get_legend_handles_labels()
        fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.5, 0.99))
        fig.suptitle("Сравнение СУБД PostgreSQL и SQLite по запросам Q1–Q4", fontsize=13, fontweight="bold", y=1.04)
        fig.tight_layout()

        out_path = self.config.out_dir / "01_engines_comparison.png"
        fig.savefig(out_path, dpi=self.config.dpi, bbox_inches="tight")
        plt.close(fig)
        return out_path

    def plot_index_impact(self, records: list[MetricRecord]) -> Path:
        """График 2 Влияние индексов (до / после) на двух объёмах"""
        scales = sorted({r.scale for r in records}, key=lambda s: 0 if s == "small" else 1)
        engines = ["postgres", "sqlite"]
        queries = sorted({r.query for r in records})

        fig, axes = plt.subplots(len(engines), len(scales), figsize=(12, 7.6), squeeze=False)

        for r_idx, engine in enumerate(engines):
            for c_idx, scale in enumerate(scales):
                ax = axes[r_idx][c_idx]
                sub = [r for r in records if r.engine == engine and r.scale == scale]
                events_cnt = sub[0].events_count

                before_vals = [next(r.before_median for r in sub if r.query == q) for q in queries]
                after_vals = [next(r.after_median for r in sub if r.query == q) for q in queries]

                x = np.arange(len(queries))
                width = 0.36
                b1 = ax.bar(x - width / 2, before_vals, width, label="До индексов (сценарий A)", color=self.COLORS["before"])
                b2 = ax.bar(x + width / 2, after_vals, width, label="После индексов (сценарий B)", color=self.COLORS["after"])

                if self._use_log_scale(before_vals + after_vals):
                    ax.set_yscale("log")
                    ax.set_ylabel("Медиана, мс (лог. шкала)")
                else:
                    ax.set_ylabel("Медиана, мс")

                title_engine = "PostgreSQL" if engine == "postgres" else "SQLite"
                ax.set_title(f"{title_engine} - {scale} ({events_cnt:,} событий)".replace(",", " "), fontsize=10.5, pad=8)
                ax.set_xticks(x)
                ax.set_xticklabels(queries)
                ax.grid(axis="y", zorder=0)
                ax.set_axisbelow(True)
                ax.spines["top"].set_visible(False)
                ax.spines["right"].set_visible(False)
                self._annotate_bars(ax, b1)
                self._annotate_bars(ax, b2)

        handles, labels = axes[0][0].get_legend_handles_labels()
        fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.5, 0.99))
        fig.suptitle("Влияние дополнительных индексов на время выполнения (до и после)", fontsize=13, fontweight="bold", y=1.03)
        fig.tight_layout()

        out_path = self.config.out_dir / "02_index_impact_scales.png"
        fig.savefig(out_path, dpi=self.config.dpi, bbox_inches="tight")
        plt.close(fig)
        return out_path

    def plot_speedup(self, records: list[MetricRecord]) -> Path:
        """3 коэффициент ускорения"""
        scales = sorted({r.scale for r in records}, key=lambda s: 0 if s == "small" else 1)
        queries = sorted({r.query for r in records})
        fig, axes = plt.subplots(1, len(scales), figsize=(12, 4.5), squeeze=False)

        for idx, scale in enumerate(scales):
            ax = axes[0][idx]
            sub = [r for r in records if r.scale == scale]
            events_cnt = sub[0].events_count

            pg_sp = [next(r.speedup for r in sub if r.engine == "postgres" and r.query == q) for q in queries]
            sq_sp = [next(r.speedup for r in sub if r.engine == "sqlite" and r.query == q) for q in queries]

            x = np.arange(len(queries))
            width = 0.36
            b1 = ax.bar(x - width / 2, pg_sp, width, label="PostgreSQL", color=self.COLORS["postgres"])
            b2 = ax.bar(x + width / 2, sq_sp, width, label="SQLite", color=self.COLORS["sqlite"])

            ax.axhline(1.0, color="#D62828", linestyle="--", linewidth=1.1, label="Порог 1.0x (без изменений)")
            if self._use_log_scale(pg_sp + sq_sp):
                ax.set_yscale("log")
                ax.set_ylabel("Ускорение, раз (логp шкала)")
            else:
                ax.set_ylabel("Ускорение, раз (медиана до / после)")

            ax.set_title(f"Объём: {scale} ({events_cnt:,} событий)".replace(",", " "), fontsize=11, pad=10)
            ax.set_xticks(x)
            ax.set_xticklabels(queries)
            ax.grid(axis="y", zorder=0)
            ax.set_axisbelow(True)
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
            self._annotate_bars(ax, b1)
            self._annotate_bars(ax, b2)

        handles, labels = axes[0][0].get_legend_handles_labels()
        fig.legend(handles, labels, loc="upper center", ncol=3, frameon=False, bbox_to_anchor=(0.5, 0.99))
        fig.suptitle("Ускорение запросов после создания индексов (>1 - быстрее, <1 - медленнее)", fontsize=12.5, fontweight="bold", y=1.04)
        fig.tight_layout()

        out_path = self.config.out_dir / "03_speedup_ratios.png"
        fig.savefig(out_path, dpi=self.config.dpi, bbox_inches="tight")
        plt.close(fig)
        return out_path

    def plot_index_creation(self, index_rows: list[dict]) -> Path | None:
        """ 4 Стоимость создания индексов """
        if not index_rows:
            return None

        grouped: dict[tuple[str, str], float] = {}
        for row in index_rows:
            key = (row["engine"], row["scale"])
            grouped[key] = grouped.get(key, 0.0) + float(row["create_ms"])

        scales = sorted({k[1] for k in grouped}, key=lambda s: 0 if s == "small" else 1)
        pg_vals = [grouped.get(("postgres", s), 0.0) for s in scales]
        sq_vals = [grouped.get(("sqlite", s), 0.0) for s in scales]

        fig, ax = plt.subplots(figsize=(7.5, 4.3))
        x = np.arange(len(scales))
        width = 0.34
        b1 = ax.bar(x - width / 2, pg_vals, width, label="PostgreSQL", color=self.COLORS["postgres"])
        b2 = ax.bar(x + width / 2, sq_vals, width, label="SQLite", color=self.COLORS["sqlite"])

        ax.set_ylabel("Суммарное время CREATE INDEX, мс")
        ax.set_title("Стоимость построения дополнительных индексов", fontsize=12, fontweight="bold", pad=12)
        ax.set_xticks(x)
        ax.set_xticklabels([f"{s}" for s in scales])
        ax.legend(frameon=False)
        ax.grid(axis="y", zorder=0)
        ax.set_axisbelow(True)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        self._annotate_bars(ax, b1)
        self._annotate_bars(ax, b2)
        fig.tight_layout()

        out_path = self.config.out_dir / "04_index_creation_cost.png"
        fig.savefig(out_path, dpi=self.config.dpi, bbox_inches="tight")
        plt.close(fig)
        return out_path

    
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path, default=Path("results/raw_measurements.csv"))
    parser.add_argument("--index-csv", type=Path, default=Path("results/index_creation.csv"))
    parser.add_argument("--out", type=Path, default=Path("report_assets/plots"))
    args = parser.parse_args()

    records = BenchmarkAggregator.load_metrics(args.raw)
    index_rows = BenchmarkAggregator.load_index_costs(args.index_csv)

    builder = PlotBuilder(PlotConfig(args.raw, args.index_csv, args.out))
    saved = [
        builder.plot_engines_comparison(records),
        builder.plot_index_impact(records),
        builder.plot_speedup(records),
    ]
    idx_plot = builder.plot_index_creation(index_rows)
    if idx_plot is not None:
        saved.append(idx_plot)

    for path in saved:
        print(f"Saved plot: {path}")