"""Stage reviewed hosted-chat configuration on EC2 (invoked through SSM)."""

import base64
import fcntl
import json
import os
import sqlite3
import sys
from pathlib import Path


def stage(payload):
    sys.path.insert(0, "/usr/local/lib/amigo3")
    from deploy import CONFIG, STATE, atomic_write

    with (STATE / "deploy.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        candidate = STATE / "candidate.env"
        if candidate.exists():
            # Nothing is running it: this holds the lock an installer holds while it works.
            raise ValueError(
                f"An activation was interrupted, or failed under an older installer, and left {candidate}. "
                "Check that the site is up. If it is, delete that file; if not, activate a release again "
                "(sudo amigo3-deploy KEY SHA256). Then repeat this step. Do not use --rollback for this: "
                f"{STATE / 'current.env'} still names the last good release, and a rollback replaces "
                "it with the one before."
            )
        folder = STATE / "chat"
        ledger = folder / "spend.sqlite"
        if not ledger.exists() and not payload["initialize_ledger"]:
            raise ValueError(
                "Restore the existing spending ledger before enabling chat on a replacement host"
            )
        folder.mkdir(mode=0o700, exist_ok=True)
        os.chown(folder, 10001, 10001)
        if not ledger.exists():
            db = sqlite3.connect(ledger)
            try:
                db.execute(
                    "CREATE TABLE spend (id TEXT PRIMARY KEY, day TEXT NOT NULL, user_id INTEGER NOT NULL, amount INTEGER NOT NULL CHECK(amount >= 0), settled INTEGER NOT NULL DEFAULT 0)"
                )
                db.execute("CREATE INDEX spend_day_user ON spend(day,user_id)")
                db.commit()
            finally:
                db.close()
            ledger.chmod(0o600)
            os.chown(ledger, 10001, 10001)
        destinations = {
            "compose": Path("/opt/amigo3/compose.yaml"),
            "installer": Path("/usr/local/lib/amigo3/deploy.py"),
            "policy": CONFIG / "access/chat-policy.json",
            "hosted": CONFIG / "access/hosted-chat.json",
        }
        for name, path in destinations.items():
            atomic_write(path, base64.b64decode(payload[name], validate=True).decode(), mode=0o644)
        config_path = CONFIG / "deployment.json"
        config = json.loads(config_path.read_text())
        config["hosted_chat"] = True
        atomic_write(config_path, json.dumps(config, indent=2) + "\n")
        print("Hosted chat configuration staged. Activate the new application release to enable it.")


if __name__ == "__main__":
    stage(json.load(sys.stdin))
