# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Has Fusion render this node over a range and reads the saved files back with a Loader, through Fusion's scripting.

An OFX plugin can't see its comp's path or range, or add tools, but Fusion's scripting can, from outside
the host, with the fuscript that ships with it. The node is found by the id saved in its nodeId input.
From LTX Inpaint Video, where this was proven in Resolve (cvt1.66). Standard library only.
"""

from __future__ import annotations

import glob
import os
import re
import subprocess

FALLBACK_FOLDER = "~/Documents/LTX Alpha Gen"
PLUGIN_ID = "com.creativevideotips.ltx.alphagen"
TIMEOUT_SECONDS = 30
PREFIX = "LTXAG "

RESOLVE_FUSCRIPT = "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fuscript"
FUSION_FUSCRIPTS = "/Applications/Blackmagic Fusion */Fusion.app/Contents/Libraries/fuscript"


def find_fuscript(host: str) -> str:
    if host == "resolve":
        return RESOLVE_FUSCRIPT if os.path.exists(RESOLVE_FUSCRIPT) else ""
    found = sorted(glob.glob(FUSION_FUSCRIPTS))
    return found[-1] if found else ""


def lua_string(s: str) -> str:
    out = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "")
    return f'"{out}"'


def _lua_header(host: str, node_id: str) -> str:
    connect = ('local app = bmd.scriptapp("Resolve", "localhost")\nlocal fu = app and app:Fusion()\n'
               if host == "resolve" else 'local fu = bmd.scriptapp("Fusion", "localhost")\n')
    return connect + f"""
local function say(s) io.write("{PREFIX}" .. s .. "\\n") end
if not fu then say("NOHOST") os.exit(0) end
local nodeId, pluginId = {lua_string(node_id)}, {lua_string(PLUGIN_ID)}
local function search(c)
  for _, t in pairs(c:GetToolList(false)) do
    if string.find(t:GetAttrs().TOOLS_RegID, pluginId, 1, true) and t:GetInput("nodeId") == nodeId then return t end
  end
end
local comp, node
local comps = fu:GetCompList() or {{}}
for _, c in pairs(comps) do
  node = search(c)
  if node then comp = c break end
end
if not comp then
  local c = fu:GetCurrentComp()
  node = c and search(c)
  if node then comp = c end
end
if not comp then say("NONODE") os.exit(0) end
"""


def locate_lua(host: str, node_id: str, folder: str) -> str:
    # On Resolve's Fusion page a comp has no file, so the clip under the playhead names the takes.
    clip = """
local ok, name = pcall(function()
  return app:GetProjectManager():GetCurrentProject():GetCurrentTimeline():GetCurrentVideoItem():GetName()
end)
if ok and name then say("CLIP " .. name) end
""" if host == "resolve" else ""
    return _lua_header(host, node_id) + f"""
local input = node:FindMainInput(1)
local plate = input and input:GetConnectedOutput()
if plate then
  local a = plate:GetTool():GetAttrs()
  say(string.format("SIZE %d %d", a.TOOLI_ImageWidth or 0, a.TOOLI_ImageHeight or 0))
end
say("MAPPED " .. comp:MapPath({lua_string(folder)}))
say("COMP " .. (comp:GetAttrs().COMPS_FileName or ""))
local a = comp:GetAttrs()
say(string.format("RANGE %d %d", a.COMPN_RenderStart, a.COMPN_RenderEnd))
""" + clip


# cvt1.73 (from LTX Inpaint Still cvt1.32): in Resolve a scripted render moves the timeline playhead too, and the next
# timeline call (GetCurrentVideoItem) pulls the comp to it. Asking for the item once here, then putting the frame back,
# keeps them together where the playhead was.
RESOLVE_PLAYHEAD_LUA = """
pcall(function()
  app:GetProjectManager():GetCurrentProject():GetCurrentTimeline():GetCurrentVideoItem()
  if keepTime then comp.CurrentTime = keepTime end
end)"""

# cvt1.73 (from LTX Inpaint Still cvt1.33, measured in Fusion Studio 2026-12-12): there the playhead moves to the last
# rendered frame about 0.1 s after the render has returned, and the render range can go with it, after the script has
# put them back. So the script watches them for a second and puts them back each time they move.
WATCH_PLAYHEAD_LUA = """
for _ = 1, 10 do
  bmd.wait(0.1)
  local now = comp:GetAttrs()
  if (keepTime and comp.CurrentTime ~= keepTime) or now.COMPN_RenderStart ~= keep.COMPN_RenderStart or
      now.COMPN_RenderEnd ~= keep.COMPN_RenderEnd then
    pcall(function()
      comp:SetAttrs({ COMPN_RenderStart = keep.COMPN_RenderStart, COMPN_RenderEnd = keep.COMPN_RenderEnd })
      if keepTime then comp.CurrentTime = keepTime end
    end)
  end
