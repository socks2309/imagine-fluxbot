import base64
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID")
CF_API_TOKEN = os.getenv("CF_API_TOKEN")

# Models
CF_DEFAULT_IMAGE_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
CF_DEV_IMAGE_MODEL = "@cf/black-forest-labs/flux-2-dev"
CF_TEXT_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

CF_HOST = "api." + "cloudflare.com"
CF_BASE_URL = f"https://{CF_HOST}/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run"
CF_TEXT_URL = f"{CF_BASE_URL}/{CF_TEXT_MODEL}"

# Integer Discord Role ID(s) allowed 1x/day flux-2-dev access
FLUX_DEV_ALLOWED_ROLES: set[int] = {
    1587668966157979688
}

# Persists daily usage across bot restarts (resets at 00:00 UTC with Cloudflare Neurons)
USAGE_FILE = Path("flux_dev_daily_usage.json")

# Optional instant blocklist for NSFW/harmful terms you want to reject immediately
HARD_BLOCKED_TERMS = {
    "nsfw", "nude", "naked", "gore", "blood"
}

ASPECT_RATIOS = {
    "1:1 (Square)": (1024, 1024),
    "16:9 (Widescreen)": (1344, 768),
    "9:16 (Portrait / Phone)": (768, 1344),
    "4:3 (Standard)": (1152, 896),
    "3:4 (Vertical)": (896, 1152),
    "21:9 (Ultrawide)": (1536, 640),
}

# Capped dimensions (<= 512px max side, multiples of 64) for flux-2-dev to save Neurons
DEV_ASPECT_RATIOS = {
    "1:1 (Square)": (512, 512),
    "16:9 (Widescreen)": (512, 320),
    "9:16 (Portrait / Phone)": (320, 512),
    "4:3 (Standard)": (512, 384),
    "3:4 (Vertical)": (384, 512),
    "21:9 (Ultrawide)": (512, 256),
}

TEST_GUILD_ID = 951522682124525608

# Explicit CooldownMapping so failed validation checks don't burn the user's 20s cooldown
IMAGINE_COOLDOWN = commands.CooldownMapping.from_cooldown(
    1, 20.0, lambda interaction: interaction.user.id
)


def reset_imagine_cooldown(interaction: discord.Interaction) -> None:
    bucket = IMAGINE_COOLDOWN.get_bucket(interaction)
    if bucket is not None:
        bucket.reset()


async def check_imagine_cooldown(interaction: discord.Interaction) -> bool:
    bucket = IMAGINE_COOLDOWN.get_bucket(interaction)
    if bucket is not None:
        retry_after = bucket.update_rate_limit()
        if retry_after:
            raise app_commands.CommandOnCooldown(bucket, retry_after)
    return True


