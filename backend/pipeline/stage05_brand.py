from __future__ import annotations
import json
import re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from ..models import Job, JobStatus


def _parse_brand(brand_path: Path) -> dict:
    result = {}
    for line in brand_path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([\w_]+):\s*(.+)$", line.strip())
        if m:
            val = m.group(2).split("#")[0].strip().strip('"\'')
            result[m.group(1)] = val
    return result


NAMED_COLORS = {
    "white": "#ffffff", "off-white": "#f5f5f0", "black": "#000000",
    "navy": "#001f3f", "blue": "#0074d9", "gray": "#aaaaaa",
    "grey": "#aaaaaa", "red": "#ff4136", "green": "#2ecc40",
}

def _hex_to_rgb(hex_color: str, fallback: str = "#09090b") -> tuple:
    color = hex_color.strip().lower()
    if color in NAMED_COLORS:
        color = NAMED_COLORS[color]
    h = color.lstrip("#")
    if len(h) == 3:
        h = h[0]*2 + h[1]*2 + h[2]*2
    if len(h) != 6:
        h = fallback.lstrip("#")
    try:
        return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))
    except ValueError:
        return tuple(int(fallback.lstrip("#")[i:i+2], 16) for i in (0, 2, 4))


def _make_title_card(brand: dict, title: str, out_path: Path, size: tuple):
    w, h = size
    bg = _hex_to_rgb(brand.get("background_color", "#09090b"))
    primary = _hex_to_rgb(brand.get("primary_color", "#3b82f6"))
    accent = _hex_to_rgb(brand.get("accent_color", "#f59e0b"))

    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)

    # accent bar
    draw.rectangle([(0, h // 2 - 4), (w, h // 2 + 4)], fill=accent)

    # title text (use default font — custom fonts require bundling)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", size=w // 20)
    except Exception:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), title, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((w - tw) // 2, (h - th) // 2 - 40), title, font=font, fill=primary)

    img.save(str(out_path))


def _apply_logo_overlay(frame_path: Path, logo_path: Path, position: str, opacity: float, size_px: int):
    frame = Image.open(frame_path).convert("RGBA")
    logo = Image.open(logo_path).convert("RGBA")

    logo.thumbnail((size_px, size_px), Image.LANCZOS)
    lw, lh = logo.size
    fw, fh = frame.size
    margin = 20

    positions = {
        "top-left":     (margin, margin),
        "top-right":    (fw - lw - margin, margin),
        "bottom-left":  (margin, fh - lh - margin),
        "bottom-right": (fw - lw - margin, fh - lh - margin),
    }
    pos = positions.get(position, positions["top-right"])

    r, g, b, a = logo.split()
    a = a.point(lambda x: int(x * opacity))
    logo.putalpha(a)

    frame.paste(logo, pos, logo)
    frame.convert("RGB").save(str(frame_path))


async def run(job: Job, ws_broadcast) -> Job:
    out = Path(job.output_path)
    brand = _parse_brand(Path(job.brand_spec))
    pkg = Path(job.package_path)

    plan_path = out / "edit_plan.json"
    if not plan_path.exists():
        job.status = JobStatus.failed
        job.error_log = "edit_plan.json not found."
        job.save()
        return job

    edit_plan = json.loads(plan_path.read_text())
    scenes = edit_plan.get("scenes", [])

    frames_dir = out / "frames"
    frames_dir.mkdir(exist_ok=True)

    # resolve intro / outro — treat "false"/"none"/"no" as absent
    _falsy = {"none", "false", "no", ""}
    intro_val = brand.get("intro", "none").strip().lower()
    outro_val = brand.get("outro", "none").strip().lower()

    has_intro = intro_val not in _falsy and (pkg / brand.get("intro", "")).exists()
    has_outro = outro_val not in _falsy and (pkg / brand.get("outro", "")).exists()

    # logo — treat "none"/"false"/"no" as absent
    logo_val = brand.get("logo", "none").strip().lower()
    logo_path = pkg / brand.get("logo", "") if logo_val not in _falsy else None
    has_logo = logo_path is not None and logo_path.exists()
    # normalise underscore variants e.g. bottom_left → bottom-left
    logo_position = brand.get("logo_position", "top-right").replace("_", "-")
    logo_opacity = float(brand.get("logo_opacity", 0.85))
    try:
        logo_size = int(brand.get("logo_size", "120px").replace("px", ""))
    except ValueError:
        logo_size = 120

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 4, "label": "Brand",
        "message": f"Preparing {len(scenes)} branded frames…",
        "ts": job.updated_at.isoformat(),
    })

    for scene in scenes:
        asset_name = scene.get("asset", "")
        asset_path = pkg / "assets" / asset_name
        frame_out = frames_dir / f"scene_{scene['scene']:03d}.png"

        if asset_path.exists():
            img = Image.open(asset_path).convert("RGB")
            img.save(str(frame_out))
        else:
            # generate a title card as fallback
            title = scene.get("narration_segment", "")[:60]
            _make_title_card(brand, title, frame_out, (1920, 1080))

        if has_logo:
            try:
                _apply_logo_overlay(frame_out, logo_path, logo_position, logo_opacity, logo_size)
            except Exception:
                pass

    # generate title card if no intro supplied
    if not has_intro:
        title_card = frames_dir / "title_card.png"
        _make_title_card(brand, job.title, title_card, (1920, 1080))

    # generate end card if no outro supplied
    if not has_outro:
        outro_card = frames_dir / "outro_card.png"
        _make_title_card(brand, "Thank you", outro_card, (1920, 1080))

    # normalise color_grade — only accept known values
    _valid_grades = {"corporate", "warm", "cool", "none"}
    raw_grade = brand.get("color_grade", "none").lower().replace("_", "-")
    color_grade = raw_grade if raw_grade in _valid_grades else "none"

    # normalise subtitle_position
    raw_pos = brand.get("subtitle_position", "bottom").lower()
    subtitle_position = "bottom" if "bottom" in raw_pos else "top"

    try:
        outro_duration = int(brand.get("outro_duration", 5))
    except ValueError:
        outro_duration = 5

    captions_raw = brand.get("captions", "none").lower().strip()

    # write brand manifest for renderer
    manifest = {
        "has_intro": has_intro,
        "intro_path": str(pkg / brand.get("intro", "")) if has_intro else None,
        "has_outro": has_outro,
        "outro_path": str(pkg / brand.get("outro", "")) if has_outro else None,
        "outro_duration": outro_duration,
        "transition_style": brand.get("transition_style", "fade"),
        "color_grade": color_grade,
        "bg_music": str(pkg / brand.get("bg_music", "")) if brand.get("bg_music", "none").lower() not in _falsy else None,
        "subtitle_color": brand.get("subtitle_color", "#ffffff"),
        "subtitle_font_size": int(brand.get("subtitle_font_size", 28)),
        "subtitle_position": subtitle_position,
        "captions": captions_raw if captions_raw in ("none", "burn") else "none",
    }
    (out / "brand_manifest.json").write_text(json.dumps(manifest, indent=2))

    job.current_step = 4
    job.save()

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 4, "label": "Brand",
        "message": "Brand assets prepared.",
        "ts": job.updated_at.isoformat(),
    })

    return job
