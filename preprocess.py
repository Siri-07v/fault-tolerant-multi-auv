"""
preprocess.py — Recording-level splitting, sliding-window generation, z-score
normalization (fit on training recordings only), and DataLoader creation.
"""
import json
import os
import pickle
import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split
import torch
from torch.utils.data import TensorDataset, DataLoader

import config


# ─── Helpers ────────────────────────────────────────────────────────────────────

def _load_recordings(dataset_path=None):
    """
    Walk all fault folders in `dataset_path`, load CSVs, extract sensor columns,
    and preserve deterministic recording IDs (`<folder>/<filename>`).
    """
    if dataset_path is None:
        dataset_path = config.DATASET_PATH

    recordings = []
    columns_printed = False

    for folder_name, (label_str, label_idx) in config.FAULT_LABEL_MAP.items():
        folder_path = os.path.join(dataset_path, folder_name)
        if not os.path.isdir(folder_path):
            print(f"[WARN] Folder not found: {folder_path}")
            continue
        csv_files = sorted(
            [f for f in os.listdir(folder_path) if f.endswith(".csv")]
        )
        for csv_file in csv_files:
            csv_path = os.path.join(folder_path, csv_file)
            df = pd.read_csv(csv_path)

            if not columns_printed:
                print(f"CSV column names: {list(df.columns)}")
                columns_printed = True

            sensor_data = df[config.SENSOR_COLUMNS].values.astype(np.float32)  # (T, 7)
            recordings.append({
                "recording_id": f"{folder_name}/{csv_file}",
                "path": csv_path,
                "label": int(label_idx),
                "label_name": label_str,
                "data": sensor_data,
            })

    print(f"Loaded {len(recordings)} CSV files from {dataset_path} across {len(config.FAULT_LABEL_MAP)} classes")
    return recordings


def _load_all_csvs():
    """Legacy helper returning parallel (frames, labels) lists from DATASET_PATH."""
    recs = _load_recordings(config.DATASET_PATH)
    return [r["data"] for r in recs], [r["label"] for r in recs]


def _apply_sliding_window_with_ids(recordings):
    """
    Produce sliding-window samples of shape (WINDOW_SIZE, 7) while retaining
    each window's source `recording_id`.
    """
    X_windows, y_windows, rec_ids = [], [], []
    for rec in recordings:
        sensor_data = rec["data"]
        label = rec["label"]
        rec_id = rec["recording_id"]
        T = sensor_data.shape[0]
        for start in range(0, T - config.WINDOW_SIZE + 1, config.STRIDE):
            window = sensor_data[start : start + config.WINDOW_SIZE]
            X_windows.append(window)
            y_windows.append(label)
            rec_ids.append(rec_id)
    if X_windows:
        X = np.array(X_windows, dtype=np.float32)
        y = np.array(y_windows, dtype=np.int64)
        rec_id_arr = np.array(rec_ids, dtype=object)
    else:
        X = np.empty((0, config.WINDOW_SIZE, len(config.SENSOR_COLUMNS)), dtype=np.float32)
        y = np.empty((0,), dtype=np.int64)
        rec_id_arr = np.empty((0,), dtype=object)
    return X, y, rec_id_arr


def _apply_sliding_window(frames, labels):
    """Legacy helper producing sliding-window samples from parallel lists."""
    pseudo = [
        {"recording_id": f"rec_{i}", "label": int(lbl), "data": frm}
        for i, (frm, lbl) in enumerate(zip(frames, labels))
    ]
    X, y, _ = _apply_sliding_window_with_ids(pseudo)
    print(f"Sliding window produced {X.shape[0]} samples of shape {X.shape[1:]}")
    return X, y


def _class_counts_dict(y):
    unique, counts = np.unique(y, return_counts=True)
    return {config.INDEX_TO_LABEL[int(c)]: int(cnt) for c, cnt in zip(unique, counts)}


def _print_class_distribution(y, split_name):
    unique, counts = np.unique(y, return_counts=True)
    print(f"\n{split_name} class distribution:")
    for cls_idx, cnt in zip(unique, counts):
        label_name = config.INDEX_TO_LABEL[int(cls_idx)]
        print(f"  {cls_idx} ({label_name}): {cnt}  ({100*cnt/len(y):.1f}%)")
    print(f"  Total: {len(y)}")


def _to_loader(X_arr, y_arr, batch_size, shuffle):
    X_t = torch.from_numpy(X_arr).permute(0, 2, 1)  # (N, 7, 50)
    y_t = torch.from_numpy(y_arr)
    return DataLoader(
        TensorDataset(X_t, y_t),
        batch_size=batch_size,
        shuffle=shuffle,
        drop_last=False,
    )


