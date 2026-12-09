# treadcam

Fix Garmin treadmill runs using a video of the treadmill screen. It reads the pace number from every second of video, lines it up with your watch file, rewrites speed and distance in the FIT file, then re-uploads to Strava. Heart rate, cadence and laps stay as they were.

## Setup (one time)

```powershell
python -m venv .venv          # Python 3.11+
.venv\Scripts\pip install -r requirements.txt
```
You also need `ffmpeg`/`ffprobe` on your PATH.

**Strava upload (optional):**
1. Create an API app at https://www.strava.com/settings/api. Set "Authorization Callback Domain" to `localhost`.
2. Run `.venv\Scripts\python -m treadcam strava-auth --client-id <ID> --client-secret <SECRET>`. A browser opens; approve it.

## Each run

1. **Record.** Mount the iPhone so the stats row is in frame. Start the video *before* you press start on the watch and stop it after. 720p or 1080p at 30 fps is enough. Avoid glare across the pace number.
2. **Get the files.**
   - Video: AirDrop it to the PC. Keep the original `.MOV`, because its metadata holds the start time.
   - Watch: Garmin Connect web → the activity → ⚙ → *Export Original* (a `.zip`).
3. **Fix it.**
   ```powershell
   .venv\Scripts\python -m treadcam run IMG_1234.MOV 1234567890.zip
   ```
   The output is `1234567890_treadcam.fit`. Check `roi_chosen.jpg` the first time: the green box should sit on the pace number.
4. **Replace it on Strava.**
   ```powershell
   .venv\Scripts\python -m treadcam upload 1234567890_treadcam.fit
   ```
   This finds the auto-synced copy and prints its link. Delete that copy on Strava, then press Enter and it uploads the corrected one. Strava's API can't delete or overwrite activities, and it rejects duplicates.

## Options

| flag | use |
|---|---|
| `--unit min_mi\|min_km\|mph\|kmh` | what the screen shows (default `min_mi`) |
| `--roi x,y,w,h` | set the pace box by hand if auto-detect picks the wrong number (see `roi_debug.jpg`) |
| `--offset N` | shift the video clock by N seconds (auto-alignment usually handles this) |
| `--start 2026-12-08T07:01:00` | video start time, local, if the file lost its metadata |
| `--step 2` | sample every 2 s (faster) |
| `--no-align` | trust the clocks; skip correlating against the watch's speed |

## How it works

- `extract`: ffmpeg crops the pace box at 1 fps. OCR (RapidOCR) only runs when the pixels change, so a 1-hour run takes a couple of minutes. A rolling median removes misreads. `--:--` counts as stopped.
- `fuse`: it finds the clock offset (±90 s) by correlating the treadmill speed against the watch speed. Each FIT record's speed is replaced with the treadmill value, and distance comes from integrating that speed. Lap and session totals are recalculated. Any parts the video missed fall back to watch speed, scaled by the median watch/treadmill ratio.
- Test: `python tests/make_synthetic.py tests/out` builds a fake screen video plus a FIT that is 8% off. Then run `treadcam run` on them.

## Phone app (no video needed)

`docs/` is a web app served on GitHub Pages. Open it in Safari on the iPhone at the treadmill:

1. **Start camera**, then drag a box around the pace number. **Test read** shows what it sees.
2. **Start run**. It reads the pace every second. You can play a YouTube video or playlist in the top panel while it runs.
3. **Finish run**, then **Share CSV**, and AirDrop the file to your PC.
4. Run `python -m treadcam fix activity.zip --csv treadcam-....csv`, then `python -m treadcam upload ...`.

Safari has to stay on screen. If you switch apps, iOS pauses the camera; the app picks back up when you return, and the gap is filled from the watch. Spotify keeps playing in the background.
