# AVGen — Screenshot-to-Video Pipeline

Convert screenshot packages, decks, and training assets into broadcast-ready MP4 videos.
No camera. No editing. Just drop a folder and start.

Powered by ElevenLabs TTS and ffmpeg. MIT licence.

## What it does

You prepare a package folder with:
- `brief.md` — what the video is about and who it's for
- `brand.md` — your client's colours, fonts, logo, and voice
- `assets/` — screenshots and diagrams in order

AVGen generates a narration script, voices it with ElevenLabs, maps
scenes to your assets, and renders 16:9 and 9:16 MP4s.
You review the edit plan before anything renders.

## Quick start

```bash
# 1. Clone
git clone https://github.com/your-username/avgen.git
cd avgen

# 2. Add your API keys
cp .env.example .env
# Edit .env — add ELEVENLABS_API_KEY and ANTHROPIC_API_KEY

# 3. Start
docker-compose up

# 4. Open
# Browser: http://localhost:8000
# Drop a package into /packages/ and hit Start
```

## Package format

```
packages/my-job/
├── brief.md      # required — job spec, audience, tone
├── brand.md      # required — colours, voice, logo
└── assets/       # required — screenshots as 01-name.png, 02-name.png
    ├── 01-intro.png
    ├── 02-dashboard.png
    └── logo.png
```

See `packages/example/` for a working demo. See `docs/` for full field reference.

## Pipeline

```
Ingest → Script → Voice → Edit Plan ⏸ (approve) → Brand → Render → Review
```

The edit plan step pauses for your review. Approve to render, or
request changes to loop back to script.

## Requirements

- Docker and Docker Compose
- ElevenLabs API key (free tier works for the example)
- Anthropic API key (Haiku tier — script generation only)

## Outputs

```
outputs/my-job/
├── script.md           # generated or supplied narration
├── narration.mp3       # ElevenLabs TTS output
├── edit_plan.json      # scene list with timestamps
├── qc_report.json      # post-render quality check
├── final-16x9.mp4      # 1920x1080 master
└── final-9x16.mp4      # 1080x1920 social cut
```

## Licence

MIT — see LICENSE.
