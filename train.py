"""
train.py — Leakage-free recording-level training pipeline:
class-weighted loss, early stopping, validation, internal & official test evaluation.
Saves TAAS artifacts separately under artifacts/taas/ without overwriting SmartCom files.
"""
import copy
import json
import os
import random
import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import classification_report, confusion_matrix
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import seaborn as sns

import config
from preprocess import prepare_recording_datasets, load_official_test_dataset
from model import FaultClassifier


def _set_seeds(seed: int):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def _compute_class_weights(loader):
    """Compute inverse-frequency class weights from a DataLoader."""
    all_labels = []
    for _, labels in loader:
        all_labels.append(labels)
    all_labels = torch.cat(all_labels)
    counts = torch.bincount(all_labels, minlength=5).float()
    weights = 1.0 / (counts + 1e-6)
    weights = weights / weights.sum() * len(weights)  # normalize
    return weights


def _evaluate_loader(model, loader, device, split_label):
    model.eval()
    all_preds, all_labels = [], []
    with torch.no_grad():
        for X_batch, y_batch in loader:
            X_batch = X_batch.to(device)
            logits = model(X_batch)
            preds = logits.argmax(dim=1).cpu()
            all_preds.append(preds)
            all_labels.append(y_batch)
    all_preds = torch.cat(all_preds).numpy()
    all_labels = torch.cat(all_labels).numpy()

    accuracy = float((all_preds == all_labels).mean())
    report_dict = classification_report(
        all_labels, all_preds,
        target_names=config.LABEL_NAMES, digits=4, output_dict=True,
    )
    report_text = classification_report(
        all_labels, all_preds,
        target_names=config.LABEL_NAMES, digits=4,
    )
    cm = confusion_matrix(all_labels, all_preds)
    print(f"\n[{split_label}] Accuracy: {accuracy:.4f} ({int((all_preds == all_labels).sum())}/{len(all_labels)})\n")
    print(report_text)
    print(f"[{split_label}] Confusion Matrix:\n{cm}\n")
    return {
        "accuracy": accuracy,
        "correct": int((all_preds == all_labels).sum()),
        "total": int(len(all_labels)),
        "classification_report": report_dict,
        "confusion_matrix": cm.tolist(),
    }


def _save_cm_plot(cm_list, title, out_path):
    cm = np.array(cm_list)
    fig, ax = plt.subplots(figsize=(8, 6))
    sns.heatmap(
        cm, annot=True, fmt="d", cmap="Blues",
        xticklabels=config.LABEL_NAMES,
        yticklabels=config.LABEL_NAMES, ax=ax,
    )
    ax.set_xlabel("Predicted")
    ax.set_ylabel("True")
    ax.set_title(title)
    plt.xticks(rotation=45, ha="right")
    fig.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"Saved {out_path}")


