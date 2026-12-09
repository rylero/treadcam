"""Build a fake treadmill-screen video + a Garmin-like FIT with bad pace, for end-to-end testing."""
import datetime as dt, subprocess, sys, pathlib
import cv2, numpy as np
from fit_tool.fit_file_builder import FitFileBuilder
from fit_tool.profile.messages.file_id_message import FileIdMessage
from fit_tool.profile.messages.record_message import RecordMessage
from fit_tool.profile.messages.lap_message import LapMessage
from fit_tool.profile.messages.session_message import SessionMessage
from fit_tool.profile.messages.activity_message import ActivityMessage
from fit_tool.profile.profile_type import FileType, Manufacturer, Sport, SubSport

out = pathlib.Path(sys.argv[1]); out.mkdir(exist_ok=True)
MI = 1609.344
T0 = dt.datetime(2026, 12, 8, 12, 0, 0, tzinfo=dt.timezone.utc)
DUR = 600
def true_pace(s):  # sec/mile
    return 600 if s < 180 else 480 if s < 420 else 540
true_v = np.array([MI / true_pace(s) for s in range(DUR)])

# --- FIT: watch speed wrong by +8% with wobble
rng = np.random.default_rng(1)
watch_v = true_v * 1.08 * (1 + 0.04 * np.sin(np.arange(DUR) / 40)) + rng.normal(0, 0.05, DUR)
ms = lambda t: int(t.timestamp() * 1000)
b = FitFileBuilder(auto_define=True)
fid = FileIdMessage(); fid.type = FileType.ACTIVITY; fid.manufacturer = Manufacturer.GARMIN.value
fid.product = 1; fid.serial_number = 123; fid.time_created = ms(T0); b.add(fid)
d = 0.0
for s in range(DUR):
    r = RecordMessage(); r.timestamp = ms(T0 + dt.timedelta(seconds=s))
    r.heart_rate = 140; r.cadence = 85; r.distance = d; r.speed = float(watch_v[s]); r.enhanced_speed = float(watch_v[s])
    b.add(r); d += watch_v[s]
end = T0 + dt.timedelta(seconds=DUR - 1)
for M in (LapMessage, SessionMessage):
    m = M(); m.timestamp = ms(end); m.start_time = ms(T0); m.total_elapsed_time = DUR - 1; m.total_timer_time = DUR - 1
    m.total_distance = d; m.avg_speed = d / DUR
    if M is SessionMessage:
        m.sport = Sport.RUNNING; m.sub_sport = SubSport.TREADMILL
    b.add(m)
a = ActivityMessage(); a.timestamp = ms(end); a.num_sessions = 1; a.total_timer_time = DUR - 1; b.add(a)
b.build().to_file(str(out / "watch.fit"))
print("FIT: watch distance %.3f mi, true %.3f mi" % (d / MI, true_v.sum() / MI))

# --- video: starts 20s into the run, ends 10s before; metadata clock 3s late
VSTART, VEND, FPS = 20, DUR - 10, 2
W, H = 640, 360
vw = cv2.VideoWriter(str(out / "raw.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
for i in range((VEND - VSTART) * FPS):
    s = VSTART + i / FPS
    img = np.full((H, W, 3), (40, 30, 20), np.uint8)
    cv2.ellipse(img, (W // 2, 140), (220, 90), 0, 0, 360, (60, 120, 200), 18)   # the "track"
    cv2.circle(img, (int(W/2 + 220*np.cos(s/10)), int(140 + 90*np.sin(s/10))), 10, (255, 255, 255), -1)
    p = true_pace(int(s))
    stats = [("TIME", f"{int(s)//60:02d}:{int(s)%60:02d}"), ("DIST", f"{true_v[:int(s)].sum()/MI:.2f}"),
             ("PACE", f"{p//60}:{p%60:02d}"), ("BPM", "140")]
    for k, (lab, val) in enumerate(stats):
        x = 20 + k * 155
        cv2.putText(img, lab, (x, 290), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1, cv2.LINE_AA)
        cv2.putText(img, val, (x, 330), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2, cv2.LINE_AA)
    noise = rng.normal(0, 6, img.shape).astype(np.int16)  # camera grain
    vw.write(np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8))
vw.release()
meta_start = (T0 + dt.timedelta(seconds=VSTART + 3)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(out / "raw.mp4"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-metadata", f"creation_time={meta_start}", str(out / "screen.mp4")], check=True)
(out / "raw.mp4").unlink()
print("video:", out / "screen.mp4")
