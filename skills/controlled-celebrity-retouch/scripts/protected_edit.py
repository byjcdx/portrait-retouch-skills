#!/usr/bin/env python3
"""Deterministic portrait compositing. Requires Pillow and numpy; no network calls.

Only RGB8 sRGB masters are supported. Never silently resample, align or reduce
bit depth. Protection measurements refer to the explicit normalized baseline.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys

import numpy as np
from PIL import Image, ImageCms, ImageOps


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def new_dir(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=False)
    return path


def inspect_image(path, formats=("PNG",)):
    path = Path(path)
    with Image.open(path) as im:
        if im.format not in formats or getattr(im, "n_frames", 1) != 1:
            raise ValueError(f"Unsupported format or animated image: {path}")
        # Pillow can decode RGB16 PNG into RGB8. Reject before loading samples.
        if im.format == "PNG":
            with path.open("rb") as handle:
                header = handle.read(29)
            if len(header) < 29 or header[24] != 8:
                raise ValueError("Only 8-bit PNG is supported; retain high-bit-depth files in a capable editor")
        im.load()
        result = im.copy()
        result.format = im.format
        return result


def profile_is_srgb(profile):
    p = ImageCms.ImageCmsProfile(io.BytesIO(profile))
    return "srgb" in ImageCms.getProfileDescription(p).lower()


def read_rgb(path):
    im = inspect_image(path)
    if im.mode != "RGB" or im.getexif().get(274, 1) != 1:
        raise ValueError("Master must be oriented RGB8 PNG; run normalize first")
    profile = im.info.get("icc_profile")
    if not profile or not profile_is_srgb(profile):
        raise ValueError("An embedded sRGB ICC profile is required; run normalize first")
    return np.array(im), profile


def read_mask(path, shape, binary=False):
    im = inspect_image(path)
    if im.mode != "L" or im.getexif().get(274, 1) != 1:
        raise ValueError(f"Mask must be an oriented 8-bit grayscale PNG: {path}")
    a = np.array(im)
    if a.shape != shape:
        raise ValueError(f"Mask dimensions differ from baseline: {path}")
    if binary and not np.isin(a, (0, 255)).all():
        raise ValueError(f"Binary mask must contain only 0 and 255: {path}")
    return a


def save_rgb(path, array, profile):
    Image.fromarray(array).save(path, icc_profile=profile)


def normalize(source, out, assume_srgb=False, match_profile=None):
    im = inspect_image(source, ("JPEG", "PNG"))
    if im.mode not in ("RGB", "RGBA"):
        raise ValueError("Only RGB/RGBA8 inputs supported; convert RAW/CMYK/high-bit-depth in a managed editor")
    if im.mode == "RGBA" and im.getchannel("A").getextrema() != (255, 255):
        raise ValueError("Baseline must be opaque; transparent cutouts are mask inputs only")
    orientation = im.getexif().get(274, 1)
    original_size = list(im.size)
    profile = im.info.get("icc_profile")
    if not profile and not assume_srgb:
        raise ValueError("Missing ICC profile: confirm the source color space before using --assume-srgb")
    im = ImageOps.exif_transpose(im).convert("RGB")
    target_profile = read_rgb(match_profile)[1] if match_profile else None
    if profile and profile_is_srgb(profile) and (not target_profile or profile == target_profile):
        output_profile = profile
        transform = "none; retained embedded sRGB profile"
    else:
        srgb = ImageCms.ImageCmsProfile(io.BytesIO(target_profile)) if target_profile else ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
        output_profile = srgb.tobytes()
        if profile:
            im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(profile)), srgb, outputMode="RGB", renderingIntent=1)
            transform = "ICC conversion to sRGB; relative colorimetric"
        else:
            transform = "assigned sRGB by explicit assumption; no color conversion"
    folder = new_dir(out)
    shutil.copyfile(source, folder / "original.bin")
    im.save(folder / "baseline.png", icc_profile=output_profile)
    write_json(folder / "baseline.json", {
        "source_name": Path(source).name, "source_sha256": digest(source),
        "original_bytes": "original.bin", "baseline": "baseline.png",
        "baseline_sha256": digest(folder / "baseline.png"), "original_size": original_size,
        "size": list(im.size), "exif_orientation_applied": orientation,
        "color_operation": transform, "icc_sha256": hashlib.sha256(output_profile).hexdigest(),
        "bit_depth": 8, "comparison_scope": "decoded normalized baseline; not raw camera samples",
    })
    return folder


def extract_alpha(cutout, out):
    im = inspect_image(cutout)
    if im.mode != "RGBA" or im.getexif().get(274, 1) != 1:
        raise ValueError("Cutout must be an oriented RGBA8 PNG")
    folder = new_dir(out)
    im.getchannel("A").save(folder / "alpha.png")
    write_json(folder / "provenance.json", {
        "cutout_sha256": digest(cutout), "rgb_discarded": True,
        "mask_review": "pending; segmentation is not guaranteed fine hair matting",
    })
    return folder


def checked_masks(shape, alpha_path, hard_path, edit_path, critical_path=None):
    alpha = read_mask(alpha_path, shape)
    hard = read_mask(hard_path, shape, True) == 255
    edit = read_mask(edit_path, shape, True) == 255
    if not hard.any():
        raise ValueError("Empty hard protection mask: no meaningful protection can be verified")
    if (hard & (alpha != 255)).any() or (hard & edit).any():
        raise ValueError("Hard protection must be fully opaque and outside the editable background")
    # Every fully opaque source pixel is protected, even if the caller underlabels hard.
    if (edit & (alpha == 255)).any():
        raise ValueError("Editable background overlaps fully opaque subject")
    if critical_path:
        critical = read_mask(critical_path, shape, True) == 255
        if not critical.any() or (critical & ~hard).any():
            raise ValueError("Critical anatomy mask must be nonempty and entirely inside hard protection")
    return alpha, hard, edit


def build_masks(source, alpha, hard, edit, out, critical=None):
    rgb, _ = read_rgb(source)
    a, h, e = checked_masks(rgb.shape[:2], alpha, hard, edit, critical)
    folder = new_dir(out)
    rgba = np.zeros((*h.shape, 4), dtype=np.uint8)
    rgba[:, :, 3] = np.where(e, 0, 255)
    Image.fromarray(rgba).save(folder / "api-mask.png")
    overlay = rgb.astype(np.float64)
    for mask, color in ((h, (0, 200, 80)), ((a > 0) & (a < 255), (255, 180, 0)), (e & (a == 0), (30, 120, 255))):
        overlay[mask] = overlay[mask] * .5 + np.array(color) * .5
    Image.fromarray(np.rint(overlay).astype(np.uint8)).save(folder / "mask-review.png")
    write_json(folder / "mask-report.json", {
        "hard_pixels": int(h.sum()), "edge_pixels": int(((a > 0) & (a < 255)).sum()),
        "editable_pixels": int(e.sum()), "critical_mask_provided": bool(critical),
        "api_convention": "alpha 0 edits, alpha 255 asks model to retain; guidance only",
        "visual_review": "pending: face, hair, clothing, equipment, other people and gaps",
    })
    return folder


def to_linear(rgb):
    x = rgb.astype(np.float64) / 255
    return np.where(x <= .04045, x / 12.92, ((x + .055) / 1.055) ** 2.4)


def from_linear(x):
    x = np.clip(x, 0, 1)
    y = np.where(x <= .0031308, x * 12.92, 1.055 * x ** (1 / 2.4) - .055)
    return np.rint(np.clip(y, 0, 1) * 255).astype(np.uint8)


def blend(source, background, alpha, editable):
    weight = alpha.astype(np.float64)[:, :, None] / 255
    mixed = from_linear(to_linear(source) * weight + to_linear(background) * (1 - weight))
    result = source.copy()
    result[editable] = mixed[editable]
    result[editable & (alpha == 0)] = background[editable & (alpha == 0)]
    result[alpha == 255] = source[alpha == 255]
    return result


def adjust(source, alpha, config, base_dir, disabled=False):
    if not isinstance(config, list):
        raise ValueError("Adjustment config must be a list")
    result = source.copy()
    support = np.zeros(alpha.shape, dtype=bool)
    audit = []
    for layer in config:
        if not isinstance(layer, dict) or not isinstance(layer.get("enabled", True), bool):
            raise ValueError("Each adjustment needs an object and a boolean enabled flag")
        m = read_mask(Path(base_dir) / layer["mask"], alpha.shape)
        if ((m > 0) & (alpha == 0)).any():
            raise ValueError("Person adjustment mask spills outside the source subject")
        if layer["kind"] == "exposure":
            ev = float(layer["ev"])
            if not np.isfinite(ev) or abs(ev) > 10:
                raise ValueError("Exposure must be finite and within +/-10 EV")
            gain = np.repeat(2 ** ev, 3)
        elif layer["kind"] == "rgb_gain":
            gain = np.asarray(layer["gain"], dtype=np.float64)
            if gain.shape != (3,) or not np.isfinite(gain).all() or (gain <= 0).any() or (gain > 16).any():
                raise ValueError("RGB gains must be 3 finite positive values <=16")
        else:
            raise ValueError("Unsupported adjustment: only exposure or rgb_gain is implemented")
        enabled = layer.get("enabled", True) and not disabled
        record = {"name": layer.get("name", layer["kind"]), "enabled": enabled, "clipped_channels": 0}
        if enabled:
            linear = to_linear(result)
            weighted = linear * (1 + (gain - 1) * (m[:, :, None].astype(np.float64) / 255))
            record["clipped_channels"] = int(((weighted > 1) & (m[:, :, None] > 0)).sum())
            changed = from_linear(weighted)
            result[m > 0] = changed[m > 0]
            support |= m > 0
        audit.append(record)
    return result, support, audit


def statistics(reference, candidate, region):
    if not region.any():
        return {"pixels": 0, "changed_pixels": 0, "max_channel_error": 0, "mean_absolute_error": 0.0}
    delta = np.abs(reference.astype(np.int16) - candidate.astype(np.int16))[region]
    return {"pixels": int(region.sum()), "changed_pixels": int(np.any(delta != 0, axis=-1).sum()),
            "max_channel_error": int(delta.max()), "mean_absolute_error": float(delta.mean())}


def verify(reference, candidate, hard, out):
    a, profile_a = read_rgb(reference)
    b, profile_b = read_rgb(candidate)
    if a.shape != b.shape or profile_a != profile_b:
        raise ValueError("Verification requires identical dimensions, bit depth and ICC bytes; no auto alignment")
    h = read_mask(hard, a.shape[:2], True) == 255
    if not h.any():
        raise ValueError("Cannot certify an empty protection region")
    metrics = statistics(a, b, h)
    ok = metrics["changed_pixels"] == 0
    folder = new_dir(out)
    heat = np.zeros_like(a)
    heat[np.any(a != b, axis=-1) & h] = (255, 0, 0)
    Image.fromarray(heat).save(folder / "protected-difference.png")
    write_json(folder / "report.json", {
        "passed": ok, "scope": "exact RGB8 samples in supplied hard mask only; visual mask review still required",
        "reference_sha256": digest(reference), "candidate_sha256": digest(candidate),
        "hard_mask_sha256": digest(hard), "metrics": metrics,
    })
    return ok


def compose(source, background, alpha, hard, edit, out, adjustments=None, critical=None, disable_adjustments=False):
    s, profile = read_rgb(source)
    b, bp = read_rgb(background)
    if s.shape != b.shape or profile != bp:
        raise ValueError("Background must match baseline dimensions and exact ICC profile; no implicit resize or conversion")
    a, h, e = checked_masks(s.shape[:2], alpha, hard, edit, critical)
    config = json.loads(Path(adjustments).read_text(encoding="utf-8")) if adjustments else []
    config_dir = Path(adjustments).parent if adjustments else Path(".")
    adjusted, support, audit = adjust(s, a, config, config_dir, disable_adjustments)
    baseline = blend(s, b, a, e)
    final = blend(adjusted, b, a, e)
    if statistics(s, baseline, h)["changed_pixels"] or statistics(baseline, final, ~support)["changed_pixels"]:
        raise ValueError("Internal protection invariant failed")
    folder = new_dir(out)
    files = {"source": source, "background": background, "alpha": alpha, "hard": hard, "edit": edit}
    if critical:
        files["critical"] = critical
    saved = {}
    for key, path in files.items():
        name = key + ".png"
        shutil.copyfile(path, folder / name)
        saved[key] = {"file": name, "sha256": digest(folder / name)}
    layers = []
    for i, layer in enumerate(config):
        item = dict(layer)
        name = f"adjustment-mask-{i:03d}.png"
        shutil.copyfile(config_dir / item["mask"], folder / name)
        item["mask"] = name
        item["mask_sha256"] = digest(folder / name)
        layers.append(item)
    write_json(folder / "adjustments.json", layers)
    save_rgb(folder / "background-only.png", baseline, profile)
    save_rgb(folder / "final.png", final, profile)
    # The source layer includes original preserved environment outside edit.
    effective_alpha = np.where(e, a, 255).astype(np.uint8)
    Image.fromarray(np.dstack((s, effective_alpha))).save(folder / "source-layer.png", icc_profile=profile)
    save_rgb(folder / "adjusted-source.png", adjusted, profile)
    ok = verify(folder / "source.png", folder / "background-only.png", folder / "hard.png", folder / "qa")
    # Reopen serialized final to verify the delivered pixels, not just working arrays.
    reopened, _ = read_rgb(folder / "final.png")
    spill = statistics(baseline, reopened, ~support)
    report = {
        "schema": 1, "files": saved, "adjustments": "adjustments.json",
        "bit_depth": 8, "blend_space": "linear-light sRGB; exact source copy at opacity 1",
        "adjustments_disabled": disable_adjustments, "adjustment_audit": audit,
        "protection_passed": ok, "adjustment_spill": spill,
        "unapproved_background_change": statistics(s, baseline, ~e),
        "opaque_subject_check": statistics(s, baseline, a == 255),
        "final_hard_difference": statistics(s, reopened, h),
        "visual_review": "pending; check anatomy coverage, edge contamination, background ghosts and art direction",
        "delivery_status": "technical checks only; not a visual acceptance certificate",
        "outputs": {name: digest(folder / name) for name in ("background-only.png", "final.png", "source-layer.png")},
    }
    write_json(folder / "manifest.json", report)
    if not ok or spill["changed_pixels"]:
        raise ValueError("Serialized output verification failed; do not deliver")
    return folder


def render(bundle, out, disable_adjustments=False):
    bundle = Path(bundle)
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    paths = {}
    def local(name):
        p = (bundle / name).resolve()
        if p.parent != bundle.resolve():
            raise ValueError("Bundle inputs must be direct children of the bundle")
        return p
    for key, spec in manifest["files"].items():
        p = local(spec["file"])
        if digest(p) != spec["sha256"]:
            raise ValueError(f"Bundle input changed: {key}; establish a new reviewed bundle")
        paths[key] = p
    config_path = local(manifest["adjustments"])
    for layer in json.loads(config_path.read_text(encoding="utf-8")):
        if digest(local(layer["mask"])) != layer["mask_sha256"]:
            raise ValueError("Adjustment mask changed; review and compose a new bundle")
    return compose(**paths, out=out, adjustments=config_path, disable_adjustments=disable_adjustments)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("normalize")
    p.add_argument("--source", required=True)
    p.add_argument("--assume-srgb", action="store_true")
    p.add_argument("--match-profile", help="Use the exact sRGB ICC bytes of this normalized baseline")
    p.add_argument("--out", required=True)
    p = sub.add_parser("extract-alpha")
    p.add_argument("--cutout", required=True)
    p.add_argument("--out", required=True)
    for command in ("masks", "compose"):
        p = sub.add_parser(command)
        for name in ("source", "alpha", "hard", "edit", "out"):
            p.add_argument("--" + name, required=True)
        p.add_argument("--critical")
        if command == "compose":
            p.add_argument("--background", required=True)
            p.add_argument("--adjustments")
            p.add_argument("--disable-adjustments", action="store_true")
    p = sub.add_parser("verify")
    for name in ("reference", "candidate", "hard", "out"):
        p.add_argument("--" + name, required=True)
    p = sub.add_parser("render")
    p.add_argument("--bundle", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--disable-adjustments", action="store_true")
    args = vars(parser.parse_args())
    command = args.pop("command")
    try:
        handler = {"normalize": normalize, "extract-alpha": extract_alpha, "masks": build_masks,
                   "compose": compose, "verify": verify, "render": render}[command]
        result = handler(**args)
        if command == "verify":
            print("PASS" if result else "FAIL: protected pixels differ")
            return 0 if result else 1
        print(result)
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