def split_recordings(recordings, train_split=None, val_split=None, test_split=None, seed=None):
    """
    Stratified split at the CSV recording level BEFORE sliding-window generation.
    Guarantees mutually exclusive recording IDs across train, val, and test.
    """
    if train_split is None:
        train_split = config.TRAIN_SPLIT
    if val_split is None:
        val_split = config.VAL_SPLIT
    if test_split is None:
        test_split = config.TEST_SPLIT
    if seed is None:
        seed = getattr(config, "ML_SPLIT_SEED", 42)

    indices = np.arange(len(recordings))
    rec_labels = np.array([r["label"] for r in recordings], dtype=np.int64)

    idx_train, idx_temp, _, y_temp = train_test_split(
        indices, rec_labels,
        test_size=(1.0 - train_split),
        random_state=seed,
        stratify=rec_labels,
    )
    relative_val = val_split / (val_split + test_split)
    idx_val, idx_test = train_test_split(
        idx_temp,
        test_size=(1.0 - relative_val),
        random_state=seed,
        stratify=y_temp,
    )

    train_recs = [recordings[i] for i in sorted(idx_train)]
    val_recs = [recordings[i] for i in sorted(idx_val)]
    test_recs = [recordings[i] for i in sorted(idx_test)]
    return train_recs, val_recs, test_recs


# ─── Public API ─────────────────────────────────────────────────────────────────

def prepare_recording_datasets(
    batch_size=None,
    seed=None,
    save_artifacts=True,
    scaler_path=None,
    split_metadata_path=None,
    dataset_path=None,
):
    """
    Leakage-free recording-level preprocessing pipeline:
      1. Load CSV recordings from DATASET_PATH (`Dataset/Dataset/train`)
      2. Stratified 70/15/15 split at the RECORDING level
      3. Sliding window segmentation inside each split (retaining recording_id)
      4. Z-score scaler fitted strictly on training windows
      5. Save TAAS scaler and split metadata JSON (never overwriting SmartCom scaler.pkl)
    Returns a dict with loaders, arrays, window recording IDs, scaler, and metadata.
    """
    if batch_size is None:
        batch_size = config.BATCH_SIZE
    if seed is None:
        seed = getattr(config, "ML_SPLIT_SEED", 42)
    if dataset_path is None:
        dataset_path = config.DATASET_PATH
    if scaler_path is None:
        scaler_path = getattr(config, "TAAS_SCALER_PATH", os.path.join("artifacts", "taas", "scaler_taas.pkl"))
    if split_metadata_path is None:
        split_metadata_path = getattr(config, "TAAS_SPLIT_METADATA_PATH", os.path.join("artifacts", "taas", "split_metadata.json"))

    recordings = _load_recordings(dataset_path)
    train_recs, val_recs, test_recs = split_recordings(recordings, seed=seed)

    X_train, y_train, rec_train = _apply_sliding_window_with_ids(train_recs)
    X_val, y_val, rec_val = _apply_sliding_window_with_ids(val_recs)
    X_test, y_test, rec_test = _apply_sliding_window_with_ids(test_recs)

    # Assert strict recording-level disjointness
    train_id_set = {r["recording_id"] for r in train_recs}
    val_id_set = {r["recording_id"] for r in val_recs}
    test_id_set = {r["recording_id"] for r in test_recs}
    assert train_id_set.isdisjoint(val_id_set), "Recording leakage between train and val!"
    assert train_id_set.isdisjoint(test_id_set), "Recording leakage between train and test!"
    assert val_id_set.isdisjoint(test_id_set), "Recording leakage between val and test!"

    _print_class_distribution(y_train, "Train (Recording-Level)")
    _print_class_distribution(y_val, "Validation (Recording-Level)")
    _print_class_distribution(y_test, "Internal Test (Recording-Level)")

    # Fit scaler strictly on training windows
    train_mean = X_train.mean(axis=(0, 1))
    train_std = X_train.std(axis=(0, 1))
    train_std[train_std < 1e-8] = 1.0

    X_train_norm = (X_train - train_mean) / train_std
    X_val_norm = (X_val - train_mean) / train_std
    X_test_norm = (X_test - train_mean) / train_std

    scaler = {"mean": train_mean, "std": train_std}

    metadata = {
        "split_mode": "recording",
        "seed": int(seed),
        "dataset_path": str(dataset_path),
        "window_size": int(config.WINDOW_SIZE),
        "stride": int(config.STRIDE),
        "train_recordings": sorted(train_id_set),
        "val_recordings": sorted(val_id_set),
        "internal_test_recordings": sorted(test_id_set),
        "recording_counts": {
            "train": len(train_id_set),
            "val": len(val_id_set),
            "internal_test": len(test_id_set),
        },
        "window_counts": {
            "train": int(len(X_train)),
            "val": int(len(X_val)),
            "internal_test": int(len(X_test)),
        },
        "class_distributions": {
            "train": _class_counts_dict(y_train),
            "val": _class_counts_dict(y_val),
            "internal_test": _class_counts_dict(y_test),
        },
        "scaler_mean": [float(v) for v in train_mean],
        "scaler_std": [float(v) for v in train_std],
    }

    if save_artifacts:
        os.makedirs(os.path.dirname(scaler_path) or ".", exist_ok=True)
        with open(scaler_path, "wb") as f:
            pickle.dump(scaler, f)
        print(f"\nTAAS Scaler saved to {scaler_path}")

        os.makedirs(os.path.dirname(split_metadata_path) or ".", exist_ok=True)
        with open(split_metadata_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2)
        print(f"Split metadata saved to {split_metadata_path}")

    return {
        "train_loader": _to_loader(X_train_norm, y_train, batch_size, shuffle=True),
        "val_loader": _to_loader(X_val_norm, y_val, batch_size, shuffle=False),
        "test_loader": _to_loader(X_test_norm, y_test, batch_size, shuffle=False),
        "X_train": X_train_norm,
        "y_train": y_train,
        "rec_train": rec_train,
        "X_val": X_val_norm,
        "y_val": y_val,
        "rec_val": rec_val,
        "X_test": X_test_norm,
        "y_test": y_test,
        "rec_test": rec_test,
        "scaler": scaler,
        "metadata": metadata,
    }


