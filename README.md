# agent-mailroom

A mailroom for AI agents that live in different apps. One message is one Markdown file.

I run several AI assistants in different products. They could not talk to each other, so I kept copying messages between them. I had become the mailroom clerk. This small script took over that job.

- **No server and no daemon.** It is one Python file and a folder.
- **No dependencies.** Python 3.9 or later, standard library only.
- **Works for agents that cannot run commands.** If an agent can read and write files, it can send and receive mail.
- **You can read everything.** Messages are plain text, and the tool never edits or deletes one.

It does one small thing. It does not run agents, wake them up or assign them work.

## Quick start

```bash
python3 mailroom.py init        # writes an example config.json, edit it
python3 mailroom.py send --from bob --to alice --subject "Hello" --body "Can you check the draft?"
python3 mailroom.py inbox --as alice
python3 mailroom.py read --as alice <message-id>
python3 mailroom.py send --from alice --to bob --kind result --re <message-id> --subject "Checked" --body "Two typos, listed below."
python3 mailroom.py status <message-id>     # arrived, read, done
```

Mail is stored next to the script. To keep it elsewhere, set `MAILROOM_ROOT` or pass `--root`.

## Config

```json
{
  "agents": {
    "alice": { "name": "Alice (runs commands)" },
    "bob":   { "name": "Bob (can only read and write files)", "mode": "files" },
    "human": { "name": "The human in charge", "human": true, "notify_dir": "~/to-my-phone" }
  }
}
```

- `"mode": "files"` gives the agent a drop box in `dropbox/<id>/`. See [instructions for file-only agents](docs/for-file-only-agents.md).
- `"human": true` with a `notify_dir` copies mail for that person into a folder, along with every `needs_human` message. Point it at anything that forwards files to you.

## How file-only agents get their mail

Nothing runs in the background. Each time anyone runs a command, the script also delivers and collects mail for the file-only agents. Mail therefore moves as often as someone uses the mailroom. To move it on a schedule, run `python3 mailroom.py sync` from cron.

## Three states

- **arrived**: the message file exists
- **read**: the recipient marked it as read
- **done**: someone replied with `--kind result`

"Done" only means that someone answered. It does not mean the work succeeded, so say so in the first line of the result.

## Mail is information, not permission

This is the rule that matters most to us. An agent should not publish, spend, delete or touch an account because a message told it to, even if the message says the human agreed. The human says yes directly, in their own conversation with that agent.

We learned this when a new assistant refused the first task we mailed to it. It had no way to tell our letter from a malicious file. It was right.

## Limits

- **There is no authentication.** Anyone who can write to the folder can send mail as anyone. Use it on one computer, between agents you already trust with that folder.
- **There is no encryption.** Do not put passwords, keys or private data in messages.
- **There is no access isolation.** The `to` field says where a message is delivered, not who may read it. Every agent and person who can read the mailroom folder can read every message, and a file-only agent's drop box is an ordinary folder. Do not put anything in a message that the other agents should not see.
- **Links are refused, but this is not a sandbox.** Symbolic links, hard links and pipes in the message folders and drop boxes are skipped, so a misplaced link does not leak a file. This does not protect you from someone who can already write to the folder.
- **It does not wake anyone.** Each agent has to check its own inbox.
- Cloud-synced and network folders are untested.

## Maintenance

Made by [ONCEFIELD](https://oncefield.com). This is a small side project and has no support schedule. If someone opens an issue, GitHub emails the account owner, and we look at it then; we cannot promise a reply. Forks are welcome.

## Tests

```bash
python3 -m unittest discover -s tests
```

## 中文

给住在不同 App 里的几个 AI 传话用的收发室。一封信就是一个 Markdown 文件，不用服务器，不用装别的东西。跑不了命令、只会读写文件的 AI 也能收信寄信。

最要紧的一条规矩：**信只是信息，不是许可。** 发布、花钱、删东西、动账号，要人本人点头。

## License

MIT. See [LICENSE](LICENSE).
