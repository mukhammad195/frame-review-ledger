# FrameReviewLedger

**Decoded ≠ exported ≠ reviewed.** FrameReviewLedger is a local CLI for reconciling per-frame review notes from multiple reviewers against a specific video export. It reports the exact frame indexes that have no native-size review claim, even when everyone reviewed the same attractive sample. It doesn't watch the video for you.

Use it when deciding whether a new render needs another inspection, checking a partner's sample coverage, or preventing an old shot's notes from clearing a new export. No network service, API key, model, or licensed footage is required.

## Install

Use Python **3.11+** and install FFmpeg separately. Its `ffmpeg` executable must be on your PATH and support `-fps_mode passthrough` (for example FFmpeg 6 or 7). To install from this repository:

```sh
git clone https://github.com/mukhammad195/frame-review-ledger.git
cd frame-review-ledger
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
frame-review-ledger --help
```

These are POSIX shell commands; use `.\.venv\Scripts\Activate.ps1` for activation in Windows PowerShell. On Debian/Ubuntu, `sudo apt install ffmpeg python3-venv` provides the system tools. Pip installs the Python dependency (Pillow), not the FFmpeg executable. Once the environment is active, the command works from any directory. All media processing is local.

Direct execution is still supported: from a checkout with Pillow and FFmpeg installed, substitute `python3 frame_review_ledger.py` for `frame-review-ledger` in any command below. No package install is needed in that mode.

## Try it

The following creates a seven-frame *synthetic* clip and exports frames **0, 3, 6**. Use a new/nonexistent output directory. Commands below use POSIX shell syntax.

```sh
ffmpeg -nostdin -v error -f lavfi -i testsrc2=size=48x32:rate=5 -frames:v 7 -c:v ffv1 demo.mkv
frame-review-ledger prepare demo.mkv demo-frames --every 3
frame-review-ledger audit demo.mkv demo-frames
```

The last result includes `decoded_frames: 7`, `sampled_frames: 3`, `native_reviewed: 0`, and `missing_native_ranges: [[0,6]]` (zero-based, inclusive). **Preparing the bundle records no reviews.**

Open `demo-frames/frame-000000000.png` in your viewer and inspect it at native resolution. Only if you actually did so, issue an observation with your own note:

```sh
frame-review-ledger note demo-frames 0 --reviewer editor-a --view native --note "Replace with what you observed" >> alice.jsonl
frame-review-ledger audit demo.mkv demo-frames alice.jsonl
```

In this example the number of native-size claims becomes **1/7**, not 1/3. For a full review, use `--every 1` from the start. A thumbnail, contact-sheet image or cropped detail counts as `preview`, not `native`. For a purely programmatic measurement use `automatic`. The tool does not run any such measurement itself.

### Multiple reviewers and CI

Distribute the same bundle and keep separate JSONL files. Use stable, distinct reviewer labels; do not include contact details. Merge *reports*, not percentages:

```sh
frame-review-ledger audit movie.mp4 frames anna.jsonl boris.jsonl --require-native
```

### Independent frame-review packets

A coordinator can export only the PNGs each reviewer needs. Collaborators who already have the same original video can prepare their own packets independently. For the seven-frame synthetic clip above:

```sh
frame-review-ledger prepare demo.mkv left-frames --range 0:3
frame-review-ledger prepare demo.mkv right-frames --range 4:6
```

Send reviewers their respective folder, including its manifest. They can use `note` without downloading the video or any other reviewer's frames. Indexes are absolute: the right-hand packet starts at frame 4, not 0. For example, **only after actually inspecting the respective frames**, record your observations:

```sh
frame-review-ledger note left-frames 3 --view native --reviewer alice --note "Replace with your observation" >> alice.jsonl
frame-review-ledger note right-frames 4 --view native --reviewer boris --note "Replace with your observation" >> boris.jsonl
```

On the auditing machine, gather the notes, the participating bundles and the original source:

```sh
frame-review-ledger audit demo.mkv left-frames alice.jsonl boris.jsonl --also-bundle right-frames --require-native
```

With those two notes the result is **7 sampled, 2 native-size claims out of 7**, missing `[[0,2],[5,6]]`, exit 1. Repeat `--also-bundle DIR` for more packets. A claim outside every supplied packet is invalid. Overlap is allowed: every supplied copy is verified, even if another copy is intact, and each source index counts only once.

`--range START:END` includes both zero-based endpoints. The default stride with an explicit range is 1. `--range 1:6 --every 3` selects indexes 1 and 4. A range extending outside the decoded video is rejected, not clipped. Without a range, the original default stride of 30 and v1 whole-video manifest format are unchanged. The new auditor accepts v1 and v2 ranged bundles together. Earlier auditors do not read v2 bundles; the note format has not changed.

