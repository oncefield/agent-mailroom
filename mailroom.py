#!/usr/bin/env python3
"""agent-mailroom: a file-based mailroom for AI agents that live in different apps.

One message is one Markdown file. No server, no daemon, no dependencies.
Python 3.9+ standard library only.

    python3 mailroom.py init
    python3 mailroom.py send --from alice --to bob --subject "Hi" --body "Hello"
    python3 mailroom.py inbox --as bob
    python3 mailroom.py read --as bob <message-id>

Run `python3 mailroom.py --help` for everything else.
"""
import argparse
import datetime
import json
import os
import re
import secrets
import stat
import sys
import time

KINDS = ("message", "request", "result", "needs_human")
AGENT_ID = re.compile(r"^[a-z0-9][a-z0-9_]*$")
# What send() writes: 20260131-093000-<agent>-<hex>. The id becomes a file name, so nothing else is accepted.
MESSAGE_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9][a-z0-9_]*-[0-9a-f]{4,16}$")
HEADER = re.compile(r"^\s*(to|subject|re|kind)\s*:\s*(.*)$", re.IGNORECASE)
SETTLE_SECONDS = 20  # leave freshly written drafts alone, they may be half finished

EXAMPLE_CONFIG = {
    "agents": {
        "alice": {"name": "Alice (runs commands)"},
        "bob": {"name": "Bob (can only read and write files)", "mode": "files"},
        "human": {"name": "The human in charge", "human": True, "notify_dir": None},
    }
}


class MailError(Exception):
    """A problem worth showing to the user as one line."""


