import unittest
from pathlib import Path

from aimem.extract import claude_code, codex, kiro, generic

FIX = Path(__file__).parent / "fixtures"


class ClaudeAdapterTest(unittest.TestCase):
    def test_parse(self):
        sess = claude_code.parse_file(
            FIX / "claude_code" / "demo-proj" / "sess-0001.jsonl")
        humans = sess.human_messages
        self.assertEqual(len(humans), 2)
        self.assertIn("SQLite", humans[0].text)
        self.assertEqual(sess.scope, "proj")
        self.assertEqual(sess.meta["title"], "SQLite 记忆台账调研")
        # assistant 消息按 message.id 去重（msg_a 拆 2 行）
        asst_text = [m for m in sess.messages if m.role == "assistant" and m.text]
        self.assertEqual(len(asst_text), 2)
        # 工具配对
        calls = [m for m in sess.messages if m.tool_name == "Bash"]
        self.assertEqual(len(calls), 1)
        results = [m for m in sess.messages if m.tool_call_id == calls[0].tool_call_id
                   and m.tool_output]
        self.assertEqual(len(results), 1)
        # 注入/系统提醒不算真人
        nonhuman = [m for m in sess.messages if m.role == "user" and not m.is_human]
        self.assertEqual(len(nonhuman), 1)
        self.assertIn("system-reminder", nonhuman[0].text)


class CodexAdapterTest(unittest.TestCase):
    def test_parse(self):
        fp = (FIX / "codex" / "sessions" / "2026" / "11" / "20"
              / "rollout-2026-11-20T01-00-00-00000000-0000-0000-0000-000000000001.jsonl")
        sess = codex.parse_file(fp)
        humans = sess.human_messages
        self.assertEqual(len(humans), 1)   # event_msg 重复 + developer 注入都不算
        self.assertIn("jieba", humans[0].text)
        self.assertEqual(sess.scope, "codexproj")
        self.assertEqual(sess.meta["model_provider"], "openai")
        calls = [m for m in sess.messages if m.tool_name == "shell"]
        self.assertEqual(len(calls), 1)
        outs = [m for m in sess.messages if m.tool_call_id == calls[0].tool_call_id
                and m.tool_output]
        self.assertEqual(len(outs), 1)


class KiroAdapterTest(unittest.TestCase):
    def test_parse(self):
        sess = kiro.parse_session_dir(
            FIX / "kiro" / "sessions" / "abc123def4567890" / "sess_1111-2222")
        self.assertEqual(sess.session_id, "sess_1111-2222")
        self.assertEqual(sess.scope, "kiroproj")
        humans = sess.human_messages
        self.assertEqual(len(humans), 1)
        self.assertIn("周会", humans[0].text)
        calls = [m for m in sess.messages if m.tool_name == "fsWrite"]
        self.assertEqual(len(calls), 1)
        outs = [m for m in sess.messages if m.tool_call_id == "tc1" and m.tool_output]
        self.assertEqual(len(outs), 1)


class QoderAdapterTest(unittest.TestCase):
    def test_parse_shares_claude_shape(self):
        from aimem.extract import claude_code as cc
        sess = cc.parse_file(FIX / "qoder" / "projects" / "demo-app" / "sess-q1.jsonl",
                             source="qoder")
        self.assertEqual(sess.source, "qoder")
        self.assertEqual(sess.scope, "qoderapp")   # 来自 workspace-directories
        self.assertEqual(len(sess.human_messages), 1)


class GenericAdapterTest(unittest.TestCase):
    def test_markdown(self):
        sess = generic.parse_markdown(FIX / "generic_md" / "notes" / "team.md")
        self.assertEqual(len(sess.human_messages), 1)


