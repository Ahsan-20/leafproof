"""Runs inside the reader container: PaddleOCR-VL reads page images through the vLLM server.

    python /app/read.py <book> --pages 1,2,3 --server http://leafproof-server:8118/v1 [--chunk 32]
                                                                 -> /work/<book>/vl/NNNN.json
    python /app/read.py --warm-up --server ...                   downloads the client's models, reads a blank page

The JSON blocks (label, box, text, reading order) are kept as they come; leafproof/vl_draft.py turns them into the
draft. Finished pages are skipped, so a killed run resumes.
"""
import argparse
import tempfile
import time
from pathlib import Path

WORK = Path("/work")
SETTINGS = {
    "use_queues": True,          # the pipeline overlaps pages by itself: about twice as fast as page by page
    "layout_threshold": 0.2,     # default 0.3: at 0.2 fewer text blocks are missed, at the same speed
}


def reader(server: str):
    from paddleocr import PaddleOCRVL
    return PaddleOCRVL(vl_rec_backend="vllm-server", vl_rec_server_url=server, vl_rec_max_concurrency=16)


def warm_up(server: str) -> None:
    from PIL import Image, ImageDraw
    with tempfile.TemporaryDirectory() as tmp:
        img = Path(tmp) / "test.png"
        im = Image.new("RGB", (800, 1000), "white")
        ImageDraw.Draw(im).text((80, 80), "leafproof test page", fill="black")
        im.save(img)
        for _ in reader(server).predict([str(img)], **SETTINGS):
            print("page reader ready", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("book", nargs="?")
    ap.add_argument("--pages")
    ap.add_argument("--server", required=True)
    ap.add_argument("--chunk", type=int, default=32)
    ap.add_argument("--warm-up", action="store_true")
    a = ap.parse_args()
    if a.warm_up:
        return warm_up(a.server)
    d = WORK / a.book
    jobs = {str(d / "pages" / f"{int(p):04d}.png"): d / "vl" / f"{int(p):04d}.json" for p in a.pages.split(",")}
    paths = [src for src, dst in jobs.items() if not dst.exists()]
    pipe = reader(a.server)
    t0, n = time.time(), 0
    # In chunks: with a whole book in one call nothing is written for minutes, which looks like a hang and loses
    # more when the run dies.
    for k in range(0, len(paths), a.chunk):
        for r in pipe.predict(paths[k:k + a.chunk], **SETTINGS):
            dst = jobs[r["input_path"]]
            tmp = dst.with_suffix(".tmp.json")
            r.save_to_json(str(tmp))
            tmp.replace(dst)
            n += 1
    print(f"read {n} pages in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
