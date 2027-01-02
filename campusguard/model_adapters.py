# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
import torch


@dataclass(frozen=True)
class ModelInputAdapter:
    """Explicit input contract for one temporal violence model."""

    key: str
    clip_length: int
    input_size: tuple[int, int]
    mean: tuple[float, float, float]
    std: tuple[float, float, float]
    notes: str
    resize_size: tuple[int, int] | None = None
    # Newer models: scale the SHORTER side to this many pixels (keeps the picture's shape), then crop.
    resize_short_side: int | None = None
    # Take every Nth analysed frame when building a clip (the model was trained with this gap).
    frame_step: int = 1
    # "single": one clip tensor. "slowfast": [slow, fast] where slow = every 4th frame of fast.
    pathway: str = "single"
    # Analysed frames between two checks; None = half a window (never rarer than the legacy 8).
    check_every: int | None = None
    # Newer models: the clip is built on a steady time grid (this many frames per second) from EVERY
    # camera frame, so a busy PC that analyses only some frames still gives the model evenly spaced clips.
    time_grid_fps: float | None = None
    # Normalisation constants above are on a 0..1 scale (0..255 values divided by 255).

    @property
    def span_frames(self) -> int:
        """How many consecutive analysed frames one check looks at."""
        return (self.clip_length - 1) * self.frame_step + 1

    @property
    def inference_stride(self) -> int:
        """Analysed frames between two checks: half a window, never rarer than the old 8."""
        if self.check_every is not None:
            return self.check_every
        return max(8, self.span_frames // 2) if self.frame_step > 1 else 8

    def shrink(self, frame: np.ndarray) -> np.ndarray:
        """Small copy of a frame for the clip buffer, so dozens of buffered frames of a 1080p camera
        do not cost hundreds of megabytes. Resizing now gives the model the same pixels as later."""
        if self.resize_short_side is None:
            if self.resize_size is None:
                return cv2.resize(frame, self.input_size, interpolation=cv2.INTER_AREA)
            return frame.copy()
        height, width = frame.shape[:2]
        scale = self.resize_short_side / min(height, width)
        if scale >= 1.0:
            return frame.copy()
        return cv2.resize(frame, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)

    def _prepare_frame(self, frame: np.ndarray) -> np.ndarray:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

        if self.resize_short_side is not None:
            height, width = rgb.shape[:2]
            scale = self.resize_short_side / min(height, width)
            if scale != 1.0:
                rgb = cv2.resize(rgb, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
            target_width, target_height = self.input_size
            height, width = rgb.shape[:2]
            left, top = (width - target_width) // 2, (height - target_height) // 2
            return rgb[top:top + target_height, left:left + target_width]

        if self.resize_size is None:
            return cv2.resize(
                rgb,
                self.input_size,
                interpolation=cv2.INTER_AREA,
            )

        resized = cv2.resize(
            rgb,
            self.resize_size,
            interpolation=cv2.INTER_AREA,
        )
        target_width, target_height = self.input_size
        height, width = resized.shape[:2]
        if width < target_width or height < target_height:
            raise ValueError(
                f"{self.key} preprocessing produced {width}x{height}, "
                f"smaller than required {target_width}x{target_height}."
            )

        left = (width - target_width) // 2
        top = (height - target_height) // 2
        return resized[top:top + target_height, left:left + target_width]

    def prepare(self, frames: list[np.ndarray] | np.ndarray, device: torch.device):
        if len(frames) < self.span_frames:
            raise ValueError(
                f"{self.key} requires {self.span_frames} frames; received {len(frames)}."
            )

        prepared: list[np.ndarray] = []
        chosen = list(frames)[-self.span_frames:][::self.frame_step]
        for frame in chosen:
            if frame is None or frame.size == 0:
                raise ValueError(f"{self.key} received an empty video frame.")
            prepared.append(self._prepare_frame(frame))

        tensor = (
            torch.from_numpy(np.stack(prepared, axis=0))
            .permute(3, 0, 1, 2)
            .unsqueeze(0)
            .float()
            .to(device)
            / 255.0
        )

        mean = torch.tensor(self.mean, device=device).view(1, 3, 1, 1, 1)
        std = torch.tensor(self.std, device=device).view(1, 3, 1, 1, 1)
        tensor = (tensor - mean) / std
        if self.pathway == "slowfast":
            return [tensor[:, :, ::4], tensor]
        return tensor


MODEL_INPUT_ADAPTERS: dict[str, ModelInputAdapter] = {
    "stella4_xs": ModelInputAdapter(
        key="stella4_xs",
        clip_length=8,
        input_size=(160, 160),
        mean=(0.45, 0.45, 0.45),
        std=(0.225, 0.225, 0.225),
        notes="X3D-XS v3: 8 RGB frames, 0.4 s apart (every 6th frame of a 15 fps grid, so about 2.9 s of video), each squashed to 160x160, "
              "(x/255 - 0.45) / 0.225. Spacing chosen by scoring the school's fight and calm clips.",
        frame_step=6,
        time_grid_fps=15.0,
        check_every=8,
    ),
    "stella4_xs_8f": ModelInputAdapter(
        key="stella4_xs_8f",
        clip_length=8,
        input_size=(160, 160),
        mean=(0.45, 0.45, 0.45),
        std=(0.225, 0.225, 0.225),
        notes="X3D-XS 8-frame: every 5th frame of a 15 fps grid (about 2.3 s of video).",
        frame_step=5,
        time_grid_fps=15.0,
        check_every=8,
    ),
    "stella4_xs_16f": ModelInputAdapter(
        key="stella4_xs_16f",
        clip_length=16,
        input_size=(160, 160),
        mean=(0.45, 0.45, 0.45),
        std=(0.225, 0.225, 0.225),
        notes="X3D-XS 16-frame: every 3rd frame of a 15 fps grid (about 3 s of video).",
        frame_step=3,
        time_grid_fps=15.0,
        check_every=8,
    ),
}


def get_model_input_adapter(key: str) -> ModelInputAdapter:
    try:
        return MODEL_INPUT_ADAPTERS[key]
    except KeyError as exc:
        raise KeyError(f"No input adapter registered for violence model: {key}") from exc
