# Stage 2A Final Verification Report

**Branch:** `taas-journal` (`4d5c5c0`, branched from `main` at `cefcc6a334db62f0d76678af076db233bcebe158`)  
**Verification Verdict:** **ALL 10 CHECKS PASSED** (ready for review; Stage 2B not started).

---

## Check 1 — `tests/test_ml_split.py` Pytest Summary

Command: `pytest -v -ra tests/test_ml_split.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.10.11, pytest-8.4.2, pluggy-1.6.0 -- C:\Users\siri0\AppData\Local\Programs\Python\Python310\python.exe
cachedir: .pytest_cache
hypothesis profile 'default'
rootdir: C:\Users\siri0\capstone\fault-tolerant-multi-auv
plugins: anyio-4.9.0, dash-2.14.2, hypothesis-6.147.0, cov-7.0.0, typeguard-4.4.4
collecting ... collected 7 items

tests/test_ml_split.py::test_recording_ids_mutually_exclusive_and_retained PASSED [ 14%]
tests/test_ml_split.py::test_scaler_fitted_only_on_training_recordings PASSED [ 28%]
tests/test_ml_split.py::test_split_reproducible_with_fixed_seed PASSED   [ 42%]
tests/test_ml_split.py::test_official_test_folder_independent PASSED     [ 57%]
tests/test_ml_split.py::test_class_distributions_and_window_counts_consistent PASSED [ 71%]
tests/test_ml_split.py::test_single_pass_cnn_inference_populates_probs_and_features PASSED [ 85%]
tests/test_ml_split.py::test_main_simulation_single_pass_inference_and_regression PASSED [100%]

============================= 7 passed in 21.15s ==============================
```

---

## Check 2 — Existing Adversarial Regression Tests

Command: `pytest -v -ra run_adversarial_test.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.10.11, pytest-8.4.2, pluggy-1.6.0 -- C:\Users\siri0\AppData\Local\Programs\Python\Python310\python.exe
cachedir: .pytest_cache
hypothesis profile 'default'
rootdir: C:\Users\siri0\capstone\fault-tolerant-multi-auv
plugins: anyio-4.9.0, dash-2.14.2, hypothesis-6.147.0, cov-7.0.0, typeguard-4.4.4
collecting ... collected 2 items

run_adversarial_test.py::test_regression PASSED                          [ 50%]
run_adversarial_test.py::test_byzantine PASSED                           [100%]

============================== warnings summary ===============================
run_adversarial_test.py::test_regression
  C:\Users\siri0\AppData\Local\Programs\Python\Python310\lib\site-packages\_pytest\python.py:161: PytestReturnNotNoneWarning: Test functions should return None, but run_adversarial_test.py::test_regression returned <class 'dict'>.
  Did you mean to use `assert` instead of `return`?
  See https://docs.pytest.org/en/stable/how-to/assert.html#return-not-none for more information.
    warnings.warn(

======================== 2 passed, 1 warning in 9.37s =========================
```

---

## Check 3 — Mutual Exclusivity of Recording IDs Across Splits

Verified directly from `artifacts/taas/split_metadata.json` (`preprocess.py:130-217`):
- Counts: `train = 685`, `val = 147`, `internal_test = 148`, `sum = 980`
- Set intersections: `|train ∩ val| = 0`, `|train ∩ internal_test| = 0`, `|val ∩ internal_test| = 0`
- Window provenance: verified in `test_recording_ids_mutually_exclusive_and_retained` (`rec_train`, `rec_val`, `rec_test` are strict disjoint subsets of their respective recording splits).

---

## Check 4 — Official Held-Out Test Folder (`Dataset/Dataset/test`) Independence

- `Dataset/Dataset/test` contains **245** CSV files (`3,694` windows).
- MD5 file-content intersection between all `980` files in `Dataset/Dataset/train` and all `245` files in `Dataset/Dataset/test`: **`0`** (`tr_hashes & off_hashes == ∅`).
- `preprocess.prepare_recording_datasets()` reads exclusively from `config.DATASET_PATH` (`Dataset/Dataset/train`).
- Model selection (`best_epoch = 6`) used strictly `val_loss = 0.5144` on the `147`-recording validation split; `load_official_test_dataset()` (`preprocess.py:276-298`) was called only once post-training in `train.py:173` for final reporting (`81.32%`, `3,004/3,694`).

---

## Check 5 — Training-Only Scaler Fitting

Verified against `artifacts/taas/scaler_taas.pkl` (`preprocess.py:219-225`):
- `max |scaler_taas['mean'] - train_only_mean| = 0.00e+00`
- `max |scaler_taas['std'] - train_only_std| = 0.00e+00`
- `max |scaler_taas['mean'] - all_980_recordings_mean| = 1.43e-01`
- Confirmed `test_scaler_fitted_only_on_training_recordings` passes.

---

## Check 6 — Single-Pass CNN Inference Consolidation

