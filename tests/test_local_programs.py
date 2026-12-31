"""How the local steps use other programs: which are needed, which encoder, when they stop, what they leave."""

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from PIL import Image

from tests import fixture
from tests._util import tripwire_http
from tests.test_cli import run_cli

from nanoodle import MediaRef, NanoodleError, RunError, Workflow
from nanoodle import local_media
from nanoodle.media import make_data_url, media_from_file
from nanoodle.scheduler import GraphRun

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


def media(name):
    return media_from_file(fixture(os.path.join("media", name))).url


def picture(colour=(200, 30, 40), size=(64, 48), mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")


def workflow(node, wires, extra=(), links=()):
    """``node`` with media wired to its ports: {port: (upload type, url)}."""
    nodes, all_links = [node, *extra], list(links)
    for i, (port, (kind, url)) in enumerate(wires.items()):
        field = {"upload": "image", "vupload": "video", "aupload": "audio", "mupload": "model"}[kind]
        nodes.append({"id": "u%d" % i, "type": kind, "fields": {field: url}})
        all_links.append({"id": "w%d" % i, "from": {"node": "u%d" % i, "port": field},
                          "to": {"node": node["id"], "port": port}})
    return Workflow.from_dict({"nodes": nodes, "links": all_links}, api_key="k", http=tripwire_http)


class FakeFfmpeg(unittest.TestCase):
    """Tests with a shell script in place of ffmpeg."""

    def setUp(self):
        if os.name == "nt":
            self.skipTest("the stand-in is a shell script")
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.log = os.path.join(self.folder, "log")

    def program(self, name, script):
        """Put a program on PATH in front of the real ones. It logs its arguments first."""
        path = os.path.join(self.folder, "bin", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "$@" >> "%s"\n%s\n' % (self.log, script))
        os.chmod(path, 0o755)
        patch = mock.patch.dict(os.environ, PATH=os.path.dirname(path) + os.pathsep + os.environ["PATH"])
        patch.start()
        self.addCleanup(patch.stop)

    def calls(self):
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()


class EncoderTest(FakeFfmpeg):
    def test_the_first_encoder_that_works_is_used_and_remembered(self):
        self.program("ffmpeg", 'case "$*" in *rc_mode*) exit 0;; *) echo "Unknown encoder" >&2; exit 1;; esac')
        self.assertEqual(local_media.h264_args(), ["-c:v", "libopenh264", "-rc_mode", "off"])
        self.assertEqual(len(self.calls()), 2)      # libx264 was asked first
        local_media.h264_args((1920, 1080), 60)
        self.assertEqual(len(self.calls()), 2)

    def test_a_bit_rate_suits_the_picture(self):
        self.program("ffmpeg", 'case "$*" in *h264_nvenc*) exit 0;; *) exit 1;; esac')
        self.assertEqual(local_media.h264_args((1920, 1080), 30), ["-c:v", "h264_nvenc", "-b:v", "31104000"])
        self.assertEqual(local_media.h264_args((64, 64), 10)[-1], "1000000")

    def test_many_steps_ask_once(self):
        self.program("ffmpeg", "sleep 0.2")
        threads = [threading.Thread(target=local_media.h264_args) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.calls()), 1)

    def test_without_one_the_run_stops_before_it_pays(self):
        self.program("ffmpeg", "exit 1")
        self.program("ffprobe", "exit 1")
        clip = media("clipA.mp4")
        paid = {"id": "p", "type": "llm", "fields": {"model": "m", "prompt": "hi"}}
        for node, wires in (
                ({"type": "combine", "fields": {}}, {"clip1": ("vupload", clip), "clip2": ("vupload", clip)}),
                ({"type": "depthshift", "fields": {}},
                 {"image": ("upload", picture()), "depth": ("upload", picture())})):
            with self.subTest(node["type"]), self.assertRaises(NanoodleError) as ctx:
                workflow({"id": "x", "name": "Film", **node}, wires, [paid]).run()
            error = ctx.exception
            self.assertNotIsInstance(error, RunError)
            self.assertEqual((error.code, error.node_id, error.node_name), ("missing-tool", "x", "Film"))
            self.assertIn("no working H.264 encoder (tried libx264, libopenh264, ", str(error))

    def test_a_search_that_was_stopped_is_not_an_answer(self):
        self.program("ffmpeg", "exec sleep 5")
        with self.assertRaises(NanoodleError) as ctx:
            local_media.h264_args(deadline=time.monotonic() + .2)
        self.assertEqual(ctx.exception.code, "timeout")
        self.program("ffmpeg", "exit 0")
        self.assertEqual(local_media.h264_args()[1], "libx264")


class ClearClipTest(FakeFfmpeg):
    """A clip with see-through parts, for programs that not every computer has."""

    CLIP = "data:video/webm;base64,AAAA"

    def kinds(self, count, **files):
        """What becomes of the pictures. ``files``: what ffmpeg makes of one, by the ending that is asked for."""
        for kind, data in files.items():
            with open(os.path.join(self.folder, kind), "wb") as f:
                f.write(data)
        self.program("ffprobe", """case "$*" in
*packet=*) echo '{"packets":[%s]}';;
*show_frames*) echo '{"streams":[{"time_base":"1/1"}],"frames":[%s]}';;
*) echo '{"streams":[{"codec_type":"video","codec_name":"vp9","pix_fmt":"yuv420p","width":2,"height":2,"tags":{"ALPHA_MODE":"1"}}]}';;
esac""" % (",".join('{"pts_time":"%d","duration_time":"1"}' % at for at in range(count)),
           ",".join('{"best_effort_timestamp":%d}' % at for at in range(count))))
        self.program("ffmpeg", """case "$*" in *"-c:v libvpx-vp9 -i"*|*libwebp*) ;; *) echo "read without the see-through parts" >&2; exit 1;; esac
for last; do :; done; kind="%s/${last##*.}"
[ -e "$kind" ] || { echo "Unknown ${last##*.}" >&2; exit 1; }
i=0; case "$last" in *%%d*) while [ $i -lt %d ]; do /bin/cp "$kind" "${last%%%%%%d*}$i.png"; i=$((i+1)); done;; *) /bin/cp "$kind" "$last";; esac"""
                     % (self.folder, count))
        return {url[:15] for url in local_media.extract_video_frames(self.CLIP, count, 1, "start").values()}

    def test_a_picture_that_takes_more_than_its_share_becomes_a_webp_and_never_a_jpeg(self):
        out = io.BytesIO()
        Image.frombytes("RGBA", (600, 600), os.urandom(600 * 600 * 4)).save(out, "PNG")
        noise = out.getvalue()
        self.assertGreater(len(noise) * 4 / 3, 2 ** 26 / 40)
        self.assertEqual(self.kinds(2, png=noise, webp=b"x"), {"data:image/png;"})
        self.assertEqual(self.kinds(40, webp=b"x"), {"data:image/webp"})
        os.unlink(os.path.join(self.folder, "webp"))        # an ffmpeg that writes none keeps the PNG
        with self.assertRaises(NanoodleError) as caught:
            self.kinds(40)
        self.assertEqual((caught.exception.code, str(caught.exception)), (
            "media-failed", "These frames are larger than 64 MB together. Take fewer frames or use a smaller video."))

    def test_an_ffmpeg_that_cannot_read_the_see_through_parts_says_so(self):
        self.program("ffprobe", """case "$*" in
*packet=*) echo '{"packets":[{"pts_time":"0"}]}';;
*) echo '{"streams":[{"codec_type":"video","codec_name":"vp8","width":2,"height":2,"tags":{"alpha_mode":"1"},"time_base":"1/1"}],"frames":[{"best_effort_timestamp":0}]}';;
esac""")
        self.program("ffmpeg", """case "$*" in *"-c:v libvpx -i"*) echo "Unknown decoder 'libvpx'" >&2; exit 1;; esac""")
        with self.assertRaises(NanoodleError) as caught:
            local_media.extract_video_frames(self.CLIP, 1)
        self.assertEqual(caught.exception.code, "missing-tool")
        self.assertRegex(str(caught.exception), "see-through parts of the clip.*libvpx")


class NeededProgramsTest(unittest.TestCase):
    """What is refused before the run on a computer that has none of the programs."""

    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch("nanoodle.local_media.shutil.which", return_value=None).start()

    def refused(self, node, wires, **more):
        try:
            workflow({"id": "x", "name": "Step", **node}, wires, **more).run()
        except NanoodleError as error:
            if isinstance(error, RunError):
                return False
            self.assertEqual((error.code, error.node_id), ("missing-tool", "x"), str(error))
            return True
        return False

    def test_steps_that_always_need_ffmpeg(self):
        clip, sound = ("vupload", media("clipA.mp4")), ("aupload", media("nn-tone.wav"))
        for node_type, wires in (("vframes", {"video": clip}), ("extractaudio", {"video": clip}),
                                 ("soundtrack", {"video": clip, "audio": sound}), ("mixaudio", {"audio2": sound}),
                                 ("trimvideo", {"video": clip}), ("combine", {"clip1": clip, "clip2": clip})):
            with self.subTest(node_type):
                self.assertTrue(self.refused({"type": node_type, "fields": {}}, wires))

    def test_steps_that_do_not(self):
        clip = ("vupload", media("clipA.mp4"))
        for node_type, fields, wires in (
                ("resize", {"width": 8}, {"image": ("upload", picture())}),
                ("trim", {"length": .5}, {"audio": ("aupload", media("nn-tone.wav"))}),
                ("combine", {"dedup": "false"}, {"clip1": clip, "clip2": clip})):
            with self.subTest(node_type):
                self.assertFalse(self.refused({"type": node_type, "fields": fields}, wires))

    def test_settings_outside_their_limits(self):
        clip, image = ("vupload", media("clipA.mp4")), ("upload", picture())
        model = ("mupload", media("sprite-knight.glb"))
        for node_type, fields, wires, message in (
                ("vframes", {"frames": 49}, {"video": clip}, "frames must be between 1 and 48"),
                ("vframes", {"stride": 0}, {"video": clip}, "stride"),
                ("vframes", {"startSec": 2, "endSec": 1}, {"video": clip}, "endSec must be at or after startSec"),
                ("depthshift", {"shiftX": 0}, {"image": image, "depth": image}, "non-zero shiftX or shiftY"),
                ("slice-3d", {"slices": 4}, {"model": model}, "slices must be between 8 and 128"),
                ("slice-3d", {"resolution": 47.5}, {"model": model}, "resolution must be an integer"),
                ("sprite-stack-render", {"pitch": 91}, {"sheet": image}, "pitch must be between 0 and 90"),
                ("render3d", {"width": 2049}, {"model": model}, "16 to 2048 pixels"),
                ("render3d", {"clipAxis": "w"}, {"model": model}, "x, y or z")):
            with self.subTest(node_type, fields=fields):
                with self.assertRaisesRegex(NanoodleError, message) as ctx:
                    workflow({"id": "x", "type": node_type, "fields": fields}, wires).run()
                self.assertNotIsInstance(ctx.exception, RunError)
                self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("invalid-setting", "x"))