class XlsxAdapterTest(unittest.TestCase):
    def test_parse_xlsx(self):
        import os
        import tempfile
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl not installed")
        from aimem.extract import generic
        from aimem.candidates import extract_candidates
        d = tempfile.mkdtemp()
        fp = Path(d) / "t.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "需求"
        ws.append(["编号", "描述"])
        ws.append(["R1", "决定用 SQLite 存储需求台账"])
        wb.save(fp)
        sess = generic.parse_xlsx(fp)
        self.assertTrue(any("SQLite" in m.text for m in sess.human_messages))
        drafts = extract_candidates(sess)
        self.assertTrue(any(d["predicate"] == "决策" for d in drafts))


class DshAdapterTest(unittest.TestCase):
    def test_parse(self):
        from aimem.extract import dsh
        sess = dsh.parse_session_dir(
            FIX / "dsh" / "sessions" / "--demo-proj--" / "session-0001")
        self.assertEqual(sess.source, "dsh")
        self.assertEqual(sess.session_id, "11111111-2222-3333-4444-555555555555")
        self.assertEqual(sess.scope, "proj")
        self.assertEqual(sess.meta["title"], "台账偏好")
        humans = sess.human_messages
        self.assertEqual(len(humans), 1)
        self.assertIn("SQLite", humans[0].text)
        # splice 注入不算真人
        nonhuman = [m for m in sess.messages if m.role == "user" and not m.is_human]
        self.assertEqual(len(nonhuman), 1)
        calls = [m for m in sess.messages if m.tool_name == "run_code"]
        self.assertEqual(len(calls), 1)
        outs = [m for m in sess.messages
                if m.tool_call_id == calls[0].tool_call_id and m.tool_output]
        self.assertEqual(len(outs), 1)
        asst = [m for m in sess.messages if m.role == "assistant" and m.text]
        self.assertEqual(len(asst), 1)
        # chunk 类事件不产生消息（u1 + assistant + call + result + u2 = 5）
        self.assertEqual(len(sess.messages), 5)


class VscodeCopilotAdapterTest(unittest.TestCase):
    def test_parse_db(self):
        import os
        import sqlite3
        import tempfile
        from aimem.extract import vscode_copilot
        d = tempfile.mkdtemp()
        db = Path(d) / "session-store.db"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, cwd TEXT,"
                    " summary TEXT, created_at TEXT, updated_at TEXT)")
        con.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, session_id INTEGER,"
                    " turn_index INTEGER, user_message TEXT, assistant_response TEXT,"
                    " timestamp TEXT)")
        con.execute("INSERT INTO sessions(id, cwd, summary) VALUES(1, ?, ?)",
                    ("C:\\demo\\vsproj", "周会"))
        con.execute("INSERT INTO turns(session_id, turn_index, user_message,"
                    " assistant_response, timestamp) VALUES(1, 0, ?, ?, ?)",
                    ("记住：周会改到周四。", "已记录。", "2026-11-23T10:00:00Z"))
        con.commit()
        con.close()
        out = vscode_copilot.parse_db(db)
        self.assertEqual(len(out), 1)
        sess = out[0]
        self.assertEqual(sess.source, "vscode_copilot")
        self.assertEqual(sess.scope, "vsproj")
        self.assertEqual(len(sess.human_messages), 1)
        self.assertIn("周会", sess.human_messages[0].text)


class ChatJsonAdapterTest(unittest.TestCase):
    def test_parse_chat_json(self):
        import tempfile
        from aimem.extract import generic
        d = tempfile.mkdtemp()
        fp = Path(d) / "chat.json"
        fp.write_text('{"title": "t", "messages": ['
                      '{"role": "user", "content": "决定用 A 方案。"},'
                      '{"role": "assistant", "content": "ok"}]}', encoding="utf-8")
        s1 = generic.parse_chat_json(fp, "copilot_cli")
        self.assertIsNotNone(s1)
        self.assertEqual(len(s1.human_messages), 1)
        s2 = generic.parse_chat_json(fp, "metabuddy")
        self.assertEqual(s2.source, "metabuddy")


if __name__ == "__main__":
    unittest.main()
