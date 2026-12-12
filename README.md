# Clip Compress

A very lightweight, no-nonsense video compressor.

[Download Clip Compress for Windows](https://github.com/Stooooooo/Clip-Compress/releases/latest/download/Clip-Compress.exe)

![Clip Compress comparing the original and compressed frames of Overwatch_sick_combo](screenshot.png)

Drop in a recording, choose a target size in **ez** or tune the codec, quality, resolution, and frame rate in **pro**, then export. Zoom into the comparison to see how much detail each setting keeps. Exports save beside the source by default.

Run the portable EXE directly. FFmpeg is bundled. Use **Settings → Check for updates** to download a newer release and restart into it. If you have version 1.38 or earlier and the update check fails after the GitHub username change, download the latest EXE from the link above once.

## Building from source

On Windows, install Python 3.13 with Tk, then run `python -m pip install -r requirements.txt`. Extract the `ffmpeg.exe` and `ffprobe.exe` files from the exact [Gyan FFmpeg essentials build](https://github.com/GyanD/codexffmpeg/releases/tag/2026-04-22-git-162ad61486) and pass their directory to `./build.ps1 -FFmpegBin <directory>`. The portable EXE is written to `dist/Clip-Compress.exe`.

The bundled FFmpeg tools are distributed under GPLv3. The [bundled build notice](FFmpeg%20license.txt) lists the build configuration and [corresponding FFmpeg source revision](https://github.com/FFmpeg/FFmpeg/tree/162ad61486).

Made by Stooo.
