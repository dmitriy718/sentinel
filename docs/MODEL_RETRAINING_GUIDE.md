# Sentinel Model Evaluation and Update Guide

Model training is a separate, controlled workflow. Sentinel does not retrain
itself when a user marks a false positive.

## 1. Define the acceptance test

Document target classes, camera conditions, minimum precision/recall, acceptable
latency, hardware profile, privacy basis, artifact origin, and rollback
criteria. Use a held-out dataset that represents day/night, weather, placement,
occlusion, and known hard negatives.

## 2. Prepare data safely

- Export only approved samples.
- Remove unrelated personal data and credentials.
- Keep train, validation, and test subjects/scenes separated.
- Version annotations and class mappings.
- Record dataset provenance, consent/authority, retention, and access.
- Never email raw customer footage or commit it to this repository.

## 3. Train outside production

Use an isolated, pinned training environment on appropriate hardware. Start
from an approved base artifact and retain the full command, dependency lock,
random seed, dataset revision, metrics, and produced SHA-256.

Do not install training frameworks into the compact production core image.

## 4. Evaluate

Compare the candidate against the currently deployed artifact on the unchanged
held-out set:

- per-class precision, recall, and confusion
- false positives by site condition
- small/occluded object performance
- inference latency distribution, not only an average
- peak RAM/VRAM and sustained temperature
- camera throughput and alert/clip behavior under burst load

Reject a model that improves one headline metric while causing an unacceptable
regression elsewhere.

## 5. Stage the portable artifact

Copy the candidate `.pt` file into the configured models directory under a new,
validated name. After independently verifying its source:

```bash
python scripts/download_models.py --model candidate_name --trust-existing \
  --source-url https://approved-model-registry.example/candidate_name.pt
```

This writes the required checksum and provenance record. Preserve the old
artifact and both sidecars. The source must be the verified registry or release
URL, not a guessed value.

## 6. Export target-specific acceleration

TensorRT engines must be exported on and for the target Jetson/runtime. Record
model, precision, input size, JetPack, CUDA, TensorRT, GPU, and checksum. INT8
also requires a representative calibration dataset.

Never distribute one device's engine as a universal artifact.

## 7. Commission and roll back

Run the candidate on a staging camera or controlled maintenance window. Verify
accuracy, camera reconnects, clips, event delivery, memory, storage, and
temperature. Update the site config only after acceptance.

Rollback restores the prior config and verified artifact. A rollback test is
part of release acceptance, not an emergency improvisation.
