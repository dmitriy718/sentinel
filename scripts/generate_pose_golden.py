import json, sys, platform, subprocess, cv2, numpy as np
sys.path.insert(0, "/tmp/pkgs")
import onnxruntime as ort, rtmlib
from importlib.metadata import version
from ultralytics import YOLO
from rtmlib import RTMPose
pose = RTMPose("/work/end2end.onnx", model_input_size=(192, 256), backend="onnxruntime", device="cuda")
assert pose.session.get_providers()[0] == "CUDAExecutionProvider"
det = YOLO("yolo11n.pt").to("cuda")
out = {}; raw = {}
for name in ["pose_a", "pose_b", "pose_c"]:
    bgr = cv2.imread(f"/work/{name}.jpg"); rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    r = det(bgr, classes=[0], conf=0.4, device=0, verbose=False)[0]
    boxes = [[round(float(v), 2) for v in b] for b in r.boxes.xyxy.cpu().numpy()]
    kps, scores = pose(rgb, bboxes=boxes)
    kb, sb = pose(bgr, bboxes=boxes)
    # raw SimCC outputs + affine params per box, for GPU-free decode tests
    for i, b in enumerate(boxes):
        img, center, scale = pose.preprocess(rgb, b)
        outs = pose.inference(img)
        raw[f"{name}_{i}_x"] = outs[0]; raw[f"{name}_{i}_y"] = outs[1]
        raw[f"{name}_{i}_center"] = np.asarray(center); raw[f"{name}_{i}_scale"] = np.asarray(scale)
        from rtmlib.tools.pose_estimation.pre_processings import get_warp_matrix
        raw[f"{name}_{i}_warp"] = get_warp_matrix(np.asarray(center), np.asarray(scale), 0, (192, 256)).astype(np.float64)
        if name == "pose_a":  # full normalized input tensor (HWC float32) for an exact preprocessing check in CI
            raw[f"{name}_{i}_input"] = img.astype(np.float32)
    out[name] = {"boxes": boxes, "keypoints": np.asarray(kps).round(3).tolist(), "scores": np.asarray(scores).round(4).tolist(),
                 "bgr_mean_abs_diff_px": float(np.abs(np.asarray(kps) - np.asarray(kb)).mean())}
    print(name, len(boxes), out[name]["bgr_mean_abs_diff_px"])
gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()
meta = {"model_sha256": "a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f",
        "generator": "rtmlib RTMPose, RGB input, onnxruntime CUDAExecutionProvider", "rtmlib": version("rtmlib"),
        "onnxruntime": ort.__version__, "gpu": gpu, "python": platform.python_version(),
        "images_provenance": "AI-generated synthetic people (image-generator subagent, Nano Banana), no real persons", "images": out}
json.dump(meta, open("/work/golden.json", "w"), indent=1)
np.savez_compressed("/work/golden_simcc.npz", **raw)
