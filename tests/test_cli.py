"""Exercises the public CLI on tiny, locally generated motion and VFR fixtures."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

CLI = Path(__file__).resolve().parents[1] / "frame_review_ledger.py"


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root / "fixture.mkv"
        self.bundle = self.root / "frames"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=48x32:rate=5", "-frames:v", "7", "-c:v",
                        "ffv1", str(self.video)], check=True)

    def cli(self, *args, expected=0):
        p = subprocess.run([sys.executable, str(CLI), *map(str, args)],
                           capture_output=True, text=True)
        self.assertEqual(expected, p.returncode, (p.stdout, p.stderr))
        self.assertTrue(p.stdout.strip(), "CLI did not produce a JSON result")
        return json.loads(p.stdout)

    def prep(self, stride=1):
        return self.cli("prepare", self.video, self.bundle, "--every", stride)

    def entry(self, n, view="native", who="A"):
        return self.cli("note", self.bundle, n, "--view", view, "--reviewer", who,
                        "--note", "synthetic test entry")

    def log(self, name, *entries):
        path = self.root / name
        path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf8")
        return path

    def report(self, *args, expected=0):
        return self.cli("audit", self.video, self.bundle, *args, expected=expected)

    def test_prepare_samples_real_decoder_without_attesting(self):
        summary = self.prep(3)
        self.assertEqual([0, 3, 6], summary["sampled_indices"])
        self.assertEqual(7, summary["decoded_frames"])
        self.assertEqual(3, len(list(self.bundle.glob("*.png"))))
        empty = self.report("--require-native", expected=1)
        self.assertEqual(0, empty["native_reviewed"])
        self.assertEqual([[0, 6]], empty["missing_native_ranges"])

    def test_machine_readable_schemas_are_namespaced(self):
        self.prep()
        manifest = json.loads((self.bundle / "manifest.json").read_text())
        self.assertEqual("frame-review-ledger.bundle/1", manifest["schema"])
        note = self.entry(0)
        self.assertEqual("frame-review-ledger.observation/1", note["schema"])
        self.assertEqual("frame-review-ledger.coverage/1", self.report()["schema"])
        bad = dict(note, schema="another-project.observation/1")
        self.assertIn("schema", self.report(self.log("bad.jsonl", bad), expected=2)["error"])

    def test_overlapping_reviewers_and_modes_count_unique_frame_indexes(self):
        self.prep(2)
        log1 = self.log("a.jsonl", self.entry(0), self.entry(2, "preview"),
                        self.entry(4, "automatic"))
        log2 = self.log("b.jsonl", self.entry(0, who="B"), self.entry(6, who="B"))
        report = self.report(log1, log2)
        self.assertEqual((7, 4, 2, 1, 1), tuple(report[k] for k in
                         ("decoded_frames", "sampled_frames", "native_reviewed",
                          "preview_reviewed", "automatic_reported")))
        self.assertEqual([[1, 5]], report["missing_native_ranges"])

    def test_duplicate_receipts_are_not_a_second_review(self):
        self.prep(2)
        e = self.entry(0)
        bad = self.report(self.log("dup.jsonl", e, e), expected=2)
        self.assertIn("duplicate", bad["error"].lower())

    def test_changed_png_is_rejected(self):
        self.prep(2)
        e = self.entry(2)
        p = self.bundle / "frame-000000002.png"
        Image.new("RGB", (48, 32), "purple").save(p)
        self.assertIn("pixel", self.report(self.log("a.jsonl", e), expected=2)["error"])

    def test_new_cut_rejects_old_bundle_and_source_receipt(self):
        self.prep()
        e = self.entry(0)
        with self.video.open("ab") as f:
            f.write(b"changed-file")
        self.assertIn("source", self.report(self.log("a.jsonl", e), expected=2)["error"])

    def test_forged_denominator_is_rejected_by_redecode(self):
        self.prep(2)
        p = self.bundle / "manifest.json"
        m = json.loads(p.read_text())
        m["decoded_frames"] = 1
        m["samples"] = m["samples"][:1]
        p.write_text(json.dumps(m))
        self.assertIn("decoded", self.report(expected=2)["error"])

    def test_note_requires_sample_and_nonempty_observation(self):
        self.prep(4)
        for n, note in [(1, "visible"), (0, "  ")]:
            with self.subTest(n=n):
                self.cli("note", self.bundle, n, "--view", "native", "--reviewer",
                         "A", "--note", note, expected=2)

    def test_tampered_receipt_indexes_hashes_and_inputs(self):
        self.prep(2)
        e = self.entry(0)
        for update in ({"index": 1}, {"index": True}, {"rgb_sha256": "0" * 64},
                       {"source_sha256": "f" * 64}, {"index": -1},
                       {"view": "native-ish"}, {"note": ""}, {"reviewer": ""}):
            with self.subTest(update=update):
                self.report(self.log("bad.jsonl", dict(e, **update)), expected=2)

    def test_complete_review_allows_gate_but_not_a_quality_claim(self):
        self.prep()
        report = self.report(self.log("all.jsonl", *(self.entry(i) for i in range(7))),
                             "--require-native")
        self.assertTrue(report["native_coverage_complete"])
        self.assertEqual([], report["missing_native_ranges"])
        self.assertNotIn("quality_passed", report)

    def test_variable_rate_input_keeps_only_real_frames(self):
        vfr = self.root / "vfr.mkv"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(self.video),
                        "-vf", "select='eq(n,0)+eq(n,2)+eq(n,6)'", "-fps_mode", "passthrough",
                        "-c:v", "ffv1", str(vfr)], check=True)
        self.video = vfr
        self.assertEqual(3, self.prep()["decoded_frames"])
        self.assertEqual(3, self.report()["sampled_frames"])


if __name__ == "__main__":
    unittest.main()