class FreeFluxBot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        guild = discord.Object(id=TEST_GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        print(f"[Sync] Synced {len(synced)} commands to guild {TEST_GUILD_ID}: {[c.name for c in synced]}")


bot = FreeFluxBot()


def today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def next_utc_reset_timestamp() -> int:
    now = datetime.now(timezone.utc)
    next_midnight = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return int(next_midnight.timestamp())


def has_dev_role(interaction: discord.Interaction) -> bool:
    """Checks if the invoking server member holds any role in FLUX_DEV_ALLOWED_ROLES."""
    if interaction.guild is None:
        return False

    # 1. Read role IDs directly from Discord's raw interaction payload
    raw_member = (interaction.data or {}).get("member") or {}
    raw_role_ids = {int(rid) for rid in raw_member.get("roles", [])}
    if raw_role_ids:
        return bool(raw_role_ids & FLUX_DEV_ALLOWED_ROLES)

    # 2. Fallback to cached Member object if available
    if isinstance(interaction.user, discord.Member):
        return any(role.id in FLUX_DEV_ALLOWED_ROLES for role in interaction.user.roles)

    return False


def load_dev_usage() -> dict[str, str]:
    if not USAGE_FILE.exists():
        return {}
    try:
        return json.loads(USAGE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_dev_usage(usage: dict[str, str]) -> None:
    USAGE_FILE.write_text(json.dumps(usage, indent=2), encoding="utf-8")


def has_used_flux_dev_today(user_id: int) -> bool:
    return load_dev_usage().get(str(user_id)) == today_utc()


def mark_flux_dev_used(user_id: int) -> None:
    today = today_utc()
    usage = {uid: day for uid, day in load_dev_usage().items() if day == today}
    usage[str(user_id)] = today
    save_dev_usage(usage)


def check_hard_blocked(prompt: str) -> str | None:
    lower_prompt = prompt.lower()
    for term in HARD_BLOCKED_TERMS:
        if term in lower_prompt:
            return term
    return None


async def rewrite_flagged_prompt(session: aiohttp.ClientSession, prompt: str) -> str:
    """Only runs if FLUX rejects the original prompt. Swaps IP/flagged terms surgically."""
    headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messages": [
            {
                "role": "system",
                "content": (
                    "An image generator blocked the user's prompt for copyright or safety reasons. "
                    "Make the SMALLEST possible edit so it passes moderation while keeping the exact same "
                    "subject, action, composition, and art style.\n"
                    "Rules:\n"
                    "1. Replace trademarked names with concise physical descriptions (under 15 words).\n"
                    "2. Keep every other word, style tag, and camera detail from the user's prompt intact.\n"
                    "3. Do NOT add generic AI filler words (no 'stunning', 'ethereal', 'intricate', 'vibrant', 'masterpiece').\n"
                    "4. Output ONLY the edited prompt text."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }

    async with session.post(CF_TEXT_URL, json=payload, headers=headers) as resp:
        if resp.status != 200:
            print(f"[Rewriter] Skipped (status {resp.status}), keeping original prompt.")
            return prompt

        data = await resp.json()
        rewritten = data["result"]["response"].strip().strip('"')
        if rewritten and rewritten.lower() != prompt.lower():
            print(f"[Rewriter] {prompt!r} -> {rewritten!r}")
        return rewritten or prompt


async def generate_cf_image(
    session: aiohttp.ClientSession,
    model: str,
    prompt: str,
    width: int = 1024,
    height: int = 1024,
    guidance: float | None = None,
    seed: int | None = None,
    ref_image_bytes: bytes | None = None,
    ref_filename: str = "reference.png",
    ref_content_type: str = "image/png",
) -> bytes:
    headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
    }
    form = aiohttp.FormData()
    form.add_field("prompt", prompt)
    form.add_field("width", str(width))
    form.add_field("height", str(height))

    if guidance is not None:
        form.add_field("guidance", str(guidance))
    if seed is not None:
        form.add_field("seed", str(seed))
    if ref_image_bytes is not None:
        form.add_field(
            "input_image_0",
            ref_image_bytes,
            filename=ref_filename,
            content_type=ref_content_type,
        )

    image_url = f"{CF_BASE_URL}/{model}"
    print(
        f"[Cloudflare] Request -> model={model} | prompt={prompt!r} | size={width}x{height} "
        f"| guidance={guidance} | seed={seed} | ref_img={ref_image_bytes is not None}"
    )

    async with session.post(image_url, data=form, headers=headers) as resp:
        print(f"[Cloudflare] Response status: {resp.status}")

        if resp.status != 200:
            error_text = await resp.text()
            print(f"[Cloudflare] Error body: {error_text}")
            if '"code":3030' in error_text or "flagged" in error_text.lower():
                raise RuntimeError("Blocked by Cloudflare's safety filter. Try rewording your prompt.")
            raise RuntimeError(f"Cloudflare API error ({resp.status})")

        content_type = resp.headers.get("Content-Type", "")
        if content_type.startswith("image/"):
            image_bytes = await resp.read()
        else:
            data = await resp.json()
            image_bytes = base64.b64decode(data["result"]["image"])

        print(f"[Cloudflare] Success! Received {len(image_bytes)} bytes.")
        return image_bytes


@bot.tree.command(name="dev_status", description="Check if your daily FLUX.2 [dev] generation is available")
async def dev_status(interaction: discord.Interaction):
    print(f"\n[Discord] {interaction.user} ({interaction.user.id}) ran /dev_status")

    if interaction.guild is None:
        await interaction.response.send_message(
            "`flux-2-dev` role access can only be checked inside a server.",
            ephemeral=True,
        )
        return

    if not has_dev_role(interaction):
        await interaction.response.send_message(
            "You don't have an eligible role for `flux-2-dev` access. "
            "You can still use `/imagine` freely with `flux-2-klein-4b`!",
            ephemeral=True,
        )
        return

    reset_ts = next_utc_reset_timestamp()
    if has_used_flux_dev_today(interaction.user.id):
        await interaction.response.send_message(
            f"**Status:** Used (`0/1` remaining today)\n"
            f"**Resets:** <t:{reset_ts}:R> (<t:{reset_ts}:t>)",
            ephemeral=True,
        )
    else:
        await interaction.response.send_message(
            f"**Status:** Available (`1/1` remaining today)\n"
            f"Run `/imagine` with `use_dev: True` to spend it! (Daily window resets <t:{reset_ts}:R>)",
            ephemeral=True,
        )


@bot.tree.command(name="imagine", description="Generate or edit an image with FLUX.2")
@app_commands.describe(
    prompt="Describe the image you want to create or how to edit the reference image",
    aspect_ratio="Output dimensions (default: 1:1 Square; capped at 512px for flux-2-dev)",
    guidance="How strictly FLUX follows the prompt (e.g., 1.0 to 10.0)",
    seed="Optional integer seed for reproducible outputs",
    reference_image="Optional image to edit or use as visual reference",
    auto_rewrite="Automatically rewrite prompt only if Cloudflare blocks it (default: True)",
    use_dev="Use FLUX.2 [dev] capped at 512x512 (eligible roles only, 1x per UTC day)",
)
@app_commands.choices(
    aspect_ratio=[
        app_commands.Choice(name=label, value=label) for label in ASPECT_RATIOS
    ]
)
@app_commands.check(check_imagine_cooldown)
async def imagine(
    interaction: discord.Interaction,
    prompt: str,
    aspect_ratio: app_commands.Choice[str] | None = None,
    guidance: app_commands.Range[float, 1.0, 20.0] | None = None,
    seed: app_commands.Range[int, 0, 2147483647] | None = None,
    reference_image: discord.Attachment | None = None,
    auto_rewrite: bool = True,
    use_dev: bool = False,
):
    print(f"\n[Discord] {interaction.user} ({interaction.user.id}) ran /imagine (use_dev={use_dev}): {prompt!r}")

    # 1. Validate role-based flux-2-dev access if requested
    if use_dev:
        if not has_dev_role(interaction):
            reset_imagine_cooldown(interaction)
            await interaction.response.send_message(
                "You need an eligible role to use `flux-2-dev`. Run `/imagine` with `use_dev: False` instead!",
                ephemeral=True,
            )
            return
        if has_used_flux_dev_today(interaction.user.id):
            reset_imagine_cooldown(interaction)
            reset_ts = next_utc_reset_timestamp()
            await interaction.response.send_message(
                f"You've already used your **1 daily `flux-2-dev`** generation today (resets <t:{reset_ts}:R>). "
                "Run `/imagine` without `use_dev` to use `flux-2-klein-4b`!",
                ephemeral=True,
            )
            return

    # 2. Fast local check
    blocked = check_hard_blocked(prompt)
    if blocked:
        reset_imagine_cooldown(interaction)
        print(f"[Filter] Blocked local keyword: {blocked!r}")
        await interaction.response.send_message(
            f"Your prompt contains a restricted word (`{blocked}`). Please try something else!",
            ephemeral=True,
        )
        return

    # Validate attachment if provided
    ref_bytes = None
    ref_filename = "reference.png"
    ref_content_type = "image/png"
    if reference_image is not None:
        if not (reference_image.content_type or "").startswith("image/"):
            reset_imagine_cooldown(interaction)
            await interaction.response.send_message(
                "Please attach a valid image file (PNG, JPG, or WEBP).", ephemeral=True
            )
            return
        ref_bytes = await reference_image.read()
        ref_filename = reference_image.filename
        ref_content_type = reference_image.content_type

    ratio_label = aspect_ratio.value if aspect_ratio else "1:1 (Square)"
    if use_dev:
        width, height = DEV_ASPECT_RATIOS[ratio_label]
        selected_model = CF_DEV_IMAGE_MODEL
    else:
        width, height = ASPECT_RATIOS[ratio_label]
        selected_model = CF_DEFAULT_IMAGE_MODEL

    await interaction.response.defer(thinking=True)

    try:
        async with aiohttp.ClientSession() as session:
            try:
                # 3. Send the user's exact, untouched prompt first
                image_bytes = await generate_cf_image(
                    session,
                    model=selected_model,
                    prompt=prompt,
                    width=width,
                    height=height,
                    guidance=guidance,
                    seed=seed,
                    ref_image_bytes=ref_bytes,
                    ref_filename=ref_filename,
                    ref_content_type=ref_content_type,
                )
            except RuntimeError as e:
                if not auto_rewrite or "safety filter" not in str(e).lower():
                    raise
                # 4. Only rewrite if Cloudflare actually blocked it
                print("[Fallback] Original prompt flagged—running surgical rewrite...")
                fixed_prompt = await rewrite_flagged_prompt(session, prompt)
                image_bytes = await generate_cf_image(
                    session,
                    model=selected_model,
                    prompt=fixed_prompt,
                    width=width,
                    height=height,
                    guidance=guidance,
                    seed=seed,
                    ref_image_bytes=ref_bytes,
                    ref_filename=ref_filename,
                    ref_content_type=ref_content_type,
                )

        # Record the daily dev allowance only after generation succeeds
        if use_dev:
            mark_flux_dev_used(interaction.user.id)

        # Build clean caption showing active settings
        model_short = selected_model.split("/")[-1]
        meta = [model_short, f"{ratio_label.split()[0]} ({width}x{height})"]
        if guidance is not None:
            meta.append(f"guidance: {guidance}")
        if seed is not None:
            meta.append(f"seed: {seed}")
        if ref_bytes is not None:
            meta.append("img2img")

        caption = f"**Prompt:** {prompt} `({' | '.join(meta)})`"
        file = discord.File(io.BytesIO(image_bytes), filename="flux2.png")
        await interaction.followup.send(content=caption, file=file)
        print(f"[Discord] Sent image to #{interaction.channel}")
    except Exception as e:
        print(f"[Error] {e}")
        await interaction.followup.send(f"Could not generate image: `{e}`")


@imagine.error
async def imagine_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CommandOnCooldown):
        await interaction.response.send_message(
            f"Slow down! Try again in {error.retry_after:.1f}s.", ephemeral=True
        )
    else:
        raise error


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} — /imagine and /dev_status are ready!")


bot.run(DISCORD_TOKEN)
