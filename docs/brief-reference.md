# brief.md — Field Reference

| Field | Required | Description |
|-------|----------|-------------|
| client | yes | Client or project name |
| job_id | yes | Unique identifier — becomes the output folder name |
| title | yes | Video title |
| audience | yes | Who will watch this video |
| message | yes | The single key message the video must land |
| tone | yes | e.g. authoritative, calm, enthusiastic |
| length_target | yes | e.g. `3-4 minutes` or `60-90 seconds` |
| output_formats | yes | `[16:9, 9:16]` or just `[16:9]` |
| asset_sequence | yes | `auto` (sorted by filename) or explicit list |
| subtitles | yes | `true` or `false` |
| chapters | yes | `true` or `false` |
| language | yes | BCP 47 language code e.g. `en`, `en-AU` |
| notes | no | Extra instructions for script generation |
