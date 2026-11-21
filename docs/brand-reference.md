# brand.md — Field Reference

| Field | Required | Description |
|-------|----------|-------------|
| client | yes | Must match brief.md client |
| primary_color | yes | Hex colour for primary UI elements |
| secondary_color | yes | Hex colour for secondary elements |
| accent_color | yes | Hex colour for highlights and CTAs |
| background_color | yes | Hex colour for video background |
| font_title | yes | Title font name (must be available via Google Fonts or bundled) |
| font_body | yes | Body font name |
| font_caption | yes | Caption/code font name |
| logo | yes | Path relative to package root, or `none` |
| logo_position | no | `top-left`, `top-right`, `bottom-left`, `bottom-right` |
| logo_opacity | no | 0.0–1.0, default 0.85 |
| logo_size | no | e.g. `120px` |
| watermark | yes | `true` or `false` |
| intro | yes | Path to intro.mp4 relative to package root, or `none` |
| outro | yes | Path to outro.mp4 relative to package root, or `none` |
| outro_duration | no | Seconds, default 5 |
| outro_cta_color | no | Hex colour for outro call-to-action text |
| voice_id | yes | ElevenLabs voice ID |
| voice_stability | no | 0.0–1.0, default 0.5 |
| voice_similarity | no | 0.0–1.0, default 0.75 |
| voice_speed | no | 0.5–2.0, default 1.0 |
| speaking_style | no | e.g. `professional`, `casual` |
| color_grade | no | `corporate`, `warm`, `cool`, or `none` |
| transition_style | no | `fade`, `cut`, or `slide` |
| subtitle_style | no | `modern` or `classic` |
| subtitle_color | no | Hex colour |
| subtitle_background | no | CSS rgba string |
| subtitle_position | no | `bottom` or `top` |
| subtitle_font_size | no | Integer px, default 28 |
| bg_music | yes | Path to .mp3 relative to package root, or `none` |
