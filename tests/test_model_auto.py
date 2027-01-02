# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
from pathlib import Path

import pytest
import torch

from campusguard import model_auto
from campusguard.model_registry import MODEL_PROFILES, VideoClassifier
from campusguard.settings import AppSettings

ROOT = Path(__file__).resolve().parents[1]
TIMES = {"stella4_xs_16f": 130.0, "stella4_xs_8f": 64.0}


def test_auto_prefers_16_frames_when_the_pc_has_room():
    choice = model_auto.choose(TIMES, cameras=4, cores=4)
    assert choice.key == "stella4_xs_16f"
    assert choice.check_every == pytest.approx(8 / 15)


def test_auto_drops_to_8_frames_for_more_cameras():
    assert model_auto.choose(TIMES, cameras=12, cores=4).key == "stella4_xs_8f"


def test_auto_says_checks_slow_down_when_nothing_fits():
    choice = model_auto.choose(TIMES, cameras=50, cores=4)
    assert choice.key == "stella4_xs_8f"
    assert choice.check_every == pytest.approx(50 * 0.064 / 2)


def test_auto_is_a_saved_choice():
    assert AppSettings.from_dict({"violence_model": "auto"}).violence_model == "auto"


def test_resolve_skips_missing_files(tmp_path):
    assert model_auto.resolve({"stella4_xs_16f": tmp_path / "none.onnx"}) is None


@pytest.mark.parametrize("key", list(MODEL_PROFILES))
def test_every_shipped_model_loads_and_gives_a_score(key):
    settings = AppSettings()
    classifier = VideoClassifier(MODEL_PROFILES[key], getattr(settings, MODEL_PROFILES[key].path_setting),
                                 torch.device("cpu"), 0.65, lambda *_: None)
    assert classifier.ready
    frame = torch.zeros((90, 160, 3), dtype=torch.uint8).numpy()
    state, score = classifier._classify_clip([frame] * classifier.span)
    assert 0.0 <= score <= 1.0