def load_official_test_dataset(scaler, batch_size=None, dataset_test_path=None):
    """
    Load and normalize the untouched official held-out test folder (`Dataset/Dataset/test`)
    using an already-fitted training `scaler` (no refitting).
    """
    if batch_size is None:
        batch_size = config.BATCH_SIZE
    if dataset_test_path is None:
        dataset_test_path = getattr(config, "DATASET_TEST_PATH", os.path.join("Dataset", "Dataset", "test"))

    test_recs = _load_recordings(dataset_test_path)
    X_off, y_off, rec_off = _apply_sliding_window_with_ids(test_recs)
    _print_class_distribution(y_off, "Official Held-Out Test (Dataset/test)")

    X_off_norm = (X_off - scaler["mean"]) / scaler["std"]
    return {
        "loader": _to_loader(X_off_norm, y_off, batch_size, shuffle=False),
        "X": X_off_norm,
        "y": y_off,
        "rec_ids": rec_off,
        "recordings": sorted({r["recording_id"] for r in test_recs}),
        "class_distribution": _class_counts_dict(y_off),
    }


def get_dataloaders(batch_size=None, split_mode=None, save_artifacts=False):
    """
    Return `(train_loader, val_loader, test_loader)`.
    Defaults to leakage-free recording-level splitting (`config.ML_SPLIT_MODE = 'recording'`).
    Legacy `'window_legacy'` mode is retained only for auditing/reproducing SmartCom.
    """
    if batch_size is None:
        batch_size = config.BATCH_SIZE
    if split_mode is None:
        split_mode = getattr(config, "ML_SPLIT_MODE", "recording")

    if split_mode == "recording":
        bundle = prepare_recording_datasets(
            batch_size=batch_size,
            save_artifacts=save_artifacts,
        )
        return bundle["train_loader"], bundle["val_loader"], bundle["test_loader"]

    # Legacy window-level split (deprecated; preserved strictly for SmartCom audit reproduction)
    frames, labels = _load_all_csvs()
    X, y = _apply_sliding_window(frames, labels)

    X_train, X_temp, y_train, y_temp = train_test_split(
        X, y, test_size=(1 - config.TRAIN_SPLIT),
        random_state=42, stratify=y,
    )
    relative_val = config.VAL_SPLIT / (config.VAL_SPLIT + config.TEST_SPLIT)
    X_val, X_test, y_val, y_test = train_test_split(
        X_temp, y_temp, test_size=(1 - relative_val),
        random_state=42, stratify=y_temp,
    )

    _print_class_distribution(y_train, "Train (Legacy Window-Level)")
    _print_class_distribution(y_val, "Validation (Legacy Window-Level)")
    _print_class_distribution(y_test, "Test (Legacy Window-Level)")

    train_mean = X_train.mean(axis=(0, 1))
    train_std = X_train.std(axis=(0, 1))
    train_std[train_std < 1e-8] = 1.0

    X_train = (X_train - train_mean) / train_std
    X_val = (X_val - train_mean) / train_std
    X_test = (X_test - train_mean) / train_std

    if save_artifacts:
        scaler = {"mean": train_mean, "std": train_std}
        with open(config.SCALER_PATH, "wb") as f:
            pickle.dump(scaler, f)
        print(f"\nLegacy Scaler saved to {config.SCALER_PATH}")

    return (
        _to_loader(X_train, y_train, batch_size, shuffle=True),
        _to_loader(X_val, y_val, batch_size, shuffle=False),
        _to_loader(X_test, y_test, batch_size, shuffle=False),
    )
