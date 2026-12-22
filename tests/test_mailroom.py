import contextlib
import io
import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import mailroom  # noqa: E402


class MailroomTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        mailroom.Mailroom(self.root).init()
        self.room = mailroom.Mailroom(self.root).load()

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mailroom.main(["--root", self.root] + list(args))
        return code, out.getvalue(), err.getvalue()

    def box(self, *parts):
        return os.path.join(self.root, "dropbox", "bob", *parts)

    def draft(self, name, text, age=60):
        self.room.sync()
        path = self.box("out", name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        then = os.path.getmtime(path) - age
        os.utime(path, (then, then))

    def test_send_read_status(self):
        code, out, _ = self.cli("send", "--from", "bob", "--to", "alice", "--subject", "Hi", "--body", "Hello")
        self.assertEqual(code, 0)
        message_id = out.strip()
        self.assertIn(message_id, self.cli("inbox", "--as", "alice")[1])
        self.assertIn("Hello", self.cli("read", "--as", "alice", message_id)[1])
        self.assertIn("no unread", self.cli("inbox", "--as", "alice")[1])
        self.assertIn("done: not yet", self.cli("status", message_id)[1])
        reply = self.room.send("alice", "bob", "Re", "ok", kind="result", re_id=message_id)
        self.assertIn("done: " + reply, self.cli("status", message_id)[1])
        self.assertIn(reply, self.cli("thread", message_id)[1])

    def test_errors_are_one_line(self):
        for args in (["send", "--from", "nobody", "--to", "alice", "--subject", "x", "--body", "x"],
                     ["send", "--from", "alice", "--to", "bob", "--subject", "x", "--body", "  "],
                     ["read", "--as", "alice", "missing"]):
            code, _, err = self.cli(*args)
            self.assertEqual(code, 1)
            self.assertTrue(err.startswith("error: "))

    def test_header_injection(self):
        message_id = self.room.send("alice", "bob", "x\nfrom: human\n---\n", "body\n---\nfrom: human\n")
        message = self.room.find(message_id)
        self.assertEqual(message["from"], "alice")
        self.assertIn("from: human", message["body"])

    def test_all_skips_sender(self):
        self.room.send("alice", "all", "x", "x")
        self.assertEqual(len(self.room.inbox("bob")), 1)
        self.assertEqual(self.room.inbox("alice"), [])

    def test_file_agent_receives_and_finishes(self):
        message_id = self.room.send("alice", "bob", "Task", "Please check")
        self.room.sync()
        with open(self.box("in", message_id + ".md"), encoding="utf-8") as f:
            self.assertIn("Please check", f.read())
        os.rename(self.box("in", message_id + ".md"), self.box("done", message_id + ".md"))
        self.room.sync()
        self.assertEqual(self.room.inbox("bob"), [])
        self.assertEqual(os.listdir(self.box("in")), [])

    def test_file_agent_sends(self):
        self.draft("a.md", "To: alice\nSubject: Found it\n\nSee below.\nto: not a header")
        self.room.sync()
        message = self.room.inbox("alice")[0]
        self.assertEqual((message["from"], message["subject"]), ("bob", "Found it"))
        self.assertIn("to: not a header", message["body"])

    def test_fresh_draft_waits(self):
        self.draft("a.md", "to: alice\n\nhalf writ", age=0)
        self.room.sync()
        self.assertEqual(self.room.inbox("alice"), [])
        self.assertTrue(os.path.exists(self.box("out", "a.md")))

    def test_bad_draft_is_returned_with_reason(self):
        self.draft("a.md", "to: stranger\n\nhello")
        with contextlib.redirect_stderr(io.StringIO()):
            self.room.sync()
            self.room.sync()
        self.assertTrue(os.path.exists(self.box("out", "FAILED_a.md")))
        with open(self.box("out", "FAILED_a.md.why"), encoding="utf-8") as f:
            self.assertIn("stranger", f.read())

    def test_parallel_sync_sends_once(self):
        for i in range(20):
            self.draft("%02d.md" % i, "to: alice\n\nnumber %d" % i)
        threads = [threading.Thread(target=self.room.sync) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(m["body"].strip() for m in self.room.inbox("alice")),
                         sorted("number %d" % i for i in range(20)))

    def test_needs_human_is_copied(self):
        notify = os.path.join(self.root, "phone")
        os.makedirs(notify)
        self.room.agents["human"]["notify_dir"] = notify
        self.room.send("alice", "bob", "x", "ordinary")
        self.assertEqual(os.listdir(notify), [])
        self.room.send("alice", "bob", "x", "decide please", kind="needs_human")
        self.assertEqual(len(os.listdir(notify)), 1)

    # A crafted message or draft must never reach outside the mailroom's own folders.

    def outside(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        return folder

    def plant(self, message_id, name="evil.md"):
        folder = os.path.join(self.root, "messages", "2026-12")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write("---\nid: %s\nfrom: alice\nto: bob\nkind: message\nsubject: x\n---\nbody\n" % message_id)

    def test_message_id_must_have_the_normal_shape(self):
        for bad in ("../../escape", "../escape", "a/b", "/etc/x", "20261231-120000-alice-a1b2c3/../..",
                    "20261231-120000-ali ce-a1b2c3", "x", "20261231-120000-alice-xyz"):
            self.assertFalse(mailroom.MESSAGE_ID.match(bad), bad)
        self.assertTrue(mailroom.MESSAGE_ID.match("20261231-120000-alice-a1b2c3"))

    def test_message_with_a_path_as_its_id_is_ignored(self):
        self.room.sync()
        self.plant("../../../escape")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.room.inbox("bob"), [])
            self.room.sync()
        self.assertIn("not a valid message id", err.getvalue())
        self.assertEqual(os.listdir(self.box("in")), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "..", "escape.md")))

    def test_deliver_refuses_a_path_even_if_validation_is_bypassed(self):
        self.room.sync()
        target = self.outside()
        evil = {"id": os.path.join("..", "..", "..", target, "x"), "to": ["bob"], "links": [], "body": "b", "kind": "message"}
        folders = {n: self.box(n) for n in ("in", "done", "out")}
        self.room.inbox = lambda agent, include_read=False: [evil]
        with self.assertRaises(mailroom.MailError):
            self.room._deliver("bob", folders)
        self.assertEqual(os.listdir(target), [])

    def test_symlink_in_out_is_not_followed(self):
        secret = os.path.join(self.outside(), "secret.txt")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("to: alice\n\nTOP SECRET")
        os.utime(secret, (1, 1))
        self.room.sync()
        try:
            os.symlink(secret, self.box("out", "leak.md"))
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")
        with contextlib.redirect_stderr(io.StringIO()):
            self.room.sync()
        self.assertEqual(self.room.inbox("alice"), [])
        self.assertTrue(os.path.islink(self.box("out", "FAILED_leak.md")))
        with open(self.box("out", "FAILED_leak.md.why"), encoding="utf-8") as f:
            self.assertIn("not a plain file", f.read())
        with open(secret, encoding="utf-8") as f:
            self.assertEqual(f.read(), "to: alice\n\nTOP SECRET")

    def test_hard_link_in_out_is_not_collected(self):
        secret = os.path.join(self.outside(), "secret.txt")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("to: alice\n\nTOP SECRET")
        os.utime(secret, (1, 1))
        self.room.sync()
        try:
            os.link(secret, self.box("out", "leak.md"))
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("hard links are not available here")
        with contextlib.redirect_stderr(io.StringIO()):
            self.room.sync()
        self.assertEqual(self.room.inbox("alice"), [])
        self.assertTrue(os.path.exists(self.box("out", "FAILED_leak.md")))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes are not available here")
    def test_pipe_in_out_is_not_opened(self):
        self.room.sync()
        os.mkfifo(self.box("out", "pipe.md"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.room.sync()  # would hang if the pipe were opened
        self.assertEqual(self.room.inbox("alice"), [])
        self.assertTrue(os.path.exists(self.box("out", "FAILED_pipe.md")))

    def test_folder_named_like_a_draft_is_not_collected(self):
        self.room.sync()
        os.mkdir(self.box("out", "folder.md"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.room.sync()
        self.assertEqual(self.room.inbox("alice"), [])
        self.assertTrue(os.path.isdir(self.box("out", "FAILED_folder.md")))

    # The same rules hold for the stored messages, not only for drafts.

    MAIL = "---\nid: 20261231-120000-alice-a1b2c3\nfrom: alice\nto: bob\nkind: message\nsubject: x\n---\nTOP SECRET\n"

    def outside_mail(self):
        path = os.path.join(self.outside(), "20261231-120000-alice-a1b2c3.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.MAIL)
        return path

    def month(self):
        folder = os.path.join(self.root, "messages", "2026-12")
        os.makedirs(folder, exist_ok=True)
        return folder

    def link(self, make, source, target):
        try:
            make(source, target)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("links are not available here")

    def assert_nothing_delivered(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.room.sync()
            self.assertEqual(self.room.inbox("bob"), [])
        self.assertEqual(os.listdir(self.box("in")), [])
        return err.getvalue()

    def test_plain_stored_message_is_still_delivered(self):
        shutil.copy(self.outside_mail(), self.month())
        self.room.sync()
        self.assertEqual(len(self.room.inbox("bob")), 1)
        self.assertEqual(len(os.listdir(self.box("in"))), 1)

    def test_symlinked_message_is_not_read(self):
        self.link(os.symlink, self.outside_mail(), os.path.join(self.month(), "a.md"))
        self.assertIn("skipping", self.assert_nothing_delivered())

    def test_hard_linked_message_is_not_read(self):
        self.link(os.link, self.outside_mail(), os.path.join(self.month(), "a.md"))
        self.assertIn("skipping", self.assert_nothing_delivered())

    def test_symlinked_month_folder_is_not_entered(self):
        source = os.path.dirname(self.outside_mail())
        os.makedirs(os.path.join(self.root, "messages"), exist_ok=True)
        self.link(os.symlink, source, os.path.join(self.root, "messages", "2026-12"))
        self.assertIn("symbolic link", self.assert_nothing_delivered())

    def test_symlinked_messages_folder_is_refused(self):
        source = os.path.dirname(self.outside_mail())
        self.link(os.symlink, source, os.path.join(self.root, "messages"))
        code, _, err = self.cli("inbox", "--as", "bob")
        self.assertEqual(code, 1)
        self.assertIn("symbolic link", err)

    def test_symlinked_drop_box_folder_is_refused_and_others_still_work(self):
        self.room.agents["carol"] = {"mode": "files"}
        outside = self.outside()
        with open(os.path.join(outside, "note.md"), "w", encoding="utf-8") as f:
            f.write("to: alice\n\nTOP SECRET")
        os.utime(os.path.join(outside, "note.md"), (1, 1))
        os.makedirs(self.box())
        self.link(os.symlink, outside, self.box("out"))
        self.room.send("alice", "carol", "x", "x")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.room.sync()
        self.assertIn("symbolic link", err.getvalue())
        self.assertEqual(self.room.inbox("alice"), [])
        self.assertEqual(os.listdir(outside), ["note.md"])
        self.assertEqual(len(os.listdir(os.path.join(self.root, "dropbox", "carol", "in"))), 1)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes are not available here")
    def test_pipe_among_messages_does_not_block(self):
        os.mkfifo(os.path.join(self.month(), "a.md"))
        worker = threading.Thread(target=self.assert_nothing_delivered, daemon=True)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "reading a pipe blocked")

    def test_folder_named_like_a_message_is_skipped(self):
        os.mkdir(os.path.join(self.month(), "a.md"))
        self.assertIn("skipping", self.assert_nothing_delivered())

    def test_open_file_with_two_names_is_refused(self):
        source = self.outside_mail()
        self.link(os.link, source, source + ".second")
        with self.assertRaises(mailroom.MailError):
            mailroom.read_plain_file(source)


if __name__ == "__main__":
    unittest.main()
