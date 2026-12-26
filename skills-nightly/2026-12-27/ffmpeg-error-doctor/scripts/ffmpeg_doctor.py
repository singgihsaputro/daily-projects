#!/usr/bin/env python3
"""Explain why an ffmpeg run failed, or finished with a wrong file, and correct the command.

Usage:
  ffmpeg_doctor.py ffmpeg.log                         log with the command on its first line
  ffmpeg_doctor.py ffmpeg.log --command 'ffmpeg ...'  log and the command that was run
  ffmpeg_doctor.py --command 'ffmpeg ...'             check a command before running it
  ffmpeg ... 2>&1 | ffmpeg_doctor.py -                read stdin

Exit codes: 0 nothing wrong found, 1 problems found, 2 input not recognised.
Reads only the files named; runs nothing and makes no network calls.
"""

import argparse
import gzip
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ffmpeg_fixes as fx  # noqa: E402
from ffmpeg_command import (Command, FILTER_OPTS, FILTER_OPTS_A, FILTER_OPTS_C, FILTER_OPTS_V,  # noqa: E402
                            IMAGE_EXT, ext, filter_names, split_graph)
from ffmpeg_names import ENCODERS, FILTERS  # noqa: E402

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
STAMP = re.compile(r"^(?:\S*\s*)?\[?\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?\]?[ |]+")
CTX = re.compile(r" @ (?:0x)?[0-9a-fA-F]{6,}")
COMMAND = re.compile(r"^(?:.*?[$>#+%]\s*|\s*(?:Command|Running|Executing|cmd):?\s*)?"
                     r"(\"?(?:[A-Za-z]:\\|[./~])?(?:[\w .()\\/-]*[\\/])?ffmpeg(?:\.exe)?\"?\s+-.*)$", re.I)
# Consequences of an earlier error, never the cause.
GENERIC = re.compile(
    r"^(Error opening (input|output) files?\b|Conversion failed|Error initializing output stream|"
    r"Failed to inject frame|Error while (processing|filtering)|Error reinitializing|"
    r"Error parsing (options|global)|Error splitting|Error binding|Error initializing complex|"
    r"Error : |Failed to set value)|"
    r"Terminating thread|Task finished with error|Nothing was written into|Could not open encoder|"
    r"Error while opening encoder|Error sending frames|Error reinitializing|Failed to configure|"
    r"Error initializing (the muxer|a simple|filter)|Error selecting an encoder|"
    r"Could not write header|Error while filtering|Error opening (input|output)|"
    r"Error muxing|Error submitting|Error writing trailer|Error closing", re.I)


