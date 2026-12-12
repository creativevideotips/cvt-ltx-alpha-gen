# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Save Output (cvt1.66): the files, and the scripts Fusion runs (in its own Lua, on a stand-in comp)."""

import os
import subprocess
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import save_output  # noqa: E402
from ltxag_worker import exr, fusion_link  # noqa: E402

MOCK = r"""
local tools, n = {}, 0
local function output(t) return {GetTool = function() return t end, of = t} end
local function new(id, x, y)
  local t = {id = id, x = x, y = y, Name = id, set = {}}
  local meta = {}
  t.GetAttrs = function() return {TOOLS_RegID = t.reg or id, TOOLI_ImageWidth = t.iw, TOOLI_ImageHeight = t.ih} end
  t.SetAttrs = function(_, a) t.Name = a.TOOLS_Name end
  t.GetInput = function(_, k) return t.set[k] end
  t.SetInput = function(_, k, v) t.set[k] = v print("SET " .. t.Name .. "." .. k .. " " .. v) end
  t.Output = output(t)
  local inputs = {}
  for _, k in ipairs({"Clip", "GlobalIn", "GlobalOut", "ClipTimeStart", "ClipTimeEnd", "HoldFirstFrame", "HoldLastFrame"}) do
    t[k] = setmetatable({}, {__index = function() return t.set[k] end, __newindex = function(_, _, v)
      if k == "Clip" then  -- a new Loader sits at the comp's start
        t.set.GlobalIn, t.set.GlobalOut, t.set.ClipTimeStart, t.set.ClipTimeEnd = 0, 11, 0, 11
        t.set.HoldFirstFrame, t.set.HoldLastFrame = 0, 0
      elseif k == "GlobalIn" and v > t.set.GlobalOut then  -- as Fusion does: the Loader freezes on one frame
        t.set.ClipTimeStart, t.set.HoldFirstFrame = t.set.ClipTimeEnd, t.set.ClipTimeEnd
      end
      t.set[k] = v
    end})
  end
  for _, k in ipairs({"Input", "Background", "Foreground", "EffectMask"}) do
    t[k] = {ConnectTo = function(_, o) print("WIRE " .. t.Name .. "." .. k .. " " .. o.of.Name) end}
  end
  tools[#tools + 1] = t
  return t
end
local plate = new("MediaIn", 0, 0)
plate.iw, plate.ih = 2048, 1152
local node = new("ofx", 1, 0)
node.reg = "ofx.com.creativevideotips.ltx.alphagen"
node.set.nodeId = "abc"
node.FindMainInput = function() return {GetConnectedOutput = function() return plate.Output end} end
local old = new("Loader", 2, 3)
local comp = {}
comp.GetToolList = function() return tools end
comp.GetAttrs = function() return {COMPS_FileName = "/x/sh010.comp", COMPN_RenderStart = 1, COMPN_RenderEnd = 9} end
comp.MapPath = function(_, p) return (p:gsub("^Comp:", "/x")) end
comp.ReverseMapPath = function(_, p) return p end
comp.Render = function(_, a)
  print(string.format("RENDER %s %d %d %s", a.Tool.Name, a.Start, a.End, tostring(a.Wait)))
  return a.End < 2000
end
comp.AddTool = function(_, id, x, y)
  local t = new(id, x, y)
  t.Name = id .. "1"  -- as Fusion names them
  return t
end
for _, k in ipairs({"Lock", "Unlock", "StartUndo", "EndUndo", "AbortRender"}) do comp[k] = function() print("CALL " .. k) end end
comp.SetAttrs = function(_, a) print(string.format("ATTRS %s-%s", tostring(a.COMPN_RenderStart), tostring(a.COMPN_RenderEnd))) end
comp.CurrentFrame = {FlowView = {GetPos = function(_, t) return t.x, t.y end, Select = function() end}}
comp.BezierSpline = function()
  return {GetConnectedOutput = function() return {GetTool = function() return {SetKeyFrames = function(_, keys)
    local at = {} for k in pairs(keys) do at[#at + 1] = k end
    table.sort(at)
    for _, k in ipairs(at) do print("KEY " .. k .. " " .. keys[k][1]) end
  end} end} end}
end
local app = {GetCompList = function() return {comp} end, GetCurrentComp = function() return comp end, TIME_UNDEFINED = -1}
bmd = {scriptapp = function() return app end, wait = function() end}
DUMP = function()
  for _, t in ipairs(tools) do
    local keys = {"XOffset", "YOffset", "XSize", "YSize"}
    if t.id == "Crop" then
      local v = {} for _, k in ipairs(keys) do v[#v + 1] = tostring(t[k]) end
      print("CROP " .. t.Name .. " " .. table.concat(v, " "))
    elseif t.id == "Loader" and t.set.Clip then
      print("CLIP " .. t.set.Clip .. " " .. t.set.ClipTimeStart .. " " .. t.set.ClipTimeEnd
        .. " hold " .. t.set.HoldFirstFrame .. " " .. t.set.HoldLastFrame)
    end
    if t.id == "Blur" then print(string.format("BLUR %s %g", t.Name, t.XBlurSize)) end
    print(string.format("AT %s %g %g", t.Name, t.x, t.y))
  end
end
"""


