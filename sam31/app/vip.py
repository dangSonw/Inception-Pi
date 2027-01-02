"""A733 VIPLite inference with signed INT8 and fixed-point INT16 metadata."""

import ctypes as ct
from contextlib import contextmanager
import json
from pathlib import Path

import numpy as np

lib = None

def load_library():
    global lib
    if lib is not None:
        return
    lib = ct.CDLL(str(Path(__file__).with_name("native.so")))
    lib.sam_run.argtypes = [ct.c_char_p, ct.c_uint, ct.c_uint, ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_size_t)]
    lib.sam_run.restype = ct.c_int
    if hasattr(lib, "sam_open"):
        lib.sam_open.argtypes = [ct.c_char_p, ct.c_uint, ct.c_uint, ct.POINTER(ct.c_void_p)]
        lib.sam_open.restype = ct.c_int
        lib.sam_infer.argtypes = [ct.c_void_p, ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_size_t)]
        lib.sam_infer.restype = ct.c_int
        lib.sam_close.argtypes = [ct.c_void_p]
        lib.sam_close.restype = None
    if hasattr(lib, "sam_vit_stage"):
        lib.sam_vit_stage.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_size_t]
        lib.sam_vit_stage.restype = ct.c_int

DTYPES = {"i8": np.int8, "i16": np.int16}


def dtype_for(spec):
    if spec.get("dtype") == "float16":
        return np.float16
    return DTYPES[spec["quantize"]["qtype"]]


def encode(x, spec):
    if list(x.shape) != spec["shape"] or not np.isfinite(x).all():
        raise ValueError(spec["name"])
    dtype = dtype_for(spec)
    if dtype == np.float16:
        if (np.abs(x) > np.finfo(np.float16).max).any():
            raise ValueError(spec["name"])
        return np.ascontiguousarray(x, dtype=dtype)
    q = spec["quantize"]
    limits = np.iinfo(dtype)
    if "fl" in q:
        raw = x * (2.0 ** q["fl"])
    else:
        raw = x / q["scale"] + q["zero_point"]
    return np.ascontiguousarray(np.rint(raw).clip(limits.min, limits.max), dtype=dtype)


def decode(raw, spec):
    x = raw.astype(np.float32)
    if spec.get("dtype") == "float16":
        return x
    q = spec["quantize"]
    if "fl" in q:
        return x / (2.0 ** q["fl"])
    return (x - q["zero_point"]) * q["scale"]


def same_encoding(source, target):
    """Accept slightly different scales only if every code maps to itself."""
    first, second = source["quantize"], target["quantize"]
    if first["qtype"] != second["qtype"]:
        return False
    if "fl" in first or "fl" in second:
        return first.get("fl") == second.get("fl")
    if first["zero_point"] != second["zero_point"]:
        return False
    # Even the most distant code must change by less than half a step.
    limits = np.iinfo(DTYPES[first["qtype"]])
    return abs(first["scale"] / second["scale"] - 1) * (limits.max - limits.min) < 0.49


class Npu:
    def __init__(self, path):
        load_library()
        self.path = path.resolve()
        self.handle = ct.c_void_p()
        with path.open("rb") as f:
            header = f.read(12)
        if header[:4] != b"VPMN" or int.from_bytes(header[8:12], "little") != 0x1000003B:
            raise ValueError(f"Expected A733 NBG: {path}")
        meta = json.loads(path.with_suffix(".json").read_text())
        self.inputs = list(meta["Inputs"].values())
        self.outputs = list(meta["Outputs"].values())

    def run(self, requested, feed):
        inputs = [encode(feed[spec["name"]], spec) for spec in self.inputs]
        outputs = self.run_raw(inputs)
        return [decode(raw, spec) for raw, spec in zip(outputs, self.outputs)]

    def run_raw(self, inputs):
        if len(inputs) != len(self.inputs):
            raise ValueError(self.path.name)
        for raw, spec in zip(inputs, self.inputs):
            if (list(raw.shape) != spec["shape"] or raw.dtype != dtype_for(spec)
                    or not raw.flags.c_contiguous):
                raise ValueError(spec["name"])
        outputs = [np.empty(spec["shape"], dtype_for(spec)) for spec in self.outputs]
        arrays = inputs + outputs
        pointers = (ct.c_void_p * len(arrays))(*(a.ctypes.data for a in arrays))
        sizes = (ct.c_size_t * len(arrays))(*(a.nbytes for a in arrays))
        if self.handle:
            status = lib.sam_infer(self.handle, pointers, sizes)
        else:
            status = lib.sam_run(bytes(self.path), len(inputs), len(outputs), pointers, sizes)
        if status:
            raise RuntimeError(f"{self.path.name}: VIPLite status {status}")
        return outputs


def can_link_vit(stages):
    if not hasattr(lib, "sam_vit_stage") or not stages:
        return False
    spec = stages[0].inputs[0]
    for stage in stages:
        if not stage.handle or len(stage.inputs) != 1 or len(stage.outputs) != 1:
            return False
        for tensor in (stage.inputs[0], stage.outputs[0]):
            if tensor["shape"] != spec["shape"] or tensor["format"] != spec["format"]:
                return False
            if tensor["quantize"]["qtype"] != "i16":
                return False
        if not same_encoding(spec, stage.inputs[0]):
            return False
        spec = stage.outputs[0]
    return True


def run_linked_vit(stages, tokens, before_stage):
    src = encode(tokens, stages[0].inputs[0])
    dst = np.empty_like(src)
    previous = None
    for index, stage in enumerate(stages):
        before_stage()
        output = dst.ctypes.data if index == len(stages) - 1 else None
        status = lib.sam_vit_stage(stage.handle, previous, src.ctypes.data, output, src.nbytes)
        if status:
            raise RuntimeError(f"{stage.path.name}: VIPLite stage status {status}")
        previous = stage.handle
    return dst


@contextmanager
def prepared(networks):
    """Keep buffers and models on the calling thread across predictions."""
    networks = list(networks)
    if not hasattr(lib, "sam_open"):
        raise RuntimeError("Rebuild native.so from native.c to enable network caching")
    if any(net.handle for net in networks):
        raise RuntimeError("Networks are already active")
    if lib.vip_init():
        raise RuntimeError("VIPLite initialization failed")
    try:
        for net in networks:
            status = lib.sam_open(bytes(net.path), len(net.inputs), len(net.outputs), ct.byref(net.handle))
            if status:
                raise RuntimeError(f"{net.path.name}: VIPLite preparation status {status}")
        yield
    finally:
        for net in reversed(networks):
            if net.handle:
                lib.sam_close(net.handle)
                net.handle = ct.c_void_p()
        lib.vip_destroy()
