"""SAM 3.1 semantic inference with VIPLite feature, fusion, and mask networks."""

import numpy as np


class SemanticVip:
    def __init__(self, folder, *, stages=("neck", "ground", "mask")):
        from app import vip

        self.networks = {name: vip.Npu(folder / f"{name}.nb") for name in stages}
        expected = {"neck": {"high", "mid", "low"},
                    "ground": {"scores", "coefficients", "memory"}, "mask": {"mask"},
                    "fusion": {"memory"}, "decoder": {"logits", "presence", "coefficients", "memory"}}
        self.outputs = {}
        for name, net in self.networks.items():
            keys = [item["name"].removeprefix("attach_").split("/")[0] for item in net.outputs]
            names = {"packed"} if name == "decoder" and keys == ["packed"] else expected[name]
            if set(keys) != names or len(keys) != len(names) or len(net.inputs) != 1:
                raise ValueError(f"Unexpected SAM semantic graph IO: {name}: {keys}")
            self.outputs[name] = keys

    def run(self, name, data):
        net = self.networks[name]
        data = np.asarray(data, dtype=np.float32).reshape(net.inputs[0]["shape"])
        result = net.run(None, {net.inputs[0]["name"]: data})
        if any(not np.isfinite(value).all() for value in result):
            raise RuntimeError(f"Nonfinite SAM output from VIPLite stage {name}")
        return dict(zip(self.outputs[name], result))

    def ground(self, low, words, ignored, *, graph="ground"):
        packed = np.zeros((256, 640), dtype=np.float32)
        packed[:, :576] = low.reshape(256, 576)
        packed[:, 576:608] = words.T
        packed[0, 608:] = ignored
        return self.run(graph, packed)

    def mask(self, high, mid, low, coefficient):
        packed = np.zeros((256, 12192), dtype=np.float32)
        packed[:, :9216] = high.reshape(256, 9216)
        packed[:, 9216:11520] = mid.reshape(256, 2304)
        packed[:, 11520:12096] = low.reshape(256, 576)
        packed[:, 12096] = coefficient
        return self.run("mask", packed)["mask"].reshape(96, 96)

    def predict(self, trunk, text, prompts, confidence):
        pyramid = self.run("neck", trunk)
        best, selected, winner = -1.0, None, None
        for index, label in enumerate(prompts):
            words = text["language_features"][:, index].numpy()
            ignored = text["language_mask"][index].numpy()
            if "decoder" in self.networks:
                fused = self.ground(pyramid["low"], words, ignored, graph="fusion")
                result = self.ground(fused["memory"], words, ignored, graph="decoder")
                if "packed" in result:
                    packed = result["packed"].reshape(777, 256)
                    result = {"logits": packed[0, :200], "presence": packed[0, 200:201],
                              "coefficients": packed[1:201], "memory": packed[201:].T}
                sigmoid = lambda value: 1.0 / (1.0 + np.exp(-np.clip(value, -80.0, 80.0)))
                scores = sigmoid(result["logits"].flatten()) * sigmoid(result["presence"].flatten()[0])
            else:
                result = self.ground(pyramid["low"], words, ignored)
                scores = result["scores"].flatten()
            query = int(scores.argmax())
            score = float(scores[query])
            if score > best:
                best, selected = score, label
                winner = (result["memory"], result["coefficients"].reshape(200, 256)[query])
        mask = self.mask(pyramid["high"], pyramid["mid"], *winner) if best >= confidence else None
        return best, selected, mask