def seconds(text):
    m = re.match(r"^(-?)(\d+):(\d\d):(\d\d(?:\.\d+)?)$", text or "")
    if m:
        return (-1 if m.group(1) else 1) * (int(m.group(2)) * 3600 + int(m.group(3)) * 60 +
                                             float(m.group(4)))
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def clock(value):
    return "%d:%02d:%05.2f" % (value // 3600, value % 3600 // 60, value % 60)


class Run:
    """One ffmpeg run: its command, files, streams, messages and result."""

    def __init__(self, lines=()):
        self.lines = []
        self.command_text = None
        self.version = None
        self.inputs, self.outputs = [], []
        self.used_inputs = set()
        self.exit = None
        self.time, self.frames, self.dup, self.drop = None, 0, 0, 0
        self.progress = False
        self.interrupted = False
        self.findings = []
        self.cmd = None
        self.cmd_error = None
        current = None
        for line in lines:
            plain = CTX.sub("", line)
            self.lines.append(plain)
            m = re.match(r"^ffmpeg version (\S+)", plain)
            if m:
                self.version = m.group(1)
            m = re.match(r"^(Input|Output) #(\d+), (.+?), (?:from|to) '(.*)':", plain)
            if m:
                current = {"format": m.group(3), "url": m.group(4), "streams": [], "duration": None}
                (self.inputs if m.group(1) == "Input" else self.outputs).append(current)
            m = re.match(r"^\s+Duration: ([\d:.]+)", plain)
            if m and current is not None:
                current["duration"] = seconds(m.group(1))
            m = re.match(r"^\s+Stream #\d+:(\d+)\S*?: (Video|Audio|Subtitle|Data|Attachment): (.*)", plain)
            if m and current is not None:
                current["streams"].append(self._stream(*m.groups()))
            m = re.match(r"^\s+Stream #(\d+):\d+.* -> ", plain)
            if m:
                self.used_inputs.add(int(m.group(1)))
            for t in re.findall(r"\btime=\s*(-?\d+:\d\d:\d\d\.\d+)", plain):
                self.time = seconds(t)
                self.progress = True
            m = re.search(r"\bframe=\s*(\d+)", plain)
            if m:
                self.frames, self.progress = int(m.group(1)), True
                d = re.search(r"dup=(\d+) drop=(\d+)", plain)
                if d:
                    self.dup, self.drop = int(d.group(1)), int(d.group(2))
            m = re.search(r"(?:^exit=|exit(?:ed with)?(?: code| status)?[:= ]+|returned non-zero exit "
                          r"status |returncode=)(\d+)\b", plain, re.I)
            if m:
                self.exit = int(m.group(1))
            if re.search(r"Exiting normally, received signal|^\^C|^Killed$|^Terminated$", plain):
                self.interrupted = True

    @staticmethod
    def _stream(index, kind, rest):
        s = {"index": int(index), "type": kind, "codec": re.split(r"[\s,(]", rest)[0]}
        if kind == "Video":
            size = re.search(r"(?:, |^)(\d{2,5})x(\d{2,5})\b", rest)
            if size:
                s["w"], s["h"] = int(size.group(1)), int(size.group(2))
            fps = re.search(r"([\d.]+)k? fps", rest)
            s["fps"] = fps.group(1) if fps else None
            pix = re.search(r"\b(yuvj?\d{3}p\w*|yuva\d{3}p\w*|gbrp?\w*|rgb\w+|bgr\w+|nv12|p010le|pal8|gray\w*)\b",
                            rest)
            s["pix_fmt"] = pix.group(1) if pix else None
            s["tag"] = "hvc1" if "hvc1" in rest else "hev1" if re.search(r"\bhev1\b", rest) else None
            s["still"] = "attached pic" in rest or s["codec"] in ("mjpeg", "png")
        return s

    def add(self, fid, level, title, why, fix, evidence=None, fixer=None, match=None):
        for f in self.findings:
            if f["id"] == fid:
                if evidence and evidence not in f["evidence"]:
                    f["evidence"].append(evidence)
                f["count"] += 1
                return
        self.findings.append({"id": fid, "level": level, "title": title, "why": why, "fix": fix,
                              "evidence": [evidence] if evidence else [], "count": 1,
                              "fixer": fixer, "match": match})

    def has(self, *ids):
        return any(f["id"] in ids for f in self.findings)

    @property
    def failed(self):
        if any(f["level"] == "error" for f in self.findings):
            return True
        return self.exit not in (None, 0) or any(
            re.search(r"^Conversion failed!", x) for x in self.lines)


# (id, level, regex, title, why, fix, fixer). Titles may use {name} groups of the regex.
# Levels: error = this stops the run; output = the run ends but the file is wrong.
RULES = [
    ("not-installed", "error",
     r"(?:ffmpeg: (?:command )?not found|'ffmpeg' is not recognized|spawn ffmpeg ENOENT|"
     r"No such file or directory: '(?:\S*/)?ffmpeg'|ffmpeg was not found)",
     "FFmpeg is not installed or not on the PATH",
     "The program was never started, so nothing in the command matters yet.",
     "Install it (`apt-get install ffmpeg`, `brew install ffmpeg`, `winget install Gyan.FFmpeg`) and open a new "
     "terminal, or give the full path. In Docker, install it in the image that runs the code.", None),
    ("shared-library", "error", r"error while loading shared libraries: (?P<lib>\S+?):",
     "The ffmpeg program cannot find the library {lib}",
     "The binary was built against another version of the library than the one installed.",
     "Reinstall ffmpeg from one source (package manager or a static build), and remove the other copy "
     "(`which -a ffmpeg`).", None),
    ("smart-quotes", "error", r"No such filter: '[\u201c\u201d\u2018\u2019]",
     "Curly quotes in the command",
     "The command was copied from a web page or document. The shell does not treat curly quotes as quotes, so they "
     "became part of the filter.", "Type straight quotes.", fx.filter_name),
    ("option-side", "error",
     r"Option (?P<opt>[\w:]+) \(.*\) cannot be applied to (?P<side>input|output) url",
     "-{opt} is on the wrong side of -i",
     "FFmpeg applies options to the next file in the command. Input options go in front of their `-i`, output "
     "options go behind the inputs and in front of the output file.", "Move the option.", fx.side_of_input),
    ("option-side", "error", r"Codec AVOption (?P<opt>\w+) .*is not a decoding option",
     "-{opt} is on the wrong side of -i",
     "It is an encoder option, but it stands in front of an input file.",
     "Move it behind the inputs, in front of the output file.", fx.side_of_input),
    ("option-side", "error", r"Unknown decoder '(?P<name>\S+)'",
     "The encoder {name} stands in front of -i",
     "In front of an input, `-c:v` and `-c:a` choose a decoder. {name} can only encode.",
     "Move the codec option behind the inputs.", fx.side_of_input),
    ("removed-option", "error", r"Unrecognized option '(?P<opt>vsync|map_channel|filter_complex_script|"
     r"filter_script\S*)'",
     "This FFmpeg version no longer has -{opt}",
     "The option was deprecated for years and newer builds removed it.",
     "Use `-fps_mode` for `-vsync`, the `pan` or `channelsplit` filter for `-map_channel`, and "
     "`-/filter_complex FILE` for `-filter_complex_script FILE`.", fx.renamed_option),
    ("unknown-option", "error", r"Unrecognized option '(?P<opt>[^']+)'",
     "-{opt} is not an option of this FFmpeg",
     "It is misspelled, belongs to another program, or needs a library this build does not have.",
     "Check the spelling with `ffmpeg -h full | grep -i NAME`. A word that is not an option at all often means "
     "that a quote is missing before it.", None),
    ("missing-value", "error", r"Missing argument for option '(?P<opt>[^']+)'",
     "-{opt} has no value", "The command ends right after an option that needs a value.",
     "Add the value and the output file. A line continuation (`\\`) with a space behind it also cuts a command "
     "off.", None),
    ("no-output", "error", r"At least one output file must be specified",
     "The command has no output file",
     "FFmpeg only printed the information about the input.",
     "Add an output file at the end. To only look at a file, use `ffprobe FILE`.", None),
    ("bad-time", "error", r"Invalid duration (?:specification )?for (?:option )?(?P<opt>\w+): (?P<val>\S+)",
     "-{opt} does not understand the time {val}",
     "FFmpeg reads seconds (`90`, `1.5`) or `HH:MM:SS` (`00:01:30`).", "Rewrite the time.",
     fx.duration_value),
    ("time-order", "error", r"-to value smaller than -ss",
     "-to lies before -ss", "The cut ends before it starts.",
     "Swap the values, or use `-t LENGTH` for a length.", None),
    ("http-refused", "error", r"(?:HTTP error|Server returned) (?P<code>4\d\d|5\d\d)[ \w]*",
     "The web server answered {code}",
     "FFmpeg never got the video. 401 and 403 mean that the link needs a login, a header, or has expired (signed "
     "links often do); 404 means that the address is wrong; 5xx is a server problem.",
     "Open the link in a browser first. For links that check the page they came from, put "
     "`-headers \"Referer: https://SITE/\"` or `-user_agent \"...\"` in front of `-i`. Fetch a fresh link when it "
     "is signed.", None),
    ("dns", "error", r"Failed to resolve hostname (?P<host>[^\s:]+)",
     "The host name {host} does not resolve", "There is a typing error in the address, or no network or DNS "
     "(common in containers).", "Test it with `curl -I URL` on the same machine.", None),
    ("net-refused", "error", r"Connection to (?P<host>\S+) failed: (?P<why>.*)",
     "No connection to {host}: {why}", "The server or port is not reachable from this machine.",
     "Check host, port and firewall. For streaming (`rtmp://`), the server must be running before ffmpeg starts.",
     None),
    ("unsafe-list", "error", r"Unsafe file name '(?P<file>.*)'",
     "The concat list has a path that FFmpeg treats as unsafe",
     "Absolute paths, `..` and unusual characters in a list file are refused by default.",
     "Add `-safe 0` in front of the `-i` of the list.", fx.concat_safe),
    ("list-missing", "output", r"Impossible to open '(?P<file>.*)'",
     "A file in the concat list is missing: {file}",
     "FFmpeg skips it and everything after it, writes a shorter video, and often still ends with exit code 0.",
     "Fix the path. Paths in the list are relative to the list file, not to the folder you are in.", None),
    ("moov", "error", r"moov atom not found",
     "The input is not a complete MP4/MOV file",
     "The index (`moov`) is missing. The download or recording stopped early, the file is empty, or it is not a "
     "video at all (a saved error page, for example).",
     "Check it with `ls -l FILE` and `head -c 200 FILE`, then download or copy it again. For an interrupted "
     "recording, a tool such as untrunc can rebuild it from a good file of the same camera; FFmpeg cannot.",
     None),
    ("pattern-none", "error", r"Could find no file (?:or sequence )?with path '(?P<file>[^']*)' and index in the "
     r"range (?P<range>\S+)",
     "No picture matches {file} starting at {range}",
     "The number of digits must match the names (`%03d` is 001, `%04d` is 0001), and FFmpeg only looks for a "
     "first number from 0 to 4.",
     "Fix the pattern, or add `-start_number N` in front of `-i` when the numbers start higher.", None),
    ("is-directory", "error", r"Error opening input: Is a directory|: Is a directory$",
     "The input is a folder", "`-i` takes one file.",
     "Name a file, or a pattern such as `folder/img_%03d.png` for pictures.", None),
    ("input-format", "error", r"Unknown input format: '(?P<fmt>\S+?)'",
     "This build cannot read the input format {fmt}",
     "Capture formats belong to one system: dshow and gdigrab to Windows, avfoundation to macOS, x11grab and v4l2 "
     "to Linux.", "Use the one for your system; `ffmpeg -devices` lists what the build has.", None),
    ("same-file", "error", r"^(?:\[[^\]]*\] )?Output (?P<file>.*?) (?:appears to be )?same as Input #\d+|"
     r"cannot edit existing files in-place",
     "The output is the same file as the input", "FFmpeg cannot change a file in place.",
     "Write to a new name and rename it afterwards.", fx.new_name),
    ("exists", "error", r"File '(?P<file>.*)' already exists\. Exiting",
     "The output file {file} already exists",
     "FFmpeg asked whether to overwrite it, and there was nobody to answer (a script, a server, `-nostdin` or `-n`).",
     "Add `-y` to overwrite, after checking that the old file can go, or choose another name.", None),
    ("no-format", "error", r"(?:Unable to choose an output format for|Unable to find a suitable output format for) "
     r"'(?P<file>[^']*)'",
     "FFmpeg cannot tell the file type of \"{file}\"",
     "It reads the type from the extension. A name that you did not mean as an output is usually a shell problem: "
     "a space in a file name without quotes, or a `\\` with a space behind it.",
     "Give the output an extension such as `.mp4`, and quote names with spaces.", fx.drop_stray_backslash),
    ("output-streams", "error", r"Output file (?:#\d+ )?does not contain any stream",
     "Nothing is left to write into the output",
     "The options removed every stream (`-vn` and `-an` together), or the input has no stream that this file type "
     "can hold.", "Compare the streams of the input with the output type and the `-map`, `-vn`, `-an` options.",
     None),
    ("map-none", "error", r"Stream map '(?P<map>[^']*)' matches no streams",
     "-map asks for a stream that the input does not have",
     "Often a video without sound with `-map 0:a`, or a sound file with `-map 0:v`.",
     "Add `?` behind the map to make it optional (`-map 0:a?`), or remove it.", fx.optional_map),
    ("file-index", "error", r"Invalid (?:input )?file index:? ?(?P<n>\d+)",
     "The command uses input {n}, which does not exist",
     "Inputs are counted from 0: with two `-i`, they are 0 and 1.", "Correct the number, or add the missing `-i`.",
     None),
    ("map-label", "error", r"Output with label '(?P<label>[^']*)' does not exist",
     "-map asks for the label [{label}], which no filter produces",
     "The label is misspelled, or already used by another filter or `-map`. Each label can be used once.",
     "Use the name at the end of the filter chain. To use a picture twice, add `split`.", None),
    ("graph-audio", "error", r"Stream specifier '?:a(?::\d+)?'? in filtergraph description .* matches no streams",
     "A filter needs sound, but one input has none",
     "`concat` and `amix` need every input that they name. A clip without a sound track breaks the graph.",
     "Give that clip a silent track with `anullsrc`, or use `concat=...:a=0`.", fx.silent_track),
    ("graph-label", "error", r"Stream specifier '(?P<label>[^']*)' in filtergraph description .* matches no streams",
     "The filter graph uses [{label}] a second time, or before it exists",
     "The output of a filter can be used once. After that the label is gone.",
     "Duplicate it first: `[x]split[x1][x2]` for pictures, `asplit` for sound. Check the spelling too.", None),
    ("graph-open", "error", r"Filter (?:'(?P<f1>[^':]+)\S*'|(?P<f2>[\w:]+)) has (?:output \d+ \((?P<label>[^)]*)\)|"
     r"an unconnected output|an unconnected input)|Filter '\S+' has input \d+ .*unconnected",
     "A filter output leads nowhere", "Every labelled end of a filter graph must go into a filter or a `-map`.",
     "Add `-map \"[label]\"` for it, or delete that chain. To throw it away, end it in `nullsink` or `anullsink`.",
     None),
    ("simple-complex", "error", r"(?:Filtergraph '.*' was specified for a stream fed from a complex|"
     r"Simple and complex filtering cannot be used together|fed from a complex filtergraph)",
     "-vf and -filter_complex work on the same stream",
     "A stream takes its filters from one place only.", "Put the `-vf` filters at the end of the complex graph.",
     fx.merge_simple),
    ("simple-inputs", "error", r"Simple filtergraph '.*' was expected to have exactly 1 input and 1 output",
     "-vf is used with more than one input",
     "`-vf` takes one picture in and gives one out. Overlay, stacking and crossfades need `-filter_complex`.",
     "Use `-filter_complex` with the same text.", fx.to_complex),
    ("filter-copy", "error", r"Filtering and streamcopy cannot be used together|codec copy was selected",
     "A filter cannot be used with -c copy",
     "`copy` passes the data on without decoding it, so there is no picture or sound for the filter to change.",
     "Re-encode the filtered stream and keep `copy` for the other one.", fx.stop_copy),
    ("av-filter", "error", r"Cannot connect (?:video|audio) filter to (?:audio|video) input|"
     r"Filtergraph has an? (?:video|audio) output, cannot connect it to (?:audio|video) output stream",
     "A video filter is applied to sound, or the other way round",
     "`-vf` is for pictures and `-af` for sound.", "Use the matching option.", fx.swap_av),
    ("drawtext-escape", "error", r"No option name near '(?P<near>[^']*)'",
     "A filter option cannot be read near \"{near}\"",
     "`:` separates the options of a filter. A colon, a Windows drive letter or a stray quote inside a value ends "
     "it too early.",
     "Escape the colon as `\\:` and put the value in single quotes inside the double quotes of the shell. For "
     "longer texts use `drawtext=textfile=text.txt`.", fx.drawtext_escape),
    ("subtitle-path", "error", r"Unable to parse (?:\"original_size\" )?option value \"(?P<val>[^\"]*)\" as image size",
     "The Windows path of the subtitle file is not escaped",
     "The colon behind the drive letter ends the file name, and the rest is read as the next option.",
     "Write it as `subtitles='C\\:/folder/file.srt'`, with forward slashes.", fx.windows_path),
    ("subtitle-open", "error", r"Unable to open (?P<file>.+\.(?:srt|ass|ssa|vtt))\b",
     "The subtitle file {file} cannot be opened",
     "The path is relative to the folder in which ffmpeg runs. An apostrophe, comma or backslash in the path also "
     "breaks it.", "Check the path, or copy the file to a simple name next to the video.", None),
    ("subtitle-charset", "error", r"Invalid UTF-8 in decoded subtitles text",
     "The subtitle file is not UTF-8", "Older .srt files use a Windows code page.",
     "Convert it (`iconv -f CP1252 -t UTF-8 old.srt > new.srt`), or add the code page to the filter: "
     "`subtitles=old.srt:charenc=CP1252`. Use CP1251 for Cyrillic, CP1254 for Turkish, GB18030 for Chinese.",
     None),
    ("empty-filter", "error", r"No such filter: ''",
     "There is an empty filter in the chain",
     "Two commas or semicolons follow each other, or the chain ends with one.", "Remove the extra separator.",
     fx.empty_filter),
    ("filter-name", "error", r"No such filter: '(?P<name>[^']+)'",
     "FFmpeg does not know the filter {name}",
     "It is misspelled, newer than this FFmpeg, or this build was made without it (`drawtext` needs libfreetype, "
     "`subtitles` needs libass).",
     "Check with `ffmpeg -filters | grep NAME`. For a filter that is missing, install a full build.",
     fx.filter_name),
    ("filter-option", "error", r"Error applying option '(?P<opt>[^']+)' to filter '(?P<f>[^']+)': Option not found|"
     r"\[Parsed_\w+\] Option '(?P<opt2>[^']+)' not found",
     "The filter does not have the option {opt}", "The option name is misspelled or belongs to another filter.",
     "List the options with `ffmpeg -h filter=NAME`.", None),
    ("filter-syntax", "error", r"Mismatched '\[' found|Unable to find|Bad \(empty\?\) label",
     "A label in the filter graph is not closed", "A label needs both brackets: `[name]`.",
     "Add the missing bracket.", None),
    ("tempo", "error", r"Value (?P<v>[\d.]+) for parameter 'tempo' out of range",
     "atempo does not accept {v}", "One `atempo` filter goes from 0.5 to 100.",
     "Use several after each other: 0.25 is `atempo=0.5,atempo=0.5`.", fx.atempo),
    ("value-range", "error", r"Value (?P<v>\S+) for parameter '(?P<opt>[^']+)' out of range (?P<r>\[.*?\])",
     "{opt} does not accept {v}; the range is {r}", "The value lies outside what the option allows.",
     "Choose a value in the range.", None),
    ("crop-size", "error", r"Invalid too big or non positive size for width '(?P<w>[^']*)' or height '(?P<h>[^']*)'",
     "crop {w}x{h} is larger than the picture", "`crop` can only cut away.",
     "Enlarge the picture first so that it fills the crop.", fx.fit_box),
    ("pad-size", "error", r"Padded dimensions cannot be smaller than input|Input area .* not within the padded area",
     "pad is smaller than the picture", "`pad` can only add borders.",
     "Scale the picture down to fit first.", fx.fit_box),
    ("size-mismatch", "error", r"parameters \(.*\) do not match the corresponding|Input \d+ (?:height|width) \d+ does "
     r"not match input|main timebase \(.*\) do not match",
     "The videos that are joined have different sizes or frame rates",
     "`concat`, `xfade`, `hstack` and `vstack` need inputs of the same size; `xfade` also needs the same frame rate "
     "and time base.", "Bring every input to one size, shape and frame rate inside the graph.", fx.match_inputs),
    ("odd-size", "error", r"(?P<side>width|height) not divisible by 2 \((?P<size>\d+x\d+)\)|"
     r"Picture (?:width|height) must be an integer multiple of the specified chroma",
     "The picture size {size} is odd", "H.264 and H.265 in the usual 4:2:0 format need an even width and height.",
     "Use `-2` instead of `-1` in `scale`, or round the size to even numbers.", fx.even),
    ("profile-444", "error", r"(?P<p>\w+) profile doesn't support (?P<c>4:\d:\d|a bit depth of \d+)",
     "The {p} profile does not support {c}",
     "The input has more colour detail (4:4:4, from screen recordings and PNG) or more bits than the profile allows.",
     "Add `-pix_fmt yuv420p`.", fx.yuv420p),
    ("preset", "error", r"(?:invalid preset '(?P<p>[^']*)'|Unable to parse (?:\"preset\" )?option value \"(?P<p2>[^\"]*)\")",
     "The encoder has no preset \"{p}\"",
     "x264 and x265 know ultrafast, superfast, veryfast, faster, fast, medium, slow, slower, veryslow, placebo. "
     "NVENC knows p1 to p7.", "Use one of them.", fx.preset),
    ("movflags", "error", r"Error setting option movflags to value (?P<v>[^\s.]+)",
     "-movflags does not know {v}", "The flag is misspelled. The usual one is `+faststart`.", "Correct it.",
     fx.movflags),
    ("bad-number", "error", r"Error setting option (?P<opt>\w+) to value (?P<v>.*?)\.?$|"
     r"Unable to parse (?:\"(?P<opt2>\w+)\" )?option value \"(?P<v2>[^\"]*)\"",
     "-{opt} does not accept \"{v}\"", "The option expects a number or one of a list of words.",
     "Correct the value; `ffmpeg -h encoder=NAME` lists what is allowed.", None),
    ("low-bitrate", "error", r"Bitrate (?P<b>\d+) is extremely low",
     "The bitrate {b} is in bits per second", "Without a unit, `-b:v 5` means 5 bits per second.",
     "Write `k` or `M`: `-b:v 5M` for 5 Mbit/s. For good quality without a target size, use `-crf 23` instead.",
     None),
    ("encoder-lib", "error", r"Unknown encoder '(?P<name>libx264|libx265|libmp3lame|libopus|libvpx-vp9|libsvtav1|"
     r"libaom-av1|libvorbis|libwebp|\w+_(?:nvenc|qsv|vaapi|amf|videotoolbox))'",
     "This FFmpeg build has no {name}",
     "The name is right, but the build was made without it. Minimal builds (some conda, Linux distribution and "
     "Lambda packages) leave out libx264 and libx265 because of their licence; hardware encoders depend on the system.",
     "Install a full build and check with `ffmpeg -encoders | grep NAME`. Several copies may be installed: "
     "`which -a ffmpeg`.", fx.software_encoder),
    ("encoder-name", "error", r"Unknown encoder '(?P<name>[^']+)'",
     "FFmpeg does not know the encoder {name}",
     "It is misspelled, or left out of public builds (libfdk_aac is, because of its licence).",
     "Use the built-in `aac` instead of libfdk_aac, and check others with `ffmpeg -encoders`.", fx.known_encoder),
    ("bsf-name", "error", r"Bitstream filter not found|Unknown bitstream filter (?P<name>\S+)",
     "The bitstream filter name is not known", "It is misspelled.", "List them with `ffmpeg -bsfs`.", None),
    ("experimental", "error", r"The encoder '(?P<name>\S+)' is experimental",
     "The built-in {name} encoder is experimental", "FFmpeg refuses it unless you insist.",
     "Use the library version (`libopus`, `libvorbis`), which also sounds better.", fx.opus_encoder),
    ("experimental-mp4", "error", r"(?P<c>\w+) in MP4 support is experimental",
     "This older FFmpeg writes {c} into MP4 only when told to", "Newer versions do it without asking.",
     "Add `-strict -2` in front of the output file, or use a newer FFmpeg, or write `.mkv`.", fx.strict),
    ("sample-rate", "error", r"Specified sample rate (?P<r>\d+) is not supported",
     "The audio encoder does not accept {r} Hz",
     "Opus works with 48000, 24000, 16000, 12000 and 8000 Hz; MP3 with 44100, 48000, 32000 and a few lower ones.",
     "Use `-ar 48000` for Opus and `-ar 44100` for MP3, or leave `-ar` out.", fx.sample_rate),
    ("nvenc-session", "error", r"OpenEncodeSessionEx failed: (?P<why>.*?)(?: \(\d+\))?(?::|$)",
     "NVENC did not start a session: {why}",
     "\"out of memory\" often means too many encodes at the same time (consumer cards have a limit), \"unsupported "
     "device\" that the card has no encoder for this codec.",
     "Run fewer encodes at once, or use the software encoder.", fx.software_encoder),
    ("nvenc-driver", "error", r"Driver does not support the required nvenc API version|minimum required Nvidia driver",
     "The NVIDIA driver is too old for this FFmpeg", "The build needs a newer encoder interface.",
     "Update the driver, or use an older FFmpeg build or the software encoder.", fx.software_encoder),
    ("vaapi-upload", "error", r"Impossible to convert between the formats supported by the filter",
     "Pictures are on the wrong side: in memory instead of on the GPU, or the reverse",
     "Hardware encoders and filters need frames on the GPU; normal filters need them in memory.",
     "For VAAPI encoding add `-vaapi_device /dev/dri/renderD128` and end the filters with `format=nv12,hwupload`. "
     "For CUDA, put `hwdownload,format=nv12` in front of a normal filter.", fx.vaapi_upload),
    ("hardware", "error", r"Cannot load (?P<lib>libcuda|nvcuda|libnvidia-encode|nvEncodeAPI)\S*|"
     r"Error creating a MFX session|Failed to initialise VAAPI|No VA display found|No capable devices found|"
     r"Device creation failed|No device available for decoder|Failed setup for format \w+: hwaccel",
     "The hardware encoder or decoder is not available here",
     "The command asks for a GPU that this machine does not have, or that is hidden (a container without `--gpus all` "
     "or `/dev/dri`, a virtual machine, a missing driver).",
     "Use the software encoder, or give the container access to the GPU. Test with `nvidia-smi` or `vainfo`.",
     fx.software_encoder),
    ("container-codec", "error", r"Could not find tag for codec (?P<c>\S+) in stream|"
     r"Only VP8 or VP9 or AV1 video|codec not currently supported in container|"
     r"Exactly one MP3 audio stream is required|(?P<c2>\w+) only supported in MP4|"
     r"[Vv]ideo codec \w+ not compatible with flv|GIF muxer supports only|muxer supports only codec|"
     r"Unsupported (?:audio|video) codec",
     "The output file type cannot hold this codec",
     "WebM takes only VP8, VP9 or AV1 with Opus or Vorbis; MP4 takes no .srt subtitles or raw WAV sound; .mp3 holds "
     "MP3 only; GIF has its own format.",
     "Convert that stream to a codec the type accepts, or write `.mkv`, which holds almost everything.",
     fx.container_codec),
    ("image-single", "error", r"Cannot write more than one file with the same name|Could not get frame filename number",
     "Many pictures go to one picture file",
     "FFmpeg writes every frame, and the name has room for one.",
     "Add `-frames:v 1` for a single picture, or number them: `thumb_%03d.jpg`.", fx.one_frame),
    ("bad-expression", "error", r"Cannot parse expression for (?P<side>\w+): '(?P<e>[^']*)'|"
     r"Undefined constant or missing '\(' in '(?P<e2>[^']*)'",
     "FFmpeg cannot calculate \"{e}\"", "The expression has a name that the filter does not know.",
     "In `scale`, use `iw`, `ih`, `a`; in `overlay`, `W`, `H`, `w`, `h`.", None),
    ("frame-rate", "error", r"Invalid frame ?rate(?: value)?: (?P<v>\S+)", "-r does not accept the frame rate {v}",
     "It must be a positive number or a fraction such as 30000/1001.", "Write a real rate, for example `-r 30`.",
     None),
    ("crash", "error", r"Segmentation fault", "FFmpeg itself crashed",
     "This is a bug in the build, not in the command. Static Linux builds are known to crash when they look up a "
     "host name.", "Use another build or version. For a web address, download the file with `curl -L -o in.mp4 URL` "
     "first.", None),
    ("disk-full", "error", r"No space left on device", "The disk is full",
     "The output is cut off at that point.", "Free space or write to another disk, delete the partial file, and "
     "run it again.", None),
    ("permission", "error", r"Permission denied", "No permission to read or write the file",
     "The user that runs ffmpeg cannot open it. Inside Docker, or for a snap package, folders outside the allowed "
     "ones look like this as well.", "Check with `ls -l`, and write to a folder you own.", None),
    ("queue", "error", r"Too many packets buffered for output stream",
     "One stream starts much later than the other", "FFmpeg ran out of room while it waited for the first packet.",
     "Add `-max_muxing_queue_size 4096` in front of the output file.", None),
    ("nan-audio", "error", r"Input contains \(near\) NaN",
     "The sound contains broken samples", "A filter or a damaged input produced numbers that are not sound.",
     "Look for `volume`, `loudnorm` or `amix` with a zero division, or decode the input to WAV first to find the "
     "damaged place.", None),
    ("codec-params", "error", r"Could not find codec parameters for stream (?P<n>\d+)",
     "FFmpeg cannot read stream {n} of the input",
     "The stream starts too late in the file, or the file is damaged.",
     "Put `-analyzeduration 100M -probesize 100M` in front of `-i`.", None),
    ("not-media", "error", r"Invalid data found when processing input|Invalid argument.*\bheader\b",
     "FFmpeg cannot read the input as audio or video", "The file is damaged, empty, or not what its name says.",
     "Check it with `ls -l FILE` and `file FILE`, and get it again.", None),
    ("no-such-file", "error", r"No such file or directory",
     "A file or folder does not exist", "FFmpeg does not create folders, and relative paths count from the folder "
     "in which it runs.", "Check the name and the folder. Quote names with spaces.", fx.quote_input),
    # The run ends, but the file is not what was asked for.
    ("trailing", "output", r"Trailing option\S* (?:were )?found",
     "Options behind the output file were ignored", "Options count for the next file, and there is none.",
     "Move them in front of the output file.", fx.trailing),
    ("text-percent", "output", r"Stray % near",
     "drawtext drops a text with a % sign", "`%` starts a variable. Older versions go on without the text and still "
     "end with exit code 0; newer ones stop.", "Add `expansion=none` to `drawtext`, or write `\\\\%`.",
     fx.drawtext_escape),
    ("option-unused", "output", r"Codec AVOption (?P<opt>\w+) .*has not been used for any stream",
     "-{opt} had no effect", "The chosen encoder does not have this option, so its default quality was used.",
     "Use the encoder's own option: `-cq` for NVENC, `-global_quality` for QSV, `-q:v` for mpeg4.",
     fx.quality_option),
    ("empty-output", "output", r"Output file is empty, nothing was encoded",
     "The output file is empty", "No frame passed the cut.",
     "Compare `-ss`, `-t` and `-to` with the length of the input.", None),
    ("partial-input", "output", r"partial file$|Packet corrupt|corrupt input packet",
     "The input ends too early", "The file was cut off while it was downloaded or copied. FFmpeg converts what is "
     "there and still ends with exit code 0.", "Get the file again and compare its size with the original.", None),
    ("damaged-video", "output", r"error while decoding MB|concealing \d+ DC|corrupt decoded frame|"
     r"non-existing PPS|Invalid NAL unit size|decode_slice_header error",
     "The input has damaged pictures", "FFmpeg fills them in with grey or smeared blocks, and still ends with exit "
     "code 0.", "Get the file again. To make a script stop on this, add `-xerror -err_detect explode` in front of "
     "`-i`.", None),
    ("timestamps", "output", r"[Nn]on-monoton\w+ DTS|non monotonically increasing dts|DTS \d+ < \d+ out of order",
     "The time stamps jump backwards",
     "Typical for `-f concat -c copy` with clips of different frame rate, size or codec. The result stutters, "
     "freezes or loses sound in some players.",
     "Join with the `concat` filter and re-encode, or convert all clips to the same settings first.", None),
    ("both-times", "output", r"-t and -to cannot be used together",
     "-t and -to are both given, and -to was ignored", "`-t` is a length, `-to` an end time.", "Keep one of them.",
     None),
]
RULES = [(i, lv, re.compile(rx), t, w, f, fn) for i, lv, rx, t, w, f, fn in RULES]


def fill(template, m, line):
    groups = {k: v for k, v in m.groupdict().items() if v is not None}
    for alias in ("opt", "p", "e", "c", "v"):
        groups.setdefault(alias, groups.get(alias + "2", ""))
    out = re.sub(r"\{(\w+)\}", lambda g: groups.get(g.group(1), "") or "", template)
    return re.sub(r"\s{2,}", " ", out).replace(' ""', "").strip()


def misread_filter(line, run):
    """Newer versions report a misspelled filter name as 'No option name near'."""
    graphs = [g for x in run.lines for g in re.findall(r"Error parsing filterchain '(.*)' around", x)]
    if run.cmd:
        graphs += [g for _, _, g in run.cmd.graphs()]
    for g in graphs:
        for name in filter_names(g):
            if name and name not in FILTERS and not re.search(r"[\[\]]", name):
                return name
    return None


def read_messages(run):
    """Match the log lines against the rules; the first cause that stops the run wins."""
    stopped = False
    for at, line in enumerate(run.lines):
        if re.match(r"^\s{4,}\S|^\s+(?:Metadata|Duration|Stream|built with|configuration|lib)", line) or \
                COMMAND.match(line):
            continue
        if re.search(r"Undefined constant or missing|Unable to parse", line) and \
                "as image size" not in line and any(
                re.search(r"Error setting option", x) for x in run.lines[at + 1:at + 3]):
            continue                      # the line after names the option
        for fid, level, rx, title, why, fix, fixer in RULES:
            m = rx.search(line)
            if not m:
                continue
            if fid == "not-media" and re.search(r"decod|packet|splitting|demuxing", line, re.I):
                break
            if fid == "no-such-file" and run.has("list-missing"):
                break
            if fid in ("no-such-file", "not-media", "permission") and stopped:
                break
            if level == "error" and stopped and not run.has(fid):
                break
            if fid == "drawtext-escape":
                name = misread_filter(line, run)
                near = m.group("near")
                if name:
                    quoted = re.search(r"[\"'\u201c\u201d\u2018\u2019]", name + near[-1:])
                    fid, title = "filter-name", "FFmpeg does not know the filter %s" % name
                    why = ("Newer versions print \"No option name near\" for this, which points at the options "
                           "although the name is wrong.")
                    fix = "Check the spelling with `ffmpeg -filters | grep NAME`."
                    if quoted:
                        fid, title = "stray-quotes", "Quote marks ended up inside the filter"
                        why = ("Curly quotes from a web page, or quotes inside quotes in a script (a Python list for "
                               "`subprocess` needs no extra quotes).")
                        fix = "Use one pair of straight quotes, or none in an argument list."
                    fixer = fx.filter_name
                    m = None
                elif any(re.search(r"(?:subtitles|ass|movie)=\W*(?:filename=)?'?[A-Za-z]\\*:", x)
                         for x in run.lines + [run.command_text or ""]):
                    fid, title = "subtitle-path", "The Windows path of the subtitle file is not escaped"
                    fixer = fx.windows_path
            text = fill(title, m, line) if m else title
            why_text = fill(why, m, line) if m and "{" in why else why
            if fid == "no-such-file":
                name = re.search(r"(?:Error opening output |Error opening input file )?(?P<f>[^\[\]]+?): No such file",
                                 line)
                name = name.group("f") if name and "Error opening input" not in name.group("f") else None
                later = next((re.search(r"Error opening input file (.*)\.$", x) for x in run.lines
                              if x.startswith("Error opening input file ")), None)
                name = name or (later.group(1) if later else None)
                output = "Error opening output" in line or (run.inputs and name and run.cmd and any(
                    o["url"] == name for o in run.cmd.outputs))
                if output:
                    text = "The folder of the output file does not exist"
                    name = re.sub(r"^\s*(?:Error opening output )?", "", name or "")
                    fix = "Create the folder first: `mkdir -p \"%s\"`." % (os.path.dirname(name) or name)
                    fixer = None
                elif name:
                    text = "The input file %s does not exist" % name
            run.add(fid, level, text, why_text, fix, line.strip(), fixer, m)
            stopped = stopped or level == "error"
            break
    if not stopped and (run.exit not in (None, 0) or any(x.startswith("Conversion failed") for x in run.lines)) \
            and not run.interrupted and not run.findings:
        rest = [x.strip() for x in run.lines if re.search(
            r"error|fail|invalid|unable|cannot|could not|unsupported|not (?:found|supported)", x, re.I)
            and not GENERIC.search(re.sub(r"^\[[^\]]*\]\s*", "", x)) and not COMMAND.match(x)
            and not x.startswith("  ")]
        run.add("unknown", "error", "The run failed for a reason this script does not know",
                "The first messages that are not just consequences are listed as evidence.",
                "Read the first one. Run the command again with `-loglevel verbose` when they do not explain it.")
        run.findings[-1]["evidence"] = rest[:5]


def check_result(run):
    """Find wrong results in a run that ended without an error."""
    wrote = any(re.search(r"\bvideo:\d+[kK]i?B audio:", x) for x in run.lines)
    if wrote and run.exit in (None, 0) and not any(x.startswith("Conversion failed") for x in run.lines):
        # The run got through: a GPU that was not there was replaced by software decoding.
        run.findings = [f for f in run.findings if f["id"] != "hardware"]
        for f in run.findings:
            f["level"] = "output"
    pictures = [o for o in run.outputs if o["format"].startswith("image2")]
    if run.inputs and len(pictures) >= 1 and "%" not in run.inputs[0]["url"]:
        src = run.inputs[0]["url"]
        hit = [o["url"] for o in pictures if os.path.dirname(o["url"]) == os.path.dirname(src)
               and ext(o["url"]) == ext(src) and ext(src) in IMAGE_EXT]
        if len(hit) >= 2:
            run.add("overwritten", "output", "%d source pictures were overwritten" % len(hit),
                    "The shell replaced `*.%s` by all file names. FFmpeg took the first as the input and the others as "
                    "outputs, so they now all show the first picture." % ext(src),
                    "Restore them from a backup before you run anything else. Then quote the pattern and add "
                    "`-pattern_type glob`.", "Output files: " + ", ".join(hit[:4]) +
                    (" and %d more" % (len(hit) - 4) if len(hit) > 4 else ""), fx.glob_input)
    if not run.progress and run.exit:
        for f in run.findings:            # the first file of the list was the missing one
            if f["id"] == "list-missing":
                f["level"] = "error"
    if run.exit == 137 or any(re.search(r"^Killed$|\bKilled\b.*ffmpeg", x) for x in run.lines):
        run.add("killed", "error", "The system killed ffmpeg, most likely because memory ran out",
                "There is no FFmpeg message because the program was ended from outside (exit code 137).",
                "Give it more memory, or need less: a smaller output size, a faster preset, `-threads 2`, and fewer "
                "inputs in one filter graph.")
    if run.failed:
        return
    if any(re.search(r"\bvideo:0[kK]i?B audio:0[kK]i?B", x) for x in run.lines):
        r = next(x for x in RULES if x[0] == "empty-output")
        if not run.has("empty-output"):
            run.add(r[0], r[1], r[3], r[4], r[5])
    for f, _, graph in run.cmd.graphs(FILTER_OPTS_C) if run.cmd else []:
        for s in split_graph(graph):
            at = re.search(r"offset=([\d.]+)", s["args"])
            src = re.match(r"^\[(\d+):v", s["pre"])
            if s["name"] == "xfade" and at and src and int(src.group(1)) < len(run.inputs):
                length = run.inputs[int(src.group(1))]["duration"]
                if length and float(at.group(1)) >= length:
                    run.add("xfade-offset", "output", "The crossfade starts after the first clip has ended",
                            "`offset` counts from the start of the first input, which is only %g s long." % length,
                            "Use the length of the first clip minus the fade: `offset=%g` for a fade of 1 s."
                            % max(0, length - 1))
    for o in run.outputs:
        kind = ext(o["url"])
        for s in o["streams"]:
            if s["type"] != "Video" or kind not in ("mp4", "mov", "m4v"):
                continue
            pix = s.get("pix_fmt") or ""
            if s["codec"] == "h264" and re.search(r"444|422|^gbr|^rgb|^bgr", pix):
                run.add("pixel-format", "output", "The video is %s, which most players cannot show" % pix,
                        "Browsers, phones, TVs and social networks play H.264 only in yuv420p. The input (PNG, screen "
                        "recording, RGB) has more colour detail, and FFmpeg kept it.", "Add `-pix_fmt yuv420p`.",
                        "Output stream: h264, %s" % pix, fx.yuv420p)
            elif s["codec"] == "h264" and re.search(r"10le|p010", pix):
                run.add("pixel-format", "output", "The video is 10-bit H.264, which most players cannot show",
                        "Hardware decoders and browsers play 8-bit H.264 only.",
                        "Add `-pix_fmt yuv420p`, or use H.265 for 10 bit.", "Output stream: h264, %s" % pix,
                        fx.yuv420p)
            if s["codec"] == "hevc" and s.get("tag") != "hvc1" and not hvc1_set(run):
                run.add("hevc-tag", "output", "QuickTime, iPhone and Safari will not play this H.265 file",
                        "FFmpeg marks H.265 in MP4 as `hev1`; Apple players accept `hvc1` only.",
                        "Add `-tag:v hvc1`. An existing file can be fixed without quality loss: "
                        "`ffmpeg -i in.mp4 -c copy -tag:v hvc1 out.mp4`.", None, fx.hvc1)
    lint_unused = [i for i in range(len(run.inputs)) if i not in run.used_inputs]
    if run.used_inputs and lint_unused and run.outputs:
        for i in lint_unused:
            kinds = " and ".join(sorted({s["type"].lower() for s in run.inputs[i]["streams"]})) or "unknown"
            fmt = ext(run.outputs[0]["url"])
            add = " and `-c:s mov_text`" if "subtitle" in kinds and fmt in ("mp4", "mov", "m4v") else ""
            run.add("unused-input-%d" % i, "output", "Input %d (%s) is not in the output" % (i, run.inputs[i]["url"]),
                    "Without `-map`, FFmpeg takes one video and one sound track, the \"best\" ones, and leaves out "
                    "subtitles that the file type does not take. Streams of this input: %s." % kinds,
                    "Choose the streams yourself: `-map 0 -map %d`%s. For new sound on a video: `-map 0:v -map %d:a`."
                    % (i, add, i))
    cut = run.cmd and any(o[0] in ("t", "to", "ss", "sseof", "frames:v", "vframes", "shortest", "fs", "frames", "r",
                                   "filter_complex", "af", "vf", "filter:v", "filter:a", "lavfi", "stream_loop")
                          for f in run.cmd.files for o in f["opts"])
    if run.cmd and not cut and len(run.inputs) == 1 and run.inputs[0]["duration"] and run.time and \
            not run.interrupted and run.time < 0.9 * run.inputs[0]["duration"] and \
            run.inputs[0]["duration"] - run.time > 1:
        run.add("short-output", "output", "The output is %s long, the input %s" % (
            clock(run.time), clock(run.inputs[0]["duration"])),
            "The input stopped before the length that its header gives.",
            "Check the end of the input; it is often an incomplete download.")
    if run.frames > 100 and run.dup + run.drop > 0.2 * run.frames:
        run.add("dup-drop", "output", "%d frames were repeated and %d dropped (of %d)" % (
            run.dup, run.drop, run.frames), "The frame rate of the output differs a lot from the input, which looks "
            "jerky.", "Set the wanted rate with the `fps=` filter, or keep the input's own with `-fps_mode vfr`.")


def hvc1_set(run):
    return bool(run.cmd and any(o[1] == "hvc1" for f in run.cmd.outputs for o in f["opts"]))


def check_command(run, before):
    """Look for mistakes in the command itself. With a log, these are what would fail next."""
    cmd, level = run.cmd, "next" if not before else "error"
    soft = "next" if not before else "output"

    def add(fid, lv, title, why, fix, fixer=None):
        if not run.has(fid):
            run.add(fid, lv, title, why, fix, None, fixer)

    def rule(fid, lv, fixer=None, title=None):
        r = next(x for x in RULES if x[0] == fid)
        add(fid, lv, title or r[3], r[4], r[5], fixer or r[6])

    if cmd.missing_value:
        rule("missing-value", level, None, "-%s has no value" % cmd.missing_value)
    elif not cmd.outputs and cmd.inputs:
        rule("no-output", level)
    if cmd.smart_quotes and not run.has("stray-quotes"):
        add("smart-quotes", level, "Curly quotes in the command",
            "The command was copied from a web page or document. The shell does not treat curly quotes as quotes.",
            "Type straight quotes.", lambda *a: "replaced curly quotes by straight ones")
    if cmd.tail and cmd.outputs and not cmd.missing_value:
        rule("trailing", soft)
    if any(o["url"] == i["url"] for o in cmd.outputs for i in cmd.inputs):
        rule("same-file", level)
    trial = Command(run.command_text)
    if fx.side_of_input(trial, run, None):
        add("option-side", level, "Encoder or output options stand in front of -i",
            "FFmpeg applies options to the next file in the command.",
            "Move them behind the inputs, in front of the output file.", fx.side_of_input)
    if fx.glob_input(Command(run.command_text), run, None) and not run.has("overwritten"):
        add("glob", level, "The picture pattern with * is not used the way FFmpeg needs",
            "Without quotes the shell replaces `*` by all file names: the first becomes the input and the others are "
            "overwritten as outputs.", "Quote the pattern and add `-pattern_type glob`.", fx.glob_input)
    for _, opt, graph in cmd.graphs():
        cut = fx.cut_text(graph)
        if cut is not None:
            add("drawtext-escape", soft, "A colon cuts the drawn text short: only \"%s\" is shown" % cut,
                "`:` separates the options of a filter, also inside single quotes. Older versions go on with the "
                "short text and exit code 0; newer ones stop.",
                "Escape it as `\\:`, or put the text in a file: `drawtext=textfile=text.txt`.", fx.drawtext_escape)
        for name in filter_names(graph):
            if name and name not in FILTERS and re.match(r"^\w+$", name) and not run.has("filter-name"):
                add("filter-name", level, "FFmpeg does not know the filter %s" % name,
                    "It is misspelled, or newer than this script.",
                    "Check with `ffmpeg -filters | grep NAME`.", fx.filter_name)
        for s in split_graph(graph):
            if s["name"] == "atempo" and re.match(r"^0?\.[0-4]\d*$", s["args"]):
                rule("tempo", level, None, "atempo does not accept %s" % s["args"])
        if opt in FILTER_OPTS_V and re.match(r"^\s*\[\d+:", graph) and not run.has("simple-inputs"):
            rule("simple-inputs", level)
    for test, fid in ((fx.windows_path, "subtitle-path"), (fx.empty_filter, "empty-filter")):
        if test(Command(run.command_text), run, None):
            rule(fid, level)
    if run.inputs and fx.sizes_differ(cmd, run):
        rule("size-mismatch", level)
    if fx.swap_av(Command(run.command_text), run, None):
        rule("av-filter", level)
    if fx.duration_value(Command(run.command_text), run, None):
        rule("bad-time", level, None, "A time is written in a way FFmpeg does not read")
    for f in cmd.inputs:
        if cmd.get(f, "loop") == "1" and ext(f["url"]) in IMAGE_EXT and not any(
                cmd.get(g, "t", "to", "shortest", "frames:v", "vframes") for g in cmd.files) and \
                not any("shortest=1" in g for _, _, g in cmd.graphs()):
            add("endless", soft, "The run never ends",
                "`-loop 1` repeats the picture for ever, and nothing sets an end.",
                "Add `-shortest` when there is a sound track, or `-t SECONDS`.",
                fx.add_shortest if len(cmd.inputs) > 1 else None)
    for o in cmd.outputs:
        v, a, kind = cmd.codec(o, "v"), cmd.codec(o, "a"), ext(o["url"])
        filtered_v = cmd.get(o, *FILTER_OPTS_V)
        if v == "copy" and filtered_v or a == "copy" and cmd.get(o, *FILTER_OPTS_A):
            rule("filter-copy", level)
        for c in (v, a):
            if c and c is not True and c != "copy" and c not in ENCODERS and c not in (
                    "h264", "hevc", "vp8", "vp9", "av1", "mp3", "opus", "vorbis", "webp", "theora", "speex"):
                rule("encoder-name", level, None, "FFmpeg does not know the encoder %s" % c)
            elif c == "libfdk_aac":
                rule("encoder-name", soft, None, "Most builds do not have libfdk_aac")
        x26 = v in ("libx264", "libx265") or v is None and kind in ("mp4", "mkv", "mov", "m4v")
        if kind == "webm" and v and v is not True and v != "copy" and not re.search(r"vp8|vpx|vp9|av1", v):
            rule("container-codec", level, None, "WebM cannot hold %s video" % v)
        if x26 and v and cmd.get(o, "preset") and cmd.get(o, "preset") not in fx.X264_PRESETS and v == "libx264":
            rule("preset", level, None, "The encoder has no preset \"%s\"" % cmd.get(o, "preset"))
        if x26:
            for _, _, graph in cmd.graphs(FILTER_OPTS_V + FILTER_OPTS_C):
                if any(s["name"] == "scale" and re.search(
                        r"(?:^|:|=)-1(?::|$)|(?:^|:|=)\d*[13579](?::|$)", ":".join(s["args"].split(":")[:2]))
                       for s in split_graph(graph)):
                    rule("odd-size", soft, None, "The scale filter can give an odd size")
        if kind in ("mp4", "mov", "m4v") and v in ("libx265", "hevc", "hevc_nvenc", "hevc_videotoolbox") and \
                cmd.get(o, "tag:v", "vtag") != "hvc1":
            add("hevc-tag", soft, "QuickTime, iPhone and Safari will not play this H.265 file",
                "FFmpeg marks H.265 in MP4 as `hev1`; Apple players accept `hvc1` only.", "Add `-tag:v hvc1`.",
                fx.hvc1)
        if kind in IMAGE_EXT and "%" not in o["url"] and not cmd.get(
                o, "frames:v", "vframes", "frames", "update") and cmd.inputs and \
                ext(cmd.inputs[0]["url"]) not in IMAGE_EXT and not run.has("glob", "overwritten"):
            rule("image-single", level)
        if v and v is not True and cmd.get(o, "crf") and re.search(r"_(nvenc|qsv|vaapi)$|^mpeg4$", v):
            rule("option-unused", soft, None, "-crf has no effect with %s" % v)
        if cmd.get(o, "t") and cmd.get(o, "to"):
            rule("both-times", soft)
        if any(ext(i["url"]) in IMAGE_EXT and i["url"].lower().endswith("png") for i in cmd.inputs) and \
                ("%" in cmd.inputs[0]["url"] or "*" in cmd.inputs[0]["url"] or cmd.get(cmd.inputs[0], "loop")) and \
                x26 and kind in ("mp4", "mov", "m4v") and not cmd.get(o, "pix_fmt") and not any(
                    "format=" in g for _, _, g in cmd.graphs()):
            add("pixel-format", soft, "A video made from PNG pictures will not play in most players",
                "PNG has full colour detail, and FFmpeg keeps it (yuv444p or RGB). Browsers and phones need yuv420p.",
                "Add `-pix_fmt yuv420p`.", fx.yuv420p)


def correct(run):
    """Apply the fixes of all findings to the command. Returns (command text, changes)."""
    if not run.cmd:
        return None, []
    cmd, changes = Command(run.command_text), []
    if cmd.missing_value:
        return None, []
    for f in run.findings:
        if f["fixer"]:
            change = f["fixer"](cmd, run, f["match"])
            if change and change not in changes:
                changes.append(change)
                f["corrected"] = True
    return (cmd.render(), changes) if changes else (None, [])


def split_runs(text):
    """Cut a log into ffmpeg runs, at each command line or version banner."""
    text = ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    stamped = sum(1 for x in lines if STAMP.match(x))
    if stamped > len(lines) / 2:
        lines = [STAMP.sub("", x) for x in lines]
    runs, current, command, seen_banner, i = [], [], None, False, 0
    while i < len(lines):
        line = lines[i]
        m = COMMAND.match(line)
        if m and not re.match(r"^\s*(?:\[|Error|Use |usage)", line) and re.search(r"\s-\w", line):
            if current and (command or seen_banner):
                runs.append((command, current))
                current = []
            command, seen_banner = m.group(1), False
            while re.search(r"[\\^`]$", command) and i + 1 < len(lines):
                i += 1
                command += "\n" + lines[i]
        else:
            if line.startswith("ffmpeg version"):
                if seen_banner:
                    runs.append((command, current))
                    current, command = [], None
                seen_banner = True
            current.append(line)
        i += 1
    runs.append((command, current))
    return [(c, ls) for c, ls in runs if c or any(x.strip() for x in ls)]


def recognised(run):
    marks = (r"^ffmpeg version|^\s*(?:Input|Output) #\d|^Stream mapping|^Conversion failed|^Error opening |"
             r"^frame=\s*\d|^size=.*time=")
    return bool(run.command_text or run.findings or any(re.search(marks, x) for x in run.lines))


def analyse(text, command=None, exit_code=None):
    runs = []
    parts = split_runs(text) if text is not None else [(command, [])]
    for found, lines in parts:
        run = Run(lines)
        run.command_text = command or found
        if exit_code is not None:
            run.exit = exit_code
        if run.command_text:
            try:
                run.cmd = Command(run.command_text)
            except ValueError as err:
                run.cmd_error = str(err)
        read_messages(run)
        if text is not None:
            check_result(run)
        if run.cmd:
            check_command(run, text is None)
            if text is not None and not run.failed:
                keep = ("endless", "option-unused", "hevc-tag", "pixel-format", "trailing", "both-times",
                        "drawtext-escape")
                run.findings = [f for f in run.findings if f["level"] != "next" or
                                f["id"] in keep and not (run.outputs and f["id"] in ("hevc-tag", "pixel-format",
                                                                                      "trailing"))
                                and not (f["id"] == "endless" and run.exit == 0)]
            if text is not None and not run.failed:
                for f in run.findings:
                    f["level"] = "output" if f["level"] == "next" else f["level"]
        order = {"error": 0, "output": 1, "next": 2}
        run.findings.sort(key=lambda f: order[f["level"]])
        run.corrected, run.changes = correct(run)
        if recognised(run):
            runs.append(run)
    return runs


def status(run, checked_only):
    if checked_only:
        return "command check, not run"
    code = " (exit %d)" % run.exit if run.exit is not None else ""
    if run.failed:
        return "failed, although the exit code is 0" if run.exit == 0 else "failed" + code
    if run.interrupted:
        return "stopped by a signal" + code
    if any(f["level"] == "output" for f in run.findings):
        return "finished, but the result is wrong" + code
    return "finished" + code if run.progress or run.exit == 0 else "no result in the log"


def describe(streams):
    out = []
    for s in streams:
        if s["type"] == "Video" and s.get("w"):
            out.append("%s %dx%d%s%s" % (s["codec"], s["w"], s["h"], " %s fps" % s["fps"] if s.get("fps") else "",
                                         " " + s["pix_fmt"] if s.get("pix_fmt") else ""))
        else:
            out.append("%s %s" % (s["codec"], s["type"].lower()))
    return ", ".join(out) or "no streams"


def report(runs, checked_only):
    problems = [f for r in runs for f in r.findings]
    out = ["# FFmpeg report", ""]
    if not problems:
        out.append("**Verdict:** nothing wrong found in %s." % (
            "the command" if checked_only else "%d run%s" % (len(runs), "" if len(runs) == 1 else "s")))
    else:
        first = next((r.findings[0] for r in runs if r.findings))
        more = len(problems) - 1
        out.append("**Verdict:** %s.%s" % (first["title"].rstrip("."), " %d more thing%s to look at." % (
            more, "" if more == 1 else "s") if more else ""))
    for n, run in enumerate(runs, 1):
        out += ["", "## %s%s%s" % ("Run %d: " % n if len(runs) > 1 else "Result: ", status(run, checked_only),
                                   ", FFmpeg %s" % run.version if run.version else "")]
        if run.inputs:
            out.append("")
            for i, x in enumerate(run.inputs):
                out.append("- Input %d: `%s`, %s%s" % (i, x["url"], describe(x["streams"]),
                                                       ", " + clock(x["duration"]) if x["duration"] else ""))
        if run.cmd_error:
            out += ["", "The command could not be read: %s." % run.cmd_error]
        heads = {"error": "Why it %s" % ("would fail" if checked_only else "failed"),
                 "output": "What %s wrong with the output" % ("would be" if checked_only else "is"),
                 "next": "What would go wrong next"}
        for level in ("error", "output", "next"):
            group = [f for f in run.findings if f["level"] == level]
            if not group:
                continue
            out += ["", "### " + heads[level]]
            for f in group:
                out += ["", "**%s**" % f["title"], ""]
                if f["evidence"]:
                    out.append("```\n%s\n```" % "\n".join(x[:300] for x in f["evidence"][:3]))
                    if f["count"] > len(f["evidence"][:3]):
                        out.append("(%d messages of this kind)" % f["count"])
                out += ["- Why: " + f["why"], "- Fix: " + f["fix"]]
        if run.corrected:
            left = [f["title"] for f in run.findings if not f.get("corrected") and f["level"] == "error"]
            out += ["", "### Corrected command", "", "```sh", run.corrected, "```", ""]
            out += ["- " + c[0].upper() + c[1:] for c in run.changes]
            if left:
                out.append("- Still to fix by hand: " + "; ".join(left))
        elif run.findings and not run.command_text:
            out += ["", "No command in the log. Pass it with `--command` to get a corrected one."]
        elif not run.findings and run.interrupted:
            out += ["", "The run was stopped from outside. The output holds what was written until then; an MP4 without "
                    "a clean end does not open."]
    return "\n".join(out) + "\n"


def as_json(runs, checked_only):
    return json.dumps([{
        "status": status(r, checked_only), "version": r.version, "exit": r.exit, "command": r.command_text,
        "inputs": r.inputs, "outputs": r.outputs,
        "findings": [{k: f[k] for k in ("id", "level", "title", "why", "fix", "evidence", "count")}
                     for f in r.findings],
        "corrected_command": r.corrected, "changes": r.changes} for r in runs], indent=2, ensure_ascii=False)


def read(path):
    if path == "-":
        data = sys.stdin.buffer.read()
    else:
        with open(path, "rb") as fh:
            data = fh.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):          # PowerShell redirection writes UTF-16
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain a failed ffmpeg run and correct the command.")
    ap.add_argument("log", nargs="?", help="saved ffmpeg output (.gz works), or - for stdin")
    ap.add_argument("--command", help="the ffmpeg command that was run, in quotes")
    ap.add_argument("--command-file", help="text file with the command (avoids quoting problems)")
    ap.add_argument("--exit-code", type=int, help="exit code of the run, when the log does not show it")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if not (args.log or args.command or args.command_file):
        ap.error("give a log file, --command or --command-file")
    try:
        command = read(args.command_file).strip() if args.command_file else args.command
        text = read(args.log) if args.log else None
    except (OSError, EOFError) as err:
        print("Cannot read the input: %s" % err, file=sys.stderr)
        return 2
    runs = analyse(text, command, args.exit_code)
    if text is None and runs and runs[0].cmd_error:
        print("Cannot read the command: %s." % runs[0].cmd_error, file=sys.stderr)
        return 2
    if not runs or (text is not None and not any(recognised(r) for r in runs)):
        print("This does not look like ffmpeg output. Save it with: ffmpeg ... 2>&1 | tee ffmpeg.log",
              file=sys.stderr)
        return 2
    print(as_json(runs, text is None) if args.json else report(runs, text is None), end="")
    return 1 if any(r.findings or r.failed for r in runs) else 0


if __name__ == "__main__":
    sys.exit(main())
