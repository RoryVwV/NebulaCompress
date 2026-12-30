"""Regression tests. Run using python -m unittest -v in the source directory."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import threading
import time
import unittest
from unittest.mock import patch
import tkinter as tk

import engine
from engine import (Job, Cancelled, VideoInfo, MediaError, command, encode,
                    parse_info, probe_video, plan, thumbnail)
from view import State, Renderer
from main import drop_path


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.info = VideoInfo(Path("movie.mp4"), 10_000_000, 1920,1080,10,60,7800,0,1,160,2,"aac")

    def test_all_strengths(self):
        for speed in range(3):
            values = [plan(self.info, k, speed) for k in range(101)]
            for a,b in zip(values, values[1:]):
                self.assertLessEqual(a.crf,b.crf)
                self.assertGreaterEqual(a.maxrate,b.maxrate)
                self.assertGreaterEqual(a.audio_rate,b.audio_rate)
                self.assertGreaterEqual(a.estimate,b.estimate)
            self.assertEqual((values[0].crf,values[100].crf),(17,36))
            self.assertLess(values[-1].estimate,values[0].estimate/3)

    def test_speed_does_not_change_fps(self):
        for speed in range(3):
            opts = command(self.info,plan(self.info,50,speed),"out.mp4")
            self.assertNotIn("-vf",opts)
            self.assertNotIn("-r",opts)
            limited = command(self.info,plan(self.info,50,speed,30),"out.mp4")
            self.assertIn("fps=30",limited)
            self.assertEqual(plan(self.info,50,speed,60).fps_cap,0)

    def test_cover_rotation_and_missing_metadata(self):
        data = {"streams":[{"index":0,"codec_type":"video","disposition":{"attached_pic":1},
                             "width":512,"height":512},
                            {"index":1,"codec_type":"audio","bit_rate":"N/A"},
                            {"index":2,"codec_type":"video","width":1919,"height":1079,
                             "avg_frame_rate":"0/0","r_frame_rate":"30000/1001",
                             "duration":"5.0","side_data_list":[{"rotation":-90}]}],
                "format":{"duration":"N/A"}}
        i = parse_info(__file__,data)
        self.assertEqual((i.width,i.height,i.video_index,i.audio_index),(1079,1919,2,1))
        self.assertAlmostEqual(i.fps,29.97,places=3)
        self.assertEqual(i.duration,5)
        self.assertIn("pad=ceil(iw/2)*2:ceil(ih/2)*2",command(i,plan(i),"out"))
        data["streams"].pop()
        with self.assertRaises(MediaError):
            parse_info(__file__,data)

    def test_windows_and_layout(self):
        state = State(dnd=True)
        layout = Renderer()
        for w,h in ((900,668),(700,520),(1080,845),(1350,1002)):
            layout.render(state,w,h)
            self.assertNotIn("start",layout.hot)
            self.assertEqual(layout.hit(*layout.xy(509,315)), "slider")
            self.assertEqual(layout.hit(*layout.xy(750,140)), "browse")
            self.assertEqual(layout.hit(*layout.xy(100,385)), "level0")
            self.assertEqual(layout.hit(*layout.xy(483,385)), "level2")
        state.info = self.info
        for lang in ("ru","en"):
            state.lang = lang
            for phase in ("idle","working","stopping","done"):
                state.phase = phase
                layout.render(state)
                self.assertEqual("start" in layout.hot,not state.busy)
                self.assertEqual("cancel" in layout.hot,phase=="working")
                self.assertEqual("browse" in layout.hot,not state.busy)
                self.assertEqual("show" in layout.hot,phase=="done")


class EncodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory()
        cls.folder = Path(cls.tmp.name)
        cls.src = cls.folder/"Тест с пробелами 01.mp4"
        cls.make("-f","lavfi","-i","testsrc2=size=480x270:rate=30",
                 "-f","lavfi","-i","anullsrc=r=44100:cl=stereo","-t","2",
                 "-c:v","libx264","-preset","veryfast","-crf","18","-c:a","aac",str(cls.src))
        cls.info = probe_video(cls.src)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @staticmethod
    def make(*args):
        subprocess.run([engine.FFMPEG,"-v","error","-nostdin",*args],check=True,
                       creationflags=engine.FLAGS)

    def test_drop_and_preview(self):
        self.assertEqual(drop_path(tk.Tcl(),"{"+self.src.as_posix()+"}"),self.src)
        self.assertTrue(thumbnail(self.info, Job()).startswith(b"\x89PNG"))

    def test_endpoints_actual_video_and_no_overwrite(self):
        original = self.src.read_bytes()
        first = engine.output_path(self.info,self.folder)
        first.write_bytes(b"keep")
        sizes=[]
        for level in (0,50,100):
            report=[]
            dst=encode(self.info,plan(self.info,level),self.folder,
                       progress=lambda sec,speed:report.append(sec))
            details=probe_video(dst)
            sizes.append(details.size)
            self.assertTrue(report)
            self.assertGreater(report[-1],1)
            self.assertAlmostEqual(details.duration,self.info.duration,delta=.1)
            self.assertTrue(details.has_audio)
            self.assertEqual((details.width,details.height,details.fps),(480,270,30))
            self.make("-xerror","-i",str(dst),"-f","null","-")
        self.assertGreater(sizes[0],sizes[1])
        self.assertGreater(sizes[1],sizes[2])
        self.assertLess(sizes[2],self.info.size)
        self.assertEqual(self.src.read_bytes(),original)
        self.assertEqual(first.read_bytes(),b"keep")

    def test_odd_silent_and_explicit_limit(self):
        path = self.folder/"odd.mkv"
        self.make("-f","lavfi","-i","testsrc=size=321x181:rate=50","-t","1.2",
                  "-c:v","ffv1","-pix_fmt","yuv444p",str(path))
        info=probe_video(path)
        result=probe_video(encode(info,plan(info,75,2,24),self.folder))
        self.assertFalse(result.has_audio)
        self.assertEqual((result.width,result.height,result.fps),(322,182,24))

    def test_invalid_and_failed_cleanup(self):
        path = self.folder/"broken.mov"
        path.write_bytes(b"broken")
        with self.assertRaises(MediaError):
            probe_video(path)
        with patch.object(engine,"FFMPEG",str(self.folder/"missing.exe")):
            with self.assertRaises(MediaError):
                encode(self.info,plan(self.info),self.folder)
        self.assertFalse(list(self.folder.glob(".nebula-*")))

    def test_cancel_before_and_during_encoding(self):
        job = Job()
        job.cancel()
        with self.assertRaises(Cancelled):
            encode(self.info,plan(self.info),self.folder,job)
        job = Job()
        before = set(self.folder.iterdir())
        def slow_command(*args):
            cmd = command(*args)
            cmd.insert(cmd.index("-i"),"-re")
            return cmd
        def stop():
            for _ in range(200):
                if job.process is not None:
                    break
                time.sleep(.01)
            job.cancel()
        thread=threading.Thread(target=stop)
        thread.start()
        with patch.object(engine, "command", slow_command):
            with self.assertRaises(Cancelled):
                encode(self.info,plan(self.info),self.folder,job)
        thread.join()
        self.assertIsNone(job.process)
        self.assertEqual(before,set(self.folder.iterdir()))


if __name__=="__main__":
    unittest.main()
