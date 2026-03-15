# Sentinel AI — Technical Reference

## How TensorRT Optimization Works

When you run `model.export(format="engine")`, here's what happens:

**Step 1: PyTorch → ONNX**
The YOLO model (a PyTorch neural network) is exported to ONNX format. ONNX is an open interchange format that represents the computation graph — every matrix multiplication, convolution, and activation function — as a portable graph of operations.

**Step 2: ONNX → TensorRT Engine**
TensorRT reads the ONNX graph and applies aggressive optimizations:

- **Layer fusion:** Combines multiple operations into one. For example, Conv → BatchNorm → ReLU (three separate GPU kernel launches) becomes a single fused kernel. This reduces memory transfers and kernel launch overhead.

- **Precision calibration:** Converts 32-bit floating point (FP32) weights and activations to FP16 or INT8. Half the bits = half the memory, double the throughput on GPU tensor cores.

- **Kernel auto-tuning:** TensorRT has a library of hundreds of GPU kernel implementations for each operation. It benchmarks each one on YOUR specific GPU (Orin Nano) and picks the fastest. This is why engine files are device-specific — an engine built on one GPU won't work on a different model.

- **Memory optimization:** Plans the entire inference execution to minimize GPU memory allocation and reuse buffers between layers.

- **Dynamic shape optimization:** Pre-compiles execution plans for specific input shapes (640x640 in our case) so there's zero overhead at runtime.

The result: a `.engine` file that's a fully optimized, GPU-native binary. On the Orin Nano, this typically gives a **3-5x speedup** over running the same model through PyTorch.

## FP32 vs FP16 vs INT8

These refer to the numerical precision used for model weights and computations:

### FP32 (32-bit floating point)
- **Range:** ±3.4 × 10³⁸ with 7 decimal digits of precision
- **Memory:** 4 bytes per value
- **Speed:** Baseline (1x)
- **Accuracy:** Maximum — this is what the model was originally trained in
- **Use when:** Training models, debugging accuracy issues

### FP16 (16-bit floating point)
- **Range:** ±65,504 with 3-4 decimal digits of precision
- **Memory:** 2 bytes per value (50% less than FP32)
- **Speed:** ~2x faster on GPUs with tensor cores (Orin Nano has these)
- **Accuracy:** Negligible loss for detection tasks — typically <0.5% mAP drop
- **Use when:** **This is our default.** Best balance of speed and accuracy for edge inference

### INT8 (8-bit integer)
- **Range:** -128 to 127 (or 0-255 unsigned)
- **Memory:** 1 byte per value (75% less than FP32)
- **Speed:** ~4x faster than FP32
- **Accuracy:** Noticeable loss (1-3% mAP) — requires careful calibration
- **Calibration needed:** You must run a representative dataset through the model to determine the optimal scaling factors that map FP32 ranges to INT8 ranges
- **Use when:** You need maximum FPS and can tolerate some accuracy loss, or when running 4+ camera streams

**Why we use FP16:** On the Orin Nano with 8GB shared memory, FP16 gives us 31.8 FPS on YOLOv8s — well above our 25 FPS target. The accuracy loss is negligible. INT8 would give ~40+ FPS but requires calibration data and has measurable accuracy impact for small objects.

## How Object Tracking Works

Our system uses a centroid-based tracker (with IoU matching). Here's the concept:

### The Problem
YOLO detects objects frame-by-frame. It tells you "there's a person at (x, y)" but it doesn't know if it's the SAME person as the previous frame. Without tracking:
- People counter would count the same person 30 times per second
- Loitering detection couldn't work (need to know how long ONE person stays)
- Alert dedup would be impossible

### How Tracking Works

**Frame 1:** YOLO detects 2 people. Tracker creates Track #1 and Track #2.

**Frame 2:** YOLO detects 2 people at slightly different positions. Tracker needs to match them:

1. **IoU matching:** Compute the overlap (Intersection over Union) between each detection's bounding box and each existing track's last known box. High overlap = same object.

2. **Assignment:** Greedily match detections to tracks by highest IoU. If IoU > threshold (0.3), it's a match. Update the track with the new position.