def stage(folder, frame, area, pixels):
    with open(save_output.staged_file(folder, frame), "wb") as f:
        f.write(save_output.HEADER.pack(*area))
        f.write(pixels.astype("<f2").tobytes())


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.staging, self.out = os.path.join(self.tmp.name, "s"), os.path.join(self.tmp.name, "out", "deep")
        os.mkdir(self.staging)

    def test_frames_keep_their_numbers_and_pixels(self):
        pixels = {f: np.random.default_rng(f).random((24, 40, 4)).astype(np.float16) for f in (1001, 1002, 1003)}
        for f, p in pixels.items():
            stage(self.staging, f, (0, 0, 40, 24), p)
        take = save_output.write_take(self.staging, self.out, "sh010", 1001, 1003, (40, 24))
        self.assertEqual(sorted(os.listdir(take)), [f"sh010_LTXAlpha_v001.{f}.exr" for f in pixels])
        for f, p in pixels.items():
            rgb, alpha = exr.read_exr_with_alpha(save_output.frame_file(take, f, 1003))[:2]
            np.testing.assert_array_equal(rgb, p[..., :3])
            np.testing.assert_array_equal(alpha, p[..., 3])
        self.assertEqual(os.listdir(self.staging), [])

    def test_a_trimmed_picture_goes_back_in_its_place(self):
        # 2 wide, 1 high, its lower left corner at 3,1 (from the bottom) of a 10 x 5 frame: row 3 from the top
        out = save_output.on_frame((3, 1, 5, 2), np.ones((1, 2, 4), np.float16), 10, 5)
        self.assertEqual(sorted(zip(*np.nonzero(out[..., 3]))), [(3, 3), (3, 4)])
        # partly outside the frame on the left and at the top
        area = (-1, 3, 2, 7)
        pixels = np.arange(4 * 3 * 4, dtype=np.float16).reshape(4, 3, 4)
        out = save_output.on_frame(area, pixels, 10, 5)
        np.testing.assert_array_equal(out[0:2, 0:2], pixels[2:4, 1:3])
        self.assertFalse(out[2:].any() or out[:, 2:].any())

    def test_versions_are_never_replaced(self):
        for want in ("a_LTXAlpha_v001", "a_LTXAlpha_v002"):
            stage(self.staging, 5, (0, 0, 2, 2), np.ones((2, 2, 4)))
            self.assertEqual(os.path.basename(save_output.write_take(self.staging, self.out, "a", 5, 5, (2, 2))), want)

    def test_matte_only(self):
        p = np.random.default_rng(1).random((24, 40, 4)).astype(np.float16)
        stage(self.staging, 5, (0, 0, 40, 24), p)
        take = save_output.write_take(self.staging, self.out, "a", 5, 5, (40, 24), True)
        rgb, alpha = exr.read_exr_with_alpha(save_output.frame_file(take, 5, 5))[:2]
        for c in (alpha, rgb[..., 0], rgb[..., 1], rgb[..., 2]):
            np.testing.assert_array_equal(c, p[..., 3])

    def test_digits(self):
        self.assertTrue(save_output.frame_file("/a", 7, 1003).endswith("/a.0007.exr"))
        self.assertTrue(save_output.frame_file("/a", 9999, 10002).endswith("/a.09999.exr"))

    def test_a_missing_frame_saves_nothing(self):
        stage(self.staging, 5, (0, 0, 2, 2), np.ones((2, 2, 4)))
        with self.assertRaisesRegex(RuntimeError, "1 of 2 frames.*first missing: 6"):
            save_output.write_take(self.staging, self.out, "a", 5, 6, (2, 2))
        self.assertFalse(os.path.exists(self.out))

    def test_messages(self):
        class Link:
            why = problem = ""

            def locate(self, *_):
                return {"folder": out, "wanted": True, "problem": "", "comp_name": "sh 010.mov", "size": (2, 2), "fuscript": ""}

            def render(self, *_):
                return (["PROBLEM the render failed"] if self.problem else ["RENDERED"]), ""

            def add_loader(self, _where, _host, _node, take, path, start, count, matte):
                self.asked = take, path, start, count, matte
                return self.why

        out, link = self.out, Link()

        def save(*kind):
            for f in (7, 8):
                stage(self.staging, f, (0, 0, 2, 2), np.ones((2, 2, 4)))
            return save_output.save("resolve", "n", "t", 7, 8, "x", self.staging, *kind, link=link)

        self.assertEqual(save(), (True, "Saved sh_010.mov_LTXAlpha_v001: frames 7-8."))
        self.assertEqual(link.asked, ("sh_010.mov_LTXAlpha_v001", f"{out}/sh_010.mov_LTXAlpha_v001/sh_010.mov_LTXAlpha_v001.0007.exr", 7, 2, None))
        save(True, False)
        self.assertEqual(link.asked[-2:], (2, False))  # the cutout, not post-multiplied
        link.why = "scripting is off"
        self.assertIn("Loader was not added: scripting is off", save()[1])
        link.problem = "x"
        self.assertEqual(save(), (False, "Not saved: the render failed."))


