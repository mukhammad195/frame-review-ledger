#!/usr/bin/env python3
"""Reconcile per-frame visual review claims with an actual video export."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

BUNDLE = "frame-review-ledger.bundle/1"
RANGED_BUNDLE = "frame-review-ledger.bundle/2"
NOTE = "frame-review-ledger.observation/1"
VIEWS = ("native", "preview", "automatic")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def require(condition, why):
    if not condition:
        raise ValueError(why)


def sha_file(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def digest_rgb(size, pixels):
    h = hashlib.sha256(f"RGB24:{size[0]}x{size[1]}\n".encode("ascii"))
    h.update(pixels)
    return h.hexdigest()


def decode(source, consume):
    """Consume every decoded frame in display order. Never infer counts from FPS."""
    require(source.is_file(), "source must be a local file")
    ffmpeg = shutil.which("ffmpeg")
    require(ffmpeg, "ffmpeg executable not found")
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
           "-protocol_whitelist", "file,pipe", "-i", str(source.resolve()),
           "-map", "0:V:0", "-fps_mode", "passthrough", "-noautoscale",
           "-f", "image2pipe", "-c:v", "ppm", "-pix_fmt", "rgb24", "pipe:1"]
    n = 0
    # FFmpeg's P6 encoder emits these three bounded lines, then exactly w*h*3
    # bytes. Do not look for a delimiter inside the binary pixel payload.
    with tempfile.TemporaryFile() as err, subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=err) as proc:
        try:
            stream = proc.stdout
            while tag := stream.readline(16):
                require(tag == b"P6\n", "unexpected decoder image header")
                dims = stream.readline(80).split()
                require(len(dims) == 2, "unexpected decoder dimensions")
                w, h = map(int, dims)
                require(w > 0 and h > 0 and w * h <= 64_000_000,
                        "invalid frame size or frame exceeds 64 megapixels")
                require(stream.readline(16) == b"255\n", "unsupported pixel depth")
                pixels = stream.read(w * h * 3)
                require(len(pixels) == w * h * 3, "truncated pixel payload")
                consume(n, (w, h), pixels)
                n += 1
            if proc.wait() != 0:
                err.seek(0)
                raise ValueError("FFmpeg decode failed: " +
                                 err.read(1200).decode("utf8", "replace").strip())
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
    require(n > 0, "source produced no video frames")
    return n


def png_path(bundle, i):
    return bundle / f"frame-{i:09d}.png"


def sample(i, size, rgb):
    return dict(index=i, width=size[0], height=size[1], rgb_sha256=digest_rgb(size, rgb))


def parse_range(value):
    match = re.fullmatch(r"([0-9]+):([0-9]+)", value)
    require(match, "--range must be START:END (inclusive, zero-based indexes)")
    start, end = map(int, match.groups())
    require(start <= end, "--range START must not exceed END")
    return start, end


def bounds(manifest):
    return manifest.get("frame_range", (0, manifest["decoded_frames"] - 1))


def prepare(args):
    ranged = args.frame_range is not None
    start, end = parse_range(args.frame_range) if ranged else (0, None)
    every = args.every if args.every is not None else (1 if ranged else 30)
    require(every > 0, "--every must be positive")
    require(not args.bundle.exists(), "output already exists; use a new directory")
    origin = sha_file(args.video)
    samples = []
    # A failed decode leaves no plausible manifest or partially valid bundle.
    with tempfile.TemporaryDirectory(dir=args.bundle.parent) as tmp:
        stage = Path(tmp)

        def capture(i, size, rgb):
            if i >= start and (end is None or i <= end) and (i - start) % every == 0:
                Image.frombytes("RGB", size, rgb).save(png_path(stage, i))
                samples.append(sample(i, size, rgb))

        n = decode(args.video, capture)
        require(sha_file(args.video) == origin, "source changed during decode")
        require(end is None or end < n, f"range extends beyond {n} decoded frames")
        manifest = dict(schema=RANGED_BUNDLE if ranged else BUNDLE, source_sha256=origin,
                        every=every, decoded_frames=n, samples=samples)
        if ranged:
            manifest["frame_range"] = [start, end]
        (stage / "manifest.json").write_text(json.dumps(manifest) + "\n", encoding="utf8")
        args.bundle.mkdir()  # Exclusive: don't replace an existing directory.
        for item in samples:
            src = png_path(stage, item["index"])
            src.rename(args.bundle / src.name)
        (stage / "manifest.json").rename(args.bundle / "manifest.json")
    return {"decoded_frames": n, "sampled_indices": [s["index"] for s in samples],
            "source_sha256": origin}


def unique_keys(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, f"duplicate JSON field: {k}")
        result[k] = v
    return result


def load_json(text):
    return json.loads(text, object_pairs_hook=unique_keys)


def integer(x):
    return type(x) is int


def load_manifest(bundle):
    path = bundle / "manifest.json"
    require(path.is_file() and not path.is_symlink(), "missing or linked manifest")
    m = load_json(path.read_text(encoding="utf8"))
    require(isinstance(m, dict) and m.get("schema") in (BUNDLE, RANGED_BUNDLE),
            "unknown bundle schema")
    n, step, rows = m.get("decoded_frames"), m.get("every"), m.get("samples")
    require(integer(n) and n > 0 and integer(step) and step > 0, "invalid decoded count/stride")
    require(DIGEST.fullmatch(str(m.get("source_sha256", ""))), "invalid source digest")
    if m["schema"] == RANGED_BUNDLE:
        limits = m.get("frame_range")
        require(isinstance(limits, list) and len(limits) == 2 and all(map(integer, limits))
                and 0 <= limits[0] <= limits[1] < n, "invalid bundle frame range")
    else:
        require("frame_range" not in m, "whole-video v1 bundle cannot declare a frame range")
    start, end = bounds(m)
    require(isinstance(rows, list) and len(rows) == (end - start) // step + 1,
            "sample count inconsistent with decoded range and stride")
    for j, row in enumerate(rows):
        require(isinstance(row, dict) and set(row) == {"index", "width", "height", "rgb_sha256"},
                "invalid sample record")
        require(integer(row["index"]) and row["index"] == start + j * step,
                "invalid or duplicate frame index")
        require(all(integer(row[k]) and row[k] > 0 for k in ("width", "height"))
                and DIGEST.fullmatch(str(row["rgb_sha256"])), "invalid sample geometry/digest")
    return m


def verify_image(bundle, row):
    path = png_path(bundle, row["index"])
    require(path.is_file() and not path.is_symlink(), f"missing or linked image: {path.name}")
    with Image.open(path) as im:
        require(im.format == "PNG" and im.mode == "RGB" and
                im.size == (row["width"], row["height"]) and getattr(im, "n_frames", 1) == 1,
                f"unexpected image format or dimensions: {path.name}")
        require(digest_rgb(im.size, im.tobytes()) == row["rgb_sha256"],
                f"pixels do not match recorded frame: {path.name}")


def text_field(value):
    return isinstance(value, str) and bool(value.strip())


def make_note(args):
    m = load_manifest(args.bundle)
    require(text_field(args.reviewer) and text_field(args.note), "reviewer and note cannot be empty")
    start, end = bounds(m)
    offset = args.index - start
    require(start <= args.index <= end and offset % m["every"] == 0,
            "index was not sampled in this bundle")
    row = m["samples"][offset // m["every"]]
    verify_image(args.bundle, row)
    return dict(schema=NOTE, source_sha256=m["source_sha256"], index=args.index,
                rgb_sha256=row["rgb_sha256"], reviewer=args.reviewer.strip(),
                view=args.view, note=args.note.strip())


def missing_ranges(total, seen):
    start, gaps = 0, []
    for i in sorted(seen):
        if start < i:
            gaps.append([start, i - 1])
        start = i + 1
    if start < total:
        gaps.append([start, total - 1])
    return gaps


def audit(args):
    origin = sha_file(args.video)
    # Overlap is legitimate; keep *every* supplied PNG for verification, but
    # count its absolute source index only once when calculating coverage.
    rows, counts = {}, set()
    for bundle in (args.bundle, *args.other_bundles):
        m = load_manifest(bundle)
        require(m["source_sha256"] == origin, "bundle belongs to a different source file")
        counts.add(m["decoded_frames"])
        for row in m["samples"]:
            rows.setdefault(row["index"], []).append((bundle, row))

    def check(i, size, rgb):
        if i in rows:
            actual = sample(i, size, rgb)
            for bundle, declaration in rows[i]:
                require(actual == declaration, f"source pixels differ at frame {i}")
                verify_image(bundle, declaration)

    n = decode(args.video, check)
    require(counts == {n}, f"decoded {n} frames; manifest counts: {sorted(counts)}")
    require(sha_file(args.video) == origin, "source changed during audit")
    seen, keys = {mode: set() for mode in VIEWS}, set()
    for path in args.ledgers:
        with path.open(encoding="utf8") as stream:
            for line_number, line in enumerate(stream, 1):
                try:
                    r = load_json(line)
                    require(isinstance(r, dict) and r.get("schema") == NOTE, "wrong note schema")
                    require(r.get("source_sha256") == origin, "note belongs to a different source")
                    i = r.get("index")
                    require(integer(i) and i in rows, "invalid or unsampled note index")
                    # Every declaration at this index has matched the same source pixels.
                    require(r.get("rgb_sha256") == rows[i][0][1]["rgb_sha256"], "stale frame digest")
                    view, who = r.get("view"), r.get("reviewer")
                    require(view in VIEWS and text_field(who) and text_field(r.get("note")),
                            "invalid mode, reviewer or note")
                    key = (who.strip(), i, view)
                    require(key not in keys, "duplicate reviewer/index/mode")
                except ValueError as exc:
                    raise ValueError(f"{path.name}:{line_number}: {exc}") from exc
                keys.add(key)
                seen[view].add(i)
    native = seen["native"]
    return dict(schema="frame-review-ledger.coverage/1", source_sha256=origin, decoded_frames=n,
                sampled_frames=len(rows), native_reviewed=len(native),
                preview_reviewed=len(seen["preview"]), automatic_reported=len(seen["automatic"]),
                native_coverage_complete=len(native) == n, missing_native_ranges=missing_ranges(n, native))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="command", required=True)
    prep = subs.add_parser("prepare", help="decode a local video and export selected native-size PNGs")
    prep.add_argument("video", type=Path)
    prep.add_argument("bundle", type=Path)
    prep.add_argument("--range", dest="frame_range", metavar="START:END",
                      help="inclusive range of absolute decoded frame indexes (zero-based)")
    prep.add_argument("--every", type=int,
                      help="stride from the first selected index (default: 30, or 1 with --range)")
    note = subs.add_parser("note", help="emit one reviewer or automatic check record as JSONL")
    note.add_argument("bundle", type=Path)
    note.add_argument("index", type=int)
    note.add_argument("--view", choices=VIEWS, required=True)
    note.add_argument("--reviewer", required=True)
    note.add_argument("--note", required=True)
    verify = subs.add_parser("audit", help="redecode, verify exports and merge review logs")
    verify.add_argument("video", type=Path)
    verify.add_argument("bundle", type=Path)
    verify.add_argument("ledgers", nargs="*", type=Path)
    verify.add_argument("--also-bundle", action="append", dest="other_bundles",
                        default=[], type=Path, metavar="DIR",
                        help="additional bundle for the same video (repeatable; overlap allowed)")
    verify.add_argument("--require-native", action="store_true", help="exit 1 if coverage is incomplete")
    args = p.parse_args()
    try:
        result = {"prepare": prepare, "note": make_note, "audit": audit}[args.command](args)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        return 2
    print(json.dumps(result, ensure_ascii=True))
    return int(args.command == "audit" and args.require_native and not result["native_coverage_complete"])


if __name__ == "__main__":
    sys.exit(main())
