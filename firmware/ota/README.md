# OTA firmware channel

This directory is mounted into the container at `/srv/firmware/ota` (read-only)
and served by the backend:

- `GET /api/firmware/latest` (device token) → the manifest below + a download URL
- `GET /api/firmware/download/<file>` (device token) → the `.bin`

The device checks `latest` after each wake, and if `version` differs from its own
`PALA_NOTE_VERSION` it downloads the image, verifies it and reboots into it.

## Publishing a build

1. Build: `pio run -e pala_note_2` (CI does this too; artifact is
   `.pio/build/pala_note_2/firmware.bin`).
2. Copy it here under a versioned name and write `latest.json`:

   ```bash
   cp .pio/build/pala_note_2/firmware.bin \
      /opt/notetaker/firmware/ota/pala_note-2.0.0-rc44.bin
   cat > /opt/notetaker/firmware/ota/latest.json <<'JSON'
   {"version": "2.0.0-rc44", "file": "pala_note-2.0.0-rc44.bin",
    "sha256": "<sha256sum of the .bin>", "notes": "what changed"}
   JSON
   ```

   `sha256` may be omitted — the server computes it from the file.

3. Rollback = point `latest.json` at the previous file (the device will
   downgrade to whatever version the manifest names).

Notes:
- The manifest `version` must match `PALA_NOTE_VERSION` baked into the build
  (`config.h` / `build_flags` in `platformio.ini`).
- Images live on the host, not in the Docker image — updating firmware does
  not need a container rebuild.
- `partitions_pala_8MB.csv` has two OTA app slots (app0/app1), so an update is
  written to the inactive slot; a failed boot falls back to the old slot.
