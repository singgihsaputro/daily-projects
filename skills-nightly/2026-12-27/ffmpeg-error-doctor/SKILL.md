---
name: ffmpeg-error-doctor
description: Explains why an ffmpeg command failed, or finished with a broken file, and gives back the corrected command. Reads the saved output or checks a command before it runs. Finds the cause behind "Conversion failed!", "Invalid argument", "moov atom not found", "width not divisible by 2", "No option name near", "Unknown encoder", "Filtering and streamcopy cannot be used together", "matches no streams", "Unsafe file name", concat, xfade and hstack size mismatches, NVENC/CUDA/VAAPI/QSV errors, subtitle and drawtext escaping, options on the wrong side of -i and options removed in new versions. Also finds runs that exit 0 with a wrong result, such as empty or shortened output, overwritten source pictures, missing subtitles, cut-off text, and video that browsers, iPhone or QuickTime cannot play. Use when ffmpeg, or a tool that calls it (moviepy, fluent-ffmpeg, yt-dlp, a render script), prints an error, or when a converted video is empty, too short, silent or will not play.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# FFmpeg Error Doctor

`scripts/ffmpeg_doctor.py` reads ffmpeg output, names the cause and prints a corrected command. Python 3.8+, standard
library only. It does not run ffmpeg, makes no network calls and changes no files.

## What to collect

| Item | How to get it |
|---|---|
| The output of the run | `ffmpeg ... 2>&1 \| tee ffmpeg.log`, or the text the user pasted. ffmpeg writes to stderr, so `> log` alone saves nothing |
| The command | often in the log already; otherwise ask for it, or read it from the script that builds it |

Keep the whole output: the `Input #0` and `Stream` lines give the sizes, frame rates and lengths that the correction
needs. With `-loglevel error` or `-v quiet` in the command, those lines are missing.

## Steps

1. Save the output and the command to files, so that the shell does not change their quotes. Then run:
   ```bash
   python3 scripts/ffmpeg_doctor.py ffmpeg.log --command-file cmd.txt
   ```
   Leave out `--command-file` when the log shows the command. Without a log, `--command-file cmd.txt` alone checks the
   command before it runs. `--exit-code N` passes an exit code the log does not show; `--json` prints JSON.
   Exit codes: `0` nothing wrong found, `1` problems found, `2` input not recognised.
2. Read the **Verdict** and the first cause. ffmpeg prints many follow-up messages ("Error opening output files:
   Invalid argument", "Conversion failed!"); the report leaves them out.
3. Look at **What is wrong with the output** even when the run ended with exit code 0. If it says that source pictures
   were overwritten, tell the user first and do not run anything else in that folder.
4. Take the **Corrected command** and read the list of changes with the user's goal in mind:
   - *Still to fix by hand* means that the command will fail again until you do that part.
   - A software encoder instead of NVENC, VAAPI or QSV works everywhere but is slower. Keep the hardware encoder if the
     user has the GPU, and fix the driver or container instead.
   - For WebM, re-encoding H.264 to VP9 takes long. Offer `.mp4` or `.mkv` with `-c copy` if the type is not fixed.
   - `concat`, `xfade` and stacking bring all clips to the size of the first one. Change the numbers for another size.
5. When the command is built in code, change the code. In an argument list (`subprocess.run([...])`), leave out the
   shell quotes around filters: they would become part of the filter.
6. Test on a short piece: add `-t 5` in front of the output and write to a new file name. Do not add `-y` unless the
   user agreed to overwrite the file. Then run the script on the new log.
7. Check the result:
   ```bash
   ffprobe -v error -show_entries format=duration:stream=codec_name,width,height,pix_fmt -of default=nw=1 out.mp4
   ```

`references/recipes.md` has tested commands for common jobs and the escaping rules for `drawtext` and `subtitles`. Read
it when the report gives a cause without a corrected command, or when the user needs a different approach.

## What to output

The cause in one sentence, with ffmpeg's own line as evidence. Then the corrected command in one block, and what you
changed and why. If a file was cut short, empty or overwritten, say that first. If the script reports a reason it does
not know, say so, and quote the first message instead of guessing.

## Limits

- Tested with real output of FFmpeg 4.2, 6.1, 7.0 and a build from December 2026. A few GPU and memory messages (NVENC
  sessions, driver version, full packet queue, NaN samples) are matched from their known wording only.
- It sees the log, not the video. Bad quality, wrong colours or sound out of sync leave no message.
- ffmpeg stops at the first error. The script also checks the rest of the command, but another cause can follow.
- It only corrects what has one clear answer. Misspelled file names, wrong labels and bitrates are explained, not changed.
- A misspelled filter or encoder is replaced by the closest known name. Check that it is the one that was meant.
- It does not repair damaged files.