class Mailroom:
    def __init__(self, root):
        self.root = os.path.abspath(os.path.expanduser(root))
        self.messages_dir = os.path.join(self.root, "messages")
        self.state_dir = os.path.join(self.root, "state")
        self.config_path = os.path.join(self.root, "config.json")
        self.agents = {}

    # ---- config -------------------------------------------------------

    def load(self):
        try:
            with open(self.config_path, encoding="utf-8") as f:
                config = json.load(f)
        except FileNotFoundError:
            raise MailError("no config.json in %s (run `init` first)" % self.root)
        except ValueError as e:
            raise MailError("config.json is not valid JSON: %s" % e)
        agents = config.get("agents")
        if not isinstance(agents, dict) or not agents:
            raise MailError("config.json needs a non-empty \"agents\" object")
        for agent in agents:
            if agent == "all" or not AGENT_ID.match(agent):
                raise MailError("bad agent id %r: use a-z, 0-9 and _, and not \"all\"" % agent)
        self.agents = agents
        return self

    def init(self):
        os.makedirs(self.root, exist_ok=True)
        if os.path.exists(self.config_path):
            raise MailError("config.json already exists, leaving it alone")
        write_atomic(self.config_path, json.dumps(EXAMPLE_CONFIG, indent=2) + "\n")

    def name(self, agent):
        return self.agents.get(agent, {}).get("name", agent)

    def check(self, agent):
        if agent not in self.agents:
            raise MailError("unknown agent %r (known: %s)" % (agent, ", ".join(self.agents)))
        return agent

    def check_folder(self, folder):
        """Refuse a folder that is reached through a symbolic link somewhere below the mailroom."""
        path = self.root
        for part in os.path.relpath(folder, self.root).split(os.sep):
            path = os.path.join(path, part)
            if os.path.islink(path):
                raise MailError("%s is a symbolic link, refusing to use it" % path)

    # ---- messages -----------------------------------------------------

    def all_messages(self):
        found = []
        self.check_folder(self.messages_dir)
        if not os.path.isdir(self.messages_dir):
            return found
        for month in sorted(os.listdir(self.messages_dir)):
            folder = os.path.join(self.messages_dir, month)
            if os.path.islink(folder):
                warn("skipping %s: it is a symbolic link" % folder)
                continue
            if not os.path.isdir(folder):
                continue
            for filename in sorted(os.listdir(folder)):
                if not filename.endswith(".md"):
                    continue
                try:
                    message = parse_message(os.path.join(folder, filename))
                except (MailError, OSError, UnicodeDecodeError) as e:
                    warn("skipping unreadable message %s: %s" % (filename, e))
                    continue
                if not message.get("id"):
                    continue
                if not MESSAGE_ID.match(message["id"]):
                    warn("skipping %s: its id is not a valid message id" % filename)
                    continue
                found.append(message)
        return found

    def find(self, message_id):
        for message in self.all_messages():
            if message["id"] == message_id:
                return message
        raise MailError("no such message: %s" % message_id)

    def send(self, sender, to, subject, body, kind="message", re_id=None, links=()):
        self.check(sender)
        recipients = list(dict.fromkeys(x.strip() for x in to.split(",") if x.strip()))
        if not recipients:
            raise MailError("no recipient")
        for agent in recipients:
            if agent != "all":
                self.check(agent)
        if kind not in KINDS:
            raise MailError("kind must be one of: %s" % ", ".join(KINDS))
        if not body.strip():
            raise MailError("the body is empty")
        if re_id:
            self.find(re_id)
        now = datetime.datetime.now().astimezone()
        message_id = "%s-%s-%s" % (now.strftime("%Y%m%d-%H%M%S"), sender, secrets.token_hex(3))
        head = [("id", message_id), ("from", sender), ("to", ", ".join(recipients)),
                ("time", now.isoformat(timespec="seconds")), ("kind", kind), ("subject", subject)]
        if re_id:
            head.append(("re", re_id))
        head += [("link", link) for link in links]
        text = "---\n%s\n---\n%s\n" % ("\n".join("%s: %s" % (k, one_line(v)) for k, v in head), body.rstrip())
        path = os.path.join(self.messages_dir, now.strftime("%Y-%m"), message_id + ".md")
        self.check_folder(os.path.dirname(path))
        write_atomic(path, text)
        self.notify_humans(parse_message(path))
        return message_id

    def notify_humans(self, message):
        """Copy mail for humans into their notify_dir, if they have one.

        `needs_human` goes to every human, even when it is addressed to someone else.
        """
        for agent, info in self.agents.items():
            if not info.get("human") or not info.get("notify_dir"):
                continue
            if not (message["kind"] == "needs_human" or addressed_to(message, agent)):
                continue
            folder = os.path.expanduser(info["notify_dir"])
            if not os.path.isdir(folder):
                warn("notify_dir for %s does not exist: %s" % (agent, folder))
                continue
            write_atomic(safe_join(folder, message["id"] + ".md"), self.render(message))

    # ---- read state ---------------------------------------------------

    def read_marks(self, agent):
        marks = {}
        path = os.path.join(self.state_dir, agent + ".read")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    message_id, _, when = line.rstrip("\n").partition("\t")
                    if message_id:
                        marks.setdefault(message_id, when)
        return marks

    def mark_read(self, agent, message_id):
        if message_id in self.read_marks(agent):
            return False
        when = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        append_line(os.path.join(self.state_dir, agent + ".read"), "%s\t%s" % (message_id, when))
        return True

    def inbox(self, agent, include_read=False):
        self.check(agent)
        marks = self.read_marks(agent)
        return [m for m in self.all_messages()
                if addressed_to(m, agent) and (include_read or m["id"] not in marks)]

    # ---- agents that can only read and write files --------------------

    def sync(self):
        """Deliver and collect mail for agents with "mode": "files".

        This piggybacks on every command, so nothing has to run in the background.
        """
        for agent, info in self.agents.items():
            if info.get("mode") != "files":
                continue
            base = os.path.join(self.root, "dropbox", agent)
            folders = {name: os.path.join(base, name) for name in ("in", "done", "out")}
            folders["sent"] = os.path.join(base, "out", "sent")
            try:
                for folder in folders.values():
                    self.check_folder(folder)
                    os.makedirs(folder, exist_ok=True)
            except MailError as e:  # one bad drop box must not stop everybody else's mail
                warn("skipping the drop box of %s: %s" % (agent, e))
                continue
            self._collect(agent, folders)
            self._deliver(agent, folders)

    def _collect(self, agent, folders):
        for filename in sorted(os.listdir(folders["out"])):
            source = os.path.join(folders["out"], filename)
            if filename.startswith((".", "FAILED_")) or not filename.endswith((".md", ".txt")):
                continue
            try:
                info = os.lstat(source)
            except OSError:
                continue
            # Only plain files with one name are mail. A symbolic link, a hard link to something
            # else, a folder or a pipe is refused without being opened.
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                self._refuse(folders, filename, "not a plain file (links, folders and pipes are not collected)")
                continue
            if time.time() - info.st_mtime < SETTLE_SECONDS:
                continue
            stamp = time.strftime("%Y%m%d-%H%M%S")
            claimed = os.path.join(folders["sent"], "%s_%s_%s" % (stamp, secrets.token_hex(2), filename))
            try:
                os.rename(source, claimed)  # claim it first, so two runs never send it twice
            except OSError:
                continue
            try:
                draft = parse_draft(read_plain_file(claimed))
                self.send(agent, draft.get("to", ""), draft.get("subject") or os.path.splitext(filename)[0],
                          draft["body"], draft.get("kind") or "message", draft.get("re") or None)
            except (MailError, OSError, UnicodeDecodeError) as e:
                self._refuse(folders, filename, str(e), claimed)

    def _refuse(self, folders, filename, reason, source=None):
        """Put a draft we will not send back as FAILED_<name>, with the reason next to it."""
        failed = os.path.join(folders["out"], "FAILED_" + filename)
        os.rename(source or os.path.join(folders["out"], filename), failed)
        write_atomic(failed + ".why", "%s\n" % reason)
        warn("could not send %s: %s" % (filename, reason))

    def _deliver(self, agent, folders):
        log = os.path.join(self.state_dir, agent + ".delivered")
        delivered = set()
        if os.path.exists(log):
            with open(log, encoding="utf-8") as f:
                delivered = {line.strip() for line in f}
        for message in self.inbox(agent):
            filename = message["id"] + ".md"
            if message["id"] not in delivered:
                write_atomic(safe_join(folders["in"], filename), self.render(message))
                append_line(log, message["id"])
            elif os.path.exists(safe_join(folders["done"], filename)):
                self.mark_read(agent, message["id"])

    # ---- display ------------------------------------------------------

    def line(self, message):
        reply = "  (re %s)" % message["re"] if message.get("re") else ""
        return "%s  [%s] %s -> %s: %s%s" % (
            message["id"], message.get("kind"), message.get("from"), ", ".join(message["to"]),
            message.get("subject", ""), reply)

    def render(self, message):
        rows = [("id", message["id"]), ("kind", message.get("kind")), ("from", self.name(message.get("from"))),
                ("to", ", ".join(self.name(a) for a in message["to"])), ("time", message.get("time")),
                ("subject", message.get("subject"))]
        if message.get("re"):
            rows.append(("re", message["re"]))
        rows += [("link", link) for link in message["links"]]
        return "%s\n\n%s\n" % ("\n".join("%s: %s" % row for row in rows), message["body"].strip())


