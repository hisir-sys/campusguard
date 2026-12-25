# Copyright (c) 2026 CampusGuard. All rights reserved. Proprietary and confidential; see LICENSE.
"""Turn a trained Stella4 XS weights file (.pt) into the single-file ONNX the app runs.

    pip install pytorchvideo onnx
    python scripts/export_stella4_xs.py --weights models/stella4_xs_v2.pt --out models/stella4_xs_v2.onnx

The weights must be the X3D-XS network (4 frames, 160x160, 2 classes: 0 = noFight, 1 = fight). The script loads
them strictly, so a file from a different network stops with an error instead of exporting a broken model, and it
checks that ONNX Runtime gives the same answer as PyTorch before it finishes.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    import numpy as np
    import onnxruntime as ort
    import torch
    from _x3d_xs import x3d_xs

    model = x3d_xs()
    state = torch.load(args.weights, map_location="cpu", weights_only=True)
    state = state.get("model_state_dict", state) if isinstance(state, dict) else state
    model.load_state_dict(state, strict=True)
    model.eval()
    clip = torch.randn(1, 3, 4, 160, 160)
    with torch.no_grad():
        expected = model(clip).numpy()
    torch.onnx.export(model, clip, str(args.out), input_names=["video"], output_names=["logits"],
                      opset_version=17, dynamo=False)
    session = ort.InferenceSession(str(args.out), providers=["CPUExecutionProvider"])
    got = session.run(None, {"video": clip.numpy()})[0]
    difference = float(np.abs(got - expected).max())
    print(f"written {args.out} ({args.out.stat().st_size / 1e6:.1f} MB); largest difference from PyTorch {difference:.2e}")
    return 0 if difference < 1e-3 else 1


if __name__ == "__main__":
    raise SystemExit(main())
