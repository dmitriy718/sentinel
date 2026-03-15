# YOLO Model Retraining Guide

## Overview

This guide walks you through fine-tuning the YOLOv8s model using false positive data collected by Sentinel, then deploying the improved model to your Jetson fleet.

## Prerequisites

- A machine with a GPU for training (your desktop with NVIDIA GPU, or a cloud instance)
- Python 3.10+
- Collected false positive data from deployed Sentinel devices

## Step 1: Export False Positive Data

On each Jetson device, export the collected false positives:

```bash
ssh jetson
cd /opt/sentinel
sudo -u sentinel /opt/sentinel/venv/bin/python scripts/export_false_positives.py \
  --output /mnt/sentinel-data/exports/fp_dataset
```

Then copy the dataset to your training machine:
```bash
scp -r jetson:/mnt/sentinel-data/exports/fp_dataset ./training_data/
```

## Step 2: Set Up Training Environment

On your training machine (desktop GPU or cloud):

```bash
# Create a training environment
python -m venv yolo_training
source yolo_training/bin/activate
pip install ultralytics

# Verify GPU
python -c "import torch; print(f'CUDA: {torch.cuda.is_available()}')"
```

## Step 3: Prepare the Training Dataset

The false positive export contains negative samples (frames where the model incorrectly detected objects). Merge these with the original COCO dataset:

```bash
# Download COCO subset for YOLO (person, vehicle classes)
yolo detect train data=coco128.yaml model=yolov8s.pt epochs=0  # downloads data

# Copy false positive images into the training set
cp training_data/fp_dataset/images/*.jpg datasets/coco128/images/train/
cp training_data/fp_dataset/labels/*.txt datasets/coco128/labels/train/

# The empty label files teach YOLO "nothing should be detected here"
```

For a custom dataset with your own annotations:

```yaml
# custom_dataset.yaml
path: ./datasets/sentinel
train: images/train
val: images/val

names:
  0: person
  1: bicycle
  2: car
  3: motorcycle
  5: bus
  7: truck
  24: backpack
  43: knife
```

## Step 4: Fine-Tune the Model

```bash
# Fine-tune YOLOv8s starting from the pre-trained weights
yolo detect train \
  data=custom_dataset.yaml \
  model=yolov8s.pt \
  epochs=50 \
  imgsz=640 \
  batch=16 \
  lr0=0.001 \
  name=sentinel_v2

# Results saved to runs/detect/sentinel_v2/
```

Key training parameters:
- `epochs=50` — Start with 50, increase if validation loss is still decreasing
- `lr0=0.001` — Lower learning rate for fine-tuning (default 0.01 is for training from scratch)
- `batch=16` — Adjust based on your GPU memory (8 for 8GB GPU, 32 for 24GB)
- `imgsz=640` — Must match what we use on the Jetson

## Step 5: Evaluate the New Model

```bash
# Run validation
yolo detect val \
  model=runs/detect/sentinel_v2/weights/best.pt \
  data=custom_dataset.yaml

# Compare with original
yolo detect val \
  model=yolov8s.pt \
  data=custom_dataset.yaml
```

Check the metrics:
- **mAP50** should be similar or better than the original
- **False positive rate** should be lower (the whole point of retraining)
- Look at `confusion_matrix.png` for per-class accuracy

## Step 6: Export and Deploy to Jetson

```bash
# Copy the new weights to the Jetson
scp runs/detect/sentinel_v2/weights/best.pt jetson:/mnt/sentinel-data/models/yolov8s_v2.pt

# On the Jetson: build the TensorRT engine
ssh jetson
cd /opt/sentinel
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from ultralytics import YOLO
model = YOLO('/mnt/sentinel-data/models/yolov8s_v2.pt')
model.export(format='engine', half=True, imgsz=640, device=0)
"

# Move the engine to the models directory
sudo -u sentinel mv /mnt/sentinel-data/models/yolov8s_v2.engine \
  /mnt/sentinel-data/models/yolov8s_v2_fp16.engine
```

## Step 7: A/B Test Before Switching

Use the built-in A/B testing framework to compare models side-by-side:

```bash
ssh jetson
cd /opt/sentinel
sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from sentinel.inference.ab_testing import ABTestRunner

runner = ABTestRunner(
    model_a_path='/mnt/sentinel-data/models/yolov8s_fp16.engine',
    model_b_path='/mnt/sentinel-data/models/yolov8s_v2_fp16.engine',
    every_n_frames=5,
)
runner.load_models()

import cv2
cap = cv2.VideoCapture(0, cv2.CAP_V4L2)
for i in range(100):
    ret, frame = cap.read()
    if ret:
        result = runner.process_frame(frame)
        if result:
            print(f'Frame {result[\"frame\"]}: A={result[\"model_a_count\"]}, B={result[\"model_b_count\"]}, matches={result[\"matches\"]}')
cap.release()

print()
print('Summary:')
import json
print(json.dumps(runner.get_summary(), indent=2))
runner.save_results()
"
```

## Step 8: Switch to the New Model

If the A/B test shows improvement:

```bash
# Update the config to use the new model
ssh jetson
sudo -u sentinel sed -i 's/yolov8s/yolov8s_v2/' /opt/sentinel/config/sentinel.yaml

# Restart the pipeline
sudo systemctl restart sentinel-inference
```

To rollback:
```bash
sudo -u sentinel sed -i 's/yolov8s_v2/yolov8s/' /opt/sentinel/config/sentinel.yaml
sudo systemctl restart sentinel-inference
```

## Step 9: Rolling Update Across Fleet

For updating multiple deployed devices:

```bash
# For each device in your fleet:
for DEVICE in jetson1 jetson2 jetson3; do
  echo "Updating $DEVICE..."

  # Copy new model
  scp yolov8s_v2.pt $DEVICE:/mnt/sentinel-data/models/

  # Build engine and restart (runs in background)
  ssh $DEVICE 'cd /opt/sentinel && \
    sudo -u sentinel /opt/sentinel/venv/bin/python -c "
from ultralytics import YOLO
m = YOLO(\"/mnt/sentinel-data/models/yolov8s_v2.pt\")
m.export(format=\"engine\", half=True, imgsz=640, device=0)
" && \
    sudo -u sentinel mv /mnt/sentinel-data/models/yolov8s_v2.engine \
      /mnt/sentinel-data/models/yolov8s_v2_fp16.engine && \
    sudo systemctl restart sentinel-inference'

  echo "$DEVICE updated"
done
```

## Tips

- **Start small:** Fine-tune on 50-100 false positive images first, evaluate, then collect more
- **Balance the dataset:** Don't let negative samples overwhelm positive ones (aim for ~20% negatives)
- **Test in staging:** Always A/B test on one device before rolling out to the fleet
- **Keep old models:** Never delete old engine files — you may need to rollback
- **Monitor after deploy:** Watch the false positive rate for a week after switching models