end"""


def render_lua(host: str, node_id: str, token: str, first: int, last: int, clear: bool = False) -> str:
    """Renders the node over a range, the way a Saver is rendered: the node keeps each frame as it draws it. The new
    token tells it which reading the frames are for, and makes Fusion draw them again instead of using its cache.
    clear (cvt1.70) empties the token afterwards, so frames drawn only to read the masks aren't kept for the viewer."""
    after = 'node:SetInput("saveToken", "")' if clear else ""
    return _lua_header(host, node_id) + f"""
node:SetInput("saveToken", {lua_string(token)})
if node:GetInput("saveToken") ~= {lua_string(token)} then say("PROBLEM the node did not take the request") os.exit(0) end
-- cvt1.72: a scripted render leaves the comp's render range at Start-End and the current frame at End (measured in
-- Fusion Studio 2026-12-12; in Resolve the playhead moved): both are put back afterwards.
local keep = comp:GetAttrs()
local keepTime = comp.CurrentTime
comp:Lock()  -- no "Render completed" box to click away, and the viewer doesn't draw in between
local fine, ok = pcall(function()
  return comp:Render({{ Tool = node, Start = {int(first)}, End = {int(last)}, Wait = true, HiQ = true, MotionBlur = true }})
end)
comp:Unlock()
pcall(function()  -- never fails the render
  comp:SetAttrs({{ COMPN_RenderStart = keep.COMPN_RenderStart, COMPN_RenderEnd = keep.COMPN_RenderEnd }})
  if keepTime then comp.CurrentTime = keepTime end
end)""" + (RESOLVE_PLAYHEAD_LUA if host == "resolve" else "") + WATCH_PLAYHEAD_LUA + f"""
{after}
say(fine and ok and "RENDERED" or "PROBLEM the render failed or was cancelled, see the Console")
"""


def abort_lua(host: str, node_id: str) -> str:
    # The script that asked for the render was ended before it could unlock the comp.
    return _lua_header(host, node_id) + '\ncomp:AbortRender()\ncomp:Unlock()\nsay("ABORTED")\n'


def render(host: str, node_id: str, token: str, first: int, last: int, clear: bool = False) -> tuple[list[str], str]:
    """Waits for the whole render, however long. The plugin ends this process if it has to."""
    return _run(find_fuscript(host), render_lua(host, node_id, token, first, last, clear), host, None)


def abort(host: str, node_id: str) -> tuple[list[str], str]:
    return _run(find_fuscript(host), abort_lua(host, node_id), host)


