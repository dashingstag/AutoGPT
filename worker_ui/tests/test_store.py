"""Store round-trip tests."""

from pathlib import Path

from worker_ui.schemas import Event, WorkerConfig
from worker_ui.store import Store


def test_config_roundtrip(tmp_path: Path):
    store = Store(tmp_path)
    cfg = WorkerConfig(name="Testy", model="qwen3:8b", task="do things", max_iterations=7)
    store.upsert_config(cfg)

    reloaded = Store(tmp_path)
    got = reloaded.get_config(cfg.id)
    assert got is not None
    assert got.name == "Testy"
    assert got.max_iterations == 7
    assert got.model == "qwen3:8b"


def test_config_update_and_delete(tmp_path: Path):
    store = Store(tmp_path)
    cfg = WorkerConfig(name="A", model="m", task="t")
    store.upsert_config(cfg)
    cfg.name = "B"
    store.upsert_config(cfg)
    assert Store(tmp_path).get_config(cfg.id).name == "B"
    store.delete_config(cfg.id)
    assert Store(tmp_path).get_config(cfg.id) is None


def test_events_roundtrip_and_limit(tmp_path: Path):
    store = Store(tmp_path)
    for i in range(10):
        store.append_event(Event(worker_id="w1", kind="info", text=f"ev{i}"))
    events = store.read_events("w1")
    assert len(events) == 10
    assert events[0].text == "ev0"
    assert events[-1].text == "ev9"
    limited = store.read_events("w1", limit=3)
    assert [e.text for e in limited] == ["ev7", "ev8", "ev9"]


def test_token_events_not_persisted(tmp_path: Path):
    store = Store(tmp_path)
    store.append_event(Event(worker_id="w1", kind="token", text="x"))
    store.append_event(Event(worker_id="w1", kind="info", text="real"))
    events = store.read_events("w1")
    assert len(events) == 1
    assert events[0].kind == "info"


def test_corrupt_config_file_recovers(tmp_path: Path):
    (tmp_path / "workers.json").write_text("{not json", encoding="utf-8")
    store = Store(tmp_path)  # must not raise
    assert store.list_configs() == []
    assert (tmp_path / "workers.corrupt.json").exists()
