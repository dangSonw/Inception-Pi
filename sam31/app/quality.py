"""The original Quality mixed precision execution path, with no model alternatives."""
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import cv2
import numpy as np
from . import vip
from .bundle import unpack, STAGES as PRECISION
from .box_ops import crop_bounds, validate_boxes
SIZE = 336
STAGES = ["block", "vit01", "vit04", "vit08", "vit12", "vit16", "vit20", "vit24", "vit28"]


def cool_if_needed():
    # Abort a capture instead of returning stale coordinates after a cooling delay.
    for zone in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        if int(zone.read_text()) >= 83000:
            raise RuntimeError("NPU board too hot; capture cancelled")


def initial_tokens(patch, init):
    tokens = patch.transpose(0, 2, 3, 1) + init["pos"]
    tokens -= tokens.mean(-1, keepdims=True)
    norm = tokens / np.sqrt((tokens**2).mean(-1, keepdims=True) + 1e-5)
    return np.ascontiguousarray(norm * init["scale"] + init["bias"])


class QualityWorker:
    """Own every VIPLite call on one thread, including init and destruction.

    The capture worker can wait here while the service thread maintains heartbeats.
    Do not assume a vendor driver permits preparing a network on a different thread.
    """
    def __init__(self, bundle, unpack_model=unpack):
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="viplite-owner")
        self.model = None
        try:
            self.model = self.executor.submit(Quality, bundle, unpack_model).result()
        except BaseException:
            self.executor.shutdown(wait=True, cancel_futures=True)
            raise

    def predict_many(self, image, boxes):
        if self.model is None:
            raise RuntimeError("Quality worker is closed")
        return self.executor.submit(self.model.predict_many, image, boxes).result()

    def close(self):
        if self.model is None:
            return
        model, self.model = self.model, None
        try:
            self.executor.submit(model.close).result()
        finally:
            self.executor.shutdown(wait=True, cancel_futures=True)


class Quality:
    def __init__(self, bundle, unpack_model=unpack, *, extra_networks=()):
        self.stack = ExitStack()
        try:
            root = self.stack.enter_context(unpack_model(bundle))
            self.networks = {name: vip.Npu(root / f"{name}_int{bits}.nb") for name, bits in PRECISION.items()}
            with np.load(root / "prompt.npz", allow_pickle=False) as prompt:
                self.corners, self.matrix = prompt["corners"], prompt["matrix"]
            with np.load(root / "initial.npz", allow_pickle=False) as initial:
                self.initial = dict(initial)
            self.stack.enter_context(vip.prepared((*self.networks.values(), *extra_networks)))
        except BaseException:
            self.stack.close()
            raise

    def close(self):
        self.stack.close()

    def predict_many(self, image, boxes):
        height, width = image.shape[:2]
        boxes = validate_boxes(boxes, image.shape)
        if not boxes.size:
            return []
        left, top, right, bottom = 0, 0, width, height
        if len(boxes) == 1:
            left, top, right, bottom = crop_bounds(boxes[0], width, height, 2)
        w, h = right-left, bottom-top
        rgb = cv2.resize(image[top:bottom, left:right], (SIZE, SIZE))[:, :, ::-1]
        tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32) / 127.5 - 1
        prompts = (boxes - np.array([left, top]*2, np.float32)) * np.array([SIZE/w, SIZE/h]*2, np.float32)
        features = self.encode(tensor)
        packed = self.pack_features(features) if len(boxes) > 1 else None
        results = []
        for box in prompts:
            logits = self.decode(features, box[None], packed)
            mask = np.full((height, width), -100, dtype=np.float32)
            mask[top:bottom, left:right] = cv2.resize(logits, (w, h))
            results.append(mask)
        return results

    def stage(self, name, x):
        model = self.networks[name]
        return model.run(None, {model.inputs[0]["name"]: x})

    def encode_trunk(self, x):
        patch = self.stage("stem", x)[0]
        tokens = initial_tokens(patch, self.initial)
        stages = [self.networks[name] for name in STAGES]
        if vip.can_link_vit(stages):
            tokens = vip.run_linked_vit(stages, tokens, cool_if_needed)
        else:
            tokens = self.run_stages(stages, tokens)
        previous = stages[-1].outputs[0]
        vision = np.ascontiguousarray(tokens.transpose(0, 3, 1, 2))
        return vision, previous

    def encode(self, x):
        vision, previous = self.encode_trunk(x)
        neck = self.networks["neck"]
        if not vip.same_encoding(previous, neck.inputs[0]):
            return self.stage("neck", vip.decode(vision, previous))
        outputs = neck.run_raw([vision])
        return [vip.decode(raw, spec) for raw, spec in zip(outputs, neck.outputs)]

    @staticmethod
    def run_stages(stages, tokens):
        previous = None
        for model in stages:
            cool_if_needed()
            spec = model.inputs[0]
            if previous is None:
                tokens = vip.encode(tokens, spec)
            elif not vip.same_encoding(previous, spec):
                tokens = vip.encode(vip.decode(tokens, previous), spec)
            tokens = model.run_raw([tokens])[0]
            previous = model.outputs[0]
        return tokens

    def pack_features(self, features):
        """Quantize the shared pyramid once. Only the last 512 values vary by box."""
        spec = self.networks["decoder"].inputs[0]
        packed = np.empty(spec["shape"], dtype=np.float32)
        packed.reshape(-1)[:-512] = np.concatenate([t.ravel() for t in features])
        packed.reshape(-1)[-512:] = 0
        return vip.encode(packed, spec)

    def decode(self, features, box, packed=None):
        coords = (box.reshape(2, 2) + 0.5) / SIZE * 2 - 1
        angles = (coords @ self.matrix) * (2 * np.pi)
        sparse = np.concatenate((np.sin(angles), np.cos(angles)), axis=1) + self.corners
        if packed is None:
            values = np.concatenate([t.ravel() for t in (*features, sparse)]).reshape(1, 1, 1153, 512)
            outputs = self.stage("decoder", values)
        else:
            decoder = self.networks["decoder"]
            spec = dict(decoder.inputs[0], shape=list(sparse.shape))
            packed.reshape(-1)[-512:] = vip.encode(sparse, spec).ravel()
            raw = decoder.run_raw([packed])
            outputs = [vip.decode(value, meta) for value, meta in zip(raw, decoder.outputs)]
        masks = next(out for out in outputs if out.size == 4 * 96 * 96).reshape(4, 96, 96)
        scores = next(out for out in outputs if out.size == 4).reshape(4)
        # Same stability test as the original SAM 3.1 single-mask decoder.
        area = np.count_nonzero(masks[0] > -0.05)
        if area and np.count_nonzero(masks[0] > 0.05) / area < 0.98:
            return masks[1 + np.argmax(scores[1:])]
        return masks[0]
