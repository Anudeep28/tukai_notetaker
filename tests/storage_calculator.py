#!/usr/bin/env python3
"""Storage / longevity calculator for the Pala Note SD card.

Every constant here is read off the actual firmware, not assumed:
  config.h        SAMPLE_RATE  16000
  record.cpp:67   blockAlign 2, channels 1, bits 16   -> mono 16-bit PCM
  audio_bsp.c:20  capture is stereo, record.cpp:127 downmixes to mono
  network.cpp     upload cap 25,000,000 bytes (25 MB)
  retry_policy.h  backoff 2m,4m,8m,16m, then 30m cap

Run:  python3 storage_calculator.py [--card-gb 32] [--notes-per-day 10] [--avg-min 1.5]
"""
import argparse

SAMPLE_RATE = 16000
BITS = 16
CHANNELS = 1
BYTES_PER_SEC = SAMPLE_RATE * (BITS // 8) * CHANNELS          # 32,000
WAV_HEADER = 44
UPLOAD_CAP_BYTES = 25_000_000
SEC_PER_MB = 1_000_000 / BYTES_PER_SEC


def human(nbytes):
    for unit in ("B", "KB", "MB", "GB"):
        if nbytes < 1024 or unit == "GB":
            return f"{nbytes:,.1f} {unit}"
        nbytes /= 1024
    return f"{nbytes:,.1f} GB"


def fsize(seconds):
    return int(seconds * BYTES_PER_SEC) + WAV_HEADER


def fmt_duration(seconds):
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds} sec"
    if seconds < 5400:
        return f"{seconds / 60:.1f} min"
    if seconds < 172800:
        return f"{seconds / 3600:.1f} hr"
    return f"{seconds / 86400:.1f} days"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--card-gb", type=float, default=32.0)
    ap.add_argument("--notes-per-day", type=float, default=10.0)
    ap.add_argument("--avg-min", type=float, default=1.5,
                    help="average recording length in minutes")
    a = ap.parse_args()

    print("=" * 64)
    print("  PALA NOTE — SD STORAGE & CAPACITY")
    print("=" * 64)

    print("\nRECORDING FORMAT (from firmware)")
    print(f"  {SAMPLE_RATE} Hz, {BITS}-bit, mono PCM (capture is stereo, downmixed)")
    print(f"  {BYTES_PER_SEC:,} bytes/sec  =  {BYTES_PER_SEC * 60 / 1e6:.2f} MB/min")

    print("\nHARD UPLOAD CAP (network.cpp: recording.size() > 25,000,000)")
    cap_sec = (UPLOAD_CAP_BYTES - WAV_HEADER) / BYTES_PER_SEC
    print(f"  {human(UPLOAD_CAP_BYTES)} per note  ->  max {fmt_duration(cap_sec)} of audio")
    print("  Longer than this is marked 'blocked: upload limit exceeded' and",
          "\n  never retried — it is NOT split automatically.")

    print("\nSIZE REFERENCE")
    for m in (0.5, 1, 2, 5, 10, 13):
        mb = fsize(m * 60) / 1e6
        flag = "  <-- hits the 25 MB cap" if fsize(m * 60) > UPLOAD_CAP_BYTES else ""
        print(f"  {m:>4} min: {mb:>7.2f} MB{flag}")

    print("\nCARD CAPACITY")
    # FAT32 on a 32 GB card: ~ capacity minus overhead; usable ~ 0.93
    usable = a.card_gb * 1e9 * 0.93
    note_bytes = fsize(a.avg_min * 60)
    n_notes = usable / note_bytes
    days = n_notes / a.notes_per_day
    years = days / 365

    print(f"  Card: {a.card_gb:.0f} GB  (usable ~{usable / 1e9:.1f} GB after FAT overhead)")
    print(f"  Avg note: {a.avg_min:.1f} min = {note_bytes / 1e6:.2f} MB")
    print(f"  Capacity: ~{n_notes:,.0f} recordings")
    print(f"  At {a.notes_per_day:.0f} notes/day -> ~{days:,.0f} days ({years:.1f} years)")

    print("\nWHAT ACTUALLY FILLS THE CARD")
    print("  Uploading does NOT free space: only temp/atomic-write files are removed.")
    print("  A note's .wav stays on the card as your local copy until you delete the")
    print("  note — deleteNote() clears wav/txt/meta/queue/brain.* together.")
    print("  Deletion is available from the Web Companion (/note/delete), and the")
    print("  device reports free space via SD_MMC.totalBytes/usedBytes.")

    print("\nVERDICT")
    if years >= 5:
        print(f"  {a.card_gb:.0f} GB is far more than you need at this usage ({years:.1f} yr).")
    elif years >= 2:
        print(f"  {a.card_gb:.0f} GB is comfortable — about {years:.1f} years at this rate.")
    elif years >= 1:
        print(f"  {a.card_gb:.0f} GB lasts roughly a year ({years:.1f} yr). Plan a cleanup.")
    else:
        print(f"  {a.card_gb:.0f} GB fills in under a year ({days:,.0f} days). "
              "Use a bigger card or clear old notes.")
    print("  Practical limit is far more likely to be the 25 MB per-note cap")
    print("  than the card size.")


if __name__ == "__main__":
    main()
