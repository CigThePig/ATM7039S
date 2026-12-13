# OpenOyster Home

Choose **Applications → OpenOyster Home** in L0-MEDIA. Try **Pearl Dive** (collect all three pearls within the air budget) and **Summit** (light every tile by toggling crosses). Y resets the current puzzle. B leaves a puzzle, then the detail page. B at Home asks before returning to Applications. Hold L1 + R1 together for two seconds to stop a graphical program.

| Handheld | Windows x64 preview | Function |
|---|---|---|
| D-pad | Arrow keys | Move or adjust. Hold to repeat |
| A / B | Enter / Esc | Open or confirm / go back |
| L1 / R1 | Q / E | Change tabs from a top-level page |
| X / Y | X / Y | Favourite / restart board |
| Start / Select | Space / Tab | Launch directly / library filters |
| Menu | M or controller stick click | Quick settings |
| Volume | + or - | Explain fixed MEDIA test gain |
| | F2 | Toggle 1x / 2x window |

The Windows preview runs the same C menus, renderer and games using GDI and optional XInput controller 1. Hardware values are simulated. The brightness control changes a simulated value. Tools require the handheld. The preview does not mount media or read personal files.

### Handheld behaviour

- The game library checks for the existing LTris and LBreakout2 binaries on devfs. SDL still needs working display and audio. Use the package guide for the optional card folder. Home does not change mixer settings. Brightness uses the existing PWM backlight limits, with a minimum of 64. Settings and favourites are temporary.
- First 44 nonempty GB, GBC, GBA, NES, SFC and SMC files in the top level of roms or openoyster/roms on read-only TF1 partitions 1–8, up to 256 entries examined per directory. Names only, with non-ASCII bytes replaced. No emulator or external art loader. Existing card applications remain in Applications.
- Only the trusted built-in descriptor uses the Home hand-off. Exit statuses 40–50 request specific existing workloads. The launcher finishes cleanup, runs that workload, then starts Home with the originating selection. Session state lives in /run. The conventional launcher, hardware suite and media checks still work independently.
- Home sleeps on evdev when idle. A 160 ms slide caches endpoints and copies the moving rows to fb0. No synchronization to scan-out is implied. Snapshot includes optional /run/oyster/home.json. Totals cover this Home session across supervised returns. Times are microseconds of drawing and copying, over_16667us counts expensive frames, max_dispatch_to_copy_us starts after event delivery. process_peak_kib is peak RSS for the reporting process. Neither metric measures panel latency.

### Reproduction for developers

From this folder, with Python 3 and a C compiler, keep generated files outside the userspace identity tree.

```sh
python3 embed.py > /tmp/atlas.h
cc -O2 -I/tmp model.c paint.c capture.c -o /tmp/home
/tmp/home --bench
/tmp/home | ffmpeg -f rawvideo -pixel_format bgra -video_size 640x480 -i - -frames:v 1 /tmp/home.png
/tmp/home 'rrllaa dddd bb]ddm m' --movie | ffmpeg -f rawvideo -pixel_format bgra -video_size 640x480 -framerate 60 -i - -pix_fmt yuv420p /tmp/home.mp4
zig cc -target x86_64-windows-gnu -O2 -s -Wl,--subsystem,windows -I/tmp windows.c model.c paint.c -luser32 -lgdi32 -o /tmp/OpenOyster.exe
```

The capture script maps udlr, abxy, brackets, s, f, m and v to the controls above. Spaces pause. The recording uses a synthetic 60 Hz clock. Run python -m unittest tests.test_oyster_home at the repository root. The MEDIA guest trial also drives packaged Home from the real launcher.

Artwork is original. Poppins glyphs are included under the [SIL Open Font License](OFL.txt). To revise artwork, run artwork.py with the font directory, then update the decompressed SHA-256 in embed.py after inspecting the result. The checked-in atlas requires no runtime decoder.
