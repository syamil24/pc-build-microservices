# Hermes Agent on the VPS

This guide replaces `apex-chat` with [Hermes Agent](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart) on the same Telegram bot, so the two can be compared on the same incidents. `apex-monitor` keeps running and hands its incidents to Hermes through `scripts/apex_incident.py`.

Hermes runs as `github-runner`, the same user and repo folder as `apex-chat`, so both have the same access.

The files in this folder mirror `~/.hermes`:

| Repo file | Copy to | Role |
|---|---|---|
| `config.yaml` | merged into `~/.hermes/config.yaml` | Working folder, auto-loaded skill, command approval rules |
| `skills/apex-ops/SKILL.md` | `~/.hermes/skills/apex-ops/SKILL.md` | Shop knowledge: services, ports, commands, rules |
| `scripts/apex_incident.py` | `~/.hermes/scripts/apex_incident.py` | Cron gate that wakes Hermes only when the monitor opens an incident |

## 1. Before you start

You need:

- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` from the repo's `.env`. In a private chat, the chat ID is your Telegram user ID.
- A model API key. Using the same model as `CHAT_MODEL` keeps the comparison fair, but any model with at least 64k tokens of context works.

Telegram allows only one program to poll a bot token, so stop `apex-chat` first. Leave `apex-monitor` running.

```bash
sudo systemctl stop apex-chat
sudo systemctl status apex-monitor --no-pager
```

## 2. Install Hermes

```bash
sudo -iu github-runner
curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash -s -- --skip-browser
source ~/.bashrc
hermes --version
```

`--skip-browser` skips the browser tooling, which a headless server does not need. Stay logged in as `github-runner` for the rest of this guide.

## 3. Choose the model

```bash
hermes model
```

Pick the provider, paste the API key, and choose the model. Then check that a plain chat works before adding anything else:

```bash
hermes
```

Ask something simple, check the answer, and leave with `/quit`.

## 4. Copy the Apex files

Set the repo path once:

```bash
REPO=/opt/actions-runner/_work/pc-build-microservices/pc-build-microservices
cd "$REPO" && git pull --ff-only
```

Copy the skill and the gate script:

```bash
mkdir -p ~/.hermes/skills/apex-ops ~/.hermes/scripts
cp "$REPO/scripts/vps/hermes/skills/apex-ops/SKILL.md" ~/.hermes/skills/apex-ops/
cp "$REPO/scripts/vps/hermes/scripts/apex_incident.py" ~/.hermes/scripts/
```

Then open `~/.hermes/config.yaml` and add the `terminal`, `skills` and `approvals` sections from `$REPO/scripts/vps/hermes/config.yaml`. Merge them rather than replacing the file, because it also holds the model settings from step 3.

```bash
nano ~/.hermes/config.yaml
```

What the settings do:

- `terminal.cwd` runs commands inside the repo, so `bash scripts/vps/shop.sh ...` works as written in the skill.
- `approvals.mode: smart` has a model judge each risky command and asks you about unclear ones. Use `manual` to be asked about every flagged command.
- `approvals.deny` always blocks, in any mode.

Check that the gate runs:

```bash
python3 ~/.hermes/scripts/apex_incident.py
```

It prints `{"wakeAgent": false}` when no incident is open.

## 5. Connect Telegram

```bash
hermes gateway setup
```

Choose Telegram, paste `TELEGRAM_BOT_TOKEN`, and enter your user ID as the only allowed user, so nobody else can run commands on the server.

Try it in the foreground first:

```bash
hermes gateway run
```

Send "hey how's the shop doing?" on Telegram. Hermes should `curl` the health URLs and answer. Stop it with `Ctrl+C`.

## 6. Run it in the background

Install the gateway as a service so it survives SSH logouts and reboots:

```bash
hermes gateway install
exit                                         # back to your sudo user
sudo loginctl enable-linger github-runner    # keep github-runner's services running without a login
```

If your Hermes version supports it, a system service works too: `sudo hermes gateway install --system --run-as-user github-runner`. Check `hermes gateway install --help`.

For a quick demo, `tmux new -s hermes` followed by `hermes gateway run` also works. Detach with `Ctrl+B`, then `D`.

## 7. Pass the monitor's incidents to Hermes

Without this, Hermes acts only when you message it.

Send this on Telegram, so the job delivers to your chat:

> Create a cron job named apex-incidents that runs every 1 minute with the pre-run script apex_incident.py and the apex-ops skill. Prompt: "The health monitor opened an incident (see the context). Tell me in one line what broke, investigate the host and that service, fix it if it's one of our Java services, then say what you found and what you did." Deliver results to this chat.

Check it as `github-runner`:

```bash
hermes cron list
```

Each minute, the gate:

- writes `~/.apex-heal/chat.heartbeat`, so the monitor does not report the chat bot as silent;
- returns `wakeAgent: false` when there is no new incident, so no tokens are spent;
- otherwise claims the incident, moves `open.json` to `last-incident.json` so the monitor can open the next one, and wakes Hermes with the incident as context.

## 8. Test it

Stop one service and watch Telegram:

```bash
bash "$REPO/scripts/vps/shop.sh" stop payment-2
```

Within about two minutes the monitor opens `health:payment-2:000`, Hermes reports what broke, restarts it, and saves a `fix-payment-2-...` skill. Check for it:

```bash
ls ~/.hermes/skills/
```

Repeat the test after 10 minutes (the monitor's cooldown per signal) to see whether Hermes uses the saved fix.

## Updating after a change in the repo

A deploy updates the repo checkout, not `~/.hermes`. As `github-runner`:

```bash
cp "$REPO/scripts/vps/hermes/skills/apex-ops/SKILL.md" ~/.hermes/skills/apex-ops/
cp "$REPO/scripts/vps/hermes/scripts/apex_incident.py" ~/.hermes/scripts/
```

Send `/new` on Telegram so the next conversation loads the new skill. After a `config.yaml` change, restart the gateway: through the service if you installed one (see `hermes gateway --help`), or with `Ctrl+C` and `hermes gateway run` in `tmux`.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `409 Conflict` or no replies | `apex-chat` is still polling the same token. `sudo systemctl stop apex-chat`. |
| `shop.sh` prints its usage line | The model guessed an unsupported command. `shop.sh` accepts only `restart`, `logs`, `stop` and `redeploy`; the skill lists them. |
| `curl` exit code 7 | Nothing is listening on that port. The service is down, which is what the health check is meant to find. |
| `stream_interrupt_abort` warning in the logs | Harmless; the provider closed a stream early and Hermes retried. |
| Monitor sends "apex-chat has not checked in" | The cron job is not running, so the gate is not writing the heartbeat. Check `hermes cron list` and that the gateway is up. |
| Incidents don't reach Hermes | Run the gate by hand while `~/.apex-heal/open.json` exists, and check the script section of the [cron docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron). |

## Switching back to apex-chat

Stop the Hermes gateway first, which also stops the cron job:

```bash
sudo -iu github-runner
hermes gateway stop      # if installed as a service; see hermes gateway --help
                         # in tmux: tmux attach -t hermes, then Ctrl+C
exit
sudo systemctl start apex-chat
```

If you installed it as a service, also turn off its start at boot (`hermes gateway --help` lists the command); otherwise Hermes takes the token back after the next reboot.

`apex-chat` picks up from the next incident.
