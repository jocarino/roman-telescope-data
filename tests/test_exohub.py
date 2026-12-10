"""exohub: stable preview ports per worktree, and a preview server that behaves like nginx."""

from __future__ import annotations

import http.server
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tools import exohub


def test_main_has_its_fixed_port_and_branches_are_stable_and_in_the_pool():
    assert exohub.port_for("main", set()) == exohub.MAIN_PORT
    p = exohub.port_for("feat/x", set())
    assert p == exohub.port_for("feat/x", set())
    assert exohub.POOL_START <= p < exohub.POOL_START + exohub.POOL_SIZE


def test_a_hash_collision_probes_to_the_next_free_slot_and_wraps():
    p = exohub.port_for("feat/x", set())
    assert exohub.port_for("feat/x", {p}) == (
        exohub.POOL_START + (p - exohub.POOL_START + 1) % exohub.POOL_SIZE)
    last = exohub.POOL_START + exohub.POOL_SIZE - 1
    taken = set(range(p, last + 1)) - {exohub.POOL_START}
    assert exohub.port_for("feat/x", taken) == exohub.POOL_START


def test_two_detached_worktrees_get_different_ports(monkeypatch):
    """Both used to be keyed "detached", so they shared one port and the second serve failed."""
    porcelain = ("worktree /r\nHEAD a\nbranch refs/heads/main\n\n"
                 "worktree /w/one\nHEAD b\ndetached\n\n"
                 "worktree /w/two\nHEAD c\ndetached\n")
    monkeypatch.setattr(exohub, "_run",
                        lambda cmd, cwd=None: porcelain if "worktree" in cmd else "/r/.git\n")
    monkeypatch.setattr(exohub, "_port_store", lambda: Path("/nonexistent/exohub-ports.json"))
    ports = exohub.assign_ports()
    assert len(ports) == 3 and len(set(ports.values())) == 3


@pytest.fixture
def fake_trees(monkeypatch, tmp_path):
    """Worktrees we choose, and a port table in tmp instead of the real git dir."""
    store = tmp_path / "exohub-ports.json"
    monkeypatch.setattr(exohub, "_port_store", lambda: store)
    branches: list[str] = ["main"]
    # Same order the real worktrees() gives: main first, then the rest sorted by branch.
    monkeypatch.setattr(exohub, "worktrees", lambda: [
        exohub.Worktree(Path(f"/w/{b}"), b)
        for b in ["main", *sorted(b for b in branches if b != "main")]])
    return branches, store


def _colliding_pair() -> tuple[str, str]:
    """Two branch names that hash to the same slot, the later one sorting *first*."""
    seen: dict[int, str] = {}
    for i in range(10_000):
        name = f"feat/{i}"
        slot = exohub.port_for(name, set())
        if slot in seen:
            earlier, later = seen[slot], name
            if later < earlier:
                return earlier, later
        else:
            seen[slot] = name
    raise AssertionError("no collision found")


def test_a_new_colliding_branch_does_not_shift_an_existing_worktrees_port(fake_trees):
    """Ties used to resolve alphabetically, so a new branch sorting earlier stole the slot."""
    branches, store = fake_trees
    old, new = _colliding_pair()
    branches.append(old)
    before = exohub.assign_ports()[old]
    branches.append(new)
    after = exohub.assign_ports()
    assert after[old] == before
    assert after[new] != before and after["main"] == exohub.MAIN_PORT
    assert store.exists()


def test_a_removed_worktree_releases_its_port(fake_trees):
    branches, store = fake_trees
    old, new = _colliding_pair()
    branches += [old, new]
    exohub.assign_ports()
    branches.remove(old)
    exohub.assign_ports()
    assert old not in json.loads(store.read_text())


def test_serve_build_uses_the_project_venv_via_uv(monkeypatch):
    """Bare python3 has no jinja2, so `serve --build` crashed with ModuleNotFoundError."""
    monkeypatch.setattr(exohub, "which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    assert exohub.build_python() == ["uv", "run", "python"]
    monkeypatch.setattr(exohub, "which", lambda name: None)
    assert exohub.build_python() == [exohub.sys.executable or "python3"]


@pytest.fixture
def preview(tmp_path: Path):
    (tmp_path / "about.html").write_text("<html><body>about</body></html>")
    (tmp_path / "404.html").write_text("<html><body>cockpit 404</body></html>")
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), exohub.make_handler(tmp_path, "test-tree", 1234))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_clean_urls_serve_the_html_file_with_the_badge(preview):
    with urllib.request.urlopen(f"{preview}/about", timeout=5) as resp:
        body = resp.read().decode()
    assert "about" in body and "test-tree :1234" in body


def test_a_miss_returns_the_sites_own_404_page_with_a_404_status(preview):
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(f"{preview}/no-such-page", timeout=5)
    assert err.value.code == 404
    assert "cockpit 404" in err.value.read().decode()
