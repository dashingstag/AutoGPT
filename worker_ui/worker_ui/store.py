"""Persistence: worker configs in data/workers.json, event logs in
data/events/<worker-id>.jsonl. No database — plain JSON files."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from .schemas import CrewConfig, CrewStatus, Event, WorkerConfig


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "events").mkdir(exist_ok=True)
        self._lock = threading.Lock()
        self._configs: dict[str, WorkerConfig] = {}
        self._crews: dict[str, CrewConfig] = {}
        self._load()

    # ---------------------------------------------------------------- configs
    def _config_path(self) -> Path:
        return self.data_dir / "workers.json"

    def _crews_path(self) -> Path:
        return self.data_dir / "crews.json"

    def _load(self) -> None:
        path = self._config_path()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                for item in raw.get("workers", []):
                    cfg = WorkerConfig.model_validate(item)
                    self._configs[cfg.id] = cfg
            except (json.JSONDecodeError, ValueError):
                backup = path.with_suffix(".corrupt.json")
                path.replace(backup)
        crews_path = self._crews_path()
        if crews_path.exists():
            try:
                raw = json.loads(crews_path.read_text(encoding="utf-8"))
                for item in raw.get("crews", []):
                    crew = CrewConfig.model_validate(item)
                    if crew.status == CrewStatus.RUNNING:
                        crew.status = CrewStatus.INTERRUPTED
                        crew.error = "server stopped while the crew was running"
                    self._crews[crew.id] = crew
            except (json.JSONDecodeError, ValueError):
                backup = crews_path.with_suffix(".corrupt.json")
                crews_path.replace(backup)

    def _save(self) -> None:
        path = self._config_path()
        payload = {
            "workers": [c.model_dump(mode="json") for c in self._configs.values()]
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _save_crews(self) -> None:
        path = self._crews_path()
        payload = {"crews": [c.model_dump(mode="json") for c in self._crews.values()]}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)

    def list_configs(self) -> list[WorkerConfig]:
        with self._lock:
            return sorted(self._configs.values(), key=lambda c: c.created_at)

    def get_config(self, worker_id: str) -> WorkerConfig | None:
        with self._lock:
            return self._configs.get(worker_id)

    def upsert_config(self, cfg: WorkerConfig) -> None:
        with self._lock:
            self._configs[cfg.id] = cfg
            self._save()

    def delete_config(self, worker_id: str) -> None:
        with self._lock:
            self._configs.pop(worker_id, None)
            self._save()

    # ---------------------------------------------------------------- crews
    def list_crews(self) -> list[CrewConfig]:
        with self._lock:
            return sorted(self._crews.values(), key=lambda c: c.created_at)

    def get_crew(self, crew_id: str) -> CrewConfig | None:
        with self._lock:
            return self._crews.get(crew_id)

    def upsert_crew(self, crew: CrewConfig) -> None:
        with self._lock:
            self._crews[crew.id] = crew
            self._save_crews()

    def delete_crew(self, crew_id: str) -> None:
        with self._lock:
            self._crews.pop(crew_id, None)
            self._save_crews()

    # ---------------------------------------------------------------- events
    def _events_path(self, worker_id: str) -> Path:
        return self.data_dir / "events" / f"{worker_id}.jsonl"

    def append_event(self, ev: Event) -> None:
        if ev.kind == "token":
            return  # ephemeral: broadcast only, never persisted
        line = ev.model_dump_json() + "\n"
        with self._lock:
            with self._events_path(ev.worker_id).open("a", encoding="utf-8") as f:
                f.write(line)

    def read_events(self, worker_id: str, limit: int = 500) -> list[Event]:
        path = self._events_path(worker_id)
        if not path.exists():
            return []
        events: list[Event] = []
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(Event.model_validate_json(line))
                except ValueError:
                    continue
        return events[-limit:]

    def clear_events(self, worker_id: str) -> None:
        path = self._events_path(worker_id)
        if path.exists():
            path.unlink()

    def delete_events(self, worker_id: str) -> None:
        self.clear_events(worker_id)
