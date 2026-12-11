# RustBot — a Rust+ bot

A free, self-hosted [Rust+](https://rust.facepunch.com/companion) companion bot written in Python.
It sits in your team chat and an (optional) Discord channel and gives you server and team info,
smart switch control, raid alarm pings, timers and camera snapshots.

📺 **Video guide:** [How to install and use RustBot](https://youtu.be/8-s49CkWsYg) (3 minutes)

🤖 Made with [Claude](https://claude.ai) (Anthropic's AI) using [Claude Code](https://claude.com/claude-code).

> Unofficial. Not affiliated with Facepunch Studios. It only uses the official Rust+ companion API
> (the same one the Rust+ phone app uses), so it doesn't touch the game client.

## Features

- **Team chat commands** (`!pop`, `!time`, `!team`, `!afk`, `!timer 10m furnace`...)
- **Smart devices**: toggle switches, list alarms, read storage monitors and TC upkeep
- **Live status message** pinned in Discord: pop, day/night, wipe, who's online and recent events, updated every minute
- **Button control panel** under the status message: flip switches, take camera snapshots, set alarms and timers,
  see the team and map, and change settings without typing commands (menus are only visible to whoever tapped)
- **Raid alarm pings** in Discord, with a `/alarm` panel to choose who gets pinged and up to 3 cameras
  to snapshot when the alarm goes off
- **Team alerts**: teammate logins, logouts and deaths
- **Night warning**: a team chat message about a minute before night (and before day); can also post in Discord
- **Bot down alerts**: a Discord DM if the bot loses the server for 3+ minutes (and when it's back), and if it
  crashes it restarts by itself and DMs you
- **Updates from Discord**: when there's a new version on GitHub the bot asks in Discord, and installs it with one
  button (your settings and logins are kept). `/update` checks right away
- **`/camera`**: snapshots from your CCTV cameras, PTZ cameras, drones and turrets, with player names
  and (with Rust+ premium) what each player is wearing
- **`/camera style:ai`** (optional): repaints the camera view to look like real Rust using a free AI model
- Works with Facepunch's current relay-based Rust+ connection (no server IP/port needed)

## Requirements

- Windows 10/11 (the bot's Python code also runs on Linux/macOS, but the helper scripts are for Windows)
- [Python 3.11+](https://www.python.org/downloads/) — tick **"Add python.exe to PATH"** when installing
- Google Chrome or Microsoft Edge (only for the one-time Steam login)
- A Steam account that owns Rust

## Install

Prefer watching? Here's the [3-minute video guide](https://youtu.be/8-s49CkWsYg).

1. Download this repo (**Code → Download ZIP**) and unzip it somewhere permanent, e.g. `C:\RustBot`.
2. Double-click **`install.bat`**. It:
   - creates a private Python environment (`.venv`) and installs the packages
   - downloads Rust item names (`fetch_items.py`)
   - opens a browser window for the **Steam login**. Log in, and when Facepunch shows its
     third-party app warning, read it and click Continue yourself to allow Rust+.
   - optionally asks for your Discord bot token (see below)
3. Double-click **`Start Bot.bat`**. A window titled "Rust Bot" opens with the log — keep it open
   (closing it stops the bot).
4. In Rust: **ESC → Rust+ → Pair with Server**. The bot connects and says hello in team chat.
5. To pair devices, hold **E** on a smart switch / smart alarm / storage monitor / camera → **Pair**.

| Script | What it does |
|---|---|
| `Start Bot.bat` | Starts the bot in its own window |
| `Stop Bot.bat` | Stops it |
| `Restart Bot.bat` | Restart (after changing `config.json`) |
| `Is Bot Running.bat` | Shows if it's running |
| `Log In Again (every 14 days).bat` | Facepunch's Rust+ login expires after ~14 days — run this to log in again |

Optional: run `launcher\build_launcher.ps1` to build a double-clickable **Start Rust Bot.exe**.

## Linux

```bash
git clone https://github.com/logan301/RustBot.git && cd RustBot   # or download the ZIP
chmod +x rustbot.sh
./rustbot.sh install     # Python packages, Steam login, optional Discord setup
./rustbot.sh start       # runs in the background and restarts itself after a crash
```

`./rustbot.sh stop | restart | status | log | login | discord` do what they say (`login` every ~14 days).
Needs Python 3.11+ with venv (`sudo apt install python3 python3-venv`). The Steam login opens Chrome or Chromium,
so on a server with no screen, log in on a desktop PC and copy `config.json` over.

## Discord (optional)

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) → **New Application**.
2. **Bot** tab → **Reset Token** → copy the token. Turn on **Message Content Intent**.
3. **OAuth2 → URL Generator**: scopes `bot` + `applications.commands`; permissions *View Channels*,
   *Send Messages*, *Embed Links*, *Attach Files*, *Read Message History*. Open the URL and add the bot to
   your server.
4. In Discord, enable **Developer Mode** (Settings → Advanced), right-click your channel → **Copy Channel ID**.
5. Run `.venv\Scripts\python set_discord.py` (token input is hidden) or put both into `config.json` under
   `"discord"`, then restart the bot.

By default Discord only gets replies to commands typed in Discord. Set `"post_events": true` /
`"relay_team_chat": true` in `config.json` if you want alerts or team chat copied there too.

## Commands

Type them in team chat with the prefix (`!` by default) or in the Discord channel.
`!help <command>` / `/help <command>` explains any command.

| Command | Description |
|---|---|
| `help [command]` | List commands or explain one |
| `pop` | Player count and queue |
| `time` | In-game time and real time until day/night |
| `wipe` | Time since the last wipe |
| `team` / `online` | Teammates: online, alive, grid, leader |
| `afk` | Teammates who haven't moved for 5+ minutes |
| `events` | Last 5 events (logins, deaths, alarms) |
| `sw <name> [on\|off]` | Toggle a smart switch (partial names work) |
| `switches` / `alarms` / `monitors` / `entities` | List paired devices |
| `sm <name>` | Storage monitor contents (+ upkeep on a TC) |
| `upkeep` | Upkeep time on every monitored TC |
| `leader` | Make yourself team leader (the bot's account must be leader) |
| `rename <id> <name>` | Rename a paired device |
| `servers` / `server <n>` | List / switch paired servers |
| `timer <time> [label]` / `timers` | Countdown timers announced in chat, e.g. `!timer 1h30m raid` |
| `map` | Server map image (Discord only) |
| `/alarm` | Discord panel: who gets pinged when a raid alarm goes off, and which cameras (max 3) to snapshot |
| `/status` | Posts a pinned status message (pop, day/night, wipe, team online, recent events) that updates every minute, with buttons for Switches, Cameras, Alarms, Timers, Team and Settings. `/status remove` deletes it |
| `/camera <id> [style]` | Camera snapshot (see below) |
| `/update` | Check GitHub for a newer RustBot and install it (owner or server admin) |

The **night warning** is automatic. Turn it off, or also post it in Discord, with ⚙️ Settings under `/status`
(*Night warning* / *Night warning in Discord*) or `notify.night_warning` / `notify.night_warning_discord` in `config.json`.

**Bot down DMs** go to whoever owns the Discord bot application (or the user ids in `down_alerts.users`).
Turn them off with ⚙️ Settings → *Bot down DMs*. `Start Bot.bat` runs the bot through `watchdog.py`, which restarts
it after a crash (it gives up after 5 crashes in 10 minutes). Nothing can alert you if the whole PC is off.

## What Rust+ no longer allows

Facepunch's Power Trip update (6 Aug 2026) stopped sending **vending machines and world events** (Cargo Ship,
Patrol Helicopter, Chinook/oil rig, Travelling Vendor) to every Rust+ app and bot; locked crates and explosions
were already removed in 2023. So RustBot has no shop search or event alerts — no Rust+ bot can offer them
without reading the game client, which can get you banned.

## Cameras

Set a camera's ID in game (hold **E** on it), then use `/camera <id>` in Discord.

- Rust+ only shows cameras while **your character is offline** (left the server).
- Monument cameras can't be viewed.
- Facepunch doesn't allow extensive automation of cameras through Rust+, so RustBot only looks at cameras
  when you ask (`/camera`) or when a raid alarm goes off (max 3 cameras, with the alarm cooldown).
- The picture is rebuilt from Rust+'s low-resolution depth data — it's not a real screenshot.
  With **Rust+ premium** the bot also gets the objects in view, so walls/foundations are drawn with
  their real building grade, and each player's pose and clothing is listed.

### `style:ai` (optional, free)

`/camera <id> style:ai` sends the bot's picture to an AI image model that repaints it to look like Rust,
keeping the layout. It can invent details, so the accurate view is always shown next to it.

**Free option — Cloudflare Workers AI** (~80 pictures/day free, no card):
1. Create a free account at <https://dash.cloudflare.com/sign-up>.
2. Dashboard → **Workers AI** → **Use REST API**: copy the **Account ID** and click
   **Create a Workers AI API Token**.
3. Put both into `config.json` → `"cloudflare": {"account_id": "...", "api_token": "..."}`.

Alternative: Google Gemini (`"gemini": {"api_key": "..."}`) — needs billing enabled for image generation.

Optional: put your own Rust screenshots in `references/` to help the AI (see `references/README.md`).

## Configuration

`config.json` is created on first run (see `config.example.json` for every option). The bot reads it at
start, so restart after editing. **Never share `config.json` or `last_push.json`** — they contain your
Rust+, Discord and AI tokens.

## Play fair

- The bot rate-limits itself to stay within Facepunch's Rust+ limits. Don't remove that.
- Don't use other people's tokens, and don't use the bot to spam team chat or Discord.
- Only use it on your own account.

## Credits

Written with [Claude Code](https://claude.com/claude-code), Anthropic's AI coding assistant.

Built on the Rust+ protocol from [rustplus.js](https://github.com/liamcottle/rustplus.js) (MIT); camera
decoder ported from [RustPlusApi](https://github.com/HandyS11/RustPlusApi) (MIT). Item names from
[rustplusplus](https://github.com/alexemanuelol/rustplusplus) (downloaded at install). See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

[MIT](LICENSE)