def train(seed=None):
    if seed is None:
        seed = getattr(config, "ML_SPLIT_SEED", 42)
    _set_seeds(seed)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"Using device: {device} | Seed: {seed}\n")

    artifacts_dir = getattr(config, "TAAS_ARTIFACTS_DIR", os.path.join("artifacts", "taas"))
    os.makedirs(artifacts_dir, exist_ok=True)
    model_out = getattr(config, "TAAS_MODEL_PATH", os.path.join(artifacts_dir, "fault_classifier_taas.pt"))
    eval_out = getattr(config, "TAAS_EVAL_LOG_PATH", os.path.join(artifacts_dir, "cnn_eval_log.json"))

    # ── Data (recording-level split, training-only scaler) ──────────────────
    bundle = prepare_recording_datasets(
        batch_size=config.BATCH_SIZE,
        seed=seed,
        save_artifacts=True,
    )
    train_loader = bundle["train_loader"]
    val_loader = bundle["val_loader"]
    internal_test_loader = bundle["test_loader"]
    scaler = bundle["scaler"]

    # ── Model & loss ────────────────────────────────────────────────────────
    model = FaultClassifier().to(device)
    class_weights = _compute_class_weights(train_loader).to(device)
    criterion = nn.CrossEntropyLoss(weight=class_weights)
    optimizer = torch.optim.Adam(model.parameters(), lr=config.LEARNING_RATE)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, mode="min", factor=0.5, patience=config.LR_SCHEDULER_PATIENCE,
    )

    # ── Training loop ───────────────────────────────────────────────────────
    best_val_loss = float("inf")
    best_epoch = 0
    best_state = None
    patience_counter = 0
    train_losses, val_losses = [], []

    for epoch in range(1, config.MAX_EPOCHS + 1):
        model.train()
        running_loss = 0.0
        for X_batch, y_batch in train_loader:
            X_batch, y_batch = X_batch.to(device), y_batch.to(device)
            optimizer.zero_grad()
            logits = model(X_batch)
            loss = criterion(logits, y_batch)
            loss.backward()
            optimizer.step()
            running_loss += loss.item() * X_batch.size(0)
        train_loss = running_loss / len(train_loader.dataset)
        train_losses.append(train_loss)

        model.eval()
        running_loss = 0.0
        with torch.no_grad():
            for X_batch, y_batch in val_loader:
                X_batch, y_batch = X_batch.to(device), y_batch.to(device)
                logits = model(X_batch)
                loss = criterion(logits, y_batch)
                running_loss += loss.item() * X_batch.size(0)
        val_loss = running_loss / len(val_loader.dataset)
        val_losses.append(val_loss)

        scheduler.step(val_loss)
        lr_now = optimizer.param_groups[0]["lr"]
        print(f"Epoch {epoch:3d}/{config.MAX_EPOCHS}  "
              f"train_loss={train_loss:.4f}  val_loss={val_loss:.4f}  lr={lr_now:.2e}")

        if val_loss < best_val_loss:
            best_val_loss = val_loss
            best_epoch = epoch
            best_state = copy.deepcopy(model.state_dict())
            patience_counter = 0
        else:
            patience_counter += 1
            if patience_counter >= config.EARLY_STOPPING_PATIENCE:
                print(f"\nEarly stopping at epoch {epoch} (best epoch: {best_epoch})")
                break

    model.load_state_dict(best_state)
    torch.save(best_state, model_out)
    print(f"\nBest TAAS model saved to {model_out}")

    # ── Evaluations (kept strictly separate) ────────────────────────────────
    val_eval = _evaluate_loader(model, val_loader, device, "Validation Split")
    internal_test_eval = _evaluate_loader(model, internal_test_loader, device, "Internal Recording-Split Test")

    official_bundle = load_official_test_dataset(scaler, batch_size=config.BATCH_SIZE)
    official_test_eval = _evaluate_loader(model, official_bundle["loader"], device, "Official Held-Out Dataset/test")

    # ── Plots (saved inside artifacts/taas/) ────────────────────────────────
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.plot(train_losses, label="Train Loss")
    ax.plot(val_losses, label="Validation Loss")
    ax.set_xlabel("Epoch")
    ax.set_ylabel("Loss")
    ax.set_title("TAAS 1D-CNN Training & Validation Loss (Recording-Level Split)")
    ax.legend()
    out_loss = os.path.join(artifacts_dir, "loss_curves_taas.png")
    fig.savefig(out_loss, dpi=150)
    plt.close(fig)
    print(f"Saved {out_loss}")

    _save_cm_plot(val_eval["confusion_matrix"], "Confusion Matrix — Validation (Recording Split)", os.path.join(artifacts_dir, "confusion_matrix_val_taas.png"))
    _save_cm_plot(internal_test_eval["confusion_matrix"], "Confusion Matrix — Internal Test (Recording Split)", os.path.join(artifacts_dir, "confusion_matrix_internal_test_taas.png"))
    _save_cm_plot(official_test_eval["confusion_matrix"], "Confusion Matrix — Official Dataset/test", os.path.join(artifacts_dir, "confusion_matrix_official_test_taas.png"))

    eval_payload = {
        "seed": int(seed),
        "split_mode": "recording",
        "hyperparameters": {
            "batch_size": int(config.BATCH_SIZE),
            "learning_rate": float(config.LEARNING_RATE),
            "max_epochs": int(config.MAX_EPOCHS),
            "early_stopping_patience": int(config.EARLY_STOPPING_PATIENCE),
            "lr_scheduler_patience": int(config.LR_SCHEDULER_PATIENCE),
            "window_size": int(config.WINDOW_SIZE),
            "stride": int(config.STRIDE),
            "best_epoch": int(best_epoch),
            "total_epochs_run": int(len(train_losses)),
            "best_val_loss": float(best_val_loss),
        },
        "checkpoint_path": model_out,
        "scaler_path": getattr(config, "TAAS_SCALER_PATH", ""),
        "split_metadata_path": getattr(config, "TAAS_SPLIT_METADATA_PATH", ""),
        "official_test_recordings_count": len(official_bundle["recordings"]),
        "official_test_class_distribution": official_bundle["class_distribution"],
        "evaluations": {
            "validation": val_eval,
            "internal_recording_test": internal_test_eval,
            "official_held_out_test": official_test_eval,
        },
    }
    with open(eval_out, "w", encoding="utf-8") as f:
        json.dump(eval_payload, f, indent=2)
    print(f"Saved evaluation log to {eval_out}")
    return eval_payload


if __name__ == "__main__":
    train()
