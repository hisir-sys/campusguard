# Training the fight model

`fightkit.py` trains CampusGuard's own fight model (MC3-18, 16 frames at 15 fps, 112x112) from your videos and writes a file the app loads directly. `train_fight_model.ipynb` runs it on Google Colab's free GPU.

Why: the current checkpoint is someone else's published file, and it raises false alarms on calm classroom footage. A model trained on footage like the school's own cameras, with plenty of "nothing happening" video, fixes both.

## Footage you need

| Folder | What | Roughly |
|---|---|---|
| `fight/` | staged fights (actors, adults), real incidents you may use | 60+ clips, 5-30 s each, varied places and cameras |
| `nofight/` | classrooms, corridors, stairs, playground, canteen, sport, running, hugging, play-shoving, crowds | the more the better; at least 3-4 hours, from many cameras |
| `check/` | 30+ minutes of calm footage from the real school, kept out of training | for the false-alarm test |

Hard negatives (play-fighting, sport, crowds running) matter most. Use a different camera or room for check footage than for training, or the test is too easy. Only use footage you have the right to use; for children, get the school's written permission and keep faces out of anything public.

## Using the result

Copy `fight_model.pth` to `models/` (or point Settings to it). It is a plain torchvision `mc3_18` state dict with two classes and fight as class 0, which is what the app expects. Measure it with `python scripts/score_video.py calm.mp4 --calm --model models/fight_model.pth`.

Training starts from torchvision's Kinetics-400 pretrained MC3-18. Check that weight licence before selling (see THIRD_PARTY_NOTICES.md); `--no-pretrained` trains from scratch but needs far more footage.

## Training R(2+1)D (the best model so far) and continuing from a file you already have

Of your four models, stella4 (R(2+1)D-18, the one the app shows as "Spontim 3") is the only one that works well, so train that one further. A `.pt`/`.pth` file with its weights is all you need; the old training notebook is not required.

```
python fightkit.py --arch r2plus1d prepare --data data  --cache cache224
python fightkit.py --arch r2plus1d train   --cache cache224 --init spontim_r2plus1d.pth --out stella5.pth --epochs 6 --lr 1e-4 --batch 4
python fightkit.py --arch r2plus1d check   --model stella5.pth --videos calm1.mp4 calm2.mp4
```

- `--init` continues from your file; use a lower `--lr` (1e-4) so it refines instead of forgetting. Without `--init` it starts from the generic Kinetics weights.
- The saved file drops straight into Settings → model for "Spontim 3 (R(2+1)D)" (plain state dict, fight = class 1).
- The cache holds the middle 288x256 of every frame (the app only looks at the middle too), about 220 KB per frame: 1 hour of footage is about 12 GB. Use a GPU (Colab) and a Drive/Disk with room, or train on 1-2 hours of well-chosen footage rather than everything.
- What to add, in order of value: (1) school footage with nothing happening, from the real cameras; (2) hard negatives (play-fighting, sport, running, crowds, hugging); (3) real or staged fights from the same camera angles. Alerts you marked **False alarm** in the app are exactly the clips to add to `nofight/`; confirmed ones go to `fight/`.
- Always measure on footage kept out of training (`check`) and compare against the old file before replacing it.