class StopTest(FakeFfmpeg):
    """A stuck program must go, and its files with it, by the time the run returns."""

    def setUp(self):
        super().setUp()
        self.temp = os.path.join(self.folder, "temp")
        os.mkdir(self.temp)
        patch = mock.patch.object(tempfile, "tempdir", self.temp)
        patch.start()
        self.addCleanup(patch.stop)
        self.pid = os.path.join(self.folder, "pid")
        for name in ("ffmpeg", "ffprobe"):
            self.program(name, 'echo $$ > "%s"\nexec sleep 30' % self.pid)

    def step(self, kind="extractaudio", ports=("video",), **fields):
        given = {"video": ("vupload", media("clipA.mp4")), "audio": ("aupload", media("nn-tone.wav"))}
        return workflow({"id": "x", "type": kind, "fields": fields}, {port: given[port] for port in ports})

    def assert_clean(self):
        self.assertEqual(os.listdir(self.temp), [])
        with open(self.pid, encoding="utf-8") as f, self.assertRaises(ProcessLookupError):
            os.kill(int(f.read()), 0)

    def stopped(self, code, wf, **options):
        started = time.monotonic()
        with self.assertRaises(RunError) as ctx:
            wf.run(**options)
        self.assertEqual(ctx.exception.code, code)
        self.assertLess(time.monotonic() - started, 5)
        self.assert_clean()

    def test_limit_of_the_run(self):
        self.stopped("timeout", self.step(), timeout_ms=400)

    def test_limit_of_the_run_in_steps_with_several_programs(self):
        for kind, ports in (("mixaudio", ["audio"]), ("trimvideo", ["video"]), ("soundtrack", ["video", "audio"])):
            with self.subTest(kind), mock.patch.object(local_media, "_encodes", return_value=True):
                self.stopped("timeout", self.step(kind, ports, keepSound=True, start=.1), timeout_ms=400)

    def test_limit_of_the_step(self):
        self.stopped("timeout", self.step(timeoutMs=400), timeout_ms=60000)

    def test_cancel(self):
        cancel = threading.Event()
        timer = threading.Timer(.4, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        self.stopped("cancelled", self.step(), cancel=cancel)

    def test_signal_handled_after_ffmpeg_has_already_stopped(self):
        # A group signal can reach the program before Python runs the handler on the main thread.
        self.program("ffprobe", "exit 1")
        path = os.path.join(self.folder, "graph.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(GRAPH % media("clipA.mp4"))
        wait = GraphRun._wait

        def after_exit(run, _seconds):
            item = wait(run, 5)
            if item and item[0] == "x" and signum:
                signal.raise_signal(signum)
            return item

        for script, signum, code in (("kill -INT $$", signal.SIGINT, "cancelled"),
                                    ("kill -TERM $$", signal.SIGTERM, "cancelled"),
                                    ("exit 255", signal.SIGINT, "cancelled"),
                                    ("exit 255", signal.SIGTERM, "cancelled"),
                                    ("kill -TERM $$", None, "media-failed"),
                                    ("exit 255", None, "media-failed"),
                                    ("exit 2", None, "media-failed"),
                                    ("exit 2", signal.SIGINT, "media-failed")):
            with self.subTest(script=script, signum=signum), mock.patch.object(GraphRun, "_wait", after_exit):
                self.program("ffmpeg", script)
                status, out, err = run_cli(["run", path, "--json", "--out", os.path.join(self.folder, "out")])
                self.assertEqual(status, 130 if signum else 1, err)
                report = json.loads(out)
                self.assertEqual(report["runError"]["code"], code)
                self.assertEqual([(e["nodeId"], e["code"]) for e in report["errors"]], [("x", code)])
                self.assertEqual(report["nodes"]["v"]["status"], "done")
                self.assertEqual(report["costUsd"], 0)
                self.assertEqual(os.listdir(self.temp), [])

    def test_sigterm_ends_the_command_like_ctrl_c(self):
        path = os.path.join(self.folder, "graph.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(GRAPH % media("clipA.mp4"))
        program = subprocess.Popen(
            [sys.executable, "-m", "nanoodle", "run", path, "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": SRC, "TMPDIR": self.temp})
        self.addCleanup(program.kill)
        give_up = time.monotonic() + 20
        while not os.path.exists(self.pid) and time.monotonic() < give_up:
            time.sleep(.05)
        time.sleep(.2)
        program.send_signal(signal.SIGTERM)
        out, err = program.communicate(timeout=20)
        self.assertEqual(program.returncode, 130, err)
        self.assertIn(b"interrupted (SIGTERM)", out)
        self.assert_clean()


GRAPH = ('{"nodes": [{"id": "v", "type": "vupload", "fields": {"video": "%s"}},'
         ' {"id": "x", "type": "extractaudio", "fields": {}}],'
         ' "links": [{"id": "l", "from": {"node": "v", "port": "video"}, "to": {"node": "x", "port": "video"}}]}')


class MessageTest(FakeFfmpeg):
    def test_errors_do_not_name_temporary_folders(self):
        self.program("ffprobe", 'echo "$8: Invalid data in $(basename "$8")" >&2; for f; do :; done; '
                                'echo "$f: Invalid data" >&2; exit 1')
        self.program("ffmpeg", "exit 1")
        with self.assertRaises(NanoodleError) as ctx:
            local_media.extract_video_frames(media("clipA.mp4"))
        self.assertEqual(ctx.exception.code, "media-failed")
        self.assertIn("video.mp4: Invalid data", str(ctx.exception))
        self.assertNotIn("nanoodle-media-", str(ctx.exception))
        self.assertNotIn(tempfile.gettempdir() + os.sep, str(ctx.exception))


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class RealFfmpegTest(unittest.TestCase):
    def make(self, *args, suffix=".mp4"):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "clip" + suffix)
            subprocess.run(["ffmpeg", "-v", "error", *args, path], check=True, timeout=60)
            return media_from_file(path)

    def probe(self, url, entries):
        out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "V:0", "-show_entries",
                              "stream=" + entries, "-of", "default=nw=1", "pipe:0"],
                             input=MediaRef(url).bytes(), capture_output=True, check=True).stdout.decode()
        return dict(line.split("=") for line in out.split())

    def test_many_frames_take_one_pass(self):
        clip = self.make("-f", "lavfi", "-i", "testsrc=s=64x48:r=10:d=8", "-pix_fmt", "yuv420p")
        real, runs = local_media._run, []

        def count(*args, **options):
            runs.append(args[0])
            return real(*args, **options)

        with mock.patch.object(local_media, "_run", count):
            used = []
            for frames in (12, 48):
                runs.clear()
                self.assertEqual(len(local_media.extract_video_frames(clip, frames, .1)), frames)
                used.append(len(runs))
        self.assertEqual(used[0], used[1])      # it was one program for every frame
        self.assertLess(used[1], 5)

    def test_one_pass_finds_the_frames_that_jumps_find(self):
        clip = self.make("-f", "lavfi", "-i", "testsrc=s=64x48:r=12.5:d=3", "-pix_fmt", "yuv420p")
        for direction in ("start", "end"):
            with self.subTest(direction), mock.patch.object(local_media, "_SECONDS_PER_JUMP", .01):
                jumps = local_media.extract_video_frames(clip, 9, .3, direction)
            with self.subTest(direction), mock.patch.object(local_media, "_SECONDS_PER_JUMP", 1e9):
                one_pass = local_media.extract_video_frames(clip, 9, .3, direction)
            shades = [[Image.open(io.BytesIO(MediaRef(frame).bytes())).convert("L").resize((8, 6)).tobytes()
                       for frame in frames.values()] for frames in (jumps, one_pass)]
            for a, b in zip(*shades, strict=True):
                self.assertLess(max(abs(x - y) for x, y in zip(a, b)), 12)

    def test_joining_different_frame_rates_keeps_every_picture_and_the_length(self):
        clips = [self.make("-f", "lavfi", "-i", "testsrc=s=64x48:r=%d:d=1" % rate, "-pix_fmt", "yuv420p")
                 for rate in (30, 10)]
        for order in (clips, clips[::-1]):
            out = self.probe(local_media.concat_videos(order, dedup=False), "nb_read_frames,duration")
            self.assertEqual(out["nb_read_frames"], "40")
            self.assertAlmostEqual(float(out["duration"]), 2, delta=.04)

    def test_a_soundtrack_on_an_odd_sized_webm(self):
        clip = self.make("-f", "lavfi", "-i", "testsrc=s=65x47:r=10:d=1", "-c:v", "libvpx", suffix=".webm")
        real = local_media._ffmpeg

        def no_copy(args, **options):       # some builds put VP8 into MP4; others refuse
            if "copy" in args:
                raise NanoodleError("ffmpeg failed: codec not supported in container", code="media-failed")
            return real(args, **options)

        with mock.patch.object(local_media, "_ffmpeg", no_copy):
            out = local_media.mux_soundtrack(clip, media("nn-tone.wav"))
        self.assertEqual(self.probe(out, "codec_name,width,height"),
                         {"codec_name": "h264", "width": "66", "height": "48"})

    def test_a_soundtrack_without_sound(self):
        with self.assertRaisesRegex(NanoodleError, "has no sound in it") as ctx:
            local_media.mux_soundtrack(media("clipA.mp4"), media("clipSilent.mp4"))
        self.assertEqual(ctx.exception.code, "media-failed")

    def test_depth_shift_step(self):
        fields = {"frames": "6", "fps": "12", "shiftX": "4"}
        wf = workflow({"id": "x", "type": "depthshift", "fields": fields},
                      {"image": ("upload", picture()), "depth": ("upload", picture((255, 255, 255)))})
        out = self.probe(wf.run().nodes["x"].out["video"].url, "codec_name,width,height,nb_read_frames,duration")
        self.assertEqual(out, {"codec_name": "h264", "width": "64", "height": "48",
                               "duration": "0.500000", "nb_read_frames": "6"})


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class PercentFolderTest(unittest.TestCase):
    def test_a_temporary_folder_with_a_percent_sign_in_its_name(self):
        with tempfile.TemporaryDirectory(suffix="-100%d") as folder, mock.patch.object(tempfile, "tempdir", folder):
            video = local_media.depth_shift_video(picture(), picture((255, 255, 255)), 4, 0, 6, 12)
            frames = local_media.extract_video_frames(video, 2, start_sec=0, end_sec=1)
        self.assertEqual({url[:22] for url in frames.values()}, {"data:image/jpeg;base64"})


class DepthShiftPlanTest(unittest.TestCase):
    def test_limits_and_defaults(self):
        for fields, plan in (((), (24, 0, 24, 24)), (("", "", 0, 0), (24, 0, 24, 24)),
                             ((-900, 700, 999, 99), (-512, 512, 240, 60)), ((0, "3", 1, 7.5), (0, 3, 2, 8))):
            with self.subTest(fields):
                self.assertEqual(local_media.depth_shift_plan(*fields), plan)


if __name__ == "__main__":
    unittest.main()