Each `prepare` still decodes the full source: packets save disk space and transfer bandwidth, not the work of finding the true denominator. A combined `audit` decodes the source **once** and verifies every supplied PNG against it. Use the same immutable video, not trimmed or re-encoded subclips. Coverage is always measured against that entire video, never just the assigned ranges.

If both reviewers inspected frame 10, it counts **once** for that mode. Repeating the same reviewer/index/mode is an invalid duplicate, even across files. To correct a mistaken note for that key, edit the original line rather than appending a second one. A frame can be recorded in more than one mode; **do not add the three coverage counts**. Frame indexes, not timestamps or image uniqueness, define the denominator. Two identical-looking frames at different indexes require separate notes for full coverage.

| Exit from `audit` | Meaning |
| --- | --- |
| 0 | Valid evidence. If `--require-native` is set, every decoded index has a native-size claim. |
| 1 | Evidence is valid but required native-size coverage is incomplete. See `missing_native_ranges`. |
| 2 | Stale, malformed, duplicate or unverifiable evidence; input/decode error. Do not use partial counts. |

Successful commands and data errors emit one JSON object on stdout. CLI usage errors use argparse on stderr. Review logs contain only the JSON lines from successful `note` commands. An error redirected into the log will be rejected, not silently counted.

## What gets verified

* `prepare` decodes the first non-cover-art video stream in presentation order, without manufacturing frames at an average FPS. It exports native-size RGB PNGs at the requested stride/range and records source-file SHA-256, sampled indexes, dimensions and RGB digests. It does not export audio.
* `note` checks the sampled PNG against the manifest. It records **a self-reported observation**, not a generated pass/fail verdict. The tool does not open the image, identify the reviewer, or certify their attention.
* `audit` checks the source-file digest, decodes the entire stream again, verifies the real frame count, compares sampled source pixels against the PNGs and notes, rejects incompatible entries, then calculates the union of observed indexes. Even a manifest edited to reduce the denominator must match the fresh decode.

Hashes bind outputs to bytes and prevent ordinary stale-file mistakes; they aren't digital signatures. An invented observation with valid identifiers can still pass. Native means a reviewer's claim about viewing the **complete decoded RGB image at native size**, not proof of playback speed, HDR accuracy, motion quality, display scale or human review. A defect found in every frame can yield 100% coverage; read findings separately.

## Practical limits

Use trusted local, self-contained media; this is a review utility, not a service for processing untrusted uploads. Input protocols are restricted to file/pipe, but a local playlist or reference movie may still refer to other local files. Do not process untrusted playlists; use OS-level isolation for untrusted media. Decoding is CPU work. Every capture/verification makes a full pass. Only selected frames are written, but `--every 1` on a long 4K video can consume significant disk. Frames above 64 megapixels are rejected. Different FFmpeg builds, color conversions or rotation metadata can affect RGB; pin the same decoder/build for reproducible teams. It counts the frames FFmpeg can decode from this export, not the frames you *intended* to render. Check expected length separately. A new container, even with identical visible pixels, is conservatively a distinct source.

Keep real media, exports, notes and manifests private unless you have permission to share them. Build reports with synthetic samples for bug reports.

## Development

```sh
python3 -m unittest discover -s tests -v
```

The suite makes real tiny FFV1 clips with FFmpeg (including variable frame intervals), invokes the public CLI, and checks positive cases and rejected evidence. The supplied GitHub Actions configuration runs the same suite on push and PR using a standard Ubuntu runner with read-only repository permissions. A local pass is not a hosted CI run.

## Related tools

* [gedouluhui/FrameLedger](https://github.com/gedouluhui/frameledger) audits timestamp/PTS sampling contracts for video datasets. Use it for evidence of which frame a timestamp selected. FrameReviewLedger instead tracks which native frames have individual reviewer observations and which do not; its indexes are not timestamp contracts. The projects are independent.

* [video-inspect](https://github.com/trincio/video-inspect) selects interesting frames and builds contact sheets. Choosing a frame is a different operation from recording its review.
* [Visual QA](https://github.com/AntreasAntoniou/visual-qa) organizes screenshot-based design reviews. Its manifest check does not re-decode a specific video.
* [Frameinsight](https://github.com/frameinsight/frameinsight-annotator) is a full tracking/annotation editor. This CLI keeps no labels or tracking models.
* [media-tools](https://github.com/craft-agent/media-tools/blob/main/docs/conventions.md) documents counting actually decoded frames; [FFmpeg](https://ffmpeg.org/ffmpeg.html) provides the decoder used here.

Original code prepared with AI assistance. Licensed under the [MIT License](LICENSE); FFmpeg and Pillow retain their own licenses and are not bundled.
