"""Run SAM 3.1 Quality on an image with an explicit bounding-box prompt."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
import cv2
import numpy as np
from app.quality import Quality

ROOT = Path(__file__).resolve().parent
IMAGE = ROOT / "calibration" / "example.jpg"
MODEL = ROOT / "SAM 3.1 Quality.nb"
BOXES = [[377.32, 190.81, 492.57, 466.26]]  # x1, y1, x2, y2 in IMAGE pixels
OUTPUT = ROOT / "sam31_mask.png"


def main():
    image = cv2.imread(str(IMAGE))
    if image is None:
        raise FileNotFoundError(IMAGE)
    model = Quality(MODEL)
    try:
        masks = model.predict_many(image, BOXES)
    finally:
        model.close()
    if len(masks) != 1:
        raise ValueError("Set exactly one BOXES entry to save one mask")
    if not cv2.imwrite(str(OUTPUT), (np.asarray(masks[0]) > 0).astype(np.uint8) * 255):
        raise OSError(f"Cannot save {OUTPUT}")
    print(f"Mask saved: {OUTPUT}")


if __name__ == "__main__":
    main()
