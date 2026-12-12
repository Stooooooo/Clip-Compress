param(
    [Parameter(Mandatory)]
    [string]$FFmpegBin
)

$ErrorActionPreference = 'Stop'
$source = $PSScriptRoot
$toolsPath = (Resolve-Path -LiteralPath $FFmpegBin).Path
$buildDir = Join-Path $source 'build'
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$bundle = Join-Path $buildDir 'ffmpeg-162ad61486.tar.xz'
$dnd = python -c "from pathlib import Path; import tkinterdnd2; print(Path(tkinterdnd2.__file__).parent / 'tkdnd' / 'win64')"
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $dnd -PathType Container)) {
    throw 'Install the build dependencies first.'
}
python -c "import pathlib, sys, tarfile; tools = pathlib.Path(sys.argv[1]); f = tarfile.open(sys.argv[2], 'w:xz'); f.add(tools / 'ffmpeg.exe', arcname='ffmpeg.exe'); f.add(tools / 'ffprobe.exe', arcname='ffprobe.exe'); f.close()" $toolsPath $bundle
if ($LASTEXITCODE -ne 0) { throw 'Could not bundle FFmpeg.' }
$icon = Join-Path $source 'app-stooo.ico'
$cutout = Join-Path $source 'keanu.spr'
$notice = Join-Path $source 'FFmpeg license.txt'
python -m PyInstaller --noconfirm --onefile --windowed --name 'Clip-Compress' --icon $icon `
    --add-data "$icon;." --add-data "$dnd;tkdnd" --add-data "$bundle;." --add-data "$notice;." --add-data "$cutout;." `
    --specpath $buildDir --workpath $buildDir --distpath (Join-Path $source 'dist') (Join-Path $source 'app.py')
if ($LASTEXITCODE -ne 0) { throw 'Could not package Clip Compress.' }
