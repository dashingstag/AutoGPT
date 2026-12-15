"""Persistence: worker configs in data/workers.json, event logs in
data/events/<worker-id>.jsonl. No database — plain JSON files."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from .schemas import CrewConfig, CrewStatus, Event, WorkerConfig, WorkerRunState, WorkerStatus
from .series import SeriesConfig


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "events").mkdir(exist_ok=True)
        self._lock = threading.Lock()
        self._configs: dict[str, WorkerConfig] = {}
        self._crews: dict[str, CrewConfig] = {}
        self._run_states: dict[str, WorkerRunState] = {}
        self._series: dict[str, SeriesConfig] = {}
        self._load()

    # ---------------------------------------------------------------- configs
    def _config_path(self) -> Path:
        return self.data_dir / "workers.json"

    def _crews_path(self) -> Path:
        return self.data_dir / "crews.json"

    def _run_states_path(self) -> Path:
        return self.data_dir / "worker_run_states.json"

    def _series_path(self) -> Path:
        return self.data_dir / "series.json"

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
        states_path = self._run_states_path()
        if states_path.exists():
            try:
                raw = json.loads(states_path.read_text(encoding="utf-8"))
                for item in raw.get("run_states", []):
                    state = WorkerRunState.model_validate(item)
                    if state.status in (WorkerStatus.RUNNING, WorkerStatus.WAITING_INPUT):
                        state.status = WorkerStatus.INTERRUPTED
                        state.error = "server stopped while the worker was running"
                    self._run_states[state.worker_id] = state
            except (json.JSONDecodeError, ValueError):
                backup = states_path.with_suffix(".corrupt.json")
                states_path.replace(backup)
        series_path = self._series_path()
        if series_path.exists():
            try:
                raw = json.loads(series_path.read_text(encoding="utf-8"))
                for item in raw.get("series", []):
                    cfg = SeriesConfig.model_validate(item)
                    if cfg.status == "running":
                        cfg.status = "interrupted"
                        cfg.error = "server stopped while the series was running"
                        cfg.stop_mode = ""
                    self._series[cfg.id] = cfg
            except (json.JSONDecodeError, ValueError):
                backup = series_path.with_suffix(".corrupt.json")
                series_path.replace(backup)
        self._backfill_run_states()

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
            self._run_states.pop(worker_id, None)
            self._save()
            self._save_run_states()

    def _save_series(self) -> None:
        path = self._series_path()
        payload = {"series": [c.model_dump(mode="json") for c in self._series.values()]}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)

    def list_series(self) -> list[SeriesConfig]:
        with self._lock:
            return sorted(self._series.values(), key=lambda c: c.created_at)

    def get_series(self, series_id: str) -> SeriesConfig | None:
        with self._lock:
            return self._series.get(series_id)

    def upsert_series(self, cfg: SeriesConfig) -> None:
        with self._lock:
            self._series[cfg.id] = cfg
            self._save_series()

    def delete_series(self, series_id: str) -> None:
        with self._lock:
            self._series.pop(series_id, None)
            self._save_series()

    # ---------------------------------------------------------------- run states
    def _save_run_states(self) -> None:
        path = self._run_states_path()
        payload = {
            "run_states": [s.model_dump(mode="json") for s in self._run_states.values()]
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)

    def get_run_state(self, worker_id: str) -> WorkerRunState | None:
        with self._lock:
            return self._run_states.get(worker_id)

    def upsert_run_state(self, state: WorkerRunState) -> None:
        with self._lock:
            self._run_states[state.worker_id] = state
            self._save_run_states()

    def _backfill_run_states(self) -> None:
        """Reconstruct last-run state for pre-existing workers from event logs."""
        changed = False
        terminal = {
            WorkerStatus.DONE,
            WorkerStatus.ERROR,
            WorkerStatus.STOPPED,
            WorkerStatus.INTERRUPTED,
        }
        for cfg in list(self._configs.values()):
            if cfg.id in self._run_states:
                continue
            events = self.read_events(cfg.id, limit=100000)
            if not events:
                continue
            state = WorkerRunState(worker_id=cfg.id)
            saw_status = False
            for ev in events:
                if ev.kind == "status":
                    try:
                        status = WorkerStatus(ev.status)
                    except ValueError:
                        continue
                    saw_status = True
                    if status == WorkerStatus.RUNNING and state.status not in (
                        WorkerStatus.RUNNING,
                        WorkerStatus.WAITING_INPUT,
                    ):
                        state.started_at = ev.ts
                        state.ended_at = None
                        state.result_summary = ""
                        state.error = ""
                    state.status = status
                    state.iteration = ev.iteration
                    state.error = ev.text if status == WorkerStatus.ERROR else state.error
                    if status in terminal:
                        state.ended_at = ev.ts
                    state.updated_at = ev.ts
                elif ev.kind == "done":
                    state.result_summary = ev.text
                elif ev.kind == "question":
                    state.pending_question = ev.text
                elif ev.kind == "answer":
                    state.pending_question = ""
            if not saw_status:
                continue
            if state.status in (WorkerStatus.RUNNING, WorkerStatus.WAITING_INPUT):
                state.status = WorkerStatus.INTERRUPTED
                state.error = "server stopped while the worker was running"
                state.ended_at = state.ended_at or events[-1].ts
                state.pending_question = ""
            self._run_states[cfg.id] = state
            changed = True
        if changed:
            self._save_run_states()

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
