# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Reads the Subject and Occlusion Masks for Process (cvt1.70).

  python -I -B capture_masks.py <host> <node id> <token> <first> <last>
  python -I -B capture_masks.py <host> <node id> --abort

Fusion gives a mask input only at the frame on screen when Process asks for it from a button press, so Process has
Fusion render the node over the range instead, and the node keeps each frame's masks as it draws it. Afterwards the
token is cleared, so the viewer doesn't keep the frames drawn for this. The plugin reads the last line:
LTXAG DONE, or LTXAG PROBLEM and what to tell the user.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ltxag_worker import fusion_link  # noqa: E402


def main() -> int:
    host, node_id, token = sys.argv[1:4]
    if token == "--abort":
        fusion_link.abort(host, node_id)
        return 0
    first, last = int(sys.argv[4]), int(sys.argv[5])
    try:
        lines, problem = fusion_link.render(host, node_id, token, first, last, clear=True)
        said = [line for line in lines if line.startswith(("RENDERED", "PROBLEM"))]
        good = bool(said) and said[-1] == "RENDERED"
        text = "" if good else (said[-1][8:] if said else problem or "Fusion did not answer")
    except Exception as exc:  # noqa: BLE001 - the plugin waits for a last line
        good, text = False, f"{type(exc).__name__} {str(exc)[:160]}"
    print(f"LTXAG {'DONE' if good else 'PROBLEM'} {text}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