# ---- helpers ----------------------------------------------------------

def warn(text):
    print("warning: " + text, file=sys.stderr)


def one_line(value):
    return " ".join(str(value).split())


def write_atomic(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = "%s.tmp-%s" % (path, secrets.token_hex(3))
    with open(temporary, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def safe_join(folder, filename):
    """folder/filename, or an error if the result would land anywhere but directly in folder."""
    path = os.path.join(folder, filename)
    if os.path.dirname(os.path.abspath(path)) != os.path.abspath(folder) or os.path.basename(path) in ("", ".", ".."):
        raise MailError("refusing to use %r as a file name" % filename)
    return path


def read_plain_file(path):
    """Read a UTF-8 text file, but only if it is a plain file with one name.

    A symbolic link is not followed and a pipe does not block. The checks are made on the open
    file itself, so swapping the file after an earlier check does not help.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise MailError("not a plain file (links, folders and pipes are not read)")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, encoding="utf-8") as f:
        return f.read()


def append_line(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def addressed_to(message, agent):
    if agent in message["to"]:
        return True
    return "all" in message["to"] and message.get("from") != agent


def parse_message(path):
    raw = read_plain_file(path)
    message = {"to": [], "links": [], "body": raw}
    if raw.startswith("---\n"):
        end = raw.find("\n---\n", 3)
        if end != -1:
            for line in raw[4:end].splitlines():
                key, colon, value = line.partition(":")
                key, value = key.strip(), value.strip()
                if not colon:
                    continue
                if key == "to":
                    message["to"] = [x.strip() for x in value.split(",") if x.strip()]
                elif key == "link":
                    message["links"].append(value)
                elif key not in ("links", "body"):
                    message[key] = value
            message["body"] = raw[end + 5:]
    return message


def parse_draft(raw):
    """Header lines (to, subject, re, kind), then a blank line, then the body."""
    lines = raw.lstrip("﻿").splitlines()
    draft, used = {}, 0
    for line in lines:
        match = HEADER.match(line)
        if not match:
            break
        draft[match.group(1).lower()] = match.group(2).strip()
        used += 1
    draft["body"] = "\n".join(lines[used:]).strip()
    return draft


# ---- command line -----------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description="A file-based mailroom for AI agents.")
    parser.add_argument("--root", default=os.environ.get("MAILROOM_ROOT") or os.path.dirname(os.path.abspath(__file__)),
                        help="mailroom folder (default: $MAILROOM_ROOT, else the folder this script is in)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="write an example config.json")
    sub.add_parser("agents", help="list the agents")
    sub.add_parser("sync", help="deliver and collect mail for file-only agents, then stop")
    p = sub.add_parser("send", help="send a message")
    p.add_argument("--from", dest="sender", required=True)
    p.add_argument("--to", required=True, help="agent ids separated by commas, or all")
    p.add_argument("--kind", default="message", choices=KINDS)
    p.add_argument("--subject", required=True)
    p.add_argument("--body", help="text; without --body or --file, the body is read from stdin")
    p.add_argument("--file")
    p.add_argument("--re", dest="re_id", help="id of the message you are replying to")
    p.add_argument("--link", action="append", default=[], help="a path or URL; repeatable")
    p = sub.add_parser("inbox", help="unread messages")
    p.add_argument("--as", dest="agent", required=True)
    p.add_argument("--all", action="store_true", help="include messages already read")
    for name, text in (("read", "show a message and mark it read"), ("ack", "mark a message read")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--as", dest="agent", required=True)
        p.add_argument("id")
    for name, text in (("status", "arrived / read / done"), ("thread", "a whole conversation")):
        p = sub.add_parser(name, help=text)
        p.add_argument("id")
    p = sub.add_parser("list", help="all messages")
    p.add_argument("--since", help="for example 2026-01-31")
    return parser


def run(args):
    room = Mailroom(args.root)
    if args.command == "init":
        room.init()
        print("created %s" % room.config_path)
        return
    room.load()
    try:
        room.sync()
    except OSError as e:  # trouble with one drop box must not block everybody else's mail
        warn("sync failed: %s" % e)

    if args.command == "agents":
        for agent in room.agents:
            print("%-12s %s" % (agent, room.name(agent)))
    elif args.command == "send":
        if args.body is not None:
            body = args.body
        elif args.file:
            with open(args.file, encoding="utf-8") as f:
                body = f.read()
        else:
            body = sys.stdin.read()
        print(room.send(args.sender, args.to, args.subject, body, args.kind, args.re_id, args.link))
        room.sync()
    elif args.command == "inbox":
        marks = room.read_marks(args.agent)
        messages = room.inbox(args.agent, args.all)
        for message in messages:
            print("%s %s" % (" " if message["id"] in marks else "*", room.line(message)))
        if not messages:
            print("(no %smessages)" % ("" if args.all else "unread "))
    elif args.command in ("read", "ack"):
        room.check(args.agent)
        message = room.find(args.id)
        if args.command == "read":
            print(room.render(message), end="")
        if addressed_to(message, args.agent):
            room.mark_read(args.agent, args.id)
        elif args.command == "ack":
            raise MailError("%s is not addressed to %s" % (args.id, args.agent))
    elif args.command == "status":
        message = room.find(args.id)
        print(room.line(message))
        print("arrived: %s" % message.get("time"))
        for agent in room.agents:
            if addressed_to(message, agent):
                print("read by %s: %s" % (agent, room.read_marks(agent).get(args.id, "not yet")))
        results = [m for m in room.all_messages() if m.get("re") == args.id and m.get("kind") == "result"]
        print("done: %s" % (", ".join(m["id"] for m in results) or "not yet"))
    elif args.command == "thread":
        messages = {m["id"]: m for m in room.all_messages()}
        if args.id not in messages:
            raise MailError("no such message: %s" % args.id)
        root, seen = args.id, set()
        while messages[root].get("re") in messages and root not in seen:
            seen.add(root)
            root = messages[root]["re"]
        stack, shown = [(root, 0)], set()
        while stack:
            current, depth = stack.pop()
            if current in shown:
                continue
            shown.add(current)
            print("  " * depth + room.line(messages[current]))
            replies = sorted(i for i, m in messages.items() if m.get("re") == current)
            stack += [(i, depth + 1) for i in reversed(replies)]
    elif args.command == "list":
        for message in room.all_messages():
            if not args.since or message.get("time", "") >= args.since:
                print(room.line(message))


def main(argv=None):
    try:
        run(build_parser().parse_args(argv))
    except (MailError, OSError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
