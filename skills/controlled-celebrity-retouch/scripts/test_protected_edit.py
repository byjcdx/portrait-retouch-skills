#!/usr/bin/env python3
"""Offline invariant tests. No portraits, remote calls, credentials or paid generation."""
import base64
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

import numpy as np
from PIL import Image, ImageCms

import protected_edit as pe
import openai_mask_background as api


class ControlledEditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        self.source = np.random.default_rng(19).integers(30, 160, (5, 7, 3), dtype=np.uint8)
        self.background = np.full((5, 7, 3), (210, 10, 235), dtype=np.uint8)
        self.alpha = np.zeros((5, 7), np.uint8)
        self.alpha[1:4, 2:5] = 255
        self.alpha[1:4, [1, 5]] = 128
        self.hard = np.where(self.alpha == 255, 255, 0).astype(np.uint8)
        self.edit = np.where(self.alpha < 255, 255, 0).astype(np.uint8)
        self.edit[0] = 0  # Preserve a specified strip of original environment.
        self.paths = {}
        for name, a in (("source", self.source), ("background", self.background),
                        ("alpha", self.alpha), ("hard", self.hard), ("edit", self.edit)):
            path = self.root / (name + ".png")
            Image.fromarray(a).save(path, **({"icc_profile": self.profile} if a.ndim == 3 else {}))
            self.paths[name] = path

    def compose(self, name="bundle", **kw):
        return pe.compose(**{**self.paths, **kw}, out=self.root / name)

    def test_source_protected_and_background_limited(self):
        bundle = self.compose()
        final = np.array(Image.open(bundle / "final.png"))
        np.testing.assert_array_equal(final[self.hard == 255], self.source[self.hard == 255])
        np.testing.assert_array_equal(final[0], self.source[0])
        np.testing.assert_array_equal(final[4], self.background[4])
        report = json.loads((bundle / "manifest.json").read_text())
        self.assertEqual(report["unapproved_background_change"]["changed_pixels"], 0)
        self.assertTrue(report["protection_passed"])
        self.assertIn("pending", report["visual_review"])
        self.assertEqual(pe.digest(self.paths["source"]), report["files"]["source"]["sha256"])

    def test_edge_uses_linear_light_not_gamma_encoded_mix(self):
        s = np.full((1, 1, 3), 255, np.uint8)
        b = np.zeros_like(s)
        got = pe.blend(s, b, np.full((1, 1), 128, np.uint8), np.ones((1, 1), bool))
        np.testing.assert_array_equal(got, np.full((1, 1, 3), 188, np.uint8))

    def test_one_channel_one_pixel_tampering_detected_on_disk_and_cli(self):
        bundle = self.compose()
        tampered, _ = pe.read_rgb(bundle / "background-only.png")
        tampered[2, 3, 1] += 1
        path = self.root / "tampered.png"
        pe.save_rgb(path, tampered, self.profile)
        self.assertFalse(pe.verify(self.paths["source"], path, self.paths["hard"], self.root / "check"))
        r = json.loads((self.root / "check/report.json").read_text())
        self.assertEqual(r["metrics"]["changed_pixels"], 1)
        self.assertEqual(r["metrics"]["max_channel_error"], 1)
        proc = subprocess.run([sys.executable, str(Path(pe.__file__)), "verify", "--reference",
                               str(self.paths["source"]), "--candidate", str(path), "--hard",
                               str(self.paths["hard"]), "--out", str(self.root / "cli-check")], capture_output=True)
        self.assertEqual(proc.returncode, 1)

    def test_adjustment_locality_toggle_and_reconstruction(self):
        mask = np.zeros((5, 7), np.uint8)
        mask[2, 3] = 255
        Image.fromarray(mask).save(self.root / "skin.png")
        config = self.root / "layers.json"
        pe.write_json(config, [{"name": "test exposure", "enabled": True, "kind": "exposure", "ev": .5, "mask": "skin.png"}])
        bundle = self.compose(adjustments=config)
        final, _ = pe.read_rgb(bundle / "final.png")
        baseline, _ = pe.read_rgb(bundle / "background-only.png")
        self.assertTrue((final[2, 3] != baseline[2, 3]).any())
        np.testing.assert_array_equal(final[mask == 0], baseline[mask == 0])
        off = pe.render(bundle, self.root / "off", disable_adjustments=True)
        np.testing.assert_array_equal(np.array(Image.open(off / "final.png")), baseline)
        pe.write_json(bundle / "adjustments.json", [{**json.loads((bundle / "adjustments.json").read_text())[0], "enabled": False}])
        off2 = pe.render(bundle, self.root / "off2")
        np.testing.assert_array_equal(np.array(Image.open(off2 / "final.png")), baseline)

    def test_source_bundle_modification_prevents_render(self):
        bundle = self.compose()
        (bundle / "source.png").write_bytes(b"changed source")
        with self.assertRaisesRegex(ValueError, "Bundle input changed"):
            pe.render(bundle, self.root / "rerender")

    def test_empty_overlap_and_invalid_critical_masks_rejected(self):
        for case, changes in (
            ("empty", {"hard": np.zeros_like(self.hard)}),
            ("overlap", {"edit": np.full_like(self.edit, 255)}),
            ("soft-hard", {"hard": np.where(self.alpha > 0, 255, 0).astype(np.uint8)}),
            ("bad-binary", {"edit": np.full_like(self.edit, 127)}),
            ("bad-critical", {"critical": np.full_like(self.edit, 255)}),
        ):
            with self.subTest(case=case):
                paths = {}
                for key, a in changes.items():
                    path = self.root / f"{case}-{key}.png"
                    Image.fromarray(a).save(path)
                    paths[key] = path
                with self.assertRaises(ValueError):
                    self.compose(name=case, **paths)

    def test_size_and_icc_mismatches_rejected(self):
        size_path = self.root / "small.png"
        pe.save_rgb(size_path, self.background[:3], self.profile)
        with self.assertRaisesRegex(ValueError, "match baseline"):
            self.compose(background=size_path)
        # An ICC profile with a changed timestamp remains valid sRGB, but has different bytes.
        other_profile = bytearray(self.profile)
        other_profile[35] = (other_profile[35] + 1) % 60
        icc_path = self.root / "other-icc.png"
        pe.save_rgb(icc_path, self.background, bytes(other_profile))
        with self.assertRaisesRegex(ValueError, "match baseline"):
            self.compose(background=icc_path)
        with self.assertRaisesRegex(ValueError, "identical dimensions"):
            pe.verify(self.paths["source"], icc_path, self.paths["hard"], self.root / "bad-icc-check")

    def test_adjustment_spill_nonfinite_and_invalid_type_rejected(self):
        Image.fromarray(np.full_like(self.alpha, 255)).save(self.root / "spill.png")
        for case, layer in (
            ("spill", {"kind": "exposure", "ev": .2, "mask": "spill.png"}),
            ("nan", {"kind": "exposure", "ev": float("nan"), "mask": "hard.png"}),
            ("bad-kind", {"kind": "generate-skin", "mask": "hard.png"}),
            ("bad-enable", {"kind": "exposure", "ev": .2, "enabled": "false", "mask": "hard.png"}),
        ):
            config = self.root / f"{case}.json"
            pe.write_json(config, [layer])
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.compose(name=case, adjustments=config)

    def test_rgb_gain_and_clipping_report(self):
        config = self.root / "rgb.json"
        pe.write_json(config, [{"kind": "rgb_gain", "gain": [16, 1, 1], "mask": "hard.png"}])
        bundle = self.compose(adjustments=config)
        report = json.loads((bundle / "manifest.json").read_text())
        self.assertGreater(report["adjustment_audit"][0]["clipped_channels"], 0)
        self.assertEqual(report["adjustment_spill"]["changed_pixels"], 0)

    def test_api_mask_direction_and_cutout_rgb_discarded(self):
        paths = {k: v for k, v in self.paths.items() if k != "background"}
        masks = pe.build_masks(**paths, out=self.root / "masks")
        rgba = np.array(Image.open(masks / "api-mask.png"))
        np.testing.assert_array_equal(rgba[:, :, 3], 255 - self.edit)
        cutout = self.root / "cutout.png"
        Image.fromarray(np.dstack((self.background, self.alpha))).save(cutout)
        result = pe.extract_alpha(cutout, self.root / "extracted")
        np.testing.assert_array_equal(np.array(Image.open(result / "alpha.png")), self.alpha)
        self.assertTrue(json.loads((result / "provenance.json").read_text())["rgb_discarded"])

    def test_normalize_preserves_original_bytes_and_profile_match(self):
        raw = self.root / "unprofiled.png"
        Image.fromarray(self.source).save(raw)
        with self.assertRaisesRegex(ValueError, "Missing ICC"):
            pe.normalize(raw, self.root / "no-assumption")
        folder = pe.normalize(raw, self.root / "normalized", assume_srgb=True, match_profile=self.paths["source"])
        self.assertEqual((folder / "original.bin").read_bytes(), raw.read_bytes())
        rgb, icc = pe.read_rgb(folder / "baseline.png")
        np.testing.assert_array_equal(rgb, self.source)
        self.assertEqual(icc, self.profile)

    def test_orientation_is_fixed_before_masks(self):
        raw = self.root / "rotated.jpg"
        exif = Image.Exif()
        exif[274] = 6
        Image.fromarray(self.source).save(raw, exif=exif, icc_profile=self.profile)
        folder = pe.normalize(raw, self.root / "oriented")
        rgb, _ = pe.read_rgb(folder / "baseline.png")
        self.assertEqual(rgb.shape, (7, 5, 3))
        self.assertEqual(json.loads((folder / "baseline.json").read_text())["exif_orientation_applied"], 6)

    def test_rgb16_png_and_transparent_baseline_rejected(self):
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
        raw = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 16, 2, 0, 0, 0))
        raw += chunk(b"IDAT", zlib.compress(b"\x00\x12\x34\x45\x67\x89\xab")) + chunk(b"IEND", b"")
        path = self.root / "rgb16.png"
        path.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "8-bit"):
            pe.normalize(path, self.root / "no-downgrade", assume_srgb=True)
        transparent = self.root / "transparent.png"
        Image.fromarray(np.dstack((self.source, self.alpha))).save(transparent)
        with self.assertRaisesRegex(ValueError, "opaque"):
            pe.normalize(transparent, self.root / "no-cutout", assume_srgb=True)

    def test_existing_output_not_overwritten(self):
        bundle = self.compose()
        original_hash = pe.digest(bundle / "final.png")
        with self.assertRaises(FileExistsError):
            self.compose()
        self.assertEqual(original_hash, pe.digest(bundle / "final.png"))

    def api_args(self):
        paths = {k: v for k, v in self.paths.items() if k != "background"}
        masks = pe.build_masks(**paths, out=self.root / "api-masks")
        prompt = self.root / "prompt.txt"
        prompt.write_text("Only change the approved background.", encoding="utf-8")
        return dict(image=self.paths["source"], mask=masks / "api-mask.png", prompt_file=prompt,
                    model="explicit-test-model", out=self.root / "api-output")

    def test_api_dry_run_never_networks_or_needs_credentials(self):
        args = self.api_args()
        with patch.dict(os.environ, {}, clear=True), patch("urllib.request.urlopen") as opener:
            report = api.run(**args)
        opener.assert_not_called()
        self.assertEqual(report["generation_calls"], 0)
        self.assertFalse(args["out"].exists())
        body, _, _ = api.make_request(**{k: v for k, v in args.items() if k != "out"})
        self.assertIn(b'name="image[]"', body)
        self.assertIn(b'name="mask"', body)

    def test_api_simulated_response_and_unknown_failure_no_retry(self):
        args = self.api_args()
        response = io.BytesIO(json.dumps({"data": [{"b64_json": base64.b64encode(self.paths["background"].read_bytes()).decode()}]}).encode())
        response.headers = {"x-request-id": "test-request"}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "offline-test-credential"}), patch("urllib.request.urlopen", return_value=response) as opener:
            report = api.run(**args, execute=True)
        opener.assert_called_once()
        self.assertEqual(report["actual_size"], [7, 5])
        self.assertNotIn("offline-test-credential", (args["out"] / "request.json").read_text())
        args["out"] = self.root / "api-failure"
        with patch.dict(os.environ, {"OPENAI_API_KEY": "offline-test-credential"}), patch("urllib.request.urlopen", side_effect=TimeoutError) as opener:
            with self.assertRaisesRegex(ValueError, "No usable"):
                api.run(**args, execute=True)
        opener.assert_called_once()
        self.assertIn("unknown", json.loads((args["out"] / "request.json").read_text())["status"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
