"""Measure text-only top-1 masks using TACO polygon annotations."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from time import perf_counter

from .text_sam import ROOT, Segmenter, cv2, np


def category_masks(frame, image, annotations):
    scale = np.array([frame.shape[1]/image["width"], frame.shape[0]/image["height"]])
    for annotation in annotations:
        mask = np.zeros(frame.shape[:2], np.uint8)
        for polygon in annotation["segmentation"]:
            vertices = np.asarray(polygon).reshape(-1, 2) * scale
            cv2.fillPoly(mask, [vertices.round().astype(np.int32)], 1)
        yield annotation["id"], mask != 0


def overlap(prediction, truth):
    return float(np.count_nonzero(prediction & truth) / np.count_nonzero(prediction | truth))


def benchmark(args):
    data = json.loads(args.annotations.read_bytes())
    images = {row["id"]: row for row in data["images"]}
    annotations = {row["id"]: row for row in data["annotations"]}
    names = {row["id"]: row["name"] for row in data["categories"]}
    by_class = defaultdict(list)
    for ann in annotations.values():
        by_class[ann["image_id"], ann["category_id"]].append(ann)
    folder = ROOT / "sam31/calibration"
    calibration = folder / "export_images"
    items = [json.loads((folder / "example.json").read_bytes()),
             *json.loads((calibration / "samples.json").read_bytes())]
    start = perf_counter()
    model = Segmenter(size=args.cpu or 336, npu=not args.cpu)
    init_seconds = perf_counter() - start
    print("model init", round(init_seconds, 3), flush=True)
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "frames.jsonl").write_text("", encoding="utf-8")
    rows = []
    try:
        for item in items[:args.limit]:
            ann = annotations[item["annotation_id"]]
            image = images[item["image_id"]]
            if ann["image_id"] != image["id"] or names[ann["category_id"]] != item["label"]:
                raise ValueError(f"TACO metadata mismatch: {item['name']}")
            path = folder / "example.jpg" if item["split"] == "test" else calibration / (item["name"] + ".jpg")
            frame = cv2.imread(str(path))
            if frame is None:
                raise ValueError(f"Image could not be read: {path}")
            pred, info = model.predict(frame, [item["label"].lower()], args.conf)
            overlaps = {key: overlap(pred, truth) for key, truth in
                        category_masks(frame, image, by_class[ann["image_id"], ann["category_id"]])}
            best_id = max(overlaps, key=overlaps.get) if pred.any() else None
            row = {"name": item["name"], "split": item["split"], "annotation_id": ann["id"],
                   "matches": len(overlaps), "best_id": best_id, "returned": bool(pred.any()),
                   "exact_iou": overlaps[ann["id"]], "class_iou": max(overlaps.values()), **info}
            rows.append(row)
            if args.output:
                if not cv2.imwrite(str(args.output / (item["name"] + ".png")), pred.astype(np.uint8)*255):
                    raise OSError(f"Could not save mask: {item['name']}")
                with (args.output / "frames.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row) + "\n")
            print(json.dumps(row), flush=True)
    finally:
        model.close()
    summary = {"image_size": args.cpu or 336, "engine": "CPU" if args.cpu else "VIPLite+CPU",
               "confidence": args.conf, "init_seconds": init_seconds, "splits": {}}
    for split in ("test", "cal"):
        selected = [row for row in rows if row["split"] == split]
        if not selected:
            continue
        times = [row["seconds"] for row in selected]
        stats = {"frames": len(selected), "returned": sum(row["returned"] for row in selected),
                 "mean_seconds": float(np.mean(times)), "median_seconds": float(np.median(times))}
        for metric in ("exact_iou", "class_iou"):
            stats[metric] = float(np.mean([row[metric] for row in selected]))
            stats[metric + "_at_least_0.5"] = sum(row[metric] >= .5 for row in selected)
        summary["splits"][split] = stats
    if args.output:
        (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--annotations", type=Path, default=ROOT/".run/taco-eval.json")
    parser.add_argument("--cpu", type=int, choices=[336, 504, 672])
    parser.add_argument("--limit", type=int, default=17)
    parser.add_argument("--conf", type=float, default=.3)
    parser.add_argument("--output", type=Path)
    benchmark(parser.parse_args())
