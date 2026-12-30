"""Original SAM 3.1 interactive image branch, exported at 336 pixels."""
from pathlib import Path
from unittest.mock import patch
import torch
from torch import nn
from ultralytics.models.sam.build_sam3 import build_interactive_sam3
ROOT = Path(__file__).resolve().parents[1]
SIZE = 336
def load_model():
    # Load only the image branch from the memory-mapped file below.
    with (
        patch("ultralytics.models.sam.build_sam3._load_checkpoint", lambda model, *a, **kw: model),
        patch("torch.nn.init.trunc_normal_", lambda tensor, *a, **kw: tensor),
    ):
        model = build_interactive_sam3(None)
    raw = torch.load(ROOT / "sam3.1_multiplex.pt", weights_only=True, mmap=True, map_location="cpu")
    state = {}
    for key, value in raw.items():
        if key.startswith("detector.backbone.vision_backbone."):
            key = key.replace("detector.backbone.", "image_encoder.").replace(
                "interactive_convs", "sam2_convs"
            )
        elif key.startswith(("tracker.model.interactive_", "tracker.model.interactivity_")):
            key = key.replace("tracker.model.interactive_", "").replace("tracker.model.interactivity_", "")
        else:
            continue
        state[key] = value
    missing, _ = model.load_state_dict(state, strict=False, assign=True)
    required = (
        "image_encoder.vision_backbone.trunk.",
        "image_encoder.vision_backbone.sam2_convs.",
        "sam_mask_decoder.",
        "sam_prompt_encoder.",
        "no_mem_embed",
    )
    # The interactive image head consumes levels 0..2. The fourth (video) level is discarded.
    unresolved = [k for k in missing if k.startswith(required) and ".sam2_convs.3." not in k]
    if unresolved:
        raise ValueError(unresolved[:12])
    model.set_imgsz([SIZE, SIZE])
    return model.eval()

class MaskHead(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.prompt = model.sam_prompt_encoder
        self.decoder = model.sam_mask_decoder
        self.no_mem = model.no_mem_embed

    def forward(self, high, mid, low, box):
        sparse, dense = self.prompt(points=None, boxes=box, masks=None)
        masks, _, _, _ = self.decoder(
            image_embeddings=low + self.no_mem.reshape(1, 256, 1, 1),
            image_pe=self.prompt.get_dense_pe(),
            sparse_prompt_embeddings=sparse,
            dense_prompt_embeddings=dense,
            multimask_output=False,
            repeat_image=False,
            high_res_features=[high, mid],
        )
        return masks

class Neck(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.levels = model.image_encoder.vision_backbone.sam2_convs[:3]
        self.proj0 = model.sam_mask_decoder.conv_s0
        self.proj1 = model.sam_mask_decoder.conv_s1

    def forward(self, features):
        return (
            self.proj0(self.levels[0](features)),
            self.proj1(self.levels[1](features)),
            self.levels[2](features),
        )
