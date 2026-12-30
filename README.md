# Imagine FLUXBot

A Python Discord slash-command bot powered by **Cloudflare Workers AI** (`FLUX.2`) featuring dual-model routing, role-gated daily `FLUX.2 [dev]` access, image-to-image editing, and automatic prompt rewriting when moderation filters trigger.

## Features

- **Dual FLUX.2 Models:**
  - **Default (`/imagine`):** Uses `@cf/black-forest-labs/flux-2-klein-4b` for fast, low-Neuron generations up to `1536×640`.
  - **Dev Mode (`use_dev: True`):** Uses `@cf/black-forest-labs/flux-2-dev` capped at `512px` max side (`512×512`, `512×320`, etc.) to minimize Cloudflare Neuron consumption.
- **Role-Based Daily Allowance:** Restricts `use_dev` to specific Discord role IDs with a `1x per UTC day` per-user limit persisted across restarts in `flux_dev_daily_usage.json`.
- **Image-to-Image (img2img):** Attach a reference image (`PNG`, `JPG`, or `WEBP`) directly to `/imagine` to edit or restyle it.
- **Surgical Safety Rewrite:** If Cloudflare's moderation filter flags a prompt, `@cf/meta/llama-3.3-70b-instruct-fp8-fast` minimally rewrites trademarked or blocked terms and retries automatically (`auto_rewrite: True`).
- **Local Keyword Blocklist:** Instantly rejects restricted terms before hitting the API.
- **Smart Cooldown Management:** Per-user 20-second cooldown (`CooldownMapping`) that automatically resets when a request fails local validation (missing role, daily limit reached, blocked term, or invalid attachment).

## Commands

| Command | Description |
| :--- | :--- |
| `/imagine` | Generate or edit an image with FLUX.2. Options: `prompt`, `aspect_ratio`, `guidance`, `seed`, `reference_image`, `auto_rewrite`, and `use_dev`. |
| `/dev_status` | Check whether your daily `flux-2-dev` generation is available (`1/1` or `0/1`) and when it resets (`00:00 UTC`). |

## Supported Aspect Ratios

| Aspect Ratio | Default (`flux-2-klein-4b`) | Dev Mode (`use_dev: True`) |
| :--- | :---: | :---: |
| `1:1 (Square)` | `1024×1024` | `512×512` |
| `16:9 (Widescreen)` | `1344×768` | `512×320` |
| `9:16 (Portrait / Phone)` | `768×1344` | `320×512` |
| `4:3 (Standard)` | `1152×896` | `512×384` |
| `3:4 (Vertical)` | `896×1152` | `384×512` |
| `21:9 (Ultrawide)` | `1536×640` | `512×256` |

## Prerequisites

- **Python 3.10+**
- A **Discord Bot Token** from the [Discord Developer Portal](https://discord.com) with `applications.commands` scope enabled.
- A **Cloudflare Account ID** and **API Token** with **Workers AI: Read** permissions.

## Installation & Setup

1. **Clone the repository:**
   ```bash
   git clone https://github.com
   cd imagine-fluxbot

2. **Install dependencies:**
   ```bash
   pip install discord.py aiohttp python-dotenv

3. **Configure environment variables:**
   ```env
   DISCORD_TOKEN=your_discord_bot_token_here
   CF_ACCOUNT_ID=your_cloudflare_account_id_here
   CF_API_TOKEN=your_cloudflare_api_token_here

4. **Set your Discord Server & Role IDs in `imagine.py:`**
   ```python
   TEST_GUILD_ID = 951522682124525608  # Your Discord Server ID
   FLUX_DEV_ALLOWED_ROLES: set[int] = {
    1587668966157979688             # Role ID(s) allowed to use flux-2-dev
   }
   
5. **Start the bot:**
   ```bash
   python imagine.py
