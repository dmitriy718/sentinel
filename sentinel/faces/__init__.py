"""Face detection, alignment, quality gating, and embedding (ONNX Runtime).

Heavy runtime dependencies (``onnxruntime``) are imported lazily by
:mod:`sentinel.faces.engine` so the core service can import this package
without the inference dependency set.
"""
