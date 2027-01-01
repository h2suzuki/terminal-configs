#!/usr/bin/env python3
"""Black-box tests for subagent_model_gate.py: stdin payload in, exit code / stdout JSON out."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HOOK = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..",
    "..",
    "files",
    "claude_managed-hooks",
    "subagent_model_gate.py",
)


def run_hook(payload: object) -> subprocess.CompletedProcess:
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, HOOK], input=body, capture_output=True, text=True, check=False
    )


def spawn(**tool_input: object) -> dict:
    return {"tool_name": "Agent", "tool_input": tool_input}


class ModelGateTest(unittest.TestCase):
    def assertDenied(self, proc: subprocess.CompletedProcess) -> None:
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("model", out["permissionDecisionReason"])

    def assertSilent(self, proc: subprocess.CompletedProcess) -> None:
        self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)

    def test_missing_model_is_denied(self):
        """Claim 1: a spawn that never chose a model inherits the parent unconsidered, so it is refused."""
        self.assertDenied(run_hook(spawn(prompt="review this", description="review")))

    def test_explicit_model_passes(self):
        """Claim 2: any explicit choice passes, the parent's own model included."""
        for model in ("haiku", "sonnet", "opus", "fable"):
            with self.subTest(model=model):
                self.assertSilent(run_hook(spawn(prompt="x", model=model)))

    def test_fork_passes_without_model(self):
        """Claim 3: a fork always runs on the parent model, so there is no choice to make."""
        self.assertSilent(run_hook(spawn(prompt="x", subagent_type="fork")))

    def test_blank_model_counts_as_missing(self):
        """Claim 1 boundary: an empty string is not a choice."""
        self.assertDenied(run_hook(spawn(prompt="x", model="  ")))

    def test_other_tools_are_ignored(self):
        """Claim 4: only Task / Agent spawns are gated."""
        self.assertSilent(run_hook({"tool_name": "Bash", "tool_input": {}}))

    def test_denial_names_both_managed_agents(self):
        """Claim 1 corollary: the refusal points to investigator (investigation) and implementer (implementation), neither needing `model`."""
        reason = json.loads(run_hook(spawn(prompt="x")).stdout)["hookSpecificOutput"][
            "permissionDecisionReason"
        ]
        self.assertIn('`subagent_type: "investigator"`', reason)
        self.assertIn('`subagent_type: "implementer"`', reason)

    def test_denial_sends_design_and_advice_to_the_consultant(self):
        """Claim 1 corollary: Fable is the default designer and adviser, and its agent needs no `model`."""
        reason = json.loads(run_hook(spawn(prompt="x")).stdout)["hookSpecificOutput"][
            "permissionDecisionReason"
        ]
        self.assertIn('`subagent_type: "consultant"`', reason)
        self.assertIn("design-and-advice", reason)

    def test_denial_sends_reviews_to_opus(self):
        """Claim 1 corollary: the skills review on Opus, so the refusal must not offer a smaller model for it."""
        reason = json.loads(run_hook(spawn(prompt="x")).stdout)["hookSpecificOutput"][
            "permissionDecisionReason"
        ]
        self.assertIn("レビューなら opus", reason)

    def test_garbage_input_fails_open(self):
        """Claim 5: unreadable payloads never block."""
        self.assertSilent(run_hook("not json"))
        self.assertSilent(run_hook([1, 2]))

    def test_definition_model_counts_as_a_choice(self):
        """Claim 6: an agent whose definition names a model (not inherit) already chose one."""
        with tempfile.TemporaryDirectory() as cwd:
            agents = os.path.join(cwd, ".claude", "agents")
            os.makedirs(agents)
            for name, model_line in (
                ("worker", "model: sonnet\n"),
                ("heir", "model: inherit\n"),
                ("bare", ""),
            ):
                with open(
                    os.path.join(agents, f"{name}.md"), "w", encoding="utf-8"
                ) as f:
                    f.write(
                        f"---\nname: {name}\ndescription: d\n{model_line}---\nbody\n"
                    )
            with self.subTest(agent="worker"):
                self.assertSilent(
                    run_hook({**spawn(prompt="x", subagent_type="worker"), "cwd": cwd})
                )
            for agent in ("heir", "bare", "unknown"):
                with self.subTest(agent=agent):
                    self.assertDenied(
                        run_hook({**spawn(prompt="x", subagent_type=agent), "cwd": cwd})
                    )


class ImplementerDefinitionTest(unittest.TestCase):
    def test_implementer_runs_sonnet_alias_at_xhigh(self):
        """The managed implementer agent runs the `sonnet` alias (newest Sonnet) at xhigh effort in its frontmatter."""
        path = os.path.join(
            os.path.dirname(HOOK), "..", "claude_managed-agents", "implementer.md"
        )
        with open(path, encoding="utf-8") as f:
            front = f.read().split("---\n")[1].splitlines()
        self.assertIn("name: implementer", front)
        self.assertIn("model: sonnet", front)
        self.assertIn("effort: xhigh", front)

    def test_implementer_offers_haiku_for_mechanical_changes(self):
        """The agent list is always in view, so the description itself says when to pass `model: "haiku"`."""
        path = os.path.join(
            os.path.dirname(HOOK), "..", "claude_managed-agents", "implementer.md"
        )
        with open(path, encoding="utf-8") as f:
            self.assertIn('pass `model: "haiku"`', f.read().split("---\n")[1])


