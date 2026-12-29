# Retra model files

## Stella4 XS v3 (the only fight model)
- Run by the app: `stella4_xs_v3.int8.onnx` (int8-quantised, ONNX Runtime, CPU, single self-contained file, about 4 MB)
- Classes: `noFight` = 0, `fight` = 1
- Input: 8 RGB frames, 0.4 s apart (every 6th frame of a 15 fps grid, about 2.9 s of video), each squashed to 160x160, `(x/255 - 0.45) / 0.225`; tensor `(1, 3, 8, 160, 160)`, input name `video`, output `logits`
- Checked here on the school's two test clips: the fight clip peaks at 1.00 (62% of checks at 0.80 or higher), the calm clip never goes above 0.19
- The float32 `stella4_xs_v3.onnx` from the training run is not included: it was exported without its weights data file (`.onnx.data`), so it cannot be loaded. Send it together with that `.data` file, or the `.pt`, if you want it added.

Person detection and pose use `yolo11n.pt` and `yolo11n-pose.pt` (add them yourself).
A missing model file is reported as **MISSING** and Retra never reports fights without a loaded model.
