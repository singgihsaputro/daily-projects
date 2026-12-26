# FFmpeg recipes and escaping rules

## Contents

1. Order of the options
2. MP4 that plays everywhere
3. Sizes: even numbers, fit, fill
4. Joining clips
5. Text and subtitles
6. Pictures
7. Codec and file type
8. GPU encoding
9. Making scripts notice failures

## 1. Order of the options

```
ffmpeg [global] [input options] -i INPUT [input options] -i INPUT2 [output options] OUTPUT
```

An option counts for the next file only. `-ss` in front of `-i` jumps to the place quickly; behind it, ffmpeg decodes
everything up to there. With `-c copy`, a cut can only start at a keyframe, so the start may be a few seconds early.
For an exact cut, re-encode.

## 2. MP4 that plays everywhere

```bash
ffmpeg -i in.mov -c:v libx264 -crf 20 -preset medium -pix_fmt yuv420p -c:a aac -b:a 160k -movflags +faststart out.mp4
```

- `-pix_fmt yuv420p`: browsers, phones and TVs play only this format of H.264. PNG pictures and screen recordings give
  yuv444p without it.
- `-movflags +faststart`: puts the index at the front, so that a web page can start before the download ends.
- H.265 for Apple devices needs `-tag:v hvc1`. Existing file: `ffmpeg -i in.mp4 -c copy -tag:v hvc1 out.mp4`.

## 3. Sizes: even numbers, fit, fill

| Goal | Filter |
|---|---|
| Width 1280, height to match | `scale=1280:-2` |
| Keep the size, make it even | `scale=trunc(iw/2)*2:trunc(ih/2)*2` |
| Fit into 1080x1920 with bars | `scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1` |
| Fill 1080x1920 and cut the edges | `scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1` |

## 4. Joining clips

**Same codec, size, frame rate and sound format** (clips from one camera or one encode), without quality loss:

```bash
printf "file 'a.mp4'\nfile 'b.mp4'\n" > list.txt
ffmpeg -f concat -safe 0 -i list.txt -c copy out.mp4
```

Paths in the list are relative to the list file. An apostrophe in a name is written `'\''`. A missing file ends the
video at that point, often with exit code 0, so check the length afterwards.

**Different clips**: bring them to one format inside the graph.

```bash
ffmpeg -i a.mp4 -i b.mp4 -filter_complex "
[0:v]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v0];
[1:v]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v1];
[v0][0:a][v1][1:a]concat=n=2:v=1:a=1[v][a]" -map "[v]" -map "[a]" -pix_fmt yuv420p out.mp4
```

A clip without sound: add `-f lavfi -t SECONDS -i anullsrc=r=48000:cl=stereo` and use that input's `:a`.

**Crossfade**: `xfade=duration=1:offset=N`, where N is the length of the first clip minus the duration of the fade. Both
inputs need the same size, frame rate and time base (`fps=30,settb=AVTB`). For the sound, use `acrossfade=d=1`.

## 5. Text and subtitles

A filter string is read three times: by the shell, by the graph parser (`,` `;` `[` `]` and quotes) and by the filter
(`:`). Single quotes protect from the graph parser only, so a colon needs a backslash even inside quotes.

| Text or path | In bash |
|---|---|
| `Jam 10:30` | `-vf "drawtext=text='Jam 10\:30':fontsize=40"` |
| `50% off` | `-vf "drawtext=text='50% off':expansion=none"` |
| anything with quotes, or text from a user | `-vf "drawtext=textfile=text.txt:expansion=none"` |
| `C:\Video\a.srt` | `-vf "subtitles='C\:/Video/a.srt'"` |

The safest way for subtitles is to copy the file to a simple name such as `subs.srt` and run ffmpeg in that folder.

- Burned in: `-vf subtitles=subs.srt` (needs re-encoding and a build with libass).
- As a track that can be switched off, in MP4: `-i subs.srt -map 0 -map 1 -c copy -c:s mov_text`. In MKV: `-c:s srt`.
- Not UTF-8: `iconv -f CP1252 -t UTF-8 old.srt > subs.srt`.

`drawtext` with a missing `fontfile` can use another font without an error.

## 6. Pictures

```bash
ffmpeg -framerate 30 -i img_%04d.png -c:v libx264 -pix_fmt yuv420p out.mp4                     # img_0001.png ...
ffmpeg -framerate 30 -pattern_type glob -i "*.png" -c:v libx264 -pix_fmt yuv420p out.mp4       # not on Windows
ffmpeg -ss 5 -i in.mp4 -frames:v 1 -update 1 thumb.jpg                                         # one picture
ffmpeg -loop 1 -framerate 25 -i cover.png -i song.mp3 -c:v libx264 -tune stillimage -pix_fmt yuv420p -shortest out.mp4
```

Never write `-i *.png` without quotes: the shell turns it into a list, and every picture after the first is
overwritten. The first number of a sequence must be 0 to 4, or given with `-start_number N` in front of `-i`.

## 7. Codec and file type

| Type | Video | Sound | Subtitles |
|---|---|---|---|
| .mp4, .m4v | H.264, H.265, AV1, VP9 | AAC, MP3, AC-3, Opus | mov_text |
| .mov | H.264, H.265, ProRes | AAC, PCM | mov_text |
| .webm | VP8, VP9, AV1 | Opus, Vorbis | WebVTT |
| .mkv | almost everything | almost everything | SRT, ASS, PGS |
| .m4a / .mp3 / .wav | - | AAC, ALAC / MP3 / PCM | - |

Picture-based subtitles (PGS, DVD) cannot become `mov_text`. Burn them in, or use `.mkv`.

## 8. GPU encoding

| Encoder | Quality option | Needs |
|---|---|---|
| `h264_nvenc`, `hevc_nvenc` | `-cq 23 -preset p5` | NVIDIA driver; Docker: `--gpus all` with `NVIDIA_DRIVER_CAPABILITIES=video,compute,utility` |
| `h264_vaapi` | `-qp 23` | `-vaapi_device /dev/dri/renderD128 -vf format=nv12,hwupload`; Docker: `--device /dev/dri` |
| `h264_qsv` | `-global_quality 23` | Intel GPU and its media driver |
| `h264_videotoolbox` | `-q:v 60` (Apple silicon) or `-b:v 6M` | macOS |

`-crf` belongs to libx264, libx265, libvpx and libsvtav1. Other encoders ignore it, with a line in the log.

## 9. Making scripts notice failures

- Check the exit code and that the output exists, has a size above zero and the expected length (`ffprobe`).
- Give `-nostdin` in scripts and loops. Otherwise ffmpeg reads the script's input, and `while read` loops skip lines.
- Choose `-y` or `-n` on purpose. Some 6.x and 7.x versions end with exit code 0 when the output already exists.
- `-xerror -err_detect explode` stops at the first damaged frame instead of hiding it.
