import hashlib
import os
import sys
from unittest.mock import patch

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import preprocess
from model import FaultClassifier
from simulation import AMV


def _file_md5(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def test_recording_ids_mutually_exclusive_and_retained():
    bundle = preprocess.prepare_recording_datasets(
        batch_size=32, seed=42, save_artifacts=False
    )
    meta = bundle["metadata"]
    tr_recs = set(meta["train_recordings"])
    va_recs = set(meta["val_recordings"])
    te_recs = set(meta["internal_test_recordings"])

    assert len(tr_recs) > 0 and len(va_recs) > 0 and len(te_recs) > 0
    assert tr_recs.isdisjoint(va_recs)
    assert tr_recs.isdisjoint(te_recs)
    assert va_recs.isdisjoint(te_recs)
    assert len(tr_recs) + len(va_recs) + len(te_recs) == 980

    # Every generated window retains its source recording ID
    assert len(bundle["rec_train"]) == len(bundle["X_train"]) == len(bundle["y_train"])
    assert len(bundle["rec_val"]) == len(bundle["X_val"]) == len(bundle["y_val"])
    assert len(bundle["rec_test"]) == len(bundle["X_test"]) == len(bundle["y_test"])

    win_tr_set = set(bundle["rec_train"].tolist())
    win_va_set = set(bundle["rec_val"].tolist())
    win_te_set = set(bundle["rec_test"].tolist())

    assert win_tr_set.issubset(tr_recs)
    assert win_va_set.issubset(va_recs)
    assert win_te_set.issubset(te_recs)
    assert win_tr_set.isdisjoint(win_va_set)
    assert win_tr_set.isdisjoint(win_te_set)
    assert win_va_set.isdisjoint(win_te_set)


def test_scaler_fitted_only_on_training_recordings():
    recs = preprocess._load_recordings(config.DATASET_PATH)
    tr_recs, va_recs, _ = preprocess.split_recordings(recs, seed=42)
    X_tr_raw, _, _ = preprocess._apply_sliding_window_with_ids(tr_recs)
    X_va_raw, _, _ = preprocess._apply_sliding_window_with_ids(va_recs)

    expected_mean = X_tr_raw.mean(axis=(0, 1))
    expected_std = X_tr_raw.std(axis=(0, 1))
    expected_std[expected_std < 1e-8] = 1.0

    bundle = preprocess.prepare_recording_datasets(
        batch_size=32, seed=42, save_artifacts=False
    )
    np.testing.assert_allclose(bundle["scaler"]["mean"], expected_mean, rtol=1e-5, atol=1e-6)
    np.testing.assert_allclose(bundle["scaler"]["std"], expected_std, rtol=1e-5, atol=1e-6)

    # Training windows should have zero mean and unit std (within float32 summation tolerance);
    # validation uses exact training stats
    np.testing.assert_allclose(bundle["X_train"].mean(axis=(0, 1)), np.zeros(7), atol=1e-3)
    np.testing.assert_allclose(bundle["X_train"].std(axis=(0, 1)), np.ones(7), atol=1e-3)
    np.testing.assert_allclose(
        bundle["X_val"], (X_va_raw - expected_mean) / expected_std, rtol=1e-5, atol=1e-6
    )


def test_split_reproducible_with_fixed_seed():
    b1 = preprocess.prepare_recording_datasets(batch_size=32, seed=42, save_artifacts=False)
    b2 = preprocess.prepare_recording_datasets(batch_size=32, seed=42, save_artifacts=False)

    assert b1["metadata"]["train_recordings"] == b2["metadata"]["train_recordings"]
    assert b1["metadata"]["val_recordings"] == b2["metadata"]["val_recordings"]
    assert b1["metadata"]["internal_test_recordings"] == b2["metadata"]["internal_test_recordings"]
    np.testing.assert_array_equal(b1["X_train"], b2["X_train"])
    np.testing.assert_array_equal(b1["y_test"], b2["y_test"])
    np.testing.assert_array_equal(b1["rec_test"], b2["rec_test"])


def test_official_test_folder_independent():
    bundle = preprocess.prepare_recording_datasets(batch_size=32, seed=42, save_artifacts=False)
    official = preprocess.load_official_test_dataset(bundle["scaler"], batch_size=32)

    train_split_recs = (
        set(bundle["metadata"]["train_recordings"])
        | set(bundle["metadata"]["val_recordings"])
        | set(bundle["metadata"]["internal_test_recordings"])
    )
    assert len(train_split_recs) == 980

    # Verify zero content overlap (MD5) between Dataset/train and Dataset/test
    train_hashes = {
        _file_md5(os.path.join(config.DATASET_PATH, rel))
        for rel in train_split_recs
    }
    official_hashes = {
        _file_md5(os.path.join(config.DATASET_TEST_PATH, rel))
        for rel in official["recordings"]
    }
    assert len(official["recordings"]) == 245
    assert train_hashes.isdisjoint(official_hashes)
    assert len(official["rec_ids"]) == len(official["X"]) == len(official["y"])


def test_class_distributions_and_window_counts_consistent():
    bundle = preprocess.prepare_recording_datasets(batch_size=32, seed=42, save_artifacts=False)
    meta = bundle["metadata"]

    for split_name, y_arr in [
        ("train", bundle["y_train"]),
        ("val", bundle["y_val"]),
        ("internal_test", bundle["y_test"]),
    ]:
        dist = meta["class_distributions"][split_name]
        assert set(dist.keys()) == set(config.LABEL_NAMES)
        assert sum(dist.values()) == meta["window_counts"][split_name] == len(y_arr)
        assert all(count > 0 for count in dist.values())


def test_single_pass_cnn_inference_populates_probs_and_features():
    model = FaultClassifier()
    model.eval()
    scaler = {"mean": np.zeros(7, dtype=np.float32), "std": np.ones(7, dtype=np.float32)}

    csv_path = os.path.join(config.DATASET_PATH, "Normal", sorted(os.listdir(os.path.join(config.DATASET_PATH, "Normal")))[0])
    amv = AMV(amv_id=0, position=(100.0, 100.0), energy=100.0, replay_csv_path=csv_path)
    for _ in range(config.WINDOW_SIZE):
        amv.push_sensor_reading()

    forward_calls = 0
    extract_calls = 0
    orig_forward = model.forward
    orig_extract = model.extract_features

    def spy_forward(x, return_features=False):
        nonlocal forward_calls
        forward_calls += 1
        return orig_forward(x, return_features=return_features)

    def spy_extract(x):
        nonlocal extract_calls
        extract_calls += 1
        return orig_extract(x)

    with patch.object(model, "forward", side_effect=spy_forward), \
         patch.object(model, "extract_features", side_effect=spy_extract):
        probs, feats = amv.update_fault_state(model, scaler, torch.device("cpu"))

    assert forward_calls == 1
    assert extract_calls == 1  # Called once internally by forward()
    assert probs.shape == (5,)
    assert np.isclose(probs.sum(), 1.0, atol=1e-5)
    assert feats.shape == (128,)
    assert np.allclose(amv._last_fault_probs, probs)
    assert np.allclose(amv._last_fault_features, feats)


def test_main_simulation_single_pass_inference_and_regression():
    import io
    import main
    import run_archiver

    orig_archiver = run_archiver.archive_run
    orig_viz = config.LIVE_VIZ_ENABLED
    orig_plots = config.SAVE_PLOTS
    orig_seed = config.FIXED_SEED
    orig_scen = config.STRESS_SCENARIO
    orig_mode = config.ALLOCATOR_MODE
    orig_steps = config.SIMULATION_TIMESTEPS

    forward_calls = 0
    orig_forward = FaultClassifier.forward

    def spy_forward(self, x, return_features=False):
        nonlocal forward_calls
        forward_calls += 1
        return orig_forward(self, x, return_features=return_features)

    run_archiver.archive_run = lambda *a, **k: None
    config.LIVE_VIZ_ENABLED = False
    config.SAVE_PLOTS = False
    config.FIXED_SEED = 42
    config.STRESS_SCENARIO = "none"
    config.ALLOCATOR_MODE = "auction"
    config.SIMULATION_TIMESTEPS = 60  # covers t=50 (first full 50-sample window) and t=60

    old_stdout = sys.stdout
    sys.stdout = io.StringIO()
    try:
        with patch.object(FaultClassifier, "forward", side_effect=spy_forward, autospec=True):
            res = main.main()
    finally:
        sys.stdout = old_stdout
        run_archiver.archive_run = orig_archiver
        config.LIVE_VIZ_ENABLED = orig_viz
        config.SAVE_PLOTS = orig_plots
        config.FIXED_SEED = orig_seed
        config.STRESS_SCENARIO = orig_scen
        config.ALLOCATOR_MODE = orig_mode
        config.SIMULATION_TIMESTEPS = orig_steps

    # At t=50 and t=60, 5 AMVs each run CNN once -> exactly 10 forward calls (previously 30)
    assert forward_calls == 10
    assert "tasks_completed_count" in res
    for amv in res["amvs"]:
        assert getattr(amv, "_last_fault_probs", None) is not None
        assert getattr(amv, "_last_fault_features", None) is not None