def loader_lua(host: str, node_id: str, take: str, path: str, start: int, count: int,  # noqa: PLR0913
               matte: bool | None = None) -> str:
    """Adds one Loader for the files, below the node and connected to nothing, holding exactly the saved frames.

    For matte files (cvt1.67), `matte` is whether to post-multiply, and the Loader goes into a Matte Control with the
    node's own picture. Outside the Loader's range a Matte Control without a matte gives the whole picture, opaque, so
    its Combine is keyed: Combine Alpha on the saved frames, Clear before and after. Keys and not an expression: a Matte
    Control with any expression on it fails to render. No Merge over an empty Background: Chadwick refused that.
    Measured in Fusion Studio 2026-12-11.
    """
    tree = "" if matte is None else f"""
  local input = node:FindMainInput(1)
  local plate = input and input:GetConnectedOutput()
  if plate then
    local cut = comp:AddTool("MatteControl", left + 2, row)
    if flow then flow:Select() end
    cut.Background:ConnectTo(plate)
    cut.Foreground:ConnectTo(loader.Output)
    cut:SetInput("PostMultiplyImage", {int(matte)})
    cut.MatteCombine = comp:BezierSpline({{}})
    local use, clear = {{4, Flags = {{StepIn = true}}}}, {{6, Flags = {{StepIn = true}}}}  -- Combine Alpha, Clear
    cut.MatteCombine:GetConnectedOutput():GetTool():SetKeyFrames(
      {{[first - 1] = clear, [first] = use, [last] = use, [last + 1] = clear}}, true)
    say("CUTOUT " .. cut.Name)
  else
    say("PROBLEM nothing is connected to the node")
  end"""
    return _lua_header(host, node_id) + f"""
local first, count = {int(start)}, {int(count)}
local last = first + count - 1
local flow = comp.CurrentFrame and comp.CurrentFrame.FlowView
local x, y = 0, 0
local taken = {{}}
if flow then
  x, y = flow:GetPos(node)
  for _, t in pairs(comp:GetToolList(false)) do
    local tx, ty = flow:GetPos(t)
    if tx then taken[#taken + 1] = {{tx, ty}} end
  end
  flow:Select()  -- a tool added beside a selected one is wired into its chain
end
-- cvt1.68: Chadwick's layout: a new patch goes to the left of the main chain and a little lower, ending 2 left of
-- the node and flowing right toward it; further down if that place is taken.
local width = {0 if matte is None else 2}
local left = x - 2 - width
local row = y + 1.5
while true do
  local free = true
  for _, t in ipairs(taken) do
    if t[1] > left - 1.05 and t[1] < x - 0.95 and math.abs(t[2] - row) < 1.9 then free = false end
  end
  if free then break end
  row = row + 1
end
comp:StartUndo("LTX Alpha Gen: saved output")
comp:Lock()
local done, why = pcall(function()
  local loader = comp:AddTool("Loader", left, row)
  if flow then flow:Select() end
  loader:SetAttrs({{TOOLS_Name = {lua_string(tool_name(take))}}})
  loader.Clip[fu.TIME_UNDEFINED] = comp:ReverseMapPath({lua_string(path)})
  -- The order matters (measured in Resolve): Global In set past Global Out turns frames into held ones, and
  -- the Loader then shows one still. So Global Out first, then clear the holds, and the clip's in and out last.
  loader.GlobalOut[fu.TIME_UNDEFINED] = last
  loader.GlobalIn[fu.TIME_UNDEFINED] = first
  loader.HoldFirstFrame[fu.TIME_UNDEFINED] = 0
  loader.HoldLastFrame[fu.TIME_UNDEFINED] = 0
  loader.ClipTimeStart[fu.TIME_UNDEFINED] = 0
  loader.ClipTimeEnd[fu.TIME_UNDEFINED] = count - 1
  say(string.format("LOADER %s %d %d", loader.Name, loader.GlobalIn[fu.TIME_UNDEFINED], loader.GlobalOut[fu.TIME_UNDEFINED])){tree}
end)
comp:Unlock()
comp:EndUndo(true)
if not done then say("PROBLEM " .. tostring(why):gsub("%c+", " ")) end
"""


def add_loader(where: dict, host: str, node_id: str, take: str, path: str, start: int, count: int,  # noqa: PLR0913
               matte: bool | None = None) -> str:
    """"" if the Loader was added, else why not."""
    lines, problem = _run(where["fuscript"], loader_lua(host, node_id, take, path, start, count, matte), host)
    problem = problem or next((line[8:][:160] for line in lines if line.startswith("PROBLEM ")), "")
    if not problem and not any(line.startswith("LOADER ") for line in lines):
        problem = "scripting stopped early"
    return problem


def parse_output(text: str) -> list[str]:
    """The script's own lines. fuscript's banner and anything else are ignored."""
    return [line[len(PREFIX):].strip() for line in text.splitlines() if line.startswith(PREFIX)]


RESOLVE_SCRIPTING_OFF = ("Resolve's scripting is not reachable: set Preferences > System > General > "
                         "External scripting to Local")


