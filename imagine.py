import base64
import io
import os
import aiohttp
import discord
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID")
CF_API_TOKEN = os.getenv("CF_API_TOKEN")

# Models
CF_IMAGE_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
CF_TEXT_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

CF_HOST = "api." + "cloudflare.com"
CF_BASE_URL = f"https://{CF_HOST}/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run"
CF_IMAGE_URL = f"{CF_BASE_URL}/{CF_IMAGE_MODEL}"
CF_TEXT_URL = f"{CF_BASE_URL}/{CF_TEXT_MODEL}"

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


class FreeFluxBot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()


bot = FreeFluxBot()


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

    print(
        f"[Cloudflare] Request -> prompt={prompt!r} | size={width}x{height} "
        f"| guidance={guidance} | seed={seed} | ref_img={ref_image_bytes is not None}"
    )

    async with session.post(CF_IMAGE_URL, data=form, headers=headers) as resp:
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


@bot.tree.command(name="imagine", description="Generate or edit an image with FLUX.2")
@app_commands.describe(
    prompt="Describe the image you want to create or how to edit the reference image",
    aspect_ratio="Output dimensions (default: 1:1 Square)",
    guidance="How strictly FLUX follows the prompt (e.g., 1.0 to 10.0)",
    seed="Optional integer seed for reproducible outputs",
    reference_image="Optional image to edit or use as visual reference",
    auto_rewrite="Automatically rewrite prompt only if Cloudflare blocks it (default: True)",
)
@app_commands.choices(
    aspect_ratio=[
        app_commands.Choice(name=label, value=label) for label in ASPECT_RATIOS
    ]
)
@app_commands.checks.cooldown(1, 20.0)
async def imagine(
    interaction: discord.Interaction,
    prompt: str,
    aspect_ratio: app_commands.Choice[str] | None = None,
    guidance: app_commands.Range[float, 1.0, 20.0] | None = None,
    seed: app_commands.Range[int, 0, 2147483647] | None = None,
    reference_image: discord.Attachment | None = None,
    auto_rewrite: bool = True,
):
    print(f"\n[Discord] {interaction.user} ran /imagine: {prompt!r}")

    # 1. Fast local check
    blocked = check_hard_blocked(prompt)
    if blocked:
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
            await interaction.response.send_message(
                "Please attach a valid image file (PNG, JPG, or WEBP).", ephemeral=True
            )
            return
        ref_bytes = await reference_image.read()
        ref_filename = reference_image.filename
        ref_content_type = reference_image.content_type

    ratio_label = aspect_ratio.value if aspect_ratio else "1:1 (Square)"
    width, height = ASPECT_RATIOS[ratio_label]

    await interaction.response.defer(thinking=True)

    try:
        async with aiohttp.ClientSession() as session:
            try:
                # 2. Send the user's exact, untouched prompt first
                image_bytes = await generate_cf_image(
                    session,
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
                # 3. Only rewrite if Cloudflare actually blocked it
                print("[Fallback] Original prompt flagged—running surgical rewrite...")
                fixed_prompt = await rewrite_flagged_prompt(session, prompt)
                image_bytes = await generate_cf_image(
                    session,
                    prompt=fixed_prompt,
                    width=width,
                    height=height,
                    guidance=guidance,
                    seed=seed,
                    ref_image_bytes=ref_bytes,
                    ref_filename=ref_filename,
                    ref_content_type=ref_content_type,
                )

        # Build clean caption showing active settings
        meta = [ratio_label.split()[0]]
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
    print(f"Logged in as {bot.user} — /imagine is ready!")


bot.run(DISCORD_TOKEN)
