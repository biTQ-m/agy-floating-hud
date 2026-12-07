import json
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import hud_tracker  # noqa: E402


class HudTrackerTest(unittest.TestCase):
    def test_lifecycle_and_task_checklist_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "plugin_data"
            art_dir = root / "brain" / "conv-1234"
            art_dir.mkdir(parents=True)

            (art_dir / "task.md").write_text(
                "# Tasks\n"
                "- [x] Create plugin manifest\n"
                "- [x] Implement lifecycle hooks\n"
                "- [/] Compile Swift NSPanel HUD\n"
                "- [ ] Verify installation\n",
                encoding="utf-8",
            )

            # 1. PreInvocation starts turn
            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "conv-1234",
                    "workspacePaths": ["/workspace/agy-floating-hud"],
                    "artifactDirectoryPath": str(art_dir),
                    "modelName": "agy/gemini-4-carbon:high",
                    "lastUserInput": "<USER_REQUEST>\n做一个桌面悬浮窗插件\n</USER_REQUEST>\n<ADDITIONAL_METADATA>now</ADDITIONAL_METADATA>",
                },
                data_dir,
            )

            state = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))
            s1 = state["sessions"]["conv-1234"]
            self.assertEqual(s1["workspaceName"], "agy-floating-hud")
            self.assertEqual(s1["phase"], "thinking")
            self.assertEqual(s1["lastUserInput"], "做一个桌面悬浮窗插件")
            self.assertEqual(s1["taskStats"]["done"], 2)
            self.assertEqual(s1["taskStats"]["total"], 4)
            self.assertEqual(s1["taskStats"]["percent"], 50)
            self.assertEqual(s1["taskStats"]["currentItem"], "Compile Swift NSPanel HUD")
            started_at = s1["turnStartedAt"]
            self.assertTrue(started_at)

            # 2. PostToolUse preserves turnStartedAt and records tool summary
            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "PostToolUse",
                    "conversationId": "conv-1234",
                    "stepIdx": 6,
                    "toolCall": {
                        "name": "run_command",
                        "args": {"toolSummary": '"Compile macOS HUD"'},
                    },
                },
                data_dir,
            )
            state2 = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))
            s2 = state2["sessions"]["conv-1234"]
            self.assertEqual(s2["turnStartedAt"], started_at)
            self.assertEqual(s2["lastToolSummary"], "Compile macOS HUD")
            self.assertIn("Compile macOS HUD", s2["detail"])

            # 3. Stop marks completed when terminationReason == NO_TOOL_CALL
            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "conv-1234",
                    "terminationReason": "NO_TOOL_CALL",
                    "fullyIdle": True,
                },
                data_dir,
            )
            state3 = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))
            s3 = state3["sessions"]["conv-1234"]
            self.assertEqual(s3["phase"], "completed")
            self.assertTrue(s3["completedAt"])

    def test_stop_error_and_cancel_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "conv-err",
                    "terminationReason": "ERROR",
                },
                data_dir,
            )
            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "conv-cancel",
                    "terminationReason": "USER_CANCELED",
                },
                data_dir,
            )
            state = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["sessions"]["conv-err"]["phase"], "error")
            self.assertEqual(state["sessions"]["conv-cancel"]["phase"], "canceled")

    def test_ignores_unsolicited_server_restart_housekeeping_after_completed_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            logs_dir = root / "brain" / "conv-yesterday" / ".system_generated" / "logs"
            logs_dir.mkdir(parents=True)
            transcript_full = logs_dir / "transcript_full.jsonl"

            # Yesterday's completed turn
            transcript_full.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "step_index": 10,
                                "type": "USER_INPUT",
                                "created_at": "2026-12-01T06:59:59Z",
                                "content": "<USER_REQUEST>\n检查收录\n</USER_REQUEST>",
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 11,
                                "type": "PLANNER_RESPONSE",
                                "created_at": "2026-12-01T07:02:17Z",
                                "content": "已完成检查",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "conv-yesterday",
                    "transcriptPath": str(transcript_full),
                    "lastUserInput": "<USER_REQUEST>\n检查收录\n</USER_REQUEST>",
                    "terminationReason": "NO_TOOL_CALL",
                },
                data_dir,
            )

            # Force yesterday's timestamps in hud_state.json
            state_file = data_dir / "hud_state.json"
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            saved["sessions"]["conv-yesterday"]["turnStartedAt"] = "2026-12-01T06:59:59+00:00"
            saved["sessions"]["conv-yesterday"]["completedAt"] = "2026-12-01T07:02:17+00:00"
            saved["sessions"]["conv-yesterday"]["updatedAt"] = "2026-12-01T07:02:17+00:00"
            state_file.write_text(json.dumps(saved), encoding="utf-8")

            # Today: Antigravity restarts and injects server-restart notice + auto-recovery steps
            with transcript_full.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "step_index": 12,
                            "type": "SYSTEM_MESSAGE",
                            "created_at": "2026-12-02T08:18:58Z",
                            "content": "[Notice] All your background tasks have been stopped due to server restart.",
                        }
                    )
                    + "\n"
                )
                fh.write(
                    json.dumps(
                        {
                            "step_index": 13,
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-02T08:19:45Z",
                            "tool_calls": [{"name": "run_command", "args": {"IsDaemon": True}}],
                        }
                    )
                    + "\n"
                )
                fh.write(
                    json.dumps(
                        {
                            "step_index": 14,
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-02T08:20:53Z",
                            "content": "服务重启自检完成",
                        }
                    )
                    + "\n"
                )

            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "conv-yesterday",
                    "transcriptPath": str(transcript_full),
                    "lastUserInput": "<USER_REQUEST>\n检查收录\n</USER_REQUEST>",
                },
                data_dir,
            )
            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "Stop",
                    "conversationId": "conv-yesterday",
                    "transcriptPath": str(transcript_full),
                    "lastUserInput": "<USER_REQUEST>\n检查收录\n</USER_REQUEST>",
                    "terminationReason": "NO_TOOL_CALL",
                },
                data_dir,
            )

            after_restart = json.loads(state_file.read_text(encoding="utf-8"))["sessions"]["conv-yesterday"]
            self.assertEqual(after_restart["completedAt"], "2026-12-01T07:02:17+00:00")
            self.assertEqual(after_restart["updatedAt"], "2026-12-01T07:02:17+00:00")
            self.assertEqual(after_restart["phase"], "completed")

            # A genuine new user prompt later DOES update the session normally
            with transcript_full.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "step_index": 15,
                            "type": "USER_INPUT",
                            "created_at": "2026-12-02T09:00:00Z",
                            "content": "<USER_REQUEST>\n今天再查一次\n</USER_REQUEST>",
                        }
                    )
                    + "\n"
                )

            hud_tracker.process_hook_payload(
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "conv-yesterday",
                    "transcriptPath": str(transcript_full),
                    "lastUserInput": "<USER_REQUEST>\n今天再查一次\n</USER_REQUEST>",
                },
                data_dir,
            )
            resumed = json.loads(state_file.read_text(encoding="utf-8"))["sessions"]["conv-yesterday"]
            self.assertEqual(resumed["phase"], "thinking")
            self.assertNotEqual(resumed["updatedAt"], "2026-12-01T07:02:17+00:00")


if __name__ == "__main__":
    unittest.main()
