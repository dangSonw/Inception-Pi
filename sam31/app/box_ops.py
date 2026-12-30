"""Geometry and mask selection shared by the A733 box predictors."""
from math import ceil, floor

import numpy as np


def validate_boxes(boxes, image_shape):
    h, w = image_shape[:2]
    boxes = np.asarray(boxes, dtype=np.float32)
    if boxes.size == 0:
        return boxes
    if boxes.ndim != 2 or boxes.shape[1] != 4 or not np.isfinite(boxes).all():
        raise ValueError("Expected a list of xyxy boxes")
    if any(not (0 <= x < u <= w and 0 <= y < v <= h) for x, y, u, v in boxes):
        raise ValueError("Boxes must lie within the image")
    return boxes


def crop_bounds(box, width, height, scale):
    """Preserve context at the image edges by shifting the entire crop inward."""
    x1, y1, x2, y2 = box
    side = max(round(scale * max(x2 - x1, y2 - y1)), ceil(x2) - floor(x1), ceil(y2) - floor(y1))
    w, h = min(side, width), min(side, height)
    left = max(0, min(width - w, round((x1 + x2 - w) / 2)))
    top = max(0, min(height - h, round((y1 + y2 - h) / 2)))
    return left, top, left + w, top + h

