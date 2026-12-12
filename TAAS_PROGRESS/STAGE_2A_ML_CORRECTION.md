# Stage 2A: ML Correctness, Recording-Level Split & Single-Pass Inference

**Branch:** `taas-journal` (base commit `cefcc6a` + Stage 1 commit `4d5c5c0`)  
**Scope:** Stage 2A only — recording-level dataset splitting, leakage-prevention tests, single-pass CNN inference consolidation, honest retraining & evaluation, and preservation of SmartCom artifacts.

---

## 1. Original Leakage & Duplicate-Inference Problems

### 1.1 Overlapping-Window Data Leakage (`preprocess.py`)
In the SmartCom baseline (`preprocess.py` prior to Stage 2A), `_apply_sliding_window()` (`WINDOW_SIZE=50`, `STRIDE=10`, 80% temporal overlap) was applied to all 980 CSV recordings in `Dataset/Dataset/train` **before** `train_test_split`:
- Out of `14,743` total windows (`train=10,320`, `val=2,211`, `test=2,212`), **901/901 test recordings** and **882/882 validation recordings** also contributed windows to `train`.
- **1,952 / 2,212 (88.25%)** test windows directly overlapped (40/50 shared samples) with an adjacent training window from the exact same CSV recording.
- Furthermore, the official `Dataset/Dataset/test` folder (`245` CSVs, `0` MD5 duplicates with `Dataset/Dataset/train`) was unused by `preprocess.py` and `train.py`.

### 1.2 Duplicate CNN Inference (`simulation.py` & `main.py`)
Inside `main.py` every `FAULT_UPDATE_INTERVAL = 10` timesteps, the exact same `(1, 7, 50)` sensor window was passed through the 1D-CNN **three times** per healthy AMV:
1. `amv.update_fault_state()` (`simulation.py`) called `classifier(x)` to get logits.
2. `main.py` re-ran `classifier(_x)` to compute softmax probabilities (`_probs`).
3. `main.py` ran `classifier.extract_features(_x)` a third time for the open-set detector.

---

## 2. Corrected Pipeline & Architectural Changes

### 2.1 Recording-Level Splitting (`preprocess.py`, `config.py`, `train.py`)
- **`split_recordings()` (`preprocess.py`):** Performs stratified 70/15/15 splitting (`seed = config.ML_SPLIT_SEED = 42`) strictly on the `980` CSV recording records **before** `_apply_sliding_window_with_ids()` generates windows (`WINDOW_SIZE=50`, `STRIDE=10` preserved).
- **Per-Window Provenance:** Every generated window retains its source `recording_id` (`"<ClassFolder>/<Filename>.csv"`) in `rec_train`, `rec_val`, `rec_test`, and `rec_ids`.
- **Train-Only Scaler:** Z-score mean and standard deviation are fitted strictly on `X_train` and applied to `X_val`, `X_test`, and the untouched official test folder via `load_official_test_dataset()` without refitting.
- **Reproducibility Metadata:** Recording lists, window counts, class distributions, and scaler parameters are saved to `artifacts/taas/split_metadata.json`.
- **Preserved SmartCom Artifacts (`config.py`):** SmartCom files (`fault_classifier_best.pt`, `scaler.pkl`, `openset_params.pkl`) remain completely untouched in the root directory. TAAS outputs are isolated under `artifacts/taas/` (`fault_classifier_taas.pt`, `scaler_taas.pkl`, `split_metadata.json`, `cnn_eval_log.json`, and plots). `config.USE_TAAS_MODEL = False` preserves SmartCom simulator/open-set parity until Stage 2F refits `OpenSetDetector` on the TAAS CNN feature space.

### 2.2 Single-Pass CNN Inference (`simulation.py`, `main.py`)
- Added `AMV.infer_fault_window(classifier, scaler, device)` in `simulation.py`, calling `classifier(x, return_features=True)` **once** per update cycle to obtain both logits/softmax probabilities (`_last_fault_probs`) and 128-dim GAP features (`_last_fault_features`).
- `AMV.update_fault_state()` calls `infer_fault_window()` and preserves exact fault-state assignment, depth-coupled escalation RNG ordering, and `declared_fault_state` semantics.
- `main.py` reuses `amv._last_fault_probs` and `amv._last_fault_features` for open-set distance calculation and `confidence_log` (calling `infer_fault_window()` directly only in `mass_fault`/`serving_fault_injection` override branches where `update_fault_state()` is skipped).

---

## 3. Training Configuration & Dataset Counts

- **Random Seed:** `42` (`random`, `numpy`, `torch`, `train_test_split`).
- **Model & Optimizer:** `FaultClassifier` (`Conv1d 7->64(k=5)->128(k=3)->GAP->FC 128->64->Dropout(0.3)->5`), inverse-frequency class-weighted `CrossEntropyLoss`, `Adam(lr=1e-3)`, `ReduceLROnPlateau(factor=0.5, patience=5)`, `EarlyStopping(patience=10)`, `batch_size=64`, CPU.
- **Training Convergence:** Stopped at **Epoch 16** (best checkpoint at **Epoch 6**, `best_val_loss = 0.5144`, `42 s` wall-clock).
- **Split Counts (Disjoint Recordings, Zero Overlap):**
  - **Train (`Dataset/train`, 70%):** `685` recordings -> `10,304` windows (`normal`: 1,568, `load_fault`: 2,249, `sensor_failure`: 2,233, `actuator_degraded_severe`: 2,084, `actuator_degraded_mild`: 2,170).
  - **Validation (`Dataset/train`, 15%):** `147` recordings -> `2,220` windows (`350 / 480 / 480 / 445 / 465`).
  - **Internal Recording-Split Test (`Dataset/train`, 15%):** `148` recordings -> `2,219` windows (`330 / 480 / 480 / 450 / 479`).
  - **Official Held-Out Test (`Dataset/test`, untouched by train/val/tuning):** `245` recordings -> `3,694` windows (`560 / 810 / 795 / 750 / 779`).

