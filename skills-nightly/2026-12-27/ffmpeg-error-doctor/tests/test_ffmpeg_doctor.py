"""Tests for ffmpeg_doctor. The logs are real output of FFmpeg 4.2, 6.1, 7.0 and a 2026 build
(file name suffix v4, v6, v7, v8), run on generated test clips."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "ffmpeg_doctor.py")
sys.path.insert(0, os.path.dirname(SCRIPT))

import ffmpeg_doctor as doctor  # noqa: E402
from ffmpeg_command import Command, join_graph, split_graph  # noqa: E402


def log(name):
    with open(os.path.join(HERE, "fixtures", name + ".log"), encoding="utf-8", errors="replace") as fh:
        return fh.read()


def first(name):
    return doctor.analyse(log(name))[0]


def check(command):
    return doctor.analyse(None, command)[0]


def ids(run):
    return [f["id"] for f in run.findings]


class Failures(unittest.TestCase):
    def test_causes(self):
        expected = {
            "scaleodd-v4": "odd-size", "scaleodd-v8": "odd-size", "crfcopy-v6": "filter-copy",
            "cut-v6": "moov", "nofile-v6": "no-such-file", "nodir-v6": "no-such-file",
            "badfiltopt-v8": "filter-option", "vsync-v8": "removed-option", "subrip-v4": "container-codec",
            "progopt-v8": "option-side", "subswin-v6": "subtitle-path", "smartq-v8": "stray-quotes",
            "concatsize-v8": "size-mismatch", "fcnoaudio-v7": "graph-audio", "cuda-v6": "hardware"}
        for name, cause in expected.items():
            run = first(name)
            self.assertEqual(ids(run)[0], cause, name)
            self.assertEqual(run.findings[0]["level"], "error", name)

    def test_only_one_cause_not_its_consequences(self):
        self.assertEqual(ids(first("scaleodd-v8")), ["odd-size"])
        self.assertNotIn("Conversion failed", str(first("scaleodd-v8").findings))

    def test_new_versions_hide_a_misspelled_filter(self):
        run = first("nofilter-v8")
        self.assertIn("No option name near", run.findings[0]["evidence"][0])
        self.assertEqual(ids(run), ["filter-name"])
        self.assertIn("scale=640:-2", run.corrected)

    def test_missing_output_folder_is_not_a_missing_input(self):
        self.assertIn("folder of the output", first("nodir-v6").findings[0]["title"])
        self.assertIn('mkdir -p "nodir"', first("nodir-v6").findings[0]["fix"])
        self.assertIn("nope.mp4", first("nofile-v6").findings[0]["title"])

    def test_existing_file_with_exit_code_0(self):
        old, new = first("existsnotty-v6"), first("existsnotty-v8")
        self.assertEqual((old.exit, new.exit), (0, 239))
        self.assertTrue(old.failed and new.failed)

    def test_out_of_memory(self):
        text = log("ok-v6").split("frame=")[0] + "Killed\nexit code 137\n"
        self.assertEqual(ids(doctor.analyse(text)[0]), ["killed"])

    def test_not_installed(self):
        run = doctor.analyse("FileNotFoundError: [Errno 2] No such file or directory: 'ffmpeg'\n")[0]
        self.assertEqual(ids(run), ["not-installed"])


class SilentProblems(unittest.TestCase):
    """Runs that end with exit code 0 and a wrong file."""

    def test_overwritten_pictures(self):
        run = first("glob-v6")
        self.assertEqual(run.exit, 0)
        self.assertEqual(ids(run)[0], "overwritten")
        self.assertIn("4 source pictures", run.findings[0]["title"])
        self.assertIn('-pattern_type glob -i "frames/*.png"', run.corrected)

    def test_other_silent_problems(self):
        expected = {"listmissing-v6": "list-missing", "ssend-v6": "empty-output", "odd444-v7": "pixel-format",
                    "hevc-v8": "hevc-tag", "trunc265-v6": "partial-input", "vp9mp4sub-v6": "unused-input-1"}
        for name, cause in expected.items():
            run = first(name)
            self.assertFalse(run.failed, name)
            self.assertIn(cause, ids(run), name)

    def test_colon_cuts_drawtext(self):
        old, new = first("drawcolon-v6"), first("drawcolon-v8")
        self.assertFalse(old.failed)
        self.assertTrue(new.failed)
        for run in (old, new):
            self.assertEqual(ids(run), ["drawtext-escape"])
            self.assertIn("text='Jam 10\\:30':fontsize=40", run.corrected)

    def test_clean_run(self):
        run = first("ok-v6")
        self.assertEqual((ids(run), run.corrected), ([], None))


class Corrections(unittest.TestCase):
    def fixed(self, command):
        return check(command).corrected

    def test_copy_keeps_the_other_stream(self):
        self.assertEqual(first("crfcopy-v6").corrected, "ffmpeg -y -i clip.mp4 -vf scale=640:-2 -c:a copy out.mp4")

    def test_software_encoder(self):
        self.assertEqual(first("cuda-v6").corrected, "ffmpeg -y -i clip.mp4 -c:v libx264 out.mp4")

    def test_concat_inputs_get_one_size(self):
        out = first("concatsize-v8").corrected
        self.assertEqual(out.count("pad=1280:720"), 2)
        self.assertIn("[in0][0:a][in1][1:a]concat", out)

    def test_silent_track_and_size_together(self):
        out = first("fcnoaudio-v7").corrected.replace(" \\\n ", "")
        self.assertIn("-f lavfi -t 2 -i anullsrc=r=48000:cl=stereo", out)
        self.assertIn("[2:a]concat", out)
        self.assertIn("pad=1280:720", out)

    def test_command_only(self):
        self.assertEqual(self.fixed("ffmpeg -c:v libx264 -i a.mp4 b.mp4"), "ffmpeg -i a.mp4 -c:v libx264 b.mp4")
        self.assertEqual(self.fixed("ffmpeg -i a.mp4 b.mp4 -crf 20"), "ffmpeg -i a.mp4 -crf 20 b.mp4")
        self.assertEqual(self.fixed("ffmpeg -ss 1m30s -i a.mp4 b.mp4"), "ffmpeg -ss 90 -i a.mp4 b.mp4")
        self.assertEqual(self.fixed("ffmpeg -i a.mp3 -af atempo=0.25 b.mp3"),
                         "ffmpeg -i a.mp3 -af atempo=0.5,atempo=0.5 b.mp3")
        self.assertIn("-shortest", self.fixed("ffmpeg -loop 1 -i a.jpg -i b.mp3 c.mp4"))
        self.assertEqual(self.fixed("ffmpeg -loop 1 -i a.jpg -i b.mp3 c.mp4 -shortest").count("-shortest"), 1)

    def test_windows_command(self):
        out = self.fixed('C:\\ff\\ffmpeg.exe -i "C:\\Video Saya\\a.mp4" -vf "subtitles=C:\\Video Saya\\a.srt:'
                         "force_style='FontSize=24'\" out.mp4")
        self.assertIn('-i "C:\\Video Saya\\a.mp4"', out)
        self.assertIn("subtitles='C\\:/Video Saya/a.srt':force_style='FontSize=24'\"", out)

    def test_good_commands_stay_untouched(self):
        for command in (
                "ffmpeg -i a.mp4 -c:v libx264 -crf 23 -c:a aac -b:a 128k -movflags +faststart b.mp4",
                "ffmpeg -ss 10 -to 20 -i a.mp4 -c copy b.mp4",
                "ffmpeg -framerate 30 -i img_%03d.png -c:v libx264 -pix_fmt yuv420p b.mp4",
                "ffmpeg -hwaccel cuda -i a.mp4 -vf scale_cuda=1280:-2 -c:v h264_nvenc -cq 23 -preset p5 b.mp4",
                'ffmpeg -i a.mp4 -vf "fps=10,scale=320:-1,split[x][y];[x]palettegen[p];[y][p]paletteuse" b.gif',
                "ffmpeg -f rawvideo -pix_fmt rgb24 -s 640x480 -r 30 -i - -pix_fmt yuv420p b.mp4",
                "ffmpeg -c:v h264_cuvid -i a.mp4 -c:v h264_nvenc b.mp4",
                "ffmpeg -i a.mp4 -i b.png -filter_complex '[0:v][1:v]overlay=W-w-10:10' -c:a copy c.mp4"):
            self.assertEqual(ids(check(command)), [], command)

    def test_filter_graph_round_trip(self):
        for graph in ("[0:v]scale=640:-2[a];[a][1:v]hstack", "drawtext=text='a,b; c':x=1,fps=10",
                      "select='eq(n\\,1)'", "scale=1:2,,x", "[0:v]scale=640:-2[v"):
            self.assertEqual(join_graph(split_graph(graph)), graph)

    def test_shell_redirection_is_not_an_output(self):
        self.assertEqual(len(Command("ffmpeg -i a.mp4 b.mp4 2>&1 | tee x.log").outputs), 1)


class Cli(unittest.TestCase):
    def run_cli(self, *args, **kw):
        return subprocess.run([sys.executable, SCRIPT] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, **kw)

    def fixture(self, name):
        return os.path.join(HERE, "fixtures", name + ".log")

    def test_exit_codes(self):
        self.assertEqual(self.run_cli(self.fixture("ok-v6")).returncode, 0)
        self.assertEqual(self.run_cli(self.fixture("scaleodd-v8")).returncode, 1)
        for bad in (self.run_cli("-", input=b"hello\n"), self.run_cli("missing.log"),
                    self.run_cli("--command", 'ffmpeg -i "a.mp4 b.mp4')):
            self.assertEqual(bad.returncode, 2)
            self.assertNotIn(b"Traceback", bad.stderr)

    def test_json(self):
        data = json.loads(self.run_cli(self.fixture("scaleodd-v8"), "--json").stdout.decode("utf-8"))
        self.assertEqual(data[0]["findings"][0]["id"], "odd-size")
        self.assertEqual(data[0]["corrected_command"], "ffmpeg -y -i clip.mp4 -vf scale=640:-2 out.mp4")

    def test_ci_stamps_and_powershell_encoding(self):
        text = log("scaleodd-v8")
        stamped = "\n".join("2026-12-26T10:00:00.1234567Z " + x for x in text.split("\n"))
        self.assertEqual(ids(doctor.analyse(stamped)[0]), ["odd-size"])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ps.log")
            with open(path, "wb") as fh:
                fh.write(text.encode("utf-16"))
            self.assertIn(b"641x361 is odd", self.run_cli(path).stdout)

    def test_two_runs_in_one_log(self):
        runs = doctor.analyse(log("ok-v6") + log("scaleodd-v8"))
        self.assertEqual([r.failed for r in runs], [False, True])


if __name__ == "__main__":
    unittest.main()