def _run(fuscript: str, code: str, host: str = "fusion",
         timeout: float | None = TIMEOUT_SECONDS) -> tuple[list[str], str]:
    if not fuscript:
        return [], "the host's scripting tool was not found"
    try:
        done = subprocess.run([fuscript, "-l", "lua", "-x", code], capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"scripting did not answer ({type(exc).__name__})"
    lines = parse_output(done.stdout)
    if "NOHOST" in lines:
        return lines, RESOLVE_SCRIPTING_OFF if host == "resolve" else "could not reach Fusion's scripting"
    if "NONODE" in lines:
        return lines, "could not find this node in an open comp"
    if not lines:
        tail = (done.stdout + done.stderr).strip().splitlines()[-1:] or ["no output"]
        return lines, f"scripting failed: {tail[0][:120]}"
    return lines, ""


def tool_name(take: str) -> str:
    """A tool name has letters, numbers and underscores, and starts with a letter."""
    name = re.sub(r"[^A-Za-z0-9_]", "_", take)
    return name if name[:1].isalpha() else f"LTX_{name}"


def requested_folder(host: str, folder: str) -> str:
    """Resolve's Fusion page has no comp file: Comp: there is a general folder in Documents, shared by
    every project. ProjectMedia: is Resolve's own per-project location, so a comp brought over from
    Fusion Studio saves there too, in its VFX folder."""
    if host == "resolve" and folder.startswith("Comp:"):
        return "ProjectMedia:/VFX/" + folder[len("Comp:"):].lstrip("/")
    return folder


def unreachable(folder: str, users: str = "/Users", volumes: str = "/Volumes") -> str:
    """Why a folder can never be made on this Mac, or "" if it can (or if only trying will tell).
    A project or comp set up on another Mac keeps that Mac's paths: a home folder of a user who isn't
    on this Mac, or a drive that isn't mounted. macOS refuses to make either, with a bare "Permission
    denied" or "No such file", which says nothing about the real cause."""
    folder = os.path.normpath(os.path.expanduser(folder))
    for root, what in ((users, "home folder"), (volumes, "drive")):
        prefix = os.path.normpath(root) + os.sep
        if not folder.startswith(prefix):
            continue
        top = folder[len(prefix):].split(os.sep)[0]
        if top and not os.path.isdir(os.path.join(root, top)):
            if what == "drive":
                return f"the drive {top} isn't mounted"
            return f"{os.path.join(root, top)} is the home folder of a user who isn't on this Mac"
    return ""


def fix_for(folder: str) -> str:
    """What to change, in the words of the setting the user can see."""
    if folder.startswith("ProjectMedia:"):
        return ("The project was probably set up on another Mac: change Project media location in Project "
                "Settings > General Options > Working Folders, or choose an Output Folder")
    if folder.startswith("Comp:"):
        return "The comp was probably saved on another Mac: save it on this one, or choose an Output Folder"
    return "Choose an Output Folder on this Mac"


def choose_folder(requested: str, mapped: str, comp_saved: bool = True) -> tuple[str, bool]:
    """(folder to save in, True if it is the one asked for). Only a real absolute path counts, and Comp:
    only for a saved comp: otherwise it maps to a general folder, which looks like an answer but isn't."""
    if requested.startswith("Comp:") and not comp_saved:
        mapped = ""
    if mapped.startswith("/"):
        return mapped, True
    if requested.startswith("/") or requested.startswith("~"):
        return os.path.expanduser(requested), True
    return os.path.expanduser(FALLBACK_FOLDER), False


def locate(host: str, node_id: str, folder: str, fuscript: str | None = None) -> dict:
    """Before the job: where takes go, the comp's name and its render range. Never raises."""
    fuscript = find_fuscript(host) if fuscript is None else fuscript
    folder = requested_folder(host, folder)
    lines, problem = _run(fuscript, locate_lua(host, node_id, folder), host)
    mapped = next((line[7:] for line in lines if line.startswith("MAPPED ")), "")
    comp_file = next((line[5:] for line in lines if line.startswith("COMP ")), "")
    clip = next((line[5:] for line in lines if line.startswith("CLIP ")), "")
    ends = next((line[6:].split() for line in lines if line.startswith("RANGE ")), [])
    frames = (int(ends[0]), int(ends[1])) if len(ends) == 2 and int(ends[1]) >= int(ends[0]) else None
    size = next((line[5:].split() for line in lines if line.startswith("SIZE ")), ["0", "0"])
    target, wanted = choose_folder(folder, mapped, bool(comp_file) or host == "resolve")
    stem = os.path.splitext(os.path.basename(comp_file or clip))[0]
    if not problem and not wanted:
        problem = f"{folder} has no location here" + (": save the comp first" if folder.startswith("Comp:") else "")
    why = unreachable(target) if wanted else ""
    if why:
        # Found now, before the slow part, so the takes still get saved and loaded, in the fallback folder.
        problem = f"{target} can't be made: {why}. {fix_for(folder)}"
        target, wanted = os.path.expanduser(FALLBACK_FOLDER), False
    return {"folder": target, "wanted": wanted, "comp_name": stem, "problem": problem, "fuscript": fuscript,
            "requested": folder, "range": frames, "size": (int(size[0]), int(size[1]))}