class InvestigatorDefinitionTest(unittest.TestCase):
    PATH = os.path.join(
        os.path.dirname(HOOK), "..", "claude_managed-agents", "investigator.md"
    )

    def test_investigator_runs_sonnet_alias_at_xhigh_and_cannot_edit(self):
        """The managed investigator agent runs the `sonnet` alias (newest Sonnet) at xhigh effort, and denies the file-editing tools."""
        with open(self.PATH, encoding="utf-8") as f:
            front = f.read().split("---\n")[1].splitlines()
        self.assertIn("name: investigator", front)
        self.assertIn("model: sonnet", front)
        self.assertIn("effort: xhigh", front)
        (denied,) = [line for line in front if line.startswith("disallowedTools:")]
        for tool in ("Edit", "Write", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.assertIn(
                    tool, [t.strip() for t in denied.split(":", 1)[1].split(",")]
                )

    def test_investigator_spawn_needs_no_model(self):
        """The gate reads the definition's pinned model, so the real investigator.md lets a spawn omit `model`."""
        with tempfile.TemporaryDirectory() as cwd:
            agents = os.path.join(cwd, ".claude", "agents")
            os.makedirs(agents)
            shutil.copy(self.PATH, agents)
            proc = run_hook(
                {**spawn(prompt="x", subagent_type="investigator"), "cwd": cwd}
            )
        self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)


class ScoutDefinitionTest(unittest.TestCase):
    PATH = os.path.join(
        os.path.dirname(HOOK), "..", "claude_managed-agents", "scout.md"
    )

    def test_scout_runs_haiku_alias_at_max_and_cannot_edit(self):
        """The managed scout agent runs the `haiku` alias (newest Haiku) at max effort (user rule: Haiku at xhigh or max), and denies the file-editing tools."""
        with open(self.PATH, encoding="utf-8") as f:
            front = f.read().split("---\n")[1].splitlines()
        self.assertIn("name: scout", front)
        self.assertIn("model: haiku", front)
        self.assertIn("effort: max", front)
        (denied,) = [line for line in front if line.startswith("disallowedTools:")]
        for tool in ("Edit", "Write", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.assertIn(
                    tool, [t.strip() for t in denied.split(":", 1)[1].split(",")]
                )

    def test_scout_prompt_stays_under_100k(self):
        """Haiku 5.5 bills a prompt over 100K tokens at 5x, so the prompt must say so."""
        with open(self.PATH, encoding="utf-8") as f:
            body = f.read().split("---\n", 2)[2]
        self.assertIn("100K", body)

    def test_scout_spawn_needs_no_model(self):
        """The gate reads the definition's pinned model, so the real scout.md lets a spawn omit `model`."""
        with tempfile.TemporaryDirectory() as cwd:
            agents = os.path.join(cwd, ".claude", "agents")
            os.makedirs(agents)
            shutil.copy(self.PATH, agents)
            proc = run_hook({**spawn(prompt="x", subagent_type="scout"), "cwd": cwd})
        self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)


class ConsultantDefinitionTest(unittest.TestCase):
    PATH = os.path.join(
        os.path.dirname(HOOK), "..", "claude_managed-agents", "consultant.md"
    )

    def test_consultant_runs_fable_at_high_and_neither_edits_nor_spawns(self):
        """Design and advice run on the `fable` alias at high effort, by an agent that cannot edit or start further agents."""
        with open(self.PATH, encoding="utf-8") as f:
            front = f.read().split("---\n")[1].splitlines()
        self.assertIn("name: consultant", front)
        self.assertIn("model: fable", front)
        self.assertIn("effort: high", front)
        (denied,) = [line for line in front if line.startswith("disallowedTools:")]
        for tool in ("Edit", "Write", "NotebookEdit", "Agent"):
            with self.subTest(tool=tool):
                self.assertIn(
                    tool, [t.strip() for t in denied.split(":", 1)[1].split(",")]
                )

    def test_consultant_asks_for_proactive_delegation(self):
        """The docs say that "use proactively" in the description is what makes Claude delegate unasked."""
        with open(self.PATH, encoding="utf-8") as f:
            self.assertIn("Use proactively", f.read().split("---\n")[1])

    def test_consultant_spawn_needs_no_model(self):
        """The gate reads the definition's pinned model, so the real consultant.md lets a spawn omit `model`."""
        with tempfile.TemporaryDirectory() as cwd:
            agents = os.path.join(cwd, ".claude", "agents")
            os.makedirs(agents)
            shutil.copy(self.PATH, agents)
            proc = run_hook(
                {**spawn(prompt="x", subagent_type="consultant"), "cwd": cwd}
            )
        self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)

    def test_consultant_points_to_a_file_that_is_deployed(self):
        """The agent reads the order of choices and the principles by path, so the path must lead to a skill file."""
        prefix = "/etc/claude-code/skills/"
        with open(self.PATH, encoding="utf-8") as f:
            (path,) = re.findall(prefix + r"[\w./-]+\.md", f.read())
        source = os.path.join(
            os.path.dirname(HOOK),
            "..",
            "claude_managed-skills",
            path.removeprefix(prefix),
        )
        self.assertTrue(os.path.isfile(source), source)

    def test_one_skill_owns_the_consultant_spawn(self):
        """Two skills that both start designers fired together, so only design-and-advice spells out the spawn."""
        skills = os.path.join(os.path.dirname(HOOK), "..", "claude_managed-skills")
        owners = []
        for name in sorted(os.listdir(skills)):
            with open(os.path.join(skills, name, "SKILL.md"), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn('subagent_type: "Plan"', text, name)
            if 'subagent_type: "consultant"' in text:
                owners.append(name)
        self.assertEqual(owners, ["design-and-advice"])


if __name__ == "__main__":
    unittest.main()
