"""Runs inside the reader container: layout boxes and a second OCR for page images.

    python /app/detect.py <book> --pages 1,2,3 [--batch 4]      -> /work/<book>/layout/NNNN.json, witness/NNNN.json
    python /app/detect.py --warm-up                             downloads the models and tries them once

Boxes are in the pixel space of /work/<book>/pages/NNNN.png. Finished pages are skipped, so a killed run resumes.
Standalone on purpose: only paddleocr is needed.
"""
import argparse
import json
import tempfile
import time
from pathlib import Path

LAYOUT = "PP-DocLayout_plus-L"
OCR = {"text_detection_model_name": "PP-OCRv6_medium_det", "text_recognition_model_name": "PP-OCRv6_medium_rec"}
WORK = Path("/work")


def write(path: Path, data: dict) -> None:
    """Complete files only: the watchdog and a resumed run count them."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def layout_model():
    from paddleocr import LayoutDetection
    return LayoutDetection(model_name=LAYOUT, device="gpu:0")


def ocr_model():
    from paddleocr import PaddleOCR
    return PaddleOCR(**OCR, use_doc_orientation_classify=False, use_doc_unwarping=False,
                     use_textline_orientation=False, device="gpu:0")


def detect(model, images: list) -> list:
    res = model.predict([str(p) for p in images], batch_size=len(images), layout_nms=True)
    return [[{"label": b["label"], "score": round(float(b["score"]), 3),
              "bbox": [round(float(v), 1) for v in b["coordinate"]]} for b in r.json["res"]["boxes"]] for r in res]


def recognise(model, image: Path) -> list:
    r = model.predict(str(image))[0].json["res"]
    return [{"text": t, "score": round(float(s), 3), "box": [int(v) for v in b]}
            for t, s, b in zip(r["rec_texts"], r["rec_scores"], r["rec_boxes"])]


def warm_up() -> None:
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        img = Path(tmp) / "blank.png"
        Image.new("RGB", (800, 1000), "white").save(img)
        detect(layout_model(), [img])
        recognise(ocr_model(), img)
    print("layout and OCR models ready", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("book", nargs="?")
    ap.add_argument("--pages")
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--warm-up", action="store_true")
    a = ap.parse_args()
    if a.warm_up:
        return warm_up()
    d = WORK / a.book
    pages = [int(x) for x in a.pages.split(",")]

    todo = [p for p in pages if not (d / "layout" / f"{p:04d}.json").exists()]
    if todo:
        t0, model = time.time(), layout_model()
        for i in range(0, len(todo), a.batch):
            chunk = todo[i:i + a.batch]
            for p, boxes in zip(chunk, detect(model, [d / "pages" / f"{p:04d}.png" for p in chunk])):
                write(d / "layout" / f"{p:04d}.json", {"model": LAYOUT, "boxes": boxes})
        print(f"layout: {len(todo)} pages in {time.time() - t0:.0f}s", flush=True)

    todo = [p for p in pages if not (d / "witness" / f"{p:04d}.json").exists()]
    if todo:
        t0, model = time.time(), ocr_model()
        for p in todo:
            write(d / "witness" / f"{p:04d}.json",
                  {"model": "PP-OCRv6_medium", "lines": recognise(model, d / "pages" / f"{p:04d}.png")})
        print(f"second OCR: {len(todo)} pages in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
