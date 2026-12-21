#!/usr/bin/env python3
"""Optional official Images API adapter. Dry run unless --execute is supplied.

Requires an explicitly chosen model, an approved prompt and OPENAI_API_KEY at
runtime. Does not search for credentials, retry, or composite returned people.
"""
import argparse
import base64
import io
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request
import uuid

import numpy as np
from PIL import Image
from protected_edit import digest, inspect_image, new_dir, write_json


def make_request(image, mask, prompt_file, model, size="auto", quality="auto"):
    im = inspect_image(image)
    m = inspect_image(mask)
    if im.mode not in ("RGB", "RGBA") or im.size != m.size or m.mode != "RGBA":
        raise ValueError("Image and RGBA mask must be PNG8 with identical dimensions")
    if im.getexif().get(274, 1) != 1 or m.getexif().get(274, 1) != 1:
        raise ValueError("Apply orientation before constructing masks")
    for path in (image, mask):
        # Bound uploads using the image-generation guide; recheck live service limits.
        if Path(path).stat().st_size >= 50_000_000:
            raise ValueError("Adapter accepts files below 50 MB; verify current service limits, keep master untouched")
    alpha = np.array(m.getchannel("A"))
    if not np.isin(alpha, (0, 255)).all() or not (alpha == 0).any() or not (alpha == 255).any():
        raise ValueError("Mask needs both editable (alpha 0) and retained (alpha 255) areas")
    prompt = Path(prompt_file).read_text(encoding="utf-8").strip()
    if not prompt or not model.strip():
        raise ValueError("Prompt and explicit model are required")
    boundary = "portrait-" + uuid.uuid4().hex
    pieces = []
    fields = {"model": model, "prompt": prompt, "n": "1", "size": size, "quality": quality, "output_format": "png"}
    for key, value in fields.items():
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    for field, name, path in (("image[]", "source.png", image), ("mask", "mask.png", mask)):
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\nContent-Type: image/png\r\n\r\n'.encode())
        pieces.extend([Path(path).read_bytes(), b"\r\n"])
    pieces.append(f"--{boundary}--\r\n".encode())
    metadata = {"endpoint": "https://api.openai.com/v1/images/edits", "requested_model": model,
                "requested_size": size, "requested_quality": quality, "n": 1,
                "image_sha256": digest(image), "mask_sha256": digest(mask), "prompt_sha256": digest(prompt_file),
                "mask_is_guidance_only": True, "generation_calls": 0, "automatic_retries": 0}
    return b"".join(pieces), boundary, metadata


def run(image, mask, prompt_file, model, out, size="auto", quality="auto", execute=False):
    body, boundary, metadata = make_request(image, mask, prompt_file, model, size, quality)
    if not execute:
        return {**metadata, "status": "dry_run; no request sent"}
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise ValueError("OPENAI_API_KEY is not available; no request sent")
    folder = new_dir(out)
    metadata.update(status="attempting; result unknown until response", generation_calls=1)
    write_json(folder / "request.json", metadata)
    request = urllib.request.Request(metadata["endpoint"], data=body, method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            data = json.load(response)
            metadata["request_id"] = response.headers.get("x-request-id")
        if not isinstance(data.get("data"), list) or len(data["data"]) != 1:
            raise ValueError("Expected exactly one image; do not retry automatically")
        raw = base64.b64decode(data["data"][0]["b64_json"], validate=True)
        im = Image.open(io.BytesIO(raw))
        if im.format != "PNG":
            raise ValueError("Expected PNG output")
        im.load()
        (folder / "background-candidate.png").write_bytes(raw)
        metadata.update(status="candidate_received; not a finished portrait", actual_size=list(im.size),
                        returned_model=data.get("model", "not reported"), usage=data.get("usage"),
                        candidate_sha256=digest(folder / "background-candidate.png"))
    except urllib.error.HTTPError as exc:
        metadata.update(status="http_error; no automatic retry", http_status=exc.code)
        write_json(folder / "request.json", metadata)
        raise ValueError(f"Images API returned HTTP {exc.code}; see request.json, no automatic retry") from None
    except Exception:
        metadata.update(status="failed_or_unknown; inspect before any retry")
        write_json(folder / "request.json", metadata)
        raise ValueError("No usable candidate confirmed; inspect request.json before any retry") from None
    write_json(folder / "request.json", metadata)
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("image", "mask", "prompt-file", "model", "out"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--size", default="auto")
    parser.add_argument("--quality", default="auto")
    parser.add_argument("--execute", action="store_true")
    try:
        print(json.dumps(run(**vars(parser.parse_args())), ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