3. **New tracks:** Detections with no matching track (IoU too low with all existing tracks) create new tracks.

4. **Lost tracks:** Tracks with no matching detection for N seconds (2s default) are removed.

### ByteTrack (the algorithm in DeepStream)
ByteTrack improves on simple IoU matching by also considering LOW-confidence detections. The idea: even if YOLO is only 30% confident about a detection, if it overlaps with a known track, it's probably the same object temporarily occluded. This dramatically reduces track fragmentation.

### Track History
Each track maintains a history of positions. This enables:
- **Line crossing:** Did the centroid cross the entry line? In which direction?
- **Loitering:** Has this track been in the same zone for >60 seconds?
- **Speed estimation:** How fast is the object moving? (used for fight detection)

## Common Failure Modes & Troubleshooting

### 1. False Positives (detecting objects that aren't there)

**Symptoms:** Alerts fire for shadows, reflections, patterns on walls, TV screens showing people.

**Causes:**
- The model was trained on photos, not surveillance footage
- Unusual lighting creates patterns that resemble objects
- TV/monitors in frame show people that aren't physically present

**Fixes:**
- Raise confidence threshold (0.5 → 0.7)
- Use restricted zones to limit detection to areas where real objects appear
- Collect false positives and retrain (see Model Retraining Guide)
- Avoid pointing cameras at TV screens or reflective surfaces

### 2. False Negatives (missing real objects)

**Symptoms:** People walk through frame without being detected.

**Causes:**
- Camera too far away (people are tiny in the frame)
- Poor lighting (too dark, extreme backlight)
- Unusual angles (top-down view, extreme wide-angle)
- Confidence threshold too high

**Fixes:**
- Lower confidence threshold (0.5 → 0.3) — more detections but more false positives
- Improve lighting or camera positioning
- Use a higher resolution camera or crop to the area of interest
- Consider YOLOv8m (medium) if you have GPU headroom

### 3. Tracking Fragmentation (one person gets multiple track IDs)

**Symptoms:** People counter over-counts, same person triggers multiple alerts.

**Causes:**
- Object moves too fast between frames (IoU drops below threshold)
- Temporary occlusion (person walks behind a pole)
- Low FPS causes large position jumps between frames

**Fixes:**
- Lower IoU threshold (0.3 → 0.2) — more lenient matching
- Increase `max_disappeared` timeout (2s → 5s) — keep tracks alive longer
- Ensure pipeline is running at >15 FPS

### 4. GPU Thermal Throttling

**Symptoms:** FPS drops suddenly, GPU temperature reported >80°C.

**Causes:**
- Poor ventilation around the Jetson
- Ambient temperature too high
- Running multiple camera streams maxing out the GPU

**Fixes:**
- Ensure the Jetson has adequate airflow (not enclosed in a tight box)
- Add a small fan if in a warm environment
- The watchdog automatically reduces FPS when temperature exceeds thresholds
- Consider using YOLOv8n (nano) for less GPU load

### 5. Camera Frame Drops

**Symptoms:** Video feed is choppy, frames skip.

**Causes:**
- USB bandwidth saturation (multiple USB cameras)
- Camera resolution too high for the pipeline to keep up
- CPU bottleneck in frame decode

**Fixes:**
- Use one USB camera + one CSI camera (CSI bypasses USB bus)
- Reduce camera resolution to 720p if using 1080p
- Check CPU usage — if >80%, the bottleneck is decode, not inference

### 6. Memory Exhaustion

**Symptoms:** System becomes unresponsive, processes killed by OOM.

**Causes:**
- Pre-roll buffers consuming too much memory
- Memory leak in long-running pipeline
- Too many services running (GNOME desktop, Docker, etc.)

**Fixes:**
- Disable GNOME desktop for production: `sudo systemctl set-default multi-user.target`
- Disable Docker if not using it: `sudo systemctl disable docker`
- The watchdog monitors memory and restarts the pipeline if >90%
- Reduce pre-roll buffer duration (10s → 5s) to save ~15MB per camera
