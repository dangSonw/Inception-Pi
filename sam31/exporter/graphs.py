"""Static graph modules for the canonical Quality export."""
import torch
from torch import nn

class RealAttention(nn.Module):
    """Real-valued RoPE for ONNX. Adjacent channels form one complex pair."""

    def __init__(self, attn):
        super().__init__()
        self.qkv, self.proj = attn.qkv, attn.proj
        self.register_buffer("cos", attn.freqs_cis.real.contiguous())
        self.register_buffer("sin", attn.freqs_cis.imag.contiguous())

    def rotate(self, x):
        re, im = x[..., 0::2], x[..., 1::2]
        rotated = torch.stack((re * self.cos - im * self.sin, im * self.cos + re * self.sin), -1)
        return rotated.flatten(-2)

    def forward(self, x):
        q, k, v = self.qkv(x).reshape(1, 576, 3, 16, 64).permute(2, 0, 3, 1, 4).unbind(0)
        weights = (self.rotate(q) * 0.125) @ self.rotate(k).transpose(-2, -1)
        out = torch.softmax(weights, dim=-1) @ v
        return self.proj(out.transpose(1, 2).reshape(1, 24, 24, 1024))

class Block(nn.Module):
    def __init__(self, block):
        super().__init__()
        self.norm1 = block.norm1
        self.attn = RealAttention(block.attn)
        self.norm2 = block.norm2
        self.mlp = block.mlp

    def forward(self, x):
        x = x + self.attn(self.norm1(x))
        return x + self.mlp(self.norm2(x))

class Decoder(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.decoder = model.sam_mask_decoder
        self.register_buffer("position", model.sam_prompt_encoder.get_dense_pe())
        no_mask = model.sam_prompt_encoder.no_mask_embed.weight
        self.register_buffer("offset", (model.no_mem_embed + no_mask).detach().reshape(1, 256, 1, 1))
        d = self.decoder
        tokens = torch.cat([d.obj_score_token.weight, d.iou_token.weight, d.mask_tokens.weight])
        self.register_buffer("fixed_tokens", tokens.detach().reshape(1, 6, 256))

    def forward(self, packed):
        d = self.decoder
        high = packed[:, :, :576].reshape(1, 32, 96, 96)
        mid = packed[:, :, 576:864].reshape(1, 64, 48, 48)
        low = packed[:, :, 864:1152].reshape(1, 256, 24, 24)
        prompt = packed[:, :, 1152:].reshape(1, 2, 256)
        tokens = torch.cat((self.fixed_tokens, prompt), dim=1)
        hs, src = d.transformer(low + self.offset, self.position, tokens)
        src = src.transpose(1, 2).reshape(1, 256, 24, 24)
        dc1, ln1, act1, dc2, act2 = d.output_upscaling
        feature = act2(dc2(act1(ln1(dc1(src) + mid))) + high)
        coefficients = torch.stack(
            [mlp(hs[:, i + 2]) for i, mlp in enumerate(d.output_hypernetworks_mlps)], dim=1
        )
        masks = (coefficients @ feature.reshape(1, 32, 9216)).reshape(1, 4, 96, 96)
        scores = d.iou_prediction_head(hs[:, 1])
        return masks, scores.reshape(1, 4, 1, 1)
