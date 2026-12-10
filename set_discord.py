"""Save Discord bot token + channel id into config.json (token input is hidden)."""
from getpass import getpass

from config import load_config, save_config

cfg = load_config()
token = getpass("Paste Discord bot token (hidden, then Enter): ").strip()
while True:
    ch = input("Paste channel ID: ").strip()
    if ch.isdigit():
        break
    print("Channel ID should be digits only (right-click channel -> Copy Channel ID).")
if token:
    cfg["discord"]["token"] = token
cfg["discord"]["channel_id"] = int(ch)
save_config(cfg)
print("Saved. Restart the bot to connect to Discord.")