class Fusion(unittest.TestCase):
    def setUp(self):
        self.fuscript = fusion_link.find_fuscript("resolve") or fusion_link.find_fuscript("fusion")
        if not self.fuscript:
            self.skipTest("no fuscript on this Mac")

    def lua(self, code):
        done = subprocess.run([self.fuscript, "-l", "lua", "-x", MOCK + code + "\nDUMP()"], capture_output=True, text=True,
                              timeout=60, stdin=subprocess.DEVNULL)
        return done.stdout.splitlines()

    def test_loader(self):
        out = self.lua(fusion_link.loader_lua("fusion", "abc", "sh010_LTXAlpha_v001", "/r/f.1001.exr", 1001, 12))
        for line in ("LTXAG LOADER sh010_LTXAlpha_v001 1001 1012", "CLIP /r/f.1001.exr 0 11 hold 0 0", "CALL Lock",
                     "CALL Unlock", "CALL EndUndo"):
            self.assertIn(line, out, "\n".join(out))
        self.assertFalse([line for line in out if line.startswith("WIRE") or "PROBLEM" in line])
        self.assertIn("AT sh010_LTXAlpha_v001 -1 2.5", out)  # left of the node and lower (cvt1.68), below the MediaIn at 0,0

    def test_cutout(self):
        out = self.lua(fusion_link.loader_lua("fusion", "abc", "t_v001", "/r/m.1001.exr", 1001, 12, True))
        text = "\n".join(out)
        for line in ("LTXAG LOADER t_v001 1001 1012", "LTXAG CUTOUT MatteControl1", "WIRE MatteControl1.Background MediaIn",
                     "WIRE MatteControl1.Foreground t_v001", "SET MatteControl1.PostMultiplyImage 1", "AT t_v001 -3 2.5",
                     "AT MatteControl1 -1 2.5"):
            self.assertIn(line, out, text)
        # the matte on the saved frames, Clear before and after
        self.assertEqual([x for x in out if x.startswith("KEY")], ["KEY 1000 6", "KEY 1001 4", "KEY 1012 4", "KEY 1013 6"])
        self.assertEqual(text.count("WIRE"), 2)  # nothing of the user's was touched
        self.assertNotIn("PROBLEM", text)

    def test_place_left_and_lower(self):
        # a tool already where the patch would go: the patch moves down, keeping its columns
        out = self.lua('new("Merge", -2, 2)\n' + fusion_link.loader_lua("fusion", "abc", "t_v001", "/r/m.1001.exr", 1001, 12, True))
        self.assertIn("AT t_v001 -3 4.5", out, "\n".join(out))
        self.assertIn("AT MatteControl1 -1 4.5", out)

    def test_locate(self):
        out = self.lua(fusion_link.locate_lua("fusion", "abc", "Comp:/LTX Alpha Gen/"))
        for line in ("LTXAG MAPPED /x/LTX Alpha Gen/", "LTXAG COMP /x/sh010.comp", "LTXAG SIZE 2048 1152"):
            self.assertIn(line, out)

    def test_render(self):
        out = self.lua(fusion_link.render_lua("fusion", "abc", "t1-0", 1001, 1123))
        self.assertLess(out.index("SET ofx.saveToken t1-0"), out.index("RENDER ofx 1001 1123 true"))
        self.assertEqual([x for x in out if x.startswith(("CALL", "RENDER"))], ["CALL Lock", "RENDER ofx 1001 1123 true", "CALL Unlock"])
        self.assertIn("LTXAG RENDERED", out)
        self.assertNotIn("SET ofx.saveToken ", out)  # Save Output leaves the token
        # cvt1.70: reading the masks clears it after the render, so the viewer doesn't keep those frames
        out = self.lua(fusion_link.render_lua("fusion", "abc", "m1-0", 1001, 1123, clear=True))
        self.assertLess(out.index("RENDER ofx 1001 1123 true"), out.index("SET ofx.saveToken "))
        # cvt1.72: the comp's render range (1-9 in the mock) is put back after the render
        self.assertLess(out.index("CALL Unlock"), out.index("ATTRS 1-9"))
        # cvt1.73: watched for a second afterwards (Fusion Studio moves them late); in Resolve the playhead is synced
        self.assertIn("bmd.wait(0.1)", fusion_link.render_lua("fusion", "abc", "t1-0", 1001, 1123))
        self.assertNotIn("GetCurrentVideoItem", fusion_link.render_lua("fusion", "abc", "t1-0", 1001, 1123))
        self.assertIn("GetCurrentVideoItem", fusion_link.render_lua("resolve", "abc", "t1-0", 1001, 1123))
        out = self.lua(fusion_link.abort_lua("fusion", "abc"))
        self.assertEqual([x for x in out if x.startswith("CALL")], ["CALL AbortRender", "CALL Unlock"])


if __name__ == "__main__":
    unittest.main()
