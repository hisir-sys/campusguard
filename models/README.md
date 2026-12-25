# CampusGuard model files

## Stella4 XS v2 (the only fight model)
- Run by the app: `stella4_xs_v2.onnx` (ONNX Runtime, CPU, single file)
- Source weights: `stella4_xs_v2.pt` (PyTorch state dict of the X3D-XS network, about 3.0 million parameters)
- OpenVINO copy: `stella4_xs_v2_openvino.xml` + `.bin` (same network; not used by the app yet)
- Classes: `noFight` = 0, `fight` = 1
- Input: 4 RGB frames, 0.4 s apart (every 6th frame of a 15 fps grid), each squashed to 160x160, `(x/255 - 0.45) / 0.225`; tensor `(1, 3, 4, 160, 160)`
- Training: the owner's own run on 5,030 clips (2,515 fight / 2,515 non-fight), 99.2% validation accuracy as reported from that run
- Checked here: the `.onnx` reproduces the `.pt` to 6e-8; on the school's calm clip every check scored 0.04 or lower; on the fight clip checks reached 0.97
- Rebuild the ONNX after retraining: `python scripts/export_stella4_xs.py --weights stella4_xs_v2.pt --out stella4_xs_v2.onnx`

Person detection and pose use `yolo11n.pt` and `yolo11n-pose.pt` (add them yourself).
A missing model file is reported as **MISSING** and CampusGuard never reports fights without a loaded model.
