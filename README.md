# ps5-save-sync

Keeps copies of your PS5 saves on a NAS or any computer that stays on. [Garlic SaveMgr](https://github.com/earthonion/garlic-savemgr) makes a backup when you close a game and sends it here over FTP.

There is no polling. This program waits for the console, checks each ZIP that arrives and deletes the oldest versions, which Garlic does not do for FTP.

When it starts, and after each upload, it also connects to the PS5 to:

- fetch backups it missed, if Garlic still has them;
- copy saves that Garlic can't see, such as homebrew that keeps them in its own folder.

It never writes to the console.

> **Early version.** Uploads from a real PS5 work. The automatic backup on game close and restoring a backup have not been tested end to end yet, so keep your other backups.

## Requirements

- A jailbroken PS5 running Garlic SaveMgr 2.0.15 or newer and [ftpsrv](https://github.com/ps5-payload-dev/ftpsrv). Put both in your autoload.
- A Linux computer with Docker that stays on.
- A fixed IP address for the PS5. You can reserve one in your router.

## Set up the computer

```sh
git clone https://github.com/ncesar/ps5-save-sync.git
cd ps5-save-sync
cp config.example.json config.json   # set "host" to your PS5 address
mkdir -p saves
docker compose up -d --build
docker logs ps5-save-sync
```

To store the backups somewhere else, create a `.env` file:

```sh
SAVES_DIR=/path/to/ps5-saves
TZ=America/Sao_Paulo
```

The container runs as user 1000. If yours is different, add `UID` and `GID` to `.env`. That user must own the backup folder.

You don't need to open any port on your router, and you shouldn't, because FTP has no encryption. If the computer itself has a firewall, allow TCP ports 2121 and 30000 to 30009 from the PS5.

| Setting | Default | Meaning |
|---|---|---|
| `host` | required | PS5 IP address. Other devices are refused |
| `keep` | `20` | Newest backups kept per game and format |
| `folders` | `{}` | Extra folders to copy, as `"name": "/path/on/ps5"` |
| `receive_port` | `2121` | Port that waits for backups |
| `passive_ports` | `[30000, 30009]` | Ports for FTP transfers |
| `port` | `2121` | FTP port on the PS5 |
| `garlic_path` | `/data/garlic/backups` | Garlic's local backup folder |

## Set up the console

Open `http://<ps5-ip>:8082`, go to **Settings** and:

1. Check **Enable Cloud Backup**. Leave **Watch Titles** blank to include every game.
2. Under **Backup Destinations**, enable **FTP**: your computer's address as the host, port `2121`, `anonymous` as both user and password, remote path `/`, TLS off.
3. Enable **Local PS5 folder** and set **Keep last N backups per title** to 10. This is what lets the computer catch up later.
4. Under **Auto Backup**, check **Enable automatic backup after watched game closes** and choose **Both, as two ZIPs** as the format.
5. Click **Save Settings**, then **Test FTP / Status**.

To try it, open a game, save, close it and wait a minute. The game should appear in `status`, below.

## Commands

```sh
docker exec ps5-save-sync python /app/ps5_save_sync.py status   # newest backup of each game
docker exec ps5-save-sync python /app/ps5_save_sync.py sync     # fetch missing backups now
```

## Restore

Open Garlic's **Import** tab and choose the ZIP. The `_enc` file is meant for the same console. Use `_dec` to edit a save or move it to another console.

Backups from `folders` are plain ZIPs. Close the game and copy the files back over FTP.

## Limits

- Garlic makes the backup when a game closes. If the console crashes during a game, that session has no backup.
- Wait about a minute after closing a game before you turn off the console or open another game. Garlic waits 15 seconds, then packs and uploads, and it handles one backup at a time.
- Games in `folders` are copied when the next Garlic backup arrives, or when you run `sync`.
- If the PS5 is off when a missed backup should be fetched, the next upload or restart tries again.
- Backup names use the PS5 clock. A wrong clock does not delete new backups, but their dates will be wrong.
- Garlic can report success for a file that is rejected here. `docker logs ps5-save-sync` shows rejected files.
- FTP has no encryption, and the receiver trusts the PS5 by its IP address. Use it on a network you trust.

## Tests

```sh
pip install pyftpdlib
python3 -m unittest
```
