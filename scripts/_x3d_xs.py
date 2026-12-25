import torch
if not hasattr(torch.jit, "script"):          # TorchScript is gone in newer torch; only needed to import pytorchvideo
    torch.jit.script = lambda f=None, *a, **k: f
    torch.jit.ignore = getattr(torch.jit, "ignore", lambda f=None, *a, **k: f)
from pytorchvideo.models.x3d import create_x3d

def x3d_xs():
    return create_x3d(input_clip_length=4, input_crop_size=160, model_num_class=2, dropout_rate=0.5,
        width_factor=2.0, depth_factor=2.2, norm=torch.nn.BatchNorm3d, activation=torch.nn.ReLU,
        stem_dim_in=12, stem_conv_kernel_size=(5, 3, 3), stem_conv_stride=(1, 2, 2),
        stage_conv_kernel_size=((3, 3, 3),) * 4, stage_spatial_stride=(2, 2, 2, 2), stage_temporal_stride=(1, 1, 1, 1),
        bottleneck_factor=2.25, se_ratio=0.0625, inner_act=torch.nn.SiLU, head_dim_out=2048,
        head_pool_act=torch.nn.ReLU, head_bn_lin5_on=False, head_activation=None, head_output_with_global_average=True)
