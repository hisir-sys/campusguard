# Copyright (c) 2026 CampusGuard. All rights reserved. Proprietary and confidential; see LICENSE.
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
        name="Stella4 XS v2",
        description="CampusGuard's own X3D-XS fight classifier: about 3 million parameters, runs on a plain CPU.",
        architecture="x3d_xs_onnx",
        path_setting="stella4_xs_model_path",
        class_labels=("noFight", "fight"),
        fight_class=1,
        preprocessing="RGB, 4 frames 0.4 s apart, squashed to 160x160; (x/255 - 0.45) / 0.225",
        semantic_status="verified",
        source_note=(
            "Trained by the owner on 5,030 clips (2,515 fight / 2,515 non-fight), 99.2% validation accuracy as "
            "reported from training. Weights file models/stella4_xs_v2.pt; models/stella4_xs_v2.onnx is the same "
            "network exported (outputs match to 6e-8). Frame spacing measured on the school test clips."
        ),
    ),
}


def get_model_manifest(key: str) -> ModelManifest:
    try:
        return MODEL_MANIFESTS[key]
    except KeyError as exc:
        raise KeyError(f"Unknown violence model: {key}") from exc
