# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Save Output (cvt1.66): the node's output over a range as EXR files, and a Loader at exactly those frames.

  python -I -B save_output.py <host> <node id> <token> <first> <last> <output folder> <staging folder>
                                      <matte | picture> <post-multiply 0 | 1>
  python -I -B save_output.py <host> <node id> --abort

Fusion renders the node over the range, and the node leaves each finished frame in the staging folder (the plugin's
keepOutput). So the files are what the node shows, with its Output, Alpha Clip and the rest applied. Matte (cvt1.67)
keeps only the alpha, in all four channels so it shows in the viewer: about 18 times smaller. The plugin reads
the last line: LTXAG DONE, or LTXAG PROBLEM, and what to tell the user.
"""

from __future__ import annotations

import os
import re
import shutil
import struct
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

from ltxag_worker import exr, fusion_link  # noqa: E402

HEADER = struct.Struct("<4i")


def safe(text: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_.]", "_", text)).strip("_.")


def next_take(folder: str, name: str) -> str:
    """Versions carry on from what is already there, so nothing saved earlier is replaced."""
    pattern = re.compile(re.escape(f"{name}_LTXAlpha_v") + r"(\d+)(\.part)?$")
    try:
        found = [int(m.group(1)) for m in map(pattern.match, os.listdir(folder)) if m]
    except OSError:
        found = []
    return f"{name}_LTXAlpha_v{max(found, default=0) + 1:03d}"


def frame_file(folder: str, frame: int, last: int) -> str:
    """Four digits, or more for every file if the last frame needs them, so they sort (cvt1.67)."""
    digits = max(4, len(str(last)))
    return os.path.join(folder, f"{os.path.basename(folder).removesuffix('.part')}.{frame:0{digits}d}.exr")


def staged_file(staging: str, frame: int) -> str:
    return os.path.join(staging, f"{frame}.raw")


def read_staged(path: str) -> tuple[tuple[int, int, int, int], np.ndarray]:
    """The area in the frame (left, bottom, right, top), and its RGBA half floats, rows top-down."""
    with open(path, "rb") as f:
        area = HEADER.unpack(f.read(HEADER.size))
        data = np.fromfile(f, dtype="<f2")
    x1, y1, x2, y2 = area
    return area, data.reshape(y2 - y1, x2 - x1, 4)


def on_frame(area: tuple[int, int, int, int], pixels: np.ndarray, width: int, height: int) -> np.ndarray:
    """The pixels where they belong in the whole frame: the host trims a picture to the area it covers."""
    x1, y1, x2, y2 = area
    if (x1, y1, x2, y2) == (0, 0, width, height):
        return pixels
    out = np.zeros((height, width, 4), np.float16)
    left, right, bottom, top = max(x1, 0), min(x2, width), max(y1, 0), min(y2, height)
    if left < right and bottom < top:
        out[height - top:height - bottom, left:right] = pixels[y2 - top:y2 - bottom, left - x1:right - x1]
    return out


def write_take(staging: str, folder: str, name: str, first: int, last: int, size: tuple[int, int],  # noqa: PLR0913
               matte: bool = False) -> str:
    """Writes the files into <folder>/<take>, which appears only once it is complete. Returns the take's folder."""
    frames = range(first, last + 1)
    missing = [f for f in frames if not os.path.exists(staged_file(staging, f))]
    if missing:
        raise RuntimeError(f"only {len(frames) - len(missing)} of {len(frames)} frames were drawn (first missing: {missing[0]})")
    areas = []
    for f in frames:
        with open(staged_file(staging, f), "rb") as file:
            areas.append(HEADER.unpack(file.read(HEADER.size)))
    width, height = max(size[0], *(a[2] for a in areas)), max(size[1], *(a[3] for a in areas))
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, next_take(folder, name))
    part = target + ".part"
    os.mkdir(part)

    def one(frame: int) -> None:
        pixels = on_frame(*read_staged(staged_file(staging, frame)), width, height)
        if matte:
            pixels = np.repeat(pixels[..., 3:], 4, axis=2)
        exr.write_exr(frame_file(part, frame, last), pixels[..., :3], {"software": "LTX Alpha Gen"}, pixels[..., 3])
        os.unlink(staged_file(staging, frame))

    try:
        with ThreadPoolExecutor(min(8, os.cpu_count() or 4)) as pool:
            list(pool.map(one, frames))
        os.rename(part, target)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        raise
    return target


def save(host: str, node_id: str, token: str, first: int, last: int, folder: str, staging: str,  # noqa: PLR0913
         matte: bool = False, multiply: bool = True, link=fusion_link) -> tuple[bool, str]:  # noqa: ANN001
    where = link.locate(host, node_id, folder)
    lines, problem = link.render(host, node_id, token, first, last)
    problem = problem or next((line[8:] for line in lines if line.startswith("PROBLEM ")), "")
    if problem:
        return False, f"Not saved: {problem}."
    name = safe(where["comp_name"]) or "shot"
    try:
        take = write_take(staging, where["folder"], name, first, last, where["size"], matte)
    except (OSError, RuntimeError) as exc:
        return False, f"Not saved: {str(exc)[:200]}."
    done = f"Saved {os.path.basename(take)}: frames {first}-{last}."
    if not where["wanted"]:
        done += f" It went to {where['folder']} because {where['problem']}."
    why = link.add_loader(where, host, node_id, os.path.basename(take), frame_file(take, first, last), first, last - first + 1,
                          multiply if matte else None)
    return True, done + (f" The Loader was not added: {why}. The files are in {take}." if why else "")


def main() -> int:
    host, node_id, token = sys.argv[1:4]
    if token == "--abort":
        fusion_link.abort(host, node_id)
        return 0
    first, last, folder, staging = int(sys.argv[4]), int(sys.argv[5]), sys.argv[6], sys.argv[7]
    matte, multiply = sys.argv[8] == "matte", sys.argv[9] == "1"
    try:
        good, text = save(host, node_id, token, first, last, folder, staging, matte, multiply)
    except Exception as exc:  # noqa: BLE001 - the plugin waits for a last line
        good, text = False, f"Not saved: {type(exc).__name__} {str(exc)[:160]}."
    print(f"LTXAG {'DONE' if good else 'PROBLEM'} {text}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
