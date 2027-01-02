"""SAM 3.1 detector with the checkpoint's own text and vision encoders."""
import os
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault('YOLO_CONFIG_DIR', str(ROOT / '.run/sam-text/config'))
os.environ['YOLO_AUTOINSTALL'] = 'false'
os.environ['YOLO_OFFLINE'] = 'true'

import cv2
import numpy as np
import torch

from simulation.text_vision import TEXT_NPU, TEXT_STAGES


def load_weights(model, checkpoint):
    raw = torch.load(checkpoint, weights_only=True, mmap=True, map_location='cpu')
    state = {k.removeprefix('detector.').replace('interactive_convs', 'sam2_convs'): value
             for k, value in raw.items() if k.startswith('detector.')}
    # The 3.1 detector stores only the three semantic levels kept by SAM.
    backbone = model.backbone
    neck = backbone.vision_backbone
    neck.sam2_convs = None
    neck.convs = neck.convs[:len(neck.convs) - backbone.scalp]
    backbone.scalp = 0
    missing, _ = model.load_state_dict(state, strict=False, assign=True)
    if missing:
        raise ValueError(f'Incomplete SAM detector: {missing[:5]}')
    return model


class VipTextEncoder(torch.nn.Module):
    """Run all 24 transformer blocks on VIPLite, with host tokenization and embeddings."""

    def __init__(self, model):
        super().__init__()
        from app import vip

        self.embedding = model.encoder.token_embedding
        self.position = model.encoder.positional_embedding
        self.tokenizer = model.tokenizer
        self.context = model.context_length
        self.networks = [vip.Npu(TEXT_NPU / (stage + ".nb")) for stage in TEXT_STAGES]

    def forward(self, prompts, input_boxes=None):
        if input_boxes:
            raise ValueError("SAM văn bản không nhận khung bao")
        ids = self.tokenizer(prompts, context_length=self.context)
        raw = self.embedding(ids)
        tokens = (raw + self.position)[:, None].contiguous().numpy()
        features = []
        for row in tokens:
            x = row[None]
            for net in self.networks:
                x, = net.run(None, {net.inputs[0]["name"]: x})
            features.append(x[0, 0])
        memory = torch.from_numpy(np.stack(features))
        return ids.eq(0), memory.transpose(0, 1), raw.transpose(0, 1)


