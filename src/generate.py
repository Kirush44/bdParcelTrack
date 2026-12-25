import argparse
import csv
import json
import random
from abc import ABC
from datetime import UTC, datetime, timedelta
from pathlib import Path


class Events:
    def __init__(self, *kwargs: str) -> None:
        self.values = list(kwargs)

class Cities:
    def __init__(self, *kwargs: str) -> None:
        self.values = list(kwargs)

class Scales:
    def __init__(self, customers: int, warehouses:int, parcels:int, events: int) -> None:
        self.customers = customers
        self.warehouses = warehouses
        self.parcels = parcels
        self.events = events

    def toJSON(self):
        return {
            "customers": self.customers, 
            "warehouses": self.warehouses, 
            "parcels": self.parcels, 
            "events": self.events
        }

class Status:
    def __init__(self, code: int, name: str) -> None:
        self.code = code
        self.name = name

class Statuses:
    def __init__(self,*kwargs: Status) -> None:
        self.values = list(kwargs)

class ConfigStatuses(ABC):
    delivered = Status(0, "delivered")
    in_transit = Status(1, "in_transit")
    created = Status(2, "created")

    @staticmethod
    def values():
        Statuses(ConfigStatuses.delivered,ConfigStatuses.in_transit,ConfigStatuses.created)
    

class Config:
    def __init__(self,name:str, scale:Scales, seed:int, out_dir: Path, cities: Cities, events:Events):
        self.name = name
        self.scale = scale
        self.seed = seed
        self.out_dir = out_dir
        self.cities = cities
        self.events = events


    def generate(self) -> None:
        scale =  self.scale
        rng = random.Random(self.seed)
        self.out_dir.mkdir(parents=True, exist_ok=True)

        # customers
        customers = [(i, f"Customer {i}") for i in range(1, scale.customers + 1)]

        # warehouses
        warehouses = [
            (i, f"WH-{i:02d}", self.cities.values[(i - 1) % len(self.cities.values)])
            for i in range(1, scale.warehouses + 1)
        ]

        # parcels (75-90% delivered; часть оставим без событий)
        delivered_share = rng.uniform(0.78, 0.88)
        non_delivered = [ConfigStatuses.in_transit.name, ConfigStatuses.created.name]
        parcels = []
        delivered_count = 0
        for pid in range(1, scale.parcels + 1):
            cid = rng.randint(1, scale.customers)
            if rng.random() < delivered_share:
                status = ConfigStatuses.delivered.name
                delivered_count += 1
            else:
                status = rng.choice(non_delivered)
            weight_g = rng.randint(100, 25_000)
            parcels.append((pid, cid, status, weight_g))

        # tracking_events гарантируем посылку с 15-50 событиями + часть посылок без событий
        active_parcels = [p[0] for p in parcels if rng.random() > 0.15]
        heavy_parcel_id = active_parcels[0]
        heavy_events_count = rng.randint(20, 40)

        # Неравномерные веса складов (zipf-подобный перекос)
        wh_weights = [1.0 / (i ** 0.7) for i in range(1, scale.warehouses + 1)]

        base_time = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)
        span_seconds = 90 * 24 * 3600

        parcel_assignments = [heavy_parcel_id] * heavy_events_count
        remaining = scale.events - heavy_events_count
        for _ in range(remaining):
            # Неравномерное распределение по посылкам
            idx = int((rng.random() ** 2.2) * len(active_parcels))
            parcel_assignments.append(active_parcels[min(idx, len(active_parcels) - 1)])

        rng.shuffle(parcel_assignments)

        events = []
        for eid, pid in enumerate(parcel_assignments, start=1):
            wid = rng.choices(range(1, scale.warehouses + 1), weights=wh_weights, k=1)[0]
            etype = ConfigStatuses.delivered.name if pid == heavy_parcel_id and eid == heavy_events_count else rng.choice(self.events.values)
            dt = base_time + timedelta(seconds=rng.randint(0, span_seconds))
            events.append((eid, pid, wid, etype, dt.strftime("%Y-%m-%d %H:%M:%S")))

        # Запись CSV
        def write_csv(name: str, header: list[str], rows: list[tuple]) -> None:
            with (self.out_dir / name).open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(rows)

        write_csv("customers.csv", ["id", "name"], customers)
        write_csv("warehouses.csv", ["id", "name", "city"], warehouses)
        write_csv("parcels.csv", ["id", "customer_id", "status", "weight_g"], parcels)
        write_csv(
            "tracking_events.csv",
            ["id", "parcel_id", "warehouse_id", "event_type", "event_time"],
            events,
        )

        meta = {
            "name": self.name,
            "seed": self.seed,
            "counts": {
                "customers": len(customers),
                "warehouses": len(warehouses),
                "parcels": len(parcels),
                "tracking_events": len(events),
            },
            "delivered_ratio": round(delivered_count / len(parcels), 4),
            "heavy_parcel_id": heavy_parcel_id,
            "heavy_parcel_events": heavy_events_count,
        }
        (self.out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(json.dumps(meta, indent=2))







class ConfigScales(ABC):

    @staticmethod
    def small() -> Scales:
        return Scales(500,20,2000,10000)

    @staticmethod
    def large() -> Scales:
        return Scales(5000,20,20000,100000)

    @staticmethod
    def factory(s:str) -> Scales:
        match s:
            case "small": 
                return ConfigScales.small()
            case _:
                return ConfigScales.large()




if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=["small", "large"], required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=Path("data"))
    args = parser.parse_args()
    Config(
        name=args.scale,
        scale= ConfigScales.factory(args.scale), 
        seed=args.seed,
        out_dir=args.out / args.scale,
        cities= Cities("Moscow", "Saint Petersburg", "Kazan", "Novosibirsk", "Yekaterinburg"),
        events=Events("created", "arrived", "departed", "out_for_delivery", "delivered")
    ).generate()
