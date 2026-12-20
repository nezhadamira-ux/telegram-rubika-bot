# Runs the existing laptop-oriented bot for one polling cycle in GitHub Actions.
import getpass
import os
import runpy
import time

token = os.environ.get("RUBIKA_BOT_TOKEN", "").strip()
if not token:
    raise SystemExit("Missing GitHub Actions secret: RUBIKA_BOT_TOKEN")

# The existing bot asks for its token with getpass; supply it from GitHub Secrets.
getpass.getpass = lambda *_args, **_kwargs: token

# The existing bot loops forever. End successfully after its first check.
def stop_after_one_check(_seconds):
    raise SystemExit(0)

time.sleep = stop_after_one_check

runpy.run_path("bot.py", run_name="__main__")