**Relevant code locations:**
- `simulation.py:292-316` (`AMV.infer_fault_window`): executes `logits, features = classifier(x, return_features=True)` **once**, caching `self._last_fault_probs` `(5,)` and `self._last_fault_features` `(128,)`.
- `simulation.py:318-346` (`AMV.update_fault_state`): calls `self.infer_fault_window(...)` once, assigns `self.fault_state`, preserves depth-coupled escalation RNG semantics, and updates `self.declared_fault_state`.
- `main.py:472-500`: normal update path calls `amv.update_fault_state(...)` (`line 483`) and reuses cached `_probs = getattr(amv, "_last_fault_probs", None)` / `_feats = getattr(amv, "_last_fault_features", None)` (`lines 496-497`) for open-set distance and `confidence_log` without calling `classifier(...)` or `classifier.extract_features(...)` again. (Stress override branches at `lines 477, 481` call `amv.infer_fault_window(...)` once because `update_fault_state` is skipped there.)

**Spy test verification (`tests/test_ml_split.py`):**
- `test_single_pass_cnn_inference_populates_probs_and_features`: `forward_calls == 1`, `extract_calls == 1` (invoked internally inside `FaultClassifier.forward`), PASSED.
- `test_main_simulation_single_pass_inference_and_regression`: 60-timestep nominal run (`t=50` and `t=60` fault intervals across 5 AMVs) recorded **`forward_calls == 10`** (1 per AMV per interval, reduced from 30 previously), PASSED.

---

## Check 7 — Preserved SmartCom Artifacts (Unchanged SHA256 Hashes)

| File | Size (bytes) | SHA256 |
|---|---:|---|
| `fault_classifier_best.pt` | 152,253 | `51362A9C341314A00C09700A4F641FEC18B062B0DD01FC029CCAFA6A2A2A1BFD` |
| `scaler.pkl` | 250 | `96E3F261436178ABD3CA6741EBF210556292B0FDDAB71B164D94D3DD03300062` |
| `openset_params.pkl` | 659,151 | `C993339745CC29B4890D26B22533D4CE3400BAAA02C27A6F786E3521B024C31C` |

---

## Check 8 — New TAAS Model Artifacts & Split Metadata

All 8 files exist under `artifacts/taas/` and loaded cleanly:
- `artifacts/taas/fault_classifier_taas.pt` (`152,253` bytes; `18` state_dict keys)
- `artifacts/taas/scaler_taas.pkl` (`250` bytes)
- `artifacts/taas/split_metadata.json` (`49,747` bytes)
- `artifacts/taas/cnn_eval_log.json` (`7,098` bytes; `best_epoch = 6`)
- `artifacts/taas/loss_curves_taas.png` (`56,349` bytes)
- `artifacts/taas/confusion_matrix_val_taas.png` (`81,649` bytes)
- `artifacts/taas/confusion_matrix_internal_test_taas.png` (`87,703` bytes)
- `artifacts/taas/confusion_matrix_official_test_taas.png` (`84,595` bytes)

---

## Check 9 — Git Branch, Latest Commit & Working-Tree Status

- **Current branch:** `taas-journal` (`main` untouched at `cefcc6a`)
- **Latest commit on `taas-journal`:** `4d5c5c0` (`Stage 1: add repository assessment on taas-journal`)
- **Working tree:** Unstaged Stage 2A modifications and untracked Stage 2A artifacts/tests/reports (not yet committed on `taas-journal`; Stage 2B not started).

---

## Check 10 — Complete File Change Inventory

### Modified Tracked Source Files (5)
- `config.py`
- `preprocess.py`
- `train.py`
- `simulation.py`
- `main.py`

### Modified Side-Effect / Bytecode Files (15, generated by running Python/tests)
- `byz_simulation_run.log` (overwritten by `run_adversarial_test.py::test_byzantine`)
- `__pycache__/*.pyc` (`comms`, `config`, `consensus`, `main`, `model`, `openset`, `preprocess`, `simulation`, `symbolic_rules`, `visualize`)
- `security/__pycache__/*.pyc` (`__init__`, `byzantine`, `message_integrity`, `trust`)

### Added Untracked Files (11)
- `tests/test_ml_split.py`
- `TAAS_PROGRESS/STAGE_2A_ML_CORRECTION.md`
- `TAAS_PROGRESS/STAGE_2A_FINAL_VERIFICATION.md`
- `artifacts/taas/fault_classifier_taas.pt`
- `artifacts/taas/scaler_taas.pkl`
- `artifacts/taas/split_metadata.json`
- `artifacts/taas/cnn_eval_log.json`
- `artifacts/taas/loss_curves_taas.png`
- `artifacts/taas/confusion_matrix_val_taas.png`
- `artifacts/taas/confusion_matrix_internal_test_taas.png`
- `artifacts/taas/confusion_matrix_official_test_taas.png`

### Deleted Files (0)
- None.
