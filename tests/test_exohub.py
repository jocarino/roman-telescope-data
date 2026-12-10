"""exohub: stable preview ports per worktree, and a preview server that behaves like nginx."""

from __future__ import annotations

import http.server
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
    ports = exohub.assign_ports()
    assert len(ports) == 3 and len(set(ports.values())) == 3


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