class Segmenter:
    def __init__(self, size=336, npu=True, text_npu=False, semantic_folder=None,
                 semantic_stages=("neck", "ground", "mask")):
        if text_npu and not npu:
            raise ValueError("SAM văn bản VIPLite yêu cầu chế độ NPU 336 px")
        if semantic_folder is not None and not text_npu:
            raise ValueError("Giải mã VIPLite yêu cầu mã hóa văn bản VIPLite")
        torch.set_num_threads(min(4, len(os.sched_getaffinity(0))))
        cv2.setNumThreads(1)
        import clip
        from ultralytics.models.sam import build_sam3

        self.size = size
        with (patch.object(build_sam3, '_load_checkpoint', load_weights),
              patch.object(clip.simple_tokenizer, 'SimpleTokenizer', lambda: clip.tokenize),
              patch('torch.nn.init.trunc_normal_', lambda t, *a, **kw: t),
              patch('torch.nn.Linear.reset_parameters', lambda self: None)):
            self.model = build_sam3.build_sam3_image_model(ROOT / 'sam31/sam3.1_multiplex.pt')
        self.model.set_imgsz([size, size])
        self.model.max_text_batch = 2
        self.prompts = None
        self.encoder = None
        self.semantic = None
        if npu:
            if size != 336:
                raise ValueError('VIPLite SAM requires a 336 pixel input')
            sys.path.insert(0, str(ROOT / 'sam31'))
            from app.quality import Quality
            from model_cache import cached_unpack
            backbone = self.model.backbone
            text = VipTextEncoder(backbone.language_backbone) if text_npu else None
            networks = list(text.networks) if text is not None else []
            if semantic_folder is not None:
                from simulation.semantic_vip import SemanticVip
                self.semantic = SemanticVip(semantic_folder, stages=semantic_stages)
                networks.extend(self.semantic.networks.values())
            self.encoder = Quality(ROOT / 'sam31/SAM 3.1 Quality.nb', cached_unpack,
                                   extra_networks=networks)
            backbone.vision_backbone.trunk = None
            if text is not None:
                backbone.language_backbone = text

    def close(self):
        if self.encoder is not None:
            self.encoder.close()
            self.encoder = None

    def image_features(self, x):
        if self.encoder is None:
            return self.model.backbone.forward_image(x)
        from app import vip
        raw, spec = self.encoder.encode_trunk(x.contiguous().numpy())
        decoded = vip.decode(raw, spec)
        neck = self.model.backbone.vision_backbone
        if self.semantic is None:
            levels, pos = neck.sam_forward_feature_levels(torch.from_numpy(decoded), neck.convs)
        else:
            features = self.semantic.run("neck", decoded)
            levels = [torch.from_numpy(features[name]) for name in ("high", "mid", "low")]
            pos = [neck.position_encoding(level) for level in levels]
        return {'vision_features': levels[-1], 'vision_pos_enc': pos,
                'backbone_fpn': levels, 'sam2_backbone_out': None}

    def grounding_queries(self, features, prompts):
        model = self.model
        low = features['backbone_fpn'][-1]
        image = low.flatten(2).permute(2, 0, 1)
        position = features['vision_pos_enc'][-1].flatten(2).permute(2, 0, 1)
        text = model.text_embeddings
        for index, prompt in enumerate(prompts):
            words = text['language_features'][:, index:index+1]
            ignored = text['language_mask'][index:index+1]
            if self.semantic is not None and 'fusion' in self.semantic.networks:
                fused = self.semantic.ground(low.numpy(), words[:, 0].numpy(), ignored[0].numpy(), graph='fusion')
                memory = torch.from_numpy(fused['memory']).reshape(1, 256, 576).permute(2, 0, 1)
                level = model.transformer.encoder.level_embed
                pos = position if level is None else position + level[0]
                encoded = {'pos_embed': pos, 'padding_mask': None, 'vis_feat_sizes': [(24, 24)],
                           'valid_ratios': memory.new_ones((1, 1, 2))}
            else:
                encoded = model._run_encoder([image], [position], [(24, 24)], words, ignored)
                memory = encoded['encoder_hidden_states']
            out, queries = model._run_decoder(encoded['pos_embed'], memory, encoded['padding_mask'],
                                               {}, words, ignored, encoded)
            scores = (out['pred_logits'].sigmoid() * out['presence_logit_dec'].sigmoid().unsqueeze(1)).flatten()
            if not torch.isfinite(scores).all():
                raise ValueError('Invalid semantic score')
            yield prompt, scores, out['pred_boxes_xyxy'][0], (memory, words, ignored), queries[-1, 0]

    def mask_features(self, features, context):
        head = self.model.segmentation_head
        memory, words, ignored = context
        memory = head.cross_attend_prompt(head.cross_attn_norm(memory), words, words,
                                          key_padding_mask=ignored, need_weights=False)[0] + memory
        high, mid, low = features['backbone_fpn']
        if self.semantic is not None and 'mask' in self.semantic.networks:
            return high.numpy(), mid.numpy(), memory.permute(1, 2, 0).numpy()
        return head.instance_seg_head(head._embed_pixels([high, mid, low], memory)).flatten(2)

    def query_mask(self, pixels, query):
        coeff = self.model.segmentation_head.mask_predictor.mask_embed(query)
        if isinstance(pixels, tuple):
            return self.semantic.mask(*pixels, coeff.numpy())
        return (coeff.view(1, 1, -1) @ pixels).reshape(96, 96).numpy()

    def cpu_grounding(self, features, prompts, confidence):
        best, label, winner = -1.0, None, None
        for prompt, scores, _, context, queries in self.grounding_queries(features, prompts):
            score, choice = scores.max(0)
            if float(score) > best:
                best, label = float(score), prompt
                winner = context, queries[choice]
        if best < confidence:
            return best, label, None
        context, query = winner
        return best, label, self.query_mask(self.mask_features(features, context), query)

    def prepare_input(self, frame, prompts):
        if self.prompts != prompts:
            self.model.set_classes(text=prompts)
            self.prompts = list(prompts)
        rgb = cv2.cvtColor(cv2.resize(frame, (self.size, self.size)), cv2.COLOR_BGR2RGB)
        return torch.from_numpy(rgb).permute(2, 0, 1).float().div_(127.5).sub_(1)[None]

    @torch.inference_mode()
    def predict_instances(self, frame, prompts, conf):
        start = perf_counter()
        features = self.image_features(self.prepare_input(frame, prompts))
        instances = []
        best, label = -1.0, None
        for prompt, scores, boxes, context, queries in self.grounding_queries(features, prompts):
            score = float(scores.max())
            if score > best:
                best, label = score, prompt
            indices = torch.where(scores >= conf)[0].numpy()
            if not len(indices):
                continue
            xywh = boxes[indices].numpy().copy()
            xywh[:, 2:] = np.maximum(0, xywh[:, 2:] - xywh[:, :2])
            # Suppress near-identical proposals of the same class before decoding their masks.
            chosen = cv2.dnn.NMSBoxes(xywh.tolist(), scores[indices].tolist(), max(0., conf - 1e-7), .90)
            pixels = self.mask_features(features, context)
            for index in np.asarray(chosen, dtype=np.intp).reshape(-1):
                query = indices[index]
                mask = cv2.resize(self.query_mask(pixels, queries[query]), frame.shape[1::-1]) > 0
                if mask.any():
                    instances.append((float(scores[query]), prompt, mask))
        instances.sort(key=lambda item: -item[0])
        distinct = []
        for instance in instances:
            mask = instance[2]
            # A visible object can be described by more than one prompt.
            if not any(np.count_nonzero(mask & prior) > .85 * np.count_nonzero(mask | prior)
                       for _, _, prior in distinct):
                distinct.append(instance)
        return distinct, {'score': best, 'label': label, 'seconds': round(perf_counter()-start, 3)}

    @torch.inference_mode()
    def predict(self, frame, prompts, conf):
        start = perf_counter()
        x = self.prepare_input(frame, prompts)
        if self.semantic is not None and ('ground' in self.semantic.networks or 'decoder' in self.semantic.networks):
            from app import vip
            raw, spec = self.encoder.encode_trunk(x.contiguous().numpy())
            score, label, logits = self.semantic.predict(vip.decode(raw, spec), self.model.text_embeddings, prompts, conf)
            mask = (cv2.resize(logits, frame.shape[1::-1]) > 0 if logits is not None
                    else np.zeros(frame.shape[:2], dtype=bool))
            return mask, {'score': score, 'label': label, 'seconds': round(perf_counter()-start, 3)}
        features = self.image_features(x)
        if self.semantic is not None and ('mask' in self.semantic.networks or 'fusion' in self.semantic.networks):
            score, label, logits = self.cpu_grounding(features, prompts, conf)
            mask = (cv2.resize(logits, frame.shape[1::-1]) > 0 if logits is not None
                    else np.zeros(frame.shape[:2], dtype=bool))
            return mask, {'score': score, 'label': label, 'seconds': round(perf_counter()-start, 3)}
        best, label, selected = -1., None, None
        for offset in range(0, len(prompts), 2):
            ids = torch.arange(offset, min(offset+2, len(prompts)))
            out = self.model.forward_grounding(dict(features), ids)
            scores = (out['pred_logits'].sigmoid() * out['presence_logit_dec'].sigmoid().unsqueeze(1)).squeeze(-1)
            if not torch.isfinite(scores).all():
                raise ValueError('Invalid semantic score')
            row, col = divmod(int(scores.argmax()), scores.shape[1])
            score = float(scores[row, col])
            if score > best:
                best, label = score, prompts[offset+row]
                selected = out['pred_masks'][row, col].float().clone()
            del out
        mask = np.zeros(frame.shape[:2], dtype=bool)
        if best >= conf:
            mask = cv2.resize(selected.numpy(), frame.shape[1::-1]) > 0
        return mask, {'score': best, 'label': label, 'seconds': round(perf_counter()-start, 3)}
