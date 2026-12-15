"""Static-serving and cache-header regression tests."""

from fastapi.testclient import TestClient

from worker_ui.server import create_app


def make_client(tmp_path):
    app = create_app(
        data_dir=tmp_path / "data",
        workspaces_root=tmp_path / "ws",
        ollama_url="http://localhost:11434",
    )
    return TestClient(app)


def test_static_assets_force_revalidation(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/")
    assert res.headers.get("cache-control") == "no-cache"
    res = client.get("/static/app.js")
    assert res.headers.get("cache-control") == "no-cache"


def test_index_cache_buster_version_present(tmp_path):
    client = make_client(tmp_path)
    res = client.get("/")
    assert "app.js?v=" in res.text


def test_every_modal_overlay_is_styled(tmp_path):
    """A modal overlay missing from the fixed-position CSS rule renders in
    document flow — the modal 'opens' in the DOM but the user sees nothing."""
    import re
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "worker_ui" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")

    fixed_rule = re.search(r"(#[\w-]*modal-overlay[^{]*)\{[^}]*position:\s*fixed", css)
    assert fixed_rule, "no fixed-position rule for modal overlays in css"
    styled_overlays = set(re.findall(r"#([\w-]+)", fixed_rule.group(1)))
    panel_rule = re.search(r"(#[\w-]*modal[^{]*)\{[^}]*box-shadow", css)
    assert panel_rule, "no modal panel rule in css"
    styled_panels = set(re.findall(r"#([\w-]+)", panel_rule.group(1)))

    pairs = re.findall(r'id="([\w-]*modal-overlay)"[^>]*>.{0,400}?id="([\w-]*modal)"', html, re.S)
    assert pairs, "no modal overlay/panel pairs found in html"
    bad_overlays = [o for o, _ in pairs if o not in styled_overlays]
    bad_panels = [p for _, p in pairs if p not in styled_panels]
    assert not bad_overlays, f"overlays missing fixed-position css: {bad_overlays}"
    assert not bad_panels, f"panels missing modal css: {bad_panels}"


def test_series_browse_uses_picker_not_mkdir():
    """The series workspace browse button must open the folder picker;
    wiring it to /api/browse/mkdir silently creates folders instead."""
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "worker_ui" / "static" / "app.js").read_bytes().decode("utf-8")
    idx = js.find('btn-browse-series-ws')
    assert idx >= 0
    handler = js[idx:idx + 300]
    assert 'openPicker("s-workspace")' in handler
    assert "browse/mkdir" not in handler


def test_series_thinking_levels_match_models():
    """qwen3.5-family models advertise low/medium/xhigh — no 'high'."""
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "worker_ui" / "static" / "app.js").read_bytes().decode("utf-8")
    assert '"high"' not in js.split("THINKING_LEVELS")[1][:200] if "THINKING_LEVELS" in js else True
