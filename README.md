# Imagine FLUXBot

A lightweight Python Discord slash-command bot powered by **Cloudflare Workers AI** (`FLUX.2`) with built-in Neuron budget protection, role-gated `FLUX.2 [dev]` access, image-to-image editing, and automatic safety-filter prompt rewriting.

## Features

- **Dual FLUX.2 Models:**
  - **Default (`/imagine`):** Uses `@cf/black-forest-labs/flux-2-klein-4b` for fast, low-cost generations (~105 Neurons per image).
  - **High-Quality Dev Mode (`use_dev: True`):** Uses `@cf/black-forest-labs/flux-2-dev` capped at `512px` max resolution to keep Neuron consumption low (~1,875 Neurons per image).
- **Daily Neuron Budget Guard:** Tracks daily UTC Neuron usage locally (and optionally syncs with Cloudflare's GraphQL Analytics API) to automatically pause `use_dev` when remaining daily Neurons drop below a safe reserve (`2,500` Neurons).
- **Role-Based Daily Allowance:** Restricts `use_dev` to specific Discord role IDs with a `1x per UTC day` per-user limit persisted across bot restarts in `flux_dev_daily_usage.json`.
- **Image-to-Image (img2img):** Attach a reference image (`PNG`, `JPG`, or `WEBP`) directly in Discord to edit or restyle it.
- **Surgical Prompt Rewriter:** If Cloudflare's moderation filter flags a prompt, `@cf/meta/llama-3.3-70b-instruct-fp8-fast` minimally rewrites trademarked or blocked terms and retries automatically (`auto_rewrite: True`).
- **Smart Cooldown Handling:** Per-user 20-second cooldown that automatically resets if a command fails local validation (missing role, daily limit reached, or blocked keyword).

## Commands

| Command | Description |
| :--- | :--- |
| `/imagine` | Generate or edit an image with FLUX.2. Supports `aspect_ratio`, `guidance`, `seed`, `reference_image`, `auto_rewrite`, and `use_dev`. |
| `/dev_status` | Check your personal daily `flux-2-dev` allowance (`1/1` or `0/1`) and the server's remaining daily Neuron budget. |

## Prerequisites

- **Python 3.10+**
- A **Discord Bot Token** (from the [Discord Developer Portal](https://discord.com)) with `applications.commands` scope enabled.
- A **Cloudflare Account ID** and **API Token** with `Workers AI: Read` permissions (plus `Account Analytics: Read` if you want GraphQL Neuron sync).

## Installation & Setup

1. **Clone the repository:**
   ```bash
   git clone https://github.com
   cd imagine-fluxbot
