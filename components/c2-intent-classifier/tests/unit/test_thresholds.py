from pathlib import Path

import pytest

from c2.config import COMPONENT_ROOT, Thresholds


def test_repo_thresholds_file_loads():
    t = Thresholds.from_file(COMPONENT_ROOT / "configs" / "thresholds.yaml")
    assert t.similarity_review_threshold <= t.similarity_block_threshold
    assert abs(t.similarity_weight + t.classifier_weight - 1) < 1e-9


def test_missing_file_gives_defaults(tmp_path):
    assert Thresholds.from_file(tmp_path / "nope.yaml") == Thresholds()


def test_legacy_near_exact_key_maps_to_block_threshold(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("near_exact_threshold: 0.97\n")
    assert Thresholds.from_file(path).similarity_block_threshold == 0.97


def test_unknown_keys_are_ignored(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("baseline_classifier_only_threshold: 0.4\nsimilarity_block_threshold: 0.88\n")
    assert Thresholds.from_file(path).similarity_block_threshold == 0.88


@pytest.mark.parametrize(
    "kwargs",
    [
        {"similarity_review_threshold": 0.95, "similarity_block_threshold": 0.9},
        {"similarity_weight": 0.7, "classifier_weight": 0.7},
        {"ensemble_threshold": 1.5},
        {"top_k": 0},
    ],
)
def test_invalid_values_rejected(kwargs):
    with pytest.raises(ValueError):
        Thresholds(**kwargs)


def test_relative_paths_resolve_inside_component(monkeypatch):
    from c2.config import COMPONENT_ROOT, get_settings

    monkeypatch.setenv("C2_CHROMA_DIR", "./data/chroma")
    get_settings.cache_clear()
    try:
        assert get_settings().chroma_dir == (COMPONENT_ROOT / "data" / "chroma").resolve()
    finally:
        get_settings.cache_clear()


def test_config_imports_from_a_shallow_layout_like_the_docker_image(tmp_path):
    """Regression (2026-12-06): in the image C2 lives at /app and config crashed on import."""
    import shutil
    import subprocess
    import sys

    from c2.config import COMPONENT_ROOT, ancestor

    assert ancestor(Path("/app"), 2) == Path("/")
    app = tmp_path / "app"  # tmp_path is deep, so emulate /app by checking the helper above
    shutil.copytree(COMPONENT_ROOT / "src", app / "src")
    code = "import c2.config as c; print(c.REPO_ROOT, c.LOCAL_DEV_CHECKPOINT)"
    r = subprocess.run(
        [sys.executable, "-c", code],
        env={"PYTHONPATH": str(app / "src"), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert r.returncode == 0, r.stderr
