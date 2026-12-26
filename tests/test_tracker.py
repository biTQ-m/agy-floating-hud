import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import codex_hooks_install  # noqa: E402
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

    def test_codex_requires_opt_in_and_stops_writing_when_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            settings = data_dir / "settings.json"
            state = data_dir / "hud_state.json"
            prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "sample", "prompt": "test"}
            hud_tracker.process_hook_payload(prompt, data_dir)
            self.assertFalse(state.exists())

            hud_tracker.atomic_write_json(settings, {"codexEnabled": True})
            hud_tracker.process_hook_payload(prompt, data_dir)
            snapshot = state.read_bytes()
            self.assertIn("codex:sample", json.loads(snapshot)["sessions"])
            hud_tracker.atomic_write_json(settings, {"codexEnabled": False})
            hud_tracker.process_hook_payload({"hook_event_name": "Stop", "session_id": "sample"}, data_dir)
            self.assertEqual(state.read_bytes(), snapshot)

            hud_tracker.process_hook_payload({"hookEventName": "UserPromptSubmit", "conversationId": "agy"}, data_dir)
            self.assertIn("agy", json.loads(state.read_bytes())["sessions"])

    def test_codex_lifecycle_permission_wait_and_preamble_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            hud_tracker.atomic_write_json(data_dir / "settings.json", {"codexEnabled": True})
            sess_id = "01a287e8-4389-7171-8d1e-fe1224c97abc"
            key = f"codex:{sess_id}"

            # 1. UserPromptSubmit with Codex Desktop preamble
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": sess_id,
                    "turn_id": "turn-1",
                    "cwd": "/Users/qm/workspace/app-engine",
                    "model": "remote-magpie/codex/gpt-6.3-astra",
                    "prompt": "# Files mentioned by the user:\n\n## foo.png: /tmp/foo.png\n\n## My request:\n查明问题原因",
                },
                data_dir,
            )
            state1 = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))
            s1 = state1["sessions"][key]
            self.assertEqual(s1["provider"], "codex")
            self.assertEqual(s1["rawId"], sess_id)
            self.assertEqual(s1["workspaceName"], "app-engine")
            self.assertEqual(s1["lastUserInput"], "查明问题原因")
            self.assertEqual(s1["phase"], "thinking")
            started_at = s1["turnStartedAt"]
            self.assertTrue(started_at)

            # 2. PreToolUse -> running_tool
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": sess_id,
                    "turn_id": "turn-1",
                    "cwd": "/Users/qm/workspace/app-engine",
                    "model": "remote-magpie/codex/gpt-6.3-astra",
                    "tool_name": "Bash",
                    "tool_input": {"command": "pytest -q"},
                },
                data_dir,
            )
            s2 = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))["sessions"][key]
            self.assertEqual(s2["phase"], "running_tool")
            self.assertEqual(s2["turnStartedAt"], started_at)
            self.assertIn("pytest -q", s2["lastToolSummary"])

            # 3. PermissionRequest -> waiting
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "PermissionRequest",
                    "session_id": sess_id,
                    "turn_id": "turn-1",
                    "cwd": "/Users/qm/workspace/app-engine",
                    "model": "remote-magpie/codex/gpt-6.3-astra",
                    "tool_name": "Bash",
                    "tool_input": {"command": "rm -rf build"},
                },
                data_dir,
            )
            s3 = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))["sessions"][key]
            self.assertEqual(s3["phase"], "waiting")
            self.assertEqual(s3["turnStartedAt"], started_at)

            # 4. PostToolUse -> thinking
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "PostToolUse",
                    "session_id": sess_id,
                    "turn_id": "turn-1",
                    "cwd": "/Users/qm/workspace/app-engine",
                    "model": "remote-magpie/codex/gpt-6.3-astra",
                    "tool_name": "Bash",
                    "tool_input": {"command": "rm -rf build"},
                },
                data_dir,
            )
            s4 = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))["sessions"][key]
            self.assertEqual(s4["phase"], "thinking")

            # 5. Stop -> completed
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "Stop",
                    "session_id": sess_id,
                    "turn_id": "turn-1",
                    "cwd": "/Users/qm/workspace/app-engine",
                    "model": "remote-magpie/codex/gpt-6.3-astra",
                    "last_assistant_message": "done",
                },
                data_dir,
            )
            s5 = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))["sessions"][key]
            self.assertEqual(s5["phase"], "completed")
            self.assertEqual(s5["turnStartedAt"], started_at)
            self.assertTrue(s5["completedAt"])

    def test_codex_session_start_does_not_create_fake_active_turn_and_interrupt_cancels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            hud_tracker.atomic_write_json(data_dir / "settings.json", {"codexEnabled": True})
            sess_id = "01a28888-1d54-7f00-af27-6f821090bc82"
            key = f"codex:{sess_id}"

            # SessionStart alone must not create a stuck active session
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "SessionStart",
                    "session_id": sess_id,
                    "cwd": "/Users/qm/workspace/demo",
                    "model": "gpt-6.3-astra",
                },
                data_dir,
            )
            self.assertFalse((data_dir / "hud_state.json").exists())

            # Real prompt starts active turn, then Interrupt marks it canceled
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": sess_id,
                    "turn_id": "turn-2",
                    "cwd": "/Users/qm/workspace/demo",
                    "prompt": "run diagnostics",
                },
                data_dir,
            )
            hud_tracker.process_hook_payload(
                {
                    "hook_event_name": "Interrupt",
                    "session_id": sess_id,
                    "turn_id": "turn-2",
                    "cwd": "/Users/qm/workspace/demo",
                },
                data_dir,
            )
            s = json.loads((data_dir / "hud_state.json").read_text(encoding="utf-8"))["sessions"][key]
            self.assertEqual(s["phase"], "canceled")
            self.assertEqual(s["terminationReason"], "USER_CANCELED")

    def test_cli_stdout_contract_codex_vs_antigravity(self) -> None:
        tracker_script = str(Path(__file__).resolve().parent.parent / "hooks" / "hud_tracker.py")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["PLUGIN_DATA"] = tmp
            hud_tracker.atomic_write_json(Path(tmp) / "settings.json", {"codexEnabled": True})

            codex_stop = subprocess.run(
                [sys.executable, tracker_script],
                input=json.dumps(
                    {
                        "hook_event_name": "Stop",
                        "session_id": "codex-cli-stop-test",
                        "turn_id": "t1",
                        "cwd": "/tmp",
                    }
                ),
                text=True,
                capture_output=True,
                env=env,
                check=False,
            )
            self.assertEqual(codex_stop.returncode, 0)
            self.assertEqual(codex_stop.stdout.strip(), "{}")

            codex_interrupt = subprocess.run(
                [sys.executable, tracker_script],
                input=json.dumps(
                    {
                        "hook_event_name": "Interrupt",
                        "session_id": "codex-cli-stop-test",
                        "turn_id": "t1",
                        "cwd": "/tmp",
                    }
                ),
                text=True,
                capture_output=True,
                env=env,
                check=False,
            )
            self.assertEqual(codex_interrupt.returncode, 0)
            self.assertEqual(codex_interrupt.stdout.strip(), "{}")

            agy_stop = subprocess.run(
                [sys.executable, tracker_script],
                input=json.dumps(
                    {
                        "hookEventName": "Stop",
                        "conversationId": "agy-conv-stop-test",
                        "terminationReason": "NO_TOOL_CALL",
                    }
                ),
                text=True,
                capture_output=True,
                env=env,
                check=False,
            )
            self.assertEqual(agy_stop.returncode, 0)
            self.assertEqual(json.loads(agy_stop.stdout), {"decision": "allow"})

    def test_codex_hooks_installer_idempotent_and_preserves_existing_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hooks_file = Path(tmp) / "hooks.json"
            existing = {
                "hooks": {
                    "PreToolUse": [
                        {
                            "hooks": [
                                {"type": "command", "command": "orca-hook.sh", "timeout": 10}
                            ]
                        }
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {"type": "command", "command": "bash skills-manager.sh"}
                            ]
                        }
                    ],
                }
            }
            hooks_file.write_text(json.dumps(existing, indent=2), encoding="utf-8")
            os.chmod(hooks_file, 0o600)

            tracker_path = "/Users/qm/.gemini/config/plugins/agy-floating-hud/hooks/hud_tracker.py"
            self.assertEqual(codex_hooks_install.install_hooks(hooks_file, tracker_path), 0)
            self.assertEqual(codex_hooks_install.install_hooks(hooks_file, tracker_path), 0)

            installed = json.loads(hooks_file.read_text(encoding="utf-8"))
            self.assertEqual(os.stat(hooks_file).st_mode & 0o777, 0o600)
            for ev in codex_hooks_install.TARGET_EVENTS:
                self.assertIn(ev, installed["hooks"])
                hud_matches = [
                    g for g in installed["hooks"][ev]
                    if any("hud_tracker.py" in str(h.get("command", "")) for h in g.get("hooks", []))
                ]
                self.assertEqual(len(hud_matches), 1, f"expected 1 HUD hook for {ev}")

            # Verify existing Orca & Skills Manager hooks preserved untouched
            self.assertEqual(installed["hooks"]["PreToolUse"][0]["hooks"][0]["command"], "orca-hook.sh")
            self.assertEqual(installed["hooks"]["Stop"][0]["hooks"][0]["command"], "bash skills-manager.sh")

            # Uninstall removes only HUD hooks and preserves third-party hooks
            self.assertEqual(codex_hooks_install.uninstall_hooks(hooks_file), 0)
            after_uninstall = json.loads(hooks_file.read_text(encoding="utf-8"))
            self.assertEqual(len(after_uninstall["hooks"]["PreToolUse"]), 1)
            self.assertEqual(after_uninstall["hooks"]["PreToolUse"][0]["hooks"][0]["command"], "orca-hook.sh")
            self.assertEqual(len(after_uninstall["hooks"]["Stop"]), 1)
            self.assertEqual(after_uninstall["hooks"]["Stop"][0]["hooks"][0]["command"], "bash skills-manager.sh")
            self.assertNotIn("PermissionRequest", after_uninstall["hooks"])


if __name__ == "__main__":
    unittest.main()