---

## 4. Evaluation Results (Old Leaked vs. Corrected Recording-Level)

| Evaluation Regime | Recordings | Windows | Accuracy | Macro Precision | Macro Recall | Macro F1 |
|---|---:|---:|---:|---:|---:|---:|
| *Old SmartCom Paper Claim (Leaked Window Split)* | 980 (shared) | 2,212 | 97.97% | 97.97% | 97.95% | 97.95% |
| *Old Saved Checkpoint (`fault_classifier_best.pt`, Leaked Split)* | 980 (shared) | 2,212 | 97.69% | 97.61% | 97.69% | 97.65% |
| *Old Checkpoint on Official `Dataset/test`* | 245 (unseen) | 3,694 | 82.35% | 82.45% | 82.09% | 82.22% |
| **TAAS CNN — Validation (Recording Split)** | **147** | **2,220** | **82.16%** | **81.90%** | **82.32%** | **82.04%** |
| **TAAS CNN — Internal Test (Recording Split)** | **148** | **2,219** | **78.37%** | **78.02%** | **79.00%** | **78.18%** |
| **TAAS CNN — Official Held-Out `Dataset/test`** | **245** | **3,694** | **81.32%** | **81.05%** | **81.46%** | **81.08%** |

### Class-Wise Performance (TAAS CNN on Untouched Official `Dataset/test`, $N=3,694$)
| Class | Precision | Recall | F1-Score | Support |
|---|---:|---:|---:|---:|
| `normal` | 0.7710 | 0.8536 | 0.8102 | 560 |
| `load_fault` | 0.9261 | 0.9123 | 0.9192 | 810 |
| `sensor_failure` | 0.7715 | 0.8453 | 0.8067 | 795 |
| `actuator_degraded_severe` | 0.8201 | 0.8147 | 0.8174 | 750 |
| `actuator_degraded_mild` | 0.7636 | 0.6470 | 0.7005 | 779 |

**Confusion Matrix — Official `Dataset/test` (rows=true, cols=pred):**
```text
[[478,  12,  38,  17,  15],
 [ 33, 739,  28,   3,   7],
 [ 23,  12, 672,  15,  73],
 [ 48,  15,  15, 611,  61],
 [ 38,  20, 118,  99, 504]]
```

**Confusion Matrix — Internal Recording-Split Test ($N=2,219$):**
```text
[[290,   2,   8,  20,  10],
 [ 23, 433,  19,   5,   0],
 [ 25,  11, 356,  16,  72],
 [ 38,   9,   4, 370,  29],
 [ 40,  10,  76,  63, 290]]
```

---

## 5. Preserved Artifacts & Logs
- **Preserved SmartCom files (SHA256 verified unchanged):**
  - `fault_classifier_best.pt`: `51362A9C341314A00C09700A4F641FEC18B062B0DD01FC029CCAFA6A2A2A1BFD`
  - `scaler.pkl`: `96E3F261436178ABD3CA6741EBF210556292B0FDDAB71B164D94D3DD03300062`
  - `openset_params.pkl`: `C993339745CC29B4890D26B22533D4CE3400BAAA02C27A6F786E3521B024C31C`
- **New TAAS Stage 2A artifacts:**
  - `artifacts/taas/fault_classifier_taas.pt`
  - `artifacts/taas/scaler_taas.pkl`
  - `artifacts/taas/split_metadata.json`
  - `artifacts/taas/cnn_eval_log.json`
  - `artifacts/taas/loss_curves_taas.png`, `confusion_matrix_val_taas.png`, `confusion_matrix_internal_test_taas.png`, `confusion_matrix_official_test_taas.png`

---

## 6. Verification Tests & Remaining Limitations
- **Executed tests:** `tests/test_ml_split.py` (recording exclusivity, window provenance, train-only scaler fit, seed reproducibility, `Dataset/test` MD5 independence, class/window count consistency, single-pass CNN call-count spy in `AMV` and `main.main()`) and `run_adversarial_test.py` (`--ignore=scratch`).
- **Remaining limitations:**
  1. True recording-level CNN generalization is **~78–81%** (with `actuator_degraded_mild` recall `60.5–64.7%` and confusion against `sensor_failure` / `actuator_degraded_severe`), confirming that safety rules must handle ~19–22% closed-set error in Stage 2F / Stage 3+.
  2. Open-set detector (`openset_params.pkl`) has **not** yet been refitted on `fault_classifier_taas.pt` (deferred to **Stage 2F** per roadmap); hence `config.USE_TAAS_MODEL` remains `False` for simulation defaults until Stage 2F.
