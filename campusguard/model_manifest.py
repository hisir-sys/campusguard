# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelManifest:
    """Machine-readable contract for one temporal violence checkpoint."""

    key: str
    name: str
    description: str
    architecture: str
    path_setting: str
    class_labels: tuple[str, ...]
    fight_class: int | None
    preprocessing: str
    semantic_status: str
    source_note: str

    @property
    def class_count(self) -> int:
        return len(self.class_labels)

    @property
    def semantic_verified(self) -> bool:
        return self.fight_class is not None and self.semantic_status == "verified"


MODEL_MANIFESTS: dict[str, ModelManifest] = {
    "stella4_xs": ModelManifest(
        key="stella4_xs",
        name="Stella4 XS v3",
        description="Retra's own X3D-XS fight classifier: about 3 million parameters, runs on a plain CPU.",
        architecture="x3d_xs_onnx",
        path_setting="stella4_xs_model_path",
        class_labels=("noFight", "fight"),
        fight_class=1,
        preprocessing="RGB, 8 frames 0.4 s apart, squashed to 160x160; (x/255 - 0.45) / 0.225",
        semantic_status="verified",
        source_note=(
            "Trained by the owner (X3D-XS, about 3 million parameters, 8 frames per clip). The app runs the int8 "
            "ONNX file models/stella4_xs_v3.int8.onnx. Frame spacing chosen on the school test clips: fight clip "
            "peaks at 1.00, calm clip stays at 0.19 or lower."
        ),
    ),
}


def get_model_manifest(key: str) -> ModelManifest:
    try:
        return MODEL_MANIFESTS[key]
    except KeyError as exc:
        raise KeyError(f"Unknown violence model: {key}") from exc
